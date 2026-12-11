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

## 文档 OpenAPI 候选适配器

钉钉 SDK 将节点 ID 和原始标题放在 `docs[].nodeBO.nodeId`、`docs[].nodeBO.originName`，知识库 ID 放在 `docs[].workspaceBO.workspaceId`。适配器从响应中的实际归属生成证据，归属不符由检索层拒绝本次结果。`operatorId` 由可信调用方提供。每页发出前和返回结果时复查同一员工授权，逐条可见性由单独的授权判断提供。现阶段范围为单个已解析知识库，返回定位 ID 和标题。SDK 的 `lastEditTime` 只给出了字段类型，时间语义待验证，带日期的请求明确返回不支持。[SDK 节点模型](https://github.com/alibabacloud-sdk-php/dingtalk/blob/d21da5f47d4ab50db50361e147c003cdfb3ffd66/src/doc_1_0/Models/SearchWorkspaceDocsResponseBody/docs/nodeBO.php) · [SDK 知识库模型](https://github.com/alibabacloud-sdk-php/dingtalk/blob/d21da5f47d4ab50db50361e147c003cdfb3ffd66/src/doc_1_0/Models/SearchWorkspaceDocsResponseBody/docs/workspaceBO.php)

现有 Eureka 应用的 `Document.WorkspaceDocument.Read` 精确权限查询返回已开通，权限回执未提供可识别的关联 API 预览。开发文档按 SDK 方法名检索没有确认同一个接口，文档搜索中出现的「搜索文件」公开路径为 `/v2.0/storage/dentries/search`，属于另一候选。SDK 文档方法的适用应用、有效凭证、`operatorId` 标识种类和正式 scope 对应关系仍待验证。[搜索文件](https://dingtalk.apifox.cn/api-141839631)

本地 19 项新增合成用例覆盖准确出站请求、分页空页、异常 200、跨库和跨员工、授权撤销、局部失败、限流及访问判断缺失。总计 166 项通过。候选代码未启用真实业务路由，C09 保持 UNVERIFIED。

提交 `839244b` 构建的镜像以 CRI digest `sha256:9f96a83e6f29545ad8519541321720f66cecdf1a6b66f83bec1653afaf708764` 在 `kubernetes-admin@kubernetes / eureka-dev` 运行。`eureka-v2-db-smoke-9f96a83e6f29` 为 Complete，日志确认模拟 HTTP 下正确归属的文档通过检索，跨库响应被拒绝。V2 API 的 Service 探针通过，候选仅部署为隔离 Job。

## 合成验证节点权限

搜索结果进入候选集合后，调用官方 `GET /v2.0/wiki/nodes/{nodeId}`，使用同一受信操作人、委托凭证和 `withPermissionRole=true`。候选实现只放行 SDK 明确举例的 READER，且详情中的节点与知识库 ID 必须匹配。接口明确返回节点 permissionDenied 时过滤该条。其他权限失败、限流、未知角色及错归属产生部分覆盖或拒绝，撤权则丢弃本次结果。

该接口的真实委托兼容性、个人知识库实际角色、A/B 测试和结果覆盖仍需实测。请求阶段只读节点元数据，不读取文档正文。[官方节点 API](https://dingtalk.apifox.cn/api-141797343) · [钉钉 Go SDK 节点模型](https://pkg.go.dev/github.com/alibabacloud-go/dingtalk@v1.7.46/wiki_2_0#GetNodeResponseBodyNode)

自然语言文档搜索与 `/find-doc` 均把任务读取时捕获的个人授权引用传入 Gateway。发现引用已过期或已被另一条授权替代时，返回授权失败，身份解析和文档请求均不发出。已进入 Outbox 的结果仍在发送前复核文档可见性。此变更以本地 PostgreSQL 和合成接口验证，正文读取及文档总结仍缺真实接口验收证据。

文档试点支持 `EUREKA_DOCUMENT_PILOT_ACTORS` 显式名单，兼容单人配置。合成 PostgreSQL 用例覆盖两名已准入员工分别检索，以及把 A 的投递目的地改为同样已准入的 B 时拒绝发送。员工名单只决定功能准入，节点权限仍按各自委托复核。

文档编号追问用合成 PostgreSQL 和节点响应核验。搜索命中三项，投递时过滤第一项后重新编号，「第一份」只复核实际发送的首个可见节点。跨私聊、知识库切换和原回复晚到均无法复用；原节点失去可见性时不发标题或节点 ID。真实委托及客户端仍待验。

自然语言搜索也保存短期加密候选。本地合成用例覆盖搜索后换 Worker、派发后未保存结果、接手后节点权限变化，以及先搜索再按最终可见编号总结。换 Worker 后模型与搜索各调用一次，投递前仍复核节点。

本地验证「把第一份文档加入我的待办」使用过滤后实际展示的编号，复核该节点后生成含来源的私聊确认卡。节点撤权、跨私聊或待办未开通均不会生成草稿，卡片等待确认时未发起写入。

### C10 在线文档正文候选

钉钉发布的 DWS 源码通过 `get_document_content` 读取在线文档，传入节点 ID 并指定 Markdown 格式。上游合成测试返回 `markdown` 字段。Eureka 复用已受理回复中的节点和本人委托，在读取前及投递前核验节点权限。Worker 从文档原文生成预览或摘录，短期加密保存。本地合成覆盖正确节点、响应节点不符、投递前撤销节点权限及未配置通道。真实测试需要获准的文档服务入口、员工委托和可读样本。 [DWS v1.0.71 正文调用](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/v1.0.71/internal/helpers/doc.go#L1598) [上游合成响应](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/v1.0.71/internal/app/doc_endpoint_build_test.go#L90)
