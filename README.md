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

私有仓库认证不可用时，可用 PRELOADED_IMAGE_NODE 验证已有本地镜像的测试节点。由节点管理员将已构建镜像导入 containerd 的 k8s.io 命名空间，并让 CRI 按部署引用解析本地内容。Docker 归档导入后的 digest 由 containerd 实测获取，可能不同于仓库 digest。该模式限定调度到预载节点。常规调度使用仓库 digest 和集群的只读拉取授权。
