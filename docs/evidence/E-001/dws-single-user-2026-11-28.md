# E-001 本机 DWS 单账号只读验证

2026-11-28，Asia/Shanghai。DWS v1.0.66，本机 `profile list` 返回唯一当前账号，与指定的试点 A 匹配。使用现有个人登录完成查询，应用安装的 OAuth scope 未从此次执行确定。测试群为「机器人测试群」，文档仅在用户指定的个人知识库核验。执行结果留在本机进程，记录仅保留计数及命中判断。

| 能力 | 实际调用和范围 | 观察 |
| --- | --- | --- |
| C06 群查找 | `dws chat +chat-search`，精确测试群名，最多 3 页 | 1 条精确同名结果，有定位 ID。1 页，`complete=true`、`hasMore=false`。 |
| C07 历史 | `dws chat +chat-messages`，指定群，11 月 28 日零点至查询时刻，最多 3 页 | 找到此前客户端测试发出的同一条合成消息，定位 ID 与关键词结果一致。1 页，`complete=true`、`hasMore=false`、`stopReason=range_start`、失败数 0。 |
| C08 关键词 | `dws chat +search-msg`，指定群和单日时间窗，最多 3 页 | 合成标记明确命中 1 条，定位 ID 存在。另用未发送的短合成标记，明确返回 `messages=[]`。两个结果均为 1 页，`complete=true`、`hasMore=false`、`stopReason=source_complete`。一次早先的空结果探测仅保留到退出码 1，未纳入空结果证据。 |
| C09 文档 | `dws wiki +space-list --type myWikiSpace`，再用 `+node-list` 和 `+node-search`；单个个人空间 | 空间列表完整，1 条。目录只取首批 10 条，以其中一篇在线文档标题在同库查询，返回 2 条，2 页完成。恰有 1 条节点 ID 与目录样本一致。搜索结果未单独返回该节点的 `workspaceId`。 |

所有调用使用 `--format json`。三条群查询均启用 `--page-all --page-limit 3`；消息查询附 `--no-reactions`。使用本机脚本比较返回的消息 ID 和文档节点 ID，只输出匹配结果。真实标题、正文、链接和标识未写入记录。个人知识库未读取正文，团队知识库未访问。

DWS 单账号证据支持候选通道评估。V2 尚需核对两位测试员工的独立委托、授权撤销、未入群及进群前历史、跨范围访问与时间边界。能力矩阵保持 `UNVERIFIED`，V2-014 保持 Pending。当前无办公数据写入。
