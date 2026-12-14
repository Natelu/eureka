# E-007 人员及群组检索准入

| 候选 | 从官方资料已核对 | 独立测试安装还需验证 |
|---|---|---|
| SearchUser | SDK 使用 POST /v1.0/contact/users/search，支持 queryWord、offset 和 size。响应为用户 ID、hasMore、totalCount | 凭证类型、实际 scope、A/B 可见范围。展示姓名、部门之前独立校验通讯录详情权限 |
| SearchInnerGroups | SDK 使用 POST /v1.0/im/innerGroups/search，支持 searchKey、maxResults、userId。响应 model 为 groupInfos | userId 的作用、是否执行员工 ACL、分页或截断及机器人未入群的范围 |
| 企业内部群查询 | 专属钉钉应用权限，按企业范围检索 | 用于独立应用能力核对。企业可查范围不足以证明员工本人可见 |

SDK 中存在方法不足以证明支持委托身份。当前合成实现由适配器显式报告覆盖，并调用当前员工可见性验证。候选目录 C05 和 C06 未开放给模型。带日期条件时适配器仍需证明实际应用过滤范围。

[人名检索 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/contact_1_0/Dingtalk.php) · [群组检索 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/im_1_0/Dingtalk.php) · [企业内部群查询](https://s.apifox.cn/apidoc/docs-site/467052/api-9093413)

## 2026-12-07 C05 通讯录找人实测（`alpha-eureka-dev` Worker 只读脱敏探测）

- 复核 `alpha-eureka-dev` 已授权试点员工的 E-004 委托凭证（同时实测 `resolve_active_delegated_token` 临期自动续期通过）。
- **OpenAPI `POST /v1.0/contact/users/search`**：使用个人委托 `userAccessToken` 实测返回 `HTTP 403`，错误码 `Forbidden.AccessDenied.AccessTokenPermissionDenied`，确认该路径不支持当前自建应用的个人委托检索。
- **DWS 通讯录 MCP（`DEFAULT_CONTACT_MCP_URL`）**：
  - `GET /cli/cliAuthEnabled` 返回 `allowed`；`tools/list` 返回 HTTP 200（共 54 个工具），包含只读组织搜人工具 `search_user_by_key_word`（入参 `{"keyWord": "..."}`）与受组织可见性规则限制的批量详情工具 `get_user_info_by_user_ids`（入参 `{"user_id_list": [...]}`）。
  - 实测 `search_user_by_key_word` 返回结构为 `{"userId": [...]}`（无匹配时返回 `{"userId": []}`，无翻页元字段）；对本人姓名检索命中 1 条且与当前员工绑定一致。
  - 实测 `get_user_info_by_user_ids` 返回 `{"result": [{"isAdmin": bool, "orgEmployeeModel": {"orgUserId": ..., "orgUserName": ..., "depts": [{"deptName": ...}], "orgTitle": ...}}], "success": true}`（不含 `corpId`，因此调用前须继续通过 `get_current_user_profile` 核验当前组织与员工身份）；对不存在或无权访问的 ID 返回空字段占位 `orgEmployeeModel`（无 `orgUserId`/`orgUserName`），解析器将其按不可见过滤。
- **未验证项**：真机双员工（A 可见而 B 不可见）跨账号通讯录可见性隔离、同名不同部门真机验收、以及远端构建部署与单聊端到端验收仍待执行；C05 保持 `UNVERIFIED`。



## R3 工号精确匹配候选

钉钉官方工作空间 CLI 指引给出按工号搜索人员再查通讯录详情的能力路径。Eureka 暂复用已准入的姓名检索和详情读取，只在详情确实给出同组织员工的字符串 `jobNumber` 时做本地精确比对。候选行为以合成响应验证，现有真实 E-007 记录尚未证明当前员工委托能获取该字段。需用获准同名样本核对字段存在性和过滤结果，记录状态、数量和布尔比较，省略姓名、工号与部门原文。[钉钉 Workspace 官方指引](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/skills/multi/dingtalk-shared/references/intent-guide.md)
