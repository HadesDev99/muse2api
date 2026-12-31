"""Account pool and task storage (SQLite WAL incremental persistence with legacy JSON migration)."""
from __future__ import annotations

from collections import deque
import copy
import heapq
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import uuid
import weakref

from muse2api.proxy import public_proxy

log = logging.getLogger("muse2api")
_LOCK = threading.RLock()

# Login session presence check; validity still requires upstream auth (consistent with engine)
# hatch_vml is an optional workspace token and its absence must not block session import
ESSENTIAL_COOKIES = ("hatch_sess",)
ONE_TAP_COOKIE = "__Host-hatch_one_tap"
DEVICE_COOKIE = "hatch_native_auth_device"

# Ephemeral login handshake cookies (only valid within the 10-minute /api/auth/native/* window)
EPHEMERAL_AUTH_COOKIES = frozenset({
    "hatch_native_auth_csrf",
    "hatch_native_auth_state",
    "hatch_native_auth_temp",
    "hatch_native_auth_save_login",
    "hatch_native_auth_provider_sso",
    "hatch_native_auth_provider_disclosure",
    "hatch_native_auth_provider_completion",
    "oauth_csrf_token",
    "hatch_post_login_oauth_url",
})

# One-Tap silent passwordless renewal lead times:
#   - hatch_sess TTL 30d (/api/session only renews 48h hatch_vml, not hatch_sess), renew at <15d left
#   - hatch_native_auth_device TTL 30d, renew at <15d left
#   - __Host-hatch_one_tap TTL 90d, renew at <30d left
SESS_RENEW_THRESHOLD = 15 * 86400
DEVICE_RENEW_THRESHOLD = 15 * 86400
ONETAP_RENEW_THRESHOLD = 30 * 86400


def _is_pos(v) -> bool:
    try:
        return int(v) > 0
    except (TypeError, ValueError):
        return False


def clean_auth_cookies(cookies: dict | None,
                       cookies_exp: dict | None = None) -> tuple[dict, dict]:
    """Strip ephemeral auth handshake cookies and invalid timestamps while preserving active and One-Tap credentials."""
    ck = {k: v for k, v in (cookies or {}).items()
          if v and k not in EPHEMERAL_AUTH_COOKIES}
    ce = {k: int(v) for k, v in (cookies_exp or {}).items()
          if _is_pos(v) and k not in EPHEMERAL_AUTH_COOKIES}
    return ck, ce


def needs_one_tap_renewal(cookies: dict | None,
                          cookies_exp: dict | None = None,
                          now: float | None = None) -> bool:
    """Check whether the account has __Host-hatch_one_tap and has entered the silent renewal window."""
    ck = cookies or {}
    if not ck.get(ONE_TAP_COOKIE):
        return False
    ce = cookies_exp or {}
    now_ts = int(time.time() if now is None else now)
    ot_exp = ce.get(ONE_TAP_COOKIE)
    if _is_pos(ot_exp) and int(ot_exp) <= now_ts:
        return False
    if not ck.get("hatch_sess"):
        return True
    sess_exp = ce.get("hatch_sess")
    if _is_pos(sess_exp) and (int(sess_exp) - now_ts) < SESS_RENEW_THRESHOLD:
        return True
    dev_exp = ce.get(DEVICE_COOKIE)
    if ck.get(DEVICE_COOKIE) and _is_pos(dev_exp) and (int(dev_exp) - now_ts) < DEVICE_RENEW_THRESHOLD:
        return True
    if _is_pos(ot_exp) and (int(ot_exp) - now_ts) < ONETAP_RENEW_THRESHOLD:
        return True
    return False


# hatch_vml lasts ~2d (renewed by /api/session); hatch_sess lasts 30d (renewed by One-Tap).
# Effective account expiry is the earlier of the two so expiring hatch_sess never reports "48h left".
VML_TTL = 2 * 86400


def min_expiry(cookies_exp: dict | None) -> int | None:
    """Earliest expiration among essential cookies (generic fallback)."""
    if not cookies_exp:
        return None
    vals = []
    for name in ESSENTIAL_COOKIES:
        v = cookies_exp.get(name)
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        if v > 0:
            vals.append(v)
    if not vals:
        for v in cookies_exp.values():
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
            if v > 0:
                vals.append(v)
    return min(vals) if vals else None


def account_expiry(cookies_exp: dict | None,
                   base_ts: int | None = None) -> int | None:
    """Effective account expiration timestamp.

    Priority:
      1) Real `expires` from hatch_vml (most accurate);
      2) Estimated as base_ts (import/sync time) + VML_TTL (2 days);
      3) Fallback to earliest essential cookie expiration.
    """
    ce = cookies_exp or {}
    vml = ce.get("hatch_vml")
    sess = ce.get("hatch_sess")
    if _is_pos(vml):
        exp = int(vml)
    elif base_ts:
        exp = int(base_ts) + VML_TTL
    else:
        exp = min_expiry(ce)
    if _is_pos(sess):
        sess_ts = int(sess)
        exp = min(exp, sess_ts) if exp is not None else sess_ts
    return exp


def _read(path: str, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def _write(path: str, obj, compact: bool = False):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if compact:
                json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
            else:
                json.dump(obj, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _sqlite_journal_mode() -> str:
    raw = (os.environ.get("MUSE2API_SQLITE_JOURNAL_MODE") or "DELETE").strip().upper()
    return raw if raw in ("DELETE", "WAL", "TRUNCATE", "PERSIST") else "DELETE"


def _quarantine_corrupt_db(db_path: str) -> str:
    """Move a corrupt SQLite database and any leftover journal files aside before recreating."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    moved = f"{db_path}.corrupt-{stamp}"
    for suffix in ("", "-wal", "-shm", "-journal"):
        src = db_path + suffix
        if os.path.exists(src):
            try:
                os.replace(src, moved + suffix)
            except OSError:
                pass
    return moved


def _open_db(db_path: str) -> tuple[sqlite3.Connection, str]:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    mode = _sqlite_journal_mode()
    conn = sqlite3.connect(db_path, timeout=30.0, check_same_thread=False)
    try:
        # Default DELETE + FULL commits straight into the main .db file with fsync and zero
        # -wal/-shm sidecar files, preventing VirtioFS/Docker bind-mount WAL detachment or crash loss.
        conn.execute(f"PRAGMA journal_mode={mode}")
        if mode == "WAL":
            conn.execute("PRAGMA wal_autocheckpoint=100")
            conn.execute("PRAGMA synchronous=NORMAL")
        else:
            conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS tasks ("
            "id TEXT PRIMARY KEY, "
            "status TEXT NOT NULL, "
            "created_at INTEGER NOT NULL, "
            "updated_at INTEGER NOT NULL, "
            "payload TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS accounts ("
            "id TEXT PRIMARY KEY, "
            "seq INTEGER NOT NULL, "
            "payload TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL)"
        )
        conn.commit()
    except Exception:
        conn.close()
        raise
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    return conn, mode


class Store:
    def __init__(self, cfg):
        self.cfg = cfg
        self._last_task_disk_write = time.monotonic()
        self._last_acc_use_write = time.monotonic()
        self._dirty_account_ids: set[str] = set()
        self._dirty_task_ids: set[str] = set()
        self._db_lock = threading.RLock()
        self._backup_lock = threading.Lock()
        self.tasks: dict[str, dict] = {}
        self._tasks_dict_ref: dict[str, dict] | None = None
        self._tasks_len_snap: int = -1
        self._active_task_counts: dict[str, int] = {"image": 0, "video": 0}
        self._queued_task_counts: dict[str, int] = {"image": 0, "video": 0}
        self._finished_task_count: int = 0
        self._image_key_index: dict[str, str] = {}
        self._task_seq_gen: int = 0
        self._task_dirty_seq: dict[str, int] = {}
        self._task_delete_seq: dict[str, int] = {}
        self._persisted_task_seq: dict[str, int] = {}
        self._account_seq_gen: int = 0
        self._account_dirty_seq: dict[str, int] = {}
        self._persisted_account_seq: dict[str, int] = {}
        self._account_flush_tx_count: int = 0
        self._task_flush_event = threading.Event()
        self._task_flusher_started: bool = False
        self._task_flush_interval: float = 0.2
        self._task_flush_batch_size: int = 64
        self._account_flush_interval: float = 0.5
        self._account_flush_batch_size: int = 2000
        self._task_flush_tx_count: int = 0
        self._db_path = getattr(cfg, "sqlite_path", "") or os.path.join(cfg.data_dir, "muse2api.db")
        self._accounts_backup_path = f"{os.path.splitext(self._db_path)[0]}.accounts.backup.json"
        self._db: sqlite3.Connection | None = None
        self._journal_mode: str = "DELETE"

        # Indexed account pool structures for O(1) lookup and O(log N) selection at 100k+ accounts.
        self._accounts_by_id: dict[str, dict] = {}
        self._account_seq: dict[str, int] = {}
        self._accounts_by_proxy: dict[str, set[str]] = {}
        self._account_proxy_server: dict[str, str] = {}
        self._enabled_ids: set[str] = set()
        self._live_ids: set[str] = set()
        self._healthy_ids: set[str] = set()
        self._unhealthy_ids: set[str] = set()
        self._video_ready_ids: set[str] = set()
        self._video_cooling_until: dict[str, int] = {}
        self._video_cooling_heap: list[tuple[int, str]] = []
        self._quota_reset_at: dict[str, int] = {}
        self._quota_reset_heap: list[tuple[int, str]] = []
        self._quota_expiring_at: dict[str, int] = {}
        self._quota_expiring_heap: list[tuple[int, str]] = []
        self._image_healthy_heap: list[tuple] = []
        self._image_unhealthy_heap: list[tuple] = []
        self._video_ready_heap: list[tuple] = []
        self._video_expiry_heap: list[tuple[int, str]] = []
        self._video_7d_expiry_heap: list[tuple[int, str]] = []
        self._video_fail_decay_at: dict[str, int] = {}
        self._video_fail_decay_heap: list[tuple[int, str]] = []
        self._image_gen: dict[str, int] = {}
        self._video_gen: dict[str, int] = {}
        self._video_ts_deque: dict[str, deque[tuple[int, int]]] = {}
        self._video_7d_deque: dict[str, deque[tuple[int, int]]] = {}
        self._video_24h_sec: dict[str, int] = {}
        self._video_7d_sec: dict[str, int] = {}
        self._accounts_list_ref: list[dict] | None = None
        self._accounts_len_snap: int = -1

        try:
            self._db, self._journal_mode = _open_db(self._db_path)
            meta_keys = {r[0] for r in self._db.execute("SELECT key FROM meta").fetchall()}
            acc_rows = self._db.execute("SELECT payload FROM accounts ORDER BY seq ASC").fetchall()
        except sqlite3.DatabaseError as exc:
            try:
                self._db.close()
            except Exception:
                pass
            moved = _quarantine_corrupt_db(self._db_path)
            log.error("SQLite database corrupt (%s), moved to %s and recovering from backup", exc, moved)
            self._db, self._journal_mode = _open_db(self._db_path)
            meta_keys = set()
            acc_rows = []

        if acc_rows:
            self.accounts = [json.loads(r[0]) for r in acc_rows]
            if "accounts_imported" not in meta_keys:
                with self._db:
                    self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('accounts_imported', '1')")
        else:
            backup_accs = _read(self._accounts_backup_path, None)
            if isinstance(backup_accs, list):
                if backup_accs:
                    log.warning("Restoring %d accounts from %s into SQLite", len(backup_accs), self._accounts_backup_path)
                    self.accounts = backup_accs
                    self._db_replace_all_accounts()
                else:
                    self.accounts = []
            elif "accounts_imported" in meta_keys:
                self.accounts = []
            else:
                self.accounts = _read(cfg.accounts_file, [])
                if self.accounts:
                    self._db_replace_all_accounts()
            with self._db:
                self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('accounts_imported', '1')")

        for a in self.accounts:
            ck, ce = clean_auth_cookies(a.get("cookies"), a.get("cookies_exp"))
            a["cookies"] = ck
            a["cookies_exp"] = ce
            if _is_pos(ce.get("hatch_vml")) or _is_pos(ce.get("hatch_sess")):
                a["expires_at"] = account_expiry(
                    ce, a.get("expiry_anchor") or a.get("created_at"))

        if self.accounts and not os.path.isfile(self._accounts_backup_path):
            self._write_accounts_backup()

        try:
            task_rows = self._db.execute("SELECT id, payload FROM tasks").fetchall()
        except sqlite3.DatabaseError as exc:
            log.error("SQLite tasks table corrupt (%s), rebuilding database while preserving accounts", exc)
            try:
                self._db.close()
            except Exception:
                pass
            _quarantine_corrupt_db(self._db_path)
            self._db, self._journal_mode = _open_db(self._db_path)
            if self.accounts:
                self._db_replace_all_accounts()
            with self._db:
                self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('accounts_imported', '1')")
                self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('tasks_imported', '1')")
            task_rows = []

        if task_rows or "tasks_imported" in meta_keys:
            self.tasks = {r[0]: json.loads(r[1]) for r in task_rows}
            if "tasks_imported" not in meta_keys:
                with self._db_lock, self._db:
                    self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('tasks_imported', '1')")
        else:
            self.tasks = _read(cfg.tasks_file, {})
            if self.tasks:
                self._db_upsert_tasks(self.tasks.values())
            with self._db_lock, self._db:
                self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('tasks_imported', '1')")

        self.seed_video_history_from_tasks()
        self._rebuild_account_index()
        self._rebuild_task_index()
        dropped = self._prune_tasks(force=True)
        if dropped:
            self._db_delete_tasks(dropped)
            if os.path.isfile(self.cfg.tasks_file):
                _write(self.cfg.tasks_file, self.tasks, compact=True)

    # ---------- Indexed Account Pool (O(1) lookup / O(log N) pick) ----------

    def _ensure_index(self) -> None:
        if self._accounts_list_ref is not self.accounts or len(self.accounts) != self._accounts_len_snap:
            self._rebuild_account_index()

    def _sync_small_pool_if_mutated(self, now: float) -> None:
        # In small pools (e.g. unit tests mutating account dicts in-place without store APIs),
        # keep heap keys aligned cheaply without affecting large pools (> 64 accounts).
        if len(self.accounts) > 64:
            return
        for acc in self.accounts:
            aid = acc.get("id")
            if not aid:
                continue
            dq = self._video_ts_deque.get(aid)
            raw_ts = acc.get("video_timestamps") or []
            raw_ev = acc.get("video_events") or []
            ev_sec = sum(
                int(e[1]) for e in raw_ev
                if isinstance(e, (list, tuple)) and len(e) >= 2 and isinstance(e[1], (int, float))
            )
            q = acc.get("quota") if isinstance(acc.get("quota"), dict) else {}
            snap = self._small_pool_snap.get(aid)
            cur = (
                bool(acc.get("enabled", True)),
                bool(acc.get("video_enabled", True)),
                bool(acc.get("cookies")),
                acc.get("ok"),
                str(acc.get("block_reason") or ""),
                float(acc.get("last_used") or 0.0),
                int(acc.get("use_count") or 0),
                int(acc.get("video_cooldown_until") or 0),
                int(acc.get("video_quota_streak") or 0),
                int(acc.get("video_fail_streak") or 0),
                int(acc.get("video_fail_at") or 0),
                int(acc.get("video_cycle_start") or 0),
                bool(acc.get("video_cycle_anchored")),
                int(acc.get("video_cycle_floor_ts") or 0),
                int(acc.get("video_quota_hit_at") or 0),
                len(raw_ts),
                raw_ts[0] if raw_ts else 0,
                raw_ts[-1] if raw_ts else 0,
                len(raw_ev),
                ev_sec,
                bool(q.get("found")),
                q.get("weekly_used_pct"),
                int(q.get("weekly_reset_at") or 0),
                q.get("extra_left"),
                q.get("extra_used_pct"),
            )
            needs_dq = bool(acc.get("enabled", True)) and bool(acc.get("cookies")) and acc.get("ok") is not False
            if snap != cur or (needs_dq and dq is None):
                self._small_pool_snap[aid] = cur
                self._index_account(acc, now=now)

    @staticmethod
    def _is_hard_blocked(acc: dict) -> bool:
        """Return True when an account failed with a confirmed block reason (checkpoint, ban, age verify, disabled VM, waitlist, or expired without One-Tap)."""
        if acc.get("ok") is not False:
            return False
        reason = str(acc.get("block_reason") or "").strip()
        if not reason:
            return False
        if reason == "session_expired" and bool((acc.get("cookies") or {}).get(ONE_TAP_COOKIE)):
            return False
        return True

    @staticmethod
    def _has_extra_tokens(q: dict) -> bool:
        extra = str(q.get("extra_left") or "").strip()
        if not extra:
            return False
        ep = q.get("extra_used_pct")
        if ep is not None:
            try:
                if float(ep) >= 100.0:
                    return False
            except (TypeError, ValueError):
                pass
        if re.match(r"^0+(?:\.0+)?\s*(?:[kmb]\b|%|tokens?\b|credits?\b|$)", extra, re.I):
            return False
        return True

    @classmethod
    def _weekly_quota_rank(cls, acc: dict, now: float) -> tuple[int, int, int, int]:
        """Return (eff_pct, reset_at, tier, exp_bucket) for weekly-aware scheduling.

        tier: 0 (<90% safe), 1 (90..97% near-full), 2 (>=98% exhausted last-resort).
        exp_bucket: 0 if weekly reset is within 36h (drain before expiring), else 1.
        Accounts with no cached quota stay neutral (eff_pct=50, tier=0, exp_bucket=1).
        """
        q = acc.get("quota")
        if not isinstance(q, dict) or not q.get("found"):
            return (50, 0, 0, 1)
        reset_at = int(q.get("weekly_reset_at") or 0)
        if reset_at > 0 and reset_at <= now:
            return (0, 0, 0, 1)
        pct_raw = q.get("weekly_used_pct")
        if pct_raw is None:
            eff_pct = 50
        else:
            try:
                eff_pct = max(0, min(100, int(round(float(pct_raw)))))
            except (TypeError, ValueError):
                eff_pct = 50
        if eff_pct >= cls.WEEKLY_QUOTA_HARD_PCT:
            tier = 1 if cls._has_extra_tokens(q) else 2
        elif eff_pct >= cls.WEEKLY_QUOTA_SOFT_PCT:
            tier = 1
        else:
            tier = 0
        expiring_soon = (tier == 0 and reset_at > now and (reset_at - now) <= cls.WEEKLY_EXPIRING_SOON_SEC)
        return (eff_pct, reset_at, tier, 0 if expiring_soon else 1)

    @classmethod
    def _image_heap_key(cls, acc: dict, seq: int, gen: int, now: float) -> tuple:
        eff_pct, _reset_at, tier, exp_bucket = cls._weekly_quota_rank(acc, now)
        band = 0 if (tier == 0 and exp_bucket == 0) else (eff_pct // 10)
        return (
            tier,
            exp_bucket,
            band,
            float(acc.get("last_used") or 0.0),
            int(acc.get("use_count") or 0),
            seq,
            gen,
            acc["id"],
        )

    @classmethod
    def _effective_video_fail_streak(cls, acc: dict, now: float) -> int:
        streak = int(acc.get("video_fail_streak") or 0)
        if streak <= 0:
            return 0
        fail_at = int(acc.get("video_fail_at") or 0)
        if fail_at <= 0 or (now - fail_at) >= cls.VIDEO_FAIL_DECAY_SEC:
            return 0
        return min(streak, 10)

    @classmethod
    def _video_heap_key(cls, acc: dict, v24_cnt: int, v24_sec: int, v7d_sec: int, seq: int, gen: int, now: float) -> tuple:
        """Rank video accounts by health/streak first, then weekly-cycle and 24h video seconds.

        Accounts that fail a video turn without hitting cooldown get a short decaying fail_streak
        so a broken 0-second account cannot sit at the front of the queue indefinitely.
        Completely decoupled from Image/Chat weekly token quota percentage so Image/Chat
        limits never cross-block or penalize Video selection (and vice versa).
        """
        q_streak = cls._effective_video_quota_streak(acc, now)
        fail_streak = cls._effective_video_fail_streak(acc, now)
        high_24h = 1 if v24_cnt >= cls.VIDEO_24H_EXPIRING_CAP else 0
        return (
            q_streak,
            fail_streak,
            high_24h,
            v7d_sec,
            v24_sec,
            float(acc.get("last_used") or 0.0),
            int(acc.get("use_count") or 0),
            seq,
            gen,
            acc["id"],
        )

    def _rebuild_account_index(self) -> None:
        now = time.time()
        self._accounts_by_id = {}
        self._account_seq = {}
        self._accounts_by_proxy = {}
        self._account_proxy_server = {}
        self._enabled_ids = set()
        self._live_ids = set()
        self._healthy_ids = set()
        self._unhealthy_ids = set()
        self._video_ready_ids = set()
        self._video_cooling_until = {}
        self._video_cooling_heap = []
        self._quota_reset_at = {}
        self._quota_reset_heap = []
        self._quota_expiring_at = {}
        self._quota_expiring_heap = []
        self._image_healthy_heap = []
        self._image_unhealthy_heap = []
        self._video_ready_heap = []
        self._video_expiry_heap = []
        self._video_7d_expiry_at = {}
        self._video_7d_expiry_heap = []
        self._video_fail_decay_at = {}
        self._video_fail_decay_heap = []
        self._image_gen = {}
        self._video_gen = {}
        self._video_ts_deque = {}
        self._video_7d_deque = {}
        self._video_24h_sec = {}
        self._video_7d_sec = {}
        self._small_pool_snap: dict[str, tuple] = {}
        for idx, acc in enumerate(self.accounts):
            aid = acc.get("id")
            if not aid:
                continue
            self._accounts_by_id[aid] = acc
            self._account_seq[aid] = idx
            self._index_account(acc, now=now)
        self._accounts_list_ref = self.accounts
        self._accounts_len_snap = len(self.accounts)
        if self._dirty_account_ids:
            self._dirty_account_ids.intersection_update(self._accounts_by_id)
        if self._account_dirty_seq:
            for stale_aid in [k for k in self._account_dirty_seq if k not in self._accounts_by_id]:
                self._account_dirty_seq.pop(stale_aid, None)

    def _index_account(self, acc: dict, now: float | None = None) -> None:
        aid = acc.get("id")
        if not aid:
            return
        cur = time.time() if now is None else now
        cur_int = int(cur)
        img_gen = self._image_gen.get(aid, 0) + 1
        self._image_gen[aid] = img_gen
        vid_gen = self._video_gen.get(aid, 0) + 1
        self._video_gen[aid] = vid_gen

        self._enabled_ids.discard(aid)
        self._live_ids.discard(aid)
        self._healthy_ids.discard(aid)
        self._unhealthy_ids.discard(aid)
        self._video_ready_ids.discard(aid)
        self._video_cooling_until.pop(aid, None)
        self._quota_reset_at.pop(aid, None)
        self._quota_expiring_at.pop(aid, None)
        self._video_7d_expiry_at.pop(aid, None)
        self._video_fail_decay_at.pop(aid, None)

        if acc.get("enabled", True):
            self._enabled_ids.add(aid)

        pr = acc.get("proxy")
        new_srv = str(pr.get("server") or "").strip() if isinstance(pr, dict) else ""
        old_srv = self._account_proxy_server.get(aid, "")
        if old_srv != new_srv:
            if old_srv:
                bucket = self._accounts_by_proxy.get(old_srv)
                if bucket is not None:
                    bucket.discard(aid)
                    if not bucket:
                        self._accounts_by_proxy.pop(old_srv, None)
            if new_srv:
                self._accounts_by_proxy.setdefault(new_srv, set()).add(aid)
                self._account_proxy_server[aid] = new_srv
            else:
                self._account_proxy_server.pop(aid, None)

        if not (acc.get("enabled", True) and acc.get("cookies")) or self._is_hard_blocked(acc):
            self._video_ts_deque.pop(aid, None)
            self._video_7d_deque.pop(aid, None)
            self._video_24h_sec.pop(aid, None)
            self._video_7d_sec.pop(aid, None)
            return

        self._live_ids.add(aid)
        seq = self._account_seq.get(aid, 0)

        q = acc.get("quota")
        token_reset_at = int(q.get("weekly_reset_at") or 0) if isinstance(q, dict) and q.get("found") else 0
        if token_reset_at > cur_int:
            self._quota_reset_at[aid] = token_reset_at
            heapq.heappush(self._quota_reset_heap, (token_reset_at, aid))
            exp_at = token_reset_at - self.WEEKLY_EXPIRING_SOON_SEC
            if exp_at > cur_int:
                self._quota_expiring_at[aid] = exp_at
                heapq.heappush(self._quota_expiring_heap, (exp_at, aid))

        if acc.get("ok") is False:
            self._unhealthy_ids.add(aid)
            heapq.heappush(self._image_unhealthy_heap, self._image_heap_key(acc, seq, img_gen, cur))
            self._video_ts_deque.pop(aid, None)
            self._video_7d_deque.pop(aid, None)
            self._video_24h_sec.pop(aid, None)
            self._video_7d_sec.pop(aid, None)
            return

        self._healthy_ids.add(aid)
        heapq.heappush(self._image_healthy_heap, self._image_heap_key(acc, seq, img_gen, cur))

        events_7d = self._prune_video_events_7d(acc, cur)
        vts_7d = [t for t, _ in events_7d]
        if len(vts_7d) != len(acc.get("video_timestamps") or []):
            acc["video_timestamps"] = vts_7d
        if events_7d or acc.get("video_events"):
            ev_list = [[t, d] for t, d in events_7d]
            if ev_list != acc.get("video_events"):
                acc["video_events"] = ev_list
        cycle_start, cycle_end = self._video_cycle_bounds(acc, cur, events_7d)
        events_cycle = self._filter_cycle_events(events_7d, cycle_start)
        cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
        dq7 = deque(events_cycle)
        dq24 = deque((t, d) for t, d in events_7d if t > cutoff_24h)
        sec7 = sum(d for _, d in dq7)
        sec24 = sum(d for _, d in dq24)
        self._video_7d_deque[aid] = dq7
        self._video_ts_deque[aid] = dq24
        self._video_7d_sec[aid] = sec7
        self._video_24h_sec[aid] = sec24
        if dq24:
            heapq.heappush(self._video_expiry_heap, (dq24[0][0] + self.VIDEO_WINDOW_SEC, aid))
        if cycle_end > cur_int:
            self._video_7d_expiry_at[aid] = cycle_end
            heapq.heappush(self._video_7d_expiry_heap, (cycle_end, aid))

        if not acc.get("video_enabled", True):
            return

        cool_until = int(acc.get("video_cooldown_until") or 0)
        if cool_until > cur:
            self._video_cooling_until[aid] = cool_until
            heapq.heappush(self._video_cooling_heap, (cool_until, aid))
        else:
            if self._effective_video_fail_streak(acc, cur) > 0:
                decay_at = int(acc.get("video_fail_at") or 0) + self.VIDEO_FAIL_DECAY_SEC
                if decay_at > cur_int:
                    self._video_fail_decay_at[aid] = decay_at
                    heapq.heappush(self._video_fail_decay_heap, (decay_at, aid))
            self._video_ready_ids.add(aid)
            heapq.heappush(
                self._video_ready_heap,
                self._video_heap_key(acc, len(dq24), sec24, sec7, seq, vid_gen, cur),
            )

    def _sync_video_deques(
        self, aid: str, acc: dict, cur_int: int,
    ) -> tuple[deque[tuple[int, int]], deque[tuple[int, int]], int, int, int]:
        """Keep O(1) weekly-cycle and 24h video deques and running second totals aligned."""
        cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
        dq7 = self._video_7d_deque.get(aid)
        dq24 = self._video_ts_deque.get(aid)
        if dq7 is None or dq24 is None:
            events_7d = self._prune_video_events_7d(acc, cur_int)
            acc["video_timestamps"] = [t for t, _ in events_7d]
            if events_7d or acc.get("video_events"):
                acc["video_events"] = [[t, d] for t, d in events_7d]
            cycle_start, cycle_end = self._video_cycle_bounds(acc, cur_int, events_7d)
            dq7 = deque(self._filter_cycle_events(events_7d, cycle_start))
            dq24 = deque((t, d) for t, d in events_7d if t > cutoff_24h)
            sec7 = sum(d for _, d in dq7)
            sec24 = sum(d for _, d in dq24)
            self._video_7d_deque[aid] = dq7
            self._video_ts_deque[aid] = dq24
            self._video_7d_sec[aid] = sec7
            self._video_24h_sec[aid] = sec24
            return dq7, dq24, sec7, sec24, cycle_end
        cycle_start, cycle_end = self._video_cycle_bounds(acc, cur_int)
        sec7 = self._video_7d_sec.get(aid)
        if sec7 is None:
            sec7 = sum(d for _, d in dq7)
        while dq7 and dq7[0][0] < cycle_start:
            _, d = dq7.popleft()
            sec7 = max(0, sec7 - d)
        self._video_7d_sec[aid] = sec7
        sec24 = self._video_24h_sec.get(aid)
        if sec24 is None:
            sec24 = sum(d for _, d in dq24)
        while dq24 and dq24[0][0] <= cutoff_24h:
            _, d = dq24.popleft()
            sec24 = max(0, sec24 - d)
        self._video_24h_sec[aid] = sec24
        return dq7, dq24, sec7, sec24, cycle_end

    def _advance_time(self, now: float) -> None:
        cur_int = int(now)
        # Re-index accounts whose weekly token quota reset time just passed (back to 0% fresh).
        while self._quota_reset_heap and self._quota_reset_heap[0][0] <= cur_int:
            reset_at, aid = heapq.heappop(self._quota_reset_heap)
            if self._quota_reset_at.get(aid) != reset_at:
                continue
            self._quota_reset_at.pop(aid, None)
            acc = self._accounts_by_id.get(aid)
            if acc is not None:
                self._index_account(acc, now=now)

        # Promote accounts entering the 36h expiring-soon drain window for image/chat.
        while self._quota_expiring_heap and self._quota_expiring_heap[0][0] <= cur_int:
            exp_at, aid = heapq.heappop(self._quota_expiring_heap)
            if self._quota_expiring_at.get(aid) != exp_at:
                continue
            self._quota_expiring_at.pop(aid, None)
            acc = self._accounts_by_id.get(aid)
            if acc is not None:
                self._index_account(acc, now=now)

        # Wake accounts whose video cooldown has expired.
        while self._video_cooling_heap and self._video_cooling_heap[0][0] <= now:
            cool_until, aid = heapq.heappop(self._video_cooling_heap)
            if self._video_cooling_until.get(aid) != cool_until:
                continue
            acc = self._accounts_by_id.get(aid)
            if not acc:
                self._video_cooling_until.pop(aid, None)
                continue
            actual_until = int(acc.get("video_cooldown_until") or 0)
            if actual_until > now:
                self._video_cooling_until[aid] = actual_until
                heapq.heappush(self._video_cooling_heap, (actual_until, aid))
                continue
            self._video_cooling_until.pop(aid, None)
            if aid in self._healthy_ids and acc.get("video_enabled", True):
                dq7, dq24, sec7, sec24, cycle_end = self._sync_video_deques(aid, acc, cur_int)
                if dq24:
                    heapq.heappush(self._video_expiry_heap, (dq24[0][0] + self.VIDEO_WINDOW_SEC, aid))
                if cycle_end > cur_int:
                    self._video_7d_expiry_at[aid] = cycle_end
                    heapq.heappush(self._video_7d_expiry_heap, (cycle_end, aid))
                vid_gen = self._video_gen.get(aid, 0) + 1
                self._video_gen[aid] = vid_gen
                self._video_ready_ids.add(aid)
                seq = self._account_seq.get(aid, 0)
                heapq.heappush(
                    self._video_ready_heap,
                    self._video_heap_key(acc, len(dq24), sec24, sec7, seq, vid_gen, now),
                )

        # Expire old 24h video events in amortized O(log N).
        cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
        while self._video_expiry_heap and self._video_expiry_heap[0][0] <= cur_int:
            _, aid = heapq.heappop(self._video_expiry_heap)
            dq24 = self._video_ts_deque.get(aid)
            if not dq24:
                continue
            changed = False
            sec24 = self._video_24h_sec.get(aid)
            if sec24 is None:
                sec24 = sum(d for _, d in dq24)
            while dq24 and dq24[0][0] <= cutoff_24h:
                _, d = dq24.popleft()
                sec24 = max(0, sec24 - d)
                changed = True
            self._video_24h_sec[aid] = sec24
            if dq24:
                heapq.heappush(self._video_expiry_heap, (dq24[0][0] + self.VIDEO_WINDOW_SEC, aid))
            if changed and aid in self._video_ready_ids:
                acc = self._accounts_by_id.get(aid)
                if acc is not None:
                    sec7 = self._video_7d_sec.get(aid)
                    if sec7 is None:
                        ev_c, _, _ = self._video_cycle_events(acc, cur_int)
                        sec7 = sum(d for _, d in ev_c)
                        self._video_7d_sec[aid] = sec7
                    vid_gen = self._video_gen.get(aid, 0) + 1
                    self._video_gen[aid] = vid_gen
                    seq = self._account_seq.get(aid, 0)
                    heapq.heappush(
                        self._video_ready_heap,
                        self._video_heap_key(acc, len(dq24), sec24, sec7, seq, vid_gen, now),
                    )

        # Expire finished 7-day video cycles and re-index accounts back to 0s fresh.
        while self._video_7d_expiry_heap and self._video_7d_expiry_heap[0][0] <= cur_int:
            exp_ts, aid = heapq.heappop(self._video_7d_expiry_heap)
            if self._video_7d_expiry_at.get(aid) != exp_ts:
                continue
            self._video_7d_expiry_at.pop(aid, None)
            acc = self._accounts_by_id.get(aid)
            if acc is not None:
                self._index_account(acc, now=now)

        # Expire transient video failure demotions so recovered accounts rejoin the healthy tier.
        while self._video_fail_decay_heap and self._video_fail_decay_heap[0][0] <= cur_int:
            decay_ts, aid = heapq.heappop(self._video_fail_decay_heap)
            if self._video_fail_decay_at.get(aid) != decay_ts:
                continue
            self._video_fail_decay_at.pop(aid, None)
            acc = self._accounts_by_id.get(aid)
            if acc is not None:
                self._index_account(acc, now=now)

    def _compact_heaps_if_needed(self) -> None:
        limit = max(256, len(self.accounts) * 4)
        if (len(self._image_healthy_heap) > limit
                or len(self._image_unhealthy_heap) > limit
                or len(self._video_ready_heap) > limit
                or len(self._quota_reset_heap) > limit
                or len(self._quota_expiring_heap) > limit
                or len(self._video_expiry_heap) > limit
                or len(self._video_7d_expiry_heap) > limit
                or len(self._video_fail_decay_heap) > limit):
            self._rebuild_account_index()

    def _is_entry_live(self, aid: str, acc: dict, expected_gen: int, *, need_healthy: bool | None, need_video_ready: bool, now: float) -> bool:
        gen_map = self._video_gen if need_video_ready else self._image_gen
        if gen_map.get(aid) != expected_gen:
            return False
        if not (acc.get("enabled", True) and acc.get("cookies")) or self._is_hard_blocked(acc):
            self._index_account(acc, now=now)
            return False
        is_bad = (acc.get("ok") is False)
        if need_healthy is True and is_bad:
            self._index_account(acc, now=now)
            return False
        if need_healthy is False and not is_bad:
            self._index_account(acc, now=now)
            return False
        if need_video_ready and (acc.get("video_cooldown_until") or 0) > now:
            self._index_account(acc, now=now)
            return False
        return True

    def _pop_best_image(self, heap: list[tuple], blocked: set[str], now: float, *, need_healthy: bool) -> dict | None:
        skipped: list[tuple] = []
        chosen: dict | None = None
        try:
            while heap:
                entry = heapq.heappop(heap)
                seq, gen, aid = entry[-3], entry[-2], entry[-1]
                acc = self._accounts_by_id.get(aid)
                if acc is None or not self._is_entry_live(aid, acc, gen, need_healthy=need_healthy, need_video_ready=False, now=now):
                    continue
                cur_key = self._image_heap_key(acc, seq, gen, now)
                if cur_key != entry:
                    new_gen = self._image_gen.get(aid, 0) + 1
                    self._image_gen[aid] = new_gen
                    heapq.heappush(heap, self._image_heap_key(acc, seq, new_gen, now))
                    continue
                if aid in blocked:
                    skipped.append(entry)
                    continue
                chosen = acc
                skipped.append(entry)
                break
        finally:
            for item in skipped:
                heapq.heappush(heap, item)
        return chosen

    def _pop_best_video(self, blocked: set[str], now: float) -> dict | None:
        cur_int = int(now)
        skipped: list[tuple] = []
        chosen: dict | None = None
        heap = self._video_ready_heap
        try:
            while heap:
                entry = heapq.heappop(heap)
                seq, gen, aid = entry[-3], entry[-2], entry[-1]
                acc = self._accounts_by_id.get(aid)
                if acc is None or not self._is_entry_live(aid, acc, gen, need_healthy=True, need_video_ready=True, now=now):
                    continue
                _dq7, dq24, sec7, sec24, _cycle_end = self._sync_video_deques(aid, acc, cur_int)
                cur_key = self._video_heap_key(acc, len(dq24), sec24, sec7, seq, gen, now)
                if cur_key != entry:
                    new_gen = self._video_gen.get(aid, 0) + 1
                    self._video_gen[aid] = new_gen
                    heapq.heappush(
                        heap,
                        self._video_heap_key(acc, len(dq24), sec24, sec7, seq, new_gen, now),
                    )
                    continue
                if aid in blocked:
                    skipped.append(entry)
                    continue
                chosen = acc
                skipped.append(entry)
                break
        finally:
            for item in skipped:
                heapq.heappush(heap, item)
        return chosen

    def has_live_account(self, exclude_ids: set[str] | None = None) -> bool:
        with _LOCK:
            self._ensure_index()
            if not self._live_ids:
                return False
            if not exclude_ids:
                return True
            if len(self._live_ids) > len(exclude_ids):
                return True
            return any(aid not in exclude_ids for aid in self._live_ids)

    def has_healthy_account(self, exclude_ids: set[str] | None = None) -> bool:
        with _LOCK:
            self._ensure_index()
            self._sync_small_pool_if_mutated(time.time())
            if not self._healthy_ids:
                return False
            if not exclude_ids:
                return True
            if len(self._healthy_ids) > len(exclude_ids):
                return True
            return any(aid not in exclude_ids for aid in self._healthy_ids)

    def ready_counts(self, busy_ids: set[str] | None = None) -> dict[str, int]:
        """O(1 + |busy|) pool counts for /readyz and hedge checks without copying accounts."""
        with _LOCK:
            self._ensure_index()
            now = time.time()
            self._sync_small_pool_if_mutated(now)
            self._advance_time(now)
            busy = busy_ids or set()
            enabled_total = len(self._enabled_ids)
            if not busy:
                idle_image = len(self._healthy_ids)
                idle_video = len(self._video_ready_ids)
            else:
                busy_healthy = sum(1 for aid in busy if aid in self._healthy_ids)
                busy_video = sum(1 for aid in busy if aid in self._video_ready_ids)
                idle_image = max(0, len(self._healthy_ids) - busy_healthy)
                idle_video = max(0, len(self._video_ready_ids) - busy_video)
            return {
                "enabled": enabled_total,
                "live": len(self._live_ids),
                "idle_image": idle_image,
                "idle_video": idle_video,
            }

    def account_ids_for_proxies(self, servers: set[str]) -> set[str]:
        """O(matched accounts) reverse lookup from proxy server URL to bound account IDs."""
        if not servers:
            return set()
        with _LOCK:
            self._ensure_index()
            out: set[str] = set()
            for srv in servers:
                bucket = self._accounts_by_proxy.get(srv)
                if bucket:
                    out.update(bucket)
            return out

    def _db_upsert_account(self, acc: dict, seq: int | None = None):
        if seq is None:
            seq = self._account_seq.get(acc.get("id", ""))
            if seq is None:
                seq = len(self.accounts)
        payload = json.dumps(acc, ensure_ascii=False, separators=(",", ":"))
        with self._db_lock, self._db:
            self._db.execute(
                "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                (acc["id"], seq, payload),
            )

    def _db_upsert_accounts_batch(self, acc_ids: set[str]):
        rows = []
        for aid in acc_ids:
            acc = self._accounts_by_id.get(aid)
            if acc is None:
                continue
            seq = self._account_seq.get(aid, 0)
            rows.append((aid, seq, json.dumps(acc, ensure_ascii=False, separators=(",", ":"))))
        if not rows:
            return
        with self._db_lock, self._db:
            self._db.executemany(
                "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                rows,
            )

    def _db_replace_all_accounts(self):
        with self._db_lock, self._db:
            self._db.execute("DELETE FROM accounts")
            rows = [
                (a["id"], idx, json.dumps(a, ensure_ascii=False, separators=(",", ":")))
                for idx, a in enumerate(self.accounts)
            ]
            self._db.executemany("INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?)", rows)

    def _db_upsert_task(self, t: dict):
        payload = json.dumps(t, ensure_ascii=False, separators=(",", ":"))
        with self._db_lock, self._db:
            self._db.execute(
                "INSERT INTO tasks (id, status, created_at, updated_at, payload) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at, payload=excluded.payload",
                (t["id"], str(t.get("status") or ""), int(t.get("created_at") or 0), int(t.get("updated_at") or 0), payload),
            )

    def _db_upsert_tasks(self, tasks_iter):
        rows = [
            (
                t["id"],
                str(t.get("status") or ""),
                int(t.get("created_at") or 0),
                int(t.get("updated_at") or 0),
                json.dumps(t, ensure_ascii=False, separators=(",", ":")),
            )
            for t in tasks_iter
            if isinstance(t, dict) and t.get("id")
        ]
        if not rows:
            return
        with self._db_lock, self._db:
            self._db.executemany(
                "INSERT INTO tasks (id, status, created_at, updated_at, payload) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at, payload=excluded.payload",
                rows,
            )

    def _db_delete_tasks(self, tids: list[str]):
        if not tids:
            return
        with self._db_lock, self._db:
            self._db.executemany("DELETE FROM tasks WHERE id = ?", [(tid,) for tid in tids])

    def _snapshot_backup_json_locked(self) -> str | None:
        # shortcut: skip JSON mirror above 5000 accounts to avoid O(N) write amplification, upgrade to incremental backup if pool exceeds 5k
        if len(self.accounts) > 5000:
            return None
        return json.dumps(self.accounts, ensure_ascii=False, separators=(",", ":"))

    def _write_accounts_backup_raw(self, raw_json: str | None) -> None:
        if raw_json is None:
            return
        with self._backup_lock:
            d = os.path.dirname(self._accounts_backup_path)
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=d)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(raw_json)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, self._accounts_backup_path)
            except Exception as exc:  # noqa: BLE001
                log.warning("Failed to write accounts backup %s: %s", self._accounts_backup_path, exc)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    def _write_accounts_backup(self):
        with _LOCK:
            raw = self._snapshot_backup_json_locked()
        self._write_accounts_backup_raw(raw)

    def snapshot_accounts(self) -> list[dict]:
        """Flush pending account updates and return a deep copy for backup export."""
        self._flush_pending_accounts_once()
        with _LOCK:
            return copy.deepcopy(self.accounts)

    def replace_all_accounts(self, accounts: list[dict]) -> int:
        """Atomically replace all accounts in memory, SQLite, and the JSON mirror."""
        cleaned: list[dict] = []
        for raw_acc in accounts:
            acc = copy.deepcopy(raw_acc)
            ck, ce = clean_auth_cookies(acc.get("cookies"), acc.get("cookies_exp"))
            acc["cookies"] = ck
            acc["cookies_exp"] = ce
            if _is_pos(ce.get("hatch_vml")) or _is_pos(ce.get("hatch_sess")):
                acc["expires_at"] = account_expiry(
                    ce, acc.get("expiry_anchor") or acc.get("created_at")
                )
            cleaned.append(acc)

        with _LOCK, self._db_lock:
            old_ids = {a.get("id") for a in self.accounts if a.get("id")}
            new_ids = {a.get("id") for a in cleaned if a.get("id")}
            self._account_seq_gen += 1
            seq = self._account_seq_gen
            self._dirty_account_ids.clear()
            self._account_dirty_seq.clear()
            for aid in old_ids | new_ids:
                self._persisted_account_seq[aid] = seq
            self.accounts = cleaned
            self._db_replace_all_accounts()
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('accounts_imported', '1')"
                )
            self._rebuild_account_index()
            self._accounts_len_snap = len(self.accounts)
            self._last_acc_use_write = time.monotonic()
            backup_raw = self._snapshot_backup_json_locked()

        if backup_raw is not None:
            self._write_accounts_backup_raw(backup_raw)
        elif os.path.isfile(self._accounts_backup_path):
            with self._backup_lock:
                try:
                    os.unlink(self._accounts_backup_path)
                except OSError:
                    pass
        return len(cleaned)

    def _mark_account_dirty_locked(self, aid: str) -> int:
        self._account_seq_gen += 1
        seq = self._account_seq_gen
        self._account_dirty_seq[aid] = seq
        self._dirty_account_ids.add(aid)
        self._ensure_task_flusher()
        if len(self._account_dirty_seq) >= self._account_flush_batch_size:
            self._task_flush_event.set()
        return seq

    def _flush_pending_accounts_once(self) -> int:
        with _LOCK:
            self._ensure_index()
            if not self._dirty_account_ids:
                self._account_dirty_seq.clear()
                return 0
            for stale_aid in [k for k in self._account_dirty_seq if k not in self._dirty_account_ids]:
                self._account_dirty_seq.pop(stale_aid, None)
            # Include any legacy _dirty_account_ids added without a sequence number.
            for aid in list(self._dirty_account_ids):
                if aid not in self._account_dirty_seq:
                    self._account_seq_gen += 1
                    self._account_dirty_seq[aid] = self._account_seq_gen
            upsert_items: list[tuple[str, int, int, str]] = []
            for aid, seq in list(self._account_dirty_seq.items()):
                acc = self._accounts_by_id.get(aid)
                if acc is None:
                    self._account_dirty_seq.pop(aid, None)
                    self._dirty_account_ids.discard(aid)
                    continue
                acc_seq = self._account_seq.get(aid, 0)
                upsert_items.append((
                    aid,
                    seq,
                    acc_seq,
                    json.dumps(acc, ensure_ascii=False, separators=(",", ":")),
                ))
            seq_horizon = self._account_seq_gen

        if not upsert_items:
            return 0

        committed = 0
        with self._db_lock:
            if self._db is None:
                return 0
            sql_upserts: list[tuple[str, int, str]] = []
            applied: list[tuple[str, int]] = []
            for aid, seq, acc_seq, payload in upsert_items:
                if seq > self._persisted_account_seq.get(aid, 0):
                    sql_upserts.append((aid, acc_seq, payload))
                    applied.append((aid, seq))
            if sql_upserts:
                with self._db:
                    self._db.executemany(
                        "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                        sql_upserts,
                    )
                for aid, seq in applied:
                    self._persisted_account_seq[aid] = seq
                self._account_flush_tx_count += 1
                committed = len(applied)
                if len(self._persisted_account_seq) > 120000:
                    cutoff = seq_horizon - 20000
                    self._persisted_account_seq = {
                        k: v for k, v in self._persisted_account_seq.items() if v >= cutoff
                    }

        with _LOCK:
            for aid, seq, *_ in upsert_items:
                if self._account_dirty_seq.get(aid, 0) <= seq:
                    self._account_dirty_seq.pop(aid, None)
                    self._dirty_account_ids.discard(aid)
            self._last_acc_use_write = time.monotonic()
        return committed

    def flush(self, checkpoint: bool = False):
        """Force-flush any debounced account or task metadata changes to SQLite."""
        self._flush_pending_tasks_once()
        self._flush_pending_accounts_once()
        if checkpoint:
            self._write_accounts_backup()
            if getattr(self, "_journal_mode", "") == "WAL":
                try:
                    with self._db_lock:
                        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass

    def _save_accounts(self, debounced: bool = False, account: dict | None = None):
        if debounced and account is not None and account.get("id"):
            self._mark_account_dirty_locked(account["id"])
            return
        now_mono = time.monotonic()
        if account is not None and account.get("id"):
            self._dirty_account_ids.add(account["id"])
        if debounced and (now_mono - self._last_acc_use_write) < 3.0:
            return
        if self._dirty_account_ids:
            self._db_upsert_accounts_batch(self._dirty_account_ids)
            self._dirty_account_ids.clear()
        elif account is None:
            self._db_replace_all_accounts()
        self._last_acc_use_write = now_mono

    # ---------- Accounts ----------
    def add_account(self, cookies: dict, label: str = "",
                    cookies_exp: dict | None = None) -> dict:
        with _LOCK:
            self._ensure_index()
            aid = uuid.uuid4().hex[:12]
            ck, exp = clean_auth_cookies(cookies, cookies_exp)
            now = int(time.time())
            acc = {"id": aid, "label": label or aid, "cookies": ck,
                   "cookies_exp": exp, "expires_at": account_expiry(exp, now),
                   "expiry_anchor": None,
                   "enabled": True, "created_at": now,
                   "last_used": None, "last_keepalive": None, "use_count": 0,
                   "ok": None, "block_reason": "", "note": "", "synced_at": None}
            seq = len(self.accounts)
            self.accounts.append(acc)
            self._accounts_by_id[aid] = acc
            self._account_seq[aid] = seq
            self._accounts_len_snap = len(self.accounts)
            self._index_account(acc, now=now)
            self._account_seq_gen += 1
            dirty_seq = self._account_seq_gen
            self._account_dirty_seq.pop(aid, None)
            self._dirty_account_ids.discard(aid)
            payload = json.dumps(acc, ensure_ascii=False, separators=(",", ":"))
        with self._db_lock, self._db:
            self._db.execute(
                "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                (aid, seq, payload),
            )
            self._persisted_account_seq[aid] = dirty_seq
        self._write_accounts_backup()
        return acc

    @staticmethod
    def public_account(account: dict) -> dict:
        item = {
            k: v for k, v in account.items()
            if k not in (
                "cookies",
                "proxy",
                "credentials",
                "video_events",
                "video_cycle_start",
                "video_cycle_anchored",
                "video_cycle_floor_ts",
                "video_quota_hit_at",
            )
        }
        creds = account.get("credentials")
        has_creds = (
            isinstance(creds, dict)
            and bool(str(creds.get("email") or "").strip())
            and (
                bool(creds.get("password"))
                or bool(str(creds.get("otp_url") or "").strip())
                or bool(creds.get("email_otp"))
            )
        )
        item["has_credentials"] = has_creds
        item["has_2fa"] = bool(isinstance(creds, dict) and str(creds.get("totp_secret") or "").strip())
        item["cred_email"] = str(creds.get("email") or "").strip() if has_creds else None
        item["proxy"] = public_proxy(account.get("proxy"))
        item["cookie_count"] = len(account.get("cookies", {}))
        return item

    def list_accounts(self, limit: int | None = None, offset: int = 0) -> list[dict]:
        with _LOCK:
            start = max(0, int(offset or 0))
            if limit is not None:
                lim = max(0, int(limit))
                accs = self.accounts[start:start + lim]
            elif start:
                accs = self.accounts[start:]
            else:
                accs = list(self.accounts)
        now = int(time.time())
        out = []
        for a in accs:
            item = self.public_account(a)
            ck = a.get("cookies") or {}
            ce = a.get("cookies_exp") or {}
            if _is_pos(ce.get("hatch_vml")) or _is_pos(ce.get("hatch_sess")):
                item["expires_at"] = account_expiry(
                    ce, a.get("expiry_anchor") or a.get("created_at"))
            item["vml_expires_at"] = int(ce["hatch_vml"]) if _is_pos(ce.get("hatch_vml")) else None
            item["sess_expires_at"] = int(ce["hatch_sess"]) if _is_pos(ce.get("hatch_sess")) else None
            item["onetap_expires_at"] = int(ce[ONE_TAP_COOKIE]) if _is_pos(ce.get(ONE_TAP_COOKIE)) else None
            item["device_expires_at"] = int(ce[DEVICE_COOKIE]) if _is_pos(ce.get(DEVICE_COOKIE)) else None
            item["one_tap_ready"] = bool(ck.get(ONE_TAP_COOKIE)) and (
                not _is_pos(ce.get(ONE_TAP_COOKIE)) or int(ce[ONE_TAP_COOKIE]) > now
            )
            item["one_tap_due"] = needs_one_tap_renewal(ck, ce, now)
            item["cookie_count"] = len(ck)
            item["essential_ok"] = all(ck.get(n) for n in ESSENTIAL_COOKIES)
            item["block_reason"] = str(a.get("block_reason") or "") if a.get("ok") is False else ""
            # Whether expiry comes from measured hatch_vml expires or the 2-day estimate
            item["expires_estimated"] = not _is_pos(ce.get("hatch_vml"))
            events_7d = self._prune_video_events_7d(a, now)
            cycle_start, cycle_end = self._video_cycle_bounds(a, now, events_7d)
            events_cycle = self._filter_cycle_events(events_7d, cycle_start)
            cutoff_24h = now - self.VIDEO_WINDOW_SEC
            events_24h = [(t, d) for t, d in events_7d if t > cutoff_24h]
            v_until = int(a.get("video_cooldown_until") or 0)
            cycle_sec = sum(d for _, d in events_cycle)
            rec_24h = cycle_sec if (cycle_end > 0 and cycle_end <= now + self.VIDEO_WINDOW_SEC) else 0
            item["video_enabled"] = bool(a.get("video_enabled", True))
            item["video_24h_count"] = len(events_24h)
            item["video_7d_count"] = len(events_cycle)
            item["video_24h_sec"] = sum(d for _, d in events_24h)
            item["video_7d_sec"] = cycle_sec
            item["video_cycle_reset_at"] = cycle_end if cycle_end > 0 else None
            item["video_recovering_24h_sec"] = rec_24h
            item["video_next_slot_at"] = (events_24h[0][0] + self.VIDEO_WINDOW_SEC) if events_24h else None
            item["video_cooldown_until"] = v_until if v_until > now else None
            item["video_cooldown_left"] = max(0, v_until - now)
            item["video_cooldown_reason"] = (a.get("video_cooldown_reason") or "") if v_until > now else ""
            out.append(item)
        return out

    def keepalive_scan(
        self,
        *,
        now: int,
        include_disabled: bool = False,
        force: bool = False,
        hard_skip_reasons: frozenset[str] = frozenset(),
        skipped_preview_limit: int = 200,
    ) -> tuple[list[tuple[str, str]], list[tuple[float, str]], list[dict], int]:
        """Lightweight keep-alive scan over large pools without cloning full account dicts under _LOCK."""
        with _LOCK:
            accs = list(self.accounts)
        to_probe: list[tuple[str, str]] = []
        quota_candidates: list[tuple[float, str]] = []
        skipped_preview: list[dict] = []
        skipped_count = 0
        for a in accs:
            if not include_disabled and not a.get("enabled", True):
                continue
            aid = a["id"]
            label = a.get("label", aid)
            ck = a.get("cookies") or {}
            ce = a.get("cookies_exp") or {}
            if _is_pos(ce.get("hatch_vml")) or _is_pos(ce.get("hatch_sess")):
                exp_at = account_expiry(ce, a.get("expiry_anchor") or a.get("created_at"))
            else:
                exp_at = a.get("expires_at")
            last_ka = a.get("last_keepalive") or 0
            block_reason = str(a.get("block_reason") or "") if a.get("ok") is False else ""

            if not force and a.get("ok") is False and block_reason in hard_skip_reasons:
                skipped_count += 1
                if len(skipped_preview) < skipped_preview_limit:
                    skipped_preview.append({
                        "id": aid,
                        "label": label,
                        "reason": f"Account blocked ({block_reason}), manual check required",
                    })
                continue

            needs_run = (
                force
                or not last_ka
                or needs_one_tap_renewal(ck, ce, now)
                or ((now - last_ka) > 6 * 3600 and (
                    not exp_at or exp_at - now < 36 * 3600 or a.get("ok") is not True
                ))
            )
            if not needs_run:
                v_until = int(a.get("video_cooldown_until") or 0)
                if (
                    a.get("enabled", True)
                    and a.get("ok") is True
                    and v_until > now
                    and self._is_weekly_cooldown_reason(a.get("video_cooldown_reason") or "")
                ):
                    q = a.get("quota")
                    checked_at = float(q.get("checked_at") or 0) if isinstance(q, dict) else 0.0
                    quota_candidates.append((checked_at, aid))
                skipped_count += 1
                if len(skipped_preview) < skipped_preview_limit:
                    skipped_preview.append({
                        "id": aid,
                        "label": label,
                        "reason": "Session valid and recently kept alive",
                    })
                continue
            to_probe.append((aid, label))
        return to_probe, quota_candidates, skipped_preview, skipped_count

    def delete_account(self, aid: str) -> bool:
        swapped_row: tuple[str, int, str] | None = None
        with _LOCK:
            self._ensure_index()
            if aid not in self._accounts_by_id:
                return False
            self._accounts_by_id.pop(aid, None)
            idx = self._account_seq.pop(aid, None)
            # Remove from O(1) index sets and bump heap generations so stale entries drop lazily.
            self._image_gen[aid] = self._image_gen.get(aid, 0) + 1
            self._video_gen[aid] = self._video_gen.get(aid, 0) + 1
            self._enabled_ids.discard(aid)
            self._live_ids.discard(aid)
            self._healthy_ids.discard(aid)
            self._unhealthy_ids.discard(aid)
            self._video_ready_ids.discard(aid)
            self._video_cooling_until.pop(aid, None)
            self._quota_reset_at.pop(aid, None)
            self._quota_expiring_at.pop(aid, None)
            self._video_7d_expiry_at.pop(aid, None)
            self._video_ts_deque.pop(aid, None)
            self._video_7d_deque.pop(aid, None)
            self._video_24h_sec.pop(aid, None)
            self._video_7d_sec.pop(aid, None)
            old_srv = self._account_proxy_server.pop(aid, "")
            if old_srv:
                bucket = self._accounts_by_proxy.get(old_srv)
                if bucket is not None:
                    bucket.discard(aid)
                    if not bucket:
                        self._accounts_by_proxy.pop(old_srv, None)
            swapped_seq = 0
            if len(self.accounts) > 256 and idx is not None and 0 <= idx < len(self.accounts) and self.accounts[idx].get("id") == aid:
                last = self.accounts.pop()
                if idx < len(self.accounts):
                    self.accounts[idx] = last
                    last_id = last["id"]
                    self._account_seq[last_id] = idx
                    self._index_account(last)
                    self._account_seq_gen += 1
                    swapped_seq = self._account_seq_gen
                    self._account_dirty_seq.pop(last_id, None)
                    self._dirty_account_ids.discard(last_id)
                    swapped_row = (
                        last_id,
                        idx,
                        json.dumps(last, ensure_ascii=False, separators=(",", ":")),
                    )
            else:
                self.accounts = [a for a in self.accounts if a["id"] != aid]
                for new_idx, acc in enumerate(self.accounts):
                    self._account_seq[acc["id"]] = new_idx
                self._accounts_list_ref = self.accounts
            self._accounts_len_snap = len(self.accounts)
            self._account_seq_gen += 1
            del_seq = self._account_seq_gen
            self._account_dirty_seq.pop(aid, None)
            self._dirty_account_ids.discard(aid)
        with self._db_lock, self._db:
            self._db.execute("DELETE FROM accounts WHERE id = ?", (aid,))
            if swapped_row is not None:
                self._db.execute(
                    "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                    swapped_row,
                )
                self._persisted_account_seq[swapped_row[0]] = swapped_seq
            self._persisted_account_seq[aid] = del_seq
        self._write_accounts_backup()
        return True

    VIDEO_WINDOW_SEC = 86400
    VIDEO_7D_WINDOW_SEC = 7 * 86400      # Muse's separate rolling 7-day video limit window
    DEFAULT_VIDEO_DURATION_SEC = 5       # Fallback duration when legacy history lacks duration metadata
    VIDEO_7D_TRACKED_MIN = 15            # enough local 7d video count to trust rolling 7d unlock
    VIDEO_7D_TRACKED_MIN_SEC = 90        # enough local 7d video seconds (~75% of 120s) to trust rolling 7d unlock
    VIDEO_QUOTA_MIN_COOLDOWN = 1800      # minimum 30m cooldown for 24h rolling limit
    VIDEO_QUOTA_MAX_COOLDOWN = 6 * 3600  # max 6h cooldown for 24h rolling limit
    VIDEO_7D_COOLDOWN_STEPS = (6 * 3600, 12 * 3600, 24 * 3600)  # probe steps for rolling 7-day video limit
    WEEKLY_COOLDOWN_REASONS = ("", "7-day video limit reached", "Video quota reached")
    VIDEO_QUOTA_BUFFER_SEC = 300         # 5m buffer past oldest rolling timestamp
    VIDEO_TIMEOUT_SHORT_COOLDOWN = 1200  # 20m cooldown on occasional timeout
    VIDEO_TIMEOUT_HIGH_USAGE = 25        # >=25 videos in 24h before timeout suggests quota exhaustion
    VIDEO_FAIL_DECAY_SEC = 1800          # demote non-cooldown failing video accounts for 30m so 0s broken accounts cannot hog the queue
    WEEKLY_QUOTA_SOFT_PCT = 90           # >=90% weekly token used: deprioritized tier for image/chat
    WEEKLY_QUOTA_HARD_PCT = 98           # >=98% weekly token used: exhausted last-resort tier
    WEEKLY_EXPIRING_SOON_SEC = 36 * 3600 # <=36h to weekly token reset: drain for image/chat before expiry
    VIDEO_24H_EXPIRING_CAP = 18          # stay below rolling 24h cap while balancing 7d video load
    _STRUCTURED_DURATION_RE = re.compile(
        r"(?:时长(?:严格)?为?|duration(?:\s+strictly)?[:\s]+)\s*(\d{1,3})\s*(?:秒|(?:seconds?|secs?)\b)",
        re.I,
    )
    _TASK_DURATION_RE = re.compile(r"(?<!\d)(\d{1,3})\s*(?:秒|(?:seconds?|secs?)\b)", re.I)

    @classmethod
    def _parse_duration_sec(cls, val, default: int | None = None) -> int:
        fallback = cls.DEFAULT_VIDEO_DURATION_SEC if default is None else default
        if isinstance(val, bool) or val is None:
            return fallback
        try:
            fv = float(val)
            if not (fv > 0) or fv == float("inf"):
                return fallback
            n = int(round(fv))
        except (TypeError, ValueError, OverflowError):
            return fallback
        return max(1, min(180, n)) if n > 0 else fallback

    @classmethod
    def _extract_task_duration_sec(cls, task: dict) -> int:
        if not isinstance(task, dict):
            return cls.DEFAULT_VIDEO_DURATION_SEC
        dur = task.get("duration")
        if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0:
            return cls._parse_duration_sec(dur)
        res = task.get("result")
        if isinstance(res, dict):
            rdur = res.get("duration")
            if isinstance(rdur, (int, float)) and not isinstance(rdur, bool) and rdur > 0:
                return cls._parse_duration_sec(rdur)
        prompt = str(task.get("api_prompt") or task.get("prompt") or "")
        m = cls._STRUCTURED_DURATION_RE.search(prompt) or cls._TASK_DURATION_RE.search(prompt)
        if m:
            return cls._parse_duration_sec(m.group(1))
        return cls.DEFAULT_VIDEO_DURATION_SEC

    @classmethod
    def _prune_video_ts(cls, acc: dict, now: float | None = None) -> list[int]:
        cur = int(now if now is not None else time.time())
        cutoff = cur - cls.VIDEO_WINDOW_SEC
        raw = acc.get("video_timestamps") or []
        cleaned = sorted(int(x) for x in raw if isinstance(x, (int, float)) and int(x) > cutoff)
        return cleaned

    @classmethod
    def _prune_video_events_7d(cls, acc: dict, now: float | None = None) -> list[tuple[int, int]]:
        """Return sorted (timestamp, duration_sec) pairs in the rolling 7-day window.

        Stays backward-compatible when legacy DB rows or tests only set video_timestamps.
        """
        cur = int(now if now is not None else time.time())
        cutoff = cur - cls.VIDEO_7D_WINDOW_SEC
        raw_ev = acc.get("video_events")
        ev: list[tuple[int, int]] = []
        if isinstance(raw_ev, list):
            for item in raw_ev:
                if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[0], (int, float)):
                    ts = int(item[0])
                    if ts > cutoff:
                        ev.append((ts, cls._parse_duration_sec(item[1])))
            ev.sort(key=lambda pair: pair[0])

        raw_ts = acc.get("video_timestamps")
        if raw_ts is None:
            return ev
        ts_list = sorted(int(x) for x in raw_ts if isinstance(x, (int, float)) and int(x) > cutoff)
        if not ts_list:
            return []
        if len(ev) == len(ts_list) and all(ev[i][0] == ts_list[i] for i in range(len(ts_list))):
            return ev

        by_ts: dict[int, deque[int]] = {}
        for ts, dur in ev:
            by_ts.setdefault(ts, deque()).append(dur)
        reconciled: list[tuple[int, int]] = []
        for ts in ts_list:
            bucket = by_ts.get(ts)
            dur = bucket.popleft() if bucket else cls.DEFAULT_VIDEO_DURATION_SEC
            reconciled.append((ts, dur))
        return reconciled

    @classmethod
    def _is_weekly_cooldown_reason(cls, reason: str) -> bool:
        raw = str(reason or "").strip()
        if raw in cls.WEEKLY_COOLDOWN_REASONS:
            return True
        return cls._summarize_cooldown_reason(raw, "quota") in cls.WEEKLY_COOLDOWN_REASONS

    @classmethod
    def _video_cycle_bounds(
        cls,
        acc: dict,
        now: float | None = None,
        events_7d: list[tuple[int, int]] | None = None,
    ) -> tuple[int, int]:
        """Return inclusive (cycle_start, cycle_end) for the account's independent 7-day video cycle.

        Muse tracks the 7-day video cap (~120s) on a fixed 7-day window starting from the first
        video of the cycle, separate from Meta's token quota weekly_reset_at. Once cycle_end
        passes, the entire cycle resets to 0s and the next video anchors the new 7-day window.
        """
        cur = int(now if now is not None else time.time())
        floor_ts = int(acc.get("video_cycle_floor_ts") or 0)
        eff_floor = floor_ts if 0 < floor_ts <= cur else 0
        vcs = int(acc.get("video_cycle_start") or 0)
        if vcs > 0 and eff_floor > vcs:
            vcs = 0

        ev = events_7d if events_7d is not None else cls._prune_video_events_7d(acc, cur)
        if vcs > 0:
            vce = vcs + cls.VIDEO_7D_WINDOW_SEC
            if vce > cur:
                # Active video_cycle_start always has at least its anchoring clip unless externally overwritten.
                if not ev or ev[-1][0] >= vcs:
                    return (vcs, vce)
            else:
                min_next = max(vce, eff_floor)
                for ts, _ in ev:
                    if ts >= min_next:
                        return (ts, ts + cls.VIDEO_7D_WINDOW_SEC)
                return (cur + 1, 0)

        if eff_floor > 0:
            ev = [(t, d) for t, d in ev if t >= eff_floor]
        if ev:
            first_ts = ev[0][0]
            return (first_ts, first_ts + cls.VIDEO_7D_WINDOW_SEC)
        rolling_start = cur - cls.VIDEO_7D_WINDOW_SEC + 1
        return (max(rolling_start, eff_floor), 0)

    @staticmethod
    def _filter_cycle_events(events_7d: list[tuple[int, int]], cycle_start: int) -> list[tuple[int, int]]:
        return [(t, d) for t, d in events_7d if t >= cycle_start]

    @classmethod
    def _video_cycle_events(cls, acc: dict, now: float | None = None) -> tuple[list[tuple[int, int]], int, int]:
        cur = int(now if now is not None else time.time())
        events_7d = cls._prune_video_events_7d(acc, cur)
        cycle_start, cycle_end = cls._video_cycle_bounds(acc, cur, events_7d)
        return (cls._filter_cycle_events(events_7d, cycle_start), cycle_start, cycle_end)

    @classmethod
    def _effective_video_quota_streak(cls, acc: dict, now: float | None = None) -> int:
        streak = int(acc.get("video_quota_streak") or 0)
        if streak <= 0:
            return 0
        cur = int(now if now is not None else time.time())
        vcs = int(acc.get("video_cycle_start") or 0)
        floor_ts = int(acc.get("video_cycle_floor_ts") or 0)
        hit_at = int(acc.get("video_quota_hit_at") or 0)
        cool_until = int(acc.get("video_cooldown_until") or 0)
        if vcs > 0 and vcs + cls.VIDEO_7D_WINDOW_SEC <= cur:
            if hit_at == 0 or hit_at < vcs + cls.VIDEO_7D_WINDOW_SEC:
                return 0
        cycle_start, cycle_end = cls._video_cycle_bounds(acc, cur)
        if hit_at > 0:
            if (cur - hit_at) >= cls.VIDEO_7D_WINDOW_SEC:
                return 0
            if 0 < floor_ts <= cur and hit_at <= floor_ts:
                return 0
            if cycle_end > 0 and hit_at < cycle_start:
                return 0
        else:
            # Legacy rows lack video_quota_hit_at; cooldown_until includes the 5m post-reset buffer.
            if 0 < cool_until <= cur - cls.VIDEO_7D_WINDOW_SEC:
                return 0
            if (cycle_end > 0 or floor_ts > 0) and 0 < cool_until <= cycle_start + cls.VIDEO_QUOTA_BUFFER_SEC:
                return 0
        return streak

    @classmethod
    def _compute_7d_cooldown_until(
        cls,
        acc: dict,
        now: int,
        events_cycle: list[tuple[int, int]],
        cycle_end: int,
        streak: int,
    ) -> int:
        """Compute wake timestamp after hitting Muse's 7-day video limit from the video cycle itself."""
        sum_cycle_sec = sum(d for _, d in events_cycle)
        trusted = (
            cycle_end > now
            and (
                bool(acc.get("video_cycle_anchored"))
                or sum_cycle_sec >= cls.VIDEO_7D_TRACKED_MIN_SEC
                or len(events_cycle) >= cls.VIDEO_7D_TRACKED_MIN
            )
        )
        esc_7d = cls.VIDEO_7D_COOLDOWN_STEPS[min(max(1, streak) - 1, len(cls.VIDEO_7D_COOLDOWN_STEPS) - 1)]
        vcs = int(acc.get("video_cycle_start") or 0)
        ref_end = cycle_end if cycle_end > 0 else ((vcs + cls.VIDEO_7D_WINDOW_SEC) if vcs > 0 else 0)
        if streak <= 1:
            if trusted:
                return min(cycle_end + cls.VIDEO_QUOTA_BUFFER_SEC, now + cls.VIDEO_7D_WINDOW_SEC)
            if ref_end > 0 and 0 <= (now - ref_end) <= 3600:
                # Expected video cycle end just passed; short retry avoids over-cooling on clock skew.
                return now + cls.VIDEO_QUOTA_MIN_COOLDOWN
            if cycle_end > now:
                wake = cycle_end + cls.VIDEO_QUOTA_BUFFER_SEC
                if wake - now < esc_7d:
                    return max(now + cls.VIDEO_QUOTA_MIN_COOLDOWN, wake)
                return min(now + esc_7d, wake)
            return now + esc_7d
        if cycle_end > now:
            wake = cycle_end + cls.VIDEO_QUOTA_BUFFER_SEC
            if wake - now < esc_7d:
                return max(now + cls.VIDEO_QUOTA_MIN_COOLDOWN, wake)
        return now + esc_7d

    @staticmethod
    def _opt_quota_pct(q: dict | None) -> float | None:
        if not isinstance(q, dict) or not q.get("found"):
            return None
        raw = q.get("weekly_used_pct")
        if raw is None or isinstance(raw, bool):
            return None
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None
        return v if 0.0 <= v <= 100.0 else None

    @classmethod
    def _apply_quota_reset_signals(cls, acc: dict, old_q: dict | None, new_q: dict | None, now: int) -> None:
        """Detect unannounced mid-cycle server resets without coupling video cycles to token rollovers.

        Normal 7-day token quota rollovers (reset_rolled) leave the independent video cycle and
        video cooldown untouched; only a mid-cycle percentage drop while the token week is still
        active clears video state.
        """
        if not isinstance(new_q, dict) or not new_q.get("found"):
            return
        old_reset = int(old_q.get("weekly_reset_at") or 0) if isinstance(old_q, dict) and old_q.get("found") else 0
        new_reset = int(new_q.get("weekly_reset_at") or 0)
        old_pct = cls._opt_quota_pct(old_q)
        new_pct = cls._opt_quota_pct(new_q)
        checked_at = min(now, int(new_q.get("checked_at") or now))
        old_checked = int(old_q.get("checked_at") or 0) if isinstance(old_q, dict) else 0
        cd_reason = acc.get("video_cooldown_reason") or ""
        is_weekly_cd = cls._is_weekly_cooldown_reason(cd_reason)

        # Normal token rollover (cached token week already expired): leave independent video cycle untouched.
        if old_reset > 0 and old_reset <= now + 3600:
            return
        # If weekly_reset_at jumped forward mid-cycle, only treat an actual wipe to 0% as an early server reset.
        if old_reset > 0 and new_reset > old_reset + 3600 and new_pct != 0.0:
            return

        pct_dropped = (
            old_pct is not None
            and new_pct is not None
            and ((old_pct >= 15.0 and new_pct <= old_pct - 15.0) or (old_pct >= 5.0 and new_pct == 0.0))
        )

        # Catch an unannounced 0% reading only when clips are >=10m old, no recent quota hit just fired,
        # and we did not already observe 0% after the newest tracked clip.
        zero_pct_stale = False
        if new_pct == 0.0:
            last_hit = int(acc.get("video_quota_hit_at") or 0)
            ev_cur, _, _ = cls._video_cycle_events(acc, now)
            if (
                ev_cur
                and sum(d for _, d in ev_cur) >= 20
                and (now - ev_cur[-1][0]) >= 600
                and (now - last_hit) >= 600
                and (old_pct is None or old_pct > 0.0 or old_checked < ev_cur[-1][0])
            ):
                zero_pct_stale = True

        if not (pct_dropped or zero_pct_stale):
            return

        ev_7d = cls._prune_video_events_7d(acc, now)
        newest_ts = ev_7d[-1][0] if ev_7d else 0
        if new_pct == 0.0:
            floor_cand = (now - 60) if newest_ts > now - 60 else checked_at
        elif old_checked > 0 and old_checked < now:
            floor_cand = old_checked + 1
        else:
            floor_cand = checked_at
        prev_floor = int(acc.get("video_cycle_floor_ts") or 0)
        if floor_cand > prev_floor:
            acc["video_cycle_floor_ts"] = int(floor_cand)
        if int(acc.get("video_cycle_start") or 0) < int(acc.get("video_cycle_floor_ts") or 0):
            acc["video_cycle_start"] = 0
            acc["video_cycle_anchored"] = False
        if is_weekly_cd:
            acc["video_cooldown_until"] = 0
            acc["video_cooldown_reason"] = ""
            acc["video_quota_streak"] = 0
            acc["video_quota_hit_at"] = 0
            acc["video_cooldown_cleared_at"] = now
            if (acc.get("note") or "").startswith((
                "⏳ 视频",
                "视频额度冷却至",
                "Video cooldown until",
            )):
                acc["note"] = "Weekly video quota reset detected"

    def is_video_cooling(self, acc: dict, now: float | None = None) -> bool:
        cur = now if now is not None else time.time()
        return (acc.get("video_cooldown_until") or 0) > cur

    def earliest_video_cooldown(self, exclude_ids: set[str] | None = None) -> int | None:
        with _LOCK:
            self._ensure_index()
            now = time.time()
            self._advance_time(now)
            excl = set(exclude_ids or ())
            if self._video_ready_ids:
                if not excl or len(self._video_ready_ids) > len(excl) or any(aid not in excl for aid in self._video_ready_ids):
                    return 0
            # Pop/re-push from cooling min-heap to find earliest non-excluded cooling wake time.
            skipped: list[tuple[int, str]] = []
            earliest: int | None = None
            try:
                while self._video_cooling_heap:
                    entry = heapq.heappop(self._video_cooling_heap)
                    cool_until, aid = entry
                    if self._video_cooling_until.get(aid) != cool_until:
                        continue
                    skipped.append(entry)
                    if aid not in excl and aid in self._healthy_ids:
                        earliest = int(cool_until)
                        break
            finally:
                for item in skipped:
                    heapq.heappush(self._video_cooling_heap, item)
            return earliest

    def has_non_cooling_video_account(self, exclude_ids: set[str] | None = None) -> bool:
        with _LOCK:
            self._ensure_index()
            self._advance_time(time.time())
            if not self._video_ready_ids:
                return False
            if not exclude_ids:
                return True
            if len(self._video_ready_ids) > len(exclude_ids):
                return True
            return any(aid not in exclude_ids for aid in self._video_ready_ids)

    def record_video_success(self, aid: str, duration_sec: int | None = None):
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now = int(time.time())
            dur = self._parse_duration_sec(duration_sec)
            events_7d = self._prune_video_events_7d(a, now)
            cur_vcs = int(a.get("video_cycle_start") or 0)
            cur_floor = int(a.get("video_cycle_floor_ts") or 0)
            eff_floor = cur_floor if 0 < cur_floor <= now else 0
            active_prior = [(t, d) for t, d in events_7d if t >= eff_floor] if eff_floor > 0 else events_7d
            if cur_vcs > 0 and (cur_vcs + self.VIDEO_7D_WINDOW_SEC) > now and active_prior and active_prior[-1][0] < cur_vcs:
                cur_vcs = 0
                a["video_cycle_start"] = 0
                a["video_cycle_anchored"] = False
            recovered_from_7d = (
                (int(a.get("video_quota_hit_at") or 0) > 0 or int(a.get("video_quota_streak") or 0) > 0)
                and self._is_weekly_cooldown_reason(a.get("video_cooldown_reason") or "")
            )
            cycle_expired = cur_vcs > 0 and (cur_vcs + self.VIDEO_7D_WINDOW_SEC) <= now
            floor_passed = eff_floor > 0 and cur_vcs < eff_floor
            if recovered_from_7d or cycle_expired or floor_passed or (cur_vcs <= 0 and not active_prior):
                a["video_cycle_start"] = now
                a["video_cycle_anchored"] = True
            elif cur_vcs <= 0 and active_prior:
                a["video_cycle_start"] = active_prior[0][0]
                a["video_cycle_anchored"] = False
            events_7d.append((now, dur))
            a["video_timestamps"] = [t for t, _ in events_7d]
            a["video_events"] = [[t, d] for t, d in events_7d]
            a["video_cooldown_until"] = 0
            a["video_cooldown_reason"] = ""
            a["video_quota_streak"] = 0
            a["video_quota_hit_at"] = 0
            a["video_timeout_streak"] = 0
            a["video_fail_streak"] = 0
            a["video_fail_at"] = 0
            self._index_account(a, now=now)
            self._mark_account_dirty_locked(aid)

    def record_video_failure(self, aid: str) -> None:
        """Temporarily demote an account behind healthy video accounts after a non-cooldown failure."""
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now = int(time.time())
            cur_streak = self._effective_video_fail_streak(a, now)
            a["video_fail_streak"] = min(cur_streak + 1, 10)
            a["video_fail_at"] = now
            self._index_account(a, now=now)
            self._mark_account_dirty_locked(aid)

    @staticmethod
    def _summarize_cooldown_reason(reason: str, mode: str = "quota") -> str:
        """Turn verbose Muse replies into a short, clean English reason for account notes."""
        txt = re.sub(r"\[\[hatch_widget:[^\]]*\]\]", "", reason or "")
        txt = re.sub(r"\[\[hatch_widge.*$", "", txt)
        txt = re.sub(r"\s+", " ", txt).strip()
        for prefix in (
            "账号视频/媒体额度已耗尽:",
            "模型未生成媒体，仅返回文本:",
            "任务异常:",
            "额度受限:",
            "Video quota exhausted:",
            "Muse returned text only:",
            "Task error:",
            "Quota limited:",
        ):
            if txt.startswith(prefix):
                txt = txt[len(prefix):].strip()
        low = txt.lower()
        if mode == "region" or "region or ip" in low:
            return "Region or IP not supported by Muse"
        if mode == "timeout" or "等待生成超时" in txt or "timed out" in low or "timeout" in low:
            return "Generation timed out"
        if re.search(r"近\s*7\s*天|7\s*天|7\s*日|last\s*7\s*days?|7[\s-]*days?|weekly|7\s*ngày|hàng\s*tuần|tuần\s*này|7日間|週間|7일|주간|7\s*días?|semanal|7\s*jours?|7\s*tage|7\s*дн|7\s*วัน|7\s*hari", txt, re.I):
            return "7-day video limit reached"
        if re.search(r"滚动\s*24\s*小时|24\s*小时|24[\s-]*h(?:ours?)?|rolling\s*24|daily|24\s*giờ|hàng\s*ngày|24時間|24시간|24\s*horas?|24\s*heures?|24\s*stunden|24\s*час|24\s*ชั่วโมง|24\s*jam", txt, re.I):
            return "24h video limit reached"
        if (
            any(k in low for k in ("quota", "limit", "credits", "usage", "budget_exhausted", "hạn mức", "giới hạn", "cuota", "kuota"))
            or any(k in txt for k in ("额度", "限额", "上限", "耗尽", "用完", "用尽", "한도", "クォータ", "квота", "โควต้า"))
        ):
            return "Video quota reached"
        if re.search(r"[\u3400-\u9fff]", txt):
            return "Generation timed out" if mode == "timeout" else "Video quota reached"
        return txt[:120]

    def mark_video_cooldown(self, aid: str, reason: str, mode: str = "quota") -> int:
        with _LOCK:
            self._ensure_index()
            now = int(time.time())
            until = now + self.VIDEO_QUOTA_MIN_COOLDOWN
            a = self._accounts_by_id.get(aid)
            if not a:
                return int(until)
            events_7d = self._prune_video_events_7d(a, now)
            cycle_start, cycle_end = self._video_cycle_bounds(a, now, events_7d)
            events_cycle = self._filter_cycle_events(events_7d, cycle_start)
            vts_7d = [t for t, _ in events_7d]
            a["video_timestamps"] = vts_7d
            if events_7d or a.get("video_events"):
                a["video_events"] = [[t, d] for t, d in events_7d]
            cutoff_24h = now - self.VIDEO_WINDOW_SEC
            vts = [t for t in vts_7d if t > cutoff_24h]
            rolling_wake = (min(vts) + self.VIDEO_WINDOW_SEC + self.VIDEO_QUOTA_BUFFER_SEC) if vts else 0
            short_reason = self._summarize_cooldown_reason(reason, mode)

            if mode == "region":
                until = now + 1800
            elif mode == "quota":
                streak = self._effective_video_quota_streak(a, now) + 1
                a["video_quota_streak"] = streak
                a["video_quota_hit_at"] = now
                if short_reason == "7-day video limit reached":
                    until = self._compute_7d_cooldown_until(a, now, events_cycle, cycle_end, streak)
                else:
                    esc = (3600, 7200, 14400, 21600)[min(streak - 1, 3)]
                    if streak == 1 and rolling_wake > now:
                        until = max(now + self.VIDEO_QUOTA_MIN_COOLDOWN,
                                    min(rolling_wake, now + self.VIDEO_QUOTA_MAX_COOLDOWN))
                    else:
                        cand = max(now + esc, rolling_wake) if rolling_wake > now else (now + esc)
                        until = min(cand, now + self.VIDEO_QUOTA_MAX_COOLDOWN)
            else:
                t_streak = int(a.get("video_timeout_streak") or 0) + 1
                a["video_timeout_streak"] = t_streak
                if len(vts) >= self.VIDEO_TIMEOUT_HIGH_USAGE or t_streak >= 2:
                    if rolling_wake > now:
                        until = max(now + 3600, min(rolling_wake, now + self.VIDEO_QUOTA_MAX_COOLDOWN))
                    else:
                        until = now + (3600 if t_streak == 1 else 7200)
                else:
                    until = now + self.VIDEO_TIMEOUT_SHORT_COOLDOWN

            a["video_cooldown_until"] = int(until)
            a["video_cooldown_reason"] = short_reason
            wake_fmt = "%m-%d %H:%M" if (until - now) >= 18 * 3600 else "%H:%M"
            wake_str = time.strftime(wake_fmt, time.localtime(until))
            tag = "Region cooldown" if mode == "region" else ("Video cooldown" if mode == "quota" else "Timeout cooldown")
            a["ok"] = True
            suffix = f": {short_reason}" if short_reason else ""
            a["note"] = f"{tag} until {wake_str} (24h: {len(vts)}){suffix}"
            a["checked_at"] = now
            self._index_account(a, now=now)
            self._mark_account_dirty_locked(aid)
            return int(until)

    def clear_video_cooldown(self, aid: str) -> bool:
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return False
            now = int(time.time())
            a["video_cooldown_until"] = 0
            a["video_cooldown_reason"] = ""
            a["video_quota_streak"] = 0
            a["video_quota_hit_at"] = 0
            a["video_timeout_streak"] = 0
            a["video_fail_streak"] = 0
            a["video_fail_at"] = 0
            a["video_cooldown_cleared_at"] = now
            if (a.get("note") or "").startswith((
                "⏳ 视频",
                "视频额度冷却至",
                "视频超时冷却至",
                "Video cooldown until",
                "Timeout cooldown until",
                "Region cooldown until",
            )):
                a["note"] = "Video cooldown cleared"
            self._index_account(a, now=now)
            self._account_seq_gen += 1
            dirty_seq = self._account_seq_gen
            self._account_dirty_seq.pop(aid, None)
            self._dirty_account_ids.discard(aid)
            acc_seq = self._account_seq.get(aid, len(self.accounts))
            payload = json.dumps(a, ensure_ascii=False, separators=(",", ":"))
        with self._db_lock, self._db:
            self._db.execute(
                "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                (aid, acc_seq, payload),
            )
            self._persisted_account_seq[aid] = dirty_seq
        return True

    def seed_video_history_from_tasks(self):
        """Seed rolling 7d/24h video timestamps, durations, and active cooldown state from task history."""
        with _LOCK:
            now = int(time.time())
            cutoff_7d = now - self.VIDEO_7D_WINDOW_SEC
            cutoff_24h = now - self.VIDEO_WINDOW_SEC
            by_acc_ok: dict[str, list[tuple[int, int, int]]] = {}
            by_acc_latest: dict[str, dict] = {}
            tasks_iter = self.tasks.values() if isinstance(self.tasks, dict) else (self.tasks or [])
            for t in tasks_iter:
                if not isinstance(t, dict) or t.get("kind") != "video":
                    continue
                aid = t.get("account")
                if not aid:
                    continue
                created_ts = int(t.get("created_at") or 0)
                comp_ts = int(t.get("updated_at") or created_ts or 0)
                st = t.get("status")
                if st == "completed" and comp_ts > cutoff_7d:
                    dur = self._extract_task_duration_sec(t)
                    by_acc_ok.setdefault(aid, []).append((comp_ts, created_ts, dur))
                if st not in ("completed", "failed"):
                    continue
                err_s = str(t.get("error") or "")
                if st == "failed" and any(ign in err_s for ign in (
                    "服务重启中断",
                    "已取消",
                    "另一路并行生成已先出片",
                    "Interrupted by server restart",
                    "Cancelled because parallel attempt",
                    "Task cancelled",
                )):
                    continue
                prev = by_acc_latest.get(aid)
                if prev is None or created_ts > int(prev.get("created_at") or 0):
                    by_acc_latest[aid] = t

            changed_rows: list[tuple[str, int, str]] = []
            for idx, a in enumerate(self.accounts):
                aid = a["id"]
                acc_changed = False
                had_saved_events = bool(a.get("video_events"))
                merged = list(self._prune_video_events_7d(a, now))
                existing_len = len(merged)
                matched_slots: set[int] = set()
                drop_slots: set[int] = set()
                for comp_ts, created_ts, dur in sorted(by_acc_ok.get(aid, []), key=lambda item: item[0]):
                    comp_idx = None
                    created_idx = None
                    for m_idx in range(existing_len):
                        if m_idx in matched_slots or m_idx in drop_slots:
                            continue
                        ex_ts, _ = merged[m_idx]
                        if comp_idx is None and abs(ex_ts - comp_ts) <= 15:
                            comp_idx = m_idx
                        elif created_ts > 0 and comp_ts - created_ts > 15 and created_idx is None and abs(ex_ts - created_ts) <= 5:
                            created_idx = m_idx
                    if comp_idx is not None:
                        matched_slots.add(comp_idx)
                        if created_idx is not None:
                            # Pre-v2.1.0 restarts could seed created_at alongside completion updated_at.
                            drop_slots.add(created_idx)
                        ex_ts, ex_dur = merged[comp_idx]
                        if not had_saved_events and ex_dur == self.DEFAULT_VIDEO_DURATION_SEC and dur != ex_dur:
                            merged[comp_idx] = (ex_ts, dur)
                    elif created_idx is not None:
                        matched_slots.add(created_idx)
                        ex_ts, ex_dur = merged[created_idx]
                        if not had_saved_events and ex_dur == self.DEFAULT_VIDEO_DURATION_SEC and dur != ex_dur:
                            merged[created_idx] = (ex_ts, dur)
                    else:
                        merged.append((comp_ts, dur))
                if drop_slots:
                    merged = [item for m_idx, item in enumerate(merged) if m_idx not in drop_slots]
                merged.sort(key=lambda pair: pair[0])
                merged_ts = [t for t, _ in merged]
                merged_ev = [[t, d] for t, d in merged]
                if merged_ts != (a.get("video_timestamps") or []):
                    a["video_timestamps"] = merged_ts
                    acc_changed = True
                if (merged_ev or a.get("video_events")) and merged_ev != (a.get("video_events") or []):
                    a["video_events"] = merged_ev
                    acc_changed = True
                if merged_ts and not a.get("video_cycle_anchored"):
                    cur_vcs = int(a.get("video_cycle_start") or 0)
                    eff_floor = int(a.get("video_cycle_floor_ts") or 0)
                    eff_floor = eff_floor if 0 < eff_floor <= now else 0
                    first_active = next((t for t in merged_ts if t >= eff_floor), 0)
                    if cur_vcs > 0 and first_active > 0 and first_active < cur_vcs:
                        a["video_cycle_start"] = first_active
                        acc_changed = True

                # Normalize legacy non-English cooldown reasons and tighten stale 7-day locks past cycle end.
                raw_cd_reason = str(a.get("video_cooldown_reason") or "")
                cur_until = int(a.get("video_cooldown_until") or 0)
                if raw_cd_reason:
                    if cur_until <= now:
                        a["video_cooldown_reason"] = ""
                        acc_changed = True
                    else:
                        norm_reason = self._summarize_cooldown_reason(raw_cd_reason, "quota")
                        if norm_reason != raw_cd_reason:
                            a["video_cooldown_reason"] = norm_reason
                            acc_changed = True

                merged_24h = [t for t in merged_ts if t > cutoff_24h]
                cycle_start, cycle_end = self._video_cycle_bounds(a, now, merged)
                merged_cycle = self._filter_cycle_events(merged, cycle_start)
                sum_cycle_sec = sum(d for _, d in merged_cycle)
                if (
                    cur_until > now
                    and a.get("video_cooldown_reason") == "7-day video limit reached"
                    and cycle_end > 0
                    and (
                        bool(a.get("video_cycle_anchored"))
                        or sum_cycle_sec >= self.VIDEO_7D_TRACKED_MIN_SEC
                        or len(merged_cycle) >= self.VIDEO_7D_TRACKED_MIN
                    )
                ):
                    target_until = cycle_end + self.VIDEO_QUOTA_BUFFER_SEC
                    if target_until <= now:
                        a["video_cooldown_until"] = 0
                        a["video_cooldown_reason"] = ""
                        a["video_quota_streak"] = 0
                        a["video_quota_hit_at"] = 0
                        cur_until = 0
                        acc_changed = True
                    elif cur_until > target_until:
                        a["video_cooldown_until"] = int(target_until)
                        cur_until = int(target_until)
                        wake_fmt = "%m-%d %H:%M" if (target_until - now) >= 18 * 3600 else "%H:%M"
                        wake_str = time.strftime(wake_fmt, time.localtime(target_until))
                        a["note"] = f"Video cooldown until {wake_str} (24h: {len(merged_24h)}): 7-day video limit reached"
                        acc_changed = True

                has_cycle_anchor = cycle_end > now or int(a.get("video_cycle_floor_ts") or 0) > 0
                latest = by_acc_latest.get(aid)
                if latest and latest.get("status") == "failed":
                    fts = int(latest.get("updated_at") or latest.get("created_at") or 0)
                    cleared_at = int(a.get("video_cooldown_cleared_at") or 0)
                    err_txt = str(latest.get("error") or "")
                    if now - fts <= 6 * 3600 and fts > cleared_at and cur_until <= now:
                        err_low = err_txt.lower()
                        is_quota = any(k in err_low for k in ("quota", "limit reached", "out of credits", "budget_exhausted")) or any(
                            k in err_txt for k in ("额度", "耗尽", "用完", "限额")
                        )
                        is_hi_timeout = (
                            ("等待生成超时" in err_txt or "generation timed out" in err_low)
                            and len(merged_24h) >= self.VIDEO_TIMEOUT_HIGH_USAGE
                        )
                        if is_quota or is_hi_timeout:
                            short_reason = self._summarize_cooldown_reason(
                                err_txt, "quota" if is_quota else "timeout",
                            )
                            rolling_wake = (min(merged_24h) + self.VIDEO_WINDOW_SEC + self.VIDEO_QUOTA_BUFFER_SEC) if merged_24h else 0
                            if is_quota and short_reason == "7-day video limit reached":
                                if has_cycle_anchor and fts < cycle_start:
                                    until = 0
                                else:
                                    until = self._compute_7d_cooldown_until(a, now, merged_cycle, cycle_end, streak=1)
                            elif rolling_wake > now:
                                until = max(now + self.VIDEO_QUOTA_MIN_COOLDOWN,
                                            min(rolling_wake, now + self.VIDEO_QUOTA_MAX_COOLDOWN))
                            else:
                                until = fts + 2 * 3600
                            if until > now:
                                a["video_cooldown_until"] = int(until)
                                a["video_cooldown_reason"] = short_reason
                                a["video_quota_streak"] = max(1, int(a.get("video_quota_streak") or 0))
                                a["video_quota_hit_at"] = fts
                                wake_fmt = "%m-%d %H:%M" if (until - now) >= 18 * 3600 else "%H:%M"
                                wake_str = time.strftime(wake_fmt, time.localtime(until))
                                suffix = f": {short_reason}" if short_reason else ""
                                a["note"] = f"Video cooldown until {wake_str} (24h: {len(merged_24h)}){suffix}"
                                acc_changed = True
                if acc_changed:
                    changed_rows.append((aid, idx, json.dumps(a, ensure_ascii=False, separators=(",", ":"))))
            if changed_rows:
                with self._db_lock, self._db:
                    self._db.executemany(
                        "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                        changed_rows,
                    )
                if self._accounts_list_ref is not None:
                    self._rebuild_account_index()

    def pick_account(self, preferred_id: str | None = None, rotate: bool = True,
                     force_rotate: bool = False, exclude_id: str | None = None,
                     exclude_ids: set[str] | list[str] | None = None,
                     record_use: bool = True, kind: str | None = None) -> dict | None:
        """Pick an available account: video tasks skip 24h quota-cooling accounts and balance by fewest 24h videos.
        Uses indexed min-heaps for O((k + 1) log N) scheduling (k = excluded busy accounts) at 10k to 100k scale."""
        with _LOCK:
            self._ensure_index()
            if not self._live_ids:
                return None
            now = time.time()
            self._sync_small_pool_if_mutated(now)
            self._advance_time(now)

            blocked = set(exclude_ids or ())
            if exclude_id:
                blocked.add(exclude_id)

            is_video = (kind == "video")
            acc: dict | None = None

            if not is_video and preferred_id and not rotate and not force_rotate:
                cand = self._accounts_by_id.get(preferred_id)
                if (cand is not None and preferred_id not in blocked
                        and cand.get("enabled", True) and cand.get("cookies")
                        and cand.get("ok") is not False):
                    acc = cand

            if acc is None:
                if is_video:
                    acc = self._pop_best_video(blocked, now)
                else:
                    acc = self._pop_best_image(self._image_healthy_heap, blocked, now, need_healthy=True)
                    # Wait for a healthy account to free up whenever healthy accounts exist; only fall back to unhealthy as last resort.
                    if acc is None and not self._healthy_ids:
                        acc = self._pop_best_image(self._image_unhealthy_heap, blocked, now, need_healthy=False)
                    # Fallback for legacy exclude_id-only calls when only that single live account exists.
                    if acc is None and exclude_ids is None and exclude_id:
                        fallback_blocked: set[str] = set()
                        acc = self._pop_best_image(self._image_healthy_heap, fallback_blocked, now, need_healthy=True)
                        if acc is None and not self._healthy_ids:
                            acc = self._pop_best_image(self._image_unhealthy_heap, fallback_blocked, now, need_healthy=False)

            if acc is None:
                return None

            self._sticky_id = acc["id"]
            self._sticky_count = 1
            if record_use:
                acc["last_used"] = now
                acc["use_count"] = acc.get("use_count", 0) + 1
                self._index_account(acc, now=now)
                self._compact_heaps_if_needed()
                self._save_accounts(debounced=True, account=acc)
            return acc

    def touch_keepalive(self, aid: str, ok: bool | None = True, note: str = "", *,
                        block_reason: str | None = None):
        """When ok=None, record an unconfirmed probe while preserving prior health, keep-alive time, and expiry."""
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now_ts = int(time.time())
            if ok is not None:
                a["ok"] = ok
            if ok is True:
                a["block_reason"] = ""
                a["last_keepalive"] = now_ts
                # ponytail: trust only actual cookie expiry or the original import anchor, never extend 48h on probe success.
                a["expires_at"] = account_expiry(
                    a.get("cookies_exp"), a.get("expiry_anchor") or a.get("created_at"))
            elif ok is False and block_reason is not None:
                a["block_reason"] = str(block_reason)
            if note:
                a["note"] = note[:500]
            a["checked_at"] = now_ts
            self._index_account(a, now=now_ts)
            self._mark_account_dirty_locked(aid)

    def mark(self, aid: str, ok: bool, note: str = "", *,
             block_reason: str | None = None):
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now_ts = int(time.time())
            a["ok"] = ok
            if ok is True:
                a["block_reason"] = ""
            elif block_reason is not None:
                a["block_reason"] = str(block_reason)
            # Keep active video cooldown note intact when Image/Chat succeeds on the same account.
            if note or not (ok is True and self.is_video_cooling(a, now_ts)):
                a["note"] = note[:500]
            a["checked_at"] = now_ts
            self._index_account(a, now=now_ts)
            self._mark_account_dirty_locked(aid)

    def get_account(self, aid: str) -> dict | None:
        with _LOCK:
            self._ensure_index()
            return self._accounts_by_id.get(aid)

    @staticmethod
    def _is_region_cooldown_reason(reason: str) -> bool:
        if not reason:
            return False
        low = reason.lower()
        if "region or ip" in low:
            return True
        return bool(re.search(
            r"(?:国家|地区)[^。！？!?\n]{0,24}(?:不支持|不提供|不可用|受限|限制)|"
            r"\b(?:country|region)\b[^.\n]{0,40}\b(?:not\s+(?:supported|available)|unavailable|unsupported|restricted|blocked)\b",
            reason,
            re.I,
        ))

    @classmethod
    def _clear_region_cooldown_on_proxy_change(
        cls, a: dict, old_proxy: dict | None, new_proxy: dict | None, kw: dict, now_ts: int
    ) -> None:
        """Clear region-only video cooldown immediately when an account moves to a different proxy."""
        if "video_cooldown_until" in kw or (old_proxy or {}) == (new_proxy or {}):
            return
        if int(a.get("video_cooldown_until") or 0) <= now_ts:
            return
        if not cls._is_region_cooldown_reason(str(a.get("video_cooldown_reason") or "")):
            return
        a["video_cooldown_until"] = 0
        a["video_cooldown_reason"] = ""
        a["video_cooldown_cleared_at"] = now_ts
        if "note" not in kw and str(a.get("note") or "").startswith("Region cooldown"):
            a["note"] = ""

    def update_account(self, aid: str, *, debounced: bool = False, **kw) -> dict | None:
        """Update label, enabled flag, cookies, expiry, etc.; fields set to None are skipped.

        Passing cookies_exp recomputes expires_at automatically.
        Rules for maintaining expiry_anchor (prevents repeatedly pushing expiry forward):
          - Real hatch_vml expires observed -> clear anchor and use the real timestamp;
          - Unavailable and anchor is empty -> pin anchor to now (once only);
          - Fresh session cookie imported (re-login) -> caller explicitly passes expiry_anchor=now to reset.
        """
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return None
            old_quota = a.get("quota") if "quota" in kw and kw["quota"] is not None else None
            old_proxy = dict(a.get("proxy") or {}) if "proxy" in kw and kw["proxy"] is not None else None
            if "cookies" in kw and kw["cookies"] is not None:
                kw["cookies"], _ = clean_auth_cookies(kw["cookies"], None)
            if "cookies_exp" in kw and kw["cookies_exp"] is not None:
                _, kw["cookies_exp"] = clean_auth_cookies(None, kw["cookies_exp"])
            if "credentials" in kw and kw["credentials"] is not None:
                raw_creds = kw.pop("credentials")
                cred_email = str(raw_creds.get("email") or "").strip() if isinstance(raw_creds, dict) else ""
                cred_pw = str(raw_creds.get("password") or "") if isinstance(raw_creds, dict) else ""
                cred_otp_url = str(raw_creds.get("otp_url") or "").strip() if isinstance(raw_creds, dict) else ""
                cred_email_otp = bool(raw_creds.get("email_otp")) if isinstance(raw_creds, dict) else False
                if cred_email and (cred_pw or cred_otp_url or cred_email_otp):
                    cred_doc = {
                        "email": cred_email,
                        "password": cred_pw,
                        "totp_secret": str(raw_creds.get("totp_secret") or "").strip(),
                    }
                    if cred_otp_url:
                        cred_doc["otp_url"] = cred_otp_url
                    if cred_email_otp:
                        cred_doc["email_otp"] = True
                    a["credentials"] = cred_doc
                else:
                    a.pop("credentials", None)
            for k, v in kw.items():
                if v is not None or k == "ok":
                    a[k] = v
            if "block_reason" not in kw and (
                kw.get("ok") is True or ("cookies" in kw and kw.get("ok") is None)
            ):
                a["block_reason"] = ""
            if "quota" in kw and kw["quota"] is not None:
                self._apply_quota_reset_signals(a, old_quota, kw["quota"], int(time.time()))
            if "proxy" in kw and kw["proxy"] is not None:
                self._clear_region_cooldown_on_proxy_change(a, old_proxy, kw["proxy"], kw, int(time.time()))
            if "cookies_exp" in kw and kw["cookies_exp"] is not None:
                ce = a["cookies_exp"]
                if _is_pos(ce.get("hatch_vml")):
                    a["expiry_anchor"] = None
                elif not a.get("expiry_anchor"):
                    a["expiry_anchor"] = int(time.time())
                a["expires_at"] = account_expiry(
                    ce, a.get("expiry_anchor") or a.get("created_at"))
            self._index_account(a)
            if debounced:
                self._mark_account_dirty_locked(aid)
                return a
            self._account_seq_gen += 1
            dirty_seq = self._account_seq_gen
            self._account_dirty_seq.pop(aid, None)
            self._dirty_account_ids.discard(aid)
            acc_seq = self._account_seq.get(aid, len(self.accounts))
            payload = json.dumps(a, ensure_ascii=False, separators=(",", ":"))
        with self._db_lock, self._db:
            self._db.execute(
                "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                (aid, acc_seq, payload),
            )
            self._persisted_account_seq[aid] = dirty_seq
        self._write_accounts_backup()
        return a

    def update_quota(self, aid: str, quota: dict) -> dict | None:
        """Update cached quota with coalesced SQLite persistence (avoids disk fsync under _LOCK)."""
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return None
            old_quota = a.get("quota")
            a["quota"] = quota
            self._apply_quota_reset_signals(a, old_quota, quota, int(time.time()))
            self._index_account(a)
            self._mark_account_dirty_locked(aid)
            return a

    def bulk_update_accounts(self, updates: list[tuple[str, dict]]) -> None:
        """Apply many account field updates in one SQLite transaction and one backup write outside _LOCK."""
        if not updates:
            return
        rows: list[tuple[str, int, str]] = []
        applied_seqs: list[tuple[str, int]] = []
        backup_raw: str | None = None
        with _LOCK:
            self._ensure_index()
            dirty: set[str] = set()
            now_ts = int(time.time())
            for aid, kw in updates:
                a = self._accounts_by_id.get(aid)
                if not a:
                    continue
                old_quota = a.get("quota") if "quota" in kw and kw["quota"] is not None else None
                old_proxy = dict(a.get("proxy") or {}) if "proxy" in kw and kw["proxy"] is not None else None
                for k, v in kw.items():
                    if v is not None or k == "ok":
                        a[k] = v
                if "quota" in kw and kw["quota"] is not None:
                    self._apply_quota_reset_signals(a, old_quota, kw["quota"], now_ts)
                if "proxy" in kw and kw["proxy"] is not None:
                    self._clear_region_cooldown_on_proxy_change(a, old_proxy, kw["proxy"], kw, now_ts)
                self._index_account(a, now=now_ts)
                dirty.add(aid)
            if dirty:
                for aid in dirty:
                    acc = self._accounts_by_id.get(aid)
                    if acc is None:
                        continue
                    self._account_seq_gen += 1
                    dseq = self._account_seq_gen
                    self._account_dirty_seq.pop(aid, None)
                    self._dirty_account_ids.discard(aid)
                    rows.append((aid, self._account_seq.get(aid, 0), json.dumps(acc, ensure_ascii=False, separators=(",", ":"))))
                    applied_seqs.append((aid, dseq))
        if rows:
            with self._db_lock, self._db:
                self._db.executemany(
                    "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                    rows,
                )
                for aid, dseq in applied_seqs:
                    self._persisted_account_seq[aid] = dseq
            self._write_accounts_backup()

    def stats(self) -> dict:
        with _LOCK:
            accs = list(self.accounts)
        now = int(time.time())
        total = len(accs)
        enabled = bad = blocked = healthy = expiring = expired = 0
        expiring_horizon = now + 3 * 86400
        for a in accs:
            if not a.get("enabled", True):
                continue
            enabled += 1
            ok = a.get("ok")
            if ok is True:
                healthy += 1
            elif ok is False:
                bad += 1
                if self._is_hard_blocked(a):
                    blocked += 1
            exp = a.get("expires_at")
            if exp:
                if exp <= now:
                    expired += 1
                if exp < expiring_horizon:
                    expiring += 1
        return {"total": total, "enabled": enabled, "disabled": total - enabled,
                "healthy": healthy, "error": bad, "blocked": blocked,
                "expiring": expiring, "expired": expired}

    def quota_snapshot(self, limit: int = 50) -> dict:
        """Return pool counts and a bounded account slice under lock."""
        cap = max(1, min(int(limit or 50), 200))
        with _LOCK:
            total = len(self.accounts)
            enabled = sum(1 for a in self.accounts if a.get("enabled", True) and a.get("cookies"))
            healthy = sum(1 for a in self.accounts if a.get("enabled", True) and a.get("cookies") and a.get("ok") is True)
            sample = [
                {
                    "id": a.get("id"),
                    "label": a.get("label"),
                    "enabled": a.get("enabled", True),
                    "ok": a.get("ok"),
                    "quota": a.get("quota"),
                }
                for a in self.accounts[:cap]
            ]
        return {
            "total": total,
            "enabled": enabled,
            "healthy": healthy,
            "truncated": total > len(sample),
            "accounts": sample,
        }

    # ---------- Tasks ----------
    @staticmethod
    def _task_bucket(kind: str | None) -> str:
        return "video" if kind == "video" else "image"

    def _rebuild_task_index(self) -> None:
        active = {"image": 0, "video": 0}
        queued = {"image": 0, "video": 0}
        finished = 0
        img_keys: dict[str, str] = {}
        for tid, t in self.tasks.items():
            if not isinstance(t, dict):
                continue
            st = t.get("status")
            bucket = self._task_bucket(t.get("kind"))
            if st in ("queued", "processing"):
                active[bucket] += 1
                if st == "queued":
                    queued[bucket] += 1
            else:
                finished += 1
            ikey = t.get("image_request_key")
            if ikey:
                img_keys[ikey] = tid
        self._active_task_counts = active
        self._queued_task_counts = queued
        self._finished_task_count = finished
        self._image_key_index = img_keys
        self._tasks_dict_ref = self.tasks
        self._tasks_len_snap = len(self.tasks)

    def _ensure_task_index(self) -> None:
        if self._tasks_dict_ref is not self.tasks or len(self.tasks) != self._tasks_len_snap:
            self._rebuild_task_index()

    def _task_index_add(self, tid: str, t: dict) -> None:
        st = t.get("status")
        bucket = self._task_bucket(t.get("kind"))
        if st in ("queued", "processing"):
            self._active_task_counts[bucket] += 1
            if st == "queued":
                self._queued_task_counts[bucket] += 1
        else:
            self._finished_task_count += 1
        ikey = t.get("image_request_key")
        if ikey:
            self._image_key_index[ikey] = tid

    def _task_index_remove(self, tid: str, t: dict) -> None:
        st = t.get("status")
        bucket = self._task_bucket(t.get("kind"))
        if st in ("queued", "processing"):
            self._active_task_counts[bucket] = max(0, self._active_task_counts[bucket] - 1)
            if st == "queued":
                self._queued_task_counts[bucket] = max(0, self._queued_task_counts[bucket] - 1)
        else:
            self._finished_task_count = max(0, self._finished_task_count - 1)
        ikey = t.get("image_request_key")
        if ikey and self._image_key_index.get(ikey) == tid:
            self._image_key_index.pop(ikey, None)

    def _mark_task_dirty_locked(self, tid: str) -> int:
        self._task_seq_gen += 1
        seq = self._task_seq_gen
        self._task_dirty_seq[tid] = seq
        self._task_delete_seq.pop(tid, None)
        self._dirty_task_ids.add(tid)
        return seq

    def _mark_tasks_deleted_locked(self, tids: list[str]) -> None:
        for tid in tids:
            self._task_seq_gen += 1
            self._task_delete_seq[tid] = self._task_seq_gen
            self._task_dirty_seq.pop(tid, None)
            self._dirty_task_ids.discard(tid)

    def _ensure_task_flusher(self) -> None:
        if self._task_flusher_started:
            return
        self._task_flusher_started = True
        ref = weakref.ref(self)
        wake = self._task_flush_event

        def _loop():
            while True:
                st = ref()
                if st is None:
                    return
                interval = max(0.02, float(getattr(st, "_task_flush_interval", 0.2)))
                del st
                wake.wait(timeout=interval)
                wake.clear()
                st = ref()
                if st is None:
                    return
                try:
                    st._flush_pending_tasks_once()
                    acc_interval = max(0.05, float(getattr(st, "_account_flush_interval", 0.5)))
                    now_m = time.monotonic()
                    if (
                        len(st._account_dirty_seq) >= int(getattr(st, "_account_flush_batch_size", 2000))
                        or (now_m - st._last_acc_use_write) >= acc_interval
                    ):
                        st._flush_pending_accounts_once()
                except sqlite3.ProgrammingError:
                    return
                except Exception as exc:  # noqa: BLE001
                    log.warning("Background store flush error: %s", exc)
                del st

        threading.Thread(target=_loop, name="store-task-flusher", daemon=True).start()

    def _flush_pending_tasks_once(self) -> int:
        with _LOCK:
            if not self._task_dirty_seq and not self._task_delete_seq:
                return 0
            upsert_items: list[tuple[str, int, str, int, int, str]] = []
            for tid, seq in list(self._task_dirty_seq.items()):
                t = self.tasks.get(tid)
                if not isinstance(t, dict):
                    self._task_dirty_seq.pop(tid, None)
                    self._dirty_task_ids.discard(tid)
                    continue
                upsert_items.append((
                    tid,
                    seq,
                    str(t.get("status") or ""),
                    int(t.get("created_at") or 0),
                    int(t.get("updated_at") or 0),
                    json.dumps(t, ensure_ascii=False, separators=(",", ":")),
                ))
            delete_items = list(self._task_delete_seq.items())
            seq_horizon = self._task_seq_gen

        if not upsert_items and not delete_items:
            return 0

        committed = 0
        with self._db_lock:
            if self._db is None:
                return 0
            sql_upserts = []
            applied_upserts: list[tuple[str, int]] = []
            for tid, seq, status, created_at, updated_at, payload in upsert_items:
                if seq > self._persisted_task_seq.get(tid, 0):
                    sql_upserts.append((tid, status, created_at, updated_at, payload))
                    applied_upserts.append((tid, seq))
            sql_deletes = []
            applied_deletes: list[tuple[str, int]] = []
            for tid, seq in delete_items:
                if seq > self._persisted_task_seq.get(tid, 0):
                    sql_deletes.append((tid,))
                    applied_deletes.append((tid, seq))
            if sql_upserts or sql_deletes:
                with self._db:
                    if sql_upserts:
                        self._db.executemany(
                            "INSERT INTO tasks (id, status, created_at, updated_at, payload) VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at, payload=excluded.payload",
                            sql_upserts,
                        )
                    if sql_deletes:
                        self._db.executemany("DELETE FROM tasks WHERE id = ?", sql_deletes)
                for tid, seq in applied_upserts:
                    self._persisted_task_seq[tid] = seq
                for tid, seq in applied_deletes:
                    self._persisted_task_seq[tid] = seq
                self._task_flush_tx_count += 1
                committed = len(applied_upserts) + len(applied_deletes)
                if len(self._persisted_task_seq) > 50000:
                    cutoff = seq_horizon - 10000
                    self._persisted_task_seq = {
                        k: v for k, v in self._persisted_task_seq.items() if v >= cutoff
                    }

        with _LOCK:
            for tid, seq, *_ in upsert_items:
                if self._task_dirty_seq.get(tid, 0) <= seq:
                    self._task_dirty_seq.pop(tid, None)
                    self._dirty_task_ids.discard(tid)
            for tid, seq in delete_items:
                if self._task_delete_seq.get(tid, 0) <= seq:
                    self._task_delete_seq.pop(tid, None)
            self._last_task_disk_write = time.monotonic()
        return committed

    def active_task_count(self, kind: str | None = None) -> int:
        with _LOCK:
            self._ensure_task_index()
            if kind is None:
                return self._active_task_counts["image"] + self._active_task_counts["video"]
            return self._active_task_counts[self._task_bucket(kind)]

    def queued_task_counts(self) -> tuple[int, int]:
        with _LOCK:
            self._ensure_task_index()
            return self._queued_task_counts["image"], self._queued_task_counts["video"]

    def find_task_by_image_key(self, key_hash: str | None) -> dict | None:
        if not key_hash:
            return None
        with _LOCK:
            self._ensure_task_index()
            tid = self._image_key_index.get(key_hash)
            if tid:
                t = self.tasks.get(tid)
                if isinstance(t, dict) and t.get("image_request_key") == key_hash:
                    return t
                self._rebuild_task_index()
                tid = self._image_key_index.get(key_hash)
                return self.tasks.get(tid) if tid else None
            return None

    def _prune_tasks(self, force: bool = False) -> list[str]:
        """Keep all queued/processing tasks and only the newest max_tasks finished records.
        Uses 10% hysteresis slack on steady-state creates so pruning runs in batches instead of sorting every task."""
        max_keep = max(50, int(getattr(self.cfg, "max_tasks", 500) or 500))
        slack = 0 if force else max(10, min(2000, max_keep // 10))
        if self._finished_task_count <= (max_keep + slack):
            return []
        finished = [
            (k, t) for k, t in self.tasks.items()
            if isinstance(t, dict) and t.get("status") not in ("queued", "processing")
        ]
        if len(finished) <= max_keep:
            self._finished_task_count = len(finished)
            return []
        finished.sort(
            key=lambda kv: (kv[1].get("created_at") or 0, kv[1].get("updated_at") or 0),
            reverse=True,
        )
        drop = [k for k, _ in finished[max_keep:]]
        for k in drop:
            removed = self.tasks.pop(k, None)
            if isinstance(removed, dict):
                self._task_index_remove(k, removed)
        self._tasks_len_snap = len(self.tasks)
        return drop

    def create_task(self, kind: str, prompt: str, **extra) -> dict:
        with _LOCK:
            self._ensure_task_index()
            tid = "task_" + uuid.uuid4().hex[:20]
            now = int(time.time())
            t = {"id": tid, "object": "task", "kind": kind, "prompt": prompt,
                 "status": "queued", "created_at": now,
                 "updated_at": now, "result": None, "error": None}
            if extra:
                t.update(extra)
            self.tasks[tid] = t
            self._task_index_add(tid, t)
            self._tasks_len_snap = len(self.tasks)
            self._mark_task_dirty_locked(tid)
            dropped = self._prune_tasks()
            if dropped:
                self._mark_tasks_deleted_locked(dropped)
            self._ensure_task_flusher()
            if (len(self._task_dirty_seq) + len(self._task_delete_seq)) >= self._task_flush_batch_size:
                self._task_flush_event.set()
            return t

    def update_task(self, tid: str, **kw):
        with _LOCK:
            self._ensure_task_index()
            t = self.tasks.get(tid)
            if not t:
                return None
            idx_changed = (
                ("status" in kw and kw["status"] != t.get("status"))
                or ("kind" in kw and kw["kind"] != t.get("kind"))
                or ("image_request_key" in kw and kw["image_request_key"] != t.get("image_request_key"))
            )
            if idx_changed:
                self._task_index_remove(tid, t)
            t.update(kw)
            t["updated_at"] = int(time.time())
            if idx_changed:
                self._task_index_add(tid, t)
            self._mark_task_dirty_locked(tid)
            self._ensure_task_flusher()
            if len(self._task_dirty_seq) >= self._task_flush_batch_size:
                self._task_flush_event.set()
            return t

    def snapshot_tasks(self) -> list[dict]:
        with _LOCK:
            return list(self.tasks.values())

    def get_task(self, tid: str) -> dict | None:
        with _LOCK:
            return self.tasks.get(tid)

    def list_tasks(self, limit: int = 50) -> list[dict]:
        with _LOCK:
            items = sorted(self.tasks.values(),
                           key=lambda t: t.get("created_at") or 0, reverse=True)
            return items[:limit]

    @staticmethod
    def _norm_task_status(st: str | None) -> str:
        if st in ("completed", "succeeded"):
            return "succeeded"
        if st in ("processing", "running"):
            return "processing"
        if st in ("queued", "pending"):
            return "queued"
        if st in ("failed", "error"):
            return "failed"
        return str(st or "")

    def query_tasks(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        q: str = "",
        status: str = "",
        kind: str = "",
        from_ts: float | None = None,
        to_ts: float | None = None,
        sort_desc: bool = True,
    ) -> dict:
        cap = max(1, min(int(limit or 50), 2000))
        off = max(0, int(offset or 0))
        q_norm = (q or "").strip().lower()
        st_raw = (status or "").strip().lower()
        status_norm = "" if st_raw in ("", "all") else self._norm_task_status(st_raw)
        kind_raw = (kind or "").strip().lower()
        kind_norm = "" if kind_raw in ("", "all") else kind_raw

        # Snapshot pointers under lock so filtering and sorting never block task writes.
        with _LOCK:
            raw_tasks = [t for t in self.tasks.values() if isinstance(t, dict)]
            acc_labels = {
                aid: str(a.get("label") or "")
                for aid, a in self._accounts_by_id.items()
                if isinstance(a, dict)
            }

        succeeded = processing = queued = failed = 0
        matched: list[tuple[float, str, dict]] = []
        for t in raw_tasks:
            norm_st = self._norm_task_status(t.get("status"))
            if norm_st == "succeeded":
                succeeded += 1
            elif norm_st == "processing":
                processing += 1
            elif norm_st == "queued":
                queued += 1
            elif norm_st == "failed":
                failed += 1

            if status_norm and norm_st != status_norm:
                continue
            if kind_norm and str(t.get("kind") or "").lower() != kind_norm:
                continue
            created_at = t.get("created_at") or 0
            if from_ts is not None and created_at < from_ts:
                continue
            if to_ts is not None and created_at > to_ts:
                continue
            if q_norm:
                acc_id = str(t.get("account") or "")
                hay = f"{t.get('id') or ''} {t.get('prompt') or ''} {acc_id} {acc_labels.get(acc_id, '')} {t.get('error') or ''}".lower()
                if q_norm not in hay:
                    continue
            matched.append((created_at, str(t.get("id") or ""), t))

        matched.sort(key=lambda row: (row[0], row[1]), reverse=sort_desc)
        selected = matched[off : off + cap]
        with _LOCK:
            page_items = [dict(row[2]) for row in selected]
        total_all = len(raw_tasks)
        return {
            "tasks": page_items,
            "total": total_all,
            "filtered": len(matched),
            "offset": off,
            "limit": cap,
            "stats": {
                "total": total_all,
                "succeeded": succeeded,
                "processing": processing,
                "queued": queued,
                "failed": failed,
            },
        }

    def delete_task(self, tid: str) -> bool:
        with _LOCK:
            self._ensure_task_index()
            removed = self.tasks.pop(tid, None)
            if removed is not None:
                if isinstance(removed, dict):
                    self._task_index_remove(tid, removed)
                self._tasks_len_snap = len(self.tasks)
                self._task_seq_gen += 1
                seq = self._task_seq_gen
                self._task_dirty_seq.pop(tid, None)
                self._task_delete_seq.pop(tid, None)
                self._dirty_task_ids.discard(tid)
                with self._db_lock:
                    self._db_delete_tasks([tid])
                    self._persisted_task_seq[tid] = seq
                return True
            return False

    def clear_tasks(self, keep: int = 0) -> int:
        with _LOCK:
            items = sorted(self.tasks.values(),
                           key=lambda t: t.get("created_at") or 0, reverse=True)
            keep_ids = {t["id"] for t in items[:keep]}
            drop_ids = [k for k in self.tasks if k not in keep_ids]
            self.tasks = {k: v for k, v in self.tasks.items() if k in keep_ids}
            self._rebuild_task_index()
            self._dirty_task_ids.intersection_update(keep_ids)
            del_seqs = []
            for tid in drop_ids:
                self._task_seq_gen += 1
                del_seqs.append((tid, self._task_seq_gen))
                self._task_dirty_seq.pop(tid, None)
                self._task_delete_seq.pop(tid, None)
            with self._db_lock:
                self._db_delete_tasks(drop_ids)
                for tid, seq in del_seqs:
                    self._persisted_task_seq[tid] = seq
            return len(drop_ids)
