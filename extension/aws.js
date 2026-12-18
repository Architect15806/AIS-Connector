(()=>{
  const local=chrome.storage.local, select=$('awsProfiles'), panel=$('awsPanel');
  let profiles=[],defaults={},options={},minutes=5,result,loaded=false;
  const current=()=>profiles.find(p=>p.name===select.value);
  let launching=false;
  const info=$('terminalInfo');
  let terminalName='PowerShell';
  let windows=false,terminalPrefs={terminal:'powershell',tabbyPath:''};
  $('terminalChoice').onchange=()=>{$('tabbyFields').hidden=$('terminalChoice').value!=='tabby';};
  chrome.runtime.getPlatformInfo().then(({os})=>{
    windows=os==='win';
    $('terminalSettings').hidden=!windows;
    terminalName=os==='mac'?'Terminal':terminalPrefs.terminal==='tabby'?'Tabby':'PowerShell';
    $('openPod').hidden=$('openBastion').hidden=!['win','mac'].includes(os);
    terminalButtons();
  });
  let pods={};
  const podKey=()=> 'profile:'+select.value;
  const teamPod='payment-dumin-dm-gpu8-sleep10d-1214154659-node-0-0-gljvq';
  const teamProfile=()=>current()?.name==='ec2-team'&&current().account==='245655494179'&&current().region==='us-east-1';
  const teamTarget={target:'i-085b0f962f8628bad',cluster:'eks-ant-train',space:'ml-payment',container:'node'};
  const podList=()=>pods[podKey()]||(teamProfile()&&Object.entries(teamTarget).every(([k,v])=>config()[k]===v)
    ?{names:[teamPod],selected:teamPod}:{names:[],selected:''});
  const validPod=name=>name.length<=253&&name.split('.').every(part=>/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(part));
  function renderPods(){
    const {names,selected}=podList(),input=$('awsPod');
    input.replaceChildren(...(names.length?names.map(n=>new Option(n,n)):[new Option('请添加 Pod','')]));
    if(names.includes(selected))input.value=selected;
    input.disabled=!names.length;
    input.title=input.value;
    $('addPod').disabled=!current();
  }
  async function savePods(names,selected){
    const next={...pods,[podKey()]:{names,selected}};
    await local.set({awsPods:next});
    pods=next;
  }
  $('addPod').onclick=()=>{
    $('podName').value='';$('podError').hidden=true;
    $('podDialog').showModal();
  };
  $('cancelPod').onclick=()=>$('podDialog').close();
  $('podForm').onsubmit=async e=>{
    e.preventDefault();
    const name=$('podName').value.trim(),{names}=podList();
    try{
      if(!validPod(name))throw Error('请输入有效的 Pod 名称，只填写名称这一列。');
      if(names.includes(name))throw Error('该 Pod 已添加，请在下拉框中选择。');
      await savePods([...names,name],name);
      commands();$('podDialog').close();
    }catch(err){$('podError').textContent=err.message;$('podError').hidden=false;}
  };
  $('awsPod').onchange=async()=>{
    const name=$('awsPod').value;
    try{await savePods(podList().names,name);commands();}
    catch(err){commands();info.textContent=err.message;}
  };
  function terminalButtons(){
    const blocked=launching||$('awsCheck').disabled;
    $('openBastion').disabled=blocked||!/^i-(?:[a-f0-9]{8}|[a-f0-9]{17})$/.test(config().target);
    $('openPod').disabled=$('openBastion').disabled||!podReady||!validPod($('awsPod').value);
    $('openPod').title='在 '+terminalName+' 中连接所选 Pod';
  }
  const config=()=>({target:'',cluster:'',space:'',container:'node',
    ...(teamProfile()?teamTarget:{}),
    ...defaults[select.value],...options['profile:'+select.value]});
  function report(text){$('awsStatus').textContent=text;}
  function showStatus(){
    const p=current(), r=result?.name===p?.name?result:null;
    const pending=r?.pending&&Date.now()<r.deadline;
    select.disabled=!!pending||!p;
    $('awsCheck').disabled=$('awsSettings').disabled=!p||!!pending;
    $('awsLogin').disabled=!p||!!(pending&&!r.login);
    $('awsDevice').disabled=!p||!!pending;
    $('awsLogin').textContent=pending&&r.login?'取消登录':'SSO 连接';
    $('awsDirect').disabled=!!pending||!loaded;
    $('awsAdd').disabled=!!pending;
    terminalButtons();
    $('awsIdentity').hidden=!p;
    $('awsEmpty').hidden=!!p;
    for(const [id,value] of [['awsAccount',p?.account],['awsRole',p?.role],['awsRegion',p?.region]]){
      $(id).textContent=$(id).title=value||'';
    }
    report(r?.pending&&!pending?'检测已中断，请重新检测':r?.status||'尚未检测');
    $('awsTime').textContent=r?'状态更新：'+beijingTime(r.time):'';
  }
  function tick(){
    if(panel.hidden)return;
    if(result?.pending)showStatus();
    const fraction=result?.name===select.value?Math.max(0,1-(Date.now()-result.time)/(minutes*60000)):0;
    $('awsCheck').querySelector('rect').setAttribute('stroke-dasharray',fraction*100+' 100');
    $('awsCheck').title='下次检测约 '+Math.ceil(fraction*minutes*60)+' 秒';
  }
  setInterval(tick,500);
  chrome.storage.onChanged.addListener((changes,area)=>{
    if(area==='local'&&changes.awsResult){
      result=changes.awsResult.newValue;
      showStatus();tick();
    }
  });
  function block(parent,label,value){
    const title=document.createElement('p'),line=document.createElement('div'),code=document.createElement('code');
    title.className='hint';title.textContent=label;line.className='ssh-line';code.textContent=value;
    const copy=document.createElement('button');copy.className='copy-button';copy.title='复制'+label;
    copy.setAttribute('aria-label',copy.title);copy.textContent='⧉';
    copy.onclick=async()=>{
      try{await navigator.clipboard.writeText(value);copy.textContent='✓';}
      catch{copy.textContent='!';}
      setTimeout(()=>copy.textContent='⧉',1400);
    };
    line.append(code,copy);parent.append(title,line);
  }
  let podReady=false,homes={},applying=false;
  const home=$('podHome'),apply=$('applyHome');
  const homeKey=()=>JSON.stringify([select.value,config().cluster,config().space,config().container,$('awsPod').value]);
  const activeHome=()=>homes[homeKey()]||'/';
  const safeHome=value=>/^\/[\p{L}\p{N}_./ @+~-]{0,1023}$/u.test(value);
  function homeState(){
    home.disabled=applying||!podReady||!validPod($('awsPod').value);
    apply.disabled=home.disabled;
    apply.textContent=applying?'验证中':home.readOnly?'编辑':'应用';
  }
  $('homePathForm').onsubmit=async event=>{
    event.preventDefault();
    if(apply.disabled||applying)return;
    if(home.readOnly){
      home.readOnly=false;homeState();home.focus();home.select();
      info.textContent='';
      return;
    }
    const key=homeKey(),path=home.value,name=select.value,pod=$('awsPod').value,settings=config();
    applying=true;homeState();
    info.textContent='正在验证 Pod 目录…';
    let message='';
    try{
      let valid=false;
      if(safeHome(path)){
        const auth=await verify();
        if(!auth.authenticated||auth.name!==name)throw Error('请先完成 SSO 登录。');
        if(key!==homeKey())return;
        const reply=await rpc({action:'aws_home',name,pod,...settings,home:path,direct:$('awsDirect').checked});
        valid=reply.valid===true;
      }
      const next={...homes,[key]:valid?path:'/'};
      await local.set({awsHomes:next});
      homes=next;
      message=valid?'Home 路径已应用。':'路径格式无效、目录不存在或无权进入，已恢复为 /。';
    }catch(e){
      homes={...homes,[key]:'/'};
      message=e.message+' 已恢复为 /。';
      try{await local.set({awsHomes:homes});}
      catch{message+=' 未能保存，请检查浏览器存储。';}
    }
    finally{
      applying=false;
      if(homeKey()===key){commands();info.textContent=message;}
      else homeState();
    }
  };
  function commands(){
    const list=$('awsCommands'),exec=$('awsExec'),p=current(),input=$('awsPod');
    list.replaceChildren();exec.replaceChildren();podReady=false;renderPods();
    home.value=activeHome();home.readOnly=true;homeState();
    info.textContent='';terminalButtons();
    if(!p)return;
    const {target,cluster,space,container}=config();
    if(!/^i-(?:[a-f0-9]{8}|[a-f0-9]{17})$/.test(target)||!/^\w[\w.-]*$/.test(cluster)||
        ![space,container].every(x=>/^[a-z0-9][a-z0-9-]*$/.test(x))){
      list.textContent='请在 AWS 设置中填写跳板机、集群和容器信息。';return;
    }
    block(list,'01  登录跳板机 · PowerShell / 终端',
      `aws ssm start-session --profile ${p.name} --region ${p.region} --target ${target}`);
    const k=`kubectl --context arn:aws:eks:${p.region}:${p.account}:cluster/${cluster} -n ${space}`;
    block(list,'02  查询 Pod · 跳板机',k+' get pods --field-selector=status.phase=Running -o wide');
    podReady=true;terminalButtons();homeState();
    const path=safeHome(activeHome())?activeHome():'/';
    if(validPod(input.value))block(exec,'03  进入 Pod · 跳板机',k+' exec -it '+input.value+' -c '+container+
      " -- /bin/bash -c 'cd -- "+path.replaceAll(' ','\\ ')+" && exec /bin/bash'");
  }
  async function verify(login=false,device=false){
    const response=await chrome.runtime.sendMessage({type:'awsVerify',login,device,name:select.value});
    if(response?.error)throw Error(response.error);
    return response;
  }
  async function launch(kind){
    if(launching||!current())return;
    const name=select.value,pod=$('awsPod').value.trim(),settings=config();
    launching=true;terminalButtons();
    const started=Date.now();
    const seconds=()=>((Date.now()-started)/1000).toFixed(1);
    info.textContent='正在核对 SSO 登录状态…';
    try{
      const reply=await verify();
      if(!reply?.authenticated)throw Error('身份验证未通过，请查看上方 SSO 状态。');
      if(reply.name!==name||select.value!==name||JSON.stringify(settings)!==JSON.stringify(config())||
        (kind==='pod'&&pod!==$('awsPod').value.trim()))throw Error('连接目标已变更，请重新点击。');
      const verified=seconds();
      info.textContent='SSO 验证通过（'+verified+' 秒），正在启动 '+terminalName+'…';
      await rpc({action:'aws_terminal',kind,name,pod,...settings,home:activeHome(),...(windows?terminalPrefs:{})});
      info.textContent=terminalName==='Tabby'?'SSO 验证 '+verified+' 秒，点击后 '+seconds()+' 秒已发出 Tabby 请求。请切到 Tabby 确认运行。':'已启动 '+terminalName+'，请在终端查看连接结果。';
    }catch(e){info.textContent=e.message;}
    finally{launching=false;terminalButtons();}
  }
  $('openBastion').onclick=()=>launch('bastion');
  $('openPod').onclick=()=>launch('pod');
  async function choose(){
    $('awsPod').value='';
    await local.set({awsName:select.value});
    showStatus();commands();tick();
    if(current())await verify();
  }
  async function load(request={action:'aws_profiles'}){
    const reply=await rpc(request);
    profiles=reply.profiles;defaults=reply.defaults||{};
    const saved=await local.get(['awsOptions','awsName','awsMinutes','awsResult','awsPods','awsDirect','awsHomes','awsTerminal']);
    if(saved.awsTerminal)terminalPrefs=saved.awsTerminal;
    if(windows)terminalName=terminalPrefs.terminal==='tabby'?'Tabby':'PowerShell';
    homes=saved.awsHomes||{};
    $('awsDirect').checked=saved.awsDirect!==false;
    pods=saved.awsPods||{};
    options=saved.awsOptions||{};minutes=saved.awsMinutes||5;result=saved.awsResult;
    select.replaceChildren(...profiles.map(p=>new Option(p.name,p.name)));
    const name=request.name||saved.awsName;
    if(profiles.some(p=>p.name===name))select.value=name;
    if(select.value!==saved.awsName)$('awsPod').value='';
    loaded=true;
    showStatus();commands();tick();
    if(select.value!==saved.awsName||!result||result.name!==select.value||Date.now()-result.time>=minutes*60000)
      void choose().catch(e=>report(e.message));
  }
  function tab(aws){
    panel.hidden=!aws;$('aisPanel').hidden=aws;
    $('aisTab').setAttribute('aria-pressed',String(!aws));$('awsTab').setAttribute('aria-pressed',String(aws));
    document.querySelector('header small').textContent=aws?'AWS · SSO 与 Pod':'AIStudio · SSH 工作空间';
    if(aws&&!loaded)load().catch(e=>report(e.message));
  }
  showStatus();commands();
  $('aisTab').onclick=()=>tab(false);$('awsTab').onclick=()=>tab(true);
  select.onchange=()=>choose().catch(e=>report(e.message));
  $('awsDevice').onclick=()=>verify(true,true).catch(e=>report(e.message));
  $('awsLogin').onclick=()=>{
    const cancel=result?.pending&&result.login&&result.name===select.value&&Date.now()<result.deadline;
    (cancel?chrome.runtime.sendMessage({type:'awsCancel'}):verify(true)).catch(e=>report(e.message));
  };
  $('awsCheck').onclick=()=>verify().catch(e=>report(e.message));
  $('awsDirect').onchange=async()=>{
    const box=$('awsDirect');
    try{await local.set({awsDirect:box.checked});}
    catch(e){box.checked=!box.checked;report(e.message);}
  };
  $('awsAdd').onclick=()=>$('awsDialog').showModal();
  $('awsSettings').onclick=()=>{
    $('terminalChoice').value=terminalPrefs.terminal;
    $('tabbyPath').value=terminalPrefs.tabbyPath;
    $('terminalChoice').onchange();
    for(const [key,value] of Object.entries({...config(),minutes}))$('awsConfig').elements.namedItem(key).value=value;
    $('awsOptions').showModal();
  };
  for(const form of [$('awsForm'),$('awsConfig')]){
    const dialog=form.closest('dialog'),error=form.querySelector('aside');
    form.querySelector('[type=button]').onclick=()=>dialog.close();
    form.onsubmit=async event=>{
      event.preventDefault();error.hidden=true;
      const submit=event.submitter;if(submit)submit.disabled=true;
      try{
        const fields=Object.fromEntries(new FormData(form));
        if(form.id==='awsForm'){
          fields.url=fields.url.trim().replace(/#\/?$/,'');
          await load({action:'aws_create',...fields});
          form.reset();
        }else{
          if(windows){
            const terminal=$('terminalChoice').value;
            let tabbyPath=$('tabbyPath').value.trim();
            if(terminal==='tabby')tabbyPath=(await rpc({action:'aws_tabby',tabbyPath})).path;
            await local.set({awsTerminal:{terminal,tabbyPath}});
            terminalPrefs={terminal,tabbyPath};
            terminalName=terminal==='tabby'?'Tabby':'PowerShell';
          }
          minutes=Number(fields.minutes);delete fields.minutes;
          options['profile:'+select.value]=fields;
          await local.set({awsOptions:options,awsMinutes:minutes});
          commands();
          void verify().catch(e=>report(e.message));
        }
        dialog.close();
      }catch(e){error.hidden=false;error.textContent=e.message;}
      finally{if(submit)submit.disabled=false;}
    };
  }
})();
