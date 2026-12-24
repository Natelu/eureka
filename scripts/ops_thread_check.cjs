// Run after the frontend build with playwright-core and Chrome available.
// Browser requests are fulfilled locally with synthetic records only.
const {chromium}=require('playwright-core');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 try{
 const page=await browser.newPage({viewport:{width:1280,height:800}});
 page.setDefaultTimeout(5500);
 const errors=[],calls=[];
 page.on('pageerror',e=>errors.push(e.stack));
 const root='https://test.invalid/alpha/admin/';
 const identity={user_key:'abcdef'+'1'.repeat(26),display_name:'SyntheticName'};
 const row=i=>({...identity,task_id:'11111111-1111-4111-8111-'+String(i).padStart(12,'0'),
    session_key:'a'.repeat(32),status:'SUCCEEDED',conversation_kind:'private',origin:'message',
    question:true,reply:true,steps:2,build:'src-1234567890abcdef',created_at:new Date(Date.UTC(2026,11,23,1,i)).toISOString()});
 let rows=Array.from({length:80},(_,i)=>row(i)),selected=43,deny=false;
 await page.clock.install();
 await page.route('**/*',async r=>{
   const url=r.request().url();if(!url.startsWith(root))return r.abort();
   const p=url.slice(root.length);
   if(!p.startsWith('api/')){
     const f=path.join('web/admin/dist',p.startsWith('assets/')?p:'index.html');
     return fs.existsSync(f)?r.fulfill({path:f}):r.abort();
   }
   if(p==='api/requests/'+row(selected).task_id)return r.fulfill({json:{...row(selected),events:[],spans:[],review:false}});
   if(p.startsWith('api/users'))return r.fulfill({json:{items:[{...identity,requests:1,failed_requests:0}],limit:30,offset:0}});
   if(p!=='api/conversations')return r.fulfill({json:{items:[]}});
   const q=r.request().postDataJSON();
   calls.push(q);
   if(!q.session)return r.fulfill({json:{counts:{total:1},items:[row(selected)]}});
   if(deny)return r.fulfill({status:403,json:{}});
   const items=rows.slice(q.offset,q.offset+25).map((x,i)=>q.preview?{...x,
     question_text:'问题 '+(q.offset+i),reply_text:'回答 '+(q.offset+i)}:x);
   return r.fulfill({json:{items,counts:{total:rows.length},more:q.offset+25<rows.length}});
 });
 const button=name=>page.getByRole('button',{name:new RegExp('^'+Array.from(name).join('\\s*')+'$')});
 const open=()=>button('查看多轮会话').click();
 const current=page.locator('dialog article[aria-current=true]');
 await page.goto(root+'?view=users');
 await page.locator('button[title="'+identity.user_key+'"]').waitFor();
 assert.match(await page.locator('body').innerText(),/用户\s*#abcdef/);
 assert(!(await page.content()).includes(identity.display_name));
 await page.goto(root+'?view=issues');
 await open();
 await current.waitFor();
 assert.match(await page.locator('dialog').innerText(),/用户 #abcdef/);
 assert(!(await page.content()).includes(identity.display_name));
 assert.match(await current.innerText(),/问题 43/);
 assert.match(await current.innerText(),/回答 43/);
 assert(await current.evaluate(e=>e.getBoundingClientRect().top>0&&e.getBoundingClientRect().top<500));
 assert.equal(calls[0].mode,'issues');
 assert.equal(calls.filter(q=>q.preview).length,1);
 assert(calls.filter(q=>q.session).every(q=>!q.mode&&q.hours===720));
 await button('更晚').click();
 await page.getByText('问题 56',{exact:false}).first().waitFor();
 await button('定位当前记录').click();
 await current.waitFor();
 await page.keyboard.press('Escape');
 await page.locator('dialog').waitFor({state:'detached'});
 assert.equal(calls.filter(q=>!q.session).length,1);
 await page.setViewportSize({width:390,height:769});
 rows=[row(43)];
 await open();
 await page.getByText(/只记录了这一条/).waitFor();
 assert(await page.locator('dialog').evaluate(e=>e.scrollWidth<=e.clientWidth));
 await page.clock.fastForward(121000);
 await page.getByText('问答预览已隐藏').waitFor();
 assert.equal(await page.locator('dialog article').count(),0);
 await button('关闭').click();
 deny=true;
 await open();
 await page.getByText(/会话失效或无权访问/).waitFor();
 assert.equal(await page.locator('dialog article').count(),0);
 deny=false;
 await button('重试').click();
 await current.waitFor();
 await page.locator('dialog article button').first().click();
 await page.locator('dialog').waitFor({state:'detached'});
 assert(page.url().includes('trace='+row(43).task_id));
 await page.getByText(/执行时间线/).waitFor();
 assert.deepEqual(errors,[]);
 console.log('PASS thread navigation, context, paging, audit scope, close, timeout, mobile, denied, retry, details');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});