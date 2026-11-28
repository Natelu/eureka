# 现有 Eureka 应用的只读核验

2026-11-28。通过本机 DWS 开发平台只读使用 `dws dev app list --name Eureka`、`get`、`robot get`、`version list`、`permission list`。同名应用唯一，列表与详情均用同一当前登录。将详情的应用身份在本机与用户指定环境文件及 office-stream 引用的 Secret 比较，两处均匹配。记录不保存应用标识和配置明文。

| 项目 | 实际观察 |
|---|---|
| 应用与版本 | `appStatus=published`。详情的 `versionStatus=INIT`，版本列表中 3 条为 `RELEASE`。 |
| 机器人 | `mode=STREAM`，`robotStatus=ONLINE`。现有 office-stream 日志尾部 650 行中 635 行命中心跳词，回调和回复关键词各 0 行。关键词统计不足以证明平台没有投递。 |
| 本人资料 | `Contact.User.Read` 目录记录为 `authed=true`。 |
| 知识库 | `Document.WorkspaceDocument.Read`、`Wiki.Workspace.Search`、`Wiki.Node.Read` 在本次目录响应中均为 `authed=true`。已知「搜索知识库」是空间级接口，文档查询仍需验证凭证与文档 ACL。 |
| 历史与会话 | `permission list` 按「历史消息」「最近会话」分别查询，均为零项。当前输入与目录响应不足以判断其他接口是否存在。 |
| 日程 | `Calendar.Event.Read` 为 `authed=true`。个人主日历视图是 E-010 的候选，V2 未启用、未请求日历内容。 |
| OAuth 回调 | 应用详情顶层未返回回调配置字段。环境和既有工作负载直接引用的配置未发现可用于 V2 的 HTTPS 回调配置。V2 测试 namespace 当前没有 Ingress 对象。 |

以上为现有应用的配置证据。真实 V2 验收仍需独立测试安装或批准旧版交接、登记并验证 V2 HTTPS 回调，以及两名员工分别授权后的 A/B 测试。此次未更改应用配置、权限或版本。个人日程接口范围见 [钉钉查询日程视图](https://s.apifox.cn/apidoc/docs-site/467052/api-141374914)。

补充只读查看「日历应用中日历读权限」和「日历应用中日程写权限」，现有 Eureka 应用分别返回 `Calendar.Calendar.Read` 与 `Calendar.Event.Write`，均为 `authed=true`。此次查询未执行真实日历内容读取或日程写入。
