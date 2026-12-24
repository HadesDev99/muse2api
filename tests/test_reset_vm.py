"""Tests for pure-HTTP VM reset, safety guards, and runtime region-error rotation."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-reset-vm-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="reset-vm-test-key",
)

from muse2api import app  # noqa: E402
from muse2api.engine import MuseEngine, MuseVmResetBlockedError  # noqa: E402
from test_invites import QueryClient  # noqa: E402


def _fake_resp(status_code: int, payload=None, *, text: str = "", headers: dict | None = None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = dict(headers or {})
    resp.cookies = {}
    if payload is not None:
        resp.json.return_value = payload
        resp.text = text or json.dumps(payload)
    else:
        resp.json.side_effect = ValueError("not json")
        resp.text = text
    return resp


class ResetVmHttpTests(unittest.TestCase):
    def test_reset_vm_http_aborts_before_delete_when_age_verification_required(self):
        calls = []

        def _fake_http(method, url, **kwargs):
            calls.append((method, url))
            if url.endswith("/age-verification/status"):
                return _fake_resp(200, {"state": "REQUIRED", "methods": ["ID"]})
            raise AssertionError(f"Unexpected call after age-verification gate: {method} {url}")

        with patch("muse2api.engine._muse_http_request", side_effect=_fake_http):
            with self.assertRaises(MuseVmResetBlockedError) as ctx:
                MuseEngine.reset_vm_http({"hatch_sess": "s1", "hatch_vml": "old-vml"})
        self.assertIn("age verification", str(ctx.exception))
        self.assertEqual(len(calls), 1)

    def test_reset_vm_http_aborts_before_delete_when_age_check_fails_503(self):
        calls = []

        def _fake_http(method, url, **kwargs):
            calls.append((method, url))
            if url.endswith("/age-verification/status"):
                return _fake_resp(503, text="Service Unavailable")
            raise AssertionError(f"Should not call {url} when age check fails")

        with patch("muse2api.engine._muse_http_request", side_effect=_fake_http):
            with self.assertRaises(app.MuseGenerationError) as ctx:
                MuseEngine.reset_vm_http({"hatch_sess": "s1", "hatch_vml": "old-vml"})
        self.assertIn("HTTP 503", str(ctx.exception))
        self.assertEqual(len(calls), 1)

    def test_reset_vm_http_lease_403_diagnoses_geo_gate_and_marks_vm_deleted(self):
        def _fake_http(method, url, **kwargs):
            if url.endswith("/age-verification/status"):
                return _fake_resp(200, {"state": "NOT_REQUIRED"})
            if "/api/session" in url:
                return _fake_resp(200, {
                    "status": "assigned",
                    "vm_type": "hatch_vm",
                    "vm_id": "old-vm-403",
                    "endpoint_url": "",
                })
            if url.endswith("/api/hatch/reset-vm"):
                self.assertEqual(kwargs.get("json"), {"fqdn": "old-vm-403.metaaivm.com"})
                return _fake_resp(200, {"success": True})
            if url.endswith("/api/hatch/lease-vm"):
                return _fake_resp(403, text="Forbidden")
            if url.endswith("/access"):
                return _fake_resp(200, text='<html>{"isGeoGated":true}</html>')
            raise AssertionError(f"Unexpected URL: {url}")

        with (
            patch("muse2api.engine._muse_http_request", side_effect=_fake_http),
            patch("muse2api.engine.time.sleep"),
        ):
            with self.assertRaises(MuseVmResetBlockedError) as ctx:
                MuseEngine.reset_vm_http({"hatch_sess": "s1", "hatch_vml": "stale-vml"})
        self.assertTrue(ctx.exception.vm_deleted)
        self.assertIn("proxy IP blocked by Muse region check", str(ctx.exception))
        self.assertNotIn("hatch_vml", ctx.exception.cookies)

    def test_reset_vm_http_timeout_after_delete_marks_vm_deleted_for_cleanup(self):
        import requests

        def _fake_http(method, url, **kwargs):
            if url.endswith("/age-verification/status"):
                return _fake_resp(200, {"state": "NOT_REQUIRED"})
            if "/api/session" in url and method == "GET":
                if not hasattr(_fake_http, "deleted"):
                    return _fake_resp(200, {
                        "status": "assigned",
                        "vm_type": "hatch_vm",
                        "vm_id": "old-vm-drop",
                        "endpoint_url": "wss://old-vm-drop.metaaivm.com/",
                    })
                raise requests.exceptions.ConnectionError("proxy dropped mid-reset")
            if url.endswith("/api/hatch/reset-vm"):
                _fake_http.deleted = True
                return _fake_resp(200, {"success": True})
            raise AssertionError(f"Unexpected URL: {url}")

        with (
            patch("muse2api.engine._muse_http_request", side_effect=_fake_http),
            patch("muse2api.engine.time.sleep"),
        ):
            with self.assertRaises(app.MuseProxyError) as ctx:
                MuseEngine.reset_vm_http(
                    {"hatch_sess": "s1", "hatch_vml": "stale-vml"},
                    proxy={"server": "http://127.0.0.1:18816"},
                )
        self.assertTrue(getattr(ctx.exception, "vm_deleted", False))
        self.assertNotIn("hatch_vml", getattr(ctx.exception, "cookies", {}))

    def test_reset_vm_http_confirm_loop_waits_past_provisioning_to_harvest_vml(self):
        session_calls = {"n": 0}

        def _fake_http(method, url, **kwargs):
            if url.endswith("/age-verification/status"):
                return _fake_resp(200, {"state": "NOT_REQUIRED"})
            if "/api/session" in url:
                session_calls["n"] += 1
                if session_calls["n"] == 1:
                    return _fake_resp(200, {"status": "none"})
                if session_calls["n"] == 2:
                    return _fake_resp(200, {"status": "none"})
                if session_calls["n"] == 3:
                    return _fake_resp(200, {"status": "provisioning"})
                resp = _fake_resp(200, {
                    "status": "assigned",
                    "vm_type": "hatch_vm",
                    "vm_id": "new-vm-5555",
                    "vm_state": "RUNNING",
                    "endpoint_url": "wss://new-vm-5555.metaaivm.com/",
                })
                resp.cookies = [SimpleNamespace(name="hatch_vml", value="harvested-after-retry", expires=None)]
                return resp
            if url.endswith("/api/hatch/lease-vm"):
                return _fake_resp(200, {"status": "assigned", "vmId": "new-vm-5555"})
            if url.endswith("/api/hatch/vm/wake"):
                return _fake_resp(200, {"ok": True})
            raise AssertionError(f"Unexpected URL: {url}")

        with (
            patch("muse2api.engine._muse_http_request", side_effect=_fake_http),
            patch("muse2api.engine.time.sleep"),
        ):
            res = MuseEngine.reset_vm_http({"hatch_sess": "s1"})
        self.assertEqual(res["cookies"].get("hatch_vml"), "harvested-after-retry")
        self.assertGreaterEqual(session_calls["n"], 4)

    def test_reset_vm_http_aborts_before_delete_for_cvm(self):
        calls = []

        def _fake_http(method, url, **kwargs):
            calls.append((method, url))
            if url.endswith("/age-verification/status"):
                return _fake_resp(200, {"state": "NOT_REQUIRED"})
            if "/api/session" in url:
                return _fake_resp(200, {
                    "status": "assigned",
                    "vm_type": "hatch_cvm",
                    "vm_id": "cvm-1",
                    "endpoint_url": "wss://cvm-1.metaaivm.com/",
                })
            raise AssertionError(f"Unexpected call for CVM: {method} {url}")

        with patch("muse2api.engine._muse_http_request", side_effect=_fake_http):
            with self.assertRaises(MuseVmResetBlockedError) as ctx:
                MuseEngine.reset_vm_http({"hatch_sess": "s1"})
        self.assertIn("Confidential VM", str(ctx.exception))
        self.assertEqual([u.split("muse.ai")[1] for _, u in calls], [
            "/api/hatch/age-verification/status",
            "/api/session?vm_state=live",
        ])

    def test_reset_vm_http_happy_path_rotates_vm_and_drops_old_vml(self):
        seen_urls = []
        session_calls = {"n": 0}

        def _fake_http(method, url, **kwargs):
            seen_urls.append((method, url.split("muse.ai")[1]))
            if url.endswith("/age-verification/status"):
                return _fake_resp(200, {"state": "NOT_REQUIRED"})
            if "/api/session" in url:
                session_calls["n"] += 1
                if session_calls["n"] == 1:
                    return _fake_resp(200, {
                        "status": "assigned",
                        "vm_type": "hatch_vm",
                        "vm_id": "old-vm-1111",
                        "endpoint_url": "wss://old-vm-1111.metaaivm.com/",
                    })
                if session_calls["n"] == 2:
                    return _fake_resp(200, {"status": "none"})
                resp = _fake_resp(200, {
                    "status": "assigned",
                    "vm_type": "hatch_vm",
                    "vm_id": "new-vm-2222",
                    "vm_state": "RUNNING",
                    "endpoint_url": "wss://new-vm-2222.metaaivm.com/",
                })
                resp.cookies = [SimpleNamespace(name="hatch_vml", value="fresh-vml-token", expires=None)]
                return resp
            if url.endswith("/api/hatch/reset-vm"):
                self.assertEqual(kwargs.get("json"), {"fqdn": "old-vm-1111.metaaivm.com"})
                return _fake_resp(200, {"success": True})
            if url.endswith("/api/hatch/lease-vm"):
                self.assertEqual(kwargs.get("json"), {"vmType": "standard"})
                return _fake_resp(200, {
                    "status": "assigned",
                    "vmId": "new-vm-2222",
                    "gatewayUrl": "wss://new-vm-2222.metaaivm.com/",
                })
            if url.endswith("/api/hatch/vm/wake"):
                return _fake_resp(200, {"ok": True})
            raise AssertionError(f"Unexpected URL: {url}")

        with (
            patch("muse2api.engine._muse_http_request", side_effect=_fake_http),
            patch("muse2api.engine.time.sleep"),
        ):
            res = MuseEngine.reset_vm_http(
                {"hatch_sess": "s1", "hatch_vml": "stale-vml", "hatch_gw": "stale-gw"},
                timezone="America/Phoenix",
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["old_vm_id"], "old-vm-1111")
        self.assertEqual(res["new_vm_id"], "new-vm-2222")
        self.assertEqual(res["vm_state"], "RUNNING")
        self.assertEqual(res["cookies"].get("hatch_vml"), "fresh-vml-token")
        self.assertNotIn("hatch_gw", res["cookies"])
        self.assertIn(("POST", "/api/hatch/reset-vm"), seen_urls)
        self.assertIn(("POST", "/api/hatch/lease-vm"), seen_urls)


class ResetVmRouteAndRegionRotationTests(unittest.TestCase):
    def setUp(self):
        self.client = QueryClient(app.app, {"Authorization": "Bearer reset-vm-test-key"})
        self._orig_entries = list(app.proxy_pool.entries)
        self._orig_accounts = list(app.store.accounts)
        app.proxy_pool.entries = [
            {
                "id": "px_good",
                "name": "us-good",
                "kind": "http",
                "server": "http://198.51.100.30:3128",
                "enabled": True,
                "status": {
                    "ok": True,
                    "quality_ok": True,
                    "country": "US",
                    "region": "Arizona",
                    "checked_at": int(app.time.time()),
                },
            },
            {
                "id": "px_bad",
                "name": "vn-bad",
                "kind": "http",
                "server": "http://198.51.100.31:3128",
                "enabled": False,
                "status": {"ok": False, "quality_ok": False, "country": "VN"},
            },
        ]
        app.store.accounts = [
            {
                "id": "acc_reset",
                "label": "reset-1",
                "enabled": True,
                "cookies": {"hatch_sess": "s1", "hatch_vml": "old"},
                "cookies_exp": {},
                "proxy": {"server": "http://198.51.100.30:3128"},
                "proxy_status": {},
                "video_cooldown_until": int(app.time.time()) + 1800,
                "video_cooldown_reason": "Region or IP not supported by Muse",
            },
            {
                "id": "acc_backup",
                "label": "backup-2",
                "enabled": True,
                "cookies": {"hatch_sess": "s2", "hatch_vml": "v2"},
                "cookies_exp": {},
                "proxy": {"server": "http://198.51.100.30:3128"},
                "proxy_status": {},
            },
        ]

    def tearDown(self):
        app.proxy_pool.entries = self._orig_entries
        app.store.accounts = self._orig_accounts

    def test_reset_vm_route_success_blocked_and_bad_proxy_guard(self):
        async def _run():
            # 1. Bad proxy in request is rejected with 400 before touching Muse
            r_bad = await self.client.post(
                "/admin/accounts/acc_reset/reset-vm",
                json_data={"proxy_pool_id": "px_bad"},
            )
            self.assertEqual(r_bad.status_code, 400)

            # 1b. Unbound account when proxy pool is configured is rejected with 400 (no direct IP leak)
            orig_proxy = app.store.get_account("acc_reset")["proxy"]
            app.store.get_account("acc_reset")["proxy"] = {}
            try:
                r_unbound = await self.client.post("/admin/accounts/acc_reset/reset-vm", json_data={})
                self.assertEqual(r_unbound.status_code, 400)
                self.assertIn("supported-region proxy", r_unbound.json()["detail"])
            finally:
                app.store.get_account("acc_reset")["proxy"] = orig_proxy

            # 2. Age-verification block returns 409
            with patch.object(
                app.engine,
                "reset_vm_http",
                side_effect=MuseVmResetBlockedError(
                    "Account requires Meta age verification, reset aborted to protect workspace",
                    {"hatch_sess": "s1"},
                    {},
                ),
            ):
                r_409 = await self.client.post("/admin/accounts/acc_reset/reset-vm", json_data={})
            self.assertEqual(r_409.status_code, 409)
            self.assertIn("age verification", r_409.json()["detail"])

            # 2b. Partial reset (old VM deleted, lease-vm 403) strips stale hatch_vml & invalidates cache
            with (
                patch.object(
                    app.engine,
                    "reset_vm_http",
                    side_effect=MuseVmResetBlockedError(
                        "New VM lease rejected (HTTP 403): proxy IP blocked by Muse region check",
                        {"hatch_sess": "s1-rot"},
                        {},
                        vm_deleted=True,
                    ),
                ),
                patch.object(app, "invalidate_token_cache") as inv_partial,
            ):
                r_part = await self.client.post("/admin/accounts/acc_reset/reset-vm", json_data={})
            self.assertEqual(r_part.status_code, 409)
            inv_partial.assert_called_once_with("acc_reset")
            acc_after_partial = app.store.get_account("acc_reset")
            self.assertNotIn("hatch_vml", acc_after_partial["cookies"])
            self.assertEqual(acc_after_partial["cookies"].get("hatch_sess"), "s1-rot")

            # 3. Happy path updates cookies, clears cooldown, evicts Noise cache
            with (
                patch.object(
                    app.engine,
                    "reset_vm_http",
                    return_value={
                        "ok": True,
                        "old_vm_id": "old-1111",
                        "new_vm_id": "new-9999abcd",
                        "endpoint_url": "wss://new-9999abcd.metaaivm.com/",
                        "vm_state": "RUNNING",
                        "timezone": "America/Phoenix",
                        "cookies": {"hatch_sess": "s1-new", "hatch_vml": "vml-new"},
                        "cookies_exp": {},
                    },
                ) as reset_mock,
                patch.object(app, "invalidate_token_cache") as inv_mock,
                patch.object(app, "seed_session_vm") as seed_mock,
            ):
                r_ok = await self.client.post("/admin/accounts/acc_reset/reset-vm", json_data={})

            self.assertEqual(r_ok.status_code, 200)
            body = r_ok.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["new_vm_id"], "new-9999abcd")
            self.assertEqual(reset_mock.call_args.kwargs["timezone"], "America/Phoenix")
            inv_mock.assert_called_once_with("acc_reset")
            seed_mock.assert_called_once()
            acc = app.store.get_account("acc_reset")
            self.assertEqual(acc["cookies"]["hatch_vml"], "vml-new")
            self.assertFalse(acc.get("video_cooldown_until"))
            self.assertIn("VM reset (new-9999)", acc.get("note", ""))

        asyncio.run(_run())

    def test_pool_mode_rotates_on_region_error_and_marks_region_cooldown(self):
        # Clear initial cooldown so both accounts are eligible
        app.store.clear_video_cooldown("acc_reset")
        tried = []

        def _fake_generate(cookies, prompt, **kwargs):
            tried.append(cookies["hatch_sess"])
            if cookies["hatch_sess"] == "s1":
                raise app.MuseModelRefusalError("Region or IP not supported by Muse")
            return {"filename": "ok.mp4", "size": 1, "kind": "video"}

        with (
            patch.object(app, "_renew_and_persist", side_effect=lambda ident, **_: app.store.get_account(ident)),
            patch.object(app, "_record_proxy_region_strike"),
            patch.object(app.engine, "start"),
            patch.object(app.engine, "generate", side_effect=_fake_generate),
            patch.object(app.engine, "reset_thread"),
            patch.object(app.engine, "close_current_page"),
        ):
            res, acc_id = app._run_generation_locked(
                "a sunny park", "video", 30, account_id=None,
                deadline=app.time.monotonic() + 30,
            )

        self.assertEqual(tried, ["s1", "s2"])
        self.assertEqual(acc_id, "acc_backup")
        self.assertEqual(res["filename"], "ok.mp4")
        acc1 = app.store.get_account("acc_reset")
        self.assertGreater(acc1.get("video_cooldown_until") or 0, int(app.time.time()))
        self.assertIn("Region cooldown until", acc1.get("note", ""))

    def test_two_distinct_region_strikes_quarantine_proxy_and_migrate_accounts(self):
        app._PROXY_REGION_STRIKES.clear()
        app._PROXY_REGION_STRIKE_INFLIGHT.clear()
        app.proxy_pool.entries = [
            {
                "id": "px_strike",
                "name": "strike-node",
                "kind": "http",
                "server": "http://198.51.100.60:3128",
                "enabled": True,
                "status": {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 50},
            },
            {
                "id": "px_fallback",
                "name": "fallback-node",
                "kind": "http",
                "server": "http://198.51.100.61:3128",
                "enabled": True,
                "status": {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 60},
            },
        ]
        app.store.accounts = [
            {
                "id": "a1",
                "label": "A1",
                "enabled": True,
                "cookies": {"hatch_sess": "s1"},
                "proxy": {"server": "http://198.51.100.60:3128"},
            },
            {
                "id": "a2",
                "label": "A2",
                "enabled": True,
                "cookies": {"hatch_sess": "s2"},
                "proxy": {"server": "http://198.51.100.60:3128"},
            },
        ]
        threads = []
        orig_thread = app.threading.Thread

        def _capture_thread(*args, **kwargs):
            t = orig_thread(*args, **kwargs)
            threads.append(t)
            return t

        # 1st strike probes proxy (mock clean) -> stays enabled
        with (
            patch.object(app.threading, "Thread", side_effect=_capture_thread),
            patch.object(app.proxy_pool, "test_entry", return_value={"id": "px_strike", "status": {"ok": True}}),
        ):
            app._record_proxy_region_strike(app.store.accounts[0])
            for t in threads:
                t.join(timeout=5)
        self.assertTrue(app.proxy_pool.get_entry("px_strike")["enabled"])

        # 2nd distinct account strike -> immediate mark_bad + migrate both accounts to px_fallback
        threads.clear()
        with patch.object(app.threading, "Thread", side_effect=_capture_thread):
            app._record_proxy_region_strike(app.store.accounts[1])
            for t in threads:
                t.join(timeout=5)
        px = app.proxy_pool.get_entry("px_strike")
        self.assertFalse(px["enabled"])
        self.assertEqual(px["status"]["quality_code"], "muse_geo_blocked")
        self.assertEqual(app.store.get_account("a1")["proxy"]["server"], "http://198.51.100.61:3128")
        self.assertEqual(app.store.get_account("a2")["proxy"]["server"], "http://198.51.100.61:3128")

        # Re-enabling px_strike cleanly clears old region strike history
        us_ip = MagicMock(status_code=200, content=b'{"ip":"72.14.148.28","country":"US"}')
        us_ip.json.return_value = {"ip": "72.14.148.28", "country": "US"}
        us_cf = MagicMock(status_code=200, text="loc=US\n")
        muse_200 = MagicMock(status_code=200, text="ok")
        with patch("muse2api.proxy_pool.requests.Session.get", side_effect=[us_ip, us_cf, muse_200]):
            r_reen = asyncio.run(
                self.client.request(
                    "PATCH",
                    "/admin/proxies/px_strike",
                    body=json.dumps({"enabled": True}).encode(),
                    headers={"content-type": "application/json"},
                )
            )
        self.assertEqual(r_reen.status_code, 200)
        self.assertNotIn("http://198.51.100.60:3128", app._PROXY_REGION_STRIKES)

    def test_rotation_releases_and_reconciles_account_off_disabled_proxy_immediately(self):
        app.proxy_pool.entries = [
            {
                "id": "px_rot_bad",
                "name": "rot-bad",
                "kind": "http",
                "server": "http://198.51.100.70:3128",
                "enabled": True,
                "status": {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 50},
            },
            {
                "id": "px_rot_good",
                "name": "rot-good",
                "kind": "http",
                "server": "http://198.51.100.71:3128",
                "enabled": True,
                "status": {"ok": True, "quality_ok": True, "country": "US", "latency_ms": 60},
            },
        ]
        app.store.accounts = [
            {
                "id": "acc_r1",
                "label": "R1",
                "enabled": True,
                "cookies": {"hatch_sess": "r1"},
                "proxy": {"server": "http://198.51.100.70:3128"},
            },
            {
                "id": "acc_r2",
                "label": "R2",
                "enabled": True,
                "cookies": {"hatch_sess": "r2"},
                "proxy": {"server": "http://198.51.100.71:3128"},
            },
        ]

        def _fake_generate(cookies, prompt, **kwargs):
            if cookies["hatch_sess"] == "r1":
                # Simulate px_rot_bad getting quarantined while acc_r1 is busy.
                app.proxy_pool.mark_bad("px_rot_bad", "Proxy IP blocked by Muse region check", disable=True)
                raise app.MuseModelRefusalError("Region or IP not supported by Muse")
            return {"filename": "ok.mp4", "size": 1, "kind": "video"}

        with (
            patch.object(app, "_renew_and_persist", side_effect=lambda ident, **_: app.store.get_account(ident)),
            patch.object(app, "_record_proxy_region_strike"),
            patch.object(app.engine, "start"),
            patch.object(app.engine, "generate", side_effect=_fake_generate),
            patch.object(app.engine, "reset_thread"),
            patch.object(app.engine, "close_current_page"),
        ):
            res, acc_id = app._run_generation_locked(
                "sunny scene", "video", 30, account_id=None,
                deadline=app.time.monotonic() + 30,
            )

        self.assertEqual(acc_id, "acc_r2")
        self.assertEqual(res["filename"], "ok.mp4")
        # Even though generation finished on acc_r2, acc_r1 must already be migrated off px_rot_bad.
        self.assertEqual(app.store.get_account("acc_r1")["proxy"]["server"], "http://198.51.100.71:3128")


if __name__ == "__main__":
    unittest.main()
