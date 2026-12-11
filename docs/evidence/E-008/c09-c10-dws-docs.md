# E-008 / C09+C10 文档搜索与正文读取（DWS Doc MCP）脱敏验证记录

## 1. 测试范围与环境

- 探测环境：`kubernetes-admin@kubernetes` / 命名空间 `alpha-eureka-dev`（运行中 Worker 只读探测）
- 探测日期：`2026-12-08`
- 委托凭证：复用测试员工 A 已有效的 E-004 个人委托令牌（零新增 OpenAPI 权限；前置核验组织 CLI 准入 `cliAuthEnabled=true` 与 `get_current_user_profile` 本人 `(corpId, staffId)` 一致）
- 脱敏说明：仅记录接口结构、字段类型、分页计数、文件扩展名类别与布尔校验结论，不记录真实文档标题、URL、节点 ID、作者 ID、正文原文或组织/员工标识

## 2. 服务端只读接口探测结论（`https://mcp-gw.dingtalk.com/server/doc`）

1. **工具契约**（`SERVER_DOC` `tools/list` 实测）：
   - 认证方式：与既有 DWS MCP 一致，无状态 JSON-RPC 2.0，携带 `Authorization: Bearer <token>` 与 `x-user-access-token: <token>`。
   - **C09 `search_documents`**：可选 `keyword`（省略时返回当前员工最近可见文档，同时匹配标题与正文）、`pageSize`（默认 10、上限 30）、`pageToken`、`extensions`（如 `["adoc"]`、`["able"]`、`["pdf"]`）。
   - **元信息 `get_document_info`**：必填 `nodeId`，用于读取前核验 `nodeId` 一致性与文档扩展名/节点类型。
   - **C10 `get_document_content`**：必填 `nodeId` 与 `format="markdown"`，返回在线文档 Markdown 正文。
2. **实测响应与边界**：
   - `search_documents`（不带关键词，`pageSize=5`）：返回 `HTTP 200`（`success=true`），包含 `documents: list`、`hasMore: bool`、`nextPageToken: str`；每条文档含 `nodeId`、`name`、`docUrl`（`https://alidocs.dingtalk.com/i/nodes/...`）、`extension`（实测观察到 `adoc`、`able`、`folder`）、`nodeType`、`contentType`、`createTime`/`updateTime`/`lastEditTime`（13 位毫秒时间戳）。
   - 分页验证（`pageSize=2` 连续翻 2 页）：两页无重叠（`overlap=0`），`hasMore=true`。
   - 空命中验证（合成未出现关键词）：返回 `success=true, documents=[], hasMore=false`。
   - `get_document_info`：返回 `HTTP 200`（`success=true`），包含 `nodeId`、`name`、`docUrl`、`extension`、`nodeType`、`folderId`、`workspaceId`、`createTime`、`updateTime`。
   - `get_document_content`（`format="markdown"`）：
     - 对 `adoc` 在线文档：返回 `HTTP 200`（`success=true`），字段含 `nodeId`、`title`、`docUrl`、`markdown`（实测样本返回 2,479 字符真实 Markdown 正文）。
     - 对非 `adoc`（如 `able` 多维表）或无效 `nodeId`：返回 `HTTP 200`（`success=false`, `errorCode="invalidRequest.inputArgs.invalid"`）。因此适配器在读取正文前先查 `get_document_info`，对 `folder` 与非 `adoc` 文件诚实返回 `unsupported_type` 并给出原文档链接，绝不伪造失败或编造正文。

## 3. 安全边界与实现要点

- **零新数据库迁移**：复用既有 `group_read_v1` Outbox 模板、`eureka_secrets.contact_read_replies` 密文表与 `/revoke` 联动清理；新增独立门控 `dwsMcp.docSearchEnabled`（`EUREKA_DWS_MCP_DOC_SEARCH_ENABLED`，默认关闭且仅注入 Worker）。
- **双工具职责清晰**：
  - `search_my_docs`（`workplace.docs.search`，C09）：支持可选 `keyword` 与可选 `extensions`，最多 3 页 × 10 条、跨页去重、游标停滞/超页诚实返回 `partial`，严格校验 `docUrl` 仅允许 `https://*.dingtalk.com`；
  - `read_my_doc_content`（`workplace.docs.read`，C10）：按标题/关键词先经 C09 定位（跳过 `folder`），多篇候选时返回 `clarify` 清单且对 `get_document_content` 发起 `0` 次调用；唯一命中非 `adoc` 时诚实返回 `unsupported_type`；唯一命中 `adoc` 时核验 `nodeId` 一致并按字符上限（Gateway 上限 8,000 字供后续 Agent Loop 总结，单聊卡片展示截断至前 1,500 字并附原文档链接）返回 Markdown 正文。
- **撤权与隔离**：每步调用前后复核 `grant_is_current()`；AI 单卡原位覆写与 Outbox 降级发送前均再次校验当前凭证有效且收件人命中 `doc_search_actors`；未授权场景不泄露任何标题、链接或正文。

## 4. 本地验证

- 单元测试：`.venv\Scripts\pytest.exe --ignore-glob="*_postgres.py" --ignore=tests/test_health.py -q` → `257 passed, 15 skipped`（含 [tests/test_dws_docs.py](../../../tests/test_dws_docs.py)、[tests/test_dws_mcp.py](../../../tests/test_dws_mcp.py)、[tests/test_robot_replies.py](../../../tests/test_robot_replies.py)）。
- 临时 PostgreSQL 16 集成测试：[tests/test_dws_docs_postgres.py](../../../tests/test_dws_docs_postgres.py) + [tests/test_dws_messages_postgres.py](../../../tests/test_dws_messages_postgres.py) → `3 passed`（覆盖 C09 搜索/C10 读取 AI 单卡原位覆写与 0 Outbox、多文档 `clarify` 0 正文调用、多维表 `unsupported_type`、A/B 跨员工隔离、Outbox 降级门控与 `/revoke` 撤权清理）。
- Helm 校验：`helm lint deploy/helm/eureka` `0 failed`；`helm template` 确认 `EUREKA_DWS_MCP_DOC_SEARCH_ENABLED` 与 `EUREKA_DWS_MCP_DOC_URL` 仅注入 `alpha-eureka-v2-worker`。
- 真实模型（`deepseek-flash`）路由实测：`8/8` 准确路由（含找文档、查最近文档、按多维表类型筛选、读《北辰方案》正文、看周报模板内容、搜群消息、找群、查今日日程）。

## 5. 补充探测：高阶只读能力与内部通道（2026-12-08）

1. **实测接口契约（`SERVER_DOC` 同一端点，零新增权限）**：
   - `get_recent_list`：`operateTypes=[0]`（最近访问）与 `[1]`（最近编辑）均返回 `HTTP 200 ok`，列表键 `recentItems`，时间戳为 ISO-8601 字符串，分页游标 `nextCursor` → `nextToken`。
   - `get_document_info` / `get_document_content`：原生支持直接传入 `https://alidocs.dingtalk.com/i/nodes/...` URL 并解析为规范 `nodeId`（`id_match=true`）。
   - `get_document_content` 分层 `scope`（`outline`/`section`/`range`）：仅在 `format="jsonml"` 时生效（`format="markdown"` 传 `scope` 返回不可用），返回 `jsonml` 字符串 `["fragment", ...]`。
   - `list_nodes`（`nodes` + `hasChildren`）、`list_doc_versions`（`versions`）与 `list_permission`（`permissions` + `totalCount`/`truncated`）均返回 `HTTP 200 ok`。
2. **本地验证**：单元测试 `270 passed, 15 skipped`；[tests/test_dws_docs_postgres.py](../../../tests/test_dws_docs_postgres.py) `2 passed`；真实 `deepseek-flash` `6/6` 路由准确（含最近编辑、最近访问、URL 直读、文档内关键词片段提取与未读/@我回归）。

## 6. 待完成项（保持 UNVERIFIED）

- 远端测试集群 `alpha-eureka-dev` 发布后的真机钉钉单聊 C09 + C10 验收；
- 真实双员工 A/B 文档可见性隔离实测；
- 后续 E-009 文档总结（在受控 Agent Loop 内消费 C10 8,000 字正文预算生成结构化摘要）。

## 7. 2026-12-11 按标题读取的匹配与分页回归

- 本地合成数据覆盖显式扩展名、全半角标题等价、同名排除正文噪音、标题包含、模糊排序、正文候选、第二页精确标题、分页未完及第二页请求中途撤销授权。弱匹配和多篇同名请求均产生零正文调用。版本号中的标点保留。
- 在临时 PostgreSQL 上使用合成模型与钉钉响应，现有文档读取、URL 直读、私聊 AI 卡片、Outbox 回退、员工 A/B 隔离与撤权回归通过 4 项。
- 按标题读取每页 10 条，有有效游标且未找到精确标题时最多翻一页。首屏精确命中时其余页的同名项仍可能未被召回。命中率、耗时与真机回复待实测。

## 8. 2026-12-11 文档摘录、表格和下载边界回归

- 合成在线文档验证 8,000 字之后的命中仍可出现在卡片。超出 150,000 字扫描上限而无命中时，回执仅说明已扫描范围。文档预览展示字数与关键词扫描覆盖分别记录。
- 合成 JsonML 章节验证带表头和无表头的表格、表尾、转义竖线，以及普通段落与表格之间的分隔。表格输出为 Markdown 行列。
- 合成 PPTX 验证播放顺序与归档文件名不一致时仍报告正确的幻灯片页码，清理不可见字符后偏移保持正确。合成 XLSX 验证命中属于原工作表，生成的工作表标题不作为单元格内容参与匹配。临时 PostgreSQL 验证 PPTX 的 AI 卡片回执与 XLSX 的 Outbox 回退均显示出处。
- 下载响应使用大小写不敏感的 HTTP 响应头。声明大小超限时不开始读取响应体，声明无效时仍由流式上限拦截。测试全部使用合成数据与临时数据库，真实钉钉和钉盘资源待验。
