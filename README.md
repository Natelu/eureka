# Eureka V2.0

Eureka 是钉钉办公助手。Kubernetes 使用同一镜像运行三个进程：API 处理健康检查和 OAuth 回调，Bot 接收钉钉消息，Worker 执行任务并回复。

## 本地测试

```sh
uv sync --locked --group integration
uv run --locked --group integration pytest -q
```

## 运行配置

### 更新机器人和模型

复制 [配置模板](deploy/eureka-dev.settings.example.yaml)，填写机器人、员工名单和模型信息。沿用现有租户及安装 ID。OAuth、数据库连接、问句密钥和日历试点可在同一文件按需启用对应段落。

| 旧配置 | V2 配置 |
| --- | --- |
| `APP_SECRET` | `DINGTALK_CLIENT_SECRET` |
| `BOT_CONFIG.tenant` | `DINGTALK_TENANT_ID` |
| `BOT_CONFIG.clientId` | `DINGTALK_CLIENT_ID` |
| 无对应字段 | `DINGTALK_INSTALLATION_ID` 沿用 Eureka 已登记的安装 ID |
| 无对应字段 | `DINGTALK_ROBOT_CODE` 填钉钉应用的机器人编码 |

旧 `BOT_CONFIG.members` 填入 `EUREKA_PRIVATE_MEMBERS`，格式为员工 staffId 的 JSON 数组。省略时沿用现有部署行为，填 `[]` 时禁止全部私聊请求。旧 `personalScopes` 通过 Helm 的 OAuth 功能开关选择已获批权限。

```sh
cp -n deploy/eureka-dev.settings.example.yaml deploy/eureka-dev.settings.local.yaml
chmod 600 deploy/eureka-dev.settings.local.yaml
```

#### 预检并应用

```sh
(
  set -e
  set -o pipefail

  ctx=kubernetes-admin@kubernetes
  ns=eureka-dev

  kubectl --context "$ctx" -n "$ns" create \
    --dry-run=client -f deploy/eureka-dev.settings.local.yaml -o json |
    python3 scripts/render-settings.py |
    kubectl --context "$ctx" -n "$ns" apply \
      --server-side --field-manager=eureka-settings -f -

  for component in api bot worker; do
    kubectl --context "$ctx" -n "$ns" rollout restart "deployment/eureka-v2-$component"
    kubectl --context "$ctx" -n "$ns" rollout status "deployment/eureka-v2-$component" --timeout=180s
  done

  KUBE_CONTEXT="$ctx" NAMESPACE="$ns" sh scripts/smoke-test.sh
)
```

通过后去掉 `--dry-run=server` 执行更新，再重新部署对应 Pod。首次启用模型需配置 Helm 的 `model.providerSecretName` 和 `model.questionSecretName`，并打开 `model.askEnabled`。

### Helm 与 Secret

为独立 V2 安装启用 bot、worker 或 OAuth 时，用 DEPLOY_VALUES 传入仅含 Secret 名称及开关的 values 文件。installationSecretName 绑定钉钉应用。用 `runtime.databaseSecretName` 指定运行账号的 DATABASE_URL Secret。未配置时从安装 Secret 取 DATABASE_URL，兼容已有部署。oauth.secretName 单独提供 DINGTALK_OAUTH_REDIRECT_URI 和 EUREKA_CREDENTIAL_KEY。live 探针验证进程。启用 OAuth 后，ready 探针还验证迁移后的凭证表可访问。

### 模型联调

测试模型路径使用私聊 `/ask <合成问题>`。开关 model.askEnabled 默认关闭，且依赖已准入的 OAuth 本人资料能力。启用前确认模型提供方、模型名称及数据处理范围。model.questionSecretName 提供单独的 EUREKA_MODEL_QUESTION_KEY，model.providerSecretName 提供 MODEL_CHAT_COMPLETIONS_URL、MODEL_NAME 和 MODEL_API_KEY。提供方凭证只注入 worker。该路径目前用于验证本人通讯录工具选择。

## 构建镜像

使用完整提交 SHA 作为 IMAGE_TAG。设置 IMAGE_REPOSITORY 和 TARGET_PLATFORM 后运行 scripts/build.sh。本机缺少容器构建环境时，可设置已获准且通过 SSH 主机校验的 BUILD_SSH_HOST，在该主机的 Docker 上构建。SSH 输入是提交的归档。通过构建主机既有凭证推送镜像，记录发布 digest。

### 私有仓库拉取

通过私有仓库发布时，将 IMAGE_PULL_SECRET_NAME 指向发布命名空间内已有的只读仓库 Secret，IMAGE_DIGEST 使用仓库返回值。部署脚本和迁移脚本会给 Pod 配置 `imagePullSecrets`。也可用 Chart 的 `image.pullSecretName` 配置部署。

### 测试节点预载

私有仓库认证不可用时，可用 PRELOADED_IMAGE_NODE 验证已有本地镜像的测试节点。由节点管理员将已构建镜像导入 containerd 的 k8s.io 命名空间，并让 CRI 按部署引用解析本地内容。Docker 归档导入后的 digest 由 containerd 实测获取，可能不同于仓库 digest。预载配置启用时，Pod 调度至该节点并使用 `imagePullPolicy: Never`。

## 数据库初始化与迁移

首次安装时，按迁移、运行角色授权、安装注册的顺序执行。已有安装升级时，按版本需要执行迁移及授权。

### 迁移数据库

运行时启用前，设置 MIGRATION_SECRET_NAME 为拥有专用 V2 数据库迁移权限的 Secret，并沿用部署的 context、namespace、镜像和预载节点变量。scripts/migrate.sh 默认渲染 Job，APPLY=1 时创建 Job 并等待成功。Job 每个镜像 digest 执行一次，由专用迁移权限运行，正常发布保持 migration.enabled=false。数据库迁移按向前兼容方式执行。回滚 Helm 应用不等同于降级数据库。

### 授权运行角色

迁移成功后，设置 RUNTIME_DATABASE_ROLE 为该数据库现有的独立运行登录角色。DBA 创建角色时需允许连接专用库，角色不应继承其他角色、拥有对象或拥有建表和安装变更权限。用 `scripts/migrate.sh --grant-runtime` 检查清单，再用 `APPLY=1` 给角色授予应用所需的表访问。升级后执行授权步骤，纳入该版本新增对象。

### 注册钉钉安装

设置 INSTALLATION_SECRET_NAME 为运行时 `installationSecretName` 使用的同一 Secret。运行 `scripts/migrate.sh --register-installation` 检查 Job，再用 `APPLY=1` 注册安装。注册 Job 从迁移 Secret 取数据库连接，只从安装 Secret 取租户与安装 ID。重复执行时已启用记录可复用，已停用记录保持停用并返回错误。授权和注册成功后再启动 bot、worker 或 OAuth 回调。运行时数据库连接须指向同一专用 V2 数据库。

### 隔离验证迁移

在预载节点上可运行独立迁移 smoke。使用 `python3 scripts/smoke-migration.py --image <V2 镜像及 digest> --node <已预载节点>` 渲染 Job，检查后通过批准的 context 和 namespace 创建。Job 在 Pod 内启动仅监听环回的 PostgreSQL，使用临时卷和合成数据。查看 Job 的 Complete 状态与 check 容器日志。这项测试无需业务数据库、钉钉凭证或外部回调。

## 发布与回滚

### Helm 发布与健康检查

设置 KUBE_CONTEXT、NAMESPACE、IMAGE_REPOSITORY 和 IMAGE_DIGEST。scripts/deploy.sh 默认渲染清单，APPLY=1 时执行 Helm 发布与 rollout。随后运行 scripts/smoke-test.sh，通过 Kubernetes Service 验证存活和就绪端点。

### Eureka 边缘 Nginx

通过发布 values 设置 `edgeNginx.enabled: true`，让 Eureka Helm release 管理 Nginx Deployment。发布命名空间内需已有 `eureka-edge-nginx` ConfigMap，包含 `eureka.conf`。新环境可从受控配置文件创建该 ConfigMap。TLS 文件由边缘节点原有目录提供。

现有 `eureka-dev` Deployment 首次纳入 Helm 时，先为该 Deployment 补齐归属信息，再用当前 release 的镜像和开关执行升级。以下命令只标记 Deployment，ConfigMap 由运维单独维护。

```sh
kubectl --context kubernetes-admin@kubernetes -n eureka-dev label deployment eureka-edge-nginx app.kubernetes.io/managed-by=Helm
kubectl --context kubernetes-admin@kubernetes -n eureka-dev annotate deployment eureka-edge-nginx \
  meta.helm.sh/release-name=eureka-v2 meta.helm.sh/release-namespace=eureka-dev
helm --kube-context kubernetes-admin@kubernetes -n eureka-dev upgrade eureka-v2 deploy/helm/eureka \
  --reuse-values --set edgeNginx.enabled=true --wait --timeout 3m
```

接管后验证 Nginx rollout、`nginx -t` 和 HTTPS 回调。回滚前确认目标 revision 的清单包含 Nginx Deployment。若需回退到接管前的 revision，先备份边缘 Deployment 清单，回滚后按备份恢复 HTTPS 入口。

### 回滚应用

回滚前用 `helm --kube-context "$KUBE_CONTEXT" -n "$NAMESPACE" history eureka-v2` 确认健康 revision 和对应镜像仍可用。执行 `helm --kube-context "$KUBE_CONTEXT" -n "$NAMESPACE" rollback eureka-v2 <revision> --wait --timeout 3m`，再用 `kubectl rollout status` 和 `scripts/smoke-test.sh` 核对就绪及 Service 探针。

## 研发文档

- [研发约束](AGENTS.md)
- [架构设计](docs/architecture.md)
- [架构决策](docs/adr/DECISIONS.md)
- [研发计划与验收](docs/WBS.md)
- [钉钉能力矩阵](docs/capability-matrix.csv)
