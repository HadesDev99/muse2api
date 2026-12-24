"""Crash-safety, direct commit durability, and corruption auto-recovery tests for Store."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from muse2api.config import Config
from muse2api.store import Store


def main() -> None:
    os.environ.pop("MUSE2API_SQLITE_JOURNAL_MODE", None)

    with tempfile.TemporaryDirectory() as home:
        db_path = os.path.join(home, "muse2api.db")
        cfg = Config(base_dir=home, db_path=db_path)
        cfg.ensure_dirs()

        # 1. Default mode is DELETE + FULL with zero -wal/-shm sidecar files and immediate durability.
        st = Store(cfg)
        assert st._journal_mode == "DELETE", st._journal_mode
        assert st._db.execute("PRAGMA journal_mode").fetchone()[0].upper() == "DELETE"
        assert st._db.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert not os.path.exists(db_path + "-wal")
        assert not os.path.exists(db_path + "-shm")

        a1 = st.add_account({"hatch_sess": "sess-1", "__Host-hatch_one_tap": "ot-1"}, "acc-one")
        st.update_account(a1["id"], proxy={"server": "http://127.0.0.1:18811", "username": "", "password": ""})
        a2 = st.add_account({"hatch_sess": "sess-2"}, "acc-two")

        # Without calling flush() or close(), a separate SQLite reader sees both accounts directly in .db.
        ro = sqlite3.connect(db_path)
        ids_on_disk = {r[0] for r in ro.execute("SELECT id FROM accounts").fetchall()}
        ro.close()
        assert ids_on_disk == {a1["id"], a2["id"]}, ids_on_disk
        assert os.path.isfile(st._accounts_backup_path)
        assert not os.path.exists(db_path + "-wal")
        st._db.close()
        print("PASS: default DELETE+FULL commits directly into .db with zero WAL sidecars")

        # 2. Corrupt SQLite DB auto-recovers 100% of accounts from atomic JSON backup.
        with open(db_path, "wb") as f:
            f.write(b"NOT A VALID SQLITE DATABASE HEADER" * 50)
        st2 = Store(cfg)
        recovered = {a["id"]: a for a in st2.accounts}
        assert set(recovered) == {a1["id"], a2["id"]}, recovered
        assert recovered[a1["id"]]["cookies"]["hatch_sess"] == "sess-1"
        assert recovered[a1["id"]]["proxy"]["server"] == "http://127.0.0.1:18811"
        assert st2._db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert any(fn.startswith("muse2api.db.corrupt-") for fn in os.listdir(home))
        st2._db.close()
        print("PASS: corrupt SQLite file quarantined and accounts auto-recovered from backup")

        # 3. Externally wiped accounts table restores from backup, while intentional delete stays deleted.
        raw = sqlite3.connect(db_path)
        raw.execute("DELETE FROM accounts")
        raw.commit()
        raw.close()
        st3 = Store(cfg)
        assert {a["id"] for a in st3.accounts} == {a1["id"], a2["id"]}
        assert st3.delete_account(a1["id"]) is True
        assert st3.delete_account(a2["id"]) is True
        assert json.loads(Path(st3._accounts_backup_path).read_text(encoding="utf-8")) == []
        st3._db.close()

        st4 = Store(cfg)
        assert st4.accounts == [], "intentionally deleted accounts must not resurrect"
        st4._db.close()
        print("PASS: external wipe auto-restores while intentional deletions persist cleanly")

    # 4. Existing WAL database with uncheckpointed rows migrates cleanly to DELETE without data loss.
    with tempfile.TemporaryDirectory() as home2:
        wal_db = os.path.join(home2, "legacy.db")
        con = sqlite3.connect(wal_db)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, seq INTEGER NOT NULL, payload TEXT NOT NULL)")
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, payload TEXT NOT NULL)")
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO accounts VALUES (?, ?, ?)", ("wal1", 0, json.dumps({"id": "wal1", "label": "from-wal", "cookies": {"hatch_sess": "w1"}})))
        con.execute("INSERT INTO meta VALUES ('accounts_imported', '1')")
        con.commit()
        con.close()

        cfg2 = Config(base_dir=home2, db_path=wal_db)
        cfg2.ensure_dirs()
        st_wal = Store(cfg2)
        assert len(st_wal.accounts) == 1 and st_wal.accounts[0]["id"] == "wal1"
        assert st_wal._db.execute("PRAGMA journal_mode").fetchone()[0].upper() == "DELETE"
        assert not os.path.exists(wal_db + "-wal")
        assert os.path.isfile(st_wal._accounts_backup_path)
        st_wal._db.close()
        print("PASS: legacy WAL DB checkpoints and migrates cleanly to DELETE mode")

    print("ALL STORE DURABILITY TESTS PASSED!")


if __name__ == "__main__":
    main()
