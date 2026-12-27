"""Offline regressions for detecting checkpointed, banned, age-gated, waitlist, and VM-disabled Muse accounts."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HOME = tempfile.TemporaryDirectory(prefix="muse-block-detect-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="test-only",
)
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from muse2api import app  # noqa: E402
from muse2api.auto_import import AutoImportManager, ParsedCredential  # noqa: E402
from muse2api.engine import MuseAuthError, MuseEngine  # noqa: E402
from muse2api.noise_client import NoiseClient  # noqa: E402
from muse2api.proxy_pool import ProxyPoolManager  # noqa: E402
from muse2api.store import Store  # noqa: E402


def _resp(status: int, payload=None, *, headers: dict | None = None, text: str = ""):
    def _json():
        if isinstance(payload, Exception):
            raise payload
        if payload is None:
            raise ValueError("not json")
        return payload

    return SimpleNamespace(
        status_code=status,
        json=_json,
        headers=headers or {},
        text=text,
        cookies=[],
    )


class AccountBlockDetectionTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store._rebuild_account_index()

    def test_vm_disabled_detected_on_session_and_noise(self):
        acc = app.store.add_account({"hatch_sess": "s1"}, label="vm-dis")
        with patch("requests.get", return_value=_resp(200, {"status": "assigned", "vm_id": "vm-9", "vm_state": "DISABLED"})):
            res = app._probe_account_sync(acc["id"])
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("block_reason"), "vm_disabled")
        stored = app.store.get_account(acc["id"])
        self.assertIs(stored["ok"], False)
        self.assertEqual(stored["block_reason"], "vm_disabled")

        client = NoiseClient(app.engine, {"hatch_sess": "s1"}, account_id=acc["id"])
        with patch("requests.get", return_value=_resp(200, {"status": "assigned", "vm_id": "vm-9", "vm_state": "DISABLED"})):
            with self.assertRaises(MuseAuthError) as ctx:
                client._fetch_credentials(force_refresh=True)
        self.assertEqual(ctx.exception.reason, "vm_disabled")

    def test_checkpoint_banned_age_waitlist_and_non_false_positive_waf(self):
        # 1. Exact live Meta checkpoint payload: /api/session returns unavailable+retryable,
        #    GET /api/hatch/age-verification/status returns HTTP 403 checkpointRequired with zero Set-Cookie
        acc_cp = app.store.add_account({"hatch_sess": "s-cp"}, label="real-cp")

        def get_real_cp(url, **kw):
            if url.endswith("/api/session"):
                return _resp(200, {"status": "unavailable", "vm_resolution_issue": {"kind": "retryable"}})
            if url.endswith("/age-verification/status"):
                return _resp(403, {
                    "type": "checkpointRequired",
                    "title": "Checkpoint required",
                    "detail": "This account must complete a security checkpoint on the web.",
                    "status": 403,
                    "checkpoint_url": "https://auth.meta.com/checkpoints/675270400317265/?source_app_id=1302642031697155",
                })
            return _resp(200, text="<html>checkpoint disabled waitlist</html>")

        with patch("requests.get", side_effect=get_real_cp):
            res_cp = app._probe_account_sync(acc_cp["id"])
        self.assertFalse(res_cp["ok"])
        self.assertEqual(res_cp.get("block_reason"), "checkpoint")
        self.assertEqual(app.store.get_account(acc_cp["id"])["block_reason"], "checkpoint")
        self.assertIsNone(app.store.pick_account(kind="image", record_use=False))

        # 2. Banned / suspended JSON on /api/hatch/age-verification/status (HTTP 403)
        with patch("requests.get", return_value=_resp(403, {"type": "account_suspended"})):
            with self.assertRaises(MuseAuthError) as ctx:
                MuseEngine.check_account_usability_http({"hatch_sess": "s1"}, session_status="unavailable")
        self.assertEqual(ctx.exception.reason, "banned")

        # 3. Age verification REQUIRED blocks ONLY when unassigned (never kills a working assigned VM)
        with patch("requests.get", return_value=_resp(200, {"state": "REQUIRED"})):
            ok_assigned = MuseEngine.check_account_usability_http({"hatch_sess": "s1"}, session_status="assigned")
            self.assertTrue(ok_assigned["ok"])
            with self.assertRaises(MuseAuthError) as ctx:
                MuseEngine.check_account_usability_http({"hatch_sess": "s1"}, session_status="none")
        self.assertEqual(ctx.exception.reason, "age_verification")

        # 4. Waitlist redirect on /access when workspace is unassigned
        def get_waitlist(url, **kw):
            if url.endswith("/age-verification/status"):
                return _resp(200, {"state": "NOT_REQUIRED"})
            return _resp(307, headers={"Location": "https://muse.ai/access/waitlist"})

        with patch("requests.get", side_effect=get_waitlist):
            with self.assertRaises(MuseAuthError) as ctx:
                MuseEngine.check_account_usability_http({"hatch_sess": "s1"}, session_status="none")
        self.assertEqual(ctx.exception.reason, "waitlist")

        # 5. Plain HTML WAF 403, generic unknown 403 JSON, and 200 HTML bundle text with "checkpoint" must NOT false-ban
        def get_safe_html(url, **kw):
            if url.endswith("/age-verification/status"):
                return _resp(403, {"error": "unknown_waf_code"})
            return _resp(200, text='<html>{"isGeoGated":true} checkpoint waitlist disabled</html>')

        with patch("requests.get", side_effect=get_safe_html):
            ok_res = MuseEngine.check_account_usability_http({"hatch_sess": "s1"}, session_status="none")
        self.assertTrue(ok_res["ok"])

        # 6. Prose mentioning VM standby ("VM suspended") must NOT false-ban the account
        from muse2api.engine import classify_auth_block_payload
        self.assertIsNone(classify_auth_block_payload({"status": "none", "message": "VM suspended while idle"}))

    def test_noise_token_403_checkpoint_detected(self):
        client = NoiseClient(app.engine, {"hatch_sess": "s1"}, account_id="acc-noise-cp")

        def fake_get(url, **kw):
            return _resp(200, {"status": "assigned", "vm_id": "vm-1", "vm_state": "RUNNING"})

        def fake_post(url, **kw):
            return _resp(403, {"type": "checkpointRequired", "checkpoint_url": "https://muse.ai/cp"})

        with patch("requests.get", side_effect=fake_get), patch("requests.post", side_effect=fake_post):
            with self.assertRaises(MuseAuthError) as ctx:
                client._fetch_credentials(force_refresh=True)
        self.assertEqual(ctx.exception.reason, "checkpoint")

    def test_store_excludes_hard_blocked_from_all_modes_and_recovers(self):
        a1 = app.store.add_account({"hatch_sess": "s1"}, label="blocked-acc")
        a2 = app.store.add_account({"hatch_sess": "s2"}, label="good-acc")
        app.store.mark(a1["id"], False, "Account requires Meta checkpoint verification", block_reason="checkpoint")
        app.store.mark(a2["id"], True, "Session valid")

        # Image, chat, and video must never pick a hard-blocked account even when healthy accounts are excluded
        for kind in ("image", "chat", "video"):
            self.assertEqual(app.store.pick_account(kind=kind, record_use=False)["id"], a2["id"])
            self.assertIsNone(app.store.pick_account(kind=kind, exclude_ids={a2["id"]}, record_use=False))

        # When all accounts are blocked, acquire fails fast instead of waiting until timeout
        app.store.mark(a2["id"], False, "Account suspended or disabled by Meta", block_reason="banned")
        self.assertFalse(app.store.has_live_account())
        with self.assertRaises(MuseAuthError) as ctx:
            app.ACCOUNT_POOL.acquire(timeout=5.0, kind="image")
        self.assertIn("No available accounts", str(ctx.exception))

        # Updating cookies clears block_reason and re-admits account into scheduling
        app.store.update_account(a1["id"], cookies={"hatch_sess": "s1-new"}, ok=None)
        self.assertEqual(app.store.get_account(a1["id"])["block_reason"], "")
        self.assertTrue(app.store.has_live_account())
        self.assertEqual(app.store.pick_account(kind="image", record_use=False)["id"], a1["id"])

    def test_keepalive_skips_hard_blocked_unless_forced(self):
        a_blk = app.store.add_account({"hatch_sess": "s1"}, label="cp-acc")
        a_ok = app.store.add_account({"hatch_sess": "s2"}, label="ok-acc")
        app.store.mark(a_blk["id"], False, "Account requires Meta checkpoint verification", block_reason="checkpoint")
        probed: list[str] = []

        def fake_probe(aid, check_quota=False):
            probed.append(aid)
            return {"ok": True, "id": aid}

        with patch.object(app, "_probe_account_sync", side_effect=fake_probe), \
             patch.object(app.asyncio, "sleep", return_value=None):
            res_auto = asyncio.run(app.run_keepalive_all(force=False))
            self.assertEqual(probed, [a_ok["id"]])
            self.assertEqual(res_auto["skipped_count"], 1)
            probed.clear()
            asyncio.run(app.run_keepalive_all(force=True))
            self.assertEqual(set(probed), {a_blk["id"], a_ok["id"]})

    def test_browser_ensure_page_classifies_checkpoint_ban_age_waitlist(self):
        eng = MuseEngine(SimpleNamespace(profile_dir=HOME.name, login_wait=0))
        assigned = _resp(200, {"status": "assigned", "vm_state": "RUNNING"})
        cases = [
            ("https://muse.ai/access/verification", "confirm your age", "age_verification"),
            ("https://muse.ai/access/waitlist", "you are on the waitlist", "waitlist"),
            ("https://muse.ai/checkpoint/123", "security check required", "checkpoint"),
            ("https://muse.ai/login", "your account has been suspended", "banned"),
        ]
        for url, body, want_reason in cases:
            page = SimpleNamespace(
                js=lambda script, u=url, b=body: u if "location.href" in script else (b if "innerText" in script else False),
                send=lambda *a, **k: None,
                close=lambda: None,
            )
            with patch.object(eng, "_open_page", return_value=page), \
                 patch.object(eng, "_apply_cookies"), \
                 patch("requests.get", return_value=assigned):
                with self.assertRaises(MuseAuthError) as ctx:
                    eng.ensure_page({"hatch_sess": "s1"})
            self.assertEqual(ctx.exception.reason, want_reason, f"mismatch for {url}")

    def test_auto_import_fails_row_and_skips_browser_on_blocked_account(self):
        store = Store(app.CFG)
        store.accounts = []
        pool = ProxyPoolManager(app.CFG)
        pool.entries = []
        browser_calls: list[str] = []

        class FakeGuided:
            def get_capabilities(self, *_args, **_kw):
                return {"available": True, "chrome_path": "/fake/chrome"}

            async def start_session(self, **kw):
                acc = store.add_account({"hatch_sess": "fresh"}, label=kw["label"])
                self._aid = acc["id"]
                return {"session_id": "sid-1", "login_url": "/guided-login/sid-1"}

            async def wait_session(self, sid):
                return {"status": "succeeded", "account_id": self._aid, "updated": False, "cookie_count": 1}

        async def fake_http(aid):
            store.mark(aid, False, "Account requires Meta checkpoint verification", block_reason="checkpoint")
            return {
                "ok": False,
                "session_ok": False,
                "block_reason": "checkpoint",
                "message": "Account requires Meta checkpoint verification",
            }

        async def fake_browser(aid):
            browser_calls.append(aid)
            return {"ok": True}

        mgr = AutoImportManager()
        creds = [ParsedCredential(line=1, email="cp@example.com", password="pw")]

        async def run():
            job = await mgr.start_job(
                creds=creds,
                store=store,
                proxy_pool=pool,
                guided_manager=FakeGuided(),
                http_test_fn=fake_http,
                browser_test_fn=fake_browser,
                proxy_mode="default",
                run_http_test=True,
                run_browser_test=True,
            )
            return await mgr.wait_job(job["job_id"])

        done = asyncio.run(run())
        self.assertEqual(done["counts"]["failed"], 1)
        self.assertEqual(done["rows"][0]["status"], "failed")
        self.assertEqual(done["rows"][0]["stage"], "account_blocked")
        self.assertEqual(done["rows"][0]["block_reason"], "checkpoint")
        self.assertEqual(browser_calls, [])
        acc = store.get_account(done["rows"][0]["account_id"])
        self.assertIs(acc["ok"], False)
        self.assertEqual(acc["block_reason"], "checkpoint")
        self.assertIsNone(store.pick_account(kind="image", record_use=False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
