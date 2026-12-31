"""Regression tests for consistent Chrome HTTP/WebSocket headers and VM wake payloads."""
from __future__ import annotations

import http.server
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from muse2api import engine as engine_mod  # noqa: E402
from muse2api.noise_client import NoiseClient  # noqa: E402
from muse2api.rust_bridge import _rust_creds  # noqa: E402


class BrowserHeaderConsistencyTests(unittest.TestCase):
    def test_cffi_cors_request_omits_navigation_only_headers_and_matches_chrome_profile(self):
        captured: dict[str, dict[str, str]] = {}

        class _EchoHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                captured["headers"] = {k.lower(): v for k, v in self.headers.items()}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), _EchoHandler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            resp = engine_mod._muse_http_request(
                "POST",
                f"http://127.0.0.1:{port}/api/hatch/token",
                headers={
                    "Accept": "*/*",
                    "Origin": "https://muse.ai",
                    "Referer": "https://muse.ai/thread/new",
                    "Sec-Fetch-Site": "same-origin",
                    "Sec-Fetch-Mode": "cors",
                    "Sec-Fetch-Dest": "empty",
                    "Content-Type": "application/json",
                },
                json={"vmName": "vm-test"},
                timeout=5,
            )
            self.assertEqual(resp.status_code, 200)
        finally:
            srv.shutdown()
            srv.server_close()

        hdrs = captured["headers"]
        self.assertNotIn("upgrade-insecure-requests", hdrs)
        self.assertNotIn("sec-fetch-user", hdrs)
        self.assertEqual(hdrs.get("user-agent"), engine_mod.MUSE_CHROME_UA)
        self.assertEqual(hdrs.get("sec-ch-ua"), engine_mod.MUSE_CHROME_CLIENT_HINTS["sec-ch-ua"])
        self.assertEqual(hdrs.get("sec-ch-ua-platform"), engine_mod.MUSE_CHROME_CLIENT_HINTS["sec-ch-ua-platform"])
        self.assertEqual(hdrs.get("sec-ch-prefers-color-scheme"), "light")
        self.assertEqual(hdrs.get("sec-fetch-mode"), "cors")
        self.assertEqual(hdrs.get("sec-fetch-dest"), "empty")

    def test_wake_payload_and_token_force_refresh_match_web_client(self):
        mount = engine_mod.build_vm_wake_payload("vm-123", trigger="mount")
        self.assertEqual(mount["vm_id"], "vm-123")
        self.assertEqual(mount["retry_count"], 0)
        self.assertEqual(mount["wake_trigger"], "mount")
        self.assertEqual(mount["away_ms"], 0)
        self.assertTrue(mount["connect_attempt_id"])
        self.assertTrue(mount["open_id"])

        resume = engine_mod.build_vm_wake_payload("vm-123", trigger="resume")
        self.assertEqual(resume["wake_trigger"], "resume")
        self.assertNotIn("open_id", resume)
        self.assertNotIn("away_ms", resume)

        seen_posts: list[tuple[str, dict]] = []

        def fake_get(url, **kw):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"status": "assigned", "vm_id": "vm-123", "vm_state": "SUSPENDED"},
                cookies=[],
                headers={},
            )

        def fake_post(url, **kw):
            seen_posts.append((url, kw.get("json") or {}))
            if url.endswith("/api/hatch/token"):
                return SimpleNamespace(
                    status_code=200,
                    json=lambda: {"token": "tok-1", "notary_token": "not-1"},
                    cookies=[],
                    headers={},
                )
            return SimpleNamespace(status_code=200, json=lambda: {"accepted": True}, cookies=[], headers={})

        fake_engine = SimpleNamespace(
            _harvest_response_cookies=lambda *a, **k: False,
            _report_rotated_cookies=lambda *a, **k: None,
        )
        client = NoiseClient(fake_engine, {"hatch_sess": "s1"}, account_id="acc-hdr-test")
        with patch("requests.get", side_effect=fake_get), patch("requests.post", side_effect=fake_post):
            creds = client._fetch_credentials(force_refresh=True)
        self.assertEqual(creds["token"], "tok-1")
        wake_calls = [body for url, body in seen_posts if url.endswith("/api/hatch/vm/wake")]
        tok_calls = [body for url, body in seen_posts if url.endswith("/api/hatch/token")]
        self.assertEqual(len(wake_calls), 1)
        self.assertEqual(wake_calls[0]["wake_trigger"], "mount")
        self.assertIn("open_id", wake_calls[0])
        self.assertEqual(wake_calls[0]["away_ms"], 0)
        self.assertEqual(len(tok_calls), 1)
        self.assertIs(tok_calls[0].get("force_refresh"), True)

    def test_ws_and_rust_creds_use_same_user_agent_as_http(self):
        rust_c = _rust_creds({"vm_id": "vm-1", "token": "t1", "notary_token": "n1"})
        self.assertEqual(rust_c["user_agent"], engine_mod.MUSE_CHROME_UA)

        ws_captured = {}

        def fake_ws_connect(url, **kw):
            ws_captured["url"] = url
            ws_captured["kw"] = kw
            raise RuntimeError("stop-after-capture")

        client = NoiseClient(SimpleNamespace(), {"hatch_sess": "s1"}, account_id="acc-ws-test")
        with patch("websocket.create_connection", side_effect=fake_ws_connect):
            with self.assertRaises(Exception):
                client._open_ws({"vm_id": "vm-1", "token": "t1", "notary_token": "n1"})
        ws_headers = ws_captured["kw"]["header"]
        self.assertIn(f"User-Agent: {engine_mod.MUSE_CHROME_UA}", ws_headers)
        self.assertIn("Cache-Control: no-cache", ws_headers)
        self.assertIn("Pragma: no-cache", ws_headers)
        self.assertIn("Accept-Encoding: gzip, deflate, br, zstd", ws_headers)

    def test_falco_turn_batch_and_identity_caching(self):
        import json as _json
        from muse2api import noise_client as nc

        nc.invalidate_token_cache("acc-falco-1")
        calls: list[tuple[str, str, dict | None]] = []

        def fake_get(url, **kw):
            calls.append(("GET", url, None))
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "appId": "1830643830932821",
                    "user": {"kind": "user", "identifier": "99887766", "claims": ["at.CLAIM"]},
                    "machineId": "not_set",
                    "policyTtlMs": 86400000,
                },
                cookies=[],
                headers={},
            )

        def fake_post(url, **kw):
            calls.append(("POST", url, kw.get("json")))
            return SimpleNamespace(status_code=200, json=lambda: {"success": True}, cookies=[], headers={})

        client = NoiseClient(
            SimpleNamespace(timezone_resolver=lambda _p: "Asia/Tokyo"),
            {"hatch_sess": "s1"},
            account_id="acc-falco-1",
            proxy={"server": "http://127.0.0.1:18801"},
        )
        with patch("requests.get", side_effect=fake_get), patch("requests.post", side_effect=fake_post):
            ok1 = client._send_falco_turn_sync("vm-abc", thread_id=None)
            ok2 = client._send_falco_turn_sync("vm-abc", thread_id="thread-42")
        self.assertTrue(ok1)
        self.assertTrue(ok2)

        # GET /api/falco happens only once (cached), POST /api/falco happens twice
        gets = [u for m, u, _ in calls if m == "GET"]
        posts = [b for m, u, b in calls if m == "POST" and u.endswith("/api/falco")]
        self.assertEqual(len(gets), 1)
        self.assertEqual(len(posts), 2)

        # First batch includes page_load + chat_page_impression + chat_send_message with proxy timezone
        self.assertEqual(posts[0]["user"]["identifier"], "99887766")
        self.assertEqual(posts[0]["user"]["claims"], ["at.CLAIM"])
        ev_payloads_1 = [_json.loads(e["payload"]) for e in posts[0]["events"]]
        self.assertEqual([p["event_name"] for p in ev_payloads_1], ["hatch_page_load", "chat_page_impression", "chat_send_message"])
        self.assertEqual([p["client_timezone"] for p in ev_payloads_1], ["Asia/Tokyo", "Asia/Tokyo", "Asia/Tokyo"])

        # Second batch reuses cached identity and sends only chat_send_message for thread-42
        ev_names_2 = [_json.loads(e["payload"])["event_name"] for e in posts[1]["events"]]
        self.assertEqual(ev_names_2, ["chat_send_message"])
        pl2 = _json.loads(posts[1]["events"][0]["payload"])
        self.assertEqual(pl2["uri"], "https://muse.ai/thread/thread-42")
        self.assertEqual(pl2["vm_id"], "vm-abc")
        self.assertEqual(pl2["vm_hostname"], "vm-abc.metaaivm.com")
        self.assertEqual(pl2["client_timezone"], "Asia/Tokyo")

        # Fallback timezone without resolver defaults to America/Los_Angeles (never UTC)
        fallback_client = NoiseClient(SimpleNamespace(), {"hatch_sess": "s1"}, account_id="acc-falco-fallback")
        self.assertEqual(fallback_client._client_timezone(), "America/Los_Angeles")
        nc.invalidate_token_cache("acc-falco-1")


if __name__ == "__main__":
    unittest.main()
