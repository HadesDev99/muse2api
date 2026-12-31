"""Muse generation engine: drives muse.ai with a real web session for image and video generation.

Verified flow:
  Inject cookies -> open https://muse.ai/ -> locate composer textarea
  -> fill prompt -> click Send
  -> wait for new attachment container [data-testid^=hatch-chat-attachment-presentation-]
  -> extract img/video blob bytes -> write to disk
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from collections import OrderedDict
import copy
import datetime
import email.utils
import hashlib
import hmac
import http.client
import ipaddress
import mimetypes
import math
import urllib.error
import urllib.parse
import urllib.request
import json
import logging
import os
import re
import secrets
import shutil
import struct
import socket
import subprocess
import tempfile
import threading
import time
import uuid
import unicodedata
import weakref

from muse2api.cdp import CDP, http_json
from muse2api.noise_client import NOISE_AVAILABLE, NoiseClient, NoiseFallbackError
from muse2api.proxy import HTTPProxyRelay, cffi_request_proxies, request_proxy_context

log = logging.getLogger("muse2api")

ATT_SEL = '[data-testid^="hatch-chat-attachment-presentation-"]'
# Reference upload limits match muse.ai web (maxFilesPerUpload=10, maxFileSize=40 MiB,
# maxVideoDurationSeconds=120). Constant name keeps *_IMAGES for compatibility, covering all media types.
MAX_REFERENCE_IMAGES = 10
MAX_REFERENCE_IMAGE_BYTES = 40 * 1024 * 1024
MAX_REFERENCE_TOTAL_BYTES = 100 * 1024 * 1024
MAX_REFERENCE_VIDEO_SECONDS = 120
_MIB = 1024 * 1024
REF_SPOOL_PREFIX = "ref_spool:"
REF_SPOOL_MIN_BYTES = 64 * 1024
_REF_SPOOL_NONCE = secrets.token_hex(16)

# Allowed reference MIME types for the muse composer mapped to file extensions.
# Images, videos, and documents come from muse's frontend allowlist; audio is not listed
# there but accepted by the composer and readable by the model, so it is allowed too.
REFERENCE_MIME_EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/heic": ".heic", "image/heif": ".heif",
    "image/avif": ".avif",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
    "video/3gpp": ".3gp",
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/mp4": ".m4a",
    "audio/ogg": ".ogg", "audio/flac": ".flac", "audio/aac": ".aac",
    "audio/opus": ".opus",
    "application/pdf": ".pdf", "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}
CHAT_ATTACHMENT_MIME_EXT = {
    **REFERENCE_MIME_EXT,
    "audio/webm": ".webm",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/json": ".json",
}
MAX_CHAT_ATTACHMENTS = 16
MAX_CHAT_ATTACHMENT_BYTES = 100 * _MIB
MAX_CHAT_ATTACHMENT_TOTAL_BYTES = 100 * _MIB
_MIME_ALIASES = {
    "image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg",
    "video/x-m4v": "video/mp4", "video/mov": "video/quicktime",
    "audio/mp3": "audio/mpeg", "audio/x-mp3": "audio/mpeg", "audio/mpeg3": "audio/mpeg",
    "audio/x-wav": "audio/wav", "audio/wave": "audio/wav", "audio/vnd.wave": "audio/wav",
    "audio/x-m4a": "audio/mp4", "audio/m4a": "audio/mp4", "audio/x-flac": "audio/flac",
    "audio/x-aac": "audio/aac", "audio/aacp": "audio/aac",
    "text/x-markdown": "text/markdown", "application/x-pdf": "application/pdf",
}
# Unreliable declared MIME types; sniff from file header instead
_GENERIC_MIMES = {"", "application/octet-stream", "binary/octet-stream",
                  "application/binary", "application/unknown"}


def ref_spool_dir(data_dir: str) -> str:
    return os.path.join(data_dir, "ref_spool")


def spool_ref_bytes(data: bytes, mime: str, data_dir: str) -> tuple[str, str]:
    """Write validated reference bytes into a confined per-process spool directory and return (token, path)."""
    spool_root = ref_spool_dir(data_dir)
    os.makedirs(spool_root, mode=0o700, exist_ok=True)
    ext = CHAT_ATTACHMENT_MIME_EXT.get(mime, ".bin")
    fname = f"{_REF_SPOOL_NONCE[:8]}-{uuid.uuid4().hex}{ext}"
    path = os.path.join(spool_root, fname)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    real_path = os.path.realpath(path)
    return f"{REF_SPOOL_PREFIX}{_REF_SPOOL_NONCE}|{mime}|{real_path}", real_path


def parse_ref_spool_token(val: str, data_dir: str) -> tuple[str, str]:
    """Validate an internal per-process spool token and enforce realpath confinement inside <data_dir>/ref_spool."""
    if not isinstance(val, str) or not val.startswith(REF_SPOOL_PREFIX):
        raise RefImageSafetyError("Invalid spooled reference token")
    parts = val[len(REF_SPOOL_PREFIX):].split("|", 2)
    if len(parts) != 3:
        raise RefImageSafetyError("Invalid spooled reference token")
    nonce, mime, raw_path = parts
    if not hmac.compare_digest(nonce, _REF_SPOOL_NONCE):
        raise RefImageSafetyError("Untrusted spooled reference token")
    if mime not in CHAT_ATTACHMENT_MIME_EXT or not data_dir:
        raise RefImageSafetyError("Invalid spooled reference metadata")
    spool_root = os.path.realpath(ref_spool_dir(data_dir))
    real_path = os.path.realpath(raw_path)
    try:
        common = os.path.commonpath([spool_root, real_path])
    except ValueError as exc:
        raise RefImageSafetyError("Spooled reference path outside spool root") from exc
    if common != spool_root or real_path == spool_root or not os.path.isfile(real_path):
        raise RefImageSafetyError("Spooled reference file missing or outside spool root")
    return mime, real_path


def cleanup_spooled_refs(paths: list[str] | tuple[str, ...]) -> None:
    for p in paths:
        if not p:
            continue
        try:
            os.unlink(p)
        except OSError:
            pass


def purge_stale_ref_spool(data_dir: str) -> int:
    """Remove orphaned spool files left by previous processes on startup."""
    if not data_dir:
        return 0
    spool_root = ref_spool_dir(data_dir)
    if not os.path.isdir(spool_root):
        return 0
    live_prefix = f"{_REF_SPOOL_NONCE[:8]}-"
    removed = 0
    try:
        entries = list(os.scandir(spool_root))
    except OSError:
        return 0
    for entry in entries:
        if entry.name.startswith(live_prefix):
            continue
        try:
            if entry.is_file(follow_symlinks=False):
                os.unlink(entry.path)
                removed += 1
        except OSError:
            pass
    return removed


def reference_kind(mime: str) -> str:
    """image / video / audio / document."""
    head = (mime or "").split("/", 1)[0]
    return head if head in ("image", "video", "audio") else "document"


def _sniff_mime(data: bytes) -> str | None:
    """Detect reference MIME type from magic bytes; returns None if unrecognized."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand == b"qt  ":
            return "video/quicktime"
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4"
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis"):
            return "image/heic"
        if brand in (b"mif1", b"msf1", b"heif"):
            return "image/heif"
        if brand in (b"avif", b"avis"):
            return "image/avif"
        if brand.startswith(b"3g"):
            return "video/3gpp"
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if data.startswith(b"ID3") or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    if data[:2] in (b"\xff\xf1", b"\xff\xf9"):
        return "audio/aac"
    if data.startswith(b"OggS"):
        return "audio/opus" if b"OpusHead" in data[:64] else "audio/ogg"
    if data.startswith(b"fLaC"):
        return "audio/flac"
    if data.startswith(b"%PDF"):
        return "application/pdf"
    return None


def _mp4_duration(data: bytes) -> float | None:
    """Read mp4/mov duration in seconds from moov/mvhd; returns None if unparseable."""
    def boxes(start: int, end: int):
        pos = start
        while pos + 8 <= end:
            size = int.from_bytes(data[pos:pos + 4], "big")
            kind = data[pos + 4:pos + 8]
            header = 8
            if size == 1 and pos + 16 <= end:
                size = int.from_bytes(data[pos + 8:pos + 16], "big")
                header = 16
            elif size == 0:
                size = end - pos
            if size < header or pos + size > end:
                return
            yield kind, pos + header, pos + size
            pos += size

    for kind, body, end in boxes(0, len(data)):
        if kind != b"moov":
            continue
        for sub, sbody, send in boxes(body, end):
            if sub != b"mvhd" or send - sbody < 20:
                continue
            if data[sbody] == 1:
                if send - sbody < 32:
                    return None
                scale = int.from_bytes(data[sbody + 20:sbody + 24], "big")
                duration = int.from_bytes(data[sbody + 24:sbody + 32], "big")
            else:
                scale = int.from_bytes(data[sbody + 12:sbody + 16], "big")
                duration = int.from_bytes(data[sbody + 16:sbody + 20], "big")
            return duration / scale if scale else None
    return None


def _webm_duration(data: bytes) -> float | None:
    """Read EBML Segment/Info duration; unknown or malformed metadata fails closed."""
    def vint(pos, end, keep_marker=False):
        if pos >= end or not data[pos]:
            raise ValueError("invalid EBML integer")
        width = 1
        while width <= 8 and not (data[pos] & (0x80 >> (width - 1))):
            width += 1
        if width > 8 or pos + width > end:
            raise ValueError("truncated EBML integer")
        value = int.from_bytes(data[pos:pos + width], "big")
        if not keep_marker:
            value &= (1 << (7 * width)) - 1
            if value == (1 << (7 * width)) - 1:
                value = None
        return value, pos + width

    def elements(start, end):
        while start < end:
            tag, pos = vint(start, end, True)
            size, body = vint(pos, end)
            stop = end if size is None else body + size
            if stop > end or stop <= start:
                raise ValueError("invalid EBML element size")
            yield tag, body, stop
            start = stop

    try:
        for tag, body, end in elements(0, len(data)):
            if tag != 0x18538067:  # Segment
                continue
            for tag, body, end in elements(body, end):
                if tag != 0x1549A966:  # Info
                    continue
                scale, duration = 1000000, None
                for tag, body, end in elements(body, end):
                    if tag == 0x2AD7B1 and 0 < end - body <= 8:
                        scale = int.from_bytes(data[body:end], "big")
                    elif tag == 0x4489 and end - body in (4, 8):
                        duration = struct.unpack(">f" if end - body == 4 else ">d", data[body:end])[0]
                return duration * scale / 1e9 if duration is not None and scale else None
    except (ValueError, struct.error):
        return None
    return None


# Essential login cookies (missing or expired means session invalid)
# hatch_sess is the login credential; hatch_vml is workspace-issued and optional on import
ESSENTIAL_COOKIES = ("hatch_sess",)


ACCOUNT_BLOCK_REASONS = frozenset({
    "checkpoint",
    "banned",
    "age_verification",
    "vm_disabled",
    "waitlist",
    "reactivation",
    "session_expired",
})


class MuseAuthError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "session_expired",
                 cookies: dict | None = None, cookies_exp: dict | None = None,
                 rotated: bool = False, checkpoint_url: str = "",
                 pruned_cookies: tuple[str, ...] = ()):
        super().__init__(message)
        self.reason = reason if reason in ACCOUNT_BLOCK_REASONS else "session_expired"
        self.cookies = cookies or {}
        self.cookies_exp = cookies_exp or {}
        self.rotated = bool(rotated)
        self.checkpoint_url = str(checkpoint_url or "")
        self.pruned_cookies = tuple(pruned_cookies or ())


class MuseGenerationError(RuntimeError):
    pass


class MuseProxyError(MuseGenerationError):
    """The account's configured proxy failed; this is not Cookie invalidation."""


class MuseSessionUnavailable(MuseGenerationError):
    """/api/session returned 200 without an assigned workspace.

    muse.ai may rotate hatch_sess / hatch_gw in that same response and revoke the old
    values, so the merged cookies are carried here and callers must keep using them.
    """

    def __init__(self, message: str, cookies: dict | None = None,
                 cookies_exp: dict | None = None, rotated: bool = False, *,
                 status: str = "", retryable: bool = False):
        super().__init__(message)
        self.cookies = cookies or {}
        self.cookies_exp = cookies_exp or {}
        self.rotated = rotated
        self.status = str(status or "")
        self.retryable = bool(retryable)


def classify_auth_block_payload(payload) -> tuple[str, str, str] | None:
    """Classify structured Muse/Meta auth or session payloads into (reason, message, checkpoint_url)."""
    if not isinstance(payload, dict):
        return None
    raw_type = str(payload.get("type") or "").strip()
    raw_status = str(payload.get("status") or "").strip()
    raw_code = str(payload.get("code") or payload.get("reason") or "").strip()
    raw_err = str(payload.get("error") or payload.get("error_code") or "").strip()
    raw_msg = str(payload.get("message") or payload.get("detail") or "").strip()
    cp_url = str(payload.get("checkpoint_url") or payload.get("checkpointUrl") or "").strip()
    codes = " ".join(x for x in (raw_type, raw_status, raw_code, raw_err) if x).lower()
    msg_low = raw_msg.lower()

    if raw_type.lower() == "checkpointrequired" or "checkpoint" in codes or "checkpoint" in msg_low or cp_url:
        return ("checkpoint", "Account requires Meta checkpoint verification", cp_url)
    if payload.get("reactivation_required") is True or "reactivat" in codes or "reactivat" in msg_low:
        return ("reactivation", "Account requires reactivation on muse.ai", "")
    if "age_verif" in codes or "verify_age" in codes or "age verification" in msg_low or "verify your age" in msg_low:
        return ("age_verification", "Account requires Meta age verification", "")
    if "waitlist" in codes or "waitlist" in msg_low:
        return ("waitlist", "Account is on Muse waitlist, cannot generate", "")
    if any(tok in codes for tok in (
        "suspended", "banned", "account_disabled", "user_disabled",
        "disabled_account", "account_locked", "locked", "terminated",
        "deactivated", "ineligible",
    )):
        return ("banned", "Account suspended or disabled by Meta", "")
    if any(phrase in msg_low for phrase in (
        "account suspended", "account has been suspended", "account is suspended",
        "account disabled", "account has been disabled", "account is disabled",
        "account locked", "account has been locked", "account is locked",
        "account banned", "account has been banned", "account terminated",
    )):
        return ("banned", "Account suspended or disabled by Meta", "")
    if raw_status.lower() in ("banned", "suspended", "disabled", "locked", "blocked"):
        return ("banned", "Account suspended or disabled by Meta", "")
    return None


def classify_browser_block_page(url: str, body_lower: str) -> tuple[str, str] | None:
    """Classify a non-composer Muse browser page into an unusable account block reason."""
    url_low = str(url or "").lower()
    body = str(body_lower or "").lower()
    if "/access/verification" in url_low or "age verification" in body or "verify your age" in body:
        return ("age_verification", "Account requires Meta age verification")
    if "/access/waitlist" in url_low or "on the waitlist" in body or "join the waitlist" in body:
        return ("waitlist", "Account is on Muse waitlist, cannot generate")
    if "checkpoint" in url_low or any(pat in body for pat in (
        "checkpoint required", "security checkpoint", "complete a security checkpoint",
        "unusual activity", "confirm your identity",
        "verify you are human", "verify you're human", "complete the captcha",
    )):
        return ("checkpoint", "Account requires Meta checkpoint verification")
    if any(pat in body for pat in (
        "account suspended", "your account has been suspended", "we suspended your account",
        "account has been locked", "account is locked", "account has been disabled",
        "your account is disabled", "account disabled", "account has been banned",
        "we disabled your account",
    )):
        return ("banned", "Account suspended or disabled by Meta")
    return None


class MuseModelRefusalError(MuseGenerationError):
    """Muse completed the turn with text instead of the requested media."""


class MuseServiceBusyError(MuseGenerationError):
    """Muse's own media backend reported a temporary outage (overload / HTTP 503).

    Unlike a refusal this says nothing about the prompt or the account, so the
    generation is retried after a short pause while the time budget allows.
    """


class MuseQuotaExhaustedError(MuseGenerationError):
    """This account's rolling 24h video/media quota is exhausted; cool it down and fail over."""


class MuseVmResetBlockedError(MuseGenerationError):
    """VM reset was blocked by a safety gate (age verification, CVM, or Muse refusal)."""

    def __init__(self, message: str, cookies: dict | None = None,
                 cookies_exp: dict | None = None, *, vm_deleted: bool = False):
        super().__init__(message)
        self.cookies = cookies or {}
        self.cookies_exp = cookies_exp or {}
        self.vm_deleted = bool(vm_deleted)


class RefImageSafetyError(MuseGenerationError):
    """A reference image source is forbidden by the configured input policy."""


class _RefImageHTTPHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def __init__(self, address: str):
        super().__init__()
        self.address = address

    def _connection(self, host, connection_type, **kwargs):
        connection = connection_type(host, **kwargs)

        def create_connection(address, timeout, source_address):
            return socket.create_connection((self.address, address[1]), timeout, source_address)

        # Keep the original host for Host, TLS SNI and certificate validation;
        # only the socket destination is pinned to the checked address.
        connection._create_connection = create_connection
        return connection

    def http_open(self, req):
        return self.do_open(lambda host, **kw: self._connection(
            host, http.client.HTTPConnection, **kw), req)

    def https_open(self, req):
        return self.do_open(lambda host, **kw: self._connection(
            host, http.client.HTTPSConnection, **kw), req)


class _NoRefImageRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_public_ref_image(url: str):
    """Open one public HTTP(S) URL with DNS rebinding and redirect checks."""
    for _ in range(11):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise RefImageSafetyError("Reference redirect must use a valid http(s) URL")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        checked = []
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            if not ip.is_global:
                raise RefImageSafetyError(
                    "Reference URL rejected: only public addresses are allowed; "
                    "set MUSE2API_REF_IMAGE_PRIVATE_FETCH=1 to allow private fetches")
            checked.append(str(ip))
        if not checked:
            raise urllib.error.URLError("Reference image hostname did not resolve")
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRefImageRedirect(),
            _RefImageHTTPHandler(checked[0]))
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            return opener.open(req, timeout=20)
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location")
            if exc.code not in (301, 302, 303, 307, 308) or not location:
                raise
            exc.close()
            url = urllib.parse.urljoin(url, location)
    raise urllib.error.URLError("Too many reference image redirects")


def _parse_set_cookie_headers(resp) -> list[tuple[str, str, int | None]]:
    """Parse raw Set-Cookie headers for name, value, and Max-Age/Expires."""
    headers = getattr(resp, "headers", None)
    raw_list: list[str] = []
    if headers is not None:
        if hasattr(headers, "get_list"):
            raw_list = list(headers.get_list("set-cookie") or [])
        else:
            raw_obj = getattr(resp, "raw", None)
            raw_hdrs = getattr(raw_obj, "headers", None) if raw_obj is not None else None
            if raw_hdrs is not None and hasattr(raw_hdrs, "getlist"):
                raw_list = list(raw_hdrs.getlist("Set-Cookie") or [])
            elif hasattr(headers, "items"):
                raw_list = [str(v) for k, v in headers.items() if str(k).lower() == "set-cookie"]

    parsed: list[tuple[str, str, int | None]] = []
    for raw in raw_list:
        parts = str(raw).split(";")
        name, sep, value = parts[0].partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not name or not value:
            continue
        max_age: int | None = None
        expires_ts: int | None = None
        deleted = False
        for attr in parts[1:]:
            k, eq, v = attr.partition("=")
            if not eq:
                continue
            ak = k.strip().lower()
            av = v.strip()
            if ak == "max-age":
                try:
                    ma = int(av)
                except ValueError:
                    continue
                if ma <= 0:
                    deleted = True
                    break
                max_age = ma
            elif ak == "expires":
                try:
                    dt = email.utils.parsedate_to_datetime(av)
                    if dt is not None:
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=datetime.timezone.utc)
                        expires_ts = int(dt.timestamp())
                except (TypeError, ValueError):
                    continue
        if deleted:
            continue
        exp_int = (int(time.time()) + max_age) if max_age is not None else expires_ts
        parsed.append((name, value, exp_int))
    return parsed


def _iter_response_cookies(resp) -> list[tuple[str, str, int | None]]:
    """Extract (name, value, expires) tuples from requests or curl_cffi responses."""
    header_cookies = _parse_set_cookie_headers(resp)
    header_exp_exact = {(n, v): e for n, v, e in header_cookies if e is not None}
    header_exp_by_name = {n: e for n, v, e in header_cookies if e is not None}

    raw_cookies = getattr(resp, "cookies", None)
    out: list[tuple[str, str, int | None]] = []
    if raw_cookies is not None:
        jar = getattr(raw_cookies, "jar", None)
        seq = jar if jar is not None else raw_cookies
        for item in seq:
            if isinstance(item, str):
                val = raw_cookies.get(item) if hasattr(raw_cookies, "get") else None
                if val:
                    sval = str(val)
                    exp_int = header_exp_exact.get((item, sval))
                    if exp_int is None:
                        exp_int = header_exp_by_name.get(item)
                    out.append((item, sval, exp_int))
                continue
            name = getattr(item, "name", None)
            value = getattr(item, "value", None)
            if not name or not value:
                continue
            sname, svalue = str(name), str(value)
            exp = getattr(item, "expires", None)
            try:
                exp_int = int(float(exp)) if exp is not None else None
            except (TypeError, ValueError):
                exp_int = None
            if exp_int is None:
                exp_int = header_exp_exact.get((sname, svalue))
                if exp_int is None:
                    exp_int = header_exp_by_name.get(sname)
            out.append((sname, svalue, exp_int))

    seen_names = {n for n, _, _ in out}
    for n, v, e in header_cookies:
        if n not in seen_names:
            out.append((n, v, e))
            seen_names.add(n)
    return out


_CHROME_PROFILE_CANDIDATES: tuple[tuple[str, str, str], ...] = (
    (
        "chrome154",
        '"Chromium";v="154", "Google Chrome";v="154", "Not A(Brand";v="99"',
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36",
    ),
    (
        "chrome152_macos",
        '"Chromium";v="152", "Google Chrome";v="152", "Not:A-Brand";v="99"',
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
    ),
    (
        "chrome145",
        '"Chromium";v="145", "Google Chrome";v="145", "Not:A-Brand";v="99"',
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
    ),
    (
        "chrome142",
        '"Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99"',
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
    ),
    (
        "chrome136",
        '"Chromium";v="136", "Google Chrome";v="136", "Not.A/Brand";v="99"',
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
    ),
    (
        "chrome131",
        '"Chromium";v="131", "Google Chrome";v="131", "Not_A Brand";v="24"',
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ),
)


def _select_chrome_profile() -> tuple[str, str, dict[str, str]]:
    """Lock TLS impersonation, User-Agent, and Client Hints to one matching Chrome version."""
    available: set[str] = set()
    try:
        from curl_cffi.requests.impersonate import BrowserType
        available = {str(getattr(BrowserType, k)) for k in dir(BrowserType) if not k.startswith("_")}
        available |= {k for k in dir(BrowserType) if not k.startswith("_")}
    except Exception:
        pass
    for imp, sec_ch_ua, ua in _CHROME_PROFILE_CANDIDATES:
        if not available or imp in available:
            return imp, ua, {
                "sec-ch-ua": sec_ch_ua,
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"macOS"',
                "sec-ch-prefers-color-scheme": "light",
            }
    _, sec_ch_ua, ua = _CHROME_PROFILE_CANDIDATES[0]
    return "chrome", ua, {
        "sec-ch-ua": sec_ch_ua,
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "sec-ch-prefers-color-scheme": "light",
    }


MUSE_CHROME_IMPERSONATE, MUSE_CHROME_UA, MUSE_CHROME_CLIENT_HINTS = _select_chrome_profile()
_CHROME_FALLBACK_UA = MUSE_CHROME_UA


def _prepare_muse_http_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Attach consistent Chrome Client Hints and User-Agent without navigation-only headers."""
    out = dict(headers or {})
    present = {k.lower() for k in out}
    defaults = (
        ("sec-ch-ua", MUSE_CHROME_CLIENT_HINTS["sec-ch-ua"]),
        ("sec-ch-ua-mobile", MUSE_CHROME_CLIENT_HINTS["sec-ch-ua-mobile"]),
        ("sec-ch-ua-platform", MUSE_CHROME_CLIENT_HINTS["sec-ch-ua-platform"]),
        ("sec-ch-prefers-color-scheme", MUSE_CHROME_CLIENT_HINTS["sec-ch-prefers-color-scheme"]),
        ("User-Agent", MUSE_CHROME_UA),
        ("Accept-Encoding", "gzip, deflate, br, zstd"),
        ("Accept-Language", "en-US,en;q=0.9"),
    )
    for key, val in defaults:
        if key.lower() not in present:
            out[key] = val
    return out


def build_vm_wake_payload(vm_id: str, trigger: str = "mount") -> dict[str, Any]:
    """Match muse.ai web /api/hatch/vm/wake payload shape."""
    payload: dict[str, Any] = {
        "vm_id": vm_id,
        "retry_count": 0,
        "connect_attempt_id": str(uuid.uuid4()),
        "wake_trigger": trigger,
    }
    if trigger == "mount":
        payload["open_id"] = str(uuid.uuid4())
        payload["away_ms"] = 0
    return payload


def _http_request_errors() -> tuple[type[BaseException], ...]:
    import requests
    errs: list[type[BaseException]] = [requests.RequestException]
    try:
        from curl_cffi.requests import exceptions as cffi_exc
        req_exc = getattr(cffi_exc, "RequestException", None)
        if isinstance(req_exc, type) and issubclass(req_exc, BaseException):
            errs.append(req_exc)
    except ImportError:
        pass
    return tuple(errs)


_PROXY_HTTP_RETRY_DELAY = 0.7


def _safe_proxy_error_detail(exc: BaseException) -> str:
    """Return a canonical, credential-free reason tag for proxy transport errors."""
    low = str(exc or "").lower()
    if "407" in low:
        return "HTTP 407"
    if "response 502" in low or "502 bad gateway" in low or " 502" in low:
        return "CONNECT 502"
    if "response 503" in low or "503 " in low:
        return "CONNECT 503"
    if "bad_record_mac" in low or "protocol_version" in low or "ssl" in low:
        return "TLS error"
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "connection refused" in low or "refused" in low:
        return "connection refused"
    if "connection reset" in low or "reset by peer" in low:
        return "connection reset"
    if "closed" in low or "eof" in low:
        return "connection closed"
    return ""


def _format_proxy_error(prefix: str, exc: BaseException, suffix: str = "") -> str:
    detail = _safe_proxy_error_detail(exc)
    if detail:
        return f"{prefix} ({type(exc).__name__}: {detail}){suffix}"
    return f"{prefix} ({type(exc).__name__}){suffix}"


_CFFI_SYNC_LOCAL = threading.local()
_CFFI_SYNC_MAX_PER_THREAD = 8
_CFFI_ASYNC_SESSIONS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, object]" = weakref.WeakKeyDictionary()
_CFFI_ASYNC_MAX_CLIENTS = 4096


class _BoundedDict(OrderedDict):
    """Thread-safe OrderedDict capped at max_size entries with LRU eviction."""

    def __init__(self, max_size: int = 100000):
        super().__init__()
        self._max_size = max(64, int(max_size))
        self._lock = threading.Lock()

    def __setitem__(self, key, value):
        with self._lock:
            if key in self:
                self.move_to_end(key)
            super().__setitem__(key, value)
            while len(self) > self._max_size:
                self.popitem(last=False)

    def get(self, key, default=None):
        with self._lock:
            return super().get(key, default)

    def pop(self, key, *args):
        with self._lock:
            return super().pop(key, *args)

    def clear(self):
        with self._lock:
            super().clear()


def _requests_is_patched(method_lower: str) -> tuple[bool, Any]:
    import requests
    req_fn = getattr(requests, method_lower)
    patched = any(
        getattr(fn, "__module__", "") != mod
        for fn, mod in (
            (req_fn, "requests.api"),
            (requests.get, "requests.api"),
            (requests.post, "requests.api"),
            (requests.sessions.Session.request, "requests.sessions"),
        )
    )
    return patched, req_fn


def _proxy_pool_key(proxies: dict | None) -> str:
    if not proxies:
        return ""
    return f"{proxies.get('http', '')}|{proxies.get('https', '')}"


def _get_sync_cffi_session(proxies: dict | None):
    from curl_cffi import requests as cffi_requests
    cache: OrderedDict | None = getattr(_CFFI_SYNC_LOCAL, "sessions", None)
    if cache is None:
        cache = OrderedDict()
        _CFFI_SYNC_LOCAL.sessions = cache
    key = _proxy_pool_key(proxies)
    sess = cache.get(key)
    if sess is not None:
        cache.move_to_end(key)
        return sess
    # default_headers=False prevents curl_cffi from leaking Upgrade-Insecure-Requests and Sec-Fetch-User into CORS API calls.
    sess = cffi_requests.Session(
        impersonate=MUSE_CHROME_IMPERSONATE,
        default_headers=False,
        discard_cookies=True,
    )
    cache[key] = sess
    while len(cache) > _CFFI_SYNC_MAX_PER_THREAD:
        _, old = cache.popitem(last=False)
        try:
            old.close()
        except Exception:
            pass
    return sess


def _get_async_cffi_session():
    from curl_cffi import requests as cffi_requests
    loop = asyncio.get_running_loop()
    sess = _CFFI_ASYNC_SESSIONS.get(loop)
    if sess is None:
        sess = cffi_requests.AsyncSession(
            impersonate=MUSE_CHROME_IMPERSONATE,
            default_headers=False,
            max_clients=_CFFI_ASYNC_MAX_CLIENTS,
            discard_cookies=True,
        )
        _CFFI_ASYNC_SESSIONS[loop] = sess
    return sess


async def close_async_http_sessions() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    sess = _CFFI_ASYNC_SESSIONS.pop(loop, None)
    if sess is not None:
        try:
            await sess.close()
        except Exception:
            pass


def _muse_http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    timeout: int,
    allow_redirects: bool = False,
    json: dict | None = None,
    data: str | bytes | None = None,
    proxies: dict | None = None,
    proxy_retries: int = 0,
):
    """Send direct HTTP request with Chrome TLS/HTTP2 impersonation via pooled curl_cffi sessions.

    Falls back to requests when requests.<method> is monkeypatched in offline tests
    or if curl_cffi is not installed. When proxy_retries > 0 on idempotent proxy calls,
    absorbs isolated transient blips without retrying HTTP 407 auth failures.
    """
    patched, req_fn = _requests_is_patched(method.lower())

    def _send_once():
        req_headers = _prepare_muse_http_headers(headers)
        if not patched:
            try:
                from curl_cffi import requests as cffi_requests
                kwargs: dict = {
                    "headers": req_headers,
                    "timeout": timeout,
                    "allow_redirects": allow_redirects,
                }
                if json is not None:
                    kwargs["json"] = json
                if data is not None:
                    kwargs["data"] = data
                if proxies:
                    kwargs["proxies"] = proxies
                if hasattr(cffi_requests, "Session"):
                    sess = _get_sync_cffi_session(proxies)
                    kwargs["discard_cookies"] = True
                    return sess.request(method.upper(), url, **kwargs)
                kwargs["impersonate"] = MUSE_CHROME_IMPERSONATE
                kwargs["default_headers"] = False
                return cffi_requests.request(method.upper(), url, **kwargs)
            except ImportError:
                pass

        kwargs = {
            "headers": req_headers,
            "timeout": timeout,
            "allow_redirects": allow_redirects,
        }
        if json is not None:
            kwargs["json"] = json
        if data is not None:
            kwargs["data"] = data
        if proxies:
            kwargs["proxies"] = proxies
        return req_fn(url, **kwargs)

    max_retries = max(0, int(proxy_retries)) if proxies else 0
    retry_errs = _http_request_errors() if max_retries else ()
    for attempt in range(max_retries + 1):
        try:
            return _send_once()
        except retry_errs as exc:
            if attempt >= max_retries or "407" in str(exc):
                raise
            delay = float(_PROXY_HTTP_RETRY_DELAY)
            if delay > 0:
                time.sleep(delay)


async def _amuse_http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    timeout: int,
    allow_redirects: bool = False,
    json: dict | None = None,
    data: str | bytes | None = None,
    proxies: dict | None = None,
    proxy_retries: int = 0,
):
    """Non-blocking pooled curl_cffi AsyncSession request with zero OS thread usage on uvloop."""
    patched, _ = _requests_is_patched(method.lower())
    if patched:
        return await asyncio.to_thread(
            _muse_http_request,
            method,
            url,
            headers=headers,
            timeout=timeout,
            allow_redirects=allow_redirects,
            json=json,
            data=data,
            proxies=proxies,
            proxy_retries=proxy_retries,
        )
    try:
        sess = _get_async_cffi_session()
    except ImportError:
        return await asyncio.to_thread(
            _muse_http_request,
            method,
            url,
            headers=headers,
            timeout=timeout,
            allow_redirects=allow_redirects,
            json=json,
            data=data,
            proxies=proxies,
            proxy_retries=proxy_retries,
        )

    max_retries = max(0, int(proxy_retries)) if proxies else 0
    retry_errs = _http_request_errors() if max_retries else ()
    kwargs: dict = {
        "headers": _prepare_muse_http_headers(headers),
        "timeout": timeout,
        "allow_redirects": allow_redirects,
        "discard_cookies": True,
    }
    if json is not None:
        kwargs["json"] = json
    if data is not None:
        kwargs["data"] = data
    if proxies:
        kwargs["proxies"] = proxies

    for attempt in range(max_retries + 1):
        try:
            return await sess.request(method.upper(), url, **kwargs)
        except retry_errs as exc:
            if attempt >= max_retries or "407" in str(exc):
                raise
            delay = float(_PROXY_HTTP_RETRY_DELAY)
            if delay > 0:
                await asyncio.sleep(delay)


class MuseEngine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.browser: CDP | None = None
        self._local = threading.local()
        self._start_lock = threading.Lock()
        self._active_contexts: set[str] = set()
        self._contexts_lock = threading.Lock()
        self._proxy_relays: set[HTTPProxyRelay] = set()
        self._download_dirs: set[str] = set()
        self.proxy_resolver = None
        self._last_http_renew: dict[str, float] = _BoundedDict(100000)
        self._browser_fallback_lock = threading.Lock()
        self._browser_fallback_counts: dict[str, int] = {"chat": 0, "image": 0, "video": 0}
        self._browser_fallback_last: dict[str, Any] | None = None
        self._log = None
        os.makedirs(cfg.profile_dir, exist_ok=True)

    def _record_browser_fallback(self, kind: str, reason: str, account_id: str = "") -> None:
        bucket = kind if kind in ("chat", "image", "video") else "image"
        clean_reason = str(reason or "unknown").strip()[:240]
        with self._browser_fallback_lock:
            self._browser_fallback_counts[bucket] = self._browser_fallback_counts.get(bucket, 0) + 1
            total = sum(self._browser_fallback_counts.values())
            self._browser_fallback_last = {
                "kind": bucket,
                "reason": clean_reason,
                "account_id": account_id,
                "at": int(time.time()),
            }
        log.warning(
            "[telemetry] browser_fallback kind=%s total=%d account=%s reason=%s",
            bucket, total, account_id or "-", clean_reason,
        )

    def browser_fallback_stats(self) -> dict[str, Any]:
        with self._browser_fallback_lock:
            counts = dict(self._browser_fallback_counts)
            last = dict(self._browser_fallback_last) if self._browser_fallback_last else None
        return {
            "total": sum(counts.values()),
            "counts": counts,
            "last": last,
        }

    def _ensure_local(self):
        local = getattr(self, "_local", None)
        if local is None:
            local = threading.local()
            self._local = local
        return local

    @property
    def page(self) -> CDP | None:
        return getattr(self._ensure_local(), "page", None)

    @page.setter
    def page(self, val: CDP | None):
        self._ensure_local().page = val

    @property
    def current_acc_id(self) -> str | None:
        return getattr(self._ensure_local(), "current_acc_id", None)

    @current_acc_id.setter
    def current_acc_id(self, val: str | None):
        self._ensure_local().current_acc_id = val

    @property
    def current_context_id(self) -> str | None:
        return getattr(self._ensure_local(), "current_context_id", None)

    @current_context_id.setter
    def current_context_id(self, val: str | None):
        self._ensure_local().current_context_id = val

    # ---------------- Browser Lifecycle ----------------
    def _debug_url(self):
        return f"http://127.0.0.1:{self.cfg.cdp_port}/json/version"

    def start(self):
        with self._start_lock:
            if self.proc and self.proc.poll() is None and self.browser:
                return
            env = dict(os.environ)
            env.setdefault("HOME", self.cfg.home_dir)
            env["PATH"] = (self.cfg.extra_path + os.pathsep + env.get("PATH", "")) if self.cfg.extra_path else env.get("PATH", "")
            args = [
                self.cfg.chromium,
                "--headless=new", "--no-sandbox", "--disable-gpu",
                "--disable-dev-shm-usage", "--disable-background-networking",
                "--no-first-run", "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required",
                "--mute-audio", "--disable-extensions",
                "--disable-component-update", "--disable-sync",
                "--disable-gpu-rasterization", "--num-raster-threads=1",
                "--js-flags=--max-old-space-size=256",
                "--window-size=1280,1080",
                f"--remote-debugging-port={self.cfg.cdp_port}",
                "--remote-allow-origins=*",
                f"--user-data-dir={self.cfg.profile_dir}",
                "about:blank",
            ]
            # Reuse existing healthy CDP instance if available
            if not self.proc:
                try:
                    v = http_json(self._debug_url(), timeout=1)
                    if v and "webSocketDebuggerUrl" in v:
                        self.browser = CDP(v["webSocketDebuggerUrl"], timeout=180)
                        return
                except Exception:
                    pass

            # Clean up stale Chromium lock files
            for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                lp = os.path.join(self.cfg.profile_dir, lock_name)
                if os.path.exists(lp) or os.path.islink(lp):
                    try:
                        os.unlink(lp)
                    except Exception:
                        pass

            if self.proc is not None or getattr(self, "_log", None) is not None:
                self._reap_proc()

            os.makedirs(self.cfg.data_dir, exist_ok=True)
            self._log = open(os.path.join(self.cfg.data_dir, "chromium.log"), "ab", buffering=0)
            cwd_dir = self.cfg.home_dir if (self.cfg.home_dir and os.path.isdir(self.cfg.home_dir)) else None
            self.proc = subprocess.Popen(args, stdout=self._log, stderr=subprocess.STDOUT,
                                         env=env, cwd=cwd_dir)
            last = None
            for _ in range(90):
                try:
                    v = http_json(self._debug_url(), timeout=2)
                    self.browser = CDP(v["webSocketDebuggerUrl"], timeout=180)
                    return
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    time.sleep(1)
            self._reap_proc()
            raise MuseGenerationError(f"Failed to start Chromium: {last}")

    def _reap_proc(self, terminate_timeout: float = 10, kill_timeout: float = 5):
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=terminate_timeout)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    proc.wait(timeout=kill_timeout)
                except Exception:  # noqa: BLE001
                    pass
        log_f = getattr(self, "_log", None)
        self._log = None
        if log_f is not None:
            try:
                log_f.close()
            except Exception:  # noqa: BLE001
                pass

    def _stop_locked(self):
        self._close_page()
        if self.browser:
            with self._contexts_lock:
                for ctx_id in list(self._active_contexts):
                    try:
                        self.browser.send("Target.disposeBrowserContext", {"browserContextId": ctx_id})
                    except Exception:
                        pass
                self._active_contexts.clear()
            try:
                self.browser.close()
            except Exception:
                pass
            self.browser = None
        self._reap_proc()
        with self._contexts_lock:
            relays = list(self._proxy_relays)
            self._proxy_relays.clear()
        for relay in relays:
            relay.close()
        with self._contexts_lock:
            download_dirs = list(self._download_dirs)
            self._download_dirs.clear()
        for directory in download_dirs:
            shutil.rmtree(directory, ignore_errors=True)

    def stop(self):
        with self._start_lock:
            self._stop_locked()

    def stop_if_idle(self):
        """Shut down Chromium once no browser contexts remain active outside browser transport."""
        if (getattr(self.cfg, "transport", "auto") or "auto").strip().lower() == "browser":
            return
        with self._start_lock:
            if not (self.proc and self.proc.poll() is None):
                return
            with self._contexts_lock:
                if self._active_contexts:
                    return
            log.info("[Browser Reap] No active browser contexts; closing idle Chromium to free memory")
            self._stop_locked()

    # ---------------- Page ----------------
    @property
    def download_dir(self) -> str:
        return getattr(self._ensure_local(), "download_dir", None) or self.cfg.download_dir

    def _new_download_dir(self) -> str:
        os.makedirs(self.cfg.download_dir, exist_ok=True)
        directory = tempfile.mkdtemp(prefix="context-", dir=self.cfg.download_dir)
        self._ensure_local().download_dir = directory
        with self._contexts_lock:
            self._download_dirs.add(directory)
        return directory

    def _close_page(self):
        """Close the current thread's page and dispose its isolated BrowserContext to release memory and session state."""
        p = self.page
        ctx_id = self.current_context_id
        if p:
            try:
                p.close()
            except Exception:
                pass
            self.page = None
        if ctx_id and self.browser:
            try:
                self.browser.send("Target.disposeBrowserContext", {"browserContextId": ctx_id})
            except Exception:
                pass
            with self._contexts_lock:
                self._active_contexts.discard(ctx_id)
            self.current_context_id = None
        self.current_acc_id = None
        local = self._ensure_local()
        relay = getattr(local, "proxy_relay", None)
        if relay:
            relay.close()
            with self._contexts_lock:
                self._proxy_relays.discard(relay)
            local.proxy_relay = None
        local.proxy_config = None
        directory = getattr(local, "download_dir", None)
        if directory:
            shutil.rmtree(directory, ignore_errors=True)
            with self._contexts_lock:
                self._download_dirs.discard(directory)
            local.download_dir = None

    def _open_page(self, proxy: dict | None = None):
        """Create an isolated account context; never fall back to shared cookies."""
        if not self.browser:
            error = MuseProxyError if proxy else MuseGenerationError
            raise error("Browser disconnected, cannot create isolated account session")
        page = None
        try:
            if proxy:
                srv = str(proxy.get("server") or "").strip()
                needs_relay = bool(
                    proxy.get("username") or proxy.get("password")
                    or not srv.lower().startswith("http://")
                )
                if needs_relay:
                    relay = HTTPProxyRelay(proxy)
                    self._ensure_local().proxy_relay = relay
                    with self._contexts_lock:
                        self._proxy_relays.add(relay)
                    proxy_server = relay.url
                else:
                    proxy_server = srv
                res = self.browser.send("Target.createBrowserContext", {
                    "proxyServer": proxy_server,
                    "proxyBypassList": "<-loopback>",
                })
            else:
                res = self.browser.send("Target.createBrowserContext")
            ctx_id = res.get("result", {}).get("browserContextId")
            if not ctx_id:
                raise MuseGenerationError("Chromium did not return an isolated context ID")
            self.current_context_id = ctx_id
            with self._contexts_lock:
                self._active_contexts.add(ctx_id)
            t_res = self.browser.send("Target.createTarget", {
                "url": "about:blank", "browserContextId": ctx_id,
            })
            target_id = t_res.get("result", {}).get("targetId")
            if not target_id:
                raise MuseGenerationError("Chromium did not return an isolated target ID")
            ws_url = f"ws://127.0.0.1:{self.cfg.cdp_port}/devtools/page/{target_id}"
            page = CDP(ws_url, timeout=180)
            page.send("Network.enable")
            page.send("Page.enable")
            page.send("Runtime.enable")
            page.send("Browser.setDownloadBehavior", {
                "behavior": "allow", "downloadPath": self._new_download_dir(),
                "browserContextId": ctx_id,
            })
            return page
        except Exception:
            if page:
                try:
                    page.close()
                except Exception:
                    pass
            self._close_page()
            error = MuseProxyError if proxy else MuseGenerationError
            raise error("Failed to create isolated browser session for account") from None

    @staticmethod
    def _harvest_response_cookies(resp, cur_cookies: dict, cur_exp: dict,
                                  ignore_deletions: bool = False) -> bool:
        """Extract rotated cookies in raw Set-Cookie order (supports curl_cffi, Max-Age=0 clear+reissue, and test stub CookieJars)."""
        from email.utils import parsedate_to_datetime
        from http.cookies import SimpleCookie
        from muse2api.store import EPHEMERAL_AUTH_COOKIES

        rotated = False
        raw_list: list[str] = []
        resp_headers = getattr(resp, "headers", None)
        if resp_headers is not None and hasattr(resp_headers, "get_list"):
            raw_list = list(resp_headers.get_list("set-cookie") or [])
        if not raw_list:
            raw_obj = getattr(resp, "raw", None)
            raw_headers = getattr(raw_obj, "headers", None)
            if raw_headers is not None:
                if hasattr(raw_headers, "getlist"):
                    raw_list = list(raw_headers.getlist("Set-Cookie") or [])
                elif hasattr(raw_headers, "get_all"):
                    raw_list = list(raw_headers.get_all("Set-Cookie") or [])

        if raw_list:
            now_ts = int(time.time())
            for header in raw_list:
                sc = SimpleCookie()
                try:
                    sc.load(header)
                except Exception:
                    continue
                for name, morsel in sc.items():
                    val = morsel.value
                    max_age = str(morsel["max-age"] or "").strip()
                    expires_raw = str(morsel["expires"] or "").strip()
                    is_delete = (
                        val == ""
                        or max_age == "0"
                        or (max_age.lstrip("-").isdigit() and int(max_age) <= 0)
                    )
                    if is_delete:
                        if not ignore_deletions:
                            cur_cookies.pop(name, None)
                            cur_exp.pop(name, None)
                        continue
                    if cur_cookies.get(name) != val and name not in EPHEMERAL_AUTH_COOKIES:
                        rotated = True
                    cur_cookies[name] = val
                    exp_ts = None
                    if max_age.isdigit():
                        exp_ts = now_ts + int(max_age)
                    elif expires_raw:
                        try:
                            dt = parsedate_to_datetime(expires_raw)
                            if dt is not None and dt.tzinfo is None:
                                dt = dt.replace(tzinfo=datetime.timezone.utc)
                            exp_ts = int(dt.timestamp()) if dt is not None else None
                        except Exception:
                            exp_ts = None
                    if exp_ts and exp_ts > 0:
                        cur_exp[name] = exp_ts
            return rotated

        for c in (getattr(resp, "cookies", None) or []):
            if getattr(c, "value", None):
                if cur_cookies.get(c.name) != c.value and c.name not in EPHEMERAL_AUTH_COOKIES:
                    rotated = True
                cur_cookies[c.name] = c.value
            if getattr(c, "expires", None):
                cur_exp[c.name] = int(float(c.expires))
        return rotated

    @staticmethod
    def needs_one_tap_renewal(cookies: dict | None,
                              expires: dict | None = None,
                              now: float | None = None) -> bool:
        from muse2api.store import needs_one_tap_renewal as _needs
        return _needs(cookies, expires, now)

    @staticmethod
    def _renew_one_tap_with_proxy(cookies: dict, expires: dict | None,
                                  proxy: dict | None, proxy_options: dict) -> dict:
        """Silently renew hatch_sess (+30d), __Host-hatch_one_tap (+90d), and device (+30d) via muse.ai native One-Tap."""
        from muse2api.store import EPHEMERAL_AUTH_COOKIES, ONE_TAP_COOKIE, clean_auth_cookies

        base_cookies, base_exp = clean_auth_cookies(cookies, expires)
        if not base_cookies.get(ONE_TAP_COOKIE):
            raise MuseAuthError("Missing One-Tap cookie for 30-day auto renewal")

        # Build logged-out handshake cookie jar (strip old hatch_sess/hatch_vml; keep __Host-hatch_one_tap, device, datr)
        flow_jar = {k: v for k, v in base_cookies.items() if k not in ("hatch_sess", "hatch_vml")}
        flow_exp = {k: v for k, v in base_exp.items() if k in flow_jar}
        proxies = proxy_options.get("proxies")

        base_headers = {
            "Accept": "*/*",
            "Content-Type": "application/json",
            "Origin": "https://muse.ai",
            "Referer": "https://muse.ai/login",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }

        def _post_native(endpoint: str, payload: dict, csrf_token: str | None = None, timeout: int = 15):
            hdrs = dict(base_headers)
            if csrf_token:
                hdrs["X-Hatch-CSRF-Token"] = csrf_token
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in flow_jar.items() if v)
            try:
                resp = _muse_http_request(
                    "POST",
                    f"https://muse.ai/api/auth/native/{endpoint}",
                    headers=hdrs,
                    data=json.dumps(payload),
                    timeout=timeout,
                    allow_redirects=False,
                    proxies=proxies,
                )
            except _http_request_errors() as exc:
                if proxy:
                    raise MuseProxyError(
                        f"Proxy request to One-Tap /{endpoint} failed ({type(exc).__name__})") from None
                raise MuseGenerationError(
                    f"Network request to One-Tap /{endpoint} failed ({type(exc).__name__})") from None
            if proxy and resp.status_code == 407:
                raise MuseProxyError("Proxy auth failed (HTTP 407), One-Tap renewal stopped")
            MuseEngine._harvest_response_cookies(resp, flow_jar, flow_exp)
            return resp

        r_restart = _post_native("restart", {})
        if r_restart.status_code not in (200, 201):
            raise MuseGenerationError(f"One-Tap /restart returned HTTP {r_restart.status_code}")
        try:
            j_restart = r_restart.json()
        except ValueError:
            raise MuseGenerationError("One-Tap /restart returned non-JSON") from None
        csrf = j_restart.get("csrf_token") if isinstance(j_restart, dict) else None
        if not isinstance(csrf, str) or not csrf:
            raise MuseGenerationError("One-Tap /restart returned no csrf_token")

        saved_accounts = j_restart.get("saved_accounts") if isinstance(j_restart, dict) else None
        if not isinstance(saved_accounts, list) or not saved_accounts:
            r_saved = _post_native("saved-accounts", {}, csrf_token=csrf)
            if r_saved.status_code != 200:
                raise MuseGenerationError(f"One-Tap /saved-accounts returned HTTP {r_saved.status_code}")
            try:
                j_saved = r_saved.json()
            except ValueError:
                raise MuseGenerationError("One-Tap /saved-accounts returned non-JSON") from None
            saved_accounts = j_saved.get("saved_accounts") if isinstance(j_saved, dict) else None

        candidate = next(
            (item for item in (saved_accounts or [])
             if isinstance(item, dict)
             and isinstance(item.get("saved_account_id"), str)
             and item["saved_account_id"]
             and item.get("one_tap_available", True) is not False),
            None,
        )
        if not candidate:
            raise MuseAuthError("One-Tap credential expired, sign in on muse.ai")

        r_login = _post_native(
            "one-tap-login",
            {"saved_account_id": candidate["saved_account_id"], "security_key_related_origins": False},
            csrf_token=csrf,
            timeout=20,
        )
        if r_login.status_code not in (200, 201, 302, 303):
            raise MuseAuthError(f"One-Tap renewal rejected (HTTP {r_login.status_code})")
        if r_login.status_code in (200, 201):
            try:
                j_login = r_login.json()
            except ValueError:
                j_login = {}
            if isinstance(j_login, dict):
                if j_login.get("reactivation_required") is True:
                    raise MuseAuthError("Account requires reactivation on muse.ai", reason="reactivation")
                block = classify_auth_block_payload(j_login)
                if block:
                    b_reason, b_msg, b_url = block
                    raise MuseAuthError(b_msg, reason=b_reason, checkpoint_url=b_url)
                if j_login.get("one_tap") == "unavailable":
                    raise MuseAuthError(f"One-Tap renewal unavailable ({j_login.get('reason') or 'unavailable'})")
                if j_login.get("registration_state") == "two_factor_required":
                    raise MuseAuthError("One-Tap renewal requires 2FA")

        if not flow_jar.get("hatch_sess"):
            raise MuseAuthError("One-Tap renewal returned no new session")

        merged_cookies = {
            **{k: v for k, v in base_cookies.items() if k not in EPHEMERAL_AUTH_COOKIES},
            **{k: v for k, v in flow_jar.items() if v and k not in EPHEMERAL_AUTH_COOKIES},
        }
        merged_exp = {
            **{k: v for k, v in base_exp.items() if k not in EPHEMERAL_AUTH_COOKIES},
            **{k: v for k, v in flow_exp.items() if k not in EPHEMERAL_AUTH_COOKIES},
        }
        merged_cookies, merged_exp = clean_auth_cookies(merged_cookies, merged_exp)
        return {
            "ok": True,
            "one_tap_renewed": True,
            "cookies": merged_cookies,
            "cookies_exp": merged_exp,
            "display_label": candidate.get("display_label"),
        }

    @staticmethod
    def renew_one_tap_http(cookies: dict, expires: dict | None = None,
                           proxy: dict | None = None) -> dict:
        """Run standalone One-Tap silent renewal strictly under the account's proxy context."""
        with request_proxy_context(proxy) as proxy_options:
            return MuseEngine._renew_one_tap_with_proxy(cookies, expires, proxy, proxy_options)

    @staticmethod
    def renew_session_http(cookies: dict, expires: dict | None = None,
                           wake_vm: bool = True, proxy: dict | None = None,
                           allow_one_tap: bool = True) -> dict:
        """Two-layer silent keep-alive renewal:
        1. When hatch_sess (<15d), device (<15d), or one_tap (<30d) enters its renewal window, or /api/session returns 401,
           invoke native One-Tap renewal for hatch_sess (+30d) and __Host-hatch_one_tap (+90d);
        2. Call muse.ai/api/session to renew hatch_vml (+48h), and wake the workspace VM via /api/hatch/vm/wake as needed."""
        from muse2api.store import EPHEMERAL_AUTH_COOKIES, ONE_TAP_COOKIE, clean_auth_cookies

        with request_proxy_context(proxy) as proxy_options:
            proxies = proxy_options.get("proxies")
            cur_cookies, cur_exp = clean_auth_cookies(cookies, expires)
            one_tap_renewed = False
            one_tap_pruned = False
            one_tap_attempted = False

            if allow_one_tap and MuseEngine.needs_one_tap_renewal(cur_cookies, cur_exp):
                one_tap_attempted = True
                try:
                    ot_res = MuseEngine._renew_one_tap_with_proxy(
                        cur_cookies, cur_exp, proxy, proxy_options)
                    cur_cookies = ot_res["cookies"]
                    cur_exp = ot_res["cookies_exp"]
                    one_tap_renewed = True
                    log.info("[One-Tap Renewal] Renewed 30d hatch_sess and 90d one_tap (%s)",
                             ot_res.get("display_label") or "ok")
                except MuseProxyError:
                    raise
                except MuseAuthError as ot_auth_exc:
                    if ot_auth_exc.reason in ("checkpoint", "banned", "reactivation", "age_verification"):
                        raise
                    # One-Tap token rejected upstream (invalidNonce, 2FA, or no card); strip dead token to stop 15m retries
                    cur_cookies.pop(ONE_TAP_COOKIE, None)
                    cur_exp.pop(ONE_TAP_COOKIE, None)
                    one_tap_pruned = True
                    if not cur_cookies.get("hatch_sess"):
                        raise MuseAuthError(
                            str(ot_auth_exc),
                            reason=ot_auth_exc.reason,
                            cookies=cur_cookies,
                            cookies_exp=cur_exp,
                            rotated=True,
                            checkpoint_url=ot_auth_exc.checkpoint_url,
                            pruned_cookies=(ONE_TAP_COOKIE,),
                        ) from None
                    log.warning("[One-Tap Pre-Renew] Token invalid and stripped; continuing with existing hatch_sess: %s", ot_auth_exc)
                except Exception as ot_exc:
                    if not cur_cookies.get("hatch_sess"):
                        raise
                    log.warning("[One-Tap Pre-Renew] Refresh failed; continuing probe with existing hatch_sess: %s", ot_exc)

            def _fetch_session():
                hdrs = {
                    "Accept": "*/*",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Origin": "https://muse.ai",
                    "Referer": "https://muse.ai/thread/new",
                    "Sec-Fetch-Site": "same-origin",
                    "Sec-Fetch-Mode": "cors",
                    "Sec-Fetch-Dest": "empty",
                    "Cookie": "; ".join(f"{k}={v}" for k, v in cur_cookies.items()
                                        if v and k not in EPHEMERAL_AUTH_COOKIES),
                }
                try:
                    return hdrs, _muse_http_request(
                        "GET",
                        "https://muse.ai/api/session",
                        headers=hdrs,
                        timeout=12,
                        allow_redirects=False,
                        proxies=proxies,
                        proxy_retries=1,
                    )
                except _http_request_errors() as exc:
                    if proxy:
                        raise MuseProxyError(
                            _format_proxy_error("Proxy request failed", exc, ", check proxy or auth")
                        ) from None
                    raise MuseGenerationError(
                        f"Network request to /api/session failed ({type(exc).__name__})") from None

            headers, r = _fetch_session()
            if proxy and r.status_code == 407:
                raise MuseProxyError("Proxy auth failed (HTTP 407), check username/password")

            # Passive self-heal: if 30d hatch_sess expired with 401 and __Host-hatch_one_tap exists, try one silent re-login
            if r.status_code == 401 and allow_one_tap and not one_tap_attempted and cur_cookies.get(ONE_TAP_COOKIE):
                one_tap_attempted = True
                try:
                    ot_res = MuseEngine._renew_one_tap_with_proxy(
                        cur_cookies, cur_exp, proxy, proxy_options)
                    cur_cookies = ot_res["cookies"]
                    cur_exp = ot_res["cookies_exp"]
                    one_tap_renewed = True
                    log.info("[One-Tap 401 Heal] Expired hatch_sess recovered via silent login (%s)",
                             ot_res.get("display_label") or "ok")
                    headers, r = _fetch_session()
                    if proxy and r.status_code == 407:
                        raise MuseProxyError("Proxy auth failed (HTTP 407), check username/password")
                except MuseProxyError:
                    raise
                except MuseAuthError as ot_auth_exc:
                    # Drop rejected One-Tap token so the expired account does not stay falsely live in the pool.
                    cur_cookies.pop(ONE_TAP_COOKIE, None)
                    cur_exp.pop(ONE_TAP_COOKIE, None)
                    one_tap_pruned = True
                    if ot_auth_exc.reason in ("checkpoint", "banned", "reactivation", "age_verification"):
                        raise MuseAuthError(
                            str(ot_auth_exc),
                            reason=ot_auth_exc.reason,
                            cookies=cur_cookies,
                            cookies_exp=cur_exp,
                            rotated=True,
                            checkpoint_url=ot_auth_exc.checkpoint_url,
                            pruned_cookies=(ONE_TAP_COOKIE,),
                        ) from None
                    log.warning("[One-Tap 401 Heal] Token invalid and stripped: %s", ot_auth_exc)
                except Exception as ot_exc:
                    log.warning("[One-Tap 401 Heal] Silent re-login failed: %s", ot_exc)

            if r.status_code == 401:
                if one_tap_renewed and cur_cookies.get(ONE_TAP_COOKIE):
                    cur_cookies.pop(ONE_TAP_COOKIE, None)
                    cur_exp.pop(ONE_TAP_COOKIE, None)
                    one_tap_pruned = True
                if one_tap_pruned:
                    raise MuseAuthError(
                        "Session expired (HTTP 401), sign in again or update cookies",
                        cookies=cur_cookies,
                        cookies_exp=cur_exp,
                        rotated=True,
                        pruned_cookies=(ONE_TAP_COOKIE,),
                    )
                raise MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
            if r.status_code == 403:
                try:
                    err_j = r.json()
                except Exception:
                    err_j = None
                block = classify_auth_block_payload(err_j)
                if block:
                    b_reason, b_msg, b_url = block
                    raise MuseAuthError(b_msg, reason=b_reason, checkpoint_url=b_url)
            if r.status_code != 200:
                raise MuseGenerationError(f"Muse returned HTTP {r.status_code} on /api/session, cookie not confirmed invalid")
            try:
                sj = r.json()
            except ValueError:
                raise MuseGenerationError("Invalid non-JSON response on /api/session, session unconfirmed") from None
            if not isinstance(sj, dict):
                raise MuseGenerationError("Workspace not assigned yet (status=invalid), check account on muse.ai")
            # A genuine session answer may rotate credentials even when no workspace is
            # assigned. Harvest Set-Cookie before evaluating the workspace status.
            rotated = MuseEngine._harvest_response_cookies(
                r, cur_cookies, cur_exp, ignore_deletions=True) or one_tap_renewed or one_tap_pruned
            cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
            if sj.get("status") != "assigned":
                block = classify_auth_block_payload(sj)
                if block:
                    b_reason, b_msg, b_url = block
                    raise MuseAuthError(
                        b_msg, reason=b_reason, cookies=cur_cookies,
                        cookies_exp=cur_exp, rotated=rotated, checkpoint_url=b_url,
                    )
                status = sj.get("status")
                issue = sj.get("vm_resolution_issue")
                retryable = isinstance(issue, dict) and str(issue.get("kind") or "").lower() == "retryable"
                raise MuseSessionUnavailable(
                    f"Workspace not assigned yet (status={status}), rotated cookies kept",
                    cur_cookies, cur_exp, rotated, status=str(status or ""), retryable=retryable)
            vm_id = sj.get("vm_id")
            vm_state = sj.get("vm_state")
            if str(vm_state or "").strip().upper() == "DISABLED":
                raise MuseAuthError(
                    "Muse VM is disabled on this account, cannot generate or chat",
                    reason="vm_disabled",
                    cookies=cur_cookies,
                    cookies_exp=cur_exp,
                    rotated=rotated,
                )
            wake_ok = str(vm_state or "").strip().upper() == "RUNNING"
            wake_requested = False
            if wake_vm and vm_id and vm_state != "DISABLED" and not wake_ok:
                try:
                    headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v)
                    rw = _muse_http_request(
                        "POST",
                        "https://muse.ai/api/hatch/vm/wake",
                        headers=headers,
                        json=build_vm_wake_payload(vm_id, trigger="mount"),
                        timeout=8,
                        allow_redirects=False,
                        proxies=proxies,
                        proxy_retries=1,
                    )
                    if proxy and rw.status_code == 407:
                        raise MuseProxyError("Proxy auth failed (HTTP 407) during VM wake")
                    wake_requested = rw.status_code == 200
                    MuseEngine._harvest_response_cookies(
                        rw, cur_cookies, cur_exp, ignore_deletions=True)
                    headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v)
                    if wake_requested:
                        # HTTP 200 acknowledges the request; only session state confirms the VM woke.
                        verify = _muse_http_request(
                            "GET",
                            "https://muse.ai/api/session",
                            headers=headers,
                            timeout=12,
                            allow_redirects=False,
                            proxies=proxies,
                            proxy_retries=1,
                        )
                        if proxy and verify.status_code == 407:
                            raise MuseProxyError("Proxy auth failed (HTTP 407) during VM check")
                        MuseEngine._harvest_response_cookies(
                            verify, cur_cookies, cur_exp, ignore_deletions=True)
                        if verify.status_code == 200:
                            verified_session = verify.json()
                            if isinstance(verified_session, dict) and verified_session.get("status") == "assigned":
                                vm_state = verified_session.get("vm_state") or vm_state
                                wake_ok = vm_state == "RUNNING"
                except MuseProxyError:
                    raise
                except _http_request_errors() as exc:
                    if proxy:
                        raise MuseProxyError(
                            _format_proxy_error("Failed to wake or check VM via proxy", exc)
                        ) from None
                except Exception:
                    pass
            cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
            if str(vm_state or "").strip().upper() == "DISABLED":
                raise MuseAuthError(
                    "Muse VM is disabled on this account, cannot generate or chat",
                    reason="vm_disabled",
                    cookies=cur_cookies,
                    cookies_exp=cur_exp,
                    rotated=True,
                )
            return {
                "ok": sj.get("status") == "assigned",
                "status": sj.get("status"),
                "vm_id": vm_id,
                "vm_state": vm_state,
                "wake_ok": wake_ok,
                "wake_requested": wake_requested,
                "one_tap_renewed": one_tap_renewed,
                "cookies": cur_cookies,
                "cookies_exp": cur_exp,
            }

    @staticmethod
    async def arenew_session_http(
        cookies: dict,
        expires: dict | None = None,
        wake_vm: bool = True,
        proxy: dict | None = None,
        allow_one_tap: bool = True,
    ) -> dict:
        """Async session keep-alive and VM wake over pooled curl_cffi AsyncSession (zero OS threads)."""
        from muse2api.store import EPHEMERAL_AUTH_COOKIES, ONE_TAP_COOKIE, clean_auth_cookies

        cur_cookies, cur_exp = clean_auth_cookies(cookies, expires)
        if allow_one_tap and MuseEngine.needs_one_tap_renewal(cur_cookies, cur_exp):
            return await asyncio.to_thread(
                MuseEngine.renew_session_http,
                cur_cookies,
                cur_exp,
                wake_vm=wake_vm,
                proxy=proxy,
                allow_one_tap=allow_one_tap,
            )

        proxies = cffi_request_proxies(proxy)
        headers = {
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": "https://muse.ai",
            "Referer": "https://muse.ai/thread/new",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Cookie": "; ".join(
                f"{k}={v}" for k, v in cur_cookies.items()
                if v and k not in EPHEMERAL_AUTH_COOKIES
            ),
        }
        try:
            r = await _amuse_http_request(
                "GET",
                "https://muse.ai/api/session",
                headers=headers,
                timeout=12,
                allow_redirects=False,
                proxies=proxies,
                proxy_retries=1,
            )
        except _http_request_errors() as exc:
            if proxy:
                raise MuseProxyError(
                    _format_proxy_error("Proxy request failed", exc, ", check proxy or auth")
                ) from None
            raise MuseGenerationError(
                f"Network request to /api/session failed ({type(exc).__name__})"
            ) from None

        if proxy and r.status_code == 407:
            raise MuseProxyError("Proxy auth failed (HTTP 407), check username/password")
        if r.status_code == 401 and allow_one_tap and cur_cookies.get(ONE_TAP_COOKIE):
            return await asyncio.to_thread(
                MuseEngine.renew_session_http,
                cur_cookies,
                cur_exp,
                wake_vm=wake_vm,
                proxy=proxy,
                allow_one_tap=allow_one_tap,
            )
        if r.status_code == 401:
            raise MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
        if r.status_code == 403:
            try:
                err_j = r.json()
            except Exception:
                err_j = None
            block = classify_auth_block_payload(err_j)
            if block:
                b_reason, b_msg, b_url = block
                raise MuseAuthError(b_msg, reason=b_reason, checkpoint_url=b_url)
        if r.status_code != 200:
            raise MuseGenerationError(f"Muse returned HTTP {r.status_code} on /api/session, cookie not confirmed invalid")
        try:
            sj = r.json()
        except ValueError:
            raise MuseGenerationError("Invalid non-JSON response on /api/session, session unconfirmed") from None
        if not isinstance(sj, dict):
            raise MuseGenerationError("Workspace not assigned yet (status=invalid), check account on muse.ai")

        rotated = MuseEngine._harvest_response_cookies(r, cur_cookies, cur_exp, ignore_deletions=True)
        cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
        if sj.get("status") != "assigned":
            block = classify_auth_block_payload(sj)
            if block:
                b_reason, b_msg, b_url = block
                raise MuseAuthError(
                    b_msg, reason=b_reason, cookies=cur_cookies,
                    cookies_exp=cur_exp, rotated=rotated, checkpoint_url=b_url,
                )
            status = sj.get("status")
            issue = sj.get("vm_resolution_issue")
            retryable = isinstance(issue, dict) and str(issue.get("kind") or "").lower() == "retryable"
            raise MuseSessionUnavailable(
                f"Workspace not assigned yet (status={status}), rotated cookies kept",
                cur_cookies, cur_exp, rotated, status=str(status or ""), retryable=retryable,
            )
        vm_id = sj.get("vm_id")
        vm_state = sj.get("vm_state")
        if str(vm_state or "").strip().upper() == "DISABLED":
            raise MuseAuthError(
                "Muse VM is disabled on this account, cannot generate or chat",
                reason="vm_disabled",
                cookies=cur_cookies,
                cookies_exp=cur_exp,
                rotated=rotated,
            )
        wake_ok = str(vm_state or "").strip().upper() == "RUNNING"
        wake_requested = False
        if wake_vm and vm_id and vm_state != "DISABLED" and not wake_ok:
            try:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v)
                rw = await _amuse_http_request(
                    "POST",
                    "https://muse.ai/api/hatch/vm/wake",
                    headers=headers,
                    json=build_vm_wake_payload(vm_id, trigger="mount"),
                    timeout=8,
                    allow_redirects=False,
                    proxies=proxies,
                    proxy_retries=1,
                )
                if proxy and rw.status_code == 407:
                    raise MuseProxyError("Proxy auth failed (HTTP 407) during VM wake")
                wake_requested = rw.status_code == 200
                MuseEngine._harvest_response_cookies(rw, cur_cookies, cur_exp, ignore_deletions=True)
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v)
                if wake_requested:
                    verify = await _amuse_http_request(
                        "GET",
                        "https://muse.ai/api/session",
                        headers=headers,
                        timeout=12,
                        allow_redirects=False,
                        proxies=proxies,
                        proxy_retries=1,
                    )
                    if proxy and verify.status_code == 407:
                        raise MuseProxyError("Proxy auth failed (HTTP 407) during VM check")
                    MuseEngine._harvest_response_cookies(verify, cur_cookies, cur_exp, ignore_deletions=True)
                    if verify.status_code == 200:
                        verified_session = verify.json()
                        if isinstance(verified_session, dict) and verified_session.get("status") == "assigned":
                            vm_state = verified_session.get("vm_state") or vm_state
                            wake_ok = vm_state == "RUNNING"
            except MuseProxyError:
                raise
            except _http_request_errors() as exc:
                if proxy:
                    raise MuseProxyError(
                        _format_proxy_error("Failed to wake or check VM via proxy", exc)
                    ) from None
            except Exception:
                pass
        cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
        if str(vm_state or "").strip().upper() == "DISABLED":
            raise MuseAuthError(
                "Muse VM is disabled on this account, cannot generate or chat",
                reason="vm_disabled",
                cookies=cur_cookies,
                cookies_exp=cur_exp,
                rotated=True,
            )
        return {
            "ok": sj.get("status") == "assigned",
            "status": sj.get("status"),
            "vm_id": vm_id,
            "vm_state": vm_state,
            "wake_ok": wake_ok,
            "wake_requested": wake_requested,
            "one_tap_renewed": False,
            "cookies": cur_cookies,
            "cookies_exp": cur_exp,
        }

    @staticmethod
    def check_account_usability_http(
        cookies: dict,
        expires: dict | None = None,
        *,
        proxy: dict | None = None,
        session_status: str | None = None,
        timeout: float = 8.0,
    ) -> dict:
        """Probe read-only Muse HTTP gates when an account lacks an assigned workspace.

        Empirically verified against live Muse accounts:
        - Healthy assigned accounts never need this check (avoiding age-verification false blocks
          on working VMs and avoiding /api/auth/check cookie churn).
        - Checkpointed accounts return /api/session status='unavailable' (even with kind='retryable')
          and return HTTP 403 JSON {'type': 'checkpointRequired', ...} on GET /api/hatch/age-verification/status
          with zero Set-Cookie side effects.
        - Only explicit JSON auth gates or HTTP 30x redirects on /access trigger MuseAuthError;
          plain HTML/WAF 403 or geo-gate responses never false-ban a healthy account.
        """
        from muse2api.store import EPHEMERAL_AUTH_COOKIES, clean_auth_cookies

        cur_cookies, cur_exp = clean_auth_cookies(dict(cookies or {}), dict(expires or {}))
        rotated = False
        unassigned = (session_status is None or session_status != "assigned")

        def _hdrs() -> dict[str, str]:
            return {
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
                "Origin": "https://muse.ai",
                "Referer": "https://muse.ai/",
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
                "Cookie": "; ".join(
                    f"{k}={v}" for k, v in cur_cookies.items()
                    if v and k not in EPHEMERAL_AUTH_COOKIES
                ),
            }

        with request_proxy_context(proxy) as proxy_options:
            proxies = proxy_options.get("proxies")

            # 1. Read-only GET /api/hatch/age-verification/status (zero Set-Cookie churn):
            #    catches HTTP 403 checkpointRequired / banned JSON AND age-verification REQUIRED when unassigned.
            try:
                r_age = _muse_http_request(
                    "GET",
                    "https://muse.ai/api/hatch/age-verification/status",
                    headers=_hdrs(),
                    timeout=timeout,
                    allow_redirects=False,
                    proxies=proxies,
                )
                if proxy and r_age.status_code == 407:
                    raise MuseProxyError("Proxy auth failed (HTTP 407) during usability check")
                if MuseEngine._harvest_response_cookies(r_age, cur_cookies, cur_exp, ignore_deletions=True):
                    rotated = True
                if r_age.status_code == 401:
                    raise MuseAuthError(
                        "Session expired (HTTP 401), sign in again or update cookies",
                        reason="session_expired",
                        cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                    )
                if r_age.status_code == 403:
                    try:
                        err_j = r_age.json()
                    except Exception:
                        err_j = None
                    block = classify_auth_block_payload(err_j)
                    if block:
                        b_reason, b_msg, b_url = block
                        cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
                        raise MuseAuthError(
                            b_msg, reason=b_reason, cookies=cur_cookies,
                            cookies_exp=cur_exp, rotated=rotated, checkpoint_url=b_url,
                        )
                elif r_age.status_code == 200 and unassigned:
                    try:
                        age_j = r_age.json()
                    except Exception:
                        age_j = None
                    if isinstance(age_j, dict) and str(age_j.get("state") or "").upper() == "REQUIRED":
                        cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
                        raise MuseAuthError(
                            "Account requires Meta age verification",
                            reason="age_verification",
                            cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                        )
            except (MuseAuthError, MuseProxyError):
                raise
            except Exception as exc:  # noqa: BLE001
                log.debug("Skipped /api/hatch/age-verification/status probe: %s", type(exc).__name__)

            # 2. When no workspace is assigned, inspect /access HTTP 30x redirects only
            #    (never scan raw 200 HTML, which contains Next.js bundle strings even on healthy accounts).
            if unassigned:
                try:
                    r_acc = _muse_http_request(
                        "GET",
                        "https://muse.ai/access",
                        headers=_hdrs(),
                        timeout=timeout,
                        allow_redirects=False,
                        proxies=proxies,
                    )
                    if proxy and r_acc.status_code == 407:
                        raise MuseProxyError("Proxy auth failed (HTTP 407) during access check")
                    if MuseEngine._harvest_response_cookies(r_acc, cur_cookies, cur_exp, ignore_deletions=True):
                        rotated = True
                    if r_acc.status_code == 401:
                        raise MuseAuthError(
                            "Session expired (HTTP 401), sign in again or update cookies",
                            reason="session_expired",
                            cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                        )
                    if r_acc.status_code in (301, 302, 303, 307, 308):
                        hdrs_map = getattr(r_acc, "headers", None) or {}
                        loc = str(hdrs_map.get("Location") or hdrs_map.get("location") or "")
                        loc_low = loc.lower()
                        if "/access/verification" in loc_low:
                            raise MuseAuthError(
                                "Account requires Meta age verification",
                                reason="age_verification",
                                cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                            )
                        if "/access/waitlist" in loc_low:
                            raise MuseAuthError(
                                "Account is on Muse waitlist, cannot generate",
                                reason="waitlist",
                                cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                            )
                        if "checkpoint" in loc_low:
                            raise MuseAuthError(
                                "Account requires Meta checkpoint verification",
                                reason="checkpoint",
                                cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                                checkpoint_url=loc,
                            )
                        if "/login" in loc_low:
                            raise MuseAuthError(
                                "Signed out by Muse, please sign in again",
                                reason="session_expired",
                                cookies=cur_cookies, cookies_exp=cur_exp, rotated=rotated,
                            )
                except (MuseAuthError, MuseProxyError):
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.debug("Skipped /access probe: %s", type(exc).__name__)

        cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
        return {
            "ok": True,
            "cookies": cur_cookies,
            "cookies_exp": cur_exp,
            "rotated": rotated,
        }

    @staticmethod
    def reset_vm_http(
        cookies: dict,
        expires: dict | None = None,
        *,
        proxy: dict | None = None,
        timezone: str = "America/Los_Angeles",
        timeout: float = 45.0,
    ) -> dict:
        """Reset an account's Muse VM and provision a fresh standard VM purely over HTTP.

        Aborts safely before deleting the existing VM if Meta requires age verification
        (which would otherwise trap the account behind /access/verification) or if the VM is CVM.
        """
        from muse2api.store import EPHEMERAL_AUTH_COOKIES, clean_auth_cookies

        tz = str(timezone or "America/Los_Angeles").strip() or "America/Los_Angeles"
        deadline = time.monotonic() + max(15.0, float(timeout))
        cur_cookies, cur_exp = clean_auth_cookies(dict(cookies or {}), dict(expires or {}))

        def _hdrs(extra: dict | None = None) -> dict:
            h = {
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
                "Origin": "https://muse.ai",
                "Referer": "https://muse.ai/",
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
                "X-Hatch-Client-Timezone": tz,
                "Cookie": "; ".join(
                    f"{k}={v}" for k, v in cur_cookies.items()
                    if v and k not in EPHEMERAL_AUTH_COOKIES
                ),
            }
            if extra:
                h.update(extra)
            return h

        def _req(method: str, url: str, proxies: dict | None, *, json_body: dict | None = None,
                 req_timeout: float = 15.0, step: str = "request"):
            extra = {"Content-Type": "application/json"} if json_body is not None else None
            try:
                r = _muse_http_request(
                    method, url, headers=_hdrs(extra), json=json_body,
                    timeout=min(req_timeout, max(5.0, deadline - time.monotonic())),
                    allow_redirects=False, proxies=proxies,
                )
            except _http_request_errors() as exc:
                if proxy:
                    raise MuseProxyError(
                        f"Proxy request failed during {step} ({type(exc).__name__})"
                    ) from None
                raise MuseGenerationError(
                    f"Network request failed during {step} ({type(exc).__name__})"
                ) from None
            if proxy and r.status_code == 407:
                raise MuseProxyError(f"Proxy auth failed (HTTP 407) during {step}")
            MuseEngine._harvest_response_cookies(r, cur_cookies, cur_exp, ignore_deletions=True)
            if r.status_code == 401:
                raise MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
            return r

        with request_proxy_context(proxy) as proxy_options:
            proxies = proxy_options.get("proxies")

            # 1. Safety pre-check: refuse reset when Meta requires age verification (fail closed on errors).
            r_age = _req("GET", "https://muse.ai/api/hatch/age-verification/status", proxies,
                         req_timeout=12.0, step="age check")
            if r_age.status_code == 200:
                try:
                    age_j = r_age.json()
                except ValueError:
                    raise MuseGenerationError("Invalid age-verification response before reset") from None
                if isinstance(age_j, dict) and str(age_j.get("state") or "").upper() == "REQUIRED":
                    cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
                    raise MuseVmResetBlockedError(
                        "Account requires Meta age verification, reset aborted to protect workspace",
                        cur_cookies, cur_exp,
                    )
            elif r_age.status_code != 404:
                raise MuseGenerationError(
                    f"Age verification check failed (HTTP {r_age.status_code}), reset aborted"
                )

            # 2. Read live VM inventory.
            r_s1 = _req("GET", "https://muse.ai/api/session?vm_state=live", proxies,
                        req_timeout=15.0, step="session check")
            if r_s1.status_code != 200:
                raise MuseGenerationError(f"Muse returned HTTP {r_s1.status_code} on /api/session")
            try:
                s1 = r_s1.json()
            except ValueError:
                raise MuseGenerationError("Invalid non-JSON response on /api/session") from None
            if not isinstance(s1, dict):
                raise MuseGenerationError("Unexpected /api/session payload before reset")

            old_vm_id: str | None = None
            old_fqdn: str | None = None
            if s1.get("status") == "assigned":
                vm_type = str(s1.get("vm_type") or "hatch_vm")
                if vm_type == "hatch_cvm":
                    cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
                    raise MuseVmResetBlockedError(
                        "Confidential VM cannot be reset via HTTP, use Open Browser",
                        cur_cookies, cur_exp,
                    )
                old_vm_id = str(s1.get("vm_id") or "").strip() or None
                old_ep = str(s1.get("endpoint_url") or "").strip()
                old_fqdn = (
                    (urllib.parse.urlsplit(old_ep).hostname if old_ep else None)
                    or (f"{old_vm_id}.metaaivm.com" if old_vm_id else None)
                )
            elif s1.get("status") != "none":
                raise MuseGenerationError(f"Workspace status {s1.get('status')} is not eligible for reset")

            # 3. Destroy existing VM when one is assigned.
            vm_deleted = False
            if old_fqdn:
                r_rst = _req(
                    "POST", "https://muse.ai/api/hatch/reset-vm", proxies,
                    json_body={"fqdn": old_fqdn}, req_timeout=25.0, step="reset-vm",
                )
                if r_rst.status_code == 403:
                    refusal_code = ""
                    try:
                        rj = r_rst.json()
                        if isinstance(rj, dict):
                            refusal_code = str(rj.get("resetRefusal") or rj.get("code") or rj.get("error") or "")
                    except ValueError:
                        pass
                    cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
                    detail = f" ({refusal_code})" if refusal_code else ""
                    raise MuseVmResetBlockedError(f"Muse refused VM reset{detail}", cur_cookies, cur_exp)
                if r_rst.status_code != 200:
                    raise MuseGenerationError(f"VM reset failed (HTTP {r_rst.status_code})")
                try:
                    rj = r_rst.json()
                except ValueError:
                    rj = {}
                if not isinstance(rj, dict) or rj.get("success") is not True:
                    raise MuseGenerationError("VM reset acknowledgement missing")
                vm_deleted = True
                # Drop stale gateway/VM cookies so subsequent requests target the new VM.
                cur_cookies.pop("hatch_vml", None)
                cur_cookies.pop("hatch_gw", None)
                cur_exp.pop("hatch_vml", None)
                cur_exp.pop("hatch_gw", None)

            # 4. Provision a fresh standard VM via /api/hatch/lease-vm + /api/session polling.
            try:
                new_vm_id: str | None = None
                new_ep: str = ""
                vm_state: str = "UNKNOWN"
                time.sleep(1.0)
                r_post = _req("GET", "https://muse.ai/api/session?vm_state=live", proxies,
                              req_timeout=15.0, step="post-reset session")
                if r_post.status_code == 200:
                    try:
                        sp = r_post.json()
                    except ValueError:
                        sp = {}
                    if (
                        isinstance(sp, dict)
                        and sp.get("status") == "assigned"
                        and sp.get("vm_id")
                        and sp.get("vm_id") != old_vm_id
                    ):
                        new_vm_id = str(sp["vm_id"])
                        new_ep = str(sp.get("endpoint_url") or "")
                        vm_state = str(sp.get("vm_state") or "UNKNOWN")

                if not new_vm_id:
                    last_lease_err = ""
                    for attempt in range(3):
                        if time.monotonic() >= deadline:
                            break
                        r_lease = _req(
                            "POST", "https://muse.ai/api/hatch/lease-vm", proxies,
                            json_body={"vmType": "standard"}, req_timeout=20.0, step="lease-vm",
                        )
                        if r_lease.status_code == 200:
                            try:
                                lj = r_lease.json()
                            except ValueError:
                                lj = {}
                            if isinstance(lj, dict) and lj.get("status") == "assigned" and (lj.get("vmId") or lj.get("vmName")):
                                new_vm_id = str(lj.get("vmId") or lj.get("vmName")).strip()
                                new_ep = str(lj.get("gatewayUrl") or lj.get("endpoint_url") or "").strip()
                                break
                            last_lease_err = f"Unexpected lease response ({lj.get('status') if isinstance(lj, dict) else 'bad'})"
                        elif r_lease.status_code == 403:
                            # Inspect /access to tell the user whether the IP was geo-gated or verification is needed.
                            diag = "verification or region gate"
                            try:
                                r_acc = _req("GET", "https://muse.ai/access", proxies, req_timeout=10.0, step="access diagnose")
                                if r_acc.status_code == 200 and (
                                    '"isGeoGated":true' in r_acc.text
                                    or '\\"isGeoGated\\":true' in r_acc.text
                                    or "available in your country" in r_acc.text
                                ):
                                    diag = "proxy IP blocked by Muse region check"
                                elif r_acc.status_code in (301, 302, 303, 307, 308) and "/access/verification" in str(r_acc.headers.get("Location") or ""):
                                    diag = "Meta age verification required"
                            except Exception:  # noqa: BLE001
                                pass
                            raise MuseVmResetBlockedError(
                                f"New VM lease rejected (HTTP 403): {diag}",
                            )
                        else:
                            last_lease_err = f"HTTP {r_lease.status_code}"
                        if attempt < 2 and time.monotonic() + 1.5 < deadline:
                            time.sleep(1.5)

                    # Confirm via /api/session?vm_state=live (also harvests fresh hatch_vml cookie).
                    for idx in range(5):
                        if time.monotonic() >= deadline:
                            break
                        r_chk = _req("GET", "https://muse.ai/api/session?vm_state=live", proxies,
                                     req_timeout=12.0, step="confirm new VM")
                        if r_chk.status_code == 200:
                            try:
                                sc = r_chk.json()
                            except ValueError:
                                sc = {}
                            if (
                                isinstance(sc, dict)
                                and sc.get("status") == "assigned"
                                and sc.get("vm_id")
                                and sc.get("vm_id") != old_vm_id
                            ):
                                new_vm_id = str(sc["vm_id"])
                                new_ep = str(sc.get("endpoint_url") or new_ep)
                                vm_state = str(sc.get("vm_state") or "UNKNOWN")
                                break
                        if idx < 4 and time.monotonic() + 1.5 < deadline:
                            time.sleep(1.5)

                    if not new_vm_id:
                        raise MuseGenerationError(
                            f"Old VM deleted but new VM was not assigned ({last_lease_err or 'timeout'})"
                        )

                # 5. Wake the new VM and refresh hatch_vml.
                try:
                    _req(
                        "POST", "https://muse.ai/api/hatch/vm/wake", proxies,
                        json_body=build_vm_wake_payload(new_vm_id, trigger="mount"),
                        req_timeout=10.0, step="wake new VM",
                    )
                    r_fin = _req("GET", "https://muse.ai/api/session", proxies,
                                 req_timeout=12.0, step="final session check")
                    if r_fin.status_code == 200:
                        sf = r_fin.json()
                        if isinstance(sf, dict) and sf.get("status") == "assigned":
                            vm_state = str(sf.get("vm_state") or vm_state)
                            new_ep = str(sf.get("endpoint_url") or new_ep)
                except Exception:  # noqa: BLE001
                    pass
            except Exception as exc:
                cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
                exc.cookies = cur_cookies  # type: ignore[attr-defined]
                exc.cookies_exp = cur_exp  # type: ignore[attr-defined]
                if vm_deleted:
                    exc.vm_deleted = True  # type: ignore[attr-defined]
                raise

            cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
            return {
                "ok": True,
                "old_vm_id": old_vm_id,
                "new_vm_id": new_vm_id,
                "endpoint_url": new_ep or f"wss://{new_vm_id}.metaaivm.com/",
                "vm_state": vm_state,
                "timezone": tz,
                "cookies": cur_cookies,
                "cookies_exp": cur_exp,
            }

    @staticmethod
    def fetch_invite_http(cookies: dict, expires: dict | None = None,
                          proxy: dict | None = None) -> dict:
        """Fetch referral invite code and remaining uses from muse.ai/api/hatch/invite."""
        with request_proxy_context(proxy) as proxy_options:
            proxies = proxy_options.get("proxies")
            cur_cookies = dict(cookies or {})
            cur_exp = dict(expires or {})
            headers = {
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://muse.ai/",
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
                "Cookie": "; ".join(f"{k}={v}" for k, v in cur_cookies.items() if v),
            }
            try:
                r = _muse_http_request(
                    "GET",
                    "https://muse.ai/api/hatch/invite",
                    headers=headers,
                    timeout=15,
                    allow_redirects=False,
                    proxies=proxies,
                    proxy_retries=1,
                )
            except _http_request_errors() as exc:
                if proxy:
                    raise MuseProxyError(
                        _format_proxy_error("Proxy request failed", exc, ", check proxy or auth")
                    ) from None
                raise MuseGenerationError(
                    f"Network request to /api/hatch/invite failed ({type(exc).__name__})") from None
            if proxy and r.status_code == 407:
                raise MuseProxyError("Proxy auth failed (HTTP 407), check username/password")
            if r.status_code == 401:
                raise MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
            if r.status_code == 403:
                try:
                    err_j = r.json()
                except Exception:
                    err_j = None
                block = classify_auth_block_payload(err_j)
                if block:
                    b_reason, b_msg, b_url = block
                    raise MuseAuthError(b_msg, reason=b_reason, checkpoint_url=b_url)
            if r.status_code != 200:
                raise MuseGenerationError(f"Muse returned HTTP {r.status_code} on /api/hatch/invite, cookie not confirmed invalid")
            try:
                data = r.json()
            except ValueError:
                raise MuseGenerationError("Invalid non-JSON response on /api/hatch/invite") from None
            if not isinstance(data, dict):
                raise MuseGenerationError("Invalid response format on /api/hatch/invite")

            rotated = False
            for cname, cval, cexp in _iter_response_cookies(r):
                if cur_cookies.get(cname) != cval:
                    rotated = True
                cur_cookies[cname] = cval
                if cexp is not None:
                    cur_exp[cname] = cexp

            invite = {
                "invite_state": data.get("invite_state"),
                "code": data.get("code"),
                "invite_link": data.get("invite_link") or "https://muse.ai/join",
                "max_uses": data.get("max_uses"),
                "use_count": data.get("use_count"),
                "uses_remaining": data.get("uses_remaining"),
                "has_redeemed_invite_code": bool(data.get("has_redeemed_invite_code")),
                "title": data.get("title"),
                "subtitle": data.get("subtitle"),
                "share_text": data.get("share_text"),
                "reward": data.get("reward"),
                "checked_at": int(time.time()),
            }
            return {
                "ok": True,
                "invite": invite,
                "cookies": cur_cookies,
                "cookies_exp": cur_exp,
                "rotated": rotated,
            }

    _SUBSCRIPTION_ACTION_LOCK = threading.Lock()
    _SUBSCRIPTION_ACTION_ID = "40b8543b16fd341fb0eabb78dda06647b09e0e8472"
    _SUBSCRIPTION_ACTION_DISCOVERED_AT: float | None = None
    _SUBSCRIPTION_ACTION_DISCOVER_COOLDOWN = 300.0
    _SUBSCRIPTION_ACTION_RE = re.compile(
        r'createServerReference\)\("([a-f0-9]{20,80})"[^)]{0,200}"fetchSubscriptionAction"'
    )

    @staticmethod
    def _parse_subscription_quota(payload_text: str) -> dict | None:
        """Parse Muse Next.js Flight payload from fetchSubscriptionAction into a quota dict."""
        sub = None
        for ln in (payload_text or "").splitlines():
            if '"subscription"' not in ln:
                continue
            colon = ln.find(":")
            if colon < 0:
                continue
            try:
                obj = json.loads(ln[colon + 1:])
            except ValueError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("subscription"), dict):
                sub = obj["subscription"]
                break
        if not isinstance(sub, dict):
            return None

        out: dict = {"source": "http"}
        plan = (sub.get("usageRowLabel") or (sub.get("tier") or {}).get("name") or "").strip()
        if plan:
            out["plan"] = plan

        usage = sub.get("usage") if isinstance(sub.get("usage"), dict) else {}
        pct = usage.get("percentUsed")
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct <= 100:
            fv = float(pct)
            out["weekly_used_pct"] = int(fv) if fv.is_integer() else fv

        resets_at = usage.get("resetsAt")
        if isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool) and resets_at > 0:
            out["weekly_reset_at"] = int(resets_at)

        quota_status = usage.get("quotaStatus")
        if isinstance(quota_status, str) and quota_status.strip():
            out["quota_status"] = quota_status.strip()

        status_sub = (sub.get("statusSubtitle") or "").strip()
        if status_sub:
            m_reset = re.search(r'resets?\s+on\s+(.+)$', status_sub, re.I)
            if m_reset:
                out["weekly_reset"] = m_reset.group(1).strip()
        if "weekly_reset" not in out and "weekly_reset_at" in out:
            out["weekly_reset"] = time.strftime("%b %d", time.localtime(out["weekly_reset_at"]))

        topup_val = (sub.get("topupRowValueLabel") or "").strip()
        if topup_val:
            m_pct = re.search(r'(\d+(?:\.\d+)?)\s*%', topup_val)
            if m_pct:
                fv = float(m_pct.group(1))
                if 0 <= fv <= 100:
                    out["extra_used_pct"] = int(fv) if fv.is_integer() else fv
            m_left = re.search(r'\(([^)]+)\)', topup_val)
            if m_left:
                out["extra_left"] = m_left.group(1).strip()
            out["extra_expires"] = "never"
        elif isinstance(sub.get("topupBalance"), (int, float)) and sub.get("topupBalance") > 0:
            out["extra_expires"] = "never"

        out["found"] = "weekly_used_pct" in out
        return out

    @classmethod
    def _discover_subscription_action_id(cls, base_headers: dict, proxies: dict | None) -> str | None:
        """Scan muse.ai frontend chunks to recover fetchSubscriptionAction ID after a deploy."""
        now = time.monotonic()
        with cls._SUBSCRIPTION_ACTION_LOCK:
            last_at = cls._SUBSCRIPTION_ACTION_DISCOVERED_AT
            if last_at is not None and (now - last_at) < cls._SUBSCRIPTION_ACTION_DISCOVER_COOLDOWN:
                return None
            cls._SUBSCRIPTION_ACTION_DISCOVERED_AT = now
        try:
            home = _muse_http_request(
                "GET", "https://muse.ai/", headers=base_headers,
                timeout=12, allow_redirects=True, proxies=proxies,
            )
            if home.status_code != 200:
                return None
            scripts = sorted(set(re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', home.text)))
        except Exception:
            return None

        from concurrent.futures import ThreadPoolExecutor, as_completed
        found_id: str | None = None
        stop_ev = threading.Event()

        def _probe_chunk(path_str: str) -> str | None:
            if stop_ev.is_set():
                return None
            url = path_str if path_str.startswith("http") else (
                "https://muse.ai" + (path_str if path_str.startswith("/") else "/" + path_str)
            )
            try:
                jr = _muse_http_request("GET", url, headers=base_headers, timeout=8, proxies=proxies)
                if jr.status_code != 200 or "fetchSubscriptionAction" not in jr.text:
                    return None
                m = cls._SUBSCRIPTION_ACTION_RE.search(jr.text)
                if m:
                    stop_ev.set()
                    return m.group(1)
            except Exception:
                return None
            return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_probe_chunk, s) for s in scripts]
            for fut in as_completed(futs):
                try:
                    res = fut.result()
                except Exception:
                    continue
                if res:
                    found_id = res
                    break
        if found_id:
            with cls._SUBSCRIPTION_ACTION_LOCK:
                cls._SUBSCRIPTION_ACTION_ID = found_id
            log.info("[Quota API] Updated fetchSubscriptionAction ID: %s", found_id[:12])
        return found_id

    @classmethod
    def fetch_quota_http(cls, cookies: dict, expires: dict | None = None,
                         proxy: dict | None = None, timeout: float = 12.0) -> dict:
        """Fetch account quota and exact weekly resetsAt timestamp over HTTP without Chromium."""
        from muse2api.store import EPHEMERAL_AUTH_COOKIES, clean_auth_cookies
        with request_proxy_context(proxy) as proxy_options:
            proxies = proxy_options.get("proxies")
            cur_cookies, cur_exp = clean_auth_cookies(dict(cookies or {}), dict(expires or {}))
            cookie_hdr = "; ".join(
                f"{k}={v}" for k, v in cur_cookies.items()
                if v and k not in EPHEMERAL_AUTH_COOKIES
            )
            base_headers = {
                "User-Agent": MUSE_CHROME_UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Cookie": cookie_hdr,
            }

            def _call(action_id: str):
                hdrs = {
                    **base_headers,
                    "Accept": "text/x-component",
                    "Content-Type": "text/plain;charset=UTF-8",
                    "Next-Action": action_id,
                    "Origin": "https://muse.ai",
                    "Referer": "https://muse.ai/",
                    "Sec-Fetch-Dest": "empty",
                    "Sec-Fetch-Mode": "cors",
                    "Sec-Fetch-Site": "same-origin",
                    "Next-Router-State-Tree": "%5B%22%22%2C%7B%22children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%5D%7D%2Cnull%2Cnull%2Ctrue%5D",
                }
                try:
                    return _muse_http_request(
                        "POST", "https://muse.ai/", headers=hdrs,
                        data='[{"includeAgreement":true}]',
                        timeout=timeout, allow_redirects=False, proxies=proxies,
                        proxy_retries=1,
                    )
                except _http_request_errors() as exc:
                    if proxy:
                        raise MuseProxyError(
                            _format_proxy_error("Proxy request failed", exc, ", check proxy or auth")
                        ) from None
                    raise MuseGenerationError(
                        f"Network request to quota API failed ({type(exc).__name__})"
                    ) from None

            with cls._SUBSCRIPTION_ACTION_LOCK:
                action_id = cls._SUBSCRIPTION_ACTION_ID

            r = _call(action_id)
            if proxy and r.status_code == 407:
                raise MuseProxyError("Proxy auth failed (HTTP 407), check username/password")
            if r.status_code == 401:
                raise MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")

            parsed = cls._parse_subscription_quota(r.text) if r.status_code == 200 else None
            if not (parsed and parsed.get("found")):
                new_id = cls._discover_subscription_action_id(base_headers, proxies)
                if new_id and new_id != action_id:
                    r = _call(new_id)
                    if proxy and r.status_code == 407:
                        raise MuseProxyError("Proxy auth failed (HTTP 407), check username/password")
                    if r.status_code == 401:
                        raise MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
                    parsed = cls._parse_subscription_quota(r.text) if r.status_code == 200 else None

            if not (parsed and parsed.get("found")):
                raise MuseGenerationError(f"Quota API returned no valid usage (HTTP {r.status_code})")

            rotated = cls._harvest_response_cookies(r, cur_cookies, cur_exp, ignore_deletions=True)
            cur_cookies, cur_exp = clean_auth_cookies(cur_cookies, cur_exp)
            parsed["checked_at"] = int(time.time())
            return {
                "ok": True,
                "quota": parsed,
                "cookies": cur_cookies,
                "cookies_exp": cur_exp,
                "rotated": rotated,
            }

    def _apply_cookies(self, page: CDP, cookies: dict, expires: dict | None = None):
        """Inject cookies after clearing old account cookies for isolation; __Host- cookies omit domain per RFC and unknown expires are not fabricated."""
        from muse2api.store import EPHEMERAL_AUTH_COOKIES
        try:
            page.send("Network.clearBrowserCookies")
        except Exception:
            pass
        now = time.time()
        for name, value in cookies.items():
            if not value or name in EPHEMERAL_AUTH_COOKIES:
                continue
            exp = (expires or {}).get(name)
            exp_val = None
            if exp:
                try:
                    raw_exp = float(exp)
                    if raw_exp > 0:
                        exp_val = raw_exp if raw_exp > now + 300 else (now + 300)
                except (TypeError, ValueError):
                    exp_val = None
            if name.startswith("__Host-"):
                params = {
                    "name": name,
                    "value": value,
                    "url": "https://muse.ai/",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "sameSite": "Strict",
                }
                if exp_val is not None:
                    params["expires"] = exp_val
                try:
                    page.send("Network.setCookie", params)
                except Exception:  # noqa: BLE001
                    pass
                continue
            for dom in (".muse.ai", "muse.ai"):
                params = {
                    "name": name,
                    "value": value,
                    "domain": dom,
                    "path": "/",
                    "secure": True,
                }
                if exp_val is not None:
                    params["expires"] = exp_val
                try:
                    page.send("Network.setCookie", params)
                except Exception:  # noqa: BLE001
                    pass

    def read_cookies(self) -> dict[str, dict]:
        """Read cookies back from the current page (including httpOnly, inaccessible to page JS).

        Returns {name: {"value": ..., "expires": unix_seconds or -1}}.
        Used to sync refreshed cookies back into the account pool after generation.
        """
        if not self.page:
            return {}
        try:
            msg = self.page.send("Network.getCookies",
                                 {"urls": [self.cfg.site_url]}, timeout=20)
        except Exception:  # noqa: BLE001
            return {}
        out: dict[str, dict] = {}
        for c in (msg.get("result", {}).get("cookies") or []):
            name = c.get("name")
            if not name:
                continue
            try:
                exp = int(float(c.get("expires", -1)))
            except (TypeError, ValueError):
                exp = -1
            out[name] = {"value": c.get("value", ""), "expires": exp}
        return out

    def _wait_ws_ready(self, page: CDP, timeout: float = 15.0) -> bool:
        """Wait for muse.ai to finish React hydration and leave the Connecting... state."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                st = page.js("""(function(){
                    if (document.readyState !== 'complete') return 'loading';
                    if (!document.querySelector('textarea')) return 'no-ta';
                    var h = document.querySelector('[data-hatch-shell-hydration-state]');
                    if (h && h.getAttribute('data-hatch-shell-hydration-state') !== 'hydrated') return 'hydrating';
                    var b = document.body ? (document.body.innerText || '') : '';
                    if (b.indexOf('Connecting...') !== -1) return 'connecting';
                    // Empty composers may not render Send until text has been entered.
                    if (document.querySelector('textarea').disabled) return 'input-disabled';
                    return 'ready';
                })()""")
                if st == "ready":
                    return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def reset_thread(self, for_chat: bool = False):
        """Dismiss stray modals and ensure a clean session with an active WebSocket.
        For text-only chat (for_chat=True), reuse a clean warm page with few bubbles for fast replies."""
        if not self.page:
            return
        try:
            needs_nav = self.page.js("""(function(forChat){
                var d = document.querySelector('[role="dialog"]');
                if (d) {
                    // 优先点明确的关闭按钮；视频查看器里第一个按钮可能是「下载」，不能盲点
                    var c = d.querySelector('button[aria-label*="close" i], button[aria-label*="关闭"], [data-testid*="close" i]');
                    if (c) c.click();
                    else if (d.querySelector('video')) {
                        var t = document.activeElement || document.body;
                        t.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', code:'Escape', keyCode:27, which:27, bubbles:true, cancelable:true}));
                    } else {
                        var b = d.querySelector('button');
                        if (b) b.click();
                    }
                }
                var scope = document.querySelector('main,[class*="chat-scroll"],[class*="hatch-chat-scroll"]') || document.body;
                var bubbleCount = scope ? scope.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]').length : 0;
                var hasAtts = document.querySelectorAll('[data-testid^="hatch-chat-attachment-presentation-"]').length > 0;
                var hasStop = !!(document.querySelector('[data-testid="hatch-composer-stop-button"]')
                    || document.querySelector('button[aria-label*="Stop" i]')
                    || document.querySelector('button[aria-label*="停止"]'));
                var bodyTxt = document.body ? (document.body.innerText || '') : '';
                var hasStuck = bodyTxt.indexOf('Still sending') !== -1 || bodyTxt.indexOf('Connecting...') !== -1;
                if (hasStop || hasStuck || hasAtts) return true;
                if (forChat) {
                    return bubbleCount >= 24;
                }
                return (window.location.pathname !== '/thread/new') || bubbleCount > 0;
            })(%s)""" % ("true" if for_chat else "false"))
            if needs_nav:
                self.page.send("Page.navigate", {"url": "https://muse.ai/thread/new"})
                t_end = time.time() + 10.0
                while time.time() < t_end:
                    time.sleep(0.08)
                    ready = self.page.js("""(function(){
                        return document.readyState === 'complete'
                            && !!document.querySelector('textarea')
                            && document.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]').length === 0;
                    })()""")
                    if ready:
                        break
                self._wait_ws_ready(self.page, timeout=12.0)
        except Exception:
            pass

    # Set by the app: persist cookies that muse.ai rotated during an engine-side renewal.
    cookie_sink = None

    def _report_rotated_cookies(self, account_id, cookies: dict, expires: dict | None):
        sink = self.cookie_sink
        if not (sink and account_id and cookies):
            return
        try:
            sink(account_id, dict(cookies), dict(expires or {}))
        except Exception as e:  # noqa: BLE001
            log.warning("Failed to save rotated cookies for %s: %s", account_id, e)

    def ensure_page(self, cookies: dict, expires: dict | None = None, account_id: str | None = None):
        resolver = getattr(self, "proxy_resolver", None)
        local = self._ensure_local()
        # A lease snapshots routing; a concurrent config edit must never change its exit.
        proxy = copy.deepcopy(local.proxy_snapshot if hasattr(local, "proxy_snapshot")
                              else resolver(account_id) if resolver and account_id else None)
        if (self.page is not None
                and getattr(self._ensure_local(), "proxy_config", None) == proxy
                and (account_id is None or getattr(self, "current_acc_id", None) == account_id)):
            try:
                if self.page.js("!!document.querySelector('textarea')") and self._wait_ws_ready(self.page, timeout=8.0):
                    return self.page
            except Exception:
                pass
        self._close_page()
        # Only call /api/session on the main path if >10m since last HTTP renewal to avoid blocking every switch
        last_map = getattr(self, "_last_http_renew", None)
        if last_map is None:
            last_map = {}
            self._last_http_renew = last_map
        now_ts = time.time()
        if not account_id or (now_ts - last_map.get(account_id, 0) > 600):
            try:
                renewed = self.renew_session_http(cookies, expires, wake_vm=True,
                                                  **({"proxy": proxy} if proxy else {}))
                if renewed.get("cookies"):
                    cookies = renewed["cookies"]
                if renewed.get("cookies_exp"):
                    expires = renewed["cookies_exp"]
                if account_id:
                    last_map[account_id] = now_ts
            except (MuseAuthError, MuseProxyError):
                raise
            except MuseSessionUnavailable as e:
                if e.cookies:
                    cookies = e.cookies
                    expires = e.cookies_exp or expires
                    if e.rotated:
                        self._report_rotated_cookies(account_id, cookies, expires)
                if account_id:
                    last_map[account_id] = now_ts
                log.warning("Pre-renew /api/session returned no workspace (loading page with %s cookies): %s",
                            "rotated" if e.rotated else "existing", e)
            except Exception as e:
                log.warning("Pre-renew /api/session failed (continuing browser load): %s", e)

        page = self._open_page(proxy=proxy) if proxy else self._open_page()
        self.page = page  # Cleanup must also own pages that never become ready.
        self._ensure_local().proxy_config = proxy
        self._apply_cookies(page, cookies, expires)
        page.send("Page.navigate", {"url": "https://muse.ai/thread/new"})
        _raw_lw = getattr(self.cfg, "login_wait", None)
        login_wait = 60.0 if _raw_lw is None else float(_raw_lw)
        if login_wait > 20.0:
            first_wait = min(45.0, login_wait * 0.5)
            if self._wait_ws_ready(page, timeout=first_wait):
                self.current_acc_id = account_id
                return page
            try:
                early_body = (page.js("document.body ? document.body.innerText.slice(0,1200) : ''") or "").lower()
            except Exception:
                early_body = ""
            try:
                raw_early_url = page.js("window.location.href")
                early_url = raw_early_url if isinstance(raw_early_url, str) else ""
            except Exception:
                early_url = ""
            fast_fail = (
                (proxy and re.search(r"err_(?:proxy|tunnel)|proxy authentication|代理认证失败", early_body, re.I))
                or bool(classify_browser_block_page(early_url, early_body))
                or bool(re.search(r"log in|sign in|create an account|登录|use another account", early_body))
            )
            if not fast_fail:
                rest_wait = max(15.0, login_wait - first_wait)
                log.warning("muse.ai initial navigation not ready after %.0fs, retrying Page.navigate (remaining budget %.0fs)...",
                            first_wait, rest_wait)
                try:
                    page.send("Page.navigate", {"url": "https://muse.ai/thread/new"})
                except Exception:
                    pass
                if self._wait_ws_ready(page, timeout=rest_wait):
                    self.current_acc_id = account_id
                    return page
        elif self._wait_ws_ready(page, timeout=login_wait):
            self.current_acc_id = account_id
            return page
        try:
            body = (page.js("document.body ? document.body.innerText.slice(0,1200) : ''") or "").lower()
        except Exception:
            body = ""
        try:
            raw_url = page.js("window.location.href")
            page_url = raw_url if isinstance(raw_url, str) else ""
        except Exception:
            page_url = ""
        self._close_page()
        if proxy and re.search(r"err_(?:proxy|tunnel)|proxy authentication|代理认证失败", body, re.I):
            raise MuseProxyError("Browser proxy connection failed, check node or auth")
        if "connecting..." in body:
            raise MuseGenerationError("Muse gateway timed out, switching account")
        page_block = classify_browser_block_page(page_url, body)
        if page_block:
            b_reason, b_msg = page_block
            raise MuseAuthError(b_msg, reason=b_reason)
        # Distinguish an expired session from a page that never became ready.
        if re.search(r"log in|sign in|create an account|登录|use another account", body):
            raise MuseAuthError("Signed out by Muse, please sign in again")
        raise MuseGenerationError("Muse page load timed out, session not confirmed invalid")

    def close_current_page(self):
        """Explicitly release the current thread's page and isolated browser context."""
        self._close_page()

    def refresh(self, cookies: dict, expires: dict | None = None, account_id: str | None = None):
        self._close_page()
        return self.ensure_page(cookies, expires, account_id=account_id)

    # ---------------- Quota Query (Settings Panel) ----------------
    # muse.ai quota appears under bottom Settings menu -> Settings -> General -> Usage, e.g.:
    #   Free plan
    #   Weekly limit resets on Sep 30
    #   1% used
    #   Additional tokens / Never expires / 0% used (2B tokens left)
    def _click_point(self, x: int, y: int):
        for t in ("mousePressed", "mouseReleased"):
            self.page.send("Input.dispatchMouseEvent",
                           {"type": t, "x": x, "y": y,
                            "button": "left", "clickCount": 1})

    _CLICK_JS = (
        "(function(){var sel=%s;"
        "var b=[...document.querySelectorAll(sel)]"
        ".filter(function(x){return x.offsetParent!==null;})[0];"
        "if(!b)return null;var r=b.getBoundingClientRect();"
        "return JSON.stringify({x:Math.round(r.x+r.width/2),"
        "y:Math.round(r.y+r.height/2)});})()")

    _QUOTA_SETTINGS_JS = r"""(() => {
        const visible = e => e.getClientRects().length > 0
            && getComputedStyle(e).visibility !== 'hidden';
        const labels = ['Settings', '設定', '设置'];
        const b = [...document.querySelectorAll('[data-testid="hatch-dock-more"]')].find(visible)
            || [...document.querySelectorAll('button,[role=button]')].find(e =>
                visible(e) && labels.includes((e.getAttribute('aria-label') || '').trim()));
        if (!b) return null;
        const r = b.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()"""

    _QUOTA_MENU_JS = r"""(() => {
        const visible = e => e.getClientRects().length > 0
            && getComputedStyle(e).visibility !== 'hidden';
        const labels = ['Settings', '設定', '设置'];
        const exact = e => labels.includes((e.textContent || '').trim());
        // Menu items include a shortcut suffix (for example 設定Ctrl+,).
        const b = [...document.querySelectorAll('[role=menuitem]')].find(e =>
            visible(e) && (exact(e) || [...e.querySelectorAll('span,div')].some(exact)))
            || [...document.querySelectorAll('[role=menu] button,[role=menu] span,[role=menu] div')]
                .find(e => visible(e) && exact(e));
        if (!b) return null;
        const r = b.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()"""

    _QUOTA_DIALOG_JS = r"""(() => {
        const d = [...document.querySelectorAll('[role=dialog],[aria-modal=true]')]
            .find(e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden');
        return d ? (d.innerText || '') : '';
    })()"""

    def _quota_click(self, expr: str, error: str, timeout: float = 8.0):
        deadline = time.monotonic() + timeout
        while True:
            raw = self.page.js(expr)
            if raw:
                pt = json.loads(raw)
                self._click_point(pt['x'], pt['y'])
                return
            if time.monotonic() >= deadline:
                raise MuseGenerationError(error)
            time.sleep(0.15)

    def _dismiss_quota_ui(self):
        # A failed lookup can leave a menu open; clean up menus and dialogs.
        for _ in range(2):
            for typ in ('keyDown', 'keyUp'):
                self.page.send('Input.dispatchKeyEvent',
                               {'type': typ, 'key': 'Escape', 'code': 'Escape',
                                'windowsVirtualKeyCode': 27, 'nativeVirtualKeyCode': 27})
            time.sleep(0.1)  # Let the UI finish closing before the next interaction.

    def quota(self, cookies: dict, expires: dict | None = None,
              account_id: str | None = None) -> dict:
        """Read one account's quota in a fresh, disposable browser context."""
        # Muse's Settings menu can remain in a half-closed React state after a read.
        # A disposable context is slower, but prevents consecutive reads from
        # inheriting stale UI and keeps account cookies strictly isolated.
        self._close_page()
        try:
            self.ensure_page(cookies, expires, account_id=account_id)
            self._quota_click(self._QUOTA_SETTINGS_JS, 'Settings trigger not found on Muse page')
            self._quota_click(self._QUOTA_MENU_JS, 'Settings menu item not found on Muse page')
            deadline = time.monotonic() + 12.0
            while True:
                parsed = self._parse_quota(self.page.js(self._QUOTA_DIALOG_JS) or '')
                if parsed['found']:
                    return parsed
                if time.monotonic() >= deadline:
                    raise MuseGenerationError('Could not read quota from Muse, kept previous cache')
                time.sleep(0.2)
        finally:
            self._close_page()

    @staticmethod
    def _parse_quota(txt: str) -> dict:
        """Parse English, traditional Chinese and simplified Chinese usage text."""
        normalized = unicodedata.normalize('NFKC', txt or '')
        lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]
        # Avoid unrelated account/profile text before the Usage section.
        start = next((i + 1 for i, ln in enumerate(lines)
                      if ln.lower() in ('usage', '用量', '使用量')), 0)
        lines = lines[start:]
        end = next((i for i, ln in enumerate(lines)
                    if ln.lower() in ('language', '语言', '語言')), len(lines))
        lines = lines[:end]
        out: dict = {'raw': '\n'.join(lines[:40])}
        for ln in lines:
            if re.fullmatch(r'.{1,60}?(?:\s+plan|計劃|计划|方案)', ln, re.I):
                out['plan'] = ln
                break
        text = '\n'.join(lines)
        reset = re.search(r'Weekly limit resets? on ([^\n]+)', text, re.I)
        if not reset:
            reset = re.search(
                r'(?:每(?:週|周|星期)|週|周)(?:上限|限額|限额|額度|额度)'
                r'(?:會|会|將|将)?(?:於|于|在)\s*([^\n]+?)\s*(?:重設|重置)', text)
        if reset:
            out['weekly_reset'] = reset.group(1).strip()

        extra_at = next((i for i, ln in enumerate(lines) if re.match(
            r'^(?:(?:Additional|Extra)\s+tokens|(?:額外|额外)(?:的)?(?:符元|符記|代幣|代币|令牌|憑證|凭证|tokens))',
            ln, re.I)), len(lines))

        def percentage(line):
            m = re.search(r'(\d+(?:\.\d+)?)\s*%\s*(?:used\b|已(?:使)?用)', line, re.I)
            if not m:
                m = re.search(r'已(?:使)?用\s*(\d+(?:\.\d+)?)\s*%', line)
            if not m:
                return None
            value = float(m.group(1))
            if not 0 <= value <= 100:
                return None
            return int(value) if value.is_integer() else value

        for ln in lines[:extra_at]:
            value = percentage(ln)
            if value is not None:
                out['weekly_used_pct'] = value
                break
        for ln in lines[extra_at:]:
            value = percentage(ln)
            if value is not None:
                out['extra_used_pct'] = value
                left = re.search(r'\(([^)]+)\)', ln)
                if left:
                    out['extra_left'] = left.group(1).strip()
                break
        if re.search(r'Never expires|永不過期|永不过期', text, re.I):
            out['extra_expires'] = 'never'
        # A plan label alone is not a successful quota read. Preserve old cache.
        out['found'] = 'weekly_used_pct' in out
        return out

    # ---------------- Attachments (Generated Outputs) ----------------
    _ATT_JS = (
        "(function(){"
        "var list = []; var seen = new Set();"
        "function addEl(el, tid){"
        "  if(!el || seen.has(el)) return;"
        "  seen.add(el);"
        "  if(el.closest('form, [class*=chat-user-bubble], [class*=\"group/msg\"]')) return;"
        "  var v = el.querySelector('video:not([data-hatch-avatar-layer])') || ((el.tagName === 'VIDEO' && !el.hasAttribute('data-hatch-avatar-layer')) ? el : null);"
        "  var img = el.querySelector('img') || (el.tagName === 'IMG' ? el : null);"
        "  var vw = el.querySelector('[data-hatch-video-wrapper=\"true\"]') || ((el.getAttribute && el.getAttribute('data-hatch-video-wrapper') === 'true') ? el : null);"
        "  var isVid = (tid || '').includes('video') || !!v || !!vw;"
        "  var primary = isVid ? (v || img) : (img || v);"
        "  var src = primary ? (primary.currentSrc || primary.src || '') : '';"
        "  var wrap = el.querySelector('[data-hatch-video-wrapper]');"
        "  if(src && !seen.has(src)){"
        "    seen.add(src);"
        "    list.push({"
        "      tid: tid || el.getAttribute('data-testid') || (isVid ? 'video' : 'image'),"
        "      hasVideo: !!v,"
        "      hasVideoWrapper: !!vw,"
        "      posterSrc: (vw && vw.getAttribute('data-hatch-video-poster')) || '',"
        "      hasImg: !!img,"
        "      src: src,"
        "      vSrc: v ? (v.currentSrc || v.src || '') : '',"
        "      iSrc: img ? (img.currentSrc || img.src || '') : '',"
        "      w: primary ? (primary.videoWidth || primary.naturalWidth || 0) : 0,"
        "      h: primary ? (primary.videoHeight || primary.naturalHeight || 0) : 0,"
        "      videoWrapper: !!wrap,"
        "      videoReady: wrap ? (wrap.getAttribute('data-hatch-video-ready') || '') : '',"
        "      label: (wrap || el).getAttribute('aria-label') || ''"
        "    });"
        "  }"
        "}"
        "document.querySelectorAll('[data-testid^=\"hatch-chat-attachment-presentation-\"]').forEach(function(a){ addEl(a, a.getAttribute('data-testid')); });"
        "document.querySelectorAll('div[class*=\"hatch-agent-bubble-bg\"] img, div[class*=\"hatch-agent-bubble-bg\"] video:not([data-hatch-avatar-layer])').forEach(function(m){"
        "  var s = m.currentSrc || m.src || '';"
        "  if(s && !s.includes('avatar') && !s.includes('emoji')) addEl(m.parentElement || m, 'agent-media');"
        "});"
        "return JSON.stringify(list);"
        "})()"
    )

    def attachments(self) -> list[dict]:
        try:
            raw = self.page.js(self._ATT_JS)
            return json.loads(raw) if raw else []
        except Exception:  # noqa: BLE001
            return []

    # ---------------- Send ----------------
    # Verify both that text entered the composer and that the Send button rendered.
    # Send only renders when React state holds text, proving React received the input (not just a DOM value edit).
    _SEND_BUTTON_JS = r"""(function(){
        function visible(e){
            return e.getClientRects().length > 0
                && getComputedStyle(e).visibility !== 'hidden';
        }
        var ta = document.activeElement;
        if (!ta || !ta.matches('textarea') || !visible(ta)) {
            ta = Array.from(document.querySelectorAll('textarea')).find(visible);
        }
        if (!ta) return null;
        var label = /^(?:send(?:\s+message)?|发送(?:消息)?|發送(?:訊息)?|傳送(?:訊息)?|送出)$/i;
        var testId = /^(?:hatch-composer-send-button|composer-send-button|send-button)$/i;
        function isSend(b){
            // The Send button itself uses the bg-chat-user-bubble color class.
            // Exclude message containers, not buttons carrying that color token.
            if (!visible(b) || b.closest('aside,nav,[role="navigation"],'
                + 'div[class*="chat-user-bubble"],div[class*="group/msg"],'
                + 'div[class*="hatch-chat-groupable-bubble"]')) return false;
            return label.test((b.getAttribute('aria-label') || '').trim())
                || testId.test((b.getAttribute('data-testid') || '').trim())
                || label.test((b.innerText || '').trim());
        }
        // Search the nearest composer first. Never search the whole document:
        // a history preview may itself contain "send", "Resend" or "Send feedback".
        for (var r = ta.parentElement; r && r !== document.body; r = r.parentElement) {
            var b = Array.from(r.querySelectorAll('button,[role="button"]')).find(isSend);
            if (b) return b;
            if (r.matches('form,main,[role="main"]')) break;
        }
        return null;
    })()"""
    _SEND_DISABLED_JS = (
        "b.disabled || b.matches(':disabled')"
        " || b.getAttribute('aria-disabled') === 'true' || b.closest('[inert]')"
    )
    _SEND_STATE_JS = (
        "(function(){var ta=document.querySelector('textarea');"
        "var b=" + _SEND_BUTTON_JS + ";"
        "return JSON.stringify({v:ta?ta.value:'',btn:b?("
        + _SEND_DISABLED_JS + "?2:1):0});})()"
    )
    _CLICK_SEND_JS = (
        "(function(){var b=" + _SEND_BUTTON_JS + ";"
        "if(!b)return 'no-button';"
        "if(" + _SEND_DISABLED_JS + ")return 'disabled';"
        "b.click();return 'clicked';})()"
    )

    def _send(self, prompt: str):
        # 1. Scroll textarea into view center and give it real focus
        try:
            self.page.js("""(function(){
                var ta = document.querySelector('textarea');
                if (ta) {
                    ta.scrollIntoView({block: 'center', inline: 'nearest'});
                    ta.focus();
                }
            })()""")
        except Exception:
            pass
        time.sleep(0.1)

        rect = self.page.js(
            "(function(){var t=document.querySelector('textarea');if(!t)return null;"
            "var r=t.getBoundingClientRect();"
            "return JSON.stringify({x:Math.round(r.left+r.width/2),"
            "y:Math.round(r.top+r.height/2)});})()")
        if not rect:
            raise MuseGenerationError("Chat input not found on page")
        c = json.loads(rect)
        for t in ("mousePressed", "mouseReleased"):
            self.page.send("Input.dispatchMouseEvent",
                           {"type": t, "x": c["x"], "y": c["y"],
                            "button": "left", "clickCount": 1})
        time.sleep(0.1)

        # Trigger React 18 prototype setter plus input/change events to sync the Send button state
        # (for 100KB+ contexts like DeepSeek/Codex, prototype setter runs in <1s vs. slow char-by-char Input.insertText)
        _SETTER_JS = (
            "(function(t){var ta=document.querySelector('textarea');"
            "if(!ta) return 0;"
            "ta.focus();"
            "var s=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
            "s.call(ta,t);"
            "ta.dispatchEvent(new Event('input',{bubbles:true}));"
            "ta.dispatchEvent(new Event('change',{bubbles:true}));"
            "return (ta.value||'').length;})(%s)")
        val_len = self.page.js(_SETTER_JS % json.dumps(prompt)) or 0
        if not val_len and len(prompt) < 500:
            self.page.send("Input.insertText", {"text": prompt})
            self.page.js(_SETTER_JS % json.dumps(prompt))

        # Wait for the Send button to become ready and click it
        clicked = "no-button"
        t_deadline = time.time() + 3.0
        while time.time() < t_deadline:
            res = self._click_send()
            if res == "clicked":
                clicked = "clicked"
                break
            time.sleep(0.08)

        if clicked != "clicked":
            # Fallback: Ctrl+Enter or plain Enter
            for combo in ({"modifiers": 1}, {}):
                for t in ("keyDown", "char", "keyUp"):
                    params = {"type": t, "key": "Enter", "code": "Enter",
                              "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
                              "modifiers": combo.get("modifiers", 0)}
                    if t == "char":
                        params["text"] = "\r"
                        params["unmodifiedText"] = "\r"
                    self.page.send("Input.dispatchKeyEvent", params)
                time.sleep(1.0)
                try:
                    if self.page.js("!(document.querySelector('textarea')||{value:''}).value"):
                        clicked = "enter-sent"
                        break
                except Exception:
                    pass
        time.sleep(0.3)
        return clicked

    def _composer_unsent(self) -> str:
        """Describe unsent items still sitting in the composer (attachments/text); empty string means empty or unreadable."""
        try:
            n = int(self.page.js(self._ATTACHED_COUNT_JS) or 0)
            t = int(self.page.js("(document.querySelector('textarea')||{value:''}).value.length") or 0)
        except Exception:  # noqa: BLE001
            return ""
        parts = []
        if n:
            parts.append("%d attachment(s)" % n)
        if t:
            parts.append("%d prompt chars" % t)
        return ", ".join(parts)

    def _click_send(self) -> str:
        """Click the composer Send button without re-entering text; clicking alone does not guarantee upstream delivery."""
        try:
            return str(self.page.js(self._CLICK_SEND_JS))
        except Exception:  # noqa: BLE001
            return "error"

    # ---------------- Wait for Generation ----------------
    def _last_attachment(self) -> dict | None:
        atts = self.attachments()
        return atts[-1] if atts else None

    def _scroll_bottom(self):
        """Scroll chat to the bottom, preferring known scroll containers over scanning the whole DOM."""
        try:
            self.page.js(
                "(function(){"
                "var cands=[...document.querySelectorAll("
                "'[class*=\"chat-scroll\"],[class*=\"hatch-chat-scroll\"],main,[class*=\"overflow-y-auto\"],[class*=\"overflow-y-scroll\"]')];"
                "var best=null,bestH=0;"
                "for(var i=0;i<cands.length;i++){var e=cands[i];"
                "if(e.scrollHeight>e.clientHeight+100&&e.scrollHeight>bestH){best=e;bestH=e.scrollHeight;}}"
                "if(best)best.scrollTop=best.scrollHeight;"
                "var s=document.scrollingElement||document.body;"
                "s.scrollTop=s.scrollHeight;"
                "var el=document.querySelector('textarea');"
                "if(el)el.scrollIntoView({block:'end'});return 1;})()")
        except Exception:  # noqa: BLE001
            pass

    def _wait_attachment(self, baseline_src: str, timeout: int, expect: str,
                         on_progress=None, base_agent_cnt: int = 0,
                         base_att_cnt: int = 0, stop_event=None, baseline_sources=None) -> dict | None:
        baseline_sources = set(baseline_sources or ()) | {baseline_src}
        deadline = time.time() + timeout
        t_start = time.time()
        stable_src, stable_n = "", 0
        last_txt, txt_stable = "", 0
        refusal_last, refusal_stable = "", 0
        quota_last, quota_stable = "", 0
        seen_stop = False
        previous_state = None
        last_activity = t_start
        progress_sent = 0
        resent = False
        viewer_retry_at = 0.0
        option_clicks = 0
        option_txt, option_stable = "", 0
        option_retry_at = 0.0
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise MuseGenerationError("Client disconnected, task stopped")
            time.sleep(0.6)
            self._scroll_bottom()
            atts = self.attachments()
            # Match attachments strictly by expected type; never downgrade video requests to a poster image
            matching_atts = []
            for a in atts:
                tid = (a.get("tid") or "").lower()
                has_video = bool(a.get("hasVideo"))
                has_video_wrapper = bool(a.get("hasVideoWrapper"))
                src = a.get("src") or ""
                v_src = a.get("vSrc") or ""
                poster_src = a.get("posterSrc") or a.get("iSrc") or ""
                if expect == "video":
                    # Matching "video" in tid is insufficient: muse labels data-testid as
                    # ...-presentation-video before <video> mounts, so primary = v || img
                    # falls back to a still poster img. Accept only true video sources
                    # (vSrc, hasVideo, or video file extension). Since 2026-12-13 chat only
                    # renders a poster (data-hatch-video-wrapper) until the lightbox opens,
                    # so collect those as candidates and extract the real source from the viewer.
                    is_match = (
                        has_video
                        or bool(v_src)
                        or src.endswith((".mp4", ".webm", ".mov"))
                        or bool(a.get("videoWrapper"))
                    )
                else:
                    is_match = ("image" in tid) or (not has_video and not a.get("videoWrapper") and not src.endswith((".mp4", ".webm", ".mov")))
                if is_match:
                    matching_atts.append(a)

            att = matching_atts[-1] if matching_atts else None
            if att:
                src = att.get("src") or ""
                v_src = att.get("vSrc") or ""
                w = att.get("w", 0) or 0
                h = att.get("h", 0) or 0
                # Never return a still poster image (blob:/https:) as the finished video output
                check_src = (v_src if v_src else (src if src.endswith((".mp4", ".webm", ".mov")) else "")) if expect == "video" else src
                if check_src and check_src not in baseline_sources:
                    if w > 0 and h > 0:
                        return att
                    if check_src == stable_src:
                        stable_n += 1
                    else:
                        stable_src, stable_n = check_src, 0
                    if stable_n >= 1:
                        return att
                elif (expect == "video" and not check_src and att.get("videoWrapper")
                      and src and src not in baseline_sources
                      and time.time() >= viewer_retry_at):
                    # Chat shows poster only: open the viewer to get the real <video> source instead of returning the poster.
                    viewer_retry_at = time.time() + 20.0
                    resolved = self._open_video_viewer(src)
                    if resolved:
                        found = dict(att)
                        found.update({"vSrc": resolved["src"], "w": resolved["w"],
                                      "h": resolved["h"], "viewer": True})
                        return found
            elapsed = time.time() - t_start
            cur_cnt = base_agent_cnt
            cur_txt = ""
            has_stop = False
            tail = ""
            try:
                st_raw = self.page.js("""(function(){
                    var bs=[].slice.call(document.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]'))
                        .filter(function(b){return /hatch-agent-bubble-bg/.test(b.className||'');});
                    var lastTxt = bs.length ? (bs[bs.length-1].innerText||'').trim() : '';
                    var hasStop = !!(document.querySelector('[data-testid="hatch-composer-stop-button"]')
                        || document.querySelector('button[aria-label*="Stop" i]')
                        || document.querySelector('button[aria-label*="停止"]'));
                    var tail = document.body ? (document.body.innerText||'').slice(-1200) : '';
                    return JSON.stringify({cnt: bs.length, txt: lastTxt, stop: hasStop, tail: tail,
                        path: location.pathname || '', href: location.href || ''});
                })()""")
                st = json.loads(st_raw) if st_raw else {}
            except Exception:
                st = {}
            tail = st.get("tail") or ""
            cur_cnt = int(st.get("cnt") or 0)
            cur_txt = st.get("txt") or ""
            has_stop = bool(st.get("stop"))
            path = st.get("path") or ""
            seen_stop = seen_stop or has_stop
            state = (cur_cnt, cur_txt, len(atts), has_stop, path)
            if previous_state is None or state != previous_state:
                last_activity = time.time()
                previous_state = state

            if on_progress:
                milestone = 25 if seen_stop else 20
                if cur_cnt > base_agent_cnt:
                    milestone = 40
                if milestone > progress_sent:
                    try:
                        on_progress(milestone)
                        progress_sent = milestone
                    except Exception:
                        pass

            # If no reply arrives after 25s and attachments/text remain in the composer, the message was never sent.
            # Retry clicking Send once; if still unsent at 60s, raise so the outer loop rotates accounts instead of waiting 10m.
            if elapsed > 25.0 and cur_cnt == base_agent_cnt:
                unsent = self._composer_unsent()
                if unsent and not resent:
                    resent = True
                    log.warning("Prompt still sitting in composer %.0fs after send (%s), clicking Send again", elapsed, unsent)
                    self._click_send()
                elif unsent and elapsed > 60.0:
                    raise MuseGenerationError("Prompt remained unsent in composer (%s), switching account" % unsent)

            if re.search(r"额度不足|积分不足|out of credits|达到上限|token limit", tail, re.I):
                raise MuseQuotaExhaustedError("Account quota exhausted")
            # A Stop button is also shown for messages never acknowledged by the gateway.
            if elapsed > 30.0 and cur_cnt == base_agent_cnt and re.search(
                    r"Still sending|Delivery not confirmed|正在发送|未确认送达", tail, re.I):
                raise MuseGenerationError("Prompt delivery not confirmed by Muse, retrying")

            # When a session has no MuseGate video link, muse replies with text and channel option buttons
            # (wait for MuseGate vs. use built-in channel once). Automatically click the built-in channel option for video tasks.
            if (expect == "video" and option_clicks < 3 and cur_cnt > base_agent_cnt
                    and cur_txt and not has_stop and len(atts) <= base_att_cnt
                    and not self._media_quota_exhausted(cur_txt)):
                if cur_txt == option_txt:
                    option_stable += 1
                else:
                    option_txt, option_stable = cur_txt, 0
                if option_stable >= 3 and time.time() >= option_retry_at:
                    option_retry_at = time.time() + 3.0
                    clicked = self._click_builtin_option()
                    if clicked:
                        option_clicks += 1
                        option_txt, option_stable = "", 0
                        last_txt, txt_stable = "", 0
                        refusal_last, refusal_stable = "", 0
                        log.info("[Video Channel] Assistant offered channel options, auto-clicked: %s", clicked)
            else:
                option_txt, option_stable = "", 0

            refusal_source = cur_txt if cur_cnt > base_agent_cnt else (
                tail if seen_stop and not has_stop and elapsed > 20.0 else "")
            refusal = self._media_refusal_text(refusal_source, expect)
            if refusal and not has_stop and len(atts) <= base_att_cnt:
                if refusal == refusal_last:
                    refusal_stable += 1
                else:
                    refusal_last, refusal_stable = refusal, 0
                if refusal_stable >= 4 and elapsed > 8.0:
                    raise MuseModelRefusalError(self._summarize_model_error(refusal, kind="refusal"))
            else:
                refusal_last, refusal_stable = "", 0

            if cur_cnt > base_agent_cnt and cur_txt and not has_stop and len(atts) <= base_att_cnt:
                # Fast-fail when Muse explicitly says this account's rolling quota is exhausted
                # (including "auto-generate after quota resets" replies that would otherwise stall 600s).
                if self._media_quota_exhausted(cur_txt):
                    if cur_txt == quota_last:
                        quota_stable += 1
                    else:
                        quota_last, quota_stable = cur_txt, 0
                    if quota_stable >= 3 and elapsed > 5.0:
                        raise MuseQuotaExhaustedError(self._summarize_model_error(cur_txt, kind="quota"))
                else:
                    quota_last, quota_stable = "", 0

                # Media-status text can precede a real attachment; do not fail on it.
                is_media_report = self._media_status_pending(cur_txt)
                if not is_media_report:
                    if cur_txt == last_txt:
                        txt_stable += 1
                    else:
                        last_txt, txt_stable = cur_txt, 0
                    if txt_stable >= 15 and elapsed > 8.0:
                        if self._media_quota_exhausted(cur_txt):
                            raise MuseQuotaExhaustedError(self._summarize_model_error(cur_txt, kind="quota"))
                        if self._media_service_busy(cur_txt):
                            raise MuseServiceBusyError(self._summarize_model_error(cur_txt, kind="busy"))
                        if self._DISPLAY_ERROR_RE.search(cur_txt):
                            raise MuseGenerationError(
                                f"Muse display/formatting error: {self._clean_model_text(cur_txt, 160)}"
                            )
                        raise MuseModelRefusalError(self._summarize_model_error(cur_txt, kind="text_only"))
                else:
                    txt_stable = 0
            else:
                txt_stable = 0
                quota_last, quota_stable = "", 0

            # Muse accepted the click but never created a thread. Requiring a completed
            # Stop-button lifecycle, an idle page, no messages/attachments and /thread/new
            # avoids treating ordinary long video rendering as failure.
            if (expect == "video" and seen_stop and not has_stop
                    and path.rstrip("/").endswith("/thread/new")
                    and cur_cnt <= base_agent_cnt and len(atts) <= base_att_cnt
                    and elapsed >= 180.0 and time.time() - last_activity >= 90.0):
                raise MuseGenerationError("Muse did not start video thread, aborted early")
        return None

    # ---------------- Video Viewer / Channel Options ----------------
    # Since 2026-12-13 muse chat video attachments render only a poster (data-hatch-video-ready="false"
    # containing an <img>); the playable <video> mounts inside the role=dialog viewer. Open the viewer
    # and wait for a real playable <video> source so posters are never delivered as videos.
    _OPEN_VIDEO_VIEWER_JS = r"""(function(src){
      var img=[...document.querySelectorAll('img')].find(function(m){return (m.currentSrc||m.src||'')===src;});
      if(!img) return 'no-poster';
      var box=img.closest('[data-testid^="hatch-chat-attachment-presentation-"]');
      var b=img.closest('button,[role=button]');
      if(!b||!box||!box.contains(b)) return 'no-button';
      if(b.disabled||b.getAttribute('aria-disabled')==='true') return 'disabled';
      b.click(); return 'clicked';
    })(%s)"""
    _VIEWER_VIDEO_JS = r"""(function(stale){
      var best=null;
      document.querySelectorAll('video').forEach(function(v){
        var s=v.currentSrc||v.src||'';
        if(!s||stale.indexOf(s)!==-1) return;
        // 只认查看器对话框里的视频：聊天缩略图和侧栏历史预览里的 <video> 都不算
        if(!v.closest('[role=dialog],[aria-modal=true]')) return;
        if(!(v.videoWidth>0)||!(v.videoHeight>0)) return;
        if(!(v.duration>0)||!isFinite(v.duration)) return;
        var area=v.videoWidth*v.videoHeight;
        if(!best||area>best.area) best={src:s,w:v.videoWidth,h:v.videoHeight,area:area,dur:v.duration};
      });
      return JSON.stringify(best);
    })(%s)"""
    _DIALOG_VIDEO_SRCS_JS = (
        "JSON.stringify([].slice.call(document.querySelectorAll("
        "'[role=dialog] video,[aria-modal=true] video')).map(function(v){"
        "return v.currentSrc||v.src||'';}))"
    )

    def _open_video_viewer(self, poster_src: str, timeout: float = 25.0) -> dict | None:
        """Click a video poster and wait in the viewer for a playable <video>; close and return None on failure."""
        if not self.page:
            return None
        # Ignore stale video sources left over from an earlier open viewer
        try:
            stale_raw = self.page.js(self._DIALOG_VIDEO_SRCS_JS)
            stale = json.loads(stale_raw) if stale_raw else []
        except Exception:  # noqa: BLE001
            stale = []
        try:
            opened = self.page.js(self._OPEN_VIDEO_VIEWER_JS % json.dumps(poster_src))
        except Exception as exc:  # noqa: BLE001
            opened = "error: %s" % type(exc).__name__
        if opened != "clicked":
            log.warning("Video attachment has poster only and viewer failed to open (%s)", opened)
            return None
        best, stable = None, 0
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.5)
            try:
                raw = self.page.js(self._VIEWER_VIDEO_JS % json.dumps(stale))
                cur = json.loads(raw) if raw else None
            except Exception:  # noqa: BLE001
                cur = None
            if not cur:
                continue
            if best and cur["src"] == best["src"]:
                stable += 1
            else:
                best, stable = cur, 0
            if stable >= 2:     # Same video source stayed stable for ~1s: ready to extract
                break
        if not best:
            self._close_viewer()
            log.warning("No playable video appeared in viewer, continuing to wait")
            return None
        return best

    _BUILTIN_OPTION_JS = r"""(function(){
      var bs=[].slice.call(document.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]'))
        .filter(function(b){return /hatch-agent-bubble-bg/.test(b.className||'');});
      if(!bs.length) return '';
      var last=bs[bs.length-1];
      function txt(e){return (e.innerText||e.textContent||'').replace(/\s+/g,' ').trim();}
      var cands=[].slice.call(last.querySelectorAll(
        'button,a,[role="button"],[role="option"],[role="menuitem"],[tabindex]'));
      var hits=cands.filter(function(e){
        var t=txt(e);
        if(!t||t.length>160) return false;
        if(!e.getClientRects().length) return false;
        if(/MuseGate|不接|没接|待生成清单|拒绝|不要用|不用内置|额度恢复|耗尽|用完/.test(t)) return false;
        return /内置|built[-\s]?in/i.test(t);
      });
      // 只点最深的命中元素，避免点到包住选项的大容器
      var best=hits.filter(function(e){return !hits.some(function(o){return o!==e&&e.contains(o);});})[0];
      if(!best) return '';
      if(best.disabled||best.getAttribute('aria-disabled')==='true') return 'disabled';
      var r=best.getBoundingClientRect();
      best.click();
      return JSON.stringify({t:txt(best), x:r.left+r.width/2, y:r.top+r.height/2});
    })()"""
    _ACTIVITY_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'))"
        ".filter(function(b){return /hatch-agent-bubble-bg/.test(b.className||'');});"
        "var lastTxt=bs.length?(bs[bs.length-1].innerText||''):'';"
        "var stop=!!(document.querySelector('[data-testid=\"hatch-composer-stop-button\"]')"
        "||document.querySelector('button[aria-label*=\"Stop\" i]')"
        "||document.querySelector('button[aria-label*=\"停止\"]'));"
        "return JSON.stringify({cnt:bs.length,len:lastTxt.length,stop:stop});})()"
    )

    def _click_builtin_option(self) -> str:
        """Click a built-in channel option in the assistant bubble if present; return clicked label or empty string."""
        if not self.page:
            return ""
        try:
            before = self.page.js(self._ACTIVITY_JS) or ""
            raw = self.page.js(self._BUILTIN_OPTION_JS) or ""
        except Exception as exc:  # noqa: BLE001
            log.debug("builtin option click: %s", exc)
            return ""
        if not raw or raw == "disabled":
            return ""
        try:
            info = json.loads(raw)
        except Exception:  # noqa: BLE001
            return ""
        label = (info.get("t") or "").strip()
        time.sleep(1.5)
        try:
            after = self.page.js(self._ACTIVITY_JS) or ""
        except Exception:  # noqa: BLE001
            after = before
        if after == before and info.get("x") is not None:
            # JS click did not trigger React handler: dispatch a real mouse click at the coordinates
            try:
                for kind in ("mousePressed", "mouseReleased"):
                    self.page.send("Input.dispatchMouseEvent",
                                   {"type": kind, "x": info["x"], "y": info["y"],
                                    "button": "left", "clickCount": 1})
            except Exception as exc:  # noqa: BLE001
                log.debug("builtin option real click: %s", exc)
            time.sleep(1.0)
        return label or "built-in channel"

    _ERR_TAG_RE = re.compile(
        r"\[MUSE_ERR:(QUOTA_7D|QUOTA_24H|QUOTA|REGION|BUSY|POLICY)\]", re.I
    )

    @classmethod
    def _parse_err_tag(cls, text: str) -> str:
        """Return explicit [MUSE_ERR:...] code only when exactly one distinct code appears."""
        found = ""
        for m in cls._ERR_TAG_RE.finditer(text or ""):
            code = m.group(1).upper()
            if found and found != code:
                return ""
            found = code
        return found

    @classmethod
    def _clean_model_text(cls, text: str, limit: int = 480) -> str:
        # Strip Muse internal widget markup and error tags before persisting errors or account notes.
        clean = re.sub(r"\[\[hatch_widget:[^\]]*\]\]", "", text or "")
        clean = re.sub(r"\[\[hatch_widge.*$", "", clean)
        clean = cls._ERR_TAG_RE.sub(" ", clean)
        clean = re.sub(r"\s+", " ", clean).strip()
        return clean[:limit]

    _QUOTA_EXHAUSTED_RE = re.compile(
        r"(?:(?:滚动\s*24\s*小时|近\s*7\s*天|7\s*天内?|本周|每周)[^。！？!?\n]{0,40}(?:已耗尽|耗尽|已用完|用完|用尽|已?达到?上限|上限|已满|不足|限额|耗尽周期|同一额度周期|没法|无法|不能|没能|恢复后)|"
        r"(?:视频|内置视频|图片|媒体|生成)?(?:通道|额度|配额|限额|积分)[^。！？!?\n]{0,24}(?:已耗尽|已用完|用尽|已?达到?上限|已满|不足|仍在耗尽周期)|"
        r"额度恢复后(?:再|自动)?(?:生成|交付|重试|处理)|"
        r"(?:今日|今天|24\s*小时|每日|每天|近\s*7\s*天|7\s*天|本周|每周)[^。！？!?\n]{0,18}(?:额度|配额|次数|限额)[^。！？!?\n]{0,14}(?:耗尽|用完|已?达到?上限|上限|已满|不足)|"
        r"返回了?限额|仍在耗尽周期|仍在同一额度周期|没有重复探额度|不再重复探额度|"
        r"(?:rolling\s*24[\s-]*h(?:our)?|daily|24[\s-]*h(?:our)?|7[\s-]*days?|last\s*7\s*days?|weekly)\s*(?:video\s*)?(?:quota|usage|limit|allowance|credits?)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|reached|used\s*up|exceeded|depleted)|"
        r"(?:video\s*)?(?:quota|usage|limit|allowance)\s*(?:for\s*the\s*)?(?:last\s*7\s*days?|past\s*7\s*days?|past\s*24\s*hours?)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|reached|used\s*up|exceeded|depleted)|"
        r"(?:quota|usage\s*limit)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|exceeded|reached|depleted|used\s*up)|"
        r"\b(?:video|media|image)_(?:daily|weekly)_budget_exhausted\b|\bbudget_exhausted\b|"
        r"out\s*of\s*(?:credits?|quota|usage)|\blimit\s*(?:has\s*been\s*)?reached\b|"
        r"\brate[\s-]*limit(?:ed|s)?\b|(?:http|status|error|code)\s*429\b|too\s+many\s+requests)",
        re.I,
    )
    _DISPLAY_ERROR_RE = re.compile(
        r"this message couldn['’]t be displayed|"
        r"message formatting couldn['’]t load|"
        r"\bscheduled\s+task\b|\bview\s+scheduled\s+task\b",
        re.I,
    )
    _QUOTA_EXHAUSTED_NOUN_RE = re.compile(
        r"(?:额度|配额|限额|积分|額度|配額|限額|積分|"
        r"\b(?:quota|usage|limit|allowance|credits?|cap)\b|"
        r"hạn\s*mức|han\s*muc|giới\s*hạn|gioi\s*han|hạn\s*ngạch|định\s*mức|mức\s*dùng|tín\s*dụng|"
        r"lượt\s*(?:tạo|dùng|video|ảnh|miễn\s*phí)|luot\s*(?:tao|dung|video)|"
        r"上限|クォータ|クレジット|利用枠|生成枠|回数制限|"
        r"한도|할당량|크레딧|사용량|"
        r"cuota|límite|créditos|limite|crédits|kontingent|лимит|квота|โควต้า|ขีดจำกัด|kuota|batas)",
        re.I,
    )
    _QUOTA_EXHAUSTED_STATE_RE = re.compile(
        r"(?:已?耗尽|已?用完|用尽|已?达到?上限|已满|仍在耗尽周期|已耗盡|已用完|達到上限|已滿|"
        r"\b(?:exhausted|exceeded|depleted|used\s*up|out\s*of|ran\s*out|reached|capped|no\s+(?:remaining|more|left))\b|"
        r"(?:http|status|error|code)\s*429\b|too\s+many\s+requests|"
        r"đã\s*hết|da\s*het|hết\s*(?:hạn\s*mức|giới\s*hạn|lượt|quota|usage|credit|tín\s*dụng|rồi)|"
        r"het\s*(?:han\s*muc|gioi\s*han|luot|quota|usage)|cạn(?:\s*kiệt)?|"
        r"chạm\s*(?:trần|ngưỡng|giới\s*hạn|hạn\s*mức|mốc)|cham\s*(?:tran|nguong|gioi\s*han|han\s*muc)|"
        r"đạt\s*(?:tới\s*)?(?:giới\s*hạn|hạn\s*mức|mức\s*tối\s*đa)|vượt\s*(?:quá\s*)?(?:giới\s*hạn|hạn\s*mức)|"
        r"dùng\s*hết|sử\s*dụng\s*hết|không\s*còn\s*(?:lượt|hạn\s*mức|quota|credit|tín\s*dụng)|"
        r"(?:đợi|chờ|khi)\s*(?:hạn\s*mức|giới\s*hạn|quota|usage)\s*(?:hồi|mở|reset|làm\s*mới|khôi\s*phục)|"
        r"(?:chờ|đợi)\s*(?:reset|hồi\s*lại|khôi\s*phục|mở\s*lại)\s*(?:hạn\s*mức|quota|lượt)|"
        r"達し|使い切|枯渇|超過|残高不足|소진|도달|초과|다\s*사용|"
        r"agotad|alcanzad|excedid|esgotad|atteint|épuisé|erreicht|erschöpft|aufgebraucht|"
        r"исчерпан|достигнут|превышен|habis|tercapai|หมด|เต็ม)",
        re.I,
    )
    _QUOTA_EXHAUSTED_7D_RE = re.compile(
        r"近\s*7\s*天|7\s*天|7\s*日|本周|每周|本週|每週|last\s*7\s*days?|past\s*7\s*days?|7[\s-]*days?|weekly|this\s*week|"
        r"7\s*ngày|7\s*ngay|hàng\s*tuần|tuần\s*này|tuan\s*nay|theo\s*tuần|"
        r"7日間|週間|7일|주간|7\s*días?|semanal|7\s*jours?|hebdomadaire|7\s*tage|wöchentlich|7\s*дн|недел|7\s*วัน|7\s*hari",
        re.I,
    )
    _QUOTA_EXHAUSTED_24H_RE = re.compile(
        r"滚动\s*24\s*小时|24\s*小时|24\s*小時|今日|今天|每日|每天|24[\s-]*h(?:ours?|rs?)?|rolling\s*24|daily|today|"
        r"24\s*giờ|24\s*gio|24g|hôm\s*nay|hom\s*nay|hàng\s*ngày|theo\s*ngày|"
        r"24時間|本日|24시간|오늘|24\s*horas?|diario|24\s*heures?|quotidien|24\s*stunden|täglich|24\s*час|ежеднев|24\s*ชั่วโมง|24\s*jam",
        re.I,
    )
    _REGION_WORD_RE = re.compile(
        r"国家|地区|國家|地區|\b(?:country|region|location|geo[\s-]*block(?:ed)?)\b|"
        r"quốc\s*gia|quoc\s*gia|khu\s*vực|khu\s*vuc|vùng(?:\s*lãnh\s*thổ)?|địa\s*lý|vị\s*trí|"
        r"地域|国|국가|지역|país|región|região|pays|région|land|страна|регион|ประเทศ|ภูมิภาค|negara|wilayah",
        re.I,
    )
    _REGION_UNSUPPORTED_RE = re.compile(
        r"不支持|不可用|无法|受限|不支援|無法|\b(?:not\s*available|unavailable|not\s*supported|unsupported|restricted|blocked|geo[\s-]*block(?:ed)?)\b|"
        r"không\s*(?:được\s*)?hỗ\s*trợ|khong\s*(?:duoc\s*)?ho\s*tro|chưa\s*(?:được\s*)?hỗ\s*trợ|không\s*khả\s*dụng|bị\s*chặn|bị\s*hạn\s*chế|"
        r"非対応|利用できません|サポートされてい|利用不可|지원하지\s*않|이용할\s*수\s*없|"
        r"no\s*(?:está\s*|esta\s*|se\s*)?(?:disponible|admitid|soportad)|não\s*(?:está\s*|esta\s*)?(?:disponível|suportad)|(?:non|n['’]est\s*pas)\s*(?:disponible|prise?\s*en\s*charge)|"
        r"nicht\s*(?:verfügbar|unterstützt)|не\s*поддерживается|недоступ|ไม่รองรับ|tidak\s*(?:didukung|tersedia)",
        re.I,
    )
    _POLICY_WORD_RE = re.compile(
        r"违规|政策|安全(?:策略|检查|审查|检测)|不允许|違規|不允許|"
        r"(?:(?:视频|图片|图像|媒体)(?:生成)?服务|生成服务|安全策略?|内容审核|风控|安全)(?:拦截|屏蔽|过滤)|"
        r"content\s*policy|safety\s*(?:policy|filter|guidelines?|check|review|system)|"
        r"blocked\s+by\s+(?:the\s+|a\s+)?(?:[\w']+\s+){0,4}safety|policy\s*violation|\bnot\s*allowed\b|"
        r"vi\s*phạm|vi\s*pham|chính\s*sách(?:\s*nội\s*dung)?|bộ\s*lọc\s*an\s*toàn|tiêu\s*chuẩn\s*an\s*toàn|không\s*được\s*phép|"
        r"ポリシー違反|安全性ポリシー|정책\s*위반|안전\s*정책|política\s*de\s*contenido|politique\s*de\s*contenu|inhaltsrichtlinie|политик[аи]\s*безопасности",
        re.I,
    )
    _MEDIA_NEG_RE = re.compile(
        r"(?:未|没(?:有)?|无法|不能|未能)[^。！？!?\n]{0,16}(?:生成|制作|提供|完成)|"
        r"(?:生成|制作|渲染|处理)[^。！？!?\n]{0,12}(?:失败|未成功)|"
        r"\b(?:not|never|hasn['’]t|wasn['’]t|isn['’]t)\s+(?:(?:be|been|successfully)\s+){0,3}"
        r"(?:generated|created|completed|ready)|"
        r"\b(?:no|without)\s+(?:video|clip|image|picture|animation)\b"
        r"[^.\n]{0,60}\b(?:generated|created|ready)|"
        r"\b(?:failed|cannot|can['’]t|could not|couldn['’]t|unable to)\b"
        r"[^.\n]{0,60}\b(?:generat(?:e|ed|ing)|creat(?:e|ed|ing)|render|provide|video|image)\b|"
        r"\b(?:video|image|render|upload)\b[^.\n]{0,32}\bfailed\b|"
        r"(?:chưa|không|chẳng)\s*(?:có\s*file|tạo\s*được|thể\s*tạo|thể\s*giao|thành\s*công|xuất\s*được)|"
        r"(?:tạo|dựng|xuất|render)[^.!?\n]{0,24}(?:thất\s*bại|bị\s*lỗi|không\s*thành\s*công|bị\s*từ\s*chối|bị\s*chặn)|"
        r"đã\s*thử\s*tạo[^.!?\n]{0,40}(?:nhưng|song|tuy\s*nhiên|không|thất\s*bại|lỗi)",
        re.I,
    )

    @classmethod
    def _media_quota_exhausted(cls, text: str) -> bool:
        if cls._parse_err_tag(text) in ("QUOTA_7D", "QUOTA_24H", "QUOTA"):
            return True
        clean = cls._clean_model_text(text, limit=2000)
        if not clean:
            return False
        if cls._QUOTA_EXHAUSTED_RE.search(clean):
            return True
        return bool(cls._QUOTA_EXHAUSTED_NOUN_RE.search(clean) and cls._QUOTA_EXHAUSTED_STATE_RE.search(clean))

    @classmethod
    def _media_region_blocked(cls, text: str) -> bool:
        if cls._parse_err_tag(text) == "REGION":
            return True
        clean = cls._clean_model_text(text, limit=2000)
        return bool(clean and cls._REGION_WORD_RE.search(clean) and cls._REGION_UNSUPPORTED_RE.search(clean))

    @classmethod
    def _media_policy_rejected(cls, text: str) -> bool:
        if cls._parse_err_tag(text) == "POLICY":
            return True
        clean = cls._clean_model_text(text, limit=2000)
        return bool(clean and cls._POLICY_WORD_RE.search(clean))

    @classmethod
    def _streaming_quota_ready(cls, text: str) -> bool:
        if cls._parse_err_tag(text) in ("QUOTA_7D", "QUOTA_24H", "QUOTA"):
            return True
        if not cls._media_quota_exhausted(text):
            return False
        clean = cls._clean_model_text(text, limit=2000)
        if cls._QUOTA_EXHAUSTED_7D_RE.search(clean) or cls._QUOTA_EXHAUSTED_24H_RE.search(clean):
            return True
        return len(clean) >= 60 or any(ch in clean for ch in ("。", "！", "\n")) or ". " in clean

    @classmethod
    def _is_negative_media_reply(cls, text: str) -> bool:
        return bool(cls._DISPLAY_ERROR_RE.search(text or "") or cls._MEDIA_NEG_RE.search(text or ""))

    @classmethod
    def _media_status_pending(cls, text: str) -> bool:
        """A success claim can precede an attachment; it is never delivery proof."""
        if (
            cls._media_quota_exhausted(text)
            or cls._media_region_blocked(text)
            or cls._media_policy_rejected(text)
            or cls._media_service_busy(text)
            or cls._is_negative_media_reply(text)
        ):
            return False
        return bool(re.search(
            r"\.(?:webp|png|jpe?g|mp4|webm)|imagine_media|deliverable|"
            r"generated\s+.*image|verified\s+generated|artifact|"
            r"(?:开始|正在|已在|正在为你|已提交|已经开始|直接)(?:为你)?(?:生成|制作|渲染|处理)|"
            r"(?:已(?:按|以|用|收到)|正在(?:按|以|用|为)|我(?:来|直接)?(?:按|以|用)|按这张)[^。！？!?\n]{0,48}(?:生成|制作|渲染)(?!提示词|文案|脚本|大纲|分镜|清单|列表)(?![^。！？!?\n]{0,16}[？?])|"
            r"(?:生成|渲染|制作)完成后(?:我会|将|直接)?(?:发|发送|传|提供|交付)|"
            r"(?:start(?:ed|ing)?|working\s+on|generating|rendering)\s+(?:(?:your|the|a|an)\s+)?(?:\S+\s+){0,3}(?:video|clip|image|animation)|"
            r"(?:i['’]?ll|will)\s+(?:send|post|share|deliver)\s+(?:the\s+)?(?:finished\s+|final\s+)?(?:video|clip|image)|"
            r"(?:^|[。.!！\n])\s*我?已经?按照?[^，,。.!！？?；;\n]{1,48}(?:作为|用作)"
            r"(?:第一帧|首帧)(?:参考图)?(?:生成了?|开始生成)(?:视频)?(?=\s*(?:[，,。.!！；;]|$))|"
            r"^(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)(?:[，。！\s]|$)|"
            r"(?:视频|影片|短片|图片|图像)[^。！？!?\n]{0,40}"
            r"(?:已(?:经)?(?:成功)?生成|生成(?:成功|好了|完毕|完成)|已(?:经)?完成|做好了)|"
            r"(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)"
            r"[^。！？!?\n]{0,32}(?:视频|影片|短片|图片|图像)|"
            r"\b(?:video|clip|image|picture|animation)\b[^.\n]{0,60}"
            r"\b(?:generated|created|rendered|completed|ready)\b|"
            r"\b(?:generated|created|rendered|completed)\b[^.\n]{0,32}"
            r"\b(?:video|clip|image|picture|animation)\b|"
            r"(?:đang|bắt\s*đầu|đã\s*bắt\s*đầu)\s*(?:tạo|dựng|xuất|render)\s*(?:video|clip|ảnh|hình)|"
            r"(?:video|clip|ảnh)\s*(?:đang\s*được\s*(?:tạo|dựng|xử\s*lý)|đã\s*(?:tạo|dựng)\s*xong)|"
            r"(?:tạo|dựng|render)\s*xong\s*(?:mình|tôi)?\s*sẽ\s*gửi|"
            r"(?:đã\s*gửi\s*tạo|khi\s*có\s*file\s*(?:mình|tôi)?\s*sẽ\s*gửi|xong\s*(?:mình|tôi)?\s*(?:sẽ\s*)?gửi)|"
            r"(?:動画|ビデオ|画像)[^。\n]{0,20}(?:生成|作成|レンダリング)(?:して|中|開始|完了)|"
            r"(?:영상|비디오|이미지)[^.\n]{0,20}(?:생성|제작|렌더링)\s*(?:중|시작|완료)|"
            r"(?:estoy\s*)?(?:generando|creando|renderizando)\s*(?:el\s*|tu\s*|un\s*)?(?:video|vídeo|clip|imagen)|"
            r"(?:gerando|criando|renderizando)\s*(?:o\s*|seu\s*|um\s*)?(?:vídeo|video|imagem)|"
            r"(?:en\s*train\s*de\s*)?(?:générer|créer)\s*(?:la\s*|une\s*|votre\s*)?(?:vidéo|image)|"
            r"(?:erstelle|generiere)\s*(?:das\s*|ein\s*|dein\s*)?(?:video|bild)|"
            r"(?:создаю|генерирую|рендерю)\s*(?:видео|ролик|изображение)|"
            r"กำลัง(?:สร้าง|เรนเดอร์|ทำ)(?:วิดีโอ|คลิป|ภาพ|รูป)|"
            r"(?:sedang\s*)?(?:membuat|menghasilkan|merender)\s*(?:video|klip|gambar)", text, re.I))

    # Muse's agent reports its own media-backend outages in prose, e.g.
    # e.g. 503 media overload / service temporarily unavailable / video service is overloaded.
    _SERVICE_BUSY_RE = re.compile(
        r"(?:\b50[234]\b|过载|超载|繁忙|拥挤|"
        r"(?:服务|接口|后端|那边)[^。！？!?\n]{0,12}(?:暂时)?(?:不可用|无法使用|出错|返回(?:了)?(?:错误|不可用))|"
        r"暂时不可用|暂不可用|"
        r"\boverload(?:ed)?\b|\btemporarily unavailable\b|\bservice unavailable\b|"
        r"\b(?:service|server|backend)\b[^.\n]{0,40}\b(?:unavailable|down|busy|error)\b|"
        r"quá\s*tải|qua\s*tai|tạm\s*(?:thời\s*)?(?:không\s*khả\s*dụng|bận|gián\s*đoạn|lỗi)|"
        r"(?:máy\s*chủ|dịch\s*vụ|hệ\s*thống|kênh\s*(?:tạo\s*)?(?:video|ảnh|tích\s*hợp|nội\s*bộ))[^.!?\n]{0,36}"
        r"(?:đang\s*)?(?:quá\s*tải|bận|tạm\s*(?:thời\s*)?(?:không\s*khả\s*dụng|lỗi|gián\s*đoạn)|gặp\s*(?:lỗi|sự\s*cố))|"
        r"過負荷|混雑|一時的に利用でき|과부하|일시적으로\s*사용할\s*수\s*없|"
        r"sobrecargad|temporalmente\s*no\s*disponible|surchargé|überlastet|перегруж|временно\s*недоступ|kelebihan\s*beban)",
        re.I)
    # Content/policy/region problems are not transient even if the reply also says "try again".
    _SERVICE_BUSY_EXCLUDE_RE = re.compile(
        r"国家|地区|國家|地區|country|region|quốc\s*gia|khu\s*vực|vùng|"
        r"违规|政策|policy|安全|safety|不允许|not allowed|vi\s*phạm|chính\s*sách|"
        r"额度|积分|credits?\b|quota|上限|limit reached|hạn\s*mức|giới\s*hạn|cuota|한도|クォータ|квота|kuota",
        re.I)

    @classmethod
    def _media_service_busy(cls, text: str) -> bool:
        """True only when the reply blames a temporary outage of Muse's media service."""
        if cls._parse_err_tag(text) == "BUSY":
            return True
        if cls._media_quota_exhausted(text) or cls._media_region_blocked(text):
            return False
        clean = cls._clean_model_text(text, limit=2000)
        if not clean or cls._SERVICE_BUSY_EXCLUDE_RE.search(clean):
            return False
        return bool(cls._SERVICE_BUSY_RE.search(clean))

    @classmethod
    def _media_refusal_text(cls, text: str, expect: str) -> str:
        """Return only an explicit media refusal line, never an arbitrary page tail."""
        if not text:
            return ""
        tag = cls._parse_err_tag(text)
        if tag in ("REGION", "POLICY"):
            clean = cls._clean_model_text(text, limit=420)
            # Preserve structured tag so downstream _summarize_model_error keeps the exact cause.
            return f"[MUSE_ERR:{tag}] {clean}" if clean else f"[MUSE_ERR:{tag}]"
        patterns = [
            r"^(?:没生成成|视频没生成成功|视频未生成成功|视频生成失败)[^\n]{0,240}"
            r"(?:国家|地区|country|region)[^\n]{0,160}(?:不支持|不可用|无法|not available|unavailable|not supported)",
            r"^(?:could not|couldn't|cannot|can't|unable to)[^\n]{0,120}video[^\n]{0,160}"
            r"(?:country|region|not available|unavailable|not supported)",
        ] if expect == "video" else [
            r"^(?:图片没生成成功|图片未生成成功|图片生成失败|无法生成图片)",
            r"^(?:could not|couldn't|cannot|can't|unable to)[^\n]{0,120}image",
        ]
        for line in reversed((text or "").splitlines()):
            clean = cls._clean_model_text(line, limit=420)
            if not clean:
                continue
            if any(re.search(pattern, clean, re.I) for pattern in patterns) or (
                cls._REGION_WORD_RE.search(clean) and cls._REGION_UNSUPPORTED_RE.search(clean)
            ):
                return clean
        return ""

    @staticmethod
    def _with_verbatim_detail(prefix: str, clean: str) -> str:
        short = (clean or "")[:420]
        if not short or short.lower() == prefix.lower():
            return prefix
        if short.lower().startswith(f"{prefix.lower()}:"):
            return short
        return f"{prefix}: {short}"

    @classmethod
    def _summarize_model_error(cls, text: str, kind: str = "text_only") -> str:
        """Keep pool-internal errors concise and preserve verbatim Muse text for customer-facing failures."""
        tag = cls._parse_err_tag(text)
        clean = cls._clean_model_text(text, limit=2000)
        if kind == "busy" or tag == "BUSY":
            return "Muse media service overloaded (503)"
        if tag == "QUOTA_7D":
            return "7-day video limit reached"
        if tag == "QUOTA_24H":
            return "24h video limit reached"
        if kind == "quota" or tag == "QUOTA" or cls._media_quota_exhausted(clean):
            if cls._QUOTA_EXHAUSTED_7D_RE.search(clean):
                return "7-day video limit reached"
            if cls._QUOTA_EXHAUSTED_24H_RE.search(clean):
                return "24h video limit reached"
            return "Video quota reached"
        if tag == "REGION" or cls._media_region_blocked(clean):
            return "Region or IP not supported by Muse"
        if tag == "POLICY" or cls._media_policy_rejected(clean):
            return cls._with_verbatim_detail("Prompt rejected by Muse content policy", clean)
        if cls._media_service_busy(clean):
            return "Muse media service overloaded (503)"
        if re.search(
            r"(?:正在|已收到|收到|已开始|已按|我来按|全新文生视频|直接生成中)[^。]{0,60}(?:生成|制作|渲染|视频|brief|首帧)",
            clean,
            re.I,
        ):
            return cls._with_verbatim_detail("Muse acknowledged without returning media", clean)
        if clean:
            return cls._with_verbatim_detail("Muse returned text only", clean)
        return "Muse returned text only without media"

    # ---------------- Byte Extraction ----------------
    _EXTRACT_JS = r"""
    (async function(src, expect){
      try{
        var u = src;
        if(!u) return JSON.stringify({ok:false,err:'no-media-src'});
        var r = await fetch(u);
        if(!r.ok) return JSON.stringify({ok:false,err:'media-http-'+r.status});
        var b = await r.blob();
        var ab = await b.arrayBuffer();
        var bytes = new Uint8Array(ab);
        var s = '';
        for(var i=0; i<bytes.length; i+=65536){
          s += String.fromCharCode.apply(null, bytes.subarray(i, i+65536));
        }
        return JSON.stringify({ok:true, mime:b.type||'', size:b.size, url:u, b64:btoa(s)});
      }catch(e){
        return JSON.stringify({ok:false, err:String(e)});
      }
    })(%s, %s)
    """

    # ---------------- Text / Code Chat ----------------
    _AGENT_TEXT_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'));"
        "for(var i=bs.length-1;i>=0;i--){"
        "var cs=bs[i].className||'';"
        "if(/hatch-agent-bubble-bg/.test(cs))return bs[i].innerText||'';}"
        "return '';})()"
    )
    _USER_COUNT_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'));"
        "var n=0;for(var i=0;i<bs.length;i++){"
        "if(/chat-user-bubble/.test(bs[i].className||''))n++;}"
        "return String(n);})()"
    )
    _AGENT_COUNT_JS = (
        "(function(){"
        "var bs=[].slice.call(document.querySelectorAll("
        "'div[class*=\"hatch-chat-groupable-bubble\"]'));"
        "var n=0;for(var i=0;i<bs.length;i++){"
        "if(/hatch-agent-bubble-bg/.test(bs[i].className||''))n++;}"
        "return String(n);})()"
    )
    _POLL_CHAT_JS = (
        "(function(){"
        "var cands=[...document.querySelectorAll("
        "'[class*=\"chat-scroll\"],[class*=\"hatch-chat-scroll\"],main,[class*=\"overflow-y-auto\"],[class*=\"overflow-y-scroll\"]')];"
        "var best=null,bestH=0;"
        "for(var i=0;i<cands.length;i++){var e=cands[i];"
        "if(e.scrollHeight>e.clientHeight+100&&e.scrollHeight>bestH){best=e;bestH=e.scrollHeight;}}"
        "if(best)best.scrollTop=best.scrollHeight;"
        "var scope=document.querySelector('main,[class*=\"chat-scroll\"],[class*=\"hatch-chat-scroll\"]')||document.body;"
        "var bs=[].slice.call(scope.querySelectorAll('div[class*=\"hatch-chat-groupable-bubble\"]'))"
        ".filter(function(b){return /hatch-agent-bubble-bg/.test(b.className||'');});"
        "var nonEmpty=bs.filter(function(b){return ((b.innerText||'').trim().length)>0;});"
        "var txt=nonEmpty.length?(nonEmpty[nonEmpty.length-1].innerText||'').trim():'';"
        "var stop=!!(document.querySelector('[data-testid=\"hatch-composer-stop-button\"]')"
        "||document.querySelector('button[aria-label*=\"Stop\" i]')"
        "||document.querySelector('button[aria-label*=\"停止\"]'));"
        "return JSON.stringify({cnt:nonEmpty.length,total:bs.length,txt:txt,stop:stop});})()"
    )

    def _agent_text(self) -> str:
        """Return text of the latest assistant bubble, or empty string if unavailable."""
        try:
            return (self.page.js(self._AGENT_TEXT_JS) or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _agent_count(self) -> int:
        try:
            return int(self.page.js(self._AGENT_COUNT_JS) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _user_count(self) -> int:
        try:
            return int(self.page.js(self._USER_COUNT_JS) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _poll_chat(self) -> tuple[int, str, bool]:
        try:
            raw = self.page.js(self._POLL_CHAT_JS)
            if raw:
                d = json.loads(raw)
                return int(d.get("cnt") or 0), (d.get("txt") or "").strip(), bool(d.get("stop"))
        except Exception:
            pass
        return 0, "", False

    def _resolve_proxy(self, account_id: str | None) -> dict | None:
        resolver = getattr(self, "proxy_resolver", None)
        local = self._ensure_local()
        return copy.deepcopy(
            local.proxy_snapshot if hasattr(local, "proxy_snapshot")
            else resolver(account_id) if resolver and account_id else None
        )

    def _noise_runtime_ready(self) -> bool:
        if NOISE_AVAILABLE:
            return True
        from muse2api import rust_bridge
        return rust_bridge.is_running(self.cfg)

    def _should_use_noise(self, cookies: dict | None) -> bool:
        mode = (getattr(self.cfg, "transport", "auto") or "auto").strip().lower()
        if mode == "browser":
            return False
        if not self._noise_runtime_ready():
            return False
        if not isinstance(cookies, dict) or not cookies.get("hatch_sess"):
            return False
        if self.page is not None:
            return False
        if getattr(self.ensure_page, "__func__", None) is not MuseEngine.ensure_page:
            return False
        return True

    def chat_stream(self, cookies: dict, prompt: str, expires: dict | None = None,
                    timeout: int | None = None, account_id: str | None = None,
                    stop_event=None, reference_images: list[str] | None = None,
                    emit_events: bool = False,
                    session_id: str | None = None, baseline_seq: int = 0,
                    turn_meta: dict | None = None,
                    attachments: list[dict] | None = None):
        """Send a message and stream incremental text deltas.

        When reference_images or attachments are provided, upload them via the composer
        (reusing the reference media pipeline) and clean up temp files when done; text-only
        calls stay on the fast path with zero extra overhead.
        """
        timeout = int(timeout or getattr(self.cfg, "chat_timeout", 300))
        refs = list(reference_images or [])
        atts = list(attachments or [])
        mode = (getattr(self.cfg, "transport", "auto") or "auto").strip().lower()
        if mode == "noise" and not self._noise_runtime_ready():
            raise MuseGenerationError("Noise mode requires OpenSSL X25519/AES-GCM support")
        if self._should_use_noise(cookies):
            yielded = False
            try:
                client = NoiseClient(
                    self, cookies, expires=expires, account_id=account_id,
                    proxy=self._resolve_proxy(account_id),
                )
                extra: dict = {}
                if emit_events:
                    extra["emit_events"] = True
                if session_id:
                    extra["session_id"] = session_id
                if baseline_seq:
                    extra["baseline_seq"] = baseline_seq
                if turn_meta is not None:
                    extra["turn_meta"] = turn_meta
                if atts:
                    extra["attachments"] = atts
                for chunk in client.chat_stream(
                    prompt, timeout=timeout, stop_event=stop_event,
                    reference_images=refs, **extra,
                ):
                    yielded = True
                    yield chunk
                return
            except (NoiseFallbackError, MuseSessionUnavailable) as exc:
                if isinstance(exc, MuseSessionUnavailable) and exc.cookies:
                    cookies = exc.cookies
                    expires = exc.cookies_exp or expires
                if (
                    yielded
                    or mode == "noise"
                    or session_id
                    or (stop_event is not None and stop_event.is_set())
                ):
                    raise MuseGenerationError(str(exc)) from None
                self._record_browser_fallback("chat", str(exc), account_id=account_id)
                log.warning("[Noise Chat -> Browser Fallback] %s", exc)
                if not self.browser:
                    self.start()
        if not self.browser and getattr(self.ensure_page, "__func__", None) is MuseEngine.ensure_page:
            self.start()
        self.ensure_page(cookies, expires, account_id=account_id)
        self.reset_thread(for_chat=True)
        browser_refs = list(refs)
        skipped_atts = 0
        for a in atts:
            if not isinstance(a, dict) or not a.get("data_url"):
                continue
            mime = str(a.get("mime") or "").lower()
            if mime in REFERENCE_MIME_EXT:
                browser_refs.append(a["data_url"])
            else:
                skipped_atts += 1
        if skipped_atts:
            log.warning("[Browser Fallback] Skipped %d unsupported attachment(s)", skipped_atts)
        upload = self._attach_images(browser_refs) if browser_refs else None
        try:
            for chunk in self._chat_stream_turn(prompt, timeout, stop_event):
                yield ("text", chunk) if emit_events else chunk
        finally:
            if upload:
                shutil.rmtree(upload["dir"], ignore_errors=True)

    async def achat_stream(
        self,
        cookies: dict,
        prompt: str,
        expires: dict | None = None,
        timeout: int | None = None,
        account_id: str | None = None,
        reference_images: list[str] | None = None,
        emit_events: bool = False,
        session_id: str | None = None,
        baseline_seq: int = 0,
        turn_meta: dict | None = None,
        attachments: list[dict] | None = None,
        proxy: dict | None = None,
    ):
        """Async zero-thread chat stream routed directly to Rust Noise worker with isolated proxy state."""
        timeout = int(timeout or getattr(self.cfg, "chat_timeout", 300))
        refs = list(reference_images or [])
        atts = list(attachments or [])
        client = NoiseClient(
            self,
            cookies,
            expires=expires,
            account_id=account_id,
            proxy=proxy if proxy is not None else self._resolve_proxy(account_id),
        )
        extra: dict = {}
        if emit_events:
            extra["emit_events"] = True
        if session_id:
            extra["session_id"] = session_id
        if baseline_seq:
            extra["baseline_seq"] = baseline_seq
        if turn_meta is not None:
            extra["turn_meta"] = turn_meta
        if atts:
            extra["attachments"] = atts
        async for chunk in client.achat_stream(
            prompt, timeout=timeout, reference_images=refs, **extra
        ):
            yield chunk

    async def adelete_chat_session(
        self,
        cookies: dict,
        session_id: str,
        expires: dict | None = None,
        account_id: str | None = None,
        proxy: dict | None = None,
    ) -> bool:
        """Async best-effort delete of a Muse side-chat session via Rust worker."""
        if not session_id or not self._should_use_noise(cookies):
            return False
        try:
            from muse2api import rust_bridge
            client = NoiseClient(
                self,
                cookies,
                expires=expires,
                account_id=account_id,
                proxy=proxy if proxy is not None else self._resolve_proxy(account_id),
            )
            creds = await client.afetch_credentials(force_refresh=False)
            return await rust_bridge.adelete_session_via_rust(client, creds, session_id)
        except Exception:
            return False

    def delete_chat_session(self, cookies: dict, session_id: str,
                            expires: dict | None = None,
                            account_id: str | None = None) -> bool:
        """Best-effort delete of a Muse side-chat session via Noise."""
        if not session_id or not self._should_use_noise(cookies):
            return False
        try:
            client = NoiseClient(
                self, cookies, expires=expires, account_id=account_id,
                proxy=self._resolve_proxy(account_id),
            )
            return bool(client.delete_session(session_id))
        except Exception:
            return False

    def _chat_stream_turn(self, prompt: str, timeout: int, stop_event):
        base_agent, base_text, _ = self._poll_chat()
        self._send(prompt)

        t_sent = time.time()
        deadline = t_sent + timeout
        first_token_deadline = min(deadline, t_sent + 40.0)
        sent, last, stable = "", None, 0
        got_first = False

        # 1. Wait for the assistant to start generating (60ms polling to yield first delta immediately)
        while time.time() < first_token_deadline:
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(0.06)
            cnt, cur, has_stop = self._poll_chat()
            if not cur or (cnt <= base_agent and cur == base_text):
                if time.time() - t_sent > 14.0:
                    try:
                        tail = self.page.js("document.body.innerText.slice(-500)") or ""
                    except Exception:
                        tail = ""
                    if "Still sending" in tail or "Connecting..." in tail:
                        raise MuseGenerationError("Muse VM connection timed out (Still sending)")
                continue

            delta = cur[len(sent):] if cur.startswith(sent) else cur
            if delta:
                sent = cur
                yield delta
                last = cur
                got_first = True
                break

        if not got_first:
            raise MuseGenerationError("Timed out waiting for first reply token")

        # 2. Continuously capture incremental text
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(0.06)
            cnt, cur, has_stop = self._poll_chat()
            if not cur:
                continue

            if cur != last:
                delta = cur[len(sent):] if cur.startswith(sent) else cur
                if delta:
                    sent = cur
                    yield delta
                last, stable = cur, 0
            else:
                stable += 1
                # Disappearing Stop button signals completion; debounce 10 ticks (~0.6s) to avoid premature cutoff on bubble transitions (#85)
                if not has_stop and stable >= 10:
                    return
                # While Stop button remains visible, assistant may be researching/thinking; allow up to stable >= 1500 (~90s, bounded by deadline) (#85)
                if has_stop and stable >= 1500:
                    return

        raise MuseGenerationError("Timed out waiting for Muse reply")

    def chat(self, cookies: dict, prompt: str, expires: dict | None = None,
             timeout: int | None = None, account_id: str | None = None) -> str:
        """Send a message and return the full reply text (non-streaming)."""
        out = ""
        for chunk in self.chat_stream(cookies, prompt, expires, timeout, account_id=account_id):
            out += chunk
        return out

    def extract_bytes(self, src: str, expect: str = "image", retries: int = 4):
        last = "unknown"
        for _ in range(retries):
            raw = self.page.js(self._EXTRACT_JS % (json.dumps(src), json.dumps(expect)),
                               await_promise=True, timeout=600)
            try:
                info = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:  # noqa: BLE001
                info = {"ok": False, "err": f"parse error {str(raw)[:150]}"}
            if info.get("ok"):
                return base64.b64decode(info["b64"]), info.get("mime", ""), info.get("url", "")
            last = info.get("err", "unknown")
            time.sleep(2)
        raise MuseGenerationError(f"Failed to download generated media: {last}")

    # ---------------- Full-Size Image (#62) ----------------
    # Since 2026-11-19 muse.ai renders only a ~498px thumbnail (blob:, usage=thumbnail) in chat;
    # the full-resolution image loads only when the lightbox viewer opens. For thumbnail-sized
    # outputs (long edge < 1000), open the viewer to grab the larger image, then close it.
    _OPEN_VIEWER_JS = r"""(function(src){
      var img=[...document.querySelectorAll('img')].find(function(m){return (m.currentSrc||m.src||'')===src;});
      if(!img) return 'no-thumbnail';
      var box=img.closest('[data-testid^="hatch-chat-attachment-presentation-"]');
      var b=img.closest('button,[role=button]');
      if(!b||!box||!box.contains(b)) return 'no-button';
      if(b.disabled||b.getAttribute('aria-disabled')==='true') return 'disabled';
      b.click(); return 'clicked';
    })(%s)"""
    _VIEWER_IMG_JS = r"""(function(src, minW){
      var best=null;
      document.querySelectorAll('img').forEach(function(m){
        var s=m.currentSrc||m.src||'';
        if(!s||s===src||!m.complete||!(m.naturalWidth>minW)) return;
        if(m.closest('[data-testid^="hatch-chat-attachment-presentation-"]')) return;
        var area=m.naturalWidth*m.naturalHeight;
        if(!best||area>best.area) best={src:s,w:m.naturalWidth,h:m.naturalHeight,area:area,
          dialog:!!m.closest('[role=dialog],[aria-modal=true]')};
      });
      return JSON.stringify(best);
    })(%s, %s)"""
    _CLOSE_VIEWER_JS = (
        "(function(){var t=document.activeElement||document.body;"
        "['keydown','keyup'].forEach(function(k){t.dispatchEvent(new KeyboardEvent(k,"
        "{key:'Escape',code:'Escape',keyCode:27,which:27,bubbles:true,cancelable:true}));});return 1;})()"
    )

    def _full_image_src(self, att: dict, timeout: float = 20.0) -> dict | None:
        """{src, w, h} of the full-size picture behind a chat thumbnail, or None (keep the thumbnail)."""
        src = att.get("src") or ""
        w, h = int(att.get("w") or 0), int(att.get("h") or 0)
        if not src or not w or max(w, h) >= 1000:
            return None
        try:
            opened = self.page.js(self._OPEN_VIEWER_JS % json.dumps(src))
        except Exception as exc:  # noqa: BLE001
            opened = "error: %s" % type(exc).__name__
        if opened != "clicked":
            log.warning("Image is only a %sx%s thumbnail and viewer failed to open (%s), returning thumbnail", w, h, opened)
            return None
        best, stable = None, 0
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.5)
            try:
                raw = self.page.js(self._VIEWER_IMG_JS % (json.dumps(src), w))
                cur = json.loads(raw) if raw else None
            except Exception:  # noqa: BLE001
                cur = None
            if not cur:
                continue
            if best and cur["src"] == best["src"]:
                stable += 1
            else:
                best, stable = cur, 0
            if stable >= 2:     # the same larger picture for about a second: fully loaded
                break
        if not best:
            log.warning("No image larger than %sx%s appeared in viewer, returning thumbnail", w, h)
        return best

    _CLOSE_VIEWER_BTN_JS = (
        "(function(){var d=document.querySelector('[role=dialog],[aria-modal=true]');"
        "if(!d)return 'none';"
        "var b=d.querySelector('button[aria-label=\"Close\" i],button[aria-label*=\"close\" i],"
        "button[aria-label*=\"关闭\"]');"
        "if(!b)return 'no-button';b.click();return 'clicked';})()"
    )
    _DIALOG_OPEN_JS = "!!document.querySelector('[role=dialog],[aria-modal=true]')"

    def _close_viewer(self):
        """Close the media lightbox viewer.

        The video viewer (data-hatch-media-lightbox) ignores synthetic JS Escape events,
        so click Close first, send a real Escape key if still open, and fall back to synthetic Escape last.
        """
        if not self.page:
            return
        try:
            state = self.page.js(self._CLOSE_VIEWER_BTN_JS)
        except Exception:  # noqa: BLE001
            state = "error"
        if state == "none":
            return
        for attempt in ("button", "key"):
            if attempt == "key":
                try:
                    for kind in ("keyDown", "keyUp"):
                        self.page.send("Input.dispatchKeyEvent",
                                       {"type": kind, "key": "Escape", "code": "Escape",
                                        "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27})
                except Exception:  # noqa: BLE001
                    pass
            deadline = time.time() + 2.0
            while time.time() < deadline:
                try:
                    if not self.page.js(self._DIALOG_OPEN_JS):
                        return
                except Exception:  # noqa: BLE001
                    return
                time.sleep(0.2)
        try:
            self.page.js(self._CLOSE_VIEWER_JS)
        except Exception:  # noqa: BLE001
            pass

    # ---------------- Download Fallback ----------------
    def _download_fallback(self, src: str, timeout: int = 180) -> str | None:
        directory = self.download_dir
        before = set(os.listdir(directory))
        # ponytail: fail closed when the selected result has no local download;
        # never click an unrelated/global button that can return the upload.
        clicked = self.page.js("""(function(src){
            var media=[...document.querySelectorAll('img,video')]
                .find(m=>(m.currentSrc||m.src||'')===src);
            var node=media && media.closest('[data-testid^="hatch-chat-attachment-presentation-"]');
            if(!node) return 'none';
            node=node.closest('[class*="group/widget-presentation"]')||node;
            var b=[...node.querySelectorAll('button,[role=button]')]
                .find(x=>/下载|保存|download/i.test(x.getAttribute('aria-label')||''));
            if(!b) return 'none';
            b.click();return 'ok';
        })(%s)""" % json.dumps(src))
        if clicked == "none":
            return None
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.5)
            new = [f for f in (set(os.listdir(directory)) - before)
                   if not f.endswith(".crdownload")]
            if new:
                p = os.path.join(directory, max(
                    new, key=lambda f: os.path.getmtime(os.path.join(directory, f))))
                if os.path.getsize(p) > 0:
                    return p
        return None

    def _normalize_image_bytes(self, img: str) -> tuple[bytes, str]:
        """Validate and decode one reference file (image/video/audio/document) into raw (bytes, mime)."""
        if not img:
            return b"", "image/png"
        img = str(img).strip()

        def checked(data: bytes, mime: str, fallback: str = "image/png",
                    name: str = "") -> tuple[bytes, str]:
            if not data:
                raise MuseGenerationError("Reference file is empty (0 bytes)")
            mime = (mime or "").split(";", 1)[0].strip().lower()
            mime = _MIME_ALIASES.get(mime, mime)
            if mime in _GENERIC_MIMES:
                mime = (_sniff_mime(data)
                        or _MIME_ALIASES.get(mimetypes.guess_type(name)[0] or "",
                                             mimetypes.guess_type(name)[0] or "")
                        or "")
            if mime not in REFERENCE_MIME_EXT:
                raise MuseGenerationError(
                    f"Unsupported reference file type ({mime or 'unknown'}); "
                    "supported: image, video (mp4/mov/webm/3gp), audio (mp3/wav/m4a/ogg/flac/aac/opus), PDF/Word")
            if len(data) > MAX_REFERENCE_IMAGE_BYTES:
                raise MuseGenerationError(
                    f"Reference file exceeds {MAX_REFERENCE_IMAGE_BYTES // _MIB} MiB limit")
            if mime.startswith("video/"):
                seconds = _webm_duration(data) if mime == "video/webm" else _mp4_duration(data)
                if seconds is None or not math.isfinite(seconds) or seconds <= 0:
                    raise MuseGenerationError("Cannot determine reference video duration, provide valid MP4/MOV/WebM/3GP")
                if seconds > MAX_REFERENCE_VIDEO_SECONDS:
                    raise MuseGenerationError(
                        f"Reference video duration {seconds:.0f}s exceeds {MAX_REFERENCE_VIDEO_SECONDS}s limit")
            return data, mime

        if img.startswith(REF_SPOOL_PREFIX):
            mime, real_path = parse_ref_spool_token(img, getattr(self.cfg, "data_dir", ""))
            try:
                if os.path.getsize(real_path) > MAX_REFERENCE_IMAGE_BYTES:
                    raise MuseGenerationError(
                        f"Reference file exceeds {MAX_REFERENCE_IMAGE_BYTES // _MIB} MiB limit")
                with open(real_path, "rb") as f:
                    return checked(f.read(MAX_REFERENCE_IMAGE_BYTES + 1), mime, name=real_path)
            except MuseGenerationError:
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"Failed to read spooled reference image: {type(exc).__name__}") from exc

        if img.startswith("data:"):
            head, sep, payload = img.partition(",")
            if not sep:
                raise MuseGenerationError("Invalid reference Data URL format")
            mime = head[5:].split(";", 1)[0]
            try:
                data = (base64.b64decode(payload.strip(), validate=True)
                        if ";base64" in head.lower()
                        else urllib.parse.unquote_to_bytes(payload))
            except (binascii.Error, ValueError) as exc:
                raise MuseGenerationError("Invalid reference Data URL encoding") from exc
            return checked(data, mime)

        if img.startswith(("http://", "https://")):
            try:
                req = urllib.request.Request(img, headers={"User-Agent": "Mozilla/5.0"})
                response = (urllib.request.urlopen(req, timeout=20)
                            if self.cfg.ref_image_private_fetch
                            else _open_public_ref_image(img))
                with response as resp:
                    declared = resp.headers.get("Content-Type")
                    mime = resp.headers.get_content_type() if declared else ""
                    data = resp.read(MAX_REFERENCE_IMAGE_BYTES + 1)
                return checked(data, mime, name=urllib.parse.urlsplit(img).path)
            except (RefImageSafetyError, MuseGenerationError):
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"Failed to download remote reference image: {type(exc).__name__}") from exc

        # Raw Base64 contains no server-side path and remains safe in restricted mode.
        try:
            return checked(base64.b64decode(img, validate=True), "")
        except (binascii.Error, ValueError):
            pass

        if not self.cfg.ref_image_local_files:
            raise RefImageSafetyError(
                "Local reference path rejected; set MUSE2API_REF_IMAGE_LOCAL_FILES=1 to allow server files")
        if os.path.isfile(img):
            try:
                if os.path.getsize(img) > MAX_REFERENCE_IMAGE_BYTES:
                    raise MuseGenerationError(
                        f"Reference file exceeds {MAX_REFERENCE_IMAGE_BYTES // _MIB} MiB limit")
                with open(img, "rb") as f:
                    return checked(f.read(MAX_REFERENCE_IMAGE_BYTES + 1),
                                   mimetypes.guess_type(img)[0] or "", name=img)
            except MuseGenerationError:
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"Failed to read local reference image: {type(exc).__name__}") from exc
        raise MuseGenerationError("Reference image must be a URL, Data URL, local file, or valid Base64")

    def _normalize_image(self, img: str) -> tuple[str, str]:
        """Normalize one reference file (image/video/audio/document) and return (base64, mime)."""
        data, mime = self._normalize_image_bytes(img)
        if not data:
            return "", mime
        return base64.b64encode(data).decode("ascii"), mime

    def normalize_chat_attachment(self, item: str | dict) -> dict:
        """Normalize a multimodal chat attachment (image/PDF/document/audio/video) with SSRF/size checks."""
        if isinstance(item, dict):
            src = str(item.get("source") or item.get("url") or item.get("data_url") or "").strip()
            hint_name = str(item.get("filename") or "").strip()
            hint_mime = str(item.get("mime") or item.get("mime_type") or "").strip()
        else:
            src = str(item or "").strip()
            hint_name = ""
            hint_mime = ""
        if not src:
            raise MuseGenerationError("Empty chat attachment")
        if src.startswith(REF_SPOOL_PREFIX):
            raise RefImageSafetyError("Untrusted spooled attachment source")

        def _safe_name(raw_name: str, mime: str) -> str:
            ext = CHAT_ATTACHMENT_MIME_EXT.get(mime, ".bin")
            base = os.path.basename(raw_name or "") or f"attachment{ext}"
            cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or f"attachment{ext}"
            if "." not in cleaned:
                cleaned = f"{cleaned}{ext}"
            return cleaned[:80]

        def _checked(data: bytes, mime: str, name: str = "") -> dict:
            if not data:
                raise MuseGenerationError("Chat attachment is empty (0 bytes)")
            m = (mime or hint_mime or "").split(";", 1)[0].strip().lower()
            m = _MIME_ALIASES.get(m, m)
            if not m or m in _GENERIC_MIMES:
                guessed = mimetypes.guess_type(name or hint_name)[0] or ""
                m = _sniff_mime(data) or _MIME_ALIASES.get(guessed.lower(), guessed.lower()) or ""
            if m not in CHAT_ATTACHMENT_MIME_EXT:
                raise MuseGenerationError(f"Unsupported chat attachment type ({m or 'unknown'})")
            if len(data) > MAX_CHAT_ATTACHMENT_BYTES:
                raise MuseGenerationError(
                    f"Chat attachment exceeds {MAX_CHAT_ATTACHMENT_BYTES // _MIB} MiB limit")
            b64 = base64.b64encode(data).decode("ascii")
            return {
                "data_url": f"data:{m};base64,{b64}",
                "mime": m,
                "filename": _safe_name(name or hint_name, m),
                "kind": reference_kind(m),
                "size": len(data),
            }

        if src.startswith("data:"):
            head, sep, payload = src.partition(",")
            if not sep:
                raise MuseGenerationError("Invalid attachment Data URL format")
            mime = head[5:].split(";", 1)[0]
            try:
                data = (base64.b64decode(payload.strip(), validate=True)
                        if ";base64" in head.lower()
                        else urllib.parse.unquote_to_bytes(payload))
            except (binascii.Error, ValueError) as exc:
                raise MuseGenerationError("Invalid attachment Data URL encoding") from exc
            return _checked(data, mime, hint_name)

        if src.startswith(("http://", "https://")):
            try:
                req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
                response = (urllib.request.urlopen(req, timeout=20)
                            if self.cfg.ref_image_private_fetch
                            else _open_public_ref_image(src))
                with response as resp:
                    declared = resp.headers.get("Content-Type")
                    mime = resp.headers.get_content_type() if declared else ""
                    data = resp.read(MAX_CHAT_ATTACHMENT_BYTES + 1)
                return _checked(data, mime, hint_name or urllib.parse.urlsplit(src).path)
            except (RefImageSafetyError, MuseGenerationError):
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"Failed to download remote chat attachment: {type(exc).__name__}") from exc

        try:
            return _checked(base64.b64decode(src, validate=True), hint_mime, hint_name)
        except (binascii.Error, ValueError):
            pass

        if not self.cfg.ref_image_local_files:
            raise RefImageSafetyError(
                "Local attachment path rejected; set MUSE2API_REF_IMAGE_LOCAL_FILES=1 to allow server files")
        if os.path.isfile(src):
            try:
                if os.path.getsize(src) > MAX_CHAT_ATTACHMENT_BYTES:
                    raise MuseGenerationError(
                        f"Chat attachment exceeds {MAX_CHAT_ATTACHMENT_BYTES // _MIB} MiB limit")
                with open(src, "rb") as f:
                    return _checked(f.read(MAX_CHAT_ATTACHMENT_BYTES + 1),
                                    mimetypes.guess_type(src)[0] or "", hint_name or src)
            except MuseGenerationError:
                raise
            except Exception as exc:
                raise MuseGenerationError(
                    f"Failed to read local chat attachment: {type(exc).__name__}") from exc
        raise MuseGenerationError("Chat attachment must be a URL, Data URL, local file, or valid Base64")

    def _clear_attachments(self):
        """Clear leftover attachment thumbnails from the chat composer (handles both EN and ZH UI)."""
        try:
            self.page.js(
                "(function(){"
                "var btns=Array.from(document.querySelectorAll('button[aria-label]')).filter(function(b){"
                "var al=b.getAttribute('aria-label')||'';"
                "return /remove\\s*attachment|移除附件|删除附件|移除|删除/i.test(al);"
                "});"
                "btns.forEach(function(b){b.click();});"
                "Array.from(document.querySelectorAll('input[type=\"file\"]')).forEach(function(inp){inp.value='';});"
                "return btns.length;"
                "})()")
            time.sleep(0.3)
        except Exception:
            pass

    # Newer muse pages removed hatch-composer-placeholder-overlay and <form>:
    # the composer container sits two levels above textarea where "Remove attachment" buttons live.
    # Prefer legacy roots (overlay/form), then walk up from textarea to find the nearest wrapper.
    _COMPOSER_ROOTS_JS = """
        function __composerRoots(){
            var ov = document.querySelector('[data-testid="hatch-composer-placeholder-overlay"]');
            var legacy = ov ? (ov.closest('form') || ov.parentElement.parentElement.parentElement) : null;
            if (legacy) return [legacy];
            var ta = document.querySelector('textarea');
            if (!ta) return [];
            var form = ta.closest('form');
            if (form) return [form];
            var out = [], el = ta.parentElement;
            for (var i = 0; i < 4 && el && el !== document.body; i++) { out.push(el); el = el.parentElement; }
            return out;
        }
    """

    _FILE_INPUT_JS = "(function(){" + _COMPOSER_ROOTS_JS + """
        var inputs = Array.from(document.querySelectorAll('input[type="file"]'));
        var roots = __composerRoots();
        for (var r of roots) {
            var hit = inputs.find(function(x){ return r.contains(x); });
            if (hit) return hit;
        }
        return null;
    })()"""

    _ATTACHED_COUNT_JS = "(function(){" + _COMPOSER_ROOTS_JS + """
        var rx = /remove\\s*attachment|移除附件|删除附件/i;
        var bubble = '[class*=chat-user-bubble], [class*="group/msg"], [class*=hatch-chat-groupable-bubble]';
        var roots = __composerRoots();
        for (var r of roots) {
            var n = Array.from(r.querySelectorAll('button[aria-label]')).filter(function(b){
                return rx.test(b.getAttribute('aria-label') || '') && !b.closest(bubble);
            }).length;
            if (n) return n;
        }
        return 0;
    })()"""

    def _set_input_files(self, paths: list[str]):
        """Pass disk file paths directly to the file input via CDP (avoids base64-injecting large videos)."""
        res = self.page.send("Runtime.evaluate", {
            "expression": self._FILE_INPUT_JS, "returnByValue": False})
        object_id = (res.get("result", {}).get("result", {}) or {}).get("objectId")
        if not object_id:
            raise MuseGenerationError("Upload control not found on page")
        self.page.send("DOM.setFileInputFiles",
                       {"files": paths, "objectId": object_id}, timeout=60)

    def _attach_images(self, image_data: list[str]) -> dict | None:
        """Attach reference assets (image/video/audio/document) one by one and confirm all appear in the composer.

        Returns {"dir": temp_dir, "hashes": set_of_sha256}; caller removes temp_dir after generation
        (Chromium reads file contents on send) and uses hashes to avoid mistaking uploaded inputs for outputs.
        """
        if len(image_data) > MAX_REFERENCE_IMAGES:
            raise MuseGenerationError(f"Maximum {MAX_REFERENCE_IMAGES} reference files allowed")
        files = []
        total_bytes = 0
        for index, value in enumerate(image_data):
            if not value:
                continue
            b64, mime = self._normalize_image(value)
            if not b64:
                raise MuseGenerationError(f"Failed to read reference file #{index + 1}")
            try:
                data = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise MuseGenerationError(f"Invalid encoding for reference file #{index + 1}") from exc
            total_bytes += len(data)
            if total_bytes > MAX_REFERENCE_TOTAL_BYTES:
                raise MuseGenerationError(
                    f"Total reference size exceeds {MAX_REFERENCE_TOTAL_BYTES // _MIB} MiB limit")
            files.append((index + 1, data, mime))
        if not files:
            return None

        self._clear_attachments()
        # Snap Chromium cannot read the host's /tmp; profile_dir is shared with it.
        os.makedirs(self.cfg.profile_dir, exist_ok=True)
        upload_dir = tempfile.mkdtemp(prefix="muse2api-refs-", dir=self.cfg.profile_dir)
        hashes = set()
        file_paths = []
        try:
            for index, data, mime in files:
                path = os.path.join(
                    upload_dir, f"reference_{index}{REFERENCE_MIME_EXT.get(mime, '.bin')}")
                with open(path, "wb") as f:
                    f.write(data)
                hashes.add(hashlib.sha256(data).hexdigest())
                file_paths.append(path)
        except Exception as e:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise MuseGenerationError("Failed to attach reference media") from e

        try:
            # A remove button proves attachment presence, not upstream processing success.
            # Wait for each file to mount before feeding the next one so rapid consecutive
            # DOM.setFileInputFiles calls do not overwrite React's in-flight upload state.
            deadline = time.monotonic() + max(30.0, 15.0 * len(file_paths))
            attached_count = 0
            for expected, path in enumerate(file_paths, 1):
                try:
                    self._set_input_files([path])
                except MuseGenerationError:
                    raise
                except Exception as e:
                    raise MuseGenerationError("Failed to attach reference media") from e
                retry_at = time.monotonic() + 8.0
                retried = False
                while time.monotonic() < deadline:
                    attached_count = int(self.page.js(self._ATTACHED_COUNT_JS) or 0)
                    if attached_count >= expected:
                        break
                    if not retried and time.monotonic() >= retry_at:
                        retried = True
                        try:
                            self._set_input_files([path])
                        except MuseGenerationError:
                            raise
                        except Exception as e:
                            raise MuseGenerationError("Failed to attach reference media") from e
                    time.sleep(0.3)
                else:
                    raise MuseGenerationError(
                        f"Reference upload not confirmed ({attached_count}/{len(file_paths)})")
                if expected < len(file_paths):
                    time.sleep(0.25)
            time.sleep(0.5)
            return {"dir": upload_dir, "hashes": hashes}
        except Exception:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise

    def _attach_image(self, image_data: str):
        """Backward-compatible single-reference wrapper."""
        self._attach_images([image_data])
    # ---------------- Main Flow ----------------
    async def agenerate(
        self,
        cookies: dict,
        prompt: str,
        expect: str = "image",
        timeout: int = 240,
        expires: dict | None = None,
        account_id: str | None = None,
        on_progress=None,
        reference_image: str | None = None,
        reference_images: list[str] | None = None,
        proxy: dict | None = None,
    ) -> dict:
        """Async zero-thread generation routed directly to Rust Noise worker with isolated proxy state."""
        refs = list(reference_images or ([] if not reference_image else [reference_image]))
        client = NoiseClient(
            self,
            cookies,
            expires=expires,
            account_id=account_id,
            proxy=proxy if proxy is not None else self._resolve_proxy(account_id),
        )
        return await client.agenerate(
            prompt,
            expect=expect,
            timeout=max(1.0, float(timeout)),
            on_progress=on_progress,
            reference_images=refs,
        )

    def generate(self, cookies: dict, prompt: str, expect: str = "image",
                 timeout: int = 240, expires: dict | None = None, account_id: str | None = None,
                 on_progress=None, reference_image: str | None = None,
                 reference_images: list[str] | None = None,
                 stop_event=None) -> dict:
        deadline = time.monotonic() + timeout
        refs = list(reference_images or ([] if not reference_image else [reference_image]))
        mode = (getattr(self.cfg, "transport", "auto") or "auto").strip().lower()
        if mode == "noise" and not self._noise_runtime_ready():
            raise MuseGenerationError("Noise mode requires OpenSSL X25519/AES-GCM support")
        if self._should_use_noise(cookies):
            try:
                client = NoiseClient(
                    self, cookies, expires=expires, account_id=account_id,
                    proxy=self._resolve_proxy(account_id),
                )
                return client.generate(
                    prompt, expect=expect, timeout=max(1.0, deadline - time.monotonic()),
                    on_progress=on_progress, reference_images=refs, stop_event=stop_event,
                )
            except (NoiseFallbackError, MuseSessionUnavailable) as exc:
                if isinstance(exc, MuseSessionUnavailable) and exc.cookies:
                    cookies = exc.cookies
                    expires = exc.cookies_exp or expires
                rem = deadline - time.monotonic()
                if mode == "noise" or rem <= 15.0 or (stop_event is not None and stop_event.is_set()):
                    raise MuseGenerationError(str(exc)) from None
                self._record_browser_fallback(expect, str(exc), account_id=account_id)
                log.warning("[Noise Generation -> Browser Fallback] %s", exc)
                if not self.browser:
                    self.start()
        if not self.browser and getattr(self.ensure_page, "__func__", None) is MuseEngine.ensure_page:
            self.start()
        self.ensure_page(cookies, expires, account_id=account_id)
        self.reset_thread(for_chat=False)
        self._scroll_bottom()
        upload = self._attach_images(refs) if refs else None
        if not refs:
            self._clear_attachments()
        try:
            return self._generate_attached(prompt, expect, deadline, on_progress,
                                           stop_event, (upload or {}).get("hashes") or set())
        finally:
            if upload:
                shutil.rmtree(upload["dir"], ignore_errors=True)

    def _generate_attached(self, prompt: str, expect: str, deadline: float,
                           on_progress, stop_event, upload_hashes: set) -> dict:
        atts_before = self.attachments()
        baseline_sources = {a.get(k) for a in atts_before for k in ("src", "vSrc", "iSrc") if a.get(k)}
        base = atts_before[-1] if atts_before else {}
        baseline_src = base.get("src") or ""
        base_agent_cnt = self._agent_count()
        if time.monotonic() >= deadline:
            raise MuseGenerationError("Preparation timed out before sending prompt")
        if self._send(prompt) not in ("clicked", "enter-sent"):
            raise MuseGenerationError("Prompt submission not confirmed")
        os.makedirs(self.cfg.media_dir, exist_ok=True)
        # If the page renders a just-uploaded input as an attachment, detect by hash and keep waiting for the output
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise MuseGenerationError("Task cancelled")
            att = self._wait_attachment(
                baseline_src, max(0, deadline - time.monotonic()), expect, on_progress=on_progress,
                base_agent_cnt=base_agent_cnt, base_att_cnt=len(atts_before),
                stop_event=stop_event, baseline_sources=baseline_sources
            )
            if not att:
                self._debug_dump("no-attachment")
                raise MuseGenerationError("Generation timed out with no output media")

            try:
                data = mime = url = None
                selected_src = (att.get("vSrc") if expect == "video" else None) or att.get("src") or ""
                out_w, out_h = att.get("w"), att.get("h")
                full = self._full_image_src(att) if expect == "image" else None
                if full:
                    try:
                        data, mime, url = self.extract_bytes(full["src"], expect=expect)
                        out_w, out_h = full["w"], full["h"]
                        log.info("Extracted full image %sx%s (chat thumbnail was %sx%s)", full["w"], full["h"], att.get("w"), att.get("h"))
                    except Exception:  # noqa: BLE001
                        data = mime = url = None
                        log.warning("Full image extraction failed, falling back to thumbnail")
                    self._close_viewer()
                try:
                    if not data:
                        data, mime, url = self.extract_bytes(selected_src, expect=expect)
                except Exception:  # noqa: BLE001
                    self._debug_dump("extract-fail")

                if data and hashlib.sha256(data).hexdigest() in upload_hashes:
                    log.warning("Matched attachment is an uploaded reference asset, ignoring and continuing to wait: %s", selected_src[:80])
                    baseline_sources |= {att.get(k) for k in ("src", "vSrc", "iSrc") if att.get(k)}
                    time.sleep(0.1)
                    continue

                if data:
                    ext = self._pick_ext(mime, url, expect)
                    name = f"{uuid.uuid4().hex}{ext}"
                    dst = os.path.join(self.cfg.media_dir, name)
                    with open(dst, "wb") as f:
                        f.write(data)
                    kind = "video" if ext in (".mp4", ".webm", ".mov") else "image"
                    if expect == "video" and kind != "video":
                        raise MuseGenerationError(f"Expected video output, got image ({ext})")
                    return {"path": dst, "filename": name, "size": len(data), "ext": ext, "mime": mime,
                            "kind": kind,
                            "via": "blob", "attachment": att.get("tid"),
                            "w": out_w, "h": out_h}

                path = self._download_fallback(selected_src)
                if not path:
                    raise MuseGenerationError("Media generated but failed to download")
                with open(path, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                if digest in upload_hashes:
                    os.remove(path)
                    log.warning("Downloaded file is an uploaded reference asset, ignoring and continuing to wait")
                    baseline_sources |= {att.get(k) for k in ("src", "vSrc", "iSrc") if att.get(k)}
                    time.sleep(0.1)
                    continue
                ext = os.path.splitext(path)[1].lower() or ".bin"
                name = f"{uuid.uuid4().hex}{ext}"
                dst = os.path.join(self.cfg.media_dir, name)
                shutil.move(path, dst)
                kind = "video" if ext in (".mp4", ".webm", ".mov") else "image"
                if expect == "video" and kind != "video":
                    raise MuseGenerationError(f"Expected video output, got image ({ext})")
                return {"path": dst, "filename": name, "size": os.path.getsize(dst), "ext": ext, "mime": "",
                        "kind": kind,
                        "via": "download", "attachment": att.get("tid"),
                        "w": att.get("w"), "h": att.get("h")}
            finally:
                # Video results are extracted from the viewer: always close it on success or failure
                # so a stale dialog video cannot be mistaken for the next task's output.
                if att.get("viewer"):
                    self._close_viewer()
        raise MuseGenerationError("Muse returned only the uploaded reference media, no new output")

    @staticmethod
    def _pick_ext(mime: str, url: str, expect: str) -> str:
        m = (mime or "").lower()
        for key, ext in (("mp4", ".mp4"), ("webm", ".webm"), ("png", ".png"),
                         ("jpeg", ".jpg"), ("jpg", ".jpg"), ("webp", ".webp"),
                         ("gif", ".gif")):
            if key in m:
                return ext
        for e in (".mp4", ".webm", ".png", ".jpg", ".webp"):
            if e in (url or "").lower():
                return e
        return ".mp4" if expect == "video" else ".png"

    def _debug_dump(self, tag: str):
        try:
            info = self.page.js(
                "JSON.stringify({atts:[...document.querySelectorAll('" + ATT_SEL + "')]"
                ".map(function(a){var m=a.querySelector('img,video');return {"
                "tid:a.getAttribute('data-testid'),"
                "src:m?(m.currentSrc||m.src||'').slice(0,60):''};}),"
                "buttons:[...document.querySelectorAll('button,[role=button]')]"
                ".filter(b=>b.offsetParent!==null)"
                ".map(b=>b.getAttribute('aria-label')||b.innerText.trim().slice(0,20))"
                ".filter(Boolean).slice(-40),"
                "agentHtml:(()=>{var bs=[...document.querySelectorAll('div[class*=\"hatch-chat-groupable-bubble\"]')]"
                ".filter(b=>/hatch-agent-bubble-bg/.test(b.className||''));"
                "return bs.length?(bs[bs.length-1].outerHTML||'').slice(0,6000):'';})(),"
                "dialogs:[...document.querySelectorAll('[role=dialog],[aria-modal=true]')].length,"
                "tail:document.body.innerText.slice(-500)})")
            with open(os.path.join(self.cfg.data_dir, f"debug-{tag}.json"), "w",
                      encoding="utf-8") as f:
                f.write(str(info))
        except Exception:  # noqa: BLE001
            pass
