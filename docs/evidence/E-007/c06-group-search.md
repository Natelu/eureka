# C06 钉钉群搜索验证记录

2026-12-07，alpha 测试 Worker。只读使用单员工已生效的 E-004 个人委托，未刷新凭证或部署应用。测试请求使用负责人指定的测试群与合成空关键词。身份、群名、会话 ID 和凭证均未写入本记录。

| 验证项 | 脱敏结果 |
| --- | --- |
| DWS CLI 准入与本人身份复核 | `allowed`、`verified` |
| `im` MCP `tools/list` | HTTP 200，存在 `search_groups`，确认 `keyword`、`limit`、`cursor`、`groupType` 的请求形状 |
| 内部群命中 | `groupType=INTERNAL`，目标精确命中 1 条。目标行含 `openConversationId`、`title`、`corpId`、`memberCount`，组织字段与当前租户匹配 |
| 空查询 | 合成关键词查询成功，`groups=[]`，`hasMore=false` |

公开契约参考 [钉钉官方 DWS CLI 群搜索实现](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/37fd94b618b1a18e0a703e00095e1f26a499ae5f/internal/shortcut/chat/chat_group.go)。

本地 55 项定向测试通过，含真实临时 PostgreSQL 下的迁移升级和降级。DWS 与模型 HTTP 在本地测试中使用合成响应。覆盖了唯一结果、同名结果、完整空结果、分页截断、跨组织、跨员工和撤权后阻止投递。

```powershell
$runRoot = Join-Path ([IO.Path]::GetTempPath()) ('eureka-c06-test-' + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\python.exe -m pytest -q --basetemp $runRoot tests/test_dws_groups.py tests/test_dws_contacts.py tests/test_dws_contacts_postgres.py tests/test_robot_replies.py tests/test_dws_mcp.py tests/test_workplace_entities.py
```

Helm 3.19 本地 lint 通过。使用合成的镜像摘要、Secret 引用和 Bot/Worker 均启用的配置渲染模板。默认配置没有 `EUREKA_DWS_MCP_GROUP_SEARCH_ENABLED`。设置 `dwsMcp.groupSearchEnabled=true` 后只有 Worker 获得该变量。

Windows 全量回归 376 项通过、17 项跳过，另有 4 项旧用例报错。`test_health.py` 的 3 项探针用例使用 Windows 不支持的 `pass_fds`。备份恢复测试夹具按无扩展名查找 `pg_dump` 失败。这四项在 C06 前的 `3c371ab` 快照复现。

完成试点部署后，在具备 `OAuth` 和 C06 配置的测试运行时运行 [只读探针](../../scripts/probe-group-search.py)，传入已获准的群名和 `--expect resolved`。使用合成空关键词时传入 `--expect no_match`。配置多个试点账号时用 `--actor` 指定各自的员工 ID。探针只输出状态和候选数。

真人验收从钉钉机器人单聊发出自然语言，核对 `workplace.groups.search`、本人委托、目标组织与私聊回显。真实 A/B 使用同一合成群名验证两者都可见，以及仅 A 入群时 B 的结果。另需验证机器人不在群里时员工仍能找到群，以及撤销授权后的拒绝。C06 保持 `UNVERIFIED`。
