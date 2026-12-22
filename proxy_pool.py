"""Built-in WireGuard (wireproxy) and HTTP/SOCKS5 Proxy Pool manager."""
from __future__ import annotations

import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

import requests

from proxy import (
    MAX_ACCOUNTS_PER_PROXY,
    count_proxy_accounts,
    normalize_server,
    request_proxy_context,
    split_proxy_url,
)

log = logging.getLogger("muse2api.proxy_pool")


class ProxyPoolError(ValueError):
    """Domain validation or runtime error in the Proxy Pool."""


def _validate_wg_key(raw_key: str, field_name: str) -> bytes:
    val = raw_key.strip()
    if not val:
        raise ProxyPoolError(f"WireGuard 配置缺少 {field_name}")
    if "*" in val:
        raise ProxyPoolError(
            f"{field_name} 已被脱敏 ({val[:8]}...)，请使用首次生成 WireGuard 配置时保存的原始密钥"
        )
    try:
        decoded = base64.b64decode(val, validate=True)
    except (binascii.Error, ValueError):
        raise ProxyPoolError(f"{field_name} 不是有效的 Base64 WireGuard 密钥") from None
    if len(decoded) != 32:
        raise ProxyPoolError(f"{field_name} 长度无效（应为 32 字节密钥）")
    return decoded


def _normalize_ipv4_addresses(raw_addr: str) -> str:
    if not raw_addr.strip():
        return "10.2.0.2/32"
    v4_list: list[str] = []
    for item in raw_addr.split(","):
        part = item.strip()
        if not part:
            continue
        try:
            iface = ipaddress.ip_interface(part)
        except ValueError:
            continue
        if iface.version == 4:
            v4_list.append(str(iface))
    return ", ".join(v4_list) if v4_list else "10.2.0.2/32"


def parse_and_normalize_wg_conf(raw_text: str, name: str = "") -> dict:
    """Parse, validate, and normalize a WireGuard .conf into IPv4 + 1.1.1.1 DNS."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ProxyPoolError("WireGuard 配置内容为空")

    section = ""
    iface: dict[str, str] = {}
    peer: dict[str, str] = {}
    comments: list[str] = []

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") or line.startswith(";"):
            comment = line.lstrip("#; ").strip()
            if comment and "=" not in comment:
                comments.append(comment)
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        kl = k.strip().lower()
        # Strip inline comments if separated by space + #
        vv = v.split(" #", 1)[0].strip()
        if section == "interface":
            iface[kl] = vv
        elif section == "peer":
            peer[kl] = vv

    if not iface or not peer:
        raise ProxyPoolError("WireGuard 配置必须包含 [Interface] 和 [Peer] 段落")

    priv_raw = iface.get("privatekey", "")
    pub_raw = peer.get("publickey", "")
    endpoint = peer.get("endpoint", "").strip()
    if not endpoint:
        raise ProxyPoolError("WireGuard [Peer] 缺少 Endpoint")

    priv_bytes = _validate_wg_key(priv_raw, "PrivateKey")
    _validate_wg_key(pub_raw, "PublicKey")
    psk_raw = peer.get("presharedkey", "").strip()
    if psk_raw:
        _validate_wg_key(psk_raw, "PresharedKey")

    addr_v4 = _normalize_ipv4_addresses(iface.get("address", ""))
    keepalive = 25
    raw_ka = peer.get("persistentkeepalive", "").strip()
    if raw_ka:
        try:
            keepalive = max(1, min(300, int(raw_ka)))
        except ValueError:
            keepalive = 25

    lines = [
        "[Interface]",
        f"PrivateKey = {priv_raw.strip()}",
        f"Address = {addr_v4}",
        "DNS = 1.1.1.1",
        "",
        "[Peer]",
        f"PublicKey = {pub_raw.strip()}",
    ]
    if psk_raw:
        lines.append(f"PresharedKey = {psk_raw}")
    lines.extend([
        "AllowedIPs = 0.0.0.0/0",
        f"Endpoint = {endpoint}",
        f"PersistentKeepalive = {keepalive}",
        "",
    ])
    normalized_conf = "\n".join(lines)

    auto_name = name.strip()
    if not auto_name:
        for c in comments:
            # Prefer node tags like US-CA#754 or IS-US#13 or key descriptions
            if re.search(r"^[A-Z]{2}-[A-Z0-9#\-]+", c):
                auto_name = c[:40]
                break
        if not auto_name and comments:
            for c in comments:
                if c.lower().startswith("key for "):
                    auto_name = c[8:].strip()[:40]
                    break
        if not auto_name:
            host = endpoint.rsplit(":", 1)[0].strip("[]")
            auto_name = f"wg-{host}"[:40]

    key_fingerprint = hashlib.sha256(priv_bytes).hexdigest()[:16]
    return {
        "name": auto_name,
        "endpoint": endpoint,
        "key_fingerprint": key_fingerprint,
        "normalized_conf": normalized_conf,
    }


def _read_json(path: str, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def _write_json(path: str, obj) -> None:
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class ProxyPoolManager:
    """Thread-safe manager for built-in WireGuard tunnels and HTTP/SOCKS5 proxies."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.RLock()
        self.entries: list[dict] = _read_json(cfg.proxies_file, [])
        self._procs: dict[str, subprocess.Popen] = {}
        self._log_handles: dict[str, object] = {}
        suffix = hashlib.md5(cfg.data_dir.encode("utf-8")).hexdigest()[:8]
        self._runtime_dir = os.path.join(tempfile.gettempdir(), f"muse2api-wg-{suffix}")

    def wireproxy_available(self) -> bool:
        default_bin = "wireproxy.exe" if os.name == "nt" else "/usr/local/bin/wireproxy"
        bin_path = getattr(self.cfg, "wireproxy_bin", default_bin)
        if not bin_path or not os.path.isfile(bin_path):
            return False
        return True if os.name == "nt" else os.access(bin_path, os.X_OK)

    def _save(self) -> None:
        _write_json(self.cfg.proxies_file, self.entries)

    def _wg_file(self, pid: str) -> str:
        return os.path.join(self.cfg.wireguard_dir, f"{pid}.wg.conf")

    def _runtime_wg_file(self, pid: str) -> str:
        return os.path.join(self._runtime_dir, f"{pid}.wg.conf")

    def _runtime_proxy_file(self, pid: str) -> str:
        return os.path.join(self._runtime_dir, f"{pid}.proxy.conf")

    def _runtime_log_file(self, pid: str) -> str:
        return os.path.join(self._runtime_dir, f"{pid}.log")

    def _allocate_port(self) -> int:
        start = int(getattr(self.cfg, "wg_port_start", 18801))
        end = int(getattr(self.cfg, "wg_port_end", 18820))
        used = {int(e["local_port"]) for e in self.entries if e.get("local_port")}
        for port in range(start, end + 1):
            if port not in used:
                return port
        raise ProxyPoolError(f"WireGuard 本地端口已满 ({start}-{end})")

    def is_running(self, pid: str) -> bool:
        with self._lock:
            proc = self._procs.get(pid)
            return proc is not None and proc.poll() is None

    def _stop_proc(self, pid: str) -> None:
        with self._lock:
            proc = self._procs.pop(pid, None)
            fh = self._log_handles.pop(pid, None)
        if proc is not None and proc.poll() is None:
            pid_num = proc.pid if isinstance(proc.pid, int) and proc.pid > 1 else None
            try:
                if os.name != "nt" and pid_num is not None and hasattr(os, "killpg"):
                    os.killpg(pid_num, signal.SIGTERM)
                else:
                    proc.terminate()
            except ProcessLookupError:
                pass
            except Exception:
                proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    if os.name != "nt" and pid_num is not None and hasattr(os, "killpg"):
                        os.killpg(pid_num, getattr(signal, "SIGKILL", signal.SIGTERM))
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                proc.wait(timeout=2)
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass

    def start_entry(self, pid: str) -> None:
        with self._lock:
            entry = self.get_entry(pid)
            if not entry or entry.get("kind") != "wireguard":
                return
            if not entry.get("enabled", True):
                return
            if self.is_running(pid):
                return
            if not self.wireproxy_available():
                raise ProxyPoolError("容器/环境中未找到 wireproxy 可执行文件，无法启动 WireGuard 隧道")
            src_wg = self._wg_file(pid)
            if not os.path.isfile(src_wg):
                raise ProxyPoolError(f"缺少 WireGuard 配置文件: {pid}")
            os.makedirs(self._runtime_dir, exist_ok=True)
            dst_wg = self._runtime_wg_file(pid)
            dst_proxy = self._runtime_proxy_file(pid)
            with open(src_wg, "r", encoding="utf-8") as sf:
                wg_txt = sf.read()
            with open(dst_wg, "w", encoding="utf-8") as df:
                df.write(wg_txt)
            try:
                os.chmod(dst_wg, 0o600)
            except OSError:
                pass
            port = int(entry["local_port"])
            wg_conf_ref = dst_wg.replace("\\", "/") if os.name == "nt" else dst_wg
            with open(dst_proxy, "w", encoding="utf-8") as pf:
                pf.write(f"WGConfig = {wg_conf_ref}\n\n[http]\nBindAddress = 0.0.0.0:{port}\n")
            log_path = self._runtime_log_file(pid)
            fh = open(log_path, "wb")
            try:
                wp_env = dict(os.environ)
                wp_env.setdefault("GOMAXPROCS", "1")
                wp_env.setdefault("GOMEMLIMIT", "10MiB")
                wp_env.setdefault("GOGC", "20")
                popen_kwargs: dict = {
                    "stdout": fh,
                    "stderr": fh,
                    "env": wp_env,
                }
                if os.name == "nt":
                    popen_kwargs["creationflags"] = (
                        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    )
                else:
                    popen_kwargs["start_new_session"] = True
                proc = subprocess.Popen(
                    [self.cfg.wireproxy_bin, "-c", dst_proxy],
                    **popen_kwargs,
                )
            except Exception as exc:
                fh.close()
                raise ProxyPoolError(f"启动 wireproxy 失败: {exc}") from None
            self._procs[pid] = proc
            self._log_handles[pid] = fh

        # Wait outside the lock for loopback TCP port readiness (max 2.5s)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self._stop_proc(pid)
                err_tail = ""
                try:
                    with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                        err_tail = lf.read().strip().splitlines()[-1][:160]
                except Exception:
                    pass
                raise ProxyPoolError(f"wireproxy 启动后提前退出 ({err_tail or 'rc=' + str(proc.returncode)})")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                    return
            except OSError:
                time.sleep(0.1)

    def start_all(self) -> None:
        os.makedirs(self.cfg.wireguard_dir, exist_ok=True)
        for e in list(self.entries):
            if e.get("kind") == "wireguard" and e.get("enabled", True):
                try:
                    self.start_entry(e["id"])
                    log.info("【代理池】WireGuard 隧道已就绪: %s (%s)", e.get("name"), e.get("server"))
                except Exception as exc:
                    log.warning("【代理池】启动 WireGuard 隧道 %s 失败: %s", e.get("name"), exc)

    def stop_all(self) -> None:
        for pid in list(self._procs.keys()):
            self._stop_proc(pid)

    def restart_entry(self, pid: str) -> None:
        entry = self.get_entry(pid)
        if not entry or entry.get("kind") != "wireguard" or not entry.get("enabled", True):
            return
        self._stop_proc(pid)
        self.start_entry(pid)

    def get_entry(self, pid: str) -> dict | None:
        for e in self.entries:
            if e.get("id") == pid:
                return e
        return None

    def find_by_server(self, server: str) -> dict | None:
        for e in self.entries:
            if e.get("server") == server:
                return e
        return None

    def add_wireguard(self, raw_config: str, name: str = "") -> dict:
        parsed = parse_and_normalize_wg_conf(raw_config, name=name)
        os.makedirs(self.cfg.wireguard_dir, exist_ok=True)
        try:
            os.chmod(self.cfg.wireguard_dir, 0o700)
        except OSError:
            pass

        with self._lock:
            for existing in self.entries:
                if existing.get("key_fingerprint") == parsed["key_fingerprint"]:
                    raise ProxyPoolError(
                        f"WireGuard PrivateKey 重复（已存在于「{existing.get('name')}」），禁止多隧道共用同一密钥"
                    )
            port = self._allocate_port()
            pid = "wg_" + uuid.uuid4().hex[:10]
            wg_path = self._wg_file(pid)
            with open(wg_path, "w", encoding="utf-8") as f:
                f.write(parsed["normalized_conf"])
            try:
                os.chmod(wg_path, 0o600)
            except OSError:
                pass
            entry = {
                "id": pid,
                "kind": "wireguard",
                "name": parsed["name"],
                "server": f"http://127.0.0.1:{port}",
                "local_port": port,
                "endpoint": parsed["endpoint"],
                "key_fingerprint": parsed["key_fingerprint"],
                "username": "",
                "password": "",
                "enabled": True,
                "created_at": int(time.time()),
                "status": {},
            }
            self.entries.append(entry)
            self._save()

        try:
            self.start_entry(pid)
        except Exception:
            self.delete_entry(pid)
            raise
        return entry

    def add_http_or_socks(self, server: str, name: str = "",
                          username: str = "", password: str = "") -> dict:
        norm_in = split_proxy_url({
            "server": server,
            "username": username or "",
            "password": password or "",
        })
        norm_server = normalize_server(norm_in["server"])
        norm_user = str(norm_in.get("username") or "")
        norm_pass = str(norm_in.get("password") or "")
        parsed = urlsplit(norm_server)
        kind = "socks5" if parsed.scheme in ("socks5", "socks5h") else "http"
        final_name = name.strip() or f"{kind}-{parsed.hostname}:{parsed.port}"[:40]

        with self._lock:
            for existing in self.entries:
                if existing.get("server") == norm_server and (existing.get("username") or "") == norm_user:
                    raise ProxyPoolError(f"代理已存在于代理池中: {norm_server}")
            pid = "px_" + uuid.uuid4().hex[:10]
            entry = {
                "id": pid,
                "kind": kind,
                "name": final_name,
                "server": norm_server,
                "username": norm_user,
                "password": norm_pass,
                "enabled": True,
                "created_at": int(time.time()),
                "status": {},
            }
            self.entries.append(entry)
            self._save()
            return entry

    def add_batch_text(self, raw_text: str) -> dict:
        added: list[dict] = []
        skipped: list[str] = []
        errors: list[str] = []
        for idx, raw_line in enumerate((raw_text or "").splitlines(), 1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                name_part, url_part = line.split("|", 1)
                name, url = name_part.strip(), url_part.strip()
            else:
                name, url = "", line
            try:
                entry = self.add_http_or_socks(url, name=name)
                added.append(entry)
            except ProxyPoolError as exc:
                msg = str(exc)
                if "已存在" in msg:
                    skipped.append(url)
                else:
                    errors.append(f"第 {idx} 行: {msg}")
            except ValueError as exc:
                errors.append(f"第 {idx} 行: {exc}")
        return {"added": added, "skipped": skipped, "errors": errors}

    def update_entry(self, pid: str, name: str | None = None,
                     enabled: bool | None = None) -> dict | None:
        with self._lock:
            entry = self.get_entry(pid)
            if not entry:
                return None
            if name is not None:
                cleaned = name.strip()
                if not cleaned:
                    raise ProxyPoolError("代理名称不能为空")
                entry["name"] = cleaned[:60]
            prev_enabled = entry.get("enabled", True)
            if enabled is not None:
                entry["enabled"] = bool(enabled)
            self._save()

        if entry.get("kind") == "wireguard" and enabled is not None and bool(enabled) != bool(prev_enabled):
            if enabled:
                self.start_entry(pid)
            else:
                self._stop_proc(pid)
        return entry

    def delete_entry(self, pid: str) -> dict | None:
        with self._lock:
            entry = self.get_entry(pid)
            if not entry:
                return None
            self.entries = [e for e in self.entries if e.get("id") != pid]
            self._save()

        self._stop_proc(pid)
        for path in (
            self._wg_file(pid),
            self._runtime_wg_file(pid),
            self._runtime_proxy_file(pid),
            self._runtime_log_file(pid),
        ):
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except OSError:
                pass
        return entry

    def resolve_proxy_config(self, pid: str) -> dict | None:
        entry = self.get_entry(pid)
        if not entry:
            return None
        cfg = {
            "server": entry["server"],
            "username": entry.get("username") or "",
            "password": entry.get("password") or "",
        }
        return cfg

    def public_entry(self, entry: dict, accounts: list[dict] | None = None) -> dict:
        server = entry.get("server") or ""
        bound = []
        for a in (accounts or []):
            ap = a.get("proxy") or {}
            if isinstance(ap, dict) and ap.get("server") == server:
                bound.append({"id": a.get("id"), "label": a.get("label") or a.get("id")})
        return {
            "id": entry.get("id"),
            "kind": entry.get("kind") or "http",
            "name": entry.get("name") or server,
            "server": server,
            "local_port": entry.get("local_port"),
            "endpoint": entry.get("endpoint") or "",
            "key_fingerprint": entry.get("key_fingerprint") or "",
            "username": entry.get("username") or "",
            "has_password": bool(entry.get("password")),
            "enabled": entry.get("enabled", True),
            "running": self.is_running(entry["id"]) if entry.get("kind") == "wireguard" else bool(entry.get("enabled", True)),
            "created_at": entry.get("created_at"),
            "status": dict(entry.get("status") or {}),
            "assigned_accounts": bound,
        }

    def list_public(self, accounts: list[dict] | None = None) -> list[dict]:
        return [self.public_entry(e, accounts) for e in self.entries]

    @staticmethod
    def _probe_proxy(proxy_cfg: dict | None) -> dict:
        t0 = time.monotonic()
        try:
            with request_proxy_context(proxy_cfg) as po, requests.Session() as sess:
                sess.trust_env = False
                resp = sess.get("https://ipinfo.io/json", timeout=10, **po)
                if resp.status_code != 200:
                    resp = sess.get("https://api.ipify.org?format=json", timeout=10, **po)
                resp.raise_for_status()
                info = resp.json() if resp.content else {}
                latency_ms = int(round((time.monotonic() - t0) * 1000))
                return {
                    "ok": True,
                    "exit_ip": str(info.get("ip") or ""),
                    "country": str(info.get("country") or ""),
                    "city": str(info.get("city") or ""),
                    "region": str(info.get("region") or ""),
                    "org": str(info.get("org") or "")[:60],
                    "latency_ms": latency_ms,
                    "checked_at": int(time.time()),
                    "error": "",
                }
        except Exception as exc:  # noqa: BLE001
            # Never print credentials inside error messages.
            return {
                "ok": False,
                "latency_ms": int(round((time.monotonic() - t0) * 1000)),
                "checked_at": int(time.time()),
                "error": f"{type(exc).__name__}: {str(exc).split('http', 1)[0][:120] or '连接失败'}",
            }

    def test_entry(self, pid: str) -> dict:
        entry = self.get_entry(pid)
        if not entry:
            raise ProxyPoolError("代理不存在")
        if entry.get("kind") == "wireguard":
            if not entry.get("enabled", True):
                raise ProxyPoolError("WireGuard 代理已禁用，请先启用再测速")
            if not self.is_running(pid):
                self.start_entry(pid)

        proxy_cfg = self.resolve_proxy_config(pid)
        status = self._probe_proxy(proxy_cfg)
        if not status.get("ok") and entry.get("kind") == "wireguard" and entry.get("enabled", True):
            log.warning("【代理池】WireGuard 隧道 %s 探活失败 (%s)，尝试自动重启重测", entry.get("name"), status.get("error"))
            try:
                self.restart_entry(pid)
                time.sleep(0.4)
                status = self._probe_proxy(proxy_cfg)
            except Exception as exc:  # noqa: BLE001
                log.warning("【代理池】WireGuard 隧道 %s 自动重启失败: %s", entry.get("name"), exc)

        with self._lock:
            target = self.get_entry(pid)
            if target is not None:
                target["status"] = status
                self._save()
                return target
        return entry

    def test_all(self, only_enabled: bool = True) -> list[dict]:
        targets = [e["id"] for e in self.entries if not only_enabled or e.get("enabled", True)]
        if not targets:
            return []
        with ThreadPoolExecutor(max_workers=min(10, len(targets))) as ex:
            return list(ex.map(self.test_entry, targets))

    def pick_proxy(self, accounts: list[dict], *, allow_sharing: bool = False,
                   max_per_proxy: int = MAX_ACCOUNTS_PER_PROXY,
                   exclude_account_id: str | None = None,
                   extra_used_servers: set[str] | None = None) -> dict | None:
        """Select the best enabled pool proxy under the per-proxy cap without mutating store."""
        cap = max(1, int(max_per_proxy)) if allow_sharing else 1
        usage: dict[str, int] = {}
        for e in self.entries:
            srv = str(e.get("server") or "")
            if srv and srv not in usage:
                usage[srv] = count_proxy_accounts(accounts, srv, exclude_account_id=exclude_account_id)
        for srv in (extra_used_servers or ()):
            if srv:
                usage[srv] = usage.get(srv, 0) + 1

        def _score(entry: dict):
            st = entry.get("status") or {}
            ok_val = st.get("ok")
            rank = 0 if ok_val is True else (1 if ok_val is None else 2)
            lat = st.get("latency_ms") if isinstance(st.get("latency_ms"), int) else 99999
            used = usage.get(entry.get("server") or "", 0)
            return (used if allow_sharing else 0, rank, lat, entry.get("created_at") or 0)

        candidates = [
            e for e in self.entries
            if e.get("enabled", True) and usage.get(e.get("server") or "", 0) < cap
        ]
        if not candidates:
            return None
        healthy_cands = [e for e in candidates if (e.get("status") or {}).get("ok") is not False]
        pool = healthy_cands if healthy_cands else candidates
        chosen = min(pool, key=_score)
        cfg = self.resolve_proxy_config(chosen["id"])
        if not cfg:
            return None
        return {
            "id": chosen["id"],
            "name": chosen.get("name") or chosen.get("server") or "",
            "config": cfg,
        }

    def auto_assign(self, store, only_unassigned: bool = True,
                    allow_sharing: bool = False,
                    max_per_proxy: int = MAX_ACCOUNTS_PER_PROXY) -> dict:
        enabled_accounts = [a for a in list(store.accounts) if a.get("enabled", True)]
        targets = [
            a for a in enabled_accounts
            if not only_unassigned or not (a.get("proxy") or {}).get("server")
        ]

        assigned: list[dict] = []
        for acc in targets:
            picked = self.pick_proxy(
                list(store.accounts),
                allow_sharing=allow_sharing,
                max_per_proxy=max_per_proxy,
                exclude_account_id=None if only_unassigned else acc["id"],
            )
            if not picked:
                break
            cfg = picked["config"]
            store.update_account(
                acc["id"],
                proxy=cfg,
                synced_at=0,
                last_keepalive=0,
                checked_at=0,
                proxy_status={},
                ok=None,
            )
            assigned.append({
                "account_id": acc["id"],
                "account_label": acc.get("label") or acc["id"],
                "proxy_id": picked["id"],
                "proxy_name": picked["name"],
                "server": cfg["server"],
            })

        rem = sum(
            1 for a in store.accounts
            if a.get("enabled", True) and not (a.get("proxy") or {}).get("server")
        )
        return {
            "assigned": assigned,
            "assigned_count": len(assigned),
            "remaining_unassigned": rem,
            "max_accounts_per_proxy": MAX_ACCOUNTS_PER_PROXY,
        }
