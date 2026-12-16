# 任务分类标签

当技能要求对任务分类时，按下表将标准角色映射为实际标签，写入普通任务文件顶部的 `Status:` 字段。

| 标准角色 | 实际标签 | 中文含义 |
| --- | --- | --- |
| `needs-triage` | `needs-triage` | 等待维护者分析和评估 |
| `needs-info` | `needs-info` | 信息不足，等待提出者补充 |
| `ready-for-agent` | `ready-for-agent` | 需求明确，适合交给 Agent 实现 |
| `ready-for-human` | `ready-for-human` | 需要人工实现 |
| `wontfix` | `wontfix` | 已决定不予处理 |

分类标签说明任务的处理条件。Wayfinder 子任务的领取与完成状态按[任务管理规范](issue-tracker.md)记录。
