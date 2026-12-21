'use strict';
const byId = id => document.getElementById(id);
let token = '', request = null, currentRun = null, context = 0;
let startKey = null, startBaseline = null, startUnknown = false, cancelUnknown = false;
let runBusy = false, pollTimer = null, pollDeadline = 0;
const pendingForms = new Set();
const print = (id, value) => { byId(id).textContent = JSON.stringify(value, null, 2); };
const status = message => { byId('status').textContent = message; };
async function api(path, body, publicRead = false) {
  const headers = {};
  if (!publicRead) headers.Authorization = 'Bearer ' + token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(path, {method:body === undefined ? 'GET' : 'POST', headers,
      body:body === undefined ? undefined : JSON.stringify(body), cache:'no-store',
      credentials:'omit', redirect:'error', signal:controller.signal});
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(typeof data.detail === 'string' ? data.detail : '请求未被接受');
      error.httpStatus = response.status;
      error.code = data.detail;
      throw error;
    }
    return data;
  } finally { clearTimeout(timeout); }
}
function controls() {
  const changingIdentity = pendingForms.has('connect');
  const creating = pendingForms.has('request-form');
  const running = currentRun?.state === 'running';
  const unresolved = startUnknown || cancelUnknown;
  const runLocked = !request || changingIdentity || creating || runBusy;
  const policyBusy = pendingForms.has('search-form') || pendingForms.has('read-form');
  byId('connect').querySelector('button').disabled = changingIdentity;
  byId('reservation').disabled = !token || !byId('reservation').value || changingIdentity;
  byId('create').disabled = byId('reservation').disabled || creating || runBusy || running || unresolved;
  byId('search').disabled = !request || changingIdentity || creating || policyBusy;
  byId('read').disabled = !request || changingIdentity || creating || policyBusy;
  byId('run').disabled = runLocked || running || unresolved;
  byId('refresh').disabled = runLocked || (!currentRun && !unresolved);
  byId('cancel').disabled = runLocked || !running || unresolved;
}
function handle(form, operation) {
  byId(form).addEventListener('submit', async event => {
    event.preventDefault();
    if (pendingForms.has(form) || event.submitter?.disabled) return;
    pendingForms.add(form);
    controls();
    try { await operation(); }
    finally { pendingForms.delete(form); controls(); }
  });
}
function stopPolling() {
  if (pollTimer !== null) clearTimeout(pollTimer);
  pollTimer = null;
}
function clearPolicyResult() {
  byId('evidence-id').value = '';
  byId('policy-result').textContent = '检索结果和词汇展开记录显示在这里。';
}
function resetRequest() {
  stopPolling();
  context += 1;
  request = currentRun = startKey = startBaseline = null;
  startUnknown = cancelUnknown = runBusy = false;
  pollDeadline = 0;
  byId('request-info').textContent = '尚未创建申请';
  clearPolicyResult();
  byId('run-result').textContent = '运行状态、持久预算和实际转录显示在这里。';
  controls();
}
function clearIdentity() {
  token = '';
  byId('token').value = '';
  const option = document.createElement('option');
  option.value = ''; option.textContent = '请先连接';
  byId('reservation').replaceChildren(option);
  resetRequest();
}
function reportError(error, generation) {
  if (generation !== context) return;
  if (error.httpStatus === 401) {
    clearIdentity();
    status('访问令牌无效或已失效，请重新连接。');
  } else status(error.message);
}
handle('connect', async () => {
  const credential = byId('token').value.trim();
  clearIdentity();
  if (!credential) { status('请输入访问令牌。'); return; }
  token = credential;
  const generation = context;
  try {
    const result = await api('/reservations');
    if (generation !== context) return;
    const rows = Array.isArray(result) ? result : result.items;
    if (!Array.isArray(rows)) throw new Error('订单响应不符合预期');
    byId('reservation').replaceChildren(...rows.map(row => {
      const option = document.createElement('option'); option.value = row.reservation_id;
      option.textContent = row.reservation_id; return option;
    }));
    status(rows.length ? '操作完成' : '当前账号没有可用订单。');
  } catch (error) {
    if (generation === context) token = '';
    reportError(error, generation);
  }
});
byId('reservation').addEventListener('change', () => {
  resetRequest();
  status('订单已切换，请创建验证申请。');
});
handle('request-form', async () => {
  const generation = context;
  const text = byId('request-text').value;
  try {
    const result = await api('/requests', {reservation_id:byId('reservation').value, text});
    if (generation !== context) return;
    resetRequest(); request = result;
    byId('request-info').textContent = '申请 ' + request.request_id + ' · 修订 ' + request.revision;
    byId('query').value = text;
    status('操作完成');
  } catch (error) { reportError(error, generation); }
});
handle('search-form', async () => {
  const generation = context;
  if (!request) return;
  clearPolicyResult();
  try {
    const result = await api(requestPath() + '/policy-search',
      {revision:request.revision, query:byId('query').value, limit:3});
    if (generation !== context) return;
    print('policy-result', result);
    byId('evidence-id').value = result.parents?.[0]?.evidence_id || result.hits?.[0]?.evidence_id || '';
    status('操作完成');
  } catch (error) { reportError(error, generation); }
});
handle('read-form', async () => {
  const generation = context;
  if (!request) return;
  try {
    const result = await api(requestPath() + '/policy-read',
      {revision:request.revision, evidence_id:byId('evidence-id').value});
    if (generation !== context) return;
    print('policy-result', result);
    status('操作完成');
  } catch (error) { reportError(error, generation); }
});
function requestPath() { return '/requests/' + encodeURIComponent(request.request_id); }
function runPath() { return '/agent-runs/' + encodeURIComponent(currentRun.run_id); }
function acceptRun(result) {
  if (!result || typeof result.run_id !== 'string' || typeof result.state !== 'string'
      || result.request_id !== request.request_id || result.revision !== request.revision) {
    throw new Error('运行响应不符合当前申请，请读取持久状态核对。');
  }
  currentRun = result;
  print('run-result', result);
}
async function runOperation(operation) {
  if (runBusy || !request || pendingForms.has('connect') || pendingForms.has('request-form')) return;
  const generation = context;
  stopPolling();
  runBusy = true; controls();
  try { await operation(generation); }
  catch (error) { reportError(error, generation); }
  finally {
    if (generation === context) { runBusy = false; controls(); }
  }
}
function schedulePoll() {
  if (currentRun?.state !== 'running') return;
  if (Date.now() >= pollDeadline) { status('已暂停轮询，可手动查询持久运行状态。'); return; }
  const generation = context;
  pollTimer = setTimeout(() => {
    pollTimer = null;
    if (generation === context) refreshRun(true);
  }, 500);
}
function refreshRun(automatic = false) {
  return runOperation(async generation => {
    try {
      if (startUnknown) {
        // No run ID may be available after a lost start response. Look up the
        // current run without POST; keep the pending key if nothing new is seen.
        const statusResult = await api(requestPath() + '/agent-runs/current');
        if (generation !== context) return;
        if (!statusResult || !Object.hasOwn(statusResult, 'run')) throw new Error('运行查询响应不完整。');
        const result = statusResult.run;
        if (result !== null) acceptRun(result);
        startUnknown = false;
        if (result === null || result.run_id === startBaseline) {
          status('未查到本次启动的运行，再次启动会复用原标识。');
          return;
        }
        startKey = startBaseline = null;
      } else if (currentRun) {
        const result = await api(runPath());
        if (generation !== context) return;
        acceptRun(result);
        cancelUnknown = false;
      } else return;
      if (!automatic) {
        pollDeadline = Date.now() + 65000;
        status('已核对持久运行状态。');
      }
      schedulePoll();
    } catch (error) {
      if (generation !== context) return;
      if (error.httpStatus === 401) return reportError(error, generation);
      status('暂时无法查询运行，请再次查询状态。');
    }
  });
}
byId('run').addEventListener('click', () => runOperation(async generation => {
  if (currentRun?.state === 'running' || startUnknown || cancelUnknown) return;
  if (!startKey) {
    startKey = 'a17-ui-' + crypto.randomUUID();
    startBaseline = currentRun?.run_id ?? null;
  }
  try {
    const result = await api(requestPath() + '/agent-runs', {revision:request.revision, start_key:startKey});
    if (generation !== context) return;
    acceptRun(result);
    startKey = startBaseline = null;
    pollDeadline = Date.now() + 65000;
    status('已启动本地替身。');
    schedulePoll();
  } catch (error) {
    if (generation !== context) return;
    if (error.httpStatus && error.httpStatus < 500 && error.code !== 'run_already_active') {
      reportError(error, generation);
    } else {
      startUnknown = true;
      status('启动结果未确认，请先查询运行状态。');
    }
  }
}));
byId('refresh').addEventListener('click', () => refreshRun());
byId('cancel').addEventListener('click', () => runOperation(async generation => {
  if (currentRun?.state !== 'running' || startUnknown || cancelUnknown) return;
  try {
    const result = await api(runPath() + '/cancel', {});
    if (generation !== context) return;
    acceptRun(result);
    status('已核对取消结果。');
    schedulePoll();
  } catch (error) {
    if (generation !== context) return;
    if (error.httpStatus === 401) return reportError(error, generation);
    cancelUnknown = true;
    status('取消结果未确认，请先查询运行状态。');
  }
}));
controls();
api('/agent-capabilities', undefined, true).then(capabilities => {
  print('capabilities', capabilities);
  const profile = capabilities.query_profile;
  byId('profile').textContent = profile === 'bilingual_glossary_v0'
    ? '当前模式：词汇展开候选 + 原BM25 · 本实例固定'
    : profile === 'raw_bm25' ? '当前模式：原始BM25 · 候选关闭 · 本实例固定' : '检索模式未确认';
  if (profile === 'bilingual_glossary_v0') {
    byId('request-text').maxLength = 1024; byId('query').maxLength = 1024;
  }
}).catch(error => status(error.message));
