chrome.sidePanel.setPanelBehavior({openPanelOnActionClick: true});
const alarmName='connectar-sso';
const local=chrome.storage.local;
let checking=null;
function nativeRequest(payload,job){
  return new Promise((resolve,reject)=>{
    const port=chrome.runtime.connectNative('com.ais.connector');
    let done=false;
    function finish(reply){
      if(done)return;
      done=true;
      clearTimeout(timer);
      resolve(job.cancelled?{ok:false,error:'已取消登录，可重新登录'}:reply);
      port.disconnect();
    }
    let timer=setTimeout(()=>finish({ok:false,error:'请求超时，请重试'}),job.login?300000:25000);
    job.cancel=()=>{
      if(done||job.cancelled)return;
      job.cancelled=true;
      clearTimeout(timer);
      timer=setTimeout(()=>finish(),1500);
      try{port.postMessage({action:'cancel'});}catch{finish();}
    };
    port.onDisconnect.addListener(()=>finish({ok:false,error:chrome.runtime.lastError?.message||'宿主已退出'}));
    port.onMessage.addListener(finish);
    port.postMessage(payload);
  });
}
async function scheduleCheck(){
  const {awsName,awsMinutes=5}=await local.get(['awsName','awsMinutes']);
  if(awsName)await chrome.alarms.create(alarmName,{periodInMinutes:awsMinutes});
  else await chrome.alarms.clear(alarmName);
}
async function verify(login=false,expectedName,device=false){
  if(checking)return {error:'正在验证身份，请稍后重试'};
  const job=checking={login};
  try{
    const {awsName:name,awsDirect=true}=await local.get(['awsName','awsDirect']);
    if(!name||expectedName&&name!==expectedName)return {error:'请重新选择 Profile'};
    const time=Date.now();
    const request=nativeRequest({action:login?'aws_login':'aws_check',name,direct:awsDirect,...(device?{device:true}:{})},job);
    await local.set({awsResult:{name,pending:true,login,time,deadline:time+(login?300000:25000),status:login?'请在浏览器中完成 SSO 登录…':'正在验证身份…'}});
    let status,authenticated=false;
    try{
      const reply=await request;
      status=reply.ok?reply.status:reply.error;
      authenticated=reply.ok===true&&reply.authenticated===true;
    }catch(e){status='本地服务不可用 · '+e.message;}
    await local.set({awsResult:{name,status,time:Date.now()}});
    return {ok:true,authenticated,name};
  }finally{checking=null;await scheduleCheck();}
}
chrome.alarms.onAlarm.addListener(a=>{if(a.name===alarmName)void verify();});
chrome.runtime.onStartup.addListener(()=>void verify());
chrome.runtime.onInstalled.addListener(()=>void verify());
chrome.runtime.onMessage.addListener((m,sender,respond)=>{
  if(sender.id!==chrome.runtime.id)return;
  if(m.type==='awsCancel'){
    if(checking?.login)checking.cancel?.();
    else if(!checking)void verify();
    respond({ok:true});return;
  }
  if(m.type!=='awsVerify')return;
  verify(m.login===true,m.name,m.device===true).then(respond,e=>respond({error:e.message}));
  return true;
});
