"""用临时用户目录测试独立安装的采集脚本，不访问真实缓存。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "record.py"
sys.path.insert(0, str(SCRIPT.parent))
import record


SAMPLE = {
    "agent": "test-agent",
    "category": ["学习方式"],
    "type": "new",
    "context": "模拟讲解",
    "observation": "要求对照两个例子。",
    "hypothesis": "可能偏好对比学习。",
    "source": "用户主动提出",
}


class RecordingTests(unittest.TestCase):
    """覆盖首次创建、校验、原子发布和真实多进程竞争。"""

    def setUp(self):
        """同时隔离本进程和子进程使用的用户目录。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.root = self.home / ".aicode" / "observations"
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def run_script(self, data):
        """向独立进程传入模拟 JSON，返回标准输出、错误和退出码。"""
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT)],
            input=json.dumps(data, ensure_ascii=False).encode("utf-8"),
            env={**os.environ, "USERPROFILE": str(self.home), "HOME": str(self.home)},
            capture_output=True, timeout=30,
        )

    def test_concurrent_first_use_and_reuse(self):
        """同时启动多个进程，逐条校验完整性，再次使用时不覆盖旧数据。"""
        samples = [{**SAMPLE, "observation": f"模拟观察 {i}"} for i in range(24)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            for result in pool.map(self.run_script, samples):
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b"")
        self.assertTrue((self.root / "reviewed").is_dir())
        self.assertEqual(record.observation_dir(), self.root)
        paths = list((self.root / "pending").iterdir())
        self.assertEqual(len(paths), len(samples))
        saved = []
        for path in paths:
            self.assertRegex(path.name, r"^\d{8}-\d{6}-[0-9a-f]{32}\.json$")
            entry = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsNotNone(datetime.fromisoformat(entry.pop("timestamp")).tzinfo)
            saved.append(entry)
        self.assertCountEqual(saved, samples)

    def test_valid_types_and_optional_fields(self):
        """五种观察类型都允许保存；可选字段允许为空。"""
        for kind in ("new", "support", "supplement", "conflict", "negation"):
            path = record.record({**SAMPLE, "type": kind, "alternative": "可能仅限本次。", "related_rule": None})
            self.assertTrue(path.is_file())

    def test_reject_invalid_input_before_writing(self):
        """未知字段、非短摘要、非法类型不得进入观察缓存。"""
        for invalid in (None, {}, {"category": []}, {"category": "文本"}, {"source": None},
                        {"type": "unknown"}, {"agent": " "}, {"context": "a\nb"},
                        {"observation": "a" * 501}, {"raw_chat": "不应回显"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                record.record({**SAMPLE, **invalid} if invalid else invalid)
        result = self.run_script({**SAMPLE, "raw_chat": "not-for-logs"})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"not-for-logs", result.stderr)
        self.assertFalse(self.root.exists())

    def test_no_overwrite_or_partial_file(self):
        """同名冲突保留旧文件，写入失败不发布半份 JSON。"""
        path = record.record(SAMPLE)
        original = path.read_bytes()
        with self.assertRaises(FileExistsError):
            record.publish(path, {"other": True})
        with self.assertRaises(TypeError):
            record.publish(path.with_name("broken.json"), {"bad": object()})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_directory_conflict(self):
        """路径被普通文件占用时保留原文件，不回退到工作区。"""
        conflict = self.home / ".aicode"
        conflict.write_bytes(b"original")
        with self.assertRaises(OSError):
            record.record(SAMPLE)
        self.assertEqual(conflict.read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
