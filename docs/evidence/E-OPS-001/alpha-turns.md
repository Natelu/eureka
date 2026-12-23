# E-OPS-001 · 采集归属与版本修复

2026-12-22 在 kubernetes-admin@kubernetes / alpha-eureka-dev 验证。提交可通过 git log --grep="attribute write replies" 定位。

## 复算与结论

截止 07:01 UTC，原 609 条任务中 589 条早于首条采集请求，其中一条在启用后补留了提问。采集期 9 条后续任务分别为改时、选项和写入续办各 3 条，改时留下 3 条回复。另有 11 条原始用户消息，其中 4 条同一任务有问有答，7 条由派生写入任务投递确认卡，原采集仅观察模型和群任务，子任务留下投递状态，未留正文。因此原统计为提问 12、回复 7、配对 4。状态只能说明投递证据，不能恢复未保存正文。

- tasks/delivery.py、ops/detail.py 按私聊收件人、命令和派生事件键匹配父任务。integrations/dingtalk/reply.py 增加原卡更新观察，表单展示字段补充 question_desc 等，未添加额外平台请求。
- ops/collector.py 计算运行源码指纹，Helm _runtime.tpl、values.yaml 使用镜像 digest 替代固定 buildSha。ops/reviews.py 和 web/admin/src/conversations.tsx 优先展示执行版本，标注旧值未经核实。0066_ops_turns 和 deploy/ops-review-grants.sql 增加两个只读投影。
- 原有业务库在 0064，目标 Service 对应 postgres-pvc。单事务预建 0066 视图并仅向运维读角色授予查询权限。未修改业务表、原记录或迁移版本。后续正常 Alembic 升级可复用预建的 0065 表和 0066 视图。

## 验证

- 本地 pytest tests/test_ops_oa.py tests/test_ops_admin.py tests/test_inbox_postgres.py::test_delivery_concurrent_workers_and_crash tests/test_inbox_postgres.py::test_calendar_confirmation_outbox_refuses_invalid_destination_or_authorization 共 14 项通过。首次远端查询超过 1200 ms，改为按租户安装预计算关联投递后重跑 test_business_trace_and_audited_evidence 通过。npm run build、Chrome 合成预览评价流程、helm template 摘要渲染通过。
- docker build 基于线上精确摘要构建最小覆盖镜像并离线导入，docker push 后用 kubectl set image 更新 alpha-ops-oa。队列、发送和待操作均为空且最近 90 秒无请求后，kubectl patch 原子核对并更新 Worker 镜像和 EUREKA_BUILD_SHA，沿用 Recreate，切换期间单实例短暂停止消费。两次 rollout status 成功。未更新 API、Bot、网关，前后 API、Bot Pod 名称不变，重启 0。匿名 POST 401，新脚本 200，两条回调无参数 GET 400、404，与原基线一致，未代用户执行实际卡片回调。
- 线上版本查询复算原快照耗时 200 ms。当时实时查询 120 ms。新 Worker 内存合成验证提问、确认、确认更新归属同一父任务。上线后首批两条真实任务均有提问和回复，分别为 AI 卡和确认卡，新执行指纹 src-7f9974681430e66f，两条共 8 条事件带匹配的镜像配置摘要。活跃采集器最大丢弃数 0，队列与待发送均为 0。仅查脱敏元数据，未验证所有终态卡片、跨群流程和客户端可见结果。

## 部署与回退

| 组件 | 当前摘要 | 上一摘要 |
|---|---|---|
| alpha-eureka-v2-worker | sha256:14b9239a2be9f4c65847b1db6947fd3912486327ceca16bdcd287debf7ecbd42 | sha256:c057e5544259032f01f544016d653be97bda2ca7c12d1bb26a3989db5e977822 |
| alpha-ops-oa | sha256:031f16a8d28c72036972990f4792cd367a0cdd634d5dbb5d04e77ca717772d43 | sha256:07f298d25128251a4015c1e31ed0672e5787b35b70e176314e553a6d01e77473 |

确认当前版本仍匹配后，空闲时可分别对上述 Deployment 使用 kubectl rollout undo 和 rollout status，Worker 需同时还原前版环境。保留视图与采集数据。旧 Bot 和 API 未重启，入口可能仍带旧标签。后续各组件正式发布时沿用新 Helm 配置并核对实际运行指纹。
