# Eureka 每日开发交接

## 2026-12-21

### 下次先做

1. E-005 / E-008 先复跑 tests/test_dws_messages_postgres.py 的 C08、C16 四项失败，核对首轮工具和中断原因，验收时须拿到正确的消息卡片并通过隔离与撤权检查。
2. E-004 / E-005 发布前检查 README.md 与 deploy/helm/eureka/values.yaml，核对应用范围和写入开关。整合并行改动后经授权在 Alpha 用两名员工验证独立授权、私有文档隔离、撤权和本人确认。由用户操作钉钉，不发送真实消息。
3. 保留视频会议、优先级和已取消日程的真机回归。

### 当前状态

- 查询卡片 616407d 已本地提交，未推送或部署。155 项单元测试和 26 项数据库测试通过，4 项失败在旧版复现。真机展示、编号追问和恢复提示待用户验证。
- 员工名单移除已本地提交 ebc4aba，未推送或部署。上次记录为 Alpha 81，本次未查询集群。authorization.py、model_query.py 和 test_unified_agent_loop_postgres.py 有其他并行工作，未纳入本次提交。
- 本地单元、临时 PostgreSQL 和 Helm 定向验证见 [WBS](WBS.md)。真实双员工可见性及写入仍待验证。

### 本日记录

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
