# MEM-04 · 会议与已选联系人续接

2026-12-22，eureka-dev revision 48，用户提供三张截图（仅记录脱敏语义）：

- 创建会议已回查成功，后续“再加一个人”返回无关的本人资料读取错误。
- 撤销刚才的会议返回旧日历查询已变更，没有证据证明会议实际取消。
- 同名候选编号选择成功后，追问电话却再次询问姓名；真实日志 19:23:03 选择 ask_user_question。

## 根因与处理
- 文本 ContactReadOutcome 原错误使用 group_read_v1 保存短期记忆、实际 Outbox 是 contact_read_v1，加载时因模板不匹配停止。修复为正确类型。选中唯一同事后的明确电话号码追问保留指代，诚实提示电话号码能力未开通；不读取或泄漏电话号码。
- 日程已通过写入账本和 provider 回查，但原 session 只有确认提议及查询列表；无真实新增日程的引用。单条日程写入回查成功后，同一事务内保存加密 session turn（现有表，无迁移），仅在最终 private calendar_verified_v1 已交付、同员工会话、有效委托、TTL 及清除屏障通过后投影为 E- 引用。已取消事件不保存可操作引用。旧 previous_calendar 选择遇到明确“刚才的会议”优先重新绑定原已验证对象，而非旧列表；生成待确认取消提议，最终操作仍走现有 Gateway、确认、账本和回查。
- 已创建会议的追加参会人、同事电话号码均未在当前工具准入中实现；不得误路由本人资料、重复建会或编造电话号码。明确限制。后续须独立验证钉钉官方端点、个人委托及响应契约、会议组织者/已有成员/追加差量和写后回查；手机号权限与可见性单独核实，不复用管理员应用身份。

## 验证与停点
- 合成与隔离 PostgreSQL：tests/test_inbox_postgres.py、test_session_memory.py、test_selection_routing.py、test_calendar_reschedule.py、test_meeting_invite_postgres.py、test_dws_contacts_postgres.py、test_unified_agent_loop_postgres.py、test_p2_p3_agent_loop.py，387 passed / 6 skipped；随后补充已验证会议追加参会人限制与取消引用单测，最新目标用例 7 passed。
- 用户明确继续验收，攒齐后发布。未部署、未取消或更改任何真实会议。历史已创建但尚未存储引用的会议需先显式查询标题日期或使用钉钉日历，不能冒称已取消。
- 真机验收：创建并确认测试会议，回查后追问撤销，应展示原对象的取消确认而非旧列表；选中同名第二项后追问电话，应明确指向正确部门，不重复询问姓名。需要获得新能力准入后才能将追加成员及电话读取标为完成。
