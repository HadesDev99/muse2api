"""Desktop sidecar entrypoint for Muse2API (PyInstaller and direct Python)."""
from __future__ import annotations

import multiprocessing
import os
import sys
import threading
from pathlib import Path


def _ensure_backend_on_path() -> None:
    if getattr(sys, "frozen", False):
        return
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)


def _start_parent_stdin_watchdog(server) -> None:
    """Exit uvicorn gracefully when the parent Tauri process closes stdin (including crash/SIGKILL)."""
    if os.environ.get("MUSE2API_WATCH_STDIN", "0").strip() != "1":
        return

    def _watch() -> None:
        try:
            stream = getattr(sys.stdin, "buffer", sys.stdin)
            if stream is None:
                return
            while True:
                chunk = stream.read(64)
                if not chunk:
                    break
        except Exception:
            pass
        server.should_exit = True

    threading.Thread(target=_watch, name="desktop-stdin-watchdog", daemon=True).start()


def main() -> int:
    multiprocessing.freeze_support()
    _ensure_backend_on_path()

    import uvicorn
    from muse2api import app as backend_app

    host = os.environ.get("MUSE2API_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("MUSE2API_PORT", "18610"))

    config = uvicorn.Config(
        backend_app.app,
        host=host,
        port=port,
        backlog=2048,
        log_level="info",
        access_log=False,
    )
    server = uvicorn.Server(config)
    _start_parent_stdin_watchdog(server)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
