# IM-02 · 确认卡首击回执

- 2026-12-22 eureka-dev revision 48：用户报告确认执行按钮需要点击两次。
- 只读脱敏日志：19:13:15.903 首次 confirmed、card_updated=True；19:13:15.942 重复 already_confirmed、card_updated=False；19:13:16.848 同时间段 Worker 记录 VERIFIED。两次回调中只有一次确认入队，未触发真实额外写入。请求开始时间和客户端视觉状态未采集，不能将晚反馈认定为唯一根因。
- 原路径：回调同步执行确认事务及外部卡片刷新（获取机器人 Token、更新卡片），全部完成后才返回 HTTP；可能拖延首次点击确认感受。
- 修复：标准确认事务在线程池执行；成功 committed 后立即返回原 HTTP 200 JSON status=confirmed；最佳努力进度卡刷新在响应发送后执行，独立连接、原卡行锁与终态检查保留；刷新失败不改变已确认事实，现有 Worker/Outbox 终态交付不变。ack_ms 和后置刷新 elapsed_ms 独立记录。重复确认、取消、改期、过期、撤权分支保留原契约。
- 验证：test_confirmation_card.py 新增 ASGI 发送顺序断言（commit → HTTP ACK → refresh）及刷新超时不影响确认；相关确认卡、引导卡、待办、会议及 Inbox PostgreSQL 隔离套件 244 passed / 3 skipped。未触发真实写入、未部署。
- 真机验收：获准发布后，对一个已明确授权的测试草稿只点一次确认，观察回执、卡片及经回查的最终结果。若仍首次无视觉反馈，记录客户端首次点击时刻及 ack_ms、刷新耗时；不要通过重复发起业务操作诊断。
