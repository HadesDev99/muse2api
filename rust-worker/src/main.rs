//! High-concurrency Rust Noise worker sidecar for muse2api (1000+ concurrent tokio tasks).
//! Listens on loopback (default 127.0.0.1:18619) and executes Noise_XX_25519_AESGCM_SHA256
//! chat, image, and video sessions without Python threads or GIL contention.

mod media;
mod noise;
mod proto;

use std::collections::HashSet;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::body::Body;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use base64::Engine as _;
use bytes::Bytes;
use percent_encoding::{utf8_percent_encode, AsciiSet, CONTROLS};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tokio::sync::mpsc;
use tokio_util_stream::ReceiverStream;
use uuid::Uuid;

use crate::media::{
    builtin_prompt_re, classify_failure, extract_candidates, extract_done_text,
    is_media_status_pending, is_negative_media_reply, is_quota_exhausted, is_region_blocked,
    is_service_busy, is_streaming_quota_ready, media_refusal_text, pick_ext,
    summarize_model_error, Candidate, VIDEO_EXTS,
};
use crate::noise::{DownloadState, NoiseConn, NoiseCreds, NoisePool, ProxyConfig};
use crate::proto::ServiceEventKind;

const PATH_ENCODE_SET: &AsciiSet = &CONTROLS
    .add(b' ')
    .add(b'"')
    .add(b'#')
    .add(b'<')
    .add(b'>')
    .add(b'?')
    .add(b'`')
    .add(b'{')
    .add(b'}');

const INLINE_IMAGE_MAX: usize = 8 * 1024 * 1024;
const FS_WRITE_CHUNK: usize = 512 * 1024;
const EXECUTION_NUDGE: &str = "No media file was produced yet. Execute the built-in generation tool now and deliver the finished file directly without a text-only confirmation. If generation fails or is blocked, start your reply with [MUSE_ERR:QUOTA_7D], [MUSE_ERR:QUOTA_24H], [MUSE_ERR:QUOTA], [MUSE_ERR:REGION], [MUSE_ERR:BUSY], or [MUSE_ERR:POLICY], followed by the exact reason.";

mod tokio_util_stream {
    use std::pin::Pin;
    use std::task::{Context, Poll};
    use futures_util::Stream;
    use tokio::sync::mpsc::Receiver;

    pub struct ReceiverStream<T>(pub Receiver<T>);

    impl<T> Stream for ReceiverStream<T> {
        type Item = T;
        fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
            self.0.poll_recv(cx)
        }
    }
}

struct AppState {
    pool: NoisePool,
    active_tasks: AtomicUsize,
}

#[derive(Deserialize)]
struct RefInput {
    mime: String,
    #[serde(default)]
    data_base64: String,
    #[serde(default)]
    path: Option<String>,
    #[serde(default)]
    ext: String,
    #[serde(default)]
    filename: Option<String>,
    #[allow(dead_code)]
    #[serde(default)]
    kind: Option<String>,
}

#[derive(Deserialize)]
struct GenerateReq {
    account_id: String,
    creds: NoiseCreds,
    proxy: Option<ProxyConfig>,
    prompt: String,
    #[serde(default = "default_expect")]
    expect: String,
    #[serde(default = "default_timeout")]
    timeout: f64,
    media_dir: String,
    #[serde(default)]
    refs: Vec<RefInput>,
}

#[derive(Deserialize)]
struct ChatReq {
    account_id: String,
    creds: NoiseCreds,
    proxy: Option<ProxyConfig>,
    prompt: String,
    #[serde(default = "default_timeout")]
    timeout: f64,
    #[serde(default)]
    refs: Vec<RefInput>,
    #[serde(default)]
    session_id: Option<String>,
    #[serde(default)]
    baseline_seq: i64,
    #[serde(default)]
    media_dir: String,
}

#[derive(Deserialize)]
struct DeleteSessionReq {
    account_id: String,
    creds: NoiseCreds,
    proxy: Option<ProxyConfig>,
    session_id: String,
    #[serde(default = "default_delete_timeout")]
    timeout: f64,
}

fn default_delete_timeout() -> f64 {
    15.0
}

#[derive(Deserialize)]
struct EvictReq {
    account_id: String,
}

#[derive(Serialize)]
struct ErrorResp {
    ok: bool,
    error_kind: String,
    message: String,
}

fn default_expect() -> String {
    "image".to_string()
}

fn default_timeout() -> f64 {
    240.0
}

fn is_request_timeout_err(msg: &str) -> bool {
    msg == "timeout" || msg.starts_with("timeout waiting for ")
}

fn is_transient_proxy_connect_err(msg: &str) -> bool {
    let low = msg.to_ascii_lowercase();
    if low.contains("407") || low.contains("auth") {
        return false;
    }
    low.starts_with("proxy_err:")
        && (low.contains(" 502")
            || low.contains(" 503")
            || low.contains("timed out")
            || low.contains("closed connection")
            || low.contains("reset"))
}

async fn checkout_with_proxy_retry(
    pool: &NoisePool,
    account_id: &str,
    proxy: Option<&ProxyConfig>,
    creds: &NoiseCreds,
    allow_reuse: bool,
    deadline: Instant,
) -> Result<NoiseConn, String> {
    match pool.checkout(account_id, proxy, creds, allow_reuse).await {
        Ok(c) => Ok(c),
        Err(e) => {
            if proxy.is_some()
                && is_transient_proxy_connect_err(&e)
                && deadline.saturating_duration_since(Instant::now()) > Duration::from_secs(5)
            {
                tokio::time::sleep(Duration::from_millis(800)).await;
                pool.checkout(account_id, proxy, creds, false).await
            } else {
                Err(e)
            }
        }
    }
}

fn classify_conn_err(msg: &str, has_proxy: bool) -> (&'static str, String) {
    let low = msg.to_ascii_lowercase();
    if has_proxy
        && (low.starts_with("proxy_err:")
            || low.contains("proxy")
            || low.contains("socks")
            || low.contains("407")
            || low.contains("timed out")
            || low.contains("connection refused")
            || low.contains("reset"))
    {
        return ("proxy", msg.to_string());
    }
    ("fallback", msg.to_string())
}

async fn upload_chunked(conn: &mut NoiseConn, rel_path: &str, raw: &[u8]) -> Result<(), String> {
    if raw.is_empty() {
        let body = json!({
            "path": rel_path, "data_base64": "", "overwrite": true, "append": false, "create_parent": true
        })
        .to_string();
        let (code, _, rb) = conn.request("POST", "/fs/write", body.as_bytes(), Duration::from_secs(60)).await?;
        if code != 200 {
            return Err(format!("upload failed HTTP {code}: {}", String::from_utf8_lossy(&rb)));
        }
        return Ok(());
    }
    for (idx, chunk) in raw.chunks(FS_WRITE_CHUNK).enumerate() {
        let b64 = base64::engine::general_purpose::STANDARD.encode(chunk);
        let body = json!({
            "path": rel_path,
            "data_base64": b64,
            "overwrite": idx == 0,
            "append": idx > 0,
            "create_parent": true
        })
        .to_string();
        let (code, _, rb) = conn.request("POST", "/fs/write", body.as_bytes(), Duration::from_secs(60)).await?;
        if code != 200 {
            return Err(format!("upload failed HTTP {code}: {}", String::from_utf8_lossy(&rb)));
        }
    }
    Ok(())
}

async fn load_ref_bytes(r: &RefInput, idx: usize) -> Result<Vec<u8>, String> {
    if let Some(p) = r.path.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        return tokio::fs::read(p)
            .await
            .map_err(|e| format!("failed to read ref {} from disk: {e}", idx + 1));
    }
    base64::engine::general_purpose::STANDARD
        .decode(r.data_base64.trim())
        .map_err(|e| format!("invalid base64 ref {}: {e}", idx + 1))
}

async fn prepare_items(
    conn: &mut NoiseConn,
    prompt: &str,
    refs: &[RefInput],
) -> Result<(Vec<Value>, HashSet<String>, Vec<String>), String> {
    let mut items = Vec::with_capacity(refs.len() + 1);
    let mut hashes = HashSet::new();
    let mut uploaded = Vec::new();
    for (i, r) in refs.iter().enumerate() {
        let raw = load_ref_bytes(r, i).await?;
        let mut h = Sha256::new();
        h.update(&raw);
        hashes.insert(format!("{:x}", h.finalize()));
        let ext = if r.ext.is_empty() { ".bin" } else { &r.ext };
        let fname = r
            .filename
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| format!("reference_{}{}", i + 1, ext));
        if r.mime.starts_with("image/") && raw.len() <= INLINE_IMAGE_MAX {
            let b64 = if r.data_base64.trim().is_empty() {
                base64::engine::general_purpose::STANDARD.encode(&raw)
            } else {
                r.data_base64.clone()
            };
            items.push(json!({
                "type": "image",
                "mime_type": r.mime,
                "data_base64": b64,
                "filename": fname,
            }));
        } else {
            let rel = format!("user/files/ref_{}_{}{}", &Uuid::new_v4().simple().to_string()[..12], i + 1, ext);
            upload_chunked(conn, &rel, &raw).await?;
            uploaded.push(rel.clone());
            items.push(json!({
                "type": "file_ref",
                "mime_type": r.mime,
                "path": rel,
                "filename": fname,
            }));
        }
    }
    if !prompt.is_empty() {
        items.push(json!({"type": "text", "text": prompt}));
    }
    Ok((items, hashes, uploaded))
}

/// True only when Muse's `/health` payload confirms zero in-flight turns, subagents, or tool calls.
/// Muse's newer runtime nests active subagents/tool_calls inside `runtime_work.active_count` while
/// leaving top-level `active_turn_count: 0` and `active_subagent_count: null`.
fn is_health_payload_idle(v: &Value) -> bool {
    if v.get("video_publication_in_flight").and_then(|x| x.as_bool()).unwrap_or(false) {
        return false;
    }
    if v.get("root_turn_active").and_then(|x| x.as_bool()).unwrap_or(false) {
        return false;
    }
    if let Some(rw) = v.get("runtime_work") {
        if rw.get("active_count").and_then(|x| x.as_i64()).unwrap_or(0) > 0 {
            return false;
        }
        if rw.get("active_internal").and_then(|x| x.as_i64()).unwrap_or(0) > 0 {
            return false;
        }
        if rw.get("active_user_facing").and_then(|x| x.as_i64()).unwrap_or(0) > 0 {
            return false;
        }
        if let Some(items) = rw.get("items").and_then(|x| x.as_array()) {
            if !items.is_empty() {
                return false;
            }
        }
        if let Some(ch) = rw.get("active_children") {
            for ck in ["subagent", "tool_call", "tracked_subprocess"] {
                if ch.get(ck).and_then(|x| x.as_i64()).unwrap_or(0) > 0 {
                    return false;
                }
            }
        }
    }
    for k in [
        "active_turn_count",
        "active_subagent_count",
        "active_runtime_work_count",
        "active_delivery_count",
        "active_suspend_blocking_runtime_work",
    ] {
        if v.get(k).and_then(|x| x.as_i64()).unwrap_or(0) > 0 {
            return false;
        }
    }
    v.get("active_turn_count").and_then(|x| x.as_i64()) == Some(0)
}

async fn is_daemon_idle(conn: &mut NoiseConn) -> bool {
    let Ok((200, _, body)) = conn.request("GET", "/health", &[], Duration::from_secs(8)).await else {
        return false;
    };
    let Ok(v) = serde_json::from_slice::<Value>(&body) else {
        return false;
    };
    is_health_payload_idle(&v)
}

/// Fail-safe inverse of `is_daemon_idle`: true only on HTTP 200 JSON with active background work.
async fn is_daemon_actively_working(conn: &mut NoiseConn) -> bool {
    let Ok((200, _, body)) = conn.request("GET", "/health", &[], Duration::from_secs(5)).await else {
        return false;
    };
    let Ok(v) = serde_json::from_slice::<Value>(&body) else {
        return false;
    };
    !is_health_payload_idle(&v)
}

fn download_deadline(gen_deadline: Instant, expect: &str) -> Instant {
    let now = Instant::now();
    let grace = if expect == "video" {
        Duration::from_secs(90)
    } else {
        Duration::from_secs(45)
    };
    let rem = gen_deadline.saturating_duration_since(now);
    let budget = rem.max(grace).min(Duration::from_secs(180));
    now + budget
}

fn classify_download_err(msg: &str, has_proxy: bool) -> (&'static str, String) {
    let low = msg.to_ascii_lowercase();
    if has_proxy
        && (low.contains("proxy_err:")
            || low.contains("socks")
            || low.contains(" 407")
            || low.contains("connection refused"))
    {
        return ("proxy", msg.to_string());
    }
    // Never return "fallback" after media already exists on the VM (would trigger duplicate browser generation).
    ("generation", msg.to_string())
}

async fn download_candidate(
    state: &AppState,
    conn: &mut NoiseConn,
    account_id: &str,
    creds: &NoiseCreds,
    proxy: Option<&ProxyConfig>,
    cand: &Candidate,
    expect: &str,
    upload_hashes: &HashSet<String>,
    media_dir: &Path,
    deadline: Instant,
) -> Result<Option<Value>, (&'static str, String)> {
    let tmp_name = format!(".rust_dl_{}", Uuid::new_v4().simple());
    let tmp_path = media_dir.join(&tmp_name);
    let encoded_path = utf8_percent_encode(&cand.path, PATH_ENCODE_SET).to_string();
    let dl_url = format!("/fs/raw/{encoded_path}");
    let dl_deadline = download_deadline(deadline, expect);
    let mut dl_state = DownloadState::new();

    let mut dl_res = None;
    for attempt in 0..3 {
        let rem = dl_deadline.saturating_duration_since(Instant::now());
        if rem.is_zero() {
            let _ = tokio::fs::remove_file(&tmp_path).await;
            return Err(("generation", format!("download failed: timeout downloading {dl_url}")));
        }
        if attempt > 0 {
            if attempt >= 2 {
                let pause = rem.min(Duration::from_secs(1));
                if !pause.is_zero() {
                    tokio::time::sleep(pause).await;
                }
            }
            match checkout_with_proxy_retry(&state.pool, account_id, proxy, creds, false, dl_deadline).await {
                Ok(fresh) => {
                    let old = std::mem::replace(conn, fresh);
                    old.close().await;
                }
                Err(ce) => {
                    if attempt >= 2 || Instant::now() >= dl_deadline {
                        let _ = tokio::fs::remove_file(&tmp_path).await;
                        return Err(classify_download_err(&format!("download failed: {ce}"), proxy.is_some()));
                    }
                    continue;
                }
            }
        }
        let rem = dl_deadline.saturating_duration_since(Instant::now());
        if rem.is_zero() {
            let _ = tokio::fs::remove_file(&tmp_path).await;
            return Err(("generation", format!("download failed: timeout downloading {dl_url}")));
        }
        match conn
            .download_to_file(&dl_url, &tmp_path, rem, &mut dl_state)
            .await
        {
            Ok(r) => {
                dl_res = Some(r);
                break;
            }
            Err(e) => {
                if attempt >= 2 || Instant::now() >= dl_deadline {
                    let _ = tokio::fs::remove_file(&tmp_path).await;
                    return Err(classify_download_err(&format!("download failed: {e}"), proxy.is_some()));
                }
            }
        }
    }
    let (code, hdrs, byte_len, digest) = dl_res.unwrap();
    if code != 200 || byte_len == 0 {
        let _ = tokio::fs::remove_file(&tmp_path).await;
        return Ok(None);
    }
    if upload_hashes.contains(&digest) {
        let _ = tokio::fs::remove_file(&tmp_path).await;
        return Ok(None);
    }
    let mime = if !cand.mime.is_empty() {
        cand.mime.clone()
    } else {
        hdrs.get("content-type")
            .map(|s| s.split(';').next().unwrap_or("").trim().to_string())
            .unwrap_or_default()
    };
    let ext = pick_ext(&mime, &cand.path, expect);
    let kind = if VIDEO_EXTS.contains(&ext) { "video" } else { "image" };
    if expect == "video" && kind != "video" {
        let _ = tokio::fs::remove_file(&tmp_path).await;
        return Err(("generation", format!("Expected video output, got image ({ext})")));
    }
    let filename = format!("{}{}", Uuid::new_v4().simple(), ext);
    let dst = media_dir.join(&filename);
    tokio::fs::rename(&tmp_path, &dst)
        .await
        .map_err(|e| ("generation", format!("rename media failed: {e}")))?;
    Ok(Some(json!({
        "path": dst.to_string_lossy(),
        "filename": filename,
        "size": byte_len,
        "ext": ext,
        "mime": mime,
        "kind": kind,
        "via": "rust-noise",
        "w": cand.w,
        "h": cand.h,
    })))
}

async fn post_chat_stream(
    state: &AppState,
    conn: &mut NoiseConn,
    account_id: &str,
    creds: &NoiseCreds,
    proxy: Option<&ProxyConfig>,
    items: &[Value],
    session_id: &str,
) -> Result<String, (&'static str, String)> {
    let payload = json!({ "items": items, "session_id": session_id }).to_string();
    for attempt in 0..2 {
        match conn
            .request("POST", "/chat/stream", payload.as_bytes(), Duration::from_secs(30))
            .await
        {
            Ok((code, _, body)) => {
                if !matches!(code, 200 | 201 | 202) {
                    return Err((
                        "fallback",
                        format!("Noise /chat/stream HTTP {code}: {}", String::from_utf8_lossy(&body)),
                    ));
                }
                let first_line = String::from_utf8_lossy(&body)
                    .lines()
                    .next()
                    .unwrap_or("{}")
                    .to_string();
                if let Ok(v) = serde_json::from_str::<Value>(&first_line) {
                    if let Some(sid) = v.get("session_id").and_then(|s| s.as_str()) {
                        return Ok(sid.to_string());
                    }
                }
                return Ok(session_id.to_string());
            }
            Err(e) => {
                if attempt == 0 && conn.reused {
                    match state.pool.checkout(account_id, proxy, creds, false).await {
                        Ok(fresh) => {
                            let old = std::mem::replace(conn, fresh);
                            old.close().await;
                            continue;
                        }
                        Err(ce) => return Err(classify_conn_err(&ce, proxy.is_some())),
                    }
                }
                return Err(classify_conn_err(&e, proxy.is_some()));
            }
        }
    }
    Err(("fallback", "chat/stream retries exhausted".into()))
}

async fn health(State(st): State<Arc<AppState>>) -> Json<Value> {
    Json(json!({
        "status": "ok",
        "engine": "rust-noise-tokio",
        "version": env!("CARGO_PKG_VERSION"),
        "supports_ref_path": true,
        "active_tasks": st.active_tasks.load(Ordering::Relaxed),
        "warm_noise_conns": st.pool.warm_count().await,
    }))
}

async fn evict_account(State(st): State<Arc<AppState>>, Json(req): Json<EvictReq>) -> Json<Value> {
    st.pool.evict(&req.account_id).await;
    Json(json!({"ok": true}))
}

async fn handle_generate(State(st): State<Arc<AppState>>, Json(req): Json<GenerateReq>) -> Response {
    st.active_tasks.fetch_add(1, Ordering::Relaxed);
    let _guard = ActiveGuard(st.clone());
    match run_generate(st.clone(), req).await {
        Ok(val) => (StatusCode::OK, Json(json!({"ok": true, "result": val}))).into_response(),
        Err((kind, msg)) => (
            StatusCode::OK,
            Json(ErrorResp {
                ok: false,
                error_kind: kind.to_string(),
                message: msg,
            }),
        )
            .into_response(),
    }
}

struct ActiveGuard(Arc<AppState>);
impl Drop for ActiveGuard {
    fn drop(&mut self) {
        self.0.active_tasks.fetch_sub(1, Ordering::Relaxed);
    }
}

async fn run_generate(st: Arc<AppState>, req: GenerateReq) -> Result<Value, (&'static str, String)> {
    let deadline = Instant::now() + Duration::from_secs_f64(req.timeout.max(5.0));
    let media_dir = PathBuf::from(&req.media_dir);
    tokio::fs::create_dir_all(&media_dir)
        .await
        .map_err(|e| ("generation", format!("mkdir media_dir failed: {e}")))?;

    let mut conn = checkout_with_proxy_retry(
        &st.pool,
        &req.account_id,
        req.proxy.as_ref(),
        &req.creds,
        true,
        deadline,
    )
    .await
    .map_err(|e| classify_conn_err(&e, req.proxy.is_some()))?;

    let (items, upload_hashes, uploaded_paths) = match prepare_items(&mut conn, &req.prompt, &req.refs).await {
        Ok(v) => v,
        Err(e) => {
            conn.close().await;
            return Err(("generation", e));
        }
    };

    let init_sid = Uuid::new_v4().to_string();
    let session_id = match post_chat_stream(
        &st,
        &mut conn,
        &req.account_id,
        &req.creds,
        req.proxy.as_ref(),
        &items,
        &init_sid,
    )
    .await
    {
        Ok(sid) => sid,
        Err(e) => {
            cleanup_uploads(&mut conn, &uploaded_paths).await;
            conn.close().await;
            return Err(e);
        }
    };

    let mut seen_paths: HashSet<String> = HashSet::new();
    let t_sent = Instant::now();
    let mut builtin_sent = 0u8;
    let mut nudge_sent = 0u8;
    let mut nudged_mid = String::new();
    let mut nudged_txt = String::new();
    let mut nudge_at: Option<Instant> = None;
    let mut sub_sid: Option<u64> = None;
    let mut result: Option<Result<Value, (&'static str, String)>> = None;
    let mut can_reuse = false;

    // 1. Push-first NDJSON subscription (/chat/subscribe)
    let sub_wait = deadline
        .saturating_duration_since(Instant::now())
        .min(Duration::from_secs(15));
    if let Ok(Some((sid, mut nd_buf))) = conn.open_subscribe(&session_id, sub_wait).await {
        sub_sid = Some(sid);
        let mut last_asst_txt = String::new();
        let mut last_asst_mid = String::new();
        let mut msg_texts: std::collections::HashMap<String, String> = std::collections::HashMap::new();
        let mut task_done_at: Option<Instant> = None;
        let mut pending_media_seen = false;
        let mut last_event_at = Instant::now();
        let mut last_probe_at = Instant::now();

        'push: while Instant::now() < deadline {
            while let Some(nl) = nd_buf.find('\n') {
                let line = nd_buf[..nl].trim().to_string();
                nd_buf.drain(..=nl);
                if line.is_empty() {
                    continue;
                }
                let Ok(obj) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                let evn = obj.get("event").and_then(|v| v.as_str()).unwrap_or("");
                let pl = obj.get("payload").unwrap_or(&Value::Null);

                if evn == "delta.presentation" {
                    let ev_wrap = json!({"event_name": "delta.presentation", "payload": pl});
                    for cand in extract_candidates(&[ev_wrap], &req.expect) {
                        if !seen_paths.insert(cand.path.clone()) {
                            continue;
                        }
                        if let Some(s) = sub_sid.take() {
                            conn.send_reset(s).await;
                        }
                        match download_candidate(
                            &st,
                            &mut conn,
                            &req.account_id,
                            &req.creds,
                            req.proxy.as_ref(),
                            &cand,
                            &req.expect,
                            &upload_hashes,
                            &media_dir,
                            deadline,
                        )
                        .await
                        {
                            Ok(Some(v)) => {
                                can_reuse = true;
                                result = Some(Ok(v));
                                break 'push;
                            }
                            Ok(None) => {
                                if let Ok(Some((s2, b2))) =
                                    conn.open_subscribe(&session_id, Duration::from_secs(8)).await
                                {
                                    sub_sid = Some(s2);
                                    nd_buf = b2;
                                }
                                break;
                            }
                            Err(err) => {
                                result = Some(Err(err));
                                break 'push;
                            }
                        }
                    }
                    if sub_sid.is_none() {
                        break 'push;
                    }
                } else if evn == "delta.text_append" {
                    let mid = pl.get("message_id").and_then(|v| v.as_str()).unwrap_or("");
                    if let Some(t) = pl.get("text").and_then(|v| v.as_str()) {
                        if !mid.is_empty() {
                            let acc = msg_texts.entry(mid.to_string()).or_default();
                            acc.push_str(t);
                            if is_streaming_quota_ready(acc) {
                                let cancel_body = json!({"session_id": session_id}).to_string();
                                let _ = conn.send_req("POST", "/chat/cancel", cancel_body.as_bytes()).await;
                                result = Some(Err(("quota", summarize_model_error(acc, "quota"))));
                                break 'push;
                            }
                        }
                    }
                } else if evn == "delta.message_done" {
                    let mid = pl.get("message_id").and_then(|v| v.as_str()).unwrap_or("");
                    let mut full_txt = extract_done_text(pl);
                    if full_txt.is_empty() {
                        if let Some(acc) = msg_texts.get(mid) {
                            full_txt = acc.trim().to_string();
                        }
                    }
                    if !full_txt.is_empty() {
                        last_asst_txt = full_txt.clone();
                        last_asst_mid = mid.to_string();
                        if is_media_status_pending(&full_txt) {
                            pending_media_seen = true;
                        }
                        let ev_wrap = json!({"event_name": "message.assistant", "display_text": full_txt, "payload": pl});
                        for cand in extract_candidates(&[ev_wrap], &req.expect) {
                            if !seen_paths.insert(cand.path.clone()) {
                                continue;
                            }
                            if let Some(s) = sub_sid.take() {
                                conn.send_reset(s).await;
                            }
                            match download_candidate(
                                &st,
                                &mut conn,
                                &req.account_id,
                                &req.creds,
                                req.proxy.as_ref(),
                                &cand,
                                &req.expect,
                                &upload_hashes,
                                &media_dir,
                                deadline,
                            )
                            .await
                            {
                                Ok(Some(v)) => {
                                    can_reuse = true;
                                    result = Some(Ok(v));
                                    break 'push;
                                }
                                Ok(None) => {
                                    if let Ok(Some((s2, b2))) =
                                        conn.open_subscribe(&session_id, Duration::from_secs(8)).await
                                    {
                                        sub_sid = Some(s2);
                                        nd_buf = b2;
                                    }
                                    break;
                                }
                                Err(err) => {
                                    result = Some(Err(err));
                                    break 'push;
                                }
                            }
                        }
                        if sub_sid.is_none() {
                            break 'push;
                        }
                        if is_quota_exhausted(&full_txt) {
                            result = Some(Err((
                                "quota",
                                summarize_model_error(&full_txt, "quota"),
                            )));
                            break 'push;
                        }
                        if let Some(refusal) = media_refusal_text(&full_txt, &req.expect) {
                            result = Some(Err(("refusal", summarize_model_error(&refusal, "refusal"))));
                            break 'push;
                        }
                        if req.expect == "video"
                            && builtin_sent < 2
                            && builtin_prompt_re().is_match(&full_txt)
                            && !is_quota_exhausted(&full_txt)
                            && !is_region_blocked(&full_txt)
                            && !is_service_busy(&full_txt)
                        {
                            builtin_sent += 1;
                            let reply = json!({
                                "session_id": session_id,
                                "items": [{"type": "text", "text": "Use the built-in Muse video channel for this generation only."}],
                            })
                            .to_string();
                            let _ = conn.send_req("POST", "/chat/stream", reply.as_bytes()).await;
                            task_done_at = None;
                            last_asst_txt.clear();
                        }
                    }
                } else if evn == "task.status" {
                    let st_val = pl.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    let sub_cnt = pl.get("active_subagent_count").and_then(|v| v.as_i64()).unwrap_or(0);
                    let agent_id = pl.get("agent_id").and_then(|v| v.as_str()).unwrap_or("");
                    let root_id = pl.get("root_agent_id").and_then(|v| v.as_str()).unwrap_or("");
                    // Ignore subagent completion frames when root agent is about to assemble/deliver media.
                    let is_subagent_ev = !agent_id.is_empty() && !root_id.is_empty() && agent_id != root_id;
                    if !is_subagent_ev && matches!(st_val, "completed" | "failed" | "idle") && sub_cnt == 0 {
                        task_done_at = Some(Instant::now());
                    } else if st_val == "running" {
                        task_done_at = None;
                    }
                }
            }

            if let Some(done_at) = task_done_at {
                let settle_wait = if pending_media_seen {
                    Duration::from_secs(6)
                } else {
                    Duration::from_secs(3)
                };
                if !last_asst_txt.is_empty() && done_at.elapsed() >= settle_wait {
                    if let Some(s) = sub_sid.take() {
                        conn.send_reset(s).await;
                    }
                    let hist_path = format!(
                        "/chat/history?limit=25&session_id={}",
                        utf8_percent_encode(&session_id, PATH_ENCODE_SET)
                    );
                    let mut hist_evs: Vec<Value> = Vec::new();
                    let mut idle_confirmed = false;
                    // Double-check /health and /chat/history 2s apart so background media handoffs never cut off early.
                    for check_idx in 0..2 {
                        if check_idx > 0 {
                            let rem_check = deadline.saturating_duration_since(Instant::now());
                            if rem_check <= Duration::from_secs(3) {
                                idle_confirmed = false;
                                break;
                            }
                            tokio::time::sleep(Duration::from_secs(2)).await;
                        }
                        if let Ok((200, _, hb)) = conn.request("GET", &hist_path, &[], Duration::from_secs(10)).await {
                            if let Ok(hv) = serde_json::from_slice::<Value>(&hb) {
                                if let Some(evs) = hv.pointer("/result/chat_events").and_then(|v| v.as_array()) {
                                    hist_evs = evs.clone();
                                    for cand in extract_candidates(evs, &req.expect) {
                                        if seen_paths.insert(cand.path.clone()) {
                                            match download_candidate(
                                                &st,
                                                &mut conn,
                                                &req.account_id,
                                                &req.creds,
                                                req.proxy.as_ref(),
                                                &cand,
                                                &req.expect,
                                                &upload_hashes,
                                                &media_dir,
                                                deadline,
                                            )
                                            .await
                                            {
                                                Ok(Some(v)) => {
                                                    can_reuse = true;
                                                    result = Some(Ok(v));
                                                    break 'push;
                                                }
                                                Ok(None) => {}
                                                Err(err) => {
                                                    result = Some(Err(err));
                                                    break 'push;
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        if !is_daemon_idle(&mut conn).await {
                            idle_confirmed = false;
                            break;
                        }
                        idle_confirmed = true;
                    }
                    if idle_confirmed {
                        let (err_kind, err_msg) = classify_failure(&last_asst_txt, &hist_evs, &req.expect);
                        let rem_nudge = deadline.saturating_duration_since(Instant::now());
                        if err_kind == "generation"
                            && nudge_sent == 0
                            && rem_nudge > Duration::from_secs(35)
                            && !is_negative_media_reply(&last_asst_txt)
                        {
                            nudge_sent += 1;
                            nudged_mid = last_asst_mid.clone();
                            nudged_txt = last_asst_txt.clone();
                            nudge_at = Some(Instant::now());
                            eprintln!(
                                "[rust-worker] idle without media, nudging account={} session={}",
                                req.account_id,
                                &session_id[..session_id.len().min(8)]
                            );
                            let reply = json!({
                                "session_id": session_id,
                                "items": [{"type": "text", "text": EXECUTION_NUDGE}],
                            })
                            .to_string();
                            if matches!(
                                conn
                                    .request("POST", "/chat/stream", reply.as_bytes(), Duration::from_secs(20))
                                    .await,
                                Ok((200 | 201 | 202, _, _))
                            ) {
                                break 'push;
                            }
                        }
                        result = Some(Err((err_kind, err_msg)));
                        break 'push;
                    }
                    break 'push;
                }
                if done_at.elapsed() >= Duration::from_secs(6) {
                    if let Some(s) = sub_sid.take() {
                        conn.send_reset(s).await;
                    }
                    break 'push;
                }
            }

            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                break 'push;
            }
            let slice = if task_done_at.is_some() {
                rem.min(Duration::from_secs(2))
            } else {
                rem.min(Duration::from_secs(10))
            };
            match conn.recv_frame(slice).await {
                Ok(ev) => {
                    if Some(ev.stream_id) != sub_sid {
                        continue;
                    }
                    last_event_at = Instant::now();
                    last_probe_at = last_event_at;
                    match ev.kind {
                        ServiceEventKind::BodyChunk(bc) => {
                            if !bc.data.is_empty() {
                                nd_buf.push_str(&String::from_utf8_lossy(&bc.data));
                            }
                            if bc.end_body {
                                sub_sid = None;
                                break 'push;
                            }
                        }
                        ServiceEventKind::Reset(_) => {
                            sub_sid = None;
                            break 'push;
                        }
                        _ => {}
                    }
                }
                Err(e) if e == "timeout" => {
                    if last_event_at.elapsed() >= Duration::from_secs(30) {
                        if let Some(s) = sub_sid.take() {
                            conn.send_reset(s).await;
                        }
                        break 'push;
                    }
                    if last_probe_at.elapsed() >= Duration::from_secs(12) {
                        last_probe_at = Instant::now();
                        match conn.probe_alive(rem.min(Duration::from_secs(6))).await {
                            Ok(Some(ev)) => {
                                if Some(ev.stream_id) == sub_sid {
                                    last_event_at = Instant::now();
                                    match ev.kind {
                                        ServiceEventKind::BodyChunk(bc) => {
                                            if !bc.data.is_empty() {
                                                nd_buf.push_str(&String::from_utf8_lossy(&bc.data));
                                            }
                                            if bc.end_body {
                                                sub_sid = None;
                                                break 'push;
                                            }
                                        }
                                        ServiceEventKind::Reset(_) => {
                                            sub_sid = None;
                                            break 'push;
                                        }
                                        _ => {}
                                    }
                                }
                            }
                            Ok(None) => continue,
                            Err(_) => {
                                sub_sid = None;
                                if let Ok(fresh) = st.pool.checkout(&req.account_id, req.proxy.as_ref(), &req.creds, false).await {
                                    let old = std::mem::replace(&mut conn, fresh);
                                    old.close().await;
                                }
                                break 'push;
                            }
                        }
                    }
                    continue;
                }
                Err(_) => {
                    sub_sid = None;
                    if let Ok(fresh) = st.pool.checkout(&req.account_id, req.proxy.as_ref(), &req.creds, false).await {
                        let old = std::mem::replace(&mut conn, fresh);
                        old.close().await;
                    }
                    break 'push;
                }
            }
        }
    }

    // 2. History polling fallback if subscription ended early or failed
    if result.is_none() {
        let mut last_txt = String::new();
        let mut last_msg_id = String::new();
        let mut txt_stable = 0u32;
        let mut idle_polls = 0u32;
        let mut quota_stable = 0u32;
        let mut refusal_stable = 0u32;
        let mut reconnects = 0u32;
        let mut first_poll = true;
        let hist_path = format!(
            "/chat/history?limit=25&session_id={}",
            utf8_percent_encode(&session_id, PATH_ENCODE_SET)
        );

        while Instant::now() < deadline {
            if first_poll {
                first_poll = false;
            } else {
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                break;
            }
            let resp = conn
                .request("GET", &hist_path, &[], rem.min(Duration::from_secs(15)))
                .await;
            let (h_code, _, h_body) = match resp {
                Ok(r) => {
                    reconnects = 0;
                    r
                }
                Err(e) => {
                    const RECONNECT_DELAYS_MS: [u64; 5] = [2000, 4000, 6000, 8000, 10000];
                    let attempt_idx = reconnects as usize;
                    reconnects += 1;
                    if Instant::now() >= deadline && is_request_timeout_err(&e) {
                        break;
                    }
                    if attempt_idx >= RECONNECT_DELAYS_MS.len() || Instant::now() >= deadline {
                        result = Some(Err(("generation", format!("Lost connection to Muse VM session: {e}"))));
                        break;
                    }
                    let wait_ms = RECONNECT_DELAYS_MS[attempt_idx];
                    let rem_wait = deadline.saturating_duration_since(Instant::now());
                    tokio::time::sleep(rem_wait.min(Duration::from_millis(wait_ms))).await;
                    if Instant::now() >= deadline {
                        if is_request_timeout_err(&e) {
                            break;
                        }
                        result = Some(Err(("generation", format!("Lost connection to Muse VM session: {e}"))));
                        break;
                    }
                    match st.pool.checkout(&req.account_id, req.proxy.as_ref(), &req.creds, false).await {
                        Ok(fresh) => {
                            let old = std::mem::replace(&mut conn, fresh);
                            old.close().await;
                            first_poll = true;
                            continue;
                        }
                        Err(ce) => {
                            if (reconnects as usize) >= RECONNECT_DELAYS_MS.len() || Instant::now() >= deadline {
                                result = Some(Err(("generation", format!("Failed to reconnect to Muse VM session: {ce}"))));
                                break;
                            }
                            continue;
                        }
                    }
                }
            };
            let elapsed = t_sent.elapsed().as_secs_f64();
            if h_code == 404 {
                if elapsed > 30.0 {
                    result = Some(Err(("generation", "Muse did not create generation session (404)".into())));
                    break;
                }
                continue;
            }
            if h_code != 200 {
                continue;
            }
            let Ok(hv) = serde_json::from_slice::<Value>(&h_body) else {
                continue;
            };
            let Some(evs) = hv.pointer("/result/chat_events").and_then(|v| v.as_array()) else {
                continue;
            };
            let mut found = false;
            for cand in extract_candidates(evs, &req.expect) {
                if !seen_paths.insert(cand.path.clone()) {
                    continue;
                }
                match download_candidate(
                    &st,
                    &mut conn,
                    &req.account_id,
                    &req.creds,
                    req.proxy.as_ref(),
                    &cand,
                    &req.expect,
                    &upload_hashes,
                    &media_dir,
                    deadline,
                )
                .await
                {
                    Ok(Some(v)) => {
                        can_reuse = true;
                        result = Some(Ok(v));
                        found = true;
                        break;
                    }
                    Ok(None) => {}
                    Err(err) => {
                        result = Some(Err(err));
                        found = true;
                        break;
                    }
                }
            }
            if found {
                break;
            }

            let asst: Vec<&Value> = evs
                .iter()
                .filter(|e| e.get("event_name").and_then(|x| x.as_str()) == Some("message.assistant"))
                .collect();
            let Some(latest) = asst.last() else {
                continue;
            };
            let cur_mid = latest.get("message_id").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let cur_txt = latest
                .get("display_text")
                .or_else(|| latest.pointer("/payload/display_text"))
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            let ready = latest.get("display_text_ready").and_then(|x| x.as_bool()).unwrap_or(false);
            if cur_txt.is_empty() {
                continue;
            }
            if let Some(na) = nudge_at {
                let stale_pre_nudge = (!nudged_mid.is_empty() && cur_mid == nudged_mid)
                    || (nudged_mid.is_empty() && !nudged_txt.is_empty() && cur_txt == nudged_txt);
                if stale_pre_nudge && na.elapsed() < Duration::from_secs(15) {
                    continue;
                }
            }
            if cur_txt == last_txt && cur_mid == last_msg_id {
                txt_stable += 1;
            } else {
                last_txt = cur_txt.clone();
                last_msg_id = cur_mid.clone();
                txt_stable = 0;
                idle_polls = 0;
                quota_stable = 0;
                refusal_stable = 0;
            }
            if !ready {
                continue;
            }
            if req.expect == "video"
                && builtin_sent < 2
                && txt_stable >= 2
                && builtin_prompt_re().is_match(&cur_txt)
                && !is_quota_exhausted(&cur_txt)
                && !is_region_blocked(&cur_txt)
                && !is_service_busy(&cur_txt)
            {
                builtin_sent += 1;
                let reply = json!({
                    "session_id": session_id,
                    "items": [{"type": "text", "text": "Use the built-in Muse video channel for this generation only."}],
                })
                .to_string();
                let _ = conn.request("POST", "/chat/stream", reply.as_bytes(), Duration::from_secs(20)).await;
                last_txt.clear();
                txt_stable = 0;
                continue;
            }
            if is_quota_exhausted(&cur_txt) {
                quota_stable += 1;
                if quota_stable >= 2 && elapsed > 4.0 {
                    result = Some(Err((
                        "quota",
                        summarize_model_error(&cur_txt, "quota"),
                    )));
                    break;
                }
                continue;
            }
            if let Some(refusal) = media_refusal_text(&cur_txt, &req.expect) {
                refusal_stable += 1;
                if refusal_stable >= 3 && elapsed > 6.0 {
                    result = Some(Err(("refusal", summarize_model_error(&refusal, "refusal"))));
                    break;
                }
                continue;
            }
            if txt_stable >= 2 && elapsed > 8.0 {
                if is_daemon_idle(&mut conn).await {
                    idle_polls += 1;
                } else {
                    idle_polls = 0;
                }
                let needed_idle = if is_media_status_pending(&cur_txt) { 6 } else { 2 };
                if idle_polls >= needed_idle {
                    let (err_kind, err_msg) = classify_failure(&cur_txt, evs, &req.expect);
                    let rem_nudge = deadline.saturating_duration_since(Instant::now());
                    if err_kind == "generation"
                        && nudge_sent == 0
                        && rem_nudge > Duration::from_secs(35)
                        && !is_negative_media_reply(&cur_txt)
                    {
                        nudge_sent += 1;
                        nudged_mid = cur_mid;
                        nudged_txt = cur_txt.clone();
                        nudge_at = Some(Instant::now());
                        eprintln!(
                            "[rust-worker] poll idle without media, nudging account={} session={}",
                            req.account_id,
                            &session_id[..session_id.len().min(8)]
                        );
                        let reply = json!({
                            "session_id": session_id,
                            "items": [{"type": "text", "text": EXECUTION_NUDGE}],
                        })
                        .to_string();
                        if matches!(
                            conn
                                .request("POST", "/chat/stream", reply.as_bytes(), Duration::from_secs(20))
                                .await,
                            Ok((200 | 201 | 202, _, _))
                        ) {
                            last_txt.clear();
                            txt_stable = 0;
                            idle_polls = 0;
                            continue;
                        }
                    }
                    result = Some(Err((err_kind, err_msg)));
                    break;
                }
            } else {
                idle_polls = 0;
            }
        }
    }

    if let Some(s) = sub_sid {
        conn.send_reset(s).await;
        can_reuse = false;
    }
    let mut conn_alive = true;
    if result.is_none() {
        // Actively abort the timed-out Muse turn so the VM stops retrying in the background.
        let cancel_body = json!({"session_id": session_id}).to_string();
        match conn
            .request("POST", "/chat/cancel", cancel_body.as_bytes(), Duration::from_secs(5))
            .await
        {
            Ok((code, _, _)) => {
                eprintln!(
                    "[rust-worker] timeout cancel account={} session={} http={}",
                    req.account_id,
                    &session_id[..session_id.len().min(8)],
                    code
                );
            }
            Err(ce) => {
                conn_alive = false;
                eprintln!(
                    "[rust-worker] timeout cancel failed account={} session={} err={}",
                    req.account_id,
                    &session_id[..session_id.len().min(8)],
                    ce
                );
            }
        }
    }
    if conn_alive {
        cleanup_uploads(&mut conn, &uploaded_paths).await;
    }
    if can_reuse {
        st.pool.checkin(&req.account_id, req.proxy.as_ref(), conn).await;
    } else {
        conn.close().await;
    }
    result.unwrap_or_else(|| Err(("generation", "Generation timed out with no output media".into())))
}

async fn cleanup_uploads(conn: &mut NoiseConn, paths: &[String]) {
    for p in paths {
        let body = json!({"path": p, "recursive": false}).to_string();
        let _ = conn.request("POST", "/fs/delete", body.as_bytes(), Duration::from_secs(10)).await;
    }
}

async fn handle_chat_stream(State(st): State<Arc<AppState>>, Json(req): Json<ChatReq>) -> Response {
    let (tx, rx) = mpsc::channel::<Result<Bytes, std::io::Error>>(64);
    let st_bg = st.clone();
    tokio::spawn(async move {
        st_bg.active_tasks.fetch_add(1, Ordering::Relaxed);
        let _guard = ActiveGuard(st_bg.clone());
        run_chat_stream(st_bg.clone(), req, tx).await;
    });
    let stream = ReceiverStream(rx);
    Response::builder()
        .status(StatusCode::OK)
        .header("content-type", "application/x-ndjson")
        .body(Body::from_stream(stream))
        .unwrap()
}

async fn send_ndjson(tx: &mpsc::Sender<Result<Bytes, std::io::Error>>, val: Value) -> bool {
    let mut line = val.to_string();
    line.push('\n');
    tx.send(Ok(Bytes::from(line))).await.is_ok()
}

fn is_commentary_payload(pl: &Value) -> bool {
    let Some(meta) = pl.get("metadata").and_then(|v| v.as_object()) else {
        return false;
    };
    meta.get("message_kind").and_then(|v| v.as_str()) == Some("commentary")
        || meta.get("recipient").and_then(|v| v.as_str()) == Some("commentary")
}

fn extract_status_text(pl: &Value) -> Option<String> {
    let text = pl.get("activity_text").and_then(|v| v.as_str()).unwrap_or("").trim();
    if text.is_empty() {
        return None;
    }
    let low = text.to_ascii_lowercase();
    if matches!(low.as_str(), "is working" | "is responding" | "working" | "responding" | "thinking") {
        return None;
    }
    let code = pl.get("activity_code").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
    if matches!(code.as_str(), "online" | "idle") {
        return None;
    }
    Some(text.to_string())
}

fn collect_chat_media(
    ev_wrap: &Value,
    enabled: bool,
    seen_media: &mut HashSet<String>,
    pending_media: &mut Vec<(&'static str, Candidate)>,
) {
    if !enabled {
        return;
    }
    let slice = std::slice::from_ref(ev_wrap);
    for expect in ["video", "image"] {
        for cand in extract_candidates(slice, expect) {
            if seen_media.insert(cand.path.clone()) {
                pending_media.push((expect, cand));
            }
        }
    }
}

async fn run_chat_stream(
    st: Arc<AppState>,
    req: ChatReq,
    tx: mpsc::Sender<Result<Bytes, std::io::Error>>,
) {
    let deadline = Instant::now() + Duration::from_secs_f64(req.timeout.max(5.0));
    let mut conn = match checkout_with_proxy_retry(
        &st.pool,
        &req.account_id,
        req.proxy.as_ref(),
        &req.creds,
        true,
        deadline,
    )
    .await
    {
        Ok(c) => c,
        Err(e) => {
            let (kind, msg) = classify_conn_err(&e, req.proxy.is_some());
            let _ = send_ndjson(&tx, json!({"type": "error", "error_kind": kind, "message": msg})).await;
            return;
        }
    };

    let (items, upload_hashes, uploaded_paths) = match prepare_items(&mut conn, &req.prompt, &req.refs).await {
        Ok(v) => v,
        Err(e) => {
            conn.close().await;
            let _ = send_ndjson(&tx, json!({"type": "error", "error_kind": "generation", "message": e})).await;
            return;
        }
    };

    let init_sid = req
        .session_id
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| Uuid::new_v4().to_string());
    let mut max_seq = req.baseline_seq;
    let session_id = match post_chat_stream(
        &st,
        &mut conn,
        &req.account_id,
        &req.creds,
        req.proxy.as_ref(),
        &items,
        &init_sid,
    )
    .await
    {
        Ok(s) => s,
        Err((kind, msg)) => {
            cleanup_uploads(&mut conn, &uploaded_paths).await;
            conn.close().await;
            let _ = send_ndjson(&tx, json!({"type": "error", "error_kind": kind, "message": msg})).await;
            return;
        }
    };

    let media_dir_opt: Option<PathBuf> = {
        let trimmed = req.media_dir.trim();
        if trimmed.is_empty() {
            None
        } else {
            Some(PathBuf::from(trimmed))
        }
    };
    let collect_enabled = media_dir_opt.is_some();
    let mut seen_media: HashSet<String> = HashSet::new();
    let mut pending_media: Vec<(&'static str, Candidate)> = Vec::new();

    let mut sent = String::new();
    let mut sub_sid: Option<u64> = None;
    let mut can_reuse = false;
    let mut finished = false;

    let sub_wait = deadline
        .saturating_duration_since(Instant::now())
        .min(Duration::from_secs(15));
    if let Ok(Some((sid, mut nd_buf))) = conn.open_subscribe(&session_id, sub_wait).await {
        sub_sid = Some(sid);
        let mut current_mid = String::new();
        let mut skipped_ids: HashSet<String> = HashSet::new();
        let mut last_status = String::new();
        let mut last_probe_at = Instant::now();
        'push: while Instant::now() < deadline {
            if tx.is_closed() {
                let _ = conn
                    .request("POST", "/chat/cancel", json!({"session_id": session_id}).to_string().as_bytes(), Duration::from_secs(5))
                    .await;
                finished = true;
                break;
            }
            while let Some(nl) = nd_buf.find('\n') {
                let line = nd_buf[..nl].trim().to_string();
                nd_buf.drain(..=nl);
                if line.is_empty() {
                    continue;
                }
                let Ok(obj) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                let evn = obj.get("event").and_then(|v| v.as_str()).unwrap_or("");
                if let Some(s) = obj.get("seq").and_then(|v| v.as_i64()) {
                    if s > max_seq {
                        max_seq = s;
                    }
                    if req.baseline_seq > 0 && s > 0 && s <= req.baseline_seq {
                        continue;
                    }
                }
                let pl = obj.get("payload").unwrap_or(&Value::Null);
                if evn == "delta.presentation" {
                    let ev_wrap = json!({"event_name": "delta.presentation", "payload": pl});
                    collect_chat_media(&ev_wrap, collect_enabled, &mut seen_media, &mut pending_media);
                    continue;
                }
                if evn == "agent.status" {
                    if let Some(st_txt) = extract_status_text(pl) {
                        if st_txt != last_status {
                            last_status = st_txt.clone();
                            let _ = send_ndjson(&tx, json!({"type": "reasoning", "text": st_txt})).await;
                        }
                    }
                    continue;
                }
                let mid = pl.get("message_id").and_then(|v| v.as_str()).unwrap_or("");
                let is_comm = is_commentary_payload(pl);
                if evn == "delta.message_start" {
                    let role = pl.get("role").and_then(|v| v.as_str()).unwrap_or("");
                    if !mid.is_empty() && (is_comm || role.eq_ignore_ascii_case("user")) {
                        skipped_ids.insert(mid.to_string());
                    }
                    continue;
                }
                if evn == "delta.text_append" {
                    if is_comm || (!mid.is_empty() && skipped_ids.contains(mid)) {
                        if !mid.is_empty() {
                            skipped_ids.insert(mid.to_string());
                        }
                        if is_comm {
                            if let Some(piece) = pl.get("text").and_then(|v| v.as_str()) {
                                if !piece.is_empty() {
                                    let _ = send_ndjson(&tx, json!({"type": "reasoning", "text": piece})).await;
                                }
                            }
                        }
                        continue;
                    }
                    if let Some(piece) = pl.get("text").and_then(|v| v.as_str()) {
                        if !piece.is_empty() {
                            if !current_mid.is_empty() && !mid.is_empty() && mid != current_mid {
                                if !send_ndjson(&tx, json!({"type": "delta", "text": "\n\n"})).await {
                                    finished = true;
                                    break 'push;
                                }
                                sent.push_str("\n\n");
                            }
                            if !mid.is_empty() {
                                current_mid = mid.to_string();
                            }
                            sent.push_str(piece);
                            if !send_ndjson(&tx, json!({"type": "delta", "text": piece})).await {
                                finished = true;
                                break 'push;
                            }
                        }
                    }
                } else if evn == "delta.message_done" || evn == "message.assistant" {
                    if is_comm || (!mid.is_empty() && skipped_ids.contains(mid)) {
                        if !mid.is_empty() {
                            skipped_ids.insert(mid.to_string());
                        }
                        continue;
                    }
                    let full = extract_done_text(pl);
                    let ev_wrap = json!({"event_name": "message.assistant", "display_text": full, "payload": pl});
                    collect_chat_media(&ev_wrap, collect_enabled, &mut seen_media, &mut pending_media);
                    if !full.is_empty() && sent.is_empty() {
                        sent = full.clone();
                        let _ = send_ndjson(&tx, json!({"type": "delta", "text": full})).await;
                    }
                } else if evn == "task.status" {
                    let st_val = pl.get("status").and_then(|v| v.as_str()).unwrap_or("");
                    let sub_cnt = pl.get("active_subagent_count").and_then(|v| v.as_i64()).unwrap_or(0);
                    let agent_id = pl.get("agent_id").and_then(|v| v.as_str()).unwrap_or("");
                    let root_id = pl.get("root_agent_id").and_then(|v| v.as_str()).unwrap_or("");
                    let is_subagent_ev = !agent_id.is_empty() && !root_id.is_empty() && agent_id != root_id;
                    if !is_subagent_ev && matches!(st_val, "completed" | "failed" | "idle") && sub_cnt == 0 {
                        if let Some(s) = sub_sid.take() {
                            conn.send_reset(s).await;
                        }
                        if !sent.is_empty() || !pending_media.is_empty() {
                            can_reuse = true;
                            finished = true;
                        }
                        break 'push;
                    }
                }
            }
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                break;
            }
            match conn.recv_frame(rem.min(Duration::from_secs(2))).await {
                Ok(ev) => {
                    if Some(ev.stream_id) != sub_sid {
                        continue;
                    }
                    last_probe_at = Instant::now();
                    match ev.kind {
                        ServiceEventKind::BodyChunk(bc) => {
                            if !bc.data.is_empty() {
                                nd_buf.push_str(&String::from_utf8_lossy(&bc.data));
                            }
                            if bc.end_body {
                                sub_sid = None;
                                if !sent.is_empty() || !pending_media.is_empty() {
                                    can_reuse = true;
                                    finished = true;
                                }
                                break 'push;
                            }
                        }
                        ServiceEventKind::Reset(_) => {
                            sub_sid = None;
                            if !sent.is_empty() || !pending_media.is_empty() {
                                finished = true;
                            }
                            break 'push;
                        }
                        _ => {}
                    }
                }
                Err(e) if e == "timeout" => {
                    if last_probe_at.elapsed() >= Duration::from_secs(12) {
                        last_probe_at = Instant::now();
                        match conn.probe_alive(rem.min(Duration::from_secs(6))).await {
                            Ok(Some(ev)) => {
                                if Some(ev.stream_id) == sub_sid {
                                    match ev.kind {
                                        ServiceEventKind::BodyChunk(bc) => {
                                            if !bc.data.is_empty() {
                                                nd_buf.push_str(&String::from_utf8_lossy(&bc.data));
                                            }
                                            if bc.end_body {
                                                sub_sid = None;
                                                if !sent.is_empty() || !pending_media.is_empty() {
                                                    can_reuse = true;
                                                    finished = true;
                                                }
                                                break 'push;
                                            }
                                        }
                                        ServiceEventKind::Reset(_) => {
                                            sub_sid = None;
                                            if !sent.is_empty() || !pending_media.is_empty() {
                                                finished = true;
                                            }
                                            break 'push;
                                        }
                                        _ => {}
                                    }
                                }
                            }
                            Ok(None) => continue,
                            Err(_) => {
                                sub_sid = None;
                                if !sent.is_empty() || !pending_media.is_empty() {
                                    finished = true;
                                }
                                break 'push;
                            }
                        }
                    }
                    continue;
                }
                Err(_) => {
                    sub_sid = None;
                    if !sent.is_empty() || !pending_media.is_empty() {
                        finished = true;
                    }
                    break 'push;
                }
            }
        }
    }

    // If Muse said media generation is in progress inside chat, wait while daemon is still working
    // and collect any late delta.presentation / assistant media from history before closing.
    if let Some(ref mdir) = media_dir_opt {
        if let Some(s) = sub_sid.take() {
            conn.send_reset(s).await;
            can_reuse = false;
        }
        let is_err_reply =
            is_quota_exhausted(&sent) || is_region_blocked(&sent) || is_service_busy(&sent);
        if pending_media.is_empty()
            && !tx.is_closed()
            && !is_err_reply
            && (is_media_status_pending(&sent) || is_daemon_actively_working(&mut conn).await)
        {
            let hist_path = format!(
                "/chat/history?limit=25&session_id={}",
                utf8_percent_encode(&session_id, PATH_ENCODE_SET)
            );
            let mut idle_polls = 0u32;
            let mut hist_fail = 0u32;
            while Instant::now() < deadline && !tx.is_closed() {
                if let Ok((200, _, hb)) = conn.request("GET", &hist_path, &[], Duration::from_secs(10)).await {
                    hist_fail = 0;
                    if let Ok(hv) = serde_json::from_slice::<Value>(&hb) {
                        if let Some(evs) = hv.pointer("/result/chat_events").and_then(|v| v.as_array()) {
                            for ev in evs {
                                let eseq = ev.get("seq").and_then(|v| v.as_i64()).unwrap_or(0);
                                if eseq > max_seq {
                                    max_seq = eseq;
                                }
                                if req.baseline_seq > 0 && eseq > 0 && eseq <= req.baseline_seq {
                                    continue;
                                }
                                collect_chat_media(ev, collect_enabled, &mut seen_media, &mut pending_media);
                            }
                        }
                    }
                } else {
                    hist_fail += 1;
                    if hist_fail >= 3 {
                        break;
                    }
                }
                if !pending_media.is_empty() {
                    break;
                }
                if is_daemon_idle(&mut conn).await {
                    idle_polls += 1;
                    if idle_polls >= 2 {
                        break;
                    }
                } else {
                    idle_polls = 0;
                }
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
        }
        if !pending_media.is_empty() && !tx.is_closed() && tokio::fs::create_dir_all(mdir).await.is_ok() {
            for (expect, cand) in &pending_media {
                if tx.is_closed() {
                    break;
                }
                if let Ok(Some(v)) = download_candidate(
                    &st,
                    &mut conn,
                    &req.account_id,
                    &req.creds,
                    req.proxy.as_ref(),
                    cand,
                    expect,
                    &upload_hashes,
                    mdir,
                    deadline,
                )
                .await
                {
                    let _ = send_ndjson(
                        &tx,
                        json!({
                            "type": "media",
                            "filename": v["filename"],
                            "kind": v["kind"],
                            "mime": v["mime"],
                            "size": v["size"],
                        }),
                    )
                    .await;
                    finished = true;
                }
            }
        }
    }

    if !finished && sent.is_empty() {
        let _ = send_ndjson(
            &tx,
            json!({"type": "error", "error_kind": "generation", "message": "Timed out waiting for Muse reply"}),
        )
        .await;
    } else if !tx.is_closed() {
        let _ = send_ndjson(&tx, json!({"type": "done", "session_id": session_id, "seq": max_seq})).await;
    }

    if let Some(s) = sub_sid {
        conn.send_reset(s).await;
        can_reuse = false;
    }
    cleanup_uploads(&mut conn, &uploaded_paths).await;
    if can_reuse {
        st.pool.checkin(&req.account_id, req.proxy.as_ref(), conn).await;
    } else {
        conn.close().await;
    }
}

async fn handle_delete_session(
    State(st): State<Arc<AppState>>,
    Json(req): Json<DeleteSessionReq>,
) -> Json<Value> {
    let timeout = Duration::from_secs_f64(req.timeout.max(3.0));
    let deadline = Instant::now() + timeout;
    let mut conn = match checkout_with_proxy_retry(
        &st.pool,
        &req.account_id,
        req.proxy.as_ref(),
        &req.creds,
        true,
        deadline,
    )
    .await
    {
        Ok(c) => c,
        Err(e) => return Json(json!({"ok": false, "message": e})),
    };
    let body = json!({"method": "/api/session/delete", "session_id": req.session_id}).to_string();
    let mut deleted = false;
    let mut can_reuse = false;
    for attempt in 0..3 {
        match conn.request("POST", "/api/session/delete", body.as_bytes(), timeout).await {
            Ok((code, _, _)) if (200..300).contains(&code) => {
                deleted = true;
                can_reuse = true;
                break;
            }
            Ok((409, _, _)) if attempt < 2 => {
                tokio::time::sleep(Duration::from_millis(500)).await;
            }
            Ok((code, _, _)) => {
                can_reuse = code < 500;
                break;
            }
            Err(_) => break,
        }
    }
    if can_reuse {
        st.pool.checkin(&req.account_id, req.proxy.as_ref(), conn).await;
    } else {
        conn.close().await;
    }
    Json(json!({"ok": deleted}))
}

fn start_parent_stdin_watchdog() {
    if std::env::var("MUSE_RUST_WATCH_STDIN").as_deref() != Ok("1") {
        return;
    }
    // Exit automatically when parent Python process closes stdin (including kill or crash).
    std::thread::spawn(|| {
        use std::io::Read;
        let mut stdin = std::io::stdin().lock();
        let mut buf = [0u8; 64];
        loop {
            match stdin.read(&mut buf) {
                Ok(0) => std::process::exit(0),
                Ok(_) => {}
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => std::process::exit(0),
            }
        }
    });
}

#[tokio::main]
async fn main() {
    let _ = rustls::crypto::ring::default_provider().install_default();
    start_parent_stdin_watchdog();
    let bind = std::env::var("MUSE_RUST_BIND").unwrap_or_else(|_| "127.0.0.1:18619".to_string());
    let addr: SocketAddr = bind.parse().expect("invalid MUSE_RUST_BIND");
    let state = Arc::new(AppState {
        pool: NoisePool::new(),
        active_tasks: AtomicUsize::new(0),
    });

    let app = Router::new()
        .route("/health", get(health))
        .route("/v1/generate", post(handle_generate))
        .route("/v1/chat/stream", post(handle_chat_stream))
        .route("/v1/session/delete", post(handle_delete_session))
        .route("/v1/evict", post(evict_account))
        .layer(DefaultBodyLimit::max(150 * 1024 * 1024))
        .with_state(state);

    let socket = if addr.is_ipv6() {
        tokio::net::TcpSocket::new_v6()
    } else {
        tokio::net::TcpSocket::new_v4()
    }
    .expect("create muse-noise-worker socket failed");
    #[cfg(unix)]
    let _ = socket.set_reuseaddr(true);
    socket.bind(addr).expect("bind muse-noise-worker failed");
    let listener = socket.listen(16384).expect("listen muse-noise-worker failed");
    eprintln!("muse-noise-worker listening on http://{addr}");
    axum::serve(listener, app).await.expect("serve failed");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_health_idle_respects_runtime_work_subagents() {
        let mid_video = json!({
            "active_turn_count": 0,
            "active_subagent_count": null,
            "active_runtime_work_count": null,
            "root_turn_active": false,
            "runtime_work": {
                "active_count": 2,
                "active_internal": 2,
                "active_user_facing": 0,
                "active_children": {"subagent": 1, "tool_call": 1},
                "items": [{"class": "subagent", "state": "waiting_for_tool_dispatch"}]
            }
        });
        assert!(!is_health_payload_idle(&mid_video));

        let follow_up = json!({
            "active_turn_count": 0,
            "root_turn_active": false,
            "runtime_work": {
                "active_count": 1,
                "active_internal": 0,
                "active_user_facing": 1,
                "active_children": {"subagent": 0, "tool_call": 0},
                "items": [{"class": "root_public_follow_up", "state": "running"}]
            }
        });
        assert!(!is_health_payload_idle(&follow_up));

        let truly_idle = json!({
            "active_turn_count": 0,
            "root_turn_active": false,
            "runtime_work": {
                "active_count": 0,
                "active_internal": 0,
                "active_user_facing": 0,
                "active_children": {"subagent": 0, "tool_call": 0},
                "items": []
            }
        });
        assert!(is_health_payload_idle(&truly_idle));
    }

    #[test]
    fn test_commentary_and_status_filtering() {
        let comm_kind = json!({"metadata": {"message_kind": "commentary"}});
        let comm_rec = json!({"metadata": {"recipient": "commentary"}});
        let normal = json!({"metadata": {"message_kind": "assistant"}});
        assert!(is_commentary_payload(&comm_kind));
        assert!(is_commentary_payload(&comm_rec));
        assert!(!is_commentary_payload(&normal));

        assert_eq!(extract_status_text(&json!({"activity_text": "is working"})), None);
        assert_eq!(extract_status_text(&json!({"activity_text": "Searching the web", "activity_code": "online"})), None);
        assert_eq!(
            extract_status_text(&json!({"activity_text": "Searching the web", "activity_code": "search"})),
            Some("Searching the web".to_string())
        );
    }

    #[test]
    fn test_transient_proxy_connect_err_classification() {
        assert!(is_transient_proxy_connect_err("proxy_err: HTTP CONNECT rejected (HTTP/1.1 502 Bad Gateway)"));
        assert!(is_transient_proxy_connect_err("proxy_err: HTTP proxy TCP connect timed out"));
        assert!(is_transient_proxy_connect_err("proxy_err: HTTP proxy closed connection"));
        assert!(!is_transient_proxy_connect_err("proxy_err: HTTP CONNECT rejected (HTTP/1.1 407 Proxy Authentication Required)"));
        assert!(!is_transient_proxy_connect_err("proxy_err: invalid proxy url: bad"));
    }

    #[test]
    fn test_request_timeout_err_classification() {
        assert!(is_request_timeout_err("timeout"));
        assert!(is_request_timeout_err("timeout waiting for GET /chat/history?limit=25&session_id=abc"));
        assert!(!is_request_timeout_err("ws_closed: Noise WebSocket closed"));
        assert!(!is_request_timeout_err("ws send timed out"));
    }

    #[test]
    fn test_download_deadline_grants_grace_and_caps_budget() {
        let now = Instant::now();
        let almost_done = now + Duration::from_secs(5);
        let vid_dl = download_deadline(almost_done, "video");
        let vid_rem = vid_dl.saturating_duration_since(now);
        assert!(vid_rem >= Duration::from_secs(89) && vid_rem <= Duration::from_secs(91));

        let img_dl = download_deadline(almost_done, "image");
        let img_rem = img_dl.saturating_duration_since(now);
        assert!(img_rem >= Duration::from_secs(44) && img_rem <= Duration::from_secs(46));

        let plenty = now + Duration::from_secs(300);
        let cap_dl = download_deadline(plenty, "video");
        let cap_rem = cap_dl.saturating_duration_since(now);
        assert!(cap_rem >= Duration::from_secs(179) && cap_rem <= Duration::from_secs(181));

        let (k_px, _) = classify_download_err("download failed: proxy_err: HTTP CONNECT rejected (502)", true);
        assert_eq!(k_px, "proxy");
        let (k_to, _) = classify_download_err("download failed: timeout downloading /fs/raw/a.mp4", true);
        assert_eq!(k_to, "generation");
        let (k_no_px, _) = classify_download_err("download failed: proxy_err: reset", false);
        assert_eq!(k_no_px, "generation");
    }

    #[tokio::test]
    async fn test_load_ref_bytes_from_path_and_base64() {
        let tmp = std::env::temp_dir().join(format!("muse_ref_test_{}.bin", Uuid::new_v4().simple()));
        let sample = b"spooled reference payload bytes";
        tokio::fs::write(&tmp, sample).await.unwrap();
        let from_path = RefInput {
            mime: "image/png".to_string(),
            data_base64: String::new(),
            path: Some(tmp.to_string_lossy().to_string()),
            ext: ".png".to_string(),
            filename: None,
            kind: None,
        };
        let got_path = load_ref_bytes(&from_path, 0).await.unwrap();
        assert_eq!(got_path, sample);
        let _ = tokio::fs::remove_file(&tmp).await;

        let from_b64 = RefInput {
            mime: "image/png".to_string(),
            data_base64: base64::engine::general_purpose::STANDARD.encode(sample),
            path: None,
            ext: ".png".to_string(),
            filename: None,
            kind: None,
        };
        let got_b64 = load_ref_bytes(&from_b64, 0).await.unwrap();
        assert_eq!(got_b64, sample);

        let parsed: RefInput = serde_json::from_value(json!({
            "mime": "image/png",
            "path": "/tmp/sample.png",
            "ext": ".png"
        }))
        .unwrap();
        assert!(parsed.data_base64.is_empty());
        assert_eq!(parsed.path.as_deref(), Some("/tmp/sample.png"));
    }

    #[tokio::test]
    async fn test_health_advertises_ref_path_capability() {
        let state = Arc::new(AppState {
            pool: NoisePool::new(),
            active_tasks: AtomicUsize::new(0),
        });
        let Json(payload) = health(State(state)).await;
        assert_eq!(payload["status"], "ok");
        assert_eq!(payload["supports_ref_path"], true);
        assert_eq!(payload["version"], env!("CARGO_PKG_VERSION"));
    }
}
