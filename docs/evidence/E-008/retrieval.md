# E-008 消息与文档检索验证

本地使用合成服务验证同一会话或知识库内分页、半开时间窗、当前授权、逐条可见性、去重和来源定位 ID。通过 `uv run --locked --group runtime-poc --group integration pytest -q` 执行，完整套件 113 项通过。Adapter 协议仅供后续准入集成，本次未发起任何真实办公检索。

| 能力 | 官方候选与已知契约 | 实测所需证据 |
| --- | --- | --- |
| C07 群历史、C08 关键词检索 | 官方 DWS 文档列出历史和消息关键词命令。群机器人事件只能作本次收到事件的证据。 | 分别证明个人身份、同一资源的 A/B 权限、机器人进群前后的历史边界，及时间窗和分页。 |
| C09 知识库文档检索 | 官方 SDK `SearchWorkspaceDocs` 使用 `GET /v1.0/doc/docs`。请求模型含 `keyword`、`maxResults`、`nextToken`、`operatorId`、`workspaceId`，响应模型含 `docs`、`hasMore`、`nextToken`。另有搜索知识库空间的官方 API。 | 核对可用的凭证类型、权限名称、`operatorId` 绑定、空间与文档可见性、空页与最后一页。接口请求模型未列出时间过滤字段。如需时间窗口，要先核实可用时间字段的语义和数据覆盖。 |

官方来源包括 [DWS 消息能力](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/skills/mono/references/products/chat.md)、[文档方法](https://github.com/alibabacloud-sdk-php/dingtalk/blob/d21da5f47d4ab50db50361e147c003cdfb3ffd66/src/doc_1_0/Dingtalk.php)、[文档请求模型](https://github.com/alibabacloud-sdk-php/dingtalk/blob/d21da5f47d4ab50db50361e147c003cdfb3ffd66/src/doc_1_0/Models/SearchWorkspaceDocsRequest.php)、[文档响应模型](https://github.com/alibabacloud-sdk-php/dingtalk/blob/d21da5f47d4ab50db50361e147c003cdfb3ffd66/src/doc_1_0/Models/SearchWorkspaceDocsResponseBody.php)及[知识库搜索](https://dingtalk.apifox.cn/api-141840537)。

结果只返回已验证可见的条目。授权被撤销或存在跨空间响应时，本次已收集的条目也全部丢弃。分页预算耗尽、游标重复、时间缺失及未知 ACL 均不能支持完整的无匹配结论。当前仅保留受信来源定位 ID，客户端可点击链接按通道实测后实现。真实联调继续使用 [E-001 A/B 用例](../E-001/README.md)。

提交 `77f0bda` 在批准的测试集群 `eureka-dev` 通过独立 Job `eureka-v2-db-smoke-b5b2b4a142c9`。`kubectl wait --for=condition=complete` 成功，`check` 日志确认合成分页中断和撤权复查通过。此 Job 使用临时 PostgreSQL 和合成 Adapter，未连接真实钉钉接口。

DWS 本机单账号已复现测试群历史、群关键词检索和个人知识库文档检索见 [脱敏记录](../E-001/dws-single-user-2026-11-28.md)。V2 适配器开启仍取决于 V2 安装的凭证和资源授权实测。
