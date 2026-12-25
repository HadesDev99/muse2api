## Summary

Describe what changed and why.

## Verification

- [ ] `python3 tools/build_admin.py --check` passed (after rebuilding if `web/` or `skills/` changed)
- [ ] `node tests/test_vi_localization.mjs`, `node tests/test_admin_api_error_messages.mjs`, and `node tests/test_studio_poll.mjs` passed
- [ ] `cargo test` in `rust-worker/` passed
- [ ] Python unit/integration tests and docs sync checks passed (`python3 tools/release.py check --skip-layout --use-current-python`)
- [ ] Updated `README.md`, `skills/muse2api/SKILL.md`, `docs/`, and `.env.example` if APIs, settings, or user-facing behavior changed
- [ ] No secrets, runtime databases, cookies, or `.env` files are staged
