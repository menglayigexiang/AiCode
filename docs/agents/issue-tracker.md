# 任务管理规范

本项目用仓库内的本地 Markdown 文件管理需求和任务。技能要求发布需求或任务时，按以下约定写入文件，不创建 GitHub Issue。

## 文件组织与操作

- 每个功能使用独立目录 `.scratch/<feature-slug>/`，首次写入时再创建。
- 需求规格写入该目录下的 `spec.md`。
- 实施任务分别写入 `issues/<NN>-<slug>.md`，每个功能从 `01` 开始编号，一项任务一个文件。
- 读取任务时，按用户提供的路径，或在对应功能目录内按编号查找。不同功能有相同编号且无法确定目标时，先确认所属功能。
- 普通任务在文件顶部用 `Status:` 记录[任务分类标签](triage-labels.md)，例如 `Status: needs-triage`。
- 更新时保留已有讨论，评论和补充说明追加在文件末尾的 `## Comments` 下。

## Wayfinder 任务管理

使用 `/wayfinder` 时，以 `.scratch/<effort>/map.md` 记录笔记、已有决策和待解问题。每个子任务单独写入同目录下的 `issues/NN-<slug>.md`，正文写明要解决的问题。

1. 在文件顶部用 `Type:` 标明 `research`、`prototype`、`grilling` 或 `task`。有前置依赖时，用 `Blocked by: 01, 02` 列出同一目录内的任务编号。
2. 按编号从小到大选择第一个未解决、未领取且所有前置任务均已标记为 `resolved` 的任务。没有前置依赖的任务可直接参与选择。
3. 开始工作前先保存 `Status: claimed`。Wayfinder 子任务的 `Status:` 表示执行进度，与普通任务的分类标签用途不同。
4. 完成后在 `## Answer` 下追加答案，设置 `Status: resolved`，并在 `map.md` 的 `## Decisions so far` 下追加结论摘要和任务链接。

## 权限约束

任务分类或领取状态不等于修改授权。修改代码、沉淀正式内容及推送前，仍须遵循[项目规则](../../AGENTS.md)和用户授权要求。
