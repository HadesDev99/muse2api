"""In-app VPN provider management & automated WireGuard provisioning (Surfshark + Proton VPN).

Zero new pip dependencies: reuses OpenSSL when available with pure-Python RFC 7748 (X25519)
and RFC 8032 (Ed25519) fallbacks for Windows environments without OpenSSL, and curl_cffi
(already installed) for direct session reuse after one-click browser authentication.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import logging
import math
import os
import random
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.request
import uuid

from curl_cffi import requests as cffi_requests

from muse2api.proxy import cffi_request_proxies, public_proxy

log = logging.getLogger("muse2api.vpn_providers")

SUPPORTED_VPN_PROVIDERS = ("surfshark", "proton")
DEFAULT_VPN_COUNTRIES = ("US", "CA", "GB", "AU", "JP", "SG")
COUNTRY_ALIASES = {"UK": "GB"}

SURFSHARK_START_URL = "https://my.surfshark.com/vpn/manual-setup/main/wireguard"
SURFSHARK_KEYS_API = "https://my.surfshark.com/vpn/p_api/v1/account/users/public-keys"
SURFSHARK_SUB_API = "https://my.surfshark.com/vpn/p_api/v1/payment/subscriptions/current"
SURFSHARK_ME_API = "https://my.surfshark.com/vpn/p_api/v1/account/users/me"
SURFSHARK_CLUSTERS_URL = "https://api.surfshark.com/v4/server/clusters/generic"
SURFSHARK_ADDRESS = "10.14.0.2/16"
SURFSHARK_DNS = "162.252.172.57, 149.154.159.92"
SURFSHARK_MAX_KEYS = 50
SURFSHARK_PER_KEY = 10
SURFSHARK_RECOMMENDED_MAX = 25
SURFSHARK_MAX_BATCH = 50

PROTON_START_URL = "https://account.protonvpn.com/downloads"
PROTON_DEFAULT_API_ORIGIN = "https://account.protonvpn.com"
PROTON_DEFAULT_PLUS_MAX = 10
PROTON_DEFAULT_FREE_MAX = 1
PROTON_MAX_BATCH = 20
PROTON_DELINQUENT_GRACE_DAYS = 14

WG_PORT = 51820

_PKCS8_X25519_PREFIX = bytes.fromhex("302e020100300506032b656e04220420")
_SPKI_X25519_PREFIX = bytes.fromhex("302a300506032b656e032100")
_PKCS8_ED25519_PREFIX = bytes.fromhex("302e020100300506032b657004220420")
_SPKI_ED25519_PREFIX = bytes.fromhex("302a300506032b6570032100")

# RFC 7748 / RFC 8032 prime field p = 2^255 - 19
_P = (1 << 255) - 19
_A24 = 121665
_ED_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_ED_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_ED_BY = 46316835694926478169428394003475163141307993866256225615783033603165251855960
_ED_B = (_ED_BX, _ED_BY, 1, (_ED_BX * _ED_BY) % _P)


class VpnProviderError(ValueError):
    """Domain error for VPN account management or WireGuard provisioning."""

    def __init__(
        self,
        message: str,
        *,
        needs_reauth: bool = False,
        status_code: int = 0,
        proxy_error: bool = False,
    ) -> None:
        super().__init__(message)
        self.needs_reauth = bool(needs_reauth)
        self.status_code = int(status_code)
        self.proxy_error = bool(proxy_error)


def _clamp_scalar(raw32: bytes) -> bytes:
    buf = bytearray(raw32)
    buf[0] &= 248
    buf[31] &= 127
    buf[31] |= 64
    return bytes(buf)


def _x25519_base_py(scalar_bytes: bytes) -> bytes:
    """Pure-Python RFC 7748 scalar multiplication with basepoint u = 9."""
    k = int.from_bytes(_clamp_scalar(scalar_bytes), "little")
    x_1 = 9
    x_2, z_2 = 1, 0
    x_3, z_3 = x_1, 1
    swap = 0
    for t in range(254, -1, -1):
        k_t = (k >> t) & 1
        swap ^= k_t
        if swap:
            x_2, x_3 = x_3, x_2
            z_2, z_3 = z_3, z_2
        swap = k_t
        a = (x_2 + z_2) % _P
        aa = (a * a) % _P
        b = (x_2 - z_2) % _P
        bb = (b * b) % _P
        e = (aa - bb) % _P
        c = (x_3 + z_3) % _P
        d = (x_3 - z_3) % _P
        da = (d * a) % _P
        cb = (c * b) % _P
        s1 = (da + cb) % _P
        s2 = (da - cb) % _P
        x_3 = (s1 * s1) % _P
        z_3 = (x_1 * ((s2 * s2) % _P)) % _P
        x_2 = (aa * bb) % _P
        z_2 = (e * ((aa + _A24 * e) % _P)) % _P
    if swap:
        x_2, x_3 = x_3, x_2
        z_2, z_3 = z_3, z_2
    u = (x_2 * pow(z_2, _P - 2, _P)) % _P
    return u.to_bytes(32, "little")


def _ed_add(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Extended Twisted Edwards point addition (RFC 8032 Section 5.1.4)."""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _ED_D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _ed_scalarmult(scalar_int: int, pt: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    res = (0, 1, 1, 0)
    cur = pt
    k = scalar_int
    while k > 0:
        if k & 1:
            res = _ed_add(res, cur)
        cur = _ed_add(cur, cur)
        k >>= 1
    return res


def _ed25519_public_from_seed_py(seed: bytes) -> tuple[bytes, bytes]:
    """Return (ed25519_pub_bytes, x25519_priv_bytes) from a 32-byte Ed25519 seed."""
    x_priv = _clamp_scalar(hashlib.sha512(seed).digest()[:32])
    s = int.from_bytes(x_priv, "little")
    x, y, z, _ = _ed_scalarmult(s, _ED_B)
    z_inv = pow(z, _P - 2, _P)
    ax = (x * z_inv) % _P
    ay = (y * z_inv) % _P
    enc = bytearray(ay.to_bytes(32, "little"))
    enc[31] |= (ax & 1) << 7
    return bytes(enc), x_priv


def generate_x25519_keypair(*, force_python: bool = False) -> tuple[str, str]:
    """Return (private_key_b64, public_key_b64) for Surfshark WireGuard."""
    if not force_python:
        openssl_bin = shutil.which("openssl")
        if openssl_bin:
            try:
                priv_der = subprocess.check_output(
                    [openssl_bin, "genpkey", "-algorithm", "X25519", "-outform", "DER"],
                    stderr=subprocess.DEVNULL,
                )
                pub_der = subprocess.check_output(
                    [openssl_bin, "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
                    input=priv_der,
                    stderr=subprocess.DEVNULL,
                )
                if (
                    len(priv_der) == 48
                    and priv_der.startswith(_PKCS8_X25519_PREFIX)
                    and len(pub_der) == 44
                    and pub_der.startswith(_SPKI_X25519_PREFIX)
                ):
                    return (
                        base64.b64encode(priv_der[-32:]).decode("ascii"),
                        base64.b64encode(pub_der[-32:]).decode("ascii"),
                    )
            except Exception as exc:  # noqa: BLE001
                log.debug("OpenSSL X25519 failed, using Python fallback: %s", exc)

    priv_raw = _clamp_scalar(os.urandom(32))
    pub_raw = _x25519_base_py(priv_raw)
    return base64.b64encode(priv_raw).decode("ascii"), base64.b64encode(pub_raw).decode("ascii")


def generate_proton_ed25519_keypair(*, force_python: bool = False) -> tuple[str, str]:
    """Return (ed25519_public_b64, x25519_private_b64) matching ProtonMail/WebClients."""
    if not force_python:
        openssl_bin = shutil.which("openssl")
        if openssl_bin:
            try:
                priv_der = subprocess.check_output(
                    [openssl_bin, "genpkey", "-algorithm", "ED25519", "-outform", "DER"],
                    stderr=subprocess.DEVNULL,
                )
                pub_der = subprocess.check_output(
                    [openssl_bin, "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
                    input=priv_der,
                    stderr=subprocess.DEVNULL,
                )
                if (
                    len(priv_der) == 48
                    and priv_der.startswith(_PKCS8_ED25519_PREFIX)
                    and len(pub_der) == 44
                    and pub_der.startswith(_SPKI_ED25519_PREFIX)
                ):
                    seed = priv_der[-32:]
                    ed_pub = pub_der[-32:]
                    x_priv = _clamp_scalar(hashlib.sha512(seed).digest()[:32])
                    return (
                        base64.b64encode(ed_pub).decode("ascii"),
                        base64.b64encode(x_priv).decode("ascii"),
                    )
            except Exception as exc:  # noqa: BLE001
                log.debug("OpenSSL Ed25519 failed, using Python fallback: %s", exc)

    seed = os.urandom(32)
    ed_pub, x_priv = _ed25519_public_from_seed_py(seed)
    return base64.b64encode(ed_pub).decode("ascii"), base64.b64encode(x_priv).decode("ascii")


def normalize_countries(countries: list[str] | str | None) -> list[str]:
    """Normalize country code list (UK -> GB); defaults to Muse-supported countries."""
    if not countries:
        return list(DEFAULT_VPN_COUNTRIES)
    raw_items = (
        re.split(r"[\s,;]+", countries.strip())
        if isinstance(countries, str)
        else [str(x).strip() for x in countries]
    )
    out: list[str] = []
    for tok in raw_items:
        if not tok:
            continue
        code = COUNTRY_ALIASES.get(tok.upper(), tok.upper())
        if code not in out and re.fullmatch(r"[A-Z]{2}", code):
            out.append(code)
    return out or list(DEFAULT_VPN_COUNTRIES)


def _spread_by_subnet(ips: set[str] | list[str]) -> list[str]:
    """Order public IPv4 addresses round-robin across /24 subnets for diversity."""
    valid: list[str] = []
    for raw in ips:
        try:
            addr = ipaddress.IPv4Address(str(raw).strip())
            if addr.is_global:
                valid.append(str(addr))
        except ValueError:
            continue
    by_sub: dict[str, list[str]] = {}
    for ip in sorted(set(valid)):
        sub = ".".join(ip.split(".")[:3])
        by_sub.setdefault(sub, []).append(ip)
    ordered: list[str] = []
    while any(by_sub.values()):
        for sub in sorted(by_sub.keys()):
            if by_sub[sub]:
                ordered.append(by_sub[sub].pop(0))
    return ordered


def _endpoint_host(endpoint: str) -> str:
    ep = str(endpoint or "").strip()
    if ep.startswith("[") and "]:" in ep:
        return ep[1:].split("]:", 1)[0].strip().lower()
    if ":" in ep:
        return ep.rsplit(":", 1)[0].strip().lower()
    return ep.lower()


def _cookies_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k and v is not None)


def _read_json(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def _write_json(path: str, obj: Any) -> None:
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


# -------------------- Surfshark helpers --------------------


def _cffi_proxy_kwargs(proxy: dict[str, Any] | None) -> dict[str, Any]:
    proxies = cffi_request_proxies(proxy) if (isinstance(proxy, dict) and proxy.get("server")) else None
    return {"proxies": proxies} if proxies else {}


def _vpn_account_proxy(acc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(acc, dict):
        return None
    pr = acc.get("proxy")
    if isinstance(pr, dict) and str(pr.get("server") or "").strip():
        return dict(pr)
    return None


def _proxy_kw(proxy: dict[str, Any] | None) -> dict[str, Any]:
    return {"proxy": proxy} if (isinstance(proxy, dict) and proxy.get("server")) else {}


def _redact_proxy_creds(text: str) -> str:
    return re.sub(r"(://)[^/\s@]+@", r"\1***@", str(text or ""))


def _wrap_http_error(prefix: str, exc: Exception, proxy: dict[str, Any] | None) -> VpnProviderError:
    clean = _redact_proxy_creds(str(exc))
    if isinstance(proxy, dict) and proxy.get("server"):
        low = clean.lower()
        if "407" in low or "proxy authentication" in low or "authentication failed" in low:
            return VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
        if "timed out" in low or "timeout" in low:
            return VpnProviderError("VPN proxy timed out, change or remove proxy", proxy_error=True)
        return VpnProviderError("VPN proxy connection failed, change or remove proxy", proxy_error=True)
    return VpnProviderError(f"{prefix}: {clean}")


def fetch_surfshark_clusters(timeout: int = 15, *, proxy: dict[str, Any] | None = None) -> list[dict]:
    px_kw = _cffi_proxy_kwargs(proxy)
    if px_kw:
        try:
            resp = cffi_requests.get(
                SURFSHARK_CLUSTERS_URL,
                headers={"User-Agent": "Mozilla/5.0"},
                impersonate="chrome",
                timeout=timeout,
                **px_kw,
            )
        except Exception as exc:  # noqa: BLE001
            raise _wrap_http_error("Failed to fetch Surfshark server list", exc, proxy) from None
        if resp.status_code == 407:
            raise VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
        if resp.status_code >= 400:
            raise VpnProviderError(f"Failed to fetch Surfshark server list (HTTP {resp.status_code})")
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise VpnProviderError(f"Failed to parse Surfshark server list: {exc}") from None
    else:
        req = urllib.request.Request(SURFSHARK_CLUSTERS_URL, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise VpnProviderError(f"Failed to fetch Surfshark server list: {exc}") from None
    if not isinstance(data, list):
        raise VpnProviderError("Unexpected Surfshark server list response")
    return [c for c in data if isinstance(c, dict) and c.get("pubKey") and c.get("connectionName") and c.get("countryCode")]


def discover_surfshark_host_ips(host: str, rounds: int = 3) -> list[str]:
    """Query Cloudflare/Google DoH (+ local resolver fallback) without needing dig."""
    ips: set[str] = set()
    doh_endpoints = (
        (f"https://cloudflare-dns.com/dns-query?name={host}&type=A", {"Accept": "application/dns-json"}),
        (f"https://dns.google/resolve?name={host}&type=A", {}),
    )
    for _ in range(max(1, rounds)):
        for url, hdrs in doh_endpoints:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **hdrs})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                for ans in payload.get("Answer") or []:
                    if ans.get("type") == 1 and ans.get("data"):
                        ips.add(str(ans["data"]))
            except Exception:  # noqa: BLE001
                continue
    if not ips:
        try:
            for ai in socket.getaddrinfo(host, WG_PORT, socket.AF_INET, socket.SOCK_DGRAM):
                ips.add(ai[4][0])
        except Exception:  # noqa: BLE001
            pass
    return _spread_by_subnet(ips)


def plan_surfshark_endpoints(
    clusters: list[dict],
    count: int,
    countries: list[str] | str | None = None,
    exclude_endpoints: set[str] | None = None,
    *,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> list[dict]:
    """Plan `count` unique Surfshark endpoints across cities, expanding via DoH when needed."""
    target_cc = normalize_countries(countries)
    order = {cc: i for i, cc in enumerate(target_cc)}
    filtered = [
        c for c in clusters
        if str(c.get("countryCode") or "").upper() in order
        and c.get("pubKey")
        and c.get("connectionName")
    ]
    if not filtered:
        raise VpnProviderError(f"No Surfshark servers found for countries: {', '.join(target_cc)}")

    filtered.sort(key=lambda c: (order[str(c["countryCode"]).upper()], int(c.get("load") or 50), c["connectionName"]))
    excluded_hosts = {_endpoint_host(ep) for ep in (exclude_endpoints or ()) if ep}

    # Round-robin countries so small batches cover requested regions evenly.
    by_cc: dict[str, list[dict]] = {}
    cc_order: list[str] = []
    for c in filtered:
        cc = str(c["countryCode"]).upper()
        if cc not in by_cc:
            by_cc[cc] = []
            cc_order.append(cc)
        by_cc[cc].append(c)

    ordered_clusters: list[dict] = []
    while any(by_cc.values()):
        for cc in cc_order:
            if by_cc[cc]:
                ordered_clusters.append(by_cc[cc].pop(0))

    items: list[dict] = []
    fresh_cities = [
        c for c in ordered_clusters
        if _endpoint_host(c["connectionName"]) not in excluded_hosts
    ]
    for c in fresh_cities:
        if len(items) >= count:
            break
        short = c["connectionName"].split(".")[0]
        items.append({
            "name": f"ss-{short}",
            "countryCode": str(c["countryCode"]).upper(),
            "location": str(c.get("location") or short),
            "pubKey": str(c["pubKey"]),
            "endpoint": f"{c['connectionName']}:{WG_PORT}",
        })

    if len(items) >= count:
        return items

    # Expand across discovered IPv4 addresses when count exceeds unused city hostnames.
    resolver_fn = dns_resolver or discover_surfshark_host_ips
    city_ips: dict[str, list[str]] = {}
    if dns_resolver is not None:
        for c in ordered_clusters:
            city_ips[c["connectionName"]] = resolver_fn(c["connectionName"])
    else:
        with ThreadPoolExecutor(max_workers=12) as ex:
            futs = {ex.submit(resolver_fn, c["connectionName"]): c["connectionName"] for c in ordered_clusters}
            for fut, host in ((f, futs[f]) for f in futs):
                try:
                    city_ips[host] = fut.result()
                except Exception:  # noqa: BLE001
                    city_ips[host] = []

    used_hosts = set(excluded_hosts) | {_endpoint_host(it["endpoint"]) for it in items}
    per_city_pool: dict[str, list[str]] = {}
    per_city_idx: dict[str, int] = {}
    for c in ordered_clusters:
        host = c["connectionName"]
        uniq: list[str] = []
        seen_city: set[str] = set()
        for ip in city_ips.get(host, []):
            h = _endpoint_host(ip)
            if h not in used_hosts and h not in seen_city:
                seen_city.add(h)
                uniq.append(ip)
        per_city_pool[host] = uniq
        per_city_idx[host] = 2

    while len(items) < count:
        progressed = False
        for c in ordered_clusters:
            if len(items) >= count:
                break
            host = c["connectionName"]
            pool = per_city_pool.get(host) or []
            while pool and _endpoint_host(pool[0]) in used_hosts:
                pool.pop(0)
            if not pool:
                continue
            ip = pool.pop(0)
            used_hosts.add(_endpoint_host(ip))
            short = host.split(".")[0]
            idx = per_city_idx[host]
            per_city_idx[host] = idx + 1
            items.append({
                "name": f"ss-{short}-{idx}",
                "countryCode": str(c["countryCode"]).upper(),
                "location": f"{c.get('location') or short} {idx}",
                "pubKey": str(c["pubKey"]),
                "endpoint": f"{ip}:{WG_PORT}",
            })
            progressed = True
        if not progressed:
            break

    if not items:
        raise VpnProviderError("No unused Surfshark endpoints available for the selected countries")
    return items


def build_surfshark_conf(
    priv_b64: str,
    server_pubkey: str,
    endpoint: str,
    label: str,
    key_name: str,
    keepalive: int = 0,
) -> str:
    ka = 0 if keepalive <= 0 else max(10, min(300, int(keepalive)))
    return (
        f"# {label} ({key_name})\n"
        "[Interface]\n"
        f"Address = {SURFSHARK_ADDRESS}\n"
        f"PrivateKey = {priv_b64}\n"
        f"DNS = {SURFSHARK_DNS}\n\n"
        "[Peer]\n"
        f"PublicKey = {server_pubkey}\n"
        "AllowedIPs = 0.0.0.0/0\n"
        f"Endpoint = {endpoint}\n"
        f"PersistentKeepalive = {ka}\n"
    )


def parse_subscription_expiry(value: Any) -> int | None:
    """Parse Unix timestamp (sec/ms), YYYY-MM-DD, or ISO 8601 date string into Unix seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 1e12:
            num /= 1000.0
        ts = int(num)
        return ts if ts >= 946684800 else None
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{9,15}", raw):
        num = int(raw)
        if num > 10**12:
            num //= 1000
        return num if num >= 946684800 else None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            dt = datetime.fromisoformat(f"{raw}T23:59:59+00:00")
            return int(dt.timestamp())
        except ValueError:
            return None
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = int(dt.timestamp())
        return ts if ts >= 946684800 else None
    except ValueError:
        return None


def _parse_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    return None


def extract_surfshark_subscription(payload: Any, me_payload: Any = None) -> dict[str, Any]:
    """Extract subscription expiry, auto-renew flag, plan name, and email from Surfshark payloads."""
    candidates: list[dict[str, Any]] = []
    email = ""

    def _collect(obj: Any) -> None:
        nonlocal email
        if isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict):
                    candidates.append(item)
            return
        if not isinstance(obj, dict):
            return
        if not email:
            em = obj.get("email") or (obj.get("user") or {}).get("email") if isinstance(obj.get("user"), dict) else obj.get("email")
            if isinstance(em, str) and "@" in em:
                email = em.strip()
        candidates.append(obj)
        for key in ("subscription", "currentSubscription", "data"):
            nested = obj.get(key)
            if isinstance(nested, dict):
                candidates.append(nested)
                if isinstance(nested.get("subscription"), dict):
                    candidates.append(nested["subscription"])
                if isinstance(nested.get("subscriptions"), list):
                    for item in nested["subscriptions"]:
                        if isinstance(item, dict):
                            candidates.append(item)
            elif isinstance(nested, list):
                for item in nested:
                    if isinstance(item, dict):
                        candidates.append(item)
        if isinstance(obj.get("subscriptions"), list):
            for item in obj["subscriptions"]:
                if isinstance(item, dict):
                    candidates.append(item)

    _collect(payload)
    _collect(me_payload)

    best_exp: int | None = None
    best_active = -1
    best_renew: bool | None = None
    best_plan = ""

    for item in candidates:
        exp: int | None = None
        for ek in ("expiresAt", "expires_at", "validUntil", "valid_until", "currentPeriodEnd", "periodEnd", "endDate", "end_date"):
            if item.get(ek) is not None:
                exp = parse_subscription_expiry(item.get(ek))
                if exp is not None:
                    break
        status_low = str(item.get("status") or "").strip().lower()
        is_active = 1 if status_low in ("active", "trialing", "trial", "valid", "") else 0

        renew: bool | None = None
        for rk in ("renewable", "autoRenew", "auto_renew", "isRenewable", "renew"):
            if rk in item and item.get(rk) is not None:
                renew = _parse_optional_bool(item.get(rk))
                if renew is not None:
                    break

        plan = ""
        for pk in ("planName", "plan_name", "productName", "title"):
            val = item.get(pk)
            if isinstance(val, str) and val.strip():
                plan = val.strip()
                break
        if not plan:
            for pk in ("plan", "product"):
                sub_obj = item.get(pk)
                if isinstance(sub_obj, dict):
                    val = sub_obj.get("name") or sub_obj.get("title") or sub_obj.get("displayName")
                    if isinstance(val, str) and val.strip():
                        plan = val.strip()
                        break

        if exp is not None:
            if (is_active > best_active) or (is_active == best_active and (best_exp is None or exp > best_exp)):
                best_exp = exp
                best_active = is_active
                if renew is not None:
                    best_renew = renew
                if plan:
                    best_plan = plan
        else:
            if best_renew is None and renew is not None:
                best_renew = renew
            if not best_plan and plan:
                best_plan = plan

    return {
        "subscription_expires_at": best_exp,
        "subscription_renew": best_renew,
        "plan": best_plan,
        "email": email,
    }


SURFSHARK_CHECK_LOGIN_JS = r"""(async () => {
  try {
    if (location.pathname.startsWith('/auth')) {
      return { loggedIn: false, reason: 'auth_page' };
    }
    const title = (document.title || '').toLowerCase();
    const text = (document.body?.innerText || '').slice(0, 400).toLowerCase();
    if (
      title.includes('just a moment') ||
      text.includes('performing security verification') ||
      text.includes('verify you are human') ||
      document.querySelector('#challenge-stage, #turnstile-wrapper, iframe[src*="challenges.cloudflare.com"]')
    ) {
      return { loggedIn: false, reason: 'challenge_page' };
    }
    const r = await fetch('/vpn/p_api/v1/account/users/public-keys', { credentials: 'include' });
    if (r.status === 401 || r.status === 403) {
      return { loggedIn: false, status: r.status };
    }
    if (!r.ok) {
      return { loggedIn: false, status: r.status };
    }
    const list = await r.json();
    if (!Array.isArray(list)) {
      return { loggedIn: false, reason: 'unexpected_payload' };
    }
    let email = '';
    const m = (document.body?.innerText || '').match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
    if (m) email = m[0];
    let subscription = null;
    try {
      const sr = await fetch('/vpn/p_api/v1/payment/subscriptions/current', { credentials: 'include' });
      if (sr.ok) subscription = await sr.json();
    } catch {}
    let me = null;
    if (!email || !subscription) {
      try {
        const mr = await fetch('/vpn/p_api/v1/account/users/me', { credentials: 'include' });
        if (mr.ok) {
          me = await mr.json();
          if (!email && me && (me.email || (me.user && me.user.email))) {
            email = String(me.email || me.user.email);
          }
        }
      } catch {}
    }
    return {
      loggedIn: true,
      count: list.length,
      keys: list.map(x => ({ id: x.id || '', name: x.name || '', pubKey: x.pubKey || '', expiresAt: x.expiresAt || '' })),
      email,
      subscription,
      me,
    };
  } catch (e) {
    return { loggedIn: false, error: String(e) };
  }
})()"""


def build_surfshark_register_js(public_keys: list[dict]) -> str:
    payload_json = json.dumps(public_keys, ensure_ascii=False)
    return f"""(async () => {{
  const KEYS = {payload_json};
  const API = '/vpn/p_api/v1/account/users/public-keys';
  const curResp = await fetch(API, {{ credentials: 'include' }});
  if (curResp.status === 401) {{
    return {{ ok: false, needsReauth: true, status: 401, error: 'Surfshark session expired' }};
  }}
  if (!curResp.ok) {{
    return {{ ok: false, status: curResp.status, error: 'Failed to list Surfshark keys' }};
  }}
  const existing = await curResp.json();
  if (!Array.isArray(existing)) {{
    return {{ ok: false, error: 'Unexpected Surfshark key list response' }};
  }}
  const haveByPub = new Map(existing.map(x => [x.pubKey, x]));
  const missing = KEYS.filter(k => !haveByPub.has(k.pubKey));
  if (existing.length + missing.length > {SURFSHARK_MAX_KEYS}) {{
    return {{
      ok: false,
      error: 'Surfshark key limit exceeded (' + existing.length + '/{SURFSHARK_MAX_KEYS})',
      existingCount: existing.length,
      neededNew: missing.length,
    }};
  }}
  const results = [];
  let posted = 0;
  for (const k of KEYS) {{
    if (haveByPub.has(k.pubKey)) {{
      const ex = haveByPub.get(k.pubKey);
      results.push({{ name: k.name, id: ex.id || '', pubKey: k.pubKey, status: 'exists', expiresAt: ex.expiresAt || '' }});
      continue;
    }}
    if (posted > 0) {{
      await new Promise(res => setTimeout(res, 700 + Math.floor(Math.random() * 500)));
    }}
    const r = await fetch(API, {{
      method: 'POST',
      credentials: 'include',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ name: k.name, pubKey: k.pubKey, manual: true }}),
    }});
    posted += 1;
    let body = {{}};
    let errText = '';
    if (r.ok) {{
      try {{ body = await r.json(); }} catch {{}}
    }} else {{
      errText = (await r.text()).slice(0, 200);
    }}
    results.push({{
      name: k.name,
      id: body.id || '',
      pubKey: k.pubKey,
      status: r.status,
      expiresAt: body.expiresAt || '',
      error: errText,
    }});
    if (r.status === 401 || r.status === 403 || r.status === 429) {{
      return {{
        ok: false,
        needsReauth: r.status === 401,
        status: r.status,
        error: r.status === 401 ? 'Surfshark session expired' : 'Surfshark rate limited or blocked request',
        registered: results,
      }};
    }}
  }}
  const finalResp = await fetch(API, {{ credentials: 'include' }});
  const finalList = finalResp.ok ? await finalResp.json() : existing;
  const failed = results.filter(x => x.status !== 200 && x.status !== 201 && x.status !== 'exists');
  return {{
    ok: failed.length === 0,
    registered: results,
    failedCount: failed.length,
    totalKeys: Array.isArray(finalList) ? finalList.length : null,
  }};
}})()"""


def _surfshark_http_headers(cookies: dict[str, str]) -> dict[str, str]:
    return {
        "Cookie": _cookies_header(cookies),
        "Accept": "application/json",
        "Origin": "https://my.surfshark.com",
        "Referer": SURFSHARK_START_URL,
    }


def surfshark_list_keys_http(
    cookies: dict[str, str],
    timeout: int = 15,
    *,
    proxy: dict[str, Any] | None = None,
) -> list[dict]:
    try:
        resp = cffi_requests.get(
            SURFSHARK_KEYS_API,
            headers=_surfshark_http_headers(cookies),
            impersonate="chrome",
            timeout=timeout,
            **_cffi_proxy_kwargs(proxy),
        )
    except Exception as exc:  # noqa: BLE001
        raise _wrap_http_error("Surfshark request failed", exc, proxy) from None
    if resp.status_code == 407:
        raise VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
    if resp.status_code == 401:
        raise VpnProviderError("Surfshark session expired, please sign in again", needs_reauth=True, status_code=401)
    if resp.status_code >= 400:
        raise VpnProviderError(f"Surfshark API error HTTP {resp.status_code}", status_code=resp.status_code)
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise VpnProviderError(f"Invalid JSON from Surfshark API: {exc}") from None
    if not isinstance(data, list):
        raise VpnProviderError("Unexpected Surfshark public keys response")
    return data


def surfshark_get_subscription_http(
    cookies: dict[str, str],
    timeout: int = 10,
    *,
    proxy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Best-effort fetch of Surfshark subscription expiration and plan; never raises."""
    sub_payload: Any = None
    me_payload: Any = None
    hdrs = _surfshark_http_headers(cookies)
    px_kw = _cffi_proxy_kwargs(proxy)
    try:
        resp = cffi_requests.get(SURFSHARK_SUB_API, headers=hdrs, impersonate="chrome", timeout=timeout, **px_kw)
        if resp.status_code == 200:
            sub_payload = resp.json()
    except Exception:  # noqa: BLE001
        pass
    parsed = extract_surfshark_subscription(sub_payload)
    if parsed.get("subscription_expires_at") is None or not parsed.get("email"):
        try:
            mresp = cffi_requests.get(SURFSHARK_ME_API, headers=hdrs, impersonate="chrome", timeout=timeout, **px_kw)
            if mresp.status_code == 200:
                me_payload = mresp.json()
                parsed = extract_surfshark_subscription(sub_payload, me_payload)
        except Exception:  # noqa: BLE001
            pass
    return parsed


def surfshark_register_keys_http(
    cookies: dict[str, str],
    public_keys: list[dict],
    timeout: int = 15,
    *,
    proxy: dict[str, Any] | None = None,
) -> dict:
    existing = surfshark_list_keys_http(cookies, timeout=timeout, **_proxy_kw(proxy))
    have_by_pub = {str(x.get("pubKey") or ""): x for x in existing}
    missing = [k for k in public_keys if k["pubKey"] not in have_by_pub]
    if len(existing) + len(missing) > SURFSHARK_MAX_KEYS:
        raise VpnProviderError(
            f"Surfshark key limit exceeded ({len(existing)}/{SURFSHARK_MAX_KEYS})"
        )
    hdrs = {**_surfshark_http_headers(cookies), "Content-Type": "application/json"}
    px_kw = _cffi_proxy_kwargs(proxy)
    results: list[dict] = []
    posted = 0
    for k in public_keys:
        if k["pubKey"] in have_by_pub:
            ex = have_by_pub[k["pubKey"]]
            results.append({
                "name": k["name"],
                "id": str(ex.get("id") or ""),
                "pubKey": k["pubKey"],
                "status": "exists",
                "expiresAt": str(ex.get("expiresAt") or ""),
            })
            continue
        if posted > 0:
            time.sleep(0.7 + random.random() * 0.5)
        try:
            resp = cffi_requests.post(
                SURFSHARK_KEYS_API,
                headers=hdrs,
                json={"name": k["name"], "pubKey": k["pubKey"], "manual": True},
                impersonate="chrome",
                timeout=timeout,
                **px_kw,
            )
        except Exception as exc:  # noqa: BLE001
            raise _wrap_http_error("Surfshark key registration request failed", exc, proxy) from None
        posted += 1
        if resp.status_code == 407:
            raise VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
        if resp.status_code == 401:
            raise VpnProviderError("Surfshark session expired, please sign in again", needs_reauth=True, status_code=401)
        if resp.status_code in (403, 429):
            raise VpnProviderError(
                f"Surfshark rate limited or blocked request (HTTP {resp.status_code})",
                status_code=resp.status_code,
            )
        if resp.status_code >= 400:
            raise VpnProviderError(f"Surfshark key registration failed (HTTP {resp.status_code})", status_code=resp.status_code)
        try:
            body = resp.json() if resp.content else {}
        except Exception:  # noqa: BLE001
            body = {}
        results.append({
            "name": k["name"],
            "id": str(body.get("id") or ""),
            "pubKey": k["pubKey"],
            "status": resp.status_code,
            "expiresAt": str(body.get("expiresAt") or ""),
        })
    return {
        "ok": True,
        "registered": results,
        "totalKeys": len(existing) + posted,
    }


def surfshark_delete_key_http(
    cookies: dict[str, str],
    key_id: str,
    timeout: int = 12,
    *,
    raise_on_auth: bool = False,
    proxy: dict[str, Any] | None = None,
) -> bool:
    if not key_id:
        return False
    try:
        resp = cffi_requests.delete(
            f"{SURFSHARK_KEYS_API}/{key_id}",
            headers=_surfshark_http_headers(cookies),
            impersonate="chrome",
            timeout=timeout,
            **_cffi_proxy_kwargs(proxy),
        )
    except Exception as exc:  # noqa: BLE001
        raise _wrap_http_error("Surfshark delete key failed", exc, proxy) from None
    if resp.status_code == 407:
        raise VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
    if raise_on_auth and resp.status_code in (401, 403):
        raise VpnProviderError(
            "Surfshark session expired, please sign in again"
            if resp.status_code == 401
            else f"Surfshark blocked request (HTTP {resp.status_code})",
            needs_reauth=(resp.status_code == 401),
            status_code=resp.status_code,
        )
    return resp.status_code in (200, 204, 404)


def build_surfshark_delete_keys_js(key_ids: list[str]) -> str:
    ids_json = json.dumps([str(x) for x in key_ids if x], ensure_ascii=False)
    return f"""(async () => {{
  const IDS = {ids_json};
  let revoked = 0;
  for (const id of IDS) {{
    const r = await fetch('/vpn/p_api/v1/account/users/public-keys/' + encodeURIComponent(id), {{
      method: 'DELETE',
      credentials: 'include',
    }});
    if (r.status === 200 || r.status === 204 || r.status === 404) {{
      revoked += 1;
    }} else if (r.status === 401 || r.status === 403 || r.status === 429) {{
      return {{ ok: false, status: r.status, revoked }};
    }}
  }}
  return {{ ok: true, revoked }};
}})()"""


# -------------------- Proton VPN helpers --------------------


def select_proton_servers(
    logicals: list[dict],
    max_tier: int,
    count: int,
    countries: list[str] | str | None = None,
    exclude_endpoints: set[str] | None = None,
) -> list[dict]:
    """Select diverse non-SecureCore/Tor Proton WireGuard servers matching tier and countries."""
    target_cc = normalize_countries(countries)
    order = {cc: i for i, cc in enumerate(target_cc)}
    excluded_hosts = {_endpoint_host(ep) for ep in (exclude_endpoints or ()) if ep}

    candidates_by_cc: dict[str, list[dict]] = {}
    for log_srv in logicals:
        if not isinstance(log_srv, dict):
            continue
        if int(log_srv.get("Status") or 0) != 1:
            continue
        if int(log_srv.get("Tier") or 0) > int(max_tier):
            continue
        features = int(log_srv.get("Features") or 0)
        # Skip SecureCore (1) and Tor (2) servers for clean exit IPs and speed.
        if (features & 3) != 0:
            continue
        cc = str(log_srv.get("ExitCountry") or "").upper()
        if cc not in order:
            continue
        servers = log_srv.get("Servers") or []
        valid_srv = None
        for srv in servers:
            if not isinstance(srv, dict):
                continue
            if int(srv.get("Status", 1) or 0) != 1:
                continue
            ip = str(srv.get("EntryIP") or "").strip()
            pub = str(srv.get("X25519PublicKey") or "").strip()
            if not ip or not pub:
                continue
            if _endpoint_host(ip) in excluded_hosts:
                continue
            valid_srv = srv
            break
        if not valid_srv:
            continue
        candidates_by_cc.setdefault(cc, []).append({
            "name": str(log_srv.get("Name") or f"{cc}-wg"),
            "countryCode": cc,
            "city": str(log_srv.get("City") or ""),
            "entry_ip": str(valid_srv["EntryIP"]).strip(),
            "pub_key": str(valid_srv["X25519PublicKey"]).strip(),
            "label": str(valid_srv.get("Label") or ""),
            "score": float(log_srv.get("Score") if log_srv.get("Score") is not None else 99.0),
            "load": int(log_srv.get("Load") if log_srv.get("Load") is not None else 100),
        })

    for cc in candidates_by_cc:
        candidates_by_cc[cc].sort(key=lambda s: (s["score"], s["load"], s["name"]))

    chosen: list[dict] = []
    seen_ips = set(excluded_hosts)
    while len(chosen) < count:
        progressed = False
        for cc in target_cc:
            if len(chosen) >= count:
                break
            pool = candidates_by_cc.get(cc) or []
            while pool and _endpoint_host(pool[0]["entry_ip"]) in seen_ips:
                pool.pop(0)
            if not pool:
                continue
            srv = pool.pop(0)
            seen_ips.add(_endpoint_host(srv["entry_ip"]))
            chosen.append(srv)
            progressed = True
        if not progressed:
            break

    if not chosen:
        raise VpnProviderError(
            f"No eligible Proton VPN servers found for tier <= {max_tier} and countries: {', '.join(target_cc)}"
        )
    return chosen


def build_proton_conf(
    x25519_priv_b64: str,
    peer: dict,
    device_name: str,
    keepalive: int = 25,
) -> str:
    ka = 0 if keepalive <= 0 else max(10, min(300, int(keepalive)))
    lines = [
        "[Interface]",
        f"# Key for {device_name}",
        f"PrivateKey = {x25519_priv_b64}",
        "Address = 10.2.0.2/32",
        "DNS = 10.2.0.1",
        "",
        "[Peer]",
        f"# {peer['name']}",
        f"PublicKey = {peer['pub_key']}",
        "AllowedIPs = 0.0.0.0/0",
        f"Endpoint = {peer['entry_ip']}:{WG_PORT}",
        f"PersistentKeepalive = {ka}",
        "",
    ]
    return "\n".join(lines)


def _proton_features_payload(peer: dict) -> dict[str, Any]:
    features: dict[str, Any] = {
        "peerName": peer["name"],
        "peerIp": peer["entry_ip"],
        "peerPublicKey": peer["pub_key"],
        "platform": "Linux",
    }
    if peer.get("label"):
        features["Bouncing"] = peer["label"]
    return features


def build_proton_check_js(uid: str = "", app_version: str = "") -> str:
    uid_json = json.dumps(str(uid or "").strip())
    app_ver_json = json.dumps(str(app_version or "").strip())
    return f"""(async () => {{
  try {{
    if (location.pathname.startsWith('/login') || location.pathname.startsWith('/auth')) {{
      return {{ loggedIn: false, reason: 'login_page' }};
    }}
    let uid = {uid_json};
    if (!uid) {{
      for (const k of Object.keys(localStorage || {{}})) {{
        if (/^ps-\\d+$/.test(k)) {{
          try {{
            const obj = JSON.parse(localStorage.getItem(k) || '{{}}');
            if (obj && obj.UID) {{ uid = String(obj.UID); break; }}
          }} catch {{}}
        }}
      }}
    }}
    if (!uid) {{
      return {{ loggedIn: false, reason: 'missing_uid' }};
    }}
    let appVer = {app_ver_json};
    if (!appVer) {{
      try {{
        const vr = await fetch('/assets/version.json', {{ cache: 'no-store' }});
        if (vr.ok) {{
          const vj = await vr.json();
          if (vj && vj.version) appVer = `web-vpn-settings@${{vj.version}}`;
        }}
      }} catch {{}}
    }}
    if (!appVer) {{
      return {{ loggedIn: false, reason: 'missing_appversion' }};
    }}
    const hdrs = {{ 'x-pm-uid': uid, 'x-pm-appversion': appVer }};
    const r = await fetch('/api/vpn/v2', {{ credentials: 'include', headers: hdrs }});
    if (r.status === 401 || r.status === 403 || r.status === 422) {{
      return {{ loggedIn: false, status: r.status }};
    }}
    if (!r.ok) {{
      return {{ loggedIn: false, status: r.status }};
    }}
    const data = await r.json();
    const vpn = (data && data.VPN) || {{}};
    const delinquent = Number((data && data.Delinquent) || 0);
    let email = '';
    try {{
      const ur = await fetch('/api/core/v4/users', {{ credentials: 'include', headers: hdrs }});
      if (ur.ok) {{
        const udata = await ur.json();
        email = String((udata && udata.User && (udata.User.Email || udata.User.Name)) || '');
      }}
    }} catch {{}}
    let certsCount = 0;
    try {{
      const cr = await fetch('/api/vpn/v1/certificate/all?Mode=persistent&Offset=0&Limit=51', {{ credentials: 'include', headers: hdrs }});
      if (cr.ok) {{
        const cdata = await cr.json();
        const clist = Array.isArray(cdata.Certificates) ? cdata.Certificates : [];
        certsCount = clist.length < 51 ? clist.length : Number(cdata.Total || clist.length || 0);
      }}
    }} catch {{}}
    let subExpiresAt = null;
    let subRenew = null;
    let subPlanTitle = '';
    for (const subPath of ['/api/payments/v5/subscription', '/api/payments/v4/subscription']) {{
      try {{
        const sr = await fetch(subPath, {{ credentials: 'include', headers: hdrs }});
        if (sr.ok) {{
          const sdata = await sr.json();
          const list = Array.isArray(sdata && sdata.Subscriptions)
            ? sdata.Subscriptions
            : (sdata && sdata.Subscription ? [sdata.Subscription] : []);
          const sub = list.find(x => x && x.PeriodEnd && Array.isArray(x.Plans) && x.Plans.some(p => String(p.Name || '').includes('vpn')))
            || list.find(x => x && x.PeriodEnd)
            || null;
          if (sub && sub.PeriodEnd) {{
            subExpiresAt = Number(sub.PeriodEnd);
            if (typeof sub.Renew === 'number' || typeof sub.Renew === 'boolean') subRenew = Boolean(sub.Renew);
            const plans = Array.isArray(sub.Plans) ? sub.Plans : [];
            if (plans[0] && (plans[0].Title || plans[0].DisplayName)) {{
              subPlanTitle = String(plans[0].Title || plans[0].DisplayName);
            }}
            break;
          }}
        }}
        if (sr.status === 422) break;
      }} catch {{}}
    }}
    let subGraceEnd = null;
    if (delinquent > 0) {{
      for (const invPath of ['/api/payments/v5/invoices', '/api/payments/v4/invoices']) {{
        try {{
          const ir = await fetch(invPath, {{ credentials: 'include', headers: hdrs }});
          if (ir.ok) {{
            const idata = await ir.json();
            const invs = Array.isArray(idata && idata.Invoices) ? idata.Invoices : [];
            const unpaid = invs.filter(x => x && (Number(x.State) === 0 || Number(x.AmountDue || 0) > Number(x.AmountCharged || 0)));
            const dueTimes = unpaid.map(x => Number(x.DueTime || x.CreateTime || 0)).filter(t => t > 946684800);
            if (dueTimes.length > 0) {{
              subGraceEnd = Math.min(...dueTimes) + ({PROTON_DELINQUENT_GRACE_DAYS} * 86400);
            }}
            break;
          }}
          if (ir.status === 422) break;
        }} catch {{}}
      }}
    }}
    const rawMaxConnect = Number(vpn.MaxConnect || 1);
    const maxConnect = vpn.BrowserExtension && rawMaxConnect > 1 ? rawMaxConnect - 1 : rawMaxConnect;
    return {{
      loggedIn: true,
      uid,
      appVersion: appVer,
      apiOrigin: location.origin,
      maxConnect,
      maxTier: Number(vpn.MaxTier || 0),
      planTitle: String(vpn.PlanTitle || vpn.PlanName || subPlanTitle || ''),
      username: email || String(vpn.Name || ''),
      certsCount,
      subscriptionExpiresAt: subExpiresAt,
      subscriptionRenew: subRenew,
      subscriptionDelinquent: delinquent,
      subscriptionGraceEnd: subGraceEnd,
    }};
  }} catch (e) {{
    return {{ loggedIn: false, error: String(e) }};
  }}
}})()"""


def build_proton_logicals_js(uid: str, app_version: str) -> str:
    hdr_json = json.dumps({"x-pm-uid": uid, "x-pm-appversion": app_version})
    return f"""(async () => {{
  const r = await fetch('/api/vpn/v1/logicals', {{ credentials: 'include', headers: {hdr_json} }});
  if (r.status === 401) return {{ ok: false, needsReauth: true, status: 401 }};
  if (!r.ok) return {{ ok: false, status: r.status, error: 'Failed to load Proton servers' }};
  const data = await r.json();
  const raw = Array.isArray(data.LogicalServers) ? data.LogicalServers : [];
  const compact = raw
    .filter(s => s && s.Status === 1 && ((s.Features || 0) & 3) === 0 && Array.isArray(s.Servers) && s.Servers.some(x => x && x.X25519PublicKey && x.EntryIP))
    .map(s => ({{
      Name: s.Name,
      ExitCountry: s.ExitCountry,
      City: s.City || '',
      Tier: s.Tier || 0,
      Features: s.Features || 0,
      Status: s.Status,
      Score: s.Score,
      Load: s.Load,
      Servers: s.Servers.slice(0, 2).map(x => ({{
        EntryIP: x.EntryIP,
        X25519PublicKey: x.X25519PublicKey,
        Label: x.Label || '',
        Status: x.Status,
      }})),
    }}));
  return {{ ok: true, logicals: compact }};
}})()"""


def build_proton_register_js(uid: str, app_version: str, items: list[dict]) -> str:
    hdr_json = json.dumps({"x-pm-uid": uid, "x-pm-appversion": app_version, "Content-Type": "application/json"})
    items_json = json.dumps(items, ensure_ascii=False)
    return f"""(async () => {{
  const ITEMS = {items_json};
  const HDRS = {hdr_json};
  const results = [];
  for (let i = 0; i < ITEMS.length; i++) {{
    if (i > 0) await new Promise(res => setTimeout(res, 500 + Math.floor(Math.random() * 400)));
    const it = ITEMS[i];
    const r = await fetch('/api/vpn/v1/certificate', {{
      method: 'POST',
      credentials: 'include',
      headers: HDRS,
      body: JSON.stringify({{
        ClientPublicKey: it.edPubKey,
        Mode: 'persistent',
        DeviceName: it.deviceName,
        Features: it.features,
      }}),
    }});
    let body = {{}};
    let errText = '';
    if (r.ok) {{
      try {{ body = await r.json(); }} catch {{}}
    }} else {{
      errText = (await r.text()).slice(0, 200);
    }}
    results.push({{
      deviceName: it.deviceName,
      serialNumber: body.SerialNumber || '',
      fingerprint: body.ClientKeyFingerprint || '',
      expirationTime: body.ExpirationTime || 0,
      status: r.status,
      error: errText,
    }});
    if (r.status === 401 || r.status === 403 || r.status === 422 || r.status === 429) {{
      return {{
        ok: false,
        needsReauth: r.status === 401 || r.status === 422,
        status: r.status,
        error: r.status === 401 ? 'Proton session expired' : (r.status === 422 ? 'Proton web app version outdated or invalid request' : 'Proton rate limited or blocked request'),
        registered: results,
      }};
    }}
  }}
  const failed = results.filter(x => x.status !== 200 && x.status !== 201);
  return {{ ok: failed.length === 0, registered: results, failedCount: failed.length }};
}})()"""


def _proton_http_headers(cookies: dict[str, str], meta: dict[str, Any]) -> dict[str, str]:
    api_origin = str(meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    uid = str(meta.get("x_pm_uid") or "").strip()
    app_ver = str(meta.get("x_pm_appversion") or "").strip()
    hdrs = {
        "Cookie": _cookies_header(cookies),
        "Accept": "application/json",
        "Origin": api_origin,
        "Referer": f"{api_origin}/downloads",
    }
    if uid:
        hdrs["x-pm-uid"] = uid
    if app_ver:
        hdrs["x-pm-appversion"] = app_ver
    return hdrs


def _refresh_proton_appversion(
    meta: dict[str, Any],
    timeout: int = 8,
    *,
    proxy: dict[str, Any] | None = None,
) -> str:
    """Fetch live web-vpn-settings version.json so HTTP calls survive Proton frontend updates."""
    api_origin = str(meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    try:
        resp = cffi_requests.get(
            f"{api_origin}/assets/version.json",
            impersonate="chrome",
            timeout=timeout,
            **_cffi_proxy_kwargs(proxy),
        )
        if resp.status_code == 200:
            ver = str((resp.json() or {}).get("version") or "").strip()
            if ver:
                return f"web-vpn-settings@{ver}"
    except Exception:  # noqa: BLE001
        pass
    return ""


def _proton_request_with_version_retry(
    method: str,
    url: str,
    cookies: dict[str, str],
    meta: dict[str, Any],
    *,
    json_body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    timeout: int = 15,
    proxy: dict[str, Any] | None = None,
):
    hdrs = {**_proton_http_headers(cookies, meta), **(extra_headers or {})}
    req_fn = getattr(cffi_requests, method.lower())
    kwargs: dict[str, Any] = {
        "headers": hdrs,
        "impersonate": "chrome",
        "timeout": timeout,
        **_cffi_proxy_kwargs(proxy),
    }
    if json_body is not None:
        kwargs["json"] = json_body
    try:
        resp = req_fn(url, **kwargs)
    except Exception as exc:  # noqa: BLE001
        raise _wrap_http_error("Proton request failed", exc, proxy) from None
    if resp.status_code == 407:
        raise VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
    if resp.status_code == 422:
        try:
            body_err = resp.json() or {}
        except Exception:  # noqa: BLE001
            body_err = {}
        if body_err.get("Code") == 5003:
            new_ver = _refresh_proton_appversion(meta, **_proxy_kw(proxy))
            if new_ver and new_ver != meta.get("x_pm_appversion"):
                meta["x_pm_appversion"] = new_ver
                kwargs["headers"] = {**_proton_http_headers(cookies, meta), **(extra_headers or {})}
                try:
                    resp = req_fn(url, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    raise _wrap_http_error("Proton request failed", exc, proxy) from None
                if resp.status_code == 407:
                    raise VpnProviderError("VPN proxy authentication failed (HTTP 407)", status_code=407, proxy_error=True)
    return resp


def proton_get_info_http(
    cookies: dict[str, str],
    meta: dict[str, Any],
    timeout: int = 15,
    *,
    proxy: dict[str, Any] | None = None,
) -> dict:
    api_origin = str(meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    pkw = _proxy_kw(proxy)
    resp = _proton_request_with_version_retry("get", f"{api_origin}/api/vpn/v2", cookies, meta, timeout=timeout, **pkw)
    if resp.status_code in (401, 403, 422):
        raise VpnProviderError("Proton session expired, please sign in again", needs_reauth=True, status_code=resp.status_code)
    if resp.status_code >= 400:
        raise VpnProviderError(f"Proton API error HTTP {resp.status_code}", status_code=resp.status_code)
    try:
        v2_data = resp.json() or {}
    except Exception as exc:  # noqa: BLE001
        raise VpnProviderError(f"Invalid JSON from Proton API: {exc}") from None
    vpn = v2_data.get("VPN") or {}
    delinquent = max(0, int(v2_data.get("Delinquent") or 0))
    email = ""
    try:
        ur = _proton_request_with_version_retry("get", f"{api_origin}/api/core/v4/users", cookies, meta, timeout=timeout, **pkw)
        if ur.status_code == 200:
            uobj = (ur.json() or {}).get("User") or {}
            email = str(uobj.get("Email") or uobj.get("Name") or "")
    except Exception:  # noqa: BLE001
        pass
    certs_count = 0
    try:
        cr = _proton_request_with_version_retry(
            "get",
            f"{api_origin}/api/vpn/v1/certificate/all?Mode=persistent&Offset=0&Limit=51",
            cookies,
            meta,
            timeout=timeout,
            **pkw,
        )
        if cr.status_code == 200:
            cd = cr.json() or {}
            certs = cd.get("Certificates") or []
            certs_count = len(certs) if len(certs) < 51 else int(cd.get("Total") or len(certs))
    except Exception:  # noqa: BLE001
        pass
    sub_expires_at: int | None = None
    sub_renew: bool | None = None
    sub_plan_title = ""
    for sub_path in ("/api/payments/v5/subscription", "/api/payments/v4/subscription"):
        try:
            sr = _proton_request_with_version_retry("get", f"{api_origin}{sub_path}", cookies, meta, timeout=timeout, **pkw)
            if sr.status_code == 200:
                sdata = sr.json() or {}
                raw_subs = sdata.get("Subscriptions") if isinstance(sdata.get("Subscriptions"), list) else (
                    [sdata["Subscription"]] if isinstance(sdata.get("Subscription"), dict) else []
                )
                valid_subs = [s for s in raw_subs if isinstance(s, dict) and s.get("PeriodEnd")]
                sub = next(
                    (
                        s for s in valid_subs
                        if any("vpn" in str((p or {}).get("Name") or "").lower() for p in (s.get("Plans") or []))
                    ),
                    valid_subs[0] if valid_subs else None,
                )
                if isinstance(sub, dict) and sub.get("PeriodEnd"):
                    sub_expires_at = parse_subscription_expiry(sub.get("PeriodEnd"))
                    sub_renew = _parse_optional_bool(sub.get("Renew"))
                    plans = sub.get("Plans") or []
                    if isinstance(plans, list) and plans and isinstance(plans[0], dict):
                        sub_plan_title = str(plans[0].get("Title") or plans[0].get("DisplayName") or "")
                    break
            if sr.status_code == 422:
                break
        except Exception:  # noqa: BLE001
            break
    sub_grace_end: int | None = None
    if delinquent > 0:
        for inv_path in ("/api/payments/v5/invoices", "/api/payments/v4/invoices"):
            try:
                ir = _proton_request_with_version_retry("get", f"{api_origin}{inv_path}", cookies, meta, timeout=timeout, **pkw)
                if ir.status_code == 200:
                    invs = (ir.json() or {}).get("Invoices") or []
                    due_times: list[int] = []
                    for inv in invs:
                        if not isinstance(inv, dict):
                            continue
                        is_unpaid = (
                            inv.get("State") == 0
                            or int(inv.get("AmountDue") or 0) > int(inv.get("AmountCharged") or 0)
                        )
                        if not is_unpaid:
                            continue
                        due_ts = parse_subscription_expiry(inv.get("DueTime") or inv.get("CreateTime"))
                        if due_ts is not None:
                            due_times.append(due_ts)
                    if due_times:
                        sub_grace_end = min(due_times) + PROTON_DELINQUENT_GRACE_DAYS * 86400
                    break
                if ir.status_code == 422:
                    break
            except Exception:  # noqa: BLE001
                break
    raw_max_conn = int(vpn.get("MaxConnect") or 1)
    max_conn = raw_max_conn - 1 if vpn.get("BrowserExtension") and raw_max_conn > 1 else raw_max_conn
    return {
        "maxConnect": max_conn,
        "maxTier": int(vpn.get("MaxTier") or 0),
        "planTitle": str(vpn.get("PlanTitle") or vpn.get("PlanName") or sub_plan_title or ""),
        "username": email or str(vpn.get("Name") or ""),
        "certsCount": certs_count,
        "subscriptionExpiresAt": sub_expires_at,
        "subscriptionRenew": sub_renew,
        "subscriptionDelinquent": delinquent,
        "subscriptionGraceEnd": sub_grace_end,
    }


def proton_fetch_logicals_http(
    cookies: dict[str, str],
    meta: dict[str, Any],
    timeout: int = 20,
    *,
    proxy: dict[str, Any] | None = None,
) -> list[dict]:
    api_origin = str(meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    resp = _proton_request_with_version_retry(
        "get",
        f"{api_origin}/api/vpn/v1/logicals",
        cookies,
        meta,
        timeout=timeout,
        **_proxy_kw(proxy),
    )
    if resp.status_code in (401, 403, 422):
        raise VpnProviderError("Proton session expired, please sign in again", needs_reauth=True, status_code=resp.status_code)
    if resp.status_code >= 400:
        raise VpnProviderError(f"Proton logicals API error HTTP {resp.status_code}", status_code=resp.status_code)
    try:
        data = resp.json() or {}
    except Exception as exc:  # noqa: BLE001
        raise VpnProviderError(f"Invalid JSON from Proton logicals API: {exc}") from None
    return list(data.get("LogicalServers") or [])


def proton_create_cert_http(
    cookies: dict[str, str],
    meta: dict[str, Any],
    ed_pub_b64: str,
    device_name: str,
    peer: dict,
    timeout: int = 15,
    *,
    proxy: dict[str, Any] | None = None,
) -> dict:
    api_origin = str(meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    resp = _proton_request_with_version_retry(
        "post",
        f"{api_origin}/api/vpn/v1/certificate",
        cookies,
        meta,
        extra_headers={"Content-Type": "application/json"},
        json_body={
            "ClientPublicKey": ed_pub_b64,
            "Mode": "persistent",
            "DeviceName": device_name,
            "Features": _proton_features_payload(peer),
        },
        timeout=timeout,
        **_proxy_kw(proxy),
    )
    if resp.status_code == 401:
        raise VpnProviderError("Proton session expired, please sign in again", needs_reauth=True, status_code=401)
    if resp.status_code == 422:
        try:
            body_err = resp.json() or {}
        except Exception:  # noqa: BLE001
            body_err = {}
        if body_err.get("Code") == 5003:
            raise VpnProviderError(
                "Proton web app version is outdated, please sign in again",
                needs_reauth=True,
                status_code=422,
            )
    if resp.status_code in (403, 429):
        raise VpnProviderError(
            f"Proton rate limited or blocked request (HTTP {resp.status_code})",
            status_code=resp.status_code,
        )
    if resp.status_code >= 400:
        raise VpnProviderError(f"Proton certificate creation failed (HTTP {resp.status_code})", status_code=resp.status_code)
    try:
        return resp.json() or {}
    except Exception as exc:  # noqa: BLE001
        raise VpnProviderError(f"Invalid JSON from Proton certificate API: {exc}") from None


def proton_delete_cert_http(
    cookies: dict[str, str],
    meta: dict[str, Any],
    serial_or_fp: str,
    timeout: int = 12,
    *,
    raise_on_auth: bool = False,
    proxy: dict[str, Any] | None = None,
) -> bool:
    if not serial_or_fp:
        return False
    api_origin = str(meta.get("api_origin") or PROTON_DEFAULT_API_ORIGIN).rstrip("/")
    payload = {"SerialNumber": serial_or_fp} if serial_or_fp.isdigit() else {"ClientPublicKeyFingerprint": serial_or_fp}
    resp = _proton_request_with_version_retry(
        "delete",
        f"{api_origin}/api/vpn/v1/certificate",
        cookies,
        meta,
        extra_headers={"Content-Type": "application/json"},
        json_body=payload,
        timeout=timeout,
        **_proxy_kw(proxy),
    )
    if raise_on_auth and resp.status_code in (401, 403, 422):
        raise VpnProviderError(
            "Proton session expired, please sign in again",
            needs_reauth=True,
            status_code=resp.status_code,
        )
    if resp.status_code not in (200, 204, 404):
        return False
    if resp.status_code == 404:
        return True
    try:
        body = resp.json() or {}
        if "Count" in body:
            return int(body["Count"] or 0) > 0
    except Exception:  # noqa: BLE001
        pass
    return True


def build_proton_delete_certs_js(uid: str, app_version: str, key_ids: list[str]) -> str:
    hdr_json = json.dumps({"x-pm-uid": uid, "x-pm-appversion": app_version, "Content-Type": "application/json"})
    ids_json = json.dumps([str(x) for x in key_ids if x], ensure_ascii=False)
    return f"""(async () => {{
  const IDS = {ids_json};
  const HDRS = {hdr_json};
  let revoked = 0;
  for (const id of IDS) {{
    const payload = /^\\d+$/.test(id) ? {{ SerialNumber: id }} : {{ ClientPublicKeyFingerprint: id }};
    const r = await fetch('/api/vpn/v1/certificate', {{
      method: 'DELETE',
      credentials: 'include',
      headers: HDRS,
      body: JSON.stringify(payload),
    }});
    if (r.status === 404 || r.status === 204) {{
      revoked += 1;
    }} else if (r.status === 200) {{
      let body = {{}};
      try {{ body = await r.json(); }} catch {{}}
      if (!('Count' in body) || Number(body.Count || 0) > 0) revoked += 1;
    }} else if (r.status === 401 || r.status === 403 || r.status === 422 || r.status === 429) {{
      return {{ ok: false, status: r.status, revoked }};
    }}
  }}
  return {{ ok: true, revoked }};
}})()"""


# -------------------- Persistent Browser Profile Helpers --------------------

_VPN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PROFILE_LOCK_COND = threading.Condition()
_ACTIVE_PROFILES: set[str] = set()

# Keep cookies, Local Storage, IndexedDB, and Default/Network intact; drop heavy caches only.
_PROFILE_PRUNE_TOP = (
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
    "component_crx_cache",
    "BrowserMetrics",
    "Crashpad",
    "OptGuideOnDeviceModel",
    "OnDeviceHeadSuggestModel",
    "Safe Browsing",
    "WidevineCdm",
)
_PROFILE_PRUNE_DEFAULT = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "Media Cache",
    "blob_storage",
    "File System",
    os.path.join("Service Worker", "CacheStorage"),
    os.path.join("Service Worker", "ScriptCache"),
)
_CHROMIUM_LOCK_FILES = (
    "SingletonLock",
    "SingletonCookie",
    "SingletonSocket",
    "DevToolsActivePort",
    os.path.join("Default", "LOCK"),
)


def vpn_profile_dir_for(profiles_root: str, vid: str) -> str:
    clean_id = str(vid or "").strip()
    if not _VPN_ID_RE.fullmatch(clean_id):
        raise VpnProviderError("Invalid VPN account ID")
    root_abs = os.path.abspath(profiles_root)
    candidate = os.path.abspath(os.path.join(root_abs, clean_id))
    if os.path.dirname(candidate) != root_abs:
        raise VpnProviderError("Invalid VPN profile path")
    return candidate


def acquire_vpn_profile(vid: str, timeout: float = 0.0) -> bool:
    clean_id = str(vid or "").strip()
    if not clean_id:
        return False
    with _PROFILE_LOCK_COND:
        if clean_id not in _ACTIVE_PROFILES:
            _ACTIVE_PROFILES.add(clean_id)
            return True
        if timeout <= 0:
            return False
        deadline = time.monotonic() + float(timeout)
        while clean_id in _ACTIVE_PROFILES:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _PROFILE_LOCK_COND.wait(timeout=rem)
        _ACTIVE_PROFILES.add(clean_id)
        return True


def release_vpn_profile(vid: str) -> None:
    clean_id = str(vid or "").strip()
    if not clean_id:
        return
    with _PROFILE_LOCK_COND:
        _ACTIVE_PROFILES.discard(clean_id)
        _PROFILE_LOCK_COND.notify_all()


def clear_chromium_locks(profile_dir: str) -> None:
    for rel in _CHROMIUM_LOCK_FILES:
        path = os.path.join(profile_dir, rel)
        try:
            if os.path.lexists(path):
                os.unlink(path)
        except OSError:
            pass


def prune_vpn_profile_dir(profile_dir: str) -> None:
    if not profile_dir or not os.path.isdir(profile_dir):
        return
    clear_chromium_locks(profile_dir)
    for rel in _PROFILE_PRUNE_TOP:
        target = os.path.join(profile_dir, rel)
        if os.path.exists(target):
            shutil.rmtree(target, ignore_errors=True)
    default_dir = os.path.join(profile_dir, "Default")
    if os.path.isdir(default_dir):
        for rel in _PROFILE_PRUNE_DEFAULT:
            target = os.path.join(default_dir, rel)
            if os.path.exists(target):
                shutil.rmtree(target, ignore_errors=True)


def save_vpn_profile_from_staging(
    staging_dir: str,
    profiles_root: str,
    vid: str,
    *,
    already_locked: bool = False,
) -> str | None:
    if not staging_dir or not os.path.isdir(staging_dir) or not profiles_root:
        return None
    target = vpn_profile_dir_for(profiles_root, vid)
    prune_vpn_profile_dir(staging_dir)
    acquired = False
    if not already_locked:
        acquired = acquire_vpn_profile(vid, timeout=15.0)
        if not acquired:
            return None
    try:
        os.makedirs(profiles_root, exist_ok=True)
        try:
            os.chmod(profiles_root, 0o700)
        except OSError:
            pass
        if os.path.abspath(staging_dir) != os.path.abspath(target):
            if os.path.exists(target):
                shutil.rmtree(target, ignore_errors=True)
            shutil.move(staging_dir, target)
        try:
            os.chmod(target, 0o700)
        except OSError:
            pass
        return target
    finally:
        if acquired:
            release_vpn_profile(vid)


def _should_try_browser_refresh(provider: str, exc: VpnProviderError) -> bool:
    if exc.proxy_error:
        return False
    return bool(exc.needs_reauth) or (provider == "surfshark" and exc.status_code == 403)


# -------------------- Persistence & Orchestration --------------------


def compute_recommended_limit(provider: str, max_connections: int = 0) -> int:
    if provider == "surfshark":
        return SURFSHARK_RECOMMENDED_MAX
    if provider == "proton":
        return max(1, int(max_connections)) if max_connections > 0 else PROTON_DEFAULT_PLUS_MAX
    return 10


class VpnAccountManager:
    """Thread-safe persistent store for connected Surfshark and Proton VPN accounts."""

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self._lock = threading.RLock()
        loaded = _read_json(cfg.vpn_accounts_file, [])
        self.accounts: list[dict] = loaded if isinstance(loaded, list) else []

    def _save(self) -> None:
        _write_json(self.cfg.vpn_accounts_file, self.accounts)

    def export_accounts(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self.accounts)

    def replace_all(self, accounts: list[dict]) -> int:
        with self._lock:
            self.accounts = copy.deepcopy(accounts)
            self._save()
            return len(self.accounts)

    def get_account(self, vid: str) -> dict | None:
        with self._lock:
            for acc in self.accounts:
                if acc.get("id") == vid:
                    return dict(acc)
        return None

    @staticmethod
    def _apply_auto_subscription(
        target: dict,
        *,
        expires_at: Any = None,
        renew: Any = None,
        delinquent: Any = None,
        grace_end: Any = None,
    ) -> None:
        delinq = max(0, int(target.get("subscription_delinquent") or 0))
        if delinquent is not None:
            try:
                delinq = max(0, int(delinquent))
            except (TypeError, ValueError):
                delinq = 0
            target["subscription_delinquent"] = delinq
        if not target.get("subscription_expires_manual"):
            if delinq > 0:
                parsed_grace = parse_subscription_expiry(grace_end)
                target["subscription_expires_at"] = parsed_grace
            else:
                parsed_exp = parse_subscription_expiry(expires_at)
                if parsed_exp is not None:
                    target["subscription_expires_at"] = parsed_exp
        parsed_renew = _parse_optional_bool(renew)
        if parsed_renew is not None:
            target["subscription_renew"] = parsed_renew

    def upsert_account(
        self,
        *,
        provider: str,
        label: str = "",
        account_id: str = "",
        account_email: str = "",
        plan: str = "",
        max_connections: int = 0,
        max_tier: int = 0,
        max_keys: int = 0,
        remote_keys_count: int = 0,
        subscription_expires_at: Any = None,
        subscription_renew: Any = None,
        subscription_delinquent: Any = None,
        subscription_grace_end: Any = None,
        subscription_note: str | None = None,
        cookies: dict[str, str] | None = None,
        meta: dict[str, Any] | None = None,
        proxy: dict[str, Any] | None = None,
        proxy_pool_id: str = "",
        set_proxy: bool = False,
        status: str = "connected",
        last_error: str = "",
    ) -> dict:
        prov = str(provider or "").strip().lower()
        if prov not in SUPPORTED_VPN_PROVIDERS:
            raise VpnProviderError(f"Unsupported VPN provider: {provider}")
        now_ts = int(time.time())
        default_max_conn = SURFSHARK_RECOMMENDED_MAX if prov == "surfshark" else (max_connections or PROTON_DEFAULT_PLUS_MAX)
        default_max_keys = SURFSHARK_MAX_KEYS if prov == "surfshark" else (max_keys or 50)
        with self._lock:
            target = None
            if account_id:
                target = next((a for a in self.accounts if a.get("id") == account_id), None)
            if target is None and account_email:
                target = next(
                    (
                        a for a in self.accounts
                        if a.get("provider") == prov
                        and (a.get("account_email") or "").lower() == account_email.lower()
                    ),
                    None,
                )
            if target is not None:
                if label.strip():
                    target["label"] = label.strip()
                if account_email:
                    target["account_email"] = account_email
                if plan:
                    target["plan"] = plan
                if max_connections > 0:
                    target["max_connections"] = int(max_connections)
                if max_tier >= 0:
                    target["max_tier"] = int(max_tier)
                if max_keys > 0:
                    target["max_keys"] = int(max_keys)
                target["remote_keys_count"] = int(remote_keys_count)
                self._apply_auto_subscription(
                    target,
                    expires_at=subscription_expires_at,
                    renew=subscription_renew,
                    delinquent=subscription_delinquent,
                    grace_end=subscription_grace_end,
                )
                if subscription_note is not None:
                    target["subscription_note"] = str(subscription_note).strip()
                if cookies is not None:
                    target["cookies"] = dict(cookies)
                if meta is not None:
                    target["meta"] = dict(meta)
                if set_proxy:
                    next_proxy = dict(proxy) if (isinstance(proxy, dict) and proxy.get("server")) else None
                    target["proxy"] = next_proxy
                    target["proxy_pool_id"] = str(proxy_pool_id or "").strip() if next_proxy else ""
                    target["proxy_error"] = False
                elif status == "connected" and (
                    not target.get("proxy")
                    or (isinstance(proxy, dict) and proxy == target.get("proxy"))
                ):
                    target["proxy_error"] = False
                target["status"] = status
                target["last_error"] = last_error
                target["updated_at"] = now_ts
                self._save()
                return dict(target)

            vid = "vpn_" + uuid.uuid4().hex[:10]
            default_label = (
                f"{'Surfshark' if prov == 'surfshark' else 'Proton VPN'} {account_email or time.strftime('%m-%d %H:%M')}"
            )
            init_proxy = dict(proxy) if (set_proxy and isinstance(proxy, dict) and proxy.get("server")) else None
            entry: dict[str, Any] = {
                "id": vid,
                "provider": prov,
                "label": label.strip() or default_label,
                "account_email": account_email,
                "plan": plan or ("Unlimited" if prov == "surfshark" else ""),
                "max_connections": int(max_connections or default_max_conn),
                "max_tier": int(max_tier),
                "max_keys": int(default_max_keys),
                "remote_keys_count": int(remote_keys_count),
                "subscription_expires_at": None,
                "subscription_renew": None,
                "subscription_delinquent": 0,
                "subscription_expires_manual": False,
                "subscription_note": str(subscription_note or "").strip(),
                "cookies": dict(cookies or {}),
                "meta": dict(meta or {}),
                "proxy": init_proxy,
                "proxy_pool_id": str(proxy_pool_id or "").strip() if init_proxy else "",
                "proxy_error": False,
                "status": status,
                "last_error": last_error,
                "created_at": now_ts,
                "updated_at": now_ts,
            }
            self._apply_auto_subscription(
                entry,
                expires_at=subscription_expires_at,
                renew=subscription_renew,
                delinquent=subscription_delinquent,
                grace_end=subscription_grace_end,
            )
            self.accounts.append(entry)
            self._save()
            return dict(entry)

    def patch_account(
        self,
        vid: str,
        *,
        label: str | None = None,
        subscription_expires_at: Any = None,
        set_subscription_expires_at: bool = False,
        subscription_note: str | None = None,
        proxy: dict[str, Any] | None = None,
        proxy_pool_id: str = "",
        set_proxy: bool = False,
    ) -> dict | None:
        with self._lock:
            for acc in self.accounts:
                if acc.get("id") != vid:
                    continue
                if label is not None and label.strip():
                    acc["label"] = label.strip()[:120]
                if set_subscription_expires_at:
                    if subscription_expires_at is None or str(subscription_expires_at).strip() == "":
                        acc["subscription_expires_at"] = None
                        acc["subscription_expires_manual"] = False
                    else:
                        parsed = parse_subscription_expiry(subscription_expires_at)
                        if parsed is None:
                            raise VpnProviderError("Invalid subscription expiration date")
                        acc["subscription_expires_at"] = parsed
                        acc["subscription_expires_manual"] = True
                if subscription_note is not None:
                    acc["subscription_note"] = str(subscription_note).strip()[:240]
                if set_proxy:
                    next_proxy = dict(proxy) if (isinstance(proxy, dict) and proxy.get("server")) else None
                    next_pool_id = str(proxy_pool_id or "").strip() if next_proxy else ""
                    if next_proxy != acc.get("proxy") or next_pool_id != str(acc.get("proxy_pool_id") or ""):
                        acc["proxy"] = next_proxy
                        acc["proxy_pool_id"] = next_pool_id
                        acc["proxy_error"] = False
                        acc["last_error"] = ""
                acc["updated_at"] = int(time.time())
                self._save()
                return dict(acc)
        return None

    def update_account(self, vid: str, **fields: Any) -> dict | None:
        with self._lock:
            for acc in self.accounts:
                if acc.get("id") == vid:
                    acc.update(fields)
                    acc["updated_at"] = int(time.time())
                    self._save()
                    return dict(acc)
        return None

    def profile_dir_for(self, vid: str) -> str:
        return vpn_profile_dir_for(self.cfg.vpn_profiles_dir, vid)

    def has_profile(self, vid: str) -> bool:
        try:
            return os.path.isdir(self.profile_dir_for(vid))
        except VpnProviderError:
            return False

    def delete_profile(self, vid: str) -> bool:
        try:
            target = self.profile_dir_for(vid)
        except VpnProviderError:
            return False
        if not os.path.exists(target):
            return False
        if not acquire_vpn_profile(vid, timeout=15.0):
            log.warning("Could not delete busy VPN profile dir for %s", vid)
            return False
        try:
            shutil.rmtree(target, ignore_errors=True)
            return not os.path.exists(target)
        finally:
            release_vpn_profile(vid)

    def _silent_browser_refresh(
        self,
        acc: dict,
        *,
        in_page_fn: Callable[..., Any] | None = None,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        vid = str(acc.get("id") or "")
        if not self.has_profile(vid):
            return {"ok": False, "needs_reauth": False, "skipped": True, "error": "No saved VPN browser profile"}
        from muse2api.guided_login import refresh_vpn_profile_session

        acc_proxy = _vpn_account_proxy(acc)
        return refresh_vpn_profile_session(
            provider=str(acc.get("provider") or ""),
            vid=vid,
            profile_dir=self.profile_dir_for(vid),
            meta=dict(acc.get("meta") or {}),
            configured_chromium=str(getattr(self.cfg, "chromium", "") or ""),
            timeout=timeout,
            in_page_fn=in_page_fn,
            **_proxy_kw(acc_proxy),
        )

    def delete_account(self, vid: str) -> dict | None:
        removed: dict | None = None
        with self._lock:
            for idx, acc in enumerate(self.accounts):
                if acc.get("id") == vid:
                    removed = self.accounts.pop(idx)
                    self._save()
                    break
        if removed is not None:
            self.delete_profile(vid)
        return removed

    def public_account(self, acc: dict, proxy_entries: list[dict] | None = None) -> dict:
        vid = acc.get("id")
        prov = str(acc.get("provider") or "")
        linked = [
            e for e in (proxy_entries or [])
            if e.get("vpn_account_id") == vid
        ]
        max_conn = int(acc.get("max_connections") or 0)
        acc_proxy = _vpn_account_proxy(acc)
        proxy_issue: str | None = None
        if acc_proxy:
            pool_pid = str(acc.get("proxy_pool_id") or "").strip()
            if proxy_entries is not None:
                matched_entry = None
                if pool_pid:
                    matched_entry = next((e for e in proxy_entries if e.get("id") == pool_pid), None)
                    if matched_entry is None:
                        proxy_issue = "pool_deleted"
                else:
                    srv = str(acc_proxy.get("server") or "").strip()
                    if srv:
                        matched_entry = next((e for e in proxy_entries if e.get("server") == srv), None)
                if matched_entry is not None:
                    if not matched_entry.get("enabled", True):
                        proxy_issue = "pool_disabled"
                    elif (matched_entry.get("status") or {}).get("reachable") is False:
                        proxy_issue = "pool_unreachable"
            if proxy_issue is None and acc.get("proxy_error"):
                proxy_issue = "proxy_failed"
        return {
            "id": vid,
            "provider": prov,
            "label": acc.get("label") or vid,
            "account_email": acc.get("account_email") or "",
            "plan": acc.get("plan") or "",
            "max_connections": max_conn,
            "recommended_limit": compute_recommended_limit(prov, max_conn),
            "max_tier": int(acc.get("max_tier") or 0),
            "max_keys": int(acc.get("max_keys") or SURFSHARK_MAX_KEYS),
            "remote_keys_count": int(acc.get("remote_keys_count") or 0),
            "proxy_count": len(linked),
            "enabled_proxy_count": sum(1 for e in linked if e.get("enabled", True)),
            "healthy_proxy_count": sum(1 for e in linked if (e.get("status") or {}).get("ok") is True),
            "has_profile": self.has_profile(str(vid or "")),
            "proxy": public_proxy(acc_proxy),
            "proxy_issue": proxy_issue,
            "subscription_expires_at": acc.get("subscription_expires_at"),
            "subscription_renew": acc.get("subscription_renew"),
            "subscription_delinquent": int(acc.get("subscription_delinquent") or 0),
            "subscription_expires_manual": bool(acc.get("subscription_expires_manual")),
            "subscription_note": acc.get("subscription_note") or "",
            "status": acc.get("status") or "connected",
            "last_error": acc.get("last_error") or "",
            "created_at": acc.get("created_at"),
            "updated_at": acc.get("updated_at"),
        }

    def list_public(self, proxy_entries: list[dict] | None = None) -> list[dict]:
        with self._lock:
            return [self.public_account(a, proxy_entries) for a in self.accounts]

    def _update_subscription_fields(
        self,
        vid: str,
        *,
        expires_at: Any = None,
        renew: Any = None,
        delinquent: Any = None,
        grace_end: Any = None,
    ) -> dict | None:
        with self._lock:
            for acc in self.accounts:
                if acc.get("id") == vid:
                    self._apply_auto_subscription(
                        acc,
                        expires_at=expires_at,
                        renew=renew,
                        delinquent=delinquent,
                        grace_end=grace_end,
                    )
                    self._save()
                    return dict(acc)
        return None

    def sync_account(self, vid: str) -> dict:
        acc = self.get_account(vid)
        if not acc:
            raise VpnProviderError("VPN account not found")
        prov = str(acc.get("provider") or "")
        cookies = dict(acc.get("cookies") or {})
        meta = dict(acc.get("meta") or {})
        acc_proxy = _vpn_account_proxy(acc)
        pkw = _proxy_kw(acc_proxy)
        has_prof = self.has_profile(vid)
        if not cookies and not has_prof:
            self.update_account(vid, status="needs_reauth", last_error="Missing saved session, please sign in again")
            return {"ok": False, "needs_reauth": True, "error": "VPN session expired, please sign in again"}

        http_err: VpnProviderError | None = None
        if cookies:
            try:
                if prov == "surfshark":
                    keys = surfshark_list_keys_http(cookies, **pkw)
                    sub_info = surfshark_get_subscription_http(cookies, **pkw)
                    updated = self.update_account(
                        vid,
                        account_email=sub_info.get("email") or acc.get("account_email") or "",
                        plan=sub_info.get("plan") or acc.get("plan") or "Unlimited",
                        remote_keys_count=len(keys),
                        proxy_error=False,
                        status="connected",
                        last_error="",
                    )
                    updated = self._update_subscription_fields(
                        vid,
                        expires_at=sub_info.get("subscription_expires_at"),
                        renew=sub_info.get("subscription_renew"),
                    ) or updated
                elif prov == "proton":
                    info = proton_get_info_http(cookies, meta, **pkw)
                    updated = self.update_account(
                        vid,
                        account_email=info.get("username") or acc.get("account_email") or "",
                        plan=info.get("planTitle") or acc.get("plan") or "",
                        max_connections=info.get("maxConnect") or acc.get("max_connections") or PROTON_DEFAULT_PLUS_MAX,
                        max_tier=info.get("maxTier", acc.get("max_tier") or 0),
                        remote_keys_count=info.get("certsCount", 0),
                        meta=meta,
                        proxy_error=False,
                        status="connected",
                        last_error="",
                    )
                    updated = self._update_subscription_fields(
                        vid,
                        expires_at=info.get("subscriptionExpiresAt"),
                        renew=info.get("subscriptionRenew"),
                        delinquent=info.get("subscriptionDelinquent"),
                        grace_end=info.get("subscriptionGraceEnd"),
                    ) or updated
                else:
                    raise VpnProviderError(f"Unsupported VPN provider: {prov}")
                return {"ok": True, "account": updated}
            except VpnProviderError as exc:
                http_err = exc
                if not (has_prof and _should_try_browser_refresh(prov, exc)):
                    if exc.proxy_error:
                        self.update_account(vid, proxy_error=True, last_error=str(exc))
                        return {"ok": False, "needs_reauth": False, "proxy_error": True, "error": str(exc)}
                    if exc.needs_reauth:
                        self.update_account(vid, status="needs_reauth", last_error=str(exc))
                        return {"ok": False, "needs_reauth": True, "error": str(exc)}
                    self.update_account(vid, last_error=str(exc))
                    return {"ok": False, "needs_reauth": False, "error": str(exc)}

        # Layer 2: silently reopen the persisted Chromium profile so the site auto-renews its session.
        ref = self._silent_browser_refresh(acc)
        if ref.get("ok"):
            fresh_cookies = dict(ref.get("cookies") or cookies)
            fresh_meta = dict(ref.get("meta") or meta)
            info = dict(ref.get("info") or {})
            if prov == "surfshark":
                sub_info = extract_surfshark_subscription(info.get("subscription"), info.get("me"))
                updated = self.update_account(
                    vid,
                    account_email=info.get("email") or sub_info.get("email") or acc.get("account_email") or "",
                    plan=sub_info.get("plan") or acc.get("plan") or "Unlimited",
                    remote_keys_count=int(
                        info["count"] if info.get("count") is not None else acc.get("remote_keys_count") or 0
                    ),
                    cookies=fresh_cookies,
                    proxy_error=False,
                    status="connected",
                    last_error="",
                )
                updated = self._update_subscription_fields(
                    vid,
                    expires_at=sub_info.get("subscription_expires_at"),
                    renew=sub_info.get("subscription_renew"),
                ) or updated
            else:
                updated = self.update_account(
                    vid,
                    account_email=info.get("username") or acc.get("account_email") or "",
                    plan=info.get("planTitle") or acc.get("plan") or "",
                    max_connections=info.get("maxConnect") or acc.get("max_connections") or PROTON_DEFAULT_PLUS_MAX,
                    max_tier=info.get("maxTier", acc.get("max_tier") or 0),
                    remote_keys_count=int(
                        info["certsCount"] if info.get("certsCount") is not None else acc.get("remote_keys_count") or 0
                    ),
                    cookies=fresh_cookies,
                    meta=fresh_meta,
                    proxy_error=False,
                    status="connected",
                    last_error="",
                )
                updated = self._update_subscription_fields(
                    vid,
                    expires_at=info.get("subscriptionExpiresAt"),
                    renew=info.get("subscriptionRenew"),
                    delinquent=info.get("subscriptionDelinquent"),
                    grace_end=info.get("subscriptionGraceEnd"),
                ) or updated
            return {"ok": True, "account": updated, "refreshed": True}

        if ref.get("proxy_error"):
            err_msg = str(ref.get("error") or "VPN proxy connection failed, change or remove proxy")
            self.update_account(vid, proxy_error=True, last_error=err_msg)
            return {"ok": False, "needs_reauth": False, "proxy_error": True, "error": err_msg}

        needs_reauth = bool(ref.get("needs_reauth")) or (http_err.needs_reauth if http_err else True)
        err_msg = str(
            (ref.get("error") if ref.get("needs_reauth") else "")
            or (str(http_err) if http_err else "")
            or ref.get("error")
            or "VPN session expired, please sign in again"
        )
        if needs_reauth:
            self.update_account(vid, status="needs_reauth", last_error=err_msg)
            return {"ok": False, "needs_reauth": True, "error": err_msg}
        self.update_account(vid, last_error=err_msg)
        return {"ok": False, "needs_reauth": False, "error": err_msg}

    def generate_from_saved_account(
        self,
        vid: str,
        proxy_pool: Any,
        *,
        count: int,
        countries: list[str] | str | None = None,
        keepalive: int | None = None,
        verify_fn: Callable[[list[dict]], tuple[list[dict], dict]] | None = None,
    ) -> dict:
        acc = self.get_account(vid)
        if not acc:
            raise VpnProviderError("VPN account not found")
        prov = str(acc.get("provider") or "")
        cookies = dict(acc.get("cookies") or {})
        meta = dict(acc.get("meta") or {})
        acc_proxy = _vpn_account_proxy(acc)
        pkw = _proxy_kw(acc_proxy)
        has_prof = self.has_profile(vid)
        if not cookies and not has_prof:
            self.update_account(vid, status="needs_reauth", last_error="Missing saved session, please sign in again")
            return {"ok": False, "needs_reauth": True, "error": "VPN session expired, please sign in again"}

        target_countries = normalize_countries(countries)
        existing_eps = {
            str(e.get("endpoint") or "")
            for e in proxy_pool.entries
            if e.get("vpn_account_id") == vid or e.get("kind") == "wireguard"
        }

        refreshed = False
        try:
            if prov == "surfshark":
                n = max(1, min(SURFSHARK_MAX_BATCH, int(count)))
                ka = 0 if keepalive is None else int(keepalive)
                clusters = fetch_surfshark_clusters(**pkw)
                planned = plan_surfshark_endpoints(
                    clusters, n, target_countries, exclude_endpoints=existing_eps
                )
                num_keys = math.ceil(len(planned) / SURFSHARK_PER_KEY)
                prefix = f"m2a-{vid[-4:]}-{time.strftime('%m%d%H%M')}"
                keypairs = []
                pub_payload = []
                for idx in range(1, num_keys + 1):
                    priv_b64, pub_b64 = generate_x25519_keypair()
                    kname = f"{prefix}-{idx:02d}"
                    keypairs.append({"name": kname, "priv": priv_b64, "pub": pub_b64, "id": ""})
                    pub_payload.append({"name": kname, "pubKey": pub_b64, "manual": True})

                reg: dict[str, Any] | None = None
                fresh_cookies = cookies
                fresh_email = str(acc.get("account_email") or "")
                http_err: VpnProviderError | None = None
                if cookies:
                    try:
                        reg = surfshark_register_keys_http(cookies, pub_payload, **pkw)
                    except VpnProviderError as exc:
                        http_err = exc
                        if not (has_prof and _should_try_browser_refresh("surfshark", exc)):
                            raise

                if reg is None:
                    reg_timeout = max(45.0, len(pub_payload) * 5.0 + 20.0)
                    ref = self._silent_browser_refresh(
                        acc,
                        in_page_fn=lambda eval_js, info, ck, m: eval_js(
                            build_surfshark_register_js(pub_payload), timeout=reg_timeout
                        ),
                    )
                    if not ref.get("ok"):
                        if ref.get("proxy_error"):
                            raise VpnProviderError(
                                str(ref.get("error") or "VPN proxy connection failed, change or remove proxy"),
                                needs_reauth=False,
                                proxy_error=True,
                            )
                        needs_reauth = bool(ref.get("needs_reauth")) or (http_err.needs_reauth if http_err else True)
                        err_msg = str(
                            (ref.get("error") if ref.get("needs_reauth") else "")
                            or (str(http_err) if http_err else "")
                            or ref.get("error")
                            or "Surfshark session expired, please sign in again"
                        )
                        raise VpnProviderError(err_msg, needs_reauth=needs_reauth)
                    refreshed = True
                    fresh_cookies = dict(ref.get("cookies") or cookies)
                    info = dict(ref.get("info") or {})
                    fresh_email = str(info.get("email") or fresh_email)
                    self.update_account(
                        vid,
                        account_email=fresh_email,
                        cookies=fresh_cookies,
                        status="connected",
                        last_error="",
                    )
                    if ref.get("action_error") is not None:
                        act_err = ref["action_error"]
                        if isinstance(act_err, VpnProviderError):
                            raise act_err
                        raise VpnProviderError(str(act_err))
                    raw_reg = ref.get("action_result")
                    if not isinstance(raw_reg, dict):
                        raise VpnProviderError("Invalid response from Surfshark key registration")
                    reg = raw_reg

                reg_rows = list(reg.get("registered") or [])
                reg_by_pub = {str(r.get("pubKey") or ""): r for r in reg_rows}
                ok_pubs = {
                    str(r.get("pubKey") or "")
                    for r in reg_rows
                    if r.get("status") in (200, 201, "exists")
                }
                if refreshed and not ok_pubs:
                    raise VpnProviderError(
                        str(reg.get("error") or "Surfshark key registration failed"),
                        needs_reauth=bool(reg.get("needsReauth")),
                    )
                for kp in keypairs:
                    kp["id"] = str((reg_by_pub.get(kp["pub"]) or {}).get("id") or "")

                added: list[dict] = []
                errors: list[str] = []
                for i, item in enumerate(planned):
                    kp = keypairs[i // SURFSHARK_PER_KEY]
                    if refreshed and kp["pub"] not in ok_pubs:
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

                if added:
                    proxy_pool.sync_wireguard_tunnels(wait_ports=[int(e["local_port"]) for e in added if e.get("local_port")])
                self.update_account(
                    vid,
                    account_email=fresh_email,
                    cookies=fresh_cookies,
                    remote_keys_count=int(reg.get("totalKeys") or acc.get("remote_keys_count") or 0),
                    proxy_error=False,
                    status="connected",
                    last_error="",
                )
            elif prov == "proton":
                n = max(1, min(PROTON_MAX_BATCH, int(count)))
                ka = 25 if keepalive is None else int(keepalive)
                added = []
                errors = []
                certs_added = 0
                http_err = None
                use_browser_fallback = not bool(cookies)

                if cookies:
                    try:
                        info = proton_get_info_http(cookies, meta, **pkw)
                        max_tier = int(info.get("maxTier") or acc.get("max_tier") or 0)
                        max_conn = int(info.get("maxConnect") or acc.get("max_connections") or PROTON_DEFAULT_PLUS_MAX)
                        logicals = proton_fetch_logicals_http(cookies, meta, **pkw)
                        peers = select_proton_servers(
                            logicals, max_tier, n, target_countries, exclude_endpoints=existing_eps
                        )
                        mid_err: VpnProviderError | None = None
                        for idx, peer in enumerate(peers, 1):
                            if idx > 1:
                                time.sleep(0.5 + random.random() * 0.4)
                            ed_pub, x_priv = generate_proton_ed25519_keypair()
                            dev_name = f"m2a-{vid[-4:]}-{peer['countryCode'].lower()}-{int(time.time()) % 10000}-{idx}"
                            try:
                                cert = proton_create_cert_http(cookies, meta, ed_pub, dev_name, peer, **pkw)
                            except VpnProviderError as cert_exc:
                                if certs_added > 0:
                                    mid_err = cert_exc
                                    errors.append(str(cert_exc))
                                    break
                                raise
                            certs_added += 1
                            conf = build_proton_conf(x_priv, peer, dev_name, keepalive=ka)
                            key_id = str(cert.get("SerialNumber") or cert.get("ClientKeyFingerprint") or "")
                            try:
                                added.append(
                                    proxy_pool.add_wireguard(
                                        conf,
                                        name=f"pt-{peer['name']}",
                                        vpn_account_id=vid,
                                        vpn_provider="proton",
                                        vpn_key_id=key_id,
                                        vpn_key_name=dev_name,
                                        enabled=True,
                                        sync_wiremux=False,
                                    )
                                )
                            except Exception as exc:  # noqa: BLE001
                                errors.append(str(exc))

                        if added:
                            proxy_pool.sync_wireguard_tunnels(
                                wait_ports=[int(e["local_port"]) for e in added if e.get("local_port")]
                            )
                        self.update_account(
                            vid,
                            account_email=info.get("username") or acc.get("account_email") or "",
                            plan=info.get("planTitle") or acc.get("plan") or "",
                            max_connections=max_conn,
                            max_tier=max_tier,
                            remote_keys_count=int(info.get("certsCount") or 0) + certs_added,
                            meta=meta,
                            proxy_error=bool(mid_err and mid_err.proxy_error),
                            status="needs_reauth" if (mid_err and mid_err.needs_reauth) else "connected",
                            last_error=str(mid_err) if mid_err else "",
                        )
                    except VpnProviderError as exc:
                        http_err = exc
                        if certs_added == 0 and has_prof and _should_try_browser_refresh("proton", exc):
                            use_browser_fallback = True
                        else:
                            raise

                if use_browser_fallback:
                    def _proton_in_page(eval_js, info_obj, ck_obj, meta_obj):
                        uid = str(meta_obj.get("x_pm_uid") or info_obj.get("uid") or "")
                        app_ver = str(meta_obj.get("x_pm_appversion") or info_obj.get("appVersion") or "")
                        log_res = eval_js(build_proton_logicals_js(uid, app_ver), timeout=45.0)
                        if not isinstance(log_res, dict) or not log_res.get("ok"):
                            raise VpnProviderError(
                                str((log_res or {}).get("error") or "Failed to load Proton servers"),
                                needs_reauth=bool((log_res or {}).get("needsReauth")),
                            )
                        tier = int(
                            info_obj["maxTier"]
                            if info_obj.get("maxTier") is not None
                            else acc.get("max_tier") or 0
                        )
                        peers = select_proton_servers(
                            list(log_res.get("logicals") or []),
                            tier,
                            n,
                            target_countries,
                            exclude_endpoints=existing_eps,
                        )
                        prepared: list[dict[str, Any]] = []
                        js_items: list[dict[str, Any]] = []
                        ts_tag = int(time.time()) % 10000
                        for idx, peer in enumerate(peers, 1):
                            ed_pub, x_priv = generate_proton_ed25519_keypair()
                            dev_name = f"m2a-{vid[-4:]}-{peer['countryCode'].lower()}-{ts_tag}-{idx}"
                            prepared.append({"peer": peer, "x_priv": x_priv, "dev_name": dev_name})
                            js_items.append({
                                "edPubKey": ed_pub,
                                "deviceName": dev_name,
                                "features": _proton_features_payload(peer),
                            })
                        reg_timeout = max(45.0, len(js_items) * 5.0 + 20.0)
                        reg_res = eval_js(build_proton_register_js(uid, app_ver, js_items), timeout=reg_timeout)
                        if not isinstance(reg_res, dict):
                            raise VpnProviderError("Invalid response from Proton certificate registration")
                        return {"prepared": prepared, "reg": reg_res}

                    ref = self._silent_browser_refresh(acc, in_page_fn=_proton_in_page)
                    if not ref.get("ok"):
                        if ref.get("proxy_error"):
                            raise VpnProviderError(
                                str(ref.get("error") or "VPN proxy connection failed, change or remove proxy"),
                                needs_reauth=False,
                                proxy_error=True,
                            )
                        needs_reauth = bool(ref.get("needs_reauth")) or (http_err.needs_reauth if http_err else True)
                        err_msg = str(
                            (ref.get("error") if ref.get("needs_reauth") else "")
                            or (str(http_err) if http_err else "")
                            or ref.get("error")
                            or "Proton session expired, please sign in again"
                        )
                        raise VpnProviderError(err_msg, needs_reauth=needs_reauth)

                    refreshed = True
                    fresh_cookies = dict(ref.get("cookies") or cookies)
                    fresh_meta = dict(ref.get("meta") or meta)
                    info_obj = dict(ref.get("info") or {})
                    max_tier = int(
                        info_obj["maxTier"] if info_obj.get("maxTier") is not None else acc.get("max_tier") or 0
                    )
                    max_conn = int(
                        info_obj.get("maxConnect") or acc.get("max_connections") or PROTON_DEFAULT_PLUS_MAX
                    )
                    base_certs = int(
                        info_obj["certsCount"]
                        if info_obj.get("certsCount") is not None
                        else acc.get("remote_keys_count") or 0
                    )
                    self.update_account(
                        vid,
                        account_email=info_obj.get("username") or acc.get("account_email") or "",
                        plan=info_obj.get("planTitle") or acc.get("plan") or "",
                        max_connections=max_conn,
                        max_tier=max_tier,
                        remote_keys_count=base_certs,
                        cookies=fresh_cookies,
                        meta=fresh_meta,
                        status="connected",
                        last_error="",
                    )
                    if ref.get("action_error") is not None:
                        act_err = ref["action_error"]
                        if isinstance(act_err, VpnProviderError):
                            raise act_err
                        raise VpnProviderError(str(act_err))

                    act = dict(ref.get("action_result") or {})
                    prepared = list(act.get("prepared") or [])
                    reg_res = dict(act.get("reg") or {})
                    reg_by_dev = {str(r.get("deviceName") or ""): r for r in reg_res.get("registered") or []}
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
                        raise VpnProviderError(
                            str(reg_res.get("error") or "Proton certificate registration failed"),
                            needs_reauth=bool(reg_res.get("needsReauth")),
                        )
                    if reg_res.get("error"):
                        errors.append(str(reg_res["error"]))
                    if added:
                        proxy_pool.sync_wireguard_tunnels(
                            wait_ports=[int(e["local_port"]) for e in added if e.get("local_port")]
                        )
                    self.update_account(
                        vid,
                        remote_keys_count=base_certs + certs_added,
                        proxy_error=False,
                        status="connected",
                        last_error="",
                    )
            else:
                raise VpnProviderError(f"Unsupported VPN provider: {prov}")
        except VpnProviderError as exc:
            if exc.proxy_error:
                self.update_account(vid, proxy_error=True, last_error=str(exc))
                return {"ok": False, "needs_reauth": False, "proxy_error": True, "error": str(exc)}
            if exc.needs_reauth:
                self.update_account(vid, status="needs_reauth", last_error=str(exc))
                return {"ok": False, "needs_reauth": True, "error": str(exc)}
            self.update_account(vid, last_error=str(exc))
            return {"ok": False, "needs_reauth": False, "error": str(exc)}

        verify_meta: dict[str, Any] = {}
        if verify_fn and added:
            added, verify_meta = verify_fn(added)
        return {
            "ok": True,
            "needs_reauth": False,
            "refreshed": refreshed,
            "added_count": len(added),
            "errors": errors,
            "added": added,
            **verify_meta,
        }

    def revoke_remote_keys_best_effort(self, acc: dict, key_ids: list[str]) -> int:
        prov = str(acc.get("provider") or "")
        vid = str(acc.get("id") or "")
        cookies = dict(acc.get("cookies") or {})
        meta = dict(acc.get("meta") or {})
        pkw = _proxy_kw(_vpn_account_proxy(acc))
        uniq_ids = [kid for kid in dict.fromkeys(key_ids) if kid]
        has_prof = bool(vid) and self.has_profile(vid)
        if not uniq_ids or (not cookies and not has_prof):
            return 0
        revoked = 0
        remaining: list[str] = list(uniq_ids)
        auth_failed = False

        if cookies:
            for idx, kid in enumerate(uniq_ids):
                try:
                    if prov == "surfshark" and surfshark_delete_key_http(cookies, kid, raise_on_auth=True, **pkw):
                        revoked += 1
                    elif prov == "proton" and proton_delete_cert_http(cookies, meta, kid, raise_on_auth=True, **pkw):
                        revoked += 1
                    remaining = uniq_ids[idx + 1:]
                except VpnProviderError as exc:
                    if exc.proxy_error:
                        break
                    if _should_try_browser_refresh(prov, exc):
                        auth_failed = True
                        remaining = uniq_ids[idx:]
                        break
                    remaining = uniq_ids[idx + 1:]
                except Exception:  # noqa: BLE001
                    remaining = uniq_ids[idx + 1:]
                    continue

        if remaining and has_prof and (not cookies or auth_failed):
            def _revoke_in_page(eval_js, info_obj, ck_obj, meta_obj):
                if prov == "surfshark":
                    return eval_js(build_surfshark_delete_keys_js(remaining), timeout=30.0)
                uid = str(meta_obj.get("x_pm_uid") or info_obj.get("uid") or "")
                app_ver = str(meta_obj.get("x_pm_appversion") or info_obj.get("appVersion") or "")
                return eval_js(build_proton_delete_certs_js(uid, app_ver, remaining), timeout=30.0)

            try:
                ref = self._silent_browser_refresh(acc, in_page_fn=_revoke_in_page)
                if ref.get("ok"):
                    if vid and self.get_account(vid):
                        self.update_account(
                            vid,
                            cookies=dict(ref.get("cookies") or cookies),
                            meta=dict(ref.get("meta") or meta),
                        )
                    act = ref.get("action_result")
                    if isinstance(act, dict):
                        revoked += int(act.get("revoked") or 0)
            except Exception as exc:  # noqa: BLE001
                log.debug("Silent browser revoke failed for %s: %s", vid, exc)
        return revoked
