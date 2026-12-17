"""删除仅接受已经展示的记录清单，批次内任一冲突均须回滚。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_database import Sandbox


class DeleteTests(Sandbox):
    def test_invalid_or_duplicate_references(self):
        self.add()
        before = self.rows()
        ref = self.ref(before[0])
        for invalid in ([], {}, [1], [before[0]], [ref, ref], [{**ref, "id": True}], [{**ref, "token": "*"}]):
            with self.subTest(invalid=invalid):
                self.cli("delete.py", data=invalid, success=False)
        self.assertEqual(self.rows(), before)

    def test_changed_item_rolls_back_whole_batch(self):
        self.add("甲")
        self.add("乙")
        before = self.rows()
        first, second = map(self.ref, before)
        self.cli("delete.py", data=[first, {**second, "token": "0" * 64}], success=False)
        self.assertEqual(self.rows(), before)
        self.cli("delete.py", data=[second])
        self.assertEqual(self.rows(), before[:1])
        self.add("丙")
        self.assertGreater(self.rows()[-1]["id"], second["id"])

    def test_does_not_keep_reviewed_text_in_database_pages(self):
        text = "disposable-test-observation-" * 400
        self.add(text)
        self.assertIn(b"disposable-test-observation-", self.path.read_bytes())
        self.cli("delete.py", data=[self.ref(self.rows()[0])])
        self.assertEqual(self.rows(), [])
        self.assertNotIn(b"disposable-test-observation-", self.path.read_bytes())

    def test_rebuilt_database_reusing_id(self):
        self.add("原始记录")
        pending = self.ref(self.rows()[0])
        self.path.unlink()
        self.add("新记录")
        self.cli("delete.py", data=[pending], success=False)
        self.assertEqual(self.rows()[0]["content"], "新记录")


if __name__ == "__main__":
    unittest.main()
