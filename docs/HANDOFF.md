# Eureka 每日开发交接

## 2026-12-22

### 下次先做

1. **MERGE-02** 112 项对照已无 failed：62 passed / 50 skipped。50 项旧流程测试（composed_read、message_todo、R3 双对照、文档批量选择、旧三模式对照等）按用户决定标为 obsolete skip，原因写在各自函数第一行。后续若恢复这些功能再迁回测试；未推送、未部署。
2. **MERGE-01** 在支持 PostgreSQL 的环境用锁定依赖复跑迁移、清除屏障和并发窗口；0054_conversation_memory 环境独立演练。
3. **MSG-01** 从 `src/eureka/tools/group_tools.py` 和 `src/eureka/tasks/agent_message_search.py` 验证单聊历史澄清和检索范围。

### 当前状态

- 修复副本 `/Users/lu/Documents/Codex/2026-12-22/new-chat/work/eureka` 在 `agent-loop@99b943d` 上加了两个修复提交，工作树还有未提交的测试夹具调整；主仓 `/Users/lu/code/eureka` 仍是 99b943d。未推送、未部署。
- 对照：base3811 111 failed/1 passed，merge99 112 failed，修复副本从 78 failed/34 passed 降为 **0 failed / 62 passed / 50 skipped**（12:11 复跑，50 项旧流程测试按用户确认标 skip）。
- 已适配：统一 Agent Loop 的 goal review（测试模型需回 `{"completed":…,"remaining":[]}`）、新的文档 AI 卡片文案与编号、PII/引用分类检查点步号、`plan_tool`-only 旧 planner 的单次读取收尾。
- 50 项 skip 覆盖的是 d1483be 统一 Loop 重构删掉的旧流程，不代表已验证；完整回归、迁移、真实模型与部署均未执行。

### 本日记录

- 12:11 · MERGE-02 按用户确认把 50 项旧流程测试标为 pytest.skip 并写明 d1483be 统一 Loop 重构原因（composed_read/message_todo/R3/document_directory/旧三模式/文档批量选择等）。112 项对照：62 passed / 50 skipped / 0 failed。
- 12:20 · MERGE-02 群消息卡片用例续修：摘要恢复改走文本 Outbox、B 无群结果走 goal review、摘要转待办补 propose 工具调用；仍卡在“群替换后旧引用不得再生成待办”的安全断言，未通过。剩余 50 项几乎都指向 d1483be 统一 Loop 重构删除的旧流程（composed_read 已无调用方、message_todo.py 已删、document_directory_read.py 已删、旧执行模式/文档批量选择已删），待决定标记 obsolete 还是恢复旧实现。
- 12:05 · MERGE-02 修复撤权后 AI 卡片断言：`finish_ai_card` 现在固定 `failed=False`，失败标记只体现在正文的 ✕ 文案；全量 50 failed / 62 passed。日历与身份 25 项已全通过。
- 12:04 · MERGE-02 `test_model_tool_path_keeps_identity_outside_the_model` 全 25 项通过：非法参数/未注册工具/并行调用/超时改为按三次校验或中断路径断言，不再期待旧 Transient profile 结果；日历读取补 goal review，前一天场景补目标 TTL，meeting_disabled 改测统一 Loop 不提供写工具、只读日历。全量 51 failed / 61 passed。
- 12:01 · MERGE-02 继续按统一 Loop 协议修测试模拟：单条消息搜索恢复改走 goal review 与文本 Outbox，暂停卡断言按是否已开始卡片区分，编号追问补同群同日期范围，日程冲突卡用新文案；全量 63 failed / 49 passed。
- 11:58 · MERGE-02 适配文档卡片断言、消息历史分类 checkpoint 步号与群总结 goal review、待办读取的 review 响应；群详情/群消息旧 `plan_tool` 读取可完成。112 项对照为 68 failed / 44 passed，剩 68 项。
- 10:31 · MERGE-01 对齐 PR #5 的合并方向，保留本地目标分支额外提交。代码、迁移和测试与已验证的合并结果一致。
- 10:24 · MERGE-01 保留统一 Loop 和 0063 迁移链，移植固定步骤和消息范围校验，更新日程测试、能力矩阵与研发记录。见 [ADR](adr/DECISIONS.md#merge-01)。

## 2026-12-21

### 下次先做

1. E-004 / E-005 发布前检查 README.md 与 deploy/helm/eureka/values.yaml，核对应用范围和写入开关。整合并行改动后经授权在 Alpha 用两名员工验证独立授权、私有文档隔离、撤权和本人确认。由用户操作钉钉，不发送真实消息。
2. 保留视频会议、优先级和已取消日程的真机回归。

### 当前状态

- 本地 93f011e 修复 C08、C16 四项测试，未推送。分支跟踪基线 d44c4dc 已包含查询卡片与授权改动。卡片及消息定向验证见 [WBS](WBS.md)。
- 本次未查询集群或部署。上次交接记录为 Alpha 81。真实双员工可见性、撤权、写入确认、卡片展示与编号追问仍待验证。

### 本日记录

- 14:08 · E-005 / E-008 修正消息查询模拟与跨日测试条件，4 项 PostgreSQL 集成及 52 项相关测试通过。
- 10:42 · E-005 / E-008 统一查询列表、计数与中断提示，核对跨天日程顺序，记录消息查询回归停点。
- 10:08 · E-004 / E-005 完成安装内自主授权改造及本地定向回归。核实 goal_policy.py 磁盘内容与提交一致，导入和关联测试通过。

## 合并记录（此前停点）

- 日期：2026-12-21
- 分支：`codex/merge-agent-loop`
- 当前基线：已完成与远端 `origin/codex/merge-agent-loop`（`2ee695d`）的合并对齐（merge commit `59b5ad6`），并叠加了远端真正缺失的两项能力：**每日交接机制**与 **个人视频会议能力（`video_meetings`）**。
- 上次已部署环境：`kubernetes-admin@kubernetes` / `alpha-eureka-dev`（Helm release `alpha-eureka-v2`，Revision 81，对应合并前的 `2ee695d`）。本次合并对齐及新增能力尚未推送与部署。

## 本次合并与叠加明细

1. **合并对齐远端 `2ee695d`（commit `59b5ad6`）**：
   - 完整保留远端已上线的：对话式原地修改待建会议选人卡（`meeting_draft.py` / `meeting_edits.py`）、周期日程已取消实例过滤（`a6a4707`）、待办相对截止时间与高优先级筛选（`todo_filters.py`）、日程详情与空闲时段读取（`calendar_read_scenes.py`）、消息上下文邻近阅读（`message_neighbors.py`）、私聊短期记忆清理屏障（`0062_clear_private_memory.py`）、可点击澄清卡片（`question_card.py`）、文档卡片排版优化。
   - 同时保留本地 `3a4d9c8` 的：`runtime_turns` / `turn.py` / `skills.py` / `tool_search`、待办精确日期范围 `due_after`/`due_before`（与 `due`/`priority` 兼容共存）、共享修复预算与重复读拦截。
2. **新增每日交接（来自 `origin/agent-loop`）**：
   - `.agents/skills/eureka-handoff/SKILL.md` 与 `agents/openai.yaml`
   - `docs/HANDOFF.md`（本文件；按本地规则未修改 `AGENTS.md`）
3. **新增个人视频会议只读能力 `video_meetings`（来自 `origin/agent-loop` `f763b08`）**：
   - `src/eureka/tools/video_meetings.py`：`VIDEO_LIST`（`list_my_video_meetings`）、`VIDEO_JOIN`（`get_my_video_meeting_join_info`）、仅核验 `onlineMeetingInfo.type == "dingtalk"` 且严格校验 `https://meeting.dingtalk.com/j/...` 或绑定同 `confId` 的 `dingtalk://dingtalkclient/page/videoConfFromCalendar?...` 链接。
   - `src/eureka/integrations/dingtalk/calendar.py`：`CalendarEvent.video_meeting`、`CalendarResult.video_only`。
   - `src/eureka/tools/gateway_calendar.py`：`read_video_meeting_join_info`（复用 `resolve_own_calendar` + `fetch_calendar_event_detail` + `expected_ref` 绑定校验）。
   - `src/eureka/tasks/calendar_read_reply.py`、`agent_calendar.py`、`model_read_outcomes.py`、`agent_execution.py`、`tools/registry.py`、`agent/goal_policy.py`、`agent/conversation.py`、`agent/tool_availability.py`：完成统一 Agent Loop 接入。
   - `tests/test_video_meetings.py`：覆盖契约注册、参数校验、HTTPS 与原生入会链接安全核验、回复格式、Gateway 调用。

## 下一最小步骤

1. 等待用户确认后，提交「每日交接 + `video_meetings`」并推送 `codex/merge-agent-loop`。
2. 如需真机验收，构建镜像并部署到 `alpha-eureka-dev`（Helm release `alpha-eureka-v2`），在钉钉单聊验证：
   - 「我今天有哪些视频会议？」
   - 「查看第一场视频会议的入会信息」
   - 「查一下明天的高优先级未完成待办」

## 已验证与未验证

- **已验证（本地定向 pytest）**：`test_video_meetings.py`、`test_dingtalk_calendar.py`、`test_calendar_read_scenes.py`、`test_todo_read_filters.py`、`test_dingtalk_todo.py`、`test_meeting_draft.py`、`test_selection_routing.py`、`test_message_neighbors.py`、`test_document_card_layout.py`、`test_deferred_tools.py`、`test_p2_p3_agent_loop.py`、`test_write_clarification_handoff.py`。
- **未验证**：尚未构建新镜像、尚未部署到 `alpha-eureka-dev`、尚未执行真机钉钉单聊验收。

## 阻塞项 / 风险

- 无硬阻塞。注意合并引入了 `migrations/versions/0062_clear_private_memory.py`（`alpha-eureka-dev` Revision 81 已执行过该迁移，后续升级幂等无冲突）。
