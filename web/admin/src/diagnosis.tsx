import Alert from 'antd/es/alert';
import Tag from 'antd/es/tag';
import type { EventRow } from './types';

export type Failure = {task_id:string;reason:string;is_help:boolean|null;delivery_status:string|null;
  classification?:string;stage?:string;observed_name?:string;observed_step?:string;observed_outcome?:string};
export const classes:Record<string,string>={greeting:'正常问候',capability:'能力咨询',business:'业务执行失败',system:'系统异常',unknown:'原因待确认'};
const stages:Record<string,string>={routing:'请求分流',planning:'规划与工具选择',model:'模型调用',
  validation:'参数校验',authorization:'个人授权校验',result_check:'结果校验',handoff:'写入交接',
  tool:'工具执行',decision:'执行决策',terminal:'任务结束',resume:'恢复任务'};
const codes:Record<string,[string,string]>={
  Unsupported:['未记录具体分支','历史记录只保留了 Unsupported。缺少分支证据，无法确认为何转入帮助流程。'],
  no_proposal:['没有选出可执行工具','检查原问题、当时启用的能力和模型决策。'],
  invalid_proposal:['工具提议未通过校验','检查工具名称、参数结构和必填字段。'],
  past_meeting:['会议时间已过','检查请求时间、时区和所选时间。'],
  group_not_found:['目标群未找到','检查群名称、成员身份与可见范围。'],
  context_reset:['交接前上下文已重置','当前草稿不能继续交接。'],
  rate_limited:['模型服务限流','模型服务返回 429，请核对调用频率和配额。'],
  access_denied:['模型服务拒绝访问','检查服务凭据、模型权限和访问策略。'],
  provider_error:['模型服务出错','上游服务返回 5xx。'],
  unexpected_status:['模型响应状态异常','上游返回了非预期的 HTTP 状态。'],
  response_too_large:['响应超过大小限制','检查模型输出长度和响应大小限制。'],
  timeout:['模型或工具调用超时','检查对应步骤耗时、网络和上游状态。'],
  response_deadline_exceeded:['接收模型响应超时','完整响应未在规定期限内返回。'],
  transport_error:['连接模型服务失败','检查网络连通性与服务状态。'],
  invalid_json:['模型响应无法解析','响应不是有效的 JSON 数据。'],
  incomplete_goal:['目标未完成','目标复核发现尚未完成的步骤。'],
  goal_conflict:['执行目标冲突','请检查模型决策与当前任务目标。'],
  planning_failed:['规划失败','请求未能生成有效的执行计划。'],
  model_failure:['模型调用未完成','检查模型调用阶段和响应记录。'],
  selection_open:['已有待处理的选人卡','需先在原卡选择或取消。'],
  selection_expired:['选人卡已提交、替换或失效','检查最新卡片的处理状态。'],
  source_unverified:['引用的消息未通过核实','未能唯一匹配原会话中的消息。'],
  context_missing:['缺少可引用的日历结果','检查之前的查询结果及修改权限。'],
  turn_limit:['对话达到上限','任务超过可继续追问的轮次或内容限制。'],
  resume_expired:['所选任务已过期或不可用','无法恢复此前的任务。'],
  reschedule_expired:['改时请求失效','查看原操作状态和确认时间。'],
  already_handled:['任务已处理或不可用','未能取得继续执行的权限。'],
  CredentialRevoked:['个人授权不可用','检查请求时的个人授权是否过期、已撤销或被替换。'],
  PermissionDenied:['权限不足','核对当前员工、资源访问范围和接口权限。'],
  InvalidArgument:['请求参数无效','展开对应工具的输入参数，核对必填项和格式。'],
  Transient:['服务暂时不可用','检查同一时段的接口异常与超时记录。'],
  Unclassified:['任务失败，未记录具体原因','请核对下方模型和工具事件。仅凭任务终态无法判断根因。']
};
const receipts:Record<string,string>={DELIVERED:'已送达',ACCEPTED:'平台已受理',FAILED:'投递失败',UNKNOWN:'投递结果未知',PENDING:'等待发送',SENDING:'发送中'};
const bad=new Set(['failure','failed','denied','error','unavailable','timeout','unsupported','unknown']);
export function reason(f:Failure){
  const label=codes[f.reason]||codes[({permission_denied:'PermissionDenied',credential_revoked:'CredentialRevoked',invalid_input:'InvalidArgument'} as Record<string,string>)[f.reason]];
  return [classes[f.classification||''],stages[f.stage||''],label?.[0]||f.reason].filter(Boolean).join(' · ');
}
export function receipt(f:Failure){
  return (f.is_help?'帮助卡':'回复')+' · '+(receipts[f.delivery_status||'']||f.delivery_status||'无投递记录');
}
export function Diagnosis({failure,events}:{failure?:Failure;events:EventRow[]}){
  const abnormal=events.find(e=>e.kind!=='result'&&bad.has(e.outcome.toLowerCase()));
  if(!failure&&!abnormal)return null;
  const related=failure?events.filter(e=>!e.task_id||e.task_id===failure.task_id):events;
  const execution=related.filter(e=>['model','tool','decision'].includes(e.kind));
  const first=execution.find(e=>bad.has(e.outcome.toLowerCase()));
  return <Alert showIcon type="warning" title={failure?reason(failure):'链路有异常事件'} description={<>
    {failure&&<p><Tag>{failure.reason}</Tag>
      <Tag color={failure.delivery_status==='DELIVERED'?'green':'default'}>{receipt(failure)}</Tag></p>}
    {failure&&codes[failure.reason]&&<p>{codes[failure.reason][1]}</p>}
    {failure?.observed_name&&<p>最近一次执行异常 · {failure.observed_step!=null?'步骤 '+failure.observed_step+' · ':''}{failure.observed_name}（{failure.observed_outcome}）</p>}
    {first?<p>首条执行异常 · {first.name}（{first.outcome}）</p>:
      !execution.length&&<p>当前记录中没有模型、决策或工具调用事件。</p>}
    {abnormal&&abnormal!==first&&<p>异常事件 · {abnormal.name}（{abnormal.outcome}）</p>}
  </>}/>;
}
