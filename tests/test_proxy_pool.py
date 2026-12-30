"""Unit and FastAPI ASGI route tests for built-in WireGuard & HTTP/SOCKS5 Proxy Pool."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-proxy-pool-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="proxy-pool-test-key",
)

from muse2api import app  # noqa: E402
from muse2api.config import Config  # noqa: E402
from muse2api.proxy_pool import (  # noqa: E402
    ProxyPoolError,
    ProxyPoolManager,
    parse_and_normalize_wg_conf,
)
import requests  # noqa: E402
from test_invites import QueryClient  # noqa: E402


class PatchClient(QueryClient):
    async def patch(self, path, json_data=None):
        body = json.dumps(json_data).encode() if json_data is not None else b""
        return await self.request("PATCH", path, body=body, headers={"content-type": "application/json"})

    async def put(self, path, json_data=None):
        body = json.dumps(json_data).encode() if json_data is not None else b""
        return await self.request("PUT", path, body=body, headers={"content-type": "application/json"})


def _make_key(seed: int) -> str:
    raw = bytes([(seed + i) % 256 for i in range(32)])
    return base64.b64encode(raw).decode("ascii")


def _sample_wg_conf(priv: str, pub: str | None = None, endpoint: str = "198.51.100.1:51820", comment: str = "# Key for wg-demo-1") -> str:
    pub_val = pub or _make_key(99)
    return (
        "[Interface]\n"
        f"{comment}\n"
        "# Bouncing = 7\n"
        f"PrivateKey = {priv}\n"
        "Address = 10.2.0.2/32, fd00::2/128\n"
        "DNS = 10.2.0.1, 2001:4860:4860::8888\n\n"
        "[Peer]\n"
        "# US-TX#304\n"
        f"PublicKey = {pub_val}\n"
        "AllowedIPs = 0.0.0.0/0, ::/0\n"
        f"Endpoint = {endpoint}\n"
        "PersistentKeepalive = 25\n"
    )


class ParseWireGuardTests(unittest.TestCase):
    def test_normalizes_ipv4_dns_allowedips_and_comment_label(self):
        priv = _make_key(1)
        res = parse_and_normalize_wg_conf(_sample_wg_conf(priv))
        self.assertEqual(res["name"], "US-TX#304")
        res_fallback = parse_and_normalize_wg_conf(
            _sample_wg_conf(priv).replace("# US-TX#304\n", "")
        )
        self.assertEqual(res_fallback["name"], "wg-demo-1")
        self.assertEqual(res["endpoint"], "198.51.100.1:51820")
        self.assertEqual(len(res["key_fingerprint"]), 16)
        conf = res["normalized_conf"]
        self.assertIn("Address = 10.2.0.2/32", conf)
        self.assertNotIn("fd00::2", conf)
        self.assertIn("DNS = 1.1.1.1", conf)
        self.assertIn("AllowedIPs = 0.0.0.0/0", conf)
        self.assertNotIn("::/0", conf)

    def test_rejects_masked_bad_length_and_missing_sections(self):
        with self.assertRaises(ProxyPoolError):
            parse_and_normalize_wg_conf(_sample_wg_conf("wMWo*****"))
        with self.assertRaises(ProxyPoolError):
            parse_and_normalize_wg_conf(_sample_wg_conf("not-base64!!!"))
        short_key = base64.b64encode(b"too-short").decode("ascii")
        with self.assertRaises(ProxyPoolError):
            parse_and_normalize_wg_conf(_sample_wg_conf(short_key))
        with self.assertRaises(ProxyPoolError):
            parse_and_normalize_wg_conf("[Interface]\nPrivateKey = " + _make_key(2))
        with self.assertRaises(ProxyPoolError):
            parse_and_normalize_wg_conf(
                f"[Interface]\nPrivateKey = {_make_key(3)}\n[Peer]\nPublicKey = {_make_key(4)}\n"
            )


class ProxyPoolManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="m2a-mgr-")
        self.cfg = Config(base_dir=self.tmp.name, profile_root=self.tmp.name)
        self.cfg.wg_port_start = 18801
        self.cfg.wg_port_end = 18803
        self.cfg.ensure_dirs()
        self.mgr = ProxyPoolManager(self.cfg)

    def tearDown(self):
        self.mgr.stop_all()
        self.tmp.cleanup()

    def test_wireguard_add_duplicate_rollback_and_port_exhaustion(self):
        priv1 = _make_key(10)
        with patch.object(self.mgr, "start_entry") as start_mock:
            e1 = self.mgr.add_wireguard(_sample_wg_conf(priv1, endpoint="1.1.1.1:51820"), name="us-1")
            self.assertEqual(e1["local_port"], 18801)
            self.assertEqual(e1["server"], "http://127.0.0.1:18801")
            start_mock.assert_called_once_with(e1["id"])
            wg_path = os.path.join(self.cfg.wireguard_dir, f"{e1['id']}.wg.conf")
            self.assertTrue(os.path.isfile(wg_path))
            self.assertEqual(os.stat(wg_path).st_mode & 0o777, 0o600)

            # Duplicate (PrivateKey, Endpoint) must be rejected
            with self.assertRaises(ProxyPoolError):
                self.mgr.add_wireguard(_sample_wg_conf(priv1, endpoint="1.1.1.1:51820"), name="dup")

            # Shared PrivateKey with a distinct Endpoint is allowed (e.g. Surfshark multi-city)
            e2 = self.mgr.add_wireguard(_sample_wg_conf(priv1, endpoint="2.2.2.2:51820"), name="us-2")
            # Keepalive 0 must be preserved cleanly
            ka0_conf = _sample_wg_conf(_make_key(12), endpoint="3.3.3.3:51820").replace(
                "PersistentKeepalive = 25", "PersistentKeepalive = 0"
            )
            e3 = self.mgr.add_wireguard(ka0_conf, name="us-3", vpn_provider="surfshark", vpn_account_id="vpn_1")
            e3_txt = Path(self.cfg.wireguard_dir, f"{e3['id']}.wg.conf").read_text(encoding="utf-8")
            self.assertIn("PersistentKeepalive = 0", e3_txt)
            self.assertEqual([e2["local_port"], e3["local_port"]], [18802, 18803])
            with self.assertRaises(ProxyPoolError):
                self.mgr.add_wireguard(_sample_wg_conf(_make_key(13), endpoint="4.4.4.4:51820"), name="us-4")

        # Rollback deletes persisted file & entry if start_entry raises
        self.mgr.delete_entry(e3["id"])
        with patch.object(self.mgr, "start_entry", side_effect=ProxyPoolError("boom")):
            with self.assertRaises(ProxyPoolError):
                self.mgr.add_wireguard(_sample_wg_conf(_make_key(14), endpoint="5.5.5.5:51820"), name="fail")
        self.assertEqual(len(self.mgr.entries), 2)

    def test_http_socks5_batch_redaction_and_auto_assign(self):
        res = self.mgr.add_batch_text(
            "# comment\n"
            "res-1|http://alice:secretpass@10.0.0.2:8080\n"
            "socks-1|socks5://bob:s3cr3t@10.0.0.3:1080\n"
            "http://alice:secretpass@10.0.0.2:8080\n"
            "bad-url-without-scheme\n"
        )
        self.assertEqual(len(res["added"]), 2)
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(len(res["errors"]), 1)

        pub = self.mgr.list_public([])
        for item in pub:
            self.assertNotIn("password", item)
            self.assertTrue(item["has_password"])
            self.assertNotIn("secretpass", json.dumps(item))
            self.assertNotIn("s3cr3t", json.dumps(item))

        # Mark first faster/healthy, second also healthy
        self.mgr.entries[0]["status"] = {"ok": True, "latency_ms": 40}
        self.mgr.entries[1]["status"] = {"ok": True, "latency_ms": 120}

        fake_store = MagicMock()
        fake_store.accounts = [
            {"id": "acc1", "label": "A1", "enabled": True, "proxy": {}},
            {"id": "acc2", "label": "A2", "enabled": True, "proxy": {"server": "http://existing:8080"}},
            {"id": "acc3", "label": "A3", "enabled": True, "proxy": {}},
            {"id": "acc4", "label": "A4", "enabled": False, "proxy": {}},
        ]

        def _upd(aid, **kw):
            for a in fake_store.accounts:
                if a["id"] == aid:
                    a.update(kw)

        fake_store.update_account.side_effect = _upd

        out = self.mgr.auto_assign(fake_store, only_unassigned=True, allow_sharing=False)
        self.assertEqual(out["assigned_count"], 2)
        self.assertEqual(out["remaining_unassigned"], 0)
        self.assertEqual(fake_store.accounts[0]["proxy"]["server"], "http://10.0.0.2:8080")
        self.assertEqual(fake_store.accounts[2]["proxy"]["server"], "socks5://10.0.0.3:1080")
        self.assertEqual(fake_store.accounts[1]["proxy"]["server"], "http://existing:8080")

    def test_wireguard_test_entry_auto_restarts_on_probe_failure(self):
        with patch.object(self.mgr, "start_entry"):
            entry = self.mgr.add_wireguard(_sample_wg_conf(_make_key(25)), name="wg-heal")

        ok_ip = MagicMock(status_code=200, content=b'{"ip":"203.0.113.10","country":"US"}')
        ok_ip.json.return_value = {"ip": "203.0.113.10", "country": "US"}
        ok_cf = MagicMock(status_code=200, text="fl=1\nloc=US\n")
        ok_muse = MagicMock(status_code=200, text="<html>muse</html>")

        with (
            patch.object(self.mgr, "is_running", return_value=True),
            patch.object(self.mgr, "restart_entry") as restart_mock,
            patch("muse2api.proxy_pool.requests.Session.get", side_effect=[TimeoutError("read timeout"), ok_ip, ok_cf, ok_muse]),
            patch("muse2api.proxy_pool.time.sleep"),
        ):
            res = self.mgr.test_entry(entry["id"])

        restart_mock.assert_called_once_with(entry["id"])
        self.assertTrue(res["status"]["ok"])
        self.assertTrue(res["status"]["quality_ok"])
        self.assertEqual(res["status"]["exit_ip"], "203.0.113.10")
        self.assertTrue(res["status"]["muse_reachable"])

    def test_quality_checks_auto_disable_bad_region_cf_mismatch_and_muse_gate(self):
        self.mgr.add_http_or_socks("http://10.0.0.11:8080", name="bad-vn")
        self.mgr.add_http_or_socks("http://10.0.0.12:8080", name="bad-cf")
        self.mgr.add_http_or_socks("http://10.0.0.13:8080", name="bad-muse")
        self.mgr.add_http_or_socks("http://10.0.0.14:8080", name="bad-geo")
        self.mgr.add_http_or_socks("http://10.0.0.15:8080", name="good-us")
        e_vn, e_cf, e_muse, e_geo, e_ok = self.mgr.entries

        # 1. Unsupported country (VN) auto-disables without even needing CF/muse
        vn_ip = MagicMock(status_code=200, content=b'{"ip":"14.1.1.1","country":"VN"}')
        vn_ip.json.return_value = {"ip": "14.1.1.1", "country": "VN"}
        with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_ip):
            r_vn = self.mgr.test_entry(e_vn["id"])
        self.assertFalse(r_vn["enabled"])
        self.assertFalse(r_vn["status"]["ok"])
        self.assertEqual(r_vn["status"]["quality_code"], "unsupported_region")
        self.assertTrue(r_vn["status"]["auto_disabled"])

        # 2. Cloudflare edge geo mismatch (ipinfo says US, CF says RU)
        us_ip = MagicMock(status_code=200, content=b'{"ip":"72.1.1.1","country":"US"}')
        us_ip.json.return_value = {"ip": "72.1.1.1", "country": "US"}
        ru_cf = MagicMock(status_code=200, text="loc=RU\n")
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, ru_cf]):
            r_cf = self.mgr.test_entry(e_cf["id"])
        self.assertFalse(r_cf["enabled"])
        self.assertEqual(r_cf["status"]["quality_code"], "geo_mismatch")

        # 3. muse.ai HTTP 403
        us_cf = MagicMock(status_code=200, text="loc=US\n")
        muse_403 = MagicMock(status_code=403, text="Forbidden")
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_403]):
            r_muse = self.mgr.test_entry(e_muse["id"])
        self.assertFalse(r_muse["enabled"])
        self.assertEqual(r_muse["status"]["quality_code"], "muse_blocked")

        # 4. Meta /access reports isGeoGated: true
        muse_200 = MagicMock(status_code=200, text="ok")
        access_gated = MagicMock(status_code=200, text='{"isGeoGated":true}')
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200, access_gated]):
            r_geo = self.mgr.test_entry(e_geo["id"], access_probe_cookies={"hatch_sess": "probe"})
        self.assertFalse(r_geo["enabled"])
        self.assertEqual(r_geo["status"]["quality_code"], "muse_geo_blocked")
        self.assertFalse(r_geo["status"]["muse_geo_ok"])

        # 5. Clean US passes all checks and is the only candidate pick_proxy returns
        access_ok = MagicMock(status_code=307, headers={"Location": "https://muse.ai/access/verification"})
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200, access_ok]):
            r_ok = self.mgr.test_entry(e_ok["id"], access_probe_cookies={"hatch_sess": "probe"})
        self.assertTrue(r_ok["enabled"])
        self.assertTrue(r_ok["status"]["ok"])
        self.assertTrue(r_ok["status"]["muse_geo_ok"])

        picked = self.mgr.pick_proxy([], allow_sharing=True)
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], e_ok["id"])
        # Excluding the only clean proxy must return None (never fall back to bad proxies)
        self.assertIsNone(self.mgr.pick_proxy([], allow_sharing=True, exclude_servers={e_ok["server"]}))

        # 6. Unknown country (e.g. ipinfo 429 -> geojs without country + CF trace failed) warns without hard-disabling
        self.mgr.add_http_or_socks("http://10.0.0.16:8080", name="unknown-cc")
        e_unk = self.mgr.entries[-1]
        ip_429 = MagicMock(status_code=429, content=b"rate limited")
        ipify_ok = MagicMock(status_code=200, content=b'{"ip":"198.51.100.77"}')
        ipify_ok.json.return_value = {"ip": "198.51.100.77"}
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[ip_429, ipify_ok, TimeoutError("cf down")]):
            r_unk = self.mgr.test_entry(e_unk["id"])
        self.assertTrue(r_unk["enabled"])
        self.assertFalse(r_unk["status"]["ok"])
        self.assertFalse(r_unk["status"]["auto_disabled"])
        self.assertEqual(r_unk["status"]["quality_code"], "country_unknown")
        self.assertIsNone(self.mgr.pick_proxy([], allow_sharing=True, exclude_servers={e_ok["server"]}))

        # 7. Pure IPv6 proxy (ipinfo.io fails over IPv4, v6.ipinfo.io succeeds) and dual-stack IPv6 exit detection
        self.mgr.add_http_or_socks("http://10.0.0.18:8080", name="pure-ipv6-us")
        e_v6 = self.mgr.entries[-1]
        v6_ipinfo = MagicMock(status_code=200, content=b'{"ip":"2600:3c00::1234","country":"US"}')
        v6_ipinfo.json.return_value = {"ip": "2600:3c00::1234", "country": "US"}
        v6_cf = MagicMock(status_code=200, text="ip=2600:3c00::1234\nloc=US\n")
        with patch(
            "muse2api.proxy_pool.requests.Session.get",
            side_effect=[requests.exceptions.ProxyError("502 no AAAA for ipinfo.io"), v6_ipinfo, v6_cf, muse_200],
        ):
            r_v6 = self.mgr.test_entry(e_v6["id"])
        self.assertTrue(r_v6["enabled"])
        self.assertTrue(r_v6["status"]["ok"])
        self.assertEqual(r_v6["status"]["exit_ip"], "2600:3c00::1234")

        self.mgr.add_http_or_socks("http://10.0.0.19:8080", name="dual-stack-ipv6")
        e_ds = self.mgr.entries[-1]
        ds_cf = MagicMock(status_code=200, text="ip=2600:3c00::abcd\nloc=US\n")
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, ds_cf, muse_200]):
            r_ds = self.mgr.test_entry(e_ds["id"])
        self.assertTrue(r_ds["status"]["ok"])
        self.assertEqual(r_ds["status"]["exit_ip"], "2600:3c00::abcd")

    def test_entry_probe_does_not_overwrite_concurrent_mark_bad(self):
        e = self.mgr.add_http_or_socks("http://10.0.0.17:8080", name="race-node")
        us_ip = MagicMock(status_code=200, content=b'{"ip":"72.1.1.2","country":"US"}')
        us_ip.json.return_value = {"ip": "72.1.1.2", "country": "US"}
        us_cf = MagicMock(status_code=200, text="loc=US\n")
        muse_200 = MagicMock(status_code=200, text="ok")

        def _probe_with_concurrent_quarantine(*args, **kwargs):
            # Simulate a 2nd-strike mark_bad disabling this proxy while our probe is in flight.
            self.mgr.mark_bad(e["id"], "Proxy IP blocked by Muse region check", disable=True)
            return {"ok": True, "reachable": True, "quality_ok": True, "country": "US", "error": ""}

        with patch.object(self.mgr, "_probe_proxy", side_effect=_probe_with_concurrent_quarantine):
            res = self.mgr.test_entry(e["id"])

        self.assertFalse(res["enabled"])
        self.assertFalse(res["status"]["ok"])
        self.assertEqual(res["status"]["quality_code"], "muse_geo_blocked")

    def test_http_proxy_retries_transient_failures_and_preserves_ipv4_error(self):
        us_ip = MagicMock(status_code=200, content=b'{"ip":"72.1.1.3","country":"US"}')
        us_ip.json.return_value = {"ip": "72.1.1.3", "country": "US"}
        us_cf = MagicMock(status_code=200, text="loc=US\n")
        muse_200 = MagicMock(status_code=200, text="ok")

        # 1a. ipinfo.io ReadTimeout immediately falls back to geojs.io and passes on attempt 1
        e_geojs = self.mgr.add_http_or_socks("http://10.0.0.20:8080", name="timeout-geojs-fallback")
        with (
            patch(
                "muse2api.proxy_pool.requests.Session.get",
                side_effect=[requests.exceptions.ReadTimeout("ipinfo timeout"), us_ip, us_cf, muse_200],
            ) as get_mock,
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
        ):
            r_geojs = self.mgr.test_entry(e_geojs["id"])
        self.assertTrue(r_geojs["enabled"])
        self.assertTrue(r_geojs["status"]["ok"])
        self.assertIn("geojs.io", get_mock.call_args_list[1].args[0])
        sleep_mock.assert_not_called()

        # 1b. Transient ReadTimeout on both ipinfo and geojs recovers on retry without auto-disabling
        e_blip = self.mgr.add_http_or_socks("http://10.0.0.21:8080", name="blip-http")
        with (
            patch(
                "muse2api.proxy_pool.requests.Session.get",
                side_effect=[
                    requests.exceptions.ReadTimeout("ipinfo timeout"),
                    requests.exceptions.ReadTimeout("geojs timeout"),
                    us_ip,
                    us_cf,
                    muse_200,
                ],
            ),
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
        ):
            r_blip = self.mgr.test_entry(e_blip["id"])
        self.assertTrue(r_blip["enabled"])
        self.assertTrue(r_blip["status"]["ok"])
        sleep_mock.assert_called_once_with(1.0)

        # 2. Transient muse.ai network error recovers on retry
        e_muse = self.mgr.add_http_or_socks("http://10.0.0.22:8080", name="blip-muse")
        with (
            patch(
                "muse2api.proxy_pool.requests.Session.get",
                side_effect=[us_ip, us_cf, requests.exceptions.ConnectionError("reset"), us_ip, us_cf, muse_200],
            ),
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
        ):
            r_muse = self.mgr.test_entry(e_muse["id"])
        self.assertTrue(r_muse["enabled"])
        self.assertTrue(r_muse["status"]["ok"])
        sleep_mock.assert_called_once_with(1.0)

        # 3. Persistent transient IPv4 error retries twice, preserves ipinfo.io error, and warns without hard-disabling
        e_dead = self.mgr.add_http_or_socks("http://10.0.0.23:8080", name="dead-ipv4")
        v4_err = requests.exceptions.ProxyError("HTTPSConnectionPool(host='ipinfo.io', port=443): tunnel dropped")
        v6_err = requests.exceptions.ProxyError("HTTPSConnectionPool(host='v6.ipinfo.io', port=443): 502 Bad Gateway")
        with (
            patch(
                "muse2api.proxy_pool.requests.Session.get",
                side_effect=[v4_err, v6_err, v4_err, v6_err, v4_err, v6_err],
            ),
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
        ):
            r_dead = self.mgr.test_entry(e_dead["id"])
        self.assertTrue(r_dead["enabled"])
        self.assertFalse(r_dead["status"]["ok"])
        self.assertFalse(r_dead["status"]["auto_disabled"])
        self.assertIn("ipinfo.io", r_dead["status"]["error"])
        self.assertNotIn("v6.ipinfo.io", r_dead["status"]["error"])
        self.assertEqual(sleep_mock.call_count, 2)

        # 4. Proxy 407 auth error fails immediately with zero retries and auto-disables
        e_407 = self.mgr.add_http_or_socks("http://10.0.0.24:8080", name="bad-auth")
        with (
            patch(
                "muse2api.proxy_pool.requests.Session.get",
                side_effect=[requests.exceptions.ProxyError("407 Proxy Authentication Required")],
            ) as get_mock,
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
        ):
            r_407 = self.mgr.test_entry(e_407["id"])
        self.assertFalse(r_407["enabled"])
        self.assertTrue(r_407["status"]["auto_disabled"])
        self.assertEqual(get_mock.call_count, 1)
        sleep_mock.assert_not_called()

        # 5. Temporary muse.ai HTTP 503 overload warns without hard-disabling the proxy
        e_503 = self.mgr.add_http_or_socks("http://10.0.0.25:8080", name="muse-503")
        muse_503 = MagicMock(status_code=503, text="Service Unavailable")
        with (
            patch(
                "muse2api.proxy_pool.requests.Session.get",
                side_effect=[us_ip, us_cf, muse_503, us_ip, us_cf, muse_503, us_ip, us_cf, muse_503],
            ),
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
        ):
            r_503 = self.mgr.test_entry(e_503["id"])
        self.assertTrue(r_503["enabled"])
        self.assertFalse(r_503["status"]["ok"])
        self.assertFalse(r_503["status"]["auto_disabled"])
        self.assertEqual(sleep_mock.call_count, 2)

    def test_recover_auto_disabled_respects_eligibility_backoff_and_wireguard_cleanup(self):
        base_now = 1_800_000_000
        # 1. Transient HTTP proxy (e.g. Hetzner VPN) auto-disabled 5 min ago -> eligible
        e_http = self.mgr.add_http_or_socks("http://10.0.0.31:10001", name="ss-us-recover")
        e_http["enabled"] = False
        e_http["status"] = {
            "ok": False,
            "reachable": False,
            "quality_ok": False,
            "quality_code": "unreachable",
            "checked_at": base_now - 300,
            "error": "ProxyError: tunnel timeout",
            "auto_disabled": True,
        }
        # 2. Manually disabled HTTP proxy -> must never be probed
        e_manual = self.mgr.add_http_or_socks("http://10.0.0.32:10002", name="ss-manual-off")
        e_manual["enabled"] = False
        e_manual["status"] = {}
        # 3. Geo-blocked proxy via mark_bad (no reachable key) -> must never be probed
        e_geo = self.mgr.add_http_or_socks("http://10.0.0.33:10003", name="ss-geo-blocked")
        self.mgr.mark_bad(e_geo["id"], "Proxy IP blocked by Muse region check", quality_code="muse_geo_blocked", disable=True)
        e_geo["status"]["checked_at"] = base_now - 90000
        # 4. Auth 407 proxy -> must never be probed
        e_407 = self.mgr.add_http_or_socks("http://10.0.0.34:10004", name="ss-407")
        e_407["enabled"] = False
        e_407["status"] = {
            "ok": False,
            "reachable": False,
            "quality_ok": False,
            "quality_code": "unreachable",
            "checked_at": base_now - 90000,
            "error": "ProxyError: 407 Proxy Authentication Required",
            "auto_disabled": True,
        }
        # 5. WireGuard proxy auto-disabled 5 min ago -> probed, stays down on 1st attempt, recovers on 2nd after backoff
        with patch.object(self.mgr, "start_entry"):
            e_wg = self.mgr.add_wireguard(_sample_wg_conf(_make_key(77)), name="us-wg-recover")
        e_wg["enabled"] = False
        e_wg["status"] = {
            "ok": False,
            "reachable": False,
            "quality_ok": False,
            "quality_code": "unreachable",
            "checked_at": base_now - 300,
            "error": "ProxyError: connect failed",
            "auto_disabled": True,
        }

        probed_servers = []

        def _fake_probe(cfg, **kwargs):
            srv = cfg["server"]
            probed_servers.append(srv)
            if srv == e_http["server"]:
                return {
                    "ok": True,
                    "reachable": True,
                    "quality_ok": True,
                    "quality_code": "ok",
                    "exit_ip": "151.240.254.99",
                    "country": "US",
                    "cf_country": "US",
                    "latency_ms": 420,
                    "checked_at": base_now,
                    "error": "",
                    "auto_disabled": False,
                }
            return {
                "ok": False,
                "reachable": False,
                "quality_ok": False,
                "quality_code": "unreachable",
                "latency_ms": 10000,
                "checked_at": base_now,
                "error": "ProxyError: still down",
                "auto_disabled": False,
            }

        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now),
            patch("muse2api.proxy_pool.time.sleep") as sleep_mock,
            patch.object(self.mgr, "_sync_wiremux") as sync_mock,
            patch.object(self.mgr, "_probe_proxy", side_effect=_fake_probe),
        ):
            rec1 = self.mgr.recover_auto_disabled()

        # Only e_http and e_wg are probed; manual/geo/407 are skipped.
        self.assertEqual(set(probed_servers), {e_http["server"], e_wg["server"]})
        self.assertEqual([e["id"] for e in rec1], [e_http["id"]])
        self.assertTrue(e_http["enabled"])
        self.assertFalse(e_http["status"]["auto_disabled"])
        self.assertFalse(e_wg["enabled"])
        self.assertTrue(e_wg["status"]["auto_disabled"])
        self.assertEqual(e_wg["status"]["recovery_attempts"], 1)
        self.assertEqual(self.mgr._probing_wg_ids, set())
        sleep_mock.assert_called_once_with(self.mgr._WG_HANDSHAKE_WAIT_SEC)
        # WireMux started for probe AND cleaned up afterward since e_wg failed.
        self.assertEqual(sync_mock.call_count, 2)

        # Too soon (only 5 min later, backoff for attempt 1 is 10 min) -> skipped
        probed_servers.clear()
        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now + 300),
            patch.object(self.mgr, "_sync_wiremux") as sync_mock2,
            patch.object(self.mgr, "_probe_proxy", side_effect=_fake_probe),
        ):
            rec2 = self.mgr.recover_auto_disabled()
        self.assertEqual(rec2, [])
        self.assertEqual(probed_servers, [])
        sync_mock2.assert_not_called()

        # After 10 min -> e_wg probed again and recovers; wiremux does not tear it down
        ok_wg = {
            "ok": True,
            "reachable": True,
            "quality_ok": True,
            "quality_code": "ok",
            "exit_ip": "72.14.148.28",
            "country": "US",
            "cf_country": "US",
            "latency_ms": 880,
            "checked_at": base_now + 660,
            "error": "",
            "auto_disabled": False,
        }
        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now + 660),
            patch("muse2api.proxy_pool.time.sleep"),
            patch.object(self.mgr, "_sync_wiremux") as sync_mock3,
            patch.object(self.mgr, "_probe_proxy", return_value=ok_wg),
        ):
            rec3 = self.mgr.recover_auto_disabled()
        self.assertEqual([e["id"] for e in rec3], [e_wg["id"]])
        self.assertTrue(e_wg["enabled"])
        self.assertFalse(e_wg["status"]["auto_disabled"])
        self.assertEqual(self.mgr._probing_wg_ids, set())
        self.assertEqual(sync_mock3.call_count, 1)

    def test_geojs_fallback_and_geo_unknown_recovery_plus_manual_disable_ack(self):
        # 1. When ipinfo returns 429, fallback endpoint provides country and keeps proxy healthy even if CF trace fails
        e_rate = self.mgr.add_http_or_socks("http://10.0.0.41:10001", name="ss-rate-limit")
        ip_429 = MagicMock(status_code=429, content=b"rate limited")
        geojs_us = MagicMock(status_code=200, content=b'{"ip":"149.40.50.217","country":"US"}')
        geojs_us.json.return_value = {"ip": "149.40.50.217", "country": "US"}
        muse_200 = MagicMock(status_code=200, text="ok")
        with patch(
            "muse2api.proxy_pool.requests.Session.get",
            side_effect=[ip_429, geojs_us, TimeoutError("cf slow"), muse_200],
        ) as get_mock:
            res = self.mgr.test_entry(e_rate["id"])
        self.assertTrue(res["enabled"])
        self.assertTrue(res["status"]["ok"])
        self.assertEqual(res["status"]["country"], "US")
        self.assertIn("geojs.io", get_mock.call_args_list[1].args[0])

        # 2. Both country_unknown and unsupported_region recover on standard 5m sweep and back off on continued failure
        base_now = 1_800_000_000
        e_unk = self.mgr.add_http_or_socks("http://10.0.0.42:10002", name="ss-unk")
        e_unk["enabled"] = False
        e_unk["status"] = {
            "ok": False,
            "reachable": True,
            "quality_ok": False,
            "quality_code": "country_unknown",
            "checked_at": base_now - 300,
            "error": "Could not determine proxy country",
            "auto_disabled": True,
        }
        e_rot = self.mgr.add_http_or_socks("http://10.0.0.43:10003", name="ss-rot")
        e_rot["enabled"] = False
        e_rot["status"] = {
            "ok": False,
            "reachable": True,
            "quality_ok": False,
            "quality_code": "unsupported_region",
            "checked_at": base_now - 300,
            "error": "Unsupported country (SE) for Muse",
            "auto_disabled": True,
        }
        ok_status = {
            "ok": True,
            "reachable": True,
            "quality_ok": True,
            "quality_code": "ok",
            "exit_ip": "86.38.100.19",
            "country": "AU",
            "cf_country": "AU",
            "latency_ms": 900,
            "checked_at": base_now,
            "error": "",
            "auto_disabled": False,
        }
        still_bad = {
            "ok": False,
            "reachable": True,
            "quality_ok": False,
            "quality_code": "unsupported_region",
            "exit_ip": "94.154.124.84",
            "country": "SE",
            "checked_at": base_now,
            "error": "Unsupported country (SE) for Muse",
            "auto_disabled": False,
        }

        def _probe_mixed(cfg, **kwargs):
            return ok_status if cfg["server"] == e_unk["server"] else dict(still_bad)

        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now),
            patch.object(self.mgr, "_probe_proxy", side_effect=_probe_mixed),
        ):
            rec_fast = self.mgr.recover_auto_disabled()
        self.assertEqual([e["id"] for e in rec_fast], [e_unk["id"]])
        self.assertFalse(e_rot["enabled"])
        self.assertEqual(e_rot["status"]["recovery_attempts"], 1)

        # Too soon at +5m (attempt 1 backs off to 10m), then recovers at +11m
        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now + 300),
            patch.object(self.mgr, "_probe_proxy", return_value=ok_status) as skip_mock,
        ):
            self.assertEqual(self.mgr.recover_auto_disabled(), [])
        skip_mock.assert_not_called()

        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now + 660),
            patch.object(self.mgr, "_probe_proxy", return_value=ok_status),
        ):
            rec_rot = self.mgr.recover_auto_disabled()
        self.assertEqual([e["id"] for e in rec_rot], [e_rot["id"]])
        self.assertTrue(e_rot["enabled"])

        # 3. Manual disable clears auto_disabled so parked proxies stay off and do not auto-recover
        e_park = self.mgr.add_http_or_socks("http://10.0.0.44:10004", name="ss-park")
        e_park["enabled"] = False
        e_park["status"] = {
            "ok": False,
            "reachable": False,
            "quality_ok": False,
            "quality_code": "unreachable",
            "checked_at": base_now - 3600,
            "error": "ReadTimeout",
            "auto_disabled": True,
        }
        self.mgr.update_entry(e_park["id"], enabled=False)
        self.assertFalse(e_park["status"]["auto_disabled"])
        with (
            patch("muse2api.proxy_pool.time.time", return_value=base_now),
            patch.object(self.mgr, "_probe_proxy", return_value=ok_status) as probe_mock,
        ):
            self.assertEqual(self.mgr.recover_auto_disabled(), [])
        probe_mock.assert_not_called()

    def test_scheduler_ranks_by_load_and_latency_and_strips_legacy_scores(self):
        # 1. With equal account load, pick_proxy chooses lowest latency
        e_fast = self.mgr.add_http_or_socks("http://10.0.0.51:10001", name="ss-fast")
        e_slow = self.mgr.add_http_or_socks("http://10.0.0.52:10002", name="ss-slow")
        e_fast["status"] = {
            "ok": True,
            "quality_ok": True,
            "latency_ms": 900,
            "country": "US",
            "cf_country": "US",
        }
        e_slow["status"] = {
            "ok": True,
            "quality_ok": True,
            "latency_ms": 1400,
            "country": "US",
            "cf_country": "US",
        }
        picked = self.mgr.pick_proxy([], allow_sharing=True)
        self.assertEqual(picked["id"], e_fast["id"])

        # 2. Fewer assigned accounts beats lower latency when sharing
        accounts = [{"id": "acc-1", "proxy": {"server": e_fast["server"]}}]
        picked_balanced = self.mgr.pick_proxy(accounts, allow_sharing=True)
        self.assertEqual(picked_balanced["id"], e_slow["id"])

        # 3. public_entry strips legacy score fields and _summarize_proxy_tests omits score metrics
        legacy = self.mgr.add_http_or_socks("http://10.0.0.53:10003", name="ss-legacy")
        legacy["status"] = {
            "ok": True,
            "latency_ms": 1200,
            "country": "US",
            "cf_country": "US",
            "quality_score": 92,
            "quality_grade": "A",
            "recent_fails": 1,
        }
        pub = self.mgr.public_entry(legacy, [])
        self.assertNotIn("quality_score", pub["status"])
        self.assertNotIn("quality_grade", pub["status"])
        self.assertNotIn("recent_fails", pub["status"])

        summary = app._summarize_proxy_tests([e_fast, legacy])
        self.assertNotIn("avg_score", summary)
        self.assertNotIn("grade_counts", summary)
        self.assertEqual(summary["ok_count"], 2)


class ProxyPoolRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = PatchClient(app.app, {"Authorization": "Bearer proxy-pool-test-key"})
        self._orig_entries = list(app.proxy_pool.entries)
        self._orig_accounts = list(app.store.accounts)
        self._orig_max_per_proxy = app.proxy_pool.max_accounts_per_proxy
        self._orig_sweep_interval = app.proxy_pool.sweep_interval_minutes
        self._orig_auto_switch = app.proxy_pool.auto_switch_proxy
        app.proxy_pool.entries = []
        app.store.accounts = [
            {
                "id": "acc_1",
                "label": "muse-1",
                "enabled": True,
                "cookies": {"hatch_sess": "s1"},
                "proxy": {},
                "proxy_status": {},
            }
        ]

    def tearDown(self):
        app.proxy_pool.stop_all()
        app.proxy_pool.entries = self._orig_entries
        app.proxy_pool.set_max_accounts_per_proxy(self._orig_max_per_proxy)
        app.proxy_pool.set_sweep_interval_minutes(self._orig_sweep_interval)
        app.proxy_pool.set_auto_switch_proxy(self._orig_auto_switch)
        app.store.accounts = self._orig_accounts

    def test_full_http_and_wireguard_routes(self):
        async def _run():
            r = await self.client.get("/admin/proxies")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["proxies"], [])

            # Add HTTP proxy
            r_add = await self.client.post(
                "/admin/proxies",
                json_data={"name": "jp-http", "server": "http://u1:p1@198.51.100.10:3128", "verify": False},
            )
            self.assertEqual(r_add.status_code, 200)
            px = r_add.json()["proxy"]
            self.assertEqual(px["kind"], "http")
            self.assertTrue(px["has_password"])
            self.assertNotIn("p1", json.dumps(px))

            # Add WireGuard (mock start_entry)
            with patch.object(app.proxy_pool, "start_entry"):
                r_wg = await self.client.post(
                    "/admin/proxies/wireguard",
                    json_data={
                        "items": [{"name": "wg-us-1", "config": _sample_wg_conf(_make_key(42))}],
                        "verify": False,
                    },
                )
            self.assertEqual(r_wg.status_code, 200)
            self.assertEqual(r_wg.json()["added_count"], 1)
            wg_px = r_wg.json()["added"][0]
            self.assertEqual(wg_px["kind"], "wireguard")

            # Bind account via proxy_pool_id
            r_bind = await self.client.patch(
                "/admin/accounts/acc_1",
                json_data={"proxy_pool_id": wg_px["id"]},
            )
            self.assertEqual(r_bind.status_code, 200)
            self.assertEqual(app.store.accounts[0]["proxy"]["server"], wg_px["server"])

            # Delete bound proxy returns 409 unless force=true
            r_del_409 = await self.client.delete(f"/admin/proxies/{wg_px['id']}")
            self.assertEqual(r_del_409.status_code, 409)

            # With jp-http still available in pool, force-delete migrates acc_1 onto jp-http instead of leaking direct IP.
            r_del_force = await self.client.delete(f"/admin/proxies/{wg_px['id']}?force=true")
            self.assertEqual(r_del_force.status_code, 200)
            self.assertEqual(r_del_force.json()["migrated_count"], 1)
            self.assertEqual(r_del_force.json()["disabled_count"], 0)
            self.assertEqual(r_del_force.json()["unbound_count"], 0)
            self.assertEqual(app.store.accounts[0]["proxy"]["server"], px["server"])
            self.assertTrue(app.store.accounts[0]["enabled"])

            # Deleting with migrate_accounts=false (or no fallback left) unbinds AND disables the active account.
            r_del_last = await self.client.delete(f"/admin/proxies/{px['id']}?force=true")
            self.assertEqual(r_del_last.status_code, 200)
            self.assertEqual(r_del_last.json()["migrated_count"], 0)
            self.assertEqual(r_del_last.json()["disabled_count"], 1)
            self.assertEqual(r_del_last.json()["unbound_count"], 1)
            self.assertEqual(app.store.accounts[0]["proxy"], {})
            self.assertFalse(app.store.accounts[0]["enabled"])

            # Re-add jp-http and re-enable acc_1 for remaining assertions below.
            r_readd = await self.client.post(
                "/admin/proxies",
                json_data={"name": "jp-http", "server": "http://u1:p1@198.51.100.10:3128", "verify": False},
            )
            self.assertEqual(r_readd.status_code, 200)
            px = r_readd.json()["proxy"]
            app.store.update_account("acc_1", enabled=True)

            # Test single & test-all & auto-assign
            mock_resp = MagicMock(status_code=200, content=b'{"ip":"203.0.113.5","country":"JP","city":"Tokyo"}')
            mock_resp.json.return_value = {"ip": "203.0.113.5", "country": "JP", "city": "Tokyo"}
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=mock_resp):
                r_test = await self.client.post(f"/admin/proxies/{px['id']}/test")
                self.assertEqual(r_test.status_code, 200)
                self.assertTrue(r_test.json()["ok"])
                self.assertEqual(r_test.json()["proxy"]["status"]["exit_ip"], "203.0.113.5")

                r_all = await self.client.post("/admin/proxies/test-all")
                self.assertEqual(r_all.status_code, 200)
                self.assertEqual(r_all.json()["ok_count"], 1)

            r_rename = await self.client.patch(
                f"/admin/proxies/{px['id']}",
                json_data={"name": "jp-renamed", "enabled": True},
            )
            self.assertEqual(r_rename.status_code, 200)
            self.assertEqual(r_rename.json()["proxy"]["name"], "jp-renamed")

            r_assign = await self.client.post("/admin/proxies/auto-assign", json_data={})
            self.assertEqual(r_assign.status_code, 200)
            self.assertEqual(r_assign.json()["assigned_count"], 1)
            self.assertEqual(app.store.accounts[0]["proxy"]["server"], "http://198.51.100.10:3128")

        asyncio.run(_run())

    def test_bad_proxy_quarantines_migrates_or_disables_and_blocks_binding(self):
        async def _run():
            # Add two proxies: bad-proxy (bound to acc_1) and good-proxy (healthy US fallback)
            r1 = await self.client.post(
                "/admin/proxies",
                json_data={"name": "bad-node", "server": "http://198.51.100.21:3128", "verify": False},
            )
            r2 = await self.client.post(
                "/admin/proxies",
                json_data={"name": "good-node", "server": "http://198.51.100.22:3128", "verify": False},
            )
            bad_px = r1.json()["proxy"]
            good_px = r2.json()["proxy"]
            app.proxy_pool.get_entry(good_px["id"])["status"] = {
                "ok": True,
                "quality_ok": True,
                "country": "US",
                "latency_ms": 50,
            }
            app.store.accounts[0]["proxy"] = {"server": bad_px["server"]}

            # Test bad_px -> VN country -> auto-disabled & acc_1 migrated to good_px
            vn_resp = MagicMock(status_code=200, content=b'{"ip":"14.1.2.3","country":"VN"}')
            vn_resp.json.return_value = {"ip": "14.1.2.3", "country": "VN"}
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                rt = await self.client.post(f"/admin/proxies/{bad_px['id']}/test")
            self.assertEqual(rt.status_code, 200)
            body = rt.json()
            self.assertFalse(body["ok"])
            self.assertFalse(body["proxy"]["enabled"])
            self.assertEqual(len(body["migrated_accounts"]), 1)
            self.assertEqual(app.store.accounts[0]["proxy"]["server"], good_px["server"])

            # Binding an account to the auto-disabled bad proxy must return 400 (via pool ID or raw server URL)
            r_bad_bind = await self.client.patch(
                "/admin/accounts/acc_1",
                json_data={"proxy_pool_id": bad_px["id"]},
            )
            self.assertEqual(r_bad_bind.status_code, 400)
            self.assertIn("IP quality", r_bad_bind.json()["detail"])

            r_bad_raw = await self.client.patch(
                "/admin/accounts/acc_1",
                json_data={"proxy": {"server": bad_px["server"]}},
            )
            self.assertEqual(r_bad_raw.status_code, 400)
            self.assertIn("IP quality", r_bad_raw.json()["detail"])

            # Re-enabling bad_px via PATCH triggers automatic IP re-test and re-disables if still VN
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                r_re = await self.client.patch(
                    f"/admin/proxies/{bad_px['id']}",
                    json_data={"enabled": True},
                )
            self.assertEqual(r_re.status_code, 200)
            self.assertFalse(r_re.json()["proxy"]["enabled"])
            self.assertEqual(r_re.json()["auto_disabled_count"], 1)

            # Now fail the last healthy proxy too -> no fallback -> acc_1 disabled instead of direct IP leak
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                rt2 = await self.client.post(f"/admin/proxies/{good_px['id']}/test")
            self.assertEqual(rt2.status_code, 200)
            body2 = rt2.json()
            self.assertEqual(len(body2["disabled_accounts"]), 1)
            self.assertFalse(app.store.accounts[0]["enabled"])
            self.assertEqual(app.store.accounts[0]["proxy"]["server"], good_px["server"])

        asyncio.run(_run())

    def test_transient_timeout_keeps_proxy_and_bound_accounts_enabled_across_sweep(self):
        async def _run():
            r1 = await self.client.post(
                "/admin/proxies",
                json_data={"name": "flaky-node", "server": "http://198.51.100.29:3128", "verify": False},
            )
            px = r1.json()["proxy"]
            app.proxy_pool.get_entry(px["id"])["status"] = {
                "ok": True,
                "quality_ok": True,
                "country": "US",
                "latency_ms": 50,
            }
            app.store.accounts[0]["proxy"] = {"server": px["server"]}
            app.store.accounts[0]["enabled"] = True

            with (
                patch(
                    "muse2api.proxy_pool.requests.Session.get",
                    side_effect=requests.exceptions.ReadTimeout("ipinfo timeout"),
                ),
                patch("muse2api.proxy_pool.time.sleep"),
            ):
                rt = await self.client.post(f"/admin/proxies/{px['id']}/test")
                self.assertEqual(rt.status_code, 200)
                body = rt.json()
                self.assertFalse(body["ok"])
                self.assertFalse(body["auto_disabled"])
                self.assertTrue(body["proxy"]["enabled"])
                self.assertEqual(body["migrated_accounts"], [])
                self.assertEqual(body["disabled_accounts"], [])

                # Background sweep & reconcile must NOT kick the bound account off a transiently-warning proxy
                app._sweep_proxies_sync()

            self.assertTrue(app.proxy_pool.get_entry(px["id"])["enabled"])
            self.assertTrue(app.store.accounts[0]["enabled"])
            self.assertEqual(app.store.accounts[0]["proxy"]["server"], px["server"])

        asyncio.run(_run())

    def test_add_proxy_verifies_ip_quality_and_auto_disables_bad_on_import(self):
        async def _run():
            vn_resp = MagicMock(status_code=200, content=b'{"ip":"14.1.2.3","country":"VN"}')
            vn_resp.json.return_value = {"ip": "14.1.2.3", "country": "VN"}
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                r_bad = await self.client.post(
                    "/admin/proxies",
                    json_data={"name": "bad-on-add", "server": "http://198.51.100.40:3128"},
                )
            self.assertEqual(r_bad.status_code, 200)
            b = r_bad.json()
            self.assertEqual(b["tested_count"], 1)
            self.assertEqual(b["ok_count"], 0)
            self.assertEqual(b["auto_disabled_count"], 1)
            self.assertFalse(b["proxy"]["enabled"])
            self.assertTrue(b["proxy"]["status"]["auto_disabled"])

            us_ip = MagicMock(status_code=200, content=b'{"ip":"72.14.148.28","country":"US"}')
            us_ip.json.return_value = {"ip": "72.14.148.28", "country": "US"}
            us_cf = MagicMock(status_code=200, text="loc=US\n")
            muse_200 = MagicMock(status_code=200, text="ok")
            with (
                patch.object(app.proxy_pool, "start_entry"),
                patch.object(app.proxy_pool, "is_running", return_value=True),
                patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200]),
            ):
                r_wg = await self.client.post(
                    "/admin/proxies/wireguard",
                    json_data={"items": [{"name": "wg-good", "config": _sample_wg_conf(_make_key(55))}]},
                )
            self.assertEqual(r_wg.status_code, 200)
            w = r_wg.json()
            self.assertEqual(w["tested_count"], 1)
            self.assertEqual(w["ok_count"], 1)
            self.assertEqual(w["auto_disabled_count"], 0)
            self.assertTrue(w["added"][0]["enabled"])
            self.assertTrue(w["added"][0]["status"]["ok"])

        asyncio.run(_run())

    def test_reconcile_all_disabled_proxies_rescues_previously_busy_account_and_probe_cookie_skips_active_vm(self):
        # Active disabled account WITH hatch_vml must NEVER be picked as /access probe cookie;
        # only a VM-less disabled account (no hatch_vml) qualifies.
        app.store.accounts = [
            {
                "id": "acc_paused_active",
                "label": "paused-active",
                "enabled": False,
                "cookies": {"hatch_sess": "active-secret", "hatch_vml": "live-vm"},
                "proxy": {},
            },
            {
                "id": "acc_unactivated",
                "label": "unactivated",
                "enabled": False,
                "cookies": {"hatch_sess": "probe-only"},
                "proxy": {},
            },
            {
                "id": "acc_busy",
                "label": "busy-1",
                "enabled": True,
                "cookies": {"hatch_sess": "s3", "hatch_vml": "v3"},
                "proxy": {"server": "http://198.51.100.50:3128"},
            },
        ]
        probe = app._pick_access_probe_cookies()
        self.assertEqual(probe, {"hatch_sess": "probe-only"})

        # Quarantine bad proxy while acc_busy is busy -> skipped, then rescued once idle via _reconcile_all_disabled_proxies
        app.proxy_pool.entries = [
            {
                "id": "px_dead",
                "name": "dead-1",
                "kind": "http",
                "server": "http://198.51.100.50:3128",
                "enabled": False,
                "status": {"ok": False, "quality_ok": False, "auto_disabled": True},
            },
            {
                "id": "px_clean",
                "name": "clean-1",
                "kind": "http",
                "server": "http://198.51.100.51:3128",
                "enabled": True,
                "status": {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 40},
            },
        ]
        app.ACCOUNT_POOL.busy_accounts.add("acc_busy")
        try:
            r1 = app._reconcile_disabled_proxies(["px_dead"])
            self.assertEqual(r1["skipped_busy"], ["acc_busy"])
            self.assertEqual(app.store.get_account("acc_busy")["proxy"]["server"], "http://198.51.100.50:3128")
        finally:
            app.ACCOUNT_POOL.busy_accounts.discard("acc_busy")

        r2 = app._reconcile_all_disabled_proxies()
        self.assertEqual(len(r2["migrated_accounts"]), 1)
        self.assertEqual(app.store.get_account("acc_busy")["proxy"]["server"], "http://198.51.100.51:3128")

    def test_configurable_max_accounts_per_proxy_and_balanced_auto_assign(self):
        async def _run():
            # Reject invalid limits
            r_empty = await self.client.put("/admin/proxies/settings", json_data={})
            self.assertEqual(r_empty.status_code, 400)
            r_zero = await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 0})
            self.assertEqual(r_zero.status_code, 422)
            r_huge = await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 1001})
            self.assertEqual(r_huge.status_code, 422)
            r_sweep_bad = await self.client.put("/admin/proxies/settings", json_data={"sweep_interval_minutes": 0})
            self.assertEqual(r_sweep_bad.status_code, 422)
            r_sweep_huge = await self.client.put("/admin/proxies/settings", json_data={"sweep_interval_minutes": 1441})
            self.assertEqual(r_sweep_huge.status_code, 422)
            with self.assertRaises(ProxyPoolError):
                app.proxy_pool.set_max_accounts_per_proxy(True)
            with self.assertRaises(ProxyPoolError):
                app.proxy_pool.set_sweep_interval_minutes(True)

            # Set limit to 2 and sweep interval to 15 independently, verifying both persist across reload
            r_set = await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 2})
            self.assertEqual(r_set.status_code, 200)
            self.assertEqual(r_set.json()["max_accounts_per_proxy"], 2)
            r_sweep = await self.client.put("/admin/proxies/settings", json_data={"sweep_interval_minutes": 15})
            self.assertEqual(r_sweep.status_code, 200)
            self.assertEqual(r_sweep.json()["max_accounts_per_proxy"], 2)
            self.assertEqual(r_sweep.json()["sweep_interval_minutes"], 15)
            reloaded = ProxyPoolManager(app.CFG)
            self.assertEqual(reloaded.max_accounts_per_proxy, 2)
            self.assertEqual(reloaded.sweep_interval_minutes, 15)

            # 2 healthy proxies + 6 enabled accounts (1 busy) -> assigns 4 evenly (2 each), skips busy, leaves 2
            r1 = await self.client.post(
                "/admin/proxies",
                json_data={"name": "us-1", "server": "http://198.51.100.61:3128", "verify": False},
            )
            r2 = await self.client.post(
                "/admin/proxies",
                json_data={"name": "us-2", "server": "http://198.51.100.62:3128", "verify": False},
            )
            p1, p2 = r1.json()["proxy"], r2.json()["proxy"]
            app.proxy_pool.get_entry(p1["id"])["status"] = {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 30}
            app.proxy_pool.get_entry(p2["id"])["status"] = {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 60}

            app.store.accounts = [
                {"id": f"a{i}", "label": f"A{i}", "enabled": True, "cookies": {"hatch_sess": f"s{i}"}, "proxy": {}, "proxy_status": {}}
                for i in range(6)
            ]
            app.ACCOUNT_POOL.busy_accounts.add("a0")
            try:
                with patch.object(app.store, "_write_accounts_backup", wraps=app.store._write_accounts_backup) as mock_bk:
                    r_assign = await self.client.post("/admin/proxies/auto-assign", json_data={})
            finally:
                app.ACCOUNT_POOL.busy_accounts.discard("a0")

            self.assertEqual(r_assign.status_code, 200)
            self.assertEqual(mock_bk.call_count, 1)
            body = r_assign.json()
            self.assertEqual(body["assigned_count"], 4)
            self.assertEqual(body["remaining_unassigned"], 2)
            self.assertEqual(body["max_accounts_per_proxy"], 2)
            self.assertEqual(app.store.get_account("a0")["proxy"], {})
            c1 = sum(1 for a in app.store.accounts if (a.get("proxy") or {}).get("server") == p1["server"])
            c2 = sum(1 for a in app.store.accounts if (a.get("proxy") or {}).get("server") == p2["server"])
            self.assertEqual((c1, c2), (2, 2))

            # Manual bind to a full proxy (2/2) is rejected with 409
            r_full = await self.client.patch("/admin/accounts/a0", json_data={"proxy_pool_id": p1["id"]})
            self.assertEqual(r_full.status_code, 409)
            self.assertIn("2/2", json.dumps(r_full.json()))

            # Raising limit to 3 lets a0 bind and auto-assign fills the remaining unassigned account
            r_raise = await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 3})
            self.assertEqual(r_raise.status_code, 200)
            r_bind = await self.client.patch("/admin/accounts/a0", json_data={"proxy_pool_id": p1["id"]})
            self.assertEqual(r_bind.status_code, 200)
            r_assign2 = await self.client.post("/admin/proxies/auto-assign", json_data={})
            self.assertEqual(r_assign2.json()["assigned_count"], 1)
            self.assertEqual(r_assign2.json()["remaining_unassigned"], 0)

            # Lowering limit back to 1 preserves existing bindings and blocks further auto-assign
            r_lower = await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 1})
            self.assertEqual(r_lower.status_code, 200)
            bound_after = sum(1 for a in app.store.accounts if (a.get("proxy") or {}).get("server"))
            self.assertEqual(bound_after, 6)

            # AutoImportManager._resolve_proxy respects the dynamic limit
            from muse2api.auto_import import AutoImportManager, parse_import_lines
            cred = parse_import_lines("new@example.com|Pw1!")[0][0]
            _, _, _, err = AutoImportManager._resolve_proxy(cred, None, app.proxy_pool, app.store.accounts, "pool", True)
            self.assertIsNotNone(err)
            self.assertIn("max 1 accounts each", err)

        asyncio.run(_run())

    def test_wiremux_binds_loopback_outside_docker_and_multiplexes_in_one_process(self):
        from types import SimpleNamespace
        from muse2api.proxy_pool import ProxyPoolManager

        with tempfile.TemporaryDirectory(prefix="muse-wg-bind-") as td:
            cfg = SimpleNamespace(
                data_dir=td,
                proxies_file=os.path.join(td, "proxies.json"),
                wireguard_dir=os.path.join(td, "wireguard"),
                wiremux_bin="/bin/true",
                wg_port_start=18850,
                wg_port_end=18855,
            )
            mgr = ProxyPoolManager(cfg)
            wg_conf = (
                "[Interface]\nPrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n"
                "Address = 10.2.0.2/32\n[Peer]\nPublicKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=\n"
                "Endpoint = 198.51.100.1:51820\nAllowedIPs = 0.0.0.0/0\n"
            )
            fake_stdin = MagicMock()
            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            fake_proc.stdin = fake_stdin
            entry1 = {
                "id": "wg_bind_1",
                "name": "wg-bind-1",
                "kind": "wireguard",
                "local_port": 18850,
                "enabled": True,
            }
            entry2 = {
                "id": "wg_bind_2",
                "name": "wg-bind-2",
                "kind": "wireguard",
                "local_port": 18851,
                "enabled": True,
            }
            mgr.entries = [entry1]
            os.makedirs(cfg.wireguard_dir, exist_ok=True)
            Path(mgr._wg_file("wg_bind_1")).write_text(wg_conf, encoding="utf-8")
            Path(mgr._wg_file("wg_bind_2")).write_text(wg_conf, encoding="utf-8")
            orig_exists = os.path.exists

            def _not_docker(p):
                return False if str(p) == "/.dockerenv" else orig_exists(p)

            with (
                patch.dict(os.environ, {}, clear=False),
                patch.object(mgr, "wiremux_available", return_value=True),
                patch("os.path.exists", side_effect=_not_docker),
                patch("muse2api.proxy_pool.subprocess.Popen", return_value=fake_proc) as popen_mock,
                patch("muse2api.proxy_pool.socket.create_connection"),
            ):
                os.environ.pop("MUSE2API_WG_BIND_HOST", None)
                mgr.start_entry("wg_bind_1")
                self.assertEqual(popen_mock.call_count, 1)
                self.assertEqual(popen_mock.call_args.args[0][:2], ["/bin/true", "serve"])
                conf_text = Path(mgr._runtime_wiremux_conf()).read_text(encoding="utf-8")
                self.assertIn("listen_host 127.0.0.1", conf_text)
                self.assertIn("no_auth true", conf_text)
                self.assertIn("tunnel_dns true", conf_text)
                self.assertIn("watch_stdin true", conf_text)
                self.assertIn("listen_wg 18850 ", conf_text)

                # Adding a second tunnel hot-reloads the same single wiremux process via stdin.
                mgr.entries.append(entry2)
                mgr.start_entry("wg_bind_2")
                self.assertEqual(popen_mock.call_count, 1)
                fake_stdin.write.assert_any_call(b"reload\n")
                conf_text_both = Path(mgr._runtime_wiremux_conf()).read_text(encoding="utf-8")
                self.assertIn("listen_wg 18850 ", conf_text_both)
                self.assertIn("listen_wg 18851 ", conf_text_both)

                # Restarting one tunnel sends a targeted restart command without spawning a new process.
                mgr.restart_entry("wg_bind_2")
                self.assertEqual(popen_mock.call_count, 1)
                fake_stdin.write.assert_any_call(b"restart 18851\n")
                mgr.stop_all()

            mgr.entries = [entry1]
            with (
                patch.dict(os.environ, {"MUSE2API_WG_BIND_HOST": "0.0.0.0"}),
                patch.object(mgr, "wiremux_available", return_value=True),
                patch("os.path.exists", side_effect=_not_docker),
                patch("muse2api.proxy_pool.subprocess.Popen", return_value=fake_proc),
                patch("muse2api.proxy_pool.socket.create_connection"),
            ):
                mgr.start_entry("wg_bind_1")
            conf_text2 = Path(mgr._runtime_wiremux_conf()).read_text(encoding="utf-8")
            self.assertIn("listen_host 0.0.0.0", conf_text2)
            mgr.stop_all()

    def test_auto_restore_reattaches_and_reenables_on_recovery_add_and_limit_increase(self):
        async def _run():
            await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 4})

            p1 = (await self.client.post(
                "/admin/proxies",
                json_data={"name": "px-1", "server": "http://198.51.100.71:3128", "verify": False},
            )).json()["proxy"]
            p2 = (await self.client.post(
                "/admin/proxies",
                json_data={"name": "px-2", "server": "http://198.51.100.72:3128", "verify": False},
            )).json()["proxy"]
            for pid, ip in ((p1["id"], "72.14.148.71"), (p2["id"], "72.14.148.72")):
                app.proxy_pool.get_entry(pid)["status"] = {
                    "ok": True,
                    "quality_ok": True,
                    "country": "US",
                    "exit_ip": ip,
                    "latency_ms": 40,
                }

            app.store.accounts = [
                {"id": "a1", "label": "A1", "enabled": True, "ok": True, "cookies": {"hatch_sess": "s1"}, "proxy": {"server": p1["server"]}, "proxy_status": {}},
                {"id": "a2", "label": "A2", "enabled": True, "ok": True, "cookies": {"hatch_sess": "s2"}, "proxy": {"server": p1["server"]}, "proxy_status": {}},
                {"id": "a1b", "label": "A1B", "enabled": True, "ok": True, "cookies": {"hatch_sess": "s1b"}, "proxy": {"server": p1["server"]}, "proxy_status": {}},
                {"id": "a2b", "label": "A2B", "enabled": True, "ok": True, "cookies": {"hatch_sess": "s2b"}, "proxy": {"server": p1["server"]}, "proxy_status": {}},
                {"id": "a3", "label": "A3", "enabled": True, "ok": True, "cookies": {"hatch_sess": "s3"}, "proxy": {"server": p2["server"]}, "proxy_status": {}},
                {"id": "a4", "label": "A4", "enabled": True, "ok": True, "cookies": {"hatch_sess": "s4"}, "proxy": {"server": p2["server"]}, "proxy_status": {}},
                {"id": "a_manual", "label": "Manual", "enabled": False, "ok": True, "note": "Manual pause", "cookies": {"hatch_sess": "s5"}, "proxy": {"server": p2["server"]}, "proxy_status": {}},
                {"id": "a_blocked", "label": "Blocked", "enabled": False, "ok": False, "proxy_auto_disabled": True, "block_reason": "suspended", "cookies": {"hatch_sess": "s6"}, "proxy": {"server": p2["server"]}, "proxy_status": {}},
            ]

            # Fail px-2 while px-1 is at capacity (4/4) -> a3 and a4 auto-disabled; manual account untouched.
            vn_resp = MagicMock(status_code=200, content=b'{"ip":"14.1.2.3","country":"VN"}')
            vn_resp.json.return_value = {"ip": "14.1.2.3", "country": "VN"}
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                rt = await self.client.post(f"/admin/proxies/{p2['id']}/test")
            self.assertEqual(rt.status_code, 200)
            self.assertEqual(len(rt.json()["disabled_accounts"]), 2)
            for aid in ("a3", "a4"):
                acc = app.store.get_account(aid)
                self.assertFalse(acc["enabled"])
                self.assertTrue(acc["proxy_auto_disabled"])
                self.assertEqual(acc["proxy"]["server"], p2["server"])
            self.assertFalse(app.store.get_account("a_manual")["enabled"])
            self.assertEqual(app.store.get_account("a_manual")["note"], "Manual pause")
            self.assertFalse(app._is_proxy_auto_disabled(app.store.get_account("a_manual")))

            # Repeated reconcile while px-2 stays down does not re-disable already paused accounts.
            r_again = app._reconcile_all_disabled_proxies()
            self.assertEqual(r_again["disabled_accounts"], [])

            # Adding an unverified proxy must NOT prematurely restore paused accounts.
            await self.client.post(
                "/admin/proxies",
                json_data={"name": "px-untested", "server": "http://198.51.100.79:3128", "verify": False},
            )
            self.assertEqual(app._restore_proxy_auto_disabled_accounts(), [])
            self.assertFalse(app.store.get_account("a3")["enabled"])
            app.proxy_pool.entries = [e for e in app.proxy_pool.entries if e["name"] != "px-untested"]

            # Sweep recovers px-2 -> a3 and a4 auto-restore on px-2 (stickiness); manual & blocked stay disabled.
            def _fake_recover(**_kw):
                e2 = app.proxy_pool.get_entry(p2["id"])
                e2["enabled"] = True
                e2["status"] = {
                    "ok": True,
                    "quality_ok": True,
                    "country": "US",
                    "exit_ip": "72.14.148.72",
                    "latency_ms": 45,
                    "auto_disabled": False,
                }
                return [e2]

            with (
                patch.object(app.proxy_pool, "test_all", return_value=[]),
                patch.object(app.proxy_pool, "recover_auto_disabled", side_effect=_fake_recover),
            ):
                app._sweep_proxies_sync()

            for aid in ("a3", "a4"):
                acc = app.store.get_account(aid)
                self.assertTrue(acc["enabled"])
                self.assertFalse(acc["proxy_auto_disabled"])
                self.assertEqual(acc["proxy"]["server"], p2["server"])
                self.assertIn("Auto-restored on recovered proxy px-2", acc["note"])
            self.assertFalse(app.store.get_account("a_manual")["enabled"])
            self.assertFalse(app.store.get_account("a_blocked")["enabled"])

            # Fail px-2 again + add legacy auto-disabled record + manual-override record.
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                await self.client.post(f"/admin/proxies/{p2['id']}/test")
            app.store.accounts.extend([
                {
                    "id": "a_legacy",
                    "label": "Legacy",
                    "enabled": False,
                    "ok": True,
                    "note": "Disabled: proxy ss-uk-lon failed IP check, no healthy fallback",
                    "cookies": {"hatch_sess": "s7"},
                    "proxy": {},
                    "proxy_status": {},
                },
                {
                    "id": "a_override",
                    "label": "Override",
                    "enabled": False,
                    "ok": True,
                    "note": "Disabled: proxy ss-uk-lon failed IP check, no healthy fallback",
                    "cookies": {"hatch_sess": "s8"},
                    "proxy": {},
                    "proxy_status": {},
                },
            ])
            # Explicitly toggling enabled=False via PATCH prevents future auto-restore even with legacy note.
            r_ovr = await self.client.patch("/admin/accounts/a_override", json_data={"enabled": False})
            self.assertEqual(r_ovr.status_code, 200)
            self.assertFalse(app.store.get_account("a_override")["proxy_auto_disabled"])

            # Raising max_accounts_per_proxy from 4 to 6 opens 2 slots on px-1 -> restores 2 of 3, keeps 3rd paused.
            r_cap = await self.client.put("/admin/proxies/settings", json_data={"max_accounts_per_proxy": 6})
            self.assertEqual(r_cap.status_code, 200)
            self.assertEqual(len(r_cap.json()["restored_accounts"]), 2)
            self.assertEqual(
                sum(1 for a in app.store.accounts if (a.get("proxy") or {}).get("server") == p1["server"]),
                6,
            )
            self.assertFalse(app.store.get_account("a_legacy")["enabled"])
            self.assertFalse(app.store.get_account("a_override")["enabled"])

            # Adding a verified healthy px-3 immediately restores a_legacy onto px-3; override/manual/blocked stay off.
            us_ip = MagicMock(status_code=200, content=b'{"ip":"72.14.148.73","country":"US"}')
            us_ip.json.return_value = {"ip": "72.14.148.73", "country": "US"}
            us_cf = MagicMock(status_code=200, text="loc=US\n")
            muse_200 = MagicMock(status_code=200, text="ok")
            with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200]):
                r_p3 = await self.client.post(
                    "/admin/proxies",
                    json_data={"name": "px-3", "server": "http://198.51.100.73:3128", "verify": True},
                )
            self.assertEqual(r_p3.status_code, 200)
            p3 = r_p3.json()["proxy"]
            self.assertEqual(len(r_p3.json()["restored_accounts"]), 1)
            self.assertTrue(app.store.get_account("a_legacy")["enabled"])
            self.assertEqual(app.store.get_account("a_legacy")["proxy"]["server"], p3["server"])
            self.assertIn("Auto-restored on proxy px-3", app.store.get_account("a_legacy")["note"])
            self.assertFalse(app.store.get_account("a_override")["enabled"])
            self.assertFalse(app.store.get_account("a_manual")["enabled"])
            self.assertFalse(app.store.get_account("a_blocked")["enabled"])

            # Force-deleting px-3 while px-1 is full (6/6) and px-2 is down disables a_legacy with proxy_auto_disabled=True;
            # re-enabling px-2 (passing IP check) automatically re-attaches and re-enables a_legacy on px-2.
            r_del = await self.client.delete(f"/admin/proxies/{p3['id']}?force=true")
            self.assertEqual(r_del.status_code, 200)
            self.assertFalse(app.store.get_account("a_legacy")["enabled"])
            self.assertTrue(app.store.get_account("a_legacy")["proxy_auto_disabled"])
            self.assertEqual(app.store.get_account("a_legacy")["proxy"], {})

            with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200]):
                r_en2 = await self.client.patch(f"/admin/proxies/{p2['id']}", json_data={"enabled": True})
            self.assertEqual(r_en2.status_code, 200)
            self.assertEqual(len(r_en2.json()["restored_accounts"]), 1)
            self.assertTrue(app.store.get_account("a_legacy")["enabled"])
            self.assertFalse(app.store.get_account("a_legacy")["proxy_auto_disabled"])
            self.assertEqual(app.store.get_account("a_legacy")["proxy"]["server"], p2["server"])

        asyncio.run(_run())

    def test_auto_switch_proxy_toggle_prevents_ip_jumping_and_preserves_same_proxy_recovery(self):
        async def _run():
            # Reject invalid non-bool values and verify persistence across ProxyPoolManager reload.
            r_bad_str = await self.client.put("/admin/proxies/settings", json_data={"auto_switch_proxy": "false"})
            self.assertEqual(r_bad_str.status_code, 422)
            r_bad_int = await self.client.put("/admin/proxies/settings", json_data={"auto_switch_proxy": 0})
            self.assertEqual(r_bad_int.status_code, 422)
            with self.assertRaises(ProxyPoolError):
                app.proxy_pool.set_auto_switch_proxy(0)  # type: ignore[arg-type]

            r_off = await self.client.put("/admin/proxies/settings", json_data={"auto_switch_proxy": False})
            self.assertEqual(r_off.status_code, 200)
            self.assertFalse(r_off.json()["auto_switch_proxy"])
            self.assertFalse(ProxyPoolManager(app.CFG).auto_switch_proxy)

            p1 = (await self.client.post(
                "/admin/proxies",
                json_data={"name": "px-stick-1", "server": "http://198.51.100.91:3128", "verify": False},
            )).json()["proxy"]
            p2 = (await self.client.post(
                "/admin/proxies",
                json_data={"name": "px-stick-2", "server": "http://198.51.100.92:3128", "verify": False},
            )).json()["proxy"]
            for pid, ip in ((p1["id"], "72.14.148.91"), (p2["id"], "72.14.148.92")):
                app.proxy_pool.get_entry(pid)["status"] = {
                    "ok": True,
                    "quality_ok": True,
                    "country": "US",
                    "exit_ip": ip,
                    "latency_ms": 35,
                }

            app.store.accounts = [
                {
                    "id": "a_stick",
                    "label": "Stick1",
                    "enabled": True,
                    "ok": True,
                    "cookies": {"hatch_sess": "s1"},
                    "proxy": {"server": p1["server"]},
                    "proxy_status": {},
                },
            ]

            # 1) Failing p1 while p2 is healthy & free must pause a_stick on p1, NEVER jump to p2.
            vn_resp = MagicMock(status_code=200, content=b'{"ip":"14.1.2.3","country":"VN"}')
            vn_resp.json.return_value = {"ip": "14.1.2.3", "country": "VN"}
            with patch("muse2api.proxy_pool.requests.Session.get", return_value=vn_resp):
                r_fail = await self.client.post(f"/admin/proxies/{p1['id']}/test")
            self.assertEqual(r_fail.status_code, 200)
            self.assertEqual(r_fail.json()["migrated_accounts"], [])
            self.assertEqual(len(r_fail.json()["disabled_accounts"]), 1)
            acc = app.store.get_account("a_stick")
            self.assertFalse(acc["enabled"])
            self.assertTrue(acc["proxy_auto_disabled"])
            self.assertEqual(acc["proxy"]["server"], p1["server"])
            self.assertIn("auto-switch off", acc["note"])

            # 2) Adding a new verified healthy proxy p3 must NOT pull a_stick off p1 onto p3.
            us_ip = MagicMock(status_code=200, content=b'{"ip":"72.14.148.93","country":"US"}')
            us_ip.json.return_value = {"ip": "72.14.148.93", "country": "US"}
            us_cf = MagicMock(status_code=200, text="loc=US\n")
            muse_200 = MagicMock(status_code=200, text="ok")
            with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200]):
                r_p3 = await self.client.post(
                    "/admin/proxies",
                    json_data={"name": "px-stick-3", "server": "http://198.51.100.93:3128", "verify": True},
                )
            self.assertEqual(r_p3.status_code, 200)
            self.assertEqual(r_p3.json()["restored_accounts"], [])
            self.assertFalse(app.store.get_account("a_stick")["enabled"])
            self.assertEqual(app.store.get_account("a_stick")["proxy"]["server"], p1["server"])

            # 3) AutoImportManager._resolve_proxy must NOT jump an existing account off its disabled proxy.
            from muse2api.auto_import import AutoImportManager, parse_import_lines
            cred = parse_import_lines("stick1@example.com|Pw1!")[0][0]
            _, _, _, resolve_err = AutoImportManager._resolve_proxy(
                cred, app.store.get_account("a_stick"), app.proxy_pool, app.store.accounts, "pool", True
            )
            self.assertIsNotNone(resolve_err)

            # 4) Recovering p1 itself MUST restore a_stick on p1 (same IP).
            us_ip1 = MagicMock(status_code=200, content=b'{"ip":"72.14.148.91","country":"US"}')
            us_ip1.json.return_value = {"ip": "72.14.148.91", "country": "US"}
            with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip1, us_cf, muse_200]):
                r_en1 = await self.client.patch(f"/admin/proxies/{p1['id']}", json_data={"enabled": True})
            self.assertEqual(r_en1.status_code, 200)
            self.assertEqual(len(r_en1.json()["restored_accounts"]), 1)
            self.assertTrue(app.store.get_account("a_stick")["enabled"])
            self.assertEqual(app.store.get_account("a_stick")["proxy"]["server"], p1["server"])
            self.assertIn("Auto-restored on recovered proxy px-stick-1", app.store.get_account("a_stick")["note"])

            # 5) Force-deleting p1 with auto_switch_proxy=False must disable+unbind instead of migrating to p2/p3.
            r_del1 = await self.client.delete(f"/admin/proxies/{p1['id']}?force=true")
            self.assertEqual(r_del1.status_code, 200)
            self.assertEqual(r_del1.json()["migrated_count"], 0)
            self.assertEqual(r_del1.json()["disabled_count"], 1)
            self.assertEqual(r_del1.json()["unbound_count"], 1)
            acc_after_del = app.store.get_account("a_stick")
            self.assertFalse(acc_after_del["enabled"])
            self.assertEqual(acc_after_del["proxy"], {})
            self.assertIn("auto-switch off", acc_after_del["note"])

            # 6) Turning auto_switch_proxy back ON immediately restores the paused account onto a healthy proxy.
            r_on = await self.client.put("/admin/proxies/settings", json_data={"auto_switch_proxy": True})
            self.assertEqual(r_on.status_code, 200)
            self.assertTrue(r_on.json()["auto_switch_proxy"])
            self.assertEqual(len(r_on.json()["restored_accounts"]), 1)
            acc_restored = app.store.get_account("a_stick")
            self.assertTrue(acc_restored["enabled"])
            self.assertIn(acc_restored["proxy"]["server"], {p2["server"], r_p3.json()["proxy"]["server"]})

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
