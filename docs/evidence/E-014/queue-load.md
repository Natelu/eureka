# E-014 Inbox、Worker 与 Outbox 并发基线

负载为 64 个合成私聊事件，每个交付 3 次。收件 8 并发，任务与出站各 4 并发，三个阶段分别计时。使用临时 PostgreSQL 和独立运行角色。测试从 Stream 回调解析入口开始，出站以模拟发送端返回 56 次受理与 8 次结果不明。每次出站重新核对入队员工和实际发送次数。

| 环境 | 收件 192 次 p95 | 任务 64 次 p95 | 出站 64 次 p95 |
|---|---:|---:|---:|
| 本地临时 PostgreSQL | 2.99 ms | 4.09 ms | 2.07 ms |
| eureka-dev 隔离 Job 首轮 | 14.83 ms | 17.65 ms | 164.47 ms |
| eureka-dev 隔离 Job 复跑 | 10.74 ms | 19.57 ms | 12.90 ms |

三个批次均得到 64 条 Inbox、64 个成功任务、64 条 Outbox，队列清空。每批 128 次重放未新增任务。64 次模拟发送均发给绑定员工，8 个 UNKNOWN 保持结果不明，再次调度未重发。p95 使用阶段内单次操作耗时的最近秩计算。收件分母包含首次和重放，任务与出站分母为已处理项。阶段计时和调用分母均由脚本输出。远端首轮出站 p95 的升高在复跑中未重现，暂无法归因。

本地复现

```sh
.venv/bin/python -m pytest -qs tests/test_inbox_postgres.py -k concurrent_queue_load
```

在批准的 `kubernetes-admin@kubernetes / eureka-dev` 中，使用已预载的 `73d353e` 运行时镜像和 `scripts/smoke-migration.py --queue-load --image <已预载的镜像及 manifest digest> --node <批准的测试节点>` 生成隔离 Job。先做服务端 dry-run，再提交并等待 Complete。查看 `check` 容器的 `Queue load` 行。首轮 Job 为 `eureka-v2-queue-load-ca4e30964583`，复跑使用相同配置并添加 `-r2` 名称后缀。

该负载覆盖应用与数据库队列、线程并发和模拟出站故障。实际 Stream 传输、钉钉限流及网络、长期高负载和真实业务写入的并发均待实测。表中时延以单批采样描述环境内行为。

## 员工积压碰撞

`test_model_query_quota_isolates_employee_backlogs` 用独立 PostgreSQL 连接保留员工 A 的未提交领取事务。另一个 Worker 在同一轮领取中绕过 A 的其他排队任务，领取员工 B 的任务。同名员工在其他安装和企业仍可领取。A 旧租约到期后由新 Worker 接手，排队任务按顺序继续。本地用例验证领取行为，未测真实模型的并发吞吐或端到端延迟。
