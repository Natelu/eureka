# E-OPS-001 阶段三、四 · Alpha 验证

状态为 IN_PROGRESS。2026-12-22 已发布独立运维服务，实际钉钉客户端登录后评价待验。

## 变更及隔离

- src/eureka/ops/admin.py、reviews.py 注册 OA 专用对话和评价接口。web/admin/src/main.tsx、conversations.tsx、conversations.css 提供筛选、问答预览、时间线、问题和评价。tests/test_ops_admin.py 扩展临时库集成验证。
- migrations/versions/0065_ops_reviews.py 新增独立表。先确认 kubernetes-admin@kubernetes 的 alpha-eureka-dev 中 postgres Service 指向 postgres-pvc，目标库 eureka_alpha_dev 在 0064_ops_traces，评价表尚不存在。以 schema 所有者身份在单事务内执行 0065 的 DDL 和 deploy/ops-review-grants.sql，锁等待 500 ms，语句上限 3 秒。未改变业务迁移版本号。后续正常 Alembic 升级通过 IF NOT EXISTS 复用本表。未更改业务表、网关或回调配置。
- 通过 docker build、docker push、kubectl set image 和 rollout status 仅发布 deploy/alpha-ops-oa.yaml 的 console 镜像，摘要 07f298d25128251a4015c1e31ed0672e5787b35b70e176314e553a6d01e77473。回滚可在相同上下文和命名空间对 deployment/alpha-ops-oa 设置上一镜像摘要 7a1e841b692e9aa66a9610f6c48e2f777c629a8177cfc61139df9e63c903574c，等待 rollout status。保留评价表和历史，不执行降级。

## 验证与限制

- python -m pytest -q tests/test_ops_oa.py tests/test_ops_admin.py 共 8 项通过，含临时 PostgreSQL 升降级、审计、匿名与权限失败、搜索、过期证据、评价冲突、加密备注和问题状态。npm run build --prefix web/admin 通过，有现有大包提示。无头 Chrome 720 像素宽度使用合成响应验证问答预览、详情、保存和返回，无横向页面溢出。
- 以 Alpha 真实只读角色执行对话查询。30 天快照共 609 条请求，12 条有提问，7 条有回复，4 条两者都有，10 条有工具明细，12 条有过滤或截断。包含启用前历史，不可据此算采集失败率。审阅角色可读和插入评价，不可更新。只读角色不可读取备注。没有代替真人写入线上评分。
- 公网首页和新脚本 200，匿名 POST 对话及评价接口均为 401。两条 Alpha 回调无参数 GET 分别 400、404，与之前一致，未执行真实回调。检查期间业务另有发布，业务 ReplicaSet 创建早于此次运维发布，API、Bot、Worker 最终均就绪，重启计数 0。Worker 上报版本仍为 9fc6df1，不能据此唯一确定正在运行的镜像。
- 同会话依据现有 session_key 归组，无法推断每次澄清与任务的因果关系。正文仅显示已采集且未过期内容。评价不自动进入 Benchmark，也不会触发业务重放。
