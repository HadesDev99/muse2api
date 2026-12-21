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
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-proxy-pool-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="proxy-pool-test-key",
)

import app  # noqa: E402
from config import Config  # noqa: E402
from proxy_pool import ProxyPoolError, ProxyPoolManager, parse_and_normalize_wg_conf  # noqa: E402
from test_invites import QueryClient  # noqa: E402


class PatchClient(QueryClient):
    async def patch(self, path, json_data=None):
        body = json.dumps(json_data).encode() if json_data is not None else b""
        return await self.request("PATCH", path, body=body, headers={"content-type": "application/json"})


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

            # Duplicate PrivateKey must be rejected
            with self.assertRaises(ProxyPoolError):
                self.mgr.add_wireguard(_sample_wg_conf(priv1, endpoint="2.2.2.2:51820"), name="dup")

            # Add ports 18802 and 18803, then verify 18804 overflows
            e2 = self.mgr.add_wireguard(_sample_wg_conf(_make_key(11), endpoint="2.2.2.2:51820"), name="us-2")
            e3 = self.mgr.add_wireguard(_sample_wg_conf(_make_key(12), endpoint="3.3.3.3:51820"), name="us-3")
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

        ok_resp = MagicMock(status_code=200, content=b'{"ip":"203.0.113.10","country":"US"}')
        ok_resp.json.return_value = {"ip": "203.0.113.10", "country": "US"}

        with (
            patch.object(self.mgr, "is_running", return_value=True),
            patch.object(self.mgr, "restart_entry") as restart_mock,
            patch("proxy_pool.requests.Session.get", side_effect=[TimeoutError("read timeout"), ok_resp]),
            patch("proxy_pool.time.sleep"),
        ):
            res = self.mgr.test_entry(entry["id"])

        restart_mock.assert_called_once_with(entry["id"])
        self.assertTrue(res["status"]["ok"])
        self.assertEqual(res["status"]["exit_ip"], "203.0.113.10")


class ProxyPoolRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = PatchClient(app.app, {"Authorization": "Bearer proxy-pool-test-key"})
        self._orig_entries = list(app.proxy_pool.entries)
        self._orig_accounts = list(app.store.accounts)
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
        app.store.accounts = self._orig_accounts

    def test_full_http_and_wireguard_routes(self):
        async def _run():
            r = await self.client.get("/admin/proxies")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["proxies"], [])

            # Add HTTP proxy
            r_add = await self.client.post(
                "/admin/proxies",
                json_data={"name": "jp-http", "server": "http://u1:p1@198.51.100.10:3128"},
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
                    json_data={"items": [{"name": "wg-us-1", "config": _sample_wg_conf(_make_key(42))}]},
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

            r_del_force = await self.client.delete(f"/admin/proxies/{wg_px['id']}?force=true")
            self.assertEqual(r_del_force.status_code, 200)
            self.assertEqual(r_del_force.json()["unbound_count"], 1)
            self.assertEqual(app.store.accounts[0]["proxy"], {})

            # Test single & test-all & auto-assign
            mock_resp = MagicMock(status_code=200, content=b'{"ip":"203.0.113.5","country":"JP","city":"Tokyo"}')
            mock_resp.json.return_value = {"ip": "203.0.113.5", "country": "JP", "city": "Tokyo"}
            with patch("proxy_pool.requests.Session.get", return_value=mock_resp):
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


if __name__ == "__main__":
    unittest.main()
