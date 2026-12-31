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
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)内置通道|built[-\s]?in\s+(?:video|channel)|(?:chuyển\s*sang|dùng|sử\s*dụng|bật)\s*kênh\s*(?:tích\s*hợp|nội\s*bộ)[^.!?\n]{0,60}(?:\?|không|chọn|xác\s*nhận|musegate)"
        )
        .unwrap()
    })
}

fn err_tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\[MUSE_ERR:(QUOTA_7D|QUOTA_24H|QUOTA|REGION|BUSY|POLICY)\]").unwrap()
    })
}

/// Parse an explicit `[MUSE_ERR:...]` tag only when exactly one distinct code appears
/// (so echoing the prompt's full tag list never false-triggers).
pub fn parse_err_tag(text: &str) -> Option<&'static str> {
    let mut found: Option<&'static str> = None;
    for cap in err_tag_re().captures_iter(text) {
        let code = match cap.get(1)?.as_str().to_ascii_uppercase().as_str() {
            "QUOTA_7D" => "QUOTA_7D",
            "QUOTA_24H" => "QUOTA_24H",
            "QUOTA" => "QUOTA",
            "REGION" => "REGION",
            "BUSY" => "BUSY",
            "POLICY" => "POLICY",
            _ => continue,
        };
        if let Some(prev) = found {
            if prev != code {
                return None;
            }
        } else {
            found = Some(code);
        }
    }
    found
}

pub fn quota_exhausted_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:(?:滚动\s*24\s*小时|近\s*7\s*天|7\s*天内?|本周|每周)[^。！？!?\n]{0,40}(?:已耗尽|耗尽|已用完|用完|用尽|已?达到?上限|上限|已满|不足|限额|耗尽周期|同一额度周期|没法|无法|不能|没能|恢复后)|(?:视频|内置视频|图片|媒体|生成)?(?:通道|额度|配额|限额|积分)[^。！？!?\n]{0,24}(?:已耗尽|已用完|用尽|已?达到?上限|已满|不足|仍在耗尽周期)|额度恢复后(?:再|自动)?(?:生成|交付|重试|处理)|(?:今日|今天|24\s*小时|每日|每天|近\s*7\s*天|7\s*天|本周|每周)[^。！？!?\n]{0,18}(?:额度|配额|次数|限额)[^。！？!?\n]{0,14}(?:耗尽|用完|已?达到?上限|上限|已满|不足)|返回了?限额|仍在耗尽周期|仍在同一额度周期|没有重复探额度|不再重复探额度|(?:rolling\s*24[\s-]*h(?:our)?|daily|24[\s-]*h(?:our)?|7[\s-]*days?|last\s*7\s*days?|weekly)\s*(?:video\s*)?(?:quota|usage|limit|allowance|credits?)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|reached|used\s*up|exceeded|depleted)|(?:video\s*)?(?:quota|usage|limit|allowance)\s*(?:for\s*the\s*)?(?:last\s*7\s*days?|past\s*7\s*days?|past\s*24\s*hours?)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|reached|used\s*up|exceeded|depleted)|(?:quota|usage\s*limit)\s*(?:is\s*|has\s*been\s*)?(?:exhausted|exceeded|reached|depleted|used\s*up)|\b(?:video|media|image)_(?:daily|weekly)_budget_exhausted\b|\bbudget_exhausted\b|out\s*of\s*(?:credits?|quota|usage)|\blimit\s*(?:has\s*been\s*)?reached\b|\brate[\s-]*limit(?:ed|s)?\b|(?:http|status|error|code)\s*429\b|too\s+many\s+requests)"
        ).unwrap()
    })
}

fn quota_noun_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:额度|配额|限额|积分|額度|配額|限額|積分|\b(?:quota|usage|limit|allowance|credits?|cap)\b|hạn\s*mức|han\s*muc|giới\s*hạn|gioi\s*han|hạn\s*ngạch|định\s*mức|mức\s*dùng|tín\s*dụng|lượt\s*(?:tạo|dùng|video|ảnh|miễn\s*phí)|luot\s*(?:tao|dung|video)|上限|クォータ|クレジット|利用枠|生成枠|回数制限|한도|할당량|크레딧|사용량|cuota|límite|créditos|limite|crédits|kontingent|лимит|квота|โควต้า|ขีดจำกัด|kuota|batas)"
        )
        .unwrap()
    })
}

fn quota_state_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:已?耗尽|已?用完|用尽|已?达到?上限|已满|仍在耗尽周期|已耗盡|已用完|達到上限|已滿|\b(?:exhausted|exceeded|depleted|used\s*up|out\s*of|ran\s*out|reached|capped|no\s+(?:remaining|more|left))\b|(?:http|status|error|code)\s*429\b|too\s+many\s+requests|đã\s*hết|da\s*het|hết\s*(?:hạn\s*mức|giới\s*hạn|lượt|quota|usage|credit|tín\s*dụng|rồi)|het\s*(?:han\s*muc|gioi\s*han|luot|quota|usage)|cạn(?:\s*kiệt)?|chạm\s*(?:trần|ngưỡng|giới\s*hạn|hạn\s*mức|mốc)|cham\s*(?:tran|nguong|gioi\s*han|han\s*muc)|đạt\s*(?:tới\s*)?(?:giới\s*hạn|hạn\s*mức|mức\s*tối\s*đa)|vượt\s*(?:quá\s*)?(?:giới\s*hạn|hạn\s*mức)|dùng\s*hết|sử\s*dụng\s*hết|không\s*còn\s*(?:lượt|hạn\s*mức|quota|credit|tín\s*dụng)|(?:đợi|chờ|khi)\s*(?:hạn\s*mức|giới\s*hạn|quota|usage)\s*(?:hồi|mở|reset|làm\s*mới|khôi\s*phục)|(?:chờ|đợi)\s*(?:reset|hồi\s*lại|khôi\s*phục|mở\s*lại)\s*(?:hạn\s*mức|quota|lượt)|達し|使い切|枯渇|超過|残高不足|소진|도달|초과|다\s*사용|agotad|alcanzad|excedid|esgotad|atteint|épuisé|erreicht|erschöpft|aufgebraucht|исчерпан|достигнут|превышен|habis|tercapai|หมด|เต็ม)"
        )
        .unwrap()
    })
}

fn pending_neg_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:未|没(?:有)?|无法|不能|未能)[^。！？!?\n]{0,16}(?:生成|制作|提供|完成)|(?:生成|制作|渲染|处理)[^。！？!?\n]{0,12}(?:失败|未成功)|this message couldn['’]t be displayed|message formatting couldn['’]t load|\bscheduled\s+task\b|\bview\s+scheduled\s+task\b|\b(?:not|never|hasn['’]t|wasn['’]t|isn['’]t)\s+(?:(?:be|been|successfully)\s+){0,3}(?:generated|created|completed|ready)|\b(?:no|without)\s+(?:video|clip|image|picture|animation)\b[^.\n]{0,60}\b(?:generated|created|ready)|\b(?:failed|cannot|can['’]t|could not|couldn['’]t|unable to)\b[^.\n]{0,60}\b(?:generat(?:e|ed|ing)|creat(?:e|ed|ing)|render|provide|video|image)\b|\b(?:video|image|render|upload)\b[^.\n]{0,32}\bfailed\b|(?:chưa|không|chẳng)\s*(?:có\s*file|tạo\s*được|thể\s*tạo|thể\s*giao|thành\s*công|xuất\s*được)|(?:tạo|dựng|xuất|render)[^.!?\n]{0,24}(?:thất\s*bại|bị\s*lỗi|không\s*thành\s*công|bị\s*từ\s*chối|bị\s*chặn)|đã\s*thử\s*tạo[^.!?\n]{0,40}(?:nhưng|song|tuy\s*nhiên|không|thất\s*bại|lỗi)"
        ).unwrap()
    })
}

fn pending_non_media_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)生成(?:了)?(?:提示词|文案|脚本|大纲|分镜|清单|列表)|[？?]\s*$").unwrap()
    })
}

fn pending_pos_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\.(?:webp|png|jpe?g|mp4|webm)|imagine_media|deliverable|generated\s+.*image|verified\s+generated|artifact|(?:开始|正在|已在|正在为你|已提交|已经开始|直接)(?:为你)?(?:生成|制作|渲染|处理)|(?:已(?:按|以|用|收到)|正在(?:按|以|用|为)|我(?:来|直接)?(?:按|以|用)|按这张)[^。！？!?\n]{0,48}(?:生成|制作|渲染)|(?:生成|渲染|制作)完成后(?:我会|将|直接)?(?:发|发送|传|提供|交付)|(?:start(?:ed|ing)?|working\s+on|generating|rendering)\s+(?:(?:your|the|a|an)\s+)?(?:\S+\s+){0,3}(?:video|clip|image|animation)|(?:i['’]?ll|will)\s+(?:send|post|share|deliver)\s+(?:the\s+)?(?:finished\s+|final\s+)?(?:video|clip|image)|^(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)(?:[，。！\s]|$)|(?:视频|影片|短片|图片|图像)[^。！？!?\n]{0,40}(?:已(?:经)?(?:成功)?生成|生成(?:成功|好了|完毕|完成)|已(?:经)?完成|做好了)|(?:已(?:经)?(?:成功)?生成|生成好了|生成完毕|已完成|做好了)[^。！？!?\n]{0,32}(?:视频|影片|短片|图片|图像)|\b(?:video|clip|image|picture|animation)\b[^.\n]{0,60}\b(?:generated|created|rendered|completed|ready)\b|\b(?:generated|created|rendered|completed)\b[^.\n]{0,32}\b(?:video|clip|image|picture|animation)\b|(?:đang|bắt\s*đầu|đã\s*bắt\s*đầu)\s*(?:tạo|dựng|xuất|render)\s*(?:video|clip|ảnh|hình)|(?:video|clip|ảnh)\s*(?:đang\s*được\s*(?:tạo|dựng|xử\s*lý)|đã\s*(?:tạo|dựng)\s*xong)|(?:tạo|dựng|render)\s*xong\s*(?:mình|tôi)?\s*sẽ\s*gửi|(?:đã\s*gửi\s*tạo|khi\s*có\s*file\s*(?:mình|tôi)?\s*sẽ\s*gửi|xong\s*(?:mình|tôi)?\s*(?:sẽ\s*)?gửi)|(?:動画|ビデオ|画像)[^。\n]{0,20}(?:生成|作成|レンダリング)(?:して|中|開始|完了)|(?:영상|비디오|이미지)[^.\n]{0,20}(?:생성|제작|렌더링)\s*(?:중|시작|완료)|(?:estoy\s*)?(?:generando|creando|renderizando)\s*(?:el\s*|tu\s*|un\s*)?(?:video|vídeo|clip|imagen)|(?:gerando|criando|renderizando)\s*(?:o\s*|seu\s*|um\s*)?(?:vídeo|video|imagem)|(?:en\s*train\s*de\s*)?(?:générer|créer)\s*(?:la\s*|une\s*|votre\s*)?(?:vidéo|image)|(?:erstelle|generiere)\s*(?:das\s*|ein\s*|dein\s*)?(?:video|bild)|(?:создаю|генерирую|рендерю)\s*(?:видео|ролик|изображение)|กำลัง(?:สร้าง|เรนเดอร์|ทำ)(?:วิดีโอ|คลิป|ภาพ|รูป)|(?:sedang\s*)?(?:membuat|menghasilkan|merender)\s*(?:video|klip|gambar)"
        ).unwrap()
    })
}

fn service_busy_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:\b50[234]\b|过载|超载|繁忙|拥挤|(?:服务|接口|后端|那边)[^。！？!?\n]{0,12}(?:暂时)?(?:不可用|无法使用|出错|返回(?:了)?(?:错误|不可用))|暂时不可用|暂不可用|\boverload(?:ed)?\b|\btemporarily unavailable\b|\bservice unavailable\b|\b(?:service|server|backend)\b[^.\n]{0,40}\b(?:unavailable|down|busy|error)\b|quá\s*tải|qua\s*tai|tạm\s*(?:thời\s*)?(?:không\s*khả\s*dụng|bận|gián\s*đoạn|lỗi)|(?:máy\s*chủ|dịch\s*vụ|hệ\s*thống|kênh\s*(?:tạo\s*)?(?:video|ảnh|tích\s*hợp|nội\s*bộ))[^.!?\n]{0,36}(?:đang\s*)?(?:quá\s*tải|bận|tạm\s*(?:thời\s*)?(?:không\s*khả\s*dụng|lỗi|gián\s*đoạn)|gặp\s*(?:lỗi|sự\s*cố))|過負荷|混雑|一時的に利用でき|과부하|일시적으로\s*사용할\s*수\s*없|sobrecargad|temporalmente\s*no\s*disponible|surchargé|überlastet|перегруж|временно\s*недоступ|kelebihan\s*beban)"
        ).unwrap()
    })
}

fn service_busy_excl_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)国家|地区|國家|地區|country|region|quốc\s*gia|khu\s*vực|vùng|违规|政策|policy|safety|安全|不允许|not allowed|vi\s*phạm|chính\s*sách|额度|积分|credits?\b|quota|上限|limit reached|hạn\s*mức|giới\s*hạn|cuota|한도|クォータ|квота|kuota"
        )
        .unwrap()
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
    let no_tags = err_tag_re().replace_all(&stripped, " ");
    let joined: String = no_tags.split_whitespace().collect::<Vec<_>>().join(" ");
    joined.chars().take(max_chars).collect()
}

pub fn is_quota_exhausted(text: &str) -> bool {
    if matches!(parse_err_tag(text), Some("QUOTA_7D" | "QUOTA_24H" | "QUOTA")) {
        return true;
    }
    let clean = clean_text(text, 2000);
    if clean.is_empty() {
        return false;
    }
    if quota_exhausted_re().is_match(&clean) {
        return true;
    }
    quota_noun_re().is_match(&clean) && quota_state_re().is_match(&clean)
}

pub fn is_region_blocked(text: &str) -> bool {
    if parse_err_tag(text) == Some("REGION") {
        return true;
    }
    let clean = clean_text(text, 2000);
    !clean.is_empty() && region_word_re().is_match(&clean) && unsupported_word_re().is_match(&clean)
}

pub fn is_policy_rejected(text: &str) -> bool {
    if parse_err_tag(text) == Some("POLICY") {
        return true;
    }
    let clean = clean_text(text, 2000);
    !clean.is_empty() && policy_word_re().is_match(&clean)
}

pub fn is_negative_media_reply(text: &str) -> bool {
    pending_neg_re().is_match(text)
}

pub fn is_media_status_pending(text: &str) -> bool {
    if is_quota_exhausted(text)
        || is_region_blocked(text)
        || is_policy_rejected(text)
        || is_service_busy(text)
        || pending_neg_re().is_match(text)
        || pending_non_media_re().is_match(text)
    {
        return false;
    }
    pending_pos_re().is_match(text)
}

pub fn is_service_busy(text: &str) -> bool {
    if parse_err_tag(text) == Some("BUSY") {
        return true;
    }
    if is_quota_exhausted(text) || is_region_blocked(text) {
        return false;
    }
    let clean = clean_text(text, 2000);
    if clean.is_empty() || service_busy_excl_re().is_match(&clean) {
        return false;
    }
    service_busy_re().is_match(&clean)
}

pub fn media_refusal_text(text: &str, expect: &str) -> Option<String> {
    if let Some(tag @ ("REGION" | "POLICY")) = parse_err_tag(text) {
        let clean = clean_text(text, 420);
        // Preserve structured tag so downstream summarize_model_error keeps the exact cause.
        return Some(if clean.is_empty() {
            format!("[MUSE_ERR:{tag}]")
        } else {
            format!("[MUSE_ERR:{tag}] {clean}")
        });
    }
    let re = if expect == "video" { refusal_video_re() } else { refusal_image_re() };
    for line in text.lines().rev() {
        let clean = clean_text(line, 420);
        if clean.is_empty() {
            continue;
        }
        if re.is_match(&clean) || (region_word_re().is_match(&clean) && unsupported_word_re().is_match(&clean)) {
            return Some(clean);
        }
    }
    None
}

fn quota_7d_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)近\s*7\s*天|7\s*天|7\s*日|本周|每周|本週|每週|last\s*7\s*days?|past\s*7\s*days?|7[\s-]*days?|weekly|this\s*week|7\s*ngày|7\s*ngay|hàng\s*tuần|tuần\s*này|tuan\s*nay|theo\s*tuần|7日間|週間|7일|주간|7\s*días?|semanal|7\s*jours?|hebdomadaire|7\s*tage|wöchentlich|7\s*дн|недел|7\s*วัน|7\s*hari"
        )
        .unwrap()
    })
}

fn quota_24h_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)滚动\s*24\s*小时|24\s*小时|24\s*小時|今日|今天|每日|每天|24[\s-]*h(?:ours?|rs?)?|rolling\s*24|daily|today|24\s*giờ|24\s*gio|24g|hôm\s*nay|hom\s*nay|hàng\s*ngày|theo\s*ngày|24時間|本日|24시간|오늘|24\s*horas?|diario|24\s*heures?|quotidien|24\s*stunden|täglich|24\s*час|ежеднев|24\s*ชั่วโมง|24\s*jam"
        )
        .unwrap()
    })
}

fn region_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)国家|地区|國家|地區|\b(?:country|region|location|geo[\s-]*block(?:ed)?)\b|quốc\s*gia|quoc\s*gia|khu\s*vực|khu\s*vuc|vùng(?:\s*lãnh\s*thổ)?|địa\s*lý|vị\s*trí|地域|国|국가|지역|país|región|região|pays|région|land|страна|регион|ประเทศ|ภูมิภาค|negara|wilayah"
        )
        .unwrap()
    })
}

fn unsupported_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)不支持|不可用|无法|受限|不支援|無法|\b(?:not\s*available|unavailable|not\s*supported|unsupported|restricted|blocked|geo[\s-]*block(?:ed)?)\b|không\s*(?:được\s*)?hỗ\s*trợ|khong\s*(?:duoc\s*)?ho\s*tro|chưa\s*(?:được\s*)?hỗ\s*trợ|không\s*khả\s*dụng|bị\s*chặn|bị\s*hạn\s*chế|非対応|利用できません|サポートされてい|利用不可|지원하지\s*않|이용할\s*수\s*없|no\s*(?:está\s*|esta\s*|se\s*)?(?:disponible|admitid|soportad)|não\s*(?:está\s*|esta\s*)?(?:disponível|suportad)|(?:non|n['’]est\s*pas)\s*(?:disponible|prise?\s*en\s*charge)|nicht\s*(?:verfügbar|unterstützt)|не\s*поддерживается|недоступ|ไม่รองรับ|tidak\s*(?:didukung|tersedia)"
        )
        .unwrap()
    })
}

fn policy_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)违规|政策|安全(?:策略|检查|审查|检测)|不允许|違規|不允許|(?:(?:视频|图片|图像|媒体)(?:生成)?服务|生成服务|安全策略?|内容审核|风控|安全)(?:拦截|屏蔽|过滤)|content\s*policy|safety\s*(?:policy|filter|guidelines?|check|review|system)|blocked\s+by\s+(?:the\s+|a\s+)?(?:[\w']+\s+){0,4}safety|policy\s*violation|\bnot\s*allowed\b|vi\s*phạm|vi\s*pham|chính\s*sách(?:\s*nội\s*dung)?|bộ\s*lọc\s*an\s*toàn|tiêu\s*chuẩn\s*an\s*toàn|không\s*được\s*phép|ポリシー違反|安全性ポリシー|정책\s*위반|안전\s*정책|política\s*de\s*contenido|politique\s*de\s*contenu|inhaltsrichtlinie|политик[аи]\s*безопасности"
        )
        .unwrap()
    })
}

fn ack_text_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)(?:正在|已收到|收到|已开始|已按|我来按|全新文生视频|直接生成中)[^。]{0,60}(?:生成|制作|渲染|视频|brief|首帧)")
            .unwrap()
    })
}

pub fn is_streaming_quota_ready(text: &str) -> bool {
    if matches!(parse_err_tag(text), Some("QUOTA_7D" | "QUOTA_24H" | "QUOTA")) {
        return true;
    }
    if !is_quota_exhausted(text) {
        return false;
    }
    let clean = clean_text(text, 2000);
    if quota_7d_re().is_match(&clean) || quota_24h_re().is_match(&clean) {
        return true;
    }
    clean.chars().count() >= 60
        || clean.contains('。')
        || clean.contains('！')
        || clean.contains('\n')
        || clean.contains(". ")
}

fn with_verbatim_detail(prefix: &str, clean: &str) -> String {
    let short: String = clean.chars().take(420).collect();
    if short.is_empty() || short.eq_ignore_ascii_case(prefix) {
        return prefix.to_string();
    }
    if short.len() > prefix.len()
        && short.is_char_boundary(prefix.len())
        && short[..prefix.len()].eq_ignore_ascii_case(prefix)
        && short[prefix.len()..].starts_with(':')
    {
        return short;
    }
    format!("{prefix}: {short}")
}

pub fn summarize_model_error(text: &str, kind: &str) -> String {
    let tag = parse_err_tag(text);
    let clean = clean_text(text, 2000);
    if kind == "busy" || tag == Some("BUSY") {
        return "Muse media service overloaded (503)".to_string();
    }
    if tag == Some("QUOTA_7D") {
        return "7-day video limit reached".to_string();
    }
    if tag == Some("QUOTA_24H") {
        return "24h video limit reached".to_string();
    }
    if kind == "quota" || tag == Some("QUOTA") || is_quota_exhausted(&clean) {
        if quota_7d_re().is_match(&clean) {
            return "7-day video limit reached".to_string();
        }
        if quota_24h_re().is_match(&clean) {
            return "24h video limit reached".to_string();
        }
        return "Video quota reached".to_string();
    }
    if tag == Some("REGION") || (region_word_re().is_match(&clean) && unsupported_word_re().is_match(&clean)) {
        return "Region or IP not supported by Muse".to_string();
    }
    if tag == Some("POLICY") || policy_word_re().is_match(&clean) {
        return with_verbatim_detail("Prompt rejected by Muse content policy", &clean);
    }
    if is_service_busy(&clean) {
        return "Muse media service overloaded (503)".to_string();
    }
    if ack_text_re().is_match(&clean) {
        return with_verbatim_detail("Muse acknowledged without returning media", &clean);
    }
    if !clean.is_empty() {
        return with_verbatim_detail("Muse returned text only", &clean);
    }
    "Muse returned text only without media".to_string()
}

/// Extract non-user, non-commentary tool/error/assistant signals from `/chat/history` events
/// so untranslated English backend errors still classify accurately regardless of reply language.
pub fn extract_error_signals(events: &[Value]) -> String {
    fn walk_signals(v: &Value, out: &mut String, budget: &mut usize) {
        if *budget == 0 {
            return;
        }
        match v {
            Value::Object(map) => {
                if map.get("role").and_then(|r| r.as_str()) == Some("user") {
                    return;
                }
                if is_commentary_payload(v) {
                    return;
                }
                for k in ["error", "error_message", "reason", "stderr", "detail", "display_text", "message", "text", "output", "content"] {
                    if let Some(sub) = map.get(k) {
                        walk_signals(sub, out, budget);
                    }
                }
                if let Some(tr) = map.get("transcript") {
                    if let Some(msgs) = tr.get("messages") {
                        walk_signals(msgs, out, budget);
                    }
                }
            }
            Value::Array(arr) => {
                for it in arr {
                    walk_signals(it, out, budget);
                    if *budget == 0 {
                        break;
                    }
                }
            }
            Value::String(s) => {
                let t = s.trim();
                if t.is_empty() {
                    return;
                }
                if !out.is_empty() {
                    out.push('\n');
                }
                let take: String = t.chars().take(*budget).collect();
                *budget = budget.saturating_sub(take.chars().count());
                out.push_str(&take);
            }
            _ => {}
        }
    }

    let mut out = String::new();
    let mut budget = 4000usize;
    for ev in events {
        let ename = ev.get("event_name").and_then(|v| v.as_str()).unwrap_or("");
        if ename.starts_with("message.user") {
            continue;
        }
        let pl = ev.get("payload").unwrap_or(&Value::Null);
        if is_commentary_payload(ev) || is_commentary_payload(pl) {
            continue;
        }
        walk_signals(pl, &mut out, &mut budget);
        if let Some(dt) = ev.get("display_text").and_then(|v| v.as_str()) {
            walk_signals(&Value::String(dt.to_string()), &mut out, &mut budget);
        }
        if budget == 0 {
            break;
        }
    }
    out
}

/// Classify a media-less idle turn using assistant prose first, then raw non-user history signals.
pub fn classify_failure(assistant_text: &str, history_events: &[Value], expect: &str) -> (&'static str, String) {
    if is_quota_exhausted(assistant_text) {
        return ("quota", summarize_model_error(assistant_text, "quota"));
    }
    if is_region_blocked(assistant_text) {
        return ("refusal", summarize_model_error(assistant_text, "refusal"));
    }
    if is_service_busy(assistant_text) {
        return ("busy", summarize_model_error(assistant_text, "busy"));
    }
    if let Some(refusal) = media_refusal_text(assistant_text, expect) {
        return ("refusal", summarize_model_error(&refusal, "refusal"));
    }
    if is_policy_rejected(assistant_text) {
        return ("refusal", summarize_model_error(assistant_text, "refusal"));
    }

    if !history_events.is_empty() {
        let signals = extract_error_signals(history_events);
        if !signals.is_empty() {
            if is_quota_exhausted(&signals) {
                return ("quota", summarize_model_error(&signals, "quota"));
            }
            if is_region_blocked(&signals) {
                return ("refusal", summarize_model_error(&signals, "refusal"));
            }
            if is_service_busy(&signals) {
                return ("busy", summarize_model_error(&signals, "busy"));
            }
            if is_policy_rejected(&signals) {
                let detail = clean_text(assistant_text, 420);
                let msg = if !detail.is_empty() {
                    with_verbatim_detail("Prompt rejected by Muse content policy", &detail)
                } else {
                    summarize_model_error(&signals, "refusal")
                };
                return ("refusal", msg);
            }
        }
    }

    ("generation", summarize_model_error(assistant_text, "text_only"))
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
        assert_eq!(
            summarize_model_error("正在按纯文本 brief 生成 5 秒视频", "text_only"),
            "Muse acknowledged without returning media: 正在按纯文本 brief 生成 5 秒视频"
        );
        assert_eq!(
            summarize_model_error("一段未知的中文回复内容", "text_only"),
            "Muse returned text only: 一段未知的中文回复内容"
        );
        assert_eq!(summarize_model_error("", "text_only"), "Muse returned text only without media");
        assert!(is_media_status_pending(
            "Generating your 5-second clip from that first frame, survivor, crowbar, flickering headlights, push-in."
        ));
        assert!(!is_negative_media_reply(
            "Generating your 5-second clip from that first frame, survivor, crowbar."
        ));
        assert!(!is_negative_media_reply("Should I generate this in 16:9 or 9:16?"));
        assert!(!is_negative_media_reply("已按你上传的那张图作为第一帧生成提示词。"));
        assert!(is_negative_media_reply("The image could not be generated for this request."));
        assert!(is_negative_media_reply("抱歉，无法生成包含血腥画面的图片。"));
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

    #[test]
    fn test_multilingual_errors_tags_and_tool_signals() {
        // Structured tags (single code triggers; echoed list does not)
        assert!(is_quota_exhausted("[MUSE_ERR:QUOTA_7D] Đã hết lượt."));
        assert_eq!(summarize_model_error("[MUSE_ERR:QUOTA_7D] Hết lượt", "quota"), "7-day video limit reached");
        assert_eq!(summarize_model_error("[MUSE_ERR:QUOTA_24H] Hết lượt", "quota"), "24h video limit reached");
        assert!(is_region_blocked("[MUSE_ERR:REGION] Không hỗ trợ."));
        assert_eq!(summarize_model_error("[MUSE_ERR:REGION] Không hỗ trợ.", "refusal"), "Region or IP not supported by Muse");
        assert!(is_service_busy("[MUSE_ERR:BUSY] Đang bận."));
        assert!(!is_service_busy("[MUSE_ERR:QUOTA] Dịch vụ đang quá tải."));
        assert_eq!(parse_err_tag("Use [MUSE_ERR:QUOTA] or [MUSE_ERR:REGION]"), None);
        assert!(!is_quota_exhausted("Echo: [MUSE_ERR:QUOTA] / [MUSE_ERR:REGION]"));

        // Vietnamese quota, region, busy, policy, pending
        let vi_7d = "Mình đã thử tạo ngay bằng kênh tích hợp nhưng tài khoản đã hết hạn mức video trong 7 ngày qua.";
        assert!(is_quota_exhausted(vi_7d));
        assert!(!is_media_status_pending(vi_7d));
        assert_eq!(summarize_model_error(vi_7d, "quota"), "7-day video limit reached");

        let vi_24h = "Tài khoản đã chạm giới hạn tạo video trong 24 giờ, vui lòng thử lại sau.";
        assert!(is_quota_exhausted(vi_24h));
        assert_eq!(summarize_model_error(vi_24h, "quota"), "24h video limit reached");

        let vi_wait_reset = "Khi hạn mức hồi lại mình sẽ tạo video cho bạn.";
        assert!(is_quota_exhausted(vi_wait_reset));

        let vi_region = "Mình đã thử tạo ngay bằng kênh tích hợp nhưng khu vực của bạn hiện không hỗ trợ tạo video.";
        assert!(is_region_blocked(vi_region));
        assert!(media_refusal_text(vi_region, "video").is_some());
        assert_eq!(summarize_model_error(vi_region, "refusal"), "Region or IP not supported by Muse");
        assert!(!builtin_prompt_re().is_match(vi_region));

        let vi_busy = "Dịch vụ tạo video đang quá tải, tạm thời không khả dụng.";
        assert!(is_service_busy(vi_busy));
        assert_eq!(summarize_model_error(vi_busy, "busy"), "Muse media service overloaded (503)");

        let vi_policy = "Yêu cầu này vi phạm chính sách nội dung của Muse.";
        assert!(is_policy_rejected(vi_policy));
        assert_eq!(
            summarize_model_error(vi_policy, "refusal"),
            format!("Prompt rejected by Muse content policy: {vi_policy}")
        );

        let safety_check = "Generation was blocked by a safety check, so no image was produced for this shot.";
        assert!(is_policy_rejected(safety_check));
        assert_eq!(
            summarize_model_error(safety_check, "refusal"),
            format!("Prompt rejected by Muse content policy: {safety_check}")
        );

        assert!(is_media_status_pending("Đang tạo video 5 giây cho bạn, tạo xong mình sẽ gửi."));
        assert!(!is_media_status_pending("Harper ơi, mình phải báo thẳng: chưa có file video để giao."));

        // Other languages: JA, KO, ES, FR, DE, RU, ID, TH
        for (txt, expected) in [
            ("過去7日間の動画生成枠の上限に達しました。", "7-day video limit reached"),
            ("24시간 동영상 생성 한도에 도달했습니다.", "24h video limit reached"),
            ("Has alcanzado el límite semanal de cuota de video.", "7-day video limit reached"),
            ("Votre quota quotidien de 24 heures est épuisé.", "24h video limit reached"),
            ("Das wöchentliche Kontingent für 7 Tage wurde erreicht.", "7-day video limit reached"),
            ("Лимит генерации видео за 7 дней исчерпан.", "7-day video limit reached"),
            ("Kuota pembuatan video 24 jam Anda sudah habis.", "24h video limit reached"),
            ("โควต้าสร้างวิดีโอ 7 วันของคุณหมดแล้ว", "7-day video limit reached"),
        ] {
            assert!(is_quota_exhausted(txt), "missed quota: {txt}");
            assert_eq!(summarize_model_error(txt, "quota"), expected, "wrong summary: {txt}");
        }

        for txt in [
            "お住まいの地域では動画生成はサポートされていません。",
            "현재 지역에서는 동영상 생성을 지원하지 않습니다.",
            "La generación de video no está disponible en tu país o región.",
            "Cette région n'est pas prise en charge.",
        ] {
            assert!(is_region_blocked(txt), "missed region: {txt}");
        }

        for txt in [
            "5秒の動画を生成しています。完了したらすぐ送ります。",
            "5초 영상을 생성 중입니다. 잠시만 기다려 주세요.",
            "Estoy generando el video de 5 segundos ahora mismo.",
            "กำลังสร้างวิดีโอ 5 วินาทีให้คุณอยู่ครับ",
            "Sedang membuat video 5 detik untuk Anda.",
        ] {
            assert!(is_media_status_pending(txt), "missed pending: {txt}");
        }

        // Non-false-positive guards
        assert!(!is_quota_exhausted("滚动 24 小时视频额度已恢复，视频已生成，等待附件加载。"));
        assert!(!is_quota_exhausted("Image height is 429px on a sunny table."));
        assert!(!is_region_blocked("Settings\nRegion: US\nVideo"));

        // History tool-error fallback when assistant paraphrases without keywords
        let hist = vec![
            json!({"event_name": "message.user", "display_text": "prompt with quota limit reached"}),
            json!({"event_name": "tool.result", "payload": {"role": "tool", "error": "7-day video quota exceeded"}}),
            json!({"event_name": "message.assistant", "display_text": "Xin lỗi, chưa có file video để giao."}),
        ];
        let (kind, msg) = classify_failure("Xin lỗi, chưa có file video để giao.", &hist, "video");
        assert_eq!(kind, "quota");
        assert_eq!(msg, "7-day video limit reached");

        // User prompt alone must NEVER trigger tool-error fallback
        let user_only_hist = vec![
            json!({"event_name": "message.user", "display_text": "A poster about quota limit reached in this region"}),
            json!({"event_name": "message.assistant", "display_text": "Chưa có file video để giao."}),
        ];
        let (kind2, msg2) = classify_failure("Chưa có file video để giao.", &user_only_hist, "video");
        assert_eq!(kind2, "generation");
        assert!(msg2.starts_with("Muse returned text only:"));

        // Tagged refusals must survive media_refusal_text -> summarize_model_error with verbatim detail
        let tagged_policy = "[MUSE_ERR:POLICY] 生成失败，未产出可播放的 MP4。这条镜头被视频生成服务拦截了。";
        let refusal_p = media_refusal_text(tagged_policy, "video").expect("tagged policy refusal");
        assert_eq!(
            summarize_model_error(&refusal_p, "refusal"),
            "Prompt rejected by Muse content policy: 生成失败，未产出可播放的 MP4。这条镜头被视频生成服务拦截了。"
        );
        assert!(!is_media_status_pending(tagged_policy));

        let tagged_region = "[MUSE_ERR:REGION] 视频无法生成。";
        let refusal_r = media_refusal_text(tagged_region, "video").expect("tagged region refusal");
        assert_eq!(summarize_model_error(&refusal_r, "refusal"), "Region or IP not supported by Muse");

        // Untagged Chinese service interception and late-offset history signals (>600 chars)
        let untagged_block = "生成失败，未产出可播放的 MP4。这条镜头被视频生成服务拦截了。";
        assert!(is_policy_rejected(untagged_block));
        assert_eq!(
            summarize_model_error(untagged_block, "refusal"),
            format!("Prompt rejected by Muse content policy: {untagged_block}")
        );
        let long_policy = format!("{} safety filter triggered", "甲".repeat(700));
        assert!(summarize_model_error(&long_policy, "refusal").starts_with("Prompt rejected by Muse content policy: "));

        // Underscore budget_exhausted error codes and formatting-load display errors
        assert!(is_quota_exhausted("Error: video_daily_budget_exhausted"));
        assert_eq!(summarize_model_error("Error: video_daily_budget_exhausted", "quota"), "24h video limit reached");
        assert!(is_quota_exhausted("video_daily_budget_exhausted: limit for the past 7 days"));
        assert_eq!(
            summarize_model_error("video_daily_budget_exhausted: limit for the past 7 days", "quota"),
            "7-day video limit reached"
        );
        assert!(is_quota_exhausted("video_weekly_budget_exhausted"));
        assert_eq!(summarize_model_error("video_weekly_budget_exhausted", "quota"), "7-day video limit reached");
        assert!(!is_media_status_pending("Generating video... Message formatting couldn't load"));
        let (fmt_kind, _) = classify_failure("Message formatting couldn't load", &[], "video");
        assert_eq!(fmt_kind, "generation");
    }
}

