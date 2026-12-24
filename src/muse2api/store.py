"""账号池与任务存储（SQLite WAL 增量落盘，兼容旧 JSON 自动迁移）。"""
from __future__ import annotations

from collections import deque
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

from muse2api.proxy import public_proxy

log = logging.getLogger("muse2api")
_LOCK = threading.RLock()

# 登录会话存在性检查；可用性仍须经上游认证（与 engine 一致）
# hatch_vml 是可选工作区令牌，缺失不能据此拒绝会话导入
ESSENTIAL_COOKIES = ("hatch_sess",)
ONE_TAP_COOKIE = "__Host-hatch_one_tap"
DEVICE_COOKIE = "hatch_native_auth_device"

# 登录态瞬时握手 cookie（仅在 /api/auth/native/* 10 分钟窗口内使用，落盘保存会残留负有效期垃圾）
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

# One-Tap 静默免密续签提前量：
#   - hatch_sess 寿命 30 天（/api/session 仅续签 48h hatch_vml，不延长 hatch_sess），剩 <15 天提前续签
#   - hatch_native_auth_device 寿命 30 天，剩 <15 天提前续签
#   - __Host-hatch_one_tap 寿命 90 天，剩 <30 天提前续签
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
    """清理瞬时认证握手 cookie 与无效过期时间戳，保留有效业务及免密续签凭据。"""
    ck = {k: v for k, v in (cookies or {}).items()
          if v and k not in EPHEMERAL_AUTH_COOKIES}
    ce = {k: int(v) for k, v in (cookies_exp or {}).items()
          if _is_pos(v) and k not in EPHEMERAL_AUTH_COOKIES}
    return ck, ce


def needs_one_tap_renewal(cookies: dict | None,
                          cookies_exp: dict | None = None,
                          now: float | None = None) -> bool:
    """判断账号是否具备 __Host-hatch_one_tap 且已进入静默免密续签窗口。"""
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


# hatch_vml 固定约 2 天（由 /api/session 续签），hatch_sess 固定 30 天（由 One-Tap 免密续签）。
# 账号实际可用截止时间取决于两者中较早到期的一条，避免 hatch_sess 临期时仍虚报「剩 48 小时」。
VML_TTL = 2 * 86400


def min_expiry(cookies_exp: dict | None) -> int | None:
    """核心 cookie 里最早过期的那个（通用兜底，不区分哪条决定寿命）。"""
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
    """账号实际失效时间。

    优先级：
      1) hatch_vml 的真实 expires（最准）；
      2) 拿不到就用 base_ts(导入/同步时刻) + VML_TTL 估算 —— 因为寿命就是 2 天；
      3) 都没有再退回核心 cookie 最早过期。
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
        self._last_task_disk_write = 0.0
        self._last_acc_use_write = 0.0
        self._dirty_account_ids: set[str] = set()
        self._dirty_task_ids: set[str] = set()
        self._db_path = getattr(cfg, "sqlite_path", "") or os.path.join(cfg.data_dir, "muse2api.db")
        self._accounts_backup_path = f"{os.path.splitext(self._db_path)[0]}.accounts.backup.json"
        self._db: sqlite3.Connection | None = None
        self._journal_mode: str = "DELETE"

        # Indexed account pool structures for O(1) lookup and O(log N) selection at 100k+ accounts.
        self._accounts_by_id: dict[str, dict] = {}
        self._account_seq: dict[str, int] = {}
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
        self._image_gen: dict[str, int] = {}
        self._video_gen: dict[str, int] = {}
        self._video_ts_deque: dict[str, deque[int]] = {}
        self._video_7d_deque: dict[str, deque[int]] = {}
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
            self.tasks: dict[str, dict] = {r[0]: json.loads(r[1]) for r in task_rows}
            if "tasks_imported" not in meta_keys:
                with self._db:
                    self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('tasks_imported', '1')")
        else:
            self.tasks = _read(cfg.tasks_file, {})
            if self.tasks:
                self._db_upsert_tasks(self.tasks.values())
            with self._db:
                self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('tasks_imported', '1')")

        self.seed_video_history_from_tasks()
        self._rebuild_account_index()
        dropped = self._prune_tasks()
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
            q = acc.get("quota") if isinstance(acc.get("quota"), dict) else {}
            snap = self._small_pool_snap.get(aid)
            cur = (
                bool(acc.get("enabled", True)),
                bool(acc.get("video_enabled", True)),
                bool(acc.get("cookies")),
                acc.get("ok"),
                float(acc.get("last_used") or 0.0),
                int(acc.get("use_count") or 0),
                int(acc.get("video_cooldown_until") or 0),
                int(acc.get("video_quota_streak") or 0),
                len(raw_ts),
                raw_ts[0] if raw_ts else 0,
                raw_ts[-1] if raw_ts else 0,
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
    def _video_heap_key(cls, acc: dict, v24: int, v7d: int, seq: int, gen: int, now: float) -> tuple:
        """Rank video accounts solely by video's own rolling 7d + 24h limits.

        Completely decoupled from Image/Chat weekly token quota so Image/Chat
        limits never cross-block or penalize Video selection (and vice versa).
        """
        q_streak = int(acc.get("video_quota_streak") or 0)
        high_24h = 1 if v24 >= cls.VIDEO_24H_EXPIRING_CAP else 0
        return (
            q_streak,
            high_24h,
            v7d,
            v24,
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
        self._video_7d_expiry_heap = []
        self._image_gen = {}
        self._video_gen = {}
        self._video_ts_deque = {}
        self._video_7d_deque = {}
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

        if acc.get("enabled", True):
            self._enabled_ids.add(aid)

        if not (acc.get("enabled", True) and acc.get("cookies")):
            self._video_ts_deque.pop(aid, None)
            self._video_7d_deque.pop(aid, None)
            return

        self._live_ids.add(aid)
        seq = self._account_seq.get(aid, 0)

        q = acc.get("quota")
        if isinstance(q, dict) and q.get("found"):
            w_reset = int(q.get("weekly_reset_at") or 0)
            if w_reset > cur_int:
                self._quota_reset_at[aid] = w_reset
                heapq.heappush(self._quota_reset_heap, (w_reset, aid))
                exp_at = w_reset - self.WEEKLY_EXPIRING_SOON_SEC
                if exp_at > cur_int:
                    self._quota_expiring_at[aid] = exp_at
                    heapq.heappush(self._quota_expiring_heap, (exp_at, aid))

        if acc.get("ok") is False:
            self._unhealthy_ids.add(aid)
            heapq.heappush(self._image_unhealthy_heap, self._image_heap_key(acc, seq, img_gen, cur))
            self._video_ts_deque.pop(aid, None)
            self._video_7d_deque.pop(aid, None)
            return

        self._healthy_ids.add(aid)
        heapq.heappush(self._image_healthy_heap, self._image_heap_key(acc, seq, img_gen, cur))

        vts_7d = self._prune_video_ts_7d(acc, cur)
        if len(vts_7d) != len(acc.get("video_timestamps") or []):
            acc["video_timestamps"] = vts_7d
        cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
        dq7 = deque(vts_7d)
        dq24 = deque(t for t in vts_7d if t > cutoff_24h)
        self._video_7d_deque[aid] = dq7
        self._video_ts_deque[aid] = dq24
        if dq24:
            heapq.heappush(self._video_expiry_heap, (dq24[0] + self.VIDEO_WINDOW_SEC, aid))
        if dq7:
            heapq.heappush(self._video_7d_expiry_heap, (dq7[0] + self.VIDEO_7D_WINDOW_SEC, aid))

        if not acc.get("video_enabled", True):
            return

        cool_until = int(acc.get("video_cooldown_until") or 0)
        if cool_until > cur:
            self._video_cooling_until[aid] = cool_until
            heapq.heappush(self._video_cooling_heap, (cool_until, aid))
        else:
            self._video_ready_ids.add(aid)
            heapq.heappush(self._video_ready_heap, self._video_heap_key(acc, len(dq24), len(dq7), seq, vid_gen, cur))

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
                cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
                cutoff_7d = cur_int - self.VIDEO_7D_WINDOW_SEC
                dq7 = self._video_7d_deque.get(aid)
                if dq7 is None:
                    dq7 = deque(self._prune_video_ts_7d(acc, cur_int))
                    self._video_7d_deque[aid] = dq7
                else:
                    while dq7 and dq7[0] <= cutoff_7d:
                        dq7.popleft()
                dq24 = self._video_ts_deque.get(aid)
                if dq24 is None:
                    dq24 = deque(t for t in dq7 if t > cutoff_24h)
                    self._video_ts_deque[aid] = dq24
                else:
                    while dq24 and dq24[0] <= cutoff_24h:
                        dq24.popleft()
                if dq24:
                    heapq.heappush(self._video_expiry_heap, (dq24[0] + self.VIDEO_WINDOW_SEC, aid))
                if dq7:
                    heapq.heappush(self._video_7d_expiry_heap, (dq7[0] + self.VIDEO_7D_WINDOW_SEC, aid))
                vid_gen = self._video_gen.get(aid, 0) + 1
                self._video_gen[aid] = vid_gen
                self._video_ready_ids.add(aid)
                seq = self._account_seq.get(aid, 0)
                heapq.heappush(self._video_ready_heap, self._video_heap_key(acc, len(dq24), len(dq7), seq, vid_gen, now))

        # Expire old 24h video timestamps in amortized O(log N).
        cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
        while self._video_expiry_heap and self._video_expiry_heap[0][0] <= cur_int:
            _, aid = heapq.heappop(self._video_expiry_heap)
            dq24 = self._video_ts_deque.get(aid)
            if not dq24:
                continue
            changed = False
            while dq24 and dq24[0] <= cutoff_24h:
                dq24.popleft()
                changed = True
            if dq24:
                heapq.heappush(self._video_expiry_heap, (dq24[0] + self.VIDEO_WINDOW_SEC, aid))
            if changed and aid in self._video_ready_ids:
                acc = self._accounts_by_id.get(aid)
                if acc is not None:
                    dq7 = self._video_7d_deque.get(aid)
                    v7d = len(dq7) if dq7 is not None else len(self._prune_video_ts_7d(acc, cur_int))
                    vid_gen = self._video_gen.get(aid, 0) + 1
                    self._video_gen[aid] = vid_gen
                    seq = self._account_seq.get(aid, 0)
                    heapq.heappush(self._video_ready_heap, self._video_heap_key(acc, len(dq24), v7d, seq, vid_gen, now))

        # Expire old 7d video timestamps in amortized O(log N).
        cutoff_7d = cur_int - self.VIDEO_7D_WINDOW_SEC
        while self._video_7d_expiry_heap and self._video_7d_expiry_heap[0][0] <= cur_int:
            _, aid = heapq.heappop(self._video_7d_expiry_heap)
            dq7 = self._video_7d_deque.get(aid)
            if not dq7:
                continue
            changed = False
            while dq7 and dq7[0] <= cutoff_7d:
                dq7.popleft()
                changed = True
            if dq7:
                heapq.heappush(self._video_7d_expiry_heap, (dq7[0] + self.VIDEO_7D_WINDOW_SEC, aid))
            if changed and aid in self._video_ready_ids:
                acc = self._accounts_by_id.get(aid)
                if acc is not None:
                    acc["video_timestamps"] = list(dq7)
                    dq24 = self._video_ts_deque.get(aid)
                    v24 = len(dq24) if dq24 is not None else len(self._prune_video_ts(acc, cur_int))
                    vid_gen = self._video_gen.get(aid, 0) + 1
                    self._video_gen[aid] = vid_gen
                    seq = self._account_seq.get(aid, 0)
                    heapq.heappush(self._video_ready_heap, self._video_heap_key(acc, v24, len(dq7), seq, vid_gen, now))

    def _compact_heaps_if_needed(self) -> None:
        limit = max(256, len(self.accounts) * 4)
        if (len(self._image_healthy_heap) > limit
                or len(self._image_unhealthy_heap) > limit
                or len(self._video_ready_heap) > limit
                or len(self._quota_reset_heap) > limit
                or len(self._quota_expiring_heap) > limit
                or len(self._video_expiry_heap) > limit
                or len(self._video_7d_expiry_heap) > limit):
            self._rebuild_account_index()

    def _is_entry_live(self, aid: str, acc: dict, expected_gen: int, *, need_healthy: bool | None, need_video_ready: bool, now: float) -> bool:
        gen_map = self._video_gen if need_video_ready else self._image_gen
        if gen_map.get(aid) != expected_gen:
            return False
        if not (acc.get("enabled", True) and acc.get("cookies")):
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
        cutoff_24h = cur_int - self.VIDEO_WINDOW_SEC
        cutoff_7d = cur_int - self.VIDEO_7D_WINDOW_SEC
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
                dq7 = self._video_7d_deque.get(aid)
                dq24 = self._video_ts_deque.get(aid)
                raw_ts = acc.get("video_timestamps")
                # Keep O(1) deques in sync; detect direct test mutations to raw_ts cheaply.
                if dq7 is None or dq24 is None or (raw_ts is not None and len(raw_ts) != len(dq7)):
                    vts_7d = self._prune_video_ts_7d(acc, cur_int)
                    acc["video_timestamps"] = vts_7d
                    dq7 = deque(vts_7d)
                    dq24 = deque(t for t in vts_7d if t > cutoff_24h)
                    self._video_7d_deque[aid] = dq7
                    self._video_ts_deque[aid] = dq24
                else:
                    while dq7 and dq7[0] <= cutoff_7d:
                        dq7.popleft()
                    while dq24 and dq24[0] <= cutoff_24h:
                        dq24.popleft()
                cur_key = self._video_heap_key(acc, len(dq24), len(dq7), seq, gen, now)
                if cur_key != entry:
                    new_gen = self._video_gen.get(aid, 0) + 1
                    self._video_gen[aid] = new_gen
                    heapq.heappush(heap, self._video_heap_key(acc, len(dq24), len(dq7), seq, new_gen, now))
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

    def _db_upsert_account(self, acc: dict, seq: int | None = None):
        if seq is None:
            seq = self._account_seq.get(acc.get("id", ""))
            if seq is None:
                seq = len(self.accounts)
        payload = json.dumps(acc, ensure_ascii=False, separators=(",", ":"))
        with self._db:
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
        with self._db:
            self._db.executemany(
                "INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload",
                rows,
            )

    def _db_replace_all_accounts(self):
        with self._db:
            self._db.execute("DELETE FROM accounts")
            rows = [
                (a["id"], idx, json.dumps(a, ensure_ascii=False, separators=(",", ":")))
                for idx, a in enumerate(self.accounts)
            ]
            self._db.executemany("INSERT INTO accounts (id, seq, payload) VALUES (?, ?, ?)", rows)

    def _db_upsert_task(self, t: dict):
        payload = json.dumps(t, ensure_ascii=False, separators=(",", ":"))
        with self._db:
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
        with self._db:
            self._db.executemany(
                "INSERT INTO tasks (id, status, created_at, updated_at, payload) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at, payload=excluded.payload",
                rows,
            )

    def _db_delete_tasks(self, tids: list[str]):
        if not tids:
            return
        with self._db:
            self._db.executemany("DELETE FROM tasks WHERE id = ?", [(tid,) for tid in tids])

    def _write_accounts_backup(self):
        # shortcut: skip JSON mirror above 5000 accounts to avoid O(N) write amplification, upgrade to incremental backup if pool exceeds 5k
        if len(self.accounts) > 5000:
            return
        try:
            _write(self._accounts_backup_path, self.accounts, compact=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to write accounts backup %s: %s", self._accounts_backup_path, exc)

    def flush(self, checkpoint: bool = False):
        """Force-flush any debounced account or task metadata changes to SQLite."""
        with _LOCK:
            if self._dirty_account_ids:
                self._db_upsert_accounts_batch(self._dirty_account_ids)
                self._dirty_account_ids.clear()
                self._last_acc_use_write = time.monotonic()
            if self._dirty_task_ids:
                dirty_tasks = [self.tasks[tid] for tid in self._dirty_task_ids if tid in self.tasks]
                if dirty_tasks:
                    self._db_upsert_tasks(dirty_tasks)
                self._dirty_task_ids.clear()
                self._last_task_disk_write = time.monotonic()
            if checkpoint:
                self._write_accounts_backup()
                if getattr(self, "_journal_mode", "") == "WAL":
                    try:
                        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except Exception:
                        pass

    def _save_accounts(self, debounced: bool = False, account: dict | None = None):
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

    # ---------- 账号 ----------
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
                   "ok": None, "note": "", "synced_at": None}
            seq = len(self.accounts)
            self.accounts.append(acc)
            self._accounts_by_id[aid] = acc
            self._account_seq[aid] = seq
            self._accounts_len_snap = len(self.accounts)
            self._index_account(acc, now=now)
            self._db_upsert_account(acc, seq=seq)
            self._write_accounts_backup()
            return acc

    @staticmethod
    def public_account(account: dict) -> dict:
        item = {k: v for k, v in account.items() if k not in ("cookies", "proxy")}
        item["proxy"] = public_proxy(account.get("proxy"))
        item["cookie_count"] = len(account.get("cookies", {}))
        return item

    def list_accounts(self) -> list[dict]:
        with _LOCK:
            now = int(time.time())
            out = []
            for a in self.accounts:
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
                # 有效期是 hatch_vml 的实测 expires，还是按「2 天寿命」推算的
                item["expires_estimated"] = not _is_pos(ce.get("hatch_vml"))
                vts_7d = self._prune_video_ts_7d(a, now)
                cutoff_24h = now - self.VIDEO_WINDOW_SEC
                vts = [t for t in vts_7d if t > cutoff_24h]
                v_until = int(a.get("video_cooldown_until") or 0)
                item["video_enabled"] = bool(a.get("video_enabled", True))
                item["video_24h_count"] = len(vts)
                item["video_7d_count"] = len(vts_7d)
                item["video_next_slot_at"] = (min(vts) + 86400) if vts else None
                item["video_cooldown_until"] = v_until if v_until > now else None
                item["video_cooldown_left"] = max(0, v_until - now)
                item["video_cooldown_reason"] = (a.get("video_cooldown_reason") or "") if v_until > now else ""
                out.append(item)
            return out

    def delete_account(self, aid: str) -> bool:
        with _LOCK:
            self._ensure_index()
            if aid not in self._accounts_by_id:
                return False
            self.accounts = [a for a in self.accounts if a["id"] != aid]
            self._dirty_account_ids.discard(aid)
            self._rebuild_account_index()
            with self._db:
                self._db.execute("DELETE FROM accounts WHERE id = ?", (aid,))
            self._write_accounts_backup()
            return True

    VIDEO_WINDOW_SEC = 86400
    VIDEO_7D_WINDOW_SEC = 7 * 86400      # Muse's separate rolling 7-day video limit window
    VIDEO_7D_TRACKED_MIN = 15            # enough local 7d video history to trust rolling 7d unlock
    VIDEO_QUOTA_MIN_COOLDOWN = 1800      # minimum 30m cooldown for 24h rolling limit
    VIDEO_QUOTA_MAX_COOLDOWN = 6 * 3600  # max 6h cooldown for 24h rolling limit
    VIDEO_7D_COOLDOWN_STEPS = (6 * 3600, 12 * 3600, 24 * 3600)  # probe steps for rolling 7-day video limit
    VIDEO_QUOTA_BUFFER_SEC = 300         # 5m buffer past oldest rolling timestamp
    VIDEO_TIMEOUT_SHORT_COOLDOWN = 1200  # 20m cooldown on occasional timeout
    VIDEO_TIMEOUT_HIGH_USAGE = 25        # >=25 videos in 24h before timeout suggests quota exhaustion
    WEEKLY_QUOTA_SOFT_PCT = 90           # >=90% weekly token used: deprioritized tier for image/chat
    WEEKLY_QUOTA_HARD_PCT = 98           # >=98% weekly token used: exhausted last-resort tier
    WEEKLY_EXPIRING_SOON_SEC = 36 * 3600 # <=36h to weekly token reset: drain for image/chat before expiry
    VIDEO_24H_EXPIRING_CAP = 18          # stay below rolling 24h cap while balancing 7d video load

    @classmethod
    def _prune_video_ts(cls, acc: dict, now: float | None = None) -> list[int]:
        cur = int(now if now is not None else time.time())
        cutoff = cur - cls.VIDEO_WINDOW_SEC
        raw = acc.get("video_timestamps") or []
        cleaned = sorted(int(x) for x in raw if isinstance(x, (int, float)) and int(x) > cutoff)
        return cleaned

    @classmethod
    def _prune_video_ts_7d(cls, acc: dict, now: float | None = None) -> list[int]:
        cur = int(now if now is not None else time.time())
        cutoff = cur - cls.VIDEO_7D_WINDOW_SEC
        raw = acc.get("video_timestamps") or []
        return sorted(int(x) for x in raw if isinstance(x, (int, float)) and int(x) > cutoff)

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

    def record_video_success(self, aid: str):
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now = int(time.time())
            vts_7d = self._prune_video_ts_7d(a, now)
            vts_7d.append(now)
            a["video_timestamps"] = vts_7d
            a["video_cooldown_until"] = 0
            a["video_cooldown_reason"] = ""
            a["video_quota_streak"] = 0
            a["video_timeout_streak"] = 0
            self._index_account(a, now=now)
            self._db_upsert_account(a)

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
            any(k in low for k in ("quota", "limit", "credits", "usage", "hạn mức", "giới hạn", "cuota", "kuota"))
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
            vts_7d = self._prune_video_ts_7d(a, now)
            a["video_timestamps"] = vts_7d
            cutoff_24h = now - self.VIDEO_WINDOW_SEC
            vts = [t for t in vts_7d if t > cutoff_24h]
            rolling_wake = (min(vts) + self.VIDEO_WINDOW_SEC + self.VIDEO_QUOTA_BUFFER_SEC) if vts else 0
            rolling_7d_wake = (min(vts_7d) + self.VIDEO_7D_WINDOW_SEC + self.VIDEO_QUOTA_BUFFER_SEC) if vts_7d else 0
            short_reason = self._summarize_cooldown_reason(reason, mode)

            if mode == "region":
                until = now + 1800
            elif mode == "quota":
                streak = int(a.get("video_quota_streak") or 0) + 1
                a["video_quota_streak"] = streak
                if short_reason == "7-day video limit reached":
                    esc_7d = self.VIDEO_7D_COOLDOWN_STEPS[min(streak - 1, len(self.VIDEO_7D_COOLDOWN_STEPS) - 1)]
                    if streak == 1 and rolling_7d_wake > now:
                        if rolling_7d_wake - now < esc_7d:
                            until = max(now + self.VIDEO_QUOTA_MIN_COOLDOWN, rolling_7d_wake)
                        elif len(vts_7d) >= self.VIDEO_7D_TRACKED_MIN:
                            until = min(rolling_7d_wake, now + 24 * 3600)
                        else:
                            until = now + esc_7d
                    else:
                        until = now + esc_7d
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
            self._db_upsert_account(a)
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
            a["video_timeout_streak"] = 0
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
            self._db_upsert_account(a)
            return True

    def seed_video_history_from_tasks(self):
        """Seed rolling 7d/24h video timestamps and active cooldown state from task history."""
        with _LOCK:
            now = int(time.time())
            cutoff_7d = now - self.VIDEO_7D_WINDOW_SEC
            cutoff_24h = now - self.VIDEO_WINDOW_SEC
            by_acc_ok: dict[str, list[int]] = {}
            by_acc_latest: dict[str, dict] = {}
            tasks_iter = self.tasks.values() if isinstance(self.tasks, dict) else (self.tasks or [])
            for t in tasks_iter:
                if not isinstance(t, dict) or t.get("kind") != "video":
                    continue
                aid = t.get("account")
                if not aid:
                    continue
                ts = int(t.get("created_at") or 0)
                st = t.get("status")
                if st == "completed" and ts > cutoff_7d:
                    by_acc_ok.setdefault(aid, []).append(ts)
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
                if prev is None or ts > int(prev.get("created_at") or 0):
                    by_acc_latest[aid] = t

            changed = False
            for a in self.accounts:
                aid = a["id"]
                existing = self._prune_video_ts_7d(a, now)
                merged = list(existing)
                for ts in sorted(by_acc_ok.get(aid, [])):
                    if not any(abs(ts - x) <= 5 for x in merged):
                        merged.append(ts)
                merged.sort()
                if merged != (a.get("video_timestamps") or []):
                    a["video_timestamps"] = merged
                    changed = True

                merged_24h = [t for t in merged if t > cutoff_24h]
                latest = by_acc_latest.get(aid)
                if latest and latest.get("status") == "failed":
                    fts = int(latest.get("updated_at") or latest.get("created_at") or 0)
                    cleared_at = int(a.get("video_cooldown_cleared_at") or 0)
                    cur_until = int(a.get("video_cooldown_until") or 0)
                    err_txt = str(latest.get("error") or "")
                    if now - fts <= 6 * 3600 and fts > cleared_at and cur_until <= now:
                        err_low = err_txt.lower()
                        is_quota = any(k in err_low for k in ("quota", "limit reached", "out of credits")) or any(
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
                            rolling_7d_wake = (min(merged) + self.VIDEO_7D_WINDOW_SEC + self.VIDEO_QUOTA_BUFFER_SEC) if merged else 0
                            if is_quota and short_reason == "7-day video limit reached":
                                esc_7d = self.VIDEO_7D_COOLDOWN_STEPS[0]
                                if rolling_7d_wake > now and (rolling_7d_wake - now) < esc_7d:
                                    until = max(now + self.VIDEO_QUOTA_MIN_COOLDOWN, rolling_7d_wake)
                                elif rolling_7d_wake > now and len(merged) >= self.VIDEO_7D_TRACKED_MIN:
                                    until = min(rolling_7d_wake, now + 24 * 3600)
                                else:
                                    until = fts + esc_7d
                            elif rolling_wake > now:
                                until = max(now + self.VIDEO_QUOTA_MIN_COOLDOWN,
                                            min(rolling_wake, now + self.VIDEO_QUOTA_MAX_COOLDOWN))
                            else:
                                until = fts + 2 * 3600
                            if until > now:
                                a["video_cooldown_until"] = int(until)
                                a["video_cooldown_reason"] = short_reason
                                a["video_quota_streak"] = max(1, int(a.get("video_quota_streak") or 0))
                                wake_fmt = "%m-%d %H:%M" if (until - now) >= 18 * 3600 else "%H:%M"
                                wake_str = time.strftime(wake_fmt, time.localtime(until))
                                suffix = f": {short_reason}" if short_reason else ""
                                a["note"] = f"Video cooldown until {wake_str} (24h: {len(merged_24h)}){suffix}"
                                changed = True
            if changed:
                self._db_replace_all_accounts()
                self._rebuild_account_index()

    def pick_account(self, preferred_id: str | None = None, rotate: bool = True,
                     force_rotate: bool = False, exclude_id: str | None = None,
                     exclude_ids: set[str] | list[str] | None = None,
                     record_use: bool = True, kind: str | None = None) -> dict | None:
        """选择可用账号：视频任务自动跳过处于 24h 额度冷却的账号，并优先按 24h 已出片数最少均摊负载。
        使用索引与最小堆实现 O((k + 1) log N) 调度（k 为被排除的忙碌账号数），适配万级/十万级账号池。"""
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
                    if acc is None:
                        acc = self._pop_best_image(self._image_unhealthy_heap, blocked, now, need_healthy=False)
                    # Fallback for legacy exclude_id-only calls when only that single live account exists.
                    if acc is None and exclude_ids is None and exclude_id:
                        fallback_blocked: set[str] = set()
                        acc = (self._pop_best_image(self._image_healthy_heap, fallback_blocked, now, need_healthy=True)
                               or self._pop_best_image(self._image_unhealthy_heap, fallback_blocked, now, need_healthy=False))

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

    def touch_keepalive(self, aid: str, ok: bool | None = True, note: str = ""):
        """ok=None 仅记录未确认的检测；保留上次账号状态、成功保活时间和有效期。"""
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now_ts = int(time.time())
            if ok is not None:
                a["ok"] = ok
            if ok is True:
                a["last_keepalive"] = now_ts
                # ponytail: 只信实际 Cookie 到期时间或原导入锚点，不凭检测成功虚推 48h。
                a["expires_at"] = account_expiry(
                    a.get("cookies_exp"), a.get("expiry_anchor") or a.get("created_at"))
            if note:
                a["note"] = note[:500]
            a["checked_at"] = now_ts
            self._index_account(a, now=now_ts)
            self._db_upsert_account(a)

    def mark(self, aid: str, ok: bool, note: str = ""):
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return
            now_ts = int(time.time())
            a["ok"] = ok
            # Keep active video cooldown note intact when Image/Chat succeeds on the same account.
            if note or not (ok is True and self.is_video_cooling(a, now_ts)):
                a["note"] = note[:500]
            a["checked_at"] = now_ts
            self._index_account(a, now=now_ts)
            self._db_upsert_account(a)

    def get_account(self, aid: str) -> dict | None:
        with _LOCK:
            self._ensure_index()
            return self._accounts_by_id.get(aid)

    def update_account(self, aid: str, **kw) -> dict | None:
        """更新标签 / 启用状态 / cookies / 有效期等；值为 None 的字段跳过。

        传了 cookies_exp 会自动重算 expires_at，不用调用方自己算。
        估算锚点 expiry_anchor 的维护规则（避免有效期被反复虚推）：
          - 读到了 hatch_vml 的真实 expires  -> 清空锚点，直接用真值；
          - 读不到且锚点为空                -> 把锚点钉在当下（只钉一次）；
          - 补入全新会话 cookie（重登）      -> 调用方显式传 expiry_anchor=now 重置。
        """
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return None
            if "cookies" in kw and kw["cookies"] is not None:
                kw["cookies"], _ = clean_auth_cookies(kw["cookies"], None)
            if "cookies_exp" in kw and kw["cookies_exp"] is not None:
                _, kw["cookies_exp"] = clean_auth_cookies(None, kw["cookies_exp"])
            for k, v in kw.items():
                if v is not None or k == "ok":
                    a[k] = v
            if "cookies_exp" in kw and kw["cookies_exp"] is not None:
                ce = a["cookies_exp"]
                if _is_pos(ce.get("hatch_vml")):
                    a["expiry_anchor"] = None
                elif not a.get("expiry_anchor"):
                    a["expiry_anchor"] = int(time.time())
                a["expires_at"] = account_expiry(
                    ce, a.get("expiry_anchor") or a.get("created_at"))
            self._index_account(a)
            self._db_upsert_account(a)
            self._write_accounts_backup()
            return a

    def update_quota(self, aid: str, quota: dict) -> dict | None:
        """Update cached quota with a single-row SQLite upsert (avoids full JSON backup on hot path)."""
        with _LOCK:
            self._ensure_index()
            a = self._accounts_by_id.get(aid)
            if not a:
                return None
            a["quota"] = quota
            self._index_account(a)
            self._db_upsert_account(a)
            return a

    def bulk_update_accounts(self, updates: list[tuple[str, dict]]) -> None:
        """Apply many account field updates in one SQLite transaction and one backup write."""
        if not updates:
            return
        with _LOCK:
            self._ensure_index()
            dirty: set[str] = set()
            for aid, kw in updates:
                a = self._accounts_by_id.get(aid)
                if not a:
                    continue
                for k, v in kw.items():
                    if v is not None or k == "ok":
                        a[k] = v
                self._index_account(a)
                dirty.add(aid)
            if dirty:
                self._db_upsert_accounts_batch(dirty)
                self._write_accounts_backup()

    def stats(self) -> dict:
        with _LOCK:
            now = int(time.time())
            total = len(self.accounts)
            enabled = sum(1 for a in self.accounts if a.get("enabled", True))
            bad = sum(1 for a in self.accounts
                      if a.get("enabled", True) and a.get("ok") is False)
            healthy = sum(1 for a in self.accounts
                          if a.get("enabled", True) and a.get("ok") is True)
            expiring = sum(1 for a in self.accounts
                           if a.get("enabled", True)
                           and a.get("expires_at")
                           and a["expires_at"] - now < 3 * 86400)
            expired = sum(1 for a in self.accounts
                          if a.get("enabled", True)
                          and a.get("expires_at") and a["expires_at"] <= now)
            return {"total": total, "enabled": enabled, "disabled": total - enabled,
                    "healthy": healthy, "error": bad,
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

    # ---------- 任务 ----------
    def _prune_tasks(self) -> list[str]:
        """Keep all queued/processing tasks and only the newest max_tasks finished records."""
        max_keep = max(50, int(getattr(self.cfg, "max_tasks", 500) or 500))
        finished = [
            (k, t) for k, t in self.tasks.items()
            if isinstance(t, dict) and t.get("status") not in ("queued", "processing")
        ]
        if len(finished) <= max_keep:
            return []
        finished.sort(
            key=lambda kv: (kv[1].get("created_at") or 0, kv[1].get("updated_at") or 0),
            reverse=True,
        )
        drop = [k for k, _ in finished[max_keep:]]
        for k in drop:
            self.tasks.pop(k, None)
        return drop

    def create_task(self, kind: str, prompt: str) -> dict:
        with _LOCK:
            tid = "task_" + uuid.uuid4().hex[:20]
            t = {"id": tid, "object": "task", "kind": kind, "prompt": prompt,
                 "status": "queued", "created_at": int(time.time()),
                 "updated_at": int(time.time()), "result": None, "error": None}
            self.tasks[tid] = t
            dropped = self._prune_tasks()
            if dropped:
                self._db_delete_tasks(dropped)
            self._db_upsert_task(t)
            self._last_task_disk_write = time.monotonic()
            return t

    def update_task(self, tid: str, **kw):
        with _LOCK:
            t = self.tasks.get(tid)
            if not t:
                return None
            old_progress = t.get("progress") or 0
            t.update(kw)
            t["updated_at"] = int(time.time())
            progress_only = bool(kw) and set(kw.keys()) <= {"progress", "queue_elapsed"}
            now_mono = time.monotonic()
            new_progress = t.get("progress") or 0
            should_flush = (
                not progress_only
                or abs(float(new_progress) - float(old_progress)) >= 20
                or (now_mono - self._last_task_disk_write) >= 5.0
            )
            if should_flush:
                self._dirty_task_ids.add(tid)
                dirty_tasks = [self.tasks[k] for k in self._dirty_task_ids if k in self.tasks]
                if len(dirty_tasks) == 1:
                    self._db_upsert_task(dirty_tasks[0])
                elif dirty_tasks:
                    self._db_upsert_tasks(dirty_tasks)
                self._dirty_task_ids.clear()
                self._last_task_disk_write = now_mono
            else:
                self._dirty_task_ids.add(tid)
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

    def delete_task(self, tid: str) -> bool:
        with _LOCK:
            if tid in self.tasks:
                del self.tasks[tid]
                self._dirty_task_ids.discard(tid)
                self._db_delete_tasks([tid])
                return True
            return False

    def clear_tasks(self, keep: int = 0) -> int:
        with _LOCK:
            items = sorted(self.tasks.values(),
                           key=lambda t: t.get("created_at") or 0, reverse=True)
            keep_ids = {t["id"] for t in items[:keep]}
            drop_ids = [k for k in self.tasks if k not in keep_ids]
            self.tasks = {k: v for k, v in self.tasks.items() if k in keep_ids}
            self._dirty_task_ids.intersection_update(keep_ids)
            self._db_delete_tasks(drop_ids)
            return len(drop_ids)
