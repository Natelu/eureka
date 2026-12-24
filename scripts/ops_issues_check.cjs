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
 const item={fingerprint:'abc',reason:'timeout',stage:'工具',component:'docs.search',occurrences:2,people:1,builds:1,recent:1,level:2,revision:0,state:'待处理',last_at:new Date().toISOString(),first_at:new Date().toISOString()};
 let created=false,saved=false;
 await p.route('**/*',async r=>{
   if(!r.request().url().startsWith(root))return r.abort();
   const url=r.request().url().slice(root.length);
   if(!url.startsWith('api/'))return r.fulfill({path:path.join('web/admin/dist',url.startsWith('assets/')?url:'index.html')});
   if(url.startsWith('api/issues?'))return r.fulfill({json:{items:[item],total:1,health:{heartbeat:item.last_at,delay:30}}});
   if(url.startsWith('api/issues/')&&r.request().method()==='POST'){
     assert.equal(r.request().headers()['x-ops-action'],'review');
     if(url.endsWith('new'))created=r.request().postDataJSON().note==='手动问题';
     else saved=r.request().postDataJSON().state==='处理中';
     return r.fulfill({json:{revision:1}});
   }
   if(url.startsWith('api/issues/abc?'))return r.fulfill({json:{history:[],samples:[{task_id:id,build:'v1',step:3,occurred:item.last_at,evidence:'timeout'}]}});
   if(url==='api/requests/'+id)return r.fulfill({json:{task_id:id,created_at:item.last_at,status:'FAILED',events:[],spans:[],review:false}});
   return r.fulfill({json:{items:[],counts:{}}});
 });
 await p.goto(root+'?view=issues');
 const btn=name=>p.getByRole('button',{name});
 await btn(/详情与处理/).waitFor();
 await btn('手动新建').click();
 await p.locator('textarea[name=note]').fill('手动问题');
 await btn('创建问题').click();
 await btn('手动新建').waitFor();
 assert(created);
 await btn(/详情与处理/).click();
 await p.getByText(/第 3 步/).waitFor();
 await p.locator('.issue-edit select[name=state]').selectOption('处理中');
 await btn('保存进度').click();
 await btn(/详情与处理/).waitFor();
 assert(saved);
 await p.setViewportSize({width:390,height:850});
 await btn(/详情与处理/).click();
 await btn('查看请求').waitFor();
 assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
 await btn('查看请求').click();
 await p.getByText('请求详情',{exact:true}).waitFor();
 assert(p.url().includes(id));
 assert.deepEqual(errors,[]);
 console.log('Issue workflow OK');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
