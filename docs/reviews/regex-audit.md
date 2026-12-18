# 正则表达式评估 · 2026-12-18

基线为 agent-loop 的 e692618 和本地未跟踪的两个统计脚本。评估范围为 Git 跟踪及未忽略的工作区代码，含迁移、测试、构建与部署模板、脚本内嵌 JS。排除依赖、生成物、文档示例及 glob。未改变运行行为。

## 结论

优先处理会拦截用户请求、改变工具集合或丢失筛选条件的规则。用户追问追加参会人时，Worker 没有把待选人任务交给本轮决策。即使把所有正则换成模型，若仍然只给模型单条消息，它也无法安全地判断要修改哪个任务。反过来，回调、确认凭据和工具参数需要确定性校验，不能让模型决定是否合法。

对 213 个 Python 文件用 AST 统计直接调用，并核对模式定义、使用方、工具注册与提前返回点。运行时 25 个文件共 72 处（60 个 re.compile、7 个 re.fullmatch、5 个 re.search）。每个定义或直接调用计一次，拼接片段和编译后的多次调用不重复计。下表按主要职责唯一归类。数量不代表流量、错误率或影响大小。

| 职责 | 处数 | 建议 |
|---|---:|---|
| 自然语言、来源、条件与引用 | 48 | 将开放语义交给带上下文的结构化决策。明确、低歧义的快捷输入保留，命中也须核对任务状态。 |
| 协议、参数与安全格式 | 14 | 保留确定性检查，必要时共用格式定义。 |
| 证据定位与展示清理 | 5 | 保留可验证的字面匹配，展示清理限定用途。 |
| 群聊分句和判断 | 5 | 保留分句，推断只提供候选，保留原文和不确定性。 |

## 先处理的行为

下列为直接调用本地函数的合成样例。未命中只表明这个分支没有处理，不能据此推断最终模型回复。用户截图对应的待选人追问另有客户端和 Worker 证据。

| 入口 | 实际观察 | 影响与决策 |
|---|---|---|
| meeting_clarification.missing_meeting_time | “帮我约半小时后开会”返回 True。“帮我约明天开会，讨论三点建议”返回 False | 前者直接追问，后者跳过缺时提示。区分主题中的数字、相对开始时间、时长。 |
| meeting_time_reply | “下午两点半”命中，加“吧”不命中。“下个礼拜三下午两点半”和“往后推半小时”不命中。“15:60”命中格式但后续分钟校验拒绝 | 识别与校验分开。移动时间须有原始时间，不能默认从当前时刻推算。 |
| conversation._WEEKDAY、video_dates | “那下周三呢”命中，“下周三呢”不命中。“查下周的视频会议”命中，“查下周三的视频会议”和“查上周的视频会议”不命中 | VIDEO_LIST 仅注册在 fixed，普通规划无法直接选它。避免回退为全部日程。 |
| filtered_todo_request | “查今天到期的待办”命中，换“后天”或“下周”均不命中 | 底层支持相应 due 枚举，但普通 TODO_LIST 只收 status。无法保留范围时说明限制，不能静默放宽。 |
| is_todo_status_change_request | “把待办里标记为已完成的列出来”返回 True | profile_check 会提前返回不支持修改。优先区分查询与变更，同时维持禁止变更状态的工具边界。 |
| refers_to_calendar_query | “刚才那场会议不要改期”和“刚才那场会议室需要调整吗”均返回 True | 触发改期上下文分支，可能提前拒绝或限制提案类型。命中本身不会执行写入。先判断否定、询问和任务对象。 |
| requested_search_source | “查项目资料文档”返回 documents，“查项目安排文档”返回 None。“查下群里发过的文档”返回 messages | 词语出现在标题中会改变路由。保留显式来源约束，无法区分找原文或找聊天记录时澄清。 |
| is_conditional_todo | “今天下午有空就查未完成待办”命中，换“明天”不命中 | 现有执行器只验证今天下午。不能只放开识别，须让执行器验证同一时间窗和条件，否则可能无条件执行第二步。 |
| group_messages_reply._summary_section | “最终决定采用方案甲”和“最终决定采用方案甲的说法不属实”均归入讨论结论 | 当前会展示相关原话，但已分组片段可能不再送模型。对否定、转述、冲突保守归类，避免据此生成确定事实。 |
| group_history_request | “测试群本周聊了什么”命中，“测试群这周聊了什么”不命中 | 同义表达应得到同一时间窗，同时保留群历史限制。 |
| todo_candidate_position、parse_document_reference、office_queries._EVENT | “第十一条”可解析，“第十一份”和“第十一场会议的详情”不命中，换阿拉伯数字 11 均命中 | 序号解析可以共享，能否访问第 11 项仍取决于实际展示的列表。 |

### 快捷路径的保留条件

同时满足以下条件才建议在模型前直接返回。输入完整、无否定或复合目标，候选唯一且有效，所有限定条件都能映射到已准入的工具参数，服务端仍然验证授权、有效期和任务版本。缺少条件时，由模型在当前可用动作中提出选择，或直接澄清。无论是否采用模型，都不能取消协议校验。

- 已验证的正例包括“下午两点半”和“下午两点三刻”。在北京时间 2026-12-18 11:00 发起“帮我约明天开会”后，分别得到次日 14:30、14:45。单独“2点”会提示缺少上午或下午，值得作为迁移后的回归条件。
- 对跨业务相同词语，先区分含义再算日期。例如日程要读起止范围，待办要过滤截止日期，群历史不能读未来。时间计算器可以共享，领域政策继续独立。
- 明确输入直接走快捷路径可降低延迟和费用。反过来，固定识别一旦丢条件，后续模型没有机会纠正。现有样例来自有意挑选的边界输入，不作线上准确率估计。改成模型决策还会引入不确定性、延迟和额外上下文暴露，优先复用同一次规划，仅传必要的结构化字段。

## 逐文件处理意见

以下路径相对 src/eureka。P0 表示优先处理错误分流和丢条件，P1 表示随后改进覆盖或解释质量。建议未变更项目现有排期。

| 文件与行 | 处数 | 评估 |
|---|---:|---|
| tasks/meeting_clarification.py 21–34 | 9 | P0。日期、钟点、时段、时长、多场判断共同决定是否提前返回。逐步迁移到结构化增量，保留有效性、过去时间、跨午夜与过期检查。 |
| tools/calendar_tools.py 31 | 1 | P0。开头动词判断漏掉口语和省略，不能决定是否有权邀请或是否缺时间。 |
| tasks/calendar_context.py 8–9 | 2 | P0。两次 search 不验证指代和否定。用任务类型、版本和当前动作定位。 |
| tasks/conversation.py 17–21 | 3 | P0。将日期与状态变化统一为参数增量，保留原话题及未修改过滤器。 |
| tasks/video_meetings.py 6 | 1 | P0。视频类型独立于日期解析，明确视频时禁止降级为普通列表。 |
| tools/todo_tools.py 20、139–144 | 4 | P0。状态变更识别和三个查询规则需同时评测。禁止状态变更由能力准入保证。 |
| tasks/conditional_todo.py 14 | 1 | P0。条件与后续动作一起解析，条件无法证明就停止。 |
| agent/skills.py 13–21 | 5 | P0。来源规则影响候选工具，保留明确的来源限制及未接入来源提示，避免按标题子串排除。 |
| tasks/office_queries.py 26–36 | 5 | P1。四条编号/详情/入会/上下文规则可作快捷路径。空档查询共用时间解释，服务端计算忙闲。 |
| tasks/group_history_summary.py 28–37、74 | 5 | P1。历史、主题、发送者抽取保留显式群名和原词，统一时间计算。群历史本周截至今天，日程本周包含后续日期，策略需分开。 |
| tools/group_tools.py 30–32 | 3 | P1。保留明确的“人/群”标签。名称后缀猜测仅作提示，不能决定唯一目标。 |
| tasks/message_todo.py 10–27 | 4 | P1。保留明确编号选择，统一判定转待办意图、上下文和候选。原消息不得自行触发写入。 |
| tasks/document_jobs.py 29–33 | 2 | P1。复用类型化引用。各业务展示上限不同，序号须按原列表验证。 |
| tasks/document_content.py 28 | 1 | P1。保留书名号内精确标题，语义决定读取或总结，重名先消歧。 |
| tasks/write_progress.py 10–14 | 2 | P1。保留只读进度快捷查询，询问确认结果不能视作确认，多任务需定位。 |
| apps/card_callback.py 24、apps/oauth_callback.py 18、integrations/dingtalk/todo_mcp.py 26 | 3 | 保留。回调路径按各自固定后缀 fullmatch。可共享前缀约束，禁止任意路径。 |
| tasks/private_confirmation.py 11 | 1 | 保留。nonce 长度和字符集只是格式，仍需服务端校验身份、有效期及绑定。 |
| tasks/calendar_request.py 10–11、139 | 3 | 保留。时间戳、日期和摘要格式后继续核对日期、时区、次序与快照。 |
| integrations/dingtalk/todo.py 31、tools/calendar_tools.py 26–27、tools/group_tools.py 18 | 4 | 保留。可提取相同 ISO 日期/时间戳格式。各业务可接受的跨度和截止时间不同。 |
| tools/video_meetings.py 34–46 | 3 | 保留。会议号、HTTPS 与客户端链接白名单，原生链接还核对会议号，未知格式不透传。 |
| tasks/agent_message_search.py 26 | 1 | 保留。仅唯一 ADR/DEC 编号引导补查，不能扩大群范围。 |
| tasks/document_directory_read.py 16 | 1 | 保留。姓名和工号同行的字面证据用于约束候选，仍需目录核验。 |
| tasks/document_content.py 23–25 | 3 | 保留为预览文本简化。链接、标签、标题规则不能充当 HTML 安全过滤器。若需完整 Markdown 再评估解析器。 |
| tasks/group_messages_reply.py 22–33 | 5 | P1。分句保留，决策、不同意见、行动、疑问词判断仅作提示。需验证引语、否定和跨句修正。 |

## 工程与测试代码

- scripts/render-settings.py:18 和 scripts/smoke-migration.py:673 各一处。保留占位符和镜像摘要检查。前者只覆盖特定占位符格式，后者不验证镜像来源。
- Makefile:28、32、48–53、73 涉及帮助行拆分和筛选、镜像标签、日志提取、摘要两次检查和回滚版本。scripts/build.sh:9、15 检查标签、仓库字符与平台。deploy/helm/eureka/templates/api.yaml:2 检查摘要。scripts/deploy.sh:48–51 内嵌 Python 还有四处匹配 Deployment、名称、镜像与拉取策略，依赖渲染缩进，建议将来改为结构化读取。保留分层验证，跨入口用共同正反例防止漂移。日志格式可能变化，提取失败必须停止。
- tests/test_dws_messages_postgres.py:1876 使用一处合成标题提取，另有 10 个测试文件共 46 处 pytest.raises(match=...)。保留，异常匹配仅断言稳定片段。模拟匹配成功不能证明模型语义正确。
- 未跟踪 scripts/code_stats.sh:7、22–23 的同一测试文件模式用于两次 grep，scripts/code_quality_dashboard.py:80 的 JS 替换转义 HTML 特殊字符。保留，两个统计入口的测试文件判定可用同一目录样例对照。未修改脚本。
- 迁移与其余已检代码未发现额外显式正则。静态检索不覆盖第三方内部实现。Inbox 限制问题为 2048 字节，消息片段和文档另有输入路径。未做最坏情况性能压测，不能据此保证任意输入耗时。

## 迁移和验收建议

1. 先做可回放的同题对照。每例记录当前任务、输入、预期动作、目标、保留和变更字段、禁止发生的副作用。把本报告正反例纳入基线，增加无任务、两个任务、跨会话、撤权、过期、旧卡和并发回调。
2. 任务引擎从同一租户、安装、员工、会话、委托及已受理回复加载有效候选。模型仅提出新建、继续、修改、取消意图、询问进度或澄清及字段变化。没有匹配任务时不猜，多个可能目标先问。显式新请求不覆盖旧草稿。
3. 时间增量区分绝对时间、相对于本轮收件、相对于原任务、日期范围和时长。服务端按原消息时间与业务时区计算，验证日期、跨度、未来约束、冲突。例：“半小时后开会”从收件计算，“推迟半小时”从原开始计算并保留时长，“开半小时”只改时长。缺基准或上午下午不明时追问。
4. 先在离线或影子模式比较新旧决策，不重复调用业务工具。按场景记录正确任务率、时间和筛选字段保真率、误拦截、误触发、澄清、帮助回退、模型调用数、延迟和 token。快捷路径仅在同等正确且节省成本时保留。模型不可用时不扩大查询、不执行未确认操作。
5. 分批接入会议选人/补时和日程、视频、待办续查，之后扩展群与文档。修改草稿原子换版，旧卡拒绝，最终独立确认，幂等和回查不变。真机统一验收时单列客户端、服务端、模型决策与 Gateway 结果，写入需另有批准。

## 复核方法

在仓库根目录执行下列只读检查。报告中的函数样例无需访问模型、企业服务或个人数据。Python 扫描只统计直接 re 调用，另需检查导入别名、测试断言、脚本及模板。

```bash
PYTHONPATH=src .venv/bin/python - <<'PY'
import ast, collections, pathlib, subprocess
paths = subprocess.check_output(
    ['git', 'ls-files', '-co', '--exclude-standard', '*.py'], text=True
).splitlines()
counts = collections.Counter()
for path in paths:
    for node in ast.walk(ast.parse(pathlib.Path(path).read_text())):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == 're':
            counts[path] += 1
print(len(paths), counts, sum(v for k, v in counts.items() if k.startswith('src/')))

from eureka.tasks.meeting_clarification import meeting_time_reply, missing_meeting_time
from eureka.tasks.calendar_context import refers_to_calendar_query
from eureka.tools.todo_tools import is_todo_status_change_request, filtered_todo_request
print([bool(meeting_time_reply(q)) for q in ('下午两点半', '下午两点半吧', '明早9点')])
print(missing_meeting_time('帮我约半小时后开会'))
print(refers_to_calendar_query('刚才那场会议不要改期'))
print(is_todo_status_change_request('把待办里标记为已完成的列出来'))
print(filtered_todo_request('查下周到期的待办'))
PY
```
