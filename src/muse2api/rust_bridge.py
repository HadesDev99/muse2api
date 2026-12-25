"""Process manager and HTTP client for the high-concurrency Rust Noise worker sidecar."""
from __future__ import annotations

import atexit
import base64
import binascii
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import requests

log = logging.getLogger("muse2api.rust_worker")

_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_BASE_URL: str = ""
_SESSION: requests.Session | None = None
_EVER_SPAWNED: bool = False
_LAST_RESTART_AT: float = 0.0
_RESTART_COOLDOWN_SEC: float = 15.0


def _get_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        sess = requests.Session()
        sess.trust_env = False
        adapter = requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=1024)
        sess.mount("http://", adapter)
        _SESSION = sess
    return _SESSION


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
        "/usr/local/bin/muse-noise-worker",
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), exe_name),
        os.path.join(base_dir, "rust-worker", "target", "release", exe_name) if base_dir else "",
        os.path.join(repo_root, "rust-worker", "target", "release", exe_name),
        shutil.which(exe_name) or "",
    ]
    for path in search_paths:
        if _is_runnable(path):
            return path
    return ""


def health(cfg=None, timeout: float = 1.0) -> dict | None:
    url = worker_url(cfg)
    if not url:
        return None
    try:
        r = _get_session().get(f"{url}/health", timeout=timeout)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, dict) and data.get("status") == "ok":
                return data
    except Exception:
        return None
    return None


def is_running(cfg=None) -> bool:
    global _LAST_RESTART_AT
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
        if start(cfg):
            return True
    return health(cfg, timeout=0.3) is not None


def start(cfg=None) -> bool:
    """Spawn muse-noise-worker if binary exists and not already running."""
    global _PROC, _BASE_URL, _EVER_SPAWNED
    if (os.environ.get("MUSE2API_RUST_WORKER", "1") or "1").strip() == "0":
        return False
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None:
            return True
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
        try:
            popen_kwargs: dict = {
                "env": env,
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
    global _PROC, _EVER_SPAWNED
    with _LOCK:
        proc, _PROC = _PROC, None
        if disable_restart:
            _EVER_SPAWNED = False
    if proc is not None and proc.poll() is None:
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


def _prepare_refs_payload(engine, refs: list[str]) -> list[dict]:
    from muse2api.engine import (
        MAX_REFERENCE_IMAGES, MAX_REFERENCE_TOTAL_BYTES, REFERENCE_MIME_EXT,
        MuseGenerationError, _MIB,
    )
    if len(refs) > MAX_REFERENCE_IMAGES:
        raise MuseGenerationError(f"Maximum {MAX_REFERENCE_IMAGES} reference files allowed")
    out: list[dict] = []
    total = 0
    for idx, val in enumerate(refs, 1):
        if not val:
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
        out.append({
            "mime": mime,
            "data_base64": b64,
            "ext": REFERENCE_MIME_EXT.get(mime, ".bin"),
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
    refs_payload = _prepare_refs_payload(client.engine, reference_images)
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
    resp.raise_for_status()
    data = resp.json()
    if data.get("ok"):
        return data["result"]
    _raise_worker_error(str(data.get("error_kind") or "generation"), str(data.get("message") or "Rust worker error"))


def _prepare_attachments_payload(engine, attachments: list[dict]) -> list[dict]:
    from muse2api.engine import (
        CHAT_ATTACHMENT_MIME_EXT, MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_TOTAL_BYTES,
        MuseGenerationError, _MIB,
    )
    if len(attachments) > MAX_CHAT_ATTACHMENTS:
        raise MuseGenerationError(f"Maximum {MAX_CHAT_ATTACHMENTS} chat attachments allowed")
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
        out.append({
            "mime": mime,
            "data_base64": b64,
            "ext": CHAT_ATTACHMENT_MIME_EXT.get(mime, ".bin"),
            "filename": norm.get("filename"),
            "kind": norm.get("kind"),
        })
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
    from muse2api.engine import MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_TOTAL_BYTES, MuseGenerationError, _MIB
    refs_payload = _prepare_refs_payload(client.engine, reference_images)
    if attachments:
        refs_payload.extend(_prepare_attachments_payload(client.engine, attachments))
    if len(refs_payload) > MAX_CHAT_ATTACHMENTS:
        raise MuseGenerationError(f"Maximum {MAX_CHAT_ATTACHMENTS} combined images and attachments allowed")
    combined_bytes = 0
    for item in refs_payload:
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
    with _get_session().post(
        f"{worker_url(client.engine.cfg)}/v1/chat/stream",
        json=payload,
        stream=True,
        timeout=(10.0, max(30.0, float(timeout) + 15.0)),
    ) as resp:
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
