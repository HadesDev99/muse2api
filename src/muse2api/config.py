"""muse2api configuration."""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _detect_default_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    pkg_dir = Path(__file__).resolve().parent
    if pkg_dir.parent.name == "src" and (pkg_dir.parents[1] / "version.json").is_file():
        return str(pkg_dir.parents[1])
    return os.getcwd()


_DEFAULT_BASE_DIR = _detect_default_base_dir()


def _load_dotenv():
    """Auto-load `.env` from the project root without overriding existing environment variables."""
    base = os.environ.get("MUSE2API_HOME") or _DEFAULT_BASE_DIR
    env_path = os.path.join(base, ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


_load_dotenv()


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _detect_chromium() -> str:
    """Prefer MUSE2API_CHROMIUM; fall back to auto-detecting an installed Chromium/Chrome binary."""
    configured = os.environ.get("MUSE2API_CHROMIUM", "").strip()
    if configured and (os.path.isfile(configured) or shutil.which(configured)):
        return configured
    candidates = [
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "chromium",
        "chromium-browser",
        "google-chrome",
        "chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe") if os.environ.get("LOCALAPPDATA") else "",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for c in candidates:
        if c and (os.path.isfile(c) or shutil.which(c)):
            return c
    return configured or "chromium"


@dataclass
class Config:
    base_dir: str = field(default_factory=lambda: _env("MUSE2API_HOME", _DEFAULT_BASE_DIR))
    host: str = field(default_factory=lambda: _env("MUSE2API_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(_env("MUSE2API_PORT", "18610")))

    # Browser
    chromium: str = field(default_factory=_detect_chromium)
    cdp_port: int = field(default_factory=lambda: int(_env("MUSE2API_CDP_PORT", "19210")))
    home_dir: str = field(default_factory=lambda: _env("MUSE2API_HOME_DIR", os.path.expanduser("~")))
    extra_path: str = field(default_factory=lambda: _env("MUSE2API_EXTRA_PATH", "/snap/bin"))
    site_url: str = field(default_factory=lambda: _env("MUSE2API_SITE", "https://muse.ai/"))
    login_wait: int = field(default_factory=lambda: int(_env("MUSE2API_LOGIN_WAIT", "60")))

    # Browser profile root directory.
    # Caveat: snap Chromium is confined by AppArmor to paths under $HOME.
    # Passing --user-data-dir=/opt/... or /tmp/... is silently ignored and falls back
    # to ~/snap/chromium/common/chromium.
    # Keep it directly under $HOME without a leading dot (snap's home plug skips dotfiles).
    profile_root: str = field(
        default_factory=lambda: _env("MUSE2API_PROFILE_ROOT",
                                     os.path.join(os.path.expanduser("~"),
                                                  "muse2api-profiles")))

    # Auth
    api_key: str = field(default_factory=lambda: _env("MUSE2API_KEY", ""))
    admin_password: str = field(default_factory=lambda: _env("MUSE2API_ADMIN_PASSWORD", ""))
    admin_no_auth: bool = field(
        default_factory=lambda: _env("MUSE2API_ADMIN_NO_AUTH", "0").strip().lower() in ("1", "true", "yes"))

    # Public base URL (displayed in Admin UI connection info; empty falls back to current origin)
    public_base: str = field(
        default_factory=lambda: _env("MUSE2API_PUBLIC_BASE", ""))

    # Allowed CORS origins for cookie import requests (used by browser helper scripts on muse.ai)
    cors_origins: str = field(
        default_factory=lambda: _env("MUSE2API_CORS_ORIGINS",
                                     "https://muse.ai,https://www.muse.ai"))

    # Generation
    image_timeout: int = field(default_factory=lambda: int(_env("MUSE2API_IMAGE_TIMEOUT", "240")))
    video_timeout: int = field(default_factory=lambda: int(_env("MUSE2API_VIDEO_TIMEOUT", "600")))
    chat_timeout: int = field(default_factory=lambda: int(_env("MUSE2API_CHAT_TIMEOUT", "300")))
    max_concurrency: int = field(default_factory=lambda: max(1, int(_env("MUSE2API_CONCURRENCY", "8"))))
    # Transport: auto (prefer zero-Chromium Noise protocol, fall back to browser), noise (Noise only), browser (legacy browser mode)
    transport: str = field(default_factory=lambda: (_env("MUSE2API_TRANSPORT", "auto").strip().lower() or "auto"))
    max_tasks: int = field(default_factory=lambda: max(50, int(_env("MUSE2API_MAX_TASKS", "500"))))
    rust_worker_port: int = field(default_factory=lambda: int(_env("MUSE2API_RUST_WORKER_PORT", "18619")))
    rust_worker_bin: str = field(default_factory=lambda: _env("MUSE2API_RUST_WORKER_BIN", ""))

    # Reference inputs only accept inline data and public URLs by default.
    # Trusted single-user deployments may explicitly set 1 to allow local files or private network fetches.
    ref_image_local_files: bool = field(
        default_factory=lambda: _env("MUSE2API_REF_IMAGE_LOCAL_FILES", "0").strip() == "1")
    ref_image_private_fetch: bool = field(
        default_factory=lambda: _env("MUSE2API_REF_IMAGE_PRIVATE_FETCH", "0").strip() == "1")

    # Tool-calling (function calling) protocol adapter switch, off by default.
    # Observed behavior: muse.ai's assistant refuses fake JSON tool-call formats and forcing
    # the prompt pollutes normal replies. Default mode only accepts the `tools` parameter
    # without 422 errors, without prompt injection or parsing.
    # Set MUSE2API_TOOL_PROTOCOL=1 to opt in if upstream model behavior changes.
    tool_protocol: bool = field(
        default_factory=lambda: _env("MUSE2API_TOOL_PROTOCOL", "0").strip() != "0")

    # Surface Muse commentary & agent.status narration as reasoning_content / thinking blocks
    # instead of mixing internal status narration into assistant answer text.
    stream_reasoning: bool = field(
        default_factory=lambda: _env("MUSE2API_STREAM_REASONING", "1").strip() != "0")

    # Multi-turn Muse side-chat thread prefix cache & ephemeral chat cleanup
    thread_cache_enabled: bool = field(
        default_factory=lambda: _env("MUSE2API_THREAD_CACHE", "1").strip() != "0")
    thread_cache_ttl: int = field(
        default_factory=lambda: max(30, int(_env("MUSE2API_THREAD_CACHE_TTL", "600"))))
    thread_cache_max_entries: int = field(
        default_factory=lambda: max(1, int(_env("MUSE2API_THREAD_CACHE_MAX", "32"))))
    auto_delete_threads: bool = field(
        default_factory=lambda: _env("MUSE2API_AUTO_DELETE_THREADS", "1").strip() != "0")
    keep_threads: bool = field(
        default_factory=lambda: _env("MUSE2API_KEEP_THREADS", "0").strip() == "1")

    # Built-in zero-dependency MCP server (POST /mcp + mcp_server.py stdio CLI)
    mcp_enabled: bool = field(
        default_factory=lambda: _env("MUSE2API_MCP_ENABLED", "1").strip() != "0")

    # Deterministic RTK tool-output compression for coding agents (saves 20 to 40% tokens)
    rtk_compress_enabled: bool = field(
        default_factory=lambda: _env("MUSE2API_RTK_COMPRESS", "1").strip() != "0")

    # Token usage estimation (off by default). muse.ai web does not return token counts, so usage defaults to 0.
    # When MUSE2API_ESTIMATE_USAGE=1, chat endpoints (/v1/chat/completions, /v1/responses, /v1/messages)
    # estimate tokens heuristically (1 per CJK char, 1 per 4 other chars) and attach the
    # `X-Muse2api-Usage: estimated` response header to distinguish estimates from upstream metering.
    estimate_usage: bool = field(
        default_factory=lambda: _env("MUSE2API_ESTIMATE_USAGE", "0").strip() == "1")

    # Keep-alive setting: whether to run automatic keep-alive for disabled accounts (off by default).
    # When enabled, manually disabled accounts still receive background keep-alive and VM wakeups
    # to preserve session liveness, while remaining excluded from image/video/chat scheduling.
    keepalive_disabled_accounts: bool = field(
        default_factory=lambda: _env("MUSE2API_KEEPALIVE_DISABLED_ACCOUNTS", "0").strip() != "0")
    keepalive_interval_min: int = field(
        default_factory=lambda: max(1, min(1440, int(_env("MUSE2API_KEEPALIVE_INTERVAL_MIN", "15")))))
    auto_relogin_batch_size: int = field(
        default_factory=lambda: max(1, min(50, int(_env("MUSE2API_AUTO_RELOGIN_BATCH_SIZE", "5")))))
    auto_relogin_concurrency: int = field(
        default_factory=lambda: max(1, min(10, int(_env("MUSE2API_AUTO_RELOGIN_CONCURRENCY", "3")))))
    auto_relogin_cooldown_hours: int = field(
        default_factory=lambda: max(1, min(168, int(_env("MUSE2API_AUTO_RELOGIN_COOLDOWN_HOURS", "6")))))

    # Concurrency and proxy pool port range
    wg_port_start: int = field(default_factory=lambda: int(_env("MUSE2API_WG_PORT_START", "18801")))
    wg_port_end: int = field(default_factory=lambda: int(_env("MUSE2API_WG_PORT_END", "18900")))
    wiremux_bin: str = field(
        default_factory=lambda: _env("MUSE2API_WIREMUX_BIN", "")
        or _env("MUSE2API_WIREPROXY_BIN", "")
        or shutil.which("wiremux")
        or ("wiremux.exe" if os.name == "nt" else "/usr/local/bin/wiremux")
    )
    cloudflared_bin: str = field(
        default_factory=lambda: _env("MUSE2API_CLOUDFLARED_BIN", "").strip()
    )

    # Storage cleanup: temporary download dirs default to 2h TTL; save_media defaults to True
    # (when False, media files are only kept briefly for client relay then auto-deleted);
    # historical media retention defaults to 0 (keep forever; set days to enable pruning)
    download_temp_ttl: int = field(
        default_factory=lambda: max(600, int(_env("MUSE2API_DOWNLOAD_TEMP_TTL", "7200"))))
    save_media: bool = field(
        default_factory=lambda: _env("MUSE2API_SAVE_MEDIA", "1").strip().lower() not in ("0", "false", "no"))
    media_retention_days: int = field(
        default_factory=lambda: max(0, int(_env("MUSE2API_MEDIA_RETENTION_DAYS", "0"))))

    # Persist proxy pool and WireGuard configuration
    db_path: str = field(default_factory=lambda: _env("MUSE2API_DB_PATH", "").strip())

    @property
    def data_dir(self) -> str:
        override = os.environ.get("MUSE2API_DATA_DIR", "").strip()
        return override or os.path.join(self.base_dir, "data")

    @property
    def sqlite_path(self) -> str:
        return self.db_path or os.path.join(self.data_dir, "muse2api.db")

    @property
    def media_dir(self) -> str:
        return os.path.join(self.data_dir, "media")

    @property
    def download_dir(self) -> str:
        return os.path.join(self.data_dir, "downloads")

    @property
    def profile_dir(self) -> str:
        """Browser profile directory for generation."""
        return os.path.join(self.profile_root, "generate")

    @property
    def accounts_file(self) -> str:
        return os.path.join(self.data_dir, "accounts.json")

    @property
    def tasks_file(self) -> str:
        return os.path.join(self.data_dir, "tasks.json")

    @property
    def proxies_file(self) -> str:
        return os.path.join(self.data_dir, "proxies.json")

    @property
    def vpn_accounts_file(self) -> str:
        return os.path.join(self.data_dir, "vpn-accounts.json")

    @property
    def admin_auth_file(self) -> str:
        return os.path.join(self.data_dir, "admin_auth.json")

    @property
    def wireguard_dir(self) -> str:
        return os.path.join(self.data_dir, "wireguard")

    @property
    def vpn_profiles_dir(self) -> str:
        return os.path.join(self.data_dir, "vpn-profiles")

    def ensure_dirs(self):
        for d in (self.base_dir, self.data_dir, self.media_dir, self.download_dir,
                  self.profile_dir, self.wireguard_dir, self.vpn_profiles_dir):
            os.makedirs(d, exist_ok=True)
        for private_dir in (self.wireguard_dir, self.vpn_profiles_dir):
            try:
                os.chmod(private_dir, 0o700)
            except OSError:
                pass


CFG = Config()
