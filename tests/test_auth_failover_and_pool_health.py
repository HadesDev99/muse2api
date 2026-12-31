"""Regressions for 401 One-Tap token pruning, healthy-first waiting, and auth failover retries."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import requests
from urllib3.response import HTTPHeaderDict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))


def _load_app(home: str, mod_name: str):
    os.environ.update(
        MUSE2API_HOME=home,
        MUSE2API_PROFILE_ROOT=home,
        MUSE2API_KEY="test-only",
        MUSE2API_AUTO_UPDATE="0",
    )
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "src" / "muse2api" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_resp(status_code: int, payload: dict) -> requests.Response:
    r = requests.Response()
    r.status_code = status_code
    r._content = json.dumps(payload).encode("utf-8")
    r.headers["Content-Type"] = "application/json"
    r.raw = SimpleNamespace(headers=HTTPHeaderDict())
    return r


def test_onetap_401_heal_prunes_dead_token_and_hard_blocks():
    from muse2api.store import ONE_TAP_COOKIE

    with tempfile.TemporaryDirectory() as home:
        app = _load_app(home, "auth_failover_onetap_test")
        now = int(time.time())
        acc = app.store.add_account(
            {"hatch_sess": "dead-sess", ONE_TAP_COOKIE: "bad-ot", "datr": "d1"},
            label="ot-invalid",
        )
        app.store.update_account(
            acc["id"],
            cookies_exp={"hatch_sess": now + 20 * 86400, ONE_TAP_COOKIE: now + 60 * 86400},
            ok=True,
        )

        def fake_get(url, **kw):
            return _make_resp(401, {"error": "unauthorized"})

        def fake_post(url, **kw):
            if url.endswith("/restart"):
                return _make_resp(201, {
                    "csrf_token": "csrf-1",
                    "saved_accounts": [{"saved_account_id": "s1", "one_tap_available": True}],
                })
            if url.endswith("/one-tap-login"):
                return _make_resp(200, {"one_tap": "unavailable", "reason": "invalidNonce"})
            raise AssertionError(f"Unexpected POST {url}")

        with patch("requests.get", side_effect=fake_get), patch("requests.post", side_effect=fake_post):
            try:
                app._renew_and_persist(acc["id"], wake_vm=False, force=True)
                raise AssertionError("Expected MuseAuthError on 401 + invalidNonce")
            except app.MuseAuthError as exc:
                assert exc.reason == "session_expired"
                assert ONE_TAP_COOKIE in exc.pruned_cookies

        stored = app.store.get_account(acc["id"])
        assert stored["ok"] is False
        assert stored["block_reason"] == "session_expired"
        assert ONE_TAP_COOKIE not in stored["cookies"], stored["cookies"]
        assert ONE_TAP_COOKIE not in (stored.get("cookies_exp") or {}), stored.get("cookies_exp")
        assert app.store.has_live_account() is False
        assert app.store.pick_account(kind="image", record_use=False) is None

        # Checkpoint response during 401 One-Tap heal preserves checkpoint block_reason and strips token.
        acc_cp = app.store.add_account(
            {"hatch_sess": "dead-sess2", ONE_TAP_COOKIE: "cp-ot"},
            label="ot-cp",
        )
        app.store.update_account(acc_cp["id"], ok=True)

        def fake_post_cp(url, **kw):
            if url.endswith("/restart"):
                return _make_resp(201, {
                    "csrf_token": "csrf-2",
                    "saved_accounts": [{"saved_account_id": "s2", "one_tap_available": True}],
                })
            return _make_resp(200, {"type": "checkpointRequired", "checkpoint_url": "https://muse.ai/cp"})

        with patch("requests.get", side_effect=fake_get), patch("requests.post", side_effect=fake_post_cp):
            try:
                app._renew_and_persist(acc_cp["id"], wake_vm=False, force=True)
                raise AssertionError("Expected checkpoint MuseAuthError")
            except app.MuseAuthError as exc:
                assert exc.reason == "checkpoint"

        stored_cp = app.store.get_account(acc_cp["id"])
        assert stored_cp["block_reason"] == "checkpoint"
        assert ONE_TAP_COOKIE not in stored_cp["cookies"]

        # Transient 500 during One-Tap heal must NOT destroy a valid One-Tap cookie.
        acc_500 = app.store.add_account(
            {"hatch_sess": "dead-sess3", ONE_TAP_COOKIE: "keep-ot"},
            label="ot-500",
        )
        app.store.update_account(acc_500["id"], ok=True)

        with patch("requests.get", side_effect=fake_get), \
             patch("requests.post", return_value=_make_resp(500, {"error": "server"})):
            try:
                app._renew_and_persist(acc_500["id"], wake_vm=False, force=True)
                raise AssertionError("Expected 401 MuseAuthError")
            except app.MuseAuthError as exc:
                assert exc.pruned_cookies == ()

        stored_500 = app.store.get_account(acc_500["id"])
        assert ONE_TAP_COOKIE in stored_500["cookies"]


def test_pool_waits_for_busy_healthy_account_and_never_deadlocks():
    from muse2api.store import ONE_TAP_COOKIE

    with tempfile.TemporaryDirectory() as home:
        app = _load_app(home, "auth_failover_pool_wait_test")
        h1 = app.store.add_account({"hatch_sess": "h1"}, label="healthy-1")
        u1 = app.store.add_account({"hatch_sess": "u1", ONE_TAP_COOKIE: "ot1"}, label="unhealthy-1")
        app.store.mark(h1["id"], True, "")
        app.store.mark(u1["id"], False, "expired", block_reason="session_expired")

        # While h1 is healthy and busy, pick_account must not hand out unhealthy u1.
        assert app.store.pick_account(kind="image", exclude_ids={h1["id"]}, record_use=False) is None

        # Sync acquire waits for busy h1 instead of picking u1.
        leased = app.ACCOUNT_POOL.acquire(kind="image", timeout=2.0)
        assert leased["id"] == h1["id"]

        def _release_soon():
            time.sleep(0.08)
            app.ACCOUNT_POOL.release(h1["id"])

        t = threading.Thread(target=_release_soon, daemon=True)
        t.start()
        second = app.ACCOUNT_POOL.acquire(kind="image", timeout=2.0)
        assert second["id"] == h1["id"]
        app.ACCOUNT_POOL.release(h1["id"])
        t.join(timeout=1.0)

        # Async acquire also waits for busy h1 instead of picking u1.
        async def _check_async_wait():
            first = await app.ACCOUNT_POOL.aacquire(kind="image", timeout=2.0)
            assert first["id"] == h1["id"]

            async def _rel():
                await asyncio.sleep(0.08)
                app.ACCOUNT_POOL.release(h1["id"])

            rel_task = asyncio.create_task(_rel())
            nxt = await app.ACCOUNT_POOL.aacquire(kind="image", timeout=2.0)
            await rel_task
            assert nxt["id"] == h1["id"]
            app.ACCOUNT_POOL.release(h1["id"])

        asyncio.run(_check_async_wait())

        # When every healthy account is in extra_exclude, acquire must fail fast (no deadlock waiting on u1).
        try:
            app.ACCOUNT_POOL.acquire(kind="image", extra_exclude={h1["id"]}, timeout=2.0)
            raise AssertionError("Expected fast failure when all healthy accounts are excluded")
        except app.MuseGenerationError as exc:
            assert "no fallback left" in str(exc).lower(), str(exc)

        # Last-resort fallback: if zero healthy accounts remain, non-hard-blocked u1 can still be picked.
        app.store.mark(h1["id"], False, "checkpoint", block_reason="checkpoint")
        fallback = app.store.pick_account(kind="image", record_use=False)
        assert fallback is not None and fallback["id"] == u1["id"]


def test_auth_failover_retries_past_multiple_expired_accounts():
    with tempfile.TemporaryDirectory() as home:
        app = _load_app(home, "auth_failover_retries_test")
        accs = [app.store.add_account({"hatch_sess": f"s{i}"}, label=f"acc-{i}") for i in range(6)]
        for a in accs:
            app.store.mark(a["id"], True, "")

        # Async path: first 5 accounts hit MuseAuthError, 6th succeeds (2 + AUTH_RETRIES = 6 attempts).
        seen_async: list[str] = []

        async def fake_arenew(ident, **_):
            seen_async.append(ident)
            if len(seen_async) <= 5:
                exc = app.MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
                app._mark_account_auth_error(ident, exc)
                raise exc
            return app.store.get_account(ident)

        async def fake_agen(cookies, prompt, **kwargs):
            return {"filename": "ok.png", "size": 123, "kind": "image"}

        with patch.object(app, "_arenew_and_persist", side_effect=fake_arenew), \
             patch.object(app.engine, "agenerate", side_effect=fake_agen), \
             patch.object(app.engine, "close_current_page"):
            res, ok_id = asyncio.run(
                app._arun_generation_locked(
                    "draw cat", "image", 240,
                    deadline=app.time.monotonic() + 240,
                )
            )
        assert res["filename"] == "ok.png"
        assert len(seen_async) == 6 and len(set(seen_async)) == 6, seen_async
        assert ok_id == seen_async[-1]

        # Reset pool and verify sync path too, plus bounded stop when all 7 fail.
        for a in accs:
            app.store.mark(a["id"], True, "")
        extra_acc = app.store.add_account({"hatch_sess": "s6"}, label="acc-6")
        app.store.mark(extra_acc["id"], True, "")

        seen_sync: list[str] = []

        def fake_renew_fail_all(ident, **_):
            seen_sync.append(ident)
            exc = app.MuseAuthError("Signed out by Muse, please sign in again")
            app._mark_account_auth_error(ident, exc)
            raise exc

        with patch.object(app, "_renew_and_persist", side_effect=fake_renew_fail_all), \
             patch.object(app.engine, "start"), \
             patch.object(app.engine, "close_current_page"):
            try:
                app._run_generation_locked(
                    "draw cat", "image", 240,
                    deadline=app.time.monotonic() + 240,
                )
                raise AssertionError("Expected MuseAuthError after exhausting AUTH_RETRIES")
            except app.MuseAuthError:
                pass
        assert len(seen_sync) == 2 + app.AUTH_RETRIES and len(set(seen_sync)) == 2 + app.AUTH_RETRIES, seen_sync

        # Pinned account_id must NOT rotate away on MuseAuthError.
        for a in accs:
            app.store.mark(a["id"], True, "")
        pinned_seen: list[str] = []

        def fake_renew_pinned(ident, **_):
            pinned_seen.append(ident)
            exc = app.MuseAuthError("Session expired (HTTP 401), sign in again or update cookies")
            app._mark_account_auth_error(ident, exc)
            raise exc

        with patch.object(app, "_renew_and_persist", side_effect=fake_renew_pinned), \
             patch.object(app.engine, "start"), \
             patch.object(app.engine, "close_current_page"):
            try:
                app._run_generation_locked(
                    "draw cat", "image", 240, account_id=accs[0]["id"],
                    deadline=app.time.monotonic() + 240,
                )
                raise AssertionError("Expected pinned MuseAuthError")
            except app.MuseAuthError:
                pass
        assert pinned_seen == [accs[0]["id"]], pinned_seen


if __name__ == "__main__":
    test_onetap_401_heal_prunes_dead_token_and_hard_blocks()
    test_pool_waits_for_busy_healthy_account_and_never_deadlocks()
    test_auth_failover_retries_past_multiple_expired_accounts()
    print("PASS: 401 One-Tap pruning, healthy-first waiting, and auth failover retries")
