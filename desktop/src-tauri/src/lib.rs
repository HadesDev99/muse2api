use serde::Serialize;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::webview::{DownloadEvent, NewWindowResponse};
use tauri::{
    AppHandle, Emitter, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_clipboard_manager::ClipboardExt;
use tauri_plugin_opener::OpenerExt;
use tauri_plugin_updater::UpdaterExt;

const DEFAULT_API_PORT: u16 = 18610;
const DEFAULT_RUST_WORKER_PORT: u16 = 18619;
const STARTUP_TIMEOUT_SECS: u64 = 40;
const PROGRESS_EMIT_INTERVAL: Duration = Duration::from_millis(100);

fn should_emit_download_progress(
    last_emit: Option<Instant>,
    now: Instant,
    downloaded: u64,
    total: Option<u64>,
) -> bool {
    if total.is_some_and(|t| t > 0 && downloaded >= t) {
        return true;
    }
    match last_emit {
        None => true,
        Some(prev) => now.saturating_duration_since(prev) >= PROGRESS_EMIT_INTERVAL,
    }
}

fn is_external_openable_scheme(scheme: &str) -> bool {
    matches!(scheme, "http" | "https" | "mailto" | "tel")
}

#[derive(Clone, Serialize)]
struct BootStatus {
    phase: String,
    message: String,
    port: u16,
    error: Option<String>,
}

#[derive(Clone, Serialize)]
struct DesktopUpdateInfo {
    available: bool,
    current_version: String,
    version: Option<String>,
    body: Option<String>,
    date: Option<String>,
}

#[derive(Clone, Serialize)]
struct DesktopUpdateProgress {
    phase: String,
    downloaded: u64,
    total: Option<u64>,
}

struct BackendProcess {
    child: Child,
    // Keep stdin open so the Python watchdog exits cleanly if the desktop app crashes or exits.
    stdin: Option<ChildStdin>,
}

struct AppState {
    data_dir: PathBuf,
    log_path: PathBuf,
    port: Mutex<u16>,
    api_key: Mutex<String>,
    status: Mutex<BootStatus>,
    process: Mutex<Option<BackendProcess>>,
    status_item: Mutex<Option<MenuItem<tauri::Wry>>>,
    boot_gen: AtomicU64,
    boot_lock: Mutex<()>,
    updating: AtomicBool,
}

struct ResetBool<'a>(&'a AtomicBool);

impl Drop for ResetBool<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

impl AppState {
    fn set_status(&self, app: &AppHandle, phase: &str, message: &str, port: u16, error: Option<String>) {
        let next = BootStatus {
            phase: phase.to_string(),
            message: message.to_string(),
            port,
            error,
        };
        if let Ok(mut guard) = self.status.lock() {
            *guard = next.clone();
        }
        if let Ok(guard) = self.status_item.lock() {
            if let Some(item) = guard.as_ref() {
                let label = match phase {
                    "ready" => format!("Trạng thái: Đang chạy (127.0.0.1:{port})"),
                    "error" => "Trạng thái: Lỗi khởi động".to_string(),
                    _ => "Trạng thái: Đang khởi động...".to_string(),
                };
                let _ = item.set_text(label);
            }
        }
        let _ = app.emit("backend-status", next);
    }

    fn current_port(&self) -> u16 {
        self.port.lock().map(|g| *g).unwrap_or(DEFAULT_API_PORT)
    }

    fn current_api_key(&self) -> String {
        read_dotenv_value(&self.data_dir.join(".env"), "MUSE2API_KEY")
            .filter(|v| !v.is_empty())
            .or_else(|| self.api_key.lock().ok().map(|g| g.clone()))
            .unwrap_or_default()
    }
}

fn exe_name(base: &str) -> String {
    if cfg!(windows) {
        format!("{base}.exe")
    } else {
        base.to_string()
    }
}

fn generate_api_key() -> String {
    let mut bytes = [0u8; 24];
    let _ = getrandom::getrandom(&mut bytes);
    let mut out = String::with_capacity(4 + bytes.len() * 2);
    out.push_str("m2a_");
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    out
}

fn read_dotenv_value(path: &Path, key: &str) -> Option<String> {
    let content = fs::read_to_string(path).ok()?;
    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        if let Some((k, v)) = trimmed.split_once('=') {
            if k.trim() == key {
                let cleaned = v.trim().trim_matches('"').trim_matches('\'');
                return Some(cleaned.to_string());
            }
        }
    }
    None
}

fn write_dotenv_value(path: &Path, key: &str, value: &str) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Không tạo được thư mục dữ liệu: {e}"))?;
    }
    let existing = fs::read_to_string(path).unwrap_or_default();
    let mut lines: Vec<String> = existing.lines().map(|l| l.to_string()).collect();
    let mut replaced = false;
    for line in &mut lines {
        if let Some((k, _)) = line.trim().split_once('=') {
            if k.trim() == key {
                *line = format!("{key}={value}");
                replaced = true;
            }
        }
    }
    if !replaced {
        lines.push(format!("{key}={value}"));
    }
    let body = format!("{}\n", lines.join("\n").trim());
    let tmp = path.with_extension("env.tmp");
    fs::write(&tmp, body).map_err(|e| format!("Không ghi được file .env: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, path).map_err(|e| format!("Không cập nhật được file .env: {e}"))?;
    Ok(())
}

fn ensure_api_key(data_dir: &Path) -> Result<String, String> {
    let env_path = data_dir.join(".env");
    if let Some(existing) = read_dotenv_value(&env_path, "MUSE2API_KEY") {
        if !existing.is_empty() {
            return Ok(existing);
        }
    }
    let fresh = generate_api_key();
    write_dotenv_value(&env_path, "MUSE2API_KEY", &fresh)?;
    Ok(fresh)
}

fn is_port_free(port: u16) -> bool {
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    // Active connect probe catches legacy Windows SO_REUSEADDR listeners where bind alone succeeds.
    if TcpStream::connect_timeout(&addr, Duration::from_millis(50)).is_ok() {
        return false;
    }
    TcpListener::bind(addr).is_ok()
}

fn pick_available_port(preferred: u16, span: u16) -> u16 {
    for candidate in preferred..=preferred.saturating_add(span) {
        if is_port_free(candidate) {
            return candidate;
        }
    }
    TcpListener::bind(("127.0.0.1", 0))
        .and_then(|l| l.local_addr())
        .map(|addr| addr.port())
        .unwrap_or(preferred)
}

fn resolve_server_binary(app: &AppHandle) -> Option<PathBuf> {
    let name = exe_name("muse2api-server");
    let mut candidates = Vec::new();
    if let Ok(res_dir) = app.path().resource_dir() {
        candidates.push(res_dir.join("server").join(&name));
        candidates.push(res_dir.join("resources").join("server").join(&name));
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("server").join(&name));
            candidates.push(dir.join(&name));
        }
    }
    // Development fallback when running cargo tauri dev from desktop/src-tauri
    let dev_path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("resources")
        .join("server")
        .join(&name);
    candidates.push(dev_path);

    candidates.into_iter().find(|p| p.is_file())
}

fn resolve_sidecar_binary(app: &AppHandle, base_name: &str) -> Option<PathBuf> {
    let name = exe_name(base_name);
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join(&name));
        }
    }
    if let Ok(res_dir) = app.path().resource_dir() {
        candidates.push(res_dir.join(&name));
        candidates.push(res_dir.join("binaries").join(&name));
    }
    candidates.into_iter().find(|p| p.is_file())
}

fn http_readyz_ok(port: u16) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect_timeout(
        &addr.parse().unwrap(),
        Duration::from_millis(350),
    ) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let req = format!("GET /readyz HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 256];
    let Ok(n) = stream.read(&mut buf) else {
        return false;
    };
    if n == 0 {
        return false;
    }
    let head = String::from_utf8_lossy(&buf[..n]);
    head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
}

fn http_upgrade_busy_reason(port: u16, api_key: &str) -> Option<String> {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect_timeout(
        &addr.parse().unwrap(),
        Duration::from_millis(500),
    ) else {
        // Backend is not reachable (stopped or failed boot), allow update to proceed.
        return None;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1200)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let auth_line = if api_key.is_empty() {
        String::new()
    } else {
        format!("Authorization: Bearer {api_key}\r\n")
    };
    let req = format!(
        "GET /admin/update/preflight HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{auth_line}Connection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return None;
    }
    let mut raw = Vec::new();
    let _ = stream.read_to_end(&mut raw);
    let text = String::from_utf8_lossy(&raw);
    let Some((head, body)) = text.split_once("\r\n\r\n") else {
        return None;
    };
    if !(head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")) {
        return None;
    }
    let Ok(val) = serde_json::from_str::<serde_json::Value>(body.trim()) else {
        return None;
    };
    if val.get("can_upgrade").and_then(|v| v.as_bool()) == Some(false) {
        let reason = val
            .get("busy_reason")
            .and_then(|v| v.as_str())
            .unwrap_or("Tasks are still running, wait before updating");
        return Some(reason.to_string());
    }
    None
}

fn read_log_tail(path: &Path, max_lines: usize) -> String {
    let Ok(text) = fs::read_to_string(path) else {
        return String::new();
    };
    let lines: Vec<&str> = text.lines().collect();
    let start = lines.len().saturating_sub(max_lines);
    lines[start..].join("\n")
}

fn stop_backend(state: &AppState) {
    let proc_opt = state.process.lock().ok().and_then(|mut g| g.take());
    let Some(mut bp) = proc_opt else {
        return;
    };
    // Closing stdin triggers uvicorn's graceful shutdown via backend_entry.py.
    drop(bp.stdin.take());
    let deadline = Instant::now() + Duration::from_secs(6);
    while Instant::now() < deadline {
        match bp.child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) => thread::sleep(Duration::from_millis(100)),
            Err(_) => break,
        }
    }
    let _ = bp.child.kill();
    let _ = bp.child.wait();
}

fn build_auto_auth_script(api_key: &str) -> String {
    let key_json = serde_json::to_string(api_key).unwrap_or_else(|_| "\"\"".to_string());
    format!(
        r#"(function(){{
  try {{
    var host = window.location && window.location.hostname;
    if (host === '127.0.0.1' || host === 'localhost') {{
      if (!sessionStorage.getItem('__m2a_desktop_seeded') && !localStorage.getItem('muse2api_key')) {{
        localStorage.setItem('muse2api_key', {key_json});
        sessionStorage.setItem('__m2a_desktop_seeded', '1');
      }}
    }}
  }} catch (_) {{}}
}})();"#
    )
}

fn start_backend_async(app: AppHandle, state: Arc<AppState>) {
    let gen = state.boot_gen.fetch_add(1, Ordering::SeqCst) + 1;
    thread::spawn(move || {
        let is_stale = || state.boot_gen.load(Ordering::SeqCst) != gen;
        let port = {
            let _boot_guard = state.boot_lock.lock().ok();
            if is_stale() {
                return;
            }
            stop_backend(&state);
            if is_stale() {
                return;
            }

            if let Err(err) = fs::create_dir_all(&state.data_dir) {
                state.set_status(
                    &app,
                    "error",
                    "Không tạo được thư mục lưu trữ",
                    DEFAULT_API_PORT,
                    Some(err.to_string()),
                );
                return;
            }
            let logs_dir = state.data_dir.join("logs");
            let _ = fs::create_dir_all(&logs_dir);

            let api_key = match ensure_api_key(&state.data_dir) {
                Ok(k) => k,
                Err(err) => {
                    state.set_status(&app, "error", "Không khởi tạo được API Key", DEFAULT_API_PORT, Some(err));
                    return;
                }
            };
            if let Ok(mut g) = state.api_key.lock() {
                *g = api_key.clone();
            }

            let env_path = state.data_dir.join(".env");
            let preferred_port = read_dotenv_value(&env_path, "MUSE2API_PORT")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(DEFAULT_API_PORT);
            let port = pick_available_port(preferred_port, 30);
            if let Ok(mut g) = state.port.lock() {
                *g = port;
            }

            let preferred_rust_port = read_dotenv_value(&env_path, "MUSE2API_RUST_WORKER_PORT")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(DEFAULT_RUST_WORKER_PORT);
            let rust_port = pick_available_port(preferred_rust_port, 30);

            state.set_status(
                &app,
                "starting",
                &format!("Đang khởi động máy chủ cục bộ trên cổng {port}..."),
                port,
                None,
            );

            let Some(server_bin) = resolve_server_binary(&app) else {
                state.set_status(
                    &app,
                    "error",
                    "Thiếu tệp thực thi máy chủ (muse2api-server)",
                    port,
                    Some(
                        "Không tìm thấy gói muse2api-server bên trong ứng dụng. Hãy build lại bằng python3 desktop/build_sidecars.py."
                            .to_string(),
                    ),
                );
                return;
            };

            let log_file = OpenOptions::new()
                .create(true)
                .write(true)
                .truncate(true)
                .open(&state.log_path);
            let (stdout_cfg, stderr_cfg) = match log_file {
                Ok(f) => {
                    let err_f = f.try_clone().unwrap_or_else(|_| {
                        File::create(&state.log_path).expect("fallback log file")
                    });
                    (Stdio::from(f), Stdio::from(err_f))
                }
                Err(_) => (Stdio::null(), Stdio::null()),
            };

            let mut cmd = Command::new(&server_bin);
            cmd.current_dir(&state.data_dir)
                .stdin(Stdio::piped())
                .stdout(stdout_cfg)
                .stderr(stderr_cfg)
                .env_remove("MUSE2API_DB_PATH")
                .env_remove("MUSE2API_RUST_WORKER_URL")
                .env_remove("MUSE2API_RUST_WORKER_BIN")
                .env_remove("MUSE2API_WIREMUX_BIN")
                .env_remove("MUSE2API_WIREPROXY_BIN")
                .env("MUSE2API_HOME", &state.data_dir)
                .env("MUSE2API_PROFILE_ROOT", state.data_dir.join("profiles"))
                .env("MUSE2API_HOST", "127.0.0.1")
                .env("MUSE2API_PORT", port.to_string())
                .env("MUSE2API_RUST_WORKER_PORT", rust_port.to_string())
                .env("MUSE2API_KEY", &api_key)
                .env("MUSE2API_MANAGED_DEPLOYMENT", "1")
                .env("MUSE2API_WATCH_STDIN", "1")
                .env("PYTHONUNBUFFERED", "1");

            if read_dotenv_value(&env_path, "MUSE2API_CONCURRENCY").is_none() {
                cmd.env("MUSE2API_CONCURRENCY", "1000");
            }
            if read_dotenv_value(&env_path, "MUSE2API_MAX_TASKS").is_none() {
                cmd.env("MUSE2API_MAX_TASKS", "2000");
            }
            if let Some(rust_bin) = resolve_sidecar_binary(&app, "muse-noise-worker") {
                cmd.env("MUSE2API_RUST_WORKER_BIN", rust_bin);
            }
            if let Some(wg_bin) = resolve_sidecar_binary(&app, "wiremux") {
                cmd.env("MUSE2API_WIREMUX_BIN", wg_bin);
            }

            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                const CREATE_NO_WINDOW: u32 = 0x08000000;
                cmd.creation_flags(CREATE_NO_WINDOW);
            }

            let mut child = match cmd.spawn() {
                Ok(c) => c,
                Err(err) => {
                    state.set_status(
                        &app,
                        "error",
                        "Không chạy được máy chủ Muse2API",
                        port,
                        Some(format!("Lỗi chạy {}: {err}", server_bin.display())),
                    );
                    return;
                }
            };

            let stdin = child.stdin.take();
            if let Ok(mut guard) = state.process.lock() {
                *guard = Some(BackendProcess { child, stdin });
            }
            port
        };

        let deadline = Instant::now() + Duration::from_secs(STARTUP_TIMEOUT_SECS);
        while Instant::now() < deadline {
            if is_stale() {
                return;
            }
            if http_readyz_ok(port) {
                if is_stale() {
                    return;
                }
                state.set_status(&app, "ready", "Dịch vụ đã sẵn sàng", port, None);
                if let Some(win) = app.get_webview_window("main") {
                    let target = format!("http://127.0.0.1:{port}/admin");
                    if let Ok(parsed) = Url::parse(&target) {
                        let _ = win.navigate(parsed);
                    }
                    let _ = win.set_title(&format!("Muse2API (127.0.0.1:{port})"));
                }
                return;
            }

            let exited = state
                .process
                .lock()
                .ok()
                .and_then(|mut g| g.as_mut().and_then(|bp| bp.child.try_wait().ok().flatten()));
            if let Some(exit_status) = exited {
                if is_stale() {
                    return;
                }
                let tail = read_log_tail(&state.log_path, 25);
                let detail = if tail.is_empty() {
                    format!("Tiến trình thoát sớm với mã {exit_status}")
                } else {
                    format!("Tiến trình thoát sớm với mã {exit_status}\n\n{tail}")
                };
                state.set_status(&app, "error", "Máy chủ dừng đột ngột khi khởi động", port, Some(detail));
                return;
            }
            thread::sleep(Duration::from_millis(200));
        }

        if is_stale() {
            return;
        }
        let tail = read_log_tail(&state.log_path, 25);
        let detail = if tail.is_empty() {
            format!("Hết thời gian chờ ({STARTUP_TIMEOUT_SECS}s) tại http://127.0.0.1:{port}/readyz")
        } else {
            format!("Hết thời gian chờ ({STARTUP_TIMEOUT_SECS}s)\n\n{tail}")
        };
        state.set_status(&app, "error", "Khởi động quá thời gian cho phép", port, Some(detail));
    });
}

fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

const MAX_DESKTOP_DOWNLOAD_BYTES: usize = 50 * 1024 * 1024;

fn unique_download_path(dir: &Path, filename: &str) -> PathBuf {
    let tail = filename
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("")
        .trim();
    let clean_name = Path::new(tail)
        .file_name()
        .and_then(|n| n.to_str())
        .filter(|s| !s.is_empty() && *s != "." && *s != "..")
        .unwrap_or("muse2api-download");
    let candidate = dir.join(clean_name);
    if !candidate.exists() {
        return candidate;
    }
    let stem = Path::new(clean_name)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("muse2api-download");
    let ext = Path::new(clean_name).extension().and_then(|s| s.to_str());
    for idx in 1..1000 {
        let next_name = match ext {
            Some(e) => format!("{stem}-{idx}.{e}"),
            None => format!("{stem}-{idx}"),
        };
        let next = dir.join(next_name);
        if !next.exists() {
            return next;
        }
    }
    candidate
}

fn write_download_bytes(dir: &Path, filename: &str, data: &[u8]) -> Result<PathBuf, String> {
    if data.is_empty() {
        return Err("Download payload is empty".to_string());
    }
    if data.len() > MAX_DESKTOP_DOWNLOAD_BYTES {
        return Err("Download exceeds 50 MB size limit".to_string());
    }
    fs::create_dir_all(dir).map_err(|e| format!("Failed to prepare downloads folder: {e}"))?;
    let target = unique_download_path(dir, filename);
    let mut rnd = [0u8; 8];
    let _ = getrandom::getrandom(&mut rnd);
    let suffix: String = rnd.iter().map(|b| format!("{b:02x}")).collect();
    let tmp = dir.join(format!(".muse2api-dl-{suffix}.tmp"));
    let write_res = (|| -> std::io::Result<()> {
        let mut f = fs::File::create(&tmp)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = f.set_permissions(fs::Permissions::from_mode(0o600));
        }
        f.write_all(data)?;
        f.sync_all()?;
        fs::rename(&tmp, &target)?;
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp);
        return Err(format!("Failed to write file: {err}"));
    }
    Ok(target)
}

#[tauri::command]
fn desktop_save_download(
    app: AppHandle,
    filename: String,
    data: Vec<u8>,
) -> Result<String, String> {
    let dl_dir = app
        .path()
        .download_dir()
        .map_err(|e| format!("Could not resolve Downloads directory: {e}"))?;
    let saved = write_download_bytes(&dl_dir, &filename, &data)?;
    Ok(saved.to_string_lossy().to_string())
}

#[tauri::command]
fn get_boot_status(state: tauri::State<'_, Arc<AppState>>) -> BootStatus {
    state
        .status
        .lock()
        .map(|g| g.clone())
        .unwrap_or_else(|_| BootStatus {
            phase: "starting".to_string(),
            message: "Đang khởi động...".to_string(),
            port: DEFAULT_API_PORT,
            error: None,
        })
}

#[tauri::command]
fn restart_backend(app: AppHandle, state: tauri::State<'_, Arc<AppState>>) {
    start_backend_async(app, state.inner().clone());
}

#[tauri::command]
fn open_data_dir(app: AppHandle, state: tauri::State<'_, Arc<AppState>>) -> Result<(), String> {
    let _ = fs::create_dir_all(&state.data_dir);
    app.opener()
        .open_path(state.data_dir.to_string_lossy().as_ref(), None::<&str>)
        .map_err(|e| e.to_string())
}

fn redact_sensitive_text(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for line in raw.lines() {
        let mut s = line.to_string();
        for prefix in [
            "MUSE2API_KEY=",
            "MUSE2API_ADMIN_PASSWORD=",
            "GITHUB_TOKEN=",
            "PrivateKey =",
            "PrivateKey=",
            "Authorization: Bearer ",
            "x-api-key: ",
        ] {
            if let Some(idx) = s.find(prefix) {
                let mut end = idx + prefix.len();
                while end < s.len() && s.as_bytes()[end].is_ascii_whitespace() {
                    end += 1;
                }
                let tail = &s[end..];
                let stop = tail
                    .find(|c: char| c.is_whitespace() || c == ';' || c == '"' || c == '\'')
                    .unwrap_or(tail.len());
                s.replace_range(end..end + stop, "[REDACTED]");
            }
        }
        for key in ["hatch_sess=", "hatch_vml=", "m2a_"] {
            let mut search_from = 0usize;
            while let Some(rel) = s[search_from..].find(key) {
                let idx = search_from + rel;
                let end = idx + key.len();
                let tail = &s[end..];
                let stop = tail
                    .find(|c: char| c.is_whitespace() || c == ';' || c == '"' || c == '\'' || c == ',')
                    .unwrap_or(tail.len());
                s.replace_range(end..end + stop, "[REDACTED]");
                search_from = end + "[REDACTED]".len();
            }
        }
        // Mask proxy credentials like http://user:pass@host or socks5://user:pass@host
        for scheme in ["http://", "https://", "socks5://", "socks5h://"] {
            let mut search_from = 0usize;
            while let Some(rel) = s[search_from..].find(scheme) {
                let start = search_from + rel + scheme.len();
                let tail = &s[start..];
                let end_url = tail
                    .find(|c: char| c.is_whitespace() || c == '"' || c == '\'' || c == ')')
                    .unwrap_or(tail.len());
                let authority = &tail[..end_url];
                let host_part = authority.split('/').next().unwrap_or(authority);
                if let Some(at_pos) = host_part.find('@') {
                    if host_part[..at_pos].contains(':') {
                        s.replace_range(start..start + at_pos, "[REDACTED]");
                        search_from = start + "[REDACTED]".len();
                        continue;
                    }
                }
                search_from = start;
            }
        }
        out.push_str(&s);
        out.push('\n');
    }
    out
}

#[tauri::command]
fn copy_diagnostic_report(app: AppHandle, state: tauri::State<'_, Arc<AppState>>) -> Result<String, String> {
    let status = state
        .status
        .lock()
        .map(|g| g.clone())
        .unwrap_or_else(|_| BootStatus {
            phase: "unknown".to_string(),
            message: String::new(),
            port: DEFAULT_API_PORT,
            error: None,
        });
    let log_tail = fs::read_to_string(&state.log_path)
        .map(|txt| {
            let lines: Vec<&str> = txt.lines().collect();
            let start = lines.len().saturating_sub(60);
            lines[start..].join("\n")
        })
        .unwrap_or_else(|_| "(desktop.log not found)".to_string());

    let raw = format!(
        "Muse2API Desktop Diagnostic Report\nVersion: {}\nOS: {} ({})\nPort: {}\nPhase: {}\nMessage: {}\nError: {}\n\nRecent desktop.log (last 60 lines):\n{}",
        app.package_info().version,
        std::env::consts::OS,
        std::env::consts::ARCH,
        status.port,
        status.phase,
        status.message,
        status.error.as_deref().unwrap_or("(none)"),
        log_tail,
    );
    let safe = redact_sensitive_text(&raw);
    let _ = app.clipboard().write_text(safe.clone());
    Ok(safe)
}

#[tauri::command]
async fn desktop_check_update(app: AppHandle) -> Result<DesktopUpdateInfo, String> {
    let current_version = app.package_info().version.to_string();
    let updater = app
        .updater()
        .map_err(|e| format!("Updater unavailable: {e}"))?;
    match updater.check().await {
        Ok(Some(update)) => Ok(DesktopUpdateInfo {
            available: true,
            current_version,
            version: Some(update.version),
            body: update.body,
            date: update.date.map(|d| d.to_string()),
        }),
        Ok(None) => Ok(DesktopUpdateInfo {
            available: false,
            current_version,
            version: None,
            body: None,
            date: None,
        }),
        Err(e) => Err(format!("Check update failed: {e}")),
    }
}

#[tauri::command]
async fn desktop_install_update(
    app: AppHandle,
    state: tauri::State<'_, Arc<AppState>>,
) -> Result<(), String> {
    if state
        .updating
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return Err("Update already in progress".to_string());
    }
    let _update_guard = ResetBool(&state.updating);

    let pre_port = state.current_port();
    let pre_key = state.current_api_key();
    if let Ok(Some(reason)) =
        tauri::async_runtime::spawn_blocking(move || http_upgrade_busy_reason(pre_port, &pre_key))
            .await
    {
        return Err(reason);
    }

    let _ = app.emit(
        "desktop-update-progress",
        DesktopUpdateProgress {
            phase: "downloading".to_string(),
            downloaded: 0,
            total: None,
        },
    );

    let updater = app
        .updater()
        .map_err(|e| format!("Updater unavailable: {e}"))?;
    let Some(update) = updater
        .check()
        .await
        .map_err(|e| format!("Check update failed: {e}"))?
    else {
        return Err("No update available".to_string());
    };

    // Throttle progress IPC events to avoid flooding WKWebView/WebView2 on every chunk.
    let progress_state = Arc::new(Mutex::new((0u64, None::<u64>, None::<Instant>)));
    let progress_cb_state = progress_state.clone();
    let progress_finish_state = progress_state.clone();
    let progress_app = app.clone();
    let finish_app = app.clone();

    // Download and verify Ed25519 signature while the local backend stays running.
    let bytes = update
        .download(
            move |chunk_len, content_len| {
                let now = Instant::now();
                let emit_snapshot = progress_cb_state.lock().ok().and_then(|mut guard| {
                    guard.0 = guard.0.saturating_add(chunk_len as u64);
                    if content_len.is_some() {
                        guard.1 = content_len;
                    }
                    let total_dl = guard.0;
                    let total_len = guard.1;
                    if should_emit_download_progress(guard.2, now, total_dl, total_len) {
                        guard.2 = Some(now);
                        Some((total_dl, total_len))
                    } else {
                        None
                    }
                });
                if let Some((total_dl, total_len)) = emit_snapshot {
                    let _ = progress_app.emit(
                        "desktop-update-progress",
                        DesktopUpdateProgress {
                            phase: "downloading".to_string(),
                            downloaded: total_dl,
                            total: total_len,
                        },
                    );
                }
            },
            move || {
                if let Ok(guard) = progress_finish_state.lock() {
                    let _ = finish_app.emit(
                        "desktop-update-progress",
                        DesktopUpdateProgress {
                            phase: "downloading".to_string(),
                            downloaded: guard.0,
                            total: guard.1,
                        },
                    );
                }
            },
        )
        .await
        .map_err(|e| format!("Download update failed: {e}"))?;

    let (final_downloaded, final_total) = progress_state
        .lock()
        .map(|g| (g.0, g.1))
        .unwrap_or((bytes.len() as u64, Some(bytes.len() as u64)));

    let _ = app.emit(
        "desktop-update-progress",
        DesktopUpdateProgress {
            phase: "installing".to_string(),
            downloaded: final_downloaded,
            total: final_total,
        },
    );

    // Stop child sidecars and unpack the update off Tokio async workers.
    let install_state = state.inner().clone();
    let install_result: Result<(), String> = match tauri::async_runtime::spawn_blocking(move || {
        let port = install_state.current_port();
        let api_key = install_state.current_api_key();
        if let Some(reason) = http_upgrade_busy_reason(port, &api_key) {
            return Err(reason);
        }
        stop_backend(&install_state);
        update
            .install(&bytes)
            .map_err(|e| format!("Install update failed: {e}"))
    })
    .await
    {
        Ok(res) => res,
        Err(e) => Err(format!("Install task failed: {e}")),
    };

    if let Err(err) = install_result {
        if state.process.lock().map(|g| g.is_none()).unwrap_or(true) {
            start_backend_async(app.clone(), state.inner().clone());
        }
        return Err(err);
    }

    app.restart();
}

pub fn run() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .invoke_handler(tauri::generate_handler![
            get_boot_status,
            restart_backend,
            open_data_dir,
            copy_diagnostic_report,
            desktop_save_download,
            desktop_check_update,
            desktop_install_update
        ])
        .setup(|app| {
            let app_handle = app.handle().clone();
            let data_dir = app
                .path()
                .app_data_dir()
                .unwrap_or_else(|_| PathBuf::from("muse2api-data"));
            let _ = fs::create_dir_all(&data_dir);
            let log_path = data_dir.join("logs").join("desktop.log");

            let startup_key = ensure_api_key(&data_dir).unwrap_or_default();
            let env_path = data_dir.join(".env");
            let preferred_port = read_dotenv_value(&env_path, "MUSE2API_PORT")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(DEFAULT_API_PORT);
            let initial_port = pick_available_port(preferred_port, 30);

            let state = Arc::new(AppState {
                data_dir: data_dir.clone(),
                log_path,
                port: Mutex::new(initial_port),
                api_key: Mutex::new(startup_key.clone()),
                status: Mutex::new(BootStatus {
                    phase: "starting".to_string(),
                    message: "Đang khởi động dịch vụ Muse2API...".to_string(),
                    port: initial_port,
                    error: None,
                }),
                process: Mutex::new(None),
                status_item: Mutex::new(None),
                boot_gen: AtomicU64::new(0),
                boot_lock: Mutex::new(()),
                updating: AtomicBool::new(false),
            });
            app.manage(state.clone());

            // Build tray menu
            let item_open = MenuItem::with_id(app, "open", "Mở cửa sổ Muse2API", true, None::<&str>)?;
            let item_browser = MenuItem::with_id(app, "browser", "Mở trong trình duyệt", true, None::<&str>)?;
            let item_copy_key = MenuItem::with_id(app, "copy_key", "Sao chép API Key", true, None::<&str>)?;
            let item_copy_url = MenuItem::with_id(app, "copy_url", "Sao chép địa chỉ API", true, None::<&str>)?;
            let item_data_dir = MenuItem::with_id(app, "data_dir", "Mở thư mục dữ liệu", true, None::<&str>)?;
            let item_status = MenuItem::with_id(app, "status", "Trạng thái: Đang khởi động...", false, None::<&str>)?;
            let item_update = MenuItem::with_id(app, "check_update", "Kiểm tra cập nhật", true, None::<&str>)?;
            let item_restart = MenuItem::with_id(app, "restart", "Khởi động lại dịch vụ", true, None::<&str>)?;
            let item_quit = MenuItem::with_id(app, "quit", "Thoát hoàn toàn", true, None::<&str>)?;

            if let Ok(mut g) = state.status_item.lock() {
                *g = Some(item_status.clone());
            }

            let sep1 = PredefinedMenuItem::separator(app)?;
            let sep2 = PredefinedMenuItem::separator(app)?;
            let tray_menu = Menu::with_items(
                app,
                &[
                    &item_open,
                    &item_browser,
                    &sep1,
                    &item_copy_key,
                    &item_copy_url,
                    &item_data_dir,
                    &sep2,
                    &item_status,
                    &item_update,
                    &item_restart,
                    &item_quit,
                ],
            )?;

            let tray_state = state.clone();
            let mut tray_builder = TrayIconBuilder::with_id("main-tray")
                .menu(&tray_menu)
                .tooltip("Muse2API")
                .show_menu_on_left_click(cfg!(target_os = "macos"))
                .on_menu_event(move |app, event| match event.id.as_ref() {
                    "open" => show_main_window(app),
                    "browser" => {
                        let port = tray_state.current_port();
                        let url = format!("http://127.0.0.1:{port}/admin");
                        let _ = app.opener().open_url(url, None::<&str>);
                    }
                    "copy_key" => {
                        let key = tray_state.current_api_key();
                        if !key.is_empty() {
                            let _ = app.clipboard().write_text(key);
                        }
                    }
                    "copy_url" => {
                        let port = tray_state.current_port();
                        let _ = app
                            .clipboard()
                            .write_text(format!("http://127.0.0.1:{port}/v1"));
                    }
                    "data_dir" => {
                        let _ = fs::create_dir_all(&tray_state.data_dir);
                        let _ = app.opener().open_path(
                            tray_state.data_dir.to_string_lossy().as_ref(),
                            None::<&str>,
                        );
                    }
                    "check_update" => {
                        show_main_window(app);
                        let _ = app.emit("open-update-dialog", ());
                    }
                    "restart" => {
                        if let Some(win) = app.get_webview_window("main") {
                            let splash = if cfg!(windows) {
                                "http://tauri.localhost/index.html"
                            } else {
                                "tauri://localhost/index.html"
                            };
                            if let Ok(parsed) = Url::parse(splash) {
                                let _ = win.navigate(parsed);
                            }
                        }
                        start_backend_async(app.clone(), tray_state.clone());
                    }
                    "quit" => {
                        stop_backend(&tray_state);
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        if !cfg!(target_os = "macos") {
                            show_main_window(tray.app_handle());
                        }
                    }
                });

            if let Some(icon) = app.default_window_icon().cloned() {
                tray_builder = tray_builder.icon(icon);
            }
            tray_builder.build(app)?;

            // Build main window with auto-auth injection, popup handling, and download saving
            let init_js = build_auto_auth_script(&startup_key);
            let opener_handle = app_handle.clone();
            let nav_state = state.clone();
            let dl_handle = app_handle.clone();

            let main_window = WebviewWindowBuilder::new(
                app,
                "main",
                WebviewUrl::App("index.html".into()),
            )
            .title("Muse2API")
            .inner_size(1280.0, 840.0)
            .min_inner_size(960.0, 640.0)
            .center()
            .initialization_script(&init_js)
            .on_new_window(move |url, _features| {
                let port = nav_state.current_port();
                let is_local = url.scheme() == "http"
                    && matches!(url.host_str(), Some("127.0.0.1" | "localhost"))
                    && url.port() == Some(port);
                if is_local {
                    NewWindowResponse::Allow
                } else {
                    if is_external_openable_scheme(url.scheme()) {
                        let _ = opener_handle.opener().open_url(url.as_str(), None::<&str>);
                    }
                    NewWindowResponse::Deny
                }
            })
            .on_download(move |_webview, event| {
                if let DownloadEvent::Requested { url, destination } = event {
                    if let Ok(dl_dir) = dl_handle.path().download_dir() {
                        let _ = fs::create_dir_all(&dl_dir);
                        let suggested = destination
                            .file_name()
                            .and_then(|s| s.to_str())
                            .filter(|s| !s.is_empty())
                            .map(|s| s.to_string())
                            .or_else(|| {
                                url.path_segments()
                                    .and_then(|mut segs| segs.next_back())
                                    .filter(|s| !s.is_empty())
                                    .map(|s| s.to_string())
                            })
                            .unwrap_or_else(|| "muse2api-download".to_string());
                        *destination = unique_download_path(&dl_dir, &suggested);
                    }
                }
                true
            })
            .build()?;

            // Hide to tray instead of quitting when user clicks the close button
            let close_win = main_window.clone();
            main_window.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    let _ = close_win.hide();
                }
            });

            start_backend_async(app_handle, state);
            Ok(())
        });

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building Muse2API Desktop");

    app.run(|app_handle, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen {
            has_visible_windows,
            ..
        } => {
            if !has_visible_windows {
                show_main_window(app_handle);
            }
        }
        RunEvent::Exit => {
            if let Some(state) = app_handle.try_state::<Arc<AppState>>() {
                stop_backend(state.inner());
            }
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::{
        is_external_openable_scheme, is_port_free, pick_available_port, redact_sensitive_text,
        should_emit_download_progress, write_download_bytes, PROGRESS_EMIT_INTERVAL,
    };
    use std::net::TcpListener;
    use std::time::{Duration, Instant};

    #[test]
    fn redact_strips_secrets_and_preserves_plain_urls() {
        let sample = concat!(
            "MUSE2API_KEY=m2a_supersecret12345\n",
            "Cookie: hatch_sess=sess_abc; hatch_vml=vml_xyz\n",
            "PrivateKey = AABBCCDDEEFF=\n",
            "proxy=socks5://alice:pw123@203.0.113.5:1080\n",
            "safe=https://example.com:8080/users/alice@example.com\n"
        );
        let clean = redact_sensitive_text(sample);
        assert!(!clean.contains("supersecret12345"));
        assert!(!clean.contains("sess_abc"));
        assert!(!clean.contains("vml_xyz"));
        assert!(!clean.contains("AABBCCDDEEFF"));
        assert!(!clean.contains("alice:pw123"));
        assert!(clean.contains("203.0.113.5:1080"));
        assert!(clean.contains("https://example.com:8080/users/alice@example.com"));
    }

    #[test]
    fn download_progress_throttle_allows_first_interval_and_completion() {
        let start = Instant::now();
        assert!(should_emit_download_progress(None, start, 1024, Some(10_000)));
        assert!(!should_emit_download_progress(
            Some(start),
            start + Duration::from_millis(20),
            2048,
            Some(10_000),
        ));
        assert!(should_emit_download_progress(
            Some(start),
            start + PROGRESS_EMIT_INTERVAL,
            4096,
            Some(10_000),
        ));
        assert!(should_emit_download_progress(
            Some(start),
            start + Duration::from_millis(10),
            10_000,
            Some(10_000),
        ));
    }

    #[test]
    fn external_openable_scheme_filters_non_web_urls() {
        assert!(is_external_openable_scheme("https"));
        assert!(is_external_openable_scheme("http"));
        assert!(is_external_openable_scheme("mailto"));
        assert!(is_external_openable_scheme("tel"));
        assert!(!is_external_openable_scheme("about"));
        assert!(!is_external_openable_scheme("javascript"));
        assert!(!is_external_openable_scheme("file"));
    }

    #[test]
    fn pick_available_port_skips_active_listener() {
        let occupied = TcpListener::bind(("127.0.0.1", 0)).expect("bind test listener");
        let busy_port = occupied.local_addr().expect("local addr").port();
        assert!(!is_port_free(busy_port));
        let picked = pick_available_port(busy_port, 10);
        assert_ne!(picked, busy_port);
        drop(occupied);
    }

    #[test]
    fn write_download_bytes_sanitizes_and_avoids_collisions() {
        let base = std::env::temp_dir().join(format!("muse2api-dl-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let p1 = write_download_bytes(&base, "../../muse2api-backup.m2abak", b"payload-1")
            .expect("first write");
        assert_eq!(p1.parent(), Some(base.as_path()));
        assert_eq!(
            p1.file_name().and_then(|s| s.to_str()),
            Some("muse2api-backup.m2abak")
        );
        assert_eq!(std::fs::read(&p1).expect("read p1"), b"payload-1");

        let p2 = write_download_bytes(&base, "muse2api-backup.m2abak", b"payload-2")
            .expect("second write");
        assert_eq!(
            p2.file_name().and_then(|s| s.to_str()),
            Some("muse2api-backup-1.m2abak")
        );
        assert_eq!(std::fs::read(&p2).expect("read p2"), b"payload-2");

        assert!(write_download_bytes(&base, "empty.zip", b"").is_err());
        let _ = std::fs::remove_dir_all(&base);
    }
}
