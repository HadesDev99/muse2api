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
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-guided-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="guided-test-key",
)

import app  # noqa: E402
import guided_login  # noqa: E402
from guided_login import GuidedLoginManager, extract_muse_cookies, is_muse_page_url  # noqa: E402
from proxy import HTTPProxyRelay  # noqa: E402
import store as store_mod  # noqa: E402
from store import Store  # noqa: E402
from test_media_delete import Client  # noqa: E402


def _load_get_muse_cookie():
    spec = importlib.util.spec_from_file_location(
        "get_muse_cookie", str(ROOT / "tools" / "get_muse_cookie.py")
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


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
                    proxy={"server": "http://127.0.0.1:8888", "username": "u", "password": "pw"},
                    save_proxy=True,
                )

        asyncio.run(run())
        self.assertEqual(len(created_relays), 1)
        self.assertTrue(created_relays[0].closed)
        self.assertEqual(len(launched_cmds), 1)
        cmd = launched_cmds[0]
        self.assertIn(f"--proxy-server={created_relays[0].url}", cmd)
        self.assertIn("--proxy-bypass-list=<-loopback>", cmd)
        self.assertNotIn("pw", " ".join(cmd))

    def test_get_muse_cookie_parse_proxy_arg(self):
        mod = _load_get_muse_cookie()
        self.assertIsNone(mod.parse_proxy_arg(""))
        self.assertEqual(
            mod.parse_proxy_arg("socks5://u1:p1@proxy.example.com:1080"),
            {"server": "socks5://proxy.example.com:1080", "username": "u1", "password": "p1"},
        )
        self.assertEqual(
            mod.parse_proxy_arg("http://127.0.0.1:8080"),
            {"server": "http://127.0.0.1:8080", "username": "", "password": ""},
        )
        with self.assertRaises(ValueError):
            mod.parse_proxy_arg("ftp://bad.example.com:21")


if __name__ == "__main__":
    unittest.main(verbosity=2)
