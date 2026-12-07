const $=id=>document.getElementById(id);let model=null,windows=[],selected=new Set(),resolveId=null,profileStateStamp=null;
const labels={blocked:'无法自动发帖',draft:'草稿',queued:'排队中',preparing:'准备中',uploading:'上传中',submitting:'提交中',success:'已发布',failed:'失败',unknown:'结果待核实',cancelled:'已取消'};
const runnable=t=>['draft','failed','cancelled','blocked'].includes(t.state);
const selectable=t=>!model?.closing_tasks?.includes(t.id)&&model?.current!==t.id&&
 (runnable(t)||['success','unknown'].includes(t.state));
function appendTaskActivity(cell, task){
 const activity=model.activity;
 if(activity?.id!==task.id||model.current!==task.id)return;
 const seconds=Math.max(0,Math.floor(Date.now()/1000-activity.since));
 const elapsed=seconds<60?`${seconds} 秒`:`${Math.floor(seconds/60)} 分 ${seconds%60} 秒`;
 cell.append(el('div',`${activity.label} · 已用 ${elapsed}`,'meta'));
}
let deletingTasks=false;
function el(tag,text,cls){const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n}
function toast(text){$('toast').textContent=text;$('toast').style.display='block';clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').style.display='none',6500)}
async function api(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Publisher-Token':model?.token||''},body:JSON.stringify(body||{})});const result=await r.json();if(!r.ok)throw Error(result.error||'操作失败');return result}
async function refresh(){try{const r=await fetch('/api/state');if(!r.ok)throw Error();const previousSync=model?.window_sync_revision;model=await r.json();render();renderSettings();renderPresetSelects();renderWindowJob();const stamp=JSON.stringify(model.tasks.map(t=>[t.id,t.state]));if(profileStateStamp!==null&&(profileStateStamp!==stamp||previousSync!==model.window_sync_revision))loadProfiles();profileStateStamp=stamp}catch(e){$('connectionText').textContent='工作台服务已断开，请重新运行 start.cmd。'}}
async function loadProfiles(){try{$('reloadProfiles').disabled=true;const r=await fetch('/api/profiles');const data=await r.json();if(!r.ok)throw Error(data.error);windows=data.profiles;renderWindows();renderHotProfileOptions();$('profile').replaceChildren(el('option','请选择窗口'));$('profile').firstChild.value='';for(const w of windows.filter(w=>w.state==='ready')){const o=el('option',`#${w.seq} · ${w.name||'未命名窗口'}`);o.value=w.id;$('profile').append(o)}renderConnection(data)}catch(e){$('connectionTitle').textContent='窗口列表读取失败';$('connectionText').textContent=e.message;$('dot').classList.remove('on')}finally{$('reloadProfiles').disabled=false}}
function render(){document.title='比特发布台 · '+(model.version||'旧版本，请重启');const tasks=model.tasks;const valid=new Set(tasks.filter(selectable).map(t=>t.id));selected=new Set([...selected].filter(id=>valid.has(id)));$('waiting').textContent=tasks.filter(t=>['draft','queued'].includes(t.state)).length;$('working').textContent=tasks.filter(t=>['preparing','uploading','submitting'].includes(t.state)).length;$('success').textContent=tasks.filter(t=>t.state==='success').length;$('attention').textContent=tasks.filter(t=>['failed','unknown','blocked'].includes(t.state)).length;const runnableCount=tasks.filter(t=>selected.has(t.id)&&runnable(t)).length;$('run').disabled=!runnableCount||deletingTasks;$('run').textContent=runnableCount?`执行选中任务 (${runnableCount})`:'执行选中任务';$('deleteTasks').disabled=!selected.size||deletingTasks;$('deleteTasks').textContent=selected.size?`删除选中 (${selected.size})`:'删除选中';$('stop').disabled=!model.running;$('rows').replaceChildren();const list=tasks.filter(taskMatches);const choices=list.filter(selectable);const checked=choices.filter(t=>selected.has(t.id)).length;$('selectAll').disabled=!choices.length;$('selectAll').checked=!!checked&&checked===choices.length;$('selectAll').indeterminate=checked>0&&checked<choices.length;$('count').textContent=`${list.length} 个任务`;$('empty').hidden=list.length>0;
const filtered=$('taskPlatform').value!=='all'||$('filter').value!=='all'||Boolean($('taskSearch').value.trim());
$('emptyTitle').textContent=filtered?'没有匹配的任务':'暂无发布任务';
$('emptyHint').textContent=filtered?'调整筛选条件或搜索关键词。':'在上方选择平台，创建第一条发布任务。';
$('clearTaskFilters').hidden=!filtered;
for(const t of list){const tr=el('tr'),checkCell=el('td'),check=el('input');check.type='checkbox';check.checked=selected.has(t.id);check.disabled=!selectable(t);check.setAttribute('aria-label','选择 '+t.profile_name+' 的任务');check.addEventListener('change',()=>{check.checked?selected.add(t.id):selected.delete(t.id);render()});checkCell.append(check);tr.append(checkCell);const account=el('td');account.append(el('div',t.profile_name,'handle'),el('small',({bilibili:'哔哩哔哩',weibo:'微博'}[t.platform]||'X / Twitter'),'platform-label'));tr.append(account);const content=el('td');content.append(el('div',t.text,'task-text'),el('div','▧ '+t.video.split(/[\\/]/).pop(),'meta'));tr.append(content);const state=el('td');state.append(el('span',labels[t.state]||t.state,'badge '+t.state));tr.append(state);const result=el('td');result.append(el('div',t.message,'message'));appendTaskActivity(result,t);if(t.url){const link=el('a','查看已发布帖子 ↗','result-link');link.href=t.url;link.target='_blank';link.rel='noopener noreferrer';result.append(link)}if(t.state==='unknown'){const b=el('button','核实并记录链接','resolve');b.addEventListener('click',()=>{resolveId=t.id;$('postUrl').placeholder=t.platform==='bilibili'?'https://www.bilibili.com/video/BV…':'https://x.com/username/status/…';$('postUrl').value='';$('resolveDialog').showModal()});result.append(b)}if(t.can_reassign&&model.current!==t.id)result.append(reassignButton(t));tr.append(result);$('rows').append(tr)}}
function newTask(){if(!windows.length){toast('请先连接比特浏览器并读取窗口列表');return}$('editor').showModal()}
$('newTask').onclick=newTask;$('closeEditor').onclick=()=>$('editor').close();$('reloadProfiles').onclick=loadProfiles;$('filter').onchange=()=>{selected.clear();render()};
$('selectAll').onchange=()=>{selected=$('selectAll').checked?new Set(model.tasks.filter(t=>selectable(t)&&taskMatches(t)).map(t=>t.id)):new Set();render()};
$('taskForm').onsubmit=async e=>{e.preventDefault();const w=windows.find(w=>w.id===$('profile').value);if(!w)return toast('请选择有效窗口');$('save').disabled=true;try{await api('/api/task',{profile_id:w.id,profile_name:w.name||String(w.seq),text:$('text').value,video:$('video').value});$('editor').close();$('taskForm').reset();toast('任务已保存为草稿');await refresh()}catch(e){toast(e.message)}finally{$('save').disabled=false}};
$('run').onclick=async()=>{$('run').disabled=true;try{await api('/api/run',{ids:model.tasks.filter(t=>selected.has(t.id)&&runnable(t)).map(t=>t.id)});selected.clear();$('selectAll').checked=false;toast('任务已排队，将按配置直接发布');await refresh()}catch(e){toast(e.message);render()}};
$('deleteTasks').onclick=async()=>{const ids=[...selected];if(!ids.length||deletingTasks||!confirm(`删除选中的 ${ids.length} 条任务记录？已发布的帖子和本地素材会保留。结果待核实的任务删除后仍会防止重复提交。`))return;deletingTasks=true;render();try{const result=await api('/api/tasks/delete',{ids});for(const id of ids)selected.delete(id);toast(`已删除 ${result.deleted} 条任务记录`);await refresh()}catch(e){toast(e.message);await refresh()}finally{deletingTasks=false;render()}};
$('stop').onclick=async()=>{try{await api('/api/stop');toast('已请求停止；已提交的任务将继续核对结果');await refresh()}catch(e){toast(e.message)}};
$('closeResolve').onclick=()=>$('resolveDialog').close();$('resolveForm').onsubmit=async e=>{e.preventDefault();try{await api('/api/resolve',{id:resolveId,url:$('postUrl').value});$('resolveDialog').close();await refresh()}catch(e){toast(e.message)}};
let reassignId;
function reassignButton(task){
 const button=el('button','重新分配','resolve');
 button.onclick=()=>{
  const target=$('reassignProfile');
  target.replaceChildren(new Option('请选择窗口',''));
  for(const window of windows.filter(window=>window.state==='ready')){
   target.append(new Option(`#${window.seq} · ${window.name||'未命名窗口'}`,window.id));
  }
  $('reassignSource').textContent=`原窗口 ${task.profile_name} · ${task.video.split(/[\\/]/).pop()}`;
  reassignId=task.id;
  $('reassignDialog').showModal();
 };
 return button;
}
$('closeReassign').onclick=()=>$('reassignDialog').close();
$('reassignForm').onsubmit=async event=>{
 event.preventDefault();
 const button=$('submitReassign');
 button.disabled=true;
 try{
  await api('/api/tasks/reassign',{id:reassignId,profile_id:$('reassignProfile').value});
  $('reassignDialog').close();
  toast('任务已重新分配并排队。');
  await refresh();
 }catch(error){toast(error.message)}
 finally{button.disabled=false}
};
refresh();loadProfiles();setInterval(refresh,3000);

function generateCaptions(template, count){
 const markers=[...template.matchAll(/📷([0-9]{6})📷/gu)];
 if(markers.length!==1)throw Error('原文需要包含一处 📷六位数字📷，例如 📷345987📷。');
 if(/^\s*===\s*$/m.test(template))throw Error('原文不能包含单独一行的 ===，它用于分隔批量文案。');
 if([...template.trim()].length>25000)throw Error('每条文案最多 25,000 字符。');
 const used=new Set([Number(markers[0][1])]);
 const captions=[];
 while(captions.length<count){
  const code=100000+Math.floor(Math.random()*900000);
  if(used.has(code))continue;
  used.add(code);
  captions.push(template.replace(markers[0][0],`📷${code}📷`));
 }
 return captions.join('\n===\n');
}

function generateBookCaptions(rawLink,count){
 const link=rawLink.trim();
 let url;
 try{url=new URL(link)}catch{throw Error('请输入有效的合集链接。')}
 if(!/^https?:\/\/[^\s]+$/i.test(link)||!url.hostname||url.username||url.password){
  throw Error('请输入有效的 HTTP 或 HTTPS 合集链接。');
 }
 if(!Number.isInteger(count)||count<1||count>200)throw Error('请输入 1–200 条。');
 const titles=[
  [['金主','合约对象','联姻对象','前任','室友'],['不肯签字','把续约写成了情书','今天也在假装不熟','把钥匙留给了我','在散场后等我']],
  [['队长','替补','前队友','解说','榜一'],['请关掉你的麦','把告白发进了战队群','在决赛之后敲门','把双排留给了我','偷偷改了情侣名']],
  [['世子','少将军','小侯爷','剑客','掌门'],['不肯退婚','把婚书藏进了剑匣','今夜没有回府','在雪夜等一封信','把玉佩留在了渡口']],
  [['邻居','学长','竹马','店长','同桌'],['把我写进了情书','在末班车上等我','把秘密留在旧书里','在雨停前说喜欢','总来借同一本书']],
  [['演员','摄影师','主唱','编剧','电台主播'],['把告白剪进了预告','在谢幕时叫我的名字','给我留了一盏灯','只为我改了结局','在凌晨点了我的歌']]
 ];
 const surnames=['迟','白','折','闻','江','温','沈','顾','许','季','宋','林'];
 const names=['雾','栖','灯','雪迟','停舟','照野','南枝','晚棠','小满','听雨','青禾','知遥'];
 const choose=list=>list[Math.floor(Math.random()*list.length)];
 const seen=new Set();
 const captions=[];
 while(captions.length<count){
  const books=titles.map(([roles,hooks])=>`《${choose(roles)}${choose(hooks)}》作者：${choose(surnames)}${choose(names)}`).join('\n');
  if(seen.has(books))continue;
  seen.add(books);
  captions.push(`po文+po18+废文+AO3】合集万本连载🔥\n🔗：${link}\n${books} #po文合集 #po文`);
 }
 return captions.join('\n===\n');
}

$('captionMode').onchange=()=>{
 const books=$('captionMode').value==='books';
 $('captionTemplateField').hidden=books;
 $('captionTemplate').disabled=books;
 $('captionLinkField').hidden=!books;
 $('captionLink').disabled=!books;
 $('captionLink').required=books;
};
$('captionOpen').onclick=()=>$('captionDialog').showModal();
$('captionClose').onclick=()=>$('captionDialog').close();
$('captionForm').oninput=()=>{
 $('captionOutput').value='';
 $('captionStatus').textContent='';
 $('captionDownload').disabled=true;
};
$('captionForm').onsubmit=e=>{
 e.preventDefault();
 try{
  const count=$('captionCount').valueAsNumber;
  const result=$('captionMode').value==='books'
   ?generateBookCaptions($('captionLink').value,count)
   :generateCaptions($('captionTemplate').value,count);
  if(new Blob([result]).size>5000000)throw Error('生成的 TXT 超过批量导入的 5 MB 上限，请减少条数。');
  $('captionOutput').value=result;
  $('captionStatus').textContent=`已生成 ${count} 条文案。`;
  $('captionDownload').disabled=false;
 }catch(e){
  $('captionOutput').value='';
  $('captionStatus').textContent=e.message;
  $('captionDownload').disabled=true;
 }
};
$('captionDownload').onclick=()=>{
 const file=new Blob([$('captionOutput').value],{type:'text/plain;charset=utf-8'});
 const url=URL.createObjectURL(file);
 const link=el('a');
 link.href=url;
 link.download='批量文案.txt';
 link.click();
 setTimeout(()=>URL.revokeObjectURL(url),1000);
};

let batchPlan=null;
let batchGenerated='';
function setBatchSave(enabled){
 for(const id of ['batchRun','batchDraft'])$(id).disabled=!enabled;
}
function invalidateBatch(){batchPlan=null;setBatchSave(false);$('batchRows').replaceChildren();$('batchInfo').textContent='';}
function batchInput(){return {folder:$('batchFolder').value,text_file:$('batchTexts').value,text_only:$('batchMode').value==='text',generated:$('batchMode').value==='text'&&$('batchPastedText').value.trim()||batchGenerated,profiles:[...$('batchProfiles').querySelectorAll('input:checked')].map(e=>e.value)}}
$('batchMode').onchange=()=>{
 const textOnly=$('batchMode').value==='text';
 $('batchVideoPicker').hidden=textOnly;
 $('batchTextOnly').hidden=!textOnly;
 invalidateBatch();
};
$('batchPastedText').oninput=()=>{
 batchGenerated='';
 $('batchCaptionStatus').textContent='';
 invalidateBatch();
};
$('batchNew').onclick=()=>{invalidateBatch();$('batchProfiles').replaceChildren();for(const w of windows.filter(w=>w.state==='ready').sort((a,b)=>a.seq-b.seq)){const label=el('label'),input=el('input');input.type='checkbox';input.value=w.id;input.onchange=invalidateBatch;label.append(input,document.createTextNode(' #'+w.seq+' · '+w.name));$('batchProfiles').append(label)}$('batchSelectAll').checked=false;$('batchDialog').showModal()};
$('batchClose').onclick=()=>$('batchDialog').close();
$('batchSelectAll').onchange=()=>{for(const e of $('batchProfiles').querySelectorAll('input'))e.checked=$('batchSelectAll').checked;invalidateBatch()};
async function pickBatchPath(kind, input){
 if($('batchPreview').disabled)return;
 $('batchPreview').disabled=true;
 setBatchSave(false);
 $('pickBatchFolder').disabled=true;
 $('pickBatchTexts').disabled=true;
 try{
  const {path}=await api('/api/batch/pick',{kind});
  if(path&&(path!==$(input).value||(kind==='text_file'&&(batchGenerated||$('batchPastedText').value)))){
   if(kind==='text_file'){batchGenerated='';$('batchPastedText').value='';$('batchCaptionStatus').textContent='';}
   $(input).value=path;
   invalidateBatch();
  }
 }catch(e){$('batchInfo').textContent=e.message}
 finally{
  $('batchPreview').disabled=false;
  setBatchSave(!!batchPlan);
  $('pickBatchFolder').disabled=false;
  $('pickBatchTexts').disabled=false;
 }
}
$('pickBatchFolder').onclick=()=>pickBatchPath('folder','batchFolder');
$('pickBatchTexts').onclick=()=>pickBatchPath('text_file','batchTexts');
$('batchGenerate').onclick=()=>{
 const count=batchInput().profiles.length;
 try{
  if(count<1||count>200)throw Error('请选择 1–200 个窗口后生成。');
  const generated=generateCaptions($('batchTemplate').value,count);
  if(new Blob([generated]).size>5000000)throw Error('生成文案超过 5 MB。');
  batchGenerated=generated;
  $('batchPastedText').value='';
  $('batchTexts').value='';
  invalidateBatch();
  $('batchCaptionStatus').textContent=`已生成 ${count} 条文案，将用于本批预览。`;
 }catch(error){$('batchCaptionStatus').textContent=error.message}
};
$('batchTemplate').oninput=()=>{
 if(batchGenerated){batchGenerated='';invalidateBatch()}
 $('batchCaptionStatus').textContent='';
};
function renderBatchRows(){
 const table=el('table');
 const header=el('tr');
 for(const text of ['视频','窗口','文案','操作'])header.append(el('th',text));
 table.append(header);
 for(const row of batchPlan.rows){
  const tr=el('tr');
  tr.dataset.order=row.order;
  const windowCell=el('td'), textCell=el('td'), actions=el('td');
  const select=el('select');
  select.setAttribute('aria-label',`第 ${row.order} 行窗口`);
  for(const w of windows.filter(w=>w.state==='ready').sort((a,b)=>a.seq-b.seq)){
   select.append(new Option(`#${w.seq} · ${w.name}`,w.id));
  }
  select.value=row.profile_id;
  const caption=el('textarea');
  caption.value=row.text;
  caption.rows=3;
  caption.setAttribute('aria-label',`第 ${row.order} 行文案`);
  const remove=el('button','移除');
  remove.onclick=()=>{
   tr.remove();
   const count=table.querySelectorAll('[data-order]').length;
   $('batchInfo').textContent=`剩余 ${count} 条任务`;
   setBatchSave(count>0);
  };
  windowCell.append(select);textCell.append(caption);actions.append(remove);
  tr.append(el('td',row.video ? row.video.split(/[\\/]/).pop() : '仅文案'),windowCell,textCell,actions);
  table.append(tr);
 }
 $('batchRows').replaceChildren(table);
 $('batchInfo').textContent=`${batchPlan.rows.length} 条任务，可在表中调整配对。`;
}
$('batchPreview').onclick=async()=>{
 invalidateBatch();
 const input=batchInput();
 const status=$('batchInfo');
 if(input.text_only&&model?.text_only_batch!==true){
  status.textContent='当前服务不支持仅文案批量发布，请重新运行 start.cmd 后刷新页面。';
  return;
 }
 if(!input.profiles.length){
  status.textContent='请先勾选至少一个可使用窗口。';
  return;
 }
 if(!input.generated&&!input.text_file){
  status.textContent='请选择文案 TXT 文件，或在仅文案模式直接粘贴文案。';
  return;
 }
 if(!input.text_only&&!input.folder){
  status.textContent='请选择视频文件夹。';
  return;
 }
 status.textContent='正在检查数量并生成配对…';
 $('batchPreview').disabled=true;
 $('batchGenerate').disabled=true;
 try{
  const prepared=await api('/api/batch/preview',input);
  if(JSON.stringify(input)!==JSON.stringify(batchInput()))return;
  batchPlan={...prepared,input};
  renderBatchRows();
  setBatchSave(true);
 }catch(error){
  invalidateBatch();
  status.textContent=error.message;
 }
 finally{$('batchPreview').disabled=false;$('batchGenerate').disabled=false}
};
async function saveBatch(run){
 if(!batchPlan||$('batchPreview').disabled)return;
 if(model?.editable_batch!==true||(batchPlan.input.text_only&&model?.text_only_batch!==true)){
  $('batchInfo').textContent='请关闭旧版服务，重新运行 start.cmd 后刷新页面。';
  return;
 }
 const edits=[...$('batchRows').querySelectorAll('[data-order]')].map(row=>({
  order:Number(row.dataset.order),profile_id:row.querySelector('select').value,
  text:row.querySelector('textarea').value
 }));
 setBatchSave(false);
 $('batchPreview').disabled=true;
 try{
  const result=await api('/api/batch/create',{...batchPlan.input,signature:batchPlan.signature,edits,run});
  $('batchDialog').close();
  toast(result.started?`已创建并开始执行 ${result.ids.length} 条任务`:
   `已保存 ${result.ids.length} 条草稿`+(result.warning?`。未启动：${result.warning}`:''));
  invalidateBatch();
  await refresh();
 }catch(error){$('batchInfo').textContent=error.message}
 finally{
  $('batchPreview').disabled=false;
  setBatchSave(!!batchPlan&&!!$('batchRows').querySelector('[data-order]'));
 }
}
$('batchDraft').onclick=()=>saveBatch(false);
$('batchRun').onclick=()=>saveBatch(true);



const windowLabels={pending:'待配置',ready:'可使用',delete:'待删除'};
const windowPlatformShort={x:'推特',bilibili:'哔哩哔哩',weibo:'微博',collector:'采集窗口'};
const windowPlatformInfo={
 x:{label:'推特网址',allowsToken:true,hint:'每行填写一个窗口名称，可同时创建多个窗口。当前平台：推特网址（https://x.com/home），可按行填写 X 登录信息（token）。'},
 bilibili:{label:'哔哩哔哩网址',allowsToken:false,hint:'每行填写一个窗口名称，可同时创建多个窗口。当前平台：哔哩哔哩网址（https://www.bilibili.com/），无需填写 X 登录信息。'},
 weibo:{label:'微博网址',allowsToken:false,hint:'每行填写一个窗口名称，可同时创建多个窗口。当前平台：微博网址（https://weibo.com/），无需填写 X 登录信息。'},
 collector:{label:'采集窗口',allowsToken:false,hint:'每行填写一个窗口名称，可同时创建多个窗口。当前用途：采集窗口（打开空白页），无需填写 X 登录信息；创建后可在「策略与设置 → 热点采集」中指定为采集窗口。'},
};
let chosenWindows=new Set(),wasWindowRunning=false,windowPage=1,windowMode='create';
let windowPageSize=Number($('windowPageSize').value);
function taskMatches(t){return ($('taskPlatform').value==='all'||(t.platform||'x')===$('taskPlatform').value)&&($('filter').value==='all'||t.state===$('filter').value)&&[t.profile_name,t.text,t.video].join(' ').toLowerCase().includes($('taskSearch').value.trim().toLowerCase())}
$('clearTaskFilters').onclick=()=>{
 $('taskSearch').value='';$('filter').value='all';$('taskPlatform').value='all';selected.clear();render();
};
$('taskPlatform').onchange=()=>{selected.clear();render()};
$('taskSearch').oninput=()=>{selected.clear();$('selectAll').checked=false;render()};
const PAGES={
 hotspots:{el:'hotspotsPage',nav:'navHotspots',title:'热点雷达',desc:'采集 X、抖音、微博热点，整理网盘资源后一键带入发布。'},
 tasks:{el:'tasksPage',nav:'navTasks',title:'发布工作台',desc:'选择发布平台，在队列中查看发布进度。'},
 windows:{el:'windowsPage',nav:'manageWindows',title:'窗口与环境',desc:'统一管理比特浏览器与自建 Chrome 窗口：代理、账号、检测与养号。'},
 settings:{el:'settingsPage',nav:'navSettings',title:'策略与设置',desc:'拟人发布节奏、自建 Chrome 与热点采集的全局设置。'},
};
function showPage(name){
 if(!PAGES[name])name='tasks';
 for(const [key,page] of Object.entries(PAGES)){
  $(page.el).hidden=key!==name;
  $(page.nav).classList.toggle('active',key===name);
 }
 $('pageTitle').textContent=PAGES[name].title;
 $('pageDescription').textContent=PAGES[name].desc;
 history.replaceState(null,'','#'+name);
 if(name==='hotspots')loadHotspots();
 if(name==='settings')fillSettingsForm();
}
$('navTasks').onclick=()=>showPage('tasks');
$('manageWindows').onclick=()=>{showPage('windows');loadProfiles()};
$('navHotspots').onclick=()=>showPage('hotspots');
$('navSettings').onclick=()=>showPage('settings');
function filteredWindows(){return [...windows].sort((a,b)=>a.seq-b.seq).filter(w=>($('windowFilter').value==='all'||$('windowFilter').value===w.state)&&($('windowDriverFilter').value==='all'||(w.driver||'bitbrowser')===$('windowDriverFilter').value)&&`${w.seq} ${w.name} ${w.proxy_ip||''} ${w.remark||''} ${windowPlatformShort[w.window_platform]||''}`.toLowerCase().includes($('windowSearch').value.trim().toLowerCase()))}
function currentWindows(){return filteredWindows().slice((windowPage-1)*windowPageSize,windowPage*windowPageSize)}
function renderWindows(){
 $('windowList').replaceChildren();
 const valid=new Set(windows.map(w=>w.id));chosenWindows=new Set([...chosenWindows].filter(id=>valid.has(id)));
 for(const [id,state] of Object.entries({totalWindows:null,readyWindows:'ready',pendingWindows:'pending',deleteWindows:'delete'}))$(id).textContent=state?windows.filter(w=>w.state===state).length:windows.length;
 const rows=filteredWindows(),pages=Math.max(1,Math.ceil(rows.length/windowPageSize));windowPage=Math.min(windowPage,pages);
 $('windowCount').textContent=`共 ${rows.length} 个窗口`;$('windowPageInfo').textContent=`第 ${windowPage} / ${pages} 页`;$('windowPrev').disabled=windowPage===1;$('windowNext').disabled=windowPage===pages;
 for(const w of currentWindows()){
  const tr=el('tr'),cell=el('td'),c=el('input');c.type='checkbox';c.checked=chosenWindows.has(w.id);c.setAttribute('aria-label','选择窗口 '+w.name);
  c.onchange=()=>{c.checked?chosenWindows.add(w.id):chosenWindows.delete(w.id);renderWindows()};cell.append(c);tr.append(cell);
  const title=el('td'),metaParts=['#'+w.seq,w.driver==='local_chrome'?'自建 Chrome':'比特浏览器'];if(w.window_platform&&windowPlatformShort[w.window_platform])metaParts.push(windowPlatformShort[w.window_platform]);title.append(el('div',w.name||'未命名窗口','handle'),el('div',metaParts.join(' · '),'meta'));if(w.fingerprint)title.append(el('div',w.fingerprint,'meta'));tr.append(title);
  tr.append(el('td',w.proxy_ip||'—','proxy-cell'),el('td',w.proxy_user||'—'),
   el('td',w.proxy_password||'—'),el('td',w.remark||'—','remark-cell'));
  const status=el('td');status.append(el('span',windowLabels[w.state],'badge '+w.state));tr.append(status);
  tr.append(el('td',w.checked?new Date(w.checked*1000).toLocaleString('zh-CN',{hour12:false}):'尚未检测','date-cell'),el('td',w.reason||'—','message'));
  tr.append(el('td',w.username||'—'),el('td',w.account_password||'—'),el('td',w.twofa||'—'));
  const actions=el('td');actions.dataset.profileId=w.id;for(const [text,mode] of [['配置','configure'],['编辑','edit'],['检测','detect']]){const button=el('button',text,'text-button row-action');button.onclick=()=>{chosenWindows=new Set([w.id]);renderWindows();mode==='detect'?windowAction(mode):openWindowForm(mode)};actions.append(button)}
  const manualCheck=el('button','手动检测','text-button row-action');
  manualCheck.onclick=()=>openManualCheck([w]);
  actions.append(manualCheck);
  const ipCheck=el('button','测出口 IP','text-button row-action');
  ipCheck.onclick=()=>checkProxyIp(w,ipCheck);
  actions.append(ipCheck);
  tr.append(actions);$('windowList').append(tr);
 }
 if(!rows.length){const tr=el('tr'),td=el('td','没有匹配的窗口，请调整筛选条件。','empty-cell');td.colSpan=13;tr.append(td);$('windowList').append(tr)}
 const visible=currentWindows();$('windowsAll').checked=visible.length>0&&visible.every(w=>chosenWindows.has(w.id));$('windowsAll').indeterminate=visible.some(w=>chosenWindows.has(w.id))&&!$('windowsAll').checked;
 renderWindowJob();
}
let shownDeletedProxies;
function renderWindowJob(){
 const job=model?.window_job;if(!job)return;
 const supportsParallelWindows = Array.isArray(model.reserved_profiles);
 const busy=job.running||(model.running&&!supportsParallelWindows),targets=windows.filter(w=>chosenWindows.has(w.id));
 const reserved = new Set(model.reserved_profiles || []);
 const selectedBusy = targets.some(w => reserved.has(w.id));
 $('windowSelection').textContent=`已选 ${targets.length} 项`;
 $('windowCreate').disabled=busy;$('windowSubmit').disabled=busy||(windowMode!=='create'&&selectedBusy);
 for(const id of ['windowConfigure','windowDetect','windowManualCheck','windowBrowse'])$(id).disabled=busy||selectedBusy||!targets.length;
 $('windowDelete').disabled=busy||selectedBusy||!targets.length||targets.some(w=>w.state!=='delete');
 document.querySelectorAll('.row-action').forEach(button => {
  const reservedWindow = reserved.has(button.closest('[data-profile-id]')?.dataset.profileId);
  button.disabled = busy || reservedWindow;
  button.title = reservedWindow ? '该窗口已被发布队列占用' : '';
 });
 let progress = '暂无进行中的窗口操作';
 if (model.running) progress = supportsParallelWindows
  ? '发布队列运行中，可操作未被占用的窗口。'
  : '发布队列运行中，重启新版发布台后可并行操作其他窗口。';
 if (selectedBusy) progress = '所选窗口包含发布队列占用的窗口，请取消勾选后再操作。';
 if (job.running) {
  progress = job.action === 'detect'
   ? `正在检测窗口 · 已完成 ${job.results.length}/${job.total} · 最多 ${job.workers} 个并行`
   : '正在处理窗口…';
 } else if (job.action === 'detect' && job.total) {
  progress = `检测已结束 · 已完成 ${job.results.length}/${job.total}`;
 }
 $('windowProgress').textContent = progress;
 $('windowSyncStatus').textContent = model.window_sync || '';
 $('windowResults').replaceChildren(...job.results.map(r=>el('p',(windows.find(w=>w.id===r.id)?.name||r.name||r.id||'窗口')+'：'+r.message)));
 if(!job.running&&job.action==='delete'&&job.deleted_proxies?.length&&shownDeletedProxies!==job.run_id){
  shownDeletedProxies=job.run_id;
  $('deletedProxyLines').value=job.deleted_proxies.join('\n');
  $('deletedProxyStatus').textContent='';
  $('deletedProxyDialog').showModal();
 }
 const browsing=job.running&&job.action==='browse';
 $('stopWindowBrowse').hidden=!browsing;
 if(browsing){
  const current=windows.find(window=>window.id===job.current);
  $('windowProgress').textContent=`正在养号 · 已处理 ${job.results.length}/${job.total}`+
   (current?` · #${current.seq} ${current.name}`:'');
 }else if(job.action==='browse'){
  $('windowProgress').textContent=`养号已结束 · 共 ${job.results.length} 个窗口`;
  $('stopWindowBrowse').disabled=false;
 }
 if(wasWindowRunning&&!job.running){wasWindowRunning=false;loadProfiles()}else wasWindowRunning=job.running;
}
$('copyDeletedProxies').onclick=async()=>{
 const lines=$('deletedProxyLines');
 try{
  await navigator.clipboard.writeText(lines.value);
  $('deletedProxyStatus').textContent='已复制全部代理。';
 }catch{
  lines.focus();
  lines.select();
  $('deletedProxyStatus').textContent='已选中全部代理，请按 Ctrl+C 复制。';
 }
};
function clearWindowForm(){$('windowTokens').value='';$('windowProxies').value=''}
$('openLoginExtractor').onclick=()=>$('loginExtractor').showModal();
$('loginCardFile').onchange=async()=>{
 const file=$('loginCardFile').files[0];
 if(file) $('loginCardText').value=await file.text();
};
$('extractLogins').onclick=async()=>{
 const button=$('extractLogins');
 button.disabled=true;
 try{
  const {logins}=await api('/api/windows/extract-logins',{text:$('loginCardText').value});
  if(!$('loginExtractor').open)return;
  $('windowTokens').value=logins;
  $('loginExtractor').close();
 }catch(e){$('loginExtractStatus').textContent=e.message}
 finally{button.disabled=false}
};
$('loginExtractor').addEventListener('close',()=>{
 $('loginCardText').value='';
 $('loginCardFile').value='';
 $('loginExtractStatus').textContent='';
});
function closeWindowForm(){$('windowsDialog').close();clearWindowForm()}
function syncWindowPlatform(){
 if(windowMode!=='create')return;
 const info=windowPlatformInfo[$('windowPlatform').value]||windowPlatformInfo.x;
 const showToken=info.allowsToken;
 $('tokensField').hidden=!showToken;
 $('windowTokens').disabled=!showToken;
 $('openLoginExtractor').disabled=!showToken;
 if(!showToken)$('windowTokens').value='';
 $('windowTargets').textContent=info.hint;
 $('windowFormHint').textContent=showToken
  ?'代理和 X 登录信息按行与新窗口名称顺序配对。用户名、密码和 2FA 保存在本机，token 用于窗口登录 X。'
  :'代理按行与新窗口名称顺序配对。当前平台不是推特，不会填入 X 登录信息（token）。';
}
function openWindowForm(mode){
 if(mode!=='create'&&!chosenWindows.size)return toast('请先选择窗口');
 windowMode=mode;$('windowForm').reset();
 $('windowFormTitle').textContent={create:'新建窗口',configure:'配置窗口',edit:'修改窗口'}[mode];
 $('namesField').hidden=mode!=='create';$('tokensField').hidden=mode==='edit';$('windowTokens').disabled=mode==='edit';$('openLoginExtractor').disabled=mode==='edit';$('remarkField').hidden=mode==='configure';$('driverFields').hidden=mode!=='create';syncDriverFields();
 const targets=windows.filter(w=>chosenWindows.has(w.id)).sort((a,b)=>a.seq-b.seq);
 if(mode==='create'){
  syncWindowPlatform();
 }else{
  $('windowTargets').textContent=`已选 ${targets.length} 个窗口：`+targets.map(w=>`#${w.seq} ${w.name}`).join('、');
  $('windowFormHint').textContent=mode==='configure'
   ?'选中窗口按序号升序，与代理、token 按行配对。用户名、密码和 2FA 保存在本机，token 用于窗口登录。修改代理或 token 会先关闭已打开的对应窗口。'
   :'修改代理会先关闭已打开的对应窗口。代理整项留空表示不修改。';
 }
 if(mode==='configure'){
  const note=el('p','同时填写代理和登录信息会按换号处理，先清空对应窗口的本地和云端浏览器数据，再保存新配置。');
  $('windowTargets').append(note);
 }
 $('windowSubmit').textContent=mode==='create'?'创建窗口':'保存配置';$('windowsDialog').showModal();
}
$('windowsClose').onclick=closeWindowForm;$('windowCancel').onclick=closeWindowForm;$('windowsDialog').addEventListener('close',clearWindowForm);
$('windowFilter').onchange=$('windowSearch').oninput=()=>{windowPage=1;chosenWindows.clear();renderWindows()};
$('windowsAll').onchange=()=>{for(const w of currentWindows())$('windowsAll').checked?chosenWindows.add(w.id):chosenWindows.delete(w.id);renderWindows()};
$('clearWindows').onclick=()=>{chosenWindows.clear();renderWindows()};
$('windowPageSize').onchange=e=>{
 windowPageSize=Number(e.target.value);
 windowPage=1;
 renderWindows();
};
$('windowPrev').onclick=()=>{windowPage--;renderWindows()};$('windowNext').onclick=()=>{windowPage++;renderWindows()};
async function windowAction(action){
 const targets=windows.filter(w=>chosenWindows.has(w.id)).sort((a,b)=>a.seq-b.seq);
 if(action==='delete'&&!confirm('确定删除这些比特浏览器窗口？窗口数据将被删除：\n'+targets.map(w=>'#'+w.seq+' '+w.name).join('\n')))return;
 $('windowSubmit').disabled=true;
 try{
  const platform=$('windowPlatform').value||'x';
  const sendTokens=action==='configure'||(action==='create'&&platform==='x');
  await api('/api/windows',{action,ids:action==='create'?[]:targets.map(w=>w.id),names:action==='create'?$('windowNames').value:'',proxies:['create','configure','edit'].includes(action)?$('windowProxies').value:'',tokens:sendTokens?$('windowTokens').value:'',remark:$('windowRemark').value,confirm:action==='delete',driver:$('windowDriver').value,platform:action==='create'?platform:'',language:$('windowLanguage').value,timezone:$('windowTimezone').value.trim()});
  closeWindowForm();wasWindowRunning=true;toast('窗口操作已开始，可在操作记录中查看结果');await refresh();await loadProfiles();
 }catch(e){toast(e.message)}finally{renderWindowJob()}
}
$('windowCreate').onclick=()=>openWindowForm('create');$('windowConfigure').onclick=()=>openWindowForm('configure');$('windowDetect').onclick=()=>windowAction('detect');$('windowDelete').onclick=()=>windowAction('delete');
$('windowForm').onsubmit=e=>{e.preventDefault();windowAction(windowMode)};
let manualCheckBusy=false;
let manualCheckTargets=[];
const manualCheckDialog=$('manualCheckDialog');

function openManualCheck(targets){
 if(manualCheckBusy||!targets.length)return;
 manualCheckTargets=targets;
 const single=targets.length===1;
 $('manualCheckTargets').textContent=`已选 ${targets.length} 个窗口：`+
  targets.map(window=>`#${window.seq} ${window.name||'未命名窗口'}`).join('、');
 $('manualCheckOpen').hidden=!single;
 $('manualCheckState').value=single?targets[0].state:'';
 $('manualCheckStatus').textContent='';
 manualCheckDialog.showModal();
}

async function submitManualCheck(action,id,name){
 if(manualCheckBusy)return;
 const state=$('manualCheckState').value;
 const status=$('manualCheckStatus');
 if(action==='confirm'&&!state){
  status.textContent='请选择要应用到所选窗口的状态。';
  return;
 }
 const results=manualCheckTargets.map(window=>({id:window.id,state}));
 if(action==='confirm'&&results.length>1&&model?.batch_manual_check!==true){
  status.textContent='当前服务版本不支持批量手动检测。请关闭旧版发布台服务，重新运行 start.cmd，再刷新页面。';
  return;
 }
 const controls=manualCheckDialog.querySelectorAll('button,select');
 manualCheckBusy=true;
 controls.forEach(control=>control.disabled=true);
 status.textContent=action==='open'?`正在打开 ${name}…`:'正在保存…';
 try{
  const payload=action==='open'?{id,action}:results.length===1
   ?{...results[0],action,confirmed:true}
   :{action,results,confirmed:true};
  await api('/api/windows/manual-check',payload);
  if(action==='open'){
   status.textContent=`${name} 已打开。检查后请返回这里选择结果。`;
  }else{
   manualCheckDialog.close();
   toast(`已保存 ${results.length} 个窗口的手动检测结果`);
   await loadProfiles();
  }
 }catch(e){status.textContent=e.message}
 finally{
  manualCheckBusy=false;
  controls.forEach(control=>control.disabled=false);
 }
}
manualCheckDialog.addEventListener('cancel',event=>{if(manualCheckBusy)event.preventDefault()});
$('windowManualCheck').onclick=()=>openManualCheck(
 windows.filter(window=>chosenWindows.has(window.id)).sort((a,b)=>a.seq-b.seq)
);
$('manualCheckOpen').onclick=()=>submitManualCheck('open',manualCheckTargets[0].id,manualCheckTargets[0].name);
$('manualCheckConfirm').onclick=()=>submitManualCheck('confirm');
const browseDialog=$('windowBrowseDialog');
let browseTargets=[];
$('windowBrowse').onclick=()=>{
 browseTargets=windows.filter(window=>chosenWindows.has(window.id)).map(window=>window.id);
 if(!browseTargets.length)return;
 $('windowBrowseTargets').textContent=`已选 ${browseTargets.length} 个窗口`;
 $('windowBrowseStatus').textContent='';
 browseDialog.showModal();
};
$('cancelWindowBrowse').onclick=()=>browseDialog.close();
$('windowBrowseForm').onsubmit=async event=>{
 event.preventDefault();
 $('startWindowBrowse').disabled=true;
 try{
  await api('/api/windows',{action:'browse',ids:browseTargets,minutes:$('windowBrowseMinutes').valueAsNumber});
  browseDialog.close();
  await refresh();
 }catch(error){$('windowBrowseStatus').textContent=error.message}
 finally{$('startWindowBrowse').disabled=false}
};
$('stopWindowBrowse').onclick=async()=>{
 $('stopWindowBrowse').disabled=true;
 try{
  await api('/api/windows/browse/stop');
  toast('已请求停止养号');
  await refresh();
 }catch(error){$('stopWindowBrowse').disabled=false;toast(error.message)}
};
// 初始页面在文件末尾统一展示（需等待热点模块变量初始化）。

const credentialDialog = $('credentialTransfer');
const credentialEncoder = new TextEncoder();
const credentialDecoder = new TextDecoder();

function bytesToHex(bytes) {
 return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}

function hexToBytes(hex, length) {
 if (typeof hex !== 'string' || hex.length !== length * 2 || !/^[a-f0-9]+$/i.test(hex)) {
  throw Error('加密文件格式无效。');
 }
 return Uint8Array.from(hex.match(/../g), pair => parseInt(pair, 16));
}

async function credentialKey(passphrase, salt) {
 const material = await crypto.subtle.importKey('raw', credentialEncoder.encode(passphrase), 'PBKDF2', false, ['deriveKey']);
 return crypto.subtle.deriveKey({name:'PBKDF2', salt, iterations:600000, hash:'SHA-256'},
  material, {name:'AES-GCM', length:256}, false, ['encrypt','decrypt']);
}

async function exportWindowCredentials(passphrase) {
 const {records} = await api('/api/windows/credentials/export');
 if (!Object.keys(records).length) throw Error('当前电脑没有已保存的窗口凭据。');
 const plaintext = credentialEncoder.encode(JSON.stringify({records}));
 if (plaintext.length > 1000000) throw Error('窗口凭据文件过大。');
 const salt = crypto.getRandomValues(new Uint8Array(16));
 const iv = crypto.getRandomValues(new Uint8Array(12));
 const key = await credentialKey(passphrase, salt);
 const data = await crypto.subtle.encrypt({name:'AES-GCM', iv}, key, plaintext);
 const payload = {version:1, salt:bytesToHex(salt), iv:bytesToHex(iv), data:bytesToHex(new Uint8Array(data))};
 const link = el('a');
 link.download = 'bit-publisher-credentials.json';
 link.href = URL.createObjectURL(new Blob([JSON.stringify(payload)], {type:'application/json'}));
 link.click();
 setTimeout(() => URL.revokeObjectURL(link.href), 1000);
 return '已导出加密文件。请在另一台电脑输入同一口令导入。';
}

async function importWindowCredentials(passphrase) {
 const file = $('credentialFile').files[0];
 if (!file || file.size > 2010000) throw Error('请选择有效的加密文件。');
 const payload = JSON.parse(await file.text());
 if (payload?.version !== 1 || typeof payload.data !== 'string' || payload.data.length > 2000032) {
  throw Error('不支持的凭据文件格式。');
 }
 const salt = hexToBytes(payload.salt, 16);
 const iv = hexToBytes(payload.iv, 12);
 const data = hexToBytes(payload.data, payload.data.length / 2);
 const key = await credentialKey(passphrase, salt);
 let plaintext;
 try {
  plaintext = await crypto.subtle.decrypt({name:'AES-GCM', iv}, key, data);
 } catch {
  throw Error('口令错误或加密文件已损坏。');
 }
 const result = await api('/api/windows/credentials/import', JSON.parse(credentialDecoder.decode(plaintext)));
 await loadProfiles();
 return `已补齐 ${result.imported} 个窗口，${result.existing} 个无需补齐，${result.missing} 个在本机未找到。`;
}

async function transferCredentials(action) {
 const passphrase = $('credentialPassphrase').value;
 const status = $('credentialStatus');
 if (passphrase.length < 12) {
  status.textContent = '请输入至少 12 个字符的口令。';
  return;
 }
 $('exportCredentials').disabled = $('importCredentials').disabled = true;
 status.textContent = '处理中…';
 try {
  status.textContent = await action(passphrase);
 } catch (error) {
  status.textContent = error instanceof SyntaxError ? '加密文件格式无效。' : error.message;
 } finally {
  $('credentialPassphrase').value = '';
  $('exportCredentials').disabled = $('importCredentials').disabled = false;
 }
}
$('openCredentialTransfer').onclick = () => {
 $('credentialStatus').textContent = '';
 credentialDialog.showModal();
};
$('exportCredentials').onclick = () => transferCredentials(exportWindowCredentials);
$('importCredentials').onclick = () => transferCredentials(importWindowCredentials);
credentialDialog.addEventListener('close', () => {
 $('credentialPassphrase').value = '';
 $('credentialFile').value = '';
});

const biliDialog=$('biliDialog');
let biliPlan=null;
function resetBili(){
 biliPlan=null;
 $('biliRows').replaceChildren();
 $('biliSubmit').disabled=true;
 $('biliStatus').textContent='';
}
function biliInput(){
 return {
  profiles:[...$('biliProfiles').querySelectorAll('input:checked')].map(box=>box.value),
  folder:$('biliFolder').value,cover_folder:$('biliCoverFolder').value,title_file:$('biliTitleFile').value,tags:$('biliTags').value,
  statement:$('biliStatement').value,category:$('biliCategory').value.trim(),description:$('biliDescription').value,
  source:$('biliStatement').value==='内容为转载'?$('biliSource').value:'',
 };
}
for(const name of '影视 娱乐 音乐 舞蹈 动画 绘画 鬼畜 游戏 资讯 知识 人工智能 科技数码 汽车 时尚美妆 家装房产 户外潮流 健身 体育运动 手工 美食 小剧场 旅游出行 三农 动物 亲子 健康 情感 vlog 生活兴趣 生活经验'.split(' ')){
 const option=el('option');option.value=name;$('biliCategories').append(option);
}
$('biliOpen').onclick=()=>{
 if(model?.bili_batch_options!==true){toast('请重启发布台服务，然后刷新页面以使用新版 B 站投稿。');return}
 resetBili();
 const list=$('biliProfiles');
 list.replaceChildren();
 for(const w of [...windows].sort((a,b)=>a.seq-b.seq)){
  const label=el('label'),box=el('input');
  box.type='checkbox';box.value=w.id;
  label.append(box,document.createTextNode(' #'+w.seq+' · '+w.name));list.append(label);
 }
 $('biliAll').checked=false;
 $('biliAll').indeterminate=false;
 biliDialog.showModal();
};
$('biliClose').onclick=()=>biliDialog.close();
for(const id of ['biliTags','biliCategory','biliSource','biliDescription'])$(id).oninput=resetBili;
$('biliStatement').onchange=()=>{
 $('biliSourceLabel').hidden=$('biliStatement').value!=='内容为转载';
 resetBili();
};
$('biliProfiles').onchange=()=>{
 const boxes=$('biliProfiles').querySelectorAll('input');
 const count=biliInput().profiles.length;
 $('biliAll').checked=count>0&&count===boxes.length;
 $('biliAll').indeterminate=count>0&&count<boxes.length;
 resetBili();
};
$('biliAll').onchange=()=>{
 for(const box of $('biliProfiles').querySelectorAll('input'))box.checked=$('biliAll').checked;
 resetBili();
};
async function pickBiliPath(kind, field){
 try{
  const {path}=await api('/api/batch/pick',{kind});
  if(path){
   resetBili();$(field).value=path;
   $('biliClearTitles').hidden=!$('biliTitleFile').value;
   $('biliClearCovers').hidden=!$('biliCoverFolder').value;
  }
 }catch(error){$('biliStatus').textContent=error.message}
}
$('biliPick').onclick=()=>pickBiliPath('folder','biliFolder');
$('biliPickCovers').onclick=()=>pickBiliPath('cover_folder','biliCoverFolder');
$('biliClearCovers').onclick=()=>{
 $('biliCoverFolder').value='';$('biliClearCovers').hidden=true;resetBili();
};
$('biliPickTitles').onclick=()=>pickBiliPath('title_file','biliTitleFile');
$('biliClearTitles').onclick=()=>{
 $('biliTitleFile').value='';$('biliClearTitles').hidden=true;resetBili();
};
$('biliPreview').onclick=async()=>{
 resetBili();
 const input=biliInput();
 if(input.cover_folder&&model?.bili_cover_folder!==true){
  $('biliStatus').textContent='请重启发布台服务并刷新页面，以使用自定义封面。';return;
 }
 $('biliPreview').disabled=true;
 try{
  const result=await api('/api/bili/preview',input);
  if(JSON.stringify(input)!==JSON.stringify(biliInput()))return;
  biliPlan={...result,input};
  for(const row of result.rows){
   const label=el('label',`#${row.seq} · ${row.profile_name} ← ${row.filename}`), title=el('input');
   label.append(el('small',row.cover_name?'封面 · '+row.cover_name:'B 站默认封面'));
   title.value=row.text;title.maxLength=80;label.append(title);$('biliRows').append(label);
  }
  if(pendingBiliTitles.length){
   const inputs=[...$('biliRows').querySelectorAll('input')];
   inputs.forEach((input,i)=>{if(pendingBiliTitles[i])input.value=pendingBiliTitles[i]});
   $('biliStatus').textContent=`共 ${result.rows.length} 个视频，已按顺序带入 ${Math.min(inputs.length,pendingBiliTitles.length)} 条热点标题，请核对。`;
   pendingBiliTitles=[];
  }else{
   $('biliStatus').textContent='共 '+result.rows.length+' 个视频，请核对视频、封面和标题。';
  }
  $('biliSubmit').disabled=false;
 }catch(error){$('biliStatus').textContent=error.message}
 finally{$('biliPreview').disabled=false}
};
$('biliSubmit').onclick=async()=>{
 if(!biliPlan)return;
 const input=biliPlan.input;
 const titles=[...$('biliRows').querySelectorAll('input')].map(e=>e.value);
 const controls=biliDialog.querySelectorAll('button,input,select,textarea');
 controls.forEach(e=>e.disabled=true);
 try{
  const result=await api('/api/bili/create',{...input,signature:biliPlan.signature,titles});
  biliDialog.close();resetBili();toast(result.message);await refresh();
 }catch(error){$('biliStatus').textContent=error.message}
 finally{controls.forEach(e=>e.disabled=false);$('biliSubmit').disabled=!biliPlan}
};

let savingSettings=false,settingsFormFilled=false;
const paceLabels={standard:'标准拟人',fast:'快速拟人'};
function renderSettings(){
 const settings=model?.settings;
 if(settings&&!settingsFormFilled&&!$('settingsPage').hidden)fillSettingsForm();
 if(settings){
  $('paceSummary').textContent=`${paceLabels[settings.humanize_pace]||'标准拟人'} · 任务间冷却${settings.queue_cooldown?'开':'关'} · X 发前轻浏览${settings.x_pre_browse?'开':'关'}`;
 }
 const activity=model?.activity;
 if(activity&&activity.id===null){
  const seconds=Math.max(0,Math.floor(Date.now()/1000-activity.since));
  const elapsed=seconds<60?`${seconds} 秒`:`${Math.floor(seconds/60)} 分 ${seconds%60} 秒`;
  $('queueActivity').textContent=`${activity.label} · 已等待 ${elapsed}`;
 }else{
  $('queueActivity').textContent='';
 }
 renderHotJob();
 renderHotBadge();
}

function fillPaceFields(settings){
 $('humanizePace').value=settings.humanize_pace||'standard';
 $('queueCooldown').checked=settings.queue_cooldown!==false;
 $('xPreBrowse').checked=settings.x_pre_browse!==false;
}

function fillSettingsForm(){
 const s=model?.settings;
 if(!s)return;
 settingsFormFilled=true;
 fillPaceFields(s);
 $('chromePath').value=s.chrome_path||'';
 $('hotAuto').checked=!!s.hotspot_auto;
 $('hotInterval').value=s.hotspot_interval||60;
 renderHotProfileOptions(s.hotspot_profile||'');
 $('hotListWeibo').checked=!!s.hotspot_hotlists?.weibo;
 $('hotListDouyin').checked=!!s.hotspot_hotlists?.douyin;
 $('hotListBili').checked=s.hotspot_hotlists?.bilibili!==false;
 $('hotListX').checked=!!s.hotspot_hotlists?.x;
 $('hotXRegion').value=s.hotspot_x_region||'';
 $('hotProxy').value=s.hotspot_http_proxy||'';
 $('hotUseWindowProxy').checked=s.hotspot_use_window_proxy!==false;
 $('hotKeywords').value=Object.entries(s.hotspot_keywords||{}).map(([name,words])=>`${name}：${words.join(',')}`).join('\n');
 $('hotExcludeKeywords').value=(s.hotspot_exclude_keywords||[]).join(',');
 $('hotKeepUnmatched').checked=!!s.hotspot_keep_unmatched;
}

async function patchSettings(patch,okText,statusId){
 if(savingSettings)return false;
 savingSettings=true;
 const report=text=>statusId?($(statusId).textContent=text):toast(text);
 try{
  const {settings}=await api('/api/settings',patch);
  model.settings=settings;
  renderSettings();
  report(okText);
  return true;
 }catch(error){
  report(error.message);
  return false;
 }finally{
  savingSettings=false;
 }
}

async function savePaceSettings(){
 const ok=await patchSettings({
  humanize_pace:$('humanizePace').value,
  queue_cooldown:$('queueCooldown').checked,
  x_pre_browse:$('xPreBrowse').checked,
 },`已更新拟人策略：${paceLabels[$('humanizePace').value]}`);
 if(!ok&&model?.settings)fillPaceFields(model.settings);
}
$('humanizePace').onchange=savePaceSettings;
$('queueCooldown').onchange=savePaceSettings;
$('xPreBrowse').onchange=savePaceSettings;
$('paceEdit').onclick=()=>showPage('settings');

function renderPresetSelects(){
 const list=Array.isArray(model?.presets)?model.presets:[];
 for(const [platform,selectId,delId] of [['bilibili','biliPresetSelect','biliPresetDelete'],['x','xPresetSelect','xPresetDelete']]){
  const select=$(selectId);
  const current=select.value;
  const items=list.filter(item=>item.platform===platform);
  select.replaceChildren(new Option('载入已保存预设…',''));
  for(const item of items){
   select.append(new Option(item.name,item.id));
  }
  if(items.some(item=>item.id===current))select.value=current;
  $(delId).disabled=!select.value;
 }
}

function findPreset(id){
 return (model?.presets||[]).find(item=>item.id===id)||null;
}

$('biliPresetSelect').onchange=()=>{
 const id=$('biliPresetSelect').value;
 $('biliPresetDelete').disabled=!id;
 const preset=findPreset(id);
 if(!preset)return;
 const data=preset.data||{};
 $('biliStatement').value=data.statement||'';
 $('biliSourceLabel').hidden=$('biliStatement').value!=='内容为转载';
 $('biliCategory').value=data.category||'';
 $('biliSource').value=data.source||'';
 $('biliTags').value=data.tags||'';
 $('biliDescription').value=data.description||'';
 $('biliFolder').value=data.folder||'';
 $('biliCoverFolder').value=data.cover_folder||'';
 $('biliTitleFile').value=data.title_file||'';
 $('biliClearCovers').hidden=!$('biliCoverFolder').value;
 $('biliClearTitles').hidden=!$('biliTitleFile').value;
 resetBili();
 $('biliStatus').textContent=`已载入预设「${preset.name}」，请选择窗口后点击预览。`;
};

$('biliPresetSave').onclick=async()=>{
 const current=findPreset($('biliPresetSelect').value);
 const name=prompt('请输入该 B 站发布预设的名称（同名将更新）：',current?.name||'');
 if(!name||!name.trim())return;
 try{
  const result=await api('/api/presets/save',{
   platform:'bilibili',
   name:name.trim(),
   data:{
    statement:$('biliStatement').value,
    category:$('biliCategory').value.trim(),
    source:$('biliSource').value,
    tags:$('biliTags').value,
    description:$('biliDescription').value,
    folder:$('biliFolder').value,
    cover_folder:$('biliCoverFolder').value,
    title_file:$('biliTitleFile').value,
   },
  });
  model.presets=result.presets;
  renderPresetSelects();
  $('biliPresetSelect').value=result.preset.id;
  $('biliPresetDelete').disabled=false;
  toast(`已保存 B 站预设「${result.preset.name}」`);
 }catch(error){
  $('biliStatus').textContent=error.message;
 }
};

$('biliPresetDelete').onclick=async()=>{
 const preset=findPreset($('biliPresetSelect').value);
 if(!preset||!confirm(`删除预设「${preset.name}」？`))return;
 try{
  const result=await api('/api/presets/delete',{id:preset.id});
  model.presets=result.presets;
  $('biliPresetSelect').value='';
  renderPresetSelects();
  toast(`已删除预设「${preset.name}」`);
 }catch(error){
  $('biliStatus').textContent=error.message;
 }
};

$('xPresetSelect').onchange=()=>{
 const id=$('xPresetSelect').value;
 $('xPresetDelete').disabled=!id;
 const preset=findPreset(id);
 if(!preset)return;
 const data=preset.data||{};
 const mode=data.mode==='text'?'text':'video';
 $('batchMode').value=mode;
 $('batchVideoPicker').hidden=mode==='text';
 $('batchTextOnly').hidden=mode!=='text';
 $('batchFolder').value=data.folder||'';
 $('batchTexts').value=data.text_file||'';
 $('batchTemplate').value=data.template||'';
 $('batchPastedText').value=data.pasted_text||'';
 batchGenerated='';
 $('batchCaptionStatus').textContent='';
 invalidateBatch();
 $('batchInfo').textContent=`已载入预设「${preset.name}」，请勾选窗口后预览。`;
};

$('xPresetSave').onclick=async()=>{
 const current=findPreset($('xPresetSelect').value);
 const name=prompt('请输入该 X 批量发布预设的名称（同名将更新）：',current?.name||'');
 if(!name||!name.trim())return;
 try{
  const result=await api('/api/presets/save',{
   platform:'x',
   name:name.trim(),
   data:{
    mode:$('batchMode').value,
    folder:$('batchFolder').value,
    text_file:$('batchTexts').value,
    template:$('batchTemplate').value,
    pasted_text:$('batchPastedText').value,
   },
  });
  model.presets=result.presets;
  renderPresetSelects();
  $('xPresetSelect').value=result.preset.id;
  $('xPresetDelete').disabled=false;
  toast(`已保存 X 预设「${result.preset.name}」`);
 }catch(error){
  $('batchInfo').textContent=error.message;
 }
};

$('xPresetDelete').onclick=async()=>{
 const preset=findPreset($('xPresetSelect').value);
 if(!preset||!confirm(`删除预设「${preset.name}」？`))return;
 try{
  const result=await api('/api/presets/delete',{id:preset.id});
  model.presets=result.presets;
  $('xPresetSelect').value='';
  renderPresetSelects();
  toast(`已删除预设「${preset.name}」`);
 }catch(error){
  $('batchInfo').textContent=error.message;
 }
};


/* ---------- 窗口与环境：双驱动 ---------- */
function renderConnection(data){
 const status=data.drivers||{};
 const local=windows.filter(w=>w.driver==='local_chrome').length;
 const bitCount=windows.length-local;
 const bitOffline=status.bit_online===false;
 $('connectionTitle').textContent=bitOffline?(local?'自建 Chrome 可用 · 比特浏览器未连接':'比特浏览器未连接'):'浏览器环境已连接';
 $('connectionText').textContent=`比特浏览器 ${bitOffline?'离线':bitCount+' 个'} · 自建 Chrome ${local} 个`;
 $('dot').classList.toggle('on',!bitOffline||local>0);
}
function syncDriverFields(){
 $('localFields').hidden=$('windowDriver').value!=='local_chrome';
}
$('windowDriver').onchange=syncDriverFields;
$('windowPlatform').onchange=syncWindowPlatform;
$('windowDriverFilter').onchange=()=>{windowPage=1;chosenWindows.clear();renderWindows()};
async function checkProxyIp(w,button){
 const label=button.textContent;
 button.disabled=true;
 button.textContent='检测中…';
 try{
  const {ip}=await api('/api/windows/proxy-check',{id:w.id});
  toast(`${w.name||'#'+w.seq} 的代理出口 IP：${ip}`);
 }catch(error){toast(error.message)}
 finally{button.disabled=false;button.textContent=label}
}

/* ---------- 策略与设置 ---------- */
function renderHotProfileOptions(preferred){
 const select=$('hotProfile');
 const current=preferred!==undefined?preferred:(select.value||model?.settings?.hotspot_profile||'');
 select.replaceChildren(new Option('未设置（仅执行免登录热榜和微博接口）',''));
 for(const w of [...windows].sort((a,b)=>a.seq-b.seq)){
  const tag=w.window_platform==='collector'?' · 采集窗口':'';
  select.append(new Option(`#${w.seq} · ${w.name||'未命名窗口'}（${w.driver==='local_chrome'?'自建 Chrome':'比特浏览器'}${tag}）`,w.id));
 }
 if(current&&![...select.options].some(option=>option.value===current)){
  select.append(new Option(`已设置的窗口（当前未找到）`,current));
 }
 select.value=current;
}
function parseKeywords(text){
 const result={};
 for(const raw of text.split('\n')){
  const line=raw.trim();
  if(!line)continue;
  const match=line.match(/^([^:：]+)[:：](.*)$/);
  if(!match)throw Error(`分类关键词格式有误：「${line}」，应为「分类名：词1,词2」。`);
  const words=match[2].split(/[,，、\s]+/).map(word=>word.trim()).filter(Boolean);
  result[match[1].trim()]=words;
 }
 if(!Object.keys(result).length)throw Error('请至少保留一个热点分类。');
 return result;
}
$('chromeDetect').onclick=async()=>{
 $('chromeStatus').textContent='正在检测…';
 try{
  const {path}=await api('/api/chrome/detect',{});
  $('chromeStatus').textContent='已找到 Chrome：'+path;
 }catch(error){$('chromeStatus').textContent=error.message}
};
$('chromeSave').onclick=()=>patchSettings({chrome_path:$('chromePath').value.trim()},'Chrome 路径已保存。','chromeStatus');
$('hotSettingsSave').onclick=async()=>{
 let keywords;
 try{keywords=parseKeywords($('hotKeywords').value)}catch(error){$('hotSettingsStatus').textContent=error.message;return}
 const exclude=$('hotExcludeKeywords').value.split(/[,，、\s]+/).map(word=>word.trim()).filter(Boolean);
 const interval=$('hotInterval').valueAsNumber;
 const ok=await patchSettings({
  hotspot_auto:$('hotAuto').checked,
  hotspot_interval:Number.isInteger(interval)?interval:60,
  hotspot_profile:$('hotProfile').value,
  hotspot_http_proxy:$('hotProxy').value.trim(),
  hotspot_use_window_proxy:$('hotUseWindowProxy').checked,
  hotspot_hotlists:{weibo:$('hotListWeibo').checked,douyin:$('hotListDouyin').checked,bilibili:$('hotListBili').checked,x:$('hotListX').checked},
  hotspot_x_region:$('hotXRegion').value,
  hotspot_keywords:keywords,
  hotspot_exclude_keywords:exclude,
  hotspot_keep_unmatched:$('hotKeepUnmatched').checked,
 },'采集设置已保存。','hotSettingsStatus');
 if(ok)renderHotspots();
};
$('settingsCredentialTransfer').onclick=()=>$('openCredentialTransfer').click();

/* ---------- 热点雷达 ---------- */
let hotItems=[],hotRules=[],hotSelected=new Set(),hotCategory='all',pendingBiliTitles=[],hotLastFinished=null,hotLoading=false;
let hotSubView='feed',benchItems=[],expandItems=[],expandSelected=new Set(),activeCommentItem=null;
const hotStatusLabels={new:'新发现',collecting:'找资源中',ready:'素材就绪',published:'已发布',ignored:'已忽略'};
const hotPlatformLabels={x:'X',douyin:'抖音',weibo:'微博',bilibili:'B站',web:'全网'};
const hotSourceLabels={hotlist:'免登录热榜',keyword:'关键词',account:'对标博主',list:'X 列表'};
const hotModeLabels={keyword:'关键词',account:'对标博主',list:'X 列表'};
const ruleDurationLabels={'':'不限',under_1m:'1分钟内','1m_5m':'1-5分钟',over_5m:'5分钟以上'};
function fmtNum(value){
 const n=Number(value)||0;
 if(n>=1e8)return (n/1e8).toFixed(1)+'亿';
 if(n>=1e4)return (n/1e4).toFixed(1)+'万';
 return String(n);
}
function fmtTime(ts){
 return ts?new Date(ts*1000).toLocaleString('zh-CN',{hour12:false,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'';
}
function setHotSubView(name){
 hotSubView=name;
 $('hotFeedSection').hidden=name!=='feed';
 $('hotBenchmarksSection').hidden=name!=='benchmarks';
 $('hotExpandSection').hidden=name!=='expand';
 $('hotViewFeed').classList.toggle('active',name==='feed');
 $('hotViewBenchmarks').classList.toggle('active',name==='benchmarks');
 $('hotViewExpand').classList.toggle('active',name==='expand');
 if(name==='benchmarks')loadBenchmarks();
 if(name==='expand'){
  const cats=hotCategories();
  if(cats.length&&!$('expandRuleCategory').value)$('expandRuleCategory').value=cats[0];
 }
}
$('hotViewFeed').onclick=()=>setHotSubView('feed');
$('hotViewBenchmarks').onclick=()=>setHotSubView('benchmarks');
$('hotViewExpand').onclick=()=>setHotSubView('expand');

async function loadHotspots(){
 if(hotLoading)return;
 hotLoading=true;
 try{
  const response=await fetch('/api/hotspots');
  const data=await response.json();
  if(!response.ok)throw Error(data.error||'读取热点失败');
  hotItems=data.items;
  hotRules=data.rules;
  renderHotspots();
  renderHotRules();
  if(hotSubView==='benchmarks')loadBenchmarks();
 }catch(error){toast(error.message)}
 finally{hotLoading=false}
}
function hotCategories(){
 const keys=Object.keys(model?.settings?.hotspot_keywords||{});
 const extra=[...new Set(hotItems.map(item=>item.category))].filter(name=>!keys.includes(name));
 return [...keys,...extra];
}
function hotMatches(item,ignoreCategory){
 const status=$('hotStatus').value;
 if(status==='active'&&!['new','collecting','ready'].includes(item.status))return false;
 if(!['active','all'].includes(status)&&item.status!==status)return false;
 if($('hotPlatform').value!=='all'&&item.platform!==$('hotPlatform').value)return false;
 if($('hotVideoOnly').checked&&!item.has_video)return false;
 if($('hotSignalOnly').checked&&!(item.signals?.length||item.comment_insight?.demand_count>0))return false;
 if(!ignoreCategory&&hotCategory!=='all'&&item.category!==hotCategory)return false;
 const query=$('hotSearch').value.trim().toLowerCase();
 return !query||[item.title,item.content,item.author,item.resource_note,item.matched,...(item.signals||[])].join(' ').toLowerCase().includes(query);
}
function hotScore(item){
 const base=item.source==='hotlist'?(item.heat||0):(item.likes+item.comments*2+(item.collects||0)*2+item.shares*3+Math.floor((item.views||0)/100));
 const boost=(item.cross_platforms?.length||0)*500000;
 return base+boost;
}
function resourceScore(item){
 const sig=(item.signals?.length||0)*20000;
 const demand=(item.comment_insight?.demand_count||0)*15000;
 const cross=(item.cross_platforms?.length||0)*40000;
 const engage=(item.collects||0)*6+(item.shares||0)*4+(item.likes||0)+(item.has_video?5000:0);
 return sig+demand+cross+engage;
}
function filteredHot(){
 const list=hotItems.filter(item=>hotMatches(item,false));
 const sort=$('hotSort').value;
 if(sort==='resource')list.sort((a,b)=>resourceScore(b)-resourceScore(a));
 else if(sort==='hot')list.sort((a,b)=>hotScore(b)-hotScore(a));
 else if(sort==='likes')list.sort((a,b)=>(b.likes||0)-(a.likes||0));
 return list;
}
function renderHotSelection(list){
 $('hotSelection').textContent=`已选 ${hotSelected.size} 项`;
 $('hotAll').checked=list.length>0&&list.every(item=>hotSelected.has(item.id));
 $('hotAll').indeterminate=hotSelected.size>0&&!$('hotAll').checked;
}
function monitorTargetFor(platform,author,authorUrl){
 const url=String(authorUrl||'').trim(),name=String(author||'').trim();
 if(platform==='x'){
  const m=(url||name).match(/(?:(?:x|twitter)\.com\/|^@)([A-Za-z0-9_]{1,15})(?:$|[/?#])/);
  return m&&!['i','home','search','explore'].includes(m[1].toLowerCase())?'@'+m[1]:'';
 }
 if(platform==='douyin'){
  const m=url.match(/(MS4wLj[A-Za-z0-9_-]{10,200})/);
  return m?'https://www.douyin.com/user/'+m[1]:'';
 }
 if(platform==='bilibili'){
  const m=url.match(/space\.bilibili\.com\/(\d{1,16})/);
  return m?m[1]:'';
 }
 if(platform==='weibo'){
  const m=url.match(/weibo\.com\/(?:u\/)?(\d{5,12})/);
  return m?m[1]:'';
 }
 return '';
}
async function quickAddAccountRule(platform,target,category,button){
 if(!target)return toast('该条目未采集到可监控的博主主页标识。');
 if(button)button.disabled=true;
 try{
  const result=await api('/api/hotspots/rules/save',{
   platform,mode:'account',target,category:category||'漫剧',min_likes:0,enabled:true,
   options:{video_only:platform!=='weibo',sort:'latest',days:0,lang:platform==='x'?'zh':'',max_items:30,duration:''},
  });
  hotRules=result.rules;
  renderHotRules();
  toast(`已将 ${target} 加入「${category||'漫剧'}」对标监控`);
  if(hotSubView==='benchmarks')loadBenchmarks();
 }catch(error){
  toast(error.message);
  if(button)button.disabled=false;
 }
}
function renderHotspots(){
 const tabs=$('hotCategoryTabs');
 tabs.replaceChildren();
 const base=hotItems.filter(item=>hotMatches(item,true));
 const categories=hotCategories();
 if(hotCategory!=='all'&&!categories.includes(hotCategory))hotCategory='all';
 $('hotCollectTrack').hidden=hotCategory==='all';
 $('hotCollectTrack').textContent=`仅采「${hotCategory}」`;
 for(const name of ['all',...categories]){
  const count=name==='all'?base.length:base.filter(item=>item.category===name).length;
  const button=el('button',name==='all'?'全部':name);
  button.type='button';
  button.className=hotCategory===name?'active':'';
  button.append(el('span',String(count),'tab-count'));
  button.onclick=()=>{hotCategory=name;hotSelected.clear();renderHotspots()};
  tabs.append(button);
 }
 // 同步对标筛选赛道下拉框
 const benchCat=$('benchCategory');
 const prevBenchCat=benchCat.value;
 benchCat.replaceChildren(new Option('全部赛道','all'),...categories.map(name=>new Option(name,name)));
 if(['all',...categories].includes(prevBenchCat))benchCat.value=prevBenchCat;

 const list=filteredHot();
 const valid=new Set(list.map(item=>item.id));
 hotSelected=new Set([...hotSelected].filter(id=>valid.has(id)));
 $('hotCount').textContent=`${list.length} 条`+(list.length>500?'（显示前 500 条）':'');
 $('hotEmpty').hidden=list.length>0;
 renderHotSelection(list);
 const rows=$('hotRows');
 rows.replaceChildren();
 for(const item of list.slice(0,500)){
  const tr=el('tr');
  const checkCell=el('td'),check=el('input');
  check.type='checkbox';
  check.checked=hotSelected.has(item.id);
  check.setAttribute('aria-label','选择热点 '+item.title);
  check.onchange=()=>{check.checked?hotSelected.add(item.id):hotSelected.delete(item.id);renderHotSelection(list)};
  checkCell.append(check);
  const source=el('td');
  source.append(el('span',hotPlatformLabels[item.platform]||item.platform,'hot-platform '+item.platform),el('div',hotSourceLabels[item.source]||item.source,'meta'));
  if(item.author){
   const aRow=el('div',null,'author-row');
   if(item.author_url){
    const aLink=el('a',item.author,'author-link');
    aLink.href=item.author_url;aLink.target='_blank';aLink.rel='noopener noreferrer';
    aRow.append(aLink);
   }else{
    aRow.append(el('div',item.author,'meta'));
   }
   const target=monitorTargetFor(item.platform,item.author,item.author_url);
   if(target&&item.source!=='hotlist'){
    const followBtn=el('button','+对标','mini-action');
    followBtn.type='button';
    followBtn.onclick=()=>quickAddAccountRule(item.platform,target,item.category,followBtn);
    aRow.append(followBtn);
   }
   source.append(aRow);
  }
  const content=el('td');
  const wrap=el('div',null,'hot-item-wrap');
  if(item.cover_url){
   const thumbBox=el('div',null,'hot-thumb-box');
   const img=el('img');
   img.src=item.cover_url;img.alt='';img.loading='lazy';img.referrerPolicy='no-referrer';
   img.onerror=()=>thumbBox.remove();
   thumbBox.append(img);
   if(item.duration)thumbBox.append(el('span',item.duration,'hot-dur'));
   wrap.append(thumbBox);
  }
  const body=el('div',null,'hot-item-body');
  const link=el('a',item.title||'（无标题）','hot-title');
  link.href=item.url;link.target='_blank';link.rel='noopener noreferrer';
  body.append(link);
  const badges=el('div',null,'hot-badges');
  if(item.cross_platforms?.length){
   const names=item.cross_platforms.map(p=>hotPlatformLabels[p]||p).join('/');
   badges.append(el('span',`跨平台共振 · ${names}`,'resonance-tag'));
  }
  for(const sig of item.signals||[]){
   badges.append(el('span',sig,'signal-tag'));
  }
  if(item.comment_insight?.summary){
   const dBtn=el('button',item.comment_insight.summary,'demand-tag'+(item.comment_insight.level==='强需求'?' strong':''));
   dBtn.type='button';
   dBtn.onclick=()=>openCommentsDialog(item,false);
   badges.append(dBtn);
  }
  if(badges.childNodes.length)body.append(badges);
  if(item.content&&item.content!==item.title)body.append(el('div',item.content,'hot-content'));
  body.append(el('div',[item.published_at?'发布 '+item.published_at:'','采集 '+fmtTime(item.first_seen),item.has_video?'含视频':'',(!item.cover_url&&item.duration)?'时长 '+item.duration:''].filter(Boolean).join(' · '),'meta'));
  const q=(item.title||item.content||'').replace(/[#【】[\]]/g,' ').trim().slice(0,32);
  const quick=el('div',null,'hot-quick-links');
  if(q){
   for(const [label,href] of [
    ['搜网盘','https://www.bing.com/search?q='+encodeURIComponent(q+' 网盘 夸克 百度')],
    ['搜B站','https://search.bilibili.com/all?keyword='+encodeURIComponent(q)],
    ['搜抖音','https://www.douyin.com/search/'+encodeURIComponent(q)],
    ['搜X','https://x.com/search?f=top&q='+encodeURIComponent(q)],
   ]){
    const a=el('a',label);a.href=href;a.target='_blank';a.rel='noopener noreferrer';quick.append(a);
   }
  }
  if(item.source!=='hotlist'||item.platform==='bilibili'){
   const cBtn=el('button',item.comment_insight?'看评论需求':'查评论需求');
   cBtn.type='button';
   cBtn.onclick=()=>openCommentsDialog(item,!item.comment_insight);
   quick.append(cBtn);
  }
  if(quick.childNodes.length)body.append(quick);
  wrap.append(body);
  content.append(wrap);

  const category=el('td');
  category.append(el('span',item.category,'cat-tag'));
  if(item.matched)category.append(el('div','命中：'+item.matched,'meta'));
  const metrics=el('td'),box=el('div',null,'hot-metrics');
  if(item.source==='hotlist'&&!item.likes){
   box.append(el('div',`第 ${item.hot_rank} 名`));
   if(item.heat)box.append(el('div','热度 '+fmtNum(item.heat)));
  }else{
   box.append(
    el('div',`赞 ${fmtNum(item.likes)} · 评 ${fmtNum(item.comments)}`),
    el('div',[item.collects?`藏 ${fmtNum(item.collects)}`:'',`转 ${fmtNum(item.shares)}`,item.views?`播 ${fmtNum(item.views)}`:''].filter(Boolean).join(' · '))
   );
  }
  metrics.append(box);
  const status=el('td');
  status.append(el('span',hotStatusLabels[item.status]||item.status,'badge '+item.status));
  const noteCell=el('td'),note=el('textarea');
  note.className='hot-note';note.rows=2;note.maxLength=2000;note.value=item.resource_note||'';
  note.placeholder='粘贴网盘链接或本地素材路径';
  note.onchange=async()=>{
   try{
    const value=note.value.trim();
    await api('/api/hotspots/update',{ids:[item.id],resource_note:value});
    item.resource_note=value;
    if(value&&['new','collecting'].includes(item.status)){
     await api('/api/hotspots/update',{ids:[item.id],status:'ready'});
     item.status='ready';
     renderHotspots();
     toast('资源备注已保存，已标记为「素材就绪」');
    }else toast('资源备注已保存');
   }catch(error){toast(error.message)}
  };
  noteCell.append(note);
  tr.append(checkCell,source,content,category,metrics,status,noteCell);
  rows.append(tr);
 }
}

/* ---------- 单条评论区资源需求弹窗 ---------- */
function renderCommentsInsight(insight){
 $('hotCommentsSummary').textContent=insight.summary+(insight.via?`（${insight.via}）`:'');
 const list=$('hotCommentsList');
 list.replaceChildren();
 if(!insight.samples?.length){
  list.append(el('p','未读取到公开评论。','meta'));
  return;
 }
 for(const c of insight.samples){
  const card=el('div',null,'comment-card'+(c.is_demand?' demand':''));
  const meta=el('div',null,'comment-meta');
  meta.append(el('span',(c.author||'匿名用户')+(c.is_demand?' · 命中：'+(c.matched||[]).join('/'):'')),el('span','赞 '+fmtNum(c.likes)));
  card.append(meta,el('div',c.content,'comment-text'));
  list.append(card);
 }
}
async function fetchItemComments(item){
 $('hotCommentsSummary').textContent='正在抓取热门评论并分析求资源信号…';
 $('hotCommentsRefresh').disabled=true;
 $('hotCommentsList').replaceChildren();
 try{
  const result=await api('/api/hotspots/comments',{id:item.id});
  item.comment_insight=result.insight;
  renderCommentsInsight(result.insight);
  renderHotspots();
 }catch(error){
  $('hotCommentsSummary').textContent=error.message;
 }finally{
  $('hotCommentsRefresh').disabled=false;
 }
}
function openCommentsDialog(item,autoFetch){
 activeCommentItem=item;
 $('hotCommentsTitle').textContent=`[${hotPlatformLabels[item.platform]||item.platform}] ${item.title}`;
 $('hotCommentsDialog').showModal();
 if(item.comment_insight&&!autoFetch){
  renderCommentsInsight(item.comment_insight);
 }else{
  fetchItemComments(item);
 }
}
$('hotCommentsClose').onclick=()=>$('hotCommentsDialog').close();
$('hotCommentsRefresh').onclick=()=>{if(activeCommentItem)fetchItemComments(activeCommentItem)};

/* ---------- 找对标同行视图 ---------- */
async function loadBenchmarks(){
 $('benchRefresh').disabled=true;
 try{
  const result=await api('/api/hotspots/benchmarks',{platform:$('benchPlatform').value,category:$('benchCategory').value});
  benchItems=result.items||[];
  renderBenchmarks();
 }catch(error){toast(error.message)}
 finally{$('benchRefresh').disabled=false}
}
function renderBenchmarks(){
 const container=$('benchList');
 container.replaceChildren();
 $('benchCount').textContent=`发现 ${benchItems.length} 个候选同行`;
 $('benchEmpty').hidden=benchItems.length>0;
 for(const b of benchItems){
  const card=el('article',null,'bench-card');
  const head=el('div',null,'bench-head');
  const who=el('div',null,'bench-author');
  who.append(el('span',hotPlatformLabels[b.platform]||b.platform,'hot-platform '+b.platform));
  if(b.author_url){
   const link=el('a',b.author);link.href=b.author_url;link.target='_blank';link.rel='noopener noreferrer';
   who.append(link);
  }else{
   who.append(el('strong',b.author));
  }
  head.append(who,el('span',b.tag,'bench-tag'));
  const stats=el('div',null,'bench-stats');
  stats.append(el('span',`命中 ${b.count} 条`),el('span',`最高赞 ${fmtNum(b.max_likes)}`),el('span',`均赞 ${fmtNum(b.avg_likes)}`));
  if(b.avg_collects)stats.append(el('span',`均藏 ${fmtNum(b.avg_collects)}`));
  const works=el('ol',null,'bench-works');
  for(const w of b.top_items||[]){
   const li=el('li');
   const a=el('a',`${w.title.slice(0,36)}（赞 ${fmtNum(w.likes)}）`);
   a.href=w.url;a.target='_blank';a.rel='noopener noreferrer';
   li.append(a);works.append(li);
  }
  const foot=el('div',null,'bench-foot');
  foot.append(el('span',b.category,'cat-tag'));
  const btn=el('button',b.already_monitored?'已在监控':(b.monitor_target?'＋加入对标监控':'需主页链接'),b.already_monitored?'':'primary');
  btn.type='button';
  btn.disabled=b.already_monitored||!b.monitor_target;
  btn.onclick=()=>quickAddAccountRule(b.platform,b.monitor_target,b.category,btn);
  foot.append(btn);
  card.append(head,stats,el('p',b.reason,'bench-reason'),works,foot);
  container.append(card);
 }
}
$('benchRefresh').onclick=loadBenchmarks;
$('benchPlatform').onchange=loadBenchmarks;
$('benchCategory').onchange=loadBenchmarks;

/* ---------- 拓词挖资源视图 ---------- */
function renderExpandSelection(){
 $('expandSelection').textContent=`已选 ${expandSelected.size} 词`;
 $('expandAddRules').disabled=!expandSelected.size;
 $('expandAll').checked=expandItems.length>0&&expandItems.every(it=>expandSelected.has(it.word));
 $('expandAll').indeterminate=expandSelected.size>0&&!$('expandAll').checked;
}
function renderExpandRows(){
 const body=$('expandRows');
 body.replaceChildren();
 $('expandEmpty').hidden=expandItems.length>0;
 renderExpandSelection();
 for(const item of expandItems){
  const tr=el('tr');
  const checkCell=el('td'),check=el('input');
  check.type='checkbox';check.checked=expandSelected.has(item.word);
  check.setAttribute('aria-label','选择词 '+item.word);
  check.onchange=()=>{check.checked?expandSelected.add(item.word):expandSelected.delete(item.word);renderExpandSelection()};
  checkCell.append(check);
  const wordCell=el('td');
  wordCell.append(el('strong',item.word));
  if(item.in_rules?.length)wordCell.append(el('div','已在规则：'+item.in_rules.map(p=>hotPlatformLabels[p]||p).join('/'),'meta'));
  const platCell=el('td');
  for(const p of item.platforms||[])platCell.append(el('span',hotPlatformLabels[p]||p,'hot-platform '+p),' ');
  const sigCell=el('td');
  for(const s of item.signals||[])sigCell.append(el('span',s,'signal-tag'),' ');
  if(!item.signals?.length)sigCell.textContent='—';
  const quickCell=el('td'),quick=el('div',null,'hot-quick-links');
  for(const [label,href] of [
   ['搜网盘','https://www.bing.com/search?q='+encodeURIComponent(item.word+' 网盘 夸克')],
   ['搜抖音','https://www.douyin.com/search/'+encodeURIComponent(item.word)],
   ['搜X','https://x.com/search?f=top&q='+encodeURIComponent(item.word)],
  ]){
   const a=el('a',label);a.href=href;a.target='_blank';a.rel='noopener noreferrer';quick.append(a);
  }
  quickCell.append(quick);
  tr.append(checkCell,wordCell,platCell,sigCell,quickCell);
  body.append(tr);
 }
}
async function runExpand(){
 const seed=$('expandSeed').value.trim();
 if(!seed)return;
 const plats=[['expPlatDouyin','douyin'],['expPlatWeb','web'],['expPlatBili','bilibili'],['expPlatWeibo','weibo']]
  .filter(([id])=>$(id).checked).map(([,p])=>p);
 if(!plats.length){$('expandStatus').textContent='请至少勾选一个拓词平台。';return}
 $('expandSubmit').disabled=true;
 $('expandStatus').textContent=`正在裂变「${seed}」的下拉联想词…`;
 try{
  const result=await api('/api/hotspots/expand',{seed,platforms:plats,mode:$('expandMode').value});
  expandItems=result.items||[];
  expandSelected.clear();
  const parts=Object.entries(result.stats||{}).map(([p,s])=>`${hotPlatformLabels[p]||p} ${s.found} 条`+(s.via==='window'?'（窗口）':''));
  $('expandStatus').textContent=`共挖出 ${result.total} 个去重长尾词（${parts.join(' · ')}）。勾选后可一键加为采集规则。`;
  renderExpandRows();
 }catch(error){
  $('expandStatus').textContent=error.message;
 }finally{
  $('expandSubmit').disabled=false;
 }
}
$('expandForm').onsubmit=e=>{e.preventDefault();runExpand()};
for(const chip of document.querySelectorAll('[data-seed]')){
 chip.onclick=()=>{$('expandSeed').value=chip.dataset.seed;runExpand()};
}
$('expandAll').onchange=()=>{
 expandSelected=$('expandAll').checked?new Set(expandItems.map(i=>i.word)):new Set();
 renderExpandRows();
};
$('expandAddRules').onclick=async()=>{
 const words=[...expandSelected];
 if(!words.length)return;
 const platform=$('expandRulePlatform').value;
 const category=$('expandRuleCategory').value.trim()||'漫剧';
 $('expandAddRules').disabled=true;
 let added=0,skipped=0;
 try{
  for(const word of words){
   try{
    const res=await api('/api/hotspots/rules/save',{
     platform,mode:'keyword',target:word,category,min_likes:platform==='bilibili'?0:20,enabled:true,
     options:{video_only:platform!=='weibo',sort:'top',days:platform==='bilibili'||platform==='weibo'?0:7,lang:platform==='x'?'zh':'',max_items:30,duration:''},
    });
    hotRules=res.rules;added++;
   }catch(err){
    if(err.message.includes('相同'))skipped++;
    else throw err;
   }
  }
  expandSelected.clear();
  renderHotRules();
  renderExpandRows();
  toast(`已添加 ${added} 条采集规则`+(skipped?`（${skipped} 条已存在跳过）`:''));
 }catch(error){toast(error.message)}
 finally{renderExpandSelection()}
};

function renderHotJob(){
 const job=model?.hotspot_job;
 if(!job)return;
 const box=$('hotJob');
 const wasOpen=box.querySelector('details')?.open;
 box.classList.toggle('running',job.running);
 box.replaceChildren();
 let head;
 if(job.running)head='正在采集 · '+job.message;
 else if(job.finished)head=`上次采集 ${fmtTime(job.finished)}（${job.trigger==='auto'?'定时':'手动'}）· ${job.message}`;
 else head=job.message||'尚未采集。';
 if(model.settings?.hotspot_auto&&job.next_auto&&!job.running)head+=` · 下次定时采集约 ${fmtTime(job.next_auto)}`;
 box.append(document.createTextNode(head));
 if(job.results?.length>1){
  const details=el('details');
  details.open=!!wasOpen;
  details.append(el('summary','查看明细'));
  const ol=el('ol');
  for(const line of job.results)ol.append(el('li',line));
  details.append(ol);
  box.append(details);
 }
 $('hotStop').hidden=!job.running;
 $('hotCollect').disabled=job.running;
 $('hotCollectTrack').disabled=job.running;
 if(hotLastFinished!==null&&job.finished&&job.finished!==hotLastFinished&&!job.running)loadHotspots();
 hotLastFinished=job.finished||0;
}
function renderHotBadge(){
 const count=model?.hotspot_new_count||0;
 $('hotspotBadge').hidden=!count;
 $('hotspotBadge').textContent=count>99?'99+':String(count);
}
$('hotCollect').onclick=async()=>{
 $('hotCollect').disabled=true;
 try{await api('/api/hotspots/collect',{});toast('已开始采集热点');await refresh()}
 catch(error){toast(error.message);$('hotCollect').disabled=false}
};
$('hotCollectTrack').onclick=async()=>{
 if(hotCategory==='all')return;
 $('hotCollectTrack').disabled=true;
 try{await api('/api/hotspots/collect',{scope:{hotlist:false,rules:true,category:hotCategory}});toast(`已开始采集赛道「${hotCategory}」`);await refresh()}
 catch(error){toast(error.message);$('hotCollectTrack').disabled=false}
};
$('hotStop').onclick=async()=>{
 try{await api('/api/hotspots/stop',{});toast('已请求停止采集')}catch(error){toast(error.message)}
};
$('hotSearch').oninput=()=>{hotSelected.clear();renderHotspots()};
for(const id of ['hotPlatform','hotStatus','hotSort','hotVideoOnly','hotSignalOnly'])$(id).onchange=()=>{hotSelected.clear();renderHotspots()};
$('hotAll').onchange=()=>{
 const list=filteredHot().slice(0,500);
 hotSelected=$('hotAll').checked?new Set(list.map(item=>item.id)):new Set();
 renderHotspots();
};
for(const button of document.querySelectorAll('[data-hot-status]')){
 button.onclick=async()=>{
  const ids=[...hotSelected];
  const status=button.dataset.hotStatus;
  if(!ids.length)return toast('请先勾选热点');
  try{
   await api('/api/hotspots/update',{ids,status});
   for(const item of hotItems)if(hotSelected.has(item.id))item.status=status;
   hotSelected.clear();
   renderHotspots();
   toast(`已将 ${ids.length} 条标记为「${hotStatusLabels[status]}」`);
  }catch(error){toast(error.message)}
 };
}
$('hotDelete').onclick=async()=>{
 const ids=[...hotSelected];
 if(!ids.length)return toast('请先勾选热点');
 if(!confirm(`删除选中的 ${ids.length} 条热点？再次采集到同一内容时会重新出现。`))return;
 try{
  const {deleted}=await api('/api/hotspots/delete',{ids});
  hotItems=hotItems.filter(item=>!hotSelected.has(item.id));
  hotSelected.clear();
  renderHotspots();
  toast(`已删除 ${deleted} 条热点`);
 }catch(error){toast(error.message)}
};
function selectedHot(){return filteredHot().filter(item=>hotSelected.has(item.id))}
$('hotToX').onclick=()=>{
 const list=selectedHot();
 if(!list.length)return toast('请先勾选要带入的热点');
 const texts=list.map(item=>[(item.title||item.content||'').trim(),(item.resource_note||'').trim()].filter(Boolean).join('\n'));
 if(texts.some(text=>/^\s*===\s*$/m.test(text)))return toast('所选热点内容包含单独一行的 ===，请先修改资源备注。');
 showPage('tasks');
 $('batchNew').click();
 batchGenerated=texts.join('\n===\n');
 $('batchPastedText').value='';
 $('batchTexts').value='';
 $('batchCaptionStatus').textContent=`已从热点带入 ${list.length} 条文案（含资源备注）。文案条数需与勾选窗口数一致；仅文案模式下 1 条可用于全部窗口。`;
};
$('hotToBili').onclick=()=>{
 const list=selectedHot();
 if(!list.length)return toast('请先勾选要带入的热点');
 pendingBiliTitles=list.map(item=>(item.title||item.content||'').replace(/\s+/g,' ').trim().slice(0,80)).filter(Boolean);
 showPage('tasks');
 $('biliOpen').click();
 $('biliStatus').textContent=`已暂存 ${pendingBiliTitles.length} 条热点标题，预览配对后会按顺序填入。`;
};

const rulePlaceholders={
 'x:keyword':'关键词，例如 海外版漫剧 / 无雾 漫剧','x:account':'@用户名 或 https://x.com/用户名','x:list':'X 列表链接（x.com/i/lists/123456）或纯数字 ID',
 'douyin:keyword':'关键词，例如 抓小三 现场 / 漫剧合集','douyin:account':'主页链接，或以 MS4wLj 开头的 sec_uid',
 'weibo:keyword':'关键词，例如 吃瓜 实锤 / 未删减','weibo:account':'数字 UID，或 weibo.com/u/UID 主页链接',
 'bilibili:keyword':'关键词，例如 漫剧 全集 / 海外版漫剧','bilibili:account':'数字 UID，或 space.bilibili.com/UID 链接',
};
function syncRulePlaceholder(){
 const plat=$('rulePlatform').value;
 const isX=plat==='x';
 const isDy=plat==='douyin';
 $('ruleModeList').hidden=!isX;
 $('ruleModeList').disabled=!isX;
 if(!isX&&$('ruleMode').value==='list')$('ruleMode').value='keyword';
 $('ruleLangField').hidden=!isX;
 $('ruleDurationField').hidden=!isDy;
 $('ruleTarget').placeholder=rulePlaceholders[`${plat}:${$('ruleMode').value}`]||'关键词或目标';
}
$('rulePlatform').onchange=syncRulePlaceholder;
$('ruleMode').onchange=syncRulePlaceholder;
function ruleFields(rule){return {platform:rule.platform,mode:rule.mode,target:rule.target,category:rule.category,min_likes:rule.min_likes,enabled:rule.enabled,options:rule.options||{}}}
function describeRuleCond(rule){
 const opts=rule.options||{};
 const parts=[];
 if(rule.min_likes>0)parts.push(`赞≥${rule.min_likes}`);
 if(opts.video_only)parts.push('只要视频');
 if(opts.sort==='latest')parts.push('最新');
 if(opts.days>0)parts.push(`近${opts.days}天`);
 if(opts.max_items&&opts.max_items!==30)parts.push(`${opts.max_items}条`);
 if(rule.platform==='douyin'&&opts.duration)parts.push(ruleDurationLabels[opts.duration]||opts.duration);
 if(rule.platform==='x'&&opts.lang)parts.push({zh:'中文',en:'英文',ja:'日文'}[opts.lang]||opts.lang);
 return parts.length?parts.join(' · '):'默认';
}
function renderHotRules(){
 $('ruleCategories').replaceChildren(...hotCategories().map(name=>{const option=el('option');option.value=name;return option}));
 const body=$('hotRuleRows');
 body.replaceChildren();
 if(!hotRules.length){
  const tr=el('tr'),td=el('td','暂无规则。可点击上方「导入全部 5 赛道」快速配置，或手动添加关键词/博主/X 列表规则。','empty-cell');
  td.colSpan=8;tr.append(td);body.append(tr);
  return;
 }
 for(const rule of hotRules){
  const tr=el('tr');
  tr.append(el('td',hotPlatformLabels[rule.platform]||rule.platform),el('td',hotModeLabels[rule.mode]||rule.mode),el('td',rule.target),el('td',rule.category),el('td',describeRuleCond(rule)));
  const enabledCell=el('td'),toggle=el('input');
  toggle.type='checkbox';toggle.checked=rule.enabled;toggle.setAttribute('aria-label','启用规则 '+rule.target);
  toggle.onchange=async()=>{
   try{const result=await api('/api/hotspots/rules/save',{...ruleFields(rule),enabled:toggle.checked,id:rule.id});hotRules=result.rules;renderHotRules()}
   catch(error){toggle.checked=!toggle.checked;$('ruleStatus').textContent=error.message}
  };
  enabledCell.append(toggle);
  const actionCell=el('td'),actions=el('div',null,'rule-actions');
  const tryBtn=el('button','试采','text-button');
  tryBtn.type='button';
  tryBtn.onclick=async()=>{
   try{
    await api('/api/hotspots/collect',{scope:{rule_id:rule.id}});
    $('hotRulesDialog').close();
    toast(`已开始试采「${rule.target}」`);
    await refresh();
   }catch(error){$('ruleStatus').textContent=error.message}
  };
  const remove=el('button','删除','text-button');
  remove.type='button';
  remove.onclick=async()=>{
   if(!confirm(`删除规则「${rule.target}」？`))return;
   try{const result=await api('/api/hotspots/rules/delete',{id:rule.id});hotRules=result.rules;renderHotRules()}
   catch(error){$('ruleStatus').textContent=error.message}
  };
  actions.append(tryBtn,remove);
  actionCell.append(actions);
  tr.append(enabledCell,el('td',rule.last_result?`${fmtTime(rule.last_run)} · ${rule.last_result}`:'尚未执行'),actionCell);
  body.append(tr);
 }
}
for(const button of document.querySelectorAll('[data-preset-pack]')){
 button.onclick=async()=>{
  button.disabled=true;
  try{
   const result=await api('/api/hotspots/rules/presets',{pack:button.dataset.presetPack});
   hotRules=result.rules;
   renderHotRules();
   $('ruleStatus').textContent=`已导入 ${result.added} 条预设规则`+(result.skipped?`（${result.skipped} 条已存在跳过）`:'')+'，点击「一键采集」即可执行。';
  }catch(error){$('ruleStatus').textContent=error.message}
  finally{button.disabled=false}
 };
}
$('hotRules').onclick=()=>{$('ruleStatus').textContent='';syncRulePlaceholder();renderHotRules();$('hotRulesDialog').showModal()};
$('hotRulesClose').onclick=()=>$('hotRulesDialog').close();
$('hotRuleForm').onsubmit=async event=>{
 event.preventDefault();
 const minLikes=$('ruleMinLikes').valueAsNumber;
 const days=Number($('ruleDays').value)||0;
 const maxItems=Number($('ruleMaxItems').value)||30;
 try{
  const result=await api('/api/hotspots/rules/save',{
   platform:$('rulePlatform').value,mode:$('ruleMode').value,target:$('ruleTarget').value.trim(),
   category:$('ruleCategory').value.trim(),min_likes:Number.isInteger(minLikes)?minLikes:0,enabled:true,
   options:{
    video_only:$('ruleVideoOnly').checked,
    sort:$('ruleSort').value,
    days,
    max_items:maxItems,
    duration:$('rulePlatform').value==='douyin'?$('ruleDuration').value:'',
    lang:$('rulePlatform').value==='x'?$('ruleLang').value:'',
   },
  });
  hotRules=result.rules;
  $('ruleTarget').value='';
  $('ruleStatus').textContent='规则已添加，可点右侧「试采」立即验证。';
  renderHotRules();
 }catch(error){$('ruleStatus').textContent=error.message}
};

showPage((location.hash||'#tasks').slice(1));
window.addEventListener('hashchange',()=>{
 const name=(location.hash||'#tasks').slice(1);
 if(PAGES[name]&&$(PAGES[name].el).hidden)showPage(name);
});
