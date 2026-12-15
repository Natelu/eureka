# E-005 私聊短期记忆验证记录

2026-12-15，IN_PROGRESS。仅使用合成数据、真实临时 PostgreSQL 和替代的模型及钉钉服务。未向企业发送消息，未部署到 K8s，未验证真实模型能否稳定识别指代。

## 实现边界

- `tasks/inbox.py` 在私聊模型请求及控制命令入库时用会话锁确定顺序。`tasks/leases.py` 保留员工配额，检查是否存在更早的未完成同会话任务。`tasks/delivery.py` 跳过正在等待前序回复的任务。不同员工可由不同 Worker 处理。单个 Worker 仍按原循环运行。
- `tasks/session_memory.py` 使用原租户、安装、员工、私聊、授权及任务绑定，按收件顺序读取有效前缀。`agent/session.py` 生成只含已知字段的模型视图。`agent/planner.py` 为当前消息、工具和输出保留预算。历史占序列化请求最多 768 字节，最早的记录整轮移除。
- `tasks/model_query.py` 与 `tasks/model_read_outcomes.py` 在提交结果时记录五分钟加密快照。未知卡片、未受理或追问之后才被受理的文本、过期或替换的授权均无法供后续引用。模型检查点绑定历史视图。没有保存原始提问、办公正文或跨会话摘要。
- `tasks/doc_read_reply.py` 将完整检索结果按显示顺序编号。`tools/doc_tools.py` 仅向有可用文档的下一轮开放 `position` 参数，由 `tools/proposals.py` 和 `tasks/model_tool_executors.py` 传递已验证选择。通过原 Gateway 执行 C10。切换话题后不能隔轮沿用旧编号。
- `migrations/versions/0056_session_turns.py`、`apps/grant_runtime.py`、`identity/vault.py` 与 `scripts/e005-preflight.py` 分别负责建表和索引、最小权限、加密及上线前检查。库表迁移依赖同一工作区的 0055。运行角色需刷新权限。回滚先恢复应用，保留表至快照过期后再安排清理。

## 本地验证

使用项目虚拟环境的 Python 3.12，pytest 每次使用独立的临时目录。以下命令省略各次随机生成的 `--basetemp` 值。各轮有重叠，不累加通过数。

- `python -m pytest -q tests/test_session_memory.py tests/test_agent_model_metrics.py tests/test_agent_runtime.py tests/test_dws_docs.py -x` 通过 66 项。含 13 项短期记忆用例。验证独立连接及 Planner 读取，卡片与文本受理时间，换员工与换私聊，过期、密文损坏、换授权、未知投递，业务调用前再次复核，窗口预算和切换话题。日程追问的模型选择为合成的次日查询，断言日期范围与前一轮模型视图。
- 独立源码快照运行 `python -m pytest -q tests/test_inbox_postgres.py tests/test_session_memory.py tests/test_helm_image_placement.py tests/test_dws_docs_postgres.py -k "cancel_latest or paused_request or shared_robot or quota or calendar_follow or delivery_concurrent or release_hook or session_memory or dws_docs_postgres or write_progress"` 通过 40 项。包含 Helm 迁移钩子及数据库升级。此轮在新增日程追问用例之前。
- 较早的回归发现撤回测试依赖主动插队。调整前置条件，运行态在前序任务结束后创建，保留排队态、领取锁竞争及预留最终回复的断言。一次数据库启动超时后已停止该临时实例。时间换算与项目一致使用 Python 的上海时区。
- 最终单独执行 `python -m pytest -q tests/test_inbox_postgres.py -k "cancel_latest or paused_request or model_query_quota or shared_robot_isolates_concurrent_calendar_reads or delivery_concurrent"` 通过 13 项。另经 `python -m alembic heads` 确认唯一版本为 0056_session_turns，`git diff --check` 未发现空白错误。未做全量回归。
- Git 基线为 a9583dc。0055 与相同文件中并行修改的文档流程尚未提交，当前保留本地工作区改动，未推送。
