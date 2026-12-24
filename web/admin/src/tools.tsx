import './tools.css';
import {useState} from 'react';
import {api,useRead} from './api';

const layers = {agent:'Agent 工具',provider:'底层接口',business:'业务执行'};
type Layer = keyof typeof layers;
const hints = {
  agent:'按工具调用统计，同一步的事件与明细合并。目录包含注册但未调用的工具，不代表本企业已启用。',
  provider:'列出已知 MCP 接口，按已采集调用统计。单次工具调用可能访问多个接口，未单独采集的 OpenAPI 请求不在此列。',
  business:'仅统计经业务回查确认的写入。提案、确认卡和中间状态不计入，无法由此计算写入成功率。'
};
const interfaces:Record<string,string>={
  get_current_user_profile:'获取当前用户资料',get_user_info_by_user_ids:'按员工 ID 获取资料',
  query_busy_status:'查询忙闲状态',search_user_by_key_word:'按关键词搜索人员',
  get_conversation_info:'获取会话信息',delete_todo:'删除待办',get_document_content:'获取文档正文',
  get_document_info:'读取文档信息',download_file:'下载文件',get_todo_detail:'读取待办详情',
  get_group_members:'获取群成员',list_conversation_message_v2:'读取会话消息',list_nodes:'列出目录节点',
  get_user_todos_in_current_org:'查询本企业待办',list_permission:'读取文档权限',list_doc_versions:'查看文档版本',
  list_messages_by_ids:'按 ID 获取消息',get_recent_list:'获取最近访问记录',search_documents:'搜索文档',
  search_groups:'搜索群聊',search_at_me_message:'查找提及我的消息',search_messages_by_keyword:'按关键词搜索消息',
  list_topic_replies:'查询话题回复',unread_message_conversation_list:'查询未读会话',
  update_todo_done_status:'修改待办完成状态',update_todo_task:'更新待办',get_user_id_by_open_dingtalk_id:'转换钉钉用户标识'
};
const purpose:Record<string,string>={
 'agent.tool_search':'根据任务查找可用工具，不直接执行业务。',
 'agent.plan_task':'拆分用户目标，规划任务步骤。',
 'agent.enable_tools':'为后续步骤选择可用工具。',
 'agent.read_write_progress':'检查已提交操作的处理状态。',
 'agent.previous_message_todo':'依据上文提出创建待办的请求。',
 ask_user_question:'向用户补充询问执行所需的信息。',
 'workplace.people.search':'按关键词查找候选员工，未匹配时不计为执行失败。',
 'workplace.calendar.propose_update':'准备日程变更供确认，实际修改结果见业务执行。',
 'workplace.calendar.propose_cancel':'准备取消日程，等待用户确认。',
 'workplace.calendar.propose_event':'根据日期和参会人生成日程草案。',
 'workplace.calendar.propose_batch_create':'一次提出多条日程创建请求。',
 'workplace.todo.propose_task':'根据任务信息生成待办草案。',
 'workplace.calendar.manage_events':'组织日程查询和变更请求，写入结果单独统计。',
 'workplace.todo.manage_tasks':'组织待办变更请求，写入结果单独统计。',
 'workplace.calendar.list_events':'按日期范围列出日历中的安排。',
 'calendar.edit_active_attendee_card':'在提交变更前修改当前卡片的参会人。',
 'agent.evidence.report_conflict':'标注文档证据间的矛盾，便于复核。',
 'workplace.video_meetings.join_info':'查找指定视频会议的入会方式。',
 'workplace.groups.read_messages':'读取指定群聊中的消息上下文。',
 'workplace.people.detail':'查阅已定位员工的通讯录资料。',
 'workplace.people.self_profile':'读取当前用户自己的资料。',
 'workplace.docs.read':'获取指定文档中的内容。',
 'workplace.docs.search':'根据线索在可见范围内查找文档。',
 'workplace.document.search':'查找候选文档，供后续选取和阅读。',
 'workplace.document.read_content':'读取候选文档的正文片段。',
 'workplace.messages.check_inbox':'检查当前账号的收件情况。',
 'workplace.messages.list_my_mentions':'查找提及当前用户的消息。',
 'workplace.messages.list_unread_chats':'列出包含未读消息的会话。',
 'workplace.groups.read_detail':'读取指定群聊的基本信息。',
 'workplace.groups.search':'按用户提供的线索定位群聊。',
 'workplace.messages.search':'在可访问的聊天记录中检索消息。',
 'summary.group_message_labels':'归纳群聊中的消息类别。',
 'workplace.todo.list_tasks':'根据筛选条件读取待办清单。',
 'workplace.video_meetings.list':'按条件列出视频会议。'
};
const names:Record<string,string>={
  ...interfaces,
  'agent.tool_search':'工具检索','agent.plan_task':'任务规划','agent.enable_tools':'启用工具',
  'agent.read_write_progress':'查看写入进度','agent.previous_message_todo':'从上文创建待办',
  ask_user_question:'向用户澄清','workplace.docs.read':'读取文档','workplace.docs.search':'查找文档',
  'workplace.messages.check_inbox':'查看收件箱','workplace.messages.list_my_mentions':'查看提及我的消息',
  'workplace.messages.list_unread_chats':'查看未读会话','workplace.groups.read_detail':'群聊详情',
  'workplace.todo.manage_tasks':'管理待办','workplace.calendar.manage_events':'管理日程',
  'workplace.people.self_profile':'个人资料','workplace.people.search':'人员搜索','workplace.people.detail':'人员详情',
  'workplace.groups.search':'群聊搜索','workplace.groups.read_messages':'读取群消息',
  'workplace.messages.search':'消息搜索','summary.group_message_labels':'群消息分类',
  'workplace.calendar.list_events':'查询日程','workplace.calendar.propose_event':'发起日程创建',
  'workplace.calendar.propose_batch_create':'批量创建日程提案','workplace.calendar.propose_update':'日程修改提案',
  'workplace.calendar.propose_cancel':'日程取消提案','workplace.todo.list_tasks':'查询待办',
  'workplace.todo.propose_task':'待办创建提案','workplace.document.search':'文档检索',
  'workplace.document.read_content':'读取文档正文','agent.evidence.report_conflict':'报告证据冲突',
  'calendar.edit_active_attendee_card':'编辑会议参加人','workplace.video_meetings.list':'查询视频会议',
  'workplace.video_meetings.join_info':'获取入会信息',
  'calendar.create':'创建日程','calendar.update':'修改日程','calendar.delete':'取消日程',
  'calendar.add_attendees':'追加参会人','calendar.remove_attendees':'移除参会人',
  'todo.create':'创建待办','todo.update':'修改待办','todo.complete':'完成待办','todo.reopen':'重开待办','todo.delete':'删除待办'
};
const states={success:'成功',failure:'失败',unmatched:'未匹配',pending:'待确认',partial:'部分结果',returned:'已返回',unknown:'未知'};
type State=keyof typeof states;
type Row={layer:Layer;name:string;build:string|null;calls:number;active_users:number;successes:number;failures:number;
  avg_ms:number|null;p95_ms:number|null} & Record<Exclude<State,'success'|'failure'>,number>;
type Report={items:Row[];agent:string[];business:string[]};
type Call={at_time:string;id:string;state:State;outcome:string;request_id:string|null;build:string;ms:number|null};
const ms=(x?:number|null)=>x==null?'—':x.toLocaleString()+' ms';
const title=(s:string)=>Object.hasOwn(names,s)?names[s]:s;
const rate=(r?:Row)=>r && r.successes+r.failures ? (100*r.successes/(r.successes+r.failures)).toFixed(1)+'%' : '—';
const categories=['pending','unmatched','partial','returned','unknown'] as const;

function History({name,layer,build,hours,refresh,show}:{name:string;layer:Layer;build:string;hours:number;refresh:number;show:(id:string)=>void}){
  const [offset,page]=useState(0);
  const state=useRead<{items:Call[];more:boolean}>(api('tools/calls',new URLSearchParams({
    layer,name,build,hours:String(hours),offset:String(offset)
  })),refresh);
  if(state.status!=='ready')return <p role="status">{state.status==='error'?'调用明细加载失败，请刷新重试。':'正在读取调用记录…'}</p>;
  return <div className="tool-history">
    <p>调用记录 · {build||'全部版本'}　进入关联请求后，点击查看正文可按权限展开已留存的参数和结果。</p>
    {state.data.items.map(c=><div key={c.id}>
      <time>{new Date(c.at_time).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})}</time>
      <span>{states[c.state]} · {c.outcome}</span><code>{c.build}</code><span>{ms(c.ms)}</span>
      {c.request_id?<button onClick={()=>show(c.request_id!)}>查看关联请求 →</button>:<span>未关联到请求</span>}
    </div>)}
    {!state.data.items.length&&<p>当前范围暂无记录</p>}
    {(offset>0||state.data.more)&&<footer><button disabled={!offset} onClick={()=>page(offset-20)}>上一页</button>
      第 {1+offset/20} 页 <button disabled={!state.data.more} onClick={()=>page(offset+20)}>下一页</button></footer>}
  </div>
}

export function Tools({hours,refresh,show}:{hours:number;refresh:number;show:(id:string)=>void}){
  const [layer,setLayer]=useState<Layer>('agent');
  const [build,version]=useState(''),[compare,baseline]=useState('');
  const [query,search]=useState(''),[filter,scope]=useState('all'),[open,expand]=useState('');
  const state=useRead<Report>(api('tools',new URLSearchParams({catalog:'true',hours:String(hours)})),refresh);
  if(state.status!=='ready')return <p role="status">{state.status==='error'?'工具统计加载失败，请刷新或重新登录。':'正在汇总工具记录…'}</p>;
  const data=state.data;
  const builds=Array.from(new Set(data.items.flatMap(r=>r.build?[r.build]:[]))).sort();
  const selected=builds.includes(build)?build:'';
  const other=selected&&compare!==selected&&builds.includes(compare)?compare:'';
  const at=data.items.filter(r=>r.build===(selected||null));
  const subset=at.filter(r=>r.layer===layer);
  const rows=new Map(subset.map(r=>[r.name,r]));
  const comparison=new Map(data.items.filter(r=>r.layer===layer&&r.build===other).map(r=>[r.name,r]));
  const business=layer==='business';
  const all=Array.from(new Set([...(layer==='provider'?Object.keys(interfaces):data[layer]),...data.items.filter(r=>r.layer===layer).map(r=>r.name)]));
  const visible=all.filter(n=>{
    const r=rows.get(n);
    return (title(n)+' '+n).toLowerCase().includes(query.trim().toLowerCase())&&
      (filter==='all'||(filter==='idle'?!r:filter==='active'?!!r:!!r?.failures));
  }).sort((a,b)=>(rows.get(b)?.calls||0)-(rows.get(a)?.calls||0)||a.localeCompare(b));
  return <section className="tc">
    <div className="tc-tabs">{(Object.keys(layers) as Layer[]).map(k=>{
      const group=at.filter(r=>r.layer===k);
      return <button key={k} aria-pressed={layer===k} onClick={()=>{setLayer(k);expand('');scope('all');search('')}}>
        <span>{layers[k]}</span><strong>{group.reduce((n,r)=>n+r.calls,0)}</strong>
        <small>{k==='business'?'次已核实写入':'次调用'} · {group.length} 种</small>
      </button>
    })}</div>
    <div className="tc-panel">
      <div className="tc-bar">
        <input aria-label="查找工具" placeholder="搜索中文名称或工具 ID" value={query} onChange={e=>search(e.target.value)}/>
        <select aria-label="调用情况" value={filter} onChange={e=>scope(e.target.value)}>
          <option value="all">全部（{all.length}）</option><option value="active">有记录（{rows.size}）</option>
          <option value="idle">无记录（{all.length-rows.size}）</option>{!business&&<option value="failed">发生失败</option>}
        </select>
        <select aria-label="当前版本" value={selected} onChange={e=>{version(e.target.value);baseline('')}}>
          <option value="">全部版本</option>{builds.map(b=><option key={b}>{b}</option>)}
        </select>
        <select aria-label="对比版本" value={other} disabled={!selected||builds.length<2} onChange={e=>baseline(e.target.value)}>
          <option value="">{builds.length<2?'暂无其他版本':'选择对比版本'}</option>{builds.filter(b=>b!==selected).map(b=><option key={b}>{b}</option>)}
        </select>
      </div>
      <p>{hints[layer]}</p>
      {!business&&<p>成功率 = 成功 ÷（成功 + 失败）。待确认、未匹配、部分结果、仅返回和未知均单列，无明确结果时显示 —。</p>}
      <div className="tc-scroll"><table><thead><tr>
        <th>{layers[layer]} · {visible.length}</th><th>{business?'核实次数':'调用次数'}</th><th>人数</th>
        {!business&&<><th>成功</th><th>失败</th><th>成功率</th><th>其他结果</th></>}
        <th>平均耗时</th><th>P95</th>{other&&<th>对比版本<br/>次数 / {business?'P95':'成功率 / P95'}</th>}
      </tr></thead>
      {visible.map(n=>{
        const r=rows.get(n),prev=comparison.get(n);
        const active=open===n&&!!r;
        return <tbody key={n}><tr className={active?'tc-open':r?'':'tc-zero'}>
          <td><button aria-expanded={active} disabled={!r} onClick={()=>expand(active?'':n)}>{r?(active?'▾ ':'▸ '):''}{title(n)}</button>
            {title(n)!==n&&<code>{n}</code>}
            {layer==='agent'&&Object.hasOwn(purpose,n)&&<small>{purpose[n]}</small>}</td>
          <td><b>{r?.calls||0}</b></td><td>{r?.active_users||0}</td>
          {!business&&<><td>{r?.successes||0}</td><td className={r?.failures?'tc-bad':''}>{r?.failures||0}</td>
            <td>{rate(r)}</td><td>{r&&categories.some(k=>r[k])?categories.map(k=>r[k]?<span key={k}>{states[k]} {r[k]}</span>:null):'—'}</td></>}
          <td>{ms(r?.avg_ms)}</td><td>{ms(r?.p95_ms)}</td>
          {other&&<td>{prev?.calls||0} / {!business&&rate(prev)+' / '}{ms(prev?.p95_ms)}</td>}
        </tr>{active&&<tr><td colSpan={(business?5:9)+(other?1:0)}>
          <History key={selected+hours} {...{layer,hours,refresh,show}} name={n} build={selected}/>
        </td></tr>}</tbody>
      })}
      </table></div>
      {!visible.length&&<p className="tc-empty">没有符合条件的记录</p>}
    </div>
  </section>
}
