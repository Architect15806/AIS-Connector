const assert=require('node:assert/strict');
const vm=require('node:vm');
const elements=new Map(), launches=[];
function element(){
  return {value:'',hidden:false,close(){},showModal(){},setAttribute(){},append(){},querySelector:element,
    closest:element,replaceChildren(first){this.value=first?.value||'';}};
}
function $(id){
  if(!elements.has(id))elements.set(id,element());
  return elements.get(id);
}
const config={target:'i-12345678',space:'ml',cluster:'train',container:'node'};
let authenticated=false,checks=0;
const stored={awsName:'team',awsResult:{name:'team',time:Date.now()}};
const chrome={storage:{local:{get:async()=>stored,set:async data=>Object.assign(stored,data)},
  onChanged:{addListener(){}}},runtime:{getPlatformInfo:async()=>({os:process.argv[2]||'win'}),
  async sendMessage({name}){checks++;return {authenticated,name};}}};
vm.runInNewContext(require('node:fs').readFileSync('extension/aws.js','utf8'),{
  $,chrome,document:{querySelector:element,createElement:element},setInterval(){},
  Option:function(name,value){this.value=value;},beijingTime:String,
  async rpc(payload){
    if(payload.action==='aws_profiles')return {profiles:[{name:'team'},{name:'other'}],defaults:{team:config,other:config}};
    launches.push(payload);
  }
});
(async()=>{
  $('awsTab').onclick();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal($('openPod').disabled,true);
  assert.equal($('openPod').hidden,false);
  assert.equal($('awsTerminals').hidden,false);
  await $('openBastion').onclick();
  assert.equal(launches.length,0);
  authenticated=true;
  await $('openBastion').onclick();
  assert.equal(launches[0].kind,'bastion');
  const pod=$('awsPod');
  async function add(name){
    $('addPod').onclick();
    $('podName').value=name;
    await $('podForm').onsubmit({preventDefault(){}});
  }
  await add('bad;cmd');
  assert.equal($('podError').hidden,false);
  await add('worker-2');await add('worker-1');await add('worker-1');
  assert.deepEqual([...stored.awsPods['profile:team'].names],['worker-2','worker-1']);
  assert.equal(pod.value,'worker-1');
  assert.equal($('openPod').disabled,false);
  const pending=$('openPod').onclick();
  pod.value='worker-2';await pod.onchange();
  await pending;
  assert.equal(launches.length,1);
  await $('openPod').onclick();
  assert.equal(launches[1].pod,'worker-2');
  assert.ok($('terminalInfo').textContent.includes(process.argv[2]==='mac'?'Terminal':'PowerShell'));
  assert.equal(checks,4);
  $('awsProfiles').value='other';await $('awsProfiles').onchange();
  assert.equal(pod.value,'');
  $('awsProfiles').value='team';await $('awsProfiles').onchange();
  assert.equal(pod.value,'worker-2');
  console.log('Terminal click checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
