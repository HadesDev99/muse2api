# MUSE2API

<p align="center">
  <img src="https://img.shields.io/badge/Version-2.5.0-brightgreen" alt="Version 2.5.0" />
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue?logo=python" alt="Python Version" />
  <img src="https://img.shields.io/badge/Rust-Tokio%20Noise%20Worker-orange?logo=rust" alt="Rust Worker" />
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker" alt="Docker" />
  <img src="https://img.shields.io/badge/API-OpenAI%20%7C%20Anthropic%20%7C%20Gemini%20%7C%20MCP-green" alt="OpenAI, Anthropic, Gemini, and MCP Compatible" />
  <img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="License" />
</p>

<p align="center">
  <strong>English</strong> | <a href="README.md">Tiếng Việt</a>
</p>

Turn all multimodal capabilities of **[muse.ai](https://muse.ai/)** (AI chat with reasoning streams, Muse Image 2 generation/editing, Muse Video 2 generation with synced native audio) into an **API Gateway compatible with OpenAI, Anthropic, Gemini, and MCP**.

Muse2API uses a **Rust Tokio Noise Worker (`muse-noise-worker`)** that connects directly to Muse servers over the encrypted `Noise_XX_25519_AESGCM_SHA256` protocol (no Chromium on the hot path), paired with **persistent coalesced-batch SQLite + `O(1)/O(log N)` indexed scheduler**, a **single-process WireGuard (`wiremux v2.0.2` Rust) / HTTP / SOCKS5 proxy pool**, and a **built-in Cloudflare Tunnel**. Container RAM drops by roughly **88%**, scaling up to **10,000 concurrent async tasks** without holding Python threads and smoothly managing tens of thousands of accounts.

> **100% clean Vietnamese & English UI** (Vietnamese by default, switchable directly in Web Admin or the macOS / Windows desktop app), independently developed from the foundation of [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api).

---

## Key Features (v2.5.0)

- **One-Click Encrypted Backup & Zero-Restart Hot Restore (`v2.5.0`)**: Exports all operational state (Muse accounts, proxies, WireGuard configs, VPN accounts, runtime/queue settings, and Cloudflare Tunnel config/credentials) as a plain `.zip` or password-encrypted `.m2abak` archive directly from **Settings > Backup & Restore** (Web & Desktop App) or `/admin/backup/*`, with per-file SHA-256 verification, schema compatibility checks, automatic `data/backups/pre-restore-*.zip` safety snapshots, zero-restart hot-reload, and automatic rollback on failure.
- **Session Hardening, Resumable Downloads & Streamlined Proxy / Settings (`v2.5.0`)**: Aligns Chrome TLS/UA/Client Hints headers and Falco telemetry timezone with each proxy region, adds resumable HTTP Range media downloads across Rust and Python Noise workers, schedules healthy accounts first with multi-account auth failover; simplifies Proxy Pool status to 3 clear states (`Good` with ms, `Temporary error`, `Region blocked`), never hard-disabling proxies on transient timeout/5xx errors, with a single global `auto_switch_proxy` toggle; unifies `queue_timeout` into `data/runtime-settings.json`, exposes overridden `.env` keys with `POST /admin/runtime-settings/reset`, merges media storage into 1 unified 3-mode selector, warns when `Public Base URL` overrides an active Tunnel, and syncs Auto-Import default concurrency from Settings.
- **Optional VPN Login Proxy & Account Auto-Restore (`v2.4.0`)**: Supports optional Pool or custom HTTP/SOCKS5 proxies for Surfshark/Proton login, re-authentication, and silent cookie refresh with 1-click proxy edit/removal, 6-second preflight before Chrome launch, clean proxy vs session error separation, and pool issue alerts; automatically restores Muse accounts paused solely by temporary proxy outages once proxies recover or capacity opens.
- **Parallel Auto-Import / Auto Re-Login & Video Stability (`v2.4.0`)**: Runs Auto-Import and Auto Re-Login in parallel (1 to 10 threads, default 3) with in-flight proxy slot locking; adds GeoJS fallback, video `budget_exhausted` and formatting error detection across Rust and Python workers, decaying `video_fail_streak` demotion, automatic region cooldown reset on proxy change, `seconds` alias on `POST /v1/videos`, and duration-tiered default video timeouts.
- **In-App Surfshark / Proton VPN Management & Auto Session Refresh (`v2.3.0`)**: 1-click browser login (real Chrome on host/Desktop or virtual Xvfb display inside Docker) to auto-provision and IP-check WireGuard tunnels; persists an isolated Chromium profile per VPN account to silently refresh expired cookies or Cloudflare blocks, auto-fetches subscription expiry and auto-renew status with 7-day warnings and manual notes, and upgrades the Proxy Pool tab with search, filters, pagination, batch actions, and port range `18801 to 18900`.
- **Passwordless Local Admin, 1-Command Recovery & Safe Upgrades (`v2.3.0`)**: Lets local deployments skip the admin password while keeping `/v1/*` and remote Tunnel access protected by `MUSE2API_KEY`, ships 100% local emergency recovery scripts for macOS/Linux/Windows, chains expired Muse account auto re-login in batches of 5, and guards upgrades across Web and Desktop App with `/admin/update/preflight`, browser process cleanup, and SQLite checkpointing.
- **10,000-Concurrency Async Architecture & 64-Shard Rust Noise Worker (`v2.2.0`)**: Image generation, video generation, and all 4 SSE chat endpoints stream directly through a non-blocking HTTP keep-alive bridge on `uvloop` (zero Python threads held while waiting), backed by a 64-shard `NoisePool` (16,384 warm connections), disk-spooled reference media (`ref_spool`) to keep RAM flat, coalesced background SQLite batching, and `O(1)` account pool waiters supporting live `max_concurrency` tuning from `1 to 10000`.
- **Account Block Detection, Auto Re-Login & Pool Bulk Actions (`v2.2.0`)**: Detects `checkpoint`, `banned`, `age_verification`, `vm_disabled`, `waitlist`, and `reactivation` states during guided login, auto-import, and live execution; stores credentials locally for automatic re-login on session expiry (including automatic 6-digit OTP polling for `tempmail.plus` and OTP URLs); adds multi-select bulk actions in the Pool tab (enable, disable, refresh quota, clear cooldown, auto re-login, and delete).
- **Hardened `wiremux v2.0.2` Proxy Engine & Transport Failover (`v2.2.0`)**: Upgrades the bundled `wiremux` sidecar to `v2.0.2` (guards TCP socket handles against ABA reuse, fixes `SocketSet` leaks under churn, raises TCP buffers to 256 KiB and 1,024 sockets per tunnel, adds 30-minute stale DNS fallback, and proactively re-handshakes WireGuard on timer errors); separates proxy/network faults from account errors for clean proxy and account failover.
- **Weekly Per-Second Video Quota & Capacity (`v2.1.0`)**: Reads real duration directly from MP4/WebM headers (without loading the full file into RAM) and tracks each account's Meta `weekly_reset_at` (auto-advancing if shut down past the reset date and detecting mid-week early resets from the server). The scheduler prefers the account with the fewest seconds used; the Pool tab displays a **7-day video capacity** card showing available seconds vs total capacity, seconds recovering in the next 24 hours, near-cap warnings, and an editable default `120s/acc` cap.
- **Parallel Studio & Multimodal Media**: Supports `muse-image-2.0` (2K) and `muse-video-2.0` (single clips from **4 to 30 seconds**, 720p, 24fps, native audio, all 6 aspect ratios, `@Image1` / `@Video1` / `@Audio1` tags, `edit` / `extend` modes). Studio supports `1 to 20` parallel threads, batched multi-line prompts, and separate budgets for queue wait time vs execution time so long-queued jobs are not cut off early.
- **Full AI Coding Agent, SDK & MCP Compatibility**: Supports `/v1/chat/completions`, `/v1/responses` (+ `/compact` + `function_call`), `/v1/messages` (+ `/count_tokens`), native Gemini `/v1beta/models` (`:generateContent`, `:streamGenerateContent`), and MCP Server `POST /mcp` / Stdio (`ask_muse`, `muse_generate_image`, `muse_edit_image`, `muse_generate_video`, `muse_quota`). Includes session-nonce-protected Tool Calling, schema-validated JSON output (`json_schema`), separated reasoning streams (`reasoning_content` / `thinking`), multi-turn session cache (`ThreadCache`), RTK tool-output compression, and 1-click setup for 6 AI CLIs in the Docs tab. See the real-world **13 Agents & 5 SDKs 100% PASS** report in [docs/AGENT_COMPATIBILITY_REPORT.md](docs/AGENT_COMPATIBILITY_REPORT.md).
- **4-Layer Quality Proxy Pool & Built-in Cloudflare Tunnel**: Supports multiplexed WireGuard `.conf` tunnels inside a single Rust process via **[wiremux](https://github.com/HadesDev99/wiremux)** (~1 MB binary, ~4 to 6 MB RAM for dozens to hundreds of tunnels, in-tunnel DNS lookup, zero-drop hot-reload, both HTTP and SOCKS5) plus external HTTP/SOCKS5 proxies, 4-layer IP quality checks with auto-quarantine and failover to clean proxies, and configurable `1 to 1000` accounts per proxy. Includes 1-click Quick Tunnel and Custom Domain OAuth (API-only by default, blocking remote access to the admin panel).
- **Durable Storage & Zero-Restart Hot Settings**: Defaults to SQLite `DELETE` journal mode (`synchronous=FULL`) to prevent corruption on Docker VirtioFS, paired with an atomic `muse2api.accounts.backup.json` self-healing mirror. VM reset and quota reads run over pure HTTP. All operational settings (including `max_concurrency` `1 to 10000`, `queue_timeout`, Tool Calling, MCP, and RTK) update live and persist in `data/runtime-settings.json`.
- **Hardened Security by Default**: Constant-time API key comparison (`hmac.compare_digest`), `X-Content-Type-Options: nosniff` + `Content-Security-Policy: default-src 'none'; sandbox` on `/v1/media/*`, local file reads and SSRF blocked by default, `chmod 600` on `.env`, and Docker binds to `127.0.0.1` by default.

---

## Architecture & Directory Structure

```text
Client (OpenAI / Anthropic / Gemini SDK / Coding Agents / MCP / Web Studio)
        │
        ▼
FastAPI Gateway (:18610) + SQLite (data/muse2api.db + atomic backup)
        ├──► Rust Tokio Noise Worker (127.0.0.1:18619) ──► Noise WS Pool ──► muse.ai
        ├──► WireGuard / HTTP / SOCKS5 Proxy Pool (wiremux 1-process :18801..18820)
        ├──► Built-in Cloudflare Tunnel (cloudflared, API-only remote guard)
        └──► Chromium CDP (used only for Guided Login / Auto-Import / Fallback)
```

```text
.
├── src/muse2api/        # Python backend (FastAPI, scheduler, SQLite store, proxy pool, tunnel, MCP)
│   └── static/          # Static assets and single-file admin.html compiled from web/
├── rust-worker/         # Rust Tokio Noise Worker sidecar (muse-noise-worker)
├── web/                 # Admin UI source (React + Vite + Tailwind + shadcn/ui)
├── desktop/             # Tauri v2 desktop app for macOS and Windows
├── skills/muse2api/     # Public Agent Skill (SKILL.md embedded into admin.html)
├── docs/                # Technical docs (agent report, queue design, versioning)
├── deploy/              # systemd and Nginx deployment configs
├── tools/               # admin.html build tool and PR-first SemVer release workflow
└── tests/               # Offline test suites (Python, Node.js, Rust, Chromium layout)
```

---

## Quick Start

### Desktop App (macOS & Windows, 1-Click Install)

Download the `.dmg` (macOS Apple Silicon) or `.exe` / `.msi` (Windows x64) installer from [GitHub Releases](https://github.com/HadesDev99/muse2api/releases/latest). The app supports built-in auto-updates; see [desktop/README.md](desktop/README.md) for details.

- **End-to-end setup & walkthrough video (1080p, 4m 37s, Vietnamese)**: [Download or watch muse2api-tutorial-vi.mp4](https://github.com/HadesDev99/muse2api/releases/download/v2.0.1/muse2api-tutorial-vi.mp4)

### Option 1: Docker Compose (Recommended for Servers / VPS)

The multi-stage pure-Rust Dockerfile compiles both **`muse-noise-worker`** and **`wiremux`** in a single container (no Go required):

```bash
git clone https://github.com/HadesDev99/muse2api.git
cd muse2api
cp .env.example .env && chmod 600 .env
# Edit MUSE2API_KEY in .env to a strong secret key of your own
docker compose up -d --build
```

Check worker readiness (`rust_worker: true`):

```bash
curl -s http://127.0.0.1:18610/readyz
```

Open the admin dashboard at `http://127.0.0.1:18610/admin` (or via SSH tunnel on a VPS: `ssh -L 18610:127.0.0.1:18610 user@your-vps`). On first local visit, you can either set an **admin password/PIN** or choose **Skip, no admin password** (applies to local access only; API `/v1/*` and remote Tunnel admin access stay protected by `MUSE2API_KEY`). You can toggle this mode anytime under **Settings > Admin Password** (or set `MUSE2API_ADMIN_NO_AUTH=1` in `.env`).

> **Default network note**: `docker-compose.yml` binds only to `127.0.0.1:18610:18610` to avoid exposing the admin UI to the Internet. Use the built-in Cloudflare Tunnel (API-only mode) or a Caddy/Nginx reverse proxy with TLS when exposing the API publicly.

### Option 2: Direct Install on Linux / macOS (Without Docker)

```bash
# 1. System packages (Ubuntu / Debian)
sudo apt-get update && sudo apt-get install -y chromium ffmpeg fonts-wqy-zenhei python3 python3-pip python3-venv curl

# 2. Python environment
git clone https://github.com/HadesDev99/muse2api.git /opt/muse2api
cd /opt/muse2api
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && chmod 600 .env

# 3. Build Rust Noise Worker (recommended to unlock 1000+ concurrency)
(cd rust-worker && cargo build --release)

# 4. Run in the background via systemd
sudo cp deploy/muse2api.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now muse2api
```

*(If Rust is not installed, the service falls back to the Python Noise client in `src/muse2api/noise_client.py`.)* A sample Nginx config tuned to avoid SSE timeouts is provided at [deploy/nginx.example.conf](deploy/nginx.example.conf). When deploying on a VPS behind Nginx/Caddy, change `--host 0.0.0.0` in `deploy/muse2api.service` to `--host 127.0.0.1` so port `18610` is not exposed directly to the Internet.

### Recommended Security Setup for Public API Exposure (Separate Front Key)

`/admin/*` and `/v1/*` share `MUSE2API_KEY`. When sharing the API with external apps, keep Muse2API listening on `127.0.0.1:18610` and put Caddy/Nginx in front checking a separate `MUSE_FRONT_KEY`, forwarding only `/v1/*`, `/v1beta/*`, and `/mcp` while blocking all `/admin/*` paths:

```caddyfile
api.example.com {
  @media {
    method GET HEAD
    path /v1/media/*
  }
  handle @media {
    reverse_proxy 127.0.0.1:18610
  }
  @authed {
    path /v1/* /v1beta/* /mcp
    header Authorization "Bearer {$MUSE_FRONT_KEY}"
  }
  handle @authed {
    reverse_proxy 127.0.0.1:18610 {
      header_up Authorization "Bearer {$MUSE2API_KEY}"
      flush_interval -1
      transport http {
        read_timeout 720s
      }
    }
  }
  handle {
    respond 404
  }
}
```

---

## Managing Accounts, Proxies & Tunnels

Directly from the `/admin` UI:

1. **Add Muse Accounts (Accounts tab)**:
   - **Muse Login (Recommended)**: opens an isolated browser streamed to the web UI so you can log in and capture all cookies automatically (including `httpOnly`).
   - **Bulk Auto-Import**: paste a list of `email|password|2FA` (or `email|password|2FA|cookies`) to sign in and assign proxies automatically.
   - **Manual Cookie Import**: paste a `hatch_sess=...` string or multiple `label | cookie string` lines.
2. **Built-in Proxy Pool (Proxies tab)**:
   - Import WireGuard `.conf` files (multiplexed in a single `wiremux` process on loopback ports `18801` to `18820`, rejecting duplicate `PrivateKey` entries) or HTTP/SOCKS5 (`name | socks5://user:pass@host:port`).
   - Runs 4-layer IP quality checks, auto-quarantines region-blocked proxies, and load-balances `1 to 1000` accounts per proxy (never silently falling back to direct egress when a proxy is down).
3. **Public Tunnel (Settings tab)**:
   - Enable a 1-click **Quick Tunnel** or connect a **Custom Domain** via Cloudflare OAuth. Exposes only `/v1/*`, `/v1beta/*`, and `/mcp` by default while blocking all `/admin/*` routes from the Internet.

---

## API Usage Examples

> **Quick-install the full docs as an Agent Skill** (for Claude Code, Codex, Cursor, Antigravity):
> ```bash
> mkdir -p ~/.claude/skills/muse2api && curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/skills/muse2api/SKILL.md -o ~/.claude/skills/muse2api/SKILL.md
> ```

All endpoints accept `Authorization: Bearer <MUSE2API_KEY>` or `x-api-key: <MUSE2API_KEY>` (Gemini `/v1beta` also accepts `x-goog-api-key`).

### 1. Chat (OpenAI `/v1/chat/completions`, `/v1/responses` & Anthropic `/v1/messages`)

```bash
# OpenAI Chat Completions (SSE streaming)
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [{"role": "user", "content": "Write a Python function to check if a number is prime"}],
    "stream": true
  }'

# Anthropic Messages
curl -X POST "http://127.0.0.1:18610/v1/messages" \
  -H "x-api-key: $MUSE2API_KEY" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "claude-sonnet-4",
    "max_tokens": 1024,
    "messages": [{"role": "user", "content": "Briefly explain how queue locking works"}]
  }'
```

### 2. Native Gemini (`/v1beta/models`) & MCP Server (`POST /mcp`)

```bash
# Gemini native generateContent
curl -X POST "http://127.0.0.1:18610/v1beta/models/gemini-2.5-pro:generateContent" \
  -H "x-goog-api-key: $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"contents": [{"role": "user", "parts": [{"text": "Hello Muse2API"}]}]}'
```

The built-in MCP Server at `POST /mcp` (and CLI `PYTHONPATH=src python -m muse2api.mcp_server`) exposes 5 JSON-RPC 2.0 tools: `ask_muse`, `muse_generate_image`, `muse_edit_image`, `muse_generate_video`, and `muse_quota` (inspired by [shroomgaze/muse-app](https://github.com/shroomgaze/muse-app), MIT).

### 3. Image Generation & Editing (`muse-image-2.0`)

```bash
# Async flow recommended to avoid proxy timeouts
curl -X POST "http://127.0.0.1:18610/v1/images/tasks" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-image-2.0",
    "prompt": "Shiba Inu in an astronaut suit, cinematic lighting, sharp focus",
    "size": "16:9",
    "response_format": "url"
  }'
# Then poll GET /v1/images/tasks/<id> and download via GET /v1/images/tasks/<id>/content
```

Synchronous generation is also available via `POST /v1/images/generations`, and multi-image editing via `POST /v1/images/edits` (JSON `images[]` or multipart).

### 4. Video Generation (`muse-video-2.0`, 4 to 30 seconds, native audio)

```bash
# Step 1: Create a video task (6 ratios: 21:9, 16:9, 4:3, 1:1, 3:4, 9:16; supports video_mode edit/extend)
curl -X POST "http://127.0.0.1:18610/v1/videos" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-video-2.0",
    "prompt": "Ocean sunset featuring @Image1, slow cinematic camera pan",
    "images": [{"url": "https://example.com/start.png"}],
    "duration": 10,
    "size": "16:9"
  }'

# Step 2: Poll progress and download MP4
curl "http://127.0.0.1:18610/v1/videos/<task_id>" -H "Authorization: Bearer $MUSE2API_KEY"
curl -L "http://127.0.0.1:18610/v1/videos/<task_id>/content" -H "Authorization: Bearer $MUSE2API_KEY" -o output.mp4
```

### 5. Reference Asset Limits & Health Checks

| Category | Limit |
|---|---|
| Count & Size | Up to 10 files per request; 40 MiB max per file; 100 MiB total max |
| Images | `jpg`, `png`, `gif`, `webp`, `heic`, `heif`, `avif` |
| Video | `mp4`, `mov`, `webm`, `3gp` (max duration 120 seconds) |
| Audio | `mp3`, `wav`, `m4a`, `ogg`, `flac`, `aac`, `opus` |
| Documents | `pdf`, `doc`, `docx`, `txt`, `md`, `csv`, `json` |

> **SSRF note**: Local server file paths and `127.0.0.1` URLs inside `images[].url` are rejected by default. Encode local images as Data URLs (`data:image/png;base64,...`).

- `GET /healthz`: Liveness probe (no key required).
- `GET /readyz`: Ready accounts for image/video, pending tasks, active transport, and Rust worker status.

---

## Key Environment Variables

Most operational parameters below can also be updated live and persisted inside the **Settings** tab (`/admin`, `GET/PUT /admin/runtime-settings`, and reset back to `.env` defaults via `POST /admin/runtime-settings/reset`) without restarting. See [.env.example](.env.example) for full annotations.

| Variable | Default | Description |
|---|---|---|
| `MUSE2API_KEY` | Auto-generated | Auth key for admin UI and API (`m2a_` prefix) |
| `MUSE2API_HOST` / `MUSE2API_PORT` | `0.0.0.0` / `18610` | FastAPI HTTP bind address and port |
| `MUSE2API_PUBLIC_BASE` | Empty | External public URL (for example `https://api.yourdomain.com`) |
| `MUSE2API_TRANSPORT` | `auto` | Transport channel: `auto` (Noise first, Chromium fallback), `noise`, or `browser` |
| `MUSE2API_RUST_WORKER` / `..._PORT` | `1` / `18619` | Toggle and local loopback port for the Rust Tokio Noise Worker |
| `MUSE2API_CONCURRENCY` | `8` (`10000` Docker) | Max concurrent tasks (hot-editable `1 to 10000` in Settings) |
| `MUSE2API_IMAGE_TIMEOUT` / `VIDEO` / `CHAT` | `240` / `600` / `300` | Per-task timeout in seconds |
| `MUSE2API_DB_PATH` | `data/muse2api.db` | Path to SQLite database file |
| `MUSE2API_MAX_TASKS` | `500` (`2000` Docker) | Max task records kept in history |
| `MUSE2API_SAVE_MEDIA` | `1` | Toggle local media storage (`0` = temporary 15m relay only, then auto-delete) |
| `MUSE2API_MEDIA_RETENTION_DAYS` | `0` (`3` Docker) | Days to retain media files when saving is enabled (`0` = keep forever) |
| `MUSE2API_TOOL_PROTOCOL` | `0` (`1` Docker) | Enable Tool Calling protocol for AI Agents (or `X-Muse2api-Tool-Protocol` header) |
| `MUSE2API_STREAM_REASONING` | `1` | Split reasoning stream into `reasoning_content` / `thinking` |
| `MUSE2API_THREAD_CACHE` / `AUTO_DELETE_THREADS` | `1` / `1` | Multi-turn thread cache and automatic cleanup of temp Muse chats |
| `MUSE2API_MCP_ENABLED` | `1` | Enable built-in MCP server at `POST /mcp` |
| `MUSE2API_WG_PORT_START` / `END` | `18801` / `18820` | Loopback port range for WireGuard `wiremux` |
| `MUSE2API_WIREMUX_BIN` | Auto-detect | Path to `wiremux` binary (checks `PATH` or `/usr/local/bin/wiremux`) |
| `MUSE2API_BUSY_RETRIES` / `VIDEO_HEDGE` | `3` / `1` (`0` Docker) | Retries on 503 and dual-account video hedge mode |
| `MUSE2API_REF_IMAGE_LOCAL_FILES` / `PRIVATE_FETCH` | `0` / `0` | Guards against local file reads and SSRF (keep `0` in production) |
| `MUSE2API_MANAGED_DEPLOYMENT` | `0` (`1` Docker) | Set `1` to lock the in-app Git upgrade button inside containers |

---

## Documentation

| Document | Contents |
|---|---|
| [skills/muse2api/SKILL.md](skills/muse2api/SKILL.md) | Full API spec for AI Agents, SDKs, and automation scripts |
| [skills/surfshark-wireguard/SKILL.md](skills/surfshark-wireguard/SKILL.md) | Agent Skill to batch-generate Surfshark WireGuard `.conf` files ([SETUP.md](skills/surfshark-wireguard/SETUP.md), [PROMPT.md](skills/surfshark-wireguard/PROMPT.md)) |
| [docs/AGENT_COMPATIBILITY_REPORT.md](docs/AGENT_COMPATIBILITY_REPORT.md) | Real-world test report for 13 AI Coding Agents, 5 SDKs, and Claude Desktop MCP |
| [desktop/README.md](desktop/README.md) | macOS/Windows desktop app guide, auto-updates, and SemVer release flow |
| [docs/GENERATION_QUEUE.md](docs/GENERATION_QUEUE.md) | Independent queue mechanics, `queue_timeout`, and split Studio polling budgets |
| [docs/VERSION_REPORTING.md](docs/VERSION_REPORTING.md) | Version checking, `BUILD_SHA`, and manual upgrades |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Repo layout, running tests, and Pull Request workflow |
| [SECURITY.md](SECURITY.md) | Local-only storage principles, deployment hardening, and vulnerability reporting |

---

## Operations (Upgrades, Backups & Troubleshooting)

### Safe Upgrades Without Data Loss

- **Desktop App**: click the version badge at the top of the sidebar (or tray icon > **Check for updates**) and choose **Update and restart**. `.env`, DB, and proxies live outside the app bundle and remain untouched.
- **Docker Compose**: pull the latest code and rebuild (`data/` and `.env` are mounted separately):
  ```bash
  git pull --ff-only origin main
  docker compose up -d --build
  ```
- **Linux systemd**: `git pull --ff-only origin main`, reinstall dependencies if changed (`pip install -r requirements.txt`), rebuild `rust-worker` if needed, then run `sudo systemctl restart muse2api`.

### Backup & Restore

- **One-click Backup & Restore in Admin UI (recommended)**: open **Settings > Backup & Restore** (or call `/admin/backup/*`) to export operational state (Muse accounts, proxies, WireGuard `.wg.conf` files, VPN accounts, runtime and queue settings, and Cloudflare Tunnel config/credentials) as a plain `.zip` or an optional password-encrypted `.m2abak` archive (excluding `media`, task history, API key, and admin password). Restoring verifies per-file SHA-256 checksums, validates version compatibility with sequential schema migration, automatically saves a pre-restore safety snapshot to `data/backups/pre-restore-*.zip`, hot-reloads without restarting, and rolls back automatically on failure.
- **Manual folder backup**: all persistent state lives in `.env` and `data/` (including `muse2api.db`, the atomic mirror `muse2api.accounts.backup.json`, `proxies.json`, `wireguard/`, `vpn-accounts.json`, `vpn-profiles/`, `runtime-settings.json`, and `admin_auth.json`). On Desktop, the data folder is `~/Library/Application Support/com.muse2api.desktop` (macOS) or `%APPDATA%\com.muse2api.desktop` (Windows). To restore manually, stop the service, copy `.env` and `data/` back, and restart.

### Emergency Admin Password Recovery (1-Command, Local Only)

The admin password is stored as a one-way PBKDF2-SHA256 hash in `data/admin_auth.json` and cannot be decrypted. If you are locked out, run one command on the machine hosting Muse2API to print your local `MUSE2API_KEY` (paste it directly into the **Password** field at `/admin` to sign in immediately with no restart, and auto-copied to your clipboard on desktop OSes). Both scripts are open-source, **run 100% locally on your machine, and make zero network calls** ([scripts/recover-admin.sh](scripts/recover-admin.sh), [scripts/recover-admin.ps1](scripts/recover-admin.ps1)):

- **macOS / Linux / WSL / Termux / Alpine (POSIX `sh`)**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.sh | sh
  ```
- **Windows (PowerShell 5.1 / PowerShell 7+)**:
  ```powershell
  irm https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.ps1 | iex
  ```
- **Wipe `data/admin_auth.json` to return to initial setup**:
  - macOS / Linux: `curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.sh | sh -s -- --reset`
  - Windows PowerShell: `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.ps1))) -Reset`
  - For a custom install directory, pass `--dir /path/to/muse2api` (macOS/Linux) or `-Dir C:\path\to\muse2api` (Windows).

### Common Troubleshooting

- **macOS Gatekeeper / unverified app warning**: run `xattr -cr /Applications/Muse2API.app` or allow it under **System Settings > Privacy & Security > Open Anyway**.
- **Windows SmartScreen blocks the installer**: click **More info**, then **Run anyway**.
- **Port `18610` is already in use**: change `MUSE2API_PORT` in `.env` (Desktop automatically probes the next free port from `18610` to `18640`).
- **Quick worker & log check**: run `curl -s http://127.0.0.1:18610/readyz` to verify `rust_worker: true`, and inspect logs via `docker compose logs -f muse2api`, `journalctl -u muse2api -f`, or `logs/desktop.log` inside the Desktop data directory.

---

## Testing

Run the full offline test suite before committing or opening a PR (no real accounts or external network needed):

```bash
# Full check pipeline (version sync, admin.html, localization, API errors, Studio polling, Rust worker, 29 Python suites)
python3 tools/release.py check --skip-layout --use-current-python

# Include real Chromium layout tests (5 viewport sizes, VI/EN)
python3 tools/release.py check --use-current-python
```

---

## Privacy & Disclaimer

- **100% Local Storage**: Cookies, WireGuard/proxy configs, task history, and media files stay strictly inside `data/` on your machine, with zero telemetry sent to any intermediary server. `.gitignore` already excludes `.env`, `data/*.db*`, `data/accounts.json`, `data/proxies.json`, `data/wireguard/`, `data/media/*`, and `*.key` / `*.pem`.
- **No Brand Affiliation**: Muse2API is an independent open-source project under the MIT License, not affiliated with or endorsed by muse.ai, OpenAI, Anthropic, or Google.
- **Educational & Research Purpose**: Source code, documentation, and tutorial videos are provided for technical research, internal testing, and personal automation. The software is provided "AS IS" under the MIT License, and users are responsible for complying with applicable Terms of Service and local laws.

---

## Upstream Contributors

Thanks to the contributors from the original repository [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api):

- **[@cpt-kenvie](https://github.com/cpt-kenvie)** (PR [#2](https://github.com/czg86389-hub/muse2api/pull/2)): Fixed Docker Compose `.env` loading
- **[@djs-91](https://github.com/djs-91)** (PR [#9](https://github.com/czg86389-hub/muse2api/pull/9)): Fixed Base URL when `MUSE2API_PUBLIC_BASE` is unset
- **[@toby-bridges](https://github.com/toby-bridges)** (PR [#8](https://github.com/czg86389-hub/muse2api/pull/8)): Chinese UI compatibility, attachment confirmation, and Stop detection
- **[@LF2023](https://github.com/LF2023)** (PR [#18](https://github.com/czg86389-hub/muse2api/pull/18)): Fixed matching static cover image instead of video
- **[@wuliaolaozi](https://github.com/wuliaolaozi)** (PR [#27](https://github.com/czg86389-hub/muse2api/pull/27)): Multilingual quota parsing
- **[@CarloCPP](https://github.com/CarloCPP)** (PR [#6](https://github.com/czg86389-hub/muse2api/pull/6), [#26](https://github.com/czg86389-hub/muse2api/pull/26)): Tampermonkey userscript and simplified required cookies
- **[@gr219](https://github.com/gr219)** (PR [#31](https://github.com/czg86389-hub/muse2api/pull/31)): Multilingual support for admin panel and Chrome extension
- **[@Yeadon8888](https://github.com/Yeadon8888)** (PR [#32](https://github.com/czg86389-hub/muse2api/pull/32), [#60](https://github.com/czg86389-hub/muse2api/pull/60)): Ordered multi-reference images and rotated cookie preservation
- **[@pandalaohe](https://github.com/pandalaohe)** (PR [#24](https://github.com/czg86389-hub/muse2api/pull/24)): Local file / private URL security policy and DNS rebinding protection
- **[@QuartzWarrior](https://github.com/QuartzWarrior)** (PR [#25](https://github.com/czg86389-hub/muse2api/pull/25)): Per-account HTTP proxies and isolation test suite
- **[@Roins-hub](https://github.com/Roins-hub)** (PR [#40](https://github.com/czg86389-hub/muse2api/pull/40)): Compatibility with the new Muse input box and video/audio/document assets
- **[@WXJJ0520](https://github.com/WXJJ0520)** (PR [#48](https://github.com/czg86389-hub/muse2api/pull/48)): Scoped send button to active composer and Chromium tests
- **[@ALight777](https://github.com/ALight777)** (PR [#51](https://github.com/czg86389-hub/muse2api/pull/51), [#55](https://github.com/czg86389-hub/muse2api/pull/55), [#57](https://github.com/czg86389-hub/muse2api/pull/57), [#58](https://github.com/czg86389-hub/muse2api/pull/58)): Isolated cookie stores per window, dedicated queue, accurate version reporting, and video thumbnails
- **[@Aster110](https://github.com/Aster110)** (PR [#66](https://github.com/czg86389-hub/muse2api/pull/66), [#67](https://github.com/czg86389-hub/muse2api/pull/67)): Low-RAM VPS guide and usage estimation (`MUSE2API_ESTIMATE_USAGE`)
- **[@hikenshi](https://github.com/hikenshi)** (Issue [#68](https://github.com/czg86389-hub/muse2api/issues/68)): Identified and resolved Chromium / `chrome_crashpad` zombie processes in Docker

---

## License

Released under the [MIT License](LICENSE).
