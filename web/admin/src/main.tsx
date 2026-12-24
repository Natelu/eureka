import {Quality,Benchmark,GroupsTable} from './quality';
import React, { Suspense, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import Alert from 'antd/es/alert';
import Button from 'antd/es/button';
import Card from 'antd/es/card';
import Col from 'antd/es/col';
import ConfigProvider from 'antd/es/config-provider';
import Descriptions from 'antd/es/descriptions';
import Empty from 'antd/es/empty';
import Flex from 'antd/es/flex';
import Layout from 'antd/es/layout';
import Menu from 'antd/es/menu';
import Row from 'antd/es/row';
import Segmented from 'antd/es/segmented';
import Space from 'antd/es/space';
import Spin from 'antd/es/spin';
import Statistic from 'antd/es/statistic';
import Tag from 'antd/es/tag';
import Typography from 'antd/es/typography';
import type { TableColumnsType, TableProps } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import 'antd/dist/reset.css';
import { api, useRead, root, oa } from './api';
import type { Load } from './api';
import type { EvalCase, EvalDetail, EvalRun, EvalSide, EventRow, Overview, Page, ToolRow, Trace, UserRow } from './types';
import './styles.css';
import './conversations.css';
import { Diagnosis, reason, receipt, classes, type Failure } from './diagnosis';
import { Conversations, ReviewBox, type Filters } from './conversations';

const { Title, Text, Paragraph } = Typography;
// Keep row generics when wrapping the table with React.lazy.
const Table = React.lazy(() => import('antd/es/table')) as unknown as <T extends object>(props: TableProps<T>) => React.ReactNode;
const loading = <div className="panel-state" aria-live="polite"><Spin description="加载中" /></div>;
const PAGE_LIMIT = 25;
const number = new Intl.NumberFormat('zh-CN');
const date = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23',
});
const fmt = (x: number | null | undefined) => x == null ? '未知' : number.format(x);
const pct = (n: number, d: number) => d > 0 ? `${(100 * n / d).toFixed(1)}%` : '—';
const ms = (x: number | null | undefined) => x == null ? '未知' : `${number.format(x)} ms`;
const time = (x: string | null | undefined) => {
  if (!x) return '—';
  const parsed = new Date(x);
  return Number.isNaN(parsed.getTime()) ? '—' : date.format(parsed);
};
const uuid = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;
const safeId = (x: string | null | undefined): x is string => Boolean(x && uuid.test(x));

const screens = {
  overview: { label: '总览', description: '区分请求、模型用量和采集缺口。' },
  requests: { label: '对话中心', description: '按用户和会话追踪提问、工具调用、回复与投递。' },
  issues: { label: '问题中心', description: '按请求受理时间筛选团队标记的问题，进入详情更新处理进度。' },
  tools: { label: '工具', description: '工具执行次数与写入结果分开。已核实写入只计入提交后确认的结果，不计尝试或确认卡。' },
  users: { label: '用户', description: '按用户统计用量。未匹配到钉钉姓名时显示用户编号。' },
  quality: { label: '采集质量',description:'检查记录覆盖率、阶段耗时和发布信息。' },
  benchmark: { label: '评测中心',description:'从对话中心建立脱敏案例，按相同标准对比版本。' },
  evaluation: { label: '回归', description: '按套件查看基线与候选版本的结果。测试由独立 Runner 执行。' },
} as const;
type Screen = keyof typeof screens;
type Route = { screen: Screen; trace: string | null; run: string | null };

function readRoute(): Route {
  const p = new URLSearchParams(location.search);
  const screen = p.get('view');
  const trace = p.get('trace');
  const run = p.get('run');
  return {
    screen: screen && Object.hasOwn(screens, screen) ? screen as Screen : 'overview',
    trace: safeId(trace) ? trace : null,
    run: safeId(run) ? run : null,
  };
}

const kindLabel: Record<string, string> = {
  diagnostic: '处理分支',
  request: '请求', decision: '决策', tool: '工具', model: '模型',
  delivery: '投递', business: '业务结果', result: '任务结果', health: '采集状态',
};
const states: Record<string, string> = {
  delivered: '已送达', submitted: '已提交', unsupported: '未支持', unavailable: '暂不可用',
  success: '成功', succeeded: '成功', ok: '成功', failed: '失败', error: '错误',
  timeout: '超时', pending: '等待', cancelled: '已取消', committed: '已提交',
  unknown: '未知', expired: '已过期', sent: '已发送', started: '开始',
  pass: '通过', fail: '未通过', invalid: '无有效分', replayed: '重放',
  recorded: '已记录', accepted: '已受理', saved: '已保存', selected: '已选择',
  unstable: '结果不稳定', product_timeout: '业务超时', product_failed: '业务失败',
  environment_error: '测试环境不可用', runner_timeout: '测试执行器超时',
  runner_failed: '测试执行器失败', runner_unavailable: '测试执行器不可用',
  invalid_evidence: '无有效证据', evidence_too_large: '证据超过上限', budget_exhausted: '耗时超过预算',
  no_match: '无匹配记录', partial: '部分结果', denied: '已拒绝', verified: '已验实',
};
const onlyOwn = (map: Record<string, string>, key: string) => Object.hasOwn(map, key) ? map[key] : key;
function Status({ value }: { value?: string }) {
  if (!value) return <Tag>未知</Tag>;
  const good = ['success', 'succeeded', 'ok', 'sent', 'committed', 'pass'];
  const bad = ['failed', 'error', 'timeout', 'fail'];
  return <Tag color={good.includes(value) ? 'success' : bad.includes(value) ? 'error' : undefined}>{onlyOwn(states, value)}</Tag>;
}

function LoadPanel<T>({ value, reload, children }: {
  value: Load<T>; reload: () => void; children: (data: T) => React.ReactNode;
}) {
  if (value.status === 'loading') return loading;
  if (value.status === 'error') {
    const auth = value.code === 401 || value.code === 403;
    return <Alert
      title={auth ? '没有查看权限' : value.code === 404 ? '未找到记录' : '暂时无法加载数据'}
      description={value.code === 401 ? '请在运维入口登录后重试。' : value.code === 403 ? '当前账号没有此资源的管理员权限。' : '请重试，或检查运维 API 是否可用。'}
      type={auth ? 'warning' : 'error'} showIcon
      action={value.code === 401 ? <Button href={root}>重新登录</Button> : <Button onClick={reload}>重试</Button>}
    />;
  }
  if (value.status === 'ready') return children(value.data);
  return null;
}

function Metric({ title, value }: { title: string; value: string }) {
  return <Col xs={12} md={8} xl={6}><Card size="small"><Statistic title={title} value={value} /></Card></Col>;
}

function OverviewView({ hours, refresh, reload, showTrace }: {
  hours: number; refresh: number; reload: () => void; showTrace: (trace: string) => void;
}) {
  const value = useRead<Overview>(api('overview', new URLSearchParams({ hours: String(hours) })), refresh);
  return <LoadPanel value={value} reload={reload}>{(d) => <Space orientation="vertical" className="full" size="large">
    <Card title="业务库 · 单聊与群聊" size="small">
      <Row gutter={[12,12]}>
        {Object.entries({greeting:'正常问候',capability:'能力咨询',business_failed:'业务执行失败',system_failed:'系统异常',
          unresolved:'原因待确认',received:'已受理请求',groups:'其中群聊',failed:'失败及结果未知',cards:'已接受的结果卡',
          outbox:'出站记录',accepted:'有接受时间',verified:'已回查写入',jobs:'当前队列（含执行中）'}).map(([k,title]) =>
            <Metric key={k} title={title} value={fmt(d.business[k])} />)}
      </Row>
      <Text type="secondary">按请求受理时间统计。正常问候与能力咨询不计失败。无明确原因的失败和未知结果单列，消息投递单独核对。</Text>
    </Card>
    <Title level={4}>采集器 · 仅含启用后的事件</Title>
    {!d.last_event_at && <Alert title="当前窗口内暂时没有采集事件" type="info" showIcon />}
    <Row gutter={[12, 12]}>
      <Metric title="请求数" value={fmt(d.requests)} />
      <Metric title="活跃用户" value={fmt(d.active_users)} />
      <Metric title="失败请求" value={fmt(d.failed_requests)} />
      <Metric title="回复投递尝试耗时 P95" value={ms(d.p95_ms)} />
      <Metric title="已知输入 token" value={fmt(d.input_tokens)} />
      <Metric title="已知输出 token" value={fmt(d.output_tokens)} />
      <Metric title="未报告 token 的尝试" value={fmt(d.unknown_token_attempts)} />
    </Row>
    <Card title="采集状态" size="small">
      <Descriptions column={{ xs: 1, md: 2 }} size="small" items={[
        { key: 'freshness', label: '最后事件（北京时间）', children: time(d.last_event_at) },
        { key: 'collector', label: '采集心跳（北京时间）', children: time(d.last_collector_at) },
        { key: 'drops', label: '近 24 小时活跃采集器报告丢数', children: fmt(d.dropped_events) },
      ]} />
    </Card>
    <Card title="最近异常" size="small">
      <Suspense fallback={loading}>
      <Table<EventRow>
        size="small" pagination={false} scroll={{ x: 590 }}
        dataSource={d.recent}
        rowKey={(x) => x.event_id ?? `${x.trace_id}-${x.created_at}-${x.kind}-${x.name}`}
        locale={{ emptyText: <Empty description="没有已采集的异常" /> }}
        columns={[
          { title: '时间（北京时间）', dataIndex: 'created_at', render: time },
          { title: '阶段', dataIndex: 'kind', render: (s: string) => onlyOwn(kindLabel, s) },
          { title: '异常说明', render: (_,r) => r.failure ? <>{reason(r.failure)}<br/><Text type="secondary">{receipt(r.failure)}</Text></> : r.name },
          { title: '结果', dataIndex: 'outcome', render: (s: string) => <Status value={s} /> },
          {
            title: '排查', key: 'trace',
            render: (_, row) => safeId(row.trace_id) ? <Button type="link" size="small" onClick={() => showTrace(row.trace_id!)}>查看链路</Button> : '—',
          },
        ]}
      />
      </Suspense>
    </Card>
  </Space>}</LoadPanel>;
}

function PageNav({ page, count, setPage }: {
  page: number; count: number; setPage: (n: number) => void;
}) {
  return <Flex className="pager" align="center" gap="small" justify="end">
    <Button disabled={page === 0} onClick={() => setPage(page - 1)}>上一页</Button>
    <Text type="secondary">第 {page + 1} 页</Text>
    <Button disabled={count < PAGE_LIMIT || (page + 1) * PAGE_LIMIT > 5000} onClick={() => setPage(page + 1)}>下一页</Button>
  </Flex>;
}

function ListView<T extends object>({ path, hours, refresh, reload, columns, rowKey }: {
  path: string; hours?: number; refresh: number; reload: () => void;
  columns: TableColumnsType<T>; rowKey: (row: T) => string;
}) {
  const [page, setPage] = useState(0);
  const params = new URLSearchParams({ limit: String(PAGE_LIMIT), offset: String(page * PAGE_LIMIT) });
  if (hours !== undefined) params.set('hours', String(hours));
  const value = useRead<Page<T>>(api(path, params), refresh);
  return <LoadPanel value={value} reload={reload}>{(d) => <Card size="small">
    <Table<T> dataSource={d.items} columns={columns} rowKey={rowKey} size="middle" pagination={false}
      scroll={{ x: 680 }} locale={{ emptyText: <Empty description="没有匹配记录" /> }} />
    <PageNav page={page} count={d.items.length} setPage={setPage} />
  </Card>}</LoadPanel>;
}

const toolsCols: TableColumnsType<ToolRow> = [
  { title: '工具', dataIndex: 'name' },
  { title: '执行次数', dataIndex: 'calls', align: 'right', render: fmt },
  { title: '使用人数', dataIndex: 'active_users', align: 'right', render: fmt },
  { title: '成功', dataIndex: 'successes', align: 'right', render: fmt },
  { title: '失败', dataIndex: 'failures', align: 'right', render: fmt },
  { title: '成功率', align: 'right', render: (_, row) => pct(row.successes, row.calls) },
  { title: '耗时 P95', dataIndex: 'p95_ms', align: 'right', render: ms },
  { title: '已核实写入', dataIndex: 'verified_writes', align: 'right', render: fmt },
];
const usersCols = (open:(key:string)=>void): TableColumnsType<UserRow> => [
  { title: '用户姓名', dataIndex: 'user_key', render: (key: string, row: UserRow) =>
    <Button type="link" disabled={!oa} onClick={()=>open(key)}>{row.display_name || '用户'} <Text type="secondary">#{key.slice(0, 6)}</Text></Button> },
  { title: '请求数', dataIndex: 'requests', align: 'right', render: fmt },
  { title: '失败请求', dataIndex: 'failed_requests', align: 'right', render: fmt },
  { title: '已知输入 token', dataIndex: 'input_tokens', align: 'right', render: fmt },
  { title: '已知输出 token', dataIndex: 'output_tokens', align: 'right', render: fmt },
  { title: '最近使用（北京时间）', dataIndex: 'last_seen', render: time },
];

const detailLabels: Record<string, string> = {
  phase: '阶段', decision_source: '决策来源', reason_code: '原因', error_code: '错误代码',
  status_code: '状态码', retry: '重试', attempted: '已尝试', attempts: '尝试次数',
  input_tokens: '输入 token', output_tokens: '输出 token', duplicates: '重复次数',
  model: '模型', usage_known: '用量已知', verified: '已验证',
  delivery_status: '投递状态', business_status: '业务状态', operation: '操作',
  stage: '阶段', result: '结果', outcome: '结果', code: '代码',
  event_type: '事件类别', schema_version: '格式版本', build: '版本', step_id: '步骤',
  attempt_count: '尝试次数', operation_id: '业务操作 ID', task_id: '任务 ID', reused: '复用结果',
};
const miniValue = (x: unknown) => typeof x === 'boolean' ? (x ? '是' : '否') : typeof x === 'number' ? fmt(x) : typeof x === 'string' && /^[A-Za-z0-9_.:/-]{1,90}$/.test(x) ? x : null;

function EventList({ events, empty }: { events: EventRow[]; empty: string }) {
  if (!events.length) return <Empty description={empty} />;
  return <ol className="timeline">{events.map((event, i) => <li key={event.event_id ?? i}>
    <Flex wrap align="center" gap="small">
      <Text strong>{event.name==='help_v1'?(event.details?.event_type==='reply_receipt_checked'?'查询帮助卡回执':'发送帮助卡'):event.name==='ops_request'?'收到请求':event.name==='ops_task_result'?'任务结束':event.name}</Text><Tag>{onlyOwn(kindLabel, event.kind)}</Tag>
      {event.details?.transaction_staged === true ? <Tag color="warning">待核实 · 事务内记录</Tag> :
        event.details?.event_type === 'ops_write_verified' ? <Tag color="success">已回查</Tag> :
        <Status value={event.outcome} />}
    </Flex>
    <Flex wrap gap="small" className="timeline-time">
      <Text type="secondary">{time(event.created_at)}</Text>
      {event.duration_ms != null && <Text type="secondary">{ms(event.duration_ms)}</Text>}
    </Flex>
    {event.details && <details className="timeline-details"><summary>技术字段</summary>
      {Object.entries(event.details)
        .filter(([key, value]) => Object.hasOwn(detailLabels, key) && miniValue(value) != null)
        .map(([key, value]) => <Tag key={key}>{detailLabels[key]}：{miniValue(value)}</Tag>)}
    </details>}
  </li>)}</ol>;
}

type RequestRow = { task_id:string; created_at:string; status:string; conversation_kind:string;
  build?:string; steps:number; question:boolean; reply:boolean; limited:boolean; card_accepted:boolean;
  delivery?:string; session_key?:string };
type Span = EventRow & { span_id:string; step_no?:number; limited:boolean; build:string };
type RequestInfo = RequestRow & { spans:Span[]; events:EventRow[]; review:boolean; truncated:boolean; failure?:Failure; classification?:string };
const requestCols = (show:(id:string)=>void):TableColumnsType<RequestRow> => [
  { title:'受理时间 · 北京', dataIndex:'created_at', render:time },
  { title:'会话', render:(_,r)=> <>{r.conversation_kind === 'group'?'群聊':'单聊'} <Text type="secondary">{r.session_key?.slice(0,8)}</Text></> },
  { title:'任务', render:(_,r)=><Status value={r.status.toLowerCase()} /> },
  { title:'投递', render:(_,r)=>r.card_accepted?'结果卡已接受':r.delivery || '—' },
  { title:'版本', render:(_,r)=>r.build?.slice(0,10) || '—' },
  { title:'工具步骤', render:(_,r)=>r.build ? r.steps : '—' },
  { title:'明细', render:(_,r)=>!r.build?'无采集':r.limited?'已过滤或截断':r.question && r.reply?'有问答':'部分记录' },
  { title:'操作', render:(_,r)=><Button type="link" onClick={()=>show(r.task_id)}>查看请求</Button> }
];

function Evidence({d}:{d:RequestInfo}) {
  const [contents,setContents] = useState<Record<string,unknown>>();
  const [error,setError] = useState('');
  const [busy,setBusy] = useState(false);
  useEffect(()=>{
    if (!contents) return;
    const timer = setTimeout(()=>setContents(undefined),120000);
    return ()=>clearTimeout(timer);
  },[contents]);
  async function reveal(form:React.FormEvent<HTMLFormElement>) {
    form.preventDefault();
    const token = String(new FormData(form.currentTarget).get('review'));
    form.currentTarget.reset();
    setError(''); setBusy(true);
    try {
      const res = await fetch(api('requests/'+d.task_id+'/content'),{method:'POST',cache:'no-store',
        credentials:'same-origin',redirect:'error',headers:oa?{'X-Ops-Action':'review'}:{'X-Ops-Review':token}});
      if (res.ok) setContents(await res.json());
      else setError(res.status===403?'凭据无效或无查看权限':res.status===404?'内容已过期或未留存':'暂时无法查看');
    } catch {setError('暂时无法查看')} finally {setBusy(false)}
  }
  const labels:Record<string,string> = {question:'用户提问',reply:'回复内容',proposal:'模型提出的参数',tool:'工具输入与结果',observation:'观察记录',mcp:'MCP 参数与返回',arguments:'实际查询条件'};
  const timings=(items:EventRow[])=>{
    const samples=items.flatMap(x=>x.duration_ms==null?[]:[x.duration_ms]);
    return samples.length?ms(samples.reduce((a,b)=>a+b,0)):'—';
  };
  const model=d.events.filter(x=>x.kind==='model');
  const first=model.find(x=>x.duration_ms!=null);
  const before=first?Date.parse(first.created_at)-Number(first.duration_ms)-Date.parse(d.created_at):-1;
  return <Card title="执行时间线 · 回复按提交记录展示" size="small">
    <Flex wrap gap="small" style={{marginBottom:14}}>
      <Tag>首轮模型前（含排队） {before>=0?ms(before):'—'}</Tag>
      <Tag>模型 {timings(model)}</Tag>
      <Tag>工具 {timings(d.spans.filter(x=>x.kind==='tool'))}</Tag>
      <Tag>发送 {timings(d.events.filter(x=>x.kind==='delivery'&&x.details?.event_type==='reply_send_finished'))}</Tag>
      {d.truncated&&<Tag color="orange">仅统计已加载部分</Tag>}
    </Flex>
    {!d.spans.length ? <Empty description="没有详细采集记录，历史正文不会回填" /> :
      <>{contents ? <Button onClick={()=>setContents(undefined)}>隐藏正文</Button> : d.review &&
        <form onSubmit={reveal} autoComplete="off"><Flex gap="small" wrap align="center">
          {!oa && <input type="password" name="review" required autoComplete="off" placeholder="个人审阅凭据" aria-label="个人审阅凭据"/>}
          <Button loading={busy} htmlType="submit">查看正文</Button>
          <Text type="secondary">访问会被审计，正文两分钟后隐藏</Text>
        </Flex></form>}
        {error && <Alert type="error" title={error}/>}
        <div style={{margin:'20px 0 0 6px'}}>
        {[...d.spans,...d.events.filter(e=>e.kind==='model'||e.kind==='delivery').map(e=>({...e,
          span_id:e.event_id!,limited:false,build:'',step_no:undefined}))].sort((a,b)=>a.created_at.localeCompare(b.created_at))
          .map(s=><div key={s.span_id} className="execution">
          <Flex gap="small" wrap align="center">
            <Text type="secondary">{time(s.created_at)}</Text>
            <Text strong>{labels[s.kind] || kindLabel[s.kind] || s.kind}</Text>
            {s.step_no != null && <Tag>步骤 {s.step_no}</Tag>}
            <Text code>{s.name}</Text><Status value={s.outcome.toLowerCase()}/>
            {s.duration_ms != null && <Text>{ms(s.duration_ms)}</Text>}
            {s.limited && <Tag color="warning">过滤或截断</Tag>}
          </Flex>
          {contents && s.build && <details open={['question','reply'].includes(s.kind)}>
            <summary>{['tool','mcp'].includes(s.kind)?'展开参数与返回结果':'正文'}</summary>
            <pre>{Object.hasOwn(contents,s.span_id) ? (typeof contents[s.span_id]==='string' ?
              String(contents[s.span_id]) : JSON.stringify(contents[s.span_id],null,2)) : '已过期或不可用'}</pre>
          </details>}
        </div>)}</div></>}
  </Card>;
}

function RequestView({id,refresh,reload}:{id:string;refresh:number;reload:()=>void}) {
  const value=useRead<RequestInfo>(api('requests/'+id),refresh);
  return <LoadPanel value={value} reload={reload}>{d=><Space orientation="vertical" size="large" className="full">
    <Flex gap="small" wrap><Text code copyable>{id}</Text><Status value={d.status.toLowerCase()} />
      {classes[d.classification||'']&&<Tag>{classes[d.classification!]}</Tag>}</Flex>
    {d.truncated && <Alert type="warning" title="仅显示前 100 条明细和前 200 条事件"/>}
    <Diagnosis failure={d.failure} events={d.events}/>
    <Evidence key={id} d={d}/>
    {oa&&<ReviewBox key={'review-'+id} id={id}/>}
    <Card title="运行事件 · 提交发送不代表客户端已收到" size="small"><EventList events={d.events} empty="没有运行事件"/></Card>
  </Space>}</LoadPanel>
}

function TraceView({ id, refresh, reload }: { id: string; refresh: number; reload: () => void }) {
  const value = useRead<Trace>(api(`traces/${id}`), refresh);
  return <LoadPanel value={value} reload={reload}>{(d) => <Space orientation="vertical" size="large" className="full">
    <Diagnosis failure={d.events.find(e=>e.failure)?.failure} events={d.events}/>
    {d.events.some(e=>['greeting','capability'].includes(e.classification||''))&&
      <Tag color="green">{classes[d.events.find(e=>['greeting','capability'].includes(e.classification||''))!.classification!]} · 不计入失败</Tag>}
    {oa&&Array.from(new Set(d.events.flatMap(e=>e.failure?[e.failure.task_id]:[]))).filter(safeId).map(id=>
      <Button key={id} type="primary" href={root+'?view=requests&trace='+id}>查看原问题、回复和执行明细</Button>)}
    <Text code copyable>{d.trace_id}</Text>
    {d.truncated && <Alert title="链路超过显示上限" description="这里只展示前 200 条事件。未显示的终态不能判定为失败或成功。" type="warning" showIcon />}
    <Card title="QA · 请求与可见交付" size="small">
      <Paragraph type="secondary">回执只反映消息投递状态。多次查询回执不代表重复发消息。</Paragraph>
      <EventList events={d.events.filter(e => e.kind === 'request' || e.kind === 'delivery')} empty="没有请求或投递记录" />
    </Card>
    <Card title="Process · 决策与工具链" size="small">
      <EventList events={d.events.filter(e => !['request', 'delivery', 'business', 'result'].includes(e.kind))} empty="没有可用过程记录" />
    </Card>
    <Card title="Result · 业务结果" size="small">
      <EventList events={d.events.filter(e => e.kind === 'business' || e.kind === 'result')} empty="没有业务终态记录，不能据此推断成功" />
    </Card>
  </Space>}</LoadPanel>;
}

const compact = (x: unknown) => typeof x === 'number' ? fmt(x) : typeof x === 'string' ? x : '—';
const grade = (side: EvalSide) => side?.score === 1
  ? <Tag color="success">1 · 通过</Tag>
  : side?.score === 0 ? <Tag color="error">0 · 失败</Tag> : <Status value={side?.status} />;
const deltaLabels: Record<string, string> = {
  improved: '0 → 1 改进', regressed: '1 → 0 退化', passed: '仍通过', failed: '仍失败',
  invalid: '无有效分', unstable: '结果不稳定',
};
function Delta({ value }: { value: string }) {
  return <Tag color={value === 'improved' ? 'success' : value === 'regressed' ? 'error' : undefined}>{onlyOwn(deltaLabels, value)}</Tag>;
}

function Attempts({ title, side }: { title: string; side: EvalSide }) {
  return <div>
    <Text strong>{title}</Text>
    {!(side?.attempts?.length) && <Text type="secondary">：无可用执行记录</Text>}
    {(side?.attempts ?? []).map((attempt, i) => <div className="attempt" key={i}>
      <Space wrap><Text>第 {i + 1} 次</Text><Status value={attempt.status} /><Text type="secondary">{ms(attempt.duration_ms)}</Text></Space>
      {attempt.checks?.length > 0 && <ul className="checks">
        {attempt.checks.map(check => <li key={check.id}>
          <Tag color={check.passed ? 'success' : 'error'}>{check.passed ? '通过' : '失败'}</Tag>
          <Text code>{check.id}</Text>
        </li>)}
      </ul>}
    </div>)}
  </div>;
}

function EvalView({ id, refresh, reload }: { id: string; refresh: number; reload: () => void }) {
  const value = useRead<EvalDetail>(api(`eval/runs/${id}`), refresh);
  return <LoadPanel value={value} reload={reload}>{(d) => <Space orientation="vertical" size="large" className="full">
    <Descriptions bordered size="small" column={{ xs: 1, md: 2 }} items={[
      { key: 'suite', label: '套件', children: d.suite },
      { key: 'time', label: '创建时间', children: time(d.created_at) },
      { key: 'baseline', label: '基线', children: <Text code>{d.baseline || '—'}</Text> },
      { key: 'candidate', label: '候选', children: <Text code>{d.candidate || '—'}</Text> },
      { key: 'baseline_pass', label: '基线通过 / 有效', children: `${compact(d.summary.baseline_passed)} / ${compact(d.summary.baseline_scored)}` },
      { key: 'candidate_pass', label: '候选通过 / 有效', children: `${compact(d.summary.candidate_passed)} / ${compact(d.summary.candidate_scored)}` },
      { key: 'coverage', label: '有效对比 / 总数', children: `${compact(d.summary.valid)} / ${compact(d.summary.total)}` },
      { key: 'verifier', label: '裁判版本 / 环境', children: `${compact(d.summary.verifier_version)} / ${compact(d.summary.profile)}` },
    ]} />
    {d.summary.release_eligible === false && <Alert title="未满足本套件的发布条件" description="查看退化、无有效分、不稳定或关键用例失败的记录。" type="warning" showIcon />}
    <GroupsTable groups={d.summary.groups}/>
    <Card title="逐条结果" size="small">
      <Table<EvalCase>
        size="small" dataSource={d.cases} scroll={{ x: 660 }}
        rowKey="id"
        pagination={{ pageSize: 25, hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: <Empty description="本次运行尚无用例结果" /> }}
        expandable={{ expandedRowRender: row => <Row gutter={[16, 12]}>
          <Col xs={24} md={12}><Attempts title="基线断言" side={row.baseline} /></Col>
          <Col xs={24} md={12}><Attempts title="候选断言" side={row.candidate} /></Col>
        </Row> }}
        columns={[
          { title: '用例', filters:[{text:'只看退化',value:'regressed'},{text:'无有效分',value:'invalid'},{text:'改进',value:'improved'}],onFilter:(v,r)=>r.delta===v, render: (_, row) => <Space wrap>{row.title || row.id}{row.critical && <Tag color="gold">关键</Tag>}</Space> },
          { title: '基线', render: (_, row) => grade(row.baseline) },
          { title: '候选', render: (_, row) => grade(row.candidate) },
          { title: '变化', render: (_, row) => <Delta value={row.delta} /> },
        ]}
      />
    </Card>
  </Space>}</LoadPanel>;
}

function App() {
  const [filters,setFilters]=useState<Filters>({});
  const [route, setRoute] = useState<Route>(readRoute);
  const [hours, setHours] = useState(24);
  const [evalHours, setEvalHours] = useState(168);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const sync = () => setRoute(readRoute());
    window.addEventListener('popstate', sync);
    return () => window.removeEventListener('popstate', sync);
  }, []);
  const reload = () => setRefresh(n => n + 1);
  const go = (next: Route) => {
    const params = new URLSearchParams();
    if (next.screen !== 'overview') params.set('view', next.screen);
    if (next.trace) params.set('trace', next.trace);
    if (next.run) params.set('run', next.run);
    history.pushState(null, '', `${root}${params.size ? `?${params}` : ''}`);
    setRoute(next);
  };
  const trace = route.trace;
  const run = route.screen === 'evaluation' ? route.run : null;
  const showTrace = (id: string) => go({ ...route, trace: id, run: null });
  const clearDetail = () => go({ ...route, trace: null, run: null });
  const evalCols: TableColumnsType<EvalRun> = [
    { title: '套件', dataIndex: 'suite' },
    { title: '基线', dataIndex: 'baseline', ellipsis: true },
    { title: '候选', dataIndex: 'candidate', ellipsis: true },
    { title: '候选通过 / 有效', render: (_, row) => `${compact(row.summary.candidate_passed)} / ${compact(row.summary.candidate_scored)}` },
    { title: '退化', render: (_, row) => compact(row.summary.regressed) },
    { title: '时间（北京时间）', dataIndex: 'created_at', render: time },
    { title: '结果', render: (_, row) => safeId(row.run_id) ? <Button type="link" onClick={() => go({ ...route, run: row.run_id })}>查看对比</Button> : '—' },
  ];
  return <Layout className="shell">
    <Layout.Header className="topbar">
      <div className="brand"><span className="brand-icon" aria-hidden="true">E</span> Eureka <span className="brand-sub">运维台</span></div>
      {oa ? <Button onClick={async()=>{const r=await fetch(root+'logout',{method:'POST',headers:{'X-Ops-Action':'logout'}});if(r.ok)location.replace(root+'?signedout=1')}}>退出登录</Button> : <Tag className="header-tag">只读</Tag>}
    </Layout.Header>
    <Layout.Content>
      <div className="body">
        <nav aria-label="运维导航">
          <Menu mode="horizontal" selectedKeys={[route.screen]} items={Object.entries(screens).filter(([key])=>oa||!['issues','quality','benchmark'].includes(key)).map(([key, info]) => ({ key, label: info.label }))}
            onClick={({ key }) => {setFilters({});go({ screen: key as Screen, trace: null, run: null })}} />
        </nav>
        <section className="heading">
          <div>
            {trace || run ? <Button className="back" type="link" onClick={clearDetail}>返回{screens[route.screen].label}</Button> : null}
            <Title level={2}>{trace ? '请求详情' : run ? '回归对比' : screens[route.screen].label}</Title>
            <Text type="secondary">{trace ? '查看已记录事件及结果证据' : run ? '对同一用例比较两版分数' : screens[route.screen].description}</Text>
          </div>
          <Flex wrap gap="small">
            {!trace && !run && route.screen!=='benchmark' && <Segmented
              aria-label="时间范围" value={route.screen === 'evaluation' ? evalHours : hours}
              onChange={route.screen === 'evaluation' ? setEvalHours : setHours}
              options={[{ label: '24 小时', value: 24 }, { label: '7 天', value: 168 }, { label: '30 天', value: 720 }]}
            />}
            <Button onClick={reload}>刷新</Button>
          </Flex>
        </section>
        <Suspense fallback={loading}>{trace && (route.screen==='requests'||route.screen==='issues') ? <RequestView id={trace} refresh={refresh} reload={reload}/> :
          trace ? <TraceView id={trace} refresh={refresh} reload={reload} /> :
          oa && (route.screen==='requests'||route.screen==='issues') ? <Conversations key={route.screen+hours}
            issues={route.screen==='issues'} hours={hours} refresh={refresh} filters={filters} change={setFilters} show={showTrace}/> :
          route.screen==='requests' ? <ListView<RequestRow> key={'requests-'+hours} path="requests" hours={hours} refresh={refresh} reload={reload} columns={requestCols(showTrace)} rowKey={r=>r.task_id}/> :
          run ? <EvalView id={run} refresh={refresh} reload={reload} /> :
          oa && route.screen==='quality' ? <Quality hours={hours} refresh={refresh}/> :
          oa && route.screen==='benchmark' ? <Benchmark refresh={refresh} show={id=>go({screen:'requests',trace:id,run:null})}/> :
          route.screen === 'overview' ? <OverviewView hours={hours} refresh={refresh} reload={reload} showTrace={showTrace} /> :
          route.screen === 'tools' ? <ListView<ToolRow> key={`tools-${hours}`} path="tools" hours={hours} refresh={refresh} reload={reload} columns={toolsCols} rowKey={r => r.name} /> :
          route.screen === 'users' ? <ListView<UserRow> key={`users-${hours}`} path="users" hours={hours} refresh={refresh} reload={reload} columns={usersCols(user=>{setFilters({user});go({screen:'requests',trace:null,run:null})})} rowKey={r => r.user_key} /> :
          <ListView<EvalRun> key={`eval-${evalHours}`} path="eval/runs" hours={evalHours} refresh={refresh} reload={reload} columns={evalCols} rowKey={r => r.run_id} />}</Suspense>
      </div>
    </Layout.Content>
  </Layout>;
}

const el = document.getElementById('root');
if (el) createRoot(el).render(<ConfigProvider locale={zhCN} theme={{
  token: { colorPrimary: '#2348d5', colorBgLayout: '#f4f6fa', borderRadius: 10, fontFamily: 'system-ui, sans-serif' },
}}><App /></ConfigProvider>);
