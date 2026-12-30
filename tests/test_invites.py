"""Offline unit tests for curl_cffi HTTP helpers and cache-first Muse invite routes."""
import asyncio
import copy
import csv
import io
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-invite-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="invite-test-key",
)

from muse2api import app  # noqa: E402
from muse2api import engine as engine_mod  # noqa: E402
from muse2api.engine import MuseAuthError, MuseEngine, MuseProxyError  # noqa: E402
from muse2api import store as store_mod  # noqa: E402
from test_media_delete import Client, Response  # noqa: E402


class QueryClient(Client):
    async def request(self, method, path, body=b"", headers=None):
        raw_path, _, qs = path.partition("?")
        if not qs:
            return await super().request(method, path, body=body, headers=headers)
        hdr = {**self.headers, **(headers or {})}
        hdr["content-length"] = str(len(body))
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": method, "scheme": "http", "path": raw_path,
            "raw_path": raw_path.encode(), "query_string": qs.encode(), "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in hdr.items()],
            "server": ("test", 80), "client": ("test", 1),
        }
        messages = []
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)

        await self.app(scope, receive, send)
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        return Response(status, b"".join(m.get("body", b"") for m in messages))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeCookie:
    def __init__(self, name: str, value: str, expires: int | None = None) -> None:
        self.name = name
        self.value = value
        self.expires = expires


class _FakeCurlCookies:
    def __init__(self, jar_items) -> None:
        self.jar = list(jar_items)

    def __iter__(self):
        # curl_cffi Cookies iterates cookie name strings; .jar iterates Cookie objects
        return iter(c.name for c in self.jar)


class _FakeResp:
    def __init__(self, status_code: int, payload: dict | None = None, cookies=None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.cookies = cookies if cookies is not None else []

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class InviteTests(unittest.TestCase):
    def test_muse_http_request_uses_curl_cffi_chrome_impersonation_and_jar_cookies(self):
        captured = {}
        fake_resp = _FakeResp(
            200,
            {"ok": True},
            cookies=_FakeCurlCookies([_FakeCookie("hatch_vml", "vml-cffi", 1900008888)]),
        )

        def fake_cffi_request(method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["kwargs"] = kwargs
            return fake_resp

        fake_curl_cffi = types.ModuleType("curl_cffi")
        fake_curl_cffi.requests = types.SimpleNamespace(
            request=fake_cffi_request,
            exceptions=types.SimpleNamespace(RequestException=RuntimeError),
        )
        with patch.dict(sys.modules, {"curl_cffi": fake_curl_cffi}):
            resp = engine_mod._muse_http_request(
                "GET",
                "https://muse.ai/api/hatch/invite",
                headers={"Accept": "*/*", "Referer": "https://muse.ai/"},
                timeout=15,
                proxies={"http": "http://127.0.0.1:9999", "https": "http://127.0.0.1:9999"},
            )
        self.assertIs(resp, fake_resp)
        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["kwargs"]["impersonate"], engine_mod.MUSE_CHROME_IMPERSONATE)
        self.assertIs(captured["kwargs"]["default_headers"], False)
        self.assertEqual(captured["kwargs"]["headers"]["User-Agent"], engine_mod.MUSE_CHROME_UA)
        self.assertEqual(
            captured["kwargs"]["headers"]["sec-ch-ua"],
            engine_mod.MUSE_CHROME_CLIENT_HINTS["sec-ch-ua"],
        )
        self.assertNotIn("Upgrade-Insecure-Requests", captured["kwargs"]["headers"])
        self.assertNotIn("Sec-Fetch-User", captured["kwargs"]["headers"])
        self.assertEqual(
            engine_mod._iter_response_cookies(resp),
            [("hatch_vml", "vml-cffi", 1900008888)],
        )

    def test_fetch_invite_http_eligible_exhausted_rotation_and_errors(self):
        with patch("requests.get", return_value=_FakeResp(
            200,
            {
                "invite_state": "ELIGIBLE",
                "code": "WN92Z6",
                "invite_link": "https://muse.ai/join",
                "max_uses": 30,
                "use_count": 0,
                "uses_remaining": 30,
                "has_redeemed_invite_code": True,
                "title": "Invite friends",
                "subtitle": "30 uses left.",
                "share_text": "Code: WN92Z6",
                "reward": None,
            },
            cookies=[_FakeCookie("hatch_vml", "vml-rotated", 1900001234)],
        )):
            res = MuseEngine.fetch_invite_http({"hatch_sess": "s1"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["rotated"])
        self.assertEqual(res["cookies"]["hatch_vml"], "vml-rotated")
        self.assertEqual(res["cookies_exp"]["hatch_vml"], 1900001234)
        self.assertEqual(res["invite"]["code"], "WN92Z6")
        self.assertEqual(res["invite"]["uses_remaining"], 30)

        with patch("requests.get", return_value=_FakeResp(
            200,
            {
                "invite_state": "EXHAUSTED",
                "code": None,
                "invite_link": "https://muse.ai/join",
                "max_uses": 30,
                "use_count": 30,
                "uses_remaining": 0,
                "has_redeemed_invite_code": True,
            },
        )):
            res2 = MuseEngine.fetch_invite_http({"hatch_sess": "s1"})
        self.assertEqual(res2["invite"]["invite_state"], "EXHAUSTED")
        self.assertIsNone(res2["invite"]["code"])
        self.assertEqual(res2["invite"]["uses_remaining"], 0)

        with patch("requests.get", return_value=_FakeResp(401)):
            with self.assertRaises(MuseAuthError):
                MuseEngine.fetch_invite_http({"hatch_sess": "bad"})

        with patch("requests.get", return_value=_FakeResp(407)):
            with self.assertRaises(MuseProxyError):
                MuseEngine.fetch_invite_http(
                    {"hatch_sess": "s1"},
                    proxy={"server": "http://127.0.0.1:8888", "username": "u", "password": "p"},
                )

    def test_invite_routes_cache_first_jitter_and_export_formats(self):
        saved = copy.deepcopy(app.store.accounts)
        try:
            app.store.accounts = []
            a1 = app.store.add_account({"hatch_sess": "s1"}, label="acc-eligible")
            a2 = app.store.add_account({"hatch_sess": "s2"}, label="acc-exhausted")
            a3 = app.store.add_account({"hatch_sess": "s3"}, label="acc-third")
            calls = []

            def fake_fetch(cookies, expires=None, proxy=None):
                sess = cookies.get("hatch_sess")
                calls.append(sess)
                if sess == "s1":
                    return {
                        "ok": True,
                        "invite": {
                            "invite_state": "ELIGIBLE",
                            "code": "CODE11",
                            "invite_link": "https://muse.ai/join",
                            "max_uses": 30,
                            "use_count": 1,
                            "uses_remaining": 29,
                            "has_redeemed_invite_code": True,
                            "checked_at": 1796370000,
                        },
                        "cookies": cookies,
                        "cookies_exp": expires or {},
                        "rotated": False,
                    }
                if sess == "s2":
                    return {
                        "ok": True,
                        "invite": {
                            "invite_state": "EXHAUSTED",
                            "code": None,
                            "invite_link": "https://muse.ai/join",
                            "max_uses": 30,
                            "use_count": 30,
                            "uses_remaining": 0,
                            "has_redeemed_invite_code": True,
                            "checked_at": 1796370001,
                        },
                        "cookies": cookies,
                        "cookies_exp": expires or {},
                        "rotated": False,
                    }
                return {
                    "ok": True,
                    "invite": {
                        "invite_state": "ELIGIBLE",
                        "code": "CODE33",
                        "invite_link": "https://muse.ai/join",
                        "max_uses": 30,
                        "use_count": 0,
                        "uses_remaining": 30,
                        "has_redeemed_invite_code": True,
                        "checked_at": 1796370002,
                    },
                    "cookies": cookies,
                    "cookies_exp": expires or {},
                    "rotated": False,
                }

            async def check():
                headers = {"Authorization": "Bearer invite-test-key"}
                async with QueryClient(app.app, headers) as client:
                    with patch.object(app.engine, "fetch_invite_http", side_effect=fake_fetch):
                        # 1. First per-account call hits upstream and caches
                        r_one = await client.post(f"/admin/accounts/{a1['id']}/invite")
                        self.assertEqual(r_one.status_code, 200)
                        self.assertFalse(r_one.json()["cached"])
                        self.assertEqual(r_one.json()["invite"]["code"], "CODE11")
                        self.assertEqual(calls, ["s1"])

                        # 2. Second per-account call returns cache without hitting upstream
                        r_cached = await client.post(f"/admin/accounts/{a1['id']}/invite")
                        self.assertEqual(r_cached.status_code, 200)
                        self.assertTrue(r_cached.json()["cached"])
                        self.assertEqual(calls, ["s1"])

                        # 3. Missing-only refresh skips a1 (cached) and fetches a2 + a3 with jitter
                        sleeps = []
                        with patch.object(app, "INVITE_BATCH_JITTER", (0.2, 0.2)), \
                             patch.object(app.time, "sleep", side_effect=lambda sec: sleeps.append(sec)):
                            r_missing = await client.post("/admin/invites/refresh")
                        self.assertEqual(r_missing.status_code, 200)
                        self.assertEqual(calls, ["s1", "s2", "s3"])
                        self.assertEqual(len(sleeps), 1)

                        # 4. Repeating missing-only refresh performs zero upstream calls
                        r_noop = await client.post("/admin/invites/refresh")
                        self.assertEqual(r_noop.status_code, 200)
                        self.assertEqual(calls, ["s1", "s2", "s3"])

                        # 5. force=true re-fetches single account and all accounts with jitter
                        r_force_one = await client.post(f"/admin/accounts/{a1['id']}/invite?force=true")
                        self.assertEqual(r_force_one.status_code, 200)
                        self.assertFalse(r_force_one.json()["cached"])
                        self.assertEqual(calls, ["s1", "s2", "s3", "s1"])

                    # 6. Exports with default refresh=false hit zero upstream endpoints
                    r_codes = await client.get("/admin/invites/export?format=codes&only_available=true")
                    self.assertEqual(r_codes.status_code, 200)
                    self.assertEqual(r_codes.body.decode("utf-8").strip().splitlines(), ["CODE11", "CODE33"])

                    r_single = await client.get(f"/admin/invites/export?format=codes&account_id={a1['id']}")
                    self.assertEqual(r_single.status_code, 200)
                    self.assertEqual(r_single.body.decode("utf-8").strip(), "CODE11")

                    r_txt = await client.get("/admin/invites/export?format=txt")
                    self.assertEqual(r_txt.status_code, 200)
                    txt_lines = r_txt.body.decode("utf-8").strip().splitlines()
                    self.assertEqual(len(txt_lines), 3)
                    self.assertIn("acc-eligible | CODE11 | 29/30 | ELIGIBLE", txt_lines[0])
                    self.assertIn("acc-exhausted | - | 0/30 | EXHAUSTED", txt_lines[1])

                    r_csv = await client.get("/admin/invites/export?format=csv&only_available=false")
                    self.assertEqual(r_csv.status_code, 200)
                    rows = list(csv.reader(io.StringIO(r_csv.body.decode("utf-8"))))
                    self.assertEqual(len(rows), 4)
                    self.assertEqual(rows[0][4], "code")
                    self.assertEqual(rows[1][4], "CODE11")
                    self.assertEqual(rows[2][3], "EXHAUSTED")
                    self.assertEqual(rows[3][4], "CODE33")

            asyncio.run(check())
        finally:
            app.store.accounts = saved
            store_mod._write(app.store.cfg.accounts_file, saved)

    def test_iter_response_cookies_parses_max_age_and_expires_when_jar_expires_is_none(self):
        class _FakeHeaders:
            def __init__(self, items):
                self._items = list(items)

            def get_list(self, name):
                low = name.lower()
                return [v for k, v in self._items if k.lower() == low]

        jar_items = [
            _FakeCookie("hatch_vml", "", expires=None),
            _FakeCookie("hatch_vml", "fresh-tok", expires=None),
            _FakeCookie("hatch_sess", "sess-tok", expires=None),
        ]
        headers = _FakeHeaders([
            ("Set-Cookie", "hatch_vml=deleted; Max-Age=0; Path=/; SameSite=Lax; HttpOnly; Secure"),
            ("Set-Cookie", "hatch_vml=fresh-tok; Max-Age=172800; Path=/; Domain=.muse.ai; SameSite=Lax; HttpOnly; Secure"),
            ("Set-Cookie", "hatch_sess=sess-tok; Expires=Wed, 07 Jan 2027 00:00:00 GMT; Path=/; HttpOnly; Secure"),
        ])
        resp = types.SimpleNamespace(cookies=_FakeCurlCookies(jar_items), headers=headers)
        with patch.object(engine_mod.time, "time", return_value=1700000000.0):
            parsed = engine_mod._iter_response_cookies(resp)

        by_name = {n: (v, e) for n, v, e in parsed}
        self.assertEqual(by_name["hatch_vml"][0], "fresh-tok")
        self.assertEqual(by_name["hatch_vml"][1], 1700000000 + 172800)
        self.assertEqual(by_name["hatch_sess"][0], "sess-tok")
        self.assertEqual(by_name["hatch_sess"][1], 1799280000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
