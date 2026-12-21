//! Minimal protobuf wire codec for hatch.noise.* and NoiseTransportFrame.

use rand::RngCore;

pub fn enc_varint(mut n: u64, out: &mut Vec<u8>) {
    loop {
        let b = (n & 0x7F) as u8;
        n >>= 7;
        if n != 0 {
            out.push(b | 0x80);
        } else {
            out.push(b);
            break;
        }
    }
}

pub fn dec_varint(buf: &[u8], pos: &mut usize) -> Result<u64, String> {
    let mut val: u64 = 0;
    let mut shift: u32 = 0;
    while *pos < buf.len() {
        let b = buf[*pos];
        *pos += 1;
        val |= ((b & 0x7F) as u64) << shift;
        if (b & 0x80) == 0 {
            return Ok(val);
        }
        shift += 7;
        if shift >= 64 {
            return Err("varint overflow".into());
        }
    }
    Err("truncated varint".into())
}

pub fn pb_varint(field: u32, val: u64, out: &mut Vec<u8>) {
    enc_varint(((field as u64) << 3) | 0, out);
    enc_varint(val, out);
}

pub fn pb_bytes(field: u32, data: &[u8], out: &mut Vec<u8>) {
    enc_varint(((field as u64) << 3) | 2, out);
    enc_varint(data.len() as u64, out);
    out.extend_from_slice(data);
}

#[derive(Debug)]
pub enum WireVal<'a> {
    Varint(u64),
    Bytes(&'a [u8]),
}

pub fn pb_parse(buf: &[u8]) -> Result<Vec<(u32, WireVal<'_>)>, String> {
    let mut pos = 0usize;
    let mut fields = Vec::new();
    while pos < buf.len() {
        let tag = dec_varint(buf, &mut pos)?;
        let fn_num = (tag >> 3) as u32;
        let wt = (tag & 7) as u32;
        match wt {
            0 => {
                let v = dec_varint(buf, &mut pos)?;
                fields.push((fn_num, WireVal::Varint(v)));
            }
            2 => {
                let ln = dec_varint(buf, &mut pos)? as usize;
                if pos + ln > buf.len() {
                    return Err("truncated protobuf bytes".into());
                }
                fields.push((fn_num, WireVal::Bytes(&buf[pos..pos + ln])));
                pos += ln;
            }
            5 => {
                if pos + 4 > buf.len() {
                    return Err("truncated fixed32".into());
                }
                fields.push((fn_num, WireVal::Bytes(&buf[pos..pos + 4])));
                pos += 4;
            }
            1 => {
                if pos + 8 > buf.len() {
                    return Err("truncated fixed64".into());
                }
                fields.push((fn_num, WireVal::Bytes(&buf[pos..pos + 8])));
                pos += 8;
            }
            _ => return Err(format!("unsupported wire type {wt}")),
        }
    }
    Ok(fields)
}

pub fn encode_transport_frames(service_req: &[u8]) -> Result<Vec<Vec<u8>>, String> {
    let mut cid_bytes = [0u8; 8];
    rand::thread_rng().fill_bytes(&mut cid_bytes);
    let chunk_id = u64::from_le_bytes(cid_bytes);
    const MAX_CHUNK: usize = 65489;
    let total = (service_req.len() + MAX_CHUNK - 1).max(1) / MAX_CHUNK;
    if total > 256 {
        return Err(format!("Noise payload too large ({} bytes)", service_req.len()));
    }
    let mut frames = Vec::with_capacity(total);
    for idx in 0..total {
        let start = idx * MAX_CHUNK;
        let end = ((idx + 1) * MAX_CHUNK).min(service_req.len());
        let mut f = Vec::with_capacity((end - start) + 32);
        pb_varint(1, chunk_id, &mut f);
        pb_varint(2, idx as u64, &mut f);
        pb_varint(3, total as u64, &mut f);
        pb_bytes(4, &service_req[start..end], &mut f);
        frames.push(f);
    }
    Ok(frames)
}

pub fn encode_http_request(
    stream_id: u64,
    verb: &str,
    path: &str,
    headers: &[(&str, &str)],
    body: &[u8],
    end_body: bool,
    service: u64,
) -> Vec<u8> {
    let mut app_req = Vec::with_capacity(body.len() + 128);
    pb_bytes(1, verb.as_bytes(), &mut app_req);
    pb_bytes(2, path.as_bytes(), &mut app_req);
    for (k, v) in headers {
        let mut hdr = Vec::with_capacity(k.len() + v.len() + 8);
        pb_bytes(1, k.as_bytes(), &mut hdr);
        pb_bytes(2, v.as_bytes(), &mut hdr);
        pb_bytes(3, &hdr, &mut app_req);
    }
    if !body.is_empty() {
        pb_bytes(4, body, &mut app_req);
    }
    if end_body {
        pb_varint(5, 1, &mut app_req);
    }
    let mut svc_frame = Vec::with_capacity(app_req.len() + 16);
    pb_varint(1, stream_id, &mut svc_frame);
    pb_bytes(2, &app_req, &mut svc_frame);

    let mut svc_req = Vec::with_capacity(svc_frame.len() + 16);
    if service != 0 {
        pb_varint(1, service, &mut svc_req);
    }
    pb_bytes(2, &svc_frame, &mut svc_req);
    svc_req
}

pub fn encode_reset(stream_id: u64, code: u64, reason: &str) -> Vec<u8> {
    let mut rst = Vec::with_capacity(reason.len() + 16);
    pb_varint(1, code, &mut rst);
    pb_bytes(2, reason.as_bytes(), &mut rst);
    let mut svc_frame = Vec::with_capacity(rst.len() + 16);
    pb_varint(1, stream_id, &mut svc_frame);
    pb_bytes(5, &rst, &mut svc_frame);
    let mut svc_req = Vec::with_capacity(svc_frame.len() + 8);
    pb_bytes(2, &svc_frame, &mut svc_req);
    svc_req
}

#[derive(Debug)]
pub struct AppResponse {
    pub status: u16,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
    pub end_body: bool,
}

#[derive(Debug)]
pub struct BodyChunk {
    pub data: Vec<u8>,
    pub end_body: bool,
}

#[derive(Debug)]
pub struct ResetFrame {
    pub code: u64,
    pub reason: String,
}

#[derive(Debug)]
pub enum ServiceEventKind {
    Response(AppResponse),
    BodyChunk(BodyChunk),
    Reset(ResetFrame),
    Unknown,
}

#[derive(Debug)]
pub struct ServiceEvent {
    pub stream_id: u64,
    pub kind: ServiceEventKind,
}

pub fn decode_service_response(raw: &[u8]) -> Result<ServiceEvent, String> {
    let mut payload: &[u8] = &[];
    for (fn_num, val) in pb_parse(raw)? {
        if fn_num == 1 {
            if let WireVal::Bytes(b) = val {
                payload = b;
            }
        }
    }
    let mut stream_id = 0u64;
    let mut kind = ServiceEventKind::Unknown;
    for (fn_num, val) in pb_parse(payload)? {
        match (fn_num, val) {
            (1, WireVal::Varint(v)) => stream_id = v,
            (3, WireVal::Bytes(b)) => {
                let mut status = 0u16;
                let mut headers = Vec::new();
                let mut body = Vec::new();
                let mut end_body = false;
                for (rfn, rval) in pb_parse(b)? {
                    match (rfn, rval) {
                        (1, WireVal::Varint(v)) => status = v as u16,
                        (2, WireVal::Bytes(hb)) => {
                            let mut hk = String::new();
                            let mut hv = String::new();
                            for (hfn, hval) in pb_parse(hb)? {
                                if let WireVal::Bytes(s) = hval {
                                    if hfn == 1 {
                                        hk = String::from_utf8_lossy(s).into_owned();
                                    } else if hfn == 2 {
                                        hv = String::from_utf8_lossy(s).into_owned();
                                    }
                                }
                            }
                            headers.push((hk, hv));
                        }
                        (3, WireVal::Bytes(bb)) => body = bb.to_vec(),
                        (4, WireVal::Varint(v)) => end_body = v != 0,
                        _ => {}
                    }
                }
                kind = ServiceEventKind::Response(AppResponse {
                    status,
                    headers,
                    body,
                    end_body,
                });
            }
            (4, WireVal::Bytes(b)) => {
                let mut data = Vec::new();
                let mut end_body = false;
                for (bfn, bval) in pb_parse(b)? {
                    match (bfn, bval) {
                        (1, WireVal::Bytes(db)) => data = db.to_vec(),
                        (2, WireVal::Varint(v)) => end_body = v != 0,
                        _ => {}
                    }
                }
                kind = ServiceEventKind::BodyChunk(BodyChunk { data, end_body });
            }
            (5, WireVal::Bytes(b)) => {
                let mut code = 0u64;
                let mut reason = String::new();
                for (rfn, rval) in pb_parse(b)? {
                    match (rfn, rval) {
                        (1, WireVal::Varint(v)) => code = v,
                        (2, WireVal::Bytes(rb)) => reason = String::from_utf8_lossy(rb).into_owned(),
                        _ => {}
                    }
                }
                kind = ServiceEventKind::Reset(ResetFrame { code, reason });
            }
            _ => {}
        }
    }
    Ok(ServiceEvent { stream_id, kind })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_chunking_and_decode_roundtrip() {
        let req = encode_http_request(7, "POST", "/chat/stream", &[("x-app-id", "hatch-web")], &vec![b'A'; 140_000], true, 0);
        let frames = encode_transport_frames(&req).unwrap();
        assert_eq!(frames.len(), 3);

        let mut hdr = Vec::new();
        pb_bytes(1, b"Content-Type", &mut hdr);
        pb_bytes(2, b"image/webp", &mut hdr);
        let mut app_resp = Vec::new();
        pb_varint(1, 200, &mut app_resp);
        pb_bytes(2, &hdr, &mut app_resp);
        pb_bytes(3, b"WEBP", &mut app_resp);
        pb_varint(4, 1, &mut app_resp);
        let mut svc_frame = Vec::new();
        pb_varint(1, 42, &mut svc_frame);
        pb_bytes(3, &app_resp, &mut svc_frame);
        let mut raw = Vec::new();
        pb_bytes(1, &svc_frame, &mut raw);

        let ev = decode_service_response(&raw).unwrap();
        assert_eq!(ev.stream_id, 42);
        match ev.kind {
            ServiceEventKind::Response(r) => {
                assert_eq!(r.status, 200);
                assert_eq!(r.body, b"WEBP");
                assert!(r.end_body);
            }
            _ => panic!("expected response"),
        }
    }
}

