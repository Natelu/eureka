# E-015 PostgreSQL 恢复演练

## 实测

- 本地独立 PostgreSQL 用 `pg_dump -Fc` 备份合成数据，恢复至同一临时实例内的新库。对比 Alembic 版本、UNKNOWN 账本和回复模板。一个在备份中处于 CONFIRMED 的任务仍为 QUEUED，停用安装后，新运行账号无法领取它，也无法恢复安装。
- 在已批准的 eureka-dev 使用现有镜像 digest 和临时 PostgreSQL 16 sidecar 运行 `eureka-v2-restore-d62b8fbb10d8`。使用合成业务记录。升级、降级及回归后完成备份和还原，核对 VERIFIED、UNKNOWN、Outbox、待领取 Job 与恢复侧运行权限。源安装仍启用，恢复安装处于停用状态。现有 V2 API 探针通过。
- 本地全量测试 251 项通过。演练没有读取或复制真实 V2 数据，没有接管正在运行的 Bot、Worker 或 API。真实备份介质、密钥恢复、异机恢复耗时和 RPO/RTO 仍待试点确定。

## 复现

支持的集群镜像先按原流程预载。用 `python3 scripts/smoke-migration.py --image "$IMAGE" --node "$NODE" --backup-restore` 生成隔离 Job，再在确认的测试 context 和 namespace 创建。基础数据、dump 和恢复库均位于该 Job 的临时卷。检查容器末行应记录恢复账本、Outbox 和停用安装拦截待执行任务。

## 真实恢复顺序

先恢复至独立环境，保持 Bot、Worker 和对外 OAuth 关闭。使用数据库所有者检查迁移版本，将恢复库中的安装设为停用状态，再单独授予运行角色最小权限。使用备份对应的外置密钥并按批准范围核对可解密性。先与可信业务回执或人工结果对账，再批准安装接管。任何回执缺失或可能在备份点后已派发的操作均不得批量重放。
