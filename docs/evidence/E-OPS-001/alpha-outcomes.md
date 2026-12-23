# E-OPS-001 · Alpha 问候分类及异常诊断

状态为 IN_PROGRESS。Alpha 已部署，真实客户端的故障组合仍待覆盖。

## 范围

- tasks/onboarding_cards.py 保留原有命中集合。tasks/model_query.py 与 ops/collector.py 在请求分流、授权、恢复、参数、模型、规划和交接分支记录受控原因。未改业务提交、确认或回调语义。
- 0068_ops_outcomes.py 提供运维视图和历史标签表，deploy/ops-review-grants.sql 管理权限。ops/admin.py 和 ops/reviews.py 使用一致分类。web/admin/src 的 main、types、diagnosis、conversations 提供统计、筛选、阶段、原因及最近异常证据。
- ops/help_history.py 在 Alpha 容器内对最多 250 条符合条件的历史帮助请求先记访问审计，再核对未过期且未受限的首条提问。只持久化匹配标签，同任务重复执行不能覆盖。未把提问传出集群。帮助卡正常引导仍可能伴随独立投递异常。任务状态与已恢复的中间错误分开统计。
- 缺少分支记录或证据的失败保留为原因待确认。最近异常事件用于定位，可能发生过重试，不能单凭该事件认定最终因果关系。

## 验证

- python -m pytest -q tests/test_ops_admin.py tests/test_ops_oa.py tests/test_onboarding_cards.py tests/test_agent_model_metrics.py tests/test_inbox_postgres.py::test_unsupported_stream_messages_queue_help 共 35 项通过。分页改为按作用域和时间窗口一次计算后复跑 test_business_trace_and_audited_evidence 通过。npm run build 通过，Chrome 合成页面验证四类计数和模型限流筛选。
- kubernetes-admin@kubernetes / alpha-eureka-dev 的 postgres Service 使用 postgres-pvc。按现有运维预发布方式单事务预建 0068 对象，保持业务 Alembic 版本 0064。docker build 及 docker push 后仅更新独立 console 和 Worker。Worker 比对原文件基线、原镜像和版本配置，在任务和待发送均为空、无待操作且最近 90 秒无请求后依照 Recreate 策略替换，消费短暂停顿。两次 rollout status 成功。
- 审计补标 9 条正常问候，含用户截图对应任务。24 小时快照共 46 条，9 条问候、0 条能力咨询，失败筛选仅 1 条采集前历史记录，不能确认具体原因。线上查询耗时 81 至 116 ms。新 Worker 指纹 src-91a9dc485e1915c8，独立内存合成验证 greeting、capability、no_proposal 和 rate_limited 事件。未人为制造真实故障或发送钉钉消息。
- API、Bot Pod 未变，回调无参数 GET 400 和 404 与原基线一致，非真实写入验证。主页和资源 200，匿名总览 401。任务和待发送队列均为 0，6 个活跃采集心跳最大丢弃数 0。

## 镜像与回滚

| 组件 | 当前摘要 | 上一摘要 |
|---|---|---|
| alpha-ops-oa | sha256:97b979cea1851dc996f9570f949a5a408e464b1a6e19958af2a4a831234cff86 | sha256:afca4af60c98dc8bc8951d346950879e5b32f058c9be3cbed2439b8a7df9661b |
| alpha-eureka-v2-worker | sha256:bb14fe10de5d78d317196e3232d7329995e8f3d159afaf81e158837673bf3b4d | sha256:14b9239a2be9f4c65847b1db6947fd3912486327ceca16bdcd287debf7ecbd42 |

回退前核对上下文、命名空间和当前摘要。空闲时分别对上述 Deployment 执行 kubectl rollout undo 和 rollout status，核对 Worker 版本环境与恢复镜像一致。保留运维视图、标签和审计记录。
