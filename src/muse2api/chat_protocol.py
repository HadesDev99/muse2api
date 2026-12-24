"""Structured JSON output validation + upgraded opt-in tool protocol."""
from __future__ import annotations

import json
import re
import secrets
import uuid
from typing import Any

from muse2api.schema_validator import validate_json_schema

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*([\s\S]*?)```")
_TOOL_ID_CLEAN_RE = re.compile(r"[^A-Za-z0-9_-]+")
_BARE_KEY_RE = re.compile(r'([{,]\s*)([A-Za-z_][A-Za-z0-9_-]*)(\s*:)')
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def sanitize_tool_id(raw_id: Any, prefix: str = "call") -> str:
    """Keep only [A-Za-z0-9_-] as required by Anthropic and OpenAI SDKs."""
    s = _TOOL_ID_CLEAN_RE.sub("", str(raw_id or "")).strip()
    return s if s else f"{prefix}_{uuid.uuid4().hex[:20]}"


def generate_tool_nonce() -> str:
    """Per-request random nonce to bind model tool envelopes against prompt injection."""
    return secrets.token_hex(4)


def _convert_single_quoted_strings(value: str) -> str:
    out: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    for ch in value:
        if escaped:
            out.append('\\"' if (ch == '"' and in_single) else ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            if in_single:
                out.append('\\"')
            else:
                in_double = not in_double
                out.append(ch)
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append('"')
            continue
        out.append(ch)
    return "".join(out)


def _replace_python_literals(value: str) -> str:
    out: list[str] = []
    in_str = False
    escaped = False
    tok: list[str] = []

    def flush():
        if not tok:
            return
        word = "".join(tok)
        tok.clear()
        if word == "True":
            out.append("true")
        elif word == "False":
            out.append("false")
        elif word == "None":
            out.append("null")
        else:
            out.append(word)

    for ch in value:
        if escaped:
            flush()
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            flush()
            out.append(ch)
            escaped = in_str
            continue
        if ch == '"':
            flush()
            in_str = not in_str
            out.append(ch)
            continue
        if not in_str and ch.isalpha():
            tok.append(ch)
            continue
        flush()
        out.append(ch)
    flush()
    return "".join(out)


def parse_loose_json(raw: str) -> Any | None:
    """Recover mildly malformed JSON (trailing commas, single quotes, True/False/None, bare keys)."""
    s = (raw or "").strip()
    if not s:
        return None
    s = re.sub(r"^```(?:json|javascript|js|python)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s).strip()
    # Try safer transformations before bare-key quoting so strings containing ", k: v" stay intact.
    no_trailing = _TRAILING_COMMA_RE.sub(r"\1", s)
    py_fixed = _TRAILING_COMMA_RE.sub(r"\1", _replace_python_literals(_convert_single_quoted_strings(s)))
    bare_fixed = _BARE_KEY_RE.sub(r'\1"\2"\3', py_fixed)
    for cand in (s, no_trailing, py_fixed, bare_fixed):
        try:
            return json.loads(cand)
        except Exception:
            continue
    return None


def _norm_tool_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def resolve_requested_tool_name(emitted: str, allowed_names: list[str] | set[str] | None) -> str | None:
    """Match an emitted tool name exactly, by alphanumeric norm, or unambiguous Levenshtein similarity."""
    raw = (emitted or "").strip()
    if not raw:
        return None
    allowed = [n.strip() for n in (allowed_names or ()) if isinstance(n, str) and n.strip()]
    if not allowed:
        return raw
    for orig in allowed:
        if raw == orig:
            return orig
    em_norm = _norm_tool_name(raw)
    if not em_norm:
        return None
    best_name: str | None = None
    best_score = 0.0
    second_score = 0.0
    for orig in allowed:
        req_norm = _norm_tool_name(orig)
        if not req_norm:
            continue
        if em_norm == req_norm:
            score = 0.98
        else:
            dist = _levenshtein(em_norm, req_norm)
            score = 1.0 - (dist / max(len(em_norm), len(req_norm)))
        if score > best_score:
            second_score = best_score
            best_score = score
            best_name = orig
        elif score > second_score:
            second_score = score
    if best_name is None or best_score < 0.72:
        return None
    if best_score < 0.98 and (best_score - second_score) < 0.08:
        return None
    return best_name


def validate_tool_call_args(tools: list | None, name: str, args: Any) -> list[str]:
    """Validate parsed tool call arguments against its declared JSON schema (returns error list)."""
    if not tools:
        return []
    schema = None
    for t in tools:
        if not isinstance(t, dict) or t.get("type") == "namespace":
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        if fn.get("name") == name:
            schema = fn.get("parameters") or fn.get("input_schema")
            break
    if not isinstance(schema, dict) or not schema:
        return []
    if not isinstance(args, dict):
        return [f"arguments for {name} must be an object"]
    ok, errs = validate_json_schema(args, schema)
    return [] if ok else errs


def repair_orphan_tool_messages(messages: list[dict]) -> list[dict]:
    """Sanitize tool IDs and insert synthetic empty tool_result blocks if any assistant tool_use lacks a reply."""
    if not isinstance(messages, list):
        return messages
    repaired: list[dict] = []
    pending_missing_for_next: list[str] = []
    for i, raw in enumerate(messages):
        if not isinstance(raw, dict):
            repaired.append(raw)
            continue
        msg = dict(raw)
        content = msg.get("content")
        tool_use_ids: list[str] = []
        if msg.get("role") == "assistant" and isinstance(content, list):
            new_blocks = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    nb = dict(b)
                    nb["id"] = sanitize_tool_id(nb.get("id"), prefix="toolu")
                    tool_use_ids.append(nb["id"])
                    new_blocks.append(nb)
                else:
                    new_blocks.append(b)
            msg["content"] = new_blocks
        elif msg.get("role") == "user" and isinstance(content, list):
            new_blocks = []
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    nb = dict(b)
                    nb["tool_use_id"] = sanitize_tool_id(nb.get("tool_use_id"), prefix="toolu")
                    new_blocks.append(nb)
                else:
                    new_blocks.append(b)
            if pending_missing_for_next:
                for tid in pending_missing_for_next:
                    new_blocks.append({"type": "tool_result", "tool_use_id": tid, "content": "(no output)"})
                pending_missing_for_next = []
            msg["content"] = new_blocks
        repaired.append(msg)

        if tool_use_ids:
            nxt = messages[i + 1] if i + 1 < len(messages) else None
            seen_results: set[str] = set()
            if isinstance(nxt, dict) and nxt.get("role") == "user" and isinstance(nxt.get("content"), list):
                for b in nxt["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        seen_results.add(sanitize_tool_id(b.get("tool_use_id"), prefix="toolu"))
            missing = [tid for tid in tool_use_ids if tid not in seen_results]
            if missing:
                if seen_results:
                    pending_missing_for_next = missing
                else:
                    repaired.append({
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": tid, "content": "(no output)"}
                            for tid in missing
                        ],
                    })
    return repaired


def normalize_response_format(
    response_format: Any = None,
    text_config: Any = None,
) -> dict | None:
    """Normalize OpenAI `response_format` or Responses `text.format`."""
    raw = response_format
    if raw is None and isinstance(text_config, dict):
        raw = text_config.get("format")
    if not isinstance(raw, dict):
        return None
    rtype = str(raw.get("type") or "").strip().lower()
    if rtype == "json_object":
        return {"type": "json_object"}
    if rtype == "json_schema":
        js = raw.get("json_schema") if isinstance(raw.get("json_schema"), dict) else raw
        schema = js.get("schema") if isinstance(js.get("schema"), dict) else None
        if schema is None:
            return {"type": "json_object"}
        return {
            "type": "json_schema",
            "name": str(js.get("name") or "response"),
            "schema": schema,
        }
    return None


def build_structured_output_prompt(spec: dict) -> str:
    if spec.get("type") == "json_schema" and isinstance(spec.get("schema"), dict):
        schema_txt = json.dumps(spec["schema"], ensure_ascii=False, separators=(",", ":"))
        return (
            "IMPORTANT OUTPUT FORMAT:\n"
            "Respond ONLY with a single valid JSON value (no markdown, no explanation, no surrounding text) "
            f"that strictly conforms to this JSON Schema ({spec.get('name', 'response')}):\n"
            f"{schema_txt}"
        )
    return (
        "IMPORTANT OUTPUT FORMAT:\n"
        "Respond ONLY with a single valid JSON object (no markdown, no explanation, no surrounding text)."
    )


def _extract_json_candidate(raw_text: str) -> Any:
    s = (raw_text or "").strip()
    if not s:
        raise ValueError("empty response")
    try:
        return json.loads(s)
    except Exception:
        pass
    for m in _FENCE_RE.finditer(s):
        inner = m.group(1).strip()
        if not inner:
            continue
        try:
            return json.loads(inner)
        except Exception:
            continue
    dec = json.JSONDecoder()
    idx = 0
    while idx < len(s):
        start_obj = s.find("{", idx)
        start_arr = s.find("[", idx)
        starts = [i for i in (start_obj, start_arr) if i >= 0]
        if not starts:
            break
        start = min(starts)
        try:
            obj, _end = dec.raw_decode(s[start:])
            return obj
        except Exception:
            idx = start + 1
    raise ValueError("response is not valid JSON")


def extract_and_validate_json(raw_text: str, spec: dict) -> tuple[bool, str | None, list[str]]:
    try:
        parsed = _extract_json_candidate(raw_text)
    except Exception as exc:
        return False, None, [f"Invalid JSON: {exc}"]

    if spec.get("type") == "json_object" and not isinstance(parsed, dict):
        return False, None, [f"Expected a JSON object, got {type(parsed).__name__}"]

    if spec.get("type") == "json_schema" and isinstance(spec.get("schema"), dict):
        ok, errs = validate_json_schema(parsed, spec["schema"])
        if not ok:
            return False, None, errs

    return True, json.dumps(parsed, ensure_ascii=False), []


def build_repair_prompt(errors: list[str], attempt: int, max_attempts: int = 2) -> str:
    err_lines = "\n".join(f"- {e}" for e in errors[:6])
    return (
        f"[REPAIR {attempt}/{max_attempts}]\n"
        "Your previous output did not satisfy the required format/schema:\n"
        f"{err_lines}\n"
        "Return ONLY the corrected valid JSON with no extra text or markdown."
    )


def normalize_tool_choice(tool_choice: Any) -> tuple[str, str | None]:
    if tool_choice is None:
        return "auto", None
    if isinstance(tool_choice, str):
        tc = tool_choice.strip().lower()
        if tc in ("none", "auto", "required"):
            return tc, None
        if tc == "any":
            return "required", None
        return "auto", None
    if isinstance(tool_choice, dict):
        t = str(tool_choice.get("type") or "").strip().lower()
        if t in ("none", "auto"):
            return t, None
        if t in ("required", "any"):
            return "required", None
        if t == "function":
            fn = tool_choice.get("function")
            name = fn.get("name") if isinstance(fn, dict) else tool_choice.get("name")
            if isinstance(name, str) and name.strip():
                return "named", name.strip()
        if t == "tool" and isinstance(tool_choice.get("name"), str):
            return "named", tool_choice["name"].strip()
    return "auto", None


def tool_names_from_tools(tools: list | None) -> list[str]:
    names: list[str] = []
    for t in tools or ():
        if not isinstance(t, dict) or t.get("type") == "namespace":
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = fn.get("name")
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


def build_upgraded_tools_prompt(
    tools: list | None,
    tool_choice: Any = None,
    parallel_tool_calls: bool | None = True,
    nonce: str | None = None,
) -> str:
    mode, forced_name = normalize_tool_choice(tool_choice)
    if not tools or mode == "none":
        return ""
    lines = []
    for t in tools:
        if not isinstance(t, dict) or t.get("type") == "namespace":
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = fn.get("name")
        if not name:
            continue
        if mode == "named" and forced_name and name != forced_name:
            continue
        desc = fn.get("description") or ""
        params = fn.get("parameters") or fn.get("input_schema") or {}
        schema_txt = json.dumps(params, ensure_ascii=False, separators=(",", ":")) if params else "{}"
        entry = f"- name: {json.dumps(name, ensure_ascii=False)}"
        if desc:
            entry += f", description: {json.dumps(desc, ensure_ascii=False)}"
        entry += f", args_schema: {schema_txt}"
        lines.append(entry)
    if not lines:
        return ""

    parallel_note = (
        "You may include multiple independent items in \"ops\"."
        if parallel_tool_calls is not False
        else "Include AT MOST ONE item in \"ops\"."
    )
    nonce_field = f',"_nonce":{json.dumps(nonce)}' if nonce else ""
    if mode == "required":
        shape_lines = f'1) {{"mode":"op"{nonce_field},"ops":[{{"name":"<operation_name>","args":{{...}}}}]}}'
        choice_note = 'You MUST emit at least one operation in "ops".'
    elif mode == "named" and forced_name:
        forced_json = json.dumps(forced_name, ensure_ascii=False)
        shape_lines = f'1) {{"mode":"op"{nonce_field},"ops":[{{"name":{forced_json},"args":{{...}}}}]}}'
        choice_note = f'You MUST emit operation {forced_json} in "ops".'
    else:
        shape_lines = (
            f'1) {{"mode":"op"{nonce_field},"ops":[{{"name":"<operation_name>","args":{{...}}}}]}}\n'
            '2) {"mode":"reply","text":"<direct answer if no operation is needed>"}'
        )
        choice_note = (
            'Prefer {"mode":"op",...} whenever an available operation applies; '
            'otherwise respond with {"mode":"reply","text":"..."}.'
        )

    return (
        "Task: Convert the conversation above into a single JSON object representing the next step "
        "for our downstream application. You do NOT need to execute local shell, file, or web actions "
        "yourself; emit them via \"mode\":\"op\" for the downstream app. "
        "Exception: if the user asks to generate or edit an image or video and none of the operations "
        "below are dedicated image or video generation tools, do NOT use shell or code tools to fake "
        "or refuse it; generate the media directly using your own built-in image/video generator first, "
        "then return {\"mode\":\"reply\",\"text\":\"...\"}.\n\n"
        "Available operations for the downstream app:\n"
        + "\n".join(lines)
        + "\n\nIMPORTANT OUTPUT FORMAT: Respond ONLY with a single valid JSON object "
        "(no markdown fences, no commentary) matching:\n"
        + shape_lines
        + f"\n{choice_note} {parallel_note}"
        + (f' Copy "_nonce":{json.dumps(nonce)} verbatim.' if nonce else "")
    )


def _make_call(name: str, args: Any) -> dict:
    if not isinstance(args, str):
        args = json.dumps(args if args is not None else {}, ensure_ascii=False)
    return {
        "id": "call_" + uuid.uuid4().hex[:20],
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


def _looks_like_envelope(s: str) -> bool:
    st = s.lstrip()
    tool_markers = ('"mode"', '"ops"', '"tool_call', '"tool_calls"', '"type"', '"arguments"')
    if st.startswith("{"):
        return any(m in st for m in tool_markers)
    if st.startswith("["):
        return any(m in st for m in ('"name"', '"tool"', '"function"', '"arguments"'))
    if "```" in st and any(m in st for m in ('"mode"', '"ops"', '"tool_call', '"type"', '"arguments"')):
        return True
    return False


def _is_tool_envelope_obj(obj: Any, allowed: set[str]) -> bool:
    if isinstance(obj, dict):
        if obj.get("mode") in ("reply", "op") or isinstance(obj.get("ops"), list):
            return True
        etype = obj.get("type")
        if etype in ("final", "tool_call", "tool_calls"):
            return True
        name = obj.get("name") or obj.get("tool") or obj.get("function")
        if isinstance(name, str) and name.strip():
            return (not allowed) or (name.strip() in allowed)
        return False
    if isinstance(obj, list) and obj:
        for item in obj:
            if not isinstance(item, dict):
                return False
            name = item.get("name") or item.get("tool") or item.get("function")
            if not isinstance(name, str) or not name.strip():
                return False
            if allowed and name.strip() not in allowed:
                return False
        return True
    return False


def _iter_json_candidates(raw_text: str):
    s = (raw_text or "").strip()
    if not s:
        return
    try:
        yield json.loads(s)
        return
    except Exception:
        pass
    loose = parse_loose_json(s)
    if loose is not None:
        yield loose
        return
    for m in _FENCE_RE.finditer(s):
        inner = m.group(1).strip()
        if not inner:
            continue
        parsed_inner = parse_loose_json(inner)
        if parsed_inner is not None:
            yield parsed_inner
            continue
    dec = json.JSONDecoder()
    idx = 0
    while idx < len(s):
        start_obj = s.find("{", idx)
        start_arr = s.find("[", idx)
        starts = [i for i in (start_obj, start_arr) if i >= 0]
        if not starts:
            break
        start = min(starts)
        try:
            obj, end = dec.raw_decode(s[start:])
            yield obj
            idx = start + max(1, end)
        except Exception:
            idx = start + 1


def parse_upgraded_tool_response(
    raw_text: str,
    allowed_names: list[str] | None = None,
    tool_choice: Any = None,
    parallel_tool_calls: bool | None = True,
    *,
    expected_nonce: str | None = None,
    tools: list | None = None,
    errors_out: list[str] | None = None,
) -> tuple[list[dict] | None, str, bool]:
    """Parse upgraded tool envelope; returns (tool_calls, text_content, malformed)."""
    mode, forced_name = normalize_tool_choice(tool_choice)
    s = (raw_text or "").strip()
    if not s:
        return None, "", (mode in ("required", "named"))

    allowed_list = [forced_name] if (mode == "named" and forced_name) else list(allowed_names or ())
    allowed = set(allowed_list)

    obj: Any = None
    matched = False
    for cand in _iter_json_candidates(s):
        if _is_tool_envelope_obj(cand, allowed):
            obj = cand
            matched = True
            break
        # Also allow fuzzy tool name match on bare single-call objects
        if isinstance(cand, dict) and allowed_list:
            em = cand.get("name") or cand.get("tool") or cand.get("function")
            if isinstance(em, str) and resolve_requested_tool_name(em, allowed_list):
                obj = cand
                matched = True
                break

    if not matched:
        if _looks_like_envelope(s):
            if errors_out is not None:
                errors_out.append("Output looked like a JSON tool envelope but could not be parsed.")
            return None, "", True
        if mode in ("required", "named"):
            return None, s, True
        return None, s, False

    if isinstance(obj, dict) and (obj.get("mode") == "reply" or obj.get("type") == "final"):
        if mode in ("required", "named"):
            return None, "", True
        reply_text = obj.get("text")
        if reply_text is None:
            reply_text = obj.get("content")
        return None, str(reply_text or ""), False

    # Prompt-injection guard: reject envelopes carrying a wrong _nonce.
    if expected_nonce and isinstance(obj, dict) and "_nonce" in obj:
        if str(obj.get("_nonce") or "") != expected_nonce:
            return None, s, (mode in ("required", "named"))

    raw_calls: list[Any] = []
    if isinstance(obj, dict) and obj.get("mode") == "op":
        if isinstance(obj.get("ops"), list):
            raw_calls = obj["ops"]
        elif obj.get("name"):
            raw_calls = [obj]
    elif isinstance(obj, dict) and isinstance(obj.get("ops"), list):
        raw_calls = obj["ops"]
    elif isinstance(obj, dict) and obj.get("type") == "tool_calls" and isinstance(obj.get("calls"), list):
        raw_calls = obj["calls"]
    elif isinstance(obj, dict) and obj.get("type") == "tool_call":
        raw_calls = [obj]
    elif isinstance(obj, list):
        raw_calls = obj
    elif isinstance(obj, dict) and (obj.get("name") or obj.get("tool") or obj.get("function")):
        raw_calls = [obj]
    else:
        if _looks_like_envelope(s):
            return None, "", True
        return None, s, (mode in ("required", "named"))

    calls: list[dict] = []
    schema_errs: list[str] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        if expected_nonce and "_nonce" in item and str(item.get("_nonce") or "") != expected_nonce:
            return None, s, (mode in ("required", "named"))
        raw_name = item.get("name") or item.get("tool") or item.get("function")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        resolved = resolve_requested_tool_name(raw_name, allowed_list) if allowed_list else raw_name.strip()
        if not resolved:
            schema_errs.append(f"Unknown tool name: {raw_name.strip()}")
            continue
        args = item.get("arguments")
        if args is None:
            args = item.get("parameters") if item.get("parameters") is not None else (item.get("args") or {})
        if isinstance(args, str):
            parsed_args = parse_loose_json(args)
            if isinstance(parsed_args, dict):
                args = parsed_args
        if isinstance(args, dict):
            if expected_nonce and "_nonce" in args and str(args.get("_nonce") or "") != expected_nonce:
                return None, s, (mode in ("required", "named"))
            if "_nonce" in args:
                args = {k: v for k, v in args.items() if k != "_nonce"}
        if tools:
            errs = validate_tool_call_args(tools, resolved, args)
            if errs:
                schema_errs.extend(errs)
                continue
        calls.append(_make_call(resolved, args))

    if not calls:
        if errors_out is not None and schema_errs:
            errors_out.extend(schema_errs)
        return None, "", True

    if parallel_tool_calls is False:
        calls = calls[:1]

    return calls, "", False


def to_anthropic_tool_blocks(calls: list[dict], text: str = "") -> tuple[list[dict], str]:
    blocks: list[dict] = []
    if text and text.strip():
        blocks.append({"type": "text", "text": text})
    for c in calls:
        fn = c.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            inp = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            if not isinstance(inp, dict):
                inp = {"value": inp}
        except Exception:
            inp = {"raw": str(raw_args)}
        blocks.append({
            "type": "tool_use",
            "id": sanitize_tool_id(c.get("id"), prefix="toolu"),
            "name": fn.get("name") or "",
            "input": inp,
        })
    return blocks, "tool_use"
