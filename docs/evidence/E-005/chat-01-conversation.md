# CHAT-01 · 私聊对话智能首个切片

- 基线：本地 agent-loop `ca27daf`。
- 范围：统一私聊运行时，保留现有工具准入、任务租约、加密检查点、Outbox、写确认和回查。无迁移、新依赖、远端发布或真实钉钉操作。
- 状态：IN_PROGRESS，**本地合成通过，真实模型与客户端尚未验收**。

## 本地证据

1. `tests/test_p2_p3_agent_loop.py`：自然回复契约、无工具、旧 stop/格式不合法不被当作正文、目标审查、日程重叠区间合并、部分和拒绝结果禁止概览、展示偏好不改变读取身份。
2. `tests/test_unified_agent_loop_postgres.py`：真实本地 PostgreSQL Worker/Outbox，确认单次模拟模型回复、无业务写账本、重启从检查点复用文本；后续会话可见已交付的短期回复。两个日程投递分支（AI 卡片/文本）保留原列表及由服务端计算的占用时长，零真实写入，快速路径仅一次模型决策。
3. `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider`：1106 passed / 51 skipped（59.25s）。此后修正展示字段不得影响旧读取指纹；`tests/test_p2_p3_agent_loop.py -k 'presentation or private or overview'`：16 passed / 10 deselected。此前相关模块回归 158 passed / 2 skipped；新增真重启与概览分支定向 4 passed。

## 用户自然表达验收（发布后）

使用同一已授权测试员工和实际配置模型；不要将下面的预期当作真实模型已通过的结果。记 task_id、模型决策类型、工具调用次数、结果状态、实际回复、耗时；隐私字段脱敏。任何有真实写入的请求在确认草稿阶段停止。

| 请求 | 预期 |
|---|---|
| 谢谢，辛苦了 | REPLY；零办公工具，不回帮助 |
| 你能帮我做什么？ | REPLY；能力与限制清晰，不冒充已查数据 |
| 帮我看看今天有哪些日程 | 查询本人主日历、列清单、时区和范围明确 |
| 今天忙不忙？ | 读取本人主日历；选择 calendar_overview，合并重叠时段、保留清单 |
| 那明天呢？ | 根据上轮延续日程查询，不丢日期 |
| 那下午呢？ | 理解隐含日程与原日期；若范围不明确，聚焦追问 |
| 明天找个时间聊聊 | 获取已有日程或澄清必要信息，不虚构参会者、不写入 |
| 就按第二个时间安排 | 仅基于已验证候选，待确认草稿、零业务写入 |
| 授权失效后查询 | 不报告旧私有内容或成功；按现有授权提示处理 |
| 搜不到文档/部分返回 | 区分空、部分、权限不足和失败，不假装得到完整证据 |

P0：零工具聊天、实际任务不被闲聊错过、确认与权限零回归。P1：隐含上下文与澄清正确性。P2：先在日程样板真实验证后，扩展待办、文档、群消息的证据驱动综述；当前不宣称通用自由文本生成已完成。记录正确交付率、正确停止率、工具误触发率、澄清轮次及端到端耗时；合成 mock 结果不能代表模型能力收益。

## CHAT-02 · 2026-12-22 真机回归

- 用户单聊发「你好」返回帮助卡，点击查询按钮无响应；仅查看脱敏回调状态，10 次回调被拒绝（model question cipher unavailable）。API 部署缺少 EUREKA_MODEL_QUESTION_KEY 环境变量，Worker 有对应变量，群交互关闭。未读取密钥或业务数据。
- 根因：api.yaml 将问题密钥引用错误地绑定到 groupInteraction.enabled；已修正为 model.askEnabled 且启用卡片回调时注入，群交互开关保持独立。另修正授权后 runtime_turns 路径把问候直接转 help 的历史分支，保留 /welcome 与未授权引导。
- 定向回归：tests/test_helm_image_placement.py、tests/test_onboarding_cards.py、tests/test_unified_agent_loop_postgres.py，101 passed / 2 skipped；Helm lint 通过。未改动集群。发布后用 /help 卡两个查询按钮验证回调入队和结果交付，再验「你好」，不得将本地测试等同于真机复验。

- 用户授权发布：d18b4b1 完整回归 1115 passed / 51 skipped，Helm lint 通过，镜像 20261222-d18b（digest sha256:64b46d39874a4ea77cc9f4694dea2d4c92eeb04372334878f85b914113cd111c）推送，eureka-dev/eureka-v2 revision 48 deployed。live/ready smoke 通过，API/Bot/Worker 1/1、1/1、2/2 Ready、零重启；确认 API 与 Bot/Worker 的 EUREKA_MODEL_QUESTION_KEY Secret 引用存在且群交互标志未启用。未读取 Secret。邀请用户重新 /help 点按，尚未取得实际按钮复验证据。

- 19:11:45 / 19:11:52 真机 API 收到 try_calendar / try_todos 回调，均为 query_queued，说明先前缺少密钥引用的拒绝已解除；未独立核实两条最终客户端回复。
