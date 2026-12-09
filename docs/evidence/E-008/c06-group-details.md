# E-007/E-008/C02 群详情、群成员读取与全群拉会（DWS MCP）脱敏验证记录

## 1. 测试范围与环境

- 探测环境：`kubernetes-admin@kubernetes` / 命名空间 `alpha-eureka-dev`（运行中 Worker 只读探测，未修改集群状态）
- 探测日期：`2026-12-09`
- 委托凭证：复用测试员工已生效的 E-004 个人委托令牌（前置校验组织 CLI 准入与本人身份）
- 脱敏说明：仅记录接口名、入参/响应结构、字段类型、成员角色枚举与布尔匹配结果；不记录真实群名、会话 ID、成员姓名、工号或 Token

## 2. 服务端只读接口探测结论

1. **`SERVER_IM_MESSAGES / get_conversation_info`**（入参 `{"openConversationId": "<cid>"}`）：
   - 返回 `HTTP 200`（`success=true`），核心结构 `result.conversationInfo` 包含：`openConversationId`、`corpId`、`corpName`、`title`、`memberCount`（int）、`ownerNick`、`singleChat`（bool）、`createAt`（19 字符时间串）。
   - 核验 `openConversationId == cid`、`corpId == principal.tenant`、`singleChat == false` 均为 `True`。
   - 非法会话 ID（`cidINVALID000000`）返回失败关闭（`unavailable`）。
2. **`SERVER_IM_MESSAGES / get_group_members`**（入参 `{"openconversation_id": "<cid>", "cursor": "0"}`）：
   - 返回 `HTTP 200`（`success=true`），结构 `result` 含 `hasMore`（bool）与 `list[]`。
   - 每条成员项含：`openDingtalkId`（str）、`memberDingtalkId`、`memberEmpName`（企业内实名）、`memberNick`、`memberGroupNick`、`memberRoleType`（实测 `1`=`群主`、`3`=`普通成员`）、`memberRoleDesc`。
   - 核验 `SERVER_CONTACT / get_current_user_profile` 返回的 `orgEmployeeModel.openDingTalkId` 可与群成员 `openDingtalkId` 精确匹配（`self_open_id_in_group_members=True`），用于精确排除发起人本人。
   - 非法会话 ID 返回失败关闭（`unavailable`）。
3. **`SERVER_CONTACT / get_user_id_by_open_dingtalk_id`**（入参 `{"open_dingtalk_id": "<openDingtalkId>"}`）：
   - 3 名群成员全部返回 `status=ok` 与 `{"success": true, "user_id": "<staffId>"}`（其中 1 人精确匹配当前发起人 `principal.actor`，2 人为同组织其他成员）；
   - 非法 `open_dingtalk_id` 返回失败关闭（`unavailable`）。

## 3. 安全边界与实现要点

- **零新增 OpenAPI 权限、零新增数据库迁移、单步 Planner 维持 12 个顶层工具**：
  - 复用 `dwsMcp.groupMessagesEnabled`（`EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED=1`）门控与 `group_read_v1` 加密 Outbox / AI 单卡原位回复；
  - 单步 Planner 中 `search_visible_groups` 增加可选 `include_details=true` 承接群详情与成员查询，`propose_my_calendar_event` 增加可选 `attendee_group_name` 承接按群名全群拉会；受控 Agent Loop 另注册 `read_group_detail`。
- **严格校验与失败关闭**：
  - `get_conversation_info` 严格校验 `openConversationId == expected_cid`、`corpId == principal.tenant`、`singleChat is False`；
  - 全群拉会若成员列表不完整（`partial`）、超过单次 `MAX_ATTENDEES`（10 人）上限、存在无法映射至本组织 `staffId` 的成员或 `get_user_info_by_user_ids` 出现跨组织 `corpId`，均**拒绝静默遗漏并零写入**，在私聊如实说明原因；
  - 群聊 `@Eureka` 发起全群拉会始终转私聊处理，不在群内读取个人数据或展示忙闲/确认卡；在私聊中绑定原群可信 `openConversationId`，依次完成成员解析、C12 忙闲查询与 C03 `StandardCard` 人工确认卡，经确认后走既有单次派发账本与独立 GET 回查。

## 4. 待完成项（保持 UNVERIFIED）

- 构建并经批准部署至 `alpha-eureka-dev`（需确认 `groupInteraction.enabled` 开关与测试群配置）后，完成真机群聊 `@Eureka` 全群拉会与单聊查群详情/成员验收；
- 真实双员工 A/B 非成员反例与跨组织/外部成员边界实测。
