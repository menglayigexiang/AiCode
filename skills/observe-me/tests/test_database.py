"""缓存测试只使用临时用户目录。共享隔离环境不依赖实际安装的技能。"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import database
import record
import state


class Sandbox(unittest.TestCase):
    """隔离本进程和脚本子进程的主目录。"""

    observation_enabled = True

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.root = self.home / ".aicode" / "observations"
        self.path = self.root / "observations.db"
        self.env = {**os.environ, "USERPROFILE": str(self.home), "HOME": str(self.home)}
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        if self.observation_enabled:
            state.set_enabled(True)

    def cli(self, script, *args, data=None, success=True):
        """运行真实命令行；可传入 JSON 对象或原始输入字节。"""
        payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / script), *args],
                                input=payload, env=self.env, capture_output=True, timeout=30)
        if success is not None:  # 并发竞争时由调用者统一断言结果。
            self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def rows(self, *args):
        """将查询输出按 JSON Lines 返回。"""
        return [json.loads(line) for line in self.cli("query.py", *args).stdout.splitlines()]

    def add(self, content="模拟交互", **fields):
        record.record({"agent": "example", "content": content, **fields})

    @staticmethod
    def ref(row):
        return {key: row[key] for key in ("id", "token")}


class DatabaseTests(Sandbox):
    def test_only_record_creates_database(self):
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows("--count"), [{"count": 0, "max_id": 0}])
        self.cli("delete.py", data=[{"id": 1, "token": "0" * 64}], success=False)
        self.assertFalse(self.root.exists())  # 开关位于缓存之外，查询不会建库。
        self.add()
        with database.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], database.VERSION)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM observations")

    def test_refuse_unknown_version(self):
        self.add()
        with database.connection(write=True) as db:
            db.execute("PRAGMA user_version = 99")
        before = self.path.read_bytes()
        self.cli("query.py", success=False)
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(self.path.read_bytes(), before)

    def test_unknown_unversioned_schema_not_repurposed(self):
        self.root.mkdir(parents=True)
        db = sqlite3.connect(self.path)
        try:
            db.execute("CREATE TABLE existing(value TEXT)")
        finally:
            db.close()
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(self.path.read_bytes(), before)

    def test_refuse_corrupt_database_or_directory_conflict(self):
        self.root.mkdir(parents=True)
        self.path.write_bytes(b"not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            self.add()
        self.assertEqual(self.path.read_bytes(), b"not a database")
        self.path.unlink()
        self.root.rmdir()
        self.root.write_bytes(b"existing file")
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(self.root.read_bytes(), b"existing file")

    def test_clear_blocks_new_access(self):
        self.add()
        (self.root / ".clearing").touch()
        self.cli("query.py", success=False)
        with self.assertRaises(RuntimeError):
            self.add()


if __name__ == "__main__":
    unittest.main()
