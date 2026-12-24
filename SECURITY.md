# Security Policy

## Local-First Storage

Muse2API stores all account cookies, proxy/WireGuard configurations, API keys, task logs, and generated media locally inside `data/` and `.env`. No credentials or telemetry are transmitted to third-party servers other than `muse.ai` (and your configured proxy endpoints).

## Deployment Hardening

- Keep `MUSE2API_HOST` bound to `127.0.0.1` behind a TLS reverse proxy (Caddy or Nginx) when running on a VPS.
- Never share your primary `MUSE2API_KEY` with untrusted clients; place a separate front gateway key on `/v1/*` and block `/admin/*` from public networks.
- Keep `MUSE2API_REF_IMAGE_LOCAL_FILES=0` and `MUSE2API_REF_IMAGE_PRIVATE_FETCH=0` in production to prevent local file disclosure and SSRF.
- Restrict permissions on `.env`, `data/muse2api.db`, and `data/wireguard/` (`chmod 600` for files, `chmod 700` for directories).
- Never commit `.env`, `*.key`, `*.pem`, `data/*.db`, `data/accounts.json`, or `data/proxies.json`.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories or by opening a minimal issue without posting live credentials, cookies, or exploit payloads publicly.
