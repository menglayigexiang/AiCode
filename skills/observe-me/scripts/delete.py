"""只删除已获授权的观察；标准输入为非空的 [{"id": 编号, "token": 查询校验值}]。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database import ERRORS, connection, fingerprint


def delete(items: list) -> int:
    """同一写事务内逐条复核并删除，任一原件不符则全部回滚。"""
    if not isinstance(items, list) or not items:
        raise ValueError("需要明确的记录清单")
    with connection(write=True) as db:
        if db is None:
            raise ValueError("缓存不存在")
        for item in items:
            if not isinstance(item, dict) or item.keys() != {"id", "token"}:
                raise ValueError("只接受编号和校验值")
            number = item["id"]
            if type(number) is not int or number <= 0 or not re.fullmatch("[0-9a-f]{64}", item["token"]):
                raise ValueError("记录标识无效")
            row = db.execute("SELECT * FROM observations WHERE id = ?", (number,)).fetchone()
            if row is None or fingerprint(row) != item["token"]:
                raise ValueError("原件已变化或不存在")
            db.execute("DELETE FROM observations WHERE id = ?", (number,))
    return len(items)


if __name__ == "__main__":
    try:
        count = delete(json.loads(sys.stdin.buffer.read().decode("utf-8")))
        print(json.dumps({"deleted": count}))
    except ERRORS:
        sys.exit("未完成删除，请重新核对待审清单。")
