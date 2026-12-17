"""用临时缓存和公开 CLI 验证审核操作；用户授权和语义判断由技能执行。"""

import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "observe-me" / "tests"))
from test_database import Sandbox


class ReviewTests(Sandbox):
    def test_deferred_and_new_records_survive_review(self):
        for text in ("已采用", "未采纳", "无须更新", "一项继续观察"):
            self.cli("record.py", data={"agent": "example", "content": text})
        stats, = self.rows("--count")
        self.add("审核期间新到")
        batch = self.rows("--max-id", str(stats["max_id"]))
        self.assertEqual(len(batch), stats["count"])
        refs = [self.ref(row) for row in batch[:3]]
        result = self.cli("delete.py", data=refs)
        self.assertEqual(json.loads(result.stdout), {"deleted": 3})
        self.assertEqual([r["content"] for r in self.rows()], ["一项继续观察", "审核期间新到"])
        self.assertFalse((self.root / "reviewed").exists())

    def test_interruption_and_conflicting_review_keep_unresolved_items(self):
        self.add("尚未解决")
        self.add("另一审核者完成")
        before = self.rows()
        self.assertEqual(self.rows(), before)  # 中断后重新查询，不隐式标记为已审。
        refs = list(map(self.ref, before))
        self.cli("delete.py", data=refs[1:])
        self.cli("delete.py", data=refs, success=False)
        self.assertEqual(self.rows(), before[:1])

    def test_competing_reviewers(self):
        self.add("共同证据")
        self.add("保留")
        common, retained = self.rows()

        def attempt():
            return self.cli("delete.py", data=[self.ref(common)], success=None).returncode

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
        self.assertEqual(sorted(f.result() for f in futures), [0, 1])
        self.assertEqual(self.rows(), [retained])


if __name__ == "__main__":
    unittest.main()
