"""Zero-dependency MCP (Model Context Protocol) JSON-RPC 2.0 server & stdio CLI."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Awaitable, Callable

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "ask_muse",
        "description": "Ask Muse Spark a text/code question.",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string", "description": "User prompt to send to Muse Spark"},
                "model": {"type": "string", "description": "Optional model alias (default muse-spark)"},
                "system": {"type": "string", "description": "Optional system instruction"},
            },
        },
    },
    {
        "name": "muse_generate_image",
        "description": "Generate an image with Muse Image.",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string", "description": "Image generation prompt"},
                "aspect_ratio": {"type": "string", "description": "Optional aspect ratio (e.g. 16:9, 1:1)"},
                "size": {"type": "string", "description": "Optional size (e.g. 1024x1024)"},
                "n": {"type": "integer", "description": "Number of images (default 1)"},
            },
        },
    },
    {
        "name": "muse_edit_image",
        "description": "Edit or transform reference images with Muse Image.",
        "inputSchema": {
            "type": "object",
            "required": ["prompt", "reference_images"],
            "properties": {
                "prompt": {"type": "string", "description": "Edit instruction"},
                "reference_images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of image URLs or data URLs",
                },
                "aspect_ratio": {"type": "string"},
                "size": {"type": "string"},
            },
        },
    },
    {
        "name": "muse_generate_video",
        "description": "Generate a video (4 to 30s) with Muse Video from text or reference media.",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string", "description": "Video generation prompt"},
                "duration": {"type": "integer", "description": "Video duration in seconds (4 to 30, default 5)"},
                "aspect_ratio": {"type": "string", "description": "Optional aspect ratio (16:9, 9:16, 1:1, 4:3, 3:4, 21:9)"},
                "reference_images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of reference image/video URLs or data URLs",
                },
                "video_mode": {"type": "string", "description": "Optional mode: edit or extend"},
            },
        },
    },
    {
        "name": "muse_quota",
        "description": "Inspect Muse2API account pool status and cached quota summary.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


async def handle_mcp_request(
    payload: Any,
    handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any] | Any]],
    server_version: str = "2.0.5",
) -> tuple[int, dict[str, Any] | None]:
    """Handle one JSON-RPC 2.0 MCP request; returns (http_status, body_or_none)."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return 400, _rpc_error(None, -32600, "Invalid Request: expected JSON-RPC 2.0 object")

    method = payload.get("method")
    if not isinstance(method, str) or not method:
        return 400, _rpc_error(payload.get("id"), -32600, "Invalid Request: missing method")

    has_id = "id" in payload and payload["id"] is not None
    req_id = payload.get("id")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    # JSON-RPC notification (e.g. notifications/initialized) -> 202 empty body
    if not has_id or method.startswith("notifications/"):
        return 202, None

    if method == "initialize":
        return 200, _rpc_result(req_id, {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "muse2api", "version": server_version},
        })

    if method == "ping":
        return 200, _rpc_result(req_id, {})

    if method == "tools/list":
        return 200, _rpc_result(req_id, {"tools": MCP_TOOLS})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments")
        if not isinstance(name, str) or name not in handlers:
            return 200, _rpc_error(req_id, -32602, f"Unknown tool: {name}")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return 200, _rpc_error(req_id, -32602, "Tool arguments must be an object")
        try:
            res = handlers[name](args)
            if asyncio.iscoroutine(res):
                res = await res
            text = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=2)
            return 200, _rpc_result(req_id, {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            })
        except Exception as exc:
            return 200, _rpc_result(req_id, {
                "content": [{"type": "text", "text": f"Error: {exc}"}],
                "isError": True,
            })

    return 200, _rpc_error(req_id, -32601, f"Method not found: {method}")


def forward_mcp_http(
    line: str,
    url: str | None = None,
    api_key: str | None = None,
    timeout: float = 600.0,
) -> str | None:
    """Forward one JSON-RPC line to Muse2API POST /mcp and return response JSON line (or None for 202)."""
    req_id: Any = None
    try:
        parsed_req = json.loads(line)
        if isinstance(parsed_req, dict):
            req_id = parsed_req.get("id")
    except Exception:
        pass
    target = (
        url
        or os.environ.get("MUSE2API_URL")
        or os.environ.get("MUSE2API_BASE_URL")
        or "http://127.0.0.1:18610/mcp"
    ).rstrip("/")
    if not target.endswith("/mcp"):
        target = f"{target}/mcp"
    headers = {"Content-Type": "application/json"}
    key = (api_key if api_key is not None else os.environ.get("MUSE2API_KEY", "")).strip()
    if key:
        headers["x-api-key"] = key
    req = urllib.request.Request(target, data=line.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 202:
                return None
            raw = resp.read().decode("utf-8", "replace").strip()
            return raw or None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace").strip()
        if body:
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and parsed.get("jsonrpc") == "2.0":
                    return body
                if isinstance(parsed, dict) and "detail" in parsed:
                    detail = str(parsed["detail"])
                    return json.dumps(_rpc_error(req_id, -32000, f"HTTP {exc.code}: {detail}"))
            except Exception:
                pass
        return json.dumps(_rpc_error(req_id, -32000, f"HTTP {exc.code}" + (f": {body[:200]}" if body else "")))
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return json.dumps(_rpc_error(req_id, -32000, f"Connection error: {exc}"))


def run_stdio_cli() -> None:
    """Read newline-delimited JSON-RPC from stdin and write responses to stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        reply = forward_mcp_http(line)
        if reply is not None:
            sys.stdout.write(reply + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_cli()
