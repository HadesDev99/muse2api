"""One-click local CLI and AI agent setup with atomic backup and restore.

Only permits server-side filesystem writes when running locally outside Docker
and managed VPS deployments; in Docker/remote mode, returns copyable config snippets.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

_JSONC_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_SAFE_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_SAFE_BASE_URL_RE = re.compile(r"^https?://[A-Za-z0-9.\-:\[\]]+(?:/[A-Za-z0-9._~\-/]*)?$")
_SUPPORTED_TOOL_IDS = frozenset({"claude", "codex", "deepseek_harness", "hermes", "gemini", "opencode"})


def is_local_cli_setup_supported() -> bool:
    """Block host-filesystem writes inside Docker or managed/VPS deployments."""
    if os.path.exists("/.dockerenv"):
        return False
    if os.environ.get("MUSE2API_MANAGED_DEPLOYMENT", "").strip() == "1":
        return False
    return True


def _home_dir() -> Path:
    return Path(os.environ.get("HOME") or os.path.expanduser("~"))


def _backup_dir(data_dir: str) -> Path:
    d = Path(data_dir) / "cli_backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _read_json_tolerant(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        cleaned = _JSONC_TRAILING_COMMA_RE.sub(r"\1", raw)
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _save_backup_once(data_dir: str, tool_id: str, files: list[Path]) -> None:
    bpath = _backup_dir(data_dir) / f"{tool_id}.backup.json"
    if bpath.is_file():
        return
    entries = []
    for p in files:
        if p.is_file():
            entries.append({"path": str(p), "existed": True, "content": p.read_text(encoding="utf-8", errors="replace")})
        else:
            entries.append({"path": str(p), "existed": False, "content": ""})
    _atomic_write_text(bpath, json.dumps({"tool": tool_id, "files": entries}, ensure_ascii=False, indent=2))


def _has_backup(data_dir: str, tool_id: str) -> bool:
    return (_backup_dir(data_dir) / f"{tool_id}.backup.json").is_file()


def _restore_from_backup(data_dir: str, tool_id: str) -> dict[str, Any]:
    bpath = _backup_dir(data_dir) / f"{tool_id}.backup.json"
    if not bpath.is_file():
        raise ValueError("No backup found for this tool")
    data = json.loads(bpath.read_text(encoding="utf-8"))
    restored: list[str] = []
    for entry in data.get("files") or ():
        target = Path(entry["path"])
        if entry.get("existed"):
            _atomic_write_text(target, str(entry.get("content") or ""))
        elif target.is_file():
            target.unlink()
        restored.append(str(target))
    bpath.unlink(missing_ok=True)
    return {"ok": True, "tool": tool_id, "restored_files": restored}


def _norm_base(base_url: str) -> str:
    b = (base_url or "http://127.0.0.1:18610").strip().rstrip("/")
    if b.endswith("/v1"):
        b = b[:-3].rstrip("/")
    return b or "http://127.0.0.1:18610"


def _claude_paths() -> tuple[Path, Path]:
    h = _home_dir()
    return h / ".claude" / "settings.json", h / ".claude.json"


def _codex_path() -> Path:
    return _home_dir() / ".codex" / "config.toml"


def _dsh_paths() -> tuple[Path, Path]:
    h = _home_dir()
    return h / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml", h / ".dsh" / ".credentials.yaml"


def _dsh_path() -> Path:
    return _dsh_paths()[0]


def _gemini_paths() -> tuple[Path, Path]:
    h = _home_dir()
    return h / ".gemini" / ".env", h / ".gemini" / "settings.json"


def _opencode_path() -> Path:
    return _home_dir() / ".config" / "opencode" / "opencode.json"


def _hermes_paths() -> tuple[Path, Path]:
    h = _home_dir() / ".hermes"
    return h / "config.yaml", h / ".env"


def _upsert_hermes_model_block(existing: str, base: str, model: str) -> str:
    block = (
        "model:\n"
        f"  default: {json.dumps(model)}\n"
        '  provider: "custom"\n'
        f"  base_url: {json.dumps(base + '/v1')}\n"
        '  api_mode: "chat_completions"\n'
        "  api_key: ${OPENAI_API_KEY}\n"
    )
    block_re = re.compile(r"(?m)^model:[ \t]*\r?\n(?:[ \t]+.*\r?\n?|[ \t]*\r?\n)*")
    scalar_re = re.compile(r"(?m)^model:[ \t]*[^\r\n]*\r?\n?")
    if block_re.search(existing):
        return block_re.sub(block, existing, count=1)
    if scalar_re.search(existing):
        return scalar_re.sub(block, existing, count=1)
    return (block + "\n" + existing) if existing.strip() else block


def _tool_snippet(tool_id: str, base_url: str, api_key: str, model: str) -> str:
    base = _norm_base(base_url)
    key = api_key or "<MUSE2API_KEY>"
    mdl = model or "muse-spark"
    if tool_id == "claude":
        return json.dumps({
            "env": {
                "ANTHROPIC_BASE_URL": base,
                "ANTHROPIC_API_KEY": key,
                "ANTHROPIC_MODEL": mdl,
                "ANTHROPIC_SMALL_FAST_MODEL": mdl,
            }
        }, indent=2)
    if tool_id == "codex":
        return (
            f"model = {json.dumps(mdl)}\n"
            'model_provider = "muse2api"\n\n'
            "[model_providers.muse2api]\n"
            'name = "muse2api"\n'
            f"base_url = {json.dumps(base + '/v1')}\n"
            'wire_api = "responses"\n'
            f'http_headers = {{ "x-api-key" = {json.dumps(key)} }}\n'
        )
    if tool_id == "deepseek_harness":
        return (
            '- id: llm-pi-ai\n'
            '  name: "@deepseek-ai/dsh-llm-pi-ai"\n'
            '  config:\n'
            '    providers:\n'
            '      muse2api:\n'
            '        displayName: muse2api\n'
            '        api: openai-completions\n'
            f'        baseURL: {base}/v1\n'
            '        apiKeyEnv: MUSE2API_KEY\n'
            '        models:\n'
            '          - id: muse-spark\n'
            '            name: muse-spark\n'
            '          - id: muse-image\n'
            '            name: muse-image\n'
            '          - id: muse-video\n'
            '            name: muse-video\n'
            '- id: agent-default-model\n'
            '  name: "@deepseek-ai/dsh-agent-default-model"\n'
            '  config:\n'
            '    provider: muse2api\n'
            f'    model: {mdl}\n'
        )
    if tool_id == "gemini":
        return f'GOOGLE_GEMINI_BASE_URL={base}\nGEMINI_API_KEY={key}\nGEMINI_MODEL={mdl}\n'
    if tool_id == "opencode":
        return json.dumps({
            "provider": {
                "muse2api": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Muse2API",
                    "options": {"baseURL": f"{base}/v1", "apiKey": key},
                    "models": {
                        "muse-spark": {"name": "Muse Spark"},
                        "muse-image": {"name": "Muse Image"},
                        "muse-video": {"name": "Muse Video"},
                    },
                }
            }
        }, indent=2)
    if tool_id == "hermes":
        return (
            "# ~/.hermes/config.yaml\n"
            "model:\n"
            f"  default: {json.dumps(mdl)}\n"
            '  provider: "custom"\n'
            f"  base_url: {json.dumps(base + '/v1')}\n"
            '  api_mode: "chat_completions"\n'
            "  api_key: ${OPENAI_API_KEY}\n"
            "\n# ~/.hermes/.env\n"
            f"OPENAI_API_KEY={key}\n"
        )
    return ""


def _check_connected(tool_id: str, base_url: str) -> bool:
    base = _norm_base(base_url)
    try:
        if tool_id == "claude":
            s = _read_json_tolerant(_claude_paths()[0])
            env = s.get("env") if isinstance(s.get("env"), dict) else {}
            url = str(env.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
            return bool(url and (url == base or "18610" in url))
        if tool_id == "codex":
            p = _codex_path()
            if not p.is_file():
                return False
            txt = p.read_text(encoding="utf-8", errors="replace")
            return "[model_providers.muse2api]" in txt and 'model_provider = "muse2api"' in txt
        if tool_id == "deepseek_harness":
            p = _dsh_path()
            if not p.is_file():
                return False
            txt = p.read_text(encoding="utf-8", errors="replace")
            return "muse2api:" in txt and "llm-pi-ai" in txt
        if tool_id == "gemini":
            p = _gemini_paths()[0]
            if not p.is_file():
                return False
            txt = p.read_text(encoding="utf-8", errors="replace")
            return "GOOGLE_GEMINI_BASE_URL=" in txt and (base in txt or "18610" in txt)
        if tool_id == "opencode":
            s = _read_json_tolerant(_opencode_path())
            prov = s.get("provider") if isinstance(s.get("provider"), dict) else {}
            return "muse2api" in prov
        if tool_id == "hermes":
            p = _hermes_paths()[0]
            if not p.is_file():
                return False
            txt = p.read_text(encoding="utf-8", errors="replace")
            return 'provider: "custom"' in txt and (base in txt or "18610" in txt)
    except Exception:
        return False
    return False


def _is_installed(tool_id: str) -> bool:
    if tool_id == "claude":
        return bool(shutil.which("claude") or _claude_paths()[0].parent.is_dir())
    if tool_id == "codex":
        return bool(shutil.which("codex") or _codex_path().parent.is_dir())
    if tool_id == "deepseek_harness":
        dsh_app = Path("/Applications/DeepSeek Harness.app")
        return bool(shutil.which("dsh") or dsh_app.exists() or (_home_dir() / ".dsh").is_dir())
    if tool_id == "gemini":
        return bool(shutil.which("gemini") or _gemini_paths()[0].parent.is_dir())
    if tool_id == "opencode":
        return bool(shutil.which("opencode") or _opencode_path().parent.is_dir())
    if tool_id == "hermes":
        return bool(shutil.which("hermes") or Path("/Applications/Hermes Agent.app").exists() or (_home_dir() / ".hermes").is_dir())
    return False


def list_cli_tools(data_dir: str, base_url: str, api_key: str, model: str = "muse-spark") -> dict[str, Any]:
    local_ok = is_local_cli_setup_supported()
    defs = [
        ("claude", "Claude Code CLI", "Anthropic /v1/messages + MCP", str(_claude_paths()[0])),
        ("codex", "Codex CLI", "OpenAI /v1/responses", str(_codex_path())),
        ("deepseek_harness", "DeepSeek Harness", "OpenAI /v1/chat/completions", str(_dsh_path())),
        ("hermes", "Hermes Agent", "OpenAI /v1/chat/completions", str(_hermes_paths()[0])),
        ("gemini", "Gemini CLI", "Gemini /v1beta/models", str(_gemini_paths()[0])),
        ("opencode", "OpenCode", "OpenAI /v1/chat/completions", str(_opencode_path())),
    ]
    items = []
    for tid, name, protocol, cfg_path in defs:
        items.append({
            "id": tid,
            "name": name,
            "protocol": protocol,
            "config_path": cfg_path,
            "installed": _is_installed(tid) if local_ok else False,
            "connected": _check_connected(tid, base_url) if local_ok else False,
            "has_backup": _has_backup(data_dir, tid) if local_ok else False,
            "snippet": _tool_snippet(tid, base_url, api_key, model),
        })
    return {"local_supported": local_ok, "tools": items}


def _upsert_codex_toml(existing: str, base: str, key: str, model: str) -> str:
    # Remove any previous muse2api provider table cleanly before appending updated block.
    cleaned = re.sub(r"(?ms)^\[model_providers\.muse2api\]\n(?:(?!^\[).*\n?)*", "", existing).strip()
    lines = cleaned.splitlines() if cleaned else []
    out_lines: list[str] = []
    in_section = False
    replaced_model = False
    replaced_provider = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if not in_section:
                if not replaced_model:
                    out_lines.append(f'model = "{model}"')
                    replaced_model = True
                if not replaced_provider:
                    out_lines.append('model_provider = "muse2api"')
                    replaced_provider = True
            in_section = True
            out_lines.append(line)
            continue
        if not in_section and re.match(r"^model\s*=", stripped):
            out_lines.append(f"model = {json.dumps(model)}")
            replaced_model = True
            continue
        if not in_section and re.match(r"^model_provider\s*=", stripped):
            out_lines.append('model_provider = "muse2api"')
            replaced_provider = True
            continue
        out_lines.append(line)
    if not replaced_model:
        out_lines.insert(0, f"model = {json.dumps(model)}")
    if not replaced_provider:
        out_lines.insert(1, 'model_provider = "muse2api"')
    provider_block = (
        "\n[model_providers.muse2api]\n"
        'name = "muse2api"\n'
        f"base_url = {json.dumps(base + '/v1')}\n"
        'wire_api = "responses"\n'
        f'http_headers = {{ "x-api-key" = {json.dumps(key)} }}\n'
    )
    return "\n".join(out_lines).rstrip() + "\n" + provider_block


def _upsert_env_lines(existing: str, updates: dict[str, str]) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for line in existing.splitlines():
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in updates:
            k = m.group(1)
            out.append(f"{k}={updates[k]}")
            seen.add(k)
        else:
            out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    return "\n".join(out).rstrip() + "\n"


def _upsert_dsh_credentials_yaml(existing: str, key_name: str, api_key: str) -> str:
    """Insert or update a managed ref in ~/.dsh/.credentials.yaml without clobbering existing refs or records."""
    key_literal = json.dumps(api_key)
    entry_line = f"  {key_name}: {key_literal}\n"
    if not existing.strip():
        return f"version: 1\nrefs:\n{entry_line}"
    # Replace an existing key under refs: if present
    pattern = re.compile(rf"(?m)^  {re.escape(key_name)}:\s*.*$")
    if re.search(r"(?m)^refs:\s*$", existing):
        if pattern.search(existing):
            return pattern.sub(entry_line.rstrip("\n"), existing, count=1)
        return re.sub(r"(?m)^refs:\s*$", "refs:\n" + entry_line.rstrip("\n"), existing, count=1)
    if re.search(r"(?m)^refs:\s*\{\}\s*$", existing):
        return re.sub(r"(?m)^refs:\s*\{\}\s*$", "refs:\n" + entry_line.rstrip("\n"), existing, count=1)
    return existing.rstrip("\n") + "\nrefs:\n" + entry_line


def apply_cli_tool(
    tool_id: str,
    data_dir: str,
    base_url: str,
    api_key: str,
    model: str = "muse-spark",
    include_mcp: bool = True,
) -> dict[str, Any]:
    if not is_local_cli_setup_supported():
        raise PermissionError("Local CLI file configuration is disabled inside Docker or managed deployments")
    base = _norm_base(base_url)
    if not _SAFE_BASE_URL_RE.fullmatch(base):
        raise ValueError("Invalid base_url: expected clean http:// or https:// URL")
    key = (api_key or "").strip()
    if any(ch in key for ch in ("\r", "\n")):
        raise ValueError("Invalid api_key")
    mdl = (model or "muse-spark").strip()
    if not _SAFE_MODEL_RE.fullmatch(mdl):
        raise ValueError("Invalid model name")

    if tool_id == "claude":
        settings_path, claude_json_path = _claude_paths()
        targets = [settings_path, claude_json_path] if include_mcp else [settings_path]
        _save_backup_once(data_dir, tool_id, targets)
        data = _read_json_tolerant(settings_path)
        env = dict(data.get("env") or {}) if isinstance(data.get("env"), dict) else {}
        env["ANTHROPIC_BASE_URL"] = base
        if key:
            env["ANTHROPIC_API_KEY"] = key
        env["ANTHROPIC_MODEL"] = mdl
        env["ANTHROPIC_SMALL_FAST_MODEL"] = mdl
        data["env"] = env
        _atomic_write_text(settings_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        written = [str(settings_path)]
        if include_mcp:
            cj = _read_json_tolerant(claude_json_path)
            mcps = dict(cj.get("mcpServers") or {}) if isinstance(cj.get("mcpServers"), dict) else {}
            entry: dict[str, Any] = {"type": "http", "url": f"{base}/mcp"}
            if key:
                entry["headers"] = {"x-api-key": key}
            mcps["muse2api"] = entry
            cj["mcpServers"] = mcps
            _atomic_write_text(claude_json_path, json.dumps(cj, ensure_ascii=False, indent=2) + "\n")
            written.append(str(claude_json_path))
        return {"ok": True, "tool": tool_id, "written_files": written}

    if tool_id == "codex":
        p = _codex_path()
        _save_backup_once(data_dir, tool_id, [p])
        existing = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        updated = _upsert_codex_toml(existing, base, key, mdl)
        _atomic_write_text(p, updated)
        return {"ok": True, "tool": tool_id, "written_files": [str(p)]}

    if tool_id == "deepseek_harness":
        patch_path, creds_path = _dsh_paths()
        targets = [patch_path, creds_path] if key else [patch_path]
        _save_backup_once(data_dir, tool_id, targets)
        existing = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
        # Strip any prior managed muse2api block marked by our sentinel comments.
        cleaned = re.sub(r"(?ms)^# >>> muse2api managed >>>\n.*?^# <<< muse2api managed <<<\n?", "", existing).strip()
        block = (
            "# >>> muse2api managed >>>\n"
            + _tool_snippet("deepseek_harness", base, key, mdl).rstrip()
            + "\n# <<< muse2api managed <<<\n"
        )
        final = (cleaned + "\n\n" + block) if cleaned else block
        _atomic_write_text(patch_path, final)
        written = [str(patch_path)]
        if key:
            existing_creds = creds_path.read_text(encoding="utf-8", errors="replace") if creds_path.is_file() else ""
            updated_creds = _upsert_dsh_credentials_yaml(existing_creds, "MUSE2API_KEY", key)
            _atomic_write_text(creds_path, updated_creds)
            written.append(str(creds_path))
        return {"ok": True, "tool": tool_id, "written_files": written}

    if tool_id == "gemini":
        env_path, settings_path = _gemini_paths()
        _save_backup_once(data_dir, tool_id, [env_path, settings_path])
        existing = env_path.read_text(encoding="utf-8", errors="replace") if env_path.is_file() else ""
        updates = {"GOOGLE_GEMINI_BASE_URL": base, "GEMINI_MODEL": mdl}
        if key:
            updates["GEMINI_API_KEY"] = key
        _atomic_write_text(env_path, _upsert_env_lines(existing, updates))
        sdata = _read_json_tolerant(settings_path)
        sec = dict(sdata.get("security") or {}) if isinstance(sdata.get("security"), dict) else {}
        auth_cfg = dict(sec.get("auth") or {}) if isinstance(sec.get("auth"), dict) else {}
        auth_cfg["selectedType"] = "gemini-api-key"
        sec["auth"] = auth_cfg
        sdata["security"] = sec
        _atomic_write_text(settings_path, json.dumps(sdata, ensure_ascii=False, indent=2) + "\n")
        return {"ok": True, "tool": tool_id, "written_files": [str(env_path), str(settings_path)]}

    if tool_id == "opencode":
        p = _opencode_path()
        _save_backup_once(data_dir, tool_id, [p])
        data = _read_json_tolerant(p)
        prov = dict(data.get("provider") or {}) if isinstance(data.get("provider"), dict) else {}
        prov["muse2api"] = {
            "npm": "@ai-sdk/openai-compatible",
            "name": "Muse2API",
            "options": {"baseURL": f"{base}/v1", "apiKey": key},
            "models": {
                "muse-spark": {"name": "Muse Spark"},
                "muse-image": {"name": "Muse Image"},
                "muse-video": {"name": "Muse Video"},
            },
        }
        data["provider"] = prov
        _atomic_write_text(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return {"ok": True, "tool": tool_id, "written_files": [str(p)]}

    if tool_id == "hermes":
        cfg_path, env_path = _hermes_paths()
        targets = [cfg_path, env_path] if key else [cfg_path]
        _save_backup_once(data_dir, tool_id, targets)
        existing_cfg = cfg_path.read_text(encoding="utf-8", errors="replace") if cfg_path.is_file() else ""
        _atomic_write_text(cfg_path, _upsert_hermes_model_block(existing_cfg, base, mdl))
        written = [str(cfg_path)]
        if key:
            existing_env = env_path.read_text(encoding="utf-8", errors="replace") if env_path.is_file() else ""
            _atomic_write_text(env_path, _upsert_env_lines(existing_env, {"OPENAI_API_KEY": key}))
            written.append(str(env_path))
        return {"ok": True, "tool": tool_id, "written_files": written}

    raise ValueError(f"Unsupported CLI tool: {tool_id}")


def restore_cli_tool(tool_id: str, data_dir: str) -> dict[str, Any]:
    if not is_local_cli_setup_supported():
        raise PermissionError("Local CLI file configuration is disabled inside Docker or managed deployments")
    if tool_id not in _SUPPORTED_TOOL_IDS:
        raise ValueError(f"Unsupported CLI tool: {tool_id}")
    return _restore_from_backup(data_dir, tool_id)
