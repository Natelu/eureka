# Eureka DWS MCP 通道架构

本文档记录 Eureka 接入钉钉外部 MCP 网关的当前实现与扩展约定，作为 [Eureka 消息处理架构](message-processing-architecture.md) 第 2 节 Tool Gateway 执行阶段的专题补充。

当前已落地的业务能力包括**只读个人+本组织待办查询（C14）**、**只读本组织通讯录找人（C05）**、**只读本组织可见内部群搜索（C06）**、**只读历史群消息读取（C07，`list_conversation_message_v2`）**与**会议参会人忙闲查询（C12，`query_busy_status`）**；通道设计面向后续跨业务域复用（如消息关键词检索、知识库等，各域须独立完成实测与准入）。

## 1. 通道定位与三级路由

Eureka **不在服务端启动本地 DWS CLI 子进程**，也不维护每员工本地 Profile 目录，而是由 `eureka-worker` 内的无状态 HTTP 客户端直接向钉钉官方 MCP 网关发送受控 JSON-RPC 2.0 `tools/call` 请求。

以待办列表查询为例，`gateway_todo.read_todo_list()` 按以下优先级路由：

| 优先级 | 通道 | 凭证来源与授权体验 | 覆盖范围与特点 | 开关与实现 |
|---|---|---|---|---|
| 1（主力） | **直调 DWS MCP（方案 A）** | 直接复用 E-004 浏览器 `/authorize` 委托凭证及 `refresh_token`，**无需二次授权** | 覆盖客户端手建个人待办 + 本组织待办（`personal_org_delegated`）；无会话握手，每次先核组织准入与本人身份 | `dwsMcp.enabled`（仅注入 Worker）· [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py#L81) |
| 2（备选） | **官方 OAuth 2.1 待办 MCP** | 独立 OAuth 2.1 + PKCE 授权（私聊 `/authorize-todo` + 独立回调 `/callbacks/mcp-todo/oauth`） | 覆盖个人 + 本组织待办（`personal_org`）；需先发 `initialize` 建立 `Mcp-Session-Id`，每个 MCP 服务需单独授权 | `todoMcp.enabled`（默认关闭）· [todo_mcp.py](../src/eureka/integrations/dingtalk/todo_mcp.py#L40) |
| 3（兜底） | **钉钉企业待办 OpenAPI** | 复用 E-004 委托凭证 | 仅覆盖企业集成待办（`org_only`），**不含客户端手建个人待办** | `todoPilot.enabled` · [todo.py](../src/eureka/integrations/dingtalk/todo.py#L65) |

## 2. 凭证复用、自动续期与隔离边界

- **单次授权复用**：员工通过私聊 `/authorize` 完成钉钉浏览器 OAuth 后，API 将 `accessToken` 与 `refreshToken` 分别以独立 AES-GCM 用途域（`delegated-token` / `delegated-refresh-token`）绑定 `(tenant_id, installation_id, actor_ref, credential_ref)` 加密写入 `personal_grants` 与 `eureka_secrets.delegated_tokens`（迁移 `0032`）。 [vault.py](../src/eureka/identity/vault.py#L174)
- **临期自动续期与防复活**：工具执行前由 `gateway_delegated.resolve_active_delegated_token()` 检查有效期；距过期 ≤ 5 分钟且存有 `refresh_token` 时，调用 `oauth.refresh_user_token()` 换新并复核 `resolve_employee_union_id()`，随后在安装行锁内通过 `authorization.refresh_personal_grant()` 原子更新——若期间凭证已被 `/revoke` 或替换，直接拒绝持久化，避免竞态复活。 [gateway_delegated.py](../src/eureka/tools/gateway_delegated.py#L48) · [oauth.py](../src/eureka/integrations/dingtalk/oauth.py#L104) · [authorization.py](../src/eureka/identity/authorization.py#L198)
- **进程与出站隔离**：`dwsMcp` 配置与 OAuth 解密密钥仅注入 Worker（API 仅在 OAuth 回调写库），**Bot 进程不接触个人凭证与 DWS MCP 配置**。`DwsMcpClient` 强校验端点必须为 `https://*.dingtalk.com`、禁用 HTTP 重定向，并将单次响应严格限制在 512KB 以内（兼容 `application/json` 与 `text/event-stream`）。
- **撤权联动**：员工私聊 `/revoke` 时，`_revoke_locked()` 在同一安装锁内原子清除 `personal_grants`、`delegated_tokens`、`mcp_grants`、`mcp_oauth_states` 及短期加密缓存（含 `todo_read_replies`）。 [authorization.py](../src/eureka/identity/authorization.py#L256)

## 3. 调用链时序图（以待办只读查询为例）

承接 [Eureka 消息处理架构](message-processing-architecture.md) 第 2 节，当模型选中 `list_my_todos`（`workplace.todo.list_tasks`，携带状态过滤 `undone`/`done`/`all`）后进入以下执行链：

```mermaid
sequenceDiagram
    participant P as PostgreSQL
    participant W as Worker / profile_check
    participant G as Tool Gateway / gateway_todo
    participant M as 钉钉 DWS MCP / OAuth 2.1 MCP / OpenAPI
    participant O as Worker / delivery + RobotReplies

    W->>G: gateway_todo.read_todo_list(is_done, todo_mcp, dws_mcp)
    alt 1. DWS MCP（默认主力，dws_mcp.allows(principal)）
        G->>P: gateway_delegated.resolve_active_delegated_token() 复用 E-004 委托并按需续期
        G->>M: DwsMcpClient.check_cli_admission() GET /cli/cliAuthEnabled
        M-->>G: cliAuthEnabled=true
        G->>M: DwsMcpClient.verify_self_identity() 调通讯录 MCP get_current_user_profile
        M-->>G: 校验唯一匹配的 (corpId, staffId)
        G->>M: DwsTodoMcpSource.list_personal_todos() 分页调 get_user_todos_in_current_org
        Note over G,P: 每页请求前后复核 credential_is_current()，响应限 512KB
        M-->>G: todoCards / hasMore (coverage=personal_org_delegated)
    else 2. 官方 OAuth 2.1 待办 MCP（备选，需 /authorize-todo）
        G->>P: read_active_mcp_grant() 读取并按需续期 mcp_grants
        G->>M: TodoMcpSource.list_personal_todos() initialize + get_user_todos_in_current_org
        M-->>G: todoCards / hasMore (coverage=personal_org)
    else 3. OpenAPI 企业待办（降级兜底）
        G->>M: OwnTodoSource.list_org_tasks() 查询企业集成待办
        M-->>G: todoCards (coverage=org_only，不含客户端手建个人待办)
    end
    G-->>W: TodoListResult(status, items, coverage)
    W->>P: todo_read_reply.stage_todo_reply() 加密暂存 eureka_secrets.todo_read_replies 并写 Outbox
    O->>P: delivery.deliver_one() -> todo_read_reply.take_todo_reply() 复核凭证并消费密文
    O->>M: RobotReplies.send_todo_read_result() 发送私聊文本并记录回执
```

- **直调协议细节**：原始 E-004 `access_token` 无需二次换票或签名，查询准入时经 `x-user-access-token` 请求头发送，调用 MCP 网关（`https://mcp-gw.dingtalk.com/server/<server_id>`）时经 `Authorization: Bearer <token>` 与 `x-user-access-token` 请求头透传。 [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py#L226)
- **两道前置核验**：`check_cli_admission()` 用于把“企业/员工未开组织 CLI 准入”准确归类为 `denied`；`verify_self_identity()` 是服务端零信任护栏，在拉取业务数据前核实该 Token 在 MCP 网关侧严格解析为当前 `(corpId, staffId)`，阻断跨租户或串号调用。 [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py#L232) · [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py#L346) · [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py#L379)
- **结果不回传模型**：`todo_read_reply.stage_todo_reply()` 在服务端确定性格式化最多 15 条待办（状态、北京时间截止时间与优先级），加密暂存后经 Outbox 投递；拒绝时按 `coverage` 分别引导 `/authorize` 或 `/authorize-todo`。 [gateway_todo.py](../src/eureka/tools/gateway_todo.py#L23) · [todo_tools.py](../src/eureka/tools/todo_tools.py#L25) · [todo_read_reply.py](../src/eureka/tasks/todo_read_reply.py#L17) · [reply.py](../src/eureka/integrations/dingtalk/reply.py#L135)

## 4. 扩展新 MCP 业务域的准入约定

1. **静态白名单注册**：新增 MCP 服务端点通过 `DwsMcpSettings.extra_servers` 或显式配置静态登记并经过 `https://*.dingtalk.com` 校验，禁止由模型动态注册服务器、传入任意 URL 或自动暴露未审核工具。 [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py#L81)
2. **强制复用身份与撤权检查**：所有新接入的 DWS MCP 只读适配器必须复用 `resolve_active_delegated_token()`、`check_cli_admission()`、`verify_self_identity()` 以及分页前后的 `grant_is_current()` 复查。
3. **写操作不跳过确认与回查**：若未来通过 MCP 承载任何写操作或需要二次选择的动作，仍必须统一接入 [Eureka 消息处理架构](message-processing-architecture.md) 第 4 节的通用互动卡片确认 / 二次选择框架、单次派发账本与独立结果回查。
