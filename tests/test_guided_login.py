"""Offline unit tests for guided_login and FastAPI guided login routes."""
import asyncio
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-guided-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="guided-test-key",
)

from muse2api import app  # noqa: E402
from muse2api import guided_login  # noqa: E402
from muse2api.guided_login import GuidedLoginManager, extract_muse_cookies, is_muse_page_url  # noqa: E402
from muse2api.proxy import HTTPProxyRelay  # noqa: E402
from muse2api import store as store_mod  # noqa: E402
from muse2api.store import Store  # noqa: E402
from test_media_delete import Client  # noqa: E402


class GuidedLoginTests(unittest.TestCase):
    def test_extract_muse_cookies_filters_domain_and_requires_hatch_sess(self):
        cookies, exp, ok = extract_muse_cookies([
            {"name": "other", "value": "1", "domain": ".google.com", "expires": 1900000000},
            {"name": "hatch_vml", "value": "vml-1", "domain": ".muse.ai", "expires": 1900000100.9},
        ])
        self.assertFalse(ok)
        self.assertNotIn("other", cookies)
        self.assertEqual(cookies, {"hatch_vml": "vml-1"})
        self.assertEqual(exp, {"hatch_vml": 1900000100})

        cookies2, exp2, ok2 = extract_muse_cookies([
            {"name": "hatch_sess", "value": "sess-ok", "domain": "muse.ai", "expires": 1900000200},
            {"name": "hatch_sess", "value": "dup-ignored", "domain": ".muse.ai", "expires": 1900000300},
            {"name": "hatch_vml", "value": "vml-2", "domain": "app.muse.ai", "expires": -1},
        ])
        self.assertTrue(ok2)
        self.assertEqual(cookies2, {"hatch_sess": "sess-ok", "hatch_vml": "vml-2"})
        self.assertEqual(exp2, {"hatch_sess": 1900000200})

    def test_is_muse_page_url(self):
        self.assertTrue(is_muse_page_url("https://muse.ai/"))
        self.assertTrue(is_muse_page_url("https://app.muse.ai/chat"))
        self.assertFalse(is_muse_page_url("https://accounts.google.com/signin"))
        self.assertFalse(is_muse_page_url("about:blank"))

    def test_persist_cookies_creates_and_updates_account(self):
        store = Store(app.CFG)
        store.accounts = []
        acc, updated = GuidedLoginManager._persist_cookies(
            store=store,
            cookies={"hatch_sess": "s1", "hatch_vml": "v1"},
            cookies_exp={"hatch_vml": 1900000000},
            label="guided-01",
        )
        self.assertFalse(updated)
        self.assertEqual(acc["label"], "guided-01")
        self.assertEqual(acc["cookies"]["hatch_sess"], "s1")

        acc2, updated2 = GuidedLoginManager._persist_cookies(
            store=store,
            cookies={"hatch_sess": "s2", "hatch_vml": "v2"},
            cookies_exp={"hatch_vml": 1900005000},
            account_id=acc["id"],
        )
        self.assertTrue(updated2)
        self.assertEqual(acc2["id"], acc["id"])
        self.assertEqual(acc2["cookies"]["hatch_sess"], "s2")
        self.assertEqual(acc2["expires_at"], 1900005000)

    def test_verify_session_token_and_routes_auth(self):
        mgr = GuidedLoginManager()
        mgr._secrets["sid1"] = "secret-tok"
        self.assertTrue(mgr.verify_session_token("sid1", "secret-tok"))
        self.assertFalse(mgr.verify_session_token("sid1", "wrong"))
        self.assertFalse(mgr.verify_session_token("missing", "secret-tok"))

        async def check():
            async with Client(app.app, {}) as client:
                r = await client.request("GET", "/admin/guided-login/capabilities")
                self.assertEqual(r.status_code, 401)
                r = await client.request(
                    "GET",
                    "/admin/guided-login/capabilities",
                    headers={"Authorization": "Bearer guided-test-key"},
                )
                self.assertEqual(r.status_code, 200)
                r = await client.request("GET", "/guided-login/sid1?token=bad")
                self.assertEqual(r.status_code, 403)
                with patch.object(app.guided_login_manager, "verify_session_token", return_value=True):
                    r = await client.request("GET", "/guided-login/sid1?token=good")
                    self.assertEqual(r.status_code, 200)
                    self.assertIn("muse2api", r.body.decode("utf-8"))

        asyncio.run(check())

    def test_persist_cookies_saves_proxy_only_when_requested(self):
        store = Store(app.CFG)
        store.accounts = []
        proxy_cfg = {"server": "socks5://127.0.0.1:1080", "username": "u1", "password": "secret"}

        acc1, updated1 = GuidedLoginManager._persist_cookies(
            store=store,
            cookies={"hatch_sess": "s1"},
            cookies_exp={},
            label="with-proxy",
            proxy=proxy_cfg,
            save_proxy=True,
        )
        self.assertFalse(updated1)
        self.assertEqual(store.get_account(acc1["id"])["proxy"], proxy_cfg)

        acc2, updated2 = GuidedLoginManager._persist_cookies(
            store=store,
            cookies={"hatch_sess": "s2"},
            cookies_exp={},
            label="temp-proxy-only",
            proxy=proxy_cfg,
            save_proxy=False,
        )
        self.assertFalse(updated2)
        self.assertFalse(store.get_account(acc2["id"]).get("proxy"))

        # Renewing existing account: save_proxy=False preserves existing proxy, save_proxy=True updates it
        acc2_keep, updated2_keep = GuidedLoginManager._persist_cookies(
            store=store,
            cookies={"hatch_sess": "s2b"},
            cookies_exp={},
            account_id=acc1["id"],
            proxy={"server": "http://127.0.0.1:8080", "username": "", "password": ""},
            save_proxy=False,
        )
        self.assertTrue(updated2_keep)
        self.assertEqual(acc2_keep["proxy"], proxy_cfg)

        new_proxy = {"server": "http://127.0.0.1:8080", "username": "u2", "password": "pw2"}
        acc1_upd, updated1_upd = GuidedLoginManager._persist_cookies(
            store=store,
            cookies={"hatch_sess": "s1b"},
            cookies_exp={},
            account_id=acc1["id"],
            proxy=new_proxy,
            save_proxy=True,
        )
        self.assertTrue(updated1_upd)
        self.assertEqual(acc1_upd["proxy"], new_proxy)

    def test_guided_login_start_proxy_modes_and_redaction(self):
        saved_accounts = copy.deepcopy(app.store.accounts)
        try:
            app.store.accounts = []
            saved_proxy = {"server": "socks5://proxy.example.com:1080", "username": "u1", "password": "secret"}
            acc_with_proxy = app.store.add_account({"hatch_sess": "s-with"}, label="acc-proxy")
            app.store.update_account(acc_with_proxy["id"], proxy=saved_proxy)
            acc_no_proxy = app.store.add_account({"hatch_sess": "s-none"}, label="acc-direct")

            async def check():
                async with Client(app.app, {"Authorization": "Bearer guided-test-key"}) as client:
                    # 1. Reject invalid proxy URL
                    r = await client.post("/admin/guided-login/start", json_data={
                        "proxy_mode": "proxy",
                        "proxy": {"server": "ftp://bad.example.com:21"},
                    })
                    self.assertIn(r.status_code, (400, 422))

                    # 2. Reject proxy_mode="account" when account has no saved proxy
                    r = await client.post("/admin/guided-login/start", json_data={
                        "account_id": acc_no_proxy["id"],
                        "proxy_mode": "account",
                    })
                    self.assertEqual(r.status_code, 400)

                    # 3. Real GuidedLoginManager.start_session with _run_session stubbed: account proxy + password redaction
                    calls = []

                    async def fake_run_session(self_mgr, **kwargs):
                        calls.append(kwargs)

                    with patch.object(GuidedLoginManager, "_run_session", new=fake_run_session):
                        r = await client.post("/admin/guided-login/start", json_data={
                            "account_id": acc_with_proxy["id"],
                            "proxy_mode": "account",
                        })
                        self.assertEqual(r.status_code, 200)
                        body = r.json()
                        self.assertEqual(body["proxy"], {
                            "server": "socks5://proxy.example.com:1080",
                            "username": "u1",
                            "has_password": True,
                        })
                        self.assertNotIn("secret", json.dumps(body))
                        self.assertEqual(body["save_proxy"], False)
                        await asyncio.sleep(0)
                        self.assertEqual(calls[-1]["proxy"], saved_proxy)
                        self.assertEqual(calls[-1]["save_proxy"], False)

                        # 4. Pasted proxy URL with credentials
                        r2 = await client.post("/admin/guided-login/start", json_data={
                            "label": "new-via-proxy",
                            "proxy_mode": "proxy",
                            "proxy": {"server": "socks5://user:pasted-pw@proxy.example.com:1080"},
                            "save_proxy": True,
                        })
                        self.assertEqual(r2.status_code, 200)
                        body2 = r2.json()
                        self.assertEqual(body2["proxy"], {
                            "server": "socks5://proxy.example.com:1080",
                            "username": "user",
                            "has_password": True,
                        })
                        self.assertNotIn("pasted-pw", json.dumps(body2))
                        self.assertEqual(body2["save_proxy"], True)
                        await asyncio.sleep(0)
                        self.assertEqual(calls[-1]["proxy"], {
                            "server": "socks5://proxy.example.com:1080",
                            "username": "user",
                            "password": "pasted-pw",
                        })
                        self.assertEqual(calls[-1]["save_proxy"], True)

            asyncio.run(check())
        finally:
            app.store.accounts = saved_accounts
            store_mod._write(app.store.cfg.accounts_file, saved_accounts)

    def test_run_session_launches_chromium_with_proxy_relay_and_closes_relay(self):
        mgr = GuidedLoginManager()
        sid = "sidproxy1"
        mgr._sessions[sid] = {
            "session_id": sid,
            "status": "starting",
            "cancelled": False,
            "url": guided_login.MUSE_LOGIN_URL,
        }
        launched_cmds = []
        created_relays = []

        class FakeProc:
            pid = 999999

            def poll(self):
                return 1

            def wait(self, timeout=None):
                return 1

            def terminate(self):
                pass

            def kill(self):
                pass

        orig_relay_cls = HTTPProxyRelay

        def relay_factory(proxy):
            relay = orig_relay_cls(proxy)
            created_relays.append(relay)
            return relay

        def fake_popen(cmd, **_kwargs):
            launched_cmds.append(list(cmd))
            return FakeProc()

        async def run():
            with patch.object(guided_login, "HTTPProxyRelay", side_effect=relay_factory), \
                 patch.object(guided_login.subprocess, "Popen", side_effect=fake_popen):
                await mgr._run_session(
                    session_id=sid,
                    chrome_path="/usr/bin/chromium",
                    store=app.store,
                    label="p",
                    account_id="",
                    timeout=30,
                    headless=True,
                    proxy={"server": "http://127.0.0.1:8888", "username": "u", "password": "proxy-secret-pw"},
                    save_proxy=True,
                )

        asyncio.run(run())
        self.assertEqual(len(created_relays), 1)
        self.assertTrue(created_relays[0].closed)
        self.assertEqual(len(launched_cmds), 1)
        cmd = launched_cmds[0]
        self.assertIn(f"--proxy-server={created_relays[0].url}", cmd)
        self.assertIn("--proxy-bypass-list=<-loopback>", cmd)
        self.assertNotIn("proxy-secret-pw", " ".join(cmd))

    def test_build_seed_cookies_handles_host_prefix_and_ephemeral(self):
        seeded = guided_login.build_seed_cookies(
            {
                "hatch_sess": "sess-1",
                "__Host-hatch_one_tap": "ot-1",
                "hatch_native_auth_temp": "drop-me",
            },
            {"hatch_sess": 1900000000},
        )
        names = [c["name"] for c in seeded]
        self.assertNotIn("hatch_native_auth_temp", names)
        ot_items = [c for c in seeded if c["name"] == "__Host-hatch_one_tap"]
        self.assertEqual(len(ot_items), 1)
        self.assertNotIn("domain", ot_items[0])
        self.assertEqual(ot_items[0]["url"], "https://muse.ai/")
        self.assertTrue(ot_items[0]["httpOnly"])
        sess_items = [c for c in seeded if c["name"] == "hatch_sess"]
        self.assertEqual({c["domain"] for c in sess_items}, {".muse.ai", "muse.ai"})

    def test_open_account_browser_route_and_cookie_sync(self):
        saved_accounts = copy.deepcopy(app.store.accounts)
        try:
            app.store.accounts = []
            saved_proxy = {"server": "http://127.0.0.1:18816", "username": "u", "password": "secret-pw"}
            acc = app.store.add_account(
                {"hatch_sess": "sess-init", "__Host-hatch_one_tap": "ot-keep"},
                label="browse@sc.us",
            )
            app.store.update_account(acc["id"], proxy=saved_proxy)

            calls = []

            async def fake_run_session(self_mgr, **kwargs):
                calls.append(kwargs)

            async def check():
                async with Client(app.app, {"Authorization": "Bearer guided-test-key"}) as client:
                    r404 = await client.post("/admin/accounts/does-not-exist/open-browser", json_data={})
                    self.assertEqual(r404.status_code, 404)

                    r400 = await client.post(
                        f"/admin/accounts/{acc['id']}/open-browser",
                        json_data={"start_url": "http://insecure.example.com"},
                    )
                    self.assertEqual(r400.status_code, 400)

                    with patch.object(GuidedLoginManager, "_run_session", new=fake_run_session):
                        r = await client.post(f"/admin/accounts/{acc['id']}/open-browser", json_data={})
                        self.assertEqual(r.status_code, 200, r.body)
                        body = r.json()
                        self.assertEqual(body["mode"], "browse")
                        self.assertEqual(body["account_id"], acc["id"])
                        self.assertEqual(body["label"], "browse@sc.us")
                        self.assertEqual(body["proxy"]["server"], "http://127.0.0.1:18816")
                        self.assertNotIn("secret-pw", json.dumps(body))
                        self.assertNotIn("sess-init", json.dumps(body))
                        await asyncio.sleep(0)
                        self.assertEqual(calls[-1]["mode"], "browse")
                        self.assertEqual(calls[-1]["proxy"], saved_proxy)
                        self.assertEqual(calls[-1]["initial_cookies"]["hatch_sess"], "sess-init")

                        # Test sync_session_cookies preserves companion cookies on same session and rejects empty
                        sid = body["session_id"]

                        class FakeClient:
                            def __init__(self, cookie_list):
                                self.cookie_list = cookie_list

                            def call(self, method):
                                assert method == "Storage.getCookies"
                                return {"cookies": self.cookie_list}

                        app.guided_login_manager._clients[sid] = FakeClient([])
                        bad = await app.guided_login_manager.sync_session_cookies(sid, close_after=False)
                        self.assertFalse(bad["ok"])
                        self.assertEqual(app.store.get_account(acc["id"])["cookies"]["hatch_sess"], "sess-init")

                        app.guided_login_manager._clients[sid] = FakeClient([
                            {"name": "hatch_sess", "value": "sess-init", "domain": ".muse.ai", "expires": 1900000500},
                            {"name": "hatch_vml", "value": "vml-fresh", "domain": ".muse.ai", "expires": 1900000600},
                        ])
                        ok_sync = await app.guided_login_manager.sync_session_cookies(sid, close_after=True)
                        self.assertTrue(ok_sync["ok"])
                        self.assertTrue(ok_sync["closed"])
                        updated = app.store.get_account(acc["id"])
                        self.assertEqual(updated["cookies"]["hatch_vml"], "vml-fresh")
                        self.assertEqual(updated["cookies"]["__Host-hatch_one_tap"], "ot-keep")
                        self.assertEqual(app.guided_login_manager.get_status(sid)["status"], "succeeded")

            asyncio.run(check())
        finally:
            app.store.accounts = saved_accounts
            store_mod._write(app.store.cfg.accounts_file, saved_accounts)

    def test_run_session_uses_temp_xvfb_in_docker_and_cleans_up(self):
        mgr = GuidedLoginManager()
        sid = "sidxvfb1"
        mgr._sessions[sid] = {
            "session_id": sid,
            "status": "starting",
            "cancelled": False,
            "url": guided_login.MUSE_LOGIN_URL,
        }
        launched = []
        terminated = []

        class FakeProc:
            def __init__(self, pid):
                self.pid = pid

            def poll(self):
                return 1

            def wait(self, timeout=None):
                return 1

            def terminate(self):
                pass

            def kill(self):
                pass

        fake_xvfb = FakeProc(888881)

        def fake_popen(cmd, **kwargs):
            launched.append((list(cmd), dict(kwargs)))
            return FakeProc(888882)

        def fake_term(proc):
            terminated.append(proc.pid)

        async def run():
            with (
                patch.object(guided_login, "is_running_in_docker", return_value=True),
                patch.object(guided_login, "_start_temp_xvfb", return_value=(fake_xvfb, ":67")),
                patch.object(guided_login.subprocess, "Popen", side_effect=fake_popen),
                patch.object(guided_login, "_terminate_process", side_effect=fake_term),
            ):
                await mgr._run_session(
                    session_id=sid,
                    chrome_path="/usr/bin/chromium",
                    store=app.store,
                    label="xvfb-test",
                    account_id="",
                    timeout=30,
                    headless=True,
                )

        asyncio.run(run())
        self.assertEqual(len(launched), 1)
        cmd, kwargs = launched[0]
        self.assertNotIn("--headless=new", cmd)
        self.assertIn("--no-sandbox", cmd)
        self.assertEqual((kwargs.get("env") or {}).get("DISPLAY"), ":67")
        self.assertIn(888881, terminated)

    def test_detach_last_viewer_auto_closes_headless_session_after_grace(self):
        class FakeWS:
            async def send_text(self, text):
                pass

        async def run():
            mgr = GuidedLoginManager()
            mgr.VIEWER_DISCONNECT_GRACE_SEC = 0.05

            # 1. Headless browse session auto-cancels after last viewer closes tab
            sid1 = "browseclose1"
            mgr._sessions[sid1] = {
                "session_id": sid1,
                "mode": "browse",
                "status": "browsing",
                "headless": True,
                "cancelled": False,
            }
            ws1 = FakeWS()
            await mgr.attach_viewer(sid1, ws1)
            mgr.detach_viewer(sid1, ws1)
            await asyncio.sleep(0.09)
            self.assertTrue(mgr._sessions[sid1]["cancelled"])
            self.assertEqual(mgr._sessions[sid1]["status"], "cancelled")

            # 2. Reconnecting within grace window (e.g. F5 reload) keeps session alive
            sid2 = "browsereload"
            mgr._sessions[sid2] = {
                "session_id": sid2,
                "mode": "browse",
                "status": "browsing",
                "headless": True,
                "cancelled": False,
            }
            ws2a, ws2b = FakeWS(), FakeWS()
            await mgr.attach_viewer(sid2, ws2a)
            mgr.detach_viewer(sid2, ws2a)
            await asyncio.sleep(0.02)
            await mgr.attach_viewer(sid2, ws2b)
            await asyncio.sleep(0.06)
            self.assertFalse(mgr._sessions[sid2]["cancelled"])
            self.assertEqual(mgr._sessions[sid2]["status"], "browsing")

            # 3. Non-headless desktop window and provisioning sessions are not cancelled on tab close
            for sid, state in (
                ("desktopwin", {"mode": "vpn", "status": "waiting_login", "headless": False, "cancelled": False}),
                ("vpnprov", {"mode": "vpn", "status": "provisioning", "headless": True, "cancelled": False}),
            ):
                mgr._sessions[sid] = {"session_id": sid, **state}
                ws = FakeWS()
                await mgr.attach_viewer(sid, ws)
                mgr.detach_viewer(sid, ws)
            await asyncio.sleep(0.08)
            self.assertFalse(mgr._sessions["desktopwin"]["cancelled"])
            self.assertFalse(mgr._sessions["vpnprov"]["cancelled"])

        asyncio.run(run())

    def test_concurrent_login_sessions_allowed_and_capped(self):
        async def run():
            mgr = GuidedLoginManager()
            store = Store(app.CFG)
            store.accounts = []
            gate = asyncio.Event()

            async def fake_run_session(**kwargs):
                sid = kwargs["session_id"]
                mgr._sessions[sid]["status"] = "waiting_login"
                try:
                    await gate.wait()
                except asyncio.CancelledError:
                    mgr._sessions[sid]["status"] = "cancelled"
                    raise

            with patch.object(GuidedLoginManager, "get_capabilities", return_value={"available": True, "chrome_path": "/bin/true"}), \
                 patch.object(mgr, "_run_session", side_effect=fake_run_session):
                s1 = await mgr.start_session(store=store, label="p1", allow_concurrent=True)
                s2 = await mgr.start_session(store=store, label="p2", allow_concurrent=True)
                await asyncio.sleep(0.02)
                self.assertEqual(mgr.get_status(s1["session_id"])["status"], "waiting_login")
                self.assertEqual(mgr.get_status(s2["session_id"])["status"], "waiting_login")

                # Manual single-window guided login cancels older manual sessions, not concurrent auto-import sessions.
                m1 = await mgr.start_session(store=store, label="manual-1", allow_concurrent=False)
                m2 = await mgr.start_session(store=store, label="manual-2", allow_concurrent=False)
                await asyncio.sleep(0.02)
                self.assertEqual(mgr.get_status(m1["session_id"])["status"], "cancelled")
                self.assertEqual(mgr.get_status(m2["session_id"])["status"], "waiting_login")
                self.assertEqual(mgr.get_status(s1["session_id"])["status"], "waiting_login")
                self.assertEqual(mgr.get_status(s2["session_id"])["status"], "waiting_login")

                # Concurrent login cap is enforced cleanly.
                extra_ids = []
                while mgr.active_session_count() < 10:
                    sx = await mgr.start_session(store=store, label=f"px-{len(extra_ids)}", allow_concurrent=True)
                    extra_ids.append(sx["session_id"])
                with self.assertRaises(RuntimeError):
                    await mgr.start_session(store=store, label="overflow", allow_concurrent=True)

                gate.set()
                for sid in [s1["session_id"], s2["session_id"], m2["session_id"], *extra_ids]:
                    await mgr.cancel_session(sid)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
