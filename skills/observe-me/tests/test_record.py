"""验证单轮摘要、客观元数据、多进程追加和异常输入。"""

import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_database import Sandbox, database, record


class RecordingTests(Sandbox):
    def test_disabled_before_first_write_and_between_turns(self):
        self.cli("state.py", "disable")
        self.cli("record.py", data={"agent": "example", "content": "关闭时跳过"})
        self.assertFalse(self.root.exists())
        self.cli("state.py", "enable")
        self.add("先前记录")
        self.cli("state.py", "disable")
        self.add("已打开的会话仍尝试写入")
        self.assertEqual([r["content"] for r in self.rows()], ["先前记录"])
        self.cli("state.py", "enable")
        self.add("继续记录")
        self.assertEqual([r["content"] for r in self.rows()], ["先前记录", "继续记录"])

    def test_stop_while_waiting_for_write_transaction(self):
        self.add("已有记录")

        def stop_before_lock(**options):
            # 在入口检查与事务开始之间确定性地模拟其他会话关闭观察。
            self.cli("state.py", "disable")
            return database.connection(**options)

        with patch.object(record, "connection", side_effect=stop_before_lock):
            self.add("不应写入")
        self.assertEqual([row["content"] for row in self.rows()], ["已有记录"])

    def test_concurrent_first_use_and_reuse(self):
        def submit(number):
            result = self.cli("record.py", data={"agent": f"agent-{number % 3}", "content": str(number)})
            self.assertEqual(result.stdout, b"")

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(submit, range(24)))
        self.add("后续交互")
        rows = self.rows()
        self.assertEqual(len({row["id"] for row in rows}), 25)
        self.assertCountEqual([r["content"] for r in rows], [str(n) for n in range(24)] + ["后续交互"])

    def test_multiline_without_inferred_metadata(self):
        text = "背景：" + "对照示例。" * 300 + "\n\n用户选择第二项，并说明原因。"
        self.cli("record.py", data={"agent": "demo", "content": text})
        row, = self.rows()
        self.assertEqual(row["content"], text)
        self.assertTrue(row["created_at"].endswith("+00:00"))
        for field in ("session_id", "turn", "observed_at"):
            self.assertIsNone(row[field])

    def test_invalid_data_not_saved_or_echoed(self):
        for fields in ({"turn": True}, {"turn": 0}, {"agent": " "}, {"session_id": "a\nb"},
                       {"observed_at": "2026-01-01"}, {"hypothesis": "unexpected"}, {"content": "\n"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.add(**fields)
        for invalid in (b"not-for-logs", {"agent": "a", "raw_chat": "not-for-logs"}):
            result = self.cli("record.py", data=invalid, success=False)
            self.assertNotIn(b"not-for-logs", result.stderr)
        self.assertFalse(self.root.exists())


if __name__ == "__main__":
    unittest.main()
