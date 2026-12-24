"""Bounded prefix cache for reusing Muse side-chat sessions across multi-turn requests.

Stores hashes and message counts only (never raw prompts or message content).
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import threading
import time
from typing import Any, Callable


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _strip_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_none(item) for item in value]
    return value


def _normalize_message(msg: Any) -> Any:
    if hasattr(msg, "model_dump"):
        return _strip_none(msg.model_dump(exclude_none=True))
    if isinstance(msg, dict):
        return _strip_none(msg)
    return str(msg)


def prefix_digest(messages: list[Any], header_key: str) -> str:
    normalized = [_normalize_message(m) for m in messages]
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _digest(f"{header_key}\n{payload}")


@dataclass
class ThreadEntry:
    session_id: str
    account_id: str
    header_key: str
    messages_count: int
    prefix_hash: str
    baseline_seq: int = 0
    session_key_hash: str | None = None
    created_at: float = 0.0
    last_used: float = 0.0
    expires_at: float = 0.0
    tool_nonce: str | None = None


class ThreadCache:
    """Thread-safe bounded LRU/TTL cache mapping message prefixes to Muse session IDs."""

    def __init__(
        self,
        max_entries: int = 32,
        ttl_seconds: int = 600,
        now_fn: Callable[[], float] | None = None,
    ):
        self.max_entries = max(1, int(max_entries))
        self.ttl_seconds = max(30, int(ttl_seconds))
        self._now = now_fn or time.time
        self._lock = threading.Lock()
        self._entries: dict[str, ThreadEntry] = {}
        self._in_flight: set[str] = set()

    def _prune_locked(self, now: float) -> list[ThreadEntry]:
        expired: list[ThreadEntry] = []
        for sid in list(self._entries.keys()):
            if self._entries[sid].expires_at <= now and sid not in self._in_flight:
                expired.append(self._entries.pop(sid))
        return expired

    def prune(self) -> list[ThreadEntry]:
        with self._lock:
            return self._prune_locked(self._now())

    def release(self, session_id: str | None) -> None:
        """Release an in-flight lease on a cached session."""
        if not session_id:
            return
        with self._lock:
            self._in_flight.discard(session_id)

    def find(
        self,
        messages: list[Any],
        header_key: str,
        session_key: str | None = None,
        *,
        mark_in_flight: bool = False,
    ) -> tuple[ThreadEntry | None, bool, list[ThreadEntry]]:
        """Find longest matching prefix or pinned session_key.

        Returns (hit, is_resync, expired_entries).
        """
        now = self._now()
        with self._lock:
            expired = self._prune_locked(now)
            hit: ThreadEntry | None = None
            for entry in self._entries.values():
                if entry.session_id in self._in_flight:
                    continue
                if entry.header_key != header_key:
                    continue
                if entry.messages_count >= len(messages):
                    continue
                if hit is not None and entry.messages_count <= hit.messages_count:
                    continue
                if prefix_digest(messages[: entry.messages_count], header_key) == entry.prefix_hash:
                    hit = entry
            if hit is not None:
                hit.last_used = now
                hit.expires_at = now + self.ttl_seconds
                if mark_in_flight:
                    self._in_flight.add(hit.session_id)
                return hit, False, expired

            if session_key:
                sk_hash = _digest(session_key)
                for entry in self._entries.values():
                    if entry.session_id in self._in_flight:
                        continue
                    if entry.session_key_hash == sk_hash:
                        entry.last_used = now
                        entry.expires_at = now + self.ttl_seconds
                        if mark_in_flight:
                            self._in_flight.add(entry.session_id)
                        return entry, True, expired
            return None, False, expired

    def remember(
        self,
        session_id: str,
        account_id: str,
        messages: list[Any],
        header_key: str,
        baseline_seq: int = 0,
        session_key: str | None = None,
        ttl_seconds: int | None = None,
        tool_nonce: str | None = None,
    ) -> list[ThreadEntry]:
        """Store or update a session entry; return any evicted/replaced entries."""
        now = self._now()
        ttl = max(30, int(ttl_seconds)) if ttl_seconds is not None else self.ttl_seconds
        p_hash = prefix_digest(messages, header_key)
        sk_hash = _digest(session_key) if session_key else None

        with self._lock:
            self._in_flight.discard(session_id)
            evicted = self._prune_locked(now)
            for sid in list(self._entries.keys()):
                if sid in self._in_flight:
                    continue
                entry = self._entries[sid]
                same_prefix = (
                    entry.header_key == header_key
                    and entry.messages_count == len(messages)
                    and entry.prefix_hash == p_hash
                )
                same_sk = bool(sk_hash and entry.session_key_hash == sk_hash)
                if sid == session_id or same_prefix or same_sk:
                    old = self._entries.pop(sid)
                    if sid != session_id:
                        evicted.append(old)

            self._entries[session_id] = ThreadEntry(
                session_id=session_id,
                account_id=str(account_id or ""),
                header_key=header_key,
                messages_count=len(messages),
                prefix_hash=p_hash,
                baseline_seq=int(baseline_seq or 0),
                session_key_hash=sk_hash,
                created_at=now,
                last_used=now,
                expires_at=now + ttl,
                tool_nonce=tool_nonce,
            )

            while len(self._entries) > self.max_entries:
                candidates = [s for s in self._entries.keys() if s not in self._in_flight]
                if not candidates:
                    break
                oldest_sid = min(candidates, key=lambda s: self._entries[s].last_used)
                evicted.append(self._entries.pop(oldest_sid))

            return evicted

    def remove(self, session_id: str) -> ThreadEntry | None:
        with self._lock:
            self._in_flight.discard(session_id)
            return self._entries.pop(session_id, None)

    def clear(self) -> list[ThreadEntry]:
        with self._lock:
            items = list(self._entries.values())
            self._entries.clear()
            self._in_flight.clear()
            return items

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
