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
VERSION = json.loads((ROOT / "version.json").read_text())["version"]
now = int(time.time())
accounts = [
    {
        "id": "fixture" + str(i).zfill(5),
        "label": "Fixture-" + str(i),
        "enabled": True,
        "ok": True,
        "essential_ok": True,
        "cookie_count": 12,
        "proxy": None,
        "note": "会话有效 \u00b7 自动保活 (VM: RUNNING)" if i % 2 == 0 else "Session valid, auto keep-alive (VM standby)",
        "last_used": now - 43200,
        "expires_at": now + 172800,
        "video_enabled": True,
        "video_24h_count": 2 if i == 0 else (3 if i == 1 else (1 if i == 2 else 0)),
        "video_7d_count": 5 if i == 0 else (6 if i == 1 else (2 if i == 2 else 0)),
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
    "media_retention_days": 3,
    "max_tasks": 2000,
    "public_base": "",
}
server_state = {
    "mode": "update",
    "max_accounts_per_proxy": 5,
    "slow_seq": 0,
    "slow_release": False,
    "retry_429_hits": 0,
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
            data = {"authenticated": True, "password_configured": True, "auth_required": True, "setup_needs_key": False}
            kind = "application/json"
        elif path == "/admin/accounts":
            data = {"accounts": accounts, "stats": {"total": 8, "healthy": 8}}
            kind = "application/json"
        elif path == "/admin/proxies":
            data = {
                "proxies": [],
                "wireproxy_available": True,
                "port_range": [18801, 18820],
                "max_accounts_per_proxy": server_state["max_accounts_per_proxy"],
                "stats": {"total": 0, "enabled": 0, "healthy": 0, "wireguard": 0, "bound_accounts": 0},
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
                "local_version": "1.6.10",
                "remote_version": VERSION if known else "",
                "local_sha": "aaaaaaa",
                "remote_sha": "bbbbbbb" if known else "",
                "up_to_date": False if known else None,
                "has_update": known,
                "check_error": "" if known else "fixture remote unavailable",
                "managed_deployment": False,
                "highlights": ["fixture update"],
                "highlights_en": ["fixture update"],
                "recent_commits": [],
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
        elif path == "/admin/proxies/auto-assign":
            data = json.dumps({
                "ok": True,
                "assigned": [],
                "assigned_count": 0,
                "remaining_unassigned": 0,
                "proxies": [],
                "wireproxy_available": True,
                "port_range": [18801, 18820],
                "max_accounts_per_proxy": server_state["max_accounts_per_proxy"],
                "stats": {"total": 0, "enabled": 0, "healthy": 0, "wireguard": 0, "bound_accounts": 0},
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

            # Lazy video check in Media tab
            page.js("document.querySelector('[data-nav=\"media\"]').click()")
            wait("document.querySelectorAll('[data-testid=\"media-grid\"] [data-tile-name]').length===2")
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

            # Tasks tab duration localization
            page.js("document.querySelector('[data-nav=\"tasks\"]').click()")
            wait("document.querySelector('[data-testid=\"tasks-tbody\"]').textContent.includes('fixture-task')")
            tasks_text = page.js("document.querySelector('[data-testid=\"tasks-tbody\"]').innerText")
            check("Fixture-0" in tasks_text, f"{lang}: task account label missing")
            words = ["Queue", "Generate", "Total"] if lang == "en" else ["Chờ", "Tạo", "Tổng"]
            for w in words:
                check(w in tasks_text, f"{lang}: task duration missing {w}")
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
                wait("document.querySelector('[data-testid=\"studio-workspace\"]').innerText.includes('POST /v1/images/tasks')")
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
                    and [p["body"].get("prompt") for p in batch_posts] == ["Batch scene one", "Batch scene two", "Batch scene three"],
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
                # Smart collapse defaults: stopped tunnel & already-configured password start collapsed
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-tunnel\"]')?.getAttribute('aria-expanded') === 'false'"), "Stopped tunnel should start collapsed")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-auth\"]')?.getAttribute('aria-expanded') === 'false'"), "Configured password card should start collapsed")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-chat\"]')?.getAttribute('aria-expanded') === 'true'"), "Chat & Tool Call card should start expanded")

                # Live Tool Call switch toggle updates badge and persists via PUT /admin/runtime-settings
                events.clear()
                page.js("document.querySelector('[data-testid=\"switch-tool-protocol\"]').click()")
                wait("document.querySelector('[data-testid=\"badge-tool-protocol\"]')?.innerText.includes('Bật')")
                rt_puts = [e for e in events if e["method"] == "PUT" and e["path"] == "/admin/runtime-settings"]
                check(len(rt_puts) == 1 and rt_puts[0]["body"] == {"tool_protocol": True}, f"Tool protocol PUT mismatch: {rt_puts}")

                # Verify live max_concurrency field updates via PUT /admin/runtime-settings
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

                # Verify activeTab & collapse persistence across full page reload
                page.js("document.querySelector('[data-testid=\"collapse-toggle-auth\"]').click()")
                wait("document.querySelector('[data-testid=\"collapse-toggle-auth\"]')?.getAttribute('aria-expanded') === 'true'")
                page.js("window.__reload_check=true;location.reload()")
                wait("!window.__reload_check && !!document.querySelector('[data-tab-panel=\"settings\"]') && getComputedStyle(document.querySelector('[data-tab-panel=\"settings\"]')).display !== 'none'")
                check(page.js("document.querySelector('[data-testid=\"collapse-toggle-auth\"]')?.getAttribute('aria-expanded') === 'true'"), "Collapse state did not persist across reload")
                check(page.js("document.querySelector('[data-testid=\"badge-tool-protocol\"]')?.innerText.includes('Bật')"), "Tool Call badge state lost after reload")

            # Return to pool and check 7d video near-limit warnings, filter, and responsive viewports
            page.js("document.querySelector('[data-nav=\"pool\"]').click()")
            wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")
            if lang == "vi":
                check(
                    page.js("document.querySelectorAll('[data-testid=\"badge-video-near-limit\"]').length === 2"),
                    "Expected 2 near-video-limit badges for default 7d threshold 4",
                )
                page.js("document.querySelector('[data-testid=\"pool-near-video-pill\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===2")
                page.js("(() => { const el = document.querySelector('[data-testid=\"pool-video-warn-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '6'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===1")
                check(
                    page.js("document.querySelector('[data-testid=\"pool-tbody\"]').innerText.includes('Fixture-1')"),
                    "Threshold 6 filter should match Fixture-1",
                )
                page.js("(() => { const el = document.querySelector('[data-testid=\"pool-video-warn-input\"]'); const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; s.call(el, '4'); el.dispatchEvent(new Event('input', { bubbles: true })); })()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===2")
                page.js("document.querySelector('[data-testid=\"pool-near-video-pill\"]').click()")
                wait("document.querySelectorAll('[data-testid=\"pool-tbody\"] tr[data-account-id]').length===8")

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
