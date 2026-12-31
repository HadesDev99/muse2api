---
name: muse2api
description: >-
  Integrate and call Muse2API (OpenAI, Anthropic, Gemini, and MCP compatible API gateway for muse.ai):
  streaming chat with reasoning/thinking blocks and multi-turn thread cache (muse-spark),
  structured JSON output (json_schema), Agent Tool Calling (tool_calls / function_call / tool_use / functionCall),
  2K image generation and editing (muse-image / muse-image-2.0), 4 to 30s AI video generation
  with native audio and @Image1/@Video1/@Audio1 references (muse-video / muse-video-2.0),
  built-in MCP server (POST /mcp), and Admin runtime settings API.
---

# Muse2API Integration Skill

Use this skill whenever an application, script, or AI coding agent needs to call a Muse2API server for text/multimodal chat, tool calling, structured JSON output, 2K image generation/editing, 4 to 30s video generation, MCP tools, or admin automation.

## 1. Base URL & Authentication

- **Base URL**: `http://127.0.0.1:18610` (OpenAI base: `http://127.0.0.1:18610/v1`, or your Cloudflare Tunnel / custom HTTPS domain).
- **Auth header** (accepted on all `/v1/*`, `/v1beta/*`, `/mcp`, and `/admin/*` endpoints):
  - `Authorization: Bearer $MUSE2API_KEY`
  - or `x-api-key: $MUSE2API_KEY` (and `x-goog-api-key` on Gemini `/v1beta/*`)
- **Health endpoints** (no auth):
  - `GET /healthz` (process liveness)
  - `GET /readyz` (idle image/video accounts, queued tasks, Rust Noise worker status)

## 2. Supported Models

Common OpenAI and Anthropic model names (`gpt-4o`, `claude-sonnet-4`, `dall-e-3`) automatically map to the matching Muse capability.

| Model ID | Aliases | Endpoints |
|---|---|---|
| `muse-spark` | any chat model name | `POST /v1/chat/completions`, `POST /v1/responses` (+ `/compact`), `POST /v1/messages` (+ `/count_tokens`), `POST /v1beta/models/{model}:generateContent` / `:streamGenerateContent` |
| `muse-image-2.0` | `muse-image`, `muse-image-2` | `POST /v1/images/tasks` (recommended), `POST /v1/images/generations`, `POST /v1/images/edits` |
| `muse-video-2.0` | `muse-video`, `muse-video-2` | `POST /v1/videos`, `GET /v1/videos/{id}`, `GET /v1/videos/{id}/content` |

## 3. Chat Completions (OpenAI, Anthropic, Responses, Gemini)

### OpenAI Streaming Chat (`POST /v1/chat/completions`)

Supports SSE streaming, internal commentary separation (`reasoning_content`), multi-turn thread prefix caching (reuse session via prefix match or `X-Session-Id` header), and multimodal attachments (images, PDF, text/Markdown/CSV/JSON, audio, video).

```bash
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "stream": true,
    "messages": [
      {"role": "system", "content": "Be concise."},
      {"role": "user", "content": "Write a Python prime check function"}
    ]
  }'
```

### Anthropic Messages (`POST /v1/messages`)

Emits `thinking` blocks for Muse reasoning and supports `tool_use` / `tool_result` when Tool Calling is enabled.

```bash
curl -X POST "http://127.0.0.1:18610/v1/messages" \
  -H "x-api-key: $MUSE2API_KEY" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "claude-sonnet-4",
    "max_tokens": 1024,
    "messages": [
      {"role": "user", "content": "Explain SQLite WAL in 2 sentences"}
    ]
  }'
```

### Structured JSON Output (`response_format` and `text.format`)

Supported on `/v1/chat/completions` (`response_format`) and `/v1/responses` (`text.format`) with built-in JSON Schema validation and up to 2 automatic repair turns on the same session:

```bash
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [{"role": "user", "content": "Extract Alice, age 30"}],
    "response_format": {
      "type": "json_schema",
      "json_schema": {
        "name": "person",
        "schema": {
          "type": "object",
          "required": ["name", "age"],
          "properties": {
            "name": {"type": "string"},
            "age": {"type": "integer"}
          }
        }
      }
    }
  }'
```

## 4. Tool Calling (Agent / Function Calling)

Supported across `/v1/chat/completions` (`tool_calls`), `/v1/responses` (`function_call` / `function_call_output`, plus `POST /v1/responses/compact`), `/v1/messages` (`tool_use` / `tool_result`, plus `POST /v1/messages/count_tokens`), and Gemini `/v1beta/models` (`functionCall` / `functionResponse`), including streaming, `tool_choice` (`auto`, `required`, `none`, named function), `parallel_tool_calls`, session-bound nonce injection protection, and optional RTK tool-output compression.

Enable Tool Calling in any of three ways:
1. Toggle **Tool Calling Protocol** live in `/admin` Settings (or `PUT /admin/runtime-settings` with `{"tool_protocol": true}`).
2. Set environment variable `MUSE2API_TOOL_PROTOCOL=1`.
3. Override per request with header `X-Muse2api-Tool-Protocol: 1` (or `0` to disable on a specific call).

```bash
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "X-Muse2api-Tool-Protocol: 1" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [{"role": "user", "content": "Check weather in Tokyo"}],
    "tools": [
      {
        "type": "function",
        "function": {
          "name": "get_weather",
          "description": "Get current weather by city name",
          "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"]
          }
        }
      }
    ]
  }'
```

## 5. 2K Image Generation & Editing

Use the async task endpoint (`POST /v1/images/tasks`) for production pipelines to avoid proxy timeouts.

- **Aspect ratios / `size`**: `16:9`, `9:16`, `1:1`, `4:3`, `3:4` (or `WxH` pixel dimensions).
- **`response_format`**: `"url"` (default) or `"b64_json"`.
- **Reference media rule**: Never pass host file paths (`/path/to/file.png`) or `127.0.0.1` URLs in `images[].url` (blocked by default SSRF guard). Always send public `https://` URLs or Base64 Data URLs (`data:image/png;base64,...`).
- **Limits**: Up to 10 reference files per request, max 40 MiB per file, max 100 MiB total.

```bash
# 1. Create async image task (supports Idempotency-Key header)
TASK_ID=$(curl -sS -X POST "http://127.0.0.1:18610/v1/images/tasks" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-image-2.0",
    "prompt": "A Shiba Inu wearing a space helmet, cinematic lighting",
    "size": "16:9",
    "response_format": "url"
  }' | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

# 2. Poll until status is completed/succeeded (or failed)
curl -sS "http://127.0.0.1:18610/v1/images/tasks/$TASK_ID" \
  -H "Authorization: Bearer $MUSE2API_KEY"

# 3. Download binary image directly
curl -fsSL "http://127.0.0.1:18610/v1/images/tasks/$TASK_ID/content" \
  -H "Authorization: Bearer $MUSE2API_KEY" -o output.webp
```

Sync shortcuts:
- `POST /v1/images/generations` (JSON body, waits and returns `data[0].url` or `b64_json`)
- `POST /v1/images/edits` (accepts `multipart/form-data` with repeated `image` fields or JSON with `images`)

## 6. AI Video Generation (4 to 30s, Native Audio)

- **Duration**: integer `4` to `30` seconds via `duration` or `seconds` alias (defaults to `6` when omitted; default video timeouts scale by duration tier). Video accounts are scheduled by fewest seconds used in each account's Meta weekly reset cycle (`weekly_reset_at`).
- **Aspect ratios (`size`)**: `16:9`, `9:16`, `1:1`, `21:9`, `4:3`, `3:4`.
- **Multi-reference tags**: pass `images[]`, `videos[]`, `audios[]`, or `files[]` and cite `@Image1`, `@Image2`, `@Video1`, `@Audio1` in `prompt`. A single image without tags serves as Frame 0 (I2V).
- **Video edit or extend**: set `"video_mode": "edit"` or `"video_mode": "extend"` together with `"videos": [{"url": "..."}]`.

```bash
# 1. Start video task
VID_ID=$(curl -sS -X POST "http://127.0.0.1:18610/v1/videos" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-video-2.0",
    "prompt": "Orange kitten walking across sunlit grass, smooth cinematic dolly",
    "duration": 5,
    "size": "16:9"
  }' | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

# 2. Poll status (every 4 to 5 seconds)
curl -sS "http://127.0.0.1:18610/v1/videos/$VID_ID" \
  -H "Authorization: Bearer $MUSE2API_KEY"

# 3. Download finished MP4
curl -fsSL "http://127.0.0.1:18610/v1/videos/$VID_ID/content" \
  -H "Authorization: Bearer $MUSE2API_KEY" -o output.mp4
```

### Python OpenAI SDK & Async Video Polling Example

```python
import base64, json, os, time, urllib.request
from pathlib import Path
from openai import OpenAI

BASE = os.environ.get("MUSE2API_BASE_URL", "http://127.0.0.1:18610").rstrip("/")
KEY = os.environ["MUSE2API_KEY"]

# Chat & sync image via OpenAI SDK
client = OpenAI(base_url=f"{BASE}/v1", api_key=KEY)
img = client.images.generate(model="muse-image-2.0", prompt="Shiba Inu astronaut", size="16:9")
print("Image URL:", img.data[0].url)

# Image-to-Video with Base64 Data URL
def api_call(method: str, path: str, body=None):
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())

b64 = base64.b64encode(Path("start.png").read_bytes()).decode("ascii")
task_id = api_call("POST", "/v1/videos", {
    "model": "muse-video-2.0",
    "prompt": "Natural real-time motion, cinematic lighting",
    "duration": 5,
    "size": "16:9",
    "images": [{"url": f"data:image/png;base64,{b64}"}],
})["id"]

while True:
    st = api_call("GET", f"/v1/videos/{task_id}")
    if st.get("status") in ("completed", "succeeded"):
        out_url = st.get("url") or (st.get("result") or {}).get("url")
        print("Video URL:", out_url)
        break
    if st.get("status") in ("failed", "error"):
        raise RuntimeError(st.get("error") or st)
    time.sleep(4)
```

## 7. Built-in MCP Server (`POST /mcp` & Stdio)

Muse2API ships with a zero-dependency JSON-RPC 2.0 MCP server (also reachable through Cloudflare Tunnel in API-only mode with valid auth).

- **Tools exposed**: `ask_muse`, `muse_generate_image`, `muse_edit_image`, `muse_generate_video`, `muse_quota`.
- **Streamable HTTP MCP client config**:

```json
{
  "mcpServers": {
    "muse2api": {
      "url": "http://127.0.0.1:18610/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_MUSE2API_KEY"
      }
    }
  }
}
```

## 8. Admin API Reference

All `/admin/*` endpoints require `Authorization: Bearer $MUSE2API_KEY` (or an authenticated `/admin` session cookie):

- `GET /admin/status`: pool overview, engine status, active tasks, tunnel status, `runtime_settings`, and `runtime_overrides`.
- `GET /admin/runtime-settings`, `PUT /admin/runtime-settings`, and `POST /admin/runtime-settings/reset`: live toggle, inspect `.env` overrides, reset to `.env` defaults, and persist `tool_protocol`, `stream_reasoning`, `thread_cache_enabled`, `auto_delete_threads`, `mcp_enabled`, `rtk_compress_enabled`, `estimate_usage`, `public_base`, `max_concurrency` (`1` to `10000`), `auto_relogin_concurrency` (`1` to `10`), `queue_timeout`, `image_timeout`, `video_timeout`, `chat_timeout`, `save_media`, `media_retention_days`, `max_tasks`, `busy_retries`, `video_hedge`, `keepalive_disabled_accounts`.
- `GET/POST /admin/accounts` (includes `video_7d_sec`, `video_24h_sec`, `video_cycle_reset_at`, `video_recovering_24h_sec`, `video_enabled`, `block_reason`, `has_credentials`), `PATCH/DELETE /admin/accounts/{id}`, `POST /admin/accounts/{id}/test`, `POST /admin/accounts/{id}/quota`, `POST /admin/accounts/{id}/reset-vm`.
- `GET/POST /admin/proxies`, `PUT /admin/proxies/settings`, `POST /admin/proxies/auto-assign`, `POST /admin/proxies/test-all`.
- `GET /admin/vpn-accounts`, `POST /admin/vpn-accounts/connect` (supports optional `proxy_mode`, `proxy`, `proxy_pool_id`, `save_proxy`), `PATCH/DELETE /admin/vpn-accounts/{id}` (edit notes, expiry, proxy, or `clear_proxy`), `POST /admin/vpn-accounts/{id}/provision`.
- `GET /admin/tasks`, `POST /admin/tasks/clear`, `GET /admin/media`, `POST /admin/media/delete`.
- `GET /admin/tunnel`, `POST /admin/tunnel/start`, `POST /admin/tunnel/stop`, `PUT /admin/tunnel/config`.
- `GET /admin/backup/info`, `POST /admin/backup/export` (plain `.zip` or password-encrypted `.m2abak`), `POST /admin/backup/inspect`, `POST /admin/backup/restore` (auto safety backup + hot-reload + rollback), `GET /admin/backup/safety/{name}`.

## 9. Common Troubleshooting

- **HTTP 401**: verify `Authorization: Bearer $MUSE2API_KEY` or `x-api-key` matches `MUSE2API_KEY` in `.env` (or rotated key in `/admin`).
- **HTTP 400 on reference images**: local file paths or `127.0.0.1` URLs are rejected by default; encode local files as `data:image/png;base64,...`.
- **Tool calls returned as plain text**: enable **Tool Calling Protocol** in `/admin` Settings, set `MUSE2API_TOOL_PROTOCOL=1`, or add header `X-Muse2api-Tool-Protocol: 1`.
- **Slow queue or 503 overload**: check `GET /readyz` for idle accounts and cooldown status; excess concurrent requests queue automatically up to `queue_timeout`.
