## Summary

Describe what changed and why.

## Verification

- [ ] `python3 tools/build_admin.py --check` passed (after rebuilding if `web/` or `skills/` changed)
- [ ] `node tests/test_vi_localization.mjs` and `node tests/test_admin_api_error_messages.mjs` passed
- [ ] `cargo test` in `rust-worker/` passed
- [ ] Python unit/integration tests passed (`python3 tools/release.py check --skip-layout`)
- [ ] No secrets, runtime databases, cookies, or `.env` files are staged
