"""Built-in Cloudflare Tunnel (cloudflared) manager with 2 clean modes:
1. Quick Tunnel (free 1-click trycloudflare.com with live DNS propagation check)
2. Custom Domain via 1-click Cloudflare Login (auto create tunnel + auto route DNS)
"""
from __future__ import annotations

import base64
from collections import deque
import json
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

log = logging.getLogger("muse2api.tunnel")

CLOUDFLARED_RELEASE_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download"
QUICK_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
LOGIN_URL_RE = re.compile(r"https://dash\.cloudflare\.com/argotunnel\S+", re.IGNORECASE)
HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_BINARY_BYTES = 1_000_000
START_CONNECT_TIMEOUT_SECS = 45.0
LOGIN_TIMEOUT_SECS = 300.0
DNS_CHECK_INTERVAL_SECS = 3.0
DNS_WAIT_TIMEOUT_SECS = 90.0


def normalize_hostname(raw: str) -> str:
    """Normalize a user-entered domain/URL (e.g. https://muse.example.com/v1 -> muse.example.com)."""
    text = (raw or "").strip()
    if not text:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ValueError("Custom domain contains invalid characters")
    if "://" in text:
        parsed = urlparse(text)
        host = (parsed.hostname or "").strip().lower()
    else:
        host = text.split("/", 1)[0].split(":", 1)[0].strip().lower()
    host = host.rstrip(".")
    if not host or host in LOOPBACK_HOSTS or not HOSTNAME_RE.match(host):
        raise ValueError("Invalid domain name, use a hostname like api.example.com")
    return host


def parse_cert_pem_info(cert_path: str) -> dict[str, str] | None:
    """Validate a Cloudflare cert.pem file and return non-secret metadata (zone_id, account_id)."""
    if not cert_path or not os.path.isfile(cert_path):
        return None
    try:
        with open(cert_path, encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return None
    m = re.search(
        r"-----BEGIN ARGO TUNNEL TOKEN-----\s*(.*?)\s*-----END ARGO TUNNEL TOKEN-----",
        raw,
        re.DOTALL,
    )
    if not m:
        # Tolerate valid PEM even if header format evolves, as long as file is non-empty
        if "-----BEGIN" in raw and len(raw) > 100:
            return {"zone_id": "", "account_id": ""}
        return None
    try:
        b64 = re.sub(r"\s+", "", m.group(1))
        payload = json.loads(base64.b64decode(b64).decode("utf-8"))
        if isinstance(payload, dict):
            return {
                "zone_id": str(payload.get("zoneID") or ""),
                "account_id": str(payload.get("accountID") or ""),
            }
    except Exception:  # noqa: BLE001
        return {"zone_id": "", "account_id": ""}
    return None


def cloudflared_asset_spec(
    system_name: str | None = None,
    machine_name: str | None = None,
) -> tuple[str, str, str]:
    """Return (release_asset_name, archive_kind, target_exe_name) for the current OS/arch."""
    sys_name = (system_name or platform.system()).lower()
    arch = (machine_name or platform.machine()).lower()

    if sys_name == "darwin":
        if arch in ("arm64", "aarch64"):
            return ("cloudflared-darwin-arm64.tgz", "tgz", "cloudflared")
        if arch in ("x86_64", "amd64"):
            return ("cloudflared-darwin-amd64.tgz", "tgz", "cloudflared")
        raise RuntimeError(f"Unsupported macOS architecture for cloudflared: {arch}")

    if sys_name == "windows":
        if arch in ("x86", "i386", "i686"):
            return ("cloudflared-windows-386.exe", "raw", "cloudflared.exe")
        return ("cloudflared-windows-amd64.exe", "raw", "cloudflared.exe")

    if sys_name == "linux":
        if arch in ("x86_64", "amd64"):
            return ("cloudflared-linux-amd64", "raw", "cloudflared")
        if arch in ("aarch64", "arm64"):
            return ("cloudflared-linux-arm64", "raw", "cloudflared")
        if arch.startswith("armv7") or arch == "armhf":
            return ("cloudflared-linux-armhf", "raw", "cloudflared")
        if arch.startswith("arm"):
            return ("cloudflared-linux-arm", "raw", "cloudflared")
        if arch in ("i386", "i686", "x86"):
            return ("cloudflared-linux-386", "raw", "cloudflared")
        raise RuntimeError(f"Unsupported Linux architecture for cloudflared: {arch}")

    raise RuntimeError(f"Unsupported operating system for cloudflared: {sys_name}")


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def check_hostname_dns_ready(hostname: str) -> bool:
    """Return True once hostname resolves in Cloudflare DoH (or local DNS fallback)."""
    host = (hostname or "").strip().lower()
    if not host:
        return False
    try:
        req = urllib.request.Request(
            f"https://cloudflare-dns.com/dns-query?name={host}&type=A",
            headers={"Accept": "application/dns-json", "User-Agent": "muse2api-tunnel/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5, context=_ssl_context()) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
            if data.get("Status") == 0 and data.get("Answer"):
                return True
            return False
    except Exception:  # noqa: BLE001
        pass
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return True
    except OSError:
        return False


def _popen_kwargs(env: dict[str, str]) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _terminate_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return

    if os.name == "nt":
        try:
            proc.terminate()
        except OSError:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass

    try:
        proc.wait(timeout=3.5)
        return
    except Exception:  # noqa: BLE001
        pass

    if os.name == "nt":
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=2.0)
    except Exception:  # noqa: BLE001
        pass


def _friendly_cf_route_error(raw: str) -> str:
    low = (raw or "").lower()
    if "zone" in low and ("not" in low or "mismatch" in low or "match" in low or "does not" in low):
        return "Domain does not belong to the Cloudflare zone you authorized, sign in again and select the matching domain"
    if "unauthorized" in low or "authentication" in low or "origin cert" in low or "invalid token" in low:
        return "Cloudflare authorization expired or invalid, please sign in to Cloudflare again"
    if "already exists" in low:
        return "A conflicting DNS record already exists on Cloudflare for this hostname"
    clean = " ".join((raw or "").split())
    return clean[:220] or "Failed to configure Cloudflare DNS route"


class TunnelManager:
    """Thread-safe manager for built-in Cloudflare Tunnel (Quick Free & Cloudflare Login Domain)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.RLock()
        self._download_lock = threading.Lock()
        self._gen = 0
        self._login_gen = 0
        self._proc: subprocess.Popen | None = None
        self._login_proc: subprocess.Popen | None = None
        self._start_timer: threading.Timer | None = None
        self._login_timer: threading.Timer | None = None

        # Persisted settings
        self._mode: str = "quick"  # "quick" | "domain"
        self._hostname: str = ""
        self._tunnel_id: str = ""
        self._tunnel_name: str = ""
        self._allow_remote_admin: bool = False
        self._auto_start: bool = False

        # Runtime tunnel state
        self._status: str = "stopped"  # stopped | downloading | starting | waiting_dns | running | error
        self._active_mode: str = ""
        self._active_hostname: str = ""
        self._quick_url: str = ""
        self._dns_ready: bool = False
        self._connected_at: float | None = None
        self._error: str = ""
        self._download_bytes: int = 0
        self._download_total: int = 0
        self._logs: deque[str] = deque(maxlen=30)

        # Runtime Cloudflare OAuth login state
        self._login_status: str = "idle"  # idle | downloading | waiting | error
        self._login_url: str = ""
        self._login_error: str = ""

        self._load_config()

    @property
    def config_file(self) -> str:
        return os.path.join(self.cfg.data_dir, "tunnel.json")

    @property
    def cf_dir(self) -> str:
        return os.path.join(self.cfg.data_dir, "tunnel-cf")

    @property
    def cert_path(self) -> str:
        return os.path.join(self.cf_dir, "cert.pem")

    @property
    def cred_path(self) -> str:
        return os.path.join(self.cf_dir, "credentials.json")

    @property
    def managed_bin_dir(self) -> str:
        sys_tag = platform.system().lower() or os.name
        arch_tag = (platform.machine().lower() or "unknown").replace("/", "_")
        return os.path.join(self.cfg.data_dir, "bin", f"{sys_tag}-{arch_tag}")

    @property
    def managed_bin_path(self) -> str:
        exe = "cloudflared.exe" if os.name == "nt" else "cloudflared"
        return os.path.join(self.managed_bin_dir, exe)

    @property
    def local_target(self) -> str:
        return f"http://127.0.0.1:{self.cfg.port}"

    def _load_config(self) -> None:
        path = self.config_file
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return
            mode = str(raw.get("mode") or "quick").strip().lower()
            self._mode = mode if mode in ("quick", "domain") else "quick"
            host = str(raw.get("hostname") or "").strip()
            if host:
                try:
                    self._hostname = normalize_hostname(host)
                except ValueError:
                    self._hostname = ""
            self._tunnel_id = str(raw.get("tunnel_id") or "").strip()
            self._tunnel_name = str(raw.get("tunnel_name") or "").strip()
            self._allow_remote_admin = bool(raw.get("allow_remote_admin", False))
            self._auto_start = bool(raw.get("auto_start", False))
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to load tunnel config %s: %s", path, exc)

    def _save_config_locked(self) -> None:
        os.makedirs(self.cfg.data_dir, exist_ok=True)
        payload = {
            "mode": self._mode,
            "hostname": self._hostname,
            "tunnel_id": self._tunnel_id,
            "tunnel_name": self._tunnel_name,
            "allow_remote_admin": self._allow_remote_admin,
            "auto_start": self._auto_start,
        }
        tmp = self.config_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.config_file)

    def find_binary(self) -> tuple[str, str]:
        """Return (binary_path, source) where source is env, managed, system, or missing."""
        configured = str(getattr(self.cfg, "cloudflared_bin", "") or "").strip()
        if configured and os.path.isfile(configured):
            return configured, "env"
        managed = self.managed_bin_path
        if os.path.isfile(managed):
            return managed, "managed"
        found = shutil.which("cloudflared")
        if found and os.path.isfile(found):
            return found, "system"
        return "", "missing"

    def ensure_binary(self, is_cancelled=None, for_login: bool = False) -> str:
        """Return an existing cloudflared binary path or download the official release binary."""
        path, _ = self.find_binary()
        if path:
            return path

        with self._download_lock:
            path, _ = self.find_binary()
            if path:
                return path
            if is_cancelled and is_cancelled():
                raise RuntimeError("Tunnel operation cancelled")

            asset_name, archive_kind, exe_name = cloudflared_asset_spec()
            url = f"{CLOUDFLARED_RELEASE_BASE}/{asset_name}"
            os.makedirs(self.managed_bin_dir, exist_ok=True)
            dst = os.path.join(self.managed_bin_dir, exe_name)
            tmp_download = os.path.join(self.managed_bin_dir, f"{asset_name}.part.{os.getpid()}")
            tmp_bin = os.path.join(self.managed_bin_dir, f"{exe_name}.tmp.{os.getpid()}")

            with self._lock:
                if for_login:
                    self._login_status = "downloading"
                    self._login_error = ""
                else:
                    self._status = "downloading"
                    self._error = ""
                self._download_bytes = 0
                self._download_total = 0
                self._logs.append(f"Downloading {asset_name} from Cloudflare official releases...")

            log.info("[tunnel] Downloading cloudflared from %s", url)
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "muse2api-tunnel/1.0"},
                )
                with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    with self._lock:
                        self._download_total = max(0, total)
                    downloaded = 0
                    with open(tmp_download, "wb") as out:
                        while True:
                            if is_cancelled and is_cancelled():
                                raise RuntimeError("Tunnel operation cancelled")
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            out.write(chunk)
                            downloaded += len(chunk)
                            with self._lock:
                                self._download_bytes = downloaded

                if archive_kind == "tgz":
                    extracted = False
                    with tarfile.open(tmp_download, "r:gz") as tf:
                        for member in tf.getmembers():
                            if member.isfile() and os.path.basename(member.name) == "cloudflared":
                                src_f = tf.extractfile(member)
                                if src_f is None:
                                    continue
                                with src_f, open(tmp_bin, "wb") as dst_f:
                                    shutil.copyfileobj(src_f, dst_f)
                                extracted = True
                                break
                    if not extracted:
                        raise RuntimeError("cloudflared binary not found inside downloaded archive")
                else:
                    os.replace(tmp_download, tmp_bin)
                    tmp_download = ""

                size = os.path.getsize(tmp_bin)
                if size < MIN_BINARY_BYTES:
                    raise RuntimeError(f"Downloaded cloudflared binary is unexpectedly small ({size} bytes)")

                if os.name != "nt":
                    mode = os.stat(tmp_bin).st_mode
                    os.chmod(tmp_bin, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                os.replace(tmp_bin, dst)
                tmp_bin = ""

                if platform.system().lower() == "darwin":
                    try:
                        subprocess.run(
                            ["xattr", "-d", "com.apple.quarantine", dst],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                            check=False,
                        )
                    except OSError:
                        pass

                with self._lock:
                    self._logs.append(f"cloudflared ready ({size // (1024 * 1024)} MB)")
                log.info("[tunnel] Installed cloudflared at %s (%d bytes)", dst, size)
                return dst
            finally:
                for p in (tmp_download, tmp_bin):
                    if p and os.path.exists(p):
                        try:
                            os.remove(p)
                        except OSError:
                            pass

    def _is_stale(self, gen: int) -> bool:
        with self._lock:
            return gen != self._gen

    def _is_login_stale(self, login_gen: int) -> bool:
        with self._lock:
            return login_gen != self._login_gen

    def _cancel_start_timer_locked(self) -> None:
        if self._start_timer is not None:
            try:
                self._start_timer.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._start_timer = None

    def _cancel_login_timer_locked(self) -> None:
        if self._login_timer is not None:
            try:
                self._login_timer.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._login_timer = None

    # ------------------------- Cloudflare 1-Click Login -------------------------
    def start_cf_login(self) -> dict[str, Any]:
        """Start `cloudflared tunnel login` in a staging HOME and surface its OAuth URL."""
        with self._lock:
            self._login_gen += 1
            login_gen = self._login_gen
            old_proc = self._login_proc
            self._login_proc = None
            self._cancel_login_timer_locked()
            bin_path, _ = self.find_binary()
            self._login_status = "waiting" if bin_path else "downloading"
            self._login_url = ""
            self._login_error = ""

        if old_proc is not None:
            _terminate_proc(old_proc)

        threading.Thread(
            target=self._cf_login_worker,
            args=(login_gen,),
            name=f"muse2api-cf-login-{login_gen}",
            daemon=True,
        ).start()
        return self.status()

    def cancel_cf_login(self) -> dict[str, Any]:
        with self._lock:
            self._login_gen += 1
            proc = self._login_proc
            self._login_proc = None
            self._cancel_login_timer_locked()
            self._login_status = "idle"
            self._login_url = ""
            self._login_error = ""
        if proc is not None:
            _terminate_proc(proc)
        return self.status()

    def logout_cf(self) -> dict[str, Any]:
        """Disconnect Cloudflare certificate and clear cached local named tunnel credentials."""
        self.cancel_cf_login()
        stop_needed = False
        with self._lock:
            running_mode = self._active_mode or self._mode
            if running_mode == "domain" and self._status in ("downloading", "starting", "waiting_dns", "running"):
                stop_needed = True
        if stop_needed:
            self.stop()

        with self._lock:
            for p in (self.cert_path, self.cred_path):
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            self._tunnel_id = ""
            self._tunnel_name = ""
            self._save_config_locked()
            return self.status()

    def _on_login_timeout(self, login_gen: int) -> None:
        proc_to_kill: subprocess.Popen | None = None
        with self._lock:
            if login_gen != self._login_gen or self._login_status != "waiting":
                return
            self._login_status = "error"
            self._login_error = "Cloudflare login timed out, please try again"
            self._login_url = ""
            proc_to_kill = self._login_proc
            self._login_proc = None
            self._login_timer = None
        if proc_to_kill is not None:
            _terminate_proc(proc_to_kill)

    def _cf_login_worker(self, login_gen: int) -> None:
        try:
            bin_path = self.ensure_binary(
                is_cancelled=lambda: self._is_login_stale(login_gen),
                for_login=True,
            )
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if login_gen != self._login_gen:
                    return
                self._login_status = "error"
                self._login_error = f"Failed to install cloudflared: {exc}"
            return

        if self._is_login_stale(login_gen):
            return

        # Stage login in an isolated HOME so canceling never clobbers an existing cert.pem
        staging_home = os.path.join(self.cf_dir, f"login-stage-{os.getpid()}-{login_gen}")
        os.makedirs(staging_home, exist_ok=True)
        try:
            env = dict(os.environ)
            env["NO_AUTOUPDATE"] = "true"
            env["HOME"] = staging_home
            env["USERPROFILE"] = staging_home
            # Prevent Linux xdg-open from spawning noise in headless containers
            env["BROWSER"] = "true"

            cmd = [bin_path, "tunnel", "--no-autoupdate", "login"]
            with self._lock:
                if login_gen != self._login_gen:
                    return
                self._login_status = "waiting"
                self._login_error = ""

            proc = subprocess.Popen(cmd, **_popen_kwargs(env))
            stale = False
            with self._lock:
                if login_gen != self._login_gen:
                    stale = True
                else:
                    self._login_proc = proc
                    self._cancel_login_timer_locked()
                    timer = threading.Timer(LOGIN_TIMEOUT_SECS, self._on_login_timeout, args=(login_gen,))
                    timer.daemon = True
                    timer.start()
                    self._login_timer = timer
            if stale:
                _terminate_proc(proc)
                return

            last_err_line = ""
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if self._is_login_stale(login_gen):
                    break
                line = raw_line.strip()
                if not line:
                    continue
                m = LOGIN_URL_RE.search(line)
                with self._lock:
                    if login_gen != self._login_gen:
                        break
                    if m:
                        self._login_url = m.group(0).rstrip(".,)")
                    self._logs.append(line[:280])
                low = line.lower()
                if "err" in low or "fail" in low:
                    last_err_line = line

            rc = proc.wait()
            staged_cert = os.path.join(staging_home, ".cloudflared", "cert.pem")
            if self._is_login_stale(login_gen):
                return

            if rc == 0 and parse_cert_pem_info(staged_cert) is not None:
                os.makedirs(self.cf_dir, exist_ok=True)
                try:
                    os.chmod(self.cf_dir, 0o700)
                except OSError:
                    pass
                tmp_cert = self.cert_path + ".tmp"
                shutil.copyfile(staged_cert, tmp_cert)
                try:
                    os.chmod(tmp_cert, 0o600)
                except OSError:
                    pass
                os.replace(tmp_cert, self.cert_path)
                # Clear cached tunnel credentials because user may have authorized a different domain/account
                with self._lock:
                    if login_gen != self._login_gen:
                        return
                    self._cancel_login_timer_locked()
                    self._login_proc = None
                    if os.path.exists(self.cred_path):
                        try:
                            os.remove(self.cred_path)
                        except OSError:
                            pass
                    self._tunnel_id = ""
                    self._tunnel_name = ""
                    if self._status in ("stopped", "error"):
                        self._mode = "domain"
                    self._save_config_locked()
                    self._login_status = "idle"
                    self._login_url = ""
                    self._login_error = ""
                    self._logs.append("Cloudflare account authorized successfully")
                log.info("[tunnel] Cloudflare cert.pem saved")
            else:
                with self._lock:
                    if login_gen != self._login_gen:
                        return
                    self._cancel_login_timer_locked()
                    self._login_proc = None
                    if self._login_status != "error":
                        self._login_status = "error"
                        self._login_error = last_err_line[:200] or f"Cloudflare login failed (code {rc})"
                    self._login_url = ""
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if login_gen != self._login_gen:
                    return
                self._cancel_login_timer_locked()
                self._login_proc = None
                self._login_status = "error"
                self._login_error = f"Cloudflare login error: {exc}"
                self._login_url = ""
        finally:
            shutil.rmtree(staging_home, ignore_errors=True)

    # ------------------------- Config & Tunnel Lifecycle -------------------------
    def update_config(
        self,
        *,
        mode: str | None = None,
        hostname: str | None = None,
        allow_remote_admin: bool | None = None,
        auto_start: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if mode is not None:
                clean_mode = mode.strip().lower()
                if clean_mode not in ("quick", "domain"):
                    raise ValueError("Tunnel mode must be 'quick' or 'domain'")
                self._mode = clean_mode

            if hostname is not None:
                self._hostname = normalize_hostname(hostname)

            if allow_remote_admin is not None:
                self._allow_remote_admin = bool(allow_remote_admin)

            if auto_start is not None:
                self._auto_start = bool(auto_start)

            self._save_config_locked()
            return self.status()

    def start(
        self,
        *,
        mode: str | None = None,
        hostname: str | None = None,
        allow_remote_admin: bool | None = None,
        auto_start: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            new_mode = self._mode
            if mode is not None:
                clean_mode = mode.strip().lower()
                if clean_mode not in ("quick", "domain"):
                    raise ValueError("Tunnel mode must be 'quick' or 'domain'")
                new_mode = clean_mode

            new_hostname = self._hostname if hostname is None else normalize_hostname(hostname)
            if new_mode == "domain":
                if parse_cert_pem_info(self.cert_path) is None:
                    raise ValueError("Sign in to Cloudflare first before starting Custom Domain mode")
                if not new_hostname:
                    raise ValueError("Enter a domain name such as api.yourdomain.com")

            self._mode = new_mode
            self._hostname = new_hostname
            if allow_remote_admin is not None:
                self._allow_remote_admin = bool(allow_remote_admin)
            if auto_start is not None:
                self._auto_start = bool(auto_start)
            self._save_config_locked()

            self._gen += 1
            gen = self._gen
            old_proc = self._proc
            self._proc = None
            self._cancel_start_timer_locked()

            self._active_mode = new_mode
            self._active_hostname = new_hostname
            self._quick_url = ""
            self._dns_ready = False
            self._connected_at = None
            self._error = ""
            self._download_bytes = 0
            self._download_total = 0
            self._logs.clear()
            bin_path, _ = self.find_binary()
            self._status = "starting" if bin_path else "downloading"

        if old_proc is not None:
            _terminate_proc(old_proc)

        threading.Thread(
            target=self._worker_loop,
            args=(gen, new_mode, new_hostname),
            name=f"muse2api-tunnel-{gen}",
            daemon=True,
        ).start()
        return self.status()

    def start_if_configured(self) -> bool:
        with self._lock:
            if not self._auto_start:
                return False
            if self._mode == "domain" and (not self._hostname or parse_cert_pem_info(self.cert_path) is None):
                return False
        try:
            self.start()
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("[tunnel] Auto-start failed: %s", exc)
            return False

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._gen += 1
            proc = self._proc
            self._proc = None
            self._cancel_start_timer_locked()
            self._status = "stopped"
            self._active_mode = ""
            self._active_hostname = ""
            self._quick_url = ""
            self._dns_ready = False
            self._connected_at = None
            self._error = ""
            self._download_bytes = 0
            self._download_total = 0

        if proc is not None:
            _terminate_proc(proc)
        return self.status()

    def stop_all(self) -> None:
        self.cancel_cf_login()
        self.stop()

    def export_state(self) -> tuple[dict[str, Any], dict[str, bytes]]:
        """Snapshot tunnel settings and Cloudflare credential files for backup."""
        with self._lock:
            cfg = {
                "mode": self._mode,
                "hostname": self._hostname,
                "tunnel_id": self._tunnel_id,
                "tunnel_name": self._tunnel_name,
                "allow_remote_admin": self._allow_remote_admin,
                "auto_start": self._auto_start,
            }
            cf_files: dict[str, bytes] = {}
            for name, path in (("cert.pem", self.cert_path), ("credentials.json", self.cred_path)):
                if os.path.isfile(path) and not os.path.islink(path):
                    try:
                        with open(path, "rb") as fh:
                            cf_files[name] = fh.read()
                    except OSError:
                        continue
            return cfg, cf_files

    def replace_state(
        self,
        config: dict[str, Any] | None,
        cf_files: dict[str, bytes] | None,
        *,
        allow_stop_running: bool = True,
    ) -> list[str]:
        """Replace tunnel settings and Cloudflare credential files cleanly."""
        raw = config if isinstance(config, dict) else {}
        mode = str(raw.get("mode") or "quick").strip().lower()
        mode = mode if mode in ("quick", "domain") else "quick"
        host = str(raw.get("hostname") or "").strip()
        if host:
            try:
                host = normalize_hostname(host)
            except ValueError:
                host = ""
        tunnel_id = str(raw.get("tunnel_id") or "").strip()
        tunnel_name = str(raw.get("tunnel_name") or "").strip()
        allow_remote_admin = bool(raw.get("allow_remote_admin", False))
        auto_start = bool(raw.get("auto_start", False))

        safe_cf: dict[str, bytes] = {}
        for name, data in (cf_files or {}).items():
            if name in ("cert.pem", "credentials.json") and isinstance(data, (bytes, bytearray)):
                safe_cf[name] = bytes(data)

        cur_cfg, cur_cf = self.export_state()
        next_cfg = {
            "mode": mode,
            "hostname": host,
            "tunnel_id": tunnel_id,
            "tunnel_name": tunnel_name,
            "allow_remote_admin": allow_remote_admin,
            "auto_start": auto_start,
        }
        changed = (cur_cfg != next_cfg) or (cur_cf != safe_cf)
        warnings: list[str] = []

        with self._lock:
            is_running = self._status not in ("stopped", "error") or self._proc is not None
        if changed and is_running:
            if allow_stop_running:
                self.stop_all()
            else:
                warnings.append(
                    "Tunnel configuration restored while tunnel is active; restart the tunnel to apply changes"
                )

        with self._lock:
            if safe_cf:
                os.makedirs(self.cf_dir, exist_ok=True)
                try:
                    os.chmod(self.cf_dir, 0o700)
                except OSError:
                    pass
            for name, target in (("cert.pem", self.cert_path), ("credentials.json", self.cred_path)):
                if name in safe_cf:
                    tmp = f"{target}.tmp.{os.getpid()}"
                    try:
                        with open(tmp, "wb") as fh:
                            fh.write(safe_cf[name])
                            fh.flush()
                            os.fsync(fh.fileno())
                        try:
                            os.chmod(tmp, 0o600)
                        except OSError:
                            pass
                        os.replace(tmp, target)
                    finally:
                        if os.path.exists(tmp):
                            try:
                                os.unlink(tmp)
                            except OSError:
                                pass
                elif os.path.isfile(target):
                    try:
                        os.unlink(target)
                    except OSError:
                        pass

            self._mode = mode
            self._hostname = host
            self._tunnel_id = tunnel_id
            self._tunnel_name = tunnel_name
            self._allow_remote_admin = allow_remote_admin
            self._auto_start = auto_start
            self._save_config_locked()
        return warnings

    def _on_start_timeout(self, gen: int) -> None:
        proc_to_kill: subprocess.Popen | None = None
        with self._lock:
            if gen != self._gen or self._status != "starting":
                return
            self._status = "error"
            self._error = "Timed out waiting for Cloudflare Tunnel connection"
            self._active_mode = ""
            self._active_hostname = ""
            self._quick_url = ""
            proc_to_kill = self._proc
            self._proc = None
            self._start_timer = None
        if proc_to_kill is not None:
            _terminate_proc(proc_to_kill)

    def _run_cf_cli(self, cmd: list[str], env: dict[str, str], timeout: float = 30.0) -> tuple[int, str]:
        kwargs = _popen_kwargs(env)
        kwargs.pop("bufsize", None)
        res = subprocess.run(cmd, timeout=timeout, **kwargs)
        return res.returncode, (res.stdout or "").strip()

    def _ensure_named_tunnel(self, gen: int, bin_path: str, env: dict[str, str], hostname: str) -> str:
        """Ensure a Cloudflare named tunnel exists locally and route DNS for hostname."""
        os.makedirs(self.cf_dir, exist_ok=True)

        def create_fresh_tunnel() -> str:
            if self._is_stale(gen):
                raise RuntimeError("Tunnel operation cancelled")
            tname = f"muse2api-{secrets.token_hex(4)}"
            tmp_cred = f"{self.cred_path}.tmp.{os.getpid()}.{gen}"
            cmd = [
                bin_path, "tunnel",
                "--no-autoupdate",
                "--origincert", self.cert_path,
                "create",
                "--output", "json",
                "--cred-file", tmp_cred,
                tname,
            ]
            with self._lock:
                if gen != self._gen:
                    raise RuntimeError("Tunnel operation cancelled")
                self._logs.append(f"Creating Cloudflare tunnel {tname}...")
            try:
                rc, out = self._run_cf_cli(cmd, env, timeout=30.0)
                if self._is_stale(gen):
                    raise RuntimeError("Tunnel operation cancelled")
                if rc != 0:
                    raise RuntimeError(_friendly_cf_route_error(out))
                tid = ""
                if os.path.isfile(tmp_cred):
                    try:
                        os.chmod(tmp_cred, 0o600)
                    except OSError:
                        pass
                    try:
                        with open(tmp_cred, encoding="utf-8") as f:
                            cred = json.load(f)
                        tid = str(cred.get("TunnelID") or "").strip()
                    except Exception:  # noqa: BLE001
                        tid = ""
                if not tid:
                    m = re.search(r'"id"\s*:\s*"([0-9a-f-]{36})"', out, re.IGNORECASE)
                    if m:
                        tid = m.group(1)
                if not tid:
                    raise RuntimeError("Failed to read created Cloudflare tunnel ID")
                with self._lock:
                    if gen != self._gen:
                        raise RuntimeError("Tunnel operation cancelled")
                    if os.path.isfile(tmp_cred):
                        os.replace(tmp_cred, self.cred_path)
                    self._tunnel_id = tid
                    self._tunnel_name = tname
                    self._save_config_locked()
                return tid
            finally:
                if os.path.exists(tmp_cred):
                    try:
                        os.remove(tmp_cred)
                    except OSError:
                        pass

        with self._lock:
            tid = self._tunnel_id
        if not tid or not os.path.isfile(self.cred_path):
            tid = create_fresh_tunnel()

        def route_dns(target_id: str) -> tuple[int, str]:
            if self._is_stale(gen):
                raise RuntimeError("Tunnel operation cancelled")
            cmd = [
                bin_path, "tunnel",
                "--no-autoupdate",
                "--origincert", self.cert_path,
                "route", "dns",
                "--overwrite-dns",
                target_id,
                hostname,
            ]
            with self._lock:
                if gen != self._gen:
                    raise RuntimeError("Tunnel operation cancelled")
                self._logs.append(f"Configuring Cloudflare DNS route for {hostname}...")
            return self._run_cf_cli(cmd, env, timeout=30.0)

        rc, out = route_dns(tid)
        if self._is_stale(gen):
            raise RuntimeError("Tunnel operation cancelled")
        if rc != 0:
            low = out.lower()
            # If the cached tunnel was deleted in Cloudflare dashboard, recreate once automatically
            if "not found" in low or "does not exist" in low or "could not find" in low:
                tid = create_fresh_tunnel()
                rc, out = route_dns(tid)
                if self._is_stale(gen):
                    raise RuntimeError("Tunnel operation cancelled")
        if rc != 0:
            raise RuntimeError(_friendly_cf_route_error(out))
        with self._lock:
            if gen != self._gen:
                raise RuntimeError("Tunnel operation cancelled")
            self._logs.append(f"DNS CNAME configured for {hostname}")
        return tid

    def _dns_wait_loop(self, gen: int, hostname: str) -> None:
        deadline = time.monotonic() + DNS_WAIT_TIMEOUT_SECS
        while True:
            with self._lock:
                if gen != self._gen or self._status != "waiting_dns":
                    return
            if check_hostname_dns_ready(hostname):
                with self._lock:
                    if gen != self._gen or self._status != "waiting_dns":
                        return
                    self._dns_ready = True
                    self._status = "running"
                    self._logs.append(f"DNS resolved, public tunnel ready: https://{hostname}")
                    log.info("[tunnel] Quick Tunnel DNS ready: https://%s", hostname)
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc_to_kill: subprocess.Popen | None = None
                with self._lock:
                    if gen != self._gen or self._status != "waiting_dns":
                        return
                    self._status = "error"
                    self._error = "Timed out waiting for Cloudflare Tunnel connection"
                    self._active_mode = ""
                    self._active_hostname = ""
                    self._quick_url = ""
                    self._dns_ready = False
                    self._connected_at = None
                    proc_to_kill = self._proc
                    self._proc = None
                if proc_to_kill is not None:
                    _terminate_proc(proc_to_kill)
                return
            time.sleep(min(DNS_CHECK_INTERVAL_SECS, remaining))

    def _worker_loop(self, gen: int, mode: str, hostname: str) -> None:
        try:
            bin_path = self.ensure_binary(is_cancelled=lambda: self._is_stale(gen))
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if gen != self._gen:
                    return
                self._status = "error"
                self._error = f"Failed to install cloudflared: {exc}"
                self._active_mode = ""
                self._active_hostname = ""
                self._logs.append(self._error)
            log.warning("[tunnel] Install error: %s", exc)
            return

        if self._is_stale(gen):
            return

        env = dict(os.environ)
        env["NO_AUTOUPDATE"] = "true"
        env["TUNNEL_NO_PRECHECKS"] = "true"

        with self._lock:
            if gen != self._gen:
                return
            self._status = "starting"
            self._error = ""

        if mode == "domain":
            try:
                tunnel_id = self._ensure_named_tunnel(gen, bin_path, env, hostname)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    if gen != self._gen:
                        return
                    self._status = "error"
                    self._error = str(exc)
                    self._active_mode = ""
                    self._active_hostname = ""
                    self._logs.append(self._error)
                log.warning("[tunnel] Domain setup error: %s", exc)
                return
            if self._is_stale(gen):
                return
            cmd = [
                bin_path, "tunnel",
                "--no-autoupdate",
                "--protocol", "http2",
                "--origincert", self.cert_path,
                "run",
                "--cred-file", self.cred_path,
                "--url", self.local_target,
                tunnel_id,
            ]
        else:
            cmd = [
                bin_path, "tunnel",
                "--no-autoupdate",
                "--protocol", "http2",
                "--url", self.local_target,
            ]

        try:
            proc = subprocess.Popen(cmd, **_popen_kwargs(env))
        except OSError as exc:
            with self._lock:
                if gen != self._gen:
                    return
                self._status = "error"
                self._error = f"Failed to start cloudflared: {exc}"
                self._active_mode = ""
                self._active_hostname = ""
                self._logs.append(self._error)
            return

        stale_proc = False
        with self._lock:
            if gen != self._gen:
                stale_proc = True
            else:
                self._proc = proc
                self._cancel_start_timer_locked()
                timer = threading.Timer(START_CONNECT_TIMEOUT_SECS, self._on_start_timeout, args=(gen,))
                timer.daemon = True
                timer.start()
                self._start_timer = timer
        if stale_proc:
            _terminate_proc(proc)
            return

        detected_err = ""
        edge_registered = False
        dns_watcher_started = False
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if self._is_stale(gen):
                    break
                line = raw_line.strip()
                if not line:
                    continue
                start_dns_host = ""
                with self._lock:
                    if gen != self._gen:
                        break
                    self._logs.append(line[:280])
                    if "Registered tunnel connection" in line:
                        edge_registered = True
                    if mode == "quick":
                        m = QUICK_URL_RE.search(line)
                        if m:
                            self._quick_url = m.group(0).rstrip("/")
                        if self._quick_url and edge_registered and not dns_watcher_started:
                            dns_watcher_started = True
                            self._connected_at = self._connected_at or time.time()
                            self._error = ""
                            self._cancel_start_timer_locked()
                            self._status = "waiting_dns"
                            start_dns_host = urlparse(self._quick_url).hostname or ""
                            log.info("[tunnel] Quick Tunnel edge registered, checking DNS for %s", start_dns_host)
                    else:
                        if edge_registered and self._status != "running":
                            self._status = "running"
                            self._dns_ready = True
                            self._connected_at = self._connected_at or time.time()
                            self._error = ""
                            self._cancel_start_timer_locked()
                            log.info("[tunnel] Custom Domain Tunnel live: https://%s", hostname)

                    low = line.lower()
                    if "unauthorized" in low and ("tunnel" in low or "cert" in low):
                        detected_err = "Cloudflare authorization expired or invalid, please sign in to Cloudflare again"
                    elif "failed to request quick tunnel" in low:
                        detected_err = "Failed to create Cloudflare Quick Tunnel, check network connection"

                if start_dns_host:
                    threading.Thread(
                        target=self._dns_wait_loop,
                        args=(gen, start_dns_host),
                        name=f"muse2api-tunnel-dns-{gen}",
                        daemon=True,
                    ).start()
        except Exception as exc:  # noqa: BLE001
            detected_err = detected_err or str(exc)

        rc = proc.wait()
        with self._lock:
            if gen != self._gen:
                return
            self._cancel_start_timer_locked()
            self._proc = None
            if self._status != "error":
                self._status = "error"
                self._error = detected_err or f"Cloudflare Tunnel exited unexpectedly (code {rc})"
            self._active_mode = ""
            self._active_hostname = ""
            self._quick_url = ""
            self._dns_ready = False
            self._connected_at = None

    def is_active(self) -> bool:
        with self._lock:
            return self._status in ("starting", "waiting_dns", "running")

    def active_public_url(self) -> str:
        """Return active public root URL (without /v1) when live and DNS-ready, else empty string."""
        with self._lock:
            if self._status != "running":
                return ""
            mode = self._active_mode or self._mode
            if mode == "quick":
                return self._quick_url
            host = self._active_hostname or self._hostname
            return f"https://{host}" if host else ""

    def _display_public_url_locked(self) -> str:
        if self._status not in ("waiting_dns", "running"):
            return ""
        mode = self._active_mode or self._mode
        if mode == "quick":
            return self._quick_url
        host = self._active_hostname or self._hostname
        return f"https://{host}" if host else ""

    def should_block_remote_admin(self) -> bool:
        """True whenever built-in tunnel is starting/waiting/running and remote admin is disabled."""
        with self._lock:
            return self._status in ("starting", "waiting_dns", "running") and not self._allow_remote_admin

    def active_hosts(self) -> set[str]:
        hosts: set[str] = set()
        with self._lock:
            q_host = (urlparse(self._quick_url).hostname or "").strip().lower() if self._quick_url else ""
            d_host = (self._active_hostname or self._hostname).strip().lower()
        for h in (q_host, d_host):
            if h and h not in LOOPBACK_HOSTS:
                hosts.add(h)
        return hosts

    def is_tunneled_request(self, headers: dict[str, str]) -> bool:
        """Detect whether a request arrived through Cloudflare Tunnel rather than loopback."""
        if headers.get("cf-connecting-ip") or headers.get("cf-ray") or headers.get("cf-visitor"):
            return True
        raw_host = (headers.get("host") or "").strip().lower()
        if not raw_host:
            return False
        if raw_host.startswith("["):
            host = raw_host[1:].split("]", 1)[0]
        else:
            host = raw_host.split(":", 1)[0]
        if host in LOOPBACK_HOSTS:
            return False
        if host.endswith(".trycloudflare.com"):
            return True
        return host in self.active_hosts()

    def status(self) -> dict[str, Any]:
        bin_path, bin_source = self.find_binary()
        cert_info = parse_cert_pem_info(self.cert_path)
        with self._lock:
            pub = self._display_public_url_locked()
            pid = self._proc.pid if (self._proc is not None and self._proc.poll() is None) else None
            return {
                "status": self._status,
                "mode": self._mode,
                "public_url": pub,
                "api_base_url": f"{pub}/v1" if pub else "",
                "hostname": self._hostname,
                "dns_ready": self._dns_ready,
                "cf_authenticated": cert_info is not None,
                "cf_login_status": self._login_status,
                "cf_login_url": self._login_url,
                "cf_login_error": self._login_error,
                "allow_remote_admin": self._allow_remote_admin,
                "auto_start": self._auto_start,
                "local_target": self.local_target,
                "binary_installed": bool(bin_path),
                "binary_path": bin_path,
                "binary_source": bin_source,
                "download_bytes": self._download_bytes,
                "download_total": self._download_total,
                "connected_at": int(self._connected_at) if self._connected_at else None,
                "pid": pid,
                "error": self._error,
                "logs": list(self._logs)[-15:],
            }
