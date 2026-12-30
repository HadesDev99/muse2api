//! Async Noise_XX_25519_AESGCM_SHA256 WebSocket client over direct, HTTP CONNECT, or SOCKS5 proxy.

use std::collections::HashMap;
use std::io::SeekFrom;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use base64::Engine as _;
use futures_util::{SinkExt, StreamExt};
use rand::RngCore;
use rustls::pki_types::ServerName;
use sha2::{Digest, Sha256};
use tokio::io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::sync::Mutex;
use tokio::time::timeout;
use tokio_rustls::client::TlsStream;
use tokio_rustls::TlsConnector;
use tokio_socks::tcp::Socks5Stream;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{client_async, WebSocketStream};
use url::Url;
use uuid::Uuid;

use crate::proto::{
    decode_service_response, encode_http_request, encode_reset, encode_transport_frames, pb_bytes,
    pb_parse, ServiceEvent, ServiceEventKind, WireVal,
};

const NOISE_PARAMS: &str = "Noise_XX_25519_AESGCM_SHA256";
const CONN_IDLE_TTL: Duration = Duration::from_secs(180);
const POOL_SHARDS: usize = 64;
const CONN_POOL_MAX_PER_SHARD: usize = 256;
const POOL_PRUNE_INTERVAL: Duration = Duration::from_secs(10);
const MAX_NOISE_BUF: usize = 65535;
const DOWNLOAD_IDLE_TIMEOUT: Duration = Duration::from_secs(20);

pub struct DownloadState {
    pub status: u16,
    pub headers: HashMap<String, String>,
    pub bytes_written: usize,
    pub expected_total: Option<usize>,
    pub etag: Option<String>,
    hasher: Sha256,
}

impl DownloadState {
    pub fn new() -> Self {
        Self {
            status: 0,
            headers: HashMap::new(),
            bytes_written: 0,
            expected_total: None,
            etag: None,
            hasher: Sha256::new(),
        }
    }

    pub fn reset(&mut self) {
        self.status = 0;
        self.headers.clear();
        self.bytes_written = 0;
        self.expected_total = None;
        self.etag = None;
        self.hasher = Sha256::new();
    }

    fn finalize_ok(&mut self) -> (u16, HashMap<String, String>, usize, String) {
        let status = self.status;
        let headers = std::mem::take(&mut self.headers);
        let total = self.bytes_written;
        let hasher = std::mem::replace(&mut self.hasher, Sha256::new());
        let hex = format!("{:x}", hasher.finalize());
        (status, headers, total, hex)
    }
}

/// Parse an HTTP Content-Range header like `bytes 1024-2047/14714051` into `(start, end, total)`.
pub fn parse_content_range(val: &str) -> Option<(usize, usize, Option<usize>)> {
    let rest = val.trim().strip_prefix("bytes ")?.trim();
    let (range_part, total_part) = rest.split_once('/')?;
    let (start_s, end_s) = range_part.split_once('-')?;
    let start = start_s.trim().parse::<usize>().ok()?;
    let end = end_s.trim().parse::<usize>().ok()?;
    if end < start {
        return None;
    }
    let total = if total_part.trim() == "*" {
        None
    } else {
        Some(total_part.trim().parse::<usize>().ok()?)
    };
    Some((start, end, total))
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct ProxyConfig {
    pub server: String,
    #[serde(default)]
    pub username: String,
    #[serde(default)]
    pub password: String,
}

const DEFAULT_WS_USER_AGENT: &str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36";

#[derive(Clone, Debug, serde::Deserialize)]
pub struct NoiseCreds {
    pub vm_id: String,
    pub token: String,
    #[serde(default)]
    pub notary_token: String,
    #[serde(default)]
    pub user_agent: String,
}

pub struct NoiseConn {
    ws: WebSocketStream<TlsStream<TcpStream>>,
    noise: snow::TransportState,
    stream_id: u64,
    assemblies: HashMap<u64, (usize, HashMap<usize, Vec<u8>>)>,
    pub reused: bool,
    last_used: Instant,
}

struct PoolShard {
    map: HashMap<(String, String), NoiseConn>,
    last_prune: Instant,
}

impl PoolShard {
    fn new() -> Self {
        Self {
            map: HashMap::new(),
            last_prune: Instant::now(),
        }
    }

    fn prune_if_due(&mut self, now: Instant, force: bool) {
        if force || now.duration_since(self.last_prune) >= POOL_PRUNE_INTERVAL {
            self.map
                .retain(|_, c| now.duration_since(c.last_used) < CONN_IDLE_TTL);
            self.last_prune = now;
        }
    }
}

pub struct NoisePool {
    shards: Vec<Mutex<PoolShard>>,
    tls: Arc<TlsConnector>,
}

fn shard_index(account_id: &str) -> usize {
    let mut h: u64 = 14695981039346656037;
    for b in account_id.as_bytes() {
        h ^= u64::from(*b);
        h = h.wrapping_mul(1099511628211);
    }
    (h as usize) & (POOL_SHARDS - 1)
}

fn pool_key(account_id: &str, proxy: Option<&ProxyConfig>) -> (String, String) {
    let proxy_id = match proxy {
        Some(p) => {
            let mut hasher = Sha256::new();
            hasher.update(p.server.as_bytes());
            hasher.update(b"\0");
            hasher.update(p.username.as_bytes());
            hasher.update(b"\0");
            hasher.update(p.password.as_bytes());
            format!("{:x}", hasher.finalize())
        }
        None => String::new(),
    };
    (account_id.to_string(), proxy_id)
}

impl NoisePool {
    pub fn new() -> Self {
        let mut roots = rustls::RootCertStore::empty();
        roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
        let cfg = rustls::ClientConfig::builder()
            .with_root_certificates(roots)
            .with_no_client_auth();
        let shards = (0..POOL_SHARDS).map(|_| Mutex::new(PoolShard::new())).collect();
        Self {
            shards,
            tls: Arc::new(TlsConnector::from(Arc::new(cfg))),
        }
    }

    pub async fn warm_count(&self) -> usize {
        let now = Instant::now();
        let mut total = 0usize;
        for shard in &self.shards {
            let mut g = shard.lock().await;
            g.prune_if_due(now, true);
            total += g.map.len();
        }
        total
    }

    pub async fn evict(&self, account_id: &str) {
        let mut g = self.shards[shard_index(account_id)].lock().await;
        g.map.retain(|(aid, _), _| aid != account_id);
    }

    pub async fn checkout(
        &self,
        account_id: &str,
        proxy: Option<&ProxyConfig>,
        creds: &NoiseCreds,
        allow_pool: bool,
    ) -> Result<NoiseConn, String> {
        let key = pool_key(account_id, proxy);
        if allow_pool {
            let now = Instant::now();
            let popped = {
                let mut g = self.shards[shard_index(account_id)].lock().await;
                g.prune_if_due(now, false);
                g.map.remove(&key)
            };
            if let Some(mut conn) = popped {
                if now.duration_since(conn.last_used) < CONN_IDLE_TTL {
                    conn.reused = true;
                    conn.assemblies.clear();
                    return Ok(conn);
                }
                conn.close().await;
            }
        }
        self.open_fresh(creds, proxy).await
    }

    pub async fn checkin(&self, account_id: &str, proxy: Option<&ProxyConfig>, mut conn: NoiseConn) {
        if !conn.assemblies.is_empty() {
            let _ = conn.ws.close(None).await;
            return;
        }
        let now = Instant::now();
        conn.last_used = now;
        let key = pool_key(account_id, proxy);
        let evicted = {
            let mut g = self.shards[shard_index(account_id)].lock().await;
            let is_full = g.map.len() >= CONN_POOL_MAX_PER_SHARD;
            g.prune_if_due(now, is_full);
            let mut dropped = None;
            if g.map.len() >= CONN_POOL_MAX_PER_SHARD {
                if let Some(oldest_key) = g
                    .map
                    .iter()
                    .min_by_key(|(_, c)| c.last_used)
                    .map(|(k, _)| k.clone())
                {
                    dropped = g.map.remove(&oldest_key);
                }
            }
            let replaced = g.map.insert(key, conn);
            (dropped, replaced)
        };
        if let Some(c) = evicted.0 {
            c.close().await;
        }
        if let Some(c) = evicted.1 {
            c.close().await;
        }
    }

    async fn connect_tcp_through_proxy(
        &self,
        target_host: &str,
        target_port: u16,
        proxy: Option<&ProxyConfig>,
    ) -> Result<TcpStream, String> {
        let Some(px) = proxy else {
            return timeout(Duration::from_secs(20), TcpStream::connect((target_host, target_port)))
                .await
                .map_err(|_| "proxy_err: direct TCP connect timed out".to_string())?
                .map_err(|e| format!("connect failed: {e}"));
        };
        let parsed = Url::parse(&px.server).map_err(|e| format!("proxy_err: invalid proxy url: {e}"))?;
        let scheme = parsed.scheme().to_ascii_lowercase();
        let phost = parsed
            .host_str()
            .ok_or_else(|| "proxy_err: missing proxy host".to_string())?;
        let pport = parsed.port().unwrap_or(if scheme.starts_with("socks") { 1080 } else { 80 });

        if scheme == "socks5" || scheme == "socks5h" {
            let stream = if !px.username.is_empty() || !px.password.is_empty() {
                timeout(
                    Duration::from_secs(20),
                    Socks5Stream::connect_with_password(
                        (phost, pport),
                        (target_host, target_port),
                        &px.username,
                        &px.password,
                    ),
                )
                .await
                .map_err(|_| "proxy_err: SOCKS5 connect timed out".to_string())?
                .map_err(|e| format!("proxy_err: SOCKS5 connect failed: {e}"))?
            } else {
                timeout(
                    Duration::from_secs(20),
                    Socks5Stream::connect((phost, pport), (target_host, target_port)),
                )
                .await
                .map_err(|_| "proxy_err: SOCKS5 connect timed out".to_string())?
                .map_err(|e| format!("proxy_err: SOCKS5 connect failed: {e}"))?
            };
            return Ok(stream.into_inner());
        }

        // HTTP CONNECT tunnel
        let mut tcp = timeout(Duration::from_secs(15), TcpStream::connect((phost, pport)))
            .await
            .map_err(|_| "proxy_err: HTTP proxy TCP connect timed out".to_string())?
            .map_err(|e| format!("proxy_err: HTTP proxy connect failed: {e}"))?;
        let _ = tcp.set_nodelay(true);

        let mut req = format!(
            "CONNECT {target_host}:{target_port} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\nProxy-Connection: Keep-Alive\r\n"
        );
        if !px.username.is_empty() || !px.password.is_empty() {
            let cred = format!("{}:{}", px.username, px.password);
            let b64 = base64::engine::general_purpose::STANDARD.encode(cred.as_bytes());
            req.push_str(&format!("Proxy-Authorization: Basic {b64}\r\n"));
        }
        req.push_str("\r\n");
        timeout(Duration::from_secs(15), tcp.write_all(req.as_bytes()))
            .await
            .map_err(|_| "proxy_err: HTTP CONNECT write timed out".to_string())?
            .map_err(|e| format!("proxy_err: HTTP CONNECT write failed: {e}"))?;

        let mut hdr = Vec::with_capacity(512);
        let mut b = [0u8; 1];
        timeout(Duration::from_secs(15), async {
            while !hdr.ends_with(b"\r\n\r\n") {
                if hdr.len() > 8192 {
                    return Err("proxy_err: HTTP CONNECT header too large".to_string());
                }
                let n = tcp
                    .read(&mut b)
                    .await
                    .map_err(|e| format!("proxy_err: HTTP CONNECT read failed: {e}"))?;
                if n == 0 {
                    return Err("proxy_err: HTTP proxy closed connection".to_string());
                }
                hdr.push(b[0]);
            }
            Ok(())
        })
        .await
        .map_err(|_| "proxy_err: HTTP CONNECT response timed out".to_string())??;

        let first_line = String::from_utf8_lossy(&hdr)
            .lines()
            .next()
            .unwrap_or("")
            .to_string();
        if !first_line.contains(" 200") {
            return Err(format!("proxy_err: HTTP CONNECT rejected ({first_line})"));
        }
        Ok(tcp)
    }

    async fn open_fresh(
        &self,
        creds: &NoiseCreds,
        proxy: Option<&ProxyConfig>,
    ) -> Result<NoiseConn, String> {
        let target_host = "hatch.metaaivm.com";
        let tcp = self
            .connect_tcp_through_proxy(target_host, 443, proxy)
            .await?;
        let _ = tcp.set_nodelay(true);

        let server_name = ServerName::try_from(target_host)
            .map_err(|e| format!("tls server name invalid: {e}"))?;
        // shortcut: rustls TLS fingerprint differs from BoringSSL/Chrome on wss://hatch.metaaivm.com; switch to BoringSSL if Meta starts clustering Noise WS by JA3/JA4
        let tls_stream = timeout(Duration::from_secs(20), self.tls.connect(server_name, tcp))
            .await
            .map_err(|_| "proxy_err: TLS handshake timed out".to_string())?
            .map_err(|e| format!("tls handshake failed: {e}"))?;

        let mut url = Url::parse("wss://hatch.metaaivm.com/v1/noise").unwrap();
        {
            let mut qp = url.query_pairs_mut();
            qp.append_pair("vm_id", &creds.vm_id);
            qp.append_pair("auth_token", &creds.token);
            if !creds.notary_token.is_empty() {
                qp.append_pair("notary_token", &creds.notary_token);
            }
            qp.append_pair("app_id", "hatch-web");
            qp.append_pair("app_version", "2");
            qp.append_pair("request_id", &Uuid::new_v4().to_string());
        }

        let mut req = url
            .as_str()
            .into_client_request()
            .map_err(|e| format!("ws request build failed: {e}"))?;
        let ua_str = creds.user_agent.trim();
        let ua_header = if !ua_str.is_empty() {
            ua_str
                .parse()
                .unwrap_or_else(|_| DEFAULT_WS_USER_AGENT.parse().unwrap())
        } else {
            DEFAULT_WS_USER_AGENT.parse().unwrap()
        };
        let hdrs = req.headers_mut();
        hdrs.insert("Origin", "https://muse.ai".parse().unwrap());
        hdrs.insert("User-Agent", ua_header);
        hdrs.insert("Accept-Language", "en-US,en;q=0.9".parse().unwrap());
        hdrs.insert("Accept-Encoding", "gzip, deflate, br, zstd".parse().unwrap());
        hdrs.insert("Cache-Control", "no-cache".parse().unwrap());
        hdrs.insert("Pragma", "no-cache".parse().unwrap());

        let (mut ws, _) = timeout(Duration::from_secs(20), client_async(req, tls_stream))
            .await
            .map_err(|_| "ws handshake timed out".to_string())?
            .map_err(|e| format!("ws handshake failed: {e}"))?;

        // 3-message Noise_XX_25519_AESGCM_SHA256 handshake via snow
        let builder = snow::Builder::new(NOISE_PARAMS.parse().unwrap());
        let kp = builder
            .generate_keypair()
            .map_err(|e| format!("noise keypair failed: {e}"))?;
        let mut hs = builder
            .local_private_key(&kp.private)
            .build_initiator()
            .map_err(|e| format!("noise initiator init failed: {e}"))?;

        let mut nonce32 = [0u8; 32];
        rand::thread_rng().fill_bytes(&mut nonce32);
        let mut msg1_payload = Vec::with_capacity(34);
        pb_bytes(1, &nonce32, &mut msg1_payload);

        let mut buf = vec![0u8; MAX_NOISE_BUF];
        let n1 = hs
            .write_message(&msg1_payload, &mut buf)
            .map_err(|e| format!("noise msg1 failed: {e}"))?;
        ws.send(Message::Binary(buf[..n1].to_vec()))
            .await
            .map_err(|e| format!("noise send msg1 failed: {e}"))?;

        let msg2 = timeout(Duration::from_secs(20), async {
            while let Some(item) = ws.next().await {
                match item {
                    Ok(Message::Binary(b)) => return Ok(b),
                    Ok(Message::Text(t)) => return Ok(t.into_bytes()),
                    Ok(Message::Ping(p)) => {
                        let _ = ws.send(Message::Pong(p)).await;
                    }
                    Ok(Message::Close(_)) => return Err("ws closed during noise msg2".to_string()),
                    Err(e) => return Err(format!("ws recv msg2 failed: {e}")),
                    _ => {}
                }
            }
            Err("ws ended before noise msg2".to_string())
        })
        .await
        .map_err(|_| "noise msg2 timed out".to_string())??;

        let mut p2 = vec![0u8; MAX_NOISE_BUF];
        hs.read_message(&msg2, &mut p2)
            .map_err(|e| format!("noise read msg2 failed: {e}"))?;

        let n3 = hs
            .write_message(&[], &mut buf)
            .map_err(|e| format!("noise msg3 failed: {e}"))?;
        ws.send(Message::Binary(buf[..n3].to_vec()))
            .await
            .map_err(|e| format!("noise send msg3 failed: {e}"))?;

        let noise = hs
            .into_transport_mode()
            .map_err(|e| format!("noise transport transition failed: {e}"))?;

        Ok(NoiseConn {
            ws,
            noise,
            stream_id: 0,
            assemblies: HashMap::new(),
            reused: false,
            last_used: Instant::now(),
        })
    }
}

impl NoiseConn {
    async fn send_encrypted_frames(&mut self, svc_req: &[u8]) -> Result<(), String> {
        let frames = encode_transport_frames(svc_req)?;
        let mut enc_buf = vec![0u8; MAX_NOISE_BUF];
        for frame in frames {
            let n = self
                .noise
                .write_message(&frame, &mut enc_buf)
                .map_err(|e| format!("noise encrypt failed: {e}"))?;
            timeout(
                Duration::from_secs(15),
                self.ws.send(Message::Binary(enc_buf[..n].to_vec())),
            )
            .await
            .map_err(|_| "ws send timed out".to_string())?
            .map_err(|e| format!("ws send failed: {e}"))?;
        }
        Ok(())
    }

    pub async fn send_req(&mut self, verb: &str, path: &str, body: &[u8]) -> Result<u64, String> {
        self.send_req_with_headers(verb, path, &[], body).await
    }

    pub async fn send_req_with_headers(
        &mut self,
        verb: &str,
        path: &str,
        extra_headers: &[(&str, &str)],
        body: &[u8],
    ) -> Result<u64, String> {
        self.stream_id += 1;
        let sid = self.stream_id;
        let req_id = Uuid::new_v4().to_string();
        let mut hdrs: Vec<(&str, &str)> = Vec::with_capacity(4 + extra_headers.len());
        if verb != "GET" {
            hdrs.push(("Content-Type", "application/json"));
        }
        for &(k, v) in extra_headers {
            hdrs.push((k, v));
        }
        hdrs.push(("x-request-id", &req_id));
        hdrs.push(("x-app-id", "hatch-web"));
        hdrs.push(("Accept-Language", "en-US"));
        let svc_req = encode_http_request(sid, verb, path, &hdrs, body, true, 0);
        self.send_encrypted_frames(&svc_req).await?;
        Ok(sid)
    }

    pub async fn send_reset(&mut self, stream_id: u64) {
        let svc_req = encode_reset(stream_id, 0, "done");
        let _ = timeout(Duration::from_secs(2), self.send_encrypted_frames(&svc_req)).await;
    }

    fn process_raw_frame(&mut self, raw: &[u8], dec_buf: &mut [u8]) -> Result<Option<ServiceEvent>, String> {
        let n = self
            .noise
            .read_message(raw, dec_buf)
            .map_err(|e| format!("noise decrypt failed: {e}"))?;
        let pt = &dec_buf[..n];
        let mut chunk_id = 0u64;
        let mut chunk_idx = 0usize;
        let mut total_chunks = 1usize;
        let mut payload: &[u8] = &[];
        for (fn_num, val) in pb_parse(pt)? {
            match (fn_num, val) {
                (1, WireVal::Varint(v)) => chunk_id = v,
                (2, WireVal::Varint(v)) => chunk_idx = v as usize,
                (3, WireVal::Varint(v)) => total_chunks = v as usize,
                (4, WireVal::Bytes(b)) => payload = b,
                _ => {}
            }
        }
        if total_chunks <= 1 {
            return decode_service_response(payload).map(Some);
        }
        if chunk_idx >= total_chunks {
            return Ok(None);
        }
        let entry = self
            .assemblies
            .entry(chunk_id)
            .or_insert_with(|| (total_chunks, HashMap::with_capacity(total_chunks)));
        entry.1.insert(chunk_idx, payload.to_vec());
        if entry.1.len() == total_chunks {
            let (_, parts) = self.assemblies.remove(&chunk_id).unwrap();
            let mut full = Vec::new();
            for i in 0..total_chunks {
                if let Some(p) = parts.get(&i) {
                    full.extend_from_slice(p);
                }
            }
            return decode_service_response(&full).map(Some);
        }
        Ok(None)
    }

    /// Detect half-open WebSockets during quiet push periods via Ping/Pong while preserving any incoming Noise frame.
    pub async fn probe_alive(&mut self, wait: Duration) -> Result<Option<ServiceEvent>, String> {
        timeout(Duration::from_secs(3), self.ws.send(Message::Ping(b"ka".to_vec())))
            .await
            .map_err(|_| "ws_dead: ping send timed out".to_string())?
            .map_err(|e| format!("ws_dead: ping send failed: {e}"))?;
        let mut dec_buf = vec![0u8; MAX_NOISE_BUF];
        timeout(wait, async {
            loop {
                match self.ws.next().await {
                    Some(Ok(Message::Pong(_))) => return Ok(None),
                    Some(Ok(Message::Ping(p))) => {
                        let _ = timeout(Duration::from_secs(3), self.ws.send(Message::Pong(p))).await;
                        return Ok(None);
                    }
                    Some(Ok(Message::Binary(b))) => {
                        if let Some(ev) = self.process_raw_frame(&b, &mut dec_buf)? {
                            return Ok(Some(ev));
                        }
                    }
                    Some(Ok(Message::Text(t))) => {
                        if let Some(ev) = self.process_raw_frame(t.as_bytes(), &mut dec_buf)? {
                            return Ok(Some(ev));
                        }
                    }
                    Some(Ok(Message::Close(_))) | None => {
                        return Err("ws_dead: Noise WebSocket closed".to_string());
                    }
                    Some(Err(e)) => return Err(format!("ws_dead: {e}")),
                    _ => continue,
                }
            }
        })
        .await
        .map_err(|_| "ws_dead: ping probe timed out".to_string())?
    }

    pub async fn recv_frame(&mut self, wait: Duration) -> Result<ServiceEvent, String> {
        let mut dec_buf = vec![0u8; MAX_NOISE_BUF];
        timeout(wait, async {
            loop {
                let raw = match self.ws.next().await {
                    Some(Ok(Message::Binary(b))) => b,
                    Some(Ok(Message::Text(t))) => t.into_bytes(),
                    Some(Ok(Message::Ping(p))) => {
                        let _ = timeout(Duration::from_secs(3), self.ws.send(Message::Pong(p))).await;
                        continue;
                    }
                    Some(Ok(Message::Pong(_))) => continue,
                    Some(Ok(Message::Close(_))) | None => {
                        return Err("ws_closed: Noise WebSocket closed".to_string());
                    }
                    Some(Err(e)) => return Err(format!("ws_err: {e}")),
                    _ => continue,
                };
                if let Some(ev) = self.process_raw_frame(&raw, &mut dec_buf)? {
                    return Ok(ev);
                }
            }
        })
        .await
        .map_err(|_| "timeout".to_string())?
    }

    pub async fn request(
        &mut self,
        verb: &str,
        path: &str,
        body: &[u8],
        wait: Duration,
    ) -> Result<(u16, Vec<(String, String)>, Vec<u8>), String> {
        let sid = self.send_req(verb, path, body).await?;
        let deadline = Instant::now() + wait;
        let mut status = 0u16;
        let mut headers = Vec::new();
        let mut out = Vec::new();
        loop {
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                return Err(format!("timeout waiting for {verb} {path}"));
            }
            let ev = self.recv_frame(rem).await?;
            if ev.stream_id != sid {
                continue;
            }
            match ev.kind {
                ServiceEventKind::Response(r) => {
                    status = r.status;
                    headers = r.headers;
                    if !r.body.is_empty() {
                        out.extend_from_slice(&r.body);
                    }
                    if r.end_body {
                        return Ok((status, headers, out));
                    }
                }
                ServiceEventKind::BodyChunk(bc) => {
                    if !bc.data.is_empty() {
                        out.extend_from_slice(&bc.data);
                    }
                    if bc.end_body {
                        return Ok((status, headers, out));
                    }
                }
                ServiceEventKind::Reset(rst) => {
                    return Err(format!("stream reset ({}): {}", rst.code, rst.reason));
                }
                ServiceEventKind::Unknown => {}
            }
        }
    }

    pub async fn download_to_file(
        &mut self,
        path: &str,
        dest: &Path,
        wait: Duration,
        state: &mut DownloadState,
    ) -> Result<(u16, HashMap<String, String>, usize, String), String> {
        let resume_from = if state.bytes_written > 0 {
            Some(state.bytes_written)
        } else {
            None
        };
        let range_val = resume_from.map(|off| format!("bytes={off}-"));
        let sid = if let Some(ref rv) = range_val {
            self.send_req_with_headers("GET", path, &[("Range", rv.as_str())], &[])
                .await?
        } else {
            self.send_req("GET", path, &[]).await?
        };
        let deadline = Instant::now() + wait;
        let mut file: Option<tokio::fs::File> = None;

        loop {
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                if let Some(f) = file.as_mut() {
                    let _ = f.flush().await;
                }
                return Err(format!("timeout downloading {path}"));
            }
            let ev = match self.recv_frame(rem.min(DOWNLOAD_IDLE_TIMEOUT)).await {
                Ok(ev) => ev,
                Err(e) => {
                    if let Some(f) = file.as_mut() {
                        let _ = f.flush().await;
                    }
                    if e == "timeout" {
                        if Instant::now() >= deadline {
                            return Err(format!("timeout downloading {path}"));
                        }
                        return Err("download stream stalled (timeout)".to_string());
                    }
                    return Err(e);
                }
            };
            if ev.stream_id != sid {
                continue;
            }
            match ev.kind {
                ServiceEventKind::Response(r) => {
                    let mut resp_hdrs = HashMap::new();
                    for (k, v) in r.headers {
                        resp_hdrs.insert(k.to_ascii_lowercase(), v);
                    }
                    let mut opened_resume = false;
                    if let Some(offset) = resume_from {
                        if r.status == 206 {
                            let parsed = resp_hdrs
                                .get("content-range")
                                .and_then(|s| parse_content_range(s));
                            let etag_ok = match (state.etag.as_deref(), resp_hdrs.get("etag").map(String::as_str)) {
                                (Some(a), Some(b)) => a == b,
                                _ => true,
                            };
                            if let Some((start, _, total)) = parsed {
                                let disk_ok = tokio::fs::metadata(dest)
                                    .await
                                    .map(|m| m.len() >= offset as u64)
                                    .unwrap_or(false);
                                if start == offset && etag_ok && disk_ok {
                                    let mut f = tokio::fs::OpenOptions::new()
                                        .write(true)
                                        .open(dest)
                                        .await
                                        .map_err(|e| format!("reopen file failed: {e}"))?;
                                    f.set_len(offset as u64)
                                        .await
                                        .map_err(|e| format!("truncate resume file failed: {e}"))?;
                                    f.seek(SeekFrom::Start(offset as u64))
                                        .await
                                        .map_err(|e| format!("seek resume file failed: {e}"))?;
                                    state.status = 200;
                                    if let Some(t) = total {
                                        state.expected_total = Some(t);
                                    }
                                    if state.etag.is_none() {
                                        state.etag = resp_hdrs.get("etag").cloned();
                                    }
                                    if !state.headers.contains_key("content-type") {
                                        if let Some(ct) = resp_hdrs.get("content-type") {
                                            state.headers.insert("content-type".to_string(), ct.clone());
                                        }
                                    }
                                    file = Some(f);
                                    opened_resume = true;
                                }
                            }
                            if !opened_resume {
                                self.send_reset(sid).await;
                                state.reset();
                                return Err("download range mismatch".to_string());
                            }
                        } else if r.status == 416 {
                            if state.expected_total == Some(offset) && offset > 0 {
                                return Ok(state.finalize_ok());
                            }
                            state.reset();
                            return Err("download range not satisfiable".to_string());
                        }
                    }
                    if !opened_resume {
                        state.reset();
                        state.status = r.status;
                        state.etag = resp_hdrs.get("etag").cloned();
                        state.expected_total = resp_hdrs
                            .get("content-length")
                            .and_then(|s| s.trim().parse::<usize>().ok());
                        state.headers = resp_hdrs;
                        let f = tokio::fs::File::create(dest)
                            .await
                            .map_err(|e| format!("create file failed: {e}"))?;
                        file = Some(f);
                    }
                    if !r.body.is_empty() {
                        if let Some(f) = file.as_mut() {
                            f.write_all(&r.body)
                                .await
                                .map_err(|e| format!("write failed: {e}"))?;
                        }
                        state.hasher.update(&r.body);
                        state.bytes_written += r.body.len();
                    }
                    if r.end_body {
                        if let Some(f) = file.as_mut() {
                            f.flush().await.map_err(|e| format!("flush failed: {e}"))?;
                        }
                        if state.status == 200 {
                            if let Some(exp) = state.expected_total {
                                if state.bytes_written < exp {
                                    return Err(format!(
                                        "truncated download ({}/{})",
                                        state.bytes_written, exp
                                    ));
                                }
                            }
                        }
                        return Ok(state.finalize_ok());
                    }
                }
                ServiceEventKind::BodyChunk(bc) => {
                    if !bc.data.is_empty() {
                        if let Some(f) = file.as_mut() {
                            f.write_all(&bc.data)
                                .await
                                .map_err(|e| format!("write failed: {e}"))?;
                        }
                        state.hasher.update(&bc.data);
                        state.bytes_written += bc.data.len();
                    }
                    if bc.end_body {
                        if let Some(f) = file.as_mut() {
                            f.flush().await.map_err(|e| format!("flush failed: {e}"))?;
                        }
                        if state.status == 200 {
                            if let Some(exp) = state.expected_total {
                                if state.bytes_written < exp {
                                    return Err(format!(
                                        "truncated download ({}/{})",
                                        state.bytes_written, exp
                                    ));
                                }
                            }
                        }
                        return Ok(state.finalize_ok());
                    }
                }
                ServiceEventKind::Reset(rst) => {
                    if let Some(f) = file.as_mut() {
                        let _ = f.flush().await;
                    }
                    return Err(format!("download stream reset ({}): {}", rst.code, rst.reason));
                }
                ServiceEventKind::Unknown => {}
            }
        }
    }

    pub async fn open_subscribe(
        &mut self,
        session_id: &str,
        wait: Duration,
    ) -> Result<Option<(u64, String)>, String> {
        let body = serde_json::json!({ "session_id": session_id }).to_string();
        let sid = self.send_req("POST", "/chat/subscribe", body.as_bytes()).await?;
        let deadline = Instant::now() + wait;
        let mut buf = String::new();
        loop {
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                return Ok(None);
            }
            let ev = self.recv_frame(rem).await?;
            if ev.stream_id != sid {
                continue;
            }
            match ev.kind {
                ServiceEventKind::Response(r) => {
                    if r.status != 200 {
                        if !r.end_body {
                            let d_end = Instant::now() + Duration::from_secs(2);
                            while Instant::now() < d_end {
                                if let Ok(dev) = self.recv_frame(Duration::from_secs(1)).await {
                                    if dev.stream_id == sid {
                                        match dev.kind {
                                            ServiceEventKind::BodyChunk(bc) if bc.end_body => break,
                                            ServiceEventKind::Reset(_) => break,
                                            _ => {}
                                        }
                                    }
                                } else {
                                    break;
                                }
                            }
                        }
                        return Ok(None);
                    }
                    if !r.body.is_empty() {
                        buf.push_str(&String::from_utf8_lossy(&r.body));
                    }
                    return Ok(Some((sid, buf)));
                }
                ServiceEventKind::Reset(_) => return Ok(None),
                _ => {}
            }
        }
    }

    pub async fn close(mut self) {
        let _ = timeout(Duration::from_secs(2), self.ws.close(None)).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_pool_key_includes_proxy_credentials() {
        let p1 = ProxyConfig {
            server: "http://gw.example.com:8080".into(),
            username: "sess-a".into(),
            password: "pw1".into(),
        };
        let p2 = ProxyConfig {
            server: "http://gw.example.com:8080".into(),
            username: "sess-b".into(),
            password: "pw1".into(),
        };
        let p3 = ProxyConfig {
            server: "http://gw.example.com:8080".into(),
            username: "sess-a".into(),
            password: "pw2".into(),
        };
        assert_ne!(pool_key("acc1", Some(&p1)), pool_key("acc1", Some(&p2)));
        assert_ne!(pool_key("acc1", Some(&p1)), pool_key("acc1", Some(&p3)));
        assert_eq!(pool_key("acc1", Some(&p1)), pool_key("acc1", Some(&p1)));
        assert_ne!(pool_key("acc1", Some(&p1)), pool_key("acc1", None));
    }

    #[test]
    fn test_shard_index_spreads_accounts_across_shards() {
        let mut used = std::collections::HashSet::new();
        for i in 0..1000 {
            let idx = shard_index(&format!("acc_{i:06}"));
            assert!(idx < POOL_SHARDS);
            used.insert(idx);
        }
        assert!(used.len() >= POOL_SHARDS / 2);
    }

    #[test]
    fn test_parse_content_range() {
        assert_eq!(
            parse_content_range("bytes 0-1023/14714051"),
            Some((0, 1023, Some(14714051)))
        );
        assert_eq!(
            parse_content_range("bytes 4096-8191/*"),
            Some((4096, 8191, None))
        );
        assert_eq!(parse_content_range("bytes 100-50/200"), None);
        assert_eq!(parse_content_range("items 0-10/20"), None);
        assert_eq!(parse_content_range(""), None);
    }
}
