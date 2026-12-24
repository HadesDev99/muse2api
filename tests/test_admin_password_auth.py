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

        print("PASS: admin password/PIN setup, cookie session, CSRF, rotation, fallback, and rate limit")


if __name__ == "__main__":
    asyncio.run(run_tests())
