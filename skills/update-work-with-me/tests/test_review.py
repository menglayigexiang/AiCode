"""验证审核脚本与采集脚本之间的本地文件约定。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "review.py"
sys.path.insert(0, str(SCRIPT.parent))
import review
import record


SAMPLE = {
    "agent": "example", "category": ["沟通"], "type": "supplement",
    "context": "模拟任务", "observation": "要求提供短例子。",
    "hypothesis": "可能偏好简短示例。", "source": "用户纠正",
}


class ReviewTests(unittest.TestCase):
    """所有操作指向临时用户目录，不读取或归档本机真实观察。"""

    def setUp(self):
        """创建一条待审记录，并隔离脚本进程的主目录。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.pending = record.record(SAMPLE)
        self.reviewed = self.pending.parent.parent / "reviewed" / self.pending.name

    def run_review(self, *args):
        """在独立进程中运行指定审核子命令及参数。"""
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), *args],
            env={**os.environ, "USERPROFILE": str(self.home), "HOME": str(self.home)},
            capture_output=True, timeout=30,
        )

    def test_list_and_archive_preserve_evidence(self):
        """采纳与否只改变归档结果，保留观察内容及时间。"""
        for decision in ("accepted", "rejected"):
            result = self.run_review("pending")
            self.assertEqual(result.returncode, 0, result.stderr)
            before = json.loads(result.stdout)
            self.assertEqual(before["observation"], SAMPLE["observation"])
            result = self.run_review("archive", before["file"], decision)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(review.entries("pending")), [])
            history = [json.loads(line) for line in self.run_review("reviewed").stdout.splitlines()]
            after = next(item for item in history if item["file"] == before["file"])
            self.assertEqual(after.pop("decision"), decision)
            self.assertTrue(after.pop("reviewed_at"))
            self.assertEqual(after, before)
            if decision == "accepted":
                record.record(SAMPLE)

    def test_snapshot_excludes_new_observations_and_keeps_deferred(self):
        """采集与审核交错时，快照外的新记录和未决定的旧记录均留待下次。"""
        record.record(SAMPLE)
        snapshot = review.entries("pending")
        first = next(snapshot)
        new = record.record(SAMPLE)
        review.archive(first["file"], "accepted")
        remaining = list(snapshot)
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0]["file"], new.name)
        self.assertCountEqual([row["file"] for row in review.entries("pending")],
                              [remaining[0]["file"], new.name])

    def test_competing_reviewers(self):
        """两个进程对同一条记录作相反决定时，只能发布一份结果。"""
        decisions = ["accepted", "rejected"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(self.run_review, "archive", self.pending.name, d) for d in decisions]
            codes = [task.result().returncode for task in tasks]
        self.assertEqual(codes.count(0), 1)
        self.assertEqual(review.read_entry(self.reviewed, True)["decision"], decisions[codes.index(0)])
        self.assertFalse(self.pending.exists())

    def test_failed_archive_keeps_pending_and_history(self):
        """归档写入失败或目标已存在时，不得清除待审原件或覆盖历史。"""
        original = self.pending.read_bytes()
        with patch.object(review, "publish", side_effect=OSError), self.assertRaises(OSError):
            review.archive(self.pending.name, "accepted")
        self.assertEqual(self.pending.read_bytes(), original)
        self.reviewed.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            review.archive(self.pending.name, "rejected")
        self.assertEqual(self.reviewed.read_bytes(), b"existing")
        self.assertEqual(self.pending.read_bytes(), original)
        result = self.run_review("pending")
        self.assertIn(b"Conflicting archive", result.stderr)
        self.assertEqual(json.loads(result.stdout)["file"], self.pending.name)

    def test_interrupted_after_publication(self):
        """归档已完成但待审副本未移除时，原始证据可查且不重复审核。"""
        original = self.pending.read_bytes()
        review.archive(self.pending.name, "accepted")
        self.pending.write_bytes(original)  # 模拟移除前进程退出的磁盘状态。
        self.assertEqual(list(review.entries("pending")), [])
        self.assertEqual(list(review.entries("reviewed"))[0]["decision"], "accepted")
        self.assertEqual(self.pending.read_bytes(), original)

    def test_invalid_targets_and_unfinished_files(self):
        """拒绝目录穿越和未知操作；忽略未发布、损坏的输入。"""
        for filename in ("../" + self.pending.name, str(self.pending), "*.json"):
            with self.assertRaises(ValueError):
                review.archive(filename, "accepted")
        with self.assertRaises(ValueError):
            review.archive(self.pending.name, "defer")
        self.pending.with_suffix(".tmp").write_bytes(b"partial")
        bad = record.record(SAMPLE)
        bad.write_bytes(b"not-json")
        result = self.run_review("pending")
        self.assertIn(bad.name.encode(), result.stderr)
        self.assertEqual(json.loads(result.stdout)["file"], self.pending.name)
        self.assertTrue(bad.exists())


if __name__ == "__main__":
    unittest.main()
