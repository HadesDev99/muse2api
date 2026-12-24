//! Media candidate extraction and assistant text classification (quota, busy, pending, refusal).

use std::collections::HashSet;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;

pub const VIDEO_EXTS: &[&str] = &[".mp4", ".webm", ".mov"];
pub const IMAGE_EXTS: &[&str] = &[".webp", ".png", ".jpg", ".jpeg", ".gif"];

#[derive(Clone, Debug)]
pub struct Candidate {
    pub path: String,
    pub mime: String,
    pub w: u32,
    pub h: u32,
}

fn ws_path_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"(?:sandbox://|https?://[^\s)"']+/(?:media|fs)/raw/)?workspace/[^\s)"'>]+"#).unwrap()
    })
}

pub fn builtin_prompt_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)内置通道|built[-\s]?in\s+(?:video|channel)").unwrap())
}

pub fn quota_exhausted_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:(?:滚动\s*24\s*小时|近\s*7\s*天|7\s*天内?|本周|每周)[^。！？!?\n]{0,40}(?:已耗尽|耗尽|已用完|用完|用尽|已?达到?上限|上限|已满|不足|限额|耗尽周期|同一额度周期|没法|无法|不能|没能|恢复后)|(?:视频|内置视频|图片|媒体|生成)?(?:通道|额度|配额|限额|积分)[^。！？!?\n]{0,24}(?:已耗尽|已用完|用尽|已?达到?上限|已满|不足|仍在耗尽周期)|额度恢复后(?:再|自动)?(?:生成|交付|重试|处理)|(?:今日|今天|24\s*小时|每日|每天|近\s*7\s*天|7\s*天|本周|每周)[^。！？!?\n]{0,18}(?:额度|配额|次数|限额)[^。！？!?\n]{0,14}(?:耗尽|用完|已?达到?上限|上限|已满|不足)|返回了?限额|仍在耗尽周期|仍在同一额度周期|没有重复探额度|不再重复探额度|(?:rolling\s*24[\s-]*h(?:our)?|daily|24[\s-]*h(?:our)?|7[\s-]*days?|last\s*7\s*days?|weekly)\s*(?:video\s*)?(?:quota|limit|allowance|credits?)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|reached|used\s*up|exceeded|depleted)|(?:video\s*)?(?:quota|limit|allowance)\s*(?:for\s*the\s*)?(?:last\s*7\s*days?|past\s*7\s*days?|past\s*24\s*hours?)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|reached|used\s*up|exceeded|depleted)|quota\s*(?:is\s*|has\s*been\s*)?(?:exhausted|exceeded|reached|depleted|used\s*up)|out\s*of\s*(?:credits?|quota)|\blimit\s*(?:has\s*been\s*)?reached\b)"
        ).unwrap()
    })
}

fn pending_neg_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:未|没(?:有)?|无法|不能|未能)[^。！？!?\n]{0,16}(?:生成|制作|提供|完成)|(?:生成|制作|渲染|处理)[^。！？!?\n]{0,12}(?:失败|未成功)|生成(?:了)?(?:提示词|文案|脚本|大纲|清单|列表)|[？?]\s*$|\b(?:not|never|hasn['’]t|wasn['’]t|isn['’]t)\s+(?:(?:be|been|successfully)\s+){0,3}(?:generated|created|completed|ready)|\b(?:no|without)\s+(?:video|clip|image|picture|animation)\b[^.\n]{0,60}\b(?:generated|created|ready)|\b(?:failed|cannot|can['’]t|could not|couldn['’]t|unable to)\b[^.\n]{0,60}\b(?:generat(?:e|ed|ing)|creat(?:e|ed|ing)|render|provide|video|image)\b|\b(?:video|image|render|upload)\b[^.\n]{0,32}\bfailed\b"
        ).unwrap()
    })
}

fn pending_pos_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\.(?:webp|png|jpe?g|mp4|webm)|imagine_media|deliverable|generated\s+.*image|verified\s+generated|artifact|(?:开始|正在|已在|正在为你|已提交|已经开始|直接)(?:为你)?(?:生成|制作|渲染|处理)|(?:已(?:按|以|用|收到)|正在(?:按|以|用|为)|我(?:来|直接)?(?:按|以|用)|按这张)[^。！？!?\n]{0,48}(?:生成|制作|渲染)|(?:生成|渲染|制作)完成后(?:我会|将|直接)?(?:发|发送|传|提供|交付)|(?:start(?:ed|ing)?|working\s+on|generating|rendering)\s+(?:your\s+|the\s+)?(?:video|clip|image|animation)|(?:i['’]?ll|will)\s+(?:send|post|share|deliver)\s+(?:the\s+)?(?:finished\s+|final\s+)?(?:video|clip|image)|^(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)(?:[，。！\s]|$)|(?:视频|影片|短片|图片|图像)[^。！？!?\n]{0,40}(?:已(?:经)?(?:成功)?生成|生成(?:成功|好了|完毕|完成)|已(?:经)?完成|做好了)|(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)[^。！？!?\n]{0,32}(?:视频|影片|短片|图片|图像)|\b(?:video|clip|image|picture|animation)\b[^.\n]{0,60}\b(?:generated|created|rendered|completed|ready)\b|\b(?:generated|created|rendered|completed)\b[^.\n]{0,32}\b(?:video|clip|image|picture|animation)\b"
        ).unwrap()
    })
}

fn service_busy_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:\b50[234]\b|过载|超载|繁忙|拥挤|(?:服务|接口|后端|那边)[^。！？!?\n]{0,12}(?:暂时)?(?:不可用|无法使用|出错|返回(?:了)?(?:错误|不可用))|暂时不可用|暂不可用|\boverload(?:ed)?\b|\btemporarily unavailable\b|\bservice unavailable\b|\b(?:service|server|backend)\b[^.\n]{0,40}\b(?:unavailable|down|busy|error)\b)"
        ).unwrap()
    })
}

fn service_busy_excl_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)国家|地区|country|region|违规|政策|policy|安全|safety|不允许|not allowed|额度|积分|credits?\b|quota|上限|limit reached").unwrap()
    })
}

fn refusal_video_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)^(?:(?:没生成成|视频没生成成功|视频未生成成功|视频生成失败)[^\n]{0,240}(?:国家|地区|country|region)[^\n]{0,160}(?:不支持|不可用|无法|not available|unavailable|not supported)|(?:could not|couldn't|cannot|can't|unable to)[^\n]{0,120}video[^\n]{0,160}(?:country|region|not available|unavailable|not supported))"
        ).unwrap()
    })
}

fn refusal_image_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)^(?:图片没生成成功|图片未生成成功|图片生成失败|无法生成图片|(?:could not|couldn't|cannot|can't|unable to)[^\n]{0,120}image)").unwrap()
    })
}

fn hatch_widget_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[\[hatch_widget:[^\]]*\]\]|\[\[hatch_widge.*$").unwrap())
}

pub fn clean_text(s: &str, max_chars: usize) -> String {
    let stripped = hatch_widget_re().replace_all(s, " ");
    let joined: String = stripped.split_whitespace().collect::<Vec<_>>().join(" ");
    joined.chars().take(max_chars).collect()
}

pub fn is_quota_exhausted(text: &str) -> bool {
    let clean = clean_text(text, 2000);
    !clean.is_empty() && quota_exhausted_re().is_match(&clean)
}

pub fn is_media_status_pending(text: &str) -> bool {
    if is_quota_exhausted(text) || pending_neg_re().is_match(text) {
        return false;
    }
    pending_pos_re().is_match(text)
}

pub fn is_service_busy(text: &str) -> bool {
    let clean = clean_text(text, 2000);
    if clean.is_empty() || service_busy_excl_re().is_match(&clean) {
        return false;
    }
    service_busy_re().is_match(&clean)
}

pub fn media_refusal_text(text: &str, expect: &str) -> Option<String> {
    let re = if expect == "video" { refusal_video_re() } else { refusal_image_re() };
    for line in text.lines().rev() {
        let clean = clean_text(line, 240);
        if !clean.is_empty() && re.is_match(&clean) {
            return Some(clean);
        }
    }
    None
}

fn has_cjk(s: &str) -> bool {
    s.chars().any(|c| ('\u{3400}'..='\u{9fff}').contains(&c))
}

fn quota_7d_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)近\s*7\s*天|7\s*天|last\s*7\s*days?|7[\s-]*days?|weekly").unwrap())
}

fn quota_24h_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)滚动\s*24\s*小时|24\s*小时|24h|rolling\s*24|daily").unwrap())
}

fn region_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)国家|地区|country|region").unwrap())
}

fn unsupported_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)不支持|不可用|无法|not available|unavailable|not supported").unwrap())
}

fn policy_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)违规|政策|policy|safety|安全|不允许|not allowed").unwrap())
}

fn ack_text_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)(?:正在|已收到|收到|已开始|已按|我来按|全新文生视频|直接生成中)[^。]{0,60}(?:生成|制作|渲染|视频|brief|首帧)")
            .unwrap()
    })
}

pub fn is_streaming_quota_ready(text: &str) -> bool {
    let clean = clean_text(text, 2000);
    if clean.is_empty() || !quota_exhausted_re().is_match(&clean) {
        return false;
    }
    if quota_7d_re().is_match(&clean) || quota_24h_re().is_match(&clean) {
        return true;
    }
    clean.chars().count() >= 60
        || clean.contains('。')
        || clean.contains('！')
        || clean.contains('\n')
        || clean.contains(". ")
}

pub fn summarize_model_error(text: &str, kind: &str) -> String {
    let clean = clean_text(text, 300);
    if kind == "busy" {
        return "Muse media service overloaded (503)".to_string();
    }
    if kind == "quota" || is_quota_exhausted(&clean) {
        if quota_7d_re().is_match(&clean) {
            return "7-day video limit reached".to_string();
        }
        if quota_24h_re().is_match(&clean) {
            return "24h video limit reached".to_string();
        }
        return "Video quota reached".to_string();
    }
    if is_service_busy(&clean) {
        return "Muse media service overloaded (503)".to_string();
    }
    if region_word_re().is_match(&clean) && unsupported_word_re().is_match(&clean) {
        return "Region or IP not supported by Muse".to_string();
    }
    if policy_word_re().is_match(&clean) {
        return "Prompt rejected by Muse content policy".to_string();
    }
    if ack_text_re().is_match(&clean) {
        return "Muse acknowledged without returning media".to_string();
    }
    if !clean.is_empty() && !has_cjk(&clean) {
        let short: String = clean.chars().take(140).collect();
        return format!("Muse returned text only: {short}");
    }
    "Muse returned text only without media".to_string()
}

pub fn normalize_workspace_path(raw: &str) -> String {
    let mut s = raw.trim();
    if s.is_empty() {
        return String::new();
    }
    if let Some(rest) = s.strip_prefix("sandbox://") {
        s = rest;
    } else if let Some((_, rest)) = s.split_once("/media/raw/") {
        s = rest;
    } else if let Some((_, rest)) = s.split_once("/fs/raw/") {
        s = rest;
    }
    if let Some((before, _)) = s.split_once('?') {
        s = before;
    }
    let s = s.trim_start_matches('/');
    if s.starts_with("workspace/") {
        s.to_string()
    } else {
        String::new()
    }
}

pub fn pick_ext(mime: &str, path: &str, expect: &str) -> &'static str {
    let m = mime.to_ascii_lowercase();
    for (k, ext) in [
        ("mp4", ".mp4"),
        ("webm", ".webm"),
        ("png", ".png"),
        ("jpeg", ".jpg"),
        ("jpg", ".jpg"),
        ("webp", ".webp"),
        ("gif", ".gif"),
    ] {
        if m.contains(k) {
            return ext;
        }
    }
    let lp = path.to_ascii_lowercase();
    for ext in [".mp4", ".webm", ".png", ".jpg", ".webp"] {
        if lp.contains(ext) {
            return ext;
        }
    }
    if expect == "video" { ".mp4" } else { ".png" }
}

fn is_commentary_payload(pl: &Value) -> bool {
    if let Some(meta) = pl.get("metadata").and_then(|m| m.as_object()) {
        if meta.get("message_kind").and_then(|v| v.as_str()) == Some("commentary")
            || meta.get("recipient").and_then(|v| v.as_str()) == Some("commentary")
        {
            return true;
        }
    }
    false
}

pub fn extract_done_text(pl: &Value) -> String {
    if let Some(msgs) = pl.get("transcript").and_then(|t| t.get("messages")).and_then(|m| m.as_array()) {
        let mut parts = Vec::new();
        for m in msgs {
            if is_commentary_payload(m) {
                continue;
            }
            if let Some(arr) = m.get("content").and_then(|c| c.as_array()) {
                for c in arr {
                    if c.get("type").and_then(|t| t.as_str()) == Some("text") {
                        if let Some(t) = c.get("text").and_then(|t| t.as_str()) {
                            parts.push(t);
                        }
                    }
                }
            }
        }
        if !parts.is_empty() {
            return parts.concat().trim().to_string();
        }
    }
    pl.get("display_text")
        .or_else(|| pl.get("content"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string()
}

pub fn extract_candidates(events: &[Value], expect: &str) -> Vec<Candidate> {
    let wanted = if expect == "video" { VIDEO_EXTS } else { IMAGE_EXTS };
    let mut out = Vec::new();
    let mut seen = HashSet::new();

    fn add_cand(
        raw: &str,
        mime: &str,
        w: u32,
        h: u32,
        expect: &str,
        wanted: &[&str],
        seen: &mut HashSet<String>,
        out: &mut Vec<Candidate>,
    ) {
        let norm = normalize_workspace_path(raw);
        if norm.is_empty() || seen.contains(&norm) {
            return;
        }
        let low = norm.to_ascii_lowercase();
        if low.starts_with("workspace/user/media_library/") || low.starts_with("workspace/user/files/") {
            return;
        }
        let ext_ok = wanted.iter().any(|e| low.ends_with(e));
        let mime_ok = if expect == "video" {
            mime.to_ascii_lowercase().starts_with("video/")
        } else {
            mime.to_ascii_lowercase().starts_with("image/")
        };
        if expect == "video" {
            if (!ext_ok && !mime_ok) || IMAGE_EXTS.iter().any(|e| low.ends_with(e)) {
                return;
            }
        } else if (!ext_ok && !mime_ok) || VIDEO_EXTS.iter().any(|e| low.ends_with(e)) {
            return;
        }
        seen.insert(norm.clone());
        out.push(Candidate {
            path: norm,
            mime: mime.to_string(),
            w,
            h,
        });
    }

    fn walk(
        obj: &Value,
        fb_mime: &str,
        expect: &str,
        wanted: &[&str],
        seen: &mut HashSet<String>,
        out: &mut Vec<Candidate>,
    ) {
        match obj {
            Value::Object(map) => {
                let mime = map
                    .get("mime")
                    .or_else(|| map.get("mime_type"))
                    .or_else(|| map.get("content_type"))
                    .and_then(|v| v.as_str())
                    .unwrap_or(fb_mime);
                let w = map.get("width").or_else(|| map.get("w")).and_then(|v| v.as_u64()).unwrap_or(0) as u32;
                let h = map.get("height").or_else(|| map.get("h")).and_then(|v| v.as_u64()).unwrap_or(0) as u32;
                let mut has_primary = false;
                for k in ["path", "workspace_path", "file_path", "video_path", "src", "url"] {
                    if let Some(s) = map.get(k).and_then(|v| v.as_str()) {
                        let before = out.len();
                        add_cand(s, mime, w, h, expect, wanted, seen, out);
                        if out.len() > before {
                            has_primary = true;
                        }
                    }
                }
                if let Some(Value::Object(vars)) = map.get("variants") {
                    for (vk, vv) in vars {
                        let vkl = vk.to_ascii_lowercase();
                        if has_primary && matches!(vkl.as_str(), "thumbnail" | "preview" | "poster") {
                            continue;
                        }
                        if let Some(s) = vv.as_str() {
                            add_cand(s, mime, w, h, expect, wanted, seen, out);
                        }
                    }
                }
                for (k, v) in map {
                    if matches!(k.as_str(), "poster" | "poster_url" | "thumbnail" | "thumbnail_url" | "preview" | "variants") {
                        continue;
                    }
                    if expect == "image" && matches!(k.as_str(), "video" | "videos") {
                        continue;
                    }
                    if expect == "video" && matches!(k.as_str(), "image" | "images") {
                        continue;
                    }
                    match v {
                        Value::Object(_) | Value::Array(_) => walk(v, mime, expect, wanted, seen, out),
                        Value::String(s) if s.contains("workspace/") => {
                            for m in ws_path_re().find_iter(s) {
                                add_cand(m.as_str(), mime, w, h, expect, wanted, seen, out);
                            }
                        }
                        _ => {}
                    }
                }
            }
            Value::Array(arr) => {
                for it in arr {
                    walk(it, fb_mime, expect, wanted, seen, out);
                }
            }
            Value::String(s) if s.contains("workspace/") => {
                for m in ws_path_re().find_iter(s) {
                    add_cand(m.as_str(), fb_mime, 0, 0, expect, wanted, seen, out);
                }
            }
            _ => {}
        }
    }

    for ev in events {
        let ename = ev.get("event_name").and_then(|v| v.as_str()).unwrap_or("");
        if ename != "delta.presentation" && ename != "message.assistant" {
            continue;
        }
        let pl = ev.get("payload").unwrap_or(&Value::Null);
        if ename == "delta.presentation" {
            if let Some(data) = pl.get("data") {
                walk(data, "", expect, wanted, &mut seen, &mut out);
            }
            for k in ["video_path", "image_path", "path", "fallback_text"] {
                if let Some(s) = pl.get(k).and_then(|v| v.as_str()) {
                    if s.contains("workspace/") {
                        walk(&Value::String(s.to_string()), "", expect, wanted, &mut seen, &mut out);
                    }
                }
            }
        } else {
            let txt = ev
                .get("display_text")
                .or_else(|| pl.get("display_text"))
                .or_else(|| pl.get("content"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            if txt.contains("workspace/") {
                walk(&Value::String(txt.to_string()), "", expect, wanted, &mut seen, &mut out);
            }
            if let Some(arr) = ev.get("resources").or_else(|| pl.get("resources")).and_then(|v| v.as_array()) {
                for r in arr {
                    walk(r, "", expect, wanted, &mut seen, &mut out);
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn test_quota_pending_and_candidates() {
        assert!(is_quota_exhausted("这条仍未生成成功：近 7 天的视频额度已达上限"));
        assert!(is_quota_exhausted("Your video limit for the last 7 days has been reached."));
        assert!(is_media_status_pending("已按你刚上传的这张图作为第一帧，开始生成了，生成完成后我会直接把成品视频发到这里。"));
        assert!(is_media_status_pending("全新文生视频收到，我直接按 16:9、严格 5 秒生成夜晚日式拉面店的成品视频，不参考任何历史图片。"));
        assert!(is_media_status_pending("已按纯文本 brief 生成，不参考任何历史图片。"));
        assert!(is_media_status_pending("正在按本次上传图片为严格起始帧生成：16:9 横屏、严格 5 秒"));
        assert!(is_media_status_pending("已收到，正在以本次上传图片为第一帧生成 5 秒 16:9 图生视频。"));
        assert_eq!(clean_text("hello [[hatch_widget:abc]] world [[hatch_widge", 100), "hello world");
        assert!(!is_media_status_pending("已按你上传的那张图作为第一帧生成提示词。"));
        assert!(!is_media_status_pending("是否已按你上传的那张图作为第一帧生成？"));
        assert!(!is_media_status_pending("近 7 天的视频额度已达上限"));
        assert_eq!(summarize_model_error("这条仍未生成成功：近 7 天的视频额度已达上限", "quota"), "7-day video limit reached");
        assert_eq!(summarize_model_error("滚动 24 小时视频额度已耗尽", "quota"), "24h video limit reached");
        assert_eq!(summarize_model_error("视频服务过载（503）", "busy"), "Muse media service overloaded (503)");
        assert_eq!(summarize_model_error("视频没生成成功：你所在的国家/地区不支持视频生成", "refusal"), "Region or IP not supported by Muse");
        assert_eq!(summarize_model_error("正在按纯文本 brief 生成 5 秒视频", "text_only"), "Muse acknowledged without returning media");
        assert_eq!(summarize_model_error("一段未知的中文回复内容", "text_only"), "Muse returned text only without media");
        assert!(!is_streaming_quota_ready("未生成 MP4，视频额度已达上限"));
        assert!(is_streaming_quota_ready("未生成 MP4，视频额度已达上限（last 7 days limit）"));
        assert!(is_streaming_quota_ready("当前视频额度已用完，请稍后再试。"));

        let evs = vec![json!({
            "event_name": "delta.presentation",
            "payload": {
                "data": {
                    "images": [{"path": "sandbox://workspace/imagine_media/a.webp", "mime": "image/webp", "width": 2048, "height": 1152}],
                    "videos": [{"path": "sandbox://workspace/imagine_media/v.mp4", "poster": "sandbox://workspace/imagine_media/p.jpg", "mime": "video/mp4"}]
                }
            }
        })];
        let imgs = extract_candidates(&evs, "image");
        assert_eq!(imgs.len(), 1);
        assert_eq!(imgs[0].path, "workspace/imagine_media/a.webp");
        let vids = extract_candidates(&evs, "video");
        assert_eq!(vids.len(), 1);
        assert_eq!(vids[0].path, "workspace/imagine_media/v.mp4");
    }
}

