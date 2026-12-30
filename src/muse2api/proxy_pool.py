"""Built-in WireGuard (wiremux) and HTTP/SOCKS5 Proxy Pool manager."""
from __future__ import annotations

import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import copy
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

from muse2api.proxy import (
    MAX_ACCOUNTS_PER_PROXY,
    count_proxy_accounts,
    normalize_server,
    request_proxy_context,
    split_proxy_url,
)

MIN_ACCOUNTS_PER_PROXY = 1
MAX_ACCOUNTS_PER_PROXY_LIMIT = 1000
DEFAULT_SWEEP_INTERVAL_MINUTES = 5
MIN_SWEEP_INTERVAL_MINUTES = 1
MAX_SWEEP_INTERVAL_MINUTES = 1440
DEFAULT_AUTO_SWITCH_PROXY = True

log = logging.getLogger("muse2api.proxy_pool")

MUSE_SUPPORTED_COUNTRIES = frozenset({"US", "CA", "GB", "AU", "JP", "SG"})

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)

_US_REGION_TIMEZONES = {
    "california": "America/Los_Angeles",
    "washington": "America/Los_Angeles",
    "oregon": "America/Los_Angeles",
    "nevada": "America/Los_Angeles",
    "arizona": "America/Phoenix",
    "colorado": "America/Denver",
    "utah": "America/Denver",
    "texas": "America/Chicago",
    "illinois": "America/Chicago",
    "minnesota": "America/Chicago",
    "missouri": "America/Chicago",
    "georgia": "America/New_York",
    "florida": "America/New_York",
    "new york": "America/New_York",
    "new jersey": "America/New_York",
    "virginia": "America/New_York",
    "massachusetts": "America/New_York",
    "pennsylvania": "America/New_York",
    "north carolina": "America/New_York",
    "ohio": "America/New_York",
    "michigan": "America/New_York",
}

_COUNTRY_TIMEZONES = {
    "US": "America/New_York",
    "CA": "America/Toronto",
    "JP": "Asia/Tokyo",
    "SG": "Asia/Singapore",
    "GB": "Europe/London",
    "AU": "Australia/Sydney",
}


def guess_timezone(country: str = "", region: str = "") -> str:
    """Map country/region metadata to a matching IANA timezone for Muse headers."""
    cc = str(country or "").strip().upper()
    reg = str(region or "").strip().lower()
    if cc == "US" and reg in _US_REGION_TIMEZONES:
        return _US_REGION_TIMEZONES[reg]
    return _COUNTRY_TIMEZONES.get(cc, "America/Los_Angeles")


def is_proxy_quality_eligible(entry: dict) -> bool:
    """Return False when a proxy is disabled or known to have failed IP quality checks."""
    if not entry.get("enabled", True):
        return False
    st = entry.get("status") or {}
    if st.get("ok") is False or st.get("quality_ok") is False:
        return False
    cc = str(st.get("country") or "").strip().upper()
    if cc and cc not in MUSE_SUPPORTED_COUNTRIES:
        return False
    cf_cc = str(st.get("cf_country") or "").strip().upper()
    if cf_cc and cf_cc not in MUSE_SUPPORTED_COUNTRIES:
        return False
    return True


def is_proxy_hard_blocked(entry: dict) -> bool:
    """Return True when a proxy failed a deterministic region, Muse HTTP, or 407 auth check."""
    st = entry.get("status") or {}
    if st.get("ok") is not False and st.get("quality_ok") is not False:
        cc = str(st.get("country") or "").strip().upper()
        cf_cc = str(st.get("cf_country") or "").strip().upper()
        if (cc and cc not in MUSE_SUPPORTED_COUNTRIES) or (cf_cc and cf_cc not in MUSE_SUPPORTED_COUNTRIES):
            return True
        return False
    return ProxyPoolManager._should_auto_disable_status(st)


class ProxyPoolError(ValueError):
    """Domain validation or runtime error in the Proxy Pool."""


def _validate_wg_key(raw_key: str, field_name: str) -> bytes:
    val = raw_key.strip()
    if not val:
        raise ProxyPoolError(f"WireGuard config missing {field_name}")
    if "*" in val:
        raise ProxyPoolError(
            f"{field_name} is masked ({val[:8]}...), use the original key from when the WireGuard config was created"
        )
    try:
        decoded = base64.b64decode(val, validate=True)
    except (binascii.Error, ValueError):
        raise ProxyPoolError(f"{field_name} is not a valid Base64 WireGuard key") from None
    if len(decoded) != 32:
        raise ProxyPoolError(f"{field_name} length is invalid (expected 32-byte key)")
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
        raise ProxyPoolError("WireGuard config is empty")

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
        raise ProxyPoolError("WireGuard config must contain [Interface] and [Peer] sections")

    priv_raw = iface.get("privatekey", "")
    pub_raw = peer.get("publickey", "")
    endpoint = peer.get("endpoint", "").strip()
    if not endpoint:
        raise ProxyPoolError("WireGuard [Peer] is missing Endpoint")

    priv_bytes = _validate_wg_key(priv_raw, "PrivateKey")
    pub_bytes = _validate_wg_key(pub_raw, "PublicKey")
    psk_raw = peer.get("presharedkey", "").strip()
    if psk_raw:
        _validate_wg_key(psk_raw, "PresharedKey")

    addr_v4 = _normalize_ipv4_addresses(iface.get("address", ""))
    keepalive = 25
    raw_ka = peer.get("persistentkeepalive", "").strip()
    if raw_ka:
        try:
            parsed_ka = int(raw_ka)
            keepalive = 0 if parsed_ka <= 0 else max(10, min(300, parsed_ka))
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

    # Match wiremux/src/config.rs: hash PrivateKey + Peer PublicKey + Endpoint host
    # so providers sharing one key pair across endpoints (Surfshark) get distinct slots.
    if endpoint.startswith("[") and "]:" in endpoint:
        endpoint_host = endpoint[1:].split("]:", 1)[0]
    elif ":" in endpoint:
        endpoint_host = endpoint.rsplit(":", 1)[0]
    else:
        endpoint_host = endpoint
    fp_input = (
        priv_bytes
        + b"\0"
        + pub_bytes
        + b"\0"
        + endpoint_host.strip().lower().encode("utf-8")
    )
    key_fingerprint = hashlib.sha256(fp_input).hexdigest()[:16]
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

    _WG_HANDSHAKE_WAIT_SEC = 2.0
    _RECOVERY_BACKOFF_MULTIPLIERS = (1, 2, 6, 12, 48)

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.RLock()
        self.entries: list[dict] = _read_json(cfg.proxies_file, [])
        self._settings_file = os.path.join(cfg.data_dir, "proxy-settings.json")
        self._max_accounts_per_proxy: int
        self._sweep_interval_minutes: int
        self._auto_switch_proxy: bool
        (
            self._max_accounts_per_proxy,
            self._sweep_interval_minutes,
            self._auto_switch_proxy,
        ) = self._load_settings()
        self._wiremux_proc: subprocess.Popen | None = None
        self._wiremux_log_fh: object | None = None
        self._active_wg_ids: set[str] = set()
        self._probing_wg_ids: set[str] = set()
        suffix = hashlib.md5(cfg.data_dir.encode("utf-8")).hexdigest()[:8]
        self._runtime_dir = os.path.join(tempfile.gettempdir(), f"muse2api-wg-{suffix}")

    def _load_settings(self) -> tuple[int, int, bool]:
        max_acc = MAX_ACCOUNTS_PER_PROXY
        sweep_min = DEFAULT_SWEEP_INTERVAL_MINUTES
        auto_switch = DEFAULT_AUTO_SWITCH_PROXY
        raw = _read_json(self._settings_file, {})
        if isinstance(raw, dict):
            val = raw.get("max_accounts_per_proxy")
            if isinstance(val, int) and not isinstance(val, bool) and MIN_ACCOUNTS_PER_PROXY <= val <= MAX_ACCOUNTS_PER_PROXY_LIMIT:
                max_acc = val
            sw = raw.get("sweep_interval_minutes")
            if isinstance(sw, int) and not isinstance(sw, bool) and MIN_SWEEP_INTERVAL_MINUTES <= sw <= MAX_SWEEP_INTERVAL_MINUTES:
                sweep_min = sw
            asw = raw.get("auto_switch_proxy")
            if isinstance(asw, bool):
                auto_switch = asw
        return max_acc, sweep_min, auto_switch

    def _save_settings(self) -> None:
        _write_json(
            self._settings_file,
            {
                "max_accounts_per_proxy": self._max_accounts_per_proxy,
                "sweep_interval_minutes": self._sweep_interval_minutes,
                "auto_switch_proxy": self._auto_switch_proxy,
            },
        )

    @property
    def max_accounts_per_proxy(self) -> int:
        with self._lock:
            return self._max_accounts_per_proxy

    def set_max_accounts_per_proxy(self, value: int) -> int:
        if isinstance(value, bool):
            raise ProxyPoolError(
                f"max_accounts_per_proxy must be between {MIN_ACCOUNTS_PER_PROXY} and {MAX_ACCOUNTS_PER_PROXY_LIMIT}"
            )
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ProxyPoolError("max_accounts_per_proxy must be an integer") from None
        if not (MIN_ACCOUNTS_PER_PROXY <= n <= MAX_ACCOUNTS_PER_PROXY_LIMIT):
            raise ProxyPoolError(
                f"max_accounts_per_proxy must be between {MIN_ACCOUNTS_PER_PROXY} and {MAX_ACCOUNTS_PER_PROXY_LIMIT}"
            )
        with self._lock:
            self._max_accounts_per_proxy = n
            self._save_settings()
            return n

    @property
    def sweep_interval_minutes(self) -> int:
        with self._lock:
            return self._sweep_interval_minutes

    def set_sweep_interval_minutes(self, value: int) -> int:
        if isinstance(value, bool):
            raise ProxyPoolError(
                f"sweep_interval_minutes must be between {MIN_SWEEP_INTERVAL_MINUTES} and {MAX_SWEEP_INTERVAL_MINUTES}"
            )
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ProxyPoolError("sweep_interval_minutes must be an integer") from None
        if not (MIN_SWEEP_INTERVAL_MINUTES <= n <= MAX_SWEEP_INTERVAL_MINUTES):
            raise ProxyPoolError(
                f"sweep_interval_minutes must be between {MIN_SWEEP_INTERVAL_MINUTES} and {MAX_SWEEP_INTERVAL_MINUTES}"
            )
        with self._lock:
            self._sweep_interval_minutes = n
            self._save_settings()
            return n

    @property
    def auto_switch_proxy(self) -> bool:
        with self._lock:
            return self._auto_switch_proxy

    def set_auto_switch_proxy(self, value: bool) -> bool:
        if not isinstance(value, bool):
            raise ProxyPoolError("auto_switch_proxy must be a boolean")
        with self._lock:
            self._auto_switch_proxy = value
            self._save_settings()
            return value

    def _recovery_backoff_sec(self, attempts: int) -> int:
        interval = max(60, self.sweep_interval_minutes * 60)
        idx = min(max(0, attempts), len(self._RECOVERY_BACKOFF_MULTIPLIERS) - 1)
        if idx == 0:
            return max(30, int(interval * 0.8))
        cap = min(86400, max(14400, interval * 12))
        return min(cap, interval * self._RECOVERY_BACKOFF_MULTIPLIERS[idx])

    def _resolve_wiremux_bin(self) -> str:
        default_bin = "wiremux.exe" if os.name == "nt" else "/usr/local/bin/wiremux"
        for attr in ("wiremux_bin", "wireproxy_bin"):
            cand = str(getattr(self.cfg, attr, "") or "").strip()
            if cand:
                return cand
        return default_bin

    def wiremux_available(self) -> bool:
        bin_path = self._resolve_wiremux_bin()
        if not bin_path or not os.path.isfile(bin_path):
            return False
        return True if os.name == "nt" else os.access(bin_path, os.X_OK)

    def wireproxy_available(self) -> bool:
        return self.wiremux_available()

    def _save(self) -> None:
        _write_json(self.cfg.proxies_file, self.entries)

    def _wg_file(self, pid: str) -> str:
        return os.path.join(self.cfg.wireguard_dir, f"{pid}.wg.conf")

    def _runtime_wg_file(self, pid: str) -> str:
        return os.path.join(self._runtime_dir, f"{pid}.wg.conf")

    def _runtime_wiremux_conf(self) -> str:
        return os.path.join(self._runtime_dir, "wiremux.conf")

    def _runtime_wiremux_log(self) -> str:
        return os.path.join(self._runtime_dir, "wiremux.log")

    def _allocate_port(self) -> int:
        start = int(getattr(self.cfg, "wg_port_start", 18801))
        end = int(getattr(self.cfg, "wg_port_end", 18900))
        used = {int(e["local_port"]) for e in self.entries if e.get("local_port")}
        for port in range(start, end + 1):
            if port not in used:
                return port
        raise ProxyPoolError(f"WireGuard local ports exhausted ({start} to {end})")

    def _wiremux_running(self) -> bool:
        proc = self._wiremux_proc
        return proc is not None and proc.poll() is None

    def is_running(self, pid: str) -> bool:
        with self._lock:
            return self._wiremux_running() and pid in self._active_wg_ids

    def _stop_wiremux(self) -> None:
        with self._lock:
            proc = self._wiremux_proc
            fh = self._wiremux_log_fh
            self._wiremux_proc = None
            self._wiremux_log_fh = None
            self._active_wg_ids.clear()
        if proc is not None and proc.poll() is None:
            # Closing stdin triggers graceful shutdown when watch_stdin is enabled.
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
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

    def _write_wiremux_conf(self, enabled_entries: list[dict]) -> str:
        os.makedirs(self._runtime_dir, exist_ok=True)
        bind_host = (os.environ.get("MUSE2API_WG_BIND_HOST") or "").strip()
        if not bind_host:
            bind_host = "0.0.0.0" if os.path.exists("/.dockerenv") else "127.0.0.1"

        conc = int(getattr(self.cfg, "max_concurrency", 1000) or 1000)
        max_conns = max(16000, min(65535, conc * 3))
        lines = [
            f"listen_host {bind_host}",
            "no_auth true",
            "tunnel_dns true",
            "watch_stdin true",
            f"max_conns {max_conns}",
        ]
        for entry in enabled_entries:
            pid = entry["id"]
            src_wg = self._wg_file(pid)
            dst_wg = self._runtime_wg_file(pid)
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
            lines.append(f"listen_wg {port} {wg_conf_ref}")

        conf_path = self._runtime_wiremux_conf()
        fd, tmp = tempfile.mkstemp(prefix=".wiremux.", dir=self._runtime_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as cf:
                cf.write("\n".join(lines) + "\n")
                cf.flush()
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, conf_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return conf_path

    def _sync_wiremux(
        self,
        *,
        wait_ports: list[int] | None = None,
        restart_port: int | None = None,
        start_if_stopped: bool = True,
    ) -> None:
        proc: subprocess.Popen | None = None
        log_path = self._runtime_wiremux_log()
        with self._lock:
            enabled_entries = [
                e for e in self.entries
                if e.get("kind") == "wireguard"
                and (e.get("enabled", True) or e["id"] in self._probing_wg_ids)
                and e.get("local_port")
                and os.path.isfile(self._wg_file(e["id"]))
            ]
            if not enabled_entries:
                self._stop_wiremux()
                return
            if not start_if_stopped and not self._wiremux_running():
                self._active_wg_ids.clear()
                return
            if not self.wiremux_available():
                raise ProxyPoolError("wiremux binary not found, cannot start WireGuard tunnel")

            conf_path = self._write_wiremux_conf(enabled_entries)
            active_ids = {e["id"] for e in enabled_entries}
            reloaded = False

            if self._wiremux_running() and self._wiremux_proc is not None:
                stdin = self._wiremux_proc.stdin
                cmd = f"restart {int(restart_port)}\n" if restart_port else "reload\n"
                if stdin is not None:
                    try:
                        stdin.write(cmd.encode("utf-8"))
                        stdin.flush()
                        proc = self._wiremux_proc
                        reloaded = True
                    except Exception:
                        reloaded = False

            if not reloaded:
                if self._wiremux_proc is not None:
                    self._stop_wiremux()
                fh = open(log_path, "wb")
                try:
                    popen_kwargs: dict = {
                        "stdin": subprocess.PIPE,
                        "stdout": fh,
                        "stderr": fh,
                    }
                    if os.name == "nt":
                        popen_kwargs["creationflags"] = (
                            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        )
                    else:
                        popen_kwargs["start_new_session"] = True
                    proc = subprocess.Popen(
                        [self._resolve_wiremux_bin(), "serve", conf_path],
                        **popen_kwargs,
                    )
                except Exception as exc:
                    fh.close()
                    raise ProxyPoolError(f"Failed to start wiremux: {exc}") from None
                self._wiremux_proc = proc
                self._wiremux_log_fh = fh

            self._active_wg_ids = active_ids

        ports_to_wait = list(wait_ports or [])
        if not ports_to_wait or proc is None:
            return

        # Wait outside the lock for loopback TCP readiness on newly started or restarted ports.
        deadline = time.monotonic() + 2.5
        pending = list(ports_to_wait)
        while pending and time.monotonic() < deadline:
            if proc.poll() is not None:
                rc = proc.returncode
                self._stop_wiremux()
                err_tail = ""
                try:
                    with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                        err_lines = lf.read().strip().splitlines()
                        if err_lines:
                            err_tail = err_lines[-1][:160]
                except Exception:
                    pass
                raise ProxyPoolError(f"wiremux exited early ({err_tail or 'rc=' + str(rc)})")
            still_waiting: list[int] = []
            for port in pending:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                        pass
                except OSError:
                    still_waiting.append(port)
            pending = still_waiting
            if pending:
                time.sleep(0.08)

    def start_entry(self, pid: str) -> None:
        with self._lock:
            entry = self.get_entry(pid)
            if not entry or entry.get("kind") != "wireguard":
                return
            if not entry.get("enabled", True):
                return
            if self.is_running(pid):
                return
            if not os.path.isfile(self._wg_file(pid)):
                raise ProxyPoolError(f"Missing WireGuard config file: {pid}")
            port = int(entry["local_port"])
        self._sync_wiremux(wait_ports=[port])

    def start_all(self) -> None:
        os.makedirs(self.cfg.wireguard_dir, exist_ok=True)
        ports = [
            int(e["local_port"])
            for e in self.entries
            if e.get("kind") == "wireguard"
            and e.get("enabled", True)
            and e.get("local_port")
            and os.path.isfile(self._wg_file(e["id"]))
        ]
        if not ports:
            return
        try:
            self._sync_wiremux(wait_ports=ports)
            log.info("[Proxy Pool] wiremux ready (%d WireGuard tunnel(s) in 1 process)", len(ports))
        except Exception as exc:
            log.warning("[Proxy Pool] Failed to start wiremux tunnels: %s", exc)

    def stop_all(self) -> None:
        self._stop_wiremux()

    def validate_settings_dict(self, raw: dict | None) -> dict[str, int | bool]:
        max_acc = MAX_ACCOUNTS_PER_PROXY
        sweep_min = DEFAULT_SWEEP_INTERVAL_MINUTES
        auto_switch = DEFAULT_AUTO_SWITCH_PROXY
        if isinstance(raw, dict):
            if "max_accounts_per_proxy" in raw and raw["max_accounts_per_proxy"] is not None:
                val = raw["max_accounts_per_proxy"]
                if isinstance(val, bool) or not isinstance(val, int) or not (
                    MIN_ACCOUNTS_PER_PROXY <= val <= MAX_ACCOUNTS_PER_PROXY_LIMIT
                ):
                    raise ProxyPoolError(
                        f"max_accounts_per_proxy must be between {MIN_ACCOUNTS_PER_PROXY} and {MAX_ACCOUNTS_PER_PROXY_LIMIT}"
                    )
                max_acc = val
            if "sweep_interval_minutes" in raw and raw["sweep_interval_minutes"] is not None:
                sw = raw["sweep_interval_minutes"]
                if isinstance(sw, bool) or not isinstance(sw, int) or not (
                    MIN_SWEEP_INTERVAL_MINUTES <= sw <= MAX_SWEEP_INTERVAL_MINUTES
                ):
                    raise ProxyPoolError(
                        f"sweep_interval_minutes must be between {MIN_SWEEP_INTERVAL_MINUTES} and {MAX_SWEEP_INTERVAL_MINUTES}"
                    )
                sweep_min = sw
            if "auto_switch_proxy" in raw and raw["auto_switch_proxy"] is not None:
                asw = raw["auto_switch_proxy"]
                if not isinstance(asw, bool):
                    raise ProxyPoolError("auto_switch_proxy must be a boolean")
                auto_switch = asw
        return {
            "max_accounts_per_proxy": max_acc,
            "sweep_interval_minutes": sweep_min,
            "auto_switch_proxy": auto_switch,
        }

    def export_state(self) -> tuple[list[dict], dict[str, int | bool], dict[str, str]]:
        """Snapshot proxy entries, settings, and WireGuard .wg.conf files for backup."""
        with self._lock:
            entries = copy.deepcopy(self.entries)
            settings: dict[str, int | bool] = {
                "max_accounts_per_proxy": self._max_accounts_per_proxy,
                "sweep_interval_minutes": self._sweep_interval_minutes,
                "auto_switch_proxy": self._auto_switch_proxy,
            }
            wg_files: dict[str, str] = {}
            wg_dir = self.cfg.wireguard_dir
            if os.path.isdir(wg_dir):
                for name in sorted(os.listdir(wg_dir)):
                    if not name.endswith(".wg.conf"):
                        continue
                    full = os.path.join(wg_dir, name)
                    if os.path.islink(full) or not os.path.isfile(full):
                        continue
                    try:
                        with open(full, "r", encoding="utf-8") as fh:
                            wg_files[name] = fh.read()
                    except OSError:
                        continue
            return entries, settings, wg_files

    def replace_state(
        self,
        entries: list[dict],
        settings: dict | None,
        wg_files: dict[str, str],
        *,
        sync_tunnels: bool = True,
    ) -> list[str]:
        """Atomically replace proxy entries, settings, and WireGuard configs, then hot-reload wiremux."""
        validated_settings = self.validate_settings_dict(settings)
        safe_wg: dict[str, str] = {}
        for name, content in (wg_files or {}).items():
            if not re.fullmatch(r"[A-Za-z0-9._-]+\.wg\.conf", str(name)):
                raise ProxyPoolError(f"Invalid WireGuard config filename: {name}")
            safe_wg[str(name)] = str(content)

        warnings: list[str] = []
        with self._lock:
            self._stop_wiremux()
            wg_dir = self.cfg.wireguard_dir
            os.makedirs(wg_dir, exist_ok=True)
            try:
                os.chmod(wg_dir, 0o700)
            except OSError:
                pass
            existing = {
                name
                for name in os.listdir(wg_dir)
                if name.endswith(".wg.conf") and os.path.isfile(os.path.join(wg_dir, name))
            }
            for name, content in safe_wg.items():
                dst = os.path.join(wg_dir, name)
                fd, tmp = tempfile.mkstemp(prefix=".wg-", dir=wg_dir)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(content)
                        fh.flush()
                        os.fsync(fh.fileno())
                    try:
                        os.chmod(tmp, 0o600)
                    except OSError:
                        pass
                    os.replace(tmp, dst)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
            for stale in existing - set(safe_wg.keys()):
                try:
                    os.unlink(os.path.join(wg_dir, stale))
                except OSError:
                    pass

            self.entries = copy.deepcopy(entries)
            self._max_accounts_per_proxy = int(validated_settings["max_accounts_per_proxy"])
            self._sweep_interval_minutes = int(validated_settings["sweep_interval_minutes"])
            self._auto_switch_proxy = bool(validated_settings["auto_switch_proxy"])
            self._save()
            self._save_settings()

            enabled_wg_ports = [
                int(e["local_port"])
                for e in self.entries
                if e.get("kind") == "wireguard"
                and e.get("enabled", True)
                and e.get("local_port")
                and os.path.isfile(self._wg_file(e["id"]))
            ]

        if sync_tunnels and enabled_wg_ports:
            if not self.wiremux_available():
                warnings.append("wiremux binary not found; WireGuard tunnels were restored but not started")
            else:
                try:
                    self._sync_wiremux(wait_ports=enabled_wg_ports)
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"WireGuard tunnels restored with startup warning: {exc}")
        return warnings

    def restart_entry(self, pid: str) -> None:
        entry = self.get_entry(pid)
        if not entry or entry.get("kind") != "wireguard" or not entry.get("enabled", True):
            return
        port = int(entry["local_port"])
        self._sync_wiremux(wait_ports=[port], restart_port=port)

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

    def sync_wireguard_tunnels(
        self,
        wait_ports: list[int] | None = None,
        *,
        start_if_stopped: bool = True,
    ) -> None:
        """Write updated WireGuard configs and sync wiremux once for batch imports."""
        self._sync_wiremux(wait_ports=wait_ports, start_if_stopped=start_if_stopped)

    def add_wireguard(
        self,
        raw_config: str,
        name: str = "",
        *,
        vpn_account_id: str = "",
        vpn_provider: str = "",
        vpn_key_id: str = "",
        vpn_key_name: str = "",
        enabled: bool = True,
        sync_wiremux: bool = True,
    ) -> dict:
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
                        f"Duplicate WireGuard config (same key and endpoint already used by {existing.get('name')})"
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
                "enabled": bool(enabled),
                "created_at": int(time.time()),
                "status": {},
            }
            if vpn_account_id:
                entry["vpn_account_id"] = str(vpn_account_id)
            if vpn_provider:
                entry["vpn_provider"] = str(vpn_provider)
            if vpn_key_id:
                entry["vpn_key_id"] = str(vpn_key_id)
            if vpn_key_name:
                entry["vpn_key_name"] = str(vpn_key_name)
            self.entries.append(entry)
            self._save()

        if enabled and sync_wiremux:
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
                    raise ProxyPoolError(f"Proxy already exists in pool: {norm_server}")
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
                if "already exists" in msg:
                    skipped.append(url)
                else:
                    errors.append(f"Line {idx}: {msg}")
            except ValueError as exc:
                errors.append(f"Line {idx}: {exc}")
        return {"added": added, "skipped": skipped, "errors": errors}

    def update_entry(
        self,
        pid: str,
        name: str | None = None,
        enabled: bool | None = None,
        *,
        sync_wiremux: bool = True,
    ) -> dict | None:
        with self._lock:
            entry = self.get_entry(pid)
            if not entry:
                return None
            if name is not None:
                cleaned = name.strip()
                if not cleaned:
                    raise ProxyPoolError("Proxy name cannot be empty")
                entry["name"] = cleaned[:60]
            prev_enabled = entry.get("enabled", True)
            if enabled is not None:
                entry["enabled"] = bool(enabled)
                if not enabled and isinstance(entry.get("status"), dict) and entry["status"].get("auto_disabled"):
                    entry["status"] = {**entry["status"], "auto_disabled": False}
            self._save()

        if sync_wiremux and entry.get("kind") == "wireguard" and enabled is not None and bool(enabled) != bool(prev_enabled):
            if enabled:
                self.start_entry(pid)
            else:
                self._sync_wiremux(start_if_stopped=False)
        return entry

    def delete_entry(self, pid: str, *, sync_wiremux: bool = True) -> dict | None:
        with self._lock:
            entry = self.get_entry(pid)
            if not entry:
                return None
            self.entries = [e for e in self.entries if e.get("id") != pid]
            self._save()

        if sync_wiremux and entry.get("kind") == "wireguard":
            self._sync_wiremux(start_if_stopped=False)
        for path in (
            self._wg_file(pid),
            self._runtime_wg_file(pid),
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
        st = dict(entry.get("status") or {})
        for legacy_key in ("quality_score", "quality_grade", "recent_fails"):
            st.pop(legacy_key, None)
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
            "status": st,
            "assigned_accounts": bound,
            "vpn_account_id": entry.get("vpn_account_id") or "",
            "vpn_provider": entry.get("vpn_provider") or "",
            "vpn_key_name": entry.get("vpn_key_name") or "",
        }

    def list_public(self, accounts: list[dict] | None = None) -> list[dict]:
        return [self.public_entry(e, accounts) for e in self.entries]

    @staticmethod
    def _probe_proxy(
        proxy_cfg: dict | None,
        *,
        access_probe_cookies: dict | None = None,
    ) -> dict:
        t0 = time.monotonic()
        try:
            with request_proxy_context(proxy_cfg) as po, requests.Session() as sess:
                sess.trust_env = False
                hdrs = {"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
                used_geojs = False
                try:
                    resp = sess.get("https://ipinfo.io/json", headers=hdrs, timeout=10, **po)
                except requests.exceptions.Timeout as exc:
                    try:
                        resp = sess.get("https://get.geojs.io/v1/ip/country.json", headers=hdrs, timeout=10, **po)
                        used_geojs = True
                    except (requests.RequestException, OSError):
                        raise exc from None
                except requests.RequestException as exc:
                    if "407" in str(exc):
                        raise
                    try:
                        resp = sess.get("https://v6.ipinfo.io/json", headers=hdrs, timeout=10, **po)
                    except (requests.RequestException, OSError):
                        # Keep the original IPv4 error instead of masking it with a v6-only host 502.
                        raise exc from None
                if not used_geojs and resp.status_code != 200:
                    resp = sess.get("https://get.geojs.io/v1/ip/country.json", headers=hdrs, timeout=10, **po)
                resp.raise_for_status()
                info = resp.json() if resp.content else {}
                latency_ms = int(round((time.monotonic() - t0) * 1000))

                raw_exit_ip = str(info.get("ip") or "").strip()
                try:
                    exit_ip = str(ipaddress.ip_address(raw_exit_ip)) if raw_exit_ip else ""
                except ValueError:
                    exit_ip = raw_exit_ip
                raw_country = str(info.get("country") or "").strip().upper()
                country = (
                    raw_country
                    if (len(raw_country) == 2 and raw_country.isalpha() and raw_country not in ("XX", "T1"))
                    else ""
                )
                city = str(info.get("city") or "").strip()
                region = str(info.get("region") or "").strip()
                org = str(info.get("org") or "").strip()[:60]

                quality_ok = True
                quality_code = "ok"
                error = ""
                cf_country = ""
                cf_ip = ""
                muse_reachable: bool | None = None
                muse_geo_ok: bool | None = None

                if country and country not in MUSE_SUPPORTED_COUNTRIES:
                    quality_ok = False
                    quality_code = "unsupported_region"
                    error = f"Unsupported country ({country}) for Muse"

                # Secondary edge geo cross-check via Cloudflare trace (best-effort if CF unavailable).
                if quality_ok:
                    try:
                        cf_resp = sess.get(
                            "https://www.cloudflare.com/cdn-cgi/trace",
                            headers=hdrs,
                            timeout=8,
                            **po,
                        )
                        if cf_resp.status_code == 200 and isinstance(getattr(cf_resp, "text", None), str):
                            for line in cf_resp.text.splitlines():
                                if line.startswith("ip="):
                                    cand_ip = line.split("=", 1)[1].strip()
                                    try:
                                        cf_ip = str(ipaddress.ip_address(cand_ip))
                                    except ValueError:
                                        pass
                                elif line.startswith("loc="):
                                    cand = line.split("=", 1)[1].strip().upper()
                                    if len(cand) == 2 and cand.isalpha():
                                        cf_country = cand
                    except Exception:  # noqa: BLE001
                        cf_country = ""
                    if cf_ip and (not exit_ip or (":" in cf_ip and ":" not in exit_ip)):
                        exit_ip = cf_ip
                    if cf_country and not country:
                        country = cf_country
                    if cf_country and cf_country not in MUSE_SUPPORTED_COUNTRIES:
                        quality_ok = False
                        quality_code = "geo_mismatch"
                        error = f"Geo mismatch ({cf_country} not supported by Muse)"
                    elif not country:
                        quality_ok = False
                        quality_code = "country_unknown"
                        error = "Could not determine proxy country"

                # Verify muse.ai itself is reachable over this proxy (not blocked/403/5xx).
                if quality_ok:
                    try:
                        m_resp = sess.get(
                            "https://muse.ai/",
                            headers=hdrs,
                            timeout=8,
                            allow_redirects=False,
                            **po,
                        )
                        if 200 <= int(m_resp.status_code) < 400:
                            muse_reachable = True
                        else:
                            muse_reachable = False
                            quality_ok = False
                            quality_code = "muse_blocked"
                            error = f"muse.ai unreachable (HTTP {m_resp.status_code})"
                    except Exception:  # noqa: BLE001
                        muse_reachable = False
                        quality_ok = False
                        quality_code = "muse_blocked"
                        error = "muse.ai unreachable through proxy"

                # Live Meta /access geo-gate probe when an unactivated probe session cookie is supplied.
                if quality_ok and access_probe_cookies and access_probe_cookies.get("hatch_sess"):
                    probe_ck = "; ".join(
                        f"{k}={v}"
                        for k, v in access_probe_cookies.items()
                        if v and k not in ("hatch_vml", "hatch_gw")
                    )
                    try:
                        a_resp = sess.get(
                            "https://muse.ai/access",
                            headers={**hdrs, "Cookie": probe_ck},
                            timeout=8,
                            allow_redirects=False,
                            **po,
                        )
                        if a_resp.status_code == 200:
                            body = getattr(a_resp, "text", "") or ""
                            if (
                                '"isGeoGated":true' in body
                                or '\\"isGeoGated\\":true' in body
                                or "isn’t available in your country" in body
                                or "isn't available in your country" in body
                            ):
                                muse_geo_ok = False
                                quality_ok = False
                                quality_code = "muse_geo_blocked"
                                error = "Proxy IP blocked by Muse region check"
                            elif '"isGeoGated":false' in body or '\\"isGeoGated\\":false' in body:
                                muse_geo_ok = True
                        elif a_resp.status_code in (301, 302, 303, 307, 308):
                            loc = str(a_resp.headers.get("Location") or "")
                            if "/access/waitlist" in loc:
                                muse_geo_ok = False
                                quality_ok = False
                                quality_code = "muse_geo_blocked"
                                error = "Proxy IP blocked by Muse region check"
                            elif "/access/verification" in loc or loc.rstrip("/") == "https://muse.ai":
                                muse_geo_ok = True
                    except Exception:  # noqa: BLE001
                        pass

                return {
                    "ok": bool(quality_ok),
                    "reachable": True,
                    "quality_ok": bool(quality_ok),
                    "quality_code": quality_code,
                    "exit_ip": exit_ip,
                    "country": country,
                    "cf_country": cf_country,
                    "city": city,
                    "region": region,
                    "org": org,
                    "muse_reachable": muse_reachable,
                    "muse_geo_ok": muse_geo_ok,
                    "latency_ms": latency_ms,
                    "checked_at": int(time.time()),
                    "error": error,
                    "auto_disabled": False,
                }
        except Exception as exc:  # noqa: BLE001
            # Never print credentials inside error messages.
            return {
                "ok": False,
                "reachable": False,
                "quality_ok": False,
                "quality_code": "unreachable",
                "latency_ms": int(round((time.monotonic() - t0) * 1000)),
                "checked_at": int(time.time()),
                "error": f"{type(exc).__name__}: {str(exc).split('http', 1)[0][:120] or 'Connection failed'}",
                "auto_disabled": False,
            }

    def mark_bad(
        self,
        identifier: str,
        reason: str,
        *,
        quality_code: str = "muse_geo_blocked",
        disable: bool = True,
    ) -> dict | None:
        """Mark a proxy (by id or server URL) as failed IP quality and optionally disable it."""
        stop_pid: str | None = None
        with self._lock:
            target = self.get_entry(identifier) or self.find_by_server(identifier)
            if target is None:
                return None
            prev_st = dict(target.get("status") or {})
            prev_st.update({
                "ok": False,
                "quality_ok": False,
                "quality_code": quality_code,
                "error": str(reason or "Proxy failed IP quality check")[:160],
                "checked_at": int(time.time()),
                "auto_disabled": bool(disable),
            })
            if quality_code == "muse_geo_blocked":
                prev_st["muse_geo_ok"] = False
            for legacy_key in ("quality_score", "quality_grade", "recent_fails"):
                prev_st.pop(legacy_key, None)
            target["status"] = prev_st
            if disable and target.get("enabled", True):
                target["enabled"] = False
                if target.get("kind") == "wireguard":
                    stop_pid = target["id"]
            self._save()
        if stop_pid:
            self._sync_wiremux(start_if_stopped=False)
        return target

    @staticmethod
    def _is_transient_probe_failure(status: dict) -> bool:
        """True for network blips worth retrying; False for deterministic auth/geo blocks."""
        if status.get("ok"):
            return False
        err = str(status.get("error") or "")
        if "407" in err:
            return False
        if not status.get("reachable", status.get("ok")):
            return True
        if status.get("quality_code") == "muse_blocked":
            if err == "muse.ai unreachable through proxy":
                return True
            m = re.search(r"\(HTTP (\d{3})\)", err)
            if m and (m.group(1) == "429" or m.group(1).startswith("5")):
                return True
        return False

    @classmethod
    def _should_auto_disable_status(cls, status: dict) -> bool:
        """Hard-disable only on deterministic region/Muse HTTP blocks or proxy 407 auth errors."""
        if status.get("ok") is True:
            return False
        if cls._is_transient_probe_failure(status):
            return False
        return status.get("quality_code") != "country_unknown"

    @classmethod
    def _is_recoverable_status(cls, status: dict) -> bool:
        """True for transient network/GeoIP failures or rotating-VPN geo shifts, never auth or Muse /access blocks."""
        if status.get("ok"):
            return False
        code = status.get("quality_code")
        if code in ("country_unknown", "unsupported_region", "geo_mismatch"):
            return True
        if code in ("unreachable", "muse_blocked"):
            return cls._is_transient_probe_failure(status)
        return False

    @classmethod
    def _is_recoverable_auto_disabled(cls, entry: dict) -> bool:
        """True for auto-disabled proxies eligible for background recovery probing."""
        if entry.get("enabled", True):
            return False
        st = entry.get("status") or {}
        if st.get("auto_disabled") is not True:
            return False
        return cls._is_recoverable_status(st)

    def test_entry(
        self,
        pid: str,
        *,
        auto_disable_bad: bool = True,
        access_probe_cookies: dict | None = None,
    ) -> dict:
        entry = self.get_entry(pid)
        if not entry:
            raise ProxyPoolError("Proxy not found")
        if entry.get("kind") == "wireguard":
            if not entry.get("enabled", True):
                raise ProxyPoolError("WireGuard proxy is disabled, enable it before testing")
            if not self.is_running(pid):
                self.start_entry(pid)

        was_enabled = bool(entry.get("enabled", True))
        proxy_cfg = self.resolve_proxy_config(pid)
        status = self._probe_proxy(proxy_cfg, access_probe_cookies=access_probe_cookies)
        if self._is_transient_probe_failure(status):
            if entry.get("kind") == "wireguard" and entry.get("enabled", True):
                if not status.get("reachable", status.get("ok")):
                    log.warning("WireGuard tunnel %s probe failed (%s), restarting and retrying", entry.get("name"), status.get("error"))
                    try:
                        self.restart_entry(pid)
                        time.sleep(self._WG_HANDSHAKE_WAIT_SEC)
                        status = self._probe_proxy(proxy_cfg, access_probe_cookies=access_probe_cookies)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("WireGuard tunnel %s auto-restart failed: %s", entry.get("name"), exc)
                else:
                    log.warning("WireGuard tunnel %s muse.ai check failed transiently, retrying once", entry.get("name"))
                    time.sleep(1.0)
                    status = self._probe_proxy(proxy_cfg, access_probe_cookies=access_probe_cookies)
            elif entry.get("kind") != "wireguard":
                for retry_idx, delay in enumerate((1.0, 2.0), 1):
                    log.warning(
                        "Proxy %s probe failed transiently (%s), retrying (%d/2)",
                        entry.get("name"), status.get("error"), retry_idx,
                    )
                    time.sleep(delay)
                    status = self._probe_proxy(proxy_cfg, access_probe_cookies=access_probe_cookies)
                    if not self._is_transient_probe_failure(status):
                        break

        stop_after = False
        with self._lock:
            target = self.get_entry(pid)
            if target is not None:
                # Never clobber a concurrent quarantine/disable with a stale ok=True probe result.
                if was_enabled and not target.get("enabled", True) and status.get("ok"):
                    result = target
                else:
                    if auto_disable_bad and self._should_auto_disable_status(status):
                        status["auto_disabled"] = True
                        target["enabled"] = False
                        stop_after = target.get("kind") == "wireguard"
                        log.warning(
                            "Proxy %s (%s) auto-disabled after IP quality check failed: %s",
                            target.get("name"), target.get("server"), status.get("error"),
                        )
                    elif not status.get("ok"):
                        log.warning(
                            "Proxy %s (%s) probe warning (kept enabled): %s",
                            target.get("name"), target.get("server"), status.get("error"),
                        )
                    target["status"] = status
                    self._save()
                    result = target
            else:
                result = entry
        if stop_after:
            self._sync_wiremux(start_if_stopped=False)
        return result

    def test_entries(
        self,
        pids: list[str],
        *,
        auto_disable_bad: bool = True,
        access_probe_cookies: dict | None = None,
    ) -> list[dict]:
        targets = [pid for pid in pids if pid]
        if not targets:
            return []
        if len(targets) == 1:
            return [
                self.test_entry(
                    targets[0],
                    auto_disable_bad=auto_disable_bad,
                    access_probe_cookies=access_probe_cookies,
                )
            ]
        with ThreadPoolExecutor(max_workers=min(10, len(targets))) as ex:
            return list(
                ex.map(
                    lambda tid: self.test_entry(
                        tid,
                        auto_disable_bad=auto_disable_bad,
                        access_probe_cookies=access_probe_cookies,
                    ),
                    targets,
                )
            )

    def test_all(
        self,
        only_enabled: bool = True,
        *,
        auto_disable_bad: bool = True,
        access_probe_cookies: dict | None = None,
    ) -> list[dict]:
        targets = [e["id"] for e in self.entries if not only_enabled or e.get("enabled", True)]
        return self.test_entries(
            targets,
            auto_disable_bad=auto_disable_bad,
            access_probe_cookies=access_probe_cookies,
        )

    def recover_auto_disabled(
        self,
        *,
        access_probe_cookies: dict | None = None,
    ) -> list[dict]:
        """Re-probe proxies auto-disabled by transient errors with exponential backoff and re-enable healthy ones."""
        now = time.time()
        candidates: list[tuple[str, str, dict, int]] = []
        wg_ids: set[str] = set()
        wg_ports: list[int] = []
        with self._lock:
            for e in self.entries:
                if not self._is_recoverable_auto_disabled(e):
                    continue
                st = e.get("status") or {}
                attempts = int(st.get("recovery_attempts") or 0)
                backoff = self._recovery_backoff_sec(attempts)
                checked_at = float(st.get("checked_at") or 0)
                if checked_at and (now - checked_at) < backoff:
                    continue
                pid = e["id"]
                kind = e.get("kind") or "http"
                if kind == "wireguard":
                    if not e.get("local_port") or not os.path.isfile(self._wg_file(pid)):
                        continue
                    wg_ids.add(pid)
                    wg_ports.append(int(e["local_port"]))
                cfg = self.resolve_proxy_config(pid)
                if cfg:
                    candidates.append((pid, kind, cfg, attempts))
            if not candidates:
                return []
            if wg_ids:
                self._probing_wg_ids.update(wg_ids)

        wg_ready = False
        recovered: list[dict] = []
        try:
            if wg_ids:
                try:
                    self._sync_wiremux(wait_ports=wg_ports, start_if_stopped=True)
                    time.sleep(self._WG_HANDSHAKE_WAIT_SEC)
                    wg_ready = True
                except ProxyPoolError as exc:
                    log.warning("[Proxy Pool] Could not start WireGuard tunnels for recovery probe: %s", exc)

            active_candidates = [
                item for item in candidates
                if item[1] != "wireguard" or wg_ready
            ]
            if not active_candidates:
                return []

            def _probe_one(item: tuple[str, str, dict, int]) -> tuple[str, int, dict]:
                pid, _, cfg, attempts = item
                return pid, attempts, self._probe_proxy(cfg, access_probe_cookies=access_probe_cookies)

            if len(active_candidates) == 1:
                probe_results = [_probe_one(active_candidates[0])]
            else:
                with ThreadPoolExecutor(max_workers=min(10, len(active_candidates))) as ex:
                    probe_results = list(ex.map(_probe_one, active_candidates))

            with self._lock:
                changed = False
                for pid, prev_attempts, status in probe_results:
                    target = self.get_entry(pid)
                    if not target or not self._is_recoverable_auto_disabled(target):
                        continue
                    changed = True
                    if status.get("ok") is True:
                        target["enabled"] = True
                        target["status"] = status
                        recovered.append(target)
                        log.info(
                            "Proxy %s (%s) auto-recovered (exit=%s %s, %sms)",
                            target.get("name"),
                            target.get("server"),
                            status.get("exit_ip") or "?",
                            status.get("country") or "?",
                            status.get("latency_ms"),
                        )
                    else:
                        status["auto_disabled"] = True
                        if self._is_recoverable_status(status):
                            status["recovery_attempts"] = prev_attempts + 1
                        target["status"] = status
                if changed:
                    self._save()
            return recovered
        finally:
            if wg_ids:
                with self._lock:
                    self._probing_wg_ids.difference_update(wg_ids)
                recovered_wg_ids = {e["id"] for e in recovered if e.get("kind") == "wireguard"}
                if not wg_ready or recovered_wg_ids != wg_ids:
                    try:
                        self._sync_wiremux(start_if_stopped=False)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("[Proxy Pool] WireGuard recovery cleanup sync failed: %s", exc)

    def pick_proxy(self, accounts: list[dict], *, allow_sharing: bool = False,
                   max_per_proxy: int | None = None,
                   exclude_account_id: str | None = None,
                   extra_used_servers: set[str] | None = None,
                   exclude_servers: set[str] | None = None) -> dict | None:
        """Select the best enabled, quality-eligible pool proxy under the per-proxy cap."""
        limit = self.max_accounts_per_proxy if max_per_proxy is None else int(max_per_proxy)
        cap = max(1, limit) if allow_sharing else 1
        excluded = {str(s).strip() for s in (exclude_servers or ()) if s}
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
            rank = 0 if st.get("ok") is True else 1
            lat = st.get("latency_ms") if isinstance(st.get("latency_ms"), int) else 99999
            used = usage.get(entry.get("server") or "", 0)
            return (used if allow_sharing else 0, rank, lat, entry.get("created_at") or 0)

        candidates = [
            e for e in self.entries
            if is_proxy_quality_eligible(e)
            and (e.get("server") or "") not in excluded
            and usage.get(e.get("server") or "", 0) < cap
        ]
        if not candidates:
            return None
        chosen = min(candidates, key=_score)
        cfg = self.resolve_proxy_config(chosen["id"])
        if not cfg:
            return None
        return {
            "id": chosen["id"],
            "name": chosen.get("name") or chosen.get("server") or "",
            "config": cfg,
        }

    def auto_assign(self, store, only_unassigned: bool = True,
                    allow_sharing: bool = True,
                    max_per_proxy: int | None = None,
                    exclude_account_ids: set[str] | None = None) -> dict:
        limit = max(1, self.max_accounts_per_proxy if max_per_proxy is None else int(max_per_proxy))
        cap = limit if allow_sharing else 1
        excluded_ids = set(exclude_account_ids or ())
        accounts_snap = list(store.accounts)
        enabled_accounts = [
            a for a in accounts_snap
            if a.get("enabled", True) and a.get("id") not in excluded_ids
        ]
        targets = [
            a for a in enabled_accounts
            if not only_unassigned or not (a.get("proxy") or {}).get("server")
        ]

        # Build server usage counts and eligible proxy snapshots once to avoid O(M*P*N) scans.
        usage: dict[str, int] = {}
        for a in accounts_snap:
            ap = a.get("proxy")
            if isinstance(ap, dict):
                srv = str(ap.get("server") or "").strip()
                if srv:
                    usage[srv] = usage.get(srv, 0) + 1

        eligible: list[tuple[dict, dict, int, int, int]] = []
        with self._lock:
            for e in self.entries:
                if not is_proxy_quality_eligible(e):
                    continue
                srv = str(e.get("server") or "").strip()
                if not srv:
                    continue
                cfg = self.resolve_proxy_config(e["id"])
                if not cfg:
                    continue
                st = e.get("status") or {}
                rank = 0 if st.get("ok") is True else 1
                lat = st.get("latency_ms") if isinstance(st.get("latency_ms"), int) else 99999
                created_at = int(e.get("created_at") or 0)
                eligible.append((e, cfg, rank, lat, created_at))

        assigned: list[dict] = []
        batch_updates: list[tuple[str, dict]] = []
        for acc in targets:
            old_srv = "" if only_unassigned else str((acc.get("proxy") or {}).get("server") or "").strip()
            best = None
            best_key = None
            for e, cfg, rank, lat, created_at in eligible:
                srv = cfg["server"]
                eff_used = usage.get(srv, 0) - (1 if (not only_unassigned and srv == old_srv) else 0)
                if eff_used >= cap:
                    continue
                key = (eff_used if allow_sharing else 0, rank, lat, created_at)
                if best_key is None or key < best_key:
                    best_key = key
                    best = (e, cfg)
            if best is None:
                break
            chosen_entry, cfg = best
            new_srv = cfg["server"]
            if not only_unassigned and old_srv:
                usage[old_srv] = max(0, usage.get(old_srv, 0) - 1)
            usage[new_srv] = usage.get(new_srv, 0) + 1
            batch_updates.append((
                acc["id"],
                {
                    "proxy": cfg,
                    "synced_at": 0,
                    "last_keepalive": 0,
                    "checked_at": 0,
                    "proxy_status": {},
                    "ok": None,
                },
            ))
            assigned.append({
                "account_id": acc["id"],
                "account_label": acc.get("label") or acc["id"],
                "proxy_id": chosen_entry["id"],
                "proxy_name": chosen_entry.get("name") or chosen_entry.get("server") or "",
                "server": new_srv,
            })

        if batch_updates:
            if callable(getattr(type(store), "bulk_update_accounts", None)):
                store.bulk_update_accounts(batch_updates)
            else:
                for aid, fields in batch_updates:
                    store.update_account(aid, **fields)

        rem = sum(
            1 for a in store.accounts
            if a.get("enabled", True) and not (a.get("proxy") or {}).get("server")
        )
        return {
            "assigned": assigned,
            "assigned_count": len(assigned),
            "remaining_unassigned": rem,
            "max_accounts_per_proxy": limit,
        }
