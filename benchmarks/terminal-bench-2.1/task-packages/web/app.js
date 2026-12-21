/* The web UI and training clients use the same environment service. */
const $ = id => document.getElementById(id);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state = {packages:[], selected:null, branches:[], run:null, trial:null, offsets:{events:0,log:0}, cards:new Map(), busy:false};
const labels = {queued:'排队中',preparing:'准备环境',running:'执行 / 评分中',completed:'已完成',error:'运行异常'};
let previewVersion=0;
async function request(path, data) {
  const response = await fetch(path, data === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const value = await response.json();
  if (!response.ok) throw Error(value.error || response.statusText);
  return value;
}
function notify(message, error=false) {
  $('notice').hidden=false; $('notice').textContent=message; $('notice').className=error?'error':'';
}
async function action(button, work) {
  const title=button.textContent;button.disabled=true;button.classList.add('busy');button.textContent='正在'+title+'…';
  try { return await work(); } catch (error) { notify(error.message,true); }
  finally { button.disabled=false;button.classList.remove('busy');button.textContent=title; }
}
function selection() {
  const out={};
  for(const definition of state.selected.parameters) {
    const value=$('param-'+definition.name).value;
    out[definition.name]=['integer','number'].includes(definition.type) || typeof definition.default==='number'?Number(value):value;
  }
  return out;
}
function updateMode() {
  const original=$('param-mode').value==='original';
  for(const definition of state.selected.parameters) {
    const control=$('param-'+definition.name);
    if(definition.name.startsWith('suite_v') && original) control.value=definition.default;
    if(definition.generated_only || definition.name.startsWith('suite_v')) control.disabled=original;
  }
}
function preset(value) {
  const params={...state.selected.defaults,...value.params};
  for(const [key,val] of Object.entries(params)) $('param-'+key).value=val;
  $('question').value=value.question || ''; $('evidence').value='待检验假设';
  document.querySelectorAll('.presets button').forEach(b=>b.classList.toggle('active',b.dataset.id===value.id));
  updateMode(); preview().catch(e=>notify(e.message,true));
}
function selectPackage(pack) {
  state.selected=pack; $('title').textContent=pack.title; $('description').textContent=pack.description;
  // 切换题目时先清空旧分支，待对应列表返回后再开放启动操作。
  $('branch').innerHTML='';$('accept').disabled=true;$('launch').disabled=true;
  $('difficulty').textContent=pack.difficulty+' · '+pack.category;
  $('parameters').innerHTML='';
  for(const definition of pack.parameters) {
    const label=document.createElement('label');label.textContent=definition.label;
    const control=document.createElement(definition.type==='select'?'select':'input');
    control.id='param-'+definition.name;control.name=definition.name;
    if(definition.type==='select') control.innerHTML=definition.options.map(o=>`<option value="${escapeHTML(o.value)}">${escapeHTML(o.label)}</option>`).join('');
    else { control.type='number'; control.min=definition.min; control.max=definition.max; control.step=definition.step || 1; }
    control.value=definition.default; control.title=definition.effect || '';
    // 固定单值作为说明展示，隐藏控件仍参与公共参数序列化。
    if(definition.type==='select' && definition.options.length===1) {
      control.hidden=true;const note=document.createElement('span');note.className='fixed-value';note.textContent=definition.options[0].label;label.append(note);
    }
    control.addEventListener('change',()=>{updateMode();preview().catch(e=>notify(e.message,true));});
    label.append(control);$('parameters').append(label);
  }
  $('presets').innerHTML='';
  for(const value of pack.presets) {
    const b=document.createElement('button');b.type='button';b.textContent=value.label;b.dataset.id=value.id;b.onclick=()=>preset(value);$('presets').append(b);
  }
  $('constraints').innerHTML=(pack.constraints || []).map(c=>`<li>${escapeHTML(c)}</li>`).join('');
  $('timeout').value=pack.run_defaults?.timeout_sec || 900;
  preset(pack.presets[0]);refreshBranches().catch(e=>notify(e.message,true));
}
async function preview() {
  const version=++previewVersion, taskId=state.selected.id;
  const value=await request('/api/preview',{task_id:taskId,selection:selection()});
  // 快速切换预设或题目时，只展示最新一次请求，避免较慢旧响应覆盖题面。
  if(version!==previewVersion || state.selected.id!==taskId)return;
  $('instruction').textContent=value.instruction;$('scoring').textContent=value.scoring || state.selected.scoring?.rule || '';
}
async function refreshBranches(preferred) {
  state.branches=await request('/api/branches');
  const selected=preferred || $('branch').value;
  const filtered=state.branches.filter(b=>b.task_id===state.selected.id);
  $('branch').innerHTML=filtered.map(b=>`<option value="${escapeHTML(b.branch_id)}">${escapeHTML(b.branch_id)}</option>`).join('');
  if(filtered.some(b=>b.branch_id===selected)) $('branch').value=selected;
  const parent=$('parent').value;
  $('parent').innerHTML='<option value="">默认配置</option>'+filtered.map(b=>`<option value="${escapeHTML(b.branch_id)}">${escapeHTML(b.branch_id)}</option>`).join('');
  if(filtered.some(b=>b.branch_id===parent)) $('parent').value=parent;
  showBranch();
}
function showBranch() {
  const branch=state.branches.find(b=>b.branch_id===$('branch').value);
  $('accept').disabled=!branch;$('launch').disabled=!branch?.acceptance?.passed;
  $('acceptance-status').textContent=branch ? (branch.acceptance ? (branch.acceptance.passed?'验收通过 · 可以启动':'验收存在失败项'):'请先点击“验收分支”，通过后可启动'):'请先创建分支';
  $('acceptance-status').className='muted'+(branch?.acceptance?.passed?' ok':'');
  $('branch-detail').textContent=branch?JSON.stringify({params:branch.params,changes:branch.changes,facts:branch.facts,experiment:branch.experiment,acceptance:branch.acceptance},null,2):'';
}
async function refreshRuns() {
  const records=await request('/api/runs');
  // 运行数据未变化时保留原 DOM，避免两秒轮询替换用户正在点击的“查看”按钮。
  const signature=JSON.stringify(records);
  if(signature===state.runsSignature)return;
  state.runsSignature=signature;
  const groups=new Map();
  $('runs').innerHTML=records.length?'':'<tr><td colspan="7" class="empty">还没有评测记录。创建分支并验收后即可启动。</td></tr>';
  for(const record of records) {
    const summary=record.summary || {}, config=record.config;
    const harness=record.harness || 'opencode2';
    const tokens=(record.results || []).reduce((n,r)=>n+(r.output_tokens || 0),0);
    const row=document.createElement('tr');
    const manifest=state.packages.find(p=>p.id===record.task_id);
    const condition=record.params.mode==='original'?'原题':(manifest?.parameters || [])
      .filter(p=>p.generated_only && p.name!=='seed' && p.name!=='goal')
      .map(p=>`${p.label}: ${record.params[p.name]}`).join(' / ');
    const errors=Math.max(Number(record.status==='error'),summary.errors || 0);
    const groupKey=JSON.stringify([record.task_id,record.params,harness,config.model,config.timeout_sec,config.output_tokens,record.scoring]);
    if(!groups.has(groupKey)) groups.set(groupKey,{record,harness,condition,passed:0,scored:0,errors:0});
    const group=groups.get(groupKey);group.passed+=summary.passed || 0;group.scored+=summary.scored || 0;group.errors+=errors;
    row.innerHTML=`<td>${escapeHTML(record.branch_id)}<small>${escapeHTML(record.run_id)}<br>${escapeHTML(harness) + ' · ' + escapeHTML(config.model.split('/').pop())} · ${config.timeout_sec}s · ${config.output_tokens} output</small></td>
      <td>${escapeHTML(condition)}<small>${escapeHTML(record.scoring)}</small></td>
      <td><span class="status ${escapeHTML(record.status)}">${labels[record.status] || escapeHTML(record.status)}</span></td>
      <td>${summary.scored?`${summary.passed} / ${summary.scored} · ${Math.round(summary.pass_rate*100)}%`:'—'}<small>计划 ${config.repeats} 次</small></td>
      <td>${errors}</td><td>${tokens?tokens.toLocaleString():'—'}</td><td><button class="secondary">查看</button></td>`;
    row.querySelector('button').onclick=()=>selectRun(record.run_id);$('runs').append(row);
  }
  $('comparison').innerHTML=[...groups.values()].map(g=>`<tr><td>${escapeHTML(g.record.task_id)}<small>${escapeHTML(g.condition)}<br>${escapeHTML(g.record.scoring)}</small></td><td>${escapeHTML(g.harness) + ' · ' + escapeHTML(g.record.config.model.split('/').pop())}<small>${g.record.config.timeout_sec}s / ${g.record.config.output_tokens} output</small></td><td>${g.passed} / ${g.scored}</td><td>${g.scored?Math.round(100*g.passed/g.scored)+'%':'—'}</td><td>${g.errors}</td></tr>`).join('');
}
function resetTrace() {
  state.offsets={events:0,log:0};state.cards.clear();$('events').innerHTML='';$('log').textContent='';
}
async function selectRun(runId) {
  state.run=runId;state.trial=null;resetTrace();await pollRun();
  $('live-label').scrollIntoView({behavior:'smooth',block:'center'});
}
function textContents(content) {
  if(!content) return '';
  if(Array.isArray(content)) return content.map(x=>textContents(x.content || x)).join('\n');
  return content.text || '';
}
function appendEvent(event) {
  const update=event.payload?.update;
  if(!update) return;
  const kind=update.sessionUpdate;
  if(['agent_message_chunk','agent_thought_chunk','user_message_chunk'].includes(kind)) {
    const key=update.messageId || kind;
    let card=state.cards.get(key);
    if(!card) {
      card=document.createElement('div');card.className='event'+(kind==='agent_thought_chunk'?' thought':'');
      card.innerHTML=`<div class="kind">${kind==='agent_thought_chunk'?'思考':kind==='user_message_chunk'?'题目':'Agent'}</div><pre></pre>`;
      state.cards.set(key,card);$('events').append(card);
    }
    card.querySelector('pre').append(document.createTextNode(textContents(update.content)));
  } else if(['tool_call','tool_call_update'].includes(kind)) {
    const key='tool:'+update.toolCallId;let card=state.cards.get(key);
    if(!card) {
      card=document.createElement('div');card.className='event tool';
      card.innerHTML='<div class="kind"><span>工具调用</span><span class="tool-status"></span></div><pre class="tool-input"></pre><details><summary>返回结果</summary><pre class="tool-output"></pre></details>';
      state.cards.set(key,card);$('events').append(card);
    }
    if(update.status) card.querySelector('.tool-status').textContent=update.status;
    if(update.rawInput?.command || update.title) card.querySelector('.tool-input').textContent=update.rawInput?.command || ((update.title || '工具')+(update.rawInput?'\n'+JSON.stringify(update.rawInput,null,2).slice(0,64000):''));
    const text=textContents(update.content);
    if(text) card.querySelector('.tool-output').textContent=text.slice(0,64000);
  }
  // Keep the live DOM bounded. Complete events remain available as downloadable JSONL.
  while($('events').children.length>300) { const first=$('events').firstElementChild; for(const [key,node] of state.cards) if(node===first) state.cards.delete(key);first.remove(); }
}
async function pollRun() {
  if(!state.run || state.busy) return;state.busy=true;
  const runId=state.run;
  try {
    const record=await request('/api/runs/'+runId);
    if(state.run!==runId) return;
    $('live-label').textContent=record.run_id+' · '+(labels[record.status] || record.status);
    const chosen=state.trial || record.trials[0] || null;
    $('trial').innerHTML=record.trials.map(t=>`<option value="${escapeHTML(t)}">${escapeHTML(t)}</option>`).join('');
    if(chosen) $('trial').value=chosen;
    if(chosen!==state.trial) {state.trial=chosen;resetTrace();}
    for(const kind of ['events','log']) {
      const query=new URLSearchParams({kind,offset:state.offsets[kind]});if(state.trial) query.set('trial',state.trial);
      const stream=await request(`/api/runs/${runId}/stream?${query}`);
      if(state.run!==runId || (kind==='events' && stream.trial!==state.trial)) return;
      state.offsets[kind]=stream.offset;
      if(kind==='events') stream.items.forEach(appendEvent);
      else if(stream.items.length) $('log').textContent=($('log').textContent+stream.items.join('\n')+'\n').slice(-200000);
      if($('follow').checked) $(kind).scrollTop=$(kind).scrollHeight;
    }
    const data={summary:record.summary,error:record.error,results:record.results};
    $('results').innerHTML=record.files.map(name=>`<a class="file" download="${escapeHTML(name.split('/').pop())}" href="/api/runs/${encodeURIComponent(runId)}/file?name=${encodeURIComponent(name)}">↓ ${escapeHTML(name)}</a>`).join('')+'<pre>'+escapeHTML(JSON.stringify(data,null,2))+'</pre>';
  } catch(error) {notify(error.message,true);} finally {state.busy=false;}
}
$('preview').onclick=()=>action($('preview'),preview);
$('branch-form').onsubmit=event=>{event.preventDefault();action($('create'),async()=>{
  const branch=await request('/api/branches',{task_id:state.selected.id,selection:selection(),parent_branch_id:$('parent').value || null,
    experiment:{question:$('question').value,evidence:$('evidence').value || '待检验假设'}});
  await refreshBranches(branch.branch_id);notify('任务分支已创建，可进行参考解与错误产物验收。');
});};
$('branch').onchange=showBranch;
$('accept').onclick=()=>action($('accept'),async()=>{
  const report=await request('/api/acceptance',{branch_id:$('branch').value});await refreshBranches();
  notify(report.passed?'验收通过：正确产物通过，典型错误被拒绝。':'验收发现失败项，请查看分支详情。',!report.passed);
});
$('launch').onclick=()=>action($('launch'),async()=>{
  const record=await request('/api/runs',{branch_id:$('branch').value,config:{model:$('model').value,
    repeats:Number($('repeats').value),timeout_sec:Number($('timeout').value),output_tokens:Number($('tokens').value)}});
  await refreshRuns();await selectRun(record.run_id);notify('评测已提交，实时轨迹将在 Agent 启动后显示。');
});
$('trial').onchange=()=>{state.trial=$('trial').value;resetTrace();pollRun();};
$('refresh').onclick=()=>action($('refresh'),refreshRuns);
document.querySelectorAll('[data-tab]').forEach(button=>button.onclick=()=>{
  document.querySelectorAll('[data-tab]').forEach(b=>b.classList.toggle('selected',b===button));
  for(const id of ['events','log','results']) $(id).hidden=id!==button.dataset.tab;
});
(async()=>{
  const [packs,options]=await Promise.all([request('/api/packages'),request('/api/options')]);state.packages=packs;
  $('model').closest('label').firstChild.textContent=options.harness+' 模型';
  // 后端提供默认输出上限，页面允许按次覆盖。
  $('tokens').value=options.defaults.output_tokens;
  $('model').innerHTML=options.models.map(m=>`<option value="${escapeHTML(m)}">${escapeHTML(m.split('/').pop())}</option>`).join('');
  for(const pack of packs) {const button=document.createElement('button');button.innerHTML=escapeHTML(pack.title)+`<small>${escapeHTML(pack.id)}</small>`;button.onclick=()=>selectPackage(pack);$('packages').append(button);}
  if(packs.length) selectPackage(packs[0]);await refreshRuns();
  setInterval(()=>{pollRun();refreshRuns().catch(e=>notify(e.message,true));},2000);
})().catch(e=>notify(e.message,true));
