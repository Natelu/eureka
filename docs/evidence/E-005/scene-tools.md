# R2 办公工具场景与关键验证 · 2026-12-17

当前工作树 Tool Registry 包含 18 个语义 ID、24 个契约，含既有写入提案与分析工具。下表按语义 ID 计数。分类不代表外部权限已开通。

| 场景 | 数量 | 能力与边界 |
| --- | ---: | --- |
| people 通讯录 | 2 | 本人资料、联系人检索 |
| groups 群组 | 1 | 可见群搜索 |
| messages 消息 | 3 | 群历史、关键词检索、原消息上下文 |
| documents 文档 | 2 | 复用文档检索与正文读取，沿用原试点与跨源流程 |
| calendar 日历 | 6 | 区间读取、会议详情、创建及批量创建、修改、取消提案 |
| todos 待办 | 2 | 本人列表及筛选、创建提案 |
| evidence 证据 | 2 | 群讨论分类、摘录冲突报告 |

新增能力使用明确问法绑定到固定契约，未向首轮模型开放任意资源 ID。群历史复用只读循环。仓内 group-message-review Skill 按消息搜索工具可见性加载。本轮未完成 R2-C 全部评测。

| 用例 | 行为和限制 |
| --- | --- |
| 张三昨天在合成群里说了什么？ | 在获准的群历史范围内匹配显示名，同名无法区分。 |
| 第一条消息的上下文 | 按上一轮单聊已展示顺序定位，复查原群当天消息，最多前后各三条。定位不唯一或顺序无法核实则拒绝推断。 |
| 今天有哪些待办到期？ / 查询逾期的高优先级待办 | 默认未完成，按收件时间筛选。支持明天、本周、未取得截止时间。保留上游不完整状态。 |
| 第一场会议详情 | 最近有效的本人日历列表按展示顺序解析，要求完整且不超过十条。最多显示十个可见参会人姓名。 |
| 明天下午有哪些空档？ | 默认至少 30 分钟，全天查询默认 09–18 时，下午 12–18 时。仅本人主日历，最多三段，日历不完整时不判断。 |

本地执行以下关键用例，最终 10 passed。使用合成 Provider、本地 PostgreSQL、模拟卡片和加密回复检查。未验证真实 DWS 消息标识跨接口一致性、参会人字段覆盖、真实文档权限或 Eureka 客户端投递。未运行完整回归或部署。

```sh
.venv/bin/python -m pytest -q tests/test_office_queries.py \
  tests/test_dws_messages_postgres.py::test_scene_reads_in_private_worker \
  tests/test_dws_messages_postgres.py::test_locked_group_loop_resumes_saved_observation_once \
  tests/test_dws_messages.py::test_group_messages_tool_parser_and_planner_gating \
  tests/test_tool_registry.py::test_shadow_matches_read_only_request_and_preserves_legacy_alias --tb=short
```

## 2026-12-17 Eureka 单聊真机验收

范围为获准员工在 Eureka 机器人单聊内的只读请求。客户端逐条核对聊天标题、发出的问题与回复，使用本地文字识别，只记录脱敏结论。服务端按收件时间关联 Worker 日志中的 trace 前缀与安装内只读 SQL 任务状态。未向群里发消息，未创建或修改业务数据。

### 首次发布

agent-loop 本地提交 `314e6da`。执行 `make test lint`（761 passed），`make build push`、`make deploy APPLY=1`、`make smoke`。kubernetes-admin@kubernetes / eureka-dev / eureka-v2 revision 34，镜像 20261217-314e，摘要 `sha256:1830aeb77423bcc405350b8c120f763d154ea44642cbe9bd99bb932164e1584d`。服务端预演、实际升级、live 和 ready 通过。API、Bot 各 1/1、Worker 2/2，核对镜像一致。Worker 开启模型，配置引用 Secret，两个运行进程均有模型参数。初始预检有效委托数为 0，后续本人日历请求实际成功。

| 北京时间 | Trace 前缀 | 请求和执行证据 | 客户端观察 |
| --- | --- | --- | --- |
| 16:31:41 | 01232a47 | 今天日程，模型选择 workplace.calendar.list_events，ok | 主日历卡片显示日程。后查出两场均已取消 |
| 16:32:17 | 10c1e64f | 第一场会议详情，workplace.calendar.get_event，FAILED，Outbox ACCEPTED | 提示未能核实。核对上游详情 HTTP 200，ID 一致，状态 cancelled |
| 16:32:41 | 968a4708 | 明天下午有哪些空档，workplace.calendar.list_events，no_match | 展示北京时间下午空档和最多三段提示 |
| 16:32:52 | d621c26f | 今天有哪些待办到期，workplace.todo.list_tasks，ok | 返回筛选后未查到的提示 |
| 16:33:04 | 6d46f539 | 查询逾期的高优先级待办，workplace.todo.list_tasks，ok | 显示已逾期的未完成待办 |
| 16:33:26 | ccb7cf1e | 按本人显示名查机器人测试群最近 14 天发言，workplace.groups.read_messages，ok | 有带日期的消息和显示名匹配提示 |
| 16:34:34 | a174d656 | 第一条消息的上下文，workplace.messages.read_context，原群回查 workplace.groups.read_messages，ok | 出现相邻消息和原消息标识 |

除首次详情外，上表任务均 SUCCEEDED，卡片 ACCEPTED。按人查询和上下文均结束于 goal_satisfied。仅首条是模型选工具，其余为固定路径。群消息按显示名匹配，未证明同名人员区分或跨午夜关联。消息来自测试群历史，未验证真实业务讨论总结。

### 修复与最终验收

在原授权范围内经 Gateway 检查当日日历列表，两个实例均有 `status=cancelled`。此前列表忽略该字段，详情拒绝展示已取消的实例。提交 `f01dfa5` 修改 src/eureka/integrations/dingtalk/calendar.py，在分页解析时排除明确取消的条目，保留其他条目及分页游标。tests/test_dingtalk_calendar.py 覆盖全取消和后续页有有效日程两种情况。

执行 `make release APPLY=1 KUBE_CONTEXT=kubernetes-admin@kubernetes NAMESPACE=eureka-dev RELEASE_NAME=eureka-v2`，762 passed，Helm 检查、服务端预演、升级和 API live/ready 均成功。revision 35，20261217-f01d，摘要 `sha256:429945467b24cd4b4b93d8dbf9878355d7e18d4c0a2523adbef3ee6f7304bb28`，API 1/1、Bot 1/1、Worker 2/2 均核对同一摘要。无新增迁移。未执行回滚，回退至 revision 34 会恢复取消实例误展示问题。

| 北京时间 | Trace 前缀 | 服务端 | Eureka 单聊 |
| --- | --- | --- | --- |
| 16:37:41 | 63543b22 | 模型选择 workplace.calendar.list_events，no_match | 今天没有日程，已取消的两场会议不再出现 |
| 16:38:04 | d5b90af8 | 模型选择 workplace.calendar.list_events，ok | 另一日期返回两场有效日程 |
| 16:38:20 | 9d5a69c7 | 固定 workplace.calendar.get_event，观察已发起，任务成功，Outbox ACCEPTED | 第一场会议详情的标题、开始时间与列表第一条一致，与第二条不同。显示参会人栏，地点显示未取得 |
| 16:39:04 | 82b176de | 固定 workplace.calendar.list_events，no_match | 今天下午空档为 16:40–18:00，起点为收件时间向上取整至分钟 |

四条任务均 SUCCEEDED，三条日历列表或空档卡片均 ACCEPTED。详情未单独记录 agent_tool_result，以上依据决策、派发、任务状态及客户端交叉确认。另经同一员工的 DWS 待办 Gateway 只读回查，按前述两条消息收件时间独立计数，今天到期未完成 0 条、逾期且高优先级未完成 1 条，与卡片相符。回查是稍后读取，非原查询快照。

验收结论为六个新增场景在单员工单聊下通过。会议地点有值时的展示、参会人完整性、同名消歧、跨员工隔离、关键词搜索命中后跨接口定位均未在本次证明。未扩大整体能力矩阵状态。

## 2026-12-17 C18 视频会议模块（本地）

第八个场景 video_meetings，增加两个固定只读工具。原日历预约仍由用户确认后执行。当前不自动入会、不即时呼叫、不执行会中控制。

| 单聊示例 | 工具与预期 |
| --- | --- |
| 明天下午三点到四点预约一场钉钉视频会议，主题是项目周会 | 复用已有日程提案，核对确认卡上的视频会议选项，确认后走原账本及回查 |
| 今天有哪些视频会议？ | workplace.video_meetings.list 按北京时间读取本人主日历，按 onlineMeetingInfo.type 筛选。支持昨天至后天、本周、下周及 YYYY-MM-DD |
| 第一场视频会议的入会信息 | workplace.video_meetings.join_info 复核最近一次本人单聊完整日历列表中的展示序号，详情已取消时不返回链接。仅接受 meeting.dingtalk.com 下 /j/ 指定格式的 HTTPS 短链接 |
| 第一场视频会议详情 | 复用日历详情，普通详情不附带入会链接 |

无标记只说明未找到标记；超十条或读取不完整时提示缩小范围。测试使用合成数据和本地 PostgreSQL，涵盖权限拒绝、取消、链接校验、列表筛选、追问、部分结果、帮助披露及既有预约回查。尚无本次版本的真机证据，需核对钉钉列表与详情的字段和私聊显示。真实预约须使用明确获准资源。
