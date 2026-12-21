'use strict';

const Library = (() => {
  const el = id => document.getElementById(id);
  let visible = false, generation = 0, listSequence = 0, detailSequence = 0;
  let records = [], selectedId = null, detail = null, next = null, timer = null, busy = false, paused = false;
  const states = {queued:'等待解析', running:'正在解析', succeeded:'导入完成', failed:'导入失败', cancelled:'已取消'};
  const reasons = {invalid_text:'原件不是有效的 UTF-8 文本，或包含不支持的控制字符。请修正文件后重新导入。',
    permission_revoked:'提交人的资料管理权限已变化，本次导入未发布。', superseded:'已被同一资料的新提交替代。',
    user_cancelled:'已手动取消；原可见资料保持不变。', withdrawn:'此软件版本的资料已撤回。',
    lease_expired:'上次处理已中断，已按次数上限记录恢复结果。', parser_busy:'解析器正忙，按有限次数等待重试。',
    parser_timeout:'解析超时，请检查原件。', object_integrity_failure:'原件校验失败，请联系管理员检查存储。',
    parser_infrastructure_unavailable:'解析服务暂不可用，重试次数有上限。', object_store_unavailable:'原件存储暂不可用。',
    parser_version_changed:'解析器版本已变化，请核对后重新提交。', parser_resource_or_execution_failure:'解析未完成，请核对原件大小与内容。'};
  const messages = {import_generation_conflict:'资料已被更新，本次撤回未提交。请刷新后重新核对。',
    import_queue_full:'导入队列已满，请稍后重试。', import_storage_quota:'工作区原件保留额度已满，请联系资料管理员处理。',
    upload_busy:'上传接收正忙，请稍后重试。', upload_too_large:'上传内容超过大小限制。',
    upload_timeout:'上传超时，请检查连接后重试。', invalid_import:'请检查原件格式、大小、来源与版本信息。',
    import_unavailable:'该导入记录或原件当前不可用。', idempotency_conflict:'同一次提交的内容发生变化，请核对资料。'};
  function info(text = '', error = false) { el('library-notice').textContent=text; el('library-notice').hidden=!text; el('library-notice').dataset.error=String(error); }
  function node(tag, text, css) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(css)n.className=css; return n; }
  function pendingKey() { return 'support-import-pending:' + profile.workspace + ':' + profile.user_id; }
  function pending() { try { return JSON.parse(sessionStorage.getItem(pendingKey()) || 'null'); } catch (_) { return null; } }
  function setPending(value) { if(value)sessionStorage.setItem(pendingKey(),JSON.stringify(value)); else sessionStorage.removeItem(pendingKey()); el('upload-pending').hidden=!value; }
  function valid(mark) { return mark===generation && !!profile; }
  async function request(path, options={}) {
    const credential=token;
    let response;
    try { response=await fetch(path,{method:options.method||'GET',headers:{Authorization:'Bearer '+credential,...(options.body?{'Content-Type':'application/json'}:{})},
      ...(options.body?{body:JSON.stringify(options.body)}:{}),cache:'no-store',credentials:'omit',redirect:'error'}); }
    catch (_) { throw new Error('连接中断，操作结果尚未确认。请刷新资料记录；不会自动重新提交。'); }
    if(!response.ok) {
      const result=await response.json(); const message=messages[result.detail] || (response.status===422?'请检查原件与必填信息。':'操作未完成，请刷新并核对当前权限和记录。');
      if([401,403].includes(response.status)&&credential===token)resetSession('当前资料访问权限已变化，请重新登录。');
      throw new Error(message);
    }
    return options.blob?response.blob():response.json();
  }
  function configure() {
    el('library-nav').hidden=!profile.permissions?.imports;
    el('inbox-nav').hidden=profile.permissions?.requests===false;
    el('page-switch').hidden=!profile.permissions?.imports || profile.permissions.requests===false;
    el('upload-form').hidden=!profile.permissions?.manage_imports;
    el('library-readonly').hidden=!!profile.permissions?.manage_imports;
    el('upload-pending').hidden=!profile.permissions?.manage_imports || !pending();
  }
  function reset() {
    generation++; listSequence++; detailSequence++; clearTimeout(timer);
    visible=false; records=[]; selectedId=null; detail=null; next=null; busy=false;
    el('upload-form').reset(); el('upload-submit').disabled=false;
    for(const id of ['import-list','import-history','import-attempts','import-title','import-meta','import-preview-body','import-preview-title','import-visibility','import-reason'])el(id).replaceChildren();
    if(el('import-preview-dialog').open)el('import-preview-dialog').close();
    el('import-detail').hidden=true; el('library-empty').hidden=false; el('library-view').hidden=true; el('requests-desk').hidden=false;
    el('upload-pending').hidden=true; el('import-count').textContent=''; info();
  }
  function close() {
    visible=false; generation++; clearTimeout(timer); busy=false;el('upload-submit').disabled=false;
    el('library-view').hidden=true; el('requests-desk').hidden=false; el('new-request').hidden=false;
    el('page-title').textContent='支持请求'; el('page-crumb').textContent='工作空间 / 支持请求';
    el('library-nav').classList.remove('nav-active'); el('inbox-nav').classList.add('nav-active');
    if(el('import-preview-dialog').open)el('import-preview-dialog').close();
    el('import-preview-body').textContent='';
    history.replaceState(null,'',selected?'/#request='+encodeURIComponent(selected):'/');
  }
  async function open() {
    if(!profile?.permissions?.imports)return;
    visible=true; generation++; clearTimeout(timer); busy=false;el('upload-submit').disabled=false;
    el('requests-desk').hidden=true; el('library-view').hidden=false; el('new-request').hidden=true;
    el('page-title').textContent='资料管理'; el('page-crumb').textContent='工作空间 / 资料管理';
    el('library-nav').classList.add('nav-active'); el('inbox-nav').classList.remove('nav-active');
    const wanted=new URLSearchParams(location.hash.slice(1)).get('import');
    selectedId=wanted||selectedId; updateHash();
    await refresh();
  }
  function updateHash() { if(visible)history.replaceState(null,'','/#view=library'+(selectedId?'&import='+encodeURIComponent(selectedId):'')); }
  function schedule() { clearTimeout(timer); if(visible&&profile&&!paused)timer=setTimeout(()=>refresh().catch(e=>info(e.message,true)),1500); }
  async function refresh(more=false) {
    paused=more; if(more)info('已加载更早记录，自动刷新暂时暂停。点击刷新资料可回到最新记录。');
    const mark=generation, seq=++listSequence;
    try {
      const result=await request('/imports'+(more&&next?'?before='+encodeURIComponent(next):''));
      if(!valid(mark)||seq!==listSequence)return;
      records=more?[...new Map([...records,...result.items].map(r=>[r.id,r])).values()]:result.items;
      next=result.next_before; renderList();
      if(selectedId)await loadDetail(selectedId);
    } finally { if(valid(mark))schedule(); }
  }
  function renderList() {
    el('import-list').replaceChildren(); el('import-count').textContent=records.length+' 条'; el('imports-more').hidden=!next;
    for(const row of records) {
      const button=node('button',undefined,'import-row'+(row.id===selectedId?' selected':'')); button.type='button'; button.dataset.importId=row.id;
      button.setAttribute('aria-pressed',String(row.id===selectedId));
      const title=node('span',undefined,'import-row-title'); title.append(node('strong',row.title),node('small',row.source_key+' · 软件 '+row.version+' · 修订 '+row.generation));
      const state=node('span',states[row.state],'badge'); state.dataset.state=row.state;
      button.append(title,state,node('span',row.current?'当前可见':row.raw_retained?'保留记录':'已撤回','subtle'));
      button.addEventListener('click',()=>select(row.id).catch(e=>info(e.message,true))); el('import-list').append(button);
    }
    if(!records.length)el('import-list').append(node('p','还没有导入记录。管理员可在左侧添加资料。','empty-list'));
  }
  async function select(id) { selectedId=id; detail=null; info(); updateHash(); renderList(); await loadDetail(id); }
  async function loadDetail(id) {
    const mark=generation,seq=++detailSequence;
    const [row,history]=await Promise.all([request('/imports/'+encodeURIComponent(id)),request('/imports?source_job='+encodeURIComponent(id))]);
    if(!valid(mark)||selectedId!==id||seq!==detailSequence)return;
    detail=row; el('import-detail').hidden=false; el('library-empty').hidden=true;
    el('import-title').textContent=row.title; el('import-status').textContent=states[row.state]; el('import-status').dataset.state=row.state;
    el('import-meta').textContent=row.source_key+' · 软件 '+row.version+' · 资料修订 '+row.generation+' · '+row.size.toLocaleString()+' 字节 · '+time(row.created);
    el('import-visibility').textContent=row.current?'当前可见：可以检索、预览和下载。':!row.raw_retained?'此软件版本资料已撤回，原件不可下载。':['queued','running'].includes(row.state)?'尚未发布；原可见资料继续可用。':'此记录未作为当前可见版本，不能预览或下载。';
    el('import-reason').textContent=reasons[row.reason]||(row.reason?'本次处理未完成，请检查原件与处理记录。':''); el('import-reason').hidden=!row.reason;
    controls();
    el('import-attempts').replaceChildren();
    for(const attempt of row.attempt_history)el('import-attempts').append(node('p','尝试 '+attempt.owner_version+' · '+(states[attempt.state]||attempt.state)+' · '+time(attempt.started)+(attempt.reason?' · '+(reasons[attempt.reason]||'处理已结束'):''),'form-note'));
    if(!row.attempt_history.length)el('import-attempts').append(node('p','等待处理；刷新页面不会重复提交。','subtle'));
    el('import-history').replaceChildren();
    for(const old of history.items) {
      const b=node('button',old.version+' / 修订 '+old.generation+' · '+states[old.state]+(old.current?' · 当前可见':''),'history-item'); b.dataset.historyId=old.id;
      b.addEventListener('click',()=>select(old.id).catch(e=>info(e.message,true)));el('import-history').append(b);
    }
    el('history-note').textContent=history.next_before?'显示同一来源最近 50 次导入。':'不同软件版本分别保留可见资料。';
    if(!row.current&&el('import-preview-dialog').open){el('import-preview-dialog').close();el('import-preview-body').textContent='';}
  }
  function controls() {
    if(!detail)return;
    const manage=!!profile?.permissions?.manage_imports, active=['queued','running'].includes(detail.state);
    for(const id of ['import-preview','import-download'])el(id).disabled=busy||!detail.current;
    el('import-update').hidden=!manage;el('import-update').disabled=busy;
    el('import-cancel').hidden=!manage||!active;el('import-cancel').disabled=busy;
    el('import-withdraw').hidden=!manage||(!detail.current&&!active);el('import-withdraw').disabled=busy;
  }
  async function mutate(action) {
    if(busy||!detail)return;
    const mark=generation,id=detail.id,version=detail.document_generation;
    if(action==='withdraw'&&!window.confirm('撤回此来源在软件 '+detail.version+' 下的资料，并停止该版本尚未完成的导入？撤回后将无法检索或下载。'))return;
    busy=true;controls();
    try { await request('/imports/'+id+'/'+action,{method:'POST',...(action==='withdraw'?{body:{generation:version}}:{})}); if(valid(mark))info(action==='withdraw'?'资料已撤回。':'导入已取消。'); }
    catch(e){if(valid(mark))info(e.message,true);}
    finally {if(valid(mark)){busy=false;await refresh().catch(e=>info(e.message,true));controls();}}
  }
  async function original(preview) {
    if(!detail?.current)return;
    const mark=generation,id=detail.id,title=detail.title;
    try {
      const blob=await request('/imports/'+id+'/original',{blob:true});
      if(!valid(mark)||selectedId!==id||!detail?.current)return;
      if(preview) {const text=await blob.text();if(!valid(mark)||selectedId!==id||!detail?.current)return;el('import-preview-title').textContent=title;el('import-preview-body').textContent=text;el('import-preview-dialog').showModal();}
      else {const url=URL.createObjectURL(blob),a=node('a');a.href=url;a.download='source.txt';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
    } catch(e){if(valid(mark))info(e.message,true);}
  }
  async function upload(event) {
    event.preventDefault(); if(busy)return;
    const mark=generation; busy=true;el('upload-submit').disabled=true;controls();info();
    try {
      const file=el('upload-file').files[0];
      if(!file||file.size<1||file.size>256000||!(/\.(txt|md)$/i).test(file.name))throw new Error('请选择不超过 256,000 字节的 TXT 或 Markdown 文件。');
      const data=new Uint8Array(await file.arrayBuffer());if(!valid(mark))return;
      let raw='';for(let i=0;i<data.length;i+=8192)raw+=String.fromCharCode(...data.subarray(i,i+8192));
      const fields={filename:file.name,title:el('upload-title').value.trim(),source_key:el('upload-source').value.trim(),version:el('upload-version').value.trim(),content_base64:btoa(raw)};
      const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(fields)));
      if(!valid(mark))return;
      const signature=Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
      const earlier=pending(),key=earlier?.signature===signature?earlier.key:crypto.randomUUID();
      setPending({signature,key});
      const row=await request('/imports',{method:'POST',body:{...fields,idempotency_key:key}});
      if(!valid(mark))return;
      setPending(null);el('upload-file').value='';await select(row.id);await refresh();info('原件已保存并进入导入队列。可关闭页面，稍后查看结果。');
    } catch(e){if(valid(mark))info(e.message,true);}
    finally {if(valid(mark)){busy=false;el('upload-submit').disabled=false;controls();}}
  }
  el('library-nav').addEventListener('click',()=>open().catch(e=>info(e.message,true)));
  el('library-tab').addEventListener('click',()=>open().catch(e=>info(e.message,true)));
  el('library-refresh').addEventListener('click',()=>refresh().catch(e=>info(e.message,true)));
  el('imports-more').addEventListener('click',()=>refresh(true).catch(e=>info(e.message,true)));
  el('upload-form').addEventListener('submit',upload);
  el('import-cancel').addEventListener('click',()=>mutate('cancel'));
  el('import-withdraw').addEventListener('click',()=>mutate('withdraw'));
  el('import-preview').addEventListener('click',()=>original(true));el('import-download').addEventListener('click',()=>original(false));
  el('close-import-preview').addEventListener('click',()=>{el('import-preview-dialog').close();el('import-preview-body').textContent='';});
  el('import-update').addEventListener('click',()=>{if(!detail)return;el('upload-title').value=detail.title;el('upload-source').value=detail.source_key;el('upload-version').value=detail.version;el('upload-file').value='';el('upload-file').focus();info('已填入来源和软件版本。请选择新版原件；解析成功后才替换当前资料。');});
  return {configure,reset,open,close};
})();


'use strict';

const $ = id => document.getElementById(id);
const labels = {queued:'排队中', succeeded:'已完成', open:'待分析', running:'处理中', needs_info:'待补充', draft:'待审核', confirmed:'已确认', failed:'运行失败', cancelled:'已停止', limit:'达到上限', insufficient_evidence:'证据不足', completed:'已完成'};
const eventLabels = {created:'创建支持请求', supplemented:'保存补充信息', run_started:'开始分析', draft_saved:'保存草稿版本', ticket_confirmed:'人工确认工单', needs_info:'等待补充信息', insufficient_evidence:'证据不足，结束分析', deadline_expired:'运行超时，等待人工处理', run_cancelled:'停止运行', run_failed:'运行失败', run_limit:'达到运行上限'};
const errors = {queue_full:'队列已满，请稍后手动重试；不会自动重发。',authentication_required:'访问令牌无效，请重新登录。', access_denied:'当前身份无法访问该内容，请重新登录并核对权限。', stale_revision:'请求已有新修订，已重新读取当前状态。请核对后再操作。', stale_draft:'草稿版本已变化，旧确认未提交。请载入最新版本后重新审核。', idempotency_conflict:'本次确认标识与已保存内容不同，请核对当前工单。', request_not_ready:'请求当前状态不允许再次分析，请先查看最新状态。', request_budget:'本请求累计额度已用尽，不能通过重试重置。', evidence_unavailable:'引用资料已不可用，请重新核对证据。', model_transport_disabled:'此实例未启用模型。当前可以保存请求和审核已有草稿。', already_confirmed:'内部工单已确认，不能继续修改该请求。', context_limit:'补充内容超过本请求的上下文上限，请缩短内容。'};
const taskLabels = {queued:'已进入队列', claimed:'已领取', succeeded:'执行完成', failed:'执行失败', cancelled:'已停止', requeued:'派发前重新排队', recovery_stopped:'恢复已停止'};
const reasonLabels = {user_cancelled:'用户停止', request_revised:'请求已更新', lease_expired_after_dispatch:'租约已过期；已有派发记录，未自动重放。', lease_expired_before_dispatch:'执行在派发前中断', safe_requeue:'派发前重新排队', worker_shutdown:'服务停止', child_exit:'执行进程退出', worker_timeout:'执行超时', attempt_limit:'达到接管上限', queue_full:'队列已满'};
const credentialKey = 'support-desk-token';
let token = sessionStorage.getItem(credentialKey) || '';
let profile = null, items = [], selected = null, current = null, editor = null;
let epoch = 0, detailSequence = 0, listSequence = 0, pollTimer = null, writing = false;
const pendingRuns = new Set();

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function badge(state) { const node = element('span', labels[state] || state, 'badge'); node.dataset.state = state; return node; }
function short(id) { return '#' + id.slice(0, 8).toUpperCase(); }
function time(value) { return new Date(value * 1000).toLocaleString('zh-CN', {month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false}); }
function notice(text, error = false) { $('notice').textContent = text; $('notice').dataset.error = String(error); $('notice').hidden = !text; }
function dirty() { return editor && $('draft-text').value !== editor.text; }
function resetSession(message = '') {
  Library.reset();
  epoch++; detailSequence++; listSequence++; clearTimeout(pollTimer);
  token = ''; profile = null; items = []; selected = null; current = null; editor = null;
  pendingRuns.clear(); writing = false; sessionStorage.removeItem(credentialKey); history.replaceState(null, '', '/');
  for (const id of ['request-list','messages','events','runs','tasks','citation-list','request-title','ticket-id','ticket-detail','evidence-body','evidence-title','evidence-meta','workspace-name','user-name','user-role']) $(id).replaceChildren();
  for (const id of ['draft-text','supplement-text','supplement-version','new-text','access-token']) $(id).value = '';
  for (const id of ['new-dialog','evidence-dialog']) if ($(id).open) $(id).close();
  $('app-view').hidden = true; $('login-view').hidden = false; $('login-error').textContent = message;
}

async function api(path, {method = 'GET', body, credential = token} = {}) {
  let response;
  try {
    response = await fetch(path, {method, headers: {Authorization: 'Bearer ' + credential, ...(body !== undefined ? {'Content-Type':'application/json'} : {})},
      ...(body !== undefined ? {body:JSON.stringify(body)} : {}), cache:'no-store', credentials:'omit', redirect:'error'});
  } catch (_) { throw new Error('连接中断，操作结果可能尚未返回。请刷新持久状态后再决定下一步，不会自动重发。'); }
  const result = await response.json();
  if (!response.ok) {
    const code = typeof result.detail === 'string' ? result.detail : 'invalid_request';
    const message = errors[code] || (response.status === 422 ? '请检查必填内容、长度与版本格式。' : '操作未完成，请刷新状态并查看处理记录。');
    if ([401,403].includes(response.status) && credential === token) resetSession(message);
    throw new Error(message);
  }
  return result;
}

async function login(credential) {
  $('login-button').disabled = true; $('login-error').textContent = '';
  try {
    const identity = await api('/session', {credential});
    epoch++; token = credential; profile = identity; sessionStorage.setItem(credentialKey, token);
    $('access-token').value = ''; $('login-view').hidden = true; $('app-view').hidden = false;
    $('workspace-name').textContent = profile.workspace;
    $('user-name').textContent = profile.user_id;
    $('user-role').textContent = {reviewer:'审核人员',support:'支持人员',editor:'资料管理员',reader:'资料读者'}[profile.role] || '工作区成员';
    Library.configure();
    $('mode-label').textContent = profile.runtime_mode === 'fixture' ? '模型替身演示' : profile.runtime_mode === 'disabled' ? '模型未启用' : '注入适配器';
    if (profile.execution_mode === 'queued') $('mode-label').textContent += ' · 持久队列';
    $('mode-note').textContent = profile.runtime_mode === 'fixture' ? '当前是 TestClient / lifespan 场景的预设模型替身。用于验证操作流程，未接入真实模型。' : profile.runtime_mode === 'disabled' ? '当前实例未启用模型。请求、草稿和人工确认均保存在本地工作区。' : '当前使用服务端显式配置的模型适配器，调用受宿主预算约束。';
    const locationState = new URLSearchParams(location.hash.slice(1));
    if (profile.permissions?.requests === false || (profile.permissions?.imports && locationState.get('view') === 'library')) {
      await Library.open(); return;
    }
    const requested = locationState.get('request');
    Library.close();
    await loadList();
    const id = items.find(row => row.id === requested)?.id || items[0]?.id;
    if (id) await selectRequest(id); else showEmpty();
  } catch (error) { if (!profile) $('login-error').textContent = error.message; else notice(error.message, true); }
  finally { $('login-button').disabled = false; }
}

function showEmpty() { $('empty-detail').hidden = false; $('detail').hidden = true; $('activity').hidden = true; }
function renderList() {
  $('request-count').textContent = String(items.length);
  const visible = items.filter(row => $('filter').value === 'all' || row.state === $('filter').value);
  $('request-list').replaceChildren();
  for (const row of visible) {
    const card = element('button', undefined, 'request-card' + (row.id === selected ? ' selected' : ''));
    card.type = 'button'; card.dataset.requestId = row.id; card.setAttribute('aria-pressed', String(row.id === selected));
    const top = element('span', undefined, 'card-top'); top.append(element('span', short(row.id), 'short-id'), badge(row.state));
    card.append(top, element('span', row.title, 'card-title'), element('span', 'FastAPI ' + row.version + ' · 修订 ' + row.revision, 'card-version'));
    card.addEventListener('click', () => selectRequest(row.id).catch(error => notice(error.message, true)));
    $('request-list').append(card);
  }
  if (!visible.length) $('request-list').append(element('p', '暂无符合条件的请求', 'empty-list'));
}
async function loadList() {
  const captured = epoch, sequence = ++listSequence;
  const result = await api('/requests');
  if (captured !== epoch || sequence !== listSequence) return;
  items = result.items; renderList();
}
async function selectRequest(id) {
  if (selected !== id && dirty() && !window.confirm('当前草稿修改尚未保存，切换请求将放弃这些修改。')) return;
  if (selected !== id) {
    epoch++; clearTimeout(pollTimer); editor = null; current = null; selected = id; writing = false;
    $('supplement-text').value = ''; $('review-check').checked = false;
    $('detail').hidden = true; $('activity').hidden = true;
    if ($('evidence-dialog').open) $('evidence-dialog').close();
    history.replaceState(null, '', '/#request=' + encodeURIComponent(id));
  }
  notice(''); renderList(); await loadDetail();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (selected && (['running','queued'].includes(current?.state) || pendingRuns.has(selected))) {
    pollTimer = setTimeout(() => loadDetail().catch(error => notice(error.message, true)), 900);
  }
}
async function loadDetail() {
  if (!selected || !profile) return;
  const captured = epoch, id = selected, sequence = ++detailSequence;
  const state = await api('/requests/' + encodeURIComponent(id));
  if (captured !== epoch || id !== selected || sequence !== detailSequence) return;
  if (current && (state.revision < current.revision
      || state.events.at(-1).seq < current.events.at(-1).seq
      || state.models < current.models || state.tools < current.tools)) return;
  renderDetail(state); schedulePoll();
}

function renderDetail(state) {
  const previous = current;
  const hadDirty = dirty();
  current = state;
  $('empty-detail').hidden = true; $('detail').hidden = false; $('activity').hidden = false;
  $('request-short-id').textContent = 'REQUEST ' + short(state.id);
  $('status').textContent = labels[state.state] || state.state; $('status').dataset.state = state.state;
  $('request-title').textContent = state.messages.find(message => message.kind === 'user')?.text.slice(0, 180) || '支持请求';
  $('request-version').textContent = 'FastAPI ' + state.version;
  $('request-revision').textContent = '请求修订 ' + state.revision;
  $('message-count').textContent = state.messages.length + ' 条记录';
  $('messages').replaceChildren();
  for (const message of state.messages) {
    const block = element('article', undefined, 'message'); block.dataset.kind = message.kind;
    const label = message.kind === 'user' ? '支持人员' : message.kind === 'clarify' ? '待补充信息' : '证据核对结果';
    block.append(element('p', label + ' · 修订 ' + message.revision, 'message-label'), element('p', message.text, 'message-text'));
    $('messages').append(block);
  }
  if (!previous || $('supplement-version').value === previous.version) $('supplement-version').value = state.version;
  $('supplement-form').hidden = state.state === 'confirmed';
  $('draft-panel').hidden = !state.draft;
  $('ticket-panel').hidden = !state.ticket;
  if (state.draft) {
    $('draft-version').textContent = '草稿 v' + state.draft.number;
    $('draft-unavailable').hidden = state.draft.available;
    $('draft-content').hidden = !state.draft.available;
    if (state.draft.available) {
      if (!editor || state.state === 'confirmed' || (!hadDirty && editor.digest !== state.draft.digest)) {
        editor = {number:state.draft.number, digest:state.draft.digest, text:state.draft.text, conflict:false};
        $('draft-text').value = state.draft.text; $('review-check').checked = false;
      } else if (editor.digest !== state.draft.digest) {
        editor.conflict = true; $('review-check').checked = false;
      }
      $('citation-list').replaceChildren();
      state.draft.citations.forEach((eid, index) => {
        const button = element('button', '↗ 引用 ' + (index + 1) + ' · ' + eid.slice(0, 11), 'citation');
        button.addEventListener('click', () => showEvidence(eid).catch(error => notice(error.message, true)));
        $('citation-list').append(button);
      });
    } else { editor = null; $('draft-text').value = ''; $('review-check').checked = false; }
  } else { editor = null; $('draft-text').value = ''; $('review-check').checked = false; }
  if (state.ticket) {
    $('ticket-id').textContent = state.ticket.id;
    $('ticket-detail').textContent = '草稿 v' + state.ticket.draft_number + ' · ' + state.ticket.reviewer + ' 确认 · ' + time(state.ticket.created);
  }
  $('model-count').textContent = state.models + ' / 12'; $('model-budget').value = state.models;
  $('tool-count').textContent = state.tools + ' / 18'; $('tool-budget').value = state.tools;
  $('runs').replaceChildren();
  for (const [index, run] of state.runs.entries()) {
    const block = element('div', undefined, 'run-record');
    const top = element('div', undefined, 'run-record-top'); top.append(element('span', '尝试 ' + (index + 1) + ' · 修订 ' + run.revision), badge(run.state));
    block.append(top, element('p', '模型 ' + run.models + '/4 · 工具 ' + run.tools + '/6'), element('p', short(run.id), 'short-id'));
    $('runs').append(block);
  }
  if (!state.runs.length) $('runs').append(element('p', '尚未开始分析', 'subtle'));
  $('tasks-panel').hidden = !state.tasks?.length;
  $('tasks').replaceChildren();
  for (const task of state.tasks || []) {
    const block = element('div', undefined, 'run-record');
    block.append(element('p', '任务 ' + short(task.id) + ' · 修订 ' + task.revision), badge(task.state), element('p', '领取尝试 ' + task.attempts));
    for (const event of task.events) block.append(element('p', (taskLabels[event.kind] || '任务状态更新') + ' · ' + time(event.created) + (reasonLabels[event.reason] ? ' · ' + reasonLabels[event.reason] : '')));
    if (task.reason && reasonLabels[task.reason]) block.append(element('p', reasonLabels[task.reason]));
    $('tasks').append(block);
  }
  $('events').replaceChildren();
  for (const event of state.events) {
    const detail = JSON.parse(event.detail);
    const line = element('li', (eventLabels[event.kind] || event.kind) + (detail.number ? ' · v' + detail.number : ''));
    line.append(element('small', time(event.created) + ' · ' + event.actor));
    $('events').append(line);
  }
  const item = items.find(row => row.id === state.id);
  if (item) { Object.assign(item, {state:state.state, revision:state.revision, version:state.version}); renderList(); }
  updateControls();
}

function updateControls() {
  if (!current || !profile) return;
  const state = current.state, pending = pendingRuns.has(current.id);
  const runReady = ['open','failed','cancelled','limit'].includes(state);
  const modelEnabled = profile.runtime_mode !== 'disabled';
  const quota = current.models < 12 && current.tools < 18;
  $('run').hidden = !runReady && !pending;
  $('run').disabled = writing || pending || !modelEnabled || !quota || state === 'running';
  $('run').textContent = pending ? '分析中…' : state === 'open' ? '开始分析' : '重新尝试';
  $('cancel').hidden = !['running','queued'].includes(state); $('cancel').disabled = writing;
  const descriptions = {
    queued:['请求已排队', '关闭或刷新页面不会取消任务；可以手动停止等待。'], open:['上下文已保存', '准备好后手动开始分析。'], running:['正在核对资料', '当前页面仅查询运行状态，可以随时停止。'],
    needs_info:['等待补充必要信息', '保存下方补充信息后，可继续分析。'], draft:['处理建议已准备', '核对引用、完善草稿，再由审核人员确认。'],
    confirmed:['已完成交付', '工单及其确认版本已保留在工作区。'], failed:['本次运行未完成', '已用额度保留；请核对记录后决定是否重试。'],
    cancelled:['运行已停止', '晚到结果不会覆盖当前请求。'], limit:['本次运行达到上限', '请检查问题或补充有效信息后再尝试。'],
    insufficient_evidence:['暂时没有足够依据', '补充信息或核对软件版本后再分析。']};
  const description = descriptions[state] || ['当前状态', state];
  $('run-heading').textContent = description[0];
  $('run-description').textContent = !quota ? '请求累计额度已用尽，不能通过补充或重试重置。' : !modelEnabled ? '模型未启用，可继续保存上下文。' : description[1];
  $('supplement-submit').disabled = writing;
  const editable = state === 'draft' && current.draft?.available;
  $('draft-text').readOnly = !editable || writing;
  $('save-draft').disabled = writing || !editable || !dirty() || editor?.conflict;
  $('discard-draft').disabled = writing || !editable;
  $('draft-conflict').hidden = !editor?.conflict;
  $('draft-save-state').textContent = editor?.conflict ? '版本冲突' : dirty() ? '有未保存修改' : '已保存';
  const reviewer = profile.role === 'reviewer';
  $('approval-help').textContent = !reviewer ? '当前为支持人员身份，请交由审核人员确认。' : dirty() ? '请先保存修改，再核对保存后的版本。' : '确认绑定当前草稿版本与内容摘要，重复确认只会创建一单。';
  $('review-check').disabled = writing || !editable || !reviewer || dirty() || !!editor?.conflict;
  $('confirm').disabled = $('review-check').disabled || !$('review-check').checked;
}

async function writeOperation(operation, success) {
  if (writing) return;
  const captured = epoch; writing = true; updateControls();
  try {
    await operation();
    if (captured !== epoch) return;
    if (success) success();
    await loadDetail(); await loadList();
  } catch (error) {
    if (captured === epoch) { notice(error.message, true); await loadDetail().catch(() => {}); }
  } finally { if (captured === epoch) { writing = false; updateControls(); } }
}

async function runAnalysis() {
  const id = selected, captured = epoch, revision = current.revision;
  pendingRuns.add(id); updateControls(); schedulePoll(); notice('');
  try { await api('/requests/' + id + (profile.execution_mode === 'queued' ? '/tasks' : '/runs'), {method:'POST', body:{revision}}); }
  catch (error) { if (captured === epoch) notice(error.message, true); }
  finally {
    pendingRuns.delete(id);
    if (captured === epoch) { await loadDetail().catch(error => notice(error.message, true)); await loadList().catch(() => {}); }
  }
}

async function showEvidence(eid) {
  const captured = epoch, id = selected, revision = current.revision;
  const record = await api('/requests/' + id + '/evidence/' + encodeURIComponent(eid));
  if (captured !== epoch || current.revision !== revision) return;
  $('evidence-title').textContent = record.title;
  const source = record.provenance?.origin === 'official_snapshot' ? '官方文档固定快照' : '资料记录';
  $('evidence-meta').textContent = source + ' · FastAPI ' + record.version + ' · SHA256 ' + record.sha256.slice(0, 16);
  $('evidence-body').textContent = record.text;
  $('evidence-dialog').showModal();
}

$('login-form').addEventListener('submit', event => { event.preventDefault(); login($('access-token').value.trim()); });
$('logout').addEventListener('click', () => resetSession());
$('compact-logout').addEventListener('click', () => resetSession());
$('filter').addEventListener('change', renderList);
$('refresh-list').addEventListener('click', () => loadList().catch(error => notice(error.message, true)));
async function openInbox() {
  Library.close(); $('filter').value = 'all'; await loadList();
  if (selected) await loadDetail(); else if (items.length) await selectRequest(items[0].id); else showEmpty();
}
$('inbox-nav').addEventListener('click', () => openInbox().catch(error => notice(error.message, true)));
$('requests-tab').addEventListener('click', () => openInbox().catch(error => notice(error.message, true)));
$('refresh-detail').addEventListener('click', () => loadDetail().catch(error => notice(error.message, true)));
function openNew() { $('create-error').textContent = ''; $('new-dialog').showModal(); }
$('new-request').addEventListener('click', openNew); $('empty-create').addEventListener('click', openNew);
$('close-new').addEventListener('click', () => $('new-dialog').close());
$('close-evidence').addEventListener('click', () => $('evidence-dialog').close());
$('create-form').addEventListener('submit', async event => {
  event.preventDefault(); const captured = epoch; $('create-submit').disabled = true;
  try {
    const created = await api('/requests', {method:'POST', body:{text:$('new-text').value, version:$('new-version').value.trim()}});
    if (captured !== epoch) return;
    $('new-dialog').close(); $('new-text').value = ''; $('filter').value = 'all';
    await loadList(); await selectRequest(created.id);
  } catch (error) { if (captured === epoch) $('create-error').textContent = error.message; }
  finally { $('create-submit').disabled = false; }
});
$('run').addEventListener('click', runAnalysis);
$('cancel').addEventListener('click', () => writeOperation(() => api(profile.execution_mode === 'queued' ? '/tasks/' + current.tasks.find(task => ['queued','running'].includes(task.state)).id + '/cancel' : '/runs/' + current.current_run + '/cancel', {method:'POST'}), () => notice('运行已停止。')));
$('supplement-form').addEventListener('submit', event => {
  event.preventDefault();
  const body = {revision:current.revision, text:$('supplement-text').value, version:$('supplement-version').value.trim()};
  writeOperation(() => api('/requests/' + selected + '/supplements', {method:'POST', body}), () => { $('supplement-text').value = ''; notice('补充已保存，可手动开始新修订的分析。'); });
});
$('draft-text').addEventListener('input', () => { $('review-check').checked = false; updateControls(); });
$('review-check').addEventListener('change', updateControls);
$('discard-draft').addEventListener('click', () => {
  if (dirty() && !window.confirm('放弃当前未保存的修改，载入服务器上的草稿？')) return;
  editor = null; renderDetail(current);
});
$('save-draft').addEventListener('click', () => {
  const body = {revision:current.revision, number:editor.number, text:$('draft-text').value, citations:current.draft.citations};
  writeOperation(() => api('/requests/' + selected + '/draft', {method:'PUT', body}), () => { editor = null; notice('新版草稿已保存，需要重新核对后确认。'); });
});
$('confirm').addEventListener('click', () => {
  const d = current.draft;
  const body = {revision:current.revision, number:d.number, digest:d.digest,
    idempotency_key:'web-' + current.id + '-' + d.number + '-' + d.digest.slice(0, 24)};
  writeOperation(() => api('/requests/' + selected + '/confirm', {method:'POST', body}), () => { $('review-check').checked = false; notice('已创建内部工单。'); });
});
window.addEventListener('beforeunload', event => { if (dirty()) { event.preventDefault(); event.returnValue = ''; } });
if (token) login(token);
