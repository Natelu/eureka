# 研发 WBS 与验收清单

相对工作日计划。单人主导、AI 辅助、非并行全职团队；时间窗口允许独立工作交错，不等于每项均有独立人员。全部任务初始 TODO，无代码或外部测试已完成的声明。负责人默认为项目开发者，AI 辅助实施；企业管理员负责实际授权。M0 后重新评估计划，外部审批等待不计入工作日估算。

| ID | 时间 | 依赖 | 任务 / 输出 | 完成标准 | 状态 |
|---|---|---|---|---|---|
| E-001 | D1–2 | 无 | 钉钉关键能力 PoC，官方接口与权限台账；A/B 用户及未入群验证 | 消息、群、文档检索范围有实测证据；授权/撤销测试；记录缺口并作 go/no-go | BLOCKED |
| E-002 | D1–3 | 无 | 检查仓库、依赖、Git、镜像仓库、K8s、DB、TLS、模型配置；本地脚手架、Helm、CI 或脚本，参考主目录下的environment文件里的基础环境信息| 本地测试通过；经批准部署健康；回滚路径明确 | IN_PROGRESS |
| E-003 | D2–3 | E-001 部分、E-002 | Stream、身份、Inbox、回复 Outbox | 单聊和群 @，重复事件不重复建任务；真实消息反馈 | IN_PROGRESS |
| E-004 | D2–4 | E-001、E-002 | OAuth、授权状态与凭证隔离 | A/B 不串用，主体不匹配拒绝，撤销生效 | IN_PROGRESS |
| E-005 | D3–5 | E-002、已准入工具 | Runtime 对照 PoC、Task/Job 最小实现、ADR | 同场景比较原生 Loop/LangGraph，确认、重启、写入未知测试；有证据决定选型 | IN_PROGRESS |
| E-006 | D3–5 | E-003–005 | 静态 Tool Gateway、一个真实只读工具、K8s E2E | 从机器人到模型与真实工具再回复，权限、来源正确 | IN_PROGRESS |
| E-007 | D6–7 | M1、E-001 | 人员/群检索、实体消歧、QuerySpec | 重名、时间和可见范围明确；未授权拒绝 | IN_PROGRESS |
| E-008 | D6–9 | M1、E-001 | 消息与文档检索 Adapter，分页和覆盖 | 真实个人可见范围准确；无匹配与无权限区别；真实来源 | IN_PROGRESS |
| E-009 | D8–10 | E-007、008 | 排序、群聊/文档总结、上下文引用、多轮追问 | 标注样本测试、引用校验、群隐私；M2 通过 | IN_PROGRESS |
| E-010 | D11–12 | M2 | 日程查询及人员/时区解析，忙闲按准入 | 真实日程查询、无忙闲权限不作假 | IN_PROGRESS |
| E-011 | D11–14 | E-005、010 | 任务持久状态、确认、幂等账本、回查、故障恢复；日程创建 | 确认绑定、重复点击、响应丢失、Pod 重启测试；UNKNOWN 不盲重试 | IN_PROGRESS |
| E-012 | D13–15 | E-011、待办准入 | 待办查询/创建，未读重点按需（不阻塞） | 结果真实回查，无重复副作用；M3 范围核对 | IN_PROGRESS |
| E-013 | D3–20 | 贯穿 | 安全、权限、数据最小化、日志脱敏、模型治理 | 每阶段负向测试；无未解决高危问题；撤销与跨用户测试通过 | IN_PROGRESS |
| E-014 | D16–18 | M3 | 故障注入、真实脱敏评测、并发和性能 | 指标有实测分母与结果，失败样本可复现；无越权/重复写入观测 | IN_PROGRESS |
| E-015 | D18–20 | E-013、014 | 小范围企业试点、修复、监控、备份恢复、运维交接 | 负责人批准范围；部署回滚证据齐全；M4 通过 | TODO |
| E-016 | D21–25 | 按需 | 风险缓冲 | 已登记缺陷关闭或明确遗留，不扩张范围 | TODO |

## 里程碑硬门槛

- M0（D2 目标）：关键检索能力与用户授权范围得到真实证据；缺失则先做范围决策，不假装全量可用。允许延期。
- M1（D5）：K8s 真实钉钉交互及至少一个准入办公工具闭环；运行时 ADR 有对照证据。
- M2（D10）：P0 检索与理解能力达到确认范围，多轮、来源、覆盖及权限通过；无法实现的 P0 必须有负责人批准降级。
- M3（D15）：日程与待办已确认范围，写入确认、账本、回查和恢复通过。
- M4（D20）：安全、可靠性、模型质量、运维及有限企业试点验收。未通过不得扩大使用范围。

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
