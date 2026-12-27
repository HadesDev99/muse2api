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
import time
from typing import Any, Callable, Coroutine
import urllib.request
from urllib.parse import urlparse
import uuid

from muse2api.proxy import HTTPProxyRelay, MAX_ACCOUNTS_PER_PROXY, proxy_capacity_error, public_proxy

log = logging.getLogger("muse2api.guided_login")

MUSE_LOGIN_URL = "https://muse.ai/"
MAX_CONCURRENT_BROWSE_SESSIONS = 4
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

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        message = json.dumps(
            {"id": req_id, "method": method, "params": params or {}},
            separators=(",", ":"),
        ).encode("utf-8")
        self._send_frame(0x1, message)
        while True:
            raw = self._read_message()
            data = json.loads(raw)
            if data.get("id") != req_id:
                continue
            if data.get("error"):
                raise RuntimeError(f"CDP {method} failed: {data['error']}")
            return data.get("result") or {}


class CDPPageBridge:
    """Async CDP bridge streaming JPEG screencast frames and forwarding input."""

    VIEWPORT_WIDTH = 1280
    VIEWPORT_HEIGHT = 800

    def __init__(
        self,
        page_ws_url: str,
        on_frame: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
        on_url_change: Callable[[str], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self.page_ws_url = page_ws_url
        self._on_frame = on_frame
        self._on_url_change = on_url_change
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


def _terminate_process(proc: subprocess.Popen) -> None:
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


class GuidedLoginManager:
    """Manages isolated Chromium sessions for interactive Muse.ai login."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}
        self._secrets: dict[str, str] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._bridges: dict[str, CDPPageBridge] = {}
        self._clients: dict[str, SimpleCDPClient] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self._viewers: dict[str, set[Any]] = {}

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

        active_states = {"starting", "waiting_login", "browsing", "saving"}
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
        else:
            for active_id, active_session in list(self._sessions.items()):
                if (
                    active_session.get("status") in active_states
                    and active_session.get("mode", "login") != "browse"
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

    async def cancel_session(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if not session:
            return False
        session["cancelled"] = True
        if session["status"] in {"starting", "waiting_login", "browsing", "saving"}:
            session["status"] = "cancelled"
            session["message"] = (
                "Browser session closed"
                if session.get("mode") == "browse"
                else "Guided login cancelled"
            )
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
        client: SimpleCDPClient | None = None
        bridge: CDPPageBridge | None = None
        relay: HTTPProxyRelay | None = None
        current_page_ws: str | None = None

        async def _push_status() -> None:
            await self._broadcast_to_viewers(session_id, {"type": "status", **session})

        try:
            launch_url = "about:blank" if (session_mode == "browse" and initial_cookies) else start_url
            cmd = [
                chrome_path,
                f"--remote-debugging-port={port}",
                "--remote-allow-origins=*",
                f"--user-data-dir={profile_dir}",
                "--window-size=1280,820",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ]
            if proxy:
                relay = HTTPProxyRelay(proxy)
                cmd.extend([
                    f"--proxy-server={relay.url}",
                    "--proxy-bypass-list=<-loopback>",
                ])
            if headless:
                cmd.extend(["--headless=new", "--disable-gpu"])
                if is_running_in_docker() or os.environ.get("CI") == "true":
                    cmd.append("--no-sandbox")
            cmd.append(launch_url)

            popen_kwargs: dict[str, Any] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                if headless:
                    flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
                popen_kwargs["creationflags"] = flags
            else:
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)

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
            if relay is not None:
                try:
                    relay.close()
                except Exception:
                    pass
            shutil.rmtree(profile_dir, ignore_errors=True)
            self._tasks.pop(session_id, None)


guided_login_manager = GuidedLoginManager()
