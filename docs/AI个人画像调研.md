# AI 个人画像调研：换一个 Agent，如何接续已有的协作经验？

**调研日期：2026-12-16** · 面向 AiCode 的使用者和维护者。依据项目仓库、官方文档和发布说明整理，未安装或实测第三方产品。本文记录调研结论和设计建议，不修改现行规则，也不代表建议中的功能已经实现。

## 结论先行

AiCode 要解决的是：**换了 Agent 或电脑，用户不必重新解释自己习惯怎样工作，也不必重新解决已经验证过的问题。**

建议先沿用 GitHub 仓库和 Markdown，把已确认、适合公开的画像随技能一起分发。日常观察留在本地待审区，只有用户主动发起审核并同意具体改动后，才更新正式画像、规则或技能。第一步不需要引入独立的记忆服务。

本次调研中，最值得分别借鉴的是：

- **画像写什么**：看 [Adaptive Agent 的画像模板](https://github.com/truenorth-lj/adaptive-agent-skill/blob/main/templates/user_profile.md)。
- **谁能决定什么生效**：看 [Piia Engram 的审核机制](https://github.com/Patdolitse/piia-engram/blob/main/docs/user-guide.md) 和 [Global Agent Memory 的候选区](https://github.com/ozankasikci/global-agent-memory)。
- **怎样从反复纠正中找到习惯**：看 [Self Review](https://github.com/nvie/skills/blob/main/skills/self-review/SKILL.md)。
- **怎样把成功经验变成可复用技能**：看 [Skill Extractor](https://github.com/surenode-ai/skill-extractor)。

没有查到一个方案能在默认配置下同时满足：只下载技能、复制规则即可接入；跨 Agent 共用画像；只缓存脱敏摘要；所有正式变更都由本人批准。

## 1. 画像到底存在哪里？

同一个技能能在多个 Agent 上安装，并不代表它们读的是同一份画像。判断是否真正共享，先看**正式数据保存在哪里，以及新 Agent 从哪里读取它**。

| 方案 | 画像或记忆的实际位置 | 更换 Agent 后怎样接续 |
| --- | --- | --- |
| [Adaptive Agent Skill](https://github.com/truenorth-lj/adaptive-agent-skill/blob/main/skills/build-user-profile/SKILL.md) | 仓库里的 `templates/user_profile.md` 是空模板。生成的画像写入当前 Agent 的记忆系统，并在记忆索引中登记；未规定统一路径。 | 新 Agent 能使用同一套生成方法，但不一定能读取原画像。 |
| [Piia Engram](https://github.com/Patdolitse/piia-engram) | 用户主目录下的 `~/.engram/identity/`，画像、偏好、质量标准、信任边界分别保存在 JSON 文件中。 | 同一台电脑上，配置为连接同一本地存储的客户端可通过 MCP 共享。换电脑仍需迁移或同步数据。 |
| [Global Agent Memory](https://github.com/ozankasikci/global-agent-memory) | 用户指定的本地文档库（Vault），每条记忆是一份带 YAML 元数据的 Markdown。SQLite 索引可重建。 | 多个客户端连接同一文档库；检索默认考虑项目范围，项目惯例不必变成个人通用偏好。 |
| [Supermemory](https://supermemory.ai/docs/concepts/user-profiles) | 由记忆服务按命名空间维护画像，客户端通过 API 获取。官方接口文档未给出底层物理存储路径。 | 客户端需获得同一命名空间的访问权。接入同一服务但选择不同命名空间，读到的仍是不同画像。 |
| [ECC Continuous Learning v2](https://github.com/affaan-m/ECC/blob/main/skills/continuous-learning-v2/SKILL.md) | 默认在 `~/.local/share/ecc-homunculus/` 下区分全局与项目观察和行为模式，可受 `XDG_DATA_HOME` 影响。 | 保存的是分散的行为模式，而非一份完整人物档案。跨项目复用需要区分适用范围。 |

### 两种有参考价值的拆分方式

**按用途拆分。** [Piia Engram 的发布说明](https://pypi.org/project/piia-engram/)把身份信息与实践经验分开：

```text
~/.engram/
├── identity/
│   ├── profile.json            # 个人背景
│   ├── preferences.json        # 工作与沟通偏好
│   ├── quality_standards.json  # 对交付质量的要求
│   └── trust_boundaries.json   # 哪些事需要本人决定
└── knowledge/
    ├── lessons.json            # 经验和教训
    ├── decisions.json          # 决策及理由
    └── domains.json            # 专业领域知识
```

**按时效拆分。** [Supermemory](https://supermemory.ai/docs/concepts/user-profiles) 区分长期事实（`static`）和近期动态（`dynamic`）。例如，“习惯先讨论设计再开始编码”和“这周正在学某个框架”不应有相同的有效期。前者可在确认后长期使用，后者应带日期，并在过期后重新确认。

## 2. 什么值得写入画像？

[Adaptive Agent 的模板](https://github.com/truenorth-lj/adaptive-agent-skill/blob/main/templates/user_profile.md)覆盖角色与关注点、技术能力、工作风格、沟通偏好和近期兴趣。对 AiCode，更重要的是分清每条信息应该影响什么。

| 信息 | 示例（仅作说明） | 建议归属 |
| --- | --- | --- |
| 专业背景和当前能力 | 熟悉某框架的日常开发，正在学习性能分析 | 个人画像，注明最近确认日期 |
| 思维和沟通偏好 | 选型时希望先听推荐，再比较利弊 | 个人画像，标注适用场景 |
| 明确的授权边界 | 修改代码前必须取得同意 | 正式工作规则，不因推测出的偏好而放宽 |
| 特定项目约定 | 某仓库要求一种分支命名格式 | 该项目的规则，不推广到所有项目 |
| 经验证的操作流程 | 某类任务的处理步骤和成功判据 | 经验文档；高频复用时再考虑形成技能 |
| 一次性要求 | 今天赶时间，只给结论 | 当前会话，不作为长期画像 |

画像适合记录**能改变协作方式、能说明适用范围、将来能被修正**的信息。不要根据一次技术提问就断言用户不熟悉该领域，也不要把使用者套用仓库默认偏好理解为确认其个人身份。

## 3. 自动学习和人工审核如何配合？

最关键的区别是：**能在事后删除，不等于经过审核才生效。** 还要检查待审信息是否已被发送给模型、用于检索或带入下一次会话。

| 方案 | 观察与审核方式 | 对 AiCode 的启示 |
| --- | --- | --- |
| [Piia Engram](https://github.com/Patdolitse/piia-engram/blob/main/docs/user-guide.md) | 身份和偏好变更须本地审核；默认会自动接受部分低、中风险知识。`ENGRAM_APPROVAL=strict` 可对长期知识写入启用严格审核，但会话检查点仍可能未经审核进入恢复上下文。 | 明确区分待审观察、会话续接信息和已确认画像。 |
| [Global Agent Memory](https://github.com/ozankasikci/global-agent-memory) | Agent 提交候选记忆，批准后才激活；可通过面板审核。文档未证实会自动分析所有对话。 | 候选区与正式区分离，普通协作只读正式区。 |
| [Self Review](https://github.com/nvie/skills/blob/main/skills/self-review/SKILL.md) | 主动调用后分析历史会话，查找重复纠正和跨项目证据，逐条展示拟写内容，允许批准、修改或跳过。 | 借鉴逐条审核，但用脱敏摘要代替集中收集原始聊天记录。 |
| [Skill Extractor](https://github.com/surenode-ai/skill-extractor) | 从 Claude Code、Codex 等会话提取候选技能，进入本地审核队列，经批准后写成 `SKILL.md`。默认分析后端可能把会话片段发送给外部模型。 | 借鉴候选列表和编辑后采纳的流程，不照搬数据采集方式。 |
| [skillmem](https://github.com/liza-studio/skillmem) | 多个 Agent 可共用本地记忆。未批准内容仍可能被检索并作为“不可信数据”提供给模型。 | 如果要求待审内容不影响日常行为，就不能只靠文字标记。 |
| [Supermemory](https://supermemory.ai/changelog/review-suggested-memories-before-saving-them/) | 支持先审核推断出的建议，但 [Codex 集成](https://supermemory.ai/docs/integrations/codex)另有后台会话保存机制。 | 需要逐项核对保存路径，不能把建议审核等同于所有写入都需批准。 |

其他对照：[OpenMemory](https://mem0.ai/blog/introducing-openmemory-mcp) 主要解决跨客户端记忆共享；[Pieces](https://docs.pieces.app/products/desktop/configuration/long-term-memory) 侧重后台记录和检索工作上下文。所查资料不足以证明它们能同时做到逐条前审和从个人经验生成可调用技能。

## 4. 给 AiCode 的建议

### 先满足“只下载技能、复制规则”

当前[工作规则](../rules/工作规则.md)引导 Agent 调用 [work-with-me](../skills/work-with-me/SKILL.md)。这个技能已经有“个人画像与协作理念”入口，且有从技能目录引用[配套资料](../skills/work-with-me/references/cpp-coding-rules.md)的先例。

**建议把可公开的正式画像作为 `work-with-me` 的配套资料，例如 `skills/work-with-me/references/user-profile.md`，并由技能正文明确指向它。** 这是建议路径，尚未创建。若只把画像放在仓库根目录的 `profile/`，仅安装单个技能的用户可能拿不到它。

- **正式版本**：GitHub `main` 保存仓库所有者已确认、适合公开的内容。复用者默认沿用这套协作方式，可自行调整副本，无需注册或初始化画像。
- **安装副本**：Agent 从已安装技能中读取画像。GitHub 更新不代表本地副本自动更新；需确认安装工具会复制 `references/`，并在更新技能后重新读取。独立维护的副本也不会天然同步。
- **待审观察**：仅在已授权的缓存区追加必要的脱敏摘要。缓存位置尚未确定，不把任务目录 `.scratch/` 当作默认画像缓存。没有授权缓存区时，不写入正式资产。
- **隐私边界**：不缓存完整聊天、凭据、私人信息或其他项目源码。公开内容可能进入 Git 历史；同意记录、同意修改正式画像和同意推送是不同的授权。

### 一次审核应该看到什么？

以下是示例，不是对仓库所有者的实际判断，也不是已批准的画像内容。

> **候选偏好：** 技术选型时先给推荐结论，再列出关键取舍。
>
> **依据：** 两个不同项目中，用户都要求先说推荐方案；一次紧急排障中的简短回答要求未计入。
>
> **适用范围：** 仅限技术选型，不改变代码修改或推送前的确认要求。
>
> **拟改位置：** 正式画像的“沟通偏好”。若现有规则已覆盖，不重复写入。
>
> **用户决定：** 采纳、修改后采纳、暂缓或拒绝。

用户主动调用审核技能时，再对候选项去重、检查冲突并逐条展示证据。重复次数可以提高审核优先级，不能替代本人同意。暂缓或拒绝也不自动授权删除历史缓存。

### 最小验证清单

1. **换 Agent**：在没有旧记忆的客户端中，只安装技能并复制工作规则，确认能读取配套画像，能指出偏好的来源。
2. **未批准**：放入一条与正式偏好相反的测试候选，普通会话仍按正式偏好工作，只有审核流程展示候选。
3. **批准与同步**：仅采纳一条建议，检查差异只包含该项；经授权推送、更新另一端技能后，验证两端读取结果一致。
4. **可修正**：用户改变偏好时，审核流程应指出旧记录及影响范围，避免新旧偏好同时生效。

上述清单用于后续验收。本次调研没有创建个人画像、缓存或审核技能，也没有验证 CC Switch 在不同客户端中的安装与更新行为。
