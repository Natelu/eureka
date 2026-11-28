# E-002/E-013 专用测试库与运行账号

2026-11-28，在已批准的 `kubernetes-admin@kubernetes / eureka-dev` 使用现有 PostgreSQL 16 服务，新增独立的 V2 数据库 `eureka_v2_dev`。所有者与运行登录分别为 `eureka_v2_dev_owner`、`eureka_v2_dev_runtime`。凭证由 Kubernetes Secret `eureka-v2-db-owner` 与 `eureka-v2-db-runtime` 注入。新库关闭 PUBLIC 的连接授权，由所有者连接并单独给运行账号授予 CONNECT。原有应用数据库未执行迁移。

| 范围 | 实际观察 |
|---|---|
| 本地真实 PostgreSQL | `uv run --locked --group runtime-poc --group integration pytest -q` 通过 147 项。运行登录完成 Inbox、帮助任务、合成投递与回查。拒绝修改安装状态或身份、注册或删除安装、公共 schema 建表和读取 Alembic 版本；锁列约束拒绝改变其值。 |
| 远端合成回归 | `eureka-v2-db-smoke-8b5e49e866cb` 完成。临时库迁移升降级后，显式授权两次，独立运行登录执行模拟 Stream、个人授权、撤销、租约与私聊 Outbox 回归。外部服务响应均为合成。 |
| 专用库实际迁移 | `eureka-v2-migrate-8b5e49e866cb` 和 `eureka-v2-grant-gx69j` 均为 Complete。Job 使用数据库所有者 Secret。 |
| 专用库实际运行连接 | `eureka-v2-db-access-9kzns` 为 Complete。确认连接为专用库和预期运行账号，安装行锁及委托凭证表读访问可用。更新安装启用状态、读取 Alembic 版本和切换至所有者身份被拒绝。安装记录为零。 |

镜像来自 `fdc2e16`，CRI digest 为 `sha256:8b5e49e866cbcc1ae0aefabd059da4e6dd4a208fabc38c269b1da3b16e8ed3f2`。运行连接的 `pg_stat_ssl` 返回未启用 TLS。数据库为集群内部测试资源，钉钉安装登记及传输配置需在真实联调前核实。

同镜像发布 V2 API Helm revision 9，rollout 与两个 Service 探针通过，现有 `office-stream` 保持 1 个就绪副本。API-only 模式未连接新库，实际连接由上述独立检查 Job 验证。应用可回滚至 revision 8，测试库的 0012 保持向前兼容。

## 专用库升级到 0024

- 目标 context 和命名空间沿用已批准的测试环境。代码提交 `c21c441`，CRI digest `sha256:d62b8fbb10d88342a6218ffcf44f2261783052f740d1c9431304aa53841656bc`。
- 由 `scripts/migrate.sh` 及 `scripts/migrate.sh --grant-runtime` 分别执行前向迁移和运行账号授权。只读 Job 在变更前后分别确认 0012 与 0024，核验安装数为零及运行账号权限边界，未查询业务记录。
- 由 `scripts/deploy.sh` 发布 V2 API revision 11，`scripts/smoke-test.sh` 通过。回滚应用用原 Helm revision 10。专用 V2 库保留已验证的 0024。
