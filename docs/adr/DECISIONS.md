# Eureka V2.0 架构决策记录

**E-OPS-001 · agent-loop 本地集成（2026-12-23）** 以 5cfb23a 为业务基线。仅移植 3811b4c..849339f 和 c14ba22..f52ac83 两段运维改动。保持原生 Markdown、群聊署名、问候路由、卡片与回调行为。采集复用同一份渲染结果。0069_merge_ops_heads 汇合旧记录恢复和运维两条迁移历史，保留已有版本号与业务数据。成功的运行时问候和能力咨询可凭路由事件分类，无需帮助卡。未成功的普通回复不因此改成成功。此决定仅覆盖本地合并，部署和企业访问配置另行验证。

**E-OPS-001 问候和能力咨询不计失败（Accepted）** 沿用业务已有的短句精确匹配规则，拆分问候和能力介绍。Worker 仅向现有采集队列发送阶段及受控原因码。报表结合实际帮助卡、任务状态和分支证据校正统计，保留原始任务、投递和人工评价。不能仅凭 Unsupported 归类。历史补标只对有审计的未过期帮助卡问题执行。没有证据时保留原因待确认。模型、工具异常事件只有结合任务终态才归类为任务失败。

**E-OPS-001 失败诊断（Conditional，Alpha）** 通过运维只读视图按安装和任务关联已提交的失败状态、允许展示的结果码和最近投递状态。只对 OA 接口补充诊断。相同帮助卡可由成功和失败路径发送，不按模板猜测原因。正文保持独立审计，帮助引导与未选出工具共用 Unsupported 时保留不确定性。

**E-OPS-001 消息与后续任务（Conditional，Alpha）** 以最早留存的请求事件对应的受理时间估算采集起点。将模型输入与改时、选项、重置、自动续办分别计数。只在私聊写入命令、派生事件键、父链路和收件人相符时将提交的卡片或文本归属父任务。投递状态和正文独立保留，不能用状态补写历史正文。按实际部署的 Python 源文件生成执行版本，镜像配置摘要单独留作核对。旧上报值不能证明实际代码版本。

**E-OPS-001 对话检索与团队评价（Conditional，Alpha）** 复用已授权 OA 入口和采集证据。搜索在服务端对每批留存的问答先记审计再解密，不建明文索引。会话键只表示用户与会话相同，不作为任务承接依据。评价按安装和任务共享，携带当前修订号追加记录，冲突拒绝覆盖，操作人由会话绑定。备注加密，统计角色仅可读结构化评分。采集缺失与任务失败分开显示。人工评价不直接作为基准分数。

**E-OPS-001 用户姓名（Conditional）** 仅 Alpha 独立 OA 服务在鉴权后，用采集端同一租户、安装和用户标识算法匹配当前白名单。仅对当页命中者查钉钉，返回员工标识一致才展示姓名。姓名仅在进程内缓存 15 分钟，移出名单后不再使用缓存。名单外、目录异常和内部 Basic 入口均仅显示编号。独立服务只新增标识密钥引用，不授予业务库读取或事件写入权限。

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
| V2-012 | 已替代：启动期工作日排期 | 2026-12-12 起按 WBS R1–R5 的证据门槛推进，历史日期仅供追溯 |
| V2-013 | Deferred：全量办公索引、通用 MCP Registry、长期记忆 | 有明确需求、ACL 同步与合规条件后专项评审 |

### 混合运行时与渐进迁移（2026-12-12）

负责人明确采用目标驱动的混合 Runtime 方向。内部 Function 是准入后的执行接口，MCP 按能力接入，Skill 提供任务知识。具体 State、Decision、Observation 和 Handler 契约为 Proposed，待 R2 正常入口与恢复验证后复评。复用现有 Worker、Gateway、检查点及操作账本。维持所有场景专用分派会提高接入成本；一次性迁移会增加在途任务回归面。采用单路径试点，先比较固定与动态的同题效果，质量未改善时保留固定路径。V2-007 继续 Pending，本次不新增框架依赖。[设计](../architecture.md) · [验收门槛](../WBS.md)

R2 首个本地切片复用原检查点记录固定的工具 ID 与已校验入参。新代码仍读取旧 tool_calls 记录，并按现有主体、范围和工作区校验。旧 Worker 只理解旧响应格式，发布前需验证在途任务的版本切换与回滚，当前尚无部署证据。

R2 有界读循环由状态、决策和观察驱动，经请求可用 Handler 集合分派。领域适配器继续校验授权、范围并持久化检查点。先沿用群搜索已有三种策略和预算，使用一个独立模拟 Handler 验证运行器可以组合工具。真实跨工具能力取决于后续文档 Handler 与统一决策接口，维持 Proposed。

R2 组合续步按本轮准入的只读契约严格绑定解析结果的工具 ID。文档和通讯录 Handler 提供各自的观察字段，Context Builder 同时为模型输入和恢复绑定提供同一份事实。写入 Planner 保留已有的显式转换，例如单项日历批量提议转为单条提议。

统一续步通过 DecisionContext 接收获准的最小观察和候选工具，领域适配器持有范围校验，模型响应仍由通用适配器解析。现有场景维持两步，跨域试点评测可显式申请第三步并要求先前决策入库。预算扩展没有开启跨域工具，也不扩大模型内容准入。

R3 合成候选增加默认关闭的 composedReadEnabled，由配置确认模型可处理获准群摘录和文档候选标题。原群、员工、文档工作区及节点权限由服务端持有。正文摘要当前是带来源的原文摘录。组合回复进入原文档 Outbox，投递需同时满足群消息名单与文档节点权限。旧代码遇组合密文会拒绝解析扩展字段，发布前仍需验证旧 Worker 对在途新步骤的切换。

组合切片用 PostgreSQL 证明已完成的正文观察可跨 Worker 续办，已派发但无结果的查询不重复派发。现版 Worker 关闭组合开关后可恢复到原群读路径，工作区改变时拒绝复用文档决策。此证据覆盖当前二进制的开关回退，旧版本镜像的兼容性仍待发布验证。

R3 合成配对中，固定跨工具与三步动态均办成 3/4、正确收尾 2/2，整套六题各用 6 与 15 次模型调用。证据比对扩展使 H01 正确指出冲突，办成增至 4/4，整套用 18 次模型调用。日历与待办的历史基线中固定流程与限界 Loop 的通过数相同。R4 维持日历与待办的固定执行路径，待同授权范围的真实配对达到质量、时延和成本门槛后再决定动态迁移。群→文档真机组合按负责人安排暂缓，原验收门槛保留。[对照证据](../evidence/E-005/comparison-cases.md)

证据比对扩展采用独立且默认关闭的开关，允许在三次读取后调用一次模型报告冲突。模型提供短原文，程序校验其分别存在于两份已核准观察，再按固定表达说明矛盾。该检查无法验证真实模型对原文语义的判断，部署前按独立预算评估准确率与额外成本。

组合续步从原委托的加密检查点累计供应商报告的输入 Token。已达上限或用量缺失时停止续步，跨限返回不执行提案。现有两步路径与规则决定保留原行为。供应商响应后才报告 Token，因此本机制约束后续执行与追加请求，无法回溯限制当前请求在提供方已计费的量。

以文档优先用例验证 Handler 复用。组合与证据比对同时开启才允许文档片段进入模型用于下一步判断；通讯录仅用正文中同一行有据的姓名、工号核验，工号不发给通讯录。文档 Outbox 组合字段受原委托、文档 ACL 和通讯录名单约束。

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

E-002 含数据库迁移的新版发布使用同一不可变镜像依次执行前向迁移和运行角色授权，再升级应用。2026-12-02 的测试环境故障表明，API 探针通过时 Worker 仍可能因缺表退出。发布复核同时检查 Worker rollout、启动日志与回复队列。运行角色仍只持有既定表级权限，应用回滚保留兼容的前向迁移。详见 [研发与部署流程](../../DEVELOP.md)。

首个进程按建议采用 FastAPI、Uvicorn 与 uv 锁文件。相较标准库 HTTP 服务，引入 ASGI 依赖需要持续更新并随镜像发布，可复用在随后需要输入校验的回调路由。镜像构建上下文仅允许锁文件、项目元数据和 src；Helm 按 digest 渲染。现有 Eureka 私聊可达，V2 采用独立 release，暂只部署有实现的 API 进程。待远端回归核实后再评估部署验收。

E-003 采用 Alembic 管理 PostgreSQL 迁移，SQLAlchemy 提供迁移连接，psycopg 执行收件事务。SQLite 难以复现 PostgreSQL 的并发冲突与锁语义；独立 integration 组的临时 PostgreSQL 增加测试下载成本，换取同引擎事务与回滚证据。此轮结果不涉及队列租约和吞吐，V2-009 继续保留 Proposed。

E-003 本地采用官方 dingtalk-stream 0.24.3 作为连接适配器，复用 SDK 的帧解析、ACK 构造与重连，自行实现协议会增加兼容成本。官方 SDK 可能将连接信息或帧内容写入日志，入口为传输客户端配置只输出级别的 formatter；真实连接、负载与重连行为仍待集群验证。对照[官方 SDK](https://github.com/open-dingtalk/dingtalk-stream-sdk-python)及本地锁定包的 handlers.py、stream.py 核对 ACK 契约，未把上游 main 的实现推定为已发布版本。

E-003 回复采用机器人应用凭证及固定 OpenAPI 路径，只发送经受信事件确定目标的公开帮助模板。复用已随 Stream SDK 安装的 requests，并声明直接依赖。事务先持久化 SENDING，再执行有界网络请求；进程异常可能使尚未实际发出的回复停留在 UNKNOWN，这个代价小于重复发布。受理回执与送达分开；[官方机器人 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/robot_1_0/Dingtalk.php)同时提供发送与查询方法，具体回查语义须核验。

E-003 将目标收件人已读作为私聊送达的充分证据；群内出现一名已读成员即可验证消息到达该群。当前 SDK 仅提供 sendStatus 示例且单聊与群聊示例拼写不同，无法据此认定枚举和终端送达语义。请求绑定 processQueryKey；回查只持久化判定及次数，不保留读者名单。[单聊已读字段](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/robot_1_0/Models/BatchOTOQueryResponseBody/messageReadInfoList.php) · [群聊回查字段](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/robot_1_0/Models/OrgGroupQueryResponseBody.php)

E-004 先用安装行锁串行化低频授权生命周期变更，避免撤销与旧回调竞争；相比每用户锁，实现较简单，同安装下不同员工的授权会短暂竞争。只在短数据库事务内处理绑定和任务恢复，网络换码应置于事务之外。数据库仅接受 UUID 凭证引用，实际安全存储及刷新方案待联调。

2026-12-10 E-004/C04 将个人授权的两小时闲置时间独立于钉钉令牌有效期。浏览器授权成功后开始计时，窗口内新受理的本人办公请求或有效写入确认延长窗口。消息去重、身份绑定与窗口更新在同一短事务内完成。模型调用、任务重试、回执和 OAuth 换票都无法延长窗口。相比直接以钉钉令牌到期时间作为本地窗口，独立截止时间支持窗口内活动并避免换票恢复旧授权。所有凭证读取、令牌写回和写入派发检查本地截止时间，Worker 依现有周期清理已失效的授权与密文。迁移 0037 将缺少可信活动记录的旧授权视作已失效，上线后须由本人重新授权。钉钉平台级撤权独立验收。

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

E-006/E-010/E-011/E-012 将模型可见的工具定义和参数解析按通讯录、日历、待办放在 src/eureka/tools，各工具在同一模块声明描述、Schema 和解析器。ChatPlanner 负责按试点准入组装工具、调用模型及校验返回格式，ToolProposal 负责向 Worker 传递校验结果。业务授权、确认、派发与回查沿用现有 Gateway 和任务链路。工具调整先用合成响应核对模型请求和提议结果，再按原有准入要求做真人联调。V2-007 保持 Pending。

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

E-011 日程创建适配器先验证本人单日历上无其他参与人的定时日程。请求与回查均按同一绑定调用固定官方路径，回查独立核对 ID、日期时间、时区、标题和可见参与人。范围扩大到会议邀请前需核对参与人、通知及分页，平台幂等和真实回执行为继续待验。

E-011 把已核验日程的任务终态和私聊 Outbox 按现有任务模型原子提交。单独保存的投递状态允许独立核对送达，避免消息投递失败触发重新创建。初次固定回复保留成功结论与来源，详细参数展示与 UNKNOWN 通知待业务入口验收。

E-011 将确认参数密文与摘要分开保存，复用凭证加密设施的独立用途绑定。无需常驻状态或外部缓存即可通过租约恢复。确认期限和密文最长 30 分钟的留存分开，超过确认期限的已受理结果仍可只读核验。没有回执或有效计划时保留已知状态，避免将重启当作重新授权。

E-011 Worker 将一次创建与限量读回拆开。可恢复的已接受写入最多自动读回三次，预算在请求前持久化，避免进程崩溃后重置。缺少可靠回执和核验失败的任务停留为 UNKNOWN，保留人工核验线索。真实入口依赖可信日历身份解析及试点授权。

E-010/E-011 复用 OAuth 的员工映射，取得与安装及当前凭证绑定的 unionId。主日历 ID 从具有显式 primary 类型的查询返回确定。读取日历元信息和读写日程使用各自权限证据。现有应用目录的授权记录不足以启用 V2 个人路径，继续要求独立试点联调。

E-011 用可审计的私聊文本确认建立首个交互契约，文本包含完整的本次无邀请日程要素。确认事件依赖既有可信 Stream 身份，一次性凭证的消费与排队同事务完成。后续卡片可以复用相同确认，不要求改动账本。可靠发送确认文案与实际业务入口仍待接入。

E-011 用原 Outbox 持久化确认提醒和终态回复，按模板区分投递记录，保留单任务一条终态的约束。直接发送文案会在 Worker 中断时丢失提醒，独立队列表则重复发送和回查逻辑。确认文案在短期密文域保存，发送前绑定原私聊员工和当前授权，发送失败且结果不明时沿用现有 UNKNOWN 规则。回滚日程入口先停用候选路径并核查待确认任务，数据库降级将移除确认投递记录，仅在隔离库演练。

E-011 以数据库时钟和既有 Worker 清理周期收尾未确认提议，避免停留在 WAITING_CONFIRMATION。接受确认与过期收尾锁定同一账本及任务，接受确认在更新时再次检查截止时间。保留 EXPIRED 账本可区分从未派发的提议和 UNKNOWN 写入。降级映射旧版账本状态为 WAITING，任务仍为 EXPIRED，密文和派发资格均已清除。

E-011 试点先用固定私聊命令和服务端指定员工验证关键链路。固定参数便于逐项核对时区和资源范围，且避免把未经许可的日程内容发送模型。自然语言能降低录入成本，需继续验证时间消歧和确认文案。提议输入使用单独密文用途并与 Inbox 原子提交，有效提议转换为原任务上的确认账本，期限为五分钟。默认运行配置尚未接入候选入口。

E-011 通过默认关闭的部署开关和单员工配置接入固定日程 Gateway。共享 OAuth 密钥会让 Stream 进程拥有个人 Token 的解密能力。为此独立配置日程密钥，Bot 和 Worker 共享的密钥只用于加密提议、确认计划和提醒。OAuth 密钥仍留在 API 与 Worker。回滚先关掉试点开关，再核查待确认和已派发的账本；不自动补发写请求。浏览器委托资料与通用登录资料对 scope 的表述有差异，现有个人资料参数按浏览器委托文档保留，不新增日历 scope，真实同意与委托验证继续设为试点前提。[浏览器委托流程](https://open-dingtalk.github.io/developerpedia/docs/develop/permission/token/browser/get_user_app_token_browser/)

E-011 将未提交和未知结果反馈作为原任务的唯一终态回复，复用现有 Outbox 的受理及回查。用户依据任务与账本状态判断是否先查日历，降低手工重复提交风险。固定文案不携带日程内容和个人标识；自动创建资格不因回复失败而恢复。数据库降级仅在隔离环境验证，降级遗失两类结果的投递记录。

E-012 分别验证企业集成待办列表、客户端个人列表和个人创建后的详情回查。企业 OpenAPI 的数据范围较窄，DWS 与 MCP 引入逐人授权和生命周期成本。先对固定详情接口做合成验证，真实个人列表与写入分别通过资源覆盖、委托身份、撤销和回查证据后再准入。个人创建契约未声明可注入 sourceId，不依据其他创建接口的字段自动重试。[候选证据](../evidence/E-012/todo-candidates.md)

E-012 私聊个人待办创建沿用现有任务租约、计划摘要、一次性确认、派发记录和结果 Outbox。候选采用个人委托、本人唯一执行人和固定请求路径。应用凭证创建或使用客户端手建待办列表均不能证明该写入已按个人委托发生。已知 taskId 才能核对标题和参与人范围，缺回执保持未知，不自动重发。迁移降级只用于无待办历史的临时库，存在新任务时应用回滚保留数据库记录。[个人创建](https://dingtalk.apifox.cn/api-141426946) · [详情回查](https://dingtalk.apifox.cn/api-9093534)

E-012 复用租约和延迟队列恢复个人待办读回。只有已登记回执才消耗持久化回查预算，提交超时无法可靠定位时直接终止等待。回查耗尽后任务状态为 UNKNOWN，账本保留已有回执。结果通知与任务终态同事务提交，投递独立复核原私聊主体。回滚应用保留任务与账本，数据库降级仅在临时库演练。

E-012 复用日程的短期确认密文设施和私聊 Outbox。保留现有物理表名以兼容应用回滚，两类确认通过业务事件、工具标识、提示模板和加密用途区分。待办试点使用独立开关、员工和载荷密钥，现有 OAuth 凭证只由 API 与 Worker 解密。第一版固定命令仅承载标题与本人唯一执行人，真实准入按测试安装和获准待办资源验证。

E-002/E-013 将已验证的 0024 前向部署到独立 V2 测试库，再以只读 Job 核验版本、安装数和新密文表权限。应用发布与数据库回滚继续分离。现有 API-only 工作负载可以回到 revision 10；待独立钉钉安装和回调就绪后，按 E-003/E-004 单独启用并验收。

E-003 首次 V2 真实联调只启用 Stream、Inbox 和公开帮助回复，允许在 OAuth 导入前独立验收链路。独立安装无需中断旧业务。复用同一钉钉应用进行短时联调须在明确窗口内保持单消费者，回滚顺序与接管顺序相反。现有证据尚不足以将客户端消息归因到 V2。

E-003 用户批准将已退役旧服务所用的 Eureka 测试机器人接入 V2。复用现有应用凭证，使用独立 V2 安装记录及数据库运行账号，维持一个 Stream 消费者。revision 12 已用实际客户端回复与服务端受理回执验证私聊；OAuth 与写入试点保持关闭，群聊仍按单独证据验收。

C02 首版使用固定群流程。公开发布以受信的原群 ID、显式群准入和同群来源为前提。历史和搜索继续使用请求人的当前委托。引用及摘要按有限证据处理。个人任务在访问业务数据前转给原提问者，继续凭据绑定员工和安装，十分钟失效。

E-004 回调优先复用现有 Eureka TLS 边缘代理及精确路径。只将回调转发至 V2 API，关闭该路径的访问日志，避免授权码和 state 进入日志。替代方案是新建独立边缘入口，需要额外 DNS、证书及端口配置。当前 Eureka 边缘代理位于 default，变更需与已批准的 eureka-dev 工作负载范围分别确认。实际路由及登记完成前保持 V2 OAuth 关闭。

E-004 开发平台应用已与 V2 实际安装匹配。钉钉安全配置命令更新的是整组重定向 URL，应用详情没有白名单字段。新增回调前必须取得现有列表并保留有效登记，或在用户批准下明确替换范围。对公网回调还需确认访问日志和错误日志均不会留下授权查询参数。

E-014 在独立 PostgreSQL 用真实进程终止验证提交后的账本行为。用例在固定检查点通过进程间信号同步，父进程在看到派发或回执已提交后强制终止 Worker，避免依赖不稳定的延时来触发故障。只提前测试租约到期，真实钉钉 HTTP 和 Kubernetes Pod 终止仍待分别验证。

E-004 精确回调路由候选使用已实测可解析的 V2 Kubernetes Service DNS 名，不使用临时 Pod IP。关闭该路径的访问和错误日志，关闭上游自动重试，降低授权参数记录及授权码重复交换的风险。临时配置的 Nginx 检查与 ConfigMap 服务端预检通过，保留获准后再应用和验证公网响应的顺序。

E-015 备份先恢复到隔离数据库，恢复库中的安装默认由管理员停用后才接入运行角色。时间点恢复可能重现外部副作用发生前的任务状态，账本回退本身不能证明钉钉侧未执行。应先核对回执或人工处置未决写入，再批准消费者接管。此次归档和恢复只使用合成数据。[恢复演练](../evidence/E-015/restore-rehearsal.md)

E-008 在搜索结果之外以相同员工委托读取节点详情和角色。逐条读取会增加请求量，但提供节点归属和员工权限的单独证据，便于在 A/B 联调逐项核对。批量路径可在实际响应契约和限流验证后评估。目前只承认有官方示例的 READER；覆盖无法判定时返回部分结果。

E-008 知识库候选优先用于一名获准员工和管理员指定的知识库。试点只查一页并最多读取四条节点详情，覆盖不足显式返回部分结果。该限制使首轮试点请求量可核对；扩大召回前以真实样本比较追加分页、批量核权和独立角色适用范围。

E-008 私聊试点用固定命令和既有 Inbox、Job 与 Outbox 接入 Gateway。查询词和待发结果集中在独立短期密文表，回复加密绑定员工、任务和获准知识库，发送时再核对原凭证。试点只显示已核验标题和节点标识，链接及文档正文待真环境验证后决定。日历和待办仍使用各自独立试点配置。

E-004 自助撤权沿用私聊 Stream、Task 和 Outbox。与单独的网页或管理员接口相比，沿用用户已在使用的机器人入口，免于引入新的身份会话。与收件时同步删除相比，持久任务可在 Worker 恢复后重试，代价是收件与撤权生效之间存在排队时间。Worker 优先领取撤权，通过安装锁与授权回调串行化，撤权与回执入队同时提交。回执只确认 Eureka 当前安装中的委托已清除。钉钉平台级撤权仍需核实官方契约和真实响应。由项目开发者实施，试点负责人在已登记的公网回调上完成真实验收。

E-014 将三段队列操作分开计时，复用迁移隔离 Job 和真实运行角色，并以模拟发送端注入不明结果。相比单测的精确边界验证，批量并发可以发现任务丢失、错投和重复派发，但实际钉钉传输、限流和持续负载需独立复测。两轮远端出站时延差异较大，现有证据不足以调整队列架构或新增中间件，V2-009 保持 Proposed。实际并发规模明确后再设验收阈值。[并发基线](../evidence/E-014/queue-load.md)

E-008 文档 Outbox 发出前再次读取节点权限，使用原委托和原知识库。当前沿用已有发送事务与有界节点预算，代价是额外 OpenAPI 调用和发送事务内等待。旧文本载荷随短期有效期退场。若后续观察到慢查询影响撤权，再按架构审查 P1-2 处理持锁时间。

E-012/V2-006 针对 OpenAPI `org/tasks/query` 无法覆盖客户端手建个人待办及 `/personalTasks` 待办的缺口，实测钉钉官方 OAuth 2.1 待办 MCP（`mcp-gw.dingtalk.com/oauth/server/todo`）支持逐用户 PKCE 授权与 `refresh_token`，且 `get_user_todos_in_current_org` 可只读覆盖当前组织内的个人待办。本轮以默认关闭的独立通道仅将其接入 Tool Gateway 只读待办列表查询，使用独立加密密钥（Bot 不持有）并与 `/revoke` 联动清除；待办创建、确认与回查继续由既有个人 OpenAPI 账本路径承担。鉴于元数据暂未公布 `revocation_endpoint`，平台级撤权与 A/B 隔离仍待实测，V2-006 保持 Conditional。

2026-12-04 E-004/E-012 补充候选证据。alpha 单员工用既有 `/authorize` 所产生的同一枚委托凭证通过 OpenAPI 本人核验、CLI 准入和 DWS MCP 的本人资料及待办只读请求。复用 E-004 委托有望省掉第二次员工授权。还需按工具核对权限与资源范围，并验证 A/B 隔离、续期、撤权与 Tool Gateway 接入，V2-006 保持 Conditional。证据见 [WBS](../WBS.md#2026-12-04-e-004e-012-浏览器-oauth-凭证复用-poc)。

2026-12-04 E-004/E-012 补充令牌生命周期证据。钉钉浏览器 OAuth Refresh Token 续期已在 alpha 通过，续期后新 Access Token 继续通过 CLI 准入并可读本人待办。A/B 交替调用、交叉 Token 拒绝和仅撤权 A 已在真实凭证库及合成 MCP 下验证。真实 A/B、平台级撤权、Eureka 续期持久化和并发语义待验，V2-006 保持 Conditional。证据见 [WBS](../WBS.md#2026-12-04-e-004e-012-浏览器-oauth-续期实测)。

2026-12-04 E-004/E-012/V2-006 正式接入直调 DWS MCP 通道（方案 A，不保留本地 DWS CLI 子进程方案）。复用现有 E-004 浏览器 `/authorize` 个人委托凭证，新增迁移 `0032_delegated_refresh_tokens` 持久化加密 `refresh_token`（独立 AES-GCM 用途域）与安装锁内原子续期（防止与 `/revoke` 竞态复活）；以静态白名单和 `https://*.dingtalk.com` 域名约束封装通用 `DwsMcpClient`（每次调用经 `/cli/cliAuthEnabled` 与通讯录 MCP `get_current_user_profile` 核验组织及本人身份后才访问业务 MCP），首个接入只读待办并挂接默认关闭的 Helm 开关 `dwsMcp.enabled`（仅注入 Worker）。相比维护每用户隔离 CLI 目录与凭证空间，HTTP 直调消除了子进程与本地状态清理风险并便于扩展后续 MCP 工具；需持续跟进上游 DWS MCP 路由与返回契约，且远端真机双员工与平台级撤权仍待验收，V2-006 保持 Conditional。

E-011/C03 通用互动卡片确认选用钉钉 `StandardCard`（`POST /v1.0/im/v1.0/robot/interactiveCards/send` 与 `PUT /v1.0/im/robots/interactiveCards`）而非 `createAndDeliver`（实测返回 403 缺 `Card.Instance.Write` 权限），实现零新增应用权限、零卡片搭建平台模板即可提供私聊「确认执行 / 取消」按钮与原地状态刷新，并关闭卡片转发（`enableForward=false`）。每张待确认卡片在发送前持久化独立 256 位随机回调令牌摘要与 AES-GCM 加密上下文（`eureka_secrets.confirmation_cards`），公网回调校验令牌、`corpId`、`userId`、`cardBizId/outTrackId`、`plan_hash`、`confirmation_hash` 与当前个人授权后才原子推进账本（`WAITING -> CONFIRMED/CANCELLED/EXPIRED`），拒绝跨主体和重复点击；所有后续写入能力复用同一 `ConfirmationCardSpec` 契约，且在卡片发送失败或关闭开关时自动降级回文本确认。

E-011/C03 由原有终态 Outbox 用操作 ID 更新确认卡片。回调和终态投递共用卡片行锁，回调遇到已结束的写任务时跳过进度刷新。原卡片不可用或更新明确被拒绝时沿用文本回执，更新结果不明时记录 Outbox `UNKNOWN`，避免重复通知。钉钉接受更新表示投递已受理。

E-011/C03 批量操作（批量创建、修改、取消）在具备 `Card.Instance.Write` 权限时选用钉钉新版互动卡片（`POST /v1.0/card/instances/createAndDeliver` + `PUT /v1.0/card/instances`）配合公有内置表单模板 `c2a6355b-9724-4f7e-9653-d33fcb3311bb.schema` 的 `MULTI_CHECKBOX_GROUP` 原生复选框与 Stream 卡片回调（`/v1.0/card/instances/callback`），替代在旧版 `StandardCard` 上模拟每次勾选一次网络往返的按钮方案。卡片禁用转发（`supportForward=false`），服务端按 `corpId`、`userId`、`outTrackId` 与当前个人委托核验身份，持久化单次派发围栏（`CONFIRMED -> RUNNING` 提交先于外部写入，崩溃恢复转 `UNKNOWN` 不盲目重试），每条执行独立做 `GET` 回查并原地刷新卡片汇总；批量创建默认全选、批量修改/取消默认不选，单次有界上限 10 条，开关 `formCard.enabled` 默认关闭并在失败时降级为文本清单。

2026-12-07 E-007/C05/V2-006 通讯录找人选用 DWS 通讯录 MCP（`search_user_by_key_word` + `get_user_info_by_user_ids`）而非 OpenAPI `SearchUser`。实测 `alpha-eureka-dev` 员工个人委托调用 `POST /v1.0/contact/users/search` 返回 `HTTP 403 AccessTokenPermissionDenied`；复用既有 `DEFAULT_CONTACT_MCP_URL` 与 E-004 委托续期链路，在 `check_cli_admission` 和 `get_current_user_profile` 核验组织及本人身份后批量拉取受组织可见性控制的同事姓名与部门（上限 10 条，超出显式返回 `partial`，过滤不可见占位对象与手机号/邮箱等 PII），直接接入共享 `EntitySource`/`resolve_entities()` 消歧与迁移 `0033_contact_read_reply` 短期加密私聊回复。远端部署与真实双员工 A/B 可见性隔离待验收，V2-006 保持 Conditional，C05 保持 `UNVERIFIED`。

2026-12-07 E-010/E-011/C12+C13 多人会议邀请复用 C05 通讯录找人（确定本组织可见同事 `staffId`）、通用原生多选表单卡（迁移 `0034_meeting_attendee_selection` 扩展 `batch_selections.kind='meeting_attendees'` 承接重名/多候选二次选择）与通用 `StandardCard` 确认卡。仅对已通过 C05 可见性校验的同事用应用凭证调用实测通过的 `POST /topapi/v2/user/get` 映射 `unionId`（避免模型猜测或越权映射任意 ID）；忙闲调用 `POST /v1.0/calendar/users/{unionId}/querySchedule`，在当前应用缺少 `Calendar.EventSchedule.Read`（实测 403）或单人报错/服务异常时在确认卡如实提示未能核验忙闲，绝不伪造空闲；创建后由 `verify_calendar_write()` 独立 `GET` 严格比对全部受邀参会人 `unionId` 集合（缺任一人保持 `VERIFYING` 不标成功），核验通过后原位刷新确认卡。真机双员工拉会与开通忙闲权限后的实测待完成，C12/C13 保持 `UNVERIFIED`。

2026-12-07 E-007/C06/V2-006 增加默认关闭的 DWS IM 群搜索试点。`search_groups` 采用已验证的 `groupType=INTERNAL` 与 E-004 个人委托，前置检查组织 CLI 准入和钉钉返回的员工身份，分页前后校验委托。群结果还须有与当前租户匹配的 `corpId`。Gateway 保留 `openConversationId` 作为内部候选标识，单聊只展示群名与人数。响应不完整时标记 `partial`。OpenAPI 候选仍待个人委托和成员可见性验证。V2-006 保持 Conditional，C06 保持 `UNVERIFIED`。[脱敏证据](../evidence/E-007/c06-group-search.md)

2026-12-08 E-011/C13 在现有单条确认和批量选择中接入组织者改期、取消非重复多人会议。以经过核验的本人主日历为范围，将会议原状态与参会人集合的摘要绑定至确认草稿。执行前核对快照，改期提交部分字段并按原参会人集合与新时间回查，取消以组织者身份调用并核对取消状态。确认卡标明参会人数，取消文案说明钉钉会通知参会人。真实写入和参会人客户端送达仍待获准测试，C13 保持 `UNVERIFIED`。[钉钉修改日程](https://s.apifox.cn/apidoc/docs-site/467052/api-9093542) · [钉钉删除日程](https://s.apifox.cn/apidoc/docs-site/467052/api-9093541)

2026-12-08 E-008/C08 消息定位检索基于实测通过的 DWS IM Messages MCP `search_messages_by_keyword` 实现，向模型收敛为单个高内聚只读工具 `search_group_messages`（支持关键词必填 + 可选群名经 C06 消歧 + 可选发件人过滤 + 可选最长 30 天时间窗），同时将裸的 C07「列出最近群历史」工具（`read_group_messages`）从模型工具列表收起、仅保留为内部数据通道供后续 E-009 群聊总结与受控 Agent Loop 补充上下文，减少工具路由冲突并贴合真实「定位指定消息」需求。复用 `dwsMcp.groupMessagesEnabled` 开关、单卡 AI 原位回复与 `group_read_v1` Outbox 降级，零新数据库迁移；真机与 A/B 非成员实测完成前 C08 保持 `UNVERIFIED`。[脱敏证据](../evidence/E-008/c08-message-search.md)

2026-12-08 E-008/C09+C10/V2-006 文档搜索与正文读取选用钉钉官方 DWS Doc MCP（`https://mcp-gw.dingtalk.com/server/doc`）替代此前返回 `HTTP 403 AccessTokenPermissionDenied` 的个人委托 OpenAPI 节点方案。复用 E-004 个人委托与组织 CLI 准入（零新增 OpenAPI 权限），前置 `check_cli_admission` 与 `get_current_user_profile` 核验后，由 `search_documents`（C09）支持可选关键词/扩展名筛选与最近可见文档列表，由 `get_document_info` + `get_document_content(format="markdown")`（C10）在先核验 `nodeId` 与扩展名后读取 `adoc` 在线文档 Markdown 正文（多文档先澄清零正文调用，非 `adoc` 如多维表/文件夹诚实返回 `unsupported_type` 与经 `https://*.dingtalk.com` 校验的原文档链接；Gateway 正文预算 8,000 字供后续受控 Agent Loop 做文档总结，单聊卡片预览截断至前 1,500 字）。复用单卡 AI 原位回复与 `group_read_v1` Outbox 降级、独立默认关闭开关 `dwsMcp.docSearchEnabled`（仅注入 Worker），零新数据库迁移；真机单聊及真实 A/B 文档可见性隔离验收前 V2-006 保持 Conditional，C09/C10 保持 `UNVERIFIED`。[脱敏证据](../evidence/E-008/c09-c10-dws-docs.md)

2026-12-08 E-012/C16 将私聊「@ 我的消息」注册为独立只读工具 `list_my_mentions`，沿用 C07 目录曾发现的 DWS IM Messages MCP `search_at_me_message`，首游标 `"0"`。平台按经 E-004 复核的委托身份匹配提及，模型只可给群名与日期。复用 `dwsMcp.groupMessagesEnabled` 及 C08 的分页、加密私聊 Outbox、AI 卡片和撤权检查。官方 DWS `+at-me` 提供接口参考，Eureka 的查询逻辑由 Worker 内部实现。C16 的未读维度和真机正例仍待验，状态为 `UNVERIFIED`。 [DWS 源码](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/shortcut/smart/at_me.go)

2026-12-08 E-012/C16 补齐私聊「未读会话」只读工具 `list_unread_chats`（`workplace.messages.list_unread_chats`），直调 `SERVER_IM_MESSAGES` 的 `unread_message_conversation_list`（支持可选 `count` 上限 50 与 `excludeMuted` 排除免打扰），全程纯只读不标记已读/未读。实测 `alpha-eureka-dev` 返回 `conversations` 行含 `openConversationId`、`title`、`singleChat`、`unreadPoint`（红点标记 `0/1`）、`notificationOff` 与 `lastMsgCreateAt`；为保证如实呈现，仅在接口明确提供未读计数键时展示逐会话条数，绝不将 `unreadPoint` 伪造为未读条数，且不在回复中暴露 `openConversationId`。复用 `dwsMcp.groupMessagesEnabled`、单卡 AI 原位回复与 `group_read_v1` 加密 Outbox，零新迁移；真机与双员工 A/B 隔离验收前 C16 保持 `UNVERIFIED`。[DWS 源码](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/shortcut/smart/unread_chats.go)

2026-12-08 E-008/E-009 补齐消息批量取详情（`workplace.messages.mget` → `SERVER_IM/list_messages_by_ids`）与话题回复读取（`workplace.messages.thread_replies` → `SERVER_IM_MESSAGES/list_topic_replies`，支持由主消息 ID 自动解析 `threadId`）两条内部只读通道。两者与 C07 历史拉取一致，**不直接暴露为单步模型工具**，仅由受控 Agent Loop 在已定位消息或上下文后按需调用，用于补全 2,000 字完整正文、引用关系与话题最终结论，避免首轮路由噪声与模型猜测 ID。复用 `dwsMcp.groupMessagesEnabled`、CLI 准入、本人身份与每步撤权检查，跨会话行与非请求 ID 均失败关闭或丢弃，零新数据库迁移。[mget 参考](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/shortcut/chat/messages_mget.go) · [thread-replies 参考](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/shortcut/smart/thread_replies.go)

2026-12-08 E-008/C09+C10 文档侧沿用「对外工具零膨胀 + 对内补齐通道」策略：在现有 `SERVER_DOC` 上实测通过 `get_recent_list`、URL 直传 `get_document_info`/`get_document_content`、`format="jsonml"` 分层 `scope`（`outline`/`section`/`range`）、`list_nodes`、`list_doc_versions` 与 `list_permission`。模型侧仍只保持 `search_my_docs`（无词查询自动切至 `get_recent_list` 区分 `visited`/`edited`）与 `read_my_doc_content`（支持 `https://*.dingtalk.com` 链接直读跳过搜索 + 可选文档内确定性 `keyword` 片段提取）；`outline`/`section` 分层读与目录/版本/权限仅作为内部 Tool Gateway 通道留给后续受控 Agent Loop，零新权限、零新迁移。C09/C10 保持 `UNVERIFIED`。[脱敏证据](../evidence/E-008/c09-c10-dws-docs.md)

2026-12-08 E-008/C10 为支持钉盘常见 PDF / Word（`.docx`）/ TXT / Markdown 文件正文读取与文档内检索，在现有 `SERVER_DOC` 实测通过 `download_file` 后引入纯 Python 轻依赖 `pypdf>=5,<7`（无 C 扩展、不写磁盘，兼容 K8s `readOnlyRootFilesystem: true` 与 `USER 65532`；`.docx`/`.txt`/`.md` 仅用 Python 标准库）。针对 Worker `192Mi` 内存上限实施硬护栏：单文件流式下载上限 `8 MB`、`fileSize` 预检超限直接拒绝、PDF 最多解析 `80` 页且达到字符预算即停、`.docx` 限制 `word/document.xml` 解压体积 `≤ 8 MB`，超大文件与扫描版图片 PDF 分别诚实返回 `file_too_large` 与 `empty_text`。C10 保持 `UNVERIFIED`。

2026-12-09 E-012/C15/V2-006 完成待办写操作闭环并实施同域聚合控量：在 `alpha-eureka-dev` 只读实测 `SERVER_TODO`（29 个工具）确认 `update_todo_done_status`（`isDone` 为字符串 `"true"/"false"`）、`update_todo_task`（包裹 `TodoUpdateRequest`）、`delete_todo` 与 `get_todo_detail`（返回完整 `todoDetailModel`，非法 ID 返回 `bad taskId`；`query_todo_detail` 返回空对象不采用），均复用 E-004 委托与 CLI 准入（零新增 OpenAPI 权限）。为避免单步工具路由稀释，待办域仅维持 3 个顶层工具：`list_my_todos`（读）、原地升级 `propose_my_todo`（兼容单条 `subject` 与 `formCard` 2–10 条 `items` 批量创建，工具数 `+0`）、新增唯一聚合工具 `manage_my_todos`（通过 `action` 统一承接 `complete`/`reopen`/`update`/`delete` 单条与批量操作，工具数 `+1`）。执行侧统一接入既有单条 `StandardCard` 确认卡与原生多选表单卡（新增迁移 `0036_todo_batch_selections` 扩展 `batch_selections.kind` 并按域隔离 `todo_pilot.cipher` 与 `calendar_pilot.cipher`，支持仅启用待办试点独立运行），前置拦截外部系统集成待办（如 `HRM`）与多人协作待办的修改/删除，每次写入后独立调用 `get_todo_detail` 回查并在原卡片原位刷新对应终态文案。远端迁移部署与真机单聊验收前 C15 保持 `UNVERIFIED`，V2-006 保持 Conditional。

2026-12-09 E-006/E-011/E-012 顶层工具面 P0+P1 收敛与写操作 Prompt 范式统一：为降低单步路由干扰并缩短系统提示词，将全功能开启时的顶层暴露工具从 **16 个压缩至 12 个**：(1) 日程写操作由 4 个合并为与待办完全对称的 2 个——批量创建并入 `propose_my_calendar_event`（互斥 `events` 数组），改期与取消合并为 `manage_my_calendar_events`（`action: "update"|"cancel"`），内部仍映射既有 `ToolProposal` 与确认/批量链路；(2) `check_my_directory_permission` 仅在无其他办公工具启用时作为诊断兜底暴露，常规模式由固定命令 `/whoami` 承担；(3) `list_my_mentions` 与 `list_unread_chats` 合并为 `check_my_chat_inbox`（`kind: "mentions"|"unread"`，严格互斥参数校验）；(4) `ChatPlanner` 系统提示词统一为对称的 `list_* / propose_* / manage_*` 范式，字符数降至 `< 1,100`。无数据库迁移，待与 C15 一并部署后用真实模型与真机复测路由准确率。

2026-12-09 E-007/E-008/C02+C13/V2-006 群详情/成员读取与全群拉会复用 `SERVER_IM_MESSAGES`（`get_conversation_info`、`get_group_members`）与 `SERVER_CONTACT`（`get_user_id_by_open_dingtalk_id`、`get_user_info_by_user_ids`），全程基于请求员工 E-004 个人委托与既有 `dwsMcp.groupMessagesEnabled` 开关，零新增 OpenAPI 权限与数据库迁移。为维持单步 Planner 12 工具面不膨胀，群详情读取通过 `search_visible_groups(include_details=true)` 承接，按群全员拉会通过 `propose_my_calendar_event(attendee_group_name=...)` 承接，受控 Agent Loop 另注册 `read_group_detail`。群聊 `@Eureka` 发起全群拉会坚持群内不读个人数据、不露忙闲与确认卡，转入私聊后以服务端可信的原始群 `openConversationId` 解析全群非本人成员、核验同组织身份与 `MAX_ATTENDEES`（10 人）上限（成员列表不完整、超上限或存在无法映射成员时失败关闭、拒绝静默遗漏），随后接入既有 C12 忙闲查询与 C03 `StandardCard` 人工确认卡、单次派发账本和独立 GET 回查。真机群聊与双员工 A/B 验收前 C02/C06/C13 保持 `UNVERIFIED`，V2-006 保持 Conditional。[脱敏证据](../evidence/E-008/c06-group-details.md)

2026-12-09 E-003/E-008/C02+C08 群聊入口路由由堆叠业务正则重构为「确定性硬护栏 → 单次结构化 LLM 路由器 → 受控分发与极简保守兜底」3 层架构，并同步精简单聊 `direct_lookup_kind()` 仅保留显式前缀标签（`找群：` / `找同事：`）。Bot 层（Layer 1，不持有模型密钥与 DWS 权限）仅做空消息/超长拦截、`/continue`、PII/合规红线（`SENSITIVE`）与钉钉 `repliedMsg` 元数据提取；Worker 层（Layer 2）以单次多工具 Function Calling（`tool_choice="required"`、`parallel_tool_calls=False`）统一选路并填槽（`summarize_quote` 仅在存在 `repliedMsg` 时暴露、`summarize_group_history`、`search_group_messages` 承载 `GroupSearchSlots`、`read_group_detail`、`schedule_group_meeting` 同次抽取 `calendar_request`、`handoff_to_private` 显式区分 `current_group`/`personal`）；Layer 3 按结果分发并在 LLM 不可用时仅走 10 行保守兜底（有引用且含「总结」走 `quote`，否则诚实提示重试、绝不猜测写操作）。群内直出默认对所有群开放（`ALL_PUBLIC_GROUPS="*"`），省略时间词默认北京时间本周一 00:00 至当前，个人请求/全群拉会确认卡/敏感词仍强制转私聊，且涉及本群的转私聊通过 `bound_private` 持续锁死原群 `openConversationId` 并过滤 `single_chat`。零新增依赖与迁移，真机复测通过前 C02/C08 维持 `UNVERIFIED`。


2026-12-10 E-003/E-004/E-007/E-008/C02/C04/C06–C08/C13。明确的本群主题查询可在模型误转私聊时按原群执行。公开回复继续要求群准入、本人委托与内容检查。搜索用 Stream、DWS 消息 ID 和规范化回显文本剔除触发消息。缺少有效委托时提供重授权指引。群名原词完整空查后，以更短的名字片段发现候选，再对完整群名执行忽略空格的匹配。全群拉会要求从完整群成员列表确认请求者当前仍在群内。入群前历史可见性仍由钉钉本人委托的读取范围决定。双员工真机验收前维持 UNVERIFIED，V2-006 保持 Conditional。[回归记录](../WBS.md#2026-12-10-e-003e-004e-007e-008-群搜回复群名空格与双员工权限回归)

2026-12-10 E-003/E-008/C02/C07/C08。在 DWS 消息读取层排除 Eureka 调用和 Eureka 自身回复，保留其他机器人的业务通知。显式引用使用既有按消息 ID 核验的路径。新增迁移 `0038_inbox_bot_identity`，在 Inbox 保留受信 Stream 回调绑定的机器人用户 ID，供检索匹配。过滤不改变授权、会话边界或分页推进。群允许直出时，普通查询被拒绝可在群内给出权限提示。双账号真机验收前保持 UNVERIFIED。

2026-12-10 E-003/E-008/C02/C08/C16。群 Bot 保持协议入口，Planner 通过固定理由支持群内澄清和已核验的私聊接续，Worker 在渲染后按真实高敏号码决定是否转给原发起人。普通本群主题与结构化实体可留群，群会话范围与本人委托仍由 Tool Gateway 固定。单侧日期统一按北京时间补齐并校验跨度。实体窄扫沿用同群、本人委托及既有消息过滤。既有待办和会议写入确认机制继续使用，真机验收待补。

2026-12-10 E-006。单聊模型任务独立收口只读结果的授权复查、渲染和清理，出站事务根据模板注册表调用投递处理器。写入继续通过原有提案交接与确认流程，确认卡回调绑定先于卡片发送提交。此次重构沿用单次 Planner 工具选择。

2026-12-11 E-006。单聊任务准备可信请求者、委托授权和工具准入条件。Planner 只接收工具可见性配置，校验后的工具提案按执行器注册表分发。个人授权核验显式注册，缺少执行器时返回不支持。执行器沿用 Tool Gateway 与原有写入确认，当前任务继续按单次 Planner 执行。

2026-12-11 E-008/C10/V2-006。按标题读文档时，仅自动读取当前搜索页范围内的唯一精确标题。标题包含、模糊分数及搜索兜底用于消歧。显式扩展名参与定位，标题保留版本号标点。首屏无精确标题时使用现有 DWS 游标最多多查一页，预算用尽时说明搜索覆盖范围。这样可降低读错文档的概率，代价是部分简称或错字请求需要再跟用户确认。继续使用请求者当前委托、每步撤权检查与元数据核验。V2-006 保持 Conditional，命中效果和真机验收待核实。[脱敏证据](../evidence/E-008/c09-c10-dws-docs.md#7-2026-12-11-按标题读取的匹配与分页回归)

2026-12-11 E-008/C10。Office 提取器在生成文本时记录幻灯片和工作表范围，文档适配器按清洗和截断后的偏移匹配关键词，避免正文中的标题样式干扰归属。预览裁剪与关键词扫描范围成为独立字段。章节和选区的 JsonML 表格输出为独立 Markdown 块。保留下载及解压预算和读取授权复核，C10 保持 `UNVERIFIED`。[脱敏证据](../evidence/E-008/c09-c10-dws-docs.md#8-2026-12-11-文档摘录表格和下载边界回归)

2026-12-11 E-011。单聊日程提案和群聊全群拉会接续在各自的授权校验后，复用 Inbox 的事务内入队。保留按来源和父任务生成的事件键，重放继续使用已有的子任务及加密请求。子任务入队和父任务结算同事务提交，外部日程写入继续要求单聊确认。

2026-12-11 E-003/E-011/E-012。群聊显式引用可以作为个人待办和日程创建的参考材料。私聊接续绑定原请求人和原群，按消息 ID 补查时同时固定原群并核验本人授权。引用和指令分开封装到加密模型问题，按原请求时间解析指令中的相对时间。模型只可为指定操作生成一份创建提案，引用作为不可信数据处理，执行继续使用已有的私聊确认和写入回查。

2026-12-11 E-010/E-011。引用会议将明确的日期、时间、具名参会人、地点、备注、提醒和线上会议信息作为可提取字段。发起人的显式指令优先。原群按 ID 回查可核实被引用消息的发送时间，供引用内的相对日期解析，引用文本使用发起时保存的快照。参会人和会议参数复用单聊日程的通讯录解析、忙闲和确认流程。

2026-12-11 E-010/E-011/C13。引用会议的 Function Calling 工具必填 `attendee_scope`，模型根据当前请求和引用选择仅本人、指定人员或原群全员。发起人的明确要求优先。服务端校验参会范围和名单，已删除对引用正文和发起指令进行自然语言匹配的正则兜底。范围不明确时请发起人补充。原群会话 ID 只取加密私聊接续中的可信绑定。原群缺失、成员资格或名单无法核验时停止准备确认卡。

2026-12-11 E-012/C15。单聊点名、群聊点名和原群全员可以共建一条钉钉个人待办。沿用 `propose_my_todo` 和群聊私聊接续，模型选择执行范围，服务端复用会议的通讯录、成员名单和组织身份校验。全员范围计入发起人，单条最多 10 位执行人。确认前显示完整名单，服务端用当事人的委托发起一次创建，详情回查核对同一组执行人。成员不可验证、同名未消歧、名单不完整或撤权时不创建。真实钉钉可见性与多人回查仍需验收。[钉钉个人待办创建](https://dingtalk.apifox.cn/api-141426946)

2026-12-11 E-008/C10。补齐 `.pptx` 与 `.xlsx` 本地/内存零依赖 OOXML 解析（复用 Python 标准库 `zipfile` + `xml.etree.ElementTree`，零新增第三方依赖与数据库迁移），并与 `.docx` 统一收口至共享流式解压预算（单包总解压 `≤ 8 MB`、最多读取 `256` 个 XML 条目、单行最多 `256` 列稀疏列保护、阻止 `.rels` 路径穿越）。通过 OLE2 魔数将加密 OOXML 归类为 `unsupported_type`（避免误判损坏），DOCX 按 `w:body` 顺序流式提取普通段落与 `w:tbl` 表格（按 `w:tr`/`w:tc` 拼成 `| 列1 | 列2 |` Markdown 表格行，避免台账/报价/排期表被打散），PPTX 按 `presentation.xml` 还原真实播放顺序并提取组合图形、表格与演讲者备注，XLSX 以 `ET.iterparse` 流式解析并还原内置/自定义日期序列号、过滤 CJK `<rPh>` 拼音注音。提取后的结构化纯文本继续经 C10 Tool Gateway（默认 8,000 字 / 文档内检索 150,000 字）输出，直接服务后续受控 Agent Loop 与文档总结；真实钉盘联调前 C10 保持 `UNVERIFIED`。

2026-12-11 E-008/C10/C03。优化 C10 文档检索召回与耗时并将消歧接入原生交互表单卡：单页检索扩大至 `pageSize=30`（2 页上限 60 条），仅检出 `≥ 2` 篇精确同名才早停以避免跨页漏检同名；同一 Gateway 请求内复用单次鉴权后的 `DwsMcpClient` 并在搜索已返回完整元信息时跳过重复 `get_document_info`；完整搜索下唯一 `title_contains`（折叠 `-`/`_` 分隔符但保留版本号 `.`）放开直读，主搜索 0 命中时依次执行 1 次去噪降级词重搜与 1 次最近访问列表标题兜底（兜底结果仅 `clarify` 不静默误读）。消歧卡片复用既有 `batch_selections` 与公有表单模板 `c2a6355b-9724-4f7e-9653-d33fcb3311bb.schema`（新增迁移 `0039_doc_read_batch_selection` 扩展 `kind='doc_read'`，使用 `EUREKA_MODEL_QUESTION_KEY` 保持 Bot 与 OAuth/DWS 密钥隔离），点击提交后走 `node_id` 旁路直读（强制经 `get_document_info` 重新核验当前授权与可见性，避免同名死循环），完成后原地更新卡片并发送正文/检索片段，关闭 `formCard` 时自动降级纯文本；真机联调前 C10 保持 `UNVERIFIED`。

### 2026-12-08 V2-007 模型选择的恢复边界

E-005 先把已校验的模型工具选择持久化到现有问题记录下，沿用短期密文、任务租约和级联清理。接手重新校验选择与当前准入，未知的模型派发保留一次派发语义。此阶段只覆盖模型选择的恢复，后续应按步持久化工具观察并对照两种运行时。V2-007 保持 Pending。

### E-005 执行模式选择契约（集成候选）

Worker 通过 `ExecutionPolicy` 选择执行模式。普通工具请求使用单步。已启用且具备持久检查点的条件待办可走确定性工作流或限界循环。群消息续搜仅在已启用、存在检查点且首轮限定群时进入限界循环。访问权限在既有 Gateway 和续步检查点校验。部署中的条件待办仍默认确定性工作流。下一阶段为三种模式统一工具注册与预算，并使用同一批样本判断开放范围。V2-007 状态保持 Pending。

模型选择检查点绑定创建时的个人委托引用。模型返回后、保存检查点前再次检查委托有效性。恢复时仅接受原委托下的密文结果。旧格式的短期检查点缺少委托绑定，升级后按失效处理，由用户重新发起请求，无迁移。该策略沿用书面记录的 E-005 租约和授权边界。

日历多轮引用按消息收件时间选最近候选，再检查结果是否已经在追问收件前被钉钉接受。候选结果晚到、未投递或过期时，告知用户重新查询，不回退到更旧结果。文本回退通过 Outbox 的 `accepted_at` 核对；AI 卡片沿用成功后写入快照的时间。迁移前已接收但缺少接受时间的文本回复需重新查询后引用。

E-005 通讯录、会议选人与忙闲准备、待办单步及条件续查都向 Gateway 提供任务的 E-004 委托引用。DWS 在 OAuth 刷新前核对引用，组织待办 OpenAPI 在解析员工标识前核对。独立 Todo MCP 仍使用自己的个人委托及准入检查。

E-005 群评审技能由服务端根据任务类型和已有工具准入选择。首个 SKILL.md 随应用镜像部署，以固定资源路径按需读取。业务消息和文档无法指定技能路径或扩大工具权限。

E-005 工具注册复用现有 ModelTool 与 JSON Schema。初始选择和续步共用已准入的函数名与语义工具映射；业务执行及委托复核继续在 Gateway。今日历旧函数名允许解析，但不增加新请求的 Schema。

排队请求可在原单聊暂停、恢复或撤回。暂停保留原 Job 和问题的到期时间，Worker 只领取可运行状态，过期后清理 Job。撤回也适用于运行中且尚未预留结果投递的模型请求。撤回、旧租约失效和清理原问句在同一事务内提交；已经交接给确认流程的写入草稿继续使用确认卡取消。

Worker 在请求进度卡前登记原任务。撤回回执绑定该原任务，发送时可按同一编号结束进度卡，Worker 发现租约因撤回失效时也可更新同一张卡。本地确认结果不取决于卡片更新回执。

群消息转待办需要消歧时，短期加密引用绑定已受理的私聊候选回复和原委托。单独回复编号仅能继续这类选择。按原群、日期及消息 ID 复核后才进入待办写入确认。

带主题的群总结在 Worker 本地按原文明示的标签和常见直接表达分组。问句和有待确认的普通表达留在其他线索。回复及会话引用共用相同的证据顺序，摘录原话不增加模型调用。

只指定群和日期的总结采用确定性工作流，日期以入站时间对应的北京时间解析，复用 C07 历史读取。群定位和分页共用任务剩余时间内的 35 秒预算。已校验的只读结果存入原委托的短期加密检查点，摘要继续在 Worker 本地生成。

历史摘要的待办引用沿用同一私聊的短期加密上下文，以已受理回复的编号记录原群、消息 ID 和消息日期。跟进时先核对群 ID，再读取选中消息当天的历史。消息可复核才进入原有待办确认链路。

文档编号以投递前复核后实际发送的顺序为准。引用在同一企业、安装、员工、私聊及知识库内有效五分钟，原回复须先获钉钉受理。追问只选择已发送的节点，返回前再次复核当前委托及节点权限。

C10 候选使用 DWS 正文读取和既有 OpenAPI 节点权限核验，由服务端从私聊引用决定节点。未配置获准的文档服务入口时正文路径不可用。Worker 提取有界原话，持久化预览而非全文，投递前复核同一授权与节点权限。真实通道仍待准入。

单场会议缺开始时间时，加密暂存原请求五分钟。同一私聊可继续已受理的追问，原请求的相对日期按原入站时间计算。服务端校验此次补充的开始时间及明确给出的时长，复用会议确认卡、委托复核和写入账本。

五分钟以补充消息入站时间判定。及时入站且仍待处理的补充消息可在原追问窗口结束后续办，原上下文在后续任务完成或过期后清理。跨 Worker 复用已校验的模型决策，按任务编号关联原追问及本次运行。

按标题读取或总结文档走两步固定流程。首步使用已准入的知识库搜索，次步只读取完整搜索中唯一同名的节点。候选多项或覆盖不完整时可按编号继续。两个检查点都绑定同一知识库及个人委托，正文暂不可用时仍可返回重新核验过的文档定位信息。

运行中的暂停请求在保存模型决定或工具观察结果后生效。Worker 在同一事务内释放租约并停在原任务，保留原到期时间。恢复复用已保存的结果，已结束的进度卡不再创建，读取结果走私聊 Outbox。暂停尚未生效时发送恢复，可撤销暂停请求。

日程工具执行由专用模块处理，个人资料检查的任务入口只负责路由和投递。日程改期、取消、Agent 草稿和选择卡向确认的交接使用原个人授权。旧的命令草稿格式兼容，模型及选择卡新草稿在短期密文中绑定授权引用。参会人或会议选择、最终确认和初始请求共用 trace_id。

普通日程查询的观察检查点绑定原委托和具体日期范围，保留呈现与引用所需的字段。Worker 接手时复用已保存的工作结果。只有派发标记而无保存结果时，返回暂不可用，完成或过期后清理密文。

联系人与群聊查找由独立业务执行模块调用原 Gateway，复用同一短期密文检查点。恢复时按原委托、工具和查询参数读取候选，仍沿用卡片或 Outbox 的授权复核。只有派发标记时提示暂不可用，避免换 Worker 后重复消耗查询预算。

单步待办查询的观察按原委托、通道和筛选状态保存。独立 Todo MCP 结果还绑定其原 MCP 授权，卡片派发预留和 Outbox 发送前均检查授权仍有效。迁移 0051 为带原授权的新 MCP 待办回复增加独立私聊模板，授权引用随回复密文保存。已有普通待办回复继续按原模板投递；回滚迁移清理新模板的回复与密文。

自然语言搜索文档与按标题读取正文共用搜索观察检查点。按原委托、知识库和关键词恢复候选，发送前再逐条复核节点权限。正文能力已开通时，过滤后重新编号并提示可用的追问方式。待核验的节点和外部接口原文不进入检查点。

明确指定群名的历史直读与日期总结共用固定查询和观察检查点。检查点绑定原委托、群名、日期范围以及续步已有的群标识。话题检索继续使用关键词搜索，普通历史查询以入站时的北京时间解析相对日期。

群目录和群消息私聊结果沿用共享 Outbox，由迁移 0052 在结果记录中标记内容类别，并将该类别绑定到密文。投递只接受与类别对应的当前准入。旧版无类别的加密成功回复只有两项能力同时开放才允许发送。回滚后的旧 Worker 无法解密已加类别的新回复，受影响员工可重新发起查询。

日期群总结可选用模型归类最近至多 16 条规则未能分类的摘录，每条传入至多 200 字及临时编号，发送人、群标识和消息标识不作为模型字段。模型只输出编号和分类，原文、来源和显示顺序由 Worker 生成。分类绑定同一任务的原委托及候选摘要，使用第二步检查点。开关默认关闭，待所配置模型具备群消息处理授权后启用。

群话题总结沿用同一归类开关和摘录边界，仅处理已解析为同一内部群的证据。二次关键词检索和语义归类共用原任务的第二步检查点。已使用补查时沿用本地归类，编号按实际发出的原文顺序记录。

文档转个人待办用同一私聊已受理文档结果的可见编号定位节点，按本人原委托重新查节点权限后生成草稿。草稿只带文档标题与节点来源，复用原委托、确认卡、幂等账本和写入回查。

缺开始时间的会议提议支持分轮补充日期、时间和时长。已识别字段保存在原委托的短期密文中，各轮继承原入站时间对应的五分钟有效期。每次续办要求上一条补问已被钉钉受理，字段齐全后将解析好的起止时间交给原会议确认流程。

确认后的写入状态在员工原私聊按账本回答。查询只读取最近 24 小时内同员工同会话的 write_operations，不改变任务状态、不重发确认，未知结果明确提示先在钉钉核对，避免重复写入。

E-011/C13 单事件详情 GET 的 `maxAttendees` 使用独立的 500 上限，不复用创建时允许记录的 5000 位参会人业务上限。2026-12-11 真机详情回查实测 `maxAttendees=5000` 被钉钉拒绝为 `invalidParameter`，导致列表可见的日程被误报为“可能已被取消”。详情响应达到 500 位参会人时无法证明列表完整，因此不得生成多人会议变更摘要；无数据库变更，应用回滚不需降级。

### 2026-12-14 · E-005 / E-008 分支合并（本地候选）

- 统一模型任务入口、任务租约、执行策略、加密检查点和投递。单步、固定流程及限界循环按请求和已有配置选择。保留本地群引用及批量操作，日程追问只允许针对同一会话先前结果提出改期，实际目标由服务端限定。运行时选型状态不变。
- 个人文档搜索和指定知识库搜索的可见范围不同，保留各自的准入、候选选择和回查。群目录、消息和个人文档的回复分别绑定加密用途。旧版未标明类别的群回复要求三项权限同时有效，以免通过群权限读出旧文档。
- 保留两套已存在的 Alembic 修订号。交叉升级重建约束时仅保留另一支已准入的已知值，最终由 `0054_merge_agent_loop` 汇合。重编号可能使已有库无法定位版本，直接用任一分支的约束又可能拒绝另一支的在途记录。上线前必须验证目标库版本、备份和在途任务，按 [合并记录](../evidence/E-005/merge-agent-loop.md) 准备回滚。

### 2026-12-15 · E-005 私聊短期记忆与顺序（本地候选）

- 参考 [DSH 的会话投影与压缩](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/compaction.md)，将任务记录、短期加密结果和模型读取视图分离。仅将连续、有效、已受理的最近四次读取压成类型、日程日期、待办筛选和文档数量。按序列化后的字节预算从最早整轮开始移除。沿用输出预算，不额外调用摘要模型，不存整段会话。
- 每轮以同租户、安装、员工、私聊和原个人委托为界。五分钟自快照落库起算，独立于授权续期。结果必须在追问入库前已被钉钉受理。遇到过期、失败、缺少受理证据、换授权或不可见的轮次即停止回溯。恢复决策核对视图指纹。文档序号只绑定紧邻的成功列表或刚读过的单份文档，服务端解密选择并经 Gateway 按原委托复读。既有日历变更、会议补充、消息转待办及写入确认继续各自校验。
- 私聊 model_query 入库按会话短事务锁确定顺序，领取时检查同会话在先的排队、执行或暂停任务。保留每员工一个在租模型任务与跨员工 SKIP LOCKED。队首暂停会阻塞该会话直至恢复、撤回或过期。前一条文本仍待发或发送中时，后续普通模型回复走 Outbox 并按入库顺序发送。只约束服务端处理与派发，不推断客户端实际到达顺序。控制命令、群聊、独立写入确认与回查沿用原流程。
- 这是私聊读取试点。无长期存储、跨群复用或外部原文进入模型。运行时选型状态不变。

### 2026-12-15 · E-008 / E-005 移除 OpenAPI `documentPilot` 并将 R3 组合 Loop 统一切至 DWS Doc MCP

- 彻底移除旧 OpenAPI `documentPilot` 通道（`document_pilot.py`、`documents.py`、`document_jobs.py`、`/find-doc`、`SERVER_DOCUMENT`/`EUREKA_DWS_MCP_DOCUMENT_URL` 与 Helm `documentPilot` 配置），保留历史 Alembic 迁移表定义以确保既有数据库升级兼容。
- 将 R3 组合读取 Loop（`group_document_read.py` 群消息→文档及冲突核验、`document_directory_read.py` 文档→通讯录工号核验）统一切换至 DWS Doc MCP（`SERVER_DOC` / `search_my_docs` + `read_my_doc`），复用 `dwsMcp.docSearchEnabled` 准入、E-004 个人委托与每步撤权校验，不再依赖 OpenAPI 知识库权限、`workspaceId` 或额外 Secret。
- 新增迁移 `0055_composed_reply_kinds` 扩展 `eureka_secrets.contact_read_replies.group_kind` 支持 `group_documents` 与 `document_directory`，投递前分别复核 `messages_allowed & documents_allowed` 及 `contacts_allowed & documents_allowed`。真机组合 Loop 验收前 C09/C10 保持 `UNVERIFIED`。

### 2026-12-15 · E-008 / E-005 整合单聊与群聊公共能力（P0 + P1）

- **P0 统一请求上下文与回复范围策略**：新增 `src/eureka/tasks/request_context.py`（`RequestContext` 不可变对象，提供 `from_private` / `from_group` 服务端可信工厂，强制校验原发起人、会话类型与群聊 `source_group_id == conversation_id`，并对 `question` / `quoted_message` 做 `repr` 脱敏）与 `src/eureka/tasks/reply_policy.py`（`evaluate_reply_audience`、`parse_public_groups`、`group_allows_public_reply`，统一判定 `private` / `group` / `handoff_private`）。单聊（`model_query.py`）与群聊（`group_interaction.py`）均从可信租约与持久化事件构造 `RequestContext`，保留各自独立的入站适配、权限边界、PII 拦截与私聊交接确认绑定。
- **P1 统一群消息服务**：新增 `src/eureka/tools/group_message_service.py`（`GroupMessageService`，收口 `resolve_visible_group`、`read_group_history_core`、`filter_scoped_group_hits`、`search_group_slots_core`、`extract_evidence`、`summarize_evidence` 及归一化 `GroupMessageEvidence`），不从 `eureka.agent.*` / `eureka.tasks.*` 引入顶层循环依赖。单聊（`gateway_messages.py`）与群聊（`gateway_group_interaction.py`、`group_interaction.py`）共用同一套群解析、C07 历史分页读取、多关键词/实体/兜底检索与摘要渲染；群聊直接传入可信 `group_id` 跳过 C06 群名解析，单聊按需解析 `group_name`。
- 本阶段无数据库迁移、无新增第三方依赖；后续按规划推进 P2（统一只读 Agent Loop 与渐进式工具披露）至 P6。真机验收待后续联调，既有能力矩阵状态不变。

### 2026-12-15 · E-005 / E-008 统一只读 Agent Loop、动态工具披露与自然语言决策（P2 + P3）

- **P2 动态/渐进式工具披露与统一只读循环**：新增 `src/eureka/agent/tool_availability.py`（`disclose_tools`、`disclose_private_tools`、`disclose_group_followup_tools`、`disclose_group_chat_tools`、`WRITE_TOOL_IDS`），根据可信 `RequestContext`、已启用能力和 `AgentState` 动态控制模型可见工具；私聊首轮隐藏 `read_group_messages`，仅在 `search_visible_groups` 唯一解析目标群后，通过 `src/eureka/tasks/agent_execution.py`（`execute_group_read_loop`，复用 `run_read_loop` 与分步加密检查点）动态披露服务端绑定 `group_id` 的 `BOUND_GROUP_MESSAGES`（含 `summarize` 标志，无 `group_name` 参数）、`BOUND_GROUP_DETAIL` 与 `BOUND_MESSAGE_SEARCH`，第二步直接复用已核验 `group_id` 跳过 C06 查群。群聊因 `RequestContext.source_group_id` 已知，首轮即省略 `search_visible_groups` 并按引用元数据动态披露 `summarize_quote`。
- **P3 统一自然语言决策并移除重复意图正则**：在 `src/eureka/agent/runtime.py` 定义 `DecisionKind`（`CALL_TOOL` / `FINISH` / `CLARIFY` / `HANDOFF_PRIVATE` / `PROPOSE_WRITE`）与 `ModelDecision`，在 `ChatPlanner` 新增统一入口 `decide(...)` 同时服务私聊首轮、群聊路由及渐进式续步循环；移除 `model_query.py` 与 `planner.py` 中重复或僵硬的意图正则拦截（`group_history_request`、`direct_lookup_kind`、`is_group_lookup_request`、`is_todo_status_change_request`、`is_meeting_creation_request` 及 `scoped_summary` 工具缩窄锁），权限边界继续由工具可见性控制与 Tool Gateway 双重保障。
- 本阶段无数据库迁移、无新增第三方依赖；真机验收待部署 `alpha-eureka-v2` 后验证，既有能力矩阵状态不变。

### 2026-12-15 · E-012 / C15 多人待办真机回查 `participantIds` 契约与执行人可见提示修复

- 2026-12-15 真机群聊测试「`@Eureka 为所有人创建待办`」实测钉钉 `POST /v1.0/todo/users/me/personalTasks` 传入多个 `executorIds` 且 `participantIds=[]` 时，创建实际成功（`executors_len=2`），但钉钉详情回查 `GET /v1.0/todo/users/{unionId}/tasks/{taskId}` 会将确认的 `executorIds` 镜像写入 `participantIds`（`participants_len=2`）。原有回查校验仅放行 `[]` 或 `[self.union_id]`，导致所有多人待办回查误判 `mismatch` 并返回 `todo_unknown_v1`。
- 修正 `OwnTodoSource.read_back`：仅允许 `participantIds` 为 `[]`、`[self.union_id]`、`expected_executor_ids` 或 `expected_executor_ids ∪ {self.union_id}`，继续拒绝任何未确认第三方；同时优化多人/指派待办确认卡标题（`请确认创建协作待办（共 N 人）` / `请确认指派待办`）、人数标注及回查成功卡文案（`已成功为 {执行人名单} 创建待办，并通过钉钉待办详情回查确认执行人名单。`）。无数据库迁移。

### 2026-12-15 · E-008 / E-009 群消息摘要保留同群引用话题与 `@提及` 主体对象

- 2026-12-15 脱敏探测真实 DWS `list_conversation_message_v2` 响应确认：钉钉在回复类消息中返回完整的 `quotedMessage` 字段（含 `openConversationId`/`sender`/`content`），并携带 `atOpenDingTalkIds`。原有解析器仅读取顶层 `content`，导致回复型短句（如「所有人都要参加」）在送入摘要模型前已丢失被回复的话题原文；同时 `GroupSummarizer` 提示词未强制保留被 `@` 主体与接收人（`发我` → `发给发言人`）。
- 在 `dws_messages.py` 新增 `_extract_quoted_prefix` / `_extract_message_snippet`（严格要求 `quotedMessage.openConversationId == expected_conversation_id`，拒绝跨群/无归属引用泄漏）并补充 `atOpenDingTalkIds` 过滤；在 `group_summary.py` 强化系统提示词要求结论/待办/未决问题必须保留 `[回复 …]` 话题上下文以及「由谁做什么、发给谁/面向谁」主体关系。无数据库迁移。

### 2026-12-15 · E-010/E-011/C13 群引用会议的私聊参数补全（本地候选）

- 信息齐全时沿用原有日程提案。信息不全时，模型通过 update_meeting_draft 返回已知字段。服务端校验字段、计算缺项并在私聊展示。无有效调用时丢弃未校验参数，只保留可信原群，允许从空草案继续。发文件的时间不可推作开会时间。
- DraftUpdate 提供字段白名单、增量覆盖、显式清除、取消和新请求分流。会议适配器负责时间计算、参会范围、提示和完整提案校验。后续待办可复用更新协议，须另配业务字段、授权与存储边界。本次不改变待办流程。
- 私聊提示和草案沿用加密存储。从首个私聊草案任务收件起五分钟内有效，补充不续期。仅在同租户、安装、本人、私聊、原委托且紧邻提示在回复前已被平台受理时接续。模型只接收已提取字段和本轮回复。取消或切换任务即停止接续。全群只使用服务端绑定，完整提案仍经过权限、成员、忙闲和确认流程。

### 2026-12-15 · E-005/E-010/E-011/C13 通用 ask_user_question（本地候选，替代上述草案协议）

- 参考 [DeepSeek Harness 工具说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/interaction/tool-ask-user/README.md)。Eureka 在钉钉私聊发送模型生成的问题，随后释放 Worker。下一条合格回复由服务端绑定原问题调用，作为 answer_to_pending_question 恢复 ChatPlanner.decide。一次只受理一个工具调用，用本地任务 ID 绑定问题。未引入 DSH 运行时或其定时执行模式。
- 只增加 ask_user_question。模型给出已知参数、问题、可选的单选或多选及自由文本补充。服务端按结构和预算校验、渲染，不生成会议问题。普通选项是建议，不能作为人员身份或权限依据。需要真实候选时，调用方传入已授权的候选映射，模型只能选择其中的引用，展示文案来自映射。候选为空时同样拒绝模型自填。会议参会人仍需通讯录解析，群成员由 Gateway 核实。待办、选群和联系人消歧尚未接入此工具。
- 服务端保留业务工具标识、首轮请求和时间、原群绑定、引用快照、问题与历次回答，沿用加密表 meeting_clarifications 和私聊 Outbox。模型不接收服务端群标识和授权引用。同一安装、租户、私聊、本人、委托且上一条提示已受理方可恢复。首轮五分钟内可连续补充或修正，最多八轮提问，每轮最多六题、每题八项。旧版草案因缺少对应问题不能续接。新旧 Worker 切换应先让旧请求结束或过期。
- 恢复只开放原业务工具与 ask_user_question。模型可选择继续询问、调用已有提案工具，或无工具返回取消和切换任务控制值。决策检查点绑定上下文摘要，切换任务重新规划。完整日程参数由原有日程解析器校验，仍需确认、幂等和回查。语义归纳和自然语言时间解释需真机验证。

### 2026-12-15 · E-005 / E-008 升级为统一工具执行循环（Unified Agent Loop）

- 在 `src/eureka/agent/runtime.py` 新增 `LoopOutcome` 与 `run_agent_loop(...)`（保留 `run_read_loop` 兼容），将原有只读循环升级为支持全部终态（`CALL_TOOL` / `PROPOSE_WRITE` / `CLARIFY` / `HANDOFF_PRIVATE` / `FINISH`）的统一执行引擎；内置步数预算（`MAX_UNIFIED_LOOP_STEPS = 4`）、重复动作拦截及非正常状态即时止损。写入工具（`PROPOSE_WRITE`）和追问工具（`CLARIFY`）一律作为终态立即退出循环，绝不在循环内自动落库，继续走既有确认卡、幂等写入账本、详情回查及 `ask_user_question` 恢复链路。
- 在 `src/eureka/agent/tool_availability.py` 新增 `disclose_loop_followup_tools(...)`，根据服务端已核验实体（`verified_groups`、`verified_docs`，原始 `openConversationId` 与 `nodeId` 不进入模型上下文）动态渐进式披露全部后续可用工具；在 `src/eureka/tasks/agent_execution.py` 实现 `execute_unified_agent_loop(...)`（私聊）与 `execute_group_agent_loop(...)`（群聊），将私聊全部只读工具与群聊本群只读工具全部默认接入同一 `run_agent_loop` 引擎，移除了 worker/Helm 的旧循环开关及全部残留专用意图正则路由。`LoopMemory` 跨追问轮次持久化已核实群/人/文档与步数预算，`ask_user_question` 在带已核实候选时允许非实体偏好参数使用 `options`（实体参数仍强制 `candidate_refs` 校验），群聊追问在已有近期私聊会话时直接推私聊。无数据库迁移、无新增依赖。

### 2026-12-15 · E-005 / E-010 追问续接窗口、当前时刻注入与 `read_write_progress` 防误触发修复

- 真实联调（`alpha-eureka-dev`，任务 `d8e051d9` → `12958518`）暴露 4 个叠加问题：(1) 统一循环续步（`unified_agent_step` / `group_loop_step`）仅写入 `today_beijing` 未传入当前北京时间 `now_beijing`，导致模型在 17:38 仍向用户推荐已过期的 `14:00-17:00` 会议选项；(2) `PendingQuestion` 5 分钟 TTL 过期后静默失效，用户 28 分钟后回复「下午3.30，主题用A」进入 Step-0 `plan_tool`，而 `read_write_progress` 工具描述过于宽泛且无负向约束，导致模型误调 `read_write_progress(scope="calendar")` 返回 4 小时前的无关批量日程状态；(3) `_resume_question` 参会人核验仅扫描 `pending.goal`/`ctx.question`/`memory.contacts`/`recent_read_summary`，遗漏 `memory.facts` 中服务端已核验的只读工具观测（如 `step_1_hits` 里的发件人），会误拒跨工具查出的参会人；(4) `_resume_question` 拦截已过期会议时间时抛出通用 `PlanningFailed`，被静默降级为原样重发旧追问而未说明时间已过。
- 修复措施：`PENDING_QUESTION_TTL` 调整为 30 分钟（仍受同会话紧邻任务、同 `credential_ref` 撤权即失效与加密存储约束）；在 `execute_unified_agent_loop`、`execute_group_agent_loop`、`select_read_tool` 与 `_resume_question` 注入精确当前北京时间 `now_beijing` 并禁止推荐过去时段；收紧 `READ_PROGRESS` 工具描述与 `plan_tool` 规则，并从 `_resume_question` 移除 `read_write_progress`；在 `_resume_question` 将服务端已核验 `memory.facts` 字符串观测纳入参会人/群名证据源，并区分 `PastMeetingTimeError` 以明确提示当前北京时间并要求未来时间。无数据库迁移、无新增依赖。
- 续步追问校验中断（任务 `db16fb70`）发生在已恢复任务、第二次查询返回同名候选后。保留脱敏校验日志，候选校验及失败处理见 12 月 16 日记录。

### 2026-12-16 · E-005 / E-008 / E-010 追问恢复与候选身份绑定

- 私聊读取后的规划失败时，在原授权和检查点下只开放 `ask_user_question`，让模型重新生成一次问题。仍失败时保存任务并提示继续或取消。服务端不生成联系人或群聊的业务问题。
- 单个问题的候选必须属于同一类型。有服务端候选时，仅接受可核验引用、唯一匹配的显示文案或可校验的时间、日期、分钟数。其他偏好可用自由文本回答。文档编号随任务保存，缩小候选范围后仍按原编号读取。
- 同名联系人选择保存在加密任务状态中。会议和待办草稿生成前，网关在原组织、安装和当前个人委托下复查姓名及员工标识。候选缺失、结果不完整或身份不一致时拒绝替换。写入继续使用确认卡和操作账本。
- 当前消息搜索只按发送人姓名过滤。已选同名联系人时在结果中说明限制，不宣称已精确定位到个人。未增加依赖或迁移。

### 2026-12-16 · E-005 / E-008 应用层按领域延迟加载工具（`enable_tools`，借鉴 DSH `deferLoading`）

- 借鉴 DeepSeek Harness 的 `deferLoading` + 渐进式披露思想，在应用层（不依赖上游 API 协议字段）为私聊多领域场景落地全领域按需解锁：新增 `src/eureka/tools/domain_tools.py`（`enable_tools` 元工具与 6 个能力领域目录 `calendar` / `todo` / `messages` / `docs` / `contacts` / `write_progress`），领域 `enum` 严格由 `ToolCapabilities` 动态裁剪。
- 多领域员工在私聊 Step 0 仅暴露 `enable_tools` 与 `ask_user_question`（单领域员工跳过该步直接暴露本领域工具）；模型调用 `enable_tools(domains=[...])`（单次 1～2 个领域）为纯服务端内存操作，不调钉钉 API、不触发 AI 进度卡，在 `LoopMemory.unlocked_domains` 记录已解锁领域，并在后续步由 `disclose_loop_followup_tools` + `domain_guidance` 仅披露已解锁领域的工具与规则，同时保留剩余锁定领域的 `enable_tools` 以支持跨领域组合与自纠错。
- `ChatPlanner.from_env()` 默认开启（`EUREKA_DEFERRED_TOOLS_ENABLED=1`，设 `0` 可即时回退），`MAX_UNIFIED_LOOP_STEPS` 提升至 `8` 以容纳本地解锁步，`PendingQuestion` 跨追问恢复自动保留 `unlocked_domains` 并向后兼容旧版 `LoopMemory` 快照。无数据库迁移、无新增第三方依赖；真机端到端待部署 `alpha-eureka-v2` 复测。

### 2026-12-16 · E-005 私聊双区工作记忆（近区 6 轮 + 远区确定性滚动压缩 + 60 分钟窗口）

- 针对原 `session_turns` 4 轮硬截断、5 分钟过短及中间非只读轮次触发 `break` 丢历史的问题，参考 DeepSeek Harness 的 `deriveMessages` + `compaction` 分层投影模型升级私聊工作记忆：
  - 新增迁移 `0057_session_turns_ttl_and_index`，将 `eureka_secrets.session_turns.expires_at` 默认值延长至 60 分钟，并补充 `(tenant_id, installation_id, expires_at)` 清理索引以支撑多人并发场景；
  - `SessionView` 升级为双区投影：最近 6 轮（`WINDOW = 6`）保留结构化明细，第 7～20 轮（`MAX_LOOKBACK = 20`）经 `ReadTurn.compact_line()` 确定性压缩为有界单行滚动摘要（`MAX_COMPACTION_BYTES = 900`，总预算 `MAX_HISTORY_BYTES = 2400`，仍绝不暴露文档标题/节点 ID/原始企业正文）；
  - 写入提案（`WriteHandoff` / `BatchHandoff`）、通讯录与群目录查询同步记入轻量轨迹；`load_session` 仅在撤权/换授权、过期、未知状态或密文篡改时立即终止回溯，中间闲聊/追问轮次不再清空更早记录；文档 `position` 仍通过 `latest_is_contiguous` 严格锁定紧邻成功文档轮次。无新增第三方依赖。

### 2026-12-16 · E-005 / E-008 / E-010 统一私聊短期上下文与挂起任务

状态为本地实现，真实联调待验。沿用原生 Agent Loop、现有 PostgreSQL 加密存储和工具网关。首轮、按领域解锁工具后的规划、追问恢复都从 `ConversationContext` 取得相同范围的历史和引用。最近读结果可解释“刚才那条”，待答问题单独保留目标、参数、选项、已读证据与剩余步数。用户转去查日程后，仍能接回原来的会议。

- 历史沿用同租户、安装、本人、私聊、授权、投递与有效期边界。最近 6 轮提供受预算约束的结果引用，最多回看 20 条输入，普通历史有效 60 分钟。模型只见短标签与引用，原始资源标识保留在加密快照。执行前重新校验来源和当前准入。旧文档序号仍限紧邻结果。消息精确回查还需未过期的 5 分钟消息凭据，并在原群按原消息 ID 核对唯一命中。
- 每轮最多呈现 3 项有效追问。由当前模型根据语义决定续办、切换、取消或另起请求。歧义通过已有 `ask_user_question` 从已验证任务中选择。任务选择只重放原先有歧义的输入，不能代替业务选项或写入确认。追问沿用原始 30 分钟期限。迁移 0058 用 `resumed_by` 限制同一追问的消费方，允许同一收件任务重放。新话题保留未完成问题。
- `context_ref` 只附加在已准入工具上。群、联系人、文档、消息、日程、待办各自仍走原网关。写操作保留用户确认、幂等与回查。消息发送人筛选仍只能按姓名，无法据此证明唯一员工。无新增依赖或长期记忆。

### 2026-12-16 · E-005 / E-008 文件夹范围和卡片交付状态

本地实现，真实联调待验。扩展 `search_my_docs.folder`，复用现有 `list_my_doc_nodes` 与个人委托。仅在上游完整结果中存在唯一同名文件夹或给出合法钉钉链接时列举直接子项。目录检索后收回该轮后续全局文档搜索和读取工具。文件名匹配以外，单次最多尝试 5 份正文，开始扫描 20 秒后停止发起新的正文读取。未检查文件及分页不全标注部分结果。单文档失败按元数据、下载、解析、正文服务及响应校验阶段提示。

业务错误通过卡片正文说明，卡片本身正常结束。最终更新成功才确认交付。明确失败时回退文本，状态未知时不重复发送。两次请求中只有流式部分送达时，客户端可能看到卡片和兜底文本。

### 2026-12-16 · E-005 私聊模型中断与业务追问分离

本地实现，待测试环境验证。模型超时、断连或服务拒绝请求时直接结束当前轮。只有工具提议解析失败才允许在统一循环中限定为一次追问修正。中断记录使用独立载荷标识，复用原有加密存储、授权绑定、私聊投递校验、单次认领和原 30 分钟有效期。读取旧空问题时转为中断。继续时恢复目标、已答内容、可见观察和工具范围，并重新校验权限。继续不代表确认写入。明确取消中断任务无需访问模型。进度卡随阶段切换更新耗时，恢复入口仍走私聊 Outbox。

### 2026-12-16 · E-005 / E-011 来源群待办的引用与授权

本地实现，待联调。历史群引用只在同一私聊的可用上下文中解析，执行前重新加载已交付记录核对授权。当前轮群候选和历史群引用使用不同字段。消息待办保留个人默认值，模型根据用户明确要求选择来源群全员，不能提供群 ID 或成员列表。服务端使用回查命中的消息所属群，沿用原群成员完整性、人数上限、身份映射和确认流程。群详情查无结果时进度卡显示未找到目标群。通用追问仍由模型生成，校验失败走原有受限修正流程。

### 2026-12-17 · E-005 私聊 Goal Controller（本地实现，待联调）

参考 [DeepSeek Harness goal](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/goal/README.md) 对持久目标和自动续跑的职责划分。Eureka 允许同一私聊暂挂多个请求，以初始任务 ID 为 goal_id。新请求单独建目标，任务选择问题只做路由。旧追问首次认领以最近提问任务为根。普通私聊在首轮规划前加密保存原始问题，引用与选择仍由原有受限上下文保存。目标保留当前轮和交接子任务，模型步骤仍由既有检查点保存。

- 恢复沿用本人、同会话、同授权、已投递及一次认领校验。目标密文绑定租户、安装、员工和根任务，核对原文一致后才能推进。认领和目标切换同事务，重放不延长初始 30 分钟期限。过期清理，删除授权记录时级联清理。
- ACTIVE 可在检查点 PAUSED，恢复回 ACTIVE。追问 WAITING_INPUT，模型中断 INTERRUPTED，取消 CANCELLED。待办或日程子任务入队为 PROPOSAL_QUEUED，批量选择为 WAITING_SELECTION。两者都保留子任务 ID，不能据此推断确认卡送达或业务写入成功。
- 普通轮次成功进入 REVIEW_REQUIRED，失败或结果未知进入 BLOCKED。后续完成判断须比对原始目标、澄清、工具证据和写入回查。此版不产生目标完成结论，也不启动后台续跑。没有新增办公接口或模型调用。
- 迁移 0059 后核验运行账号对新表的读写权限，再统一升级 Worker。旧版不识别带 goal_id 的追问，回滚前排空或等待这类追问过期，保留表可避免丢失目标。降级到 0058 会删除目标记录。

### 2026-12-17 · E-005 私聊只读目标的完成判断（本地实现，待联调）

目标表增加 review_step 和 COMPLETED。完成判断复用现有统一循环的后续决策和加密检查点。模型继续调用已准入工具或追问时无需额外评审调用。模型选择结束时必须声明逐项覆盖关系和空的剩余事项列表。程序按次序拼接原文片段核对原目标，检查每项的工具结果类别和步骤号。仅采纳本轮有完整结果的业务读取，合法空查询可以作为证据。加载工具、历史摘要、权限拒绝和部分数据不能用作完成证据。模型负责语义拆分和充分性判断，程序无法单靠片段拼接发现模型把多件事错误合并为一项。

- 无效结束不保存为成功决策。复用同一检查点纠正一次，允许继续读取、提出待确认写入或追问。仍缺证据或动作重复时进入可恢复中断。达到步数上限时提示拆分并阻止完成。限定目录内的部分结果保留原提示且不签发完成结论。
- 目录消歧只在唯一已选候选与模型明确返回的 DONE 引用一致时认可。多条已核验同群消息需选择待办来源时保留编号，进入 WAITING_SELECTION。写入提议仍走原交接、确认和操作账本，不能以提议入队证明写入完成。
- 校验通过的决策随加密模型步骤保存。服务端记录当前任务的评审步骤，只有该轮成功结束才将目标设为 COMPLETED。普通文本以事务内回复入队为界，卡片投递未知不完成。COMPLETED 不代表客户端已读。未经过统一循环的独立工具保留 REVIEW_REQUIRED。
- 迁移 0060 并重新执行 grant_runtime 后再升级 Worker。新旧检查点摘要和结束协议有区别，切换前先排空执行中的任务。回滚时恢复前版 Worker，降级至 0059 会将 COMPLETED 还原为 REVIEW_REQUIRED 并移除评审步骤列。

### 2026-12-17 · E-005 / E-011 私聊多事项连续执行与回查后恢复（本地实现，待联调）

目标在每个通过 WriteHandoff 交接的独立写入前保存一份短期加密快照。沿用原始目标、时间锚点、已答问题、已解锁领域、候选引用、剩余读取步数及先前证据。使用单独加密用途并绑定本人和子任务，不把授权、操作凭据和原始计划传入模型。未引入新依赖。当前单项写入接入待办和日程，下一步由统一工具目录与模型决定，没有预先指定领域顺序。

- Worker 在私聊调度时每次最多认领一个已有终态的写入。锁定目标行并跳过其他 Worker 已锁定行，核实根请求和子任务在同一安装、员工及私聊。仅当子任务 SUCCEEDED、本人同一委托的账本 VERIFIED 且有回查时间，才按操作 ID 幂等创建内部收件任务。入队与推进目标同事务，重启可从账本继续。取消进入 CANCELLED，终态失败、结果未知或缺少证明进入 BLOCKED。等待用户确认、正在回查时不推进。
- 内部任务不记为新的个人活动。执行前再核对原授权、私聊、目标期限和账本。内部任务直接使用所属目标的快照，不认领用户其他待答问题。使用新的模型检查点，已核实写入用负数步骤区分于只读操作。每次新写入都需单独确认，重复的同领域同参数提议会被拦截。保留原 30 分钟期限，单目标最多 8 个独立写入，快照最多 18000 字节。
- 完成时除原文分段和读证据外，必须覆盖全部已核实写入。已有写入回执时不额外发送重复成功通知。每次成功回查通常增加一次模型决策，无法通过完成校验可纠正一次。模型仍可能误判语义或以不同参数重复提议。批量表单有独立账本和选择语义，本次不把批量 DONE 当作单项 VERIFIED。
- 先执行 0061 和 grant_runtime，再升级 Worker。升级前没有快照的历史提议不补跑。回滚前排空内部续跑任务及带新工作记忆的追问，等待未确认提议处理或过期。降至 0060 将丢弃快照，已核实的外部操作不回滚。

### 2026-12-17 · E-005 私聊查询中断后的证据复用（本地实现，待联调）

- 替代同日要求逐字还原请求的完成协议。按需加载工具时由模型声明有序目标，服务端生成 O1 等编号，依据成功或有效空结果、查询范围和已回查写入分配证据。核对时只接受全部编号各一次且无剩余事项。没有显式计划时保留按步骤编号的证据，语义覆盖仍依赖模型。拒绝原因只记录分类和计数。
- 只读步骤成功后保存参数摘要、范围和有限长度的渲染结果，中断时随原目标加密保存。恢复沿用身份、私聊、授权和有效期校验，返回匹配目标的结果，拦截相同查询。失败和部分结果不能证明完成。独立授权的 Todo MCP 结果不跨轮复用。写入交接清空只读正文和复用标记，防止把写前数据用于写后查询。原有 18000 字节限制仍生效。
- 复用范围限同一已保存中断目标。旧中断没有留存的结果无法补回。无数据库迁移。升级和回滚前排空或等待使用不同完成协议的在途任务及追问过期，切换 Worker 镜像。真实模型选择、渠道授权及钉钉回显待验证。

### 2026-12-17 · E-005 / E-011 私聊待办工具拆分和参数纠错（本地实现，待联调）

- 测试环境在首次提议、自动纠错和中断恢复时均拒绝了无效执行人范围。原始参数未记录，无法判断漏填还是非法值。原表单模式允许单项与批量共用空必填列表，单项指派解析器却要求显式范围。
- 私聊个人待办、指派同事和批量创建分别使用 propose_my_todo、propose_assigned_todo 和 propose_my_todo_batch。调用方仍按通讯录权限和表单开关披露工具。批量要求 2 至 10 项。群来源使用受绑定的原有范围校验。沿用待办网关、个人授权、确认绑定、幂等及回查。批量先插入子任务再关联目标，二者同事务。
- 私聊规划从已准入的工具定义生成字段、类型、枚举、长度和缺失信息。跨字段错误只映射静态提示。纠错报告不包含原始异常、未知键名或业务参数值。同一次选择最多补调两次模型，重复错误要求从原始请求重建调用。重试沿用检查点并重新校验，成功前不保存无效决定。耗尽时将脱敏报告随任务加密留存，继续时复用。纠错只在执行前，不能自动重试外部写入。澄清仍受原有候选范围约束。
- 仅查通讯录的单一候选问题，若补充文本未映射序号，只接受模型明确返回已展示且仍可验证的联系人编号。普通文本不能直接结束。未将此规则扩展到后续写入。
- 无数据库迁移。新旧工具名及参数不完全兼容，升级或回滚前先排空旧检查点和在途追问，再切换 Worker 镜像。已有写入不重放。模型纠错会增加时延和输入开销，依然可能需要用户补充或中断恢复。真实模型及钉钉客户端待验。


### 2026-12-17 · E-005 私聊工具调用前的目标一致性校验（测试环境）

- 默认私聊规划在首次 enable_tools 用结构化对象声明按顺序执行的目标，写入声明动作，创建再声明接收范围、具名对象和数量。区分通用查询、待办状态和日程日期范围。模型负责理解自然语言，Goal Controller 将经过字段校验的首份计划保存在同一目标的加密续跑状态中。后续加载领域不能覆盖它。模型可能从最初就理解错目标，此校验不替代用户确认、目标证据或网关授权。
- 办公工具先按当前准入表解析，随后用已核实写入、查询结果定位待办事项，在模型检查点落库前校验。通用规则覆盖日程、待办、文档、联系人、群和消息。只允许显式声明的只读前置步骤，不将它们计作其他事项的结果。纠错反馈包含目标编号和冲突类型，不复制人员名单或工具实参。模型最多纠正两次。主动澄清和工具加载仍可用。没有结构化计划的旧快照、未按需加载的模式及群内独立路径保留原准入和确认逻辑。
- 无数据库迁移。发布和回滚需排空使用不同工具定义的在途请求，检查未过期目标。测试命名空间沿用现有 Helm 值和发布前迁移钩子，按不可变摘要发布，回退用上一版 Helm revision。外部写入不能通过镜像回退撤销。

- 发布补充。版本 67 的 API 在冷启动期间多次被存活探针重启。版本 68 仅为 API 加入 startupProbe，按 5 秒间隔最多检查 24 次，成功后沿用原有存活和就绪探针。回退若选择版本 66 将同时恢复旧探针配置，需监测冷启动。

### 2026-12-18 · E-005 / E-011 私聊消息引用与待办截止时间（测试环境）

- 仅当目标只有一次消息检索、全局结果唯一且群消息可核实、模型重复提交同一查询时，按已验证的 O1 完成核对，检查点只保存通过校验的结束决策。保留类型化回复，后续引用按原群、消息 ID 和北京时间当天回查，仍要求原回复已送达、同一私聊和有效个人授权。
- 新建待办的首次规划按事项顺序声明 due_times。模型根据原消息发送时间理解相对日期，无时间要求可明确填空值。服务端将计划与草稿逐项转为毫秒比较，遗漏或不一致返回模型重新提案。原有确认与写后回查不变。规划和提案同时误判仍有风险，不能将一致性校验当作自然语言理解的正确性证明。

### 2026-12-18 · E-005 私聊按步骤装配（本地实现，待验收）

以 [agent-loop fc2c84a 第 3 节](https://github.com/Natelu/eureka/blob/fc2c84a/docs/reviews/office-agent-runtime-proposal.md) 为设计基线。直接复用该分支已有的 group_card_summary 处理消息搜索卡片。保留本分支既有的机器人会话过滤和结构化语义判断。上游最新提交只有评审文档，运行时代码由本项目实现。

| 核对的 MiniMax Code 源码 | Eureka 的实现与边界 |
|---|---|
| [assembleTurn](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-runtime/src/registry.ts#L341) | 私聊首轮、续步、追问恢复与写后回查复用 agent/turn.py。按 ToolSpec 过滤本步契约，绑定已有短引用和受限解析器，只注入相关的本地指导。每步重算范围是 Eureka 的业务适配。 |
| [披露计划](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/mcp-disclosure/plan.ts#L95-L191) | 首轮直接提供已准入的读取、澄清与必要的规划入口。沿用 32 KiB 请求上限，不照搬 MCP 搜索、扩展执行及数量阈值。 |
| [runLoop](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/third_party/pi-mono/packages/agent/src/agent-loop.ts#L171-L288) | 沿用原生有界循环，读取结果只回填必要证据。只读处理器在 tasks/read_registry.py 校验，提案交还个人确认、账本与回查。群聊和已有确定性业务路径保持原入口。 |

单项查询可直接读取。复合请求和写入由模型通过 plan_task 提交结构化目标，不再指定解锁领域。GoalConstraints 按首个未完成目标、动作和缺失的前置证据限制工具。前置证据按目标编号隔离，部分结果不能据此放行后续写提案。日期、对象、数量与截止时间继续在 goal_policy 中校验。每次执行仍由 Gateway 校验委托和资源权限。规划不等于授权，也不能证明模型理解了全部需求。

使用 tests/test_deferred_tools.py 的 _caps()，按 len(json.dumps([t.function_schema() for t in tools], ensure_ascii=True)) 离线统计。原领域首轮 2 项 5241 字节，解锁日历后 5 项 12315 字节。新首轮 11 项 14904 字节，已有 calendar_today 目标时 2 项 2507 字节。首轮更大。定义大小不含对话、提示和结果，无法直接推断实际 Token、时延或成功率。

Worker 通过 ChatPlanner.from_env 创建模型客户端。未设置 EUREKA_DEFERRED_TOOLS_ENABLED 时采用新装配，显式 1 保留领域加载，显式 0 保留旧的直接装配。切换前先排空使用旧协议的目标、追问和检查点，避免在途任务用另一套工具快照重放。回退同理，排空后设置为 1 并重启 Worker。尚未验证混合版本恢复，不重放结果未知的写入。

### 2026-12-18 · E-005 多目标遗漏与模型自修复（alpha 试点）

版本 72 的首轮允许直接查询，首个结果又将后续工具限制在同领域。未声明目标时，完成核对只能看到已执行的读取，可能漏掉其他请求。重复调用进入检查点后才被循环拒绝，用户收到中断通知。

- 多个业务领域可用时，首轮只给 plan_task、澄清和获准的写入进度查询。由模型声明完整目标，不根据关键词或正则判断是否复合请求。运行时仍按当前目标、已验证证据和权限装配后续步骤。多领域账号的单项查询也会多一次规划。单一业务领域保留直接读取。
- 当前私聊运行时对同一决策共用首次选择加至多两次修复。重复读取、未开放工具、目标冲突、无效参数、无效 JSON 和提前结束均在保存决策前处理。反馈仅使用已知字段、目标编号及受控提示，规划日期和创建字段按目标位置反馈。已执行的业务结果继续使用，不重放外部写入。权限、接口失败和未知写入结果不交给模型重试。修复用尽后保留中断恢复。
- 版本 72 遗留的无计划中断读取恢复时，先要求补全原始目标，复用已验证读取。该迁移只覆盖保存了读取证据且没有已执行写入的情况。模型仍可能一开始就漏填目标，真实调用次数与耗时需继续观察。

### 2026-12-18 · E-005 可选规划、按需发现和直接读取（alpha 试点）

本条取代版本 74 多领域首轮强制 plan_task 的策略。参考 [agent-loop 的 ReadHandler.available](https://github.com/Natelu/eureka/blob/fc2c84a/src/eureka/tasks/composed_read.py) 和[简单任务策略](https://github.com/Natelu/eureka/blob/fc2c84a/docs/reviews/office-agent-runtime-proposal.md)，结合 MiniMax Code [plan.ts](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/mcp-disclosure/plan.ts) 与 [loading.ts](https://github.com/MiniMax-AI/minimax-code/blob/787f87af8420e55fb7f3c51e254db696e6eb3ab2/packages/agent-tools/src/mcp-disclosure/loading.ts) 中常用工具直接提供、延迟工具通过受限目录加载的机制。

- 允许直接读取或显式规划。首轮读取参数 remaining 只声明尚欠的结果类型，不指定执行顺序或接口。运行时把这份声明与已验证证据分开。工具参数解析后移除该元数据，不传给钉钉，不改变读取去重键。旧响应缺失该字段时保留跨域工具，并要求终态核对 requested 与证据，不能仅凭已有步骤 ID 收尾。
- 每步按能力、绑定实体、文件夹范围、任务状态和前置证据过滤 Handler。单项日程或待办显式声明无后续目标且查询完整时，用本地固定核对检查点结束，无需额外模型核对。无计划首读不再锁死后续领域。明确依赖计划仍执行原有作用域、目标、人员和日期校验。
- 未规划时，tool_search 从当前授权的提案目录按确切名称选择一个工具，后续步骤重新装配并重新检查权限。查询不完整时不开放依赖它的已声明写入。目录选择不能批准业务写入，原确认卡、幂等和结果回查保持。这里未接入任意 MCP 服务器、语义检索或用户脚本。
- 继续使用同一次决策首次调用加至多两次修复。模型仍可能错误地把复合需求声明为单项。实际测试关注漏项、完成核对、确认卡执行人和端到端耗时。保留仍有调用者的旧模式开关，删除未使用的 initial_tools、副本导入和强制补计划路径。

### 2026-12-21 · E-005 单聊首轮工具精简（本地验证）

将未规划时的 tool_search 目录扩展到查询、操作进度和写入提案。全能力普通单聊首轮只直接提供日程、待办、关键词消息搜索、澄清、可选规划和目录发现。目录仅列当前允许的名称，显式计划按当前目标和前置条件直接装配。三项常用查询是初始选择，尚无生产使用频次统计。

同一任务可保留多个已加载名称，每步和重放仍检查当前权限、已验证群、文档及文件夹范围。加载不产生业务证据，第一次业务读取仍需声明 remaining。进度工具仅在业务操作前按需加载。写入确认和每次模型决策最多两次修复保持不变。每次发现占用一步，长链路可能更早达到八步上限。

### 2026-12-21 · E-004 / E-005 按安装开启功能，员工分别授权

负责人明确允许当前企业安装内能使用机器人的员工使用已开启的功能。移除私聊、日程、待办及 DWS 的员工名单配置。应用范围由钉钉侧管理。群聊公开回复范围独立，不能由个人授权推断公开访问权限。

服务端验证企业、安装、机器人和员工身份。功能开关显式开启后采用安装级范围，内部定向操作仍能收窄到指定主体。任务领取不再按部署名单过滤。个人授权、令牌身份和资源访问检查、撤权、卡片与请求者绑定、幂等及回查继续生效。原有授权缺少新增范围时引导重新授权，独立 Todo MCP 仍单独授权。名单为空或旧 Secret 存在均不能限制新版员工范围，发布前须核对应用范围和写入开关。

## E-OPS-001 · 内网只读运维台与可重复回归（Accepted：选型；alpha 启用待验证）

### Alpha 公网运维入口增补 · 已获负责人批准

仅 Alpha 复用既有 HTTPS 域名的 /alpha/admin/，由独立 Deployment、ClusterIP 和精确路径代理提供，替代原方案对该试点的内网限制。未改变其他环境。服务端以钉钉企业应用验证员工身份，使用已有安装白名单。缺失、空或无效名单均拒绝。白名单三位成员在运维台有同等审阅权限，读取前记录个人假名审计。网页授权采用一次性 state 和浏览器绑定，五分钟过期，不持久化用户令牌。原有业务回调、个人委托、机器人准入保持独立。

### E-OPS-001 阶段一、二 · Alpha 试点增补

负责人批准仅在 alpha-eureka-dev 覆盖当前安装的单聊和群聊请求。保留业务表为受理、任务和投递的事实来源，0064 在 eureka_ops 建只读视图与限时密文表，不延长业务临时密文寿命，不向运维账号授予业务表或凭证表权限。用 task_id 关联各进程，避免历史 trace_id 缺失。内容读取单独校验个人审阅凭据并先提交审计，统计账号不能读取密文。密钥和连接由 Secret 注入。详细采集与普通事件分队列，均可丢弃，不能作为评测通过的唯一证据。Alpha 的容器运行时卷无 PVC 保障，不重建数据库 Pod。迁移到 eureka-dev 前独立处理两条 0054 历史和备份恢复验证。

React/TypeScript/Vite/Ant Design 作为内网运维工具，复用同镜像 FastAPI 静态服务及 PostgreSQL 独立 ops schema；不改变 V2-001 所定义的用户业务入口。采集有界、可关闭、异步写入；评测由独立本机/CI Runner 执行，禁止生产重放。替代方案为复用现成 Grafana；首版以可排查的 QA/过程/结果轨迹和逐条回归对比优先。Ant Design 复用表格及时间线，Vite 只在构建期增加 Node。部署前需批准内网路由、角色及隔离测试范围。见 [设计与操作说明](../ops-admin.md)。

### 2026-12-21 · E-005 进度卡恢复与日程参数纠错（本地实现，联调待验）

- 以任务 ID 定位原进度卡。更换执行者时重新校验安装、任务和租约，在事务中消费进度卡收尾资格，事务外只发送固定中断提示。恢复任务通过已有 Outbox 交付，不新建进度卡。撤回、主动暂停和已预留最终投递的任务沿用各自路径。异常仍向上抛出，保留原有检查点。没有新增表、依赖或权限。
- 收尾请求响应未知时不盲重试。事务提交后进程若在发送前退出，或钉钉未接受更新，客户端仍可能显示旧占位卡。已结束的历史任务不会自动补发。
- 同一决策最多三次请求。优先反馈已提供字段的问题，再列缺失的必填键（含可空键），最多五项。仅使用可信字段名和固定提示。单条日程参数连续两次校验报告相同时，最后一轮仅保留原已准入的日程创建和澄清工具，并拒绝范围外调用。目标冲突和权限失败不走该分支。

### 2026-12-21 · E-005 换时间卡重置（本地实现，钉钉待验）

- 公有表单沿用 MULTI_CHECKBOX_GROUP 提供重置选项。独立按钮版使用 scripts/build_reschedule_template.py，在钉钉搭建器导入生成的 JSON，预览并发布后仅给 Worker 配置 formCard.rescheduleTemplateId（EUREKA_RESCHEDULE_TEMPLATE_ID）。基于 https://github.com/soimy/openclaw-channel-dingtalk/blob/main/docs/assets/dingtalk-ask-user-card-template.json 的 MIT 授权设计，分发时保留上游许可。
- 模板关闭外层点击回调，复用确定和取消事件，新增重置请求携带 reset_time。服务端核验原卡、当前委托及专用签名。原卡一次性消费，沿用原草稿、推荐时段和绝对到期时间，经已有私聊 Outbox 发出空白选择卡，不依赖客户端重置本地控件的能力。重置不授权任何日程写入。

## MERGE-01

2026-12-22 · 本地合并决策，待集成验证。第一父提交为 `agent-loop@3586b04`，第二父提交为 `codex/merge-agent-loop@3811b4c`。

- 统一采用现有 Goal Controller、按需工具披露、私聊会话引用和写入确认。固定步骤只接受本次提供的工具，回放时再次比对工具和参数。保留统一流程中的群消息、文档、视频会议、选人和改期实现。场景工具试验记录见 [历史验收](../evidence/E-005/scene-tools.md)。
- 将指定群检索的证据校验移入统一循环。直接读取和检查点回放复用相同的日期计算，校验原词、发送人、日期、绑定群和各命中会话。拒绝不匹配的结果，保留部分覆盖标识。任务可以在获准范围内发起下一次独立检索。
- 记忆使用 `session_turns`、`agent_goals` 与 `clear_private_memory`。保留 `0054_merge_agent_loop` 到 `0063_ops_admin` 的既有链及配套权限，避免并行清理命令和互相覆盖的数据库约束。原有部署的已发布迁移不作改写。
- 合并时仅覆盖 0063 所在的版本链。发布前先只读核对目标库的 `alembic_version`。已确认 `20261222-a7f2` 在 `0054_conversation_memory` 处失败，生产迁移严禁用 stamp 跳过版本。

### 0054 兼容迁移

- Helm 迁移和独立迁移 Job 使用 `python -m migrations.upgrade`。入口以事务级 advisory lock 串行处理迁移。仅在数据库当前唯一 revision 为 `0054_conversation_memory` 时，加载 `migrations/legacy_versions` 中未改写的原发布脚本，以正式 Alembic downgrade 回到 `0053_private_write_status`，随后走统一链到 `0064_legacy_clear_history`。其他已知旧版本沿统一链升级。
- 降级前在同一事务内暂存旧清除事件键和回执整行。0064 将事件转换为 `clear_private_memory`，保留原始事件、任务及回复交付元数据。清除事件与上下文时间相等时也拦截该上下文。旧 `conversation_turns` 密文格式与 `session_turns` 不兼容，升级时淘汰旧投影，保留短期记忆的清除边界。
- 发布钩子在同一事务内授予运行角色权限。迁移或授权失败均保留旧库版本及数据。0064 降至 0063 时保留已转换的记录。若已提交迁移又需恢复旧应用，使用发布前备份及与 0054 匹配的已验证镜像。授权发布前应排空并暂停旧版写入，恢复前核对升级后增量与外部副作用。Helm 应用回滚无法恢复数据库。

### 2026-12-22 · C08、C09、C14 只读查询契约

- 单聊消息检索保留显式标记并加引号的关键词，首轮与续搜执行前统一绑定。开放主题搜索继续由模型选择查询词，结果范围沿用现有校验。
- 待办条数限制只作用于输出和短期引用。完整分页的筛选后结果用作总数，分页不完整只显示已查到数。
- `/find-doc <关键词>` 固定派发统一只读 Loop 的文档搜索工具，复用 DWS Doc MCP、个人授权、安装准入和结果呈现。旧 OpenAPI 知识库通道及旧端点变量已退役。文档开关维持默认关闭。


## CHAT-01 · 对话决策与证据展示

2026-12-22，用户同意在现有 Unified Agent Loop 上实施。

- Accepted（首个切片）：统一私聊入口支持明确的 REPLY 契约；不增加意图分类模型调用，不建设新 Harness。无工具回复与 FINISH/CLARIFY/PROPOSE_WRITE 分离；历史无契约 stop 不被解释为用户回复。模型仅在可直接回答时输出有界 `{"reply":"..."}`，通过原加密检查点和当前委托 Outbox 交付。会话历史标记为不可信参考，非业务证据。
- Accepted（首个切片）：分析请求由模型选择已准入展示策略，事实由服务端根据完整工具证据计算；日程概览合并重叠区间、明确主日历边界、保留编号列表。独立查询快速路径保持一次模型调用，复杂读取可在目标审查时选择概览；展示偏好不进入业务读取缓存键。
- Pending：在真实模型与钉钉单聊中测量自然对话、隐式上下文与多轮正确率、工具误触发、澄清次数和耗时；日程首样板验收后再扩展待办、文档及消息的跨源结论，避免不受证据约束的自由文本声称任务完成。
- 回滚：不新增依赖或数据库迁移；回退本次代码及对应文档。跨版本续接须复验（旧代码不会识别新 REPLY 内容，但不得越过确认边界）。未推送、未部署、未执行真实业务写入。

[E-005 / CHAT-01 验收记录](../evidence/E-005/chat-01-conversation.md)
