FROM golang:1.26-alpine AS wg-builder
RUN apk add --no-cache git
RUN CGO_ENABLED=0 go install github.com/windtf/wireproxy/cmd/wireproxy@v1.1.3

FROM rust:slim-bookworm AS rust-builder
WORKDIR /build
COPY rust-worker/Cargo.toml rust-worker/Cargo.lock* ./
COPY rust-worker/src ./src
RUN cargo build --release

FROM python:3.11-slim-bookworm

# Môi trường nền tảng và cấu hình Chromium
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 \
    MUSE2API_HOME=/app \
    MUSE2API_HOST=0.0.0.0 \
    MUSE2API_PORT=18610 \
    MUSE2API_CHROMIUM=/usr/bin/chromium \
    MUSE2API_CDP_PORT=19210

ARG BUILD_SHA=
ENV MUSE2API_BUILD_SHA=$BUILD_SHA
LABEL org.opencontainers.image.revision=$BUILD_SHA

WORKDIR /app

# Cài đặt Chromium, phông chữ và các gói phụ thuộc cốt lõi
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    ffmpeg \
    fonts-wqy-zenhei \
    fonts-freefont-ttf \
    procps \
    tini \
    curl \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=wg-builder /go/bin/wireproxy /usr/local/bin/wireproxy
COPY --from=rust-builder /build/target/release/muse-noise-worker /usr/local/bin/muse-noise-worker

# Cài đặt thư viện Python phụ thuộc
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Sao chép mã nguồn và các thư mục cần thiết
COPY admin.html guided_login.html app.py auto_import.py cdp.py config.py engine.py guided_login.py noise_client.py rust_bridge.py store.py proxy.py proxy_pool.py tunnel.py generation_timing.py thumbnails.py version.json chat_protocol.py mcp_server.py schema_validator.py thread_cache.py ./
COPY deploy/ ./deploy/
COPY tools/ ./tools/

# Tạo thư mục lưu trữ dữ liệu bền vững
RUN mkdir -p /app/data/media /app/data/downloads /root/muse2api-profiles

VOLUME ["/app/data"]

EXPOSE 18610

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "18610", "--backlog", "2048"]
