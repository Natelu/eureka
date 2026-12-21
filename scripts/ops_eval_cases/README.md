# Eureka 回归用例与 Runner

`local_contracts.v1.json` 调用候选分支已有的真实 Eureka 测试入口，外部平台为 fixture，数据库是临时 PostgreSQL。它覆盖视频会议授权网关、确认卡与重复点击、写后回查；不证明钉钉客户端投递、选项可点击、真实模型路由或多轮序号任务已通过。两份独立且干净的 checkout 必须明确指定，`--baseline` 与 `--candidate` 必须和对应 HEAD 完整 SHA 一致。使用包含 dev 和 integration 依赖的 Python 解释器；缺少依赖、用例跳过或临时 PostgreSQL 不可用，会显示无有效分。

在当前仓库运行，例如：

```sh
uv sync --locked --group integration
PYTHONPATH=src .venv/bin/python -m eureka.ops_eval \
  --suite scripts/ops_eval_cases/local_contracts.v1.json \
  --baseline "$(git -C "$BASE_CHECKOUT" rev-parse HEAD)" \
  --candidate "$(git -C "$CANDIDATE_CHECKOUT" rev-parse HEAD)" \
  --profile local-contracts --timeout 70 \
  --runner "$PWD/.venv/bin/python" "$PWD/scripts/ops_eval_local.py" \
  --baseline-dir "$BASE_CHECKOUT" --candidate-dir "$CANDIDATE_CHECKOUT"
```

`dingtalk_synthetic.v1.json` 定义更完整的“第二场怎么进”和“同名选人→口语改时→确认→重复点击”验收，但**未提供该套件的真实模型或钉钉客户端适配器**。运行此套件需接入受控的隔离环境和经过审批的测试帐号，在无真实用户和生产日程的专用测试资源上运行。不要将普通生产对话、平台凭证或旧运行轨迹作为输入。不得将本地契约测试等同于实机覆盖。

## 执行器协议

- 命令仅由受信任的本机／CI 操作员在 `--runner` 处提供，使用明确 argv、无 shell。它不是沙箱，也不是后台 API；不能从用例、模型或请求提供命令。运行不可信版本时另用隔离 CI 执行环境。
- stdin 是版本为 `1` 的 JSON：`run_id, suite_id, suite_version, case_id, side, target, repeat, attempt_key, input`。不传断言和预期结果。适配器应按唯一 attempt key 初始化和清理隔离资源，并用独立的只读回查取得证据，不信任助手的成功表述。环境按同样的模型、时钟、种子、权限和预算准备；不可锁定版本时不要声称变化只由代码引起。
- stdout 只发 `{"protocol":1,"status":"ok","evidence":{...}}`；也可发 `product_timeout`／`product_failed`（已核实为被测应用失败，记 0），或 `environment_error`（无分）。无法产出有效 JSON、执行器超时、资源/预算不齐均无分。适配器应为系统自身的产品超时预留时间，不要让它外溢成执行器超时。
- 断言支持 `eq`（严格类型；`false` 不等于 `0`）、`contains` 和非负整数 `le`。路径可包含 JSON 对象键或数组下标。改动夹具和断言要发布新 suite 版本；输出另带内容摘要和 verifier 版本。
- 输出只保留打分和断言名、布尔结果、耗时、无分原因，不带工具载荷、原文或 stdout/stderr。默认环境变量白名单，不传 Eureka 线上数据库配置；确有隔离测试参数需要给适配器时使用 `EUREKA_EVAL_ADAPTER_*`。
- 默认串行。每条所有必需断言通过才记 1；任何失败记 0；重复得分不一致标为 `unstable`，不重试直至成功。不通过关键用例、有退化、不可判定或不稳定则不建议发布。
- 退出码：0 为通过门禁，2 为回归或门禁失败，3 为存在不可判定样本，4 为持久化失败但 stdout 仍保存 JSON。输入用法错误由 argparse 退出。
- 可使用 `--persist --tenant <测试租户> --installation <测试安装>`，仅从 `EUREKA_EVAL_DATABASE_URL` 取连接；需要配置有权写 `eureka_ops.eval_runs` 的独立评测账号。不要使用生产业务角色。查询和报告均按租户／安装隔离。
