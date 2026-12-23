# Eureka 每日开发交接

## 2026-12-23

### 下次先做

- **IM-06 动态执行表态** 已按用户确定的四帧加载标识（◐/◓/◑/◒）完成本地实现，独立 message_activity 状态投影和 Worker 后台刷新。0066 新表迁移先执行再启用，默认关闭、eureka-dev 配置启用。发布前待用户授权；真机验证原消息「收到→执行阶段→已回复」、动画频率、待补充/取消止转、不串角标；不发额外进度卡。

- **IM-05 富文本拟角标** 用户 20:20 确认保留普通富文本，以样式模拟角标。当前候选在正文后用引用块、小号视觉层级（仅引用/斜体，不承诺 HTML 字号）与 10 段图形字符展示实际用量；无新迁移或权限。关联回归 143 passed / 2 skipped；待授权发布后确认 PC / 移动端引用样式和进度条，非原生气泡外角标。

- **IM-05 修正** 20:18 用户明确角标须附机器人发出的消息，不贴用户原问题。普通 sampleMarkdown 及机器人单聊发送接口未提供自定义角标/图形进度组件；官方 text emotion 不支持机器人出站消息。本轮原消息角标候选已撤销（无提交、无部署），rev53 保持不变。若接受同一条无按钮只读卡片，验证结构化辅助区与真实进度组件；若坚持普通气泡外原生角标，须钉钉确认公开能力。禁止改为个人身份代发。

- **IM-05 标准富文本 AI 标签及上下文用量** 本地实现与回归通过。迁移 0065 新增任务数字峰值字段；发布前须确认候选和真实 provider 窗口上限（未知保持 0），先迁移、再滚动服务，验收桌面/移动端普通消息尾注、长上下文超预算、无用量的固定消息。未授权再次发布。

- **REL-01 / DP 真机验收** rev52 已部署（6000133）；原周报→致谢→知识库限定与独立请求路由通过，长会话 resume_question / resume_interrupted 仍超预算，显式选人及 DP-03 未通过验收。先按[rev52 证据](evidence/E-005/live-2026-12-23-r52.md)统一恢复轮预算、关系/工具选择边界，再复验；知识库整库与部门总监数据源独立准入。

- **C09 / MEM-04 / CHAT-01 / IM-04** 本地候选完成；发布前先确认新旧 Worker 消费隔离及待处理密文/检查点回滚边界。发布后按 [revision 50 验收条件](WBS.md#rev50-review) 验证普通闲聊、身份及能力答复、周报搜索后限定知识库、标题链接和选择卡，实际总监无权威数据时明确不可核实。
- **CONTACT-DETAIL** 本轮不新增组织权威接口；本人部门负责人和总监须单独验证数据源、身份和委托，不能用直属主管推断。真实数据 benchmark 沿用用户暂缓决定。
- 12 月 22 日其余待验项沿用，先核对 revision 50 覆盖，尤其 IM-02、CAL-ATTENDEE-02、MSG-01。

### 当前状态

- 20:40 · IM-06 本地候选：可信 Stream 私聊原问题绑定、Runtime 语义事件、三秒四帧可配置动画、后台互斥认领、失败不阻断任务、待决/终态止转。迁移 0066 添加独立表及运行账号表权限；全量 1220 passed / 51 skipped / 0 failed、收尾 17 passed、Helm lint 通过。未发布。

- 20:22 · IM-05 本地仅修改渲染：保留 sampleMarkdown，署名置于引用辅助区，已知模型窗口才给 Context 比例，否则请求预算条明确标识；数值超 100% 不截断，固定命令无统计只署名。定向 17 passed，关联回归 143 passed / 2 skipped；未发布，rev53 仍运行。

- 20:06–20:10 · rev53 已发布（c1bd6fc），迁移字段、服务及 smoke 通过。真实问候与周报统计匹配，/whoami 无继承统计；用户截图指出署名仍是正文追加，不接受此 UI，要求独立标签与进度条。见[rev53 真机记录](evidence/E-005/live-2026-12-23-r53.md)。下一步核对只读卡片形态/真实模型上限，待用户确认对原非交互富文本规则的取舍。

- 19:58 · IM-05 标准富文本使用纯文本尾注“由 AI 发送”；任务用量采集覆盖实际模型输入/输出 token 及 32 KiB 请求预算，检查点与 Outbox 按原任务绑定；未知 provider 窗口不猜测。全量 1197 passed / 51 skipped / 0 failed、Helm lint 通过，最终配置变化定向 12 passed。仅本地候选，rev52 不变，PC/移动端未验收。

- 19:00–19:10 · 用户授权发布 rev52，三组件同摘要且 smoke 通过。DP-01 典型三轮、DP-02 独立查人和旧澄清回显通过；长会话恢复预算仍失败，选择卡、多任务同序号、移动端与回退尚未完成。见[rev52 脱敏真机记录](evidence/E-005/live-2026-12-23-r52.md)。无真实业务写入；未再次发布。

- 18:21–18:31 · 本人完成委托授权，rev51 身份自动续跑、文档部分结果富文本、待决期间能力咨询与范围保留、部门总监限制、同名选择卡一次提交通过。致谢因请求超预算失败，后续查库丢词；独立查人混入原知识库任务，已取消测试待决。按[脱敏验收记录](evidence/E-005/live-2026-12-23-r51.md)修订本地代码；新候选未部署，DP-01/02/03 等仍未完成。

- 本地代码已提交为 `agent-loop@70f0d6e`，工作区在交接前干净。DP-01a/b、DP-02、DP-03、TS-01、CAP-01 全量 `1192 passed / 51 skipped / 0 failed`，含临时 PostgreSQL。旧会话兼容与新元数据顶层存放已实现。发布前仍需核对在途任务和回退边界。尚未构建、推送、部署或真机验收。详情见[开发计划](WBS.md#dialogue-plan)。

- REL-01 只读预检显示 eureka-dev/eureka-v2 仍是 revision 50，同一旧镜像摘要用于 API、Bot、Worker，Worker 2 个就绪副本。`make lint` 通过，尚未执行镜像构建、服务端预演、发布或客户端联调。

- 前一批本地候选覆盖初始回复协议、文档查询条件续接、受控 Markdown 和签名偏好选择，当时锁定依赖全量 1177 passed / 51 skipped。本次 `70f0d6e` 已在其上完成对话关系改造。真实 benchmark 暂缓，revision 50 模型原文未知。

- 早先在 `agent-loop@5cfb23a` 对 revision 50 做只读核对，三个 Deployment 镜像摘要前缀一致（5840d7b8a1da），未核实镜像对应提交。用户截图与时段日志可相互印证，未读取模型原文。合成探针当时复现四项偏差，现以本次全量回归和待做的真机验收为准。

### 本日记录

- 20:40 · IM-06 动态表态与动画完成本地开发，全量 1220 passed / 51 skipped，收尾 17 passed；真实钉钉撤回/重贴、移动端与多任务待验。

- 20:22 · IM-05 富文本拟角标分隔及分段条本地候选通过 143+2 关联回归（含定向 17），无新增迁移、权限与消息渠道；真机待发布。

- 19:58 · IM-05 本地测试：标准消息署名与模型任务峰值，迁移 0065，模型窗口参数默认未知；覆盖真实返回统计、超限、跨任务、Worker 重启和独立 Outbox 发送；全量 1197 passed / 51 skipped，收尾定向 12 passed，lint 通过；未发布。

- 18:31 · DP-01/02/IM-04 rev51 真机：身份、部分文档、能力边界、选人卡通过；致谢预算和独立请求串接失败，完成本地修订，定向 60 项及待决隔离 6 项通过，最终全量 1194 passed / 51 skipped，Helm lint 通过；真机复验待授权发布。

- 18:18 · REL-01 / DP 续接真实端验收：rev51 运行状态确认，单聊收件/授权提示可见；授权待用户完成。暂停模型与业务真机用例，不将部署成功计为对话验收。

- 17:17 · REL-01 本地提交 `70f0d6e` 后工作区干净。只读核对 eureka-dev revision 50 与三个 Deployment 镜像，Helm lint 通过。未发布，发布与客户端验收仍待续。

- 17:14 · DP-01 至 CAP-01 最终全量 1192 passed / 51 skipped / 0 failed。新增知识库范围受限后保留原词、同序号自动消歧及旧版载荷兼容用例。工作区未提交、未部署，REL-01 真机与回退演练待续。

- 17:06 · DP-01 至 CAP-01 完成首批本地代码与针对性回归。致谢后的文档范围续接、待决期间能力咨询、多任务签名选择卡和旧检查点证据键已覆盖。30 项针对性回归通过，整批回归待跑，未修改数据库或部署。

- 16:44 · DP-01 / TS-01 / CAP-01 完成代码对照和开发拆分。现有 test_scope_refinement_is_bound_to_latest_delivered_query_and_keeps_filters 单测 1 passed，内存探针复现插话后工具失去条件绑定。未修改业务代码、数据库，未部署或真机联调。

- 16:35 · CHAT-01 / MEM-04 / IM-04 本地候选最终全量 1177 passed / 51 skipped / 0 failed；新增缺陷合成定向 12 passed，旧兼容/覆盖提示修复定向 4 passed。未发布，未联调真实钉钉。

- 16:07 · CHAT-01 / MEM-04 评估对话策略、类型化任务上下文与能力描述。建议在统一决策中区分对话关系与下一步动作，按需校验只改范围的查询，复用 ToolSpec 与请求准入生成能力说明。仅供讨论，未定版。

- 11:51 · C09 / MEM-04 核对 session_memory、goal_controller 和迁移 0056/0057。讨论模型生成完整查询、运行时校验范围与权限的方案，未改业务代码或数据库。

- 11:01 · C09 / MEM-04 / CHAT-01 / CONTACT-DETAIL / IM-04 对照用户截图、测试环境日志和本地源码完成分析。09:53 文档部分结果后下一轮直接澄清，多个无工具决策交付帮助卡，具体模型输出未知。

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
