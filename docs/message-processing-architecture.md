# Eureka 消息处理架构

以当前仓库实现为准。主线使用「我今天有什么日程？」说明收件、工具执行和回复投递，再说明创建日程与待办的确认流程。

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

- `InboxHandler.process()` 是 Stream SDK 调用的异步入口。群消息要求 @机器人，私聊受可选成员名单限制。Bot 主动忽略的事件也返回 `STATUS_OK`。正常入队时，这个回执表示收件事务已提交。 [bot.py](../src/eureka/apps/bot.py#L34) · [inbound.py](../src/eureka/integrations/dingtalk/inbound.py#L27)
- `inbox.receive()` 用租户、安装和消息 ID 去重。入站元数据一致时复用已有任务，发送人、会话或命令等元数据冲突时拒绝。模型问题正文存入独立的 `eureka_secrets.model_questions`。 [inbox.py](../src/eureka/tasks/inbox.py#L50)

## 2. 领任务、选工具与执行查询

```mermaid
sequenceDiagram
    participant P as PostgreSQL
    participant W as Worker / profile_check
    participant A as ChatPlanner
    participant L as 大模型
    participant G as Tool Gateway / 日历适配器
    participant D as 钉钉 OpenAPI

    W->>P: leases.claim(command=model_query, seconds=120)
    P-->>W: LeasedJob，任务进入 RUNNING
    W->>W: profile_check._read() 检查授权并读取问题
    W->>A: ChatPlanner.plan_tool(question, 试点开关)
    A->>L: POST /chat/completions，传入问题、北京时间和工具 Schema
    L-->>A: 模型响应
    A->>A: planner.parse_tool_proposal() 校验工具名、调用数量和参数
    A-->>W: ToolProposal 或 None
    opt 选中日历查询工具
        W->>G: gateway.read_calendar_range(start_date, end_date)
        G->>G: gateway.read_calendar_pilot() 校验试点身份
        G->>D: calendar_binding.resolve_own_calendar() 定位本人主日历
        D-->>G: 主日历信息
        G->>D: OwnCalendarSource.list_events() 分页查询
        D-->>G: 日程数据
        G-->>W: CalendarResult(status, events)
    end
```

- `profile_check.process_model_query()` 经 `_process()` 领任务。进入 `_read()` 后，`CredentialCipher.active_credential()` 核对本人授权，`CredentialCipher.take_question()` 读取问题。工具是否提供给模型由服务端试点配置决定。 [worker.py](../src/eureka/apps/worker.py#L28) · [profile_check.py](../src/eureka/tasks/profile_check.py#L158) · [leases.py](../src/eureka/tasks/leases.py#L36)
- `ChatPlanner.plan_tool()` 调用模型，每次处理尝试接受最多一条工具调用。模型没选工具时生成帮助回复，模型不可用或提议非法时生成暂不可用回复。 [planner.py](../src/eureka/agent/planner.py#L66) · [profile_check.py](../src/eureka/tasks/profile_check.py#L144)
- Gateway 从原私聊任务中确定请求人，使用本人的委托凭证，将北京时间日期范围转成 UTC 查询区间。`OwnCalendarSource.list_events()` 分页时复核授权，返回 `ok`、`no_match`、`partial`、`denied` 或 `unavailable`。 [gateway.py](../src/eureka/tools/gateway.py#L57) · [calendar_binding.py](../src/eureka/integrations/dingtalk/calendar_binding.py#L34) · [calendar.py](../src/eureka/integrations/dingtalk/calendar.py#L43)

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

`stage_calendar_reply()` 用 Python 格式化 `CalendarResult`，按北京时间最多展示 10 条，空列表生成无日程提示，部分结果附说明。模型调用结束于选工具阶段。 [profile_check.py](../src/eureka/tasks/profile_check.py#L123) · [calendar_read_reply.py](../src/eureka/tasks/calendar_read_reply.py#L29)

`tasks.SUCCEEDED` 表示业务结果已处理并入队。`reply_outbox.ACCEPTED` 表示发送接口返回回执，`DELIVERED` 表示回查到已读证据。回查最多三次，发送结果不确定时记为 `UNKNOWN`，避免重复发送。 [leases.py](../src/eureka/tasks/leases.py#L89) · [delivery.py](../src/eureka/tasks/delivery.py#L20) · [reply.py](../src/eureka/integrations/dingtalk/reply.py#L103)

## 4. 写入确认分支

```mermaid
sequenceDiagram
    participant U as 钉钉用户
    participant B as Bot / 入站
    participant W as Worker / 写入
    participant P as PostgreSQL
    participant D as 钉钉 OpenAPI

    W->>P: profile_check._handoff_write_proposal() 创建 calendar_write 子任务
    W->>W: gateway.run_calendar_pilot() 调用 calendar_jobs.process_calendar_write()
    W->>P: calendar_confirmation.prepare_calendar_confirmation()<br/>write_operations.offer_write() 将任务置为 WAITING_CONFIRMATION
    W-->>U: Outbox 投递确认草稿
    U->>B: 原私聊发送 /confirm-calendar
    B->>B: InboxHandler.process() → inbound.accept_callback()
    B->>P: calendar_confirmation.accept_calendar_confirmation()<br/>private_confirmation.accept_confirmation() → write_operations.confirm_write()
    P-->>B: 确认通过，原写入任务回到 QUEUED
    W->>P: 重新领取任务，读取已确认计划
    W->>W: calendar_write.submit_calendar_write()
    W->>P: write_operations.reserve_write() 复核授权并登记 DISPATCHED
    W->>D: 提交创建日程
    W->>D: calendar_write.verify_calendar_write() 回查结果
    W->>P: 记录核验结果并写入对应回复
    W-->>U: Outbox 投递执行结果
```

确认绑定原用户、原私聊、操作 ID、确认码和计划哈希，并检查有效期与个人授权。原 `model_query` 成功表示已交接草稿，实际写入由子任务执行并回查。待办写入对应 `todo_jobs.process_todo_write()`、`todo.submit_personal_todo()` 和 `todo.verify_personal_todo()`。 [profile_check.py](../src/eureka/tasks/profile_check.py#L53) · [private_confirmation.py](../src/eureka/tasks/private_confirmation.py#L44) · [calendar_jobs.py](../src/eureka/tasks/calendar_jobs.py#L61) · [todo_jobs.py](../src/eureka/tasks/todo_jobs.py#L54)

## 5. 其他入站路由

| 消息 | 处理入口与下游 |
|---|---|
| `/help`、`帮助`、通过入站校验的非文本消息 | `help_reply.process_help()` → `RobotReplies.send_help()` |
| `/authorize`、`/revoke` | `authorization.issue_next_authorization()`、`authorization.process_revocation()`。授权链接回调由 API 的 `oauth_callback()` 处理 |
| `/whoami` | `profile_check.process_profile_check()` → `gateway.invoke()` |
| 「查我的待办」 | `ChatPlanner.plan_tool()` → `gateway.read_todo_list()` → `OwnTodoSource.list_org_tasks()` → `todo_read_reply.stage_todo_reply()` |
| `/find-doc 关键词` | `document_jobs.process_document_search()` → `gateway.search_document_pilot()` |
| `/propose-calendar`、`/propose-todo` | 直接创建对应写入草稿任务，进入确认分支 |

命令识别及启用条件见 [inbound.py](../src/eureka/integrations/dingtalk/inbound.py#L59)。Worker 各任务入口见 [worker.py](../src/eureka/apps/worker.py#L65)。
