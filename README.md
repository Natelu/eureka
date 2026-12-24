# Eureka V2.0

Eureka 是钉钉办公助手，基于 Python、Docker 和 Kubernetes 构建。

当前研发重点是混合型 Agent Runtime：用现有工具验证基于证据的决策、跨工具组合和可靠执行。下一阶段从效果基线开始。见 [当前任务与验收](docs/WBS.md) 和 [Runtime 设计](docs/architecture.md#6-agent-runtime-详细设计)。

Kubernetes 使用同一镜像运行三个进程：

| 进程 | 职责 |
| --- | --- |
| API | 健康检查、OAuth 回调 |
| Bot | 接收钉钉消息 |
| Worker | 执行任务并回复 |

## 1. 机器人与模型配置

复制 [配置模板](deploy/eureka-dev.settings.example.yaml)，填写机器人和模型信息，沿用现有租户及安装 ID。

```bash
cp -n deploy/eureka-dev.settings.example.yaml deploy/eureka-dev.settings.local.yaml
chmod 600 deploy/eureka-dev.settings.local.yaml
```

OAuth、数据库连接、问句密钥和日历试点可在同一配置文件中按需启用。

### 机器人配置说明（DingTalk）

| 旧配置 | V2 配置 |
| --- | --- |
| `APP_SECRET` | `DINGTALK_CLIENT_SECRET` |
| `BOT_CONFIG.tenant` | `DINGTALK_TENANT_ID` |
| `BOT_CONFIG.clientId` | `DINGTALK_CLIENT_ID` |
| 无对应字段 | `DINGTALK_INSTALLATION_ID`：沿用已登记的安装 ID |
| 无对应字段 | `DINGTALK_ROBOT_CODE`：填写钉钉应用的机器人编码 |
| `personalScopes` | 通过 Helm OAuth 功能开关选择已获批权限 |

当前企业安装内能使用机器人的员工均可发起请求，无需预先收集员工 ID。应用可见范围由钉钉侧管理。旧的私聊及各业务员工名单不再生效，升级前请核对钉钉应用范围和写入开关。群内公开回复仍由 groupInteraction 单独控制。

- 日程读取由 oauth.calendarRead 控制，直接启动 Worker 时对应 EUREKA_CALENDAR_READ_ENABLED=1。日程和待办写入由 calendarPilot.enabled 和 todoPilot.enabled 控制，保留各自加密密钥。
- DWS 按 dwsMcp 及子功能开关启用，保留 dwsMcp.secretName。每位员工自行完成个人 OAuth，旧授权缺少新增权限时发送 /authorize。单独启用的 Todo MCP 通道仍需 /authorize-todo。
- API、Bot、Worker 和 Helm 模板按同一版本更新。回滚时需恢复上一版本的部署配置及原名单 Secret。只读探测脚本必须显式指定获准测试主体，不能从员工列表自动选人。

## 2. 本地开发与部署

Eureka 使用 Python/uv、Docker 和 Helm，通过 Makefile 统一管理测试、镜像构建、推送和远端部署。本地默认构建 `linux/amd64` 镜像，沿用现有 Helm 发布脚本更新远端测试集群。
注意 如果在macOS本地开发、测试，请选择合适的构建arch：M系列的`linux/arm64`，intel系列`linux/amd64`。

### 2.1 首次初始化

安装并启动 Docker，准备 uv、kubectl、Helm 和已授权的 kubeconfig。

Colima 用户执行（MAC环境、docker Desktop没有授权情况下，推荐使用Colima）

```bash
colima start
```

创建本地 `make.local.mk`，将其加入 `.gitignore`，不要写入凭证。

```makefile
KUBE_CONTEXT := kubernetes-admin@kubernetes
NAMESPACE := eureka-dev
RELEASE_NAME := eureka-v2
MIGRATION_SECRET_NAME := <本环境数据库所有者的 Secret 名>
RUNTIME_DATABASE_ROLE := <本环境已有的数据库运行角色>
```

核对部署目标与当前 Helm 配置一致，完成镜像仓库认证并检查开发环境：

```bash
docker login nmhhht2-registry.cucloud.cn
make check
uv sync --locked --group integration
make test
```

> 集群必须具备镜像拉取权限。若仍使用节点预载模式，须沿用既有预载发布流程，不可直接部署仓库 Digest。

### 2.2 镜像配置

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `REGISTRY` | `nmhhht2-registry.cucloud.cn` | 镜像仓库 |
| `PROJECT` | `eureka` | 仓库项目 |
| `IMAGE_NAME` | `eureka` | 镜像名称 |
| `ARCH` | `amd64` | 目标架构 |
| `TARGET_PLATFORM` | `linux/amd64` | 默认构建平台 |
| `IMAGE_TAG` | `YYYYMMDD-<Git SHA 前 4 位>` | 镜像 Tag，可自定义 |
| `GIT_COMMIT` | 当前 HEAD 完整 SHA | 源码归档和 OCI revision 标签 |
| `IMAGE_DIGEST` | 推送后由仓库返回 | 部署使用的不可变摘要 |

默认镜像地址：

```text
nmhhht2-registry.cucloud.cn/eureka/eureka:YYYYMMDD-ab12
```

可通过命令行临时覆盖参数：

```bash
make build ARCH=arm64
make release REGISTRY=other.example.com PROJECT=demo IMAGE_NAME=eureka ARCH=amd64 APPLY=1
```

也可在 `make.local.mk` 中长期覆盖 `REGISTRY`、`PROJECT`、`IMAGE_NAME`、`ARCH`，或直接覆盖 `IMAGE_REPOSITORY`、`TARGET_PLATFORM`。

分步执行时须保持仓库、架构和 Tag 一致。跨日期或切换提交后，用 `IMAGE_TAG=<构建时的 Tag>` 指定原版本。部署前确认目标节点架构。

### 2.3 日常开发

```bash
make test                # 本地测试
make lint                # Helm 检查

# 提交本次代码后执行
make release APPLY=1     # 一键发布
make status              # 查看远端状态
```

启用 Bot、Worker 或 OAuth 的环境在测试、构建和推送后，先用待发布镜像执行数据库前向迁移和运行角色赋权。两步成功后 Helm 才升级应用，随后执行 Smoke Test。每个环境配置自己的数据库所有者 Secret 和运行角色。

也支持分步执行：

| 命令 | 说明 |
| --- | --- |
| `make build` | 构建镜像 |
| `make push` | 推送镜像 |
| `make deploy` | 沿用当前 release 业务配置，默认从仓库按 push 摘要拉取镜像，做服务端预演，显示 Deployment、目标镜像和显式拉取策略 |
| `make deploy APPLY=1` | 预演成功后执行 Helm 升级并等待就绪 |
| `make smoke` | 执行冒烟测试 |
| `make status` | 查看远端状态 |

构建要求 Git 工作区干净。本地和 SSH 构建均归档当前 Git 提交，并写入 OCI 标签 `org.opencontainers.image.revision`。推送按 Tag 发布并记录仓库 Digest，部署读取该 Digest。一键发布在开始时确定 Tag，后续步骤沿用该值。部署失败时沿用 Helm atomic 机制，停止后续步骤。

### 运维平台独立发布

现有业务发布默认保持不变（`TARGET=business`）。已有 Ops 工作负载的环境可使用同一次构建、推送和不可变镜像摘要：

```bash
make deploy TARGET=all                      # 服务端预演，不修改资源
make release TARGET=all APPLY=1              # 业务迁移、Helm 升级及健康检查成功后更新 Ops
make release TARGET=ops APPLY=1 OPS_SCHEMA_COMPATIBLE=1  # 仅 Ops
```

`TARGET=ops` 不执行迁移；仅当已核实候选镜像与现有数据库 schema、角色授权及采集协议兼容时才设置 `OPS_SCHEMA_COMPATIBLE=1`。存在新迁移时走 `all`。业务升级或健康检查失败不触发 Ops 更新。联合发布要求 Helm release 与 namespace 对应：`eureka-dev/eureka-v2` 或 `alpha-eureka-dev/alpha-eureka-v2`。
`eureka-dev` 更新既有 `eureka-ops-oa`、`eureka-ops-analysis`；`alpha-eureka-dev` 仅更新既有 `alpha-ops-oa`。跨 namespace 的 `ops-identity` 不隐式更新（如有认证协议变更，需另行协调）。不创建 Deployment、不更改启动命令、Secret、权限、入口或采集配置。目标 Ops Pod 必须能通过现有节点/拉取凭证访问指定镜像仓库；预演不验证实际镜像拉取。

Ops 逐个校验版本并等待 rollout readiness；分析进程须额外观察分析心跳，OA 需独立实测。联合发布不是跨 Helm 与 Ops 的原子事务：业务成功后 Ops 失败会停止并报错，不自动回滚业务或数据库。故障时核实各工作负载实际 digest；仅在确认 schema 兼容后按各 Deployment 回退至先前已验证摘要。

### 2.4 排障与回滚

```bash
make status
make logs DEPLOYMENT=<实际Deployment名称>
make rollback REVISION=<已验证的兼容版本> APPLY=1
make smoke
```

> 执行上述排障命令前，请将尖括号占位符替换为实际值。

回滚前确认数据库迁移兼容性。不要自动执行数据库降级，不要覆盖现有 Secret、OAuth 配置或机器人设置。Smoke Test 通过不代表真实钉钉交互已验证。

## 3. 研发文档

- [研发约束](AGENTS.md)
- [架构设计](docs/architecture.md)
- [架构决策](docs/adr/DECISIONS.md)
- [研发计划与验收](docs/WBS.md)
- [钉钉能力矩阵](docs/capability-matrix.csv)
