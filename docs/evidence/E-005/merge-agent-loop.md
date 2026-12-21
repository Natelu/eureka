# E-005 · Agent Loop 本地合并验收

2026-12-14 · 本地合并 DONE · 未部署，未进行钉钉真实业务读写。

## 范围与版本

从 `codex/pre-agent-loop` 的 `c52f629` 创建 `codex/merge-agent-loop`，合入 `origin/agent-loop` 的 `94653a7`。共同祖先为 `1a1ea5b`。两边分别有 41 和 113 个独有提交，Git 标出 41 个冲突文件。保留两条历史，第一父提交是原本地版本。用 `git log --merges --first-parent -1 --format="%H %P" codex/merge-agent-loop` 定位合并提交及父版本，用 `git diff --name-status c52f629 codex/merge-agent-loop` 查文件范围。

## 取舍与验证入口

| 功能 | 合并后的行为与原因 | 重点用例 |
|---|---|---|
| 任务与模型 | Worker 用 `tasks/model_query.py` 处理请求。复用 Agent Loop 的执行策略、预算、加密检查点、暂停、继续、取消和追踪。保留本地的工具准入、群上下文和引用草稿。`profile_check.py` 负责身份查询。 | `test_inbox_postgres.py`、`test_e005_runtime.py` |
| 身份和投递 | 保留本地两小时闲置失效规则。委托刷新不延长活动窗口。多员工按请求主体检查准入。回复、写入和回查绑定原委托，撤权或替换后停止。保留消息回执、进度卡、最终卡和 Outbox 后备投递。 | `test_dws_contacts_postgres.py`、`test_dws_mcp_postgres.py` |
| 群与消息 | 保留群详情、群成员核验、引用转私聊、未读和提及搜索。合入有预算的续搜、跨消息引用和消息转待办。复用本地时间范围和机器人消息过滤。 | `test_group_interaction_postgres.py`、`test_dws_messages_postgres.py` |
| 文档 | 保留个人文档标题匹配、多格式正文和卡片点选。指定知识库保留节点权限复查、编号追问、证据比较与转待办。两个搜索工具的授权范围独立。 | `test_dws_docs_postgres.py`、`test_inbox_postgres.py` |
| 日程 | 常规修改保留合并后的管理工具。对上一轮日程的改期追问只提供改期工具，服务端约束到原会话和候选。保留群邀约、同事消歧、多人日程与单选卡、确认和回查。 | `test_meeting_invite_postgres.py`、`test_calendar_modify.py`、`test_inbox_postgres.py` |
| 待办 | 保留个人及多人指派、批量新建、修改、完成、重开和删除。接入条件查询、写入状态、独立 Todo MCP 复核。完成后展示对应操作的回查结果。 | `test_todo_write_lifecycle.py`、`test_todo_write_postgres.py` |
| 升级 | 保留两个分支的修订号。调整八个涉及共享约束的迁移，重建约束时只携带另一条历史中已存在的已知取值。`0054_merge_agent_loop` 统一两条历史，补齐个人文档投递类型。 | `test_merge_migrations.py` |

## 本地证据

- 采用 Python 3.12、项目锁定依赖、临时 PostgreSQL、Git Bash、Helm 和锁文件中的 `runtime-poc` 依赖。Windows 运行时对测试用 pgserver 的 `pg_ctl` 等待上限从 10 秒调到 120 秒。数据库持久化配置使用默认值。该等待调整仅存在于本地测试进程。
- 先运行两边的原始测试。Windows 环境暴露了脚本启动、进程终止、文件描述符、数据库工具路径与可选依赖问题。合并后覆盖了 Windows 子进程、Worker 强制终止恢复、数据库备份恢复和 Helm 离线模板验证。对外服务使用合成响应。
- 两边测试函数按文件名和函数名去重，321 和 285 个函数并集为 395 个。合并后保留全部函数，增加分支升级、旧版投递和待办委托更换的回归测试。参数化场景按 pytest 实际收集计算。
- 完整回归按节点核对，共 873 项通过，0 项遗漏、0 项跳过。其中 383 项来自 PostgreSQL 测试文件，13 项为 Helm 测试。通过测试入口调用 `pytest -q -ra --tb=short -vv --disable-warnings -x`，多轮数据库测试同时运行时并发队列用例在准备阶段等待 10 秒后报 `BrokenBarrierError`，该轮前 710 项通过。待其他测试进程退出后，按 `python -m pytest --collect-only -q` 收集的节点清单，用 `pytest -q -ra --tb=short -vv --disable-warnings @rest.txt` 运行未通过或未执行的 163 个节点，全部通过。按节点逐一核对两批通过清单与完整清单一致。
- 另以 `pytest -q -s tests/test_inbox_postgres.py::test_concurrent_queue_load_with_runtime_role` 独立复跑，保留原连接超时、线程等待和断言。8 个接收线程、4 个队列线程处理 64 个独立事件和 128 次重复投递，重复发送和错发均为 0。56 项受理，8 项按故障注入预期保持未知。该结果只验证合成数据下的队列行为。
- `python -m alembic heads` 仅返回 `0054_merge_agent_loop`。两条有历史数据的升级用例覆盖群交接、暂停回复、日程选择、文档阅读和待办创建。
- 另用两个原始提交的迁移脚本分别建立旧库，再用合并版升级，并与合并版全新建库对照。三者均有 213 个列定义、153 个约束和 45 个索引。命令、回复模板、批量选择类型三项检查约束的枚举顺序不同，排序比对后定义一致。本次未连接任何外部数据库。
- `git diff --cached --check` 通过。`helm lint deploy/helm/eureka` 通过，另用合成镜像仓库和摘要复核通过。Helm 测试在本地渲染或使用替身。未访问集群。

## 部署前与回滚

1. 本次不推送、不构建发布镜像、不部署。模型及平台交互使用合成数据，部分原有流程仍使用规则判断条件待办、消息引用或时间澄清，未完成全量自然语言路由改造。未复验真实授权、多人权限、客户端卡片、混合版本 Worker 或线上在途任务。历史真机结论仅对当时版本有效。
2. 上线前核对目标集群、命名空间、镜像与授权，备份数据库，确认版本和在途任务。旧群回复可能来自目录、消息或个人文档。旧密文没有类别时仅在三项权限都有效的情况下发出含数据的回复，权限不足需重新查询。建议先排空旧回复，防止用户错过结果。
3. 本地可直接切回原分支。共享分支的代码回滚应以合并提交第一父版本为基准。数据库回滚需事先演练，遇到新增类型的存量记录不能自动降级。若已发生外部写入，先核对操作账本与回查结果，禁止盲目重发。

## 2026-12-18 后续移植

[筛选项、提交来源和验证范围](agent-loop-port-2026-12-18.md)。只合入独立能力与已用修复分支；未合并整个上游分支。
