FROM rust:slim-bookworm AS rust-builder
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /build/rust-worker
COPY rust-worker/Cargo.toml rust-worker/Cargo.lock* ./
COPY rust-worker/src ./src
RUN cargo build --release

ARG WIREMUX_REPO=https://github.com/HadesDev99/wiremux.git
ARG WIREMUX_REF=v2.0.2
WORKDIR /build/wiremux
RUN git clone --depth 1 --branch "${WIREMUX_REF}" "${WIREMUX_REPO}" . \
    && cargo build --release --locked --bin wiremux

FROM python:3.11-slim-bookworm

# Môi trường nền tảng và cấu hình Chromium
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 \
    PYTHONPATH=/app/src \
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
    xvfb \
    ffmpeg \
    fonts-wqy-zenhei \
    fonts-freefont-ttf \
    procps \
    tini \
    curl \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=rust-builder /build/wiremux/target/release/wiremux /usr/local/bin/wiremux
COPY --from=rust-builder /build/rust-worker/target/release/muse-noise-worker /usr/local/bin/muse-noise-worker

# Cài đặt thư viện Python phụ thuộc
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Sao chép mã nguồn và các thư mục cần thiết
COPY pyproject.toml version.json ./
COPY src/ ./src/
COPY deploy/ ./deploy/
COPY tools/ ./tools/

# Tạo thư mục lưu trữ dữ liệu bền vững
RUN mkdir -p /app/data/media /app/data/downloads /root/muse2api-profiles

VOLUME ["/app/data"]

EXPOSE 18610

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "uvicorn", "muse2api.app:app", "--host", "0.0.0.0", "--port", "18610", "--backlog", "16384"]
