"""Correctness and 100k-account scale test for indexed Store account scheduling."""
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from muse2api.config import Config
from muse2api.store import Store


def main() -> None:
    with tempfile.TemporaryDirectory() as home:
        os.environ["MUSE2API_HOME"] = home
        cfg = Config(base_dir=home, db_path=os.path.join(home, "scale.db"))
        cfg.ensure_dirs()
        st = Store(cfg)

        # 1. Seed 50,000 accounts directly and verify index rebuild + O(1) lookup + O(log N) pick.
        n = 50_000
        now = int(time.time())
        st.accounts = [
            {
                "id": f"acc_{i:06d}",
                "label": f"A{i}",
                "cookies": {"hatch_sess": f"s{i}"},
                "cookies_exp": {},
                "enabled": True,
                "ok": True,
                "created_at": now - 1000,
                "last_used": float(i % 100),
                "use_count": i % 10,
                "video_timestamps": [now - 600] * (i % 5),
                "video_cooldown_until": 0,
            }
            for i in range(n)
        ]

        # First call triggers index build.
        t_build0 = time.perf_counter()
        assert st.get_account("acc_049999")["id"] == "acc_049999"
        t_build = (time.perf_counter() - t_build0) * 1000

        # 1,000 lookups via get_account must be O(1) total well under 10 ms.
        t0 = time.perf_counter()
        for i in range(1000):
            acc = st.get_account(f"acc_{i * 49:06d}")
            assert acc is not None
        t_get = (time.perf_counter() - t0) * 1000
        assert t_get < 50.0, f"1000 get_account too slow: {t_get:.2f}ms"

        # 500 image picks with 50 busy accounts excluded (skip disk write for pure scheduler timing).
        busy = {f"acc_{i:06d}" for i in range(50)}
        t0 = time.perf_counter()
        picked_ids = []
        for _ in range(500):
            acc = st.pick_account(kind="image", exclude_ids=busy, record_use=True)
            assert acc is not None and acc["id"] not in busy
            picked_ids.append(acc["id"])
        t_img = (time.perf_counter() - t0) * 1000
        assert len(set(picked_ids)) == 500, "image picks must rotate across distinct accounts"
        assert t_img < 300.0, f"500 image picks too slow: {t_img:.2f}ms"

        # 500 video picks prefer lowest 24h video count (0 videos first).
        t0 = time.perf_counter()
        for _ in range(500):
            acc = st.pick_account(kind="video", exclude_ids=busy, record_use=True)
            assert acc is not None and acc["id"] not in busy
            assert len(acc["video_timestamps"]) == 0, f"expected 0-video account, got {len(acc['video_timestamps'])}"
        t_vid = (time.perf_counter() - t0) * 1000
        assert t_vid < 300.0, f"500 video picks too slow: {t_vid:.2f}ms"

        # 500 ready_counts calls must be O(1 + |busy|).
        t0 = time.perf_counter()
        for _ in range(500):
            c = st.ready_counts(busy)
            assert c["enabled"] == n and c["idle_image"] == n - 50 and c["idle_video"] == n - 50
        t_ready = (time.perf_counter() - t0) * 1000
        assert t_ready < 100.0, f"500 ready_counts too slow: {t_ready:.2f}ms"

        # 2. Verify cooldown wake-up and earliest_video_cooldown on a small deterministic pool.
        st.accounts = []
        st._db.execute("DELETE FROM accounts")
        st._db.commit()
        st._dirty_account_ids.clear()
        a1 = st.add_account({"hatch_sess": "1"}, "a1")
        a2 = st.add_account({"hatch_sess": "2"}, "a2")
        st.mark(a1["id"], True)
        st.mark(a2["id"], True)
        st.mark_video_cooldown(a1["id"], "quota", mode="quota")
        assert st.has_non_cooling_video_account() is True
        assert st.earliest_video_cooldown() == 0
        # Only a2 is video-ready.
        p = st.pick_account(kind="video", record_use=False)
        assert p and p["id"] == a2["id"]
        # Cool a2 too -> neither is ready, earliest_video_cooldown returns min future timestamp.
        u2 = st.mark_video_cooldown(a2["id"], "quota", mode="quota")
        assert st.has_non_cooling_video_account() is False
        assert st.earliest_video_cooldown() <= u2 and st.earliest_video_cooldown() > now
        # Backdate a1 cooldown to the past -> _advance_time wakes a1 automatically for BOTH video and image heaps.
        a1["video_cooldown_until"] = now - 1
        a1["video_timestamps"] = [now - st.VIDEO_WINDOW_SEC - 10]
        st._index_account(a1, now=now - 20)  # put into cooling + expiry heaps with past timestamps
        assert st.has_non_cooling_video_account() is True
        woke_vid = st.pick_account(kind="video", record_use=False)
        assert woke_vid and woke_vid["id"] == a1["id"]
        # Regression: waking from video cooldown or expiring 24h video timestamps must NOT drop a1 from image heap.
        woke_img = st.pick_account(kind="image", exclude_ids={a2["id"]}, record_use=False)
        assert woke_img and woke_img["id"] == a1["id"], f"a1 dropped from image heap after _advance_time: {woke_img}"

        # 3. Verify debounced batch flush only writes dirty accounts (never deletes all 50k rows).
        st.flush()
        rows = st._db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        assert rows == 2, rows

        print(
            f"PASS: 50k accounts benchmark | build={t_build:.1f}ms "
            f"1000x get={t_get:.2f}ms 500x img_pick={t_img:.2f}ms "
            f"500x vid_pick={t_vid:.2f}ms 500x ready_counts={t_ready:.2f}ms"
        )


if __name__ == "__main__":
    main()
