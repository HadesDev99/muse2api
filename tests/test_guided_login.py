"""Offline unit tests for guided_login and FastAPI guided login routes."""
import asyncio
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
from guided_login import GuidedLoginManager, extract_muse_cookies, is_muse_page_url  # noqa: E402
from store import Store  # noqa: E402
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
