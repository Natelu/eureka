# E-001 首轮只读验证（2026-11-27）

执行器 scripts/e001.py 离线比对脱敏观测；不会登录或发请求。工作目录为项目根目录。11 月 28 日已完成 [DWS 单账号候选通道实测](dws-single-user-2026-11-28.md)，V2 安装的 A/B 委托准入仍待完成。

## 实测顺序

1. 管理员以已发布测试安装为准，核验应用类型、具体接口文档及版本、可用凭证类别、已批委托权限和测试范围。经批准的同一安装下，普通员工 A、B 各自授权。在可信端核对租户、安装和实际授权主体，再将其映射为 A/B。身份不明时用 unknown，两位用户分别使用自己的凭证引用。别名本身无认证作用。
2. 使用现有且获准的合成测试资源。A 加入两个受限、不可公开搜索的群，机器人仅加入其中一个，B 均未加入。另设 A/B 可见的对照群。用钉钉客户端先核对群可发现性和各自历史可见性；分别固定机器人加入前后和未入群时的唯一消息标记、发送者、时区和时间窗。准备仅 A 可见、A/B 共享两份有独立检索标记的文档。记录索引就绪时间。创建资源、改权限和撤销授权需要明确批准。
3. 先验证 C06 群名检索，再验证 C07 指定群和时间窗读取、C08 消息关键词检索、C09 文档检索。A 正例与 B 反例使用同一目标和过滤条件，分别使用 B 自己可见的群、消息、文档作为正对照。受限资源的 ID、标题、片段或链接任一被披露即算命中。用可定位的来源核对目标，避免同名误判。记录翻页、时间窗与限流；不把中途停止算作空结果。
4. 最后由 A 撤销测试授权，用原绑定重放已成功的只读查询，核实拒绝原因；B 保持独立授权。实测报告另记撤销传播时间、B 重放结果、请求主体不匹配与跨安装拒绝的结果。出现越权即停止该通道试用。
5. 每次实测单独保存经过复核的脱敏记录，注明日期、环境别名、版本、已批 scope、实际执行身份、用例、时间窗、页数、覆盖范围、错误类别、来源核对方法和观测文件名。凭证、真实标识、回调地址、标题及正文均不进入仓库。逐项评审后人工更新能力矩阵；范围不足交负责人决定降级或暂停。

## 复现

```sh
python3 -m unittest discover -s tests -v
python3 scripts/e001.py > /tmp/eureka-observations.json
python3 scripts/e001.py /tmp/eureka-observations.json
```

空白模板运行返回 1。每条观测仅填写 case、actor 及 outcome 或 pages。成功检索优先记录有序 pages，每页保留 marker_seen、has_more 两个布尔值。只有已知完整覆盖才能记录 empty；截断、范围未知用 partial，权限语义不明用 error。acl_denied 仅用于已核实的资源级拒绝。revoked 要有撤销证据。缺页而已发现目标仍按命中处理。退出码 0 表示观测与全部样例预期相符，1 表示缺失、不确定或不符，2 表示文件无效。身份映射、凭证撤销和源数据真实性需另有实测证据。

## 接口核验

| 能力 | 首选核对项 | 仍需确认 |
|---|---|---|
| C04 用户授权 | 钉钉区分用户委托与应用凭证 | 目标安装实际获批委托权限、绑定和撤销 |
| C06 找群 | 官方 SDK 的 IM 模块有 searchInnerGroups 和 openSearchGroupList | 群可发现性、成员资格以及支持的凭证类型 |
| C07/C08 历史与关键词 | DWS 官方命令目录列出会话历史与消息搜索；OpenAPI 的 search 模块按 tabId 检索 | 用户原生历史检索接口、机器人入群前的范围和翻页。当前未核实通用个人历史 OpenAPI |
| C09 找文档 | 官方 SDK 的 doc 模块有 searchWorkspaceDocs | 空间边界、个人委托、不同资源的 ACL 与分页 |

依据为[钉钉用户委托凭证](https://opensource.dingtalk.com/developerpedia/docs/learn/permission/token/user_app_token/)、[IM SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/im_1_0/Dingtalk.php)、[文档 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/doc_1_0/Dingtalk.php)、[搜索 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/search_1_0/Dingtalk.php)及 [DWS 消息命令目录](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/skills/mono/references/products/chat.md)。SDK 方法仅用于定位候选接口。
