# 本地开发与部署

Eureka 使用 Python/uv、Docker 和 Helm。Mac 本地默认构建 linux/amd64 镜像，API、Bot、Worker 共用同一镜像，通过现有 Helm 发布脚本更新远端测试集群。

## 初始化（首次）

安装并启动 Docker（Colima 用户执行 `colima start`），准备 uv、kubectl、Helm 和已授权的 kubeconfig。创建本地 `make.local.mk`（加入 `.gitignore`，不要写入凭证）：

```makefile
KUBE_CONTEXT := kubernetes-admin@kubernetes
NAMESPACE := eureka-dev
RELEASE_NAME := eureka-v2
```

核对目标与当前 Helm 配置一致，并使用 `docker login nmhhht2-registry.cucloud.cn` 完成认证。集群必须已有相应镜像拉取权限；若仍使用节点预载模式，须沿用既有预载发布流程，不可直接部署 registry digest。

```bash
make check
uv sync --locked --group integration
make test
```

## 镜像默认配置与覆盖

默认镜像为 `nmhhht2-registry.cucloud.cn/eureka/eureka:<Git SHA>`，平台为 `linux/amd64`。`IMAGE_NAME=eureka` 为默认镜像名，可按实际仓库调整。

```bash
make build ARCH=arm64
make release REGISTRY=other.example.com PROJECT=demo IMAGE_NAME=eureka ARCH=amd64 APPLY=1
```

也可在 `make.local.mk` 中长期覆盖 `REGISTRY`、`PROJECT`、`IMAGE_NAME`、`ARCH`，或直接覆盖 `IMAGE_REPOSITORY`、`TARGET_PLATFORM`。分步执行时须保持镜像配置一致；部署前确认目标节点架构。

## 日常开发

涉及新增 Alembic 迁移的版本，先按下节分步发布。

```bash
make test                       # 本地测试
make lint                       # Helm 检查
# 提交本次代码后：
make release APPLY=1            # 测试 → 构建 → 推送 → 部署 → smoke
make status                     # 查看远端状态
```

可独立运行 `make build`、`make push`、`make deploy`（仅预览）、`make deploy APPLY=1`、`make smoke`。构建要求干净 Git 工作区，Tag 为完整提交 SHA，推送后记录仓库 Digest。部署失败沿用现有 Helm atomic 机制，后续步骤停止。

## 发布含数据库迁移的版本

1. 本地测试通过后，构建、推送并记录待发布镜像的仓库和 digest。确认当前运行版本兼容前向迁移，核对测试 context、namespace、数据库所有者 Secret 引用及现有运行角色，取得变更授权。
2. 使用对应镜像渲染并核对 `scripts/migrate.sh` 与 `scripts/migrate.sh --grant-runtime`。设置 `KUBE_CONTEXT`、`NAMESPACE`、`IMAGE_REPOSITORY`、`IMAGE_DIGEST`、`MIGRATION_SECRET_NAME`、`RUNTIME_DATABASE_ROLE`。如启用镜像拉取 Secret 或节点预载，同时设置对应镜像参数。
3. 依次执行 `APPLY=1 sh scripts/migrate.sh` 与 `APPLY=1 sh scripts/migrate.sh --grant-runtime`，每一步都等 Job 完成。当前 `make release` 和 `make deploy` 不执行这两步。
4. 预览并部署同一 digest。确认 API、Bot、Worker 的 rollout 和就绪状态，检查 Worker 无启动错误，再运行 `make smoke` 和已授权的单聊回归。API 存活和就绪探针仅覆盖 API。

## 排障及回滚

```bash
make status
make logs DEPLOYMENT=<实际Deployment名称>
make rollback REVISION=<已验证的兼容版本> APPLY=1
make smoke
```

回滚前确认数据库迁移兼容性。不要自动执行数据库降级，不要覆盖现有 Secret、OAuth 配置或机器人设置。Smoke 通过不代表真实钉钉交互已验证。
