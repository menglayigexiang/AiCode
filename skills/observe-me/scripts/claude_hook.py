"""Claude Code 同步 Hook：仅收集主会话聊天文字，静默退出，不改变界面或模型上下文。"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from database import ERRORS
from record import record
from state import is_enabled

# VS Code 会把选区、打开的文件等作为封装块放入 prompt，而非 attachments。
_CONTEXT = r"ide_selection|ide_opened_file|system-reminder|file|attachment|attached_file|image|document"
_BLOCK = re.compile(rf"<(?P<tag>{_CONTEXT})(?:\s[^>]*)?>.*?</(?P=tag)>\r?\n?", re.DOTALL)
_UNRESOLVED = re.compile(rf"</?(?:{_CONTEXT})(?=[\s>/]|$)")
_ATTACHMENT = re.compile(r"(?m)^\[(?:Image|Document|File)(?:: (?:source: )?[^\r\n]*| #\d+)\]\r?\n?")
_PASTE = re.compile(r'<pasted_content id="(?P<id>[^"\n]+)">\r?\n?(.*?)\r?\n?</pasted_content id="(?P=id)">', re.DOTALL)
_AUTOMATIC = ("<task-notification", "<agent-message", "<cross-session-message", "<teammate-message",
              "<local-command-stdout", "[SYSTEM NOTIFICATION", "[Request interrupted by user")
_CONTROL = re.compile(r"^/ac_(?:start-observing|stop-observing|clear-observations|update-work-with-me)(?:\s|$)")


def prompt_text(prompt: str) -> str:
    """移除平台包装，保留手写或粘贴的正文；遇到不完整的附件边界则跳过。"""
    # 粘贴的代码可能本来就包含 XML 标签，不能把它误判为 IDE 附加块。
    parts = []
    offset = 0
    for paste in _PASTE.finditer(prompt):
        parts.append(prompt[offset:paste.start()])
        parts.append(paste.group(2))
        offset = paste.end()
    parts.append(prompt[offset:])
    for i in range(0, len(parts), 2):
        parts[i] = _ATTACHMENT.sub("", _BLOCK.sub("", parts[i]))
        if _UNRESOLVED.search(parts[i]):
            return ""
    if parts[0].lstrip().startswith(_AUTOMATIC) or _CONTROL.match(parts[0].lstrip()):
        return ""
    return "".join(parts)


def capture(event: dict) -> None:
    """按事件选择允许写入的字段，不读取附件、工具结果或会话日志。"""
    if not isinstance(event, dict) or event.get("agent_id") or not event.get("session_id"):
        return
    name = event.get("hook_event_name")
    data = {"agent": "claude-code", "session_id": event["session_id"],
            "prompt_id": event.get("prompt_id"), "turn_id": event.get("turn_id")}
    if name == "UserPromptSubmit":
        if not isinstance(event.get("prompt"), str):
            return
        text = prompt_text(event["prompt"])
        if not text.strip():
            return
        data.update(role="user", content=text)
    elif name == "MessageDisplay":
        # SDK 通常只发一段；终端按 index 发送多段，最后一段可能为空。
        if not all(key in event for key in ("message_id", "index", "final", "delta")):
            return
        data.update(role="assistant", message_id=event["message_id"], batch_index=event["index"],
                    final=event["final"], content=event["delta"])
    else:
        return
    record(data, require_prompt=name == "MessageDisplay")


if __name__ == "__main__":
    try:
        if is_enabled():
            capture(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except ERRORS:
        # 不把原文或故障信息注入对话，也不因记录失败阻塞用户消息。
        pass
