const assert=require('node:assert/strict');
const event=()=>({addListener(fn){this.fire=fn;}});
const stored={awsName:'team'},requests=[];
let interval,stall=false,late;
const runtime={id:'test',onMessage:event(),onStartup:event(),onInstalled:event(),
  connectNative(){
    return {onDisconnect:event(),onMessage:event(),disconnect(){},
      postMessage(request){
        requests.push(request);
        if(stall&&request.action==='aws_login'){late=this.onMessage;return;}
        this.onMessage.fire({ok:true,status:'verified',authenticated:true});
      }};
  }};
const alarms={onAlarm:event(),create(name,spec){interval=spec.periodInMinutes;},clear(){interval=null;}};
global.chrome={runtime,alarms,sidePanel:{setPanelBehavior(){}},
  storage:{local:{get:async()=>stored,set:async changes=>Object.assign(stored,changes)}}};
require('../extension/background.js');
const wait=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  runtime.onStartup.fire();
  await wait();
  assert.equal(interval,5);
  assert.deepEqual(requests[0],{action:'aws_check',name:'team',direct:true});
  stored.awsDirect=false;
  assert.equal(stored.awsResult.status,'verified');
  const check=name=>new Promise(resolve=>runtime.onMessage.fire({type:'awsVerify',name},{id:'test'},resolve));
  assert.ok((await check('other')).error);
  stored.awsMinutes=8;
  await new Promise(resolve=>runtime.onMessage.fire({type:'awsVerify',login:true},{id:'test'},resolve));
  assert.equal(requests[1].action,'aws_login');
  assert.equal(requests[1].direct,false);
  assert.equal(interval,8);
  alarms.onAlarm.fire({name:'connectar-sso'});
  await wait();
  assert.equal(requests[2].action,'aws_check');
  stall=true;
  const send=type=>new Promise(resolve=>runtime.onMessage.fire({type,login:true},{id:'test'},resolve));
  const login=send('awsVerify');
  await wait();
  assert.ok(stored.awsResult.pending&&stored.awsResult.login);
  await send('awsCancel');
  await login;
  assert.match(stored.awsResult.status,/取消/);
  stall=false;
  await send('awsVerify');
  late.fire({ok:false,error:'stale'});
  assert.equal((await check('team')).authenticated,true);
  assert.equal(stored.awsResult.status,'verified');
  console.log('AWS background checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
