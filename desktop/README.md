# Muse2API Desktop (macOS & Windows)

Ứng dụng desktop đóng gói sẵn toàn bộ **Muse2API** (FastAPI + giao diện quản trị `admin.html` + `muse-noise-worker` Rust + `wireproxy` Go) bằng Tauri v2, chạy ngầm dưới thanh menu (macOS) hoặc khay hệ thống (Windows) và tự quản lý dữ liệu cục bộ.

## Dữ liệu lưu ở đâu?

- **macOS**: `~/Library/Application Support/com.muse2api.desktop`
- **Windows**: `%APPDATA%\com.muse2api.desktop`

Bên trong gồm `.env` (chứa `MUSE2API_KEY` tự sinh lần đầu), `data/muse2api.db`, thư mục `data/media`, `profiles/` và `logs/desktop.log`. Bạn có thể mở nhanh thư mục này từ biểu tượng khay hệ thống (**Mở thư mục dữ liệu**).

## Quy trình release chuẩn qua PR

Dùng [tools/release.py](../tools/release.py) để đồng bộ cả 6 file phiên bản (`version.json`, `pyproject.toml`, `web/package.json`, `rust-worker/Cargo.toml`, `desktop/src-tauri/tauri.conf.json`, `desktop/src-tauri/Cargo.toml`), build lại `src/muse2api/static/admin.html`, chạy toàn bộ kiểm thử, mở Pull Request vào `main` (chạy CI tự động tại [.github/workflows/ci.yml](../.github/workflows/ci.yml)), rồi sau khi merge PR mới phát hành tag, build bản macOS cục bộ, gọi CI build riêng Windows x64, gộp `latest.json` và tạo GitHub Release:

```bash
# 1. Tạo nhánh release và đồng bộ phiên bản mới (6 file version + build admin.html)
git checkout -b release/v2.0.7
python3 tools/release.py bump 2.0.7

# 2. Thêm ghi chú phát hành vào version.json (highlights, highlights_en, highlights_vi), commit và mở PR
git add -A && git commit -m "release: v2.0.7 ..."
python3 tools/release.py pr 2.0.7

# 3. Sau khi CI xanh và Merge PR vào main trên GitHub, kéo main về rồi phát hành
git checkout main && git pull --ff-only origin main
python3 tools/release.py publish 2.0.7
```

Lệnh `publish` mặc định xác minh `main` khớp `origin/main` và bản `vX.Y.Z` đã được gộp thông qua PR (`release/vX.Y.Z`), không đẩy trực tiếp commit lên `main`. Trong tình huống khẩn cấp mới truyền thêm cờ `--allow-direct`.

## Build cục bộ trên macOS (thủ công)

Yêu cầu trên máy: Python 3.11+ (khuyên dùng `uv`), Rust (`cargo`), Go và Node.js (cho `@tauri-apps/cli`).

```bash
# 1. Cài tạm môi trường build Python và dựng 3 gói sidecar (Rust + wireproxy + PyInstaller)
uv run --python 3.11 --with-requirements requirements.txt --with pyinstaller \
  python desktop/build_sidecars.py

# 2. Đóng gói file .app và .dmg
cd desktop/src-tauri
npx --yes @tauri-apps/cli@2 build
```

File thành phẩm nằm tại:
- `desktop/src-tauri/target/release/bundle/macos/Muse2API.app`
- `desktop/src-tauri/target/release/bundle/dmg/Muse2API_2.0.0_aarch64.dmg`

## Build song song Mac + Windows bằng GitHub Actions

Repo đã có sẵn workflow [.github/workflows/build-desktop.yml](../.github/workflows/build-desktop.yml):

1. Đẩy code lên GitHub rồi chạy thủ công bằng nút **Run workflow** trong tab **Actions**, hoặc đẩy tag phiên bản mới (ví dụ `git tag v2.0.1 && git push origin v2.0.1`).
2. GitHub Actions tự build song song:
   - macOS Apple Silicon (`.dmg`)
   - Windows x64 (`.exe` NSIS và `.msi`)
3. Tải bộ cài từ mục **Artifacts** của workflow hoặc trang **Releases** (khi đẩy tag).

## Tự cập nhật trong ứng dụng (In-App Update)

App sử dụng `tauri-plugin-updater` đọc manifest `latest.json` từ GitHub Releases (`https://github.com/HadesDev99/muse2api/releases/latest/download/latest.json`).

Để GitHub Actions ký gói cập nhật và tạo `latest.json` tự động mỗi khi đẩy tag `v*`:
1. Thêm khóa bí mật `~/.config/muse2api/tauri-updater.key` vào GitHub Repository Secrets dưới tên `TAURI_SIGNING_PRIVATE_KEY` (và `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` nếu khóa có mật khẩu).
2. Khi phát hành bản mới, tăng `version` đồng bộ ở `version.json` và `desktop/src-tauri/tauri.conf.json`, rồi đẩy tag `vX.Y.Z`.
3. Người dùng đang mở Muse2API Desktop sẽ nhận thông báo bản mới hoặc bấm **Kiểm tra cập nhật** ở thanh menu / góc trên sidebar để tải, cài và khởi động lại ngay trong app.

## Lưu ý khi mở app chưa ký chứng chỉ (nội bộ)

- **macOS**: lần đầu mở có thể hiện cảnh báo Gatekeeper. Vào **System Settings > Privacy & Security** bấm **Open Anyway**, hoặc chạy `xattr -cr /Applications/Muse2API.app`.
- **Windows**: lần đầu chạy có thể hiện **Windows Defender SmartScreen**. Bấm **More info** rồi chọn **Run anyway**.
