"use strict";

const $ = (id) => document.getElementById(id);
const demoAccount = $("authControls").querySelector?.("select#demoAccount");
const state = {token: "", session: null, reservation: null, request: null, candidate: null,
  quote: null, busy: false, unknownSubmit: false, submitKeys: new Map(),
  agentCaps: null, agentRun: null, agentEpoch: 0, agentTimer: null,
  agentKeys: new Map(), agentWriteUnknown: false, policyEpoch: 0, policySeen: new Map()};
const cabins = {economy: "经济舱", business: "商务舱", basic_economy: "基础经济舱"};
const statuses = {open: "待准备", queued: "排队中", needs_info: "需要补充", proposal_ready: "方案就绪",
  quoted: "已报价", draft: "待旅客确认", pending: "待核对", awaiting_confirmation: "待旅客确认",
  confirmed: "旅客已确认", consented: "旅客已确认", committed: "已办理", expired: "已过期",
  invalidated: "已失效", superseded: "已被更新", cancelled: "已取消", rejected: "已拒绝"};
const errors = {authentication_required: "令牌无效，请重新连接。", access_denied: "当前身份无权访问或办理该对象。",
  invalid_request: "请求字段有误，请核对日期、舱位和必填内容。", invalid_argument: "输入不符合办理要求，请核对内容。",
  needs_info: "请补齐所需信息。", policy_denied: "此项变更不符合本实例政策，尚未办理。",
  unsupported_itinerary: "当前仅支持规定范围内的单程单航段订单。", unsupported_cabin: "当前舱位不在支持范围。",
  no_change: "目标与原行程没有变化。", stale_revision: "申请已有新修订，请先恢复最新申请。",
  stale_state: "业务事实正在变化，请重新读取状态后核对。", flight_unavailable: "航班实例已不可用，请重新查询。",
  policy_unavailable: "当前政策无法确认，暂时停止办理。",
  stale_quote: "订单、政策或报价事实已变化，请重新核价并确认。", quote_expired: "方案已过期，请重新核价和确认。",
  digest_mismatch: "方案摘要已变化，请重新读取方案。", confirmation_required: "需要旅客先明确确认这份方案。",
  insufficient_seats: "目标余座不足，请重新查询。", insufficient_funds: "登记礼品卡余额不足，请更换本人登记方式。",
  invalid_payment: "该付款方式不符合本次变更要求。", already_committed: "方案已有提交记录，请核对办理结果。",
  idempotency_conflict: "提交标识与既有操作冲突，请核对已有结果。", storage_unavailable: "暂时无法确认存储状态，请先查询结果。",
  operation_outcome_unavailable: "服务暂时无法确认操作结果。请读取持久状态，避免重复提交。"};
if (demoAccount) errors.authentication_required = "演示身份已失效，请重新选择。";
Object.assign(errors, {evidence_not_observed: "请先对当前申请修订手工检索，再回读已返回的依据。",
  evidence_changed: "政策依据内容已变化，请清理旧结果后重新核验。",
  evidence_unavailable: "当前依据已不可用，请重新查询。", policy_scope_mismatch: "当前政策与索引版本不一致，暂时停止交付。"});

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = String(text);
  if (className) el.className = className;
  return el;
}
function clear(id) { $(id).replaceChildren(); }
function say(message, bad = false) { $("notice").textContent = message; $("notice").className = bad ? "error" : ""; }
function money(cents) { return Number.isFinite(cents) ? `${(cents / 100).toFixed(2)} 模拟元` : "未提供"; }
function labelStatus(value) { return statuses[value] || value || "未提供"; }
function terminal(q) { return ["committed", "expired", "invalidated", "superseded", "cancelled"].includes(q?.status); }
function isConfirmed(q) { return ["confirmed", "consented"].includes(q?.status); }
function line(text, value, target) { const row = node("p"); row.append(node("span", text + "：", "muted"), node("span", value ?? "未提供")); target.append(row); }
function flightText(flight) { return flight ? `${flight.flight_number || ""} · ${flight.origin || ""} → ${flight.destination || ""} · ${flight.date || ""} · ${cabins[flight.cabin] || flight.cabin || ""}` : "未提供"; }

function controls() {
  const connected = Boolean(state.session), role = state.session?.role;
  $("authControls").disabled = state.busy;
  $("travelerControls").disabled = state.busy || role !== "traveler";
  $("lookupControls").disabled = state.busy || !connected || role === "viewer";
  $("ownerControls").hidden = role !== "traveler";
  $("ownerControls").disabled = state.busy || !state.quote || terminal(state.quote) || isConfirmed(state.quote);
  $("operatorControls").hidden = role !== "operator";
  $("operatorControls").disabled = state.busy || !state.quote || !isConfirmed(state.quote) || state.unknownSubmit;
  $("receiptControls").disabled = state.busy || !state.quote || !connected;
  $("loadPolicy").disabled = state.busy || !connected || role === "viewer";
  const available = role === "traveler" && agentEnabled(), record = agentStartRecord();
  $("agentControls").disabled = state.busy || !available;
  $("startAgent").disabled = !available || !agentCanStart() || !state.request || state.request.state === "closed" || Boolean(state.agentRun) || Boolean(record?.unknown) || Boolean(record?.runId);
  $("findAgent").disabled = !available || !state.request;
  $("cancelAgent").disabled = !available || state.agentRun?.state !== "running" || state.agentWriteUnknown;
  $("agentStartKey").textContent = record?.key || "尚未分配";
  $("policyRagPanel").hidden = !policyRetrieverEnabled();
  $("policyQueryControls").disabled = state.busy || role !== "traveler" || !policyRetrieverEnabled() || !state.request;
}
function resetBusiness() {
  clearPolicySearch();
  clearAgentRun(); state.agentKeys.clear(); state.agentCaps = null;
  renderAgentMode();
  $("agentCapability").textContent = "连接后读取本实例能力；未启用时仍可使用原人工流程。";
  $("agentState").textContent = "尚未核对能力";
  $("agentRagHint").hidden = true;
  $("agentExample").textContent = "改到 2024-05-16，HAT008，economy，gift_card_1617909";
  state.reservation = state.request = state.candidate = state.quote = null;
  state.unknownSubmit = false; state.submitKeys.clear();
  $("reservationSelect").replaceChildren(node("option", "请选择订单")); $("reservationSelect").firstChild.value = "";
  $("reservationDetails").textContent = "选择订单后查看原行程。";
  $("requestInfo").textContent = "尚未建立申请"; $("requestState").textContent = "尚无申请";
  $("flightResults").textContent = "尚未查询。"; $("quoteDetails").textContent = "方案将在这里显示。报价本身不会更改订单。";
  $("quoteState").textContent = "尚无方案"; $("receiptDetails").textContent = "暂无办理凭据。";
  for (const id of ["lookupQuoteId", "lookupRequestId", "paymentId", "supplementText", "targetDate", "requestText"]) $(id).value = "";
  $("ownerConsent").checked = $("operatorConsent").checked = false;
  $("paymentHint").textContent = "服务端将核对登记归属；信用卡不在本页显示余额。";
  clear("paymentOptions"); clear("policyDetails");
}
async function request(path, body) {
  const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(path, {method: body === undefined ? "GET" : "POST", credentials: "omit",
      cache: "no-store", redirect: "error", signal: controller.signal,
      headers: {...(state.token ? {Authorization: `Bearer ${state.token}`} : {}),
        ...(body === undefined ? {} : {"Content-Type": "application/json"})},
      ...(body === undefined ? {} : {body: JSON.stringify(body)})});
    const data = await response.json();
    if (!response.ok) { const error = new Error(errors[data.detail] || `操作未完成（HTTP ${response.status}），请核对持久状态。`); error.status = response.status; error.code = data.detail; throw error; }
    return data;
  } finally { clearTimeout(timer); }
}
function invalidateIdentity() {
  state.token = "";
  state.session = null;
  resetBusiness();
  if (demoAccount) demoAccount.value = "";
  $("identity").textContent = demoAccount ? "身份已失效，请重新选择。" : "身份已失效，请重新连接。";
}
async function run(action) {
  if (state.busy) return;
  state.busy = true; controls();
  try { await action(); }
  catch (error) {
    if (error.status === 401) invalidateIdentity();
    say(error.status || error.local ? error.message : "连接中断或响应无法读取，操作结果尚未确认。请先恢复申请、方案或办理结果。", true);
  } finally { state.busy = false; controls(); }
}
function requireRequest() { if (!state.request) { const error = new Error("请先建立或恢复改签申请。"); error.local = true; throw error; } return state.request; }

function agentEnabled() {
  const caps = state.agentCaps;
  return caps?.enabled === true && caps.framework === "langchain-langgraph"
    && (caps.mode === "fixture" || (caps.mode === "deepseek" && caps.provider === "deepseek"
      && caps.model === "deepseek-flash" && caps.real_model_configured === true));
}
function realAgentMode() { return state.agentCaps?.mode === "deepseek"; }
function agentCanStart() { return agentEnabled() && (!realAgentMode() || state.agentCaps.live_calls_enabled === true); }
function renderAgentMode() {
  const real = realAgentMode();
  renderTimelineMode(state.agentRun);
  $("agent-title").textContent = real ? "真实模型 Agent · 受限工具" : "替身 Agent 工程验证";
  $("agentDisclosure").textContent = real
    ? "本实例配置 DeepSeek · deepseek-flash 真实模型。" + (state.agentCaps.live_calls_enabled === true
      ? "已允许显式启动，模型请求可能计费。" : "真实调用尚未启用，启动按钮保持关闭。")
      + "模型只提出查询、补问或报价方案；旅客确认与办理人员提交仍由宿主控制。接入不代表模型正确性已验收。"
    : "本实例的单独改签报价使用本地模型替身。确认后由管理人员提交办理。";
  $("agentFixtureHelp").hidden = real;
  $("agentDeepseekHelp").hidden = !real;
  $("startAgent").textContent = real ? "手动启动真实模型（可能计费）" : "手动启动替身 Agent";
  let mode = agentEnabled() ? "当前使用本地模型替身。" : "";
  if (real) mode = "改签 Agent 已配置 DeepSeek。";
  if (state.agentCaps?.aftersales_real_model_configured) mode = state.agentCaps.flight_discovery
    ? "选航和退改比较使用 DeepSeek。" : "退改比较使用 DeepSeek。";
  $("runtimeFooter").textContent = mode + "订单与付款均为本地模拟。";
  if (!real) { clear("agentFinancialUsage"); $("agentFinancialUsage").hidden = true; }
}
function providerMoney(value) { return Number.isSafeInteger(value) && value >= 0 ? `$${(value / 1000000).toFixed(6)} USD` : "未提供"; }
function renderProviderBudget(budget, attempts = []) {
  const box = $("agentFinancialUsage"); clear("agentFinancialUsage"); box.hidden = !realAgentMode();
  if (!realAgentMode()) return;
  if (!budget || typeof budget !== "object") { box.append(node("p", "真实模型费用账本尚未提供；宿主仍负责调用与费用门禁。")); return; }
  line("实例模型请求", `${budget.attempts_reserved ?? "未提供"} / ${budget.max_attempts ?? "未提供"}`, box);
  line("剩余请求 / 未知结果", `${budget.attempts_remaining ?? "未提供"} / ${budget.unknown_attempts ?? "未提供"}`, box);
  line("已占用费用上限", `${providerMoney(budget.charged_microusd)} / ${providerMoney(budget.max_cost_microusd)}`, box);
  line("完成请求估算 / 待定预留", `${providerMoney(budget.settled_estimate_microusd)} / ${providerMoney(budget.unresolved_reserved_microusd)}`, box);
  line("剩余额度", providerMoney(budget.remaining_microusd), box);
  box.append(node("p", "费用为宿主按固定价格快照估算与保守预留，不是服务商账单。未知请求继续占用预算；页面不会自动重试。", "muted"));
  if (Array.isArray(attempts) && attempts.length) {
    const details = node("details"); details.append(node("summary", "本运行真实请求与用量"));
    for (const [index, attempt] of attempts.slice(0, 8).entries()) {
      const row = node("div"), usage = attempt.usage;
      line(`请求 ${index + 1}`, attempt.state, row);
      line("输入 / 缓存输入 / 输出 tokens", usage ? `${usage.input_tokens ?? "未提供"} / ${usage.cached_input_tokens ?? "未提供"} / ${usage.output_tokens ?? "未提供"}` : "用量未确认；继续保留保守预留", row);
      line("本请求费用占用", providerMoney(attempt.charged_microusd), row);
      details.append(row);
    }
    box.append(details);
  }
}
function policyRetrieverEnabled() { return state.agentCaps?.policy_retriever === "bm25-parent-child-v1"; }
function policyNotice(message, bad = false) {
  $("policyQueryNotice").textContent = message; $("policyQueryNotice").className = bad ? "small error" : "small";
}
function clearPolicySearch() {
  state.policyEpoch += 1; state.policySeen.clear();
  for (const id of ["policySearchResults", "policyReadResult", "policyEvidenceOptions"]) clear(id);
  $("policyEvidenceId").value = ""; $("policyQuery").value = "";
  policyNotice("请先建立或恢复本人申请，再显式查询。");
}
function policyContext() {
  return {epoch: state.policyEpoch, token: state.token, requestId: state.request?.request_id, revision: state.request?.revision};
}
function samePolicyContext(context) {
  return context.epoch === state.policyEpoch && context.token === state.token && state.session?.role === "traveler"
    && policyRetrieverEnabled() && context.requestId === state.request?.request_id && context.revision === state.request?.revision;
}
async function currentPolicyRequest(context) {
  const live = await request(`/requests/${encodeURIComponent(context.requestId)}`);
  if (!samePolicyContext(context)) return false;
  if (live.revision !== context.revision) {
    showRequest(live); clearQuoteForRevision(); policyNotice("申请已有新修订，旧检索结果未显示。请按当前修订重新查询。", true); return false;
  }
  return true;
}
function renderPolicyRecord(evidence, target, {manual = false, expanded = false} = {}) {
  const card = node("details", undefined, "policy-record"); card.open = expanded;
  const title = Array.isArray(evidence.title_path) ? evidence.title_path.join(" / ") : "政策原文";
  card.append(node("summary", `${evidence.record_type === "parent" ? "父章" : "子片段"} · ${title}`));
  if (Number.isFinite(evidence.score)) line("BM25 分数", evidence.score.toFixed(6), card);
  line("依据 ID", evidence.evidence_id, card); line("父章 ID", evidence.parent_evidence_id || evidence.evidence_id, card);
  line("政策版本", evidence.policy_version, card); line("来源 / 权威类型", `${evidence.source_id || "未提供"} / ${evidence.authority_kind || "未提供"}`, card);
  line("原始字符区间", `[${evidence.char_start}, ${evidence.char_end})`, card);
  line("UTF-8 字节区间", `[${evidence.utf8_byte_start}, ${evidence.utf8_byte_end})`, card);
  line("原始行号", `${evidence.line_start}–${evidence.line_end}`, card);
  card.append(node("pre", evidence.text || "原文未提供"));
  if (manual) {
    const button = node("button", "回读此原文", "secondary"); button.type = "button";
    button.addEventListener("click", () => run(async () => { $("policyEvidenceId").value = evidence.evidence_id; await readManualPolicy(evidence.evidence_id); }));
    card.append(button);
  }
  target.append(card);
}
function renderPolicySearch(result, target, {manual = false} = {}) {
  target.replaceChildren(); const metadata = node("div", undefined, "policy-search-meta");
  line("检索器 / 索引版本", `${result.retriever || "未提供"} / ${result.index_version || "未提供"}`, metadata);
  line("政策版本", result.policy_version, metadata); line("来源 SHA256", result.source_sha256, metadata);
  if (typeof result.query === "string") line("原样查询", result.query, metadata);
  line("字面词处理", JSON.stringify(result.query_processing || {}), metadata);
  line("父章上下文字符数", `${result.context_characters ?? "未提供"} / 6000`, metadata);
  target.append(metadata);
  if (result.status === "empty" || !result.hits?.length) target.append(node("p", "未命中字面片段。空命中不能证明政策没有这条规则；可使用原文关键词再次手工查询。", "small"));
  else {
    target.append(node("h4", "命中子片段（分数只表示词法相关性）"));
    for (const hit of result.hits) renderPolicyRecord(hit, target, {manual, expanded: true});
    target.append(node("h4", "扩展父章（保留原始全文与偏移）"));
    for (const parent of result.parents || []) renderPolicyRecord(parent, target, {manual});
  }
  if (result.omitted_parent_ids?.length) target.append(node("p", "以下父章因上下文上限未附，结果并不完整：" + result.omitted_parent_ids.join("、"), "small"));
  if (Array.isArray(result.limitations)) for (const limitation of result.limitations) target.append(node("p", limitation, "small muted"));
}
async function readManualPolicy(identifier) {
  if (!state.policySeen.has(identifier)) throw agentLocalError("请先手工检索，再选择本修订已返回的依据 ID。");
  const context = policyContext(), expected = state.policySeen.get(identifier);
  try {
    const result = await request(`/requests/${encodeURIComponent(context.requestId)}/policy-read`, {revision: context.revision, evidence_id: identifier});
    if (!samePolicyContext(context) || !await currentPolicyRequest(context)) return;
    const record = result.evidence;
    if (!record || record.evidence_id !== identifier || record.policy_version !== expected.policy_version
      || record.source_sha256 !== expected.source_sha256 || record.text_sha256 !== expected.text_sha256 || record.text !== expected.text) {
      throw agentLocalError("政策回读与已见内容不一致，未交付该原文。");
    }
    clear("policyReadResult"); $("policyReadResult").append(node("h4", "已重新核验的原文"));
    renderPolicyRecord(record, $("policyReadResult"), {expanded: true}); policyNotice("已回读当前修订的原文；没有触发 Agent 或模型。");
  } catch (error) {
    if (!samePolicyContext(context)) return;
    clearPolicySearch(); policyNotice("原文回读未完成，旧检索内容已清空。请核对当前政策后重新查询。", true); throw error;
  }
}
function agentStartRecord() {
  return state.request ? state.agentKeys.get(`${state.request.request_id}:${state.request.revision}`) : null;
}
function agentNotice(message, bad = false) {
  $("agentNotice").textContent = message; $("agentNotice").className = bad ? "small error" : "small";
}
function stopAgentPolling() {
  if (state.agentTimer !== null) clearTimeout(state.agentTimer);
  state.agentTimer = null;
}
function clearAgentRun() {
  stopAgentPolling(); state.agentEpoch += 1; state.agentRun = null; state.agentWriteUnknown = false;
  $("lookupAgentRunId").value = ""; $("agentStartKey").textContent = "尚未分配";
  $("agentState").textContent = agentEnabled() ? "尚无运行" : "未启用";
  $("agentSummary").textContent = "尚无运行。";
  renderTimeline(null);
  $("agentEvents").textContent = "尚无事件。"; $("agentDispatches").textContent = "尚无调用。";
  clear("agentPolicyEvidence");
  clear("agentBudget");
  if (realAgentMode()) renderProviderBudget(state.agentCaps?.provider_budget);
  agentNotice("仅旅客可为当前已保存申请显式启动。页面加载和状态查询不会启动运行。");
}
function agentContext() {
  return {epoch: state.agentEpoch, token: state.token,
    requestId: state.request?.request_id || null, revision: state.request?.revision || null};
}
function sameAgentContext(context) {
  return context.epoch === state.agentEpoch && context.token === state.token && state.session?.role === "traveler"
    && context.requestId === (state.request?.request_id || null) && context.revision === (state.request?.revision || null);
}
function agentLocalError(message) { const error = new Error(message); error.local = true; return error; }
function clearQuoteForRevision() {
  state.quote = null; state.unknownSubmit = false; $("lookupQuoteId").value = "";
  $("quoteState").textContent = "需重新核对"; $("quoteDetails").textContent = "申请已变化，请读取当前方案或重新核价。";
  $("receiptDetails").textContent = "请按当前方案核对办理结果。";
  $("ownerConsent").checked = $("operatorConsent").checked = false;
}
async function loadAgentCapabilities() {
  const token = state.token, epoch = state.agentEpoch;
  try {
    const caps = await request("/agent-capabilities");
    if (token !== state.token || epoch !== state.agentEpoch) return;
    state.agentCaps = caps;
    renderAgentMode();
    renderProviderBudget(caps.provider_budget);
    $("agentRagHint").hidden = !policyRetrieverEnabled();
    $("agentExample").textContent = policyRetrieverEnabled()
      ? "Change flight to 2024-05-16 HAT008 economy gift_card_1617909"
      : "改到 2024-05-16，HAT008，economy，gift_card_1617909";
    $("agentCapability").textContent = agentEnabled()
      ? (realAgentMode() ? "本实例使用 DeepSeek · deepseek-flash · langchain-langgraph。" : "本实例已启用 fixture · langchain-langgraph。")
        + "单次模型 4 / 工具 6，申请累计 12 / 18；每次运行时限 60 秒。"
      : "当前实例未启用受支持的 Agent，可继续使用人工查询、核价和确认。";
  } catch (error) {
    if (token !== state.token || epoch !== state.agentEpoch) return;
    state.agentCaps = {enabled: false};
    renderAgentMode();
    $("agentCapability").textContent = "当前实例未提供可用的替身 Agent 能力；原人工流程可继续使用。";
  }
  $("agentState").textContent = agentEnabled() ? "尚无运行" : "未启用";
}
function renderTimelineMode(record) {
  const budget = record?.provider_budget || state.agentCaps?.provider_budget;
  $("timelineMode").textContent = realAgentMode()
    ? `DeepSeek · 实例待结算预占 ${providerMoney(budget?.unresolved_reserved_microusd)} · 已结算估算 ${providerMoney(budget?.settled_estimate_microusd)}`
    : state.agentCaps?.mode === "fixture" ? "Fixture 本地替身 · 0 外部模型调用 · $0.00" : "等待识别运行模式。";
}

function toolSummary(result, dispatch) {
  const data = result?.data;
  if (result?.reason) return result.reason;
  if (data?.quote_id) return `方案 ${data.quote_id} · 差额 ${money(data.proposal?.delta_cents)}`;
  if (data?.reservation_id) return `订单 ${data.reservation_id} · ${data.origin} → ${data.destination}`;
  if (data?.hits) return `命中 ${data.hits.length} 条政策依据`;
  if (data?.items) return `${data.items.length} 个候选`;
  if (data?.evidence?.evidence_id) return data.evidence.evidence_id;
  if (result?.artifact_ref) return "长结果已外置";
  return dispatch?.result_bytes != null ? `返回 ${dispatch.result_bytes} B` : "等待反馈详情";
}

function renderContextMeter(record, transcript, tools) {
  const meter = $("agentContextMeter"), box = $("timelineBudget");
  const stats = record?.context_telemetry;
  meter.value = 0;
  meter.className = "";
  if (!stats && !transcript.length) {
    box.textContent = "等待上下文数据。";
    return;
  }
  // Older hosts persist the final answer too. Exclude it from the input estimate.
  const input = transcript.at(-1)?.role === "assistant" ? transcript.slice(0, -1) : transcript;
  const used = stats?.effective_bytes ?? new TextEncoder().encode(JSON.stringify(input)).length;
  const level = stats?.watermark || (used > 120000 ? "exceeded" : used > 108000 ? "summarize_history"
    : used >= 96000 ? "trim_tool_outputs" : "normal");
  const labels = {normal: "正常 <80%", trim_tool_outputs: "工具裁剪 80%~90%",
    summarize_history: "历史摘要 >90%", exceeded: "超限 · 已阻断"};
  meter.value = used;
  meter.className = level;
  const quotes = new Set(), evidence = new Set();
  const retained = stats?.preserved_ids ? new Set(stats.preserved_ids) : null;
  function collect(value) {
    if (!value || typeof value !== "object") return;
    for (const [key, item] of Object.entries(value)) {
      if (key === "quote_id" && item && (!retained || retained.has(item))) quotes.add(item);
      if (key === "evidence_id" && item && (!retained || retained.has(item))) evidence.add(item);
      if (key === "evidence_ids" && Array.isArray(item)) {
        for (const id of item) if (!retained || retained.has(id)) evidence.add(id);
      }
      collect(item);
    }
  }
  tools.forEach(tool => collect(tool.content));
  const counts = !tools.length && retained?.size ? "等待明细" : `报价 ${quotes.size} · 依据 ${evidence.size}`;
  box.textContent = `${stats ? "" : "估算 "}${used} B / 120 KB · ${(used / 1200).toFixed(1)}% · `
    + `${stats ? "原始水位" : "估算水位"} ${labels[level] || "未知"} · 保留 ${counts}`;
}

function renderTimeline(record) {
  const saved = state.request;
  $("timelineRequest").textContent = record && saved
    ? `${saved.reservation_id} · 修订 ${record.revision} · ${saved.text || "未填写文字需求"}` : "等待载入运行。";
  const transcript = record?.transcript || [];
  const tools = transcript.filter(item => item.role === "tool");
  const steps = record?.timeline?.length ? record.timeline : record?.dispatches || [];
  const dispatches = steps.filter(item => item.kind === "tool");
  const track = $("timelineTools");
  track.replaceChildren();
  const labels = {ok: "成功", completed: "已返回", reserved_unknown: "待核实", empty: "无结果", unavailable: "不可用"};
  const count = Math.max(tools.length, dispatches.length);
  if (!count) track.textContent = "尚无调用。";
  for (let i = 0; i < count; i++) {
    const tool = tools[i], result = tool?.content, dispatch = dispatches[i];
    const status = result?.status || dispatch?.state;
    const row = node("div", undefined, "run-tool");
    row.append(node("code", tool?.name || result?.tool || `工具 ${i + 1}`),
      node("span", labels[status] || labelStatus(status), "pill"), node("span", toolSummary(result, dispatch)));
    track.append(row);
  }
  renderContextMeter(record, transcript, tools);
  const outcome = $("timelineOutcome");
  if (!record) outcome.textContent = "尚无结论。";
  else if (record.state === "proposal_ready") outcome.textContent = `方案 ${record.action?.quote_id || ""} 已准备，请核对报价并确认。尚未办理。`;
  else outcome.textContent = [$("agentState").textContent, record.action?.message].filter(Boolean).join(" · ");
  renderTimelineMode(record);
}

function renderAgentRun(runData) {
  state.agentRun = runData; state.agentWriteUnknown = false;
  const blocked = runData.delivery_blocked === true || runData.policy_stale === true;
  $("lookupAgentRunId").value = runData.run_id;
  const labels = {running: "运行中", proposal_ready: "方案就绪", needs_info: "需要补充", completed: "已结束",
    failed: "失败", limit: "预算或时限停止", cancelled: "已取消", unknown: "结果未知"};
  $("agentState").textContent = blocked ? "交付阻断" : labels[runData.state] || "状态待核对";
  renderTimeline(blocked || runData.stale ? null : runData);
  clear("agentSummary"); const box = $("agentSummary");
  line("运行 ID", runData.run_id, box); line("申请 / 修订", `${runData.request_id} / ${runData.revision}`, box);
  // Real-model prose can contradict the host quote. Show the structured quote
  // card for this state and keep the raw model response in the run record.
  const showMessage = runData.state !== "proposal_ready" || !realAgentMode();
  if (!blocked && showMessage && typeof runData.action?.message === "string") box.append(node("p", runData.action.message));
  clear("agentPolicyEvidence");
  if (!blocked && runData.action?.host_policy_evidence) {
    $("agentPolicyEvidence").append(node("h3", "Agent 检索依据（经宿主核验）"));
    const context = node("div"); renderPolicySearch(runData.action.host_policy_evidence, context); $("agentPolicyEvidence").append(context);
  }
  clear("agentBudget"); const counters = runData.counters || {};
  if (realAgentMode()) renderProviderBudget(runData.provider_budget || state.agentCaps?.provider_budget, runData.provider_usage);
  for (const [label, field, maximum] of [[realAgentMode() ? "本次真实模型" : "本次替身模型", "models", 4], ["本次工具", "tools", 6], ["申请累计模型", "total_models", 12], ["申请累计工具", "total_tools", 18]]) {
    const card = node("div", label, "budget-item"), used = counters[field];
    card.append(node("strong", `${Number.isInteger(used) && used >= 0 ? used : "未提供"} / ${maximum}`)); $("agentBudget").append(card);
  }
  for (const [id, rows, empty] of [["agentEvents", runData.events, "尚无事件。"], ["agentDispatches", runData.dispatches, "尚无调用。"]]) {
    clear(id);
    if (!Array.isArray(rows) || !rows.length) { $(id).textContent = empty; continue; }
    for (const [index, item] of rows.slice(-20).entries()) {
      const details = node("details"), title = item.event || item.kind || item.state || item.status || "记录";
      details.append(node("summary", `${index + 1} · ${title}`), node("pre", JSON.stringify(item, null, 2).slice(0, 3000))); $(id).append(details);
    }
  }
  const messages = {running: "正在通过 GET 轮询持久状态；取消会阻止迟到结果交付。", proposal_ready: "宿主方案已就绪。请在上方核对、明确确认，再由办理人员提交。",
    needs_info: "请补充条件并点击“保存补充”，形成新修订后再手动启动。累计预算不重置。",
    completed: realAgentMode() ? "本次模型运行已结束。请核对实际消息与引用；结束状态不表示已办理。" : "本次运行已结束。替身结果仅用于工程验证。", failed: "运行已停止。先核对事件和持久状态，不自动重放调用。",
    limit: "已按预算或时限停止；已占用调用不会退回，申请累计预算不重置。", cancelled: "取消已持久保存，迟到结果不会替代已取消状态。",
    unknown: "存在结果未知的调用，预算仍保留；页面不会自动重放。"};
  agentNotice(blocked ? "当前政策已失效、变化或无法核验，旧方案与引用不再交付。请先核对政策和持久状态。"
    : messages[runData.state] || "请读取持久状态核对运行。", blocked || ["failed", "limit", "unknown"].includes(runData.state));
}
async function readAndDeliverAgent(runId, context, {adopt = false, projection = null} = {}) {
  const data = projection || await request(`/agent-runs/${encodeURIComponent(runId)}`);
  if (!sameAgentContext(context)) return null;
  if (!adopt && (data.request_id !== context.requestId || data.revision !== context.revision)) throw agentLocalError("运行与当前申请或修订不匹配，未显示旧结果。");
  let live = await request(`/requests/${encodeURIComponent(data.request_id)}`), quote = null, reservation = null;
  if (!sameAgentContext(context)) return null;
  const blocked = data.delivery_blocked === true || data.policy_stale === true;
  if (!blocked && data.state === "proposal_ready" && typeof data.action?.quote_id === "string") quote = await request(`/quotes/${encodeURIComponent(data.action.quote_id)}`);
  if (!sameAgentContext(context)) return null;
  if (adopt) reservation = await request(`/reservations/${encodeURIComponent(live.reservation_id)}`);
  if (!sameAgentContext(context)) return null;
  if (quote) live = await request(`/requests/${encodeURIComponent(data.request_id)}`);
  if (!sameAgentContext(context)) return null;
  if (live.revision !== data.revision) {
    if (state.request?.request_id === live.request_id) { showRequest(live); clearQuoteForRevision(); }
    agentNotice("申请已有新修订，旧运行结果未显示。请恢复当前申请后核对。", true); controls(); return null;
  }
  if (quote && (quote.request_id !== live.request_id || quote.proposal?.request_revision !== live.revision || live.quote_id !== quote.quote_id)) {
    throw agentLocalError("方案已不属于当前申请修订，未显示旧方案。请按申请恢复最新状态。");
  }
  if (adopt && (context.requestId !== live.request_id || context.revision !== live.revision)) clearQuoteForRevision();
  if (adopt) { showRequest(live); showReservation(reservation); }
  else { state.request = live; $("requestState").textContent = labelStatus(live.state); }
  const record = agentStartRecord(); if (record) { record.unknown = false; record.runId = data.run_id; }
  if (blocked) {
    clearQuoteForRevision(); clearPolicySearch(); clear("policyDetails");
    $("quoteState").textContent = "交付阻断";
    $("quoteDetails").textContent = "当前政策无法核验，已清除旧方案与引用。请先核对政策状态。";
  }
  renderAgentRun(data); if (quote) showQuote(quote); controls();
  return agentContext();
}
function scheduleAgentPoll(context) {
  stopAgentPolling();
  if (!sameAgentContext(context) || state.agentRun?.state !== "running") return;
  state.agentTimer = setTimeout(async () => {
    state.agentTimer = null;
    if (!sameAgentContext(context)) return;
    if (state.busy) { scheduleAgentPoll(context); return; }
    try {
      const next = await readAndDeliverAgent(state.agentRun.run_id, context);
      if (next) scheduleAgentPoll(next);
    } catch (error) {
      if (!sameAgentContext(context)) return;
      if (error.status === 401) invalidateIdentity();
      agentNotice("状态查询已暂停。请按运行 ID 或当前申请恢复；不会自动重新启动。", true); controls();
    }
  }, 400);
}

function passengerScope(count, reservation) {
  if (!Number.isInteger(count) || count < 1) return "人数待核对";
  const scope = `整单 ${count} 位乘机人`;
  const people = reservation?.passengers;
  if (state.session?.role !== "traveler" || !Array.isArray(people) || people.length !== count) return scope;
  const mask = value => Array.from(typeof value === "string" ? value.trim() : "")[0]?.toUpperCase();
  const labels = people.map(person => [mask(person?.first_name), mask(person?.last_name)]);
  if (labels.some(parts => !parts.every(Boolean))) return scope;
  return scope + "（" + labels.map(parts => parts.map(initial => initial + "***").join(" ")).join("、") + "）";
}

function proposalPassengerScope(p) {
  const r = state.reservation;
  const matches = r && p.reservation_id === r.reservation_id && Number.isInteger(p.read_versions?.reservation)
    && p.read_versions.reservation === r.version && p.owner_id && p.owner_id === state.session?.owner_id;
  return passengerScope(p.party_size, matches ? r : null);
}

function showReservation(r) {
  state.reservation = r; clear("reservationDetails");
  $("reservationSelect").value = r.reservation_id;
  const box = $("reservationDetails"), flights = r.flights || r.reservation?.flights || [];
  line("订单", r.reservation_id, box);
  flights.forEach((f) => box.append(node("p", flightText({...f, cabin: f.cabin || r.cabin}))));
  line("乘机人", passengerScope(r.party_size ?? r.passengers?.length, r), box);
  if (cabins[r.cabin] && r.cabin !== "basic_economy") $("targetCabin").value = r.cabin;
  const methods = r.payment_methods || r.available_payment_methods || [];
  const entries = Array.isArray(methods) ? methods.map((m) => [m.id || m.payment_id, m]) : Object.entries(methods);
  clear("paymentOptions");
  const descriptions = [];
  for (const [id, m] of entries) {
    if (!id || !["gift_card", "credit_card"].includes(m.source || m.kind)) continue;
    const option = node("option"); option.value = id; $("paymentOptions").append(option);
    descriptions.push(`${id}（${(m.source || m.kind) === "gift_card" ? "礼品卡" + (Number.isFinite(m.balance_cents) ? " · 余额 " + money(m.balance_cents) : "") : "信用卡"}${m.last_four ? " · 尾号 " + m.last_four : ""}）`);
  }
  $("paymentHint").textContent = descriptions.length ? "登记方式：" + descriptions.join("；") : "填写本人已登记方式 ID，服务端会再次核对归属及适用性。";
}
function showRequest(r) {
  if (state.request?.request_id !== r.request_id || state.request?.revision !== r.revision) { clearAgentRun(); clearPolicySearch(); }
  state.request = r; state.candidate = null;
  $("requestState").textContent = labelStatus(r.state);
  $("requestInfo").textContent = `申请 ${r.request_id} · 修订 ${r.revision}`;
  $("lookupRequestId").value = r.request_id;
  $("flightResults").textContent = "请按当前修订查询目标航班。";
}
function showEvidence(items, target) {
  for (const evidence of items || []) {
    const details = node("details"), summary = node("summary", evidence.evidence_id || "政策原文");
    details.append(summary, node("p", evidence.policy_version || "", "mono small"), node("pre", evidence.text || "原文未提供"));
    if (Number.isInteger(evidence.char_start)) details.append(node("p", `原文字符区间 [${evidence.char_start}, ${evidence.char_end})`, "small muted"));
    target.append(details);
  }
}
function showQuote(q) {
  state.quote = q; state.unknownSubmit = false;
  $("lookupQuoteId").value = q.quote_id;
  $("quoteState").textContent = labelStatus(q.status);
  $("ownerConsent").checked = $("operatorConsent").checked = false;
  clear("quoteDetails"); const box = $("quoteDetails"), p = q.proposal || {};
  line("方案 ID", q.quote_id, box); line("申请修订", p.request_revision, box);
  line("原行程", flightText(p.old_flight), box); line("目标行程", flightText(p.new_flight), box);
  line("办理范围", proposalPassengerScope(p), box); line("原票价 / 每人", money(p.old_fare_cents), box); line("目标票价 / 每人", money(p.new_fare_cents), box);
  const delta = p.delta_cents;
  box.append(node("p", Number.isFinite(delta) ? `${delta > 0 ? "需补差" : delta < 0 ? "应退差" : "无差额"} ${money(Math.abs(delta))}` : "差额未提供", "fare"));
  line("登记付款方式", p.payment_id, box); line("政策版本", p.policy_version, box);
  line("有效期", typeof q.expires_at === "number" ? new Date(q.expires_at * 1000).toLocaleString("zh-CN") : q.expires_at, box);
  line("方案摘要", q.digest, box); showEvidence(p.evidence, box);
  $("receiptDetails").textContent = "报价未等于办理；可按方案 ID 核对办理结果。";
}
function showReceipt(result) {
  const receipt = result.receipt || (result.receipt_id ? result : null);
  clear("receiptDetails"); const box = $("receiptDetails");
  if (!receipt) { box.append(node("p", "尚无已提交凭据。未确认办理成功，请保留方案 ID 并核对。")); return; }
  line("办理状态", labelStatus(receipt.status), box); line("凭据", receipt.receipt_id, box);
  line("订单", receipt.reservation_id, box); line("方案", receipt.quote_id, box);
  line("带符号差额", money(receipt.signed_delta_cents), box);
  if (receipt.replayed) box.append(node("p", "返回既有凭据，没有新增一次交易。"));
  if (state.quote) state.quote.status = "committed";
  $("quoteState").textContent = "已办理";
}

async function connectIdentity(getToken) {
  state.session = null;
  state.token = "";
  resetBusiness();
  $("identity").textContent = "正在核对新身份。";
  state.token = await getToken();
  state.session = await request("/session");
  const s = state.session;
  const role = s.role === "traveler" ? "旅客" : s.role === "operator" ? (demoAccount ? "管理人员" : "办理人员") : "只读身份";
  $("identity").textContent = demoAccount ? `已连接${role}。` : `${s.user_id} · ${role} · ${s.workspace}`;
  await loadAgentCapabilities();
  if (s.role === "operator" && state.agentCaps?.aftersales_cases) say("可在「待办理方案」查看旅客已确认的方案。");
  else say(s.role === "operator" ? `已连接${role}。请读取旅客提供的方案 ID，确认后再办理。` : "身份已连接，请读取本人订单。");
}

if (demoAccount) {
  const accountKey = "airline-demo-account";
  const switchAccount = () => run(async () => {
    const account = demoAccount.value;
    try {
      await connectIdentity(async () => (await request("/demo-session", {account})).token);
    } catch (error) {
      if (!state.session) {
        demoAccount.value = "";
        $("identity").textContent = "身份连接未完成，请重新选择。";
      }
      throw error;
    }
    try { sessionStorage.setItem(accountKey, account); } catch { /* Selection still works without storage. */ }
  });
  demoAccount.addEventListener("change", switchAccount);
  document.addEventListener("DOMContentLoaded", () => {
    try { demoAccount.value = sessionStorage.getItem(accountKey) || ""; } catch { /* Use the default below. */ }
    if (!demoAccount.value) demoAccount.value = "traveler";
    switchAccount();
  }, {once: true});
}

$("loginForm")?.addEventListener("submit", (event) => { event.preventDefault(); run(async () => {
  const token = $("token").value.trim();
  if (!token) { say("请填写本实例令牌。", true); return; }
  $("token").value = "";
  await connectIdentity(() => token);
}); });
$("logout")?.addEventListener("click", () => { state.token = ""; state.session = null; resetBusiness(); $("token").value = ""; $("identity").textContent = "已退出，页面中的业务信息已清除。"; say("请重新连接身份。"); controls(); });
$("loadOrders").addEventListener("click", () => run(async () => {
  const result = await request("/reservations"); $("reservationSelect").replaceChildren(node("option", "请选择订单")); $("reservationSelect").firstChild.value = "";
  for (const r of result.items || []) { const option = node("option", `${r.reservation_id} · ${r.origin || ""} → ${r.destination || ""} · ${cabins[r.cabin] || r.cabin || ""}`); option.value = r.reservation_id; $("reservationSelect").append(option); }
  say(result.items?.length ? "请选择需要变更的本人订单。" : "当前身份没有可见订单。");
}));
async function loadSelectedReservation(id) {
  clearAgentRun(); clearPolicySearch();
  state.reservation = state.request = state.candidate = state.quote = null; state.unknownSubmit = false;
  $("reservationDetails").textContent = id ? "正在读取所选订单。" : "选择订单后查看原行程。"; clear("paymentOptions");
  $("paymentHint").textContent = "服务端将核对登记归属；信用卡不在本页显示余额。";
  $("quoteDetails").textContent = "已切换订单，请建立新申请。"; $("quoteState").textContent = "尚无方案";
  $("requestInfo").textContent = "尚未建立申请"; $("requestState").textContent = "尚无申请";
  $("lookupRequestId").value = $("lookupQuoteId").value = $("paymentId").value = "";
  $("flightResults").textContent = "尚未查询。"; $("receiptDetails").textContent = "暂无办理凭据。";
  if (!id) { say("请选择订单。"); return; }
  showReservation(await request(`/reservations/${encodeURIComponent(id)}`)); say("原订单已读取，尚未修改。");
}
$("reservationSelect").addEventListener("change", () => run(() => loadSelectedReservation($("reservationSelect").value)));
$("createRequest").addEventListener("click", () => run(async () => {
  if (!state.reservation) { say("请先读取本人订单。", true); return; }
  showRequest(await request("/requests", {reservation_id: state.reservation.reservation_id, text: $("requestText").value}));
  state.quote = null; $("lookupQuoteId").value = ""; $("quoteState").textContent = "尚无方案"; $("receiptDetails").textContent = "暂无办理凭据。";
  $("quoteDetails").textContent = "申请已建立，请查询和核算目标方案。"; say("申请已保存，订单尚未修改。");
}));
$("supplement").addEventListener("click", () => run(async () => {
  const r = requireRequest(), text = $("supplementText").value.trim(); if (!text) { say("请填写补充内容。", true); return; }
  showRequest(await request(`/requests/${encodeURIComponent(r.request_id)}/supplements`, {revision: r.revision, text}));
  state.quote = null; $("lookupQuoteId").value = ""; $("quoteDetails").textContent = "补充已保存，原方案需要重新核价。"; $("quoteState").textContent = "需重新核价"; say("已保存新修订，请重新查询目标航班。");
}));
$("searchFlights").addEventListener("click", () => run(async () => {
  const r = requireRequest(); const result = await request(`/requests/${encodeURIComponent(r.request_id)}/flights`, {target_date: $("targetDate").value || null, cabin: $("targetCabin").value, limit: 10});
  state.candidate = null; clear("flightResults");
  if (result.status === "needs_info") { $("flightResults").append(node("p", "需要补充：" + (result.missing || []).join("、"))); say("请补充目标日期等条件。"); return; }
  for (const item of result.items || []) { const label = node("label", undefined, "candidate"); const radio = node("input"); radio.type = "radio"; radio.name = "candidate";
    radio.addEventListener("change", () => { state.candidate = item; }); label.append(radio, node("span", `${item.flight_number} · ${item.date} · ${cabins[item.cabin] || item.cabin} · 每人 ${money(item.price_cents)} · 余座 ${item.available_seats}`)); $("flightResults").append(label); }
  if (!(result.items || []).length) $("flightResults").append(node("p", "当前条件没有可用候选。请调整条件后重新查询。"));
  say("查询完成，尚未占座或更改订单。");
}));
$("createQuote").addEventListener("click", () => run(async () => {
  const r = requireRequest(), c = state.candidate, paymentId = $("paymentId").value.trim();
  if (!c || !paymentId) { say("请选择目标候选，并填写本人已登记付款方式 ID。", true); return; }
  showQuote(await request(`/requests/${encodeURIComponent(r.request_id)}/quotes`, {revision: r.revision,
    target_flight_number: c.flight_number, target_date: c.date, cabin: c.cabin, payment_id: paymentId}));
  say("方案已核算。请核对完整行程与差额，报价本身不会办理。");
}));
$("loadRequest").addEventListener("click", () => run(async () => {
  const id = $("lookupRequestId").value.trim(); if (!id) { say("请填写申请 ID。", true); return; }
  const r = await request(`/requests/${encodeURIComponent(id)}`); showRequest(r);
  if (state.session.role === "traveler") showReservation(await request(`/reservations/${encodeURIComponent(r.reservation_id)}`));
  state.quote = null;
  if (r.quote_id) showQuote(await request(`/quotes/${encodeURIComponent(r.quote_id)}`));
  else { $("lookupQuoteId").value = ""; $("quoteDetails").textContent = "该申请当前没有有效方案。"; $("quoteState").textContent = "尚无方案"; }
  say("已恢复持久申请状态，没有重新执行办理。");
}));
$("loadQuote").addEventListener("click", () => run(async () => {
  const id = $("lookupQuoteId").value.trim(); if (!id) { say("请填写方案 ID。", true); return; }
  const q = await request(`/quotes/${encodeURIComponent(id)}`); showQuote(q);
  if (q.request_id) {
    const r = await request(`/requests/${encodeURIComponent(q.request_id)}`); showRequest(r);
    if (state.session.role === "traveler") showReservation(await request(`/reservations/${encodeURIComponent(r.reservation_id)}`));
  }
  say("已读取方案，请核对状态和政策依据。");
}));
$("confirmQuote").addEventListener("click", () => run(async () => {
  if (!state.quote || !$("ownerConsent").checked) { say("请先核对并勾选当前方案确认。", true); return; }
  const q = state.quote; await request(`/quotes/${encodeURIComponent(q.quote_id)}/confirm`, {digest: q.digest});
  showQuote(await request(`/quotes/${encodeURIComponent(q.quote_id)}`));
  say(state.agentCaps?.aftersales_cases ? "旅客确认已保存。管理人员可在「待办理方案」中接手。"
    : "旅客确认已保存，尚未办理。请将方案 ID 交由授权办理人员提交。");
}));
$("submitQuote").addEventListener("click", () => run(async () => {
  if (!state.quote || !$("operatorConsent").checked) { say("请先核对并勾选办理声明。", true); return; }
  const q = state.quote;
  if (!state.submitKeys.has(q.quote_id)) state.submitKeys.set(q.quote_id, crypto.randomUUID());
  try { const receipt = await request(`/quotes/${encodeURIComponent(q.quote_id)}/submit`, {digest: q.digest, idempotency_key: state.submitKeys.get(q.quote_id)}); showReceipt(receipt); say("本地模拟办理已完成，请保存凭据。"); }
  catch (error) { if (!error.status || error.status >= 500) state.unknownSubmit = true; throw error; }
}));
$("checkReceipt").addEventListener("click", () => run(async () => {
  if (!state.quote) { say("请先读取方案。", true); return; }
  showReceipt(await request(`/quotes/${encodeURIComponent(state.quote.quote_id)}/receipt`)); say("已核对持久办理记录，没有重新提交。");
}));
$("startAgent").addEventListener("click", () => run(async () => {
  const r = requireRequest();
  if (!agentCanStart() || state.session?.role !== "traveler") throw agentLocalError(realAgentMode()
    ? "当前身份或实例尚未允许真实模型调用。可恢复已有状态，或继续人工流程。" : "当前身份或实例未启用替身 Agent。");
  let record = agentStartRecord();
  if (state.agentRun || record?.runId || record?.unknown) throw agentLocalError("当前修订已有运行或启动结果待核对。请先按申请或运行 ID 查询；补充并保存后可启动新修订。");
  if (!record) {
    record = {key: crypto.randomUUID(), unknown: false, runId: null};
    state.agentKeys.set(`${r.request_id}:${r.revision}`, record);
  }
  stopAgentPolling(); state.agentEpoch += 1; const context = agentContext();
  $("agentStartKey").textContent = record.key;
  try {
    const projection = await request(`/requests/${encodeURIComponent(r.request_id)}/agent-runs`, {revision: r.revision, start_key: record.key});
    if (!sameAgentContext(context)) return;
    if (typeof projection.run_id !== "string") throw agentLocalError("启动响应需要核对。");
    record.runId = projection.run_id; $("lookupAgentRunId").value = projection.run_id;
    const next = await readAndDeliverAgent(projection.run_id, context, {projection});
    if (next) scheduleAgentPoll(next);
  } catch (error) {
    if (!sameAgentContext(context)) return;
    if (!error.status || error.status >= 500) {
      record.unknown = true;
      agentNotice("启动响应未确认。请按当前申请或已有运行 ID 查询；保留本次启动标识，不自动重发或换标识。", true);
      throw agentLocalError("启动结果尚未确认，请使用 Agent 面板的状态查询找回；本次启动标识已保留。");
    }
    throw error;
  }
}));
$("findAgent").addEventListener("click", () => run(async () => {
  const r = requireRequest(); stopAgentPolling(); state.agentEpoch += 1;
  let context = agentContext();
  const live = await request(`/requests/${encodeURIComponent(r.request_id)}`);
  if (!sameAgentContext(context)) return;
  if (live.revision !== r.revision) { showRequest(live); clearQuoteForRevision(); context = agentContext(); }
  const result = await request(`/requests/${encodeURIComponent(live.request_id)}/agent-runs/current`);
  if (!sameAgentContext(context)) return;
  if (!result.run) {
    const record = agentStartRecord(); if (record) { record.unknown = false; record.runId = null; }
    clearAgentRun(); agentNotice("当前修订未查到运行。若再次手动启动，将复用当前页面为该修订保存的启动标识。"); return;
  }
  const next = await readAndDeliverAgent(result.run.run_id, context, {projection: result.run});
  if (next) scheduleAgentPoll(next);
}));
$("loadAgentRun").addEventListener("click", () => run(async () => {
  const id = $("lookupAgentRunId").value.trim(); if (!id) throw agentLocalError("请填写运行 ID，或按当前申请查询。");
  stopAgentPolling(); state.agentEpoch += 1;
  const next = await readAndDeliverAgent(id, agentContext(), {adopt: true});
  if (next) scheduleAgentPoll(next);
}));
$("cancelAgent").addEventListener("click", () => run(async () => {
  const active = state.agentRun;
  if (!active || active.state !== "running" || state.agentWriteUnknown) throw agentLocalError("请先查询当前运行状态。");
  stopAgentPolling(); state.agentEpoch += 1; const context = agentContext();
  try {
    const projection = await request(`/agent-runs/${encodeURIComponent(active.run_id)}/cancel`, {});
    if (!sameAgentContext(context)) return;
    const next = await readAndDeliverAgent(active.run_id, context, {projection});
    if (next) scheduleAgentPoll(next);
  } catch (error) {
    if (!sameAgentContext(context)) return;
    if (!error.status || error.status >= 500) {
      state.agentWriteUnknown = true;
      agentNotice("取消响应未确认。请按运行 ID 或当前申请查询；页面不会自动重复取消。", true);
      throw agentLocalError("取消结果尚未确认，请先恢复持久运行状态。");
    }
    throw error;
  }
}));
$("searchPolicy").addEventListener("click", () => run(async () => {
  const r = requireRequest(), query = $("policyQuery").value.trim();
  if (!policyRetrieverEnabled() || state.session?.role !== "traveler") throw agentLocalError("请使用当前本人申请的政策查询入口。");
  if (!query) throw agentLocalError("请填写政策问题或原文字面关键词。");
  const context = policyContext(); policyNotice("正在手工查询固定索引，没有启动 Agent 或模型。");
  try {
    const result = await request(`/requests/${encodeURIComponent(r.request_id)}/policy-search`, {revision: r.revision, query, limit: 3});
    if (!samePolicyContext(context) || !await currentPolicyRequest(context)) return;
    for (const item of [...(result.hits || []), ...(result.parents || [])]) {
      const canonical = JSON.parse(JSON.stringify(item)); delete canonical.score;
      state.policySeen.set(canonical.evidence_id, canonical);
    }
    clear("policyEvidenceOptions");
    for (const identifier of state.policySeen.keys()) { const option = node("option"); option.value = identifier; $("policyEvidenceOptions").append(option); }
    clear("policyReadResult"); renderPolicySearch({...result, query}, $("policySearchResults"), {manual: true});
    policyNotice(result.status === "empty" ? "未命中字面片段。空结果不能证明规则不存在，未生成业务方案。" : "已返回子片段与父章，可回读本修订已见原文。没有触发 Agent 或模型。");
  } catch (error) {
    if (!samePolicyContext(context)) return;
    clearPolicySearch(); policyNotice("政策查询未完成，旧检索内容已清空。请核对当前政策后手动重新查询。", true); throw error;
  }
}));
$("readPolicy").addEventListener("click", () => run(async () => {
  await readManualPolicy($("policyEvidenceId").value.trim());
}));
$("loadPolicy").addEventListener("click", () => run(async () => {
  const p = await request("/policy"); clear("policyDetails"); $("policyDetails").append(node("p", p.policy_version, "mono small")); showEvidence(p.items, $("policyDetails")); say("已读取本实例固定政策。");
}));
for (const id of ["targetDate", "targetCabin"]) $(id).addEventListener("change", () => {
  state.candidate = null; $("flightResults").textContent = "查询条件已变化，请重新查询目标航班。";
});
controls();
