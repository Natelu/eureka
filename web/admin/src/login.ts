import * as dd from 'dingtalk-jsapi';
const real=location.pathname==='/ops/admin/';
const alpha=real && new URLSearchParams(location.search).get('org')==='alpha';
const org=alpha?'?org=alpha':'';
if(real){
  document.querySelector('small')!.textContent='EUREKA　/　'+(alpha?'Alpha 企业登录':'本企业登录');
  const link=document.querySelector<HTMLAnchorElement>('#switch')!;
  link.hidden=false;
  if(alpha){
    link.href='./';
    link.textContent='使用本企业身份登录';
    document.querySelector<HTMLAnchorElement>('a[href="./login"]')!.href='./login'+org;
  }
}
const status = document.querySelector('p')!;
const button = document.querySelector('button')!;
async function codeFromClient(config:{clientId:string;corpId:string}) {
  const reasons:string[]=[];
  for(const invoke of [
    ()=>dd.requestAuthCode({...config}),
    ()=>dd.runtime.permission.requestAuthCode({corpId:config.corpId})
  ]) {
    try {
      const result=await Promise.race([invoke(),new Promise<never>((_,reject)=>
        setTimeout(()=>reject({errorCode:'timeout'}),7000))]);
      if(result?.code) return result.code;
      reasons.push('empty');
    } catch(err) {
      const e=err as {errorCode?:unknown;code?:unknown;error?:unknown};
      const n=String(e?.errorCode??e?.code??e?.error??'');
      reasons.push(/^(timeout|-?\d{1,8})$/.test(n)?n:'unsupported');
    }
  }
  status.textContent='侧边栏未能获取免登码（'+reasons.join(' / ')+'），请使用钉钉网页登录。';
}
async function login() {
  if (button.disabled) return;
  button.disabled=true;
  status.textContent='正在验证钉钉身份…';
  try {
    const config=await (await fetch('./identity'+org,{cache:'no-store'})).json();
    const code=await codeFromClient(config);
    if(!code) return;
    const r=await fetch('./login'+org,{method:'POST',redirect:'error',headers:{'Content-Type':'application/json','X-Ops-Action':'login'},body:JSON.stringify({code})});
    if(r.status===204){location.replace('./');return}
    status.textContent=r.status===403?'钉钉身份未通过白名单验证。':'登录服务暂时不可用，请稍后再试。';
  } catch {
    status.textContent='无法连接登录服务，请检查网络后重试。';
  } finally {button.disabled=false}
}
button.onclick=login;
button.hidden=!/DingTalk/i.test(navigator.userAgent);
if(location.search.includes('signedout=1')) status.textContent='已退出登录。';
else if(/DingTalk/i.test(navigator.userAgent)) void login();
