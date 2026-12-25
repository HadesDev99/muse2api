# Contributing to Muse2API

## Repository Layout

- `src/muse2api/`: FastAPI backend, scheduler, SQLite store, proxy pool, Noise client, and built-in MCP server.
- `src/muse2api/static/`: Packaged `admin.html` (compiled from `web/`) and `guided_login.html`.
- `rust-worker/`: Tokio Rust Noise WebSocket sidecar (`muse-noise-worker`).
- `web/`: Admin UI source (React, Vite, Tailwind CSS, shadcn/ui).
- `desktop/`: Tauri v2 desktop wrapper for macOS and Windows.
- `skills/muse2api/`: Public AI Agent Skill (`SKILL.md`).
- `docs/`: Architecture and runtime design notes.
- `tools/`: Build, packaging, and PR-first release scripts.
- `tests/`: Offline Python, Node.js, and Chromium layout verification suites.

## Local Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e . --no-build-isolation --no-deps

# Start backend locally
uvicorn muse2api.app:app --reload --host 127.0.0.1 --port 18610

# Rebuild single-file admin UI after editing web/ or skills/muse2api/SKILL.md
python3 tools/build_admin.py
```

## Running Tests

```bash
python3 tools/build_admin.py --check
node tests/test_vi_localization.mjs
node tests/test_admin_api_error_messages.mjs
node tests/test_studio_poll.mjs
(cd rust-worker && cargo test)
python3 tools/release.py check --skip-layout --use-current-python
```

## Pull Request & Release Workflow

1. Create a feature or release branch from `main` (never push directly to `main`).
2. Keep all user-facing Admin UI strings, docs, and `version.json` highlights clean in Vietnamese and English (zero CJK leaks, zero middle dots or em/en dashes).
3. Choose the next SemVer (`X.Y.Z`) according to impact:
   - **Patch (`X.Y.Z` to `X.Y.(Z+1)`, `bump patch`)**: bug fixes, UI/copy polish, or internal hardening with no data schema or API changes (safe to switch back and forth within the same `X.Y.*` line).
   - **Minor (`X.Y.Z` to `X.(Y+1).0`, `bump minor`)**: new backward-compatible features, settings, endpoints, or additive stored fields (forward-compatible with older data; downgrading may drop newer settings).
   - **Major (`X.Y.Z` to `(X+1).0.0`, `bump major`)**: breaking storage/DB migrations, removed or incompatible APIs, or core runtime/architecture changes (do not downgrade across a major version without restoring a matching `data/` backup).
4. For releases, follow the PR-first flow in [desktop/README.md](desktop/README.md):
   - `git checkout -b release/vX.Y.Z`
   - `python3 tools/release.py bump patch|minor|major` (syncs all 6 version files, `README.md` badge/heading, `.env.example` header, and rebuilds `admin.html`)
   - Update `version.json` highlights (`highlights`, `highlights_en`, `highlights_vi`)
   - Review and update `README.md`, `skills/muse2api/SKILL.md`, `docs/`, and `.env.example` for any new APIs, settings, or behavior (rebuild `admin.html` via `python3 tools/build_admin.py` if `SKILL.md` changed; enforced automatically on minor/major releases by `tools/release.py pr`)
   - Commit, push, and open the PR via `python3 tools/release.py pr X.Y.Z`
   - Merge once CI is green, pull `main`, and run `python3 tools/release.py publish X.Y.Z`
