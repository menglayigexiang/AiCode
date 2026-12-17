"""验证按时间、来源和本轮编号范围查询，不触碰旧版文件。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_database import Sandbox


class QueryTests(Sandbox):
    def test_order_time_range_and_filters(self):
        self.add("后", agent="B", session_id="s", turn=7, observed_at="2025-03-01T01:00:00Z")
        self.add("先", session_id="s", turn=3, observed_at="2025-03-01T08:00:00+08:00")
        self.add("同一时间", session_id="other", observed_at="2025-03-01T00:00:00Z")
        self.assertEqual([r["id"] for r in self.rows()], [2, 3, 1])
        row, = self.rows("--from", "2025-03-01T00:00:00Z", "--to", "2025-03-01T01:00:00Z",
                         "--session-id", "s", "--agent", "example")
        self.assertEqual(row["turn"], 3)
        self.assertEqual(self.rows("--id", "2"), [row])
        self.assertEqual(self.rows("--agent", "' OR 1=1 --"), [])
        self.cli("query.py", "--from", "not-a-date", success=False)
        self.cli("query.py", "--limit", "-1", success=False)

    def test_paging_excludes_late_arrivals(self):
        for i in range(5):
            self.add(str(i))
        stats, = self.rows("--count")
        self.assertEqual(stats, {"count": 5, "max_id": 5})
        self.add("后写入的更早事件", observed_at="2001-01-01T10:00:00Z")
        rows = []
        for offset in range(0, stats["count"], 2):
            rows.extend(self.rows("--max-id", str(stats["max_id"]), "--offset", str(offset), "--limit", "2"))
        self.assertEqual([r["content"] for r in rows], list("01234"))

    def test_legacy_data_reported_without_import_or_deletion(self):
        old = self.root / "pending" / "old.json"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"legacy")
        result = self.cli("query.py")
        self.assertTrue(result.stderr)
        self.assertEqual(result.stdout, b"")
        self.add()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(old.read_bytes(), b"legacy")


if __name__ == "__main__":
    unittest.main()
