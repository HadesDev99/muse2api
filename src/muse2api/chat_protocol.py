"""Structured JSON output validation + upgraded opt-in tool protocol."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from muse2api.schema_validator import validate_json_schema

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*([\s\S]*?)```")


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
        if not isinstance(t, dict):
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
) -> str:
    mode, forced_name = normalize_tool_choice(tool_choice)
    if not tools or mode == "none":
        return ""
    lines = []
    for t in tools:
        if not isinstance(t, dict):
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
    if mode == "required":
        shape_lines = '1) {"mode":"op","ops":[{"name":"<operation_name>","args":{...}}]}'
        choice_note = 'You MUST emit at least one operation in "ops".'
    elif mode == "named" and forced_name:
        forced_json = json.dumps(forced_name, ensure_ascii=False)
        shape_lines = f'1) {{"mode":"op","ops":[{{"name":{forced_json},"args":{{...}}}}]}}'
        choice_note = f'You MUST emit operation {forced_json} in "ops".'
    else:
        shape_lines = (
            '1) {"mode":"op","ops":[{"name":"<operation_name>","args":{...}}]}\n'
            '2) {"mode":"reply","text":"<direct answer if no operation is needed>"}'
        )
        choice_note = (
            'Prefer {"mode":"op",...} whenever an available operation applies; '
            'otherwise respond with {"mode":"reply","text":"..."}.'
        )

    return (
        "Task: Convert the conversation above into a single JSON object representing the next step "
        "for our downstream application. You do NOT need to execute anything, access external systems, "
        "or search the web — just emit the JSON record.\n\n"
        "Available operations for the downstream app:\n"
        + "\n".join(lines)
        + "\n\nIMPORTANT OUTPUT FORMAT: Respond ONLY with a single valid JSON object "
        "(no markdown fences, no commentary) matching:\n"
        + shape_lines
        + f"\n{choice_note} {parallel_note}"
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
    for m in _FENCE_RE.finditer(s):
        inner = m.group(1).strip()
        if not inner:
            continue
        try:
            yield json.loads(inner)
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
) -> tuple[list[dict] | None, str, bool]:
    """Parse upgraded tool envelope; returns (tool_calls, text_content, malformed)."""
    mode, forced_name = normalize_tool_choice(tool_choice)
    s = (raw_text or "").strip()
    if not s:
        return None, "", (mode in ("required", "named"))

    allowed = set(allowed_names or ())
    if mode == "named" and forced_name:
        allowed = {forced_name}

    obj: Any = None
    matched = False
    for cand in _iter_json_candidates(s):
        if _is_tool_envelope_obj(cand, allowed):
            obj = cand
            matched = True
            break

    if not matched:
        if _looks_like_envelope(s):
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
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("tool") or item.get("function")
        if not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        if allowed and name not in allowed:
            continue
        args = item.get("arguments")
        if args is None:
            args = item.get("parameters") if item.get("parameters") is not None else (item.get("args") or {})
        calls.append(_make_call(name, args))

    if not calls:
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
            "id": c.get("id") or ("toolu_" + uuid.uuid4().hex[:20]),
            "name": fn.get("name") or "",
            "input": inp,
        })
    return blocks, "tool_use"
