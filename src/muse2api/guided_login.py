"""Guided Muse.ai login using an isolated Chromium session over CDP & WebSocket."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Coroutine
import urllib.request
from urllib.parse import urlparse
import uuid

from muse2api.proxy import (
    HTTPProxyRelay,
    MAX_ACCOUNTS_PER_PROXY,
    preflight_proxy,
    proxy_capacity_error,
    public_proxy,
)

log = logging.getLogger("muse2api.guided_login")

MUSE_LOGIN_URL = "https://muse.ai/"
MAX_CONCURRENT_BROWSE_SESSIONS = 4
MAX_CONCURRENT_LOGIN_SESSIONS = 10
_EPHEMERAL_AUTH_COOKIES = frozenset({
    "hatch_native_auth_csrf",
    "hatch_native_auth_state",
    "hatch_native_auth_temp",
    "hatch_native_auth_save_login",
    "hatch_native_auth_provider_sso",
    "hatch_native_auth_provider_disclosure",
    "hatch_native_auth_provider_completion",
    "oauth_csrf_token",
    "hatch_post_login_oauth_url",
})


def build_seed_cookies(
    cookies: dict[str, str] | None,
    expires: dict[str, int] | None = None,
    site_host: str = "muse.ai",
) -> list[dict[str, Any]]:
    """Build CDP Network.setCookie payloads for pre-seeding an account session."""
    host = str(site_host or "muse.ai").strip().lstrip(".").lower() or "muse.ai"
    now = time.time()
    out: list[dict[str, Any]] = []
    for name, value in (cookies or {}).items():
        if not name or not value or name in _EPHEMERAL_AUTH_COOKIES:
            continue
        exp_val: float | None = None
        raw_exp = (expires or {}).get(name)
        if raw_exp:
            try:
                num = float(raw_exp)
                if num > 0:
                    exp_val = num if num > now + 300 else (now + 300)
            except (TypeError, ValueError):
                exp_val = None
        if name.startswith("__Host-"):
            item: dict[str, Any] = {
                "name": name,
                "value": str(value),
                "url": f"https://{host}/",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "sameSite": "Strict",
            }
            if exp_val is not None:
                item["expires"] = exp_val
            out.append(item)
            continue
        for dom in (f".{host}", host):
            item = {
                "name": name,
                "value": str(value),
                "domain": dom,
                "path": "/",
                "secure": True,
            }
            if exp_val is not None:
                item["expires"] = exp_val
            out.append(item)
    return out


def is_running_in_docker() -> bool:
    """Detect whether the server is executing inside a container."""
    if Path("/.dockerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="ignore")
        return any(token in cgroup for token in ("docker", "containerd", "kubepods"))
    except OSError:
        return False


def detect_chromium(configured_path: str = "") -> str | None:
    """Locate a local Chrome or Chromium executable."""
    candidates: list[str] = []
    for raw in (configured_path, os.environ.get("MUSE2API_CHROMIUM")):
        if raw and str(raw).strip():
            candidates.append(str(raw).strip())

    if sys.platform == "darwin":
        candidates.extend([
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ])
    elif sys.platform.startswith("linux"):
        candidates.extend([
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "chromium",
            "chromium-browser",
            "google-chrome",
            "google-chrome-stable",
        ])
    elif os.name == "nt":
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_key)
            if base:
                candidates.append(
                    str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
                )
        for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
            base = os.environ.get(env_key)
            if base:
                candidates.append(
                    str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
                )

    for candidate in candidates:
        resolved = shutil.which(candidate) if os.sep not in candidate else candidate
        if resolved and Path(resolved).is_file():
            return resolved
    return None


def allocate_ephemeral_port() -> int:
    """Reserve a free localhost TCP port for Chrome CDP."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_muse_page_url(url: str, host: str = "muse.ai") -> bool:
    """Return True when a page URL belongs to the target host (default muse.ai)."""
    target = str(host or "muse.ai").strip().lstrip(".").lower()
    try:
        parsed_host = (urlparse(str(url or "").strip()).hostname or "").lower()
    except Exception:
        return False
    return parsed_host == target or parsed_host.endswith("." + target)


def extract_muse_cookies(
    cdp_cookies: list[dict[str, Any]], host: str = "muse.ai"
) -> tuple[dict[str, str], dict[str, int], bool]:
    """Filter CDP Storage.getCookies output down to target host cookies and expiry times."""
    target = str(host or "muse.ai").strip().lstrip(".").lower()
    cookies: dict[str, str] = {}
    cookies_exp: dict[str, int] = {}
    for item in cdp_cookies or []:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "").strip().lstrip(".").lower()
        if domain != target and not domain.endswith("." + target):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        value = str(item.get("value") or "")
        # Prefer the first matching cookie if duplicates exist (Chrome orders most-specific first)
        if name in cookies:
            continue
        cookies[name] = value
        try:
            exp = int(float(item.get("expires", -1)))
        except (TypeError, ValueError):
            exp = -1
        if exp > 0:
            cookies_exp[name] = exp
    ok = bool(cookies.get("hatch_sess"))
    return cookies, cookies_exp, ok


class SimpleCDPClient:
    """Minimal synchronous browser-level CDP WebSocket client for Storage.getCookies."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        self.ws_url = ws_url
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._next_id = 1

    def connect(self) -> None:
        parsed = urlparse(self.ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        sock = socket.create_connection((host, port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._sock = sock

        import base64

        sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {sec_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        sock.sendall(req.encode("ascii"))
        header = self._read_until(b"\r\n\r\n")
        first_line = header.split(b"\r\n", 1)[0]
        if b"101" not in first_line:
            raise RuntimeError(f"CDP WebSocket handshake failed: {first_line!r}")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _read_until(self, marker: bytes) -> bytes:
        assert self._sock is not None
        while True:
            idx = self._buf.find(marker)
            if idx != -1:
                end = idx + len(marker)
                out = bytes(self._buf[:end])
                del self._buf[:end]
                return out
            chunk = self._sock.recv(4096)
            if not chunk:
                raise EOFError("CDP socket closed during handshake")
            self._buf.extend(chunk)

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("CDP socket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        assert self._sock is not None
        first_byte = 0x80 | (opcode & 0x0F)
        length = len(payload)
        mask_key = os.urandom(4)
        header = bytearray([first_byte])
        if length < 126:
            header.append(0x80 | length)
        elif length <= 0xFFFF:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _read_message(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:
                raise EOFError("CDP WebSocket closed by Chromium")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8")

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        message = json.dumps(
            {"id": req_id, "method": method, "params": params or {}},
            separators=(",", ":"),
        ).encode("utf-8")
        prev_timeout = self.timeout
        if timeout is not None and self._sock is not None:
            self._sock.settimeout(timeout)
        try:
            self._send_frame(0x1, message)
            while True:
                raw = self._read_message()
                data = json.loads(raw)
                if data.get("id") != req_id:
                    continue
                if data.get("error"):
                    raise RuntimeError(f"CDP {method} failed: {data['error']}")
                return data.get("result") or {}
        finally:
            if timeout is not None and self._sock is not None:
                try:
                    self._sock.settimeout(prev_timeout)
                except OSError:
                    pass

    def eval_js(self, expression: str, timeout: float = 15.0) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            timeout=timeout,
        )
        if res.get("exceptionDetails"):
            exc = res["exceptionDetails"]
            desc = (exc.get("exception") or {}).get("description") or exc.get("text") or "JS evaluation error"
            raise RuntimeError(str(desc))
        return (res.get("result") or {}).get("value")


class CDPPageBridge:
    """Async CDP bridge streaming JPEG screencast frames and forwarding input."""

    VIEWPORT_WIDTH = 1280
    VIEWPORT_HEIGHT = 800

    def __init__(
        self,
        page_ws_url: str,
        on_frame: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
        on_url_change: Callable[[str], Coroutine[Any, Any, None]] | None = None,
        on_network_request: Callable[[dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
        screencast: bool = True,
        override_metrics: bool = True,
    ) -> None:
        self.page_ws_url = page_ws_url
        self._on_frame = on_frame
        self._on_url_change = on_url_change
        self._on_network_request = on_network_request
        self._screencast = bool(screencast)
        self._override_metrics = bool(override_metrics)
        self._ws: Any = None
        self._reader_task: asyncio.Task | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 1
        self._closed = False
        self.latest_frame: dict[str, Any] | None = None

    async def start(self) -> None:
        import websockets

        self._closed = False
        self._ws = await websockets.connect(
            self.page_ws_url,
            max_size=16 * 1024 * 1024,
            ping_interval=None,
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        await self.call("Page.enable")
        if self._on_network_request is not None:
            await self.call("Network.enable")
        if self._screencast:
            if self._override_metrics:
                await self.call(
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "width": self.VIEWPORT_WIDTH,
                        "height": self.VIEWPORT_HEIGHT,
                        "deviceScaleFactor": 1,
                        "mobile": False,
                    },
                )
            await self.call(
                "Page.startScreencast",
                {
                    "format": "jpeg",
                    "quality": 75,
                    "maxWidth": self.VIEWPORT_WIDTH,
                    "maxHeight": self.VIEWPORT_HEIGHT,
                    "everyNthFrame": 1,
                },
            )

    async def switch_target(self, new_page_ws_url: str) -> None:
        """Switch screencast and input forwarding to another tab (e.g. OAuth popup)."""
        if not new_page_ws_url or new_page_ws_url == self.page_ws_url:
            return
        await self.close()
        self.page_ws_url = new_page_ws_url
        await self.start()

    async def close(self) -> None:
        self._closed = True
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    async def call(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0
    ) -> dict[str, Any]:
        if self._ws is None or self._closed:
            raise RuntimeError("CDPPageBridge is closed")
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        await self._ws.send(
            json.dumps(
                {"id": req_id, "method": method, "params": params or {}},
                separators=(",", ":"),
            )
        )
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def eval_js(self, expression: str, timeout: float = 30.0) -> Any:
        """Evaluate JavaScript in the active page and return its resolved value."""
        res = await self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
            timeout=timeout,
        )
        exc = res.get("exceptionDetails")
        if exc:
            desc = (exc.get("exception") or {}).get("description") or exc.get("text") or "JS evaluation error"
            raise RuntimeError(str(desc))
        return (res.get("result") or {}).get("value")

    async def _send_no_wait(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._ws is None or self._closed:
            return
        req_id = self._next_id
        self._next_id += 1
        try:
            await self._ws.send(
                json.dumps(
                    {"id": req_id, "method": method, "params": params or {}},
                    separators=(",", ":"),
                )
            )
        except Exception:
            pass

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut and not fut.done():
                        if msg.get("error"):
                            fut.set_exception(RuntimeError(str(msg["error"])))
                        else:
                            fut.set_result(msg.get("result") or {})
                    continue

                method = msg.get("method")
                params = msg.get("params") or {}
                if method == "Page.screencastFrame":
                    sid = params.get("sessionId")
                    if sid is not None:
                        await self._send_no_wait("Page.screencastFrameAck", {"sessionId": sid})
                    meta = params.get("metadata") or {}
                    frame_payload = {
                        "type": "frame",
                        "data": params.get("data", ""),
                        "width": int(meta.get("deviceWidth") or self.VIEWPORT_WIDTH),
                        "height": int(meta.get("deviceHeight") or self.VIEWPORT_HEIGHT),
                    }
                    self.latest_frame = frame_payload
                    await self._on_frame(frame_payload)
                elif method == "Page.frameNavigated":
                    frame = params.get("frame") or {}
                    if not frame.get("parentId") and frame.get("url") and self._on_url_change:
                        await self._on_url_change(str(frame["url"]))
                elif method == "Network.requestWillBeSent" and self._on_network_request is not None:
                    await self._on_network_request(params)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def handle_client_action(self, msg: dict[str, Any]) -> None:
        action = str(msg.get("type") or "")
        if action == "mouse":
            event_type = str(msg.get("event") or "mouseMoved")
            if event_type not in {"mousePressed", "mouseReleased", "mouseMoved", "mouseWheel"}:
                return
            x = max(0, min(self.VIEWPORT_WIDTH, int(msg.get("x") or 0)))
            y = max(0, min(self.VIEWPORT_HEIGHT, int(msg.get("y") or 0)))
            button = str(msg.get("button") or "left")
            if button not in {"left", "right", "middle", "none"}:
                button = "left"
            params: dict[str, Any] = {
                "type": event_type,
                "x": x,
                "y": y,
                "modifiers": int(msg.get("modifiers") or 0),
            }
            if event_type == "mouseWheel":
                params["deltaX"] = float(msg.get("deltaX") or 0)
                params["deltaY"] = float(msg.get("deltaY") or 0)
            else:
                params["button"] = "none" if event_type == "mouseMoved" else button
                params["clickCount"] = int(
                    msg.get("clickCount") or (1 if event_type != "mouseMoved" else 0)
                )
            await self.call("Input.dispatchMouseEvent", params)
        elif action in {"keydown", "keyup"}:
            key = str(msg.get("key") or "")
            if not key:
                return
            code = str(msg.get("code") or "")
            key_code = int(msg.get("keyCode") or 0)
            modifiers = int(msg.get("modifiers") or 0)
            cdp_type = "rawKeyDown" if action == "keydown" else "keyUp"
            params = {
                "type": cdp_type,
                "key": key,
                "code": code,
                "windowsVirtualKeyCode": key_code,
                "nativeVirtualKeyCode": key_code,
                "modifiers": modifiers,
            }
            if action == "keydown" and len(key) == 1 and not (modifiers & 6):
                params["type"] = "keyDown"
                params["text"] = key
                params["unmodifiedText"] = key
            await self.call("Input.dispatchKeyEvent", params)
        elif action in {"text", "paste"}:
            text = str(msg.get("text") or "")
            if text:
                await self.call("Input.insertText", {"text": text})
        elif action == "reload":
            await self.call("Page.reload")
        elif action == "back":
            hist = await self.call("Page.getNavigationHistory")
            idx = int(hist.get("currentIndex") or 0)
            entries = hist.get("entries") or []
            if idx > 0 and idx - 1 < len(entries):
                entry_id = entries[idx - 1].get("id")
                if entry_id is not None:
                    await self.call("Page.navigateToHistoryEntry", {"entryId": entry_id})
        elif action == "navigate":
            target_url = str(msg.get("url") or "").strip()
            if target_url.startswith("https://"):
                await self.call("Page.navigate", {"url": target_url})


def _http_get_json(url: str, timeout: float = 2.0) -> Any:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


_XVFB_START_LOCK = threading.Lock()


def _start_temp_xvfb(width: int = 1280, height: int = 900) -> tuple[subprocess.Popen, str] | None:
    """Start a temporary Xvfb virtual display for non-headless Chromium inside Docker."""
    xvfb_bin = shutil.which("Xvfb")
    if not xvfb_bin:
        return None
    with _XVFB_START_LOCK:
        for disp_num in range(60, 200):
            sock = f"/tmp/.X11-unix/X{disp_num}"
            lock = f"/tmp/.X{disp_num}-lock"
            if os.path.exists(sock) or os.path.exists(lock):
                continue
            disp = f":{disp_num}"
            proc = subprocess.Popen(
                [xvfb_bin, disp, "-screen", "0", f"{width}x{height}x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                if os.path.exists(sock) and proc.poll() is None:
                    return proc, disp
                time.sleep(0.05)
            _terminate_process(proc)
    return None


def _launch_interactive_chromium(
    chrome_path: str,
    port: int,
    profile_dir: str,
    url: str,
    *,
    headless: bool,
    extra_args: list[str] | None = None,
) -> tuple[subprocess.Popen, subprocess.Popen | None, str]:
    """Launch Chromium, using a temporary Xvfb virtual display instead of --headless inside Docker."""
    in_docker = is_running_in_docker()
    xvfb_proc: subprocess.Popen | None = None
    xvfb_display = ""
    if headless and in_docker:
        started_xvfb = _start_temp_xvfb()
        if started_xvfb is not None:
            xvfb_proc, xvfb_display = started_xvfb
    use_headless_flag = headless and not xvfb_display

    cmd = [
        chrome_path,
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile_dir}",
        "--window-size=1280,820",
        "--window-position=0,0",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-dev-shm-usage",
    ]
    if extra_args:
        cmd.extend(extra_args)
    if use_headless_flag:
        cmd.extend(["--headless=new", "--disable-gpu"])
    if in_docker or os.environ.get("CI") == "true":
        cmd.append("--no-sandbox")
    cmd.append(url)

    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if xvfb_display:
        env = dict(os.environ)
        env["DISPLAY"] = xvfb_display
        popen_kwargs["env"] = env
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if use_headless_flag:
            flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except Exception:
        if xvfb_proc is not None:
            _terminate_process(xvfb_proc)
        raise
    _track_child_proc(proc)
    _track_child_proc(xvfb_proc)
    return proc, xvfb_proc, xvfb_display


_LIVE_CHILD_PROCS_LOCK = threading.Lock()
_LIVE_CHILD_PROCS: set[subprocess.Popen] = set()
_ACTIVE_VPN_REFRESHES = 0


def _track_child_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    with _LIVE_CHILD_PROCS_LOCK:
        _LIVE_CHILD_PROCS.add(proc)


def _untrack_child_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    with _LIVE_CHILD_PROCS_LOCK:
        _LIVE_CHILD_PROCS.discard(proc)


def stop_all_browser_processes() -> int:
    """Terminate every Chromium/Xvfb subprocess tracked by guided_login."""
    with _LIVE_CHILD_PROCS_LOCK:
        procs = list(_LIVE_CHILD_PROCS)
        _LIVE_CHILD_PROCS.clear()
    stopped = 0
    for proc in procs:
        try:
            if proc.poll() is None:
                stopped += 1
            _terminate_process(proc)
        except Exception:
            pass
    return stopped


def _terminate_process(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is not None:
            return
        try:
            if os.name != "nt" and hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGTERM)
            else:
                proc.terminate()
        except ProcessLookupError:
            return
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=4)
        except Exception:
            try:
                if os.name != "nt" and hasattr(os, "killpg"):
                    os.killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
                else:
                    proc.kill()
            except ProcessLookupError:
                pass
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
    finally:
        _untrack_child_proc(proc)


def _graceful_close_chromium(
    client: SimpleCDPClient | None,
    proc: subprocess.Popen | None,
) -> None:
    """Ask Chromium to flush cookies cleanly before falling back to process termination."""
    if client is not None:
        try:
            client.call("Browser.close", timeout=3.0)
        except Exception:
            pass
        client.close()
    if proc is not None:
        if proc.poll() is None:
            try:
                proc.wait(timeout=4)
            except Exception:
                pass
        _terminate_process(proc)


# Cap concurrent silent VPN browser refreshes to avoid RAM spikes on bulk sync.
_VPN_REFRESH_SEM = threading.Semaphore(2)


def refresh_vpn_profile_session(
    *,
    provider: str,
    vid: str,
    profile_dir: str,
    meta: dict[str, Any] | None = None,
    configured_chromium: str = "",
    timeout: float = 25.0,
    in_page_fn: Callable[..., Any] | None = None,
    proxy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Silently reopen a persisted VPN Chromium profile so the site auto-renews its session."""
    from muse2api.vpn_providers import (
        PROTON_DEFAULT_API_ORIGIN,
        SURFSHARK_START_URL,
        SUPPORTED_VPN_PROVIDERS,
        SURFSHARK_CHECK_LOGIN_JS,
        acquire_vpn_profile,
        build_proton_check_js,
        clear_chromium_locks,
        prune_vpn_profile_dir,
        release_vpn_profile,
    )

    prov = str(provider or "").strip().lower()
    if prov not in SUPPORTED_VPN_PROVIDERS:
        return {"ok": False, "needs_reauth": False, "error": f"Unsupported VPN provider: {provider}"}
    if not profile_dir or not os.path.isdir(profile_dir):
        return {"ok": False, "needs_reauth": False, "error": "No saved VPN browser profile"}
    if is_running_in_docker() and not shutil.which("Xvfb"):
        return {"ok": False, "needs_reauth": False, "error": "Silent refresh requires Xvfb inside Docker"}
    chrome_path = detect_chromium(configured_chromium)
    if not chrome_path:
        return {"ok": False, "needs_reauth": False, "error": "Chrome/Chromium not found"}

    if not acquire_vpn_profile(vid, timeout=0.0):
        return {"ok": False, "needs_reauth": False, "error": "VPN browser profile is currently busy"}
    if not _VPN_REFRESH_SEM.acquire(timeout=30.0):
        release_vpn_profile(vid)
        return {"ok": False, "needs_reauth": False, "error": "VPN refresh queue is busy, try again"}

    global _ACTIVE_VPN_REFRESHES
    with _LIVE_CHILD_PROCS_LOCK:
        _ACTIVE_VPN_REFRESHES += 1

    provider_title = "Surfshark" if prov == "surfshark" else "Proton VPN"
    saved_meta = dict(meta or {})
    api_origin = str(saved_meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    start_url = SURFSHARK_START_URL if prov == "surfshark" else f"{api_origin}/downloads"
    home_hosts = ("my.surfshark.com",) if prov == "surfshark" else ("account.protonvpn.com", "account.proton.me")
    cookie_domains = ("surfshark.com",) if prov == "surfshark" else ("proton.me", "protonvpn.com")

    proc: subprocess.Popen | None = None
    xvfb_proc: subprocess.Popen | None = None
    browser_cdp: SimpleCDPClient | None = None
    page_cdp: SimpleCDPClient | None = None
    relay: HTTPProxyRelay | None = None
    current_page_ws = ""

    def _pick_page_info(port: int) -> tuple[str | None, str]:
        targets = _http_get_json(f"http://127.0.0.1:{port}/json/list", 1.5)
        pages = [
            tgt for tgt in (targets if isinstance(targets, list) else [])
            if isinstance(tgt, dict) and tgt.get("type") == "page" and tgt.get("webSocketDebuggerUrl")
        ]
        if not pages:
            return None, ""
        for tgt in pages:
            url = str(tgt.get("url") or "")
            if any(is_muse_page_url(url, h) for h in home_hosts):
                return str(tgt["webSocketDebuggerUrl"]), url
        return str(pages[0]["webSocketDebuggerUrl"]), str(pages[0].get("url") or "")

    try:
        clear_chromium_locks(profile_dir)
        extra_args: list[str] = []
        if isinstance(proxy, dict) and proxy.get("server"):
            target_host = urlparse(start_url).hostname or ("my.surfshark.com" if prov == "surfshark" else "account.protonvpn.com")
            ok_px, px_err = preflight_proxy(proxy, target_host, 443, timeout=6.0)
            if not ok_px:
                return {"ok": False, "needs_reauth": False, "proxy_error": True, "error": px_err}
            relay = HTTPProxyRelay(proxy)
            extra_args.extend([
                f"--proxy-server={relay.url}",
                "--proxy-bypass-list=<-loopback>",
            ])
        port = allocate_ephemeral_port()
        proc, xvfb_proc, _ = _launch_interactive_chromium(
            chrome_path,
            port,
            profile_dir,
            start_url,
            headless=True,
            **({"extra_args": extra_args} if extra_args else {}),
        )

        started = time.monotonic()
        boot_deadline = started + min(12.0, max(8.0, float(timeout)))
        ws_url: str | None = None
        page_ws_url: str | None = None
        while time.monotonic() < boot_deadline:
            if proc.poll() is not None:
                return {"ok": False, "needs_reauth": False, "error": "Chromium exited during silent VPN refresh"}
            try:
                if not ws_url:
                    ver = _http_get_json(f"http://127.0.0.1:{port}/json/version", 1.5)
                    ws_url = ver.get("webSocketDebuggerUrl")
                if ws_url and not page_ws_url:
                    page_ws_url, _ = _pick_page_info(port)
                if ws_url and page_ws_url:
                    break
            except Exception:
                pass
            time.sleep(0.3)

        if not ws_url or not page_ws_url:
            return {"ok": False, "needs_reauth": False, "error": "Timed out starting silent VPN refresh browser"}

        browser_cdp = SimpleCDPClient(ws_url, timeout=10.0)
        browser_cdp.connect()
        page_cdp = SimpleCDPClient(page_ws_url, timeout=15.0)
        page_cdp.connect()
        current_page_ws = page_ws_url

        poll_started = time.monotonic()
        deadline = poll_started + max(10.0, float(timeout))
        login_info: dict[str, Any] | None = None
        fresh_cookies: dict[str, str] = {}
        fresh_meta: dict[str, Any] = dict(saved_meta)
        redirected_to_login = False
        proxy_failed = False
        login_page_hits = 0

        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            elapsed = time.monotonic() - poll_started
            try:
                next_ws, next_url = _pick_page_info(port)
                if relay is not None and (
                    next_url.startswith("chrome-error://")
                    or (relay.upstream_errors >= 2 and elapsed >= 2.0)
                ):
                    proxy_failed = True
                    break
                if next_ws and next_ws != current_page_ws:
                    page_cdp.close()
                    page_cdp = SimpleCDPClient(next_ws, timeout=15.0)
                    page_cdp.connect()
                    current_page_ws = next_ws

                if prov == "surfshark":
                    check = page_cdp.eval_js(SURFSHARK_CHECK_LOGIN_JS, timeout=12.0)
                    if isinstance(check, dict) and check.get("loggedIn"):
                        raw = browser_cdp.call("Storage.getCookies", timeout=10.0)
                        fresh_cookies = GuidedLoginManager._filter_cookies_by_domains(
                            raw.get("cookies") or [], cookie_domains
                        )
                        fresh_meta = {}
                        login_info = check
                        break
                    if isinstance(check, dict) and check.get("reason") == "auth_page":
                        login_page_hits += 1
                        if login_page_hits >= 2 and elapsed >= 3.5:
                            redirected_to_login = True
                            break
                    else:
                        login_page_hits = 0
                else:
                    check = page_cdp.eval_js(build_proton_check_js("", ""), timeout=12.0)
                    if isinstance(check, dict) and check.get("reason") == "missing_uid":
                        raw = browser_cdp.call("Storage.getCookies", timeout=10.0)
                        ck_now = GuidedLoginManager._filter_cookies_by_domains(
                            raw.get("cookies") or [], cookie_domains
                        )
                        fallback_uid = ""
                        for ck_name in ck_now:
                            if ck_name.startswith("AUTH-") and len(ck_name) > 5:
                                fallback_uid = ck_name[5:]
                                break
                        if not fallback_uid:
                            fallback_uid = str(saved_meta.get("x_pm_uid") or "")
                        if fallback_uid:
                            check = page_cdp.eval_js(build_proton_check_js(fallback_uid, ""), timeout=12.0)
                    if isinstance(check, dict) and check.get("loggedIn"):
                        raw = browser_cdp.call("Storage.getCookies", timeout=10.0)
                        fresh_cookies = GuidedLoginManager._filter_cookies_by_domains(
                            raw.get("cookies") or [], cookie_domains
                        )
                        fresh_meta = {
                            "x_pm_uid": str(check.get("uid") or saved_meta.get("x_pm_uid") or ""),
                            "x_pm_appversion": str(check.get("appVersion") or saved_meta.get("x_pm_appversion") or ""),
                            "api_origin": str(check.get("apiOrigin") or api_origin),
                        }
                        login_info = check
                        break
                    if isinstance(check, dict) and check.get("reason") == "login_page":
                        login_page_hits += 1
                        if login_page_hits >= 2 and elapsed >= 4.0:
                            redirected_to_login = True
                            break
                    else:
                        login_page_hits = 0
            except Exception as exc:
                log.debug("[VPN_REFRESH] %s (%s) transient poll error: %s", vid, prov, exc)
                try:
                    next_ws, _ = _pick_page_info(port)
                    if next_ws:
                        page_cdp.close()
                        page_cdp = SimpleCDPClient(next_ws, timeout=15.0)
                        page_cdp.connect()
                        current_page_ws = next_ws
                except Exception:
                    pass
            time.sleep(1.0)

        if proxy_failed:
            return {
                "ok": False,
                "needs_reauth": False,
                "proxy_error": True,
                "error": "VPN proxy connection failed during session refresh, change or remove proxy",
            }
        if not login_info:
            if proc.poll() is not None and not redirected_to_login:
                return {"ok": False, "needs_reauth": False, "error": "Chromium exited during silent VPN refresh"}
            err_msg = (
                f"{provider_title} session expired, please sign in again"
                if redirected_to_login
                else f"{provider_title} session could not be refreshed automatically, please sign in again"
            )
            return {"ok": False, "needs_reauth": True, "error": err_msg}

        action_result: Any = None
        action_error: Exception | None = None
        if in_page_fn is not None:
            try:
                action_result = in_page_fn(page_cdp.eval_js, login_info, fresh_cookies, fresh_meta)
                try:
                    raw_after = browser_cdp.call("Storage.getCookies", timeout=10.0)
                    refreshed_after = GuidedLoginManager._filter_cookies_by_domains(
                        raw_after.get("cookies") or [], cookie_domains
                    )
                    if refreshed_after:
                        fresh_cookies = refreshed_after
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001
                action_error = exc

        return {
            "ok": True,
            "cookies": fresh_cookies,
            "meta": fresh_meta,
            "info": login_info,
            "action_result": action_result,
            "action_error": action_error,
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("[VPN_REFRESH] %s (%s) failed: %s", vid, prov, exc)
        return {"ok": False, "needs_reauth": False, "error": str(exc)}
    finally:
        if page_cdp is not None:
            page_cdp.close()
        _graceful_close_chromium(browser_cdp, proc)
        if xvfb_proc is not None:
            _terminate_process(xvfb_proc)
        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass
        prune_vpn_profile_dir(profile_dir)
        with _LIVE_CHILD_PROCS_LOCK:
            _ACTIVE_VPN_REFRESHES = max(0, _ACTIVE_VPN_REFRESHES - 1)
        _VPN_REFRESH_SEM.release()
        release_vpn_profile(vid)


class GuidedLoginManager:
    """Manages isolated Chromium sessions for interactive Muse.ai login."""

    # Short grace window on viewer disconnect so F5 reload or 1.5s WS reconnects survive,
    # while closing the tab shuts down Chromium/Xvfb promptly instead of idling until timeout.
    VIEWER_DISCONNECT_GRACE_SEC = 5.0

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}
        self._secrets: dict[str, str] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._bridges: dict[str, CDPPageBridge] = {}
        self._clients: dict[str, SimpleCDPClient] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self._viewers: dict[str, set[Any]] = {}
        self._disconnect_timers: dict[str, asyncio.Task] = {}

    @staticmethod
    def get_capabilities(configured_chromium: str = "") -> dict[str, Any]:
        in_docker = is_running_in_docker()
        chrome_path = detect_chromium(configured_chromium)
        return {
            "available": bool(chrome_path),
            "in_docker": in_docker,
            "chrome_found": bool(chrome_path),
            "chrome_path": chrome_path,
            "supports_web_link": bool(chrome_path),
        }

    def verify_session_token(self, session_id: str, token: str) -> bool:
        expected = self._secrets.get(session_id)
        if not expected or not token:
            return False
        return secrets.compare_digest(expected, str(token))

    def get_status(self, session_id: str) -> dict[str, Any] | None:
        session = self._sessions.get(session_id)
        if not session:
            return None
        return dict(session)

    def active_session_count(self) -> int:
        active_states = {"starting", "waiting_login", "browsing", "saving", "provisioning"}
        count = sum(1 for s in list(self._sessions.values()) if s.get("status") in active_states)
        with _LIVE_CHILD_PROCS_LOCK:
            count += _ACTIVE_VPN_REFRESHES
        return count

    def _cancel_disconnect_timer(self, session_id: str) -> None:
        timer = self._disconnect_timers.pop(session_id, None)
        if timer is not None and not timer.done():
            timer.cancel()

    def shutdown_all_sync(self) -> int:
        """Cancel all interactive browser sessions and terminate any Chromium/Xvfb children."""
        active_states = {"starting", "waiting_login", "browsing", "saving", "provisioning"}
        for sid in list(self._disconnect_timers):
            self._cancel_disconnect_timer(sid)
        for sid, session in list(self._sessions.items()):
            if session.get("status") in active_states:
                session["cancelled"] = True
                session["status"] = "cancelled"
            task = self._tasks.get(sid)
            if task and not task.done():
                try:
                    task.cancel()
                except Exception:
                    pass
        return stop_all_browser_processes()

    async def _broadcast_to_viewers(self, session_id: str, payload: dict[str, Any]) -> None:
        viewers = list(self._viewers.get(session_id) or [])
        if not viewers:
            return
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        dead = []
        for ws in viewers:
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        if dead:
            bucket = self._viewers.get(session_id)
            if bucket is not None:
                for ws in dead:
                    bucket.discard(ws)

    async def attach_viewer(self, session_id: str, websocket: Any) -> None:
        self._cancel_disconnect_timer(session_id)
        bucket = self._viewers.setdefault(session_id, set())
        bucket.add(websocket)
        session = self.get_status(session_id)
        if session:
            await websocket.send_text(
                json.dumps({"type": "status", **session}, ensure_ascii=False, separators=(",", ":"))
            )
        bridge = self._bridges.get(session_id)
        if bridge and bridge.latest_frame:
            await websocket.send_text(
                json.dumps(bridge.latest_frame, separators=(",", ":"))
            )

    def detach_viewer(self, session_id: str, websocket: Any) -> None:
        bucket = self._viewers.get(session_id)
        if bucket is not None:
            bucket.discard(websocket)
        if bucket:
            return
        session = self._sessions.get(session_id)
        if (
            not session
            or not session.get("headless", True)
            or session.get("cancelled")
            or session.get("status") not in {"starting", "waiting_login", "browsing"}
        ):
            return
        self._cancel_disconnect_timer(session_id)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _close_if_orphaned() -> None:
            try:
                await asyncio.sleep(self.VIEWER_DISCONNECT_GRACE_SEC)
            except asyncio.CancelledError:
                return
            finally:
                if self._disconnect_timers.get(session_id) is asyncio.current_task():
                    self._disconnect_timers.pop(session_id, None)
            if self._viewers.get(session_id):
                return
            cur = self._sessions.get(session_id)
            if (
                cur
                and cur.get("headless", True)
                and not cur.get("cancelled")
                and cur.get("status") in {"starting", "waiting_login", "browsing"}
            ):
                log.info("[GUIDED_LOGIN] Auto-closing session %s after last viewer disconnected", session_id)
                await self.cancel_session(session_id)

        self._disconnect_timers[session_id] = loop.create_task(_close_if_orphaned())

    async def handle_viewer_message(self, session_id: str, msg: dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        action = msg.get("type")
        if action == "cancel":
            await self.cancel_session(session_id)
            return
        if action == "sync_cookies":
            await self.sync_session_cookies(session_id, close_after=False)
            return
        if action == "save_and_close":
            await self.sync_session_cookies(session_id, close_after=True)
            return
        bridge = self._bridges.get(session_id)
        if bridge is not None:
            await bridge.handle_client_action(msg)

    async def sync_session_cookies(
        self,
        session_id: str,
        *,
        close_after: bool = False,
    ) -> dict[str, Any]:
        session = self._sessions.get(session_id)
        meta = self._meta.get(session_id)
        client = self._clients.get(session_id)
        if not session or not meta or client is None:
            res = {"ok": False, "error": "Browser session is not ready"}
            await self._broadcast_to_viewers(session_id, {"type": "sync_result", **res})
            return res

        if meta.get("mode") == "vpn":
            res = {"ok": False, "error": "Cookie sync is not supported for VPN sessions"}
            await self._broadcast_to_viewers(session_id, {"type": "sync_result", **res})
            return res

        store = meta["store"]
        site_host = meta["site_host"]
        account_id = str(meta.get("account_id") or "")
        label = str(meta.get("label") or "")

        try:
            raw = await asyncio.to_thread(client.call, "Storage.getCookies")
            live_cookies, live_exp, ok = extract_muse_cookies(raw.get("cookies") or [], site_host)
        except Exception as exc:
            res = {"ok": False, "error": f"Failed to read browser cookies: {exc}"}
            await self._broadcast_to_viewers(session_id, {"type": "sync_result", **res})
            return res

        if not ok:
            res = {"ok": False, "error": "No active hatch_sess cookie found in browser"}
            await self._broadcast_to_viewers(session_id, {"type": "sync_result", **res})
            return res

        # Preserve companion cookies (e.g. One-Tap) when still on the same Muse session.
        existing = store.get_account(account_id) if account_id else None
        existing_ck = dict((existing or {}).get("cookies") or {})
        existing_exp = dict((existing or {}).get("cookies_exp") or {})
        if existing_ck and existing_ck.get("hatch_sess") == live_cookies.get("hatch_sess"):
            merged_ck = {k: v for k, v in {**existing_ck, **live_cookies}.items()
                         if v and k not in _EPHEMERAL_AUTH_COOKIES}
            merged_exp = {k: int(v) for k, v in {**existing_exp, **live_exp}.items()
                          if int(v) > 0 and k not in _EPHEMERAL_AUTH_COOKIES}
        else:
            merged_ck = {k: v for k, v in live_cookies.items()
                         if v and k not in _EPHEMERAL_AUTH_COOKIES}
            merged_exp = {k: int(v) for k, v in live_exp.items()
                          if int(v) > 0 and k not in _EPHEMERAL_AUTH_COOKIES}

        acc, updated = self._persist_cookies(
            store=store,
            cookies=merged_ck,
            cookies_exp=merged_exp,
            label=label,
            account_id=account_id,
            proxy=None,
            save_proxy=False,
        )
        now_ts = int(time.time())
        session["cookie_count"] = len(merged_ck)
        session["expires_at"] = acc.get("expires_at")
        session["synced_at"] = now_ts
        session["updated"] = updated
        if close_after:
            meta["close_requested"] = True
            session["status"] = "succeeded"
            session["message"] = f"Saved cookies and closed: {acc.get('label')} ({acc.get('id')})"
        res = {
            "ok": True,
            "account_id": acc.get("id"),
            "label": acc.get("label"),
            "cookie_count": len(merged_ck),
            "expires_at": acc.get("expires_at"),
            "synced_at": now_ts,
            "closed": bool(close_after),
        }
        await self._broadcast_to_viewers(session_id, {"type": "sync_result", **res})
        await self._broadcast_to_viewers(session_id, {"type": "status", **session})
        return res

    async def wait_session(self, session_id: str) -> dict[str, Any] | None:
        task = self._tasks.get(session_id)
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass
        return self.get_status(session_id)

    async def start_session(
        self,
        store: Any,
        label: str = "",
        account_id: str = "",
        timeout: int = 300,
        headless: bool = True,
        configured_chromium: str = "",
        proxy: dict[str, Any] | None = None,
        save_proxy: bool = False,
        start_url: str = MUSE_LOGIN_URL,
        site_host: str = "muse.ai",
        on_tick: Callable[[CDPPageBridge, dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
        on_saved: Callable[[str], Coroutine[Any, Any, dict[str, Any] | None]] | None = None,
        mode: str = "login",
        initial_cookies: dict[str, str] | None = None,
        initial_cookies_exp: dict[str, int] | None = None,
        max_accounts_per_proxy: int = MAX_ACCOUNTS_PER_PROXY,
        allow_concurrent: bool = False,
    ) -> dict[str, Any]:
        caps = self.get_capabilities(configured_chromium)
        if not caps["available"]:
            raise ValueError("Chrome/Chromium not found")

        session_mode = "browse" if mode == "browse" else "login"
        target_aid = str(account_id or "").strip()
        existing_acc = store.get_account(target_aid) if target_aid else None
        if target_aid and not existing_acc:
            raise ValueError(f"Account not found: {target_aid}")
        if session_mode == "browse" and not existing_acc:
            raise ValueError("account_id is required for browse mode")

        effective_label = str(label or "").strip() or (
            str(existing_acc.get("label") or "").strip() if existing_acc else ""
        )
        seed_cookies = (
            dict(initial_cookies)
            if initial_cookies is not None
            else (dict(existing_acc.get("cookies") or {}) if (session_mode == "browse" and existing_acc) else {})
        )
        seed_exp = (
            dict(initial_cookies_exp)
            if initial_cookies_exp is not None
            else (dict(existing_acc.get("cookies_exp") or {}) if (session_mode == "browse" and existing_acc) else {})
        )

        active_states = {"starting", "waiting_login", "browsing", "saving", "provisioning"}
        if session_mode == "browse":
            for active_id, active_session in list(self._sessions.items()):
                if (
                    active_session.get("status") in active_states
                    and active_session.get("mode") == "browse"
                    and active_session.get("account_id") == target_aid
                ):
                    await self.cancel_session(active_id)
            active_browse = sum(
                1 for s in self._sessions.values()
                if s.get("status") in active_states and s.get("mode") == "browse"
            )
            if active_browse >= MAX_CONCURRENT_BROWSE_SESSIONS:
                raise RuntimeError(
                    f"Too many open browser sessions (max {MAX_CONCURRENT_BROWSE_SESSIONS}), close one first"
                )
        elif allow_concurrent:
            active_login = sum(
                1 for s in self._sessions.values()
                if s.get("status") in active_states and s.get("mode", "login") == "login"
            )
            if active_login >= MAX_CONCURRENT_LOGIN_SESSIONS:
                raise RuntimeError(
                    f"Too many concurrent login sessions (max {MAX_CONCURRENT_LOGIN_SESSIONS})"
                )
        else:
            for active_id, active_session in list(self._sessions.items()):
                if (
                    active_session.get("status") in active_states
                    and active_session.get("mode", "login") == "login"
                    and not active_session.get("concurrent")
                ):
                    await self.cancel_session(active_id)

        session_id = uuid.uuid4().hex[:12]
        access_token = secrets.token_urlsafe(24)
        self._secrets[session_id] = access_token
        self._viewers[session_id] = set()
        self._meta[session_id] = {
            "store": store,
            "site_host": str(site_host or "muse.ai"),
            "account_id": target_aid,
            "label": effective_label,
            "close_requested": False,
        }
        max_timeout = 3600 if session_mode == "browse" else 900
        min_timeout = 60 if session_mode == "browse" else 30
        clamped_timeout = max(min_timeout, min(max_timeout, int(timeout)))

        self._sessions[session_id] = {
            "session_id": session_id,
            "mode": session_mode,
            "concurrent": bool(allow_concurrent and session_mode == "login"),
            "status": "starting",
            "message": (
                f"Opening browser for {effective_label or target_aid}..."
                if session_mode == "browse"
                else "Starting temporary browser..."
            ),
            "account_id": target_aid or None,
            "label": effective_label or None,
            "cookie_count": len(seed_cookies) if session_mode == "browse" else 0,
            "expires_at": existing_acc.get("expires_at") if existing_acc else None,
            "synced_at": None,
            "updated": False,
            "error": None,
            "cancelled": False,
            "url": str(start_url or MUSE_LOGIN_URL),
            "login_url": f"/guided-login/{session_id}?token={access_token}",
            "headless": bool(headless),
            "proxy": public_proxy(proxy),
            "save_proxy": bool(save_proxy and proxy),
        }
        task = asyncio.create_task(
            self._run_session(
                session_id=session_id,
                chrome_path=str(caps["chrome_path"]),
                store=store,
                label=effective_label,
                account_id=target_aid,
                timeout=clamped_timeout,
                headless=bool(headless),
                proxy=proxy,
                save_proxy=bool(save_proxy and proxy),
                start_url=str(start_url or MUSE_LOGIN_URL),
                site_host=str(site_host or "muse.ai"),
                on_tick=on_tick,
                on_saved=on_saved,
                mode=session_mode,
                initial_cookies=seed_cookies if session_mode == "browse" else None,
                initial_cookies_exp=seed_exp if session_mode == "browse" else None,
                max_accounts_per_proxy=max_accounts_per_proxy,
            )
        )
        self._tasks[session_id] = task
        return dict(self._sessions[session_id])

    async def start_vpn_session(
        self,
        *,
        provider: str,
        label: str = "",
        vpn_account_id: str = "",
        auto_count: int = 0,
        countries: list[str] | None = None,
        keepalive: int | None = None,
        timeout: int = 300,
        headless: bool | None = None,
        configured_chromium: str = "",
        vpn_profiles_dir: str = "",
        proxy: dict[str, Any] | None = None,
        on_connected: Callable[..., Coroutine[Any, Any, dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """Open an isolated Chromium session to authenticate Surfshark or Proton VPN in-app."""
        from muse2api.vpn_providers import PROTON_START_URL, SURFSHARK_START_URL, SUPPORTED_VPN_PROVIDERS

        prov = str(provider or "").strip().lower()
        if prov not in SUPPORTED_VPN_PROVIDERS:
            raise ValueError(f"Unsupported VPN provider: {provider}")
        caps = self.get_capabilities(configured_chromium)
        if not caps["available"]:
            raise ValueError("Chrome/Chromium not found")

        effective_headless = is_running_in_docker() if headless is None else bool(headless)

        active_states = {"starting", "waiting_login", "browsing", "saving", "provisioning"}
        for active_id, active_session in list(self._sessions.items()):
            if (
                active_session.get("status") in active_states
                and active_session.get("mode") == "vpn"
            ):
                await self.cancel_session(active_id)

        session_id = uuid.uuid4().hex[:12]
        access_token = secrets.token_urlsafe(24)
        self._secrets[session_id] = access_token
        self._viewers[session_id] = set()
        self._meta[session_id] = {
            "mode": "vpn",
            "provider": prov,
            "vpn_account_id": str(vpn_account_id or "").strip(),
            "label": str(label or "").strip(),
        }
        start_url = SURFSHARK_START_URL if prov == "surfshark" else PROTON_START_URL
        clamped_timeout = max(60, min(900, int(timeout)))
        provider_title = "Surfshark" if prov == "surfshark" else "Proton VPN"
        self._sessions[session_id] = {
            "session_id": session_id,
            "mode": "vpn",
            "provider": prov,
            "status": "starting",
            "message": f"Đang mở trình duyệt kết nối {provider_title}...",
            "vpn_account_id": str(vpn_account_id or "").strip() or None,
            "label": str(label or "").strip() or provider_title,
            "auto_count": max(0, int(auto_count)),
            "countries": list(countries or []),
            "keepalive": keepalive,
            "error": None,
            "cancelled": False,
            "url": start_url,
            "login_url": f"/guided-login/{session_id}?token={access_token}" if effective_headless else "",
            "headless": effective_headless,
            "proxy": public_proxy(proxy),
            "vpn_account": None,
            "added_count": 0,
            "ok_count": 0,
            "auto_disabled_count": 0,
            "errors": [],
        }
        task = asyncio.create_task(
            self._run_vpn_session(
                session_id=session_id,
                chrome_path=str(caps["chrome_path"]),
                provider=prov,
                start_url=start_url,
                timeout=clamped_timeout,
                headless=effective_headless,
                vpn_profiles_dir=vpn_profiles_dir,
                proxy=proxy,
                on_connected=on_connected,
            )
        )
        self._tasks[session_id] = task
        return dict(self._sessions[session_id])

    @staticmethod
    def _filter_cookies_by_domains(
        cdp_cookies: list[dict[str, Any]], domains: tuple[str, ...]
    ) -> dict[str, str]:
        out: dict[str, str] = {}
        for item in cdp_cookies or []:
            if not isinstance(item, dict):
                continue
            dom = str(item.get("domain") or "").strip().lstrip(".").lower()
            if not any(dom == d or dom.endswith("." + d) for d in domains):
                continue
            name = str(item.get("name") or "").strip()
            if name and name not in out:
                out[name] = str(item.get("value") or "")
        return out

    async def _run_vpn_session(
        self,
        *,
        session_id: str,
        chrome_path: str,
        provider: str,
        start_url: str,
        timeout: int,
        headless: bool,
        vpn_profiles_dir: str = "",
        proxy: dict[str, Any] | None = None,
        on_connected: Callable[..., Coroutine[Any, Any, dict[str, Any]]] | None = None,
    ) -> None:
        from muse2api.vpn_providers import (
            PROTON_DEFAULT_API_ORIGIN,
            SURFSHARK_CHECK_LOGIN_JS,
            acquire_vpn_profile,
            build_proton_check_js,
            clear_chromium_locks,
            prune_vpn_profile_dir,
            release_vpn_profile,
            save_vpn_profile_from_staging,
            vpn_profile_dir_for,
        )

        session = self._sessions[session_id]
        provider_title = "Surfshark" if provider == "surfshark" else "Proton VPN"
        home_hosts = ("my.surfshark.com",) if provider == "surfshark" else ("account.protonvpn.com", "account.proton.me")
        cookie_domains = ("surfshark.com",) if provider == "surfshark" else ("proton.me", "protonvpn.com")

        existing_vid = str(session.get("vpn_account_id") or "").strip()
        using_existing_profile = False
        locked_vid = ""
        profile_saved = False
        if vpn_profiles_dir:
            os.makedirs(vpn_profiles_dir, exist_ok=True)
            try:
                os.chmod(vpn_profiles_dir, 0o700)
            except OSError:
                pass
            if existing_vid:
                try:
                    existing_dir = vpn_profile_dir_for(vpn_profiles_dir, existing_vid)
                    if os.path.isdir(existing_dir) and await asyncio.to_thread(acquire_vpn_profile, existing_vid, 10.0):
                        locked_vid = existing_vid
                        clear_chromium_locks(existing_dir)
                        profile_dir = existing_dir
                        using_existing_profile = True
                except Exception as exc:
                    log.debug("Could not reuse existing VPN profile %s: %s", existing_vid, exc)
            if not using_existing_profile:
                profile_dir = tempfile.mkdtemp(prefix=f".tmp-{provider}-", dir=vpn_profiles_dir)
        else:
            profile_dir = tempfile.mkdtemp(prefix=f"muse2api-vpn-{provider}-")

        port = allocate_ephemeral_port()
        proc: subprocess.Popen | None = None
        xvfb_proc: subprocess.Popen | None = None
        client: SimpleCDPClient | None = None
        bridge: CDPPageBridge | None = None
        relay: HTTPProxyRelay | None = None
        current_page_ws: str | None = None
        captured_meta: dict[str, str] = {
            "x_pm_uid": "",
            "x_pm_appversion": "",
            "api_origin": PROTON_DEFAULT_API_ORIGIN if provider == "proton" else "",
        }

        async def _close_browser_and_persist(*, persist_vid: str = "") -> None:
            nonlocal bridge, client, proc, xvfb_proc, profile_saved
            if bridge is not None:
                await bridge.close()
                bridge = None
            if client is not None or proc is not None:
                await asyncio.to_thread(_graceful_close_chromium, client, proc)
                client = None
                proc = None
            if xvfb_proc is not None:
                await asyncio.to_thread(_terminate_process, xvfb_proc)
                xvfb_proc = None
            if persist_vid and vpn_profiles_dir:
                saved_path = await asyncio.to_thread(
                    save_vpn_profile_from_staging,
                    profile_dir,
                    vpn_profiles_dir,
                    persist_vid,
                    already_locked=(locked_vid == persist_vid),
                )
                if saved_path:
                    profile_saved = True

        async def _push_status() -> None:
            await self._broadcast_to_viewers(session_id, {"type": "status", **session})

        async def _on_network_request(params: dict[str, Any]) -> None:
            if provider != "proton":
                return
            req = params.get("request") or {}
            url = str(req.get("url") or "")
            if "/api/" not in url:
                return
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme == "https" and (host == "account.protonvpn.com" or host == "account.proton.me" or host.endswith(".protonvpn.com") or host.endswith(".proton.me")):
                captured_meta["api_origin"] = f"{parsed.scheme}://{parsed.netloc}"
            raw_hdrs = req.get("headers") or {}
            low_hdrs = {str(k).lower(): str(v) for k, v in raw_hdrs.items() if v is not None}
            if low_hdrs.get("x-pm-uid"):
                captured_meta["x_pm_uid"] = low_hdrs["x-pm-uid"].strip()
            if low_hdrs.get("x-pm-appversion"):
                captured_meta["x_pm_appversion"] = low_hdrs["x-pm-appversion"].strip()

        def _is_home(url: str) -> bool:
            return any(is_muse_page_url(url, h) for h in home_hosts)

        try:
            extra_args: list[str] = []
            if isinstance(proxy, dict) and proxy.get("server"):
                relay = HTTPProxyRelay(proxy)
                extra_args.extend([
                    f"--proxy-server={relay.url}",
                    "--proxy-bypass-list=<-loopback>",
                ])
            proc, xvfb_proc, xvfb_display = await asyncio.to_thread(
                _launch_interactive_chromium,
                chrome_path,
                port,
                profile_dir,
                start_url,
                headless=headless,
                extra_args=extra_args or None,
            )

            deadline = time.monotonic() + max(60, int(timeout))
            ws_url: str | None = None
            page_ws_url: str | None = None

            while time.monotonic() < deadline and not session["cancelled"]:
                if proc.poll() is not None:
                    raise RuntimeError("Trình duyệt đã đóng trước khi hoàn tất đăng nhập VPN")
                try:
                    if not ws_url:
                        version = await asyncio.to_thread(
                            _http_get_json, f"http://127.0.0.1:{port}/json/version", 1.5
                        )
                        ws_url = version.get("webSocketDebuggerUrl")
                    if ws_url and not page_ws_url:
                        targets = await asyncio.to_thread(
                            _http_get_json, f"http://127.0.0.1:{port}/json/list", 1.5
                        )
                        for tgt in targets if isinstance(targets, list) else []:
                            if (
                                isinstance(tgt, dict)
                                and tgt.get("type") == "page"
                                and tgt.get("webSocketDebuggerUrl")
                            ):
                                page_ws_url = str(tgt["webSocketDebuggerUrl"])
                                break
                    if ws_url and page_ws_url:
                        break
                except Exception:
                    await asyncio.sleep(0.35)

            if session["cancelled"]:
                return
            if not ws_url or not page_ws_url:
                raise TimeoutError(f"Khởi động trình duyệt quá thời gian ({timeout}s)")

            client = SimpleCDPClient(ws_url, timeout=10.0)
            await asyncio.to_thread(client.connect)
            self._clients[session_id] = client

            async def _on_frame(frame_payload: dict[str, Any]) -> None:
                await self._broadcast_to_viewers(session_id, frame_payload)

            async def _on_url_change(new_url: str) -> None:
                if new_url != session.get("url"):
                    session["url"] = new_url
                    await _push_status()

            current_page_ws = page_ws_url
            bridge = CDPPageBridge(
                page_ws_url,
                on_frame=_on_frame,
                on_url_change=_on_url_change,
                on_network_request=_on_network_request if provider == "proton" else None,
                screencast=headless,
                override_metrics=not bool(xvfb_display),
            )
            await bridge.start()
            self._bridges[session_id] = bridge

            session["status"] = "waiting_login"
            session["message"] = (
                f"Hãy đăng nhập {provider_title} trên màn hình..."
                if headless
                else f"Đã mở cửa sổ Chrome trên máy, hãy đăng nhập {provider_title}..."
            )
            await _push_status()

            login_info: dict[str, Any] | None = None
            captured_cookies: dict[str, str] = {}

            while time.monotonic() < deadline and not session["cancelled"]:
                if proc.poll() is not None:
                    raise RuntimeError("Trình duyệt đã đóng trước khi hoàn tất đăng nhập VPN")
                try:
                    targets = await asyncio.to_thread(
                        _http_get_json, f"http://127.0.0.1:{port}/json/list", 1.5
                    )
                except Exception:
                    targets = []

                pages = [
                    tgt
                    for tgt in (targets if isinstance(targets, list) else [])
                    if isinstance(tgt, dict)
                    and tgt.get("type") == "page"
                    and tgt.get("webSocketDebuggerUrl")
                ]
                if pages:
                    preferred = None
                    if len(pages) > 1:
                        external = [
                            p for p in pages
                            if p.get("url") and not _is_home(str(p.get("url")))
                            and not str(p.get("url")).startswith("about:")
                        ]
                        if external:
                            preferred = external[-1]
                    if preferred is None:
                        home_pages = [p for p in pages if _is_home(str(p.get("url") or ""))]
                        preferred = home_pages[0] if home_pages else pages[0]

                    target_ws = str(preferred["webSocketDebuggerUrl"])
                    target_url = str(preferred.get("url") or "")
                    if target_ws != current_page_ws:
                        current_page_ws = target_ws
                        try:
                            await bridge.switch_target(target_ws)
                        except Exception as exc:
                            log.debug("VPN login switch_target failed: %s", exc)
                    if target_url and target_url != session.get("url"):
                        session["url"] = target_url
                        await _push_status()

                cur_url = str(session.get("url") or "")
                parsed_cur = urlparse(cur_url)
                on_home = _is_home(cur_url)
                on_auth_path = parsed_cur.path.startswith("/auth") or parsed_cur.path.startswith("/login")

                if on_home and not on_auth_path:
                    try:
                        if provider == "surfshark":
                            check = await bridge.eval_js(SURFSHARK_CHECK_LOGIN_JS, timeout=15.0)
                            if isinstance(check, dict) and check.get("loggedIn"):
                                raw = await asyncio.to_thread(client.call, "Storage.getCookies")
                                captured_cookies = self._filter_cookies_by_domains(
                                    raw.get("cookies") or [], cookie_domains
                                )
                                login_info = check
                                break
                        else:
                            raw = await asyncio.to_thread(client.call, "Storage.getCookies")
                            captured_cookies = self._filter_cookies_by_domains(
                                raw.get("cookies") or [], cookie_domains
                            )
                            if not captured_meta["x_pm_uid"]:
                                for ck_name in captured_cookies:
                                    if ck_name.startswith("AUTH-") and len(ck_name) > 5:
                                        captured_meta["x_pm_uid"] = ck_name[5:]
                                        break
                            check = await bridge.eval_js(
                                build_proton_check_js(
                                    captured_meta["x_pm_uid"],
                                    captured_meta["x_pm_appversion"],
                                ),
                                timeout=15.0,
                            )
                            if isinstance(check, dict) and check.get("loggedIn"):
                                if check.get("uid"):
                                    captured_meta["x_pm_uid"] = str(check["uid"])
                                if check.get("appVersion"):
                                    captured_meta["x_pm_appversion"] = str(check["appVersion"])
                                if check.get("apiOrigin"):
                                    captured_meta["api_origin"] = str(check["apiOrigin"])
                                login_info = check
                                break
                    except Exception as exc:
                        log.debug("VPN login poll ignored transient error: %s", exc)
                await asyncio.sleep(2.0)

            if session["cancelled"]:
                return
            if not login_info:
                raise TimeoutError(f"Đăng nhập {provider_title} quá thời gian ({timeout}s)")

            session["status"] = "provisioning"
            session["message"] = (
                f"Đã xác thực {provider_title}, đang lưu phiên và tạo cấu hình WireGuard..."
                if int(session.get("auto_count") or 0) > 0
                else f"Đã xác thực {provider_title}, đang lưu tài khoản..."
            )
            await _push_status()

            if on_connected is not None:
                res = await on_connected(
                    bridge=bridge,
                    cookies=captured_cookies,
                    info=login_info,
                    meta=dict(captured_meta),
                    session=session,
                )
                if isinstance(res, dict) and res.get("ok") is False:
                    if res.get("vpn_account") and isinstance(res["vpn_account"], dict):
                        session["vpn_account"] = res["vpn_account"]
                        session["vpn_account_id"] = res["vpn_account"].get("id")
                    err_msg = str(res.get("error") or f"Không thể hoàn tất cấu hình {provider_title}")
                    await _close_browser_and_persist(persist_vid=str(session.get("vpn_account_id") or ""))
                    session["status"] = "failed"
                    session["error"] = err_msg
                    session["message"] = err_msg
                    await _push_status()
                    await asyncio.sleep(1.5)
                    return
                if isinstance(res, dict):
                    for key in ("vpn_account", "added_count", "ok_count", "auto_disabled_count", "avg_score", "grade_counts", "errors"):
                        if key in res:
                            session[key] = res[key]
                    if res.get("vpn_account") and isinstance(res["vpn_account"], dict):
                        session["vpn_account_id"] = res["vpn_account"].get("id")
                    session["message"] = str(res.get("message") or f"Đã kết nối {provider_title}")
            else:
                session["message"] = f"Đã kết nối {provider_title}"

            await _close_browser_and_persist(persist_vid=str(session.get("vpn_account_id") or ""))
            session["status"] = "succeeded"
            await _push_status()
            await asyncio.sleep(1.5)
        except asyncio.CancelledError:
            session["status"] = "cancelled"
            session["message"] = f"Đã hủy kết nối {provider_title}"
            await _push_status()
        except Exception as exc:
            log.warning("[VPN_LOGIN] Session %s (%s) failed: %s", session_id, provider, exc)
            if not session["cancelled"]:
                session["status"] = "failed"
                session["error"] = str(exc)
                session["message"] = f"Kết nối {provider_title} thất bại: {exc}"
                await _push_status()
        finally:
            try:
                self._bridges.pop(session_id, None)
                self._clients.pop(session_id, None)
                self._meta.pop(session_id, None)
                await _close_browser_and_persist()
                if using_existing_profile:
                    await asyncio.to_thread(prune_vpn_profile_dir, profile_dir)
                elif not profile_saved:
                    shutil.rmtree(profile_dir, ignore_errors=True)
            finally:
                if relay is not None:
                    try:
                        await asyncio.to_thread(relay.close)
                    except Exception:
                        pass
                if locked_vid:
                    release_vpn_profile(locked_vid)
                self._cancel_disconnect_timer(session_id)
                self._tasks.pop(session_id, None)

    async def cancel_session(self, session_id: str) -> bool:
        self._cancel_disconnect_timer(session_id)
        session = self._sessions.get(session_id)
        if not session:
            return False
        session["cancelled"] = True
        if session["status"] in {"starting", "waiting_login", "browsing", "saving", "provisioning"}:
            session["status"] = "cancelled"
            mode = session.get("mode")
            if mode == "browse":
                session["message"] = "Browser session closed"
            elif mode == "vpn":
                session["message"] = "Đã hủy kết nối VPN"
            else:
                session["message"] = "Guided login cancelled"
            await self._broadcast_to_viewers(session_id, {"type": "status", **session})
        task = self._tasks.get(session_id)
        if task and not task.done():
            task.cancel()
        return True

    @staticmethod
    def _persist_cookies(
        store: Any,
        cookies: dict[str, str],
        cookies_exp: dict[str, int],
        label: str = "",
        account_id: str = "",
        proxy: dict[str, Any] | None = None,
        save_proxy: bool = False,
        max_accounts_per_proxy: int = MAX_ACCOUNTS_PER_PROXY,
    ) -> tuple[dict[str, Any], bool]:
        if save_proxy and proxy:
            existing_acc = store.get_account(account_id) if account_id else None
            prev_server = (existing_acc.get("proxy") or {}).get("server") if existing_acc else None
            if prev_server != proxy.get("server"):
                err = proxy_capacity_error(
                    list(store.accounts),
                    proxy,
                    exclude_account_id=account_id or None,
                    limit=max_accounts_per_proxy,
                )
                if err:
                    raise ValueError(err)
        if account_id:
            extra: dict[str, Any] = {}
            if save_proxy and proxy:
                extra["proxy"] = proxy
                extra["proxy_status"] = {}
            acc = store.update_account(
                account_id,
                cookies=cookies,
                cookies_exp=cookies_exp or None,
                expiry_anchor=int(time.time()),
                ok=True,
                note="Session valid",
                **extra,
            )
            if not acc:
                raise RuntimeError(f"Account not found: {account_id}")
            return acc, True
        final_label = label or f"muse-{time.strftime('%m%d-%H%M')}"
        acc = store.add_account(cookies, label=final_label, cookies_exp=cookies_exp or None)
        if save_proxy and proxy:
            acc = store.update_account(acc["id"], proxy=proxy, proxy_status={}) or acc
        return acc, False

    async def _run_session(
        self,
        *,
        session_id: str,
        chrome_path: str,
        store: Any,
        label: str,
        account_id: str,
        timeout: int,
        headless: bool,
        proxy: dict[str, Any] | None = None,
        save_proxy: bool = False,
        start_url: str = MUSE_LOGIN_URL,
        site_host: str = "muse.ai",
        on_tick: Callable[[CDPPageBridge, dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
        on_saved: Callable[[str], Coroutine[Any, Any, dict[str, Any] | None]] | None = None,
        mode: str = "login",
        initial_cookies: dict[str, str] | None = None,
        initial_cookies_exp: dict[str, int] | None = None,
        max_accounts_per_proxy: int = MAX_ACCOUNTS_PER_PROXY,
    ) -> None:
        session = self._sessions[session_id]
        session_mode = "browse" if mode == "browse" else "login"
        profile_dir = tempfile.mkdtemp(prefix="muse2api-guided-")
        port = allocate_ephemeral_port()
        proc: subprocess.Popen | None = None
        xvfb_proc: subprocess.Popen | None = None
        client: SimpleCDPClient | None = None
        bridge: CDPPageBridge | None = None
        relay: HTTPProxyRelay | None = None
        current_page_ws: str | None = None

        async def _push_status() -> None:
            await self._broadcast_to_viewers(session_id, {"type": "status", **session})

        try:
            launch_url = "about:blank" if (session_mode == "browse" and initial_cookies) else start_url
            extra_args: list[str] = []
            if proxy:
                relay = HTTPProxyRelay(proxy)
                extra_args.extend([
                    f"--proxy-server={relay.url}",
                    "--proxy-bypass-list=<-loopback>",
                ])
            proc, xvfb_proc, xvfb_display = await asyncio.to_thread(
                _launch_interactive_chromium,
                chrome_path,
                port,
                profile_dir,
                launch_url,
                headless=headless,
                extra_args=extra_args,
            )

            deadline = time.monotonic() + max(30, int(timeout))
            ws_url: str | None = None
            page_ws_url: str | None = None

            while time.monotonic() < deadline and not session["cancelled"]:
                if proc.poll() is not None:
                    raise RuntimeError(
                        "Browser window closed"
                        if session_mode == "browse"
                        else "Browser window closed before login completed"
                    )
                try:
                    if not ws_url:
                        version = await asyncio.to_thread(
                            _http_get_json, f"http://127.0.0.1:{port}/json/version", 1.5
                        )
                        ws_url = version.get("webSocketDebuggerUrl")
                    if ws_url and not page_ws_url:
                        targets = await asyncio.to_thread(
                            _http_get_json, f"http://127.0.0.1:{port}/json/list", 1.5
                        )
                        for tgt in targets if isinstance(targets, list) else []:
                            if (
                                isinstance(tgt, dict)
                                and tgt.get("type") == "page"
                                and tgt.get("webSocketDebuggerUrl")
                            ):
                                page_ws_url = str(tgt["webSocketDebuggerUrl"])
                                break
                    if ws_url and page_ws_url:
                        break
                except Exception:
                    await asyncio.sleep(0.35)

            if session["cancelled"]:
                return
            if not ws_url or not page_ws_url:
                raise TimeoutError(f"Browser start timed out after {timeout}s")

            client = SimpleCDPClient(ws_url, timeout=10.0)
            await asyncio.to_thread(client.connect)
            self._clients[session_id] = client

            async def _on_frame(frame_payload: dict[str, Any]) -> None:
                await self._broadcast_to_viewers(session_id, frame_payload)

            async def _on_url_change(new_url: str) -> None:
                if new_url != session.get("url"):
                    session["url"] = new_url
                    await _push_status()

            current_page_ws = page_ws_url
            bridge = CDPPageBridge(
                page_ws_url,
                on_frame=_on_frame,
                on_url_change=_on_url_change,
                override_metrics=not bool(xvfb_display),
            )
            await bridge.start()
            self._bridges[session_id] = bridge

            if session_mode == "browse":
                if initial_cookies:
                    for ck_param in build_seed_cookies(initial_cookies, initial_cookies_exp, site_host):
                        try:
                            await bridge.call("Network.setCookie", ck_param)
                        except Exception as exc:
                            log.debug("Browse seed cookie %s ignored: %s", ck_param.get("name"), exc)
                    await bridge.call("Page.navigate", {"url": start_url})

                session["status"] = "browsing"
                session["message"] = f"Browser ready: {label or account_id}"
                await _push_status()

                known_targets: set[str] = {current_page_ws}
                while time.monotonic() < deadline and not session["cancelled"]:
                    meta = self._meta.get(session_id)
                    if meta and meta.get("close_requested"):
                        await asyncio.sleep(0.4)
                        return
                    if proc.poll() is not None:
                        session["status"] = "cancelled"
                        session["message"] = "Browser window closed"
                        await _push_status()
                        return
                    try:
                        targets = await asyncio.to_thread(
                            _http_get_json, f"http://127.0.0.1:{port}/json/list", 1.5
                        )
                    except Exception:
                        targets = []
                    pages = [
                        tgt
                        for tgt in (targets if isinstance(targets, list) else [])
                        if isinstance(tgt, dict)
                        and tgt.get("type") == "page"
                        and tgt.get("webSocketDebuggerUrl")
                    ]
                    if pages:
                        page_map = {str(p["webSocketDebuggerUrl"]): p for p in pages}
                        new_ws = [ws for ws in page_map if ws not in known_targets]
                        if new_ws:
                            target_ws = new_ws[0]
                            known_targets.update(page_map.keys())
                        elif current_page_ws in page_map:
                            target_ws = current_page_ws
                        else:
                            target_ws = str(pages[0]["webSocketDebuggerUrl"])
                            known_targets.add(target_ws)

                        if target_ws != current_page_ws:
                            current_page_ws = target_ws
                            try:
                                await bridge.switch_target(target_ws)
                            except Exception as exc:
                                log.debug("Browse switch_target failed: %s", exc)
                        target_url = str(page_map[target_ws].get("url") or "")
                        if target_url and target_url != "about:blank" and target_url != session.get("url"):
                            session["url"] = target_url
                            await _push_status()
                    await asyncio.sleep(1.5)

                if not session["cancelled"] and not (self._meta.get(session_id) or {}).get("close_requested"):
                    session["status"] = "cancelled"
                    session["message"] = f"Browser session timed out after {timeout}s"
                    await _push_status()
                return

            session["status"] = "waiting_login"
            session["message"] = "Waiting for Muse login in browser..."
            await _push_status()

            captured_cookies: dict[str, str] | None = None
            captured_exp: dict[str, int] = {}

            while time.monotonic() < deadline and not session["cancelled"]:
                if proc.poll() is not None:
                    raise RuntimeError("Browser window closed before login completed")
                try:
                    targets = await asyncio.to_thread(
                        _http_get_json, f"http://127.0.0.1:{port}/json/list", 1.5
                    )
                except Exception:
                    targets = []

                pages = [
                    tgt
                    for tgt in (targets if isinstance(targets, list) else [])
                    if isinstance(tgt, dict)
                    and tgt.get("type") == "page"
                    and tgt.get("webSocketDebuggerUrl")
                ]
                # Follow OAuth popups (non-muse pages opened later) or fall back to muse.ai page
                if pages:
                    preferred = None
                    if len(pages) > 1:
                        non_muse = [
                            p for p in pages
                            if p.get("url") and not is_muse_page_url(str(p.get("url")), site_host)
                            and not str(p.get("url")).startswith("about:")
                        ]
                        if non_muse:
                            preferred = non_muse[-1]
                    if preferred is None:
                        muse_pages = [p for p in pages if is_muse_page_url(str(p.get("url") or ""), site_host)]
                        preferred = muse_pages[0] if muse_pages else pages[0]

                    target_ws = str(preferred["webSocketDebuggerUrl"])
                    target_url = str(preferred.get("url") or "")
                    if target_ws != current_page_ws:
                        current_page_ws = target_ws
                        try:
                            await bridge.switch_target(target_ws)
                        except Exception as exc:
                            log.debug("Guided login switch_target failed: %s", exc)
                    if target_url and target_url != session.get("url"):
                        session["url"] = target_url
                        await _push_status()

                on_muse = any(is_muse_page_url(str(p.get("url") or ""), site_host) for p in pages)
                if on_muse:
                    res = await asyncio.to_thread(client.call, "Storage.getCookies")
                    cookies, cookies_exp, ok = extract_muse_cookies(res.get("cookies") or [], site_host)
                    if ok:
                        # Give muse.ai ~2.5s to finish writing companion cookies (hatch_vml, etc.)
                        await asyncio.sleep(2.5)
                        res2 = await asyncio.to_thread(client.call, "Storage.getCookies")
                        cookies2, cookies_exp2, ok2 = extract_muse_cookies(res2.get("cookies") or [], site_host)
                        if ok2:
                            captured_cookies, captured_exp = cookies2, cookies_exp2
                        else:
                            captured_cookies, captured_exp = cookies, cookies_exp
                        break
                if on_tick is not None and bridge is not None and not session["cancelled"]:
                    try:
                        await on_tick(bridge, session)
                    except Exception as exc:
                        log.debug("Guided login on_tick ignored transient error: %s", exc)
                await asyncio.sleep(1.5)

            if session["cancelled"]:
                return
            if not captured_cookies:
                raise TimeoutError(f"Login timed out after {timeout}s")

            session["status"] = "saving"
            session["message"] = "Saving account cookies..."
            await _push_status()

            acc, updated = self._persist_cookies(
                store=store,
                cookies=captured_cookies,
                cookies_exp=captured_exp,
                label=label,
                account_id=account_id,
                proxy=proxy,
                save_proxy=save_proxy,
                max_accounts_per_proxy=max_accounts_per_proxy,
            )
            session["account_id"] = acc.get("id")
            session["label"] = acc.get("label")
            session["cookie_count"] = len(captured_cookies)
            session["expires_at"] = acc.get("expires_at")
            session["updated"] = updated
            if on_saved is not None and acc.get("id"):
                session["message"] = "Verifying Muse account usability..."
                await _push_status()
                try:
                    verify_res = await on_saved(str(acc["id"]))
                except Exception as exc:
                    log.debug("Guided login post-save verification skipped: %s", exc)
                    verify_res = None
                if isinstance(verify_res, dict) and verify_res.get("block_reason"):
                    block_msg = str(verify_res.get("error") or "Account blocked on muse.ai")
                    session["status"] = "failed"
                    session["block_reason"] = str(verify_res["block_reason"])
                    session["error"] = block_msg
                    session["message"] = block_msg
                    await _push_status()
                    await asyncio.sleep(1.5)
                    return
            session["status"] = "succeeded"
            session["message"] = (
                f"Updated account: {acc.get('label')} ({acc.get('id')})"
                if updated
                else f"Added account: {acc.get('label')} ({acc.get('id')})"
            )
            await _push_status()
            await asyncio.sleep(1.5)
        except asyncio.CancelledError:
            session["status"] = "cancelled"
            session["message"] = "Guided login cancelled"
            await _push_status()
        except Exception as exc:
            log.warning("[GUIDED_LOGIN] Session %s failed: %s", session_id, exc)
            if not session["cancelled"]:
                session["status"] = "failed"
                session["error"] = str(exc)
                session["message"] = f"Guided login failed: {exc}"
                await _push_status()
        finally:
            self._bridges.pop(session_id, None)
            self._clients.pop(session_id, None)
            self._meta.pop(session_id, None)
            if bridge is not None:
                await bridge.close()
            if client is not None:
                client.close()
            if proc is not None:
                await asyncio.to_thread(_terminate_process, proc)
            if xvfb_proc is not None:
                await asyncio.to_thread(_terminate_process, xvfb_proc)
            if relay is not None:
                try:
                    relay.close()
                except Exception:
                    pass
            shutil.rmtree(profile_dir, ignore_errors=True)
            self._cancel_disconnect_timer(session_id)
            self._tasks.pop(session_id, None)


guided_login_manager = GuidedLoginManager()
