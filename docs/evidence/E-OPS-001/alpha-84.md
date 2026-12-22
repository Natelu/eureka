# E-OPS-001 · Alpha 验证 · 2026-12-22

范围为 kubernetes-admin@kubernetes / alpha-eureka-dev / alpha-eureka-v2，应用 9fc6df1。eureka-dev 无变更。数据库 eureka_alpha_dev 从 0062 经 0063 到 0064。原 PostgreSQL Pod 未变化，PGDATA 由容器运行时分配，未绑定 PVC，不能保证重建后恢复。扩容前需核对备份和恢复流程。

## 记录

- 本地定向 pytest 命令见 [运维说明](../../ops-admin.md)，20 通过。另一次选集的旧日程测试在 3811b4c 和当前工作树同样失败，见 WBS。npm ci 与 npm run build 通过，Vite 报主包超过 500 kB。Chrome + FastAPI + 本地临时 PostgreSQL 通过合成请求列表、详情、审阅前隐藏、授权查看、手动隐藏。未测真实流量性能上限。
- Docker 基于实际运行摘要 4c10908a 的同仓镜像覆盖 Git 归档源码、迁移和前端构建产物。禁网导入与迁移头检查通过。指定私有仓库 ops-9fc6df1 推送摘要 sha256:7d9a0ab97dd0cf62ae0d1acb3ef717cb970e66b68a4c4fcbf2e0c0f7ad5dc548。
- 发布前查询 jobs、待发送及发送中出站、未过期写操作均为零。执行 scripts/ops_alpha.py provision 和迁移后 grant。Helm 82 因 API 密钥变量重复而失败，应用自动回滚至 83，新增表保留。旧 Helm 81 与当时实际运行的镜像及日程开关不一致，回滚时短暂切回旧镜像。修正模板后验证三组件无重复变量，显式恢复 oauth.calendarRead=true。helm upgrade --reuse-values --atomic 发布 84。Bot、Worker 为 Recreate，发布期间短暂重连，未验证连续收件。当前 chart 不再注入旧版可选成员及 ACTOR(S) 变量，现有源码仅日程读取使用后者作后备开关，已明确设置启用。
- kubectl get pods 与镜像复核通过，四个 Pod Ready，零重启。六个常驻采集器有心跳、当时报告丢失为零。API readiness 200，管理首页未认证 401，登录后首页、总览、请求列表、请求详情、工具、用户、评测列表均 200，缺少审阅凭据查看内容 403。近 30 天 589 条受理记录含 55 条群聊，旧正文不回填。
- 通过 pg_roles 和 has_table_privilege 核实三种运维角色均不能直接读 tasks、model_questions，仅 review 能读 payloads。独立临时进程使用实际环境和运维角色验证单聊、群聊六条合成明细加解密、写库和审计，事务强制回滚并核实没有残留。未发送真实钉钉消息，验收时线上 spans 为零。待新请求验证实际模型、网关、客户端投递和后台展现。

## 回滚

优先以当前版本关闭 opsAdmin.detailEnabled、captureEnabled、enabled 并清空 reviewSecretName。需要恢复原应用时使用发布前实际镜像 sha256:4c10908acbee5e28c54013b2c58b3adb166be5c0c16438665a7d96b9bb3b2ba3，保留日程开关和既有业务 Secret 引用，关闭旧镜像不识别的迁移钩子。不要直接回退到 81/83。保留数据库和运维表，不降级删除数据。
