"""Unit and FastAPI ASGI route tests for in-app VPN provider management (Surfshark + Proton VPN)."""
import asyncio
import base64
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-vpn-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="vpn-test-key",
)

from muse2api import app  # noqa: E402
from muse2api.config import Config  # noqa: E402
from muse2api.proxy_pool import ProxyPoolManager  # noqa: E402
from muse2api.vpn_providers import (  # noqa: E402
    VpnAccountManager,
    VpnProviderError,
    _ed25519_public_from_seed_py,
    _x25519_base_py,
    acquire_vpn_profile,
    extract_surfshark_subscription,
    generate_proton_ed25519_keypair,
    generate_x25519_keypair,
    parse_subscription_expiry,
    plan_surfshark_endpoints,
    prune_vpn_profile_dir,
    release_vpn_profile,
    save_vpn_profile_from_staging,
    select_proton_servers,
    vpn_profile_dir_for,
)
from test_invites import QueryClient  # noqa: E402


def _make_key(seed: int) -> str:
    return base64.b64encode(bytes([seed % 256]) * 32).decode("ascii")


class VpnCryptoAndSelectionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "openssl not available")
    def test_x25519_pure_python_matches_openssl(self):
        priv_b64, pub_b64 = generate_x25519_keypair(force_python=False)
        raw_priv = base64.b64decode(priv_b64)
        der_in = bytes.fromhex("302e020100300506032b656e04220420") + raw_priv
        out = subprocess.check_output(
            ["openssl", "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
            input=der_in,
        )
        self.assertEqual(base64.b64decode(pub_b64), out[-32:])
        self.assertEqual(_x25519_base_py(raw_priv), out[-32:])

        py_priv, py_pub = generate_x25519_keypair(force_python=True)
        self.assertEqual(len(base64.b64decode(py_priv)), 32)
        self.assertEqual(len(base64.b64decode(py_pub)), 32)

    @unittest.skipUnless(shutil.which("openssl"), "openssl not available")
    def test_proton_ed25519_matches_openssl_and_birational_map(self):
        p = (1 << 255) - 19
        for _ in range(3):
            seed = os.urandom(32)
            der_in = bytes.fromhex("302e020100300506032b657004220420") + seed
            ossl_pub = subprocess.check_output(
                ["openssl", "pkey", "-inform", "DER", "-pubout", "-outform", "DER"],
                input=der_in,
            )[-32:]
            py_ed_pub, py_x_priv = _ed25519_public_from_seed_py(seed)
            self.assertEqual(py_ed_pub, ossl_pub)
            expected_priv = bytearray(hashlib.sha512(seed).digest()[:32])
            expected_priv[0] &= 248
            expected_priv[31] &= 127
            expected_priv[31] |= 64
            self.assertEqual(py_x_priv, bytes(expected_priv))
            wg_pub_x = _x25519_base_py(py_x_priv)
            y = int.from_bytes(ossl_pub, "little") & ((1 << 255) - 1)
            u = ((1 + y) * pow((1 - y) % p, p - 2, p)) % p
            self.assertEqual(wg_pub_x, u.to_bytes(32, "little"))

        ed_b64, x_b64 = generate_proton_ed25519_keypair(force_python=True)
        self.assertEqual(len(base64.b64decode(ed_b64)), 32)
        self.assertEqual(len(base64.b64decode(x_b64)), 32)

    def test_plan_surfshark_endpoints_filter_exclude_and_expand(self):
        clusters = [
            {"countryCode": "US", "connectionName": "us-nyc.prod.surfshark.com", "location": "NYC", "pubKey": _make_key(1), "load": 20},
            {"countryCode": "GB", "connectionName": "uk-lon.prod.surfshark.com", "location": "LON", "pubKey": _make_key(2), "load": 15},
            {"countryCode": "DE", "connectionName": "de-ber.prod.surfshark.com", "location": "BER", "pubKey": _make_key(3), "load": 10},
        ]
        dns_map = {
            "us-nyc.prod.surfshark.com": ["198.51.100.1", "198.51.100.1", "203.0.113.2"],
            "uk-lon.prod.surfshark.com": ["192.0.2.10", "192.0.2.11"],
        }
        # UK alias normalizes to GB, DE excluded, first city host excluded -> expands cleanly without dupes.
        planned = plan_surfshark_endpoints(
            clusters,
            count=4,
            countries=["US", "UK"],
            exclude_endpoints={"us-nyc.prod.surfshark.com:51820"},
            dns_resolver=lambda host: dns_map.get(host, []),
        )
        self.assertEqual(len(planned), 4)
        endpoints = [it["endpoint"] for it in planned]
        self.assertEqual(len(endpoints), len(set(endpoints)))
        self.assertNotIn("us-nyc.prod.surfshark.com:51820", endpoints)
        self.assertEqual(planned[0]["countryCode"], "GB")
        self.assertTrue(all(it["countryCode"] in ("US", "GB") for it in planned))

    def test_select_proton_servers_tier_features_and_exclusion(self):
        logicals = [
            {
                "Name": "US-FREE#1",
                "ExitCountry": "US",
                "Tier": 0,
                "Features": 0,
                "Status": 1,
                "Score": 1.0,
                "Load": 30,
                "Servers": [{"EntryIP": "198.51.100.10", "X25519PublicKey": _make_key(10), "Status": 1}],
            },
            {
                "Name": "US-SC#1",
                "ExitCountry": "US",
                "Tier": 2,
                "Features": 1,  # SecureCore excluded
                "Status": 1,
                "Score": 0.5,
                "Load": 10,
                "Servers": [{"EntryIP": "198.51.100.11", "X25519PublicKey": _make_key(11), "Status": 1}],
            },
            {
                "Name": "US-TOR#1",
                "ExitCountry": "US",
                "Tier": 2,
                "Features": 2,  # Tor excluded
                "Status": 1,
                "Score": 0.5,
                "Load": 10,
                "Servers": [{"EntryIP": "198.51.100.12", "X25519PublicKey": _make_key(12), "Status": 1}],
            },
            {
                "Name": "US-PLUS#1",
                "ExitCountry": "US",
                "Tier": 2,
                "Features": 0,
                "Status": 1,
                "Score": 0.8,
                "Load": 20,
                "Servers": [{"EntryIP": "198.51.100.13", "X25519PublicKey": _make_key(13), "Status": 1}],
            },
            {
                "Name": "JP-FREE#1",
                "ExitCountry": "JP",
                "Tier": 0,
                "Features": 0,
                "Status": 1,
                "Score": 1.2,
                "Load": 25,
                "Servers": [{"EntryIP": "203.0.113.20", "X25519PublicKey": _make_key(20), "Status": 1}],
            },
        ]
        free_only = select_proton_servers(logicals, max_tier=0, count=5, countries=["US", "JP"])
        self.assertEqual([s["name"] for s in free_only], ["US-FREE#1", "JP-FREE#1"])

        plus_filtered = select_proton_servers(
            logicals,
            max_tier=2,
            count=5,
            countries=["US", "JP"],
            exclude_endpoints={"198.51.100.10:51820"},
        )
        self.assertEqual([s["name"] for s in plus_filtered], ["US-PLUS#1", "JP-FREE#1"])


class VpnAccountManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="m2a-vpn-mgr-")
        self.cfg = Config()
        self.cfg.base_dir = self.tmp.name
        os.makedirs(self.cfg.data_dir, exist_ok=True)
        self.pool = ProxyPoolManager(self.cfg)
        self.mgr = VpnAccountManager(self.cfg)

    def tearDown(self):
        self.pool.stop_all()
        self.tmp.cleanup()

    def test_persistence_permissions_and_redaction(self):
        saved = self.mgr.upsert_account(
            provider="surfshark",
            label="Main SS",
            account_email="user@example.com",
            remote_keys_count=3,
            cookies={"ss_sess": "super-secret-cookie"},
            meta={"token": "secret-meta"},
        )
        mode = stat.S_IMODE(os.stat(self.cfg.vpn_accounts_file).st_mode)
        self.assertEqual(mode, 0o600)

        reloaded = VpnAccountManager(self.cfg)
        pub_list = reloaded.list_public([])
        self.assertEqual(len(pub_list), 1)
        pub = pub_list[0]
        self.assertEqual(pub["id"], saved["id"])
        self.assertEqual(pub["recommended_limit"], 25)
        self.assertNotIn("cookies", pub)
        self.assertNotIn("meta", pub)
        self.assertNotIn("super-secret-cookie", str(pub))
        self.assertNotIn("secret-meta", str(pub))

    def test_generate_surfshark_syncs_wiremux_once(self):
        acc = self.mgr.upsert_account(
            provider="surfshark",
            label="SS",
            cookies={"ss_sess": "ok"},
        )
        clusters = [
            {"countryCode": "US", "connectionName": "us-nyc.prod.surfshark.com", "location": "NYC", "pubKey": _make_key(1), "load": 10},
            {"countryCode": "JP", "connectionName": "jp-tok.prod.surfshark.com", "location": "TOK", "pubKey": _make_key(2), "load": 10},
        ]

        def _fake_reg(cookies, payload, timeout=15):
            return {
                "ok": True,
                "totalKeys": 4,
                "registered": [
                    {"name": k["name"], "id": f"kid-{i}", "pubKey": k["pubKey"], "status": 201}
                    for i, k in enumerate(payload)
                ],
            }

        with (
            patch("muse2api.vpn_providers.fetch_surfshark_clusters", return_value=clusters),
            patch("muse2api.vpn_providers.surfshark_register_keys_http", side_effect=_fake_reg),
            patch.object(self.pool, "sync_wireguard_tunnels") as sync_mock,
        ):
            res = self.mgr.generate_from_saved_account(
                acc["id"],
                self.pool,
                count=2,
                countries=["US", "JP"],
            )
        self.assertTrue(res["ok"])
        self.assertFalse(res["needs_reauth"])
        self.assertEqual(res["added_count"], 2)
        self.assertEqual(sync_mock.call_count, 1)
        self.assertEqual(len(self.pool.entries), 2)
        self.assertTrue(all(e.get("vpn_account_id") == acc["id"] for e in self.pool.entries))
        pub = self.mgr.public_account(self.mgr.get_account(acc["id"]), self.pool.entries)
        self.assertEqual(pub["proxy_count"], 2)
        self.assertEqual(pub["remote_keys_count"], 4)

    def test_generate_401_marks_needs_reauth(self):
        acc = self.mgr.upsert_account(
            provider="proton",
            label="Proton",
            cookies={"AUTH-abc": "expired"},
            meta={"x_pm_uid": "abc", "x_pm_appversion": "web-vpn-settings@5.0.0"},
        )
        with patch(
            "muse2api.vpn_providers.proton_get_info_http",
            side_effect=VpnProviderError("Proton session expired", needs_reauth=True, status_code=401),
        ):
            res = self.mgr.generate_from_saved_account(acc["id"], self.pool, count=1, countries=["US"])
        self.assertFalse(res["ok"])
        self.assertTrue(res["needs_reauth"])
        self.assertEqual(self.mgr.get_account(acc["id"])["status"], "needs_reauth")


class VpnAccountRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="m2a-vpn-route-")
        self.cfg = Config()
        self.cfg.base_dir = self.tmp.name
        os.makedirs(self.cfg.data_dir, exist_ok=True)
        self._orig_pool = app.proxy_pool
        self._orig_vpn = app.vpn_accounts
        self._orig_accounts = list(app.store.accounts)
        app.proxy_pool = ProxyPoolManager(self.cfg)
        app.vpn_accounts = VpnAccountManager(self.cfg)
        app.store.accounts = []
        self.client = QueryClient(app.app, {"Authorization": "Bearer vpn-test-key"})

    def tearDown(self):
        app.proxy_pool.stop_all()
        app.proxy_pool = self._orig_pool
        app.vpn_accounts = self._orig_vpn
        app.store.accounts = self._orig_accounts
        self.tmp.cleanup()

    def test_vpn_routes_list_generate_sync_delete(self):
        async def _run():
            r_list = await self.client.get("/admin/vpn-accounts")
            self.assertEqual(r_list.status_code, 200)
            self.assertEqual(r_list.json()["vpn_accounts"], [])

            acc = app.vpn_accounts.upsert_account(
                provider="surfshark",
                label="Route SS",
                account_email="r@example.com",
                cookies={"ss_sess": "cookie-val"},
            )
            r_proxies = await self.client.get("/admin/proxies")
            self.assertEqual(r_proxies.status_code, 200)
            self.assertEqual(len(r_proxies.json()["vpn_accounts"]), 1)

            with (
                patch("muse2api.vpn_providers.surfshark_list_keys_http", return_value=[{"id": "k1"}]),
                patch("muse2api.vpn_providers.surfshark_get_subscription_http", return_value={}),
            ):
                r_sync = await self.client.post(f"/admin/vpn-accounts/{acc['id']}/sync")
            self.assertEqual(r_sync.status_code, 200)
            self.assertTrue(r_sync.json()["ok"])
            self.assertEqual(r_sync.json()["vpn_accounts"][0]["remote_keys_count"], 1)

            clusters = [
                {"countryCode": "US", "connectionName": "us-lax.prod.surfshark.com", "location": "LAX", "pubKey": _make_key(5), "load": 5},
                {"countryCode": "JP", "connectionName": "jp-tok.prod.surfshark.com", "location": "TOK", "pubKey": _make_key(6), "load": 6},
            ]
            with (
                patch("muse2api.vpn_providers.fetch_surfshark_clusters", return_value=clusters),
                patch(
                    "muse2api.vpn_providers.surfshark_register_keys_http",
                    return_value={
                        "ok": True,
                        "totalKeys": 2,
                        "registered": [{"name": "k", "id": "kid-1", "pubKey": "x", "status": 201}],
                    },
                ),
                patch.object(app.proxy_pool, "sync_wireguard_tunnels"),
            ):
                r_gen = await self.client.post(
                    f"/admin/vpn-accounts/{acc['id']}/generate",
                    json_data={"count": 2, "countries": ["US", "JP"], "verify": False},
                )
            self.assertEqual(r_gen.status_code, 200)
            self.assertTrue(r_gen.json()["ok"])
            self.assertEqual(r_gen.json()["added_count"], 2)
            self.assertEqual(len(r_gen.json()["proxies"]), 2)

            with patch.object(app.proxy_pool, "sync_wireguard_tunnels") as del_sync_mock:
                r_del = await self.client.delete(f"/admin/vpn-accounts/{acc['id']}?delete_proxies=true&force=true")
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["deleted_proxies"], 2)
            self.assertEqual(del_sync_mock.call_count, 1)
            self.assertEqual(del_sync_mock.call_args.kwargs.get("start_if_stopped"), False)
            self.assertEqual(r_del.json()["vpn_accounts"], [])
            self.assertEqual(r_del.json()["proxies"], [])

        asyncio.run(_run())

    def test_sync_session_cookies_rejects_vpn_mode(self):
        from muse2api.guided_login import guided_login_manager

        sid = "vpn-sync-guard"
        guided_login_manager._sessions[sid] = {"session_id": sid, "mode": "vpn", "status": "waiting_login"}
        guided_login_manager._meta[sid] = {"mode": "vpn", "provider": "surfshark"}
        guided_login_manager._clients[sid] = object()
        try:
            res = asyncio.run(guided_login_manager.sync_session_cookies(sid))
            self.assertFalse(res["ok"])
            self.assertIn("VPN", res["error"])
        finally:
            guided_login_manager._sessions.pop(sid, None)
            guided_login_manager._meta.pop(sid, None)
            guided_login_manager._clients.pop(sid, None)

    def test_proton_version_retry_and_delete_count(self):
        from unittest.mock import MagicMock
        from muse2api.vpn_providers import proton_delete_cert_http, proton_get_info_http

        resp_422 = MagicMock(status_code=422)
        resp_422.json.return_value = {"Code": 5003, "Error": "out of date"}
        resp_ver = MagicMock(status_code=200)
        resp_ver.json.return_value = {"version": "5.0.433.0"}
        resp_v2 = MagicMock(status_code=200)
        resp_v2.json.return_value = {
            "Code": 1000,
            "VPN": {
                "MaxConnect": 11,
                "BrowserExtension": True,
                "MaxTier": 2,
                "PlanTitle": "VPN Plus",
                "Name": "vpnhex",
            },
        }
        resp_user = MagicMock(status_code=200)
        resp_user.json.return_value = {"User": {"Email": "u@proton.me", "Name": "u"}}
        resp_certs = MagicMock(status_code=200)
        resp_certs.json.return_value = {"Total": 25, "Certificates": [{"SerialNumber": "1"}, {"SerialNumber": "2"}]}

        meta = {
            "api_origin": "https://account.protonvpn.com",
            "x_pm_uid": "u123",
            "x_pm_appversion": "web-vpn-settings@5.0.0",
        }
        with patch(
            "muse2api.vpn_providers.cffi_requests.get",
            side_effect=[resp_422, resp_ver, resp_v2, resp_user, resp_certs],
        ):
            info = proton_get_info_http({"AUTH-u123": "ck"}, meta)
        self.assertEqual(meta["x_pm_appversion"], "web-vpn-settings@5.0.433.0")
        self.assertEqual(info["username"], "u@proton.me")
        self.assertEqual(info["maxConnect"], 10)
        self.assertEqual(info["certsCount"], 2)

        resp_certs_full = MagicMock(status_code=200)
        resp_certs_full.json.return_value = {"Total": 60, "Certificates": [{"SerialNumber": str(i)} for i in range(51)]}
        with patch(
            "muse2api.vpn_providers.cffi_requests.get",
            side_effect=[resp_v2, resp_user, resp_certs_full],
        ):
            info_full = proton_get_info_http({"AUTH-u123": "ck"}, meta)
        self.assertEqual(info_full["certsCount"], 60)

        del_zero = MagicMock(status_code=200)
        del_zero.json.return_value = {"Code": 1000, "Count": 0}
        del_one = MagicMock(status_code=200)
        del_one.json.return_value = {"Code": 1000, "Count": 1}
        with patch("muse2api.vpn_providers.cffi_requests.delete", side_effect=[del_zero, del_one]):
            self.assertFalse(proton_delete_cert_http({"AUTH-u123": "ck"}, meta, "999"))
            self.assertTrue(proton_delete_cert_http({"AUTH-u123": "ck"}, meta, "123"))

    def test_batch_proxies_and_sync_all_vpn_routes(self):
        async def _run():
            p1 = app.proxy_pool.add_http_or_socks("http://198.51.100.51:8080", name="b-1")
            p2 = app.proxy_pool.add_http_or_socks("http://198.51.100.52:8080", name="b-2")
            r_dis = await self.client.post(
                "/admin/proxies/batch",
                json_data={"action": "disable", "ids": [p1["id"], p2["id"]]},
            )
            self.assertEqual(r_dis.status_code, 200)
            self.assertEqual(r_dis.json()["updated_count"], 2)
            self.assertTrue(all(x["enabled"] is False for x in r_dis.json()["proxies"]))

            r_del = await self.client.post(
                "/admin/proxies/batch",
                json_data={"action": "delete", "ids": [p1["id"], p2["id"]], "force": True},
            )
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["deleted_count"], 2)
            self.assertEqual(r_del.json()["proxies"], [])

            a1 = app.vpn_accounts.upsert_account(provider="surfshark", label="S1", cookies={"c": "1"})
            a2 = app.vpn_accounts.upsert_account(provider="surfshark", label="S2", cookies={"c": "2"})
            with (
                patch(
                    "muse2api.vpn_providers.surfshark_list_keys_http",
                    side_effect=[[{"id": "k1"}], VpnProviderError("expired", needs_reauth=True, status_code=401)],
                ),
                patch("muse2api.vpn_providers.surfshark_get_subscription_http", return_value={}),
            ):
                r_sync = await self.client.post("/admin/vpn-accounts/sync-all", json_data={"ids": [a1["id"], a2["id"]]})
            self.assertEqual(r_sync.status_code, 200)
            body = r_sync.json()
            self.assertEqual(body["synced_count"], 2)
            self.assertEqual(body["ok_count"], 1)
            self.assertEqual(body["reauth_count"], 1)

        asyncio.run(_run())

    def test_vpn_browser_login_disabled_in_docker(self):
        async def _run():
            with (
                patch("muse2api.app.is_running_in_docker", return_value=True),
                patch("muse2api.app.shutil.which", return_value=None),
            ):
                r_px = await self.client.get("/admin/proxies")
                self.assertEqual(r_px.status_code, 200)
                self.assertTrue(r_px.json()["in_docker"])
                self.assertFalse(r_px.json()["vpn_login_available"])

                r_conn = await self.client.post(
                    "/admin/vpn-accounts/connect",
                    json_data={"provider": "surfshark", "auto_count": 5},
                )
                self.assertEqual(r_conn.status_code, 400)
                self.assertIn("Docker", r_conn.json().get("detail", ""))

            with (
                patch("muse2api.app.is_running_in_docker", return_value=True),
                patch("muse2api.app.shutil.which", return_value="/usr/bin/Xvfb"),
            ):
                r_px2 = await self.client.get("/admin/proxies")
                self.assertEqual(r_px2.status_code, 200)
                self.assertTrue(r_px2.json()["in_docker"])
                self.assertTrue(r_px2.json()["vpn_login_available"])

        asyncio.run(_run())


class VpnProfileAutoRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="m2a-vpn-prof-")
        self.cfg = Config()
        self.cfg.base_dir = self.tmp.name
        self.cfg.ensure_dirs()
        self.pool = ProxyPoolManager(self.cfg)
        self.mgr = VpnAccountManager(self.cfg)

    def tearDown(self):
        self.pool.stop_all()
        self.tmp.cleanup()

    def _make_saved_profile(self, vid: str) -> str:
        staging = tempfile.mkdtemp(prefix=".tmp-test-", dir=self.cfg.vpn_profiles_dir)
        os.makedirs(os.path.join(staging, "Default", "Network"), exist_ok=True)
        os.makedirs(os.path.join(staging, "Default", "Local Storage", "leveldb"), exist_ok=True)
        os.makedirs(os.path.join(staging, "Default", "Cache"), exist_ok=True)
        os.makedirs(os.path.join(staging, "GrShaderCache"), exist_ok=True)
        Path(os.path.join(staging, "Default", "Network", "Cookies")).write_bytes(b"sqlite-cookies")
        Path(os.path.join(staging, "Default", "Local Storage", "leveldb", "000001.ldb")).write_bytes(b"ls")
        Path(os.path.join(staging, "Default", "Cache", "blob")).write_bytes(b"cache")
        Path(os.path.join(staging, "SingletonLock")).write_text("lock", encoding="utf-8")
        saved_path = save_vpn_profile_from_staging(staging, self.cfg.vpn_profiles_dir, vid)
        self.assertIsNotNone(saved_path)
        return str(saved_path)

    def test_profile_validation_pruning_locks_and_delete(self):
        for bad_id in ("", "../escape", "a/b", "bad id"):
            with self.assertRaises(VpnProviderError):
                vpn_profile_dir_for(self.cfg.vpn_profiles_dir, bad_id)

        acc = self.mgr.upsert_account(provider="surfshark", label="SS Prof", cookies={"c": "1"})
        vid = acc["id"]
        pdir = self._make_saved_profile(vid)

        self.assertTrue(self.mgr.has_profile(vid))
        self.assertTrue(self.mgr.public_account(acc, [])["has_profile"])
        self.assertEqual(stat.S_IMODE(os.stat(pdir).st_mode), 0o700)
        # Cookies and Local Storage kept; heavy caches and lock files pruned.
        self.assertTrue(os.path.isfile(os.path.join(pdir, "Default", "Network", "Cookies")))
        self.assertTrue(os.path.isfile(os.path.join(pdir, "Default", "Local Storage", "leveldb", "000001.ldb")))
        self.assertFalse(os.path.exists(os.path.join(pdir, "Default", "Cache")))
        self.assertFalse(os.path.exists(os.path.join(pdir, "GrShaderCache")))
        self.assertFalse(os.path.exists(os.path.join(pdir, "SingletonLock")))

        # Lock mutual exclusion works.
        self.assertTrue(acquire_vpn_profile(vid, timeout=0.0))
        self.assertFalse(acquire_vpn_profile(vid, timeout=0.0))
        release_vpn_profile(vid)

        # Deleting account removes its persisted browser profile.
        self.mgr.delete_account(vid)
        self.assertFalse(os.path.exists(pdir))
        self.assertFalse(self.mgr.has_profile(vid))

    def test_sync_account_auto_refreshes_on_403_and_401(self):
        # Surfshark HTTP 403 (Cloudflare) triggers Layer 2 silent browser refresh.
        ss = self.mgr.upsert_account(provider="surfshark", label="SS CF", cookies={"old": "1"})
        self._make_saved_profile(ss["id"])
        with (
            patch(
                "muse2api.vpn_providers.surfshark_list_keys_http",
                side_effect=VpnProviderError("Surfshark API error HTTP 403", status_code=403),
            ),
            patch.object(
                self.mgr,
                "_silent_browser_refresh",
                return_value={
                    "ok": True,
                    "cookies": {"fresh": "ss-new"},
                    "meta": {},
                    "info": {"loggedIn": True, "count": 7, "email": "ss@example.com"},
                },
            ) as ref_mock,
        ):
            res = self.mgr.sync_account(ss["id"])
        self.assertTrue(res["ok"])
        self.assertTrue(res["refreshed"])
        self.assertEqual(ref_mock.call_count, 1)
        updated_ss = self.mgr.get_account(ss["id"])
        self.assertEqual(updated_ss["cookies"], {"fresh": "ss-new"})
        self.assertEqual(updated_ss["remote_keys_count"], 7)
        self.assertEqual(updated_ss["account_email"], "ss@example.com")
        self.assertEqual(updated_ss["status"], "connected")

        # Proton HTTP 401 -> Layer 2 silent browser refresh updates cookies, meta, and plan.
        pt = self.mgr.upsert_account(
            provider="proton",
            label="PT",
            cookies={"AUTH-old": "expired"},
            meta={"x_pm_uid": "old", "x_pm_appversion": "web-vpn-settings@5.0.0"},
        )
        self._make_saved_profile(pt["id"])
        with (
            patch(
                "muse2api.vpn_providers.proton_get_info_http",
                side_effect=VpnProviderError("Proton session expired", needs_reauth=True, status_code=401),
            ),
            patch.object(
                self.mgr,
                "_silent_browser_refresh",
                return_value={
                    "ok": True,
                    "cookies": {"AUTH-new": "live", "REFRESH-new": "rot"},
                    "meta": {
                        "x_pm_uid": "new",
                        "x_pm_appversion": "web-vpn-settings@5.0.450",
                        "api_origin": "https://account.protonvpn.com",
                    },
                    "info": {
                        "loggedIn": True,
                        "username": "pt@proton.me",
                        "planTitle": "VPN Plus",
                        "maxConnect": 10,
                        "maxTier": 2,
                        "certsCount": 3,
                    },
                },
            ),
        ):
            res_pt = self.mgr.sync_account(pt["id"])
        self.assertTrue(res_pt["ok"])
        self.assertTrue(res_pt["refreshed"])
        updated_pt = self.mgr.get_account(pt["id"])
        self.assertEqual(updated_pt["cookies"]["AUTH-new"], "live")
        self.assertEqual(updated_pt["meta"]["x_pm_uid"], "new")
        self.assertEqual(updated_pt["remote_keys_count"], 3)

        # If silent refresh also gets redirected to login, mark needs_reauth.
        with (
            patch(
                "muse2api.vpn_providers.proton_get_info_http",
                side_effect=VpnProviderError("Proton session expired", needs_reauth=True, status_code=401),
            ),
            patch.object(
                self.mgr,
                "_silent_browser_refresh",
                return_value={"ok": False, "needs_reauth": True, "error": "Proton VPN session expired, please sign in again"},
            ),
        ):
            res_dead = self.mgr.sync_account(pt["id"])
        self.assertFalse(res_dead["ok"])
        self.assertTrue(res_dead["needs_reauth"])
        self.assertEqual(self.mgr.get_account(pt["id"])["status"], "needs_reauth")

    def test_generate_auto_refreshes_surfshark_and_proton_in_browser(self):
        ss = self.mgr.upsert_account(provider="surfshark", label="SS Gen", cookies={"old": "1"})
        self._make_saved_profile(ss["id"])
        clusters = [
            {"countryCode": "US", "connectionName": "us-nyc.prod.surfshark.com", "location": "NYC", "pubKey": _make_key(1), "load": 10},
            {"countryCode": "JP", "connectionName": "jp-tok.prod.surfshark.com", "location": "TOK", "pubKey": _make_key(2), "load": 10},
        ]

        def _fake_ss_refresh(acc, *, in_page_fn=None, timeout=25.0):
            captured_pub = []

            def _eval(js, timeout=15.0):
                import json as _json
                import re as _re
                m = _re.search(r"const KEYS = (\[.*?\]);", js)
                keys = _json.loads(m.group(1))
                captured_pub.extend(keys)
                return {
                    "ok": True,
                    "totalKeys": 5,
                    "registered": [
                        {"name": k["name"], "id": f"ss-kid-{i}", "pubKey": k["pubKey"], "status": 201}
                        for i, k in enumerate(keys)
                    ],
                }

            action = in_page_fn(_eval, {"loggedIn": True, "email": "ss@example.com"}, {"fresh": "ck"}, {})
            return {
                "ok": True,
                "cookies": {"fresh": "ck"},
                "meta": {},
                "info": {"loggedIn": True, "email": "ss@example.com"},
                "action_result": action,
                "action_error": None,
            }

        with (
            patch("muse2api.vpn_providers.fetch_surfshark_clusters", return_value=clusters),
            patch(
                "muse2api.vpn_providers.surfshark_register_keys_http",
                side_effect=VpnProviderError("Surfshark session expired", needs_reauth=True, status_code=401),
            ),
            patch.object(self.mgr, "_silent_browser_refresh", side_effect=_fake_ss_refresh),
            patch.object(self.pool, "sync_wireguard_tunnels") as sync_mock,
        ):
            res = self.mgr.generate_from_saved_account(ss["id"], self.pool, count=2, countries=["US", "JP"])
        self.assertTrue(res["ok"])
        self.assertTrue(res["refreshed"])
        self.assertEqual(res["added_count"], 2)
        self.assertEqual(sync_mock.call_count, 1)
        self.assertEqual(self.mgr.get_account(ss["id"])["cookies"], {"fresh": "ck"})
        self.assertEqual(self.mgr.get_account(ss["id"])["remote_keys_count"], 5)

        pt = self.mgr.upsert_account(
            provider="proton",
            label="PT Gen",
            cookies={"AUTH-old": "bad"},
            meta={"x_pm_uid": "old", "x_pm_appversion": "web-vpn-settings@5.0.0"},
        )
        self._make_saved_profile(pt["id"])

        def _fake_pt_refresh(acc, *, in_page_fn=None, timeout=25.0):
            def _eval(js, timeout=15.0):
                if "/api/vpn/v1/logicals" in js:
                    return {
                        "ok": True,
                        "logicals": [
                            {
                                "Name": "US-PLUS#9",
                                "ExitCountry": "US",
                                "Tier": 2,
                                "Features": 0,
                                "Status": 1,
                                "Score": 0.5,
                                "Load": 15,
                                "Servers": [{"EntryIP": "198.51.100.99", "X25519PublicKey": _make_key(99), "Status": 1}],
                            }
                        ],
                    }
                import json as _json
                import re as _re
                m = _re.search(r"const ITEMS = (\[.*?\]);", js)
                items = _json.loads(m.group(1))
                return {
                    "ok": True,
                    "registered": [
                        {"deviceName": it["deviceName"], "serialNumber": "12345", "status": 201}
                        for it in items
                    ],
                }

            info = {"loggedIn": True, "uid": "u2", "appVersion": "web-vpn-settings@5.1", "maxTier": 2, "maxConnect": 10, "certsCount": 1, "username": "p@proton.me", "planTitle": "VPN Plus"}
            meta = {"x_pm_uid": "u2", "x_pm_appversion": "web-vpn-settings@5.1", "api_origin": "https://account.protonvpn.com"}
            action = in_page_fn(_eval, info, {"AUTH-u2": "live"}, meta)
            return {
                "ok": True,
                "cookies": {"AUTH-u2": "live"},
                "meta": meta,
                "info": info,
                "action_result": action,
                "action_error": None,
            }

        with (
            patch(
                "muse2api.vpn_providers.proton_get_info_http",
                side_effect=VpnProviderError("Proton session expired", needs_reauth=True, status_code=401),
            ),
            patch.object(self.mgr, "_silent_browser_refresh", side_effect=_fake_pt_refresh),
            patch.object(self.pool, "sync_wireguard_tunnels") as pt_sync_mock,
        ):
            res_pt = self.mgr.generate_from_saved_account(pt["id"], self.pool, count=1, countries=["US"])
        self.assertTrue(res_pt["ok"])
        self.assertTrue(res_pt["refreshed"])
        self.assertEqual(res_pt["added_count"], 1)
        self.assertEqual(pt_sync_mock.call_count, 1)
        self.assertEqual(self.mgr.get_account(pt["id"])["remote_keys_count"], 2)
        self.assertEqual(self.mgr.get_account(pt["id"])["cookies"], {"AUTH-u2": "live"})

    def test_revoke_remote_keys_falls_back_to_silent_browser_refresh(self):
        ss = self.mgr.upsert_account(provider="surfshark", label="SS Del", cookies={"old": "1"})
        self._make_saved_profile(ss["id"])

        def _fake_revoke_refresh(acc, *, in_page_fn=None, timeout=25.0):
            def _eval(js, timeout=15.0):
                self.assertIn("kid-1", js)
                self.assertIn("kid-2", js)
                return {"ok": True, "revoked": 2}

            action = in_page_fn(_eval, {"loggedIn": True}, {"fresh": "del"}, {})
            return {
                "ok": True,
                "cookies": {"fresh": "del"},
                "meta": {},
                "info": {"loggedIn": True},
                "action_result": action,
                "action_error": None,
            }

        with (
            patch(
                "muse2api.vpn_providers.surfshark_delete_key_http",
                side_effect=VpnProviderError("expired", needs_reauth=True, status_code=401),
            ),
            patch.object(self.mgr, "_silent_browser_refresh", side_effect=_fake_revoke_refresh),
        ):
            revoked = self.mgr.revoke_remote_keys_best_effort(self.mgr.get_account(ss["id"]), ["kid-1", "kid-2"])
        self.assertEqual(revoked, 2)
        self.assertEqual(self.mgr.get_account(ss["id"])["cookies"], {"fresh": "del"})

    def test_refresh_vpn_profile_session_lifecycle_and_docker_guard(self):
        from muse2api import guided_login

        pdir = self._make_saved_profile("vpn_testlife1")
        Path(os.path.join(pdir, "SingletonLock")).write_text("stale", encoding="utf-8")
        os.makedirs(os.path.join(pdir, "Default", "Cache"), exist_ok=True)

        # Inside Docker without Xvfb -> returns cleanly without launching Chromium.
        with (
            patch.object(guided_login, "is_running_in_docker", return_value=True),
            patch.object(guided_login.shutil, "which", return_value=None),
        ):
            blocked = guided_login.refresh_vpn_profile_session(
                provider="surfshark",
                vid="vpn_testlife1",
                profile_dir=pdir,
            )
        self.assertFalse(blocked["ok"])
        self.assertFalse(blocked["needs_reauth"])

        # Happy path: launches headless Chromium on persisted profile, refreshes cookies, prunes cache, releases lock.
        class FakeProc:
            def __init__(self):
                self.closed = False

            def poll(self):
                return 0 if self.closed else None

            def wait(self, timeout=None):
                self.closed = True
                return 0

        fake_proc = FakeProc()
        browser_calls = []

        class FakeCDP:
            def __init__(self, ws_url, timeout=10.0):
                self.ws_url = ws_url

            def connect(self):
                pass

            def close(self):
                pass

            def call(self, method, params=None, timeout=None):
                browser_calls.append(method)
                if method == "Storage.getCookies":
                    return {
                        "cookies": [
                            {"name": "ss_jwt", "value": "fresh-jwt", "domain": ".surfshark.com"},
                            {"name": "other", "value": "ignored", "domain": ".google.com"},
                        ]
                    }
                if method == "Browser.close":
                    fake_proc.closed = True
                return {}

            def eval_js(self, expr, timeout=15.0):
                if "public-keys" in expr:
                    return {"loggedIn": True, "count": 4, "email": "fresh@ss.test"}
                return {"ok": True}

        with (
            patch.object(guided_login, "is_running_in_docker", return_value=False),
            patch.object(guided_login, "detect_chromium", return_value="/usr/bin/chromium"),
            patch.object(guided_login, "_launch_interactive_chromium", return_value=(fake_proc, None, "")) as launch_mock,
            patch.object(
                guided_login,
                "_http_get_json",
                side_effect=[
                    {"webSocketDebuggerUrl": "ws://127.0.0.1:9999/devtools/browser/1"},
                    [{"type": "page", "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard", "webSocketDebuggerUrl": "ws://127.0.0.1:9999/devtools/page/1"}],
                    [{"type": "page", "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard", "webSocketDebuggerUrl": "ws://127.0.0.1:9999/devtools/page/1"}],
                ],
            ),
            patch.object(guided_login, "SimpleCDPClient", FakeCDP),
        ):
            out = guided_login.refresh_vpn_profile_session(
                provider="surfshark",
                vid="vpn_testlife1",
                profile_dir=pdir,
                timeout=15.0,
            )

        self.assertTrue(out["ok"])
        self.assertEqual(out["cookies"], {"ss_jwt": "fresh-jwt"})
        self.assertEqual(out["info"]["count"], 4)
        self.assertTrue(launch_mock.call_args.kwargs["headless"])
        self.assertIn("Browser.close", browser_calls)
        self.assertFalse(os.path.exists(os.path.join(pdir, "SingletonLock")))
        self.assertFalse(os.path.exists(os.path.join(pdir, "Default", "Cache")))
        # Profile lock released cleanly after finish.
        self.assertTrue(acquire_vpn_profile("vpn_testlife1", timeout=0.0))
        release_vpn_profile("vpn_testlife1")

    def test_interactive_vpn_login_persists_profile_and_reuses_on_reauth(self):
        from muse2api import guided_login

        mgr = guided_login.GuidedLoginManager()
        launched_dirs: list[str] = []

        class FakeProc:
            def __init__(self):
                self.closed = False

            def poll(self):
                return 0 if self.closed else None

            def wait(self, timeout=None):
                self.closed = True
                return 0

        def _fake_launch(chrome_path, port, profile_dir, url, *, headless, extra_args=None):
            launched_dirs.append(profile_dir)
            os.makedirs(os.path.join(profile_dir, "Default", "Network"), exist_ok=True)
            os.makedirs(os.path.join(profile_dir, "Default", "Cache"), exist_ok=True)
            Path(os.path.join(profile_dir, "Default", "Network", "Cookies")).write_bytes(b"live-cookies")
            return FakeProc(), None, ""

        class FakeCDP:
            def __init__(self, ws_url, timeout=10.0):
                pass

            def connect(self):
                pass

            def close(self):
                pass

            def call(self, method, params=None, timeout=None):
                if method == "Storage.getCookies":
                    return {"cookies": [{"name": "ss_jwt", "value": "tok1", "domain": ".surfshark.com"}]}
                return {}

        class FakeBridge:
            def __init__(self, page_ws_url, **kwargs):
                self._on_url_change = kwargs.get("on_url_change")

            async def start(self):
                if self._on_url_change:
                    await self._on_url_change("https://my.surfshark.com/vpn/manual-setup/main/wireguard")

            async def close(self):
                pass

            async def switch_target(self, ws):
                pass

            async def eval_js(self, expr, timeout=15.0):
                return {"loggedIn": True, "count": 2, "email": "persist@ss.test"}

        async def _fake_on_connected(**kwargs):
            return {"ok": True, "vpn_account": {"id": "vpn_persist1", "label": "SS"}, "message": "ok"}

        async def _run():
            # 1. First login stages in .tmp-* and persists into vpn-profiles/vpn_persist1.
            sid1 = "s_vpn_new"
            mgr._sessions[sid1] = {
                "session_id": sid1,
                "mode": "vpn",
                "provider": "surfshark",
                "status": "starting",
                "vpn_account_id": None,
                "auto_count": 0,
                "cancelled": False,
                "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard",
            }
            mgr._viewers[sid1] = set()
            with (
                patch.object(guided_login, "_launch_interactive_chromium", side_effect=_fake_launch),
                patch.object(
                    guided_login,
                    "_http_get_json",
                    side_effect=[
                        {"webSocketDebuggerUrl": "ws://127.0.0.1:9998/devtools/browser/1"},
                        [{"type": "page", "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard", "webSocketDebuggerUrl": "ws://127.0.0.1:9998/devtools/page/1"}],
                        [{"type": "page", "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard", "webSocketDebuggerUrl": "ws://127.0.0.1:9998/devtools/page/1"}],
                    ],
                ),
                patch.object(guided_login, "SimpleCDPClient", FakeCDP),
                patch.object(guided_login, "CDPPageBridge", FakeBridge),
                patch.object(guided_login.asyncio, "sleep", return_value=None),
            ):
                await mgr._run_vpn_session(
                    session_id=sid1,
                    chrome_path="/usr/bin/chromium",
                    provider="surfshark",
                    start_url="https://my.surfshark.com/vpn/manual-setup/main/wireguard",
                    timeout=60,
                    headless=True,
                    vpn_profiles_dir=self.cfg.vpn_profiles_dir,
                    on_connected=_fake_on_connected,
                )

            saved_dir = os.path.join(self.cfg.vpn_profiles_dir, "vpn_persist1")
            self.assertEqual(mgr._sessions[sid1]["status"], "succeeded")
            self.assertTrue(os.path.isfile(os.path.join(saved_dir, "Default", "Network", "Cookies")))
            self.assertFalse(os.path.exists(os.path.join(saved_dir, "Default", "Cache")))
            self.assertFalse(os.path.exists(launched_dirs[0]))

            # 2. Re-auth on vpn_persist1 reuses saved_dir directly.
            sid2 = "s_vpn_reauth"
            mgr._sessions[sid2] = {
                "session_id": sid2,
                "mode": "vpn",
                "provider": "surfshark",
                "status": "starting",
                "vpn_account_id": "vpn_persist1",
                "auto_count": 0,
                "cancelled": False,
                "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard",
            }
            mgr._viewers[sid2] = set()
            with (
                patch.object(guided_login, "_launch_interactive_chromium", side_effect=_fake_launch),
                patch.object(
                    guided_login,
                    "_http_get_json",
                    side_effect=[
                        {"webSocketDebuggerUrl": "ws://127.0.0.1:9997/devtools/browser/2"},
                        [{"type": "page", "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard", "webSocketDebuggerUrl": "ws://127.0.0.1:9997/devtools/page/2"}],
                        [{"type": "page", "url": "https://my.surfshark.com/vpn/manual-setup/main/wireguard", "webSocketDebuggerUrl": "ws://127.0.0.1:9997/devtools/page/2"}],
                    ],
                ),
                patch.object(guided_login, "SimpleCDPClient", FakeCDP),
                patch.object(guided_login, "CDPPageBridge", FakeBridge),
                patch.object(guided_login.asyncio, "sleep", return_value=None),
            ):
                await mgr._run_vpn_session(
                    session_id=sid2,
                    chrome_path="/usr/bin/chromium",
                    provider="surfshark",
                    start_url="https://my.surfshark.com/vpn/manual-setup/main/wireguard",
                    timeout=60,
                    headless=True,
                    vpn_profiles_dir=self.cfg.vpn_profiles_dir,
                    on_connected=_fake_on_connected,
                )

            self.assertEqual(os.path.abspath(launched_dirs[1]), os.path.abspath(saved_dir))
            self.assertEqual(mgr._sessions[sid2]["status"], "succeeded")
            self.assertTrue(acquire_vpn_profile("vpn_persist1", timeout=0.0))
            release_vpn_profile("vpn_persist1")

        asyncio.run(_run())

    def test_subscription_expiry_parsing_extraction_and_manual_patch(self):
        from unittest.mock import MagicMock
        from muse2api.vpn_providers import proton_get_info_http

        # 1. Timestamp and date parsing
        self.assertEqual(parse_subscription_expiry(1800000000), 1800000000)
        self.assertEqual(parse_subscription_expiry(1800000000000), 1800000000)
        self.assertEqual(parse_subscription_expiry("2028-12-31T23:59:59Z"), 1861919999)
        self.assertEqual(parse_subscription_expiry("2028-12-31"), 1861919999)
        self.assertIsNone(parse_subscription_expiry("not-a-date"))

        # 2. Surfshark subscription extraction across shapes
        parsed_ss = extract_surfshark_subscription(
            {
                "data": {
                    "subscription": {
                        "planName": "Surfshark One",
                        "status": "active",
                        "expiresAt": "2028-12-31T23:59:59Z",
                        "renewable": True,
                    }
                }
            },
            me_payload={"email": "one@surf.test"},
        )
        self.assertEqual(parsed_ss["subscription_expires_at"], 1861919999)
        self.assertIs(parsed_ss["subscription_renew"], True)
        self.assertEqual(parsed_ss["plan"], "Surfshark One")
        self.assertEqual(parsed_ss["email"], "one@surf.test")

        # 3. Proton HTTP info reads /api/payments/v5/subscription PeriodEnd and Renew
        resp_v2 = MagicMock(status_code=200)
        resp_v2.json.return_value = {"VPN": {"MaxConnect": 10, "MaxTier": 2, "PlanTitle": "VPN Plus", "Name": "u"}}
        resp_user = MagicMock(status_code=200)
        resp_user.json.return_value = {"User": {"Email": "u@proton.me"}}
        resp_certs = MagicMock(status_code=200)
        resp_certs.json.return_value = {"Certificates": []}
        resp_sub = MagicMock(status_code=200)
        resp_sub.json.return_value = {
            "Subscriptions": [
                {"PeriodEnd": 1820000000, "Renew": 0, "Plans": [{"Name": "vpn2024", "Title": "VPN Plus"}]}
            ]
        }
        meta = {"api_origin": "https://account.protonvpn.com", "x_pm_uid": "u1", "x_pm_appversion": "web-vpn-settings@5.1"}
        with patch(
            "muse2api.vpn_providers.cffi_requests.get",
            side_effect=[resp_v2, resp_user, resp_certs, resp_sub],
        ):
            info = proton_get_info_http({"AUTH-u1": "ok"}, meta)
        self.assertEqual(info["subscriptionExpiresAt"], 1820000000)
        self.assertIs(info["subscriptionRenew"], False)
        self.assertEqual(info["subscriptionDelinquent"], 0)
        self.assertIsNone(info["subscriptionGraceEnd"])

        # 3b. Proton delinquent account with unpaid invoice uses DueTime + 14d grace instead of misleading 12m PeriodEnd
        due_ts = 1797567414
        resp_v2_del = MagicMock(status_code=200)
        resp_v2_del.json.return_value = {
            "Delinquent": 1,
            "VPN": {"MaxConnect": 11, "BrowserExtension": True, "MaxTier": 2, "PlanTitle": "VPN Plus", "Name": "u"},
        }
        resp_inv = MagicMock(status_code=200)
        resp_inv.json.return_value = {
            "Invoices": [
                {"ID": "1", "State": 0, "AmountDue": 5988, "AmountCharged": 0, "DueTime": due_ts, "CreateTime": due_ts}
            ]
        }
        with patch(
            "muse2api.vpn_providers.cffi_requests.get",
            side_effect=[resp_v2_del, resp_user, resp_certs, resp_sub, resp_inv],
        ):
            info_del = proton_get_info_http({"AUTH-u1": "ok"}, meta)
        self.assertEqual(info_del["subscriptionDelinquent"], 1)
        self.assertEqual(info_del["subscriptionGraceEnd"], due_ts + 14 * 86400)

        pt_del = self.mgr.upsert_account(
            provider="proton",
            label="PT Delinquent",
            cookies={"AUTH-u1": "ok"},
            meta=meta,
            subscription_expires_at=info_del["subscriptionExpiresAt"],
            subscription_renew=True,
            subscription_delinquent=info_del["subscriptionDelinquent"],
            subscription_grace_end=info_del["subscriptionGraceEnd"],
        )
        self.assertEqual(pt_del["subscription_delinquent"], 1)
        self.assertEqual(pt_del["subscription_expires_at"], due_ts + 14 * 86400)
        self.assertEqual(self.mgr.public_account(pt_del, [])["subscription_delinquent"], 1)

        # Once paid (Delinquent=0), sync restores normal PeriodEnd and clears delinquent flag.
        with patch(
            "muse2api.vpn_providers.proton_get_info_http",
            return_value=info,
        ):
            res_paid = self.mgr.sync_account(pt_del["id"])
        self.assertTrue(res_paid["ok"])
        after_paid = self.mgr.get_account(pt_del["id"])
        self.assertEqual(after_paid["subscription_delinquent"], 0)
        self.assertEqual(after_paid["subscription_expires_at"], 1820000000)
        self.mgr.delete_account(pt_del["id"])

        # 4. PATCH route updates manual expiry/note; auto-sync preserves manual date until cleared
        orig_pool = app.proxy_pool
        orig_vpn = app.vpn_accounts
        app.proxy_pool = self.pool
        app.vpn_accounts = self.mgr
        client = QueryClient(app.app, {"Authorization": "Bearer vpn-test-key"})
        try:
            acc = self.mgr.upsert_account(
                provider="surfshark",
                label="SS Sub",
                cookies={"ss": "ok"},
                subscription_expires_at=1800000000,
                subscription_renew=True,
            )

            async def _check_patch():
                import json as _json

                def _patch_req(path, payload):
                    return client.request(
                        "PATCH",
                        path,
                        body=_json.dumps(payload).encode("utf-8"),
                        headers={"content-type": "application/json"},
                    )

                r_bad = await _patch_req(
                    f"/admin/vpn-accounts/{acc['id']}",
                    {"subscription_expires_at": "invalid-date"},
                )
                self.assertEqual(r_bad.status_code, 400)

                r_ok = await _patch_req(
                    f"/admin/vpn-accounts/{acc['id']}",
                    {
                        "label": "SS Main 2028",
                        "subscription_expires_at": "2028-12-31",
                        "subscription_note": "Acc chinh chu",
                    },
                )
                self.assertEqual(r_ok.status_code, 200)
                va = r_ok.json()["vpn_account"]
                self.assertEqual(va["label"], "SS Main 2028")
                self.assertEqual(va["subscription_expires_at"], 1861919999)
                self.assertTrue(va["subscription_expires_manual"])
                self.assertEqual(va["subscription_note"], "Acc chinh chu")

                # Auto-sync must NOT overwrite manual expiry date.
                with (
                    patch("muse2api.vpn_providers.surfshark_list_keys_http", return_value=[{"id": "k1"}]),
                    patch(
                        "muse2api.vpn_providers.surfshark_get_subscription_http",
                        return_value={"subscription_expires_at": 1790000000, "subscription_renew": False},
                    ),
                ):
                    r_sync = await client.post(f"/admin/vpn-accounts/{acc['id']}/sync")
                self.assertEqual(r_sync.status_code, 200)
                va2 = r_sync.json()["vpn_accounts"][0]
                self.assertEqual(va2["subscription_expires_at"], 1861919999)
                self.assertIs(va2["subscription_renew"], False)

                # Clearing manual expiry resumes auto-sync updates.
                r_clr = await _patch_req(
                    f"/admin/vpn-accounts/{acc['id']}",
                    {"clear_subscription_expires_at": True},
                )
                self.assertEqual(r_clr.status_code, 200)
                self.assertIsNone(r_clr.json()["vpn_account"]["subscription_expires_at"])
                self.assertFalse(r_clr.json()["vpn_account"]["subscription_expires_manual"])

                with (
                    patch("muse2api.vpn_providers.surfshark_list_keys_http", return_value=[{"id": "k1"}]),
                    patch(
                        "muse2api.vpn_providers.surfshark_get_subscription_http",
                        return_value={"subscription_expires_at": 1810000000, "subscription_renew": True},
                    ),
                ):
                    r_sync2 = await client.post(f"/admin/vpn-accounts/{acc['id']}/sync")
                self.assertEqual(r_sync2.json()["vpn_accounts"][0]["subscription_expires_at"], 1810000000)

            asyncio.run(_check_patch())
        finally:
            app.proxy_pool = orig_pool
            app.vpn_accounts = orig_vpn

    def test_delete_vpn_auto_migrates_and_batch_delete_skips_busy(self):
        from muse2api.vpn_providers import build_surfshark_conf

        orig_pool = app.proxy_pool
        orig_vpn = app.vpn_accounts
        orig_accounts = list(app.store.accounts)
        orig_busy = set(app.ACCOUNT_POOL.busy_accounts)
        app.proxy_pool = self.pool
        app.vpn_accounts = self.mgr
        app.store.accounts = []
        app.ACCOUNT_POOL.busy_accounts.clear()
        client = QueryClient(app.app, {"Authorization": "Bearer vpn-test-key"})
        try:
            # Clean healthy fallback proxy outside the doomed VPN accounts.
            clean_px = app.proxy_pool.add_http_or_socks("http://198.51.100.77:8080", name="clean-fallback")
            clean_px["status"] = {"ok": True, "quality_ok": True, "latency_ms": 20}

            v1 = app.vpn_accounts.upsert_account(provider="surfshark", label="Exp 1", cookies={"c": "1"})
            v2 = app.vpn_accounts.upsert_account(provider="surfshark", label="Exp 2", cookies={"c": "2"})
            v3 = app.vpn_accounts.upsert_account(provider="surfshark", label="Busy 3", cookies={"c": "3"})

            p1 = app.proxy_pool.add_wireguard(
                build_surfshark_conf(_make_key(11), _make_key(12), "198.51.100.11:51820", "US 1", "k1"),
                name="wg-v1",
                vpn_account_id=v1["id"],
                vpn_provider="surfshark",
                sync_wiremux=False,
            )
            p1["status"] = {"ok": True, "quality_ok": True, "latency_ms": 10}
            p2 = app.proxy_pool.add_wireguard(
                build_surfshark_conf(_make_key(13), _make_key(14), "198.51.100.12:51820", "US 2", "k2"),
                name="wg-v2",
                vpn_account_id=v2["id"],
                vpn_provider="surfshark",
                sync_wiremux=False,
            )
            p2["status"] = {"ok": True, "quality_ok": True, "latency_ms": 10}
            p3 = app.proxy_pool.add_wireguard(
                build_surfshark_conf(_make_key(15), _make_key(16), "198.51.100.13:51820", "US 3", "k3"),
                name="wg-v3",
                vpn_account_id=v3["id"],
                vpn_provider="surfshark",
                sync_wiremux=False,
            )

            m1 = app.store.add_account({"hatch_sess": "s1"}, label="muse-1")
            app.store.update_account(m1["id"], proxy={"server": p1["server"]})
            m2 = app.store.add_account({"hatch_sess": "s2"}, label="muse-2")
            app.store.update_account(m2["id"], proxy={"server": p2["server"]})
            m3 = app.store.add_account({"hatch_sess": "s3"}, label="muse-3")
            app.store.update_account(m3["id"], proxy={"server": p3["server"]})
            app.ACCOUNT_POOL.busy_accounts.add(m3["id"])

            async def _run():
                # Batch delete v1, v2, v3 -> v1 & v2 deleted and m1/m2 both migrate to clean_px (never onto each other), v3 skipped busy.
                with patch.object(app.proxy_pool, "sync_wireguard_tunnels") as sync_mock:
                    r = await client.post(
                        "/admin/vpn-accounts/batch-delete",
                        json_data={"ids": [v1["id"], v2["id"], v3["id"]], "delete_proxies": True, "migrate_accounts": True},
                    )
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertEqual(body["deleted_accounts"], 2)
                self.assertEqual(body["deleted_proxies"], 2)
                self.assertEqual(body["migrated_count"], 2)
                self.assertEqual(body["disabled_count"], 0)
                self.assertEqual(body["unbound_count"], 0)
                self.assertEqual(body["skipped_busy"], ["Busy 3"])
                self.assertEqual(sync_mock.call_count, 1)
                self.assertEqual(app.store.get_account(m1["id"])["proxy"]["server"], clean_px["server"])
                self.assertTrue(app.store.get_account(m1["id"])["enabled"])
                self.assertEqual(app.store.get_account(m2["id"])["proxy"]["server"], clean_px["server"])
                self.assertTrue(app.store.get_account(m2["id"])["enabled"])
                self.assertEqual(app.store.get_account(m3["id"])["proxy"]["server"], p3["server"])

                # Release busy on m3, remove clean_px so no fallback exists -> single delete unbinds AND disables m3 to prevent direct IP leak.
                app.ACCOUNT_POOL.busy_accounts.discard(m3["id"])
                app.proxy_pool.delete_entry(clean_px["id"], sync_wiremux=False)
                with patch.object(app.proxy_pool, "sync_wireguard_tunnels") as sync_mock2:
                    r2 = await client.delete(f"/admin/vpn-accounts/{v3['id']}?delete_proxies=true&migrate_accounts=true&force=true")
                self.assertEqual(r2.status_code, 200)
                b2 = r2.json()
                self.assertEqual(b2["deleted_proxies"], 1)
                self.assertEqual(b2["migrated_count"], 0)
                self.assertEqual(b2["disabled_count"], 1)
                self.assertEqual(b2["unbound_count"], 1)
                self.assertEqual(sync_mock2.call_count, 1)
                m3_after = app.store.get_account(m3["id"])
                self.assertEqual(m3_after.get("proxy"), {})
                self.assertFalse(m3_after.get("enabled"))
                self.assertIn("no healthy fallback proxy", m3_after.get("note", ""))
                self.assertEqual(b2["vpn_accounts"], [])

                # Batch-deleting all remaining pool proxies never migrates onto a doomed peer and disables active accounts.
                hp1 = app.proxy_pool.add_http_or_socks("http://198.51.100.81:8080", name="hp-1")
                hp2 = app.proxy_pool.add_http_or_socks("http://198.51.100.82:8080", name="hp-2")
                app.store.update_account(m1["id"], enabled=True, proxy={"server": hp1["server"]})
                r_bdel = await client.post(
                    "/admin/proxies/batch",
                    json_data={"action": "delete", "ids": [hp1["id"], hp2["id"]], "force": True},
                )
                self.assertEqual(r_bdel.status_code, 200)
                bd = r_bdel.json()
                self.assertEqual(bd["deleted_count"], 2)
                self.assertEqual(bd["migrated_count"], 0)
                self.assertEqual(bd["disabled_count"], 1)
                self.assertEqual(bd["unbound_count"], 1)
                self.assertEqual(app.store.get_account(m1["id"]).get("proxy"), {})
                self.assertFalse(app.store.get_account(m1["id"]).get("enabled"))

            asyncio.run(_run())
        finally:
            app.ACCOUNT_POOL.busy_accounts.clear()
            app.ACCOUNT_POOL.busy_accounts.update(orig_busy)
            app.store.accounts = orig_accounts
            app.proxy_pool = orig_pool
            app.vpn_accounts = orig_vpn

    def test_batch_proxy_test_skips_disabled_wireguard_without_500(self):
        from muse2api.vpn_providers import build_surfshark_conf

        orig_pool = app.proxy_pool
        orig_vpn = app.vpn_accounts
        app.proxy_pool = self.pool
        app.vpn_accounts = self.mgr
        client = QueryClient(app.app, {"Authorization": "Bearer vpn-test-key"})
        try:
            wg_off = app.proxy_pool.add_wireguard(
                build_surfshark_conf(_make_key(21), _make_key(22), "198.51.100.21:51820", "US Off", "k-off"),
                name="wg-disabled",
                enabled=False,
                sync_wiremux=False,
            )
            hp_ok = app.proxy_pool.add_http_or_socks("http://198.51.100.22:8080", name="hp-enabled")

            async def _run():
                # Only disabled WG selected -> clean 400 instead of 500
                r_only_off = await client.post(
                    "/admin/proxies/batch",
                    json_data={"action": "test", "ids": [wg_off["id"]]},
                )
                self.assertEqual(r_only_off.status_code, 400)

                # Mixed selection -> skips disabled WG, tests enabled HTTP proxy cleanly
                fake_ok = {
                    "ok": True, "reachable": True, "quality_ok": True,
                    "quality_code": "ok", "exit_ip": "198.51.100.22",
                    "country": "US", "latency_ms": 25, "checked_at": 1700000000,
                    "error": "", "auto_disabled": False,
                }
                with patch.object(app.proxy_pool, "_probe_proxy", return_value=fake_ok):
                    r_mix = await client.post(
                        "/admin/proxies/batch",
                        json_data={"action": "test", "ids": [wg_off["id"], hp_ok["id"]]},
                    )
                self.assertEqual(r_mix.status_code, 200)
                body = r_mix.json()
                self.assertEqual(body["tested_count"], 1)
                self.assertEqual(body["ok_count"], 1)
                self.assertEqual(body["skipped_disabled"], 1)

            asyncio.run(_run())
        finally:
            app.proxy_pool = orig_pool
            app.vpn_accounts = orig_vpn

    def test_proton_partial_batch_syncs_created_tunnels_and_wraps_network_errors(self):
        from muse2api.vpn_providers import VpnProviderError

        acc = self.mgr.upsert_account(
            provider="proton",
            label="Proton Partial",
            account_email="p@example.com",
            max_tier=2,
            cookies={"AUTH-u1": "tok"},
            meta={"x_pm_uid": "u1", "x_pm_appversion": "web-vpn-settings@5.0.0"},
        )
        logicals = [
            {
                "Name": "US-NY#1", "ExitCountry": "US", "Tier": 2, "Status": 1, "Features": 0, "Score": 1.0, "Load": 10,
                "Servers": [{"EntryIP": "198.51.100.51", "X25519PublicKey": _make_key(51), "Status": 1, "Label": "1"}],
            },
            {
                "Name": "US-NY#2", "ExitCountry": "US", "Tier": 2, "Status": 1, "Features": 0, "Score": 2.0, "Load": 20,
                "Servers": [{"EntryIP": "198.51.100.52", "X25519PublicKey": _make_key(52), "Status": 1, "Label": "2"}],
            },
        ]
        cert_calls = {"n": 0}

        def _create_cert(*_args, **_kwargs):
            cert_calls["n"] += 1
            if cert_calls["n"] == 1:
                return {"SerialNumber": "1001"}
            raise VpnProviderError("Proton rate limited or blocked request (HTTP 429)", status_code=429)

        with (
            patch("muse2api.vpn_providers.proton_get_info_http", return_value={"maxTier": 2, "maxConnect": 10, "certsCount": 3, "username": "p@example.com", "planTitle": "Plus"}),
            patch("muse2api.vpn_providers.proton_fetch_logicals_http", return_value=logicals),
            patch("muse2api.vpn_providers.proton_create_cert_http", side_effect=_create_cert),
            patch.object(self.pool, "sync_wireguard_tunnels") as sync_mock,
        ):
            res = self.mgr.generate_from_saved_account(acc["id"], self.pool, count=2, countries=["US"])

        self.assertTrue(res["ok"])
        self.assertEqual(res["added_count"], 1)
        self.assertEqual(len(res["errors"]), 1)
        self.assertIn("429", res["errors"][0])
        sync_mock.assert_called_once()
        updated = self.mgr.get_account(acc["id"])
        self.assertEqual(updated["remote_keys_count"], 4)

        # Raw network error during sync_account is wrapped cleanly into ok=False instead of raising
        with patch("muse2api.vpn_providers.cffi_requests.get", side_effect=OSError("connection reset")):
            sync_res = self.mgr.sync_account(acc["id"])
        self.assertFalse(sync_res["ok"])
        self.assertFalse(sync_res["needs_reauth"])
        self.assertIn("connection reset", sync_res["error"])

    def test_vpn_connect_optional_proxy_modes_persistence_and_http_reuse(self):
        from unittest.mock import MagicMock
        from muse2api import guided_login
        from muse2api.vpn_providers import fetch_surfshark_clusters

        orig_pool = app.proxy_pool
        orig_vpn = app.vpn_accounts
        app.proxy_pool = self.pool
        app.vpn_accounts = self.mgr
        client = QueryClient(app.app, {"Authorization": "Bearer vpn-test-key"})

        try:
            # Pool proxies: one enabled DE proxy (not Muse geo, still valid for VPN login), one disabled, one unreachable.
            px_de = app.proxy_pool.add_http_or_socks("http://198.51.100.61:8080", name="de-vpn-login")
            px_de["status"] = {"ok": False, "reachable": True, "quality_ok": False, "country": "DE"}
            px_off = app.proxy_pool.add_http_or_socks("http://198.51.100.62:8080", name="off-px")
            px_off["enabled"] = False
            px_dead = app.proxy_pool.add_http_or_socks("http://198.51.100.63:8080", name="dead-px")
            px_dead["status"] = {"ok": False, "reachable": False}

            captured_calls: list[dict] = []

            async def _fake_start_vpn(**kwargs):
                captured_calls.append(kwargs)
                return {
                    "session_id": f"sess-{len(captured_calls)}",
                    "mode": "vpn",
                    "provider": kwargs["provider"],
                    "status": "starting",
                    "proxy": app.public_proxy(kwargs.get("proxy")),
                }

            async def _run():
                with (
                    patch("muse2api.app._vpn_login_available", return_value=True),
                    patch("muse2api.app.preflight_proxy", return_value=(True, "")),
                    patch.object(app.guided_login_manager, "start_vpn_session", side_effect=_fake_start_vpn),
                ):
                    # 1. Default direct connect passes proxy=None.
                    r1 = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={"provider": "surfshark", "auto_count": 0},
                    )
                    self.assertEqual(r1.status_code, 200)
                    self.assertIsNone(captured_calls[-1]["proxy"])

                    # 2. Custom SOCKS5 proxy URL splits creds, saves on connect, and redacts password in public API.
                    r2 = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={
                            "provider": "proton",
                            "label": "PT Proxied",
                            "auto_count": 0,
                            "proxy_mode": "proxy",
                            "proxy": {"server": "socks5://alice:s3cr3t@198.51.100.90:1080"},
                            "save_proxy": True,
                        },
                    )
                    self.assertEqual(r2.status_code, 200)
                    self.assertEqual(
                        captured_calls[-1]["proxy"],
                        {"server": "socks5://198.51.100.90:1080", "username": "alice", "password": "s3cr3t"},
                    )
                    self.assertEqual(r2.json()["proxy"], {"server": "socks5://198.51.100.90:1080", "username": "alice", "has_password": True})
                    self.assertNotIn("s3cr3t", str(r2.json()))

                    # Simulate successful login callback persisting account + proxy.
                    cb_res = await captured_calls[-1]["on_connected"](
                        bridge=None,
                        cookies={"AUTH-u9": "tok9"},
                        info={"username": "prox@proton.me", "planTitle": "VPN Plus", "maxConnect": 10, "maxTier": 2, "certsCount": 1},
                        meta={"x_pm_uid": "u9", "x_pm_appversion": "web-vpn-settings@5.1", "api_origin": "https://account.protonvpn.com"},
                        session={},
                    )
                    self.assertTrue(cb_res["ok"])
                    saved_vid = cb_res["vpn_account"]["id"]
                    self.assertEqual(
                        cb_res["vpn_account"]["proxy"],
                        {"server": "socks5://198.51.100.90:1080", "username": "alice", "has_password": True},
                    )
                    self.assertNotIn("s3cr3t", str(cb_res["vpn_account"]))
                    self.assertEqual(app.vpn_accounts.get_account(saved_vid)["proxy"]["password"], "s3cr3t")

                    # 3. Re-auth on saved account defaults to saved proxy when proxy_mode omitted.
                    r3 = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={"provider": "proton", "account_id": saved_vid, "auto_count": 0},
                    )
                    self.assertEqual(r3.status_code, 200)
                    self.assertEqual(captured_calls[-1]["proxy"]["server"], "socks5://198.51.100.90:1080")

                    # 4. Pool proxy works even if non-Muse country (DE), while disabled/unreachable pool proxies are rejected.
                    r_pool_ok = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={
                            "provider": "surfshark",
                            "auto_count": 0,
                            "proxy_mode": "proxy",
                            "proxy_pool_id": px_de["id"],
                            "save_proxy": False,
                        },
                    )
                    self.assertEqual(r_pool_ok.status_code, 200)
                    self.assertEqual(captured_calls[-1]["proxy"]["server"], px_de["server"])

                    r_pool_off = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={"provider": "surfshark", "proxy_mode": "proxy", "proxy_pool_id": px_off["id"]},
                    )
                    self.assertEqual(r_pool_off.status_code, 400)

                    r_pool_dead = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={"provider": "surfshark", "proxy_mode": "proxy", "proxy_pool_id": px_dead["id"]},
                    )
                    self.assertEqual(r_pool_dead.status_code, 400)

                    # 5. Switching an existing proxied VPN account back to default clears saved proxy after login.
                    r_clear = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={"provider": "proton", "account_id": saved_vid, "proxy_mode": "default", "save_proxy": True},
                    )
                    self.assertEqual(r_clear.status_code, 200)
                    self.assertIsNone(captured_calls[-1]["proxy"])
                    cb_clear = await captured_calls[-1]["on_connected"](
                        bridge=None,
                        cookies={"AUTH-u9": "tok9"},
                        info={"username": "prox@proton.me", "planTitle": "VPN Plus", "maxConnect": 10, "maxTier": 2, "certsCount": 1},
                        meta={"x_pm_uid": "u9", "x_pm_appversion": "web-vpn-settings@5.1", "api_origin": "https://account.protonvpn.com"},
                        session={},
                    )
                    self.assertIsNone(cb_clear["vpn_account"]["proxy"])
                    self.assertIsNone(app.vpn_accounts.get_account(saved_vid)["proxy"])

                    # Requesting proxy_mode="account" when no proxy is saved returns 400.
                    r_no_saved = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={"provider": "proton", "account_id": saved_vid, "proxy_mode": "account"},
                    )
                    self.assertEqual(r_no_saved.status_code, 400)

                    # 5b. PATCH allows setting, updating (preserving password), switching to pool proxy, and removing proxy directly.
                    import json as _json

                    def _patch_vpn(path, payload):
                        return client.request(
                            "PATCH",
                            path,
                            body=_json.dumps(payload).encode("utf-8"),
                            headers={"content-type": "application/json"},
                        )

                    # Set custom proxy via PATCH.
                    rp1 = await _patch_vpn(
                        f"/admin/vpn-accounts/{saved_vid}",
                        {"proxy": {"server": "socks5://bob:pw123@198.51.100.95:1080"}},
                    )
                    self.assertEqual(rp1.status_code, 200)
                    self.assertEqual(
                        rp1.json()["vpn_account"]["proxy"],
                        {"server": "socks5://198.51.100.95:1080", "username": "bob", "has_password": True},
                    )
                    self.assertNotIn("pw123", str(rp1.json()))

                    # Re-saving same server & username without password preserves saved password.
                    rp2 = await _patch_vpn(
                        f"/admin/vpn-accounts/{saved_vid}",
                        {"proxy": {"server": "socks5://198.51.100.95:1080", "username": "bob"}},
                    )
                    self.assertEqual(rp2.status_code, 200)
                    self.assertEqual(app.vpn_accounts.get_account(saved_vid)["proxy"]["password"], "pw123")

                    # Switch to pool proxy via PATCH (and stale last_error is cleared).
                    app.vpn_accounts.update_account(saved_vid, last_error="Old proxy failed")
                    rp3 = await _patch_vpn(
                        f"/admin/vpn-accounts/{saved_vid}",
                        {"proxy_pool_id": px_de["id"]},
                    )
                    self.assertEqual(rp3.status_code, 200)
                    self.assertEqual(rp3.json()["vpn_account"]["proxy"]["server"], px_de["server"])
                    self.assertEqual(rp3.json()["vpn_account"]["last_error"], "")

                    # Remove proxy via clear_proxy=True.
                    rp4 = await _patch_vpn(
                        f"/admin/vpn-accounts/{saved_vid}",
                        {"clear_proxy": True},
                    )
                    self.assertEqual(rp4.status_code, 200)
                    self.assertIsNone(rp4.json()["vpn_account"]["proxy"])
                    self.assertIsNone(app.vpn_accounts.get_account(saved_vid)["proxy"])

                    # Set proxy then remove via proxy=None.
                    await _patch_vpn(f"/admin/vpn-accounts/{saved_vid}", {"proxy_pool_id": px_de["id"]})
                    rp5 = await _patch_vpn(f"/admin/vpn-accounts/{saved_vid}", {"proxy": None})
                    self.assertEqual(rp5.status_code, 200)
                    self.assertIsNone(rp5.json()["vpn_account"]["proxy"])

            asyncio.run(_run())

            # 6. Saved proxy is routed through cffi_requests on sync_account and fetch_surfshark_clusters.
            ss_px = self.mgr.upsert_account(
                provider="surfshark",
                label="SS Prox",
                cookies={"ss": "ok"},
                proxy={"server": "http://198.51.100.70:8080", "username": "u", "password": "p"},
                set_proxy=True,
            )
            seen_proxies: list[dict | None] = []

            def _fake_cffi_get(url, **kwargs):
                seen_proxies.append(kwargs.get("proxies"))
                resp = MagicMock(status_code=200)
                if "clusters" in url:
                    resp.json.return_value = [
                        {"countryCode": "US", "connectionName": "us-nyc.prod.surfshark.com", "pubKey": _make_key(1)}
                    ]
                elif "public-keys" in url:
                    resp.json.return_value = [{"id": "k1"}]
                else:
                    resp.json.return_value = {}
                return resp

            with patch("muse2api.vpn_providers.cffi_requests.get", side_effect=_fake_cffi_get):
                sync_r = self.mgr.sync_account(ss_px["id"])
                clusters = fetch_surfshark_clusters(proxy=ss_px["proxy"])
            self.assertTrue(sync_r["ok"])
            self.assertEqual(len(clusters), 1)
            self.assertTrue(seen_proxies)
            for px in seen_proxies:
                self.assertEqual(px, {"http": "http://u:p@198.51.100.70:8080", "https": "http://u:p@198.51.100.70:8080"})

            # 7. Interactive VPN login and silent VPN profile refresh both pass --proxy-server via HTTPProxyRelay and close it.
            relay_closed = {"count": 0}

            class FakeRelay:
                def __init__(self, proxy):
                    self.proxy = proxy
                    self.url = "http://127.0.0.1:49152"

                def close(self):
                    relay_closed["count"] += 1

            class FakeProc:
                def poll(self):
                    return 0

                def wait(self, timeout=None):
                    return 0

            captured_extra_args: list[list[str] | None] = []

            def _fake_launch_fail(chrome_path, port, profile_dir, url, *, headless, extra_args=None):
                captured_extra_args.append(extra_args)
                return FakeProc(), None, ""

            pdir = self._make_saved_profile("vpn_prox_ref")
            with (
                patch.object(guided_login, "is_running_in_docker", return_value=False),
                patch.object(guided_login, "detect_chromium", return_value="/usr/bin/chromium"),
                patch.object(guided_login, "preflight_proxy", return_value=(True, "")),
                patch.object(guided_login, "HTTPProxyRelay", FakeRelay),
                patch.object(guided_login, "_launch_interactive_chromium", side_effect=_fake_launch_fail),
            ):
                guided_login.refresh_vpn_profile_session(
                    provider="surfshark",
                    vid="vpn_prox_ref",
                    profile_dir=pdir,
                    proxy={"server": "socks5://198.51.100.90:1080", "username": "", "password": ""},
                )
            self.assertIn("--proxy-server=http://127.0.0.1:49152", captured_extra_args[-1] or [])
            self.assertIn("--proxy-bypass-list=<-loopback>", captured_extra_args[-1] or [])
            self.assertEqual(relay_closed["count"], 1)

            mgr = guided_login.GuidedLoginManager()
            sid = "s_vpn_px"
            mgr._sessions[sid] = {
                "session_id": sid,
                "mode": "vpn",
                "provider": "proton",
                "status": "starting",
                "vpn_account_id": None,
                "auto_count": 0,
                "cancelled": False,
                "url": "https://account.protonvpn.com/downloads",
            }
            mgr._viewers[sid] = set()
            with (
                patch.object(guided_login, "HTTPProxyRelay", FakeRelay),
                patch.object(guided_login, "_launch_interactive_chromium", side_effect=_fake_launch_fail),
            ):
                asyncio.run(
                    mgr._run_vpn_session(
                        session_id=sid,
                        chrome_path="/usr/bin/chromium",
                        provider="proton",
                        start_url="https://account.protonvpn.com/downloads",
                        timeout=60,
                        headless=True,
                        vpn_profiles_dir=self.cfg.vpn_profiles_dir,
                        proxy={"server": "http://198.51.100.91:8080", "username": "", "password": ""},
                    )
                )
            self.assertIn("--proxy-server=http://127.0.0.1:49152", captured_extra_args[-1] or [])
            self.assertIn("--proxy-bypass-list=<-loopback>", captured_extra_args[-1] or [])
            self.assertEqual(relay_closed["count"], 2)
        finally:
            app.proxy_pool = orig_pool
            app.vpn_accounts = orig_vpn

    def test_vpn_proxy_failure_preflight_classification_refresh_and_pool_issues(self):
        import socket
        import threading
        from unittest.mock import MagicMock
        from muse2api import guided_login
        from muse2api.proxy import preflight_proxy

        def _serve_once(handler):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(2)
            port = srv.getsockname()[1]

            def _worker():
                try:
                    srv.settimeout(3.0)
                    conn, _ = srv.accept()
                    with conn:
                        conn.settimeout(3.0)
                        handler(conn)
                except OSError:
                    pass
                finally:
                    srv.close()

            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            return port, t

        # 1a. HTTP proxy CONNECT 200 succeeds.
        p_ok, t_ok = _serve_once(lambda c: (c.recv(1024), c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")))
        ok, err = preflight_proxy({"server": f"http://127.0.0.1:{p_ok}"}, "my.surfshark.com", 443, timeout=3.0)
        t_ok.join(timeout=2)
        self.assertTrue(ok)
        self.assertEqual(err, "")

        # 1b. HTTP proxy CONNECT 407 reports auth failure cleanly without leaking creds.
        p_407, t_407 = _serve_once(lambda c: (c.recv(1024), c.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")))
        ok, err = preflight_proxy(
            {"server": f"http://127.0.0.1:{p_407}", "username": "alice", "password": "secret-pw"},
            "my.surfshark.com",
            443,
            timeout=3.0,
        )
        t_407.join(timeout=2)
        self.assertFalse(ok)
        self.assertIn("407", err)
        self.assertNotIn("secret-pw", err)

        # 1c. SOCKS5 proxy bad credentials fails cleanly.
        def _socks_bad_auth(conn):
            conn.recv(3)
            conn.sendall(b"\x05\x02")
            conn.recv(64)
            conn.sendall(b"\x01\x01")

        p_s5, t_s5 = _serve_once(_socks_bad_auth)
        ok, err = preflight_proxy(
            {"server": f"socks5://127.0.0.1:{p_s5}", "username": "u", "password": "bad"},
            "account.protonvpn.com",
            443,
            timeout=3.0,
        )
        t_s5.join(timeout=2)
        self.assertFalse(ok)
        self.assertIn("SOCKS5", err)
        self.assertNotIn("bad", err)

        # 1d. Unreachable closed port fails cleanly.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tmp_s:
            tmp_s.bind(("127.0.0.1", 0))
            closed_port = tmp_s.getsockname()[1]
        ok, err = preflight_proxy({"server": f"http://127.0.0.1:{closed_port}"}, "my.surfshark.com", 443, timeout=1.5)
        self.assertFalse(ok)
        self.assertIn("unreachable", err.lower())

        # 2. Connect route rejects failing proxy before launching browser.
        orig_pool = app.proxy_pool
        orig_vpn = app.vpn_accounts
        app.proxy_pool = self.pool
        app.vpn_accounts = self.mgr
        client = QueryClient(app.app, {"Authorization": "Bearer vpn-test-key"})
        try:
            async def _check_connect_block():
                with (
                    patch("muse2api.app._vpn_login_available", return_value=True),
                    patch("muse2api.app.preflight_proxy", return_value=(False, "VPN proxy authentication failed (HTTP 407)")),
                    patch.object(app.guided_login_manager, "start_vpn_session") as start_mock,
                ):
                    r = await client.post(
                        "/admin/vpn-accounts/connect",
                        json_data={
                            "provider": "surfshark",
                            "proxy_mode": "proxy",
                            "proxy": {"server": "http://u:bad@198.51.100.10:8080"},
                        },
                    )
                self.assertEqual(r.status_code, 400)
                self.assertIn("407", r.json().get("detail", ""))
                self.assertEqual(start_mock.call_count, 0)

            asyncio.run(_check_connect_block())
        finally:
            app.proxy_pool = orig_pool
            app.vpn_accounts = orig_vpn

        # 3. Layer 1 HTTP proxy failure marks proxy_error=True, never needs_reauth, and redacts creds.
        acc = self.mgr.upsert_account(
            provider="surfshark",
            label="SS DeadPx",
            cookies={"ss": "ok"},
            proxy={"server": "http://198.51.100.88:8080", "username": "u", "password": "top-secret"},
            set_proxy=True,
        )
        self._make_saved_profile(acc["id"])
        with (
            patch(
                "muse2api.vpn_providers.cffi_requests.get",
                side_effect=OSError("Failed to connect to http://u:top-secret@198.51.100.88:8080"),
            ),
            patch.object(self.mgr, "_silent_browser_refresh") as ref_mock,
        ):
            r_sync = self.mgr.sync_account(acc["id"])
        self.assertFalse(r_sync["ok"])
        self.assertFalse(r_sync["needs_reauth"])
        self.assertTrue(r_sync.get("proxy_error"))
        self.assertEqual(ref_mock.call_count, 0)
        self.assertNotIn("top-secret", r_sync["error"])
        acc_after = self.mgr.get_account(acc["id"])
        self.assertEqual(acc_after["status"], "connected")
        self.assertEqual(self.mgr.public_account(acc_after, [])["proxy_issue"], "proxy_failed")

        # One-off reconnect via a different proxy (save_proxy=False) keeps proxy_error on the unchanged broken saved proxy.
        one_off = self.mgr.upsert_account(
            provider="surfshark",
            account_id=acc["id"],
            cookies={"ss": "ok_tmp"},
            proxy={"server": "http://198.51.100.77:8080", "username": "", "password": ""},
            set_proxy=False,
            status="connected",
            last_error="",
        )
        self.assertEqual(self.mgr.public_account(one_off, [])["proxy_issue"], "proxy_failed")

        # Re-auth succeeding via the saved proxy itself clears stale proxy_error flag.
        reauthed = self.mgr.upsert_account(
            provider="surfshark",
            account_id=acc["id"],
            cookies={"ss": "ok2"},
            proxy=acc["proxy"],
            set_proxy=False,
            status="connected",
            last_error="",
        )
        self.assertIsNone(self.mgr.public_account(reauthed, [])["proxy_issue"])

        # Non-JSON HTTP 200 on fetch_surfshark_clusters must NOT be misclassified as proxy_error.
        from muse2api.vpn_providers import fetch_surfshark_clusters

        bad_json_resp = MagicMock(status_code=200)
        bad_json_resp.json.side_effect = ValueError("not json")
        with patch("muse2api.vpn_providers.cffi_requests.get", return_value=bad_json_resp):
            with self.assertRaises(VpnProviderError) as ctx_json:
                fetch_surfshark_clusters(proxy=acc["proxy"])
        self.assertFalse(ctx_json.exception.proxy_error)

        # revoke_remote_keys_best_effort fails fast on first proxy error instead of retrying every key.
        del_calls = {"n": 0}

        def _fail_del(*_args, **_kwargs):
            del_calls["n"] += 1
            raise OSError("proxy dead")

        with patch("muse2api.vpn_providers.cffi_requests.delete", side_effect=_fail_del):
            revoked = self.mgr.revoke_remote_keys_best_effort(self.mgr.get_account(acc["id"]), ["k1", "k2", "k3", "k4"])
        self.assertEqual(revoked, 0)
        self.assertEqual(del_calls["n"], 1)

        # 4. Layer 2 silent browser refresh short-circuits on dead proxy without spawning Chrome or marking needs_reauth.
        pdir = self.mgr.profile_dir_for(acc["id"])
        with (
            patch.object(guided_login, "is_running_in_docker", return_value=False),
            patch.object(guided_login, "detect_chromium", return_value="/usr/bin/chromium"),
            patch.object(guided_login, "preflight_proxy", return_value=(False, "VPN proxy unreachable, check address or switch proxy")),
            patch.object(guided_login, "_launch_interactive_chromium") as launch_mock,
        ):
            ref_out = guided_login.refresh_vpn_profile_session(
                provider="surfshark",
                vid=acc["id"],
                profile_dir=pdir,
                proxy=acc["proxy"],
            )
        self.assertFalse(ref_out["ok"])
        self.assertFalse(ref_out["needs_reauth"])
        self.assertTrue(ref_out["proxy_error"])
        self.assertEqual(launch_mock.call_count, 0)

        # Even if Layer 1 got 401 first, a Layer 2 proxy failure must NOT flip account to needs_reauth.
        with (
            patch(
                "muse2api.vpn_providers.surfshark_list_keys_http",
                side_effect=VpnProviderError("Surfshark session expired", needs_reauth=True, status_code=401),
            ),
            patch.object(self.mgr, "_silent_browser_refresh", return_value=ref_out),
        ):
            r_l2_px = self.mgr.sync_account(acc["id"])
        self.assertFalse(r_l2_px["ok"])
        self.assertFalse(r_l2_px["needs_reauth"])
        self.assertTrue(r_l2_px.get("proxy_error"))
        self.assertEqual(self.mgr.get_account(acc["id"])["status"], "connected")

        # 5. Pool proxy lifecycle issues (disabled, unreachable, deleted) surface in public_account().
        px_pool = self.pool.add_http_or_socks("http://198.51.100.99:8080", name="pool-src")
        pt_pool = self.mgr.upsert_account(
            provider="proton",
            label="PT Pool",
            cookies={"AUTH-p": "ok"},
            proxy={"server": px_pool["server"], "username": "", "password": ""},
            proxy_pool_id=px_pool["id"],
            set_proxy=True,
        )
        self.assertIsNone(self.mgr.public_account(pt_pool, self.pool.entries)["proxy_issue"])

        px_pool["enabled"] = False
        self.assertEqual(self.mgr.public_account(pt_pool, self.pool.entries)["proxy_issue"], "pool_disabled")

        px_pool["enabled"] = True
        px_pool["status"] = {"ok": False, "reachable": False}
        self.assertEqual(self.mgr.public_account(pt_pool, self.pool.entries)["proxy_issue"], "pool_unreachable")

        self.pool.delete_entry(px_pool["id"], sync_wiremux=False)
        self.assertEqual(self.mgr.public_account(pt_pool, self.pool.entries)["proxy_issue"], "pool_deleted")

        # Clearing proxy clears proxy_issue and proxy_error cleanly.
        cleared = self.mgr.patch_account(pt_pool["id"], proxy=None, set_proxy=True)
        self.assertIsNone(self.mgr.public_account(cleared, self.pool.entries)["proxy_issue"])


if __name__ == "__main__":
    unittest.main()
