"""Offline unit, API, and local-mock Chromium tests for auto_import."""
import asyncio
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="m2a-auto-import-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="auto-import-test-key",
)

from muse2api import app  # noqa: E402
from muse2api.auto_import import (  # noqa: E402
    AutoImportManager,
    DEFAULT_DEMO_LINE,
    generate_totp,
    normalize_totp_secret,
    parse_import_lines,
)
from muse2api.guided_login import GuidedLoginManager, detect_chromium  # noqa: E402
from muse2api.proxy_pool import ProxyPoolManager  # noqa: E402
from muse2api import store as store_mod  # noqa: E402
from muse2api.store import Store  # noqa: E402
from test_media_delete import Client  # noqa: E402

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # ASCII "12345678901234567890"


class TotpAndParserTests(unittest.TestCase):
    def test_rfc6238_sha1_vectors(self):
        self.assertEqual(generate_totp(RFC_SECRET, for_time=59, digits=8), ("94287082", 1))
        self.assertEqual(generate_totp(RFC_SECRET, for_time=59, digits=6), ("287082", 1))
        self.assertEqual(generate_totp(RFC_SECRET, for_time=1111111109, digits=6)[0], "081804")
        self.assertEqual(generate_totp(RFC_SECRET, for_time=1234567890, digits=6)[0], "005924")
        spaced = "jbsw y3dp-ehpk 3pxp"
        self.assertEqual(len(normalize_totp_secret(spaced)), 10)
        code, rem = generate_totp(spaced, for_time=60)
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())
        self.assertEqual(rem, 30)

    def test_invalid_totp_secrets(self):
        for bad in ("", "   ", "NOT!BASE32", "AAAA"):
            with self.assertRaises(ValueError):
                normalize_totp_secret(bad)

    def test_parse_import_lines_and_redaction(self):
        raw = "\n".join([
            "# comment line",
            "",
            DEFAULT_DEMO_LINE,
            "two@example.com|SuperSecretTwo",
            "three@example.com|SecretThree|jbsw y3dp ehpk 3pxp|socks5://u:PxSecret9@127.0.0.1:1080",
            "four@example.com|SecretFour||http://127.0.0.1:8080",
            "five@example.com|SecretFive|http://127.0.0.1:8081",
            "+14155550199|PhoneSecret",
            "bad-email|LeakPass1|JBSWY3DPEHPK3PXP",
            "nopass@example.com|",
            "bad2fa@example.com|LeakPass2|!!!BAD2FA!!!",
            "badpx@example.com|LeakPass3||ftp://user:LeakPx@1.2.3.4:21",
            "two@example.com|DupPass",
            "extra@example.com|a|b|c|d",
        ])
        items, errors = parse_import_lines(raw)
        self.assertEqual([c.email for c in items], [
            "demo.user@example.com",
            "two@example.com",
            "three@example.com",
            "four@example.com",
            "five@example.com",
            "+14155550199",
        ])
        self.assertTrue(items[0].has_2fa)
        self.assertFalse(items[1].has_2fa)
        self.assertEqual(items[2].totp_secret, "JBSWY3DPEHPK3PXP")
        self.assertEqual(items[2].proxy, {"server": "socks5://127.0.0.1:1080", "username": "u", "password": "PxSecret9"})
        self.assertFalse(items[3].has_2fa)
        self.assertEqual(items[3].proxy["server"], "http://127.0.0.1:8080")
        self.assertFalse(items[4].has_2fa)
        self.assertEqual(items[4].proxy["server"], "http://127.0.0.1:8081")
        self.assertEqual(len(errors), 6)

        err_blob = json.dumps(errors, ensure_ascii=False)
        for secret in ("LeakPass1", "LeakPass2", "!!!BAD2FA!!!", "LeakPass3", "LeakPx", "DupPass", "SuperSecretTwo", "PxSecret9"):
            self.assertNotIn(secret, err_blob)

        items[2].wipe()
        self.assertEqual(items[2].password, "")
        self.assertEqual(items[2].totp_secret, "")
        self.assertIsNone(items[2].proxy)


class ProxyPickTests(unittest.TestCase):
    def test_pick_proxy_1to1_and_balanced_sharing(self):
        pool = ProxyPoolManager(app.CFG)
        pool.entries = [
            {"id": "p1", "name": "us-1", "server": "http://127.0.0.1:18801", "enabled": True, "status": {"ok": True, "latency_ms": 100}},
            {"id": "p2", "name": "us-2", "server": "http://127.0.0.1:18802", "enabled": True, "status": {"ok": True, "latency_ms": 200}},
            {"id": "p3", "name": "off", "server": "http://127.0.0.1:18803", "enabled": False, "status": {"ok": True, "latency_ms": 10}},
        ]
        accounts = [
            {"id": "a1", "proxy": {"server": "http://127.0.0.1:18801"}},
        ]
        pick = pool.pick_proxy(accounts, allow_sharing=False)
        self.assertEqual(pick["id"], "p2")

        accounts.append({"id": "a2", "proxy": {"server": "http://127.0.0.1:18802"}})
        self.assertIsNone(pool.pick_proxy(accounts, allow_sharing=False))

        accounts.append({"id": "a3", "proxy": {"server": "http://127.0.0.1:18801"}})
        shared = pool.pick_proxy(accounts, allow_sharing=True)
        self.assertEqual(shared["id"], "p2")

    def test_hard_cap_five_accounts_per_proxy_every_path(self):
        from muse2api.proxy import MAX_ACCOUNTS_PER_PROXY
        self.assertEqual(MAX_ACCOUNTS_PER_PROXY, 5)

        pool = ProxyPoolManager(app.CFG)
        px1 = "http://127.0.0.1:18801"
        px2 = "http://127.0.0.1:18802"
        pool.entries = [
            {"id": "p1", "name": "us-1", "server": px1, "enabled": True, "status": {"ok": True}},
            {"id": "p2", "name": "us-2", "server": px2, "enabled": True, "status": {"ok": True}},
        ]
        # 1. auto_assign with allow_sharing=True caps at 5 per proxy (10 total for 2 proxies)
        store = Store(app.CFG)
        store.accounts = []
        for i in range(12):
            store.add_account({"hatch_sess": f"s{i}"}, label=f"u{i}@example.com")
        res = pool.auto_assign(store, only_unassigned=True, allow_sharing=True)
        self.assertEqual(res["assigned_count"], 10)
        self.assertEqual(res["remaining_unassigned"], 2)
        c1 = sum(1 for a in store.accounts if (a.get("proxy") or {}).get("server") == px1)
        c2 = sum(1 for a in store.accounts if (a.get("proxy") or {}).get("server") == px2)
        self.assertEqual((c1, c2), (5, 5))
        self.assertIsNone(pool.pick_proxy(store.accounts, allow_sharing=True))

        # 2. AutoImportManager._resolve_proxy blocks 6th inline and 6th pool row, allows existing
        new_cred = parse_import_lines(f"x@example.com|Pw1!||{px1}")[0][0]
        _, _, _, err = AutoImportManager._resolve_proxy(new_cred, None, pool, store.accounts, "pool", True)
        self.assertIsNotNone(err)
        self.assertIn("5/5", err)
        pool_cred = parse_import_lines("y@example.com|Pw1!")[0][0]
        _, _, _, err_pool = AutoImportManager._resolve_proxy(pool_cred, None, pool, store.accounts, "pool", True)
        self.assertIsNotNone(err_pool)
        existing_on_px1 = next(a for a in store.accounts if (a.get("proxy") or {}).get("server") == px1)
        same_cfg, _, _, err_same = AutoImportManager._resolve_proxy(new_cred, existing_on_px1, pool, store.accounts, "pool", True)
        self.assertIsNone(err_same)
        self.assertEqual(same_cfg["server"], px1)

        # 3. GuidedLoginManager._persist_cookies blocks without creating an orphan account
        before_n = len(store.accounts)
        with self.assertRaises(ValueError):
            GuidedLoginManager._persist_cookies(
                store=store,
                cookies={"hatch_sess": "orphan"},
                cookies_exp={},
                label="orphan@example.com",
                proxy={"server": px1, "username": "", "password": ""},
                save_proxy=True,
            )
        self.assertEqual(len(store.accounts), before_n)

        # 4. API endpoints enforce 409 (POST /admin/accounts single & batch, PATCH, guided-login/start)
        saved_accounts = copy.deepcopy(app.store.accounts)
        try:
            app.store.accounts = []
            for i in range(4):
                a = app.store.add_account({"hatch_sess": f"a{i}"}, label=f"k{i}@example.com")
                app.store.update_account(a["id"], proxy={"server": px1, "username": "u", "password": "old"})
            spare = app.store.add_account({"hatch_sess": "sp"}, label="spare@example.com")

            async def check():
                headers = {"Authorization": "Bearer auto-import-test-key"}
                async with Client(app.app, headers) as client:
                    # Batch of 2 would be 4+2=6 > 5 -> rejected atomically
                    rb = await client.post("/admin/accounts", json_data={
                        "batch": "b1 | hatch_sess=x1\nb2 | hatch_sess=x2",
                        "proxy": {"server": px1},
                    })
                    self.assertEqual(rb.status_code, 409)
                    self.assertEqual(len(app.store.accounts), 5)

                    # 5th account allowed
                    r5 = await client.post("/admin/accounts", json_data={
                        "label": "k4@example.com",
                        "cookies": {"hatch_sess": "a4"},
                        "proxy": {"server": px1},
                    })
                    self.assertEqual(r5.status_code, 200)

                    # 6th account blocked
                    r6 = await client.post("/admin/accounts", json_data={
                        "label": "k5@example.com",
                        "cookies": {"hatch_sess": "a5"},
                        "proxy": {"server": px1},
                    })
                    self.assertEqual(r6.status_code, 409)
                    self.assertEqual(len(app.store.accounts), 6)

                    # PATCH spare onto full proxy -> 409
                    rp = await client.request(
                        "PATCH",
                        f"/admin/accounts/{spare['id']}",
                        body=json.dumps({"proxy": {"server": px1}}).encode("utf-8"),
                        headers={"content-type": "application/json"},
                    )
                    self.assertEqual(rp.status_code, 409)

                    # PATCH existing account on px1 rotating password -> 200
                    k0 = app.store.accounts[0]
                    rp_same = await client.request(
                        "PATCH",
                        f"/admin/accounts/{k0['id']}",
                        body=json.dumps({"proxy": {"server": px1, "username": "u", "password": "new"}}).encode("utf-8"),
                        headers={"content-type": "application/json"},
                    )
                    self.assertEqual(rp_same.status_code, 200)

                    # Guided login start saving new account onto full proxy -> 409
                    rg = await client.post("/admin/guided-login/start", json_data={
                        "label": "g6",
                        "proxy_mode": "proxy",
                        "proxy": {"server": px1},
                        "save_proxy": True,
                    })
                    self.assertEqual(rg.status_code, 409)

            asyncio.run(check())
        finally:
            app.store.accounts = saved_accounts
            store_mod._write(app.store.cfg.accounts_file, saved_accounts)


class AutoImportManagerTests(unittest.TestCase):
    def test_upsert_inline_pool_exhausted_warning_and_redaction(self):
        store = Store(app.CFG)
        store.accounts = []
        existing = store.add_account({"hatch_sess": "old"}, label="Alice@Example.com")
        existing_px = {"server": "http://127.0.0.1:18801", "username": "", "password": ""}
        store.update_account(existing["id"], proxy=existing_px)

        pool = ProxyPoolManager(app.CFG)
        pool.entries = [
            {"id": "p1", "name": "us-1", "server": "http://127.0.0.1:18801", "enabled": True, "status": {"ok": True}},
        ]

        raw = "\n".join([
            "alice@example.com|AlicePass!|JBSWY3DPEHPK3PXP",
            "bob@example.com|BobPass!|JBSWY3DPEHPK3PXP|http://u:BobPx!@127.0.0.1:18899",
            "charlie@example.com|CharliePass!",
        ])
        creds, errors = parse_import_lines(raw)
        self.assertEqual(errors, [])

        started_calls = []

        class FakeGuided:
            def __init__(self):
                self._res = {}

            def get_capabilities(self, _):
                return {"available": True, "chrome_path": "/bin/true"}

            async def start_session(self, **kwargs):
                started_calls.append(kwargs)
                sid = f"s{len(started_calls)}"
                acc, updated = GuidedLoginManager._persist_cookies(
                    store=kwargs["store"],
                    cookies={"hatch_sess": f"sess-{sid}"},
                    cookies_exp={},
                    label=kwargs["label"],
                    account_id=kwargs["account_id"],
                    proxy=kwargs["proxy"],
                    save_proxy=kwargs["save_proxy"],
                )
                self._res[sid] = {
                    "session_id": sid,
                    "status": "succeeded",
                    "account_id": acc["id"],
                    "updated": updated,
                    "cookie_count": 1,
                }
                return {"session_id": sid, "login_url": f"/guided-login/{sid}?token=tok"}

            async def wait_session(self, sid):
                return self._res[sid]

            async def cancel_session(self, sid):
                return True

        http_seen = []
        browser_seen = []

        async def fake_http(aid):
            http_seen.append(aid)
            return {"ok": True, "exit_ip": "198.51.100.1"}

        async def fake_browser(aid):
            browser_seen.append(aid)
            if aid == existing["id"]:
                return {"ok": True, "quota_found": True, "weekly_used_pct": 12}
            return {"ok": False, "message": "quota failed"}

        async def run():
            mgr = AutoImportManager()
            job = await mgr.start_job(
                creds=creds,
                store=store,
                proxy_pool=pool,
                guided_manager=FakeGuided(),
                http_test_fn=fake_http,
                browser_test_fn=fake_browser,
                upsert_by_label=True,
                proxy_mode="pool",
                allow_proxy_sharing=False,
                run_http_test=True,
                run_browser_test=True,
            )
            return await mgr.wait_job(job["job_id"])

        done = asyncio.run(run())
        self.assertEqual(done["status"], "finished")
        self.assertEqual(done["counts"]["succeeded"], 1)
        self.assertEqual(done["counts"]["warning"], 1)
        self.assertEqual(done["counts"]["failed"], 1)

        # Alice updated existing account reusing existing proxy
        r0 = done["rows"][0]
        self.assertTrue(r0["updated"])
        self.assertEqual(r0["account_id"], existing["id"])
        self.assertEqual(r0["proxy_source"], "existing")
        self.assertFalse(started_calls[0]["save_proxy"])
        self.assertEqual(started_calls[0]["proxy"], existing_px)

        # Bob created with inline proxy, saved as warning due to browser test failure
        r1 = done["rows"][1]
        self.assertFalse(r1["updated"])
        self.assertEqual(r1["proxy_source"], "inline")
        self.assertTrue(started_calls[1]["save_proxy"])
        bob_acc = store.get_account(r1["account_id"])
        self.assertEqual(bob_acc["proxy"]["server"], "http://127.0.0.1:18899")
        self.assertEqual(len(http_seen), 2)
        self.assertEqual(len(browser_seen), 2)

        # Charlie blocked when pool exhausted (never started Chromium directly)
        r2 = done["rows"][2]
        self.assertEqual(r2["status"], "failed")
        self.assertEqual(len(started_calls), 2)

        # No secrets leaked into job output or accounts file
        blob = json.dumps(done, ensure_ascii=False) + Path(app.CFG.accounts_file).read_text(encoding="utf-8")
        for sec in ("AlicePass!", "BobPass!", "CharliePass!", "JBSWY3DPEHPK3PXP"):
            self.assertNotIn(sec, blob)
        self.assertNotIn("BobPx!", json.dumps(done, ensure_ascii=False))

    def test_api_routes_auth_parse_and_conflict(self):
        saved_accounts = copy.deepcopy(app.store.accounts)
        try:
            app.store.accounts = []
            existing = app.store.add_account({"hatch_sess": "s0"}, label="exist@example.com")

            async def check():
                async with Client(app.app, {}) as client:
                    r = await client.post("/admin/auto-import/parse", json_data={"lines": DEFAULT_DEMO_LINE})
                    self.assertEqual(r.status_code, 401)

                headers = {"Authorization": "Bearer auto-import-test-key"}
                async with Client(app.app, headers) as client:
                    r = await client.post("/admin/auto-import/parse", json_data={
                        "lines": "exist@example.com|SecretA|JBSWY3DPEHPK3PXP\nnew@example.com|SecretB\n"
                    })
                    self.assertEqual(r.status_code, 200)
                    body = r.json()
                    self.assertEqual(body["count"], 2)
                    self.assertEqual(body["items"][0]["existing_id"], existing["id"])
                    self.assertIsNone(body["items"][1]["existing_id"])
                    self.assertNotIn("SecretA", json.dumps(body))
                    self.assertNotIn("SecretB", json.dumps(body))

                    r_bad = await client.post("/admin/auto-import/start", json_data={
                        "lines": "bad|SecretLeak!|JBSWY3DPEHPK3PXP"
                    })
                    self.assertEqual(r_bad.status_code, 400)
                    self.assertNotIn("SecretLeak!", r_bad.body.decode("utf-8"))

                    gate = asyncio.Event()

                    class BlockingGuided:
                        def get_capabilities(self, _):
                            return {"available": True, "chrome_path": "/bin/true"}

                        async def start_session(self, **kwargs):
                            return {"session_id": "blk1", "login_url": "/guided-login/blk1?token=t"}

                        async def wait_session(self, _sid):
                            await gate.wait()
                            return {"session_id": "blk1", "status": "cancelled"}

                        async def cancel_session(self, _sid):
                            gate.set()
                            return True

                    fake_guided = BlockingGuided()
                    mgr = AutoImportManager()
                    with patch.object(app, "guided_login_manager", fake_guided), \
                         patch.object(app, "auto_import_manager", mgr):
                        r1 = await client.post("/admin/auto-import/start", json_data={
                            "lines": "new@example.com|SecretRun!",
                            "proxy_mode": "default",
                        })
                        self.assertEqual(r1.status_code, 200)
                        jid = r1.json()["job_id"]
                        await asyncio.sleep(0.05)

                        r2 = await client.post("/admin/auto-import/start", json_data={
                            "lines": "other@example.com|SecretRun2!",
                            "proxy_mode": "default",
                        })
                        self.assertEqual(r2.status_code, 409)

                        rc = await client.post(f"/admin/auto-import/cancel/{jid}")
                        self.assertEqual(rc.status_code, 200)
                        self.assertEqual(rc.json()["status"], "cancelled")
                        await mgr.wait_job(jid)

            asyncio.run(check())
        finally:
            app.store.accounts = saved_accounts
            store_mod._write(app.store.cfg.accounts_file, saved_accounts)


class LocalMockChromiumTests(unittest.TestCase):
    def test_real_chromium_paste_flow_and_bot_check_pause(self):
        chrome = detect_chromium("")
        if not chrome:
            self.skipTest("Chrome/Chromium not installed")

        state = {"events": [], "challenge_email": "gate@example.com"}

        class MockHandler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send_html(self, html: str, cookie: str | None = None):
                data = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/":
                    self._send_html(
                        "<html><body style='min-height:2200px'>"
                        "<div style='height:900px'>spacer</div>"
                        "<h1>Log in or create an account</h1>"
                        "<form method='POST' action='/step1'>"
                        "<input aria-label='Mobile number or email' placeholder='Mobile number or email' name='id'>"
                        "<button type='submit'>Continue</button>"
                        "</form></body></html>"
                    )
                elif self.path == "/done":
                    self._send_html("<html><body><h1>Welcome</h1></body></html>")
                elif self.path == "/password":
                    self._send_html(
                        "<html><body><h1>Enter your password</h1>"
                        "<form method='POST' action='/step2'>"
                        "<input type='password' autocomplete='current-password' aria-label='Password' placeholder='Password' name='pass'>"
                        "<button type='submit'>Next</button>"
                        "</form></body></html>"
                    )
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                form = parse_qs(self.rfile.read(length).decode("utf-8"))
                if self.path == "/step1":
                    val = (form.get("id") or [""])[0]
                    state["events"].append(("email", val))
                    if val == state["challenge_email"]:
                        self._send_html(
                            "<html><body><h2>Please verify you are human</h2>"
                            "<div class='g-recaptcha'></div></body></html>"
                        )
                    else:
                        # Mirror live muse.ai Step 2: email OTP default with "Use password instead"
                        self._send_html(
                            "<html><body><h1>Enter your code to log in</h1>"
                            "<p>To log in, enter the code we sent to demo.</p>"
                            "<form method='POST' action='/email-otp'>"
                            "<input type='text' autocomplete='one-time-code' inputmode='numeric' aria-label='6-digit security code' name='email_code'>"
                            "<button type='submit'>Next</button>"
                            "</form>"
                            "<button type='button' onclick=\"location.href='/password'\">Use password instead</button>"
                            "</body></html>"
                        )
                elif self.path == "/email-otp":
                    state["events"].append(("email_otp_wrong", (form.get("email_code") or [""])[0]))
                    self._send_html("<html><body><p>Should not have submitted email OTP</p></body></html>")
                elif self.path == "/step2":
                    val = (form.get("pass") or [""])[0]
                    state["events"].append(("password", val))
                    # Mirror live muse.ai Step 4: 2FA method radio selector
                    self._send_html(
                        "<html><body><h1>Confirm your Meta Account</h1>"
                        "<form method='POST' action='/step2b'>"
                        "<label><input type='radio' name='two-factor-method' value='999' checked> Recovery Code</label>"
                        "<label><input type='radio' name='two-factor-method' value='111'> My Authentication App (Authenticator App)</label>"
                        "<button type='submit'>Next</button>"
                        "</form></body></html>"
                    )
                elif self.path == "/step2b":
                    state["events"].append(("2fa_method", (form.get("two-factor-method") or [""])[0]))
                    self._send_html(
                        "<html><body><h1>Go to your authenticator app</h1>"
                        "<form method='POST' action='/step3'>"
                        "<input type='text' autocomplete='one-time-code' inputmode='numeric' aria-label='Confirmation code' placeholder='Confirmation code' name='approvals_code'>"
                        "<button type='submit'>Next</button>"
                        "</form></body></html>"
                    )
                elif self.path == "/step3":
                    code = (form.get("approvals_code") or [""])[0]
                    state["events"].append(("totp", code))
                    self._send_html(
                        "<html><body><h1>Signed in</h1></body></html>",
                        cookie="hatch_sess=mock-sess-ok; HttpOnly; Path=/",
                    )

        server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            store = Store(app.CFG)
            store.accounts = []
            pool = ProxyPoolManager(app.CFG)
            pool.entries = []
            guided = GuidedLoginManager()
            mgr = AutoImportManager()

            creds, errs = parse_import_lines(
                f"demo.user@example.com|DemoPass123!|{RFC_SECRET}\n"
                f"gate@example.com|GatePass123!|{RFC_SECRET}\n"
            )
            self.assertEqual(errs, [])

            async def run():
                job = await mgr.start_job(
                    creds=creds,
                    store=store,
                    proxy_pool=pool,
                    guided_manager=guided,
                    http_test_fn=lambda aid: asyncio.sleep(0, result={"ok": True}),
                    browser_test_fn=lambda aid: asyncio.sleep(0, result={"ok": True}),
                    proxy_mode="default",
                    start_url=url,
                    site_host="127.0.0.1",
                    timeout=60,
                    action_cooldown=0.4,
                    stall_seconds=8.0,
                )
                jid = job["job_id"]
                saw_needs_human = False
                for _ in range(90):
                    cur = mgr.get_job(jid)
                    if cur["rows"][1]["status"] == "needs_human":
                        saw_needs_human = True
                        self.assertTrue(cur["rows"][1]["login_url"])
                        await mgr.skip_current(jid, guided)
                        break
                    if cur["status"] != "running":
                        break
                    await asyncio.sleep(0.5)
                done = await mgr.wait_job(jid)
                return done, saw_needs_human

            done, saw_needs_human = asyncio.run(run())
            self.assertEqual(done["rows"][0]["status"], "succeeded", done)
            self.assertEqual(done["rows"][1]["status"], "skipped", done)
            self.assertTrue(saw_needs_human, done)
            self.assertEqual(len(store.accounts), 1)
            self.assertEqual(store.accounts[0]["cookies"]["hatch_sess"], "mock-sess-ok")
            # Gate row must stop right after email and never submit password.
            pw_events = [v for k, v in state["events"] if k == "password"]
            self.assertEqual(pw_events, ["DemoPass123!"])
            self.assertNotIn("email_otp_wrong", [k for k, _ in state["events"]])
            self.assertEqual([v for k, v in state["events"] if k == "2fa_method"], ["111"])
            # Paused gate row must capture a real JPEG screenshot and gate it behind auth.
            shot_url = done["rows"][1].get("screenshot_url")
            shot_file = done["rows"][1].get("screenshot_file")
            self.assertTrue(shot_url and shot_file, done["rows"][1])
            self.assertIsNone(done["rows"][0].get("screenshot_url"))
            shot_path = mgr.get_screenshot_path(done["job_id"], 1, app.CFG.data_dir)
            self.assertTrue(shot_path and Path(shot_path).is_file())
            self.assertTrue(Path(shot_path).read_bytes().startswith(b"\xff\xd8"))
            self.assertEqual(os.stat(shot_path).st_mode & 0o777, 0o600)

            async def check_shot_route():
                with patch.object(app, "auto_import_manager", mgr):
                    async with Client(app.app, {}) as unauth:
                        r401 = await unauth.request("GET", shot_url)
                        self.assertEqual(r401.status_code, 401)
                    async with Client(app.app, {"Authorization": "Bearer auto-import-test-key"}) as authed:
                        r200 = await authed.request("GET", shot_url)
                        self.assertEqual(r200.status_code, 200)
                        self.assertTrue(r200.body.startswith(b"\xff\xd8"))
                        r404 = await authed.request("GET", f"/admin/auto-import/screenshot/{done['job_id']}/0")
                        self.assertEqual(r404.status_code, 404)

            asyncio.run(check_shot_route())
        finally:
            server.shutdown()
            server.server_close()

    def test_error_screenshot_validation_and_pruning(self):
        from muse2api.auto_import import save_error_screenshot
        with tempfile.TemporaryDirectory(prefix="m2a-shot-") as tmp:
            self.assertIsNone(save_error_screenshot(tmp, "abc", 0, "err", b"not-a-jpeg"))
            s1 = save_error_screenshot(tmp, "abc", 0, "err", b"\xff\xd8\xff\xe0one", max_files=2)
            s2 = save_error_screenshot(tmp, "abc", 1, "err", b"\xff\xd8\xff\xe0two", max_files=2)
            os.utime(s1[1], (1000, 1000))
            os.utime(s2[1], (2000, 2000))
            s3 = save_error_screenshot(tmp, "abc", 2, "err", b"\xff\xd8\xff\xe0three", max_files=2)
            remaining = sorted(p.name for p in Path(tmp).glob("*.jpg"))
            self.assertEqual(len(remaining), 2)
            self.assertNotIn(s1[0], remaining)
            self.assertIn(s3[0], remaining)

    def test_four_column_email_pass_2fa_cookies_compatibility(self):
        from muse2api.auto_import import parse_import_lines

        batch_text = "\n".join([
            "alice@gmail.com|Pass=WithEq!1|JBSWY3DPEHPK3PXP|hatch_sess=s1|extra; hatch_vml=v1",
            "bob@gmail.com||JBSWY3DPEHPK3PXP|hatch_sess=s2; __Host-hatch_one_tap=ot2",
            "legacy-label | hatch_sess=s3; hatch_vml=v3",
            "hatch_sess=s4; hatch_vml=v4",
        ])
        parsed = app.parse_batch(batch_text)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[0], ("alice@gmail.com", {"hatch_sess": "s1|extra", "hatch_vml": "v1"}))
        self.assertEqual(parsed[1], ("bob@gmail.com", {"hatch_sess": "s2", "__Host-hatch_one_tap": "ot2"}))
        self.assertEqual(parsed[2], ("legacy-label", {"hatch_sess": "s3", "hatch_vml": "v3"}))
        self.assertEqual(parsed[3], ("", {"hatch_sess": "s4", "hatch_vml": "v4"}))

        creds, errs = parse_import_lines(
            "alice@gmail.com|Pass123!|JBSWY3DPEHPK3PXP|hatch_sess=s1|extra; hatch_vml=v1"
        )
        self.assertEqual(errs, [])
        self.assertEqual(len(creds), 1)
        self.assertEqual(creds[0].email, "alice@gmail.com")
        self.assertEqual(creds[0].password, "Pass123!")
        self.assertEqual(creds[0].totp_secret, "JBSWY3DPEHPK3PXP")
        self.assertIsNone(creds[0].proxy)

    def test_cookie_auto_detect_extra_pipe_columns(self):
        batch_text = "\n".join([
            "ray@sc.us|dpr=1; hatch_sess=sess1",
            "nat@sc.us|_fbp=1; hatch_sess=sess2; hatch_native_auth_device=dev2|BQQ7EI",
            "nic@sc.us|_fbp=2; dpr=2; hatch_sess=sess3|QV6MA9",
            "ste@sc.us|Pass=Eq!1|hatch_sess=sess4; dpr=1.25|E3AMQO|https://muse.ai/join?code=E3AMQO",
            "hatch_sess=sess5; dpr=1|INV123",
            'json@sc.us|{"hatch_sess": "sess6", "dpr": "1"}|INV456',
            "email@only.us|Pass123!|JBSWY3DPEHPK3PXP|http://user:pass@1.2.3.4:8080",
        ])
        parsed = app.parse_batch(batch_text)
        self.assertEqual(parsed, [
            ("ray@sc.us", {"dpr": "1", "hatch_sess": "sess1"}),
            ("nat@sc.us", {"_fbp": "1", "hatch_sess": "sess2", "hatch_native_auth_device": "dev2"}),
            ("nic@sc.us", {"_fbp": "2", "dpr": "2", "hatch_sess": "sess3"}),
            ("ste@sc.us", {"hatch_sess": "sess4", "dpr": "1.25"}),
            ("", {"hatch_sess": "sess5", "dpr": "1"}),
            ("json@sc.us", {"hatch_sess": "sess6", "dpr": "1"}),
        ])

        # Single-line cookie_header input extracts both label and clean cookies
        lbl, ck = app.parse_cookie_input(
            "nic@sc.us|_fbp=2; hatch_sess=sess3|QV6MA9"
        )
        self.assertEqual(lbl, "nic@sc.us")
        self.assertEqual(ck, {"_fbp": "2", "hatch_sess": "sess3"})

        # Multi-line pretty JSON works in batch mode too
        pretty = app.parse_batch('{\n  "hatch_sess": "pretty1",\n  "dpr": "1"\n}')
        self.assertEqual(pretty, [("", {"hatch_sess": "pretty1", "dpr": "1"})])

        # End-to-end POST /admin/accounts and POST /admin/accounts/{id}/cookies
        saved_accounts = copy.deepcopy(app.store.accounts)
        try:
            app.store.accounts = []
            headers = {"Authorization": "Bearer auto-import-test-key"}

            async def _run():
                async with Client(app.app, headers) as client:
                    r1 = await client.post("/admin/accounts", json_data={
                        "label": "",
                        "cookie_header": "nat@sc.us|_fbp=1; hatch_sess=sess2|BQQ7EI",
                    })
                    self.assertEqual(r1.status_code, 200, r1.body)
                    aid = r1.json()["added"][0]["id"]
                    self.assertEqual(r1.json()["added"][0]["label"], "nat@sc.us")
                    self.assertEqual(app.store.get_account(aid)["cookies"], {
                        "_fbp": "1",
                        "hatch_sess": "sess2",
                    })

                    r_override = await client.post("/admin/accounts", json_data={
                        "label": "custom-label",
                        "cookie_header": "nic@sc.us|hatch_sess=sess3; dpr=2|QV6MA9",
                    })
                    self.assertEqual(r_override.status_code, 200, r_override.body)
                    self.assertEqual(r_override.json()["added"][0]["label"], "custom-label")
                    oid = r_override.json()["added"][0]["id"]
                    self.assertEqual(app.store.get_account(oid)["cookies"], {
                        "hatch_sess": "sess3",
                        "dpr": "2",
                    })

                    r2 = await client.post(f"/admin/accounts/{aid}/cookies", json_data={
                        "cookie_header": "nat@sc.us|hatch_sess=sess_new; dpr=2|QV6MA9",
                    })
                    self.assertEqual(r2.status_code, 200, r2.body)
                    self.assertEqual(app.store.get_account(aid)["cookies"], {
                        "hatch_sess": "sess_new",
                        "dpr": "2",
                    })

            asyncio.run(_run())
        finally:
            app.store.accounts = saved_accounts


if __name__ == "__main__":
    unittest.main()
