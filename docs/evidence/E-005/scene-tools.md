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
