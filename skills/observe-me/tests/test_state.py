"""在隔离的用户目录验证开关、跨进程可见性及异常路径保护。"""

import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_database import Sandbox, state


class StateTests(Sandbox):
    observation_enabled = False

    def command(self, action):
        """每次通过独立进程操作同一临时主目录。"""
        return json.loads(self.cli("state.py", action).stdout)

    def test_default_and_repeated_disable_do_not_create_directories(self):
        self.assertEqual(self.command("status"), {"enabled": False})
        self.assertEqual(self.command("disable"), {"enabled": False, "changed": False})
        self.assertFalse(self.root.parent.exists())

    def test_idempotent_and_shared_between_processes(self):
        self.assertEqual(self.command("enable"), {"enabled": True, "changed": True})
        marker = self.root.parent / "observe-me.enabled"
        self.assertEqual(marker.read_bytes(), b"")
        self.assertTrue(state.is_enabled())
        self.assertEqual(self.command("status"), {"enabled": True})
        self.assertEqual(self.command("enable"), {"enabled": True, "changed": False})
        self.assertEqual(self.command("disable"), {"enabled": False, "changed": True})
        self.assertFalse(state.is_enabled())
        self.assertFalse(self.command("disable")["changed"])
        self.assertFalse(self.root.exists())

    def test_concurrent_same_action(self):
        for action in ("enable", "disable"):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(self.command, [action] * 6))
            self.assertEqual(sum(row["changed"] for row in results), 1, (action, results))
            self.assertEqual(state.is_enabled(), action == "enable")
        self.assertEqual(list(self.root.parent.iterdir()), [])

    def assert_blocked(self):
        """异常标记不得开启、覆盖、删除或允许采集。"""
        for action in ("status", "enable", "disable"):
            self.cli("state.py", action, success=False)
        self.cli("record.py", data={"agent": "test", "content": "跳过"}, success=False)
        self.assertFalse(self.root.exists())

    def test_marker_not_empty_or_not_regular(self):
        marker = state.marker()
        marker.parent.mkdir()
        marker.write_bytes(b"keep")
        self.assert_blocked()
        self.assertEqual(marker.read_bytes(), b"keep")
        marker.unlink()
        marker.mkdir()
        self.assert_blocked()
        self.assertTrue(marker.is_dir())

    def test_hardlink_and_path_override(self):
        marker = state.marker()
        marker.parent.mkdir()
        outside = self.home / "other"
        outside.touch()
        os.link(outside, marker)
        self.assert_blocked()
        self.cli("state.py", "disable", "--path", str(outside), success=False)
        self.assertTrue(marker.samefile(outside))

    def test_parent_redirect(self):
        outside = self.home / "other"
        outside.mkdir()
        sentinel = outside / "observe-me.enabled"
        sentinel.touch()
        parent = self.root.parent
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(parent), str(outside)],
                           capture_output=True, check=True, timeout=15)
        else:
            parent.symlink_to(outside, target_is_directory=True)
        self.assert_blocked()
        self.assertTrue(sentinel.exists())


if __name__ == "__main__":
    unittest.main()
