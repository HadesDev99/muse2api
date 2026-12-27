"""10,000-concurrency (Image + Video + Chat SSE) and >10k account pool scaling verification."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
try:
    import resource
except ImportError:  # Windows
    resource = None
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="muse-10k-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="scale-10k-key",
    MUSE2API_AUTO_UPDATE="0",
    MUSE2API_RUST_WORKER="0",
    MUSE2API_CONCURRENCY="10000",
    MUSE2API_MAX_TASKS="25000",
)

from muse2api import app, noise_client, rust_bridge
from muse2api.config import Config
from muse2api.store import Store


class _MockRustServer:
    """Minimal asyncio HTTP/1.1 keep-alive server mimicking muse-noise-worker at 10k+ concurrency."""

    def __init__(self, barrier_target: int = 0):
        self.barrier_target = barrier_target
        self.in_flight = 0
        self.peak_in_flight = 0
        self.total_generate = 0
        self.total_chat = 0
        self.total_delete = 0
        self.release_gate = asyncio.Event()
        if barrier_target <= 0:
            self.release_gate.set()
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> str:
        self._server = await asyncio.start_server(
            self._handle_conn, "127.0.0.1", 0, backlog=16384, limit=4 * 1024 * 1024
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    raw_head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionError):
                    return
                head_lines = raw_head[:-4].decode("latin-1").split("\r\n")
                if not head_lines:
                    return
                req_parts = head_lines[0].split(" ", 2)
                if len(req_parts) < 2:
                    return
                path = req_parts[1]
                headers: dict[str, str] = {}
                for ln in head_lines[1:]:
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                clen = int(headers.get("content-length") or 0)
                raw_body = await reader.readexactly(clen) if clen > 0 else b"{}"
                payload = json.loads(raw_body.decode("utf-8"))

                self.in_flight += 1
                if self.in_flight > self.peak_in_flight:
                    self.peak_in_flight = self.in_flight
                if self.barrier_target > 0 and self.peak_in_flight >= self.barrier_target:
                    self.release_gate.set()
                try:
                    if self.barrier_target > 0 and path in ("/v1/generate", "/v1/chat/stream"):
                        await asyncio.wait_for(self.release_gate.wait(), timeout=20.0)

                    if path == "/v1/generate":
                        self.total_generate += 1
                        expect = payload.get("expect") or "image"
                        ext = ".mp4" if expect == "video" else ".webp"
                        resp_obj = {
                            "ok": True,
                            "result": {
                                "path": "",
                                "filename": f"mock_{self.total_generate}{ext}",
                                "size": 1024,
                                "ext": ext,
                                "mime": "video/mp4" if expect == "video" else "image/webp",
                                "kind": expect,
                                "via": "rust-noise",
                                "duration": 6 if expect == "video" else 0,
                            },
                        }
                        body = json.dumps(resp_obj).encode("utf-8")
                        writer.write(
                            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                            f"Content-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode("ascii")
                            + body
                        )
                        await writer.drain()
                    elif path == "/v1/chat/stream":
                        self.total_chat += 1
                        c1 = json.dumps({"type": "delta", "text": "Hello "}).encode("utf-8") + b"\n"
                        c2 = json.dumps({"type": "delta", "text": "from 10k!"}).encode("utf-8") + b"\n"
                        c3 = json.dumps({"type": "done", "session_id": f"sid_{self.total_chat}", "seq": 2}).encode("utf-8") + b"\n"
                        writer.write(
                            b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                            b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                        )
                        for ch in (c1, c2, c3):
                            writer.write(f"{len(ch):x}\r\n".encode("ascii") + ch + b"\r\n")
                        writer.write(b"0\r\n\r\n")
                        await writer.drain()
                    elif path == "/v1/session/delete":
                        self.total_delete += 1
                        body = b'{"ok":true}'
                        writer.write(
                            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                            f"Content-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode("ascii")
                            + body
                        )
                        await writer.drain()
                    else:
                        body = b'{"status":"ok","engine":"mock-rust","active_tasks":0,"warm_noise_conns":0}'
                        writer.write(
                            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                            f"Content-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode("ascii")
                            + body
                        )
                        await writer.drain()
                finally:
                    self.in_flight -= 1
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass


class TenKConcurrencyTests(unittest.TestCase):
    def test_10k_simultaneous_image_video_chat_and_15k_pool(self):
        async def _run():
            n_accounts = 15_000
            # Respect OS socket/fd limits on macOS (somaxconn=128) and restricted CI runners while running full 10k on Linux.
            soft_nofile = 65536
            if resource is not None:
                try:
                    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
                    target = min(hard, 65536) if hard > 0 else 65536
                    if soft < target:
                        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
                        soft = target
                    soft_nofile = soft
                except Exception:
                    try:
                        soft_nofile = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
                    except Exception:
                        pass
            max_by_fd = max(200, (soft_nofile - 512) // 2)
            # macOS default kern.ipc.somaxconn=128 and 16k ephemeral port range cap single-process loopback bursts.
            env_total = int(os.environ.get("MUSE2API_TEST_10K_TASKS", "0") or 0)
            default_total = 2_000 if sys.platform == "darwin" else 10_000
            total_tasks = min(env_total or default_total, max_by_fd, 10_000)
            n_video = int(total_tasks * 0.4)
            n_image = int(total_tasks * 0.3)
            n_chat = total_tasks - n_video - n_image

            now = int(time.time())
            mono = time.monotonic()
            orig_accounts = app.store.accounts
            orig_conc = app.CFG.max_concurrency
            orig_limit = app.GEN_LOCK.limit
            orig_base = rust_bridge._BASE_URL

            srv = _MockRustServer(barrier_target=total_tasks)
            url = await srv.start()
            try:
                # Seed 15,000 healthy accounts across 100 proxies with warm token cache.
                seeded = []
                noise_client.invalidate_token_cache(None)
                with noise_client._TOKEN_CACHE_LOCK:
                    for i in range(n_accounts):
                        aid = f"acc15k_{i:06d}"
                        psrv = f"http://127.0.0.1:{18801 + (i % 100)}"
                        seeded.append({
                            "id": aid,
                            "label": aid,
                            "cookies": {"hatch_sess": f"s_{i}", "hatch_vml": f"v_{i}"},
                            "cookies_exp": {"hatch_sess": now + 20 * 86400, "hatch_vml": now + 48 * 3600},
                            "expires_at": now + 48 * 3600,
                            "enabled": True,
                            "ok": True,
                            "created_at": now - 3600,
                            "synced_at": now,
                            "last_keepalive": now,
                            "last_used": 0.0,
                            "use_count": 0,
                            "proxy": {"server": psrv, "username": "", "password": ""},
                            "video_timestamps": [],
                            "video_cooldown_until": 0,
                        })
                        noise_client._token_cache_set_locked(
                            (aid, psrv),
                            {"vm_id": f"vm_{i}", "endpoint_url": f"wss://vm_{i}.metaaivm.com/", "token": "tok", "notary_token": "", "ts": mono},
                        )

                app.store.accounts = seeded
                app.store._rebuild_account_index()
                app.CFG.max_concurrency = total_tasks
                app.GEN_LOCK.set_limit(total_tasks)
                rust_bridge._BASE_URL = url

                # Verify O(matched) proxy index and lightweight keepalive scan at 15k accounts.
                t_px = time.perf_counter()
                matched = app.store.account_ids_for_proxies({"http://127.0.0.1:18801"})
                px_ms = (time.perf_counter() - t_px) * 1000.0
                self.assertEqual(len(matched), 150)
                self.assertLess(px_ms, 5.0, f"Proxy reverse lookup too slow: {px_ms:.2f}ms")

                t_ka = time.perf_counter()
                to_probe, q_cands, sk_prev, sk_cnt = app.store.keepalive_scan(now=now)
                ka_ms = (time.perf_counter() - t_ka) * 1000.0
                self.assertEqual(to_probe, [])
                self.assertEqual(sk_cnt, n_accounts)
                self.assertLessEqual(len(sk_prev), 200)
                self.assertLess(ka_ms, 250.0, f"15k keepalive_scan too slow: {ka_ms:.1f}ms")

                base_threads = threading.active_count()
                t0 = time.perf_counter()

                async def run_video(idx: int):
                    res, acc_id = await app._arun_generation(f"vid {idx}", "video", 60, duration_sec=6)
                    self.assertEqual(res["kind"], "video")
                    self.assertTrue(acc_id.startswith("acc15k_"))

                async def run_image(idx: int):
                    res, acc_id = await app._arun_generation(f"img {idx}", "image", 60)
                    self.assertEqual(res["kind"], "image")
                    self.assertTrue(acc_id.startswith("acc15k_"))

                async def run_chat(idx: int):
                    acc = app._pick_chat_account()
                    self.assertIsNotNone(acc)
                    parts = []
                    async for kind, piece in app.asafe_chat_stream(
                        acc["cookies"], f"hi {idx}", acc.get("cookies_exp"), 60, acc["id"], emit_events=True
                    ):
                        if kind == "text":
                            parts.append(piece)
                    self.assertEqual("".join(parts), "Hello from 10k!")

                async def _no_live_renew(*_a, **_kw):
                    raise RuntimeError("offline test must not call live renew")

                with patch.object(rust_bridge, "is_running", return_value=True), \
                     patch.object(app, "_schedule_quota_refresh", return_value=None), \
                     patch.object(app.engine, "arenew_session_http", side_effect=_no_live_renew):
                    all_coros = (
                        [run_video(i) for i in range(n_video)]
                        + [run_image(i) for i in range(n_image)]
                        + [run_chat(i) for i in range(n_chat)]
                    )
                    # Launch in small waves so OS listen backlogs (somaxconn=128 on macOS) accept all sockets cleanly
                    # while every task still holds simultaneously at the server barrier until peak_in_flight == total_tasks.
                    tasks: list[asyncio.Task] = []
                    wave = 64 if sys.platform == "darwin" else 512
                    for i in range(0, len(all_coros), wave):
                        for coro in all_coros[i:i + wave]:
                            tasks.append(asyncio.create_task(coro))
                        await asyncio.sleep(0.005 if sys.platform == "darwin" else 0.002)
                    await asyncio.gather(*tasks)

                elapsed = time.perf_counter() - t0
                peak_threads = threading.active_count()
                self.assertEqual(srv.peak_in_flight, total_tasks)
                self.assertEqual(srv.total_generate, n_video + n_image)
                self.assertEqual(srv.total_chat, n_chat)
                self.assertEqual(app.GEN_LOCK.active_count(), 0)
                self.assertEqual(len(app.ACCOUNT_POOL.busy_accounts), 0)
                # Zero-thread async fast-path must NOT spawn thousands of OS threads.
                self.assertLess(peak_threads - base_threads, 32, f"Unexpected thread growth: {base_threads} -> {peak_threads}")

                # Verify O(1) swap-pop delete on 15k accounts.
                t_del = time.perf_counter()
                self.assertTrue(app.store.delete_account("acc15k_000100"))
                del_ms = (time.perf_counter() - t_del) * 1000.0
                self.assertEqual(len(app.store.accounts), n_accounts - 1)
                self.assertIsNone(app.store.get_account("acc15k_000100"))
                # Allow CI disk fsync headroom right after 10k dirty-account updates while still catching O(N) regressions.
                self.assertLess(del_ms, 500.0, f"15k delete_account too slow: {del_ms:.2f}ms")

                print(
                    f"PASS 10k concurrent ({n_video} video + {n_image} image + {n_chat} chat) "
                    f"on {n_accounts} accounts in {elapsed:.2f}s | peak_in_flight={srv.peak_in_flight} "
                    f"threads={base_threads}->{peak_threads} px_lookup={px_ms:.2f}ms "
                    f"ka_scan={ka_ms:.1f}ms delete={del_ms:.2f}ms"
                )
            finally:
                rust_bridge.close_async_pool()
                await srv.stop()
                rust_bridge._BASE_URL = orig_base
                app.CFG.max_concurrency = orig_conc
                app.GEN_LOCK.set_limit(orig_limit)
                app.store.accounts = orig_accounts
                app.store._rebuild_account_index()
                noise_client.invalidate_token_cache(None)

        asyncio.run(_run())

    def test_hybrid_locks_cancellation_no_slot_leak(self):
        async def _run():
            lock = app.ConcurrencyLock(limit=5)
            held = [await lock.aacquire(timeout=1.0) for _ in range(5)]
            self.assertTrue(all(held))

            waiters = [asyncio.create_task(lock.aacquire(timeout=5.0)) for _ in range(100)]
            await asyncio.sleep(0.02)
            # Cancel half of the waiters while queued.
            for t in waiters[:50]:
                t.cancel()
            await asyncio.gather(*waiters[:50], return_exceptions=True)

            # Release initial 5 slots; remaining 50 must drain cleanly as each releases.
            for _ in range(5):
                lock.release()

            async def drain(t: asyncio.Task):
                ok = await t
                self.assertTrue(ok)
                lock.release()

            await asyncio.gather(*(drain(t) for t in waiters[50:]))
            self.assertEqual(lock.active_count(), 0)

        asyncio.run(_run())

    def test_coalesced_account_persistence_and_bounded_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "acct_batch.db")
            cfg = Config(base_dir=tmp, db_path=db_path)
            cfg.ensure_dirs()
            st = Store(cfg)
            st._account_flush_interval = 0.05
            st._account_flush_batch_size = 500

            ids = [st.add_account({"hatch_sess": f"s{i}"}, f"a{i}")["id"] for i in range(100)]
            tx_before = st._account_flush_tx_count
            for aid in ids:
                st.mark(aid, True, "ok")
                st.record_video_success(aid, duration_sec=6)
                st.update_account(aid, debounced=True, synced_at=int(time.time()))
            st.flush()
            self.assertGreaterEqual(st._account_flush_tx_count - tx_before, 1)
            self.assertLess(st._account_flush_tx_count - tx_before, 20)
            st._db.close()

            reloaded = Store(cfg)
            self.assertEqual(len(reloaded.accounts), 100)
            self.assertEqual(len(reloaded.get_account(ids[0])["video_timestamps"]), 1)
            reloaded._db.close()

        # Verify bounded _TOKEN_CACHE LRU + O(1) per-account invalidation.
        orig_max = noise_client._TOKEN_CACHE_MAX
        try:
            noise_client.invalidate_token_cache(None)
            noise_client._TOKEN_CACHE_MAX = 200
            with noise_client._TOKEN_CACHE_LOCK:
                for i in range(500):
                    noise_client._token_cache_set_locked((f"a_{i}", "p"), {"vm_id": "v", "token": "t", "ts": 1.0})
                self.assertEqual(len(noise_client._TOKEN_CACHE), 200)
            noise_client.invalidate_token_cache("a_499")
            with noise_client._TOKEN_CACHE_LOCK:
                self.assertNotIn(("a_499", "p"), noise_client._TOKEN_CACHE)
        finally:
            noise_client._TOKEN_CACHE_MAX = orig_max
            noise_client.invalidate_token_cache(None)

    def test_video_admission_cap_returns_429(self):
        orig_max_tasks = app.CFG.max_tasks
        orig_conc = app.CFG.max_concurrency
        orig_tasks = dict(app.store.tasks)
        try:
            app.CFG.max_tasks = 50
            app.CFG.max_concurrency = 10
            # Cap = max(50, 10*2) = 50 queued videos.
            app.store.tasks = {
                f"v_{i}": {"id": f"v_{i}", "kind": "video", "status": "queued", "created_at": i}
                for i in range(50)
            }
            app.store._rebuild_task_index()
            with self.assertRaises(app.HTTPException) as ctx:
                asyncio.run(app.create_video(app.VideoRequest(prompt="overflow clip")))
            self.assertEqual(ctx.exception.status_code, 429)
        finally:
            app.CFG.max_tasks = orig_max_tasks
            app.CFG.max_concurrency = orig_conc
            app.store.tasks = orig_tasks
            app.store._rebuild_task_index()

    def test_all_four_chat_sse_routes_async_fast_path(self):
        async def _run():
            srv = _MockRustServer(barrier_target=0)
            url = await srv.start()
            orig_base = rust_bridge._BASE_URL
            orig_accounts = app.store.accounts
            now = int(time.time())
            mono = time.monotonic()
            try:
                acc = {
                    "id": "sse_acc_1",
                    "label": "sse1",
                    "cookies": {"hatch_sess": "s1", "hatch_vml": "v1"},
                    "cookies_exp": {"hatch_sess": now + 86400 * 20, "hatch_vml": now + 3600 * 40},
                    "expires_at": now + 3600 * 40,
                    "enabled": True,
                    "ok": True,
                    "synced_at": now,
                    "last_keepalive": now,
                    "created_at": now - 100,
                }
                app.store.accounts = [acc]
                app.store._rebuild_account_index()
                rust_bridge._BASE_URL = url
                with noise_client._TOKEN_CACHE_LOCK:
                    noise_client._token_cache_set_locked(
                        ("sse_acc_1", ""),
                        {"vm_id": "vm_sse", "endpoint_url": "wss://vm_sse.metaaivm.com/", "token": "tok", "notary_token": "", "ts": mono},
                    )

                async def drain_streaming(resp) -> str:
                    chunks = []
                    async for ch in resp.body_iterator:
                        chunks.append(ch.decode("utf-8") if isinstance(ch, bytes) else str(ch))
                    return "".join(chunks)

                with patch.object(rust_bridge, "is_running", return_value=True), \
                     patch.object(app, "_schedule_quota_refresh", return_value=None):
                    # 1. OpenAI /v1/chat/completions
                    r1 = await app.chat_completions(app.ChatRequest(
                        messages=[{"role": "user", "content": "hi"}], stream=True
                    ))
                    body1 = await drain_streaming(r1)
                    self.assertIn("Hello ", body1)
                    self.assertIn("from 10k!", body1)
                    self.assertIn("[DONE]", body1)

                    # 2. OpenAI /v1/responses
                    r2 = await app.responses_api(app.ResponsesRequest(input="hi", stream=True))
                    body2 = await drain_streaming(r2)
                    self.assertIn("response.completed", body2)
                    self.assertIn("Hello from 10k!", body2)

                    # 3. Anthropic /v1/messages
                    r3 = await app.anthropic_messages(app.AnthropicMessagesRequest(
                        messages=[{"role": "user", "content": "hi"}], stream=True
                    ))
                    body3 = await drain_streaming(r3)
                    self.assertIn("message_stop", body3)
                    self.assertIn("Hello ", body3)

                    # 4. Gemini :streamGenerateContent
                    class _FakeReq:
                        headers = {}
                        base_url = "http://127.0.0.1:18610/"
                        async def json(self):
                            return {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}

                    r4 = await app.gemini_generate_content("muse-spark:streamGenerateContent", _FakeReq())
                    body4 = await drain_streaming(r4)
                    self.assertIn("Hello ", body4)
                    self.assertIn("STOP", body4)

                self.assertEqual(srv.total_chat, 4)
                self.assertEqual(app.GEN_LOCK.active_count(), 0)
                self.assertEqual(len(app.ACCOUNT_POOL.busy_accounts), 0)
            finally:
                rust_bridge.close_async_pool()
                await srv.stop()
                rust_bridge._BASE_URL = orig_base
                app.store.accounts = orig_accounts
                app.store._rebuild_account_index()
                noise_client.invalidate_token_cache(None)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
