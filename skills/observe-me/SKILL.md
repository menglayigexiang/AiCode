---
name: observe-me
description: 用户询问本机聊天记录的工作方式、脚本接入或故障时参考。日常采集由平台事件脚本完成，无须模型逐轮调用。
---

# 本地聊天记录

默认关闭。仅由用户主动调用 `/ac_start-observing`、`/ac_stop-observing` 切换。开启后只记录聊天正文及必要的会话、消息、时间和顺序信息，保留简短回复、手动输入和粘贴的文本，不筛选价值、不总结、不脱敏。正文中出现的敏感信息也会原样保存。

## 脚本接入

- Claude Code：在用户设置中为 `UserPromptSubmit` 和 `MessageDisplay` 注册同一同步 `command` Hook。用可信 Python 的绝对路径和参数 `-I -B <已安装的 observe-me 目录>/scripts/claude_hook.py`，通过标准输入接收事件，不修改显示内容。不要再注册 `Stop` 重复采集。
- 只取主会话的用户 `prompt` 和助手 `delta`。排除附件、图片、文档、IDE 自动上下文、系统消息和工具事件；不打开引用的文件或会话日志。跳过能识别的管理命令和自动通知。正文与附件边界不完整时跳过。
- 按实际标识关联请求与回复。同一消息按分段序号追加，重复投递不重复写入；缺少请求标识时只按会话关联，不按内容去重。`final=0` 表示回复尚不完整。
- 其他平台可由可信事件脚本通过标准输入向 `scripts/record.py` 传入 UTF-8 JSON：`agent`、`session_id`、`role`（`user` 或 `assistant`）、`content`，以及可用的 `prompt_id`、`turn_id`、`message_id`。缺少平台接入时不让模型代录。

## 本机管理

开关由 `scripts/state.py` 管理。关闭、标记异常或写入失败时跳过，不阻塞对话、不另存。开启后首次写入才初始化或升级 `~/.aicode/observations/observations.db`，保留旧摘要。

只在用户主动审核时由 `/ac_update-work-with-me` 分析历史。为避免把审核对话写回或使清理快照失效，建议先关闭记录。清空缓存须由 `/ac_clear-observations` 单独确认；不自动上传或删除。
