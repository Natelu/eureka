# Eureka 消息处理架构

以当前仓库实现为准。主线使用「我今天有什么日程？」说明收件、工具执行和回复投递，再说明通用互动卡片确认与二次选择分支，以及其余入站路由。外部直调 MCP 通道细节见 [Eureka DWS MCP 通道架构](dws-mcp-architecture.md)。

图中 `类名.方法()` 表示类上的方法，`模块名.函数()` 表示模块级函数。Worker 的入口是模块级函数 `worker.main()`，模型开启时使用类方法 `ChatPlanner.from_env()` 初始化 Planner。其他带类名前缀的调用是实例方法。

## 1. 收件与入队

```mermaid
sequenceDiagram
    participant D as 钉钉 Stream
    participant B as Bot 进程
    participant I as 入站路由
    participant P as PostgreSQL

    D->>B: 消息回调
    B->>B: InboxHandler.process() 在线程中调用 InboxHandler.persist()
    B->>I: inbound.accept_callback()
    I->>I: 校验租户、机器人、会话和发送人
    alt 正常入队
        I->>I: 解析 command，普通私聊或 /ask 可转成 model_query
        I->>P: inbox.receive() 写入 event_inbox、tasks、jobs
        Note over I,P: 新任务为 QUEUED，问题由 CredentialCipher.seal_question() 加密保存
        P-->>I: 事务提交，返回 task_id
        I-->>B: task_id
        B-->>D: STATUS_OK
    else 主动忽略
        I-->>B: None
        B-->>D: STATUS_OK
    else 参数或身份校验失败
        B-->>D: STATUS_BAD_REQUEST
    else 数据库异常
        B-->>D: STATUS_SYSTEM_EXCEPTION
    end
```

- `InboxHandler.process()` 是 Stream SDK 处理机器人消息的异步入口；群消息要求 @机器人，私聊受可选成员名单限制。开启多选表单卡片时，Bot 同时注册 `FormCardCallbackHandler` 处理 Stream 卡片提交回调（`/v1.0/card/instances/callback`）。Bot 主动忽略的事件也返回 `STATUS_OK`。正常入队时，这个回执表示收件事务已提交。 [bot.py](../src/eureka/apps/bot.py#L51) · [bot.py](../src/eureka/apps/bot.py#L64) · [inbound.py](../src/eureka/integrations/dingtalk/inbound.py#L27)
- `inbox.receive()` 用租户、安装和消息 ID 去重。入站元数据一致时复用已有任务，发送人、会话或命令等元数据冲突时拒绝。模型问题正文存入独立的 `eureka_secrets.model_questions`。 [inbox.py](../src/eureka/tasks/inbox.py#L25)

## 2. 领任务、选工具与执行查询

```mermaid
sequenceDiagram
    participant P as PostgreSQL
    participant W as Worker / profile_check
    participant A as ChatPlanner
    participant L as 大模型
    participant G as Tool Gateway / 业务适配器
    participant D as 钉钉 OpenAPI / MCP

    W->>P: leases.claim(command=model_query, seconds=120)
    P-->>W: LeasedJob，任务进入 RUNNING
    W->>W: profile_check._read() 核验/续期委托并读取问题
    W->>A: ChatPlanner.plan_tool(question, 试点开关)
    A->>L: POST /chat/completions，传入问题、北京时间和工具 Schema
    L-->>A: 模型响应
    A->>A: planner.parse_tool_proposal() 校验工具名、调用数量和参数
    A-->>W: ToolProposal 或 None
    opt 选中日历查询工具（示例主线）
        W->>G: gateway_calendar.read_calendar_range(start_date, end_date)
        G->>G: gateway_calendar.read_calendar_pilot() 校验试点身份
        G->>D: calendar_binding.resolve_own_calendar() 定位本人主日历
        D-->>G: 主日历信息
        G->>D: OwnCalendarSource.list_events() 分页查询
        D-->>G: 日程数据
        G-->>W: CalendarResult(status, events)
    end
```

- `profile_check.process_model_query()` 经 `_process()` 领任务。进入 `_read()` 后，开启 OAuth 时调用 `gateway_delegated.resolve_active_delegated_token()` 核对本人委托（距过期 ≤ 5 分钟且有 `refresh_token` 时，自动调用 `oauth.refresh_user_token()` 并在安装行锁内经 `authorization.refresh_personal_grant()` 原子轮换，拒绝复活已撤销凭证）；随后 `CredentialCipher.take_question()` 原子标记并读取问题。工具是否提供给模型由服务端试点配置决定。 [worker.py](../src/eureka/apps/worker.py#L100) · [profile_check.py](../src/eureka/tasks/profile_check.py#L197) · [gateway_delegated.py](../src/eureka/tools/gateway_delegated.py#L48) · [leases.py](../src/eureka/tasks/leases.py#L36)
- `ChatPlanner.plan_tool()` 调用模型，每次处理尝试接受最多一条工具调用。模型没选工具时生成帮助回复，模型不可用或提议非法时生成暂不可用回复。 [planner.py](../src/eureka/agent/planner.py#L78) · [profile_check.py](../src/eureka/tasks/profile_check.py#L187)
- Gateway 门面（`gateway.py`）按业务域拆分为 `gateway_delegated.py`、`gateway_calendar.py`、`gateway_todo.py`、`gateway_documents.py`。日历查询使用本人委托凭证将北京时间日期范围转成 UTC 区间，`OwnCalendarSource.list_events()` 分页时复核授权；待办查询优先走直调 DWS MCP 通道，详见 [Eureka DWS MCP 通道架构](dws-mcp-architecture.md)。 [gateway_calendar.py](../src/eureka/tools/gateway_calendar.py#L29) · [calendar_binding.py](../src/eureka/integrations/dingtalk/calendar_binding.py#L34) · [calendar.py](../src/eureka/integrations/dingtalk/calendar.py#L43)

## 3. 生成回复、发送与回查

```mermaid
sequenceDiagram
    participant W as Worker / 业务处理
    participant P as PostgreSQL
    participant O as Worker / 投递
    participant R as RobotReplies
    participant D as 钉钉 OpenAPI

    W->>W: calendar_read_reply.stage_calendar_reply() 复核授权并生成正文
    W->>P: CredentialCipher.seal_calendar_reply() 加密暂存正文
    W->>P: leases.finish_with_reply() 更新任务、写 Outbox、删除 job
    W->>P: 清理 model_questions，提交业务事务
    O->>P: delivery.deliver_one() 领取 PENDING 并提交为 SENDING
    O->>P: calendar_read_reply.take_calendar_reply() 校验接收人、授权和有效期
    P-->>O: 有效时取回并解密正文
    O->>R: RobotReplies.send_calendar_read_result()
    R->>D: RobotReplies._send_text() 调用私聊 batchSend
    D-->>R: 发送结果与 processQueryKey
    R-->>O: 投递状态与回执
    O->>P: 更新 reply_outbox
    opt ACCEPTED 且到达回查时间
        O->>R: delivery.verify_one() 调用 RobotReplies.read_confirmed()
        R->>D: 查询已读状态
        D-->>R: 已读查询结果
        R-->>O: 是否有目标接收人的已读证据
        O->>P: 有已读证据时更新为 DELIVERED
    end
```

`stage_calendar_reply()` 用 Python 格式化 `CalendarResult`，按北京时间最多展示 10 条，空列表生成无日程提示，部分结果附说明。模型调用结束于选工具阶段。 [profile_check.py](../src/eureka/tasks/profile_check.py#L162) · [calendar_read_reply.py](../src/eureka/tasks/calendar_read_reply.py#L29)

`tasks.SUCCEEDED` 表示业务结果已处理并入队。`reply_outbox.ACCEPTED` 表示发送接口返回回执，`DELIVERED` 表示回查到已读证据。回查最多三次，发送结果不确定时记为 `UNKNOWN`，避免重复发送。 [leases.py](../src/eureka/tasks/leases.py#L89) · [delivery.py](../src/eureka/tasks/delivery.py#L50) · [reply.py](../src/eureka/integrations/dingtalk/reply.py#L335)

## 4. 通用交互确认与二次选择分支

**复用边界**：所有涉及用户显式确认（外部写入、高风险动作）或二次选择（多候选勾选、消歧、批量操作）的业务环节，均统一复用以下两套通用卡片交互机制，而非按业务域各自实现。当前日程单条/批量操作与个人待办创建为首批接入业务，后续新增能力直接复用同一契约与账本。

```mermaid
sequenceDiagram
    participant U as 钉钉用户
    participant I as API / Bot 回调入口
    participant W as Worker / 任务与投递
    participant P as PostgreSQL
    participant D as 钉钉 OpenAPI

    alt 分支 A：单次动作确认（StandardCard + ConfirmationCardSpec，适用所有单笔确认）
        W->>P: profile_check._handoff_write_proposal() 创建写入子任务并 offer_write() 置为 WAITING_CONFIRMATION
        alt 开启互动卡片 (confirmationCard.enabled)
            W->>P: confirmation_card.register_confirmation_card() 持久化随机回调令牌与密文
            W->>D: RobotReplies.send_confirmation_card() 发送 StandardCard（确认执行 / 取消）
            U->>I: 点击按钮 -> API POST /callbacks/dingtalk/card/{token}
            I->>P: card_callback 核验令牌、主体、计划哈希与授权 -> 推进 CONFIRMED 或 CANCELLED
            I->>D: RobotReplies.update_confirmation_card() 原地刷新卡片状态
        else 关闭卡片或发送失败（自动降级文本确认）
            W-->>U: Outbox 投递文本确认草稿
            U->>I: 原私聊发送确认命令 -> private_confirmation.accept_confirmation() -> CONFIRMED
        end
        opt 用户确认执行（任务回到 QUEUED）
            W->>P: write_operations.reserve_write() 复核授权并先提交 DISPATCHED
            W->>D: 业务适配器提交写入并执行独立 GET 回查（最多 3 次）
            W->>P: 记录 VERIFIED / FAILED / UNKNOWN 并写入终态 Outbox
            W->>D: delivery._deliver_write_result() 优先原位刷新确认卡片（失败降级文本）
        end
    else 分支 B：多选 / 二次选择（FormCard + BatchSelectionSpec，适用所有勾选与二次选择）
        W->>P: batch_selection.stage_batch_selection() 加密保存候选项并写 Outbox
        W->>D: RobotReplies.send_form_card() 发送多选表单卡片（关闭或失败降级文本清单）
        U->>I: 勾选后提交 -> Bot FormCardCallbackHandler (Stream /v1.0/card/instances/callback)
        I->>P: batch_selection.handle_batch_form_callback() 校验主体与授权 -> 推进 CONFIRMED 或 CANCELLED
        I->>D: RobotReplies.update_form_card() 原地刷新为处理中或已取消
        opt 用户确认提交
            W->>P: 单次派发围栏 (CONFIRMED -> RUNNING) 逐条执行并做独立 GET 回查
            W->>D: delivery.deliver_one() 原位刷新表单卡片展示汇总终态（失败降级文本）
        end
    end
```

- **单次动作确认（`ConfirmationCardSpec`）**：绑定原用户、原私聊、操作 ID、256 位随机回调令牌（或一次性文本确认码）和计划哈希，禁止卡片转发（`enableForward=false`）；回调与终态投递共用卡片行锁，避免迟到回调覆盖终态。首批接入单条日程创建/修改/取消（`calendar_jobs.process_calendar_write()`）与个人待办创建（`gateway_todo.run_todo_pilot()` → `todo_jobs.process_todo_write()` → `todo.submit_personal_todo()` / `verify_personal_todo()`）。 [profile_check.py](../src/eureka/tasks/profile_check.py#L77) · [confirmation_card.py](../src/eureka/tasks/confirmation_card.py#L34) · [card_callback.py](../src/eureka/apps/card_callback.py#L104) · [private_confirmation.py](../src/eureka/tasks/private_confirmation.py#L51) · [delivery.py](../src/eureka/tasks/delivery.py#L32) · [calendar_jobs.py](../src/eureka/tasks/calendar_jobs.py#L76) · [todo_jobs.py](../src/eureka/tasks/todo_jobs.py#L54) · [gateway_todo.py](../src/eureka/tools/gateway_todo.py#L134) · [todo.py](../src/eureka/integrations/dingtalk/todo.py#L329)
- **多选 / 二次选择（`BatchSelectionSpec`）**：基于钉钉新版互动卡片（`MULTI_CHECKBOX_GROUP`）与 Stream 回调，禁止转发（`supportForward=false`），客户端本地勾选、单次提交并校验主体与当前委托；执行前先落 `CONFIRMED -> RUNNING` 围栏防崩溃重发，每条独立回查并原位刷新终态。首批接入日程批量创建/修改/取消（上限 10 条）与多人会议重名参会人消歧，并在处理期间原位展示真实步骤或 `i/N` 进度。 [batch_selection.py](../src/eureka/tasks/batch_selection.py#L50) · [batch_selection.py](../src/eureka/tasks/batch_selection.py#L235) · [batch_selection.py](../src/eureka/tasks/batch_selection.py#L322) · [delivery.py](../src/eureka/tasks/delivery.py#L158) · [gateway_calendar.py](../src/eureka/tools/gateway_calendar.py#L70)
- **非交互消息（IM-04）**：默认通过 RobotReplies 统一发送原生 `sampleMarkdown`（title/text），使用醒目标识、可信终态提示、加粗标题和独立斜体 AI 署名。不使用未确认支持的 HTML 颜色或原生副标题；普通回复、只读结果、授权链接和通知均走 Outbox，不再创建只读 AI 进度卡。需要用户操作时才创建确认、澄清、选人、帮助快捷操作等卡片；原互动卡回调及终态更新保留，选人后的只读查询结果另发富文本。旧 AI 流式卡生命周期代码仅保留兼容与测试，不作为 Worker 新卡入口。投递异常不盲目重发。
- **日常对话（IM-04）**：统一 Agent Loop 的首轮提示词结合服务端当前用户准入能力；验证钉钉入站主体后，昵称经长度及字符校验随原加密问题传递，只在 user-role 消息中作为非权威显示标签。无昵称不猜测，不从昵称推断身份或权限；业务动作仍须 Gateway 准入和确认。

- **revision 50 后 IM-04 回复呈现候选**：原生 Markdown 保持为非交互通道。加密 Outbox 传递文本及受限呈现元数据；只有自然回复的强调样式及授权文档候选的实际标题链接可激活，其他外部内容仍按字面转义。仅已核验候选或程序校验过的日期/时间/时长偏好发签名选择卡；自由澄清不展示虚构选项。普通 Markdown 署名仍独立斜体，不承诺钉钉原生副标题或灰色字体。

### IM-06 原始用户消息动态执行表态（本地候选）

- 钉钉原消息的文字表态是执行状态的独立投影，并非机器人出站富文本角标。仅可信 Stream 私聊自然请求创建绑定原任务的 `message_activity` 行；卡片回调、群消息、内部合成任务不生成表态。启用时由唯一后台路径投递原消息「收到」，禁用时保留原收件回复。
- Agent runtime 仅上报固定语义阶段和经校验的数量：理解请求、定位工具、读取日程/联系人/群消息/文档、找到文档、核对结果、整理结果。禁止透传用户原话、文件标题、姓名、模型推理、工具参数、资源 ID 或凭证。使用已有 Planner、工具执行/结果以及任务与 Outbox 的真实证据，不增模型调用。
- 独立 Worker 后台 dispatcher 从持久化投影认领需更新的行，数据库认领事务内不发外部请求。按任务每 3 秒更新 `◐/◓/◑/◒`，每一轮只展示当前有意义节点；阶段变化可合并，不生成额外进度消息。状态是平台文本表态逐帧切换，不承诺原生 GIF 或高频动画。配置 `agentActivity.enabled`、`agentActivity.frames`、`agentActivity.intervalSeconds`（2–10 秒），默认关闭，仅 eureka-dev 工具 profile 打开。
- 停止语义：直接 Outbox 受理后显示已回复；待决补充/选人/确认使用真实 goal/child 和出站状态，暂停、授权等待、取消、失败和投递不明显示相应固定状态。跨 Worker 认领互斥，过期认领或未知/失败投递停更且不重试，延迟帧不能标记已恢复任务终态。状态与动画仅作交互辅助，不作为业务写入成功或权限证明。
- 迁移 0066 新增独立 `message_activity` 表，权限仅新增表的 SELECT/INSERT/UPDATE；普通消息 `sampleMarkdown`、交互卡片、Tool Gateway、业务确认保持不变。发布需用户授权，真机需验证钉钉表态的回撤/重贴、四帧显示、时序与长任务停止、PC/手机差异。

## 5. 其他入站路由

| 消息 / 事件 | 处理入口与下游 |
|---|---|
| `/help`、`帮助`、通过入站校验的非文本消息 | `help_reply.process_help()` → `RobotReplies.send_help()`（按当前准入能力动态展示用法） |
| `/authorize`、`/revoke` | `authorization.issue_next_authorization()`、`authorization.process_revocation()`（撤权联动清除 `personal_grants`、`mcp_grants`、待发密文与卡片上下文）。授权回调由 API 的 `oauth_callback()` 处理 |
| `/authorize-todo`、`待办授权` | `mcp_authorization.issue_next_mcp_authorization()` → `todo_mcp.send_todo_mcp_invitation()`。OAuth 2.1 PKCE 回调由 API 的 `mcp_oauth_callback.todo_mcp_oauth_router()` 处理（仅启用备选 `todoMcp` 时开放） |
| `/whoami` | `profile_check.process_profile_check()` → `gateway_delegated.invoke()` |
| 「查我的待办」 | `ChatPlanner.plan_tool()` → `gateway_todo.read_todo_list()`（DWS MCP 优先 / OAuth 2.1 MCP / OpenAPI 降级）→ `todo_read_reply.stage_todo_reply()`，详见 [Eureka DWS MCP 通道架构](dws-mcp-architecture.md) |
| 「帮我找某某群」 | `ChatPlanner.plan_tool()` → `gateway_groups.search_visible_groups()` → DWS IM MCP 与 `EntitySource` → `group_read_reply.stage_group_reply()` → 加密私聊 Outbox。按员工与 `dwsMcp.groupSearchEnabled` 准入 |
| `/find-doc 关键词` | Eureka 单聊显式搜索。入站进入 `model_query`，统一 Agent Loop 固定执行 `workplace.docs.search`，经 Tool Gateway 调用 DWS Doc MCP。自然语言与 `/ask` 在同一准入下由模型选用该工具 |
| `/propose-calendar`、`/propose-todo` | 直接创建对应待确认子任务，进入第 4 节通用确认分支 |
| 卡片回调（HTTP 确认卡 / Stream 表单卡） | `card_callback.card_callback_router()`（`POST /callbacks/dingtalk/card/{token}`）、`bot.FormCardCallbackHandler`（Stream `/v1.0/card/instances/callback`） |

命令识别及启用条件见 [inbound.py](../src/eureka/integrations/dingtalk/inbound.py#L59)。Worker 各任务入口见 [worker.py](../src/eureka/apps/worker.py#L90)。

文档搜索需要 `dwsMcp.enabled=true`、`dwsMcp.docSearchEnabled=true`、`model.askEnabled=true` 和有效的个人委托及组织 CLI 准入。DWS Secret 可通过 `EUREKA_DWS_MCP_DOC_URL` 覆盖仓库记录的官方 Doc 路由 `https://mcp-gw.dingtalk.com/server/doc`。旧版变量 `EUREKA_DWS_MCP_DOCUMENT_URL` 已退役。文档开关关闭时，显式命令给出功能未启用的提示。




## IM-03 · 对话式呈现及 AI 署名（2026-12-22）

消息呈现独立于 Agent Runtime 和业务确认：简单问候/感谢用自然短句和普通消息；用户询问能力或使用 /help 时给办公场景与权限筛选后的快捷操作；任务查询才使用进度及结果卡；消歧和真实写入继续复用原来的选人/确认卡和回查账本。

- 入站消息上的「收到」是文字表情回应，不是出站消息副标题。钉钉 [渠道 SDK 规范](https://github.com/DingTalk-Real-AI/dingtalk-channel-sdk-python/blob/main/SPEC.zh-CN.md) 指出文字回应只能附在人发送的消息上，机器人消息不支持。现有 [普通单聊发送接口](https://dingtalk.apifox.cn/api-140273128) 没有独立副标题参数，仅用 sampleText 保留紧凑一行署名。不可将发送回执 processQueryKey 冒充可加表情的消息 ID。
- [钉钉 Markdown 变量](https://s.apifox.cn/apidoc/docs-site/467052/doc-3596136) 支持主题色及辅助字号；StandardCard 在正文、操作区之后独立追加小号主题灰色「由 AI 代发」，AI 流式卡以同一辅助样式收尾；共享表单卡的 question_desc 保留文本署名，不向未经核实的模板注入变量或 HTML。统一常量及展示函数位于 presentation.py。PC、手机实际样式待发布后真机检查；不是原生气泡外副标题。
- 状态与来源分开：收到仅意味着任务持久化；将来如增设「处理中 / 等待补充 / 待确认 / 完成」，必须来自既有任务/业务账本及投递的事实，不将普通问候或发送受理当成业务已完成。本次不改变状态回执时序。

本地全量 `make test` 1159 passed / 51 skipped；之后补充帮助例子和群续接卡署名，定向 84 passed。无数据库迁移，未推送或部署。
