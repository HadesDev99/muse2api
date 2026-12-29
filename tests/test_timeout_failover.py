"""Timeout cutoff caps attempt 1 so generation cancels cleanly and fails over to another account."""
import asyncio
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))


def _load_app(home: str):
    os.environ.update(
        MUSE2API_HOME=home,
        MUSE2API_PROFILE_ROOT=home,
        MUSE2API_KEY="test-only",
    )
    spec = importlib.util.spec_from_file_location("timeout_failover_candidate", ROOT / "src" / "muse2api" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_video_timeout_caps_first_attempt_and_switches_account():
    with tempfile.TemporaryDirectory() as home:
        app = _load_app(home)
        a1 = app.store.add_account({"hatch_sess": "one", "hatch_vml": "one", "hatch_native_auth_device": "one"}, "one")
        a2 = app.store.add_account({"hatch_sess": "two", "hatch_vml": "two", "hatch_native_auth_device": "two"}, "two")

        seen: list[tuple[str, float]] = []

        async def fake_agenerate(cookies, prompt, **kwargs):
            seen.append((cookies["hatch_sess"], float(kwargs["timeout"])))
            if len(seen) == 1:
                raise app.MuseGenerationError("Generation timed out with no output media")
            return {"filename": "ok.mp4", "size": 1, "kind": "video"}

        async def fake_renew(ident, **_):
            return app.store.get_account(ident)

        with patch.object(app, "_arenew_and_persist", side_effect=fake_renew), \
             patch.object(app.engine, "agenerate", side_effect=fake_agenerate), \
             patch.object(app.engine, "reset_thread"), \
             patch.object(app.engine, "close_current_page"):
            res, acc_id = asyncio.run(
                app._arun_generation_locked(
                    "video prompt", "video", 600,
                    deadline=app.time.monotonic() + 600,
                )
            )

        assert res["filename"] == "ok.mp4"
        assert len(seen) == 2, seen
        assert seen[0][0] != seen[1][0], f"must switch account on retry: {seen}"
        assert 290.0 <= seen[0][1] <= 300.0, f"attempt 1 must cap at 300s, got {seen[0][1]}"
        assert seen[1][1] >= 500.0, f"attempt 2 must receive remaining budget, got {seen[1][1]}"
        assert acc_id in (a1["id"], a2["id"])

        # Short caller timeout (300s) must not split into two tiny attempts.
        assert app._attempt_timeout(300.0, "video", 0, 2, None, a1["id"]) == 300.0
        # Long (>20s) video lifts the non-final attempt cap from 300s to 420s so 840s splits 420s + 420s.
        assert app._attempt_timeout(840.0, "video", 0, 2, None, a1["id"], duration_sec=25) == 420.0
        assert app._attempt_timeout(600.0, "video", 0, 2, None, a1["id"], duration_sec=15) == 300.0
        assert app._attempt_timeout(420.0, "video", 0, 2, None, a1["id"], duration_sec=10) == 210.0
        # Pinned account must not split.
        assert app._attempt_timeout(600.0, "video", 0, 2, a1["id"], a1["id"]) == 600.0
        # Image default (240s) caps attempt 1 at 120s when another live account exists.
        assert app._attempt_timeout(240.0, "image", 0, 2, None, a1["id"]) == 120.0
        # After a fast proxy/quota failover (attempt=1, attempt_limit=3), still caps when another untried account exists.
        a3 = app.store.add_account({"hatch_sess": "three", "hatch_vml": "three", "hatch_native_auth_device": "three"}, "three")
        assert app._attempt_timeout(580.0, "video", 1, 3, None, a2["id"], {a1["id"]}) == 290.0
        # When all other accounts are already in tried_ids, do not prematurely split.
        assert app._attempt_timeout(580.0, "video", 1, 3, None, a2["id"], {a1["id"], a3["id"]}) == 580.0
        app.store.delete_account(a3["id"])
        # Single remaining account must not split.
        app.store.delete_account(a2["id"])
        assert app._attempt_timeout(600.0, "video", 0, 2, None, a1["id"]) == 600.0
        assert app._attempt_timeout(240.0, "image", 0, 2, None, a1["id"]) == 240.0


def test_noise_client_cancels_session_on_timeout():
    with tempfile.TemporaryDirectory() as home:
        app = _load_app(home)
        from muse2api import rust_bridge
        from muse2api.noise_client import NoiseClient

        nc = NoiseClient(app.engine, {"hatch_sess": "tok"}, account_id="acc1")
        requests: list[tuple[str, str, object]] = []

        def fake_request(verb, path, body=None, timeout=10.0):
            requests.append((verb, path, body))
            if path == "/chat/stream":
                return 200, {}, b'{"session_id":"sess-to"}'
            if path.startswith("/chat/history"):
                app.time.sleep(0.06)
                raise TimeoutError("timed out")
            return 200, {}, b'{"ok":true}'

        with patch.object(rust_bridge, "is_running", return_value=False), \
             patch.object(nc, "connect"), \
             patch.object(nc, "_open_subscribe", return_value=None), \
             patch.object(nc, "request", side_effect=fake_request), \
             patch.object(nc, "close"):
            try:
                nc.generate("draw", expect="video", timeout=0.05)
                assert False, "expected timeout"
            except app.MuseGenerationError as exc:
                assert "Generation timed out with no output media" in str(exc), str(exc)

        cancel_calls = [r for r in requests if r[0] == "POST" and r[1] == "/chat/cancel"]
        assert len(cancel_calls) == 1, requests
        assert cancel_calls[0][2] == {"session_id": "sess-to"}


if __name__ == "__main__":
    test_video_timeout_caps_first_attempt_and_switches_account()
    test_noise_client_cancels_session_on_timeout()
    print("PASS: timeout cutoff cancels Muse turn and fails over to another account")
