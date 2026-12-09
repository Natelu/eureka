# 本地开发与部署

Eureka 使用 Python/uv、Docker 和 Helm。Mac 本地默认构建 linux/amd64 镜像，API、Bot、Worker 共用同一镜像，通过现有 Helm 发布脚本更新远端测试集群。

## 初始化（首次）

安装并启动 Docker（Colima 用户执行 `colima start`），准备 uv、kubectl、Helm 和已授权的 kubeconfig。创建本地 `make.local.mk`（加入 `.gitignore`，不要写入凭证）：

```makefile
KUBE_CONTEXT := kubernetes-admin@kubernetes
NAMESPACE := eureka-dev
RELEASE_NAME := eureka-v2
MIGRATION_SECRET_NAME := <本环境数据库所有者的 Secret 名>
RUNTIME_DATABASE_ROLE := <本环境已有的数据库运行角色>
```

核对目标与当前 Helm 配置一致，并使用 `docker login nmhhht2-registry.cucloud.cn` 完成认证。集群必须已有相应镜像拉取权限；若仍使用节点预载模式，须沿用既有预载发布流程，不可直接部署 registry digest。

```bash
make check
uv sync --locked --group integration
make test
```

## 镜像默认配置与覆盖

默认镜像为 `nmhhht2-registry.cucloud.cn/eureka/eureka:YYYYMMDD-<Git SHA 前 4 位>`，平台为 `linux/amd64`。`IMAGE_NAME=eureka` 为默认镜像名，可按实际仓库调整。

```bash
make build ARCH=arm64
make release REGISTRY=other.example.com PROJECT=demo IMAGE_NAME=eureka ARCH=amd64 APPLY=1
```

也可在 `make.local.mk` 中长期覆盖 `REGISTRY`、`PROJECT`、`IMAGE_NAME`、`ARCH`，或直接覆盖 `IMAGE_REPOSITORY`、`TARGET_PLATFORM`。分步执行时须保持镜像配置一致；部署前确认目标节点架构。

## 日常开发

含数据库迁移的版本发布前，先确认旧应用可在迁移后的 schema 上运行。

```bash
make test                       # 本地测试
make lint                       # Helm 检查
# 提交本次代码后：
make release APPLY=1            # 测试 → 构建 → 推送 → 迁移及赋权 → 部署 → smoke
make status                     # 查看远端状态
```

可独立运行 `make build`、`make push`、`make deploy`（仅预览）、`make deploy APPLY=1`、`make smoke`。构建要求干净 Git 工作区，默认 Tag 由日期和提交 SHA 前 4 位组成，推送后记录仓库 Digest。部署失败沿用现有 Helm atomic 机制，后续步骤停止。

在 `eureka-dev` 发布时可用 `DEPLOY_VALUES=deploy/eureka-dev.tools.yaml` 启用测试工具。准备日历写入、待办写入与 DWS 的试点 Secret 后发布，名单内员工再各自授权。文档试点需单独配置批准的知识库，独立待办 MCP 通道需另外注册客户端。

## 发布含数据库迁移的版本

1. 核对目标 context、namespace、数据库所有者 Secret 引用与现有运行角色，并审阅待执行的迁移。也可在环境专用 Helm values 中设置 `migration.secretName` 和 `migration.runtimeRole`。
2. `make deploy` 仅预演。启用 Bot、Worker 或 OAuth 时，预演会校验迁移配置。仅启用健康检查的 API 无需数据库。
3. `make deploy APPLY=1` 和 `make release APPLY=1` 通过 Helm 的 pre-install / pre-upgrade Job 使用同一镜像 digest，依次执行 `alembic upgrade head` 和 `eureka.apps.grant_runtime`。任一步失败，应用升级停止。用 `kubectl --context "$KUBE_CONTEXT" -n "$NAMESPACE" logs "job/${RELEASE_NAME}-db-upgrade"` 查看失败步骤，修正原因后可用同一镜像重试。已成功的前向迁移在应用回滚时保留。
4. 发布后核对 API、Bot、Worker 的 rollout 和就绪状态以及 Worker 启动日志。`make smoke` 检查 API 的存活和就绪端点。独立运维仍可使用 `scripts/migrate.sh` 及 `scripts/migrate.sh --grant-runtime`。

## 排障及回滚

```bash
make status
make logs DEPLOYMENT=<实际Deployment名称>
make rollback REVISION=<已验证的兼容版本> APPLY=1
make smoke
```

回滚前确认数据库迁移兼容性。不要自动执行数据库降级，不要覆盖现有 Secret、OAuth 配置或机器人设置。Smoke 通过不代表真实钉钉交互已验证。
