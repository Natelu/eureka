# E-008 / C08 消息关键词定位检索（DWS IM Messages MCP）脱敏验证记录

## 1. 测试范围与环境

- 探测环境：`kubernetes-admin@kubernetes` / 命名空间 `alpha-eureka-dev`（运行中 Worker 只读探测）
- 探测日期：`2026-12-08`
- 委托凭证：复用测试员工 A 已有效的 E-004 个人委托令牌（前置核验组织 CLI 准入 `cliAuthEnabled=true` 与 `get_current_user_profile` 本人 `(corpId, staffId)` 一致）
- 脱敏说明：仅记录接口结构、字段类型、分页计数与布尔校验结论，不记录真实群名、会话 ID、成员姓名、工号或消息原文

## 2. 服务端只读接口探测结论（`search_messages_by_keyword`）

1. **工具契约**（`SERVER_IM_MESSAGES` `tools/list` 实测）：
   - 工具名：`search_messages_by_keyword`
   - 必填入参：`keyword`（string）、`startTime`（number，毫秒时间戳）、`endTime`（number，毫秒时间戳）、`limit`（number）、`cursor`（string，首页传 `""`）
   - 可选入参：`openConversationId`（string，省略时检索当前员工可见的全部会话；传入时限定到单一已解析会话）
2. **实测响应与边界**：
   - 全局命中查询（无 `openConversationId`，`limit=5, cursor=""`）：返回 `HTTP 200`（`success=true`），`result` 包含 `hasMore: bool`、`nextCursor: str`（256 字符不透明游标）与 `conversationMessagesList: list`。
   - 每条会话项结构：`openConversationId`（str）、`title`（str）、`singleChat`（bool）、`messages`（list）；每条消息项结构：`openMessageId`、`openConversationId`、`createTime`、`sender`、`senderOpenDingTalkId`、`sendType`、`content`。
   - 翻页验证：带入 `nextCursor` 查询第 2 页返回 `ok`，两页各 5 条、`overlap=0`。
   - 空命中验证（合成未出现关键词）：返回 `success=true, hasMore=false` 且省略 `conversationMessagesList` 字段。
   - 限定会话验证（传入有效 `openConversationId`）：返回 `ok`，全部命中行满足 `openConversationId` 精确匹配。
   - **重要边界实测（未来 `endTime` 陷阱）**：传入次日零点（未来时间戳）时，钉钉 `search_messages_by_keyword` 静默返回 `success=true, hasMore=false`（0 命中）；将 `endTime` 截断为 `min(end_day+1 00:00, now)` 后，同群同关键词立即精确命中全部目标消息（`1/1` 与 `6/6`）。
   - 非法会话验证（传入无效 `openConversationId`）：返回失败关闭（`unavailable`）。

## 3. 安全边界与实现要点

- **零新数据库迁移**：复用既有 `group_read_v1` Outbox 模板、`eureka_secrets.contact_read_replies` 密文表、`dwsMcp.groupMessagesEnabled` 门控与 `/revoke` 联动清理。
- **高内聚模型工具 + 收起裸历史工具**：模型侧仅暴露 `search_group_messages`（`workplace.messages.search`），支持按 `keyword`（必填）+ 可选 `group_name` / `sender_name` / `start_date` / `end_date`（默认近 14 天、最长 30 天）精准定位消息；C07 `DwsGroupMessagesMcpSource` 与 `read_group_messages` 保留为内部地基（供后续 E-009 群聊总结与 Agent Loop 读取上下文使用），不再裸露为模型工具。
- **群消歧与防泄漏**：指定 `group_name` 时先经 C06 `resolve_entities` 解析本组织可见内部群，未命中或重名直接澄清且对消息接口发起 `0` 次调用；限定会话检索时每条返回消息严格核验 `openConversationId == resolved_group_id`（越界行整次失败关闭为 `unavailable` 并丢弃结果）；每页前后与返回前复核凭证未撤权。
- **单卡 AI 原位回复与降级**：启用 `EUREKA_AI_CARD_ENABLED=1` 时原地覆写同一张 AI 卡片（「✓ 已定位相关消息 · Xs」+ 命中列表，全局搜索每条标明 `[群名]` 或 `[单聊·标题]`，零重复 Outbox）；失败或关闭时降级加密 `group_read_v1` Outbox。

## 4. 本地验证

- 单元测试：`.venv\Scripts\pytest.exe --ignore-glob="*_postgres.py" --ignore=tests/test_health.py -q` → `252 passed, 15 skipped`（含 [tests/test_dws_messages.py](../../../tests/test_dws_messages.py) C08 分页/去重/发件人过滤/空页/跨群泄漏/中途撤权/格式化与隐藏裸 `read_group_messages` 断言）。
- 临时 PostgreSQL 16 集成测试：[tests/test_dws_messages_postgres.py](../../../tests/test_dws_messages_postgres.py) → `2 passed`（覆盖 C07 内部链路 + C08 全局/指定群+发件人检索、AI 单卡原位覆写、A/B 非成员零消息调用隔离、重名群消歧与 `/revoke` 撤权清理）。
- 真实模型（`deepseek-flash`）路由实测：`6/6` 准确路由（全局关键词+上周日期、指定群+关键词、指定群+发件人+昨天+关键词、模糊搜聊天记录、纯找群、查今日日程）。

## 5. 待完成项（保持 UNVERIFIED）

- 远端测试集群 `alpha-eureka-dev` 发布后的真机钉钉单聊验收；
- 真实双员工 A/B 非成员跨群隔离实测。

群组查找、群历史及关键词搜索在解析个人凭证时核对任务绑定的委托引用。若员工撤权后重新授权，旧任务在 OAuth 刷新前被拒绝。原委托仍有效时可以在同一引用下刷新。临时 PostgreSQL 与合成 HTTP 验证了引用不匹配时无出站请求，并验证同一引用下仍可刷新和撤权。

## 2026-12-14 · E-008 / C08 / C16 单聊与群聊的检索边界

在全局关键词搜索和个人提及搜索中，DWS 可能只召回员工此前发给机器人的问句。此时没有机器人发件人或群内 @ 标记，旧的逐条过滤无法识别这条消息。

- `gateway_messages.py` 从任务租约传递当前私聊的会话 ID。`dws_messages.py` 汇总各页命中，排除当前机器人私聊，以及明确为单聊且出现本机器人发件人或完整标题匹配 Eureka、EurekaLocal 的会话。会话名忽略大小写和首尾空格。名称兜底会影响恰好同名的单聊，不能用它推断身份或授予权限。
- 同一群内逐条剔除结构化或文本 @ 触发和机器人回复。保留正常讨论、同名群和其他机器人的通知。在普通同事私聊中提到 @Eureka 不会导致整个会话被排除。显式引用路径不变。
- `agent_message_search.py` 对旧检查点重新过滤。完整结果被全部排除时返回无匹配，部分结果保持部分状态。

使用合成消息与临时 PostgreSQL 验证。未调用真实钉钉接口，未部署。

| 本地命令 | 结果 |
|---|---|
| `python -m pytest -q --tb=short tests/test_dws_messages.py` | 34 项通过。覆盖仅问句、跨页、名称兜底、同名群、旧检查点和普通私聊。 |
| `python -m pytest -q -ra --tb=short --basetemp=<独立临时目录> tests/test_dws_messages_postgres.py tests/test_group_details_postgres.py tests/test_group_interaction_postgres.py` | 116 项通过。验证全局搜索的卡片输出、群内问答过滤、成员权限、撤权和恢复。测试客户端有一条 Starlette 依赖弃用警告。 |
