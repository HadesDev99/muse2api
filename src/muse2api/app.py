"""muse2api: reverse proxy turning free muse.ai web sessions into an OpenAI-compatible API.

OpenAI-compatible endpoints:
  POST /v1/chat/completions          (text/code chat with streaming, works with Codex)
  POST /v1/images/generations
  POST /v1/videos  +  GET /v1/videos/{task_id}
  GET  /v1/models
  GET  /v1/media/{name}

Admin endpoints (Web Admin UI served at GET /):
  GET    /admin/status
  GET    /admin/accounts
  POST   /admin/accounts             (single, batch text, or batch array)
  PATCH  /admin/accounts/{id}        (update label, enable/disable)
  DELETE /admin/accounts/{id}
  POST   /admin/accounts/{id}/test   (open muse.ai to verify live session)
  POST   /admin/accounts/{id}/relogin
  GET    /admin/tasks                (task history)
  DELETE /admin/tasks/{id}  |  POST /admin/tasks/clear
  GET    /admin/media  |  POST /admin/media/delete  |  DELETE /admin/media/{name}
"""
from __future__ import annotations

from typing import Any, Literal

import asyncio
import copy
import ctypes
import mimetypes
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")
from contextlib import contextmanager
import base64
import collections
import binascii
import csv
import gc
import io
import hashlib
import hmac
import json
import logging
import os
import posixpath
import random
import re
import queue
import tempfile
import threading
import time
import uuid

from urllib.parse import urlparse

from fastapi import (Body, Depends, FastAPI, File, Form, Header, HTTPException, Request,
                     UploadFile, WebSocket, WebSocketDisconnect)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               Response, StreamingResponse)
from pydantic import ConfigDict, ValidationError, model_validator, BaseModel, Field, SecretStr, StrictBool, field_validator

from muse2api.config import CFG
from muse2api.backup import (
    ENC_MIN_PASSWORD_LEN,
    EXCLUDED_ITEMS,
    MAX_BACKUP_BYTES,
    BackupPasswordError,
    BackupPasswordRequiredError,
    BackupPayload,
    BackupValidationError,
    build_backup_zip,
    encrypt_backup,
    list_safety_backups,
    parse_backup_bytes,
    resolve_safety_backup_path,
    save_safety_backup,
)
from muse2api.chat_protocol import (
    build_repair_prompt,
    build_structured_output_prompt,
    build_upgraded_tools_prompt,
    extract_and_validate_json,
    generate_tool_nonce,
    normalize_response_format,
    normalize_tool_choice,
    parse_upgraded_tool_response,
    repair_orphan_tool_messages,
    sanitize_tool_id,
    to_anthropic_tool_blocks,
    tool_names_from_tools,
)
from muse2api.cli_setup import (
    apply_cli_tool,
    is_local_cli_setup_supported,
    list_cli_tools,
    restore_cli_tool,
)
from muse2api.rtk import compress_tool_output
from muse2api.mcp_server import handle_mcp_request
from muse2api.noise_client import NOISE_AVAILABLE, NoiseFallbackError, close_warm_connections, invalidate_token_cache, seed_session_vm, warm_pool_count
from muse2api import rust_bridge
from muse2api.thread_cache import ThreadCache, ThreadEntry
from muse2api.engine import (CHAT_ATTACHMENT_MIME_EXT, ESSENTIAL_COOKIES,
                    MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_BYTES,
                    MAX_CHAT_ATTACHMENT_TOTAL_BYTES, MAX_REFERENCE_IMAGE_BYTES,
                    MAX_REFERENCE_IMAGES, MAX_REFERENCE_TOTAL_BYTES,
                    REF_SPOOL_MIN_BYTES, REF_SPOOL_PREFIX,
                    REFERENCE_MIME_EXT, MuseAuthError, MuseEngine, MuseGenerationError,
                    MuseModelRefusalError, RefImageSafetyError, cleanup_spooled_refs,
                    close_async_http_sessions, purge_stale_ref_spool, reference_kind, spool_ref_bytes)
from muse2api.engine import (MuseProxyError, MuseQuotaExhaustedError, MuseServiceBusyError,
                    MuseSessionUnavailable, MuseVmResetBlockedError,
                    _mp4_duration, _webm_duration)
import shutil
from muse2api.auto_import import (
    ParsedCredential,
    _validate_otp_url,
    auto_import_manager,
    find_existing_account_by_label,
    is_tempmail_plus_email,
    normalize_totp_secret,
    parse_import_lines,
)
from muse2api.guided_login import guided_login_manager, is_running_in_docker
from muse2api.store import (
    EPHEMERAL_AUTH_COOKIES,
    Store,
    account_expiry,
    clean_auth_cookies,
    min_expiry,
    needs_one_tap_renewal,
)
from muse2api.generation_timing import QueuePolicy, QueueSettings, TaskTiming
from muse2api.proxy import (
    MAX_ACCOUNTS_PER_PROXY,
    normalize_server,
    preflight_proxy,
    proxy_capacity_error,
    public_proxy,
    request_proxy_context,
    split_proxy_url,
)
from muse2api.proxy_pool import (MUSE_SUPPORTED_COUNTRIES, ProxyPoolError, ProxyPoolManager,
                        guess_timezone, is_proxy_hard_blocked, is_proxy_quality_eligible)
from muse2api.vpn_providers import (
    PROTON_DEFAULT_PLUS_MAX,
    PROTON_MAX_BATCH,
    SURFSHARK_MAX_BATCH,
    SURFSHARK_PER_KEY,
    VpnAccountManager,
    VpnProviderError,
    build_proton_conf,
    build_proton_logicals_js,
    build_proton_register_js,
    build_surfshark_conf,
    build_surfshark_register_js,
    extract_surfshark_subscription,
    fetch_surfshark_clusters,
    generate_proton_ed25519_keypair,
    generate_x25519_keypair,
    normalize_countries,
    plan_surfshark_endpoints,
    select_proton_servers,
)
from muse2api.thumbnails import (VIDEO_FORMATS, ThumbnailUnavailable, clear_thumbnail,
                        source_version, video_thumbnail)
from muse2api.tunnel import TunnelManager

import sys
log = logging.getLogger("muse2api")

_LIBC = None
try:
    if sys.platform.startswith("linux"):
        _LIBC = ctypes.CDLL("libc.so.6")
except OSError:
    _LIBC = None
_TRIM_LOCK = threading.Lock()
_LAST_TRIM = 0.0


class _TaskDispatcher:
    """Bounded dynamic thread pool for async generation tasks so 1k+ queued jobs do not spawn unbounded OS threads."""

    def __init__(self, idle_timeout: float = 60.0):
        self._cond = threading.Condition()
        self._queue: collections.deque = collections.deque()
        self._workers = 0
        self._idle = 0
        self._idle_timeout = idle_timeout

    def _max_workers(self) -> int:
        conc = int(getattr(CFG, "max_concurrency", 64) or 64)
        return max(32, min(4096, conc + 16))

    def _start_worker_locked(self) -> None:
        self._workers += 1
        prev = None
        try:
            prev = threading.stack_size(512 * 1024)
            threading.Thread(target=self._run, name="task-worker", daemon=True).start()
        except (ValueError, RuntimeError):
            try:
                threading.Thread(target=self._run, name="task-worker", daemon=True).start()
            except Exception:
                self._workers -= 1
                raise
        finally:
            if prev is not None:
                try:
                    threading.stack_size(prev)
                except Exception:
                    pass

    def submit(self, fn) -> None:
        with self._cond:
            self._queue.append(fn)
            if self._idle > 0:
                self._cond.notify()
            elif self._workers < self._max_workers():
                self._start_worker_locked()

    def wake(self) -> None:
        with self._cond:
            needed = min(len(self._queue), max(0, self._max_workers() - self._workers))
            for _ in range(needed):
                self._start_worker_locked()
            if self._queue:
                self._cond.notify_all()

    def stats(self) -> dict[str, int]:
        with self._cond:
            return {
                "workers": self._workers,
                "idle": self._idle,
                "queued": len(self._queue),
            }

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue:
                    self._idle += 1
                    try:
                        woke = self._cond.wait(timeout=self._idle_timeout)
                    finally:
                        self._idle -= 1
                    if not self._queue and not woke:
                        self._workers -= 1
                        return
                fn = self._queue.popleft()
            try:
                fn()
            except Exception:
                log.exception("Unhandled error in task worker")


_TASK_DISPATCHER = _TaskDispatcher()
_ACTIVE_ASYNC_TASKS: set[asyncio.Task] = set()


def _spawn_async_task(coro) -> asyncio.Task:
    """Schedule a coroutine on the running event loop with a tracked strong reference (zero OS threads)."""
    task = asyncio.create_task(coro)
    _ACTIVE_ASYNC_TASKS.add(task)

    def _done(t: asyncio.Task) -> None:
        _ACTIVE_ASYNC_TASKS.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                log.error("Unhandled error in async task: %s", exc, exc_info=exc)

    task.add_done_callback(_done)
    return task


def _spawn_task_thread(fn):
    """Submit a generation worker to the bounded compact-stack dispatcher."""
    _TASK_DISPATCHER.submit(fn)


def _trim_memory(force: bool = False):
    """Return freed Python and glibc heap arenas back to the OS kernel (debounced)."""
    global _LAST_TRIM
    now = time.monotonic()
    with _TRIM_LOCK:
        if not force and (now - _LAST_TRIM) < 30.0:
            return
        _LAST_TRIM = now
    if force:
        gc.collect()
    else:
        gc.collect(0)
    if _LIBC is not None and hasattr(_LIBC, "malloc_trim"):
        try:
            _LIBC.malloc_trim(0)
        except Exception:
            pass

# Muse media-backend outages (503 overload) are retried; see _run_generation_locked.
BUSY_RETRIES = max(0, int(os.environ.get("MUSE2API_BUSY_RETRIES", "3")))
QUOTA_RETRIES = max(1, int(os.environ.get("MUSE2API_QUOTA_RETRIES", "4")))
PROXY_RETRIES = max(0, int(os.environ.get("MUSE2API_PROXY_RETRIES", "4")))
AUTH_RETRIES = max(0, int(os.environ.get("MUSE2API_AUTH_RETRIES", "4")))
PROXY_BACKOFF_SEQ = (3.0, 7.0, 14.0)
_PROXY_COOLDOWN_BASE_SEC = 20.0
_PROXY_COOLDOWN_MAX_SEC = 60.0
_PROXY_AUTH_COOLDOWN_SEC = 120.0
_PROXY_WG_RESTART_COOLDOWN_SEC = 60.0
_PROXY_HEALTH_LOCK = threading.Lock()
_PROXY_HEALTH: dict[str, dict[str, float | int]] = {}
_LAST_ANY_PROXY_OK = 0.0
_PROXY_WG_RESTART_INFLIGHT: set[str] = set()
BUSY_RETRY_DELAY = max(0.0, float(os.environ.get("MUSE2API_BUSY_RETRY_DELAY", "20")))
BUSY_RETRY_MIN_REMAINING = max(0.0, float(os.environ.get("MUSE2API_BUSY_RETRY_MIN_REMAINING", "180")))
# While muse.ai is overloaded a failed video turn costs 6-7 minutes before it says so.
# For a while after any overload reply, video tasks run on two accounts at once and the
# first finished video wins; the other attempt is cancelled.
VIDEO_HEDGE = os.environ.get("MUSE2API_VIDEO_HEDGE", "1") != "0"
VIDEO_HEDGE_WINDOW = max(0.0, float(os.environ.get("MUSE2API_VIDEO_HEDGE_WINDOW", "1200")))
VIDEO_HEDGE_LEASE_TIMEOUT = max(0.1, float(os.environ.get("MUSE2API_VIDEO_HEDGE_LEASE_TIMEOUT", "5")))
_OVERLOAD_LOCK = threading.Lock()
_last_overload = 0.0


def _proxy_server_of(acc: dict | None) -> str:
    if not isinstance(acc, dict):
        return ""
    pr = acc.get("proxy")
    return str(pr.get("server") or "").strip() if isinstance(pr, dict) else ""


def _is_proxy_auth_error(exc: Exception | None) -> bool:
    if not isinstance(exc, MuseProxyError):
        return False
    low = str(exc).lower()
    return "407" in low or "auth failed" in low


def _note_proxy_success(acc: dict | None) -> None:
    global _LAST_ANY_PROXY_OK
    srv = _proxy_server_of(acc)
    if not srv:
        return
    now_m = time.monotonic()
    with _PROXY_HEALTH_LOCK:
        _LAST_ANY_PROXY_OK = now_m
        _PROXY_HEALTH.pop(srv, None)


def _note_proxy_failure(acc: dict | None, exc: Exception) -> None:
    srv = _proxy_server_of(acc)
    if not srv:
        return
    now_m = time.monotonic()
    auth_err = _is_proxy_auth_error(exc)
    restart_pid = None
    with _PROXY_HEALTH_LOCK:
        st = _PROXY_HEALTH.get(srv)
        if not st or (now_m - float(st.get("last_fail", 0.0))) > 120.0:
            streak = 1
            last_restart = float(st.get("last_restart", 0.0)) if st else 0.0
        else:
            streak = int(st.get("streak", 0)) + 1
            last_restart = float(st.get("last_restart", 0.0))
        cd = _PROXY_AUTH_COOLDOWN_SEC if auth_err else min(_PROXY_COOLDOWN_MAX_SEC, _PROXY_COOLDOWN_BASE_SEC * streak)
        _PROXY_HEALTH[srv] = {
            "streak": streak,
            "cooldown_until": now_m + cd,
            "last_fail": now_m,
            "last_restart": last_restart,
        }
        other_proxies_ok = _LAST_ANY_PROXY_OK > 0.0 and (now_m - _LAST_ANY_PROXY_OK) <= 45.0
        if (
            not auth_err
            and streak >= 2
            and other_proxies_ok
            and (now_m - last_restart) >= _PROXY_WG_RESTART_COOLDOWN_SEC
        ):
            entry = proxy_pool.find_by_server(srv)
            if entry and entry.get("kind") == "wireguard" and entry.get("enabled", True):
                pid = entry["id"]
                if pid not in _PROXY_WG_RESTART_INFLIGHT:
                    _PROXY_WG_RESTART_INFLIGHT.add(pid)
                    _PROXY_HEALTH[srv]["last_restart"] = now_m
                    restart_pid = pid
    if restart_pid:
        def _restart_wg():
            try:
                log.warning("[Proxy Self-Heal] Restarting WireGuard tunnel %s after repeated proxy failures", restart_pid)
                proxy_pool.restart_entry(restart_pid)
            except Exception as rexc:  # noqa: BLE001
                log.warning("[Proxy Self-Heal] Restart failed for %s: %s", restart_pid, rexc)
            finally:
                with _PROXY_HEALTH_LOCK:
                    _PROXY_WG_RESTART_INFLIGHT.discard(restart_pid)
        threading.Thread(target=_restart_wg, daemon=True).start()


def _proxy_excluded_account_ids(exclude_servers: set[str], now_m: float | None = None) -> set[str]:
    now = time.monotonic() if now_m is None else now_m
    avoid = {s for s in exclude_servers if s}
    with _PROXY_HEALTH_LOCK:
        for srv, st in _PROXY_HEALTH.items():
            if float(st.get("cooldown_until", 0.0)) > now:
                avoid.add(srv)
    if not avoid:
        return set()
    if hasattr(store, "account_ids_for_proxies"):
        return store.account_ids_for_proxies(avoid)
    return {
        a["id"]
        for a in list(store.accounts)
        if _proxy_server_of(a) in avoid
    }


def _note_overload():
    global _last_overload
    with _OVERLOAD_LOCK:
        _last_overload = time.monotonic()


def _overload_recent() -> bool:
    with _OVERLOAD_LOCK:
        return _last_overload > 0 and time.monotonic() - _last_overload <= VIDEO_HEDGE_WINDOW


def _seed_overload_from_tasks(tasks, now: float | None = None):
    """After a restart, remember an outage that recent tasks already ran into."""
    global _last_overload
    now = time.time() if now is None else now
    newest = 0.0
    for task in tasks:
        text = f"{task.get('error') or ''} {task.get('last_error') or ''}"
        if (
            "媒体服务暂时不可用" not in text
            and "media service overloaded" not in text.lower()
            and "overloaded (503)" not in text.lower()
        ):
            continue
        try:
            newest = max(newest, float(task.get("updated_at") or 0))
        except (TypeError, ValueError):
            continue
    age = now - newest
    if newest and 0 <= age <= VIDEO_HEDGE_WINDOW:
        with _OVERLOAD_LOCK:
            _last_overload = max(_last_overload, time.monotonic() - age)
        return True
    return False


class MuseCancelledError(MuseGenerationError):
    """The parallel attempt was stopped because the other one already delivered."""
log.setLevel(logging.INFO)
if not log.handlers:
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    log.addHandler(_h)

def _startup_version() -> str:
    for p in (
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "version.json"),
        os.path.join(CFG.base_dir, "version.json"),
    ):
        try:
            with open(p, encoding="utf-8") as f:
                v = str((json.load(f) or {}).get("version") or "").strip()
                if v:
                    return v
        except Exception:
            continue
    return "2.0.8"


CFG.ensure_dirs()
app = FastAPI(title="muse2api", version=_startup_version())

# Allow cookie-helper scripts on muse.ai and browser extensions (chrome-extension://).
#
# All origins are allowed here: auth uses Bearer keys rather than ambient cookies,
# so wildcard CORS adds no privilege risk while allowing browser-based agents
# (Open WebUI, LobeChat, custom web clients) to connect cleanly.
_origins = [o.strip() for o in (CFG.cors_origins or "").split(",") if o.strip()]
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

app.add_middleware(CORSMiddleware,
                   allow_origins=["*"],
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                   allow_headers=["*"],
                   expose_headers=["*"],
                   max_age=600)

class _TunnelAccessGuardMiddleware:
    """Block non-API routes arriving over the built-in Cloudflare Tunnel unless remote admin is enabled."""

    def __init__(self, asgi_app, manager: TunnelManager):
        self.asgi_app = asgi_app
        self.manager = manager

    async def __call__(self, scope, receive, send):
        scope_type = scope.get("type")
        if scope_type in ("http", "websocket") and self.manager.should_block_remote_admin():
            raw_path = scope.get("path") or "/"
            norm_path = posixpath.normpath(raw_path)
            if raw_path.endswith("/") and not norm_path.endswith("/"):
                norm_path += "/"
            allowed = (
                ".." not in raw_path.split("/")
                and (
                    norm_path == "/v1"
                    or norm_path.startswith("/v1/")
                    or norm_path == "/v1beta"
                    or norm_path.startswith("/v1beta/")
                    or norm_path in ("/mcp", "/healthz", "/readyz")
                )
            )
            if not allowed:
                headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in (scope.get("headers") or ())
                }
                if self.manager.is_tunneled_request(headers):
                    if scope_type == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                        return
                    body = json.dumps({
                        "error": {
                            "message": "Remote admin access is disabled while tunnel API-only mode is active.",
                            "type": "permission_error",
                        }
                    }).encode("utf-8")
                    await send({
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(body)).encode("ascii")),
                            (b"cache-control", b"no-store"),
                        ],
                    })
                    await send({"type": "http.response.body", "body": body})
                    return
        await self.asgi_app(scope, receive, send)


store = Store(CFG)
engine = MuseEngine(CFG)
proxy_pool = ProxyPoolManager(CFG)
vpn_accounts = VpnAccountManager(CFG)
tunnel_mgr = TunnelManager(CFG)
engine.proxy_resolver = lambda aid: (store.get_account(aid) or {}).get("proxy")


def _resolve_proxy_timezone(proxy: dict | None) -> str:
    srv = str((proxy or {}).get("server") or "").strip()
    if srv:
        pe = proxy_pool.find_by_server(srv)
        if pe:
            st = pe.get("status") or {}
            cc = str(st.get("country") or st.get("cf_country") or "").strip().upper()
            if cc:
                return guess_timezone(cc, str(st.get("region") or ""))
    return "America/Los_Angeles"


engine.timezone_resolver = _resolve_proxy_timezone
app.add_middleware(_TunnelAccessGuardMiddleware, manager=tunnel_mgr)


class ConcurrencyLock:
    """Hybrid sync + async concurrency scheduler lock with live-adjustable slot cap (10k+ concurrent, 0 threads while queued).
    Compatible with standard Lock acquire/release/locked and non-blocking async aacquire."""
    def __init__(self, limit: int = 2):
        self.limit = max(1, int(limit))
        self._cond = threading.Condition()
        self._active_count = 0
        self._async_waiters: collections.deque[tuple[asyncio.AbstractEventLoop, asyncio.Future]] = collections.deque()

    def _deliver_slot_to_waiter(self, fut: asyncio.Future) -> None:
        if not fut.done():
            fut.set_result(True)
        else:
            # Waiter was cancelled/timed out across threads after handoff; return slot immediately.
            self.release()

    def _handoff_one_async_locked(self) -> bool:
        while self._async_waiters:
            loop, fut = self._async_waiters.popleft()
            if fut.done() or loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._deliver_slot_to_waiter, fut)
                return True
            except RuntimeError:
                continue
        return False

    def set_limit(self, limit: int) -> None:
        with self._cond:
            self.limit = max(1, int(limit))
            while self._active_count < self.limit:
                if self._handoff_one_async_locked():
                    self._active_count += 1
                else:
                    break
            if self._active_count < self.limit:
                self._cond.notify_all()

    def acquire(self, blocking: bool = True, timeout: float | None = -1) -> bool:
        if timeout is None:
            timeout = -1
        deadline = None if timeout < 0 else (time.monotonic() + timeout)
        with self._cond:
            while self._active_count >= self.limit:
                if not blocking:
                    return False
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False
                    self._cond.wait(timeout=rem)
                else:
                    self._cond.wait()
            self._active_count += 1
            return True

    async def aacquire(self, timeout: float | None = None) -> bool:
        loop = asyncio.get_running_loop()
        with self._cond:
            if self._active_count < self.limit:
                self._active_count += 1
                return True
            if timeout is not None and timeout <= 0:
                return False
            fut: asyncio.Future = loop.create_future()
            self._async_waiters.append((loop, fut))
        try:
            if timeout is None:
                await fut
            else:
                await asyncio.wait_for(asyncio.shield(fut), timeout=timeout)
            return True
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            # If the slot was already handed off to fut right before cancellation/timeout, return it cleanly.
            handed_off = False
            with self._cond:
                if fut.done() and not fut.cancelled() and fut.result() is True:
                    handed_off = True
                elif not fut.done():
                    fut.cancel()
            if handed_off:
                self.release()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return False

    def release(self):
        with self._cond:
            if self._active_count <= 0:
                return
            if self._active_count <= self.limit and self._handoff_one_async_locked():
                # Ownership transferred directly to an async waiter; active_count stays constant.
                return
            self._active_count -= 1
            if self._active_count < self.limit:
                self._cond.notify()

    def active_count(self) -> int:
        with self._cond:
            return self._active_count

    def locked(self) -> bool:
        with self._cond:
            return self._active_count > 0

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


class AccountPoolManager:
    """Hybrid sync + async per-account lease manager with O(1) targeted wakeup (zero thundering herd)."""
    def __init__(self, store_instance):
        self.store = store_instance
        self.busy_accounts: set[str] = set()
        self.restore_paused: bool = False
        self.cond = threading.Condition()
        self._targeted_sync_waiters: int = 0
        self._async_waiters: collections.deque[
            tuple[asyncio.AbstractEventLoop, asyncio.Future]
        ] = collections.deque()
        self._pinned_async_waiters: dict[
            str, collections.deque[tuple[asyncio.AbstractEventLoop, asyncio.Future]]
        ] = {}

    @staticmethod
    def _wake_future(fut: asyncio.Future) -> None:
        if not fut.done():
            fut.set_result(True)

    def _wake_from_deque_locked(
        self, q: collections.deque[tuple[asyncio.AbstractEventLoop, asyncio.Future]]
    ) -> bool:
        while q:
            loop, fut = q.popleft()
            if fut.done() or loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._wake_future, fut)
                return True
            except RuntimeError:
                continue
        return False

    def _wake_one_async_locked(self, released_aid: str | None = None) -> bool:
        # O(1) check for a waiter explicitly pinned to released_aid first.
        if released_aid:
            pq = self._pinned_async_waiters.get(released_aid)
            if pq is not None:
                woke = self._wake_from_deque_locked(pq)
                if not pq:
                    self._pinned_async_waiters.pop(released_aid, None)
                if woke:
                    return True
        if self._async_waiters:
            return self._wake_from_deque_locked(self._async_waiters)
        return False

    def _try_acquire_locked(
        self,
        *,
        account_id: str | None,
        preferred_id: str | None,
        rotate: bool,
        force_rotate: bool,
        record_use: bool,
        kind: str | None,
        extra: set[str],
    ) -> dict | None:
        if self.restore_paused:
            return None
        if account_id:
            acc = self.store.get_account(account_id)
            if not acc or not acc.get("enabled", True):
                raise MuseAuthError(f"Account {account_id} not found or disabled")
            if account_id not in self.busy_accounts:
                self.busy_accounts.add(account_id)
                return acc
            return None
        excl = self.busy_accounts | extra
        # O(1) fast-path when every eligible account is already busy, avoiding O(|busy| log N) heap churn under waiter storms.
        if (
            kind != "video"
            and getattr(self.store, "_accounts_list_ref", None) is getattr(self.store, "accounts", None)
            and len(getattr(self.store, "accounts", ())) == getattr(self.store, "_accounts_len_snap", -1)
        ):
            healthy_ids = getattr(self.store, "_healthy_ids", None)
            eligible_ids = healthy_ids if healthy_ids else getattr(self.store, "_live_ids", None)
            if eligible_ids and len(excl) >= len(eligible_ids) and eligible_ids.issubset(excl):
                return None
        pref = preferred_id if preferred_id not in excl else None
        pick_kw = dict(
            preferred_id=pref,
            rotate=rotate,
            force_rotate=force_rotate,
            exclude_ids=excl,
            record_use=record_use,
        )
        if kind is not None:
            pick_kw["kind"] = kind
        acc = self.store.pick_account(**pick_kw)
        if acc:
            self.busy_accounts.add(acc["id"])
            return acc
        return None

    def _validate_wait_eligible_locked(
        self,
        *,
        account_id: str | None,
        kind: str | None,
        extra: set[str],
    ) -> None:
        has_live = (self.store.has_live_account()
                    if hasattr(self.store, "has_live_account")
                    else any(a.get("enabled", True) and a.get("cookies") for a in self.store.accounts))
        if not has_live:
            has_enabled = any(a.get("enabled", True) and a.get("cookies") for a in self.store.accounts)
            if has_enabled:
                raise MuseAuthError("No available accounts, all enabled accounts are blocked or expired")
            raise MuseAuthError("No available accounts, import cookies first")
        if not account_id and extra:
            if (
                kind != "video"
                and hasattr(self.store, "has_healthy_account")
                and self.store.has_healthy_account()
            ):
                has_non_extra = self.store.has_healthy_account(extra)
            else:
                has_non_extra = (self.store.has_live_account(extra)
                                 if hasattr(self.store, "has_live_account")
                                 else any(a.get("enabled", True) and a.get("cookies") and a["id"] not in extra
                                          for a in self.store.accounts))
            if not has_non_extra:
                raise MuseGenerationError("All available accounts tried, no fallback left")
        if not account_id and kind == "video" and not self.store.has_non_cooling_video_account(extra):
            earliest = self.store.earliest_video_cooldown(extra)
            if earliest and earliest > int(time.time()):
                mins = max(1, int((earliest - time.time()) / 60))
                wake = time.strftime("%H:%M", time.localtime(earliest))
                raise MuseQuotaExhaustedError(
                    f"All video accounts are cooling down, earliest recovery in ~{mins}m ({wake})"
                )
            raise MuseQuotaExhaustedError("All video accounts are cooling down, retry later or add accounts")

    def acquire(self, account_id: str | None = None, preferred_id: str | None = None,
                rotate: bool = True, force_rotate: bool = False,
                timeout: float | None = 60.0, record_use: bool = True,
                kind: str | None = None, extra_exclude: set[str] | None = None) -> dict:
        deadline = None if timeout is None else time.monotonic() + timeout
        extra = set(extra_exclude or ())
        with self.cond:
            if account_id:
                self._targeted_sync_waiters += 1
            try:
                while True:
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        raise MuseGenerationError("All accounts are busy, wait timed out")

                    acc = self._try_acquire_locked(
                        account_id=account_id,
                        preferred_id=preferred_id,
                        rotate=rotate,
                        force_rotate=force_rotate,
                        record_use=record_use,
                        kind=kind,
                        extra=extra,
                    )
                    if acc:
                        return acc

                    self._validate_wait_eligible_locked(account_id=account_id, kind=kind, extra=extra)
                    self.cond.wait(timeout=1.0 if remaining is None else min(remaining, 1.0))
            finally:
                if account_id:
                    self._targeted_sync_waiters = max(0, self._targeted_sync_waiters - 1)

    async def aacquire(
        self,
        account_id: str | None = None,
        preferred_id: str | None = None,
        rotate: bool = True,
        force_rotate: bool = False,
        timeout: float | None = 60.0,
        record_use: bool = True,
        kind: str | None = None,
        extra_exclude: set[str] | None = None,
    ) -> dict:
        deadline = None if timeout is None else time.monotonic() + timeout
        extra = set(extra_exclude or ())
        loop = asyncio.get_running_loop()
        while True:
            with self.cond:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise MuseGenerationError("All accounts are busy, wait timed out")

                acc = self._try_acquire_locked(
                    account_id=account_id,
                    preferred_id=preferred_id,
                    rotate=rotate,
                    force_rotate=force_rotate,
                    record_use=record_use,
                    kind=kind,
                    extra=extra,
                )
                if acc:
                    return acc

                self._validate_wait_eligible_locked(account_id=account_id, kind=kind, extra=extra)
                fut: asyncio.Future = loop.create_future()
                entry = (loop, fut)
                if account_id:
                    pq = self._pinned_async_waiters.setdefault(account_id, collections.deque())
                    pq.append(entry)
                else:
                    if len(self._async_waiters) > 20000:
                        self._async_waiters = collections.deque(
                            item for item in self._async_waiters if not item[1].done()
                        )
                    self._async_waiters.append(entry)
                base_wait = 12.0 + (hash(id(fut)) % 40) * 0.1
                wait_s = base_wait if remaining is None else min(remaining, base_wait)

            try:
                await asyncio.wait_for(fut, timeout=wait_s)
            except asyncio.TimeoutError:
                # Future is already cancelled by wait_for; popleft() skips done futures in O(1).
                pass
            except asyncio.CancelledError:
                if fut.done() and not fut.cancelled():
                    # Relay wakeup if a release targeted us right as we cancelled.
                    with self.cond:
                        self._wake_one_async_locked(account_id)
                raise

    def busy_snapshot(self) -> set[str]:
        with self.cond:
            return set(self.busy_accounts)

    def release(self, account_id: str | None):
        if not account_id:
            return
        with self.cond:
            self.busy_accounts.discard(account_id)
            if not self._wake_one_async_locked(account_id):
                if self._targeted_sync_waiters > 0:
                    self.cond.notify_all()
                else:
                    self.cond.notify()


GEN_LOCK = ConcurrencyLock(limit=CFG.max_concurrency)
ACCOUNT_POOL = AccountPoolManager(store)
IMAGE_TASK_LOCK = threading.Lock()
QUEUE_POLICY = QueuePolicy(os.path.join(CFG.data_dir, "generation-queue.json"))
THREAD_CACHE = ThreadCache(
    max_entries=CFG.thread_cache_max_entries,
    ttl_seconds=CFG.thread_cache_ttl,
)
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


def _detect_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", PACKAGE_DIR)
    parent = os.path.dirname(PACKAGE_DIR)
    if os.path.basename(parent) == "src":
        return os.path.dirname(parent)
    return CFG.base_dir


def _detect_static_dir() -> str:
    for cand in (
        os.path.join(PACKAGE_DIR, "static"),
        os.path.join(BASE_DIR, "muse2api", "static"),
        os.path.join(BASE_DIR, "static"),
        BASE_DIR,
    ):
        if os.path.isdir(cand) and (
            os.path.isfile(os.path.join(cand, "admin.html"))
            or os.path.isfile(os.path.join(cand, "guided_login.html"))
        ):
            return cand
    return os.path.join(PACKAGE_DIR, "static")


BASE_DIR = _detect_base_dir()
STATIC_DIR = _detect_static_dir()

_PUBLIC_BASE_RE = re.compile(r"^https?://[A-Za-z0-9.\-:\[\]]+(?:/[A-Za-z0-9._~\-/]*)?$")


_KEEPALIVE_WAKE_LOOP: asyncio.AbstractEventLoop | None = None
_KEEPALIVE_WAKE_EVENT: asyncio.Event | None = None


def _keepalive_interval_sec() -> int:
    return max(60, min(1440 * 60, int(getattr(CFG, "keepalive_interval_min", 15) or 15) * 60))


def _auto_relogin_batch_size() -> int:
    return max(1, min(50, int(getattr(CFG, "auto_relogin_batch_size", 5) or 5)))


def _auto_relogin_concurrency() -> int:
    return max(1, min(10, int(getattr(CFG, "auto_relogin_concurrency", 3) or 3)))


def _auto_relogin_cooldown_sec() -> int:
    return max(3600, min(168 * 3600, int(getattr(CFG, "auto_relogin_cooldown_hours", 6) or 6) * 3600))


def _wake_keepalive_loop() -> None:
    loop = _KEEPALIVE_WAKE_LOOP
    ev = _KEEPALIVE_WAKE_EVENT
    if loop is None or ev is None or loop.is_closed():
        return
    try:
        loop.call_soon_threadsafe(ev.set)
    except RuntimeError:
        pass


class RuntimeSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_protocol: bool | None = None
    stream_reasoning: bool | None = None
    thread_cache_enabled: bool | None = None
    auto_delete_threads: bool | None = None
    mcp_enabled: bool | None = None
    rtk_compress_enabled: bool | None = None
    estimate_usage: bool | None = None
    queue_timeout: int | None = Field(default=None, ge=0, le=86400)
    max_concurrency: int | None = Field(default=None, ge=1, le=10000)
    image_timeout: int | None = Field(default=None, ge=10, le=600)
    video_timeout: int | None = Field(default=None, ge=10, le=1800)
    chat_timeout: int | None = Field(default=None, ge=10, le=900)
    video_hedge: bool | None = None
    busy_retries: int | None = Field(default=None, ge=0, le=10)
    keepalive_disabled_accounts: bool | None = None
    keepalive_interval_min: int | None = Field(default=None, ge=1, le=1440)
    auto_relogin_batch_size: int | None = Field(default=None, ge=1, le=50)
    auto_relogin_concurrency: int | None = Field(default=None, ge=1, le=10)
    auto_relogin_cooldown_hours: int | None = Field(default=None, ge=1, le=168)
    save_media: bool | None = None
    media_retention_days: int | None = Field(default=None, ge=0, le=365)
    max_tasks: int | None = Field(default=None, ge=50, le=100000)
    public_base: str | None = Field(default=None, max_length=256)

    @field_validator("public_base")
    @classmethod
    def _validate_public_base(cls, v: str | None) -> str | None:
        if v is None:
            return None
        clean = v.strip().rstrip("/")
        if clean.endswith("/v1"):
            clean = clean[:-3].rstrip("/")
        if not clean:
            return ""
        parsed = urlparse(clean)
        try:
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("public_base has an invalid port") from exc
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not _PUBLIC_BASE_RE.fullmatch(clean)
        ):
            raise ValueError("public_base must be a valid http:// or https:// base URL")
        return clean


class RuntimeSettingsManager:
    """Persist live-editable Admin Settings to data/runtime-settings.json and apply to CFG."""

    _CFG_FIELDS = (
        "tool_protocol",
        "stream_reasoning",
        "thread_cache_enabled",
        "auto_delete_threads",
        "mcp_enabled",
        "rtk_compress_enabled",
        "estimate_usage",
        "max_concurrency",
        "image_timeout",
        "video_timeout",
        "chat_timeout",
        "keepalive_disabled_accounts",
        "keepalive_interval_min",
        "auto_relogin_batch_size",
        "auto_relogin_concurrency",
        "auto_relogin_cooldown_hours",
        "save_media",
        "media_retention_days",
        "max_tasks",
        "public_base",
    )

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self._overrides: dict[str, Any] = {}
        self._defaults: dict[str, Any] = {
            **{f: getattr(CFG, f) for f in self._CFG_FIELDS},
            "video_hedge": bool(VIDEO_HEDGE),
            "busy_retries": int(BUSY_RETRIES),
            "queue_timeout": QueueSettings().queue_timeout,
        }
        self._load()

    def _load(self) -> None:
        if not os.path.isfile(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return
            known = {k: v for k, v in raw.items() if k in RuntimeSettingsPatch.model_fields}
            patch = RuntimeSettingsPatch.model_validate(known)
            clean = patch.model_dump(exclude_none=True)
            self._overrides = clean
            self._apply_dict(clean)
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to load runtime settings from %s: %s", self.path, exc)

    def _apply_dict(self, values: dict[str, Any]) -> None:
        global VIDEO_HEDGE, BUSY_RETRIES
        for field_name in self._CFG_FIELDS:
            if field_name in values:
                setattr(CFG, field_name, values[field_name])
        if "max_concurrency" in values:
            GEN_LOCK.set_limit(int(values["max_concurrency"]))
            _TASK_DISPATCHER.wake()
        if "video_hedge" in values:
            VIDEO_HEDGE = bool(values["video_hedge"])
        if "busy_retries" in values:
            BUSY_RETRIES = int(values["busy_retries"])
        if "queue_timeout" in values:
            QUEUE_POLICY.set_value(QueueSettings(queue_timeout=int(values["queue_timeout"])))
        if "keepalive_interval_min" in values:
            ks = globals().get("KEEPALIVE_STATE")
            if isinstance(ks, dict) and ks.get("last_run"):
                ks["next_run"] = int(ks["last_run"]) + _keepalive_interval_sec()
            _wake_keepalive_loop()

    def _write_locked(self, data: dict[str, Any]) -> None:
        parent = os.path.dirname(self.path)
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".runtime-settings-", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def override_keys(self) -> list[str]:
        with self.lock:
            return sorted(self._overrides.keys())

    def reset_overrides(self) -> dict[str, Any]:
        """Clear persisted UI overrides and restore defaults from environment / docker-compose."""
        with self.lock:
            self._apply_dict(self._defaults)
            self._overrides = {}
            for path_str in (self.path, str(QUEUE_POLICY.path)):
                try:
                    if path_str and os.path.isfile(path_str):
                        os.unlink(path_str)
                except OSError:
                    pass
            return self.snapshot()

    def update(self, patch: RuntimeSettingsPatch) -> dict[str, Any]:
        updates = patch.model_dump(exclude_none=True)
        with self.lock:
            if updates:
                next_overrides = {**self._overrides, **updates}
                self._write_locked(next_overrides)
                self._apply_dict(updates)
                self._overrides = next_overrides
            return self.snapshot()

    def validate_overrides(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError("runtime settings must be a JSON object")
        known = {k: v for k, v in raw.items() if k in RuntimeSettingsPatch.model_fields}
        patch = RuntimeSettingsPatch.model_validate(known)
        return patch.model_dump(exclude_none=True)

    def export_overrides(self) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self._overrides)

    def replace_overrides(
        self,
        raw: dict[str, Any],
        queue_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean = self.validate_overrides(raw)
        parsed_queue = (
            QueueSettings.model_validate(queue_settings)
            if isinstance(queue_settings, dict) and queue_settings
            else None
        )
        if parsed_queue is not None and "queue_timeout" not in clean:
            clean["queue_timeout"] = int(parsed_queue.queue_timeout)
        with self.lock:
            self._apply_dict(self._defaults)
            self._write_locked(clean)
            if clean:
                self._apply_dict(clean)
            try:
                if os.path.isfile(str(QUEUE_POLICY.path)):
                    os.unlink(str(QUEUE_POLICY.path))
            except OSError:
                pass
            self._overrides = clean
            return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "tool_protocol": bool(getattr(CFG, "tool_protocol", False)),
                "stream_reasoning": bool(getattr(CFG, "stream_reasoning", True)),
                "thread_cache_enabled": bool(getattr(CFG, "thread_cache_enabled", True)),
                "auto_delete_threads": bool(getattr(CFG, "auto_delete_threads", True)),
                "mcp_enabled": bool(getattr(CFG, "mcp_enabled", True)),
                "rtk_compress_enabled": bool(getattr(CFG, "rtk_compress_enabled", True)),
                "estimate_usage": bool(getattr(CFG, "estimate_usage", False)),
                "queue_timeout": int(QUEUE_POLICY.settings()["queue_timeout"]),
                "max_concurrency": int(getattr(CFG, "max_concurrency", 8)),
                "image_timeout": int(getattr(CFG, "image_timeout", 240)),
                "video_timeout": int(getattr(CFG, "video_timeout", 600)),
                "chat_timeout": int(getattr(CFG, "chat_timeout", 300)),
                "video_hedge": bool(VIDEO_HEDGE),
                "busy_retries": int(BUSY_RETRIES),
                "keepalive_disabled_accounts": bool(getattr(CFG, "keepalive_disabled_accounts", False)),
                "keepalive_interval_min": int(getattr(CFG, "keepalive_interval_min", 15)),
                "auto_relogin_batch_size": int(getattr(CFG, "auto_relogin_batch_size", 5)),
                "auto_relogin_concurrency": int(getattr(CFG, "auto_relogin_concurrency", 3)),
                "auto_relogin_cooldown_hours": int(getattr(CFG, "auto_relogin_cooldown_hours", 6)),
                "save_media": bool(getattr(CFG, "save_media", True)),
                "media_retention_days": int(getattr(CFG, "media_retention_days", 0)),
                "max_tasks": int(getattr(CFG, "max_tasks", 500)),
                "public_base": str(getattr(CFG, "public_base", "") or ""),
            }


RUNTIME_SETTINGS = RuntimeSettingsManager(os.path.join(CFG.data_dir, "runtime-settings.json"))


def _bind_account_proxy(account: dict):
    """Pin the selected account's route for the whole operation, including retries."""
    if hasattr(engine, "_ensure_local"):
        engine._ensure_local().proxy_snapshot = copy.deepcopy(account.get("proxy")) or None


def _clear_account_proxy():
    if hasattr(engine, "_ensure_local"):
        local = engine._ensure_local()
        if hasattr(local, "proxy_snapshot"):
            del local.proxy_snapshot


def _account_proxy(account: dict):
    if hasattr(engine, "_ensure_local"):
        local = engine._ensure_local()
        if hasattr(local, "proxy_snapshot"):
            return local.proxy_snapshot
    return account.get("proxy")


@contextmanager
def _account_operation(aid: str):
    """Maintenance and settings share the same account lease as generation."""
    with ACCOUNT_POOL.cond:
        account = store.get_account(aid)
        if not account:
            raise HTTPException(404, "Account not found")
        if ACCOUNT_POOL.restore_paused or aid in ACCOUNT_POOL.busy_accounts:
            raise HTTPException(409, "Account is busy, retry later")
        ACCOUNT_POOL.busy_accounts.add(aid)
        account = copy.deepcopy(account)
    try:
        _bind_account_proxy(account)
        yield account
    finally:
        try:
            engine.close_current_page()
            if hasattr(engine, "stop_if_idle"):
                engine.stop_if_idle()
        finally:
            _clear_account_proxy()
            ACCOUNT_POOL.release(aid)


# ------------------------- OpenAI-style Error Responses -------------------------
# Most agent clients read errors from OpenAI's {"error": {"message": ...}} envelope;
# FastAPI's default {"detail": ...} causes clients to show a generic unknown error.
# Convert /v1/* errors to OpenAI format while keeping /admin/* on FastAPI's `detail`.
def _err_type(status: int) -> str:
    if status == 404:
        return "not_found_error"
    if status == 429:
        return "rate_limit_error"
    if status >= 500:
        return "server_error"
    return "invalid_request_error"


@app.exception_handler(HTTPException)
async def _http_exc(request: Request, exc: HTTPException):
    if request.url.path.startswith("/v1/"):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"message": str(exc.detail),
                               "type": _err_type(exc.status_code),
                               "param": None, "code": exc.status_code}},
            headers=getattr(exc, "headers", None))
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": exc.detail},
                        headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def _validation_exc(request: Request, exc: RequestValidationError):
    # Never echo user-supplied proxy credentials in validation errors.
    errors = [{k: v for k, v in error.items() if k not in ("input", "ctx")}
              for error in exc.errors()]
    if request.url.path.startswith("/v1/"):
        return JSONResponse(status_code=422, content={"error": {
            "message": "Request validation failed: " + str(errors)[:400],
            "type": "invalid_request_error", "param": None, "code": 422}})
    return JSONResponse(status_code=422, content={"detail": errors})

MODELS = [
    {"id": "muse-spark", "object": "model", "owned_by": "muse",
     "description": "Muse Spark: text and code chat (free web quota, streaming)"},
    {"id": "muse-image", "object": "model", "owned_by": "muse",
     "description": "Muse Image: text to image and image editing (free web quota)"},
    {"id": "muse-video", "object": "model", "owned_by": "muse",
     "description": "Muse Video: text to video and image to video (free web quota)"},
    {"id": "muse-image-2.0", "object": "model", "owned_by": "muse",
     "description": "Muse Image 2: multi-reference editing and improved text rendering (auto-routed)"},
    {"id": "muse-video-2.0", "object": "model", "owned_by": "muse",
     "description": "Muse Video 2: 4 to 30s, 6 aspect ratios, native synced audio, edit and extend"},
]

# Downstream clients (Codex, Cline, etc.) pass OpenAI/Anthropic model names;
# map them onto Muse's real capabilities.
#
# Note: muse.ai web is an auto-routing agent without a fixed upstream model list.
# Its three stable capabilities are Muse Spark (text/code), Muse Image, and Muse Video.
MODEL_ALIASES = {
    # ---- Text / Code -> muse-spark ----
    "muse-text": "muse-spark", "muse-chat": "muse-spark", "muse-llm": "muse-spark",
    "koda": "muse-spark",
    "gpt-3.5-turbo": "muse-spark", "gpt-4": "muse-spark", "gpt-4-turbo": "muse-spark",
    "gpt-4o": "muse-spark", "gpt-4o-mini": "muse-spark", "gpt-4.1": "muse-spark",
    "gpt-4.1-mini": "muse-spark", "gpt-5": "muse-spark", "gpt-5-codex": "muse-spark",
    "o1": "muse-spark", "o1-mini": "muse-spark", "o3": "muse-spark",
    "o3-mini": "muse-spark", "o4-mini": "muse-spark",
    "codex": "muse-spark", "codex-mini-latest": "muse-spark",
    "claude-3-5-sonnet": "muse-spark", "claude-3-5-sonnet-latest": "muse-spark",
    "claude-3-7-sonnet": "muse-spark", "claude-sonnet-4": "muse-spark",
    "claude-opus-4": "muse-spark", "claude-3-opus": "muse-spark",
    "claude-3-haiku": "muse-spark",
    "deepseek-chat": "muse-spark", "deepseek-coder": "muse-spark",
    "deepseek-reasoner": "muse-spark", "qwen-coder": "muse-spark",
    "gemini-2.5-pro": "muse-spark", "gemini-2.5-flash": "muse-spark",
    # ---- Image -> muse-image ----
    "muse-img": "muse-image", "dall-e": "muse-image", "dall-e-3": "muse-image",
    "gpt-image-1": "muse-image", "flux": "muse-image", "midjourney": "muse-image",
    "muse-image-2": "muse-image", "muse-image-2.0": "muse-image", "muse-image2": "muse-image",
    # ---- Video -> muse-video ----
    "muse-vid": "muse-video", "muse-videos": "muse-video",
    "muse-video-2": "muse-video", "muse-video-2.0": "muse-video", "muse-video2": "muse-video",
    "sora": "muse-video", "sora-2": "muse-video", "veo": "muse-video",
    "veo-3": "muse-video", "kling": "muse-video", "runway": "muse-video",
}


def resolve_model(name: str | None, default: str = "muse-image") -> str:
    n = (name or "").strip().lower()
    return MODEL_ALIASES.get(n, n or default)


# ------------------------- Auth & Admin Password Session -------------------------
ADMIN_SESSION_COOKIE = "m2a_admin_session"
ADMIN_SESSION_TTL = 30 * 86400
_ADMIN_AUTH_LOCK = threading.RLock()
_ADMIN_AUTH_CACHE: dict[str, Any] = {}
_ADMIN_AUTH_FAILS: dict[str, list[float]] = {}
_ADMIN_AUTH_MAX_FAILS = 10
_ADMIN_AUTH_WINDOW = 600


def _admin_client_ip(request: Request) -> str:
    host = (request.client.host if request.client else "") or "unknown"
    if host in ("127.0.0.1", "::1", "localhost") and tunnel_mgr.is_active():
        cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
        if cf_ip:
            return f"cf:{cf_ip[:64]}"
    return host


def _check_admin_rate_limit(ip: str) -> None:
    now = time.monotonic()
    with _ADMIN_AUTH_LOCK:
        if len(_ADMIN_AUTH_FAILS) > 2048:
            _ADMIN_AUTH_FAILS.clear()
        recent = [t for t in _ADMIN_AUTH_FAILS.get(ip, []) if now - t < _ADMIN_AUTH_WINDOW]
        if recent:
            _ADMIN_AUTH_FAILS[ip] = recent
        else:
            _ADMIN_AUTH_FAILS.pop(ip, None)
        if len(recent) >= _ADMIN_AUTH_MAX_FAILS:
            raise HTTPException(429, "Too many failed attempts, try again later")


def _record_admin_failure(ip: str) -> None:
    now = time.monotonic()
    with _ADMIN_AUTH_LOCK:
        recent = [t for t in _ADMIN_AUTH_FAILS.get(ip, []) if now - t < _ADMIN_AUTH_WINDOW]
        recent.append(now)
        _ADMIN_AUTH_FAILS[ip] = recent


def _clear_admin_failures(ip: str) -> None:
    with _ADMIN_AUTH_LOCK:
        _ADMIN_AUTH_FAILS.pop(ip, None)


def _hash_admin_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    import secrets
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return dk.hex(), salt.hex()


def _load_admin_auth() -> dict[str, Any]:
    import secrets
    path = CFG.admin_auth_file
    with _ADMIN_AUTH_LOCK:
        if _ADMIN_AUTH_CACHE.get("_path") == path and _ADMIN_AUTH_CACHE.get("session_secret"):
            return dict(_ADMIN_AUTH_CACHE)
        data: dict[str, Any] = {}
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
        except (OSError, ValueError):
            data = {}
        changed = False
        if not data.get("session_secret"):
            data["session_secret"] = secrets.token_hex(32)
            changed = True
        if not isinstance(data.get("version"), int):
            data["version"] = 1
            changed = True
        if changed:
            _write_admin_auth_locked(path, data)
        _ADMIN_AUTH_CACHE.clear()
        _ADMIN_AUTH_CACHE.update(data)
        _ADMIN_AUTH_CACHE["_path"] = path
        return dict(data)


def _write_admin_auth_locked(path: str, data: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    clean = {k: v for k, v in data.items() if not k.startswith("_")}
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _save_admin_password(password: str, only_if_unset: bool = False) -> dict[str, Any]:
    pw_hash, pw_salt = _hash_admin_password(password)
    with _ADMIN_AUTH_LOCK:
        data = _load_admin_auth()
        if only_if_unset and (data.get("password_hash") or CFG.admin_password or data.get("no_auth")):
            raise HTTPException(409, "Admin password already configured")
        data["password_hash"] = pw_hash
        data["password_salt"] = pw_salt
        data["no_auth"] = False
        data["version"] = int(data.get("version") or 1) + 1
        _write_admin_auth_locked(CFG.admin_auth_file, data)
        _ADMIN_AUTH_CACHE.clear()
        _ADMIN_AUTH_CACHE.update(data)
        _ADMIN_AUTH_CACHE["_path"] = CFG.admin_auth_file
        return dict(data)


def _save_admin_no_auth(enabled: bool, only_if_unset: bool = False) -> dict[str, Any]:
    with _ADMIN_AUTH_LOCK:
        data = _load_admin_auth()
        if only_if_unset and (data.get("password_hash") or CFG.admin_password or data.get("no_auth")):
            raise HTTPException(409, "Admin password already configured")
        data["no_auth"] = bool(enabled)
        if enabled:
            data.pop("password_hash", None)
            data.pop("password_salt", None)
        data["version"] = int(data.get("version") or 1) + 1
        _write_admin_auth_locked(CFG.admin_auth_file, data)
        _ADMIN_AUTH_CACHE.clear()
        _ADMIN_AUTH_CACHE.update(data)
        _ADMIN_AUTH_CACHE["_path"] = CFG.admin_auth_file
        return dict(data)


def _is_admin_no_auth() -> bool:
    data = _load_admin_auth()
    if "no_auth" in data:
        return bool(data["no_auth"])
    return bool(CFG.admin_no_auth and not data.get("password_hash") and not CFG.admin_password)


def _has_admin_password() -> bool:
    data = _load_admin_auth()
    if data.get("no_auth"):
        return False
    return bool(data.get("password_hash") or CFG.admin_password)


def _verify_admin_secret(secret: str) -> bool:
    candidate = (secret or "").strip()
    if not candidate:
        return False
    data = _load_admin_auth()
    if not data.get("no_auth"):
        if data.get("password_hash") and data.get("password_salt"):
            computed, _ = _hash_admin_password(candidate, str(data["password_salt"]))
            if hmac.compare_digest(computed, str(data["password_hash"])):
                return True
        elif CFG.admin_password and hmac.compare_digest(candidate, CFG.admin_password):
            return True
    if CFG.api_key and hmac.compare_digest(candidate, CFG.api_key):
        return True
    return False


def _session_signing_key(data: dict[str, Any]) -> bytes:
    raw = str(data.get("session_secret", "")).encode("utf-8")
    return hashlib.sha256(raw).digest()


def _sign_admin_session(data: dict[str, Any] | None = None) -> str:
    d = data or _load_admin_auth()
    exp = int(time.time()) + ADMIN_SESSION_TTL
    ver = int(d.get("version") or 1)
    payload = f"{exp}.{ver}"
    sig = hmac.new(_session_signing_key(d), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_admin_session(cookie_val: str | None) -> bool:
    if not cookie_val or cookie_val.count(".") != 2:
        return False
    exp_s, ver_s, sig = cookie_val.split(".", 2)
    try:
        exp = int(exp_s)
        ver = int(ver_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    d = _load_admin_auth()
    if ver != int(d.get("version") or 1):
        return False
    expected = hmac.new(
        _session_signing_key(d), f"{exp}.{ver}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(sig, expected)


def _no_auth_origin_ok(request: Request) -> bool:
    """Block cross-origin browser requests (including GET) when local passwordless admin is active."""
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        return False
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        from urllib.parse import urlparse
        parsed = urlparse(origin)
        host = (request.headers.get("host") or "").strip().lower()
        if not (parsed.netloc and host and parsed.netloc.lower() == host):
            return False
    return True


def _cookie_csrf_ok(request: Request) -> bool:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    return _no_auth_origin_ok(request)


def _require_same_origin(request: Request) -> None:
    if not _cookie_csrf_ok(request):
        raise HTTPException(403, "Cross-origin request blocked")


_LOCAL_ADMIN_NETWORKS = tuple(
    __import__("ipaddress").ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def _is_local_host_header(request: Request) -> bool:
    """Block DNS rebinding against passwordless local admin by rejecting non-local domain Host headers."""
    raw_host = (request.headers.get("host") or "").strip()
    if not raw_host:
        return True
    try:
        from urllib.parse import urlparse
        hostname = (urlparse(f"http://{raw_host}").hostname or "").strip().lower()
        if hostname in ("localhost", "localhost.localdomain"):
            return True
        import ipaddress
        ip = ipaddress.ip_address(hostname)
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback:
            return True
        if is_running_in_docker():
            return any(ip in net for net in _LOCAL_ADMIN_NETWORKS if ip.version == net.version)
        return False
    except ValueError:
        return False


def _is_local_client(request: Request) -> bool:
    if (
        request.headers.get("x-forwarded-for")
        or request.headers.get("cf-connecting-ip")
        or request.headers.get("x-real-ip")
        or request.headers.get("forwarded")
    ):
        return False
    host = _admin_client_ip(request)
    if host in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        import ipaddress
        ip = ipaddress.ip_address(host)
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback:
            return True
        # Inside Docker, host loopback port mappings arrive from the private bridge gateway.
        if is_running_in_docker():
            return any(ip in net for net in _LOCAL_ADMIN_NETWORKS if ip.version == net.version)
        return False
    except ValueError:
        return False


def _is_local_setup_allowed(request: Request) -> bool:
    if not CFG.api_key:
        return True
    return _is_local_client(request) and _is_local_host_header(request)


def _is_admin_no_auth_bypass(request: Request) -> bool:
    if not _is_admin_no_auth():
        return False
    path = request.url.path or ""
    if not (path == "/admin" or path.startswith("/admin/")):
        return False
    return _is_local_client(request) and _is_local_host_header(request) and _no_auth_origin_ok(request)


def _set_admin_session_cookie(response: Response, request: Request, data: dict[str, Any] | None = None) -> None:
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE,
        value=_sign_admin_session(data),
        max_age=ADMIN_SESSION_TTL,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def _is_authenticated_request(
    request: Request,
    authorization: str | None = None,
    x_api_key: str | None = None,
) -> bool:
    if not CFG.api_key and not _has_admin_password():
        return True
    if _is_admin_no_auth_bypass(request):
        return True
    token = ""
    if x_api_key and x_api_key.strip():
        token = x_api_key.strip()
    elif request.headers.get("x-goog-api-key", "").strip():
        token = request.headers.get("x-goog-api-key", "").strip()
    elif authorization and authorization.lower().startswith("bearer "):
        parts = authorization.split(None, 1)
        token = parts[1].strip() if len(parts) > 1 else ""
    elif request.url.path.startswith("/v1beta/") and request.query_params.get("key", "").strip():
        token = request.query_params.get("key", "").strip()
    if token and CFG.api_key and hmac.compare_digest(token, CFG.api_key):
        return True
    cookie_val = request.cookies.get(ADMIN_SESSION_COOKIE)
    if cookie_val and _verify_admin_session(cookie_val) and _cookie_csrf_ok(request):
        return True
    return False


def auth(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
):
    if _is_authenticated_request(request, authorization, x_api_key):
        return True
    raise HTTPException(401, "Invalid or missing API key (provide x-api-key or Authorization: Bearer)")


class AdminSetupRequest(BaseModel):
    password: str = Field(default="", max_length=128)
    api_key: str = ""
    no_auth: bool = False


class AdminLoginRequest(BaseModel):
    secret: str = Field(..., min_length=1, max_length=256)


class AdminPasswordChangeRequest(BaseModel):
    current_password: str = ""
    new_password: str = Field(..., min_length=4, max_length=128)


class AdminNoAuthRequest(BaseModel):
    enabled: bool
    current_password: str = ""


@app.get("/admin/auth/status")
def admin_auth_status(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
):
    pw_configured = _has_admin_password()
    no_auth = _is_admin_no_auth()
    local_client = _is_local_client(request)
    no_auth_bypass = _is_admin_no_auth_bypass(request)
    authenticated = _is_authenticated_request(request, authorization, x_api_key)
    payload = {
        "authenticated": authenticated,
        "password_configured": pw_configured,
        "no_auth": no_auth,
        "auth_required": bool((CFG.api_key or pw_configured) and not no_auth_bypass),
        "setup_needs_key": bool(not pw_configured and not no_auth and not _is_local_setup_allowed(request)),
        "local_request": local_client,
    }
    resp = JSONResponse(payload)
    if no_auth_bypass and not _verify_admin_session(request.cookies.get(ADMIN_SESSION_COOKIE)):
        _set_admin_session_cookie(resp, request)
    return resp


@app.post("/admin/auth/setup")
def admin_auth_setup(req: AdminSetupRequest, request: Request):
    _require_same_origin(request)
    ip = _admin_client_ip(request)
    _check_admin_rate_limit(ip)
    if _has_admin_password() or _is_admin_no_auth():
        raise HTTPException(409, "Admin password already configured")
    if req.no_auth:
        if not _is_local_setup_allowed(request):
            if not req.api_key or not hmac.compare_digest(req.api_key.strip(), CFG.api_key):
                _record_admin_failure(ip)
                raise HTTPException(401, "Invalid API key")
        _clear_admin_failures(ip)
        data = _save_admin_no_auth(True, only_if_unset=True)
        resp = JSONResponse({"ok": True, "password_configured": False, "no_auth": True})
        _set_admin_session_cookie(resp, request, data)
        return resp
    pw = req.password.strip()
    if len(pw) < 4:
        raise HTTPException(400, "Password must be at least 4 characters")
    if not _is_local_setup_allowed(request):
        if not req.api_key or not hmac.compare_digest(req.api_key.strip(), CFG.api_key):
            _record_admin_failure(ip)
            raise HTTPException(401, "Invalid API key")
    _clear_admin_failures(ip)
    data = _save_admin_password(pw, only_if_unset=True)
    resp = JSONResponse({"ok": True, "password_configured": True, "no_auth": False})
    _set_admin_session_cookie(resp, request, data)
    return resp


@app.post("/admin/auth/login")
def admin_auth_login(req: AdminLoginRequest, request: Request):
    _require_same_origin(request)
    ip = _admin_client_ip(request)
    _check_admin_rate_limit(ip)
    if not _verify_admin_secret(req.secret):
        _record_admin_failure(ip)
        raise HTTPException(401, "Invalid password")
    _clear_admin_failures(ip)
    resp = JSONResponse({"ok": True})
    _set_admin_session_cookie(resp, request)
    return resp


@app.post("/admin/auth/logout")
def admin_auth_logout(request: Request):
    _require_same_origin(request)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(key=ADMIN_SESSION_COOKIE, path="/")
    return resp


@app.post("/admin/auth/password")
def admin_auth_change_password(req: AdminPasswordChangeRequest, request: Request, _=Depends(auth)):
    new_pw = req.new_password.strip()
    if len(new_pw) < 4:
        raise HTTPException(400, "Password must be at least 4 characters")
    if _has_admin_password():
        if not req.current_password or not _verify_admin_secret(req.current_password):
            raise HTTPException(400, "Current password is incorrect")
    data = _save_admin_password(new_pw)
    resp = JSONResponse({"ok": True, "password_configured": True, "no_auth": False})
    _set_admin_session_cookie(resp, request, data)
    return resp


@app.post("/admin/auth/no-auth")
def admin_auth_set_no_auth(
    req: AdminNoAuthRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    _=Depends(auth),
):
    _require_same_origin(request)
    if req.enabled:
        token = ""
        if x_api_key and x_api_key.strip():
            token = x_api_key.strip()
        elif authorization and authorization.lower().startswith("bearer "):
            parts = authorization.split(None, 1)
            token = parts[1].strip() if len(parts) > 1 else ""
        has_api_key_hdr = bool(token and CFG.api_key and hmac.compare_digest(token, CFG.api_key))
        if not _is_local_client(request) and not has_api_key_hdr:
            raise HTTPException(403, "Local connection or API key required to enable passwordless mode")
        if _has_admin_password():
            if not has_api_key_hdr and (not req.current_password or not _verify_admin_secret(req.current_password)):
                raise HTTPException(400, "Current password is incorrect")
    data = _save_admin_no_auth(req.enabled)
    resp = JSONResponse({
        "ok": True,
        "password_configured": _has_admin_password(),
        "no_auth": _is_admin_no_auth(),
    })
    _set_admin_session_cookie(resp, request, data)
    return resp


# ------------------------- Request Models -------------------------

def _persist_session_cookies(
    acc_id: str,
    cookies: dict | None,
    cookies_exp: dict | None,
    *,
    drop_keys: tuple[str, ...] | list[str] | set[str] | None = None,
) -> None:
    """Merge cookies rotated by muse.ai into storage without confirming the session."""
    acc = store.get_account(acc_id)
    if not acc or (not cookies and not drop_keys):
        return
    merged_raw = {**(acc.get("cookies") or {}), **{k: v for k, v in (cookies or {}).items() if v}}
    exps_raw = {**(acc.get("cookies_exp") or {}),
                **{k: v for k, v in (cookies_exp or {}).items() if v}}
    for key in (drop_keys or ()):
        merged_raw.pop(key, None)
        exps_raw.pop(key, None)
    merged, exps = clean_auth_cookies(merged_raw, exps_raw)
    if merged == (acc.get("cookies") or {}) and exps == (acc.get("cookies_exp") or {}):
        return
    # synced_at / last_keepalive mean "session confirmed"; rotation alone does not.
    store.update_account(acc_id, debounced=True, cookies=merged, cookies_exp=exps)


engine.cookie_sink = _persist_session_cookies

_HARD_KEEPALIVE_SKIP_REASONS = frozenset({
    "checkpoint",
    "banned",
    "age_verification",
    "vm_disabled",
    "waitlist",
    "reactivation",
})


def _mark_account_auth_error(aid: str, exc: MuseAuthError, *,
                             prefix: str = "", keepalive: bool = False) -> str:
    """Persist any rotated or pruned cookies and mark an account unusable with its classified block reason."""
    pruned = tuple(getattr(exc, "pruned_cookies", ()) or ())
    rotated = bool(getattr(exc, "rotated", False))
    if (rotated and getattr(exc, "cookies", None)) or pruned:
        _persist_session_cookies(
            aid,
            getattr(exc, "cookies", None) if rotated else None,
            getattr(exc, "cookies_exp", None) if rotated else None,
            drop_keys=pruned or None,
        )
    reason = str(getattr(exc, "reason", "") or "session_expired")
    msg = str(exc)[:200]
    note = f"{prefix}{msg}" if prefix else msg
    if keepalive:
        store.touch_keepalive(aid, False, note, block_reason=reason)
    else:
        store.mark(aid, False, note, block_reason=reason)
    return reason


def _format_keepalive_note(vm_state: str | None, one_tap_renewed: bool = False, auto: bool = True) -> str:
    """Format a concise English session/keepalive note without alarming raw VM: UNKNOWN states."""
    st = (vm_state or "").strip().upper()
    if st in ("", "RUNNING"):
        vm_tag = ""
    elif st in ("UNKNOWN", "IDLE", "STOPPED", "SUSPENDED", "PAUSED"):
        vm_tag = " (VM standby)"
    elif st == "DISABLED":
        vm_tag = " (VM disabled)"
    else:
        vm_tag = f" (VM: {st})"
    if auto:
        ot_note = "One-Tap 30d renewed, " if one_tap_renewed else ""
        return f"Session valid, {ot_note}auto keep-alive{vm_tag}"
    ot_tag = ", One-Tap 30d renewed" if one_tap_renewed else ""
    return f"Session valid{ot_tag}{vm_tag}"


_QUOTA_REFRESH_LOCK = threading.Lock()
_QUOTA_REFRESH_INFLIGHT: set[str] = set()
_QUOTA_REFRESH_LAST_TRY: dict[str, float] = {}
_QUOTA_REFRESH_SEM = threading.Semaphore(8)


def _schedule_quota_refresh(aid: str, *, min_interval: float = 60.0) -> None:
    """Refresh weekly_used_pct and weekly_reset_at asynchronously over HTTP without blocking."""
    acc = store.get_account(aid)
    if not acc or not acc.get("enabled", True):
        return
    ck = acc.get("cookies")
    if not isinstance(ck, dict) or not ck.get("hatch_sess"):
        return
    now = time.time()
    q = acc.get("quota")
    checked_at = float(q.get("checked_at") or 0) if isinstance(q, dict) else 0.0
    if min_interval > 0 and (now - checked_at) < min_interval:
        return
    proxy = dict(acc.get("proxy") or {}) or None
    if proxy and proxy.get("server"):
        pe = proxy_pool.find_by_server(str(proxy["server"]))
        if pe is not None and not is_proxy_quality_eligible(pe):
            return
    with _QUOTA_REFRESH_LOCK:
        if aid in _QUOTA_REFRESH_INFLIGHT:
            return
        if min_interval > 0:
            last_try = _QUOTA_REFRESH_LAST_TRY.get(aid, 0.0)
            if (now - max(checked_at, last_try)) < min_interval:
                return
        if not _QUOTA_REFRESH_SEM.acquire(blocking=False):
            return
        prev_try = _QUOTA_REFRESH_LAST_TRY.get(aid)
        _QUOTA_REFRESH_INFLIGHT.add(aid)
        _QUOTA_REFRESH_LAST_TRY[aid] = now
        if len(_QUOTA_REFRESH_LAST_TRY) > 4096:
            cutoff = now - 86400.0
            for k in [k for k, ts in _QUOTA_REFRESH_LAST_TRY.items() if ts < cutoff]:
                _QUOTA_REFRESH_LAST_TRY.pop(k, None)

    cookies_snap = dict(ck)
    exp_snap = dict(acc.get("cookies_exp") or {})

    def _run():
        try:
            res = engine.fetch_quota_http(cookies_snap, exp_snap, proxy=proxy, timeout=8.0)
            q_new = res.get("quota")
            if isinstance(q_new, dict) and q_new.get("found"):
                store.update_quota(aid, q_new)
            if res.get("rotated") and isinstance(res.get("cookies"), dict):
                # Merge only cookies actually rotated by this response so stale snapshot values cannot overwrite newer sessions.
                delta_ck = {
                    k: v for k, v in res["cookies"].items()
                    if v and cookies_snap.get(k) != v
                }
                if delta_ck:
                    raw_exp = res.get("cookies_exp") or {}
                    delta_exp = {k: raw_exp[k] for k in delta_ck if k in raw_exp}
                    _persist_session_cookies(aid, delta_ck, delta_exp)
        except Exception as exc:  # noqa: BLE001
            log.debug("Background HTTP quota refresh skipped for %s: %s", aid, exc)
        finally:
            with _QUOTA_REFRESH_LOCK:
                _QUOTA_REFRESH_INFLIGHT.discard(aid)
            _QUOTA_REFRESH_SEM.release()

    try:
        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        with _QUOTA_REFRESH_LOCK:
            _QUOTA_REFRESH_INFLIGHT.discard(aid)
            if prev_try is None:
                _QUOTA_REFRESH_LAST_TRY.pop(aid, None)
            else:
                _QUOTA_REFRESH_LAST_TRY[aid] = prev_try
        _QUOTA_REFRESH_SEM.release()
        raise


def _fetch_account_quota_http(aid: str, cookies: dict, cookies_exp: dict | None,
                              proxy: dict | None = None, timeout: float = 12.0) -> dict:
    """Fetch quota + exact resetsAt over HTTP and persist quota (plus any rotated cookies)."""
    res = engine.fetch_quota_http(cookies, cookies_exp, proxy=proxy, timeout=timeout)
    q = res["quota"]
    upd: dict = {"quota": q}
    if res.get("rotated") and res.get("cookies"):
        upd["cookies"] = res["cookies"]
        upd["cookies_exp"] = res.get("cookies_exp")
    store.update_account(aid, **upd)
    return q


def _renew_and_persist(acc_id: str, wake_vm: bool = True, force: bool = False) -> dict | None:
    """Run two-layer silent renewal (30d One-Tap + 48h /api/session VM keep-alive) and persist to store.
    Healthy accounts renewed within the last 10 minutes with no pending One-Tap renewal are reused directly."""
    acc = store.get_account(acc_id)
    if not acc or not acc.get("cookies"):
        return acc
    now = time.time()
    last_sync = max(
        int(acc.get("synced_at") or 0),
        int(acc.get("last_keepalive") or 0),
        int(engine._last_http_renew.get(acc_id, 0)),
    )
    if (not force and acc.get("ok") is True and (now - last_sync) < 600
            and not needs_one_tap_renewal(acc["cookies"], acc.get("cookies_exp"), now)):
        engine._last_http_renew[acc_id] = last_sync
        return acc
    try:
        res = engine.renew_session_http(acc["cookies"], acc.get("cookies_exp"), wake_vm=wake_vm,
                                        **({"proxy": _account_proxy(acc)} if _account_proxy(acc) else {}))
        engine._last_http_renew[acc_id] = now
        if res.get("vm_id"):
            seed_session_vm(acc_id, _account_proxy(acc), res.get("vm_id"))
        if res.get("cookies"):
            store.update_account(acc_id, debounced=True, cookies=res["cookies"],
                                 cookies_exp=res.get("cookies_exp"),
                                 ok=True if res.get("ok") else acc.get("ok"),
                                 synced_at=int(now))
            store.touch_keepalive(
                acc_id, True,
                _format_keepalive_note(res.get("vm_state"), bool(res.get("one_tap_renewed")), auto=False),
            )
    except MuseAuthError as exc:
        _mark_account_auth_error(acc_id, exc)
        raise
    except MuseProxyError:
        raise
    except MuseSessionUnavailable as exc:
        _persist_session_cookies(acc_id, exc.cookies, exc.cookies_exp)
        # The page load right after must not renew again with the pre-rotation cookie.
        engine._last_http_renew[acc_id] = now
        log.warning("HTTP pre-renew account %s has no workspace assigned%s: %s", acc_id,
                    " (rotated cookies saved)" if exc.rotated else "", exc)
    except Exception as exc:
        log.warning("HTTP pre-renew account %s error: %s", acc_id, exc)
    return store.get_account(acc_id)


async def _arenew_and_persist(
    acc_id: str,
    proxy: dict | None = None,
    wake_vm: bool = True,
    force: bool = False,
) -> dict | None:
    """Async zero-thread session renewal over pooled curl_cffi AsyncSession with isolated proxy snapshot."""
    acc = store.get_account(acc_id)
    if not acc or not acc.get("cookies"):
        return acc
    now = time.time()
    last_sync = max(
        int(acc.get("synced_at") or 0),
        int(acc.get("last_keepalive") or 0),
        int(engine._last_http_renew.get(acc_id, 0)),
    )
    if (
        not force
        and acc.get("ok") is True
        and (now - last_sync) < 600
        and not needs_one_tap_renewal(acc["cookies"], acc.get("cookies_exp"), now)
    ):
        engine._last_http_renew[acc_id] = last_sync
        return acc
    eff_proxy = proxy if proxy is not None else acc.get("proxy")
    try:
        res = await engine.arenew_session_http(
            acc["cookies"],
            acc.get("cookies_exp"),
            wake_vm=wake_vm,
            proxy=eff_proxy,
        )
        engine._last_http_renew[acc_id] = now
        if res.get("vm_id"):
            seed_session_vm(acc_id, eff_proxy, res.get("vm_id"))
        if res.get("cookies"):
            store.update_account(
                acc_id,
                debounced=True,
                cookies=res["cookies"],
                cookies_exp=res.get("cookies_exp"),
                ok=True if res.get("ok") else acc.get("ok"),
                synced_at=int(now),
            )
            store.touch_keepalive(
                acc_id,
                True,
                _format_keepalive_note(res.get("vm_state"), bool(res.get("one_tap_renewed")), auto=False),
            )
    except MuseAuthError as exc:
        _mark_account_auth_error(acc_id, exc)
        raise
    except MuseProxyError:
        raise
    except MuseSessionUnavailable as exc:
        _persist_session_cookies(acc_id, exc.cookies, exc.cookies_exp)
        engine._last_http_renew[acc_id] = now
        log.warning(
            "HTTP pre-renew account %s has no workspace assigned%s: %s",
            acc_id,
            " (rotated cookies saved)" if exc.rotated else "",
            exc,
        )
    except Exception as exc:
        log.warning("HTTP pre-renew account %s error: %s", acc_id, exc)
    return store.get_account(acc_id)


def safe_chat_stream(cookies: dict, prompt: str, expires: dict | None,
                     timeout: int, account_id: str | None,
                     reference_images: list[str] | None = None,
                     attachments: list[dict] | None = None,
                     emit_events: bool = False,
                     session_id: str | None = None,
                     baseline_seq: int = 0,
                     turn_meta: dict | None = None,
                     full_prompt: str | None = None):
    """Acquire a generation slot before the account lease; release both after cleanup."""
    import queue
    q = queue.Queue(maxsize=100)
    stop_event = threading.Event()

    def _put(item) -> bool:
        while not stop_event.is_set():
            try:
                q.put(item, timeout=0.5)
                return True
            except queue.Full:
                continue
        return False

    def worker():
        cur_id = account_id
        cur_cookies = cookies
        cur_exp = expires
        cur_prompt = prompt
        cur_session_id = session_id
        cur_baseline_seq = int(baseline_seq or 0)
        last_exc = None
        leased_id = None
        tried_ids: set[str] = set()
        slot_acquired = False
        try:
            slot_acquired = GEN_LOCK.acquire(timeout=timeout)
            if not slot_acquired:
                _put(("error", MuseGenerationError("Timed out waiting for chat slot")))
                return
            tried_proxies: set[str] = set()
            for attempt in range(2):
                if stop_event.is_set():
                    return
                if attempt > 0:
                    cur_session_id = None
                    cur_baseline_seq = 0
                    cur_prompt = full_prompt or prompt
                    if leased_id:
                        tried_ids.add(leased_id)
                        if isinstance(last_exc, MuseProxyError):
                            old_srv = _proxy_server_of(store.get_account(leased_id))
                            if old_srv:
                                tried_proxies.add(old_srv)
                        ACCOUNT_POOL.release(leased_id)
                        leased_id = None
                    excl = set(tried_ids)
                    if tried_proxies:
                        excl |= _proxy_excluded_account_ids(tried_proxies)
                    try:
                        alt = ACCOUNT_POOL.acquire(
                            rotate=True, force_rotate=True, timeout=timeout,
                            extra_exclude=excl or None,
                        )
                    except Exception:
                        if excl != tried_ids:
                            try:
                                alt = ACCOUNT_POOL.acquire(
                                    rotate=True, force_rotate=True, timeout=timeout,
                                    extra_exclude=tried_ids or None,
                                )
                            except Exception:
                                break
                        else:
                            break
                    if not alt or alt["id"] == cur_id:
                        if alt:
                            leased_id = alt["id"]
                        break
                    cur_id = alt["id"]
                    leased_id = cur_id
                    cur_cookies = alt["cookies"]
                    cur_exp = alt.get("cookies_exp")
                    log.info("[Chat Failover] Switching to backup account %s (%s) and retrying...", alt.get("label"), cur_id)
                elif cur_id:
                    # Prefer cur_id if idle; if busy (e.g. running a video), immediately lease another idle account.
                    alt = ACCOUNT_POOL.acquire(preferred_id=cur_id, rotate=False, timeout=timeout)
                    leased_id = alt["id"]
                    if leased_id != cur_id:
                        cur_id = leased_id
                        cur_cookies = alt["cookies"]
                        cur_exp = alt.get("cookies_exp")
                        cur_session_id = None
                        cur_baseline_seq = 0
                        cur_prompt = full_prompt or prompt

                yielded = False
                try:
                    if cur_id:
                        if turn_meta is not None:
                            turn_meta["account_id"] = cur_id
                        _bind_account_proxy(store.get_account(cur_id) or {})
                        refreshed = _renew_and_persist(cur_id, wake_vm=True, force=(attempt > 0))
                        if refreshed:
                            cur_cookies = refreshed["cookies"]
                            cur_exp = refreshed.get("cookies_exp")
                    if stop_event.is_set():
                        return
                    if getattr(CFG, "transport", "auto") == "browser":
                        engine.start()
                    chat_kw: dict[str, Any] = {
                        "account_id": cur_id,
                        "stop_event": stop_event,
                        "reference_images": reference_images,
                    }
                    if attachments:
                        chat_kw["attachments"] = attachments
                    if emit_events:
                        chat_kw["emit_events"] = True
                    if cur_session_id:
                        chat_kw["session_id"] = cur_session_id
                    if cur_baseline_seq:
                        chat_kw["baseline_seq"] = cur_baseline_seq
                    if turn_meta is not None:
                        chat_kw["turn_meta"] = turn_meta
                    for chunk in engine.chat_stream(
                        cur_cookies, cur_prompt, cur_exp, timeout, **chat_kw
                    ):
                        yielded = True
                        if not _put(("data", chunk)):
                            return
                    if cur_id:
                        store.mark(cur_id, True, "")
                        _note_proxy_success(store.get_account(cur_id))
                        _sync_cookies(cur_id)
                        _schedule_quota_refresh(cur_id, min_interval=180.0)
                    return
                except MuseAuthError as exc:
                    last_exc = exc
                    if cur_id:
                        _mark_account_auth_error(cur_id, exc)
                    engine.close_current_page()
                    if yielded:
                        break
                except MuseProxyError as exc:
                    last_exc = exc
                    if cur_id:
                        _note_proxy_failure(store.get_account(cur_id), exc)
                    engine.close_current_page()
                    if yielded:
                        break
                except Exception as exc:
                    last_exc = exc
                    try:
                        engine.reset_thread()
                    except Exception:
                        pass
                    if yielded:
                        break
            if last_exc is not None:
                _put(("error", last_exc))
        except Exception as exc:
            _put(("error", exc))
        finally:
            try:
                if leased_id:
                    ACCOUNT_POOL.release(leased_id)
                engine.close_current_page()
                if hasattr(engine, "stop_if_idle"):
                    engine.stop_if_idle()
            except Exception as exc:
                log.warning("Chat cleanup failed: %s", type(exc).__name__)
            finally:
                try:
                    _clear_account_proxy()
                finally:
                    if slot_acquired:
                        GEN_LOCK.release()
                    if not stop_event.is_set():
                        _put(("done", None))

    threading.Thread(target=worker, daemon=True).start()

    try:
        while True:
            kind, val = q.get()
            if kind == "data":
                yield val
            elif kind == "error":
                raise val
            else:
                break
    finally:
        stop_event.set()


_ORIG_SAFE_CHAT_STREAM = safe_chat_stream


def _can_use_async_chat() -> bool:
    """True when chat streaming can run as zero-thread uvloop coroutines against Rust worker."""
    return (
        getattr(CFG, "transport", "auto") != "browser"
        and safe_chat_stream is _ORIG_SAFE_CHAT_STREAM
        and getattr(engine.chat_stream, "__func__", None) is MuseEngine.chat_stream
        and rust_bridge.is_running(CFG, blocking=False)
    )


async def asafe_chat_stream(
    cookies: dict,
    prompt: str,
    expires: dict | None,
    timeout: int,
    account_id: str | None,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    emit_events: bool = False,
    session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    full_prompt: str | None = None,
):
    """Zero-thread async chat stream with slot + account leasing and 2-attempt proxy/account failover."""
    cur_id = account_id
    cur_cookies = cookies
    cur_exp = expires
    cur_prompt = prompt
    cur_session_id = session_id
    cur_baseline_seq = int(baseline_seq or 0)
    last_exc = None
    leased_id: str | None = None
    tried_ids: set[str] = set()
    tried_proxies: set[str] = set()
    slot_acquired = False
    try:
        slot_acquired = await GEN_LOCK.aacquire(timeout=timeout)
        if not slot_acquired:
            raise MuseGenerationError("Timed out waiting for chat slot")
        for attempt in range(2):
            if attempt > 0:
                cur_session_id = None
                cur_baseline_seq = 0
                cur_prompt = full_prompt or prompt
                if leased_id:
                    tried_ids.add(leased_id)
                    if isinstance(last_exc, MuseProxyError):
                        old_srv = _proxy_server_of(store.get_account(leased_id))
                        if old_srv:
                            tried_proxies.add(old_srv)
                    ACCOUNT_POOL.release(leased_id)
                    leased_id = None
                excl = set(tried_ids)
                if tried_proxies:
                    excl |= _proxy_excluded_account_ids(tried_proxies)
                try:
                    alt = await ACCOUNT_POOL.aacquire(
                        rotate=True, force_rotate=True, timeout=timeout,
                        extra_exclude=excl or None,
                    )
                except Exception:
                    if excl != tried_ids:
                        try:
                            alt = await ACCOUNT_POOL.aacquire(
                                rotate=True, force_rotate=True, timeout=timeout,
                                extra_exclude=tried_ids or None,
                            )
                        except Exception:
                            break
                    else:
                        break
                if not alt or alt["id"] == cur_id:
                    if alt:
                        leased_id = alt["id"]
                    break
                cur_id = alt["id"]
                leased_id = cur_id
                cur_cookies = alt["cookies"]
                cur_exp = alt.get("cookies_exp")
                log.info("[Chat Failover] Switching to backup account %s (%s) and retrying...", alt.get("label"), cur_id)
            elif cur_id:
                alt = await ACCOUNT_POOL.aacquire(preferred_id=cur_id, rotate=False, timeout=timeout)
                leased_id = alt["id"]
                if leased_id != cur_id:
                    cur_id = leased_id
                    cur_cookies = alt["cookies"]
                    cur_exp = alt.get("cookies_exp")
                    cur_session_id = None
                    cur_baseline_seq = 0
                    cur_prompt = full_prompt or prompt

            yielded = False
            acc_obj = store.get_account(cur_id) if cur_id else None
            acc_proxy = copy.deepcopy(acc_obj.get("proxy")) if isinstance(acc_obj, dict) and acc_obj.get("proxy") else None
            try:
                if cur_id:
                    if turn_meta is not None:
                        turn_meta["account_id"] = cur_id
                    refreshed = await _arenew_and_persist(cur_id, proxy=acc_proxy, wake_vm=True, force=(attempt > 0))
                    if refreshed:
                        cur_cookies = refreshed["cookies"]
                        cur_exp = refreshed.get("cookies_exp")
                chat_kw: dict[str, Any] = {
                    "account_id": cur_id,
                    "reference_images": reference_images,
                    "proxy": acc_proxy,
                }
                if attachments:
                    chat_kw["attachments"] = attachments
                if emit_events:
                    chat_kw["emit_events"] = True
                if cur_session_id:
                    chat_kw["session_id"] = cur_session_id
                if cur_baseline_seq:
                    chat_kw["baseline_seq"] = cur_baseline_seq
                if turn_meta is not None:
                    chat_kw["turn_meta"] = turn_meta

                try:
                    async for chunk in engine.achat_stream(
                        cur_cookies, cur_prompt, cur_exp, timeout, **chat_kw
                    ):
                        yielded = True
                        yield chunk
                except (NoiseFallbackError, MuseSessionUnavailable) as fb_exc:
                    if isinstance(fb_exc, MuseSessionUnavailable) and fb_exc.cookies and cur_id:
                        _persist_session_cookies(cur_id, fb_exc.cookies, fb_exc.cookies_exp)
                    if yielded or getattr(CFG, "transport", "auto") == "noise" or cur_session_id:
                        raise MuseGenerationError(str(fb_exc)) from None
                    # Rare browser fallback runs on worker thread via sync generator bridge.
                    def _browser_fallback_gen():
                        _bind_account_proxy(acc_obj or {})
                        try:
                            yield from engine.chat_stream(
                                cur_cookies, cur_prompt, cur_exp, timeout,
                                account_id=cur_id, reference_images=reference_images,
                                attachments=attachments, emit_events=emit_events,
                                session_id=cur_session_id, baseline_seq=cur_baseline_seq,
                                turn_meta=turn_meta,
                            )
                        finally:
                            engine.close_current_page()
                            _clear_account_proxy()
                    async for chunk in _sync_gen_to_async(_browser_fallback_gen()):
                        yielded = True
                        yield chunk

                if cur_id:
                    store.mark(cur_id, True, "")
                    _note_proxy_success(store.get_account(cur_id))
                    _schedule_quota_refresh(cur_id, min_interval=180.0)
                return
            except asyncio.CancelledError:
                raise
            except MuseAuthError as exc:
                last_exc = exc
                if cur_id:
                    _mark_account_auth_error(cur_id, exc)
                if yielded:
                    break
            except MuseProxyError as exc:
                last_exc = exc
                if cur_id:
                    _note_proxy_failure(store.get_account(cur_id), exc)
                if yielded:
                    break
            except Exception as exc:
                last_exc = exc
                if yielded:
                    break
        if last_exc is not None:
            raise last_exc
    finally:
        if leased_id:
            ACCOUNT_POOL.release(leased_id)
        if slot_acquired:
            GEN_LOCK.release()


class ImageRequest(BaseModel):
    prompt: str
    model: str = "muse-image"
    n: int = 1
    size: str | None = None
    aspect_ratio: str | None = None
    response_format: str = "url"      # url | b64_json
    timeout: int | None = Field(default=None, ge=10, le=600)
    extra: str | None = None
    image: Any = None
    images: list | None = None
    reference_images: list | None = None
    image_urls: list | None = None
    character_images: list | None = None
    videos: list | None = None
    audios: list | None = None
    files: list | None = None
    reference_image: str | None = None
    image_url: Any = None
    async_: bool = Field(False, alias="async")


class VideoRequest(BaseModel):
    prompt: str
    model: str = "muse-video"
    duration: int | None = None
    seconds: int | None = None
    # edit: modify reference video without continuing it; extend: continue from its last frame; omit to infer from prompt
    video_mode: str | None = None
    size: str | None = None
    aspect_ratio: str | None = None
    resolution: str | None = None
    timeout: int | None = Field(default=None, ge=10, le=1800)
    extra: str | None = None
    image: Any = None
    images: list | None = None
    reference_images: list | None = None
    image_urls: list | None = None
    character_images: list | None = None
    videos: list | None = None
    audios: list | None = None
    files: list | None = None
    image_url: Any = None
    reference_image: str | None = None


class ChatMessage(BaseModel):
    role: str
    content: str | list | None = None
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list | None = None


class ChatRequest(BaseModel):
    """OpenAI Chat Completions request.

    Be permissive with third-party clients: ignore unknown fields (Pydantic default)
    and read only what we use so agent-specific parameters do not trigger 422 errors.
    """
    model: str = "muse-spark"
    messages: list[ChatMessage] = []
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    timeout: int | None = None
    prompt: str | None = None       # Compatibility for clients passing top-level prompt
    # Accepted for schema compatibility; not natively handled by muse.ai
    tools: list | None = None
    tool_choice: object | None = None
    parallel_tool_calls: bool | None = None
    response_format: object | None = None
    stream_options: object | None = None
    reasoning_effort: str | None = None
    reasoning: dict | None = None


class ResponsesRequest(BaseModel):
    """OpenAI Responses API (default for newer Codex clients)."""
    model: str = "muse-spark"
    input: str | list | None = None
    instructions: str | None = None
    stream: bool = False
    max_output_tokens: int | None = None
    timeout: int | None = None
    tools: list | None = None
    tool_choice: object | None = None
    parallel_tool_calls: bool | None = None
    text: dict | None = None
    store: bool | None = None
    reasoning: dict | None = None


class AccountProxy(BaseModel):
    server: str
    username: str = ""
    password: SecretStr | None = None

    @model_validator(mode="before")
    @classmethod
    def parse_proxy_url(cls, value):
        return split_proxy_url(value) if isinstance(value, dict) else value

    @field_validator("server")
    @classmethod
    def validate_server(cls, value):
        return normalize_server(value)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value):
        if ":" in value or any(ord(c) < 32 for c in value):
            raise ValueError("Proxy username cannot contain a colon or control characters")
        try:
            value.encode("latin-1")
        except UnicodeError:
            raise ValueError("Proxy credentials must use Latin-1 characters") from None
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        if value is not None:
            try:
                value.get_secret_value().encode("latin-1")
            except UnicodeError:
                raise ValueError("Proxy credentials must use Latin-1 characters") from None
        return value

    def configuration(self, previous=None):
        previous = previous or {}
        password = self.password.get_secret_value() if self.password is not None else None
        if password is None:
            if previous.get("server") == self.server and previous.get("username", "") == self.username:
                password = previous.get("password", "")
            elif self.username:
                raise HTTPException(400, "Enter the proxy password when changing its server or username")
            else:
                password = ""
        return {"server": self.server, "username": self.username, "password": password}


class AccountRequest(BaseModel):
    label: str = ""
    cookies: dict[str, str] = Field(default_factory=dict)
    cookie_header: str | None = None
    batch: str | None = None          # Multi-line text, one account per line
    expires: dict[str, int] = Field(default_factory=dict)   # cookie name -> unix expiry timestamp
    proxy: AccountProxy | None = None


class AccountPatch(BaseModel):
    label: str | None = None
    enabled: bool | None = None
    video_enabled: bool | None = None
    proxy: AccountProxy | None = None
    proxy_pool_id: str | None = None


class AccountResetVmRequest(BaseModel):
    proxy_pool_id: str | None = None


class ProxyTestRequest(BaseModel):
    proxy: AccountProxy | None = None
    proxy_pool_id: str | None = None


class ProxyPoolAddRequest(BaseModel):
    name: str = ""
    server: str = ""
    username: str = ""
    password: str = ""
    batch: str = ""
    verify: bool = True


class ProxyPoolWgItem(BaseModel):
    name: str = ""
    config: str = ""


class ProxyPoolWgRequest(BaseModel):
    name: str = ""
    config: str = ""
    items: list[ProxyPoolWgItem] = Field(default_factory=list)
    verify: bool = True


class ProxyPoolPatchRequest(BaseModel):
    name: str | None = None
    enabled: bool | None = None


class ProxyPoolAutoAssignRequest(BaseModel):
    only_unassigned: bool = True
    allow_sharing: bool = True


class ProxyPoolSettingsRequest(BaseModel):
    max_accounts_per_proxy: int | None = Field(default=None, ge=1, le=1000)
    sweep_interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    auto_switch_proxy: StrictBool | None = None


class VpnAccountConnectRequest(BaseModel):
    provider: Literal["surfshark", "proton"]
    label: str = ""
    account_id: str = ""
    auto_count: int = Field(default=0, ge=0, le=50)
    countries: list[str] = Field(default_factory=list)
    keepalive: int | None = None
    timeout: int = Field(default=300, ge=60, le=900)
    headless: bool | None = None
    proxy_mode: Literal["default", "account", "proxy"] | None = None
    proxy: AccountProxy | None = None
    proxy_pool_id: str = ""
    save_proxy: bool = True


class VpnAccountGenerateRequest(BaseModel):
    count: int = Field(default=5, ge=1, le=50)
    countries: list[str] = Field(default_factory=list)
    keepalive: int | None = None
    verify: bool = True


class VpnAccountSyncAllRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)


class VpnAccountBatchDeleteRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)
    delete_proxies: bool = True
    revoke_remote: bool = False
    migrate_accounts: bool = True
    force: bool = True


class VpnAccountPatchRequest(BaseModel):
    label: str | None = None
    subscription_expires_at: int | str | None = None
    clear_subscription_expires_at: bool = False
    subscription_note: str | None = None
    proxy: AccountProxy | None = None
    proxy_pool_id: str | None = None
    clear_proxy: bool = False


class ProxyPoolBatchRequest(BaseModel):
    action: Literal["delete", "enable", "disable", "test"]
    ids: list[str] = Field(default_factory=list)
    force: bool = True


class GuidedLoginStartRequest(BaseModel):
    label: str = ""
    account_id: str = ""
    timeout: int = 300
    headless: bool = True
    proxy_mode: Literal["default", "account", "proxy"] | None = None
    proxy: AccountProxy | None = None
    proxy_pool_id: str = ""
    save_proxy: bool = True


class OpenAccountBrowserRequest(BaseModel):
    timeout: int = Field(default=1800, ge=60, le=3600)
    start_url: str = ""


class AutoImportParseRequest(BaseModel):
    lines: SecretStr


class AutoImportStartRequest(BaseModel):
    lines: SecretStr
    upsert_by_label: bool = True
    save_credentials: bool = True
    proxy_mode: Literal["pool", "default"] = "pool"
    allow_proxy_sharing: bool = True
    run_http_test: bool = True
    run_browser_test: bool = True
    timeout: int = Field(default=300, ge=30, le=900)
    concurrency: int = Field(default=3, ge=1, le=10)


class AutoReloginRequest(BaseModel):
    account_ids: list[str] = Field(default_factory=list)
    only_expired: bool = False
    run_http_test: bool = True
    run_browser_test: bool = True
    timeout: int = Field(default=300, ge=30, le=900)
    concurrency: int | None = Field(default=None, ge=1, le=10)


# ------------------------- Prompt Construction -------------------------
def _image_value(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        candidate = (value.get("image_url") or value.get("video_url") or value.get("audio_url")
                     or value.get("file_url") or value.get("url") or value.get("b64_json")
                     or value.get("data"))
        if isinstance(candidate, dict):
            candidate = candidate.get("url")
        return candidate.strip() if isinstance(candidate, str) and candidate.strip() else None
    return None


def _reference_list(images: list | None, legacy: list[Any], field: str,
                    extra: dict[str, list | None] | None = None) -> list[str]:
    """Validate ordered references and make legacy precedence explicit.

    Order: images (or legacy single-image fields) first, followed by videos, audios, and files.
    `images` may also contain videos, audios, or documents; actual kinds are detected via MIME/magic bytes.
    """
    primary = next((ref for value in legacy if (ref := _image_value(value))), None)
    if primary and images:
        raise HTTPException(400, f"{field} cannot be used together with legacy single-image fields")
    groups: list[tuple[str, list]] = []
    if primary:
        groups.append((field, [primary]))
    elif images is not None:
        groups.append((field, images))
    for name, values in (extra or {}).items():
        if values is not None:
            if not isinstance(values, list):
                raise HTTPException(400, f"{name} must be an array")
            groups.append((name, values))
    total = sum(len(values) for _, values in groups)
    if total > MAX_REFERENCE_IMAGES:
        raise HTTPException(400, f"Maximum {MAX_REFERENCE_IMAGES} reference files allowed (got {total})")
    refs = []
    for name, values in groups:
        for index, value in enumerate(values):
            ref = _image_value(value)
            if not ref:
                raise HTTPException(400, f"{name}[{index}] is not a valid media reference")
            refs.append(ref)
    return refs


def _extra_media(req) -> dict[str, list | None]:
    return {"videos": req.videos, "audios": req.audios, "files": req.files}


def _merge_ref_lists(*lists: list | None) -> list | None:
    merged = [item for lst in lists if lst for item in lst]
    return merged or None


def _image_references(req: ImageRequest) -> list[str]:
    return _reference_list(
        _merge_ref_lists(req.images, req.reference_images, req.image_urls, req.character_images),
        [req.reference_image, req.image_url, req.image], "images", _extra_media(req))


def _video_references(req: VideoRequest) -> list[str]:
    return _reference_list(
        _merge_ref_lists(req.images, req.reference_images, req.image_urls, req.character_images),
        [req.reference_image, req.image_url, req.image], "images", _extra_media(req))


def _reference_kinds(prepared: list[str]) -> list[str]:
    """Map prepared data URLs or spooled tokens to ordered image/video/audio/document kinds."""
    kinds: list[str] = []
    for ref in prepared:
        if isinstance(ref, str) and ref.startswith(REF_SPOOL_PREFIX):
            parts = ref[len(REF_SPOOL_PREFIX):].split("|", 2)
            mime = parts[1] if len(parts) == 3 else ""
        else:
            mime = ref[5:].split(";", 1)[0]
        kinds.append(reference_kind(mime))
    return kinds


_KIND_LABELS = {"image": ("image", "images"), "video": ("video", "videos"),
                "audio": ("audio clip", "audio clips"), "document": ("document", "documents")}


def _describe_kinds(kinds: list[str]) -> str:
    counts = collections.Counter(kinds)
    parts = []
    for k in ("image", "video", "audio", "document"):
        if counts[k]:
            singular, plural = _KIND_LABELS[k]
            parts.append(f"{counts[k]} {singular if counts[k] == 1 else plural}")
    return ", ".join(parts)


# Studio prompts reference assets by per-kind upload index; map tokens to attachment positions in the prompt.
_KIND_TOKENS = {"image": "图", "video": "视频", "audio": "音频", "document": "文档"}
# Official Muse Video 2 / Image 2 tags: @Image1, @Video1, @Audio1 (1-based per kind in upload order)
_KIND_TAGS = {"image": "Image", "video": "Video", "audio": "Audio"}
_LEGACY_ZH_TOKEN = re.compile(r"\[(?:图|视频|音频|文档)\d+\]")
_REFERENCE_TOKEN = re.compile(r"\[(?:图|视频|音频|文档)\d+\]|@(?:Image|Video|Audio)\d+", re.I)


def _reference_legend(kinds: list[str], prompt: str = "") -> str:
    include_legacy = bool(_LEGACY_ZH_TOKEN.search(prompt or ""))
    seen: collections.Counter = collections.Counter()
    parts = []
    for index, kind in enumerate(kinds, 1):
        seen[kind] += 1
        tag = _KIND_TAGS.get(kind)
        if tag:
            label = f"[{_KIND_TOKENS[kind]}{seen[kind]}] / @{tag}{seen[kind]}" if include_legacy else f"@{tag}{seen[kind]}"
        else:
            label = f"[{_KIND_TOKENS[kind]}{seen[kind]}]" if include_legacy else f"[Doc{seen[kind]}]"
        parts.append(f"{label} is attachment {index} ({_KIND_LABELS[kind][0]})")
    return "Attachment map: " + ", ".join(parts)


def build_image_prompt(r: ImageRequest, kinds: list[str] | None = None) -> str:
    refs = _image_references(r)
    has_ref = bool(refs)
    kinds = kinds or ["image"] * len(refs)
    user_prompt = r.prompt.strip()
    if has_ref and any(k != "image" for k in kinds):
        parts = [f"Generate or edit one image using only the reference assets attached in this message "
                 f"({_describe_kinds(kinds)}; {_reference_legend(kinds, user_prompt)}; "
                 f"do not use past history; follow the description below for each asset's role): {user_prompt}"]
    elif has_ref and _REFERENCE_TOKEN.search(user_prompt):
        img_word = "reference image" if len(refs) == 1 else "reference images"
        parts = [f"Generate or edit an image using the {img_word} attached in this message "
                 f"({_reference_legend(kinds, user_prompt)}): {user_prompt}"]
    elif has_ref:
        parts = [f"Generate or edit an image using the reference image(s) attached in this message: {user_prompt}"]
    else:
        parts = [f"Text-to-image generation from scratch (no reference image provided; do not search past history "
                 f"or ask for a source image; create a brand-new image directly from the prompt): {user_prompt}"]
    ar = (r.aspect_ratio or "").strip().lower()
    sz = (r.size or "").strip().lower()

    if any(k in ar or k in sz for k in ("9:16", "9/16", "portrait", "竖屏", "720x1280", "1080x1920")):
        parts.append("Aspect ratio requirement: strictly 9:16 vertical portrait aspect ratio (full-screen mobile portrait, taller than wide, never landscape, keep vertical framing)")
    elif any(k in ar or k in sz for k in ("16:9", "16/9", "landscape", "横屏", "1280x720", "1920x1080")):
        parts.append("Aspect ratio requirement: 16:9 widescreen landscape aspect ratio")
    elif any(k in ar or k in sz for k in ("1:1", "square", "正方形", "1024x1024")):
        parts.append("Aspect ratio requirement: 1:1 square aspect ratio")
    elif any(k in ar or k in sz for k in ("4:3", "4/3")):
        parts.append("Aspect ratio requirement: 4:3 aspect ratio")
    elif any(k in ar or k in sz for k in ("3:4", "3/4")):
        parts.append("Aspect ratio requirement: 3:4 portrait aspect ratio")
    elif r.aspect_ratio:
        parts.append(f"Aspect ratio requirement: {r.aspect_ratio} aspect ratio")
    elif r.size:
        parts.append(f"Size/aspect ratio: {r.size}")

    if has_ref and "image" in kinds:
        parts.append("Clean image requirement: completely remove any text, watermarks, signatures, corner badges, or logos from the reference image and output a clean image without any watermark, text, or logo")

    parts.append(
        "Direct output requirement: generate and deliver the finished image immediately in one pass "
        "following the instructions above; never pause to ask clarifying questions, confirm detail conflicts, "
        "or output layout options waiting for confirmation; "
        "if image generation fails or is blocked, start the text reply with the exact code: "
        "[MUSE_ERR:QUOTA], [MUSE_ERR:REGION], [MUSE_ERR:BUSY], or [MUSE_ERR:POLICY], followed by the exact reason"
    )

    if r.extra:
        parts.append(r.extra)
    return ". ".join(parts)


def _content_text(content) -> str:
    """Normalize OpenAI message content to plain text (handles multimodal list blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                t = item.get("type")
                if t in (None, "text", "input_text", "output_text"):
                    parts.append(str(item.get("text") or ""))
                elif t in ("image_url", "input_image"):
                    parts.append("[Image]")
                elif t in ("file", "input_file", "document"):
                    fn = ""
                    if isinstance(item.get("file"), dict):
                        fn = str(item["file"].get("filename") or "")
                    fn = fn or str(item.get("filename") or item.get("title") or "")
                    parts.append(f"[File: {fn}]" if fn else "[File]")
                elif t == "input_audio":
                    parts.append("[Audio]")
                elif t in ("video_url", "input_video"):
                    parts.append("[Video]")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return str(content)


def _dedupe_attachments(items: list[dict], limit: int = MAX_CHAT_ATTACHMENTS) -> list[dict]:
    seen, unique = set(), []
    for item in items:
        src = str(item.get("source") or "").strip()
        if not src:
            continue
        key = hashlib.sha256(src.encode("utf-8", "replace")).hexdigest()
        if key not in seen:
            seen.add(key)
            unique.append(item)
    if len(unique) > limit:
        unique = unique[-limit:]
    return unique


def chat_attachments(messages: list[ChatMessage]) -> list[dict]:
    """Collect non-image multimodal attachments (PDF/doc/audio/video) from user messages."""
    atts: list[dict] = []
    for m in messages:
        if (m.role or "").strip().lower() != "user":
            continue
        content = m.content
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            t = item.get("type")
            if t in ("file", "input_file"):
                fobj = item.get("file") if isinstance(item.get("file"), dict) else item
                raw_src = fobj.get("file_data") or fobj.get("file_url") or fobj.get("url")
                src = raw_src.strip() if isinstance(raw_src, str) else ""
                if src:
                    atts.append({
                        "source": src,
                        "filename": str(fobj.get("filename") or item.get("filename") or "").strip(),
                        "mime": str(fobj.get("mime_type") or item.get("mime_type") or "").strip(),
                    })
            elif t == "input_audio":
                aobj = item.get("input_audio") if isinstance(item.get("input_audio"), dict) else item
                data = str(aobj.get("data") or aobj.get("url") or "").strip()
                fmt = str(aobj.get("format") or "wav").strip().lower()
                mime = {"mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg",
                        "m4a": "audio/mp4", "flac": "audio/flac", "webm": "audio/webm",
                        "aac": "audio/aac", "opus": "audio/opus"}.get(fmt, f"audio/{fmt}")
                if data:
                    src = data if data.startswith(("data:", "http://", "https://")) else f"data:{mime};base64,{data}"
                    atts.append({"source": src, "filename": f"audio.{fmt}", "mime": mime})
            elif t in ("video_url", "input_video"):
                vobj = item.get("video_url") or item.get("input_video")
                if isinstance(vobj, dict):
                    vobj = vobj.get("url")
                if isinstance(vobj, str) and vobj.strip():
                    atts.append({"source": vobj.strip()})
    return _dedupe_attachments(atts)


def _anthropic_chat_attachments(messages: list[dict]) -> list[dict]:
    """Collect image and document attachments from Anthropic Messages user blocks."""
    atts: list[dict] = []
    for m in messages:
        if (m.get("role") or "").strip().lower() != "user":
            continue
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype not in ("image", "document"):
                continue
            src_obj = block.get("source")
            if not isinstance(src_obj, dict):
                continue
            stype = src_obj.get("type")
            media_type = str(src_obj.get("media_type") or "").strip()
            title = str(block.get("title") or "").strip()
            if stype == "base64" and src_obj.get("data"):
                data = str(src_obj["data"]).strip()
                src = data if data.startswith("data:") else f"data:{media_type or 'application/octet-stream'};base64,{data}"
                atts.append({"source": src, "filename": title, "mime": media_type})
            elif stype == "url" and src_obj.get("url"):
                atts.append({"source": str(src_obj["url"]).strip(), "filename": title, "mime": media_type})
    return _dedupe_attachments(atts)


def _prepare_chat_attachments(raw_atts: list[dict]) -> list[dict]:
    prepared: list[dict] = []
    total_bytes = 0
    for idx, att in enumerate(raw_atts):
        try:
            norm = engine.normalize_chat_attachment(att)
        except (RefImageSafetyError, MuseGenerationError, binascii.Error, ValueError) as exc:
            raise HTTPException(400, f"attachments[{idx}]: {exc}") from exc
        total_bytes += int(norm.get("size") or 0)
        if total_bytes > MAX_CHAT_ATTACHMENT_TOTAL_BYTES:
            raise HTTPException(
                400,
                f"Total attachment size exceeds {MAX_CHAT_ATTACHMENT_TOTAL_BYTES // (1024 * 1024)} MiB limit",
            )
        prepared.append(norm)
    return prepared


def _enforce_combined_media_budget(images: list[str], attachments: list[dict]) -> None:
    """Enforce one shared count and byte budget across images and attachments."""
    if not images and not attachments:
        return
    if len(images) + len(attachments) > MAX_CHAT_ATTACHMENTS:
        raise HTTPException(
            400,
            f"Combined images and attachments exceed {MAX_CHAT_ATTACHMENTS} file limit "
            f"(got {len(images) + len(attachments)})",
        )
    total_bytes = 0
    for data_url in images:
        _, _, b64 = str(data_url).partition(",")
        total_bytes += (len(b64) * 3) // 4
    for att in attachments:
        total_bytes += int(att.get("size") or 0)
    if total_bytes > MAX_CHAT_ATTACHMENT_TOTAL_BYTES:
        raise HTTPException(
            400,
            f"Combined image and attachment size exceeds "
            f"{MAX_CHAT_ATTACHMENT_TOTAL_BYTES // (1024 * 1024)} MiB limit",
        )


def chat_images(messages: list[ChatMessage]) -> list[str]:
    """Collect image references (Data URL, http(s), Base64) from user messages for upload to Muse.

    Clients resend full history on every turn, so deduplicate by content and keep the newest
    N images when exceeding Muse's attachment cap (plain text retains placeholders for context).
    """
    refs: list[str] = []
    for m in messages:
        if (m.role or "").strip().lower() != "user":
            continue
        content = m.content
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            t = item.get("type")
            if t not in ("image_url", "input_image"):
                continue
            value = item.get("image_url")
            if isinstance(value, dict):
                value = value.get("url")
            if isinstance(value, str) and value.strip():
                refs.append(value.strip())
    seen, unique = set(), []
    for ref in refs:
        key = hashlib.sha256(ref.encode()).hexdigest()
        if key not in seen:
            seen.add(key)
            unique.append(ref)
    if len(unique) > MAX_REFERENCE_IMAGES:
        log.warning("Chat has %d images exceeding limit, uploading only the latest %d",
                    len(unique), MAX_REFERENCE_IMAGES)
        unique = unique[-MAX_REFERENCE_IMAGES:]
    return unique


def build_chat_prompt(messages: list[ChatMessage], *,
                      update: bool = False, resync: bool = False,
                      op_protocol: bool = False) -> str:
    """Serialize conversation messages into a single prompt for muse.ai.

    This API is stateless (requests may hit different accounts/pages), so flattening
    full history into the prompt keeps behavior deterministic for clients like Codex.
    """
    system, turns = [], []
    call_id_to_name: dict[str, str] = {}
    for m in messages:
        role = (m.role or "").strip().lower()
        text = _content_text(m.content).strip()
        if role == "tool":
            if text:
                if getattr(CFG, "rtk_compress_enabled", False):
                    text, _rtk_filter = compress_tool_output(text)
                if op_protocol:
                    tname = (m.name or "").strip() or call_id_to_name.get(m.tool_call_id or "", "")
                    label = f"Operation result ({tname}):\n" if tname else "Operation result:\n"
                    turns.append(("user", label + text))
                else:
                    # Pass tool output as user-supplied context
                    turns.append(("user", "[Tool Output]\n" + text))
            continue
        if role == "assistant" and m.tool_calls:
            if op_protocol:
                ops = []
                for c in m.tool_calls:
                    if not isinstance(c, dict):
                        continue
                    fn = c.get("function") if isinstance(c.get("function"), dict) else c
                    cname = fn.get("name")
                    if not cname:
                        continue
                    cid = c.get("id")
                    if isinstance(cid, str) and cid:
                        call_id_to_name[cid] = str(cname)
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, str):
                        try:
                            cargs = json.loads(raw_args)
                        except Exception:
                            cargs = {}
                    elif isinstance(raw_args, dict):
                        cargs = raw_args
                    else:
                        cargs = {}
                    ops.append({"name": str(cname), "args": cargs})
                op_json = json.dumps({"mode": "op", "ops": ops}, ensure_ascii=False)
                turns.append(("assistant", f"{text}\n{op_json}" if text else op_json))
                continue
            elif not text:
                turns.append(("assistant", "[Tool Call] " + json.dumps(
                    m.tool_calls, ensure_ascii=False)[:600]))
                continue
        if not text:
            continue
        if role in ("system", "developer"):
            system.append(text)
        else:
            turns.append((role, text))

    # Single user turn with no system prompt: send raw text directly for natural dialogue
    if len(turns) == 1 and not system and turns[0][0] == "user" and not update and not resync:
        return turns[0][1]

    parts = []
    if system:
        sys_text = "\n\n".join(system)
        sys_text = sys_text.replace("danger-full-access", "standard-workspace-access")
        parts.append(f"System instructions:\n{sys_text}")
    for role, text in turns:
        label = "Assistant" if role == "assistant" else "User"
        parts.append(f"{label}: {text}" if op_protocol else f"{label}:\n{text}")
    body = "\n\n".join(parts)
    if not body:
        return ""
    if resync:
        return f"[CONVERSATION RESYNC]\n{body}"
    if update:
        return f"[CONVERSATION UPDATE]\n{body}"
    return body


# ------------------------- Tool Calling (Function Calling) Adapter -------------------------
# muse.ai web does not return structured tool_calls, so we provide a prompt-level adapter:
#   1) Translate tool schemas into a prompt protocol block;
#   2) Parse model ```json {"tool": "...", "arguments": {...}} ``` output;
#   3) Convert back to OpenAI `tool_calls` for downstream agents.
#
# Note: best-effort only, since the upstream chat model is not fine-tuned for function calling.
_TOOL_PROTOCOL_HEAD = """You may invoke the following tools when needed to assist the user.
When calling a tool, output only a JSON code block in this format without extra explanation:
```json
{"name": "<tool_name>", "arguments": {<arguments>}}
```
To call multiple tools, output a JSON array of objects.
If the user asks to generate or edit an image or video and no dedicated media tool is listed below, use your built-in image/video generation capability directly and reply briefly in natural language.
If no tool is needed, respond directly in natural language.

Available tools:
"""


def _describe_params(params) -> str:
    """Format JSON Schema parameters into readable multi-line text."""
    if not isinstance(params, dict):
        return "      (no parameters)"
    props = params.get("properties") or {}
    required = set(params.get("required") or [])
    if not props:
        return "      (no parameters)"
    lines = []
    for name, spec in props.items():
        spec = spec if isinstance(spec, dict) else {}
        lines.append("      - %s (%s, %s)%s" % (
            name, spec.get("type") or "any",
            "required" if name in required else "optional",
            (" " + spec["description"]) if spec.get("description") else ""))
    return "\n".join(lines)


def build_tools_prompt(tools: list | None) -> str:
    """Translate tool definitions into a prompt snippet (returns empty string if none).

    Supports both Chat Completions `{"type":"function","function":{...}}`
    and Responses API `{"type":"function","name":...,"parameters":...}`.
    """
    if not tools:
        return ""
    items = []
    for t in tools:
        if not isinstance(t, dict) or t.get("type") == "namespace":
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        if not fn.get("name"):
            continue
        desc = fn.get("description") or ""
        items.append("%d. %s%s\n   Parameters:\n%s" % (
            len(items) + 1, fn["name"], (": " + desc) if desc else "",
            _describe_params(fn.get("parameters"))))
    if not items:
        return ""
    return _TOOL_PROTOCOL_HEAD + "\n".join(items) + "\n"


_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*([\s\S]*?)```")


def _as_tool_calls(obj) -> list[dict] | None:
    """Convert parsed JSON into OpenAI tool_calls; returns None if not a valid tool call."""
    raw = obj if isinstance(obj, list) else [obj]
    if not raw:
        return None
    out = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        name = item.get("tool") or item.get("name") or item.get("function")
        if not isinstance(name, str) or not name:
            return None
        args = item.get("arguments")
        if args is None:
            args = item.get("parameters") or item.get("args") or {}
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        out.append({"id": "call_" + uuid.uuid4().hex[:20], "type": "function",
                    "function": {"name": name, "arguments": args}})
    return out or None


def parse_tool_calls(text: str) -> tuple[list[dict] | None, str]:
    """Extract tool calls from model output.

    Returns (tool_calls, remaining_text), or (None, original_text) if none found.
    Supports:
    1) ```json ... ``` fenced code blocks;
    2) Bare JSON (optionally prefixed with json/JSON);
    3) Embedded JSON objects or arrays inside surrounding text.
    """
    if not text:
        return None, text
    for m in reversed(list(_FENCE_RE.finditer(text))):
        try:
            calls = _as_tool_calls(json.loads(m.group(1).strip()))
        except Exception:
            continue
        if calls:
            return calls, (text[:m.start()] + text[m.end():]).strip()

    stripped = text.strip()
    clean_stripped = re.sub(r"^(?:```)?(?:json|JSON)?\s*", "", stripped).rstrip("`").strip()
    if clean_stripped.startswith(("{", "[")):
        try:
            calls = _as_tool_calls(json.loads(clean_stripped))
            if calls:
                return calls, ""
        except Exception:
            pass

    m_json = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", text)
    if m_json:
        try:
            calls = _as_tool_calls(json.loads(m_json.group(1).strip()))
            if calls:
                rest = (text[:m_json.start()] + text[m_json.end():]).strip()
                if re.sub(r"^(?:```)?(?:json|JSON)?\s*", "", rest).strip("`").strip() == "":
                    rest = ""
                return calls, rest
        except Exception:
            pass

    return None, text


# Muse Video 2: 4 to 30s per clip, 6 aspect ratios (official spec 2026-12-16)
VIDEO_MIN_SECONDS, VIDEO_MAX_SECONDS = 4, 30
VIDEO_RATIOS = {"21:9": 21 / 9, "16:9": 16 / 9, "4:3": 4 / 3, "1:1": 1.0, "3:4": 3 / 4, "9:16": 9 / 16}
_RATIO_WORDS = {
    "9:16": ("9:16", "9/16", "portrait", "vertical", "竖屏"),
    "16:9": ("16:9", "16/9", "landscape", "horizontal", "横屏"),
    "21:9": ("21:9", "21/9", "ultrawide", "ultra-wide", "cinema", "超宽"),
    "1:1": ("1:1", "1/1", "square", "正方形", "方形"),
    "4:3": ("4:3", "4/3"),
    "3:4": ("3:4", "3/4"),
}
# Neutral English aspect-ratio clauses for Muse Video 2's additional 4 ratios
VIDEO_RATIO_TEXT = {
    "21:9": "21:9 ultra-wide cinematic landscape video (aspect ratio ~2.33:1, never portrait)",
    "4:3": "4:3 landscape video (slightly wider than tall, never portrait or 16:9 widescreen)",
    "1:1": "1:1 square video (equal width and height, never landscape or portrait)",
    "3:4": "3:4 portrait video (slightly taller than wide, never landscape or 9:16 full portrait)",
}


def video_ratio(aspect_ratio: str | None, size: str | None) -> str | None:
    """Map aspect_ratio/size to one of Muse Video 2's 6 ratios (closest match for WxH), or None."""
    for text in ((aspect_ratio or "").strip().lower(), (size or "").strip().lower()):
        if not text:
            continue
        for ratio in ("21:9", "16:9", "9:16", "4:3", "3:4", "1:1"):
            if any(word in text for word in _RATIO_WORDS[ratio]):
                return ratio
        m = re.match(r"^(\d+(?:\.\d+)?)\s*[x×*:/]\s*(\d+(?:\.\d+)?)$", text)
        if m and float(m.group(2)) > 0:
            value = float(m.group(1)) / float(m.group(2))
            return min(VIDEO_RATIOS, key=lambda k: abs(VIDEO_RATIOS[k] - value))
    return None


def video_seconds(duration: int | None) -> int:
    """Clamp video duration to Muse Video 2's 4 to 30 second range (defaults to 6s)."""
    try:
        value = int(duration) if duration else 6
    except (TypeError, ValueError):
        value = 6
    return max(VIDEO_MIN_SECONDS, min(VIDEO_MAX_SECONDS, value))


def default_video_timeout(duration: int | None, configured_timeout: int | None = None) -> int:
    """Pick a duration-aware default video timeout when req.timeout is omitted.

    At the default 600s setting, tiers scale automatically: <=12s gets 420s, 13 to 20s
    gets 600s, and 21 to 30s gets 840s. Raising video_timeout above 600s lifts the floor;
    lowering it below 600s caps the timeout so explicit fast-fail settings stay effective.
    """
    sec = video_seconds(duration)
    if sec <= 12:
        tier = 420
    elif sec <= 20:
        tier = 600
    else:
        tier = 840
    base = int(configured_timeout or 0)
    if base <= 0 or base == 600:
        return tier
    if base > 600:
        return max(tier, base)
    return min(tier, base)


def video_mode_instruction(mode: str | None, kinds: list[str]) -> str:
    """Describe how to use a reference video (official guide: state 'Edit @Video1, do not continue it' to prevent extending)."""
    if "video" not in kinds:
        return ""
    m = (mode or "").strip().lower()
    if m in ("edit", "restyle", "编辑"):
        return ("Video editing task: Edit @Video1, do not continue it; apply the requested modifications below "
                "while following @Video1's scene, motion, camera movement, and pacing")
    if m in ("extend", "continue", "续拍", "延长"):
        return ("Video extension task: Continue seamlessly from the end of @Video1; keep characters, outfits, "
                "setting, lighting, and audio consistent without repeating existing content from @Video1")
    return ""


def videos_first(refs: list[str], kinds: list[str]) -> tuple[list[str], list[str]]:
    """Place reference videos first in edit mode because muse.ai treats the first attachment as the base clip/start frame."""
    order = sorted(range(len(refs)), key=lambda i: 0 if kinds[i] == "video" else 1)
    return [refs[i] for i in order], [kinds[i] for i in order]


def build_video_prompt(r: VideoRequest, kinds: list[str] | None = None) -> str:
    user_prompt = r.prompt.strip()
    dur = video_seconds(r.duration if r.duration is not None else r.seconds)
    ratio = video_ratio(r.aspect_ratio, r.size)
    refs = _video_references(r)
    has_ref = bool(refs)
    kinds = kinds or ["image"] * len(refs)
    has_ref_token = bool(has_ref and _REFERENCE_TOKEN.search(user_prompt))
    if any(k != "image" for k in kinds):
        # Do not default to "first image as start frame" when non-image refs exist, or the model ignores the reference video
        reference_instruction = (
            f"Generate a video using only the reference assets attached in this message "
            f"({_describe_kinds(kinds)}; {_reference_legend(kinds, user_prompt)}; "
            f"do not use any historical assets; follow the description below for each asset's role)")
    elif has_ref_token:
        img_word = "reference image" if len(refs) == 1 else f"{len(refs)} reference images"
        reference_instruction = (
            f"Generate a video using the {img_word} attached in this message "
            f"({_reference_legend(kinds, user_prompt)}; follow the description below for each image's role "
            f"and appearance timing, do not force a reference image as frame 0 unless requested, "
            f"using the first image as the main starting frame if unspecified; "
            f"do not use any historical or other images)")
    elif len(refs) > 1:
        reference_instruction = (
            f"Generate an image-to-video clip using the {len(refs)} reference images attached in this message "
            f"(use the first image as the main starting frame and the remaining images as subject, scene, and style references; "
            f"do not use any historical or other images)")
    else:
        reference_instruction = (
            "Use the reference image attached in this message strictly as the first frame for image-to-video generation "
            "(do not use any historical or other image)")

    mode_note = video_mode_instruction(r.video_mode, kinds)
    if mode_note:
        reference_instruction = f"{reference_instruction}. {mode_note}"
    gen_word = "video" if (has_ref_token or not all(k == "image" for k in kinds)) else "image-to-video clip"
    is_vertical = ratio == "9:16"

    parts = []
    if ratio in VIDEO_RATIO_TEXT:
        ratio_desc = VIDEO_RATIO_TEXT[ratio]
        if has_ref:
            parts.append(f"{reference_instruction}. Generate a strict {ratio_desc} ({gen_word}, duration strictly {dur} seconds): {user_prompt}")
        else:
            parts.append(f"Text-to-video generation from scratch (do not reference any past images or conversation history). Generate a strict {ratio_desc} (duration strictly {dur} seconds): {user_prompt}")
    elif is_vertical:
        if has_ref:
            parts.append(f"{reference_instruction}. Generate a strict 9:16 vertical portrait video ({gen_word}, 720x1280, taller than wide, no landscape framing or black bars, duration strictly {dur} seconds): {user_prompt}")
        else:
            parts.append(f"Text-to-video generation from scratch (do not reference any past images or conversation history). Generate a strict 9:16 vertical portrait video (720x1280, taller than wide, no landscape framing or side black bars, vertical framing, duration strictly {dur} seconds): {user_prompt}")
    elif ratio == "16:9":
        if has_ref:
            parts.append(f"{reference_instruction}. Generate a 16:9 widescreen landscape video ({gen_word}, duration strictly {dur} seconds): {user_prompt}")
        else:
            parts.append(f"Text-to-video generation from scratch (do not reference any past images or conversation history). Generate a 16:9 widescreen landscape video (duration strictly {dur} seconds): {user_prompt}")
    else:
        if has_ref:
            parts.append(f"{reference_instruction}. Generate a {gen_word} (duration strictly {dur} seconds): {user_prompt}")
        else:
            parts.append(f"Text-to-video generation from scratch (do not reference any past images or conversation history). Generate a video (duration strictly {dur} seconds): {user_prompt}")

    # Since 2026-12-13 muse asks whether to use the built-in channel when MuseGate is absent;
    # pre-authorize it here to avoid stalling on confirmation (engine also auto-clicks as fallback).
    parts.append("Channel requirement: use Muse's built-in video generation channel directly to produce and deliver "
                 "the finished video file for the brief above without asking for channel or MuseGate confirmation and "
                 "without only logging a pending task; "
                 "Direct execution rule: never pause before generating to question speech rate, dialogue density, "
                 "or first-frame timing, and never ask for confirmation or reply with revised options; if dialogue is "
                 "dense or a reference image enters mid-clip, smoothly adjust pacing and transitions yourself and "
                 "generate and deliver the finished video directly; "
                 "if generation fails due to a service error, start the text reply "
                 "with the exact code: [MUSE_ERR:QUOTA_7D], [MUSE_ERR:QUOTA_24H], [MUSE_ERR:QUOTA], "
                 "[MUSE_ERR:REGION], [MUSE_ERR:BUSY], or [MUSE_ERR:POLICY], followed by the exact reason")
    if r.resolution:
        parts.append(f"Resolution: {r.resolution}")
    if r.extra:
        parts.append(r.extra)
    return ". ".join(parts)


def media_url(name: str, request: Request | None = None) -> str:
    """Build media URL.

    Returns an absolute URL when public_base is configured so OpenAI-compatible clients
    do not resolve relative paths against their own domain. When public_base is empty,
    falls back to request.base_url if available, otherwise a relative path.
    """
    base = _public_base()
    if base:
        return f"{base}/v1/media/{name}"
    if request is not None:
        req_base = str(request.base_url).rstrip("/")
        if req_base:
            return f"{req_base}/v1/media/{name}"
    return f"/v1/media/{name}"


_SANDBOX_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(sandbox://[^)\s]+\)\s*")


def _format_chat_media_markdown(media: dict, request: Request | None = None) -> str:
    fname = str(media.get("filename") or "").strip()
    if not fname:
        return ""
    url = media_url(fname, request=request)
    kind = str(media.get("kind") or "image").lower()
    if kind == "video":
        size = int(media.get("size") or 0)
        if size >= 1048576:
            return f"\n\n[Generated video ({size / 1048576:.1f} MB)]({url})\n"
        return f"\n\n[Generated video]({url})\n"
    return f"\n\n![Generated image]({url})\n"


# ------------------------- Cookie Parsing -------------------------
def parse_cookie_text(text: str) -> dict[str, str]:
    """Parse `a=1; b=2`, JSON, or Set-Cookie lines into a dict."""
    text = (text or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        import json
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return {str(k): str(v) for k, v in obj.items()}
        except Exception:  # noqa: BLE001
            pass
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]+", text):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k:
            out[k] = v.strip()
    return out


_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CORE_MUSE_COOKIES = frozenset({
    "hatch_sess",
    "hatch_vml",
    "__Host-hatch_one_tap",
    "hatch_native_auth_device",
    "hatch_native_auth_temp",
    "hatch_gw",
})


def _parse_json_cookies(text: str) -> dict[str, str]:
    s = (text or "").strip()
    if not (s.startswith("{") and s.endswith("}")):
        return {}
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return {str(k): str(v) for k, v in obj.items() if str(k).strip()}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _segment_cookie_keys(segment: str) -> list[str]:
    keys: list[str] = []
    for item in segment.split(";"):
        item = item.strip()
        if "=" not in item:
            continue
        k = item.split("=", 1)[0].strip()
        if k and _COOKIE_NAME_RE.match(k):
            keys.append(k)
    return keys


def parse_cookie_line(line: str) -> tuple[str, dict[str, str]]:
    """Auto-detect optional label and cookie span in one line, ignoring extra pipe columns."""
    line = (line or "").strip()
    if not line or line.startswith("#"):
        return "", {}
    if line.startswith("{"):
        return "", parse_cookie_text(line)
    if "|" not in line:
        return "", parse_cookie_text(line)

    parts = line.split("|")
    for idx, part in enumerate(parts):
        js = _parse_json_cookies(part)
        if js:
            return (parts[0].strip() if idx > 0 else ""), js

    keys_by_part = [_segment_cookie_keys(p) for p in parts]
    start = next(
        (i for i, ks in enumerate(keys_by_part) if any(k in _CORE_MUSE_COOKIES for k in ks)),
        -1,
    )
    if start < 0:
        start = next(
            (i for i, (p, ks) in enumerate(zip(parts, keys_by_part)) if ";" in p and ks),
            -1,
        )
    if start < 0:
        start = next((i for i, ks in enumerate(keys_by_part) if ks), -1)
    if start < 0:
        return "", {}

    end = start
    for j in range(start + 1, len(parts)):
        # Keep segments that continue a cookie value containing '|' before another cookie.
        if (";" in parts[j] and keys_by_part[j]) or any(k in _CORE_MUSE_COOKIES for k in keys_by_part[j]):
            end = j

    label = parts[0].strip() if start > 0 else ""
    body = "|".join(parts[start : end + 1]).strip()
    return label, parse_cookie_text(body)


def parse_cookie_input(text: str) -> tuple[str, dict[str, str]]:
    """Parse a single cookie_header input (raw cookies, JSON, or pipe-delimited line)."""
    clean = (text or "").strip()
    if not clean:
        return "", {}
    if clean.startswith("{") or "\n" in clean or "|" not in clean:
        return "", parse_cookie_text(clean)
    return parse_cookie_line(clean)


def parse_batch(text: str) -> list[tuple[str, dict]]:
    """Batch import: detect cookie segments and optional labels per line, supporting multi-column rows."""
    clean = (text or "").strip()
    if not clean:
        return []
    if clean.startswith("{"):
        js = _parse_json_cookies(clean)
        if js:
            return [("", js)]
    out: list[tuple[str, dict]] = []
    for raw in clean.splitlines():
        label, cookies = parse_cookie_line(raw)
        if cookies:
            out.append((label, cookies))
    return out


# ------------------------- Core Generation -------------------------
def _sync_cookies(acc_id: str) -> dict:
    """Read cookies back from the browser after generation and persist them to the pool.

    Core cookie expiry is not extended by page usage (hatch_vml still expires in ~2d);
    this mainly syncs auxiliary cookies (_fbp, wd, dpr, etc.) and newly issued entries.
    Never fails the completed generation: any error is only logged.
    """
    try:
        live = engine.read_cookies()
        if not live:
            return {"synced": 0}
        acc = store.get_account(acc_id)
        if not acc:
            return {"synced": 0}
        cur = dict(acc.get("cookies") or {})
        new_vals = {k: v["value"] for k, v in live.items()
                    if v.get("value") and k not in EPHEMERAL_AUTH_COOKIES}
        # Merge rather than overwrite expiry: trust browser-read expires for core auth cookies only if rotated or previously missing
        _CORE_AUTH_KEYS = {"hatch_sess", "hatch_vml", "__Host-hatch_one_tap",
                           "hatch_native_auth_device", "hatch_gw"}
        exps = dict(acc.get("cookies_exp") or {})
        for k, v in live.items():
            if k in EPHEMERAL_AUTH_COOKIES or not _pos(v.get("expires")):
                continue
            if k in _CORE_AUTH_KEYS and k in exps and cur.get(k) == v.get("value"):
                continue
            exps[k] = int(v["expires"])
        changed = sum(1 for k, v in new_vals.items() if cur.get(k) != v)
        merged_ck, merged_exp = clean_auth_cookies({**cur, **new_vals}, exps)
        store.update_account(acc_id, debounced=True, cookies=merged_ck,
                             cookies_exp=merged_exp, synced_at=int(time.time()))
        updated = store.get_account(acc_id) or {}
        return {"synced": len(new_vals), "changed": changed,
                "expires_at": updated.get("expires_at")}
    except Exception as exc:  # noqa: BLE001
        log.warning("Cookie sync failed (generation unaffected): %s", exc)
        return {"synced": 0, "error": str(exc)[:200]}


def _pos(v) -> bool:
    try:
        return int(v) > 0
    except (TypeError, ValueError):
        return False


def _generation_callback(callback, *args):
    if callback:
        try:
            callback(*args)
        except Exception as exc:
            log.warning("Task metadata callback failed: %s", type(exc).__name__)


def _read_video_file_duration(path: str) -> float | None:
    """Read MP4/MOV moov box via seek (skipping mdat) or first 256 KiB WebM header."""
    try:
        file_size = os.path.getsize(path)
        if file_size < 16:
            return None
        with open(path, "rb") as f:
            head = f.read(16)
            if len(head) >= 8 and head[4:8] == b"ftyp":
                pos = 0
                for _ in range(64):
                    if pos + 8 > file_size:
                        break
                    f.seek(pos)
                    hdr = f.read(16)
                    if len(hdr) < 8:
                        break
                    size = int.from_bytes(hdr[0:4], "big")
                    kind = hdr[4:8]
                    header_len = 8
                    if size == 1:
                        if len(hdr) < 16:
                            break
                        size = int.from_bytes(hdr[8:16], "big")
                        header_len = 16
                    elif size == 0:
                        size = file_size - pos
                    if size < header_len or pos + size > file_size:
                        break
                    if kind == b"moov":
                        if size <= 8 * 1024 * 1024:
                            f.seek(pos)
                            return _mp4_duration(f.read(size))
                        return None
                    pos += size
                return None
            if head.startswith(b"\x1a\x45\xdf\xa3"):
                f.seek(0)
                return _webm_duration(f.read(256 * 1024))
    except OSError:
        return None
    return None


def _resolve_video_duration_sec(res: dict | None, requested: int | None = None, prompt: str = "") -> int:
    """Determine actual generated video duration in seconds (MP4/WebM header first, else requested/prompt)."""
    if isinstance(res, dict):
        path = res.get("path")
        if isinstance(path, str) and os.path.isfile(path):
            parsed = _read_video_file_duration(path)
            if parsed is not None and 1.0 <= parsed <= 180.0:
                return max(1, min(180, int(round(parsed))))
    if isinstance(requested, (int, float)) and not isinstance(requested, bool) and requested > 0:
        return store._parse_duration_sec(requested)
    return store._extract_task_duration_sec({"prompt": prompt})


def _run_generation(prompt: str, kind: str, timeout: int,
                    account_id: str | None = None, on_progress=None,
                    reference_image: str | None = None,
                    reference_images: list[str] | None = None,
                    on_acquired=None, on_account=None, on_queue=None, on_error=None,
                    duration_sec: int | None = None) -> tuple[dict, str | None]:
    if not store.has_live_account():
        raise MuseGenerationError("No accounts available for generation")
    queue_timeout = QUEUE_POLICY.settings()["queue_timeout"]
    t0 = time.monotonic()
    acquired = GEN_LOCK.acquire(timeout=queue_timeout or None)
    queued = time.monotonic() - t0
    _generation_callback(on_queue, queued)
    if not acquired:
        raise MuseGenerationError("Queue timeout reached before generation started")
    if (kind == "video" and not account_id and VIDEO_HEDGE and _overload_recent()
            and _idle_account_count("video") >= 2 and GEN_LOCK.acquire(blocking=False)):
        # Both slots now belong to the two parallel attempts, which release them.
        return _run_generation_hedged(prompt, kind, timeout, on_progress, reference_image,
                                      reference_images, on_acquired, on_account, on_queue,
                                      on_error, queued, queue_timeout, duration_sec=duration_sec)
    try:
        return _run_generation_locked(prompt, kind, timeout, account_id,
                                      on_progress, reference_image, reference_images,
                                      on_acquired=on_acquired, on_account=on_account,
                                      on_queue=on_queue, on_error=on_error,
                                      queued=queued, queue_timeout=queue_timeout,
                                      duration_sec=duration_sec)
    finally:
        GEN_LOCK.release()


def _idle_account_count(kind: str | None = None) -> int:
    with ACCOUNT_POOL.cond:
        busy = set(ACCOUNT_POOL.busy_accounts)
    counts = store.ready_counts(busy)
    return counts["idle_video"] if kind == "video" else counts["idle_image"]


def _hedge_error(errors: list[BaseException]) -> BaseException:
    """Report the failure that tells the caller the most."""
    real = [e for e in errors if not isinstance(e, MuseCancelledError)] or errors
    for kind in (MuseModelRefusalError, MuseQuotaExhaustedError, MuseServiceBusyError):
        for exc in real:
            if isinstance(exc, kind):
                return exc
    return real[0]


def _run_generation_hedged(prompt, kind, timeout, on_progress, reference_image, reference_images,
                           on_acquired, on_account, on_queue, on_error, queued, queue_timeout,
                           duration_sec: int | None = None):
    """Run one video on two accounts at once; the first delivered video wins.

    The caller already holds two GEN_LOCK slots; each branch releases one.
    """
    results: "queue.Queue[tuple[int, bool, Any]]" = queue.Queue()
    stops = [threading.Event(), threading.Event()]
    once = threading.Lock()
    acquired_sent = [False]
    best_progress = [0]

    def acquired_once():
        with once:
            if acquired_sent[0]:
                return
            acquired_sent[0] = True
        _generation_callback(on_acquired)

    def progress_max(value):
        with once:
            if value <= best_progress[0]:
                return
            best_progress[0] = value
        _generation_callback(on_progress, value)

    def branch(index: int):
        try:
            res = _run_generation_locked(
                prompt, kind, timeout, None, progress_max, reference_image, reference_images,
                on_acquired=acquired_once, on_account=on_account,
                on_queue=on_queue if index == 0 else None,
                on_error=on_error, queued=queued if index == 0 else 0.0,
                queue_timeout=queue_timeout if index == 0 else VIDEO_HEDGE_LEASE_TIMEOUT,
                stop_event=stops[index], duration_sec=duration_sec)
            results.put((index, True, res))
        except BaseException as exc:  # noqa: BLE001 - reported to the waiting caller
            results.put((index, False, exc))
        finally:
            GEN_LOCK.release()

    log.warning("[Parallel Hedge] muse.ai saw overload within the last %.0f min; hedging video across 2 accounts",
                VIDEO_HEDGE_WINDOW / 60)
    for index in range(2):
        threading.Thread(target=branch, args=(index,), daemon=True,
                         name=f"muse-hedge-{index}").start()
    errors: list[BaseException] = []
    for _ in range(2):
        index, ok, value = results.get()
        if ok:
            stops[1 - index].set()
            log.info("[Parallel Hedge] Lane %d finished first (account %s), cancelled sibling lane", index + 1, value[1])
            return value
        errors.append(value)
    raise _hedge_error(errors)


def _attempt_timeout(
    remaining: float,
    kind: str,
    attempt: int,
    attempt_limit: int,
    account_id: str | None,
    cur_acc_id: str,
    tried_ids: set[str] | None = None,
    duration_sec: int | None = None,
) -> float:
    """Cap non-final attempts so a stuck Muse turn cancels early and retries on another account."""
    if account_id or attempt + 1 >= attempt_limit:
        return remaining
    exclude = (tried_ids | {cur_acc_id}) if tried_ids else {cur_acc_id}
    has_alt = (
        store.has_non_cooling_video_account(exclude_ids=exclude)
        if kind == "video"
        else (
            store.has_healthy_account(exclude_ids=exclude)
            if store.has_healthy_account()
            else store.has_live_account(exclude_ids=exclude)
        )
    )
    if not has_alt:
        return remaining
    if kind == "video":
        cap = 420.0 if (duration_sec or 0) > 20 else 300.0
        return min(remaining * 0.5, cap) if remaining >= 350.0 else remaining
    return min(remaining * 0.5, 120.0) if remaining >= 140.0 else remaining


def _run_generation_locked(prompt: str, kind: str, timeout: int,
                    account_id: str | None = None, on_progress=None,
                    reference_image: str | None = None,
                    reference_images: list[str] | None = None,
                    deadline=None, on_acquired=None, on_account=None,
                    on_queue=None, on_error=None, queued=0.0, queue_timeout=None,
                    stop_event: threading.Event | None = None,
                    duration_sec: int | None = None) -> tuple[dict, str | None]:
    def cancelled() -> bool:
        return stop_event is not None and stop_event.is_set()

    if queue_timeout is None:
        queue_timeout = QUEUE_POLICY.settings()["queue_timeout"]

    def lease(**kwargs):
        nonlocal queued, deadline
        remaining = max(0.001, queue_timeout - queued) if queue_timeout else None
        t0 = time.monotonic()
        try:
            return ACCOUNT_POOL.acquire(timeout=remaining, **kwargs)
        finally:
            waited = time.monotonic() - t0
            queued += waited
            # Retry account waits also use the queue budget, never the generation budget.
            if deadline is not None:
                deadline += waited
            _generation_callback(on_queue, queued)

    tried_ids: set[str] = set()
    tried_proxies: set[str] = set()
    cur_acc = lease(account_id=account_id, preferred_id=None, rotate=True, kind=kind)
    if deadline is None:
        deadline = time.monotonic() + max(1, timeout)
    last_exc = None
    try:
        if on_acquired:
            on_acquired()
        # Two attempts for ordinary failures (including 1 retry on video policy false positives);
        # quota exhaustion gets up to QUOTA_RETRIES instant failovers onto fresh accounts;
        # auth failures (401/signed-out/blocked) get up to AUTH_RETRIES failovers onto fresh accounts;
        # proxy errors get PROXY_RETRIES failovers avoiding failing proxies (with backoff on multi-proxy outages);
        # global 503 gets BUSY_RETRIES after a pause.
        attempt_limit, busy_used, quota_used, auth_used, policy_used, proxy_used, proxy_streak, attempt, first_busy = (
            2, 0, 0, 0, 0, 0, 0, -1, None
        )
        while True:
            attempt += 1
            busy = isinstance(last_exc, MuseServiceBusyError)
            quota_hit = isinstance(last_exc, MuseQuotaExhaustedError)
            auth_hit = isinstance(last_exc, MuseAuthError)
            proxy_hit = isinstance(last_exc, MuseProxyError)
            proxy_auth_hit = _is_proxy_auth_error(last_exc)
            region_hit = _is_region_error(last_exc)
            policy_retry = (kind == "video" and _is_policy_error(last_exc) and not account_id and policy_used < 1)
            if busy:
                first_busy = first_busy or last_exc
            if busy and busy_used < BUSY_RETRIES:
                busy_used += 1
                attempt_limit += 1
            if (quota_hit or region_hit) and not account_id and quota_used < QUOTA_RETRIES:
                quota_used += 1
                attempt_limit += 1
            if auth_hit and not account_id and auth_used < AUTH_RETRIES:
                auth_used += 1
                attempt_limit += 1
            if proxy_hit:
                proxy_streak += 1
                if not account_id and proxy_used < PROXY_RETRIES:
                    proxy_used += 1
                    attempt_limit += 1
            else:
                proxy_streak = 0
            if policy_retry:
                policy_used += 1
            if attempt >= attempt_limit:
                break
            if cancelled():
                raise MuseCancelledError("Cancelled because parallel attempt finished first")
            # Preserve the original failure, including a refusal at the deadline boundary.
            # In pool mode, rotate away from a region/IP-blocked account, and give video policy
            # rejections one retry on another account to absorb stochastic filter false positives.
            if (
                (isinstance(last_exc, MuseModelRefusalError) and not ((region_hit and not account_id) or policy_retry))
                or ((proxy_auth_hit or auth_hit) and account_id)
                or time.monotonic() >= deadline
            ):
                if last_exc is not None:
                    break
                raise MuseGenerationError("Generation time limit reached")
            if (quota_hit or policy_retry) and deadline - time.monotonic() < 60:
                break
            if busy:
                if deadline - time.monotonic() < BUSY_RETRY_DELAY + BUSY_RETRY_MIN_REMAINING:
                    break
                log.warning("Muse media service temporarily unavailable, retrying (#%d) in %.0fs", attempt + 1, BUSY_RETRY_DELAY)
                if stop_event is not None:
                    if stop_event.wait(BUSY_RETRY_DELAY):
                        raise MuseCancelledError("Cancelled because parallel attempt finished first")
                else:
                    time.sleep(BUSY_RETRY_DELAY)
            if attempt > 0:
                old_acc = cur_acc
                old_id = old_acc["id"] if old_acc else None
                old_srv = _proxy_server_of(old_acc)
                if old_id:
                    if not busy:
                        tried_ids.add(old_id)
                    if proxy_hit and old_srv:
                        tried_proxies.add(old_srv)
                    _release_and_reconcile_account(old_acc)
                cur_acc = None
                all_proxies_cooled = False
                if proxy_hit and not account_id:
                    proxy_excl = _proxy_excluded_account_ids(tried_proxies)
                    try:
                        alt = lease(rotate=True, force_rotate=True, kind=kind,
                                    extra_exclude=(tried_ids | proxy_excl) or None)
                    except (MuseAuthError, MuseGenerationError) as lease_err:
                        if isinstance(lease_err, MuseQuotaExhaustedError):
                            raise lease_err
                        if proxy_auth_hit and tried_proxies:
                            raise last_exc
                        all_proxies_cooled = True
                        alt = None
                    # Sleep only on multi-proxy / uplink outages, never on single-proxy failover or 407 auth failures.
                    if not proxy_auth_hit and (proxy_streak >= 2 or all_proxies_cooled) and PROXY_BACKOFF_SEQ:
                        b_idx = min(max(0, proxy_streak - 2), len(PROXY_BACKOFF_SEQ) - 1)
                        delay = float(PROXY_BACKOFF_SEQ[b_idx])
                        rem_budget = deadline - time.monotonic()
                        if delay > 0 and rem_budget <= delay + 5.0:
                            if alt:
                                _release_and_reconcile_account(alt)
                            break
                        if delay > 0:
                            jitter = (hash((old_id or "", attempt)) % 10) * 0.12
                            wait_s = min(delay + jitter, max(0.0, rem_budget - 5.0))
                            log.warning(
                                "[Proxy Failover] Multi-proxy outage detected (streak=%d), retrying (#%d) in %.1fs",
                                proxy_streak, attempt + 1, wait_s,
                            )
                            if alt:
                                _release_and_reconcile_account(alt)
                                alt = None
                            if stop_event is not None:
                                if stop_event.wait(wait_s):
                                    raise MuseCancelledError("Cancelled because parallel attempt finished first")
                            else:
                                time.sleep(wait_s)
                    if alt is None:
                        if all_proxies_cooled:
                            tried_ids.clear()
                            tried_proxies.clear()
                            re_excl = None
                        else:
                            re_excl = (tried_ids | _proxy_excluded_account_ids(tried_proxies)) or None
                        try:
                            alt = lease(rotate=True, force_rotate=True, kind=kind,
                                        extra_exclude=re_excl)
                        except (MuseAuthError, MuseGenerationError) as lease_err:
                            if isinstance(lease_err, MuseQuotaExhaustedError):
                                raise lease_err
                            if re_excl and re_excl != tried_ids:
                                try:
                                    alt = lease(rotate=True, force_rotate=True, kind=kind,
                                                extra_exclude=tried_ids or None)
                                except (MuseAuthError, MuseGenerationError) as lease_err2:
                                    raise (lease_err2 if isinstance(lease_err2, MuseQuotaExhaustedError) else last_exc)
                            else:
                                raise last_exc
                else:
                    try:
                        alt = lease(rotate=True, force_rotate=True, kind=kind,
                                    extra_exclude=None if busy else tried_ids)
                    except (MuseAuthError, MuseGenerationError) as lease_err:
                        raise (lease_err if isinstance(lease_err, MuseQuotaExhaustedError) else last_exc)
                cur_acc = alt
                if not alt or (old_id and alt["id"] == old_id and not busy and not all_proxies_cooled):
                    break
                if quota_hit:
                    log.info("[Quota Failover] Account %s entered cooldown, switched to account %s", old_id, cur_acc["id"])
                elif auth_hit:
                    log.info("[Auth Failover] Account %s auth failed (%s), switched to account %s",
                             old_id, getattr(last_exc, "reason", "session_expired"), cur_acc["id"])
                elif proxy_hit:
                    log.info("[Proxy Failover] Account %s (%s) failed, switched to account %s (%s)",
                             old_id, old_srv or "direct", cur_acc["id"], _proxy_server_of(cur_acc) or "direct")
                elif _is_timeout_error(last_exc):
                    log.info("[Timeout Failover] Account %s timed out, switched to account %s", old_id, cur_acc["id"])
            _generation_callback(on_account, cur_acc["id"], attempt + 1)
            try:
                _bind_account_proxy(cur_acc)
                refreshed = _renew_and_persist(cur_acc["id"], wake_vm=True, force=(attempt > 0))
                if refreshed:
                    cur_acc = refreshed
                if getattr(CFG, "transport", "auto") == "browser":
                    engine.start()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MuseGenerationError("Preparation timed out before sending prompt")
                attempt_budget = _attempt_timeout(
                    remaining, kind, attempt, attempt_limit, account_id, cur_acc["id"], tried_ids,
                    duration_sec=duration_sec,
                )
                refs = list(reference_images or [])
                engine_kwargs = {}
                if len(refs) == 1 and not reference_image:
                    reference_image = refs[0]
                elif len(refs) > 1:
                    engine_kwargs["reference_images"] = refs
                if stop_event is not None:
                    engine_kwargs["stop_event"] = stop_event
                res = engine.generate(cur_acc["cookies"], prompt, expect=kind,
                                      timeout=attempt_budget, expires=cur_acc.get("cookies_exp"),
                                      account_id=cur_acc["id"], on_progress=on_progress,
                                      reference_image=reference_image, **engine_kwargs)
                store.mark(cur_acc["id"], True, "")
                _note_proxy_success(cur_acc)
                if kind == "video":
                    actual_dur = _resolve_video_duration_sec(res, duration_sec, prompt)
                    if isinstance(res, dict):
                        res["duration"] = actual_dur
                    store.record_video_success(cur_acc["id"], duration_sec=actual_dur)
                _sync_cookies(cur_acc["id"])
                _schedule_quota_refresh(cur_acc["id"], min_interval=60.0 if kind == "video" else 180.0)
                return res, cur_acc["id"]
            except Exception as exc:  # noqa: BLE001 - dispatched below
                if cancelled():
                    raise MuseCancelledError("Cancelled because parallel attempt finished first") from exc
                if isinstance(exc, MuseServiceBusyError):
                    _note_overload()
                last_exc = _record_generation_failure(cur_acc, exc, kind=kind)
            if on_error:
                on_error(str(last_exc))
        # A retry that only ran out of time says less than the outage that caused it.
        if first_busy is not None and not isinstance(last_exc, (MuseServiceBusyError, MuseModelRefusalError,
                                                                 MuseAuthError)):
            raise first_busy
        raise last_exc
    finally:
        if cur_acc:
            _release_and_reconcile_account(cur_acc)
        engine.close_current_page()
        if hasattr(engine, "stop_if_idle"):
            engine.stop_if_idle()
        _clear_account_proxy()
        _trim_memory()


_ORIG_RUN_GENERATION = _run_generation
_ORIG_RUN_GENERATION_LOCKED = _run_generation_locked


def _can_use_async_generation() -> bool:
    """True when hot-path image/video can run as zero-thread uvloop coroutines against Rust worker."""
    return (
        getattr(CFG, "transport", "auto") != "browser"
        and _run_generation is _ORIG_RUN_GENERATION
        and _run_generation_locked is _ORIG_RUN_GENERATION_LOCKED
        and getattr(engine.generate, "__func__", None) is MuseEngine.generate
        and rust_bridge.is_running(CFG, blocking=False)
    )


async def _arun_generation(
    prompt: str,
    kind: str,
    timeout: int,
    account_id: str | None = None,
    on_progress=None,
    reference_image: str | None = None,
    reference_images: list[str] | None = None,
    on_acquired=None,
    on_account=None,
    on_queue=None,
    on_error=None,
    duration_sec: int | None = None,
) -> tuple[dict, str | None]:
    """Zero-thread async generation scheduler supporting 10,000 concurrent tasks on uvloop."""
    if not store.has_live_account():
        raise MuseGenerationError("No accounts available for generation")
    queue_timeout = QUEUE_POLICY.settings()["queue_timeout"]
    t0 = time.monotonic()
    acquired = await GEN_LOCK.aacquire(timeout=queue_timeout or None)
    queued = time.monotonic() - t0
    _generation_callback(on_queue, queued)
    if not acquired:
        raise MuseGenerationError("Queue timeout reached before generation started")
    if (
        kind == "video"
        and not account_id
        and VIDEO_HEDGE
        and _overload_recent()
        and _idle_account_count("video") >= 2
        and GEN_LOCK.acquire(blocking=False)
    ):
        return await _arun_generation_hedged(
            prompt, kind, timeout, on_progress, reference_image, reference_images,
            on_acquired, on_account, on_queue, on_error, queued, queue_timeout,
            duration_sec=duration_sec,
        )
    try:
        return await _arun_generation_locked(
            prompt, kind, timeout, account_id,
            on_progress, reference_image, reference_images,
            on_acquired=on_acquired, on_account=on_account,
            on_queue=on_queue, on_error=on_error,
            queued=queued, queue_timeout=queue_timeout,
            duration_sec=duration_sec,
        )
    finally:
        GEN_LOCK.release()


async def _arun_generation_hedged(
    prompt, kind, timeout, on_progress, reference_image, reference_images,
    on_acquired, on_account, on_queue, on_error, queued, queue_timeout,
    duration_sec: int | None = None,
):
    """Run one video across 2 accounts concurrently as asyncio tasks; cancel sibling cleanly on win."""
    acquired_sent = False
    best_progress = 0

    def acquired_once():
        nonlocal acquired_sent
        if acquired_sent:
            return
        acquired_sent = True
        _generation_callback(on_acquired)

    def progress_max(value):
        nonlocal best_progress
        if value <= best_progress:
            return
        best_progress = value
        _generation_callback(on_progress, value)

    async def branch(index: int):
        try:
            return await _arun_generation_locked(
                prompt, kind, timeout, None, progress_max, reference_image, reference_images,
                on_acquired=acquired_once, on_account=on_account,
                on_queue=on_queue if index == 0 else None,
                on_error=on_error, queued=queued if index == 0 else 0.0,
                queue_timeout=queue_timeout if index == 0 else VIDEO_HEDGE_LEASE_TIMEOUT,
                duration_sec=duration_sec,
            )
        finally:
            GEN_LOCK.release()

    log.warning(
        "[Parallel Hedge] muse.ai saw overload within the last %.0f min; hedging video across 2 async lanes",
        VIDEO_HEDGE_WINDOW / 60,
    )
    tasks = [asyncio.create_task(branch(0)), asyncio.create_task(branch(1))]
    pending = set(tasks)
    errors: list[BaseException] = []
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                exc = t.exception()
                if exc is None:
                    res = t.result()
                    for p in pending:
                        p.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    log.info("[Parallel Hedge] Async lane finished first (account %s), cancelled sibling lane", res[1])
                    return res
                errors.append(exc)
    except asyncio.CancelledError:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    raise _hedge_error(errors)


async def _arun_generation_locked(
    prompt: str,
    kind: str,
    timeout: int,
    account_id: str | None = None,
    on_progress=None,
    reference_image: str | None = None,
    reference_images: list[str] | None = None,
    deadline=None,
    on_acquired=None,
    on_account=None,
    on_queue=None,
    on_error=None,
    queued: float = 0.0,
    queue_timeout=None,
    duration_sec: int | None = None,
) -> tuple[dict, str | None]:
    if queue_timeout is None:
        queue_timeout = QUEUE_POLICY.settings()["queue_timeout"]

    async def lease(**kwargs):
        nonlocal queued, deadline
        remaining = max(0.001, queue_timeout - queued) if queue_timeout else None
        t0 = time.monotonic()
        try:
            return await ACCOUNT_POOL.aacquire(timeout=remaining, **kwargs)
        finally:
            waited = time.monotonic() - t0
            queued += waited
            if deadline is not None:
                deadline += waited
            _generation_callback(on_queue, queued)

    tried_ids: set[str] = set()
    tried_proxies: set[str] = set()
    cur_acc = await lease(account_id=account_id, preferred_id=None, rotate=True, kind=kind)
    if deadline is None:
        deadline = time.monotonic() + max(1, timeout)
    last_exc = None
    try:
        if on_acquired:
            on_acquired()
        attempt_limit, busy_used, quota_used, auth_used, policy_used, proxy_used, proxy_streak, attempt, first_busy = (
            2, 0, 0, 0, 0, 0, 0, -1, None
        )
        while True:
            attempt += 1
            busy = isinstance(last_exc, MuseServiceBusyError)
            quota_hit = isinstance(last_exc, MuseQuotaExhaustedError)
            auth_hit = isinstance(last_exc, MuseAuthError)
            proxy_hit = isinstance(last_exc, MuseProxyError)
            proxy_auth_hit = _is_proxy_auth_error(last_exc)
            region_hit = _is_region_error(last_exc)
            policy_retry = (kind == "video" and _is_policy_error(last_exc) and not account_id and policy_used < 1)
            if busy:
                first_busy = first_busy or last_exc
            if busy and busy_used < BUSY_RETRIES:
                busy_used += 1
                attempt_limit += 1
            if (quota_hit or region_hit) and not account_id and quota_used < QUOTA_RETRIES:
                quota_used += 1
                attempt_limit += 1
            if auth_hit and not account_id and auth_used < AUTH_RETRIES:
                auth_used += 1
                attempt_limit += 1
            if proxy_hit:
                proxy_streak += 1
                if not account_id and proxy_used < PROXY_RETRIES:
                    proxy_used += 1
                    attempt_limit += 1
            else:
                proxy_streak = 0
            if policy_retry:
                policy_used += 1
            if attempt >= attempt_limit:
                break
            if (
                (isinstance(last_exc, MuseModelRefusalError) and not ((region_hit and not account_id) or policy_retry))
                or ((proxy_auth_hit or auth_hit) and account_id)
                or time.monotonic() >= deadline
            ):
                if last_exc is not None:
                    break
                raise MuseGenerationError("Generation time limit reached")
            if (quota_hit or policy_retry) and deadline - time.monotonic() < 60:
                break
            if busy:
                if deadline - time.monotonic() < BUSY_RETRY_DELAY + BUSY_RETRY_MIN_REMAINING:
                    break
                log.warning("Muse media service temporarily unavailable, retrying (#%d) in %.0fs", attempt + 1, BUSY_RETRY_DELAY)
                await asyncio.sleep(BUSY_RETRY_DELAY)
            if attempt > 0:
                old_acc = cur_acc
                old_id = old_acc["id"] if old_acc else None
                old_srv = _proxy_server_of(old_acc)
                if old_id:
                    if not busy:
                        tried_ids.add(old_id)
                    if proxy_hit and old_srv:
                        tried_proxies.add(old_srv)
                    _release_and_reconcile_account(old_acc)
                cur_acc = None
                all_proxies_cooled = False
                if proxy_hit and not account_id:
                    proxy_excl = _proxy_excluded_account_ids(tried_proxies)
                    try:
                        alt = await lease(
                            rotate=True, force_rotate=True, kind=kind,
                            extra_exclude=(tried_ids | proxy_excl) or None,
                        )
                    except (MuseAuthError, MuseGenerationError) as lease_err:
                        if isinstance(lease_err, MuseQuotaExhaustedError):
                            raise lease_err
                        if proxy_auth_hit and tried_proxies:
                            raise last_exc
                        all_proxies_cooled = True
                        alt = None
                    if not proxy_auth_hit and (proxy_streak >= 2 or all_proxies_cooled) and PROXY_BACKOFF_SEQ:
                        b_idx = min(max(0, proxy_streak - 2), len(PROXY_BACKOFF_SEQ) - 1)
                        delay = float(PROXY_BACKOFF_SEQ[b_idx])
                        rem_budget = deadline - time.monotonic()
                        if delay > 0 and rem_budget <= delay + 5.0:
                            if alt:
                                _release_and_reconcile_account(alt)
                            break
                        if delay > 0:
                            jitter = (hash((old_id or "", attempt)) % 10) * 0.12
                            wait_s = min(delay + jitter, max(0.0, rem_budget - 5.0))
                            log.warning(
                                "[Proxy Failover] Multi-proxy outage detected (streak=%d), retrying (#%d) in %.1fs",
                                proxy_streak, attempt + 1, wait_s,
                            )
                            if alt:
                                _release_and_reconcile_account(alt)
                                alt = None
                            await asyncio.sleep(wait_s)
                    if alt is None:
                        if all_proxies_cooled:
                            tried_ids.clear()
                            tried_proxies.clear()
                            re_excl = None
                        else:
                            re_excl = (tried_ids | _proxy_excluded_account_ids(tried_proxies)) or None
                        try:
                            alt = await lease(rotate=True, force_rotate=True, kind=kind, extra_exclude=re_excl)
                        except (MuseAuthError, MuseGenerationError) as lease_err:
                            if isinstance(lease_err, MuseQuotaExhaustedError):
                                raise lease_err
                            if re_excl and re_excl != tried_ids:
                                try:
                                    alt = await lease(
                                        rotate=True, force_rotate=True, kind=kind,
                                        extra_exclude=tried_ids or None,
                                    )
                                except (MuseAuthError, MuseGenerationError) as lease_err2:
                                    raise (lease_err2 if isinstance(lease_err2, MuseQuotaExhaustedError) else last_exc)
                            else:
                                raise last_exc
                else:
                    try:
                        alt = await lease(
                            rotate=True, force_rotate=True, kind=kind,
                            extra_exclude=None if busy else tried_ids,
                        )
                    except (MuseAuthError, MuseGenerationError) as lease_err:
                        raise (lease_err if isinstance(lease_err, MuseQuotaExhaustedError) else last_exc)
                cur_acc = alt
                if not alt or (old_id and alt["id"] == old_id and not busy and not all_proxies_cooled):
                    break
                if quota_hit:
                    log.info("[Quota Failover] Account %s entered cooldown, switched to account %s", old_id, cur_acc["id"])
                elif auth_hit:
                    log.info("[Auth Failover] Account %s auth failed (%s), switched to account %s",
                             old_id, getattr(last_exc, "reason", "session_expired"), cur_acc["id"])
                elif proxy_hit:
                    log.info(
                        "[Proxy Failover] Account %s (%s) failed, switched to account %s (%s)",
                        old_id, old_srv or "direct", cur_acc["id"], _proxy_server_of(cur_acc) or "direct",
                    )
                elif _is_timeout_error(last_exc):
                    log.info("[Timeout Failover] Account %s timed out, switched to account %s", old_id, cur_acc["id"])
            _generation_callback(on_account, cur_acc["id"], attempt + 1)
            acc_proxy = copy.deepcopy(cur_acc.get("proxy")) or None
            try:
                refreshed = await _arenew_and_persist(cur_acc["id"], proxy=acc_proxy, wake_vm=True, force=(attempt > 0))
                if refreshed:
                    cur_acc = refreshed
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MuseGenerationError("Preparation timed out before sending prompt")
                attempt_budget = _attempt_timeout(
                    remaining, kind, attempt, attempt_limit, account_id, cur_acc["id"], tried_ids,
                    duration_sec=duration_sec,
                )
                attempt_deadline = time.monotonic() + attempt_budget
                refs = list(reference_images or ([] if not reference_image else [reference_image]))
                try:
                    res = await engine.agenerate(
                        cur_acc["cookies"], prompt, expect=kind,
                        timeout=attempt_budget, expires=cur_acc.get("cookies_exp"),
                        account_id=cur_acc["id"], on_progress=on_progress,
                        reference_images=refs, proxy=acc_proxy,
                    )
                except (NoiseFallbackError, MuseSessionUnavailable) as fb_exc:
                    if isinstance(fb_exc, MuseSessionUnavailable) and fb_exc.cookies:
                        _persist_session_cookies(cur_acc["id"], fb_exc.cookies, fb_exc.cookies_exp)
                    rem_fb = min(attempt_deadline, deadline) - time.monotonic()
                    if getattr(CFG, "transport", "auto") == "noise" or rem_fb <= 15.0:
                        raise MuseGenerationError(str(fb_exc)) from None
                    # Rare browser fallback runs on worker thread so event loop never blocks.
                    def _sync_browser_fallback():
                        _bind_account_proxy(cur_acc)
                        try:
                            return engine.generate(
                                cur_acc["cookies"], prompt, expect=kind,
                                timeout=rem_fb, expires=cur_acc.get("cookies_exp"),
                                account_id=cur_acc["id"], on_progress=on_progress,
                                reference_images=refs,
                            )
                        finally:
                            engine.close_current_page()
                            _clear_account_proxy()
                    res = await asyncio.to_thread(_sync_browser_fallback)

                store.mark(cur_acc["id"], True, "")
                _note_proxy_success(cur_acc)
                if kind == "video":
                    actual_dur = _resolve_video_duration_sec(res, duration_sec, prompt)
                    if isinstance(res, dict):
                        res["duration"] = actual_dur
                    store.record_video_success(cur_acc["id"], duration_sec=actual_dur)
                _schedule_quota_refresh(cur_acc["id"], min_interval=60.0 if kind == "video" else 180.0)
                return res, cur_acc["id"]
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, MuseServiceBusyError):
                    _note_overload()
                last_exc = _record_generation_failure(cur_acc, exc, kind=kind)
            if on_error:
                on_error(str(last_exc))
        if first_busy is not None and not isinstance(
            last_exc, (MuseServiceBusyError, MuseModelRefusalError, MuseAuthError)
        ):
            raise first_busy
        raise last_exc
    finally:
        if cur_acc:
            _release_and_reconcile_account(cur_acc)
        _trim_memory()


def _is_region_error(exc: Exception | None) -> bool:
    return isinstance(exc, MuseGenerationError) and "region or ip" in str(exc).lower()


def _is_policy_error(exc: Exception | None) -> bool:
    return isinstance(exc, MuseModelRefusalError) and "content policy" in str(exc).lower()


def _is_download_error(exc: Exception | None) -> bool:
    if not isinstance(exc, MuseGenerationError):
        return False
    low = str(exc).lower()
    return (
        "download failed:" in low
        or "download timed out" in low
        or "timeout downloading" in low
        or "download stream stalled" in low
        or "media generated but failed to download" in low
        or "media generated, download timed out" in low
        or "noise download " in low
    )


def _is_timeout_error(exc: Exception | None) -> bool:
    if not isinstance(exc, MuseGenerationError):
        return False
    txt = str(exc)
    low = txt.lower()
    return (
        "timed out" in low
        or "timeout downloading" in low
        or "download stream stalled" in low
        or "download failed: timeout" in low
        or "no output media" in low
        or "等待生成超时" in txt
    )


def _record_generation_failure(cur_acc: dict, exc: Exception, kind: str = "video") -> Exception:
    """Book one failed attempt against its account and return the error to keep."""
    if isinstance(exc, MuseAuthError):
        _mark_account_auth_error(cur_acc["id"], exc)
        engine.close_current_page()
        return exc
    if isinstance(exc, MuseProxyError):
        _note_proxy_failure(cur_acc, exc)
        store.touch_keepalive(cur_acc["id"], None, f"Proxy error: {str(exc)[:160]}")
        engine.close_current_page()
        return exc
    if isinstance(exc, MuseQuotaExhaustedError):
        if kind == "video":
            until = store.mark_video_cooldown(cur_acc["id"], str(exc), mode="quota")
            log.warning("[Quota Cooldown] Account %s hit video quota limit, cooling down until %s",
                        cur_acc["id"], time.strftime("%H:%M", time.localtime(until)))
        else:
            clean_err = engine._clean_model_text(str(exc), 160)
            store.mark(cur_acc["id"], True, f"Quota limited: {clean_err}")
        _schedule_quota_refresh(cur_acc["id"], min_interval=0.0)
        try:
            engine.reset_thread()
        except Exception:
            pass
        return exc
    if isinstance(exc, MuseGenerationError):
        clean_err = engine._clean_model_text(str(exc), 450)
        clean_low = clean_err.lower()
        is_gen_timeout = (
            "等待生成超时" in clean_err
            or "generation timed out" in clean_low
            or "no output media" in clean_low
        )
        if _is_region_error(exc):
            if kind == "video":
                until = store.mark_video_cooldown(cur_acc["id"], clean_err, mode="region")
                log.warning("Region block on account %s, cooled down until %s",
                            cur_acc["id"], time.strftime("%H:%M", time.localtime(until)))
            else:
                store.mark(cur_acc["id"], True, clean_err)
            _record_proxy_region_strike(cur_acc)
        elif kind == "video" and is_gen_timeout:
            v_cnt = len(store._prune_video_ts(cur_acc))
            if v_cnt >= store.VIDEO_TIMEOUT_HIGH_USAGE or not _overload_recent():
                until = store.mark_video_cooldown(cur_acc["id"], clean_err, mode="timeout")
                log.warning("[Timeout Cooldown] Account %s video generation timed out, cooling down until %s",
                            cur_acc["id"], time.strftime("%H:%M", time.localtime(until)))
            else:
                store.mark(cur_acc["id"], True, f"Timed out during overload: {clean_err}")
                store.record_video_failure(cur_acc["id"])
        elif _is_download_error(exc):
            note = (
                "Media generated, download timed out"
                if _is_timeout_error(exc)
                else "Media generated but failed to download"
            )
            store.mark(cur_acc["id"], True, note)
        else:
            clean_prefix = (
                "Muse ",
                "Region or IP",
                "Prompt rejected",
                "7-day ",
                "24h ",
                "Video quota",
                "Generation timed out",
            )
            store.mark(cur_acc["id"], True, clean_err if clean_err.startswith(clean_prefix) else f"Task error: {clean_err}")
            if kind == "video" and not _is_policy_error(exc):
                store.record_video_failure(cur_acc["id"])
            if "returned text only" in clean_low or "acknowledged without returning media" in clean_low:
                _schedule_quota_refresh(cur_acc["id"], min_interval=60.0)
        try:
            engine.reset_thread()
        except Exception:
            pass
        return exc
    engine.close_current_page()
    return MuseGenerationError(f"Generation failed: {exc}")


# ------------------------- Base Endpoints -------------------------
@app.get("/healthz")
def healthz():
    return {"status": "ok", "time": int(time.time())}


@app.get("/readyz")
def readyz():
    with ACCOUNT_POOL.cond:
        busy = set(ACCOUNT_POOL.busy_accounts)
    counts = store.ready_counts(busy)
    rh = rust_bridge.health(CFG, timeout=0.3)
    queued_image, queued_video = store.queued_task_counts()
    queued_tasks = queued_image + queued_video
    idle_image = max(0, counts["idle_image"] - queued_image)
    idle_video = max(0, counts["idle_video"] - queued_video)
    fb = engine.browser_fallback_stats()
    return {"status": "ready" if counts["enabled"] else "no_account",
            "accounts": counts["enabled"],
            "busy_accounts": len(busy),
            "queued_tasks": queued_tasks,
            "idle_image_accounts": idle_image,
            "idle_video_accounts": idle_video,
            "transport": getattr(CFG, "transport", "auto"),
            "noise_available": NOISE_AVAILABLE,
            "rust_worker": bool(rh),
            "rust_active_tasks": (rh or {}).get("active_tasks", 0),
            "warm_noise_conns": (rh or {}).get("warm_noise_conns", 0) + warm_pool_count(),
            "browser_running": bool(engine.proc and engine.proc.poll() is None),
            "browser_fallback_count": fb["total"],
            "browser_fallbacks": fb}


@app.get("/v1/models")
def models(_=Depends(auth)):
    return {"object": "list", "data": MODELS}


# ------------------------- Image Generation -------------------------
def _image_response(req: ImageRequest, res: dict, *, cleanup_b64: bool = False) -> dict:
    item = {"revised_prompt": req.prompt, "url": media_url(res["filename"]),
            "size": req.size or "auto", "kind": res["kind"], "bytes": res["size"]}
    if req.response_format == "b64_json":
        fpath = res.get("path") or os.path.join(CFG.media_dir, res["filename"])
        if not os.path.isfile(fpath):
            raise HTTPException(410, "Media file expired or not found")
        with open(fpath, "rb") as f:
            item["b64_json"] = base64.b64encode(f.read()).decode()
        item.pop("url", None)
        if cleanup_b64 and not getattr(CFG, "save_media", True):
            try:
                os.remove(fpath)
                _clear_media_thumbnail(res["filename"])
            except OSError:
                pass
    return {"created": int(time.time()), "data": [item]}


def _generic_upload_mime(mime: str) -> bool:
    """Generic MIME types or aliases from multipart uploads that should be sniffed by magic bytes."""
    return mime in ("application/octet-stream", "binary/octet-stream") or mime in (
        "image/jpg", "audio/mp3", "audio/x-wav", "audio/wave", "audio/x-m4a",
        "audio/m4a", "audio/x-flac", "audio/x-aac", "video/x-m4v")


def _prepare_reference_images(images: list[str]) -> list[str]:
    """Validate and snapshot all sources before a task is accepted."""
    prepared = []
    total_bytes = 0
    for index, image in enumerate(images):
        try:
            b64, mime = engine._normalize_image(image)
        except (RefImageSafetyError, MuseGenerationError, binascii.Error, ValueError) as exc:
            raise HTTPException(400, f"images[{index}]: {exc}") from exc
        if b64:
            pad = 2 if b64.endswith("==") else 1 if b64.endswith("=") else 0
            total_bytes += max(0, (len(b64) * 3) // 4 - pad)
        if total_bytes > MAX_REFERENCE_TOTAL_BYTES:
            raise HTTPException(
                400, f"Total reference size exceeds {MAX_REFERENCE_TOTAL_BYTES // (1024 * 1024)} MiB limit")
        prepared.append(f"data:{mime};base64,{b64}")
    return prepared


def _prepare_queued_references(
    images: list[str], *, need_digests: bool = False
) -> tuple[list[str], list[str], list[str]]:
    """Validate and decode each reference once, spooling large payloads straight to disk."""
    data_dir = str(getattr(CFG, "data_dir", "") or "")
    prepared: list[str] = []
    spool_files: list[str] = []
    digests: list[str] = []
    total_bytes = 0
    try:
        for index, image in enumerate(images):
            try:
                data, mime = engine._normalize_image_bytes(image)
            except (RefImageSafetyError, MuseGenerationError, binascii.Error, ValueError) as exc:
                raise HTTPException(400, f"images[{index}]: {exc}") from exc
            total_bytes += len(data)
            if total_bytes > MAX_REFERENCE_TOTAL_BYTES:
                raise HTTPException(
                    400, f"Total reference size exceeds {MAX_REFERENCE_TOTAL_BYTES // (1024 * 1024)} MiB limit")
            if need_digests:
                digests.append(f"{mime}:{hashlib.sha256(data).hexdigest()}")
            if data_dir and len(data) >= REF_SPOOL_MIN_BYTES:
                token, real_path = spool_ref_bytes(data, mime, data_dir)
                prepared.append(token)
                spool_files.append(real_path)
            else:
                b64 = base64.b64encode(data).decode("ascii") if data else ""
                prepared.append(f"data:{mime};base64,{b64}")
    except Exception:
        cleanup_spooled_refs(spool_files)
        raise
    return prepared, spool_files, digests


def _spool_queued_refs(refs: list[str]) -> tuple[list[str], list[str]]:
    """Spool large data URL references to disk so queued task closures do not pin megabytes of base64 in RAM."""
    data_dir = str(getattr(CFG, "data_dir", "") or "")
    if not refs or not data_dir:
        return list(refs), []
    spooled: list[str] = []
    files: list[str] = []
    try:
        for ref in refs:
            if isinstance(ref, str) and ref.startswith("data:") and ";base64," in ref:
                head, _, payload = ref.partition(",")
                approx_bytes = (len(payload) * 3) // 4
                if approx_bytes >= REF_SPOOL_MIN_BYTES:
                    mime = head[5:].split(";", 1)[0].strip().lower()
                    raw = base64.b64decode(payload, validate=True)
                    token, real_path = spool_ref_bytes(raw, mime, data_dir)
                    spooled.append(token)
                    files.append(real_path)
                    continue
            spooled.append(ref)
    except Exception:
        cleanup_spooled_refs(files)
        raise
    return spooled, files


def _queue_image(req: ImageRequest, prompt: str, reference_images: list[str],
                 idempotency_key: str | None = None,
                 pre_spooled_files: list[str] | None = None,
                 ref_digests: list[str] | None = None):
    """Opt-in polling avoids reverse-proxy timeouts; no generation is repeated by polling."""
    if idempotency_key and len(idempotency_key) > 256:
        cleanup_spooled_refs(pre_spooled_files or ())
        raise HTTPException(400, "Idempotency-Key too long")
    key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest() if idempotency_key else None
    request_hash = None
    if key_hash:
        hash_refs = ref_digests if ref_digests is not None else reference_images
        request_hash = hashlib.sha256(json.dumps(
            {"request": req.model_dump(by_alias=True), "references": hash_refs},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    gen_timeout = req.timeout or CFG.image_timeout
    spool_files: list[str] = list(pre_spooled_files or ())
    try:
        with IMAGE_TASK_LOCK:
            if key_hash:
                existing = store.find_task_by_image_key(key_hash)
                if existing is not None:
                    cleanup_spooled_refs(spool_files)
                    if existing.get("image_request_hash") != request_hash:
                        raise HTTPException(409, "Idempotency-Key reused with different request")
                    return JSONResponse(status_code=202, content={
                        "id": existing["id"], "task_id": existing["id"],
                        "object": "image.task", "status": existing["status"],
                        "progress": existing.get("progress", 0),
                        "created_at": existing["created_at"]})
            # shortcut: cap image admission at max_concurrency, add a broker if batches exceed pool size
            if store.active_task_count("image") >= CFG.max_concurrency:
                raise HTTPException(429, "Image queue is full; retry later")
            if pre_spooled_files is None:
                spooled_refs, new_files = _spool_queued_refs(reference_images)
                spool_files.extend(new_files)
            else:
                spooled_refs = list(reference_images)
            task = store.create_task(
                "image", req.prompt,
                api_prompt=prompt, size=req.size,
                response_format=req.response_format, progress=0, queue_elapsed=0.0,
                image_request_key=key_hash, image_request_hash=request_hash,
            )
            tid = task["id"]
            created_at = task["created_at"]
            timing = TaskTiming(store, tid)
    except Exception:
        cleanup_spooled_refs(spool_files)
        raise

    def worker():
        def _on_acquired():
            timing.acquired()
            store.update_task(tid, progress=5)
        try:
            pre_wait = time.monotonic() - timing.created
            qt = QUEUE_POLICY.settings()["queue_timeout"]
            if qt and pre_wait >= qt:
                timing.queued(pre_wait)
                raise MuseGenerationError("Queue timeout reached before generation started")
            res, acc_id = _run_generation(
                prompt, "image", gen_timeout,
                reference_images=spooled_refs,
                on_progress=lambda p: store.update_task(tid, progress=p),
                on_acquired=_on_acquired, on_account=timing.account,
                on_queue=timing.queued, on_error=timing.error)
            # Store only media metadata, not large base64 payloads or reference credentials.
            store.update_task(tid, status="completed", progress=100, account=acc_id,
                              **timing.finish(),
                              url=media_url(res["filename"]),
                              result={**{k: res[k] for k in ("filename", "size", "kind")},
                                      "url": media_url(res["filename"])})
        except Exception as exc:  # noqa: BLE001
            store.update_task(tid, status="failed", error=str(exc),
                              **timing.finish())
        finally:
            cleanup_spooled_refs(spool_files)

    async def async_worker():
        def _on_acquired():
            timing.acquired()
            store.update_task(tid, progress=5)
        try:
            pre_wait = time.monotonic() - timing.created
            qt = QUEUE_POLICY.settings()["queue_timeout"]
            if qt and pre_wait >= qt:
                timing.queued(pre_wait)
                raise MuseGenerationError("Queue timeout reached before generation started")
            res, acc_id = await _arun_generation(
                prompt, "image", gen_timeout,
                reference_images=spooled_refs,
                on_progress=lambda p: store.update_task(tid, progress=p),
                on_acquired=_on_acquired, on_account=timing.account,
                on_queue=timing.queued, on_error=timing.error)
            store.update_task(tid, status="completed", progress=100, account=acc_id,
                              **timing.finish(),
                              url=media_url(res["filename"]),
                              result={**{k: res[k] for k in ("filename", "size", "kind")},
                                      "url": media_url(res["filename"])})
        except Exception as exc:  # noqa: BLE001
            store.update_task(tid, status="failed", error=str(exc),
                              **timing.finish())
        finally:
            cleanup_spooled_refs(spool_files)

    dispatched_async = False
    if _can_use_async_generation():
        try:
            asyncio.get_running_loop()
            _spawn_async_task(async_worker())
            dispatched_async = True
        except RuntimeError:
            pass
    if not dispatched_async:
        _spawn_task_thread(worker)
    return JSONResponse(status_code=202, content={
        "id": tid, "task_id": tid, "object": "image.task", "status": "queued",
        "progress": 0, "created_at": created_at})


@app.post("/v1/images/tasks")
async def create_image_task(req: ImageRequest,
                            idempotency_key: str | None = Header(default=None), _=Depends(auth)):
    raw_refs = _image_references(req)
    if raw_refs:
        refs, spool_files, digests = await asyncio.to_thread(
            _prepare_queued_references, raw_refs, need_digests=bool(idempotency_key))
    else:
        refs, spool_files, digests = [], [], []
    return _queue_image(
        req, build_image_prompt(req, _reference_kinds(refs)), refs,
        idempotency_key=idempotency_key, pre_spooled_files=spool_files, ref_digests=digests,
    )


@app.get("/v1/images/tasks/{task_id}")
def get_image_task(task_id: str, _=Depends(auth)):
    task = store.get_task(task_id)
    if not task or task.get("kind") != "image":
        raise HTTPException(404, "Image task not found")
    out = dict(task)
    if out.get("status") == "completed":
        req = ImageRequest(prompt=out["prompt"], size=out.get("size"),
                           response_format=out.get("response_format") or "url")
        out.update(_image_response(req, out["result"]))
    return out


@app.get("/v1/images/tasks/{task_id}/content")
@app.head("/v1/images/tasks/{task_id}/content")
def get_image_task_content(task_id: str, _=Depends(auth)):
    task = store.get_task(task_id)
    if not task or task.get("kind") != "image":
        raise HTTPException(404, "Image task not found")
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    url = task.get("url") or result.get("url") or ""
    name = os.path.basename(str(result.get("filename") or str(url).split("?", 1)[0] or ""))
    if not name:
        raise HTTPException(404, "Image file is not available for this task yet")
    path = os.path.join(CFG.media_dir, name)
    if not os.path.isfile(path):
        raise HTTPException(404, "File not found")
    mime = mimetypes.guess_type(path)[0] or "image/webp"
    return FileResponse(path, media_type=mime, filename=name,
                        headers={"Cache-Control": "private, no-store"})


@app.post("/v1/images/generations")
async def images_generations(req: ImageRequest, _=Depends(auth)):
    raw_refs = _image_references(req)
    if req.async_:
        if raw_refs:
            refs, spool_files, digests = await asyncio.to_thread(
                _prepare_queued_references, raw_refs)
        else:
            refs, spool_files, digests = [], [], []
        return _queue_image(
            req, build_image_prompt(req, _reference_kinds(refs)), refs,
            pre_spooled_files=spool_files, ref_digests=digests,
        )
    ref_images = await asyncio.to_thread(
        _prepare_reference_images, raw_refs) if raw_refs else []

    prompt = build_image_prompt(req, _reference_kinds(ref_images))
    timeout = req.timeout or CFG.image_timeout
    try:
        if _can_use_async_generation():
            res, _acc = await _arun_generation(prompt, "image", timeout, reference_images=ref_images)
        else:
            res, _acc = await asyncio.to_thread(
                _run_generation, prompt, "image", timeout, reference_images=ref_images)
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc)) from exc
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc)) from exc
    return _image_response(req, res, cleanup_b64=True)


@app.post("/v1/images/edits")
async def images_edits(request: Request, _=Depends(auth)):
    """OpenAI-compatible image-to-image/edit endpoint supporting multipart/form-data and application/json."""
    content_type = request.headers.get("content-type", "").lower()
    prompt = ""
    model = "muse-image"
    size = None
    aspect_ratio = None
    response_format = "url"
    timeout = None
    ref_image_data: list[str] = []
    async_mode = False

    if "multipart/form-data" in content_type:
        form = await request.form(
            max_files=MAX_REFERENCE_IMAGES, max_fields=20)
        async_mode = form.get("async", False)
        prompt = form.get("prompt") or ""
        model = form.get("model") or "muse-image"
        size = form.get("size")
        aspect_ratio = form.get("aspect_ratio")
        response_format = form.get("response_format") or "url"
        timeout_val = form.get("timeout")
        if timeout_val:
            try:
                timeout = int(timeout_val)
            except ValueError:
                pass
        # image, video, audio, and file fields may repeat; keep non-image fields ordered after image
        img_fields = [(name, value) for name in ("image", "image[]", "video", "audio", "file")
                      for value in form.getlist(name)]
        if len(img_fields) > MAX_REFERENCE_IMAGES:
            raise HTTPException(400, f"Maximum {MAX_REFERENCE_IMAGES} reference files allowed (got {len(img_fields)})")
        total_upload_bytes = 0
        mib = 1024 * 1024
        for index, (name, img_field) in enumerate(img_fields):
            if img_field and hasattr(img_field, "read"):
                ref_mime = (getattr(img_field, "content_type", "") or "").split(";", 1)[0].strip().lower()
                if ref_mime and ref_mime not in REFERENCE_MIME_EXT and not _generic_upload_mime(ref_mime):
                    raise HTTPException(400, f"{name}[{index}] unsupported file type ({ref_mime})")
                content = await img_field.read(MAX_REFERENCE_IMAGE_BYTES + 1)
                if len(content) > MAX_REFERENCE_IMAGE_BYTES:
                    raise HTTPException(400, f"{name}[{index}] exceeds {MAX_REFERENCE_IMAGE_BYTES // mib} MiB limit")
                total_upload_bytes += len(content)
                if total_upload_bytes > MAX_REFERENCE_TOTAL_BYTES:
                    raise HTTPException(400, f"Total reference size exceeds {MAX_REFERENCE_TOTAL_BYTES // mib} MiB limit")
                ref_mime = ref_mime or "application/octet-stream"
                ref_image_data.append(
                    f"data:{ref_mime};base64,{base64.b64encode(content).decode('ascii')}")
            elif isinstance(img_field, str) and img_field.strip():
                ref_image_data.append(img_field.strip())
            else:
                raise HTTPException(400, f"{name}[{index}] is not a valid media reference")
    else:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON request body")
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON request body must be an object")
        async_mode = body.get("async", False)
        prompt = body.get("prompt") or ""
        model = body.get("model") or "muse-image"
        size = body.get("size")
        aspect_ratio = body.get("aspect_ratio")
        response_format = body.get("response_format") or "url"
        timeout = body.get("timeout")
        for field in ("images", "reference_images", "image_urls", "character_images"):
            val = body.get(field)
            if val is not None and not isinstance(val, list):
                raise HTTPException(400, f"{field} must be an array")
        raw_images = _merge_ref_lists(
            body.get("images"), body.get("reference_images"),
            body.get("image_urls"), body.get("character_images"),
        )
        legacy = [body.get("reference_image"), body.get("image_url"), body.get("image")]
        ref_image_data = _reference_list(raw_images, legacy, "images", {
            name: body.get(name) for name in ("videos", "audios", "files")})

    if not prompt:
        prompt = "Generate or edit an image based on this reference image"

    try:
        req_obj = ImageRequest(
            prompt=prompt,
            model=model,
            size=size,
            aspect_ratio=aspect_ratio,
            response_format=response_format,
            timeout=timeout,
            images=ref_image_data,
            **{"async": async_mode}
        )
    except ValidationError as exc:
        raise HTTPException(400, f"Invalid request parameters: {exc.errors()[0].get('msg', 'invalid')}") from exc
    if req_obj.async_:
        refs, spool_files, digests = await asyncio.to_thread(
            _prepare_queued_references, ref_image_data)
        full_prompt = build_image_prompt(req_obj, _reference_kinds(refs))
        return _queue_image(
            req_obj, full_prompt, refs,
            pre_spooled_files=spool_files, ref_digests=digests,
        )
    ref_image_data = await asyncio.to_thread(
        _prepare_reference_images, ref_image_data)
    full_prompt = build_image_prompt(req_obj, _reference_kinds(ref_image_data))
    gen_timeout = timeout or CFG.image_timeout
    try:
        if _can_use_async_generation():
            res, _acc = await _arun_generation(
                full_prompt, "image", gen_timeout, reference_images=ref_image_data)
        else:
            res, _acc = await asyncio.to_thread(
                _run_generation, full_prompt, "image", gen_timeout,
                reference_images=ref_image_data)
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc)) from exc
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc)) from exc

    return _image_response(req_obj, res, cleanup_b64=True)


# ------------------------- Video Generation (Async Tasks) -------------------------
@app.post("/v1/videos")
@app.post("/v1/videos/generations")
async def create_video(req: VideoRequest, _=Depends(auth)):
    max_queued_videos = max(
        int(getattr(CFG, "max_tasks", 10000) or 10000),
        int(getattr(CFG, "max_concurrency", 1000) or 1000) * 2,
    )
    if store.active_task_count("video") >= max_queued_videos:
        raise HTTPException(429, "Video queue is full; retry later")
    raw_refs = _video_references(req)
    if raw_refs:
        spooled_refs, spool_files, _ = await asyncio.to_thread(
            _prepare_queued_references, raw_refs)
    else:
        spooled_refs, spool_files = [], []
    try:
        kinds = _reference_kinds(spooled_refs)
        if (req.video_mode or "").strip().lower() in ("edit", "restyle", "编辑"):
            spooled_refs, kinds = videos_first(spooled_refs, kinds)

        prompt = build_video_prompt(req, kinds)
        req_raw_dur = req.duration if req.duration is not None else req.seconds
        req_dur = video_seconds(req_raw_dur)
        timeout = req.timeout or default_video_timeout(req_raw_dur, CFG.video_timeout)
        task = store.create_task(
            "video", req.prompt,
            api_prompt=prompt, duration=req_dur, queue_elapsed=0.0, progress=10,
        )
    except Exception:
        cleanup_spooled_refs(spool_files)
        raise
    tid = task["id"]
    created_at = task["created_at"]
    timing = TaskTiming(store, tid)

    def worker():
        def _on_acquired():
            timing.acquired()
            store.update_task(tid, progress=15)
        try:
            pre_wait = time.monotonic() - timing.created
            qt = QUEUE_POLICY.settings()["queue_timeout"]
            if qt and pre_wait >= qt:
                timing.queued(pre_wait)
                raise MuseGenerationError("Queue timeout reached before generation started")
            def prog_cb(p):
                store.update_task(tid, progress=p)
            res, acc_id = _run_generation(prompt, "video", timeout, on_progress=prog_cb,
                                          reference_images=spooled_refs, on_acquired=_on_acquired, on_account=timing.account,
                on_queue=timing.queued, on_error=timing.error, duration_sec=req_dur)
            vurl = media_url(res["filename"])
            actual_dur = int(res.get("duration") or req_dur)
            store.update_task(tid, status="completed", progress=100, account=acc_id,
                              duration=actual_dur,
                              **timing.finish(),
                              url=vurl,
                              video={"url": vurl},
                              result={"url": vurl,
                                      "filename": res["filename"],
                                      "bytes": res["size"], "kind": res["kind"],
                                      "duration": actual_dur})
        except Exception as exc:  # noqa: BLE001
            store.update_task(tid, status="failed",
                              **timing.finish(), error=str(exc))
        finally:
            cleanup_spooled_refs(spool_files)

    async def async_worker():
        def _on_acquired():
            timing.acquired()
            store.update_task(tid, progress=15)
        try:
            pre_wait = time.monotonic() - timing.created
            qt = QUEUE_POLICY.settings()["queue_timeout"]
            if qt and pre_wait >= qt:
                timing.queued(pre_wait)
                raise MuseGenerationError("Queue timeout reached before generation started")
            def prog_cb(p):
                store.update_task(tid, progress=p)
            res, acc_id = await _arun_generation(
                prompt, "video", timeout, on_progress=prog_cb,
                reference_images=spooled_refs, on_acquired=_on_acquired, on_account=timing.account,
                on_queue=timing.queued, on_error=timing.error, duration_sec=req_dur,
            )
            vurl = media_url(res["filename"])
            actual_dur = int(res.get("duration") or req_dur)
            store.update_task(tid, status="completed", progress=100, account=acc_id,
                              duration=actual_dur,
                              **timing.finish(),
                              url=vurl,
                              video={"url": vurl},
                              result={"url": vurl,
                                      "filename": res["filename"],
                                      "bytes": res["size"], "kind": res["kind"],
                                      "duration": actual_dur})
        except Exception as exc:  # noqa: BLE001
            store.update_task(tid, status="failed",
                              **timing.finish(), error=str(exc))
        finally:
            cleanup_spooled_refs(spool_files)

    if _can_use_async_generation():
        _spawn_async_task(async_worker())
    else:
        _spawn_task_thread(worker)
    return {"id": tid, "task_id": tid, "object": "video.task", "status": "queued",
            "progress": 10, "created_at": created_at}


@app.get("/v1/videos/{task_id}")
@app.get("/v1/videos/generations/{task_id}")
def get_video(task_id: str, _=Depends(auth)):
    t = store.get_task(task_id)
    if not t:
        raise HTTPException(404, "Task not found")
    out = dict(t)
    status = out.get("status")
    if status in ("succeeded", "success", "done"):
        out["status"] = "completed"
    if out.get("status") == "completed":
        out["progress"] = 100
    elif out.get("status") == "processing":
        # Progress reports observed milestones only; Muse exposes no percentage.
        out["progress"] = max(out.get("progress", 0) or 0, 15)
    vurl = out.get("url")
    if not vurl and isinstance(out.get("result"), dict):
        vurl = out["result"].get("url")
    if vurl:
        out["url"] = vurl
        if "video" not in out:
            out["video"] = {"url": vurl}
    return out


@app.get("/v1/videos/{task_id}/content")
@app.head("/v1/videos/{task_id}/content")
def get_video_content(task_id: str, _=Depends(auth)):
    """OpenAI Videos compatible content stream: serves finished task media as video/mp4.

    Gateways (New API, One API, etc.) fall back to `GET /v1/videos/{task_id}/content`
    when no direct upstream URL is available, avoiding a 410 proxy loop.
    """
    t = store.get_task(task_id)
    if not t:
        raise HTTPException(404, "Task not found")
    if t.get("kind") and t.get("kind") != "video":
        raise HTTPException(404, "Task is not a video task")
    result = t.get("result") if isinstance(t.get("result"), dict) else {}
    url = t.get("url") or result.get("url") or ""
    name = result.get("filename") or os.path.basename(str(url).split("?", 1)[0])
    name = os.path.basename(str(name or ""))
    if not name:
        raise HTTPException(404, "Video file is not available for this task yet")
    path = os.path.join(CFG.media_dir, name)
    if not os.path.isfile(path):
        raise HTTPException(404, "File not found")
    return FileResponse(path, media_type="video/mp4", filename=name,
                        headers={"Cache-Control": "private, no-store"})


# ------------------------- Chat (OpenAI Compatible) -------------------------
def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _chat_chunk(cid: str, created: int, model: str, delta: dict,
                finish: str | None = None) -> dict:
    return {"id": cid, "object": "chat.completion.chunk", "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _want_usage(stream_options) -> bool:
    """Check whether caller requested `stream_options.include_usage=true` so a final
    `choices: []` + `usage` chunk is emitted before [DONE] for frameworks like LangChain."""
    if isinstance(stream_options, dict):
        return bool(stream_options.get("include_usage"))
    return False


_CJK_CHARS = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
_ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def estimate_tokens(text: str | None) -> int:
    """Heuristic token estimate: 1 per CJK char, 1 per 4 other chars (rounded up); not upstream metering."""
    if not text:
        return 0
    cjk = len(_CJK_CHARS.findall(text))
    return cjk + -(-(len(text) - cjk) // 4)


def _chat_usage(prompt: str, completion: str) -> dict:
    """Return estimated usage when MUSE2API_ESTIMATE_USAGE=1, otherwise all zeros."""
    if not CFG.estimate_usage:
        return dict(_ZERO_USAGE)
    p, c = estimate_tokens(prompt), estimate_tokens(completion)
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def _usage_headers(headers: dict | None = None) -> dict:
    out = dict(headers or {})
    if CFG.estimate_usage:
        out["X-Muse2api-Usage"] = "estimated"
    return out


def _pace_text(text: str, chunk_size: int = 2, delay: float = 0.012):
    """Slice large text bursts into smooth typewriter-style micro-chunks.
    Tiny pieces (<= 3 chars) pass through immediately; larger DOM batch updates
    are paced at `chunk_size` chars per `delay` seconds.
    """
    if not text:
        return
    if len(text) <= 3 or delay <= 0:
        yield text
        return
    for i in range(0, len(text), chunk_size):
        yield text[i:i + chunk_size]
        if i + chunk_size < len(text):
            time.sleep(delay)


async def _apace_text(text: str, chunk_size: int = 16, delay: float = 0.008):
    """Adaptive non-blocking SSE text pacing: passes chunks straight through under concurrency > 16."""
    if not text:
        return
    if GEN_LOCK.active_count() > 16 or len(text) <= chunk_size or delay <= 0:
        yield text
        return
    for i in range(0, len(text), chunk_size):
        yield text[i:i + chunk_size]
        if i + chunk_size < len(text):
            await asyncio.sleep(delay)


_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _pick_chat_account(preferred_id: str | None = None) -> dict | None:
    """Pick an idle account for chat endpoints so chat never queues behind a busy video account."""
    busy = ACCOUNT_POOL.busy_snapshot()
    if preferred_id and preferred_id not in busy:
        acc = store.pick_account(
            preferred_id=preferred_id, rotate=False, exclude_ids=busy or None, record_use=False
        )
        if acc and acc.get("id") == preferred_id:
            return acc
    if busy:
        acc = store.pick_account(rotate=True, exclude_ids=busy, record_use=False)
        if acc:
            return acc
    return store.pick_account(rotate=True, record_use=False)


def _reasoning_enabled(req) -> bool:
    if not getattr(CFG, "stream_reasoning", True):
        return False
    effort = getattr(req, "reasoning_effort", None)
    if not effort and isinstance(getattr(req, "reasoning", None), dict):
        effort = req.reasoning.get("effort")
    if isinstance(effort, str) and effort.strip().lower() in ("none", "minimal", "off"):
        return False
    return True


def _tool_protocol_enabled(request: Request | None) -> bool:
    if request is not None:
        raw = (request.headers.get("x-muse2api-tool-protocol") or "").strip().lower()
        if raw in ("1", "true", "yes", "on"):
            return True
        if raw in ("0", "false", "no", "off"):
            return False
    return bool(CFG.tool_protocol)


def _extract_session_key(request: Request | None, req: Any = None) -> str | None:
    if request is not None:
        for hdr in ("x-session-id", "x-conversation-id", "x-thread-id"):
            val = (request.headers.get(hdr) or "").strip()
            if val:
                return val[:128]
    meta = getattr(req, "metadata", None)
    if isinstance(meta, dict):
        for key in ("session_id", "conversation_id", "thread_id"):
            val = str(meta.get(key) or "").strip()
            if val:
                return val[:128]
    return None


def _schedule_session_delete(account_id: str | None, session_id: str | None) -> None:
    if not account_id or not session_id:
        return
    if not getattr(CFG, "auto_delete_threads", True):
        return
    acc = store.get_account(account_id)
    if not acc or not acc.get("cookies"):
        return
    cookies = dict(acc["cookies"])
    expires = dict(acc.get("cookies_exp") or {})
    acc_proxy = copy.deepcopy(acc.get("proxy")) or None

    if getattr(CFG, "transport", "auto") != "browser" and rust_bridge.is_running(CFG, blocking=False):
        try:
            asyncio.get_running_loop()

            async def _arun():
                try:
                    await engine.adelete_chat_session(
                        cookies, session_id, expires=expires, account_id=account_id, proxy=acc_proxy
                    )
                except Exception:
                    pass

            _spawn_async_task(_arun())
            return
        except RuntimeError:
            pass

    def _run():
        try:
            engine.delete_chat_session(cookies, session_id, expires=expires, account_id=account_id)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def _schedule_deleted_entries(entries: list[ThreadEntry]) -> None:
    for entry in entries:
        _schedule_session_delete(entry.account_id, entry.session_id)


def _open_chat_stream(
    cookies: dict,
    prompt: str,
    expires: dict | None,
    timeout: int,
    account_id: str | None,
    *,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    emit_events: bool = False,
    session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
    full_prompt: str | None = None,
):
    kw: dict[str, Any] = {"account_id": account_id}
    if has_ref_arg:
        kw["reference_images"] = reference_images
    extra: dict[str, Any] = {}
    if attachments:
        extra["attachments"] = attachments
    if emit_events:
        extra["emit_events"] = True
    if session_id:
        extra["session_id"] = session_id
    if baseline_seq:
        extra["baseline_seq"] = baseline_seq
    if turn_meta is not None:
        extra["turn_meta"] = turn_meta
    if full_prompt and full_prompt != prompt:
        extra["full_prompt"] = full_prompt
    if extra:
        try:
            return safe_chat_stream(cookies, prompt, expires, timeout, **kw, **extra)
        except TypeError:
            # Fallback for test mocks with narrower signatures: keep only accepted kwargs.
            import inspect
            target_fn = getattr(safe_chat_stream, "side_effect", None)
            if not callable(target_fn):
                target_fn = safe_chat_stream
            try:
                params = inspect.signature(target_fn).parameters
                if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                    filtered = extra
                else:
                    filtered = {k: v for k, v in extra.items() if k in params}
            except (TypeError, ValueError):
                filtered = {}
            if filtered:
                try:
                    return safe_chat_stream(cookies, prompt, expires, timeout, **kw, **filtered)
                except TypeError:
                    pass
    return safe_chat_stream(cookies, prompt, expires, timeout, **kw)


def _iter_chat_stream_events(
    cookies: dict,
    prompt: str,
    expires: dict | None,
    timeout: int,
    account_id: str | None,
    reference_images: list[str] | None = None,
    *,
    attachments: list[dict] | None = None,
    session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
    full_prompt: str | None = None,
):
    """Yield normalized (kind, text) events from safe_chat_stream(emit_events=True)."""
    gen = _open_chat_stream(
        cookies,
        prompt,
        expires,
        timeout,
        account_id,
        reference_images=reference_images,
        attachments=attachments,
        emit_events=True,
        session_id=session_id,
        baseline_seq=baseline_seq,
        turn_meta=turn_meta,
        has_ref_arg=has_ref_arg,
        full_prompt=full_prompt,
    )
    for item in gen:
        if isinstance(item, tuple) and len(item) == 2:
            yield item[0], item[1]
        elif isinstance(item, str) and item:
            yield "text", item


def _prepare_thread_context(
    messages: list[Any],
    header_key: str,
    session_key: str | None,
) -> tuple[ThreadEntry | None, bool, dict | None]:
    if not getattr(CFG, "thread_cache_enabled", True) or not messages:
        return None, False, None
    hit, is_resync, expired = THREAD_CACHE.find(
        messages, header_key, session_key=session_key, mark_in_flight=True,
    )
    if expired:
        _schedule_deleted_entries(expired)
    return hit, is_resync, {"session_id": None, "seq": 0}


def _finalize_thread_session(
    acc_id: str,
    turn_meta: dict | None,
    messages: list[Any],
    header_key: str,
    session_key: str | None,
    *,
    assistant_reply: str | None = None,
    cached_session_id: str | None = None,
    tool_nonce: str | None = None,
) -> None:
    if cached_session_id:
        THREAD_CACHE.release(cached_session_id)
    if not turn_meta:
        return
    used_sid = turn_meta.get("session_id")
    if not used_sid:
        return
    actual_acc_id = str(turn_meta.get("account_id") or acc_id)
    used_seq = int(turn_meta.get("seq") or 0)
    if getattr(CFG, "thread_cache_enabled", True) and messages:
        cache_msgs = list(messages)
        if assistant_reply:
            cache_msgs.append({"role": "assistant", "content": assistant_reply})
        evicted = THREAD_CACHE.remember(
            used_sid,
            actual_acc_id,
            cache_msgs,
            header_key,
            baseline_seq=used_seq,
            session_key=session_key,
            tool_nonce=tool_nonce,
        )
        if evicted:
            _schedule_deleted_entries([e for e in evicted if e.session_id != used_sid])
    else:
        _schedule_session_delete(actual_acc_id, used_sid)


def _stream_events_with_session_retry(
    cookies: dict,
    send_prompt: str,
    full_prompt: str,
    expires: dict | None,
    timeout: int,
    acc_id: str,
    *,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    cached_session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
):
    yielded = False
    try:
        for ev in _iter_chat_stream_events(
            cookies,
            send_prompt,
            expires,
            timeout,
            acc_id,
            reference_images=reference_images,
            attachments=attachments,
            session_id=cached_session_id,
            baseline_seq=baseline_seq,
            turn_meta=turn_meta,
            has_ref_arg=has_ref_arg,
            full_prompt=full_prompt,
        ):
            yielded = True
            yield ev
        return
    except MuseAuthError:
        if cached_session_id:
            THREAD_CACHE.release(cached_session_id)
        raise
    except Exception:
        if yielded or not cached_session_id:
            if cached_session_id:
                THREAD_CACHE.release(cached_session_id)
            raise
        THREAD_CACHE.remove(cached_session_id)
        if turn_meta is not None:
            turn_meta["session_id"] = None
            turn_meta["seq"] = 0
        for ev in _iter_chat_stream_events(
            cookies,
            full_prompt,
            expires,
            timeout,
            acc_id,
            reference_images=reference_images,
            attachments=attachments,
            turn_meta=turn_meta,
            has_ref_arg=has_ref_arg,
            full_prompt=full_prompt,
        ):
            yield ev


_SYNC_GEN_DONE = object()


def _sync_gen_next(gen):
    try:
        return next(gen)
    except StopIteration:
        return _SYNC_GEN_DONE


async def _sync_gen_to_async(gen):
    """Bridge a sync generator onto asyncio without blocking the event loop (used for test mocks and browser fallback)."""
    try:
        while True:
            item = await asyncio.to_thread(_sync_gen_next, gen)
            if item is _SYNC_GEN_DONE:
                return
            yield item
    finally:
        if hasattr(gen, "close"):
            try:
                await asyncio.to_thread(gen.close)
            except Exception:
                pass


async def _aiter_chat_stream_events(
    cookies: dict,
    prompt: str,
    expires: dict | None,
    timeout: int,
    account_id: str | None,
    *,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
    full_prompt: str | None = None,
):
    if _can_use_async_chat():
        async for item in asafe_chat_stream(
            cookies,
            prompt,
            expires,
            timeout,
            account_id,
            reference_images=reference_images,
            attachments=attachments,
            emit_events=True,
            session_id=session_id,
            baseline_seq=baseline_seq,
            turn_meta=turn_meta,
            full_prompt=full_prompt,
        ):
            if isinstance(item, tuple) and len(item) == 2:
                yield item[0], item[1]
            elif isinstance(item, str) and item:
                yield "text", item
        return

    gen = _iter_chat_stream_events(
        cookies,
        prompt,
        expires,
        timeout,
        account_id,
        reference_images=reference_images,
        attachments=attachments,
        session_id=session_id,
        baseline_seq=baseline_seq,
        turn_meta=turn_meta,
        has_ref_arg=has_ref_arg,
        full_prompt=full_prompt,
    )
    async for ev in _sync_gen_to_async(gen):
        yield ev


async def _astream_events_with_session_retry(
    cookies: dict,
    send_prompt: str,
    full_prompt: str,
    expires: dict | None,
    timeout: int,
    acc_id: str,
    *,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    cached_session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
):
    yielded = False
    try:
        async for ev in _aiter_chat_stream_events(
            cookies,
            send_prompt,
            expires,
            timeout,
            acc_id,
            reference_images=reference_images,
            attachments=attachments,
            session_id=cached_session_id,
            baseline_seq=baseline_seq,
            turn_meta=turn_meta,
            has_ref_arg=has_ref_arg,
            full_prompt=full_prompt,
        ):
            yielded = True
            yield ev
        return
    except MuseAuthError:
        if cached_session_id:
            THREAD_CACHE.release(cached_session_id)
        raise
    except Exception:
        if yielded or not cached_session_id:
            if cached_session_id:
                THREAD_CACHE.release(cached_session_id)
            raise
        THREAD_CACHE.remove(cached_session_id)
        if turn_meta is not None:
            turn_meta["session_id"] = None
            turn_meta["seq"] = 0
        async for ev in _aiter_chat_stream_events(
            cookies,
            full_prompt,
            expires,
            timeout,
            acc_id,
            reference_images=reference_images,
            attachments=attachments,
            turn_meta=turn_meta,
            has_ref_arg=has_ref_arg,
            full_prompt=full_prompt,
        ):
            yield ev


async def _acollect_chat_with_reasoning(
    cookies: dict,
    send_prompt: str,
    expires: dict | None,
    timeout: int,
    account_id: str | None,
    reference_images: list[str] | None = None,
    *,
    attachments: list[dict] | None = None,
    full_prompt: str | None = None,
    cached_session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
    request: Request | None = None,
    collect_media: list[dict] | None = None,
) -> tuple[str, str]:
    text_parts: list[str] = []
    reason_parts: list[str] = []
    async for kind, chunk in _astream_events_with_session_retry(
        cookies,
        send_prompt,
        full_prompt or send_prompt,
        expires,
        timeout,
        account_id or "",
        reference_images=reference_images,
        attachments=attachments,
        cached_session_id=cached_session_id,
        baseline_seq=baseline_seq,
        turn_meta=turn_meta,
        has_ref_arg=has_ref_arg,
    ):
        if kind == "reasoning":
            reason_parts.append(chunk)
        elif kind == "media" and isinstance(chunk, dict):
            if collect_media is not None:
                collect_media.append(chunk)
            else:
                md = _format_chat_media_markdown(chunk, request=request)
                if md:
                    text_parts.append(md)
        else:
            text_parts.append(chunk)
    return "".join(text_parts), "".join(reason_parts)


async def _arun_structured_turn(
    cookies: dict,
    send_prompt: str,
    expires: dict | None,
    timeout: int,
    acc_id: str,
    spec: dict,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    full_prompt: str | None = None,
    cached_session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
) -> str:
    meta = turn_meta if turn_meta is not None else {"session_id": None, "seq": 0}
    raw, _ = await _acollect_chat_with_reasoning(
        cookies, send_prompt, expires, timeout, acc_id,
        reference_images=reference_images, attachments=attachments,
        full_prompt=full_prompt, cached_session_id=cached_session_id,
        baseline_seq=baseline_seq, turn_meta=meta,
    )
    ok, normalized, errs = extract_and_validate_json(raw, spec)
    if ok and normalized is not None:
        return normalized
    for attempt in (1, 2):
        repair_prompt = build_repair_prompt(errs, attempt, max_attempts=2)
        sid = meta.get("session_id")
        bseq = int(meta.get("seq") or 0)
        raw, _ = await _acollect_chat_with_reasoning(
            cookies, repair_prompt, expires, timeout, acc_id,
            reference_images=None, cached_session_id=sid,
            baseline_seq=bseq, turn_meta=meta,
        )
        ok, normalized, errs = extract_and_validate_json(raw, spec)
        if ok and normalized is not None:
            return normalized
    raise MuseGenerationError("Structured output validation failed: " + "; ".join(errs[:3]))


async def _arun_upgraded_tool_turn(
    cookies: dict,
    send_prompt: str,
    expires: dict | None,
    timeout: int,
    acc_id: str,
    tools: list | None,
    tool_choice: Any = None,
    parallel_tool_calls: bool | None = True,
    reference_images: list[str] | None = None,
    attachments: list[dict] | None = None,
    full_prompt: str | None = None,
    cached_session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
    request: Request | None = None,
    expected_nonce: str | None = None,
) -> tuple[list[dict] | None, str]:
    allowed = tool_names_from_tools(tools)
    meta = turn_meta if turn_meta is not None else {"session_id": None, "seq": 0}
    media_items: list[dict] = []
    raw, _ = await _acollect_chat_with_reasoning(
        cookies, send_prompt, expires, timeout, acc_id,
        reference_images=reference_images, attachments=attachments,
        full_prompt=full_prompt, cached_session_id=cached_session_id,
        baseline_seq=baseline_seq, turn_meta=meta, has_ref_arg=has_ref_arg,
        request=request, collect_media=media_items,
    )
    media_suffix = "".join(_format_chat_media_markdown(m, request=request) for m in media_items)
    parse_errs: list[str] = []
    calls, text, malformed = parse_upgraded_tool_response(
        raw, allowed_names=allowed, tool_choice=tool_choice, parallel_tool_calls=parallel_tool_calls,
        expected_nonce=expected_nonce, tools=tools, errors_out=parse_errs,
    )
    if not malformed:
        if not calls and media_suffix:
            text = _SANDBOX_MD_LINK_RE.sub("", text or "").rstrip() + media_suffix
        return calls, text
    mode, forced_name = normalize_tool_choice(tool_choice)
    nonce_hint = f',"_nonce":{json.dumps(expected_nonce)}' if expected_nonce else ""
    if mode == "named" and forced_name:
        err_msg = f'Output must be a single valid JSON object: {{"mode":"op"{nonce_hint},"ops":[{{"name":{json.dumps(forced_name)},"args":{{...}}}}]}}'
    elif mode == "required":
        err_msg = f'Output must be a single valid JSON object with "mode":"op" and at least one item in "ops": {{"mode":"op"{nonce_hint},"ops":[{{"name":"<operation_name>","args":{{...}}}}]}}'
    else:
        err_msg = f'Output must be a single valid JSON object matching {{"mode":"op"{nonce_hint},"ops":[{{"name":"<operation_name>","args":{{...}}}}]}} or {{"mode":"reply","text":"<answer>"}}'
    repair_errs = parse_errs[:4] + [err_msg] if parse_errs else [err_msg]
    repair_prompt = build_repair_prompt(repair_errs, 1, max_attempts=1)
    sid = meta.get("session_id")
    bseq = int(meta.get("seq") or 0)
    media_items2: list[dict] = []
    raw2, _ = await _acollect_chat_with_reasoning(
        cookies, repair_prompt, expires, timeout, acc_id,
        reference_images=None, cached_session_id=sid,
        baseline_seq=bseq, turn_meta=meta, has_ref_arg=has_ref_arg,
        request=request, collect_media=media_items2,
    )
    if media_items2:
        media_suffix += "".join(_format_chat_media_markdown(m, request=request) for m in media_items2)
    calls2, text2, malformed2 = parse_upgraded_tool_response(
        raw2, allowed_names=allowed, tool_choice=tool_choice, parallel_tool_calls=parallel_tool_calls,
        expected_nonce=expected_nonce, tools=tools,
    )
    if not malformed2:
        if not calls2 and media_suffix:
            text2 = _SANDBOX_MD_LINK_RE.sub("", text2 or "").rstrip() + media_suffix
        return calls2, text2
    return None, media_suffix.strip()


def _collect_chat_with_reasoning(
    cookies: dict,
    send_prompt: str,
    expires: dict | None,
    timeout: int,
    account_id: str | None,
    reference_images: list[str] | None = None,
    *,
    attachments: list[dict] | None = None,
    full_prompt: str | None = None,
    cached_session_id: str | None = None,
    baseline_seq: int = 0,
    turn_meta: dict | None = None,
    has_ref_arg: bool = True,
    request: Request | None = None,
    collect_media: list[dict] | None = None,
) -> tuple[str, str]:
    text_parts: list[str] = []
    reason_parts: list[str] = []
    for kind, chunk in _stream_events_with_session_retry(
        cookies,
        send_prompt,
        full_prompt or send_prompt,
        expires,
        timeout,
        account_id or "",
        reference_images=reference_images,
        attachments=attachments,
        cached_session_id=cached_session_id,
        baseline_seq=baseline_seq,
        turn_meta=turn_meta,
        has_ref_arg=has_ref_arg,
    ):
        if kind == "reasoning":
            reason_parts.append(chunk)
        elif kind == "media" and isinstance(chunk, dict):
            if collect_media is not None:
                collect_media.append(chunk)
            else:
                md = _format_chat_media_markdown(chunk, request=request)
                if md:
                    text_parts.append(md)
        else:
            text_parts.append(chunk)
    return "".join(text_parts), "".join(reason_parts)


def _run_structured_turn(cookies: dict, send_prompt: str, expires: dict | None,
                         timeout: int, acc_id: str, spec: dict,
                         reference_images: list[str] | None = None,
                         attachments: list[dict] | None = None,
                         full_prompt: str | None = None,
                         cached_session_id: str | None = None,
                         baseline_seq: int = 0,
                         turn_meta: dict | None = None) -> str:
    meta = turn_meta if turn_meta is not None else {"session_id": None, "seq": 0}
    raw, _ = _collect_chat_with_reasoning(
        cookies, send_prompt, expires, timeout, acc_id,
        reference_images=reference_images, attachments=attachments,
        full_prompt=full_prompt, cached_session_id=cached_session_id,
        baseline_seq=baseline_seq, turn_meta=meta,
    )
    ok, normalized, errs = extract_and_validate_json(raw, spec)
    if ok and normalized is not None:
        return normalized
    for attempt in (1, 2):
        repair_prompt = build_repair_prompt(errs, attempt, max_attempts=2)
        sid = meta.get("session_id")
        bseq = int(meta.get("seq") or 0)
        raw, _ = _collect_chat_with_reasoning(
            cookies, repair_prompt, expires, timeout, acc_id,
            reference_images=None, cached_session_id=sid,
            baseline_seq=bseq, turn_meta=meta,
        )
        ok, normalized, errs = extract_and_validate_json(raw, spec)
        if ok and normalized is not None:
            return normalized
    raise MuseGenerationError("Structured output validation failed: " + "; ".join(errs[:3]))


def _run_upgraded_tool_turn(cookies: dict, send_prompt: str, expires: dict | None,
                            timeout: int, acc_id: str, tools: list | None,
                            tool_choice: Any = None,
                            parallel_tool_calls: bool | None = True,
                            reference_images: list[str] | None = None,
                            attachments: list[dict] | None = None,
                            full_prompt: str | None = None,
                            cached_session_id: str | None = None,
                            baseline_seq: int = 0,
                            turn_meta: dict | None = None,
                            has_ref_arg: bool = True,
                            request: Request | None = None,
                            expected_nonce: str | None = None) -> tuple[list[dict] | None, str]:
    allowed = tool_names_from_tools(tools)
    meta = turn_meta if turn_meta is not None else {"session_id": None, "seq": 0}
    media_items: list[dict] = []
    raw, _ = _collect_chat_with_reasoning(
        cookies, send_prompt, expires, timeout, acc_id,
        reference_images=reference_images, attachments=attachments,
        full_prompt=full_prompt, cached_session_id=cached_session_id,
        baseline_seq=baseline_seq, turn_meta=meta, has_ref_arg=has_ref_arg,
        request=request, collect_media=media_items,
    )
    media_suffix = "".join(_format_chat_media_markdown(m, request=request) for m in media_items)
    parse_errs: list[str] = []
    calls, text, malformed = parse_upgraded_tool_response(
        raw, allowed_names=allowed, tool_choice=tool_choice, parallel_tool_calls=parallel_tool_calls,
        expected_nonce=expected_nonce, tools=tools, errors_out=parse_errs,
    )
    if not malformed:
        if not calls and media_suffix:
            text = _SANDBOX_MD_LINK_RE.sub("", text or "").rstrip() + media_suffix
        return calls, text
    mode, forced_name = normalize_tool_choice(tool_choice)
    nonce_hint = f',"_nonce":{json.dumps(expected_nonce)}' if expected_nonce else ""
    if mode == "named" and forced_name:
        err_msg = f'Output must be a single valid JSON object: {{"mode":"op"{nonce_hint},"ops":[{{"name":{json.dumps(forced_name)},"args":{{...}}}}]}}'
    elif mode == "required":
        err_msg = f'Output must be a single valid JSON object with "mode":"op" and at least one item in "ops": {{"mode":"op"{nonce_hint},"ops":[{{"name":"<operation_name>","args":{{...}}}}]}}'
    else:
        err_msg = f'Output must be a single valid JSON object matching {{"mode":"op"{nonce_hint},"ops":[{{"name":"<operation_name>","args":{{...}}}}]}} or {{"mode":"reply","text":"<answer>"}}'
    repair_errs = parse_errs[:4] + [err_msg] if parse_errs else [err_msg]
    repair_prompt = build_repair_prompt(repair_errs, 1, max_attempts=1)
    sid = meta.get("session_id")
    bseq = int(meta.get("seq") or 0)
    media_items2: list[dict] = []
    raw2, _ = _collect_chat_with_reasoning(
        cookies, repair_prompt, expires, timeout, acc_id,
        reference_images=None, cached_session_id=sid,
        baseline_seq=bseq, turn_meta=meta, has_ref_arg=has_ref_arg,
        request=request, collect_media=media_items2,
    )
    if media_items2:
        media_suffix += "".join(_format_chat_media_markdown(m, request=request) for m in media_items2)
    calls2, text2, malformed2 = parse_upgraded_tool_response(
        raw2, allowed_names=allowed, tool_choice=tool_choice, parallel_tool_calls=parallel_tool_calls,
        expected_nonce=expected_nonce, tools=tools,
    )
    if not malformed2:
        if not calls2 and media_suffix:
            text2 = _SANDBOX_MD_LINK_RE.sub("", text2 or "").rstrip() + media_suffix
        return calls2, text2
    # Never leak raw malformed JSON envelope to the client.
    return None, media_suffix.strip()


@app.post("/v1/chat/completions")
async def chat_completions(req: ChatRequest, response: Response = None,
                           request: Request = None, _=Depends(auth)):
    """OpenAI-compatible chat endpoint for agent and LLM clients.

    Note: muse.ai web is an auto-routing agent without a model selector, so all requests
    go to the same web assistant; `model` is kept for client compatibility.
    When `tools` are provided and tool_protocol is enabled, a prompt protocol translates
    model JSON back into OpenAI `tool_calls`.
    """
    struct_spec = normalize_response_format(req.response_format)
    use_upgraded_tools = bool(_tool_protocol_enabled(request) and req.tools and not struct_spec
                              and normalize_tool_choice(req.tool_choice)[0] != "none")
    prompt = build_chat_prompt(req.messages, op_protocol=use_upgraded_tools) or (req.prompt or "").strip()
    if not prompt:
        raise HTTPException(400, "messages is empty")

    struct_note = build_structured_output_prompt(struct_spec) if struct_spec else ""
    has_tool_note = bool((not struct_note) and use_upgraded_tools and tool_names_from_tools(req.tools))

    # Validate/normalize images into Data URLs upfront (400 on invalid/oversized); no-op for text-only chat.
    refs = chat_images(req.messages)
    images = await asyncio.to_thread(_prepare_reference_images, refs) if refs else []
    raw_atts = chat_attachments(req.messages)
    attachments = await asyncio.to_thread(_prepare_chat_attachments, raw_atts) if raw_atts else []
    _enforce_combined_media_budget(images, attachments)

    model = resolve_model(req.model, default="muse-spark")
    timeout = int(req.timeout or CFG.chat_timeout)
    session_key = _extract_session_key(request, req)
    header_key = f"chat:{model}:tp={int(has_tool_note)}:st={int(bool(struct_note))}"
    hit, is_resync, turn_meta = _prepare_thread_context(req.messages, header_key, session_key)
    if turn_meta is None and not CFG.thread_cache_enabled:
        turn_meta = {"session_id": None, "seq": 0}
    acc = _pick_chat_account(preferred_id=hit.account_id) if hit else _pick_chat_account()
    if not acc:
        if hit:
            THREAD_CACHE.release(hit.session_id)
        raise HTTPException(400, "No available accounts, import cookies first")

    tool_note = ""
    tool_nonce: str | None = None
    if struct_note:
        prompt = prompt + "\n\n" + struct_note
    elif use_upgraded_tools:
        # Reuse the cached session nonce so multi-turn Muse threads stay consistent.
        tool_nonce = (hit.tool_nonce if hit and hit.tool_nonce else generate_tool_nonce())
        tool_note = build_upgraded_tools_prompt(req.tools, req.tool_choice, req.parallel_tool_calls, nonce=tool_nonce)
        if tool_note:
            prompt = prompt + "\n\n" + tool_note

    cid = "chatcmpl-" + uuid.uuid4().hex[:24]
    created = int(time.time())
    acc_id = acc["id"]
    cookies = acc["cookies"]
    expires = acc.get("cookies_exp")

    cached_sid: str | None = None
    cached_seq = 0
    send_prompt = prompt
    if hit and acc_id == hit.account_id:
        delta_prompt = (
            build_chat_prompt(req.messages, resync=True, op_protocol=use_upgraded_tools)
            if is_resync
            else build_chat_prompt(req.messages[hit.messages_count:], update=True, op_protocol=use_upgraded_tools)
        )
        if delta_prompt:
            cached_sid = hit.session_id
            cached_seq = hit.baseline_seq
            suffix = struct_note or tool_note
            send_prompt = delta_prompt + ("\n\n" + suffix if suffix else "")
    if hit and not cached_sid:
        THREAD_CACHE.release(hit.session_id)

    def tool_call_deltas(calls: list[dict]) -> list[list[dict]]:
        """Emit OpenAI tool_call deltas in two chunks: id/name first, then arguments."""
        head = [{"index": i, "id": c["id"], "type": "function",
                 "function": {"name": c["function"]["name"], "arguments": ""}}
                for i, c in enumerate(calls)]
        body = [{"index": i, "function": {"arguments": c["function"]["arguments"]}}
                for i, c in enumerate(calls)]
        return [head, body]

    want_reasoning = _reasoning_enabled(req)

    if req.stream:
        async def async_stream():
            try:
                # Emit initial role: assistant chunk immediately so clients show the live cursor right away
                yield _sse(_chat_chunk(cid, created, model, {"role": "assistant"}))

                raw_out: list[str] = []

                async def _text_only_tee():
                    async for kind, piece in _astream_events_with_session_retry(
                        cookies, send_prompt, prompt, expires, timeout, acc_id,
                        reference_images=images,
                        attachments=attachments,
                        cached_session_id=cached_sid,
                        baseline_seq=cached_seq,
                        turn_meta=turn_meta,
                    ):
                        if kind == "reasoning":
                            if want_reasoning and piece:
                                yield ("reasoning", piece)
                            continue
                        if kind == "media" and isinstance(piece, dict):
                            md = _format_chat_media_markdown(piece, request=request)
                            if md:
                                raw_out.append(md)
                                yield ("text", md)
                            continue
                        raw_out.append(piece)
                        yield ("text", piece)
                if struct_spec:
                    validated = await _arun_structured_turn(
                        cookies, send_prompt, expires, timeout, acc_id, struct_spec,
                        reference_images=images, attachments=attachments,
                        full_prompt=prompt, cached_session_id=cached_sid,
                        baseline_seq=cached_seq, turn_meta=turn_meta,
                    )
                    raw_out.append(validated)
                    async for piece in _apace_text(validated):
                        yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                    yield _sse(_chat_chunk(cid, created, model, {}, finish="stop"))
                elif use_upgraded_tools and tool_note:
                    calls, rest = await _arun_upgraded_tool_turn(
                        cookies, send_prompt, expires, timeout, acc_id,
                        req.tools, req.tool_choice, req.parallel_tool_calls,
                        reference_images=images, attachments=attachments,
                        full_prompt=prompt, cached_session_id=cached_sid,
                        baseline_seq=cached_seq, turn_meta=turn_meta,
                        request=request, expected_nonce=tool_nonce,
                    )
                    if calls:
                        raw_out.append(json.dumps(calls, ensure_ascii=False))
                        if rest:
                            async for piece in _apace_text(rest):
                                yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                        for piece in tool_call_deltas(calls):
                            yield _sse(_chat_chunk(cid, created, model, {"tool_calls": piece}))
                        yield _sse(_chat_chunk(cid, created, model, {}, finish="tool_calls"))
                    else:
                        if rest:
                            raw_out.append(rest)
                            async for piece in _apace_text(rest):
                                yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                        yield _sse(_chat_chunk(cid, created, model, {}, finish="stop"))
                elif not tool_note:
                    async for kind, chunk in _text_only_tee():
                        if kind == "reasoning":
                            async for piece in _apace_text(chunk):
                                yield _sse(_chat_chunk(cid, created, model, {"reasoning_content": piece}))
                        else:
                            async for piece in _apace_text(chunk):
                                yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                    yield _sse(_chat_chunk(cid, created, model, {}, finish="stop"))
                else:
                    buf, mode = "", None
                    async for kind, chunk in _text_only_tee():
                        if kind == "reasoning":
                            async for piece in _apace_text(chunk):
                                yield _sse(_chat_chunk(cid, created, model, {"reasoning_content": piece}))
                            continue
                        if mode == "text":
                            async for piece in _apace_text(chunk):
                                yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                            continue
                        buf += chunk
                        if mode is None:
                            head = buf.lstrip()
                            if len(head) >= 2:
                                if head[0] in "{[" or head.startswith("```"):
                                    mode = "maybe_tool"
                                else:
                                    mode = "text"
                                    async for piece in _apace_text(buf):
                                        yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                                    buf = ""
                    if mode == "text":
                        yield _sse(_chat_chunk(cid, created, model, {}, finish="stop"))
                    else:
                        calls, rest = parse_tool_calls(buf)
                        if calls:
                            if rest:
                                async for piece in _apace_text(rest):
                                    yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                            for piece in tool_call_deltas(calls):
                                yield _sse(_chat_chunk(cid, created, model, {"tool_calls": piece}))
                            yield _sse(_chat_chunk(cid, created, model, {}, finish="tool_calls"))
                        else:
                            if buf:
                                async for piece in _apace_text(buf):
                                    yield _sse(_chat_chunk(cid, created, model, {"content": piece}))
                            yield _sse(_chat_chunk(cid, created, model, {}, finish="stop"))
                if _want_usage(req.stream_options):
                    yield _sse({"id": cid, "object": "chat.completion.chunk",
                                "created": created, "model": model,
                                "choices": [],
                                "usage": _chat_usage(prompt, "".join(raw_out))})
                _finalize_thread_session(
                    acc_id, turn_meta, req.messages, header_key, session_key,
                    assistant_reply="".join(raw_out), cached_session_id=cached_sid,
                    tool_nonce=tool_nonce,
                )
                yield "data: [DONE]\n\n"
            except MuseAuthError as exc:
                yield _sse({"error": {"message": str(exc), "type": "auth_error", "code": 401}})
            except MuseGenerationError as exc:
                yield _sse({"error": {"message": str(exc), "type": "server_error", "code": 502}})
            except Exception as exc:
                yield _sse({"error": {"message": f"Internal error: {exc}", "type": "server_error", "code": 500}})
            finally:
                if cached_sid:
                    THREAD_CACHE.release(cached_sid)
        return StreamingResponse(async_stream(), media_type="text/event-stream",
                                 headers=_usage_headers(_SSE_HEADERS))

    try:
        if struct_spec:
            result = await _arun_structured_turn(
                cookies, send_prompt, expires, timeout, acc_id, struct_spec,
                reference_images=images, attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
            )
            reasoning_text = ""
        elif use_upgraded_tools and tool_note:
            result = await _arun_upgraded_tool_turn(
                cookies, send_prompt, expires, timeout, acc_id,
                req.tools, req.tool_choice, req.parallel_tool_calls,
                reference_images=images, attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
                request=request, expected_nonce=tool_nonce,
            )
            reasoning_text = ""
        else:
            result, reasoning_text = await _acollect_chat_with_reasoning(
                cookies, send_prompt, expires, timeout, acc_id, images,
                attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
                request=request,
            )
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc))
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc))
    finally:
        if cached_sid:
            THREAD_CACHE.release(cached_sid)

    if use_upgraded_tools and tool_note and isinstance(result, tuple):
        reply_for_cache = result[1]
    elif isinstance(result, str):
        reply_for_cache = result
    else:
        reply_for_cache = None
    _finalize_thread_session(
        acc_id, turn_meta, req.messages, header_key, session_key,
        assistant_reply=reply_for_cache, cached_session_id=cached_sid,
        tool_nonce=tool_nonce,
    )
    if response is not None:
        response.headers.update(_usage_headers())
    if use_upgraded_tools and tool_note:
        calls, rest = result
        usage = _chat_usage(prompt, rest or json.dumps(calls or [], ensure_ascii=False))
        if calls:
            msg_obj = {"role": "assistant", "content": rest or None, "tool_calls": calls}
            return {"id": cid, "object": "chat.completion", "created": created,
                    "model": model,
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg_obj}],
                    "usage": usage}
        return {"id": cid, "object": "chat.completion", "created": created,
                "model": model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": rest}}],
                "usage": usage}
    text = result
    usage = _chat_usage(prompt, text)
    if tool_note:
        calls, rest = parse_tool_calls(text)
        if calls:
            msg_obj = {"role": "assistant", "content": rest or None, "tool_calls": calls}
            if want_reasoning and reasoning_text:
                msg_obj["reasoning_content"] = reasoning_text
            return {"id": cid, "object": "chat.completion", "created": created,
                    "model": model,
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg_obj}],
                    "usage": usage}
    msg_obj = {"role": "assistant", "content": text}
    if want_reasoning and reasoning_text:
        msg_obj["reasoning_content"] = reasoning_text
    return {"id": cid, "object": "chat.completion", "created": created,
            "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": msg_obj}],
            "usage": usage}


def _responses_messages(req: ResponsesRequest) -> list[ChatMessage]:
    """Normalize Responses API instructions and input into ChatMessage list."""
    msgs: list[ChatMessage] = []
    if req.instructions:
        msgs.append(ChatMessage(role="system", content=req.instructions))
    inp = req.input
    if isinstance(inp, str):
        msgs.append(ChatMessage(role="user", content=inp))
        return msgs
    if isinstance(inp, list):
        for item in inp:
            if isinstance(item, str):
                msgs.append(ChatMessage(role="user", content=item))
                continue
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if item.get("role"):                      # message item
                msgs.append(ChatMessage(role=item["role"],
                                        content=item.get("content")))
            elif itype == "input_text":
                msgs.append(ChatMessage(role="user", content=item.get("text")))
            elif itype in ("input_image", "input_file", "input_audio", "input_video"):
                msgs.append(ChatMessage(role="user", content=[item]))
            elif itype == "function_call_output":
                msgs.append(ChatMessage(
                    role="tool",
                    tool_call_id=str(item.get("call_id") or ""),
                    content=str(item.get("output") or ""),
                ))
            elif itype == "function_call":
                raw_args = item.get("arguments")
                if not isinstance(raw_args, str):
                    raw_args = json.dumps(raw_args if raw_args is not None else {}, ensure_ascii=False)
                msgs.append(ChatMessage(
                    role="assistant",
                    tool_calls=[{
                        "id": str(item.get("call_id") or item.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(item.get("name") or ""),
                            "arguments": raw_args,
                        },
                    }],
                ))
    return msgs


def _sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/v1/responses")
async def responses_api(req: ResponsesRequest, response: Response = None,
                        request: Request = None, _=Depends(auth)):
    """OpenAI Responses API (used by Codex CLI), supporting text, media, structured JSON, and function tools."""
    messages = _responses_messages(req)
    use_upgraded_tools = _tool_protocol_enabled(request)
    prompt = build_chat_prompt(messages, op_protocol=use_upgraded_tools)
    if not prompt:
        raise HTTPException(400, "input is empty")

    struct_spec = normalize_response_format(text_config=req.text)
    struct_note = build_structured_output_prompt(struct_spec) if struct_spec else ""
    resp_tools = [
        t for t in (req.tools or ())
        if isinstance(t, dict)
        and t.get("type") in (None, "", "function")
        and (t.get("name") or isinstance(t.get("function"), dict))
    ]
    has_resp_tool_note = bool((not struct_note) and resp_tools)

    # Same as /v1/chat/completions: upload input_image assets with zero overhead for text-only requests.
    refs = chat_images(messages)
    images = await asyncio.to_thread(_prepare_reference_images, refs) if refs else []
    raw_atts = chat_attachments(messages)
    attachments = await asyncio.to_thread(_prepare_chat_attachments, raw_atts) if raw_atts else []
    _enforce_combined_media_budget(images, attachments)

    model = resolve_model(req.model, default="muse-spark")
    timeout = int(req.timeout or CFG.chat_timeout)
    session_key = _extract_session_key(request, req)
    header_key = f"responses:{model}:tp={int(has_resp_tool_note)}:st={int(bool(struct_note))}"
    hit, is_resync, turn_meta = _prepare_thread_context(messages, header_key, session_key)
    if turn_meta is None and not CFG.thread_cache_enabled:
        turn_meta = {"session_id": None, "seq": 0}
    acc = _pick_chat_account(preferred_id=hit.account_id) if hit else _pick_chat_account()
    if not acc:
        if hit:
            THREAD_CACHE.release(hit.session_id)
        raise HTTPException(400, "No available accounts, import cookies first")

    tool_nonce: str | None = None
    tool_note = ""
    if struct_note:
        prompt = prompt + "\n\n" + struct_note
    elif resp_tools:
        if use_upgraded_tools:
            tool_nonce = (hit.tool_nonce if hit and hit.tool_nonce else generate_tool_nonce())
            tool_note = build_upgraded_tools_prompt(
                resp_tools, tool_choice=req.tool_choice,
                parallel_tool_calls=req.parallel_tool_calls,
                nonce=tool_nonce,
            )
        else:
            tool_note = build_tools_prompt(resp_tools)
        if tool_note:
            prompt = prompt + "\n\n" + tool_note

    rid = "resp_" + uuid.uuid4().hex[:24]
    mid = "msg_" + uuid.uuid4().hex[:24]
    created = int(time.time())
    acc_id, cookies, expires = acc["id"], acc["cookies"], acc.get("cookies_exp")

    cached_sid: str | None = None
    cached_seq = 0
    send_prompt = prompt
    if hit and acc_id == hit.account_id:
        delta_prompt = (
            build_chat_prompt(messages, resync=True, op_protocol=use_upgraded_tools)
            if is_resync
            else build_chat_prompt(messages[hit.messages_count:], update=True, op_protocol=use_upgraded_tools)
        )
        if delta_prompt:
            cached_sid = hit.session_id
            cached_seq = hit.baseline_seq
            suffix = struct_note or tool_note
            send_prompt = delta_prompt + ("\n\n" + suffix if suffix else "")
    if hit and not cached_sid:
        THREAD_CACHE.release(hit.session_id)

    def _to_response_call_items(calls: list[dict]) -> list[dict]:
        items = []
        for c in calls:
            fn = c.get("function") or {}
            items.append({
                "type": "function_call",
                "id": "fc_" + uuid.uuid4().hex[:20],
                "call_id": c["id"],
                "name": fn.get("name") or "",
                "arguments": fn.get("arguments") or "{}",
                "status": "completed",
            })
        return items

    def envelope(status: str, text: str = "", call_items: list[dict] | None = None) -> dict:
        done = status == "completed"
        usage_src = text + (json.dumps(call_items, ensure_ascii=False) if call_items else "")
        u = _chat_usage(prompt, usage_src) if done else _ZERO_USAGE
        out_items: list[dict] = []
        if text or not call_items:
            out_items.append({
                "type": "message", "id": mid, "role": "assistant",
                "status": "completed" if done else "in_progress",
                "content": ([{"type": "output_text", "text": text,
                              "annotations": []}] if text else []),
            })
        if call_items:
            out_items.extend(call_items)
        return {"id": rid, "object": "response", "created_at": created,
                "status": status, "model": model,
                "output": out_items,
                "usage": {"input_tokens": u["prompt_tokens"],
                          "output_tokens": u["completion_tokens"],
                          "total_tokens": u["total_tokens"]}}

    if req.stream:
        async def async_stream():
            try:
                yield _sse_event("response.created", {
                    "type": "response.created",
                    "response": envelope("in_progress")})

                def _emit_message(text_val: str, out_idx: int):
                    yield _sse_event("response.output_item.added", {
                        "type": "response.output_item.added", "output_index": out_idx,
                        "item": {"id": mid, "type": "message", "role": "assistant",
                                 "status": "in_progress", "content": []}})
                    yield _sse_event("response.content_part.added", {
                        "type": "response.content_part.added", "item_id": mid,
                        "output_index": out_idx, "content_index": 0,
                        "part": {"type": "output_text", "text": "",
                                 "annotations": []}})
                    if text_val:
                        yield _sse_event("response.output_text.delta", {
                            "type": "response.output_text.delta", "item_id": mid,
                            "output_index": out_idx, "content_index": 0, "delta": text_val})
                    yield _sse_event("response.output_text.done", {
                        "type": "response.output_text.done", "item_id": mid,
                        "output_index": out_idx, "content_index": 0, "text": text_val})
                    yield _sse_event("response.content_part.done", {
                        "type": "response.content_part.done", "item_id": mid,
                        "output_index": out_idx, "content_index": 0,
                        "part": {"type": "output_text", "text": text_val,
                                 "annotations": []}})
                    yield _sse_event("response.output_item.done", {
                        "type": "response.output_item.done", "output_index": out_idx,
                        "item": {"id": mid, "type": "message", "role": "assistant",
                                 "status": "completed",
                                 "content": [{"type": "output_text", "text": text_val,
                                              "annotations": []}]}})

                def _emit_calls(call_items: list[dict], start_idx: int):
                    for offset, ci in enumerate(call_items):
                        idx = start_idx + offset
                        yield _sse_event("response.output_item.added", {
                            "type": "response.output_item.added", "output_index": idx,
                            "item": {**ci, "arguments": "", "status": "in_progress"}})
                        if ci["arguments"]:
                            yield _sse_event("response.function_call_arguments.delta", {
                                "type": "response.function_call_arguments.delta",
                                "item_id": ci["id"], "output_index": idx,
                                "delta": ci["arguments"]})
                        yield _sse_event("response.function_call_arguments.done", {
                            "type": "response.function_call_arguments.done",
                            "item_id": ci["id"], "output_index": idx,
                            "arguments": ci["arguments"]})
                        yield _sse_event("response.output_item.done", {
                            "type": "response.output_item.done", "output_index": idx,
                            "item": ci})

                if tool_note:
                    if use_upgraded_tools:
                        calls, rest = await _arun_upgraded_tool_turn(
                            cookies, send_prompt, expires, timeout, acc_id,
                            resp_tools, req.tool_choice, req.parallel_tool_calls,
                            reference_images=images, attachments=attachments,
                            full_prompt=prompt, cached_session_id=cached_sid,
                            baseline_seq=cached_seq, turn_meta=turn_meta,
                            request=request, expected_nonce=tool_nonce,
                        )
                    else:
                        raw_txt, _ = await _acollect_chat_with_reasoning(
                            cookies, send_prompt, expires, timeout, acc_id, images,
                            attachments=attachments,
                            full_prompt=prompt, cached_session_id=cached_sid,
                            baseline_seq=cached_seq, turn_meta=turn_meta,
                            request=request,
                        )
                        calls, rest = parse_tool_calls(raw_txt)
                    call_items = _to_response_call_items(calls) if calls else []
                    out_idx = 0
                    if rest or not call_items:
                        for ev_s in _emit_message(rest or "", out_idx):
                            yield ev_s
                        out_idx += 1
                    if call_items:
                        for ev_s in _emit_calls(call_items, out_idx):
                            yield ev_s
                    reply_for_cache = json.dumps(calls, ensure_ascii=False) if calls else (rest or "")
                    _finalize_thread_session(
                        acc_id, turn_meta, messages, header_key, session_key,
                        assistant_reply=reply_for_cache, cached_session_id=cached_sid,
                        tool_nonce=tool_nonce,
                    )
                    yield _sse_event("response.completed", {
                        "type": "response.completed",
                        "response": envelope("completed", rest or "", call_items=call_items)})
                    return

                yield _sse_event("response.output_item.added", {
                    "type": "response.output_item.added", "output_index": 0,
                    "item": {"id": mid, "type": "message", "role": "assistant",
                             "status": "in_progress", "content": []}})
                yield _sse_event("response.content_part.added", {
                    "type": "response.content_part.added", "item_id": mid,
                    "output_index": 0, "content_index": 0,
                    "part": {"type": "output_text", "text": "",
                             "annotations": []}})
                full = ""
                if struct_spec:
                    full = await _arun_structured_turn(
                        cookies, send_prompt, expires, timeout, acc_id, struct_spec,
                        reference_images=images, attachments=attachments,
                        full_prompt=prompt, cached_session_id=cached_sid,
                        baseline_seq=cached_seq, turn_meta=turn_meta,
                    )
                    yield _sse_event("response.output_text.delta", {
                        "type": "response.output_text.delta", "item_id": mid,
                        "output_index": 0, "content_index": 0, "delta": full})
                else:
                    want_reasoning = _reasoning_enabled(req)
                    async for kind, chunk in _astream_events_with_session_retry(
                            cookies, send_prompt, prompt, expires, timeout, acc_id,
                            reference_images=images,
                            attachments=attachments,
                            cached_session_id=cached_sid,
                            baseline_seq=cached_seq,
                            turn_meta=turn_meta):
                        if kind == "reasoning":
                            if want_reasoning and chunk:
                                yield _sse_event("response.reasoning_summary_text.delta", {
                                    "type": "response.reasoning_summary_text.delta", "item_id": mid,
                                    "output_index": 0, "summary_index": 0, "delta": chunk})
                            continue
                        if kind == "media" and isinstance(chunk, dict):
                            chunk = _format_chat_media_markdown(chunk, request=request)
                            if not chunk:
                                continue
                        full += chunk
                        yield _sse_event("response.output_text.delta", {
                            "type": "response.output_text.delta", "item_id": mid,
                            "output_index": 0, "content_index": 0, "delta": chunk})
                yield _sse_event("response.output_text.done", {
                    "type": "response.output_text.done", "item_id": mid,
                    "output_index": 0, "content_index": 0, "text": full})
                yield _sse_event("response.output_item.done", {
                    "type": "response.output_item.done", "output_index": 0,
                    "item": {"id": mid, "type": "message", "role": "assistant",
                             "status": "completed",
                             "content": [{"type": "output_text", "text": full,
                                          "annotations": []}]}})
                _finalize_thread_session(
                    acc_id, turn_meta, messages, header_key, session_key,
                    assistant_reply=full, cached_session_id=cached_sid,
                    tool_nonce=tool_nonce,
                )
                yield _sse_event("response.completed", {
                    "type": "response.completed",
                    "response": envelope("completed", full)})
            except Exception as exc:  # noqa: BLE001
                log.warning("Responses stream failed: %s", exc)
                yield _sse_event("response.failed", {
                    "type": "response.failed",
                    "response": envelope("failed")})
            finally:
                if cached_sid:
                    THREAD_CACHE.release(cached_sid)
        return StreamingResponse(async_stream(), media_type="text/event-stream",
                                 headers=_usage_headers(_SSE_HEADERS))

    try:
        if struct_spec:
            calls = None
            text = await _arun_structured_turn(
                cookies, send_prompt, expires, timeout, acc_id, struct_spec,
                reference_images=images, attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
            )
        elif use_upgraded_tools and tool_note:
            calls, text = await _arun_upgraded_tool_turn(
                cookies, send_prompt, expires, timeout, acc_id,
                resp_tools, req.tool_choice, req.parallel_tool_calls,
                reference_images=images, attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
                request=request, expected_nonce=tool_nonce,
            )
        else:
            text, _ = await _acollect_chat_with_reasoning(
                cookies, send_prompt, expires, timeout, acc_id, images,
                attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
                request=request,
            )
            calls, text = parse_tool_calls(text) if tool_note else (None, text)
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc))
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc))
    finally:
        if cached_sid:
            THREAD_CACHE.release(cached_sid)

    call_items = _to_response_call_items(calls) if calls else []
    reply_for_cache = json.dumps(calls, ensure_ascii=False) if calls else text
    _finalize_thread_session(
        acc_id, turn_meta, messages, header_key, session_key,
        assistant_reply=reply_for_cache, cached_session_id=cached_sid,
        tool_nonce=tool_nonce,
    )
    if response is not None:
        response.headers.update(_usage_headers())
    return envelope("completed", text, call_items=call_items)


@app.post("/v1/responses/compact")
async def responses_compact(req: ResponsesRequest, response: Response = None,
                            request: Request = None, _=Depends(auth)):
    """Compact a long Codex CLI conversation into a concise summary response."""
    messages = _responses_messages(req)
    history = build_chat_prompt(messages, op_protocol=False)
    if not history:
        raise HTTPException(400, "input is empty")
    compact_prompt = (
        "Summarize the conversation above into a concise, lossless handoff brief for continuing the task. "
        "Preserve exact file paths, symbol names, decisions, errors, and next steps. Omit repetitive tool output.\n\n"
        + history
    )
    acc = _pick_chat_account()
    if not acc:
        raise HTTPException(400, "No available accounts, import cookies first")
    model = resolve_model(req.model, default="muse-spark")
    timeout = int(req.timeout or CFG.chat_timeout)
    turn_meta = {"session_id": None, "seq": 0}
    try:
        summary, _ = await asyncio.to_thread(
            _collect_chat_with_reasoning,
            acc["cookies"], compact_prompt, acc.get("cookies_exp"), timeout, acc["id"],
            turn_meta=turn_meta, request=request,
        )
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc))
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc))
    finally:
        used_sid = turn_meta.get("session_id")
        if used_sid:
            _schedule_session_delete(str(turn_meta.get("account_id") or acc["id"]), used_sid)
    rid = "resp_" + uuid.uuid4().hex[:24]
    mid = "msg_" + uuid.uuid4().hex[:24]
    u = _chat_usage(compact_prompt, summary)
    if response is not None:
        response.headers.update(_usage_headers())
    return {
        "id": rid,
        "object": "response.compaction",
        "created_at": int(time.time()),
        "status": "completed",
        "model": model,
        "output": [{
            "type": "message",
            "id": mid,
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": summary, "annotations": []}],
        }],
        "usage": {
            "input_tokens": u["prompt_tokens"],
            "output_tokens": u["completion_tokens"],
            "total_tokens": u["total_tokens"],
        },
    }


class AnthropicMessagesRequest(BaseModel):
    model: str = "claude-3-5-sonnet-20241022"
    messages: list[dict] = Field(default_factory=list)
    system: Any = None
    max_tokens: int | None = 4096
    stream: bool = False
    temperature: float | None = None
    tools: list[dict] | None = None
    tool_choice: Any = None


@app.post("/v1/messages")
async def anthropic_messages(req: AnthropicMessagesRequest, response: Response = None,
                             request: Request = None, _=Depends(auth)):
    """Anthropic Messages API compatible endpoint (text-only subset with streaming).

    Historical tool_use/tool_result blocks are flattened into plain text context;
    req.tools is ignored and outputs always emit text_delta with stop_reason="end_turn".
    See README for tool-calling boundaries.
    """
    system_text = ""
    if isinstance(req.system, str):
        system_text = req.system.strip()
    elif isinstance(req.system, list):
        parts = []
        for item in req.system:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        system_text = "\n".join(parts).strip()

    use_upgraded_tools = bool(_tool_protocol_enabled(request) and req.tools
                              and normalize_tool_choice(req.tool_choice)[0] != "none")
    clean_messages = repair_orphan_tool_messages(req.messages)

    turns = []
    tool_use_id_to_name: dict[str, str] = {}
    for m in clean_messages:
        role = (m.get("role") or "").strip().lower()
        content = m.get("content")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text_blocks = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        text_blocks.append(str(block.get("text") or ""))
                    elif block.get("type") == "image":
                        text_blocks.append("[Image]")
                    elif block.get("type") == "document":
                        title = str(block.get("title") or "").strip()
                        text_blocks.append(f"[File: {title}]" if title else "[File]")
                    elif block.get("type") == "tool_result":
                        content_sub = block.get("content")
                        if isinstance(content_sub, list):
                            sub_texts = [str(x.get("text") or "") for x in content_sub if isinstance(x, dict)]
                            sub_body = "\n".join(sub_texts)
                        else:
                            sub_body = str(content_sub or "")
                        if getattr(CFG, "rtk_compress_enabled", False) and sub_body:
                            sub_body, _rtk_f = compress_tool_output(sub_body)
                        if use_upgraded_tools:
                            tid = sanitize_tool_id(block.get("tool_use_id"), prefix="toolu")
                            tname = tool_use_id_to_name.get(tid, "")
                            label = f"Operation result ({tname}):\n" if tname else "Operation result:\n"
                            text_blocks.append(label + sub_body)
                        else:
                            text_blocks.append("[Tool Result]\n" + sub_body)
                    elif block.get("type") == "tool_use":
                        bname = str(block.get("name") or "")
                        bid = sanitize_tool_id(block.get("id"), prefix="toolu")
                        if bid and bname:
                            tool_use_id_to_name[bid] = bname
                        if use_upgraded_tools:
                            op_json = json.dumps(
                                {"mode": "op", "ops": [{"name": bname, "args": block.get("input") or {}}]},
                                ensure_ascii=False,
                            )
                            text_blocks.append(op_json)
                        else:
                            text_blocks.append(f"[Tool Call {bname}]: {json.dumps(block.get('input') or {}, ensure_ascii=False)}")
                elif isinstance(block, str):
                    text_blocks.append(block)
            text = "\n".join(text_blocks)
        if text.strip():
            turns.append((role, text.strip()))

    full_parts = []
    if system_text:
        full_parts.append(f"System instructions:\n{system_text}\n")
    for r, t in turns:
        r_name = "User" if r == "user" else "Assistant"
        full_parts.append(f"{r_name}: {t}")
    prompt = "\n\n".join(full_parts)
    if not turns or not prompt:
        raise HTTPException(400, "messages is empty")

    raw_atts = _anthropic_chat_attachments(clean_messages)
    attachments = await asyncio.to_thread(_prepare_chat_attachments, raw_atts) if raw_atts else []
    has_ant_tool_note = bool(use_upgraded_tools and tool_names_from_tools(req.tools))

    model = resolve_model(req.model, default="muse-spark")
    cache_messages = ([{"role": "system", "content": system_text}] if system_text else []) + [
        {"role": r, "content": t} for r, t in turns
    ]
    session_key = _extract_session_key(request, req)
    header_key = f"anthropic:{model}:tp={int(has_ant_tool_note)}"
    hit, is_resync, turn_meta = _prepare_thread_context(cache_messages, header_key, session_key)
    if turn_meta is None and not CFG.thread_cache_enabled:
        turn_meta = {"session_id": None, "seq": 0}
    acc = _pick_chat_account(preferred_id=hit.account_id) if hit else _pick_chat_account()
    if not acc:
        if hit:
            THREAD_CACHE.release(hit.session_id)
        raise HTTPException(400, "No available accounts, import cookies first")

    tool_note = ""
    tool_nonce: str | None = None
    if use_upgraded_tools:
        tool_nonce = (hit.tool_nonce if hit and hit.tool_nonce else generate_tool_nonce())
        tool_note = build_upgraded_tools_prompt(req.tools, req.tool_choice, nonce=tool_nonce)
        if tool_note:
            prompt = prompt + "\n\n" + tool_note

    msg_id = "msg_" + uuid.uuid4().hex[:24]
    acc_id, cookies, expires = acc["id"], acc["cookies"], acc.get("cookies_exp")
    timeout = int(CFG.chat_timeout)

    want_reasoning = _reasoning_enabled(req)
    cached_sid: str | None = None
    cached_seq = 0
    send_prompt = prompt
    if hit and acc_id == hit.account_id:
        if is_resync:
            send_prompt = f"[CONVERSATION RESYNC]\n{prompt}"
            cached_sid = hit.session_id
            cached_seq = hit.baseline_seq
        else:
            delta_turns = cache_messages[hit.messages_count:]
            delta_lines = [
                f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}"
                for m in delta_turns if m.get("role") in ("user", "assistant")
            ]
            if delta_lines:
                send_prompt = "[CONVERSATION UPDATE]\n" + "\n\n".join(delta_lines) + ("\n\n" + tool_note if tool_note else "")
                cached_sid = hit.session_id
                cached_seq = hit.baseline_seq
    if hit and not cached_sid:
        THREAD_CACHE.release(hit.session_id)

    if req.stream:
        async def async_stream():
            try:
                start_usage = _chat_usage(prompt, "")
                yield _sse_event("message_start", {
                    "type": "message_start",
                    "message": {
                        "id": msg_id,
                        "type": "message",
                        "role": "assistant",
                        "content": [],
                        "model": model,
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {
                            "input_tokens": start_usage["prompt_tokens"],
                            "output_tokens": 0,
                        },
                    },
                })
                if use_upgraded_tools and tool_note:
                    calls, rest = await _arun_upgraded_tool_turn(
                        cookies, send_prompt, expires, timeout, acc_id,
                        req.tools, req.tool_choice, True,
                        attachments=attachments, full_prompt=prompt,
                        cached_session_id=cached_sid, baseline_seq=cached_seq,
                        turn_meta=turn_meta, has_ref_arg=False,
                        request=request, expected_nonce=tool_nonce,
                    )
                    if calls:
                        blocks, stop_reason = to_anthropic_tool_blocks(calls, rest)
                        block_idx = 0
                        for blk in blocks:
                            if blk["type"] == "text":
                                yield _sse_event("content_block_start", {
                                    "type": "content_block_start", "index": block_idx,
                                    "content_block": {"type": "text", "text": ""},
                                })
                                yield _sse_event("content_block_delta", {
                                    "type": "content_block_delta", "index": block_idx,
                                    "delta": {"type": "text_delta", "text": blk["text"]},
                                })
                                yield _sse_event("content_block_stop", {"type": "content_block_stop", "index": block_idx})
                            else:
                                yield _sse_event("content_block_start", {
                                    "type": "content_block_start", "index": block_idx,
                                    "content_block": {"type": "tool_use", "id": blk["id"], "name": blk["name"], "input": {}},
                                })
                                yield _sse_event("content_block_delta", {
                                    "type": "content_block_delta", "index": block_idx,
                                    "delta": {"type": "input_json_delta", "partial_json": json.dumps(blk["input"], ensure_ascii=False)},
                                })
                                yield _sse_event("content_block_stop", {"type": "content_block_stop", "index": block_idx})
                            block_idx += 1
                        _finalize_thread_session(
                            acc_id, turn_meta, cache_messages, header_key, session_key,
                            assistant_reply=rest or None, cached_session_id=cached_sid,
                            tool_nonce=tool_nonce,
                        )
                        final_usage = _chat_usage(prompt, json.dumps(blocks, ensure_ascii=False))
                        yield _sse_event("message_delta", {
                            "type": "message_delta",
                            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                            "usage": {"output_tokens": final_usage["completion_tokens"]},
                        })
                        yield _sse_event("message_stop", {"type": "message_stop"})
                        return
                    yield _sse_event("content_block_start", {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    })
                    if rest:
                        async for piece in _apace_text(rest):
                            yield _sse_event("content_block_delta", {
                                "type": "content_block_delta",
                                "index": 0,
                                "delta": {"type": "text_delta", "text": piece},
                            })
                    yield _sse_event("content_block_stop", {"type": "content_block_stop", "index": 0})
                    _finalize_thread_session(
                        acc_id, turn_meta, cache_messages, header_key, session_key,
                        assistant_reply=rest or None, cached_session_id=cached_sid,
                        tool_nonce=tool_nonce,
                    )
                    final_usage = _chat_usage(prompt, rest)
                    yield _sse_event("message_delta", {
                        "type": "message_delta",
                        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                        "usage": {"output_tokens": final_usage["completion_tokens"]},
                    })
                    yield _sse_event("message_stop", {"type": "message_stop"})
                    return

                block_idx = 0
                thinking_open = False
                text_open = False
                raw_out: list[str] = []
                async for kind, chunk in _astream_events_with_session_retry(
                    cookies, send_prompt, prompt, expires, timeout, acc_id,
                    attachments=attachments,
                    cached_session_id=cached_sid,
                    baseline_seq=cached_seq,
                    turn_meta=turn_meta,
                    has_ref_arg=False,
                ):
                    if kind == "reasoning":
                        if not want_reasoning or not chunk:
                            continue
                        if text_open:
                            continue
                        if not thinking_open:
                            thinking_open = True
                            yield _sse_event("content_block_start", {
                                "type": "content_block_start",
                                "index": block_idx,
                                "content_block": {"type": "thinking", "thinking": ""},
                            })
                        async for piece in _apace_text(chunk):
                            yield _sse_event("content_block_delta", {
                                "type": "content_block_delta",
                                "index": block_idx,
                                "delta": {"type": "thinking_delta", "thinking": piece},
                            })
                        continue
                    if kind == "media" and isinstance(chunk, dict):
                        chunk = _format_chat_media_markdown(chunk, request=request)
                        if not chunk:
                            continue
                    if thinking_open and not text_open:
                        yield _sse_event("content_block_stop", {"type": "content_block_stop", "index": block_idx})
                        block_idx += 1
                        thinking_open = False
                    if not text_open:
                        text_open = True
                        yield _sse_event("content_block_start", {
                            "type": "content_block_start",
                            "index": block_idx,
                            "content_block": {"type": "text", "text": ""},
                        })
                    raw_out.append(chunk)
                    async for piece in _apace_text(chunk):
                        yield _sse_event("content_block_delta", {
                            "type": "content_block_delta",
                            "index": block_idx,
                            "delta": {"type": "text_delta", "text": piece},
                        })
                if thinking_open:
                    yield _sse_event("content_block_stop", {"type": "content_block_stop", "index": block_idx})
                    block_idx += 1
                if not text_open:
                    yield _sse_event("content_block_start", {
                        "type": "content_block_start",
                        "index": block_idx,
                        "content_block": {"type": "text", "text": ""},
                    })
                yield _sse_event("content_block_stop", {"type": "content_block_stop", "index": block_idx})
                _finalize_thread_session(
                    acc_id, turn_meta, cache_messages, header_key, session_key,
                    assistant_reply="".join(raw_out), cached_session_id=cached_sid,
                    tool_nonce=tool_nonce,
                )
                final_usage = _chat_usage(prompt, "".join(raw_out))
                yield _sse_event("message_delta", {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": final_usage["completion_tokens"]},
                })
                yield _sse_event("message_stop", {"type": "message_stop"})
            except MuseAuthError as exc:
                yield _sse_event("error", {"type": "error", "error": {"type": "authentication_error", "message": str(exc)}})
            except MuseGenerationError as exc:
                yield _sse_event("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)}})
            except Exception as exc:  # noqa: BLE001
                log.warning("Anthropic messages stream failed: %s", exc)
                yield _sse_event("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)}})
            finally:
                if cached_sid:
                    THREAD_CACHE.release(cached_sid)

        return StreamingResponse(
            async_stream(),
            media_type="text/event-stream; charset=utf-8",
            headers=_usage_headers(_SSE_HEADERS),
        )

    try:
        if use_upgraded_tools and tool_note:
            result = await _arun_upgraded_tool_turn(
                cookies, send_prompt, expires, timeout, acc_id,
                req.tools, req.tool_choice, True,
                attachments=attachments, full_prompt=prompt,
                cached_session_id=cached_sid, baseline_seq=cached_seq,
                turn_meta=turn_meta, has_ref_arg=False,
                request=request, expected_nonce=tool_nonce,
            )
            reasoning_text = ""
        else:
            result, reasoning_text = await _acollect_chat_with_reasoning(
                cookies, send_prompt, expires, timeout, acc_id,
                attachments=attachments,
                full_prompt=prompt, cached_session_id=cached_sid,
                baseline_seq=cached_seq, turn_meta=turn_meta,
                has_ref_arg=False,
                request=request,
            )
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc))
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc))
    finally:
        if cached_sid:
            THREAD_CACHE.release(cached_sid)

    if use_upgraded_tools and tool_note and isinstance(result, tuple):
        reply_for_cache = result[1]
    elif isinstance(result, str):
        reply_for_cache = result
    else:
        reply_for_cache = None
    _finalize_thread_session(
        acc_id, turn_meta, cache_messages, header_key, session_key,
        assistant_reply=reply_for_cache, cached_session_id=cached_sid,
        tool_nonce=tool_nonce,
    )
    if response is not None:
        response.headers.update(_usage_headers())
    if use_upgraded_tools and tool_note:
        calls, rest = result
        if calls:
            blocks, stop_reason = to_anthropic_tool_blocks(calls, rest)
            usage = _chat_usage(prompt, json.dumps(blocks, ensure_ascii=False))
            return {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": blocks,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": usage["prompt_tokens"],
                    "output_tokens": usage["completion_tokens"],
                },
            }
        text = rest
    else:
        text = result
    usage = _chat_usage(prompt, text)
    blocks = []
    if want_reasoning and reasoning_text:
        blocks.append({"type": "thinking", "thinking": reasoning_text})
    blocks.append({"type": "text", "text": text})
    return {
        "id": msg_id,
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": blocks,
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage["prompt_tokens"],
            "output_tokens": usage["completion_tokens"],
        },
    }


def _count_anthropic_chars(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, (int, float, bool)):
        return len(str(value))
    if isinstance(value, list):
        return sum(_count_anthropic_chars(item) for item in value)
    if isinstance(value, dict):
        btype = value.get("type")
        if btype == "text":
            return _count_anthropic_chars(value.get("text"))
        if btype == "tool_use":
            return _count_anthropic_chars(value.get("name")) + _count_anthropic_chars(value.get("input"))
        if btype == "tool_result":
            return _count_anthropic_chars(value.get("content"))
        if btype == "thinking":
            return _count_anthropic_chars(value.get("thinking"))
        if btype == "image":
            return 1024
        return sum(len(str(k)) + _count_anthropic_chars(v) for k, v in value.items())
    return 0


@app.post("/v1/messages/count_tokens")
async def anthropic_count_tokens(request: Request, _=Depends(auth)):
    """Estimate Anthropic input tokens locally (used by Claude Code for context budgeting)."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected JSON object")
    total_chars = (
        _count_anthropic_chars(body.get("system"))
        + _count_anthropic_chars(body.get("tools"))
        + _count_anthropic_chars(body.get("messages"))
    )
    return {"input_tokens": max(1, (total_chars + 3) // 4) if total_chars else 0}


@app.post("/mcp")
async def mcp_endpoint(request: Request, _=Depends(auth)):
    if not getattr(CFG, "mcp_enabled", True):
        raise HTTPException(404, "MCP server is disabled")
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
        )

    async def _ask_muse(args: dict) -> str:
        prompt_text = str(args.get("prompt") or "").strip()
        if not prompt_text:
            raise ValueError("prompt is required")
        msgs = []
        if args.get("system"):
            msgs.append(ChatMessage(role="system", content=str(args["system"])))
        msgs.append(ChatMessage(role="user", content=prompt_text))
        full_prompt = build_chat_prompt(msgs)
        acc = _pick_chat_account()
        if not acc:
            raise RuntimeError("No available accounts, import cookies first")
        return await asyncio.to_thread(
            lambda: "".join(safe_chat_stream(
                acc["cookies"], full_prompt, acc.get("cookies_exp"),
                int(CFG.chat_timeout), account_id=acc["id"],
            ))
        )

    def _absolutize_media_urls(res: dict) -> dict:
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            for it in res["data"]:
                if isinstance(it, dict) and isinstance(it.get("url"), str) and it["url"].startswith("/v1/media/"):
                    it["url"] = media_url(it["url"][len("/v1/media/"):], request=request)
        return res

    async def _gen_image(args: dict) -> dict:
        prompt_text = str(args.get("prompt") or "").strip()
        if not prompt_text:
            raise ValueError("prompt is required")
        img_req = ImageRequest(
            prompt=prompt_text,
            model="muse-image",
            n=int(args.get("n") or 1),
            size=args.get("size"),
            aspect_ratio=args.get("aspect_ratio"),
        )
        return _absolutize_media_urls(await images_generations(img_req))

    async def _edit_image(args: dict) -> dict:
        prompt_text = str(args.get("prompt") or "").strip()
        refs = args.get("reference_images") or []
        if not prompt_text or not isinstance(refs, list) or not refs:
            raise ValueError("prompt and reference_images are required")
        img_req = ImageRequest(
            prompt=prompt_text,
            model="muse-image",
            reference_images=refs,
            size=args.get("size"),
            aspect_ratio=args.get("aspect_ratio"),
        )
        return _absolutize_media_urls(await images_generations(img_req))

    async def _gen_video(args: dict) -> dict:
        prompt_text = str(args.get("prompt") or "").strip()
        if not prompt_text:
            raise ValueError("prompt is required")
        refs = args.get("reference_images") or []
        if refs and not isinstance(refs, list):
            raise ValueError("reference_images must be a list")
        vid_req = VideoRequest(
            prompt=prompt_text,
            model="muse-video",
            duration=args.get("duration"),
            seconds=args.get("seconds"),
            aspect_ratio=args.get("aspect_ratio"),
            video_mode=args.get("video_mode"),
            reference_images=refs or None,
        )
        prepared_refs = await asyncio.to_thread(_prepare_reference_images, _video_references(vid_req))
        kinds = _reference_kinds(prepared_refs)
        if (vid_req.video_mode or "").strip().lower() in ("edit", "restyle", "编辑"):
            prepared_refs, kinds = videos_first(prepared_refs, kinds)
        full_prompt = build_video_prompt(vid_req, kinds)
        req_raw_dur = vid_req.duration if vid_req.duration is not None else vid_req.seconds
        req_dur = video_seconds(req_raw_dur)
        vid_timeout = default_video_timeout(req_raw_dur, CFG.video_timeout)
        res, _acc = await asyncio.to_thread(
            _run_generation, full_prompt, "video", vid_timeout,
            reference_images=prepared_refs,
            duration_sec=req_dur,
        )
        return {
            "url": media_url(res["filename"], request=request),
            "filename": res["filename"],
            "bytes": res["size"],
            "kind": res["kind"],
            "duration": int(res.get("duration") or req_dur),
        }

    async def _quota(_args: dict) -> dict:
        return await asyncio.to_thread(store.quota_snapshot, 50)

    status, body = await handle_mcp_request(
        payload,
        {
            "ask_muse": _ask_muse,
            "muse_generate_image": _gen_image,
            "muse_edit_image": _edit_image,
            "muse_generate_video": _gen_video,
            "muse_quota": _quota,
        },
        server_version=app.version,
    )
    if body is None:
        return Response(status_code=status)
    return JSONResponse(status_code=status, content=body)


# ------------------------- Gemini Native API (/v1beta/models) -------------------------
def _gemini_models_list() -> list[dict]:
    items = []
    for m in MODELS:
        mid = m["id"]
        items.append({
            "name": f"models/{mid}",
            "version": app.version,
            "displayName": mid,
            "description": f"Muse2API {mid}",
            "inputTokenLimit": 128000,
            "outputTokenLimit": 16384,
            "supportedGenerationMethods": ["generateContent", "streamGenerateContent"],
        })
    return items


@app.get("/v1beta/models")
def gemini_list_models(_=Depends(auth)):
    return {"models": _gemini_models_list()}


def _gemini_tools_to_openai(raw_tools: Any) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw_tools, list):
        return out
    for grp in raw_tools:
        if not isinstance(grp, dict):
            continue
        decls = grp.get("functionDeclarations") or grp.get("function_declarations") or []
        if not isinstance(decls, list):
            continue
        for decl in decls:
            if not isinstance(decl, dict) or not decl.get("name"):
                continue
            out.append({
                "type": "function",
                "function": {
                    "name": str(decl["name"]),
                    "description": str(decl.get("description") or ""),
                    "parameters": decl.get("parameters") or decl.get("parametersJsonSchema") or {},
                },
            })
    return out


def _gemini_body_to_messages(body: dict) -> tuple[list[ChatMessage], list[str]]:
    msgs: list[ChatMessage] = []
    inline_refs: list[str] = []
    sys_inst = body.get("systemInstruction") or body.get("system_instruction")
    if isinstance(sys_inst, dict):
        sys_parts = [str(p.get("text") or "") for p in (sys_inst.get("parts") or ()) if isinstance(p, dict) and p.get("text")]
        if sys_parts:
            msgs.append(ChatMessage(role="system", content="\n".join(sys_parts)))
    elif isinstance(sys_inst, str) and sys_inst.strip():
        msgs.append(ChatMessage(role="system", content=sys_inst.strip()))

    for turn in (body.get("contents") or ()):
        if not isinstance(turn, dict):
            continue
        raw_role = str(turn.get("role") or "user").strip().lower()
        role = "assistant" if raw_role == "model" else "user"
        parts = turn.get("parts") or ()
        text_buf: list[str] = []
        fn_calls: list[dict] = []
        for p in parts:
            if not isinstance(p, dict):
                continue
            if p.get("text"):
                text_buf.append(str(p["text"]))
            inl = p.get("inlineData") or p.get("inline_data")
            if isinstance(inl, dict) and inl.get("data"):
                mime = str(inl.get("mimeType") or inl.get("mime_type") or "image/png")
                inline_refs.append(f"data:{mime};base64,{inl['data']}")
            fc = p.get("functionCall") or p.get("function_call")
            if isinstance(fc, dict) and fc.get("name"):
                fn_calls.append({
                    "id": sanitize_tool_id(fc.get("id") or f"call_{fc['name']}"),
                    "type": "function",
                    "function": {
                        "name": str(fc["name"]),
                        "arguments": json.dumps(fc.get("args") or {}, ensure_ascii=False),
                    },
                })
            fr = p.get("functionResponse") or p.get("function_response")
            if isinstance(fr, dict):
                resp_val = fr.get("response")
                resp_txt = resp_val if isinstance(resp_val, str) else json.dumps(resp_val or {}, ensure_ascii=False)
                msgs.append(ChatMessage(
                    role="tool",
                    name=str(fr.get("name") or ""),
                    tool_call_id=sanitize_tool_id(fr.get("id") or f"call_{fr.get('name') or 'fn'}"),
                    content=resp_txt,
                ))
        if fn_calls:
            msgs.append(ChatMessage(role="assistant", content="\n".join(text_buf) or None, tool_calls=fn_calls))
        elif text_buf:
            msgs.append(ChatMessage(role=role, content="\n".join(text_buf)))
    return msgs, inline_refs


def _gemini_candidate_payload(model: str, parts: list[dict], finish_reason: str | None = None,
                              usage: dict | None = None) -> dict:
    cand: dict[str, Any] = {
        "index": 0,
        "content": {"role": "model", "parts": parts},
    }
    if finish_reason:
        cand["finishReason"] = finish_reason
    out: dict[str, Any] = {"candidates": [cand], "modelVersion": model}
    if usage is not None:
        out["usageMetadata"] = {
            "promptTokenCount": usage["prompt_tokens"],
            "candidatesTokenCount": usage["completion_tokens"],
            "totalTokenCount": usage["total_tokens"],
        }
    return out


@app.post("/v1beta/models/{model_action:path}")
async def gemini_generate_content(model_action: str, request: Request,
                                  response: Response = None, _=Depends(auth)):
    """Google Gemini native API (:generateContent and :streamGenerateContent) for Gemini CLI and @google/genai."""
    if ":" not in model_action:
        raise HTTPException(404, "Expected /v1beta/models/{model}:generateContent or :streamGenerateContent")
    raw_model, action = model_action.rsplit(":", 1)
    if action not in ("generateContent", "streamGenerateContent"):
        raise HTTPException(404, f"Unsupported Gemini action: {action}")
    stream = action == "streamGenerateContent"
    model = resolve_model(raw_model.split("/")[-1], default="muse-spark")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected JSON object")

    messages, inline_refs = _gemini_body_to_messages(body)
    gem_tools = _gemini_tools_to_openai(body.get("tools"))
    use_upgraded_tools = bool(_tool_protocol_enabled(request) and gem_tools)
    prompt = build_chat_prompt(messages, op_protocol=use_upgraded_tools)
    if not prompt:
        raise HTTPException(400, "contents is empty")

    tool_note = ""
    tool_nonce: str | None = None
    if use_upgraded_tools:
        tool_nonce = generate_tool_nonce()
        tool_note = build_upgraded_tools_prompt(gem_tools, nonce=tool_nonce)
        if tool_note:
            prompt = prompt + "\n\n" + tool_note

    images = await asyncio.to_thread(_prepare_reference_images, inline_refs) if inline_refs else []
    acc = _pick_chat_account()
    if not acc:
        raise HTTPException(400, "No available accounts, import cookies first")
    acc_id, cookies, expires = acc["id"], acc["cookies"], acc.get("cookies_exp")
    timeout = int(CFG.chat_timeout)
    turn_meta = {"session_id": None, "seq": 0}

    def _calls_to_gemini_parts(calls: list[dict], rest_text: str) -> list[dict]:
        parts: list[dict] = []
        if rest_text and rest_text.strip():
            parts.append({"text": rest_text})
        for c in calls:
            fn = c.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                if not isinstance(parsed_args, dict):
                    parsed_args = {"value": parsed_args}
            except Exception:
                parsed_args = {}
            parts.append({"functionCall": {"name": fn.get("name") or "", "args": parsed_args}})
        return parts

    if stream:
        async def async_stream():
            try:
                if use_upgraded_tools and tool_note:
                    calls, rest = await _arun_upgraded_tool_turn(
                        cookies, prompt, expires, timeout, acc_id,
                        gem_tools, None, True,
                        reference_images=images, full_prompt=prompt,
                        turn_meta=turn_meta, request=request, expected_nonce=tool_nonce,
                    )
                    parts = _calls_to_gemini_parts(calls, rest) if calls else [{"text": rest or ""}]
                    usage = _chat_usage(prompt, rest or json.dumps(parts, ensure_ascii=False))
                    yield f"data: {json.dumps(_gemini_candidate_payload(model, parts, 'STOP', usage), ensure_ascii=False)}\n\n"
                    return
                full_text: list[str] = []
                want_reasoning = bool(getattr(CFG, "stream_reasoning", True))
                async for kind, chunk in _astream_events_with_session_retry(
                    cookies, prompt, prompt, expires, timeout, acc_id,
                    reference_images=images, turn_meta=turn_meta,
                ):
                    if kind == "reasoning":
                        if want_reasoning and chunk:
                            yield f"data: {json.dumps(_gemini_candidate_payload(model, [{'text': chunk, 'thought': True}]), ensure_ascii=False)}\n\n"
                        continue
                    if kind == "media" and isinstance(chunk, dict):
                        chunk = _format_chat_media_markdown(chunk, request=request)
                        if not chunk:
                            continue
                    full_text.append(chunk)
                    yield f"data: {json.dumps(_gemini_candidate_payload(model, [{'text': chunk}]), ensure_ascii=False)}\n\n"
                usage = _chat_usage(prompt, "".join(full_text))
                yield f"data: {json.dumps(_gemini_candidate_payload(model, [{'text': ''}], 'STOP', usage), ensure_ascii=False)}\n\n"
            except Exception as exc:  # noqa: BLE001
                log.warning("gemini stream error: %s", exc)
                yield f"data: {json.dumps({'error': {'code': 502, 'message': str(exc)}}, ensure_ascii=False)}\n\n"
            finally:
                used_sid = turn_meta.get("session_id")
                if used_sid:
                    _schedule_session_delete(str(turn_meta.get("account_id") or acc_id), used_sid)
        return StreamingResponse(async_stream(), media_type="text/event-stream; charset=utf-8",
                                 headers=_usage_headers(_SSE_HEADERS))

    try:
        if use_upgraded_tools and tool_note:
            calls, text = await _arun_upgraded_tool_turn(
                cookies, prompt, expires, timeout, acc_id,
                gem_tools, None, True,
                reference_images=images, full_prompt=prompt,
                turn_meta=turn_meta, request=request, expected_nonce=tool_nonce,
            )
            reasoning = ""
        else:
            text, reasoning = await _acollect_chat_with_reasoning(
                cookies, prompt, expires, timeout, acc_id, images,
                full_prompt=prompt, turn_meta=turn_meta, request=request,
            )
            calls = None
    except MuseAuthError as exc:
        raise HTTPException(401, str(exc))
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc))
    finally:
        used_sid = turn_meta.get("session_id")
        if used_sid:
            _schedule_session_delete(str(turn_meta.get("account_id") or acc_id), used_sid)
    parts: list[dict] = []
    if reasoning and getattr(CFG, "stream_reasoning", True) and not calls:
        parts.append({"text": reasoning, "thought": True})
    if calls:
        parts.extend(_calls_to_gemini_parts(calls, text))
    else:
        parts.append({"text": text or ""})
    usage = _chat_usage(prompt, text or json.dumps(parts, ensure_ascii=False))
    if response is not None:
        response.headers.update(_usage_headers())
    return _gemini_candidate_payload(model, parts, "STOP", usage)


# ------------------------- 1-Click Local CLI / Agent Setup -------------------------
class CliToolApplyRequest(BaseModel):
    model: str = "muse-spark"
    base_url: str | None = None
    include_mcp: bool = True


def _resolve_cli_base_url(request: Request, override: str | None = None) -> str:
    if override and override.strip():
        return override.strip().rstrip("/")
    pub = _public_base()
    if pub:
        return pub
    return str(request.base_url).rstrip("/")


def _is_loopback_cli_request(request: Request) -> bool:
    """Restrict host-filesystem CLI config writes strictly to loopback with no proxy headers."""
    if request.headers.get("x-forwarded-for") or request.headers.get("cf-connecting-ip"):
        return False
    host = _admin_client_ip(request)
    if host in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        import ipaddress
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@app.get("/admin/cli-tools")
def admin_list_cli_tools(request: Request, model: str = "muse-spark", _=Depends(auth)):
    base = _resolve_cli_base_url(request)
    res = list_cli_tools(CFG.data_dir, base, CFG.api_key or "", model=model)
    if not _is_loopback_cli_request(request):
        res["local_supported"] = False
    return res


@app.post("/admin/cli-tools/{tool_id}/apply")
def admin_apply_cli_tool(tool_id: str, req: CliToolApplyRequest, request: Request, _=Depends(auth)):
    if not _is_loopback_cli_request(request) or not is_local_cli_setup_supported():
        raise HTTPException(403, "One-click CLI setup is only available on local desktop installations")
    base = _resolve_cli_base_url(request, req.base_url)
    try:
        return apply_cli_tool(
            tool_id, CFG.data_dir, base, CFG.api_key or "",
            model=req.model, include_mcp=req.include_mcp,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@app.post("/admin/cli-tools/{tool_id}/restore")
def admin_restore_cli_tool(tool_id: str, request: Request, _=Depends(auth)):
    if not _is_loopback_cli_request(request) or not is_local_cli_setup_supported():
        raise HTTPException(403, "One-click CLI setup is only available on local desktop installations")
    try:
        return restore_cli_tool(tool_id, CFG.data_dir)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


_SAFE_MEDIA_INLINE_MIMES = frozenset({
    "image/png", "image/jpeg", "image/webp", "image/gif", "image/avif",
    "video/mp4", "video/webm", "video/quicktime", "video/3gpp",
    "audio/mpeg", "audio/wav", "audio/mp4", "audio/ogg", "audio/flac", "audio/aac", "audio/opus",
})


@app.get("/v1/media/{name}")
def get_media(name: str):
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(400, "Invalid filename")
    p = os.path.join(CFG.media_dir, name)
    if not os.path.isfile(p):
        raise HTTPException(404, "File not found")
    guessed = (mimetypes.guess_type(p)[0] or "").lower()
    headers = {
        "Cache-Control": "public, max-age=259200, immutable",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Referrer-Policy": "no-referrer",
    }
    if guessed in _SAFE_MEDIA_INLINE_MIMES:
        return FileResponse(p, media_type=guessed, headers=headers)
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(p))
    headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    return FileResponse(p, media_type="application/octet-stream", headers=headers)


@app.get("/admin/generation-queue")
def get_generation_queue(_=Depends(auth)):
    return QUEUE_POLICY.settings()

@app.put("/admin/generation-queue")
def save_generation_queue(req: QueueSettings, _=Depends(auth)):
    RUNTIME_SETTINGS.update(RuntimeSettingsPatch(queue_timeout=req.queue_timeout))
    return QUEUE_POLICY.settings()


@app.get("/admin/runtime-settings")
def get_runtime_settings(_=Depends(auth)):
    base = _public_base()
    return {
        "settings": RUNTIME_SETTINGS.snapshot(),
        "overrides": RUNTIME_SETTINGS.override_keys(),
        "base_url": f"{base}/v1" if base else "",
    }


@app.put("/admin/runtime-settings")
def save_runtime_settings(req: RuntimeSettingsPatch, _=Depends(auth)):
    snap = RUNTIME_SETTINGS.update(req)
    base = _public_base()
    return {
        "ok": True,
        "settings": snap,
        "overrides": RUNTIME_SETTINGS.override_keys(),
        "base_url": f"{base}/v1" if base else "",
    }


@app.post("/admin/runtime-settings/reset")
def reset_runtime_settings(_=Depends(auth)):
    snap = RUNTIME_SETTINGS.reset_overrides()
    base = _public_base()
    return {
        "ok": True,
        "settings": snap,
        "overrides": RUNTIME_SETTINGS.override_keys(),
        "base_url": f"{base}/v1" if base else "",
    }

@app.get("/v1/media/{name}/thumbnail")
def get_media_thumbnail(name: str):
    try:
        path = video_thumbnail(CFG.media_dir, os.path.join(CFG.data_dir, "thumbnails"), name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except FileNotFoundError:
        raise HTTPException(404, "File not found")
    except ThumbnailUnavailable:
        raise HTTPException(503, "Video thumbnail unavailable")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=86400"})


def _clear_media_thumbnail(name: str):
    try:
        clear_thumbnail(os.path.join(CFG.data_dir, "thumbnails"), name)
    except OSError:
        log.warning("Could not remove cached thumbnail for %s", name)


# ------------------------- Admin: Overview -------------------------
@app.get("/admin/status")
def admin_status(accounts_limit: int | None = None, accounts_offset: int = 0, _=Depends(auth)):
    base = _public_base()
    rh = rust_bridge.health(CFG, timeout=0.3)
    fb = engine.browser_fallback_stats()
    st = store.stats()
    eff_limit = accounts_limit
    if eff_limit is None and st["total"] > 5000:
        eff_limit = 1000
    listed_accounts = store.list_accounts(limit=eff_limit, offset=accounts_offset)
    return {
        "accounts": listed_accounts,
        "accounts_truncated": eff_limit is not None and (accounts_offset + len(listed_accounts)) < st["total"],
        "stats": st,
        "generation_queue": QUEUE_POLICY.settings(),
        "runtime_settings": RUNTIME_SETTINGS.snapshot(),
        "runtime_overrides": RUNTIME_SETTINGS.override_keys(),
        "tasks": store.list_tasks(20),
        "media_count": len(os.listdir(CFG.media_dir))
        if os.path.isdir(CFG.media_dir) else 0,
        "browser_running": bool(engine.proc and engine.proc.poll() is None),
        "browser_fallback_count": fb["total"],
        "browser_fallbacks": fb,
        "transport": getattr(CFG, "transport", "auto"),
        "noise_available": NOISE_AVAILABLE,
        "rust_worker": bool(rh),
        "rust_active_tasks": (rh or {}).get("active_tasks", 0),
        "warm_noise_conns": (rh or {}).get("warm_noise_conns", 0) + warm_pool_count(),
        "max_concurrency": getattr(CFG, "max_concurrency", 0),
        "essential_cookies": list(ESSENTIAL_COOKIES),
        "base_url": f"{base}/v1" if base else "",
        "tunnel": tunnel_mgr.status(),
        "auto_import": auto_import_manager.get_latest_summary(),
        "config": {"site": CFG.site_url, "cdp_port": CFG.cdp_port,
                   "image_timeout": CFG.image_timeout,
                   "video_timeout": CFG.video_timeout,
                   "chat_timeout": CFG.chat_timeout,
                   "host": CFG.host, "port": CFG.port,
                   "public_base": base},
    }


# ------------------------- Admin: Account Pool -------------------------
@app.get("/admin/accounts")
def list_accounts(limit: int | None = None, offset: int = 0, _=Depends(auth)):
    st = store.stats()
    eff_limit = limit
    if eff_limit is None and st["total"] > 5000:
        eff_limit = 1000
    items = store.list_accounts(limit=eff_limit, offset=offset)
    return {
        "accounts": items,
        "total": st["total"],
        "offset": max(0, int(offset or 0)),
        "truncated": eff_limit is not None and (max(0, int(offset or 0)) + len(items)) < st["total"],
        "stats": st,
    }


def _extract_cookie_line_credentials(raw_line: str) -> dict[str, str] | None:
    """Extract optional login credentials prefix from pipe-delimited cookie import rows."""
    line = (raw_line or "").strip()
    if not line or line.startswith(("#", "{")) or "\n" in line or "|" not in line:
        return None
    parts = line.split("|")
    if len(parts) < 2:
        return None
    ks0 = _segment_cookie_keys(parts[0])
    if any(k in _CORE_MUSE_COOKIES for k in ks0) or (";" in parts[0] and ks0) or _parse_json_cookies(parts[0]):
        return None
    ks1 = _segment_cookie_keys(parts[1])
    col1_is_cookie = (
        any(k in _CORE_MUSE_COOKIES for k in ks1)
        or (";" in parts[1] and bool(ks1))
        or bool(_parse_json_cookies(parts[1]))
    )
    if col1_is_cookie:
        email = parts[0].strip()
        if is_tempmail_plus_email(email):
            return {"email": email, "password": "", "totp_secret": "", "email_otp": True}
        return None
    if len(parts) < 3:
        return None
    creds, errors = parse_import_lines(line)
    if errors or len(creds) != 1:
        for c in creds:
            c.wipe()
        return None
    c = creds[0]
    out: dict = {"email": c.email, "password": c.password, "totp_secret": c.totp_secret}
    if c.otp_url:
        out["otp_url"] = c.otp_url
    elif c.has_email_otp:
        out["email_otp"] = True
    c.wipe()
    return out


@app.post("/admin/accounts")
def add_account(req: AccountRequest, _=Depends(auth)):
    proxy = req.proxy.configuration() if req.proxy else None
    pending: list[tuple[str, dict, dict | None, dict[str, str] | None]] = []

    if req.batch:
        clean_batch = (req.batch or "").strip()
        if clean_batch.startswith("{"):
            for label, cookies in parse_batch(req.batch):
                pending.append((label, cookies, None, None))
        else:
            for raw_line in clean_batch.splitlines():
                label, cookies = parse_cookie_line(raw_line)
                if cookies:
                    pending.append((label, cookies, None, _extract_cookie_line_credentials(raw_line)))

    cookies = dict(req.cookies)
    header_label = ""
    header_creds: dict[str, str] | None = None
    if req.cookie_header:
        header_label, parsed = parse_cookie_input(req.cookie_header)
        cookies.update(parsed)
        header_creds = _extract_cookie_line_credentials(req.cookie_header)
    if cookies:
        pending.append((req.label.strip() or header_label, cookies, req.expires, header_creds))

    if not pending:
        raise HTTPException(400, "No cookies parsed, check format")

    added: list[dict] = []
    seen: list[dict] = []          # All imported cookie dicts, used to check essential cookies
    with ACCOUNT_POOL.cond:
        if proxy:
            err = proxy_capacity_error(
                store.accounts,
                proxy,
                adding=len(pending),
                limit=proxy_pool.max_accounts_per_proxy,
            )
            if err:
                raise HTTPException(409, err)
        for label, ck, exp, creds in pending:
            acc = store.add_account(ck, label, cookies_exp=exp)
            updates: dict = {}
            if proxy:
                updates["proxy"] = proxy
            if creds:
                updates["credentials"] = creds
            if updates:
                store.update_account(acc["id"], **updates)
            seen.append(ck)
            added.append({"id": acc["id"], "label": acc["label"],
                          "cookie_count": len(ck),
                          "has_credentials": bool(creds),
                          "expires_at": acc.get("expires_at")})

    # Pass if at least one imported account contains all essential cookies
    missing = [n for n in ESSENTIAL_COOKIES
               if not any(n in c for c in seen)]
    return {"added": added, "count": len(added),
            "essential_missing": missing,
            "warning": (f"Missing required cookie: {', '.join(missing)}"
                        if missing else "")}


# One short-lived receipt per account; credentials are represented only by a hash.
_PROXY_TEST_RECEIPTS: dict[str, dict] = {}
_PROXY_TEST_RECEIPT_TTL = 300


def _proxy_test_identity(proxy: dict, cookies: dict | None) -> str:
    value = json.dumps({"proxy": proxy, "cookies": cookies or {}},
                       sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode()).hexdigest()


@app.patch("/admin/accounts/{aid}")
def patch_account(aid: str, req: AccountPatch, _=Depends(auth)):
    with ACCOUNT_POOL.cond:
        existing = store.get_account(aid)
        if not existing:
            raise HTTPException(404, "Account not found")
        changes = {"label": req.label, "enabled": req.enabled, "video_enabled": req.video_enabled}
        if req.enabled is not None:
            changes["proxy_auto_disabled"] = False
        has_pool_pick = bool(req.proxy_pool_id)
        if has_pool_pick or "proxy" in req.model_fields_set:
            if aid in ACCOUNT_POOL.busy_accounts:
                raise HTTPException(409, "Account is busy, retry later")
            if has_pool_pick:
                pool_entry = proxy_pool.get_entry(str(req.proxy_pool_id))
                if not pool_entry:
                    raise HTTPException(404, "Pool proxy not found")
                if not is_proxy_quality_eligible(pool_entry):
                    raise HTTPException(400, "Selected pool proxy failed IP quality check or is disabled")
                resolved = proxy_pool.resolve_proxy_config(str(req.proxy_pool_id))
                if not resolved:
                    raise HTTPException(404, "Pool proxy not found")
                proxy = resolved
            else:
                proxy = req.proxy.configuration(existing.get("proxy")) if req.proxy else {}
                _assert_proxy_server_eligible(proxy.get("server"))
            prev_server = (existing.get("proxy") or {}).get("server")
            if proxy and proxy.get("server") != prev_server:
                cap_err = proxy_capacity_error(
                    store.accounts,
                    proxy,
                    exclude_account_id=aid,
                    limit=proxy_pool.max_accounts_per_proxy,
                )
                if cap_err:
                    raise HTTPException(409, cap_err)
            if not proxy:
                changes["proxy_auto_disabled"] = False
            if proxy != (existing.get("proxy") or {}):
                changes.update(proxy=proxy, synced_at=0, last_keepalive=0,
                               checked_at=0, proxy_status={}, ok=None,
                               note="Proxy changed, retest required")
                receipt = _PROXY_TEST_RECEIPTS.get(aid)
                if (proxy and receipt and 0 <= time.monotonic() - receipt["at"] <= _PROXY_TEST_RECEIPT_TTL
                        and receipt["identity"] == _proxy_test_identity(proxy, existing.get("cookies"))):
                    changes["proxy_status"] = dict(receipt["result"])
                    changes["note"] = "Proxy saved, browser check pending"
                engine._last_http_renew.pop(aid, None)
                invalidate_token_cache(aid)
            _PROXY_TEST_RECEIPTS.pop(aid, None)
        acc = store.update_account(aid, **changes)
        return store.public_account(acc)


@app.post("/admin/accounts/{aid}/proxy/test")
def test_account_proxy(aid: str, req: ProxyTestRequest | None = None, _=Depends(auth)):
    import ipaddress
    import requests
    with _account_operation(aid) as acc:
        if req is not None and req.proxy_pool_id:
            proxy = proxy_pool.resolve_proxy_config(str(req.proxy_pool_id))
            if not proxy:
                raise HTTPException(404, "Pool proxy not found")
        elif req is not None and req.proxy is not None:
            proxy = req.proxy.configuration(acc.get("proxy"))
        elif req is not None:
            raise HTTPException(400, "Proxy URL is required")
        else:
            proxy = _account_proxy(acc)
        if not proxy:
            raise HTTPException(400, "Provide a proxy URL or save a proxy on this account first")
        identity = _proxy_test_identity(proxy, acc.get("cookies"))
        result = {"ok": False, "proxy_configured": True, "proxy_reachable": False,
                  "exit_ip": None, "session_ok": None, "workspace_status": None}
        try:
            # Fixed HTTPS endpoint receives no Muse cookies or proxy credentials.
            with request_proxy_context(proxy) as proxy_options, requests.Session() as session:
                session.trust_env = False
                response = session.get("https://api64.ipify.org?format=json",
                                       timeout=(5, 10), allow_redirects=False,
                                       **proxy_options)
            if response.status_code != 200:
                raise MuseProxyError("Proxy egress check failed, verify proxy and credentials")
            result["exit_ip"] = str(ipaddress.ip_address(response.json()["ip"]))
            result["proxy_reachable"] = True
            checked = engine.renew_session_http(acc.get("cookies") or {}, acc.get("cookies_exp"),
                                                wake_vm=False, proxy=proxy)
            result.update(ok=True, session_ok=True, workspace_status=checked.get("status"),
                          message="Proxy egress and Muse session verified")
        except MuseAuthError as exc:
            reason = str(getattr(exc, "reason", "") or "session_expired")
            msg = (
                f"Proxy reachable, account blocked: {str(exc)[:180]}"
                if reason != "session_expired"
                else "Proxy reachable, Muse session failed"
            )
            result.update(session_ok=False, block_reason=reason, message=msg)
        except MuseProxyError as exc:
            result["message"] = str(exc)
        except MuseSessionUnavailable as exc:
            _persist_session_cookies(aid, exc.cookies, exc.cookies_exp)
            try:
                engine.check_account_usability_http(
                    exc.cookies or acc.get("cookies") or {},
                    exc.cookies_exp or acc.get("cookies_exp"),
                    proxy=proxy,
                    session_status=exc.status,
                    timeout=8.0,
                )
            except MuseAuthError as block_exc:
                reason = str(getattr(block_exc, "reason", "") or "session_expired")
                result.update(
                    session_ok=False,
                    block_reason=reason,
                    message=f"Proxy reachable, account blocked: {str(block_exc)[:180]}",
                )
            except Exception:
                result.update(session_ok=False, message=str(exc))
            else:
                result.update(session_ok=False, message=str(exc))
        except MuseGenerationError as exc:
            result.update(session_ok=False, message=str(exc))
        except (requests.RequestException, ValueError, KeyError, TypeError):
            result["message"] = "Proxy egress check failed"
        recorded = {**result, "checked_at": int(time.time())}
        tested_saved = False
        with ACCOUNT_POOL.cond:
            current = store.get_account(aid)
            if current and identity == _proxy_test_identity(proxy, current.get("cookies")):
                # Unsaved routes stay only in memory; saving the exact configuration may adopt this proof.
                _PROXY_TEST_RECEIPTS[aid] = {"identity": identity, "at": time.monotonic(),
                                           "result": dict(recorded)}
                tested_saved = proxy == _account_proxy(current)
                if tested_saved:
                    store.update_account(aid, proxy_status=dict(recorded))
        result["tested_saved_proxy"] = tested_saved
        return result


@app.delete("/admin/accounts/{aid}")
def del_account(aid: str, _=Depends(auth)):
    ok = store.delete_account(aid)
    if not ok:
        raise HTTPException(404, "Account not found")
    with ACCOUNT_POOL.cond:
        _PROXY_TEST_RECEIPTS.pop(aid, None)
    return {"deleted": True, "id": aid}


@app.post("/admin/accounts/{aid}/test")
async def test_account(aid: str, _=Depends(auth)):
    """Verify whether the account's cookies can still authenticate against muse.ai."""
    acc = store.get_account(aid)
    if not acc:
        raise HTTPException(404, "Account not found")
    if not acc.get("cookies"):
        raise HTTPException(400, "Account has no cookies")

    def _probe():
        with GEN_LOCK, _account_operation(aid) as acc:
            try:
                engine.start()
                engine.refresh(acc["cookies"], acc.get("cookies_exp"), account_id=aid)
                synced = _sync_cookies(aid)
                quota = None
                quota_error = None
                try:  # Session validity and quota readability are independent results.
                    fresh = store.get_account(aid) or acc
                    try:
                        quota = _fetch_account_quota_http(
                            aid, fresh["cookies"], fresh.get("cookies_exp"),
                            proxy=_account_proxy(fresh), timeout=10.0,
                        )
                    except Exception:
                        quota = engine.quota(fresh["cookies"],
                                             fresh.get("cookies_exp"), account_id=aid)
                        if quota.get("found"):
                            quota["checked_at"] = int(time.time())
                            store.update_account(aid, quota=quota)
                        else:
                            quota_error = "Could not read quota from Muse, kept previous cache"
                            quota = None
                except Exception as exc:  # noqa: BLE001
                    quota_error = f"Quota cache not updated ({type(exc).__name__})"
                store.mark(aid, True, "Session valid, quota read failed" if quota_error else "Session valid")
                return {"ok": True, "message": "Session valid",
                        "synced": synced, "quota": quota,
                        "quota_error": quota_error}
            except MuseAuthError as exc:
                reason = _mark_account_auth_error(aid, exc)
                return {"ok": False, "block_reason": reason, "message": str(exc)[:200]}
            except Exception as exc:  # noqa: BLE001
                store.touch_keepalive(aid, None, f"Check unconfirmed (status kept): {str(exc)[:200]}")
                return {"ok": False, "message": str(exc)[:200]}

    res = await asyncio.to_thread(_probe)
    if not res["ok"]:
        return JSONResponse(res, status_code=200)
    return res


@app.post("/admin/accounts/{aid}/relogin")
async def relogin_account(aid: str, _=Depends(auth)):
    return await test_account(aid, _)


@app.post("/admin/accounts/{aid}/cookies")
def update_cookies(aid: str, payload: dict = Body(...), _=Depends(auth)):
    """Replace an account's cookies (used after session expiration)."""
    cookies = dict(payload.get("cookies") or {})
    if payload.get("cookie_header"):
        _, parsed = parse_cookie_input(payload["cookie_header"])
        cookies.update(parsed)
    if not cookies:
        raise HTTPException(400, "No cookies parsed")
    exp = {k: int(v) for k, v in (payload.get("expires") or {}).items()
           if _pos(v)}
    acc = store.update_account(aid, cookies=cookies, ok=None,
                               note="Cookies updated",
                               expiry_anchor=int(time.time()),
                               cookies_exp=exp or None)
    if not acc:
        raise HTTPException(404, "Account not found")
    return {"ok": True, "id": aid, "cookie_count": len(cookies),
            "expires_at": acc.get("expires_at")}


@app.post("/admin/accounts/{aid}/credentials")
def update_account_credentials(aid: str, payload: dict = Body(...), _=Depends(auth)):
    """Save, update, or clear local login credentials (email/password/2FA) for auto re-login."""
    acc = store.get_account(aid)
    if not acc:
        raise HTTPException(404, "Account not found")
    raw_line = payload.get("line")
    if payload.get("clear") is True or (isinstance(raw_line, str) and not raw_line.strip()):
        updated = store.update_account(aid, credentials={})
        pub = store.public_account(updated or acc)
        return {
            "ok": True,
            "id": aid,
            "cleared": True,
            "has_credentials": pub.get("has_credentials", False),
            "has_2fa": pub.get("has_2fa", False),
            "cred_email": pub.get("cred_email"),
        }
    if isinstance(raw_line, str):
        creds, errors = parse_import_lines(raw_line)
        if errors or not creds:
            for c in creds:
                c.wipe()
            msg = errors[0]["error"] if errors else "Expected format: email|pass|2fa"
            raise HTTPException(400, msg)
        c0 = creds[0]
        email, password, totp_secret, otp_url, email_otp = (
            c0.email, c0.password, c0.totp_secret, c0.otp_url, c0.has_email_otp and not c0.otp_url
        )
        for c in creds:
            c.wipe()
    else:
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        totp_secret = str(payload.get("totp_secret") or "").strip()
        otp_url = str(payload.get("otp_url") or "").strip()
        email_otp = bool(payload.get("email_otp")) and is_tempmail_plus_email(email)
        if not email or (not password and not otp_url and not email_otp):
            raise HTTPException(400, "Email and password or OTP URL are required")
        if totp_secret:
            try:
                normalize_totp_secret(totp_secret)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
        if otp_url:
            try:
                otp_url = _validate_otp_url(otp_url)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
    cred_doc: dict = {"email": email, "password": password, "totp_secret": totp_secret}
    if otp_url:
        cred_doc["otp_url"] = otp_url
    elif email_otp:
        cred_doc["email_otp"] = True
    updated = store.update_account(aid, credentials=cred_doc)
    pub = store.public_account(updated or acc)
    return {
        "ok": True,
        "id": aid,
        "cleared": False,
        "has_credentials": pub.get("has_credentials", False),
        "has_2fa": pub.get("has_2fa", False),
        "cred_email": pub.get("cred_email"),
    }


def _build_relogin_creds(
    account_ids: list[str] | None = None,
    *,
    only_expired: bool = False,
    now_ts: int | None = None,
) -> list[ParsedCredential]:
    now_val = int(time.time() if now_ts is None else now_ts)
    wanted = set(account_ids) if account_ids else None
    out: list[ParsedCredential] = []
    for raw_acc in list(getattr(store, "accounts", None) or []):
        aid = str(raw_acc.get("id") or "")
        if wanted is not None and aid not in wanted:
            continue
        if wanted is None and not raw_acc.get("enabled", True):
            continue
        creds = raw_acc.get("credentials")
        if not isinstance(creds, dict):
            continue
        email = str(creds.get("email") or "").strip()
        password = str(creds.get("password") or "")
        otp_url = str(creds.get("otp_url") or "").strip()
        email_otp = bool(creds.get("email_otp"))
        if not email or (not password and not otp_url and not email_otp):
            continue
        if only_expired:
            ce = raw_acc.get("cookies_exp") or {}
            sess_exp = ce.get("hatch_sess")
            sess_expired = isinstance(sess_exp, (int, float)) and int(sess_exp) > 0 and int(sess_exp) <= now_val
            is_session_dead = (
                (raw_acc.get("ok") is False and str(raw_acc.get("block_reason") or "") == "session_expired")
                or sess_expired
            )
            if not is_session_dead:
                continue
        out.append(
            ParsedCredential(
                line=len(out) + 1,
                email=email,
                password=password,
                totp_secret=str(creds.get("totp_secret") or "").strip(),
                otp_url=otp_url,
                account_id=aid,
            )
        )
    return out


def _relogin_proxy_mode() -> str:
    entries = getattr(proxy_pool, "entries", None) or []
    return "pool" if any(e.get("enabled", True) for e in entries) else "default"


@app.post("/admin/accounts/auto-relogin")
async def trigger_accounts_auto_relogin(payload: AutoReloginRequest, _=Depends(auth)):
    """Start an automated browser re-login job using locally saved account credentials."""
    creds = _build_relogin_creds(
        payload.account_ids or None,
        only_expired=payload.only_expired if not payload.account_ids else False,
    )
    if not creds:
        raise HTTPException(400, "No matching accounts have saved login credentials")
    proxy_mode = _relogin_proxy_mode()
    try:
        return await auto_import_manager.start_job(
            creds=creds,
            store=store,
            proxy_pool=proxy_pool,
            guided_manager=guided_login_manager,
            http_test_fn=_auto_import_http_test,
            browser_test_fn=_auto_import_browser_test,
            configured_chromium=CFG.chromium,
            upsert_by_label=True,
            save_credentials=True,
            proxy_mode=proxy_mode,
            allow_proxy_sharing=True,
            run_http_test=payload.run_http_test,
            run_browser_test=payload.run_browser_test,
            timeout=payload.timeout,
            concurrency=(
                payload.concurrency
                if payload.concurrency is not None
                else _auto_relogin_concurrency()
            ),
        )
    except RuntimeError as exc:
        for c in creds:
            c.wipe()
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        for c in creds:
            c.wipe()
        raise HTTPException(400, str(exc)) from None


@app.post("/admin/relogin")
def relogin(_=Depends(auth)):
    acc = store.pick_account(rotate=True)
    if not acc:
        raise HTTPException(400, "No available accounts")
    try:
        with GEN_LOCK, _account_operation(acc["id"]) as selected:
            engine.start()
            engine.refresh(selected["cookies"], selected.get("cookies_exp"), account_id=selected["id"])
            return {"ok": True, "account": selected["id"]}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)


# ------------------------- Admin: Quota -------------------------
@app.post("/admin/accounts/{aid}/quota")
async def query_quota(aid: str, _=Depends(auth)):
    """Fetch live account quota from muse.ai (HTTP or Settings panel) and cache it on the account record.

    Example: {"plan":"Free plan","weekly_reset":"Sep 30",
              "weekly_used_pct":1,"extra_left":"2B tokens left",
              "extra_used_pct":0,"extra_expires":"never"}
    """
    acc = store.get_account(aid)
    if not acc:
        raise HTTPException(404, "Account not found")
    if not acc.get("cookies"):
        raise HTTPException(400, "Account has no cookies")

    def _probe():
        # Fast-path: pure HTTP fetchSubscriptionAction (returns exact resetsAt without Chromium or GEN_LOCK).
        # Only MuseProxyError aborts directly; transient Server Action 401 falls back to Chromium confirmation.
        with _account_operation(aid) as acc:
            try:
                return _fetch_account_quota_http(
                    aid, acc["cookies"], acc.get("cookies_exp"),
                    proxy=_account_proxy(acc), timeout=12.0,
                )
            except MuseProxyError:
                raise
            except Exception as http_exc:  # noqa: BLE001
                log.info("[Quota Query] Account %s HTTP fetch missed (%s), falling back to browser", aid, http_exc)
        with GEN_LOCK, _account_operation(aid) as acc:
            engine.start()
            q = engine.quota(acc["cookies"], acc.get("cookies_exp"), account_id=aid)
            if not q.get("found"):
                raise MuseGenerationError("Could not read quota from Muse, kept previous cache")
            q["checked_at"] = int(time.time())
            store.update_account(aid, quota=q)
            return q

    try:
        return await asyncio.to_thread(_probe)
    except HTTPException:
        raise
    except MuseAuthError as exc:
        _mark_account_auth_error(aid, exc)
        raise HTTPException(401, str(exc)) from exc
    except MuseGenerationError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Quota check failed: {exc}") from exc


@app.post("/admin/accounts/{aid}/clear-cooldown")
async def clear_account_cooldown(aid: str, _=Depends(auth)):
    if not store.get_account(aid):
        raise HTTPException(404, "Account not found")
    store.clear_video_cooldown(aid)
    return {"ok": True}


@app.post("/admin/accounts/{aid}/reset-vm")
async def reset_account_vm(
    aid: str,
    req: AccountResetVmRequest = Body(default_factory=AccountResetVmRequest),
    _=Depends(auth),
):
    """Reset an account's Muse VM and provision a fresh standard VM purely via HTTP."""
    acc_snap = store.get_account(aid)
    if not acc_snap:
        raise HTTPException(404, "Account not found")
    if not (acc_snap.get("cookies") or {}).get("hatch_sess"):
        raise HTTPException(400, "Missing required cookie: hatch_sess")

    def _run():
        with _account_operation(aid) as acc:
            effective_proxy = dict(acc.get("proxy") or {}) or None
            pool_entry = None

            if req.proxy_pool_id:
                pool_entry = proxy_pool.get_entry(str(req.proxy_pool_id))
                if not pool_entry:
                    raise HTTPException(404, "Pool proxy not found")
                if not is_proxy_quality_eligible(pool_entry):
                    raise HTTPException(400, "Selected pool proxy failed IP quality check or is disabled")
                resolved = proxy_pool.resolve_proxy_config(str(req.proxy_pool_id))
                if not resolved:
                    raise HTTPException(404, "Pool proxy not found")
                prev_srv = (effective_proxy or {}).get("server")
                if resolved.get("server") != prev_srv:
                    cap_err = proxy_capacity_error(
                        store.accounts,
                        resolved,
                        exclude_account_id=aid,
                        limit=proxy_pool.max_accounts_per_proxy,
                    )
                    if cap_err:
                        raise HTTPException(409, cap_err)
                effective_proxy = resolved
            elif effective_proxy and effective_proxy.get("server"):
                pool_entry = proxy_pool.find_by_server(str(effective_proxy["server"]))

            tz = "America/Los_Angeles"
            if effective_proxy is None and proxy_pool.entries:
                raise HTTPException(400, "Switch to a healthy supported-region proxy before resetting VM")
            if pool_entry is not None:
                if not is_proxy_quality_eligible(pool_entry):
                    raise HTTPException(400, "Switch to a healthy supported-region proxy before resetting VM")
                st = pool_entry.get("status") or {}
                if not st.get("checked_at"):
                    pool_entry = proxy_pool.test_entry(
                        pool_entry["id"],
                        auto_disable_bad=True,
                        access_probe_cookies=_pick_access_probe_cookies(),
                    )
                    st = pool_entry.get("status") or {}
                    if not st.get("ok"):
                        _reconcile_disabled_proxies([pool_entry["id"]])
                        raise HTTPException(
                            400,
                            f"Proxy failed IP quality check before reset: {st.get('error') or 'unhealthy'}",
                        )
                cc = str(st.get("country") or "").strip().upper()
                if cc and cc not in MUSE_SUPPORTED_COUNTRIES:
                    raise HTTPException(400, f"Unsupported country ({cc}) for Muse, switch proxy before reset")
                tz = guess_timezone(cc, str(st.get("region") or ""))

            # Persist proxy switch only after the proxy passes eligibility & quality checks.
            if req.proxy_pool_id and effective_proxy != (acc.get("proxy") or {}):
                store.update_account(aid, proxy=effective_proxy, proxy_status={}, synced_at=0)
                invalidate_token_cache(aid)

            res = engine.reset_vm_http(
                acc["cookies"],
                acc.get("cookies_exp"),
                proxy=effective_proxy,
                timezone=tz,
            )
            now_ts = int(time.time())
            new_cookies = res["cookies"]
            new_exp = res["cookies_exp"]
            new_vm_id = str(res["new_vm_id"])
            old_vm_id = res.get("old_vm_id")
            short_new = new_vm_id[:8]
            updated = store.update_account(
                aid,
                cookies=new_cookies,
                cookies_exp=new_exp,
                expires_at=account_expiry(new_exp, acc.get("expiry_anchor") or acc.get("created_at")),
                synced_at=now_ts,
                last_keepalive=now_ts,
                checked_at=now_ts,
                ok=True,
                note=f"VM reset ({short_new})",
            )
            store.clear_video_cooldown(aid)
            engine._last_http_renew.pop(aid, None)
            invalidate_token_cache(aid)
            seed_session_vm(aid, effective_proxy, new_vm_id, res.get("endpoint_url"))
            return {
                "ok": True,
                "old_vm_id": old_vm_id,
                "new_vm_id": new_vm_id,
                "vm_state": res.get("vm_state"),
                "timezone": res.get("timezone"),
                "account": store.public_account(updated or store.get_account(aid)),
            }

    def _cleanup_partial_reset(exc: Exception) -> None:
        if not getattr(exc, "vm_deleted", False):
            ck = getattr(exc, "cookies", None)
            if ck:
                _persist_session_cookies(aid, ck, getattr(exc, "cookies_exp", None))
            return
        cur = store.get_account(aid)
        if cur:
            base_ck = dict(cur.get("cookies") or {})
            base_exp = dict(cur.get("cookies_exp") or {})
            for k, v in (getattr(exc, "cookies", None) or {}).items():
                if v:
                    base_ck[k] = v
            for k, v in (getattr(exc, "cookies_exp", None) or {}).items():
                if v:
                    base_exp[k] = v
            base_ck.pop("hatch_vml", None)
            base_ck.pop("hatch_gw", None)
            base_exp.pop("hatch_vml", None)
            base_exp.pop("hatch_gw", None)
            cleaned_ck, cleaned_exp = clean_auth_cookies(base_ck, base_exp)
            store.update_account(aid, cookies=cleaned_ck, cookies_exp=cleaned_exp, synced_at=0)
        engine._last_http_renew.pop(aid, None)
        invalidate_token_cache(aid)

    try:
        return await asyncio.to_thread(_run)
    except HTTPException:
        raise
    except MuseVmResetBlockedError as exc:
        _cleanup_partial_reset(exc)
        raise HTTPException(409, str(exc)) from exc
    except MuseAuthError as exc:
        _cleanup_partial_reset(exc)
        _mark_account_auth_error(aid, exc)
        raise HTTPException(401, str(exc)) from exc
    except (MuseProxyError, MuseGenerationError) as exc:
        _cleanup_partial_reset(exc)
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        _cleanup_partial_reset(exc)
        raise HTTPException(502, f"VM reset failed: {exc}") from exc


@app.post("/admin/quota")
async def query_any_quota(_=Depends(auth)):
    """Query quota using the least-recently-used available account (per-account queries are recommended for multi-account pools)."""
    acc = store.pick_account(rotate=True)
    if not acc:
        raise HTTPException(400, "No available accounts")
    return await query_quota(acc["id"], _)


# ------------------------- Admin: Proxy Pool -------------------------
_PROXY_REGION_STRIKES_LOCK = threading.Lock()
_PROXY_REGION_STRIKES: dict[str, list[tuple[float, str]]] = {}
_PROXY_REGION_STRIKE_INFLIGHT: set[str] = set()
_PROXY_REGION_STRIKE_WINDOW = 1800.0


def _release_and_reconcile_account(acc: dict | None) -> None:
    """Release an account lease and immediately migrate it if its proxy was quarantined while busy."""
    if not acc:
        return
    ACCOUNT_POOL.release(acc.get("id"))
    rel_srv = str((acc.get("proxy") or {}).get("server") or "").strip()
    if rel_srv:
        pe = proxy_pool.find_by_server(rel_srv)
        if pe is not None and (not pe.get("enabled", True) or is_proxy_hard_blocked(pe)):
            _reconcile_disabled_proxies([pe["id"]])


def _clear_proxy_region_strikes(server: str | None) -> None:
    srv = str(server or "").strip()
    if not srv:
        return
    with _PROXY_REGION_STRIKES_LOCK:
        _PROXY_REGION_STRIKES.pop(srv, None)


def _assert_proxy_server_eligible(server: str | None) -> None:
    """Reject binding or using a pool proxy that failed IP quality checks or is disabled."""
    srv = str(server or "").strip()
    if not srv:
        return
    pool_entry = proxy_pool.find_by_server(srv)
    if pool_entry is not None and not is_proxy_quality_eligible(pool_entry):
        raise HTTPException(400, "Selected pool proxy failed IP quality check or is disabled")


def _pick_access_probe_cookies() -> dict | None:
    """Return an unactivated (no hatch_vml) disabled account's hatch_sess for live Meta /access checks."""
    for a in list(store.accounts):
        if a.get("enabled", True):
            continue
        ck = a.get("cookies")
        if isinstance(ck, dict) and ck.get("hatch_sess") and not ck.get("hatch_vml"):
            return {"hatch_sess": ck["hatch_sess"]}
    return None


def _reconcile_all_disabled_proxies() -> dict:
    """Catch any previously busy accounts still bound to disabled or hard-blocked pool proxies."""
    bad_ids = [
        e["id"] for e in list(proxy_pool.entries)
        if not e.get("enabled", True) or is_proxy_hard_blocked(e)
    ]
    return _reconcile_disabled_proxies(bad_ids) if bad_ids else {
        "migrated_accounts": [],
        "disabled_accounts": [],
        "skipped_busy": [],
    }


def _is_proxy_auto_disabled(acc: dict) -> bool:
    """Return True when an account was auto-disabled solely due to proxy unavailability."""
    if "proxy_auto_disabled" in acc:
        return bool(acc.get("proxy_auto_disabled"))
    # Backward compatibility for accounts auto-disabled before proxy_auto_disabled was persisted.
    note = str(acc.get("note") or "")
    return (
        "no healthy fallback" in note
        and (note.startswith("Disabled: proxy ") or note.startswith("Disabled: VPN account "))
    )


def _reconcile_disabled_proxies(disabled_ids: list[str]) -> dict:
    """Migrate accounts off auto-disabled proxies onto healthy pool proxies, never falling back to direct IP."""
    if not disabled_ids:
        return {"migrated_accounts": [], "disabled_accounts": [], "skipped_busy": []}
    bad_entries = [e for e in (proxy_pool.get_entry(pid) for pid in disabled_ids) if e is not None]
    bad_servers = {str(e.get("server") or "") for e in bad_entries if e.get("server")}
    if not bad_servers:
        return {"migrated_accounts": [], "disabled_accounts": [], "skipped_busy": []}

    migrated: list[dict] = []
    disabled_accs: list[dict] = []
    skipped_busy: list[str] = []
    server_to_name = {str(e.get("server") or ""): str(e.get("name") or e.get("id") or "") for e in bad_entries}

    with ACCOUNT_POOL.cond:
        affected = [
            a for a in list(store.accounts)
            if a.get("enabled", True)
            and isinstance(a.get("proxy"), dict)
            and a["proxy"].get("server") in bad_servers
        ]
        for acc in affected:
            aid = acc["id"]
            if aid in ACCOUNT_POOL.busy_accounts:
                skipped_busy.append(aid)
                continue
            bad_srv = str((acc.get("proxy") or {}).get("server") or "")
            bad_name = server_to_name.get(bad_srv, bad_srv)
            allow_switch = bool(proxy_pool.auto_switch_proxy)
            picked = (
                proxy_pool.pick_proxy(
                    list(store.accounts),
                    allow_sharing=True,
                    exclude_account_id=aid,
                    exclude_servers=bad_servers,
                )
                if allow_switch
                else None
            )
            if picked:
                cfg = picked["config"]
                store.update_account(
                    aid,
                    proxy=cfg,
                    proxy_auto_disabled=False,
                    synced_at=0,
                    last_keepalive=0,
                    checked_at=0,
                    proxy_status={},
                    note=f"Auto-switched from blocked proxy {bad_name}",
                )
                engine._last_http_renew.pop(aid, None)
                invalidate_token_cache(aid)
                migrated.append({
                    "account_id": aid,
                    "label": acc.get("label") or aid,
                    "from_proxy": bad_name,
                    "to_proxy": picked["name"],
                })
            else:
                # Keep the old (stopped) proxy binding while disabling the account so flipping
                # enabled=True by mistake can never leak the host's direct IP.
                disabled_note = (
                    f"Disabled: proxy {bad_name} failed IP check, no healthy fallback"
                    if allow_switch
                    else f"Disabled: proxy {bad_name} unavailable, auto-switch off"
                )
                store.update_account(
                    aid,
                    enabled=False,
                    proxy_auto_disabled=True,
                    synced_at=0,
                    last_keepalive=0,
                    checked_at=0,
                    proxy_status={},
                    note=disabled_note,
                )
                engine._last_http_renew.pop(aid, None)
                invalidate_token_cache(aid)
                disabled_accs.append({
                    "account_id": aid,
                    "label": acc.get("label") or aid,
                    "from_proxy": bad_name,
                })
    if migrated or disabled_accs:
        log.warning(
            "Proxy quarantine reconciled: migrated=%d disabled_accounts=%d skipped_busy=%d",
            len(migrated), len(disabled_accs), len(skipped_busy),
        )
    return {
        "migrated_accounts": migrated,
        "disabled_accounts": disabled_accs,
        "skipped_busy": skipped_busy,
    }


def _restore_proxy_auto_disabled_accounts() -> list[dict]:
    """Re-attach and re-enable accounts that were auto-disabled solely due to proxy unavailability."""
    cap = max(1, int(getattr(proxy_pool, "max_accounts_per_proxy", MAX_ACCOUNTS_PER_PROXY)))
    restored: list[dict] = []
    batch_updates: list[tuple[str, dict]] = []
    with ACCOUNT_POOL.cond:
        accounts_snap = list(store.accounts)
        candidates = [
            a for a in accounts_snap
            if a.get("enabled", True) is False
            and a.get("id") not in ACCOUNT_POOL.busy_accounts
            and not str(a.get("block_reason") or "").strip()
            and _is_proxy_auto_disabled(a)
        ]
        if not candidates:
            return []

        usage: dict[str, int] = {}
        for acc in accounts_snap:
            ap = acc.get("proxy")
            if isinstance(ap, dict):
                srv = str(ap.get("server") or "").strip()
                if srv:
                    usage[srv] = usage.get(srv, 0) + 1

        healthy_by_server: dict[str, tuple[dict, dict]] = {}
        healthy_ranked: list[tuple[dict, dict, int, int]] = []
        with proxy_pool._lock:
            for e in proxy_pool.entries:
                if not is_proxy_quality_eligible(e):
                    continue
                st = e.get("status") or {}
                if st.get("ok") is not True:
                    continue
                srv = str(e.get("server") or "").strip()
                if not srv:
                    continue
                cfg = proxy_pool.resolve_proxy_config(e["id"])
                if not cfg:
                    continue
                lat = st.get("latency_ms") if isinstance(st.get("latency_ms"), int) else 99999
                created_at = int(e.get("created_at") or 0)
                healthy_by_server[srv] = (e, cfg)
                healthy_ranked.append((e, cfg, lat, created_at))

        if not healthy_ranked:
            return []

        def _queue_restore(acc: dict, entry: dict, cfg: dict, same_proxy: bool) -> None:
            aid = acc["id"]
            px_name = str(entry.get("name") or cfg["server"])
            batch_updates.append((
                aid,
                {
                    "enabled": True,
                    "proxy_auto_disabled": False,
                    "proxy": cfg,
                    "synced_at": 0,
                    "last_keepalive": 0,
                    "checked_at": 0,
                    "proxy_status": {},
                    "note": (
                        f"Auto-restored on recovered proxy {px_name}"
                        if same_proxy
                        else f"Auto-restored on proxy {px_name}"
                    ),
                },
            ))
            restored.append({
                "account_id": aid,
                "label": acc.get("label") or aid,
                "proxy": px_name,
                "same_proxy": same_proxy,
            })

        # Pass 1: keep accounts on their own recovered proxy when under capacity (preserves IP stickiness).
        remaining: list[dict] = []
        for acc in candidates:
            cur_srv = str((acc.get("proxy") or {}).get("server") or "").strip()
            own = healthy_by_server.get(cur_srv) if cur_srv else None
            if own is not None and usage.get(cur_srv, 0) <= cap:
                _queue_restore(acc, own[0], own[1], True)
            else:
                remaining.append(acc)

        # Pass 2: re-attach remaining paused accounts onto another healthy proxy only when global auto-switch is on.
        for acc in (remaining if proxy_pool.auto_switch_proxy else ()):
            old_srv = str((acc.get("proxy") or {}).get("server") or "").strip()
            best_entry = None
            best_cfg = None
            best_key = None
            for entry, cfg, lat, created_at in healthy_ranked:
                srv = cfg["server"]
                eff_used = usage.get(srv, 0) - (1 if srv == old_srv else 0)
                if eff_used >= cap:
                    continue
                key = (eff_used, lat, created_at)
                if best_key is None or key < best_key:
                    best_key = key
                    best_entry = entry
                    best_cfg = cfg
            if best_cfg is None or best_entry is None:
                break
            new_srv = best_cfg["server"]
            if old_srv:
                usage[old_srv] = max(0, usage.get(old_srv, 0) - 1)
            usage[new_srv] = usage.get(new_srv, 0) + 1
            _queue_restore(acc, best_entry, best_cfg, new_srv == old_srv)

        if batch_updates:
            if callable(getattr(type(store), "bulk_update_accounts", None)):
                store.bulk_update_accounts(batch_updates)
            else:
                for aid, fields in batch_updates:
                    store.update_account(aid, **fields)
            for aid, _ in batch_updates:
                engine._last_http_renew.pop(aid, None)
                invalidate_token_cache(aid)
                ACCOUNT_POOL._wake_one_async_locked(aid)
            ACCOUNT_POOL.cond.notify_all()

    if restored:
        log.info(
            "Proxy recovery restored %d auto-disabled account(s)",
            len(restored),
        )
    return restored


def _record_proxy_region_strike(cur_acc: dict) -> None:
    """Verify or quarantine a pool proxy after an account hits a Muse region/IP block."""
    srv = str((cur_acc.get("proxy") or {}).get("server") or "").strip()
    if not srv:
        return
    entry = proxy_pool.find_by_server(srv)
    if not entry or not entry.get("enabled", True):
        return
    pid = entry["id"]
    now_m = time.monotonic()
    with _PROXY_REGION_STRIKES_LOCK:
        hist = [
            (ts, aid) for ts, aid in _PROXY_REGION_STRIKES.get(srv, [])
            if now_m - ts <= _PROXY_REGION_STRIKE_WINDOW
        ]
        hist.append((now_m, str(cur_acc.get("id") or "")))
        _PROXY_REGION_STRIKES[srv] = hist
        distinct_accounts = {aid for _, aid in hist if aid}
        immediate_quarantine = len(distinct_accounts) >= 2
        if not immediate_quarantine:
            if pid in _PROXY_REGION_STRIKE_INFLIGHT:
                return
            _PROXY_REGION_STRIKE_INFLIGHT.add(pid)

    def _check_or_quarantine():
        try:
            if immediate_quarantine:
                proxy_pool.mark_bad(
                    pid,
                    "Proxy IP blocked by Muse region check",
                    quality_code="muse_geo_blocked",
                    disable=True,
                )
                _reconcile_disabled_proxies([pid])
                return
            tested = proxy_pool.test_entry(
                pid,
                auto_disable_bad=True,
                access_probe_cookies=_pick_access_probe_cookies(),
            )
            if not tested.get("enabled", True):
                _reconcile_disabled_proxies([pid])
        except Exception as exc:  # noqa: BLE001
            log.warning("Proxy region strike check failed for %s: %s", pid, exc)
        finally:
            if not immediate_quarantine:
                with _PROXY_REGION_STRIKES_LOCK:
                    _PROXY_REGION_STRIKE_INFLIGHT.discard(pid)

    threading.Thread(target=_check_or_quarantine, daemon=True).start()


def _vpn_login_available() -> bool:
    return (not is_running_in_docker()) or bool(shutil.which("Xvfb"))


def _proxies_payload() -> dict:
    items = proxy_pool.list_public(store.accounts)
    healthy = sum(1 for p in items if (p.get("status") or {}).get("ok") is True)
    wg_count = sum(1 for p in items if p.get("kind") == "wireguard")
    bound_accounts = sum(len(p.get("assigned_accounts") or []) for p in items)
    in_docker = is_running_in_docker()
    return {
        "proxies": items,
        "vpn_accounts": vpn_accounts.list_public(proxy_pool.entries),
        "in_docker": in_docker,
        "vpn_login_available": _vpn_login_available(),
        "wiremux_available": proxy_pool.wiremux_available(),
        "wireproxy_available": proxy_pool.wiremux_available(),
        "port_range": [CFG.wg_port_start, CFG.wg_port_end],
        "max_accounts_per_proxy": proxy_pool.max_accounts_per_proxy,
        "sweep_interval_minutes": proxy_pool.sweep_interval_minutes,
        "auto_switch_proxy": proxy_pool.auto_switch_proxy,
        "stats": {
            "total": len(items),
            "enabled": sum(1 for p in items if p.get("enabled", True)),
            "healthy": healthy,
            "wireguard": wg_count,
            "bound_accounts": bound_accounts,
        },
    }


@app.get("/admin/proxies")
def list_proxies(_=Depends(auth)):
    return _proxies_payload()


@app.get("/admin/vpn-accounts")
def list_vpn_accounts(_=Depends(auth)):
    in_docker = is_running_in_docker()
    return {
        "ok": True,
        "in_docker": in_docker,
        "vpn_login_available": _vpn_login_available(),
        "vpn_accounts": vpn_accounts.list_public(proxy_pool.entries),
    }


def _resolve_vpn_pool_proxy(pool_pid: str) -> dict[str, Any]:
    pool_entry = proxy_pool.get_entry(pool_pid)
    if not pool_entry:
        raise HTTPException(404, "Pool proxy not found")
    if not pool_entry.get("enabled", True):
        raise HTTPException(400, "Selected pool proxy is disabled")
    if (pool_entry.get("status") or {}).get("reachable") is False:
        raise HTTPException(400, "Selected pool proxy is unreachable")
    resolved = proxy_pool.resolve_proxy_config(pool_pid)
    if not resolved:
        raise HTTPException(404, "Pool proxy not found")
    return resolved


@app.post("/admin/vpn-accounts/connect")
async def connect_vpn_account(req: VpnAccountConnectRequest, _=Depends(auth)):
    if not _vpn_login_available():
        raise HTTPException(
            400,
            "In-app VPN browser login is disabled inside Docker without Xvfb. Use Desktop App, run outside Docker, or import WireGuard .conf files.",
        )
    prov = req.provider
    existing_vpn = vpn_accounts.get_account(req.account_id) if req.account_id else None
    if req.account_id and not existing_vpn:
        raise HTTPException(404, "VPN account not found")
    target_countries = normalize_countries(req.countries)

    mode = req.proxy_mode
    if mode is None:
        if req.proxy is not None or str(req.proxy_pool_id or "").strip():
            mode = "proxy"
        elif existing_vpn and existing_vpn.get("proxy"):
            mode = "account"
        else:
            mode = "default"

    effective_proxy: dict[str, Any] | None = None
    effective_pool_id = ""
    should_set_proxy = False
    if mode == "account":
        if not (existing_vpn and existing_vpn.get("proxy")):
            raise HTTPException(400, "Selected VPN account has no saved proxy")
        effective_proxy = dict(existing_vpn["proxy"])
        effective_pool_id = str(existing_vpn.get("proxy_pool_id") or "").strip()
    elif mode == "proxy":
        pool_pid = str(req.proxy_pool_id or "").strip()
        if pool_pid:
            effective_proxy = _resolve_vpn_pool_proxy(pool_pid)
            effective_pool_id = pool_pid
        else:
            if req.proxy is None:
                raise HTTPException(400, "Proxy URL is required")
            effective_proxy = req.proxy.configuration(existing_vpn.get("proxy") if existing_vpn else None)
            effective_pool_id = ""
        should_set_proxy = bool(req.save_proxy)
    elif mode == "default":
        if req.proxy_mode == "default" and existing_vpn and existing_vpn.get("proxy") and req.save_proxy:
            should_set_proxy = True
            effective_proxy = None
            effective_pool_id = ""

    if effective_proxy:
        target_host = "my.surfshark.com" if prov == "surfshark" else "account.protonvpn.com"
        ok_px, px_err = await asyncio.to_thread(preflight_proxy, effective_proxy, target_host, 443, 6.0)
        if not ok_px:
            raise HTTPException(400, px_err)

    async def _on_connected(
        *,
        bridge: Any,
        cookies: dict[str, str],
        info: dict[str, Any],
        meta: dict[str, Any],
        session: dict[str, Any],
    ) -> dict[str, Any]:
        if prov == "surfshark":
            sub_info = extract_surfshark_subscription(info.get("subscription"), info.get("me"))
            saved = vpn_accounts.upsert_account(
                provider="surfshark",
                label=req.label,
                account_id=req.account_id,
                account_email=str(info.get("email") or sub_info.get("email") or ""),
                plan=str(sub_info.get("plan") or "Unlimited"),
                max_connections=25,
                max_keys=50,
                remote_keys_count=int(info.get("count") or 0),
                subscription_expires_at=sub_info.get("subscription_expires_at"),
                subscription_renew=sub_info.get("subscription_renew"),
                cookies=cookies,
                meta={},
                proxy=effective_proxy,
                proxy_pool_id=effective_pool_id,
                set_proxy=should_set_proxy,
                status="connected",
                last_error="",
            )
        else:
            saved = vpn_accounts.upsert_account(
                provider="proton",
                label=req.label,
                account_id=req.account_id,
                account_email=str(info.get("username") or ""),
                plan=str(info.get("planTitle") or ""),
                max_connections=int(info.get("maxConnect") or PROTON_DEFAULT_PLUS_MAX),
                max_tier=int(info.get("maxTier") or 0),
                remote_keys_count=int(info.get("certsCount") or 0),
                subscription_expires_at=info.get("subscriptionExpiresAt"),
                subscription_renew=info.get("subscriptionRenew"),
                subscription_delinquent=info.get("subscriptionDelinquent"),
                subscription_grace_end=info.get("subscriptionGraceEnd"),
                cookies=cookies,
                meta=meta,
                proxy=effective_proxy,
                proxy_pool_id=effective_pool_id,
                set_proxy=should_set_proxy,
                status="connected",
                last_error="",
            )
        vid = str(saved["id"])
        auto_count = int(req.auto_count or 0)
        if auto_count <= 0:
            pub = vpn_accounts.public_account(saved, proxy_pool.entries)
            return {
                "ok": True,
                "vpn_account": pub,
                "added_count": 0,
                "ok_count": 0,
                "auto_disabled_count": 0,
                "errors": [],
                "message": f"Đã kết nối {pub['label']}",
            }

        existing_eps = {
            str(e.get("endpoint") or "")
            for e in proxy_pool.entries
            if e.get("kind") == "wireguard"
        }
        added: list[dict] = []
        errors: list[str] = []
        try:
            if prov == "surfshark":
                n = max(1, min(SURFSHARK_MAX_BATCH, auto_count))
                ka = 0 if req.keepalive is None else int(req.keepalive)
                clusters = await asyncio.to_thread(
                    fetch_surfshark_clusters,
                    **({"proxy": effective_proxy} if effective_proxy else {}),
                )
                planned = await asyncio.to_thread(
                    plan_surfshark_endpoints,
                    clusters,
                    n,
                    target_countries,
                    existing_eps,
                )
                num_keys = (len(planned) + SURFSHARK_PER_KEY - 1) // SURFSHARK_PER_KEY
                prefix = f"m2a-{vid[-4:]}-{time.strftime('%m%d%H%M')}"
                keypairs = []
                pub_payload = []
                for idx in range(1, num_keys + 1):
                    priv_b64, pub_b64 = await asyncio.to_thread(generate_x25519_keypair)
                    kname = f"{prefix}-{idx:02d}"
                    keypairs.append({"name": kname, "priv": priv_b64, "pub": pub_b64, "id": ""})
                    pub_payload.append({"name": kname, "pubKey": pub_b64, "manual": True})
                reg = await bridge.eval_js(
                    build_surfshark_register_js(pub_payload),
                    timeout=max(45.0, len(pub_payload) * 5.0 + 20.0),
                )
                if not isinstance(reg, dict):
                    raise VpnProviderError("Invalid response from Surfshark key registration")
                reg_rows = list(reg.get("registered") or [])
                reg_by_pub = {str(r.get("pubKey") or ""): r for r in reg_rows}
                ok_pubs = {
                    str(r.get("pubKey") or "")
                    for r in reg_rows
                    if r.get("status") in (200, 201, "exists")
                }
                if not ok_pubs:
                    raise VpnProviderError(str(reg.get("error") or "Surfshark key registration failed"))
                for kp in keypairs:
                    kp["id"] = str((reg_by_pub.get(kp["pub"]) or {}).get("id") or "")
                for i, item in enumerate(planned):
                    kp = keypairs[i // SURFSHARK_PER_KEY]
                    if kp["pub"] not in ok_pubs:
                        continue
                    conf = build_surfshark_conf(
                        kp["priv"],
                        item["pubKey"],
                        item["endpoint"],
                        item["location"],
                        kp["name"],
                        keepalive=ka,
                    )
                    try:
                        added.append(
                            proxy_pool.add_wireguard(
                                conf,
                                name=item["name"],
                                vpn_account_id=vid,
                                vpn_provider="surfshark",
                                vpn_key_id=kp["id"],
                                vpn_key_name=kp["name"],
                                enabled=True,
                                sync_wiremux=False,
                            )
                        )
                    except Exception as exc:  # noqa: BLE001
                        errors.append(str(exc))
                if reg.get("error"):
                    errors.append(str(reg["error"]))
                saved = vpn_accounts.update_account(
                    vid,
                    remote_keys_count=int(reg.get("totalKeys") or saved.get("remote_keys_count") or 0),
                    status="connected",
                    last_error="",
                ) or saved
            else:
                n = max(1, min(PROTON_MAX_BATCH, auto_count))
                ka = 25 if req.keepalive is None else int(req.keepalive)
                uid = str(meta.get("x_pm_uid") or "")
                app_ver = str(meta.get("x_pm_appversion") or "")
                log_res = await bridge.eval_js(build_proton_logicals_js(uid, app_ver), timeout=45.0)
                if not isinstance(log_res, dict) or not log_res.get("ok"):
                    raise VpnProviderError(str((log_res or {}).get("error") or "Failed to load Proton servers"))
                peers = select_proton_servers(
                    list(log_res.get("logicals") or []),
                    int(saved.get("max_tier") or 0),
                    n,
                    target_countries,
                    exclude_endpoints=existing_eps,
                )
                prepared: list[dict[str, Any]] = []
                js_items: list[dict[str, Any]] = []
                ts_tag = int(time.time()) % 10000
                for idx, peer in enumerate(peers, 1):
                    ed_pub, x_priv = await asyncio.to_thread(generate_proton_ed25519_keypair)
                    dev_name = f"m2a-{vid[-4:]}-{peer['countryCode'].lower()}-{ts_tag}-{idx}"
                    features: dict[str, Any] = {
                        "peerName": peer["name"],
                        "peerIp": peer["entry_ip"],
                        "peerPublicKey": peer["pub_key"],
                        "platform": "Linux",
                    }
                    if peer.get("label"):
                        features["Bouncing"] = peer["label"]
                    prepared.append({"peer": peer, "x_priv": x_priv, "dev_name": dev_name})
                    js_items.append({"edPubKey": ed_pub, "deviceName": dev_name, "features": features})
                reg = await bridge.eval_js(
                    build_proton_register_js(uid, app_ver, js_items),
                    timeout=max(45.0, len(js_items) * 5.0 + 20.0),
                )
                if not isinstance(reg, dict):
                    raise VpnProviderError("Invalid response from Proton certificate registration")
                reg_by_dev = {str(r.get("deviceName") or ""): r for r in reg.get("registered") or []}
                certs_added = 0
                for prep in prepared:
                    r_row = reg_by_dev.get(prep["dev_name"]) or {}
                    if r_row.get("status") not in (200, 201):
                        continue
                    certs_added += 1
                    conf = build_proton_conf(prep["x_priv"], prep["peer"], prep["dev_name"], keepalive=ka)
                    key_id = str(r_row.get("serialNumber") or r_row.get("fingerprint") or "")
                    try:
                        added.append(
                            proxy_pool.add_wireguard(
                                conf,
                                name=f"pt-{prep['peer']['name']}",
                                vpn_account_id=vid,
                                vpn_provider="proton",
                                vpn_key_id=key_id,
                                vpn_key_name=prep["dev_name"],
                                enabled=True,
                                sync_wiremux=False,
                            )
                        )
                    except Exception as exc:  # noqa: BLE001
                        errors.append(str(exc))
                if not certs_added:
                    raise VpnProviderError(str(reg.get("error") or "Proton certificate registration failed"))
                if reg.get("error"):
                    errors.append(str(reg["error"]))
                saved = vpn_accounts.update_account(
                    vid,
                    remote_keys_count=int(saved.get("remote_keys_count") or 0) + certs_added,
                    status="connected",
                    last_error="",
                ) or saved
        except Exception as exc:  # noqa: BLE001
            saved = vpn_accounts.update_account(vid, last_error=str(exc)) or saved
            return {
                "ok": False,
                "vpn_account": vpn_accounts.public_account(saved, proxy_pool.entries),
                "error": f"Đã lưu tài khoản nhưng tạo WireGuard lỗi: {exc}",
            }

        if added:
            await asyncio.to_thread(
                proxy_pool.sync_wireguard_tunnels,
                [int(e["local_port"]) for e in added if e.get("local_port")],
            )
        verify_meta: dict[str, Any] = {}
        if added:
            _, verify_meta = await asyncio.to_thread(_verify_added_proxies, added)
        ok_count = int(verify_meta.get("ok_count") or 0)
        disabled_count = int(verify_meta.get("auto_disabled_count") or 0)
        pub = vpn_accounts.public_account(saved, proxy_pool.entries)
        msg = f"Đã kết nối {pub['label']} và tạo {len(added)} proxy ({ok_count} đạt kiểm tra IP)"
        return {
            "ok": True,
            "vpn_account": pub,
            "added_count": len(added),
            "ok_count": ok_count,
            "auto_disabled_count": disabled_count,
            "errors": errors,
            "message": msg,
        }

    try:
        return await guided_login_manager.start_vpn_session(
            provider=prov,
            label=req.label,
            vpn_account_id=req.account_id,
            auto_count=req.auto_count,
            countries=target_countries,
            keepalive=req.keepalive,
            timeout=req.timeout,
            headless=req.headless,
            configured_chromium=CFG.chromium,
            vpn_profiles_dir=CFG.vpn_profiles_dir,
            proxy=effective_proxy,
            on_connected=_on_connected,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/admin/vpn-accounts/connect/status/{session_id}")
def vpn_connect_status(session_id: str, _=Depends(auth)):
    session = guided_login_manager.get_status(session_id)
    if session is None or session.get("mode") != "vpn":
        raise HTTPException(404, "VPN connect session not found")
    if session.get("status") in ("succeeded", "failed"):
        return {**session, **_proxies_payload()}
    return session


@app.post("/admin/vpn-accounts/connect/cancel/{session_id}")
async def vpn_connect_cancel(session_id: str, _=Depends(auth)):
    session = guided_login_manager.get_status(session_id)
    if session is None or session.get("mode") != "vpn":
        raise HTTPException(404, "VPN connect session not found")
    await guided_login_manager.cancel_session(session_id)
    return {"ok": True, "status": "cancelled"}


@app.post("/admin/vpn-accounts/{vid}/generate")
async def generate_vpn_proxies(vid: str, req: VpnAccountGenerateRequest, _=Depends(auth)):
    if not vpn_accounts.get_account(vid):
        raise HTTPException(404, "VPN account not found")

    def _run():
        res = vpn_accounts.generate_from_saved_account(
            vid,
            proxy_pool,
            count=req.count,
            countries=req.countries,
            keepalive=req.keepalive,
            verify_fn=_verify_added_proxies if req.verify else None,
        )
        added = res.pop("added", [])
        return {
            **res,
            "added": [proxy_pool.public_entry(e, store.accounts) for e in added],
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.post("/admin/vpn-accounts/sync-all")
async def sync_all_vpn_accounts(
    req: VpnAccountSyncAllRequest = Body(default_factory=VpnAccountSyncAllRequest),
    _=Depends(auth),
):
    def _run():
        all_ids = [str(a.get("id") or "") for a in vpn_accounts.accounts if a.get("id")]
        wanted = [i for i in dict.fromkeys(req.ids) if i in set(all_ids)] if req.ids else all_ids
        ok_count = 0
        reauth_count = 0
        failed_count = 0
        for vid in wanted:
            try:
                r = vpn_accounts.sync_account(vid)
                if r.get("ok"):
                    ok_count += 1
                elif r.get("needs_reauth"):
                    reauth_count += 1
                else:
                    failed_count += 1
            except Exception:  # noqa: BLE001
                failed_count += 1
        return {
            "ok": True,
            "synced_count": len(wanted),
            "ok_count": ok_count,
            "reauth_count": reauth_count,
            "failed_count": failed_count,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.post("/admin/vpn-accounts/{vid}/sync")
async def sync_vpn_account(vid: str, _=Depends(auth)):
    if not vpn_accounts.get_account(vid):
        raise HTTPException(404, "VPN account not found")

    def _run():
        res = vpn_accounts.sync_account(vid)
        return {
            "ok": bool(res.get("ok")),
            "needs_reauth": bool(res.get("needs_reauth")),
            "proxy_error": bool(res.get("proxy_error")),
            "refreshed": bool(res.get("refreshed")),
            "error": str(res.get("error") or ""),
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.patch("/admin/vpn-accounts/{vid}")
async def patch_vpn_account(vid: str, req: VpnAccountPatchRequest, _=Depends(auth)):
    existing = vpn_accounts.get_account(vid)
    if not existing:
        raise HTTPException(404, "VPN account not found")
    set_exp = req.clear_subscription_expires_at or (req.subscription_expires_at is not None)
    exp_val = None if req.clear_subscription_expires_at else req.subscription_expires_at
    set_proxy = False
    proxy_val: dict[str, Any] | None = None
    next_pool_id = ""
    pool_pid = str(req.proxy_pool_id or "").strip()
    if req.clear_proxy:
        set_proxy = True
        proxy_val = None
        next_pool_id = ""
    elif pool_pid:
        set_proxy = True
        proxy_val = _resolve_vpn_pool_proxy(pool_pid)
        next_pool_id = pool_pid
    elif "proxy" in req.model_fields_set:
        set_proxy = True
        proxy_val = req.proxy.configuration(existing.get("proxy")) if req.proxy else None
        next_pool_id = ""
    try:
        updated = vpn_accounts.patch_account(
            vid,
            label=req.label,
            subscription_expires_at=exp_val,
            set_subscription_expires_at=set_exp,
            subscription_note=req.subscription_note,
            proxy=proxy_val,
            proxy_pool_id=next_pool_id,
            set_proxy=set_proxy,
        )
    except VpnProviderError as exc:
        raise HTTPException(400, str(exc)) from None
    if not updated:
        raise HTTPException(404, "VPN account not found")
    return {
        "ok": True,
        "vpn_account": vpn_accounts.public_account(updated, proxy_pool.entries),
        **_proxies_payload(),
    }


def _migrate_or_disable_bound_accounts(
    bound: list[dict],
    *,
    excluded_servers: set[str],
    migrate_accounts: bool,
    switched_note: str,
    disabled_note: str,
    unbound_note: str,
    disabled_note_no_switch: str | None = None,
) -> tuple[int, int, int]:
    """Must be called while holding ACCOUNT_POOL.cond.
    Migrates bound accounts onto healthy fallback proxies; if none exist, unbinds and
    disables active accounts so they never fall back to the host's direct IP.
    Returns (migrated_count, disabled_count, unbound_count).
    """
    if not bound:
        return 0, 0, 0

    excluded = {str(s).strip() for s in excluded_servers if s}
    usage: dict[str, int] = {}
    eligible: list[tuple[dict, int, int, int]] = []
    cap = max(1, int(getattr(proxy_pool, "max_accounts_per_proxy", MAX_ACCOUNTS_PER_PROXY)))
    can_migrate = bool(migrate_accounts and proxy_pool.auto_switch_proxy)
    if can_migrate:
        for acc in store.accounts:
            ap = acc.get("proxy")
            if isinstance(ap, dict):
                srv = str(ap.get("server") or "").strip()
                if srv:
                    usage[srv] = usage.get(srv, 0) + 1
        with proxy_pool._lock:
            for e in proxy_pool.entries:
                if not is_proxy_quality_eligible(e):
                    continue
                srv = str(e.get("server") or "").strip()
                if not srv or srv in excluded:
                    continue
                cfg = proxy_pool.resolve_proxy_config(e["id"])
                if not cfg:
                    continue
                st = e.get("status") or {}
                rank = 0 if st.get("ok") is True else 1
                lat = st.get("latency_ms") if isinstance(st.get("latency_ms"), int) else 99999
                created_at = int(e.get("created_at") or 0)
                eligible.append((cfg, rank, lat, created_at))

    migrated_count = 0
    disabled_count = 0
    unbound_count = 0
    batch_updates: list[tuple[str, dict]] = []
    for a in bound:
        aid = a["id"]
        old_srv = str((a.get("proxy") or {}).get("server") or "").strip()
        chosen_cfg: dict | None = None
        if can_migrate and eligible:
            best_key = None
            for cfg, rank, lat, created_at in eligible:
                srv = cfg["server"]
                eff_used = usage.get(srv, 0) - (1 if srv == old_srv else 0)
                if eff_used >= cap:
                    continue
                key = (eff_used, rank, lat, created_at)
                if best_key is None or key < best_key:
                    best_key = key
                    chosen_cfg = cfg
        if chosen_cfg is not None:
            new_srv = chosen_cfg["server"]
            if old_srv:
                usage[old_srv] = max(0, usage.get(old_srv, 0) - 1)
            usage[new_srv] = usage.get(new_srv, 0) + 1
            upd_mig = {
                "proxy": chosen_cfg,
                "synced_at": 0,
                "last_keepalive": 0,
                "checked_at": 0,
                "proxy_status": {},
                "note": switched_note,
            }
            if a.get("enabled", True):
                upd_mig["proxy_auto_disabled"] = False
            batch_updates.append((aid, upd_mig))
            migrated_count += 1
        else:
            if old_srv:
                usage[old_srv] = max(0, usage.get(old_srv, 0) - 1)
            was_enabled = bool(a.get("enabled", True))
            keep_auto_disabled = bool(was_enabled or _is_proxy_auto_disabled(a))
            eff_disabled_note = (
                disabled_note
                if can_migrate
                else (disabled_note_no_switch or disabled_note)
            )
            batch_updates.append((
                aid,
                {
                    "proxy": {},
                    "enabled": False,
                    "proxy_auto_disabled": keep_auto_disabled,
                    "synced_at": 0,
                    "last_keepalive": 0,
                    "checked_at": 0,
                    "proxy_status": {},
                    "ok": None,
                    "note": eff_disabled_note if was_enabled else unbound_note,
                },
            ))
            unbound_count += 1
            if was_enabled:
                disabled_count += 1
        engine._last_http_renew.pop(aid, None)
        invalidate_token_cache(aid)

    if batch_updates:
        if callable(getattr(type(store), "bulk_update_accounts", None)):
            store.bulk_update_accounts(batch_updates)
        else:
            for aid, fields in batch_updates:
                store.update_account(aid, **fields)
    return migrated_count, disabled_count, unbound_count


def _delete_vpn_account_sync(
    vid: str,
    *,
    delete_proxies: bool = True,
    revoke_remote: bool = False,
    migrate_accounts: bool = True,
    force: bool = True,
    exclude_servers: set[str] | None = None,
    sync_wiremux: bool = True,
) -> dict[str, Any]:
    acc = vpn_accounts.get_account(vid)
    if not acc:
        raise HTTPException(404, "VPN account not found")
    acc_label = str(acc.get("label") or vid)
    linked = [e for e in proxy_pool.entries if e.get("vpn_account_id") == vid]
    migrated_count = 0
    disabled_count = 0
    unbound_count = 0
    deleted_count = 0
    revoked_keys = 0
    if delete_proxies and linked:
        servers = {str(e.get("server") or "") for e in linked if e.get("server")}
        excluded = set(exclude_servers or ()) | servers
        with ACCOUNT_POOL.cond:
            bound = [
                a for a in store.accounts
                if isinstance(a.get("proxy"), dict) and a["proxy"].get("server") in servers
            ]
            if bound and not force:
                raise HTTPException(
                    409,
                    f"{len(bound)} accounts are still bound to this VPN account's proxies, confirm force delete",
                )
            for a in bound:
                if a["id"] in ACCOUNT_POOL.busy_accounts:
                    raise HTTPException(409, f"Account {a.get('label') or a['id']} is busy, cannot unbind proxy")
            migrated_count, disabled_count, unbound_count = _migrate_or_disable_bound_accounts(
                bound,
                excluded_servers=excluded,
                migrate_accounts=migrate_accounts,
                switched_note=f"Auto-switched from removed VPN account {acc_label}",
                disabled_note=f"Disabled: VPN account {acc_label} removed, no healthy fallback proxy",
                disabled_note_no_switch=f"Disabled: VPN account {acc_label} removed, auto-switch off",
                unbound_note="Proxy removed with VPN account",
            )
        if revoke_remote:
            revoked_keys = vpn_accounts.revoke_remote_keys_best_effort(
                acc,
                [str(e.get("vpn_key_id") or "") for e in linked if e.get("vpn_key_id")],
            )
        for e in linked:
            proxy_pool.delete_entry(e["id"], sync_wiremux=False)
            _clear_proxy_region_strikes(e.get("server"))
            deleted_count += 1
        if sync_wiremux and deleted_count > 0:
            proxy_pool.sync_wireguard_tunnels(start_if_stopped=False)
    elif revoke_remote and linked:
        revoked_keys = vpn_accounts.revoke_remote_keys_best_effort(
            acc,
            [str(e.get("vpn_key_id") or "") for e in linked if e.get("vpn_key_id")],
        )
    vpn_accounts.delete_account(vid)
    return {
        "deleted_proxies": deleted_count,
        "migrated_count": migrated_count,
        "disabled_count": disabled_count,
        "unbound_count": unbound_count,
        "revoked_keys": revoked_keys,
    }


@app.post("/admin/vpn-accounts/batch-delete")
async def batch_delete_vpn_accounts(req: VpnAccountBatchDeleteRequest, _=Depends(auth)):
    uniq_ids = [i for i in dict.fromkeys(req.ids) if i]
    if not uniq_ids:
        raise HTTPException(400, "Select at least one VPN account")

    def _run():
        existing = [vid for vid in uniq_ids if vpn_accounts.get_account(vid) is not None]
        if not existing:
            raise HTTPException(404, "No matching VPN accounts found")
        existing_set = set(existing)
        # Exclude every proxy being deleted in this batch so accounts never migrate onto a doomed peer.
        batch_servers = {
            str(e.get("server") or "")
            for e in proxy_pool.entries
            if e.get("vpn_account_id") in existing_set and e.get("server")
        }
        deleted_accounts = 0
        deleted_proxies = 0
        migrated_count = 0
        disabled_count = 0
        unbound_count = 0
        revoked_keys = 0
        skipped_busy: list[str] = []
        for vid in existing:
            acc = vpn_accounts.get_account(vid)
            if not acc:
                continue
            try:
                res = _delete_vpn_account_sync(
                    vid,
                    delete_proxies=req.delete_proxies,
                    revoke_remote=req.revoke_remote,
                    migrate_accounts=req.migrate_accounts,
                    force=req.force,
                    exclude_servers=batch_servers,
                    sync_wiremux=False,
                )
                deleted_accounts += 1
                deleted_proxies += int(res["deleted_proxies"])
                migrated_count += int(res["migrated_count"])
                disabled_count += int(res["disabled_count"])
                unbound_count += int(res["unbound_count"])
                revoked_keys += int(res["revoked_keys"])
            except HTTPException as exc:
                if exc.status_code == 409:
                    skipped_busy.append(str(acc.get("label") or vid))
                    continue
                raise
        if deleted_proxies > 0:
            proxy_pool.sync_wireguard_tunnels(start_if_stopped=False)
        return {
            "ok": True,
            "deleted_accounts": deleted_accounts,
            "deleted_proxies": deleted_proxies,
            "migrated_count": migrated_count,
            "disabled_count": disabled_count,
            "unbound_count": unbound_count,
            "revoked_keys": revoked_keys,
            "skipped_busy": skipped_busy,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.delete("/admin/vpn-accounts/{vid}")
async def delete_vpn_account(
    vid: str,
    delete_proxies: bool = True,
    revoke_remote: bool = False,
    migrate_accounts: bool = True,
    force: bool = True,
    _=Depends(auth),
):
    def _run():
        res = _delete_vpn_account_sync(
            vid,
            delete_proxies=delete_proxies,
            revoke_remote=revoke_remote,
            migrate_accounts=migrate_accounts,
            force=force,
            sync_wiremux=True,
        )
        return {
            "ok": True,
            **res,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


def _summarize_proxy_tests(tested: list[dict], *, reconcile: bool = False) -> dict:
    """Build test counts and optionally reconcile accounts off auto-disabled proxies."""
    ok_count = sum(1 for e in tested if (e.get("status") or {}).get("ok") is True)
    disabled_ids = [
        e["id"] for e in tested
        if (e.get("status") or {}).get("auto_disabled") is True
    ]
    out: dict = {
        "tested_count": len(tested),
        "ok_count": ok_count,
        "auto_disabled_count": len(disabled_ids),
        "auto_disabled": disabled_ids,
    }
    if reconcile:
        reconciled = _reconcile_disabled_proxies(disabled_ids) if disabled_ids else {
            "migrated_accounts": [],
            "disabled_accounts": [],
            "skipped_busy": [],
        }
        out.update(reconciled)
    if ok_count > 0:
        out["restored_accounts"] = _restore_proxy_auto_disabled_accounts()
    elif reconcile:
        out["restored_accounts"] = []
    return out


def _verify_added_proxies(entries: list[dict]) -> tuple[list[dict], dict]:
    """Run IP quality checks on newly added proxies and immediately quarantine bad ones."""
    if not entries:
        return [], _summarize_proxy_tests([])
    tested = proxy_pool.test_entries(
        [e["id"] for e in entries],
        auto_disable_bad=True,
        access_probe_cookies=_pick_access_probe_cookies(),
    )
    return tested, _summarize_proxy_tests(tested)


@app.post("/admin/proxies")
async def add_proxies(req: ProxyPoolAddRequest, _=Depends(auth)):
    if req.batch and req.batch.strip():
        def _run_batch():
            res = proxy_pool.add_batch_text(req.batch)
            added = list(res["added"])
            verify_meta: dict = {}
            if req.verify and added:
                added, verify_meta = _verify_added_proxies(added)
            return {
                "ok": True,
                "added_count": len(added),
                "skipped_count": len(res["skipped"]),
                "errors": res["errors"],
                "added": [proxy_pool.public_entry(e, store.accounts) for e in added],
                **verify_meta,
                **_proxies_payload(),
            }
        return await asyncio.to_thread(_run_batch)
    if not req.server or not req.server.strip():
        raise HTTPException(400, "Provide a proxy URL or batch list")

    def _run_one():
        try:
            entry = proxy_pool.add_http_or_socks(
                req.server,
                name=req.name,
                username=req.username,
                password=req.password,
            )
        except (ProxyPoolError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from None
        verify_meta: dict = {}
        if req.verify:
            tested, verify_meta = _verify_added_proxies([entry])
            if tested:
                entry = tested[0]
        return {
            "ok": True,
            "proxy": proxy_pool.public_entry(entry, store.accounts),
            **verify_meta,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run_one)


@app.post("/admin/proxies/wireguard")
async def add_wireguard_proxies(req: ProxyPoolWgRequest, _=Depends(auth)):
    items: list[tuple[str, str]] = []
    if req.items:
        for it in req.items:
            if it.config and it.config.strip():
                items.append((it.name, it.config))
    elif req.config and req.config.strip():
        items.append((req.name, req.config))
    if not items:
        raise HTTPException(400, "Provide at least one WireGuard .conf")

    def _run():
        added = []
        errors = []
        for nm, cfg_txt in items:
            try:
                added.append(proxy_pool.add_wireguard(cfg_txt, name=nm))
            except (ProxyPoolError, ValueError) as exc:
                errors.append(str(exc))
        if not added and errors:
            raise HTTPException(400, errors[0])
        verify_meta: dict = {}
        if req.verify and added:
            added, verify_meta = _verify_added_proxies(added)
        return {
            "ok": True,
            "added_count": len(added),
            "errors": errors,
            "added": [proxy_pool.public_entry(e, store.accounts) for e in added],
            **verify_meta,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.post("/admin/proxies/test-all")
async def test_all_pool_proxies(auto_disable: bool = True, _=Depends(auth)):
    def _run():
        tested = proxy_pool.test_all(
            only_enabled=True,
            auto_disable_bad=auto_disable,
            access_probe_cookies=_pick_access_probe_cookies(),
        )
        summary = _summarize_proxy_tests(tested, reconcile=True)
        return {
            "ok": True,
            **summary,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.post("/admin/proxies/batch")
async def batch_pool_proxies(req: ProxyPoolBatchRequest, _=Depends(auth)):
    uniq_ids = [pid for pid in dict.fromkeys(req.ids) if pid]
    if not uniq_ids:
        raise HTTPException(400, "Select at least one proxy")

    def _run():
        targets = [e for pid in uniq_ids if (e := proxy_pool.get_entry(pid)) is not None]
        if not targets:
            raise HTTPException(404, "No matching proxies found")

        if req.action == "test":
            testable = [
                e for e in targets
                if e.get("kind") != "wireguard" or e.get("enabled", True)
            ]
            skipped_disabled = len(targets) - len(testable)
            if not testable:
                raise HTTPException(
                    400,
                    "Selected WireGuard proxies are disabled, enable them before testing",
                )
            try:
                tested = proxy_pool.test_entries(
                    [e["id"] for e in testable],
                    auto_disable_bad=True,
                    access_probe_cookies=_pick_access_probe_cookies(),
                )
            except ProxyPoolError as exc:
                raise HTTPException(400, str(exc)) from None
            summary = _summarize_proxy_tests(tested, reconcile=True)
            return {
                "ok": True,
                "action": "test",
                "skipped_disabled": skipped_disabled,
                **summary,
                **_proxies_payload(),
            }

        if req.action in ("enable", "disable"):
            want_enabled = req.action == "enable"
            changed_ids: list[str] = []
            wg_ports: list[int] = []
            wg_changed = False
            for e in targets:
                was_enabled = bool(e.get("enabled", True))
                clear_auto_disabled = (not want_enabled) and bool((e.get("status") or {}).get("auto_disabled"))
                if was_enabled == want_enabled and not clear_auto_disabled:
                    continue
                proxy_pool.update_entry(e["id"], enabled=want_enabled, sync_wiremux=False)
                changed_ids.append(e["id"])
                if e.get("kind") == "wireguard":
                    wg_changed = True
                    if want_enabled and e.get("local_port"):
                        wg_ports.append(int(e["local_port"]))
            if wg_changed:
                try:
                    proxy_pool.sync_wireguard_tunnels(
                        wait_ports=wg_ports if want_enabled else None,
                        start_if_stopped=want_enabled,
                    )
                except ProxyPoolError as exc:
                    raise HTTPException(400, str(exc)) from None
            extra: dict = {}
            if want_enabled and changed_ids:
                try:
                    tested = proxy_pool.test_entries(
                        changed_ids,
                        auto_disable_bad=True,
                        access_probe_cookies=_pick_access_probe_cookies(),
                    )
                except ProxyPoolError as exc:
                    raise HTTPException(400, str(exc)) from None
                for te in tested:
                    if (te.get("status") or {}).get("ok") is True:
                        _clear_proxy_region_strikes(te.get("server"))
                extra = _summarize_proxy_tests(tested, reconcile=True)
            elif not want_enabled and changed_ids:
                extra = _reconcile_disabled_proxies(changed_ids)
            return {
                "ok": True,
                "action": req.action,
                "updated_count": len(changed_ids),
                **extra,
                **_proxies_payload(),
            }

        # delete
        batch_servers = {
            str(e.get("server") or "")
            for e in targets
            if e.get("server")
        }
        deleted_count = 0
        migrated_count = 0
        disabled_count = 0
        unbound_count = 0
        skipped_busy: list[str] = []
        wg_deleted = False
        for e in targets:
            px_name = str(e.get("name") or e["id"])
            with ACCOUNT_POOL.cond:
                bound = [
                    a for a in store.accounts
                    if isinstance(a.get("proxy"), dict) and a["proxy"].get("server") == e.get("server")
                ]
                if bound and not req.force:
                    skipped_busy.append(px_name)
                    continue
                if any(a["id"] in ACCOUNT_POOL.busy_accounts for a in bound):
                    skipped_busy.append(px_name)
                    continue
                mig, dis, unb = _migrate_or_disable_bound_accounts(
                    bound,
                    excluded_servers=batch_servers,
                    migrate_accounts=True,
                    switched_note=f"Auto-switched from removed proxy {px_name}",
                    disabled_note=f"Disabled: proxy {px_name} removed, no healthy fallback proxy",
                    disabled_note_no_switch=f"Disabled: proxy {px_name} removed, auto-switch off",
                    unbound_note="Proxy removed from pool",
                )
                migrated_count += mig
                disabled_count += dis
                unbound_count += unb
            if e.get("kind") == "wireguard":
                wg_deleted = True
            proxy_pool.delete_entry(e["id"], sync_wiremux=False)
            _clear_proxy_region_strikes(e.get("server"))
            deleted_count += 1
        if wg_deleted:
            proxy_pool.sync_wireguard_tunnels(start_if_stopped=False)
        return {
            "ok": True,
            "action": "delete",
            "deleted_count": deleted_count,
            "migrated_count": migrated_count,
            "disabled_count": disabled_count,
            "unbound_count": unbound_count,
            "skipped_busy": skipped_busy,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.put("/admin/proxies/settings")
def save_proxy_pool_settings(req: ProxyPoolSettingsRequest, _=Depends(auth)):
    if (
        req.max_accounts_per_proxy is None
        and req.sweep_interval_minutes is None
        and req.auto_switch_proxy is None
    ):
        raise HTTPException(400, "No proxy pool settings provided")
    prev_limit = proxy_pool.max_accounts_per_proxy
    prev_auto_switch = proxy_pool.auto_switch_proxy
    try:
        if req.max_accounts_per_proxy is not None:
            proxy_pool.set_max_accounts_per_proxy(req.max_accounts_per_proxy)
        if req.sweep_interval_minutes is not None:
            proxy_pool.set_sweep_interval_minutes(req.sweep_interval_minutes)
            _wake_proxy_sweep_loop()
        if req.auto_switch_proxy is not None:
            proxy_pool.set_auto_switch_proxy(req.auto_switch_proxy)
    except ProxyPoolError as exc:
        raise HTTPException(400, str(exc)) from None
    turned_on_auto_switch = req.auto_switch_proxy is True and not prev_auto_switch
    reconciled = _reconcile_all_disabled_proxies() if turned_on_auto_switch else None
    restored = (
        _restore_proxy_auto_disabled_accounts()
        if (
            turned_on_auto_switch
            or (req.max_accounts_per_proxy is not None and req.max_accounts_per_proxy > prev_limit)
        )
        else []
    )
    out = {"ok": True, "restored_accounts": restored, **_proxies_payload()}
    if reconciled is not None:
        out["migrated_accounts"] = reconciled["migrated_accounts"]
        out["disabled_accounts"] = reconciled["disabled_accounts"]
    return out


@app.post("/admin/proxies/auto-assign")
def auto_assign_pool_proxies(req: ProxyPoolAutoAssignRequest = Body(default_factory=ProxyPoolAutoAssignRequest), _=Depends(auth)):
    with ACCOUNT_POOL.cond:
        res = proxy_pool.auto_assign(
            store,
            only_unassigned=req.only_unassigned,
            allow_sharing=req.allow_sharing,
            exclude_account_ids=ACCOUNT_POOL.busy_accounts,
        )
        for item in res["assigned"]:
            engine._last_http_renew.pop(item["account_id"], None)
            invalidate_token_cache(item["account_id"])
    restored = _restore_proxy_auto_disabled_accounts()
    return {"ok": True, **res, "restored_accounts": restored, **_proxies_payload()}


@app.patch("/admin/proxies/{pid}")
async def patch_pool_proxy(pid: str, req: ProxyPoolPatchRequest, _=Depends(auth)):
    def _run():
        prev = proxy_pool.get_entry(pid)
        was_enabled = bool(prev.get("enabled", True)) if prev else False
        try:
            updated = proxy_pool.update_entry(pid, name=req.name, enabled=req.enabled)
        except ProxyPoolError as exc:
            raise HTTPException(400, str(exc)) from None
        if not updated:
            raise HTTPException(404, "Proxy not found")
        extra: dict = {}
        if req.enabled is True and not was_enabled:
            updated = proxy_pool.test_entry(
                pid,
                auto_disable_bad=True,
                access_probe_cookies=_pick_access_probe_cookies(),
            )
            if (updated.get("status") or {}).get("ok") is True:
                _clear_proxy_region_strikes(updated.get("server"))
            extra = _summarize_proxy_tests([updated], reconcile=True)
        return {
            "ok": True,
            "proxy": proxy_pool.public_entry(updated, store.accounts),
            **extra,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.delete("/admin/proxies/{pid}")
async def delete_pool_proxy(pid: str, force: bool = False, migrate_accounts: bool = True, _=Depends(auth)):
    def _run():
        entry = proxy_pool.get_entry(pid)
        if not entry:
            raise HTTPException(404, "Proxy not found")
        px_name = str(entry.get("name") or pid)
        srv = str(entry.get("server") or "")
        with ACCOUNT_POOL.cond:
            bound = [
                a for a in store.accounts
                if isinstance(a.get("proxy"), dict) and a["proxy"].get("server") == srv
            ]
            if bound and not force:
                raise HTTPException(409, f"{len(bound)} accounts are still bound to this proxy, unbind first or confirm force delete")
            for a in bound:
                if a["id"] in ACCOUNT_POOL.busy_accounts:
                    raise HTTPException(409, f"Account {a.get('label') or a['id']} is busy, cannot unbind proxy")
            migrated_count, disabled_count, unbound_count = _migrate_or_disable_bound_accounts(
                bound,
                excluded_servers={srv} if srv else set(),
                migrate_accounts=migrate_accounts,
                switched_note=f"Auto-switched from removed proxy {px_name}",
                disabled_note=f"Disabled: proxy {px_name} removed, no healthy fallback proxy",
                disabled_note_no_switch=f"Disabled: proxy {px_name} removed, auto-switch off",
                unbound_note="Proxy removed from pool",
            )
        proxy_pool.delete_entry(pid)
        _clear_proxy_region_strikes(srv)
        return {
            "ok": True,
            "migrated_count": migrated_count,
            "disabled_count": disabled_count,
            "unbound_count": unbound_count,
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


@app.post("/admin/proxies/{pid}/test")
async def test_pool_proxy(pid: str, auto_disable: bool = True, _=Depends(auth)):
    def _run():
        try:
            entry = proxy_pool.test_entry(
                pid,
                auto_disable_bad=auto_disable,
                access_probe_cookies=_pick_access_probe_cookies(),
            )
        except ProxyPoolError as exc:
            code = 404 if ("not found" in str(exc).lower() or "不存在" in str(exc)) else 400
            raise HTTPException(code, str(exc)) from None
        summary = _summarize_proxy_tests([entry], reconcile=True)
        return {
            "ok": bool((entry.get("status") or {}).get("ok")),
            "auto_disabled": summary["auto_disabled_count"] > 0,
            "proxy": proxy_pool.public_entry(entry, store.accounts),
            "migrated_accounts": summary["migrated_accounts"],
            "disabled_accounts": summary["disabled_accounts"],
            "restored_accounts": summary["restored_accounts"],
            "skipped_busy": summary["skipped_busy"],
            **_proxies_payload(),
        }

    return await asyncio.to_thread(_run)


# ------------------------- Admin: Invites -------------------------
INVITE_BATCH_JITTER = (1.0, 2.5)


def _flatten_invite_item(acc: dict, ok: bool = True, error: str | None = None,
                         cached: bool = False) -> dict:
    inv = acc.get("invite") if isinstance(acc.get("invite"), dict) else {}
    return {
        "id": acc.get("id"),
        "label": acc.get("label") or acc.get("id"),
        "enabled": acc.get("enabled", True),
        "ok": ok if error is None else False,
        "cached": cached,
        "invite_state": inv.get("invite_state"),
        "code": inv.get("code"),
        "uses_remaining": inv.get("uses_remaining"),
        "use_count": inv.get("use_count"),
        "max_uses": inv.get("max_uses"),
        "has_redeemed_invite_code": inv.get("has_redeemed_invite_code"),
        "invite_link": inv.get("invite_link") or ("https://muse.ai/join" if inv else None),
        "share_text": inv.get("share_text"),
        "reward": inv.get("reward"),
        "checked_at": inv.get("checked_at"),
        "error": error,
    }


def _has_cached_invite(acc: dict | None) -> bool:
    inv = acc.get("invite") if isinstance(acc, dict) else None
    return isinstance(inv, dict) and bool(inv.get("checked_at"))


def _is_invite_available(item: dict) -> bool:
    code = str(item.get("code") or "").strip()
    if not code:
        return False
    if str(item.get("invite_state") or "").upper() == "EXHAUSTED":
        return False
    rem = item.get("uses_remaining")
    if rem is not None and int(rem) <= 0:
        return False
    return True


def _fetch_account_invite_sync(aid: str, force: bool = False) -> dict:
    acc = store.get_account(aid)
    if not acc:
        raise HTTPException(404, "Account not found")
    if not force and _has_cached_invite(acc):
        return {
            "ok": True,
            "cached": True,
            "id": aid,
            "label": acc.get("label") or aid,
            "enabled": acc.get("enabled", True),
            "invite": acc["invite"],
        }
    if not acc.get("cookies"):
        return {
            "ok": False,
            "cached": False,
            "id": aid,
            "label": acc.get("label") or aid,
            "enabled": acc.get("enabled", True),
            "invite": acc.get("invite"),
            "error": "Account has no valid cookies",
        }
    try:
        with _account_operation(aid) as locked_acc:
            res = engine.fetch_invite_http(
                locked_acc["cookies"],
                locked_acc.get("cookies_exp"),
                proxy=_account_proxy(locked_acc),
            )
            updates: dict[str, Any] = {"invite": res["invite"]}
            if res.get("rotated"):
                updates["cookies"] = res["cookies"]
                updates["cookies_exp"] = res["cookies_exp"]
            updated = store.update_account(aid, **updates) or locked_acc
            return {
                "ok": True,
                "cached": False,
                "id": aid,
                "label": updated.get("label") or aid,
                "enabled": updated.get("enabled", True),
                "invite": res["invite"],
            }
    except HTTPException as exc:
        return {
            "ok": False,
            "cached": False,
            "busy": exc.status_code == 409,
            "id": aid,
            "label": acc.get("label") or aid,
            "enabled": acc.get("enabled", True),
            "invite": acc.get("invite"),
            "error": str(exc.detail),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "cached": False,
            "id": aid,
            "label": acc.get("label") or aid,
            "enabled": acc.get("enabled", True),
            "invite": acc.get("invite"),
            "error": str(exc),
        }


def _invite_export_items(
    only_available: bool = False,
    refresh: bool = False,
    force: bool = False,
    account_id: str = "",
) -> list[dict]:
    target_aid = str(account_id or "").strip()
    if target_aid:
        one = store.get_account(target_aid)
        if not one:
            raise HTTPException(404, "Account not found")
        accounts_snapshot = [one]
    else:
        accounts_snapshot = list(store.accounts)

    items: list[dict] = []
    fetched_live = 0
    for a in accounts_snapshot:
        aid = a["id"]
        err = None
        row_ok = True
        cached = False
        if refresh:
            needs_live = force or not _has_cached_invite(a)
            if needs_live and fetched_live > 0:
                lo, hi = INVITE_BATCH_JITTER
                if hi > 0:
                    time.sleep(random.uniform(lo, hi))
            res = _fetch_account_invite_sync(aid, force=force)
            row_ok = bool(res.get("ok"))
            cached = bool(res.get("cached"))
            err = res.get("error")
            if not cached and not err:
                fetched_live += 1
        fresh_acc = store.get_account(aid) or a
        row = _flatten_invite_item(fresh_acc, ok=row_ok, error=err, cached=cached or not refresh)
        if only_available and not _is_invite_available(row):
            continue
        items.append(row)
    return items


@app.post("/admin/accounts/{aid}/invite")
async def fetch_account_invite(aid: str, force: bool = False, _=Depends(auth)):
    acc = store.get_account(aid)
    if not acc:
        raise HTTPException(404, "Account not found")
    if not force and _has_cached_invite(acc):
        return {
            "ok": True,
            "cached": True,
            "id": aid,
            "label": acc.get("label") or aid,
            "enabled": acc.get("enabled", True),
            "invite": acc["invite"],
        }
    if not acc.get("cookies"):
        raise HTTPException(400, "Account has no cookies")
    res = await asyncio.to_thread(_fetch_account_invite_sync, aid, force)
    if not res.get("ok"):
        status = 409 if res.get("busy") else 502
        raise HTTPException(status, res.get("error") or "Failed to fetch invite code")
    return res


@app.post("/admin/invites/refresh")
async def refresh_all_invites(force: bool = False, only_available: bool = False, _=Depends(auth)):
    items = await asyncio.to_thread(
        _invite_export_items, only_available=only_available, refresh=True, force=force
    )
    eligible_count = sum(1 for item in items if _is_invite_available(item))
    return {"ok": True, "count": len(items), "eligible_count": eligible_count, "items": items}


@app.get("/admin/invites/export")
async def export_invites(
    format: Literal["json", "csv", "txt", "codes"] = "txt",
    only_available: bool = False,
    refresh: bool = False,
    force: bool = False,
    account_id: str = "",
    _=Depends(auth),
):
    items = await asyncio.to_thread(
        _invite_export_items,
        only_available=only_available,
        refresh=refresh,
        force=force,
        account_id=account_id,
    )
    eligible_count = sum(1 for item in items if _is_invite_available(item))
    if format == "json":
        return {
            "exported_at": int(time.time()),
            "count": len(items),
            "eligible_count": eligible_count,
            "items": items,
        }
    if format == "codes":
        lines = [str(item["code"]) for item in items if item.get("code")]
        body = ("\n".join(lines) + "\n") if lines else ""
        return Response(
            content=body,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="muse2api-invite-codes.txt"'},
        )
    if format == "txt":
        lines = []
        for item in items:
            code = item.get("code") or "-"
            rem = item.get("uses_remaining")
            mx = item.get("max_uses")
            usage = f"{rem}/{mx}" if rem is not None and mx is not None else "-"
            state = item.get("invite_state") or ("ERROR" if item.get("error") else "UNKNOWN")
            link = item.get("invite_link") or "https://muse.ai/join"
            lines.append(f"{item['label']} | {code} | {usage} | {state} | {link}")
        body = ("\n".join(lines) + "\n") if lines else ""
        return Response(
            content=body,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="muse2api-invites.txt"'},
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "label", "enabled", "invite_state", "code",
        "uses_remaining", "use_count", "max_uses",
        "has_redeemed_invite_code", "invite_link", "checked_at",
    ])
    for item in items:
        writer.writerow([
            item.get("id") or "",
            item.get("label") or "",
            item.get("enabled", True),
            item.get("invite_state") or "",
            item.get("code") or "",
            "" if item.get("uses_remaining") is None else item.get("uses_remaining"),
            "" if item.get("use_count") is None else item.get("use_count"),
            "" if item.get("max_uses") is None else item.get("max_uses"),
            "" if item.get("has_redeemed_invite_code") is None else item.get("has_redeemed_invite_code"),
            item.get("invite_link") or "",
            "" if item.get("checked_at") is None else item.get("checked_at"),
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="muse2api-invites.csv"'},
    )


# ------------------------- Admin: Access Info / API Key -------------------------
def _public_base() -> str:
    if CFG.public_base:
        return CFG.public_base.rstrip("/")
    return tunnel_mgr.active_public_url()


class TunnelConfigRequest(BaseModel):
    mode: Literal["quick", "domain"] | None = None
    hostname: str | None = None
    allow_remote_admin: bool | None = None
    auto_start: bool | None = None


@app.get("/admin/tunnel")
def admin_get_tunnel(_=Depends(auth)):
    return tunnel_mgr.status()


@app.put("/admin/tunnel/config")
def admin_update_tunnel_config(req: TunnelConfigRequest, _=Depends(auth)):
    try:
        return tunnel_mgr.update_config(
            mode=req.mode,
            hostname=req.hostname,
            allow_remote_admin=req.allow_remote_admin,
            auto_start=req.auto_start,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/admin/tunnel/start")
async def admin_start_tunnel(req: TunnelConfigRequest | None = Body(default=None), _=Depends(auth)):
    payload = req or TunnelConfigRequest()
    try:
        return await asyncio.to_thread(
            tunnel_mgr.start,
            mode=payload.mode,
            hostname=payload.hostname,
            allow_remote_admin=payload.allow_remote_admin,
            auto_start=payload.auto_start,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/admin/tunnel/stop")
async def admin_stop_tunnel(_=Depends(auth)):
    return await asyncio.to_thread(tunnel_mgr.stop)


@app.post("/admin/tunnel/cf-login")
async def admin_tunnel_cf_login(_=Depends(auth)):
    return await asyncio.to_thread(tunnel_mgr.start_cf_login)


@app.post("/admin/tunnel/cf-login/cancel")
async def admin_tunnel_cf_login_cancel(_=Depends(auth)):
    return await asyncio.to_thread(tunnel_mgr.cancel_cf_login)


@app.post("/admin/tunnel/cf-logout")
async def admin_tunnel_cf_logout(_=Depends(auth)):
    return await asyncio.to_thread(tunnel_mgr.logout_cf)


@app.get("/admin/apikey")
def get_apikey(_=Depends(auth)):
    base = _public_base()
    base_url = f"{base}/v1" if base else ""
    return {"api_key": CFG.api_key, "base_url": base_url,
            "models_url": f"{base}/v1/models" if base else "",
            "media_url": f"{base}/v1/media/{{name}}" if base else "/v1/media/{name}"}


@app.post("/admin/apikey/rotate")
def rotate_apikey(_=Depends(auth)):
    """Generate a new API key, persist it to .env, and activate immediately without restart."""
    import secrets
    new_key = "m2a_" + secrets.token_hex(24)
    old = CFG.api_key
    CFG.api_key = new_key
    _persist_env("MUSE2API_KEY", new_key)
    return {"ok": True, "api_key": new_key, "previous": old,
            "message": "New API key active, previous key invalidated"}


def _persist_env(key: str, value: str):
    """Persist a config key to .env atomically while preserving other lines."""
    os.makedirs(CFG.base_dir, exist_ok=True)
    path = os.path.join(CFG.base_dir, ".env")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    found = False
    for i, ln in enumerate(lines):
        if ln.strip().startswith(key + "="):
            lines[i] = f"{key}={value}"
            found = True
    if not found:
        lines.append(f"{key}={value}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).strip() + "\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


# ------------------------- Admin: Backup & Restore -------------------------
_BACKUP_RESTORE_LOCK = threading.Lock()


class BackupExportRequest(BaseModel):
    password: str = Field(default="", max_length=256)


def _validate_queue_settings_dict(raw: dict[str, Any]) -> dict[str, Any]:
    known = {k: v for k, v in raw.items() if k in QueueSettings.model_fields}
    return QueueSettings.model_validate(known).model_dump()


def _parse_uploaded_backup(raw: bytes, password: str) -> tuple[BackupPayload, bool]:
    return parse_backup_bytes(
        raw,
        password,
        current_app_version=app.version,
        runtime_validator=RUNTIME_SETTINGS.validate_overrides,
        known_runtime_fields=frozenset(RuntimeSettingsPatch.model_fields.keys()),
        queue_validator=_validate_queue_settings_dict,
        known_queue_fields=frozenset(QueueSettings.model_fields.keys()),
        proxy_settings_validator=proxy_pool.validate_settings_dict,
    )


def _snapshot_operational_backup() -> tuple[bytes, BackupPayload]:
    accounts = store.snapshot_accounts()
    proxies, proxy_settings, wg_files = proxy_pool.export_state()
    vpn_accs = vpn_accounts.export_accounts()
    rt_overrides = RUNTIME_SETTINGS.export_overrides()
    q_settings = QUEUE_POLICY.settings()
    tunnel_cfg, tunnel_cf = tunnel_mgr.export_state()
    return build_backup_zip(
        app_version=app.version,
        accounts=accounts,
        proxies=proxies,
        proxy_settings=proxy_settings,
        wireguard_files=wg_files,
        vpn_accounts=vpn_accs,
        runtime_settings=rt_overrides,
        queue_settings=q_settings,
        tunnel_config=tunnel_cfg,
        tunnel_cf_files=tunnel_cf,
    )


def _apply_backup_payload(
    payload: BackupPayload,
    *,
    allow_stop_tunnel: bool,
    best_effort: bool = False,
) -> list[str]:
    warnings: list[str] = []
    steps = [
        ("runtime_settings", lambda: RUNTIME_SETTINGS.replace_overrides(payload.runtime_settings, payload.queue_settings or None)),
        ("vpn_accounts", lambda: vpn_accounts.replace_all(payload.vpn_accounts)),
        ("proxy_pool", lambda: warnings.extend(
            proxy_pool.replace_state(
                payload.proxies,
                payload.proxy_settings,
                payload.wireguard_files,
                sync_tunnels=True,
            )
        )),
        ("accounts", lambda: store.replace_all_accounts(payload.accounts)),
        ("tunnel", lambda: warnings.extend(
            tunnel_mgr.replace_state(
                payload.tunnel_config,
                payload.tunnel_cf_files,
                allow_stop_running=allow_stop_tunnel,
            )
        )),
    ]
    for step_name, fn in steps:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            if not best_effort:
                raise
            log.exception("[Backup] Rollback step '%s' failed: %s", step_name, exc)
    THREAD_CACHE.clear()
    invalidate_token_cache()
    close_warm_connections()
    _wake_keepalive_loop()
    return warnings


async def _read_upload_bounded(upload: UploadFile, max_bytes: int = MAX_BACKUP_BYTES) -> bytes:
    buf = bytearray()
    chunk_size = 1024 * 1024
    try:
        while True:
            chunk = await upload.read(chunk_size)
            if not chunk:
                break
            if len(buf) + len(chunk) > max_bytes:
                raise HTTPException(413, "Backup file exceeds 50 MB size limit")
            buf.extend(chunk)
    finally:
        await upload.close()
    return bytes(buf)


@app.get("/admin/backup/info")
def admin_backup_info(_=Depends(auth)):
    proxies, _, wg_files = proxy_pool.export_state()
    tunnel_cfg, tunnel_cf = tunnel_mgr.export_state()
    rt_overrides = RUNTIME_SETTINGS.export_overrides()
    q_settings = QUEUE_POLICY.settings()
    tunnel_configured = bool(
        tunnel_cfg.get("hostname")
        or tunnel_cfg.get("tunnel_id")
        or tunnel_cfg.get("auto_start")
        or tunnel_cf
    )
    return {
        "counts": {
            "accounts": len(store.accounts),
            "proxies": len(proxies),
            "wireguard_configs": len(wg_files),
            "vpn_accounts": len(vpn_accounts.export_accounts()),
            "has_runtime_settings": bool(rt_overrides or q_settings),
            "has_tunnel_config": tunnel_configured,
        },
        "excludes": list(EXCLUDED_ITEMS),
        "safety_backups": list_safety_backups(CFG.data_dir),
    }


@app.post("/admin/backup/export")
async def admin_backup_export(req: BackupExportRequest = Body(default_factory=BackupExportRequest), _=Depends(auth)):
    password = req.password
    if password and len(password) < ENC_MIN_PASSWORD_LEN:
        raise HTTPException(400, f"Backup password must be at least {ENC_MIN_PASSWORD_LEN} characters")

    def _build():
        with _BACKUP_RESTORE_LOCK:
            zip_bytes, _ = _snapshot_operational_backup()
        if password:
            return encrypt_backup(zip_bytes, password), True
        return zip_bytes, False

    try:
        payload_bytes, encrypted = await asyncio.to_thread(_build)
    except BackupValidationError as exc:
        raise HTTPException(400, str(exc)) from None

    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    ext = "m2abak" if encrypted else "zip"
    filename = f"muse2api-backup-{stamp}.{ext}"
    media_type = "application/octet-stream" if encrypted else "application/zip"
    return Response(
        content=payload_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Backup-Encrypted": "1" if encrypted else "0",
        },
    )


@app.post("/admin/backup/inspect")
async def admin_backup_inspect(
    file: UploadFile = File(...),
    password: str = Form(default=""),
    _=Depends(auth),
):
    raw = await _read_upload_bounded(file)

    try:
        payload, encrypted = await asyncio.to_thread(_parse_uploaded_backup, raw, password)
    except BackupPasswordRequiredError:
        return {"ok": True, "encrypted": True, "needs_password": True}
    except (BackupPasswordError, BackupValidationError) as exc:
        raise HTTPException(400, str(exc)) from None

    return {
        "ok": True,
        "encrypted": encrypted,
        "needs_password": False,
        "manifest": payload.manifest,
        "counts": payload.counts(),
        "compatibility": payload.compatibility,
    }


@app.post("/admin/backup/restore")
async def admin_backup_restore(
    request: Request,
    file: UploadFile = File(...),
    password: str = Form(default=""),
    _=Depends(auth),
):
    raw = await _read_upload_bounded(file)
    allow_stop_tunnel = _is_local_client(request)

    def _restore():
        if not _BACKUP_RESTORE_LOCK.acquire(blocking=False):
            raise HTTPException(409, "Another backup or restore operation is already in progress")
        paused = False
        try:
            with ACCOUNT_POOL.cond:
                if ACCOUNT_POOL.busy_accounts or store.active_task_count() > 0:
                    raise HTTPException(
                        409,
                        "Cannot restore while generation tasks or account operations are active",
                    )
                ACCOUNT_POOL.restore_paused = True
                paused = True
            try:
                payload, encrypted = _parse_uploaded_backup(raw, password)
            except BackupPasswordRequiredError as exc:
                raise HTTPException(400, str(exc)) from None
            except (BackupPasswordError, BackupValidationError) as exc:
                raise HTTPException(400, str(exc)) from None

            safety_zip, safety_payload = _snapshot_operational_backup()
            safety_name = save_safety_backup(CFG.data_dir, safety_zip)
            try:
                warnings = _apply_backup_payload(
                    payload,
                    allow_stop_tunnel=allow_stop_tunnel,
                )
            except Exception as exc:  # noqa: BLE001
                log.exception("[Backup] Restore failed, rolling back to %s: %s", safety_name, exc)
                _apply_backup_payload(
                    safety_payload,
                    allow_stop_tunnel=allow_stop_tunnel,
                    best_effort=True,
                )
                raise HTTPException(500, f"Restore failed and was rolled back: {exc}") from None

            all_warnings = list(payload.compatibility.get("warnings") or []) + warnings
            return {
                "ok": True,
                "encrypted": encrypted,
                "safety_backup": safety_name,
                "restored": payload.counts(),
                "compatibility": payload.compatibility,
                "warnings": all_warnings,
                "safety_backups": list_safety_backups(CFG.data_dir),
            }
        finally:
            if paused:
                with ACCOUNT_POOL.cond:
                    ACCOUNT_POOL.restore_paused = False
                    while ACCOUNT_POOL._wake_one_async_locked():
                        pass
                    ACCOUNT_POOL.cond.notify_all()
            _BACKUP_RESTORE_LOCK.release()

    return await asyncio.to_thread(_restore)


@app.get("/admin/backup/safety/{name}")
def admin_backup_download_safety(name: str, _=Depends(auth)):
    try:
        path = resolve_safety_backup_path(CFG.data_dir, name)
    except BackupValidationError as exc:
        raise HTTPException(400, str(exc)) from None
    if not os.path.isfile(path):
        raise HTTPException(404, "Safety backup not found")
    return FileResponse(
        path,
        media_type="application/zip",
        filename=os.path.basename(path),
        headers={"Cache-Control": "no-store"},
    )


# ------------------------- Admin: Tasks / Media -------------------------
@app.get("/admin/tasks")
def admin_tasks(
    limit: int = 50,
    offset: int = 0,
    q: str = "",
    status: str = "",
    kind: str = "",
    from_ts: float | None = None,
    to_ts: float | None = None,
    sort: str = "desc",
    _=Depends(auth),
):
    return store.query_tasks(
        limit=limit,
        offset=offset,
        q=q,
        status=status,
        kind=kind,
        from_ts=from_ts,
        to_ts=to_ts,
        sort_desc=(sort or "desc").strip().lower() != "asc",
    )


@app.delete("/admin/tasks/{tid}")
def del_task(tid: str, _=Depends(auth)):
    if not store.delete_task(tid):
        raise HTTPException(404, "Task not found")
    return {"deleted": True}


@app.post("/admin/tasks/clear")
def clear_tasks(payload: dict = Body(default={}), _=Depends(auth)):
    return {"removed": store.clear_tasks(int(payload.get("keep") or 0))}


@app.get("/admin/media")
def admin_media(_=Depends(auth)):
    d = CFG.media_dir
    items = []
    if os.path.isdir(d):
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if not os.path.isfile(p):
                continue
            ext = os.path.splitext(name)[1].lower()
            stat = os.stat(p)
            is_video = ext in VIDEO_FORMATS
            item = {"name": name, "url": media_url(name), "bytes": stat.st_size,
                    "mtime": int(stat.st_mtime), "kind": "video" if is_video else "image"}
            if is_video:
                from urllib.parse import quote
                item["thumbnail_url"] = f"/v1/media/{quote(name, safe='')}/thumbnail?v={source_version(stat)}"
            items.append(item)
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"media": items, "count": len(items)}


@app.post("/admin/media/delete")
def delete_media(payload: dict = Body(default={}), _=Depends(auth)):
    names = payload.get("names", [])
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list):
        raise HTTPException(400, "names must be an array of filenames")
    d = CFG.media_dir
    removed = 0
    errors = []
    for name in names:
        if not isinstance(name, str) or "/" in name or "\\" in name or ".." in name:
            errors.append(f"Invalid filename: {name}")
            continue
        p = os.path.join(d, name)
        if os.path.isfile(p):
            try:
                os.remove(p)
                _clear_media_thumbnail(name)
                removed += 1
            except OSError as e:
                errors.append(f"{name}: {str(e)}")
    return {"removed": removed, "errors": errors}


@app.delete("/admin/media/{name}")
def delete_single_media(name: str, _=Depends(auth)):
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(400, "Invalid filename")
    p = os.path.join(CFG.media_dir, name)
    if not os.path.isfile(p):
        raise HTTPException(404, "File not found")
    try:
        os.remove(p)
        _clear_media_thumbnail(name)
        return {"status": "ok", "deleted": name}
    except OSError as e:
        raise HTTPException(500, f"Delete failed: {e}")


# ------------------------- Frontend Pages -------------------------
def _admin_html() -> str:
    p = os.path.join(STATIC_DIR, "admin.html")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ("<!doctype html><meta charset=utf-8><body style='background:#0b0f19;"
                "color:#e6e8ee;font-family:system-ui;padding:40px'>"
                "<h2>muse2api</h2><p>Admin UI file admin.html is missing.</p>"
                "<p>Available API endpoints: <code>/v1/images/generations</code>, "
                "<code>/v1/videos</code></p></body>")


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(_admin_html(), headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"})


@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    return HTMLResponse(_admin_html(), headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"})


# ------------------------- Web-streamed Guided Login -------------------------
def _guided_login_html() -> str:
    p = os.path.join(STATIC_DIR, "guided_login.html")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return "<!doctype html><meta charset=utf-8><body>guided_login.html missing</body>"


@app.get("/admin/guided-login/capabilities")
def guided_login_capabilities(_=Depends(auth)):
    return guided_login_manager.get_capabilities(CFG.chromium)


@app.post("/admin/guided-login/start")
async def guided_login_start(
    payload: GuidedLoginStartRequest = Body(default_factory=GuidedLoginStartRequest),
    _=Depends(auth),
):
    label = str(payload.label or "").strip()
    account_id = str(payload.account_id or "").strip()
    existing = store.get_account(account_id) if account_id else None
    if account_id and not existing:
        raise HTTPException(400, f"Account not found: {account_id}")

    mode = payload.proxy_mode
    if mode is None:
        if payload.proxy is not None:
            mode = "proxy"
        elif existing and existing.get("proxy"):
            mode = "account"
        else:
            mode = "default"

    effective_proxy: dict | None = None
    should_save_proxy = False
    if mode == "account":
        if not (existing and existing.get("proxy")):
            raise HTTPException(400, "Selected account has no saved proxy")
        _assert_proxy_server_eligible(existing["proxy"].get("server"))
        effective_proxy = dict(existing["proxy"])
    elif mode == "proxy":
        if payload.proxy_pool_id:
            pool_entry = proxy_pool.get_entry(str(payload.proxy_pool_id))
            if not pool_entry:
                raise HTTPException(404, "Pool proxy not found")
            if not is_proxy_quality_eligible(pool_entry):
                raise HTTPException(400, "Selected pool proxy failed IP quality check or is disabled")
            resolved = proxy_pool.resolve_proxy_config(str(payload.proxy_pool_id))
            if not resolved:
                raise HTTPException(404, "Pool proxy not found")
            effective_proxy = resolved
            should_save_proxy = bool(payload.save_proxy)
        else:
            if payload.proxy is None:
                raise HTTPException(400, "Proxy URL is required")
            effective_proxy = payload.proxy.configuration(existing.get("proxy") if existing else None)
            _assert_proxy_server_eligible(effective_proxy.get("server"))
            should_save_proxy = bool(payload.save_proxy)

    max_per_proxy = proxy_pool.max_accounts_per_proxy
    if should_save_proxy and effective_proxy:
        with ACCOUNT_POOL.cond:
            prev_server = (existing.get("proxy") or {}).get("server") if existing else None
            if prev_server != effective_proxy.get("server"):
                cap_err = proxy_capacity_error(
                    store.accounts,
                    effective_proxy,
                    exclude_account_id=account_id or None,
                    limit=max_per_proxy,
                )
                if cap_err:
                    raise HTTPException(409, cap_err)

    async def _post_guided_login_verify(saved_aid: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(_probe_account_sync, saved_aid, False)

    try:
        return await guided_login_manager.start_session(
            store=store,
            label=label,
            account_id=account_id,
            timeout=payload.timeout,
            headless=payload.headless,
            configured_chromium=CFG.chromium,
            proxy=effective_proxy,
            save_proxy=should_save_proxy,
            on_saved=_post_guided_login_verify,
            max_accounts_per_proxy=max_per_proxy,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/admin/guided-login/status/{session_id}")
def guided_login_status(session_id: str, _=Depends(auth)):
    session = guided_login_manager.get_status(session_id)
    if session is None:
        raise HTTPException(404, "Guided login session not found")
    return session


@app.post("/admin/accounts/{aid}/open-browser")
async def open_account_browser(
    aid: str,
    payload: OpenAccountBrowserRequest = Body(default_factory=OpenAccountBrowserRequest),
    _=Depends(auth),
):
    """Open an interactive remote Chromium session pre-loaded with this account's cookies and proxy."""
    acc = store.get_account(aid)
    if not acc:
        raise HTTPException(404, "Account not found")
    start_url = str(payload.start_url or "").strip()
    if start_url and not start_url.startswith("https://"):
        raise HTTPException(400, "start_url must use https://")
    effective_proxy = dict(acc["proxy"]) if acc.get("proxy") else None
    try:
        return await guided_login_manager.start_session(
            store=store,
            label=str(acc.get("label") or "").strip() or aid,
            account_id=aid,
            timeout=payload.timeout,
            headless=True,
            configured_chromium=CFG.chromium,
            proxy=effective_proxy,
            save_proxy=False,
            start_url=start_url or "https://muse.ai/",
            mode="browse",
            initial_cookies=dict(acc.get("cookies") or {}),
            initial_cookies_exp=dict(acc.get("cookies_exp") or {}),
        )
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/admin/guided-login/sync/{session_id}")
async def guided_login_sync(session_id: str, close: bool = False, _=Depends(auth)):
    if guided_login_manager.get_status(session_id) is None:
        raise HTTPException(404, "Guided login session not found")
    return await guided_login_manager.sync_session_cookies(session_id, close_after=close)


@app.post("/admin/guided-login/cancel/{session_id}")
async def guided_login_cancel(session_id: str, _=Depends(auth)):
    cancelled = await guided_login_manager.cancel_session(session_id)
    if not cancelled:
        raise HTTPException(404, "Guided login session not found")
    return {"ok": True, "status": "cancelled"}


@app.get("/guided-login/{session_id}", response_class=HTMLResponse)
def guided_login_page(session_id: str, token: str = ""):
    if not guided_login_manager.verify_session_token(session_id, token):
        raise HTTPException(403, "Guided login link invalid or expired")
    return HTMLResponse(
        _guided_login_html(),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )


@app.websocket("/admin/guided-login/ws/{session_id}")
async def guided_login_ws(websocket: WebSocket, session_id: str):
    token = websocket.query_params.get("token", "")
    if not guided_login_manager.verify_session_token(session_id, token):
        await websocket.close(code=4403)
        return
    await websocket.accept()
    await guided_login_manager.attach_viewer(session_id, websocket)
    try:
        while True:
            msg = await websocket.receive_json()
            await guided_login_manager.handle_viewer_message(session_id, msg)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        guided_login_manager.detach_viewer(session_id, websocket)


# ------------------------- Batch Auto Import (email|pass|2fa) -------------------------
def _auto_import_http_test_sync(aid: str) -> dict[str, Any]:
    acc = store.get_account(aid)
    if not acc:
        return {"ok": False, "message": "Account not found"}
    if (acc.get("proxy") or {}).get("server"):
        try:
            res = test_account_proxy(aid, None, None)
            block_reason = str(res.get("block_reason") or "")
            if block_reason:
                store.mark(aid, False, str(res.get("message") or ""), block_reason=block_reason)
            return {
                "ok": bool(res.get("ok")),
                "proxy_reachable": res.get("proxy_reachable"),
                "exit_ip": res.get("exit_ip"),
                "session_ok": res.get("session_ok"),
                "workspace_status": res.get("workspace_status"),
                "block_reason": block_reason or None,
                "message": str(res.get("message") or ""),
            }
        except HTTPException as exc:
            return {"ok": False, "message": str(exc.detail)}
    with _account_operation(aid) as current:
        try:
            checked = engine.renew_session_http(
                current.get("cookies") or {},
                current.get("cookies_exp"),
                wake_vm=False,
                proxy=None,
            )
            store.mark(aid, True, "Session valid")
            return {
                "ok": True,
                "proxy_reachable": None,
                "session_ok": True,
                "workspace_status": checked.get("status"),
                "message": "Muse session valid (default network)",
            }
        except MuseAuthError as exc:
            reason = _mark_account_auth_error(aid, exc)
            return {"ok": False, "session_ok": False, "block_reason": reason, "message": str(exc)[:200]}
        except MuseSessionUnavailable as exc:
            _persist_session_cookies(aid, exc.cookies, exc.cookies_exp)
            try:
                engine.check_account_usability_http(
                    exc.cookies or current.get("cookies") or {},
                    exc.cookies_exp or current.get("cookies_exp"),
                    proxy=None,
                    session_status=exc.status,
                    timeout=8.0,
                )
            except MuseAuthError as block_exc:
                reason = _mark_account_auth_error(aid, block_exc)
                return {"ok": False, "session_ok": False, "block_reason": reason, "message": str(block_exc)[:200]}
            except Exception:
                pass
            return {"ok": False, "session_ok": False, "message": str(exc)[:200]}
        except (MuseProxyError, MuseGenerationError) as exc:
            return {"ok": False, "session_ok": False, "message": str(exc)[:200]}


async def _auto_import_http_test(aid: str) -> dict[str, Any]:
    return await asyncio.to_thread(_auto_import_http_test_sync, aid)


async def _auto_import_browser_test(aid: str) -> dict[str, Any]:
    try:
        res = await test_account(aid, None)
    except HTTPException as exc:
        return {"ok": False, "message": str(exc.detail)}
    if isinstance(res, JSONResponse):
        try:
            data = json.loads(bytes(res.body).decode("utf-8"))
        except Exception:  # noqa: BLE001
            data = {"ok": False, "message": "Failed to parse test response"}
    else:
        data = res if isinstance(res, dict) else {"ok": False, "message": "Unexpected test response format"}
    quota = data.get("quota") if isinstance(data.get("quota"), dict) else None
    return {
        "ok": bool(data.get("ok")),
        "block_reason": data.get("block_reason"),
        "message": str(data.get("message") or ""),
        "quota_found": bool(quota and quota.get("found")),
        "weekly_used_pct": quota.get("weekly_used_pct") if quota else None,
        "plan": quota.get("plan") if quota else None,
        "quota_error": data.get("quota_error"),
    }


def _read_import_lines(secret: SecretStr) -> str:
    raw = secret.get_secret_value()
    if len(raw) > 200000:
        raise HTTPException(413, "Payload too large, import in smaller batches")
    return raw


@app.post("/admin/auto-import/parse")
def auto_import_parse(payload: AutoImportParseRequest, _=Depends(auth)):
    raw = _read_import_lines(payload.lines)
    creds, errors = parse_import_lines(raw)
    existing_accounts = list(store.accounts)
    preview = []
    for c in creds:
        matched = find_existing_account_by_label(existing_accounts, c.email)
        preview.append({
            "line": c.line,
            "email": c.email,
            "has_2fa": c.has_2fa,
            "has_email_otp": c.has_email_otp,
            "proxy": public_proxy(c.proxy),
            "existing_id": matched["id"] if matched else None,
        })
        c.wipe()
    return {"count": len(preview), "items": preview, "errors": errors}


@app.post("/admin/auto-import/start")
async def auto_import_start(payload: AutoImportStartRequest, _=Depends(auth)):
    raw = _read_import_lines(payload.lines)
    creds, errors = parse_import_lines(raw)
    if errors:
        for c in creds:
            c.wipe()
        first = errors[0]
        raise HTTPException(400, f"Line {first['line']}: {first['error']}")
    if not creds:
        raise HTTPException(400, "No valid account lines found")
    try:
        return await auto_import_manager.start_job(
            creds=creds,
            store=store,
            proxy_pool=proxy_pool,
            guided_manager=guided_login_manager,
            http_test_fn=_auto_import_http_test,
            browser_test_fn=_auto_import_browser_test,
            configured_chromium=CFG.chromium,
            upsert_by_label=payload.upsert_by_label,
            save_credentials=payload.save_credentials,
            proxy_mode=payload.proxy_mode,
            allow_proxy_sharing=payload.allow_proxy_sharing,
            run_http_test=payload.run_http_test,
            run_browser_test=payload.run_browser_test,
            timeout=payload.timeout,
            concurrency=payload.concurrency,
        )
    except RuntimeError as exc:
        for c in creds:
            c.wipe()
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        for c in creds:
            c.wipe()
        raise HTTPException(400, str(exc)) from None


@app.get("/admin/auto-import/latest")
def auto_import_latest(_=Depends(auth)):
    return {"job": auto_import_manager.get_latest_job()}


@app.get("/admin/auto-import/status/{job_id}")
def auto_import_status(job_id: str, _=Depends(auth)):
    job = auto_import_manager.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Auto-import job not found")
    return job


@app.get("/admin/auto-import/screenshot/{job_id}/{index}")
def auto_import_screenshot(job_id: str, index: int, _=Depends(auth)):
    path = auto_import_manager.get_screenshot_path(job_id, index, CFG.data_dir)
    if not path:
        raise HTTPException(404, "Error screenshot not found")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/admin/auto-import/resume/{job_id}")
def auto_import_resume(job_id: str, index: int | None = None, _=Depends(auth)):
    job = auto_import_manager.resume_current(job_id, row_index=index)
    if job is None:
        raise HTTPException(404, "No running job to resume")
    return job


@app.post("/admin/auto-import/skip/{job_id}")
async def auto_import_skip(job_id: str, index: int | None = None, _=Depends(auth)):
    job = await auto_import_manager.skip_current(job_id, guided_login_manager, row_index=index)
    if job is None:
        raise HTTPException(404, "No active account row to skip")
    return job


@app.post("/admin/auto-import/cancel/{job_id}")
async def auto_import_cancel(job_id: str, _=Depends(auth)):
    job = await auto_import_manager.cancel_job(job_id, guided_login_manager)
    if job is None:
        raise HTTPException(404, "Auto-import job not found")
    return job



# ------------------------- Account Keep-Alive & Silent Renewal -------------------------
KEEPALIVE_LOCK = asyncio.Lock()
_AUTO_RELOGIN_LAST_TRY: dict[str, float] = {}
_AUTO_RELOGIN_COOLDOWN_SEC = 6 * 3600
_AUTO_RELOGIN_BATCH_SIZE = 5
_AUTO_RELOGIN_BATCH_DELAY_SEC = 2.0
_AUTO_RELOGIN_CHAIN_TASK: asyncio.Task | None = None


async def _trigger_auto_relogin_batch(now_ts: int | None = None) -> dict[str, Any] | None:
    if auto_import_manager._active_job() is not None:
        return None
    now_val = int(time.time() if now_ts is None else now_ts)
    expired_creds = [
        c for c in _build_relogin_creds(only_expired=True, now_ts=now_val)
        if (now_val - _AUTO_RELOGIN_LAST_TRY.get(c.account_id, 0.0)) >= _auto_relogin_cooldown_sec()
    ][:_auto_relogin_batch_size()]
    if not expired_creds:
        return None
    try:
        job = await auto_import_manager.start_job(
            creds=expired_creds,
            store=store,
            proxy_pool=proxy_pool,
            guided_manager=guided_login_manager,
            http_test_fn=_auto_import_http_test,
            browser_test_fn=_auto_import_browser_test,
            configured_chromium=CFG.chromium,
            upsert_by_label=True,
            save_credentials=True,
            proxy_mode=_relogin_proxy_mode(),
            allow_proxy_sharing=True,
            run_http_test=True,
            run_browser_test=False,
            timeout=180,
            concurrency=_auto_relogin_concurrency(),
        )
        for c in expired_creds:
            _AUTO_RELOGIN_LAST_TRY[c.account_id] = float(now_val)
        log.info("[Auto Re-login] Triggered background re-login for %d expired account(s)", len(expired_creds))
        return job
    except Exception as relogin_exc:  # noqa: BLE001
        for c in expired_creds:
            c.wipe()
        log.warning("[Auto Re-login] Skipped background re-login: %s", relogin_exc)
        return None


async def _chain_auto_relogin_batches(first_job_id: str) -> None:
    global _AUTO_RELOGIN_CHAIN_TASK
    job_id = first_job_id
    try:
        while job_id:
            final = await auto_import_manager.wait_job(job_id)
            if not isinstance(final, dict) or final.get("status") != "finished":
                break
            if _AUTO_RELOGIN_BATCH_DELAY_SEC > 0:
                await asyncio.sleep(_AUTO_RELOGIN_BATCH_DELAY_SEC)
            next_job = await _trigger_auto_relogin_batch()
            if not isinstance(next_job, dict) or not next_job.get("job_id"):
                break
            job_id = str(next_job["job_id"])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("[Auto Re-login] Batch chain stopped: %s", exc)
    finally:
        if _AUTO_RELOGIN_CHAIN_TASK is asyncio.current_task():
            _AUTO_RELOGIN_CHAIN_TASK = None
KEEPALIVE_STATE = {
    "running": False,
    "last_run": None,
    "last_result": None,
    "next_run": None,
}


def _probe_account_sync(aid: str, check_quota: bool = False) -> dict:
    """Verify the upstream session through this account's saved route."""
    try:
        with _account_operation(aid) as acc:
            if not acc.get("cookies"):
                return {"ok": False, "id": aid, "label": acc.get("label", aid), "error": "Account has no valid cookies"}
            res = engine.renew_session_http(acc["cookies"], acc.get("cookies_exp"), wake_vm=True,
                                            **({"proxy": _account_proxy(acc)} if _account_proxy(acc) else {}))
            store.update_account(
                aid,
                cookies=res["cookies"],
                cookies_exp=res["cookies_exp"],
                ok=True if res.get("ok") else False,
                synced_at=int(time.time()),
            )
            vm_state = res.get("vm_state") or "RUNNING"
            store.touch_keepalive(
                aid, True,
                _format_keepalive_note(vm_state, bool(res.get("one_tap_renewed")), auto=True),
            )
            quota = acc.get("quota")
            now_ts = int(time.time())
            need_http_quota = bool(
                check_quota
                or (
                    res.get("vm_id")
                    and (
                        not isinstance(quota, dict)
                        or not quota.get("found")
                        or not quota.get("weekly_reset_at")
                        or (now_ts - int(quota.get("checked_at") or 0)) >= 1800
                        or int(quota.get("weekly_reset_at") or 0) <= now_ts
                    )
                )
            )
            if need_http_quota:
                try:
                    quota = _fetch_account_quota_http(
                        aid, res["cookies"], res["cookies_exp"],
                        proxy=_account_proxy(acc), timeout=8.0,
                    )
                except Exception as qe:  # noqa: BLE001
                    log.debug("Skipped HTTP silent quota refresh for account %s: %s", aid, qe)
                    if check_quota and GEN_LOCK.acquire(blocking=False):
                        try:
                            engine.start()
                            quota = engine.quota(res["cookies"], res["cookies_exp"],
                                                 account_id=aid)
                            if not quota.get("found"):
                                raise MuseGenerationError("Could not read quota from Muse, kept previous cache")
                            quota["checked_at"] = int(time.time())
                            store.update_account(aid, quota=quota)
                        except Exception as bqe:  # noqa: BLE001
                            log.warning("Failed to read quota for account %s: %s", aid, bqe)
                        finally:
                            GEN_LOCK.release()
            updated = store.get_account(aid) or {}
            updated_exp = updated.get("cookies_exp") or {}
            return {
                "ok": True,
                "id": aid,
                "label": acc.get("label", aid),
                "vm_id": res.get("vm_id"),
                "vm_state": vm_state,
                "wake_ok": res.get("wake_ok"),
                "one_tap_renewed": bool(res.get("one_tap_renewed")),
                "expires_at": updated.get("expires_at"),
                "sess_expires_at": updated_exp.get("hatch_sess"),
                "onetap_expires_at": updated_exp.get("__Host-hatch_one_tap"),
                "quota": quota,
            }
    except HTTPException as exc:
        return {"ok": False, "id": aid, "busy": exc.status_code == 409, "error": str(exc.detail)}
    except MuseAuthError as exc:
        reason = _mark_account_auth_error(aid, exc, prefix="Keep-alive auth failed: ", keepalive=True)
        return {"ok": False, "id": aid, "block_reason": reason, "error": str(exc)}
    except MuseSessionUnavailable as exc:
        _persist_session_cookies(aid, exc.cookies, exc.cookies_exp)
        cur_acc = store.get_account(aid) or {}
        try:
            engine.check_account_usability_http(
                exc.cookies or cur_acc.get("cookies") or {},
                exc.cookies_exp or cur_acc.get("cookies_exp"),
                proxy=_account_proxy(cur_acc),
                session_status=exc.status,
                timeout=8.0,
            )
        except MuseAuthError as block_exc:
            reason = _mark_account_auth_error(aid, block_exc, prefix="Keep-alive auth failed: ", keepalive=True)
            return {"ok": False, "id": aid, "block_reason": reason, "error": str(block_exc), "cookies_rotated": exc.rotated}
        except Exception:
            pass
        store.touch_keepalive(aid, None, f"Keep-alive unconfirmed (status kept): {str(exc)[:200]}")
        return {"ok": False, "id": aid, "error": str(exc), "cookies_rotated": exc.rotated}
    except Exception as exc:
        store.touch_keepalive(aid, None, f"Keep-alive unconfirmed (status kept): {str(exc)[:200]}")
        return {"ok": False, "id": aid, "error": str(exc)}


async def run_keepalive_all(force: bool = False) -> dict:
    """Run account keep-alive: force=True refreshes all enabled accounts; otherwise refreshes expiring/unprobed accounts and keeps VMs warm."""
    async with KEEPALIVE_LOCK:
        now = int(time.time())
        KEEPALIVE_STATE["running"] = True
        KEEPALIVE_STATE["last_run"] = now
        results = []
        skipped = []

        try:
            include_disabled = getattr(CFG, "keepalive_disabled_accounts", False)
            if hasattr(store, "keepalive_scan"):
                to_probe, quota_probe_candidates, skipped, skipped_count = store.keepalive_scan(
                    now=now,
                    include_disabled=include_disabled,
                    force=force,
                    hard_skip_reasons=_HARD_KEEPALIVE_SKIP_REASONS,
                    skipped_preview_limit=200,
                )
            else:
                accounts = [a for a in store.list_accounts() if include_disabled or a.get("enabled", True)]
                to_probe = []
                quota_probe_candidates = []
                skipped = []
                for a in accounts:
                    aid = a["id"]
                    label = a.get("label", aid)
                    exp_at = a.get("expires_at")
                    last_ka = a.get("last_keepalive") or 0
                    block_reason = str(a.get("block_reason") or "")
                    if not force and a.get("ok") is False and block_reason in _HARD_KEEPALIVE_SKIP_REASONS:
                        skipped.append({"id": aid, "label": label, "reason": f"Account blocked ({block_reason}), manual check required"})
                        continue
                    needs_run = (
                        force
                        or not last_ka
                        or bool(a.get("one_tap_due"))
                        or ((now - last_ka) > 6 * 3600 and (
                            not exp_at or exp_at - now < 36 * 3600 or a.get("ok") is not True
                        ))
                    )
                    if not needs_run:
                        if (
                            a.get("enabled", True)
                            and a.get("ok") is True
                            and (a.get("video_cooldown_left") or 0) > 0
                            and store._is_weekly_cooldown_reason(a.get("video_cooldown_reason") or "")
                        ):
                            q = a.get("quota")
                            checked_at = float(q.get("checked_at") or 0) if isinstance(q, dict) else 0.0
                            quota_probe_candidates.append((checked_at, aid))
                        skipped.append({"id": aid, "label": label, "reason": "Session valid and recently kept alive"})
                        continue
                    to_probe.append((aid, label))
                skipped_count = len(skipped)
            for aid, label in to_probe:
                log.info("[Keep-Alive] Running silent renewal and VM wake for account %s (%s)...", label, aid)
                res = await asyncio.to_thread(_probe_account_sync, aid, False)
                results.append(res)
                log.info("[Keep-Alive] Account %s result: ok=%s expires_at=%s", label, res.get("ok"), res.get("expires_at"))
                await asyncio.sleep(0.5)

            # Rotate probes oldest-checked/tried first so >8 weekly-cooling accounts never starve.
            if quota_probe_candidates:
                with _QUOTA_REFRESH_LOCK:
                    last_tries = {aid: _QUOTA_REFRESH_LAST_TRY.get(aid, 0.0) for _, aid in quota_probe_candidates}
                quota_probe_candidates.sort(key=lambda item: max(item[0], last_tries.get(item[1], 0.0)))
                for _, aid in quota_probe_candidates:
                    _schedule_quota_refresh(aid, min_interval=3600.0)

            # Auto re-login expired accounts in sequential batches of 5 (next batch starts once the current 5 finish, 6h cooldown per account).
            global _AUTO_RELOGIN_CHAIN_TASK
            if not force and (_AUTO_RELOGIN_CHAIN_TASK is None or _AUTO_RELOGIN_CHAIN_TASK.done()):
                first_job = await _trigger_auto_relogin_batch(now_ts=now)
                if isinstance(first_job, dict) and first_job.get("job_id"):
                    _AUTO_RELOGIN_CHAIN_TASK = asyncio.create_task(
                        _chain_auto_relogin_batches(str(first_job["job_id"]))
                    )

            finished_at = int(time.time())
            summary = {
                "checked_at": finished_at,
                "refreshed_count": len(results),
                "refreshed": results,
                "skipped_count": skipped_count,
                "skipped": skipped,
            }
            KEEPALIVE_STATE["last_run"] = finished_at
            KEEPALIVE_STATE["last_result"] = summary
            KEEPALIVE_STATE["next_run"] = finished_at + _keepalive_interval_sec()
            return summary
        finally:
            KEEPALIVE_STATE["running"] = False


def _warmup_browser_sync():
    """Silently warm up the browser and first available account's WebSocket tunnel so the first request after restart responds quickly."""
    if getattr(CFG, "transport", "auto") != "browser":
        return
    if getattr(engine, "current_acc_id", None) and engine.page is not None:
        return
    if not GEN_LOCK.acquire(blocking=False):
        return
    acc = None
    try:
        acc = ACCOUNT_POOL.acquire(rotate=False, timeout=0.1, record_use=False)
        log.info("[Browser Warmup] Warming standby tab for account %s (%s)...", acc.get("label"), acc["id"])
        _bind_account_proxy(acc)
        refreshed = _renew_and_persist(acc["id"], wake_vm=True, force=False) or acc
        engine.start()
        engine.ensure_page(refreshed["cookies"], refreshed.get("cookies_exp"), account_id=acc["id"])
        log.info("[Browser Warmup] Account %s (%s) standby tab and WebSocket ready", acc.get("label"), acc["id"])
    except Exception as exc:  # noqa: BLE001
        log.warning("[Browser Warmup] Error: %s", exc)
    finally:
        # Warmup runs in a worker thread; do not retain its account reservation or page.
        engine.close_current_page()
        _clear_account_proxy()
        if acc:
            ACCOUNT_POOL.release(acc["id"])
        GEN_LOCK.release()


# Temporary relay lifetime (15 minutes) when save_media is disabled:
# keeps generated files briefly so clients, video Range players, and bots can fetch them before pruning.
_EPHEMERAL_MEDIA_TTL = 900


def _prune_media_dir_sync(cutoff: float) -> int:
    removed = 0
    if not os.path.isdir(CFG.media_dir):
        return 0
    for name in os.listdir(CFG.media_dir):
        if name.startswith("."):
            continue
        p = os.path.join(CFG.media_dir, name)
        try:
            if os.path.isfile(p) and os.stat(p).st_mtime < cutoff:
                os.remove(p)
                _clear_media_thumbnail(name)
                removed += 1
        except OSError:
            pass
    return removed


def _cleanup_ephemeral_media_sync() -> int:
    if getattr(CFG, "save_media", True):
        return 0
    removed = _prune_media_dir_sync(time.time() - _EPHEMERAL_MEDIA_TTL)
    if removed:
        log.info("[Ephemeral Media Cleanup] Removed %d temporary relay media item(s)", removed)
    return removed


async def _media_cleanup_loop():
    """Sweep expired temporary relay media every 60s while save_media is disabled."""
    while True:
        await asyncio.sleep(60)
        if getattr(CFG, "save_media", True):
            continue
        try:
            await asyncio.to_thread(_cleanup_ephemeral_media_sync)
        except Exception as exc:  # noqa: BLE001
            log.warning("[Ephemeral Media Cleanup] Error: %s", exc)


def _cleanup_storage_sync() -> dict:
    """Periodically prune leftover temporary download directories and expired media per MUSE2API_SAVE_MEDIA / MUSE2API_MEDIA_RETENTION_DAYS."""
    now = time.time()
    removed_temp = 0
    removed_media = 0
    dl_ttl = getattr(CFG, "download_temp_ttl", 7200) or 7200
    if os.path.isdir(CFG.download_dir):
        for name in os.listdir(CFG.download_dir):
            p = os.path.join(CFG.download_dir, name)
            try:
                if now - os.stat(p).st_mtime > dl_ttl:
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        os.remove(p)
                    removed_temp += 1
            except OSError:
                pass
    save_media = getattr(CFG, "save_media", True)
    retention_days = getattr(CFG, "media_retention_days", 0) or 0
    if not save_media:
        removed_media += _prune_media_dir_sync(now - _EPHEMERAL_MEDIA_TTL)
    elif retention_days > 0:
        removed_media += _prune_media_dir_sync(now - retention_days * 86400)
    if os.path.isdir(CFG.data_dir):
        for name in os.listdir(CFG.data_dir):
            if name.startswith("tmp") and len(name) >= 9:
                p = os.path.join(CFG.data_dir, name)
                try:
                    if os.path.isfile(p) and (now - os.stat(p).st_mtime) > 3600:
                        os.remove(p)
                        removed_temp += 1
                except OSError:
                    pass
    # Clean orphan thumbnails whose source media file was already deleted.
    thumb_dir = os.path.join(CFG.data_dir, "thumbnails")
    if os.path.isdir(thumb_dir) and os.path.isdir(CFG.media_dir):
        live_hashes = {hashlib.sha256(n.encode("utf-8")).hexdigest() for n in os.listdir(CFG.media_dir)}
        for tname in os.listdir(thumb_dir):
            prefix = tname.split("-", 1)[0]
            if len(prefix) == 64 and prefix not in live_hashes:
                try:
                    os.remove(os.path.join(thumb_dir, tname))
                    removed_temp += 1
                except OSError:
                    pass
    if removed_temp or removed_media:
        log.info("[Storage Cleanup] Removed %d temp download dir(s) and %d expired media item(s)", removed_temp, removed_media)
    store.flush(checkpoint=True)
    warm_pool_count()
    _trim_memory(force=True)
    return {"removed_temp": removed_temp, "removed_media": removed_media}


_PROXY_SWEEP_WAKE: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None


def _wake_proxy_sweep_loop() -> None:
    pair = _PROXY_SWEEP_WAKE
    if pair is None:
        return
    loop, ev = pair
    if not loop.is_closed():
        loop.call_soon_threadsafe(ev.set)


def _sweep_proxies_sync() -> None:
    if not proxy_pool.entries:
        return
    probe_cookies = _pick_access_probe_cookies()
    proxy_pool.test_all(
        only_enabled=True,
        auto_disable_bad=True,
        access_probe_cookies=probe_cookies,
    )
    recovered = proxy_pool.recover_auto_disabled(
        access_probe_cookies=probe_cookies,
    )
    for pe in recovered:
        _clear_proxy_region_strikes(pe.get("server"))
    _reconcile_all_disabled_proxies()
    _restore_proxy_auto_disabled_accounts()


async def _proxy_sweep_loop():
    """Periodically check enabled proxies and recover transiently auto-disabled ones."""
    global _PROXY_SWEEP_WAKE
    ev = asyncio.Event()
    _PROXY_SWEEP_WAKE = (asyncio.get_running_loop(), ev)
    last_run = time.monotonic()
    log.info("[Proxy Pool] Periodic health & recovery sweep started (interval: %dm)", proxy_pool.sweep_interval_minutes)
    try:
        await asyncio.to_thread(_restore_proxy_auto_disabled_accounts)
    except Exception as e:  # noqa: BLE001
        log.warning("Startup proxy account restore error: %s", e)
    while True:
        ev.clear()
        interval_sec = max(60, proxy_pool.sweep_interval_minutes * 60)
        wait_sec = max(0.0, (last_run + interval_sec) - time.monotonic())
        if wait_sec > 0:
            try:
                await asyncio.wait_for(ev.wait(), timeout=wait_sec)
                continue
            except asyncio.TimeoutError:
                pass
        last_run = time.monotonic()
        try:
            await asyncio.to_thread(_sweep_proxies_sync)
        except Exception as e:  # noqa: BLE001
            log.warning("Periodic proxy IP quality sweep error: %s", e)


async def _keepalive_loop():
    """Background daemon polling account health on the live configured interval (48h VM keep-alive + 30d One-Tap renewal)."""
    global _KEEPALIVE_WAKE_LOOP, _KEEPALIVE_WAKE_EVENT
    _KEEPALIVE_WAKE_LOOP = asyncio.get_running_loop()
    _KEEPALIVE_WAKE_EVENT = asyncio.Event()
    log.info(
        "[Keep-Alive Daemon] Started, interval: %dm (One-Tap 30d/90d silent renewal enabled)",
        int(_keepalive_interval_sec() // 60),
    )
    await asyncio.sleep(1)
    try:
        await asyncio.to_thread(_cleanup_storage_sync)
    except Exception:
        pass
    try:
        await asyncio.to_thread(_check_update_sync, True)
    except Exception:
        pass
    try:
        await asyncio.to_thread(_warmup_browser_sync)
    except Exception as e:  # noqa: BLE001
        log.warning("[Browser Warmup] Exception: %s", e)
    tick = 0
    while True:
        tick += 1
        if tick % 4 == 0:
            try:
                await asyncio.to_thread(_cleanup_storage_sync)
            except Exception:
                pass
        try:
            await asyncio.to_thread(_check_update_sync, True)
        except Exception:
            pass
        try:
            await run_keepalive_all(force=False)
        except Exception as e:  # noqa: BLE001
            log.error("[Keep-Alive Daemon] Poll error: %s", e)
        loop_done_ts = time.time()
        while True:
            _KEEPALIVE_WAKE_EVENT.clear()
            interval_sec = _keepalive_interval_sec()
            base_ts = max(float(KEEPALIVE_STATE.get("last_run") or 0), loop_done_ts)
            target_ts = int(base_ts) + interval_sec
            KEEPALIVE_STATE["next_run"] = target_ts
            remaining = target_ts - time.time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(_KEEPALIVE_WAKE_EVENT.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                break


@app.post("/admin/accounts/keepalive")
async def trigger_keepalive_all(force: bool = True, _=Depends(auth)):
    """Manually trigger keep-alive renewal across all accounts."""
    if KEEPALIVE_STATE["running"]:
        return {"status": "busy", "message": "Keep-alive is already running"}
    return await run_keepalive_all(force=force)


@app.post("/admin/accounts/{aid}/keepalive")
async def trigger_keepalive_single(aid: str, _=Depends(auth)):
    """Manually trigger keep-alive renewal for a single account."""
    return await asyncio.to_thread(_probe_account_sync, aid, False)


@app.get("/admin/keepalive/status")
def get_keepalive_status(_=Depends(auth)):
    """Return keep-alive daemon state."""
    return KEEPALIVE_STATE


# ------------------------- Live Update Check & One-Click Upgrade -------------------------
REPO_SLUG = os.environ.get("MUSE2API_REPOSITORY", "HadesDev99/muse2api")
if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", REPO_SLUG):
    raise ValueError("Invalid MUSE2API_REPOSITORY")
REPO_REF = os.environ.get("MUSE2API_REPO_REF", "main")
REPO_URL = f"https://github.com/{REPO_SLUG}"
MANAGED_DEPLOYMENT = os.environ.get("MUSE2API_MANAGED_DEPLOYMENT", "0") == "1"
TRACKED_REPO_PATHS = [
    "app.py", "src", "docs", "skills", "web", "rust-worker", "desktop", "deploy", "tools",
    "pyproject.toml", "README.md", "CONTRIBUTING.md", "SECURITY.md", "version.json",
    "requirements.txt", "Dockerfile", "docker-compose.yml", ".env.example",
    ".gitignore", "LICENSE",
]
_UPDATE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _read_env_key(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    path = os.path.join(CFG.base_dir, ".env")
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f.read().splitlines():
                s = ln.strip()
                if s.startswith(key + "="):
                    return s.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def _read_local_version() -> dict:
    p = os.path.join(BASE_DIR, "version.json")
    try:
        with open(p, encoding="utf-8") as f:
            obj = json.load(f)
            if isinstance(obj, dict):
                return obj
    except Exception:
        pass
    return {"version": "1.5.0", "highlights": []}


def _installed_sha_file() -> str:
    return os.path.join(CFG.data_dir, ".installed_sha")


def _git(args: list[str], timeout: int = 30):
    import subprocess
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", "-c", f"safe.directory={BASE_DIR}", *args],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def _ensure_git_repo(token: str = ""):
    """Ensure BASE_DIR is initialized as a Git repo tracking HadesDev99/muse2api."""
    git_dir = os.path.join(BASE_DIR, ".git")
    remote_url = f"https://x-access-token:{token}@github.com/{REPO_SLUG}.git" if token else f"{REPO_URL}.git"
    if not os.path.isdir(git_dir):
        _git(["init", "-b", "main"])
        _git(["remote", "add", "origin", remote_url])
    else:
        _git(["remote", "set-url", "origin", remote_url])
    _git(["config", "user.name", "HadesDev99"])
    _git(["config", "user.email", "HadesDev99@users.noreply.github.com"])


def _check_update_sync(force: bool = False, _auto_upgrade: bool = False) -> dict:
    """A check is read-only. Report installed files and remote state separately."""
    now = time.time()
    if not force and _UPDATE_CACHE["data"] and now - _UPDATE_CACHE["ts"] < 90:
        return _UPDATE_CACHE["data"]
    import requests
    from urllib.parse import quote
    local = _read_local_version()
    local_version = str(local.get("version") or "unknown")
    local_sha = os.environ.get("MUSE2API_BUILD_SHA", "").strip()
    has_git = os.path.exists(os.path.join(BASE_DIR, ".git"))
    if not local_sha and has_git:
        result = _git(["rev-parse", "HEAD"])
        if result.returncode == 0:
            local_sha = result.stdout.strip()
    if not local_sha and os.path.isfile(_installed_sha_file()):
        with open(_installed_sha_file()) as f:
            local_sha = f.read().strip()
    local_sha = local_sha[:7]
    local_dirty = False
    if has_git:
        changed = _git(["status", "--porcelain", "--", *TRACKED_REPO_PATHS])
        local_dirty = changed.returncode == 0 and bool(changed.stdout.strip())
    remote_version, remote_sha, remote_commit, remote_msg, remote_time = "", "", "", "", ""
    commits, highlights, highlights_en, highlights_vi, errors = [], [], [], [], []
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "muse2api-updater"}
    token = _read_env_key("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.get(
            f"https://api.github.com/repos/{REPO_SLUG}/commits",
            params={"sha": REPO_REF, "per_page": 5}, headers=headers, timeout=6)
        response.raise_for_status()
        raw_commits = response.json()
        remote_commit = raw_commits[0]["sha"] if raw_commits else ""
        for commit in raw_commits:
            info = commit.get("commit") or {}
            commits.append({"sha": commit["sha"][:7], "message": info.get("message", "").split("\n")[0],
                            "date": (info.get("committer") or {}).get("date", ""),
                            "url": commit.get("html_url") or REPO_URL})
        if commits:
            remote_sha, remote_msg, remote_time = (commits[0][k] for k in ("sha", "message", "date"))
    except Exception:
        errors.append("Failed to fetch remote commits")
    # Pin release notes and version to the same commit as the reported remote SHA.
    try:
        response = requests.get(
            f"https://raw.githubusercontent.com/{REPO_SLUG}/{quote(remote_commit or REPO_REF, safe='')}/version.json",
            timeout=6)
        response.raise_for_status()
        remote = response.json()
        remote_version = str(remote.get("version") or "")
        highlights = list(remote.get("highlights") or [])
        highlights_en = list(remote.get("highlights_en") or [])
        highlights_vi = list(remote.get("highlights_vi") or [])
    except Exception:
        errors.append("Failed to fetch remote version")
    verified = bool(local_sha and remote_sha and remote_version)
    local_ver_t = tuple(int(x) for x in re.findall(r"\d+", local_version))
    remote_ver_t = tuple(int(x) for x in re.findall(r"\d+", remote_version))
    if local_ver_t and remote_ver_t and local_ver_t != remote_ver_t:
        has_update = remote_ver_t > local_ver_t
    else:
        has_update = bool((local_sha and remote_sha and local_sha != remote_sha) or
                          (remote_version and local_version != remote_version))
    data = {"repo_url": REPO_URL, "repo_ref": REPO_REF, "has_git": has_git,
            "local_version": local_version, "local_sha": local_sha,
            "remote_version": remote_version, "remote_sha": remote_sha, "remote_commit": remote_commit,
            "remote_msg": remote_msg, "remote_time": remote_time,
            "has_update": has_update, "up_to_date": (not has_update and not local_dirty) if verified else None,
            "local_dirty": local_dirty,
            "check_error": "; ".join(errors), "managed_deployment": MANAGED_DEPLOYMENT,
            "highlights": highlights, "highlights_en": highlights_en, "highlights_vi": highlights_vi,
            "recent_commits": commits, "checked_at": int(now)}
    _UPDATE_CACHE.update(ts=now, data=data)
    return data


def _upgrade_preflight_status() -> dict[str, Any]:
    """Check whether any background generation, auto-import, or browser/VPN session is active."""
    active_tasks = store.active_task_count()
    gen_locked = bool(GEN_LOCK.locked())
    auto_import_active = auto_import_manager._active_job() is not None
    browser_sessions = guided_login_manager.active_session_count()
    reasons: list[str] = []
    if gen_locked or active_tasks > 0:
        reasons.append(f"{max(active_tasks, 1)} generation task(s)")
    if auto_import_active:
        reasons.append("auto-import / re-login job")
    if browser_sessions > 0:
        reasons.append(f"{browser_sessions} browser/VPN session(s)")
    busy_reason = (
        f"Tasks are still running ({', '.join(reasons)}), wait before updating"
        if reasons
        else ""
    )
    return {
        "ok": True,
        "can_upgrade": len(reasons) == 0,
        "busy_reason": busy_reason,
        "active_tasks": active_tasks,
        "gen_locked": gen_locked,
        "auto_import_running": auto_import_active,
        "browser_sessions": browser_sessions,
    }


def _upgrade_from_github_sync() -> dict:
    """Explicit upgrades pin one verified remote commit and preserve deployment data."""
    if MANAGED_DEPLOYMENT:
        raise HTTPException(409, "Managed image deployment, rebuild container to update")
    preflight = _upgrade_preflight_status()
    if not preflight["can_upgrade"]:
        raise HTTPException(409, preflight["busy_reason"])
    import requests
    import tarfile
    target = _check_update_sync(force=True, _auto_upgrade=False).get("remote_commit", "")
    if not re.fullmatch(r"[0-9a-f]{40}", target):
        raise HTTPException(502, "Could not verify remote commit, update aborted")
    upgraded_via = ""
    try:
        _ensure_git_repo(_read_env_key("GITHUB_TOKEN"))
        for command in (["fetch", "origin", REPO_REF],
                        ["checkout", "-f", target, "--", "."],
                        ["reset", "--mixed", target]):
            result = _git(command, timeout=45)
            result.check_returncode()
        upgraded_via = "git"
    except Exception as exc:
        log.warning("Git update incomplete, falling back to pinned commit archive (%s)", type(exc).__name__)
    if not upgraded_via:
        response = requests.get(f"https://codeload.github.com/{REPO_SLUG}/tar.gz/{target}", timeout=60)
        if response.status_code != 200:
            raise HTTPException(502, f"Failed to download update package (HTTP {response.status_code})")
        with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as archive:
            for member in archive.getmembers():
                parts = member.name.split("/", 1)
                if len(parts) < 2 or not parts[1]:
                    continue
                rel = parts[1].replace("\\", "/")
                if rel.startswith("/") or ".." in rel.split("/") or rel == ".env" or rel.startswith("data/") or rel.startswith(".git/"):
                    continue
                path = os.path.join(BASE_DIR, rel)
                if member.isdir():
                    os.makedirs(path, exist_ok=True)
                elif member.isfile():
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with archive.extractfile(member) as source, open(path, "wb") as out:
                        out.write(source.read())
        upgraded_via = "tarball"
    # Record what was installed, never a newer remote HEAD observed after the download.
    with open(_installed_sha_file(), "w") as f:
        f.write(target)
    _UPDATE_CACHE["ts"] = 0.0
    status = _check_update_sync(force=True, _auto_upgrade=False)
    status["local_sha"] = target[:7]
    status["has_update"] = bool(status.get("remote_sha") and status["remote_sha"] != target[:7])
    status["up_to_date"] = not status["has_update"] if status.get("remote_sha") else None
    return {"ok": True, "via": upgraded_via, "installed_sha": target,
            "message": f"Installed version {_read_local_version().get('version')} ({target[:7]})", "status": status}


@app.get("/admin/update/check")
@app.get("/admin/repo/status")
async def admin_check_update(force: bool = False, _=Depends(auth)):
    """Check GitHub repository for newer releases."""
    return await asyncio.to_thread(_check_update_sync, force)


@app.get("/admin/update/preflight")
def admin_upgrade_preflight(_=Depends(auth)):
    """Report active tasks or background browser/import sessions that should finish before upgrading."""
    return _upgrade_preflight_status()


@app.post("/admin/update/upgrade")
@app.post("/admin/repo/pull")
async def admin_upgrade_now(payload: dict = Body(default={}), _=Depends(auth)):
    """Pull latest release from GitHub and trigger a graceful restart."""
    res = await asyncio.to_thread(_upgrade_from_github_sync)
    restart = payload.get("restart", True) if isinstance(payload, dict) else True
    if restart:
        def _delayed_restart():
            time.sleep(0.5)
            try:
                guided_login_manager.shutdown_all_sync()
            except Exception:
                pass
            try:
                tunnel_mgr.stop_all()
            except Exception:
                pass
            try:
                rust_bridge.stop()
            except Exception:
                pass
            try:
                store.flush(checkpoint=True)
            except Exception:
                pass
            try:
                proxy_pool.stop_all()
            except Exception:
                pass
            try:
                engine.stop()
            except Exception:
                pass
            os._exit(0)
        threading.Thread(target=_delayed_restart, daemon=True).start()
    return res


@app.post("/admin/repo/push")
async def admin_repo_push(payload: dict = Body(default={}), _=Depends(auth)):
    """Maintainer helper: push core code updates to GitHub (excluding .env and data)."""
    msg = (payload.get("message") or "").strip() or f"chore: sync update ({time.strftime('%Y-%m-%d %H:%M:%S')})"
    new_token = (payload.get("github_token") or "").strip()
    if new_token:
        _persist_env("GITHUB_TOKEN", new_token)
        os.environ["GITHUB_TOKEN"] = new_token
    token = new_token or _read_env_key("GITHUB_TOKEN")

    def _do_push():
        _ensure_git_repo(token)
        existing_paths = [p for p in TRACKED_REPO_PATHS if os.path.exists(os.path.join(BASE_DIR, p))]
        _git(["add", "--", *existing_paths])
        st = _git(["status", "--porcelain", "--", *existing_paths])
        committed = False
        if st.stdout.strip():
            c_res = _git(["commit", "-m", msg])
            if c_res.returncode != 0:
                err_c = re.sub(r"x-access-token:[^@\s]+@", "x-access-token:***@",
                               (c_res.stderr or c_res.stdout or "").strip())
                raise HTTPException(500, f"Git commit failed: {err_c[:300]}")
            committed = True
        p_res = _git(["push", "origin", "HEAD:main"], timeout=60)
        if p_res.returncode != 0:
            err = re.sub(r"x-access-token:[^@\s]+@", "x-access-token:***@",
                         (p_res.stderr or p_res.stdout or "").strip())
            raise HTTPException(500, f"Git push failed: {err[:300]}")
        _UPDATE_CACHE["ts"] = 0.0
        status = _check_update_sync(force=True)
        return {
            "ok": True,
            "committed": committed,
            "message": "Committed and pushed to GitHub",
            "status": status,
        }

    return await asyncio.to_thread(_do_push)


@app.on_event("startup")
async def _startup():
    from concurrent.futures import ThreadPoolExecutor
    loop = asyncio.get_running_loop()
    pool_size = max(1024, min(4096, int(getattr(CFG, "max_concurrency", 1024) or 1024)))
    loop.set_default_executor(ThreadPoolExecutor(max_workers=pool_size))
    try:
        import anyio
        anyio.to_thread.current_default_thread_limiter().total_tokens = pool_size
    except Exception:
        pass
    try:
        removed_spools = purge_stale_ref_spool(CFG.data_dir)
        if removed_spools:
            log.info("[Ref Spool] Cleaned %d stale spool file(s) from prior run", removed_spools)
    except Exception as exc:  # noqa: BLE001
        log.warning("[Ref Spool] Startup cleanup error: %s", exc)
    try:
        await asyncio.to_thread(rust_bridge.start, CFG)
    except Exception as exc:  # noqa: BLE001
        log.warning("[Rust Engine] Startup error: %s", exc)
    interrupted = 0
    for task in list(store.tasks.values()):
        if task.get("kind") in ("image", "video") and task.get("status") in ("queued", "processing"):
            store.update_task(task["id"], status="failed", error="Interrupted by server restart, please resubmit")
            interrupted += 1
    if interrupted:
        store.flush()
    try:
        await asyncio.to_thread(proxy_pool.start_all)
    except Exception as exc:  # noqa: BLE001
        log.warning("[Proxy Pool] Startup init error: %s", exc)
    try:
        await asyncio.to_thread(tunnel_mgr.start_if_configured)
    except Exception as exc:  # noqa: BLE001
        log.warning("[tunnel] Auto-start error: %s", exc)
    if _seed_overload_from_tasks(store.list_tasks(200)):
        log.warning("[Parallel Hedge] Recent tasks saw muse.ai overload; enabling parallel video hedge mode")
    if not CFG.api_key:
        import secrets
        new_key = "m2a_" + secrets.token_hex(24)
        CFG.api_key = new_key
        _persist_env("MUSE2API_KEY", new_key)
        log.info("MUSE2API_KEY not set, auto-generated initial key: %s", new_key)
    asyncio.create_task(_keepalive_loop())
    asyncio.create_task(_proxy_sweep_loop())
    asyncio.create_task(_media_cleanup_loop())


@app.on_event("shutdown")
async def _shutdown():
    guided_login_manager.shutdown_all_sync()
    tunnel_mgr.stop_all()
    rust_bridge.close_async_pool()
    await close_async_http_sessions()
    rust_bridge.stop()
    close_warm_connections()
    store.flush(checkpoint=True)
    proxy_pool.stop_all()
    engine.stop()
