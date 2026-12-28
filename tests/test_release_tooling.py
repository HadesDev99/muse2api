"""Offline unit tests for tools/release.py version synchronization and highlight checks."""
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import release


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        (tmp / "web").mkdir(parents=True)
        (tmp / "rust-worker").mkdir(parents=True)
        (tmp / "desktop" / "src-tauri").mkdir(parents=True)

        (tmp / "version.json").write_text(json.dumps({
            "version": "2.0.2",
            "updated_at": "2026-12-22",
            "highlights": ["2.0.2：old"],
            "highlights_en": ["2.0.2: old"],
            "highlights_vi": ["2.0.2: old"],
        }), encoding="utf-8")
        (tmp / "pyproject.toml").write_text(
            '[project]\nname = "muse2api"\nversion = "2.0.2"\n[tool.demo]\nversion = "9.9.9"\n',
            encoding="utf-8",
        )
        (tmp / "web" / "package.json").write_text(json.dumps({"name": "admin", "version": "2.0.2"}), encoding="utf-8")
        (tmp / "desktop" / "src-tauri" / "tauri.conf.json").write_text(
            json.dumps({"productName": "Muse2API", "version": "2.0.2"}), encoding="utf-8"
        )
        (tmp / "rust-worker" / "Cargo.toml").write_text(
            '[package]\nname = "muse-noise-worker"\nversion = "2.0.2"\n[dependencies]\nserde = { version = "1" }\n',
            encoding="utf-8",
        )
        (tmp / "desktop" / "src-tauri" / "Cargo.toml").write_text(
            '[package]\nname = "muse2api-desktop"\nversion = "2.0.2"\n[dependencies]\ntauri = { version = "2" }\n',
            encoding="utf-8",
        )

        # 1. Bump updates all 6 package versions without touching dependency versions.
        assert release.bump_versions("2.0.3", root=tmp, rebuild_admin=False) == "2.0.3"
        assert release.check_versions("2.0.3", root=tmp) == "2.0.3"
        assert 'version = "9.9.9"' in (tmp / "pyproject.toml").read_text(encoding="utf-8")
        assert 'serde = { version = "1" }' in (tmp / "rust-worker" / "Cargo.toml").read_text(encoding="utf-8")
        assert 'tauri = { version = "2" }' in (tmp / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")

        # 1b. Semantic bump keywords (patch, minor, major) and explicit v-prefixed versions work cleanly.
        assert release.resolve_bump_target("patch", root=tmp) == "2.0.4"
        assert release.resolve_bump_target("minor", root=tmp) == "2.1.0"
        assert release.resolve_bump_target("major", root=tmp) == "3.0.0"
        assert release.resolve_bump_target("v2.2.0", root=tmp) == "2.2.0"
        assert release.bump_versions("minor", root=tmp, rebuild_admin=False) == "2.1.0"
        assert release.check_versions("2.1.0", root=tmp) == "2.1.0"
        assert release.bump_versions("patch", root=tmp, rebuild_admin=False) == "2.1.1"
        assert release.check_versions("2.1.1", root=tmp) == "2.1.1"
        assert release.bump_versions("major", root=tmp, rebuild_admin=False) == "3.0.0"
        assert release.check_versions("3.0.0", root=tmp) == "3.0.0"
        try:
            release.resolve_bump_target("nightly", root=tmp)
        except SystemExit as exc:
            assert "patch, minor, major" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on invalid bump target")
        release.bump_versions("2.0.3", root=tmp, rebuild_admin=False)

        # 2. Missing highlights for bumped version fails check cleanly.
        try:
            release.check_version_highlights("2.0.3", root=tmp)
        except SystemExit as exc:
            assert "must start with '2.0.3'" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit when highlights are stale")

        # 3. Forbidden punctuation and Chinese characters in highlights are caught.
        v_data = json.loads((tmp / "version.json").read_text(encoding="utf-8"))
        v_data["highlights"] = ["2.0.3: ok"]
        v_data["highlights_en"] = ["2.0.3: ok"]
        v_data["highlights_vi"] = ["2.0.3: bad \u2014 dash"]
        (tmp / "version.json").write_text(json.dumps(v_data), encoding="utf-8")
        try:
            release.check_version_highlights("2.0.3", root=tmp)
        except SystemExit as exc:
            assert "forbidden" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on forbidden punctuation")

        v_data["highlights"] = ["2.0.3: 包含中文"]
        v_data["highlights_vi"] = ["2.0.3: ok"]
        (tmp / "version.json").write_text(json.dumps(v_data), encoding="utf-8")
        try:
            release.check_version_highlights("2.0.3", root=tmp)
        except SystemExit as exc:
            assert "Chinese" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on Chinese highlight")

        v_data["highlights"] = ["2.0.3: ok"]
        (tmp / "version.json").write_text(json.dumps(v_data), encoding="utf-8")
        release.check_version_highlights("2.0.3", root=tmp)

        # 4. Version drift across any file is caught.
        (tmp / "web" / "package.json").write_text(json.dumps({"name": "admin", "version": "2.0.2"}), encoding="utf-8")
        try:
            release.check_versions("2.0.3", root=tmp)
        except SystemExit as exc:
            assert "Version mismatch" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on version mismatch")

        # 5. PR-first release guards (branch naming, origin/main sync, merged PR verification).
        assert release.release_branch_name("2.0.7") == "release/v2.0.7"
        assert release.release_branch_name("v2.0.7") == "release/v2.0.7"

        release.verify_main_synced("abc12345", "abc12345")
        try:
            release.verify_main_synced("abc12345", "def67890")
        except SystemExit as exc:
            assert "origin/main" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit when local main diverges from origin/main")

        merged = [
            {"number": 2, "url": "https://github.com/HadesDev99/muse2api/pull/2", "headRefName": "release/v2.0.7", "mergeCommit": {"oid": "11111111"}},
        ]
        found = release.verify_merged_release_pr(merged, "2.0.7", "22222222")
        assert found["number"] == 2
        found_by_sha = release.verify_merged_release_pr(merged, "2.0.8", "11111111")
        assert found_by_sha["number"] == 2
        try:
            release.verify_merged_release_pr([], "2.0.7", "99999999")
        except SystemExit as exc:
            assert "no merged PR found" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit when no merged release PR exists")

        # 6. Doc version sync, formatting checks, and minor/major release docs coverage gate.
        (tmp / "skills" / "muse2api").mkdir(parents=True)
        (tmp / "skills" / "muse2api" / "SKILL.md").write_text("# Skill\n\n  - bullet ok\n", encoding="utf-8")
        (tmp / "README.md").write_text(
            '<img src="https://img.shields.io/badge/Version-2.0.3-brightgreen" alt="Version 2.0.3" />\n'
            "## Tính năng nổi bật (v2.0.3)\n"
            "  - Indented bullet item is allowed\n",
            encoding="utf-8",
        )
        (tmp / "README_EN.md").write_text(
            '<img src="https://img.shields.io/badge/Version-2.0.3-brightgreen" alt="Version 2.0.3" />\n'
            "## Key Features (v2.0.3)\n"
            "  - Indented bullet item is allowed\n",
            encoding="utf-8",
        )
        (tmp / ".env.example").write_text("# Mẫu cấu hình biến môi trường MUSE2API v2.0.3\n", encoding="utf-8")
        release.bump_versions("2.0.3", root=tmp, rebuild_admin=False)
        release.check_docs_sync("2.0.3", root=tmp)
        assert release.bump_versions("minor", root=tmp, rebuild_admin=False) == "2.1.0"
        release.check_docs_sync("2.1.0", root=tmp)
        assert "Version-2.1.0-brightgreen" in (tmp / "README.md").read_text(encoding="utf-8")
        assert "Version-2.1.0-brightgreen" in (tmp / "README_EN.md").read_text(encoding="utf-8")
        assert "## Key Features (v2.1.0)" in (tmp / "README_EN.md").read_text(encoding="utf-8")
        assert "MUSE2API v2.1.0" in (tmp / ".env.example").read_text(encoding="utf-8")

        # Stale README badge fails check_docs_sync.
        (tmp / "README.md").write_text(
            '<img src="https://img.shields.io/badge/Version-2.0.9-brightgreen" alt="Version 2.0.9" />\n',
            encoding="utf-8",
        )
        try:
            release.check_docs_sync("2.1.0", root=tmp)
        except SystemExit as exc:
            assert "README.md badge" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on stale README badge")

        # Forbidden prose dash and CJK inside SKILL.md fail check_docs_sync (while fenced code is ignored).
        (tmp / "README.md").write_text(
            '<img src="https://img.shields.io/badge/Version-2.1.0-brightgreen" alt="Version 2.1.0" />\n'
            "Bad \u2014 em dash\n",
            encoding="utf-8",
        )
        try:
            release.check_docs_sync("2.1.0", root=tmp)
        except SystemExit as exc:
            assert "forbidden" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on em dash in README.md")

        (tmp / "README.md").write_text(
            '<img src="https://img.shields.io/badge/Version-2.1.0-brightgreen" alt="Version 2.1.0" />\n'
            "```bash\npython -m demo - flag\n```\n",
            encoding="utf-8",
        )
        (tmp / "skills" / "muse2api" / "SKILL.md").write_text("# Skill\n中文泄露\n", encoding="utf-8")
        try:
            release.check_docs_sync("2.1.0", root=tmp)
        except SystemExit as exc:
            assert "Chinese" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit on CJK in SKILL.md")
        (tmp / "skills" / "muse2api" / "SKILL.md").write_text("# Skill\nClean English\n", encoding="utf-8")
        release.check_docs_sync("2.1.0", root=tmp)

        # Release docs coverage gate blocks minor/major feature changes lacking substantive doc updates.
        try:
            release.check_release_docs_coverage(
                ["src/muse2api/app.py", "README.md", ".env.example"],
                "2.2.0",
                readme_content_changed=False,
            )
        except SystemExit as exc:
            assert "skills/muse2api/SKILL.md" in str(exc), str(exc)
        else:
            raise AssertionError("Expected SystemExit when minor release changes app.py without doc content updates")

        # Passes when SKILL.md changed, README prose changed, patch release, or --skip-docs-gate set.
        release.check_release_docs_coverage(["src/muse2api/app.py", "skills/muse2api/SKILL.md"], "2.2.0")
        release.check_release_docs_coverage(["src/muse2api/app.py", "README.md"], "2.2.0", readme_content_changed=True)
        release.check_release_docs_coverage(["src/muse2api/app.py"], "2.1.1")
        release.check_release_docs_coverage(["src/muse2api/app.py"], "2.2.0", skip_gate=True)

        assert not release._readme_has_non_version_changes(
            '@@ -4 +4 @@\n-<img src="https://img.shields.io/badge/Version-2.0.9-brightgreen" alt="Version 2.0.9" />\n'
            '+<img src="https://img.shields.io/badge/Version-2.1.0-brightgreen" alt="Version 2.1.0" />\n'
        )
        assert release._readme_has_non_version_changes(
            "@@ -20 +20 @@\n+Added new Gemini endpoint documentation.\n"
        )

        # 7. Release notes render clean bilingual bullets, sub-bullets, inline code, and optional changelog link.
        (tmp / "version.json").write_text(json.dumps({
            "version": "2.3.0",
            "updated_at": "2026-12-28",
            "repo": "https://github.com/HadesDev99/muse2api",
            "highlights": ["2.3.0: latest"],
            "highlights_en": [
                "2.3.0: adds VPN manager (one-click login, automated WireGuard setup, and 4-layer IP verification); persists profiles under data/vpn-profiles/ with PATCH /admin/vpn-accounts/{id}.",
                "2.2.1: fixes /health check; keeps MUSE2API_KEY locked.",
            ],
            "highlights_vi": [
                "2.3.0: bổ sung quản lý VPN (đăng nhập 1 chạm, tự động sinh WireGuard, và kiểm tra IP 4 lớp); lưu hồ sơ tại data/vpn-profiles/ với PATCH /admin/vpn-accounts/{id}.",
                "2.2.1: sửa lỗi kiểm tra /health; giữ nguyên MUSE2API_KEY.",
            ],
        }), encoding="utf-8")
        notes_latest = release.render_release_notes("2.3.0", root=tmp)
        assert "## Muse2API v2.3.0" in notes_latest
        assert "- Bổ sung quản lý VPN:\n  - Đăng nhập 1 chạm, tự động sinh WireGuard, và kiểm tra IP 4 lớp." in notes_latest
        assert "- Adds VPN manager:\n  - One-click login, automated WireGuard setup, and 4-layer IP verification." in notes_latest
        assert "`data/vpn-profiles/`" in notes_latest
        assert "`PATCH /admin/vpn-accounts/{id}`" in notes_latest
        assert "Full Changelog" not in notes_latest

        notes_old = release.render_release_notes("2.2.1", root=tmp, prev_tag="v2.2.0")
        assert "## Muse2API v2.2.1" in notes_old
        assert "- Sửa lỗi kiểm tra `/health`." in notes_old
        assert "- Giữ nguyên `MUSE2API_KEY`." in notes_old
        assert "**Full Changelog**: https://github.com/HadesDev99/muse2api/compare/v2.2.0...v2.2.1" in notes_old

    print("PASS: release tooling version sync, docs sync gate, dependency safety, highlight, and PR-first checks")


if __name__ == "__main__":
    main()
