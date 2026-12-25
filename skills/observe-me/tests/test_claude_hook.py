"""通过真实 Hook 进程验证聊天记录，标记、旧库和消息均在隔离环境中构造。"""

import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_database import Sandbox, database, state


class ClaudeHookTests(Sandbox):
    observation_enabled = False

    def hook(self, name, **values):
        event = {"session_id": "chat", "prompt_id": "p1", "hook_event_name": name, **values}
        result = self.cli("claude_hook.py", data=event)
        self.assertEqual((result.stdout, result.stderr), (b"", b""))

    def user(self, text, **values):
        self.hook("UserPromptSubmit", prompt=text, **values)

    def reply(self, text, index=0, final=True, message="m1", **values):
        self.hook("MessageDisplay", message_id=message, turn_id="t1", index=index,
                  final=final, delta=text, **values)

    def test_switch_and_control_messages(self):
        self.user("关闭时输入")
        self.assertFalse(self.root.parent.exists())
        state.set_enabled(True)
        self.reply("开关确认")
        self.user("/ac_start-observing")
        self.user("/ac_clear-observations")
        self.user("/ac_update-work-with-me")
        self.assertFalse(self.root.exists())
        self.user("要记录")
        self.user("/ac_stop-observing", prompt_id="stop")
        self.reply("停止确认", prompt_id="stop")
        state.set_enabled(False)
        self.reply("关闭后不再写入")
        self.user("关闭后输入", prompt_id="p2")
        self.assertEqual([r["content"] for r in self.rows()], ["要记录"])

    def test_verbatim_chat_and_distinct_short_answers(self):
        state.set_enabled(True)
        text = "  测试 token=synthetic-only\r\n```py\nprint('你好')\n```  "
        self.user(text)
        self.user(text)  # 相同事件重复投递。
        self.reply("1. 甲\n2. 乙")
        self.reply("1. 甲\n2. 乙")
        self.user("1", prompt_id="p2")
        self.user("1", prompt_id="p3")
        rows = self.rows("--session-id", "chat")
        self.assertEqual([r["content"] for r in rows], [text, "1. 甲\n2. 乙", "1", "1"])
        self.assertEqual([r["role"] for r in rows], ["user", "assistant", "user", "user"])
        self.assertEqual(rows[1]["turn_id"], "t1")
        self.assertEqual(rows[1]["prompt_id"], rows[0]["prompt_id"])
        self.assertEqual(self.rows("--role", "assistant"), [rows[1]])

    def test_no_attachments_automatic_context_or_tool_results(self):
        state.set_enabled(True)
        self.user("<ide_opened_file>FILE-MARK</ide_opened_file>\n"
                  "<ide_selection>CODE-MARK</ide_selection>\n"
                  "<system-reminder>SYS-MARK</system-reminder>\n正文\n[Image: source: PATH-MARK]",
                  attachments=[{"type": "image", "file_path": "IMG-MARK", "data": "BASE64-MARK"},
                               {"type": "document", "text": "PDF-MARK"}], transcript_path="LOG-MARK")
        self.reply("回复", tool_result="TOOL-MARK", thinking="THINK-MARK")
        self.hook("PostToolUse", tool_response="ignore")
        self.hook("Stop", last_assistant_message="不要重复记录")
        self.user("子代理", agent_id="agent", prompt_id="p2")
        self.user("<task-notification>完成</task-notification>", prompt_id="p3")
        self.user("<ide_selection>未闭合", prompt_id="p4")
        self.user("[Image #1]", prompt_id="p5")
        self.assertEqual([r["content"] for r in self.rows()], ["正文\n", "回复"])
        self.assertNotIn(b"-MARK", self.path.read_bytes())

    def test_paste_and_missing_prompt_ids(self):
        state.set_enabled(True)
        self.user('前<pasted_content id="x">\n行一\n行二\n</pasted_content id="x">后', prompt_id=None)
        self.user("同意", prompt_id=None)
        self.user("同意", prompt_id=None)
        self.reply("收到", prompt_id=None)
        self.assertEqual([r["content"] for r in self.rows()], ["前行一\n行二后", "同意", "同意", "收到"])

    def test_pasted_xml_is_chat_but_editor_selection_is_not(self):
        state.set_enabled(True)
        self.user('<ide_selection>忽略</ide_selection><pasted_content id="a">\n<file>示例</file>\n</pasted_content id="a">')
        self.assertEqual(self.rows()[0]["content"], "<file>示例</file>")

    def test_streams_are_isolated_and_replays_are_idempotent(self):
        state.set_enabled(True)
        for session in ("chat", "other"):
            self.user("问题", session_id=session)
            self.reply("第一行\n", final=False, session_id=session)
        previous = self.rows("--session-id", "chat")[-1]
        self.reply("第二行\n", index=1, final=False)
        self.reply("第二行\n", index=1, final=False)
        self.reply("", index=2)
        self.reply("多余的分段", index=3)
        self.reply("另一回答", index=1, session_id="other")
        current = self.rows("--session-id", "chat")[-1]
        self.assertEqual(current["content"], "第一行\n第二行\n")
        self.assertEqual(current["final"], 1)
        self.assertNotEqual(current["token"], previous["token"])
        self.cli("delete.py", data=[self.ref(previous)], success=False)
        self.assertEqual(self.rows("--session-id", "other")[-1]["content"], "第一行\n另一回答")

    def test_invalid_or_incomplete_event_is_silent(self):
        state.set_enabled(True)
        for payload in (b"not-json", [], {"hook_event_name": "UserPromptSubmit", "prompt": "missing id"}):
            result = self.cli("claude_hook.py", data=payload)
            self.assertEqual((result.stdout, result.stderr), (b"", b""))
        self.user([{"type": "image"}])
        self.reply("错误分段", index=-1)
        self.hook("MessageDisplay", delta="缺少元数据")
        state.marker().write_bytes(b"invalid")
        self.user("不会写入")
        self.assertEqual(state.marker().read_bytes(), b"invalid")
        self.assertFalse(self.root.exists())

    def test_v1_is_readable_and_upgrades_only_on_capture(self):
        self.root.mkdir(parents=True)
        db = sqlite3.connect(self.path)
        try:
            for statement in database.SCHEMA:
                db.execute(statement)
            db.execute("PRAGMA user_version = 1")
            db.execute("INSERT INTO observations(agent,created_at,content) VALUES ('old','2025-01-01','旧摘要')")
            db.commit()
        finally:
            db.close()
        before = self.path.read_bytes()
        old, = self.rows("--role", "summary")
        self.assertEqual(self.rows("--role", "user"), [])
        self.assertEqual(self.path.read_bytes(), before)
        state.set_enabled(True)
        self.user("新聊天")
        self.assertEqual(self.rows("--role", "summary")[0]["token"], old["token"])
        self.assertEqual(self.rows("--role", "user")[0]["content"], "新聊天")
        self.cli("delete.py", data=[self.ref(old)])
        self.assertEqual([r["content"] for r in self.rows()], ["新聊天"])


if __name__ == "__main__":
    unittest.main()
