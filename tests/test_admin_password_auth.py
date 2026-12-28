"""Offline tests for Admin password/PIN cookie auth, rate limiting, and CSRF checks."""
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src" / "muse2api" / "app.py"


async def asgi_call(app, method, path, headers=None, body=b"", client_host="127.0.0.1"):
    hdr = dict(headers or {})
    if body:
        hdr.setdefault("content-type", "application/json")
        hdr["content-length"] = str(len(body))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in hdr.items()],
        "server": ("127.0.0.1", 18610),
        "client": (client_host, 54321),
    }
    sent = False
    messages = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    async def send(msg):
        messages.append(msg)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    raw_headers = [(k.decode().lower(), v.decode()) for k, v in start.get("headers", [])]
    payload = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], raw_headers, payload


def extract_cookie(headers, name="m2a_admin_session"):
    for k, v in headers:
        if k == "set-cookie" and v.startswith(name + "="):
            return v.split(";", 1)[0]
    return ""


async def run_tests():
    with tempfile.TemporaryDirectory(prefix="muse-admin-auth-") as home:
        os.environ.update(
            MUSE2API_HOME=home,
            MUSE2API_PROFILE_ROOT=home,
            MUSE2API_KEY="m2a_test_secret_key",
            MUSE2API_ADMIN_PASSWORD="",
            MUSE2API_ADMIN_NO_AUTH="0",
        )
        src_dir = SOURCE.parents[1]
        if str(src_dir) not in sys.path:
            sys.path.insert(0, str(src_dir))
        for name in ("muse2api.config", "muse2api.store", "muse2api.engine", "muse2api.cdp"):
            sys.modules.pop(name, None)
        spec = importlib.util.spec_from_file_location("admin_auth_target", SOURCE)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        app = mod.app

        # 1. Unauthenticated initial status on loopback: setup does not require API key
        st, _, body = await asgi_call(app, "GET", "/admin/auth/status")
        assert st == 200
        info = json.loads(body)
        assert info["authenticated"] is False and info["password_configured"] is False
        assert info["setup_needs_key"] is False

        # 2. Remote caller (with X-Forwarded-For) cannot setup without API key
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/setup",
            headers={"x-forwarded-for": "203.0.113.5"},
            body=json.dumps({"password": "1234"}).encode(),
        )
        assert st == 401

        # 2b. Cross-origin webpage on loopback cannot hijack initial setup
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/setup",
            headers={"host": "127.0.0.1:18610", "origin": "https://evil.example"},
            body=json.dumps({"password": "evil"}).encode(),
        )
        assert st == 403
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/setup",
            headers={"host": "127.0.0.1:18610", "sec-fetch-site": "cross-site"},
            body=json.dumps({"password": "evil"}).encode(),
        )
        assert st == 403

        # 3. Local setup succeeds, sets HttpOnly cookie, grants access to /admin/status
        st, hdrs, _ = await asgi_call(
            app, "POST", "/admin/auth/setup", body=json.dumps({"password": "2468"}).encode()
        )
        assert st == 200
        cookie = extract_cookie(hdrs)
        assert cookie.startswith("m2a_admin_session=")
        assert any(k == "set-cookie" and "httponly" in v.lower() for k, v in hdrs)

        st, _, _ = await asgi_call(app, "GET", "/admin/status", headers={"cookie": cookie})
        assert st == 200

        # 4. Duplicate setup is rejected
        st, _, _ = await asgi_call(
            app, "POST", "/admin/auth/setup", body=json.dumps({"password": "9999"}).encode()
        )
        assert st == 409

        # 5. Cross-origin mutation with cookie is blocked by CSRF Origin check
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/tasks/clear",
            headers={"cookie": cookie, "host": "127.0.0.1:18610", "origin": "https://evil.example"},
            body=b"{}",
        )
        assert st == 401

        # 6. Changing password invalidates old cookie and issues a new working cookie
        st, hdrs2, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/password",
            headers={"cookie": cookie, "host": "127.0.0.1:18610", "origin": "http://127.0.0.1:18610"},
            body=json.dumps({"current_password": "2468", "new_password": "8642"}).encode(),
        )
        assert st == 200
        cookie2 = extract_cookie(hdrs2)
        assert cookie2 and cookie2 != cookie

        st_old, _, _ = await asgi_call(app, "GET", "/admin/status", headers={"cookie": cookie})
        assert st_old == 401
        st_new, _, _ = await asgi_call(app, "GET", "/admin/status", headers={"cookie": cookie2})
        assert st_new == 200

        # 7. Login accepts new PIN and emergency API key fallback; Bearer key still works
        st, _, _ = await asgi_call(
            app, "POST", "/admin/auth/login", body=json.dumps({"secret": "8642"}).encode()
        )
        assert st == 200
        st, _, _ = await asgi_call(
            app, "POST", "/admin/auth/login", body=json.dumps({"secret": "m2a_test_secret_key"}).encode()
        )
        assert st == 200
        st, _, _ = await asgi_call(
            app, "GET", "/admin/status", headers={"authorization": "Bearer m2a_test_secret_key"}
        )
        assert st == 200

        # 8. Rate limit triggers 429 after 10 wrong attempts from same IP
        for _ in range(10):
            st, _, _ = await asgi_call(
                app, "POST", "/admin/auth/login", body=json.dumps({"secret": "wrong"}).encode(), client_host="198.51.100.2"
            )
            assert st == 401
        st, _, _ = await asgi_call(
            app, "POST", "/admin/auth/login", body=json.dumps({"secret": "8642"}).encode(), client_host="198.51.100.2"
        )
        assert st == 429

        # 9. Toggle local no-auth ON from settings requires current password and local connection (unless Bearer API key)
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/no-auth",
            headers={"cookie": cookie2, "host": "127.0.0.1:18610", "origin": "http://127.0.0.1:18610"},
            body=json.dumps({"enabled": True}).encode(),
        )
        assert st == 400
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/no-auth",
            headers={"cookie": cookie2, "host": "127.0.0.1:18610", "origin": "http://127.0.0.1:18610"},
            body=json.dumps({"enabled": True, "current_password": "wrong"}).encode(),
        )
        assert st == 400
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/no-auth",
            headers={
                "cookie": cookie2,
                "host": "127.0.0.1:18610",
                "origin": "http://127.0.0.1:18610",
                "cf-connecting-ip": "203.0.113.9",
            },
            body=json.dumps({"enabled": True, "current_password": "8642"}).encode(),
        )
        assert st == 403

        st, hdrs3, body3 = await asgi_call(
            app,
            "POST",
            "/admin/auth/no-auth",
            headers={"cookie": cookie2, "host": "127.0.0.1:18610", "origin": "http://127.0.0.1:18610"},
            body=json.dumps({"enabled": True, "current_password": "8642"}).encode(),
        )
        assert st == 200
        info3 = json.loads(body3)
        assert info3["no_auth"] is True and info3["password_configured"] is False
        cookie3 = extract_cookie(hdrs3)
        assert cookie3 and cookie3 != cookie2

        # 9b. Local /admin/status succeeds without cookie; /admin/auth/status issues session cookie
        st, hdrs_st, body_st = await asgi_call(app, "GET", "/admin/auth/status")
        assert st == 200
        st_info = json.loads(body_st)
        assert st_info["authenticated"] is True and st_info["no_auth"] is True and st_info["auth_required"] is False
        minted_cookie = extract_cookie(hdrs_st)
        assert minted_cookie.startswith("m2a_admin_session=")
        st, _, _ = await asgi_call(app, "GET", "/admin/status")
        assert st == 200

        # 9c. Cross-origin GET to /admin/apikey and /admin/auth/status is blocked in no-auth mode
        st, _, _ = await asgi_call(
            app,
            "GET",
            "/admin/apikey",
            headers={"host": "127.0.0.1:18610", "origin": "https://evil.example", "sec-fetch-site": "cross-site"},
        )
        assert st == 401
        st, hdrs_evil, body_evil = await asgi_call(
            app,
            "GET",
            "/admin/auth/status",
            headers={"host": "127.0.0.1:18610", "origin": "https://evil.example", "sec-fetch-site": "cross-site"},
        )
        assert st == 200
        assert json.loads(body_evil)["authenticated"] is False
        assert extract_cookie(hdrs_evil) == ""

        # 9d. /v1/* still requires API key (or browser session cookie), even with local no-auth
        st, _, _ = await asgi_call(app, "GET", "/v1/models")
        assert st == 401
        st, _, _ = await asgi_call(app, "GET", "/v1/models", headers={"cookie": minted_cookie})
        assert st == 200
        st, _, _ = await asgi_call(
            app, "GET", "/v1/models", headers={"authorization": "Bearer m2a_test_secret_key"}
        )
        assert st == 200

        # 9e. Remote request (Tunnel/proxy or public IP) cannot bypass login in no-auth mode
        st, _, _ = await asgi_call(
            app, "GET", "/admin/status", headers={"cf-connecting-ip": "203.0.113.9"}
        )
        assert st == 401
        st, _, _ = await asgi_call(app, "GET", "/admin/status", client_host="203.0.113.9")
        assert st == 401
        # DNS rebinding against loopback (non-local Host domain with matching Origin) is blocked
        st, _, _ = await asgi_call(
            app,
            "GET",
            "/admin/apikey",
            headers={
                "host": "rebind.evil.example:18610",
                "origin": "http://rebind.evil.example:18610",
                "sec-fetch-site": "same-origin",
            },
        )
        assert st == 401
        st, hdrs_rb, body_rb = await asgi_call(
            app,
            "GET",
            "/admin/auth/status",
            headers={"host": "rebind.evil.example:18610", "sec-fetch-site": "same-origin"},
        )
        assert st == 200
        assert json.loads(body_rb)["authenticated"] is False
        assert extract_cookie(hdrs_rb) == ""
        # Non-Docker LAN peer (RFC1918) cannot bypass auth; inside Docker, bridge gateway IP is allowed
        from unittest.mock import patch
        with patch.object(mod, "is_running_in_docker", return_value=False):
            st, _, _ = await asgi_call(
                app, "GET", "/admin/status", client_host="192.168.1.50", headers={"host": "127.0.0.1:18610"}
            )
            assert st == 401
        with patch.object(mod, "is_running_in_docker", return_value=True):
            st, _, _ = await asgi_call(
                app, "GET", "/admin/status", client_host="172.18.0.1", headers={"host": "127.0.0.1:18610"}
            )
            assert st == 200
        st, _, body_rem = await asgi_call(
            app, "GET", "/admin/auth/status", headers={"x-forwarded-for": "203.0.113.9"}
        )
        assert st == 200
        rem_info = json.loads(body_rem)
        assert rem_info["authenticated"] is False and rem_info["auth_required"] is True and rem_info["local_request"] is False
        # Remote fallback login with MUSE2API_KEY works even when no_auth is enabled
        st, _, _ = await asgi_call(
            app,
            "POST",
            "/admin/auth/login",
            headers={"x-forwarded-for": "203.0.113.9"},
            body=json.dumps({"secret": "m2a_test_secret_key"}).encode(),
        )
        assert st == 200

        # 9f. Re-setting a password turns no-auth back OFF automatically
        st, _, body_pw = await asgi_call(
            app,
            "POST",
            "/admin/auth/password",
            headers={"host": "127.0.0.1:18610", "origin": "http://127.0.0.1:18610"},
            body=json.dumps({"new_password": "4321"}).encode(),
        )
        assert st == 200
        pw_info = json.loads(body_pw)
        assert pw_info["password_configured"] is True and pw_info["no_auth"] is False
        st, _, _ = await asgi_call(app, "GET", "/admin/status")
        assert st == 401

        print("PASS: admin password/PIN setup, no-auth local mode, CSRF, remote guards, rotation, fallback, and rate limit")

    # 10. Fresh instance: user chooses "Skip, no admin password" during initial setup
    with tempfile.TemporaryDirectory(prefix="muse-admin-noauth-setup-") as home2:
        os.environ.update(
            MUSE2API_HOME=home2,
            MUSE2API_PROFILE_ROOT=home2,
            MUSE2API_KEY="m2a_test_secret_key",
            MUSE2API_ADMIN_PASSWORD="",
            MUSE2API_ADMIN_NO_AUTH="0",
        )
        for name in ("muse2api.config", "muse2api.store", "muse2api.engine", "muse2api.cdp"):
            sys.modules.pop(name, None)
        spec2 = importlib.util.spec_from_file_location("admin_auth_target_setup_skip", SOURCE)
        mod2 = importlib.util.module_from_spec(spec2)
        sys.modules[spec2.name] = mod2
        spec2.loader.exec_module(mod2)
        app2 = mod2.app

        st, _, body = await asgi_call(app2, "GET", "/admin/auth/status")
        assert st == 200
        info = json.loads(body)
        assert info["authenticated"] is False and info["no_auth"] is False and info["password_configured"] is False

        # Direct API key login works even before initial password setup
        st, hdrs_key, _ = await asgi_call(
            app2,
            "POST",
            "/admin/auth/login",
            body=json.dumps({"secret": "m2a_test_secret_key"}).encode(),
        )
        assert st == 200
        key_cookie = extract_cookie(hdrs_key)
        assert key_cookie.startswith("m2a_admin_session=")
        st, _, _ = await asgi_call(app2, "GET", "/admin/status", headers={"cookie": key_cookie})
        assert st == 200

        # Cross-origin skip-setup is blocked
        st, _, _ = await asgi_call(
            app2,
            "POST",
            "/admin/auth/setup",
            headers={"host": "127.0.0.1:18610", "origin": "https://evil.example"},
            body=json.dumps({"no_auth": True}).encode(),
        )
        assert st == 403

        # Local skip-setup succeeds and grants immediate local /admin access
        st, hdrs, body = await asgi_call(
            app2,
            "POST",
            "/admin/auth/setup",
            body=json.dumps({"no_auth": True}).encode(),
        )
        assert st == 200
        assert json.loads(body)["no_auth"] is True
        assert extract_cookie(hdrs).startswith("m2a_admin_session=")

        st, _, _ = await asgi_call(app2, "GET", "/admin/status")
        assert st == 200
        # Duplicate setup after skip is rejected
        st, _, _ = await asgi_call(
            app2,
            "POST",
            "/admin/auth/setup",
            body=json.dumps({"password": "1234"}).encode(),
        )
        assert st == 409

    # 11. Env var MUSE2API_ADMIN_NO_AUTH=1 enables local no-auth out of the box
    with tempfile.TemporaryDirectory(prefix="muse-admin-noauth-env-") as home3:
        os.environ.update(
            MUSE2API_HOME=home3,
            MUSE2API_PROFILE_ROOT=home3,
            MUSE2API_KEY="m2a_test_secret_key",
            MUSE2API_ADMIN_PASSWORD="",
            MUSE2API_ADMIN_NO_AUTH="1",
        )
        for name in ("muse2api.config", "muse2api.store", "muse2api.engine", "muse2api.cdp"):
            sys.modules.pop(name, None)
        spec3 = importlib.util.spec_from_file_location("admin_auth_target_env", SOURCE)
        mod3 = importlib.util.module_from_spec(spec3)
        sys.modules[spec3.name] = mod3
        spec3.loader.exec_module(mod3)
        app3 = mod3.app

        st, _, body = await asgi_call(app3, "GET", "/admin/auth/status")
        assert st == 200
        info = json.loads(body)
        assert info["authenticated"] is True and info["no_auth"] is True
        st, _, _ = await asgi_call(app3, "GET", "/v1/models")
        assert st == 401
        print("PASS: setup skip and MUSE2API_ADMIN_NO_AUTH=1 env mode")


if __name__ == "__main__":
    asyncio.run(run_tests())
