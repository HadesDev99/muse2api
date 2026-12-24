"""Regression tests for backend audit fixes (store, streaming, validation, auth)."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-audit-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="audit-secret-key",
    MUSE2API_AUTO_UPDATE="0",
)

from muse2api import app  # noqa: E402
from muse2api.config import Config  # noqa: E402
from muse2api.store import Store  # noqa: E402


def _asgi_call(method: str, path: str, headers: dict | None = None, body: bytes = b"") -> tuple[int, bytes]:
    hdr = dict(headers or {})
    if body:
        hdr.setdefault("content-length", str(len(body)))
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
        "server": ("test", 80),
        "client": ("test", 1),
    }
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    async def send(msg):
        messages.append(msg)

    asyncio.run(app.app(scope, receive, send))
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in messages)


class BackendAuditFixTests(unittest.TestCase):
    def test_image_request_accepts_singular_image_url(self):
        req = app.ImageRequest(prompt="castle", image_url="https://example.com/ref.png")
        refs = app._image_references(req)
        self.assertEqual(refs, ["https://example.com/ref.png"])

    def test_image_response_missing_file_returns_410_for_b64_json(self):
        req = app.ImageRequest(prompt="gone", response_format="b64_json")
        with self.assertRaises(app.HTTPException) as cm:
            app._image_response(
                req,
                {
                    "filename": "expired.webp",
                    "kind": "image",
                    "size": 100,
                    "path": "/nonexistent/path/expired.webp",
                },
            )
        self.assertEqual(cm.exception.status_code, 410)

    def test_store_clear_tasks_does_not_resurrect_legacy_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(base_dir=tmp, db_path=os.path.join(tmp, "m.db"))
            cfg.ensure_dirs()
            legacy_tasks = {
                "legacy_1": {
                    "id": "legacy_1",
                    "type": "image",
                    "status": "completed",
                    "created_at": int(time.time()),
                }
            }
            with open(cfg.tasks_file, "w", encoding="utf-8") as f:
                json.dump(legacy_tasks, f)

            st1 = Store(cfg)
            self.assertIn("legacy_1", st1.tasks)
            st1.clear_tasks(keep=0)
            self.assertEqual(len(st1.tasks), 0)
            st1._db.close()

            st2 = Store(cfg)
            self.assertEqual(len(st2.tasks), 0)
            st2._db.close()

    def test_store_snapshot_tasks_and_dirty_task_flush(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(base_dir=tmp, db_path=os.path.join(tmp, "t.db"))
            cfg.ensure_dirs()
            st = Store(cfg)
            t = st.create_task("video", "hello")
            tid = t["id"]
            st.update_task(tid, status="running", progress=10)
            snap = st.snapshot_tasks()
            self.assertEqual(len(snap), 1)
            self.assertEqual(snap[0]["id"], tid)
            st.flush()
            row = st._db.execute("SELECT payload FROM tasks WHERE id = ?", (tid,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(json.loads(row[0])["progress"], 10)
            st._db.close()

    def test_safe_chat_stream_exits_without_deadlock_on_early_disconnect(self):
        producer_exited = threading.Event()

        def infinite_producer(*args, **kwargs):
            try:
                for i in range(10_000):
                    yield f"chunk-{i}"
            finally:
                producer_exited.set()

        with patch.object(app.engine, "chat_stream", side_effect=infinite_producer):
            gen = app.safe_chat_stream({"hatch_sess": "x"}, "hi", None, 10, None)
            first = next(gen)
            self.assertEqual(first, "chunk-0")
            # Let producer fill the 100-slot internal queue while consumer stops reading
            time.sleep(0.15)
            gen.close()
            self.assertTrue(producer_exited.wait(timeout=2.0), "producer thread deadlocked on full queue")

    def test_admin_update_and_repo_endpoints_require_auth(self):
        st1, _ = _asgi_call("GET", "/admin/update/check")
        st2, _ = _asgi_call("GET", "/admin/repo/status")
        self.assertEqual(st1, 401)
        self.assertEqual(st2, 401)

    def test_images_edits_invalid_json_returns_400_not_500(self):
        hdr = {"Authorization": "Bearer audit-secret-key", "Content-Type": "application/json"}
        st_bad, _ = _asgi_call("POST", "/v1/images/edits", hdr, b"{not-valid-json")
        self.assertEqual(st_bad, 400)
        st_arr, _ = _asgi_call("POST", "/v1/images/edits", hdr, b'["array"]')
        self.assertEqual(st_arr, 400)
        st_schema, _ = _asgi_call("POST", "/v1/images/edits", hdr, b'{"prompt": 123, "timeout": "abc"}')
        self.assertEqual(st_schema, 400)

    def test_readyz_separates_queued_video_from_idle_image_capacity(self):
        orig_accounts = list(app.store.accounts)
        orig_tasks = dict(app.store.tasks)
        try:
            a1 = app.store.add_account({"hatch_sess": "rz1"}, "rz1")
            a2 = app.store.add_account({"hatch_sess": "rz2"}, "rz2")
            app.store.mark(a1["id"], True)
            app.store.mark(a2["id"], True)
            t1 = app.store.create_task("video", "queued vid 1")
            t2 = app.store.create_task("video", "queued vid 2")
            st, raw = _asgi_call("GET", "/readyz")
            self.assertEqual(st, 200)
            body = json.loads(raw.decode("utf-8"))
            self.assertGreaterEqual(body["idle_image_accounts"], 2)
            self.assertEqual(body["idle_video_accounts"], body["idle_image_accounts"] - 2)
            app.store.delete_task(t1["id"])
            app.store.delete_task(t2["id"])
            app.store.delete_account(a1["id"])
            app.store.delete_account(a2["id"])
        finally:
            app.store.accounts = orig_accounts
            app.store.tasks = orig_tasks
            app.store._rebuild_account_index()

    def test_rust_bridge_is_running_recovers_after_failed_restart(self):
        from muse2api import rust_bridge

        orig_proc = rust_bridge._PROC
        orig_ever = rust_bridge._EVER_SPAWNED
        orig_last = rust_bridge._LAST_RESTART_AT
        try:
            rust_bridge._EVER_SPAWNED = True
            rust_bridge._PROC = None
            rust_bridge._LAST_RESTART_AT = 0.0
            with patch.object(rust_bridge, "start", return_value=True) as mock_start:
                self.assertTrue(rust_bridge.is_running())
                mock_start.assert_called_once()

            # A failed restart (worker exits early) must keep _EVER_SPAWNED=True
            # so subsequent cooldown retries can still recover.
            class _DeadProc:
                returncode = 1

                def poll(self):
                    return 1

                def terminate(self):
                    pass

                def wait(self, timeout=None):
                    return 1

            rust_bridge._PROC = None
            rust_bridge._EVER_SPAWNED = True
            with (
                patch.object(rust_bridge, "health", return_value=None),
                patch.object(rust_bridge, "_find_binary", return_value="/bin/true"),
                patch.object(rust_bridge.subprocess, "Popen", return_value=_DeadProc()),
            ):
                self.assertFalse(rust_bridge.start())
            self.assertTrue(rust_bridge._EVER_SPAWNED)
        finally:
            rust_bridge._PROC = orig_proc
            rust_bridge._EVER_SPAWNED = orig_ever
            rust_bridge._LAST_RESTART_AT = orig_last

    def test_browser_fallback_telemetry_and_root_app_shim(self):
        before = app.engine.browser_fallback_stats()["total"]
        app.engine._record_browser_fallback("video", "ws timeout", account_id="acc_demo")
        after = app.engine.browser_fallback_stats()
        self.assertEqual(after["total"], before + 1)
        self.assertGreaterEqual(after["counts"]["video"], 1)
        self.assertEqual(after["last"]["kind"], "video")
        ready = app.readyz()
        self.assertEqual(ready["browser_fallback_count"], after["total"])
        self.assertIn("browser_fallbacks", ready)
        shim = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("from muse2api.app import app", shim)


if __name__ == "__main__":
    unittest.main(verbosity=2)
