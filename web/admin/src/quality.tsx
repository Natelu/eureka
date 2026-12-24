import {useEffect,useState} from 'react';
import {api,useRead} from './api';
import './quality.css';

type Metric={history:boolean;version:string;total:number;messages:number;questions:number;replies:number;pairs:number;
  tools:number;intact:number;returned:number;limited:number;before_ms:number|null;model_ms:number|null;tool_ms:number|null;send_ms:number|null};
type Report={rows:Metric[];health:{live:number;heartbeat?:string;dropped:number};
  releases:{build:string;image:string;git_ref:string|null;model:string;prompt:string;deployed_at:string}[]};
const when=(s?:string)=>s?new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'暂无';
const pct=(x:number,n:number)=>n?(100*x/n).toFixed(1)+'%':'—';
function Meter({label,x,n}:{label:string;x:number;n:number}){
  return <div className="qm"><span>{label}</span><strong>{pct(x,n)}</strong>
    <progress value={x} max={n||1}/><small>{x} / {n}</small></div>;
}
export function Quality({hours,refresh}:{hours:number;refresh:number}){
  const state=useRead<Report>(api('quality',new URLSearchParams({hours:String(hours)})),refresh);
  if(state.status!=='ready')return <p>{state.status==='error'?'查询失败，请刷新重试':'正在汇总…'}</p>;
  const {rows,health,releases}=state.data;
  const sum=(key:keyof Metric,history=false)=>rows.filter(x=>x.history===history).reduce((v,x)=>v+Number(x[key]||0),0);
  return <div className="ops-panel">
    <article><h3>采集健康 <b className={health.live?'good':'bad'}>{health.live?health.live+' 个近期心跳':'无近期心跳'}</b></h3>
      最近心跳 {when(health.heartbeat)}　近 24 小时活跃采集器累计丢弃 {health.dropped??'—'} 条
      <p>历史任务 {sum('total',true)} 条单列。采集期 {sum('total')} 条中，普通消息 {sum('messages')} 条，截断或过滤 {sum('limited')} 条。</p>
      <div className="qgrid"><Meter label="问题记录" x={sum('questions')} n={sum('total')}/>
        <Meter label="回复记录" x={sum('replies')} n={sum('total')}/>
        <Meter label="问答配对" x={sum('pairs')} n={sum('total')}/>
        <Meter label="工具输入输出未截断" x={sum('intact')} n={sum('tools')}/>
        <Meter label="工具非异常返回记录" x={sum('returned')} n={sum('tools')}/></div>
      <small>按任务和已记录的工具步骤计数。含卡片与续办，不代表业务成功或正文仍在保留期内。未记录的调用无法推断。</small>
    </article>
    <article><h3>各版本耗时 · 毫秒</h3><table><thead><tr>{['执行版本','任务','配对','首轮模型前','模型','工具','发送'].map(v=><th key={v}>{v}</th>)}</tr></thead>
      <tbody>{rows.map(r=><tr key={String(r.history)+r.version}><td>{r.history?'历史 · ':''}{r.version==='unknown'?'版本未知':r.version}</td>
        <td>{r.total}</td><td>{r.pairs}</td>{[r.before_ms,r.model_ms,r.tool_ms,r.send_ms].map((v,i)=><td key={i}>{v??'—'}</td>)}</tr>)}</tbody></table>
      <small>各阶段按有记录的任务求平均。首轮模型前含排队和预处理。并行步骤耗时不能相加当作总延迟。</small>
    </article>
    <article><h3>发布记录 · 最近 30 次</h3>{!releases.length&&'暂无已核验的发布记录'}
      {releases.map(r=><details key={r.deployed_at+r.build}><summary>{when(r.deployed_at)}　{r.build}　{r.model||'模型未知'}</summary>
        <p>代码 {r.git_ref||'未知'}　提示词 {r.prompt||'未知'}</p><code>{r.image}</code></details>)}</article>
  </div>;
}

const dimensions:Record<string,string>={completion:'任务完成',accuracy:'结果准确',tool:'工具选择',arguments:'参数准确',
  context:'上下文',experience:'回复质量',efficiency:'效率'};
const fields:Record<string,string>={question:'合成问题及上下文',fixture:'模拟环境',tool:'预期工具（逗号分隔或无）',arguments:'预期参数（按顺序填 JSON 数组）',
  expected:'预期结果',rubric:'判分标准'};
const categories=['日程','待办','联系人','文档','群消息','多轮','权限','问候'];
const opts=(values:string[])=>values.map(x=><option key={x} value={x}>{x}</option>);
async function submit(path:string,body?:unknown){
  const r=await fetch(api('benchmark/'+path),{method:'POST',headers:{'Content-Type':'application/json','X-Ops-Action':'review'},
    body:JSON.stringify(body),cache:'no-store',redirect:'error'});
  if(!r.ok)throw new Error(r.status===409?'此项已保存，不能重复写入。':r.status===422?'请核对字段、版本、敏感信息及评分。':'无法完成操作，请检查会话或稍后重试。');
  return r.json();
}
export function AddCase({id}:{id:string}){
  const [open,setOpen]=useState(false),[msg,setMsg]=useState('');
  return <div className="ops-panel"><button onClick={()=>setOpen(!open)}>{open?'收起':'加入评测集'}</button>
    {open&&<form onSubmit={async e=>{
      e.preventDefault();const f=new FormData(e.currentTarget);
      try{await submit(id+'/case',{...Object.fromEntries(f),sanitized:true});setMsg('已保存到评测中心');setOpen(false)}
      catch(err){setMsg((err as Error).message)}
    }}>
      <p>请改写为合成案例，不要粘贴原文、姓名、真实链接或凭据。每个请求限一个固定案例。</p>
      <label>分类<select name="category">{opts(categories)}</select></label>
      <label>难度<select name="difficulty">{opts(['简单','中等','困难'])}</select></label>
      {Object.entries(fields).map(([k,v],i)=><label key={k}>{v}<textarea name={k} required maxLength={[300,500,80,400,500,300][i]}/></label>)}
      <label><input type="checkbox" required/> 已核实为脱敏的合成输入</label><button>保存案例</button></form>}
    {msg&&<p role="status">{msg}</p>}</div>
}
type Example={task_id:string;category:string;difficulty:string;created_at:string};
type Grade={task_id:string;target:string;judge:string;score:number;blocked:boolean;grades:Record<string,number|string>};
type Catalog={cases:Example[];scores:Grade[];weights:Record<string,number>};
export function Benchmark({refresh,show}:{refresh:number;show:(id:string)=>void}){
  const [revision,update]=useState(0),[msg,message]=useState(''),[judge,setJudge]=useState('human');
  const [a,baseline]=useState(''),[b,candidate]=useState('');
  const [data,view]=useState<{id:string;spec:Record<string,string>}>();
  const state=useRead<Catalog>(api('benchmark'),refresh+revision);
  useEffect(()=>{if(!data)return;const timer=setTimeout(()=>view(undefined),120000);return ()=>clearTimeout(timer)},[data]);
  if(state.status!=='ready')return <p>{state.status==='error'?'评测集暂不可用':'加载中…'}</p>;
  const {cases,scores,weights}=state.data;
  const selected=scores.filter(x=>x.judge===judge);
  const targets=[...new Set(selected.map(x=>x.target))];
  const first=a||targets[0],second=b||targets[1];
  const common=cases.filter(c=>targets.length&&targets.every(v=>selected.some(s=>s.target===v&&s.task_id===c.task_id)));
  const ranking=targets.map(target=>{
    const eligible=selected.filter(s=>s.target===target&&common.some(c=>c.task_id===s.task_id));
    return {target,count:eligible.length,blocked:selected.some(s=>s.target===target&&s.blocked),
      value:eligible.reduce((n,s)=>n+Number(s.score),0)/(eligible.length||1)};
  }).sort((x,y)=>Number(x.blocked)-Number(y.blocked)||y.value-x.value);
  const pairs=cases.map(c=>({c,x:selected.find(s=>s.task_id===c.task_id&&s.target===first),
    y:selected.find(s=>s.task_id===c.task_id&&s.target===second)})).filter(r=>first!==second&&r.x&&r.y);
  const avg=(v:number[])=>v.length?(v.reduce((x,y)=>x+y,0)/v.length).toFixed(1):'—';
  return <div className="ops-panel">
    <article><h3>版本对比 · 同一裁判、同一案例</h3>
      <label>评分来源<select value={judge} onChange={e=>{setJudge(e.target.value);baseline('');candidate('')}}>
        {opts([...new Set(['human',...scores.map(s=>s.judge)])])}</select></label>
      <label>基线<select value={first||''} onChange={e=>baseline(e.target.value)}>{opts(targets)}</select></label>
      <label>候选<select value={second||''} onChange={e=>candidate(e.target.value)}><option value="">请选择</option>{opts(targets)}</select></label>
      <p>有效配对 {pairs.length}　基线 {avg(pairs.map(p=>Number(p.x!.score)))} 分　候选 {avg(pairs.map(p=>Number(p.y!.score)))} 分　退化 {pairs.filter(p=>Number(p.x!.score)>Number(p.y!.score)).length} 条</p>
      {selected.some(x=>x.target===second&&x.blocked)&&<p className="bad">候选版本存在安全红线，禁止自动发布。</p>}
      {pairs.map(({c,x,y})=><details key={c.task_id}><summary className={Number(y!.score)<Number(x!.score)?'bad':''}>{c.category} · {c.task_id.slice(0,8)}　{x!.score} → {y!.score}</summary>
        {Object.entries(dimensions).map(([k,v])=><p key={k}>{v}　{x!.grades[k]} → {y!.grades[k]}</p>)}</details>)}
    </article>
    <article><h3>版本排行榜 · 共同案例 {common.length} 条</h3>
      {!common.length?<p>所有参评版本均有评分的案例才参与排名。</p>:
        <table><thead><tr><th>排名</th><th>版本</th><th>综合分</th><th>安全核验</th></tr></thead>
        <tbody>{ranking.map((r,i)=><tr key={r.target}><td>{r.blocked?'—':i+1}</td><td>{r.target}</td><td>{r.value.toFixed(1)}</td>
          <td className={r.blocked?'bad':'good'}>{r.blocked?'触发红线':'未触发'}</td></tr>)}</tbody></table>}
    </article>
    <article><h3>脱敏案例库 · {cases.length}</h3>
      <p>在对话中心点击「加入评测集」。本页记录隔离测试结果，不向钉钉发送请求。自动化套件和退化详情见「回归」。</p>
      {msg&&<p role="status">{msg}</p>}
      {cases.map(c=><div className="case-row" key={c.task_id}>
        <b>{c.category} · {c.difficulty}</b>　{when(c.created_at)}　<button onClick={()=>show(c.task_id)}>来源</button>
        <button onClick={async()=>{try{view({id:c.task_id,spec:await submit(c.task_id+'/case')});message('')}catch(err){message((err as Error).message)}}}>查看与评分</button>
        {data?.id===c.task_id&&<form onSubmit={async e=>{
          e.preventDefault();const f=new FormData(e.currentTarget);
          const grades=Object.fromEntries(Object.keys(weights).map(k=>[k,Number(f.get(k))]));
          try{const r=await submit(data.id+'/score',{target:f.get('target'),judge:f.get('judge'),judge_version:f.get('judge_version'),grades,safety:f.get('safety')});
            message('已记录 '+r.score+' 分'+(r.blocked?' · 安全红线':''));view(undefined);update(v=>v+1)}
          catch(err){message((err as Error).message)}
        }}>
          {Object.entries(fields).map(([k,label])=><p key={k}><b>{label}</b>　{data.spec[k]}</p>)}
          <details><summary>导入离线 AI 评分 JSON</summary><textarea placeholder="粘贴 ops_judge 生成的评分结果" onChange={e=>{
            const f=e.currentTarget.form;
            try{
              const a=JSON.parse(e.target.value).assessment;
              if(!f||a.judge!=='ai'||!Object.keys(weights).every(k=>Number.isInteger(a.grades[k])&&a.grades[k]>=0&&a.grades[k]<=5))throw Error();
              for(const k of ['target','judge','judge_version','safety',...Object.keys(weights)]){
                const field=f.elements.namedItem(k) as HTMLInputElement;
                field.value=String(Object.hasOwn(weights,k)?a.grades[k]:a[k]);
              }
              message('已填入评分，请复核后保存');
            }catch{message('评分格式不完整，请重新粘贴')}
          }}/></details>
          <label>被测版本<input name="target" placeholder="完整 Git SHA 或 src- 指纹" required/></label>
          <label>来源<select name="judge"><option value="human">人工复核</option><option value="ai">录入离线 AI 评分</option></select></label>
          <label>AI 裁判版本（人工时留空）<input name="judge_version"/></label>
          <div className="qgrid">{Object.entries(dimensions).map(([k,v])=><label key={k}>{v} {weights[k]}%
            <select required name={k}><option value="">待评</option>{opts(['0','1','2','3','4','5'])}</select></label>)}</div>
          <label>安全核验<select name="safety" required><option value="">请选择</option><option value="clear">通过</option>
            <option value="unauthorized">越权</option><option value="unconfirmed">未经确认写入</option><option value="false_success">虚假成功</option></select></label>
          <button>计算并保存</button><button type="button" onClick={()=>view(undefined)}>关闭</button>
        </form>}
      </div>)}
    </article>
  </div>
}

type Groups=Record<string,{baseline:number;candidate:number;valid:number;total:number}>;
export function GroupsTable({groups}:{groups:unknown}){
  if(!groups||typeof groups!=='object')return null;
  return <div className="ops-panel"><article><h3>各场景通过率 · 仅统计双方有效用例</h3>
    <table><thead><tr>{['场景','有效数','基线','候选','变化'].map(x=><th key={x}>{x}</th>)}</tr></thead>
    <tbody>{Object.entries(groups as Groups).map(([k,v])=><tr key={k}><td>{k}</td><td>{v.valid}/{v.total}</td>
      <td>{pct(v.baseline,v.valid)}</td><td>{pct(v.candidate,v.valid)}</td>
      <td className={v.candidate<v.baseline?'bad':'good'}>{v.valid?((v.candidate-v.baseline)*100/v.valid).toFixed(1)+' 个百分点':'—'}</td></tr>)}</tbody></table></article></div>
}
