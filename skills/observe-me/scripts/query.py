"""按行为时间读取观察，输出 UTF-8 JSON Lines；不初始化、不修改缓存。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database import ERRORS, cache_dir, connection, fingerprint, utc


def arguments() -> argparse.Namespace:
    """限定查询条件；时间为带时区的 ISO 8601，起点包含、终点不包含。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent")
    parser.add_argument("--session-id", help="按会话查询，按消息首次写入的编号还原顺序")
    parser.add_argument("--role", choices=("user", "assistant", "summary"), help="按聊天角色或旧摘要筛选")
    parser.add_argument("--id", type=int, help="按单条记录编号复核")
    parser.add_argument("--from", dest="start", help="起始时间（含）")
    parser.add_argument("--to", dest="end", help="结束时间（不含）")
    parser.add_argument("--max-id", type=int, help="本轮快照的最大编号（含）")
    parser.add_argument("--limit", type=int, help="本批最多返回的条数")
    parser.add_argument("--offset", type=int, default=0, help="跳过的记录数")
    parser.add_argument("--count", action="store_true", help="统计筛选后的总条数及最大编号，不分页")
    args = parser.parse_args()
    if args.offset < 0 or (args.limit is not None and args.limit <= 0):
        parser.error("分页参数无效")
    return args


def emit(data: dict) -> None:
    """每行只输出一个 JSON 对象，内容中的换行由 JSON 转义。"""
    sys.stdout.buffer.write((json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8"))


def query(args: argparse.Namespace) -> None:
    """在单次只读事务内按条件查询；时间相同时按写入编号稳定排序。"""
    root = cache_dir()
    if any((root / name).is_dir() for name in ("pending", "reviewed")):
        print("检测到旧版缓存目录；未读取、迁移或删除旧 JSON。", file=sys.stderr)

    time = "coalesce(observed_at, created_at)"
    filters = [("agent = ?", args.agent), ("session_id = ?", args.session_id),
               ("id = ?", args.id), ("id <= ?", args.max_id),
               (f"{time} >= ?", utc(args.start) if args.start is not None else None),
               (f"{time} < ?", utc(args.end) if args.end is not None else None)]
    conditions = [clause for clause, value in filters if value is not None]
    values = [value for _, value in filters if value is not None]
    with connection() as db:
        # 旧库只有摘要。只读查询不升级数据库，也不改动审核校验值。
        if db is not None and args.role:
            if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                if args.role != "summary":
                    conditions.append("0")
            elif args.role == "summary":
                conditions.append("role IS NULL")
            else:
                conditions.append("role = ?")
                values.append(args.role)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        if args.count:
            total, maximum = (0, 0)
            if db is not None:
                total, maximum = db.execute(
                    "SELECT count(*), coalesce(max(id), 0) FROM observations" + where, values
                ).fetchone()
            emit({"count": total, "max_id": maximum})
        elif db is not None:
            order = "id" if args.session_id is not None else f"{time}, id"
            sql = f"SELECT * FROM observations{where} ORDER BY {order} LIMIT ? OFFSET ?"
            for row in db.execute(sql, [*values, args.limit or -1, args.offset]):
                emit({**dict(row), "token": fingerprint(row)})


if __name__ == "__main__":
    try:
        query(arguments())
    except ERRORS:
        sys.exit("查询未完成，请核对筛选条件和本地数据库；不要使用不完整的结果。")
