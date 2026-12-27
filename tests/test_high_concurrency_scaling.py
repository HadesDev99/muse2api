"""High-concurrency scaling tests: coalesced SQLite batching, O(1) task indexes, disk-spooled refs, and bounded task dispatch."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="muse-scale-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="scale-test-key",
    MUSE2API_AUTO_UPDATE="0",
    MUSE2API_RUST_WORKER="0",
)

from muse2api import app, engine as engine_mod, rust_bridge
from muse2api.config import Config
from muse2api.store import Store


def _make_png_bytes(size_bytes: int) -> bytes:
    header = b"\x89PNG\r\n\x1a\n"
    if size_bytes <= len(header):
        return header
    return header + (b"A" * (size_bytes - len(header)))


class HighConcurrencyScalingTests(unittest.TestCase):
    def test_coalesced_sqlite_batching_and_durability(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "batch.db")
            cfg = Config(base_dir=tmp, db_path=db_path, max_tasks=2000)
            cfg.ensure_dirs()
            st = Store(cfg)
            st._task_flush_interval = 0.05
            st._task_flush_batch_size = 128

            t0 = time.perf_counter()
            tids = []
            for i in range(1000):
                t = st.create_task("video", f"prompt {i}", progress=10)
                st.update_task(t["id"], status="processing", progress=50)
                st.update_task(t["id"], status="completed", progress=100)
                tids.append(t["id"])
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 2000.0, f"1000x3 task writes too slow: {elapsed_ms:.1f}ms")

            # Force flush and verify transaction coalescing + exact persistence.
            st.flush()
            self.assertGreaterEqual(st._task_flush_tx_count, 1)
            self.assertLess(st._task_flush_tx_count, 200, f"Expected coalesced commits, got {st._task_flush_tx_count}")

            # Delete one task and verify flush does not resurrect it.
            del_id = tids[0]
            self.assertTrue(st.delete_task(del_id))
            st.flush()
            st._db.close()

            reloaded = Store(cfg)
            self.assertEqual(len(reloaded.tasks), 999)
            self.assertIsNone(reloaded.get_task(del_id))
            sample = reloaded.get_task(tids[-1])
            self.assertIsNotNone(sample)
            self.assertEqual(sample["status"], "completed")
            self.assertEqual(sample["progress"], 100)
            reloaded._db.close()

    def test_o1_task_indexes_and_direct_reassignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(base_dir=tmp, db_path=os.path.join(tmp, "idx.db"), max_tasks=60)
            cfg.ensure_dirs()
            st = Store(cfg)

            self.assertEqual(st.active_task_count(), 0)
            self.assertEqual(st.queued_task_counts(), (0, 0))

            img_key = hashlib.sha256(b"idem-1").hexdigest()
            t_img = st.create_task("image", "cat", image_request_key=img_key)
            t_vid = st.create_task("video", "dog")
            self.assertEqual(st.active_task_count("image"), 1)
            self.assertEqual(st.active_task_count("video"), 1)
            self.assertEqual(st.active_task_count(), 2)
            self.assertEqual(st.queued_task_counts(), (1, 1))
            self.assertEqual(st.find_task_by_image_key(img_key)["id"], t_img["id"])

            st.update_task(t_vid["id"], status="processing")
            self.assertEqual(st.active_task_count("video"), 1)
            self.assertEqual(st.queued_task_counts(), (1, 0))

            st.update_task(t_img["id"], status="completed")
            self.assertEqual(st.active_task_count("image"), 0)
            self.assertEqual(st.queued_task_counts(), (0, 0))
            self.assertEqual(st.find_task_by_image_key(img_key)["id"], t_img["id"])

            # Direct dict reassignment must rebuild indexes cleanly.
            st.tasks = {
                "direct_v": {"id": "direct_v", "kind": "video", "status": "queued"},
                "direct_i": {"id": "direct_i", "kind": "image", "status": "processing", "image_request_key": "k2"},
            }
            self.assertEqual(st.active_task_count("video"), 1)
            self.assertEqual(st.active_task_count("image"), 1)
            self.assertEqual(st.queued_task_counts(), (0, 1))
            self.assertEqual(st.find_task_by_image_key("k2")["id"], "direct_i")

            # Clear and verify pruning keeps queued tasks while trimming finished ones past max_tasks.
            st.clear_tasks(keep=0)
            self.assertEqual(st.active_task_count(), 0)
            q_vid = st.create_task("video", "stay queued")
            for i in range(80):
                t = st.create_task("image", f"done {i}")
                st.update_task(t["id"], status="completed")
            # Next create triggers O(1)-guarded prune once finished > max_tasks (60) + slack (10).
            st.create_task("image", "trigger prune")
            self.assertIsNotNone(st.get_task(q_vid["id"]))
            self.assertLessEqual(len(st.tasks), 72)
            st.flush()
            st._db.close()

    def test_ref_spool_security_roundtrip_and_cleanup(self):
        raw_large = _make_png_bytes(128 * 1024)
        b64_large = base64.b64encode(raw_large).decode("ascii")
        data_url_large = f"data:image/png;base64,{b64_large}"
        data_url_small = "data:image/png;base64," + base64.b64encode(_make_png_bytes(64)).decode("ascii")

        # Untrusted ref_spool strings must be rejected everywhere.
        for forged in (
            "ref_spool:deadbeef|image/png|/etc/passwd",
            f"ref_spool:{engine_mod._REF_SPOOL_NONCE}|image/png|/etc/passwd",
            f"ref_spool:{engine_mod._REF_SPOOL_NONCE}|image/png|{os.path.join(app.CFG.data_dir, 'ref_spool', '..', 'muse2api.db')}",
            "ref_spool:malformed",
        ):
            with self.assertRaises(engine_mod.RefImageSafetyError):
                app.engine._normalize_image(forged)
            with self.assertRaises(engine_mod.RefImageSafetyError):
                app.engine.normalize_chat_attachment(forged)
            with self.assertRaises(app.HTTPException) as ctx:
                app._prepare_reference_images([forged])
            self.assertEqual(ctx.exception.status_code, 400)

        # Spooling keeps small refs inline and spools large refs to disk.
        spooled, files = app._spool_queued_refs([data_url_small, data_url_large])
        try:
            self.assertEqual(spooled[0], data_url_small)
            self.assertTrue(spooled[1].startswith(engine_mod.REF_SPOOL_PREFIX))
            self.assertEqual(len(files), 1)
            self.assertTrue(os.path.isfile(files[0]))
            self.assertEqual(app._reference_kinds(spooled), ["image", "image"])

            # Python fallback _normalize_image can still read valid internal spool tokens.
            got_b64, got_mime = app.engine._normalize_image(spooled[1])
            self.assertEqual(got_mime, "image/png")
            self.assertEqual(base64.b64decode(got_b64), raw_large)

            # Rust bridge passes file path directly with zero base64 payload.
            temp_files: list[str] = []
            payload = rust_bridge._prepare_refs_payload(app.engine, spooled, temp_files=temp_files)
            self.assertEqual(len(payload), 2)
            self.assertIn("data_base64", payload[0])
            self.assertNotIn("path", payload[0])
            self.assertEqual(payload[1]["path"], files[0])
            self.assertNotIn("data_base64", payload[1])
            self.assertEqual(temp_files, [])

            # Large unspooled data URL (>= 256 KiB) auto-spools in rust_bridge into temp_files.
            raw_huge = _make_png_bytes(300 * 1024)
            huge_url = "data:image/png;base64," + base64.b64encode(raw_huge).decode("ascii")
            payload2 = rust_bridge._prepare_refs_payload(app.engine, [huge_url], temp_files=temp_files)
            self.assertEqual(len(temp_files), 1)
            self.assertEqual(payload2[0]["path"], temp_files[0])
            self.assertNotIn("data_base64", payload2[0])
            engine_mod.cleanup_spooled_refs(temp_files)
            self.assertFalse(os.path.exists(temp_files[0]))

            # Stale spool cleanup deletes only foreign-nonce files and preserves live-nonce files.
            stale_path = os.path.join(engine_mod.ref_spool_dir(app.CFG.data_dir), "00000000-stale.png")
            with open(stale_path, "wb") as f:
                f.write(b"stale")
            removed = engine_mod.purge_stale_ref_spool(app.CFG.data_dir)
            self.assertGreaterEqual(removed, 1)
            self.assertFalse(os.path.exists(stale_path))
            self.assertTrue(os.path.isfile(files[0]))
        finally:
            engine_mod.cleanup_spooled_refs(files)
        self.assertFalse(os.path.exists(files[0]))

    def test_video_task_spools_large_ref_and_cleans_up_on_completion_and_error(self):
        raw_large = _make_png_bytes(96 * 1024)
        large_url = "data:image/png;base64," + base64.b64encode(raw_large).decode("ascii")
        seen_paths: list[str] = []

        def fake_gen(prompt, kind, timeout, **kwargs):
            refs = kwargs.get("reference_images") or []
            self.assertEqual(len(refs), 1)
            self.assertTrue(refs[0].startswith(engine_mod.REF_SPOOL_PREFIX))
            _, path = engine_mod.parse_ref_spool_token(refs[0], app.CFG.data_dir)
            seen_paths.append(path)
            self.assertTrue(os.path.isfile(path))
            if "FAIL" in prompt:
                raise app.MuseGenerationError("simulated failure")
            return {"filename": "out.mp4", "size": 100, "kind": "video", "duration": 5}, "acc1"

        with patch.object(app, "_run_generation", side_effect=fake_gen):
            r_ok = asyncio.run(app.create_video(app.VideoRequest(prompt="ok clip", images=[large_url])))
            r_err = asyncio.run(app.create_video(app.VideoRequest(prompt="FAIL clip", images=[large_url])))
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                t1 = app.store.get_task(r_ok["id"])
                t2 = app.store.get_task(r_err["id"])
                if t1["status"] in ("completed", "failed") and t2["status"] in ("completed", "failed"):
                    break
                time.sleep(0.01)

        self.assertEqual(app.store.get_task(r_ok["id"])["status"], "completed")
        self.assertEqual(app.store.get_task(r_err["id"])["status"], "failed")
        self.assertEqual(len(seen_paths), 2)
        for p in seen_paths:
            self.assertFalse(os.path.exists(p), f"Spool file leaked: {p}")

    def test_bounded_task_dispatcher_caps_threads(self):
        orig_conc = app.CFG.max_concurrency
        dispatcher = app._TaskDispatcher(idle_timeout=0.2)
        gate = threading.Event()
        done_lock = threading.Lock()
        done_count = 0
        try:
            app.CFG.max_concurrency = 16
            cap = dispatcher._max_workers()
            self.assertEqual(cap, 32)

            def job():
                nonlocal done_count
                gate.wait(timeout=5.0)
                with done_lock:
                    done_count += 1

            for _ in range(150):
                dispatcher.submit(job)

            time.sleep(0.05)
            st = dispatcher.stats()
            self.assertLessEqual(st["workers"], cap)
            self.assertGreater(st["queued"], 100)

            gate.set()
            deadline = time.monotonic() + 5.0
            while done_count < 150 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(done_count, 150)
        finally:
            gate.set()
            app.CFG.max_concurrency = orig_conc

    def test_account_pool_o1_async_waiter_contention_and_pinned_wakeup(self):
        async def _run():
            now = int(time.time())
            orig_accounts = app.store.accounts
            try:
                app.store.accounts = [
                    {
                        "id": f"wa_{i}", "label": f"wa_{i}",
                        "cookies": {"hatch_sess": "x"}, "cookies_exp": {},
                        "enabled": True, "ok": True, "created_at": now,
                        "last_used": 0.0, "use_count": 0,
                        "video_timestamps": [], "video_cooldown_until": 0,
                    }
                    for i in range(100)
                ]
                app.store._rebuild_account_index()
                pool = app.AccountPoolManager(app.store)
                held = [pool.acquire(kind="image", record_use=False) for _ in range(100)]

                # Pinned waiter must wake before generic waiters when its specific account is released.
                pinned_got = []
                generic_tasks = [
                    asyncio.create_task(pool.aacquire(kind="image", timeout=10.0, record_use=False))
                    for _ in range(2000)
                ]
                await asyncio.sleep(0.02)
                target_aid = held[0]["id"]
                pinned_task = asyncio.create_task(
                    pool.aacquire(account_id=target_aid, timeout=10.0, record_use=False)
                )
                await asyncio.sleep(0.02)
                pool.release(target_aid)
                pinned_acc = await asyncio.wait_for(pinned_task, timeout=2.0)
                self.assertEqual(pinned_acc["id"], target_aid)
                pinned_got.append(pinned_acc["id"])
                pool.release(target_aid)

                # Release remaining 99 accounts and measure full 2,000-waiter drain speed.
                t0 = time.perf_counter()
                for a in held[1:]:
                    pool.release(a["id"])

                async def _finish(t):
                    acc = await t
                    pool.release(acc["id"])

                await asyncio.gather(*(_finish(t) for t in generic_tasks))
                drain_ms = (time.perf_counter() - t0) * 1000.0
                self.assertLess(drain_ms, 2000.0, f"2k waiter drain too slow: {drain_ms:.1f}ms")
                self.assertEqual(len(pool.busy_accounts), 0)
            finally:
                app.store.accounts = orig_accounts
                app.store._rebuild_account_index()

        asyncio.run(_run())

    def test_steady_state_prune_hysteresis_avoids_per_task_sort(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(base_dir=tmp, db_path=os.path.join(tmp, "prune.db"), max_tasks=5000)
            cfg.ensure_dirs()
            st = Store(cfg)
            st.tasks = {
                f"old_{i}": {
                    "id": f"old_{i}", "kind": "video", "status": "completed",
                    "created_at": 1700000000 + i, "updated_at": 1700000000 + i,
                }
                for i in range(5000)
            }
            st._rebuild_task_index()
            t0 = time.perf_counter()
            for i in range(400):
                t = st.create_task("video", f"steady {i}")
                st.update_task(t["id"], status="completed")
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(dt_ms, 300.0, f"Steady-state prune regression: {dt_ms:.1f}ms for 400 tasks")
            # Next wave crossing 5000 + 500 slack triggers one batched prune back to 5000 (then remaining ~100 stay in slack).
            for i in range(200):
                t = st.create_task("video", f"over {i}")
                st.update_task(t["id"], status="completed")
            st.create_task("video", "trigger")
            self.assertLessEqual(len(st.tasks), 5505)
            self.assertLess(len(st.tasks), 5200)
            st.flush()
            st._db.close()

    def test_async_rust_bridge_does_not_retry_http_500_on_reused_socket(self):
        async def _run():
            hits = 0

            async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
                nonlocal hits
                try:
                    while True:
                        raw = await reader.readuntil(b"\r\n\r\n")
                        hdrs = {}
                        for ln in raw[:-4].decode("latin-1").split("\r\n")[1:]:
                            if ":" in ln:
                                k, v = ln.split(":", 1)
                                hdrs[k.strip().lower()] = v.strip()
                        clen = int(hdrs.get("content-length") or 0)
                        if clen:
                            await reader.readexactly(clen)
                        hits += 1
                        if hits == 1:
                            body = b'{"ok":true,"result":{}}'
                            writer.write(
                                f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode()
                                + body
                            )
                            await writer.drain()
                        else:
                            body = b"boom"
                            writer.write(
                                f"HTTP/1.1 500 Internal Server Error\r\nContent-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode()
                                + body
                            )
                            await writer.drain()
                            return
                except Exception:
                    pass
                finally:
                    writer.close()

            srv = await asyncio.start_server(handler, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            orig_base = rust_bridge._BASE_URL
            rust_bridge._BASE_URL = f"http://127.0.0.1:{port}"
            try:
                # 1st call warms keep-alive pool.
                res = await rust_bridge._async_post_json(app.CFG, "/v1/generate", {"a": 1}, timeout=10.0)
                self.assertTrue(res["ok"])
                # 2nd call hits HTTP 500 on reused socket; must fail immediately without retrying!
                from types import SimpleNamespace
                fake_client = SimpleNamespace(
                    account_id="a1", proxy=None, engine=app.engine, _cache_key=lambda: ("a1", "")
                )
                with self.assertRaises(RuntimeError):
                    async for _ in rust_bridge.achat_stream_via_rust(
                        fake_client, {"vm_id": "v", "token": "t"}, "hi", 10.0, []
                    ):
                        pass
                self.assertEqual(hits, 2, f"HTTP 500 on reused socket must not retry (got {hits} hits)")
            finally:
                rust_bridge.close_async_pool()
                srv.close()
                await srv.wait_closed()
                rust_bridge._BASE_URL = orig_base

        asyncio.run(_run())

    def test_legacy_rust_worker_health_and_http_422_fallback_inline_refs(self):
        from types import SimpleNamespace

        raw_large = _make_png_bytes(96 * 1024)
        expected_b64 = base64.b64encode(raw_large).decode("ascii")
        large_url = f"data:image/png;base64,{expected_b64}"
        spooled, files = app._spool_queued_refs([large_url])

        orig_supports = rust_bridge._WORKER_SUPPORTS_REF_PATH
        orig_warned = rust_bridge._LEGACY_REF_WARNED
        orig_base = rust_bridge._BASE_URL

        async def _run():
            seen_gen_refs: list[list[dict]] = []
            seen_chat_refs: list[list[dict]] = []

            async def legacy_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
                try:
                    while True:
                        raw = await reader.readuntil(b"\r\n\r\n")
                        lines = raw[:-4].decode("latin-1").split("\r\n")
                        req_path = lines[0].split(" ", 2)[1]
                        hdrs = {}
                        for ln in lines[1:]:
                            if ":" in ln:
                                k, v = ln.split(":", 1)
                                hdrs[k.strip().lower()] = v.strip()
                        clen = int(hdrs.get("content-length") or 0)
                        body_bytes = await reader.readexactly(clen) if clen else b""
                        if req_path == "/health":
                            body = b'{"status":"ok","engine":"rust-noise-tokio","active_tasks":0,"warm_noise_conns":0}'
                            writer.write(
                                f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode()
                                + body
                            )
                            await writer.drain()
                            continue

                        req_obj = json.loads(body_bytes.decode("utf-8"))
                        refs = req_obj.get("refs") or []
                        if req_path == "/v1/generate":
                            seen_gen_refs.append(refs)
                        elif req_path == "/v1/chat/stream":
                            seen_chat_refs.append(refs)

                        if any("data_base64" not in item for item in refs):
                            err = b"Failed to deserialize the JSON body into the target type: refs[0]: missing field `data_base64` at line 1 column 7033"
                            writer.write(
                                f"HTTP/1.1 422 Unprocessable Entity\r\nContent-Type: text/plain\r\nContent-Length: {len(err)}\r\nConnection: keep-alive\r\n\r\n".encode()
                                + err
                            )
                            await writer.drain()
                            continue

                        if req_path == "/v1/generate":
                            ok_body = b'{"ok":true,"result":{"filename":"ok.mp4","kind":"video","size":123}}'
                            writer.write(
                                f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(ok_body)}\r\nConnection: keep-alive\r\n\r\n".encode()
                                + ok_body
                            )
                            await writer.drain()
                        elif req_path == "/v1/chat/stream":
                            ev1 = b'{"type":"delta","text":"ok"}\n'
                            ev2 = b'{"type":"done","session_id":"s1","seq":1}\n'
                            writer.write(
                                b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nTransfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                                + f"{len(ev1):x}\r\n".encode() + ev1 + b"\r\n"
                                + f"{len(ev2):x}\r\n".encode() + ev2 + b"\r\n"
                                + b"0\r\n\r\n"
                            )
                            await writer.drain()
                except Exception:
                    pass
                finally:
                    writer.close()

            srv = await asyncio.start_server(legacy_handler, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            rust_bridge._BASE_URL = f"http://127.0.0.1:{port}"
            fake_client = SimpleNamespace(
                account_id="a1", proxy=None, engine=app.engine, _cache_key=lambda: ("a1", "")
            )
            try:
                # 1. Simulate unknown capability (no /health yet): first async generate hits 422,
                #    auto-inlines data_base64, retries once, succeeds, and caches legacy mode.
                rust_bridge._WORKER_SUPPORTS_REF_PATH = None
                rust_bridge._LEGACY_REF_WARNED = False
                res = await rust_bridge.agenerate_via_rust(
                    fake_client, {"vm_id": "v", "token": "t"}, "make video", "video", 15.0, spooled
                )
                self.assertEqual(res["filename"], "ok.mp4")
                self.assertEqual(len(seen_gen_refs), 2)
                self.assertIn("path", seen_gen_refs[0][0])
                self.assertNotIn("data_base64", seen_gen_refs[0][0])
                self.assertEqual(seen_gen_refs[1][0]["data_base64"], expected_b64)
                self.assertNotIn("path", seen_gen_refs[1][0])
                self.assertFalse(rust_bridge._supports_ref_path())
                self.assertTrue(rust_bridge._refs_need_thread_prep(spooled))

                # 2. Subsequent call sends data_base64 immediately with zero 422 retries.
                res2 = await rust_bridge.agenerate_via_rust(
                    fake_client, {"vm_id": "v", "token": "t"}, "make video 2", "video", 15.0, spooled
                )
                self.assertEqual(res2["filename"], "ok.mp4")
                self.assertEqual(len(seen_gen_refs), 3)
                self.assertEqual(seen_gen_refs[2][0]["data_base64"], expected_b64)

                # 3. Async chat stream also recovers from HTTP 422 missing data_base64.
                rust_bridge._WORKER_SUPPORTS_REF_PATH = None
                chunks = []
                async for ch in rust_bridge.achat_stream_via_rust(
                    fake_client, {"vm_id": "v", "token": "t"}, "describe", 15.0, spooled
                ):
                    chunks.append(ch)
                self.assertEqual("".join(chunks), "ok")
                self.assertEqual(len(seen_chat_refs), 2)
                self.assertNotIn("data_base64", seen_chat_refs[0][0])
                self.assertEqual(seen_chat_refs[1][0]["data_base64"], expected_b64)

                # 4. Sync generate_via_rust recovers from HTTP 422 as well.
                rust_bridge._WORKER_SUPPORTS_REF_PATH = None
                res_sync = await asyncio.to_thread(
                    rust_bridge.generate_via_rust,
                    fake_client, {"vm_id": "v", "token": "t"}, "sync video", "video", 15.0, spooled,
                )
                self.assertEqual(res_sync["filename"], "ok.mp4")
                self.assertEqual(len(seen_gen_refs), 5)
                self.assertEqual(seen_gen_refs[4][0]["data_base64"], expected_b64)

                # 5. Probing /health on legacy rust-noise-tokio marks supports_ref_path=False up front.
                rust_bridge._WORKER_SUPPORTS_REF_PATH = None
                h = await asyncio.to_thread(rust_bridge.health, app.CFG, 2.0)
                self.assertIsNotNone(h)
                self.assertFalse(rust_bridge._supports_ref_path())
                payload_legacy = rust_bridge._prepare_refs_payload(app.engine, spooled)
                self.assertEqual(payload_legacy[0]["data_base64"], expected_b64)
                self.assertNotIn("path", payload_legacy[0])
            finally:
                rust_bridge.close_async_pool()
                srv.close()
                await srv.wait_closed()

        try:
            asyncio.run(_run())
        finally:
            engine_mod.cleanup_spooled_refs(files)
            rust_bridge._WORKER_SUPPORTS_REF_PATH = orig_supports
            rust_bridge._LEGACY_REF_WARNED = orig_warned
            rust_bridge._BASE_URL = orig_base

    def test_async_noise_falls_back_to_python_only_on_local_rust_worker_errors(self):
        from muse2api import noise_client

        client = noise_client.NoiseClient(app.engine, {"hatch_sess": "tok"}, account_id="acc_fb")

        async def _fake_creds(force_refresh=False):
            return {"vm_id": "vm1", "token": "tok1", "notary_token": ""}

        async def _run():
            # 1. Local Rust worker disconnect falls back to Python generate(..., _use_rust=False).
            fallback_calls: list[dict] = []

            def _fake_py_gen(prompt, **kwargs):
                fallback_calls.append({"prompt": prompt, **kwargs})
                return {"filename": "py_ok.mp4", "kind": "video", "size": 50}

            with (
                patch.object(client, "afetch_credentials", side_effect=_fake_creds),
                patch.object(rust_bridge, "agenerate_via_rust", side_effect=ConnectionRefusedError("worker down")),
                patch.object(client, "generate", side_effect=_fake_py_gen),
            ):
                res = await client.agenerate("draw cat", expect="video", timeout=30.0, reference_images=["r1"])
            self.assertEqual(res["filename"], "py_ok.mp4")
            self.assertEqual(len(fallback_calls), 1)
            self.assertFalse(fallback_calls[0]["_use_rust"])
            self.assertEqual(fallback_calls[0]["reference_images"], ["r1"])

            # 2. Domain/Muse errors and timeouts MUST NOT fall back to Python Noise.
            for err in (
                engine_mod.MuseAuthError("expired"),
                engine_mod.MuseProxyError("bad proxy"),
                engine_mod.MuseQuotaExhaustedError("limit"),
                engine_mod.MuseModelRefusalError("policy"),
                asyncio.TimeoutError("timed out"),
            ):
                fallback_calls.clear()
                with (
                    patch.object(client, "afetch_credentials", side_effect=_fake_creds),
                    patch.object(rust_bridge, "agenerate_via_rust", side_effect=err),
                    patch.object(client, "generate", side_effect=_fake_py_gen),
                ):
                    with self.assertRaises(type(err)):
                        await client.agenerate("draw cat", expect="video", timeout=30.0)
                self.assertEqual(fallback_calls, [])

            # 3. Async chat falls back to Python Noise before yielding, never after yielding.
            chat_fb_calls: list[dict] = []

            def _fake_py_chat(prompt, **kwargs):
                chat_fb_calls.append({"prompt": prompt, **kwargs})
                yield "hello "
                yield "python"

            async def _failing_rust_chat(*args, **kwargs):
                raise ConnectionRefusedError("worker down")
                yield ""  # pragma: no cover

            with (
                patch.object(client, "afetch_credentials", side_effect=_fake_creds),
                patch.object(rust_bridge, "achat_stream_via_rust", side_effect=_failing_rust_chat),
                patch.object(client, "chat_stream", side_effect=_fake_py_chat),
            ):
                chunks = [c async for c in client.achat_stream("hi", timeout=30.0)]
            self.assertEqual("".join(chunks), "hello python")
            self.assertEqual(len(chat_fb_calls), 1)
            self.assertFalse(chat_fb_calls[0]["_use_rust"])

            # Once a chunk has been yielded, a mid-stream Rust drop must raise rather than duplicate.
            chat_fb_calls.clear()

            async def _mid_drop_rust_chat(*args, **kwargs):
                yield "partial"
                raise ConnectionResetError("dropped mid stream")

            with (
                patch.object(client, "afetch_credentials", side_effect=_fake_creds),
                patch.object(rust_bridge, "achat_stream_via_rust", side_effect=_mid_drop_rust_chat),
                patch.object(client, "chat_stream", side_effect=_fake_py_chat),
            ):
                got = []
                with self.assertRaises(ConnectionResetError):
                    async for c in client.achat_stream("hi", timeout=30.0):
                        got.append(c)
            self.assertEqual(got, ["partial"])
            self.assertEqual(chat_fb_calls, [])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
