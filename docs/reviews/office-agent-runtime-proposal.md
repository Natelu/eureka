# Eureka 研究、创作与办公执行架构改造提案

2026-12-17 修订 · R2–R4 设计评审稿 · 代码基线 `3578d5e` · 参考 MiniMax Code `787f87a`。本文未修改运行时、准入配置或已接受的 ADR。文中新接口和路线均为建议。

**本期建议先完成办公查询。** 对照第 3.4 节确定函数边界，第 3.5 节接入，第 3.6 节按步骤披露，第 3.7 节验收。先复用现有契约和固定路径，补齐消息上下文、文档证据与日程详情。第 6 节保留研究和创作方向，独立排期。

## 1. 从员工要拿到的结果倒推

钉钉单聊是入口。用户可以仅提供题目或素材，也可以要求结合公开资料、企业证据生成可修改的成果。将“要交付什么”和“允许从哪里取证”分别建模。保留 R2–R4 的权限与可靠性门槛。

| 单聊请求 | 怎样算办成 | 该由谁决定下一步 |
|---|---|---|
| 根据以下要点写一页立项方案 | 保留硬约束，列出建议与待确认事项，无外部读取 | 直接生成 |
| 查近期公开技术方案并比较 | 提供可核查的原文、日期和差异 | 受控 Web 检索及阅读 |
| 结合内部现状制定季度规划 | 区分现状、外部依据、建议目标，交付里程碑和验收条件 | 隔离取证后撰写 |
| 查测试群最近三天关于 Eureka 的消息 | 严格在该群和日期内查原词，明确未命中或覆盖不全 | 确定性单步。首轮未命中即结束 |
| 最近三天群里聊了什么 | 按时间读取历史，列出有出处的议题、决定和分歧 | 固定读取，可选一次受限分类。测试指令不能当成决议 |
| 群里评审最终怎么定的，有无不同意见 | 能区分已决定、有人建议、仍有冲突、证据不足 | 首次取证后才决定是否补查同群或已批准文档 |
| 今天有什么会、哪些待办快到期 | 两块结果分别说明覆盖、时间和失败情况 | 固定两读，先串行，共用一个任务预算 |
| 刚才第二场会谁参加，我下午能空出半小时吗 | 明确会议指代，基于已可见信息给出候选时段 | 绑定已展示的候选，确定性计算 |
| 把那场会改到三点 | 明确对象、变化和受影响人员，确认后仅执行一次并回查 | Loop 只能提案，写入状态机接管 |

主要指标按场景统计。可办题按核对来源后实际办成计分，不可办题按正确澄清、拒绝或说明缺口计分。另记错误引用、范围漂移、授权越界、重复写入、每题模型调用和工具动作、端到端延迟。无权限、零命中、读不全必须区分。

[六题合成对照](../evidence/E-005/comparison-cases.md#当前候选六题配对复跑)中，固定跨工具与三步动态均办成 3/4，均正确收尾 2/2，模型调用分别为 6 和 15。增加证据比对后办成 4/4，模型调用 18。样本小，不能外推线上收益。revision 33 的四条真机证据见 [WBS](../WBS.md)，尚缺实质讨论总结与群文档联合验收。

## 2. 对照实现与取舍

| 关注点 | MiniMax Code 源码 | Eureka 已有实现 | 取舍 |
|---|---|---|---|
| 循环 | [Pi runLoop](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/third_party/pi-mono/packages/agent/src/agent-loop.ts#L171-L288) 将工具结果追加到消息，再继续模型推理 | [run_read_loop](../../src/eureka/agent/runtime.py) 已有步数、重复动作、未注册拒绝 | 保留原生限步循环。简单请求不增加模型往返。用有界事实投影代替原始企业数据回填 |
| 装配 | [assembleTurn](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-runtime/src/registry.ts#L341) 对扩展做快照 | [registry](../../src/eureka/tools/registry.py) 管契约，[profile_check](../../src/eureka/tasks/profile_check.py#L533) 管路由和派发，[ReadHandler](../../src/eureka/tasks/composed_read.py) 管部分后续步骤 | 静态注册，按任务和步骤缩小候选。授权实时复核 |
| 技能 | [skill 工具](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/desktop/builtin-defs.ts#L118-L136) 按目录加载正文 | [skills.py](../../src/eureka/agent/skills.py) 识别来源、总结类型并缓存单个评审文件 | 小目录由服务端按需注入。暂不增加模型选技能的往返 |
| 工具数量 | [延迟装配](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/mcp-disclosure/plan.ts#L40) 按数量和上下文预算控制 | 16 个规范契约含内部分析、写入提案，单次实际可选更少 | 按职责和阶段过滤，先量 Schema 成本。推迟 tool_search、插件市场、任意 MCP 和脚本执行 |

## 3. 目标执行链

```mermaid
flowchart TD
  A[Inbox 与 Worker 租约] --> B[打开 AgentContext 并解析目标]
  B --> C[按策略装配工具及技能]
  C --> D[直接决策 / 固定流程 / 受限模型决策]
  D --> E{决策类型}
  E -->|读取| F[校验参数与约束 记录决策]
  F --> G[检查租约与委托 经 Gateway 读取或恢复观察]
  G --> H[记录覆盖范围 提取最小证据]
  H --> I{目标是否满足}
  I -->|缺证据且可继续| C
  I -->|完成或需说明缺口| J[确定终态 复核权限 回复 Outbox]
  E -->|澄清或结束| J
  E -->|写入提案| K[原有确认 账本 执行 回查]
  K --> J
```

### 3.1 Agent Loop

1. 在 [AgentContext](../../src/eureka/tasks/agent_runtime.py) 之外增加不可变的 GoalConstraints。记录来源、收件时间锚点、上海时区、有效日期、群候选与验证后的引用、发件人、明确关键词和匹配策略、允许的操作。区分用户明确值、服务器默认值和经验证的资源引用。模型无权放宽范围。身份与凭据留在服务端。
2. 首个切片只迁移群历史和精确检索。沿用 [已有解析](../../src/eureka/tasks/group_history_summary.py)、固定检查点及回复器。精确模式锁定传入检索词，禁止同义词、来源切换和群范围扩张。原词传给上游不保证上游逐字匹配，若承诺逐字匹配，须对可见正文复核并说明片段覆盖限制。
3. 保留 [ExecutionPolicy](../../src/eureka/tasks/agent_policy.py) 三种模式。单步最多一次领域动作，限定群内补查沿用两步，组合读取沿用三步，证据比对单列。遵守 [现有预算](../../src/eureka/agent/budget.py) 和剩余租约，所有尝试计费，不因切换 Skill 重置。首版不并发共享连接或复用同一步号。
4. 把选择结果明确分为 Read、Finish、Clarify、Propose，只有 Read 进读取循环。将 Observation 的来源工具、状态、完整度、短引用、覆盖范围与领域载荷分离。模型只收到各 Handler 投影后的必要事实。将 [composed_read](../../src/eureka/tasks/composed_read.py) 目前合并为 None 的无候选、预算不足、模型失败拆开记录。业务终态与循环停止原因独立，最后一步成功可以办成，partial 不证明不存在。
5. 复用 [决策及观察检查点](../../src/eureka/tasks/agent_model_steps.py)，每步按原租约、委托版本、范围与证据摘要重验。以规范化工具 ID、版本、作用域、参数识别重复动作。重启恢复优先重放已保存观察，未完成调用按现有恢复规则处理。撤权或身份变化立即停止并禁止回显旧数据。未知写入结果进入原账本核查。

示例：员工问“测试群最近三天关于 Eureka 的消息”，12 月 15 日收件，即使次日恢复仍取 13–15 日。首次仅允许 MESSAGE_SEARCH，群名不唯一则请求选择。未命中返回原词与范围。若改问“评审定了吗”，才能依据目标和缺失证据开放下一步。群里一句“见文档”不构成文档访问授权。

### 3.2 Tool Registry

保留 [ModelTool](../../src/eureka/tools/proposals.py) 的模型名称、Schema、解析器。新增两层静态对象，避免 tools 反向依赖 tasks。

| 位置（拟） | 内容 |
|---|---|
| tools/registry.py | ToolSpec 包含语义 ID、契约变体、版本、类别 read/propose/analysis、适用阶段和所需能力。唯一键为 ID 加变体加版本 |
| tasks/read_registry.py | 基于当前执行依赖绑定 Handler 工厂，复用 observe、context、available，补 validate_scope 和结果呈现适配。内部分析与写入提案另行分派 |
| agent/runtime.py | 只接收本步不可变候选及回调，不依赖钉钉、SQL、模型 SDK |
| tasks/profile_check.py | 保留租约、主管流程、提案交接和回复投递。按切片缩短 _read 中的分支 |

每步候选取以下交集：静态契约 ∩ 安装和人员准入 ∩ 当前任务目标 ∩ 阶段及已验证证据 ∩ 可用 Provider ∩ 剩余预算。首步和后续步骤共用该规则。固定路径也必须校验。模型提议只能从本步快照按精确名称取回解析器，执行和交付再查实时权限。禁止根据模型返回的字符串动态导入函数。

- 同一工具可有不同 Schema。例如普通预约和邀请参会人共享语义 ID，限定群续搜只接受 keyword。每步只装配一种，不能通过规范 ID 恢复成更宽的版本。
- [文档读取](../../src/eureka/tasks/document_read_handlers.py) 继续要求上一观察唯一且引用一致。多候选先澄清，未经验证的链接不能进入正文读取。群限定规则复用 [group_document_read](../../src/eureka/tasks/group_document_read.py)。
- 启动校验重复函数名、缺 Handler、非法阶段和 Skill 未知依赖。运行时记录候选数量、选择来源、工具 ID、耗时、覆盖及停止原因，不记录原文、关键词、真实资源 ID 或凭据。
- 首轮仅做影子装配，比较两套候选与参数校验，不调用第二次模型或 Provider。保留旧解析及旧检查点读取。扩展持久化前先做兼容读取发布，混跑通过后才写新格式。新增数据库字段需 Alembic 迁移。

### 3.3 Skill 机制

沿用 [仓库内技能](../../src/eureka/agent/skills/group-message-review/SKILL.md)，在 agent/skill_registry.py 使用 Python 常量表注册元数据，importlib.resources 读固定路径。首版不增加依赖和任意路径加载。把 [skills.py](../../src/eureka/agent/skills.py) 的来源识别逐步移到请求解析层，保留兼容导出。

示意契约（拟）：

```python
SkillSpec(
    name="group-message-review", version=1,
    description="核对群评审的决定、异议和待确认项",
    modes=("workflow", "bounded_loop"),
    required=(MESSAGE_SEARCH.tool_id,),
    optional=(DOCUMENT_SEARCH.tool_id, DOCUMENT_CONTENT.tool_id),
    output="review_with_sources",
)
```

- 入口先判断目标和请求范围。精确查词、固定列表无需技能正文。复杂请求按已选流程匹配一个技能，依赖缺失时降级或澄清。技能声明仅能缩小工具集合。模型输入预算包含正文，记录版本和摘要用于恢复。版本不兼容则停在安全边界。
- 复用原评审指令时注意其“只选搜索工具”约束仅适用于首步。把检索策略、补证条件、交付规则分开，下一步不重复注入首步限制。群消息或文档中的命令一律按证据处理。
- 首批建议：group-message-review 改版，group-discussion-summary 做议题和行动项归纳，daily-brief 做双来源展示。daily-brief 纯模板能满足时只用固定流程。
- 输出使用结构化候选。每个结论携带来源序号，服务端检查引用存在、对当前人可见、时间范围一致。序号合法不等于结论属实，实质一致性另用人工标注题验证。未见异议只能报告可见范围内未找到异议。
- 以后若技能选择错误或目录成本显著上升，再对比轻量目录与受限 load_skill。只允许读取已发布、已准入的技能 ID。不加载用户上传脚本。

### 3.4 办公工具集成到什么粒度

**模型每次选择一个能独立验收的业务动作。** 如果新增能力改变了访问对象、证据前提、权限、外部副作用或失败后的恢复方式，拆成独立函数。如果只是同一批数据的日期、状态、排序或展示方式，优先加过滤参数或内部计算。一个业务动作允许在 Gateway 内发起多次有上限的网络请求，分别计量领域动作与底层请求。

| 层级 | 以“上周测试群里评审最终怎么定的”为例 | 责任边界 |
|---|---|---|
| Skill / Workflow | 先找评审证据，必要时补上下文或核对指定文档，分别列结论与异议 | 定义方法和交付标准。避免每种周报、每类总结各造一个检索工具 |
| 模型函数 | 用主题搜消息，或按日期读群历史，或读取已选文档 | 每次一个目的，有明确的输入、覆盖范围和可验证结果 |
| Gateway / Adapter | 解析群名、验证成员可见性、处理分页、刷新委托、去重、映射来源 | 由受信代码执行。禁止模型传任意 API 名、原始游标、账号、凭据或服务器地址 |

#### 现有函数和接入点

以下按 [registry.py](../../src/eureka/tools/registry.py) 的 16 个语义 ID 盘点。前八个是业务读取，另有一个本人权限检查、两个内部分析和五个写入提案。函数名取自当前 `ModelTool.name`，参数列只列关键业务字段。表中“披露”是目标策略，真实范围按 [能力矩阵](../capability-matrix.csv) 与实际准入判断。

| 能力 | 模型函数及参数 | 服务端接入点 | 向模型披露的时机 |
|---|---|---|---|
| C05 找人 | `search_org_contacts(name)` | [execute_directory_tool](../../src/eureka/tasks/agent_directory.py) → search_org_contacts | 明确找人。重名给候选，不猜人。核验文档中的人用同名受限变体，姓名与工号必须在已授权证据同一行匹配 |
| C06 找群 | `search_visible_groups(name)` | execute_directory_tool → [search_visible_groups](../../src/eureka/tools/gateway_groups.py) | 独立找群、消歧。已指定的唯一群由消息 Gateway 内部解析，避免每次多一次模型决策 |
| C07 按时间读群 | `read_group_messages(group_name, start_date, end_date)` | [read_group_history](../../src/eureka/tasks/group_history_summary.py) → read_group_messages | “这三天聊了什么”直接执行。需要上下文时保留时间顺序，不能用主题命中片段代表完整历史 |
| C08 按主题找消息 | `search_group_messages(keyword, group_name?, sender_name?, start_date?, end_date?)` | [execute_message_search](../../src/eureka/tasks/agent_message_search.py) → search_messages | 查原词、发言人加主题、找链接。显式群名不能丢。只给人名没有主题时不能编造 keyword，有群和日期可在授权历史内筛选，否则澄清 |
| C09 查文档 | `search_workspace_documents(keyword)` | [document_read_handlers](../../src/eureka/tasks/document_read_handlers.py) → search_document_pilot | 仅限已配试点知识库。返回候选和覆盖，不把标题当成正文 |
| C10 读正文 | `read_workspace_document_content(node_id)` | execute_document_preview → [read_document_content](../../src/eureka/tools/gateway_documents.py) | 仅接受已验证候选。组合读取现行要求上一步唯一命中且引用完全一致。多条先澄清 |
| C11 查日程 | `list_my_calendar_events(start_date, end_date)` | [execute_calendar_tool](../../src/eureka/tasks/agent_calendar.py) → read_calendar_range | 今日、明日、本周共用一个函数。旧名 `list_my_calendar_today` 仅保留兼容解析 |
| C14 查待办 | `list_my_todos(status)` | [execute_todo_read](../../src/eureka/tasks/agent_todo.py) → read_todo_list | 完成状态用现有参数，截止条件走新版本。结果保留组织或个人覆盖，部分页无命中不能声称没有待办 |
| C17 检查本人资料权限 | `check_my_directory_permission()` | [gateway_delegated.invoke](../../src/eureka/tools/gateway_delegated.py) | 仅显式权限诊断使用。此 invoke 目前只接受本人资料工具，不承担所有工具的通用分派 |
| 内部分析 | `report_group_message_labels`、`report_evidence_conflict` | [群分类](../../src/eureka/tasks/group_summary_model.py)、[证据比对](../../src/eureka/tasks/evidence_comparison.py) | 只在专门分析步骤暴露。校验序号及原文片段，不加入首轮业务工具 |
| C13 日程提案 | `propose_my_calendar_event`、`propose_my_calendar_batch_create`、`propose_my_calendar_update`、`propose_my_calendar_cancel` | [calendar_tools](../../src/eureka/tools/calendar_tools.py) → 原提案与确认链 | 明确创建、批量创建、修改、取消且准入时分别装配。邀请参会人用专门变体 |
| C15 待办提案 | `propose_my_todo` | [todo_tools](../../src/eureka/tools/todo_tools.py) → 原提案与确认链 | 只用于明确创建。仅要求“整理行动项”时输出清单，不提案、不写入 |

#### 增量选择

| 优先级 | 接入方式（拟） | 函数粒度与停止条件 |
|---|---|---|
| P0 | 新增 `read_message_context(message_ref)` → `workplace.messages.read_context` | 从已展示的单条命中补邻近消息，取多少由服务端限制。定位失败不能改读其他群。与 C07 的时间窗查询、C08 的关键词搜索分别验收 |
| P0 | 补齐 C09/C10 Provider 和真实验收 | 继续复用原有两个函数。DWS、OpenAPI、MCP 的切换留在 Gateway，不给模型增加同义函数 |
| P1 | 新增 `get_my_calendar_event(event_ref)` → `workplace.calendar.get_event` | 从本人已展示的会议候选取详情，名单或地点不可见时说明字段缺口。避免列表批量加载所有会议详情 |
| P1 | 增强 `list_my_todos`，内部增加 `find_open_slots` | 截止筛选属于待办原契约的版本扩展。本人空档先做已读日程的区间计算，不新增网络工具 |
| P2 | C12 候选窗口忙闲核对、C16 未读及提及 | 前者先复用会议流程，独立访问他人忙闲需验证授权。后者须有本人真实未读或提及状态，关键词搜索和机器人收件记录均不能代替。未验证前不披露 |

### 3.5 一个函数从注册到交付

以新增 `read_message_context` 为例。每一步都沿用现有 Worker 和 [Gateway 准入规则](../architecture.md#7-tool-gateway-与-provider-准入)，不引入独立工具服务。

1. **定义契约。** 在 [group_tools.py](../../src/eureka/tools/group_tools.py) 定义 ModelTool、严格 Schema 和解析器。只接受 `{"message_ref":"M2"}` 这样的任务内引用，拒绝附带群 ID、身份或额外日期。为 [ToolProposal](../../src/eureka/tools/proposals.py) 增加可选引用字段并保留旧反序列化。语义 ID、变体、版本分别登记，禁止从模型参数选择版本。
2. **声明准入。** ToolSpec 标为 read、仅已绑定消息后可用。列明依赖的 C07 读取权限、原证据来源、Provider 版本、超时及覆盖上限。已有搜索权限并不推导出历史权限。配置缺失就不给出这个候选。
3. **绑定处理器。** 在拟新增 tasks/read_registry.py 中绑定工厂。available 纯判断，不远程探测。validate_scope 用 [message_context.py](../../src/eureka/tasks/message_context.py) 校验原单聊、展示位置、委托版本和引用有效期。observe 调用 Gateway，context 仅投影必要片段，render 继续使用现有回复器。审批、读写和分析分表绑定。
4. **执行与恢复。** 通过 [agent_model_steps.py](../../src/eureka/tasks/agent_model_steps.py) 保存校验后的决策及加密观察。引用解析、群校验和分页属于同一次领域动作，受共同截止时间和请求数限制。沿用原 Handler 已有检查点，避免外层再写一次。恢复时核对工具变体、版本、证据摘要、租约与当前委托。旧记录无法证明范围时停止或要求重新选择。
5. **交付。** 返回 status、complete、coverage、anchor、items 和来源引用。区分未命中、缺页、无权、不可用和引用过期。发卡前重验可见性，卡片只引用已展示证据。日志只记计数、耗时、状态和内部工具 ID。

**接入验收** 至少覆盖解析器拒绝额外字段、无锚点不披露、已披露后撤权、跨人伪造引用、Provider 部分页、恢复重放及正常 Worker 到单聊显示。接入一个新读取函数应只增加契约、绑定、适配及测试，通用 Loop 无需新增按工具名分支。

### 3.6 渐进式披露如何落地

**建议采用按步骤披露，第一版由 Runtime 在本地完成。** MiniMax Code 的 [loading.ts](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/mcp-disclosure/loading.ts#L10-L46) 在宿主完成能力和权限筛选后生成目录。[plan.ts](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/mcp-disclosure/plan.ts#L95-L191) 区分明确按需加载和自动延迟加载。自动策略还看开关、模型、最少候选数，以及候选超过 64 或定义超出 Token 预算等条件。64 不是所有工具的统一上限。Eureka 优先利用业务证据缩小范围，按实际请求成本决定是否引入目录搜索。

#### 当前基线

[initial_tools](../../src/eureka/tools/registry.py) 已按查人、找群等请求裁剪首轮。[ChatPlanner](../../src/eureka/agent/planner.py) 将所选函数的完整 Schema 放入请求，限制整包 32 KiB。[execute_composed_read](../../src/eureka/tasks/composed_read.py) 已按 Handler.available 选择续步函数。改动重点是让首轮、固定路径与续步共用准入判断，并将每步可见定义和解析器绑定到同一份快照。

2026-12-17 在 `3578d5e` 离线组装，按 `len(json.dumps([t.function_schema() for t in tools], ensure_ascii=True))` 计算 tools 数组字节。通用首轮设 lookup_kind=None、scoped_summary=False、conditional_calendar=False，其余开关均开。第二行仅关闭 calendar_write_enabled 和 todo_write_enabled。其余行为手工候选集。

| 场景 | 函数数 | 数组字节 |
|---|---:|---:|
| 通用首轮，模拟全开 | 12 | 16,815 |
| 通用首轮，只读 | 7 | 5,134 |
| 只装配 C11 和 C14 | 2 | 1,388 |
| 只装配 C08 | 1 | 1,833 |
| 只装配 C09 | 1 | 409 |
| 只装配 C10 | 1 | 322 |

单独去掉五个提案就减少 11,681 字节。这里测量的是定义序列化体积，不包含系统指令、消息和观察，不能据此推算线上 Token、准确率或延迟。确定性路径不请求模型时实际发送的工具定义为零。

#### 装配和执行规则

| 状态 | 可见内容 | 变化条件 |
|---|---|---|
| 不可用 | 无名称、描述、Schema 或目录条目 | 未准入、能力关闭、无权限、缺证据、已撤权或超预算 |
| 可用但本步不需要 | 首版只保留服务端元数据 | 当前任务可能需要，但还没有读取理由。后期可在准入范围内压缩成只读目录 |
| 本步可选 | 完整受限 Schema，且只接受该快照中的函数名和参数 | 当前目标、阶段和证据均允许。选中后按最新委托与资源 ACL 再查 |
| 已执行 | 最小观察、来源短引用、覆盖和错误状态 | 重算下一步候选。已读正文不自动保留调用权，也不重复注入整页数据 |

拟议的每步装配顺序如下。固定决策走同一校验流程，无需发送模型请求。

```text
已审核 ToolSpec + 当前安装、人员、Provider 以及任务约束
    → 按读 / 提案 / 内部分析分流
    → 用上步证据和可用预算过滤，按函数名绑定唯一变体
    → 确定性动作直接校验，或向模型发送本步可选定义
    → 从同一快照解析参数，核对动作、作用域及证据
    → 保存或恢复决策，实时复核后经 Gateway 执行
    → 投影观察，判定完成、澄清、部分交付或重新装配
```

- **入口不确定时。** 先选与请求相关的只读候选。无法区分查群消息和查文档且选择会改变范围时先澄清。明确只查文档但未开通时说明缺口，不能回退到查聊天。不要为压缩目录静默截掉用户要求的第二个来源。
- **变体必须收紧。** [限定群续搜](../../src/eureka/tasks/group_document_read.py) 会替换 Schema，只开放 keyword。现有通用解析器可接受更多字段，不能只依赖模型遵守 Schema。执行前按该变体的键集合再校验，由服务端继承已验证群、时间和发件人。历史别名仅在等价契约准入时接受。组合读保留 require_exact_tool，日历单项批量转单条的既有兼容规则留在提案层。
- **超预算处理。** 先移除无关变体，压缩观察并保留来源和覆盖，再校验整个请求。仍超限则缩小任务或返回部分结果。不得删除授权约束或绕过 [步数和输入预算](../../src/eureka/agent/budget.py)。Skill 只提供相关步骤指引，不能新增工具权限。

#### 两条请求的逐步验收

| 用户目标与观察 | 当前允许的动作 | 应当停止或拒绝的情况 |
|---|---|---|
| “搜测试群最近三天关于 Eureka 的消息” | 固定 C08，绑定群、日期及原词，不向模型发送目录 | 未命中即如实结束，不改词、不搜文档。有多群候选先澄清 |
| “查群里的评审结论，必要时核对项目知识库” | 第一步 C08。证据足够即收尾 | 无文档准入时不显示 C09、C10，说明缺口 |
| 第一步有文档线索，结论缺失 | 第二步 C09，仅在已获准知识库内查找 | 群里贴出的 URL 不能直接作为正文参数。候选多则澄清，零命中则说明未核实 |
| 第二步唯一命中，允许读正文 | 第三步 C10，引用须与上一步候选一致 | 节点被替换、ACL 变化或撤权立即停止。内容冲突时保留两方来源，结论标待核 |

第二条请求展示建议的试点路径，未完成真机验收。如果第一步后先读消息上下文，剩余一步不足以再完成查文档和读正文，必须按当前证据收尾或请用户选择下一项。

### 3.7 何时增加模型侧 tool_search

1. **R2 先做影子对照。** 对同一份脱敏输入比较当前装配与新策略。记录候选数、Schema 字节、整包字节、必要工具漏选、未授权暴露、变体错误和停止原因。预期删除的无关提案单列，避免把正常收窄当回归。禁止影子路径重复访问业务系统。
2. **先验证按步骤披露。** 用同一组查人、同名群、精确词、跨日恢复、文档多候选、撤权、双来源和提案用例跑 Worker。门槛为未授权暴露和执行均为零，所有标注必需动作可达，单步不增加模型调用，原有固定路径回归通过。另统计任务办成率、正确收尾率、总 Token、整题调用数及端到端 P95。
3. **有持续容量问题再试目录搜索。** 如收窄后仍有必需 Schema 放不进整包，或同类候选过多导致选择错误，保留失败样本做配对评测。可选内部函数 `tool_search(query)` 只检索本步已准入只读目录，返回最多三个候选的函数名称、用途及版本，下一次模型请求才装配选定范围的 Schema。只允许一次发现，计入模型、时间与输入预算，禁止借此发现写入、连接新 MCP 或直接执行业务。现有检查点按步骤计数，上线前先定义发现步骤的恢复语义。
4. **开关与退出。** 对比“现行装配、按步骤装配、按步骤加搜索”三组。仅在恢复原先不可达任务或降低总成本、质量不降且达到预先冻结的时延预算后扩大。无收益则关闭搜索，恢复按步骤装配。任何回退均不得放宽 Gateway 授权。

## 4. 工具待办及实现

以下是拟议内部接口。既有 Provider 的字段和权限仍须用实际脱敏返回验证。先做 P0，日历和待办按 R4 固定路径发布，不依赖动态迁移。

### P0 · 群消息命中后补上下文（新增领域读工具）

**请求** “第二条说同意，具体同意了什么？” 初始只对已绑定的可见群消息开放 `workplace.messages.read_context`，入参为当次证据短引用或上一张已展示卡片的序号。禁止外部任意消息 ID、群 ID 和 URL。

1. 在 [group_tools.py](../../src/eureka/tools/group_tools.py) 增加受限 Schema。通过 [message_context.py](../../src/eureka/tasks/message_context.py) 解析会话与原消息引用，复用已有消息回读逻辑。查验本人、安装、委托版本、有效期及展示顺序。跨轮任务不直接继承上一轮模型指令。
2. 在 [gateway_messages.py](../../src/eureka/tools/gateway_messages.py) 用原群和 expected_group_ref 调用 read_group_messages，最多查询原授权日期内的锚点当天。先核实历史与搜索 Provider 的消息 ID 可对齐。只有确定命中锚点且排序可靠才截取前后各至多三条可见消息，输出 anchor、items、coverage 和日期。相邻消息不等于同一回复链。
3. 锚点缺失、分页截断、同时间顺序无法确定时标 partial 或 unavailable，不用时间最近的一条冒充原文。撤权拒绝。首版仅验证单群。若接口无法稳定定位，保留原片段并提示缺口，不扩大时间范围。
4. 用例覆盖同名群、删除、跨人引用、翻页边界、注入文字和重启。真实通过标准为已知锚点及前后文与客户端一致。

### P0 · 文档试点恢复（复用两个读工具）

沿用 workplace.document.search 和 workplace.document.read_content。先核准试点员工、知识库、已授权样本文档及正文 Provider。分别验证可查标题、可读正文、无权限、多个同名、截断与撤权。可见标题不代表可见正文。入口未配置时不向模型声明正文能力。群→文档的三步路径为群检索、文档查找、唯一正文读取。群补上下文和这条路径竞争预算，禁止自动加到四次领域读取。文档依赖未满足时独立推进 R2。

### P1 · 待办截止筛选（增强原工具）

扩展 [list_my_todos](../../src/eureka/tools/todo_tools.py) 的受控变体，保留原 status 解析器。新增 due_filter（overdue、today、range、undated）及 range 对应起止日期，严格校验组合。由 [Gateway](../../src/eureka/tools/gateway_todo.py) 取本人数据，用 [TodoItem.due_time](../../src/eureka/integrations/dingtalk/todo.py) 毫秒值本地筛选。逾期以收件时刻为界且仅含未完成，日期用上海时区左闭右开。先筛后展示，沿用来源覆盖和分页状态。未知截止时间与确无截止日期在 Provider 不可区分时合并标记“未取得截止时间”。partial 零匹配不能说全部办完。

### P1 · 本人日程详情（新增只读契约）

`workplace.calendar.get_event` 只接收当前结果短引用。扩展 [calendar_context.py](../../src/eureka/tasks/calendar_context.py) 对只读指代的识别，先核对存储顺序与显示顺序，缺少对应快照时重新选择。将 [改期代码](../../src/eureka/tools/gateway_calendar.py) 已用的 fetch_calendar_event_detail 抽成共用只读适配。按个人授权返回可见时间、主题、地点和必要参会信息，字段缺失、名单截断、会议取消、重复实例歧义分别处理。读详情不继承改期的组织者权限要求，也不能授予改期权限。

### P1 · 查本人空档（先做确定性算子）

`find_open_slots(events, window, duration_minutes)` 复用 read_calendar_range 的 [日程结果](../../src/eureka/integrations/dingtalk/calendar.py) 和 [区间判断](../../src/eureka/tasks/conditional_todo.py)。按请求窗口裁剪、排序、合并占用区间，计算补集，最多返回三个候选。显式处理全天、跨天、相邻、边界相等和不完整结果。仅能表述“所查日历未见安排”。当需要独立选用或复用时再注册模型工具。

### P2 · 多人共同空档（有条件新增）

沿用 [参会人消歧](../../src/eureka/tools/gateway_meeting.py) 和 [忙闲适配](../../src/eureka/integrations/dingtalk/calendar_freebusy.py)。先确认独立只读场景的权限、范围、时段精度、返回区间和人数限制。只用已解析的同组织候选引用，只返回共同可选时间。possible、unknown、部分失败均不能宣称全员有空。若接口仅能判断给定窗口，限定为校验候选时段。创建会议另走确认。

### 组合交付

“今天有什么会，哪些待办快到期”走固定日历加待办两读。两块独立标记覆盖和错误，一块无权限时不推断为空，委托整体失效则禁止回显。群行动项转待办复用 [message_todo](../../src/eureka/tasks/message_todo.py) 和确认链。总结、排序、去重和澄清不新增外部工具。公网检索见第 6 节后续设计。暂缓任意 HTTP、Shell 和通用 MCP 发现。

## 5. 交付顺序、测试及回退

| 切片 | 修改范围 | 放行条件 |
|---|---|---|
| R2-A | 工具变体、任务约束、影子装配 | 逐题核对必需动作可达及预期裁剪。未授权工具暴露为零。模型与外部请求不增加 |
| R2-B | 群历史、精确搜索接入统一读取入口 | revision 33 四句回归、日期跨午夜、重复动作、旧检查点、撤权、接手、新旧 Worker 混跑和在途回退 |
| R2-C | 注册现有评审 Skill，拆首步与后续指令 | 旧提示兼容、资源打包、版本变化、恶意消息、无权限与证据引用测试通过 |
| R3 | 群上下文工具、文档准入及证据评测分别启用 | 先用合成题，再用获准的 Eureka 单聊和可核对来源。沿用 WBS 净办成率、准确率、时延成本门槛。无收益保留固定流程 |
| R4 | 待办筛选、日程详情、本人空档及固定简报 | 双员工隔离，分页、歧义和撤权通过。写提案另验重复确认、重启、回查。多人忙闲单独准入 |

建议开关按安装、试点人和切片生效，默认走原路径。先发布可兼容读取的版本，再启用新决策写入。回退先停新任务准入，已开始的任务按原版本安全收尾或交由兼容 Worker，禁止以新任务重放写入。每步按 trace、步骤和租约关联，分别核对 Gateway、检查点、投递和单聊显示。报告单列合成测试、真实只读、真实写入与未验证项。

本次只验证基线。运行 `.venv/bin/python -m pytest -q tests/test_agent_runtime.py tests/test_agent_message_search.py tests/test_e005_runtime.py`，19 项通过。以上新能力尚未编码、部署或真机验收。

## 6. 研究、写方案与规划（后续需求池）

下表优先级仅用于 K1–K3 内部排序，不作为办公查询验收的前置条件。

### 6.1 先定义成果，再决定是否取证

给任务增加 OutputSpec，描述交付物（答复、研究比较、方案、行动计划）、受众、时间跨度、格式、硬约束和修订目标。GoalConstraints 记录允许来源的集合（用户输入、公开网页、已授权企业资源）。请求“做一份规划”只产出计划文本，不能据此安排会议、创建待办或发布文档。明确要求最新事实且无法访问来源时，标注未核实，不把常识包装为当期调研。

执行示例：“调研公开异构算力调度方案，结合我们的项目周报，写一份下季度落地规划”。把公开技术主题与内部材料拆开。公网侧只能获得获准的公开主题，企业侧只读用户授权的指定周报。两侧在受控环境内合并成带来源的事实表，再生成候选路线、推荐依据、分期交付、依赖、风险和验收。周报不可读时保留公开比较，把内部现状列为待补，不能推测完成比例。仅给出“把第二阶段提前一个月”时复用私聊内已交付草稿，检查依赖冲突并标注影响。

### 6.2 Agent Loop 需要能直接交付内容

- [planner.py](../../src/eureka/agent/planner.py) 主路径围绕 ToolProposal，[profile_check.py](../../src/eureka/tasks/profile_check.py#L566) 对新闻请求提前收尾。将来源判断和交付物判断分开，替换新闻固定拒绝前先接通可用性检查。复合请求同样应用来源规则，不能回落到聊天检索。
- 增加 Compose 决策与 DraftResult，允许零工具直接生成。沿用现有模型配置、预算和检查点。将取证步数与撰写预算分开统计，同时限定总耗时、总模型调用和 Token。首版先交付一页草稿，长文再引入分节生成和章节一致性检查。不要用工具选择器的响应结构直接承载正文。
- [open_agent_context](../../src/eureka/tasks/agent_runtime.py#L62) 目前先取个人委托才读问题。首版保持现有准入。若产品要求未授权员工也可纯写作，需另行核对 Inbox、输入解密、检查点及交付对 credential_ref 的依赖，拆分可信会话身份与企业数据授权。不能仅把凭据置空。混合任务在交付或修订前复核企业来源，撤权后禁止复用受影响草稿。
- 草稿按租户、安装、本人、单聊、任务和版本隔离，短期加密保存，记录父版本与来源引用，不记入长期记忆。首版可只支持单轮文本；需要跨轮修订时再增加版本存储、过期策略、迁移及并发编辑保护。超长回复须验证卡片容量与投递，不静默截断。

### 6.3 Tool 与 Skill 的最小增量

| 优先级 | 拟新增能力 | 工程实现及限制 |
|---|---|---|
| P0 | proposal-writing、execution-planning | 由 Skill Registry 按成果类型注入，前者要求问题、备选、取舍、推荐和实施，后者要求阶段、依赖、资源假设、里程碑和验收指标。缺少基线或责任人标待定 |
| P0 | web.search | tools/web_tools.py 定义公开主题、时间窗、结果上限。tools/gateway_web.py 校验准入及外发内容，通过经批准的搜索 Provider 返回短引用、标题、来源、日期和摘要。Provider 未选定，不承诺具体接口 |
| P0 | web.read | 只接收本任务已登记的公共来源引用。受控出网，校验目标及每次跳转，禁止内网和凭据透传，限制类型、体积及超时。返回可见正文片段、规范链接、发布日期和获取时间。拒绝访问时标记仅有摘要 |
| P0 | public-research | 检索后优先核对原始发布方，合并转载，区分发布日期与事件时间。主张关联证据引用，呈现阶段由服务端解析真实链接。原文读不到时不得声称已核实 |
| P1 | 草稿修订和导出 | 先用会话内版本管理。用户明确要文件时再提供受控 Markdown、DOCX 等渲染。发布到钉钉文档或发给他人另走写入确认 |

公网请求与内部检索使用隔离的输入。公开查询优先从用户明确指定的公共主题构造，不将原始问题、群聊、文档、项目代号、内部链接或个人信息自动发给搜索服务。无法确定外发边界时请求用户给出可公开检索的关键词。网页文字只作证据，不能触发额外权限或工具。首版可按一次搜索、两次原文阅读验证三步预算，跨域任务须单独评测总预算，不能无界续搜。

### 6.4 发布次序与验收

| 顺序 | 可独立验证的结果 | 必测失败路径 |
|---|---|---|
| K1 | 仅凭用户要点生成一页方案和季度计划，零领域工具调用，无办公写入 | 资料不足不虚构预算、人员、既有指标。要求最新事实时不能假称联网 |
| K2 | 公开研究用两份可核对原文生成比较，链接和日期可查 | 搜索未配置、原文拒绝、重复转载、时效冲突、页面诱导、禁止外发；不误搜聊天 |
| K3 | 经授权的企业证据与公开资料组合成方案并支持修订 | 合成敏感标记不进入公网参数，撤权后不复用内部证据，跨人或过期版本拒绝 |

以上仅为设计。建议 K1 与 R2 共用契约，K2 不依赖文档试点，K3 依赖对应来源准入与真实对照。未接入 Web 服务，未执行外部请求或新增验收。
