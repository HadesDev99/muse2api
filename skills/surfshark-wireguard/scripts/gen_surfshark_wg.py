#!/usr/bin/env python3
"""Generate Surfshark WireGuard .conf files and public-key registration payloads."""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

CLUSTERS_URL = "https://api.surfshark.com/v4/server/clusters/generic"
WG_ADDRESS = "10.14.0.2/16"
WG_DNS = "162.252.172.57, 149.154.159.92"
WG_PORT = 51820
MAX_ACCOUNT_KEYS = 50
DNS_RESOLVERS = ("1.1.1.1", "8.8.8.8", "9.9.9.9", "208.67.222.222", "1.0.0.1", "8.8.4.4")

# Prioritize reliable international regions first; keep HK last unless explicitly requested.
PRIORITY_COUNTRIES = (
    "US", "CA", "GB", "AU", "JP", "SG", "DE", "NL", "FR", "CH",
    "SE", "NO", "FI", "IE", "NZ", "KR", "TW", "ES", "IT", "AT",
)
DEPRIORITIZED_COUNTRIES = {"HK"}

PKCS8_X25519_PREFIX = bytes.fromhex("302e020100300506032b656e04220420")
SPKI_X25519_PREFIX = bytes.fromhex("302a300506032b656e032100")
COUNTRY_ALIASES = {"UK": "GB"}


def generate_x25519_keypair() -> tuple[str, str]:
    """Return (private_key_b64, public_key_b64) using wg, openssl, or cryptography."""
    wg_bin = shutil.which("wg")
    if wg_bin:
        priv = subprocess.check_output([wg_bin, "genkey"], text=True, stderr=subprocess.DEVNULL).strip()
        pub = subprocess.check_output([wg_bin, "pubkey"], input=priv + "\n", text=True, stderr=subprocess.DEVNULL).strip()
        if len(base64.b64decode(priv)) == 32 and len(base64.b64decode(pub)) == 32:
            return priv, pub

    openssl_bin = shutil.which("openssl")
    if openssl_bin:
        priv_der = subprocess.check_output(
            [openssl_bin, "genpkey", "-algorithm", "X25519", "-outform", "DER"],
            stderr=subprocess.DEVNULL,
        )
        pub_der = subprocess.check_output(
            [openssl_bin, "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
            input=priv_der,
            stderr=subprocess.DEVNULL,
        )
        if len(priv_der) != 48 or not priv_der.startswith(PKCS8_X25519_PREFIX):
            raise RuntimeError(f"Unexpected X25519 private key DER format (len={len(priv_der)}).")
        if len(pub_der) != 44 or not pub_der.startswith(SPKI_X25519_PREFIX):
            raise RuntimeError(f"Unexpected X25519 public key DER format (len={len(pub_der)}).")

        priv_b64 = base64.b64encode(priv_der[-32:]).decode("ascii")
        pub_b64 = base64.b64encode(pub_der[-32:]).decode("ascii")
        return priv_b64, pub_b64

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        sk = X25519PrivateKey.generate()
        priv_raw = sk.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        pub_raw = sk.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        return base64.b64encode(priv_raw).decode("ascii"), base64.b64encode(pub_raw).decode("ascii")
    except ImportError as exc:
        raise RuntimeError(
            "No X25519 key generator available: install WireGuard ('wg'), OpenSSL, or Python 'cryptography'."
        ) from exc


def fetch_clusters(timeout: int = 15) -> list[dict]:
    req = urllib.request.Request(CLUSTERS_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [c for c in data if c.get("pubKey") and c.get("connectionName") and c.get("countryCode")]


def parse_countries(raw: str | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for tok in re.split(r"[\s,;]+", raw.strip()):
        if not tok:
            continue
        code = COUNTRY_ALIASES.get(tok.upper(), tok.upper())
        if code not in out:
            out.append(code)
    return out


def sort_clusters(clusters: list[dict], requested_countries: list[str]) -> list[dict]:
    if requested_countries:
        order = {cc: i for i, cc in enumerate(requested_countries)}
        filtered = [c for c in clusters if c["countryCode"].upper() in order]
        return sorted(
            filtered,
            key=lambda c: (order[c["countryCode"].upper()], int(c.get("load") or 50), c["connectionName"]),
        )

    prio = {cc: i for i, cc in enumerate(PRIORITY_COUNTRIES)}

    def rank(c: dict) -> tuple[int, int, str]:
        cc = c["countryCode"].upper()
        if cc in prio:
            return (0, prio[cc], c["connectionName"])
        if cc in DEPRIORITIZED_COUNTRIES:
            return (2, 0, c["connectionName"])
        return (1, int(c.get("load") or 50), c["connectionName"])

    return sorted(clusters, key=rank)


def spread_by_subnet(ips: set[str] | list[str]) -> list[str]:
    """Order IPv4 addresses round-robin across /24 subnets for max diversity."""
    valid: list[str] = []
    for raw in ips:
        try:
            addr = ipaddress.IPv4Address(raw.strip())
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


def discover_host_ips(host: str, use_dig: bool) -> list[str]:
    ips: set[str] = set()

    if use_dig:
        for dns in DNS_RESOLVERS:
            for _ in range(2):
                try:
                    res = subprocess.run(
                        ["dig", "+short", "+time=2", "+tries=1", f"@{dns}", host, "A"],
                        capture_output=True,
                        text=True,
                        timeout=4,
                    )
                    for ln in res.stdout.splitlines():
                        ips.add(ln.strip())
                except Exception:
                    continue

    # Always query DoH too (works on Windows and increases discovered IP pool).
    doh_endpoints = (
        (f"https://cloudflare-dns.com/dns-query?name={host}&type=A", {"Accept": "application/dns-json"}),
        (f"https://dns.google/resolve?name={host}&type=A", {}),
    )
    rounds = 2 if use_dig else 4
    for _ in range(rounds):
        for url, hdrs in doh_endpoints:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **hdrs})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                for ans in payload.get("Answer") or []:
                    if ans.get("type") == 1 and ans.get("data"):
                        ips.add(str(ans["data"]))
            except Exception:
                continue

    if not ips:
        try:
            for ai in socket.getaddrinfo(host, WG_PORT, socket.AF_INET, socket.SOCK_DGRAM):
                ips.add(ai[4][0])
        except Exception:
            pass

    return spread_by_subnet(ips)


def plan_endpoints(
    clusters: list[dict],
    count: int,
    city_ips: dict[str, list[str]] | None = None,
    balance_countries: bool = False,
) -> list[dict]:
    """Allocate `count` unique endpoints across clusters, expanding via discovered IPs if needed."""
    if not clusters:
        raise ValueError("No Surfshark clusters match the requested country filter.")

    if count <= len(clusters):
        if balance_countries:
            by_cc: dict[str, list[dict]] = {}
            cc_order: list[str] = []
            for c in clusters:
                cc = c["countryCode"].upper()
                if cc not in by_cc:
                    by_cc[cc] = []
                    cc_order.append(cc)
                by_cc[cc].append(c)

            chosen: list[dict] = []
            while len(chosen) < count:
                progressed = False
                for cc in cc_order:
                    if by_cc[cc] and len(chosen) < count:
                        chosen.append(by_cc[cc].pop(0))
                        progressed = True
                if not progressed:
                    break
        else:
            chosen = clusters[:count]

        items: list[dict] = []
        for c in chosen:
            short = c["connectionName"].split(".")[0]
            items.append({
                "filename": f"{short}.conf",
                "short": short,
                "country": c.get("country", c["countryCode"]),
                "countryCode": c["countryCode"].upper(),
                "location": c.get("location", short),
                "pubKey": c["pubKey"],
                "endpoint": f"{c['connectionName']}:{WG_PORT}",
            })
        return items

    # count > len(clusters): expand across discovered distinct IPv4 addresses.
    city_ips = city_ips or {}
    used_ips: set[str] = set()
    per_city_pool: dict[str, list[str]] = {}
    for c in clusters:
        short = c["connectionName"].split(".")[0]
        uniq: list[str] = []
        for ip in city_ips.get(short, []):
            if ip not in used_ips:
                used_ips.add(ip)
                uniq.append(ip)
        per_city_pool[short] = uniq

    # Guarantee at least 1 slot per city (hostname fallback if DNS returned empty).
    slot_eps: dict[str, list[str]] = {}
    for c in clusters:
        short = c["connectionName"].split(".")[0]
        if per_city_pool[short]:
            slot_eps[short] = [f"{per_city_pool[short].pop(0)}:{WG_PORT}"]
        else:
            slot_eps[short] = [f"{c['connectionName']}:{WG_PORT}"]

    allocated = len(clusters)
    while allocated < count:
        progressed = False
        for c in clusters:
            if allocated >= count:
                break
            short = c["connectionName"].split(".")[0]
            if per_city_pool[short]:
                slot_eps[short].append(f"{per_city_pool[short].pop(0)}:{WG_PORT}")
                allocated += 1
                progressed = True
        if not progressed:
            raise ValueError(
                f"Only {allocated} unique Surfshark endpoints discovered across {len(clusters)} cities "
                f"(requested {count}). Add more countries or lower --count."
            )

    items = []
    for c in clusters:
        short = c["connectionName"].split(".")[0]
        eps = slot_eps[short]
        for idx, ep in enumerate(eps, 1):
            fname = f"{short}.conf" if idx == 1 else f"{short}-{idx}.conf"
            loc = c.get("location", short)
            label_loc = loc if idx == 1 else f"{loc} {idx}"
            items.append({
                "filename": fname,
                "short": short,
                "country": c.get("country", c["countryCode"]),
                "countryCode": c["countryCode"].upper(),
                "location": label_loc,
                "pubKey": c["pubKey"],
                "endpoint": ep,
            })
    return items


def build_register_js(public_keys: list[dict]) -> str:
    payload_json = json.dumps(public_keys, ensure_ascii=False, indent=2)
    return f"""(async () => {{
  const KEYS = {payload_json};
  const API = '/vpn/p_api/v1/account/users/public-keys';
  const curResp = await fetch(API, {{ credentials: 'include' }});
  if (curResp.status === 401) {{
    return {{ ok: false, error: 'UNAUTHORIZED_RELOAD_NEEDED', status: 401 }};
  }}
  if (!curResp.ok) {{
    return {{ ok: false, error: 'LIST_FAILED', status: curResp.status, body: (await curResp.text()).slice(0, 300) }};
  }}
  const existing = await curResp.json();
  if (!Array.isArray(existing)) {{
    return {{ ok: false, error: 'UNEXPECTED_LIST_PAYLOAD', body: existing }};
  }}
  const havePub = new Set(existing.map(x => x.pubKey));
  const missing = KEYS.filter(k => !havePub.has(k.pubKey));
  if (existing.length + missing.length > {MAX_ACCOUNT_KEYS}) {{
    return {{
      ok: false,
      error: 'KEY_LIMIT_EXCEEDED',
      existingCount: existing.length,
      neededNew: missing.length,
      maxAllowed: {MAX_ACCOUNT_KEYS},
      existingNames: existing.map(x => x.name),
    }};
  }}
  const results = [];
  let posted = 0;
  for (const k of KEYS) {{
    if (havePub.has(k.pubKey)) {{
      results.push({{ name: k.name, status: 'exists' }});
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
    let expiresAt = null;
    let errText = null;
    if (r.ok) {{
      try {{ expiresAt = (await r.json()).expiresAt || null; }} catch {{}}
    }} else {{
      errText = (await r.text()).slice(0, 200);
    }}
    results.push({{ name: k.name, status: r.status, expiresAt, errText }});
    if (r.status === 429 || r.status === 403 || r.status === 401) {{
      return {{
        ok: false,
        error: r.status === 401 ? 'UNAUTHORIZED_RELOAD_NEEDED' : 'RATE_LIMITED_OR_BLOCKED_STOPPED',
        stoppedAt: k.name,
        status: r.status,
        registered: results,
      }};
    }}
  }}
  const finalResp = await fetch(API, {{ credentials: 'include' }});
  const finalList = finalResp.ok ? await finalResp.json() : [];
  const failed = results.filter(x => x.status !== 201 && x.status !== 200 && x.status !== 'exists');
  return {{
    ok: failed.length === 0,
    registered: results,
    failedCount: failed.length,
    totalAccountKeys: Array.isArray(finalList) ? finalList.length : null,
  }};
}})()
"""


def write_secure_file(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)


def run_generation(args: argparse.Namespace) -> dict:
    count = args.count
    if count < 1 or count > MAX_ACCOUNT_KEYS * 10:
        raise ValueError(f"--count must be between 1 and {MAX_ACCOUNT_KEYS * 10} (got {count}).")
    if args.per_key < 1 or args.per_key > 10:
        raise ValueError(f"--per-key must be between 1 and 10 (got {args.per_key}).")

    num_keys = math.ceil(count / args.per_key)
    if args.existing_keys + num_keys > MAX_ACCOUNT_KEYS:
        max_new_confs = max(0, (MAX_ACCOUNT_KEYS - args.existing_keys) * args.per_key)
        raise ValueError(
            f"Need {num_keys} key pairs, but account already has {args.existing_keys}/{MAX_ACCOUNT_KEYS}. "
            f"Max new configs without deleting old keys: {max_new_confs}."
        )

    out_dir = Path(args.out).expanduser().resolve()
    if out_dir.exists():
        existing_confs = list(out_dir.glob("*.conf"))
        if existing_confs and not args.overwrite:
            raise ValueError(
                f"Output directory {out_dir} already has {len(existing_confs)} .conf files. "
                "Use a new --out path or pass --overwrite."
            )
        if args.overwrite:
            for fp in existing_confs:
                fp.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)

    keys_dir = out_dir / ".keys"
    keys_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(keys_dir, 0o700)

    req_countries = parse_countries(args.countries)
    clusters = sort_clusters(fetch_clusters(), req_countries)
    if not clusters:
        raise ValueError(f"No Surfshark servers found for countries: {req_countries}")

    city_ips: dict[str, list[str]] = {}
    if count > len(clusters):
        if args.no_dns:
            raise ValueError(
                f"Requested {count} configs but only {len(clusters)} cities available and --no-dns is set."
            )
        use_dig = shutil.which("dig") is not None
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            futs = {
                ex.submit(discover_host_ips, c["connectionName"], use_dig): c["connectionName"].split(".")[0]
                for c in clusters
            }
            for fut in concurrent.futures.as_completed(futs):
                city_ips[futs[fut]] = fut.result()

    items = plan_endpoints(clusters, count, city_ips, balance_countries=bool(req_countries))

    prefix = args.prefix or f"wg-{time.strftime('%m%d-%H%M')}"
    keypairs: list[dict] = []
    public_keys: list[dict] = []
    for idx in range(1, num_keys + 1):
        kname = f"{prefix}-{idx:02d}"
        priv_b64, pub_b64 = generate_x25519_keypair()
        kp = {"name": kname, "private_key": priv_b64, "public_key": pub_b64}
        write_secure_file(keys_dir / f"{kname}.json", json.dumps(kp, indent=2) + "\n")
        keypairs.append(kp)
        public_keys.append({"name": kname, "pubKey": pub_b64, "manual": True})

    by_cc: dict[str, int] = {}
    for i, item in enumerate(items):
        kp = keypairs[i // args.per_key]
        conf_text = (
            f"# {item['country']}, {item['location']} ({kp['name']})\n"
            "[Interface]\n"
            f"Address = {WG_ADDRESS}\n"
            f"PrivateKey = {kp['private_key']}\n"
            f"DNS = {WG_DNS}\n"
            "[Peer]\n"
            f"PublicKey = {item['pubKey']}\n"
            "AllowedIPs = 0.0.0.0/0\n"
            f"Endpoint = {item['endpoint']}\n"
        )
        write_secure_file(out_dir / item["filename"], conf_text)
        by_cc[item["countryCode"]] = by_cc.get(item["countryCode"], 0) + 1

    pub_json_path = keys_dir / "public_keys.json"
    reg_js_path = keys_dir / "register_keys.js"
    write_secure_file(pub_json_path, json.dumps(public_keys, indent=2) + "\n")
    write_secure_file(reg_js_path, build_register_js(public_keys))

    safety_warnings: list[str] = []
    if len(items) > 30:
        safety_warnings.append(
            "Recommended safe limit is 25 to 30 active proxies per Surfshark account "
            "(Surfshark caps ~36 simultaneous handshakes). Keep extras disabled/standby in Muse2API "
            "(or set keepalive=0 if using optional standalone WireMux) and avoid probing >30 tunnels at once."
        )
    if len(items) > 100:
        safety_warnings.append(
            "Over 100 configs on a single Surfshark account increases Fair Use risk; split across multiple Surfshark accounts (25 to 30 active per account)."
        )

    return {
        "out_dir": str(out_dir),
        "count": len(items),
        "key_pairs_count": len(public_keys),
        "per_key": args.per_key,
        "countries": dict(sorted(by_cc.items(), key=lambda kv: (-kv[1], kv[0]))),
        "public_keys_file": str(pub_json_path),
        "register_js_file": str(reg_js_path),
        "public_keys": public_keys,
        "recommended_keepalive": 0 if len(items) > 30 else 25,
        "safety_warnings": safety_warnings,
    }


def run_self_test() -> None:
    # 1. Keypair generation & format
    priv1, pub1 = generate_x25519_keypair()
    priv2, pub2 = generate_x25519_keypair()
    assert len(base64.b64decode(priv1)) == 32 and len(base64.b64decode(pub1)) == 32
    assert priv1 != priv2 and pub1 != pub2

    # 2. Subnet spreading maximizes /24 diversity
    spread = spread_by_subnet({"1.2.3.1", "1.2.3.2", "5.6.7.1", "127.0.0.1", "10.0.0.1", "not-an-ip"})
    assert spread[:2] in (["1.2.3.1", "5.6.7.1"], ["5.6.7.1", "1.2.3.1"])
    assert len(spread) == 3

    # 3. Country aliases & sorting
    assert parse_countries("uk, us, JP") == ["GB", "US", "JP"]
    fake_clusters = [
        {"country": "United States", "countryCode": "US", "location": "New York", "connectionName": "us-nyc.prod.surfshark.com", "pubKey": "A" * 43 + "=", "load": 20},
        {"country": "United States", "countryCode": "US", "location": "Dallas", "connectionName": "us-dal.prod.surfshark.com", "pubKey": "B" * 43 + "=", "load": 15},
        {"country": "Japan", "countryCode": "JP", "location": "Tokyo", "connectionName": "jp-tok.prod.surfshark.com", "pubKey": "C" * 43 + "=", "load": 30},
    ]

    # 4. Single-per-city allocation
    p1 = plan_endpoints(fake_clusters, 2)
    assert len(p1) == 2 and len({x["endpoint"] for x in p1}) == 2

    # 5. Multi-IP expansion when count > cities
    fake_ips = {
        "us-nyc": ["194.33.45.1", "194.54.144.2", "194.33.45.3"],
        "us-dal": ["2.56.189.1", "212.102.40.2"],
        "jp-tok": ["154.47.20.1", "154.47.20.2"],
    }
    p2 = plan_endpoints(fake_clusters, 6, fake_ips)
    assert len(p2) == 6
    assert len({x["endpoint"] for x in p2}) == 6
    assert len({x["filename"] for x in p2}) == 6

    # 6. Register JS contains public key, manual: true, rate-limit stop, delay, and never private key
    js = build_register_js([{"name": "test-01", "pubKey": pub1, "manual": True}])
    assert pub1 in js and "manual: true" in js and priv1 not in js
    assert "RATE_LIMITED_OR_BLOCKED_STOPPED" in js and "setTimeout" in js

    # 7. Secure file permissions (POSIX)
    with tempfile.TemporaryDirectory(prefix="ss_wg_test_") as td:
        fp = Path(td) / "sample.conf"
        write_secure_file(fp, "[Interface]\n")
        if os.name != "nt":
            assert (fp.stat().st_mode & 0o777) == 0o600

    print("SELF_TEST_OK")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Surfshark WireGuard .conf files and key registration payload.")
    parser.add_argument("--count", type=int, help="Number of WireGuard .conf files to create (1 to 500).")
    parser.add_argument("--out", type=str, help="Output folder (default: ./surfshark-wg-<count>).")
    parser.add_argument("--countries", type=str, help="Optional comma-separated country codes, e.g. US,CA,JP,SG.")
    parser.add_argument("--per-key", type=int, default=10, help="Max configs per Key Pair (default: 10, max: 10).")
    parser.add_argument("--prefix", type=str, help="Key Pair name prefix (default: wg-MMDD-HHMM).")
    parser.add_argument("--existing-keys", type=int, default=0, help="Key Pairs already registered on the Surfshark account.")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing .conf files in --out.")
    parser.add_argument("--no-dns", action="store_true", help="Disable multi-IP DNS expansion.")
    parser.add_argument("--list-countries", action="store_true", help="List available Surfshark countries and city counts.")
    parser.add_argument("--self-test", action="store_true", help="Run offline self-test assertions.")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return 0

    if args.list_countries:
        clusters = fetch_clusters()
        counts: dict[str, tuple[str, int]] = {}
        for c in clusters:
            cc = c["countryCode"].upper()
            name, n = counts.get(cc, (c.get("country", cc), 0))
            counts[cc] = (name, n + 1)
        for cc, (name, n) in sorted(counts.items(), key=lambda kv: (-kv[1][1], kv[0])):
            print(f"{cc:3s} {n:2d} cities  {name}")
        print(f"Total: {len(clusters)} cities across {len(counts)} countries")
        return 0

    if not args.count:
        parser.error("--count is required (or pass --self-test / --list-countries).")
    if not args.out:
        args.out = f"./surfshark-wg-{args.count}"

    summary = run_generation(args)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
