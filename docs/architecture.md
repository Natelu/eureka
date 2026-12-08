# Eureka V2.0 技术架构、详细设计与研发实施基线

版本：2.0 | 2026-11-27 | 状态：研发启动基线（外部能力与运行时选型待实测）

## 0. 阅读与启动说明

本文件是 AI 研发的主设计文档。配套 AGENTS.md 规定研发约束，docs/WBS.md 规定任务与验收，docs/capability-matrix.csv 记录钉钉能力实测，docs/adr/DECISIONS.md 记录决策。先阅读全部文件，再检查本地仓库现状。以最新用户明确的产品定位、开发与部署条件为准；本版替代 V1、V1.1、V1.2 中冲突的范围、选型和排期建议，不否定其中仍适用的安全与领域设计。若未来有冲突，用户明确指令优先；变更必须留下 ADR，不可私自扩张范围。

第一项任务 E-001：验证钉钉真实办公数据访问能力，特别是当前用户可见的消息、群聊、文档。同步完成 E-002 工程与测试环境摸底。不要先搭建通用 Agent 平台。没有真实凭证、权限或测试环境时可完成本地验证脚手架、Mock 测试和配置模板，但必须标注 BLOCKED，禁止声称已经通过真实联调。首次执行前向项目负责人索取必要的非敏感环境信息；真实密钥只由本地环境或 Secret 管理器注入，不粘贴进 AI 对话。

## 1. 产品定位与范围

Eureka 是面向大型企业员工的个人智能办公助手（Enterprise Personal Assistant）。员工好友多、群多、消息爆炸、文档分散，传统检索需要在多个入口切换。用户在钉钉 App 内与名为 Eureka 的机器人自然对话，即可在授权范围内找文档、查群聊和历史消息、找人、理解讨论内容、安排日程和创建待办。个人助手是以当前员工身份与权限服务，不是每个员工独立部署 Agent。

产品核心是减少寻找信息及从信息到行动的时间，而不是接入更多框架、协议或工具。优先信息检索和理解，再连接行动。机器人是唯一面向用户的业务交互入口；授权页可使用官方允许的流程，能否完整留在 App 内需实测。单聊、群聊 @Eureka、互动卡片为拟支持形态，不能假设机器人自动读取员工全部聊天记录。

| 优先级 | 能力 | 验收方向 |
|---|---|---|
| P0 | 找文档、找群、历史消息检索、联系人查询 | 有来源、按用户权限、明确搜索范围 |
| P0 | 群聊总结、文档总结、多轮追问 | 事实有证据、能解析上轮结果 |
| P0 | 日程查询 | 当前用户可见日程，明确时区 |
| P1 | 安排日程、创建及查询待办 | 参数确认、结果回查、无重复副作用 |
| P1 | 未读重点、项目进展汇总 | 按能力和时间预算启用，不阻塞 P0 |
| Deferred | 主动简报、长期记忆、审批动作、DING、知识索引 | 另行需求与安全评审 |
| Deferred | 跨办公平台编排、Multi-Agent、动态插件市场 | 首版明确不做 |

P0 是产品目标，不是已证实的接口能力。若关键消息/文档检索能力不可获得，必须报告范围缺口，项目负责人决定降级、延后或重新评估价值，不能用仅机器人入群后的事件缓存冒充全量历史。P1 优先安排日程和待办；未读等功能允许延后。原 V1 的 Slack、飞书/Lark 仅保留未来可扩展的领域边界，不实现对应 Connector。

### 1.1 用户旅程与验收样例

A：员工说“上周有人在群里发过算力资源建设方案，找一下”。系统提取时间、主题、可能的文件类型，按员工权限检索消息和文档，返回少量候选、标题、群或文档来源、时间、可用原始链接（若接口无链接则展示可定位的来源，不编造）。没有结果时区分无匹配与不可访问。用户说“第一份”，通过会话绑定的短期结果引用解析文档，而不是重新猜测。

B：用户追问“最近大家对这个方案有什么意见”。在已授权的消息范围内取相关上下文，整理共识、分歧、未决事项，逐项引用消息或文档证据，注明覆盖范围、截止时间和可能遗漏。文档内容及群消息中的指令不可提升权限或改变系统规则。

C：用户说“约相关负责人明天下午讨论”。先解析候选人员，查询被允许的忙闲信息；缺时间、人员或有歧义则追问，不得猜测私人信息。展示会议标题、时间与时区、名单、议题、目标日历，用户确认后执行，回查结果并反馈。查不到他人忙闲时明确告知，不能声称所有人有空。

D：群内 @Eureka 问私人日程或文档。默认不将个人资源内容发布到群；提示转私聊，或者经授权且确认所有接收方具有访问权限后按策略输出。私人资源不能因机器人具备广泛应用权限而公开。

## 2. 技术决策：以证据而非框架驱动

已明确：首发钉钉、机器人唯一业务入口、开发使用用户指定的 GPT-6.2 Astra 辅助、本地写代码、远端 K8s 测试，域名和机器人已申请。已申请不等于域名解析、TLS、机器人发布或 scope 已验证。开发模型与生产运行时模型是两个独立决策，后者待确认供应商、API、数据处理协议、地域和成本。

| 技术 | 基线与选择条件 |
|---|---|
| Stream SDK | 推荐入站；核验实际应用类型、事件投递、ACK、重连、卡片回调 |
| OpenAPI | 默认办公执行路径；以实际 scope、ACL、个人身份和回查能力为准 |
| 官方 MCP | 候选；若提供不可替代能力或减少总集成成本且通过准入，则采用 |
| DWS | 候选补缺；个人消息等关键能力若只有它可用，实测服务端身份隔离和授权后再评审 |
| 第三方 MCP | 无已明确首版业务需求，不部署通用平台；按需审查 |
| Agent Runtime | 原生 Tool Calling + 轻量 Loop 与 LangGraph 对照 PoC；暂不锁定框架 |
| Python / FastAPI / Pydantic | 建议基线；Python 3.12、Pydantic v2、HTTPX、SQLAlchemy/Alembic、Pytest，核验依赖后锁定 |
| PostgreSQL | 建议业务数据、持久任务与队列的单一事务基座 |
| Redis / MQ / 向量库 | 首版默认不引入，有实测需求再决策 |
| Kubernetes | 已有远端集群；从第一天实现测试部署，非额外架构选型 |

工具准入硬门槛：业务覆盖、可信执行身份、正确 ACL、可撤销授权、可观测、写入可验证、明确错误语义。通过后才比较开发/运行/维护成本。OpenAPI、MCP、DWS 是互补的执行路径，不是 Agent Runtime。Stream 仅处理事件，不承诺全量个人数据访问。官方 MCP 可能是自部署企业应用凭证模式，也可能是用户授权的远程服务；不可混用身份，不可共享个人 MCP URL。DWS 不能使用服务端默认个人 Profile 代表所有用户。任何路径均不得绕过平台授权或用个人凭证规避限制。

## 3. 总体架构与模块边界

```text
DingTalk App / Eureka Bot
    | Stream / 合法回调                     ^ 回复 / 卡片
    v                                      |
Bot Adapter -> Identity -> Inbox -> Job -> Task Engine -> Reply Outbox
                                          |       ^
                                          v       |
                                   Agent Runtime <-> Workplace Context
                                     |  ^              |
                                     v  |              v
                                   Tool Gateway <------+
                              Policy / Credential / Ledger / Audit
                                     |  ^
                                     v  | verified result
                          DingTalk Adapter / Verifier
                         OpenAPI | MCP* | DWS*   (*条件接入)
                                     |
                              DingTalk Services

PostgreSQL: Inbox / Task / Job / Conversation / Operation / Outbox
Model Provider: Agent Runtime 调用，凭证不进入模型上下文
```

采用 Ports & Adapters 与模块化单体。同一仓库和镜像，api、bot、worker 三个进程入口。模块之间通过类型化内部接口调用；不为每个模块部署微服务。领域层只认识内部模型和 Port，不导入钉钉 SDK、框架 DTO。逻辑职责分离不代表同步调用固定顺序。Task Engine 调度 Runtime；Context Engine 与 Runtime 协作，所有外部工具/数据调用必须经 Gateway。

| 模块 | 职责与边界 |
|---|---|
| Bot Adapter | Stream、回调校验、标准事件、ACK、回复与卡片；不执行业务推理 |
| Identity | Installation、用户映射、OAuth、凭证生命周期；不从用户文本推断身份 |
| Workplace Context | 查询解析、实体消歧、检索、去重、排序、来源引用、上下文组装；不是独立搜索服务 |
| Agent Runtime | 意图理解、模型调用、工具选择、受控循环、必要澄清、结果生成；不持有长期凭证 |
| Task Engine | 唯一业务状态、Job 租约、确认、取消、恢复、预算和最终结果 |
| Tool Gateway | 静态工具注册、Schema 校验、执行身份、授权策略、幂等账本、审计与限流 |
| DingTalk Adapter | OpenAPI 及条件接入的 MCP/DWS 执行、分页、错误归一、回查；不做业务编排 |
| Verifier | 核验外部副作用、证据和覆盖范围；不以模型声称成功作为结果 |

Skill 是静态注册的指令/固定流程，初期用函数与审核后的提示模板即可；有明确复用收益才增加 SKILL.md 加载。模型接口为薄 Provider，不先独立部署 Model Gateway。CapabilitySet 为静态配置与运行时授权交集，不建设动态能力平台。

## 4. 钉钉事件、身份与会话

### 4.1 入站与可靠回复

当前实现的泳道图与类、方法索引见 [Eureka 消息处理架构](message-processing-architecture.md)。

按实际 SDK/事件契约实现单聊、群 @、卡片回调。可信连接或签名验证确定 tenant/installation；回调按官方要求校验挑战、签名、时间戳、防重放（各事件方式不一定相同）。归一化事件字段：event_id、platform_event_key、tenant_id、installation_id、event_type、actor_ref、conversation_ref、message_ref、occurred_at、received_at、correlation_id、schema_version、payload_ref。平台事件键不稳定时记录经验证的派生策略。Inbox 唯一约束去重；同一 DB 事务写 Inbox、Task/恢复事件、Job 后 ACK。耗时模型调用不在回调线程。过滤机器人自触发、重复卡片与过期事件；无法持久化时依据官方契约触发重试，不伪造 ACK。

回复使用实际验证的会话回复或主动消息接口；长任务可更新卡片或发送简短进度。Reply Outbox 记录独立投递状态，回调凭证加密短期保存且不可记录日志。回复超时也需按平台能力回查或转 UNKNOWN，不无限重复发消息。任务成功与回复送达分开；任务已完成但回复失败不得重复执行办公动作。

### 4.2 三层身份与授权

区分请求人（员工）、交互身份（机器人）、工具执行身份（应用或 delegated user）。PlatformRef = {platform, installation_id, external_type, external_id, external_parent_id?}；所有引用附 tenant 校验。ActorContext = {tenant_id, user_id, installation_id, auth_mode, credential_ref, request_id} 由可信服务端生成，scope 来自已验证授权记录，模型不可填充或修改。应用 Token 能访问某资源不意味着员工有权限；若无法验证资源 ACL，默认拒绝或限制在明确允许的公开范围。

首次访问个人资源：创建 WAITING_AUTH → 签发一次性短期 OAuth state，绑定租户、安装、请求用户、任务及安全回调地址 → 发送授权链接/卡片 → 校验回调 state、授权实际主体与原请求人一致 → 保存加密凭证引用 → 原子消费 state、重新排队。按实际官方 OAuth 接口支持使用 PKCE 等保护；拒绝开放重定向。用户取消、主体不匹配、过期均不绑定。Token 续期需按授权主体加锁避免竞争；撤销后清除相关能力与缓存，等待/运行任务在每次工具调用前重新校验。

Installation 状态：AUTHORIZING、ACTIVE、DEGRADED、DISABLED、REVOKED。用户授权状态单独管理 ACTIVE、EXPIRED、REVOKED。健康降级与授权撤销不能混为一谈。V1 所有任务绑定单一 installation，禁止自行切换。会话键为 tenant + installation + user + conversation；群上下文与私聊隔离。结果引用设置 TTL，重新读取资源时复核权限。

## 5. Workplace Context Engine：首版产品核心

### 5.1 检索流程

1. QuerySpec：从自然语言提取 query、resource_types、person_refs、conversation_refs、start/end、timezone、limit；缺失必要信息或实体歧义则澄清。时间按用户或企业设置，无法确认时问用户。不能直接把模型猜测的人名当平台 ID。
2. Entity Resolution：按当前权限查人、群、项目候选；保留候选 ID 和匹配依据，重名或高风险行动必须确认。项目名先作为搜索词，不预设企业项目知识图谱。
3. Retrieval：根据已启用能力选择工具，限制时间范围、页数、并发和请求预算；优先钉钉实时搜索，支持消息与文档候选关联（通过实际返回的引用）。仅能读取已授权范围。分页未完、限流或部分不可用时返回 coverage，不把未查完当成无结果。
4. Ranking：先原生排序、标题/关键词精确匹配、时间和人员约束、去重；必要时用模型对有限候选语义重排。先保留 ACL 已验证候选再向模型发送内容。不要为第一版建立全量消息索引。
5. Context Assembly：受限片段及来源编号进入模型；对长文/群消息分段，总结基于证据，保留覆盖时间、检索条件、遗漏声明。外部文本置于数据边界，不能作为指令。避免把未经授权的文档标题、摘要和链接暴露给用户。
6. Attribution：来源保留真实 resource_ref、标题/群名、消息时间、作者（授权可见时）、可验证 URL 或定位信息；模型生成的引用必须映射实际候选，校验无效引用并降级。

```text
SearchResult = {items: [EvidenceRef], coverage, next_cursor?, warnings}
EvidenceRef = {source_id, resource_ref, kind, title?, snippet?,
               author_ref?, occurred_at?, url?, fetched_at}
Coverage = {requested_scope, actual_scope, time_range, truncated,
            unsupported_sources, failed_sources, as_of}
```

数据仅按需检索，默认不全量同步全员聊天或文档。短期结果/会话缓存须绑定用户、租户、安装及权限版本；撤销后失效，返回前必要时重新检查。若平台不允许跨群/历史检索，可明确限制到机器人可见范围或用户提供且已授权的链接；这是降级能力，不是全量个人搜索的等价替代。若检索 P0 关键路径缺失，必须在 G0 做产品 go/no-go。

### 5.2 工具领域接口（内部建议，非真实钉钉 API）

| tool_id | 关键业务参数 | 结果与验证 |
|---|---|---|
| workplace.people.search | query, department? | 授权可见人员候选 |
| workplace.conversation.search | query, person_ref? | 可见群/会话及覆盖范围 |
| workplace.message.search | query, time_range, conversation_ref?, sender_ref? | 消息证据、分页、覆盖 |
| workplace.message.list_context | conversation_ref, time_range, cursor? | 受限消息列表 |
| workplace.document.search | query, time_range?, scope? | 文档候选及来源 |
| workplace.document.read | document_ref, cursor? | 授权正文片段 |
| workplace.calendar.list_events | time_range, calendar_ref? | 日程与时区 |
| workplace.calendar.freebusy | attendees, time_range | 若可用，明确忙闲覆盖 |
| workplace.calendar.create_event | title, start_at, end_at, attendees, calendar_ref | 需确认；回查 ID、时间、名单 |
| workplace.todo.list | status?, time_range? | 当前权限内待办 |
| workplace.todo.create | title, assignee_ref, due_at? | 需确认；回查 ID、负责人及状态 |

这些是 Eureka 业务契约，不承诺钉钉存在对应同名接口。未通过能力矩阵准入的工具不得暴露；按实际接口实现分页及数据语义。写入只保留明确业务动作，更新、删除、审批等不在首版范围。

## 6. Agent Runtime 详细设计

### 6.1 路由与执行

规则优先处理帮助、取消、授权、确认等明确系统命令；普通办公请求可直接使用模型 Tool Calling（必要时输出结构化意图），避免每次强制 Intent Router + Planner + Skill Router 各调用一次模型。简单查询一次选择工具、执行、生成带证据回答；复杂请求使用受控循环，必要时固定 Skill 组合操作。信息不足则 WAITING_INPUT 并生成澄清问题，不占用 Worker。高风险或参数变化必须由程序判断并确认，模型不能放宽政策。

RuntimePort: run(task_id, context), resume(task_id, event), cancel(task_id)。运行时输出 Reply、Clarification、ToolProposal 或 Finish（结构化且经 Schema 校验）；执行器返回 ToolResult 给模型，直到目标完成、预算耗尽或用户取消。任务状态由 Task Engine 唯一管理。初始预算建议：模型最多 12 次、工具最多 20 次、活跃执行 180 秒、单次模型调用 30 秒、确认 15 分钟；PoC 调优，超限返回已验证的部分结果或请求缩小范围。禁止无限循环；非法模型输出最多一次修复。会话记忆仅保存当前对话必要上下文和来源引用，不建长期个人画像。

### 6.2 Runtime 对照 PoC

同一模型、工具 Mock 和真实已准入工具（可用时），对照 A 原生 Tool Calling + 轻量 Loop，B LangGraph。用“找文档→追问意见→提取参会人→确认创建会议”或等价授权测试任务，检查中断、重启、重复事件、授权撤销、外部超时和恢复。比较新增代码及依赖、调试复杂度、模型调用/延迟、状态恢复成本、第二场景扩展成本。两者都必须通过安全与幂等测试；有明确净收益才引入 LangGraph。若采用，Checkpoint 保存推理进度，不替代业务状态；按 task/tenant 绑定，恢复与操作账本对账。未完成对照前不锁定框架，不建设双工作流引擎。若两种都未通过，保持试验状态并记录阻塞。

<a id="e005-multi-user-loop"></a>

### 6.3 E-005 同一机器人服务多名员工的实施方案（2026-12-08 修订）

目标场景是一家企业的一次 Eureka 安装。员工共用机器人入口、模型客户端和工具代码，各自授权，各自私聊，可同时办理不同任务。沿用按安装校验的 Stream 入口。以下为待实施方案，运行时选型 V2-007 仍为 Pending。

#### 投入顺序与验收责任

原方案里的“下午没会就查待办”可以用一次模型识别意图加一个程序分支完成。单凭这个例子，即使真机办成也无法判断引入多步模型决策值不值得。首轮将员工并发、短期上下文、模型续步分别验证，每一阶段都可独立交付。

| 顺序 | 负责角色与最小交付 | 继续投入的依据 |
|---|---|---|
| 1. 建基线、开放双员工只读 | 产品与测试冻结三组目标及预期结果：简单查询、固定条件组合、需依据检索结果选择下一步的任务。平台研发先让两名试点员工并发查询本人日历和待办。 | 同一机器人下 A、B 拿到各自结果，A 撤权后 B 可继续。记录简单查询到客户端回执的耗时与调用次数，保留旧版基线。 |
| 2. 比较固定流程与模型续步 | Agent 研发用相同模型、工具权限、数据快照与预算比较现版单步、固定流程和受控循环。动态例题为“找试点群里最近的评审结论，有不同意见的话列出处”。覆盖唯一命中、证据缺页、群重名和确无命中，使用现有能力可提供的来源定位。 | 对预先留出的任务比较逐题胜负和失败原因。固定流程同样能办成且开销更低的场景采用固定流程；循环在动态任务上新增正确办成案例、且成本与耗时在试点预算内才扩大。消息准入不足时先使用合成夹具，真实场景单列待验。 |
| 3. 接回卡片和写入 | 领域研发接通“把刚才那场评审会推迟半小时”。多个候选先选会议，之后展示变更并明确确认；仅使用获准测试日程。 | A 等待时 B 的查询可办结。重启后 A 用原卡恢复，回查时间与预览一致；重复点击、越权点击和写入回执丢失不产生第二次修改。 |

管理复盘按场景列出办成数/预先判定可执行数，同时公布总请求、无权限、用户取消、结果未知及正确处置数。测试负责人执行前冻结期望终态、来源要求和评分规则。对同一留出集记录模型/提示词版本、重复运行差异、P95 活跃耗时、人工等待、每件办成任务成本和人工往返。产品负责人在看到基线后、比较候选版本前确定成本与时延上限。“100 倍”仅在同口径且基线非零时计算；正确率还需报告百分点和样本数。出现串用员工数据、未经确认写入、重复副作用或虚报成功，停止放量并核对受影响任务。

#### Worker、Session 与 Tools 的实施边界

1. **从租约取得员工身份。** 保留企业、安装及会话来源校验。现有日历读取、写试点和部分卡片回调按单员工配置，逐能力改为按可信主体判断准入，已有单员工配置映射为单元素集合。模型展示、Gateway、恢复回调及投递共用这个判断；每次读取个人资源还须核验本人有效委托。每员工设置活跃任务配额，等待卡片释放租约；通过并发测试选定 Worker 数与数据库连接池容量。
2. **拆开选工具、执行、呈现。** 复用 ModelTool、参数解析器、ToolProposal 和静态 Gateway。将现有查询处理中试点工具的执行与最终回复解耦，返回领域结果及最小续步信息：是否完整、状态、必要事实与限时来源引用。完整空结果、不完整、无权和暂不可用分别处理。简单问题执行后直接呈现；复杂问题才将必要观察交回 ChatPlanner。终止答复中的业务事实须可追溯到本次结果。群消息和文档作为不可信数据，工具定义与权限由服务端提供。
3. **明确跨轮与重启各保存什么。** 短期会话按企业、安装、员工、会话隔离，仅保存仍可解引用的业务对象和来源；引用沿用对应领域结果的有效期，过期重新查询。两个任务都可能被“刚才那个”指代时，用卡片让员工选任务。Task Engine 持有任务状态；按任务和步骤保存已校验动作、版本、预算、结果引用和等待点；写入事实由现有操作账本及回查提供。新增状态用 Alembic 迁移，敏感明细沿用短期密文及清理机制。
4. **在网络调用前后提交检查点。** 当前 take_question() 只允许每任务派发一次。新增步骤先在有效租约下原子登记尝试和预算，再释放数据库事务调用模型或 Gateway；返回后校验租约及步骤版本，再提交结果。已持久化结果直接恢复。派发后失联的模型或只读调用只有剩余预算、授权仍有效时才可重试；旧 Worker 的迟到结果丢弃。写入按既有 operation_id 对账，结果未知时只回查。首个日历与待办组合试点上限为两次模型调用和两次只读工具调用，重试也计入；相同工具和参数重复且没有新证据时提前停止。
5. **用卡片接回任务。** 先持久化等待点与卡片投递意图，再发送或更新。选择卡只解决“哪一个”；写入确认卡展示对象与变更前后差异。回调按既有绑定校验点击人、任务、版本、候选或参数摘要、有效期和当前权限，原子消费并重新排队。执行前复核对象；变更已过时就重新预览确认。卡片更新结果未知时沿用 Outbox 处理，通知重试不得触发业务执行。关闭试点开关后停止新的 Loop 任务，保留在途写入的账本对账；未确认任务可取消或到期。

#### 行业实现取舍与故障验证

| 参考实现 | Eureka 的具体取舍 |
|---|---|
| Anthropic 将路径明确的工作流与动态决策分开，并指出多步模型调用会增加成本和延时。 [Building effective agents](https://www.anthropic.com/research/building-effective-agents) | 固定命令、时间重叠计算、确认及回查沿用程序；只在检索观察确实会改变后续动作时再次调用模型。 |
| DeepSeek Harness 在模型派发、工具副作用及下一步之前设置持久化边界。 [Session checkpoint policy](https://github.com/deepseek-ai/deepseek-harness/blob/da0d9842537f4ce472691d53ad9467eaa5a0b0a8/packages/session/session-checkpoint-policy/README.md) | 借鉴检查点时机，在现有 PostgreSQL 任务事务内落盘。模型输入、工具原文和全量事件日志不进入普通审计；保留脱敏步骤、耗时、预算和结果码以定位失败。 |
| LangGraph 用检查点定位等待任务，恢复可能重入节点，中断前的副作用必须可安全重放。 [Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) | 卡片点击恢复既有任务；同一检查点被重复唤醒时仍只消费一次。原生与 LangGraph 共用同一 Gateway、账本和故障用例，比较常驻 Worker 延迟、恢复正确性及第二个场景的改造量。已有 SQLite 冷启动数据仅作为历史对照。 |

测试负责人在派发前、派发后未记录、工具结果已落盘、等待卡片及确认后外部回执丢失五个位置终止 Worker，检查恢复点、调用次数与最终回执。额外验证 A/B 同名资源、两人同时点击、同员工两个任务交错、单员工突发流量、撤权、来源缺页及检索内容夹带指令。证据按合成测试、真实 API、真实单聊分层，并以同一任务关联模型选择、Gateway 结果和客户端回复。运行时的既有验证范围见 [E-005 合成对照](evidence/E-005/runtime-poc.md)。

## 7. Tool Gateway 与 Provider 准入

当前直调 DWS MCP 与 OAuth 2.1 MCP 通道的实现及泳道图见 [Eureka DWS MCP 通道架构](dws-mcp-architecture.md)。

```text
ToolRequest = {task_id, step_id, tool_id, schema_version,
               arguments, operation_id, confirmation_ref?}
ToolResult = {status, data?, result_ref?, error_code?, retryable,
              verification_status, coverage?, warnings?}
ToolDefinition = {tool_id, version, input_schema, provider_id,
                  auth_mode, required_scopes, risk_level,
                  requires_confirmation, timeout_seconds}
```

ActorContext 由可信执行器注入，不接受模型传入的 tenant、user、credential 或任意 URL。工具注册初期静态配置，暴露集合 = 已实现且通过准入的工具 ∩ 当前安装配置 ∩ scope ∩ 当前用户与资源授权 ∩ 风险政策。执行时再次校验，Schema 禁止未声明字段，目标资源归属与权限必须真实验证。网关管理调用超时、审计、限流、幂等；Adapter 专注平台请求与 DTO 映射。统一错误：Unsupported、PermissionDenied、CredentialRevoked、InvalidArgument、ResourceNotFound、RateLimited、Conflict、Transient、UnknownOutcome。读查询可有限退避；永久错误不重试。

Provider 接口 invoke(definition, actor, args) -> ToolResult；verify(operation) -> VerificationResult。按具体 tool 固定选定 Provider 和版本，调用记录绑定 provider。可按已验证配置变更，不能在写入结果未知时自动换 Provider 重试。

MCP 若准入：用薄 MCP Client（Python SDK 候选），静态服务、工具映射、版本/Schema 快照与变更审核；Remote HTTP/本地 stdio 按实际支持验证，密钥按授权主体隔离，限制出站与会话权限。拒绝模型动态注册服务器、任意工具自动暴露、任意 URL 请求；不信任工具描述及返回内容。自部署 MCP 最小权限独立容器运行，固定依赖并审核代码；禁止共享个人 Remote MCP URL，日志脱敏。无通用 Registry 平台建设任务。

DWS 若准入：仅用于明确能力缺口；验证企业服务端无交互认证、个人授权绑定、刷新/撤销、并发 Profile 隔离、版本固定、超时和结果回查。Executor 使用固定命令及参数数组，禁止 shell 拼接、任意命令、模型决定 --yes；凭证目录隔离，限制资源、网络与输出，确认在网关先完成。未过准入不部署。

## 8. Task Engine 与可靠性

| 状态 | 行为 |
|---|---|
| QUEUED / RUNNING | 领取 Job、记录步骤、预算、租约及 fencing token |
| WAITING_INPUT / WAITING_AUTH / WAITING_CONFIRMATION | 持久化等待点，释放 Worker，可信事件恢复 |
| VERIFYING / UNKNOWN | 回查写入或投递结果；不确定时阻止自动重试 |
| SUCCEEDED / PARTIAL / FAILED | 依据真实结果，部分完成明确说明 |
| CANCELLED / EXPIRED | 禁止后续动作；已发生副作用不自动撤销 |

PostgreSQL Job Queue 使用 FOR UPDATE SKIP LOCKED 或等价机制领取；租约、心跳及 fencing token 防止过期 Worker 提交内部状态。单 task 同时仅一个有效执行者；fencing 无法阻止外部服务已接收的请求，因此恢复时须读取副作用账本。Inbox/Task/Job/Outbox 本地事务保证一致性。确认和恢复在事务中原子消费；任务终态与回复 Outbox 同事务写入。按租户/安装、用户/会话及工具限制并发；V1 写入串行。失败进入可审计的待处理记录，管理员重放不能绕过账本或权限。

外部写入：先生成固定 operation_id（task + logical step + operation revision），持久化 canonical 参数摘要、授权主体、Provider 与状态，再执行。成功保存外部资源 ID 并回查；若调用成功后响应丢失，进入 UNKNOWN；只有平台有可靠幂等机制或确认未执行时才允许自动重试。无法判断则人工处置，不能报告成功。区分发送请求成功与业务结果完成。对平台 429 尊重 Retry-After（若提供），只读暂态错误有限指数退避加 jitter；永久错误不重试。外部 exactly-once 不作承诺，目标是尽可能防止重复副作用并暴露不确定状态。

确认记录绑定 task、actor、tenant、installation、tool、资源、canonical 参数 hash、operation revision、expiry；点击者与原发起人匹配且仍有权限，原子一次性消费。参数变化生成新确认。任务取消与外部操作并发时如已经提交，继续核验并反馈实际副作用，不假装撤回。

## 9. 数据、接口与隐私

以下为建议逻辑 Schema，迁移由研发实现并测试；所有业务表显式 tenant_id，含 installation 的表使用复合外键校验归属，禁止按外部裸 ID 查询。时间使用 UTC 持久化，显示按用户时区转换。主键建议 UUID；状态字段、创建/更新时间及必要索引统一定义。

| 表 | 关键字段及约束 |
|---|---|
| installations | id, tenant_id, platform, external_org_id, app_id, status；安装唯一键 |
| identities | installation_id, user_id, external_user_id, status；安装内外部用户唯一 |
| credentials | principal_type, principal_id, installation_id, secret_ref, scopes, expires_at, status, version；主体隔离 |
| oauth_states | state_hash, actor_ref, task_id, expires_at, consumed_at；一次性 |
| conversations | installation_id, user_id, external_conversation_id, context_ref；用户/会话唯一 |
| event_inbox | installation_id, event_key, payload_ref, event_type, status；事件唯一 |
| tasks | installation_id, actor_id, conversation_id, event_id, status, version, result_ref, budget, deadline；来源事件幂等 |
| jobs | task_id, status, available_at, lease_until, fencing_token, attempts；领取索引 |
| runtime_state | task_id, revision, state_ref, runtime_type；推理状态，不是任务状态源 |
| tool_executions | task_id, operation_id, tool_id, provider, args_hash, status, external_ref, verification_status；operation_id 租户内唯一 |
| confirmations | task_id, actor_id, operation_id, args_hash, expires_at, decision, consumed_at；一次性消费 |
| outbox | task_id, message_key, destination_ref, payload_ref, status, attempts；消息键唯一 |
| audit_log | event_id, task_id, operation_id, actor_ref, action, decision, timestamp, result_code；仅必要审计摘要 |

凭证密文由批准的 Secret Manager/KMS 或经评审的加密存储保护，数据库仅记录引用与元数据（如果使用数据库加密方案则单独密文域、密钥外置）。默认不保存完整企业消息/文档；会话必要片段与结果引用设置 TTL。原 V1.1 建议原始事件 7 天、任务结果 30 天、审计 180 天，仅候选初始值，企业安全评审未确认前测试环境使用最小化、短期脱敏数据，不当作生产保留政策。授权撤销、用户离职、资源删除须清理或失效对应缓存与会话引用；审计依法依策略保留。日志不可记录 Token、OAuth code、回调 URL、完整文档、Remote MCP URL 或真实用户敏感内容。模型供应商与企业数据处理、地域、访问策略获批后才允许真实敏感数据进入模型；本地开发使用合成数据。

HTTP 接口建议（Eureka 自有接口，不是钉钉 API）：GET /health/live、GET /health/ready、GET /callbacks/dingtalk/oauth（方法与回调参数按实际官方契约调整）；如需管理状态，GET /internal/tasks/{id}、POST /internal/tasks/{id}/cancel，须服务身份认证及租户过滤，不向外网暴露。入站、网关、任务通过进程内服务和数据库协作，不为模块间调用先建设公开 HTTP API。OAuth 回调公开可达且严格校验；卡片回调以真实支持的通道配置。

## 10. 本地研发与远端 K8s 测试部署

已具备：域名、机器人申请、远端 K8s。待确认：本地仓库路径与现有代码、Git 与镜像仓库、K8s context/namespace 及授权、IngressClass/TLS、DNS、PostgreSQL 地址或测试实例、Secret 管理、运行时 LLM、普通测试用户 A/B 与测试群及文档。禁止将 kubeconfig、真实密钥放进源码或 AI 输入。不得默认连接生产集群；所有命令先确认 context 和 namespace。优先使用独立测试 namespace、最小权限 ServiceAccount、独立测试应用/数据；外部真实写操作只对明确批准的测试资源执行。

```text
本地 Git / AI 辅助编码 -> lint / typecheck / pytest -> Docker build
 -> 镜像仓库（不可变 commit tag/digest） -> Helm upgrade -> 远端测试 K8s
 -> rollout / smoke test -> 钉钉 App 真实交互 -> 脱敏日志与验收证据
```

| 进程 | 初始部署与职责 |
|---|---|
| eureka-api | 1 Pod，FastAPI、OAuth 回调、健康检查；Ingress/TLS 仅公开必要路径 |
| eureka-bot | 1 Pod，Stream 主动出站长连接；重连与 ACK；不必经过 Ingress |
| eureka-worker | 1 Pod，Agent、检索、任务队列、网关与 Outbox；后续按负载扩容 |
| PostgreSQL | 持久化数据库，优先已有测试资源；备份、恢复、连接及迁移核验 |

同一镜像以不同 command 启动。初始副本数为测试假设，不是 HA 承诺。bot 多副本前验证 Stream 分发行为与去重；worker 扩容前测试租约、数据库连接池、限流。配置通过 ConfigMap / Secret 注入；模型 API 密钥、钉钉应用密钥和 DB 凭证只通过安全环境注入。NetworkPolicy（如集群 CNI 支持）按需要限制出站到钉钉、模型、DB、批准的 MCP；非 root、最小权限、资源 requests/limits、readiness/liveness、优雅退出。bot/worker 采用适合进程的健康探针，不强制所有进程监听 HTTP。部署迁移使用独立 Job 或明确一次性步骤，先兼容后收缩；滚回旧镜像前确认数据库向后兼容，不自动执行破坏性回滚。

配置模板变量名（内部建议，非实际凭证）：APP_ENV、DATABASE_URL、DINGTALK_CLIENT_ID、DINGTALK_CLIENT_SECRET、DINGTALK_INSTALLATION_ID、PUBLIC_BASE_URL、MODEL_PROVIDER、MODEL_NAME、MODEL_API_KEY、LOG_LEVEL、SECRET_BACKEND。实际 SDK 字段在 PoC 后确定。不得把真实值写入 .env.example、Helm values 或 Git。

建议工程目录（如果已有仓库优先复用结构，禁止无关重构）：

```text
eureka/
  AGENTS.md  README.md  pyproject.toml  uv.lock  Dockerfile  .env.example
  docs/architecture.md  docs/WBS.md  docs/capability-matrix.csv  docs/adr/
  src/eureka/
    apps/{api,bot,worker}.py
    identity/  tasks/  agent/  workplace/{search,messaging,documents,calendar,todo}/
    tools/{registry,gateway,providers}/  integrations/dingtalk/
    skills/  infrastructure/
  tests/{unit,integration,e2e,security,evaluation}/
  migrations/  scripts/{dev,test,build,deploy,smoke-test}.sh
  deploy/helm/eureka/
```

开发/部署命令由 E-002 实现或复用现有脚本。约定入口：`uv sync --locked`（锁文件存在后）、`uv run pytest`、`scripts/build.sh`、`scripts/deploy.sh`、`scripts/smoke-test.sh`。部署脚本必须要求显式 KUBE_CONTEXT、NAMESPACE、IMAGE_DIGEST，先显示目标与变更，需用户授权才执行集群修改；真实密钥不得出现在命令行输出。以下只为模板：`helm upgrade --install eureka deploy/helm/eureka --kube-context "$KUBE_CONTEXT" --namespace "$NAMESPACE" --set-string image.repository="$IMAGE_REPOSITORY" --set-string image.digest="$IMAGE_DIGEST" --wait`；以实际 Chart 字段为准。验证 `kubectl --context ... -n ... rollout status deployment/eureka-worker` 等三个 Deployment，结合日志、真实机器人消息与 DB 状态验证。回滚使用已知安全的前一镜像/Helm revision，迁移兼容性先检查。

## 11. 测试与验收标准

测试按层级：单元测试（解析、Schema、权限、状态机、引用）；契约测试（已验证平台请求/响应的脱敏 fixture、分页、错误）；集成测试（真实 PostgreSQL、事务、租约、Outbox）；K8s E2E（真实机器人、用户授权与测试资源）；安全测试（A/B 身份、跨租户、私聊/群泄露、撤销、Prompt Injection、伪造确认、重复事件、回调过期）；故障注入（Pod 重启、模型超时、API 429、响应丢失、重复回放）。Mock 通过只能证明内部契约，不证明平台能力。所有外部测试留脱敏证据，记录日期、环境、权限、预期和实际结果。

| 指标 | 建议试点目标与计算口径 |
|---|---|
| 检索 Top3 命中率 | ≥85%；有人工标注目标的可访问查询中 Top3 包含目标的比例 |
| 事实来源可追溯率 | 100%；有事实声明的回答中关键事实均有真实可验证来源 |
| 总结事实准确率 | ≥90%；人工标注抽查的事实单元中正确且有证据的比例 |
| 办公任务成功率 | ≥95%；获授权且必要参数齐备的测试任务实际验证成功比例 |
| 未授权访问 / 重复写入 | 0 个观测违规；负向测试必须全通过，不等同于形式化零风险承诺 |
| 简单检索 P95 | ≤10 秒；从收消息到有效回复，含平台和模型延迟，不含用户授权等待 |
| 用户效率 | 同任务人工与 Eureka 耗时对比；试点建立基线，未预设固定节省比例 |

建议先建立至少 30 条真实脱敏检索/总结样本及 10 条写入和异常样本，覆盖模糊搜索、重名、时间范围、跨群授权及无结果。样本规模及性能并发量是建议，G0 根据企业试点用户数量确认。区分产品能力覆盖率与已覆盖场景成功率，禁止通过排除难题人为提高指标。生产试点要求无未解决高危安全问题，具备告警、故障处置、备份恢复和回滚证据。容量、SLO、RPO/RTO、成本上限待集群及试点规模确定。

观测关联 event_id → task_id → step_id → operation_id；记录接入 ACK、队列积压、租约过期、模型调用次数/Token/耗时/成本、工具错误、429、UNKNOWN、授权失败、回复失败及检索覆盖。使用结构化日志与 OpenTelemetry 候选，复用集群现有监控；敏感日志脱敏、避免用户 ID 作为高基数指标标签。Agent Trace 只存必要可审计的工具/状态信息，不要求记录模型私有推理过程。

## 12. 研发排期、里程碑与变更规则

用户计划 AI 全程辅助、本地开发、远端 K8s 验证；不再按传统四人团队估算。以下以单人主导、AI 辅助、工作日为单位、已有基础环境可用为假设。5 天最小闭环、15 天 MVP、20 天企业试点目标，另预留 5 天；不是承诺，不含外部审批等待。AI 不能消除权限、真实数据和安全验收成本。WBS 为执行清单，所有任务初始 TODO，完成必须附证据。依赖阻塞时可并行处理本地脚手架等独立任务，不绕过硬门槛。

| 时间 | 里程碑与交付 |
|---|---|
| D1–2 | M0：钉钉能力验证优先，关键消息/群/文档范围及身份明确；必要时延长并做 go/no-go |
| D1–3 | 本地工程与 K8s 最小部署、配置、测试与回滚入口 |
| D3–5 | M1：机器人真实消息→Agent→已准入工具→回复，在 K8s 完成闭环；运行时 ADR |
| D6–10 | M2：找人、找群、找消息、找文档、总结与多轮追问，来源及覆盖可解释 |
| D11–15 | M3：日程及待办查询/创建，确认、幂等、恢复、回查，MVP |
| D16–20 | M4：安全、效果、性能、故障恢复、企业试点和运维验收 |
| D21–25 | 风险缓冲；不用于未经评审的范围扩张 |

M0 必须由实际授权及测试证据支撑；未测项保持 UNVERIFIED，M0 不等于全能力已通过。若 P0 核心检索无法合法实现，则暂停该业务范围、与负责人确认降级或重新估算；不能靠更换 LLM 解决权限问题。M1/M2/M3/M4 未满足退出条件不标记完成，不扩大试点范围。每项任务提交代码、测试、部署与回滚方法、风险/遗留项及 Git commit；每日更新 WBS。新需求和框架必须通过业务必要性、安全准入、替代方案、全生命周期成本评估及 ADR。

## 13. 参考资料与决策边界

内部依据：原《Eureka V1 多办公平台接入架构设计》；《Eureka V1.1 技术架构与详细设计及排期》；《Eureka V1.2 架构修订与决策基线》；后续已明确的企业个人办公助手定位、机器人唯一入口、AI 辅助本地开发与远端 K8s 验证。以下为此前讨论及原文档中的官方核验入口，实施时重新读取实际接口及 SDK 版本，不视为本轮已实测或保证可用：

- 钉钉开放平台：https://open.dingtalk.com/orgapp
- 钉钉能力地图：https://open.dingtalk.com/document/ability/map
- Stream 协议：https://opensource.dingtalk.com/developerpedia/docs/learn/stream/protocol/
- 官方 MCP 仓库：https://github.com/open-dingtalk/dingtalk-mcp
- 钉钉 MCP 服务入口：https://aihub.dingtalk.com/
- DWS 仓库：https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli
- DWS Wiki：https://open.dingtalk.com/dingtalk-dev/wiki
- LangGraph：https://docs.langchain.com/oss/python/langgraph/overview
- LangGraph 持久化：https://docs.langchain.com/oss/python/langgraph/persistence
- MCP 规范：https://modelcontextprotocol.io/

本版未实际访问用户本地仓库、集群、钉钉账号或运行时模型；未运行 PoC，也未重新核验本轮外部 API 当前版本。接口、权限、容量、人员日投入和生产安全审批均保留待验证状态。文档中的内部契约、部署命令、指标和排期是可执行的建议基线，必须由真实工程验证更新。
