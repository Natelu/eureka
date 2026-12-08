# E-008 / C07 历史群消息读取（DWS IM Messages MCP）脱敏验证记录

## 1. 测试范围与环境

- 探测环境：`kubernetes-admin@kubernetes` / 命名空间 `alpha-eureka-dev`（现有运行中 Worker，只读探测，未改动集群状态）
- 探测日期：`2026-12-08`
- 委托凭证：复用测试员工 A 已有效的 E-004 个人委托令牌（含 CLI 组织准入 `cliAuthEnabled=true` 与 `get_current_user_profile` 本人 `(corpId, staffId)` 核验）
- 探测对象：已获准内部测试群（单员工视角）；未记录真实群名、会话 ID、成员姓名、工号或消息原文

## 2. 服务端只读接口探测结论

1. **端点区分**：
   - DWS IM 群搜索服务（C06 `SERVER_IM`）：`search_groups`
   - DWS IM 消息服务（C07 `SERVER_IM_MESSAGES`）：独立 MCP 服务，暴露 `list_conversation_message_v2`、`search_messages_by_keyword`、`search_at_me_message`、`unread_message_conversation_list`、`get_conversation_info`、`get_group_members` 等工具。
2. **`list_conversation_message_v2` 契约实测**：
   - 入参：`openconversation_id`、`time`（`Asia/Shanghai` `YYYY-MM-DD HH:MM:SS`）、`limit`、`forward`（`false` 向更早翻页、`true` 向更新翻页）、`mark_as_read`（**固定传 `false`**，不修改已读状态）。
   - 响应结构（`HTTP 200`, `isError=false`, `success=true`）：返回 `result.hasMore`（bool）、`result.nextCursor`（毫秒时间戳）与 `result.messages[]`（含 `openMessageId`、`openConversationId`、`createTime`、`sender`、`sendType`、`content`）。
   - 分页验证（`limit=2, forward=false`）：第 1 页返回 `hasMore=true` 与 `nextCursor`；将 `nextCursor` 转为北京时间字符串作为第 2 页 `time` 续查，返回 `success=true`，两页消息 `overlap=0` 且严格按时间倒序递进。
   - 正向/边界验证：`forward=true` 返回 `success=true, hasMore=false`；非法会话标识返回 `success=false, errorCode=OPEN_CID_INVALID`。

## 3. 安全边界与实现要点

- **零新数据库迁移**：复用 `0035_group_read_reply` 引入的 `group_read_v1` Outbox 模板、`eureka_secrets.contact_read_replies` 密文表及 `/revoke` 联动清理。
- **两步严控（先找群消歧，再读消息）**：
  - 通过 C06 `DwsGroupMcpSource` 在当前请求者可见的本组织内部群内解析目标群；多候选（`clarify`）或不完整（`partial`）时**严禁猜测**，直接返回候选群列表请用户明确完整群名，且对消息端点发起 `0` 次请求。
  - 拉取历史消息时严格校验单页每条记录的 `openConversationId == resolved_group_id`（跨会话行整页失败关闭为 `unavailable`），按请求时间窗（最多 14 天、每页 20 条、最多 3 页）截取，遇到游标停滞或空页声称 `hasMore=true` 时诚实返回 `partial`。
- **单卡 AI 原位回复与降级**：启用 `EUREKA_AI_CARD_ENABLED=1` 时，先流式展示「读取群历史消息…」，读完复核凭证未撤权后在同一张官方 AI 卡片原地覆写「✓ 已读取群历史消息 · Xs」与按时间升序排列的最多 15 条消息（零重复 Outbox）；AI 卡片关闭或失败时自动降级至加密 `group_read_v1` Outbox（投递前复核 `group_messages_actors` 与凭证有效性）。
- **独立门控**：新增 `dwsMcp.groupMessagesEnabled`（默认 `false`），对应环境变量 `EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED=1`，仅注入 Worker，不注入 Bot 与 API。

## 4. 本地测试与复测命令

- 全量单元测试（Windows 排除 POSIX `pass_fds` 的 `test_health.py`）：
  - `.venv\Scripts\python.exe -m pytest --ignore-glob="*_postgres.py" --ignore=tests/test_health.py -q` → `247 passed, 15 skipped`（含 [tests/test_dws_messages.py](../../../tests/test_dws_messages.py) 5 项及 [tests/test_dws_mcp.py](../../../tests/test_dws_mcp.py)、[tests/test_robot_replies.py](../../../tests/test_robot_replies.py) 更新）
- 临时 PostgreSQL 16 端到端集成测试：
  - `tests/test_dws_messages_postgres.py` + `tests/test_dws_contacts_postgres.py` → `4 passed`（覆盖单卡 AI 原位替换、零重复 Outbox、Outbox 降级与未开通拦截、重名群消歧零消息调用、A/B 非成员隔离、`/revoke` 撤权清理阻断）
- Helm 校验：
  - `helm lint deploy/helm/eureka` → `0 failed`；`helm template` 确认 `EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED=1` 仅渲染到 Worker Deployment。
- 可重复脱敏只读探测脚本：[scripts/probe-group-messages.py](../../../scripts/probe-group-messages.py)（输出仅含状态、天数、条数与完整标记，不打印群名、会话 ID 或消息原文）。

## 5. 待完成项（保持 UNVERIFIED）

- 远端构建镜像并在测试集群启用 `dwsMcp.groupMessagesEnabled=true` 后完成真机单聊自然语言验收；
- 真实双员工 A/B 非成员反例验证，以及机器人入群前后历史范围核验。
