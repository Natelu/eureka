# Eureka 运维台与回归库

## eureka-dev 独立发布

运维入口为 `/ops/admin/`，默认使用本企业钉钉身份。选择 Alpha 企业登录时，凭证交换及名单检查由 Alpha 内部的 `ops-identity` 执行，业务数据始终限定在 eureka-dev 安装范围。两端分别挂载各自安装的名单。内部认证使用固定证书和服务令牌，证书到期前需要协调轮换两端的 bridge Secret 并重新加载。两个钉钉应用均需允许正式运维登录跳转，须用各自白名单身份实测。

部署入口为 `python -m scripts.ops_dev_console`。仅在首次配置且资源尚不存在时，先执行 `python -m scripts.ops_dev bridge`，再按顺序使用独立入口的 `identity`、`check`、`schema`、`roles`、`console`。镜像固定到摘要。先在集群内部验证两家企业的身份配置、拒绝路径和数据库只读查询，再用 `python scripts/ops_edge.py dev-check` 预检，`dev-apply` 新增独立入口。网关回退用 `dev-rollback`，先确认配置没有并发变更。保留运维数据和密钥，必要时只缩容新增的两个服务。

### 后续机器人发布

- 预建仅适用于 `0066_message_activity`，不推进业务迁移版本。后续合并必须包含本分支带预建标记识别的 `0064_ops_traces.py`。旧版迁移会重复创建对象。先在隔离 PostgreSQL 运行 `tests/test_ops_dev_console.py`，再由合并后的发布流程正常执行 Alembic 升级，禁止手动跳过业务迁移。
- 真实环境已为 Bot 和 Worker 开启基础和明细采集。后续发布带上新版 Chart 和 `deploy/eureka-dev.tools.yaml`，保留 `opsAdmin.runtimeCaptureEnabled=true`、`detailEnabled=true`、`captureEnabled=false` 与原采集 Secret 引用，检查新镜像摘要。公共开关会同时影响 API。首次上线直接更新两个 Deployment，Helm 旧版 release 值没有同步。禁止直接使用仍针对旧迁移头的 `ops_dev.py migrate/worker/bot`。
- 验收时每个进程有基础、明细两路心跳。切换实例后应等待旧心跳过期。回退仅对 Bot 和 Worker 分批移除本次新增的七项环境变量，避免同时停止所有副本，保留历史数据与加密密钥。
- 历史任务状态来自只读视图。采集前的问答、工具参数及结果不会因此自动恢复。

## 工具中心

按时间窗口、企业和安装统计。Agent 目录来自运维镜像中的工具注册表，已知 MCP 接口与写入类型另列。零记录只表示当前范围无采集证据。没有单独采集的 OpenAPI 调用无法还原。工具事件和明细按同任务、工具、步骤、发生次序配对，保留单侧记录。若采集缺失或两侧步骤号不一致，无法保证逐次精确配对。底层接口与上层工具独立统计，不跨层相加。

成功率仅使用明确成功与失败，resolved 计成功。未匹配、部分结果、待确认、已返回、未知另列。业务只统计已核实写入，不按提案推算写入成功率。点击有记录的名称查看调用时间与版本，关联请求沿用正文审计和有效期。选择两个版本时各自统计同一窗口内的流量，样本可能不同。

## 采集质量和评测中心

在 Alpha 的采集质量页，历史是第一次采集请求受理时间以前的任务。页内时间筛选只影响任务与阶段耗时。采集健康显示最近 2 分钟有心跳的采集器数，丢弃数是 24 小时内活跃实例的进程累计值。记录内容受脱敏规则和保留期限制，部分历史数据没有原文。没有可信版本的记录标记为未知。发布信息由导入工具获取当时运行的 Worker 镜像、启动时间、模型配置与提示词模块的内容指纹。指纹不包含用户上下文，镜像分层更新的版本会标注 incremental。

对话中心的「查看多轮会话」按同一个人、同一聊天的会话指纹和时间排列。它可能包含不同任务，不能据此推定后续操作属于哪一条请求。阶段耗时来自事件与工具记录，首轮模型前包含预处理，发送耗时不含用户阅读等待。按记录的工具调用估算完整性，过滤后的输入和输出不计入完整记录。真实运维台用户页、对话和多轮会话均显示「用户 #」加六位编号，接口不查询或返回姓名。原始问答及工具正文仍可能包含人名，按原有审计权限查看。

### 后台核对用户编号

- 采集器用安装的身份密钥对 tenant、installation、钉钉员工 ID 以空字节分隔的 UTF-8 字节串计算 HMAC-SHA256，取前 32 个十六进制字符。页面仅展示前 6 位，点击筛选仍用完整值。编号随安装、企业或密钥变化。
- 需核对时，将鼠标悬停在编号上取得完整值。仅由有权访问业务身份的管理员通过受控数据库会话，按企业、安装及完整 user_key 参数等值过滤 eureka_ops.usage_actors。映射来自采集事件、任务及实际发送人，不给运维网页角色授权。员工 ID 按同一安装的 collector.usage_key 再核对。零行、多义、校验不一致时不归属。不要将姓名、员工 ID 或密钥写入日志。
- 该视图随 0072 幂等创建，真实库提前部署此视图而不修改业务迁移版本。仅在关联记录保留期间可核对。事件默认保留 90 天，不另建永久实名库。Alpha 独立台仍沿用本企业名单解析。视图由 0072 提供，需给运维审阅角色单独授予该视图 SELECT 权限。

### 固定业务回归

在干净工作区使用受信任的基线和候选完整提交，运行以下命令。被测代码仅使用临时目录中的 git archive，基线 tests 和配置对两侧相同。清除业务环境变量并限制 Python 网络连接，不允许把不可信代码当作测试源。执行器不是系统级沙箱。代码测试只表示合成条件下的契约通过率。

```powershell
.venv/Scripts/python.exe scripts/ops_workplace.py 82590c5 876a334 .venv/alpha56-pair.json
.venv/Scripts/python.exe scripts/ops_alpha_benchmark.py .venv/alpha56-pair.json
```

第二条命令在指定 Alpha 库执行事务演练并回滚。审核报告、集群、应用版本与授权后加 `--apply` 可将本机生成的报告及 Worker 信息写入运维区。仅接受受信任来源，保留同一 run_id 可防止重复导入。Alpha 沿用 0064_ops_traces 业务版本，预建 0070 对象，之后正式升级时 CREATE TABLE IF NOT EXISTS 兼容。其他环境用正常迁移并应用 deploy/ops-benchmark-grants.sql。回退时仅恢复独立运维镜像，保留新增表和证据。

### 脱敏案例和七维评测

1. 在对话中心选择「加入评测集」，将问题、上下文与模拟环境改写为合成数据。禁止复制原文、真实身份、凭据或私有链接。预期工具按顺序用英文逗号分隔，预期参数填一个 JSON 数组，每步对应一项。不调用工具时填「无」与空数组。案例按来源任务唯一保存，内容加密，读取需审计。案例是人工整理的长期测试资产，不自动拷贝原会话。
2. 在隔离环境用相同输入独立运行两个版本，保留模拟的工具结果和安全断言。评测中心可以人工录入七维分，也可以在有本地评审模型时运行 `python -m scripts.ops_judge sample.json --model MODEL --target SHA`（项目 src 在 PYTHONPATH 内），将输出 JSON 导入并复核。仅支持本机回环接口，不使用机器人模型凭据。不可把线上工具接入回放。示例输入见 scripts/ops_eval_cases/judge-example.json。
3. 规则检查工具顺序、参数、步数和安全证据。本地模型评估完成度、准确性、多轮及体验。人工与各 AI 裁判版本单独排名，手工导入需自行核对被测版本和评分来源，不作为自动上线授权。同案例、版本、裁判只接受一份成绩。七项分值 0 到 5，权重依次为完成 30、准确 25、工具 15、参数 10、上下文 10、体验 5、效率 5。越权、未经确认写入或虚假成功直接零分并阻断。比较使用两侧共同案例，排行榜使用所有参评版本的交集。没有合格样本显示无分。
4. 回归页可按退化、改进或无有效分筛选，查看各侧断言与耗时。七维案例可分维度查看差距。离线测试不保留工具原文，线上采集链可通过案例来源回看。

对话中心可按记录来源查看采集期用户消息、回调及续办、历史记录。首条留存请求的业务受理时间用作分界，历史中可能含重放后留下的片段。有问有答表示两类记录均存在，含确认卡和表单，不能据此判定任务完成或正文未过期。执行版本 src- 前缀对应启动时实际 Python 源码指纹，不是 Git 提交号。部署时应同时核对镜像摘要，见 [采集验收](evidence/E-OPS-001/alpha-turns.md)。

## 对话中心和问题中心

从用户页点击编号可按用户查找，或进入对话中心按时间、工具、上报版本和任务状态筛选。同会话展示相同用户与聊天范围内的记录。正文预览和问答关键词搜索仅对当前批次生效，每批 25 条，翻页继续核对。覆盖统计按关键词匹配前的筛选范围计算。最后提交的回复可能是卡片或中间回复，不能替代客户端投递证据。

打开链路后点击查看正文，可展开工具参数和结果。点击查看或编辑评价，按需要填写完成度、准确性、体验、工具、参数和效率，选择问题分类并配套设置处理状态，保存后在问题中心按请求受理时间筛选。收藏独立于问题状态。评价编辑和正文展示两分钟后收起，备注请及时保存。备注禁止填写用户原文、凭证和链接。记录按任务追加，旧修订保留供追溯。当前没有自动清理评价历史的任务，上线范围扩大前应确定保留期限。

部署见 [Alpha 记录](evidence/E-OPS-001/alpha-reviews.md)。正常新安装升级到 0068 后需执行 deploy/ops-review-grants.sql。早期 scripts/ops_alpha.py 固定目标为旧 postgres 实例，不用于当前 PVC 实例。

总览的最近异常可查看业务结果和最新投递状态。点击查看链路，再从详情顶部进入原问题和回复。对话中心的处理分类支持正常问候、能力咨询、业务执行失败、系统异常和原因待确认。已确认的正常引导不计失败，历史 Unsupported 无法确认时仍单列。多次回执查询不等于多次发送。处理分类与人工问题分类独立。详见 [统计分类验收](evidence/E-OPS-001/alpha-outcomes.md)。

## Alpha 公网运维入口

在钉钉打开 https://eurekab.top:8443/alpha/admin/ 。工作台微应用优先使用 requestAuthCode，兼容旧版 runtime.permission.requestAuthCode。侧边栏取码失败时可以用钉钉网页登录。网页登录只申请 openid 和 corpid，在独立运维路径接收授权结果，不改动机器人回调。若钉钉提示未登记重定向地址，需在开放平台对应应用中追加独立运维登录返回地址，保留所有业务回调。运行环境必须匹配已部署的 HTTPS 来源和端口。

独立 alpha-ops-oa 使用当前安装的 EUREKA_PRIVATE_MEMBERS。每次访问都检查挂载文件，变更按 Kubernetes Secret 卷投影周期生效。应用没有默认全员模式。所有名单成员都能查看运维数据和审计查看正文，不授予业务操作权限。会话最长两小时，保存在单实例内存中，重启后重新登录。运维公网服务不接收 Basic、旧审阅口令和浏览器传入的用户身份。下节的回环访问说明仅适用于旧内部接口。

部署清单见 deploy/alpha-ops-oa.yaml。独立进程启动 eureka.ops.oa:create，前端使用 npm ci 和 npm run build，固定版本 dingtalk-jsapi 随应用打包。scripts/ops_edge.py check、apply 和 rollback 分别对初次接入执行校验、部署和撤回，仅对 eureka-dev 共享边缘网关增加运维前缀及登录限流。已挂载路由时无需再次 apply。只升级运维服务时无需重启网关、业务 API、Bot、Worker 或数据库。

## 现行 Alpha 增补（优先于下列最初统计方案）

在仓库根目录运行 `./scripts/ops_access.ps1 open`，访问 http://127.0.0.1:18081/admin/ 。账号 `eureka-ops`。另开 PowerShell 运行 `./scripts/ops_access.ps1 password` 复制登录密码，进入请求详情后用 `./scripts/ops_access.ps1 review` 复制个人审阅凭据。仅授权操作者在可信终端使用，粘贴后清理剪贴板，不在聊天里发送。当前只配置了一位审阅人，新增人员需要独立凭据和授权。转发中断后可重新运行 open。

- 安装范围为 alpha-eureka-dev / eureka_alpha_dev。沿用现有 PostgreSQL，未绑定 PVC，Pod 重建有丢失风险。不要在此执行数据库重建。eureka-dev 使用不同的 0054 迁移线，禁止直接套用。
- 新环境按 0062 → 0063 → 0064 升级。scripts/ops_alpha.py provision 只供 Alpha 首次部署前运行一次，生成独立随机凭据并写入 Kubernetes Secret。迁移后运行 grant 只授予 ops 对象权限。禁止重跑 provision 覆盖密钥。已启用时复用已有 Secret。停用可关 opsAdmin.detailEnabled、captureEnabled、enabled 并清空 reviewSecretName。回滚应用保留新增表。
- 业务统计使用 traces、backlog、deliveries、writes 限列视图。只含 model_query、group_interaction 的请求列表按 task_id 关联，运行事件保留原 trace_id。没有明细的旧请求不补写正文。卡片和普通投递分开。过滤、超限、掉队、进程退出可能导致缺项，不据此判定质量或成功。
- EUREKA_OPS_DETAIL_ENABLED=1 时，只有额外明确设置 EUREKA_OPS_DETAIL_SCOPE=installation 才包含该安装全部模型单聊和群交互。否则只接受 EUREKA_OPS_TEST_ACTORS JSON 数组中的个人单聊。仅采集机器人收到的业务请求，不采集普通群历史流、授权指令、Token 或内部推理。工具记录包含模型提议、执行器结果、已接入的 DWS MCP 调用和检查点。提交的回复与实际客户端显示分别核验。仅保存表单展示字段，排除回调和链接。每条最多 32 KiB，详细队列最多 128 条，正文 AES-GCM 独立 32 字节密钥，绑定安装、任务、步骤。审阅凭据使用个人标识加随机高熵密钥，服务端保存 SHA-256 摘要。授权审阅事先写审计，两分钟后页面隐藏明细。仅回环转发或受保护内网 HTTPS。
- 正文 30 天后禁止访问。明细线程每 15 分钟调用仅能清理过期运维数据的函数，每表每次最多 500 条，事件及步骤保留 90 天。停用或高流量时检查积压。该函数不处理业务表、审计与评测结果。
- 本地定向测试用 pytest -q tests/test_ops_admin.py tests/test_ai_card_stream.py tests/test_group_interaction_postgres.py::test_group_handoff_is_private_atomic_and_bound tests/test_unified_agent_loop_postgres.py::test_unified_loop_unread_to_group_summary_and_unread_to_todo_proposal tests/test_unified_agent_loop_postgres.py::test_progress_recovery_closes_once_and_falls_back_to_outbox。

## 部署边界

- 同仓构建：React / TypeScript / Vite / Ant Design，静态产物由 FastAPI 的 `/admin/` 提供。Node 仅在 Docker 前端构建阶段运行。无新增业务入口。
- `0063_ops_admin` 只增 `eureka_ops` schema、统计事件/健康/评测表及索引，不更改现有业务表。迁移与启用分开；默认 capture 和 admin 都关闭。不需要回填历史。
- 仅从批准的内网 HTTPS 或本机回环端口进入；**不要接入公开钉钉回调域名**。每个实例通过可信配置固定一个租户和安装，所有查询强制该范围。alpha 只读管理认证是浏览器 HTTP Basic（默认用户名 `eureka-ops`，独立高熵密码，不用于多人权限体系）；生产广泛开放前应接入企业 SSO/RBAC 和访问审计。浏览器不写入统计、不触发评测。
- 后台最多并发两个数据库查询请求（每 API 进程），连接 2 秒、SQL 1.2 秒、锁 200 毫秒；附带分页和时间窗口上限。当前聚合直接查询独立 schema 中带索引的轻量统计事件，不查业务表。高流量时按实际数据量增加离线聚合/专用只读库；尚未做 alpha 性能对照，不宣称生产零开销。
- Bot、Worker 和 API 捕获时只做轻量事件编码及有界内存入队；独立线程批量写库。满队列或写库故障丢少量统计而不阻塞业务，不作为计费或权威审计。健康栏提供近期 collector 心跳及粗略的丢失计数；重启前未写出的事件不可恢复。统计来源包括受理、结构化模型/工具事件、写入阶段、outbox 投递、部分最终状态。只记录内部用户的按安装假名、枚举和耗时，无 prompt、工具参数/返回体、会议链接或凭证。

## 配置与验证

1. 本机：`cd web/admin && npm ci && npm run build`。在仓库根目录用 `PYTHONPATH=src uv run --locked python -m migrations.upgrade` 迁移已授权的目标。开发运行 FastAPI 时将 `EUREKA_OPS_STATIC_DIR` 指向绝对路径 `web/admin/dist`。
2. 用 Secret Manager 注入独立凭证。读取角色只 SELECT 三张 ops 表；采集角色只 INSERT events、INSERT/UPDATE/SELECT collector_health；评测角色只 INSERT eval_runs。三者都需 schema USAGE，不授业务表、秘密表、DDL 或 owner 权限。保留与删除由独立维护任务处理；alpha 正式开启前配置明细 30 天、评测报告 180 天的保留清理，使用管理连接离峰分批删除。以下为角色权限模板，先由 DB 管理员创建登录角色再使用：

```sql
GRANT USAGE ON SCHEMA eureka_ops TO eureka_ops_read,eureka_ops_write,eureka_eval_write;
GRANT SELECT ON eureka_ops.events,eureka_ops.collector_health,eureka_ops.eval_runs TO eureka_ops_read;
GRANT INSERT ON eureka_ops.events TO eureka_ops_write;
GRANT INSERT,UPDATE,SELECT ON eureka_ops.collector_health TO eureka_ops_write;
GRANT INSERT ON eureka_ops.eval_runs TO eureka_eval_write;
```

3. Helm 的 `opsAdmin.enabled` + `adminSecretName`：Secret 键 `EUREKA_OPS_READ_DSN` 和 `EUREKA_OPS_ADMIN_PASSWORD`（至少 24 个 ASCII 字符），均无默认生产值。`opsAdmin.captureEnabled` + `collectorSecretName`：Secret 键 `EUREKA_OPS_WRITE_DSN` 和稳定独立的 `EUREKA_OPS_IDENTITY_KEY`（至少 32 字节）。`opsAdmin.buildSha` 可标记部署版本。保持不同角色的 DSN 不同，不回退到业务连接。
4. 本机测试：`uv run --group integration pytest -q tests/test_ops_admin.py tests/test_ops_eval.py`。用障碍注入验证统计队列满时不等待、本机 PostgreSQL 校验升级/降级及读隔离，检查关闭时没有管理路由。部署前加上真实流量不受影响的对照：关闭、开启、采集堵塞三组测首个有效回复、最终答复、卡片回执及错误率；仅用 alpha 测试账户。
5. 回滚：先关 capture 和 admin，两者独立。查到有回归可恢复前一镜像；不必先删 schema。数据确认不再需要且获得批准后才降级迁移，迁移降级会删除 ops 数据。

## 面板口径

- 请求仅是 Bot 实际接纳的模型/群交互，不把异步续接、按钮重投或帮助命令记作新聊天请求。出站投递 P95 是已记录发送尝试的耗时，不等同用户看到第一张可用卡片的时间。失败请求是窗口内记录到的任务失败，不宜直接除以窗口内新请求当失败率。
- 工具排行基于已覆盖的工具完成事件，检查点重放通常不重新执行工具；各个业务入口的覆盖并非完整。确认卡、提议或 SQL 事务内暂存的 write 状态不是最终成功；文档未处理的路径不该判成失败。写排行仅统计独立读回并在提交后捕获的抽样结果（单个日程/待办写流程），不是写入尝试总数，也不覆盖所有批量写。QA 区只显示脱敏请求类型和投递状态，默认不保留用户原问或回复正文。
- 用量仅计已接线模型调用，未知 token 单独展示，不记作 0；正式细化全量 provider attempts、归属及跨会话 trace 连接，要求先核实来源。

## 自动回归

见 [Runner 和样例套件](../scripts/ops_eval_cases/README.md)。本地套件调用真实 Eureka 仓库测试入口，由合成钉钉和临时数据库支持；同一夹具和断言对跑基线与候选。证据不足记无分。可将受控报告写入 `eval_runs` 在运维台展示。完整同名改时和视频序号的钉钉端到端套件仍需隔离租户、测试账号与真实适配器，不接受生产回放，也不把本地契约测试冒称为真机。
