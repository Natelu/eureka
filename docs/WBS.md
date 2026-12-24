# 研发 WBS 与验收清单

## 2026-12-24 · E-OPS-REL · 业务/运维联合发布入口 本地 DONE，真实发布待验

- 当前分支 codex/agent-loop-ops，不新建分支。Makefile 与 scripts/deploy.sh 新增 TARGET=business（默认）、ops、all。仍按 Git SHA 构建一次、推送一次、按不可变 digest 发布。all 先对目标 Ops 预演，沿用 Helm 迁移及升级并检查 API live/ready，成功后仅替换既有 Ops 镜像。ops-only 显式核实现有 schema/角色/协议兼容后设置 OPS_SCHEMA_COMPATIBLE=1，不执行迁移。
- scripts/deploy_ops.py 明确 namespace、工作负载与容器身份，eureka-dev 同步 console 和 analysis、Alpha 仅 console，不越 namespace 更新 ops-identity；保持凭证、启动命令、资源、权限、采集配置和入口；JSON Patch 校验 resourceVersion，服务端预演、逐个 rollout 和目标摘要就绪复核。scripts/smoke-test.sh 支持当前 Helm release 名。无新增依赖、迁移或业务逻辑变更。
- 离线：tests/test_deploy_ops.py 21 passed（含真实命令入口的模拟 Helm/Python/kubectl；业务、运维、联合、预演、失败拒绝、同镜像重复运行及隔离），make verify-release-target 合法目标退出 0，错误 release 配对及 Ops-only 未确认 schema 均退出 2。未跑全量、镜像构建或真实集群。未验证公司镜像实际拉取及 OA/分析心跳。
- 联合发布非跨组件原子操作：任一步失败停止，业务已成功时不自动回滚；逐个检查实际摘要，按已验证 schema 兼容的旧版本回滚，禁止直接降级数据库。公司授权人员在确认目标、凭证、数据库及权限后执行，详见 README。

## 2026-12-24 · E-OPS-006 · 6.5 问题中心自动发现及人工管理发布 DONE，真人复核 IN_PROGRESS

- 本地 4d9ff4c。涉及 src/eureka/ops/{analysis,issues,reviews}.py、web/admin/src、0073_ops_issues、deploy/ops-analysis-grants.sql、scripts/ops_dev_analysis.py 和定向测试。独立分析进程不调用模型，不解密正文，仅对现有 events、spans 和 traces 的结构化证据做判断。保留原对话评价及跟进，另支持独立手动建单、加密备注、优先级、解决、误报、忽略。按阶段、原因、组件归并，每个请求每类计一次，解决时间后再发生显示复发，不覆盖人工记录。已恢复的单步异常也可出现，不能把命中数计作失败请求数。确认步骤或业务结果仍以详情为准。
- 首轮从近 30 天事件开始。15 秒缓冲，时间和唯一标识游标，单轮 80 条源记录，含待复查最多 20 个请求，每个请求每类来源加载最近 256 条。每 15 分钟在追平后回看 5 分钟，并最多清 500 条过期命中。超长请求、超过回看容限才入库的旧事件、只有历史终态的记录可能不全。无正文语义判分。单步 30 秒、累计 10 万 Token、同一 MCP 调用 5 次为提示，需人工核对。正常问候与能力咨询不作任务失败。手动问题及处理历史独立保存，备注仅填脱敏摘要。
- 单副本 Recreate，单连接用完释放，角色连接上限 2。单 SQL 超时 1 秒，锁等待 200 ms，积压 5 秒、活跃 10 秒、空闲 30/60/120 秒，异常回滚并退避到最多 300 秒。事务内持久化进度和命中。超过 6 分钟无心跳提示延迟。分析账号不能读正文、人工评价或处理备注，不改业务表。
- 验证 pytest tests/test_ops_issues.py tests/test_ops_oa.py tests/test_ops_admin.py::test_business_trace_and_audited_evidence 共 7 通过，限制详情读取后重跑问题用例 2 通过。alembic heads 单头 0073，tsc --noEmit、vite build、node scripts/ops_issues_check.cjs 合成 Chrome 流程通过，构建仍有大包提示。按要求未跑全量。
- kubernetes-admin@kubernetes / eureka-dev。复用原 PostgreSQL 持久卷，仅在运维 schema 预建 0073 幂等对象（先回滚预演），业务 Alembic 版本仍为 0071_merge_agent_loop_activity。独立 Secret 和受限角色。新增 eureka-ops-analysis，无 Service，更新 eureka-ops-oa 的 console 镜像，两者同用 scripts/ops_dev_console.py 的 CONSOLE_IMAGE，摘要 5cfc94ccae83。两次 rollout 成功。机器人、API、Worker、Nginx、数据库部署、Alpha 身份与运维配置指纹及安装 Secret 版本不变。API live/ready 均 200。公网钉钉登录页 200、未认证列表 401，新资源与构建一致。未发钉钉消息、未用真人身份写入。
- 真实库 EXPLAIN ANALYZE 源查询首轮 1.301 ms、空闲 2.927 ms，仅单次小样本。三轮追平，空闲 62/41/54 ms（含连接）逐步到 120 秒，休眠无分析连接。受限账号查询 24 小时 5 类 6 条，涉及 4 个请求。原 1 条人工评价校验一致。长期压力与真人 OA 验收待观察。
- 回滚先将 eureka-ops-analysis 缩至 0，eureka-ops-oa 仅将 console 镜像退回同仓 sha256:5226e7da00c81072ae0db5754c5327536e92466a3a2a62afd4858e139a4439aa，保留运维数据和人工处理记录。

## 2026-12-24 · E-OPS-005 · 真实工具中心发布 DONE，真人复核 IN_PROGRESS

- 476ccac 修改 src/eureka/ops/admin.py、tool_stats.py、web/admin/src、定向测试与 Chrome 脚本。Agent 事件和步骤明细配对，接口与已核实写入独立统计，见运维手册。
- pytest 定向 7 passed，tsc、Vite（大包警告）、ops_tools_check.cjs 通过。按要求未跑全量。近 7 天 Agent 4 次、MCP 5 次、核实写入 1 次，人员搜索 1/1。仅一版真实数据，版本比较用合成数据。
- kubernetes-admin@kubernetes / eureka-dev 只替换 eureka-ops-oa 镜像，kubectl rollout status 通过，回退摘要 d19a2d59 见 3ac587c。公网脚本匹配，匿名接口 401，API 健康 200，业务和网关配置不变，采集 6 路丢弃 0。未发真实消息，未做真人 OA 登录。

## 2026-12-24 · E-OPS-005 · 编号版发布 DONE，真人复核 IN_PROGRESS

- 按最新要求撤销姓名展示，a36f4d6 已构建但未上线。cd08491 调整 src/eureka/ops、web/admin/src、测试与手册。0072 只读视图预建，正式 Alembic 版本仍为 0071，入口角色无映射查询权。两人编号可区分。仅滚动 eureka-dev/eureka-ops-oa，镜像见 scripts/ops_dev_console.py。回退 c5d57a5f 会恢复名单姓名逻辑。
- pytest 全量 1229 passed / 72 skipped，原群搜索 read_identity 断言仍失败。定向 PostgreSQL、OA、TypeScript、Vite、Chrome 合成场景通过。公网脚本与构建一致，双企业跳转 303，匿名 401，名单版本、API、Bot、Worker 和网关配置未变。API 健康 200，采集 6 路无丢弃。未用真人账号或触发回调。

## 2026-12-24 · E-OPS-001 · 真实采集配置 DONE，真实对话验收 IN_PROGRESS

- kubernetes-admin@kubernetes / eureka-dev，向 eureka_ops_write 授予本库 CONNECT。仅对两台 Worker 和一个 Bot 用 kubectl patch 依次启用事件与全安装明细采集，复用原 Secret 和镜像 8d42e56e。空闲检查、服务端预演、滚动更新（不可用上限 0，额外 1，稳定 40 秒）后恢复原策略。API 与网关配置指纹、Pod UID 不变，存活与就绪均 200。
- 新实例均就绪且 0 重启，六路心跳、0 丢弃。采集账号合成事件、步骤、加密正文插入成功后回滚。未发钉钉消息，真实问答与回调未实测。Helm lint 通过，模拟渲染 Bot、Worker 各七项配置，API 字节一致。Helm release 57 未升级，后续合入 deploy/helm/eureka 与 deploy/eureka-dev.tools.yaml。回退见 docs/ops-admin.md。

## 2026-12-24 · E-OPS-001 · 真实运维部署 DONE，真人验收 IN_PROGRESS

- 1939dc4 适配 scripts/ops_dev.py、ops_dev_console.py、0064_ops_traces、tests/test_ops_dev_console.py、docs/ops-admin.md。kubernetes-admin@kubernetes 的 eureka-dev/eureka-ops-oa、alpha-eureka-dev/ops-identity 复用阿里云 c5d57a5f。旧 Alpha 运维镜像 5c9c8f81 不含跨企业工厂，新增认证服务改用前者。内部证书 2027-12-24 前轮换。两个安装的名单各 2、3 人。
- ops_dev_console check 回滚预演通过，schema、roles、console 完成。补齐读库和审阅 CONNECT，采集未启用。只读查询近 30 天 234 条，异常筛选 47 条，原文和工具链未采集。ops_edge.py dev-apply 平滑加载，旧配置去除新增段后哈希一致，dev-rollback 可撤入口。API、Bot、Worker 与网关 UID 不变，重启 0，健康探针 200。匿名接口 401、无效状态 403、两企业跳转 303，未用真人授权或触发业务回调。
- pytest 全量 1227 passed / 72 skipped / 1 failed，test_reply_presentation_does_not_change_business_read_identity 在 403a096 同样失败。OA 与评测定向 19 passed。新增迁移测试初跑 pgserver 编码错误，PYTHONUTF8=0 后 2 passed。
- 预建运维表期间远端 agent-loop 已合并旧版 403a096。并发任务 eureka-v2-db-upgrade 报 42P07。隔离 PostgreSQL 16 用 c4acfd8 复现 traces 重复，兼容升级至 0071 后重试通过。未操作其他人的 Job。并行发布随后推进到 0071 并更新业务镜像 8d42e56e。复核 API、Bot、两台 Worker 就绪且重启 0，健康探针 200。运维权限、两企业跳转、匿名拒绝和旧网关配置复核通过。无采集心跳，未启用机器人采集。

## 2026-12-23 · E-OPS-005 · Alpha 多轮时间线发布 DONE，真人复核 IN_PROGRESS

- 0d4c8d5 修改 web/admin/src/conversations.tsx、conversations.css 及 scripts/ops_thread_check.cjs。独立打开近 30 天同会话时间线，定位当前轮，按页审计预览，关闭后保留原筛选。
- npm run build 和 Chrome 合成检查通过，覆盖 80 轮定位、前后翻页、窄屏、权限拒绝、重试、两分钟隐藏和详情。未用真人身份读取正文。
- deploy/alpha-ops-oa.yaml 固定 5c9c8f81。kubectl rollout status 通过，公网入口及脚本 200，脚本与构建一致，匿名查询 401。API、Bot、Worker UID 未变且重启数为零。未修改数据库、网关和真实环境。回滚可恢复 bb45318 的运维镜像 3dbd2e40。

## 2026-12-23 · E-OPS-005/006 · Alpha 运维发布 DONE，实机与离线模型验收 IN_PROGRESS

- 876a334 新增运维质量汇总、多轮会话时间排序、加密案例、七维评分与安全阻断、版本对比和固定 200 项回归。2a99638 增加报告导入、裁判与覆盖率测试和说明。变更范围为 src/eureka/ops、web/admin、migrations/versions/0070_ops_benchmark.py、deploy、scripts、tests 和 [运维手册](ops-admin.md)。工作分支 codex/agent-loop-ops。
- 本机全量 pytest 初次收集错误和强制 UTF-8 引起的 pgserver 初始化失败已修正。默认编码 python -m pytest -q --tb=short --basetemp=.venv/alpha56-release 得 1155 passed / 72 skipped。另跑 test_ops_judge、test_ops_oa、test_ops_eval 共 19 passed。npm run build 通过，有大包警告。Chrome 合成页面验证质量、入库表单、版本与回归明细。ops_workplace.py 82590c5 876a334 两侧均 200/200，基线契约一致。离线裁判模拟与无服务拒绝通过，真实模型未启用。
- kubernetes-admin@kubernetes / alpha-eureka-dev，postgres Service 指向 postgres-pvc，PVC alpha-eureka-dev-postgres 已绑定。ops_alpha_benchmark.py 先回滚预演、再 --apply 提交，仅预建运维三表与受限权限、导入一份报告和运行版本。业务迁移头仍为 0064_ops_traces。仅更新 alpha-ops-oa，docker push 与 kubectl rollout status 成功，摘要见 deploy/alpha-ops-oa.yaml。API、Bot、Worker UID 不变，重启数均 0。回退仅恢复独立 console 镜像 sha256:97b979cea1851dc996f9570f949a5a408e464b1a6e19958af2a4a831234cff86，保留新增运维表。
- 登录页面 200，未登录访问质量、评测、回归、总览均 401。两种数据库角色的实际权限隔离通过。近 30 天只读汇总 634 条，588 条早于首条采集。真实业务样本不写入测试库。未发送真实钉钉消息，白名单真人复核、端到端评分、历史缺失内容和逐步工具回放仍有限制。

## 2026-12-23 · E-OPS-001 · 运维平台选择性合并（本地 DONE）

在 `codex/agent-loop-ops` 上基于 `origin/agent-loop@5cfb23a` 集成运维采集、权限、复核、回归、版本与诊断。改动位于 src/eureka/ops、任务与投递采集点、web/admin、migrations、deploy、scripts 和 tests。保留目标分支业务，排除 f7155d4、92f1ede、c14ba22。见 [决策记录](adr/DECISIONS.md)。提交可用 `git log -1 --grep=E-OPS-001` 定位。

- 本地 `python -m pytest -q` 定向首轮 40 passed，覆盖 test_legacy_memory_migration、test_merge_scope 单头、test_ops_admin、test_ops_oa、test_onboarding_cards、test_robot_replies 和 test_unified_agent_loop_postgres 的未读消息组合流程。新增 Markdown 正文校验通过。扩测 0068 路径曾有一次失败列表响应缺少 items，补充 HTTP 状态断言后未复现，原因未确认。两条升级路径的 test_business_trace_and_audited_evidence 及 test_inbox_postgres 的并发投递、帮助回放复跑共 4 passed。
- `alembic heads` 仅 0069_merge_ops_heads。临时 PostgreSQL 从 0064_legacy_clear_history、0068_ops_outcomes 升级并回退至 0062，通过。仅在临时库做降级验证。前端 `npm run build --prefix web/admin` 通过，有大包提示。`helm lint deploy/helm/eureka` 通过，未提供真实镜像参数。
- 未推送、部署或修改集群数据库，无本次真机验收。放弃集成可切回原分支。发布前需复核真实企业 OA 配置、失败查询稳定性和回调隔离，保留原镜像与数据库备份。

<a id="dialogue-plan"></a>
## 2026-12-23 · 对话决策优先的开发计划 · 开发中

基线 `33fb2c2`，本地实现提交 `70f0d6e`。[详细方案、代码入口、验收与回退](reviews/dialogue-policy-plan.md)。已部署 revision 52（6000133），典型 P0 复验通过但长会话恢复仍阻塞，真机验收未完成。按一名熟悉仓库的研发估算，首批 4–5 人日，内部合计 9–13 人日，零新增迁移。外部接口、审批与发布窗口另计。

| 优先级 | 任务 | 状态 | 交付条件 |
|---|---|---|---|
| P0 | DP-01a / 01b 对话决策与查询焦点 | IN_PROGRESS，rev52 周报→致谢→知识库限定通过；恢复轮预算未覆盖长会话 | 恢复前后分类一致，致谢后可续查，混合请求不丢任务，范围受限不扩大 |
| P0 | DP-02 待决期间插话 | IN_PROGRESS，rev52 独立查人 NEW_REQUEST 与旧任务澄清回显通过，长会话恢复尚失败 | 咨询不认领、切换不串任务，回答仅消费一次，确认前零真实写入 |
| P0 | DP-03 多任务消歧 | IN_PROGRESS，文字与签名卡本地通过；rev52 显式唯一选人遇恢复预算超限，双待决场景待验 | 同序号先明确任务，选择器回放原话，签名、超时及重复回调受控 |
| P0 | TS-01 类型化任务上下文 | IN_PROGRESS，本地回归通过，真机待验 | 区分用户条件、实际范围、覆盖和展示批次，改条件后不能误读旧编号 |
| P1 | CAP-01 能力视图 | IN_PROGRESS，真机能力咨询和部门总监限制通过，其他能力待验 | 帮助、提示和工具发现共享准入与限制口径，执行仍由 Gateway 复核 |
| P1 | IM-05 标准消息 AI 标签与任务上下文用量 | IN_PROGRESS，rev53 计量通过；用户改为普通富文本模拟角标，引用块进度条本地关联回归通过，待真机 | 普通富文本独立尾注，任务峰值由真实模型调用及本地 32 KiB 限制统计，缺失上限不猜测；无模型调用只显示署名；检查点恢复、跨任务隔离及 PC/移动端验收 |
| P1 | IM-06 Agent Runtime 动态执行表态 | IN_PROGRESS，本地全量 1220/51、收尾定向 17 通过 | 私聊自然请求原消息一处展示真实运行节点，统一 3 秒四帧可配置动画；无额外进度卡、失败不影响业务、并发不串、等待/中断/取消/投递终态止转，真实手机/桌面待验 |
| P1 | REL-01 发布准备 | IN_PROGRESS，revision 52 发布、服务就绪及 smoke 核实；回退演练及真机剩余项待验 | 新旧载荷兼容、无混合消费和回退演练，客户端验收单列 |
| 依赖 | CAP-02 知识库与组织数据源 | TODO | 核实空间归属与角色权威字段后独立排期，不以能力限制提示替代业务验收 |

代码改动覆盖回复关系、检查点重放、已交付纯插话后的文档查询焦点、待决任务咨询、多任务签名选择卡、文档范围与展示元数据及能力说明。显式知识库范围缺少可信定位时说明限制并保留原词，下一轮指定文件夹可继续。旧会话缺少关系标记时不穿透；文档编号仍限最近连续交付的结果。新文档元数据保存在旧 Worker 忽略的会话顶层字段，旧检查点证据键沿用原算法。最终全量 `1192 passed / 51 skipped / 0 failed`，包含临时 PostgreSQL 测试。旧 Worker 不理解待决期间的新回复分支，发布仍需隔离混合消费者。已发布 rev51，真机验收待续。

18:17–18:18 续接：只读确认 eureka-dev/eureka-v2 revision 51，API/Bot/Worker 使用相同镜像摘要 `0abefe5b352f…`，Worker/Bot Recreate，四个 Pod Ready、0 重启。钉钉 Eureka 单聊发送「你认识我吗？」，客户端显示收到及个人授权邀请（5 分钟有效，富文本链接），尚未进入已授权对话验收。需用户完成授权后复验原问及 DP-01–03、TS-01、CAP-01；本次未修改集群、未执行真实业务写入。

18:21–18:31 本人完成授权，身份自动续跑；真机发现全能力+文档焦点的初始请求超出 32 KiB，致谢被错误兜底、下一轮重新索要关键词；待决内能力插话正常，但独立查人混入原任务。实际选人卡一次提交、富文本投递、部门总监限制通过。测试查询已取消。见[脱敏真机验收](evidence/E-005/live-2026-12-23-r51.md)。本地修订动态披露与 typed 超限、待决路由优先级及日志；最终全量 1194 passed / 51 skipped / 0 failed，定向 60+6 项通过，Helm lint 通过；尚未发布修订。

19:00–19:10 rev52 发布与复验：原 P0 典型路径及独立路由通过，长对话 resume_question / resume_interrupted 超预算、选择卡及 DP-03 尚未验收。详见[rev52 真机记录](evidence/E-005/live-2026-12-23-r52.md)。

17:17 只读核对测试环境 `kubernetes-admin@kubernetes / eureka-dev / eureka-v2`，revision 50 仍在运行，API、Bot、Worker 使用相同旧镜像摘要 `5840d7b8a1da…`，Worker 为 2 个就绪副本。`make lint` 通过。当前提交 `70f0d6e` 未构建或推送镜像，未执行服务端预演、发布或客户端验收。

<a id="rev50-review"></a>
## 2026-12-23 · revision 50 真机反馈分析 · IN_PROGRESS

以下是 revision 50 的原始问题分析，后续本地修复进度见上节。测试环境脱敏日志显示 09:53 文档检索返回 30 项 partial，09:54 首步 ask_user_question，09:51、09:52、09:59 初始决策无工具并发送 help_v1。无法据此确认模型原文或具体解析失败类型。真机复验待执行。

- P0 C09 / MEM-04。覆盖完整、部分及零命中后缩小范围，继承查询词，确认知识库范围与归属，不得扩至全局或沿用旧列表编号。切换话题、撤权、重置后不得误用引用。
- P0 CHAT-01 / CONTACT-DETAIL。致谢、身份问答、本人部门角色分别响应，能力不足给出具体限制。区分本人和此前联系人、直属主管和部门负责人及总监。记录脱敏决策类型、解析和降级原因。
- P1 IM-04。只对已核验候选或明确业务选项发可恢复交互卡，验证点击续接。普通回复保留外部文本转义，受控文档标题可点击并带更新日期，合并覆盖与展示提示。PC、手机检查实际点击。
- 16:22 用户批准开发。**本地候选（全量 1177 passed / 51 skipped，定向 12 passed，兼容回归 4 passed）**：首轮 REPLY 兼容严格旧 JSON 与受控单层 fence，显式对话/能力/不可用类型，协议不合法有界修复并明确失败；非显式帮助不得用 HELP 兜底。C09 类型化查询范围/关键词修改，当前委托且最近已交付时继承条件，partial/no_match 保存条件但无可复用序号；文件夹权限由原 Gateway 重新核实。IM-04 原生富文本安全渲染真实文档标题链接和自然回复强调，程序核验偏好及可信候选走签名卡。无新增迁移或真实业务写入；部门总监仍是能力缺口，真实模型 benchmark 暂缓。
- 回退边界：新 Worker 兼容旧文本/旧会话，旧 Worker 不识别新回复封装和新参数；切换前确保无混合消费者，核对未完成任务、检查点及加密回复过期。
- 本地合成探针覆盖 _remember_read、parse_private_reply、_question、rich_reply、_detail_value。运行 `.venv/bin/python -m pytest -q tests/test_robot_replies.py -k rich_reply`，2 passed，仅验证旧转义约束。

## 2026-12-22 · MERGE-01 · 兼容迁移本地验证完成，发布挂起

将 `codex/merge-agent-loop@3811b4c` 合入本地 `agent-loop@3586b04`。采用 [合并决策](adr/DECISIONS.md#merge-01)，保留统一运行时、个人委托、日程与待办确认、视频会议及短期记忆。原分支进度见 [历史归档](WBS-archive.md)，当时的单员工真机证据不计入合并版验收。用 `git log --first-parent --merges -1 --format="%h %p %s"` 定位合并提交。

| 优先级 | 任务 | 状态和验收条件 |
|---|---|---|
| P0 | IM-04 非交互富文本与自然对话 | IN_PROGRESS（本地全量 1165 passed / 51 skipped；定向 16 passed；Helm lint 通过）；原生 Markdown 默认发送普通聊天/只读结果/通知，互动卡仅用于明确操作，AI 署名采用独立斜体行；核验昵称与实际准入能力注入且不混淆授权身份；真机验证待发布。无 DB 迁移。 |
| P0 | IM-03 问候、帮助卡和 AI 署名辅助层 | IN_PROGRESS（本地全量 1159 passed / 51 skipped；后续呈现补充定向 84 passed）；已授权问候保持普通文本，帮助文案场景化，富文本卡片使用小号灰色独立署名，普通文本无原生副标题故保留紧凑署名；不改变权限、消息投递、写账本和表单回调。待真机验收。 |
| P0 | CAL-ATTENDEE-02 参会人消歧多轮续接 | IN_PROGRESS（真机 20:17 暴露，本地全量 1156 passed / 51 skipped）；Gateway 返回结构化选人，私聊待补充任务绑定准确会议、操作及当前委托，完整姓名/部门/编号/原卡选择需恢复原任务并再确认；不可将选人视为写入确认。 |
| P0 | CAL-ATTENDEE / CONTACT-DETAIL 参会人增删、联系人详情 | IN_PROGRESS（本地全量 1150 passed / 51 skipped；另新增同任务查人后读取详情定向 1 passed）；复用现有确认账本、个人委托、单个会议及全量参会人回查；联系人唯一身份与字段级可见性，部门负责人/总监无明确权威字段时不返回推断结果。真机待验，见 [验收记录](evidence/E-005/calendar-participants-contact-details.md)。 |
| P0 | MEM-04 已回查写入和联系人短期续接 | IN_PROGRESS（本地 387 passed / 6 skipped，最新定向 7 passed）。修复文本选人模板、已建会议写入结果引用和能力缺口反馈；仍需真机验证。已创建会议追加参会人、电话号码查询已作为单独能力本地接入，待真机验收。 |
| P0 | IM-02 确认卡首次点击回执 | IN_PROGRESS（本地相关回归 244 passed / 3 skipped）。真机首次 confirmed、重复 already_confirmed、随后 VERIFIED；确认提交后立即 ACK、后台安全刷新卡片，终态 Outbox 不变。待真机单次确认验收。 |
| P0 | CHAT-02 帮助卡片回调与问候回归 | IN_PROGRESS（本地修复通过）。实测 API 回调缺少问题加密组件；model.askEnabled 且确认卡启用时 API 独立注入问题密钥引用，不开启群交互；保留未授权引导与显式 /welcome。revision 48 已发布，两种查询按钮真机返回 query_queued，客户端最终展示和问候待单独核实。 |
| P0 | CHAT-01 对话决策与自然回复 | IN_PROGRESS（本地实现和模拟验收通过）。新增 REPLY、统一提示词、有效短期对话续接、日程概览首样板；真实模型路由及钉钉验收待进行。其他领域证据综述待评估，见 [验收记录](evidence/E-005/chat-01-conversation.md)。 |
| P0 | MERGE-01 兼容迁移与回归 | DONE（本地范围）。`0054_conversation_memory` 至 `0064_legacy_clear_history` 的数据、权限、失败回滚、备份恢复及并发重试均通过隔离验收。按用户要求暂缓发布。 |
| P0 | MSG-01 单聊历史 | 已拒绝未指定群的“的”加发送人占位搜索，并补充工具说明。仍需验证单聊解析、完整分页和澄清，不得声称已支持完整历史。 |
| P0 | E-004 / MEM-03A | 两名员工隔离、撤权、确认卡换版并发、投递失败恢复和重启续接待验。沿用现有选人卡和确认卡用例。 |
| P1 | R3 / C18–C21 | 复验群消息到文档的取证范围、视频会议引用、跨话题编号、选人和草稿修改。 |

### 本地验证

- `python -m pytest --collect-only -q` 收集 1128 项。非 PostgreSQL 选集通过 654 项，另有 3 项不依赖数据库的文档、消息引用和写入状态测试通过。新增 `tests/test_merge_scope.py` 14 项覆盖回放、日期、范围、错误命中和迁移图。两项日程测试按已有的组织者改期和独立批量工具契约修正，保留开关与参会人保护断言。
- 当前虚拟环境缺少 pypdf。该选集临时使用本机已有的 6.9.2，未修改依赖锁。受本地共享内存和端口权限限制，未验证 PostgreSQL、真实进程监听和完整回归。FastAPI TestClient 检查 live、ready 返回 200，内部任务路径 404。
- 代码统计和质量报告脚本可运行。未执行部署、生产数据库变更或钉钉读写。历史开发记录和待验证项如下。
- MERGE-02 本地对照（`check-eureka.sh`，112 项）修复完成：**62 passed / 50 skipped / 0 failed**。50 项旧流程测试按用户确认标为 obsolete skip（统一 Loop 重构 d1483be 已删除对应旧流程），原因在各测试 `pytest.skip` 与 [HANDOFF](HANDOFF.md)。

### 发布核查

- 发布候选 `a7f2e50`，镜像 `20261222-a7f2`，digest `sha256:1d19e0ba75d0e1c6f28690a510b53a046f679d47b385c20ab6a1a6c9bdbb34ae`。发布记录为全量 1081 passed / 51 skipped、Helm lint 通过、镜像已推送。以本机推送记录和失败 Job 的镜像引用交叉核对 digest。
- `kubernetes-admin@kubernetes` / `eureka-dev` / `eureka-v2`。Helm revision 40 的 pre-upgrade Job 报 `Can't locate revision identified by '0054_conversation_memory'`，发布流程未进入 smoke。经 `helm history` 确认 revision 41 已回滚至 revision 39。经 `kubectl get deployments` 核对旧镜像的 API 1/1、Bot 1/1、Worker 2/2 Ready。
- 旧链文件在合并前的 `3586b04` 中存在，失败候选的 `alembic heads` 输出 `0063_ops_admin`。用 `3586b04` 的真实迁移在本地独立 PostgreSQL 建库，并加入合成清除事件及回复。候选复现同一错误。临时补回旧文件后 `upgrade head` 因双头失败，`upgrade heads` 因旧 `clear_memory` 事件触发约束失败。隔离库确认事务回滚，版本和旧事件保留。

### 兼容迁移验收

- 变更包括 [发布迁移入口](../migrations/upgrade.py)、[原发布脚本](../migrations/legacy_versions/0054_conversation_memory.py)、[0064](../migrations/versions/0064_legacy_clear_history.py)、Helm 迁移 Job、清除边界和 PostgreSQL 集成用例。迁移与授权同一事务提交。原发布脚本与 `3586b04` 的 Git blob 一致。统一链单一 head 为 0064。
- 在隔离 PostgreSQL 用原始 Git 历史建库后补入合成历史，再执行升级。清除标记改名，任务状态、原回执及回查调度字段保留。清除前及同一时刻的上下文被拦截，清除后的同单聊和其他单聊仍可继续。两个并发迁移请求均成功收敛。运行角色可读新投影并复用回复，禁止修改清除历史或执行 DDL。
- 用缺失运行角色模拟授权阶段失败，事务保留旧 revision、清除事件、回执和旧短期密文。使用 `pg_dump` 与 `pg_restore` 将升级前备份恢复到独立数据库，核对 0054 revision、清除历史、原回执和旧授权。升级成功时旧短期会话密文不迁入统一投影。正式环境回滚边界见 [ADR](adr/DECISIONS.md#0054-兼容迁移)。
- `make test` 使用锁定依赖，全量 **1082 passed / 51 skipped**。旧库迁移、部署钩子、统一链与记忆定向复跑 **47 passed**。使用合成镜像引用执行 Helm lint 通过。改动保留在工作树，按用户要求未重发、未连接目标数据库、未执行钉钉真机验证。

### eureka-dev revision 41 真机验收

- 旧版单聊验证通过本人委托、日程、视频会议日期过滤的空结果、精确找群、联系人及日程跨轮追问。待办取数成功，返回 5 条，未满足最多 3 条的要求。
- 群消息工具已执行，但丢失了用户明确指定的关键词。文档自然语言与 `/ask` 均返回帮助，运行进程缺少文档端点变量。候选版本及写入验收仍待授权环境和资源。见 [真机证据](evidence/E-005/live-2026-12-22-r41.md)。

### E-005 / C08、C09、C14 · 真机问题本地修复

- **C08 单聊查群消息**。当前分支已有结果范围复核，但比较基准是模型提议的关键词。统一循环在执行首轮和续搜前，绑定「包含」「关键词」等标记后的引号原词，分开处理群名及检索词。有多个显式原词时，仅接受其中一个作为本次关键词。模型误用群名片段时，PostgreSQL 集成测试仍以用户原词和原群查询。
- **C14 待办**。当前分支已能按覆盖情况显示数量，展示仍固定为 15 条以内。新增模型展示参数，显式条数由服务端约束。完整分页按筛选后的去重条目计总数，部分查询只报已查到的数量。展示上限不影响分页，AI 卡片及加密 Outbox 使用同一格式，短期引用仅保留已展示的条目。集成测试五条待办，要求最多三条标题时两种交付均展示总数 5 和三条标题。
- **C09 文档**。旧环境仅引用旧键名，实际进程未加载文档端点，且当前仓库已退役原 `/find-doc` 实现。恢复该命令作为统一只读 Loop 的确定性搜索入口，复用自然语言和 `/ask` 的 DWS Doc MCP 准入。测试模拟覆盖 Secret 可配置端点、授权执行、开关关闭零上游调用及可见提示。Helm 本地渲染验证 `EUREKA_DWS_MCP_DOC_SEARCH_ENABLED`、可选 Secret 键 `EUREKA_DWS_MCP_DOC_URL` 和遗漏依赖时失败。见 [文档入口及配置](message-processing-architecture.md#5-其他入站路由)。
- `make test` 按锁定依赖全量通过 **1088 passed / 51 skipped**，Helm lint 和文档开关正反渲染通过。改动保留在 `agent-loop@a7f2e50` 工作树，没有新增迁移或外部依赖。按用户要求暂不重发，端点的现网授权和三项真机复验仍待验证。

### eureka-dev revision 42 发布故障

- `1e48c66` 对应已推送镜像 `20261222-1e48`，digest `sha256:35ed003b9a45e2bbf183ce3cd00b3a305e5e7ac8bffd55f760bbeacb4d233f4f`。集群事件确认 16:01:06 迁移 Job 完成。应用阶段超时，Helm revision 43 回滚至 revision 41 的镜像。首轮应用 rollout 超时的直接原因未确认。
- 当前 API、Bot 均 1/1 Ready，API live 与 ready 返回 200。两个 Worker 使用旧镜像，均因启动时清理缺失的 `eureka_secrets.conversation_turns` 而 CrashLoopBackOff。运行账号只读核对库目录，`session_turns`、`agent_goals` 和统一清除约束存在，`conversation_turns` 已移除。运行账号不能读取 `alembic_version`。核查时没有排队、运行或等待确认的任务。
- 只读核查使用 `helm history`、`helm get values`、`kubectl get`、Worker 上轮日志和 API 的数据库只读会话。待授权后恢复与统一库相容的工作负载。revision 42 的 Doc MCP 搜索开关关闭，恢复服务和核验文档准入需要各自取证。
- 对 `20261222-1e48` 执行服务器端预演，使用 `--reset-then-reuse-values` 合并现有值与新 Chart 默认值。预演三类 Deployment 均指向同一候选 digest。实际部署和联调未执行。

### eureka-dev revision 44 恢复与人工复验

- 服务恢复已完成。获授权对 `kubernetes-admin@kubernetes` 的 `eureka-dev/eureka-v2` 执行 `helm upgrade`，复用已推送的 `20261222-1e48`，启用 rollout 前迁移。迁移与授权 Job 成功，数据库保留统一迁移链。
- `kubectl rollout status` 验证 API 1/1、Bot 1/1、Worker 2/2 Ready，四个 Pod 重启数均为 0。`make smoke KUBE_CONTEXT=kubernetes-admin@kubernetes NAMESPACE=eureka-dev RELEASE_NAME=eureka-v2` 的 live 和 ready 检查通过。
- 钉钉单聊收到 `/whoami` 的个人授权提示和日程请求的授权入口。用户确认个人授权、日程、待办条数及总数、群消息关键词和文档关闭提示人工核验通过。revision 44 的 `dwsMcp.docSearchEnabled=false`。后续 eureka-dev 部署默认加载集成配置并启用文档搜索，真实检索待重新部署后核验。

### C09 文档搜索 revision 45 真机复验

- 用户截图显示自然语言查询中断。Helm revision 45 已启用 Doc MCP、DWS 与 Ask。脱敏 Worker 日志显示文档工具返回 `partial` 与 30 条候选，后续审查报 `missing_evidence`。文档真实可见结果交付未通过，待核验分页结束条件及部分结果交付。

- **本地修复，待人工复验**。单一文档搜索目标有可见候选时，复用现有部分结果回复直接交付，保留已查到的文档与覆盖范围提示。该信号不作为完整证据。使用隔离 PostgreSQL 复现三页 30 条仍有下一页，验证 AI 卡片和 Outbox 备用交付，定向 114 passed / 3 skipped，全量 1090 passed / 51 skipped。

## E-OPS-001 · 运维台和回归库 · IN_PROGRESS

- Alpha 分类统计与分步诊断已发布。35 项定向测试通过。线上复核 9 条历史问候均已排除，截图案例归类为正常问候。实际能力咨询、不同异常分支的真人验收待补。部署、回滚和未验证范围见 [统计分类验收](evidence/E-OPS-001/alpha-outcomes.md)。提交可通过 git log --grep="classify onboarding" 定位。

- Alpha 失败诊断已发布，线上 OA 真人页面待验。通过 migrations/versions/0067_ops_failure_facts.py 和 deploy/ops-review-grants.sql 预建只读视图，不变更业务迁移版本。ops/admin.py、reviews.py 和 web/admin/src 下的 diagnosis、main、types、conversations 展示失败码、投递结果和原问题入口。pytest tests/test_ops_oa.py tests/test_ops_admin.py 共 10 项通过。前端构建和 Chrome 模拟失败链路跳转通过。只读复核用户样例为 Unsupported，帮助卡已送达，无法确认历史具体分支。
- kubernetes-admin@kubernetes / alpha-eureka-dev 仅滚动更新 alpha-ops-oa，镜像摘要 afca4af60c98，rollout 成功。首页首次检查超时，复测和新版脚本 200，匿名总览和链路 401。业务 Pod 未变。回退可核对部署后使用 rollout undo deployment/alpha-ops-oa 恢复 031f16a8d28c，保留视图。提交见 git log --grep="explain failures"。

- Alpha 采集归属与执行版本修复已发布。复算 609 条任务，589 条早于首条采集请求，9 条为采集期回调或续办，11 条为采集期用户消息，其中 4 条有提问与回复，另 7 条有写入子任务投递记录。发布后首次抽样 2 条真实消息问答均有记录，含 1 条确认卡。见 [采集与版本验收](evidence/E-OPS-001/alpha-turns.md)。更多写入终态、回调组合待验。

- 阶段三、四已部署 Alpha，真实钉钉侧栏人工验收待完成。见 [对话中心与问题中心验证记录](evidence/E-OPS-001/alpha-reviews.md)。本次只发布独立运维服务，保留现有回调与业务部署。采集存在缺口，缺少正文时不推断结果。提交可用 git log --grep="Alpha conversation review" 定位。

- Alpha 用户姓名展示（IN_PROGRESS，待钉钉页面确认）。ops/collector、oa、admin、web/admin、deploy/alpha-ops-oa.yaml 和 tests/test_ops_oa.py 已更新。仅 OA 白名单成员参与姓名匹配，目录失败回退短编号。pytest tests/test_ops_oa.py tests/test_ops_admin.py 共 8 项通过，npm run build 通过。kubernetes-admin@kubernetes / alpha-eureka-dev 仅更新 alpha-ops-oa，镜像摘要 7a1e841b692e，rollout 成功。Pod 内只读验证匹配 1/1，公网匿名请求用户接口返回 401。无迁移，回滚用 kubectl rollout undo deployment/alpha-ops-oa 在同一命名空间恢复上一版本。提交见 git log --grep="show roster names"。

- Alpha OA 独立入口已发布，真人免登待确认。见 [运维说明](ops-admin.md)。独立镜像摘要 166641ba06ed，部署文件 deploy/alpha-ops-oa.yaml。未更新业务镜像、库和原回调。白名单使用安装 Secret 中原有三人名单，允许同等审阅并记录身份假名。
- pytest -q tests/test_ops_oa.py tests/test_ops_admin.py 7 通过，npm run build 通过。Nginx 独立配置 nginx -t、服务端预检、挂载比对与热加载通过。变更前后两条 Alpha 精确回调无参数 GET 均为 400 / 404，不等同于真实卡片或授权执行。公网 8443 首页和脚本 200，五个匿名数据接口 401，无 Basic 挑战，错误来源 403。初版钉钉侧边栏取码失败，已增加兼容调用和独立网页登录，Chrome 实测跳转到钉钉登录页，未代用户确认。回滚先运行 scripts/ops_edge.py rollback 撤回独立入口，不重启业务 Pod。

- 2026-12-22 Alpha 阶段一已部署，阶段二采集已启用，真实对话验收待完成。应用 9fc6df1，Helm revision 84。脱敏证据、部署变化和回滚说明见 [Alpha 验证](evidence/E-OPS-001/alpha-84.md)。不代表生产准入或正式 Benchmark 已完成。

- 阶段一、二在当前合并分支实现。0063/0064 仅新增运维对象。业务视图复用任务和投递状态，独立采集会话输入、工具、观察与回复，审阅单独授权。详见 docs/ops-admin.md。Alpha 限本次批准的安装。未迁移 eureka-dev。
- 定向 pytest 20 通过（含 PostgreSQL、权限、有效期、单群聊、多工具开关和满队列）。前端生产构建通过。额外旧用例 test_e005_three_way_calendar_todo_comparison 在本分支和独立 3811b4c 上均因 conditional_todo.read_calendar_range 已移除而失败。没有把合成测试视作钉钉客户端验收。

- 隔离分支：`codex/eureka-ops-admin`，基于 `714af9e`；React/Vite 界面、同源只读接口、独立统计 schema 和二元评测 CLI。默认关闭；部署/回滚和统计口径见 [运维说明](ops-admin.md)。
- 本地：npm 生产构建、Chromium + FastAPI + 合成 PostgreSQL 数据冒烟、Helm lint 和开关渲染通过。回归选集 275 通过，另有 47 项失败与原基线失败项完全相同；没有把选集报告为全绿。
- 未部署，无真实钉钉证据。待在获批 alpha 环境配权限、接入真实客户端 Runner，并执行采集关／开／堵塞对照。完整客户端套件与本地契约范围分开。

## 2026-12-18 · E-005 / E-011 · C08 / C15 消息引用转待办与日期 · IN_PROGRESS

- 12 月 17 日脱敏定位。全局检索成功后重复搜索触发 already_satisfied，后续引用又沿用旧目标拦截创建提案，未执行写入。无法通过此记录断定其他历史待办的实际截止字段。
- 提交 89176d7、1c792dd。agent 的 planner、goal_policy 和 tasks 的 agent_execution、agent_model_steps 对同参数重复检索核对证据，message_context、model_query 保存唯一群命中的回查引用。domain_tools 和目标校验比对逐项截止时间。对已展示的消息直接规划待办并保留回查。无新依赖或迁移。
- 本地 python -m pytest tests/test_dws_messages_postgres.py tests/test_unified_agent_loop_postgres.py tests/test_deferred_tools.py -k "previous_message_to_todo or live_shape or semantic or repair or deferred_tools or resume_calendar_and_undone or global_reference_requires" 通过 48 项。补充规划说明后对第一和第三个文件用 -k "global_date or test_deferred_tools or group_all" 复测 19 项通过。PostgreSQL 配合模拟模型和钉钉，覆盖漏日期修复、群与消息绑定、撤权拒绝、确认后续查、恢复去重。未跑全量。
- docker buildx build 基于版本 69 镜像覆盖 Git 归档 src，离线导入后推送。确认无有效在途目标，在 kubernetes-admin@kubernetes 的 alpha-eureka-dev 使用 helm upgrade --reuse-values --atomic 发布 alpha-eureka-v2 70、71。最终镜像 sha256:00ec0bdf191f6cc2c3839d9644929f610fdb5cda7dfc5f177cac2384837e171b，API、Bot、Worker 均 Ready，live 和 ready 正常。回滚先排空 in-flight，再恢复 70（仅撤回规划提示）或 69（撤回本轮发布）。
- 版本 70 的合成请求出现冗余搜索规划。版本 71 使用 kubectl exec 在 Worker 中用 ChatPlanner.from_env 及合成 ConversationContext 调用真实模型，模拟 12 月 17 日引用 16 日消息的次日晚六点事项。仅声明 todo_write，选择 propose_todo_from_previous_message，绑定原 M 引用，时间值与 2026-12-17T18:00:00+08:00 一致。未调用真实办公工具。仍待钉钉端到端确认卡、写入及回查验收，历史数据未修改。

## 2026-12-16 · E-005 / E-008 · C03 / C09 / C10 文件夹检索与卡片失败提示 · IN_PROGRESS

- 测试环境曾出现搜索命中一项、读取返回 `unavailable`、卡片记录 `ACCEPTED` 但客户端空白。历史日志无法确认上游失败阶段或客户端实际渲染原因。
- 本地修改模型工具、领域提示、Agent Loop、文档网关、DWS 错误分类及回复格式。指定目录先核实再列出直接子项，文件名匹配或受限正文命中才返回。处理同名、部分结果和撤权。卡片正常展示业务错误，最终更新明确失败时沿用文本 Outbox，未知投递不重复发送。
- 本地 `.venv/Scripts/python.exe -m pytest tests/test_ai_card_stream.py tests/test_dws_docs_postgres.py -k "robot_replies_ai_card_streaming or reporter_handles_failures or final_update or folder_scoped or folder_refuses or doc_failure_stage" -q` 7 项通过。PostgreSQL、模拟模型与模拟钉钉覆盖目录外排除、正文匹配、未读完提示、拒绝歧义与越权、卡片状态及文本投递。未全量回归。
- 未部署或真机验收。待验证团队文件夹能否被上游按名称召回、模型选择和钉钉失败提示显示。无迁移和新依赖，获准后更新 Worker，回滚恢复旧镜像。提交见 `fix: 限定文件夹检索并修复文档读取失败时的卡片回复`。

## 2026-12-16 · E-005 / E-008 / E-010 私聊统一短期上下文 · IN_PROGRESS

- 本地实现。新增 `agent/conversation.py` 和迁移 `0058_pending_resume`。更新私聊规划、工具披露、Agent Loop、会话与追问存储、群消息凭据与详情读取、待办筛选。三处规划使用同一份有界历史，模型可暂离任务、显式切换、追问选择或取消。新请求保留旧任务，服务端只允许一个后续收件任务消费同一追问。设计、期限和限制见 ADR 同日条目。
- 本机使用 `.venv/Scripts/python.exe -m pytest -q --tb=short`，以合成数据运行 PostgreSQL、Alembic 升降级和模拟模型、网关。没有全量回归。证据为以下可复跑用例。
  - `tests/test_unified_agent_loop_postgres.py tests/test_session_memory.py -k "suspended_tasks or explicit_document_handle or expiry_during_model or deferred_tools_end_to_end"` 在组合验证中通过。覆盖插入新查询后继续会议、两任务切换和选择、定向取消、隔轮文档、异会话和过期、领域解锁。
  - 旧消息测试先因模拟模型反复调用已绑定群的搜索、摘要夹具未标识分类而失败。按 Loop 补齐结束读取和下一轮提议动作，并按实际摘要展示顺序验证。最终 `tests/test_dws_messages_postgres.py tests/test_unified_agent_loop_postgres.py -k "unread_to_group_summary or (previous_message_to_todo and (different_message or numbered_summary or different_chat))"` 4 项通过。只向已有详情网关请求选中 ID，过滤无关结果，跨私聊或回查不符不生成待办。
  - `tests/test_session_memory.py -k reference_scope_is_narrowed` 1 项通过。引用按已准入工具限定类型，禁止传入其他群覆盖历史消息范围。另已定向执行姓名纠正、会议恢复与取消、双区压缩用例。未覆盖所有日程及待办修改组合。
- 未部署，未进行真实模型、钉钉客户端或业务写入验收。短期历史 60 分钟，任务 30 分钟，消息精确回查沿用 5 分钟凭据。待验证实际模型的任务选择与指代消歧。发布需授权，先升级至 0058 再切换 Worker，避免混跑。回滚前排空在途任务并等待挂起问题过期，再恢复旧镜像，必要时经批准降至 0057。提交见当前分支 `feat: 统一私聊短期上下文和可信引用，支持多任务挂起续办`。

## 2026-12-14 · E-008 / C08 / C16 消息搜索排除机器人单聊

本地修复 DONE，真机复验待部署。Gateway 传递当前私聊标识，DWS 消息适配器在去重后、发送人过滤和计数前排除整个 Eureka 单聊，Agent 恢复旧检查点时复核。群聊沿用逐条排除触发问句和机器人回复的规则。34 项单元测试和 116 项 PostgreSQL 集成测试通过，详见[检索证据](evidence/E-008/c08-message-search.md)。未部署、未修改数据库结构。通过 `git log -1 --grep="E-008 排除 Eureka 单聊搜索结果"` 查找修复提交，需要回退时可还原该提交。

## 2026-12-14 · E-005 / E-008 / E-009 / E-012 合并验收

本地合并 DONE。完整回归 873 项通过，分两批按测试节点核对。并发队列准备超时后独立复测通过，64 个独立事件无重复发送或错发。基线为 `codex/pre-agent-loop` 的 `c52f629`，合入 `origin/agent-loop` 的 `94653a7`。分支 `codex/merge-agent-loop`。范围、功能对应、测试记录、迁移与回滚见 [本地合并验收](evidence/E-005/merge-agent-loop.md)。未部署，未进行真实钉钉操作。历史远端验收和下表状态均属于原分支，不能据此判定合并版本已通过线上验收。

## 原 agent-loop 执行计划（2026-12-12，agent-loop @ 9066a57）

目标是让同一员工的目标可以驱动跨工具取证、决策与可靠执行。以下 R1–R5 为当前执行顺序和里程碑；旧 E 编号继续定位证据，历史 M0–M4 与工作日估算退出排期。状态按本行退出条件判定。

| 任务与优先级 | 状态与依赖 | 退出条件 |
|---|---|---|
| R1 效果评测基线 · P0 | DONE（本地基线）；真实对照归 R3 | 冻结同题不同观察的样本、留出集及预期；按现版单步、固定、限界模式复现可比较基线，记录逐题终态、来源和调用；真实模型或工具缺口单列。审批前可用合成数据完成本地基线。 |
| R2 统一决策与执行契约 · P0 | IN_PROGRESS；本地候选完整回归 698 项通过，跨版本混跑与在途回滚待验 | 走正常 Worker 入口，让群只读的直接、固定和模型决策复用 State、Decision、Observation 与静态 Handler。固定决定无需构造模型响应。相同输入与授权下保留旧回复及别名，旧检查点、撤权、接手、预算耗尽与开关回退都有集成证据。 |
| R3 群消息→文档只读组合 · P0 | TODO（真机组合验收暂缓）；恢复时需文档节点权限、正文入口及群测试线索。单员工群查询已通过 | 同一个自然语言目标在群内证据充足时直接答，只有文档线索时才查找和读取获准文档，冲突时分别引用；歧义则澄清，拒绝或缺页则如实收尾。记录同一 trace 的两类工具、来源、恢复和客户端回复。真实留出题相对固定流程有新增正确办成且净办成率提升，准确率无下降、成本和延迟在事先冻结的上限内，才扩大动态模式。无净收益则记录结论并保留固定路径。 |
| R4 其他场景迁移与可靠性 · P1 | TODO；日历和待办沿用固定路径，动态迁移待 R3 真实收益结论 | 日历、待办先读后写；两名员工并发各取本人结果；经允许的测试会议上重复点击及 Worker 重启仅改期一次，撤权后旧卡拒绝，另一员工仍可用。结果由账本、回查和原卡核对。 |
| R5 有限试点 · P2 | TODO；依赖 R3 通过范围及 R4 相应能力通过 | 对批准的用户和能力执行发布前回归、部署 smoke、回滚与恢复核验，记录效果、监控和交接；未通过的能力保持原准入范围。 |

### 2026-12-12 R1 本地复现与 R2 检查点切片

- R1 本地 DONE。基线运行在 9066a57 的业务代码上，两项 PostgreSQL 对照测试通过。登记 4 道开发题、4 道留出题和固定评分口径。真实计价和单聊配对验收归 R3。[逐题结果](evidence/E-005/comparison-cases.md)
- R2 IN_PROGRESS。固定群消息、文档和条件待办路径复用同一检查点入口，保存工具 ID 与校验过的参数，恢复兼容旧 tool_calls 记录。当前切片定向验证 94 项通过，单独运行含新恢复测试的检查点模块 14 项通过。无数据库迁移。本地工作树，部署前须验证混跑与回滚对在途新格式检查点的处理。统一状态、观察、Handler 和通用 Loop 待续。

- R2 有界读执行 IN_PROGRESS。普通 Worker 的带检查点群搜索已共用 AgentState、AgentDecision、Observation 与按工具 ID 分派的执行循环，覆盖单步、固定续搜和模型续搜。沿用群、日期、原委托及观察检查点，记录止步原因。完整群搜索与检查点定向测试首轮 60 项通过；增加停机原因、重复动作、未注册动作及第二个模拟 Handler 后，25 项定向测试通过（264 项未选）。当前真实 Worker 仅注册群搜索，统一模型决策和文档 Handler 接入待续。无数据库迁移，本地工作树。

- R2 统一续步决策 IN_PROGRESS。群续搜和条件待办通过同一个 DecisionContext 与模型读工具选择入口，候选由服务端提供，群、发送者和日期的校验仍由群 Handler 执行。现有路径沿用两步预算。检查点新增显式三步预算入口，要求前一步已有持久化决策；文档搜索与正文观察可按实际步骤编号落盘。相关 PostgreSQL 与本地定向套件 101 项通过，补充模型多候选准入和第三步边界用例后两个单测模块 21 项通过。当前没有正常入口启用三步或跨域组合，R3 尚待接入与验收。无数据库迁移，未部署。

- R3 群消息到文档候选 IN_PROGRESS。正常 Worker 入口接入注册 Handler，在明确启用组合只读、群搜索循环，且同员工同时获得群消息、文档试点和正文通道准入时可选择文档检索与读取。节点来自本次完整的唯一文档候选，正文前与投递时复核权限，组合投递还复核群能力名单。执行记录关联原 trace_id。定向 PostgreSQL 与单测 102 项通过，最后收紧群范围后 6 项组合入口用例通过，Helm lint 通过。现有开关默认关闭，无数据库迁移，未部署。候选尚缺完整留出集、非预设组合、故障接手及真实同题成本对照。

- R2/R3 恢复与泛化 IN_PROGRESS。正常入口在文档搜索或正文观察后暂停，独立连接接手复用已提交的结果，模型和 Gateway 各步均只调用一次。已派发但无观察的文档检索不重发；撤权后不读正文；更换工作区或关闭开关时只交付原群结果。另用同一组合执行器与真实 Planner 参数校验，验证文档观察可选择通讯录 Handler，外部动作使用夹具。定向 19 项通过（46 项未选）。H04 的姓名加工号消歧仍待真实能力验证。无迁移、无发布。

- R3 合成配对初测 IN_PROGRESS。四题在真实 Worker 和 PostgreSQL 上对照三路，固定群内、固定跨工具、动态办成数分别为 1、3、3。动态 H01 取得冲突双方出处，缺少矛盾判定，按冻结口径计失败。固定跨工具使用评测夹具规则并沿用权限与 Handler，生产代码未添加这条流程。试点放量依据仍缺真机、成本预算及完整留出题。[逐题结果](evidence/E-005/comparison-cases.md)

- R3 证据冲突比对 IN_PROGRESS。默认关闭的第四步专用于比较两份完整观察，只允许报告双方原文，经逐段核对后呈现固定冲突提示。决策绑定原凭证、工作区和证据摘要；无合格引用继续呈现来源。四题扩展实验 4/4，三次调用基线 3/4，扩展多用 3 次模型调用，领域读取数相同。真实误报、延迟、成本与放量标准仍待验证。无迁移，未部署。

- R2/R3 Trace 取证 IN_PROGRESS。模型输出事件记录真实步骤编号，决策和观察检查点记录保存、重放和派发结果未知，替换 Worker 保留原 trace_id 并切换 run_id。新增 e005-trace-summary.py 从结构化日志汇总实际模型回执和工具派发、Token、平台受理延迟。四步 H01 夹具按原 trace 验证 4 次模型、3 次读取、7 个已保存决策或观察，重复日志不重复计费。含恢复与模型用量的定向验证 51 项通过。未部署，真人验收使用第 R3 项资源准入。

- R3 原群续查 IN_PROGRESS。组合模式的模型可在同群补查和知识库检索间选择，并可停止。群续查只接收关键词，服务端绑定原群、发送者和时间窗，合并证据去重，拒绝冲突的消息版本。R3、现有执行模式和群续查定向测试 22 项通过。改动前发布候选全量回归 675 项通过，两个 R3 开关四种组合的离线 Helm 渲染通过。未部署或开展真实访问。

- R2/R3 累计输入预算 IN_PROGRESS。模型回执中的输入 Token 随加密决策保存，固定决定记零；组合的下一次模型派发从原检查点累加，达到 12,000 或既有用量缺失时停止。单次返回跨限时丢弃其动作，供应商已产生的费用仍记录。组合、模型指标及检查点 57 项定向通过，包含 Worker 接手后的预算耗尽。通讯录候选契约目前只验证姓名，H04 工号唯一性待获准样本与接口能力证据。未部署。

- R3 正确收尾 IN_PROGRESS。群观察缺页且文档拒绝时，双权限投递路径保留原群资料并明确文档权限限制，省略文档节点、标题和正文；撤销整份委托仍拦截内容。D15、D16 加入配对，固定群内正确收尾 0/2，固定跨工具和动态均 2/2，动态各题多一次模型调用。组合与文档定向验证 65 项通过，扩展配对 6 项通过。尚未部署，H04 工号消歧与真实客户验收仍待证据。

- R3 H04 工号消歧候选 IN_PROGRESS。复用现有 DWS Contact MCP 按姓名枚举并核验详情，Gateway 可在候选详情上按预期工号逐字匹配。详情缺工号、组织或覆盖不完整时不判唯一，同工号多候选则澄清。工号仅用于服务端比对，不随查询发给通讯录服务，也不进入候选、回复或日志。通讯录、会议与个人委托集成 32 项通过。官方 CLI 文档支持工号检索后补部门详情，当前测试委托是否在现有批量详情接口返回可验证的工号仍待实测。本轮尚未从正常 Worker 启用文档→通讯录组合。

- R3 文档优先泛化 IN_PROGRESS。普通 Worker 可从文档搜索开始，复用群组合中的文档 Handler，再由同一决策器按正文观察选择通讯录。只在组合与证据比对开关均启用、正文通道及两类准入有效时运行；程序比对姓名与同一行中的原文工号后才查询，并在双准入下投递来源节点和部门，隐藏原工号。真实 Worker、PostgreSQL 与通讯录 HTTP 夹具测试 4 项通过，相关定向 106 项通过。实际 DWS 详情工号与真机业务收益仍待验收。无迁移或部署。

- R3 验收准备 IN_PROGRESS。用户确认测试集群恢复并提供批准的测试群、Eureka 单聊和知识库目录。候选 `3badcfa` 完整回归 695 项通过，Helm lint 及服务端预演通过，镜像 `20261212-3bad` 已发布至 eureka-dev revision 29；API、Bot 与两 Worker 均就绪，`make smoke` 成功。组合开关保持关闭，回滚目标 revision 28。真实模型合成探测 HTTP 200，返回群搜索工具，精确关键词评分未命中，实测 980 Token、997.4 ms。上线后只读预检显示有效委托 0、文档试点及正文通道未配置。测试文档节点已在批准目录回查，正文持续返回未就绪。客户端自动化未获工具批准，真实 Eureka 单聊待员工完成授权并实测。

- R3 资源范围 IN_PROGRESS。DWS 全量目录核对到批准测试位置并导入合成样本，回读确认两项预期事实。原创建的样本节点存在，正文仍未就绪，未纳入验收。测试群精确匹配单个内部群。组合候选新增固定群 ID 和文档节点白名单，群正文读取前核验 ID，知识库搜索只把获准命中交给节点权限核验及模型，正文和投递再复核。111 项定向测试、Helm lint 与 Secret 引用离线渲染通过。revision 29 有效委托仍为零，缺少适用于 Eureka 员工委托的正文服务入口；DWS 样本回读独立于 Eureka。新范围限制在本地，尚未部署。

- R3 真实模型观察探测 IN_PROGRESS。用 revision 29 的模型配置验证停止、文档检索、冲突判定及通讯录提参四类合成观察，4/4 严格命中，2367 Token，单次 HTTP 773–1978 ms。新增 OAuth 进度只读查询，过去两小时私聊授权请求、邀请受理、成功回调均为 0。模型探测不包含实际办公数据和 Eureka 客户端，未扩大试点。

- R3 同范围配对准备 IN_PROGRESS。试点开启时，现有固定群搜索也使用同一个获准群标识，回放及歧义结果均复核，避免固定与动态访问范围不同。资源限制候选全量回归 697 项通过，随后同范围路径定向 31 项通过。远端仍为 revision 29，最新预检授权请求与有效委托均为零，正文入口未配置。

- R3 真机样本准入 IN_PROGRESS。对指定群读取完整成员列表，按已认证 DWS 会话的同域人员标识核实：主测员工在群内，第二位员工未匹配，可作为非成员负向用例。未在群里添加成员或发送测试消息。已请求一条合成材料线索以连接原群和可回读文档；开发候选 `e589620` 已推送镜像并通过服务端预演，集群仍运行 revision 29。预检最近两小时无私聊授权请求或有效委托。

- R3 真机阻塞复核。revision 29 最近两小时私聊授权请求、成功回调与有效委托均为 0。按关键词限定批准群，完整 DWS 查询未命中已验证文档的合成线索。正文入口未配置。范围候选 `e589620` 已推送并预演，通过本地和合成观察的真实模型证据保留，等待真机条件变化。

- 12-13 R2 定向集成复核。当前候选通过 Runtime、群搜索、检查点与模型指标单测 45 项，以及普通 Worker 的群消息 PostgreSQL 集成 77 项。覆盖固定路径与模型路径、组合准入、续跑和停止行为。证据来自本地隔离数据库；未部署。本次未关闭 R2 的契约收敛验收。

- 12-13 R2 直接执行契约。无检查点的群消息单步入口也经过 AgentState、AgentDecision、授权后的搜索 Handler 和 Observation，预算为 1。原授权、范围校验和回复路径继续使用。Runtime、消息入口及 PostgreSQL 定向测试 87 项通过。无迁移，未部署。

- 12-13 R2 组合上下文契约。群→文档和文档→通讯录经同一 Context Builder，由各 Handler 投影观察字段；生成的上下文同时用于模型决策及续跑证据摘要。新增续步工具通过注册契约提供参数解析、观察与模型可见字段。普通 Worker 组合、配对及通讯录定向集成 31 项通过。无迁移，未部署。

- 12-13 R2 续步准入回归。文档观察后，模拟供应商返回了本轮未准入的文档正文工具。真实 Planner 解析拒绝该选择，Loop 保留首步观察并停止，没有执行第二个 Handler。与通讯录续步正例共用同一注册表。Runtime 模块 8 项通过，未部署。

- 12-13 R2 工具身份绑定。解析结果的工具 ID 必须与获准契约相同，拒绝解析器误绑定到其他 Handler。Runtime、执行策略和群消息 Worker PostgreSQL 定向共 93 项通过。未部署。

- 12-13 R2 兼容性复核。全量回归发现日历批量单项转单条提议依赖解析后工具 ID 的显式转换。严格绑定现仅用于只读续步，日历转换回归与只读准入共 18 项通过，修复后完整回归 698 项通过。ADR 已补充契约边界；未部署，版本混跑与回滚仍待核验。

- R2 版本边界预检。对比 Helm revision 29 的发布基线 `3badcfa`，候选的检查点读写与投递模块无差异。对现网测试 Worker 执行只读 `e005-preflight.py --r3`，可续跑检查点任务 0、待发文档负载 0，组合开关关闭。预检也报告当前有效委托 0；此前已完成的卢照旭真机证据保留，再测前复核有效委托。未执行混跑、发布或回滚。

- R2 双向接手本地验证。复用群查询暂停恢复夹具，用 git show 载入 revision 29 基线的群查询 Handler，与当前候选 Handler 在同一隔离数据库双向交接。模型决策落盘后和群观察落盘后各测两种方向，4 项通过。各次保留一次模型调用、一次群查询及原回复。仅替换群查询 Handler，使用当前 Worker 其余代码与合成响应；集群整镜像滚动和回退待验。

- R2 发布候选前置核对。当前工作树通过 Helm lint 和 diff 检查；发布 Makefile 要求镜像构建源为干净且与构建 SHA 一致的提交。当前改动仍在工作树，尚无可归因于本轮代码的镜像。待候选提交及镜像摘要确定后，在组合关闭条件下预演整镜像切换，再按批准的发布窗口核验混跑、单条在途群读恢复、回退与 smoke。

- R2 镜像预演。提交 `ced7f85` 生成并推送 linux/amd64 镜像 `20261213-ced7`，仓库摘要 `sha256:cc9b1a02c26386ddac6a1ed4fd966055aaa1287161a2ee31a03fc6a236a1d27a`。`eureka-dev` 的 Helm 服务端 dry-run 通过，API、Bot、Worker 均指向该摘要。预演后仍为 revision 29，未执行 rollout 或回滚。

- 12-13 R3 单员工实测进展。卢照旭的委托已入库并通过真实 DWS 身份核验，指定群样本关键词查询完成，返回 0 条。样本文档节点 API 在操作人解析成功后返回 403 AccessTokenPermissionDenied。下一步可独立验证卢的 Eureka 单聊群查询；跨工具正例需先修复准入并配置正文入口，郭翔宇侧另待授权。未部署新镜像或启用组合。 随后卢照旭报告真机收到 7.1 秒零命中卡片，同一 Trace 核实真实模型两次选择群搜索并记录空观察，卡片投递获受理。单账号自然语言群查询已通过，组合和同题对照待验。

### 旧任务归属与验收复核

“部署”只说明相应版本或探针所在环境。历史记录中的本地、alpha、eureka-dev 和客户端结果分别归属原用例。

| 旧任务 → 当前归属 | 代码与本地验证 | 部署或服务端证据 | 真实业务验收及状态 |
|---|---|---|---|
| E-001、E-007、E-008、E-009 → R1/R3 | 人群检索、群消息、文档候选、带来源总结及权限负例已有；跨工具最小开发集与留出集已登记 | alpha 群接口只读探测；文档曾做隔离 Job 合成验证 | 单账号 DWS 探测有记录；员工单聊群→文档与跨员工 ACL 待验。E-001 对应准入 BLOCKED，其余部分实现 |
| E-005、E-006、E-014 → R1/R2/R4 | 三模式、委托检查点、Gateway、部分故障接手和遥测已实现；11 题合成对照单步/固定/限界为 6/11、11/11、11/11 | 模型探测、Worker 发布有记录 | 单员工日历回复有截图，通用决策契约及动态策略真实收益待验 |
| E-002、E-003、E-004、E-013 → 各阶段复用，R4/R5 收尾 | 同镜像三进程、租约、授权隔离、Inbox/Outbox、Trace 有实现和合成测试 | 12-11 eureka-dev revision 28 三进程就绪、smoke 通过，发布前全量 650 项通过 | C01 单聊与 C03 卡片已核验；有本人撤权拒绝记录，真实双员工并发与恢复仍待验 |
| E-010、E-011、E-012 → R4 | 日历与待办读写、确认、账本及恢复已有；待办真实创建待验 | revision 28 修复日程详情参数，只读探针构造改期草稿 | alpha 单人日程写入、多人创建、待办查询有真机记录；多人改期受邀侧和重复点击待验。两次 VERIFIED 确认来自同一员工 |
| E-015 → R5；E-016 取消独立排期 | 备份恢复有隔离预演；缓冲按具体缺陷登记 | 试点部署与回滚按批准版本记录 | 扩大试点 TODO |

证据入口：[三路评测](evidence/E-005/comparison-cases.md)、[真机验收](evidence/E-005/live-acceptance.md)、[检索与 ACL](evidence/E-008/retrieval.md)、[逐项能力矩阵](capability-matrix.csv)、[当前阻塞](../.dev/BLOCKERS.md)。下文是按日期保留的执行记录，旧状态只代表记录当时。

### 下一阶段 /goal

```text
/goal 在 Eureka agent-loop 分支完成 WBS R1 本地效果评测基线。先核对 HEAD、工作区及 E-005 三路对照，用已有 Worker、PostgreSQL 夹具与定向测试复现 11 题基线。围绕“查试点群评审结论并按需用文档核实”冻结同题不同观察的样本、未参与调优的留出集、权限与预算、评分和停止条件。用当前入口记录实际能办成、正确收尾及未支持的用例，按模式给出逐题差异、来源准确率、延迟、模型及工具调用、Token 和成本缺口。复用现有评测记录、WBS 和阻塞清单；明确哪些来自合成数据，列出真实对照所需资源与预算。验收为本地结果可重现、分母与失败可核对、R2 有明确基线。本阶段不迁移 Runtime、不发布、不发起真实办公写入。
```

## 任务记录模板（每个 ID 复制一份）

任务 ID：
状态：TODO / IN_PROGRESS / BLOCKED / DONE
实际开始/完成日期：
修改文件及 Git commit：
技术决策及证据：
本地测试命令 / 结果：
远端 K8s 测试 context / namespace（非敏感标识） / 结果：
真实钉钉验证证据（脱敏路径）：
Mock 与真实验证区分：
遗留、阻塞及下步：
部署及回滚方法：
验收人 / 结论：

## 2026-11-27 首轮记录

- E-001，真实联调 BLOCKED。本地交付 scripts/e001.py、tests/test_e001.py、[A/B 实施方案](evidence/E-001/README.md)、能力矩阵 C04/C06–C09 与 ADR V2-014。16 个观察点；Python 3.12 下执行 python3 -m pytest -q，8 项合成测试通过。空白模板返回 1。当前真实调用 0 次，M0 待验收。缺少已核实的测试安装委托权限、A/B 独立授权和获准的资源范围。
- E-002，IN_PROGRESS。初查为未提交的 Git 仓库、零远端配置；仅有研发资料及含前导空格的本地环境文件。基线提交 b24f75c，环境文件已通过 git check-ignore 核对排除。Python 3.12.14、uv、kubectl v1.24.12、Helm v3.15.3 可用；当前 PATH 未发现 docker、podman、nerdctl 或 buildctl。集群客户端版本及本地 context 已检查，未连接集群。Helm 提示本地 kubeconfig 对组及其他用户可读，未修改本机权限。
- 环境说明记录了建议命名空间 eureka-dev、Stream、OAuth 回调及 nginx 公网转发。发布、路由、TLS 和可用性待验证。部署前确认测试 context、namespace、镜像仓库、构建方式、不可变镜像和变更授权。确认后再执行部署、rollout 和 smoke；已有发布回滚至已验证 revision，首次安装须先记录新增资源与清理范围。此次无镜像、远端变更或数据库迁移。DB 与生产模型配置可在对应任务核对。
- 本轮代码与测试的本地 Git 提交以 git log -- scripts/e001.py 定位。项目负责人待验收。

### E-002 工程检查点与 E-001 客户端观测

- E-002 IN_PROGRESS。新增 pyproject.toml、uv.lock、src/eureka/apps/api.py、tests/test_health.py、Dockerfile、.dockerignore、deploy/helm/eureka 和 scripts/{build,deploy,smoke-test}.sh。独立发布名 eureka-v2，仅提供集群内 API 进程探针。启用持久任务后须将其必要依赖纳入 readiness。
- uv sync --locked 完成；uv run --locked pytest -q 实测 11 项通过，含独立进程 HTTP 探针和未公开路由 404。helm lint 通过，scripts/deploy.sh 离线渲染成功，缺 digest 时 Helm 拒绝渲染。本机 PATH 无 Docker 等构建工具；镜像、远端 rollout 和集群 smoke 尚未验证。
- 复现和发布顺序：使用 IMAGE_TAG 指定镜像版本，设置 TARGET_PLATFORM、IMAGE_REPOSITORY 后运行 scripts/build.sh。源码归档和 OCI revision 标签使用当前完整提交 SHA。在获准仓库发布后取得 IMAGE_DIGEST，按明确授权设置 KUBE_CONTEXT、NAMESPACE，先运行 scripts/deploy.sh 查看资源，再以 APPLY=1 执行；运行 scripts/smoke-test.sh 验证服务。升级失败由 Helm atomic 恢复，手动回滚前检查兼容性，使用明确的上一 revision、context、namespace；首次发布无历史 revision。
- E-001 BLOCKED。11 月 27 日在获准的 Eureka 私聊发送合成连通性标记，观察到机器人回复命令帮助，没有回显指定标记。历史会话显示最近会话查询曾返回 HTTP 403，机器人提示 AntDing.Read.Send；未复测该请求。邻近目录 eureka-bk 有旧版工程，该回复对应的服务端版本无法从客户端确定。此次验证仅覆盖现有会话的发送和回复。C01 仍待 V2 安装、请求主体、去重与服务端证据；个人资源及 A/B 权限未实测。
- 恢复入口：git log -1 -- src/eureka/apps/api.py 定位工程检查点。优先核实镜像构建与目标，独立推进事务收件与测试数据库。远端已有机器人须保留，启用第二个 Stream 消费者前核实安装隔离。

### E-003 PostgreSQL 收件事务

- IN_PROGRESS。src/eureka/tasks/inbox.py 接受已由入站适配器核实的事件，校验活动安装，原子写入 Inbox、任务与 Job。相同事件重放返回原任务，主体或会话冲突拒绝。平台 ACK 只能在事务成功返回后发送。迁移 0001_event_inbox 随镜像打包。
- uv run --locked --group integration pytest -q 在临时真实 PostgreSQL 上运行；共 15 项通过，含并发重放、Job 插入失败后回滚与重新投递、错租户/禁用安装及主体冲突。Alembic upgrade head 和 downgrade base 仅在这次临时库执行。测试用 pgserver 仅进入 integration 依赖组，生产使用 PostgreSQL 服务。远端尚未迁移。
- 下一步为受信 Stream 事件适配、消息内容安全引用、回复 Outbox 和发送回查；连接真实机器人前绑定已确认的安装，避免与现有消费者争用。提交以 git log -1 -- src/eureka/tasks/inbox.py 定位。

### E-002 远端现场、E-003 Stream 与回复入队

- E-002 IN_PROGRESS。负责人已确认 kubernetes-admin@kubernetes / eureka-dev。以显式 context、namespace 运行 kubectl get namespace、get deploy,svc,job、get pod，核实命名空间 Active，API、office-stream、office-tools 和 PostgreSQL 现有 Pod 为 Running；节点架构 amd64、运行时 containerd 2.2.1。当前命名空间使用含节点本地标签的应用镜像。尚需 V2 镜像交付路径，未修改现有发布，未部署 V2。
- E-001 BLOCKED 仅指全部验收。获准资源为卢照旭与 Eureka 私聊、“机器人测试群”和该用户的个人知识库。本机钉钉客户端验证仅限 Eureka 单聊和「机器人测试群」；团队知识库由负责人手工验证。第二个独立主体及目标委托权限仍待确认。
- E-003 IN_PROGRESS。apps/bot.py 为同镜像中的 Stream 入口（python -m eureka.apps.bot），服务端配置绑定安装、企业及机器人。当前支持私聊或群内明确 @ 的帮助文本，持久化命令类别和会话类型；原始内容、回调地址不落库。迁移 0002 为旧记录保留 unknown，0003 加入回复 Outbox。tasks/help_reply.py 在事务内处理已入队帮助命令，固定公开回复模板、目标和任务终态一起提交。发送状态独立，此次仅验证到 PENDING。
- uv run --locked --group integration pytest -q：18 项通过，使用锁定的 Stream SDK 0.24.3 合成回调和真实临时 PostgreSQL 验证失败 ACK、提交后成功 ACK、错主体、群 @、重放、回复入队回滚。迁移升降级仅在临时库执行。继续实现 worker 出站投递及未知结果处理。当前真实消费者已运行，V2 Stream 尚未连线。变更提交可用 git log -1 -- src/eureka/apps/bot.py 定位。

### E-003 回复投递检查点

- IN_PROGRESS。新增 worker 进程（python -m eureka.apps.worker）、机器人固定帮助回复适配器、Outbox 投递事务及 0004_delivery_receipt 迁移。worker 按绑定租户及安装领取 PENDING，提交 SENDING 后再次核查安装；回执保存 processQueryKey 与 ACCEPTED。超时及无法归类的响应为 UNKNOWN，进程中断留下的过期 SENDING 也转 UNKNOWN。两种状态均不会自动重发。
- uv run --locked --group integration pytest -q：25 项通过。真实临时 PostgreSQL 验证并发 worker 只调用一次发送、进程异常后不再发；HTTP 发送端使用模拟响应覆盖私聊/群目标、接收凭据、无回执、拒绝和超时。未连接生产者或调用真实发送 API，集群未迁移，真实投递与回查待验。回滚 0004 会丢失回执，远端若已有受理记录需先核对，不能直接降级。
- 下步核验只读回查接口对 sendStatus 的正式枚举及指定收件人的语义，再推进真实私聊联测。镜像交付仍待节点导入流程或内部仓库。提交可用 git log -1 -- src/eureka/apps/worker.py 定位。

### E-003 回复回查

- IN_PROGRESS。worker 接入私聊 readStatus 与群聊 query，查询绑定安装、机器人、已保存回执和目标。私聊要求目标用户 READ；群聊要求该会话该回执已有读者，表示消息已出现在群内。未读、错误、缺字段和只返回发送状态均保留 ACCEPTED。最多三轮正常提交的回查，间隔递增。崩溃回滚时可重复只读查询，不触发重发。
- 迁移 0005 增加核查计数及下次查询时间。uv run --locked --group integration pytest -q 实测 33 项通过，覆盖错误读者、未读、群查询范围、延迟和预算。钉钉响应均为合成；临时真实 PostgreSQL 验证迁移升降级和状态转换。线上 scope、读状态时延、真实回查与 V2 部署待验。提交由 git log -1 -- migrations/versions/0005_receipt_checks.py 定位。

### E-004 一次性授权状态与凭证绑定

- IN_PROGRESS。新增迁移 0006 和 identity/authorization.py。可信服务端为请求员工的任务签发 5 分钟 state，数据库保留摘要并绑定租户、安装、员工、任务和回调地址摘要。重新签发使旧 state 失效。授权完成时，在一个事务内校验等待状态、消费 state、绑定凭证 UUID、恢复唯一 Job。撤销在同一安装锁下清理个人绑定和待用 state。此处处理业务库的凭证引用；平台换码、可信身份映射、安全凭证存取和平台撤权联动尚待接入。
- uv run --locked --group integration pytest -q：35 项通过。真实临时 PostgreSQL 实测跨员工、跨安装、错误回调、过期 state/凭证、重签发、撤销及同一 state 并发两次提交。迁移升降级仅在临时库执行；远端无变更。本地代码提交通过 git log -1 -- src/eureka/identity/authorization.py 定位。

### 2026-11-28 E-004 钉钉授权身份核验

- IN_PROGRESS。新增钉钉换码适配器，先校验令牌返回的 corpId，再用委托凭证读取当前人的 unionId，以同一安装的应用凭证将其解析为企业内部员工 userid，并逐一比对任务绑定员工。未知企业、外部联系人及缺失字段均拒绝，委托凭证不出现在对象 repr 或错误消息里。
- uv run --locked --group integration pytest -q 实测 43 项通过，新增 8 项合成 HTTP 用例，含企业/员工不匹配、过期值结构错误、外部联系人和脱敏异常。平台换码、实际字段覆盖、公开回调和凭证存储尚未联调。提交可通过 git log -1 -- src/eureka/integrations/dingtalk/oauth.py 定位。

### 2026-11-28 E-002 镜像与远端 API 实测

- IN_PROGRESS。使用已批准的 amd64 测试节点 Docker，以 Git 归档构建 140960de00ce6d19572edd12263391af715f204f，并通过节点已有认证推送。仓库 digest 为 sha256:0d5cafdef633b3388ed9104cf40d49751430034563c6ff8ab3736cbe5b8409ac。首次发布直接拉取私库失败，事件为 ImagePullBackOff、仓库拒绝，Helm atomic 超时后卸载了此次发布。
- 用 docker save 和 ctr -n k8s.io images import 预载同一个构建产物，CRI 确认可解析本地 digest sha256:2fd10859a848d934c70507ee5e6598702e6e593601b9c5fd380db039fee0be8b。指定 PRELOADED_IMAGE_NODE=ecs-qrz-test 后安装 eureka-v2 revision 1。在 kubernetes-admin@kubernetes / eureka-dev 执行 rollout 已成功，可用实例 1/1。scripts/smoke-test.sh 通过 Service 核验 live、ready 均成功。此次仅部署 API，无数据库迁移，也未启动 V2 Stream 和 worker。
- scripts/build.sh 支持获准 SSH 主机构建，deploy.sh 与 Helm 支持显式预载模式；通过 bash -n、sh -n、helm lint 及离线渲染。常规发布仍需集群只读拉取授权。当前单节点为诊断发布，节点重新调度或镜像回收后需重新预载。首次失败已验证 Helm 自动清理；当前成功的首版没有更早的 revision。独立的 V2 测试安装、数据库连接、Secret 注入与回调链路仍待验证。

- 后续核验通过 scripts/build.sh 的 SSH 模式重新构建了 6cdb930，未发布该镜像。当前线上仍为上一条记录中的 API 构建。授权回调已接入本地预检，依据系统配置的租户、安装和回调地址查找待授权任务主体，错误状态或已撤销 state 在换码前被拒绝。事务提交时仍会重新校验并原子消费 state。完整集成测试 44 项通过。公开回调与加密存储待接入。

### E-004 本地 OAuth 回调与加密凭证

- IN_PROGRESS。新增 apps/oauth_callback.py、identity/vault.py 和迁移 0007。按钉钉网页登录授权契约处理 GET 的 authCode 与 state，从可信配置解析安装，完成校验后将密文写入单独数据库 schema。state 消费、凭证替换和任务恢复同一事务提交。点用时检查账号、安装、过期状态与密文完整性。撤销删除凭证绑定、密文及待用 state。
- uv run --locked --group integration pytest -q 实测 46 项通过。ASGI 请求与临时真实 PostgreSQL 覆盖授权拒绝、重复参数、Job 插入故障导致整笔回滚、重放、跨员工、错密钥、重新授权和撤销。换码使用合成响应。迁移 0007 的升降级只在临时数据库测试。使用 PostgreSQL 密文域及 AES-GCM 为测试实现。KMS 或生产密钥轮换、平台撤权同步和真实回调仍待验证。
- 默认关闭回调。启用需按环境单独配置 EUREKA_OAUTH_ENABLED、DINGTALK_OAUTH_REDIRECT_URI、EUREKA_CREDENTIAL_KEY、DATABASE_URL 和绑定安装变量。启用前先运行升级迁移并检查代理不记录查询串。新镜像可在回调关闭时回退至上一健康发布，远端无需迁移。提交通过 git log -1 -- src/eureka/apps/oauth_callback.py 定位。

### E-002/E-003 运行时发布准备与远端回归

- 11 月 28 日从提交 7ff00f5 构建并推送 linux/amd64 镜像，registry digest sha256:5ceb8f6387b3331525033e9fbc2e03091c575104d40b74f406fb167e74e59d92。同一构建在既定节点预载后 CRI digest sha256:26bc3947a0a92df968b24b75c65e7112f72da9c705903130598a7f3ff2a11765。发布 eureka-v2 revision 2，rollout 成功，API 1/1，两个 Service 探针通过。revision 1 为上一健康发布。此次未开启 OAuth、bot、worker，未对远端数据库执行迁移。原 office-stream 读回时 1/1。
- 新增独立 bot/worker 模板、OAuth Secret 引用和显式迁移 Job。所有工作负载用同一不可变镜像，bot 避免滚动升级时有两个消费者。迁移 Job 使用数据库所有者 Secret，应用使用独立运行时 Secret。默认仅 API。helm lint、三进程及迁移模板渲染、集群 server-side dry-run 通过，使用合成 Secret 名称。真实 Secret 注入、迁移和服务间互动待验。
- 统一迁移与应用接受的 postgresql:// DSN，OAuth 启用时就绪探针检查密文表。uv run --locked --group integration pytest -q 实测 47 项通过，数据库异常路径已覆盖。运行时部署配置提交通过 git log -1 -- scripts/migrate.sh 定位。独立 Stream 应用、已核实委托权限、专用数据库与测试回调路由仍待确认。

### E-004 私聊授权邀请

- IN_PROGRESS。启用 OAuth 后，可信私聊 /authorize 或“授权”创建本人任务，worker 在同一事务写入一次性 state、短期密文及 Outbox。发送时仅向原员工私聊提供由固定钉钉登录端点构造的邀请，并核对当前安装、state、回调绑定及有效期。回调成功后纯授权任务终结。消费、过期和撤销会清理邀请密文。
- uv run --locked --group integration pytest -q 实测 50 项通过。新增真实临时 PostgreSQL 测试覆盖私聊入站、重复事件、群隔离、撤销和过期后发送拦截及授权完成。钉钉发出和 OAuth 换码使用合成结果。Helm lint 和测试集群 server-side dry-run 通过。
- 经授权读取本地环境文件，核对其应用与现有 office-stream 引用的配置一致。本地配置存在两名试点成员，但 personalScopes 没有可核对的配置项。未获得独立 V2 应用身份。避免在现有应用上同时启动第二个 Stream 消费者，后续在专用测试应用或明确批准旧版交接后实测。迁移 0008 含授权数据后不原地降级，保留数据并按前向修正或已验证的应用回滚处理。提交可通过 git log -1 -- migrations/versions/0008_authorization_replies.py 定位。

### E-002/E-004 测试集群独立数据库验证

- 从提交 f9078e1 预载 linux/amd64 镜像，CRI digest sha256:a0ae8e3cb301ca3c634d67b3e77fa86043d18eacaa4e27ca52dbfc4e4eff4ef9。使用 scripts/smoke-migration.py 在 kubernetes-admin@kubernetes / eureka-dev 创建独立 Job eureka-v2-db-smoke-a0ae8e3cb301。Job Complete=True，check 容器日志确认 Alembic upgrade head、downgrade 0007_grant_secrets、再 upgrade head 均通过。使用 PostgreSQL 16 Alpine，在同一 Pod 内仅监听环回并使用临时卷。
- smoke 还通过了合成 Stream 私聊去重、授权绑定、凭证加密与撤销。该 Job 使用合成数据，未接入业务数据库、真实钉钉或公网回调。现有业务数据库未执行迁移，真实 C04 维持 UNVERIFIED。全量本地集成测试重新执行，50 项通过。
- 同一构建发布到仓库的 digest 为 sha256:7ffb77efd7727be666bf872b2722d3d61e9cc35a3b57cb73f910936a9c9b28d5。用预载 digest 将独立 eureka-v2 API 升至 Helm revision 3，rollout 与两个 Service 探针通过，V2 API 和旧版 office-stream 各有 1 个可用副本。V2 Stream、worker 和 OAuth 保持关闭。上一健康应用版本为 revision 2；回滚无需改业务数据库。

### E-005 Task/Job 租约

- IN_PROGRESS。迁移 0009 增加租约到期及每次领取唯一凭据。帮助任务通过新领取路径执行，保持任务终态与回复入队原子提交。完成时根据持久化事件重新确定收件人。当前独立使用的身份、Outbox 和后台回复路径保持既有边界。
- uv run --locked --group integration pytest -q 实测 52 项通过。新增 PostgreSQL 测试覆盖并发跳过已锁 Job、租约存续与续期、过期重领、拒绝旧 Worker 提交，以及禁用安装后拒绝完成。迁移下行只允许在应用停止领取、完成副作用账本对账后执行。原生 Loop 与 LangGraph 对照、生产模型与已准入真实工具仍待验证。
- 远端测试用 b066dcd 构建 linux/amd64 镜像，节点预载 digest 为 sha256:ee7139e074e1fc144f18c7f8d3f3ad34e519e46f7a19cca01a7ea2731d6afb31。在已批准 eureka-dev 运行独立 Job eureka-v2-db-smoke-ee7139e074e1，Complete=True，日志确认迁移升降级、合成授权回归和过期租约恢复均通过。仅使用 Pod 内临时 PostgreSQL。API revision 3 的 Service 探针复查通过，未将 0009 迁移至现有应用数据库。

### E-005 运行时合成对照

- IN_PROGRESS。使用 scripts/e005_runtime.py、tests/test_e005_runtime.py 和隔离 runtime-poc 依赖组，在相同模型与外部服务夹具上运行轻量循环及 LangGraph。实际命令 uv run --locked --group runtime-poc --group integration pytest -q，60 项通过，两实现均覆盖重启、错误确认、撤权、已提交但响应丢失和查不到证据。独立进程退出通过真实进程退出码验证。详见 [E-005 实验记录](evidence/E-005/runtime-poc.md)。
- 下一步以轻量循环作为集成候选，复用已有 PostgreSQL 租约及业务安全边界。在同一获准模型和真实只读工具上验证后再决定 V2-007。当前合成实验无需远端部署或数据迁移。生产依赖未引入 LangGraph。提交可用 git log -1 -- scripts/e005_runtime.py 定位。

### E-006 第一项只读工具与私聊链路

- IN_PROGRESS。静态网关绑定真实任务租约、租户、安装、原员工和当前委托凭证。仅启用固定本人通讯录读取，不接受 URL、目标员工或额外参数。范围须由专用安装配置显式启用。调用结束后重新核验凭证引用，原始通讯录字段不写入任务、日志及回复。迁移 0010 增加安全审计状态码，与任务终态和私聊回复同事务完成。
- 使用私聊 /authorize 获取授权后，通过 /whoami 验证。默认关闭，集群部署配置需单独开启 oauth.selfProfile，并核对 Contact.User.Read 与真实用户委托。此次使用合成 HTTP 结果验证完整工作台路径。uv run --locked --group runtime-poc --group integration pytest -q 实测 66 项通过，覆盖群隐私、未准入参数和调用版本、员工与安装隔离、上游 403/429、调用期间撤销及回复幂等。Helm 开启路径 lint 通过。
- C17 仍 UNVERIFIED，真实模型到工具的交互和独立 Stream 测试待验证。迁移 0010 测试在临时库执行；存在新类型事件后回退应用无需删除新数据，数据库原地降级需要确认旧约束和数据兼容性。提交可用 git log -1 -- src/eureka/tools/gateway.py 定位。
- 从 a8f94cb 构建 linux/amd64 镜像并预载至已批准测试节点，CRI digest sha256:699655ef34a491249d6005fc1df6667d99345b81024d2d9f5e70efa62af0c7d7。在 eureka-dev 运行独立 Job eureka-v2-db-smoke-699655ef34a4，Complete 条件满足。日志确认 0010 随全量迁移完成、合成钉钉响应经过本人资料网关并生成私聊 Outbox，既有租约及授权链路回归一并通过。已运行的 API revision 3 健康探针通过，本轮未启用线上 /whoami 或执行应用数据库迁移。

### E-006 私聊模型工具选择

- IN_PROGRESS。新增可选 /ask 路径，私聊原文用独立密钥加密，绑定到安装、员工和任务，读取窗口 5 分钟。每个任务先持久化模型提交标记，进程恢复时已经预留的调用不会重复提交。处理后删除问题，worker 每分钟回收过期密文。Chat Completions 兼容协议只接收问题与固定工具定义；模型只能提出一个已登记的无参数只读调用，执行身份与钉钉凭证来自网关，回复由已验证工具结果生成。
- uv run --locked --group runtime-poc --group integration pytest -q 实测 74 项通过，覆盖未知功能、伪造身份字段、并行调用、模型超时、问句到期、重领避免重复计费以及群隐私。Helm lint 通过，渲染清单验证模型凭证仅注入 worker。未进行真实模型请求。C17 仍待真实钉钉权限和回复验证，模型提供方、数据处理和部署开关仍待配置。回滚应用保留兼容数据库，带问句记录的迁移降级须先核对清理范围。提交可通过 git log -1 -- src/eureka/agent/planner.py 定位。

### 2026-11-28 客户端复测与模型 Job 收尾

- E-006 暂停前创建的隔离 Job eureka-v2-db-smoke-876985011454 已确认 Complete。镜像来自 8df3384，CRI digest sha256:87698501145417f852705854f8baa67395a10d9b328b06ffc2ec2a506129cf38。日志确认 0011 迁移、合成模型工具选择、合成钉钉读回、私聊 Outbox 及过期租约回归均通过。已运行 API revision 3 的探针复查通过。
- E-003 本机客户端观察已归档。现有机器人单聊新标记已读，观察窗口内无本轮回复；测试群普通消息已发出，未见触发；结构化 @ 正例未执行。当前无 V2 Stream 消费者，C01/C02 维持 UNVERIFIED。[脱敏客户端记录](evidence/E-003/client-2026-11-28.md)
- V2 入站允许仅在命令末尾独立一行注明「由 AI 代发」，群聊仍要求平台提及标志。新增 SDK handler 脱敏接受、忽略、拒绝和存储失败状态。完整本地集成测试 74 项通过，回执用例验证日志仅含固定状态。此次无远端发布、业务数据库迁移或真实模型调用。提交可通过 git log -1 -- src/eureka/apps/bot.py 定位。

### E-007 查询约束与实体消歧

- IN_PROGRESS。QuerySpec 严格解析人员/群名和半开日历区间，过滤模型侧身份字段，按时区归一到 UTC。候选查询显式绑定租户、安装、员工。完成分页后复核每条候选可见性，精确同名需用户选择，单个模糊匹配也需确认。分页被截断、游标循环或可见性不明返回 partial。真实空结果、拒绝和不可用分开。
- uv run --locked --group runtime-poc --group integration pytest -q 实测 91 项通过。新增 17 项用例，覆盖 A/B 隔离、跨安装、模糊和同名、分页覆盖、夏令时及不存在的日期边界。没有数据库迁移。候选适配器与实际资源的 ACL 和调用权限仍待验，C05/C06 保持 UNVERIFIED。[官方接口核验](evidence/E-007/provider-candidates.md)
- 从 93af081 构建的 linux/amd64 镜像在 eureka-dev 独立 Job eureka-v2-db-smoke-1751c5d31b0e 完成。CRI digest 为 sha256:1751c5d31b0e377b288214fc3573a8ca317f2014bd33c915214825cbb9f48ae4。日志确认容器时区数据可用、跨夏令时区间正确、合成权限筛选只返回可见候选，迁移和前序回归一并通过。未接入实际群和通讯录来源，也未变更现有 API 或机器人发布。

### E-008 消息和文档检索的分页与权限边界

- IN_PROGRESS。`src/eureka/workplace/retrieval.py` 的每次检索限定在服务端已解析的单会话或单知识库。消息按 UTC 半开窗口筛选。适配器须复核授权和逐条可见性，结果保留资源定位 ID。分页提前停止时保留已核权条目并标明部分覆盖，跨范围响应或途中撤权会丢弃本次结果。无匹配、拒绝、不可用和通道不支持各有独立状态。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 113 项通过，其中新增 22 项合成用例。无数据库变更，未对业务入口启用检索。`git log -1 -- src/eureka/workplace/retrieval.py` 定位代码提交。C07–C09 维持 UNVERIFIED。真实凭证、权限、跨账号资源隔离与消息历史覆盖仍待验证。[核验记录](evidence/E-008/retrieval.md)
- 从 77f0bda 构建的 linux/amd64 镜像在批准的 eureka-dev 命名空间运行。独立 Job eureka-v2-db-smoke-b5b2b4a142c9 完成，CRI digest 为 sha256:b5b2b4a142c904ce2920907c40412d25bfdfc37a4df9dc90a5096378d9f70126。检查容器确认分页中断只返回合成已核权条目，撤权时丢弃结果，迁移和既有回归通过。现有 V2 API 与 office-stream 各 1 个就绪副本，V2 API 两个 Service 探针通过。本次无需回滚应用，Job 使用临时数据库，无业务数据库变更。

### E-009 私聊上下文与来源引用

- IN_PROGRESS。可信群聊事件无需读取个人数据即可返回转私聊状态，未知会话拒绝。私聊仅排序已核权结果，按标题精确命中、标题包含、片段命中排序。同分保留适配器顺序。当前上下文最多 5 条，每条标题 160 字符、片段 480 字符。检索覆盖与材料截断独立记录。编号只能解析到当次上下文的真实条目，非法引用被拒绝。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 127 项通过，其中新增 14 项合成用例。代码提交用 `git log -1 -- src/eureka/workplace/context.py` 定位。没有数据库变更。真实总结、多轮追问、结果授权复查和 M2 仍待验证。[验证记录](evidence/E-009/private-context.md)
- 从 285a77b 构建的 linux/amd64 镜像通过独立 Job eureka-v2-db-smoke-30205d6cd320。CRI digest 为 sha256:30205d6cd32063b84f02b0641cb9b7973e843b8c4ff77b35994d3a3ae43a24f1。Job 使用临时 PostgreSQL，合成群聊拦截、私聊引用及迁移回归通过。现有 API 两个 Service 探针通过，本次无需回滚应用。

### E-001 本机个人授权候选验证

- 本机 DWS v1.0.66 使用唯一当前个人账户完成只读验证。C06 按名称找到已指定测试群。C07 历史读取和 C08 关键词搜索回查到同一条合成消息，消息定位 ID 一致，另用不同的短合成关键词取得完整空页。C09 在已指定个人知识库列目录取样，再检索到同一文档定位 ID，服务端未单独返回知识库归属字段。只保存脱敏统计与布尔证据。[脱敏记录](evidence/E-001/dws-single-user-2026-11-28.md)
- V2 的 E-001 仍为 BLOCKED。候选通道已有单账号正例，V2 安装的独立 A/B 授权、非成员与撤销、入群之前的历史覆盖、安装 scope 和平台能力准入尚缺证据。未将本机凭证迁入服务，未部署 DWS。记录提交用 `git log -1 -- docs/evidence/E-001/dws-single-user-2026-11-28.md` 定位。

### E-013 模型派发前的个人授权检查

- IN_PROGRESS。`/ask` 领取任务后，在解密问句和模型派发之前复核该任务原员工的委托凭证。不可用时直接进入权限失败状态，清理问句密文。模型请求期间发生撤权时，后续钉钉调用仍由 Tool Gateway 再次拒绝。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 130 项通过，新增派发前撤销、凭证过期、模型请求期间撤销三项 PostgreSQL 回归。外部调用使用合成 HTTP 结果。此轮没有数据库变更，模型数据治理与真实撤销传播仍待验证。提交使用 `git log -1 -- src/eureka/tasks/profile_check.py` 定位。
- 从 2cbdc40 构建的 linux/amd64 镜像通过 eureka-dev 的独立 Job eureka-v2-db-smoke-cf763650bab8。CRI digest sha256:cf763650bab8fcccf76898fbd3d60e96bf9c670dfb3f625dbb45c9c108b867bd。检查容器确认撤销后模型与钉钉调用次数均为零、问句密文清理，前序 smoke 全部通过。现有 V2 API 两个 Service 探针通过。本次无需回滚应用。

### E-002 镜像拉取配置和 API 回滚演练

- 在已批准的 eureka-dev 对独立 API 实际验证 Helm revision 3 → 4 → 5 → 6。回滚到 revision 3 后 Helm 产生 revision 5，观察到镜像恢复，Service 存活与就绪检查通过。相同候选镜像重新发布后两项检查通过。[环境记录](evidence/E-002/release-2026-11-28.md)
- API、bot、worker 和迁移 Job 支持引用现有只读仓库 Secret。未提供配置时沿用既有行为，显式节点预载使用本地镜像。`uv run --locked --group runtime-poc --group integration pytest -q` 实测 133 项通过，Helm lint 与四种工作负载的 Kubernetes 服务端预检通过。更新 Chart 后以预载模式发布 revision 7，API 两项探针通过，`office-stream` 仍为 1 个就绪副本。
- E-002 保持 IN_PROGRESS。仓库推送和节点预载已实测。部署命名空间暂无只读仓库拉取 Secret，真实私库拉取仍待验证。现有配置尚未提供可用于 V2 验证的 TLS 回调目标，专用运行时数据库与模型配置仍待核实。代码用 `git log -1 -- deploy/helm/eureka/templates/_image.tpl` 定位。

### E-001/E-003 钉钉应用现状核验

- 开发平台只读核对现有 Eureka 应用。应用已发布，版本列表有 3 条 `RELEASE`，机器人配置为 `STREAM`、`ONLINE`。应用身份与项目环境文件及现有 office-stream 引用一致。应用权限目录确认 `Contact.User.Read`、`Document.WorkspaceDocument.Read`、`Wiki.Workspace.Search`、`Wiki.Node.Read`、`Calendar.Event.Read` 已开通。按「历史消息」「最近会话」查询各 0 条，尚无证据证明此应用的个人委托历史接口权限。[脱敏证据](evidence/E-001/current-app-2026-11-28.md)
- 既有 Stream 日志抽样有心跳活动，未出现可与客户端测试对应的回调标记。V2 仍未启动独立 Stream。现有应用的权限目录与版本证据不能验证任一员工委托、OAuth 回调登记或实际历史覆盖，E-001 保持 BLOCKED，C01/C02/C04/C07–C09/C11/C17 保持 UNVERIFIED。

### E-002/E-003 显式注册 V2 安装

- IN_PROGRESS。新库迁移后由显式 Job 注册批准的租户和安装。Job 只读取独立数据库管理员连接和安装身份，重复运行不会创建重复记录，已停用行不能被重启或注册覆盖。Stream 和 worker 启动检查当前安装。OAuth 启用时 Service readiness 也检查该安装及凭证表。API-only 模式保持健康端点。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 141 项通过，新增 8 项覆盖注册并发、重复注册、禁用拒绝、绑定错误和运行时检查。注册 Job 通过测试集群 server-side dry-run。既有业务库无需迁移或注册。提交通过 `git log -1 -- src/eureka/apps/register_installation.py` 定位。C01、C02、C04 的真实验证仍待独立安装与授权。
- 使用提交 f36c77b 构建的 amd64 镜像，CRI digest 为 sha256:4804a01a609b2554932ae76e6b5df00011010b81f8fcc896c4d071d968d77280。已批准的 eureka-dev 上独立 Job eureka-v2-db-smoke-4804a01a609b 运行成功。临时库先迁移，再由注册程序重复注册合成安装，随后通过模拟 Stream 接收、去重、授权和私聊回复回归。V2 测试 API 升级到 Helm revision 8，rollout 和两个 Service 探针通过，现有 office-stream 仍为 1 个就绪副本。回滚至 revision 7 无须数据库迁移。此次发布仅启用 API。

### E-002/E-013 专用数据库运行权限

- IN_PROGRESS。新增迁移 0012、`scripts/migrate.sh --grant-runtime` 及独立运行时数据库 Secret 配置。运行角色能锁行和执行已实现的任务，但不能注册、停用或删除安装，不能维护 schema 或读取迁移版本表。承载安装行锁的列被约束为固定值。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 147 项通过。真实本地 PostgreSQL 以独立运行账号贯通合成 Inbox、租约、Outbox 投递和回查；覆盖禁用越权、改列、DDL 和不合格角色。远端钉钉真实授权未启用。代码用 `git log -1 -- src/eureka/apps/grant_runtime.py` 定位。
- 在 eureka-dev 现有 PostgreSQL 服务新增独立 V2 数据库 `eureka_v2_dev` 和两套登录。临时库 Job `eureka-v2-db-smoke-8b5e49e866cb` 成功，专用库迁移与授权通过。实际运行登录通过连接、行锁和范围检查，拒绝安装状态更新与管理员操作。安装表为空，现有数据库连接未启用 TLS。[数据库验证记录](evidence/E-002/runtime-db-2026-11-28.md)
- V2 API Helm revision 9 发布及两项健康探针通过。仍为 API-only 发布，现有 office-stream 有 1 个就绪副本。可回滚应用至 revision 8，专用 V2 库无需降级。E-002、E-013 保持 IN_PROGRESS，真实 Stream、个人授权和模型路径尚待联调。

### E-008 知识库文档 OpenAPI 候选实现

- IN_PROGRESS。按官方 SDK 实现单库文档请求、逐页游标和 `nodeBO`、`workspaceBO` 字段提取。调用绑定员工、安装、操作人和知识库。授权失效或范围不符不发布结果，文档可见性单独判断。适配器待经过 Gateway 准入后启用。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 166 项通过，新增 19 项合成契约用例。C09 保持 UNVERIFIED。现有应用权限目录显示已开通文档读权限，但未确认该 SDK 方法的 scope 对应关系、真实凭证类型及操作人标识。无数据库修改。代码提交通过 `git log -1 -- src/eureka/integrations/dingtalk/documents.py` 定位。[验证记录](evidence/E-008/retrieval.md)
- 提交 839244b 的镜像通过隔离 Job eureka-v2-db-smoke-9f96a83e6f29。日志确认请求路径、文档归属校验和已有回归均通过，使用模拟 HTTP 与临时库。V2 API revision 9 的 Service 探针通过，无应用发布或数据库回滚操作。

### E-004 回调 HTTP 故障语义

- IN_PROGRESS。回调配置要求路径与实际路由完全一致。钉钉限流、服务端错误、传输失败和无法解码的响应按暂不可用处理，回调返回脱敏 503 并提示重新发起授权。身份不匹配、无效 state 和拒绝维持 400。失败不会写入部分授权。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 170 项通过。覆盖真实临时 PostgreSQL 中授权原子性和故障后的状态，钉钉响应为合成。C04 保持 UNVERIFIED，专用安装及外部 HTTPS 回调待验证，无数据库结构变更。
- 提交 df2aff6 镜像以 CRI digest sha256:193a9a9c95a45edda492e47e872ef784580a356b939ceee916467dad8fca9c49 通过 eureka-dev 独立 Job eureka-v2-db-smoke-193a9a9c95a4。以容器内环回 HTTP 请求真实 ASGI 路由，并使用独立数据库运行登录。合成钉钉限流返回 503 且未写入授权，随后的合成成功响应写入已绑定员工的凭证。测试集群未列出 IngressClass，公网 HTTPS 仍待通过实际反代环境验证。
- 同一镜像发布为 V2 API Helm revision 10。rollout、存活及就绪探针通过，office-stream 仍为 1 个就绪副本。API 发布模式仍只启用健康端点，可回滚到 revision 9，无迁移操作。

### E-010 本人主日历视图候选

- 按官方日程视图契约实现 `eventsview` 候选适配器。按服务端已验证的本人日历身份构造请求，每页与发布结果前复查授权。保留全天日期，带偏移的时间统一转换为 UTC。拒绝跨员工、跨安装及不可信时间数据，分页中断与真实空结果分别表示。[钉钉查询日程视图](https://s.apifox.cn/apidoc/docs-site/467052/api-141374914)
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 180 项通过，含 10 项新增合成用例。现有应用的 `Calendar.Event.Read` 已在目录核实，日历身份映射、个人委托和真实响应待验。M2 与 C11 验收要求保持，业务入口及忙闲尚未启用。代码提交以 `git log -1 -- src/eureka/integrations/dingtalk/calendar.py` 定位。
- 提交 dc7f64f 构建镜像在 eureka-dev 的隔离 Job eureka-v2-db-smoke-82d8605901e5 完成。模拟 HTTP 验证日程时区转换与跨员工拒绝，API 两项 Service 探针通过。候选仅随测试 Job 部署，因此无需回滚现有发布或迁移数据库。

### E-011 单次写入确认与派发账本

- 迁移 0013 持久化原员工、安装、会话、凭证引用、工具/目标/参数摘要及一次性确认摘要。单任务单操作。确认与重新排队同事务；派发前重新核验租约、凭证及有效期。派发标记先提交，Worker 换租约后将已有派发标记转 UNKNOWN 并拒绝第二次派发。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 183 项通过。验证并发确认、参数更换、账号及会话绑定、权限撤销、过期与租约恢复。钉钉确认卡片、真实日程写入与结果回查仍待实现，C13 保持 UNVERIFIED。
- 镜像提交 84ec0d2 在 eureka-dev 的独立 Job eureka-v2-db-smoke-f2b46a68bf4a-retry 通过。首轮回归的故障注入误使两个测试任务同时过期，提交 78f94b6 限定至当前任务，同镜像复测通过。临时 PostgreSQL 完成迁移升降级，运行账号验证确认及单次派发。API 探针通过，本轮未迁移专用库或启用写入入口。

### E-011 持久化回执与读回证据

- 迁移 0014 把派发回执记为 VERIFYING，无回执的未知结果保留 UNKNOWN。新旧 Worker 都不能再次派发。只有持有有效租约、同一委托凭证，且独立回查得到匹配资源 ID 与确认参数的 Worker 才能将账本标记 VERIFIED。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 186 项通过，新增覆盖接手回查、错误资源和参数、撤权与超时。真实写入适配器、证据归一化和任务终态回复仍待实现，C13 保持 UNVERIFIED。
- 镜像提交 cd9d9b4 通过 eureka-dev 隔离 Job eureka-v2-db-smoke-a808eb8a0ca0。临时库验证迁移升降级以及独立运行账号的回执和匹配读回，API 探针通过。实际钉钉日程写入未执行，专用库和现有发布未变更。

### E-011 钉钉本人日程创建与详情回查候选

- 运行记录为 RESUME_REQUIRED。原 Goal 经查询仍为 usageLimited，本次在现有授权的研发会话继续，平台 Goal 状态未变更。
- 适配器将已确认的个人日历、标题、起止及 IANA 时区映射至钉钉创建接口。账本先提交派发资格，再发出一次 POST。返回日程 ID 后单独读取详情并核对资源和确认参数。超时保留 UNKNOWN，输入不符、身份不符或撤权时阻止相应的派发或回查。
- 本地 `uv run --locked --group runtime-poc --group integration pytest -q` 共 190 项通过。新增 4 项 PostgreSQL 与合成 HTTP 用例。当前候选覆盖本人非循环、无其他参与人的定时日程，会议邀请、多参与人校验、机器人确认卡片、结果回复和真实 C13 仍待完成。[创建日程](https://s.apifox.cn/apidoc/docs-site/467052/api-9093540) · [查询日程详情](https://s.apifox.cn/apidoc/docs-site/467052/api-9093543)
- 镜像提交 fd245d3 通过 eureka-dev 隔离 Job eureka-v2-db-smoke-6af0053a439c。独立运行账号验证确认后一次模拟 POST 与独立模拟 GET，并校验账本 VERIFIED。现有 API 探针正常；无真实日程写入、数据库迁移或现有发布变更。

### E-011 已核验日程的任务结果回复

- 迁移 0015 增加固定私聊结果模板。匹配读回、账本 VERIFIED、任务 SUCCEEDED、释放 Job 和写入私聊 Outbox 在同一事务提交。投递前复核已完成任务、已核验操作与原请求人。回复不携带日程标题、时间或参与人详情。
- 本地 `uv run --locked --group runtime-poc --group integration pytest -q` 共 192 项通过，覆盖 Outbox 写入失败回滚、重试读回、重复投递、群聊及未核验账本拦截。C13 的真实钉钉创建与结果收件待验。Goal 的 RESUME_REQUIRED 保持。
- 镜像提交 894b53a 通过 eureka-dev 隔离 Job eureka-v2-db-smoke-05f77b6efe87。独立运行账号在临时库用模拟 HTTP 读回后原子完成任务并写入一条私聊 Outbox。现有 API 探针通过，业务库未迁移，实际钉钉消息未发送。

### E-011 加密计划与租约接手恢复

- 迁移 0016 为确认计划保存短期密文，绑定租户、安装、原员工和操作 ID。替换租约凭原授权可恢复已确认计划，或继续有回执的只读回查。已派发且无回执的操作转 UNKNOWN。错密钥、过期或撤权均不能恢复，验证完成和撤权时清除密文，后台清理过期记录。
- 本地 `uv run --locked --group runtime-poc --group integration pytest -q` 共 197 项通过。独立 PostgreSQL 会话模拟 Worker 接手，覆盖失效租约、提交回执、未知结果和密文生命周期。无现存密文的旧记录不补造计划。真实机器人入口与 C13 仍待验，原 Goal 保持 RESUME_REQUIRED。
- 镜像提交 a143b41 通过 eureka-dev 隔离 Job eureka-v2-db-smoke-c7e4a374474d。临时库按运行账号新租约恢复确认计划，经合成创建、独立读回完成后清除密文并入队一条私聊回复。API 探针通过，未对专用业务库迁移或打开写入入口。

### E-011 私聊日程任务的 Worker 接手与回查

- 平台确认原 Goal 回到 active，先前记录的 RESUME_REQUIRED 已解除。
- 迁移 0017 新增独立私聊日程任务类别与持久化只读回查预算。Worker 接手时从密文恢复原确认计划，只有 CONFIRMED 能提交写入。有回执时只读回查，失败后延迟 10 秒，最多 3 次。没有回执或预算耗尽时任务进入 UNKNOWN，保留账本和已有回执，释放 Job。
- `uv run --locked --group runtime-poc --group integration pytest -q` 通过 202 项，覆盖成功、回查暂态错误及用尽、创建超时和接手已派发任务。可信日历绑定解析是执行前提，默认 Worker 和机器人入口尚未启用此执行器，C13 保持 UNVERIFIED。
- 镜像提交 c1759a0 通过 eureka-dev 隔离 Job eureka-v2-db-smoke-4df08b3edd1c。模拟详情接口先返回 503，接手后第二次读回通过，创建请求共一次，最终只入队一条私聊结果。现有 API 探针正常，未迁移专用库或更改运行发布。

### E-010/E-011 从个人授权解析本人主日历

- 按官方查询日历接口，使用经员工映射复验的 unionId，解析响应中唯一的 primary 日历，并在返回前复查原委托凭证。应用凭证只用于组织内员工身份映射。无准入、跨员工、多个主日历、接口拒绝或撤权时无法得到绑定。
- 现有 Eureka 应用目录实测 `Calendar.Calendar.Read` 和 `Calendar.Event.Write` 均已开通，此前目录确认的 `Calendar.Event.Read` 仍是候选权限证据。V2 实际委托、主日历归属及读写调用仍待验，C11/C13 保持 UNVERIFIED。
- 本地 `uv run --locked --group runtime-poc --group integration pytest -q` 通过 208 项，新增 6 项绑定用例。当前不改默认 Worker 路由或数据库结构。[钉钉查询日历](https://dingtalk.apifox.cn/api-9093550)
- 镜像提交 d96fe74 通过 eureka-dev 隔离 Job eureka-v2-db-smoke-6b649eac165e。运行账号通过模拟 HTTP 的员工身份复验和主日历绑定，随后一路完成模拟创建、限次读回及私聊 Outbox。API 探针通过，现有发布和数据库未变更。

### E-011 私聊确认文案与一次性确认入口

- 按确认计划生成含标题、起止、时区和本人主日历的私聊文案。候选 `/confirm-calendar` 命令从可信 Stream 上下文取得员工和会话，再从短期密文读取原计划并原子消费凭证。原确认口令仅出现在待交付文案中，数据库保存摘要。
- `uv run --locked --group runtime-poc --group integration pytest -q` 共 210 项通过。默认入口未启用，跨员工、不同会话、群聊、篡改、过期和重放均不创建第二次派发资格。真实文案送达、交互卡片及真实创建 C13 仍待完成，无数据库结构修改。
- 提交 `5b4c90a` 通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-977df7649179`。使用合成 Stream 输入仅消费一次匹配凭证，模拟日程链路完成回查并生成一条私聊 Outbox。现有 API 冒烟通过。真实钉钉投递和写入未执行，C13 保持 UNVERIFIED。

### E-011 私聊确认投递

- 迁移 0018 支持同任务的一条确认提醒和一条原有终态回复。确认文案加密并与写入提议、Outbox 原子入库。发送前校验原私聊员工、当前委托和期限，发送时消费密文，到期或撤权时清理。两类回复分别记录回执及回查进度。
- `uv run --locked --group runtime-poc --group integration pytest -q` 实测 213 项通过，覆盖私聊投递和错收件人、撤权、过期拒绝。候选投递使用原有钉钉发送适配器，默认运行配置还未开启日程入口。C13 保持 UNVERIFIED。
- 提交 `c001fbf` 通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-d20a751163fe`。临时 PostgreSQL 完成迁移升降级和运行账号权限检查。模拟钉钉 HTTP 捕获发往原员工的确认文案，合成 Stream 输入只恢复原任务一次。模拟回查仅更新对应回执，业务创建未重复提交。现有 API 冒烟通过。集群仍无启用的 V2 bot/worker，专用库和现有发布未变更。

### E-011 确认过期收尾

- 迁移 0019 为未获批准的写入提议保留 EXPIRED 账本。每轮锁定最多 100 条过期提议，跳过其他事务已锁定的行，原子更新任务与账本并删除临时密文。已确认任务与待回查回执继续按原状态处理。
- 消费确认时在状态更新处复查数据库截止时间。215 项本地测试通过，覆盖过期无派发、被锁记录下一轮收尾、重复清理及保留已确认任务。C13 的真实创建与投递仍待验证。
- 代码提交 `367391e` 的镜像通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-f26688e5ca54`。独立运行账号实测提议与任务同时进入 EXPIRED，计划和确认密文删除，模拟钉钉发送未调用。临时库升降级及现有 API 冒烟均通过。实际钉钉写入仍待验。后续将接入受试点配置约束的日程提议入口。

### E-011 受限私聊日程提议入口

- 候选 `/propose-calendar` 接收起止时间（带偏移）、IANA 时区和标题。只接收受信安装下显式指定员工的私聊输入。迁移 0020 将输入加密后与 Inbox 和 Job 同事务保存。重放只复用原任务，错员工、群聊及错误时间偏移拒绝。撤销或过期会清除输入。
- Worker 按原请求人解析个人委托主日历，生成待确认提议和私聊提醒。提议阶段只读取主日历，不写钉钉日程。候选函数已覆盖，运行配置仍未启用该入口，C13 保持 UNVERIFIED。
- 提交 `4ea75b1` 共 221 项本地测试通过，`eureka-dev` 隔离 Job `eureka-v2-db-smoke-2a7e2b93820d` 验证了迁移升降级、合成回调重放、模拟主日历绑定、确认和模拟创建回查。现有 API 冒烟通过。本次只运行临时库 Job。
- E-004/E-011 联调前核查。网页登录授权文档的 scope 只列 `openid` 与 `openid corpid`，同意页内容取决于应用已配置权限。现有候选本人资料邀请额外拼接 `Contact.User.Read`，合成回调不能证明钉钉接受该值。后续按明确的网页登录契约复核，日历权限独立看安装配置和个人同意证据。[网页登录授权契约](https://dingtalk.apifox.cn/doc-3538581)

### E-004/E-011 日程试点运行配置

- 复核钉钉的两份官方资料。登录凭证说明列出两种身份 scope，开发者百科的浏览器委托流程明确支持经过申请的个人权限项拼接，并指出 `openid corpid` 对组织字段回传的作用。保留现有本人资料邀请参数和回调组织、员工校验。实际接受范围、同意页面和日历委托继续以隔离安装实测为准。[登录凭证说明](https://dingtalk.apifox.cn/doc-3538581) · [浏览器委托流程](https://open-dingtalk.github.io/developerpedia/docs/develop/permission/token/browser/get_user_app_token_browser/) · [换码响应](https://dingtalk.apifox.cn/api-9093497)
- Helm 新增默认关闭的 `calendarPilot.enabled`。试点需启用 OAuth、bot、worker，并由专用 Secret 提供一个获准员工和独立载荷加密密钥。Bot 校验提议与确认，Worker 经 Gateway 只领取该员工的日程任务。222 项本地测试与 Helm lint 通过。真实 V2 安装未启用，C13 保持 UNVERIFIED。
- 提交 `f4fc966` 通过 `eureka-dev` 的 Helm 服务端预检和隔离 Job `eureka-v2-db-smoke-b9bc7f0a7a76`。运行账号经 Stream Handler 和 Gateway 接收一次合成提议、解析模拟个人主日历，并用分开的日程密钥完成确认。模拟写入回查、现有 API 冒烟均通过。集群尚无运行中的 V2 bot/worker，V2 前缀只查到两个数据库 Secret。真实试点仍需独立钉钉安装及 OAuth 回调、试点员工与明确获准的日历资源。

### E-011 日程失败与未知结果反馈

- 迁移 0021 新增两种固定私聊结果。提交前失败时提示核对授权和参数。已有派发记录但无法确认时，引导用户先查看本人钉钉日历。任务终态与通知同事务保存，投递按原私聊主体和写入账本复核。日期、标题和回执 ID 不进入通知。
- `uv run --locked --group runtime-poc --group integration pytest -q` 共 224 项通过。覆盖创建超时、进程接手、读回耗尽、无主日历绑定、密文无法读回，以及篡改收件人拒绝。C13 仍待真实验证。
- 提交 `f83ccf8` 通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-557698674d31`。迁移升降级通过。模拟创建超时仅派发一次，任务进入 UNKNOWN，原私聊收到一条待回查的模拟受理回执。现有 API 冒烟通过，应用发布和业务库未变更。

### E-012 待办路径与详情回查候选

- 企业集成待办列表排除客户端手建个人待办。本机 DWS 窄 Schema 提供个人列表的候选入口，实际覆盖和个人授权隔离待验。先实现已知回执的个人待办详情回查候选，绑定原员工和有效委托，验证回执、标题和参与人范围。
- `uv run --locked --group runtime-poc --group integration pytest -q` 共 236 项通过。C14/C15 保持 UNVERIFIED，真实读取和写入均未执行。[证据与准入条件](evidence/E-012/todo-candidates.md)
- 提交 `cf2b70d` 通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-fda5ce260729`。检查容器使用合成 HTTP 验证已知回执详情、错员工零请求及额外参与人拒绝。现有 API 冒烟通过。适配器尚未接入运行入口，测试库为临时库。

### E-012 个人待办创建与回查候选

- 迁移 0022 接纳私聊待办任务和经验证的回执通知。复用一次性确认、派发账本和 Worker 租约。候选仅处理本人为唯一执行人、无参与人的标题型待办。创建路径只接收固定参数并提交一次，有回执才做最多三次只读回查。成功和一条私聊结果同事务提交。
- 本地 241 项通过，含撤权、试点未准入、错误主体和参数、提交超时、换租约后回查、回读不匹配及预算用尽。当前候选函数未进入日常运行入口，异常结果的 Worker 收尾与业务反馈仍待接入。C15 保持 UNVERIFIED。
- 提交 `0d8ab88` 通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-e850ed0e4a15`。复验了迁移升降级、确认凭证单次消费、模拟创建只提交一次、租约接手后的匹配回查及一条私聊结果受理。现有 API 冒烟通过，实际钉钉调用和业务库迁移未执行。

### E-012 待办 Worker 恢复与结果反馈

- 迁移 0023 增加未提交与结果不明的私聊通知。Worker 只领取获准员工的私聊待办任务，恢复已确认计划并最多提交一次。收到回执后使用已持久化的回查预算，相隔 10 秒重排，最多尝试三次。缺回执、先前派发未完成或回查预算耗尽时进入 UNKNOWN，保留对账信息，释放 Job 并排队一条私聊反馈。
- 246 项本地测试通过，覆盖重排、回查恢复及耗尽、派发接手、缺少绑定、错员工、越权收件人。候选 Worker 已通过显式准入参数约束，待办业务入口及真实钉钉联调仍待接入，C15 保持 UNVERIFIED。
- 提交 `2b7eaa4` 通过 `eureka-dev` 隔离 Job `eureka-v2-db-smoke-edc11ca6d670`。新租约仅恢复模拟只读回查，首次 503 后成功，未重新派发。模拟创建超时另入队一条 UNKNOWN 私聊反馈。临时库迁移、回滚演练及现有 API 冒烟通过，真实钉钉调用未执行。

### E-012 私聊待办试点入口

- 迁移 0024 流程支持 `/propose-todo`、私聊确认提醒和 `/confirm-todo`。标题短期加密入库，Gateway 根据原员工和个人委托复核身份，确认绑定租户、安装、员工、原会话、动作和原计划。实时运行需明确配置试点员工及独立载荷密钥，默认关闭。
- 248 项本地测试通过。验证了拒绝群聊、错员工、错会话和日程确认词串用，重放只恢复一个任务，Bot 不持有 OAuth 凭证解密密钥。业务授权、真实待办创建与读取仍待验，C14 和 C15 保持 UNVERIFIED。
- 提交 `c21c441` 通过 `eureka-dev` Helm 服务端预检和隔离 Job `eureka-v2-db-smoke-d62b8fbb10d8`。合成回调从私聊 Handler 经 Gateway 进入待办提议，确认只消费一次，模拟创建和回查复验通过。临时库升降级与现有 API 冒烟通过。真实个人委托和获准待办样本仍缺，试点未启用。

### E-002/E-013 V2 专用测试库与 API 基线更新

- 使用已通过隔离回归的代码 `c21c441` 更新批准的 `eureka-dev` 环境。只读预检 Job `eureka-v2-db-preflight-hjxsk` 确认所有者与运行账号均连接专用库、迁移版本为 0012、安装记录为零。升级 Job `eureka-v2-migrate-d62b8fbb10d8` 与权限 Job `eureka-v2-grant-dfwcz` 均完成。
- 只读复验 Job `eureka-v2-db-postflight-jvwn8` 确认数据库为 0024，安装记录仍为零。运行账号具备四个日程及待办密文表的 SELECT、INSERT、DELETE，不能 UPDATE、TRUNCATE 这些表或修改安装启用状态、读取迁移表。
- V2 API 独立 Helm 发布到 revision 11，rollout 和存活、就绪探针均通过，旧版 `office-stream` 仍为 1 个就绪副本。应用可回滚至 revision 10，专用库保留 0024。V2 bot、worker、OAuth 及写入试点仍未启用。C01/C04/C13–C15 仍需要真实联调证据。

### E-003 恢复真实客户端联调

- 11 月 28 日北京时间 19:54，在本机钉钉 Eureka 单聊实际发送了带代发标识的 `/help` 测试，客户端可见已发消息，观察时没有新机器人回复。旧版 `office-stream` 在对应日志窗口没有可关联记录。当前只有 V2 API 在运行，此次无法归因到 V2，C01 维持 UNVERIFIED。
- 使用当前不可变镜像和现有运行库引用，完成 V2 Bot/Worker 的 Kubernetes 服务端预检，使用占位安装 Secret，未创建实际工作负载。现有 API 两项健康探针通过。
- 第一验收点无需先启用 OAuth。取得独立安装配置后，先注册安装、启用 Bot/Worker，关闭 OAuth 和写入试点。在获准单聊重新发 `/help`，核对客户端回复、收件记录和投递回执。复用现有 Eureka 应用时，需项目负责人指定并授权旧版 Stream 的短时交接窗口；回滚顺序为先停 V2 消费者，再恢复旧版副本。
- 用户要求退役旧版后，已删除 eureka-dev 的旧版 Deployment eureka-api、office-stream、office-tools，以及专属 Service eureka-api、office-tools。核对旧版 Pod 已移除，V2 API 冒烟通过，PostgreSQL 仍就绪。保留数据库、凭证和旧版挂载的数据。V2 Stream 实测待接入，C01 仍为 UNVERIFIED。

### E-003 V2 在钉钉 App 的真实私聊收发

- 批准后复用当前测试机器人，安装注册 Job `eureka-v2-register-9pxmm` 完成。Helm revision 12 启用 V2 Bot 和 Worker，API 与两者 rollout 以及 API 探针通过。构建提交仍为 `c21c441`，可回滚 Helm 至 API-only revision 11。
- 本机钉钉 App 在 Eureka 单聊发送 `/help` 并实际看到 V2 回复。服务端单次 accepted，专用库中 1 条收件、1 个成功任务、1 个钉钉受理回执。C01 真实私聊收发已验证，E-003 保持 IN_PROGRESS（C02 群 @ 待验）。[客户端与服务端脱敏记录](evidence/E-003/client-2026-11-28.md)

2026-12-09 E-003/C02 群 @ 处理（IN_PROGRESS）。Stream 识别群帮助、引用文字摘要、本群限时段检索和摘要。群内公开结果仅限显式准入群且材料须有同群来源。个人请求走同员工单次私聊接续，复用原模型工具路由和写前确认。短期加密载荷由迁移 `0035a_group_interaction` 提供，部署先迁移和运行角色授权，回滚应用时保留前向兼容迁移。隔离源码回归 36 项通过。alpha 前向迁移、运行角色新表授权、rollout、健康探针与真实模型合成摘要均通过。Revision 36（代码提交 fbd8da1）将公开结果限制于负责人确认的内部测试群。真机由负责人验证，本轮未发送客户端测试消息。群内用「群里所有人」约会时在私聊提示补姓名并保留原时间和主题。隔离回归 40 项通过，alpha Revision 39 已部署并通过健康探针，修复提交 37d303e。
- OAuth 和写入试点未启用。现有 Secret 中没有 V2 OAuth 配置，仓库环境说明未列出 V2 回调路径，命名空间也未发现 Ingress。下一步验证专用 HTTPS 回调路由和钉钉登记，再在 Eureka 单聊测试授权与本人资料。

### E-004 公网 OAuth 回调路径核查

- 对现有 Eureka 公网入口进行无参数 HTTPS 请求，8443 端口 TLS 校验通过，V2 回调请求返回 502。现有 Eureka 边缘代理为 default 命名空间的 eureka-edge-nginx，只有一个就绪副本。代理容器直连 eureka-dev 的 V2 API，健康端点返回 live。
- 边缘 ConfigMap 未配置 V2 精确回调路由。宿主机 Nginx 配置另有语法错误，而实际占用 HTTPS 端口的是边缘 Pod。本次只读检查，未改动两处配置。
- 对启用 OAuth 和个人资料的 V2 Helm 清单完成 eureka-dev 服务端预检。当前部署保持 revision 12，Bot、Worker 与 API 各一个就绪副本。授权链路待在现有 Eureka 网关添加精确 HTTPS 路由并在对应钉钉应用登记。回调路由不记录查询串，公开请求的无凭证拒绝响应先验收，再于 Eureka 单聊完成实际个人授权。C04 维持 UNVERIFIED。
- 钉钉开发平台 DWS 只读核查返回唯一 Eureka 应用，应用凭证标识与当前 V2 安装一致。应用详情可读取且显示可编辑，但不返回重定向白名单，开发平台 CLI 无安全配置只读接口。待修改前通过获准方式核对现有登记，避免安全配置命令整组覆盖。未发送配置写入请求。

### E-014 个人待办 Worker 强制终止演练

- 使用本地独立 PostgreSQL，启动真实 Worker 子进程，分别在创建请求发出后尚未取得回执和回执已落库但首次回查尚未返回时发送 SIGKILL。确认派发记录和回查预算已提交，再将测试租约置为过期，使独立连接接手。
- 两次终止、两次接手均通过，接手创建请求数为 0。无回执用例产生一条 UNKNOWN 通知，有回执用例只调用一次回查并生成一条成功通知。用例外部 HTTP 均为模拟。全量测试 250 项通过。此变更仅增加测试，留待下一次实际联调统一发布，无镜像、集群和公网 OAuth 变更。C15 保持 UNVERIFIED。

### E-003/E-014 Bot 重启后真实钉钉收发

- 在 eureka-dev 对 Helm revision 12 已运行的 V2 Bot 做一次 rollout restart，完成单 Pod 替换。使用本机钉钉在新 Pod 就绪后发送一次只读帮助请求，客户端出现一条回复。新 Bot 日志接受一次，数据库的收件、成功任务及受理回执各增加 1。API 两项探针仍通过。已有 C01 的真实证据补充一次重启恢复，尚未观测重启窗口内发送的事件。C02/C04 及 M3 的业务写入验收仍待验证。[脱敏联调记录](evidence/E-003/client-2026-11-28.md)

### E-004 公网回调补丁预检

- 现有 Eureka 边缘 Pod 通过集群 DNS 连通 V2 API Service，健康探针返回 live。候选补丁仅新增精确回调 location，保留其他现有路由，禁用该路径访问及错误日志，并禁用上游自动重试。
- Nginx 在独立临时配置中通过语法与上游解析检查。按现有资源版本生成 ConfigMap 补丁，Kubernetes 服务端 dry-run 通过。回读确认实际 ConfigMap 尚未应用补丁。下一步仍需获准变更 default 下的 Eureka 网关，以及在钉钉现有回调列表保留原条目的前提下登记 V2 路径。

### E-015 PostgreSQL 隔离恢复预演

- 本地及 eureka-dev 的合成数据恢复演练均通过。备份恢复保留写入账本、待领取任务和回复 Outbox。恢复侧先停用安装，再授予运行角色权限，运行账号无法领取旧任务或自行启用安装。全量 251 项通过。
- Kubernetes 隔离 Job `eureka-v2-restore-d62b8fbb10d8` 与现有 API 冒烟通过。使用已发布镜像，不另建镜像或更改运行发布。真实数据库和真实备份介质未参与演练，企业试点与真实恢复验收待完成。[复现和恢复顺序](evidence/E-015/restore-rehearsal.md)

### E-008 知识库逐条权限核验候选

- 使用单独的官方节点详情读接口请求当前员工的节点角色，匹配原节点及获准知识库后才发布条目。只将明确的 READER 映射为可读，未知角色或权限异常走部分覆盖。授权撤销后丢弃本次结果。
- 全量测试 259 项通过，包含节点归属、权限、限流和中途撤权。该路径尚未接入已部署的运行入口。待下一次联调统一构建与发布，C09 保持 UNVERIFIED。[接口与证据](evidence/E-008/retrieval.md)

### E-006/E-008 知识库试点 Gateway

- 将单知识库候选接入静态 Gateway。它只处理获准的员工和安装，知识库由服务端指定，用户输入只作为关键词。以当前委托复核员工映射，使用原个人凭证查询，并在每轮及发布结果前复查授权。
- 首轮试点限制为一页搜索和四条节点详情权限检查。预算耗尽返回部分结果，避免把未检查的条目视作全部结果。全量 264 项通过，覆盖跨员工、跨知识库、撤权及请求计数。
- 候选未连接已部署的 Bot 命令，保留待 OAuth 接通时统一发布。C09 仍为 UNVERIFIED。

### E-006/E-008 私聊知识库试点入口

- 迁移 0025 接入 `/find-doc`、加密查询和 Outbox 结果。查询只限配置的员工和知识库。标题和来源节点随加密回复短期留存，发出前复核原员工、知识库配置及同一凭证。查询或待发结果在撤权或过期时清理。明确区分完整无匹配、部分结果、权限失败与暂不可用。
- 270 项本地测试通过。验证拒绝跨员工/群聊、重复事件、收件人篡改、换知识库及撤权。默认关闭，需在真实委托和可用角色实测后启用，C09 保持 UNVERIFIED。
- 提交 `8d53384` 经 eureka-dev 的 Helm 服务端预检和隔离 Job `eureka-v2-db-smoke-f0598a402426` 验证。运行账号经合成 Stream、模拟委托和节点详情，只向原员工入队一条加密回复。发送后密文表为空。迁移升降级与现有 API 冒烟通过。正式测试库和 revision 12 未改动。

### E-004 Eureka 单聊自助撤权

- IN_PROGRESS。迁移 0026 接入 `/revoke` 和「撤销授权」。Worker 按安装加锁后领取原员工的任务，在同一事务中清除本地凭证、待授权请求和现有撤权规则覆盖的缓存载荷，并入队私聊回执。重复回调复用原任务。OAuth 关闭时入口不可用。
- 执行 `.venv/bin/python -m pytest -q`，272 项通过。临时 PostgreSQL 运行账号验证了 A/B 隔离、旧链接失效、授权密文删除、事务失败后可安全重试、群聊拒绝和收件人篡改拒绝。集群冒烟脚本已覆盖合成 Stream 撤权与撤权后模型调用拒绝。真实钉钉授权与撤权仍待公网回调接通，C04 保持 UNVERIFIED。
- 应用回滚可沿用扩展后的数据库约束。产生撤权记录后保留 0026 和审计记录。未启用 OAuth，也未提交钉钉侧业务写入。
- 提交 `73d353e` 以 Git 归档构建 linux/amd64 镜像，预载至测试节点。首次隔离 Job 误用 CRI 镜像配置 ID 返回 `ErrImageNeverPull`。改用 OCI manifest digest 后，服务端预检与 Job `eureka-v2-db-smoke-ca4e30964583` 均通过。临时 PostgreSQL 验证了迁移升降级、运行账号的撤权任务、合成私聊回执和撤权后拒绝调用模型及钉钉。现有 API 的 live 和 ready 探针通过，正式测试库、运行中的 V2 发布及公网路由未变更。

### 2026-12-10 E-004/C04 个人授权两小时闲置失效

- IN_PROGRESS。复用现有用户授权、Inbox 和 Tool Gateway。迁移 `0037_delegated_idle_expiry` 为个人授权单独保存闲置截止时间。有效窗口内的新本人办公请求或有效确认续期，帮助、消息重放、模型调用、后台重试和令牌换票均无法延长该窗口。过期请求走 `/authorize` 提示，Worker 周期清除授权及访问和刷新凭证密文。
- `.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --basetemp <独立临时目录> tests/test_dws_mcp_postgres.py` 在临时 PostgreSQL 中 6 项通过。覆盖次日请求不能恢复旧委托、零钉钉换票与零模型请求、窗口内活动及重放、既有凭证失效、本人重新授权、清理与员工隔离。
- 最终复跑授权、数据库就绪、私聊撤权及文档入口共 26 项通过。首轮 Windows 全量 481 项通过、17 项跳过，三项 HTTP 探针受 `pass_fds` 限制，一项备份恢复测试无法按无扩展名查找 `pg_dump.exe`。随后使用本地离线 Linux 容器核验三条 HTTP 路由，并在 Windows 按 `.exe` 名称运行原备份恢复测试，均通过。
- 远端发布和真实钉钉跨超时窗口回归待验，C04 保持 UNVERIFIED。经批准发布时先应用 `0037`，再更新 API、Bot、Worker，旧授权需要本人重新授权。应用回滚保留前向数据库结构和已发生的清理，旧镜像会恢复旧版授权行为。变更文件及 Git 版本见本提交。

### E-014 私聊队列并发基线

- IN_PROGRESS。每批 64 个独立合成事件、192 次实际收件调用。本地及 eureka-dev 两轮使用真实临时 PostgreSQL 和运行账号。每批 64 个任务成功，128 次重放未新增任务，64 次出站均绑定正确员工，8 次模拟不明状态均未重发。出站 p95 首轮 164.47 ms，复跑 12.90 ms，暂无法归因。
- 本地全量 273 项通过。两个隔离 Job 均完成，运行发布的 API 探针通过。沿用已验证的 `73d353e` 镜像，未修改运行发布及专用库。真实钉钉网络和业务写入并发仍待验收。[复现命令与分母](evidence/E-014/queue-load.md)

### E-004 公网回调与真实单聊授权邀请

负责人确认钉钉侧已登记回调。default 的 Eureka 网关已添加精确路由。因旧 office-tools Service 已退役，原代理目标改为按请求解析后通过 nginx -t 并热加载。真实公网无参数请求得到 400 及预期拒绝文案。eureka-dev revision 13 已启用 OAuth 和本人资料试点，三个部署各 1 个就绪副本，沿用既有镜像与数据库。本机 Eureka 单聊发送 /authorize，收到含钉钉登录链接的授权邀请。个人同意、换码及本人资料读取待验，C04 保持 UNVERIFIED。本轮按单员工验证。文档试点尚未启用。应用可回退至 revision 12。

E-004 / E-006 / E-008 单员工真实探测。revision 13 当前安装有一条有效个人授权。以同一委托从测试 API Pod 调用钉钉，组织内员工映射匹配，本人资料返回 OK。对负责人指定单个样本文档调用节点权限接口，两次 HTTP 403，错误码 Forbidden.AccessDenied.AccessTokenPermissionDenied。该响应不足以区分应用审批、委托 scope 和接口支持的凭证种类，不能作为文档 ACL 拒绝证据。真实私聊 /whoami 回显、撤权和检索闭环仍待验证。

E-004 / E-006 真实本人资料闭环。revision 13 本机钉钉向 Eureka 单聊发送 /whoami，看到新增的本人委托验证成功回复，来源为钉钉通讯录。专用库最新同类任务为 SUCCEEDED / OK，Outbox 为 ACCEPTED 且存在钉钉回执。此证据覆盖固定命令的真实只读闭环。撤权及自然语言模型链路待验。

E-006 / E-013 真实模型启用预检。使用 revision 13 现有参数，打开 /ask 并引用两个占位 Secret，Helm 服务端 dry-run 通过。eureka-dev 未发现模型端点、模型名、API 密钥或问句密钥的专用 Secret 键。真实模型调用仍待确认用于测试的模型端点及数据范围，并通过 Secret 注入模型配置。问句密钥可在测试集群独立生成。未启用 /ask 或调用模型。

E-004 真实撤权闭环。eureka-dev 迁移 Job eureka-v2-migrate-ca4e30964583 和运行权限 Job eureka-v2-grant-9jcvc 均完成。使用已通过隔离验证的提交 73d353e 镜像发布 revision 14，API 探针通过。测试前有 1 条有效个人授权。从钉钉 Eureka 单聊发送 /revoke 后收到明确回执，授权记录变为 0。紧接着发送 /whoami，客户端显示缺少有效授权，服务端记录 FAILED / CredentialRevoked，撤权任务为 SUCCEEDED，两条回执均 ACCEPTED。覆盖 Eureka 当前测试安装内的单员工撤权。应用可以回滚至 revision 13，保留 0026 和审计记录。重开个人查询需本人重新授权。

E-008 修复架构审查 P0-3。文档回复加密保存结构化节点和标题，发送前用原个人委托复验员工、知识库及每个节点的可见性，最多复核四项。全部无法核验时仅返回暂不可用，旧文本载荷失效。本地 274 项通过，新增授权仍有效但节点权限变化的回归。尚待远端隔离验证及钉钉节点 OpenAPI 准入，文档试点保持关闭。

E-008 P0-3 远端隔离验证。提交 8dc1295 构建 linux/amd64 镜像并预载到 ecs-qrz-test。eureka-dev 服务端预检和 Job eureka-v2-db-smoke-10b0b9159330 通过，覆盖临时库、运行账号、模拟钉钉的发送前节点复核及私聊加密 Outbox。现有 V2 API 两项探针通过。真实文档委托的 403 和模型 Secret 缺失仍待解决，未启用文档试点。

E-008 对照钉钉获取节点契约。企业内部应用须有「知识库节点读权限」，此前记录的文档搜索权限不足以证明节点权限已获批。适配器按官方枚举识别 OWNER、MANAGER、EDITOR、DOWNLOADER、READER 为可读，NONE 为明确拒绝，未知值和跨库仍不发布。279 项本地测试通过。个人凭证是否能使用该权限仍需核对应用配置及真实响应，先前 403 不变。[钉钉获取节点](https://dingtalk.apifox.cn/api-141797343)

E-008 已用开放平台只读权限目录复查 Eureka 应用。Wiki.Node.Read 已开通，scopeType=ORG；已实测可用的 Contact.User.Read 已开通，scopeType=SNS。结合个人凭证调用节点接口得到的 403，当前证据指向组织权限与委托凭证的类型差异。尚未发现该节点接口的个人委托权限证据，C09 保持 UNVERIFIED。

E-008 / E-010 / E-012 权限目录按稳定 scope 精确只读复核。Document.WorkspaceDocument.Read 已开通且为 ORG，与此前 Wiki.Node.Read 同类。Calendar.Calendar.Read、Calendar.Event.Read、Calendar.Event.Write 均已开通且为 SNS。现有个人授权邀请仅请求 Contact.User.Read，日历只读联调可在指定员工重新授权时明确请求前两项已获批 SNS 权限，再验证本人主日历及日程视图。当前无需请求日程写权限。Custom.Todo.Read 和 Custom.Todo.Write 的精确查询均无匹配，仍须按接口契约核对正确权限，不能推断个人待办不可用。未修改应用权限或执行业务读写。

E-010 增加默认关闭的 oauth.calendarRead 配置。打开后授权邀请只增加已核实的 Calendar.Calendar.Read 和 Calendar.Event.Read。282 项本地测试及 eureka-dev Helm 服务端 dry-run 通过。开关尚未启用，后续需把范围绑定到试点员工，并在该员工重新授权后验证主日历和日程视图。C11 仍待真实调用。

E-010 日历只读授权已限定到单员工。提交 16af287 将试点员工从 Secret 注入 Worker。测试覆盖无配置、指定员工及其他员工，285 项通过。使用已确认集群与试点单聊唯一撤权主体绑定配置，Helm revision 15 发布及 API 存活、就绪探针通过。客户端复验遇到 Mac 锁屏，新增权限邀请、真实同意、换码及日历读取待验。回滚可恢复 revision 14。

E-010 新增单员工只读 Gateway 与脱敏探测脚本。脚本仅查询指定员工当天主日历并输出结果状态，不输出日程条目。286 项本地测试通过，覆盖非试点员工不调用钉钉。revision 15 运行时复查试点员工有效委托为 0，真实 OpenAPI 读取仍需重新授权，新 Gateway 尚未发布。

E-010 日历只读 Gateway 随提交 e5740f1 发布至 eureka-dev revision 16，API 存活与就绪探针通过。使用实际 Worker 运行探测脚本，因试点员工当前没有有效委托而退出，未发起钉钉查询。客户端复检时 Mac 仍锁屏。重新授权后可复跑相同探测。

E-012 对照官方接口契约按权限名称只读查询。个人待办创建权限 Todo.PersonalTodo.Write 为已开通 SNS，现有详情回查权限 Todo.Todo.Read 为已开通 ORG。启用真实写入前先验证可用的个人回查路径，本轮未创建待办。[待办能力证据](evidence/E-012/todo-candidates.md)

E-010 2026-11-30 试点员工重新授权后，从 eureka-dev revision 16 的实际 Worker 运行 scripts/probe-calendar-read.py，返回 ok（退出码 0）。覆盖真实员工身份映射、本人主日历绑定及当天日程读取，探测只输出状态。钉钉单聊日程回复仍待接入。

E-002 / E-003 统一运行配置模板加入可选员工名单 EUREKA_PRIVATE_MEMBERS。Bot 在入站、落库前按 staffId 校验私聊名单，省略兼容旧配置，空数组拒绝全部私聊，不影响群提及规则。模板提供 OAuth、运行数据库、模型、日历及其他试点 Secret 段落。Helm 渲染、模板客户端解析和 287 项本地测试通过。尚未发布，远端验证待执行。

E-002 配置整理已提交至 `274f8a4`。统一配置模板提供机器人、私聊员工名单、模型及可选运行 Secret 段落。README 按本地测试、配置、构建、迁移、部署与回滚组织。验证结果及远端待验项见上一条。

E-014 / E-015 冒烟 Job 清理配置已提交至 `ed26dc3`。用 `scripts/smoke-migration.py` 分别渲染默认迁移冒烟、`--backup-restore` 和 `--queue-load` 清单，均确认 `spec.ttlSecondsAfterFinished=3600`。配置适用于新生成的 Job，完成或失败后 1 小时清理。此次仅验证本地清单，集群实际清理待验。需要回滚时恢复生成器改动。

### E-003 单聊帮助与普通文本反馈

- IN_PROGRESS。负责人在钉钉单聊确认旧版帮助已送达，`/revoke`、`/authorize`、`/whoami` 正常，普通文本无回复。V2 按已启用的授权、本人身份和模型路径生成帮助，普通私聊文本复用帮助任务及出站队列，回复不包含来信原文。代发标识统一放在独立页脚行。新版客户端实测待发布后进行。
- `.venv/bin/python -m pytest -q` 实测 288 项通过，覆盖帮助范围、页脚、普通文本去重与私聊白名单。尚未提交或部署。上线后在 Eureka 单聊分别发送 `/help` 和普通文本，检查命令范围及页脚显示。

### E-005/E-010 真实模型选择本人当日日历工具

- IN_PROGRESS。当前 eureka-dev Worker 有 1 个就绪副本，模型问答开关尚未启用。使用负责人提供的本地统一配置对真实模型发出两条合成测试请求，本人通讯录验证与「我今天有什么日程？」分别返回预期的工具标识。日历工具只在调用方明确准入时加入模型工具列表。Worker 派发、实际日历查询和钉钉单聊回复待串联验收。
- Gateway 已接入当日日历工具入口，从私聊任务租约取得员工身份，按 Asia/Shanghai 计算当天范围，再走现有个人主日历委托校验。全量 288 项本地测试通过，Worker 和出站回复仍待串联。
- 已启用模型问答的安装可从普通私聊文本进入既有加密问句队列，沿用白名单和入站去重。全量 288 项本地测试通过，覆盖无斜杠问句进入 Worker 及密文清理。测试集群已有模型供应方与日历只读 Secret，仍需独立问句密钥。日历工具派发和结果投递待完成后统一启用。
- Worker 已串联模型选工具、本人今日历 Gateway 和私聊出站。迁移 0027 支持加密暂存日历结果，发送前复核原员工的凭证，撤权及过期清理均覆盖密文。全量 289 项本地测试通过，新增自然语言选工具、空日历回复和密文消费的集成用例。尚待测试集群迁移、发布及真人复验。
- 提交 6b770fb 的 amd64 镜像已推送到批准的仓库，并按节点本地 OCI digest 预载。迁移 Job eureka-v2-migrate-31a9c2f6a73b 和授权 Job eureka-v2-grant-j5256 完成。Helm revision 17 已启用模型问答，API 冒烟通过。可回滚应用至 revision 16 并保留兼容迁移 0027。
- 在 revision 17 Worker 中使用部署模型配置，真实模型为「我今天有什么日程？」选中日历工具。日期探测在个人授权检查处被拒，当前缺少有效员工委托。本机钉钉客户端连接两次超时。待负责人在 Eureka 私聊完成 /authorize 后重测完整链路，本轮未取得真人验收证据。
- 续跑复查 revision 17，日历探测仍在有效员工委托检查处退出。新增暂存日历回复后撤权及重复领取回归，定向 13 项测试通过。真人验收等待本人授权恢复。
- 连续第三轮确认真人日历验收受员工授权阻塞。本轮在 revision 17 Worker 用运行账号仅查询授权状态，试点员工没有个人委托记录（absent），没有读取凭证或日程内容。等待员工通过 Eureka 单聊重新同意授权，再验收自然语言消息及同一任务的 OpenAPI 和出站结果。

### E-002/E-004 迁移 Eureka 边缘 Nginx

- 将 eureka-edge-nginx Deployment 及其同名 ConfigMap 从 default 迁到 eureka-dev。保留节点、hostNetwork、443 端口、TLS 挂载和路由配置。源停止监听后启动目标，目标 1/1 Ready、nginx -t 和 Eureka API 冒烟均通过，随后清理源 Deployment 和 ConfigMap。
- 节点上以原域名进行 TLS 探测，迁移前后 OAuth 回调的无参数请求均为 400，首页均为既有 502。本机公网基线请求未连通，本轮无外网实测证据。需回滚时先停止 eureka-dev 监听，再按现有配置在 default 重建同名资源。
- 将边缘 Nginx Deployment 纳入 Eureka Helm chart，通过 edgeNginx.enabled 启用。模板保留现网 hostNetwork、Recreate、节点约束和原 TLS 挂载，并引用命名空间内现有 ConfigMap。README 已记录首次接管与回滚。Helm lint 和 eureka-dev Kubernetes 服务端 dry-run 通过，集群实际 Helm 接管待按发布流程执行。

2026-12-01 E-002 部署预演（IN_PROGRESS）：Makefile、scripts/deploy.sh、README.md、tests/test_helm_image_placement.py 已调整。复用 release values，预演和执行共用 Helm 参数，预演失败时停止。make lint 通过，uv run --locked --group integration pytest -q 实测 291 项通过。make deploy IMAGE_TAG=20261201-b214 在 eureka-dev 服务端预演显示 API、Bot、Worker 均使用推送摘要，三者策略均为 Never。节点镜像可用性和实际 rollout 未验证；本次未执行升级或回滚，变更未提交。

2026-12-01 E-002 补充：push 日志确认 20261201-b214 对应部署摘要 80d16183b3a8。scripts/deploy.sh 使用 deploy/helm/registry-pull.yaml 清除旧 release 的预加载节点，显式环境 values 或 PRELOADED_IMAGE_NODE 仍可覆盖。API、runtime、migration 模板显式指定仓库模式 IfNotPresent。make deploy IMAGE_TAG=20261201-b214 服务端预演确认三个 Deployment 的摘要和策略，make lint 通过，集成依赖组全量测试 291 项通过。未执行 rollout，节点拉取及就绪待验；未提交。

### 2026-12-01 E-010/E-011 独立测试组织日历读写本地实测

- IN_PROGRESS。在独立自建测试组织（`EurekaLocal`，本地 HTTPS 回调 + 本地 PostgreSQL）完成单员工日历读写联调。
- 实测发现钉钉 `eventsview` 在查询窗口无日程时返回 HTTP 200 `{"requestId": "..."}` 且省略 `events` 字段；更新 `src/eureka/integrations/dingtalk/calendar.py` 兼容该空结果契约并保持缺失 `requestId` 或非法 `events` 类型仍判为 `unavailable`。
- 更新 `src/eureka/integrations/dingtalk/oauth.py` 与 `src/eureka/apps/worker.py`，仅在单员工日程写入试点开启时向该试点员工的 `/authorize` 邀请附带 `Calendar.Calendar.Read`、`Calendar.Event.Read`、`Calendar.Event.Write`。
- 实测结果（脱敏）：开通三项日历个人（SNS）权限并在私聊重新 `/authorize` 后，只读探测脚本 `scripts/probe-calendar-read.py` 首次返回 `no_match`（退出码 0）；随后通过私聊 `/propose-calendar` → 一次性 `/confirm-calendar` 创建一条单人无邀请测试日程，收到「日程已创建，并通过钉钉日历回查确认」回复；再次运行只读探测脚本返回 `ok`（退出码 0）。
- 未验证项：A/B 双员工跨账号日历隔离、多人会议邀请、远端 K8s 集群发布及故障注入仍待验收，E-010/E-011 保持 IN_PROGRESS。

### 2026-12-02 E-006/E-010/E-011/E-012 模型工具模块拆分

- IN_PROGRESS。将通讯录、日历和待办的模型工具定义与参数解析移到 src/eureka/tools 下的 profile_tools.py、calendar_tools.py 和 todo_tools.py，共享定义与 ToolProposal 放在 proposals.py。ChatPlanner 负责工具选择请求和返回校验，沿用现有 Gateway、任务和确认链路。
- 模拟模型响应比对重构前后 16 种工具开关组合、272 个场景，模型请求和提议结果一致。运行 python -m pytest -q tests/test_dingtalk_calendar.py tests/test_dingtalk_todo.py tests/test_robot_replies.py，48 项通过。使用独立临时目录运行 python -m pytest -q --tb=short --basetemp <独立目录>，301 项通过、16 项跳过，3 项健康探针受 Windows pass_fds 限制，1 项备份测试因查找 pg_dump 文件名失败。用拆分前的 Planner 复现这 4 项。
- 本轮为本地重构，真实钉钉联调及集群发布未执行。应用可回退至上一镜像，无数据库迁移。提交用 git log -1 -- src/eureka/agent/planner.py 定位。

### 2026-12-02 E-012 官方 OAuth 2.1 待办 MCP 个人待办查询通道接入

- IN_PROGRESS。先对 `https://mcp-gw.dingtalk.com/oauth/server/todo`（`https://mcp-gw2.dingtalk.com` OAuth 2.1 + PKCE `S256` + `refresh_token`）执行本地只读探测：实测 `get_user_todos_in_current_org` 返回 HTTP 200（`result.todoCards`，以 `finalStatusStage=0/2` 区分未完成/已完成，带 `hasMore` 分页），同时命中客户端手建个人待办与 `/personalTasks` 创建待办，且 `grant_type=refresh_token` 续期与轮换返回 HTTP 200。
- 新增迁移 `0029_todo_mcp_oauth`（`mcp_oauth_states`、`mcp_grants` 及独立加密表 `eureka_secrets.mcp_oauth_pending`、`eureka_secrets.mcp_tokens`，私聊命令 `/authorize-todo` 与回复模板 `authorize_todo_mcp_v1`）、`src/eureka/identity/mcp_authorization.py`、`src/eureka/integrations/dingtalk/todo_mcp.py`、`src/eureka/apps/mcp_oauth_callback.py` 及默认关闭的 Helm `todoMcp` 配置；接入 Tool Gateway 只读个人待办列表查询、自动续期（带并发撤权防复活校验）及 `/revoke` 同步清除；写操作仍保留既有确认、幂等与详情回查链路。
- 本地验证：单元测试 `169 passed, 14 skipped`（含 `tests/test_todo_mcp.py`），Helm lint 及 `todoMcp.enabled=true` 模板渲染通过（确认 Bot 不持有 MCP 密钥），PostgreSQL 集成测试 `29 passed`（含 `0029_todo_mcp_oauth` 升降级回环、`grant_runtime`、FastAPI OAuth 2.1 回调、重放拒绝、令牌刷新轮换与 `/revoke` 清除）。
- 未验证项：独立测试集群 `alpha-eureka-dev` 公网回调与钉钉客户端真人单聊端到端验收、A/B 跨用户隔离及钉钉侧平台撤权语义；V2-006 保持 Conditional，E-012 保持 IN_PROGRESS。

### 2026-12-03 E-011/C03 通用互动卡片确认与取消机制

- IN_PROGRESS。实测确认 `POST /v1.0/im/v1.0/robot/interactiveCards/send`（`StandardCard`）与 `PUT /v1.0/im/robots/interactiveCards` 均复用既有「企业内机器人发送消息」权限（零新增权限、零卡片搭建平台模板），而 `createAndDeliver` 与 `card/callbacks/register` 返回 HTTP 403（缺少 `Card.Instance.Write`）。
- 新增迁移 `0030_confirmation_cards`（为 `write_operations` 增加 `CANCELLED` 终态，并新增加密表 `eureka_secrets.confirmation_cards` 存储每张卡片的 256 位随机回调令牌摘要与 AES-GCM 上下文）、通用模块 `src/eureka/tasks/confirmation_card.py`、公网回调路由 `src/eureka/apps/card_callback.py`（默认关闭，通过 Helm `confirmationCard.enabled` 启用），并重构日程与待办确认统一复用 `ConfirmationCardSpec`，确保所有后续写入能力零重复样板直接复用同一卡片确认与取消链路。
- 安全与容错：关闭卡片转发（`enableForward=false`）；点击回调校验一次性令牌、`corpId`、`userId`、`cardBizId/outTrackId`、`plan_hash`、`confirmation_hash` 与当前个人授权；重复点击拒绝不重复入队；点击取消立即清除加密计划；`/revoke` 与过期清理同步回收卡片上下文；卡片发送失败或开关关闭时自动降级回文本确认。
- 本地验证：单元测试 `175 passed, 14 skipped`（含 `tests/test_confirmation_card.py`），PostgreSQL 集成测试 `138 passed`（1 项既有 Windows `pg_dump` 文件名差异除外，含 `0030_confirmation_cards` 升降级回环、`grant_runtime`、确认/取消/重复点击/跨主体/过期/撤权/失败降级全链路），Helm lint 与模板渲染通过。
- 真机验收（`alpha-eureka-dev` Revision 8，镜像 `fd44982`，`2026-12-03`）：修复钉钉 `callbackUrl` 不允许带 Query 参数的平台限制（改为路径令牌 `/alpha/callbacks/dingtalk/card/<token>` 并补齐按钮 `params`）后，真机钉钉单聊实测全部通过——点 **「取消」** 返回 `card callback outcome=cancelled card_updated=True`、卡片原地变为「🚫 已取消，未执行任何写入操作。」且 `write_operations.status=CANCELLED`（零写入）；点 **「确认执行」** 返回 `card callback outcome=confirmed card_updated=True`、卡片原地变为「✅ 已确认，正在执行并回查结果…」，随后完成创建并回查确认（`write_operations.status=VERIFIED`）。C03 标记为 `VERIFIED`；A/B 双员工真机跨账号隔离待后续补测。

### 2026-12-03 E-011/C03 在原确认卡片显示最终结果

- IN_PROGRESS。调整 `tasks/delivery.py`、`tasks/confirmation_card.py`、`apps/card_callback.py` 和 `integrations/dingtalk/reply.py`。日程和待办的终态 Outbox 优先更新原卡片，回查成功、未提交和结果无法确认沿用各自文案。回调和终态投递按同一卡片串行更新，避免迟到的点击回调覆盖终态。
- 原卡片不可用或钉钉明确拒绝更新时发送文本结果。更新结果不明时记录 Outbox `UNKNOWN`，避免钉钉可能已更新的情况下再发一条消息。
- 本地用工作区虚拟环境执行 `python -m pytest -q --basetemp <临时目录> tests/test_confirmation_card.py tests/test_inbox_postgres.py -k "confirmation_card or todo_worker_requeues_only_readback or calendar_write_uses_confirmed_resource"`，25 项通过。覆盖待办成功回查、已知失败、业务结果未知、卡片更新失败降级、卡片更新结果未知及原有日程与卡片确认回归。钉钉响应使用合成数据，数据库使用临时 PostgreSQL。
- 工作区全量 `python -m pytest -q --basetemp <临时目录>` 共 321 项通过、16 项跳过，3 项健康探针因 Windows 不支持 `pass_fds` 无法启动，1 项备份还原用例因 Windows 下的 `pg_dump.exe` 文件名匹配失败。
- 真实钉钉单聊终态更新待验收。本次无新增迁移，回滚可恢复上一版 API 和 Worker 镜像。提交主题为 `fix: show write results on confirmation cards`。

### 2026-12-03 E-011 自然语言修改与取消本人主日历单人日程

- IN_PROGRESS。复用已有 `Calendar.Event.Read`、`Calendar.Event.Write`（零新增权限、零新增数据库迁移）与 C03 通用互动卡片确认框架，补齐本人主日历单人非重复日程的修改与取消闭环。
- 新增模型工具 `propose_my_calendar_update` 与 `propose_my_calendar_cancel`（[calendar_tools.py](file:///e:/实习/eureka/src/eureka/tools/calendar_tools.py)），由可信服务端在 [gateway.py](file:///e:/实习/eureka/src/eureka/tools/gateway.py) `resolve_calendar_modification` 中按日期范围、标题关键词与可选开始时间确定性匹配本人主日历日程，0 命中或多条歧义直接返回加密提示而不创建写入；命中唯一日程后读取详情复核无其他参与人、非重复日程且本人有权操作，仅修改开始时间时自动保留原日程时长。
- [calendar_write.py](file:///e:/实习/eureka/src/eureka/integrations/dingtalk/calendar_write.py) 扩展 `calendar.update`（`PUT .../events/{eventId}` + `GET` 全字段回查）与 `calendar.delete`（`DELETE .../events/{eventId}` + `GET` 404/`cancelled` 回查），确认卡片自动展示原时间/变更对比并由终态投递原位刷新为「日程已修改 / 已取消，并通过钉钉日历回查确认。」。
- 本地验证：全量单元测试 `181 passed, 14 skipped`（含 [test_calendar_modify.py](file:///e:/实习/eureka/tests/test_calendar_modify.py)），定向 PostgreSQL 集成测试 `7 passed`（覆盖日程修改/取消确认卡片、PUT/DELETE 派发、独立回查与原位终态刷新）。
- 真机验收（`alpha-eureka-dev` Revision 10，镜像 `4b5693c`，`2026-12-03`）：钉钉单聊实测完成「创建日程 → 修改时间（`10:00-11:00` 改到 `15:00-16:00` 自动保留 1 小时时长）+ 改地点（`A会议室`）→ 取消日程」全链路；取消确认卡片显示修改后的原时间 `2026-12-04 15:00-16:00` 与地点 `A会议室`，点击确认后原卡片原位刷新为「日程已取消，并通过钉钉日历回查确认。」。
- 模糊意图优化：将 `target_summary` 改为可选并在服务端支持日期窗口/泛指词（如「会议」「日程」）自动匹配或列出候选项消歧，真实模型 4/4 用例（「取消明天的会议」「把明天的日程改到下午4点」「取消明天上午10点的会」「把明天下午的日程地点改到B会议室」）均直接命中修改/取消工具，不再回落 `/help`。

### 2026-12-03 E-011 原生多选表单卡片与日程批量创建/修改/取消

- IN_PROGRESS。开通 `Card.Instance.Write` 后，复用钉钉官方新版互动卡片接口（`POST /v1.0/card/instances/createAndDeliver` + `PUT /v1.0/card/instances`）与公有内置表单模板 `c2a6355b-9724-4f7e-9653-d33fcb3311bb.schema`（原生 `MULTI_CHECKBOX_GROUP` 客户端本地勾选、单次 Stream `/v1.0/card/instances/callback` 提交、关闭转发 `supportForward: false`），零卡片搭建平台配置即可支撑有界批量操作（上限 `MAX_BATCH_ITEMS=10`）。
- 新增迁移 `0031_batch_selections`（扩展 `event_inbox` 命令 `calendar_batch`、私聊回复模板 `batch_selection_v1`/`batch_result_v1`、排除 `batch_selection_v1` 出 `reply_outbox_terminal_unique` 索引，新增 `public.batch_selections` 与加密表 `eureka_secrets.batch_selection_payloads` 并更新 `grant_runtime`）、通用状态机 [batch_selection.py](file:///e:/实习/eureka/src/eureka/tasks/batch_selection.py)、Stream 卡片回调处理 [bot.py](file:///e:/实习/eureka/src/eureka/apps/bot.py)、卡片投递与原地结果刷新 [delivery.py](file:///e:/实习/eureka/src/eureka/tasks/delivery.py) 及默认关闭的 Helm 开关 `formCard.enabled`。
- 模型工具与网关路由：新增 `propose_my_calendar_batch_create`（2–10 条批量创建，卡片默认全选）及 `propose_my_calendar_update.offset_minutes`（如「都延后 1 小时」相对顺延/提前）；当修改或取消命中 2–10 条本人单人非重复日程且 `formCard.enabled=true` 时，自动生成未默认勾选的多选卡片（自动跳过多人/重复日程），提交后以 `CONFIRMED -> RUNNING` 单次派发围栏逐条执行并做独立 `GET` 回查，最终原地刷新卡片展示每条结果；崩溃重领不重复写入，`/revoke` 与过期清理同步清除加密载荷。
- 本地验证：全量单元测试 `191 passed, 14 skipped`（含 [test_batch_selection.py](file:///e:/实习/eureka/tests/test_batch_selection.py)），全量 PostgreSQL 集成测试 `145 passed, 2 skipped`（含 `0031_batch_selections` 升降级回环、`grant_runtime` 与 `test_batch_selection_form_card_end_to_end`，1 项既有 Windows `pg_dump` 除外），Helm lint 与 `formCard.enabled=true` 模板渲染通过；真实模型（`deepseek-flash`）7/7 用例准确路由到批量创建、单条创建、相对顺延修改、批量改地点、批量取消、模糊取消与只读查询。
- 未验证项：A/B 双员工跨账号批量隔离与故障注入待后续补测。
- 真机验收（`alpha-eureka-dev` Revision 12–13，镜像 `b20b210` → `2ed6176`，`2026-12-03`）：修复钉钉 `MULTI_CHECKBOX_GROUP` 首项 `value="0"` 不显示勾号及 `defaultValue` 对象格式阻塞勾选的问题（改用 `opt_1`/`opt_2`... 非数字选项值并移除 `defaultValue`），并过滤非业务卡片回调后，钉钉单聊实测完整通过 **批量创建**（创建「评审会」「周会」）、**批量修改**（从 4 条日程中勾选 2 条顺延 1 小时并改地点到 A 会议室，`2/2 已回查确认`）与 **批量取消**（勾选取消并回查确认），最终仅原地更新卡片展示终态（仅在卡片更新失败时降级文本）。

### 2026-12-04 E-001/E-012 自建应用 DWS 设备授权 PoC

- DONE（仅本次单员工只读 PoC）。使用 `alpha-eureka-dev` 已安装的 Eureka 测试应用和校验过 SHA-256 的 DWS `v1.0.71`，在本机独立临时目录运行 `dws auth login --device --no-browser`。临时脚本仅从已确认的测试安装读取所需绑定，凭证不进入源码或日志。
- 首次取得设备授权链接，但钉钉授权页面拒绝 `redirect_uri`。测试应用管理员保留原有登记并添加钉钉官方登录地址后，浏览器显示授权成功，后续两次试验均完成换票并进入组织 CLI 准入。未启动 Eureka 公网回调。
- 早期诊断试验在 CLI 准入阶段以退出码 `2` 结束，脱敏结果为 `DWS_ORGANIZATION_OR_USER_NOT_ENABLED`。随后沿用同一自建应用与试点员工复测，设备授权和 CLI 准入通过（退出码 `0`）。`dws profile list` 返回唯一的 alpha 组织 Profile，`dws contact user get-self` 在线回查与试点员工绑定一致。
- 在核对组织与本人身份后执行 `dws todo +get-my-tasks --page 1 --size 1 --status false --format json`，成功返回 1 条未完成待办，`hasMore=true`，未记录待办正文。待办类型覆盖、双员工隔离、刷新、平台撤权及机器人端接入仍未验证。
- 清理已验证。CLI 本地重置未成功，随后删除该次测试独立 Windows 凭证命名空间的 4 条值，复查剩余 0 条且临时授权目录均不存在。此次仅更新 WBS 和能力矩阵，未修改应用代码或部署，未执行远端注销或任务写入。基线 Git `117b814`，证据尚未提交。

### 2026-12-04 E-001/E-012 Python 直调 DWS 待办 MCP PoC

- DONE（仅本次单员工只读 PoC）。复用 alpha 测试应用和试点员工，按 DWS v1.0.71 源码实现设备码请求、员工扫码、后端轮询、OpenAPI 换票及 CLI 准入检查。Python HTTP 客户端全程运行于本机，未启用 Eureka 公网回调。
- 直接对钉钉 MCP 网关调用 `get_current_user_profile`，核对组织与试点员工身份后，仅调用一次 `get_user_todos_in_current_org`。第 1 页大小为 1，筛选本人作为执行人的未完成待办，实际返回 1 条，`hasMore=true`。待办内容和凭证未写入记录。
- 首次直调已通过换票和 CLI 准入，本人资料解析未匹配，未发待办请求。按官方 `result[].orgEmployeeModel` 结构解析后，同一试点账号复测通过。另以合成响应验证 6 个场景，包括 CLI 拒绝、组织和员工不匹配时停止和分页格式错误时报告失败。
- 独立复现脚本 `probe-dws-device-mcp.py` 已按要求移出仓库本地留存（不提交至远端）。PoC 未启动 DWS CLI，未创建员工临时目录或写入持久凭证。跳过部署，无服务变更需回滚。基线 Git `117b814`。双员工隔离、刷新、撤权以及机器人接入仍待验证。

### 2026-12-04 E-004/E-012 浏览器 OAuth 凭证复用 PoC

- DONE（仅本次单员工只读 PoC）。试点员工在 alpha Eureka 单聊执行 `/authorize` 并完成现有浏览器回调。测试前无有效委托，入库后在 `alpha-eureka-dev` 的 Worker 内用 `CredentialCipher.active_credential` 按组织、安装和试点员工读取该委托，网络调用前复查凭证仍为当前有效委托。
- 用 `kubectl exec -i` 在该 Worker 的 Python 环境运行只读探针，使用镜像已有的 `requests`。同一枚 E-004 Access Token 通过原 OpenAPI 本人核验、`GET /cli/cliAuthEnabled` 和 MCP `get_current_user_profile`，后者回查组织和试点员工均匹配。随后直接调用待办 MCP `get_user_todos_in_current_org`，第 1 页大小为 1，实际返回 1 条本人作为执行人的未完成待办，`hasMore=true`。
- 本次凭证来源是 E-004 浏览器回调。只有一次员工授权，无单独的 DWS 设备授权、DWS 进程或员工临时目录。探针未写数据库或待办，令牌和业务内容留在 Worker 内存。当前证据仅覆盖上述两个 DWS MCP 服务端点，独立 OAuth 2.1 MCP 端点、其他工具、A/B 隔离、续期与撤权联动待验证。
- 更新 WBS、能力矩阵和候选决策证据，未改应用代码、部署或准入状态，无服务变更需回滚。基线 Git `117b814`，证据尚未提交。

### 2026-12-04 E-004/E-012 浏览器 OAuth 续期实测

- DONE（仅钉钉侧单员工早期刷新 PoC）。使用 alpha Eureka 自建应用、已登记回调及 `openid corpid` scope，试点员工在独立窗口完成浏览器授权。探针只接收匹配本次 state 的授权码，在 alpha Worker 内换票和刷新，未修改已有 `/authorize` 委托记录。测试浏览器临时目录已清理。
- `POST /v1.0/oauth2/userAccessToken` 首次换票和 `grantType=refresh_token` 续期均返回 HTTP 200。Access Token 与 Refresh Token 均轮换，新 Access Token 有效期为 7200 秒。刷新前后均通过 OpenAPI 本人核验、`/cli/cliAuthEnabled`、MCP 本人资料与只读待办查询，每次返回 1 条且 `hasMore=true`。令牌与业务内容均未写入证据。
- 现有 E-004 运行链路仍只保存 Access Token。Refresh Token 加密持久化、同员工并发刷新及与撤权竞争的运行验证属于后续接入范围。未修改应用代码、部署或平台设置。

### 2026-12-04 E-004/E-012 同进程 A/B 凭证与撤权模拟

- DONE（合成验证），双员工钉钉真机 BLOCKED。alpha 的日程与待办试点配置只指向一位员工，当前安装只有一份有效委托。应负责人要求，以两个合成员工和合成 MCP 数据复现，真实 alpha 员工未被撤权。
- 使用临时 PostgreSQL 并迁移至项目现有 head，以 `CredentialCipher` 为每位员工加密保存不同委托。一个 Python 进程共用同一个 HTTP 客户端，以 MockTransport 模拟 CLI 准入及钉钉 MCP。A、B 交替查询四次，均只返回本人待办；交叉传入对方 Token 的两次请求均在本人核验处拒绝，待办调用为 0。
- 以真实 Eureka 私聊 `/revoke` 事件入口和撤权处理器撤销合成员工 A。A 的委托与密文清除，原凭证引用失效，后续外部请求为 0。B 保留同一凭证引用并读到相同的本人待办。钉钉平台撤权与真实 B 的资源可见性仍待验。
- 本地 PoC 进程退出码为 0。以独立 `--basetemp` 运行 `python -B -m pytest -q tests/test_inbox_postgres.py::test_private_stream_revokes_only_requester_and_binds_reply`，两项现有撤权回归通过。测试数据库已停止并移除。仅更新测试记录，未改应用代码或部署。基线 Git `117b814`，证据尚未提交。

### 2026-12-04 E-004/E-012 方案 A 正式接入：复用 E-004 委托与直调 DWS MCP（不保留 CLI 版本一）

- IN_PROGRESS（本地代码、迁移、单测、临时 PostgreSQL 集成测试与 Helm 校验完成；远端集群部署、迁移与真机单聊验收待执行）。按确认方案 A 放弃版本一 DWS CLI 子进程路线，直接复用现有 E-004 浏览器 `/authorize` 个人委托凭证接入钉钉 DWS MCP 网关，不新增生产依赖（继续使用 `requests`），并将本机探测脚本移出仓库避免提交到远端。
- 数据库与凭证生命周期：新增迁移 [0032_delegated_refresh_tokens.py](../migrations/versions/0032_delegated_refresh_tokens.py) 为 `eureka_secrets.delegated_tokens` 增加可空加密列 `sealed_refresh_token`；更新 [grant_runtime.py](../src/eureka/apps/grant_runtime.py) 授予运行角色对 `delegated_tokens` 的 `UPDATE` 权限（仍拒绝修改 `installations`）；扩展 [vault.py](../src/eureka/identity/vault.py) 独立 AAD 用途 `delegated-refresh-token` 与 `read_delegated_grant`，扩展 [oauth.py](../src/eureka/integrations/dingtalk/oauth.py) 与 [oauth_callback.py](../src/eureka/apps/oauth_callback.py) 保存并轮换 `refresh_token`，并在 [authorization.py](../src/eureka/identity/authorization.py) 提供安装锁内原子续期 `refresh_personal_grant`（拒绝复活已被 `/revoke` 或替换的旧凭证）。
- 直调 DWS MCP 适配器与网关接线：新增可扩展客户端 [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py)（强校验 `https://*.dingtalk.com` 域名白名单、512KB 有界读取、`CLI` 准入核验、通讯录 MCP `get_current_user_profile` 唯一组织与本人身份核验、`DwsTodoMcpSource` 分页去重与途中撤权拦截，支持通过环境变量覆盖端点并保留 `extra_servers` 静态扩展口）；接入 [gateway.py](../src/eureka/tools/gateway.py)（`resolve_active_delegated_token` + `read_todo_dws_mcp_pilot`）、[profile_check.py](../src/eureka/tasks/profile_check.py)、[todo_read_reply.py](../src/eureka/tasks/todo_read_reply.py)（拒绝时引导 `/authorize`）、[delivery.py](../src/eureka/tasks/delivery.py) 与 [worker.py](../src/eureka/apps/worker.py)；新增默认关闭的 Helm 配置 `dwsMcp.enabled`（[values.yaml](../deploy/helm/eureka/values.yaml)、[runtime.yaml](../deploy/helm/eureka/templates/runtime.yaml)、[_runtime.tpl](../deploy/helm/eureka/templates/_runtime.tpl)），仅注入 Worker 容器，Bot 与 API 不接触。
- 本地测试结果（合成 HTTP + 真实临时 PostgreSQL）：
  - 单元测试：`tests/test_dws_mcp.py`、`tests/test_dingtalk_oauth.py`、`tests/test_todo_mcp.py` 共 `29 passed`；
  - 临时 PostgreSQL 集成测试：`tests/test_dws_mcp_postgres.py` `3 passed`（覆盖 `0032` 升降级回环、`grant_runtime`、临期自动续期轮换、续期与 `/revoke` 竞态、A/B 双员工同进程隔离与交叉拒绝、私聊 `model_query` 到待办回复端到端）；
  - 既有集成回归：`tests/test_inbox_postgres.py` 相关 OAuth / todo / revoke / model_query / readiness 回归通过（`test_oauth_readiness_requires_migrated_database` 单独复测通过；仅既有 Windows 多线程压测 `test_concurrent_queue_load_with_runtime_role` 存在 barrier 超时）；
  - Helm 校验：`helm lint deploy/helm/eureka` 0 failed，`test_helm_image_placement.py` 4 passed（验证 `dwsMcp.enabled` 默认关闭、缺前置条件报错、开启后仅注入 Worker）。
- 未验证项与上线步骤：远端镜像构建、在目标命名空间执行迁移 `0032` 与 `--grant-runtime`、创建 `dwsMcp.secretName` 并开启 `dwsMcp.enabled=true`、真机单聊验证单员工及 A/B 双员工待办读取与续期/撤权；回滚只需关闭 `dwsMcp.enabled=false` 回退镜像，迁移 `0032` 新增可空列向后兼容旧版应用。
- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 15，本地提交 `71868c0`，不可变镜像 digest `sha256:7f6d209b7d78d048ad79062b267bdfd49d97e25521d6b124ffcd8c6e76883348`，`2026-12-04`）：已创建 `alpha-eureka-dws-mcp` Secret，完成迁移 Job `alpha-eureka-v2-migrate-7f6d209b7d78`（`0032_delegated_refresh_tokens`）与赋权 Job `alpha-eureka-v2-grant-7xmkh`（`eureka_alpha_runtime`），Helm 升级至 Revision 15 并开启 `dwsMcp.enabled=true`。`api`/`bot`/`worker` 三个 Deployment 全部 `1/1 Running`（0 重启），`/health/live` 与 `/health/ready` 均返回 200，容器核验 `worker_dws_mcp_loaded=True`（`actor_count=1`）且 `bot_has_dws_mcp=False`。回滚路径：`helm rollback alpha-eureka-v2 14 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`（无需降级 `0032`）。
- 真机验收（`alpha-eureka-dev` Revision 15，`2026-12-04 16:22`）：试点员工在 alpha Eureka 单聊自然语言查待办，经 Agent Loop + Tool Gateway 复用 E-004 委托直调 DWS MCP，成功收到「你在本组织的未完成待办」私聊回复（共返回 4 条未完成待办，含截止时间与优先级，未记录业务原文）。本轮顺手更新 `/help` 按实际已准入员工动态展示日程/待办自然语言用法与确认提示（`test_robot_replies.py` 14 passed），准备滚动升级至 Revision 16。真实双员工 A/B 隔离与平台级撤权待后续补测。

### 2026-12-02 E-002/E-003 测试集群单聊回复恢复

- IN_PROGRESS。eureka-dev 的 Helm revision 21（镜像 digest 前缀 `78e68e7c97ce`）已运行新版。Bot 接收了两条单聊回调。Worker 清理过期数据时因 `eureka_secrets.todo_read_replies` 缺失报 `UndefinedTable`，进入 CrashLoopBackOff。运行账号只读检查确认 0027 新表存在、0028 新表缺失，积压一条帮助请求和一条模型查询。
- `make test` 共 321 项通过。在临时 PostgreSQL 验证 0027 → 0028、运行角色授权、过期数据清理及升级前排队的帮助请求处理。经负责人批准，使用同一镜像依次运行 `scripts/migrate.sh` 与 `scripts/migrate.sh --grant-runtime`，两项 Job 均完成。运行账号核实对新表具有 SELECT、INSERT、DELETE 权限。
- 使用 `kubectl rollout restart deployment/eureka-v2-worker` 跳过重启退避。API、Bot、Worker 均已 rollout 就绪，Worker 新 Pod 零重启，`scripts/smoke-test.sh` 通过。队列清空，帮助请求 SUCCEEDED，模型查询返回 CredentialRevoked 授权提示，钉钉 OpenAPI 对两条回复均返回受理回执。客户端显示及个人授权后的模型和办公工具链路待复验。
- 变更文件为 DEVELOP.md、WBS、能力矩阵和 ADR，仅更新记录与发布步骤。回滚应用前核对与当前表结构的兼容性，保留前向迁移与已入库记录。本次发布继续使用现有镜像，文档变更未提交。

- E-003 IN_PROGRESS. Unsupported Stream messages use the existing help Inbox and Outbox path. Help replies include text-message guidance for private chats and text-command guidance for group mentions. Changed `inbound.py`, `reply.py`, and `test_inbox_postgres.py`. Ran `.venv/bin/python -m pytest -q tests/test_inbox_postgres.py tests/test_robot_replies.py -k 'unsupported_stream or stream_callback_contract or recipient_and_receipt or help_outbox_atomic'` with 5 passed. Coverage includes routing, replay, and admission checks. Live DingTalk and Kubernetes remain unverified for this change. No deployment, migration, or commit. Rollback is a code revert.

### 2026-12-07 E-007/C05 通讯录找人（DWS 通讯录 MCP + EntitySource 消歧）

- IN_PROGRESS（`alpha-eureka-dev` 只读接口探测、本地代码、迁移 `0033`、单测与临时 PostgreSQL 集成测试均通过；远端构建部署、迁移及真机单聊/双员工验收待执行）。
- 接口实测结论（[E-007 候选记录](evidence/E-007/provider-candidates.md)）：在 `alpha-eureka-dev` Worker 内使用 E-004 委托凭证（同时触发自动续期通过）探测，`OpenAPI POST /v1.0/contact/users/search` 返回 `HTTP 403 Forbidden.AccessDenied.AccessTokenPermissionDenied`；同凭证直调 `DEFAULT_CONTACT_MCP_URL` 成功通过 `cliAuthEnabled` 与 `tools/list`，实测 `search_user_by_key_word` 返回 `{"userId": [...]}`（无匹配为 `[]`），`get_user_info_by_user_ids` 返回受组织可见性控制的 `orgEmployeeModel`（含 `orgUserId`、`orgUserName`、`depts[].deptName`、`orgTitle`，不可见/无效 ID 返回空占位对象）。
- 实现变更：
  - 新增只读探针 [scripts/probe-contact-search.py](../scripts/probe-contact-search.py)（脱敏输出，零 PII）；
  - 新增 [dws_contacts.py](../src/eureka/integrations/dingtalk/dws_contacts.py) 实现 `DwsContactMcpSource`（遵循 [entities.py](../src/eureka/workplace/entities.py) `EntitySource` 协议，复用 `resolve_entities()`：唯一精确命中 `resolved`、同名或模糊命中 `clarify`、超过 `MAX_CONTACT_CANDIDATES=10` 截断返回 `partial`、不可见占位过滤为 `no_match`、跨租户或途中撤权立即 `denied`，仅提取姓名/部门/职位，过滤手机号邮箱工号等 PII）；
  - 新增 [gateway_contacts.py](../src/eureka/tools/gateway_contacts.py) 并经 [gateway.py](../src/eureka/tools/gateway.py) 导出；扩展 [profile_tools.py](../src/eureka/tools/profile_tools.py)（`search_org_contacts`）、[proposals.py](../src/eureka/tools/proposals.py)、[planner.py](../src/eureka/agent/planner.py)（`contact_search_enabled` 门控）；
  - 新增迁移 [0033_contact_read_reply.py](../migrations/versions/0033_contact_read_reply.py)（`eureka_secrets.contact_read_replies` 与 Outbox 模板 `contact_read_v1`）、[contact_read_reply.py](../src/eureka/tasks/contact_read_reply.py)、并更新 [grant_runtime.py](../src/eureka/apps/grant_runtime.py)、[vault.py](../src/eureka/identity/vault.py)、[authorization.py](../src/eureka/identity/authorization.py)（`/revoke` 联动清理）、[profile_check.py](../src/eureka/tasks/profile_check.py)、[delivery.py](../src/eureka/tasks/delivery.py)、[reply.py](../src/eureka/integrations/dingtalk/reply.py)（动态 `/help` 补充「找同事」）及 [worker.py](../src/eureka/apps/worker.py)。
- 本地验证（合成 HTTP + 临时 PostgreSQL 16）：
  - 单元测试：`204 passed, 15 skipped`（含新增 [tests/test_dws_contacts.py](../tests/test_dws_contacts.py) 7 项与更新后的 [tests/test_robot_replies.py](../tests/test_robot_replies.py)）；
  - PostgreSQL 集成测试：[tests/test_dws_contacts_postgres.py](../tests/test_dws_contacts_postgres.py) + [tests/test_dws_mcp_postgres.py](../tests/test_dws_mcp_postgres.py) 共 `4 passed`（覆盖 `0033` 升降级回环、`grant_runtime` 最小权限、端到端 `model_query` 同名部门消歧、A 可见/B 不可见同进程隔离与 `/revoke` 阻断投递）；[tests/test_inbox_postgres.py](../tests/test_inbox_postgres.py) 关键回归 `7 passed`。
- 部署与回滚：按 [DEVELOP.md](../DEVELOP.md) 含迁移发布流程，构建并推送新镜像后先依次执行 `scripts/migrate.sh`（升级到 `0033_contact_read_reply`）与 `scripts/migrate.sh --grant-runtime`，再升级应用并在 `alpha` 单聊验收「帮我找<姓名>」；回滚可回退应用镜像（`0033` 新增表与模板约束向后兼容旧版）。C05 在完成真机单聊及 A/B 可见性验收前保持 `UNVERIFIED`。
- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 17，提交 `4121275`，不可变镜像 digest `sha256:18a4ad44ee792f1809c85a027319ad3ecec72a93381a2f372cbabcc24f3df703`，`2026-12-07`）：依次完成迁移 Job `alpha-eureka-v2-migrate-18a4ad44ee79`（`0033_contact_read_reply`）与赋权 Job `alpha-eureka-v2-grant-trmsg`（`eureka_alpha_runtime`），Helm 升级至 Revision 17；`api`/`bot`/`worker` 均 `1/1 Running`（0 重启），API `/health/live` 与 `/health/ready` 均返回 200，Worker 无启动报错。部署后在 Worker 内运行只读探针 [scripts/probe-contact-search.py](../scripts/probe-contact-search.py) 返回退出码 `0`（`cli_admission=allowed`、`openapi_search_http=403`、`dws_contact_status=resolved candidate_count=1 has_hint=True`、`dws_contact_empty_status=no_match empty_count=0`），并用真实部署模型验证「帮我找李明」命中 `workplace.people.search`（`query=李明`）。回滚路径：`helm rollback alpha-eureka-v2 16 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`（无需降级 `0033`）。真机单聊回复与双员工 A/B 可见性隔离待验收。

### 2026-12-07 E-010/E-011/C12+C13 多人会议邀请、重名选人与忙闲核验

- IN_PROGRESS（`alpha-eureka-dev` 实测接口契约、本地代码、迁移 `0034`、单测与临时 PostgreSQL 端到端集成测试均通过；远端构建部署、迁移 `0034` 与真机双员工拉会验收待执行）。
- `alpha-eureka-dev` 实测接口证据：
  - `POST https://oapi.dingtalk.com/topapi/v2/user/get`（应用凭证）成功将 C05 返回的 `staffId` 映射为 `unionId`（HTTP 200、`errcode=0`、与本人 `unionId` 匹配）；
  - `GET /v1.0/calendar/users/{unionId}/calendars/primary/events` 确认 `attendees[].id` 即参会人 `unionId`（含 `displayName`、`isOptional`、`responseStatus`、`self`）；
  - `POST /v1.0/calendar/users/{unionId}/querySchedule` 对当前应用返回 `HTTP 403 Forbidden.AccessDenied.AccessTokenPermissionDenied`，明确提示缺少 `Calendar.EventSchedule.Read`。
- 实现变更：
  - 新增 C12 忙闲与 `staffId -> unionId` 适配器 [calendar_freebusy.py](../src/eureka/integrations/dingtalk/calendar_freebusy.py)（`query_freebusy()` 支持 `200` 冲突/空闲/单人错误解析与 `403` 如实提示缺少 `Calendar.EventSchedule.Read`，绝不把查不到伪装为空闲）；
  - 新增迁移 [0034_meeting_attendee_selection.py](../migrations/versions/0034_meeting_attendee_selection.py) 扩展 `batch_selections.kind` 支持 `'meeting_attendees'`，复用通用原生多选表单卡（`MULTI_CHECKBOX_GROUP`）承接重名/多候选参会人二次选择；
  - 新增 [gateway_meeting.py](../src/eureka/tools/gateway_meeting.py) 串联 C05 `DwsContactMcpSource` 找人消歧、重名多选卡、`resolve_staff_union_ids()` 与 C12 `query_freebusy()`；
  - 扩展 [calendar_request.py](../src/eureka/tasks/calendar_request.py)、[calendar_write.py](../src/eureka/integrations/dingtalk/calendar_write.py)、[calendar_confirmation.py](../src/eureka/tasks/calendar_confirmation.py)、[calendar_jobs.py](../src/eureka/tasks/calendar_jobs.py)、[batch_selection.py](../src/eureka/tasks/batch_selection.py)、[delivery.py](../src/eureka/tasks/delivery.py)、[calendar_tools.py](../src/eureka/tools/calendar_tools.py)、[planner.py](../src/eureka/agent/planner.py)、[profile_check.py](../src/eureka/tasks/profile_check.py)、[gateway_calendar.py](../src/eureka/tools/gateway_calendar.py)、[gateway.py](../src/eureka/tools/gateway.py) 与 [reply.py](../src/eureka/integrations/dingtalk/reply.py)：确认卡展示完整参会人名单（含部门）与忙闲核验结论，点确认后携带 `attendees: [{"id": unionId}]` 创建并发出邀请，独立 `GET` 回查严格核对受邀参会人 `unionId` 集合（缺任一人不标记 `VERIFIED`），通过后原位刷新确认卡。
- 本地测试结果：
  - 全量单元测试：`208 passed, 15 skipped`（含新增 [tests/test_meeting_invite.py](../tests/test_meeting_invite.py)）；
  - 临时 PostgreSQL 16 集成测试：[tests/test_meeting_invite_postgres.py](../tests/test_meeting_invite_postgres.py) `2 passed`（覆盖迁移 `0034` 升降级回环、唯一参会人 + 403 忙闲如实提示 + 缺人回查重试 + 完整回查原位刷卡、以及重名多选卡 → 选定参会人 → 忙闲冲突提示 → 确认卡全链路）。
- 部署与回滚：按 [DEVELOP.md](../DEVELOP.md) 含迁移发布流程，构建推送后先执行 `scripts/migrate.sh`（升级到 `0034_meeting_attendee_selection`），再升级应用（`0034` 仅放宽 `kind` CHECK 约束，向后兼容旧版应用；回滚只需回退应用镜像）。真实拉人建会与忙闲 `Calendar.EventSchedule.Read` 开通后实测待完成，C12/C13 保持 `UNVERIFIED`。
- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 18，提交 `75b40f4`，不可变镜像 digest `sha256:e0e714bff21261e03171e8a4b927a5f20f19474777e5b2c5a9825acfd2e773d0`，`2026-12-07`）：依次完成迁移 Job `alpha-eureka-v2-migrate-e0e714bff212`（`0034_meeting_attendee_selection`）与赋权 Job `alpha-eureka-v2-grant-7kf59`（`eureka_alpha_runtime`），Helm 升级至 Revision 18；`api`/`bot`/`worker` 均 `1/1 Running`（`0` 重启），API `/health/live` 与 `/health/ready` 均返回 200，Worker 无启动异常、Bot Stream 正常连接；部署后在 Worker 内用真实模型验证「明天下午3点约李明和王芳开项目评审会」直接命中 `workplace.calendar.propose_event`（`attendees=('李明', '王芳')`）。回滚路径：`helm rollback alpha-eureka-v2 17 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`（无需降级 `0034`）。真机单聊约同事建会与受邀人端推送实测待完成。
- `2026-12-07` C12 忙闲核验切至 DWS 日历 MCP（解决 `alpha` 缺 `Calendar.EventSchedule.Read` 权限问题）：
  - `alpha-eureka-dev` 只读实测证据：在 Worker 内用当前 E-004 委托 Token 探测 DWS 日历 MCP（`SERVER_CALENDAR` / `query_busy_status`，入参为 `staffId` 列表 + 毫秒时间戳）返回 `HTTP 200`（`isError=false, success=true`）；实测本人返回定时 `BUSY` 与全天 `date`（`end.date - start.date == 1`）占用段，同组织其他同事返回定时 `TENTATIVE` 占用段，无效/不可见 `staffId` 返回 `userId: null` 与全空占位项。
  - 实现变更：在 [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py) 静态登记 `SERVER_CALENDAR`（支持可选 `EUREKA_DWS_MCP_CALENDAR_URL` 覆盖，同步更新 [_runtime.tpl](../deploy/helm/eureka/templates/_runtime.tpl)）；在 [calendar_freebusy.py](../src/eureka/integrations/dingtalk/calendar_freebusy.py) 新增 `query_freebusy_dws_mcp()`（先验组织 CLI 准入与本人身份、复核凭证未撤权，兼容 `dateTime` 与全天 `date`、`BUSY`/`TENTATIVE` 展示，将 `userId: null` 或空字段严格归类为 `unknown` 绝不伪造空闲）；在 [gateway_meeting.py](../src/eureka/tools/gateway_meeting.py)、[gateway_calendar.py](../src/eureka/tools/gateway_calendar.py)、[gateway.py](../src/eureka/tools/gateway.py) 与 [worker.py](../src/eureka/apps/worker.py) 优先走 DWS 日历 MCP（未启用 `dws_mcp` 时保留 OpenAPI 兜底），覆盖直接建会与重名多选卡回流两条路径。
  - 本地验证：单元测试 `209 passed, 15 skipped`（含新增 DWS 日历 MCP 全天/待定/占位/撤权用例），临时 PostgreSQL 16 集成测试 [tests/test_meeting_invite_postgres.py](../tests/test_meeting_invite_postgres.py) `2 passed`，`helm lint deploy/helm/eureka` `0 failed`（无需新增数据库迁移）。
  - 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 19，提交 `4d7379f`，不可变镜像 digest `sha256:c92d4edbd90cacc2900c72f7e33a142fc03e852ea3b8fb4a922e59f348f0235c`，`2026-12-07`）：无新增迁移，Helm `--reuse-values` 升级至 Revision 19；`api`/`bot`/`worker` 均 `1/1 Running`（`0` 重启），API `/health/live` 与 `/health/ready` 均返回 200，Bot Stream 正常、Worker 无报错；在 Worker 内运行只读 `query_freebusy_dws_mcp()` 实测：`2026-12-08 15:20-15:50` 命中真实冲突返回 `status=ok`（`存在冲突：本人（15:00-15:30 忙碌）`），空闲时段返回 `status=ok`（`已查忙闲：所有参会人在该时段均空闲`）。回滚路径：`helm rollback alpha-eureka-v2 18 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`。
  - 清理残留（`2026-12-07`）：按负责人确认移除原 OpenAPI `querySchedule` / `Calendar.EventSchedule.Read` 兜底残留（`calendar_freebusy.py`、`gateway_meeting.py`、`gateway.py` 及对应单测），C12 统一收口为单一 DWS 日历 MCP `query_busy_status` 通道。
- `2026-12-07` 官方钉钉 AI 流式进度卡片（实时工具执行轨迹，无假百分比）：
  - 移除早期 `StandardCard` 假百分比废稿（删除 `progress_card.py`、`test_progress_card.py` 及 `StandardCard` 进度方法），统一采用钉钉官方 AI 流式卡片方案：[ai_card_stream.py](../src/eureka/tasks/ai_card_stream.py)（`AICardStreamReporter` + `render_activity_markdown`）与 [reply.py](../src/eureka/integrations/dingtalk/reply.py) 的 `start_ai_card` / `stream_ai_card` / `finish_ai_card`（`POST /v1.0/card/instances/createAndDeliver`、`PUT /v1.0/card/streaming`、`flowStatus` `1 -> 3/5`，默认模板 `382e4302-551d-4880-bf29-a30acfab2e71.schema`，`EUREKA_AI_CARD_ENABLED=1` 开关控制）。
  - 接入 [profile_check.py](../src/eureka/tasks/profile_check.py)、[gateway_meeting.py](../src/eureka/tools/gateway_meeting.py)、[batch_selection.py](../src/eureka/tasks/batch_selection.py)、[gateway_calendar.py](../src/eureka/tools/gateway_calendar.py) 与 [worker.py](../src/eureka/apps/worker.py)：实时展示当前实际执行的工具步骤、查找对象、阶段结果与实测耗时（仅多参会人查找 `i/N` 与批量日程执行 `i/N` 展示真实计数）。
  - `alpha-eureka-dev` 实测证据：开通 `Card.Streaming.Write` 后复测官方预置 AI 卡片模板 `382e4302-551d-4880-bf29-a30acfab2e71.schema`：`POST /v1.0/card/instances` 返回 `HTTP 200`，`PUT /v1.0/card/streaming` 以 `key="msgContent"` 返回 `HTTP 200`（`key="content"` 返回 500），`PUT /v1.0/card/instances`（`flowStatus="3"`）返回 `HTTP 200`。已将默认流式变量键设为 `msgContent`。
  - 本地验证：全量单元测试 `222 passed, 15 skipped`（含新增 [tests/test_ai_card_stream.py](../tests/test_ai_card_stream.py) 3 项），临时 PostgreSQL 16 集成测试 [tests/test_meeting_invite_postgres.py](../tests/test_meeting_invite_postgres.py) `2 passed`（验证多人约会 AI 卡片流式事件轨迹与重名表单卡真实步骤刷新），`helm lint deploy/helm/eureka` `0 failed`。
  - 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 20，提交 `71fac6a`，不可变镜像 digest `sha256:50e727e359cb2da99d91887f9d935c21aa8aeb47c13937152018607f0e88b4a2`，`2026-12-07`）：依次完成迁移 Job `alpha-eureka-v2-migrate-50e727e359cb`（`0035_group_read_reply`）与赋权 Job `alpha-eureka-v2-grant-fjh9m`（`eureka_alpha_runtime`），Helm `--reuse-values --set aiCard.enabled=true` 升级至 Revision 20；`api`/`bot`/`worker` 均 `1/1 Running`（`0` 重启），API `/health/live` 与 `/health/ready` 均返回 `200`，Worker 已加载 `EUREKA_AI_CARD_ENABLED=1`（`382e4302-551d-4880-bf29-a30acfab2e71.schema` / `msgContent`）。回滚路径：`helm rollback alpha-eureka-v2 19 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`（无需降级 `0035`）。真机单聊流式 AI 卡片体验待验收。
  - `2026-12-07~12-08` 真机交互收口优化（补齐 `sys_full_json_obj` + 减少卡片堆积）：
    - Revision 21（提交 `d34ca65`）补齐官方 `AIMarkdownCardInstance` 所需的 `sys_full_json_obj` 与 `msgTitle`，解决 AI 卡片白板问题，真机单聊实测通过「重名选人 `FormCard` → `StandardCard` 确认创建多人会议 → 独立回查确认参会人名单」全链路；
    - 针对真机反馈“顶部多一张废卡”，收敛交互为：**只读查询**（查日程/查待办/找同事/找群/核验授权）使用官方 AI 卡片并在查完复核凭证未撤权后，以「一行精简耗时摘要 + 最终查询结果」原地覆盖同一张卡（零重复文本、失败自动降级 Outbox）；**写操作**（约会议/建改删日程/建待办）直接出 `FormCard` / `StandardCard`，不再额外发顶部进度卡（重名约会 3 张 → 2 张，不重名约会 2 张 → 1 张）。

### 2026-12-08 E-011/C13 本人组织的多人会议改期与取消

- 创建与改期确认增强。冲突和可能冲突在单条确认卡顶部突出，批量改期的相关选项标记警示。空闲人员按人数汇总，未核验单独标示。改期只对刚核验的现有参会人按新时段查询，复用组织通讯录标识转换和 C12 个人委托。有界预览超时按未核验处理，与原会议占用重叠的时段标为可能冲突。相关单测与临时 PostgreSQL 确认链路通过，未部署或进行真实日历写入。

- IN_PROGRESS。允许本人主日历下由本人组织的非重复多人会议进入单条确认卡或批量勾选卡。多人会议支持已有定时日程提前、顺延、改到指定时间，以及取消。批量选择仍最多 10 条，确认卡展示其他参会人数与变更影响。
- 确认绑定旧时间、组织者与参会人集合的摘要，执行前重新读取并核验快照。改期 PUT 仅携带时间字段及所需的日程标识，省略 `attendees`，并回查新时间与原参会人集合。取消继续使用 DELETE，回查取消或资源不存在。两条路径均复用现有授权、单次派发和终态反馈。没有数据库迁移。
- 本地定向回归 58 项通过，覆盖个人日程兼容、多人与单人混合选择、非组织者、循环日程、确认后名单发生变更、读回丢参会人和重复提交，以及临时 PostgreSQL 的单条与批量确认。改动见 `gateway_calendar.py`、`calendar_write.py`、`calendar_request.py`、`calendar_confirmation.py`、`calendar_jobs.py`、`batch_selection.py` 和 `calendar_tools.py`。
- 详情参数回归修复（IN_PROGRESS）。获准在 alpha 测试环境只读核对，匹配的两条日程在 `maxAttendees=5000` 时均返回 HTTP 400 `invalidParameter`，改用官方示例中的 `100` 后均返回 200 并生成改期草稿。日程详情请求采用已验证值，返回条数达到该值时视为参会人可能被截断。批量查询详情全部失败时明确提示详情读取失败。本地 `.venv/Scripts/python.exe -m pytest -q tests/test_calendar_modify.py tests/test_batch_selection.py tests/test_dingtalk_calendar.py` 通过 38 项，未部署修复或进行真实写入。提交可通过 `git log -1 -- src/eureka/integrations/dingtalk/calendar_write.py` 定位。
- alpha 部署与真机受邀人端验证待安排。新版兼容已有单人日程草稿。回退上一镜像前应核对待处理的多人会议确认，旧代码不支持新的确认快照。提交可通过 `git log -1 -- src/eureka/integrations/dingtalk/calendar_write.py` 定位。[钉钉修改日程](https://s.apifox.cn/apidoc/docs-site/467052/api-9093542) · [钉钉删除日程](https://s.apifox.cn/apidoc/docs-site/467052/api-9093541)

### 2026-12-07 E-007/C06 钉钉单聊找群

- 路由类型优先级补充。带分隔符的「找同事」和「找群」标签优先于名称后缀。明确类型时，模型只获得对应的 C05 或 C06 工具，覆盖姓名以「群」结尾以及群名看起来像人名的情况。122 项相关回归通过。本地验证，未部署。

- 路由修复。alpha 只读核对确认 C06 代码已部署，`groupSearchEnabled` 仍关闭。明确找群时，开启后模型仅获得找群工具，关闭时私聊提示未开通。短人名和找同事请求沿用原路由。定向回归 66 项通过，覆盖了关闭时跳过模型和通讯录、关闭后拦截已排队的群结果。本次交付本地修复。

- IN_PROGRESS。新增 `workplace.groups.search`、DWS IM 群适配器和 Gateway 接线，复用 `EntitySource`、个人委托与加密私聊 Outbox。`0035_group_read_reply` 扩展 Outbox 私聊模板约束，沿用查找结果密文表及其撤权清理。
- alpha 现有 Worker 只读使用单员工有效 E-004 委托验证 `tools/list` 和 `im/search_groups`。获准测试群精确命中一条，`corpId` 匹配测试组织。合成空查询返回空 `groups` 与 `hasMore=false`。未修改测试集群。[脱敏证据及复测步骤](evidence/E-007/c06-group-search.md)
- 定向回归 55 项通过，含临时 PostgreSQL 迁移回环、真实 Planner 接线下的合成 DWS 请求、A/B 私聊隔离和待发结果撤权。Helm lint 与模板渲染通过，开关默认关闭且仅注入 Worker。可复现命令及用例见脱敏证据。
- Windows 全量回归 376 项通过、17 项跳过。3 项健康探针使用 Windows 不支持的 `pass_fds`，另 1 项备份恢复夹具按无扩展名查找 `pg_dump` 失败。四项均在 C06 前的 Git 快照复现。
- 试点在迁移到 `0035_group_read_reply` 后通过 `dwsMcp.groupSearchEnabled` 启用。关闭开关可停止该入口和待发群结果投递。真机单聊和真实 A/B 非成员、机器人未入群用例待验，C06 保持 `UNVERIFIED`。提交可用 `git log -1 -- src/eureka/tools/gateway_groups.py` 定位。

### 2026-12-08 E-008/C07 历史群消息读取（DWS IM Messages MCP + 单卡 AI 原位回复）

- IN_PROGRESS（`alpha-eureka-dev` 只读接口探测、本地代码、脱敏探针、全量单测、临时 PostgreSQL 端到端集成测试及 Helm 校验均通过；零新增数据库迁移；远端镜像构建部署、真机单聊、双员工 A/B 非成员及机器人入群前历史待验）。
- `alpha-eureka-dev` 只读实测证据（[C07 脱敏证据](evidence/E-008/c07-group-messages.md)）：实测发现 DWS IM 消息服务为独立 MCP 端点（`SERVER_IM_MESSAGES`，区别于 C06 `SERVER_IM`），暴露 `list_conversation_message_v2` 等只读工具；复用 E-004 委托凭证在获准内部测试群验证 `forward=false, mark_as_read=false` 两页倒序拉取（`overlap=0`、`nextCursor` 毫秒时间戳衔接）、`forward=true` 与非法会话返回 `OPEN_CID_INVALID`。
- 实现变更：
  - [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py) 静态登记 `SERVER_IM_MESSAGES` 与独立门控 `group_messages_enabled`（`EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED`，默认关闭）；同步更新 [values.yaml](../deploy/helm/eureka/values.yaml) 与 [_runtime.tpl](../deploy/helm/eureka/templates/_runtime.tpl) 仅向 Worker 注入；
  - [dws_groups.py](../src/eureka/integrations/dingtalk/dws_groups.py) 允许仅启用 C07 时通过内部群检索消歧；
  - 新增 [dws_messages.py](../src/eureka/integrations/dingtalk/dws_messages.py) 实现 `DwsGroupMessagesMcpSource`（遵循 `RetrievalSource` 协议，单页 20 条、最多 3 页、最多 14 天，`mark_as_read=false`，跨会话行整页失败关闭为 `unavailable`，游标停滞或空页 `hasMore=true` 诚实返回 `partial`，中途撤权立即 `denied`，JSON/富文本消息脱敏截断）；
  - 新增 [gateway_messages.py](../src/eureka/tools/gateway_messages.py)（`workplace.groups.read_messages`：先走 C06 `resolve_entities` 找群，重名/不完整直接返回候选列表且零次调用消息端点，唯一命中后执行 `retrieve()` 并按时间升序排列）与 [group_messages_reply.py](../src/eureka/tasks/group_messages_reply.py)（复用 `0035_group_read_reply` 的 `group_read_v1` 与 `contact_read_replies`，零新迁移）；
  - 接入 [gateway.py](../src/eureka/tools/gateway.py)、[group_tools.py](../src/eureka/tools/group_tools.py)（`read_group_messages`）、[planner.py](../src/eureka/agent/planner.py)、[profile_check.py](../src/eureka/tasks/profile_check.py)（复用单卡官方 AI 流式卡片原地覆写「✓ 已读取群历史消息 · Xs」+ 结果，零重复 Outbox，失败自动降级 `group_read_v1`）、[delivery.py](../src/eureka/tasks/delivery.py)（`group_messages_actors` 投递门控）、[worker.py](../src/eureka/apps/worker.py) 与 [reply.py](../src/eureka/integrations/dingtalk/reply.py)（动态 `/help` 补充「查群消息」）；
  - 新增可重复脱敏只读探测脚本 [scripts/probe-group-messages.py](../scripts/probe-group-messages.py)。
- 本地验证：
  - 单元测试：`.venv\Scripts\python.exe -m pytest --ignore-glob="*_postgres.py" --ignore=tests/test_health.py -q` → `247 passed, 15 skipped`（含新增 [tests/test_dws_messages.py](../tests/test_dws_messages.py) 5 项及 [tests/test_dws_mcp.py](../tests/test_dws_mcp.py)、[tests/test_robot_replies.py](../tests/test_robot_replies.py)）；
  - 临时 PostgreSQL 16 集成测试：[tests/test_dws_messages_postgres.py](../tests/test_dws_messages_postgres.py) + [tests/test_dws_contacts_postgres.py](../tests/test_dws_contacts_postgres.py) → `4 passed`（覆盖 AI 单卡原位覆写与零重复 Outbox、Outbox 降级与门控阻断、重名群消歧零消息请求、A/B 非成员隔离与 `/revoke` 撤权阻断）；
  - Helm 校验：`helm lint deploy/helm/eureka` `0 failed`；`helm template` 确认 `EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED=1` 仅注入 Worker Deployment。
- 部署与回滚：无新增数据库迁移，可在测试集群（已处于 `0035_group_read_reply`）构建并滚动升级镜像后按需通过 `--set dwsMcp.groupMessagesEnabled=true` 开启；回滚只需关闭开关或回退 Helm revision。C07 在完成真机单聊及真实 A/B 非成员、机器人入群前历史验收前保持 `UNVERIFIED`。
- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 23，提交 `b3766d9`，不可变镜像 digest `sha256:3839058cb75fd7684a9856f856057a053799b7f36530792c618bf44522c6aef2`，`2026-12-08`）：无新增迁移，Helm `--reuse-values --set dwsMcp.groupSearchEnabled=true --set dwsMcp.groupMessagesEnabled=true` 升级至 Revision 23；`api`/`bot`/`worker` 均 `1/1 Running`（`0` 重启），API `/health/live` 与 `/health/ready` 均返回 `200`，Bot 未注入任何 `EUREKA_DWS_MCP_*` 环境变量（`bot_has_dws=False`），Worker 实测加载 `c06=True, c07=True, ai_card=1, actor_count=1`；容器内用真实部署模型验证「帮我找测试评审群」命中 `workplace.groups.search`、「看看测试评审群今天的历史消息」命中 `workplace.groups.read_messages`（含完整日期范围）。回滚路径：`helm rollback alpha-eureka-v2 22 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`。真机单聊验收及真实 A/B 非成员与机器人入群前历史待实测。

### 2026-12-08 E-008/C08 消息关键词定位检索（收起裸群历史工具）

- IN_PROGRESS。基于 `alpha-eureka-dev` 只读实测 DWS IM Messages MCP `search_messages_by_keyword` 契约（[C08 脱敏证据](evidence/E-008/c08-message-search.md)）：支持跨可见会话或限定单一 `openConversationId` 按关键词 + 毫秒时间窗分页检索（`conversationMessagesList`、`hasMore`、256 字符不透明 `nextCursor`，空命中省略列表字段，2 页翻页 `overlap=0`，非法会话失败关闭）。
- 实现变更：
  - [dws_messages.py](../src/eureka/integrations/dingtalk/dws_messages.py) 新增 `search_messages_by_keyword_mcp`（前置 CLI 准入与本人身份核验、单次最多 3 页 × 20 条、跨页去重、限定群时严格核验每条 `openConversationId` 一致否则整次失败关闭、支持可选 `sender_name` 过滤、每页前后及返回前复核凭证未撤权）；
  - [gateway_messages.py](../src/eureka/tools/gateway_messages.py) 新增 `workplace.messages.search`（默认近 14 天、最长 30 天；指定群名时先经 C06 消歧，未命中或重名零消息调用；省略群名时在员工全部可见会话检索并标明来源群名/单聊名）；
  - [group_tools.py](../src/eureka/tools/group_tools.py)、[planner.py](../src/eureka/agent/planner.py)、[profile_check.py](../src/eureka/tasks/profile_check.py)、[group_messages_reply.py](../src/eureka/tasks/group_messages_reply.py) 与 [reply.py](../src/eureka/integrations/dingtalk/reply.py)：模型侧暴露高内聚 `search_group_messages` 并**收起裸的 `read_group_messages`**（保留 C07 内部通道供后续 E-009 总结与 Agent Loop 使用），复用单卡官方 AI 流式卡片原位展示「✓ 已定位相关消息」与 Outbox 降级，零新迁移。
- 本地验证：单元测试 `252 passed, 15 skipped`；临时 PostgreSQL 16 集成测试 [tests/test_dws_messages_postgres.py](../tests/test_dws_messages_postgres.py) `2 passed`（含 C08 全局/指定群+发件人检索、A/B 非成员隔离、重名群消歧与 `/revoke` 撤权阻断）；真实 `deepseek-flash` 6/6 路由实测准确。真机单聊及真实 A/B 隔离待部署验收，C08 保持 `UNVERIFIED`。
- 远端测试集群部署（`alpha-eureka-dev` Revision 27，提交 `b6d8df9`，不可变镜像 digest `sha256:6a5ce4631b77151597029f74a596e0ee621592144a7d11b9d5cb3b70a3ad74ea`，`2026-12-08`）：修复钉钉 `search_messages_by_keyword` 传入未来 `endTime` 静默返回空结果的边界问题（截断 `end_utc = min(raw_end_utc, now_utc)`），真机单聊验证精确关键词定位命中正常；真实双员工 A/B 非成员隔离待补测。

### 2026-12-08 E-008/C09+C10 文档搜索与 Markdown 正文读取（DWS Doc MCP）

- IN_PROGRESS。基于 `alpha-eureka-dev` 运行中 Worker 只读探测钉钉官方 DWS Doc MCP（`https://mcp-gw.dingtalk.com/server/doc`），复用 E-004 个人委托凭证（零新增 OpenAPI 权限），实测通过 `search_documents`（C09，2 页无重叠、支持可选关键词/扩展名筛选与最近文档列表）、`get_document_info` 与 `get_document_content`（C10，`adoc` 返回真实 Markdown，非 `adoc` 如 `able` 返回参数错误）。[C09/C10 脱敏证据](evidence/E-008/c09-c10-dws-docs.md)
- 实现变更：
  - [dws_mcp.py](../src/eureka/integrations/dingtalk/dws_mcp.py) 静态登记 `SERVER_DOC`（`DEFAULT_DOC_MCP_URL`）与独立开关 `doc_search_enabled`（`EUREKA_DWS_MCP_DOC_SEARCH_ENABLED`，默认关闭）；同步更新 [values.yaml](../deploy/helm/eureka/values.yaml) 与 [_runtime.tpl](../deploy/helm/eureka/templates/_runtime.tpl) 仅向 Worker 注入；
  - 新增 [dws_docs.py](../src/eureka/integrations/dingtalk/dws_docs.py)（C09 `search_docs_dws_mcp` 与 C10 `read_doc_content_dws_mcp`：前置 CLI 准入与本人身份核验、每步复核撤权、严格校验 `https://*.dingtalk.com` 链接、先查 `get_document_info` 对非 `adoc` 与文件夹诚实返回 `unsupported_type`、核验正文 `nodeId` 一致并按字符上限截断）；
  - 扩展 [gateway_documents.py](../src/eureka/tools/gateway_documents.py) 与 [gateway.py](../src/eureka/tools/gateway.py)（`workplace.docs.search` / `workplace.docs.read`，`read_my_doc_by_query` 先定位、多篇澄清零正文调用、单篇读取 Markdown）；
  - 新增 [doc_tools.py](../src/eureka/tools/doc_tools.py)（`search_my_docs`、`read_my_doc_content`）与 [doc_read_reply.py](../src/eureka/tasks/doc_read_reply.py)（复用 `group_read_v1` 与 `contact_read_replies`，零新数据库迁移），接入 [proposals.py](../src/eureka/tools/proposals.py)、[planner.py](../src/eureka/agent/planner.py)、[profile_check.py](../src/eureka/tasks/profile_check.py)（单卡官方 AI 流式卡片原位覆写 + Outbox 降级）、[delivery.py](../src/eureka/tasks/delivery.py)（`doc_search_actors` 门控）、[worker.py](../src/eureka/apps/worker.py) 与 [reply.py](../src/eureka/integrations/dingtalk/reply.py)（动态 `/help` 补充「找/读文档」）。
- 本地验证：
  - 单元测试：`257 passed, 15 skipped`（含新增 [tests/test_dws_docs.py](../tests/test_dws_docs.py)）；
  - 临时 PostgreSQL 16 集成测试：[tests/test_dws_docs_postgres.py](../tests/test_dws_docs_postgres.py) + [tests/test_dws_messages_postgres.py](../tests/test_dws_messages_postgres.py) → `3 passed`；
  - Helm 校验：`helm lint` `0 failed`，`helm template` 确认 `EUREKA_DWS_MCP_DOC_SEARCH_ENABLED` 仅注入 Worker；
  - 真实 `deepseek-flash` 模型路由实测：`8/8` 准确路由（覆盖找文档/最近文档/多维表筛选/读文档正文/搜群消息/找群/查日程）。
- 待部署到 `alpha-eureka-dev` 进行真机单聊验收及后续双员工 A/B 隔离验证，C09/C10 保持 `UNVERIFIED`。

### 2026-12-08 E-012/C16 私聊查询 @ 我的消息

- IN_PROGRESS。私聊增加 `list_my_mentions`，复用 C06 群名消歧、C08 消息查询及私聊 AI 卡片与加密 Outbox。 [工具定义](../src/eureka/tools/group_tools.py) · [消息 Gateway](../src/eureka/tools/gateway_messages.py) · [Worker 路由](../src/eureka/tasks/profile_check.py)
- DWS IM Messages MCP 使用 `search_at_me_message`，查询本人可见会话或唯一解析的内部群。默认最近 7 个北京时间自然日（含今天），可指定最多 30 天，结束时间截到当前时刻。每页 20 条、最多 3 页，跨页去重，游标停滞、超页或后续失败会标注结果不完整。CLI 准入、个人身份与撤权沿用 C08。按会话校验范围，授权到期、错账号或返回越界会话时不交付消息内容。 [官方实现](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/shortcut/smart/at_me.go) · [Eureka 适配器](../src/eureka/integrations/dingtalk/dws_messages.py)
- 用户批准的 `alpha-eureka-dev` 只读探测以现有试点员工委托调用一次，按默认 7 天返回 `status=ok, count=0, has_more=false`。只保存状态、条数和分页标记。真实命中、真机展示及真实双员工隔离仍待验证，未读查询尚未接入。
- 本地 `.venv/Scripts/python.exe -m pytest -q --basetemp <独立临时目录> --ignore-glob='*_postgres.py' --ignore=tests/test_health.py` 结果为 `264 passed, 15 skipped`。同一入口定向执行 `tests/test_dws_messages_postgres.py`，使用临时 PostgreSQL 和合成模型、钉钉响应，`3 passed`。覆盖双员工委托、非成员、卡片展示、撤权及 C07/C08 回归。
- 无数据库迁移、无新增依赖、未发布。复用已有 `dwsMcp.groupMessagesEnabled`。部署须经批准，回滚可恢复上一镜像。提交通过 `git log -1 -- src/eureka/tools/group_tools.py` 定位。

### 2026-12-08 E-012/C16 私聊查询未读会话（`+unread-chats`）

- IN_PROGRESS。补齐 C16 未读会话查询 `list_unread_chats`（`workplace.messages.list_unread_chats`），复用 `SERVER_IM_MESSAGES`、既有 `dwsMcp.groupMessagesEnabled`、单卡 AI 原位回复与 `group_read_v1` 加密 Outbox（零新权限、零新迁移）。[工具定义](../src/eureka/tools/group_tools.py) · [消息 Gateway](../src/eureka/tools/gateway_messages.py) · [Worker 路由](../src/eureka/tasks/profile_check.py)
- 服务端只读探测（`alpha-eureka-dev` 试点员工 E-004 委托）：在 `SERVER_IM_MESSAGES` 核实 `unread_message_conversation_list` 契约（可选 `count` 与 `excludeMuted`），真实返回 `success=true, result.conversations=[...]`，单条含 `openConversationId`、`title`、`singleChat`、`unreadPoint`（红点指示 `0/1`，非精确条数）、`notificationOff`（免打扰标识 `0/1`）与 `lastMsgCreateAt`（13 位毫秒时间戳）；纯只读，绝不标记已读或未读。[官方实现](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/shortcut/smart/unread_chats.go) · [Eureka 适配器](../src/eureka/integrations/dingtalk/dws_messages.py)
- 实现要点：仅当上游明确返回 `unreadCount`/`unread`/`unReadCount`/`unreadNum` 正整数时才展示逐会话未读条数，绝不将 `unreadPoint` 伪造为具体未读条数；不向用户泄露 `openConversationId`；`direct_lookup_kind` 避让含「未读」的群查询避免误路由到纯找群；动态 `/help` 同步展示未读会话示例。
- 本地验证：
  - 全量单元测试：`266 passed, 15 skipped`（含 [tests/test_dws_messages.py](../tests/test_dws_messages.py) 未读契约/免打扰过滤/红点不伪造计数/空响应/畸形行失败关闭/撤权/格式化测试）；
  - 临时 PostgreSQL 16 集成测试：[tests/test_dws_messages_postgres.py](../tests/test_dws_messages_postgres.py) `4 passed`（覆盖单卡 AI 原位覆写 0 Outbox、`excludeMuted`、A/B 跨员工隔离与 `/revoke` 撤权清理）；
  - 真实 `deepseek-flash` 模型路由实测：`8/8` 准确路由（覆盖未读消息、排除免打扰未读、找未读群聊、@我、关键词搜消息、找群、搜/读文档）。
- 即将连同 `f26ef8b`（`@我的消息`）一并部署到 `alpha-eureka-dev` 进行真机单聊验收；真实双员工 A/B 隔离与真机正例完成前 C16 保持 `UNVERIFIED`。
- 远端测试集群部署（`alpha-eureka-dev` Revision 29，提交 `784dc97`，不可变镜像 digest `sha256:9ba85934ce3335440f1de0a3dae33bfe49fef5b06b99e106a4c47954071ef333`，`2026-12-08`）：`api`/`bot`/`worker` 均 `1/1 Running`（`0` 重启），`live=200 ready=200`，`bot_has_dws=False`，Worker 已加载 `['list_my_mentions', 'list_unread_chats']` 及 C09/C10。

### 2026-12-08 E-008/E-009 消息批读与话题回复内部通道（`+messages-mget` + `+thread-replies`）

- IN_PROGRESS（内部地基通道，暂不直接暴露为单步模型工具，供后续受控 Agent Loop / E-009 展开命中消息完整正文、引用消息与话题回复线使用）。
- 服务端只读探测（`alpha-eureka-dev` 试点员工 E-004 委托，零新增权限、零新迁移）：
  - 在 `SERVER_IM` 核实 `list_messages_by_ids`（入参 `openMsgIds: string[]`），实测单条样本返回 `status=ok, result.messages=[...]`（含 `openMessageId`、`openConversationId`、`createTime`、`sender`、`sendType`、`senderOpenDingTalkId`、`content`、`readStatus`），非法 ID 失败关闭；
  - 在 `SERVER_IM_MESSAGES` 核实 `list_topic_replies`（入参 `openconversationId`、`topicId`、可选 `startTime`/`pageSize`/`forward`），非法 `topicId` 失败关闭。
- 实现变更：
  - [dws_messages.py](../src/eureka/integrations/dingtalk/dws_messages.py)：新增 `fetch_messages_by_ids_mcp`（1–50 条去重按原序返回、正文预算 2,000 字且隐藏 `repr`、丢弃非请求 ID、可选校验 `expected_conversation_id` 越界整批失败关闭、记录 `missing_ids`、提取 `thread_id` 与引用消息）与 `list_thread_replies_mcp`（支持 `(conversation_id, thread_id)` 直查或由 `root_message_id` 先经 `list_messages_by_ids` 解析 `thread_id`，非话题诚实返回 `not_thread`，最多 5 页倒序翻页后按时间升序返回，跨会话行失败关闭，游标停滞/缺 `hasMore` 如实 `partial`，每步复核撤权）；同步在 `MessageSearchHit` 上保留可选 `thread_id` 字段；
  - [gateway_messages.py](../src/eureka/tools/gateway_messages.py) 与 [gateway.py](../src/eureka/tools/gateway.py)：暴露内部 Gateway 函数 `fetch_messages_by_ids`（`workplace.messages.mget`）与 `read_thread_replies`（`workplace.messages.thread_replies`），复用 `dwsMcp.groupMessagesEnabled`、租约主体与凭证一致校验；`planner.py` 不暴露这两个原始工具。
- 本地验证：全量单元测试 `268 passed, 15 skipped`（含 [tests/test_dws_messages.py](../tests/test_dws_messages.py) 批读/越界/超限/话题根解析/非话题/游标停滞/撤权及 Planner 隐藏校验）；临时 PostgreSQL 16 集成测试 [tests/test_dws_messages_postgres.py](../tests/test_dws_messages_postgres.py) `5 passed`（覆盖真实租约下的 A/B 隔离、跨凭证拒绝与 `/revoke` 即刻拒绝）。无数据库迁移，待与后续受控 Agent Loop 一并发布联调。

### 2026-12-08 E-008/C09+C10 文档高阶只读增强与内部通道（对外工具数 +0）

- IN_PROGRESS。基于 `alpha-eureka-dev` 对现有 `SERVER_DOC`（40 个工具）的只读实测，在不增加任何单步模型工具数量的前提下，补齐对标 DWS `doc +fetch` / `drive +recent` / `doc +list` / `doc +inspect` 的高阶只读能力与内部通道（零新增权限、零新迁移）。
- 服务端只读实测结论（[C09/C10 脱敏证据](evidence/E-008/c09-c10-dws-docs.md)）：
  - `get_document_info` 与 `get_document_content` 原生支持传入 `https://alidocs.dingtalk.com/i/nodes/...` 链接自动解析为规范 `nodeId`；
  - `get_document_content` 的 `scope`（`outline`/`section`/`range`）**仅在 `format="jsonml"` 下生效**，返回 `["fragment", ...]` 字符串 JSONML（`format="markdown"` 传 `scope` 返回不可用）；
  - `get_recent_list` 实测通过（`operateTypes=[0]` 最近访问 / `[1]` 最近编辑，`recentItems` 返回 ISO 字符串时间 + `hasMore`/`nextCursor`）；
  - `list_nodes`（`nodes` + `hasChildren`）、`list_doc_versions`（`versions`）与 `list_permission`（`permissions` + `totalCount`/`truncated`）均实测返回 `HTTP 200 ok`。
- 实现变更：
  - **对外工具数 +0（升级现有 2 个工具）**：`search_my_docs` 在无 `keyword`/`extensions` 时改走真实 `get_recent_list` 并支持 `recent_mode="visited"|"edited"`；`read_my_doc_content` 支持直接粘贴 `https://*.dingtalk.com` 文档链接跳过标题搜索，并支持可选 `keyword` 在文档正文内做确定性上下文片段提取（支持 `词A|词B`）；同步更新 [doc_tools.py](../src/eureka/tools/doc_tools.py)、[proposals.py](../src/eureka/tools/proposals.py)、[planner.py](../src/eureka/agent/planner.py)、[doc_read_reply.py](../src/eureka/tasks/doc_read_reply.py) 与 [profile_check.py](../src/eureka/tasks/profile_check.py)；
  - **对内基础通道（不裸露为首轮模型工具）**：[dws_docs.py](../src/eureka/integrations/dingtalk/dws_docs.py) 与 [gateway_documents.py](../src/eureka/tools/gateway_documents.py) 新增 `read_my_doc(scope="outline"|"section"|"range", max_depth, start_block_id, end_block_id, history_version)`（内置 JSONML 大纲/Markdown 投影）以及 `list_my_doc_nodes`、`list_my_doc_versions`、`list_my_doc_permissions` 供后续受控 Agent Loop 分层读长文档与核查版本/权限使用。
- 本地验证：全量单元测试 `270 passed, 15 skipped`（含 [tests/test_dws_docs.py](../tests/test_dws_docs.py) URL 直读、JSONML 大纲/章节、关键词提取、最近访问/编辑、目录/版本/权限及 Planner 仅暴露 2 个文档工具断言）；临时 PostgreSQL 16 集成测试 [tests/test_dws_docs_postgres.py](../tests/test_dws_docs_postgres.py) `2 passed`；真实 `deepseek-flash` 模型路由实测 `6/6` 准确。待部署到 `alpha-eureka-dev` 验证单聊 URL 直读与最近编辑文档，C09/C10 保持 `UNVERIFIED`。
- 远端部署与普通文件扩展（`2026-12-08`）：
  - Revision 30（提交 `abe1004`，digest `sha256:ecdb760709472296a7d75a1592822ccd983459732e4471ff3f1cbb2fa394214e`）真机单聊验证「在某 PDF 里找某关键词」准确命中 `read_my_doc_content` 并定位目标 PDF；
  - 实测 `SERVER_DOC / download_file` 返回 `status=ok`（含 `resourceUrl`、`headers`、`fileSize`），新增纯 Python 轻量依赖 `pypdf>=5,<7`（`pyproject.toml` + `uv.lock`，零系统 C 依赖、兼容 K8s `readOnlyRootFilesystem: true`）并复用标准库 `zipfile` + XML，扩展 C10 支持 **PDF / Word（`.docx`）/ TXT / Markdown** 纯内存流式解析（硬上限 `8 MB`、`80` 页 PDF、`.docx` XML `8 MB` 防 Zip Bomb、文档内关键词扫描上限 `150,000` 字、PDF 片段附 `[第 N 页]`、超大/扫描版分别诚实返回 `file_too_large` / `empty_text`）；同步修复无 `docUrl` 时误提示「点击链接」与非正文结果 AI 卡片标题文案。
  - 本地验证：全量单元测试 `271 passed, 15 skipped`，[tests/test_dws_docs_postgres.py](../tests/test_dws_docs_postgres.py) `3 passed`（含 PDF 关键词端到端检索）。
  - C10 文档内检索展示修正（IN_PROGRESS）。关键词、展示条数及每条编号和原文分块展示，PDF 页码从解析结果随片段传递，并在同一页内截取上下文。普通文本回退复用相同布局。定向 PostgreSQL 测试 `3 passed`，覆盖合成 PDF、AI 卡片和加密 Outbox 回退。`.venv/Scripts/python.exe -m pytest -q --ignore-glob="*_postgres.py" --ignore=tests/test_health.py` 的本地回归为 `271 passed, 15 skipped`。未部署，真机展示待验，回滚可恢复上一镜像。提交通过 `git log -1 -- src/eureka/tasks/doc_read_reply.py` 定位。
  - C10 检索预览精简（IN_PROGRESS）。单次最多展示前 3 条命中，关键词两侧各保留至多 40 字符，片段内保留段落并按句断行。有未展示的片段时单独提示。`.venv/Scripts/python.exe -m pytest -q --ignore-glob="*_postgres.py" --ignore=tests/test_health.py` 为 `272 passed, 15 skipped`，`tests/test_dws_docs_postgres.py` 为 `3 passed`，覆盖 AI 卡片和普通文本回退。未部署，真机展示待验，回滚可恢复上一镜像。提交通过 `git log -1 -- src/eureka/tasks/doc_read_reply.py` 定位。
  - C10 单条命中独立成段（IN_PROGRESS）。「第 N 处」和可用页码独占一行，原文为该条的一段引用。命中条目间附可见分隔线，继续使用 3 条简短预览。`.venv/Scripts/python.exe -m pytest -q --ignore-glob="*_postgres.py" --ignore=tests/test_health.py` 为 `272 passed, 15 skipped`，`tests/test_dws_docs_postgres.py` 为 `3 passed`，覆盖双页 PDF 在卡片和普通文本的分隔。HTTP 合成测试核对 AI 卡终帧和结束更新均保留排版。本次无迁移，alpha 回滚基线为 Revision 31。
  - 获准部署到 `kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 32。镜像基于提交 `85a5dd3`，摘要 `sha256:855e3ba7a3eca15cc9dafa3be7c21ec5de9efdd50afe1eede5b18c52fcec7b9c`。Helm 预演确认只更新既有应用镜像，无迁移 Job。API、Bot、Worker 各 `1/1` 就绪，`/health/live` 和 `/health/ready` 通过。新 Worker 内的合成结果验证了 `visible_matches=3 separators=2` 及换行。真机显示待确认。回滚使用 `helm rollback alpha-eureka-v2 31 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`。

### 2026-12-09 E-012/C15 待办写操作闭环与同域工具聚合

- IN_PROGRESS。基于 `alpha-eureka-dev` 运行中 Worker 对 `SERVER_TODO`（29 个工具）的只读契约实测，完成待办「创建（单/批）、标记完成、重新打开、修改（标题/截止时间/优先级）、删除（单/批）」完整写操作闭环，并严格控制顶层模型工具数量。
- 服务端只读契约探测（`alpha-eureka-dev`，零真实写入、零新增权限）：
  - `SERVER_TODO` `tools/list` 确认存在 `update_todo_done_status`（`isDone` 为字符串 `"true"/"false"`）、`update_todo_task`（包裹在 `TodoUpdateRequest` 内）、`delete_todo` 与 `get_todo_detail`；
  - 实测 `get_todo_detail` 返回完整 `result.todoDetailModel`（含 `taskId`、`subject`、`description`、`dueTime`、`priority`、`isDone`、`bizTag`、`source`、`tenantType`、`executorIds`、`participantIds`），非法 `taskId` 返回 `success=false, errorCode="500", errorMsg="bad taskId=..."`；`query_todo_detail` 返回空 `{}`（与官方 DWS CLI 已知问题一致，不采用）；
  - 核实外部业务系统待办样本（`bizTag="hrm"`, `source="HRM"`, `tenantType="org"`）与个人创建待办样本（`bizTag="teambition"`, `tenantType="user"`）的特征差异，作为前置安全守卫依据。
- 同域高内聚设计（待办域仅维持 3 个顶层工具，系统顶层工具净增仅 +1）：
  - `list_my_todos`（读，不变）；
  - `propose_my_todo`（原地升级，工具数 `+0`）：兼容原有单条 `subject` 创建，开启 `formCard` 时新增互斥 `items` 数组支持 2–10 条待办批量创建；
  - `manage_my_todos`（新增唯一 1 个聚合工具，`workplace.todo.manage_tasks`）：通过 `action` 枚举统一承接 `complete`/`reopen`/`update`/`delete`，支持按关键词/状态/优先级/截止日期筛选；命中 1 条直出 `StandardCard` 确认卡，命中 2–10 条直出原生多选表单卡（关闭 `formCard` 时降级文本候选列表）。
- 安全与可靠性实现：
  - 新增适配器 [dws_todo_write.py](../src/eureka/integrations/dingtalk/dws_todo_write.py)，复用 `DwsMcpClient` 组织 CLI 准入、`verify_self_identity` 与每步 `grant_is_current()` 撤权检查；前置拦截外部业务系统集成待办（如 `HRM`）与多人协作待办的修改/删除；每次写入后独立调用 `get_todo_detail` 回查（删除操作要求严格回查到 `not_found`），并在原 `StandardCard` / 表单卡上原位刷新对应终态文案；
  - 新增迁移 [0036_todo_batch_selections.py](../migrations/versions/0036_todo_batch_selections.py) 扩展 `batch_selections.kind` 支持 `todo_create`/`todo_complete`/`todo_update`/`todo_delete`；改造 [batch_selection.py](../src/eureka/tasks/batch_selection.py)、[delivery.py](../src/eureka/tasks/delivery.py)、[bot.py](../src/eureka/apps/bot.py)、[worker.py](../src/eureka/apps/worker.py) 实现日程/待办批次按 `kind` 严格隔离各自 `cipher` 与 `pilot_actor`，支持仅启用待办试点独立运行；更新 [todo.py](../src/eureka/integrations/dingtalk/todo.py)、[todo_tools.py](../src/eureka/tools/todo_tools.py)、[planner.py](../src/eureka/agent/planner.py)、[todo_confirmation.py](../src/eureka/tasks/todo_confirmation.py)、[todo_jobs.py](../src/eureka/tasks/todo_jobs.py)、[gateway_todo.py](../src/eureka/tools/gateway_todo.py)、[profile_check.py](../src/eureka/tasks/profile_check.py)、[reply.py](../src/eureka/integrations/dingtalk/reply.py)。
- 本地验证：
  - 全量单元测试：`.venv\Scripts\pytest.exe --basetemp=<scratch> --ignore-glob="*_postgres.py" --ignore=tests/test_health.py -q` → `280 passed, 15 skipped`（含新增 [test_todo_write_lifecycle.py](../tests/test_todo_write_lifecycle.py) 8 项）；
  - 临时 PostgreSQL 16 集成测试：`tests/test_todo_write_postgres.py` + `tests/test_meeting_invite_postgres.py` + `tests/test_dws_mcp_postgres.py` → `8 passed`（含迁移 `0036` 升降级、`StandardCard` 单条确认与原位刷卡、跨员工点击拦截、重复点击幂等、仅开待办试点运行多选表单卡、`RUNNING` 崩溃恢复不重发、`/revoke` 撤权零外部调用）；
  - 核心回归：`tests/test_inbox_postgres.py -k "todo or batch or confirmation_card"` → `24 passed, 2 skipped`；
  - Helm 校验：`helm lint deploy/helm/eureka` → `0 failed`。
- 未验证项与部署说明：尚未构建镜像或部署到远端 `alpha-eureka-dev`；部署前须先使用同一不可变镜像执行前向迁移 `0036_todo_batch_selections`（无新增表，无需新增运行时 DB 角色权限），回滚应用时保留兼容的前向迁移；远端真机单聊单条与批量验收完成前 C15 保持 `UNVERIFIED`。

### 2026-12-09 E-006/E-011/E-012 顶层工具面 P0+P1 合并与写操作 Prompt 范式统一

- IN_PROGRESS。将全功能开启时的顶层暴露工具由 **16 个收敛至 12 个**，并统一对称写操作 Prompt 范式（零数据库迁移、零新增依赖）：
  - **日程写 4→2（[calendar_tools.py](../src/eureka/tools/calendar_tools.py)）**：`propose_my_calendar_batch_create` 并入 `propose_my_calendar_event`（开启 `formCard` 时开放互斥 `events` 数组）；`propose_my_calendar_update` + `propose_my_calendar_cancel` 合并为 `manage_my_calendar_events`（`action: "update"|"cancel"`，与待办 `list_* / propose_* / manage_*` 三件套完全对称）；
  - **隐藏冗余自检工具（[planner.py](../src/eureka/agent/planner.py)）**：`check_my_directory_permission` 仅在无其他办公工具启用时兜底暴露，常规模式由 `/whoami` 直接处理；
  - **消息动态 2→1（[group_tools.py](../src/eureka/tools/group_tools.py)）**：`list_my_mentions` 与 `list_unread_chats` 合并为 `check_my_chat_inbox`（`kind: "mentions"|"unread"`，严格互斥参数校验，下游复用既有 `MY_MENTIONS_TOOL` / `UNREAD_CHATS_TOOL` 链路）；
  - **精简系统提示词（[planner.py](../src/eureka/agent/planner.py)）**：统一写操作规则为对称的 `propose_* / manage_*` 范式，全开 `system_prompt` 长度压至 `< 1,100` 字符。
- 本地验证：
  - 单元测试（排除并发改动中的 `test_group_interaction.py` 与 POSIX `test_health.py`）：`281 passed, 15 skipped`（含 [test_todo_write_lifecycle.py](../tests/test_todo_write_lifecycle.py) 12 工具全表面断言、[test_batch_selection.py](../tests/test_batch_selection.py)、[test_calendar_modify.py](../tests/test_calendar_modify.py)、[test_dws_messages.py](../tests/test_dws_messages.py)）；
  - 临时 PostgreSQL 16 集成回归：`tests/test_todo_write_postgres.py` + `tests/test_dws_messages_postgres.py` + `tests/test_meeting_invite_postgres.py` → **`10 passed`**。
- 未验证项：尚未部署到 `alpha-eureka-dev` 用真实 LLM 与真机复测合并后 12 工具的路由准确率。


### 2026-12-09 E-007/E-008/C02+C13 群详情、群成员读取与全群拉会闭环

- IN_PROGRESS（`alpha-eureka-dev` 只读接口探测、本地代码、全量单测、临时 PostgreSQL 16 端到端集成测试及 Helm 校验均通过；零新增权限、零新增数据库迁移；远端镜像构建部署与真机群聊/单聊联调待批准后执行）。
- 服务端只读探测（`alpha-eureka-dev`，[脱敏证据](evidence/E-008/c06-group-details.md)）：
  - 实测 `SERVER_IM_MESSAGES / get_conversation_info`（`openConversationId`）返回 `result.conversationInfo`（含 `openConversationId`、`corpId`、`title`、`memberCount`、`ownerNick`、`singleChat`、`createAt`），校验租户与会话一致且拒绝单聊与非法 ID；
  - 实测 `SERVER_IM_MESSAGES / get_group_members`（`openconversation_id`、`cursor`）返回 `list[]`（含 `openDingtalkId`、`memberEmpName`、`memberNick`、`memberRoleType`、`memberRoleDesc`），核实 `get_current_user_profile` 的 `openDingTalkId` 可与群成员精确匹配以排除发起人本人；
  - 实测 `SERVER_CONTACT / get_user_id_by_open_dingtalk_id` 将全部 3 名群成员精确映射为本组织 `user_id`（`staffId`），非法 ID 返回失败关闭。
- 实现变更：
  - 新增 [dws_group_details.py](../src/eureka/integrations/dingtalk/dws_group_details.py)（`fetch_group_detail_mcp` 分页拉取群详情与成员、`resolve_group_member_staff_mcp` 排除本人并映射同组织 `staffId` 及部门提示，超 `MAX_ATTENDEES`/不完整/无法映射/跨组织均失败关闭，绝不静默遗漏成员）；
  - 扩展 [gateway_groups.py](../src/eureka/tools/gateway_groups.py)（`read_group_detail` / `workplace.groups.read_detail`）、[gateway_meeting.py](../src/eureka/tools/gateway_meeting.py)（`resolve_group_meeting_proposal` 接续既有 C12 忙闲查询与 C03 确认卡生成）、[gateway.py](../src/eureka/tools/gateway.py) 与 [group_read_reply.py](../src/eureka/tasks/group_read_reply.py)（复用 `group_read_v1`，零新迁移）；
  - 单步工具面零膨胀（仍保持 12 个顶层工具）：[group_tools.py](../src/eureka/tools/group_tools.py) 为 `search_visible_groups` 增加可选 `include_details=true` 并新增 Agent Loop 深查工具 `read_group_detail`；[calendar_tools.py](../src/eureka/tools/calendar_tools.py) 为 `propose_my_calendar_event` 增加可选 `attendee_group_name`；同步更新 [proposals.py](../src/eureka/tools/proposals.py)、[planner.py](../src/eureka/agent/planner.py)（新增 `extract_meeting_request`）、[profile_check.py](../src/eureka/tasks/profile_check.py)、[loop_tools.py](../src/eureka/agent/loop_tools.py) 与 [harness.py](../src/eureka/agent/harness.py)；
  - 群聊 `@Eureka` 全群拉会闭环：[group_intent.py](../src/eureka/tasks/group_intent.py) 补齐「拉会 / 开个会」匹配；[group_interaction.py](../src/eureka/tasks/group_interaction.py) 与 [worker.py](../src/eureka/apps/worker.py) 在群内仍只转私聊不泄露数据，转入私聊后绑定原群可信 `openConversationId` 自动解析全群成员、查询 C12 忙闲并原子交接至 `calendar_write` 生成私聊 `StandardCard` 确认卡（未开通 `dws_mcp`/`calendar_pilot` 时自动回落原手填姓名提示）。
- 本地验证：
  - 单元测试：`.venv\Scripts\python.exe -m pytest --basetemp=<scratch> --ignore-glob="*_postgres.py" --ignore=tests/test_health.py -q` → **`316 passed, 16 skipped`**（含新增 [test_dws_group_details.py](../tests/test_dws_group_details.py) 及 12 工具面回归）；
  - 临时 PostgreSQL 16 集成测试（`$env:PYTHONUTF8='0'`）：[test_group_details_postgres.py](../tests/test_group_details_postgres.py) **`2 passed`**（覆盖群 `@Eureka` 全群拉会→私聊成员解析→C12 忙闲→确认卡投递，以及单聊查群详情/全群拉会与 `/revoke` 阻断）；叠加 `test_meeting_invite_postgres.py` + `test_group_interaction_postgres.py` + `test_dws_messages_postgres.py` + `test_agent_loop_postgres.py` **`18 passed`**（合计 `20 passed`）；
  - Helm 校验：`helm lint deploy/helm/eureka` → `0 failed`。
- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 42，`2026-12-09`）：
  - 基于提交 `5b57b18ff997a56e971c80ab66b2c1835d30cd16` 构建并推送 `linux/amd64` 不可变镜像 `crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:4c5c7203464c0966191539c1af37ea8cf5167de56e86672e95da51e38cde857e`（零新增数据库迁移）；
  - 通过 Helm `--reuse-values --atomic --wait` 升级至 Revision 42；`api`/`bot`/`worker` 均 `1/1 Running`，API `/health/live` 与 `/health/ready` 均返回 `200`，Bot 隔离校验通过（`bot_has_dws=False, bot_has_group=True`），Worker 已加载 `group_interaction=True, group_messages=True, group_search=True, cal_pilot=True, cal_actor_in_dws=True`；
  - 容器内只读冒烟通过：真实模型验证 `extract_meeting_request=True`、「查群成员」命中 `workplace.groups.read_detail`、「给某群所有人拉会」命中 `workplace.calendar.propose_event` + `attendee_group_name`；`resolve_group_member_staff_mcp` 实测返回 `status=ok, total_other_members=2, resolved_count=2, all_have_staff_id=True`（零写入、脱敏输出）；
  - 待验证项与回滚：待负责人用钉钉群聊 `@Eureka` 全群拉会与单聊查群成员完成真机验收（C02/C06/C13 暂保持 `UNVERIFIED`）；回滚命令：`helm rollback alpha-eureka-v2 41 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`。

### 2026-12-09 E-003/E-008/C02+C08 群聊 3 层结构化路由、全群开放与转私聊范围锁死

- IN_PROGRESS（本地代码、全量单测、临时 PostgreSQL 16 端到端集成测试及 Helm 校验均通过；零新增依赖、零新增数据库迁移；即将构建并升级至 `alpha-eureka-dev`）。
- 根因与改进：针对真机测试群发送「`@Eureka 搜本群关于柠檬的内容`」时因缺时间词落入 `private`、且转私聊丢弃 `request.group` 导致退化为全局搜索查出 `[单聊·...]` 消息的缺陷，并消除多条业务正则相互打架与误判冲突，按业界 3 层架构完成重构：
  1. **第一层（确定性硬护栏，[group_intent.py](../src/eureka/tasks/group_intent.py)）**：彻底清除 12+ 条业务意图正则（`QUOTE_*`/`HISTORY`/`WHOLE_GROUP`/`MEETING*`/`GROUP_DETAIL_QUERY`/`TIME_EXPR` 等），仅保留空消息/超长（`>2048B`）、`/continue`（`RESUME`）、PII/合规红线（`SENSITIVE`）、`_DATE_RE` 及钉钉协议 `repliedMsg` 元数据提取；`SENSITIVE` 命中且指代本群时标记为 `bound_private` 立即转私聊并锁死原群 `openConversationId`；
  2. **第二层（统一结构化路由器，[planner.py](../src/eureka/agent/planner.py) `route_group_request`）**：在 Worker 侧通过单次多工具 Function Calling（`tool_choice="required"`、`parallel_tool_calls=False`）统一路由 6 个扁平 Schema 工具：`summarize_quote`（仅在存在 `repliedMsg` 元数据时暴露）、`summarize_group_history`、`search_group_messages`（`GroupSearchSlots`：`keywords` 最多 3 词、`fallback_keyword` 自动去重、`sender_name`、`msg_type: all|file|image|link`、`start_date`/`end_date`、`sort_by: relevance|latest`）、`read_group_detail`、`schedule_group_meeting`（同 1 次调用顺带抽齐 `calendar_request`）、`handoff_to_private`（区分 `current_group` 与 `personal`）；
  3. **第三层（受控分发与极简保守兜底，[group_interaction.py](../src/eureka/tasks/group_interaction.py) / [gateway_group_interaction.py](../src/eureka/tools/gateway_group_interaction.py) / [dws_messages.py](../src/eureka/integrations/dingtalk/dws_messages.py)）**：按 `GroupRouteDecision.intent` 干净分发；省略时间词默认北京时间**本周一 00:00 至当前**；放开所有群默认直出（`ALL_PUBLIC_GROUPS = "*"`，保留个人请求/全群拉会确认卡/敏感词转私聊）；多词检索支持 0 命中 `fallback_keyword` 扩大搜索、载体识别（`file`/`image`/`link`）与 `list_group_history_hits_mcp` 扫描，严格过滤 `trigger_message_id` 与全部 `single_chat`；LLM 异常/超时仅走 10 行保守兜底（有 `repliedMsg` 且含「总结」走 `quote`，否则诚实提示重试、绝不猜写操作）；
  4. **精简单聊快捷路由（[group_tools.py](../src/eureka/tools/group_tools.py) `direct_lookup_kind`）**：移除脆弱的 `...群` 后缀猜测与排除词表，仅保留显式前缀标签（`找群：` / `找同事：`），自然语言统一交由单步 `ChatPlanner` 判断。
- 本地验证：
  - 全量单元测试：`312 passed, 16 skipped`（含 [test_group_interaction.py](../tests/test_group_interaction.py) 覆盖 3 层护栏、6 工具契约、无引用隐藏 `summarize_quote`、1 次调用抽取全群会议、`GroupSearchSlots` 校验、本周默认、全群放开、多词+备选词回退及 10 行保守兜底；[test_dws_groups.py](../tests/test_dws_groups.py) 与 [test_dws_messages.py](../tests/test_dws_messages.py) 覆盖精简 `direct_lookup_kind`）；
  - 临时 PostgreSQL 16 集成测试（`$env:PYTHONUTF8='0'`，`test_group_interaction_postgres.py` + `test_group_details_postgres.py` + `test_dws_messages_postgres.py` + `test_dws_contacts_postgres.py` + `test_meeting_invite_postgres.py`）：**`23 passed`**；
  - Helm 校验：`helm lint deploy/helm/eureka` → `0 failed`。
- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 43，`2026-12-09`）：
  - 基于提交 `3a4167dc19b87faa64e360c00076b044769d50fb` 构建并推送 `linux/amd64` 不可变镜像 `crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:9ed381a29d7672526cb38aa5ee24deec353bd0494b1a7488239f22f8a84a59da`（零新增数据库迁移）；
  - 通过 Helm `--reuse-values --set-string "groupInteraction.publicConversationsSecretName=" --atomic --wait` 升级至 Revision 43（清空旧的 1 群白名单 Secret 以默认放开所有群）；`api`/`bot`/`worker` 均 `1/1 Running`（`api` 首次冷启动因节点 CPU 限流触发两次 liveness 后稳定就绪），`/health/live` 与 `/health/ready` 均返回 `200`，Bot 隔离校验通过（`bot_has_dws=False, bot_has_model=False, bot_has_group=1`），Worker 核实 `public_groups=['*']`；
  - Worker 容器内真实模型 3 层路由冒烟（8/8 全部精准命中，脱敏）：
    - 省略时间搜本群 → `search`（`has_dates=(False, False)`，默认本周）；
    - 「搜一下大家昨天开会的纪要」→ `search`（未误判全群拉会）；
    - 「搜一下本群管理员昨天发的公告」→ `search`（未误判群详情）；
    - 「帮我总结一下今天本群的讨论」→ `history`（未误判引用总结）；
    - 「明天下午3点给群里所有人拉个交流会」→ `group_meeting`（`has_calendar_req=True`，单次调用抽齐会议字段）；
    - 「本群有哪些人」→ `group_detail`；
    - 「帮我总结一下」（`has_quote=True` → `quote`；`has_quote=False` → `handoff_private(scope='personal')`）；
  - 待验证项与回滚：待负责人在真实钉钉群聊复测本群检索/总结/群详情/全群拉会与敏感词转私聊闭环（完成前 C02/C06/C08/C13 维持 `UNVERIFIED`）；回滚命令：`helm rollback alpha-eureka-v2 42 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`。

### 2026-12-10 E-003/E-004/E-007/E-008 群搜回复、群名空格与双员工权限回归

- **IN_PROGRESS**。本轮在群路由、消息/会议 Gateway 和 DWS 群解析中补齐 C02/C04/C06–C08/C13 的本地回归。真机双账号验收待执行，使用获准的测试群与合成消息。钉钉返回的员工历史可见性仍需真机核实。
- 普通本群搜索使用原会话 ID 与请求员工的委托，在允许直出的群内回复。对「搜一下本群关于某主题的消息」这类明确的查询，模型误转私聊或无决策时可按原群执行。在关键词、备选词、按发件人或类型扫描和历史总结路径中排除原请求，优先比较 Stream/DWS ID，必要时比较规范化文本。授权失效时给出私聊 `/authorize` 指引。
- 个人数据及会议确认在私聊处理。敏感的本群请求或命中敏感消息时，仅将请求交给原员工在私聊接续，并保留原群会话 ID。群配置禁止直出、引用归属未确认以及请求明确指向其他会话时也走私聊接续。
- 群名原词完整空查后，可用更短的片段再查一轮，每轮最多 3 页。候选保留钉钉显示名，匹配时忽略空格，只有完整且唯一的同组织可见匹配才能直接使用。群详情、历史、关键词搜索和按群拉会共用该解析。

#### 历史可见性

B 使用自己的授权搜索本群。合成 DWS 按 B 的可见性隐藏入群前消息，补发后只显示入群后匹配项。验证群内原会话回显、触发消息排除，并用额外合成结果验证私聊及其他群隔离。真机复测需先确认 B 在钉钉原生界面能看到哪些历史消息，再比较 Eureka 的结果。

#### 撤权拦截

B 仍是群成员并通过 Eureka 单聊 `/revoke` 撤权。之后的群搜和私聊接续的全群拉会均给出重授权提示。记录到零 DWS 调用、零日历任务及零写入账本。钉钉侧撤销 OAuth 的真机复测单独记录。

#### 退群后历史可见性

B 保持有效的个人授权。退群后，单聊按群名搜索在当前可见群解析处停止。使用退群前已排队的原会话 ID 接续全群拉会时，完整成员列表必须能确认 B 仍是成员。按群名发起的新全群会议同样无法继续。未产生确认账本。

- 本地定向套件 126 项通过，使用临时 PostgreSQL 与合成模型和钉钉 HTTP。调整投递前敏感内容检查以后，群聊与群详情定向复跑 31 项通过。两次均有 FastAPI 测试客户端弃用提示。零新增依赖、迁移或权限。本轮未构建或部署。部署后如需回滚，恢复本次改动前的应用版本即可。

```powershell
$runRoot = Join-Path ([IO.Path]::GetTempPath()) ('eureka-group-regression-' + [guid]::NewGuid().ToString('N'))
$testFiles = @(
  'tests/test_dws_groups.py', 'tests/test_group_interaction.py', 'tests/test_group_interaction_postgres.py',
  'tests/test_dws_group_details.py', 'tests/test_group_details_postgres.py', 'tests/test_dws_messages.py',
  'tests/test_dws_messages_postgres.py', 'tests/test_workplace_entities.py', 'tests/test_robot_replies.py',
  'tests/test_meeting_invite_postgres.py'
)
.\.venv\Scripts\python.exe -m pytest -q --tb=short --basetemp $runRoot @testFiles
```

- 远端测试集群部署（`kubernetes-admin@kubernetes` / `alpha-eureka-dev`，`alpha-eureka-v2` Revision 44，`2026-12-10`）：
  - 基于 `codex/pre-agent-loop` 提交 `c33a02fa9acbbb38603c52aa5734cc0bfa6b4ed9`（含 `4cd9902` 委托授权闲置 2 小时过期与迁移 `0037_delegated_idle_expiry`，以及 `c33a02f` 本群检索范围与成员校验修复；不含已关闭的 Agent Loop 代码）构建并推送 `linux/amd64` 不可变镜像 `crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:c096ed0e850aff73443a6cbae7c2213cba0e8a87272049167b29c007a230b35e`；
  - 部署前本地复测：定向单元测试 `102 passed, 11 skipped`，受影响 PostgreSQL 16 集成测试（`test_dws_mcp_postgres.py`、`test_group_details_postgres.py`、`test_group_interaction_postgres.py`、`test_dws_messages_postgres.py`）`27 passed`，`helm lint deploy/helm/eureka` `0 failed`；
  - 依次执行迁移 Job `alpha-eureka-v2-migrate-c096ed0e850a`（`alembic_version = 0037_delegated_idle_expiry`，`public.personal_grants.idle_expires_at` 已生效）与运行时授权 Job `alpha-eureka-v2-grant-k4q2d`（`eureka_alpha_runtime`），均 `Completed`；
  - Helm 服务端预演通过后以 `--reuse-values --atomic --wait` 升级至 Revision 44：`api`/`bot`/`worker` 均 `1/1 Running`（`0` 重启），`/health/live` 与 `/health/ready` 均返回 `200`，Bot 隔离校验通过（`bot_has_dws=False, bot_has_model=False, bot_has_agent_loop=False`），Worker 与 Bot 启动日志无异常；
  - 待验证项与回滚：因 `0037` 将历史个人授权 `idle_expires_at` 置为 `-infinity`，测试用户需在钉钉单聊重新 `/authorize`，再开展真实双账号群搜、成员校验与 2 小时闲置过期验收；如需回滚应用，可执行 `helm rollback alpha-eureka-v2 43 --kube-context kubernetes-admin@kubernetes -n alpha-eureka-dev`（不自动降级数据库，新增可空/带默认值列向后兼容旧版）。

### 2026-12-08 E-005 同一机器人多员工 Agent Loop 方案复评

- IN_PROGRESS。更新[架构方案 §6.3](architecture.md#e005-multi-user-loop)，明确双员工只读、动态任务对照、卡片续办三个阶段的责任与验收条件。原生 Loop 和 LangGraph 的合成对照已有记录，V2-007 待真实场景复评。
- 本轮交付为方案修订。多员工准入改造、运行时实现、真实并发及客户端证据待按阶段补齐。



### 2026-12-10 E-003/E-008 群聊检索排除 Eureka 交互消息

- **IN_PROGRESS**。C02、C07 与 C08 保持 UNVERIFIED，待部署后在钉钉双账号场景复验。修改 Stream 入口、Inbox、租约、Worker 路由和 DWS 读取适配器。
- DWS 群历史、关键词搜索、无关键词扫描和话题回复复用同一过滤规则。结构化 @ 目标、发送者 ID 或机器人编码能确定是本机器人时剔除。结构字段不足时，使用正文中的 Eureka @ 标记，以及机器人发送类型和 Eureka 显示名组合。自动取证剔除调用及回复，显式引用继续按消息 ID 与原会话核验取证。其他机器人通知仍作为业务消息；过滤后的空页仍沿 DWS 游标继续读取。
- 入站去掉受信群 @ 事件正文开头的机器人称呼，避免命中不了本群查询兜底。群可直出时，普通读请求收到权限拒绝会在原群提示。缺少委托仍提示到单聊授权。敏感请求、群直出限制以及个人任务继续按原策略处理。
- 本地定向检索与群聊回归 107 项通过，Inbox 权限、回执及租约 19 项通过。采用临时 PostgreSQL 和合成钉钉 HTTP，含迁移升级及降级回环。实际执行命令为 `python -m pytest -q --tb=short` 加下列范围。
  - 检索与群聊范围为 `tests/test_dws_messages.py tests/test_group_interaction.py tests/test_group_interaction_postgres.py tests/test_group_details_postgres.py tests/test_dws_messages_postgres.py tests/test_dws_groups.py tests/test_workplace_entities.py`。
  - Inbox 范围为 `tests/test_inbox_postgres.py -k "stream_callback_contract or runtime_role_can_send or unsupported_stream_messages or sdk_ack_after_commit or model_tool_path_keeps_identity or job_lease_fences"`。
- 实际查询 alpha Pod 镜像仍对应 Revision 44，群聊与群消息能力已启用且允许所有测试群直出。本轮未构建、推送或部署。部署时先应用 `0038_inbox_bot_identity`，回滚应用时可保留可空字段。钉钉旧记录如果同时缺少身份、@ 标记和可核验的显示名，无法可靠识别归属。

### 2026-12-10 E-003/E-008 群聊路由、日期窗口与实体搜索修复

- **IN_PROGRESS**。修改群聊协议解析、Planner、Worker、DWS 检索与回归。Bot 只识别命令和回调元数据，Planner 使用结构化工具决定群内澄清、读取或私聊接续。全群拉会缺起止时间或主题时在群内询问。群读结果在生成后识别高敏号码并绑定原群和检索条件转给请求者，普通话题词与工作邮箱可随本群结果显示。
- 输入单侧起始日期时查至北京时间当天，按总结与搜索的各自时限校验。群内 `@我` 复用 C16 的本人提及工具，继续传入原群。实体检索提取真实邮箱、电话、链接或形态匹配的编码，保留实体附近的摘录。关键词无命中且明确发件人及至多三天时，可在原群窄扫最多 30 条并标记未完整覆盖。延续 C08 的 Eureka 请求与回复过滤。
- Planner 复用连接，群路由配置为 2 秒连接与 8 秒读取超时、温度 0、256 输出 token。日志记录状态、时长、工具名和校验状态。保留旧版待处理请求的日期和会议字段及提取通道。
- 本地执行 `python -m pytest -q --tb=short` 定向覆盖群路由、C06/C07/C08、单聊 Planner 与临时 PostgreSQL，共 114 项通过。最后的模型日期提示更新后，单元复查 89 项通过。合成 HTTP 验证中明确区分本群、个人和其他群的消息。无新增依赖或迁移。未构建、推送或部署，C02/C08/C16 的真机验收仍待完成。代码回滚到本次提交之前的应用版本。
- Windows 全量回归 506 项通过、17 项跳过、2 项取消选择，另有 1 条 FastAPI 测试客户端弃用提示。执行 `python -m pytest -q --tb=short --ignore=tests/test_health.py`，并取消选择 `test_postgres_backup_restore_preserves_ledger_and_quarantines_pending_work` 与 `test_concurrent_queue_load_with_runtime_role`。这些排除项已有 Windows 兼容性记录。

### 2026-12-10 E-003/E-009 群总结与群搜索展示分离

- **IN_PROGRESS**。群总结在标题显示查询范围，正文按结论、待办和未决问题提供要点。出处编号由摘要解析器校验。跨天的材料带日期供模型理解，正文仅在日期影响理解时自然带出。近 24 小时实际按滚动 24 小时读取。
- 群搜索按既有顺序逐条呈现命中消息，每条显示一次时间、发件人和消息片段。AI 署名继续由投递层统一追加。
- 本地 `python -m pytest -q --tb=short` 定向运行群聊路由、群详情、消息读取和投递回归，86 项通过。最后复跑群聊与投递单元测试 35 项通过。使用临时 PostgreSQL 和合成响应。本轮未部署，零新增依赖和数据库迁移。回滚恢复本次改动前的应用版本。

### 2026-12-10 E-006 单聊模型查询与出站模板重构

- **IN_PROGRESS**。本地重构完成，待联调。Worker 从 `tasks/model_query.py` 处理单聊模型查询，`tasks/profile_check.py` 负责 `/whoami`。日程、待办、通讯录、群、消息和文档查询统一返回 `ReadOutcome`。AI 卡片与 Outbox 复用结果渲染、授权复查和加密问题清理。卡片失败后重新核验，撤权后的匹配提示不再携带查询结果。
- `tasks/delivery_handlers.py` 注册出站模板，`tasks/delivery.py` 负责投递状态、回执、两阶段确认卡和崩溃恢复。确认卡先提交回调绑定，随后发送。发送结果未知时沿用 `UNKNOWN`，避免重复发送。
- 本地执行 `python -m pytest -q --tb=short --ignore=tests/test_health.py`，沿用 Windows 已记录的两项 PostgreSQL 环境排除。509 项通过，17 项跳过，2 项取消选择。定向回归包含流式卡片降级期间撤权、批量交接、模型身份约束、确认卡及并发投递。使用临时 PostgreSQL 和合成响应。
- 零新增依赖与迁移。本轮未部署或执行真机联调，可回滚至上一个应用版本。提交记录见 `git log -1 -- src/eureka/tasks/model_query.py`。

### 2026-12-11 E-006 单聊模型工具执行器注册表

- **IN_PROGRESS**。本地重构完成，待真机联调。`tasks/model_query.py` 负责领取任务、解析可信身份和委托授权、调用 Planner 及结算任务。`tasks/model_tool_executors.py` 按工具 ID 分发，个人授权核验显式注册，未知 ID 返回不支持。日程、待办等写入解析复用提案、批量确认和提示转换。
- `tests/test_model_tool_executors.py` 覆盖 Planner 工具 ID、日程管理和会话收件箱的派生工具，以及未知工具拒绝。最终代码通过 `python -m pytest -q --tb=short tests/test_model_tool_executors.py tests/test_inbox_postgres.py -k "model_tool_executors or model_tool_path_keeps_identity"`，20 项通过。PostgreSQL 集成使用合成响应。
- Windows 回归执行 `python -m pytest -q --tb=short --ignore=tests/test_health.py`，取消选择 `test_postgres_backup_restore_preserves_ledger_and_quarantines_pending_work` 和 `test_concurrent_queue_load_with_runtime_role`。515 项通过，17 项跳过，2 项取消选择。
- 零新增依赖与数据库迁移。本轮未执行集群发布或真人联调，可回滚至本次改动前的应用版本。提交记录见 `git log -1 -- src/eureka/tasks/model_tool_executors.py`。

### 2026-12-11 E-011 日程确认任务共用 Inbox 入队

- **IN_PROGRESS**。单聊模型日程提案和全群拉会私聊接续在原有校验后调用 `tasks/inbox.py` 的事务内入队。继续使用 `model-calendar:<父任务 ID>` 和 `group-cal:<父任务 ID>`，同一来源任务重放时复用确认子任务及加密请求。父任务结算和子任务入队同事务提交，钉钉日程写入仍在单聊确认之后。
- 本地执行 `python -m pytest -q --tb=short`。`test_group_details_postgres.py`、`test_group_interaction_postgres.py`、`test_meeting_invite_postgres.py`、`test_todo_write_postgres.py` 共 28 项通过，覆盖两个来源的入队重放、群成员资格、撤权和单卡确认。`test_inbox_postgres.py -k "calendar or replay or runtime_role_can_send"` 共 36 项通过。测试使用临时 PostgreSQL 和合成响应。
- 零新增依赖和迁移。本轮未发布或真人联调，可回滚至本次改动前的应用版本。提交记录见 `git log -1 -- src/eureka/tasks/group_interaction.py src/eureka/tasks/model_query.py`。

### 2026-12-11 E-003/E-011/E-012 从群聊引用创建待办和会议

- **IN_PROGRESS**。群聊显式引用用于创建个人待办或会议时，沿用原请求人专属的私聊接续，群内只发接续提示。私聊使用原群引用作为提案材料。只有消息 ID 时按原群和消息 ID 读取，引用明确来自其他群时拒绝。用户指令中的相对时间以原群请求的接收时间为基准。
- 修改 `tasks/group_intent.py`、`tasks/group_interaction.py`、`tasks/inbox.py`、`tasks/model_query.py` 和 `agent/planner.py`，新增 `tasks/quoted_write.py` 封装加密提问载荷。引用只作为不可信业务材料，Planner 只收到匹配操作的单项创建工具，日程和待办执行继续要求私聊确认。
- 本地 `python -m pytest -q --tb=short` 运行群聊、群详情、会议和待办回归，54 项通过。Inbox 与执行器定向回归 68 项通过。最终群聊选路及注册表单元复测 29 项通过。合成用例覆盖引用正文、按 ID 锁原群取证、跨群拒绝、原时间截止日期和确认前无写入。
- 零新增依赖和迁移。本轮未发布或真人联调，可回滚至上一个应用版本。提交记录见 `git log -1 -- src/eureka/tasks/quoted_write.py`。

### 2026-12-11 E-010/E-011 引用会议补全日期与参会人

- **IN_PROGRESS**。引用会议可提取主题、日期、起止时间、具名参会人、地点、备注、提醒和线上会议配置。用户指令优先。引用中的相对日期以可核实的原消息发送时间为准，指令本身的相对日期以发起时间为准。按 ID 补查时继续锁定原群，并保留发起时的引用文本。
- 会议提案复用 `CALENDAR_MEETING_PROPOSE` 和现有具名参会人解析、忙闲查询及私聊确认。此前已入队的引用载荷可继续读取。改动涉及 `agent/planner.py`、`tasks/group_interaction.py` 和 `tasks/quoted_write.py`。
- 本地执行 `python -m pytest -q --tb=short`。群聊、群详情、会议和待办回归 55 项通过，执行器及日程单元回归 34 项通过，最终引用专项复测 3 项通过。合成场景验证日期、地点、提醒、通讯录匹配及同一确认链路。
- 零新增依赖和迁移。本轮未发布或真人联调，可回滚至上一个应用版本。提交记录见 `git log -1 -- src/eureka/tasks/quoted_write.py`。

### 2026-12-11 E-011/C13 引用会议保留全群参会范围

- **IN_PROGRESS**。引用会议要求模型通过 `attendee_scope` 明确选择仅本人、指定人员或原群全员，发起人的明确要求优先。删除自然语言正则兜底。字段缺失或与名单冲突时请求澄清。原群全员沿用可信会话绑定，以及原有的成员资格、人数、名单完整性校验和私聊确认。
- 本轮改动涉及 `agent/planner.py`、`tools/calendar_tools.py`、`tasks/quoted_write.py`、`tasks/model_query.py` 和两处群聊回归测试。旧待处理载荷兼容缺失原群字段。
- 本地 `python -m pytest -q --tb=short` 执行群聊、群详情、会议、待办、执行器、日程修改、批量操作和通讯录回归，共 110 项通过，其中 PostgreSQL 回归 34 项。合成模型响应覆盖原群名单、发起人指定参会范围、范围缺失或冲突时停止生成确认卡、非成员拒绝和缺少原群拒绝。
- 零新增依赖或迁移。本轮未执行发布或真人联调，可回滚至本次改动前的应用版本。提交记录见 `git log -1 -- src/eureka/tools/calendar_tools.py`。

- 清理未使用的 Planner 和确认消息包装、文档常量及导入。全群会议通过 `resolve_named_staff` 解析追加参会人，仍按群成员和发起人去重，并沿用现有候选卡和人数校验。本地单元回归 356 项通过、15 项跳过，群聊、会议及待办 PostgreSQL 回归 34 项通过。无新增依赖或迁移。未部署，可回滚至前一应用版本。提交记录见 `git log -1 -- src/eureka/tools/gateway_meeting.py`。

### 2026-12-11 E-012/C15 单聊与群聊指派多人待办

- **IN_PROGRESS**。私聊可点名多位同事。群内可直接指派或引用消息，支持点名和原群全员。全员包含发起人，单条最多 10 位执行人。原群绑定和私聊接续复用会议流程，通讯录同名或成员名单不完整时请发起人先明确人员。
- `agent/planner.py` 和 `tools/todo_tools.py` 扩展现有提案工具。群聊接续和待办提案沿用加密 Inbox。确认卡列出全部执行人，回查按确认时的执行人集合严格核对。继续使用原有写入账本、确认绑定和撤权检查。
- 本地 `python -m pytest -q --tb=short --ignore-glob='*_postgres.py' --ignore=tests/test_health.py` 结果为 353 项通过、15 项跳过。群聊、待办和会议 PostgreSQL 回归 34 项通过。旧 Inbox 待办回归 22 项通过、2 项跳过。使用合成模型与钉钉响应验证了原群绑定、非成员与同名拒绝、单张私聊确认卡、一次创建和完整名单回查。
- 零新增依赖或迁移。多人在钉钉待办列表的可见性与真实详情回查待获准联调。未执行发布，可回滚至修改前应用版本。提交记录见 `git log -1 -- src/eureka/tools/todo_tools.py`。

### 2026-12-11 E-008/C10 零依赖 OOXML（PPTX / XLSX）本地文件解析补齐

- **IN_PROGRESS**。基于 Python 标准库 `zipfile` + `xml.etree.ElementTree`（零新增依赖、纯内存解析、兼容 K8s `readOnlyRootFilesystem: true`）补齐 `.pptx` 与 `.xlsx` 本地/下载文件正文提取，并统一 `.docx` / `.pptx` / `.xlsx` 的共享流式防炸护栏。
- 实现变更：
  - 新增 [ooxml.py](../src/eureka/integrations/dingtalk/ooxml.py)：统一 `_ZipBudget` + `_BudgetedStream` 共享 `8 MB` 解压上限与 `256` XML 条目上限、`.rels` 路径穿越拦截及 OLE2 魔数加密检测（`EncryptedOOXMLError`）；PPTX 按 `presentation.xml` + `.rels` 还原播放顺序（缺省自然排序）、支持组合图形 `p:grpSp` / 表格 `a:tbl` / `mc:AlternateContent` / 演讲者备注（过滤页码占位符）；XLSX 按 `workbook.xml` 还原多 Sheet 名称与顺序、以 `ET.iterparse` 流式解析 `sharedStrings.xml` 与 `sheet*.xml` 并及时释放节点、过滤 CJK `<rPh>` 拼音注音、解析 `styles.xml` 还原内置与自定义日期序列号（兼容 1900 闰年 Bug 与 1904 日期制）及单行 `256` 列稀疏列上限；同步将 `.docx` 迁入按 `<w:body>` 顺序流式解析，普通段落照旧、`<w:tbl>` 按 `<w:tr>`/`<w:tc>` 拼成 Markdown 表格行（`| 列1 | 列2 |`，转义单元格 `|`、跳过空行、兼容 `<w:sdt>` 内容控件与嵌套表格，并在表中途达字符预算时刷新已收集行）。
  - 更新 [dws_docs.py](../src/eureka/integrations/dingtalk/dws_docs.py)（`DOWNLOADABLE_TEXT_EXTENSIONS` 纳入 `pptx`/`xlsx`，加密 OOXML 映射 `unsupported_type`、解压超限映射 `file_too_large`、空工作簿映射 `empty_text`）、[doc_read_reply.py](../src/eureka/tasks/doc_read_reply.py)（更新不支持类型提示文案）与 [doc_tools.py](../src/eureka/tools/doc_tools.py)（补充工具描述中的 `pptx`/`xlsx`，对外工具数 `+0`）。
- 本地验证：
  - 新增 [tests/test_ooxml.py](../tests/test_ooxml.py) 并扩展 [tests/test_dws_docs.py](../tests/test_dws_docs.py)、[tests/test_dws_docs_postgres.py](../tests/test_dws_docs_postgres.py)；
  - 全量单元测试：`.venv\Scripts\python.exe -m pytest --basetemp=<scratch> -q --tb=short --ignore-glob="*_postgres.py" --ignore=tests/test_health.py` → `339 passed, 15 skipped`（含 DOCX 表格 Markdown 行保序、多段单元格折叠、嵌套表、修订删除过滤及表中途截断单测）；
  - 临时 PostgreSQL 16 集成测试：`$env:PYTHONUTF8='0'; .venv\Scripts\python.exe -m pytest --basetemp=<scratch> tests/test_dws_docs_postgres.py -q --tb=short` → `4 passed`（含 PPTX 单卡原位回复与 XLSX 关键词检索 Outbox 回退）。
- 零新增依赖、零新增数据库迁移。本轮未构建镜像、未部署远端测试集群、未执行真机钉盘真实 PPTX/XLSX 联调，C10 保持 `UNVERIFIED`；代码回滚恢复本次提交前的应用版本。提交记录见 `git log -1 -- src/eureka/integrations/dingtalk/ooxml.py`。

### 2026-12-11 E-008/C10 按标题读取的匹配与按需翻页

- **IN_PROGRESS**。Gateway 按显式扩展名与规范化标题、标题包含、模糊候选、搜索兜底顺序定位文档。仅自动读取唯一精确标题。同名仅列出同层候选，弱匹配提示发原文链接或补充完整标题。选中的结果继续使用原委托和读取前元数据核验。
- `gateway_documents.py` 实现匹配，`dws_docs.py` 复用现有游标和撤权检查。第一页无精确标题且游标有效时，最多再读一页，每页 10 条。`doc_read_reply.py` 与 `model_read_outcomes.py` 显示消歧原因和未查完状态。
- 设置 `PYTHONUTF8=0` 并使用独立临时目录。`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=<scratch> --ignore-glob='*_postgres.py' --ignore=tests/test_health.py --tb=short` 为 364 项通过、15 项跳过。`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=<scratch> tests/test_dws_docs_postgres.py --tb=short` 为 4 项通过。另运行 `python -m pytest -q -p no:cacheprovider tests/test_dws_docs.py` 为 18 项通过。[脱敏证据](evidence/E-008/c09-c10-dws-docs.md#7-2026-12-11-按标题读取的匹配与分页回归)
- 零新增依赖、权限或迁移。首屏已有精确标题时按当前已见候选处理，预算以外仍可能存在同名项。远端发布和真机单聊待验，C10 保持 `UNVERIFIED`。回滚可恢复上一应用版本。提交为 `aacad50`。

### 2026-12-11 E-008/C10 文档摘录、表格和下载边界

- **IN_PROGRESS**。`gateway_documents.py` 与 `doc_read_reply.py` 分别记录预览裁剪和关键词扫描范围。`ooxml.py` 在提取时记录幻灯片和工作表正文位置，`dws_docs.py` 按实际读取内容修正位置并保留 JsonML 表格行列。下载先核对标准响应头，再以流式字节上限兜底。
- 设置 `PYTHONUTF8=0` 并使用独立临时目录。`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=<scratch> --ignore-glob='*_postgres.py' --ignore=tests/test_health.py --tb=short` 为 368 项通过、15 项跳过。`.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=<scratch> tests/test_dws_docs_postgres.py --tb=short` 为 4 项通过。[脱敏证据](evidence/E-008/c09-c10-dws-docs.md#8-2026-12-11-文档摘录表格和下载边界回归)
- 零新增依赖、权限或迁移。位置按已提取的可读文本提供。Markdown 表格保留行列文本。钉钉真机展示与真实钉盘文件待验，C10 保持 `UNVERIFIED`。本轮未部署，回滚可恢复上一应用版本。提交可用 `git log -1 --grep='fix: preserve document read coverage and source locations'` 查询。

### 2026-12-11 E-008/C10 文档检索召回提速与交互卡片点选消歧

- **IN_PROGRESS**。针对 C10 按标题读取的 4 项效率与体验缺口完成优化，并将 `clarify` 候选接入钉钉原生互动选择卡片点选（零新增第三方依赖、零新增应用权限、零 Helm Chart 变更）：
  - **效率与去重 RPC**（[dws_docs.py](../src/eureka/integrations/dingtalk/dws_docs.py)、[gateway_documents.py](../src/eureka/tools/gateway_documents.py)）：按标题读取单页拉取量由 `10` 提升至 `30`（`DOC_TITLE_PAGE_SIZE = 30`，2 页覆盖 60 条），`stop_when` 改为检出 `>= 2` 篇精确同名时才早停（消除跨页同名漏检）；`read_my_doc_by_query` 内单次鉴权并复用已验证 `DwsMcpClient` 贯穿搜索、兜底与读取，命中搜索结果已有完整元信息时跳过重复 `get_document_info`；支持 `node_id` 旁路直读（跳过搜索并强制经 `get_document_info` 重新核验可见性）。
  - **召回与消歧优化**（[gateway_documents.py](../src/eureka/tools/gateway_documents.py)）：完整搜索（`not search_incomplete`）下唯一 `title_contains`（兼容 `-`/`_` 等分隔符，仍保留版本号 `.`）直接读取减少无谓 `clarify`；主搜索 0 命中时依次执行 1 次去噪降级词重搜（如剥离年份/「终版」等口语修饰）与 1 次最近访问文档列表（`get_recent_list`）标题匹配兜底，且兜底命中只产出 `clarify` 绝不静默误读。
  - **交互卡片点选闭环**（[0039_doc_read_batch_selection.py](../migrations/versions/0039_doc_read_batch_selection.py)、[batch_selection.py](../src/eureka/tasks/batch_selection.py)、[model_tool_executors.py](../src/eureka/tasks/model_tool_executors.py)、[model_query.py](../src/eureka/tasks/model_query.py)、[delivery.py](../src/eureka/tasks/delivery.py)、[delivery_handlers.py](../src/eureka/tasks/delivery_handlers.py)、[gateway_calendar.py](../src/eureka/tools/gateway_calendar.py)、[worker.py](../src/eureka/apps/worker.py)、[bot.py](../src/eureka/apps/bot.py)）：新增迁移 `0039_doc_read_batch_selection` 扩展 `batch_selections.kind` 支持 `'doc_read'`，复用既有 `EUREKA_MODEL_QUESTION_KEY` 加密载荷（保持 Bot 无 DWS/OAuth 密钥隔离）与原生表单模板 `c2a6355b-9724-4f7e-9653-d33fcb3311bb.schema`（`formCard.enabled=1` 时将 `clarify` 转为可勾选候选卡，关闭或发卡失败自动降级纯文本）；勾选提交后通过 `node_id` 旁路直读所选文档（单次最多 3 篇），完成后原地更新卡片为「已完成」并下发正文或关键词命中片段，全程校验租户、本人身份、重复点击幂等与 `/revoke` 即刻阻断。
- 本地验证：
  - 全量单元测试：`.venv\Scripts\python.exe -m pytest --basetemp=<scratch> -q --tb=short --ignore-glob="*_postgres.py" --ignore=tests/test_health.py` → **`371 passed, 15 skipped`**（含 [tests/test_dws_docs.py](../tests/test_dws_docs.py) 去重 RPC、跨页同名检出、唯一 `title_contains` 直读、去噪词与最近文档 0 命中兜底、`node_id` 旁路直读与 `build_doc_selection_spec`）；
  - 临时 PostgreSQL 16 集成测试：`$env:PYTHONUTF8='0'; .venv\Scripts\python.exe -m pytest --basetemp=<scratch> tests/test_dws_docs_postgres.py -q --tb=short` → **`5 passed`**（覆盖迁移 `0039` 升降级、`doc_read` 卡片下发、跨员工点击拒绝、重复点击幂等、`node_id` 直读与卡片刷新/正文下发、取消及 `/revoke` 阻断）；联动 `tests/test_todo_write_postgres.py` + `tests/test_meeting_invite_postgres.py` 回归全通过。
- 部署与回滚：零新增依赖；部署前需应用前向迁移 `0039_doc_read_batch_selection`（仅放宽 `batch_selections.kind` 约束，无需新表与新 DB 权限，回滚应用时可保留兼容的前向迁移）；真机单聊交互卡片点选与真实钉盘联调完成前 C10 保持 `UNVERIFIED`。提交记录见 `git log -1 -- migrations/versions/0039_doc_read_batch_selection.py`。
### 2026-12-08 E-005 双员工只读准入

- IN_PROGRESS。日历只读名单贯穿 OAuth scope、帮助、模型工具展示、Gateway 和 Outbox。Worker 从现有日历只读 Secret 读取 `EUREKA_CALENDAR_READ_ACTORS` JSON 列表，兼容原单员工键。显式空列表关闭该能力。仍按任务主体使用本人委托；待办复用现有支持多员工的 DWS 准入。无新增迁移。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 439 项通过。新增临时 PostgreSQL 用例用两个连接并发处理同一安装的两条自然语言消息，校验各自委托、同名资源的回复隔离，以及 A 在投递前撤权时 B 仍收到结果。模型及日历数据为合成夹具。现有待办 A/B 隔离和撤权用例通过。`helm lint deploy/helm/eureka` 与 `git diff --check` 通过。
- eureka-dev 只读核对时 Bot 和 Worker 就绪，Worker 配置引用单员工日历键，未配置员工列表或待办读取通道。双员工真机验收 BLOCKED，待配置两位获准且各自授权的测试员工及待办通道。未发布候选版本。回滚可恢复单员工名单或关闭日历读取开关。
- 单步、固定流程与循环对照及卡片续办仍待实施。V2-007 保持 Pending。

### 2026-12-08 E-005 模型选择检查点与对照样本

- IN_PROGRESS。Alembic `0036_agent_model_steps` 新增短期加密模型步骤，由现有问题记录级联清理。Worker 在租约下原子登记首步，在事务外请求模型，校验工具参数后再持久化。接手时按当前工具清单重验已完成选择。请求已登记但无已验证回执时保留一次派发语义。写入继续由现有确认及账本执行。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 440 项通过。新增回归在模型步骤落盘后模拟 Worker 中断，替换租约后复用加密结果、完成 Gateway 与 Outbox，模型请求仅一次，完成时清理步骤。候选镜像未构建或发布。发布前执行迁移及运行角色赋权，应用回滚前向保留新增表。
- [对照样本](evidence/E-005/comparison-cases.md)已登记 11 条合成用例及评分口径。模型续步、工具观察落盘、固定流程对照及实际耗时与成本仍待实施和采样。双员工真实配置阻塞同上一项。

### 2026-12-08 E-005 群消息受控续步

- IN_PROGRESS。Worker 试点开关 `dwsMcp.messageSearchFollowup` 默认关闭。启用既有 C08 群消息检索后，明确限定群的首次搜索完整且没有命中时，模型可提议一个不同的关键词或结束。二次 Gateway 调用沿用员工委托、已解析会话 ID、日期和发件人范围。重名、部分结果和权限失败沿用 C08 回复。二次模型输入只有请求、首个搜索词与完整空结果提示。
- 加密持久化两步模型选择和搜索观察。结果已落盘时重用，派发未知时按上限收尾。工具观察额外绑定委托引用，继续使用时复核授权。已有问题记录过期或办结时级联清理。新增状态仍由尚待发布的 `0036_agent_model_steps` 引入。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 441 项通过。合成 C08 双步用例校验两次调用的群、员工、日期和发件人范围。新增接手用例在第二次模型选择后、第二次工具调用前模拟中断，由新数据库连接接手，复用首次工具结果和两次模型选择，无重复调用。`helm lint deploy/helm/eureka` 和 `git diff --check` 通过。
- 本轮验证完整空结果后的换词补查。评审异议的证据综合、固定流程与单步对照测量、互动卡片选择及真实账号验收仍待完成。关闭开关可回到现有 C08 单步路径。未部署候选镜像。

### 2026-12-08 E-005 单场会议选择与改期确认

- IN_PROGRESS。已有日历修改工具增加单目标选择字段。命中多个候选时用原生表单卡选一场，选择只排队生成变更确认，继续使用既有写入账本和独立回查。部分日历结果要求缩小范围，多个选择或无有效选择要求重新选择。重复表单回调不覆盖已有卡片状态。Alembic `0037_calendar_target_selection` 增加候选卡类型。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 442 项通过。临时 PostgreSQL 从真实 Planner 和 Gateway 入口验证 A 的选会任务等待且无活动 Job，B 获得本人日历回复。关闭原连接后，用新连接对原卡验证错员工、多选、重复提交和一次变更确认，最终只发一次模拟 PUT，账本 VERIFIED 且回查时间与确认卡一致。钉钉、模型与外部日历响应为合成夹具。`helm lint deploy/helm/eureka`、`git diff --check` 通过。
- 试点仍受当前日历写入准入及表单配置控制。候选版本未部署。真机需两位已授权员工、可用表单和明确获准写入的测试会议。跨轮“刚才那场”引用和三路对照尚未验收。回退镜像前先处理仍等待选择的新版卡，应用回退保留前向迁移。

### 2026-12-08 E-005 跨轮引用本人日历结果

- IN_PROGRESS。支持「把刚才那场会推迟半小时」等明确引用上一条日历结果的改期请求。Alembic `0038_calendar_context` 保存 5 分钟加密日期和对象引用，按企业、安装、员工、私聊和当前委托读取。Worker 将引用固定到本次任务，交给 Gateway 从本人日历重新核对。模型只收到日期范围，候选由服务端限制为原结果中的对象。多个候选继续使用选会卡与改期确认卡。过期、未投递、结果不完整或撤权时要求重新查询。撤权清理对应员工引用。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 442 项通过。扩展同一条临时 PostgreSQL 链路，先查询并投递 A 的日历，再验证换私聊、过期引用无法续办。随后从原私聊引用，排除后来出现的同名会议，在 B 并发查询后换连接接手原卡，重复选择及确认仍只有一次模拟 PUT 并独立回查。模型与钉钉接入使用合成回执。`git diff --check` 通过。
- 候选镜像未部署，发布前须迁移和赋权。双员工真机仍缺获准的第二员工及测试会议。三种执行方式的对照测量待完成。

### 2026-12-08 E-005 群消息三路对照

- IN_PROGRESS。明确要求评审结果及异议时，受控循环可以根据完整首轮结果中的唯一 ADR/DEC 编号继续查证。模型只收到是否找到可用引用的状态，由服务端在原群、日期和发件人范围查证。回复仍基于 Gateway 返回的来源，试点开关默认关闭。
- [群消息三路对照](evidence/E-005/comparison-cases.md#群消息首轮三路对照)覆盖 D01–D06。单步正确办成 1/3，固定流程和循环各 3/3，三种方式在其余 3 条均正确收尾。每套模型调用分别为 6、6、9。固定流程在该样本上办成率与循环相同，调用更少。真实 token 用量、费用和网络延迟未观测。日历、待办及固定条件任务的三路对照仍待执行。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 443 项通过，`git diff --check` 通过。未发布候选版本。真实授权与客户端验收依赖同前。V2-007 保持 Pending。

### 2026-12-08 E-005 日历与待办固定条件流程及对照

- IN_PROGRESS。固定流程仅在本人日历查明当天 12:00 至次日 00:00 完全空闲时查未完成待办，保留跨午间日程和部分结果语义。复用 Worker Gateway、短期加密检查点和原回复通道，待办继续按本人委托查询。部署开关 `oauth.conditionalTodo` 默认关闭。
- [日历与待办三路对照](evidence/E-005/comparison-cases.md)覆盖 S01–S02、F01–F03。单步正确办成 2/4、正确收尾 0/1，固定流程和 Agent Loop 均为 4/4 与 1/1。每套模型调用分别为 5、5、6。固定流程使用更少模型调用。测试耗时来自本地 PostgreSQL、Worker 与模拟 Outbox，真实费用未测。
- 全量 `uv run --locked --group integration --group runtime-poc pytest -q` 实测 444 项通过，Helm lint 与 `git diff --check` 通过。再次只读检查 eureka-dev 有就绪 Worker，仍只有单员工日历配置，待办通道、写入试点及表单开关均未启用。真实双员工验收 BLOCKED，未部署候选版本。
- 真实模型探测使用 eureka-dev Worker 实际解释器及既有配置。单次合成日程选工具 HTTP 200，选中本人日程工具，耗时 1,011.70 ms，用量 712 token。未调用钉钉资源，证据见对照文档。费用与三路真实模型对照待测。

### 2026-12-08 E-005 真实模型路由与用量采样

- IN_PROGRESS。新增 `scripts/e005_model_probe.py`，使用 eureka-dev 已配置模型对候选 Planner 的合成输入采样。依据前两轮观测收窄明确群评审的工具清单及续步参数。最后一轮 8 个请求均 HTTP 200，条件组合和两类续步选中预期工具，群评审首轮调用参数仍与冻结夹具不一致。
- [模型采样与用量估算](evidence/E-005/comparison-cases.md)记录模型耗时、输入及输出 token。按固定用例分支估算，循环比固定流程多 4 次模型请求及约 18.5% token。计价依据、真实数据和真机并发待验。
- 全量 `uv run --locked --group integration --group runtime-poc pytest -q` 实测 444 项通过，`git diff --check` 通过。未访问真实办公数据，未部署候选版本。V2-007 保持 Pending。

### 2026-12-08 E-005 并发配额与本地候选镜像

- IN_PROGRESS。每个企业安装下每名员工同时持有至多一个有效 `model_query` 租约。领取前跳过已有活动查询的员工，事务内用员工作用域锁复核并发领取，等待卡片和已到期租约释放名额。Helm 新增 `runtime.workerReplicas`，默认 1，Bot 保持单实例。
- `uv run --locked --group integration --group runtime-poc pytest -q` 实测 445 项通过。新增 PostgreSQL 用例覆盖 A 的多条排队请求、不同私聊共享配额、另一连接未提交的竞争领取、B 的任务先于 A 的积压任务办结，以及过期租约接手。Helm 渲染已核实 1 个 Bot、2 个 Worker；Helm lint 与 `git diff --check` 通过。现网负载及连接池容量待验。
- 本地以工作树构建 Linux amd64 验证镜像，镜像内成功加载 API、Bot、Worker，Alembic head 为 `0038_calendar_context`，运行时无 LangGraph。该镜像用于本地校验，正式脚本要求从干净提交构建。未推送或部署。只读核对 eureka-dev 仍为 1 个就绪 Worker，双员工真机及原卡验收缺第二员工的独立授权和明确获准改期的测试会议。

### 2026-12-08 E-005 真机预检和发布准备

- IN_PROGRESS。复用 `main` 的 `4389475` 发布前升级与赋权实现及测试。候选镜像发布前由 Job 升到 `0038_calendar_context` 并向既有运行账号赋权。eureka-dev 服务端预演在当前释放配置上通过，显示数据库钩子及三个应用 Deployment 指向同一候选摘要。预演所用本地验证摘要尚未推送，未执行钩子或实际升级。
- 全量 `uv run --locked --group integration --group runtime-poc pytest -q` 实测 447 项通过。补充运行角色针对新增会话、步骤表的权限断言后，发布定向套件 13 项通过，其中迁移 Job 在临时 PostgreSQL 从 `0028_todo_read_reply` 升级、测试赋权失败后重试，运行角色可清理会话和更新检查点且无改表权限。`git diff --check` 通过。
- [双员工真机验收](evidence/E-005/live-acceptance.md)仍 BLOCKED。用只读预检在 eureka-dev 实测：安装有效，模型启用，有效个人委托 0，日历名单 1，待办及日历均已就绪的员工 0，表单卡与确认卡关闭，E-005 Schema 尚未安装。需要两位获准员工、配置的待办与卡片通道，以及允许 A 改期的测试会议。已记录按同一机器人验收和回滚步骤。

### 2026-12-09 E-005 eureka-dev 候选发布

- IN_PROGRESS。候选代码提交 `394d85e` 从干净工作树通过 `make build` 构建 Linux amd64，`make push` 发布 `20261209-394d`，摘要 `sha256:7c7858a4b60c65b09b6889327ffe6a606d14d82e875daf6b7f2c8f29b452c9d2`。仅在批准的 `kubernetes-admin@kubernetes / eureka-dev` 发布，通过服务端预演后执行迁移和赋权钩子，Job 完成。Helm `eureka-v2` revision 24 为 deployed，API 1/1、Bot 1/1、Worker 2/2，`make smoke` 的存活和就绪检查均通过。回滚目标为 revision 23，保留已应用的数据库迁移。
- 发布后用新 Worker 运行 `scripts/e005-preflight.py`。候选 Schema 已存在，安装和模型已启用，有效员工委托 0，日历名单 1，同时具备日历与待办的员工 0，写入试点、表单卡和最终确认卡未启用。只部署运行时，未开展真实办公写入。双员工客户端验收与原卡重启续办仍 BLOCKED，依赖两位测试员工各自授权和一场获准改期的测试会议。详见 [验收步骤](evidence/E-005/live-acceptance.md)。

### 2026-12-09 E-005 真机验收阻塞复核

- BLOCKED（真实双员工与原卡续办）。revision 24 发布后的重复只读预检确认候选 Schema、模型与安装就绪，有效员工委托仍为 0，日历名单 1，日历与待办共同准入 0，两种卡片关闭。钉钉客户端可定位 Eureka 会话，本轮未发送消息或提交授权。仍需配置两名获准参与者并由本人授权，明确 A 可改期的会议。模型样本已记录 token 和耗时，金额仍缺部署计价依据。[验收步骤](evidence/E-005/live-acceptance.md)

### 2026-12-09 E-005 单员工真机反馈

- 真机截图确认一名员工在 Eureka 私聊发起自然语言查日程，收到主日历为空的回复。只读预检确认 1 份有效日历委托。截图中自然语言约会收到帮助。当前测试环境日历写入、DWS MCP 和两种卡片均关闭。
- 本地修正已具备日历读取权限的员工在约会能力关闭时的回复，直说目前只能查日程。定向回归 16 项通过，其中新增用例确认未调用模型、办公接口或写入账本。修改未部署。第二员工、待办和原卡改期验收待完成。

### 2026-12-09 eureka-dev 办公工具默认配置

- `166a446` 发布到 `kubernetes-admin@kubernetes / eureka-dev`，`eureka-v2` revision 25，镜像摘要 `sha256:28ed11cf0fec2b8795ba963baed705f5273581bb4550e89f68a0d306162a5cb6`。迁移和赋权完成，API 1/1、Bot 1/1、Worker 2/2，存活和就绪检查通过。回滚 revision 24。
- `deploy/eureka-dev.tools.yaml` 启用日历和待办读写、DWS 人员和群消息、两类交互卡、AI 卡及两个只读组合策略。Secret 名单沿用已有单员工日历试点。候选预检确认 1 份有效员工委托及两类交互卡开关。已配置与钉钉真实权限分开验收。知识库没有批准的 workspace 配置；独立 Todo MCP 没有客户端凭证，待办已配置 DWS 通道。
- 全量回归 448 项通过。真实会议写入未执行。
- 部署后真实模型选工具探测共 3 次。一条合成约会请求未选择工具，随后两条合成请求（明确结束时间、仅给开始时间各一条）均输出含参会人的日历创建提议。只测试模型，未查找同事或发送会议邀请。
- 双员工真机复测：A 收到约会确认卡；B 查日程时看到授权核验卡，约会时收到帮助菜单。测试 Worker 只读预检确认有效委托 2、日历读取名单 1、日历和待办均已准入 1。双员工验收仍为 BLOCKED。[真机记录](evidence/E-005/live-acceptance.md)
- E-005 多员工准入。日历及待办写入支持安装内独立员工名单，兼容原单员工配置。两个合成员工分别完成约会确认、单次写入与回查，449 项回归通过，Helm lint 通过。真人写入仍待批准的测试资源。
- 发布代码 `154f6a6` 至 eureka-dev revision 26。两名测试员工的日历读取、日历写入、待办写入及 DWS 名单已配置；运行时预检确认有效委托及日历、待办写入准入均为 2。API、Bot、两个 Worker 就绪。真人操作待复测。回滚代码使用 revision 25，配置回滚需单独恢复对应 Secret 名单。
- E-005 真机确认卡点击排障。钉钉 POST 到达测试边缘 Nginx 后，标准确认路径误落入默认上游并返回 502。在 eureka-dev 修订边缘 ConfigMap，补齐标准确认路径及子路径到 V2 API 的转发，并重启边缘实例。无凭证探测到达 API 并被拒绝；真实确认和外部写入待复测。回滚时仅移除本次新增的两条 location 并重启边缘实例。
- 用户确认会议确认卡复测符合预期。测试 API 核对两次 `confirmed` 且卡片更新成功；只读账本核对两条 `VERIFIED` 来自同一员工。双员工同时使用、原卡跨重启续办及重复提交仍待独立验证。

### Agent Runtime 上下文提取

- IN_PROGRESS。将任务所有权校验、个人委托解析、加密问句和可恢复模型检查点统一封装在 `tasks/agent_runtime.py`，由现有 Worker 入口使用。保留 Gateway 和个人授权边界，无数据库变更。449 项回归通过。集群 API 请求超时，本次未部署。后续继续统一执行模式、预算及工具注册。

- E-005 Runtime IN_PROGRESS。Worker 已通过统一策略为普通请求、条件待办与群消息续搜选择执行模式。增加 8 个策略用例，457 项回归通过。测试 K8s API 复查仍超时，本轮未部署。仍需统一工具注册、累计预算和实际效果评测。[模式契约](adr/DECISIONS.md#e-005-执行模式选择契约集成候选)
- E-005 Runtime IN_PROGRESS。模型计划检查点绑定原个人委托，模型返回后重验委托，恢复不得沿用旧授权的计划。升级后缺少绑定的短期检查点按失效处理。460 项回归通过。K8s API 复查超时，未部署。已有单次输出上限，任务累计预算仍待补齐。
- E-005 Runtime IN_PROGRESS。检查点首次派发前用数据库时钟核对租约余量，至少保留 30 秒（连接超时 3 秒、读取空闲超时 25 秒及 2 秒余量）。已保存结果仍可在有效租约内重放。461 项回归通过。测试集群 API 超时，本轮未部署。该门槛并非严格的 HTTP 总时限，累计 Token 和工具预算仍待统一。
- E-005 Runtime IN_PROGRESS。模型响应由该步实际注册的工具变体校验。个人日程变体拒绝参会人字段，会议变体保留现有流程；续步复用同一模型工具定义。461 项回归通过，覆盖模型返回未准入参会人字段的场景。测试集群 API 仍超时，本次未部署。
- E-005 Runtime IN_PROGRESS。模型选择和检查点工具观察都执行两步上限，越界在数据库和外部调用之前拒绝。每次模型请求仍申请最多 1,024 输出 Token。462 项回归通过。上限只覆盖检查点步骤，尚无累计输入 Token 或 Gateway 内部调用预算。本次未部署。
- E-005 群消息 IN_PROGRESS。决议编号续搜在同群同日期内合并首轮原文与续搜原文，按消息 ID 去重并展示续搜引用。无匹配或续搜不可用时保留首轮证据并提示结果不完整，拒绝跨群结果。462 项回归通过，三路 Worker 对照用例另行复跑并验证保留首轮原文。均为合成办公数据，未部署及真机验收。
- 待办状态管理 IN_PROGRESS。Worker 识别明确的完成、重新打开等请求，并返回钉钉待办操作提示，避免误交给创建工具。468 项回归通过，新增 6 个意图区分用例。实现真实状态写入仍需核实个人接口、权限、回查和批准的测试样本。测试集群 API 请求超时，本轮未部署。
- E-012 待办读写回查 IN_PROGRESS。个人类型的回查记录必须包含请求者的个人空间 ID，防止用同企业 ID 或空 ID 将不匹配记录误判为已回查。拒绝用非布尔值冒充待办状态筛选参数。470 项回归通过，新增两个个人空间不匹配用例。测试集群 API 超时，未部署。真实接口回查仍待验收。
- E-005 只读验收取证 IN_PROGRESS。迁移 0039 增加无业务正文的任务标记，在完整日历或待办结果被 AI 卡片接口接受后记录。预检新增两小时脱敏计数。470 项本地回归通过，新增日历卡片不重复创建 Outbox 的 PostgreSQL 用例单独通过。按负责人要求因安全组挂起 K8s 测试及真机验收；本地研发继续。应用可先回退，数据库降级会移除此记录字段。
- E-005 评测及可观测性 IN_PROGRESS。实际模型请求记录脱敏调用阶段、耗时及有效输入输出 Token，缺失用量单独表示。检查点重放不发起请求。472 项本地回归通过。按负责人要求继续挂起 K8s 和依赖它的真机测试。
- E-005 三路 Worker 评测 IN_PROGRESS。11 个合成办公用例验证单步、固定流程和限界循环的模型用量逐样本归集，正确数分别为 6、11、11。固定流程与循环在本批样本正确数相同，后者多 4 次续步。472 项本地回归通过。K8s 测试仍挂起，未采集真实成本。[对照记录](evidence/E-005/comparison-cases.md)
- E-008/C09 文档搜索 IN_PROGRESS。现有 Worker 向获准员工提供文档搜索工具，模型仅提议关键词。Gateway 使用服务端配置的单一知识库和个人凭证，私聊投递复用加密 Outbox 及发送前节点 ACL 复核。保留 /find-doc。两条入口的 12 个 PostgreSQL 合成用例验证正常回复、撤权、ACL 改变及错误收件人等路径。真实委托权限仍待核验，K8s 测试继续挂起。
- E-008/C09 文档范围 IN_PROGRESS。排队的 /find-doc 请求密文和自然语言选工具检查点均绑定原知识库。配置切换后旧任务停止并提示失败；升级前缺少绑定的短期文档请求和检查点需重新发起。479 项本地回归通过，随后新增的命令密文跨库用例随 7 项定向测试一并通过。K8s 验收继续挂起。
- P1 Agent 可观测性 IN_PROGRESS。模型失败日志区分限流、超时、鉴权拒绝、连接失败、上游故障、非预期状态与无效 JSON。保持单次派发，失败响应正文和异常文本不进入日志。487 项本地测试通过，其中 7 项覆盖异常分类。告警阈值和真机限流行为仍待验证，K8s 挂起中。
- E-005/C08 群消息引用 IN_PROGRESS。结果为每条原文片段提供当次编号、北京时间（精确到秒）、会话名与发送人。利用已校验的来源字段，不生成未经核验的跳转链接。群历史和消息搜索的 AI 卡片对显式 Markdown 标记转义，保留文本通道输出。真实客户端展示及引用准确率仍需恢复 K8s 测试后验证。
- 全量本地回归 488 项通过，覆盖时间戳、无内部标识输出、Markdown 转义和原有员工隔离。
- E-005 多轮日历 IN_PROGRESS。按收件顺序选最近结果，校验结果在追问前已由钉钉接受。迁移 0040 记录 Outbox 接受时间；晚到结果拒绝引用，旧格式文本回复需重新查询。增补合成双员工续办用例中的晚到竞争验证，488 项本地回归通过。K8s 测试继续挂起，迁移未发布。
- E-005/C13 日程回查 IN_PROGRESS。仅本人日程回查拒绝带有冲突人员 ID 的 self 参会条目。提醒分钟数禁止将布尔值误判为整数。489 项本地回归通过，包含这两种异常响应。测试集群挂起，未部署。
- Agent Runtime 资源限制 IN_PROGRESS。Requests 响应钩子在缓冲正文前拒绝声明超过 64 KiB 的模型响应，关闭连接并记录固定错误分类。分块响应、缺少 Content-Length 或压缩后解码大小仍需流式上限；本次属于声明长度校验。K8s 测试仍挂起。
- 本地全量运行 489 项通过，会议模型夹具因未接收新增 hook 参数失败。修正夹具后，模型指标、会议及联系人 22 项定向回归全部通过。
- Agent Runtime 资源限制 IN_PROGRESS。模型 HTTP 200 正文改为流式读取，应用累计解码字节超过 64 KiB 即停止并关闭响应，缺少 Content-Length 也受限。保留声明长度预检和单次派发语义。491 项本地回归通过，覆盖无长度超限以及不继续消费后续分块。严格任务总时限仍待统一。K8s 测试继续挂起。
- Agent Runtime 派发预算 IN_PROGRESS。新模型请求和检查点工具观察统一取 Worker 租约与原始问题有效期两者中较早的时间，分别要求至少 30 秒和 10 秒余量。检查点重放不消耗派发余量。492 项本地回归通过，随后新增的 PostgreSQL 原始问题仅余 10 秒时拒绝模型派发用例单独通过。尚未实现运行中 HTTP 取消或覆盖全部 Gateway 内部调用，K8s 继续挂起。
- E-005 Runtime 单步派发 IN_PROGRESS。模型选择后，单步 Gateway 调用及写入提议准备前重新校验任务所有者、原委托和至少 10 秒派发余量。限界循环继续在各观察检查点检查余量。493 项本地回归通过，模型响应期间原请求失效且无办公 API 调用的新增 PostgreSQL 用例单独通过。K8s 和真机验收继续挂起。
- Agent Runtime 模型时间保护 IN_PROGRESS。加入从 HTTP 派发开始计算的 28 秒单调时钟预算，收齐响应头后及每次正文分块返回时检查，超时关闭响应并记录脱敏分类。阻塞中的网络读取仍受 Requests 空闲超时约束，本轮没有实现异步中断。K8s 继续挂起。
- 全量本地 495 项通过，包含跨预算分块后停止读取并关闭响应的回归。
- Agent Runtime 模型输入保护 IN_PROGRESS。模型请求派发前校验 JSON 序列化后的长度，超过 32 KiB 拒绝并记录固定分类。检查包含用户输入、系统提示及实际工具定义。该阈值衡量请求大小，供应商输入 Token 限额与实际累计用量仍需验证。K8s 测试继续挂起。
- 497 项本地测试通过，覆盖全部准入工具的正常请求及工具定义超限时零派发。
- Agent Runtime 输出预算 IN_PROGRESS。供应商报告有效的 completion_tokens 且超过单次申请的 1,024 时，拒绝使用该响应选择工具，仍记录脱敏用量。用量缺失或类型无效保留原兼容语义，无法核实供应商是否守限。模型正文 JSON 的递归解析错误也归类为无效响应。K8s 继续挂起。
- 500 项本地回归通过，覆盖输出用量等于上限、超过上限及正文递归解析错误。
- Agent Runtime 提议校验 IN_PROGRESS。模型正文与工具参数拒绝重复 JSON 字段和 NaN/Infinity 字面值；工具参数必须是 JSON 字符串，递归解析错误按提议失败处理。新增合成取证覆盖重复身份字段时零办公接口调用。K8s 测试继续挂起。
- 504 项本地回归通过，其中包含新增 4 项模型参数拒绝场景。
- E-005 Runtime 解耦 IN_PROGRESS。消息检索的模式选择、派发保护、卡片进度及单步/限界续搜路由集中到 agent_message_search。现有 Worker 入口保留能力准入及结果交付，继续复用 Gateway 和持久检查点。K8s 测试继续挂起。
- 504 项本地回归通过，含两员工消息隔离与三路 Worker 对照。
- E-005 Runtime 解耦 IN_PROGRESS。当天时间范围复核、日历空闲判断、待办续步和卡片进度统一由条件待办工作流执行，Worker 继续负责能力准入与交付。504 项本地回归通过，含固定流程与限界循环对照。K8s 和相关真机测试保持挂起。
- E-005 相对日期 IN_PROGRESS。模型时间提示、旧版今日查询工具和条件待办采用可信事件收件时间（北京时间），跨日执行仍用原日期。跨日条件待办回复显示具体日期。首次全量 504 项通过，新增用例因预期回复仍写「今天」失败；更新为具体日期后相关 Worker 定向测试通过。K8s 验收继续挂起。
- E-005/C08 相对日期 IN_PROGRESS。模型省略检索日期时，默认 14 日窗口按任务收件的北京时间确定；续搜复用已校验窗口，提议明确日期时保持显式范围。过滤窗口结束后一刻及之后的消息。505 项本地回归通过，包含跨日排队时不会检索执行当天消息。K8s 和真机验收继续挂起。
- E-005/C13 改期确认 IN_PROGRESS。带参会人的会议快照新增会议地点、说明、提醒和线上会议信息，兼顾上游缺少 updateTime 的情况。执行前发现这些字段变化即停止派发。旧格式未执行的会议确认卡升级后需重发。该核对发生在派发前，读取与写入之间仍依赖平台接口的并发保证。K8s 测试继续挂起。
- 507 项本地回归通过，其中新增地点与说明变化的两个批量改期用例均未派发写入。
- 单条日程未提交时，确认卡与文本回退提示先核对钉钉日历的最新状态再重新发起，只有遇到授权失效才提示重授权。26 项定向测试通过，未访问挂起的测试环境。
- E-005 批量日程撤权 IN_PROGRESS。每条创建、修改和取消在写入前复核委托，创建和修改在回查前后复核。回查期间撤权时保留 UNKNOWN，合成用例确认只派发一次。508 项本地回归通过，K8s 测试继续挂起。
- E-005 批量日程结果隔离 IN_PROGRESS。投递前校验原委托仍有效且结果密文未过期。PostgreSQL 合成用例覆盖委托到期而结果仍待发送，508 项本地回归通过。K8s 和真机测试继续挂起。
- E-005 单条日程和待办结果隔离 IN_PROGRESS。确认卡更新前复核原委托；委托失效则仅走不含日程或待办详情的纯文本状态回执。509 项本地回归通过，覆盖待办经回查后、卡片更新前委托到期。K8s 和真机继续挂起。
- E-005 确认卡回调 IN_PROGRESS。刷新卡片前核验原个人委托；失效时只更新通用状态，不重发标题、参会人或其他业务详情。510 项本地回归通过。K8s 和真机测试继续挂起。
- E-005 确认卡回调 IN_PROGRESS。重复确认只返回已处理状态，不再刷新卡片；重复取消或过期仍可恢复对应终态提示。512 项本地回归通过，K8s 和真机验收继续挂起。
- E-005 条件待办跨日 IN_PROGRESS。日期标签只用于日历判断和进度，不替换待办标题原文。只有同一天的日历观察才能给出忙闲结论。513 项本地回归通过，K8s 和真机继续挂起。
- E-005 固定流程预算 IN_PROGRESS。条件待办本地续步使用工具派发余量 10 秒，模型续步继续要求 30 秒。两者沿用原委托绑定、两步上限和持久检查点。514 项本地回归通过。K8s 与真机测试仍挂起。
- E-005 续步恢复 IN_PROGRESS。续步密文记录决策来自模型还是固定流程。遇到配置切换或缺少来源标记的旧续步，拒绝重用且不重新派发，沿用原工作流降级。517 项本地回归通过，K8s 和真机测试继续挂起。
- E-005 群消息证据 IN_PROGRESS。已发现决议编号但续步无法运行、模型停止或续步失败时，原文以部分结果返回，不声称已续查。520 项本地回归通过，K8s 和真机继续挂起。
- E-005/C08 检索证据 IN_PROGRESS。拒绝来源会话与消息记录不一致的搜索页，限定群搜索不接纳单聊，非法 singleChat 类型也拒绝。523 项本地回归通过，K8s 和真机继续挂起。
- E-012 待办筛选 IN_PROGRESS。Agent Gateway 对各读取通道统一复核完成状态，过滤与请求不匹配的条目并标明结果不完整。查询全部时保留两种状态。525 项本地回归通过，K8s 和真机继续挂起。
- E-005/C11 日历范围 IN_PROGRESS。本人主日历读取过滤与查询窗口完全不重叠的条目，保留跨边界的真实重叠日程。上游出现范围异常时返回部分结果，不据此判断完全空闲或生成可改期的完整快照。526 项本地回归通过，K8s 和真机继续挂起。
- E-005/C11 日历结果反馈 IN_PROGRESS。部分结果使用明确的卡片摘要；部分结果且无条目时直接说明无法确认空闲。527 项本地回归通过，K8s 和真机验收继续挂起。
- E-005 发布兼容性 IN_PROGRESS。本地 Helm 发布钩子将 0028 测试库迁移到当前版本，保留历史已完成任务与已接受 Outbox，不为历史记录补造卡片证据或投递时间。核验运行角色可更新新增字段。13 项发布定向测试与 Helm lint 通过，未访问挂起的测试集群。
- E-005 只读验收取证 IN_PROGRESS。新增真实 PostgreSQL、合成记录的定向测试，验证同一员工去重，排除其他安装、过期请求、失败任务和未记录卡片证据；第二名员工补齐两类结果后才达到双员工计数。定向用例通过。K8s 和端到端验收仍挂起。
- E-005 双员工卡片隔离 IN_PROGRESS。两个并发 PostgreSQL Worker 用独立员工委托读取带相同资源 ID 的合成日程，核对各自卡片只含本人结果、记录两份接收证据且无文本重复投递。3 项定向用例通过，真钉钉端到端验收仍挂起。
- E-005 双员工撤权 IN_PROGRESS。两个 Worker 并发查询时，在 A 的日历读取后、卡片更新前撤权；A 仅收到失败状态，B 正常收到本人日程且只记录一份完整结果证据。530 项本地回归通过，K8s 与真实钉钉测试仍挂起。
- E-005 Agent 配额隔离 IN_PROGRESS。持有本安装的同员工配额时，相同员工号、消息号和会话号在同企业另一安装以及另一企业同名安装均可独立领取任务。PostgreSQL 定向用例通过，K8s 验收继续挂起。
- E-005/C08 分页证据 IN_PROGRESS。相同会话内同一消息 ID 出现不一致时，移除该消息并保留无冲突结果，标记部分结果；一致的重复消息仍去重。16 项群消息定向测试通过，真实接口待验。
- E-012 待办分页 IN_PROGRESS。三个读取通道复用同一去重规则。同一待办 ID 出现不同状态或详情时移除冲突条目并返回部分结果，一致重复项仍只保留一次。532 项本地回归通过，K8s 和真机测试继续挂起。
- E-012 待办查询反馈 IN_PROGRESS。部分结果在 AI 卡摘要标识；无可展示条目时明确说明查询不完整。533 项本地回归通过，K8s 和真机继续挂起。
- E-005 群消息执行模式 IN_PROGRESS。固定规则续搜改为 Worker 原生模式，与限界循环共享隔离、预算和持久续步检查点。三路群消息评测去掉替代 Planner，走相同 Worker 入口。533 项本地回归与 Helm lint 通过，K8s 和真机验收继续挂起。
- E-005 续步撤权 IN_PROGRESS。续步预留前若委托失效，立即走授权失败路径，已打开的进度卡可更新为失败状态。失效时不创建第二步检查点，534 项本地回归通过。K8s 和真机验收继续挂起。
- E-005 AI 卡交付 IN_PROGRESS。最终卡片更新结果未知时保留 UNKNOWN，不重复发送文本，也不计入完整日历/待办卡片证据；未知日历卡片仅存空引用快照。明确失败仍可文本回退。534 项本地回归通过，K8s 和真机继续挂起。
- E-005 AI 卡片恢复 IN_PROGRESS。迁移 0041 增加最终卡片派发标记，发送前提交。接手 Worker 发现标记时保留 UNKNOWN，不重发卡片或文本。若进程在提交标记后、实际请求前退出，也保守视为未知。534 项本地回归通过，新增的 Worker 中断定向用例另行通过。K8s 和真机继续挂起。
- E-005 日历卡片恢复 IN_PROGRESS。派发标记与空日历引用在同一事务提交，成功后以已接受的结果更新。中断或交付未知时保留空引用，阻挡对更早日程的隐式回退。更新最小运行角色权限。534 项本地回归通过，新增中断用例与日历卡片用例定向通过。K8s 和真机继续挂起。
- E-005 卡片验收预检 IN_PROGRESS。迁移至 0041 后可按安装统计两小时内最终卡片交付未知的任务数，供真机核对，完整卡片仍按员工计数。535 项本地回归通过。K8s 和真机验收继续挂起。
- E-005 卡片发送异常 IN_PROGRESS。最终卡片发送抛出异常时记录脱敏异常类型，任务标记 UNKNOWN，禁止自动补发文本；明确拒绝仍走文本回退。535 项本地回归通过。K8s 和真机验收继续挂起。
- E-005/E-014 群消息三路评测 IN_PROGRESS。新增模型续步越权和上游 503 两类合成样本，共 18 次 Worker 执行。循环拒绝越权续查，两个补查模式遇到 503 均保留证据并提示部分结果。535 项本地回归通过。K8s 与真机继续挂起。[对照证据](evidence/E-005/comparison-cases.md#群消息越权与故障验证)
- E-005/C08 群消息证据提示 IN_PROGRESS。识别到单一决议引用，若按单步结束、续查被拒或续查无可用证据，保留首轮线索并提示结论和异议仍待核实。535 项本地回归通过。真机仍挂起。[评测证据](evidence/E-005/comparison-cases.md#群消息越权与故障验证)
- E-008/C09 文档委托绑定 IN_PROGRESS。自然语言搜索和 /find-doc 均绑定任务捕获的委托引用；引用不符时在身份解析前拒绝。536 项本地回归通过。正文读取、总结及真机验收仍待验证。[证据](evidence/E-008/retrieval.md)
- E-008/C08 群与消息委托绑定 IN_PROGRESS。群组查找、群历史和关键词搜索在 OAuth 刷新前核对原委托引用。错引用不触发出站请求，同一引用仍可刷新。536 项本地回归通过。K8s 和真机继续挂起。[证据](evidence/E-008/c08-message-search.md)
- E-005 通讯录、待办和会议准备委托绑定 IN_PROGRESS。Worker 将任务的个人授权引用传入 Gateway。合成用例确认错引用的通讯录和两条 E-004 待办通道不产生出站调用。536 项本地回归通过。K8s 和真机继续挂起。
- E-005/E-010 日历委托绑定 IN_PROGRESS。单步日历和条件待办的日历读取均在外部身份解析前核对任务绑定的委托引用。合成双员工并发校验各自引用，错误引用不出站。537 项本地回归通过。K8s 和真机继续挂起。[证据](evidence/E-005/live-acceptance.md)
- E-005/C08 群消息跨轮引用 IN_PROGRESS。首轮与续查返回同一消息 ID 时，一致条目去重，冲突条目从结果排除并提示待核实。D09 合成评测重复 9 次，537 项本地回归通过。真机仍挂起。[证据](evidence/E-005/comparison-cases.md#群消息越权与故障验证)
- E-005/C08 群消息分页冲突 IN_PROGRESS。Gateway 和加密检查点保留冲突键，防止续查分页过滤的冲突原文在合并时被首轮证据带回。D10 合成评测重复 9 次，537 项本地回归通过。K8s 和真机继续挂起。[证据](evidence/E-005/comparison-cases.md#群消息越权与故障验证)
- E-005/E-010 条件待办日历反馈 IN_PROGRESS。无法识别的空日历响应按不可用处理，固定流程与循环不会误触发待办查询。70 项日历相关测试及更新 F04 后的 10 项定向验证通过。K8s 和真机继续挂起。[证据](evidence/E-005/comparison-cases.md#日历与待办三路对照)
- E-010/C12 忙闲解析 IN_PROGRESS。同一参会人记录冲突或缺少忙闲列表时，会议确认提示未查到忙闲；一致重复记录仍按单人统计。35 项本地会议和日历定向测试通过。K8s 和真机继续挂起。
- E-011/C13 创建和改期回查 IN_PROGRESS。单条与批量共用日程详情回查，显式请求参会人列表上限，并在返回后核对授权与事件 ID。合成会议首轮缺少参会人时仍待验证，完整时才确认。78 项定向测试通过。K8s 和真机继续挂起。
- E-005/E-014 员工积压隔离 IN_PROGRESS。模型任务领取遇到员工配额争抢时，同一轮跳过该员工并继续扫描。PostgreSQL 用例验证 A 的领取未提交时可领取 B，且跨企业、安装和租约恢复保持隔离。541 项本地回归通过。K8s 和真机继续挂起。[证据](evidence/E-014/queue-load.md)
- E-005/E-009 群评审 Skill IN_PROGRESS。明确询问指定群的评审结论及异议、且群消息工具已准入时，才加载仓库随应用打包的 SKILL.md。Worker 三路对照核验仅提供群消息搜索工具，普通检索和禁用通道均不加载。38 项定向测试通过。总结生成与证据校验待实现，K8s 和真机继续挂起。
- E-009/C08 群评审摘要 IN_PROGRESS。对指定群中原文明示的评审结论和异议分组摘录，保留发送人、时间及回复内编号，并单列其他线索。各组最多四条，缺少证据时说明本次检索未找到。19 项合成定向测试通过。自由文本理解、真实引用准确率和钉钉真机仍待验证。[证据](evidence/E-005/comparison-cases.md)
- E-005/E-014 群消息执行日志 IN_PROGRESS。Worker 输出 JSON 日志，按 task_id 串联模型请求、检索步骤和最终证据数量。run_id 从本次租约派生，不记租约原值；可用 EUREKA_LOG_LEVEL 调整级别。26 项本地定向测试通过，覆盖三路日志关联和脱敏。Bot 入站、Outbox 及跨进程追踪待接入。K8s 与真机继续挂起。
- E-005/E-014 收件和投递追踪 IN_PROGRESS。Bot 与 Worker 共用 JSON 日志；在 Bot 落库、Outbox 投递、回执查询、投递超时归档和 AI 卡片终态处记录同一 task_id。11 项本地定向测试通过，覆盖合成故障与脱敏。K8s 日志采集和真机待验。
- E-009/E-012 群消息转个人待办 IN_PROGRESS。私聊可发送「把『试点群』里关于『压测』的消息加到我的待办」，实际语法使用中文直角引号。固定流程通过原委托在指定群查唯一完整命中，复用加密检查点、待办确认、账本和回查。17 项本地定向测试通过，覆盖多命中、部分结果、未准入、撤权、重复确认及独立回查。K8s 与真机继续挂起。
- E-012 Agent 待办草稿委托绑定 IN_PROGRESS。新增交接草稿将原授权引用与请求一同加密。待办 Worker 在解析钉钉身份之前以及准备确认时复核相同引用，旧格式草稿保留兼容。34 项本地定向测试通过，覆盖交接后重新授权及解析竞态。K8s 与真机继续挂起。
- E-009/E-012 群消息转待办入口 IN_PROGRESS。支持不带引号的明确群名与主题，以及「加入」等常见表达；缺少范围时私聊提示补充。迁移 0042 为此类提示增加专用私聊模板，使其无需日历试点。35 项本地定向测试通过，临时库已验证升级与回滚。K8s 和真机继续挂起。
- E-009 群话题总结 IN_PROGRESS。明确指定群和话题的总结请求，复用已准入群搜索与群评审 Skill；按原文明确标注的讨论结论、异议和后续事项分组引用。D11 三种模式各 3 次，每次 1 次模型请求及 1 次搜索。46 项本地定向测试通过；自由文本归纳与真实准确率继续待验。K8s 和真机仍挂起。[评测](evidence/E-005/comparison-cases.md)
- E-005 工具注册 IN_PROGRESS。集中管理初始轮准入、JSON Schema 变体和名称解析，固定流程、群消息循环与群消息转待办共用允许列表。拒绝未注册工具和别名，保留今日历兼容入口。122 项模块测试通过。K8s 与真机仍挂起。
- E-005 单步群消息恢复 IN_PROGRESS。单步与组合流程复用加密观察检查点。已保存结果在换 Worker 后沿原授权复用；只有派发标记时保守结束，不重查。30 项本地定向测试通过，验证模型及检索各只调用一次。K8s 和钉钉真机继续挂起。
- E-005 用户取消排队请求 IN_PROGRESS。原单聊发送 /cancel-request 或「撤回上一条请求」，Inbox 事务只撤回本人该会话上一条尚未领取的模型请求，同时清除密文和 Job。正在领取时不跳回更旧请求。迁移 0043 新增私聊命令与回执，临时库验证升级与空库回滚。19 项本地定向测试通过，K8s 与真机继续挂起。
- E-009/E-012 跨轮群消息转待办 IN_PROGRESS。迁移 0044 只保存五分钟加密引用。前一条办公请求须是同企业、安装、员工与单聊范围内的唯一完整群消息命中，且钉钉在追问收件前已受理回复。转换时重查同一群、日期和消息，复用私聊确认。32 项本地定向测试通过，覆盖卡片、文本、迟到、跨会话、替换消息及重新授权。K8s 和真机继续挂起。
- E-009/E-012 多条群消息转待办 IN_PROGRESS。同单聊可引用上一条完整搜索或摘要的显示编号，按原群、日期和消息 ID 复核；摘要分组和重查顺序变化不会误选。无明确编号的多结果及超出范围的编号均不发起重查。39 项本地定向测试通过，无新增迁移。K8s 与真机仍挂起。
- E-009/E-012 续查证据转待办 IN_PROGRESS。完整评审摘要按编号保存首轮和续查的检索来源，为选中消息复用实际命中的关键词，并复核相同群、日期和消息 ID。40 项本地定向测试通过，无新增迁移。K8s 与真机继续挂起。
- E-005/E-011 阶段回归 IN_PROGRESS。整批本地回归 565 项通过，涵盖跨轮群消息、撤回命令、加密引用迁移及既有日程写入。会议卡片终态只确认已回查的日程与参会人名单；邀请消息投递尚无独立证据。文案调整另有 2 项会议定向测试通过。K8s 与真机继续挂起。
- E-005/E-014 回复投递隔离 IN_PROGRESS。Outbox 超时归档跳过仍被其他 Worker 锁定的回复，继续领取本轮其他员工的待发回复。锁释放后仍按 UNKNOWN 归档，避免补发。18 项本地定向测试通过。K8s 与真机继续挂起。
- E-005/E-014 交接追踪 IN_PROGRESS。迁移 0045 让 Agent 生成的日程及待办子任务继承父任务的 trace_id。交接暂存和 Outbox 投递、回执、未知归档可按同一编号关联。42 项本地定向测试通过，数据库迁移尚未发布，K8s 和真机继续挂起。
- E-011/E-014 写入状态日志 IN_PROGRESS。待确认、确认、取消、派发预留、等待回查、已核验及结果未知可沿原请求 trace_id 串联。日志标明事务内暂存，提交结果以数据库账本为准。93 项本地定向测试通过。K8s 与真机继续挂起。
- E-005/E-014 群消息检索时间预算 IN_PROGRESS。每次关键词检索的 DWS 群解析、组织校验和消息分页共用 35 秒预算，耗尽后停止派发并保留可用的部分结果。流读取失败时不再尝试读取同一响应。OAuth 凭证处理沿用独立超时。74 项本地模块测试通过。K8s 与真机继续挂起。
- E-005/E-014 群消息检索租约预算 IN_PROGRESS。DWS 请求预算取 35 秒、当前 Worker 租约剩余时间和请求保留期三者的最小值。预算耗尽不发起 DWS 请求，连接和读取超时按剩余预算收紧。63 项本地定向测试通过。K8s 与真机继续挂起。
- E-008/C09 多员工文档检索 IN_PROGRESS。一个安装可为试点知识库配置多名员工，命令、Agent 工具、Worker 与 Outbox 共用名单。每名员工分别使用本人委托，投递前复核文档可见性。60 项本地定向测试通过，Helm 离线渲染验证 Bot 和 Worker 配置。真实隔离验收及 K8s 继续挂起。[证据](evidence/E-008/retrieval.md)
- E-005 排队请求控制 IN_PROGRESS。同一员工可在原单聊暂停、恢复或撤回上一条尚未被 Worker 领取的请求。暂停保留原到期时间，过期清理待领 Job。迁移 0046 已在临时 PostgreSQL 完成升降级，尚未发布。
- E-009/E-012 群消息转待办消歧 IN_PROGRESS。多条完整命中时返回编号，员工在同一私聊回复编号后，Worker 使用原委托复核群、日期及消息 ID，再进入既有确认流程。卡片与文本均支持。群消息、Inbox 和机器人回复模块合计 246 项本地测试通过，两项改动待提交，真机交由员工验收。
- E-009/C08 群讨论原话提取 IN_PROGRESS。Worker 可对未加标签的明确决定、反对和后续承诺分组，回复与跨轮引用使用同一编号顺序。44 项群消息模块测试通过，无新增模型调用或迁移；真实覆盖率待测，尚未部署。[合成证据](evidence/E-005/comparison-cases.md)
- E-009/C07 按日期总结群历史 IN_PROGRESS。「项目评审群今天聊了什么」按原委托读取指定群的历史，最多 14 天。原话附时间和发件人，分页不全时提示覆盖范围。48 项群消息模块测试通过，含非群成员拒绝、到期预算及换 Worker 后复用检查点。无新增迁移，尚未提交或部署。
- E-009/E-012 历史摘要转待办 IN_PROGRESS。同一私聊可发送「把摘要第 1 条转成待办」。只引用已受理且完整的摘要，按原个人委托复核消息当天、原群 ID 和消息 ID，再返回确认卡。48 项群消息模块测试通过，包含卡片引用、文本回退、同名替换群拒绝和待确认账本。无新增迁移，尚未提交或部署。
- E-008/C09 文档编号追问 IN_PROGRESS。「第一份」按最近一次已受理回复的顺序选中节点，返回标题和节点前再次复核同一员工委托及节点权限。迁移 0047 和发布时运行角色授权已接入。5 项追问定向用例及 588 项本地阶段全量回归通过。真实钉钉和正文读取仍待验证，尚未提交或部署。[合成证据](evidence/E-008/retrieval.md)
- E-008/C10 文档正文候选 IN_PROGRESS。「读取第一份正文」和「总结第一份」通过指定节点的本人委托读取在线文档，在 Worker 本地生成有界预览与原文要点，发送前再次查 ACL。125 项相关本地测试通过，Helm 已离线验证可选配置；真实委托和获准服务入口待验，尚未部署。[合成证据](evidence/E-008/retrieval.md#c10-在线文档正文候选)
- E-010/E-011 会议开始时间澄清 IN_PROGRESS。单场会议缺开始时间时提示补充，同员工原私聊可在五分钟内继续。用例覆盖原日期跨午夜、提示晚到、跨会话拒绝、时间歧义和模型给出不同时间。83 项日程与相关运行角色测试通过，迁移 0048 通过临时库升降级，尚未提交或部署。
- E-005/E-010 会议澄清续办 IN_PROGRESS。以补充时间的入站时刻判定有效期，处理未完成前保留可用上下文。合成 PostgreSQL 用例验证原窗口结束后换 Worker，模型累计调用一次、会议草稿交接一次，无写入；超时后才收到的答复被拒绝。24 项定向测试通过，无新增迁移，尚未部署。
- E-005 运行中请求撤回 IN_PROGRESS。原私聊可撤回尚未预留结果投递的模型请求，旧租约和短期模型状态随事务清理；原进度卡可按任务编号结束。合成用例覆盖领取竞态、最终投递边界、Worker 中断和会议草稿交接前撤回。605 项本地阶段全量回归通过，迁移 0049 已由临时库验证，尚未提交或部署。
- E-008/C09/C10 文档组合任务 IN_PROGRESS。「总结《标题》」先检索再读取正文，只有完整搜索且唯一同名时自动续读；其他情况返回候选和编号。两步使用原员工的委托及同一知识库的加密检查点。72 项文档和续步相关定向测试通过，模拟 Worker 接手后检索和正文读取均未重复。真实入口待核验，尚未部署。
- E-005 运行中请求暂停 IN_PROGRESS。模型决定和工具观察保存后可暂停，同一员工可在原私聊恢复。合成用例覆盖模型执行中暂停、工具执行中暂停、提前恢复和换 Worker 后复用，原到期时间保持。129 项相关本地测试通过，迁移 0050 通过临时库升降级，尚未提交或部署。
- E-005/E-010/E-011 日程执行和授权交接 IN_PROGRESS。日历读写调度迁出个人资料检查模块，工具结果输出结构化日志。改期与取消在查日历前核对原委托，Agent 和选择卡草稿绑定原员工授权，换授权后不生成确认卡，卡片子任务继承原 trace_id。85 项日程与会议测试通过，无新增迁移，尚未部署。
- E-005/E-010 日程查询检查点 IN_PROGRESS。今日和日期范围查询均保留短期加密结果，已保存结果在暂停恢复或租约接手后只读复用；只有派发标记时提示重试。合成测试覆盖全天与计时日程恢复、未知读取和暂停。113 项相关测试通过，无新增迁移，尚未部署。
- E-005/E-007 联系人与群聊查找检查点 IN_PROGRESS。C05、C06 复用任务的加密观察。换 Worker 后沿原委托复用候选，派发结果未知时提示重试，授权变更后不发送候选。联系人、群查找及模型检查点合计 54 项本地测试通过，含临时 PostgreSQL 的 6 项接手用例。无新增迁移，尚未提交或部署，真机交由员工验收。
- E-005/E-012 待办查询检查点 IN_PROGRESS。单步查询加密保存通道、筛选条件与结果，接手复用原结果。独立 Todo MCP 通道在卡片派发和私聊 Outbox 复核原授权，原授权撤销或过期后不发待办内容。相关模块 250 项通过，随后 5 项 MCP 定向用例验证过期校验。迁移 0051 通过临时 PostgreSQL 升降级，尚未提交或部署，真机交由员工验收。
- E-005/E-008 文档检索续办 IN_PROGRESS。自然语言搜索与指定标题总结共用加密搜索检查点。接手复用候选，发送前再次复核节点权限；已派发但结果未知时提示重试。开通正文能力时按最终可见编号提示「总结第一份」。本地 78 项定向测试通过，无新增迁移，尚未提交或部署。[合成证据](evidence/E-008/retrieval.md)
- E-005/E-009 群历史直读 IN_PROGRESS。「查看某群昨天的历史消息」走固定流程，返回原消息及发送时间。日期按入站时的北京时间计算，最多 14 天。直读与总结共用绑定群范围和日期的加密观察。换 Worker 后复用已完成的读取。91 项本地定向测试通过，无新增迁移，尚未提交或部署。
- E-005/E-009 群回复投递准入 IN_PROGRESS。群目录和群消息回复按密文绑定的实际类别独立校验准入。只有一项能力开放时，禁止投递来自另一项或未标记类别的旧成功回复。94 项相关测试、631 项本地阶段全量回归通过，迁移 0052 由临时 PostgreSQL 验证。尚未提交或部署，真机交由员工验收。
- E-005/E-009 群总结语义归类 IN_PROGRESS。指定群和日期的总结可对无标签原话追加一次受控归类，模型只返回原文编号和结论、异议或后续事项标签。输出继续引用原消息，错误编号或非法函数回退到原有摘录，Worker 接手复用结果。69 项本地定向测试通过，Helm 离线渲染通过。默认关闭，真实模型授权与质量待验，尚未提交或部署。
- E-005/E-009 群话题总结语义归类 IN_PROGRESS。限定已解析的单个群，复用日期总结的归类和引文呈现。模型选工具后，第二步优先用于原有补查，已补查时使用本地摘录。72 项本地定向测试通过，含补查互斥、范围缺失与换 Worker 复用。无新增迁移，功能仍默认关闭，尚未提交或部署。
- E-005/E-008/E-012 文档转个人待办 IN_PROGRESS。「把第一份文档加入我的待办」绑定同员工同私聊已受理的文档回复，按最终可见编号选取并复核节点权限。待办确认卡展示文档标题及来源，沿用既有确认和写入账本。72 项文档及待办测试通过，含节点权限移除、跨会话、待办未准入及卡片待确认。无新增迁移，尚未提交或部署。
- E-005/E-010/E-012 写入状态查询 IN_PROGRESS。员工在原私聊问「刚才的待办执行状态」或「会议确认进度」时，按最近 24 小时内本私聊的写入账本回复，只读取状态不触发确认或派发。覆盖等待确认、已确认、已核验和未知结果，并校验本人委托和会话归属。5 项定向测试通过，迁移 0053 由临时 PostgreSQL 升降级验证，尚未提交或部署。
- E-005/E-010 会议分轮补问 IN_PROGRESS。会议缺开始时间时，同一私聊可分次回复日期、几点和时长，补问提示仅缺的字段。各轮继承原请求的五分钟时限，换 Worker 可续办。时间齐全后生成绑定原时间的确认草稿。会议与检查点 38 项通过，完成状态格式收尾后 13 项相关用例通过。无新增迁移，尚未提交或部署。

### 2026-12-11 E-011/C13 日程详情回查参数修复

- 真机复测「把15点的改期验收测试会推迟半小时」时，日程列表读取成功，但单事件详情回查返回 `HTTP 400 / invalidParameter`，开发者提示为 `Max attendees must within range [0,500]`。根因是适配器错误复用了创建日程的业务上限 `MAX_EVENT_ATTENDEES=5000` 作为详情 GET 的 `maxAttendees`，而非授权、会议取消或模型路由问题。
- 详情读取改用独立的 `CALENDAR_DETAIL_ATTENDEE_LIMIT=500`；返回恰好 500 位参会人时按可能截断处理，不生成多人会议变更摘要。新增契约回归，并把两组 PostgreSQL 测试中的错误参数断言改为 500。无数据库迁移。
- 本地回归：日程定向 `14 passed`，两组 PostgreSQL 集成 `240 passed`，全量 `650 passed in 36.30s`；Helm lint 通过。提交 `1204bc1` 构建 `20261211-1204`，发布至 `kubernetes-admin@kubernetes / eureka-dev` Helm revision 28，仓库 digest `sha256:7568f76168f95a137e19fe6e69e0114082ba2d03050d60770025ece2cae7cb33`，API 1/1、Bot 1/1、Worker 2/2，两个 Service smoke 通过。
- 发布后以同一员工现有委托运行不写入探针：日程列表 `ok`，目标唯一命中，详情可用，并成功构造成北京时间 `15:30–16:00` 的更新草稿。该测试会当前只有本人 1 位参会人，尚未覆盖多人会议受邀人侧；真机确认卡、单次派发、重复点击及结果回复仍待客户端复测。

- IM-01 DONE：Eureka 单聊办公请求首次入库后异步贴「收到」，重投跳过，进度与业务结果复用同一张卡片。2026-12-13 13:05 桌面端 Eureka 单聊实测「我今天有什么日程？」原气泡出现「收到 | Eureka」，卡片首行显示今天主日历无日程，耗时 3.2s。首次发送未见入库，重发成功。Worker 记录 no_match、卡片 ACCEPTED。未单独截获瞬时进度。代码 2ebef5e，make release APPLY=1 全量 698 项、lint、smoke 通过，另补回执去重及准入定向测试 1 项通过。eureka-dev revision 30，前一版本 29。

### 2026-12-15 · E-005 / E-008 / E-009 · 私聊短期记忆 IN_PROGRESS

- 本地实现同会话顺序领取、同员工配额、并发投递防插队、加密读取快照和按需文档引用。首批覆盖日程、待办、群消息读取主题与个人文档。详见 [短期记忆验证记录](evidence/E-005/session-turns.md) 与 ADR。
- 迁移 0056 依赖 0055，发布前须升级并刷新运行角色授权。回滚先恢复上一版应用，保留短期表至过期清理。未进行远端部署与钉钉真人验收。

### 2026-12-15 · E-008 / E-005 · 移除 OpenAPI documentPilot 并接入 DWS Doc MCP 到 R3 组合 Loop IN_PROGRESS

- 移除 OpenAPI `documentPilot` 模块、`/find-doc` 命令、`SERVER_DOCUMENT` 通道及 Helm `documentPilot` 配置，并将 R3 组合读取（`group_document_read.py` 群消息→文档/冲突对比、`document_directory_read.py` 文档→通讯录核验）统一切换至 DWS Doc MCP（`search_my_docs` + `read_my_doc`），新增迁移 `0055_composed_reply_kinds` 在投递时按组合类别校验权限。
- 本地验证：R3 PostgreSQL 定向 `31 passed`、`helm lint deploy/helm/eureka` 0 失败、全量 pytest `803 passed` + 并发编辑后的取消用例复测 `4 passed`（全部通过）；暂未提交 Git（工作区含同分支并行会话的 `session_turns` 改动）与未做远端部署/真机验收（本机 Docker Desktop 未启动）。

### 2026-12-15 · E-008 / E-005 · 单聊与群聊公共能力整合（P0 + P1） IN_PROGRESS

- **P0（统一请求上下文与回复策略）**：新增 `src/eureka/tasks/request_context.py` 与 `src/eureka/tasks/reply_policy.py`，在 `model_query.py`（单聊）与 `group_interaction.py`（群聊）接入服务端可信 `RequestContext`；将群聊公开白名单与硬敏感 PII 外泄拦截统一收口至 `reply_policy.evaluate_reply_audience`，同时保留单/群各自独立的入口适配、授权边界与私聊交接确认绑定。
- **P1（统一群消息服务）**：新增 `src/eureka/tools/group_message_service.py`（`GroupMessageService`），合并 `gateway_messages.py` 与 `gateway_group_interaction.py` 重复的 C06 群名解析、C07 历史读取、多关键词/实体/兜底检索、触发消息过滤及摘要渲染（`summarize_evidence`）；单聊、群聊相关模块净删约 193 行重复代码，且群聊复用可信 `group_id` 跳过 C06 查群。
- **本地定向测试**：新增 `tests/test_shared_chat_capabilities.py`，运行定向 pytest（`test_shared_chat_capabilities.py`、`test_group_interaction.py`、`test_group_interaction_postgres.py`、`test_dws_messages.py`、`test_dws_messages_postgres.py`）实测 `189 passed`（临时 PostgreSQL 迁移与回归全部通过）。无数据库迁移，暂未提交或部署至 `alpha-eureka-v2`，下一步推进 P2（统一只读 Agent Loop 与渐进式工具披露）。

### 2026-12-15 · E-005 / E-008 · 统一只读 Agent Loop、动态工具披露与去正则（P2 + P3） IN_PROGRESS

- **P2（动态工具披露 + 统一只读 Loop）**：新增 `src/eureka/agent/tool_availability.py` 与 `src/eureka/tasks/agent_execution.py`（`execute_group_read_loop`），在 `group_tools.py` 新增服务端绑定 `group_id` 的渐进式续步工具 `BOUND_GROUP_MESSAGES`（支持 `summarize: bool`）、`BOUND_GROUP_DETAIL`、`BOUND_MESSAGE_SEARCH`。私聊发送「总结下测试群这周的内容」等任意自然语言表达时，Step 1 仅暴露 `search_visible_groups`，唯一命中群后 Step 2 动态披露绑定该群的读取/总结工具并跳过重复 C06 查群；用户仅找群时 Step 2 返回 `FINISH` 直接回复群结果。群聊因已绑定 `source_group_id` 直接披露本群工具并按引用动态开放 `summarize_quote`。
- **P3（统一决策 + 移除重复意图正则）**：新增 `ModelDecision`（`CALL_TOOL` / `FINISH` / `CLARIFY` / `HANDOFF_PRIVATE` / `PROPOSE_WRITE`）与 `ChatPlanner.decide(...)` 统一私聊与群聊自然语言决策；移除 `model_query.py` 与 `planner.py` 中的 `group_history_request`、`direct_lookup_kind`、`is_group_lookup_request`、`is_todo_status_change_request`、`is_meeting_creation_request` 正则拦截及 `scoped_summary` 工具缩窄锁。
- **本地定向测试**：新增 `tests/test_p2_p3_agent_loop.py`，并更新旧正则断言用例覆盖真实 PostgreSQL 两步渐进式披露、崩溃恢复、非成员隔离与三步语义归类检查点；7 个定向测试文件合计 `221 passed`（单元测试 `112 passed` + 群聊/消息 PostgreSQL 集成测试 `109 passed`）。无数据库迁移，暂未提交或部署至 `alpha-eureka-v2`。

### 2026-12-15 · E-012 / C15 · 多人待办回查与成功回执展示修复 IN_PROGRESS

- 真机验证发现两个问题：① 钉钉 `personalTasks` 创建多人待办时详情回查会返回镜像 `participantIds == executorIds`，原有回查仅允许 `[]` / `[self]` 导致误报 `todo_unknown_v1`；② 多人/指派待办确认卡标题仍写「请确认创建个人待办」，且回查通过后未在卡片中显式标出已成功为哪些人创建待办。
- 修复 `src/eureka/integrations/dingtalk/todo.py`、`src/eureka/tasks/todo_confirmation.py`、`src/eureka/tasks/delivery_handlers.py`，补充多人回查与成功卡片定向回归测试；定向 pytest（`test_dingtalk_todo.py` + `test_group_interaction_postgres.py -k "todo or readback"`）实测 **`40 passed`**。无数据库迁移，待部署至 `alpha-eureka-v2` 真机复测。

### 2026-12-15 · E-008 / E-009 · 群消息总结保留回复话题与主体对象 IN_PROGRESS

- 探测真实 DWS `list_conversation_message_v2` 返回结构，确认回复消息携带 `quotedMessage`（同群 `openConversationId` + `sender` + `content`）及 `atOpenDingTalkIds`。
- 修复 `src/eureka/integrations/dingtalk/dws_messages.py` 提取经同群校验的 `quotedMessage` 前缀（跨群或缺失会话 ID 一律丢弃，防止越权泄漏）与 `atOpenDingTalkIds` 机器人自滤，并强化 `src/eureka/agent/group_summary.py` 提示词要求摘要保留话题上下文及「由谁做什么、发给谁」明确主体；定向 pytest（`test_shared_chat_capabilities.py`、`test_group_interaction.py`、`test_dws_messages.py`）实测 **`82 passed`**。无数据库迁移，待与多人待办修复一并部署至 `alpha-eureka-v2` 复测。

### 2026-12-15 E-010/E-011 · C13 群引用会议分轮补全

- IN_PROGRESS。本地已实现，真实模型和钉钉验收待做。提交可按 git log -1 --grep="E-010 群引用会议分轮补全" 定位。
- agent/planner.py、tasks/draft_update.py、meeting_draft.py、meeting_clarification.py、model_query.py 和对应测试。新增可复用的草案更新协议，仅接入群引用会议。原有私聊时间补充和待办入口保留。见同日 ADR 和能力矩阵。
- 本地 .venv/Scripts/python.exe -m pytest tests/test_group_interaction_postgres.py tests/test_meeting_invite_postgres.py tests/test_meeting_draft.py tests/test_group_interaction.py tests/test_meeting_invite.py tests/test_p2_p3_agent_loop.py -q 使用独立临时目录，115 通过。合成模型及平台、真实本地 PostgreSQL。引用主题后修改标题、补日期时间和时长、指定原群所有人，最后仅一张私聊确认卡，账本 WAITING。无效参数可从空草案继续或取消。覆盖原群成员校验失败、委托变化、过期与回执门槛。
- 扩展回归 pytest tests --ignore-glob="*postgres*" --ignore=tests/test_helm_image_placement.py --ignore=tests/test_merge_migrations.py 为 499 通过、4 跳过、1 失败。test_todo_write_lifecycle.py:435 提示词长度 1235 超出 1100 限制，git archive 7482138 独立复现。未更改此断言。
- 风险为模型误判新任务或时间语义。五分钟从首轮私聊草案收件起算，仅接续相邻已受理提示。尚未构建、部署或执行真实写入。无迁移。回滚前先停止接收新草案，等待已有草案过期并清理待处理回复，再恢复前版 Worker。

### 2026-12-15 E-005/E-010/E-011 · C13 通用 ask_user_question 恢复会议任务

- IN_PROGRESS。本地候选替代 06fe3c4 的草案更新工具和私聊时间正则分支。Git 定位命令为 git log -1 --grep="E-010 通用 ask_user_question"。变更涉及 tools/ask_user_question.py、registry、proposals、calendar_tools，agent 的 planner、runtime、tool_availability，tasks 的 pending_question、model_query、agent_model_steps、agent_outcomes、group_interaction、quoted_write，对应测试和同日 ADR、C13。
- 模型动态提供已知参数、问题和选项。普通私聊、引用消息及信息不全的全群会议可私聊接续。服务端绑定允许恢复的业务工具，校验结构和真实候选引用，原群与凭证不由模型指定。候选引用模式合成测试已覆盖，待办、选群和联系人消歧未启用。新请求独立重新规划。未增加依赖或表结构。
- 本地 .venv/Scripts/python.exe -m pytest tests/test_meeting_invite_postgres.py tests/test_group_interaction_postgres.py tests/test_group_details_postgres.py tests/test_ask_user_question.py tests/test_group_interaction.py tests/test_meeting_invite.py tests/test_p2_p3_agent_loop.py tests/test_todo_write_lifecycle.py -q 使用独立临时目录，143 通过。真实本地 PostgreSQL，模拟模型与钉钉。覆盖动态多题、选项和自由回答、修改、取消、新请求、跨会话拒绝、受理时序、过期、换授权、重启重放、成员核验和单张私聊确认卡。未确认时账本保持 WAITING。
- 扩展回归 pytest tests --ignore-glob="*postgres*" --ignore=tests/test_helm_image_placement.py --ignore=tests/test_merge_migrations.py -rs 为 504 通过、4 个可选 runtime-poc 用例跳过，与前组有重叠。精简公共工具说明后原提示词长度断言通过。git diff --check 通过。
- 尚未构建、推送、部署或真实写入。真实模型的字段保留、相对时间解释、选项措辞及客户端投递待验证。发布与回滚均应待现有五分钟追问到期并处理完在途任务后统一切换 Worker 镜像，避免跨版本恢复旧状态。

### 2026-12-15 · E-005 / E-008 · 升级为统一工具执行循环（Unified Agent Loop） IN_PROGRESS

- **统一执行循环**：在 `src/eureka/agent/runtime.py` 新增 `run_agent_loop` + `LoopOutcome`（步数上限 `MAX_UNIFIED_LOOP_STEPS = 4`），支持任意只读工具自由多步组合并在命中 `PROPOSE_WRITE`、`CLARIFY`（`ask_user_question`）、`HANDOFF_PRIVATE`、`FINISH` 或重复/越权状态时干净退出；写入继续 100% 走确认卡与写入账本，绝不自动执行。
- **全局工具注册与渐进式披露**：在 `src/eureka/agent/tool_availability.py` 新增 `disclose_loop_followup_tools`，在 `src/eureka/tasks/agent_execution.py` 实现 `execute_unified_agent_loop`，将 `list_unread_chats`、`list_my_mentions`、`search_visible_groups`、`read_group_messages`、`read_group_detail`、`search_group_messages`、`search_my_docs`、`read_my_doc_content`、`calendar_range`、`todo_list`、`contact_search` 统一注册并共享服务端已核验实体表（`verified_groups` / `verified_docs`，原始 ID 不暴露给模型），在 `model_query.py` 统一接入。
- **本地定向测试**：新增 `tests/test_unified_agent_loop_postgres.py` 并扩展 `tests/test_p2_p3_agent_loop.py`；随后进一步将私聊与群聊（`execute_group_agent_loop`）全部默认迁入统一 `run_agent_loop`、放开 `LoopMemory.bind` 偏好选项并补齐文档 `D1..Dn` 收敛与群聊追问直推私聊、修复 `handle_group_detail`（`detail.info`）与 `handle_message_search` 回归、并清除全部残留专用意图路由与旧工作流模块（`document_directory_read.py` / `group_document_read.py` / `extract_group_search_slots` / `group_history_request` / `direct_lookup_kind` / `is_todo_status_change_request` 等）。定向验证：`test_agent_policy.py`、`test_agent_message_search.py`、`test_conditional_todo.py`、`test_ask_user_question.py`、`test_group_interaction.py`、`test_p2_p3_agent_loop.py`、`test_shared_chat_capabilities.py`、`test_dws_docs.py`、`test_dws_groups.py`、`test_dws_messages.py`、`test_unified_agent_loop_postgres.py` 共 **`158 passed`**；`test_group_details_postgres.py` + `test_group_interaction_postgres.py`（含新增群多步 Loop 与群追问直推私聊用例）共 **`38 passed`**。无数据库迁移，准备提交并部署至 `alpha-eureka-v2` 开展真机复测。

### 2026-12-16 · E-005 / E-008 / E-010 · 追问与同名消歧 IN_PROGRESS

- 更新 Agent Loop、追问校验、文档引用、消息回复和会议及待办网关。失败后仅由模型重试生成问题，保留原任务、已选候选和剩余读取次数。设计记录见 ADR 同日条目。
- 本地 `pytest tests/test_unified_agent_loop_postgres.py tests/test_ask_user_question.py tests/test_p2_p3_agent_loop.py tests/test_meeting_invite.py -k "candidate or contact or loop_memory or retries_dynamic or agent_resume or verified_option or never_expand or test_unified_loop_unread or correct_name or group_meeting_resolves_extras"` 通过 22 项。使用本地 PostgreSQL、模拟模型及钉钉接口。覆盖更正姓名、二次追问校验失败后恢复、消息时间范围、会议参会人、待办执行人、候选顺序变化及失效拒绝。无外部写入。
- 尚未部署或真机验收。消息仍按姓名过滤。无需迁移，回滚可恢复前一镜像并等待旧追问到期。提交见当前分支 Git 记录。

### 2026-12-16 · E-005 / C01 / C03 私聊模型中断恢复与进度 IN_PROGRESS

- 本地修改 planner、agent_execution、model_query、pending_question、ai_card_stream、ask_user_question 和 domain_tools。中断不再生成空追问，阶段卡和中断提示区分工具加载、规划与写入。提交见本节所在 Git 提交。
- 本地运行 `pytest tests/test_unified_agent_loop_postgres.py tests/test_p2_p3_agent_loop.py tests/test_ai_card_stream.py -k "interrupted or retries_dynamic_question or reporter or correct_name or deferred_tools_end" --maxfail=2`，9 通过，17 未选。PostgreSQL 实测，模型、钉钉及卡片使用模拟响应。覆盖超时不追加修正、断连续跑、保留答案、跨员工隔离、取消和卡片收尾。
- 未部署，待验证测试 Worker 与钉钉客户端实际延迟、恢复和写入确认。单次模型调用仍可能超时。无迁移，回滚可恢复上一镜像，旧版本忽略新格式中断记录。

### 2026-12-16 · E-005 / E-008 / E-011 由已展示消息给来源群创建共享待办 IN_PROGRESS

- 修改 conversation、agent_execution、group_tools、context_tools、model_query、model_read_outcomes、group_messages_reply、ask_user_question。区分本轮群候选和历史引用，纠正群名字段里的有效历史引用，拒绝失效、冲突和跨范围引用。完整多条命中给出编号引用提示。追问拒绝重复片段和空列表指引。
- 既有消息待办工具支持明确选择来源群全员。回查原群、原消息后通过现有 Tool Gateway 核验完整成员和身份，生成一张私聊确认卡。成员核验失败不创建个人草稿。Git 记录见本节所在提交。
- 本地运行 `pytest tests/test_dws_messages_postgres.py tests/test_ask_user_question.py tests/test_session_memory.py tests/test_p2_p3_agent_loop.py -k "previous_message_to_todo and (group_all or group_denied or different_message or reauthorized or text) or reject_repeated or message_todo_tool or reference_scope_is_narrowed or retries_dynamic_question" --maxfail=2`，11 通过。PostgreSQL 实测，模型和钉钉使用合成响应，核实私聊确认卡入队。未调用真实写入。
- 无数据库迁移，未部署。测试环境仍需核验模型选参和客户端确认卡。回滚可恢复旧版镜像，旧版无法解析新增的执行范围字段。

### 2026-12-17 · E-005 / C01 私聊 Goal Controller IN_PROGRESS

- 本地实现见同日 ADR 和本节所在 Git 提交。新增 tasks/goal_controller.py、0059_agent_goals 迁移，更新 vault、grant_runtime、e005-preflight、model_query、pending_question、agent_outcomes、batch_selection、request_cancellation。支持原始目标加密持久化、跨轮认领、暂停恢复、取消、交接子任务及过期清理。进度卡收尾前重新校验租约，避免撤回后显示普通结束。
- 本地使用独立临时目录运行 pytest tests/test_unified_agent_loop_postgres.py，11 通过。运行 pytest tests/test_dws_messages_postgres.py tests/test_inbox_postgres.py -k "cancellation_closes_progress or running_request_pauses or batch_selection_form_card_end_to_end or cancel_latest_agent_request or paused_request_stays"，13 通过，253 未选。测试对齐统一循环的首轮与观察后两次决策，区分进度和终态卡。真实临时 PostgreSQL 升降级，模型及钉钉均模拟。覆盖多目标切换、跨员工密文隔离、重启恢复、原期限、查询待判定、提议关联及受限角色批量流程。
- 未部署，未调用真实钉钉。上线前迁移、重跑 grant_runtime、检查测试 Worker 和私聊，回滚前按 ADR 排空新格式追问。目标期限内仍需接入完成判断、确认后回查和多事项续跑。尚不能阻止模型提前结束本轮。

### 2026-12-17 · E-005 / C01 私聊目标完成判断 IN_PROGRESS

- 本地实现及决策见同日 ADR、本节所在 Git 提交。修改 agent/planner、runtime、tasks/agent_execution、agent_model_steps、goal_controller、model_query、grant_runtime、e005-preflight，新增迁移 0060。工具中间成功、空停止、无效证据、重复调用和预算耗尽均不能直接标记完成。
- 使用本地虚拟环境和独立临时目录运行 pytest tests/test_unified_agent_loop_postgres.py tests/test_dws_messages_postgres.py tests/test_p2_p3_agent_loop.py tests/test_inbox_postgres.py tests/test_dws_docs_postgres.py tests/test_session_memory.py -k "batch_selection_form_card_end_to_end or folder_scoped_search_through_agent_loop or cross_worker_doc_reference or calendar_then_document or (previous_message_to_todo and (todo_choice or text or group_all or group_denied or different_message or reauthorized)) or unified_agent_loop_postgres or running_request_pauses or test_p2_p3_agent_loop"，44 通过，278 未选。另运行 pytest tests/test_p2_p3_agent_loop.py -k goal_review，新增校验测试 1 通过。测试用临时 PostgreSQL 升降级，模型、钉钉均模拟。
- 日程后漏查待办得到纠正，两项均有证据后完成。连续无效结束可中断恢复，读消息后继续提议待办，多条待选保持等待。未进行真实写入，未部署，仍需按 ADR 迁移并验证测试 Worker、真实模型的拆分和长请求输出、钉钉客户端。写入后回查与剩余目标自动续跑单独验收。

### 2026-12-17 · E-005 / E-011 / C01 / C13 / C15 多事项执行和确认后续跑 IN_PROGRESS

- 本地变更见同日 ADR 及本节所在 Git 提交。新增 0061_goal_continuation、tasks/goal_continuation，更新 goal_controller、model_query、agent_execution、agent_outcomes、agent/loop_memory、planner、vault、grant_runtime、e005-preflight、test_unified_agent_loop_postgres 和能力矩阵。现有 Worker 轮询复用原任务队列，单项写入经账本核实后按同一目标继续决策。
- 在独立临时目录使用本地虚拟环境执行 pytest tests/test_unified_agent_loop_postgres.py tests/test_p2_p3_agent_loop.py tests/test_inbox_postgres.py -k "unified_agent_loop_postgres or test_p2_p3_agent_loop or batch_selection_form_card_end_to_end or todo_private_confirmation_is_scoped"。42 通过，182 未选。临时 PostgreSQL 真实升降级，模拟模型、钉钉和私聊确认。包含 12 个新场景，验证双确认双回查、按需加载工具、同类待办、写后读、追问、中断恢复、重复提议、回查重试、授权重建隔离、取消、过期和未知结果。续跑换用独立连接，重复调度无新增任务，内部入队不刷新个人空闲期限。
- 未构建镜像、未部署、未真实写入。测试环境需验证 0061、运行账号授权、模型按原目标选择后续工具和钉钉回执次序。旧提议不补跑，批量表单独立流程不触发本次续跑。模型误判、参数变体及长请求上限仍需实测。部署与回滚见 ADR。


### 2026-12-17 · E-005 查询中断恢复去重（IN_PROGRESS）

- 修改 agent/loop_memory、planner、tools/domain_tools、proposals、tasks/agent_execution、agent_calendar、agent_todo、model_query、goal_continuation 及对应测试，提交见本节所在 Git 记录。目标编号校验取代原文拼接。中断提示带已取得的结果，恢复时只补缺项。设计、上限、升级与回滚见同日 ADR。关联 C01、C11、C14。
- 本地虚拟环境执行 pytest，临时 PostgreSQL，模拟模型和钉钉。统一循环、P2/P3、按需加载及 DWS 和会话相关选例 67 通过。补充筛选变更并调整缓存后，在前三个文件以 -k "resume_calendar_and_undone or verified_write_continues or goal_review or correct_name_retry" 复测 28 通过。独立导出暂存版本运行 pytest tests/test_unified_agent_loop_postgres.py tests/test_p2_p3_agent_loop.py tests/test_deferred_tools.py -k "resume_calendar_and_undone or goal_review or deferred_tools" 共 20 通过。各轮有重叠。
- test_resume_calendar_and_undone_todos_once 使用原句与合成数据，跨连接验证正常、日程后中断、两项后超时、完成核对失败、改变筛选、重复选日程及撤权重授。相同日程与未完成待办均只查一次，全部待办不能替代未完成筛选。未构建、部署或发起真实请求，待测试环境复验。


### 2026-12-17 · E-005 / E-011 参数纠错与确认后自动查询（IN_PROGRESS）

- 本节所在提交修改 agent/planner、tool_feedback、tool_availability、conversation、tools/registry、todo_tools、tasks/agent_execution、model_query、batch_selection 及对应测试和文档。三个待办入口分别校验，已准入工具的参数错误以受控报告返回模型。另修复批量子任务外键顺序，核对仅查通讯录时的候选选择恢复。原因、部署及回滚见同日 ADR，关联 C01、C11、C15。
- 对照测试 Worker 开关启用按需加载、表单、日程和待办试点、DWS 通讯录、群搜索、群消息及文档能力。test_verified_write_continues_original_goal 使用用户原句、临时 PostgreSQL 和模拟网络，实际执行请求序列化、确认、回查和跨连接续跑。live_shape、repair、resume_repair 验证明天 17:00 截止、拒绝跨会话及重复确认、只创建一次、回查后自动查询次日日程一次并交付。真实模型、客户端卡片和钉钉接口未联调，未部署。
- 本地虚拟环境 pytest -q 运行 test_deferred_tools、test_todo_write_lifecycle、test_p2_p3_agent_loop、test_ask_user_question、test_dingtalk_calendar、test_dingtalk_todo，126 通过。此前 test_unified_agent_loop_postgres 和 test_todo_write_postgres 合计 40 通过。最后在这两个文件与 test_group_interaction_postgres 使用 -k "live_shape or repair or correct_name_retry or assigned_todo_confirms or bound_group_quote_drafts or todo_batch_create or deferred_tools_end_to_end or unread_to_group_summary"，22 通过，49 未选，1 条 Starlette 依赖弃用警告。各轮有重叠。

### 2026-12-17 · E-005 工具调用前校验与纠错（IN_PROGRESS，测试集群已部署）

- 代码 a0b67c8，涉及 agent/goal_policy、planner、tool_availability、tool_feedback、tasks/goal_controller、agent_execution、model_query、tools/domain_tools、proposals 和对应测试。首次按需加载生成计划，逐项核查动作、对象、数量、范围，工具选错时原检查点最多两次纠错。已有参数修复 9f061b7 一并发布。部署补充及模板测试见本节所在提交。关联 C01、C11、C13、C15。
- 本机虚拟环境 pytest 定向执行 test_unified_agent_loop_postgres、test_deferred_tools、test_ask_user_question、test_dws_messages_postgres 的按需加载、参数和语义纠错、恢复、确认后续跑、完成判断与历史消息选例，52 通过，118 未选。区分前置查询证据后再执行前两个文件 -k "test_deferred_tools or semantic or different_filter or deferred_tools_end_to_end or live_shape or resume_repair or repeated"，20 通过，33 未选。test_helm_image_placement.py -k api_cold_start，1 通过。未跑全量，各轮有重叠。临时 PostgreSQL，模型与钉钉返回值为模拟。
- kubernetes-admin@kubernetes 的 alpha-eureka-dev 发布前确认未过期目标数为 0。Docker Hub 读取基础镜像返回 EOF，改用本机与版本 66 摘要一致的 alpha-258d3c8 运行层，依赖、迁移及启动配置无变化。git archive a0b67c8 提取源码，docker buildx build 后对照 Git 校验全部 126 个 Python 文件（统一换行）。docker push alpha-a0b67c8，摘要 sha256:561ab0173a9dcd1f75e41ed2d3fb6c4ee7adf3bf6477e195fd1fc6bc887b4c55。
- helm upgrade alpha-eureka-v2 deploy/helm/eureka --reuse-values --atomic --wait --wait-for-jobs，版本 67 更新三组件镜像，版本 68 加 API 启动探针。两次均先做服务端预演。部署后 API、Bot、Worker 均 1/1，目标摘要一致，版本 68 新 API 启动期间有 5 次预期的启动探针连接失败，随后三个当前 Pod 均无重启。kubectl get --raw 校验 /health/live 和 /health/ready 均通过。Worker 独立进程以合成决策验证个人待办被拒、反馈 wrong_audience、改选指派草稿成功，没有执行真实写入。
- 待真实钉钉和模型验收。原始意图抽取错误仍有风险，详见同日 ADR。必要时排空新协议任务后在同一测试命名空间 helm rollback alpha-eureka-v2 66 --wait 并复查 API 冷启动。

### 2026-12-18 · E-005 私聊 Agent Runtime 按步骤装配 · IN_PROGRESS

- 本地代码 cf23f82。agent/turn.py、planner.py、skills.py 统一首轮和后续步骤装配，tools/registry.py、domain_tools.py 定义契约元数据及可选规划，tasks/read_registry.py、agent_execution.py、model_query.py 处理分派和证据，group_messages_reply.py 复用上游卡片摘要。设计依据与回滚见同日 ADR。没有新增平台能力、数据库迁移或依赖，能力矩阵状态不变。
- 本机执行 `.venv/Scripts/python.exe -m pytest -q tests/test_deferred_tools.py tests/test_agent_runtime.py tests/test_ask_user_question.py tests/test_p2_p3_agent_loop.py tests/test_agent_message_search.py tests/test_e005_runtime.py tests/test_unified_agent_loop_postgres.py -rs --tb=short --basetemp=.dev/turn-postgres-6`，132 通过，4 项 LangGraph 对照因未安装可选 runtime-poc 依赖跳过。测试目录已清理。临时 PostgreSQL 使用真实迁移，模型和钉钉接口使用合成响应。
- 新旧模式对照中，未读群到待办确认的模拟模型调用从 5 次降至 4 次，确认前写操作记录为零。写进度查询从 2 次降至 1 次。新增检查包括首轮无关写工具隐藏、受限群变体、目标间证据隔离、缺失截止时间、日程与待办中断恢复、错误筛选、撤权及写后续步。首轮定义体积增加，真实收益待测。
- 未构建镜像、部署或发起真实请求。待授权测试环境验证真实模型规划、单聊显示、请求成本与跨版本恢复。切换前排空在途目标和旧检查点，回退可恢复原 Worker 或显式设置 EUREKA_DEFERRED_TOOLS_ENABLED=1。不得以新任务重放未知写入。

### 2026-12-18 · E-005 / C11 / C14 多目标与自动修复 · IN_PROGRESS

- alpha 72 脱敏日志。14:17 任务 2c2c0c99 直接选择日程，随后结束，缺少待办调用。14:18 c02d35b6 和 14:19 2789fffe 在重复日程调用后以 repeated_action 停止。未推断第二张截图对应的原始请求。
- d3a2ad4 修改 agent/planner、turn、skills、tool_feedback、tasks/agent_execution 和两组测试。python -m pytest -q tests/test_deferred_tools.py tests/test_ask_user_question.py tests/test_p2_p3_agent_loop.py tests/test_agent_runtime.py tests/test_unified_agent_loop_postgres.py 配合独立 basetemp，130 通过。包括重复调用再提前结束，第二次修复补查待办，两次业务读取各执行一次。保留版本 72 休眠中的无计划读取恢复能力。发布时无运行任务，未清除中断目标。
- alpha 73 真实模型规划出现只读目标误填创建字段及单侧日期，三次均未通过校验。1fb9b93 修改 agent/skills、agent/tool_feedback、tools/domain_tools 和 test_deferred_tools，补充字段位置与修复提示。上述前四文件复测 83 通过，PostgreSQL 用 -k "repair_second or legacy_resume or cross_domain_and_write_progress or (resume_calendar_and_undone and normal)" 复测 6 通过。
- docker buildx build 使用 72 基线加 Git 归档 src，离线导入检查、推送、helm upgrade --reuse-values --atomic --wait --wait-for-jobs。kubernetes-admin@kubernetes / alpha-eureka-dev / alpha-eureka-v2 版本 74，镜像 sha256:ca5af08bda93e1e4482708610ed476686b01c648c8393fd2ec03bf37c4bdd3e0。三组件 Ready，live、ready 均 200。Worker 内真实模型配合合成证据，plan_task 声明 calendar_today、todos_undone，依次选择 workplace.calendar.list_events 和 workplace.todo.list_tasks，完成核对通过。未调用真实办公接口，待用户单聊复测。未改能力矩阵验收状态。必要时排空任务再回退 72，注意旧版本存在本次遗漏风险。

### 2026-12-18 · E-005 / C11 / C14 可选规划及按需发现 · IN_PROGRESS

- d5d9865。agent/turn、skills、goal_policy、planner、tool_feedback，tools/proposals、registry、domain_tools，tasks/agent_execution、model_query、read_registry 及两处测试。移除多领域强制计划，增加按需提案发现、直接查询核对和缺失声明时的完成检查。无新增平台权限、依赖或迁移，能力矩阵状态不变。风险与机制见同日 ADR。
- python -m pytest -q tests/test_deferred_tools.py tests/test_ask_user_question.py tests/test_p2_p3_agent_loop.py tests/test_agent_runtime.py tests/test_unified_agent_loop_postgres.py tests/test_agent_message_search.py --basetemp=.dev/optional-04，阶段回归 138 通过。补充无计划待办过滤和前置查询不完整时的写入限制后，test_deferred_tools.py 28 通过，上述六文件以 -k "cross_domain_and_write_progress or direct or simple or no_hint or legacy_resume or deferred or goal_review or runtime or discovery" 筛选，50 通过。结果有重叠，不累加。临时 PostgreSQL 与合成接口覆盖单读一次决策、无计划双读、恢复、目录发现与写入仅到确认。
- 核实无运行任务及在途目标。Git 归档 src 覆盖 74 运行层，docker buildx build、离线导入检查、docker push 后以 helm upgrade --reuse-values --atomic --wait --wait-for-jobs 发布到 kubernetes-admin@kubernetes / alpha-eureka-dev，alpha-eureka-v2 版本 75，镜像 sha256:c95bfeec28414f3b1c9abb095c5cc524f846acfee161912c29b07ca4944a4fa7。API、Bot、Worker 均 Ready，live 和 ready 返回 200。必要时排空新任务及中断目标后 helm rollback alpha-eureka-v2 74 -n alpha-eureka-dev --wait。
- Worker 内真实模型与合成证据复测先查今日再列未完成待办。首轮直接选择 workplace.calendar.list_events，remaining 为 todos_undone，续步选择 workplace.todo.list_tasks，最终核对一次修复后通过。共四次模型请求，无 plan_task。没有执行真实办公接口或钉钉收发。客户端显示、真实延时和真实写入仍未验证。

### 2026-12-21 · E-005 / C11 / C14 单聊按需查询 · IN_PROGRESS

- 6de2964 修改 agent/turn、skills、planner、tasks/agent_execution、tools/domain_tools 和以下两个测试文件。全能力合成配置下，对比 495342d 首轮工具定义的紧凑 UTF-8 JSON，12 个降至 6 个，17480 字节降至 8586 字节。未变更平台权限、依赖、数据库或能力矩阵状态。
- .venv/Scripts/python.exe -m pytest -q tests/test_deferred_tools.py tests/test_unified_agent_loop_postgres.py -k "deferred or cross_domain_and_write_progress or direct or simple or no_hint" --tb=short --basetemp=.dev/compact-02，36 通过，45 未选。临时 PostgreSQL 和模拟接口覆盖多目标、权限收回、目录范围、进度查询及待办确认前无写入。模拟未读群消息转待办的无计划路径从 4 次模型调用增至 6 次。
- 未部署，未验证真实模型、钉钉与端到端耗时。回退可撤销 6de2964，无迁移。

### 2026-12-21 · E-004 / E-005 / C04 / C09–C15 安装内员工自主授权 · IN_PROGRESS

- ebc4aba 修改 API、Bot、Worker、identity/admission、钉钉适配器、工具准入、任务和投递、Helm、示例配置、探测脚本、README 及回归测试。取消员工名单配置，保留企业安装范围、个人凭据和写入确认。工具发现不再掩盖首次业务查询的具体失败。无新增依赖和迁移。
- 运行 .venv/Scripts/python.exe -m pytest -q --tb=short，按批使用 .dev/installation-01 至 07。首次回归 112 通过、7 失败，更新旧模拟模型的完成核对和撤权注入位置，按业务状态、提示及无泄漏校验卡片。03 合并检查中 Helm 和 OAuth 共 26 通过，强制 UTF-8 使 Windows initdb 输出解码失败，去除覆盖后 04 数据库检查 15 通过、2 失败。修正新员工群准入测试、文档模拟工具发现与业务错误提示，05 单独重跑 test_dws_docs_postgres 的 C09/C10 隔离撤权与 test_group_interaction_postgres 的私聊交接，2 通过。
- 06 在 tests/test_inbox_postgres.py 使用 -k "stream_callback_contract or todo_private_confirmation or batch_selection_form_card or installation_employees or shared_robot or private_query_receipt or read_card_preflight or todo_mcp_oauth_pkce or write_confirmation_is_bound"，16 通过。07 运行 tests 下 test_deferred_tools、test_todo_read_filters、test_video_meetings、test_dws_mcp、test_dingtalk_oauth、test_todo_mcp、test_batch_selection 共 82 通过。各批有重叠。Helm 3.15.3 模板验证包含名单移除、日程开关、凭据隔离。使用临时数据库和合成接口，非真实钉钉验收。测试期间工作区另有授权和模型查询并行改动，未纳入本提交。
- 本轮未推送、未部署。发布前核对应用范围和功能开关，同步升级镜像与 Chart，保留 DWS Secret 和写入密钥。真实双员工文档可见性、撤权、未授权引导和写入确认待测，能力矩阵状态未提升。若回滚，先排空在途请求，再恢复旧版镜像、Chart 和名单 Secret。

### 2026-12-21 · E-005 / E-008 查询卡片展示 · IN_PROGRESS

- 本地提交 616407d。tasks/ai_card_stream、model_query、model_read_outcomes 及日程、待办、联系人、群、消息、文档回复和对应测试采用〔序号〕，区分总数、部分结果、展示上限。日程跨天按显示顺序保存引用，引用不可靠时用圆点。中断提示保留已查结果、写入状态和继续或取消操作，内部原因留在检查点。未改变工具准入、重试次数或授权。
- 在含其他授权工作的本地工作区运行 .venv/Scripts/python.exe -m pytest -q --tb=short，分批使用 --basetemp=.dev/card-unify-NN。07 执行 tests/test_ai_card_stream.py tests/test_calendar_read_scenes.py tests/test_video_meetings.py tests/test_dingtalk_todo.py tests/test_dws_messages.py tests/test_dws_docs.py tests/test_dws_contacts.py tests/test_dws_group_details.py tests/test_document_card_layout.py tests/test_message_neighbors.py，155 通过。
- 临时 PostgreSQL 与模拟接口，02 和 05 均执行 tests/test_unified_agent_loop_postgres.py tests/test_inbox_postgres.py tests/test_dws_docs_postgres.py tests/test_dws_messages_postgres.py，共同筛选 -k "interrupted_model_retry or goal_review_never or displayed_calendar_detail or todo_mcp_oauth_pkce or shared_robot or c09_c10_docs_ai_card"，同一批 26 项通过。02 另选 message_search_ai_card，两例在首次选工具时因出现 read_group_messages 失败。05 另选 c16_unread_chats_ai_card 和 c16_mentions_private_stream，两例收到任务中断卡片。03、06 以 git archive 导出的 e73405e src 配合 pytest -o pythonpath=.dev/card-unify-base/src 分别复现这四项失败，保留原断言，待排查工具披露及模型模拟。没有将 C08/C16 记为通过。
- 未推送、未部署，真实客户端换行、编号追问、恢复消息待用户验证。无需数据迁移，部署后可回滚上一版镜像。

### 2026-12-21 · E-005 / E-008 · C08、C16 四项本地回归修复 · DONE

- 93f011e 仅改 tests/test_dws_messages_postgres.py。更正前次定位，首轮隐藏群历史工具正常，旧模拟把核对轮当作首次选工具。按服务端目标类型、步骤与证据模拟完成，按结构化空结果换词，重名群用独立会话核对实际澄清投递，验证收件人、候选和内部 ID 隔离。重启检查点透传步骤限制，校验两次选工具和一次核对。仅跨午夜用例延长模拟任务有效期，防止回填昨日收件时间导致测试目标已过期。生产授权、过期和重试逻辑未变。
- .venv/Scripts/python.exe -m pytest -q -s --tb=short tests/test_dws_messages_postgres.py -k "c08_message_search_ai_card or c16_mentions_private_stream or c16_unread_chats_ai_card" --basetemp=.dev/msgfix6，4 通过、81 未选。另跑 .venv/Scripts/python.exe -m pytest -q --tb=short tests/test_dws_messages.py tests/test_ai_card_stream.py tests/test_message_neighbors.py --basetemp=.dev/msgfix7，52 通过。git diff --check 通过。
- 仅临时 PostgreSQL 和模拟接口，真实模型、钉钉和生产过期场景未验收。无部署或迁移，回退测试提交即可。

### 2026-12-21 · E-005 进度卡异常收尾与日程纠错 · IN_PROGRESS

- 并行提交 20a0c58 已包含 model_query.py 部分调用与日程反馈测试，配套实现 fe99c76 及本条记录所在提交需一起使用。涉及 tasks/ai_card_stream.py、leases.py、model_query.py、agent/planner.py、tool_feedback.py 与对应测试。详见 ADR 同日记录。
- 临时 PostgreSQL 与合成接口执行 .venv/Scripts/python.exe -m pytest -q --disable-warnings --tb=short --basetemp=<独立临时目录> tests/test_ai_card_stream.py tests/test_calendar_reschedule.py tests/test_todo_write_lifecycle.py tests/test_deferred_tools.py tests/test_ask_user_question.py tests/test_inbox_postgres.py tests/test_dws_messages_postgres.py tests/test_unified_agent_loop_postgres.py tests/test_p2_p3_agent_loop.py -k "ai_card or repair or validation_feedback or cancellation_closes_progress or interrupted_model_retry or progress_recovery or calendar_feedback or checkpoint_pause or paused_request or cancel_latest_agent_request"，49 通过，1 失败，415 未选。覆盖中途退出、接管时原卡只收尾一次、租约失效、撤回、未知最终投递、恢复后 Outbox 收件人及参数脱敏和工具限制。
- tests/test_dws_messages_postgres.py 的 test_group_messages_ai_card_single_replace_outbox_fallback_disambiguation_and_isolation 在第 426 行期待已读取群历史消息，实际任务中断。独立导出 a52c727 在临时库复现同一失败，旧模拟规划器只提供 plan_tool，缺少完成核对，未绕过断言。另两个旧日程卡用例已补齐安装绑定并使用当前日期范围工具，通过。
- 本次未部署、未发起实际模型请求或钉钉交互。需在批准的测试环境验收原卡终态、恢复后的单次回复和真实模型修复率。无迁移，回滚使用本次变更前已验证的完整 Worker 镜像，勿单独部署 20a0c58。

### 2026-12-21 · E-005 普通消息因待确认日程查询崩溃 · DONE

- 修复 cfc7c90。src/eureka/tasks/meeting_draft.py 移除不存在的 write_operations.tool 及对应绑定参数。沿用本人、会话、授权、有效期和确认模板限制，解密且核对摘要后按 WritePlan.tool 校验。没有数据库迁移或新增权限。
- .venv/Scripts/python.exe -m pytest -q --tb=short tests/test_unified_agent_loop_postgres.py tests/test_calendar_reschedule.py -k 'pending_calendar_confirmation or test_calendar_reschedule' --basetemp=<独立临时目录>，19 通过。临时 PostgreSQL 覆盖无卡、创建卡、其他工具、其他会话。git diff --check 及离线容器导入通过。
- docker build --platform linux/amd64、docker push fix-cfc7c90，镜像 sha256:589c719565ed5e973fb86b34ea810508483df89e9eb0bd93aed9eca1bfd6ab4b。kubernetes-admin@kubernetes / alpha-eureka-dev 通过 kubectl set image 更新 Worker、API、Bot，三项 rollout status 成功。沿用实时配置，Helm v81 早于现网，未用其覆盖部署。回退可对三项恢复发布前摘要 sha256:69725f22fd67a2cc326ba087b87d4de500b9bf902a8be014c757ffa228b7c3ba，该版本含原故障。
- 运行时身份只读执行修复后的查询成功，/health/live 与 /health/ready 均 200。17:39:24 文档搜索与 17:39:55 消息搜索均获工具 ok，完成核对各经一次修复，任务 SUCCEEDED，最终卡片 ACCEPTED。17:39:06 另有一条 FAILED 并返回帮助。未重放旧任务，未验收客户端展示或真实日程写入。

### 2026-12-21 · E-005 换时间卡重置 · IN_PROGRESS

- d327158 涉及 bot、batch_selection、question_card、model_query、delivery_handlers、Helm、模板生成脚本与测试。17:42:55 记录 ignored，17:43:02 记录 submitted 和 ACCEPTED。旧日志不能确认两条回调来自同一张卡。新增回调分类只记录结构类型。
- .venv/Scripts/python.exe -m pytest -q --tb=short --basetemp=<独立临时目录> tests/test_unified_agent_loop_postgres.py tests/test_calendar_reschedule.py tests/test_batch_selection.py -k "reschedule_reset or native_in_place or native_cancel or test_calendar_reschedule or test_batch_selection"，35 通过，2 失败。两个失败均在 0ba31d3 独立复现，分别是批量修改候选数量及已拆分的批量创建工具。临时 PostgreSQL 与模拟接口验证了按钮和勾选重置、旧值隔离、伪造令牌拒绝、重复提交、无写入、保留选项与有效期。Helm 合成参数渲染及模板 JSON 结构检查通过。
- 仅本地。模板未发布，Alpha 未部署。上线后用新卡分别核验日期弹窗、卡片提交、重置和重复点击。移除自定义模板配置可恢复勾选重置，代码回滚前先排空在途重置任务。

### 2026-12-21 · E-005 换时间卡 Alpha 发布 · IN_PROGRESS

- 版本 0dfa717，包含 d327158。使用独立临时 PostgreSQL 执行 pytest -q tests/test_unified_agent_loop_postgres.py tests/test_calendar_reschedule.py -k "reschedule_reset or reschedule_non_submit or reschedule_cleared_picker or dual_selection or reschedule_form_card"，11 通过。docker build、容器离线导入和 docker push feat-0dfa717 通过。
- kubernetes-admin@kubernetes / alpha-eureka-dev 通过 kubectl set image 仅更新 Worker、API、Bot，摘要 sha256:671688639bb4f2fea73179b5271115f2f437212dd9eb89370bc5673b57829e40。三项 rollout status 成功，检查时均零重启。live、ready 均 HTTP 200。新 Worker 中合成表单生成与重置解析、新 Bot 中外层点击及非提交事件分类均通过。
- 公用模板勾选重置已部署，未配置独立按钮模板，外层点击禁用尚未上线。真实客户端回调待验。回滚前排空重置请求，三个服务可恢复至 sha256:60a71c55b983f5d22b5ac7235e184ef09d1187e8ed5946645872d3dc1a0a6f25，无迁移。
