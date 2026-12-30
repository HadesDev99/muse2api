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


def test_download_grace_range_resume_and_failure_booking():
    with tempfile.TemporaryDirectory() as home:
        app = _load_app(home)
        from muse2api import rust_bridge
        from muse2api.noise_client import NoiseClient

        # 1. Rust bridge HTTP timeout covers post-generation download grace window.
        assert rust_bridge._generate_http_timeout(210.0, "video") == 330.0
        assert rust_bridge._generate_http_timeout(120.0, "image") == 195.0

        # 2. Download timeout does not penalize account video_fail_streak or leak raw /fs/raw path in note.
        acc = app.store.add_account({"hatch_sess": "tok", "hatch_vml": "tok"}, "dl-acc")
        raw_err = app.MuseGenerationError(
            "download failed: timeout downloading /fs/raw/workspace/video-projects/abc/out.mp4"
        )
        assert app._is_download_error(raw_err)
        assert app._is_timeout_error(raw_err)
        with patch.object(app.engine, "reset_thread"):
            app._record_generation_failure(acc, raw_err, kind="video")
        updated = app.store.get_account(acc["id"])
        assert updated["note"] == "Media generated, download timed out", updated["note"]
        assert int(updated.get("video_fail_streak") or 0) == 0, updated
        assert int(updated.get("video_cooldown_until") or 0) == 0, updated

        # 3. Python NoiseClient _download_candidate grants grace after generation deadline and resumes via Range 206.
        nc = NoiseClient(app.engine, {"hatch_sess": "tok"}, account_id=acc["id"])
        part1 = b"\x00\x00\x00\x18ftypmp42" + b"A" * 2048
        part2 = b"B" * 2048
        full_payload = part1 + part2
        calls: list[tuple[str, list | None]] = []

        def fake_send_req(verb, path, body=b"", service=0, extra_headers=None):
            calls.append((path, extra_headers))
            nc._stream_id += 1
            return nc._stream_id

        frame_queues = [
            [
                {
                    "stream_id": 1,
                    "kind": "response",
                    "response": {
                        "status": 200,
                        "headers": [
                            ("content-type", "video/mp4"),
                            ("content-length", str(len(full_payload))),
                            ("etag", '"v1"'),
                        ],
                        "body": part1,
                        "end_body": False,
                    },
                },
                TimeoutError("stalled"),
            ],
            [
                {
                    "stream_id": 2,
                    "kind": "response",
                    "response": {
                        "status": 206,
                        "headers": [
                            ("content-type", "video/mp4"),
                            ("content-range", f"bytes {len(part1)}-{len(full_payload) - 1}/{len(full_payload)}"),
                            ("etag", '"v1"'),
                        ],
                        "body": part2,
                        "end_body": True,
                    },
                },
            ],
        ]
        cur_q = {"idx": -1}

        def fake_recv_frame(timeout=20.0):
            q = frame_queues[cur_q["idx"]]
            item = q.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        def fake_send_req_with_q(verb, path, body=b"", service=0, extra_headers=None):
            cur_q["idx"] += 1
            return fake_send_req(verb, path, body=body, service=service, extra_headers=extra_headers)

        os.makedirs(app.engine.cfg.media_dir, exist_ok=True)
        # Generation deadline already elapsed 1s ago; download grace window must still recover the file.
        expired_deadline = app.time.monotonic() - 1.0
        with patch.object(nc, "_send_req", side_effect=fake_send_req_with_q), \
             patch.object(nc, "_recv_frame", side_effect=fake_recv_frame), \
             patch.object(nc, "close"), \
             patch.object(nc, "connect"):
            out = nc._download_candidate(
                {"path": "workspace/video-projects/abc/out.mp4", "mime": "video/mp4"},
                "video",
                set(),
                expired_deadline,
            )

        assert out is not None and out["size"] == len(full_payload), out
        assert len(calls) == 2, calls
        assert calls[0][1] is None, calls[0]
        assert calls[1][1] == [("Range", f"bytes={len(part1)}-")], calls[1]
        with open(out["path"], "rb") as fp:
            assert fp.read() == full_payload


if __name__ == "__main__":
    test_video_timeout_caps_first_attempt_and_switches_account()
    test_noise_client_cancels_session_on_timeout()
    test_download_grace_range_resume_and_failure_booking()
    print("PASS: timeout cutoff, download grace/resume, and failure booking verified")
