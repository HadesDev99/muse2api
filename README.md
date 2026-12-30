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
  <strong>Tiếng Việt</strong> | <a href="README_EN.md">English</a>
</p>

Chuyển đổi toàn bộ năng lực đa phương thức của **[muse.ai](https://muse.ai/)** (hội thoại AI kèm luồng suy luận, tạo/sửa ảnh Muse Image 2, tạo video Muse Video 2 có âm thanh đồng bộ) thành **API Gateway tương thích OpenAI, Anthropic, Gemini và MCP**.

Muse2API dùng **Rust Tokio Noise Worker (`muse-noise-worker`)** kết nối trực tiếp tới máy chủ Muse qua giao thức mã hóa `Noise_XX_25519_AESGCM_SHA256` (không chạy Chromium trên đường nóng), kết hợp **SQLite bền vững ghi gom lô + bộ lập lịch chỉ mục `O(1)/O(log N)`**, **kho Proxy WireGuard 1 tiến trình (`wiremux v2.0.2` Rust) / HTTP / SOCKS5** và **Cloudflare Tunnel tích hợp sẵn**. Container giảm khoảng **88% RAM**, chịu tải tới **10.000 tác vụ đồng thời** trên luồng bất đồng bộ không giữ thread Python và quản lý mượt hàng chục nghìn tài khoản.

> **Giao diện Tiếng Việt & English sạch 100%** (mặc định Tiếng Việt, chuyển đổi trực tiếp trên Web Admin hoặc ứng dụng Desktop macOS / Windows), phát triển độc lập từ nền tảng ban đầu của [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api).

---

## Tính năng nổi bật (v2.5.0)

- **Sao lưu mã hóa & Khôi phục nạp nóng 1 chạm (`v2.5.0`)**: Xuất toàn bộ cấu hình vận hành (tài khoản Muse, proxy, tệp WireGuard, tài khoản VPN, cài đặt runtime/hàng đợi và Cloudflare Tunnel) thành `.zip` thường hoặc `.m2abak` mã hóa mật khẩu ngay trong **Cài đặt > Sao lưu & Khôi phục** (và Desktop Tauri) hoặc qua `/admin/backup/*`, tự kiểm tra toàn vẹn SHA-256, kiểm tương thích phiên bản, tạo bản dự phòng `data/backups/pre-restore-*.zip`, nạp nóng không cần khởi động lại và tự hoàn tác khi lỗi.
- **Gia cố độ ổn định phiên, tải Media nối tiếp & tinh gọn Proxy / Cài đặt (`v2.5.0`)**: Đồng bộ bộ header Chrome TLS/UA/Client Hints và múi giờ Falco theo vùng proxy, hỗ trợ tải media nối lại bằng HTTP Range trên cả Rust lẫn Python Noise worker, ưu tiên lập lịch tài khoản khỏe và xoay dự phòng khi lỗi xác thực; tinh gọn kho Proxy về 3 trạng thái thực tế (`Tốt` kèm ms, `Tạm lỗi`, `Bị chặn vùng`), không tự tắt cứng proxy khi gặp timeout/5xx tạm thời, gộp `auto_switch_proxy` về 1 công tắc chung; hợp nhất `queue_timeout` vào `data/runtime-settings.json`, hiển thị các mục đang ghi đè `.env` kèm nút khôi phục mặc định (`POST /admin/runtime-settings/reset`), gộp lưu media thành 1 chế độ 3 mức, cảnh báo khi `Public Base URL` ghi đè Tunnel và đồng bộ luồng mặc định của Tự động nhập theo Cài đặt.
- **Proxy tùy chọn cho đăng nhập VPN & tự hồi phục tài khoản (`v2.4.0`)**: Cho phép chọn proxy từ kho hoặc nhập tay HTTP/SOCKS5 khi đăng nhập, đăng nhập lại và tự gia hạn cookie ngầm cho Surfshark/Proton, hỗ trợ đổi hoặc gỡ proxy 1 chạm, kiểm tra nhanh proxy trong 6 giây trước khi mở Chrome, tách rõ lỗi proxy với lỗi phiên và cảnh báo khi proxy nguồn bị xóa/tắt/rớt; tự động mở lại các tài khoản Muse bị tạm tắt tạm thời do mất proxy ngay khi mạng hồi phục.
- **Tự nhập / Tự đăng nhập lại song song & ổn định tạo video (`v2.4.0`)**: Nâng cấp Auto-Import và Auto Re-Login chạy song song 1 đến 10 luồng (mặc định 3) có giữ chỗ proxy chống trùng slot; bổ sung dự phòng GeoJS, phân loại lỗi `budget_exhausted` và định dạng video trên cả Rust lẫn Python worker, hạ ưu tiên tự hồi theo `video_fail_streak`, tự xóa tạm nghỉ vùng khi đổi proxy, hỗ trợ trường `seconds` trên `POST /v1/videos` và phân tầng timeout video mặc định theo độ dài clip.
- **Quản lý tài khoản VPN Surfshark / Proton & tự giữ phiên (`v2.3.0`)**: Đăng nhập 1 chạm ngay trong bảng quản trị (mở Chrome thật trên máy hoặc chạy Xvfb trong Docker) để tự động sinh và kiểm tra IP hàng loạt cấu hình WireGuard; lưu hồ sơ Chromium riêng theo từng tài khoản để tự hồi sinh phiên ngầm khi cookie hết hạn hoặc gặp Cloudflare, tự đọc và theo dõi ngày hết hạn gói (subscription) kèm cảnh báo 7 ngày và ghi chú tay; bổ sung tìm kiếm, lọc theo nguồn/trạng thái, phân trang và thao tác hàng loạt trên tab Proxy (mở dải cổng `18801 đến 18900`).
- **Tùy chọn bỏ mật khẩu quản trị cục bộ, khôi phục 1 lệnh & nâng cấp an toàn (`v2.3.0`)**: Cho phép chọn bỏ mật khẩu quản trị trên máy cục bộ (API `/v1/*` và truy cập từ xa qua Tunnel vẫn luôn khóa bằng `MUSE2API_KEY`), bổ sung script khôi phục khẩn cấp 1 lệnh chạy 100% cục bộ cho macOS/Linux/Windows, tự đăng nhập lại tài khoản Muse hết phiên nối tiếp theo từng đợt 5 tài khoản, và thêm cổng kiểm tra tác vụ nền (`/admin/update/preflight`) cùng dọn sạch tiến trình trình duyệt và xả SQLite trước khi nâng cấp trên cả Web lẫn Desktop App.
- **Kiến trúc bất đồng bộ 10.000 luồng & Rust Noise Worker 64 nhánh (`v2.2.0`)**: Toàn bộ luồng tạo ảnh, tạo video và 4 cổng chat SSE đi thẳng qua cầu nối HTTP keep-alive bất đồng bộ trên `uvloop` (không giữ thread Python khi chờ), `NoisePool` chia 64 shard (16.384 kết nối ấm), bộ nhớ đệm ảnh/video tham chiếu đổ đĩa (`ref_spool`) tránh phình RAM, ghi gom lô SQLite nền và khóa tài khoản `O(1)` hỗ trợ chỉnh nóng `max_concurrency` từ `1 đến 10000`.
- **Chẩn đoán tài khoản bị chặn, tự đăng nhập lại & thao tác hàng loạt (`v2.2.0`)**: Tự nhận diện trạng thái `checkpoint`, `banned`, `age_verification`, `vm_disabled`, `waitlist` và `reactivation` ngay lúc nhập/đăng nhập có hướng dẫn lẫn lúc chạy; lưu thông tin đăng nhập cục bộ để tự đăng nhập lại khi hết phiên (hỗ trợ tự đọc mã OTP 6 số từ `tempmail.plus` và URL OTP); tab Tài khoản hỗ trợ chọn nhiều tài khoản để bật/tắt, cập nhật hạn mức, gỡ tạm nghỉ, tự đăng nhập lại hoặc xóa hàng loạt.
- **Gia cố Proxy `wiremux v2.0.2` & Khôi phục mạng tự động (`v2.2.0`)**: Nâng cấp sidecar `wiremux` lên `v2.0.2` (chống tái sử dụng handle socket TCP khi đóng đột ngột, chống rò rỉ `SocketSet`, mở đệm TCP 256 KiB / 1024 socket mỗi tunnel, giữ bộ nhớ đệm DNS cũ 30 phút khi DNS ngoài chập chờn và chủ động bắt tay lại WireGuard); tầng vận chuyển tự phân biệt lỗi proxy với lỗi tài khoản để xoay proxy/tài khoản sạch thay vì đứt tác vụ.
- **Hạn mức & Dung lượng Video theo giây chuẩn chu kỳ tuần (`v2.1.0`)**: Đo trực tiếp thời lượng thật từ phần header file MP4/WebM (không nạp cả file vào RAM), bám đúng mốc `weekly_reset_at` của từng tài khoản từ Meta (tự tịnh tiến khi tắt máy qua ngày reset và tự phát hiện server reset sớm giữa tuần). Bộ điều phối ưu tiên tài khoản tiêu ít giây nhất; tab Pool hiển thị thẻ **Dung lượng video 7 ngày** theo giây khả dụng trên tổng sức chứa, số giây sắp hồi trong 24 giờ tới, cảnh báo sắp chạm trần và ô chỉnh trần mặc định `120s/acc`.
- **Studio chạy song song & Media đa phương thức**: Hỗ trợ `muse-image-2.0` (2K) và `muse-video-2.0` (clip đơn **4 đến 30 giây**, 720p, 24fps, âm thanh gốc, đủ 6 tỉ lệ khung hình, thẻ `@Image1` / `@Video1` / `@Audio1`, chế độ `edit` / `extend`). Studio hỗ trợ chạy song song `1 đến 20` luồng, nhập nhiều dòng prompt theo lô và tách riêng ngân sách chờ hàng đợi với thời gian xử lý thực để không cắt sớm job xếp hàng lâu.
- **Tương thích trọn bộ AI Coding Agent, SDK & MCP**: Hỗ trợ `/v1/chat/completions`, `/v1/responses` (+ `/compact` + `function_call`), `/v1/messages` (+ `/count_tokens`), Gemini gốc `/v1beta/models` (`:generateContent`, `:streamGenerateContent`) và MCP Server `POST /mcp` / Stdio (`ask_muse`, `muse_generate_image`, `muse_edit_image`, `muse_generate_video`, `muse_quota`). Tích hợp Tool Calling bảo vệ nonce theo phiên, xuất JSON chuẩn lược đồ (`json_schema`), tách luồng suy luận (`reasoning_content` / `thinking`), bộ nhớ đệm phiên chat nhiều lượt (`ThreadCache`), nén đầu ra tool RTK và cài 1 chạm cho 6 AI CLI trong tab Tài liệu. Xem báo cáo thực tế **13 Agent & 5 SDK đạt 100% PASS** tại [docs/AGENT_COMPATIBILITY_REPORT.md](docs/AGENT_COMPATIBILITY_REPORT.md).
- **Kho Proxy 4 lớp chất lượng & Cloudflare Tunnel tích hợp**: Hỗ trợ WireGuard `.conf` ghép kênh trong 1 tiến trình Rust duy nhất qua **[wiremux](https://github.com/HadesDev99/wiremux)** (chỉ ~1 MB binary, ~4 đến 6 MB RAM cho hàng chục đến cả trăm tunnel, tra cứu DNS trực tiếp trong tunnel, hot-reload không rớt kết nối, hỗ trợ cả HTTP lẫn SOCKS5) cùng proxy HTTP/SOCKS5 bên ngoài, kiểm tra IP 4 lớp kèm tự cách ly và chuyển tài khoản sang proxy sạch, tùy chỉnh `1 đến 1000` tài khoản mỗi proxy. Tích hợp Quick Tunnel 1 chạm và Custom Domain OAuth (mặc định chỉ mở API, chặn truy cập trang quản trị từ xa).
- **Lưu trữ bền vững & Cài đặt nóng không cần khởi động lại**: Mặc định dùng SQLite chế độ ghi thẳng `DELETE` (`synchronous=FULL`) chống hỏng file trên Docker VirtioFS kèm bản sao lưu nguyên tử `muse2api.accounts.backup.json` tự phục hồi; Reset VM và đọc hạn mức thuần HTTP; toàn bộ cài đặt vận hành (bao gồm `max_concurrency` `1 đến 10000`, `queue_timeout`, Tool Calling, MCP, RTK) chỉnh nóng và lưu bền vững tại `data/runtime-settings.json`.
- **Gia cố bảo mật mặc định**: So khớp API Key thời gian hằng số (`hmac.compare_digest`), header `X-Content-Type-Options: nosniff` + `Content-Security-Policy: default-src 'none'; sandbox` trên `/v1/media/*`, chặn đọc tệp cục bộ / SSRF mặc định, khóa quyền `chmod 600` cho `.env`, và Docker mặc định chỉ lắng nghe `127.0.0.1`.

---

## Kiến trúc & Cấu trúc thư mục

```text
Client (OpenAI / Anthropic / Gemini SDK / Coding Agents / MCP / Web Studio)
        │
        ▼
FastAPI Gateway (:18610) + SQLite (data/muse2api.db + atomic backup)
        ├──► Rust Tokio Noise Worker (127.0.0.1:18619) ──► Noise WS Pool ──► muse.ai
        ├──► WireGuard / HTTP / SOCKS5 Proxy Pool (wiremux 1-process :18801..18820)
        ├──► Built-in Cloudflare Tunnel (cloudflared, API-only remote guard)
        └──► Chromium CDP (chỉ dùng khi Guided Login / Auto-Import / Fallback)
```

```text
.
├── src/muse2api/        # Backend Python (FastAPI, scheduler, SQLite store, proxy pool, tunnel, MCP)
│   └── static/          # Tệp tĩnh và admin.html đơn tệp biên dịch từ web/
├── rust-worker/         # Sidecar Rust Tokio Noise Worker (muse-noise-worker)
├── web/                 # Giao diện quản trị React + Vite + Tailwind + shadcn/ui
├── desktop/             # Ứng dụng Desktop Tauri v2 cho macOS và Windows
├── skills/muse2api/     # Bộ Agent Skill công khai (SKILL.md nhúng sẵn vào admin.html)
├── docs/                # Tài liệu kỹ thuật (báo cáo Agent, hàng đợi, phiên bản)
├── deploy/              # Cấu hình triển khai systemd và Nginx
├── tools/               # Công cụ build admin.html và quy trình release SemVer qua PR
└── tests/               # Bộ kiểm thử offline (Python, Node.js, Rust, Chromium layout)
```

---

## Triển khai nhanh

### Ứng dụng Desktop (macOS & Windows, cài 1 chạm)

Tải bộ cài `.dmg` (macOS Apple Silicon) hoặc `.exe` / `.msi` (Windows x64) tại [GitHub Releases](https://github.com/HadesDev99/muse2api/releases/latest). App hỗ trợ tự cập nhật trực tiếp bên trong ứng dụng; xem hướng dẫn chi tiết tại [desktop/README.md](desktop/README.md).

- **Video hướng dẫn cài đặt và sử dụng từ A đến Z (1080p, 4 phút 37 giây, tiếng Việt)**: [Tải hoặc xem muse2api-tutorial-vi.mp4](https://github.com/HadesDev99/muse2api/releases/download/v2.0.1/muse2api-tutorial-vi.mp4)

### Cách 1: Docker Compose (Khuyên dùng cho máy chủ / VPS)

Dockerfile đa tầng thuần Rust tự biên dịch sẵn cả **`muse-noise-worker`** lẫn **`wiremux`** trong một container (không cần cài Go):

```bash
git clone https://github.com/HadesDev99/muse2api.git
cd muse2api
cp .env.example .env && chmod 600 .env
# Sửa MUSE2API_KEY trong .env thành khóa mạnh của riêng bạn
docker compose up -d --build
```

Kiểm tra trạng thái worker (`rust_worker: true`):

```bash
curl -s http://127.0.0.1:18610/readyz
```

Mở bảng quản trị tại `http://127.0.0.1:18610/admin` (hoặc qua SSH tunnel trên VPS: `ssh -L 18610:127.0.0.1:18610 user@your-vps`). Lần đầu truy cập trên máy cục bộ, trang quản trị cho phép đặt **mật khẩu/PIN quản trị** hoặc chọn **Bỏ qua, không dùng mật khẩu quản trị** (chỉ áp dụng cho truy cập cục bộ; API `/v1/*` và truy cập từ xa qua Tunnel vẫn luôn được bảo vệ bằng `MUSE2API_KEY`). Có thể bật hoặc tắt chế độ này bất cứ lúc nào trong **Cài đặt > Mật khẩu quản trị** (hoặc đặt `MUSE2API_ADMIN_NO_AUTH=1` trong `.env`).

> **Lưu ý mạng mặc định**: `docker-compose.yml` chỉ gắn `127.0.0.1:18610:18610` để tránh lộ trang quản trị ra Internet. Dùng Cloudflare Tunnel tích hợp sẵn (chế độ chỉ API) hoặc reverse proxy Caddy/Nginx có TLS khi mở API ra ngoài.

### Cách 2: Cài trực tiếp trên Linux / macOS (Không dùng Docker)

```bash
# 1. Gói hệ thống (Ubuntu / Debian)
sudo apt-get update && sudo apt-get install -y chromium ffmpeg fonts-wqy-zenhei python3 python3-pip python3-venv curl

# 2. Môi trường Python
git clone https://github.com/HadesDev99/muse2api.git /opt/muse2api
cd /opt/muse2api
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && chmod 600 .env

# 3. Biên dịch Rust Noise Worker (khuyến nghị để mở khóa 1000+ concurrency)
(cd rust-worker && cargo build --release)

# 4. Chạy nền qua systemd
sudo cp deploy/muse2api.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now muse2api
```

*(Nếu chưa cài Rust, dịch vụ tự chạy bằng tầng Python Noise `src/muse2api/noise_client.py`.)* Mẫu cấu hình Nginx chống timeout SSE nằm tại [deploy/nginx.example.conf](deploy/nginx.example.conf). Khi triển khai trên VPS đứng sau Nginx/Caddy, đổi `--host 0.0.0.0` trong `deploy/muse2api.service` thành `--host 127.0.0.1` để không mở trực tiếp cổng `18610` ra Internet.

### Khuyến nghị bảo mật khi mở API ra Internet (Gateway tách Key)

Các đường dẫn `/admin/*` và `/v1/*` dùng chung `MUSE2API_KEY`. Khi chia sẻ API cho ứng dụng ngoài, giữ Muse2API nghe trên `127.0.0.1:18610` và đặt lớp Caddy/Nginx kiểm tra `MUSE_FRONT_KEY` riêng ở ngoài, chỉ chuyển tiếp `/v1/*`, `/v1beta/*`, `/mcp` và chặn toàn bộ `/admin/*`:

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

## Quản trị Pool tài khoản, Proxy & Tunnel

Ngay trên giao diện `/admin`:

1. **Thêm tài khoản Muse (tab Tài khoản)**:
   - **Đăng nhập Muse (Khuyên dùng)**: mở trình duyệt cô lập truyền màn hình trực tiếp lên web để đăng nhập và tự thu trọn bộ cookie (gồm cả `httpOnly`).
   - **Nhập tự động hàng loạt**: dán danh sách `email|password|2FA` (hoặc `email|password|2FA|cookies`) để đăng nhập và gán proxy tự động.
   - **Nhập Cookie thủ công**: dán chuỗi `hatch_sess=...` hoặc nhiều dòng `nhãn | chuỗi cookie`.
2. **Kho Proxy tích hợp (tab Proxy)**:
   - Nhập tệp WireGuard `.conf` (chạy chung 1 tiến trình `wiremux` trên dải cổng loopback `18801` đến `18820`, chặn trùng `PrivateKey`) hoặc HTTP/SOCKS5 (`tên | socks5://user:pass@host:port`).
   - Tự kiểm tra chất lượng IP 4 lớp, tự cách ly proxy lỗi vùng và phân bổ cân bằng `1 đến 1000` tài khoản mỗi proxy (không âm thầm chạy trực tiếp khi proxy chết).
3. **Public Tunnel (tab Cài đặt)**:
   - Bật **Quick Tunnel** 1 chạm hoặc nối **Custom Domain** qua Cloudflare OAuth; mặc định chỉ mở `/v1/*`, `/v1beta/*`, `/mcp` và chặn toàn bộ `/admin/*` từ Internet.

---

## Ví dụ gọi API

> **Cài nhanh trọn bộ tài liệu dạng Agent Skill** (cho Claude Code, Codex, Cursor, Antigravity):
> ```bash
> mkdir -p ~/.claude/skills/muse2api && curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/skills/muse2api/SKILL.md -o ~/.claude/skills/muse2api/SKILL.md
> ```

Mọi endpoint đều chấp nhận `Authorization: Bearer <MUSE2API_KEY>` hoặc `x-api-key: <MUSE2API_KEY>` (riêng Gemini `/v1beta` nhận thêm `x-goog-api-key`).

### 1. Hội thoại (OpenAI `/v1/chat/completions`, `/v1/responses` & Anthropic `/v1/messages`)

```bash
# OpenAI Chat Completions (SSE streaming)
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [{"role": "user", "content": "Viết hàm kiểm tra số nguyên tố bằng Python"}],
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
    "messages": [{"role": "user", "content": "Giải thích ngắn gọn cơ chế khóa hàng đợi"}]
  }'
```

### 2. Gemini gốc (`/v1beta/models`) & MCP Server (`POST /mcp`)

```bash
# Gemini native generateContent
curl -X POST "http://127.0.0.1:18610/v1beta/models/gemini-2.5-pro:generateContent" \
  -H "x-goog-api-key: $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"contents": [{"role": "user", "parts": [{"text": "Xin chào Muse2API"}]}]}'
```

MCP Server tích hợp sẵn tại `POST /mcp` (và CLI `PYTHONPATH=src python -m muse2api.mcp_server`) cung cấp 5 công cụ JSON-RPC 2.0: `ask_muse`, `muse_generate_image`, `muse_edit_image`, `muse_generate_video`, `muse_quota` (tham khảo ý tưởng từ [shroomgaze/muse-app](https://github.com/shroomgaze/muse-app), MIT).

### 3. Tạo ảnh & Chỉnh sửa ảnh (`muse-image-2.0`)

```bash
# Khuyên dùng luồng bất đồng bộ để tránh timeout proxy
curl -X POST "http://127.0.0.1:18610/v1/images/tasks" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-image-2.0",
    "prompt": "Chú chó Shiba mặc đồ phi hành gia, ánh sáng điện ảnh, sắc nét",
    "size": "16:9",
    "response_format": "url"
  }'
# Sau đó poll GET /v1/images/tasks/<id> và tải tệp qua GET /v1/images/tasks/<id>/content
```

Cũng hỗ trợ đồng bộ qua `POST /v1/images/generations` và chỉnh sửa nhiều ảnh qua `POST /v1/images/edits` (JSON `images[]` hoặc multipart).

### 4. Tạo video (`muse-video-2.0`, 4 đến 30 giây, âm thanh gốc)

```bash
# Bước 1: Tạo tác vụ video (6 tỉ lệ: 21:9, 16:9, 4:3, 1:1, 3:4, 9:16; hỗ trợ video_mode edit/extend)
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

# Bước 2: Kiểm tra tiến độ và tải tệp MP4
curl "http://127.0.0.1:18610/v1/videos/<task_id>" -H "Authorization: Bearer $MUSE2API_KEY"
curl -L "http://127.0.0.1:18610/v1/videos/<task_id>/content" -H "Authorization: Bearer $MUSE2API_KEY" -o output.mp4
```

### 5. Giới hạn tư liệu tham chiếu & Kiểm tra sức khỏe

| Hạng mục | Giới hạn |
|---|---|
| Số lượng & Dung lượng | Tối đa 10 tệp mỗi yêu cầu; mỗi tệp tối đa 40 MiB; tổng tối đa 100 MiB |
| Ảnh | `jpg`, `png`, `gif`, `webp`, `heic`, `heif`, `avif` |
| Video | `mp4`, `mov`, `webm`, `3gp` (thời lượng tối đa 120 giây) |
| Âm thanh | `mp3`, `wav`, `m4a`, `ogg`, `flac`, `aac`, `opus` |
| Tài liệu | `pdf`, `doc`, `docx`, `txt`, `md`, `csv`, `json` |

> **Lưu ý SSRF**: Mặc định không chấp nhận đường dẫn tệp máy chủ hay URL `127.0.0.1` trong `images[].url`. Hãy mã hóa ảnh cục bộ thành Data URL (`data:image/png;base64,...`).

- `GET /healthz`: Kiểm tra tiến trình còn sống (không cần key).
- `GET /readyz`: Số tài khoản sẵn sàng ảnh/video, tác vụ đang chờ, kênh truyền tải và trạng thái Rust worker.

---

## Biến môi trường chính

Hầu hết thông số vận hành bên dưới còn có thể chỉnh nóng và lưu bền vững ngay trong tab **Cài đặt** (`/admin`, `GET/PUT /admin/runtime-settings`, và khôi phục về mặc định `.env` qua `POST /admin/runtime-settings/reset`) mà không cần khởi động lại. Xem đầy đủ chú thích trong [.env.example](.env.example).

| Tên biến | Mặc định | Mô tả |
|---|---|---|
| `MUSE2API_KEY` | Tự sinh | Khóa xác thực trang quản trị và API (tiền tố `m2a_`) |
| `MUSE2API_HOST` / `MUSE2API_PORT` | `0.0.0.0` / `18610` | Địa chỉ và cổng lắng nghe HTTP của FastAPI |
| `MUSE2API_PUBLIC_BASE` | Trống | URL công khai bên ngoài (ví dụ `https://api.yourdomain.com`) |
| `MUSE2API_TRANSPORT` | `auto` | Kênh kết nối: `auto` (ưu tiên Noise, dự phòng Chromium), `noise`, hoặc `browser` |
| `MUSE2API_RUST_WORKER` / `..._PORT` | `1` / `18619` | Bật/tắt và cổng loopback nội bộ của Rust Tokio Noise Worker |
| `MUSE2API_CONCURRENCY` | `8` (`10000` Docker) | Số tác vụ đồng thời tối đa (chỉnh nóng `1 đến 10000` trong Cài đặt) |
| `MUSE2API_IMAGE_TIMEOUT` / `VIDEO` / `CHAT` | `240` / `600` / `300` | Giới hạn thời gian xử lý từng loại tác vụ (giây) |
| `MUSE2API_DB_PATH` | `data/muse2api.db` | Đường dẫn tệp cơ sở dữ liệu SQLite |
| `MUSE2API_MAX_TASKS` | `500` (`2000` Docker) | Số bản ghi tác vụ tối đa giữ trong lịch sử |
| `MUSE2API_SAVE_MEDIA` | `1` | Bật/tắt lưu tệp media cục bộ (`0` = chỉ giữ tạm 15 phút để client tải rồi tự xóa) |
| `MUSE2API_MEDIA_RETENTION_DAYS` | `0` (`3` Docker) | Số ngày giữ tệp media khi bật lưu (`0` = giữ vĩnh viễn) |
| `MUSE2API_TOOL_PROTOCOL` | `0` (`1` Docker) | Bật giao thức Tool Calling cho AI Agent (hoặc header `X-Muse2api-Tool-Protocol`) |
| `MUSE2API_STREAM_REASONING` | `1` | Tách luồng suy luận sang `reasoning_content` / `thinking` |
| `MUSE2API_THREAD_CACHE` / `AUTO_DELETE_THREADS` | `1` / `1` | Bộ nhớ đệm hội thoại nhiều lượt và tự xóa chat tạm trên Muse |
| `MUSE2API_MCP_ENABLED` | `1` | Bật MCP server tích hợp tại `POST /mcp` |
| `MUSE2API_WG_PORT_START` / `END` | `18801` / `18820` | Dải cổng loopback cho WireGuard `wiremux` |
| `MUSE2API_WIREMUX_BIN` | Tự tìm | Đường dẫn tệp thực thi `wiremux` (tự nhận diện `PATH` hoặc `/usr/local/bin/wiremux`) |
| `MUSE2API_BUSY_RETRIES` / `VIDEO_HEDGE` | `3` / `1` (`0` Docker) | Số lần thử lại khi 503 và chế độ chạy dự phòng 2 tài khoản video |
| `MUSE2API_REF_IMAGE_LOCAL_FILES` / `PRIVATE_FETCH` | `0` / `0` | Rào chắn chống đọc tệp máy chủ và chống SSRF (giữ `0` trên production) |
| `MUSE2API_MANAGED_DEPLOYMENT` | `0` (`1` Docker) | Đặt `1` để khóa nút nâng cấp Git trực tuyến trong container |

---

## Tài liệu liên quan

| Tài liệu | Nội dung |
|---|---|
| [skills/muse2api/SKILL.md](skills/muse2api/SKILL.md) | Đặc tả API đầy đủ cho AI Agent, SDK và script tự động hóa |
| [skills/surfshark-wireguard/SKILL.md](skills/surfshark-wireguard/SKILL.md) | Agent Skill tạo hàng loạt tệp WireGuard `.conf` từ Surfshark ([SETUP.md](skills/surfshark-wireguard/SETUP.md), [PROMPT.md](skills/surfshark-wireguard/PROMPT.md)) |
| [docs/AGENT_COMPATIBILITY_REPORT.md](docs/AGENT_COMPATIBILITY_REPORT.md) | Báo cáo kiểm thử thực tế 13 AI Coding Agent, 5 SDK và Claude Desktop MCP |
| [desktop/README.md](desktop/README.md) | Hướng dẫn ứng dụng Desktop macOS/Windows, tự cập nhật và quy trình release SemVer |
| [docs/GENERATION_QUEUE.md](docs/GENERATION_QUEUE.md) | Cơ chế hàng đợi độc lập, `queue_timeout` và tách ngân sách polling trên Studio |
| [docs/VERSION_REPORTING.md](docs/VERSION_REPORTING.md) | Cơ chế kiểm tra phiên bản, `BUILD_SHA` và nâng cấp thủ công |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Cấu trúc repo, chạy kiểm thử và quy trình mở Pull Request |
| [SECURITY.md](SECURITY.md) | Nguyên tắc lưu trữ cục bộ, bảo mật triển khai và báo cáo lỗ hổng |

---

## Vận hành thực tế (Nâng cấp, Sao lưu & Xử lý sự cố)

### Nâng cấp an toàn không mất dữ liệu

- **Ứng dụng Desktop**: bấm vào thẻ phiên bản ở góc trên thanh bên (hoặc biểu tượng khay hệ thống > **Kiểm tra cập nhật**) rồi chọn **Cập nhật và khởi động lại**. Toàn bộ `.env`, DB và proxy nằm ngoài gói ứng dụng nên được giữ nguyên.
- **Docker Compose**: kéo mã mới rồi build lại container (`data/` và `.env` được mount riêng):
  ```bash
  git pull --ff-only origin main
  docker compose up -d --build
  ```
- **Linux systemd**: `git pull --ff-only origin main`, cài lại phụ thuộc nếu đổi (`pip install -r requirements.txt`), biên dịch lại `rust-worker` nếu cần rồi chạy `sudo systemctl restart muse2api`.

### Sao lưu & Khôi phục

- **Sao lưu và khôi phục 1 chạm trên trang quản trị (khuyên dùng)**: mở **Cài đặt > Sao lưu & Khôi phục** (hoặc gọi API `/admin/backup/*`) để xuất toàn bộ cấu hình vận hành gồm tài khoản Muse, proxy, tệp WireGuard, tài khoản VPN, cài đặt runtime/hàng đợi và cấu hình/chứng chỉ Cloudflare Tunnel thành một tệp `.zip` chuẩn hoặc tệp `.m2abak` mã hóa tùy chọn bằng mật khẩu (bỏ qua thư mục `media`, lịch sử tác vụ, API Key và mật khẩu quản trị). Khi khôi phục, hệ thống kiểm tra toàn vẹn SHA-256, kiểm tương thích phiên bản và tự nâng cấp cấu trúc (schema migration), tự tạo bản dự phòng tại `data/backups/pre-restore-*.zip`, nạp nóng không cần khởi động lại và tự hoàn tác nếu phát sinh lỗi.
- **Sao lưu thủ công cấp thư mục**: toàn bộ trạng thái nằm trong `.env` và thư mục `data/` (gồm `muse2api.db`, bản gương nguyên tử `muse2api.accounts.backup.json`, `proxies.json`, `wireguard/`, `vpn-accounts.json`, `vpn-profiles/`, `runtime-settings.json`, `admin_auth.json`). Với Desktop, thư mục dữ liệu nằm tại `~/Library/Application Support/com.muse2api.desktop` (macOS) hoặc `%APPDATA%\com.muse2api.desktop` (Windows). Để khôi phục thủ công, dừng dịch vụ, chép lại `.env` cùng thư mục `data/` rồi khởi động lại.

### Khôi phục mật khẩu quản trị khẩn cấp (1 lệnh, chạy cục bộ)

Mật khẩu quản trị được băm một chiều (PBKDF2-SHA256) trong `data/admin_auth.json` nên không thể giải mã ngược. Khi quên mật khẩu, chạy 1 lệnh bên dưới trực tiếp trên máy cài Muse2API để đọc `MUSE2API_KEY` (dùng dán thẳng vào ô **Mật khẩu** ở `/admin` để mở khóa ngay mà không cần khởi động lại, đồng thời tự sao chép vào clipboard trên máy cá nhân). Script mã nguồn mở, **chạy 100% cục bộ trên máy người dùng và không gửi bất kỳ dữ liệu nào ra ngoài** ([scripts/recover-admin.sh](scripts/recover-admin.sh), [scripts/recover-admin.ps1](scripts/recover-admin.ps1)):

- **macOS / Linux / WSL / Termux / Alpine (`sh` chuẩn POSIX)**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.sh | sh
  ```
- **Windows (PowerShell 5.1 / PowerShell 7+)**:
  ```powershell
  irm https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.ps1 | iex
  ```
- **Xóa hẳn tệp mật khẩu (`data/admin_auth.json`) để thiết lập lại từ đầu**:
  - macOS / Linux: `curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.sh | sh -s -- --reset`
  - Windows PowerShell: `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/HadesDev99/muse2api/main/scripts/recover-admin.ps1))) -Reset`
  - Nếu cài ở thư mục riêng, thêm `--dir /duong/dan/muse2api` (macOS/Linux) hoặc `-Dir C:\duong\dan\muse2api` (Windows).

### Xử lý sự cố thường gặp

- **macOS báo ứng dụng không xác minh / Gatekeeper**: chạy `xattr -cr /Applications/Muse2API.app` hoặc mở trong **System Settings > Privacy & Security > Open Anyway**.
- **Windows SmartScreen chặn khi mở bộ cài**: bấm **More info** rồi chọn **Run anyway**.
- **Cổng `18610` đã bị chiếm**: đổi `MUSE2API_PORT` trong `.env` (Desktop tự dò cổng trống kế tiếp từ `18610` đến `18640`).
- **Kiểm tra nhanh trạng thái worker và log**: gọi `curl -s http://127.0.0.1:18610/readyz` để kiểm tra `rust_worker: true`, xem log bằng `docker compose logs -f muse2api`, `journalctl -u muse2api -f` hoặc `logs/desktop.log` trong thư mục dữ liệu Desktop.

---

## Kiểm thử

Chạy toàn bộ bộ kiểm thử offline chuẩn trước khi commit hoặc mở PR (không cần tài khoản thật hay mạng ngoài):

```bash
# Toàn bộ chuỗi kiểm thử (version sync, admin.html, bản dịch, lỗi API, Studio polling, Rust worker, 29 bộ test Python)
python3 tools/release.py check --skip-layout --use-current-python

# Chạy kèm kiểm thử giao diện thật trên Chromium (5 cỡ màn hình, VI/EN)
python3 tools/release.py check --use-current-python
```

---

## Cam kết bảo mật & Miễn trừ trách nhiệm

- **Lưu trữ cục bộ 100%**: Cookie, cấu hình WireGuard/proxy, lịch sử tác vụ và tệp media nằm hoàn toàn trong `data/` trên máy của bạn, không gửi dữ liệu đo đạc về máy chủ trung gian. `.gitignore` đã chặn sẵn `.env`, `data/*.db*`, `data/accounts.json`, `data/proxies.json`, `data/wireguard/`, `data/media/*` và `*.key` / `*.pem`.
- **Không liên kết thương hiệu**: Muse2API là dự án mã nguồn mở độc lập theo giấy phép MIT, không liên kết hay được tài trợ bởi muse.ai, OpenAI, Anthropic hay Google.
- **Mục đích học tập và nghiên cứu**: Mã nguồn, tài liệu và video hướng dẫn phục vụ nghiên cứu kỹ thuật, kiểm thử nội bộ và tự động hóa cá nhân; phần mềm cung cấp theo nguyên trạng (MIT "AS IS") và người dùng tự chịu trách nhiệm tuân thủ Điều khoản dịch vụ cùng quy định pháp luật hiện hành.

> *For educational and technical research purposes only. Independent open-source project under the MIT License, not affiliated with or endorsed by muse.ai, OpenAI, Anthropic, or Google. Provided "AS IS" without warranty of any kind.*

---

## Ghi nhận đóng góp (Upstream Contributors)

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
