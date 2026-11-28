# Eureka V2.0 架构决策记录

状态：Accepted = 用户明确确定或不可缺失的安全边界；Proposed = 建议基线；Conditional = 有能力缺口并通过准入才启用；Deferred = 暂不实施；Pending = 需实验决定。以下 ID 为本版独立编号，历史 ADR 保留供参考。

| ID | 决策与状态 | 原因 / 替代及重新评估条件 |
|---|---|---|
| V2-001 | Accepted：钉钉机器人唯一业务交互入口 | 用户明确；独立前端不在首版，授权流程按官方能力核验 |
| V2-002 | Accepted：企业个人办公助手，检索和理解优先 | 用户明确痛点；不以日程助手或框架数量作为产品核心 |
| V2-003 | Deferred：跨平台编排及多 Agent | 首版明确不做跨办公平台；单 Agent 无法满足经证实需求才重评多 Agent |
| V2-004 | Proposed：模块化单体、同镜像三进程 | 减少运维与研发成本；达到实际隔离/扩容瓶颈再拆分 |
| V2-005 | Proposed：Stream + OpenAPI 基线 | 原生交互与直接接口更易控制；实际权限与数据范围必须核验 |
| V2-006 | Conditional：官方 MCP / DWS | 具体能力或净集成收益，身份、授权、撤销、ACL、回查均需通过；不建设通用平台 |
| V2-007 | Pending：原生 Loop 与 LangGraph 对照 | 用相同任务验证恢复、维护、安全、延迟；不预定框架 |
| V2-008 | Accepted：Gateway、可信身份、确认、账本、回查 | 不可省略的安全与可靠性边界；禁止任意 Shell 或共享个人凭证 |
| V2-009 | Proposed：PostgreSQL 事务队列、短期上下文 | 降低组件数量；有真实并发、缓存或搜索瓶颈再评估 Redis/MQ/索引 |
| V2-010 | Accepted：本地 AI 辅助开发、远端 K8s 测试 | 用户明确；域名及机器人已申请不代表部署和授权已通过 |
| V2-011 | Pending：生产 LLM 与数据治理 | 独立于开发模型；企业批准供应商、地域、数据处理和成本后确定 |
| V2-012 | Proposed：5/15/20 工作日里程碑 +5 缓冲 | 单人主导全职投入假设，M0 后重新估算；不视为承诺 |
| V2-013 | Deferred：全量办公索引、通用 MCP Registry、长期记忆 | 有明确需求、ACL 同步与合规条件后专项评审 |

新增 ADR 应记录背景、业务需求、候选方案、验证证据、决策、负面影响、负责人、日期和重新评估条件；不得把未实测推断写作既定事实。

### V2-014 · Pending · 个人检索接口准入（2026-11-27）

由项目开发者实施，项目负责人在 M0 审定。群、历史消息和文档的候选接口及身份缺口见 [E-001 方案](../evidence/E-001/README.md)。本轮仅用 Python 标准库比对脱敏记录，便于在无凭证条件下重复测试；实际授权、响应归类和资源 ACL 仍需独立核验。

| 路径 | 收益 | 成本与风险 |
|---|---|---|
| 逐项核验 OpenAPI | 可直接核对请求、凭证、错误、分页 | 各接口分别适配；SDK 中存在方法不能证明支持委托身份 |
| 具体官方 MCP 工具 | 可能覆盖文档检索，减少参数适配 | 需验证每用户授权隔离、工具版本、撤销和覆盖范围 |
| DWS 只读命令 | 有历史消息和关键词检索候选 | 服务端需独立授权、隔离 Profile、固定版本并验证刷新与撤销 |

先在同一测试资源上评估 OpenAPI；有缺口时按能力比较候选。以 A/B 的可见性、撤销、来源和历史覆盖为复评条件。发现未授权披露即阻止该通道准入，覆盖不足提交 M0 范围决策。Agent Runtime 保持 V2-007 的待定状态。

### E-002 工程实施（关联 V2-004、V2-010）

首个进程按建议采用 FastAPI、Uvicorn 与 uv 锁文件。相较标准库 HTTP 服务，引入 ASGI 依赖需要持续更新并随镜像发布，可复用在随后需要输入校验的回调路由。镜像构建上下文仅允许锁文件、项目元数据和 src；Helm 按 digest 渲染。现有 Eureka 私聊可达，V2 采用独立 release，暂只部署有实现的 API 进程。待远端回归核实后再评估部署验收。

E-003 采用 Alembic 管理 PostgreSQL 迁移，SQLAlchemy 提供迁移连接，psycopg 执行收件事务。SQLite 难以复现 PostgreSQL 的并发冲突与锁语义；独立 integration 组的临时 PostgreSQL 增加测试下载成本，换取同引擎事务与回滚证据。此轮结果不涉及队列租约和吞吐，V2-009 继续保留 Proposed。

E-003 本地采用官方 dingtalk-stream 0.24.3 作为连接适配器，复用 SDK 的帧解析、ACK 构造与重连，自行实现协议会增加兼容成本。官方 SDK 可能将连接信息或帧内容写入日志，入口为传输客户端配置只输出级别的 formatter；真实连接、负载与重连行为仍待集群验证。对照[官方 SDK](https://github.com/open-dingtalk/dingtalk-stream-sdk-python)及本地锁定包的 handlers.py、stream.py 核对 ACK 契约，未把上游 main 的实现推定为已发布版本。

E-003 回复采用机器人应用凭证及固定 OpenAPI 路径，只发送经受信事件确定目标的公开帮助模板。复用已随 Stream SDK 安装的 requests，并声明直接依赖。事务先持久化 SENDING，再执行有界网络请求；进程异常可能使尚未实际发出的回复停留在 UNKNOWN，这个代价小于重复发布。受理回执与送达分开；[官方机器人 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/robot_1_0/Dingtalk.php)同时提供发送与查询方法，具体回查语义须核验。

E-003 将目标收件人已读作为私聊送达的充分证据；群内出现一名已读成员即可验证消息到达该群。当前 SDK 仅提供 sendStatus 示例且单聊与群聊示例拼写不同，无法据此认定枚举和终端送达语义。请求绑定 processQueryKey；回查只持久化判定及次数，不保留读者名单。[单聊已读字段](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/robot_1_0/Models/BatchOTOQueryResponseBody/messageReadInfoList.php) · [群聊回查字段](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/robot_1_0/Models/OrgGroupQueryResponseBody.php)

E-004 先用安装行锁串行化低频授权生命周期变更，避免撤销与旧回调竞争；相比每用户锁，实现较简单，同安装下不同员工的授权会短暂竞争。只在短数据库事务内处理绑定和任务恢复，网络换码应置于事务之外。数据库仅接受 UUID 凭证引用，实际安全存储及刷新方案待联调。

E-004 委托凭证只用于获取授权本人资料。企业员工映射使用同一安装的应用凭证调用通讯录接口，映射结果必须为内部员工且与原请求一致。当前实施按换码响应含 corpId 的模式失败即拒绝。同一安装若在实测返回无 corpId，须重新核实授权模式和可信企业证据。[授权响应模型](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/oauth2_1_0/Models/GetUserTokenResponseBody.php) · [官方员工映射接口](https://developer.alibaba.com/docs/api.htm?apiId=52234)

E-002 远端 API 首测使用现有 amd64 节点 Docker 构建并推送固定 Git 提交。由于测试集群对私库拉取被拒，独立发布临时绑定预载节点并使用 CRI 实测 digest。该选择验证了容器与 Kubernetes Service 链路，同时牺牲跨节点调度。常规发布仍通过仓库 digest 和集群只读拉取授权。

E-004 测试凭证采用外置密钥与 cryptography AES-GCM，使用账号、安装和凭证引用作为附加认证数据。独立密文域允许凭证与本地授权和任务恢复原子提交。外部 Secret Manager 可提供集中轮换和审计，需要先核对访问授权及与数据库事务的协调。当前测试版只存有效期内的 Access Token，过期重新授权。生产密钥管理和平台撤权契约仍待评审。测试使用 HTTPX ASGI Transport，保留 FastAPI 真实请求处理且可控制合成提供方。 [官方授权回调](https://opensource.dingtalk.com/developerpedia/docs/develop/permission/token/browser/get_user_app_token_browser/) · [AES-GCM 接口](https://cryptography.io/en/latest/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.AESGCM)

E-002 将迁移 Job 与 Helm 常规发布分离，使用同一版本镜像和单独数据库所有者权限。这个顺序允许核验迁移之后再启动应用，也避免 Helm 失败时自动逆转数据库结构。新 bot/worker 开关需要已有 V2 专用安装 Secret，启用 OAuth 还要求单独密钥及回调配置。bot 使用 Recreate，避免 V2 自身滚动发布期间有两个消费者。独立安装用于避免与当前机器人部署争抢真实事件。

E-004 通过现有 Outbox 交付私聊授权邀请。state 的短期密文和任务绑定在同一事务创建，密文和凭证使用不同的附加认证域。发送前在安装锁下复查 state，消费、到期或撤销级联删除邀请密文。当前网页登录请求选定原租户，并要求钉钉回传组织标识后再次核对。[官方登录授权契约](https://dingtalk.apifox.cn/doc-3538581)

E-002 迁移 smoke 使用测试命名空间内的单 Pod 和临时 PostgreSQL 16，数据库只对同 Pod 的环回可见。脚本使用合成数据验证镜像、迁移和授权事务。该方式避免变更旧服务数据库，也便于查询 Kubernetes 的真实完成状态。目标数据库权限、持久卷、OAuth 和钉钉网络仍需对应的测试配置。

E-005 Task/Job 将数据库时钟和每次领取的 UUID 用于运行时所有权校验。帮助任务继续在短事务内领取和完成，较长执行可提交租约后另行运行，并以同一凭据续期或完成。凭据限制本地状态提交，外部副作用仍由账本及回查约束。尚无 Agent Runtime 选型结论。

E-005 合成对照完成后，V2-007 仍为 Pending。轻量循环和 LangGraph 均依赖同一套业务校验、持久状态与副作用账本通过故障场景。当前线性流程采用轻量循环作为集成候选，以减少检查点存储和恢复对账。LangGraph 保留为复杂分支或人工暂停场景的候选。以实际准入模型及工具的同场景效果、常驻延迟和恢复维护成本作为复评依据。[实验记录](../evidence/E-005/runtime-poc.md) · [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)

E-006 首项只读工具选择委托本人通讯录查询，固定 /me 路径的授权范围小，且便于用 A/B 复核。安装显式开启后，浏览器授权链接请求已申请的 Contact.User.Read，工具仍以当前委托凭证和 OpenAPI 实际结果为准。固定命令先验证权限和可靠回复，后续再接入模型。工具结果、权限失败和平台复核状态可审计，原始资料不持久化。[钉钉本人资料 API](https://dingtalk.apifox.cn/api-9093503) · [钉钉委托权限说明](https://open-dingtalk.github.io/developerpedia/docs/develop/permission/token/browser/get_user_app_token_browser/)

E-006 按 OpenAI Docs 的 Chat Completions 函数调用契约提供可选协议适配，具体模型和服务地址由获准部署配置提供。该阶段模型仅负责单次工具选择，权限检查、执行、结果解释和回复由服务端执行。相比将工具响应重新发送给模型，此路径减少模型调用并避免向模型传递通讯录数据。临时问句使用独立密钥，模型凭证仅限 worker。生产提供方及数据治理决策仍待验证。[OpenAI Docs 函数调用](https://developers.openai.com/api/docs/guides/function-calling)

E-007 先实现 QuerySpec 和通用消歧规则。服务端把可信身份绑定到每次查询和可见性复核。唯一精确候选需有完整覆盖；模糊命中、同名和部分覆盖不自动选中。企业目录应用权限和群接口中的 userId 参数均不足以确认员工的个人可见范围，待 A/B 实测才接入真实业务。[候选核验](../evidence/E-007/provider-candidates.md)

E-008 首轮先核验单个已解析会话或知识库的检索边界。单范围减少身份混用及覆盖误判。跨资源汇总更便捷，需要逐范围验证资格并区分部分成功，在单范围实测后再评估。文档候选 SDK 已确认请求路径及分页字段，是否支持本安装的个人委托凭证仍待实测。消息历史和关键词保留 C07/C08 的候选路径。V2-014 保持 Pending。[核验记录](../evidence/E-008/retrieval.md)

E-009 用固定排序规则与响应内编号建立合成基线。实现成本低，按标题或片段命中也便于解释，可能漏排同义表达。语义重排能改善相关排序，需引入获批模型调用，并核对上下文传输、延迟、成本和实际样本收益。待真实来源与模型治理通过后，以标注样本复评。编号校验只确认条目存在，摘要与原文是否一致需要另做核验。V2-011 保持 Pending。[验证记录](../evidence/E-009/private-context.md)

V2-014 更新。DWS 在单一本机个人授权下确认群发现、历史、关键词和知识库文档定位均有真实正例。若选为服务端通道，需要逐员工凭证、隔离运行、续期与撤销策略，且知识库搜索响应需独立复核归属。OpenAPI 仍按相同资源和权限要求核验。DWS 当前用于探明候选能力，准入保持 Pending。[单账号实测](../evidence/E-001/dws-single-user-2026-11-28.md)

E-013 在短事务内检查 `/ask` 的当前个人凭证，再读取问句并预留模型派发一次。额外凭证检查降低过期、撤销问句出站的风险。把安装锁保持到模型返回会阻塞撤销，且无法取消已经发出的请求。网关在模型返回后独立检查当前授权。生产模型与数据治理仍按 V2-011 审定。

E-002 为所有使用 V2 镜像的工作负载提供按命名空间引用的只读仓库 Secret。相较节点预载，正常调度可选多个节点，需由集群配置最小仓库权限和轮换。当前环境实测采用预载，既有构建凭证用于推送。回滚以 Helm 镜像引用和 Service 探针复核，不执行数据库降级。[回滚证据](../evidence/E-002/release-2026-11-28.md)

V2-014 补充了既有 Eureka 应用的实际开通权限和 Stream 配置。应用身份与当前运行的旧版消费者一致，V2 实测仍取独立测试安装或获准的交接方案。应用权限只认领候选接口资格，企业个人委托须逐用户验证。记录日程读取权限以备 E-010，M2 前维持禁用。[应用证据](../evidence/E-001/current-app-2026-11-28.md)

E-002/E-003 在迁移后运行独立安装注册 Job。相较由 bot 或 worker 启动时代建安装，显式注册保留数据库权限隔离，避免进程重启改变授权状态。复用安装配置 Secret 中的两个身份键，减少 Job 与运行时身份录入不一致。注册对已启用记录幂等，停用记录须由获准管理流程另行恢复。无需改动既有表结构。

E-002/E-013 分开数据库所有者和运行账号。显式 GRANT 当前版本所需对象，新增表或扩大权限时随代码评审。迁移 0012 增加值固定的锁列，给运行角色授予该列的 UPDATE 以保留 PostgreSQL 行锁和停用串行语义。也可用具备所有者权限的受限函数封装锁操作，会增加函数执行权限及搜索路径维护。锁列方案增加一个约束，并保留安装身份和启用状态的管理权限边界。[PostgreSQL SELECT 权限](https://www.postgresql.org/docs/16/sql-select.html)

E-008 为 SDK 的单库文档查询编写候选适配器，复用现有分页及权限判断，代码量和平台依赖较小。公开的文件搜索接口支持更广的存储资源和时间条件，需要核实检索范围与文档 ACL。DWS 现有单账号正例仍可用于对照，服务端启用需要独立授权和运行隔离。用测试安装分别验证范围、标识、撤销和结果来源后确定 V2-014，当前仍为 Pending。[候选记录](../evidence/E-008/retrieval.md)

E-004 OAuth 回调区分上游暂不可用与主体或 state 拒绝。授权码在上游失败后可能已消耗，使用固定提示引导重新发起授权，不自动重放。注册的回调路径与应用路由精确一致，避免部署成功后实际回调落到 404。公网反代及回调登记继续按实际环境验证。

E-010 采用主日历视图接口作为只读候选。普通日程列表对未来循环实例的覆盖不同，主日历视图支持按查询区间展开循环实例。保留服务端绑定的日历标识，真实委托及主日历覆盖通过测试后才考虑启用。忙闲依赖独立权限与范围验证。[钉钉查询日程视图](https://s.apifox.cn/apidoc/docs-site/467052/api-141374914)

E-011 复用 PostgreSQL 事务与租约实现单任务单次写入。派发登记先提交，故障时宁可留待回查，也不给第二次自动发送资格。当前账本保存计划摘要，具体写入适配器和已验证的结果回查尚待实现。首个单步骤写入闭环后再评估多步骤或同任务修订需求。

E-011 增加 VERIFYING 和 VERIFIED 账本状态。回执只提供定位线索，读回复核确认后的计划摘要与资源标识。丢失回执时没有可信定位线索，保持 UNKNOWN 并拒绝自动派发。真实提供方需验证能否准确归一化字段及取回资源。测试环境写入 0014 结果后，不直接降级到不支持这些状态的 schema。
