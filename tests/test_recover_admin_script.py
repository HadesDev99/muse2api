"""Offline tests for scripts/recover-admin.sh and scripts/recover-admin.ps1."""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SH_SCRIPT = ROOT / "scripts" / "recover-admin.sh"
PS1_SCRIPT = ROOT / "scripts" / "recover-admin.ps1"


class TestRecoverAdminScripts(unittest.TestCase):
    def test_scripts_are_ascii_and_have_zero_network_calls(self):
        forbidden = (
            "curl",
            "wget",
            "Invoke-WebRequest",
            "Invoke-RestMethod",
            "WebClient",
            "HttpClient",
            "http://",
            "https://",
            "nc ",
            "netcat",
        )
        for path in (SH_SCRIPT, PS1_SCRIPT):
            raw = path.read_bytes()
            text = raw.decode("ascii")  # pure ASCII prevents PowerShell 5.1 / legacy terminal mojibake
            for token in forbidden:
                self.assertNotIn(token, text, f"Forbidden network token {token!r} found in {path.name}")
            # Enforce zero banned Unicode dashes or middots
            for bad in ("\u00b7", "\u2014", "\u2013"):
                self.assertNotIn(bad, text, f"Banned separator {bad!r} found in {path.name}")

    def test_ps1_stays_powershell_51_compatible(self):
        text = PS1_SCRIPT.read_text(encoding="ascii")
        # PowerShell 5.1 does not support ??, &&, ||, or -AdditionalChildPath on Join-Path
        self.assertNotRegex(text, r"\?\?")
        self.assertNotRegex(text, r"(?m)^\s*[^#].*(\&\&|\|\|)")
        self.assertNotIn("-AdditionalChildPath", text)

    def test_sh_syntax_check(self):
        res = subprocess.run(["/bin/sh", "-n", str(SH_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_sh_reads_crlf_dotenv_and_auth_states(self):
        with tempfile.TemporaryDirectory(prefix="m2a-rec-") as tmp:
            base = Path(tmp)
            data_dir = base / "data"
            data_dir.mkdir()
            (base / ".env").write_bytes(
                b"# comment\r\n"
                b"export MUSE2API_KEY = \"m2a_secret=key_123\" \r\n"
                b"MUSE2API_ADMIN_PASSWORD='pin9999'\r\n"
            )
            (data_dir / "admin_auth.json").write_text(
                json.dumps({"session_secret": "abc", "version": 2, "password_hash": "deadbeef", "password_salt": "00"}),
                encoding="utf-8",
            )
            (data_dir / "muse2api.db").write_text("keep-me", encoding="utf-8")

            # Run via stdin pipe just like `curl ... | sh -s -- ...`
            res = subprocess.run(
                ["/bin/sh", "-s", "--", "--no-copy", "--dir", str(base)],
                input=SH_SCRIPT.read_text(encoding="ascii"),
                capture_output=True,
                text=True,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("m2a_secret=key_123", res.stdout)
            self.assertIn("pin9999", res.stdout)
            self.assertIn("Admin password configured", res.stdout)
            self.assertTrue((data_dir / "admin_auth.json").exists())

            # Switch to no_auth status
            (data_dir / "admin_auth.json").write_text(
                json.dumps({"session_secret": "abc", "version": 3, "no_auth": True}),
                encoding="utf-8",
            )
            res2 = subprocess.run(
                ["/bin/sh", str(SH_SCRIPT), "--no-copy", "--dir", str(base)],
                capture_output=True,
                text=True,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp},
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertIn("Passwordless local mode (no_auth)", res2.stdout)

            # --reset removes admin_auth.json while keeping .env and muse2api.db intact
            res3 = subprocess.run(
                ["/bin/sh", str(SH_SCRIPT), "--no-copy", "--reset", "--dir", str(base)],
                capture_output=True,
                text=True,
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp},
            )
            self.assertEqual(res3.returncode, 0, res3.stderr)
            self.assertFalse((data_dir / "admin_auth.json").exists())
            self.assertTrue((base / ".env").exists())
            self.assertEqual((data_dir / "muse2api.db").read_text(encoding="utf-8"), "keep-me")

    def test_sh_autodetects_desktop_paths(self):
        with tempfile.TemporaryDirectory(prefix="m2a-rec-home-") as fake_home:
            mac_dir = Path(fake_home) / "Library" / "Application Support" / "com.muse2api.desktop"
            mac_dir.mkdir(parents=True)
            (mac_dir / ".env").write_text("MUSE2API_KEY=m2a_desktop_mac_key\n", encoding="utf-8")

            linux_dir = Path(fake_home) / "xdg" / "com.muse2api.desktop"
            linux_dir.mkdir(parents=True)
            (linux_dir / ".env").write_text("MUSE2API_KEY=m2a_desktop_linux_key\n", encoding="utf-8")

            empty_cwd = Path(fake_home) / "empty"
            empty_cwd.mkdir()

            res = subprocess.run(
                ["/bin/sh", str(SH_SCRIPT), "--no-copy"],
                cwd=str(empty_cwd),
                capture_output=True,
                text=True,
                env={
                    "PATH": "/usr/bin:/bin",  # excludes docker so test stays isolated to fake_home
                    "HOME": fake_home,
                    "XDG_DATA_HOME": str(Path(fake_home) / "xdg"),
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("m2a_desktop_mac_key", res.stdout)
            self.assertIn("m2a_desktop_linux_key", res.stdout)


if __name__ == "__main__":
    unittest.main()
