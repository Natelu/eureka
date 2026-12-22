# Eureka 运维台与回归库（alpha）

## 部署边界

- 同仓构建：React / TypeScript / Vite / Ant Design，静态产物由 FastAPI 的 `/admin/` 提供。Node 仅在 Docker 前端构建阶段运行。无新增业务入口。
- `0063_ops_admin` 只增 `eureka_ops` schema、统计事件/健康/评测表及索引，不更改现有业务表。迁移与启用分开；默认 capture 和 admin 都关闭。不需要回填历史。
- 仅从批准的内网 HTTPS 或本机回环端口进入；**不要接入公开钉钉回调域名**。每个实例通过可信配置固定一个租户和安装，所有查询强制该范围。alpha 只读管理认证是浏览器 HTTP Basic（默认用户名 `eureka-ops`，独立高熵密码，不用于多人权限体系）；生产广泛开放前应接入企业 SSO/RBAC 和访问审计。浏览器不写入统计、不触发评测。
- 后台最多并发两个数据库查询请求（每 API 进程），连接 2 秒、SQL 1.2 秒、锁 200 毫秒；附带分页和时间窗口上限。当前聚合直接查询独立 schema 中带索引的轻量统计事件，不查业务表。高流量时按实际数据量增加离线聚合/专用只读库；尚未做 alpha 性能对照，不宣称生产零开销。
- Bot、Worker 和 API 捕获时只做轻量事件编码及有界内存入队；独立线程批量写库。满队列或写库故障丢少量统计而不阻塞业务，不作为计费或权威审计。健康栏提供近期 collector 心跳及粗略的丢失计数；重启前未写出的事件不可恢复。统计来源包括受理、结构化模型/工具事件、写入阶段、outbox 投递、部分最终状态。只记录内部用户的按安装假名、枚举和耗时，无 prompt、工具参数/返回体、会议链接或凭证。

## 配置与验证

1. 本机：`cd web/admin && npm ci && npm run build`。在仓库根目录用 `PYTHONPATH=src uv run --locked python -m migrations.upgrade` 迁移已授权的目标。开发运行 FastAPI 时将 `EUREKA_OPS_STATIC_DIR` 指向绝对路径 `web/admin/dist`。
2. 用 Secret Manager 注入独立凭证。读取角色只 SELECT 三张 ops 表；采集角色只 INSERT events、INSERT/UPDATE/SELECT collector_health；评测角色只 INSERT eval_runs。三者都需 schema USAGE，不授业务表、秘密表、DDL 或 owner 权限。保留与删除由独立维护任务处理；alpha 正式开启前配置明细 30 天、评测报告 180 天的保留清理，使用管理连接离峰分批删除。以下为角色权限模板，先由 DB 管理员创建登录角色再使用：

```sql
GRANT USAGE ON SCHEMA eureka_ops TO eureka_ops_read,eureka_ops_write,eureka_eval_write;
GRANT SELECT ON eureka_ops.events,eureka_ops.collector_health,eureka_ops.eval_runs TO eureka_ops_read;
GRANT INSERT ON eureka_ops.events TO eureka_ops_write;
GRANT INSERT,UPDATE,SELECT ON eureka_ops.collector_health TO eureka_ops_write;
GRANT INSERT ON eureka_ops.eval_runs TO eureka_eval_write;
```

3. Helm 的 `opsAdmin.enabled` + `adminSecretName`：Secret 键 `EUREKA_OPS_READ_DSN` 和 `EUREKA_OPS_ADMIN_PASSWORD`（至少 24 个 ASCII 字符），均无默认生产值。`opsAdmin.captureEnabled` + `collectorSecretName`：Secret 键 `EUREKA_OPS_WRITE_DSN` 和稳定独立的 `EUREKA_OPS_IDENTITY_KEY`（至少 32 字节）。`opsAdmin.buildSha` 可标记部署版本。保持不同角色的 DSN 不同，不回退到业务连接。
4. 本机测试：`uv run --group integration pytest -q tests/test_ops_admin.py tests/test_ops_eval.py`。用障碍注入验证统计队列满时不等待、本机 PostgreSQL 校验升级/降级及读隔离，检查关闭时没有管理路由。部署前加上真实流量不受影响的对照：关闭、开启、采集堵塞三组测首个有效回复、最终答复、卡片回执及错误率；仅用 alpha 测试账户。
5. 回滚：先关 capture 和 admin，两者独立。查到有回归可恢复前一镜像；不必先删 schema。数据确认不再需要且获得批准后才降级迁移，迁移降级会删除 ops 数据。

## 面板口径

- 请求仅是 Bot 实际接纳的模型/群交互，不把异步续接、按钮重投或帮助命令记作新聊天请求。出站投递 P95 是已记录发送尝试的耗时，不等同用户看到第一张可用卡片的时间。失败请求是窗口内记录到的任务失败，不宜直接除以窗口内新请求当失败率。
- 工具排行基于已覆盖的工具完成事件，检查点重放通常不重新执行工具；各个业务入口的覆盖并非完整。确认卡、提议或 SQL 事务内暂存的 write 状态不是最终成功；文档未处理的路径不该判成失败。写排行仅统计独立读回并在提交后捕获的抽样结果（单个日程/待办写流程），不是写入尝试总数，也不覆盖所有批量写。QA 区只显示脱敏请求类型和投递状态，默认不保留用户原问或回复正文。
- 用量仅计已接线模型调用，未知 token 单独展示，不记作 0；正式细化全量 provider attempts、归属及跨会话 trace 连接，要求先核实来源。

## 自动回归

见 [Runner 和样例套件](../scripts/ops_eval_cases/README.md)。本地套件调用真实 Eureka 仓库测试入口，由合成钉钉和临时数据库支持；同一夹具和断言对跑基线与候选。证据不足记无分。可将受控报告写入 `eval_runs` 在运维台展示。完整同名改时和视频序号的钉钉端到端套件仍需隔离租户、测试账号与真实适配器，不接受生产回放，也不把本地契约测试冒称为真机。
