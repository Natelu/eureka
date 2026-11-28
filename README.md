# Eureka V2.0 研发启动包

本目录只包含研发规范、设计和待执行任务，不包含已实现业务代码，不包含真实凭证。将文件合并到本地 Eureka 仓库根目录（如有同名文件，先比较再合并），不要覆盖现有代码。

阅读顺序：AGENTS.md → docs/architecture.md → docs/adr/DECISIONS.md → docs/WBS.md → docs/capability-matrix.csv。

复制以下指令给你使用的 AI 编程工具，并让它能够读取本地仓库：

> 请完整阅读 AGENTS.md 和 docs 下的 Eureka V2.0 研发资料，将其作为当前研发基线。先检查已有仓库及环境，从 E-001 钉钉办公能力 PoC 和 E-002 环境摸底开始；优先验证用户身份下的群聊、历史消息和文档检索。不要虚构接口或测试结果，不要提前建设 LangGraph/MCP 通用平台。按 WBS 小步提交、测试、本地构建与经授权的远端 K8s 验证，持续更新能力矩阵、ADR 和任务状态。遇到缺少真实权限、凭证、集群访问时标明阻塞并询问必要的非敏感信息。

已知资源：域名和 Eureka 机器人已申请，远端 Kubernetes 集群已具备。实际域名、应用权限、镜像仓库、数据库、集群 context、运行时模型等待项目负责人提供或核验。开发辅助模型由用户指定，与生产 Runtime 模型独立。

## 开发与测试部署

```sh
uv sync --locked --group integration
uv run --locked --group integration pytest -q
```

使用完整提交 SHA 作为 IMAGE_TAG。设置 IMAGE_REPOSITORY 和 TARGET_PLATFORM 后运行 scripts/build.sh。本机缺少容器构建环境时，可设置已获准且通过 SSH 主机校验的 BUILD_SSH_HOST，在该主机的 Docker 上构建。SSH 输入是提交的归档。通过构建主机既有凭证推送镜像，记录发布 digest。

设置 KUBE_CONTEXT、NAMESPACE、IMAGE_REPOSITORY 和 IMAGE_DIGEST。scripts/deploy.sh 默认渲染清单，APPLY=1 时执行 Helm 发布与 rollout。随后运行 scripts/smoke-test.sh，通过 Kubernetes Service 验证存活和就绪端点。

通过私有仓库发布时，将 IMAGE_PULL_SECRET_NAME 指向发布命名空间内已有的只读仓库 Secret，IMAGE_DIGEST 使用仓库返回值。部署脚本和迁移脚本会给 Pod 配置 `imagePullSecrets`。也可用 Chart 的 `image.pullSecretName` 配置部署。

私有仓库认证不可用时，可用 PRELOADED_IMAGE_NODE 验证已有本地镜像的测试节点。由节点管理员将已构建镜像导入 containerd 的 k8s.io 命名空间，并让 CRI 按部署引用解析本地内容。Docker 归档导入后的 digest 由 containerd 实测获取，可能不同于仓库 digest。预载配置启用时，Pod 调度至该节点并使用 `imagePullPolicy: Never`。

回滚前用 `helm --kube-context "$KUBE_CONTEXT" -n "$NAMESPACE" history eureka-v2` 确认健康 revision 和对应镜像仍可用。执行 `helm --kube-context "$KUBE_CONTEXT" -n "$NAMESPACE" rollback eureka-v2 <revision> --wait --timeout 3m`，再用 `kubectl rollout status` 和 `scripts/smoke-test.sh` 核对就绪及 Service 探针。

为独立 V2 安装启用 bot、worker 或 OAuth 时，用 DEPLOY_VALUES 传入仅含 Secret 名称及开关的 values 文件。installationSecretName 绑定钉钉应用。用 `runtime.databaseSecretName` 指定运行账号的 DATABASE_URL Secret。未配置时从安装 Secret 取 DATABASE_URL，兼容已有部署。oauth.secretName 单独提供 DINGTALK_OAUTH_REDIRECT_URI 和 EUREKA_CREDENTIAL_KEY。live 探针验证进程。启用 OAuth 后，ready 探针还验证迁移后的凭证表可访问。

运行时启用前，设置 MIGRATION_SECRET_NAME 为拥有专用 V2 数据库迁移权限的 Secret，并沿用部署的 context、namespace、镜像和预载节点变量。scripts/migrate.sh 默认渲染 Job，APPLY=1 时创建 Job 并等待成功。Job 每个镜像 digest 执行一次，由专用迁移权限运行，正常发布保持 migration.enabled=false。数据库迁移按向前兼容方式执行。回滚 Helm 应用不等同于降级数据库。

迁移成功后，设置 RUNTIME_DATABASE_ROLE 为该数据库现有的独立运行登录角色。DBA 创建角色时需允许连接专用库，角色不应继承其他角色、拥有对象或拥有建表和安装变更权限。用 `scripts/migrate.sh --grant-runtime` 检查清单，再用 `APPLY=1` 给角色授予应用所需的表访问。升级后执行授权步骤，纳入该版本新增对象。

设置 INSTALLATION_SECRET_NAME 为运行时 `installationSecretName` 使用的同一 Secret。运行 `scripts/migrate.sh --register-installation` 检查 Job，再用 `APPLY=1` 注册安装。注册 Job 从迁移 Secret 取数据库连接，只从安装 Secret 取租户与安装 ID。重复执行时已启用记录可复用，已停用记录保持停用并返回错误。授权和注册成功后再启动 bot、worker 或 OAuth 回调。运行时数据库连接须指向同一专用 V2 数据库。

在预载节点上可运行独立迁移 smoke。使用 `python3 scripts/smoke-migration.py --image <V2 镜像及 digest> --node <已预载节点>` 渲染 Job，检查后通过批准的 context 和 namespace 创建。Job 在 Pod 内启动仅监听环回的 PostgreSQL，使用临时卷和合成数据。查看 Job 的 Complete 状态与 check 容器日志。这项测试无需业务数据库、钉钉凭证或外部回调。

测试模型路径使用私聊 `/ask <合成问题>`。开关 model.askEnabled 默认关闭，且依赖已准入的 OAuth 本人资料能力。启用前确认模型提供方、模型名称及数据处理范围。model.questionSecretName 提供单独的 EUREKA_MODEL_QUESTION_KEY，model.providerSecretName 提供 MODEL_CHAT_COMPLETIONS_URL、MODEL_NAME 和 MODEL_API_KEY。提供方凭证只注入 worker。该路径目前用于验证本人通讯录工具选择。
