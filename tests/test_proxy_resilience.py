"""Unit tests for proxy resilience: safe error tags, micro-retry, smart wake, failover, and self-heal."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
from muse2api import engine as engine_mod  # noqa: E402


def _load_isolated_app(home_dir: str, mod_name: str):
    os.environ.update(
        MUSE2API_HOME=home_dir,
        MUSE2API_PROFILE_ROOT=home_dir,
        MUSE2API_KEY="proxy-resilience-test-key",
    )
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "src" / "muse2api" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class ProxyResilienceTests(unittest.TestCase):
    def test_safe_proxy_error_detail_preserves_reason_without_leaking_secrets(self):
        cases = [
            (ConnectionError("Failed to perform, curl: (7) CONNECT tunnel failed, response 502"), "CONNECT 502"),
            (ConnectionError("BoringSSL SSL_read: SSLV3_ALERT_BAD_RECORD_MAC"), "TLS error"),
            (TimeoutError("Operation timed out after 12000 ms"), "timeout"),
            (requests.exceptions.ProxyError("407 Proxy Authentication Required http://u:secret-pw@1.2.3.4:80"), "HTTP 407"),
            (requests.exceptions.ProxyError("http://user:secret-marker@proxy.example:8080"), ""),
        ]
        for exc, expected_tag in cases:
            msg = engine_mod._format_proxy_error("Proxy request failed", exc, ", check proxy or auth")
            self.assertNotIn("secret-pw", msg)
            self.assertNotIn("secret-marker", msg)
            self.assertNotIn("proxy.example", msg)
            if expected_tag:
                self.assertIn(expected_tag, msg)
            else:
                self.assertEqual(msg, f"Proxy request failed ({type(exc).__name__}), check proxy or auth")

    def test_http_micro_retry_absorbs_single_blip_and_skips_407(self):
        ok_resp = SimpleNamespace(status_code=200, json=lambda: {"status": "assigned"}, cookies=[])
        calls = {"n": 0}

        def flaky_get(url, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise requests.exceptions.ConnectionError("CONNECT tunnel failed, response 502")
            return ok_resp

        with patch.object(engine_mod, "_PROXY_HTTP_RETRY_DELAY", 0.0), \
             patch("requests.get", side_effect=flaky_get):
            r = engine_mod._muse_http_request(
                "GET", "https://muse.ai/api/session",
                headers={}, timeout=5,
                proxies={"https": "http://127.0.0.1:18811"},
                proxy_retries=1,
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(calls["n"], 2)

        auth_calls = {"n": 0}

        def auth_fail_get(url, **kwargs):
            auth_calls["n"] += 1
            raise requests.exceptions.ProxyError("407 Proxy Authentication Required")

        with patch.object(engine_mod, "_PROXY_HTTP_RETRY_DELAY", 0.0), \
             patch("requests.get", side_effect=auth_fail_get):
            with self.assertRaises(requests.exceptions.ProxyError):
                engine_mod._muse_http_request(
                    "GET", "https://muse.ai/api/session",
                    headers={}, timeout=5,
                    proxies={"https": "http://127.0.0.1:18811"},
                    proxy_retries=1,
                )
        self.assertEqual(auth_calls["n"], 1)

    def test_renew_skips_wake_when_vm_already_running(self):
        running = SimpleNamespace(
            status_code=200,
            cookies=[],
            json=lambda: {"status": "assigned", "vm_id": "vm-1", "vm_state": "RUNNING"},
        )
        with patch("requests.get", return_value=running) as get_m, \
             patch("requests.post") as post_m:
            res = engine_mod.MuseEngine.renew_session_http({"hatch_sess": "s"}, wake_vm=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["wake_ok"])
        self.assertFalse(res["wake_requested"])
        self.assertEqual(get_m.call_count, 1)
        post_m.assert_not_called()

    def test_failover_skips_accounts_on_broken_proxy_without_sleeping(self):
        with tempfile.TemporaryDirectory(prefix="m2a-px-res-") as tmp:
            app = _load_isolated_app(tmp, "proxy_resilience_app_1")
            a1 = app.store.add_account({"hatch_sess": "s1", "hatch_vml": "v1"}, "a1")
            a2 = app.store.add_account({"hatch_sess": "s2", "hatch_vml": "v2"}, "a2")
            a3 = app.store.add_account({"hatch_sess": "s3", "hatch_vml": "v3"}, "a3")
            app.store.update_account(a1["id"], proxy={"server": "http://127.0.0.1:18815", "username": "", "password": ""})
            app.store.update_account(a2["id"], proxy={"server": "http://127.0.0.1:18815", "username": "", "password": ""})
            app.store.update_account(a3["id"], proxy={"server": "http://198.51.100.56:10020", "username": "", "password": ""})

            tried = []

            def fake_renew(aid, **kwargs):
                acc = app.store.get_account(aid)
                tried.append((aid, acc["proxy"]["server"]))
                if acc["proxy"]["server"] == "http://127.0.0.1:18815":
                    raise app.MuseProxyError("Proxy request failed (ConnectionError: CONNECT 502), check proxy or auth")
                return acc

            with patch.object(app, "_renew_and_persist", side_effect=fake_renew), \
                 patch.object(app.engine, "generate", return_value={"filename": "ok.mp4", "size": 10, "kind": "video"}), \
                 patch.object(app.engine, "close_current_page"), \
                 patch.object(app, "_schedule_quota_refresh"), \
                 patch.object(app.time, "sleep") as sleep_m:
                res, used_id = app._run_generation_locked(
                    "prompt", "video", 60, deadline=time.monotonic() + 60
                )

            self.assertEqual(res["filename"], "ok.mp4")
            self.assertEqual(used_id, a3["id"])
            # Must skip a2 (shares 18815 with a1) and go straight to a3 on 10020 with zero sleep.
            self.assertEqual([t[1] for t in tried], ["http://127.0.0.1:18815", "http://198.51.100.56:10020"])
            sleep_m.assert_not_called()

    def test_multi_proxy_blackout_triggers_backoff_and_recovers(self):
        with tempfile.TemporaryDirectory(prefix="m2a-px-blk-") as tmp:
            app = _load_isolated_app(tmp, "proxy_resilience_app_2")
            a1 = app.store.add_account({"hatch_sess": "s1", "hatch_vml": "v1"}, "a1")
            a2 = app.store.add_account({"hatch_sess": "s2", "hatch_vml": "v2"}, "a2")
            app.store.update_account(a1["id"], proxy={"server": "http://127.0.0.1:18811", "username": "", "password": ""})
            app.store.update_account(a2["id"], proxy={"server": "http://198.51.100.56:10016", "username": "", "password": ""})

            attempts = {"n": 0}
            slept = []

            def fake_renew(aid, **kwargs):
                attempts["n"] += 1
                if attempts["n"] <= 2:
                    raise app.MuseProxyError("Proxy request failed (ConnectionError: timeout), check proxy or auth")
                return app.store.get_account(aid)

            with patch.object(app, "_renew_and_persist", side_effect=fake_renew), \
                 patch.object(app.engine, "generate", return_value={"filename": "ok.mp4", "size": 10, "kind": "video"}), \
                 patch.object(app.engine, "close_current_page"), \
                 patch.object(app, "_schedule_quota_refresh"), \
                 patch.object(app, "PROXY_BACKOFF_SEQ", (0.05, 0.05, 0.05)), \
                 patch.object(app.time, "sleep", side_effect=lambda s: slept.append(s)):
                res, _ = app._run_generation_locked(
                    "prompt", "video", 120, deadline=time.monotonic() + 120
                )

            self.assertEqual(res["filename"], "ok.mp4")
            self.assertEqual(attempts["n"], 3)
            self.assertEqual(len(slept), 1)

    def test_pinned_account_407_fails_fast_and_local_wg_self_heals(self):
        with tempfile.TemporaryDirectory(prefix="m2a-px-407-") as tmp:
            app = _load_isolated_app(tmp, "proxy_resilience_app_3")
            a1 = app.store.add_account({"hatch_sess": "s1", "hatch_vml": "v1"}, "a1")
            app.store.update_account(a1["id"], proxy={"server": "http://127.0.0.1:18815", "username": "", "password": ""})

            calls = {"n": 0}

            def auth407(aid, **kwargs):
                calls["n"] += 1
                raise app.MuseProxyError("Proxy auth failed (HTTP 407), check username/password")

            with patch.object(app, "_renew_and_persist", side_effect=auth407), \
                 patch.object(app.engine, "close_current_page"), \
                 patch.object(app.time, "sleep") as sleep_m:
                with self.assertRaises(app.MuseProxyError):
                    app._run_generation_locked(
                        "prompt", "image", 30, account_id=a1["id"], deadline=time.monotonic() + 30
                    )
            self.assertEqual(calls["n"], 1)
            sleep_m.assert_not_called()

            # Verify WireGuard tunnel self-heal fires on 2nd consecutive non-407 failure when other proxies are OK.
            restarted = threading.Event()
            restart_mock = MagicMock(side_effect=lambda pid: restarted.set())
            app._PROXY_HEALTH.clear()
            app._LAST_ANY_PROXY_OK = time.monotonic()
            wg_entry = {"id": "wg_test1", "kind": "wireguard", "enabled": True, "server": "http://127.0.0.1:18815"}
            with patch.object(app.proxy_pool, "find_by_server", return_value=wg_entry), \
                 patch.object(app.proxy_pool, "restart_entry", restart_mock):
                err = app.MuseProxyError("Proxy request failed (ConnectionError: CONNECT 502)")
                app._note_proxy_failure(a1, err)
                self.assertEqual(restart_mock.call_count, 0)
                app._note_proxy_failure(a1, err)
                self.assertTrue(restarted.wait(timeout=2.0))
                restart_mock.assert_called_once_with("wg_test1")


if __name__ == "__main__":
    unittest.main()
