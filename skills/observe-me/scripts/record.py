"""从标准输入接收一轮已脱敏的观察；成功时静默，不读取其他观察。"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database import ERRORS, connection, utc
from state import is_enabled


def validate(data: dict) -> dict:
    """核对输入结构；脱敏由观察者在调用前完成。未知元数据留空，不推算轮次。"""
    allowed = {"agent", "session_id", "turn", "observed_at", "content"}
    if not isinstance(data, dict) or not {"agent", "content"} <= data.keys() <= allowed:
        raise ValueError("字段不符")
    fields = {key: data.get(key) for key in allowed}
    for key in ("agent", "session_id", "content"):
        value = fields[key]
        if key == "session_id" and value is None:
            continue
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("无效文本")
        if key != "content" and ("\n" in value or "\r" in value):
            raise ValueError("元数据应为单行")
    turn = fields["turn"]
    if turn is not None and (type(turn) is not int or not 1 <= turn < 2**63):
        raise ValueError("轮次须为正整数")
    if fields["observed_at"] is not None:
        fields["observed_at"] = utc(fields["observed_at"])
    return fields


def record(data: dict) -> None:
    """将一次交互的完整摘要追加为一行，写入时间由脚本生成。"""
    # 关闭时连缓存目录也不创建；排队等待 SQLite 写锁时其他会话可能已关闭观察。
    if not is_enabled():
        return
    fields = validate(data)
    with connection(write=True, create=True) as db:
        if not is_enabled():
            return
        fields["created_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        db.execute("""INSERT INTO observations (agent, session_id, turn, observed_at, created_at, content)
                      VALUES (:agent, :session_id, :turn, :observed_at, :created_at, :content)""", fields)


if __name__ == "__main__":
    try:
        record(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except ERRORS:
        sys.exit("观察未保存，请检查输入和本地数据库。")
