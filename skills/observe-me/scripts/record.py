"""从标准输入接收一条聊天正文或回复分段。兼容旧摘要；不分析、改写或回显正文。"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database import CHAT_COLUMNS, ERRORS, connection, utc
from state import is_enabled


def validate(data: dict) -> dict:
    """只接受约定字段。没有可靠标识时不按正文猜测轮次或重复消息。"""
    allowed = {"agent", "session_id", "turn", "observed_at", "content", *CHAT_COLUMNS}
    if not isinstance(data, dict) or not {"agent", "content"} <= data.keys() <= allowed:
        raise ValueError("字段不符")
    fields = {key: data.get(key) for key in allowed}
    role = fields["role"]
    if role not in (None, "user", "assistant"):
        raise ValueError("无效角色")
    required = {"agent", "session_id"} if role else {"agent"}
    for key in ("agent", "session_id", "prompt_id", "turn_id", "message_id"):
        value = fields[key]
        if value is None and key not in required:
            continue
        if not isinstance(value, str) or not value.strip() or any(c in value for c in "\r\n\x00"):
            raise ValueError("无效标识")
    if role is None and any(fields[key] is not None for key in CHAT_COLUMNS):
        raise ValueError("消息缺少角色")
    index = fields["batch_index"]
    if index is not None or fields["final"] is not None:
        if (role != "assistant" or not fields["message_id"] or type(index) is not int
                or not 0 <= index < 2**63 or type(fields["final"]) is not bool):
            raise ValueError("无效回复分段")
    elif role:
        fields["final"] = True
    # 最后一段可以是空串；换行和缩进是正文的一部分，不能 strip 后写入。
    text = fields["content"]
    if not isinstance(text, str) or "\x00" in text or (index is None and not text.strip()):
        raise ValueError("无效文本")
    turn = fields["turn"]
    if turn is not None and (type(turn) is not int or not 1 <= turn < 2**63):
        raise ValueError("轮次须为正整数")
    if fields["observed_at"] is not None:
        fields["observed_at"] = utc(fields["observed_at"])
    return fields


def record(data: dict, *, require_prompt: bool = False) -> None:
    """按事件标识去重。require_prompt 防止记录开启前或被排除的请求产生的回复。"""
    if not is_enabled():
        return
    fields = validate(data)
    with connection(write=True, create=not require_prompt) as db:
        if db is None or not is_enabled():
            return
        if require_prompt and not fields["batch_index"]:
            # 只匹配标识，不读取聊天正文。旧客户端缺少 prompt_id 时仅能关联到会话。
            found = db.execute("""SELECT 1 FROM observations WHERE agent = :agent
                                  AND session_id = :session_id AND role = 'user'
                                  AND (:prompt_id IS NULL OR prompt_id = :prompt_id OR prompt_id IS NULL)
                                  LIMIT 1""", fields).fetchone()
            if not found:
                return
        if fields["batch_index"]:
            # 只追加相邻分段。重复、乱序或已删除的消息不能覆盖原文或重新建行。
            db.execute("""UPDATE observations SET content = content || :content,
                              batch_index = :batch_index, final = :final
                          WHERE agent = :agent AND session_id = :session_id AND role = 'assistant'
                            AND message_id = :message_id AND turn_id IS :turn_id
                            AND batch_index = :batch_index - 1 AND final = 0""", fields)
            return
        fields["created_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        db.execute("""INSERT INTO observations (agent, session_id, turn, observed_at, created_at,
                         content, role, prompt_id, turn_id, message_id, batch_index, final)
                      VALUES (:agent, :session_id, :turn, :observed_at, :created_at,
                         :content, :role, :prompt_id, :turn_id, :message_id, :batch_index, :final)
                      ON CONFLICT DO NOTHING""", fields)


if __name__ == "__main__":
    try:
        record(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except ERRORS:
        sys.exit("记录未保存，请检查输入和本地数据库。")
