import {useState} from 'react';
import Button from 'antd/es/button';
import Card from 'antd/es/card';
import Flex from 'antd/es/flex';
import Tag from 'antd/es/tag';
import Alert from 'antd/es/alert';
import {api,useRead} from './api';
import {Conversations,post,type Filters} from './conversations';
import {AddCase} from './quality';
import {reason} from './diagnosis';
import './issues.css';

type Item={fingerprint:string;stage:string;component:string;reason:string;occurrences:number;people:number;
  builds:number;recent:number;first_at:string;last_at:string;level:number;priority:number|null;revision:number;state:string};
type Board={health:null|{heartbeat:string;stale:boolean;delay:number};items:Item[];total:number};
type Details={samples:{task_id:string;build?:string;step?:number;evidence:string;occurred:string}[];
  history:{revision:number;state:string;note:string;created_at:string}[]};
const states=['待处理','处理中','已解决','已忽略','误报'];
const options=(values:string[])=>values.map(v=><option key={v}>{v}</option>);
const date=(v:string)=>new Date(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const label=(r:Item)=>r.stage==='人工'?r.reason:reason({task_id:'',reason:r.reason,is_help:null,delivery_status:null});

function Edit({item,done}:{item?:Item;done:()=>void}){
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  return <form className="issue-edit" onSubmit={async e=>{
    e.preventDefault();
    const f=new FormData(e.currentTarget);
    setBusy(true);setError('');
    try{
      await post('issues/'+(item?.fingerprint||'new'),{revision:item?.revision||0,state:f.get('state'),
        priority:Number(f.get('priority'))||null,note:f.get('note')});
      done();
    }catch(err){setError((err as Error).message)}finally{setBusy(false)}
  }}>
    <label>处理状态<select name="state" defaultValue={item?.state==='复发'?'待处理':item?.state}>{options(states)}</select></label>
    <label>优先级<select name="priority" defaultValue={item?.priority||''}>
      <option value="">按规则</option>{[1,2,3].map(n=><option key={n} value={n}>P{n}</option>)}</select></label>
    <label className="issue-note">{item?'跟进备注':'问题描述'}<textarea name="note" required={!item} maxLength={600}
      placeholder="请脱敏填写，不含聊天原文、姓名、链接或凭据"/></label>
    <Button type="primary" htmlType="submit" loading={busy}>{item?'保存进度':'创建问题'}</Button>
    {error&&<Alert type="error" title={error}/>}
  </form>
}

function Evidence({item,hours,build,refresh,show,done}:{item:Item;hours:number;build:string;refresh:number;
  show:(id:string)=>void;done:()=>void}){
  const d=useRead<Details>(api('issues/'+item.fingerprint,new URLSearchParams({hours:String(hours),build})),refresh);
  if(d.status!=='ready')return <p>{d.status==='error'?'无法载入，请刷新':'载入中…'}</p>;
  return <div className="issue-evidence">
    {item.occurrences>0&&<p>本期首次 {date(item.first_at)} · 涉及 {item.builds} 个已知版本 · 最近 20 个样本</p>}
    {d.data.samples.map(s=><div className="issue-sample" key={s.task_id}>
      <span>{date(s.occurred)} · {s.build||'版本未知'} {s.step!=null?' · 第 '+s.step+' 步':''}</span>
      <strong>{s.evidence}</strong>
      <Button onClick={()=>show(s.task_id)}>查看请求</Button><AddCase id={s.task_id}/>
    </div>)}
    {d.data.history.map(h=><p key={h.revision}>{date(h.created_at)} <Tag>{h.state}</Tag>{h.note}</p>)}
    <Edit item={item} done={done}/>
  </div>
}

type Props={hours:number;refresh:number;show:(id:string)=>void;filters:Filters;change:(f:Filters)=>void};
export function Issues(props:Props){
  const {hours,refresh,show}=props;
  const [legacy,setLegacy]=useState(false),[open,setOpen]=useState(''),[rev,setRev]=useState(0);
  const [page,setPage]=useState(0),[query,setQuery]=useState<Filters>({});
  const params=new URLSearchParams({...query,hours:String(hours),offset:String(page*25)});
  const board=useRead<Board>(legacy?null:api('issues',params),refresh+rev);
  const data=board.status==='ready'?board.data:null;
  function done(){
    if(open==='new')setQuery({});
    setOpen('');setPage(0);setRev(v=>v+1);
  }
  return <>
    <Flex wrap gap="small" style={{marginBottom:16}}>
      <Button type={!legacy?'primary':'default'} onClick={()=>setLegacy(false)}>问题看板</Button>
      <Button type={legacy?'primary':'default'} onClick={()=>setLegacy(true)}>对话人工标记</Button>
      <Button onClick={()=>{setLegacy(false);setOpen(open==='new'?'':'new')}}>{open==='new'&&!legacy?'取消新建':'手动新建'}</Button>
    </Flex>
    {legacy?<Conversations {...props} issues/>:<Card className="issue-board">
      {open==='new'&&<Edit done={done}/>}
      <form key={JSON.stringify(query)+rev} onSubmit={e=>{
        e.preventDefault();setQuery(Object.fromEntries(new FormData(e.currentTarget)) as Filters);setPage(0);setOpen('');
      }}>
        <select name="source" defaultValue={query.source} aria-label="来源"><option value="">全部来源</option>
          <option value="auto">自动发现</option><option value="manual">手动创建</option></select>
        <select name="state" defaultValue={query.state} aria-label="状态"><option value="">全部状态</option>{options([...states,'复发'])}</select>
        <input name="search" defaultValue={query.search} placeholder="阶段、工具名或错误码" maxLength={100}/>
        <input name="build" defaultValue={query.build} placeholder="版本号" maxLength={100}/>
        <Button htmlType="submit">筛选</Button><Button onClick={()=>{setQuery({});setPage(0);setOpen('');setRev(v=>v+1)}}>重置</Button>
      </form>
      {board.status==='error'?<Alert type="warning" title="问题看板暂不可用，仍可通过「对话人工标记」管理原有问题。"/>:
      !data?<p>加载中…</p>:<>
        <p className="issue-status"><b>{data.total} 个问题</b>　
          {data.health&&!data.health.stale?'最近检查 '+date(data.health.heartbeat)+' · 下轮间隔 '+data.health.delay+' 秒':'自动检查尚未启动或已延迟'}</p>
        <p>自动问题按阶段、组件和原因归并，同一请求每类只计一次。调用异常可能已恢复，人数仅统计可识别用户。人工问题按更新时间展示。</p>
        {!data.items.length&&<p>当前范围内暂无匹配问题。</p>}
        {data.items.map(r=><section key={r.fingerprint}>
          <button className="issue-row" aria-expanded={open===r.fingerprint} onClick={()=>setOpen(open===r.fingerprint?'':r.fingerprint)}>
            <span><Tag color={['','red','orange','blue'][r.level]}>P{r.level}</Tag>{r.stage}</span>
            <span><strong>{label(r)}</strong><small>{r.component} {r.stage!=='人工'&&label(r)!==r.reason?r.reason:''}</small></span>
            <span>{r.occurrences?r.occurrences+' 次 · '+r.people+' 人':'手动创建'}
              {r.occurrences>0&&<small>前半期 {r.occurrences-r.recent} → 后半期 {r.recent}</small>}</span>
            <span>{r.state}<small>{date(r.last_at)}</small></span>
            <span>{open===r.fingerprint?'收起':'详情与处理'}</span>
          </button>
          {open===r.fingerprint&&<Evidence item={r} hours={hours} build={query.build||''} refresh={refresh+rev} done={done} show={show}/>}
        </section>)}
        <Flex justify="end" align="center" gap="small">
          <Button disabled={!page} onClick={()=>setPage(page-1)}>上一页</Button>第 {page+1} 页
          <Button disabled={(page+1)*25>=data.total} onClick={()=>setPage(page+1)}>下一页</Button>
        </Flex>
      </>}
    </Card>}
  </>
}
