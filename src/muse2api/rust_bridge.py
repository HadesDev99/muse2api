"""Process manager and HTTP client for the high-concurrency Rust Noise worker sidecar."""
from __future__ import annotations

import asyncio
import atexit
import base64
import binascii
from collections import deque
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref

import requests

log = logging.getLogger("muse2api.rust_worker")

_LOCK = threading.Lock()
_SESSION_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_BASE_URL: str = ""
_SESSION: requests.Session | None = None
_EVER_SPAWNED: bool = False
_LAST_RESTART_AT: float = 0.0
_RESTART_COOLDOWN_SEC: float = 15.0
_LAST_HEALTH_OK_AT: float = 0.0
_LAST_HEALTH_PROBE_AT: float = 0.0
_EXTERNAL_HEALTHY: bool = False
_HEALTH_CACHE_TTL_SEC: float = 5.0
_STALE_KEEPALIVE_RETRY_WINDOW_SEC: float = 1.0
_WORKER_SUPPORTS_REF_PATH: bool | None = None
_LEGACY_REF_WARNED: bool = False


class _RustWorkerHTTPError(RuntimeError):
    def __init__(self, status: int, body_text: str = "", prefix: str = "Rust worker"):
        self.status = int(status)
        self.body_text = body_text
        msg = f"{prefix} HTTP {self.status}: {body_text[:200]}" if body_text else f"{prefix} HTTP {self.status}"
        super().__init__(msg)


def _supports_ref_path() -> bool:
    return _WORKER_SUPPORTS_REF_PATH is not False


def _mark_legacy_ref_worker(reason: str) -> None:
    global _WORKER_SUPPORTS_REF_PATH, _LEGACY_REF_WARNED
    _WORKER_SUPPORTS_REF_PATH = False
    if not _LEGACY_REF_WARNED:
        _LEGACY_REF_WARNED = True
        log.warning(
            "[Rust Engine] Connected muse-noise-worker lacks ref path support (%s); "
            "falling back to inline base64 refs. Rebuild or restart muse-noise-worker to restore zero-copy spooling.",
            reason,
        )


def _has_path_refs(refs_payload: list[dict]) -> bool:
    return any(isinstance(item, dict) and bool(item.get("path")) for item in refs_payload)


def _is_legacy_ref_schema_422(status: int, body_text: str) -> bool:
    return int(status) == 422 and "data_base64" in (body_text or "")


def _inline_spooled_refs(refs_payload: list[dict]) -> list[dict]:
    from muse2api.engine import MuseGenerationError
    inlined: list[dict] = []
    for idx, item in enumerate(refs_payload, 1):
        p = item.get("path") if isinstance(item, dict) else None
        if p and not item.get("data_base64"):
            try:
                with open(p, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
            except OSError as exc:
                raise MuseGenerationError(f"Failed to read reference file #{idx}") from exc
            entry = {k: v for k, v in item.items() if k != "path"}
            entry["data_base64"] = b64
            inlined.append(entry)
        else:
            inlined.append(item)
    return inlined


async def _read_async_error_body(reader: asyncio.StreamReader, headers: dict[str, str], deadline: float) -> str:
    try:
        rem = min(2.0, max(0.2, deadline - time.monotonic()))
        if "chunked" in headers.get("transfer-encoding", "").lower():
            chunks: list[bytes] = []
            total = 0
            async for ch in _read_chunked_bytes(reader, time.monotonic() + rem):
                chunks.append(ch)
                total += len(ch)
                if total >= 4096:
                    break
            raw = b"".join(chunks)[:4096]
        elif "content-length" in headers:
            clen = max(0, int(headers["content-length"]))
            raw = await asyncio.wait_for(reader.readexactly(min(clen, 4096)), timeout=rem) if clen > 0 else b""
        else:
            raw = await asyncio.wait_for(reader.read(4096), timeout=rem)
        return raw.decode("utf-8", "replace")
    except Exception:
        return ""


def _get_session() -> requests.Session:
    global _SESSION
    sess = _SESSION
    if sess is not None:
        return sess
    with _SESSION_LOCK:
        if _SESSION is None:
            s = requests.Session()
            s.trust_env = False
            adapter = requests.adapters.HTTPAdapter(pool_connections=256, pool_maxsize=12000)
            s.mount("http://", adapter)
            _SESSION = s
        return _SESSION


# ------------------------- Async Loopback HTTP/1.1 Client (10k+ concurrent, 0 threads) -------------------------
_ASYNC_POOL_IDLE_MAX = 8192
_ASYNC_POOL_IDLE_TTL = 45.0
_ASYNC_STREAM_LIMIT = 4 * 1024 * 1024
_ASYNC_POOLS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _AsyncRustPool]" = weakref.WeakKeyDictionary()


class _AsyncRustPool:
    """Lightweight per-loop keep-alive pool for loopback IPC with muse-noise-worker."""

    def __init__(self):
        self._idle: dict[tuple[str, int], deque[tuple[asyncio.StreamReader, asyncio.StreamWriter, float]]] = {}

    @staticmethod
    def _close_writer(writer: asyncio.StreamWriter) -> None:
        try:
            writer.close()
        except Exception:
            pass

    async def acquire(self, host: str, port: int, connect_timeout: float = 10.0) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bool]:
        key = (host, port)
        now = time.monotonic()
        q = self._idle.get(key)
        while q:
            reader, writer, ts = q.pop()
            if (now - ts) < _ASYNC_POOL_IDLE_TTL and not writer.is_closing() and not reader.at_eof():
                return reader, writer, True
            self._close_writer(writer)
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, limit=_ASYNC_STREAM_LIMIT),
            timeout=connect_timeout,
        )
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        return reader, writer, False

    def release(self, host: str, port: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if writer.is_closing() or reader.at_eof():
            self._close_writer(writer)
            return
        key = (host, port)
        q = self._idle.setdefault(key, deque())
        if len(q) >= _ASYNC_POOL_IDLE_MAX:
            _, old_w, _ = q.popleft()
            self._close_writer(old_w)
        q.append((reader, writer, time.monotonic()))

    def close_all(self) -> None:
        for q in self._idle.values():
            while q:
                _, w, _ = q.popleft()
                self._close_writer(w)
        self._idle.clear()


def _get_async_pool() -> _AsyncRustPool:
    loop = asyncio.get_running_loop()
    pool = _ASYNC_POOLS.get(loop)
    if pool is None:
        pool = _AsyncRustPool()
        _ASYNC_POOLS[loop] = pool
    return pool


def close_async_pool() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    pool = _ASYNC_POOLS.pop(loop, None)
    if pool is not None:
        pool.close_all()


def _parse_worker_host_port(cfg=None) -> tuple[str, int]:
    parsed = urllib.parse.urlsplit(worker_url(cfg))
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or int(getattr(cfg, "rust_worker_port", 18619) or 18619)
    return host, port


async def _read_http_head(reader: asyncio.StreamReader, timeout: float) -> tuple[int, dict[str, str]]:
    raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
    lines = raw_head[:-4].decode("latin-1").split("\r\n")
    if not lines:
        raise RuntimeError("Empty HTTP response from Rust worker")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[1].isdigit():
        raise RuntimeError(f"Malformed HTTP status from Rust worker: {lines[0][:80]}")
    status = int(parts[1])
    headers: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers


async def _read_chunked_bytes(reader: asyncio.StreamReader, deadline: float):
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise asyncio.TimeoutError("Rust worker stream timed out")
        size_line = await asyncio.wait_for(reader.readline(), timeout=rem)
        if not size_line:
            raise EOFError("Unexpected EOF reading chunk size from Rust worker")
        size_hex = size_line.split(b";", 1)[0].strip()
        if not size_hex:
            continue
        size = int(size_hex, 16)
        if size == 0:
            # Consume trailing headers and final CRLF.
            while True:
                rem_t = max(1.0, deadline - time.monotonic())
                trailer = await asyncio.wait_for(reader.readline(), timeout=rem_t)
                if not trailer or trailer in (b"\r\n", b"\n"):
                    return
        rem_d = deadline - time.monotonic()
        if rem_d <= 0:
            raise asyncio.TimeoutError("Rust worker stream timed out")
        data = await asyncio.wait_for(reader.readexactly(size), timeout=rem_d)
        await asyncio.wait_for(reader.readexactly(2), timeout=max(1.0, deadline - time.monotonic()))
        yield data


async def _async_post_json(cfg, path: str, payload: dict, timeout: float) -> dict:
    host, port = _parse_worker_host_port(cfg)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req_head = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: keep-alive\r\n\r\n"
    ).encode("ascii")
    pool = _get_async_pool()
    deadline = time.monotonic() + max(5.0, float(timeout))

    for attempt in range(2):
        reader, writer, reused = await pool.acquire(host, port, connect_timeout=min(10.0, max(1.0, deadline - time.monotonic())))
        send_t0 = time.monotonic()
        try:
            writer.write(req_head)
            writer.write(body)
            await asyncio.wait_for(writer.drain(), timeout=min(15.0, max(1.0, deadline - time.monotonic())))
            rem = max(1.0, deadline - time.monotonic())
            status, headers = await _read_http_head(reader, rem)
        except Exception as exc:
            pool._close_writer(writer)
            # Only retry immediate stale-keepalive EOF/reset before the worker starts executing.
            is_stale_conn = (
                reused
                and attempt == 0
                and isinstance(exc, (ConnectionError, EOFError, asyncio.IncompleteReadError))
                and (time.monotonic() - send_t0) < _STALE_KEEPALIVE_RETRY_WINDOW_SEC
                and time.monotonic() < deadline
            )
            if is_stale_conn:
                continue
            raise

        try:
            if "chunked" in headers.get("transfer-encoding", "").lower():
                chunks: list[bytes] = []
                async for ch in _read_chunked_bytes(reader, deadline):
                    chunks.append(ch)
                resp_body = b"".join(chunks)
            elif "content-length" in headers:
                clen = int(headers["content-length"])
                rem = max(1.0, deadline - time.monotonic())
                resp_body = await asyncio.wait_for(reader.readexactly(clen), timeout=rem) if clen > 0 else b""
            else:
                rem = max(1.0, deadline - time.monotonic())
                resp_body = await asyncio.wait_for(reader.read(), timeout=rem)
                headers["connection"] = "close"
        except Exception:
            pool._close_writer(writer)
            raise

        if headers.get("connection", "").lower() == "close":
            pool._close_writer(writer)
        else:
            pool.release(host, port, reader, writer)

        if status < 200 or status >= 300:
            raise _RustWorkerHTTPError(status, resp_body[:512].decode("utf-8", "replace"))
        return json.loads(resp_body.decode("utf-8"))
    raise RuntimeError("Rust worker request failed after retry")


def worker_url(cfg=None) -> str:
    if _BASE_URL:
        return _BASE_URL
    env_url = (os.environ.get("MUSE2API_RUST_WORKER_URL") or "").strip().rstrip("/")
    if env_url:
        return env_url
    port = int(getattr(cfg, "rust_worker_port", 18619) or 18619)
    return f"http://127.0.0.1:{port}"


def _is_runnable(path: str) -> bool:
    if not path or not os.path.isfile(path):
        return False
    return True if os.name == "nt" else os.access(path, os.X_OK)


def _find_binary(cfg=None) -> str:
    exe_name = "muse-noise-worker.exe" if os.name == "nt" else "muse-noise-worker"
    cand = (getattr(cfg, "rust_worker_bin", "") or os.environ.get("MUSE2API_RUST_WORKER_BIN") or "").strip()
    if _is_runnable(cand):
        return cand
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    base_dir = (getattr(cfg, "base_dir", "") or "").strip()
    search_paths = [
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), exe_name),
        os.path.join(base_dir, "rust-worker", "target", "release", exe_name) if base_dir else "",
        os.path.join(repo_root, "rust-worker", "target", "release", exe_name),
        os.path.join(base_dir, exe_name) if base_dir else "",
        "/usr/local/bin/muse-noise-worker",
        shutil.which(exe_name) or "",
    ]
    for path in search_paths:
        if _is_runnable(path):
            return path
    return ""


def health(cfg=None, timeout: float = 1.0) -> dict | None:
    global _LAST_HEALTH_OK_AT, _EXTERNAL_HEALTHY, _WORKER_SUPPORTS_REF_PATH, _LEGACY_REF_WARNED
    url = worker_url(cfg)
    if not url:
        return None
    try:
        r = _get_session().get(f"{url}/health", timeout=timeout)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, dict) and data.get("status") == "ok":
                _LAST_HEALTH_OK_AT = time.monotonic()
                _EXTERNAL_HEALTHY = True
                if "supports_ref_path" in data:
                    _WORKER_SUPPORTS_REF_PATH = bool(data["supports_ref_path"])
                    if _WORKER_SUPPORTS_REF_PATH:
                        _LEGACY_REF_WARNED = False
                elif data.get("engine") == "rust-noise-tokio":
                    _mark_legacy_ref_worker("worker /health does not advertise supports_ref_path")
                return data
    except Exception:
        _EXTERNAL_HEALTHY = False
        return None
    _EXTERNAL_HEALTHY = False
    return None


def is_running(cfg=None, *, blocking: bool = True) -> bool:
    global _LAST_RESTART_AT, _LAST_HEALTH_PROBE_AT
    should_restart = False
    rc: int | str | None = None
    with _LOCK:
        proc = _PROC
        if proc is not None and proc.poll() is None:
            return True
        if _EVER_SPAWNED and (proc is None or proc.poll() is not None):
            now = time.monotonic()
            if (now - _LAST_RESTART_AT) >= _RESTART_COOLDOWN_SEC:
                _LAST_RESTART_AT = now
                rc = proc.returncode if proc is not None else "none"
                should_restart = True
    if should_restart:
        log.warning("Rust Noise worker exited unexpectedly (rc=%s); restarting...", rc)
        if not blocking:
            threading.Thread(target=start, args=(cfg,), name="rust-worker-restart", daemon=True).start()
            return False
        if start(cfg):
            return True
    now = time.monotonic()
    if not blocking:
        if _EXTERNAL_HEALTHY and (_BASE_URL or (os.environ.get("MUSE2API_RUST_WORKER_URL") or "").strip()):
            if (now - _LAST_HEALTH_OK_AT) >= _HEALTH_CACHE_TTL_SEC and (now - _LAST_HEALTH_PROBE_AT) >= _HEALTH_CACHE_TTL_SEC:
                _LAST_HEALTH_PROBE_AT = now
                threading.Thread(target=health, args=(cfg, 0.5), name="rust-worker-probe", daemon=True).start()
            return True
        return False
    if _EXTERNAL_HEALTHY and (now - _LAST_HEALTH_OK_AT) < _HEALTH_CACHE_TTL_SEC:
        return True
    return health(cfg, timeout=0.3) is not None


def start(cfg=None) -> bool:
    """Spawn muse-noise-worker if binary exists and not already running."""
    global _PROC, _BASE_URL, _EVER_SPAWNED, _WORKER_SUPPORTS_REF_PATH, _LEGACY_REF_WARNED
    if (os.environ.get("MUSE2API_RUST_WORKER", "1") or "1").strip() == "0":
        return False
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None:
            return True
        _WORKER_SUPPORTS_REF_PATH = None
        _LEGACY_REF_WARNED = False
        if health(cfg, timeout=0.4) is not None:
            _BASE_URL = worker_url(cfg)
            return True
        bin_path = _find_binary(cfg)
        if not bin_path:
            return False
        port = int(getattr(cfg, "rust_worker_port", 18619) or 18619)
        bind = f"127.0.0.1:{port}"
        env = dict(os.environ)
        env["MUSE_RUST_BIND"] = bind
        env["MUSE_RUST_WATCH_STDIN"] = "1"
        try:
            popen_kwargs: dict = {
                "env": env,
                "stdin": subprocess.PIPE,
                "stdout": subprocess.DEVNULL,
                "stderr": None,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True
            _PROC = subprocess.Popen([bin_path], **popen_kwargs)
            _EVER_SPAWNED = True
        except Exception as exc:
            log.warning("Failed to start Rust Noise worker: %s", exc)
            _PROC = None
            return False
        _BASE_URL = f"http://{bind}"

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if _PROC is not None and _PROC.poll() is not None:
            log.warning("Rust Noise worker exited early (rc=%s)", _PROC.returncode)
            stop(disable_restart=False)
            return False
        if health(cfg, timeout=0.4) is not None:
            log.info("[Rust Engine] muse-noise-worker ready (%s)", _BASE_URL)
            return True
        time.sleep(0.08)
    log.warning("Rust Noise worker startup timed out, falling back to Python Noise implementation")
    stop(disable_restart=False)
    return False


def stop(disable_restart: bool = True):
    global _PROC, _EVER_SPAWNED, _WORKER_SUPPORTS_REF_PATH, _LEGACY_REF_WARNED
    with _LOCK:
        proc, _PROC = _PROC, None
        _WORKER_SUPPORTS_REF_PATH = None
        _LEGACY_REF_WARNED = False
        if disable_restart:
            _EVER_SPAWNED = False
    if proc is not None:
        if getattr(proc, "stdin", None) is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


atexit.register(stop)


def evict_account(account_id: str | None):
    if not account_id or not is_running():
        return
    try:
        _get_session().post(
            f"{worker_url()}/v1/evict",
            json={"account_id": account_id},
            timeout=1.5,
        )
    except Exception:
        pass


_BRIDGE_SPOOL_THRESHOLD = 256 * 1024


def _prepare_refs_payload(
    engine,
    refs: list[str],
    temp_files: list[str] | None = None,
) -> list[dict]:
    from muse2api.engine import (
        MAX_REFERENCE_IMAGE_BYTES, MAX_REFERENCE_IMAGES, MAX_REFERENCE_TOTAL_BYTES,
        REF_SPOOL_PREFIX, REFERENCE_MIME_EXT, MuseGenerationError, _MIB,
        parse_ref_spool_token, spool_ref_bytes,
    )
    if len(refs) > MAX_REFERENCE_IMAGES:
        raise MuseGenerationError(f"Maximum {MAX_REFERENCE_IMAGES} reference files allowed")
    use_path = _supports_ref_path()
    data_dir = str(getattr(engine.cfg, "data_dir", "") or "")
    out: list[dict] = []
    total = 0
    for idx, val in enumerate(refs, 1):
        if not val:
            continue
        if isinstance(val, str) and val.startswith(REF_SPOOL_PREFIX):
            mime, real_path = parse_ref_spool_token(val, data_dir)
            if mime not in REFERENCE_MIME_EXT:
                raise MuseGenerationError(f"Unsupported reference file type ({mime})")
            try:
                size = os.path.getsize(real_path)
            except OSError as exc:
                raise MuseGenerationError(f"Failed to stat reference file #{idx}") from exc
            if size > MAX_REFERENCE_IMAGE_BYTES:
                raise MuseGenerationError(
                    f"Reference file exceeds {MAX_REFERENCE_IMAGE_BYTES // _MIB} MiB limit")
            total += size
            if total > MAX_REFERENCE_TOTAL_BYTES:
                raise MuseGenerationError(
                    f"Total reference size exceeds {MAX_REFERENCE_TOTAL_BYTES // _MIB} MiB limit")
            ext = REFERENCE_MIME_EXT.get(mime, ".bin")
            if use_path:
                out.append({
                    "mime": mime,
                    "path": real_path,
                    "ext": ext,
                })
            else:
                try:
                    with open(real_path, "rb") as f:
                        raw_bytes = f.read()
                except OSError as exc:
                    raise MuseGenerationError(f"Failed to read reference file #{idx}") from exc
                out.append({
                    "mime": mime,
                    "data_base64": base64.b64encode(raw_bytes).decode("ascii"),
                    "ext": ext,
                })
            continue
        b64, mime = engine._normalize_image(val)
        if not b64:
            raise MuseGenerationError(f"Failed to read reference file #{idx}")
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise MuseGenerationError(f"Invalid encoding for reference file #{idx}") from None
        total += len(raw)
        if total > MAX_REFERENCE_TOTAL_BYTES:
            raise MuseGenerationError(f"Total reference size exceeds {MAX_REFERENCE_TOTAL_BYTES // _MIB} MiB limit")
        ext = REFERENCE_MIME_EXT.get(mime, ".bin")
        if use_path and temp_files is not None and data_dir and len(raw) >= _BRIDGE_SPOOL_THRESHOLD:
            _, spooled_path = spool_ref_bytes(raw, mime, data_dir)
            temp_files.append(spooled_path)
            out.append({
                "mime": mime,
                "path": spooled_path,
                "ext": ext,
            })
        else:
            out.append({
                "mime": mime,
                "data_base64": b64,
                "ext": ext,
            })
    return out


def _raise_worker_error(kind: str, message: str):
    from muse2api.engine import (
        MuseAuthError, MuseGenerationError, MuseModelRefusalError,
        MuseProxyError, MuseQuotaExhaustedError, MuseServiceBusyError,
    )
    from muse2api.noise_client import NoiseFallbackError
    if kind == "auth":
        raise MuseAuthError(message)
    if kind == "proxy":
        raise MuseProxyError(message)
    if kind == "quota":
        raise MuseQuotaExhaustedError(message)
    if kind == "busy":
        raise MuseServiceBusyError(message)
    if kind == "refusal":
        raise MuseModelRefusalError(message)
    if kind == "fallback":
        raise NoiseFallbackError(message)
    raise MuseGenerationError(message)


def generate_via_rust(
    client,
    creds: dict,
    prompt: str,
    expect: str,
    timeout: float,
    reference_images: list[str],
    on_progress=None,
) -> dict:
    """Delegate Noise generate + push subscribe + disk download to Rust worker."""
    from muse2api.engine import cleanup_spooled_refs
    temp_files: list[str] = []
    try:
        refs_payload = _prepare_refs_payload(client.engine, reference_images, temp_files=temp_files)
        if on_progress:
            try:
                on_progress(20)
            except Exception:
                pass
        payload = {
            "account_id": client.account_id or client._cache_key()[0],
            "creds": {
                "vm_id": creds["vm_id"],
                "token": creds["token"],
                "notary_token": creds.get("notary_token") or "",
            },
            "proxy": client.proxy,
            "prompt": prompt,
            "expect": expect,
            "timeout": max(5.0, float(timeout)),
            "media_dir": client.engine.cfg.media_dir,
            "refs": refs_payload,
        }
        resp = _get_session().post(
            f"{worker_url(client.engine.cfg)}/v1/generate",
            json=payload,
            timeout=max(30.0, float(timeout) + 30.0),
        )
        if (
            resp.status_code == 422
            and _has_path_refs(refs_payload)
            and _is_legacy_ref_schema_422(resp.status_code, resp.text)
        ):
            _mark_legacy_ref_worker("HTTP 422 missing data_base64")
            payload["refs"] = _inline_spooled_refs(refs_payload)
            resp = _get_session().post(
                f"{worker_url(client.engine.cfg)}/v1/generate",
                json=payload,
                timeout=max(30.0, float(timeout) + 30.0),
            )
        resp.raise_for_status()
        data = resp.json()
        if data.get("ok"):
            return data["result"]
        _raise_worker_error(str(data.get("error_kind") or "generation"), str(data.get("message") or "Rust worker error"))
    finally:
        cleanup_spooled_refs(temp_files)


def _prepare_attachments_payload(
    engine,
    attachments: list[dict],
    temp_files: list[str] | None = None,
) -> list[dict]:
    from muse2api.engine import (
        CHAT_ATTACHMENT_MIME_EXT, MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_TOTAL_BYTES,
        MuseGenerationError, _MIB, spool_ref_bytes,
    )
    if len(attachments) > MAX_CHAT_ATTACHMENTS:
        raise MuseGenerationError(f"Maximum {MAX_CHAT_ATTACHMENTS} chat attachments allowed")
    use_path = _supports_ref_path()
    data_dir = str(getattr(engine.cfg, "data_dir", "") or "")
    out: list[dict] = []
    total = 0
    for idx, att in enumerate(attachments, 1):
        norm = att if (isinstance(att, dict) and att.get("data_url") and att.get("mime")) else engine.normalize_chat_attachment(att)
        _, _, b64 = str(norm["data_url"]).partition(",")
        mime = str(norm["mime"])
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise MuseGenerationError(f"Invalid encoding for chat attachment #{idx}") from None
        total += len(raw)
        if total > MAX_CHAT_ATTACHMENT_TOTAL_BYTES:
            raise MuseGenerationError(
                f"Total attachment size exceeds {MAX_CHAT_ATTACHMENT_TOTAL_BYTES // _MIB} MiB limit"
            )
        ext = CHAT_ATTACHMENT_MIME_EXT.get(mime, ".bin")
        entry = {
            "mime": mime,
            "ext": ext,
            "filename": norm.get("filename"),
            "kind": norm.get("kind"),
        }
        if use_path and temp_files is not None and data_dir and len(raw) >= _BRIDGE_SPOOL_THRESHOLD:
            _, spooled_path = spool_ref_bytes(raw, mime, data_dir)
            temp_files.append(spooled_path)
            entry["path"] = spooled_path
        else:
            entry["data_base64"] = b64
        out.append(entry)
    return out


def chat_stream_via_rust(
    client,
    creds: dict,
    prompt: str,
    timeout: float,
    reference_images: list[str],
    stop_event=None,
    emit_events: bool = False,
    session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    attachments: list[dict] | None = None,
):
    """Delegate Noise chat NDJSON push stream to Rust worker and yield incremental text or (kind, text)."""
    from muse2api.engine import (
        MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_TOTAL_BYTES, MuseGenerationError,
        _MIB, cleanup_spooled_refs,
    )
    temp_files: list[str] = []
    try:
        refs_payload = _prepare_refs_payload(client.engine, reference_images, temp_files=temp_files)
        if attachments:
            refs_payload.extend(_prepare_attachments_payload(client.engine, attachments, temp_files=temp_files))
        if len(refs_payload) > MAX_CHAT_ATTACHMENTS:
            raise MuseGenerationError(f"Maximum {MAX_CHAT_ATTACHMENTS} combined images and attachments allowed")
        combined_bytes = 0
        for item in refs_payload:
            if item.get("path"):
                try:
                    combined_bytes += os.path.getsize(item["path"])
                except OSError:
                    pass
            else:
                b64 = item.get("data_base64") or ""
                combined_bytes += (len(b64) * 3) // 4
        if combined_bytes > MAX_CHAT_ATTACHMENT_TOTAL_BYTES:
            raise MuseGenerationError(
                f"Total image and attachment size exceeds {MAX_CHAT_ATTACHMENT_TOTAL_BYTES // _MIB} MiB limit"
            )
        payload = {
            "account_id": client.account_id or client._cache_key()[0],
            "creds": {
                "vm_id": creds["vm_id"],
                "token": creds["token"],
                "notary_token": creds.get("notary_token") or "",
            },
            "proxy": client.proxy,
            "prompt": prompt,
            "timeout": max(5.0, float(timeout)),
            "refs": refs_payload,
            "media_dir": str(getattr(client.engine.cfg, "media_dir", "") or ""),
        }
        if emit_events:
            payload["emit_events"] = True
        if session_id:
            payload["session_id"] = session_id
        if baseline_seq:
            payload["baseline_seq"] = int(baseline_seq)
        for schema_retry in range(2):
            with _get_session().post(
                f"{worker_url(client.engine.cfg)}/v1/chat/stream",
                json=payload,
                stream=True,
                timeout=(10.0, max(30.0, float(timeout) + 15.0)),
            ) as resp:
                if (
                    schema_retry == 0
                    and resp.status_code == 422
                    and _has_path_refs(payload["refs"])
                    and _is_legacy_ref_schema_422(resp.status_code, resp.text)
                ):
                    _mark_legacy_ref_worker("HTTP 422 missing data_base64")
                    payload["refs"] = _inline_spooled_refs(payload["refs"])
                    continue
                resp.raise_for_status()
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if stop_event is not None and stop_event.is_set():
                        return
                    if not raw_line:
                        continue
                    try:
                        ev = json.loads(raw_line)
                    except ValueError:
                        continue
                    etype = ev.get("type")
                    if etype == "delta":
                        txt = ev.get("text")
                        if txt:
                            yield ("text", txt) if emit_events else txt
                    elif etype == "reasoning":
                        txt = ev.get("text")
                        if txt and emit_events:
                            yield ("reasoning", txt)
                    elif etype == "media":
                        if emit_events and ev.get("filename"):
                            yield ("media", {
                                "filename": str(ev["filename"]),
                                "kind": str(ev.get("kind") or "image"),
                                "mime": str(ev.get("mime") or ""),
                                "size": int(ev.get("size") or 0),
                            })
                    elif etype == "done":
                        if turn_meta is not None:
                            if ev.get("session_id"):
                                turn_meta["session_id"] = str(ev["session_id"])
                            if ev.get("seq") is not None:
                                try:
                                    turn_meta["seq"] = int(ev["seq"])
                                except (TypeError, ValueError):
                                    pass
                        return
                    elif etype == "error":
                        _raise_worker_error(
                            str(ev.get("error_kind") or "generation"),
                            str(ev.get("message") or "Rust chat error"),
                        )
                return
    finally:
        cleanup_spooled_refs(temp_files)


def _refs_need_thread_prep(refs: list[str], attachments: list[dict] | None = None) -> bool:
    from muse2api.engine import REF_SPOOL_PREFIX
    if attachments:
        return True
    if not _supports_ref_path() and any(refs):
        return True
    for val in refs:
        if val and not (isinstance(val, str) and val.startswith(REF_SPOOL_PREFIX)):
            return True
    return False


async def agenerate_via_rust(
    client,
    creds: dict,
    prompt: str,
    expect: str,
    timeout: float,
    reference_images: list[str],
    on_progress=None,
) -> dict:
    """Async zero-thread delegation of Noise generate + push subscribe + download to Rust worker."""
    from muse2api.engine import cleanup_spooled_refs
    temp_files: list[str] = []
    try:
        if _refs_need_thread_prep(reference_images):
            refs_payload = await asyncio.to_thread(
                _prepare_refs_payload, client.engine, reference_images, temp_files
            )
        else:
            refs_payload = _prepare_refs_payload(client.engine, reference_images, temp_files=temp_files)
        if on_progress:
            try:
                on_progress(20)
            except Exception:
                pass
        payload = {
            "account_id": client.account_id or client._cache_key()[0],
            "creds": {
                "vm_id": creds["vm_id"],
                "token": creds["token"],
                "notary_token": creds.get("notary_token") or "",
            },
            "proxy": client.proxy,
            "prompt": prompt,
            "expect": expect,
            "timeout": max(5.0, float(timeout)),
            "media_dir": client.engine.cfg.media_dir,
            "refs": refs_payload,
        }
        try:
            data = await _async_post_json(
                client.engine.cfg,
                "/v1/generate",
                payload,
                timeout=max(30.0, float(timeout) + 30.0),
            )
        except _RustWorkerHTTPError as exc:
            if _is_legacy_ref_schema_422(exc.status, exc.body_text) and _has_path_refs(refs_payload):
                _mark_legacy_ref_worker("HTTP 422 missing data_base64")
                payload["refs"] = await asyncio.to_thread(_inline_spooled_refs, refs_payload)
                data = await _async_post_json(
                    client.engine.cfg,
                    "/v1/generate",
                    payload,
                    timeout=max(30.0, float(timeout) + 30.0),
                )
            else:
                raise
        if data.get("ok"):
            return data["result"]
        _raise_worker_error(
            str(data.get("error_kind") or "generation"),
            str(data.get("message") or "Rust worker error"),
        )
    finally:
        if temp_files:
            cleanup_spooled_refs(temp_files)


async def achat_stream_via_rust(
    client,
    creds: dict,
    prompt: str,
    timeout: float,
    reference_images: list[str],
    emit_events: bool = False,
    session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    attachments: list[dict] | None = None,
):
    """Async zero-thread NDJSON chat stream over loopback keep-alive socket to Rust worker."""
    from muse2api.engine import (
        MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_TOTAL_BYTES, MuseGenerationError,
        _MIB, cleanup_spooled_refs,
    )
    temp_files: list[str] = []
    try:
        if _refs_need_thread_prep(reference_images, attachments):
            def _prep_all():
                out = _prepare_refs_payload(client.engine, reference_images, temp_files=temp_files)
                if attachments:
                    out.extend(_prepare_attachments_payload(client.engine, attachments, temp_files=temp_files))
                return out
            refs_payload = await asyncio.to_thread(_prep_all)
        else:
            refs_payload = _prepare_refs_payload(client.engine, reference_images, temp_files=temp_files)

        if len(refs_payload) > MAX_CHAT_ATTACHMENTS:
            raise MuseGenerationError(f"Maximum {MAX_CHAT_ATTACHMENTS} combined images and attachments allowed")
        combined_bytes = 0
        for item in refs_payload:
            if item.get("path"):
                try:
                    combined_bytes += os.path.getsize(item["path"])
                except OSError:
                    pass
            else:
                b64 = item.get("data_base64") or ""
                combined_bytes += (len(b64) * 3) // 4
        if combined_bytes > MAX_CHAT_ATTACHMENT_TOTAL_BYTES:
            raise MuseGenerationError(
                f"Total image and attachment size exceeds {MAX_CHAT_ATTACHMENT_TOTAL_BYTES // _MIB} MiB limit"
            )

        payload: dict = {
            "account_id": client.account_id or client._cache_key()[0],
            "creds": {
                "vm_id": creds["vm_id"],
                "token": creds["token"],
                "notary_token": creds.get("notary_token") or "",
            },
            "proxy": client.proxy,
            "prompt": prompt,
            "timeout": max(5.0, float(timeout)),
            "refs": refs_payload,
            "media_dir": str(getattr(client.engine.cfg, "media_dir", "") or ""),
        }
        if emit_events:
            payload["emit_events"] = True
        if session_id:
            payload["session_id"] = session_id
        if baseline_seq:
            payload["baseline_seq"] = int(baseline_seq)

        host, port = _parse_worker_host_port(client.engine.cfg)
        pool = _get_async_pool()
        deadline = time.monotonic() + max(30.0, float(timeout) + 15.0)
        reader = writer = None
        headers: dict[str, str] = {}
        status = 0

        for schema_retry in range(2):
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            req_head = (
                f"POST /v1/chat/stream HTTP/1.1\r\n"
                f"Host: {host}:{port}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Connection: keep-alive\r\n\r\n"
            ).encode("ascii")

            status = 0
            for attempt in range(2):
                reader, writer, reused = await pool.acquire(host, port, connect_timeout=10.0)
                send_t0 = time.monotonic()
                try:
                    writer.write(req_head)
                    writer.write(body)
                    await asyncio.wait_for(writer.drain(), timeout=15.0)
                    status, headers = await _read_http_head(reader, min(30.0, max(1.0, deadline - time.monotonic())))
                    break
                except Exception as exc:
                    pool._close_writer(writer)
                    writer = None
                    is_stale_conn = (
                        reused
                        and attempt == 0
                        and isinstance(exc, (ConnectionError, EOFError, asyncio.IncompleteReadError))
                        and (time.monotonic() - send_t0) < _STALE_KEEPALIVE_RETRY_WINDOW_SEC
                        and time.monotonic() < deadline
                    )
                    if is_stale_conn:
                        continue
                    raise

            if status < 200 or status >= 300:
                try:
                    err_text = await _read_async_error_body(reader, headers, deadline) if reader is not None else ""
                finally:
                    if writer is not None:
                        pool._close_writer(writer)
                        writer = None
                if (
                    schema_retry == 0
                    and _is_legacy_ref_schema_422(status, err_text)
                    and _has_path_refs(payload["refs"])
                ):
                    _mark_legacy_ref_worker("HTTP 422 missing data_base64")
                    payload["refs"] = await asyncio.to_thread(_inline_spooled_refs, payload["refs"])
                    continue
                raise _RustWorkerHTTPError(status, err_text, prefix="Rust chat worker")
            break

        completed_cleanly = False
        done_seen = False
        error_to_raise: tuple[str, str] | None = None
        buf = b""
        try:
            if "chunked" in headers.get("transfer-encoding", "").lower():
                async for raw_chunk in _read_chunked_bytes(reader, deadline):
                    if done_seen or error_to_raise is not None:
                        continue
                    buf += raw_chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line.decode("utf-8"))
                        except ValueError:
                            continue
                        etype = ev.get("type")
                        if etype == "delta":
                            txt = ev.get("text")
                            if txt:
                                yield ("text", txt) if emit_events else txt
                        elif etype == "reasoning":
                            txt = ev.get("text")
                            if txt and emit_events:
                                yield ("reasoning", txt)
                        elif etype == "media":
                            if emit_events and ev.get("filename"):
                                yield ("media", {
                                    "filename": str(ev["filename"]),
                                    "kind": str(ev.get("kind") or "image"),
                                    "mime": str(ev.get("mime") or ""),
                                    "size": int(ev.get("size") or 0),
                                })
                        elif etype == "done":
                            if turn_meta is not None:
                                if ev.get("session_id"):
                                    turn_meta["session_id"] = str(ev["session_id"])
                                if ev.get("seq") is not None:
                                    try:
                                        turn_meta["seq"] = int(ev["seq"])
                                    except (TypeError, ValueError):
                                        pass
                            done_seen = True
                            break
                        elif etype == "error":
                            error_to_raise = (
                                str(ev.get("error_kind") or "generation"),
                                str(ev.get("message") or "Rust chat error"),
                            )
                            break
                completed_cleanly = True
                if error_to_raise is not None:
                    _raise_worker_error(error_to_raise[0], error_to_raise[1])
                return
            else:
                clen = int(headers.get("content-length") or 0)
                raw_body = await asyncio.wait_for(
                    reader.readexactly(clen) if clen > 0 else reader.read(),
                    timeout=max(1.0, deadline - time.monotonic()),
                )
                completed_cleanly = clen > 0
                for raw_line in raw_body.splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line.decode("utf-8"))
                    except ValueError:
                        continue
                    etype = ev.get("type")
                    if etype == "delta":
                        txt = ev.get("text")
                        if txt:
                            yield ("text", txt) if emit_events else txt
                    elif etype == "reasoning":
                        txt = ev.get("text")
                        if txt and emit_events:
                            yield ("reasoning", txt)
                    elif etype == "media":
                        if emit_events and ev.get("filename"):
                            yield ("media", {
                                "filename": str(ev["filename"]),
                                "kind": str(ev.get("kind") or "image"),
                                "mime": str(ev.get("mime") or ""),
                                "size": int(ev.get("size") or 0),
                            })
                    elif etype == "done":
                        if turn_meta is not None:
                            if ev.get("session_id"):
                                turn_meta["session_id"] = str(ev["session_id"])
                            if ev.get("seq") is not None:
                                try:
                                    turn_meta["seq"] = int(ev["seq"])
                                except (TypeError, ValueError):
                                    pass
                        return
                    elif etype == "error":
                        _raise_worker_error(
                            str(ev.get("error_kind") or "generation"),
                            str(ev.get("message") or "Rust chat error"),
                        )
        finally:
            if writer is not None:
                if completed_cleanly and headers.get("connection", "").lower() != "close":
                    pool.release(host, port, reader, writer)
                else:
                    pool._close_writer(writer)
    finally:
        if temp_files:
            cleanup_spooled_refs(temp_files)


async def adelete_session_via_rust(
    client,
    creds: dict,
    session_id: str,
    timeout: float = 15.0,
) -> bool:
    """Async best-effort delete of a Muse side-chat session via Rust worker."""
    payload = {
        "account_id": client.account_id or client._cache_key()[0],
        "creds": {
            "vm_id": creds["vm_id"],
            "token": creds["token"],
            "notary_token": creds.get("notary_token") or "",
        },
        "proxy": client.proxy,
        "session_id": session_id,
        "timeout": max(3.0, float(timeout)),
    }
    data = await _async_post_json(
        client.engine.cfg,
        "/v1/session/delete",
        payload,
        timeout=max(5.0, float(timeout) + 5.0),
    )
    return bool(data.get("ok"))


def delete_session_via_rust(
    client,
    creds: dict,
    session_id: str,
    timeout: float = 15.0,
) -> bool:
    """Best-effort delete of a Muse side-chat session via Rust worker."""
    payload = {
        "account_id": client.account_id or client._cache_key()[0],
        "creds": {
            "vm_id": creds["vm_id"],
            "token": creds["token"],
            "notary_token": creds.get("notary_token") or "",
        },
        "proxy": client.proxy,
        "session_id": session_id,
        "timeout": max(3.0, float(timeout)),
    }
    resp = _get_session().post(
        f"{worker_url(client.engine.cfg)}/v1/session/delete",
        json=payload,
        timeout=max(5.0, float(timeout) + 5.0),
    )
    resp.raise_for_status()
    return bool(resp.json().get("ok"))
