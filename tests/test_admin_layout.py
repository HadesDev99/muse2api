"""Chromium UI checks for shadcn Admin UI: layout, lazy video, dialogs, i18n, and zero dashes/middots."""
import argparse, base64, json, os, re, shutil, signal, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from muse2api.cdp import CDP, CDPError

parser = argparse.ArgumentParser()
parser.add_argument("--html", default=str(ROOT / "src" / "muse2api" / "static" / "admin.html"))
parser.add_argument("--screenshots", type=Path)
parser.add_argument("--probe-only", action="store_true")
args = parser.parse_args()

html = Path(args.html).read_bytes()
VERSION_DATA = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
VERSION = VERSION_DATA["version"]
PREV_VERSION_MATCH = re.match(r"^v?(\d+(?:\.\d+)+)", (VERSION_DATA.get("highlights_vi") or ["", ""])[1] if len(VERSION_DATA.get("highlights_vi") or []) > 1 else "")
PREV_VERSION = PREV_VERSION_MATCH.group(1) if PREV_VERSION_MATCH else "1.6.10"
now = int(time.time())
accounts = [
    {
        "id": "fixture" + str(i).zfill(5),
        "label": "Fixture-" + str(i),
        "enabled": True,
        "ok": True,
        "essential_ok": i != 7,
        "cookie_count": 0 if i == 7 else 12,
        "proxy": None,
        "note": "会话有效 \u00b7 自动保活 (VM: RUNNING)" if i % 2 == 0 else "Session valid, auto keep-alive (VM standby)",
        "last_used": now - 43200,
        "use_count": 12 + i,
        "expires_at": now + 172800,
        "vml_expires_at": now + 172800,
        "sess_expires_at": now + 25 * 86400,
        "one_tap_ready": i == 0,
        "video_enabled": True,
        "video_24h_count": 2 if i == 0 else (3 if i == 1 else (1 if i == 2 else 0)),
        "video_7d_count": 5 if i == 0 else (6 if i == 1 else (2 if i == 2 else 0)),
        "video_24h_sec": 40 if i == 0 else (60 if i == 1 else (20 if i == 2 else 0)),
        "video_7d_sec": 100 if i == 0 else (160 if i == 1 else (40 if i == 2 else (120 if i == 6 else 0))),
        "video_cycle_reset_at": (now + 1800) if i == 6 else None,
        "video_next_slot_at": (now + 1800) if i == 6 else None,
        "video_recovering_24h_sec": 20 if i == 0 else (40 if i == 1 else (120 if i == 6 else 0)),
        "video_cooldown_left": 1800 if i == 6 else 0,
        "quota": {
            "found": True,
            "plan": "免費計劃" if i % 2 == 0 else "Free plan",
            "weekly_used_pct": 29,
            "weekly_reset": "10月30日" if i % 2 == 0 else "Oct 30",
            "extra_left": "剩餘 20 億個憑證" if i % 2 == 0 else "1B tokens left",
            "checked_at": now - 10000,
        },
    }
    for i in range(8)
]
events = []
network = []
runtime_settings = {
    "tool_protocol": False,
    "stream_reasoning": True,
    "thread_cache_enabled": True,
    "auto_delete_threads": True,
    "mcp_enabled": True,
    "estimate_usage": False,
    "max_concurrency": 12,
    "queue_timeout": 3600,
    "image_timeout": 240,
    "video_timeout": 600,
    "chat_timeout": 300,
    "video_hedge": False,
    "busy_retries": 3,
    "keepalive_disabled_accounts": False,
    "keepalive_interval_min": 15,
    "auto_relogin_batch_size": 5,
    "auto_relogin_concurrency": 3,
    "auto_relogin_cooldown_hours": 6,
    "save_media": True,
    "media_retention_days": 3,
    "max_tasks": 2000,
    "public_base": "",
}
server_state = {
    "mode": "update",
    "max_accounts_per_proxy": 5,
    "proxies": [],
    "slow_seq": 0,
    "slow_release": False,
    "retry_429_hits": 0,
    "queue_vid_polls": 0,
    "seq_vid_release": False,
    "upgrade_release": False,
    "auto_import_job": None,
    "no_auth": False,
    "password_configured": True,
}
feature_errors = []


def check(value, message):
    if not value:
        feature_errors.append(message)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        network.append({"method": "GET", "path": path})
        if path in ["/", "/admin"]:
            data = html
            kind = "text/html; charset=utf-8"
        elif path == "/admin/auth/status":
            data = {
                "authenticated": True,
                "password_configured": server_state["password_configured"],
                "no_auth": server_state["no_auth"],
                "auth_required": not server_state["no_auth"],
                "setup_needs_key": False,
            }
            kind = "application/json"
        elif path == "/admin/accounts":
            data = {"accounts": accounts, "stats": {"total": 8, "healthy": 8}}
            kind = "application/json"
        elif path == "/admin/proxies":
            px_list = list(server_state["proxies"])
            data = {
                "proxies": px_list,
                "wireproxy_available": True,
                "port_range": [18801, 18820],
                "max_accounts_per_proxy": server_state["max_accounts_per_proxy"],
                "stats": {
                    "total": len(px_list),
                    "enabled": len(px_list),
                    "healthy": len(px_list),
                    "wireguard": 0,
                    "bound_accounts": 0,
                },
            }
            kind = "application/json"
        elif path == "/admin/apikey":
            data = {"api_key": "fixture-only", "base_url": "http://127.0.0.1:18610/v1"}
            kind = "application/json"
        elif path == "/admin/tunnel":
            data = {
                "status": "stopped",
                "mode": "quick",
                "public_url": "",
                "api_base_url": "",
                "hostname": "",
                "dns_ready": False,
                "cf_authenticated": False,
                "cf_login_status": "idle",
                "cf_login_url": "",
                "cf_login_error": "",
                "allow_remote_admin": False,
                "auto_start": False,
                "local_target": "http://127.0.0.1:18610",
                "binary_installed": True,
                "binary_source": "system",
                "download_bytes": 0,
                "download_total": 0,
                "error": "",
                "logs": [],
            }
            kind = "application/json"
        elif path in ["/admin/update/check", "/admin/repo/status"]:
            known = server_state["mode"] != "unknown"
            data = {
                "repo_url": "https://github.com/HadesDev99/muse2api",
                "repo_ref": "main",
                "local_version": PREV_VERSION,
                "remote_version": VERSION if known else "",
                "local_sha": "aaaaaaa",
                "remote_sha": "bbbbbbb" if known else "",
                "up_to_date": False if known else None,
                "has_update": known,
                "check_error": "" if known else "fixture remote unavailable",
                "managed_deployment": False,
                "highlights": list(VERSION_DATA.get("highlights") or ["fixture update"]),
                "highlights_en": list(VERSION_DATA.get("highlights_en") or ["fixture update"]),
                "highlights_vi": list(VERSION_DATA.get("highlights_vi") or ["fixture update"]),
                "recent_commits": [
                    {
                        "sha": "85424b8",
                        "message": "Merge pull request #4 from HadesDev99/release/v2.0.9 release: 7-day video limit filter, parallel Studio queue, and live max_concurrency without restarting",
                        "date": "2026-12-25T06:50:00Z",
                        "url": "https://github.com/HadesDev99/muse2api/commit/85424b8",
                    }
                ],
            }
            if server_state["mode"] == "managed-commit":
                data.update(managed_deployment=True, remote_version=data["local_version"])
            kind = "application/json"
        elif path == "/admin/media":
            data = {
                "count": 2,
                "media": [
                    {
                        "name": name,
                        "kind": "video",
                        "url": "/v1/media/" + name,
                        "thumbnail_url": "/v1/media/" + name + "/thumbnail",
                        "bytes": 4000,
                        "mtime": now,
                    }
                    for name in ["clip-one.mp4", "clip-two.mp4"]
                ],
            }
            kind = "application/json"
        elif path == "/v1/videos/fixture-fail-vid":
            data = {"id": "fixture-fail-vid", "status": "failed", "error": "ProxyError: upstream dropped"}
            kind = "application/json"
        elif path == "/v1/videos/fixture-queue-vid":
            server_state["queue_vid_polls"] += 1
            if server_state["queue_vid_polls"] == 1:
                data = {"id": "fixture-queue-vid", "status": "queued", "queue_elapsed": 4.0}
            else:
                data = {
                    "id": "fixture-queue-vid",
                    "status": "completed",
                    "account": "fixture00000",
                    "queue_elapsed": 4.0,
                    "url": "/v1/media/clip-one.mp4",
                    "result": {"url": "/v1/media/clip-one.mp4", "bytes": 4000},
                }
            kind = "application/json"
        elif path == "/v1/videos/fixture-missing-404":
            body_404 = json.dumps({"detail": "Task not found"}).encode()
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body_404)))
            self.end_headers()
            self.wfile.write(body_404)
            return
        elif path.startswith("/v1/videos/seq-vid-"):
            tid = path.rsplit("/", 1)[-1]
            if server_state["seq_vid_release"]:
                clip = "clip-one.mp4" if tid.endswith("1") else "clip-two.mp4"
                data = {
                    "id": tid,
                    "status": "completed",
                    "account": "fixture00000",
                    "url": "/v1/media/" + clip,
                    "result": {"url": "/v1/media/" + clip, "bytes": 4000},
                }
            else:
                data = {"id": tid, "status": "queued", "queue_elapsed": 2.0}
            kind = "application/json"
        elif path.startswith("/v1/images/tasks/slow-img-"):
            tid = path.rsplit("/", 1)[-1]
            if server_state["slow_release"]:
                tiny_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
                data = {"id": tid, "status": "completed", "data": [{"b64_json": tiny_png, "bytes": 67}]}
            else:
                data = {"id": tid, "status": "processing"}
            kind = "application/json"
        elif path == "/admin/cli-tools":
            data = {"local_supported": False, "tools": []}
            kind = "application/json"
        elif path == "/admin/backup/info":
            data = {
                "counts": {
                    "accounts": len(accounts),
                    "proxies": 0,
                    "wireguard_configs": 0,
                    "vpn_accounts": 0,
                    "has_runtime_settings": True,
                    "has_tunnel_config": False,
                },
                "excludes": ["media", "tasks", "admin_auth", "api_key"],
                "safety_backups": [],
            }
            kind = "application/json"
        elif path == "/admin/tasks":
            data = {
                "tasks": [
                    {
                        "id": "fixture-task",
                        "kind": "video",
                        "prompt": "fixture task",
                        "status": "failed",
                        "error": "fixture failure",
                        "created_at": now - 7,
                        "account": "fixture00000",
                        "queue_elapsed": 2.0,
                        "elapsed": 5.0,
                        "total_elapsed": 7.0,
                        "attempt": 1,
                    }
                ]
            }
            kind = "application/json"
        elif path == "/admin/auto-import/latest":
            data = {"job": server_state["auto_import_job"]}
            kind = "application/json"
        elif path.startswith("/admin/auto-import/status/"):
            data = server_state["auto_import_job"] or {"job_id": "none", "status": "finished", "counts": {"total": 0}, "rows": []}
            kind = "application/json"
        elif path.endswith("/thumbnail"):
            data = thumbnail_bytes
            kind = "image/jpeg"
        elif path.endswith(".mp4"):
            data = video_bytes
            kind = "video/mp4"
        else:
            data = {
                "accounts": accounts,
                "stats": {"total": 8, "healthy": 8},
                "browser_running": True,
                "rust_worker": True,
                "media_count": 2,
                "status": "ok",
                "generation_queue": {"queue_timeout": runtime_settings["queue_timeout"]},
                "runtime_settings": dict(runtime_settings),
                "auto_import": (
                    {
                        "job_id": server_state["auto_import_job"]["job_id"],
                        "status": server_state["auto_import_job"]["status"],
                        "concurrency": (server_state["auto_import_job"].get("options") or {}).get("concurrency", 3),
                        "counts": server_state["auto_import_job"].get("counts") or {},
                    }
                    if server_state["auto_import_job"]
                    else None
                ),
                "config": {
                    "image_timeout": runtime_settings["image_timeout"],
                    "video_timeout": runtime_settings["video_timeout"],
                    "chat_timeout": runtime_settings["chat_timeout"],
                },
            }
            kind = "application/json"
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urlsplit(self.path).path
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        events.append({"method": "POST", "path": path, "body": body})
        if path == "/v1/videos":
            prompt_txt = str(body.get("prompt") or "")
            if prompt_txt.startswith("QUEUE_OK:"):
                data = json.dumps({"id": "fixture-queue-vid", "status": "queued"}).encode()
            elif prompt_txt.startswith("MISSING_404:"):
                data = json.dumps({"id": "fixture-missing-404", "status": "queued"}).encode()
            elif prompt_txt.startswith("SEQ_1:"):
                data = json.dumps({"id": "seq-vid-1", "status": "queued"}).encode()
            elif prompt_txt.startswith("SEQ_2:"):
                data = json.dumps({"id": "seq-vid-2", "status": "queued"}).encode()
            else:
                data = json.dumps({"id": "fixture-fail-vid", "status": "processing"}).encode()
        elif path == "/v1/images/tasks":
            # 1x1 transparent PNG in base64 to exercise Studio's b64_json image rendering path
            tiny_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
            prompt_txt = str(body.get("prompt") or "")
            if prompt_txt.startswith("RETRY_429:") and server_state["retry_429_hits"] == 0:
                server_state["retry_429_hits"] += 1
                data = json.dumps({"detail": "Image queue is full; retry later"}).encode()
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)
                return
            if prompt_txt.startswith("SLOW_CAP:"):
                server_state["slow_seq"] += 1
                data = json.dumps({"id": f"slow-img-{server_state['slow_seq']}", "status": "queued"}).encode()
            else:
                data = json.dumps(
                    {"id": "fixture-img-1", "status": "completed", "data": [{"b64_json": tiny_png, "bytes": 67}]}
                ).encode()
        elif path == "/admin/auto-import/start":
            conc = int(body.get("concurrency") or 3)
            job = {
                "job_id": "ai-fixture-1",
                "status": "running",
                "options": {"concurrency": conc},
                "counts": {"total": 3, "pending": 0, "running": 1, "needs_human": 1, "succeeded": 1, "warning": 0, "failed": 0, "skipped": 0},
                "rows": [
                    {"index": 0, "email": "a1@example.com", "has_2fa": True, "status": "succeeded", "message": "Imported and verified"},
                    {"index": 1, "email": "a2@example.com", "has_2fa": False, "status": "needs_human", "message": "Human verification required (captcha), complete in browser"},
                    {"index": 2, "email": "a3@example.com", "has_2fa": True, "status": "logging_in", "message": "Entering password..."},
                ],
            }
            server_state["auto_import_job"] = job
            data = json.dumps(job).encode()
        elif path.startswith("/admin/auto-import/cancel/"):
            if server_state["auto_import_job"]:
                server_state["auto_import_job"]["status"] = "cancelled"
            data = json.dumps(server_state["auto_import_job"] or {"job_id": "ai-fixture-1", "status": "cancelled", "counts": {"total": 3}, "rows": []}).encode()
        elif path == "/admin/auth/no-auth":
            enabled = bool(body.get("enabled"))
            server_state["no_auth"] = enabled
            server_state["password_configured"] = not enabled
            data = json.dumps({"ok": True, "no_auth": enabled, "password_configured": not enabled}).encode()
        elif path == "/admin/auth/password":
            server_state["no_auth"] = False
            server_state["password_configured"] = True
            data = json.dumps({"ok": True, "no_auth": False, "password_configured": True}).encode()
        elif path == "/admin/tunnel/start":
            data = json.dumps({
                "status": "running",
                "mode": body.get("mode", "quick"),
                "public_url": "https://fixture-demo-1.trycloudflare.com",
                "api_base_url": "https://fixture-demo-1.trycloudflare.com/v1",
                "hostname": body.get("hostname", ""),
                "dns_ready": True,
                "cf_authenticated": False,
                "cf_login_status": "idle",
                "cf_login_url": "",
                "cf_login_error": "",
                "allow_remote_admin": bool(body.get("allow_remote_admin", False)),
                "auto_start": bool(body.get("auto_start", False)),
                "local_target": "http://127.0.0.1:18610",
                "binary_installed": True,
                "binary_source": "system",
                "download_bytes": 0,
                "download_total": 0,
                "error": "",
                "logs": ["INF Quick tunnel ready"],
            }).encode()
        elif path == "/admin/tunnel/stop":
            data = json.dumps({
                "status": "stopped",
                "mode": "quick",
                "public_url": "",
                "api_base_url": "",
                "hostname": "",
                "dns_ready": False,
                "cf_authenticated": False,
                "cf_login_status": "idle",
                "cf_login_url": "",
                "cf_login_error": "",
                "allow_remote_admin": False,
                "auto_start": False,
                "local_target": "http://127.0.0.1:18610",
                "binary_installed": True,
                "binary_source": "system",
                "download_bytes": 0,
                "download_total": 0,
                "error": "",
                "logs": [],
            }).encode()
        elif path == "/admin/tunnel/cf-login":
            data = json.dumps({
                "status": "stopped",
                "mode": "domain",
                "public_url": "",
                "api_base_url": "",
                "hostname": "",
                "dns_ready": False,
                "cf_authenticated": False,
                "cf_login_status": "waiting",
                "cf_login_url": "https://dash.cloudflare.com/argotunnel?aud=&callback=fixture",
                "cf_login_error": "",
                "allow_remote_admin": False,
                "auto_start": False,
                "local_target": "http://127.0.0.1:18610",
                "binary_installed": True,
                "binary_source": "system",
                "download_bytes": 0,
                "download_total": 0,
                "error": "",
                "logs": [],
            }).encode()
        elif path == "/admin/update/upgrade":
            deadline = time.monotonic() + 5.0
            while not server_state["upgrade_release"] and time.monotonic() < deadline:
                time.sleep(0.05)
            err_body = json.dumps({"detail": "Fixture upgrade hold released"}).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
            return
        elif path == "/admin/proxies/auto-assign":
            server_state["proxies"] = [
                {
                    "id": "px_fixture1",
                    "kind": "http",
                    "name": "us-demo-1",
                    "server": "http://127.0.0.1:18801",
                    "enabled": True,
                    "running": True,
                    "status": {"ok": True, "quality_ok": True, "country": "US", "exit_ip": "198.51.100.7", "latency_ms": 42},
                    "assigned_accounts": [],
                }
            ]
            px_list = list(server_state["proxies"])
            data = json.dumps({
                "ok": True,
                "assigned": [],
                "assigned_count": 5,
                "remaining_unassigned": 3,
                "proxies": px_list,
                "wireproxy_available": True,
                "port_range": [18801, 18820],
                "max_accounts_per_proxy": server_state["max_accounts_per_proxy"],
                "stats": {"total": len(px_list), "enabled": len(px_list), "healthy": len(px_list), "wireguard": 0, "bound_accounts": 0},
            }).encode()
        else:
            data = json.dumps(
                {
                    "ok": True,
                    "proxy_reachable": True,
                    "session_ok": True,
                    "exit_ip": "198.51.100.7",
                    "workspace_status": "assigned",
                    "tested_saved_proxy": False,
                }
            ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        path = urlsplit(self.path).path
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        events.append({"method": "PUT", "path": path, "body": body})
        if path == "/admin/proxies/settings":
            server_state["max_accounts_per_proxy"] = int(body.get("max_accounts_per_proxy", 5))
            data = json.dumps({
                "ok": True,
                "proxies": [],
                "wireproxy_available": True,
                "port_range": [18801, 18820],
                "max_accounts_per_proxy": server_state["max_accounts_per_proxy"],
                "stats": {"total": 0, "enabled": 0, "healthy": 0, "wireguard": 0, "bound_accounts": 0},
            }).encode()
        elif path == "/admin/runtime-settings":
            runtime_settings.update(body)
            data = json.dumps({
                "ok": True,
                "settings": dict(runtime_settings),
                "base_url": "http://127.0.0.1:18610/v1",
            }).encode()
        else:
            data = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]

with tempfile.TemporaryDirectory(prefix="muse-layout-", dir=Path.home()) as home:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "Install FFmpeg for media UI integration checks"
    clip = Path(home) / "fixture.mp4"
    thumb = Path(home) / "fixture.jpg"
    subprocess.run(
        [
            ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "color=c=blue:s=160x90:r=10", "-t", "1", "-c:v", "libx264",
            "-threads", "1", "-pix_fmt", "yuv420p", "-y", str(clip),
        ],
        check=True,
    )
    subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-i", str(clip), "-frames:v", "1", "-threads", "1", "-y", str(thumb)],
        check=True,
    )
    video_bytes = clip.read_bytes()
    thumbnail_bytes = thumb.read_bytes()

    chrome_bin = (
        shutil.which("chromium")
        or shutil.which("google-chrome")
        or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    )
    assert Path(chrome_bin).exists(), f"Chrome/Chromium not found: {chrome_bin}"

    log = open(Path(home) / "chrome.log", "wb")
    proc = subprocess.Popen(
        [
            chrome_bin, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
            "--remote-allow-origins=*", "--remote-debugging-port=" + str(port),
            "--user-data-dir=" + str(Path(home) / "browser"), "about:blank",
        ],
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    page = None
    try:
        import requests

        session = requests.Session()
        session.trust_env = False
        for _ in range(150):
            try:
                tab = next(
                    x
                    for x in session.get(f"http://127.0.0.1:{port}/json/list", timeout=1).json()
                    if x.get("type") == "page"
                )
                page = CDP(tab["webSocketDebuggerUrl"], timeout=15)
                break
            except (requests.RequestException, StopIteration):
                time.sleep(0.1)
        assert page
        page.send("Page.enable")
        page.send("Runtime.enable")
        page.send(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": (
                    "localStorage.setItem('muse2api_key','fixture-only');"
                    "window.__errors=[];window.addEventListener('error',e=>__errors.push(e.message));"
                )
            },
        )
        page.send("Page.navigate", {"url": f"http://127.0.0.1:{server.server_port}/"})

        def wait(expr):
            end = time.monotonic() + 15
            while time.monotonic() < end:
                try:
                    if page.js(expr):
                        return
                except CDPError:
                    pass
                time.sleep(0.1)
            raise AssertionError("Condition failed: " + expr)

        wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")

        for lang in (["vi"] if args.probe_only else ["vi", "en"]):
            page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
            if lang != "vi":
                page.js(f"window.__reloading=true;localStorage.setItem('muse2api_lang','{lang}');location.reload()")
                wait("!window.__reloading && document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")

            network.clear()
            visible_text = page.js("document.body.innerText")
            check("\u00b7" not in visible_text, f"{lang}: middot leaked into rendered UI")
            check("\u2014" not in visible_text, f"{lang}: em-dash leaked into rendered UI")
            check("\u2013" not in visible_text, f"{lang}: en-dash leaked into rendered UI")
            check(not re.search(r"[\u3400-\u9fff]", visible_text), f"{lang}: CJK leaked into rendered UI")
            wait("!!document.querySelector('[data-testid=\"update-banner\"]')")
            check(bool(page.js("!!document.querySelector('[data-testid=\"update-banner\"]')")), f"{lang}: update banner hidden")

            # Lazy video check, total disk size, and search in Media tab
            page.js("document.querySelector('[data-nav=\"media\"]').click()")
            wait("document.querySelectorAll('[data-testid=\"media-grid\"] [data-tile-name]').length===2")
            check(bool(page.js("!!document.querySelector('[data-testid=\"media-total-size\"]')")), f"{lang}: media total size badge missing")
            check(bool(page.js("!!document.querySelector('[data-testid=\"media-search-input\"]')")), f"{lang}: media search input missing")
            check(page.js("document.querySelectorAll('[data-testid=\"media-grid\"] video').length===0"), f"{lang}: video preloaded in grid")
            check(not any(x["path"].endswith(".mp4") for x in network), f"{lang}: listing downloaded mp4")
            page.js("document.querySelector('[data-play-video]').click()")
            wait("document.querySelectorAll('[data-testid=\"media-player\"] video').length===1")
            end = time.monotonic() + 4
            while not any(x["path"] == "/v1/media/clip-one.mp4" for x in network) and time.monotonic() < end:
                time.sleep(0.1)
            check(any(x["path"] == "/v1/media/clip-one.mp4" for x in network), f"{lang}: clicked video not requested")
            check(not any(x["path"] == "/v1/media/clip-two.mp4" for x in network), f"{lang}: unselected video requested")
            page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
            wait("document.querySelectorAll('[data-testid=\"media-player\"] video').length===0")

            # Tasks tab: prompt-first layout, clean duration, hidden raw ID
            page.js("document.querySelector('[data-nav=\"tasks\"]').click()")
            wait("document.querySelector('[data-testid=\"tasks-tbody\"]').textContent.includes('fixture task')")
            check(bool(page.js("!!document.querySelector('[data-testid=\"tasks-filter-count\"]')")), f"{lang}: tasks filter count badge missing")
            tasks_text = page.js("document.querySelector('[data-testid=\"tasks-tbody\"]').innerText")
            check("Fixture-0" in tasks_text, f"{lang}: task account label missing")
            check("fixture-task" not in tasks_text, f"{lang}: raw task ID leaked into table text")
            check("7.0s" in tasks_text, f"{lang}: task total duration missing")
            q_word = "Queue" if lang == "en" else "Chờ"
            check(q_word in tasks_text, f"{lang}: task queue duration missing {q_word}")
            check(not re.search(r"[\u3400-\u9fff]", tasks_text), f"{lang}: CJK leaked into Tasks tab")

            # Studio tab layout, state persistence across tab switch, and immediate error surfacing on failed video
            page.js("document.querySelector('[data-nav=\"play\"]').click()")
            wait("!!document.querySelector('[data-testid=\"studio-workspace\"]') && getComputedStyle(document.querySelector('[data-testid=\"studio-workspace\"]').parentElement).display !== 'none'")
            page.js("(() => { const el = document.querySelector('#studio-prompt'); const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; setter.call(el, 'Studio persistence probe'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
            page.js("document.querySelector('[data-nav=\"pool\"]').click()")
            wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")
            page.js("document.querySelector('[data-nav=\"play\"]').click()")
            wait("document.querySelector('#studio-prompt')?.value === 'Studio persistence probe'")
            if lang == "vi":
                for sw in [1440, 390]:
                    page.send("Emulation.setDeviceMetricsOverride", {"width": sw, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                    time.sleep(0.1)
                    s_overflow = page.js("document.documentElement.scrollWidth")
                    check(s_overflow <= sw + 1, f"Studio overflows viewport {sw}: {s_overflow}")
                page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                events.clear()
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelector('[data-testid=\"studio-stage-canvas\"]').innerText.includes('ProxyError: upstream dropped')")
                vid_posts = [e for e in events if e["path"] == "/v1/videos"]
                check(len(vid_posts) == 1 and vid_posts[0]["body"].get("duration") == 5, f"Studio POST /v1/videos payload mismatch: {vid_posts}")
                poll_hits = [n for n in network if n["path"] == "/v1/videos/fixture-fail-vid"]
                check(len(poll_hits) == 1, f"Failed video should stop immediately after 1 poll, got {len(poll_hits)}")

                # Verify multimodal URL refs (@Video1, @Audio1), Edit mode, Advanced options, and Image 2K b64_json
                page.js("document.querySelector('[data-testid=\"studio-add-url-toggle\"]').click()")
                wait("!!document.querySelector('[data-testid=\"studio-url-input\"]')")
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-url-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, 'https://example.com/ref.mp4'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-url-add-btn\"]').click()")
                wait("document.querySelector('[data-testid=\"studio-ref-list\"]')?.innerText.includes('@V1')")
                page.js("document.querySelector('[data-testid=\"studio-add-url-toggle\"]').click()")
                wait("!!document.querySelector('[data-testid=\"studio-url-input\"]')")
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-url-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, 'https://example.com/bgm.mp3'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-url-add-btn\"]').click()")
                wait("document.querySelector('[data-testid=\"studio-ref-list\"]')?.innerText.includes('@A1')")
                page.js("Array.from(document.querySelectorAll('[data-testid=\"studio-ref-list\"] button')).find(b => b.textContent === '@V1')?.click()")
                wait("document.querySelector('#studio-prompt')?.value.includes('@Video1')")
                page.js("document.querySelector('[data-testid=\"studio-vmode-edit\"]').click()")
                page.js("document.querySelector('[data-testid=\"studio-advanced-toggle\"]').click()")
                wait("!!document.querySelector('[data-testid=\"studio-advanced-panel\"]')")
                page.js("(() => { const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; const t = document.querySelector('#studio-timeout'); s.call(t, '120'); t.dispatchEvent(new Event('input', { bubbles: true })); const ex = document.querySelector('#studio-extra'); s.call(ex, 'cinematic'); ex.dispatchEvent(new Event('input', { bubbles: true })); })()")
                events.clear()
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelector('[data-testid=\"studio-stage-canvas\"]').innerText.includes('ProxyError: upstream dropped')")
                vid2 = [e for e in events if e["path"] == "/v1/videos"]
                check(
                    len(vid2) == 1
                    and vid2[0]["body"].get("video_mode") == "edit"
                    and vid2[0]["body"].get("videos") == [{"url": "https://example.com/ref.mp4"}]
                    and vid2[0]["body"].get("audios") == [{"url": "https://example.com/bgm.mp3"}]
                    and vid2[0]["body"].get("timeout") == 120
                    and vid2[0]["body"].get("extra") == "cinematic",
                    f"Studio multimodal video payload mismatch: {vid2}",
                )

                # Switch to Image 2K mode and verify POST /v1/images/tasks + b64_json image preview
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-mode-image\"]'); el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 })); el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 })); el.click(); })()")
                wait("document.querySelector('[data-testid=\"studio-workspace\"]')?.getAttribute('data-studio-mode') === 'image'")
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("!!document.querySelector('[data-testid=\"studio-stage-canvas\"] img[src^=\"data:image/png;base64,\"]')")
                img_posts = [e for e in events if e["path"] == "/v1/images/tasks"]
                check(
                    len(img_posts) == 1
                    and img_posts[0]["body"].get("model") == "muse-image-2.0"
                    and img_posts[0]["body"].get("videos") == [{"url": "https://example.com/ref.mp4"}]
                    and img_posts[0]["body"].get("audios") == [{"url": "https://example.com/bgm.mp3"}]
                    and img_posts[0]["body"].get("timeout") == 120
                    and img_posts[0]["body"].get("extra") == "cinematic",
                    f"Studio POST /v1/images/tasks payload mismatch: {img_posts}",
                )

                # Verify Studio parallel batch-lines execution, job queue chips, and clear done
                page.js("document.querySelector('[data-testid=\"studio-clear-finished\"]')?.click()")
                wait("!document.querySelector('[data-testid=\"studio-job-queue\"]')")
                page.js("document.querySelector('[data-testid=\"studio-batch-toggle\"]').click()")
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-parallel-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '2'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'Batch scene one\\nBatch scene two\\nBatch scene three'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                events.clear()
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"completed\"]').length === 3")
                batch_posts = [e for e in events if e["path"] == "/v1/images/tasks"]
                check(
                    len(batch_posts) == 3
                    and {p["body"].get("prompt") for p in batch_posts} == {"Batch scene one", "Batch scene two", "Batch scene three"},
                    f"Studio batch parallel dispatch mismatch: {batch_posts}",
                )
                page.js("document.querySelector('[data-testid=\"studio-clear-finished\"]').click()")
                wait("!document.querySelector('[data-testid=\"studio-job-queue\"]')")

                # Verify parallel cap (2 running, 1 waiting), waiting-job cancel, and HTTP 429 retry recovery
                server_state["slow_seq"] = 0
                server_state["slow_release"] = False
                server_state["retry_429_hits"] = 0
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'SLOW_CAP: one\\nSLOW_CAP: two\\nSLOW_CAP: three'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                events.clear()
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"waiting\"]').length === 1 && document.querySelectorAll('[data-testid=\"studio-job-item\"]').length === 3")
                end = time.monotonic() + 3
                while len([e for e in events if e["path"] == "/v1/images/tasks"]) < 2 and time.monotonic() < end:
                    time.sleep(0.05)
                slow_posts = [e for e in events if e["path"] == "/v1/images/tasks"]
                check(len(slow_posts) == 2, f"Expected parallel cap=2 to dispatch 2 POSTs, got {len(slow_posts)}")
                page.js("document.querySelector('[data-testid=\"studio-job-item\"][data-job-status=\"waiting\"] [data-testid=\"studio-job-remove\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"]').length === 2")
                server_state["slow_release"] = True
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"completed\"]').length === 2")
                slow_posts_after = [e for e in events if e["path"] == "/v1/images/tasks"]
                check(len(slow_posts_after) == 2, f"Cancelled waiting job should never dispatch, got {len(slow_posts_after)} POSTs")
                page.js("document.querySelector('[data-testid=\"studio-clear-finished\"]').click()")
                wait("!document.querySelector('[data-testid=\"studio-job-queue\"]')")

                page.js("document.querySelector('[data-testid=\"studio-batch-toggle\"]').click()")
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'RETRY_429: recover'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                events.clear()
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"completed\"]').length === 1")
                retry_posts = [e for e in events if e["path"] == "/v1/images/tasks" and e["body"].get("prompt") == "RETRY_429: recover"]
                check(
                    server_state["retry_429_hits"] == 1
                    and len(retry_posts) == 2
                    and page.js("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"failed\"]').length === 0"),
                    f"Expected 429 retry recovery without failure: hits={server_state['retry_429_hits']}, posts={len(retry_posts)}",
                )
                page.js("document.querySelector('[data-testid=\"studio-clear-finished\"]').click()")
                wait("!document.querySelector('[data-testid=\"studio-job-queue\"]')")

                # Verify Studio bug fixes: long prompt scroll cap, >600s video timeout, queued->completed lifecycle, 404 fast-fail, URL guard, and stale video_mode suppression
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-mode-video\"]'); el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 })); el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 })); el.click(); })()")
                wait("document.querySelector('[data-testid=\"studio-workspace\"]')?.getAttribute('data-studio-mode') === 'video'")
                check("460s" in (page.js("document.querySelector('[data-testid=\"studio-video-pool-left\"]')?.innerText") or "").replace(".", "").replace(",", ""), "Studio video pool estimate missing")
                # Clear refs while videoMode was previously 'edit'; next video POST must NOT send stale video_mode='edit'
                page.js("Array.from(document.querySelectorAll('[data-testid=\"studio-workspace\"] button')).find(b => b.textContent?.includes('Xóa hết'))?.click()")
                wait("!document.querySelector('[data-testid=\"studio-ref-list\"]')")
                # Reject malformed URL containing trailing spaces
                page.js("document.querySelector('[data-testid=\"studio-add-url-toggle\"]').click()")
                wait("!!document.querySelector('[data-testid=\"studio-url-input\"]')")
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-url-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, 'https://example.com/bad.png trailing'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-url-add-btn\"]').click()")
                time.sleep(0.1)
                check(not page.js("!!document.querySelector('[data-testid=\"studio-ref-list\"]')"), "Malformed URL with trailing spaces should be rejected")
                page.js("document.querySelector('[data-testid=\"studio-add-url-toggle\"]').click()")
                # Parallel slots > ready video accounts (6) shows account queue note
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-parallel-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '8'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!!document.querySelector('[data-testid=\"studio-account-queue-note\"]')")
                # Long 60-line prompt must stay scrollable (<= 240px) and keep stage visible above the fold
                long_prompt = "QUEUE_OK: " + "\n".join([f"Line {i} of a long review specification" for i in range(60)])
                page.js(f"(() => {{ const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, {json.dumps(long_prompt)}); el.dispatchEvent(new Event('input', {{ bubbles: true }})); }})()")
                page.js("(() => { const el = document.querySelector('#studio-timeout'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '1200'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                prompt_h = page.js("document.querySelector('#studio-prompt').clientHeight")
                stage_top = page.js("document.querySelector('[data-testid=\"studio-stage-canvas\"]').getBoundingClientRect().top")
                check(prompt_h <= 240, f"Long prompt stretched #studio-prompt too tall: {prompt_h}px")
                check(stage_top < 420, f"Stage canvas pushed below fold by long prompt: top={stage_top}px")
                server_state["queue_vid_polls"] = 0
                events.clear()
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"queued\"]').length === 1")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"completed\"]').length === 1 && !!document.querySelector('[data-testid=\"studio-stage-canvas\"] video')")
                q_posts = [e for e in events if e["path"] == "/v1/videos"]
                check(
                    len(q_posts) == 1
                    and q_posts[0]["body"].get("timeout") == 1200
                    and "video_mode" not in q_posts[0]["body"],
                    f"Video 1200s timeout or stale video_mode check failed: {q_posts}",
                )
                check(
                    "Fixture-0" in (page.js("document.querySelector('[data-testid=\"studio-workspace\"]').innerText") or ""),
                    "Completed video stage header should show assigned account label Fixture-0",
                )
                # Fast-fail on HTTP 404 poll (1 poll, not 6 retries)
                network.clear()
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'MISSING_404: vanish'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"failed\"]').length === 1")
                hits_404 = [n for n in network if n["path"] == "/v1/videos/fixture-missing-404"]
                check(len(hits_404) == 1, f"HTTP 404 poll should fail immediately in 1 hit, got {len(hits_404)}")
                # Switching from Video (timeout=1200) to Image must clamp timeout to 600 so native max=600 never blocks submit
                page.js("(() => { const el = document.querySelector('[data-testid=\"studio-mode-image\"]'); el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 })); el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 })); el.click(); })()")
                wait("document.querySelector('[data-testid=\"studio-workspace\"]')?.getAttribute('data-studio-mode') === 'image'")
                check(page.js("document.querySelector('#studio-timeout').value") == "600", "Switching to Image mode should clamp timeout from 1200 to 600")
                # Generate an image, click 'Làm Video' on it: must reset prior sticky videoMode='edit' to 'auto' and switch to video with image ref
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'Ref seed image'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("!!document.querySelector('[data-testid=\"studio-stage-canvas\"] img[src^=\"data:image/png;base64,\"]')")
                page.js("Array.from(document.querySelectorAll('[data-testid=\"studio-workspace\"] button')).find(b => b.textContent?.trim() === 'Làm Video')?.click()")
                wait("document.querySelector('[data-testid=\"studio-workspace\"]')?.getAttribute('data-studio-mode') === 'video' && !!document.querySelector('[data-testid=\"studio-ref-list\"]')")
                page.js("document.querySelector('[data-testid=\"studio-clear-finished\"]')?.click()")
                wait("!document.querySelector('[data-testid=\"studio-job-queue\"]')")
                # Sequential distinct prompts submitted while first video is still queued (cat -> chicken)
                server_state["seq_vid_release"] = False
                events.clear()
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'SEQ_1: cat chasing mouse'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"]').length === 1")
                page.js("(() => { const el = document.querySelector('#studio-prompt'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'SEQ_2: chicken eating grain'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"studio-generate-btn\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"]').length === 2")
                server_state["seq_vid_release"] = True
                wait("document.querySelectorAll('[data-testid=\"studio-job-item\"][data-job-status=\"completed\"]').length === 2")
                seq_posts = [e for e in events if e["path"] == "/v1/videos"]
                check(
                    len(seq_posts) == 2
                    and [p["body"].get("prompt") for p in seq_posts] == ["SEQ_1: cat chasing mouse", "SEQ_2: chicken eating grain"]
                    and all("video_mode" not in p["body"] for p in seq_posts),
                    f"Sequential distinct prompt submission or attachMediaRef video_mode reset failed: {seq_posts}",
                )
                # Switching between completed video jobs updates <video src> cleanly
                vid_src_a = page.js("document.querySelector('[data-testid=\"studio-stage-canvas\"] video')?.getAttribute('src')")
                page.js("document.querySelectorAll('[data-testid=\"studio-job-item\"]')[1]?.querySelector('button')?.click()")
                time.sleep(0.1)
                vid_src_b = page.js("document.querySelector('[data-testid=\"studio-stage-canvas\"] video')?.getAttribute('src')")
                check(vid_src_a != vid_src_b and bool(vid_src_a) and bool(vid_src_b), f"Switching video jobs should swap video src cleanly: {vid_src_a} vs {vid_src_b}")
                page.js("document.querySelector('[data-testid=\"studio-clear-finished\"]').click()")
                wait("!document.querySelector('[data-testid=\"studio-job-queue\"]')")

            # Proxies tab: max accounts per proxy setting + balanced auto-assign
            page.js("document.querySelector('[data-nav=\"proxies\"]').click()")
            wait("!!document.querySelector('[data-testid=\"proxy-max-limit-input\"]')")
            proxies_text = page.js("document.body.innerText")
            check("1:1" not in (page.js("document.querySelector('[data-testid=\"btn-auto-assign\"]')?.innerText") or ""), f"{lang}: Auto Assign button still says 1:1")
            check("\u00b7" not in proxies_text and "\u2014" not in proxies_text and "\u2013" not in proxies_text, f"{lang}: forbidden dash/middot in Proxies tab")
            if lang == "vi":
                for sw in [1440, 390]:
                    page.send("Emulation.setDeviceMetricsOverride", {"width": sw, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                    time.sleep(0.1)
                    p_overflow = page.js("document.documentElement.scrollWidth")
                    check(p_overflow <= sw + 1, f"Proxies tab overflows viewport {sw}: {p_overflow}")
                page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"proxy-max-limit-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '8'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!document.querySelector('[data-testid=\"proxy-max-limit-save\"]').disabled")
                page.js("document.querySelector('[data-testid=\"proxy-max-limit-save\"]').click()")
                end = time.monotonic() + 3
                while not any(e["method"] == "PUT" and e["path"] == "/admin/proxies/settings" for e in events) and time.monotonic() < end:
                    time.sleep(0.05)
                wait("document.querySelector('[data-testid=\"proxy-max-limit-save\"]').disabled")
                put_hits = [e for e in events if e["method"] == "PUT" and e["path"] == "/admin/proxies/settings"]
                check(len(put_hits) == 1 and put_hits[0]["body"] == {"max_accounts_per_proxy": 8}, f"Proxy settings PUT mismatch: {put_hits}")
                page.js("document.querySelector('[data-testid=\"btn-auto-assign\"]').click()")
                wait("true")
                end = time.monotonic() + 3
                while not any(e["path"] == "/admin/proxies/auto-assign" for e in events) and time.monotonic() < end:
                    time.sleep(0.05)
                aa_hits = [e for e in events if e["path"] == "/admin/proxies/auto-assign"]
                check(len(aa_hits) == 1 and aa_hits[0]["body"] == {"only_unassigned": True, "allow_sharing": True}, f"Auto Assign POST payload mismatch: {aa_hits}")
                wait("!!document.querySelector('[data-sonner-toast][data-type=\"warning\"]')")
                warn_toast = page.js("document.querySelector('[data-sonner-toast][data-type=\"warning\"]')?.innerText") or ""
                check("mạng mặc định" in warn_toast, f"Partial auto-assign should warn about default network: {warn_toast!r}")
                # Switching to Pool while a proxy exists and accounts have no proxy must show direct-network warnings.
                page.js("document.querySelector('[data-nav=\"pool\"]').click()")
                wait("!!document.querySelector('[data-testid=\"pool-direct-proxy-banner\"]')")
                direct_banner = page.js("document.querySelector('[data-testid=\"pool-direct-proxy-banner\"]')?.innerText") or ""
                check("8 tài khoản" in direct_banner and "mạng mặc định" in direct_banner, f"Pool direct-proxy banner mismatch: {direct_banner!r}")
                page.js("document.querySelector('[data-testid=\"btn-import-cookie\"]').click()")
                wait("!!document.querySelector('[data-testid=\"import-cookie-no-proxy-warn\"]')")
                page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
                wait("!document.querySelector('[data-testid=\"import-cookie-no-proxy-warn\"]')")
                cap = server_state["max_accounts_per_proxy"]
                server_state["proxies"] = [
                    {
                        "id": "px_full",
                        "kind": "http",
                        "name": "us-full",
                        "server": "http://127.0.0.1:18801",
                        "enabled": True,
                        "running": True,
                        "status": {"ok": True, "quality_ok": True, "country": "US", "exit_ip": "198.51.100.1", "latency_ms": 20},
                        "assigned_accounts": [{"id": f"f{i}", "label": f"Full-{i}"} for i in range(cap)],
                    },
                    {
                        "id": "px_busy",
                        "kind": "http",
                        "name": "us-busy",
                        "server": "http://127.0.0.1:18802",
                        "enabled": True,
                        "running": True,
                        "status": {"ok": True, "quality_ok": True, "country": "US", "exit_ip": "198.51.100.2", "latency_ms": 30},
                        "assigned_accounts": [{"id": f"b{i}", "label": f"Busy-{i}"} for i in range(3)],
                    },
                    {
                        "id": "px_empty",
                        "kind": "http",
                        "name": "us-empty",
                        "server": "http://127.0.0.1:18803",
                        "enabled": True,
                        "running": True,
                        "status": {"ok": True, "quality_ok": True, "country": "US", "exit_ip": "198.51.100.3", "latency_ms": 60},
                        "assigned_accounts": [],
                    },
                    {
                        "id": "px_mid",
                        "kind": "http",
                        "name": "us-mid",
                        "server": "http://127.0.0.1:18804",
                        "enabled": True,
                        "running": True,
                        "status": {"ok": True, "quality_ok": True, "country": "US", "exit_ip": "198.51.100.4", "latency_ms": 40},
                        "assigned_accounts": [{"id": "m0", "label": "Mid-0"}],
                    },
                ]
                page.js("document.querySelector('[data-testid=\"btn-guided-login\"]').click()")
                wait("!!document.querySelector('[data-testid=\"guided-default-proxy-warn\"]')")
                # Verify target account picker supports search filtering and selecting an account
                page.js("document.querySelector('[data-testid=\"guided-account-select\"]').click()")
                wait("!!document.querySelector('[data-testid=\"guided-account-search\"]')")
                page.js("(() => { const el = document.querySelector('[data-testid=\"guided-account-search\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, 'Fixture-5'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("document.querySelectorAll('[data-testid=\"guided-account-dropdown\"] [role=\"option\"]').length === 1")
                acc_opts = page.js("[...document.querySelectorAll('[data-testid=\"guided-account-dropdown\"] [role=\"option\"]')].map(el => el.innerText.trim())")
                check(acc_opts == ["Fixture-5"], f"GuidedLogin account search mismatch: {acc_opts}")
                page.js("document.querySelector('[data-testid=\"guided-account-dropdown\"] [role=\"option\"]').click()")
                wait("!document.querySelector('[data-testid=\"guided-account-dropdown\"]')")
                check("Fixture-5" in (page.js("document.querySelector('[data-testid=\"guided-account-select\"]')?.innerText") or ""), "Selected searched account not shown on trigger")
                # Switch back to Add new account so subsequent draft checks find #guided-label
                page.js("document.querySelector('[data-testid=\"guided-account-select\"]').click()")
                wait("!!document.querySelector('[data-testid=\"guided-account-dropdown\"] [role=\"option\"]')")
                page.js("document.querySelector('[data-testid=\"guided-account-dropdown\"] [role=\"option\"]').click()")
                wait("!document.querySelector('[data-testid=\"guided-account-dropdown\"]')")
                # Switch to Custom proxy and verify full-slot proxies are hidden and most-free come first
                page.js("document.querySelector('[data-testid=\"guided-proxy-mode-select\"]').click()")
                wait("document.querySelectorAll('[role=\"option\"]').length >= 2")
                page.js("(() => { const opts = [...document.querySelectorAll('[role=\"option\"]')]; opts[opts.length - 1].click(); })()")
                wait("!!document.querySelector('[data-testid=\"guided-pool-select\"]')")
                page.js("document.querySelector('[data-testid=\"guided-pool-select\"]').click()")
                wait("document.querySelectorAll('[role=\"option\"]').length >= 4")
                pool_opts = page.js("[...document.querySelectorAll('[role=\"option\"]')].map(el => el.innerText.trim())")
                check(not any("us-full" in o for o in pool_opts), f"Full-slot proxy leaked into GuidedLogin picker: {pool_opts}")
                names_order = [next((n for n in ("us-empty", "us-mid", "us-busy") if n in o), None) for o in pool_opts]
                names_order = [n for n in names_order if n]
                check(names_order == ["us-empty", "us-mid", "us-busy"], f"GuidedLogin pool picker not sorted by most free slots first: {pool_opts}")
                page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
                time.sleep(0.05)
                page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
                wait("!document.querySelector('[data-testid=\"guided-login-dialog\"]')")
                server_state["proxies"] = []

            # Docs tab: verify Full Docs / Agent Skill card, GitHub curl commands, preview toggle, and responsive width
            page.js("document.querySelector('[data-nav=\"docs\"]').click()")
            wait("!!document.querySelector('[data-testid=\"docs-skill-card\"]')")
            docs_text = page.js("document.querySelector('[data-tab-panel=\"docs\"]').innerText")
            check("raw.githubusercontent.com/HadesDev99/muse2api/main/skills/muse2api/SKILL.md" in docs_text, f"{lang}: GitHub skill curl URL missing in Docs tab")
            check("\u00b7" not in docs_text and "\u2014" not in docs_text and "\u2013" not in docs_text, f"{lang}: forbidden dash/middot in Docs tab")
            check(not re.search(r"[\u3400-\u9fff]", docs_text), f"{lang}: CJK leaked into Docs tab")
            if lang == "vi":
                page.js("document.querySelector('[data-testid=\"docs-preview-toggle\"]').click()")
                wait("!!document.querySelector('[data-testid=\"docs-full-preview\"]')")
                preview_text = page.js("document.querySelector('[data-testid=\"docs-full-preview\"]').innerText")
                for marker in ("/v1/chat/completions", "/v1/images/tasks", "/v1/videos", "/mcp", "X-Muse2api-Tool-Protocol"):
                    check(marker in preview_text, f"Docs full skill preview missing {marker}")
                for sw in [1440, 390]:
                    page.send("Emulation.setDeviceMetricsOverride", {"width": sw, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                    time.sleep(0.1)
                    d_overflow = page.js("document.documentElement.scrollWidth")
                    check(d_overflow <= sw + 1, f"Docs tab overflows viewport {sw}: {d_overflow}")
                page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                page.js("document.querySelector('[data-testid=\"docs-preview-toggle\"]').click()")
                wait("!document.querySelector('[data-testid=\"docs-full-preview\"]')")

            # Settings tab: verify smart collapse, Chat/Tool Call toggle, Tunnel setup UI, zero dashes/CJK, and responsive width
            page.js("document.querySelector('[data-nav=\"settings\"]').click()")
            wait("!!document.querySelector('[data-testid=\"tunnel-card\"]') && !!document.querySelector('[data-testid=\"settings-card-chat\"]')")
            all_settings_text = page.js("document.querySelector('[data-tab-panel=\"settings\"]').innerText")
            check("\u00b7" not in all_settings_text and "\u2014" not in all_settings_text and "\u2013" not in all_settings_text, f"{lang}: forbidden dash/middot in settings tab")
            check(not re.search(r"[\u3400-\u9fff]", all_settings_text), f"{lang}: CJK leaked into settings tab")
            if lang == "vi":
                # Smart collapse defaults: tunnel, configured password, advanced chat/agent, and runtime start collapsed
                check(bool(page.js("!!document.querySelector('[data-testid=\"settings-card-backup\"]')")), "Backup & Restore card should render in Settings")
                check(bool(page.js("!!document.querySelector('[data-testid=\"btn-backup-export\"]')")), "Backup export button should be visible by default")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-tunnel\"]')?.getAttribute('aria-expanded') === 'false'"), "Stopped tunnel should start collapsed")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-auth\"]')?.getAttribute('aria-expanded') === 'false'"), "Configured password card should start collapsed")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-chat\"]')?.getAttribute('aria-expanded') === 'false'"), "Chat & Tool Call card should start collapsed")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-runtime\"]')?.getAttribute('aria-expanded') === 'false'"), "Runtime card should start collapsed")

                # Expand Chat & Tool Call card and toggle switch live
                page.js("document.querySelector('[data-testid=\"collapse-toggle-chat\"]').click()")
                wait("!!document.querySelector('[data-testid=\"switch-tool-protocol\"]')")
                events.clear()
                page.js("document.querySelector('[data-testid=\"switch-tool-protocol\"]').click()")
                wait("document.querySelector('[data-testid=\"badge-tool-protocol\"]')?.innerText.includes('Bật')")
                rt_puts = [e for e in events if e["method"] == "PUT" and e["path"] == "/admin/runtime-settings"]
                check(len(rt_puts) == 1 and rt_puts[0]["body"] == {"tool_protocol": True}, f"Tool protocol PUT mismatch: {rt_puts}")

                # Expand Runtime card and verify live max_concurrency field updates via PUT /admin/runtime-settings
                page.js("document.querySelector('[data-testid=\"collapse-toggle-runtime\"]').click()")
                wait("!!document.querySelector('[data-testid=\"input-max-concurrency\"]')")
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"input-max-concurrency\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '6'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                page.js("document.querySelector('[data-testid=\"runtime-numbers-save\"]').click()")
                end = time.monotonic() + 3
                while not any(e["method"] == "PUT" and e["path"] == "/admin/runtime-settings" for e in events) and time.monotonic() < end:
                    time.sleep(0.05)
                wait("document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                conc_puts = [e for e in events if e["method"] == "PUT" and e["path"] == "/admin/runtime-settings"]
                check(len(conc_puts) == 1 and conc_puts[0]["body"] == {"max_concurrency": 6}, f"Max concurrency PUT mismatch: {conc_puts}")

                # Verify unified media storage control (no split save_media switch)
                check(bool(page.js("!!document.querySelector('[data-testid=\"select-media-storage\"]')")), "Missing unified media storage select")
                check(not page.js("!!document.querySelector('[data-testid=\"switch-save-media\"]')"), "Legacy switch-save-media should be removed")
                check(page.js("document.querySelector('[data-testid=\"input-media-retention\"]')?.value") == "3", "Media retention days input should start at 3")
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"input-media-retention\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '7'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                page.js("document.querySelector('[data-testid=\"runtime-numbers-save\"]').click()")
                wait("document.querySelector('[data-testid=\"settings-card-runtime\"]')?.innerText.includes('Media: 7 ngày')")
                wait("document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                mr_puts = [e for e in events if e["method"] == "PUT" and e["path"] == "/admin/runtime-settings"]
                check(len(mr_puts) == 1 and mr_puts[0]["body"] == {"media_retention_days": 7}, f"Media retention PUT mismatch: {mr_puts}")

                # Verify Settings relogin concurrency syncs as AutoImportDialog default
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"input-relogin-concurrency\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '5'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                page.js("document.querySelector('[data-testid=\"runtime-numbers-save\"]').click()")
                end = time.monotonic() + 3
                while not any(e["method"] == "PUT" and e["path"] == "/admin/runtime-settings" for e in events) and time.monotonic() < end:
                    time.sleep(0.05)
                wait("document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                page.js("document.querySelector('[data-nav=\"pool\"]').click()")
                wait("getComputedStyle(document.querySelector('[data-tab-panel=\"pool\"]')).display !== 'none' && !!document.querySelector('[data-testid=\"btn-auto-import\"]')")
                page.js("document.querySelector('[data-testid=\"btn-auto-import\"]').click()")
                wait("document.querySelector('[data-testid=\"ai-concurrency-input\"]')?.value === '5'")
                page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
                wait("!document.querySelector('[data-testid=\"auto-import-dialog\"]')")
                page.js("document.querySelector('[data-nav=\"settings\"]').click()")
                wait("getComputedStyle(document.querySelector('[data-tab-panel=\"settings\"]')).display !== 'none' && document.querySelector('[data-testid=\"input-relogin-concurrency\"]')?.value === '5'")
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"input-relogin-concurrency\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '3'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                page.js("document.querySelector('[data-testid=\"runtime-numbers-save\"]').click()")
                end = time.monotonic() + 3
                while not any(e["method"] == "PUT" and e["path"] == "/admin/runtime-settings" and e["body"] == {"auto_relogin_concurrency": 3} for e in events) and time.monotonic() < end:
                    time.sleep(0.05)
                wait("document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                time.sleep(0.15)

                # Verify auto-renewal timing inputs save live and reflect on Pool badge
                for tid in ("input-keepalive-interval", "input-relogin-batch", "input-relogin-concurrency", "input-relogin-cooldown"):
                    check(bool(page.js(f"!!document.querySelector('[data-testid=\"{tid}\"]')")), f"Missing runtime input {tid}")
                events.clear()
                page.js("(() => { const el = document.querySelector('[data-testid=\"input-keepalive-interval\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '10'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("!document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                page.js("document.querySelector('[data-testid=\"runtime-numbers-save\"]').click()")
                end = time.monotonic() + 3
                while not any(e["method"] == "PUT" and e["path"] == "/admin/runtime-settings" for e in events) and time.monotonic() < end:
                    time.sleep(0.05)
                wait("document.querySelector('[data-testid=\"runtime-numbers-save\"]').disabled")
                ka_puts = [e for e in events if e["method"] == "PUT" and e["path"] == "/admin/runtime-settings"]
                check(len(ka_puts) == 1 and ka_puts[0]["body"] == {"keepalive_interval_min": 10}, f"Keepalive interval PUT mismatch: {ka_puts}")
                page.js("document.querySelector('[data-nav=\"pool\"]').click()")
                wait("document.querySelector('[data-testid=\"pool-keepalive-badge\"]')?.innerText.includes('10p')")
                page.js("document.querySelector('[data-nav=\"settings\"]').click()")
                wait("!!document.querySelector('[data-testid=\"tunnel-card\"]')")

                for sw in [1440, 390]:
                    page.send("Emulation.setDeviceMetricsOverride", {"width": sw, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                    time.sleep(0.1)
                    t_overflow = page.js("document.documentElement.scrollWidth")
                    check(t_overflow <= sw + 1, f"Settings Tunnel overflows viewport {sw}: {t_overflow}")
                page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                page.js("document.querySelector('[data-testid=\"tunnel-start-btn\"]').click()")
                wait("document.querySelector('[data-testid=\"tunnel-live-url-input\"]')?.value === 'https://fixture-demo-1.trycloudflare.com/v1'")
                check(bool(page.js("!!document.querySelector('[data-testid=\"sidebar-tunnel-pill\"]')")), "Sidebar tunnel active pill missing when running")
                page.js("document.querySelector('[data-testid=\"tunnel-stop-btn\"]').click()")
                wait("!!document.querySelector('[data-testid=\"tunnel-start-btn\"]')")
                # Verify Domain tab and 1-click Cloudflare Login link
                page.js("(() => { const el = document.querySelector('[data-testid=\"tunnel-mode-domain\"]'); el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 })); el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 })); el.click(); })()")
                wait("!!document.querySelector('[data-testid=\"tunnel-cf-login-btn\"]')")
                page.js("document.querySelector('[data-testid=\"tunnel-cf-login-btn\"]').click()")
                wait("!!document.querySelector('[data-testid=\"tunnel-cf-open-link\"]')")

                # Verify activeTab & collapse persistence across full page reload, plus password form hides when no_auth is ON
                page.js("document.querySelector('[data-testid=\"collapse-toggle-auth\"]').click()")
                wait("document.querySelector('[data-testid=\"collapse-toggle-auth\"]')?.getAttribute('aria-expanded') === 'true'")
                check(bool(page.js("!!document.querySelector('#settings-new-pw')")), "Password form should show when no_auth is off")
                page.js("document.querySelector('[data-testid=\"switch-admin-no-auth\"]').click()")
                wait("!!document.querySelector('#confirm-secret-input')")
                page.js("(() => { const el = document.querySelector('#confirm-secret-input'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '1234'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"confirm-dialog-submit\"]').click()")
                wait("!!document.querySelector('[data-testid=\"auth-no-auth-hidden-hint\"]') && !document.querySelector('#settings-new-pw')")
                page.js("document.querySelector('[data-testid=\"switch-admin-no-auth\"]').click()")
                wait("!!document.querySelector('#confirm-secret-input')")
                page.js("(() => { const el = document.querySelector('#confirm-secret-input'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '1234'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"confirm-dialog-submit\"]').click()")
                wait("!!document.querySelector('#settings-new-pw') && !document.querySelector('[data-testid=\"auth-no-auth-hidden-hint\"]')")
                page.js("window.__reload_check=true;location.reload()")
                wait("!window.__reload_check && !!document.querySelector('[data-tab-panel=\"settings\"]') && getComputedStyle(document.querySelector('[data-tab-panel=\"settings\"]')).display !== 'none'")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-auth\"]')?.getAttribute('aria-expanded') === 'true'"), "Collapse state did not persist across reload")
                # Wait briefly for GET /admin/status to hydrate runtime_settings after reload before asserting server-backed badge text.
                try:
                    wait("document.querySelector('[data-testid=\"badge-tool-protocol\"]')?.innerText.includes('Bật')")
                except AssertionError:
                    pass
                check(page.js("document.querySelector('[data-testid=\"badge-tool-protocol\"]')?.innerText.includes('Bật')"), "Tool Call badge state lost after reload")

            # Return to pool and check 7d video capacity (seconds), warnings, filter, and responsive viewports
            page.js("document.querySelector('[data-nav=\"pool\"]').click()")
            wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")
            if lang == "vi":
                # 7 eligible accounts (i=7 missing cookies excluded): max = 7*120 = 840s.
                # i=0 avail=20s, i=1 over-cap(160s) avail=0s, i=2 avail=80s, i=3..5 avail=360s, i=6 cooling avail=0s => total 460s.
                # Recovering: i=0 -> +20s, i=1 over-cap(160-40=120 >= 120) -> +0s, i=6 cooling & resets in 30m -> +120s => total +140s!
                cap_text = (page.js("document.querySelector('[data-testid=\"pool-capacity-sec\"]')?.innerText") or "").replace(".", "").replace(",", "")
                check("~460s / 840s" in cap_text, f"Expected estimated pool capacity ~460s / 840s, got {cap_text!r}")
                used24_text = page.js("document.querySelector('[data-testid=\"pool-capacity-used-24h\"]')?.innerText") or ""
                check("120s" in used24_text, f"Expected last-24h usage 120s, got {used24_text!r}")
                rec_text = page.js("document.querySelector('[data-testid=\"pool-capacity-recovering\"]')?.innerText") or ""
                check("+140s" in rec_text, f"Expected +140s recovering in 24h (i=0 +20s and resetting cooling i=6 +120s), got {rec_text!r}")
                check(bool(page.js("!!document.querySelector('[data-testid=\"pool-next-slot\"]')")), "Expected earliest next-slot badge when cooling account exists")
                check(not page.js("!!document.querySelector('[data-testid=\"pool-expiry-banner\"]')"), "25d sessions must not trigger false expiry alarm")
                check(not page.js("!!document.querySelector('[data-testid=\"pool-direct-proxy-banner\"]')"), "Empty proxy pool must not trigger direct-network banner")
                pool_text = page.js("document.querySelector('[data-testid=\"pool-tbody\"]').innerText") or ""
                check("One-Tap" in pool_text, "One-Tap account should show subtle One-Tap sub-label")
                check("Tự gia hạn" not in pool_text, "Expiry badge should show real session days rather than promising auto-renew")
                check("Còn 25 ngày" in pool_text, "Account should show real 25-day session expiry")
                check("2.0 ngày" not in pool_text, "48h VM token expiry should not be shown on main table")
                check("fixture00000" not in pool_text, "Raw account ID should be hidden from table text")
                check("Phiên hợp lệ" not in pool_text, "Routine healthy keepalive notes should stay hidden in Note column")
                # Bulk selection bar check
                page.js("document.querySelector('[data-testid=\"pool-select-all\"]').click()")
                wait("!!document.querySelector('[data-testid=\"pool-bulk-bar\"]')")
                page.js("document.querySelector('[data-testid=\"pool-select-all\"]').click()")
                wait("!document.querySelector('[data-testid=\"pool-bulk-bar\"]')")
                # Near-limit filter + cap adjustment behind toggle
                page.js("document.querySelector('[data-testid=\"pool-near-video-pill\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===3")
                check(
                    page.js("document.querySelector('[data-testid=\"pool-filter-count\"]')?.innerText") == "3 / 8",
                    "Pool filter bar count should show 3 / 8 when filtered",
                )
                page.js("document.querySelector('[data-testid=\"pool-cap-adjust-btn\"]').click()")
                wait("!!document.querySelector('[data-testid=\"pool-video-limit-input\"]')")
                page.js("(() => { const el = document.querySelector('[data-testid=\"pool-video-limit-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '180'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===2")
                check(
                    page.js("document.querySelector('[data-testid=\"pool-tbody\"]').innerText.includes('Fixture-1')"),
                    "Cap 180s (warn at 120s) filter should match Fixture-1",
                )
                # At cap=180s: max=7*180=1260s; avail = (80 + 20 + 140 + 3*180 + 0) = 780s; recovering = 20 + 40 + 180 = 240s.
                cap_180 = (page.js("document.querySelector('[data-testid=\"pool-capacity-sec\"]')?.innerText") or "").replace(".", "").replace(",", "")
                check("780s / 1260s" in cap_180, f"Expected updated pool capacity 780s / 1260s, got {cap_180!r}")
                rec_180 = page.js("document.querySelector('[data-testid=\"pool-capacity-recovering\"]')?.innerText") or ""
                check("+240s" in rec_180, f"Expected +240s recovering at 180s cap, got {rec_180!r}")
                page.js("(() => { const el = document.querySelector('[data-testid=\"pool-video-limit-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '120'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===3")
                page.js("document.querySelector('[data-testid=\"pool-near-video-pill\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")
                check(
                    "8" in (page.js("document.querySelector('[data-testid=\"pool-filter-count\"]')?.innerText") or ""),
                    "Pool filter bar count should show total 8 after clearing filter",
                )

            for width in ([1440] if args.probe_only else [1920, 1440, 1280, 768, 390]):
                page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                time.sleep(0.15)
                m = page.js(
                    """(()=>{const bodyW=document.documentElement.scrollWidth;const tbl=document.querySelector('[data-slot="table-container"]');const note=document.querySelector('td[data-col="note"]');return {viewport:innerWidth,bodyW,tblClient:tbl?tbl.clientWidth:0,tblScroll:tbl?tbl.scrollWidth:0,noteWrap:note?getComputedStyle(note).whiteSpace:''}})()"""
                )
                assert m["bodyW"] <= width + 1, f"Page overflows viewport {width}: {m}"
                assert m["noteWrap"] == "normal", f"Notes must wrap: {m}"
                if width >= 1280:
                    assert m["tblScroll"] <= m["tblClient"] + 2, f"Desktop table needs horizontal scroll at {width}: {m}"

            # Dialogs smoke check + draft persistence when closed and reopened
            page.js("document.querySelector('[data-testid=\"btn-guided-login\"]').click()")
            wait("!!document.querySelector('[data-testid=\"guided-login-dialog\"]')")
            if lang == "vi":
                page.js("(() => { const el = document.querySelector('#guided-label'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, 'draft-muse-acc'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
            page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
            wait("!document.querySelector('[data-testid=\"guided-login-dialog\"]')")
            if lang == "vi":
                page.js("document.querySelector('[data-testid=\"btn-guided-login\"]').click()")
                wait("document.querySelector('#guided-label')?.value === 'draft-muse-acc'")
                page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
                wait("!document.querySelector('[data-testid=\"guided-login-dialog\"]')")

            page.js("document.querySelector('[data-testid=\"btn-invites\"]').click()")
            wait("!!document.querySelector('[data-testid=\"invite-dialog\"]') && document.querySelector('[data-testid=\"invite-dialog\"]').innerText.includes('Fixture-0')")
            page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
            wait("!document.querySelector('[data-testid=\"invite-dialog\"]')")

            if lang == "vi":
                # Auto-import concurrency picker, run-in-background hide button, and persistent header progress pill
                events.clear()
                page.js("document.querySelector('[data-testid=\"btn-auto-import\"]').click()")
                wait("!!document.querySelector('[data-testid=\"auto-import-dialog\"]') && !!document.querySelector('[data-testid=\"ai-concurrency-input\"]')")
                check(page.js("document.querySelector('[data-testid=\"ai-concurrency-input\"]').value") == "3", "AutoImport default concurrency should be 3")
                page.js("(() => { const el = document.querySelector('[data-testid=\"ai-concurrency-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '4'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("(() => { const el = document.querySelector('#ai-lines'); const s = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; s.call(el, 'a1@example.com|Pass1!\\na2@example.com|Pass2!\\na3@example.com|Pass3!'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                page.js("document.querySelector('[data-testid=\"auto-import-dialog\"] button[type=\"submit\"]').click()")
                wait("!!document.querySelector('[data-testid=\"ai-hide-btn\"]')")
                ai_starts = [e for e in events if e["method"] == "POST" and e["path"] == "/admin/auto-import/start"]
                check(len(ai_starts) == 1 and ai_starts[0]["body"].get("concurrency") == 4, f"AutoImport start concurrency mismatch: {ai_starts}")
                page.js("document.querySelector('[data-testid=\"ai-hide-btn\"]').click()")
                wait("!document.querySelector('[data-testid=\"auto-import-dialog\"]') && !!document.querySelector('[data-testid=\"header-auto-import-pill\"]')")
                # Check desktop pill text at 1440px and compact mobile pill + zero overflow at 390px
                page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                time.sleep(0.1)
                pill_text = page.js("document.querySelector('[data-testid=\"header-auto-import-pill\"]').innerText")
                check("1/3" in pill_text and "cần tay" in pill_text, f"Background auto-import desktop pill text unexpected: {pill_text}")
                page.js("document.querySelector('[data-nav=\"settings\"]').click()")
                wait("!!document.querySelector('[data-testid=\"header-auto-import-pill\"]')")
                page.send("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                time.sleep(0.1)
                mob_pill_text = page.js("document.querySelector('[data-testid=\"header-auto-import-pill\"]').innerText")
                check("1/3" in mob_pill_text and "!1" in mob_pill_text, f"Background auto-import mobile pill text unexpected: {mob_pill_text}")
                check(page.js("document.documentElement.scrollWidth") <= 391, "Header background pill caused 390px overflow")
                page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                # Clicking header pill re-opens AutoImportDialog; stopping clears the pill
                page.js("document.querySelector('[data-testid=\"header-auto-import-pill\"]').click()")
                wait("!!document.querySelector('[data-testid=\"auto-import-dialog\"]')")
                page.js("document.querySelector('[data-testid=\"auto-import-dialog\"] [data-slot=\"dialog-footer\"] button').click()")
                wait("!document.querySelector('[data-testid=\"header-auto-import-pill\"]')")
                page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
                wait("!document.querySelector('[data-testid=\"auto-import-dialog\"]')")
                page.js("document.querySelector('[data-nav=\"pool\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")
                server_state["auto_import_job"] = None

            # Update dialog readability, zero horizontal overflow, badge vs close separation, and collapsible history
            page.js("document.querySelector('[data-testid=\"update-banner\"] button:nth-of-type(2)').click()")
            wait("!!document.querySelector('[data-testid=\"update-dialog\"]')")
            upd_text = page.js("document.querySelector('[data-testid=\"update-dialog\"]').innerText")
            check("\u00b7" not in upd_text and "\u2014" not in upd_text and "\u2013" not in upd_text, f"{lang}: forbidden dash/middot in UpdateDialog")
            check(not re.search(r"[\u3400-\u9fff]", upd_text), f"{lang}: CJK leaked into UpdateDialog")
            for uw in ([1440] if args.probe_only else [1440, 390]):
                page.send("Emulation.setDeviceMetricsOverride", {"width": uw, "height": 900, "deviceScaleFactor": 1, "mobile": False})
                time.sleep(0.12)
                um = page.js(
                    f"""(() => {{
                        const dlg = document.querySelector('[data-testid="update-dialog"]');
                        const badge = dlg.querySelector('[data-testid="repo-badge"]');
                        const closeBtn = dlg.querySelector('button svg.lucide-x')?.closest('button');
                        const footer = dlg.querySelector('[data-slot="dialog-footer"]');
                        const card = dlg.querySelector('[data-testid="release-card-{VERSION}"]');
                        const dr = dlg.getBoundingClientRect();
                        const br = badge.getBoundingClientRect();
                        const cr = closeBtn.getBoundingClientRect();
                        const fr = footer.getBoundingClientRect();
                        const overlap = !(br.right <= cr.left - 2 || br.left >= cr.right + 2 || br.bottom <= cr.top - 2 || br.top >= cr.bottom + 2);
                        return {{
                            scrollW: dlg.scrollWidth,
                            clientW: dlg.clientWidth,
                            badgeRightIn: br.right <= dr.right - 2,
                            badgeCloseOverlap: overlap,
                            footerVisible: fr.bottom <= dr.bottom + 2,
                            cardBullets: card ? card.querySelectorAll('li').length : 0,
                            earlierOpen: !!dlg.querySelector('[data-testid="earlier-versions-list"]'),
                        }};
                    }})()"""
                )
                check(um["scrollW"] <= um["clientW"] + 1, f"{lang}@{uw}: UpdateDialog horizontal overflow: {um}")
                check(um["badgeRightIn"], f"{lang}@{uw}: UpdateDialog badge clipped at right edge: {um}")
                check(not um["badgeCloseOverlap"], f"{lang}@{uw}: UpdateDialog badge overlaps close button: {um}")
                check(um["footerVisible"], f"{lang}@{uw}: UpdateDialog footer pushed out of viewport: {um}")
                check(um["cardBullets"] >= 2, f"{lang}@{uw}: UpdateDialog latest release should split into bullets: {um}")
                check(not um["earlierOpen"], f"{lang}@{uw}: UpdateDialog earlier versions should start collapsed: {um}")
            page.send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
            if lang == "vi" and args.screenshots:
                args.screenshots.mkdir(parents=True, exist_ok=True)
                shot = page.send("Page.captureScreenshot", {"format": "png"})
                data_b64 = (shot.get("result") or shot).get("data", "")
                if data_b64:
                    (args.screenshots / "update_dialog_vi.png").write_bytes(base64.b64decode(data_b64))
            page.js("document.querySelector('[data-testid=\"toggle-earlier-versions\"]')?.click()")
            wait("!!document.querySelector('[data-testid=\"earlier-versions-list\"]')")
            if lang == "vi":
                # Confirming update must dismiss ConfirmDialog immediately and reveal UpdateDialog progress instead of freezing behind a modal overlay.
                server_state["upgrade_release"] = False
                page.js("document.querySelector('[data-testid=\"upgrade-now-btn\"]').click()")
                wait("!!document.querySelector('[data-testid=\"confirm-dialog-submit\"]')")
                page.js("document.querySelector('[data-testid=\"confirm-dialog-submit\"]').click()")
                wait("!document.querySelector('[data-testid=\"confirm-dialog-submit\"]') && !!document.querySelector('[data-testid=\"update-progress\"]')")
                server_state["upgrade_release"] = True
                wait("!document.querySelector('[data-testid=\"update-progress\"]')")
            page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}))")
            wait("!document.querySelector('[data-testid=\"update-dialog\"]')")

        assert not page.js("window.__errors"), page.js("window.__errors")
        assert not feature_errors, feature_errors
        print("PASS: shadcn Admin UI layout, VI/EN, zero CJK, zero dashes/middots, lazy video, dialogs")
    finally:
        if page:
            try:
                page.send("Browser.close")
            except Exception:
                pass
            page.close()
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        time.sleep(0.2)
        log.close()
        server.shutdown()
        server.server_close()
