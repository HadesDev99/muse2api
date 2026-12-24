# MUSE2API

<p align="center">
  <img src="https://img.shields.io/badge/Version-2.0.8-brightgreen" alt="Version 2.0.8" />
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue?logo=python" alt="Python Version" />
  <img src="https://img.shields.io/badge/Rust-Tokio%20Noise%20Worker-orange?logo=rust" alt="Rust Worker" />
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker" alt="Docker" />
  <img src="https://img.shields.io/badge/API-OpenAI%20%26%20Anthropic-green" alt="OpenAI and Anthropic Compatible" />
  <img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="License" />
</p>

Chuyển đổi toàn bộ năng lực đa phương thức của **[muse.ai](https://muse.ai/)** (hội thoại AI, tạo/sửa ảnh Muse Image 2, tạo video Muse Video 2 có âm thanh đồng bộ) thành **RESTful API tương thích OpenAI và Anthropic**.

Từ phiên bản **v2.0.0**, Muse2API thay thế hoàn toàn luồng Chromium nặng nề trên đường nóng bằng **Rust Tokio Noise Worker (`muse-noise-worker`)** nói chuyện trực tiếp với máy chủ Muse qua giao thức mã hóa `Noise_XX_25519_AESGCM_SHA256`, kết hợp **SQLite WAL + bộ lập lịch chỉ mục `O(1)/O(log N)`** và **kho Proxy WireGuard (`wireproxy`) / HTTP / SOCKS5 tích hợp sẵn**. Container giảm khoảng **88% RAM**, chịu tải **1000+ yêu cầu đồng thời** và quản lý mượt **100.000+ tài khoản**.

> **Bản Việt hóa & English sạch 100%** (mặc định Tiếng Việt, hỗ trợ chuyển đổi `Tiếng Việt / English` ngay trên giao diện Web), phát triển độc lập từ nền tảng ban đầu của [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api).

---

## Có gì mới ở v2.0.0

- **Rust Tokio Noise Worker (`muse-noise-worker`) + Kênh Noise trực tiếp**: Tác vụ hội thoại SSE, tạo/sửa ảnh và tạo video chạy trực tiếp qua kết nối WebSocket Noise giữ ấm, không mở tab Chromium trên luồng xử lý chính (chỉ dùng Chromium cho đăng nhập có hướng dẫn, tự động nhập hàng loạt hoặc làm dự phòng khi cần). Sidecar Rust tự khởi động cùng dịch vụ, hỗ trợ tải tư liệu đến 150 MiB và tự động phục hồi nếu tiến trình thoát bất ngờ.
- **SQLite WAL và bộ lập lịch chỉ mục tốc độ cao**: Toàn bộ pool tài khoản và lịch sử tác vụ lưu trong `data/muse2api.db` (tự động di chuyển dữ liệu từ `accounts.json` / `tasks.json` cũ khi nâng cấp). Tra cứu tài khoản `O(1)`, chọn tài khoản ảnh/video theo ưu tiên LRU + hạn mức video 24 giờ trong `O(log N)`, ghi đĩa gom lô theo nhóm bản ghi thay đổi.
- **Kho Proxy tích hợp (WireGuard + HTTP/SOCKS5)**: Nhập tệp WireGuard `.conf` (tự chuẩn hóa về IPv4 + DNS `1.1.1.1`, chặn trùng `PrivateKey`, chạy qua `wireproxy` gọn nhẹ) hoặc danh sách HTTP/SOCKS5, đo độ trễ IP đầu ra và gán tự động 1:1 vào từng tài khoản ngay trên giao diện quản trị.
- **Muse Video 2 và Muse Image 2**: Hỗ trợ `muse-video-2.0` và `muse-image-2.0` (cùng bí danh `-2`), tạo clip đơn dài **4 đến 30 giây** (720p, 24fps, có âm thanh gốc đồng bộ), đủ **6 tỉ lệ khung hình** (`21:9`, `16:9`, `4:3`, `1:1`, `3:4`, `9:16`), thẻ tham chiếu `@Image1` / `@Video1` / `@Audio1`, chế độ `video_mode` (`edit` / `extend`), cơ chế tạm nghỉ 24 giờ cho tài khoản hết lượt video và đổi tài khoản tức thì ngay trong cùng tác vụ.
- **Tương thích đa chuẩn AI Agent (OpenAI, Anthropic, Gemini & MCP)**: Hỗ trợ `/v1/chat/completions`, `/v1/responses` (+ `/compact`), `/v1/messages` (+ `/count_tokens`, chấp nhận cả `Authorization: Bearer` và `x-api-key`), Gemini gốc `/v1beta/models` (`:generateContent`, `:streamGenerateContent`), MCP Server `/mcp` (+ Stdio CLI), `/v1/images/generations`, `/v1/images/edits`, `/v1/images/tasks` (+ `/content`) và `/v1/videos` (+ `/content`). Xem kết quả kiểm thử thực tế trên 13 AI Coding Agent, 5 SDK/Framework, Claude Desktop MCP và Cloudflare Tunnel tại [docs/AGENT_COMPATIBILITY_REPORT.md](docs/AGENT_COMPATIBILITY_REPORT.md).
- **Giao diện quản trị mô đun hóa & Công cụ nhập tài khoản đa dạng**: Bảng quản trị thanh bên mới (React + shadcn/ui) hỗ trợ Tiếng Việt / English, hiển thị trực tiếp trạng thái Rust Engine, tích hợp Đăng nhập có hướng dẫn qua luồng màn hình web, Tự động nhập tài khoản hàng loạt, Xuất mã mời, Cài đặt runtime lưu bền vững, Tài liệu Skill 1 chạm và Thư viện media tự dọn tệp cũ theo ngày.
- **Gia cố bảo mật mặc định**: So khớp API Key thời gian hằng số (`hmac.compare_digest`), header `X-Content-Type-Options: nosniff` + `Content-Security-Policy: default-src 'none'; sandbox` trên `/v1/media/*` (chặn XSS từ SVG/HTML), giới hạn `timeout` an toàn (`10` đến `600` giây), yêu cầu xác thực cho `/admin/update/check`, khóa quyền `chmod 600` khi ghi `.env`, và mặc định Docker chỉ mở trên `127.0.0.1`.

---

## Kiến trúc hệ thống & Cấu trúc thư mục

```text
Client (OpenAI SDK / Anthropic SDK / curl / Web UI)
        │
        ▼
FastAPI Gateway (:18610) + SQLite WAL (data/muse2api.db)
        ├──► Rust Tokio Noise Worker (127.0.0.1:18619) ──► Noise WS Pool ──► muse.ai
        ├──► WireGuard / HTTP / SOCKS5 Proxy Pool (wireproxy :18801..18820)
        └──► Chromium CDP (chỉ dùng khi Guided Login / Auto-Import / Fallback)
```

```text
.
├── src/muse2api/        # Backend Python (FastAPI, scheduler, SQLite store, proxy pool, MCP)
│   └── static/          # Tệp HTML tĩnh và admin.html đóng gói từ web/
├── rust-worker/         # Sidecar Rust Tokio Noise Worker (muse-noise-worker)
├── web/                 # Mã nguồn giao diện quản trị (React + Vite + shadcn/ui)
├── desktop/             # Ứng dụng Desktop Tauri v2 cho macOS và Windows
├── skills/muse2api/     # Bộ Agent Skill công khai (SKILL.md dùng qua curl)
├── docs/                # Tài liệu kỹ thuật chi tiết (hàng đợi, báo cáo phiên bản, báo cáo tương thích Agent)
├── deploy/              # Cấu hình triển khai systemd và Nginx
├── tools/               # Công cụ build giao diện, đóng gói và quy trình release qua PR
└── tests/               # Bộ kiểm thử offline (Python, Node.js, Chromium layout)
```

---

## Triển khai nhanh

### Ứng dụng Desktop (macOS & Windows, cài 1 chạm)

Tải trực tiếp bộ cài `.dmg` (macOS Apple Silicon) hoặc `.exe` / `.msi` (Windows x64) tại [GitHub Releases](https://github.com/HadesDev99/muse2api/releases/latest). Xem thêm hướng dẫn đóng gói và tự cập nhật tại [desktop/README.md](desktop/README.md).

- **Video hướng dẫn cài đặt và sử dụng từ A đến Z (1080p, 4 phút 37 giây, có giọng đọc và phụ đề tiếng Việt)**: [Tải hoặc xem muse2api-tutorial-vi.mp4 (Release v2.0.1)](https://github.com/HadesDev99/muse2api/releases/download/v2.0.1/muse2api-tutorial-vi.mp4)

### Cách 1: Docker Compose (Khuyên dùng cho máy chủ / VPS)

Dockerfile đa tầng tự động biên dịch sẵn cả **`muse-noise-worker` (Rust)** lẫn **`wireproxy` (Go)** trong cùng một container.

1. **Clone mã nguồn**:
   ```bash
   git clone https://github.com/HadesDev99/muse2api.git
   cd muse2api
   ```

2. **Tạo cấu hình môi trường**:
   ```bash
   cp .env.example .env
   chmod 600 .env
   # Chỉnh sửa .env, đặt MUSE2API_KEY thành khóa mạnh của riêng bạn
   ```

3. **Build và khởi chạy**:
   ```bash
   docker compose up -d --build
   ```

4. **Kiểm tra trạng thái worker và mở bảng quản trị**:
   ```bash
   curl -s http://127.0.0.1:18610/readyz
   ```
   Trong JSON trả về, `rust_worker: true` xác nhận Rust Noise Worker đã sẵn sàng.

   Truy cập trang quản trị qua `http://127.0.0.1:18610/admin` (hoặc qua SSH tunnel nếu chạy trên VPS: `ssh -L 18610:127.0.0.1:18610 user@your-vps`) rồi dán `MUSE2API_KEY` vào ô góc trên bên phải.

> **Lưu ý cổng mạng mặc định**: `docker-compose.yml` chỉ gắn `127.0.0.1:18610:18610` để tránh lộ cổng quản trị ra Internet trên VPS chưa cấu hình HTTPS. Hãy đứng trước bằng Caddy/Nginx có TLS, hoặc chỉ đổi sang `"18610:18610"` nếu dùng trong mạng nội bộ tin cậy.

---

### Cách 2: Cài trực tiếp trên VPS / Linux / macOS (Không dùng Docker)

1. **Cài gói hệ thống (Ubuntu / Debian)**:
   ```bash
   sudo apt-get update
   sudo apt-get install -y chromium ffmpeg fonts-wqy-zenhei python3 python3-pip python3-venv curl
   ```

2. **Thiết lập môi trường Python**:
   ```bash
   git clone https://github.com/HadesDev99/muse2api.git /opt/muse2api
   cd /opt/muse2api
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env && chmod 600 .env
   ```

3. **Biên dịch Rust Noise Worker (khuyến nghị mạnh để mở khóa 1000+ concurrency)**:
   ```bash
   cd /opt/muse2api/rust-worker
   cargo build --release
   # Tệp thực thi nằm tại rust-worker/target/release/muse-noise-worker
   # Dịch vụ sẽ tự tìm tệp này, hoặc cài vào /usr/local/bin/muse-noise-worker
   ```
   *(Nếu máy chưa cài Rust, Muse2API vẫn tự chạy được bằng tầng Python Noise `src/muse2api/noise_client.py` mà không cần cấu hình thêm.)*

4. **Chạy dịch vụ systemd**:
   ```bash
   sudo cp deploy/muse2api.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now muse2api
   ```

5. **Cấu hình Nginx Reverse Proxy (tránh 502 timeout và giật SSE)**:
   Xem mẫu đầy đủ tại [deploy/nginx.example.conf](deploy/nginx.example.conf):
   ```nginx
   location / {
       proxy_pass http://127.0.0.1:18610;
       proxy_read_timeout 600s;
       proxy_send_timeout 600s;
       proxy_buffering off;
       client_max_body_size 200M;
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
   }
   ```

### Khuyến nghị bảo mật khi mở API ra Internet (Gateway tách Key)

Các đường dẫn `/admin/*` và `/v1/*` dùng chung `MUSE2API_KEY`. Nếu bạn chia sẻ API cho người khác hoặc ứng dụng ngoài, tuyệt đối không phát `MUSE2API_KEY` trực tiếp. Hãy giữ Muse2API lắng nghe `127.0.0.1:18610` và đặt một lớp reverse proxy (Caddy/Nginx) kiểm tra `MUSE_FRONT_KEY` riêng ở phía ngoài, chỉ chuyển tiếp `/v1/*` và chặn toàn bộ `/admin/*`:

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
    path /v1/*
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

- Không mở trang quản trị với `?key=` trên URL để tránh lọt khóa vào log truy cập và lịch sử trình duyệt.
- Giữ quyền `chmod 600` cho `.env`, `data/muse2api.db` và `chmod 700` cho `data/wireguard/`.

---

## Nhập tài khoản Muse vào Pool

Ngay trên tab **Pool tài khoản** trong `/admin`, hệ thống hỗ trợ gọn gàng 3 cách thêm tài khoản (chỉ `hatch_sess` là cookie bắt buộc; `hatch_vml` là tùy chọn):

1. **Đăng nhập Muse trực tiếp trên Web (Khuyên dùng)**:
   - Nhấn nút **Đăng nhập Muse** trên tab Pool tài khoản để mở trình duyệt cô lập truyền màn hình trực tiếp lên web. Bạn tự nhập email, mật khẩu và mã xác minh; khi vào tới màn hình chat, hệ thống tự thu trọn bộ cookie (gồm cả `httpOnly`), lưu vào pool rồi đóng trình duyệt tạm.
2. **Nhập tự động hàng loạt (Auto-Import)**:
   - Nhấn **Nhập tự động hàng loạt** để dán danh sách tài khoản theo định dạng `email|password|2FA` (có thể gắn proxy tự động từ kho proxy); hệ thống sẽ tự đăng nhập và nạp cookie lần lượt vào pool.
3. **Dán Cookie thủ công**:
   - Nhấn **Nhập Cookie** để dán trực tiếp 1 chuỗi cookie (`hatch_sess=...`) hoặc nhiều dòng theo định dạng `nhãn | chuỗi cookie` (lấy từ dòng `cookie:` trong Request Headers của tab Network khi đã đăng nhập [muse.ai](https://muse.ai/)).

---

## Kho Proxy tích hợp (WireGuard & HTTP/SOCKS5)

Mở tab **Pool Proxy** trong `/admin`:

- **WireGuard (`.conf`)**: Tải lên một hoặc nhiều tệp `.conf` (ví dụ Proton VPN, Mullvad, WireGuard tự dựng). Hệ thống tự chuẩn hóa cấu hình về thuần IPv4 + DNS `1.1.1.1`, chặn trùng `PrivateKey`, tự cấp phát cổng loopback trong khoảng `MUSE2API_WG_PORT_START` đến `MUSE2API_WG_PORT_END` (mặc định `18801` đến `18820`) và tự khởi động lại tunnel nếu kiểm tra kết nối bị treo.
- **HTTP / SOCKS5 / SOCKS5h**: Nhập đơn lẻ hoặc hàng loạt theo định dạng `tên | socks5://user:pass@host:port`. Mật khẩu lưu cục bộ và không bao giờ trả ngược ra API hay log.
- **Gán tự động 1:1**: Nhấn **Tự động phân bổ 1:1** để gắn proxy khỏe mạnh vào các tài khoản chưa có proxy. Nếu proxy lỗi, hệ thống báo lỗi rõ ràng và **không âm thầm chuyển sang kết nối trực tiếp**.

---

## Ví dụ gọi API

> **Cài nhanh trọn bộ tài liệu dạng Agent Skill** (dùng cho Claude Code, Codex, Cursor, Antigravity hoặc đọc nhanh qua terminal):
> ```bash
> mkdir -p ~/.claude/skills/muse2api && curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/skills/muse2api/SKILL.md -o ~/.claude/skills/muse2api/SKILL.md
> ```

Mọi endpoint được bảo vệ đều chấp nhận một trong hai header:

```http
Authorization: Bearer <MUSE2API_KEY>
```
hoặc
```http
x-api-key: <MUSE2API_KEY>
```

### 1. Hội thoại (OpenAI Chat Completions & Responses API)

```bash
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [
      {"role": "user", "content": "Viết hàm kiểm tra số nguyên tố bằng Python"}
    ],
    "stream": true
  }'
```

### 2. Hội thoại chuẩn Anthropic (`/v1/messages`)

```bash
curl -X POST "http://127.0.0.1:18610/v1/messages" \
  -H "x-api-key: $MUSE2API_KEY" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "claude-sonnet-4",
    "max_tokens": 1024,
    "messages": [
      {"role": "user", "content": "Giải thích ngắn gọn về SQLite WAL"}
    ]
  }'
```

### 3. Tạo ảnh & Chỉnh sửa ảnh (`muse-image` / `muse-image-2.0`)

```bash
curl -X POST "http://127.0.0.1:18610/v1/images/generations" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-image-2.0",
    "prompt": "Chú chó Shiba mặc đồ phi hành gia, ánh sáng điện ảnh, sắc nét",
    "size": "16:9",
    "response_format": "url"
  }'
```

Với ảnh cần thời gian xử lý dài (tránh timeout của CDN/Proxy), dùng quy trình bất đồng bộ:
1. `POST /v1/images/tasks` (hỗ trợ header `Idempotency-Key`) trả về HTTP `202` kèm `id`.
2. Gọi định kỳ `GET /v1/images/tasks/{id}` để đọc trạng thái và URL ảnh.
3. Tải thẳng tệp nhị phân qua `GET /v1/images/tasks/{id}/content`.

Hỗ trợ truyền nhiều ảnh tham chiếu qua `images` (cùng các bí danh tương thích `reference_images`, `image_urls`, `character_images`) hoặc tải tệp multipart lặp lại trường `image` tại `/v1/images/edits`.

### 4. Tạo video (`muse-video` / `muse-video-2.0`)

```bash
# Bước 1: Tạo tác vụ video (hỗ trợ 4 đến 30 giây và 6 tỉ lệ: 21:9, 16:9, 4:3, 1:1, 3:4, 9:16)
curl -X POST "http://127.0.0.1:18610/v1/videos" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-video-2.0",
    "prompt": "Cảnh hoàng hôn trên biển với @Image1, máy quay lia chậm điện ảnh",
    "images": [{"url": "https://example.com/start.png"}],
    "duration": 10,
    "size": "16:9"
  }'

# Bước 2: Kiểm tra tiến độ
curl "http://127.0.0.1:18610/v1/videos/<task_id>" \
  -H "Authorization: Bearer $MUSE2API_KEY"

# Bước 3: Tải trực tiếp tệp MP4 thành phẩm
curl -L "http://127.0.0.1:18610/v1/videos/<task_id>/content" \
  -H "Authorization: Bearer $MUSE2API_KEY" -o output.mp4
```

Các tùy chọn nâng cao trên `/v1/videos`: `video_mode` (`edit` hoặc `extend`), thẻ tham chiếu `@Image1` / `@Video1` / `@Audio1`, kèm tư liệu `videos`, `audios`, `files`.

### 5. Giới hạn tư liệu tham chiếu

| Hạng mục | Giới hạn |
|---|---|
| Số lượng | Tối đa 10 tệp mỗi yêu cầu (tổng mọi trường) |
| Dung lượng | Mỗi tệp tối đa 40 MiB; tổng tối đa 100 MiB |
| Ảnh | `jpg`, `png`, `gif`, `webp`, `heic`, `heif`, `avif` |
| Video | `mp4`, `mov`, `webm`, `3gp` (thời lượng không quá 120 giây) |
| Âm thanh | `mp3`, `wav`, `m4a`, `ogg`, `flac`, `aac`, `opus` |
| Tài liệu | `pdf`, `doc`, `docx` |

> **Lưu ý dùng lại ảnh cục bộ**: Để chống SSRF, URL ảnh tham chiếu mặc định chỉ chấp nhận địa chỉ công khai. Nếu muốn gửi lại ảnh do chính dịch vụ vừa sinh ở `127.0.0.1`, hãy mã hóa thành Data URL (`data:image/webp;base64,...`).

### 6. Kiểm tra sức khỏe dịch vụ

- `GET /healthz`: Kiểm tra tiến trình còn sống (không cần key).
- `GET /readyz`: Trả về số tài khoản sẵn sàng ảnh/video, số tác vụ đang chờ, chế độ truyền tải (`transport`) và trạng thái Rust worker (`rust_worker`, `rust_active_tasks`, `warm_noise_conns`).

---

## Danh sách biến môi trường

| Tên biến | Mặc định | Mô tả |
|---|---|---|
| `MUSE2API_KEY` | Tự sinh | Khóa xác thực trang quản trị và API (bắt đầu bằng `m2a_`) |
| `MUSE2API_HOST` | `0.0.0.0` | IP lắng nghe của FastAPI bên trong dịch vụ |
| `MUSE2API_PORT` | `18610` | Cổng HTTP của dịch vụ |
| `MUSE2API_PUBLIC_BASE` | Trống | URL công khai bên ngoài (ví dụ `https://api.yourdomain.com`) |
| `MUSE2API_TRANSPORT` | `auto` | Kênh kết nối: `auto` (ưu tiên Noise, dự phòng Chromium), `noise`, hoặc `browser` |
| `MUSE2API_RUST_WORKER` | `1` | Bật (`1`) hoặc tắt (`0`) sidecar `muse-noise-worker` viết bằng Rust |
| `MUSE2API_RUST_WORKER_PORT` | `18619` | Cổng loopback nội bộ của Rust Noise Worker |
| `MUSE2API_RUST_WORKER_BIN` | Tự tìm | Đường dẫn tệp thực thi `muse-noise-worker` |
| `MUSE2API_CONCURRENCY` | `8` (`1000` trong Docker) | Số tác vụ tạo nội dung đồng thời tối đa |
| `MUSE2API_DB_PATH` | `data/muse2api.db` | Đường dẫn tệp SQLite WAL tùy chỉnh |
| `MUSE2API_MAX_TASKS` | `500` (`2000` trong Docker) | Số bản ghi tác vụ tối đa giữ lại trong lịch sử |
| `MUSE2API_MEDIA_RETENTION_DAYS` | `0` (`3` trong Docker) | Số ngày giữ tệp media đã tạo (`0` = giữ vĩnh viễn) |
| `MUSE2API_DOWNLOAD_TEMP_TTL` | `7200` | Thời gian giữ thư mục tải tạm (giây) |
| `MUSE2API_IMAGE_TIMEOUT` | `240` | Giới hạn thời gian tạo ảnh (giây) |
| `MUSE2API_VIDEO_TIMEOUT` | `600` | Giới hạn thời gian tạo video (giây) |
| `MUSE2API_CHAT_TIMEOUT` | `300` | Giới hạn thời gian hội thoại (giây) |
| `MUSE2API_WG_PORT_START` | `18801` | Cổng bắt đầu cho WireGuard `wireproxy` cục bộ |
| `MUSE2API_WG_PORT_END` | `18820` | Cổng kết thúc cho WireGuard `wireproxy` cục bộ |
| `MUSE2API_WIREPROXY_BIN` | Tự tìm | Đường dẫn tệp thực thi `wireproxy` |
| `MUSE2API_BUSY_RETRIES` | `3` | Số lần thử lại khi muse.ai báo quá tải / 503 (`0` = tắt) |
| `MUSE2API_BUSY_RETRY_DELAY` | `20` | Số giây chờ trước khi thử lại khi quá tải |
| `MUSE2API_VIDEO_HEDGE` | `1` (`0` trong Docker) | Chạy song song video trên 2 tài khoản rảnh khi gặp quá tải gần đây (`0` = tắt) |
| `MUSE2API_VIDEO_HEDGE_WINDOW` | `1200` | Thời gian (giây) duy trì chế độ song song sau lần gặp quá tải |
| `MUSE2API_KEEPALIVE_DISABLED_ACCOUNTS` | `0` | Bật `1` để vẫn gia hạn ngầm tài khoản đang tắt |
| `MUSE2API_REF_IMAGE_LOCAL_FILES` | `0` | Cấm đọc đường dẫn tệp máy chủ qua API (`0` = an toàn) |
| `MUSE2API_REF_IMAGE_PRIVATE_FETCH` | `0` | Cấm tải URL IP nội bộ/localhost để chống SSRF (`0` = an toàn) |
| `MUSE2API_ESTIMATE_USAGE` | `0` | Đặt `1` để ước lượng token theo ký tự (gắn header `X-Muse2api-Usage: estimated`) |
| `MUSE2API_MANAGED_DEPLOYMENT` | `0` (`1` trong Docker) | Đặt `1` để khóa nút nâng cấp Git trực tuyến trong container |
| `MUSE2API_REPOSITORY` | `HadesDev99/muse2api` | Kho GitHub dùng để kiểm tra cập nhật |
| `MUSE2API_REPO_REF` | `main` | Nhánh GitHub dùng để kiểm tra cập nhật |
| `MUSE2API_CHROMIUM` | Tự tìm | Đường dẫn tệp thực thi Chromium/Chrome |
| `MUSE2API_CDP_PORT` | `19210` | Cổng giao tiếp CDP nội bộ |

Xem thêm tài liệu chi tiết về báo cáo tương thích 13 AI Coding Agent & 5 SDK/Framework tại [docs/AGENT_COMPATIBILITY_REPORT.md](docs/AGENT_COMPATIBILITY_REPORT.md), hàng đợi tại [docs/GENERATION_QUEUE.md](docs/GENERATION_QUEUE.md), báo cáo phiên bản tại [docs/VERSION_REPORTING.md](docs/VERSION_REPORTING.md), quy trình đóng góp tại [CONTRIBUTING.md](CONTRIBUTING.md) và chính sách bảo mật tại [SECURITY.md](SECURITY.md).

---

## Kiểm thử

Chạy bộ kiểm thử offline (không cần tài khoản thật hay mạng ngoài):

```bash
# Kiểm thử Rust Noise Worker
cd rust-worker && cargo test

# Kiểm thử Python (bảo mật, SQLite WAL & 50k scheduler benchmark, Noise client, Proxy Pool, Muse v2)
PYTHONPATH=src python tests/test_audit_fixes.py
PYTHONPATH=src python tests/test_store_scale.py
PYTHONPATH=src python tests/test_noise_client.py
PYTHONPATH=src python tests/test_proxy_pool.py
PYTHONPATH=src python tests/test_muse_v2_models.py
PYTHONPATH=src python tests/test_ref_image_safety.py
PYTHONPATH=src python tests/test_agent_compat.py
PYTHONPATH=src python tests/test_mcp_server.py

# Kiểm thử giao diện Việt hóa & Xử lý lỗi Admin UI
node tests/test_vi_localization.mjs
node tests/test_admin_api_error_messages.mjs
```

---

## Cam kết bảo mật & Quyền riêng tư

- **Lưu trữ cục bộ 100%**: Cookie tài khoản, cấu hình WireGuard/proxy, lịch sử tác vụ và tệp media đều nằm trong thư mục `data/` trên máy của bạn, không gửi dữ liệu đo đạc hay qua bất kỳ máy chủ trung gian nào.
- **Không đưa bí mật vào Git**: `.gitignore` đã chặn sẵn `.env`, `data/muse2api.db*`, `data/accounts.json`, `data/proxies.json`, `data/wireguard/`, `data/media/*` và `*.key` / `*.pem`.

---

## Miễn trừ trách nhiệm (Disclaimer)

- **Không liên kết thương hiệu**: Muse2API là dự án mã nguồn mở độc lập phát hành theo giấy phép MIT, không liên kết, không đại diện và không được tài trợ bởi muse.ai, OpenAI hay Anthropic. Mọi tên thương hiệu và nhãn hiệu thuộc quyền sở hữu của chủ sở hữu tương ứng.
- **Mục đích học tập và nghiên cứu**: Mã nguồn, tài liệu và video hướng dẫn chỉ phục vụ mục đích học tập, nghiên cứu kỹ thuật, kiểm thử nội bộ và tự động hóa cá nhân. Dự án không khuyến khích hay hỗ trợ bất kỳ hành vi nào vi phạm Điều khoản dịch vụ (ToS) của nền tảng hoặc quy định pháp luật hiện hành.
- **Cung cấp theo nguyên trạng (MIT "AS IS")**: Phần mềm được cung cấp theo nguyên trạng, không kèm bất kỳ cam kết hay bảo đảm nào (rõ ràng hay ngầm định). Người dùng hoàn toàn tự chịu trách nhiệm về tài khoản, dữ liệu, chi phí và mọi rủi ro phát sinh khi tải xuống, triển khai hoặc sử dụng công cụ.
- **Dữ liệu minh họa**: Toàn bộ tài khoản, địa chỉ IP, cấu hình proxy và khóa API xuất hiện trong video hướng dẫn và tài liệu mẫu đều là dữ liệu giả lập sạch phục vụ trình bày.

> *For educational and technical research purposes only. This is an independent open-source project under the MIT License and is not affiliated with, endorsed by, or sponsored by muse.ai, OpenAI, or Anthropic. Provided "AS IS" without warranty of any kind; users are solely responsible for compliance with applicable Terms of Service and laws.*

---

## Ghi nhận đóng góp (Upstream Contributors)

> **MCP Server (Streamable HTTP & Stdio)**: `POST /mcp` (controlled by `MUSE2API_MCP_ENABLED=1`) and `PYTHONPATH=src python -m muse2api.mcp_server` expose `ask_muse`, `muse_generate_image`, `muse_edit_image`, and `muse_quota` over JSON-RPC 2.0 (inspired by [shroomgaze/muse-app](https://github.com/shroomgaze/muse-app), MIT).

Cảm ơn các nhà phát triển từ kho gốc [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api):

- **[@cpt-kenvie](https://github.com/cpt-kenvie)** (PR [#2](https://github.com/czg86389-hub/muse2api/pull/2)): Sửa lỗi Docker Compose đọc `.env`
- **[@djs-91](https://github.com/djs-91)** (PR [#9](https://github.com/czg86389-hub/muse2api/pull/9)): Sửa lỗi Base URL khi chưa cấu hình `MUSE2API_PUBLIC_BASE`
- **[@toby-bridges](https://github.com/toby-bridges)** (PR [#8](https://github.com/czg86389-hub/muse2api/pull/8)): Tương thích giao diện tiếng Trung, xác nhận tệp đính kèm và phát hiện Stop
- **[@LF2023](https://github.com/LF2023)** (PR [#18](https://github.com/czg86389-hub/muse2api/pull/18)): Sửa lỗi bắt nhầm ảnh bìa tĩnh thay cho video
- **[@wuliaolaozi](https://github.com/wuliaolaozi)** (PR [#27](https://github.com/czg86389-hub/muse2api/pull/27)): Đọc hạn mức đa ngôn ngữ
- **[@CarloCPP](https://github.com/CarloCPP)** (PR [#6](https://github.com/czg86389-hub/muse2api/pull/6), [#26](https://github.com/czg86389-hub/muse2api/pull/26)): Đóng góp Tampermonkey userscript và đơn giản hóa cookie bắt buộc
- **[@gr219](https://github.com/gr219)** (PR [#31](https://github.com/czg86389-hub/muse2api/pull/31)): Hỗ trợ đa ngôn ngữ cho trang quản trị và tiện ích Chrome
- **[@Yeadon8888](https://github.com/Yeadon8888)** (PR [#32](https://github.com/czg86389-hub/muse2api/pull/32), [#60](https://github.com/czg86389-hub/muse2api/pull/60)): Hỗ trợ nhiều ảnh tham chiếu có thứ tự và giữ cookie xoay vòng
- **[@pandalaohe](https://github.com/pandalaohe)** (PR [#24](https://github.com/czg86389-hub/muse2api/pull/24)): Chính sách bảo mật tệp nội bộ / URL riêng tư và chống DNS rebinding
- **[@QuartzWarrior](https://github.com/QuartzWarrior)** (PR [#25](https://github.com/czg86389-hub/muse2api/pull/25)): Proxy HTTP độc lập cho từng tài khoản và bộ kiểm thử cách ly
- **[@Roins-hub](https://github.com/Roins-hub)** (PR [#40](https://github.com/czg86389-hub/muse2api/pull/40)): Tương thích ô nhập mới của Muse và tư liệu video/âm thanh/tài liệu
- **[@WXJJ0520](https://github.com/WXJJ0520)** (PR [#48](https://github.com/czg86389-hub/muse2api/pull/48)): Khoanh vùng nút gửi trong composer hiện tại và kiểm thử Chromium
- **[@ALight777](https://github.com/ALight777)** (PR [#51](https://github.com/czg86389-hub/muse2api/pull/51), [#55](https://github.com/czg86389-hub/muse2api/pull/55), [#57](https://github.com/czg86389-hub/muse2api/pull/57), [#58](https://github.com/czg86389-hub/muse2api/pull/58)): Cách ly kho cookie theo cửa sổ, hàng đợi riêng, báo cáo phiên bản chính xác và ảnh thu nhỏ video
- **[@Aster110](https://github.com/Aster110)** (PR [#66](https://github.com/czg86389-hub/muse2api/pull/66), [#67](https://github.com/czg86389-hub/muse2api/pull/67)): Hướng dẫn VPS RAM nhỏ và ước lượng usage (`MUSE2API_ESTIMATE_USAGE`)
- **[@hikenshi](https://github.com/hikenshi)** (Issue [#68](https://github.com/czg86389-hub/muse2api/issues/68)): Phát hiện và xử lý triệt để tiến trình zombie Chromium / `chrome_crashpad` trong Docker

---

## Giấy phép

Dự án phát hành theo giấy phép [MIT License](LICENSE).
