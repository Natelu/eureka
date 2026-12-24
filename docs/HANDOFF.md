# Eureka 每日开发交接

## 2026-12-24

### 下次先做

- E-OPS-REL：联合发布入口本地已完成。下一步仅在明确授权后，先由有公司镜像仓库权限的发布者进行服务端预演，确认 Ops 镜像可拉、迁移/角色兼容，再执行 TARGET=all 并核验 OA、分析心跳、业务探针；不隐式更新跨 namespace 身份桥。入口 Makefile / scripts/deploy_ops.py。

- E-OPS-006 在真实运维台问题中心复核 OA 登录、自动证据跳转与原对话标记。入口 web/admin/src/issues.tsx。验收需原评价可见、异常可定位、正常请求不误记，继续观察独立分析负载。

- **E-009（真实环境文档总结与受控 Markdown 验收）**：已在 `eureka-dev/eureka-v2-worker` 开启 `EUREKA_DWS_MCP_DOC_SUMMARY_ENABLED=1`（2/2 就绪，保留运维采集），并在 `codex/agent-loop-ops`（`a7fb94e`，已推远端）完成文档总结受控 Markdown 渲染（`ReplyContent(..., markdown=True)` 保留标题/加粗/紧凑列表/白名单原文档链接，仍转义 HTML 与外链）、原文预览清洗 adoc `<span>` 标签，以及在 `deploy/eureka-dev.tools.yaml` 写入 `dwsMcp.docSummaryEnabled: true`。Alpha（`alpha-eureka-v2-worker`）已发布 `sha256:827f5e2d...`。下一步：① 先在 `alpha-eureka-dev`（EurekaLocal）真机验通 Markdown 总结效果；② 将 `codex/agent-loop-ops` 合入 `agent-loop` 并发布 `eureka-dev`，让真实环境同时获得受控 Markdown 渲染并持久化 `docSummaryEnabled: true` 与 `opsAdmin` 采集开关。

- E-OPS-005 从真实运维台工具中心核对人员搜索与关联请求的已授权正文，入口 web/admin/src/tools.tsx。两版有真实样本后复核对比。按用户要求常规改动只跑定向测试，特别大的更新才跑全量。

- E-OPS-005 真人复核真实运维台用户页与多轮会话仅显示编号，入口 web/admin/src/main.tsx。后台核对见 docs/ops-admin.md。

- E-OPS-001 先从 /ops/admin/ 用两家企业名单账号分别验证 OA 登录与数据范围，入口 src/eureka/ops/oa.py。见 [WBS](WBS.md)。等自然对话后复查问题、回复、工具链与密文计数。后续 Helm 发布须合入独立开关和真实环境配置。

- **E-005 / E-009（Alpha 真机联合验收）**：已将 `origin/agent-loop@88d19b7` 全部新能力（对话决策/文档范围续接、IM-05 富文本拟角标与上下文用量条、IM-06 动态执行表态四帧动画）合并至 `codex/agent-loop-ops`（`5b96108`，保留 E-009 文档总结与可撤回进度提示、E-OPS 采集）并全量发布至 `kubernetes-admin@kubernetes` / `alpha-eureka-dev` 的 `alpha-eureka-v2-api`、`bot`、`worker`。下一步在钉钉单聊真机验收：
  1. **IM-06 动态表态**：原问题出现 `收到` → `理解请求/搜索文档/读取文档/整理结果`（3 秒四帧 `◐◓◑◒`）→ `✅ 已回复` / `⏳ 等待补充` / `⏳ 等待确认`；
  2. **IM-05 富文本拟角标**：机器人回复底部引用块显示 `由 AI 发送` 与请求预算/输入 token 分段条，固定命令（如 `/whoami`）不带用量统计；
  3. **DP-01~03 / 文档范围续接**：文档检索后致谢不丢上下文、再限定文件夹可继承原词、待决期间独立查人或咨询不串任务；
  4. **E-009 文档总结 + 进度自动撤回**：触发长 PDF/普通文档总结时先推送可撤回进度消息，阶段更替撤旧发新，完成后撤回全部进度并发送原生 Markdown 总结。
- E-OPS-005/006 继续沿用 12 月 23 日 Alpha 运维台人工复核清单。

### 当前状态

- E-OPS-REL：当前分支新增发布目标开关（默认业务不变）、独立 Ops 摘要更新及前置业务健康检查。21 条定向离线测试通过，Makefile 参数校验通过；无真实部署，镜像拉取权限及真实验收待确认。

- E-OPS-006 6.5 本地 4d9ff4c，未推 Git。真实运维台和独立分析镜像 5cfc94ccae83，取代工具中心版，数据库预建 0073，业务版本不动。定向 7 通过，Chrome 合成验证通过。真实账号验收待做。详见 WBS。

- **E-009（15:59 更新）**：提交 `a7fb94e` 已推送 `origin/codex/agent-loop-ops`（定向单测 68 passed，`helm lint` 0 failed）。`eureka-dev/eureka-v2-worker` 已热开启 `EUREKA_DWS_MCP_DOC_SUMMARY_ENABLED=1`（2/2 Running、0 重启，容器内核验 `doc_search=True`、`doc_summary=True`、`ops_capture=1`、`ops_detail=1`，未改镜像；回滚可 `kubectl --context kubernetes-admin@kubernetes -n eureka-dev rollout undo deploy/eureka-v2-worker`）。`alpha-eureka-dev/alpha-eureka-v2-worker` 已更新至 `crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:827f5e2d36c03f5c6065e30565076332634b1cae69faee0f40f674de3cb34ff8`（`EUREKA_BUILD_SHA=a7fb94e`），带受控 Markdown 渲染与 adoc `<span>` 清洗；真机总结 Markdown 视觉效果待验。

- E-OPS-005 工具中心 476ccac，真实独立运维镜像 5226e7da，Git 本地未推送。其余服务未变。

- E-OPS-005 真实独立运维台 d19a2d59 已部署编号版，cd08491 未推送。姓名镜像未上线。业务与认证配置未改。

- E-OPS-001 真实 Bot、Worker 已开启采集，API 未开启。直接更新 Deployment，Helm release 57 未更改。独立开关及发布配置本地保存，未推送。

- E-OPS-001 真实运维入口已上线，1939dc4 本地提交，未推送。独立运维与内部认证健康。本次未操作业务 Pod。并行发布已将真实库推进至 0071，机器人已独立更新，复查全部就绪。

- **Git 分支**：`codex/agent-loop-ops` 已合入 `origin/agent-loop@88d19b7`（提交 `5b96108` 并已推送远端 `origin/codex/agent-loop-ops`），合并迁移头唯一：`0071_merge_agent_loop_activity`。冲突优先保留 `origin/agent-loop` 逻辑（含 `MAX_MODEL_REQUEST_BYTES = 32 KiB`、IM-06 取代旧版固定 `处理中→已完成` 回应、能力说明走 `capabilities.py` 并兼容 `doc_summary_enabled`）。
- **本地验证**：`alembic heads` 单头 `0071_merge_agent_loop_activity`；`helm lint deploy/helm/eureka` 0 failed；定向单测 `128 passed`（`test_doc_summary.py`、`test_dws_docs.py`、`test_robot_replies.py`、`test_agent_model_metrics.py`、`test_ask_user_question.py`）；隔离 PostgreSQL 集成 `15 passed`（`test_doc_summary_postgres.py`、`test_legacy_memory_migration.py`、`test_message_activity.py`）与 `33 passed`（`test_session_memory.py`）。
- **Alpha 集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`）**：
  - 数据库（`postgres-pvc` / `eureka_alpha_dev`）：已通过 `eureka_alpha_owner` 幂等追加 `0065`（`public.tasks.model_context_usage jsonb`）与 `0066`（`public.message_activity` + `message_activity_due` 索引）并向 `eureka_alpha_runtime` 授予 `SELECT, INSERT, UPDATE`（无 `DELETE` 权限），`alembic_version` 保持 `0064_ops_traces` 与既有预建 Ops 表无冲突。
  - 工作负载：`alpha-eureka-v2-api`、`alpha-eureka-v2-bot`、`alpha-eureka-v2-worker` 全部滚动更新至同一不可变 `linux/amd64` 镜像 `crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:c5d57a5f7b3164254b76ceda1ec125ec25d4b8deae6c7de1e0e5ce2178ae4695`（`EUREKA_BUILD_SHA=5b96108`），`bot`/`worker` 开启 `EUREKA_AGENT_ACTIVITY_ENABLED=1`（`◐,◓,◑,◒` / `3s`），`worker` 保持 `EUREKA_DWS_MCP_DOC_SUMMARY_ENABLED=1` 与 `EUREKA_MODEL_CONTEXT_WINDOW_TOKENS=0`。`alpha-ops-oa`（`5c9c8f81`）与 `eureka-dev` 未改动。
  - 在线核验：三个业务 Pod 均 `1/1 Running`、0 重启；API `/health/live` 与 `/health/ready` 均 200；容器内核验 `activity_enabled=1`、`frames=('◐','◓','◑','◒')`、`interval=3.0`、`doc_search=True`、`doc_summary=True`、`disable_thinking=1`、`max_req_bytes=32768`、`single_max=40000` 及 `eureka_alpha_runtime` 读写 `message_activity` / `tasks.model_context_usage` 正常。
  - 回滚：`kubectl --context kubernetes-admin@kubernetes -n alpha-eureka-dev rollout undo deploy/alpha-eureka-v2-api deploy/alpha-eureka-v2-bot deploy/alpha-eureka-v2-worker`（保留新增增量表/列无破坏性影响）。
- **未验证项**：钉钉单聊真机端到端验收（IM-06 动态表态撤回/重贴节奏、IM-05 拟角标与分段条视觉效果、文档总结进度消息撤回与最终总结输出）。

### 本日记录

- 16:54 · E-OPS-REL 联合/独立发布入口、README、WBS 与定向回归完成；21 passed，Make 参数守卫通过。未构建推送镜像、未改集群。

- 16:46 · E-OPS-006 自动问题与人工管理上线，真实 4 个请求命中 5 类问题，人工评价未变。空闲已降至 120 秒，业务和回调部署未变，API 健康。

- 15:59 · E-009 排查 `eureka-dev` 15:32 文档请求 `9979b351` 出现 `<span>`/`####` 源码根因（PR #8 已入镜像但未开 `EUREKA_DWS_MCP_DOC_SUMMARY_ENABLED`，退回读原文并触发中断兜底，且新版 `rich_reply` 默认转义 `#`/`**`）。提交并推送 `a7fb94e` 新增文档总结受控 Markdown 渲染（`ReplyContent.markdown=True`）、原文预览清洗 adoc `<span>` 与 `\+` 转义，并在 `deploy/eureka-dev.tools.yaml` 写入 `dwsMcp.docSummaryEnabled: true`（定向单测 68 passed，`helm lint` 通过）；在 `eureka-dev/eureka-v2-worker` 开启 `EUREKA_DWS_MCP_DOC_SUMMARY_ENABLED=1`（2/2 就绪、保留 `ops_capture/ops_detail`），并滚动发布 Alpha `alpha-eureka-v2-worker` 至 `sha256:827f5e2d36c03f5c6065e30565076332634b1cae69faee0f40f674de3cb34ff8`，真机待验。

- 15:15 · E-OPS-005 工具中心分层统计、去重与版本对比。定向 7 passed，Chrome 合成与真实库只读检查通过，公网接口匿名 401。

- 14:59 · E-OPS-005 真实台编号显示，后台保留受限映射。公网脚本一致，匿名 401，业务健康 200。回归 1229 通过、72 跳过、1 项既有失败。

- 11:25 · E-OPS-001 同镜像依次更新 Worker、Bot，恢复原策略。6 路采集心跳，0 丢弃，合成写入已回滚。API 与网关配置及 Pod 不变，真实对话待验。

- 11:14 · E-OPS-001 并行发布已解除 42P07 阻塞，无需再次接管。业务 API 健康 200，机器人和运维 Pod 均就绪。复查原网关配置一致、双企业登录跳转与匿名拒绝正常。

- 11:12 · E-OPS-001 独立发布运维台，两个 OA 入口 303，匿名接口 401，旧网关配置比对一致。并发迁移 42P07，已在本地 PostgreSQL 复现并验证兼容方案，待处理。

- 10:14 · E-005 / E-009 合并 `origin/agent-loop@88d19b7` 至 `codex/agent-loop-ops`（`5b96108`，优先保留 `agent-loop` 逻辑，新增单一迁移头 `0071_merge_agent_loop_activity`），定向测试合计 176 passed（单测 128 + PG 集成 48）、`helm lint` 通过并推送远端；在 `alpha-eureka-dev` 完成 `0065`/`0066` 幂等建表与 `eureka_alpha_runtime` 授权，构建推送 `sha256:c5d57a5f7b3164254b76ceda1ec125ec25d4b8deae6c7de1e0e5ce2178ae4695` 并滚动更新 `api`/`bot`/`worker`，健康探针与容器内配置核验全部通过，待真机验收。
- 09:36 · E-009 本地实现文档总结实时进度显示与完成后自动撤回：新增 `RobotReplies.send_private_progress` 与线程安全 `DocSummaryProgressTracker`（阶段更新先发新后撤旧，窗口最多保留 1 条进度；`_process` 与选卡回调 `finally` 统一撤回所有进度消息，避免残留）。定向单测 57 passed，PostgreSQL 端到端集成 2 passed；已本地提交 `bae9077`。

## 2026-12-23

### 下次先做

- **IM-06 动态执行表态** 已按用户确定的四帧加载标识（◐/◓/◑/◒）完成本地实现，独立 message_activity 状态投影和 Worker 后台刷新。0066 新表迁移先执行再启用，默认关闭、eureka-dev 配置启用。
- **IM-05 富文本拟角标** 保留普通富文本，正文后用引用块、小号视觉层级与 10 段图形字符展示实际用量（迁移 0065 新增任务数字峰值字段）。
- **E-009（文档总结第一步：档位 1 + 档位 3）**：已在 `alpha-eureka-dev` 的 `alpha-eureka-v2-worker` 验证发布（`b93e5f5` / `sha256:4690dbb9...`），下一步随本次合入版本一并真机验收文档总结与进度提示撤回。
- **REL-01 / DP / C09 / MEM-04 / CHAT-01 / IM-04 / CONTACT-DETAIL** 沿用 `origin/agent-loop` 12 月 23 日验收条件。
- E-OPS-005/006 沿用 Alpha 运维台真人复核清单。

### 当前状态

- 20:40（`origin/agent-loop`）· IM-06 动态表态与动画完成本地开发（全量 1220 passed / 51 skipped，收尾 17 passed，Helm lint 通过），IM-05 富文本拟角标与用量采集、DP-01~03 / TS-01 / CAP-01 对话决策与文档范围续接均已合入 `codex/agent-loop-ops`。
- 18:13（`codex/agent-loop-ops`）· E-009 文档总结第一步已提交推送 `5af005a`，`alpha-eureka-dev/alpha-eureka-v2-worker` 运行 `sha256:4690dbb9...`，`alpha-ops-oa` 运行 `5c9c8f81`。见 [WBS](WBS.md)。

### 本日记录

- 20:40（`origin/agent-loop`）· IM-06 动态表态与动画完成本地开发，全量 1220 passed / 51 skipped，收尾 17 passed；真实钉钉撤回/重贴、移动端与多任务待验。
- 20:22（`origin/agent-loop`）· IM-05 富文本拟角标分隔及分段条本地候选通过 143+2 关联回归（含定向 17），无新增迁移、权限与消息渠道。
- 19:58（`origin/agent-loop`）· IM-05 标准消息署名与模型任务峰值，迁移 0065，全量 1197 passed / 51 skipped。
- 18:31（`origin/agent-loop`）· DP-01/02/IM-04 rev51 真机修订，动态披露与待决路由优先级调整，全量 1194 passed / 51 skipped。
- 18:13 · E-009 提交 `b93e5f5` 精简文档总结工具描述并部署至 `alpha-eureka-dev/alpha-eureka-v2-worker`（`sha256:4690dbb9...`）。
- 18:06 · E-005 提交 `48d7e16` 迁移旧版「处理中 → 已完成」回应（现由 `origin/agent-loop` 的 IM-06 动态执行表态取代）。
- 17:56 · E-009 提交 `905f769` 修复长文档总结续租、提升单次直读上限至 40,000 字并补齐 `log_fields` 结构化遥测。
- 17:45 · E-009 提交 `0f0c89a` 实现文档总结第一步并滚动更新 `alpha-eureka-v2-worker`。
- 16:29 · E-OPS-005/006 只读核对 Alpha，7 天及 30 天异常筛选分别 64 和 140 条，问题中心均 0 条。
- 15:49 · E-OPS-005 修复多轮入口沿用问题筛选导致上下文缺失，更新 Alpha 运维台静态资源。
- 15:33 · E-OPS-005/006 在 Alpha 发布采集质量与评测中心。
- 10:24 · E-OPS-001 解决采集和 Markdown、群聊署名、问候路由冲突，汇合两条迁移历史。

## 2026-12-22

### 下次先做

- **IM-04（12月23日续做）**：按用户 21:06 新要求，所有非交互回复统一原生 Markdown；确认/澄清/选人/快捷操作卡保留，停用 Worker 的新增只读流式卡。日常对话结合当前准入能力及经过校验的来信昵称；显示名不是身份授权，原问题和昵称由现有密文封装隔离，不新增数据迁移。发布后验收普通闲聊、身份和功能问答、日程/联系人/文档查询富文本、签名实际渲染，以及选人和写确认一次点击、选人后结果另发富文本。普通 Markdown 客户端颜色及副标题能力尚未真机确认。本地锁定依赖全量 1165 passed / 51 skipped，定向 16 passed，Helm lint 通过。旧版只读选人卡原地结果断言调整为最终富文本投递且成功/失败/不确定均不重复发送。未发布。

- **IM-03**：20:56 真机问候仍重复介绍，帮助卡像说明书，AI 署名占用正文。用户认可优化：简单问候保持普通文本、语气自然简短；帮助卡用实际办公示例与既有快捷操作；富文本卡片署名移至独立小号灰色辅助行，流式卡末尾弱化，原生表单保留描述区署名。普通文本接口无副标题，文字回应只支持人发消息；保留单行明确署名，不加新卡片、不伪造已完成或已读状态。本地全量 1159 passed / 51 skipped，补充帮助示例与群续接卡后定向 84 passed。未发布。发布后真机复验 PC/手机、深色/浅色、按钮和确认卡签名。

- **CAL-ATTENDEE-02**：20:17 真机追加参会人（简称匹配两个员工）后补全姓名被当成新请求。根因是 Gateway 将歧义返回普通 notice 而非可恢复的选人任务。已改为绑定原会议、动作、已确定名单和候选的加密澄清；回复唯一全名、部门或编号后复核身份、重新读取原事件并生成确认卡，不重判意图。定向 58 passed，最终全量 1156 passed / 51 skipped。下一批发布后优先复验同一会议两轮追加和移除，勿重复确认真实日程。无迁移；回退至旧 Worker 前先处理完或等待新选人澄清过期（30 分钟）。

- **CAL-ATTENDEE / CONTACT-DETAIL**：本地实现参会人增删（仅本人组织的非重复主日历事件）及唯一联系人详情；等待本批发布授权后在专用测试会议验收。先读取会议、追加一名同意测试的员工、仅点击一次确认、独立回查名单；再移除该员工并回查。联系人仅在当前委托授权范围内读取，部门负责人/总监未获得明确权威字段，不猜测。见 [验收记录](evidence/E-005/calendar-participants-contact-details.md)。


- **MEM-04**：用户继续 revision 48 验收，暂缓发布。下一批发布后验证新建会议确认→追加参会人→撤销原会议确认草稿；联系人同名选择→电话追问不重复消歧。两项独立能力已本地接入，真实接口及授权待验。

- **IM-02**：待授权发布确认回执解耦修复，用户在 Eureka 单聊对合法测试草稿仅点击一次确认，检查 ack_ms、确认账本仅一次、最终卡片状态和回查；不要重复真实写入。

- **CHAT-02**：revision 48 两个查询按钮已在 19:11 真机返回 query_queued；最终客户端显示和已授权问候另行核实。

- **CHAT-01**：待用户确认发布后，用真实模型在 Eureka 单聊执行 [CHAT-01 验收语料](evidence/E-005/chat-01-conversation.md)，先测零工具闲聊、日程概览、多轮续接和写入确认边界，再决定其他领域综述范围。

1. **C09 文档联调**。部分结果交付已完成本地修复，等待用户发布后在 Eureka 单聊用「找下周报相关的文档」人工复验。验收可见候选列表及部分结果提示。
2. **MSG-01** 从 `src/eureka/tools/group_tools.py` 和 `src/eureka/tasks/agent_message_search.py` 验证单聊历史澄清和检索范围。

### 当前状态

- CAL-ATTENDEE / CONTACT-DETAIL：本地锁定依赖全量 1150 passed / 51 skipped，新增同任务联系人详情用例定向 1 passed。增删使用独立日历接口和完整名单前后回查，联系人仅交付明确可见字段，未发布。

- MEM-04：真机截图显示已建会议追加参会人返回本人资料错误、撤销引用旧日程、选中同事后电话追问再次消歧。本地修复联系人文本投递模板与短期会话不匹配；日程完成回查后原子保存已验证资源引用，按已交付、原员工和有效委托约束加载，优先使用准确引用生成取消草稿。两个未准入能力返回具体限制，不冒充成功。相关回归 387 passed / 6 skipped，最新目标用例 7 passed。未发布。

- IM-02：revision 48 用户反馈确认需点击两次；API 19:13:15.903 confirmed / card_updated=True，19:13:15.942 already_confirmed，Worker 19:13:16.848 VERIFIED。没有第二次确认。回调原来同步等待刷新卡片，可能影响交互感受（未记录首次请求起始时间，不能断言端到端原因）。本地修改为已提交确认后先 ACK、后台刷新，保持卡行锁和终态保护；相关回归 244 passed / 3 skipped，未部署。

- CHAT-02 真机：测试集群 API 日志 10 次 onboarding 回调拒绝，原因 model question cipher unavailable；仅核对环境变量名发现 API 缺少 EUREKA_MODEL_QUESTION_KEY，Worker 已具备，群交互关闭。修复 API Helm 注入条件与已授权问候绕过模型的问题。本地提交 d18b4b1，定向 101 passed / 2 skipped。用户授权发布后全量 1115 passed / 51 skipped，Helm lint、build/push、rollout 及 live/ready smoke 通过；eureka-dev/eureka-v2 revision 48，镜像 20261222-d18b，API 1/1、Bot 1/1、Worker 2/2 Ready、0 重启。三个 Deployment 都注入了问题密钥引用，群交互关闭。尚待用户真机复验。

- CHAT-01 基于本地 `ca27daf` 实现：REPLY、统一系统提示词、短期对话历史和日程分析展示。本地完整回归 1106 passed / 51 skipped；随后补旧读取身份哈希兼容性，定向 16 passed。本次提交收录代码、测试与文档；未推送、未部署。真机待验。

- `eureka-dev/eureka-v2` revision 44 已使用镜像 `20261222-1e48` 恢复。迁移 Job 完成，保留统一迁移链。API 1/1、Bot 1/1、Worker 2/2 Ready，live 与 ready smoke 通过。钉钉单聊收发正常，用户确认个人授权、日程、待办和群消息人工核验通过，文档入口关闭提示符合预期。

- 主仓 `agent-loop@a7f2e50` 已包含 MERGE-02 修复。发布候选 `20261222-a7f2` 全量 1081 passed / 51 skipped，Helm lint 和镜像推送通过。候选未上线。
- `eureka-dev/eureka-v2` revision 40 的 pre-upgrade Job 找不到 `0054_conversation_memory`，Helm 自动回滚。当前 revision 41 对应回滚至 39，旧版 API、Bot 和 Worker 副本全部 Ready。发布未进入 smoke，未做真实钉钉验证。见 [WBS](WBS.md)。
- 本地工作树新增到 `0064_legacy_clear_history` 的兼容路径。隔离 PostgreSQL 从原始 `3586b04` 迁移历史建库后验证清除屏障、完整回执、运行权限、并发升级、授权失败回滚和升级前备份恢复。全量 1082 passed / 51 skipped，定向 47 passed，Helm lint 通过。未提交、未重发，实际业务库未验证。
- 已在 revision 41 的旧版用本机钉钉 Eureka 单聊完成只读抽测。本人委托、日程、视频会议列表空结果、找群、通讯录与日程续接可用。待办条数未遵循指令，群消息关键词偏离，文档查询回帮助。未执行真实业务写操作。见 [验收明细](evidence/E-005/live-2026-12-22-r41.md)。
- 工作树已修复单聊群消息显式关键词、待办展示限制与总数、DWS Doc MCP 的 `/find-doc` 入口和 Helm 配置联动。全量 1088 passed / 51 skipped，Helm lint 与文档开关正反渲染通过。候选未重发，现网未改。
- 修复已提交为 `1e48c66`。revision 42 迁移 Job 完成后应用部署超时，revision 43 回到旧镜像，两个 Worker 因旧表缺失无法启动。随后由 revision 44 恢复。
- 对照：base3811 111 failed/1 passed，merge99 112 failed，修复副本从 78 failed/34 passed 降为 **0 failed / 62 passed / 50 skipped**（12:11 复跑，50 项旧流程测试按用户确认标 skip）。
- 已适配：统一 Agent Loop 的 goal review（测试模型需回 `{"completed":…,"remaining":[]}`）、新的文档 AI 卡片文案与编号、PII/引用分类检查点步号、`plan_tool`-only 旧 planner 的单次读取收尾。
- 112 项对照中的 50 项 skip 覆盖 d1483be 统一 Loop 重构删掉的旧流程。后续恢复功能时重新评估对应测试。


### 本日记录

- 19:31 · MEM-04 已完成会议和联系人跨轮引用改造的本地回归，明确追加参会人与电话查阅为待准入能力；继续累积，未发布、未真实改动日程。

- 19:16 · IM-02 分析真机重复点击并修复确认 HTTP 回执关键路径，保留原写账本和终态交付，相关回归通过。

- 18:47 · CHAT-02 经用户授权发布 revision 48（d18b4b1），全量回归和 smoke 通过，核对 API 问题密钥引用及四个 Pod 就绪。待用户点击卡片复验。

- 18:42 · CHAT-02 真机帮助卡片无反应，定位回调 403 根因，已本地修复并验证 Helm 配置与私聊问候路径，待发布复验。

- 18:33 · CHAT-01 按用户要求创建本地提交，复用已通过的测试记录，仅包含本次对话决策改造；未推送或部署。

- 17:45 · CHAT-01 对话决策改造，本地 Worker/Outbox/重启及日程卡片用例通过，完整回归通过，记录供发布后真机验收。

- 16:50 · C09 本地修复单一文档搜索目标的部分结果交付。全量回归 1090 passed / 51 skipped，定向回归 114 passed / 3 skipped，覆盖三页 30 条仍有下一页、AI 卡片与 Outbox 备用交付。待人工复验。

- 16:45 · C09 核对 revision 45 文档真机失败。集成开关启用，文档工具返回 30 条部分结果，目标审查缺少完成证据，客户端只收到中断提示。生产路径未修改。

- 16:35 · 记录 revision 44 人工核验结果，更新 eureka-dev 默认集成配置，启用文档搜索供下次部署使用。

- 16:22 · 获授权使用已推送镜像完成 revision 44 恢复，四个 Pod 就绪且重启均为 0，smoke 通过。钉钉回显个人授权提示后，按用户要求将剩余业务核验转人工。

- 16:18 · MERGE-01 核对 revision 42 迁移成功、应用回滚与 Worker 崩溃的因果。已定位应用镜像与数据库结构不匹配，未修改集群或数据库。
- 15:55 · E-005 / C08 / C09 / C14 修复旧版真机发现的问题及当前分支兼容入口，隔离 PostgreSQL 回归通过。按要求暂停发布。
- 15:41 · E-004 / E-005 完成旧版 revision 41 的 Eureka 单聊只读实测，记录通过项及群消息、文档和待办偏差。候选未部署。
- 15:22 · MERGE-01 完成旧版 0054 兼容迁移及隔离验收，Helm 迁移与运行授权同一事务提交。用户要求先不重发，停在本地工作树。
- 15:01 · MERGE-01 核查 `a7f2e50` 发布中的旧迁移缺失与 Helm 回滚。在隔离 PostgreSQL 复现并确认仅补文件也不能完成升级。未修改集群或业务库，迁移修复待做。
- 12:20 · MERGE-02 群消息卡片用例续修：摘要恢复改走文本 Outbox、B 无群结果走 goal review、摘要转待办补 propose 工具调用；仍卡在“群替换后旧引用不得再生成待办”的安全断言，未通过。剩余 50 项几乎都指向 d1483be 统一 Loop 重构删除的旧流程（composed_read 已无调用方、message_todo.py 已删、document_directory_read.py 已删、旧执行模式/文档批量选择已删），待决定标记 obsolete 还是恢复旧实现。
- 12:11 · MERGE-02 按用户确认把 50 项旧流程测试标为 pytest.skip 并写明 d1483be 统一 Loop 重构原因（composed_read/message_todo/R3/document_directory/旧三模式/文档批量选择等）。112 项对照：62 passed / 50 skipped / 0 failed。
- 12:05 · MERGE-02 修复撤权后 AI 卡片断言：`finish_ai_card` 现在固定 `failed=False`，失败标记只体现在正文的 ✕ 文案；全量 50 failed / 62 passed。日历与身份 25 项已全通过。
- 12:04 · MERGE-02 `test_model_tool_path_keeps_identity_outside_the_model` 全 25 项通过：非法参数/未注册工具/并行调用/超时改为按三次校验或中断路径断言，不再期待旧 Transient profile 结果；日历读取补 goal review，前一天场景补目标 TTL，meeting_disabled 改测统一 Loop 不提供写工具、只读日历。全量 51 failed / 61 passed。
- 12:01 · MERGE-02 继续按统一 Loop 协议修测试模拟：单条消息搜索恢复改走 goal review 与文本 Outbox，暂停卡断言按是否已开始卡片区分，编号追问补同群同日期范围，日程冲突卡用新文案；全量 63 failed / 49 passed。
- 11:58 · MERGE-02 适配文档卡片断言、消息历史分类 checkpoint 步号与群总结 goal review、待办读取的 review 响应；群详情/群消息旧 `plan_tool` 读取可完成。112 项对照为 68 failed / 44 passed，剩 68 项。
- 10:31 · MERGE-01 对齐 PR #5 的合并方向，保留本地目标分支额外提交。代码、迁移和测试与已验证的合并结果一致。
- 10:24 · MERGE-01 保留统一 Loop 和 0063 迁移链，移植固定步骤和消息范围校验，更新日程测试、能力矩阵与研发记录。见 [ADR](adr/DECISIONS.md#merge-01)。

## 2026-12-21

### 下次先做

1. E-004 / E-005 发布前检查 README.md 与 deploy/helm/eureka/values.yaml，核对应用范围和写入开关。整合并行改动后经授权在 Alpha 用两名员工验证独立授权、私有文档隔离、撤权和本人确认。由用户操作钉钉，不发送真实消息。
2. 保留视频会议、优先级和已取消日程的真机回归。

### 当前状态

- 本地 93f011e 修复 C08、C16 四项测试，未推送。分支跟踪基线 d44c4dc 已包含查询卡片与授权改动。卡片及消息定向验证见 [WBS](WBS.md)。
- 本次未查询集群或部署。上次交接记录为 Alpha 81。真实双员工可见性、撤权、写入确认、卡片展示与编号追问仍待验证。

### 本日记录

- 14:08 · E-005 / E-008 修正消息查询模拟与跨日测试条件，4 项 PostgreSQL 集成及 52 项相关测试通过。
- 10:42 · E-005 / E-008 统一查询列表、计数与中断提示，核对跨天日程顺序，记录消息查询回归停点。
- 10:08 · E-004 / E-005 完成安装内自主授权改造及本地定向回归。核实 goal_policy.py 磁盘内容与提交一致，导入和关联测试通过。

## 合并记录（此前停点）

- 日期：2026-12-21
- 分支：`codex/merge-agent-loop`
- 当前基线：已完成与远端 `origin/codex/merge-agent-loop`（`2ee695d`）的合并对齐（merge commit `59b5ad6`），并叠加了远端真正缺失的两项能力：**每日交接机制**与 **个人视频会议能力（`video_meetings`）**。
- 上次已部署环境：`kubernetes-admin@kubernetes` / `alpha-eureka-dev`（Helm release `alpha-eureka-v2`，Revision 81，对应合并前的 `2ee695d`）。本次合并对齐及新增能力尚未推送与部署。

## 本次合并与叠加明细

1. **合并对齐远端 `2ee695d`（commit `59b5ad6`）**：
   - 完整保留远端已上线的：对话式原地修改待建会议选人卡（`meeting_draft.py` / `meeting_edits.py`）、周期日程已取消实例过滤（`a6a4707`）、待办相对截止时间与高优先级筛选（`todo_filters.py`）、日程详情与空闲时段读取（`calendar_read_scenes.py`）、消息上下文邻近阅读（`message_neighbors.py`）、私聊短期记忆清理屏障（`0062_clear_private_memory.py`）、可点击澄清卡片（`question_card.py`）、文档卡片排版优化。
   - 同时保留本地 `3a4d9c8` 的：`runtime_turns` / `turn.py` / `skills.py` / `tool_search`、待办精确日期范围 `due_after`/`due_before`（与 `due`/`priority` 兼容共存）、共享修复预算与重复读拦截。
2. **新增每日交接（来自 `origin/agent-loop`）**：
   - `.agents/skills/eureka-handoff/SKILL.md` 与 `agents/openai.yaml`
   - `docs/HANDOFF.md`（本文件；按本地规则未修改 `AGENTS.md`）
3. **新增个人视频会议只读能力 `video_meetings`（来自 `origin/agent-loop` `f763b08`）**：
   - `src/eureka/tools/video_meetings.py`：`VIDEO_LIST`（`list_my_video_meetings`）、`VIDEO_JOIN`（`get_my_video_meeting_join_info`）、仅核验 `onlineMeetingInfo.type == "dingtalk"` 且严格校验 `https://meeting.dingtalk.com/j/...` 或绑定同 `confId` 的 `dingtalk://dingtalkclient/page/videoConfFromCalendar?...` 链接。
   - `src/eureka/integrations/dingtalk/calendar.py`：`CalendarEvent.video_meeting`、`CalendarResult.video_only`。
   - `src/eureka/tools/gateway_calendar.py`：`read_video_meeting_join_info`（复用 `resolve_own_calendar` + `fetch_calendar_event_detail` + `expected_ref` 绑定校验）。
   - `src/eureka/tasks/calendar_read_reply.py`、`agent_calendar.py`、`model_read_outcomes.py`、`agent_execution.py`、`tools/registry.py`、`agent/goal_policy.py`、`agent/conversation.py`、`agent/tool_availability.py`：完成统一 Agent Loop 接入。
   - `tests/test_video_meetings.py`：覆盖契约注册、参数校验、HTTPS 与原生入会链接安全核验、回复格式、Gateway 调用。

## 下一最小步骤

1. 等待用户确认后，提交「每日交接 + `video_meetings`」并推送 `codex/merge-agent-loop`。
2. 如需真机验收，构建镜像并部署到 `alpha-eureka-dev`（Helm release `alpha-eureka-v2`），在钉钉单聊验证：
   - 「我今天有哪些视频会议？」
   - 「查看第一场视频会议的入会信息」
   - 「查一下明天的高优先级未完成待办」

## 已验证与未验证

- **已验证（本地定向 pytest）**：`test_video_meetings.py`、`test_dingtalk_calendar.py`、`test_calendar_read_scenes.py`、`test_todo_read_filters.py`、`test_dingtalk_todo.py`、`test_meeting_draft.py`、`test_selection_routing.py`、`test_message_neighbors.py`、`test_document_card_layout.py`、`test_deferred_tools.py`、`test_p2_p3_agent_loop.py`、`test_write_clarification_handoff.py`。
- **未验证**：尚未构建新镜像、尚未部署到 `alpha-eureka-dev`、尚未执行真机钉钉单聊验收。

## 阻塞项 / 风险

- 无硬阻塞。注意合并引入了 `migrations/versions/0062_clear_private_memory.py`（`alpha-eureka-dev` Revision 81 已执行过该迁移，后续升级幂等无冲突）。
