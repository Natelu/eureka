import {AddCase} from './quality';
import { useEffect, useState, useRef } from 'react';
import Button from 'antd/es/button';
import Card from 'antd/es/card';
import Alert from 'antd/es/alert';
import Flex from 'antd/es/flex';
import Tag from 'antd/es/tag';
import {api, useRead} from './api';
import {classes,reason,receipt,type Failure} from './diagnosis';
import type {Page, UserRow} from './types';

const categories = ['意图理解','工具选择','参数提取','数据检索','模型幻觉','权限','上下文丢失','接口异常','回复投递','其他'];
const states = ['待处理','处理中','已解决'];
const quality = ['未评','正确','错误','不适用'];
const stars = ['未评','1','2','3','4','5'];
const date = (s:string)=>new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const options = (values:string[])=>values.map(v=><option key={v}>{v}</option>);
const userName = (r:{display_name?:string; user_key?:string})=>r.user_key ?
  (r.display_name || '用户')+' #'+r.user_key.slice(0,6) : '用户未知';

async function post<T>(path:string, body?:unknown, signal?:AbortSignal):Promise<T>{
  const res=await fetch(api(path),{method:'POST',cache:'no-store',credentials:'same-origin',
    redirect:'error',signal,headers:{'Content-Type':'application/json','X-Ops-Action':'review'},
    body: JSON.stringify(body)});
  if(!res.ok) throw new Error(res.status===503?'运维查询暂不可用，请稍后刷新。':
    res.status===409?'其他人已更新评价，请重新载入后核对。':
    res.status===422?'请检查分类、处理状态和备注，不能填写密钥或链接。':
    [401,403].includes(res.status)?'会话失效或无权访问，请重新登录。':'请求失败，请刷新核对后再操作。');
  return res.json();
}

type Rating={completion:string;accuracy:number|null;experience:number|null;tool:string;arguments:string;
  efficiency:string;favorite:boolean;category:string;state:string};
type RecordInfo={revision:number;rating?:Rating;note?:string;created_at?:string;operator_name?:string};
export function ReviewBox({id}:{id:string}){
  const [data,setData]=useState<RecordInfo>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [saved,setSaved]=useState(false);
  const path='requests/'+id+'/review';
  async function open(){
    setError('');setBusy(true);setSaved(false);
    try {setData(await post<RecordInfo>(path))}
    catch(e){setError((e as Error).message)} finally{setBusy(false)}
  }
  useEffect(()=>{
    if(!data)return;
    const timer=setTimeout(()=>setData(undefined),120000);
    return ()=>clearTimeout(timer);
  },[data]);
  async function save(e:React.FormEvent<HTMLFormElement>){
    e.preventDefault();
    const f=Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true);setError('');
    try {
      const result=await post<RecordInfo>(path,{...f,revision:data!.revision,favorite:!!f.favorite,
        accuracy:Number(f.accuracy)||null,experience:Number(f.experience)||null});
      if(result.revision!==data!.revision+1)throw new Error('版本不一致，请重新载入核对。');
      setSaved(true);setData(undefined);
    } catch(e){setError((e as Error).message)} finally{setBusy(false)}
  }
  const r=data?.rating;
  const field=(label:string,name:keyof Rating,values:string[],empty?:string)=>
    <label>{label}<select name={name} defaultValue={String(r?.[name]??(empty?'':values[0]))}>
      {empty&&<option value="">{empty}</option>}{options(values)}</select></label>;
  return <Card size="small" title="人工评价与问题跟进">
    {error&&<Alert type="error" title={error}/>}
    {saved&&<Alert type="success" title="已保存团队评价"/>}
    {!data?<Button loading={busy} onClick={open}>查看或编辑评价</Button>:
    <form key={data.revision} onSubmit={save} autoComplete="off" className="grading">
      <p>{data.created_at?'第 '+data.revision+' 版 · '+date(data.created_at)+' · 审阅人 '+data.operator_name?.slice(-6):'尚未评价'} · 团队共享，打开两分钟后自动收起，请及时保存。</p>
      <div className="ops-fields">
        {field('任务完成','completion',['未评','成功','部分成功','失败'])}
        {field('回答准确性 / 5','accuracy',stars)}
        {field('使用体验 / 5','experience',stars)}
        {field('工具选择','tool',quality)}
        {field('参数提取','arguments',quality)}
        {field('执行效率','efficiency',['未评','合理','冗余'])}
        {field('问题分类','category',categories,'无问题')}
        {field('处理状态','state',states,'不跟进')}
      </div>
      <textarea aria-label="评价备注" name="note" rows={3} defaultValue={data.note} maxLength={600}
        placeholder="记录预期行为、出错步骤或修复结论。请勿填写敏感信息。"/>
      <Flex align="center" gap="small" wrap>
        <label><input type="checkbox" name="favorite" defaultChecked={r?.favorite}/> 收藏案例</label>
        <Button type="primary" htmlType="submit" loading={busy}>保存评价</Button>
        <Button disabled={busy} onClick={()=>{setData(undefined);setError('')}}>关闭</Button>
      </Flex>
    </form>}
  </Card>;
}

const origins:Record<string,string>={message:'用户消息',reschedule:'改时回调',choice:'选项回调',reset:'重置回调',continuation:'写入后续'};
const replyKinds:Record<string,string>={ai_card:'AI 卡片',confirmation:'确认卡',confirmation_update:'确认卡更新',form_card:'表单卡',form_update:'表单更新',text:'文本'};
type Row={task_id:string;created_at:string;status:string;conversation_kind:string;card_accepted:boolean;
  origin:string;historical:boolean;write_child:boolean;reply_type?:string;failure?:Failure;classification?:string;
  user_key?:string;display_name?:string;session_key?:string;question:boolean;reply:boolean;limited:boolean;
  build?:string;delivery?:string;steps:number;tokens?:number;elapsed?:number;rating?:Rating;
  question_text?:string;reply_text?:string};
type Results={items:Row[];counts:Record<string,number>;more:boolean};
type ThreadPage = {items:Row[];start:number;total:number};
const batchSize=25;

// Locate the selected request before asking for any audited previews. Never carry
// issue, version, keyword or user list filters into the conversation.
async function threadPage(anchor:Row,offset:number|null,signal:AbortSignal):Promise<ThreadPage>{
  const fetchPage=(start:number,preview=false)=>post<Results>('conversations',{
    session:anchor.session_key,hours:720,offset:start,preview
  },signal);
  let start=offset??0;
  if(offset==null){
    let low=0,high=2000,index=-1,total=0;
    while(low<=high){
      const page=low===0?0:Math.floor((low+high)/2);
      const data=await fetchPage(page*batchSize);
      if(!data.items.length)break;
      total=data.counts.total;
      high=Math.min(high,Math.ceil(total/batchSize)-1);
      const pos=data.items.findIndex(r=>r.task_id===anchor.task_id);
      if(pos!==-1){index=page*batchSize+pos;break}
      const last=data.items[data.items.length-1];
      // The endpoint orders by created_at ascending and task_id ascending for ties.
      const time=anchor.created_at.localeCompare(last.created_at);
      if(time>0||(time===0&&anchor.task_id>last.task_id))low=page+1;
      else high=page-1;
    }
    if(index<0)throw new Error('近 30 天未找到这条记录，可能已超出保留范围。');
    start=Math.max(0,Math.min(index-12,total-batchSize));
  }
  const data=await fetchPage(start,true);
  if(!data.items.length||(offset==null&&!data.items.some(r=>r.task_id===anchor.task_id)))
    throw new Error('会话记录已变化，请重新加载。');
  return {items:data.items,start,total:data.counts.total};
}

function Thread({anchor,close,show}:{anchor:Row;close:()=>void;show:(id:string)=>void}){
  const pane=useRef<HTMLDialogElement>(null);
  const stream=useRef<HTMLDivElement>(null);
  const [page,setPage]=useState<ThreadPage>();
  const [error,setError]=useState('');
  const [query,setQuery]=useState<{offset:number|null}>({offset:null});
  const [expired,setExpired]=useState(false);
  useEffect(()=>{
    const dialog=pane.current!;
    const overflow=document.body.style.overflow;
    dialog.showModal();
    document.body.style.overflow='hidden';
    return ()=>{dialog.close();document.body.style.overflow=overflow};
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    let timer:number|undefined;
    setPage(undefined);setError('');setExpired(false);
    threadPage(anchor,query.offset,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      setPage(result);
      timer=window.setTimeout(()=>{setPage(undefined);setExpired(true)},120000);
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message)});
    return ()=>{controller.abort();window.clearTimeout(timer)};
  },[anchor,query]);
  useEffect(()=>{
    const list=stream.current;
    if(!list||!page)return;
    const current=list.querySelector<HTMLElement>('[aria-current="true"]');
    list.scrollTop=current&&query.offset==null?Math.max(0,current.offsetTop-68):0;
  },[page,query]);
  const reset=()=>setQuery({offset:null});
  const end=page?page.start+page.items.length:0;
  return <dialog className="thread-pane" ref={pane} aria-labelledby="thread-title"
    onCancel={e=>{e.preventDefault();close()}} onClick={e=>{if(e.target===pane.current)close()}}>
    <section>
      <header>
        <Button onClick={close} style={{float:'right'}}>关闭</Button>
        <h2 id="thread-title">多轮会话</h2>
        <strong>{userName(anchor)}</strong> · {anchor.conversation_kind==='group'?'群聊':'单聊'} · 近 30 天
        <p>按时间显示同一用户在此聊天中的记录，可能包含不同任务。问答预览会被审计，2 分钟后隐藏。</p>
      </header>
      <div className="thread-stream" ref={stream}>
        {expired?<Alert type="info" title="问答预览已隐藏" action={<Button onClick={reset}>重新查看</Button>}/>:
          error?<Alert type="error" title={error} action={<Button onClick={reset}>重试</Button>}/>:
          !page?<p role="status">正在定位当前消息…</p>:<>
          {page.total===1&&<Alert type="info" title="近 30 天只记录了这一条，暂无其他轮次。"/>}
          {page.items.map((r,i)=>{
            const current=r.task_id===anchor.task_id;
            return <article key={r.task_id} aria-current={current}>
              <div className="thread-meta">{current&&<b>当前记录</b>}第 {page.start+i+1} 条 · {date(r.created_at)} · {origins[r.origin]||'未知来源'}</div>
              <div className="thread-bubble ask"><b>用户</b>{r.question_text||(
                r.origin!=='message'?'回调或自动续办，无独立提问':r.question?'提问已过期或不可用':'未采集提问')}</div>
              <div className="thread-bubble"><b>Eureka · {replyKinds[r.reply_type||'']||'回复'}</b>
                {r.reply_text||(r.reply?'回复已过期或不可用':r.delivery?'有投递记录，未留存正文':'未记录回复')}</div>
              {r.failure&&<p className="thread-issue">{reason(r.failure)} · {receipt(r.failure)}</p>}
              <Flex align="center" justify="space-between" wrap>
                <small>{r.build?'工具 '+r.steps+' 步':'工具记录未知'}{r.limited?' · 有过滤或截断':''}</small>
                <Button type="link" onClick={()=>show(r.task_id)}>查看完整链路与评价 →</Button>
              </Flex>
            </article>
          })}
        </>}
      </div>
      {page&&<footer>
        <small>第 {page.start+1}–{end} 条，共 {page.total} 条 · 每段最多预览 160 字</small>
        <Flex wrap gap="small">
          <Button disabled={!page.start} onClick={()=>setQuery({offset:Math.max(0,page.start-batchSize)})}>更早</Button>
          <Button onClick={reset}>定位当前记录</Button>
          <Button disabled={end>=page.total||end>50000} onClick={()=>setQuery({offset:end})}>更晚</Button>
        </Flex>
      </footer>}
    </section>
  </dialog>;
}

export type Filters=Record<string,string>;
export function Conversations({issues,hours,refresh,show,filters,change}:{
  issues:boolean;hours:number;refresh:number;show:(id:string)=>void;filters:Filters;change:(f:Filters)=>void
}){
  const users=useRead<Page<UserRow>>(api('users',new URLSearchParams({limit:'100',hours:String(hours)})),refresh);
  const [thread,setThread]=useState<Row>();
  const [page,setPage]=useState(0);
  const [preview,setPreview]=useState(false);
  const [keyword,setKeyword]=useState('');
  const [result,setResult]=useState<Results>();
  const [error,setError]=useState('');
  const [retry,setRetry]=useState(0);
  const reset=(f:Filters)=>{setPage(0);setPreview(false);setKeyword('');change(f)};
  useEffect(()=>{
    const controller=new AbortController();
    setResult(undefined);setError('');
    const query={...filters,mode:issues?'issues':filters.mode,hours,offset:page*25,keyword,preview};
    post<Results>('conversations',query,controller.signal).then(data=>{
      if(!controller.signal.aborted)setResult(data);
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message)});
    return ()=>controller.abort();
  },[hours,refresh,filters,page,preview,keyword,retry,issues]);
  useEffect(()=>{
    if(!preview&&!keyword)return;
    const timer=setTimeout(()=>{setResult(undefined);setPreview(false);setKeyword('')},120000);
    return ()=>clearTimeout(timer);
  },[preview,keyword]);
  const c=result?.counts;
  const people=users.status==='ready'?users.data.items:[];
  return <div className="conversations">
    {thread&&<Thread anchor={thread} close={()=>setThread(undefined)} show={show}/>}
    <Card size="small">
      <form key={JSON.stringify(filters)+String(preview)+keyword} autoComplete="off" onSubmit={e=>{
        e.preventDefault();
        const fields=Object.fromEntries(new FormData(e.currentTarget)) as Filters;
        const term=fields.keyword.trim();delete fields.keyword;
        setPage(0);change(fields);setKeyword(term);setPreview(!!term);
      }}>
        <div className="ops-fields">
          <label>用户<select name="user" defaultValue={filters.user||''} key={people.length}>
            <option value="">全部用户</option>
            {filters.user&&!people.some(p=>p.user_key===filters.user)&&<option value={filters.user}>#{filters.user.slice(0,6)}</option>}
            {people.map(p=><option key={p.user_key} value={p.user_key}>{userName(p)}</option>)}
          </select></label>
          <label>处理分类<select name="classification" defaultValue={filters.classification}>
            <option value="">全部分类</option>{Object.entries(classes).map(([v,t])=><option value={v} key={v}>{t}</option>)}</select></label>
          <label>任务状态<select name="status" defaultValue={filters.status}><option value="">全部状态</option>
            <option value="SUCCEEDED">成功</option><option value="FAILED">失败</option></select></label>
          {!issues&&<label>范围<select name="mode" defaultValue={filters.mode}><option value="">全部对话</option>
            <option value="failed">异常对话</option><option value="favorite">已收藏</option>
            <option value="pending">待评价</option><option value="missing">问答不全</option></select></label>}
          <label>记录来源<select name="origin" defaultValue={filters.origin}>
            <option value="">全部来源</option><option value="captured">采集期用户消息</option>
            <option value="message">全部用户消息</option><option value="followup">回调及自动续办</option>
            <option value="history">早于首条采集</option></select></label>
          <label>执行版本<input name="build" maxLength={100} defaultValue={filters.build} placeholder="版本片段"/></label>
          <label>工具<input name="tool" maxLength={100} defaultValue={filters.tool} placeholder="工具名片段"/></label>
          <label>问题分类<select name="category" defaultValue={filters.category}><option value="">全部分类</option>{options(categories)}</select></label>
          <label>处理状态<select name="state" defaultValue={filters.state}><option value="">全部进度</option>{options(states)}</select></label>
          <label>问答关键词<input name="keyword" maxLength={80} defaultValue={keyword} placeholder="搜索本批留存正文"/></label>
        </div>
        <Flex gap="small" wrap align="center">
          <Button type="primary" htmlType="submit">筛选</Button>
          <Button htmlType="reset" onClick={()=>reset({})}>清空</Button>
          <Button onClick={()=>{setResult(undefined);setKeyword('');setPreview(!preview)}}>{preview?'隐藏问答':'预览本页问答'}</Button>
        </Flex>
      </form>
      <small>正文预览和搜索按每批 25 条审计，两分钟后隐藏。仅搜索已留存的提问和最后提交的回复。</small>
    </Card>
    {error?<Alert type="error" title={error} action={<Button onClick={()=>setRetry(n=>n+1)}>重试</Button>}/>:
    !result||!c?<Card loading/>:<>
      <div className="coverage">{Object.entries({total:'全部任务',history_count:'早于采集',followups:'采集期续办',messages:'采集期消息',message_pairs:'消息有问有答',limited_count:'过滤或截断'}).map(([k,v])=>
        <div key={k}>{v}<strong>{c[k]}</strong></div>)}</div>
      <small>提问 {c.questions} · 回复 {c.replies} · 使用工具 {c.with_tools}。统计按关键词搜索前的任务计算。早于采集按首条请求事件估算。回复含确认卡和表单，不代表操作完成。耗时截至投递接受或最后提交。</small>
      {!result.items.length&&<Card>{keyword?'本批无匹配，请继续查找下一批。':'暂无符合条件的请求'}</Card>}
      {result.items.map(r=><Card key={r.task_id} size="small" className="chat-row">
        <Flex align="center" gap="small" wrap>
          <strong>{userName(r)}</strong><small>{date(r.created_at)} · {r.conversation_kind==='group'?'群聊':'单聊'}</small>
          {r.historical&&<Tag>历史记录 · 原文可能缺失</Tag>}
          <Tag>{origins[r.origin]||'未知来源'}</Tag>
          {['greeting','capability'].includes(r.classification||'')&&<Tag color="green">{classes[r.classification!]}</Tag>}
          {r.reply_type&&<Tag>{replyKinds[r.reply_type]||'回复'}</Tag>}
          {r.write_child&&<Tag>关联写入投递</Tag>}
          <Tag color={r.status==='FAILED'?'red':r.status==='SUCCEEDED'?'green':'blue'}>{r.status==='FAILED'?'任务失败':r.status==='SUCCEEDED'?'任务成功':r.status}</Tag>
          <Tag>{r.card_accepted?'结果卡已接受':r.delivery||'投递未知'}</Tag>
          {r.limited&&<Tag color="gold">有过滤或截断</Tag>}
          {r.rating?.favorite&&<Tag color="gold">★ 收藏</Tag>}
          <Tag>{r.rating?.completion||'未评'}</Tag>
          {r.rating?.state&&<Tag color="purple">{r.rating.category} · {r.rating.state}</Tag>}
        </Flex>
        {r.failure&&<p><strong>{reason(r.failure)}</strong> · {r.failure.reason} · {receipt(r.failure)}</p>}
        {preview?<div className="qa"><div><b>问</b>{r.question_text||'无可用提问'}</div><div><b>答</b>{r.reply_text||'无可用回复'}</div></div>:
          <div className="qa">{r.historical?'早于首条采集记录 · ':''}{r.question?'有提问':r.origin==='message'?'缺提问':'无独立提问'} · {r.reply?'有回复':r.delivery?'有投递记录，缺正文':'未记录回复'}</div>}
        <Flex gap="small" align="center" wrap>
          <small>{r.build?.startsWith('src-')?'执行版本 '+r.build:r.build?'旧上报值 '+r.build+'（未核实）':'执行版本未知'} · 工具 {r.build?r.steps:'—'} · {r.tokens??'—'} Token · {r.elapsed!=null&&r.elapsed>=0?r.elapsed+' ms':'—'}</small>
          {r.session_key&&<Button size="small" title="打开近 30 天会话，审计预览前后问答" onClick={()=>setThread(r)}>查看多轮会话</Button>}
          <AddCase id={r.task_id}/>
          <Button type="link" onClick={()=>show(r.task_id)}>查看链路与评价 →</Button>
        </Flex>
      </Card>)}
      <Flex gap="small" align="center" justify="end">
        <Button disabled={!page} onClick={()=>setPage(page-1)}>上一批</Button>第 {page+1} 批
        <Button disabled={!result.more||page>=2000} onClick={()=>setPage(page+1)}>下一批</Button>
      </Flex>
    </>}
  </div>;
}
