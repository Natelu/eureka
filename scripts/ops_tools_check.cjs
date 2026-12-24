// Synthetic data only. Run after building web/admin.
const {chromium}=require('playwright-core');
const path=require('node:path'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
 const p=await browser.newPage({viewport:{width:1280,height:820}});
 p.setDefaultTimeout(5000);
 const root='https://test.invalid/ops/admin/';
 const errors=[];
 p.on('pageerror',e=>errors.push(e.message));
 const id='11111111-1111-4111-8111-111111111111';
 const user='workplace.people.search',prop='workplace.calendar.propose_update';
 const row=(layer,name,calls,successes)=>({layer,name,calls,active_users:1,successes,failures:0,
   unmatched:0,partial:0,pending:0,returned:calls-successes,unknown:0,avg_ms:1234,p95_ms:1234,build:null});
 const one=row('agent',user,1,1);
 const items=[one,row('agent',prop,2,0),row('provider','query_busy_status',1,1),row('business','calendar.update',1,1)];
 const data={agent:[user,prop,'agent.tool_search'],business:['calendar.update'],
   items:[...items,...items.map(x=>({...x,build:'v2'})),{...one,build:'v1',successes:0,failures:1}]};
 await p.route('**/*',async r=>{
   if(!r.request().url().startsWith(root))return r.abort();
   const url=r.request().url().slice(root.length);
   if(!url.startsWith('api/'))return r.fulfill({path:path.join('web/admin/dist',url.startsWith('assets/')?url:'index.html')});
   if(url.startsWith('api/tools?'))return r.fulfill({json:data});
   if(url.startsWith('api/tools/calls?'))return r.fulfill({json:{items:[{id,request_id:id,at_time:new Date().toISOString(),
     ms:1234,state:'success',outcome:'resolved',build:'v2'}],more:false}});
   if(url==='api/requests/'+id)return r.fulfill({json:{task_id:id,created_at:new Date().toISOString(),status:'SUCCEEDED',events:[],spans:[],review:false}});
   return r.fulfill({json:{items:[]}});
 });
 await p.goto(root+'?view=tools');
 const btn=s=>p.getByRole('button',{name:s});
 await btn(/人员搜索/).waitFor();
 assert.match(await p.locator('.tc').innerText(),/100.0%/);
 assert.match(await p.locator('.tc').innerText(),/已返回 2/);
 assert(await btn(/工具检索/).isDisabled());
 await p.getByLabel('调用情况').selectOption('idle');
 assert.equal(await p.locator('.tc tbody').count(),1);
 await p.getByLabel('调用情况').selectOption('all');
 await p.getByLabel('当前版本').selectOption('v2');
 await p.getByLabel('对比版本').selectOption('v1');
 assert.match(await p.locator('.tc').innerText(),/1 \/ 0.0%/);
 await btn(/人员搜索/).click();
 await btn(/查看关联请求/).click();
 await p.getByText('请求详情',{exact:true}).waitFor();
 await btn(/返回工具中心/).click();
 await p.getByText(/成功 · resolved/).waitFor();
 await btn(/底层接口/).click();
 await btn(/查询忙闲状态/).waitFor();
 await btn(/业务执行/).click();
 await btn(/修改日程/).waitFor();
 assert(!(await p.locator('.tc thead').innerText()).includes('成功率'));
 await p.setViewportSize({width:390,height:820});
 await btn(/Agent 工具/).click();
 await p.getByLabel('查找工具').fill('人员');
 assert.equal(await p.locator('.tc tbody').count(),1);
 assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 assert.deepEqual(errors,[]);
 console.log('PASS layers, status, empty tools, comparison, drilldown, return, mobile');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
