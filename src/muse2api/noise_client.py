"""Zero-Chromium direct Noise_XX_25519_AESGCM_SHA256 transport for muse.ai.

Communicates directly with muse.ai's VM gateway over wss://hatch.metaaivm.com/v1/noise
using OpenSSL libcrypto (X25519 + AES-256-GCM), curl_cffi, and websocket-client.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import ctypes
import ctypes.util
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid

import websocket

from muse2api.proxy import HTTPProxyRelay, cffi_request_proxies, request_proxy_context

log = logging.getLogger("muse2api.noise")

# ---------------------------------------------------------------------------
# 1. OpenSSL libcrypto bindings (X25519 + AES-256-GCM, zero pip deps)
# ---------------------------------------------------------------------------
EVP_PKEY_X25519 = 1034
EVP_CTRL_GCM_SET_IVLEN = 0x9
EVP_CTRL_GCM_GET_TAG = 0x10
EVP_CTRL_GCM_SET_TAG = 0x11


def _load_libcrypto():
    candidates = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        for name in ("libcrypto.dylib", "libcrypto.3.dylib", "libcrypto-3-x64.dll", "libcrypto-3.dll"):
            p = os.path.join(meipass, name)
            if os.path.isfile(p):
                candidates.append(p)
    candidates.extend([
        ctypes.util.find_library("crypto"),
        "libcrypto.so.3",
        "libcrypto.so.1.1",
        "libcrypto-3-x64.dll",
        "libcrypto-3.dll",
        "/opt/homebrew/opt/openssl@3/lib/libcrypto.dylib",
        "/usr/local/opt/openssl@3/lib/libcrypto.dylib",
    ])
    for cand in candidates:
        if not cand:
            continue
        try:
            lib = ctypes.CDLL(cand)
            if not (hasattr(lib, "EVP_PKEY_new_raw_private_key") and hasattr(lib, "EVP_aes_256_gcm")):
                continue
            lib.EVP_PKEY_new_raw_private_key.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
            lib.EVP_PKEY_new_raw_private_key.restype = ctypes.c_void_p
            lib.EVP_PKEY_new_raw_public_key.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
            lib.EVP_PKEY_new_raw_public_key.restype = ctypes.c_void_p
            lib.EVP_PKEY_get_raw_public_key.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t)]
            lib.EVP_PKEY_get_raw_public_key.restype = ctypes.c_int
            lib.EVP_PKEY_CTX_new.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lib.EVP_PKEY_CTX_new.restype = ctypes.c_void_p
            lib.EVP_PKEY_derive_init.argtypes = [ctypes.c_void_p]
            lib.EVP_PKEY_derive_init.restype = ctypes.c_int
            lib.EVP_PKEY_derive_set_peer.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            lib.EVP_PKEY_derive_set_peer.restype = ctypes.c_int
            lib.EVP_PKEY_derive.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t)]
            lib.EVP_PKEY_derive.restype = ctypes.c_int
            lib.EVP_PKEY_free.argtypes = [ctypes.c_void_p]
            lib.EVP_PKEY_CTX_free.argtypes = [ctypes.c_void_p]

            lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
            lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
            lib.EVP_aes_256_gcm.restype = ctypes.c_void_p
            lib.EVP_EncryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
            lib.EVP_EncryptInit_ex.restype = ctypes.c_int
            lib.EVP_EncryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
            lib.EVP_EncryptUpdate.restype = ctypes.c_int
            lib.EVP_EncryptFinal_ex.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
            lib.EVP_EncryptFinal_ex.restype = ctypes.c_int
            lib.EVP_DecryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
            lib.EVP_DecryptInit_ex.restype = ctypes.c_int
            lib.EVP_DecryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_char_p, ctypes.c_int]
            lib.EVP_DecryptUpdate.restype = ctypes.c_int
            lib.EVP_DecryptFinal_ex.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
            lib.EVP_DecryptFinal_ex.restype = ctypes.c_int
            lib.EVP_CIPHER_CTX_ctrl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            lib.EVP_CIPHER_CTX_ctrl.restype = ctypes.c_int
            return lib
        except OSError:
            continue
    return None


_lib = _load_libcrypto()
NOISE_AVAILABLE = _lib is not None


def _require_crypto():
    if _lib is None:
        raise RuntimeError("OpenSSL libcrypto with X25519 + AES-256-GCM is unavailable")


def x25519_keypair() -> tuple[bytes, bytes]:
    _require_crypto()
    priv = os.urandom(32)
    pkey = _lib.EVP_PKEY_new_raw_private_key(EVP_PKEY_X25519, None, priv, 32)
    if not pkey:
        raise RuntimeError("X25519 key creation failed")
    try:
        pub = ctypes.create_string_buffer(32)
        plen = ctypes.c_size_t(32)
        if _lib.EVP_PKEY_get_raw_public_key(pkey, pub, ctypes.byref(plen)) != 1:
            raise RuntimeError("X25519 pubkey extraction failed")
        return priv, pub.raw
    finally:
        _lib.EVP_PKEY_free(pkey)


def x25519_dh(priv: bytes, peer_pub: bytes) -> bytes:
    _require_crypto()
    pa = _lib.EVP_PKEY_new_raw_private_key(EVP_PKEY_X25519, None, priv, 32)
    pb = _lib.EVP_PKEY_new_raw_public_key(EVP_PKEY_X25519, None, peer_pub, 32)
    if not pa or not pb:
        if pa:
            _lib.EVP_PKEY_free(pa)
        if pb:
            _lib.EVP_PKEY_free(pb)
        raise RuntimeError("X25519 DH key load failed")
    ctx = _lib.EVP_PKEY_CTX_new(pa, None)
    try:
        if not ctx or _lib.EVP_PKEY_derive_init(ctx) != 1 or _lib.EVP_PKEY_derive_set_peer(ctx, pb) != 1:
            raise RuntimeError("X25519 derive init failed")
        out = ctypes.create_string_buffer(32)
        olen = ctypes.c_size_t(32)
        if _lib.EVP_PKEY_derive(ctx, out, ctypes.byref(olen)) != 1:
            raise RuntimeError("X25519 derive failed")
        return out.raw
    finally:
        if ctx:
            _lib.EVP_PKEY_CTX_free(ctx)
        _lib.EVP_PKEY_free(pa)
        _lib.EVP_PKEY_free(pb)


def aes_gcm_encrypt(key: bytes, nonce: bytes, ad: bytes, pt: bytes) -> bytes:
    _require_crypto()
    ctx = _lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise RuntimeError("EVP_CIPHER_CTX_new failed")
    try:
        if (
            _lib.EVP_EncryptInit_ex(ctx, _lib.EVP_aes_256_gcm(), None, None, None) != 1
            or _lib.EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_SET_IVLEN, len(nonce), None) != 1
            or _lib.EVP_EncryptInit_ex(ctx, None, None, key, nonce) != 1
        ):
            raise RuntimeError("AES-GCM encrypt init failed")
        out_len = ctypes.c_int(0)
        if ad and _lib.EVP_EncryptUpdate(ctx, None, ctypes.byref(out_len), ad, len(ad)) != 1:
            raise RuntimeError("AES-GCM AAD failed")
        out = ctypes.create_string_buffer(len(pt) + 16)
        total = 0
        if pt:
            if _lib.EVP_EncryptUpdate(ctx, out, ctypes.byref(out_len), pt, len(pt)) != 1:
                raise RuntimeError("AES-GCM encrypt update failed")
            total += out_len.value
        fin = ctypes.create_string_buffer(16)
        if _lib.EVP_EncryptFinal_ex(ctx, fin, ctypes.byref(out_len)) != 1:
            raise RuntimeError("AES-GCM encrypt final failed")
        ct = out.raw[:total] + fin.raw[:out_len.value]
        tag = ctypes.create_string_buffer(16)
        if _lib.EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_GET_TAG, 16, tag) != 1:
            raise RuntimeError("AES-GCM get tag failed")
        return ct + tag.raw
    finally:
        _lib.EVP_CIPHER_CTX_free(ctx)


def aes_gcm_decrypt(key: bytes, nonce: bytes, ad: bytes, ct_and_tag: bytes) -> bytes:
    _require_crypto()
    if len(ct_and_tag) < 16:
        raise ValueError("AES-GCM ciphertext too short")
    ct, tag = ct_and_tag[:-16], ct_and_tag[-16:]
    ctx = _lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise RuntimeError("EVP_CIPHER_CTX_new failed")
    try:
        if (
            _lib.EVP_DecryptInit_ex(ctx, _lib.EVP_aes_256_gcm(), None, None, None) != 1
            or _lib.EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_SET_IVLEN, len(nonce), None) != 1
            or _lib.EVP_DecryptInit_ex(ctx, None, None, key, nonce) != 1
        ):
            raise RuntimeError("AES-GCM decrypt init failed")
        out_len = ctypes.c_int(0)
        if ad and _lib.EVP_DecryptUpdate(ctx, None, ctypes.byref(out_len), ad, len(ad)) != 1:
            raise RuntimeError("AES-GCM decrypt AAD failed")
        out = ctypes.create_string_buffer(len(ct) + 16)
        total = 0
        if ct:
            if _lib.EVP_DecryptUpdate(ctx, out, ctypes.byref(out_len), ct, len(ct)) != 1:
                raise RuntimeError("AES-GCM decrypt update failed")
            total += out_len.value
        tag_buf = ctypes.create_string_buffer(tag, 16)
        if _lib.EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_SET_TAG, 16, tag_buf) != 1:
            raise RuntimeError("AES-GCM set tag failed")
        fin = ctypes.create_string_buffer(16)
        if _lib.EVP_DecryptFinal_ex(ctx, fin, ctypes.byref(out_len)) != 1:
            raise ValueError("AES-GCM authentication failed")
        return out.raw[:total] + fin.raw[:out_len.value]
    finally:
        _lib.EVP_CIPHER_CTX_free(ctx)


# ---------------------------------------------------------------------------
# 2. Noise_XX_25519_AESGCM_SHA256
# ---------------------------------------------------------------------------
def _hkdf(ck: bytes, ikm: bytes) -> tuple[bytes, bytes]:
    temp = hmac.new(ck, ikm, hashlib.sha256).digest()
    o1 = hmac.new(temp, b"\x01", hashlib.sha256).digest()
    o2 = hmac.new(temp, o1 + b"\x02", hashlib.sha256).digest()
    return o1, o2


class CipherState:
    def __init__(self, key: bytes | None = None):
        self.key = key
        self.nonce = 0
        self._lock = threading.Lock()

    @staticmethod
    def _iv(n: int) -> bytes:
        return b"\x00\x00\x00\x00" + struct.pack(">Q", n)

    def encrypt_with_ad(self, ad: bytes, pt: bytes) -> bytes:
        if self.key is None:
            return pt
        with self._lock:
            n = self.nonce
            self.nonce += 1
            return aes_gcm_encrypt(self.key, self._iv(n), ad, pt)

    def decrypt_with_ad(self, ad: bytes, ct: bytes) -> bytes:
        if self.key is None:
            return ct
        with self._lock:
            n = self.nonce
            self.nonce += 1
            return aes_gcm_decrypt(self.key, self._iv(n), ad, ct)


class NoiseXX:
    def __init__(self):
        proto = b"Noise_XX_25519_AESGCM_SHA256"
        h = proto + b"\x00" * (32 - len(proto))
        self.ck = h
        self.h = hashlib.sha256(h).digest()
        self.cs = CipherState(None)
        self.e_priv = self.e_pub = None
        self.s_priv = self.s_pub = None
        self.re = self.rs = None

    def _mix_hash(self, data: bytes):
        self.h = hashlib.sha256(self.h + data).digest()

    def _mix_key(self, ikm: bytes):
        self.ck, k = _hkdf(self.ck, ikm)
        self.cs = CipherState(k)

    def _enc_and_hash(self, pt: bytes) -> bytes:
        ct = self.cs.encrypt_with_ad(self.h, pt)
        self._mix_hash(ct)
        return ct

    def _dec_and_hash(self, ct: bytes) -> bytes:
        pt = self.cs.decrypt_with_ad(self.h, ct)
        self._mix_hash(ct)
        return pt

    def write_msg1(self, payload: bytes) -> bytes:
        self.e_priv, self.e_pub = x25519_keypair()
        self._mix_hash(self.e_pub)
        return self.e_pub + self._enc_and_hash(payload)

    def read_msg2(self, msg: bytes) -> bytes:
        if len(msg) < 96:
            raise ValueError(f"Noise msg2 too short: {len(msg)}")
        self.re = msg[:32]
        self._mix_hash(self.re)
        self._mix_key(x25519_dh(self.e_priv, self.re))
        self.rs = self._dec_and_hash(msg[32:80])
        self._mix_key(x25519_dh(self.e_priv, self.rs))
        return self._dec_and_hash(msg[80:])

    def write_msg3(self, payload: bytes = b"") -> bytes:
        self.s_priv, self.s_pub = x25519_keypair()
        enc_s = self._enc_and_hash(self.s_pub)
        self._mix_key(x25519_dh(self.s_priv, self.re))
        return enc_s + self._enc_and_hash(payload)

    def split(self) -> tuple[CipherState, CipherState]:
        k1, k2 = _hkdf(self.ck, b"")
        return CipherState(k1), CipherState(k2)


# ---------------------------------------------------------------------------
# 3. Minimal Protobuf Wire Codec (NoiseTransportFrame + hatch.noise.*)
# ---------------------------------------------------------------------------
def _enc_varint(n: int) -> bytes:
    if n < 0:
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _dec_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _pb_varint(field: int, val: int) -> bytes:
    return _enc_varint((field << 3) | 0) + _enc_varint(val)


def _pb_bytes(field: int, data: bytes) -> bytes:
    return _enc_varint((field << 3) | 2) + _enc_varint(len(data)) + data


def _pb_parse(buf: bytes) -> list[tuple[int, int, bytes | int]]:
    pos, n = 0, len(buf)
    fields = []
    while pos < n:
        tag, pos = _dec_varint(buf, pos)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v, pos = _dec_varint(buf, pos)
            fields.append((fn, wt, v))
        elif wt == 2:
            ln, pos = _dec_varint(buf, pos)
            fields.append((fn, wt, buf[pos:pos + ln]))
            pos += ln
        elif wt == 5:
            fields.append((fn, wt, buf[pos:pos + 4]))
            pos += 4
        elif wt == 1:
            fields.append((fn, wt, buf[pos:pos + 8]))
            pos += 8
        else:
            raise ValueError(f"Unsupported protobuf wire type {wt}")
    return fields


def encode_transport_frames(service_req_bytes: bytes) -> list[bytes]:
    chunk_id = struct.unpack("<q", os.urandom(8))[0]
    max_chunk = 65489
    total = max(1, (len(service_req_bytes) + max_chunk - 1) // max_chunk)
    if total > 256:
        raise ValueError(f"Noise payload too large ({len(service_req_bytes)} bytes)")
    frames = []
    for idx in range(total):
        part = service_req_bytes[idx * max_chunk:(idx + 1) * max_chunk]
        frames.append(_pb_varint(1, chunk_id) + _pb_varint(2, idx) + _pb_varint(3, total) + _pb_bytes(4, part))
    return frames


def encode_http_request(stream_id: int, verb: str, path: str, headers: list[tuple[str, str]],
                        body: bytes = b"", end_body: bool = True, service: int = 0) -> bytes:
    app_req = bytearray()
    app_req += _pb_bytes(1, verb.encode("utf-8"))
    app_req += _pb_bytes(2, path.encode("utf-8"))
    for k, v in headers:
        app_req += _pb_bytes(3, _pb_bytes(1, k.encode("utf-8")) + _pb_bytes(2, v.encode("utf-8")))
    if body:
        app_req += _pb_bytes(4, body)
    if end_body:
        app_req += _pb_varint(5, 1)
    svc_frame = _pb_varint(1, stream_id) + _pb_bytes(2, bytes(app_req))
    return (_pb_varint(1, service) if service else b"") + _pb_bytes(2, svc_frame)


def decode_service_response(raw_service_resp: bytes) -> dict:
    payload = b""
    for fn, wt, v in _pb_parse(raw_service_resp):
        if fn == 1 and wt == 2:
            payload = v
    out: dict = {"stream_id": 0, "kind": None}
    for fn, wt, v in _pb_parse(payload):
        if fn == 1 and wt == 0:
            out["stream_id"] = v
        elif fn == 3 and wt == 2:
            resp = {"status": 0, "headers": [], "body": b"", "end_body": False}
            for rfn, rwt, rv in _pb_parse(v):
                if rfn == 1 and rwt == 0:
                    resp["status"] = rv
                elif rfn == 2 and rwt == 2:
                    hk = hv = ""
                    for hfn, hwt, hv_raw in _pb_parse(rv):
                        if hfn == 1 and hwt == 2:
                            hk = hv_raw.decode("utf-8", "replace")
                        elif hfn == 2 and hwt == 2:
                            hv = hv_raw.decode("utf-8", "replace")
                    resp["headers"].append((hk, hv))
                elif rfn == 3 and rwt == 2:
                    resp["body"] = rv
                elif rfn == 4 and rwt == 0:
                    resp["end_body"] = bool(rv)
            out["kind"] = "response"
            out["response"] = resp
        elif fn == 4 and wt == 2:
            bc = {"data": b"", "end_body": False}
            for bfn, bwt, bv in _pb_parse(v):
                if bfn == 1 and bwt == 2:
                    bc["data"] = bv
                elif bfn == 2 and bwt == 0:
                    bc["end_body"] = bool(bv)
            out["kind"] = "body_chunk"
            out["body_chunk"] = bc
        elif fn == 5 and wt == 2:
            rst = {"code": 0, "reason": ""}
            for rfn, rwt, rv in _pb_parse(v):
                if rfn == 1 and rwt == 0:
                    rst["code"] = rv
                elif rfn == 2 and rwt == 2:
                    rst["reason"] = rv.decode("utf-8", "replace")
            out["kind"] = "reset"
            out["reset"] = rst
    return out


# ---------------------------------------------------------------------------
# 4. Token Cache & Direct Noise Client
# ---------------------------------------------------------------------------
_TOKEN_CACHE_LOCK = threading.Lock()
_TOKEN_CACHE: "OrderedDict[tuple[str, str], dict]" = OrderedDict()
_TOKEN_CACHE_BY_ACCOUNT: dict[str, set[tuple[str, str]]] = {}
_TOKEN_CACHE_MAX = 50000
_TOKEN_TTL_SEC = 900.0  # Refresh /api/hatch/token every 15 minutes
_INLINE_IMAGE_MAX_BYTES = 8 * 1024 * 1024
_FS_WRITE_CHUNK = 512 * 1024


def _token_cache_set_locked(ckey: tuple[str, str], val: dict) -> None:
    if ckey in _TOKEN_CACHE:
        _TOKEN_CACHE.move_to_end(ckey)
    _TOKEN_CACHE[ckey] = val
    _TOKEN_CACHE_BY_ACCOUNT.setdefault(ckey[0], set()).add(ckey)
    while len(_TOKEN_CACHE) > _TOKEN_CACHE_MAX:
        old_key, _ = _TOKEN_CACHE.popitem(last=False)
        bucket = _TOKEN_CACHE_BY_ACCOUNT.get(old_key[0])
        if bucket is not None:
            bucket.discard(old_key)
            if not bucket:
                _TOKEN_CACHE_BY_ACCOUNT.pop(old_key[0], None)


def _token_cache_get_locked(ckey: tuple[str, str]) -> dict | None:
    val = _TOKEN_CACHE.get(ckey)
    if val is not None:
        _TOKEN_CACHE.move_to_end(ckey)
    return val

# Warm Noise WebSocket pool: reuse authenticated Noise_XX connections for idle accounts.
_CONN_POOL_LOCK = threading.Lock()
_CONN_POOL: dict[tuple[str, str], dict] = {}
_CONN_IDLE_TTL_SEC = 180.0
_CONN_POOL_MAX = 64


def _close_pooled_conn(entry: dict | None):
    if not entry:
        return
    for key in ("ws", "relay"):
        obj = entry.get(key)
        if obj is not None:
            try:
                obj.close()
            except Exception:
                pass


def close_warm_connections(account_id: str | None = None):
    with _CONN_POOL_LOCK:
        if not account_id:
            entries = list(_CONN_POOL.values())
            _CONN_POOL.clear()
        else:
            keys = [k for k in _CONN_POOL if k[0] == account_id]
            entries = [_CONN_POOL.pop(k) for k in keys]
    for e in entries:
        _close_pooled_conn(e)


def _prune_warm_pool_locked(now: float) -> list[dict]:
    dropped: list[dict] = []
    for k in [k for k, v in _CONN_POOL.items() if (now - v["ts"]) >= _CONN_IDLE_TTL_SEC]:
        dropped.append(_CONN_POOL.pop(k))
    while len(_CONN_POOL) > _CONN_POOL_MAX:
        oldest = min(_CONN_POOL.items(), key=lambda kv: kv[1]["ts"])[0]
        dropped.append(_CONN_POOL.pop(oldest))
    return dropped


def _checkout_warm_conn(ckey: tuple[str, str]) -> dict | None:
    now = time.monotonic()
    with _CONN_POOL_LOCK:
        dropped = _prune_warm_pool_locked(now)
        entry = _CONN_POOL.pop(ckey, None)
    for d in dropped:
        _close_pooled_conn(d)
    if entry and (now - entry["ts"]) < _CONN_IDLE_TTL_SEC:
        return entry
    _close_pooled_conn(entry)
    return None


def _checkin_warm_conn(ckey: tuple[str, str], entry: dict):
    now = time.monotonic()
    entry["ts"] = now
    with _CONN_POOL_LOCK:
        old = _CONN_POOL.pop(ckey, None)
        _CONN_POOL[ckey] = entry
        dropped = _prune_warm_pool_locked(now)
    _close_pooled_conn(old)
    for d in dropped:
        _close_pooled_conn(d)


def warm_pool_count() -> int:
    now = time.monotonic()
    with _CONN_POOL_LOCK:
        dropped = _prune_warm_pool_locked(now)
        cnt = len(_CONN_POOL)
    for d in dropped:
        _close_pooled_conn(d)
    return cnt

_VIDEO_EXTS = (".mp4", ".webm", ".mov")
_IMAGE_EXTS = (".webp", ".png", ".jpg", ".jpeg", ".gif")
_BUILTIN_PROMPT_RE = re.compile(
    r"内置通道|built[-\s]?in\s+(?:video|channel)|"
    r"(?:chuyển\s*sang|dùng|sử\s*dụng|bật)\s*kênh\s*(?:tích\s*hợp|nội\s*bộ)[^.!?\n]{0,60}(?:\?|không|chọn|xác\s*nhận|musegate)",
    re.I,
)


class NoiseFallbackError(Exception):
    """Pre-submit protocol error eligible for browser fallback in auto mode."""


_FALCO_CACHE_LOCK = threading.Lock()
_FALCO_CACHE: "OrderedDict[tuple[str, str], dict]" = OrderedDict()
_FALCO_IDENTITY_TTL_SEC = 6 * 3600.0
_FALCO_PAGE_SESSION_TTL_SEC = 1800.0
_FALCO_MAX_INFLIGHT = 64
_FALCO_INFLIGHT = 0
_FALCO_EXECUTOR: ThreadPoolExecutor | None = None


def _falco_enabled() -> bool:
    return (os.environ.get("MUSE2API_FALCO") or "1").strip().lower() not in ("0", "false", "off", "no")


def _falco_cache_evict(account_id: str | None = None) -> None:
    with _FALCO_CACHE_LOCK:
        if not account_id:
            _FALCO_CACHE.clear()
        else:
            for k in [k for k in _FALCO_CACHE if k[0] == account_id]:
                _FALCO_CACHE.pop(k, None)


def _falco_try_acquire_slot() -> bool:
    global _FALCO_INFLIGHT
    with _FALCO_CACHE_LOCK:
        if _FALCO_INFLIGHT >= _FALCO_MAX_INFLIGHT:
            return False
        _FALCO_INFLIGHT += 1
        return True


def _falco_release_slot() -> None:
    global _FALCO_INFLIGHT
    with _FALCO_CACHE_LOCK:
        _FALCO_INFLIGHT = max(0, _FALCO_INFLIGHT - 1)


def _get_falco_executor() -> ThreadPoolExecutor:
    global _FALCO_EXECUTOR
    with _FALCO_CACHE_LOCK:
        if _FALCO_EXECUTOR is None:
            _FALCO_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="muse-falco")
        return _FALCO_EXECUTOR


def _parse_falco_identity(data: Any, now: float | None = None) -> dict | None:
    if not isinstance(data, dict):
        return None
    user = data.get("user")
    if not isinstance(user, dict) or user.get("kind") != "user" or not user.get("identifier"):
        return None
    ts = time.monotonic() if now is None else now
    ttl_ms = data.get("policyTtlMs")
    ttl_sec = _FALCO_IDENTITY_TTL_SEC
    if isinstance(ttl_ms, (int, float)) and ttl_ms > 60_000:
        ttl_sec = min(_FALCO_IDENTITY_TTL_SEC, float(ttl_ms) / 1000.0)
    return {
        "user": {
            "kind": "user",
            "identifier": str(user["identifier"]),
            **({"claims": list(user["claims"])} if isinstance(user.get("claims"), list) else {}),
        },
        "machineId": str(data.get("machineId") or "not_set"),
        "fetched_at": ts,
        "ttl_sec": ttl_sec,
        "falco_session_id": str(uuid.uuid4()),
        "app_session_id": str(uuid.uuid4()),
        "session_started_at": ts,
        "loaded_sent": False,
    }


def build_falco_chat_batch(
    identity: dict,
    vm_id: str,
    *,
    thread_id: str | None = None,
    include_page_load: bool = False,
    timezone: str = "America/Los_Angeles",
    now_ms: int | None = None,
) -> dict:
    """Build schema-accurate muse.ai /api/falco interaction events matching real web chat."""
    ts_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    clean_vm = str(vm_id or "").strip()
    vm_host = f"{clean_vm}.metaaivm.com" if clean_vm else ""
    app_sid = str(identity.get("app_session_id") or uuid.uuid4())
    tz = str(timezone or "America/Los_Angeles").strip() or "America/Los_Angeles"
    events: list[dict] = []

    if include_page_load:
        load_pl = {
            "metadata": json.dumps({"surface": "app_load"}, separators=(",", ":")),
            "referrer": "",
            "session_id": app_sid,
            "uri": "https://muse.ai/thread/new",
            "action_target": "app_root",
            "action_type": "page_load",
            "event_name": "hatch_page_load",
            "trace_policy_referrer": "",
            "device_locale": "en-US",
            "client_timezone": tz,
        }
        events.append({
            "event": "hatch_web_interaction",
            "timeInMs": ts_ms - 2400,
            "rate": 1,
            "payload": json.dumps(load_pl, separators=(",", ":")),
        })
        imp_pl: dict = {
            "is_cvm": False,
            "metadata": json.dumps({"surface": "chat", "screen": "thread_draft"}, separators=(",", ":")),
            "referrer": "",
            "session_id": app_sid,
            "uri": "https://muse.ai/thread/new",
            "action_target": "chat_page",
            "action_type": "vpv_impression",
            "event_name": "chat_page_impression",
            "device_locale": "en-US",
            "client_timezone": tz,
        }
        if clean_vm:
            imp_pl["vm_hostname"] = vm_host
            imp_pl["vm_id"] = clean_vm
        events.append({
            "event": "hatch_web_impression",
            "timeInMs": ts_ms - 1100,
            "rate": 1,
            "payload": json.dumps(imp_pl, separators=(",", ":")),
        })

    clean_tid = str(thread_id or "").strip()
    is_new = not bool(clean_tid)
    screen = "thread_draft" if is_new else "thread_chat"
    uri = "https://muse.ai/thread/new" if is_new else f"https://muse.ai/thread/{clean_tid}"
    send_meta = {
        "surface": "chat",
        "subsurface": "composer",
        "screen": screen,
        "is_primary_thread": False,
        "is_new_thread": is_new,
        "is_reply": False,
        "has_browser_tab": False,
    }
    send_pl: dict = {
        "is_cvm": False,
        "metadata": json.dumps(send_meta, separators=(",", ":")),
        "referrer": "",
        "session_id": app_sid,
        "uri": uri,
        "action_target": "send_button",
        "action_type": "click",
        "event_name": "chat_send_message",
        "trace_policy_referrer": "",
        "device_locale": "en-US",
        "client_timezone": tz,
    }
    if clean_vm:
        send_pl["vm_hostname"] = vm_host
        send_pl["vm_id"] = clean_vm
    events.append({
        "event": "hatch_web_interaction",
        "timeInMs": ts_ms,
        "rate": 1,
        "payload": json.dumps(send_pl, separators=(",", ":")),
    })

    return {
        "sessionId": str(identity.get("falco_session_id") or uuid.uuid4()),
        "user": identity["user"],
        "machineId": str(identity.get("machineId") or "not_set"),
        "events": events,
    }


def _falco_checkout_state(ckey: tuple[str, str], now: float) -> tuple[dict | None, bool]:
    """Return (cached_identity_or_None, include_page_load) and rotate virtual page session every 30m."""
    with _FALCO_CACHE_LOCK:
        entry = _FALCO_CACHE.get(ckey)
        if not entry:
            return None, True
        if (now - entry["fetched_at"]) >= entry["ttl_sec"]:
            _FALCO_CACHE.pop(ckey, None)
            return None, True
        _FALCO_CACHE.move_to_end(ckey)
        if (now - entry["session_started_at"]) >= _FALCO_PAGE_SESSION_TTL_SEC:
            entry["falco_session_id"] = str(uuid.uuid4())
            entry["app_session_id"] = str(uuid.uuid4())
            entry["session_started_at"] = now
            entry["loaded_sent"] = False
        include_load = not entry["loaded_sent"]
        entry["loaded_sent"] = True
        return dict(entry), include_load


def _falco_store_state(ckey: tuple[str, str], entry: dict) -> dict:
    with _FALCO_CACHE_LOCK:
        entry["loaded_sent"] = True
        _FALCO_CACHE[ckey] = entry
        _FALCO_CACHE.move_to_end(ckey)
        while len(_FALCO_CACHE) > _TOKEN_CACHE_MAX:
            _FALCO_CACHE.popitem(last=False)
        return dict(entry)


def invalidate_token_cache(account_id: str | None = None):
    with _TOKEN_CACHE_LOCK:
        if not account_id:
            _TOKEN_CACHE.clear()
            _TOKEN_CACHE_BY_ACCOUNT.clear()
        else:
            keys = _TOKEN_CACHE_BY_ACCOUNT.pop(account_id, None)
            if keys:
                for k in keys:
                    _TOKEN_CACHE.pop(k, None)
            elif _TOKEN_CACHE:
                # Handle direct test mutations of _TOKEN_CACHE that bypassed _token_cache_set_locked.
                for k in [k for k in _TOKEN_CACHE if k[0] == account_id]:
                    _TOKEN_CACHE.pop(k, None)
    _falco_cache_evict(account_id)
    close_warm_connections(account_id)
    try:
        from muse2api import rust_bridge
        rust_bridge.evict_account(account_id)
    except Exception:
        pass


def seed_session_vm(account_id: str | None, proxy: dict | None, vm_id: str | None,
                    endpoint_url: str | None = None):
    """Cache VM routing discovered by /api/session so Noise skips a duplicate /api/session call."""
    if not account_id or not vm_id:
        return
    psrv = (proxy or {}).get("server") or ""
    ep = endpoint_url or f"wss://{vm_id}.metaaivm.com/"
    ckey = (account_id, psrv)
    with _TOKEN_CACHE_LOCK:
        cur = _token_cache_get_locked(ckey)
        if cur and cur.get("vm_id") == vm_id and cur.get("token"):
            return
        _token_cache_set_locked(ckey, {
            "vm_id": vm_id,
            "endpoint_url": ep,
            "token": "",
            "notary_token": "",
            "ts": time.monotonic(),
        })


def _normalize_workspace_path(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith("sandbox://"):
        s = s[len("sandbox://"):]
    elif "/media/raw/" in s:
        s = s.split("/media/raw/", 1)[1]
    elif "/fs/raw/" in s:
        s = s.split("/fs/raw/", 1)[1]
    s = s.split("?", 1)[0].lstrip("/")
    return s if s.startswith("workspace/") else ""


def _extract_presentation_candidates(events: list[dict], expect: str) -> list[dict]:
    """Return ordered list of candidate media dicts {path, mime, w, h} matching expect."""
    wanted_exts = _VIDEO_EXTS if expect == "video" else _IMAGE_EXTS
    candidates: list[dict] = []
    seen: set[str] = set()

    def add_cand(raw_path: str, mime: str = "", w: int = 0, h: int = 0):
        norm = _normalize_workspace_path(raw_path)
        if not norm or norm in seen:
            return
        low = norm.lower()
        # Never treat uploaded user reference copies as generated output.
        if low.startswith("workspace/user/media_library/") or low.startswith("workspace/user/files/"):
            return
        is_ext_ok = any(low.endswith(e) for e in wanted_exts)
        is_mime_ok = (mime.lower().startswith("video/") if expect == "video" else mime.lower().startswith("image/"))
        if expect == "video":
            # Strict video check: never accept image poster as video result.
            if not is_ext_ok and not is_mime_ok:
                return
            if any(low.endswith(e) for e in _IMAGE_EXTS):
                return
        else:
            if not is_ext_ok and not is_mime_ok:
                return
            if any(low.endswith(e) for e in _VIDEO_EXTS):
                return
        seen.add(norm)
        candidates.append({"path": norm, "mime": mime, "w": int(w or 0), "h": int(h or 0)})

    def walk_any(obj, fallback_mime: str = ""):
        if isinstance(obj, dict):
            mime = str(obj.get("mime") or obj.get("mime_type") or obj.get("content_type") or fallback_mime)
            w = obj.get("width") or obj.get("w") or 0
            h = obj.get("height") or obj.get("h") or 0
            has_primary = False
            for k in ("path", "workspace_path", "file_path", "video_path", "src", "url"):
                val = obj.get(k)
                if isinstance(val, str):
                    before = len(candidates)
                    add_cand(val, mime=mime, w=w, h=h)
                    if len(candidates) > before:
                        has_primary = True
            variants = obj.get("variants")
            if isinstance(variants, dict):
                for vk, v in variants.items():
                    if has_primary and str(vk).lower() in ("thumbnail", "preview", "poster"):
                        continue
                    if isinstance(v, str):
                        add_cand(v, mime=mime, w=w, h=h)
            for k, v in obj.items():
                if k in ("poster", "poster_url", "thumbnail", "thumbnail_url", "preview", "variants"):
                    continue
                if expect == "image" and k in ("video", "videos"):
                    continue
                if expect == "video" and k in ("image", "images"):
                    continue
                if isinstance(v, (dict, list)):
                    walk_any(v, fallback_mime=mime)
                elif isinstance(v, str) and ("workspace/" in v):
                    for m in re.findall(r"(?:sandbox://|https?://[^\s)\"']+/(?:media|fs)/raw/)?workspace/[^\s)\"'>]+", v):
                        add_cand(m, mime=mime, w=w, h=h)
        elif isinstance(obj, list):
            for it in obj:
                walk_any(it, fallback_mime=fallback_mime)
        elif isinstance(obj, str) and "workspace/" in obj:
            for m in re.findall(r"(?:sandbox://|https?://[^\s)\"']+/(?:media|fs)/raw/)?workspace/[^\s)\"'>]+", obj):
                add_cand(m, mime=fallback_mime)

    for ev in events:
        ename = ev.get("event_name") or ""
        if ename not in ("delta.presentation", "message.assistant"):
            continue
        payload = ev.get("payload") or {}
        data = payload.get("data")
        if ename == "delta.presentation" and isinstance(data, dict):
            walk_any(data)
            for top_k in ("video_path", "image_path", "path", "fallback_text"):
                val = payload.get(top_k)
                if isinstance(val, str) and "workspace/" in val:
                    walk_any(val)
        elif ename == "message.assistant":
            txt = ev.get("display_text") or payload.get("display_text") or payload.get("content") or ""
            if "workspace/" in txt:
                walk_any(txt)
            for res in (ev.get("resources") or payload.get("resources") or []):
                walk_any(res)
    return candidates


def _extract_error_signals(events: list[dict]) -> str:
    """Collect non-user, non-commentary tool/error/assistant strings from history events."""
    parts: list[str] = []
    remaining = 4000

    def _is_comm(obj: dict) -> bool:
        meta = obj.get("metadata")
        return isinstance(meta, dict) and (
            meta.get("message_kind") == "commentary" or meta.get("recipient") == "commentary"
        )

    def _walk(val):
        nonlocal remaining
        if remaining <= 0:
            return
        if isinstance(val, dict):
            if val.get("role") == "user" or _is_comm(val):
                return
            for k in ("error", "error_message", "reason", "stderr", "detail", "display_text", "message", "text", "output", "content"):
                if k in val:
                    _walk(val[k])
            tr = val.get("transcript")
            if isinstance(tr, dict) and "messages" in tr:
                _walk(tr["messages"])
        elif isinstance(val, list):
            for it in val:
                _walk(it)
                if remaining <= 0:
                    break
        elif isinstance(val, str):
            s = val.strip()
            if not s:
                return
            chunk = s[:remaining]
            remaining -= len(chunk)
            parts.append(chunk)

    for ev in events or ():
        if not isinstance(ev, dict):
            continue
        ename = str(ev.get("event_name") or "")
        if ename.startswith("message.user"):
            continue
        pl = ev.get("payload")
        if _is_comm(ev) or (isinstance(pl, dict) and _is_comm(pl)):
            continue
        _walk(pl)
        dt = ev.get("display_text")
        if isinstance(dt, str):
            _walk(dt)
        if remaining <= 0:
            break
    return "\n".join(parts)


def _raise_classified_failure(engine, assistant_text: str, history_events: list[dict], expect: str):
    """Raise the most specific domain error from assistant prose or raw history tool signals."""
    from muse2api.engine import (
        MuseGenerationError, MuseModelRefusalError, MuseQuotaExhaustedError, MuseServiceBusyError,
    )
    if engine._media_quota_exhausted(assistant_text):
        raise MuseQuotaExhaustedError(engine._summarize_model_error(assistant_text, kind="quota"))
    if engine._media_region_blocked(assistant_text):
        raise MuseModelRefusalError(engine._summarize_model_error(assistant_text, kind="refusal"))
    if engine._media_service_busy(assistant_text):
        raise MuseServiceBusyError(engine._summarize_model_error(assistant_text, kind="busy"))
    refusal = engine._media_refusal_text(assistant_text, expect)
    if refusal:
        raise MuseModelRefusalError(engine._summarize_model_error(refusal, kind="refusal"))
    if engine._media_policy_rejected(assistant_text):
        raise MuseModelRefusalError(engine._summarize_model_error(assistant_text, kind="refusal"))

    if history_events:
        signals = _extract_error_signals(history_events)
        if signals:
            if engine._media_quota_exhausted(signals):
                raise MuseQuotaExhaustedError(engine._summarize_model_error(signals, kind="quota"))
            if engine._media_region_blocked(signals):
                raise MuseModelRefusalError(engine._summarize_model_error(signals, kind="refusal"))
            if engine._media_service_busy(signals):
                raise MuseServiceBusyError(engine._summarize_model_error(signals, kind="busy"))
            if engine._media_policy_rejected(signals):
                detail = engine._clean_model_text(assistant_text, limit=420)
                msg = (
                    engine._with_verbatim_detail("Prompt rejected by Muse content policy", detail)
                    if detail
                    else engine._summarize_model_error(signals, kind="refusal")
                )
                raise MuseModelRefusalError(msg)

    raise MuseGenerationError(engine._summarize_model_error(assistant_text, kind="text_only"))


class NoiseClient:
    """Single-session zero-Chromium Noise_XX client for one muse.ai account."""

    def __init__(self, engine, cookies: dict, expires: dict | None = None,
                 account_id: str | None = None, proxy: dict | None = None):
        self.engine = engine
        self.cookies = dict(cookies or {})
        self.expires = dict(expires or {})
        self.account_id = account_id
        self.proxy = dict(proxy) if proxy else None
        self.ws = None
        self._relay: HTTPProxyRelay | None = None
        self.send_cs: CipherState | None = None
        self.recv_cs: CipherState | None = None
        self._stream_id = 0
        self._assemblies: dict[int, tuple[int, dict[int, bytes]]] = {}

    def _cache_key(self) -> tuple[str, str]:
        aid = self.account_id or hashlib.sha256((self.cookies.get("hatch_sess") or "").encode()).hexdigest()[:12]
        psrv = (self.proxy or {}).get("server") or ""
        return aid, psrv

    def _http_headers(self) -> dict[str, str]:
        from muse2api.store import EPHEMERAL_AUTH_COOKIES
        ck_str = "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v and k not in EPHEMERAL_AUTH_COOKIES)
        return {
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": "https://muse.ai",
            "Referer": "https://muse.ai/thread/new",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Cookie": ck_str,
        }

    def _client_timezone(self) -> str:
        resolver = getattr(self.engine, "timezone_resolver", None)
        if callable(resolver):
            try:
                tz = str(resolver(self.proxy) or "").strip()
                if tz:
                    return tz
            except Exception:
                pass
        return "America/Los_Angeles"

    def _send_falco_turn_sync(self, vm_id: str, thread_id: str | None = None) -> bool:
        """Best-effort sync Falco turn telemetry using server-issued user claims from GET /api/falco."""
        from muse2api.engine import _muse_http_request
        ckey = self._cache_key()
        now = time.monotonic()
        hdrs = self._http_headers()
        with request_proxy_context(self.proxy) as proxy_options:
            proxies = proxy_options.get("proxies")
            ident, include_load = _falco_checkout_state(ckey, now)
            if ident is None:
                rg = _muse_http_request(
                    "GET", "https://muse.ai/api/falco",
                    headers=hdrs, timeout=8, allow_redirects=False, proxies=proxies,
                )
                if rg.status_code != 200:
                    return False
                parsed = _parse_falco_identity(rg.json(), now=now)
                if parsed is None:
                    return False
                ident = _falco_store_state(ckey, parsed)
                include_load = True
            batch = build_falco_chat_batch(
                ident,
                vm_id,
                thread_id=thread_id,
                include_page_load=include_load,
                timezone=self._client_timezone(),
            )
            rp = _muse_http_request(
                "POST", "https://muse.ai/api/falco",
                headers={**hdrs, "Content-Type": "application/json"},
                json=batch, timeout=8, allow_redirects=False, proxies=proxies,
            )
            if rp.status_code in (401, 403):
                _falco_cache_evict(ckey[0])
                return False
            return rp.status_code == 200

    async def _send_falco_turn_async(self, vm_id: str, thread_id: str | None = None) -> bool:
        """Best-effort async Falco turn telemetry over pooled curl_cffi AsyncSession."""
        from muse2api.engine import _amuse_http_request
        ckey = self._cache_key()
        now = time.monotonic()
        hdrs = self._http_headers()
        proxies = cffi_request_proxies(self.proxy)
        ident, include_load = _falco_checkout_state(ckey, now)
        if ident is None:
            rg = await _amuse_http_request(
                "GET", "https://muse.ai/api/falco",
                headers=hdrs, timeout=8, allow_redirects=False, proxies=proxies,
            )
            if rg.status_code != 200:
                return False
            parsed = _parse_falco_identity(rg.json(), now=now)
            if parsed is None:
                return False
            ident = _falco_store_state(ckey, parsed)
            include_load = True
        batch = build_falco_chat_batch(
            ident,
            vm_id,
            thread_id=thread_id,
            include_page_load=include_load,
            timezone=self._client_timezone(),
        )
        rp = await _amuse_http_request(
            "POST", "https://muse.ai/api/falco",
            headers={**hdrs, "Content-Type": "application/json"},
            json=batch, timeout=8, allow_redirects=False, proxies=proxies,
        )
        if rp.status_code in (401, 403):
            _falco_cache_evict(ckey[0])
            return False
        return rp.status_code == 200

    def _schedule_falco_sync(self, vm_id: str, thread_id: str | None = None) -> None:
        if not vm_id or not _falco_enabled():
            return
        from muse2api.engine import _requests_is_patched
        if _requests_is_patched("post")[0] or _requests_is_patched("get")[0]:
            return
        if not _falco_try_acquire_slot():
            return

        def _run():
            try:
                self._send_falco_turn_sync(vm_id, thread_id=thread_id)
            except Exception:
                pass
            finally:
                _falco_release_slot()

        try:
            _get_falco_executor().submit(_run)
        except Exception:
            _falco_release_slot()

    def _schedule_falco_async(self, vm_id: str, thread_id: str | None = None) -> None:
        if not vm_id or not _falco_enabled():
            return
        from muse2api.engine import _requests_is_patched
        if _requests_is_patched("post")[0] or _requests_is_patched("get")[0]:
            return
        if not _falco_try_acquire_slot():
            return

        async def _run():
            try:
                await self._send_falco_turn_async(vm_id, thread_id=thread_id)
            except Exception:
                pass
            finally:
                _falco_release_slot()

        try:
            asyncio.create_task(_run())
        except Exception:
            _falco_release_slot()

    def _fetch_credentials(self, force_refresh: bool = False) -> dict:
        from muse2api.engine import (
            MuseAuthError, MuseGenerationError, MuseProxyError, MuseSessionUnavailable,
            _format_proxy_error, _http_request_errors, _muse_http_request,
            build_vm_wake_payload, classify_auth_block_payload,
        )
        ckey = self._cache_key()
        seeded_vm = None
        if not force_refresh:
            with _TOKEN_CACHE_LOCK:
                cached = _token_cache_get_locked(ckey)
                if cached and (time.monotonic() - cached["ts"]) < _TOKEN_TTL_SEC:
                    if cached.get("token"):
                        return cached
                    if cached.get("vm_id"):
                        seeded_vm = dict(cached)

        with request_proxy_context(self.proxy) as proxy_options:
            proxies = proxy_options.get("proxies")
            rotated = False
            if seeded_vm:
                vm_id = seeded_vm["vm_id"]
                endpoint_url = seeded_vm.get("endpoint_url") or f"wss://{vm_id}.metaaivm.com/"
            else:
                try:
                    r = _muse_http_request(
                        "GET", "https://muse.ai/api/session",
                        headers=self._http_headers(), timeout=15,
                        allow_redirects=False, proxies=proxies, proxy_retries=1,
                    )
                except _http_request_errors() as exc:
                    if self.proxy:
                        raise MuseProxyError(_format_proxy_error("Proxy request to /api/session failed", exc)) from None
                    raise MuseGenerationError(f"Network request to /api/session failed ({type(exc).__name__})") from None

                if self.proxy and r.status_code == 407:
                    raise MuseProxyError("Proxy auth failed (HTTP 407)")
                if r.status_code == 401:
                    raise MuseAuthError("Session expired (/api/session HTTP 401)")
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
                    raise NoiseFallbackError(f"/api/session HTTP {r.status_code}")

                rotated = self.engine._harvest_response_cookies(r, self.cookies, self.expires, ignore_deletions=True)
                try:
                    sj = r.json()
                except ValueError:
                    raise NoiseFallbackError("Invalid non-JSON response on /api/session") from None
                if not isinstance(sj, dict) or sj.get("status") != "assigned":
                    if rotated:
                        self.engine._report_rotated_cookies(self.account_id, self.cookies, self.expires)
                    block = classify_auth_block_payload(sj)
                    if block:
                        b_reason, b_msg, b_url = block
                        raise MuseAuthError(
                            b_msg, reason=b_reason, cookies=self.cookies,
                            cookies_exp=self.expires, rotated=rotated, checkpoint_url=b_url,
                        )
                    issue = sj.get("vm_resolution_issue") if isinstance(sj, dict) else None
                    retryable = isinstance(issue, dict) and str(issue.get("kind") or "").lower() == "retryable"
                    raise MuseSessionUnavailable(
                        f"Workspace not assigned yet (status={sj.get('status') if isinstance(sj, dict) else 'bad'})",
                        self.cookies, self.expires, rotated,
                        status=str(sj.get("status") or "") if isinstance(sj, dict) else "",
                        retryable=retryable,
                    )

                if str(sj.get("vm_state") or "").strip().upper() == "DISABLED":
                    if rotated:
                        self.engine._report_rotated_cookies(self.account_id, self.cookies, self.expires)
                    raise MuseAuthError(
                        "Muse VM is disabled on this account, cannot generate or chat",
                        reason="vm_disabled",
                        cookies=self.cookies,
                        cookies_exp=self.expires,
                        rotated=rotated,
                    )

                vm_id = sj.get("vm_id")
                endpoint_url = sj.get("endpoint_url") or (f"wss://{vm_id}.metaaivm.com/" if vm_id else "")
                if not vm_id or not endpoint_url:
                    raise NoiseFallbackError("/api/session missing vm_id or endpoint_url")

                if sj.get("vm_state") != "RUNNING" and sj.get("vm_state") != "DISABLED":
                    try:
                        rw = _muse_http_request(
                            "POST", "https://muse.ai/api/hatch/vm/wake",
                            headers={**self._http_headers(), "Content-Type": "application/json"},
                            json=build_vm_wake_payload(vm_id, trigger="mount"),
                            timeout=10, allow_redirects=False, proxies=proxies,
                        )
                        if self.engine._harvest_response_cookies(rw, self.cookies, self.expires, ignore_deletions=True):
                            rotated = True
                    except Exception:
                        pass

            token_body: dict = {"vmAddress": endpoint_url, "vmName": vm_id}
            if force_refresh:
                token_body["force_refresh"] = True
            try:
                rt = _muse_http_request(
                    "POST", "https://muse.ai/api/hatch/token",
                    headers={**self._http_headers(), "Content-Type": "application/json"},
                    json=token_body,
                    timeout=15, allow_redirects=False, proxies=proxies, proxy_retries=1,
                )
            except _http_request_errors() as exc:
                if self.proxy:
                    raise MuseProxyError(_format_proxy_error("Proxy request to /api/hatch/token failed", exc)) from None
                raise NoiseFallbackError(f"Network request to /api/hatch/token failed ({type(exc).__name__})") from None

            if self.proxy and rt.status_code == 407:
                raise MuseProxyError("Proxy auth failed (HTTP 407)")
            if rt.status_code == 401:
                raise MuseAuthError("Session expired (/api/hatch/token HTTP 401)")
            if rt.status_code == 403:
                try:
                    err_tj = rt.json()
                except Exception:
                    err_tj = None
                block = classify_auth_block_payload(err_tj)
                if block:
                    b_reason, b_msg, b_url = block
                    raise MuseAuthError(b_msg, reason=b_reason, checkpoint_url=b_url)
            if rt.status_code != 200:
                raise NoiseFallbackError(f"/api/hatch/token HTTP {rt.status_code}: {rt.text[:200]}")

            if self.engine._harvest_response_cookies(rt, self.cookies, self.expires, ignore_deletions=True):
                rotated = True
            if rotated:
                self.engine._report_rotated_cookies(self.account_id, self.cookies, self.expires)

            tj = rt.json()
            token = tj.get("token") or ""
            if not token:
                raise NoiseFallbackError("/api/hatch/token returned no valid token")
            creds = {
                "vm_id": vm_id,
                "endpoint_url": endpoint_url,
                "token": token,
                "notary_token": tj.get("notary_token") or "",
                "ts": time.monotonic(),
            }
            with _TOKEN_CACHE_LOCK:
                _token_cache_set_locked(ckey, creds)
            return creds

    async def afetch_credentials(self, force_refresh: bool = False) -> dict:
        """Async Noise credential fetch using pooled curl_cffi AsyncSession (zero OS threads)."""
        from muse2api.engine import (
            MuseAuthError, MuseGenerationError, MuseProxyError, MuseSessionUnavailable,
            _amuse_http_request, _format_proxy_error, _http_request_errors,
            build_vm_wake_payload, classify_auth_block_payload,
        )
        ckey = self._cache_key()
        seeded_vm = None
        if not force_refresh:
            with _TOKEN_CACHE_LOCK:
                cached = _token_cache_get_locked(ckey)
                if cached and (time.monotonic() - cached["ts"]) < _TOKEN_TTL_SEC:
                    if cached.get("token"):
                        return cached
                    if cached.get("vm_id"):
                        seeded_vm = dict(cached)

        proxies = cffi_request_proxies(self.proxy)
        rotated = False
        if seeded_vm:
            vm_id = seeded_vm["vm_id"]
            endpoint_url = seeded_vm.get("endpoint_url") or f"wss://{vm_id}.metaaivm.com/"
        else:
            try:
                r = await _amuse_http_request(
                    "GET", "https://muse.ai/api/session",
                    headers=self._http_headers(), timeout=15,
                    allow_redirects=False, proxies=proxies, proxy_retries=1,
                )
            except _http_request_errors() as exc:
                if self.proxy:
                    raise MuseProxyError(_format_proxy_error("Proxy request to /api/session failed", exc)) from None
                raise MuseGenerationError(f"Network request to /api/session failed ({type(exc).__name__})") from None

            if self.proxy and r.status_code == 407:
                raise MuseProxyError("Proxy auth failed (HTTP 407)")
            if r.status_code == 401:
                raise MuseAuthError("Session expired (/api/session HTTP 401)")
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
                raise NoiseFallbackError(f"/api/session HTTP {r.status_code}")

            rotated = self.engine._harvest_response_cookies(r, self.cookies, self.expires, ignore_deletions=True)
            try:
                sj = r.json()
            except ValueError:
                raise NoiseFallbackError("Invalid non-JSON response on /api/session") from None
            if not isinstance(sj, dict) or sj.get("status") != "assigned":
                if rotated:
                    self.engine._report_rotated_cookies(self.account_id, self.cookies, self.expires)
                block = classify_auth_block_payload(sj)
                if block:
                    b_reason, b_msg, b_url = block
                    raise MuseAuthError(
                        b_msg, reason=b_reason, cookies=self.cookies,
                        cookies_exp=self.expires, rotated=rotated, checkpoint_url=b_url,
                    )
                issue = sj.get("vm_resolution_issue") if isinstance(sj, dict) else None
                retryable = isinstance(issue, dict) and str(issue.get("kind") or "").lower() == "retryable"
                raise MuseSessionUnavailable(
                    f"Workspace not assigned yet (status={sj.get('status') if isinstance(sj, dict) else 'bad'})",
                    self.cookies, self.expires, rotated,
                    status=str(sj.get("status") or "") if isinstance(sj, dict) else "",
                    retryable=retryable,
                )

            if str(sj.get("vm_state") or "").strip().upper() == "DISABLED":
                if rotated:
                    self.engine._report_rotated_cookies(self.account_id, self.cookies, self.expires)
                raise MuseAuthError(
                    "Muse VM is disabled on this account, cannot generate or chat",
                    reason="vm_disabled",
                    cookies=self.cookies,
                    cookies_exp=self.expires,
                    rotated=rotated,
                )

            vm_id = sj.get("vm_id")
            endpoint_url = sj.get("endpoint_url") or (f"wss://{vm_id}.metaaivm.com/" if vm_id else "")
            if not vm_id or not endpoint_url:
                raise NoiseFallbackError("/api/session missing vm_id or endpoint_url")

            if sj.get("vm_state") != "RUNNING" and sj.get("vm_state") != "DISABLED":
                try:
                    rw = await _amuse_http_request(
                        "POST", "https://muse.ai/api/hatch/vm/wake",
                        headers={**self._http_headers(), "Content-Type": "application/json"},
                        json=build_vm_wake_payload(vm_id, trigger="mount"),
                        timeout=10, allow_redirects=False, proxies=proxies,
                    )
                    if self.engine._harvest_response_cookies(rw, self.cookies, self.expires, ignore_deletions=True):
                        rotated = True
                except Exception:
                    pass

        token_body: dict = {"vmAddress": endpoint_url, "vmName": vm_id}
        if force_refresh:
            token_body["force_refresh"] = True
        try:
            rt = await _amuse_http_request(
                "POST", "https://muse.ai/api/hatch/token",
                headers={**self._http_headers(), "Content-Type": "application/json"},
                json=token_body,
                timeout=15, allow_redirects=False, proxies=proxies, proxy_retries=1,
            )
        except _http_request_errors() as exc:
            if self.proxy:
                raise MuseProxyError(_format_proxy_error("Proxy request to /api/hatch/token failed", exc)) from None
            raise NoiseFallbackError(f"Network request to /api/hatch/token failed ({type(exc).__name__})") from None

        if self.proxy and rt.status_code == 407:
            raise MuseProxyError("Proxy auth failed (HTTP 407)")
        if rt.status_code == 401:
            raise MuseAuthError("Session expired (/api/hatch/token HTTP 401)")
        if rt.status_code == 403:
            try:
                err_tj = rt.json()
            except Exception:
                err_tj = None
            block = classify_auth_block_payload(err_tj)
            if block:
                b_reason, b_msg, b_url = block
                raise MuseAuthError(b_msg, reason=b_reason, checkpoint_url=b_url)
        if rt.status_code != 200:
            raise NoiseFallbackError(f"/api/hatch/token HTTP {rt.status_code}: {rt.text[:200]}")

        if self.engine._harvest_response_cookies(rt, self.cookies, self.expires, ignore_deletions=True):
            rotated = True
        if rotated:
            self.engine._report_rotated_cookies(self.account_id, self.cookies, self.expires)

        tj = rt.json()
        token = tj.get("token") or ""
        if not token:
            raise NoiseFallbackError("/api/hatch/token returned no valid token")
        creds = {
            "vm_id": vm_id,
            "endpoint_url": endpoint_url,
            "token": token,
            "notary_token": tj.get("notary_token") or "",
            "ts": time.monotonic(),
        }
        with _TOKEN_CACHE_LOCK:
            _token_cache_set_locked(ckey, creds)
        return creds

    def _open_ws(self, creds: dict):
        from muse2api.engine import MUSE_CHROME_UA, MuseGenerationError, MuseProxyError

        params = [
            ("vm_id", creds["vm_id"]),
            ("auth_token", creds["token"]),
        ]
        if creds.get("notary_token"):
            params.append(("notary_token", creds["notary_token"]))
        params.extend([
            ("app_id", "hatch-web"),
            ("app_version", "2"),
            ("request_id", str(uuid.uuid4())),
        ])
        ws_url = "wss://hatch.metaaivm.com/v1/noise?" + urllib.parse.urlencode(params)
        ws_kw: dict = {
            "timeout": 25,
            "origin": "https://muse.ai",
            "header": [
                f"User-Agent: {MUSE_CHROME_UA}",
                "Accept-Language: en-US,en;q=0.9",
                "Accept-Encoding: gzip, deflate, br, zstd",
                "Cache-Control: no-cache",
                "Pragma: no-cache",
            ],
        }
        if self.proxy:
            parsed = urllib.parse.urlsplit(self.proxy["server"])
            if parsed.scheme in ("socks5", "socks5h"):
                # Reuse HTTPProxyRelay for SOCKS5 so websocket-client never needs extra deps.
                self._relay = HTTPProxyRelay(self.proxy)
                rp = urllib.parse.urlsplit(self._relay.url)
                ws_kw["http_proxy_host"] = rp.hostname
                ws_kw["http_proxy_port"] = rp.port
                ws_kw["proxy_type"] = "http"
            else:
                ws_kw["http_proxy_host"] = parsed.hostname
                ws_kw["http_proxy_port"] = parsed.port or 80
                ws_kw["proxy_type"] = "http"
                if self.proxy.get("username") or self.proxy.get("password"):
                    ws_kw["http_proxy_auth"] = (self.proxy.get("username", ""), self.proxy.get("password", ""))
        try:
            self.ws = websocket.create_connection(ws_url, **ws_kw)
        except Exception as exc:
            self.close()
            if self.proxy and any(k in str(exc).lower() for k in ("proxy", "tunnel", "407", "timed out", "connection refused", "reset")):
                raise MuseProxyError(f"Proxy request to Noise gateway failed ({type(exc).__name__})") from None
            raise NoiseFallbackError(f"Noise WebSocket connection failed: {type(exc).__name__}: {str(exc)[:160]}") from None

        try:
            nx = NoiseXX()
            self.ws.send_binary(nx.write_msg1(_pb_bytes(1, os.urandom(32))))
            msg2 = self.ws.recv()
            if isinstance(msg2, str):
                msg2 = msg2.encode("latin-1")
            nx.read_msg2(msg2)
            self.ws.send_binary(nx.write_msg3(b""))
            self.send_cs, self.recv_cs = nx.split()
        except Exception as exc:
            self.close()
            raise NoiseFallbackError(f"Noise handshake failed: {type(exc).__name__}: {str(exc)[:160]}") from None

    def connect(self, reuse_pool: bool = True):
        ckey = self._cache_key()
        self._reused_conn = False
        if reuse_pool:
            pooled = _checkout_warm_conn(ckey)
            if pooled is not None:
                self.ws = pooled["ws"]
                self._relay = pooled.get("relay")
                self.send_cs = pooled["send_cs"]
                self.recv_cs = pooled["recv_cs"]
                self._stream_id = pooled["stream_id"]
                self._vm_id = pooled.get("vm_id") or ""
                self._assemblies.clear()
                self._reused_conn = True
                return self._vm_id

        creds = self._fetch_credentials(force_refresh=False)
        try:
            self._open_ws(creds)
            self._vm_id = creds["vm_id"]
            return self._vm_id
        except Exception as first_exc:
            from muse2api.engine import MuseAuthError, MuseProxyError
            if isinstance(first_exc, (MuseAuthError, MuseProxyError)):
                raise
            # Cached token may have expired; retry once with a fresh token.
            invalidate_token_cache(self.account_id)
            creds = self._fetch_credentials(force_refresh=True)
            self._open_ws(creds)
            self._vm_id = creds["vm_id"]
            return self._vm_id

    def release_to_pool(self):
        """Return a healthy, clean Noise connection to the warm pool for reuse."""
        if self.ws is None or self.send_cs is None or self.recv_cs is None or self._assemblies:
            self.close()
            return
        entry = {
            "ws": self.ws,
            "relay": self._relay,
            "send_cs": self.send_cs,
            "recv_cs": self.recv_cs,
            "stream_id": self._stream_id,
            "vm_id": getattr(self, "_vm_id", ""),
        }
        self.ws = None
        self._relay = None
        self.send_cs = None
        self.recv_cs = None
        _checkin_warm_conn(self._cache_key(), entry)

    def _send_reset(self, stream_id: int, code: int = 0, reason: str = "done"):
        if self.ws is None or self.send_cs is None:
            return
        try:
            rst = _pb_varint(1, code) + _pb_bytes(2, reason.encode("utf-8"))
            svc_frame = _pb_varint(1, stream_id) + _pb_bytes(5, rst)
            svc_req = _pb_bytes(2, svc_frame)
            for frame in encode_transport_frames(svc_req):
                self.ws.send_binary(self.send_cs.encrypt_with_ad(b"", frame))
        except Exception:
            pass

    def _post_chat_stream(self, items: list[dict], session_id: str, timeout: float = 30.0) -> str:
        """Send POST /chat/stream; transparently reconnect once if a warm pooled socket went stale."""
        reused = getattr(self, "_reused_conn", False)
        for attempt in range(2):
            try:
                code, _, body = self.request("POST", "/chat/stream", {"items": items, "session_id": session_id}, timeout=timeout)
                if code not in (200, 201, 202):
                    raise NoiseFallbackError(f"Noise /chat/stream HTTP {code}: {body.decode('utf-8', 'replace')[:240]}")
                ack_txt = body.decode("utf-8", "replace").strip().splitlines()[0] if body else "{}"
                try:
                    ack = json.loads(ack_txt)
                    if isinstance(ack, dict) and ack.get("session_id"):
                        return str(ack["session_id"])
                except Exception:
                    pass
                return session_id
            except (websocket.WebSocketException, OSError, TimeoutError, RuntimeError):
                if attempt == 0 and reused:
                    self.close()
                    self._reused_conn = False
                    self.connect(reuse_pool=False)
                    continue
                raise

    def _open_subscribe(self, session_id: str, timeout: float = 15.0) -> tuple[int, str] | None:
        """Open real-time NDJSON push subscription on /chat/subscribe. Returns (stream_id, initial_buf) or None."""
        sub_sid = self._send_req("POST", "/chat/subscribe", json.dumps({"session_id": session_id}).encode("utf-8"))
        deadline = time.monotonic() + timeout
        buf = ""
        while time.monotonic() < deadline:
            ev = self._recv_frame(timeout=max(1.0, deadline - time.monotonic()))
            if ev["stream_id"] != sub_sid:
                continue
            if ev["kind"] == "response":
                r = ev["response"]
                if r["status"] != 200:
                    if not r["end_body"]:
                        # Drain error body so pooled socket stays clean
                        try:
                            d_end = time.monotonic() + 2.0
                            while time.monotonic() < d_end:
                                dev = self._recv_frame(timeout=1.0)
                                if dev["stream_id"] == sub_sid and (
                                    (dev["kind"] == "body_chunk" and dev["body_chunk"]["end_body"])
                                    or dev["kind"] == "reset"
                                ):
                                    break
                        except Exception:
                            pass
                    return None
                if r["body"]:
                    buf += r["body"].decode("utf-8", "replace")
                return sub_sid, buf
            if ev["kind"] == "reset":
                return None
        return None

    def close(self):
        ws, self.ws = self.ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        relay, self._relay = self._relay, None
        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass
        self._assemblies.clear()

    def _recv_frame(self, timeout: float = 30.0) -> dict:
        self.ws.settimeout(timeout)
        while True:
            raw = self.ws.recv()
            if isinstance(raw, str):
                raw = raw.encode("latin-1")
            pt = self.recv_cs.decrypt_with_ad(b"", raw)
            chunk_id = chunk_idx = 0
            total_chunks = 1
            payload = b""
            for fn, wt, v in _pb_parse(pt):
                if fn == 1 and wt == 0:
                    chunk_id = v
                elif fn == 2 and wt == 0:
                    chunk_idx = v
                elif fn == 3 and wt == 0:
                    total_chunks = v
                elif fn == 4 and wt == 2:
                    payload = v
            if total_chunks <= 1:
                return decode_service_response(payload)
            if chunk_idx < 0 or chunk_idx >= total_chunks:
                continue
            entry = self._assemblies.setdefault(chunk_id, (total_chunks, {}))
            entry[1][chunk_idx] = payload
            if len(entry[1]) == total_chunks:
                del self._assemblies[chunk_id]
                full = b"".join(entry[1][i] for i in range(total_chunks))
                return decode_service_response(full)

    def _send_req(self, verb: str, path: str, body: bytes = b"", service: int = 0,
                  extra_headers: list[tuple[str, str]] | None = None) -> int:
        self._stream_id += 1
        sid = self._stream_id
        hdrs = []
        if verb != "GET":
            hdrs.append(("Content-Type", "application/json"))
        if extra_headers:
            hdrs.extend(extra_headers)
        hdrs.append(("x-request-id", str(uuid.uuid4())))
        hdrs.append(("x-app-id", "hatch-web"))
        hdrs.append(("Accept-Language", "en-US"))
        svc_req = encode_http_request(sid, verb, path, hdrs, body=body, end_body=True, service=service)
        for frame in encode_transport_frames(svc_req):
            self.ws.send_binary(self.send_cs.encrypt_with_ad(b"", frame))
        return sid

    def request(self, verb: str, path: str, json_body: dict | None = None, timeout: float = 30.0) -> tuple[int, list, bytes]:
        body = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        sid = self._send_req(verb, path, body=body)
        status = 0
        headers: list = []
        chunks: list[bytes] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ev = self._recv_frame(timeout=max(1.0, deadline - time.monotonic()))
            if ev["stream_id"] != sid:
                continue
            if ev["kind"] == "response":
                r = ev["response"]
                status, headers = r["status"], r["headers"]
                if r["body"]:
                    chunks.append(r["body"])
                if r["end_body"]:
                    return status, headers, b"".join(chunks)
            elif ev["kind"] == "body_chunk":
                bc = ev["body_chunk"]
                if bc["data"]:
                    chunks.append(bc["data"])
                if bc["end_body"]:
                    return status, headers, b"".join(chunks)
            elif ev["kind"] == "reset":
                raise RuntimeError(f"Noise stream {sid} reset: {ev['reset']}")
        raise TimeoutError(f"Noise request {verb} {path} timed out")

    @staticmethod
    def _parse_content_range(val: str) -> tuple[int, int, int | None] | None:
        m = re.match(r"^\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", str(val or ""), re.I)
        if not m:
            return None
        start, end = int(m.group(1)), int(m.group(2))
        if end < start:
            return None
        total = None if m.group(3) == "*" else int(m.group(3))
        return start, end, total

    def download_to_file(self, path: str, dest_path: str, timeout: float = 180.0,
                         resume_state: dict | None = None) -> tuple[int, dict, int, str]:
        """Stream binary response straight to disk, supporting HTTP Range resume across retries."""
        state = resume_state if resume_state is not None else {}
        resume_from = int(state.get("bytes_written") or 0)
        extra_hdrs = [("Range", f"bytes={resume_from}-")] if resume_from > 0 else None
        sid = self._send_req("GET", path, body=b"", extra_headers=extra_hdrs)
        deadline = time.monotonic() + timeout
        f = None
        try:
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"timeout downloading {path}")
                try:
                    ev = self._recv_frame(timeout=max(0.5, min(20.0, rem)))
                except (TimeoutError, websocket.WebSocketTimeoutException):
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timeout downloading {path}") from None
                    raise TimeoutError("download stream stalled (timeout)") from None
                if ev["stream_id"] != sid:
                    continue
                if ev["kind"] == "response":
                    r = ev["response"]
                    r_status = r["status"]
                    r_hdrs = {k.lower(): v for k, v in r["headers"]}
                    opened_resume = False
                    if resume_from > 0:
                        if r_status == 206:
                            parsed = self._parse_content_range(r_hdrs.get("content-range", ""))
                            etag_ok = (not state.get("etag") or not r_hdrs.get("etag")
                                       or state.get("etag") == r_hdrs.get("etag"))
                            disk_ok = os.path.isfile(dest_path) and os.path.getsize(dest_path) >= resume_from
                            if parsed and parsed[0] == resume_from and etag_ok and disk_ok:
                                f = open(dest_path, "r+b")
                                f.truncate(resume_from)
                                f.seek(resume_from)
                                state["status"] = 200
                                if parsed[2] is not None:
                                    state["expected_total"] = parsed[2]
                                if not state.get("etag") and r_hdrs.get("etag"):
                                    state["etag"] = r_hdrs["etag"]
                                if "content-type" not in state.get("headers", {}) and "content-type" in r_hdrs:
                                    state.setdefault("headers", {})["content-type"] = r_hdrs["content-type"]
                                opened_resume = True
                            else:
                                self._send_reset(sid)
                                state.clear()
                                raise RuntimeError("download range mismatch")
                        elif r_status == 416:
                            if state.get("expected_total") == resume_from and resume_from > 0:
                                return 200, dict(state.get("headers") or {}), resume_from, state["hasher"].hexdigest()
                            state.clear()
                            raise RuntimeError("download range not satisfiable")
                    if not opened_resume:
                        state.clear()
                        state["status"] = r_status
                        state["headers"] = r_hdrs
                        state["etag"] = r_hdrs.get("etag")
                        try:
                            state["expected_total"] = int(r_hdrs["content-length"]) if "content-length" in r_hdrs else None
                        except ValueError:
                            state["expected_total"] = None
                        state["hasher"] = hashlib.sha256()
                        state["bytes_written"] = 0
                        f = open(dest_path, "wb")
                    if r["body"]:
                        f.write(r["body"])
                        state["hasher"].update(r["body"])
                        state["bytes_written"] += len(r["body"])
                    if r["end_body"]:
                        f.flush()
                        exp = state.get("expected_total")
                        if state["status"] == 200 and exp is not None and state["bytes_written"] < exp:
                            raise RuntimeError(f"truncated download ({state['bytes_written']}/{exp})")
                        return state["status"], dict(state["headers"]), state["bytes_written"], state["hasher"].hexdigest()
                elif ev["kind"] == "body_chunk":
                    bc = ev["body_chunk"]
                    if bc["data"] and f is not None:
                        f.write(bc["data"])
                        state["hasher"].update(bc["data"])
                        state["bytes_written"] += len(bc["data"])
                    if bc["end_body"]:
                        if f is not None:
                            f.flush()
                        exp = state.get("expected_total")
                        if state.get("status") == 200 and exp is not None and state.get("bytes_written", 0) < exp:
                            raise RuntimeError(f"truncated download ({state['bytes_written']}/{exp})")
                        return (
                            int(state.get("status") or 0),
                            dict(state.get("headers") or {}),
                            int(state.get("bytes_written") or 0),
                            state["hasher"].hexdigest() if "hasher" in state else hashlib.sha256().hexdigest(),
                        )
                elif ev["kind"] == "reset":
                    raise RuntimeError(f"download stream reset: {ev['reset']}")
        finally:
            if f is not None:
                try:
                    f.flush()
                    f.close()
                except OSError:
                    pass

    def upload_file_chunked(self, rel_path: str, data: bytes, timeout: float = 60.0):
        from muse2api.engine import MuseGenerationError
        n = len(data)
        if n == 0:
            code, _, body = self.request("POST", "/fs/write", {
                "path": rel_path, "data_base64": "", "overwrite": True, "append": False, "create_parent": True,
            }, timeout=timeout)
            if code != 200:
                raise MuseGenerationError(f"Failed to upload reference file (HTTP {code}): {body[:160]!r}")
            return
        for idx, offset in enumerate(range(0, n, _FS_WRITE_CHUNK)):
            chunk = data[offset:offset + _FS_WRITE_CHUNK]
            code, _, body = self.request("POST", "/fs/write", {
                "path": rel_path,
                "data_base64": base64.b64encode(chunk).decode("ascii"),
                "overwrite": idx == 0,
                "append": idx > 0,
                "create_parent": True,
            }, timeout=timeout)
            if code != 200:
                raise MuseGenerationError(f"Failed to upload reference file (HTTP {code}): {body[:160]!r}")

    def delete_file(self, rel_path: str):
        try:
            self.request("POST", "/fs/delete", {"path": rel_path, "recursive": False}, timeout=10.0)
        except Exception:
            pass

    def delete_session(self, session_id: str, timeout: float = 15.0) -> bool:
        """Delete a Muse side-chat session via Noise POST /api/session/delete."""
        if not session_id:
            return False
        try:
            from muse2api import rust_bridge
            if rust_bridge.is_running(self.engine.cfg):
                creds = self._fetch_credentials(force_refresh=False)
                return bool(rust_bridge.delete_session_via_rust(self, creds, session_id, timeout=timeout))
        except Exception:
            pass

        self.connect(reuse_pool=True)
        can_reuse = False
        try:
            for attempt in range(3):
                code, _, _ = self.request(
                    "POST",
                    "/api/session/delete",
                    {"method": "/api/session/delete", "session_id": session_id},
                    timeout=timeout,
                )
                if 200 <= code < 300:
                    can_reuse = True
                    return True
                if code == 409 and attempt < 2:
                    time.sleep(0.5)
                    continue
                can_reuse = code < 500
                return False
            return False
        except Exception:
            return False
        finally:
            if can_reuse:
                self.release_to_pool()
            else:
                self.close()

    def rename_session(self, session_id: str, title: str, timeout: float = 15.0) -> bool:
        """Rename a Muse side-chat session via Noise POST /api/session/rename."""
        if not session_id or not title:
            return False
        self.connect(reuse_pool=True)
        can_reuse = False
        try:
            code, _, _ = self.request(
                "POST",
                "/api/session/rename",
                {"method": "/api/session/rename", "session_id": session_id, "title": title[:240]},
                timeout=timeout,
            )
            can_reuse = code < 500
            return 200 <= code < 300
        except Exception:
            return False
        finally:
            if can_reuse:
                self.release_to_pool()
            else:
                self.close()

    def _prepare_items(self, prompt: str, refs: list[str],
                       attachments: list[dict] | None = None) -> tuple[list[dict], set[str], list[str]]:
        from muse2api.engine import (
            CHAT_ATTACHMENT_MIME_EXT, MAX_CHAT_ATTACHMENTS, MAX_CHAT_ATTACHMENT_TOTAL_BYTES,
            MAX_REFERENCE_IMAGES, MAX_REFERENCE_TOTAL_BYTES, REFERENCE_MIME_EXT,
            MuseGenerationError, _MIB,
        )
        atts = list(attachments or ())
        if atts:
            if len(refs) + len(atts) > MAX_CHAT_ATTACHMENTS:
                raise MuseGenerationError(f"Maximum {MAX_CHAT_ATTACHMENTS} chat attachments allowed")
        elif len(refs) > MAX_REFERENCE_IMAGES:
            raise MuseGenerationError(f"Maximum {MAX_REFERENCE_IMAGES} reference files allowed")
        items: list[dict] = []
        upload_hashes: set[str] = set()
        uploaded_paths: list[str] = []
        total_bytes = 0
        max_total = MAX_CHAT_ATTACHMENT_TOTAL_BYTES if atts else MAX_REFERENCE_TOTAL_BYTES

        def _append_file(raw: bytes, b64: str, mime: str, fname: str, ext: str, idx: int, prefix: str):
            nonlocal total_bytes
            total_bytes += len(raw)
            if total_bytes > max_total:
                raise MuseGenerationError(f"Total attachment size exceeds {max_total // _MIB} MiB limit")
            upload_hashes.add(hashlib.sha256(raw).hexdigest())
            if mime.startswith("image/") and len(raw) <= _INLINE_IMAGE_MAX_BYTES:
                items.append({
                    "type": "image",
                    "mime_type": mime,
                    "data_base64": b64,
                    "filename": fname,
                })
            else:
                rel_path = f"user/files/{prefix}_{uuid.uuid4().hex[:12]}_{idx}{ext}"
                self.upload_file_chunked(rel_path, raw)
                uploaded_paths.append(rel_path)
                items.append({
                    "type": "file_ref",
                    "mime_type": mime,
                    "path": rel_path,
                    "filename": fname,
                })

        for idx, val in enumerate(refs, 1):
            if not val:
                continue
            b64, mime = self.engine._normalize_image(val)
            if not b64:
                raise MuseGenerationError(f"Failed to read reference file #{idx}")
            try:
                raw = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise MuseGenerationError(f"Invalid encoding for reference file #{idx}") from None
            ext = REFERENCE_MIME_EXT.get(mime, ".bin")
            _append_file(raw, b64, mime, f"reference_{idx}{ext}", ext, idx, "ref")

        for idx, att in enumerate(atts, 1):
            norm = att if (isinstance(att, dict) and att.get("data_url") and att.get("mime")) else self.engine.normalize_chat_attachment(att)
            data_url = str(norm["data_url"])
            _, _, b64 = data_url.partition(",")
            mime = str(norm["mime"])
            try:
                raw = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise MuseGenerationError(f"Invalid encoding for chat attachment #{idx}") from None
            ext = CHAT_ATTACHMENT_MIME_EXT.get(mime, ".bin")
            fname = str(norm.get("filename") or f"attachment_{idx}{ext}")
            _append_file(raw, b64, mime, fname, ext, idx, "chat")

        if prompt:
            items.append({"type": "text", "text": prompt})
        return items, upload_hashes, uploaded_paths

    def _is_daemon_turn_idle(self) -> bool:
        try:
            c, _, b = self.request("GET", "/health", timeout=8.0)
            if c != 200:
                return False
            h = json.loads(b.decode("utf-8", "replace"))
            return self._is_health_payload_idle(h)
        except Exception:
            return False

    def _is_daemon_actively_working(self) -> bool:
        """Fail-safe inverse: True only on HTTP 200 JSON with active background work."""
        try:
            c, _, b = self.request("GET", "/health", timeout=5.0)
            if c != 200:
                return False
            h = json.loads(b.decode("utf-8", "replace"))
            return not self._is_health_payload_idle(h)
        except Exception:
            return False

    @staticmethod
    def _is_health_payload_idle(h: dict) -> bool:
        """True only when Muse /health shows zero active turns, subagents, or tool calls."""
        if h.get("video_publication_in_flight"):
            return False
        if h.get("root_turn_active"):
            return False
        rw = h.get("runtime_work")
        if isinstance(rw, dict):
            for k in ("active_count", "active_internal", "active_user_facing"):
                val = rw.get(k)
                if val is not None and int(val) > 0:
                    return False
            items = rw.get("items")
            if isinstance(items, list) and len(items) > 0:
                return False
            ch = rw.get("active_children")
            if isinstance(ch, dict):
                for ck in ("subagent", "tool_call", "tracked_subprocess"):
                    val = ch.get(ck)
                    if val is not None and int(val) > 0:
                        return False
        for k in (
            "active_turn_count",
            "active_subagent_count",
            "active_runtime_work_count",
            "active_delivery_count",
            "active_suspend_blocking_runtime_work",
        ):
            val = h.get(k)
            if val is not None and int(val) > 0:
                return False
        atc = h.get("active_turn_count")
        return atc is not None and int(atc) == 0

    def _sleep_cancelable(self, seconds: float, stop_event=None) -> bool:
        if stop_event is not None:
            return stop_event.wait(seconds)
        time.sleep(seconds)
        return False

    def _download_candidate(self, cand: dict, expect: str, upload_hashes: set[str],
                            deadline: float, on_progress=None) -> dict | None:
        from muse2api.engine import MuseGenerationError, MuseProxyError
        ws_path = cand["path"]
        if on_progress:
            try:
                on_progress(85)
            except Exception:
                pass
        fd, tmp_path = tempfile.mkstemp(prefix=".noise_dl_", dir=self.engine.cfg.media_dir)
        os.close(fd)
        try:
            dl_url = "/fs/raw/" + urllib.parse.quote(ws_path, safe="/")
            grace = 90.0 if expect == "video" else 45.0
            dl_deadline = time.monotonic() + min(180.0, max(grace, deadline - time.monotonic()))
            dl_state: dict = {}
            dl_res = None
            for dl_try in range(3):
                rem = dl_deadline - time.monotonic()
                if rem <= 0:
                    raise MuseGenerationError(f"download failed: timeout downloading {dl_url}")
                if dl_try > 0:
                    if dl_try >= 2:
                        time.sleep(min(1.0, max(0.0, dl_deadline - time.monotonic())))
                    self.close()
                    try:
                        self.connect(reuse_pool=False)
                    except MuseProxyError:
                        if dl_try >= 2 or time.monotonic() >= dl_deadline:
                            raise
                        continue
                    except (NoiseFallbackError, websocket.WebSocketException, OSError, TimeoutError, RuntimeError) as reconn_exc:
                        if dl_try >= 2 or time.monotonic() >= dl_deadline:
                            raise MuseGenerationError(f"download failed: {reconn_exc}") from None
                        continue
                rem = dl_deadline - time.monotonic()
                if rem <= 0:
                    raise MuseGenerationError(f"download failed: timeout downloading {dl_url}")
                try:
                    dl_res = self.download_to_file(
                        dl_url, tmp_path, timeout=rem, resume_state=dl_state,
                    )
                    break
                except (websocket.WebSocketException, OSError, TimeoutError, RuntimeError) as dl_exc:
                    if dl_try >= 2 or time.monotonic() >= dl_deadline:
                        raise MuseGenerationError(f"download failed: {dl_exc}") from None
            dl_code, dl_hdrs, byte_len, digest = dl_res
            if dl_code != 200 or byte_len <= 0:
                os.unlink(tmp_path)
                return None
            if digest in upload_hashes:
                log.warning("Noise matched an uploaded reference asset, ignoring and continuing to wait: %s", ws_path)
                os.unlink(tmp_path)
                return None
            mime = cand.get("mime") or dl_hdrs.get("content-type", "").split(";", 1)[0].strip()
            ext = self.engine._pick_ext(mime, ws_path, expect)
            kind = "video" if ext in _VIDEO_EXTS else "image"
            if expect == "video" and kind != "video":
                os.unlink(tmp_path)
                raise MuseGenerationError(f"Expected video output, got image ({ext})")
            name = f"{uuid.uuid4().hex}{ext}"
            dst = os.path.join(self.engine.cfg.media_dir, name)
            os.replace(tmp_path, dst)
            return {
                "path": dst, "filename": name, "size": byte_len, "ext": ext,
                "mime": mime, "kind": kind, "via": "noise",
                "w": cand.get("w") or 0, "h": cand.get("h") or 0,
            }
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    @staticmethod
    def _is_commentary_payload(pl: dict) -> bool:
        """Return True if a Noise chat payload represents internal commentary/narration."""
        if not isinstance(pl, dict):
            return False
        meta = pl.get("metadata")
        if isinstance(meta, dict):
            if meta.get("message_kind") == "commentary" or meta.get("recipient") == "commentary":
                return True
        return False

    @staticmethod
    def _extract_status_text(pl: dict) -> str:
        """Extract non-generic activity_text from an agent.status payload."""
        if not isinstance(pl, dict):
            return ""
        text = str(pl.get("activity_text") or "").strip()
        code = str(pl.get("activity_code") or "").strip().lower()
        if not text:
            return ""
        if text.lower() in {"is working", "is responding", "working", "responding", "thinking"}:
            return ""
        if code in {"online", "idle"}:
            return ""
        return text

    @staticmethod
    def _extract_done_text(pl: dict) -> str:
        """Extract assistant text from a delta.message_done payload."""
        if not isinstance(pl, dict):
            return ""
        tr = pl.get("transcript")
        if isinstance(tr, dict):
            parts: list[str] = []
            for m in (tr.get("messages") or []):
                if not isinstance(m, dict):
                    continue
                if NoiseClient._is_commentary_payload(m):
                    continue
                for c in (m.get("content") or []):
                    if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
                        parts.append(str(c["text"]))
            if parts:
                return "".join(parts).strip()
        return str(pl.get("display_text") or pl.get("content") or "").strip()

    @staticmethod
    def _is_local_rust_worker_error(exc: Exception) -> bool:
        from muse2api.engine import (
            MuseAuthError, MuseGenerationError, MuseModelRefusalError,
            MuseProxyError, MuseQuotaExhaustedError, MuseServiceBusyError,
            MuseSessionUnavailable,
        )
        if isinstance(exc, (
            MuseAuthError, MuseProxyError, MuseQuotaExhaustedError,
            MuseServiceBusyError, MuseModelRefusalError, MuseGenerationError,
            MuseSessionUnavailable, NoiseFallbackError, asyncio.TimeoutError, TimeoutError,
        )):
            return False
        return True

    async def agenerate(self, prompt: str, expect: str = "image", timeout: float = 240.0,
                        on_progress=None, reference_images: list[str] | None = None) -> dict:
        """Async zero-thread generation via Rust Noise worker (10k+ concurrent) with Python fallback."""
        from muse2api import rust_bridge
        deadline = time.monotonic() + max(1.0, float(timeout))
        refs_list = list(reference_images or ())
        creds = await self.afetch_credentials(force_refresh=False)
        self._schedule_falco_async(creds.get("vm_id") or "")
        try:
            try:
                return await rust_bridge.agenerate_via_rust(
                    self, creds, prompt, expect, max(1.0, deadline - time.monotonic()),
                    refs_list, on_progress=on_progress,
                )
            except NoiseFallbackError:
                invalidate_token_cache(self.account_id)
                creds = await self.afetch_credentials(force_refresh=True)
                return await rust_bridge.agenerate_via_rust(
                    self, creds, prompt, expect, max(1.0, deadline - time.monotonic()),
                    refs_list, on_progress=on_progress,
                )
        except Exception as rust_exc:
            rem = deadline - time.monotonic()
            if not self._is_local_rust_worker_error(rust_exc) or rem <= 5.0:
                raise
            log.warning("Async Rust Noise worker error, falling back to Python Noise client: %s", rust_exc)
            return await asyncio.to_thread(
                self.generate,
                prompt,
                expect=expect,
                timeout=rem,
                on_progress=on_progress,
                reference_images=refs_list,
                _use_rust=False,
            )

    def generate(self, prompt: str, expect: str = "image", timeout: float = 240.0,
                 on_progress=None, reference_images: list[str] | None = None,
                 stop_event=None, *, _use_rust: bool = True) -> dict:
        from muse2api.engine import (
            MuseGenerationError, MuseModelRefusalError, MuseQuotaExhaustedError, MuseServiceBusyError,
        )
        deadline = time.monotonic() + max(1.0, float(timeout))
        refs_list = list(reference_images or ())

        falco_emitted = not _use_rust
        # Fast-path: delegate to Rust tokio Noise worker when running (zero GIL, 1000+ concurrent).
        if _use_rust:
            try:
                from muse2api import rust_bridge
                if rust_bridge.is_running(self.engine.cfg) and stop_event is None:
                    creds = self._fetch_credentials(force_refresh=False)
                    self._schedule_falco_sync(creds.get("vm_id") or "")
                    falco_emitted = True
                    try:
                        return rust_bridge.generate_via_rust(
                            self, creds, prompt, expect, max(1.0, deadline - time.monotonic()),
                            refs_list, on_progress=on_progress,
                        )
                    except NoiseFallbackError:
                        invalidate_token_cache(self.account_id)
                        creds = self._fetch_credentials(force_refresh=True)
                        return rust_bridge.generate_via_rust(
                            self, creds, prompt, expect, max(1.0, deadline - time.monotonic()),
                            refs_list, on_progress=on_progress,
                        )
            except Exception as rust_exc:
                if not self._is_local_rust_worker_error(rust_exc):
                    raise
                log.warning("Rust Noise worker error, falling back to Python Noise client: %s", rust_exc)

        vm_id = self.connect(reuse_pool=True)
        if not falco_emitted:
            self._schedule_falco_sync(vm_id)

        uploaded_paths: list[str] = []
        session_id = str(uuid.uuid4())
        sub_sid: int | None = None
        can_reuse = False
        try:
            items, upload_hashes, uploaded_paths = self._prepare_items(prompt, list(reference_images or ()))
            if time.monotonic() >= deadline:
                raise MuseGenerationError("Preparation timed out before sending prompt")
            if stop_event is not None and stop_event.is_set():
                raise MuseGenerationError("Client disconnected, task stopped")

            session_id = self._post_chat_stream(items, session_id, timeout=30.0)
            if on_progress:
                try:
                    on_progress(20)
                except Exception:
                    pass

            os.makedirs(self.engine.cfg.media_dir, exist_ok=True)
            seen_paths: set[str] = set()
            t_sent = time.monotonic()
            progress_40 = False
            progress_60 = False
            builtin_sent = 0
            nudge_sent = 0
            nudged_mid = ""
            nudged_txt = ""
            nudge_at: float | None = None
            nudge_prompt = (
                "No media file was produced yet. Execute the built-in generation tool now and deliver the "
                "finished file directly without a text-only confirmation. If generation fails or is blocked, "
                "start your reply with [MUSE_ERR:QUOTA_7D], [MUSE_ERR:QUOTA_24H], [MUSE_ERR:QUOTA], "
                "[MUSE_ERR:REGION], [MUSE_ERR:BUSY], or [MUSE_ERR:POLICY], followed by the exact reason."
            )

            # Push-first real-time NDJSON subscription (zero polling traffic).
            sub_open = self._open_subscribe(session_id, timeout=min(15.0, max(3.0, deadline - time.monotonic())))
            if sub_open is not None:
                sub_sid, nd_buf = sub_open
                last_asst_txt = ""
                last_asst_mid = ""
                msg_texts: dict[str, list[str]] = {}
                task_done_at: float | None = None
                pending_media_seen = False
                last_event_at = time.monotonic()

                while time.monotonic() < deadline:
                    if stop_event is not None and stop_event.is_set():
                        try:
                            self.request("POST", "/chat/cancel", {"session_id": session_id}, timeout=5.0)
                        except Exception:
                            pass
                        raise MuseGenerationError("Client disconnected, task stopped")

                    # Process any buffered NDJSON lines before reading next frame.
                    while "\n" in nd_buf:
                        line, nd_buf = nd_buf.split("\n", 1)
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        evn = obj.get("event") or ""
                        pl = obj.get("payload") or {}
                        if not isinstance(pl, dict):
                            continue

                        if evn == "delta.presentation":
                            cands = _extract_presentation_candidates([{"event_name": "delta.presentation", "payload": pl}], expect)
                            for cand in cands:
                                if cand["path"] in seen_paths:
                                    continue
                                seen_paths.add(cand["path"])
                                # Close subscription stream cleanly before downloading so frames stay separated.
                                self._send_reset(sub_sid)
                                sub_sid = None
                                out = self._download_candidate(cand, expect, upload_hashes, deadline, on_progress=on_progress)
                                if out:
                                    can_reuse = True
                                    return out
                                sub_open2 = self._open_subscribe(session_id, timeout=8.0)
                                if sub_open2:
                                    sub_sid, nd_buf = sub_open2
                                break
                            if sub_sid is None:
                                break
                        elif evn == "agent.status":
                            act = (pl.get("activity_code") or "").lower()
                            if not progress_40 and on_progress and act in ("working", "making_something", "responding"):
                                progress_40 = True
                                try:
                                    on_progress(40)
                                except Exception:
                                    pass
                            if not progress_60 and on_progress and act == "making_something":
                                progress_60 = True
                                try:
                                    on_progress(60)
                                except Exception:
                                    pass
                        elif evn == "delta.text_append":
                            mid = str(pl.get("message_id") or "")
                            txt_piece = pl.get("text")
                            if mid and isinstance(txt_piece, str):
                                chunks = msg_texts.setdefault(mid, [])
                                chunks.append(txt_piece)
                                acc_txt = "".join(chunks)
                                if self.engine._streaming_quota_ready(acc_txt):
                                    try:
                                        self._send_req("POST", "/chat/cancel", json.dumps({"session_id": session_id}).encode("utf-8"))
                                    except Exception:
                                        pass
                                    raise MuseQuotaExhaustedError(self.engine._summarize_model_error(acc_txt, kind="quota"))
                        elif evn == "delta.message_done":
                            mid = str(pl.get("message_id") or "")
                            full_txt = self._extract_done_text(pl) or "".join(msg_texts.get(mid, ())).strip()
                            if full_txt:
                                last_asst_txt = full_txt
                                last_asst_mid = mid
                                if self.engine._media_status_pending(full_txt):
                                    pending_media_seen = True
                                cands = _extract_presentation_candidates([{"event_name": "message.assistant", "display_text": full_txt, "payload": pl}], expect)
                                for cand in cands:
                                    if cand["path"] in seen_paths:
                                        continue
                                    seen_paths.add(cand["path"])
                                    self._send_reset(sub_sid)
                                    sub_sid = None
                                    out = self._download_candidate(cand, expect, upload_hashes, deadline, on_progress=on_progress)
                                    if out:
                                        can_reuse = True
                                        return out
                                    sub_open2 = self._open_subscribe(session_id, timeout=8.0)
                                    if sub_open2:
                                        sub_sid, nd_buf = sub_open2
                                    break
                                if sub_sid is None:
                                    break
                                if self.engine._media_quota_exhausted(full_txt):
                                    raise MuseQuotaExhaustedError(self.engine._summarize_model_error(full_txt, kind="quota"))
                                refusal = self.engine._media_refusal_text(full_txt, expect)
                                if refusal:
                                    raise MuseModelRefusalError(self.engine._summarize_model_error(refusal, kind="refusal"))
                                if (expect == "video" and builtin_sent < 2
                                        and _BUILTIN_PROMPT_RE.search(full_txt)
                                        and not self.engine._media_quota_exhausted(full_txt)
                                        and not self.engine._media_region_blocked(full_txt)
                                        and not self.engine._media_service_busy(full_txt)):
                                    builtin_sent += 1
                                    log.info("[Noise Video Channel] Assistant asked for channel selection, auto-replying to use built-in channel")
                                    self._send_req("POST", "/chat/stream", json.dumps({
                                        "session_id": session_id,
                                        "items": [{"type": "text", "text": "Use the built-in Muse video channel for this generation only."}],
                                    }).encode("utf-8"))
                                    task_done_at = None
                                    last_asst_txt = ""
                        elif evn == "task.status":
                            st_val = (pl.get("status") or "").lower()
                            sub_cnt = int(pl.get("active_subagent_count") or 0)
                            ag_id = str(pl.get("agent_id") or "")
                            root_id = str(pl.get("root_agent_id") or "")
                            is_subagent_ev = bool(ag_id and root_id and ag_id != root_id)
                            if not is_subagent_ev and st_val in ("completed", "failed", "idle") and sub_cnt == 0:
                                task_done_at = time.monotonic()
                            elif st_val == "running":
                                task_done_at = None

                    if sub_sid is None:
                        break

                    if task_done_at is not None and last_asst_txt:
                        settle_wait = 6.0 if pending_media_seen else 3.0
                        if (time.monotonic() - task_done_at) >= settle_wait:
                            self._send_reset(sub_sid)
                            sub_sid = None
                            hist_evs: list[dict] = []
                            idle_confirmed = False
                            for check_idx in range(2):
                                if check_idx > 0:
                                    if (deadline - time.monotonic()) <= 3.0:
                                        idle_confirmed = False
                                        break
                                    if self._sleep_cancelable(2.0, stop_event):
                                        raise MuseGenerationError("Client disconnected, task stopped")
                                h_code, _, h_body = self.request(
                                    "GET", f"/chat/history?limit=25&session_id={urllib.parse.quote(session_id)}", timeout=10.0,
                                )
                                if h_code == 200:
                                    try:
                                        evs = (json.loads(h_body.decode("utf-8", "replace")).get("result") or {}).get("chat_events") or []
                                        hist_evs = evs
                                        for cand in _extract_presentation_candidates(evs, expect):
                                            if cand["path"] not in seen_paths:
                                                seen_paths.add(cand["path"])
                                                out = self._download_candidate(cand, expect, upload_hashes, deadline, on_progress=on_progress)
                                                if out:
                                                    can_reuse = True
                                                    return out
                                    except Exception:
                                        pass
                                if not self._is_daemon_turn_idle():
                                    idle_confirmed = False
                                    break
                                idle_confirmed = True
                            if idle_confirmed:
                                try:
                                    _raise_classified_failure(self.engine, last_asst_txt, hist_evs, expect)
                                except (MuseQuotaExhaustedError, MuseModelRefusalError, MuseServiceBusyError):
                                    raise
                                except MuseGenerationError:
                                    if (
                                        nudge_sent == 0
                                        and (deadline - time.monotonic()) > 35.0
                                        and not self.engine._is_negative_media_reply(last_asst_txt)
                                    ):
                                        nudge_sent += 1
                                        nudged_mid = last_asst_mid
                                        nudged_txt = last_asst_txt
                                        nudge_at = time.monotonic()
                                        log.info("[Noise Nudge] VM idle without media on session %s, nudging execution", session_id[:8])
                                        try:
                                            n_code, _, _ = self.request("POST", "/chat/stream", {
                                                "session_id": session_id,
                                                "items": [{"type": "text", "text": nudge_prompt}],
                                            }, timeout=20.0)
                                            if n_code in (200, 201, 202):
                                                break
                                        except Exception:
                                            pass
                                    raise
                            break

                    if task_done_at is not None and (time.monotonic() - task_done_at) >= 6.0:
                        self._send_reset(sub_sid)
                        sub_sid = None
                        break

                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    wait_slice = min(2.0 if (stop_event is not None or task_done_at is not None) else 10.0, max(0.5, rem))
                    try:
                        ev = self._recv_frame(timeout=wait_slice)
                    except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
                        if (time.monotonic() - last_event_at) >= 25.0:
                            log.warning("Noise subscription silent timeout (25s), falling back to history polling for session %s", session_id[:8])
                            try:
                                self._send_reset(sub_sid)
                            except Exception:
                                pass
                            sub_sid = None
                            break
                        continue
                    except (websocket.WebSocketException, OSError, RuntimeError) as exc:
                        log.warning("Noise subscription stream interrupted (%s), falling back to history polling for session %s", type(exc).__name__, session_id[:8])
                        sub_sid = None
                        self.close()
                        if self._sleep_cancelable(1.0, stop_event):
                            raise MuseGenerationError("Client disconnected, task stopped")
                        try:
                            self.connect(reuse_pool=False)
                        except NoiseFallbackError as reconn_exc:
                            raise MuseGenerationError(f"Failed to reconnect to Muse VM session: {reconn_exc}") from None
                        break

                    if ev["stream_id"] != sub_sid:
                        continue
                    last_event_at = time.monotonic()
                    if ev["kind"] == "body_chunk":
                        bc = ev["body_chunk"]
                        if bc["data"]:
                            nd_buf += bc["data"].decode("utf-8", "replace")
                        if bc["end_body"]:
                            sub_sid = None
                            break
                    elif ev["kind"] == "reset":
                        sub_sid = None
                        break

            # Fallback polling loop (only entered if /chat/subscribe failed, dropped, or closed early).
            last_txt = ""
            txt_stable = 0
            idle_polls = 0
            quota_stable = 0
            refusal_stable = 0
            last_msg_id = ""
            reconnects = 0
            first_poll = True

            while time.monotonic() < deadline:
                if first_poll:
                    first_poll = False
                elif self._sleep_cancelable(2.0, stop_event):
                    try:
                        self.request("POST", "/chat/cancel", {"session_id": session_id}, timeout=5.0)
                    except Exception:
                        pass
                    raise MuseGenerationError("Client disconnected, task stopped")

                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                try:
                    h_code, _, h_body = self.request(
                        "GET", f"/chat/history?limit=25&session_id={urllib.parse.quote(session_id)}",
                        timeout=min(20.0, max(5.0, rem)),
                    )
                except (websocket.WebSocketException, OSError, TimeoutError, RuntimeError) as exc:
                    if time.monotonic() >= deadline and isinstance(exc, (TimeoutError, websocket.WebSocketTimeoutException)):
                        break
                    reconnects += 1
                    if reconnects > 3 or time.monotonic() >= deadline:
                        raise MuseGenerationError(f"Lost connection to Muse VM session ({type(exc).__name__})") from None
                    log.warning("Noise polling interrupted, reconnect #%d to recover session %s", reconnects, session_id[:8])
                    self.close()
                    if self._sleep_cancelable(1.5, stop_event):
                        raise MuseGenerationError("Client disconnected, task stopped")
                    try:
                        self.connect(reuse_pool=False)
                    except NoiseFallbackError as reconn_exc:
                        raise MuseGenerationError(f"Failed to reconnect to Muse VM session: {reconn_exc}") from None
                    continue
                elapsed = time.monotonic() - t_sent
                if not progress_60 and on_progress and elapsed >= (30.0 if expect == "video" else 12.0):
                    progress_60 = True
                    try:
                        on_progress(60)
                    except Exception:
                        pass
                if h_code == 404:
                    if elapsed > 30.0:
                        raise MuseGenerationError("Muse did not create generation session (404)")
                    continue
                if h_code != 200:
                    continue

                try:
                    parsed = json.loads(h_body.decode("utf-8", "replace"))
                    events = (parsed.get("result") or {}).get("chat_events") or []
                except Exception:
                    continue

                cands = _extract_presentation_candidates(events, expect)
                for cand in cands:
                    ws_path = cand["path"]
                    if ws_path in seen_paths:
                        continue
                    seen_paths.add(ws_path)
                    out = self._download_candidate(cand, expect, upload_hashes, deadline, on_progress=on_progress)
                    if out:
                        can_reuse = True
                        return out

                asst_msgs = [e for e in events if e.get("event_name") == "message.assistant"]
                if not asst_msgs:
                    continue
                if not progress_40 and on_progress:
                    progress_40 = True
                    try:
                        on_progress(40)
                    except Exception:
                        pass
                latest = asst_msgs[-1]
                cur_msg_id = str(latest.get("message_id") or "")
                cur_txt = (latest.get("display_text") or (latest.get("payload") or {}).get("display_text") or "").strip()
                ready = bool(latest.get("display_text_ready"))
                if not cur_txt:
                    continue
                if nudge_at is not None and (time.monotonic() - nudge_at) < 15.0:
                    stale_pre_nudge = (bool(nudged_mid) and cur_msg_id == nudged_mid) or (
                        not nudged_mid and bool(nudged_txt) and cur_txt == nudged_txt
                    )
                    if stale_pre_nudge:
                        continue

                if cur_txt == last_txt and cur_msg_id == last_msg_id:
                    txt_stable += 1
                else:
                    last_txt, last_msg_id, txt_stable = cur_txt, cur_msg_id, 0
                    idle_polls = 0
                    quota_stable = 0
                    refusal_stable = 0

                if not ready:
                    continue

                if (expect == "video" and builtin_sent < 2 and txt_stable >= 2
                        and _BUILTIN_PROMPT_RE.search(cur_txt)
                        and not self.engine._media_quota_exhausted(cur_txt)
                        and not self.engine._media_region_blocked(cur_txt)
                        and not self.engine._media_service_busy(cur_txt)):
                    builtin_sent += 1
                    log.info("[Noise Video Channel] Assistant asked for channel selection, auto-replying to use built-in channel")
                    self.request("POST", "/chat/stream", {
                        "session_id": session_id,
                        "items": [{"type": "text", "text": "Use the built-in Muse video channel for this generation only."}],
                    }, timeout=20.0)
                    last_txt, txt_stable = "", 0
                    continue

                if self.engine._media_quota_exhausted(cur_txt):
                    quota_stable += 1
                    if quota_stable >= 2 and elapsed > 4.0:
                        raise MuseQuotaExhaustedError(self.engine._summarize_model_error(cur_txt, kind="quota"))
                    continue

                refusal = self.engine._media_refusal_text(cur_txt, expect)
                if refusal:
                    refusal_stable += 1
                    if refusal_stable >= 3 and elapsed > 6.0:
                        raise MuseModelRefusalError(self.engine._summarize_model_error(refusal, kind="refusal"))
                    continue

                if txt_stable >= 2 and elapsed > 8.0:
                    if self._is_daemon_turn_idle():
                        idle_polls += 1
                    else:
                        idle_polls = 0
                    needed_idle = 6 if self.engine._media_status_pending(cur_txt) else 2
                    if idle_polls >= needed_idle:
                        try:
                            _raise_classified_failure(self.engine, cur_txt, events, expect)
                        except (MuseQuotaExhaustedError, MuseModelRefusalError, MuseServiceBusyError):
                            raise
                        except MuseGenerationError:
                            if (
                                nudge_sent == 0
                                and (deadline - time.monotonic()) > 35.0
                                and not self.engine._is_negative_media_reply(cur_txt)
                            ):
                                nudge_sent += 1
                                nudged_mid = cur_msg_id
                                nudged_txt = cur_txt
                                nudge_at = time.monotonic()
                                log.info("[Noise Nudge] Poll idle without media on session %s, nudging execution", session_id[:8])
                                try:
                                    n_code, _, _ = self.request("POST", "/chat/stream", {
                                        "session_id": session_id,
                                        "items": [{"type": "text", "text": nudge_prompt}],
                                    }, timeout=20.0)
                                    if n_code in (200, 201, 202):
                                        last_txt, txt_stable, idle_polls = "", 0, 0
                                        continue
                                except Exception:
                                    pass
                            raise
                else:
                    idle_polls = 0

            if sub_sid is not None:
                try:
                    self._send_reset(sub_sid)
                except Exception:
                    pass
                sub_sid = None
            # Actively abort the timed-out Muse turn so the VM stops retrying in the background.
            try:
                self.request("POST", "/chat/cancel", {"session_id": session_id}, timeout=5.0)
            except Exception:
                pass
            raise MuseGenerationError("Generation timed out with no output media")
        finally:
            if sub_sid is not None:
                self._send_reset(sub_sid)
                can_reuse = False
            for rp in uploaded_paths:
                self.delete_file(rp)
            if can_reuse and sub_sid is None:
                self.release_to_pool()
            else:
                self.close()

    async def achat_stream(self, prompt: str, timeout: float = 300.0,
                           reference_images: list[str] | None = None,
                           emit_events: bool = False,
                           session_id: str | None = None, baseline_seq: int = 0,
                           turn_meta: dict | None = None,
                           attachments: list[dict] | None = None):
        """Async zero-thread chat stream via Rust Noise worker (10k+ concurrent)."""
        from muse2api import rust_bridge
        deadline = time.monotonic() + max(1.0, float(timeout))
        refs_list = list(reference_images or ())
        atts_list = list(attachments or ())
        creds = await self.afetch_credentials(force_refresh=False)
        self._schedule_falco_async(creds.get("vm_id") or "", thread_id=session_id)
        yielded = False
        rust_kwargs: dict = {}
        if emit_events:
            rust_kwargs["emit_events"] = True
        if session_id:
            rust_kwargs["session_id"] = session_id
        if baseline_seq:
            rust_kwargs["baseline_seq"] = baseline_seq
        if turn_meta is not None:
            rust_kwargs["turn_meta"] = turn_meta
        if atts_list:
            rust_kwargs["attachments"] = atts_list
        try:
            try:
                async for piece in rust_bridge.achat_stream_via_rust(
                    self, creds, prompt, max(1.0, deadline - time.monotonic()),
                    refs_list, **rust_kwargs,
                ):
                    yielded = True
                    yield piece
                return
            except NoiseFallbackError:
                if yielded:
                    raise
                invalidate_token_cache(self.account_id)
                creds = await self.afetch_credentials(force_refresh=True)
                async for piece in rust_bridge.achat_stream_via_rust(
                    self, creds, prompt, max(1.0, deadline - time.monotonic()),
                    refs_list, **rust_kwargs,
                ):
                    yielded = True
                    yield piece
                return
        except Exception as rust_exc:
            rem = deadline - time.monotonic()
            if yielded or not self._is_local_rust_worker_error(rust_exc) or rem <= 5.0:
                raise
            log.warning("Async Rust Noise chat worker error, falling back to Python Noise client: %s", rust_exc)
            stop_ev = threading.Event()
            sync_gen = self.chat_stream(
                prompt,
                timeout=rem,
                stop_event=stop_ev,
                reference_images=refs_list,
                emit_events=emit_events,
                session_id=session_id,
                baseline_seq=baseline_seq,
                turn_meta=turn_meta,
                attachments=atts_list or None,
                _use_rust=False,
            )
            _end = object()

            def _next_piece():
                try:
                    return next(sync_gen)
                except StopIteration:
                    return _end

            try:
                while True:
                    piece = await asyncio.to_thread(_next_piece)
                    if piece is _end:
                        return
                    yielded = True
                    yield piece
            finally:
                stop_ev.set()
                try:
                    await asyncio.to_thread(sync_gen.close)
                except Exception:
                    pass

    def chat_stream(self, prompt: str, timeout: float = 300.0,
                    stop_event=None, reference_images: list[str] | None = None,
                    emit_events: bool = False,
                    session_id: str | None = None, baseline_seq: int = 0,
                    turn_meta: dict | None = None,
                    attachments: list[dict] | None = None,
                    *, _use_rust: bool = True):
        from muse2api.engine import MuseGenerationError
        deadline = time.monotonic() + max(1.0, float(timeout))
        refs_list = list(reference_images or ())
        atts_list = list(attachments or ())

        falco_emitted = not _use_rust
        # Fast-path: delegate real-time chat stream to Rust tokio Noise worker when running.
        if _use_rust:
            yielded = False
            try:
                from muse2api import rust_bridge
                if rust_bridge.is_running(self.engine.cfg):
                    creds = self._fetch_credentials(force_refresh=False)
                    self._schedule_falco_sync(creds.get("vm_id") or "", thread_id=session_id)
                    falco_emitted = True
                    rust_kwargs: dict = {}
                    if emit_events:
                        rust_kwargs["emit_events"] = True
                    if session_id:
                        rust_kwargs["session_id"] = session_id
                    if baseline_seq:
                        rust_kwargs["baseline_seq"] = baseline_seq
                    if turn_meta is not None:
                        rust_kwargs["turn_meta"] = turn_meta
                    if atts_list:
                        rust_kwargs["attachments"] = atts_list
                    try:
                        for piece in rust_bridge.chat_stream_via_rust(
                            self, creds, prompt, max(1.0, deadline - time.monotonic()),
                            refs_list, stop_event=stop_event, **rust_kwargs,
                        ):
                            yielded = True
                            yield piece
                        return
                    except NoiseFallbackError:
                        if yielded:
                            raise
                        invalidate_token_cache(self.account_id)
                        creds = self._fetch_credentials(force_refresh=True)
                        for piece in rust_bridge.chat_stream_via_rust(
                            self, creds, prompt, max(1.0, deadline - time.monotonic()),
                            refs_list, stop_event=stop_event, **rust_kwargs,
                        ):
                            yielded = True
                            yield piece
                        return
            except Exception as rust_exc:
                if yielded or not self._is_local_rust_worker_error(rust_exc):
                    raise
                log.warning("Rust Noise chat worker error, falling back to Python Noise client: %s", rust_exc)

        vm_id = self.connect(reuse_pool=True)
        if not falco_emitted:
            self._schedule_falco_sync(vm_id, thread_id=session_id)

        uploaded_paths: list[str] = []
        session_id = (session_id or "").strip() or str(uuid.uuid4())
        max_seq = int(baseline_seq or 0)
        sub_sid: int | None = None
        can_reuse = False
        try:
            items, upload_hashes, uploaded_paths = self._prepare_items(
                prompt, list(reference_images or ()), attachments=atts_list or None
            )
            session_id = self._post_chat_stream(items, session_id, timeout=30.0)
            if turn_meta is not None:
                turn_meta["session_id"] = session_id
                turn_meta["seq"] = max_seq

            sent = ""
            skipped_ids: set[str] = set()
            commentary_buf: dict[str, str] = {}
            last_status = ""
            seen_media_paths: set[str] = set()
            pending_media: list[tuple[str, dict]] = []

            def _collect_media(ev_list: list[dict]):
                if not emit_events:
                    return
                for exp in ("video", "image"):
                    for cand in _extract_presentation_candidates(ev_list, exp):
                        if cand["path"] not in seen_media_paths:
                            seen_media_paths.add(cand["path"])
                            pending_media.append((exp, cand))

            def _flush_chat_media():
                if not emit_events:
                    return
                nonlocal max_seq, sub_sid, can_reuse
                if sub_sid is not None:
                    self._send_reset(sub_sid)
                    sub_sid = None
                    can_reuse = False
                is_err_reply = (
                    self.engine._media_quota_exhausted(sent)
                    or self.engine._media_region_blocked(sent)
                    or self.engine._media_service_busy(sent)
                )
                if not pending_media and not is_err_reply and (
                    self.engine._media_status_pending(sent) or self._is_daemon_actively_working()
                ):
                    idle_polls = 0
                    hist_fail = 0
                    while time.monotonic() < deadline:
                        if stop_event is not None and stop_event.is_set():
                            return
                        try:
                            hc, _, hb = self.request(
                                "GET", f"/chat/history?limit=25&session_id={urllib.parse.quote(session_id)}",
                                timeout=10.0,
                            )
                            if hc == 200:
                                hist_fail = 0
                                evs = (json.loads(hb.decode("utf-8", "replace")).get("result") or {}).get("chat_events") or []
                                fresh = []
                                for e in evs:
                                    try:
                                        es = int(e.get("seq") or 0)
                                        if es > max_seq:
                                            max_seq = es
                                            if turn_meta is not None:
                                                turn_meta["seq"] = max_seq
                                        if baseline_seq > 0 and 0 < es <= baseline_seq:
                                            continue
                                    except (TypeError, ValueError):
                                        pass
                                    fresh.append(e)
                                _collect_media(fresh)
                            else:
                                hist_fail += 1
                        except Exception:
                            hist_fail += 1
                        if pending_media or hist_fail >= 3:
                            break
                        if self._is_daemon_turn_idle():
                            idle_polls += 1
                            if idle_polls >= 2:
                                break
                        else:
                            idle_polls = 0
                        if self._sleep_cancelable(2.0, stop_event):
                            return
                if not pending_media:
                    return
                os.makedirs(self.engine.cfg.media_dir, exist_ok=True)
                for exp, cand in pending_media:
                    if time.monotonic() >= deadline or (stop_event is not None and stop_event.is_set()):
                        break
                    try:
                        out = self._download_candidate(cand, exp, upload_hashes, deadline)
                        if out:
                            yield ("media", {
                                "filename": out["filename"],
                                "kind": out["kind"],
                                "mime": out.get("mime") or "",
                                "size": int(out.get("size") or 0),
                            })
                    except Exception:
                        pass
            sub_open = self._open_subscribe(session_id, timeout=min(15.0, max(3.0, deadline - time.monotonic())))
            if sub_open is not None:
                sub_sid, nd_buf = sub_open
                current_mid = ""
                while time.monotonic() < deadline:
                    if stop_event is not None and stop_event.is_set():
                        try:
                            self.request("POST", "/chat/cancel", {"session_id": session_id}, timeout=5.0)
                        except Exception:
                            pass
                        return

                    while "\n" in nd_buf:
                        line, nd_buf = nd_buf.split("\n", 1)
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        evn = obj.get("event") or ""
                        try:
                            ev_seq = int(obj.get("seq") or 0)
                            if ev_seq > max_seq:
                                max_seq = ev_seq
                                if turn_meta is not None:
                                    turn_meta["seq"] = max_seq
                            if baseline_seq > 0 and 0 < ev_seq <= baseline_seq:
                                continue
                        except (TypeError, ValueError):
                            pass
                        pl = obj.get("payload") or {}
                        if not isinstance(pl, dict):
                            continue
                        if evn == "delta.presentation":
                            _collect_media([{"event_name": "delta.presentation", "payload": pl}])
                            continue
                        if evn == "agent.status":
                            if emit_events:
                                st_txt = self._extract_status_text(pl)
                                if st_txt and st_txt != last_status:
                                    last_status = st_txt
                                    yield ("reasoning", st_txt)
                            continue
                        mid = str(pl.get("message_id") or "")
                        is_comm = self._is_commentary_payload(pl)
                        if evn == "delta.message_start":
                            if mid and (is_comm or str(pl.get("role") or "").strip().lower() == "user"):
                                skipped_ids.add(mid)
                            continue
                        if evn == "delta.text_append":
                            txt_piece = pl.get("text")
                            if is_comm or (mid and mid in skipped_ids):
                                if mid:
                                    skipped_ids.add(mid)
                                if emit_events and is_comm and isinstance(txt_piece, str) and txt_piece:
                                    if mid:
                                        commentary_buf[mid] = commentary_buf.get(mid, "") + txt_piece
                                    yield ("reasoning", txt_piece)
                                continue
                            if isinstance(txt_piece, str) and txt_piece:
                                if current_mid and mid and mid != current_mid:
                                    sep = "\n\n"
                                    sent += sep
                                    yield ("text", sep) if emit_events else sep
                                current_mid = mid or current_mid
                                sent += txt_piece
                                yield ("text", txt_piece) if emit_events else txt_piece
                        elif evn in ("delta.message_done", "message.assistant"):
                            if is_comm or (mid and mid in skipped_ids):
                                if mid:
                                    skipped_ids.add(mid)
                                if emit_events and is_comm and not commentary_buf.get(mid):
                                    comm_txt = str(pl.get("display_text") or pl.get("content") or "").strip()
                                    if comm_txt:
                                        yield ("reasoning", comm_txt)
                                continue
                            full_txt = self._extract_done_text(pl)
                            _collect_media([{"event_name": "message.assistant", "display_text": full_txt, "payload": pl}])
                            if full_txt and not sent:
                                sent = full_txt
                                yield ("text", full_txt) if emit_events else full_txt
                        elif evn == "task.status":
                            st_val = (pl.get("status") or "").lower()
                            sub_cnt = int(pl.get("active_subagent_count") or 0)
                            ag_id = str(pl.get("agent_id") or "")
                            root_id = str(pl.get("root_agent_id") or "")
                            is_subagent_ev = bool(ag_id and root_id and ag_id != root_id)
                            if not is_subagent_ev and st_val in ("completed", "failed", "idle") and sub_cnt == 0:
                                self._send_reset(sub_sid)
                                sub_sid = None
                                if sent or pending_media:
                                    yield from _flush_chat_media()
                                    can_reuse = True
                                    return
                                break

                    if sub_sid is None:
                        break
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    wait_slice = min(1.0 if stop_event is not None else 15.0, max(0.3, rem))
                    try:
                        ev = self._recv_frame(timeout=wait_slice)
                    except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
                        continue
                    except (websocket.WebSocketException, OSError, RuntimeError):
                        sub_sid = None
                        self.close()
                        if sent:
                            return
                        try:
                            self.connect(reuse_pool=False)
                        except NoiseFallbackError as reconn_exc:
                            raise MuseGenerationError(f"Failed to reconnect to Muse VM session: {reconn_exc}") from None
                        break

                    if ev["stream_id"] != sub_sid:
                        continue
                    if ev["kind"] == "body_chunk":
                        bc = ev["body_chunk"]
                        if bc["data"]:
                            nd_buf += bc["data"].decode("utf-8", "replace")
                        if bc["end_body"]:
                            sub_sid = None
                            if sent or pending_media:
                                yield from _flush_chat_media()
                                can_reuse = True
                                return
                            break
                    elif ev["kind"] == "reset":
                        sub_sid = None
                        if sent or pending_media:
                            yield from _flush_chat_media()
                            return
                        break

            # Fallback polling if /chat/subscribe failed or finished without yielding text.
            stable = 0
            reconnects = 0
            while time.monotonic() < deadline:
                if self._sleep_cancelable(0.5, stop_event):
                    try:
                        self.request("POST", "/chat/cancel", {"session_id": session_id}, timeout=5.0)
                    except Exception:
                        pass
                    return
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                try:
                    h_code, _, h_body = self.request(
                        "GET", f"/chat/history?limit=15&session_id={urllib.parse.quote(session_id)}",
                        timeout=min(15.0, max(5.0, rem)),
                    )
                except (websocket.WebSocketException, OSError, TimeoutError, RuntimeError) as exc:
                    if time.monotonic() >= deadline and isinstance(exc, (TimeoutError, websocket.WebSocketTimeoutException)):
                        break
                    reconnects += 1
                    if reconnects > 2 or time.monotonic() >= deadline:
                        raise MuseGenerationError(f"Lost connection to Muse VM session ({type(exc).__name__})") from None
                    self.close()
                    if self._sleep_cancelable(1.0, stop_event):
                        return
                    try:
                        self.connect(reuse_pool=False)
                    except NoiseFallbackError as reconn_exc:
                        raise MuseGenerationError(f"Failed to reconnect to Muse VM session: {reconn_exc}") from None
                    continue
                if h_code != 200:
                    continue
                try:
                    events = (json.loads(h_body.decode("utf-8", "replace")).get("result") or {}).get("chat_events") or []
                except Exception:
                    continue
                asst_msgs = [
                    e for e in events
                    if e.get("event_name") == "message.assistant"
                    and not self._is_commentary_payload(e.get("payload") or {})
                    and not self._is_commentary_payload(e)
                    and (not baseline_seq or int(e.get("seq") or 0) > baseline_seq)
                ]
                for e in events:
                    try:
                        ev_seq = int(e.get("seq") or 0)
                        if ev_seq > max_seq:
                            max_seq = ev_seq
                            if turn_meta is not None:
                                turn_meta["seq"] = max_seq
                    except (TypeError, ValueError):
                        pass
                fresh_evs = []
                for e in events:
                    try:
                        es = int(e.get("seq") or 0)
                    except (TypeError, ValueError):
                        es = 0
                    if not baseline_seq or es == 0 or es > baseline_seq:
                        fresh_evs.append(e)
                _collect_media(fresh_evs)
                if not asst_msgs and not pending_media:
                    continue
                cur = "\n\n".join(
                    (e.get("display_text") or (e.get("payload") or {}).get("display_text") or "").strip()
                    for e in asst_msgs
                    if (e.get("display_text") or (e.get("payload") or {}).get("display_text") or "").strip()
                )
                all_ready = all(bool(e.get("display_text_ready")) for e in asst_msgs)
                if cur and cur != sent:
                    delta = cur[len(sent):] if cur.startswith(sent) else cur
                    sent = cur
                    stable = 0
                    if delta:
                        yield ("text", delta) if emit_events else delta
                elif sent or pending_media:
                    stable += 1
                    if all_ready and stable >= 3 and self._is_daemon_turn_idle():
                        yield from _flush_chat_media()
                        can_reuse = True
                        return
                    if all_ready and stable >= 12:
                        yield from _flush_chat_media()
                        can_reuse = True
                        return
            if not sent and not pending_media:
                raise MuseGenerationError("Timed out waiting for Muse reply")
        finally:
            if sub_sid is not None:
                self._send_reset(sub_sid)
                can_reuse = False
            for rp in uploaded_paths:
                self.delete_file(rp)
            if can_reuse and sub_sid is None:
                self.release_to_pool()
            else:
                self.close()
