"""Unit tests for scripts/cage-sync (backup, conflict protection, symlink guard, rollback, secret scan)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SYNC_DIR = Path(__file__).resolve().parents[1] / "scripts/cage-sync"
sys.path.insert(0, str(SYNC_DIR))
import cage_sync  # noqa: E402
import receiver  # noqa: E402


class CageSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / ".claude"
        self.root.mkdir()
        self.entry = self.root / "CLAUDE.md"
        self.entry.touch()
        (self.root / "AGENTS.md").touch()
        self.state = self.home / ".local/state/cage-sync"
        self.bundle = {"CLAUDE.md": ["YQ==", 0o600], "skills/test/SKILL.md": ["Yg==", 0o600]}

    def apply(self) -> dict:
        self.state.mkdir(parents=True, exist_ok=True)
        return receiver.sync(self.home, self.bundle, True)

    def test_status_backup_and_idempotence(self) -> None:
        self.assertEqual(receiver.sync(self.home, self.bundle, False)["changes"], 2)
        self.assertFalse(self.state.exists())
        result = self.apply()
        self.assertEqual((self.home / result["backup"] / "files/CLAUDE.md").read_bytes(), b"")
        self.assertTrue(result["verified"])
        self.assertEqual(self.apply()["changes"], 0)
        self.bundle.pop("skills/test/SKILL.md")
        self.assertTrue(self.apply()["retained"])
        self.assertEqual((self.root / "skills/test/SKILL.md").read_bytes(), b"b")

    def test_conflict(self) -> None:
        self.apply()
        self.entry.write_text("custom", encoding="utf-8")
        self.bundle["skills/test/SKILL.md"] = ["Yw==", 0o600]
        self.assertEqual(self.apply()["conflicts"], ["CLAUDE.md"])
        self.assertEqual(self.entry.read_text(encoding="utf-8"), "custom")
        self.assertEqual((self.root / "skills/test/SKILL.md").read_bytes(), b"b")

    def test_symlink_rejected(self) -> None:
        (self.root / "skills").symlink_to(self.home)
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse((self.home / "test").exists())

    def test_rollback_on_manifest_error(self) -> None:
        orig_write = receiver.write

        def fail(path: Path, entry) -> None:
            if path.name == "manifest.json":
                raise OSError("simulated write error")
            orig_write(path, entry)

        with patch("receiver.write", fail), self.assertRaises(OSError):
            self.apply()
        self.assertEqual(self.entry.read_bytes(), b"")
        self.assertFalse((self.root / "skills/test/SKILL.md").exists())

    def test_sensitive_secret_blocked(self) -> None:
        src = self.home / "agents-src"
        src.mkdir()
        (src / "AGENTS.md").write_text("API_KEY=" + "A" * 32, encoding="utf-8")
        claude_md = self.home / "claude.md"
        claude_md.write_text("# rules\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            cage_sync.collect(src, claude_md)

    def test_template_extraction_and_full_sync(self) -> None:
        src = self.home / "agents-src"
        (src / "skills/demo").mkdir(parents=True)
        (src / "AGENTS.md").write_text("# Global Rules\n", encoding="utf-8")
        (src / "skills/demo/SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
        bundle = cage_sync.collect(src, cage_sync.DEFAULT_CLAUDE_MD)
        self.bundle = {k: list(v) for k, v in bundle.items()}
        info = self.apply()
        self.assertTrue(info["verified"])
        self.assertEqual(info["skills"], 1)
        self.assertTrue(self.entry.read_text(encoding="utf-8").rstrip().endswith("@./AGENTS.md"))
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), "# Global Rules\n")
        self.assertEqual(self.apply()["changes"], 0)


    def test_status_contains_only_digests(self):
        import base64, gzip, json
        msg = json.loads(gzip.decompress(base64.b64decode(cage_sync.payload(self.bundle, False))))
        self.assertNotIn("YQ==", str(msg))
        self.assertEqual(receiver.sync(self.home, msg["files"], False)["changes"], 2)
        self.apply()
        self.assertTrue(receiver.sync(self.home, msg["files"], False)["verified"])

    def test_missing_source_and_settings(self):
        src = self.home / "rules"
        with self.assertRaises(ValueError):
            cage_sync.collect(src, cage_sync.DEFAULT_CLAUDE_MD)
        (src / "skills/demo").mkdir(parents=True)
        (src / "skills/demo/SKILL.md").write_text("demo")
        with self.assertRaises(ValueError):
            cage_sync.collect(src, cage_sync.DEFAULT_CLAUDE_MD)
        (src / "AGENTS.md").write_text("demo")
        for text in ['{"nested":{"api_key":"dummy-value"}}', "access_token: fake-example", "password = 'abcde'"]:
            (src / "skills/demo/config.json").write_text(text)
            with self.assertRaises(ValueError):
                cage_sync.collect(src, cage_sync.DEFAULT_CLAUDE_MD)

    def test_interrupted_apply_recovers(self):
        original = receiver.write
        def stop(path, data):
            original(path, data)
            if path == self.entry:
                raise SystemExit()
        with patch("receiver.write", stop), self.assertRaises(SystemExit):
            self.apply()
        self.assertTrue(self.apply()["verified"])
        self.assertFalse((self.state / "pending.json").exists())

    def test_damaged_backup_never_removes_updated_entry(self):
        import json

        original = receiver.write
        def stop(path, entry):
            original(path, entry)
            if path == self.entry:
                raise SystemExit()

        with patch("receiver.write", stop), self.assertRaises(SystemExit):
            self.apply()
        journal = self.state / "pending.json"
        txn = json.loads(journal.read_bytes())
        saved = self.state / txn["backup"] / "files" / "CLAUDE.md"
        saved.unlink()
        for entry in (None, b"damaged"):
            if entry:
                saved.write_bytes(entry)
            with self.assertRaisesRegex(ValueError, "备份"):
                self.apply()
            self.assertTrue(journal.exists())
            self.assertEqual(self.entry.read_bytes(), b"a")

    def test_installer_copy_failure_preserves_previous(self):
        import os, subprocess
        root = self.home / "plugins"
        previous = root / "live-translator"
        previous.mkdir(parents=True)
        (previous / "old").write_text("old")
        fake = self.home / "cp"
        fake.write_text("#!/bin/sh\nexit 1\n")
        fake.chmod(0o700)
        env = dict(os.environ, CAGE_PLUGINS_DIR=str(root), PATH=str(self.home)+":"+os.environ["PATH"])
        proc = subprocess.run(["sh", str(SYNC_DIR.parent / "install-local.sh")], env=env, capture_output=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual((previous / "old").read_text(), "old")


if __name__ == "__main__":
    unittest.main()
