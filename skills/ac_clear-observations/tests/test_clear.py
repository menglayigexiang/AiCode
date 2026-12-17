"""在独立的临时用户目录验证清理。真实目录和安装副本不参与测试。"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "clear.py"
RECORD = SCRIPT.parents[2] / "observe-me" / "scripts" / "record.py"


class ClearTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.root = self.home / ".aicode" / "observations"
        self.db = self.root / "observations.db"
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}

    def run_cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                                env=self.env, capture_output=True, timeout=15)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return json.loads(result.stdout) if success else None

    def record(self):
        """通过观察技能的实际开关和写入接口创建隔离数据库。"""
        subprocess.run([sys.executable, "-I", "-B", str(RECORD.with_name("state.py")), "enable"],
                       env=self.env, check=True, capture_output=True, timeout=15)
        subprocess.run([sys.executable, "-I", "-B", str(RECORD)], input=b'{"agent":"test","content":"example"}',
                       env=self.env, check=True, capture_output=True, timeout=15)

    def test_absent_does_not_create_cache(self):
        self.assertEqual(self.run_cli("inspect"), {"exists": False})
        self.run_cli("clear", "--confirm", "unknown", success=False)
        self.assertFalse(self.root.parent.exists())

    def test_confirmation_scope_and_recreation(self):
        self.record()
        old = self.root / "reviewed" / "old.json"
        old.parent.mkdir()
        old.write_bytes(b"{}")
        other = self.root.parent / "other"
        other.write_bytes(b"keep")
        before = self.run_cli("inspect")
        self.assertEqual(Path(before["path"]), self.root)
        self.assertEqual(before["count"], 1)
        self.assertEqual(before["legacy_json"], 1)
        self.assertEqual(before["bytes"], self.db.stat().st_size + 2)
        self.run_cli("clear", success=False)
        self.run_cli("clear", "--confirm", "wrong", success=False)
        self.run_cli("clear", "--confirm", before["token"], "--path", str(other), success=False)
        self.assertEqual(self.run_cli("inspect"), before)
        result = self.run_cli("clear", "--confirm", before["token"])
        self.assertTrue(result["removed"])
        self.assertFalse(self.root.exists())
        self.assertEqual(other.read_bytes(), b"keep")
        self.assertTrue((self.root.parent / "observe-me.enabled").is_file())
        self.record()
        self.assertEqual(self.run_cli("inspect")["count"], 1)
        self.run_cli("clear", "--confirm", before["token"], success=False)
        self.assertTrue(self.db.exists())

    def test_stale_snapshot_and_active_database(self):
        self.record()
        stale = self.run_cli("inspect")["token"]
        self.record()
        self.run_cli("clear", "--confirm", stale, success=False)
        with closing(sqlite3.connect(self.db)) as active:
            active.execute("BEGIN IMMEDIATE")
            current = self.run_cli("inspect")
            self.run_cli("clear", "--confirm", current["token"], success=False)
        self.assertFalse((self.root / ".clearing").exists())
        self.assertEqual(self.run_cli("inspect")["count"], 2)

    def test_active_reader_blocks_clear_and_preserves_side_files(self):
        self.record()
        old = self.root / "pending"
        old.mkdir()
        (old / "old.json").write_bytes(b"{}")
        with closing(sqlite3.connect(self.db)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM observations").fetchall()
            snapshot = self.run_cli("inspect")
            self.run_cli("clear", "--confirm", snapshot["token"], success=False)
        self.assertEqual(self.run_cli("inspect"), snapshot)

    def test_empty_cache_and_added_legacy_file(self):
        self.root.mkdir(parents=True)
        before = self.run_cli("inspect")
        self.assertEqual(before["count"], 0)
        self.assertFalse(self.db.exists())
        new = self.root / "new.json"
        new.write_bytes(b"{}")
        self.run_cli("clear", "--confirm", before["token"], success=False)
        self.assertTrue(new.exists())

    def test_corrupt_database_and_sidecars(self):
        self.root.mkdir(parents=True)
        self.db.write_bytes(b"broken")
        self.assertIsNone(self.run_cli("inspect")["count"])
        for suffix in ("-wal", "-shm", "-journal"):
            (self.root / (self.db.name + suffix)).write_bytes(b"test")
        before = self.run_cli("inspect")
        self.assertIsNone(before["count"])
        self.assertEqual(before["files"], 4)
        self.run_cli("clear", "--confirm", before["token"])
        self.assertFalse(self.root.exists())

    def test_wrong_target_type_and_hardlink(self):
        self.root.parent.mkdir()
        self.root.write_bytes(b"file")
        self.run_cli("inspect", success=False)
        self.assertEqual(self.root.read_bytes(), b"file")
        self.root.unlink()
        self.root.mkdir()
        outside = self.home / "unrelated"
        outside.write_bytes(b"keep")
        os.link(outside, self.db)
        self.run_cli("inspect", success=False)
        self.assertEqual(outside.read_bytes(), b"keep")

    def test_refuse_redirected_directory(self):
        outside = self.home / "outside"
        outside.mkdir()
        sentinel = outside / "example"
        sentinel.write_bytes(b"keep")
        self.root.mkdir(parents=True)
        before = self.run_cli("inspect")
        link = self.root / "redirect"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                           capture_output=True, check=True, timeout=15)
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.run_cli("inspect", success=False)
        self.run_cli("clear", "--confirm", before["token"], success=False)
        self.assertEqual(sentinel.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
