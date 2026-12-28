"""Tests for server-side pagination, filtering, and real totals on /admin/tasks."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-tasks-paging-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="tasks-test-key",
    MUSE2API_AUTO_UPDATE="0",
    MUSE2API_MAX_TASKS="1000",
)

from muse2api import app  # noqa: E402
from muse2api.config import Config  # noqa: E402
from muse2api.store import Store  # noqa: E402


async def _asgi_get(path: str, query: str = "", key: str | None = None):
    eff_key = app.CFG.api_key if key is None else key
    raw_headers = [(b"authorization", f"Bearer {eff_key}".encode("utf-8"))]
    status = 500
    chunks: list[bytes] = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app.app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 18610),
        },
        receive,
        send,
    )
    return status, json.loads(b"".join(chunks).decode("utf-8"))


class AdminTasksPaginationTests(unittest.TestCase):
    def test_store_query_tasks_beyond_200_and_filters(self):
        with tempfile.TemporaryDirectory(prefix="muse-store-tasks-") as tmp:
            cfg = Config(base_dir=tmp, db_path=os.path.join(tmp, "test.db"), max_tasks=500)
            st = Store(cfg)
            st.accounts.append({"id": "acc-alpha", "label": "Alpha Account", "enabled": True})
            st._accounts_by_id["acc-alpha"] = st.accounts[-1]

            statuses = ("completed", "failed", "processing", "queued", "succeeded", "error", "running", "pending")
            for i in range(260):
                tid = f"task_{i:04d}"
                kind = "video" if i % 3 == 0 else "image"
                status = statuses[i % len(statuses)]
                st.tasks[tid] = {
                    "id": tid,
                    "object": "task",
                    "kind": kind,
                    "prompt": f"prompt number {i}" + (" dragon" if i == 25 else ""),
                    "status": status,
                    "account": "acc-alpha" if i % 10 == 0 else "acc-other",
                    "created_at": 1700000000 + i,
                    "updated_at": 1700000000 + i,
                    "result": None,
                    "error": "upstream timeout" if status in ("failed", "error") else None,
                }

            # Page 1 returns 20 newest, while stats reflect all 260 tasks (past the old 200 cap).
            p1 = st.query_tasks(limit=20, offset=0)
            self.assertEqual(p1["total"], 260)
            self.assertEqual(p1["filtered"], 260)
            self.assertEqual(len(p1["tasks"]), 20)
            self.assertEqual(p1["tasks"][0]["id"], "task_0259")
            self.assertEqual(p1["tasks"][-1]["id"], "task_0240")
            self.assertEqual(p1["stats"]["total"], 260)
            self.assertEqual(
                p1["stats"]["succeeded"] + p1["stats"]["failed"] + p1["stats"]["processing"] + p1["stats"]["queued"],
                260,
            )

            # Page 13 reaches items older than the latest 200.
            p13 = st.query_tasks(limit=20, offset=240)
            self.assertEqual(len(p13["tasks"]), 20)
            self.assertEqual(p13["tasks"][0]["id"], "task_0019")
            self.assertEqual(p13["tasks"][-1]["id"], "task_0000")

            # Ascending sort puts oldest first.
            asc = st.query_tasks(limit=5, offset=0, sort_desc=False)
            self.assertEqual([t["id"] for t in asc["tasks"]], [f"task_{i:04d}" for i in range(5)])

            # Search matches prompt past top 200, plus account label lookup.
            by_prompt = st.query_tasks(q="dragon")
            self.assertEqual(by_prompt["total"], 260)
            self.assertEqual(by_prompt["filtered"], 1)
            self.assertEqual(by_prompt["tasks"][0]["id"], "task_0025")

            by_label = st.query_tasks(q="Alpha Account", limit=50)
            self.assertEqual(by_label["filtered"], 26)
            self.assertEqual(len(by_label["tasks"]), 26)

            # Status alias normalization + kind + date range filters.
            by_filter = st.query_tasks(
                status="failed",
                kind="video",
                from_ts=1700000000,
                to_ts=1700000050,
            )
            expected_ids = [
                f"task_{i:04d}"
                for i in range(50, -1, -1)
                if i % 3 == 0 and statuses[i % len(statuses)] in ("failed", "error")
            ]
            self.assertEqual([t["id"] for t in by_filter["tasks"]], expected_ids)
            self.assertEqual(by_filter["total"], 260)
            self.assertEqual(by_filter["filtered"], len(expected_ids))

            # Clamp out-of-range offset and limit safely.
            clamped = st.query_tasks(limit=99999, offset=-10)
            self.assertEqual(clamped["offset"], 0)
            self.assertEqual(clamped["limit"], 2000)

    def test_admin_tasks_http_endpoint(self):
        orig_tasks = dict(app.store.tasks)
        try:
            app.store.tasks.clear()
            for i in range(230):
                tid = f"http_task_{i:04d}"
                app.store.tasks[tid] = {
                    "id": tid,
                    "object": "task",
                    "kind": "video" if i % 2 == 0 else "image",
                    "prompt": f"clip {i}",
                    "status": "completed" if i % 4 else "failed",
                    "created_at": 1700001000 + i,
                    "updated_at": 1700001000 + i,
                    "result": None,
                    "error": "boom" if i % 4 == 0 else None,
                }
            code, body = asyncio.run(_asgi_get("/admin/tasks", "limit=25&offset=205&sort=desc"))
            self.assertEqual(code, 200)
            self.assertEqual(body["total"], 230)
            self.assertEqual(body["filtered"], 230)
            self.assertEqual(body["offset"], 205)
            self.assertEqual(body["limit"], 25)
            self.assertEqual(len(body["tasks"]), 25)
            self.assertEqual(body["tasks"][0]["id"], "http_task_0024")
            self.assertEqual(body["tasks"][-1]["id"], "http_task_0000")
            self.assertEqual(body["stats"]["total"], 230)
            self.assertEqual(body["stats"]["failed"], 58)
            self.assertEqual(body["stats"]["succeeded"], 172)

            code2, filtered = asyncio.run(_asgi_get("/admin/tasks", "status=failed&kind=video&limit=100"))
            self.assertEqual(code2, 200)
            self.assertEqual(filtered["total"], 230)
            self.assertEqual(filtered["filtered"], 58)
            self.assertEqual(len(filtered["tasks"]), 58)
        finally:
            app.store.tasks.clear()
            app.store.tasks.update(orig_tasks)


if __name__ == "__main__":
    unittest.main()
