"use strict";

const chatWorkspace = document.querySelector(".workspace");
const travelerPanel = $("traveler-title").closest(".panel");
const quotePanel = $("quote-title").closest(".panel");
const agentPanel = $("agent-title").closest(".panel");
const policyPanel = document.querySelector(".policy-panel");
const handoff = node("aside", undefined, "chat-sidebar");

function disclosure(title, ...children) {
  const details = node("details", undefined, "workspace-disclosure");
  details.append(node("summary", title), ...children);
  return details;
}

const chatPanel = node("section", undefined, "panel chat-panel");
chatPanel.setAttribute("aria-labelledby", "chatTitle");
const chatHeading = node("div", undefined, "section-head");
const chatTitle = node("h2", "改签对话");
chatTitle.id = "chatTitle";
const newChat = node("button", "新建对话", "secondary");
newChat.type = "button";
const developerToggle = node("button", "开发者详情", "secondary");
developerToggle.type = "button";
developerToggle.setAttribute("aria-expanded", "false");
const headingActions = node("div", undefined, "agent-actions");
headingActions.append(developerToggle, newChat);
chatHeading.append(chatTitle, headingActions);
const consultationSelect = node("select");
consultationSelect.id = "consultation-history";
const consultationLabel = node("label", "已保存会话");
consultationLabel.htmlFor = consultationSelect.id;
const consultationStatus = node("p", "", "chat-hint");
consultationStatus.setAttribute("role", "status");
const consultationHistory = disclosure("票规咨询会话", consultationLabel, consultationSelect, consultationStatus);
consultationHistory.hidden = true;
const chatLog = node("div", undefined, "chat-log");
chatLog.setAttribute("role", "log");
chatLog.setAttribute("aria-label", "改签对话记录");
const chatHint = node("p", "", "chat-hint");
chatHint.setAttribute("role", "status");
const liveAftersalesHint = node("p", "退改比较使用 DeepSeek，发送比较问题可能计费。", "small muted");
liveAftersalesHint.hidden = true;
const chatForm = node("form", undefined, "chat-composer");
const chatText = node("textarea");
chatText.rows = 2;
chatText.maxLength = 1024;
chatText.setAttribute("aria-label", "改签消息");
const chatSend = node("button", "发送");
chatSend.type = "submit";
chatForm.append(chatText, chatSend);
const chatRead = node("button", "查看本轮结果", "secondary");
chatRead.type = "button";
const paymentRead = node("button", "查看付款方式", "secondary");
paymentRead.type = "button";
const applyDecision = node("button", "按这条需求生成方案");
applyDecision.type = "button";
const recoverDecision = node("button", "查询模型决策", "secondary");
recoverDecision.type = "button";
const travelerReviews = node("button", "查看人工核验", "secondary");
travelerReviews.type = "button";
travelerReviews.hidden = true;
const recoverAftersales = node("button", "查询本轮退改分析", "secondary");
recoverAftersales.type = "button";
recoverAftersales.hidden = true;
const chatActions = node("div", undefined, "agent-actions");
chatActions.append(chatRead, paymentRead, travelerReviews, recoverAftersales, applyDecision, recoverDecision);
chatPanel.append(chatHeading, consultationHistory, chatLog, chatHint, liveAftersalesHint, chatForm, chatActions);

const operatorReviews = node("section", undefined, "panel review-panel");
operatorReviews.setAttribute("aria-labelledby", "reviewTitle");
operatorReviews.hidden = true;
const reviewHeading = node("div", undefined, "section-head");
const reviewTitle = node("h2", "人工核验待办");
reviewTitle.id = "reviewTitle";
const reloadReviews = node("button", "刷新待办", "secondary");
reloadReviews.type = "button";
reviewHeading.append(reviewTitle, reloadReviews);
const reviewQueue = node("div", undefined, "review-queue");
reviewQueue.setAttribute("aria-live", "polite");
operatorReviews.append(reviewHeading, reviewQueue);

const casePanel = node("section", undefined, "panel");
casePanel.hidden = true;
const caseHeading = node("div", undefined, "section-head");
const caseTitle = node("h2", "我的售后");
caseTitle.id = "aftersalesCaseTitle";
casePanel.setAttribute("aria-labelledby", caseTitle.id);
const reloadCases = node("button", "刷新售后", "secondary");
reloadCases.type = "button";
caseHeading.append(caseTitle, reloadCases);
const caseNotice = node("p", "", "small muted case-list-notice");
caseNotice.setAttribute("role", "status");
const caseControls = node("fieldset");
const caseList = node("ul", undefined, "case-list");
caseList.setAttribute("role", "list");
const moreCases = node("button", "查看更多", "secondary");
moreCases.type = "button";
moreCases.hidden = true;
caseControls.append(caseList, moreCases);
casePanel.append(caseHeading, caseNotice, caseControls);

// Move the shared order and quote controls. Existing handlers keep the same
// DOM elements and host endpoints.
const travelerControls = $("travelerControls");
const orderPicker = $("reservationSelect").closest(".inline");
const orderDetails = $("reservationDetails");
const orderGroup = node("fieldset");
const orderPayments = disclosure("付款方式与余额", $("paymentHint"));
orderGroup.append(orderPicker, orderDetails, orderPayments);
travelerControls.before(orderGroup);
const manual = disclosure("手工操作", travelerControls);
const manualPanel = node("section", undefined, "panel");
manualPanel.append($("requestState"), manual);
$("traveler-title").textContent = "本人订单";
$("quote-title").textContent = "改签方案";
const recovery = disclosure("恢复申请或读取方案", $("lookupControls"));
$("quoteDetails").before(recovery);
const quoteAudit = disclosure("报价核验信息");
handoff.append(travelerPanel, casePanel, quotePanel);
chatWorkspace.replaceChildren(chatPanel, operatorReviews, handoff);
const diagnostics = disclosure("运行与政策详情", agentPanel, policyPanel);
const auditTools = disclosure("验收工具", manualPanel, diagnostics);
chatWorkspace.after(auditTools);
let developerVisible = false;
function showDeveloperDetails(enabled) {
  developerVisible = enabled && state.session?.role === "traveler";
  developerToggle.setAttribute("aria-expanded", String(developerVisible));
  auditTools.hidden = !developerVisible;
  auditTools.open = diagnostics.open = developerVisible;
  for (const details of chatLog.querySelectorAll(".analysis-audit")) {
    details.hidden = !developerVisible;
    details.open = developerVisible;
  }
}
showDeveloperDetails(false);
developerToggle.addEventListener("click", () => showDeveloperDetails(!developerVisible));
document.body.classList.add("chat-workbench");
document.querySelector(".masthead .badge").textContent = "τ²-Bench 模拟班表 · 2024 年 5 月";

let conversationId = null;
let savedText = "";
let answers = new Map();
let unresolvedWrite = null;
let continuationReady = false;
let lastPricedItinerary = null;
let requestBudget = null;
let manuallyEdited = false;
let pendingPreview = null;
let pendingComparison = null;
let lastComparison = null;
let pendingAftersalesRun = null;
let paidTurn = null;
let proposedChange = null;
let consultation = null;
let pendingConsultation = null;
let nextCasePage = null;
const consultationObjectUrls = new Map();

function aftersalesCasesEnabled() {
  return state.agentCaps?.aftersales_cases === true
    && ["traveler", "operator"].includes(state.session?.role);
}

function clearAftersalesCases() {
  caseList.replaceChildren();
  caseNotice.textContent = "";
  nextCasePage = null;
  moreCases.hidden = true;
}

function aftersalesCaseRow(record, role) {
  const row = node("li", undefined, "case-list-row");
  const title = node("strong", record.operation === "cancellation" ? "取消退款" : "改签");
  const context = node("div");
  context.append(title, node("p", [record.origin && record.destination ? `${record.origin} → ${record.destination}` : "",
    `订单 ${record.reservation_id}`].filter(Boolean).join(" · "), "small muted"));
  context.id = `aftersales-case-${record.request_id}`;
  const summary = node("div", undefined, "case-list-action");
  const button = node("button", role === "operator" ? "查看方案" : "打开售后", "secondary");
  button.type = "button";
  button.setAttribute("aria-describedby", context.id);
  button.addEventListener("click", () => {
    if (role === "operator") return run(() => openOperatorCase(record));
    return restoreChatRequest(record.request_id);
  });
  summary.append(node("span", labelStatus(record.status), "pill"), button);
  row.append(context, summary);
  return row;
}

function aftersalesCaseRowFor(requestId) {
  return $(`aftersales-case-${requestId}`)?.closest("li");
}

async function loadAftersalesCases(afterId = null) {
  if (!aftersalesCasesEnabled()) return;
  const session = state.session;
  const operator = session.role === "operator";
  if (afterId === null) clearAftersalesCases();
  caseNotice.textContent = "正在读取售后记录。";
  try {
    const suffix = afterId === null ? "" : `?after_id=${encodeURIComponent(afterId)}`;
    const {items, next_after_id} = await request(`/aftersales-cases${suffix}`);
    if (session !== state.session) return;
    for (const item of items) caseList.append(aftersalesCaseRow(item, session.role));
    nextCasePage = next_after_id;
    moreCases.hidden = !nextCasePage;
    caseNotice.textContent = caseList.children.length ? ""
      : operator ? "暂无已确认的待办理方案。" : "暂无售后申请。";
  } catch (error) {
    if (session !== state.session) return;
    if (error.status === 401) throw error;
    caseNotice.textContent = operator ? "待办理方案暂时无法读取，请点击「刷新待办理」。"
      : "售后记录暂时无法读取，请点击「刷新售后」。";
  }
}

async function openOperatorCase(item) {
  if (state.unknownSubmit && state.quote?.quote_id !== item.quote_id) {
    throw agentLocalError("请先核对当前方案的办理结果。");
  }
  const verifyPreviousSubmission = state.unknownSubmit;
  const record = await request(`/requests/${encodeURIComponent(item.request_id)}`);
  if (record.quote_id !== item.quote_id) {
    if (state.request?.request_id === item.request_id) clearChineseQuote("这份方案已更新，请核对待办理列表。");
    await loadAftersalesCases();
    say("方案已变更，请从待办理列表重新选择。", true);
    return;
  }
  const path = `/quotes/${encodeURIComponent(item.quote_id)}`;
  const quote = await request(path);
  if (!isConfirmed(quote) && !quote.traveler_confirmed && quote.status !== "committed") {
    if (state.request?.request_id === item.request_id) clearChineseQuote("这份方案需要旅客确认。");
    await loadAftersalesCases();
    say("这份方案需要旅客确认。", true);
    return;
  }
  const receipt = await request(`${path}/receipt`);
  showRequest(record);
  showQuote(quote);
  showReceipt(receipt);
  if (verifyPreviousSubmission && !receipt.receipt) state.unknownSubmit = true;
  recovery.open = false;
  if (receipt.receipt || !isConfirmed(quote)) await loadAftersalesCases();
  say(receipt.receipt ? "这笔方案已办理，已读回原凭据。"
    : isConfirmed(quote) ? "已读取旅客确认的方案，请核对后办理。"
      : "方案状态已变化，请核对页面提示。", !receipt.receipt && !isConfirmed(quote));
}

reloadCases.addEventListener("click", () => run(() => loadAftersalesCases()));
moreCases.addEventListener("click", () => {
  if (nextCasePage) return run(() => loadAftersalesCases(nextCasePage));
});

const reviewStatuses = {open: "待领取", claimed: "核验中", awaiting_traveler: "待旅客补充", resolved: "已记录核验结果"};
const reviewOutcomes = {
  needs_airline_confirmation: "需航司确认",
  manual_followup_required: "需后续人工处理",
};
const reviewReasons = {change_of_plan: "行程有变", airline_cancelled: "旅客反馈航司取消", other: "其他原因"};
const reviewReservationStatuses = {booked: "已预订", cancelled: "已取消"};
const reviewFlightStatuses = {available: "可用", cancelled: "已取消", delayed: "延误", departed: "已起飞"};

function reviewEnabled(role) {
  return state.session?.role === role && state.agentCaps?.manual_review === true;
}

function reviewPath(taskId) {
  return `/review-tasks/${encodeURIComponent(taskId)}`;
}

function reviewDetails(task) {
  const card = node("article", undefined, "review-task");
  card.dataset.taskId = task.task_id;
  const heading = node("div", undefined, "section-head");
  heading.append(node("h3", `订单 ${task.reservation_id}`),
    node("span", reviewStatuses[task.status] || "待核对", "pill"));
  card.append(heading);
  line("待办 ID", task.task_id, card);
  if (task.source === "receipt_review") {
    line("核验事项", "办理结果核验", card);
    line("方案 ID", task.quote_id, card);
  } else if (task.source === "cancellation_review") {
    line("核验事项", reviewReasons[task.reason] || "取消退款资格", card);
    if (task.review_code) {
      const reason = task.review_code === "unsupported_itinerary"
        ? "当前行程超出自动取消范围，需要人工核验。"
        : comparisonUnavailable({code: task.review_code});
      card.append(node("p", reason));
    }
  } else {
    line("核验事项", "旅客申请人工核验", card);
  }
  for (const supplied of task.traveler_notices || []) {
    line("旅客补充（自述）", supplied.notice_code || "没有收到航变通知", card);
  }
  if (task.status === "awaiting_traveler" && reviewEnabled("traveler")) {
    const label = node("label", "模拟航变通知编号");
    const input = node("input");
    input.placeholder = "例如 SIM-ABC123";
    input.maxLength = 36;
    label.append(input);
    const send = node("button", "提交通知编号", "secondary");
    const absent = node("button", "没有收到通知", "secondary");
    for (const button of [send, absent]) button.type = "button";
    send.addEventListener("click", () => run(() => {
      const code = input.value.trim().toUpperCase();
      if (!/^SIM-[A-Z0-9-]{2,32}$/.test(code)) throw agentLocalError("请使用 SIM- 开头的模拟通知编号。");
      return updateReviewTask(task, "supply-notice", {notice_code: code}, card);
    }));
    absent.addEventListener("click", () => run(() => updateReviewTask(task, "supply-notice", {notice_code: null}, card)));
    card.append(label, send, absent);
  }
  if (task.outcome) line("核验结论", reviewOutcomes[task.outcome] || "待核对", card);
  if (task.summary) line("核验说明", task.summary, card);
  return card;
}

async function createReviewTask(reservationId, version, reason) {
  const body = {reservation_version: version};
  if (reason) body.reason = reason;
  try {
    return await request(`/reservations/${encodeURIComponent(reservationId)}/review-tasks`, body);
  } catch (error) {
    if (error.status === 401 || error.status === 403) throw error;
    if (!error.status || error.status >= 500) {
      throw agentLocalError("人工核验提交结果待核对。请发送「查看人工核验」，也可按原条件重新提交。");
    }
    if (error.code === "review_not_required") {
      throw agentLocalError("当前取消条件已变化。请重新比较，也可在对话中发送「转人工」。");
    }
    if (error.code === "stale_state") {
      throw agentLocalError("订单或核验条件已变化。请刷新本人订单，重新核对后提交。");
    }
    throw error;
  }
}

async function sendReviewTask(text, comparison = null) {
  const order = state.reservation;
  if (!order) {
    appendChatExchange(text, "请先选择一笔本人订单，再提交人工核验。");
    return;
  }
  if (comparison && !comparisonIsCurrent(comparison)) return;
  const task = await createReviewTask(order.reservation_id, order.version, comparison?.reason);
  appendChatExchange(text, task.status === "open" ? "已提交人工核验。可发送「查看人工核验」查询进度。"
    : "已找到此前提交的人工核验待办。");
  chatLog.lastElementChild.append(reviewDetails(task));
  if (comparison) comparison.reviewTaskId = task.task_id;
  chatLog.scrollTop = chatLog.scrollHeight;
}

async function showTravelerReviews(text, taskId = null) {
  if (taskId) {
    const task = await request(reviewPath(taskId));
    appendChatExchange(text, "人工核验进度");
    chatLog.lastElementChild.append(reviewDetails(task));
  } else {
    const {items, next_after_id} = await request("/review-tasks");
    appendChatExchange(text, items.length ? "你的人工核验待办" : "你暂时没有人工核验待办。");
    appendReviewItems(chatLog.lastElementChild, items, next_after_id);
  }
  chatLog.scrollTop = chatLog.scrollHeight;
}

function appendReviewItems(target, items, next, operator = false) {
  for (const task of items) {
    target.append(operator ? operatorReviewCard(task) : reviewDetails(task));
  }
  if (!next) return;
  const more = node("button", "查看更多待办", "secondary");
  more.type = "button";
  more.addEventListener("click", () => run(async () => {
    const {items, next_after_id} = await request(`/review-tasks?after_id=${encodeURIComponent(next)}`);
    more.remove();
    appendReviewItems(target, items, next_after_id, operator);
    if (!operator) chatLog.scrollTop = chatLog.scrollHeight;
  }));
  target.append(more);
}

async function updateReviewTask(task, action, fields, card) {
  const path = reviewPath(task.task_id);
  const display = reviewEnabled("operator") ? operatorReviewCard : reviewDetails;
  try {
    const updated = await request(`${path}/${action}`, {version: task.version, ...fields});
    card.replaceWith(display(updated));
    say({claim: "已领取人工核验待办。", resolve: "已保存旅客可见的核验结果。",
      "request-notice": "已请旅客在原工单补充航变通知。", "supply-notice": "已提交补充资料，等待办理人员复核。"}[action]);
  } catch (error) {
    if (error.status === 401 || error.status === 403) throw error;
    if (!error.status || error.status >= 500 || error.status === 409) {
      let latest;
      try {
        latest = await request(path);
      } catch (readError) {
        if (readError.status === 401 || readError.status === 403) throw readError;
        throw agentLocalError("人工核验更新结果待核对。请先刷新待办。");
      }
      if (latest.version !== task.version || latest.status !== task.status) {
        card.replaceWith(display(latest));
        say("核验状态已变化，已读取当前状态。");
      } else {
        say("核验状态未更新，可再次核对后提交。", true);
      }
      return;
    }
    throw error;
  }
}

function operatorReviewCard(task) {
  const card = reviewDetails(task);
  if (task.evidence) {
    const {reservation_status, first_flight} = task.evidence;
    const snapshot = [reviewReservationStatuses[reservation_status] || "订单状态待核对"];
    if (first_flight) {
      snapshot.push(first_flight.date, first_flight.flight_number,
        reviewFlightStatuses[first_flight.status] || "航班状态待核对");
    }
    line("提交时的本地订单快照", snapshot.join(" · "), card);
  }
  if (task.status === "open") {
    const claim = node("button", "领取待办", "secondary");
    claim.type = "button";
    claim.addEventListener("click", () => run(() => updateReviewTask(task, "claim", {}, card)));
    card.append(claim);
  } else if (task.status === "claimed" && task.claimed_by_me) {
    if (task.source !== "receipt_review") {
      const ask = node("button", "请旅客补充航变通知", "secondary");
      ask.type = "button";
      ask.addEventListener("click", () => run(() => updateReviewTask(task, "request-notice", {}, card)));
      card.append(ask);
    }
    const form = node("form", undefined, "review-finding");
    const outcomeLabel = node("label", "核验结论");
    const outcome = node("select");
    for (const [value, label] of Object.entries(reviewOutcomes)) {
      const option = node("option", label);
      option.value = value;
      outcome.append(option);
    }
    outcomeLabel.append(outcome);
    const summaryLabel = node("label", "旅客可见的核验说明");
    const summary = node("textarea");
    summary.maxLength = 400;
    summary.rows = 2;
    summary.required = true;
    summaryLabel.append(summary);
    const submit = node("button", "保存核验结果");
    submit.type = "submit";
    form.append(outcomeLabel, summaryLabel, submit);
    form.addEventListener("submit", event => {
      event.preventDefault();
      const finding = summary.value.trim();
      return run(() => {
        if (!finding) throw agentLocalError("请填写旅客可见的核验说明。");
        return updateReviewTask(task, "resolve", {outcome: outcome.value, summary: finding}, card);
      });
    });
    card.append(form);
  } else if (task.status === "claimed") {
    card.append(node("p", "已由其他办理人员领取。"));
  }
  return card;
}

async function showOperatorReviews() {
  const {items, next_after_id} = await request("/review-tasks");
  reviewQueue.replaceChildren();
  if (!items.length) reviewQueue.append(node("p", "当前没有人工核验待办。"));
  appendReviewItems(reviewQueue, items, next_after_id, true);
}

reloadReviews.addEventListener("click", () => run(showOperatorReviews));
travelerReviews.addEventListener("click", () => run(() => showTravelerReviews("查看人工核验")));

const showChatFirstQuote = showQuote;
showQuote = function (quote) {
  updateListedCase(quote.request_id, quote);
  showChatFirstQuote(quote);
  quoteAudit.replaceChildren(node("summary", "报价核验信息"));
  const details = $("quoteDetails");
  const visible = new Set(["方案 ID", "办理内容", "原行程", "目标行程", "办理范围", "登记付款方式", "退款去向", "有效期"]);
  for (const item of [...details.children]) {
    if (item.classList.contains("fare")) continue;
    if (item.tagName === "DETAILS") {
      quoteAudit.append(item);
      continue;
    }
    const label = item.firstElementChild?.textContent.replace(/[：:]$/, "");
    if (label && !visible.has(label)) quoteAudit.append(item);
  }
  quoteAudit.open = false;
  if (quoteAudit.childElementCount > 1) details.append(quoteAudit);
};

function updateListedCase(requestId, quote) {
  const row = aftersalesCaseRowFor(requestId);
  if (!row) return;
  if (state.session?.role === "operator" && !isConfirmed(quote)) {
    row.remove();
    if (!caseList.children.length && !nextCasePage) caseNotice.textContent = "暂无已确认的待办理方案。";
  } else {
    row.querySelector(".pill").textContent = labelStatus(quote.status);
  }
}

function appendChatExchange(text, message) {
  addMessage("旅客", text);
  addMessage("改签助手", message);
  chatText.value = "";
}

function addMessage(author, message) {
  chatLog.querySelector(".chat-empty")?.remove();
  const bubble = node("div", undefined, author === "旅客" ? "chat-bubble traveler-message" : "chat-bubble");
  const body = node("p", message);
  bubble.append(node("span", author, "chat-author"), body);
  chatLog.append(bubble);
  chatLog.scrollTop = chatLog.scrollHeight;
  return body;
}

function consultationEnabled() {
  return state.session?.role === "traveler" && state.agentCaps?.pdf_consultation === true;
}

function withoutGreeting(text) {
  return text.replace(/^(?:你好|您好|嗨|哈喽|谢谢|hi|hello)[，,。！!、\s]+/i, "");
}

function ownOrderLookup(text) {
  const topic = withoutGreeting(text);
  return /^(?:请)?(?:帮我)?(?:看(?:看|一下)?|查询|查(?:一下)?|列出)(?:一下)?(?:我(?:的)?|本人)(?:有(?:哪[些几]|什么))?(?:几笔|哪些)?订单[。！!?？]?$/.test(topic)
    || /^(?:我|本人)(?:有(?:哪[些几]|什么)|有哪些|有几笔)订单[。！!?？]?$/.test(topic);
}

function pendingDemoFare() {
  return state.agentCaps?.pdf_fare_consultation === true && consultation?.pending?.kind === "demo_fare"
    ? consultation.pending : null;
}

function demoFarePrompt(text) {
  if (state.agentCaps?.pdf_fare_consultation !== true) return false;
  const normalized = text.normalize("NFKC");
  if (/^(?:请)?(?:帮我)?(?:仅|只|限定)?(?:查(?:一下)?|查询)?模拟(?:航空)?(?:退改)?费率(?:表)?(?:[:,。!?]|\s|$)/.test(normalized)) return true;

  const pending = pendingDemoFare();
  if (!Array.isArray(pending?.missing) || clarificationReply(text)) return false;
  const fragment = normalized.replace(/\s+/g, "").replace(/[。!?]+$/, "");
  const hours = /^(?:(?:距离?|离)?(?:计划)?起飞前?(?:还(?:有|剩)|只剩)?|还剩|只剩|剩余)?(?:正好|恰好|刚好|整整)?\d{1,4}(?:\.\d{1,2})?(?:小时|时)$/.test(fragment);
  const cabin = /^(?:舱位(?:是|为|:))?(?:基础经济舱|经济舱|商务舱)$/.test(fragment);
  const operation = /^(?:操作(?:是|为|:))?(?:自愿)?(?:改签|退票)$/.test(fragment);
  return (hours && pending.missing.includes("hours"))
    || (cabin && pending.missing.includes("cabin"))
    || (operation && pending.missing.includes("operation"));
}

function consultationPrompt(text) {
  const clean = text.replace(/[\s，。！？、,.!?~～]/g, "").toLowerCase();
  if (/^(?:(?:你|您)?好(?:呀|啊|哦)?|嗨|哈喽|hello|hi|在吗|谢谢(?:你|您)?|多谢|感谢(?:你|您)?|辛苦了|再见|拜拜|先这样|没事了|(?:你|您)?(?:能|可以)(?:帮我)?(?:做什么|干什么|查什么)(?:呢)?|使用帮助|有什么功能)$/.test(clean)) {
    return true;
  }
  const topic = withoutGreeting(text);
  if (/(?:资料库|资料|PDF|票规库).{0,15}(?:哪些|有哪|什么(?:资料|内容|信息)|主要提供|覆盖|适用地区|全球|国内还是)|(?:有哪些|有哪几份|几份).{0,12}(?:资料|PDF|票规库)/i.test(topic)) return true;
  const region = /美国|赴美|美国交通部|纽约|西雅图|迈阿密|洛杉矶|旧金山|欧洲|欧盟|英国|日本|加拿大|澳大利亚|法国|德国|新加坡|国际航班|国际航线|国外|境外|全球|国内航班|中国|\b(?:EU|UK|USA?|DOT)\b/i;
  if (consultation?.pending?.kind === "policy_jurisdiction" && region.test(topic) && topic.length <= 60) return true;
  if (consultation?.pending?.kind === "us_refund_topic" && /^(?:那|用|如果|请问)?(?:信用卡|代金券|多久到账|几天|退款多久|能原路|原路退)/.test(topic)) return true;
  if (region.test(topic) && /票规|能否退款|能退款|能退吗|能退票|可以退(?:款|票|吗)|能否退票|退款期限|多久|退到|退回|赔偿|重大变更/.test(topic)
      && !/帮我(?:办理|取消|提交)|帮我退票|确认办理/.test(topic)) return true;
  if (demoFarePrompt(topic)) return true;
  if (requestsChange(topic) || asksForPaymentMethods(topic) || clarificationReply(topic)) return false;
  if (/^(?:请)?(?:帮我)?(?:查(?:一下)?票规|票规咨询|查询政策)/.test(topic)) return true;
  if (/(?:我的|这张|这笔|本单)|\bHAT\d{3}\b|(?:gift_card|credit_card)_\d+/i.test(topic)) return false;
  if (/航班|乘机|旅客/.test(topic) && /照料|老年人|老人|儿童|孕妇|有身孕|残疾|优先服务/.test(topic)) return true;
  if (/退款|退票/.test(topic) && /多久|几天|多少天|时限|什么时候|到账/.test(topic)) return true;
  return /自愿|非自愿|航司原因|承运人|航空公司|民航局|旅客服务管理规定|票规|改退规则|退票规则|改签规则|改退政策|航班正常管理规定|航变|延误|备降/.test(topic)
    && /改签|变更|取消|退票|退款|票规|票价规则|管理规定|食宿|住宿|证明|通知|怎么办|怎么做/.test(topic);
}

function consultationHistoryOptions(items) {
  const placeholder = node("option", "选择以恢复票规咨询");
  placeholder.value = "";
  consultationSelect.replaceChildren(placeholder);
  for (const item of items) {
    const option = node("option", item.title || "票规咨询");
    option.value = item.conversation_id;
    consultationSelect.append(option);
  }
  consultationSelect.value = consultation?.conversation_id || "";
}

async function openConsultationPdf(button, conversationId, citation, card) {
  const popup = window.open("about:blank", "_blank");
  if (popup) {
    popup.opener = null;
    popup.document.title = "正在读取 PDF";
    popup.document.body.textContent = "正在读取 PDF…";
  }
  const token = state.token;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  const parts = [conversationId, citation.source_id, citation.version].map(encodeURIComponent);
  button.disabled = true;
  try {
    let url = consultationObjectUrls.get(card);
    if (!url) {
      const response = await fetch(`/consultations/${parts[0]}/documents/${parts[1]}/${parts[2]}`, {
        credentials: "omit", cache: "no-store", redirect: "error", signal: controller.signal,
        headers: {Authorization: `Bearer ${token}`}
      });
      if (!response.ok || response.headers.get("Content-Type")?.split(";")[0] !== "application/pdf") {
        throw agentLocalError("这份 PDF 原件当前无法读取。");
      }
      const blob = await response.blob();
      if (token !== state.token || !consultationEnabled() || !card.isConnected) {
        popup?.close();
        return;
      }
      url = URL.createObjectURL(blob);
      consultationObjectUrls.set(card, url);
    }
    const pageUrl = `${url}#page=${citation.page}`;
    for (const oldLink of card.querySelectorAll(".consultation-pdf-link")) oldLink.remove();
    const link = node("a", `下载 PDF（见第 ${citation.page} 页）`, "consultation-pdf-link");
    link.href = url;
    link.download = `${citation.source_id}.pdf`;
    card.append(link);
    if (popup && !popup.closed) popup.location.replace(pageUrl);
    else {
      const open = node("a", `打开 PDF 第 ${citation.page} 页`, "consultation-pdf-link");
      open.href = pageUrl;
      open.target = "_blank";
      open.rel = "noopener";
      link.before(open);
    }
  } catch (error) {
    popup?.close();
    if (token === state.token && card.isConnected) {
      say(error.local ? error.message : "PDF 原件暂时无法读取，请重试。", true);
    }
  } finally {
    clearTimeout(timer);
    button.disabled = false;
  }
}

function clearConsultationDocuments() {
  for (const url of consultationObjectUrls.values()) URL.revokeObjectURL(url);
  consultationObjectUrls.clear();
}

function showConsultationTurn(turn, conversationId) {
  const question = addMessage("旅客", turn.text).parentElement;
  const reply = addMessage("改签助手", turn.answer).parentElement;
  for (const bubble of [question, reply]) {
    bubble.classList.add("consultation-message");
    bubble.dataset.turnId = turn.turn_id;
  }
  for (const citation of turn.citations || []) {
    const button = node("button", `${citation.title} · 第 ${citation.page} 页`, "secondary");
    button.type = "button";
    const paragraph = node("p", citation.excerpt);
    const card = node("div", undefined, "consultation-citation");
    card.append(button, paragraph);
    button.addEventListener("click", () => openConsultationPdf(button, conversationId, citation, card));
    reply.append(card);
  }
  chatLog.scrollTop = chatLog.scrollHeight;
}

function showConsultation(record, replace) {
  consultation = record;
  if (replace) {
    clearConsultationDocuments();
    for (const bubble of chatLog.querySelectorAll(".consultation-message")) bubble.remove();
  }
  const shown = new Set([...chatLog.querySelectorAll(".consultation-message")].map(bubble => bubble.dataset.turnId));
  for (const turn of record.turns) {
    if (!shown.has(turn.turn_id)) showConsultationTurn(turn, record.conversation_id);
  }
  const id = record.conversation_id;
  if (![...consultationSelect.options].some(option => option.value === id)) {
    const title = record.title || record.turns[0]?.text || "票规咨询";
    const option = node("option", title.slice(0, 36));
    option.value = id;
    consultationSelect.append(option);
  }
  consultationSelect.value = id;
}

async function answerConsultation(text) {
  if (Array.from(text).length > 500) throw agentLocalError("每条票规咨询最多可输入 500 个字。");
  if (pendingConsultation?.text !== text) {
    pendingConsultation = {turn_id: crypto.randomUUID(), text,
      ...(consultation ? {conversation_id: consultation.conversation_id} : {})};
  }
  try {
    const record = await request("/consultations", pendingConsultation);
    showConsultation(record, false);
    pendingConsultation = null;
    chatText.value = "";
    consultationStatus.textContent = "";
  } catch (error) {
    if (error.status && error.status < 500) pendingConsultation = null;
    if (error.status === 401) throw error;
    const messages = {consultation_limit: "已达到当前账号的咨询会话数量上限。",
      consultation_turn_limit: "这段票规咨询已达到消息上限，可以新建对话。",
      consultation_not_found: "未找到这段票规咨询，请重新连接后选择会话。"};
    throw agentLocalError(error.status && error.status < 500 ? messages[error.code] || error.message
      : "咨询响应暂未返回，可以重发原句。");
  }
}

consultationSelect.addEventListener("change", () => run(async () => {
  const id = consultationSelect.value;
  if (!id || !consultationEnabled()) return;
  try {
    showConsultation(await request(`/consultations/${encodeURIComponent(id)}`), true);
    pendingConsultation = null;
    consultationStatus.textContent = "已恢复票规咨询。";
  } catch (error) {
    consultationSelect.value = consultation?.conversation_id || "";
    throw error;
  }
}));

function asksForPaymentMethods(text) {
  const asksBalance = /余额|剩余金额|还剩多少钱|卡里还有多少钱/.test(text)
    && /多少|剩余|查看|查询|查一下|余额(?:呢|[？?。！!]?$)/.test(text);
  const asksOptions = /卡|付款方式|支付方式/.test(text)
    && /哪[些几张种]|什么卡|什么付款方式|几张|列出|查看|查询|查一下|可用|能用/.test(text);
  return asksBalance || asksOptions;
}

function requestsChange(text) {
  if (consultationEnabled()) text = withoutGreeting(text);
  return /^(?:请\s*)?(?:(?:帮我|把我的(?:订单|航班)|将我的(?:订单|航班)|把(?:原|当前)航班|我要|我想要?)\s*)?(?:改签|改期|改到|更改航班)/.test(text)
    || /^(?:请\s*)?(?:改用|换成|换用|更换付款方式|保留原来指定)/.test(text);
}

const chatDate = "(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{4}年\\s*[0-9]{1,2}月\\s*[0-9]{1,2}[日号])";
const chatPaymentId = "(?:gift_card|credit_card)_\\d+";
const previewCabins = {
  "基础经济舱": "basic_economy", "基本经济舱": "basic_economy", "basic economy": "basic_economy",
  "basic_economy": "basic_economy", "经济舱": "economy", "商务舱": "business",
  economy: "economy", business: "business"
};
const dateReply = new RegExp(`^(?:(?:目标|出发)?日期(?:是|为|[:：])?\\s*)?${chatDate}[。！!]?$`);
const flightReply = /^(?:(?:目标)?航班(?:是|为|[:：])?\s*)?HAT\d{3}(?:航班)?[。！!]?$/i;
const paymentReply = new RegExp(`^(?:(?:用|使用|付款方式(?:是|为|[:：])?)?\\s*(?:礼品卡|信用卡)?\\s*)(${chatPaymentId})(?:支付)?[。！!]?$`, "i");
const paymentCommand = new RegExp(`^(?:请)?(?:改用|换成|换用)\\s*(?:我已登记的|本人已登记的|我登记的)?\\s*(?:礼品卡|信用卡)?\\s*(${chatPaymentId})(?:\\s*支付)?[。！!]?$`, "i");
const cabinReply = /^(?:(?:目标)?舱位(?:是|为|[:：])?\s*)?(?:经济舱|商务舱)[。！!]?$/;

function clarificationReply(text) {
  // A fragment can supply a field only while the assistant is asking for
  // more information. A standalone date on a ready quote is not an edit.
  if (state.agentRun?.state !== "needs_info") return false;
  const message = state.agentRun.action?.message || "";
  return (/日期|出发|可用航班|候选/.test(message) && dateReply.test(text))
    || (/航班|候选/.test(message) && flightReply.test(text))
    || (/付款|支付/.test(message) && (paymentReply.test(text) || paymentCommand.test(text)))
    || (/舱位/.test(message) && cabinReply.test(text));
}

function isNonAction(text) {
  // The fixture cannot choose among alternatives or interpret qualifications.
  return /[？?]|如果|假如|假设|的话|或|能否|能不能|可不可以|是否|要不要|怎么样|怎么|怎样|多少钱|多少元|补多少|退多少|有没有|有哪些|查询|查一下|先(?:查|看|别|不|试算)|不要|别(?:改|换|办)|不(?:要|改签|换卡|办理)|取消|暂缓|停止|算了|(?:吗|么)[。！!]?$/i.test(text);
}

function mixedPaymentRequest(text) {
  return requestsChange(text) || /改签(?:至|到)|改期(?:至|到)|改到|改用|换成|换用|更换付款方式/.test(text);
}

function asksForChangePreview(text) {
  const changeTopic = /改签|改期|改到|换航班|航班|差额|差价|补差|退差|HAT\d{3}/i.test(text);
  const question = /多少钱|多少元|票价|费用|能否|能不能|可以改|是否|可不可以|查一下|查询|查查|试算|补多少|退多少|余座|有座|有票/.test(text);
  const negated = /取消|不要改|别改|暂缓|算了|停止/.test(text);
  return changeTopic && question && !negated;
}

function asksForAftersalesComparison(text) {
  return /比较|对比|各(?:退|补)多少|哪个(?:划算|更合适)/.test(text)
    && /改签|改期|改到|换航班/.test(text)
    && /取消|退票/.test(text);
}

function comparisonEnabled() {
  return state.session?.role === "traveler" && state.agentCaps?.cancellation_comparison === true;
}

function aftersalesAgentEnabled() {
  return comparisonEnabled() && state.agentCaps?.aftersales_agent === true;
}

function rawAftersalesEnabled() {
  return aftersalesAgentEnabled() && state.agentCaps.aftersales_raw_input === true;
}

function couldBeAftersalesComparison(text) {
  if (asksForAftersalesComparison(text)) return true;
  const cancellation = /退票|退款|取消(?:订单|行程|航班|这张票)|不(?:去了?|坐了?|出行|飞了?)/.test(text);
  const change = /改签|改期|改到|改坐|换(?:一班|个航班|航班)|另一班|如果坐/.test(text)
    || (/HAT\d{3}/i.test(text) && /价格.{0,4}差|差价|差额|补差|退差/.test(text));
  const question = /[？?]|多少|差价|差额|怎么选|哪个|比较|对比|划算/.test(text);
  return cancellation && change && question;
}

const comparisonReasonReply = /^(?:(?:取消)?原因(?:是|为|[:：])?)?(?:行程有变|行程变更|行程变化|改变计划|个人原因|(?:航司|航空公司|承运人)(?:已)?取消(?:航班)?|天气(?:原因)?|航班延误|身体(?:原因)?|生病|其他原因)[。！!]?$/;
const aftersalesToolLabels = {
  check_cancellation: "核对取消资格",
  preview_change: "试算改签差额",
  find_alternatives: "查询备选航班",
  read_cancellation_policy: "读取取消政策",
  search_flight_options: "按行程、余座与预算筛选航班",
  probe_flight_budget: "保留起飞时段，试算需要的预算",
  probe_later_departure: "保留预算，试算较晚的起飞时间",
};
const aftersalesToolStatuses = {
  available: "当前可用",
  needs_info: "需要补充条件",
  needs_review: "需要人工核实",
  rejected: "当前条件不可办理",
  denied: "当前条件不可办理",
  ok: "查询成功",
  empty: "没有可用结果",
};

function comparisonFollowup(text, explicit = false) {
  const pending = pendingComparison;
  return pending && pending.reservationId === state.reservation?.reservation_id && (explicit || !clarificationReply(text))
    && ((pending.missing.includes("target_date") && dateReply.test(text))
      || (pending.missing.includes("flight_number") && flightReply.test(text))
      || (pending.missing.includes("cabin") && cabinReply.test(text))
      || (pending.missing.includes("reason") && comparisonReasonReply.test(text)));
}

function rawComparisonContext() {
  const pending = pendingComparison;
  if (!rawAftersalesEnabled() || !pending || pending.reservationId !== state.reservation?.reservation_id) return null;
  return pending.previousTurnKey;
}

function couldSupplyComparisonCondition(text) {
  if (!rawComparisonContext() || clarificationReply(text) || requestsChange(text)) return false;
  const [dates, flights, choices] = previewFields(text);
  const missing = pendingComparison.missing;
  return (missing.includes("target_date") && (dates.length > 0 || /\d{1,2}[日号]|今天|明天|后天|周[一二三四五六日天]/.test(text)))
    || (missing.includes("flight_number") && flights.length > 0)
    || (missing.includes("cabin") && choices.length > 0)
    || (missing.includes("reason") && /原因|行程|航司|航空公司|承运人|天气|延误|生病/.test(text));
}

function comparisonReason(text) {
  if (/(?:不是|并非|非|不是因|并不是)(?:行程|个人|改变|航司|航空公司|承运人)/.test(text)) return null;
  if (/(?:航司|航空公司|承运人)(?:已)?取消/.test(text)) return "airline_cancelled";
  if (/天气|延误|身体|生病|医疗|其他原因/.test(text)) return "other";
  return /行程有变|行程变更|行程变化|改变计划|个人原因/.test(text) ? "change_of_plan" : null;
}

function comparisonUnavailable(result) {
  const reason = result.code || result.reason;
  const labels = {
    flight_unavailable: "指定航班目前不可用。",
    insufficient_seats: "目标余座不足。",
    unsupported_cabin: "当前舱位超出办理范围。",
    no_change: "目标和原行程相同。",
    invalid_date: "目标出发日期无效，请核对日期。",
    reservation_cancelled: "这笔订单已取消。",
  };
  return labels[reason] || errors[reason] || "这个选项暂时无法办理。";
}

function comparisonAction(kind, label, action, target) {
  const button = node("button", label, "secondary");
  button.type = "button";
  button.dataset.comparisonAction = kind;
  button.addEventListener("click", action);
  target.append(button);
  return button;
}

function comparisonIsCurrent(comparison) {
  return lastComparison === comparison && comparisonEnabled()
    && comparison.reservationId === state.reservation?.reservation_id
    && comparison.reservationVersion === state.reservation?.version
    && !state.unknownSubmit && !unresolvedWrite && !manualPriceUncertain
    && state.agentRun?.state !== "running";
}

function analysisReply(text, message, pending) {
  if (pending?.reply?.isConnected) {
    const body = pending.reply.querySelector("p");
    if (body.textContent !== message) body.textContent = message;
    return pending.reply;
  }
  if (text != null) {
    addMessage("旅客", text);
    chatText.value = "";
  }
  const bubble = addMessage("改签助手", message).parentElement;
  if (pending) {
    pending.reply = bubble;
    bubble.dataset.aftersalesRun = pending.turnKey;
  }
  return bubble;
}

function renderAftersalesComparison(text, result, comparison, analysis = null, pending = null) {
  const labels = {target_date: "目标出发日期", flight_number: "目标航班号", cabin: "目标舱位"};
  const cancellationOnly = comparison.cancellationOnly;
  const message = cancellationOnly ? "以下为当前订单的取消资格试算，尚未退票。"
    : analysis?.action?.message || "以下为当前订单的模拟试算。选择一个选项后可准备待确认方案。";
  const reply = analysisReply(text, message, pending);
  comparison.reply = reply;
  const cards = node("div", undefined, "aftersales-options");
  reply.append(cards);

  const change = result.change;
  const changeCard = node("section", undefined, "aftersales-option");
  changeCard.append(node("h3", "改签"));
  if (change.status === "available") {
    const difference = change.delta_cents;
    const amount = difference < 0 ? `预计退差 ${money(-difference)}`
      : difference > 0 ? `预计补差 ${money(difference)}` : "无需补退差额";
    changeCard.append(node("p", amount, "aftersales-amount"),
      node("p", `${change.target_date} · ${change.flight_number} · ${cabins[change.cabin]}`));
    if (cancellationQuote(state.quote) || state.request?.operation === "cancellation") {
      changeCard.append(node("p", "当前申请为取消退款。若要准备改签方案，请新建对话。"));
    } else {
      comparisonAction("change", "选择改签方案", () => {
        if (!comparisonIsCurrent(comparison)) return;
        chatText.value = `请帮我改签至${change.target_date}的${change.flight_number}航班，${cabins[change.cabin]}，使用`;
        chatText.focus();
        say("请补充本人登记的付款方式后发送，由改签助手准备方案。");
      }, changeCard);
    }
  } else if (change.status === "needs_info") {
    const missing = change.missing.map(field => labels[field]).filter(Boolean);
    changeCard.append(node("p", `请补充${missing.join("、")}，再试算改签差额。`));
  } else {
    changeCard.append(node("p", comparisonUnavailable(change)));
  }

  const cancellation = result.cancellation;
  const cancellationCard = node("section", undefined, "aftersales-option");
  cancellationCard.append(node("h3", "取消退款"));
  if (cancellation.status === "available") {
    const eligibility = {business_class: "商务舱订单符合当前模拟取消条件。",
      booked_within_24_hours: "购票不超过 24 小时，符合当前模拟取消条件。"};
    const eligible = eligibility[cancellation.eligible_by];
    cancellationCard.append(node("p", `预计原路退款 ${money(cancellation.refund_cents)}`, "aftersales-amount"),
      node("p", `退回${originalPaymentText(cancellation.payment_kind, cancellation.payment_id)}`));
    if (eligible) cancellationCard.append(node("p", eligible));
    if (cancellation.evidence?.length) {
      const evidence = disclosure("查看取消依据");
      showEvidence(cancellation.evidence, evidence);
      cancellationCard.append(evidence);
    }
    if (comparison.reason) {
      comparisonAction("cancellation", "选择取消退款方案", () => run(() => selectCancellation(comparison)), cancellationCard);
    }
  } else if (cancellation.status === "needs_info") {
    cancellationCard.append(node("p", "请说明取消原因。因个人安排需要取消时，可回复「行程有变」。"));
  } else {
    cancellationCard.append(node("p", comparisonUnavailable(cancellation)));
    if (cancellation.status === "needs_review") {
      if (cancellation.evidence?.length) {
        const evidence = disclosure("查看取消依据");
        showEvidence(cancellation.evidence, evidence);
        cancellationCard.append(evidence);
      }
      if (reviewEnabled("traveler") && comparison.reason) {
        comparisonAction("review", "提交人工核验", () => run(() => sendReviewTask("提交人工核验", comparison)),
          cancellationCard);
      } else {
        cancellationCard.append(node("p", "请联系办理人员核对，当前没有可确认的退款方案。"));
      }
    }
  }
  if (!cancellationOnly) cards.append(changeCard);
  cards.append(cancellationCard);
  if (analysis) renderAftersalesRunDetails(reply, analysis, comparison);
  chatLog.scrollTop = chatLog.scrollHeight;
}

function renderAftersalesRunDetails(reply, runRecord, comparison) {
  if (comparison && !comparison.cancellationOnly && runRecord.alternatives?.length) {
    const alternatives = disclosure("查看候选航班");
    for (const flight of runRecord.alternatives) {
      const delta = flight.delta_cents;
      const difference = delta < 0 ? `预计退差 ${money(-delta)}`
        : delta > 0 ? `预计补差 ${money(delta)}` : "无需补退差额";
      const description = node("p", `${flight.date} · ${flight.flight_number} · ${cabins[flight.cabin]} · 余座 ${flight.available_seats} · ${difference}`);
      description.id = `aftersales-${comparison.selectionKey}-${alternatives.childElementCount}`;
      const item = node("div");
      item.append(description);
      const choose = comparisonAction("alternative", "比较此航班", () => run(async () => {
        if (!comparisonIsCurrent(comparison)) return;
        const params = new URLSearchParams({
          target_date: flight.date, flight_number: flight.flight_number, cabin: flight.cabin,
        });
        if (comparison.reason) params.set("reason", comparison.reason);
        await startAftersalesRun(`请比较改到${flight.date}的${flight.flight_number}${cabins[flight.cabin]}和取消退款。`,
          Object.fromEntries(params));
      }), item);
      choose.setAttribute("aria-describedby", description.id);
      alternatives.append(item);
    }
    reply.append(alternatives);
  }
  const steps = node("ol", undefined, "run-steps chat-run-steps");
  steps.setAttribute("aria-label", "本轮分析步骤");
  const options = runRecord.flight_options;
  const fields = runRecord.fields || {};
  const conditions = [fields.target_date || options?.target_date, fields.flight_number,
    cabins[fields.cabin || options?.cabin], reviewReasons[fields.reason] || fields.reason].filter(Boolean);
  if (conditions.length) steps.append(node("li", "核对条件 · " + conditions.join(" · ")));
  for (const step of runRecord.trace || []) {
    if (comparison?.cancellationOnly && ["preview_change", "find_alternatives"].includes(step.tool)) continue;
    const outcome = step.code ? comparisonUnavailable({code: step.code}) : aftersalesToolStatuses[step.status];
    const label = aftersalesToolLabels[step.tool] || step.tool;
    const source = ["fixed_fallback", "fixed_rules"].includes(step.decision_source) ? "固定规则 · " : "";
    steps.append(node("li", source + label + " · " + (outcome || step.status || "待核验")));
  }
  for (const trial of options?.tradeoffs || runRecord.tradeoffs || []) {
    const budget = trial.dimension === "budget";
    const change = budget ? "保留时段，调整预算" : "保留预算，推迟起飞";
    const result = trial.status === "available" && trial.item
      ? trial.item.flight_number + " · " + (budget ? "超出 " + money(trial.over_budget_cents)
        : "晚 " + trial.minutes_later + " 分钟") : "无可用航班";
    steps.append(node("li", change + " · " + result));
  }
  const modes = {"postgres-worker-v2-live": "DeepSeek", "postgres-worker-v2-mock": "本地模型替身"};
  const delivery = options?.delivery_mode;
  const mode = delivery === "fixed_rules" ? "固定规则" : delivery === "fixed_fallback"
    ? "模型中断后由固定规则接续" : modes[runRecord.provider_mode] || runRecord.provider_mode || "分析记录";
  const counts = runRecord.counters;
  const summary = [mode];
  if (counts) {
    summary.push(`决策 ${counts.model_calls ?? "—"} 次`, `工具 ${counts.tool_calls ?? "—"} 次`);
    if (counts.routing_calls) summary.push(`意图识别 ${counts.routing_calls} 次`);
  }
  if (steps.childElementCount) reply.append(steps);
  const details = disclosure("查看退改分析依据");
  details.classList.add("analysis-audit");
  details.hidden = !developerVisible;
  details.open = developerVisible;
  details.append(node("p", summary.join(" · ")));
  line("运行 ID", runRecord.run_id, details);
  for (const step of runRecord.trace || []) line(step.tool, step.code || step.status, details);
  reply.append(details);
}

async function showAftersalesAnalysis(text, record, pending = null) {
  const previousComparison = pending?.previousComparison;
  flightOffers = null;
  if (record.flight_options) {
    if (record.flight_options.reservation_id && !state.reservation && !state.request && !state.quote) {
      const order = await request(`/reservations/${encodeURIComponent(record.flight_options.reservation_id)}`);
      if (pending && pending !== pendingAftersalesRun) return;
      showReservation(order);
    }
    pendingComparison = lastComparison = null;
    showFlightOffers(text, record, pending);
    return;
  }
  const result = record.comparison;
  if (!result || !["answer", "needs_info"].includes(record.state)) {
    if (record.state === "needs_info" && previousComparison?.reservationId === state.reservation?.reservation_id) {
      pendingComparison = previousComparison;
    }
    const reply = analysisReply(text, record.action?.message || "本轮退改分析已结束。可重新发起比较。", pending);
    renderAftersalesRunDetails(reply, record);
    return;
  }

  const reservationId = result.reservation_id;
  if ((pending?.reservationId && pending.reservationId !== reservationId)
      || (state.reservation?.reservation_id !== reservationId && (state.request || state.quote))) {
    analysisReply(text, "这份分析属于另一笔订单。请先切换至该订单，再读取退改分析。", pending);
    return;
  }
  if (state.reservation?.reservation_id !== reservationId || state.reservation.version !== result.reservation_version) {
    const latest = await request(`/reservations/${encodeURIComponent(reservationId)}`);
    if (pending && pending !== pendingAftersalesRun) return;
    showReservation(latest);
  }
  if (state.reservation.version !== result.reservation_version) {
    analysisReply(text, "订单已变化，请按当前条件重新比较。", pending);
    return;
  }
  pendingComparison = null;
  lastComparison = null;
  const context = new URLSearchParams(pending?.params || undefined);
  for (const field of ["target_date", "flight_number", "cabin", "reason"]) {
    const value = record.fields?.[field];
    if (typeof value === "string") context.set(field, value);
  }
  if (result.change.status === "available") {
    for (const field of ["target_date", "flight_number", "cabin"]) {
      if (typeof result.change[field] === "string" && !context.has(field)) context.set(field, result.change[field]);
    }
  }
  if (record.alternatives?.length && !context.has("target_date")) {
    context.set("target_date", record.alternatives[0].date);
  }
  const reason = result.cancellation.reason || context.get("reason");
  if (reason) context.set("reason", reason);
  const comparison = {reservationId, reservationVersion: result.reservation_version, reason,
    selectionKey: record.run_id, reply: null};
  lastComparison = comparison;
  const followup = new Set(result.change.status === "needs_info" ? result.change.missing : []);
  if (result.cancellation.status === "needs_info") followup.add("reason");
  if (["flight_unavailable", "insufficient_seats", "no_change"].includes(result.change.code)) {
    for (const field of ["target_date", "flight_number", "cabin"]) followup.add(field);
  } else if (["invalid_date", "outside_booking_window"].includes(result.change.code)) {
    followup.add("target_date");
  }
  if (pending?.cancellationOnly) {
    comparison.cancellationOnly = true;
    followup.clear();
    if (result.cancellation.status === "needs_info") followup.add("reason");
  }
  if (followup.size) {
    pendingComparison = {params: context, cancellationOnly: comparison.cancellationOnly, missing: [...followup], reservationId,
      previousTurnKey: record.state === "needs_info" ? record.run_id : null};
  }
  renderAftersalesComparison(text, result, comparison, record, pending);
}

// Persist only identifiers and display mode. Reauthorize results on every read.
function aftersalesStorageKey() {
  const actor = state.session;
  return actor?.role === "traveler" ? `airline-aftersales:${actor.workspace}:${actor.user_id}` : null;
}

function rememberAnalysis(turnKey, reservationId, mode = "change") {
  const key = aftersalesStorageKey();
  if (!key) return;
  try {
    if (turnKey && mode === "schedule") sessionStorage.setItem(key, JSON.stringify({turnKey, mode}));
    else if (turnKey && reservationId) {
      const saved = {turnKey, reservationId};
      if (mode === "cancellation") saved.cancellationOnly = true;
      sessionStorage.setItem(key, JSON.stringify(saved));
    }
    else sessionStorage.removeItem(key);
  } catch { /* The manual run lookup also works without session storage. */ }
}

function stopWatchingAnalysis() {
  clearTimeout(pendingAftersalesRun?.timer);
  pendingAftersalesRun = null;
}

function forgetAnalysis() {
  stopWatchingAnalysis();
  rememberAnalysis(null);
}

function watchAnalysis(turnKey, reservationId, cancellationOnly = false) {
  stopWatchingAnalysis();
  pendingAftersalesRun = {turnKey, reservationId, cancellationOnly, delay: 800, deadline: Date.now() + 90000};
  return pendingAftersalesRun;
}

function pendingStatus(pending, text, status) {
  pending.status = status;
  const label = pending.discovery ? "选航" : "退改分析";
  const message = status === "queued" ? `${label}已排队，结果会显示在这里。`
    : status === "running" ? `${label}正在运行，结果会显示在这里。`
    : `${label}结果待核对，请点击「查询本轮退改分析」。`;
  analysisReply(text, message, pending);
  clearTimeout(pending.timer);
  if (!status) return;
  if (Date.now() >= pending.deadline) {
    pendingStatus(pending, null, null);
    return;
  }
  pending.timer = setTimeout(async () => {
    if (pending !== pendingAftersalesRun) return;
    if (state.busy) {
      pendingStatus(pending, null, status);
      return;
    }
    try {
      await readAftersalesAnalysis(pending.turnKey, null);
    } catch (error) {
      if (error.status === 401) invalidateIdentity();
      say(error.message, true);
    } finally {
      controls();
    }
  }, pending.delay);
  pending.delay = Math.min(3000, pending.delay * 1.5);
}

async function startAftersalesRun(text, input, mode = "change") {
  const schedule = mode === "schedule";
  const reservationId = schedule ? null : state.reservation.reservation_id;
  if (pendingAftersalesRun) {
    throw agentLocalError("上一轮退改分析仍在等待结果，请先查看本轮进度。");
  }
  const turnKey = crypto.randomUUID();
  const pending = watchAnalysis(turnKey, reservationId, mode === "cancellation");
  pending.discovery = input.search_flights === true;
  pending.params = input.text === undefined ? new URLSearchParams(input) : null;
  pending.previousComparison = input.previous_turn_key || (pending.cancellationOnly && pendingComparison?.cancellationOnly)
    ? pendingComparison : null;
  const previousOffers = flightOffers;
  flightOffers = null;
  pendingComparison = null;
  lastComparison = null;
  rememberAnalysis(turnKey, reservationId, mode);
  let record;
  try {
    const path = schedule ? "/flight-search-runs" : `/reservations/${encodeURIComponent(reservationId)}/aftersales-runs`;
    record = await request(path, {turn_key: turnKey, ...input});
  } catch (error) {
    if (!error.status || error.status >= 500 || error.code === "aftersales_run_in_progress") {
      pendingStatus(pending, text, error.code === "aftersales_run_in_progress" ? "running" : null);
      return;
    }
    forgetAnalysis();
    if (error.code === "stale_state") {
      appendChatExchange(text, "订单已变化，请按当前条件重新比较。");
      return;
    }
    if (error.code === "aftersales_followup_unavailable") {
      appendChatExchange(text, "之前的退改分析无法继续。请重新发送完整的比较需求。");
      return;
    }
    if (error.code === "aftersales_busy") {
      flightOffers = previousOffers;
      if (previousOffers) rememberAnalysis(previousOffers.turnKey, previousOffers.reservationId, previousOffers.mode);
      pendingComparison = pending.previousComparison;
      if (pendingComparison?.previousTurnKey) rememberAnalysis(pendingComparison.previousTurnKey, reservationId,
        pendingComparison.cancellationOnly ? "cancellation" : "change");
      throw agentLocalError("当前退改分析较多，请稍后再发送。");
    }
    throw error;
  }
  if (["queued", "running"].includes(record.state)) {
    pendingStatus(pending, text, record.state);
    return;
  }
  await showAftersalesAnalysis(text, record, pending);
  stopWatchingAnalysis();
}

async function readAftersalesAnalysis(turnKey, command) {
  if (pendingAftersalesRun && pendingAftersalesRun.turnKey !== turnKey) {
    throw agentLocalError("请先查看当前退改分析，或新建对话后读取其他分析。");
  }
  const pending = pendingAftersalesRun || watchAnalysis(turnKey, null,
    lastComparison?.selectionKey === turnKey && lastComparison.cancellationOnly === true);
  if (pending.reading) return;
  clearTimeout(pending.timer);
  pending.reading = true;
  try {
    if (pending.reservationId && !state.reservation) {
      const order = await request(`/reservations/${encodeURIComponent(pending.reservationId)}`);
      if (pending !== pendingAftersalesRun) return;
      showReservation(order);
    }
    const record = await request(`/aftersales-runs/${encodeURIComponent(turnKey)}`);
    if (pending !== pendingAftersalesRun) return;
    if (["queued", "running"].includes(record.state)) {
      pending.discovery = record.raw_intent === "discover";
      pendingStatus(pending, command, record.state);
      return;
    }
    await showAftersalesAnalysis(command, record, pending);
    if (pending !== pendingAftersalesRun) return;
    const reservationId = record.flight_options?.reservation_id || record.comparison?.reservation_id;
    if (record.flight_options?.mode === "schedule") rememberAnalysis(turnKey, null, "schedule");
    else if (reservationId === state.reservation?.reservation_id && reservationId) {
      rememberAnalysis(turnKey, reservationId, pending.cancellationOnly ? "cancellation" : "change");
    }
    stopWatchingAnalysis();
  } catch (error) {
    if (pending !== pendingAftersalesRun) return;
    if (error.code === "aftersales_run_in_progress") {
      pendingStatus(pending, command, "running");
    } else if (!error.status || error.status >= 500) {
      pendingStatus(pending, command, null);
    } else {
      forgetAnalysis();
      if (error.code === "stale_state" || error.status === 404) {
        analysisReply(command, error.code === "stale_state" ? "该分析对应的订单已变化，请重新比较。"
          : "暂未查到该轮分析。可稍后重查，或发起新的比较。", pending);
      } else {
        throw error;
      }
    }
  } finally {
    pending.reading = false;
  }
}

async function restoreAftersalesAnalysis() {
  if (!aftersalesAgentEnabled()) return;
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(aftersalesStorageKey())); } catch { return; }
  if (!saved) return;
  const schedule = saved.mode === "schedule" && !saved.reservationId && state.agentCaps?.flight_discovery === true;
  const owned = Array.from($("reservationSelect").options).some(option => option.value && option.value === saved.reservationId);
  if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(saved.turnKey) || (!schedule && !owned)) {
    forgetAnalysis();
    return;
  }
  watchAnalysis(saved.turnKey, saved.reservationId, owned && saved.cancellationOnly === true);
  await readAftersalesAnalysis(saved.turnKey, null);
}

recoverAftersales.addEventListener("click", () => run(async () => {
  const pending = pendingAftersalesRun;
  if (pending) {
    pending.deadline = Date.now() + 90000;
    await readAftersalesAnalysis(pending.turnKey, null);
  }
}));

function wantsCancellation(text) {
  // Only explicit single-order requests. Policy questions, negation and comparisons keep their own routing.
  const intent = text.replace(/[，。！？、,!? ]/g, "");
  return /^(?:行程有变|个人原因|航司取消航班|改变计划)?(?:请问|请|麻烦)?(?:我想要|我要|我想|我需要|想要|想|能否|可以)?(?:帮我|给我)?(?:取消(?:我的|这个|这笔|当前|这张)?(?:订单|行程|机票|航班|票)|退票|退(?:掉)?这张(?:机)?票|办理退票)(?:吗|可以吗|能退多少|行程有变|个人原因)?$/.test(intent);
}

async function chooseCancellationOrder(text) {
  const session = state.session;
  await refreshChineseOrders();
  if (session !== state.session || state.reservation) return;
  const select = $("reservationSelect");
  const orders = Array.from(select.options).filter(option => option.value);
  const bubble = analysisReply(text, orders.length ? "请选择要退票的订单，我会先核对取消资格。" : "当前没有可见的本人订单。");
  const choice = {buttons: []};
  flightOfferOrderChoice = choice;
  const actions = node("div", undefined, "agent-actions");
  for (const option of orders) {
    const button = node("button", option.textContent, "secondary");
    button.type = "button";
    choice.buttons.push(button);
    button.addEventListener("click", () => {
      if (choice !== flightOfferOrderChoice || state.session !== session || state.busy || chatText.disabled) return;
      clearFlightOfferOrderChoice();
      if (state.reservation || state.request || state.quote || state.unknownSubmit || pendingAftersalesRun) {
        say("请先核对当前订单或正在处理的申请。", true);
        return;
      }
      run(async () => {
        forgetAnalysis();
        resetConversation();
        clearChineseOrderInputs();
        select.value = option.value;
        await loadSelectedReservation(option.value);
        if (session === state.session && state.reservation?.reservation_id === option.value) {
          await answerAftersalesComparison(text, false, text, true);
        }
      });
    });
    actions.append(button);
  }
  bubble.append(actions);
  chatLog.scrollTop = chatLog.scrollHeight;
}

async function answerAftersalesComparison(text, fromPending = false, shownText = text, cancellationOnly = false) {
  if (fromPending && pendingComparison?.cancellationOnly) cancellationOnly = true;
  if (!state.reservation) {
    appendChatExchange(text, "请先选择一笔本人订单，我才能比较改签和取消退款。");
    return;
  }
  const [dates, flights, choices] = previewFields(text);
  if ([dates, flights, choices].some(values => values.length > 1)) {
    appendChatExchange(text, "请一次提供一个改签日期、航班和舱位。");
    return;
  }
  const params = new URLSearchParams(fromPending ? pendingComparison.params : undefined);
  if (dates.length) params.set("target_date", dates[0]);
  if (flights.length) params.set("flight_number", flights[0]);
  if (choices.length) params.set("cabin", choices[0]);
  const reason = comparisonReason(text);
  if (reason) params.set("reason", reason);
  if (aftersalesAgentEnabled()) return startAftersalesRun(shownText, Object.fromEntries(params), cancellationOnly ? "cancellation" : "change");
  const reservationId = state.reservation.reservation_id;
  const result = await request(`/reservations/${encodeURIComponent(reservationId)}/aftersales-comparison?${params}`);
  if (result.reservation_version !== state.reservation.version) {
    const latest = await request(`/reservations/${encodeURIComponent(reservationId)}`);
    showReservation(latest);
  }
  const comparison = {reservationId, reservationVersion: result.reservation_version,
    cancellationOnly, reason: params.get("reason"), selectionKey: crypto.randomUUID(), reply: null};
  lastComparison = comparison;
  const missing = !cancellationOnly && result.change.status === "needs_info" ? [...result.change.missing] : [];
  if (result.cancellation.status === "needs_info") missing.push("reason");
  pendingComparison = missing.length ? {params, missing, reservationId, cancellationOnly} : null;
  renderAftersalesComparison(text, result, comparison);
}

async function answerRawAftersalesComparison(text, previousTurnKey = null) {
  if (!state.reservation) {
    appendChatExchange(text, "请先选择一笔本人订单，我才能比较改签和取消退款。");
    return;
  }
  const input = {text};
  if (previousTurnKey) input.previous_turn_key = previousTurnKey;
  await startAftersalesRun(text, input);
}

async function selectCancellation(comparison) {
  if (!comparisonIsCurrent(comparison)) return;
  // The proposal, if prepared, can be found in 我的售后 even if the POST response is lost.
  forgetAnalysis();
  let selected;
  try {
    selected = await request(`/reservations/${encodeURIComponent(comparison.reservationId)}/cancellation-selection`, {
      reason: comparison.reason,
      reservation_version: comparison.reservationVersion,
      selection_key: comparison.selectionKey
    });
  } catch (error) {
    if (!error.status || error.status >= 500) {
      comparison.selectionUnknown = true;
      throw agentLocalError("方案准备结果待核对。可再次点击同一选项读取本次结果。");
    }
    comparison.selectionUnknown = false;
    if (["stale_state", "stale_quote", "reservation_cancelled"].includes(error.code)) {
      lastComparison = null;
      throw agentLocalError("订单已变化，请刷新本人订单后重新比较。");
    }
    throw error;
  }
  lastComparison = null;
  pendingComparison = null;
  lastPricedItinerary = null;
  savedText = "";
  answers = new Map();
  requestBudget = null;
  conversationId = selected.request.request_id;
  showRequest(selected.request);
  showQuote(selected.quote);
  await loadAftersalesCases();
  const outcomeMessages = {
    superseded: "取消退款方案已失效，请重新比较当前订单。",
    expired: "取消退款方案已过期，请重新比较并准备新方案。",
    committed: "取消退款已办理，可查询原凭据。",
  };
  const message = outcomeMessages[selected.quote.status]
    || (terminal(selected.quote) ? "取消退款方案已结束，请核对当前状态。"
      : isConfirmed(selected.quote) ? "这份取消退款方案已有旅客确认，请由办理人员提交或核对办理结果。"
      : "已准备取消退款方案，请核对原行程、退款金额和去向后确认。");
  addMessage("改签助手", message);
  say(message);
}

function previewFields(text) {
  const dates = [...text.matchAll(new RegExp(chatDate, "g"))].map(match => isoChatDate(match[0]));
  const flights = [...text.matchAll(/(?<![A-Za-z0-9])HAT\d{3}(?![A-Za-z0-9])/gi)].map(match => match[0].toUpperCase());
  const matchedCabins = [...text.matchAll(/基础经济舱|基本经济舱|经济舱|商务舱|\bbasic[ _]economy\b|\beconomy\b|\bbusiness\b/gi)]
    .map(match => previewCabins[match[0].toLowerCase()]);
  return [dates, flights, matchedCabins].map(values => [...new Set(values)]);
}

function isoChatDate(value) {
  return value.replace(/^(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})[日号]$/,
    (_, year, month, day) => `${year}-${month.padStart(2, "0")}-${day.padStart(2, "0")}`);
}

async function answerChangePreview(text, previousParams = null, decision = null) {
  const [dates, flights, choices] = decision
    ? [decision.target_date, decision.flight_number, decision.cabin].map(value => value ? [value] : [])
    : previewFields(text);
  const reply = (message) => {
    addMessage("旅客", text);
    addMessage("改签助手", message);
    chatText.value = "";
  };
  if (!decision && ([dates, flights, choices].some(values => values.length > 1) || /或者|两个日期|哪(?:天|趟)更/.test(text))) {
    pendingPreview = null;
    reply("请一次提供一个日期、航班和舱位，我可以逐个查询并试算差额。");
    return;
  }
  const params = new URLSearchParams(previousParams || undefined);
  if (dates.length) params.set("target_date", dates[0]);
  if (flights.length) params.set("flight_number", flights[0]);
  if (choices.length) params.set("cabin", choices[0]);
  if (!manuallyEdited && state.request?.reservation_id === state.reservation.reservation_id) {
    params.set("request_id", state.request.request_id);
  }
  try {
    const result = await request(`/reservations/${encodeURIComponent(state.reservation.reservation_id)}/change-preview?${params}`);
    if (result.status === "needs_info") {
      pendingPreview = {params, missing: result.missing};
      const labels = {target_date: "目标出发日期", flight_number: "目标航班号（例如 HAT008）"};
      reply(`请提供${result.missing.map(key => labels[key]).join("、")}，我就能查询余座和试算差额。`);
      return;
    }
    pendingPreview = null;
    const delta = result.delta_cents;
    const amount = delta > 0 ? `共需补差 ${money(delta)}`
      : delta < 0 ? `共可退差 ${money(-delta)}` : "无需补退差额";
    const context = result.inferred_flight ? "按当前方案中的目标航班查询。" :
      result.inferred_cabin ? `未指定舱位，按原订单的${cabins[result.cabin]}查询。` : "";
    reply(`${context}${result.target_date} 的 ${result.flight_number}（${cabins[result.cabin]}）目前可改，剩余 ${result.available_seats} 座，可覆盖本单 ${result.party_size} 位旅客。按当前数据试算，${amount}。这次查询未生成或更改报价，也未核验付款方式。`);
  } catch (error) {
    const unavailable = {
      flight_unavailable: "原航班或指定目标航班在当前模拟数据中不可用。",
      insufficient_seats: "目标航班当前余座不足以覆盖本单乘客。",
      unsupported_cabin: "该订单或目标舱位不在当前改签支持范围内。",
    };
    if (!error.status || error.status === 401 || error.status === 403 || error.status >= 500) throw error;
    pendingPreview = null;
    reply(`${unavailable[error.code] || error.message} 本次查询未更改申请或报价。`);
  }
}

function paymentReplacement(text) {
  const request = state.request;
  const plan = lastPricedItinerary;
  if (!request || request.state === "closed" || plan?.requestId !== request.request_id
      || plan.revision !== request.revision || plan.reservationId !== state.reservation?.reservation_id) return null;
  // Only accept unambiguous payment changes, or an exact restatement of the
  // quoted itinerary and a new payment ID. Other edits go through the Agent.
  const matched = paymentCommand.exec(text);
  if (matched) return matched[1];
  const full = new RegExp(`^(?:请)?(?:将我的订单|把我的订单)?改签(?:至|到)\\s*(${chatDate})\\s*(?:的)?\\s*(HAT\\d{3})\\s*(?:航班)?[，, ]+\\s*(?:目标)?(经济舱|商务舱)[，, ]+\\s*(?:用|使用)\\s*(?:本人已登记的|我已登记的)?\\s*(?:礼品卡|信用卡)?\\s*(${chatPaymentId})(?:\\s*支付)?[。！!]?$`, "i").exec(text);
  if (!full) return null;
  const date = isoChatDate(full[1]);
  const cabin = full[3] === "经济舱" ? "economy" : "business";
  return date === plan.flight.date && full[2].toUpperCase() === plan.flight.flight_number && cabin === plan.flight.cabin
    ? full[4] : null;
}

const invalidateChatQuote = quoteInputsChanged;
quoteInputsChanged = function () {
  lastPricedItinerary = null;
  manuallyEdited = true;
  pendingPreview = null;
  paidTurn = null;
  proposedChange = null;
  invalidateChatQuote();
};

// The shared page registered its change handler before the chat enhancement.
for (const id of ["targetDate", "targetCabin"]) $(id).addEventListener("change", quoteInputsChanged);
$("flightResults").addEventListener("change", quoteInputsChanged);
$("paymentId").addEventListener("input", quoteInputsChanged);

const showChatQuote = showQuote;
showQuote = function (quote) {
  showChatQuote(quote);
  if (!terminal(quote) && quote.proposal?.new_flight) {
    lastPricedItinerary = {requestId: quote.request_id, revision: quote.proposal.request_revision,
      reservationId: quote.proposal.reservation_id, flight: quote.proposal.new_flight, quoteId: quote.quote_id};
    manuallyEdited = false;
  } else if (lastPricedItinerary?.quoteId === quote.quote_id) {
    lastPricedItinerary = null;
  }
};

function requestBudgetExhausted(record) {
  return record && (record.reason === "request_model_budget" || record.reason === "request_tool_budget"
    || record.counters?.total_models >= record.limits?.request_models
    || record.counters?.total_tools >= record.limits?.request_tools);
}

function budgetIsSpent() {
  return requestBudgetExhausted(state.agentRun) || (requestBudget && requestBudget.requestId === state.request?.request_id
    && (requestBudget.models >= state.agentCaps?.request_model_limit || requestBudget.tools >= state.agentCaps?.request_tool_limit));
}

function rememberBudget(requestId, projection) {
  if (!projection || !Number.isInteger(projection.models) || !Number.isInteger(projection.tools)) return;
  requestBudget = {requestId, models: projection.models, tools: projection.tools};
}

async function answerPaymentMethods(text, fromInput = true) {
  const reservation = await request(`/reservations/${encodeURIComponent(state.reservation.reservation_id)}`);
  const entries = (reservation.payment_methods || []).map((method) => {
    if (method.source === "gift_card") return `• 礼品卡 ${method.id}，余额 ${money(method.balance_cents)}`;
    return `• 信用卡 ${method.id}，本实例未提供额度或余额`;
  });
  addMessage("旅客", text);
  addMessage("改签助手", entries.length
    ? `本人已登记的付款方式\n${entries.join("\n")}\n本次是否可用，以核价时核验的差额和余额为准。`
    : "这笔订单没有可见的已登记付款方式。");
  if (fromInput) chatText.value = "";
}

paymentRead.addEventListener("click", () => run(() => answerPaymentMethods("查看付款方式", false)));

async function repricePayment(text, paymentId) {
  const current = state.request;
  const plan = lastPricedItinerary;
  const latest = await request(`/requests/${encodeURIComponent(current.request_id)}`);
  if (latest.revision !== current.revision || latest.quote_id !== plan.quoteId || latest.state === "closed") {
    lastPricedItinerary = null;
    clearChineseQuote("其他操作已更新当前申请，请先恢复申请并核对方案。");
    throw agentLocalError("当前申请已变化，请先读取最新记录。");
  }
  if (plan.quoteId) {
    const quote = await request(`/quotes/${encodeURIComponent(plan.quoteId)}`);
    if (terminal(quote)) {
      lastPricedItinerary = null;
      showQuote(quote);
      throw agentLocalError("原方案已经过期或被更新。请在对话里发送完整行程，生成新方案。");
    }
  }
  let saved;
  try {
    saved = await request(`/requests/${encodeURIComponent(current.request_id)}/supplements`, {
      revision: current.revision, text
    });
  } catch (error) {
    if (!error.status || error.status >= 500) unresolvedWrite = "supplement";
    throw error;
  }
  showRequest(saved);
  lastPricedItinerary = {...plan, revision: saved.revision, quoteId: null};
  clearChineseQuote("正在用指定付款方式重新核价。");
  chatText.value = "";
  try {
    const quote = await request(`/requests/${encodeURIComponent(saved.request_id)}/quotes`, {
      revision: saved.revision, target_flight_number: plan.flight.flight_number, target_date: plan.flight.date,
      cabin: plan.flight.cabin, payment_id: paymentId
    });
    state.request = {...saved, state: "proposal_ready", quote_id: quote.quote_id};
    $("requestState").textContent = labelStatus(state.request.state);
    showQuote(quote);
    addMessage("改签助手", "已用你指定的付款方式重新核价。请核对右侧新方案，尚未办理。");
    say("已重新核价。");
  } catch (error) {
    clearChineseQuote("当前没有可确认的新报价。可调整付款方式，或恢复申请核对结果。");
    if (error.status && error.status < 500 && error.status !== 401 && error.status !== 403) {
      addMessage("改签助手", `${error.message} 尚未生成新报价。可以再指定另一种本人已登记的付款方式。`);
      say(error.message, true);
      return;
    }
    if (!error.status || error.status >= 500) unresolvedWrite = "quote";
    throw error;
  }
}

function resetConversation() {
  clearFlightOfferOrderChoice();
  flightOffers = null;
  conversationId = null;
  savedText = "";
  answers = new Map();
  unresolvedWrite = null;
  continuationReady = false;
  lastPricedItinerary = null;
  requestBudget = null;
  manuallyEdited = false;
  pendingPreview = null;
  pendingComparison = null;
  lastComparison = null;
  stopWatchingAnalysis();
  paidTurn = null;
  proposedChange = null;
  clearConsultationDocuments();
  chatLog.replaceChildren();
  const welcome = node("p", state.agentCaps?.flight_discovery ? "告诉我想飞哪条航线、哪天出发和预算，我可以查航班票价，也可以按你的原订单试算改签。"
    : consultationEnabled() ? "可以先问票规，或选择一笔订单办理改签。"
    : "选择一笔订单，告诉我想改到哪天、哪趟航班。", "chat-empty");
  chatLog.append(welcome);
  if (consultation) showConsultation(consultation, false);
  chatText.value = "";
}

const showChatRequest = showRequest;
showRequest = function (record) {
  if (lastPricedItinerary && (lastPricedItinerary.requestId !== record.request_id
    || lastPricedItinerary.revision !== record.revision || lastPricedItinerary.quoteId !== record.quote_id)) lastPricedItinerary = null;
  showChatRequest(record);
  if (!record.quote_id && state.session?.role === "traveler") {
    const row = aftersalesCaseRowFor(record.request_id);
    if (row) row.querySelector(".pill").textContent = labelStatus(record.state);
  }
  if (conversationId !== record.request_id) {
    forgetAnalysis();
    // Keep payment answers read before the first request in this chat.
    if (conversationId !== null) resetConversation();
    conversationId = record.request_id;
    pendingPreview = null;
  }
  const current = record.text || "";
  if (current !== savedText) {
    const prefix = savedText + "\n";
    const addition = savedText && current.startsWith(prefix) ? current.slice(prefix.length) : current;
    if (addition.trim() && (proposedChange === null || addition.trim() !== proposedChange.text)) addMessage("旅客", addition);
    savedText = current;
    continuationReady = false;
  }
};

const showChatRun = renderAgentRun;
renderAgentRun = function (record) {
  showChatRun(record);
  if (record.request_id !== conversationId || record.state === "running") return;
  rememberBudget(record.request_id, {models: record.counters?.total_models, tools: record.counters?.total_tools});
  if (record.state === "completed" && record.action?.type === "answer" && !record.delivery_blocked && !manuallyEdited) {
    // A rejected price calculation still identifies the verified itinerary.
    // Keep it only within this loaded turn; after refresh, ask for full terms.
    const history = record.transcript || [];
    const feedback = history.findLast(m => m.role === "tool" && m.name === "quote_change");
    if (["insufficient_funds", "invalid_payment"].includes(feedback?.content?.reason)) {
      const call = history.flatMap(m => m.tool_calls || []).find(c => c.id === feedback.tool_call_id);
      const terms = call?.arguments;
      if (terms && state.request?.request_id === record.request_id && !state.request.quote_id) {
        lastPricedItinerary = {requestId: record.request_id, revision: record.revision,
          reservationId: state.reservation?.reservation_id, quoteId: null,
          flight: {flight_number: terms.target_flight_number, date: terms.target_date, cabin: terms.cabin}};
      }
    }
  }
  const help = {
    failed: "本轮运行失败。打开「开发者详情」可查看已保存的状态。",
    limit: requestBudgetExhausted(record)
      ? "这笔申请的累计 Agent 预算已用完。可以继续查询航班、差额和付款方式。要准备新方案，请新建对话。"
      : "本轮已达到运行预算或时限。当前申请的累计预算已保留。",
    unknown: "本轮结果未知。请先读取状态，避免重复启动。",
    cancelled: "本轮已取消。",
  };
  const text = record.delivery_blocked || record.policy_stale
    ? "当前政策无法核验，暂时无法交付方案。"
    : record.action?.type === "needs_info" && record.action.message.startsWith("请补充目标日期")
      ? "请告诉我目标出发日期，例如「2024年5月16日」。"
      : record.action?.message || help[record.state];
  if (text && !answers.has(record.run_id)) answers.set(record.run_id, addMessage("改签助手", text));
  else if (text) answers.get(record.run_id).textContent = text;
};

const resetChatBusiness = resetBusiness;
resetBusiness = function () {
  resetChatBusiness();
  showDeveloperDetails(false);
  consultation = null;
  pendingConsultation = null;
  consultationHistory.open = false;
  consultationStatus.textContent = "";
  consultationHistoryOptions([]);
  reviewQueue.replaceChildren();
  clearAftersalesCases();
  resetConversation();
};
$("reservationSelect").addEventListener("change", () => {
  forgetAnalysis();
  resetConversation();
});

const loadChatCapabilities = loadAgentCapabilities;
loadAgentCapabilities = async function () {
  await loadChatCapabilities();
  await Promise.all([
    loadAftersalesCases(),
    reviewEnabled("operator") ? showOperatorReviews().catch(error => {
      if (error.status === 401) throw error;
      reviewQueue.replaceChildren(node("p", "暂时无法读取待办，请点击「刷新待办」重试。"));
    }) : null,
  ]);
  if (!consultationEnabled()) {
    await restoreAftersalesAnalysis();
    return;
  }
  try {
    const {items} = await request("/consultations");
    consultationHistoryOptions(items);
    consultationStatus.textContent = items.length ? "" : "还没有已保存的票规咨询。";
  } catch (error) {
    if (error.status === 401) throw error;
    consultationStatus.textContent = "暂时无法读取会话列表。";
  }
  resetConversation();
  await restoreAftersalesAnalysis();
};

// Both the chat command and the form recover over GET only.
async function restoreChatRequest(id) {
  await run(async () => {
    const record = await request(`/requests/${encodeURIComponent(id)}`);
    const reservation = await request(`/reservations/${encodeURIComponent(record.reservation_id)}`);
    const path = record.quote_id ? `/quotes/${encodeURIComponent(record.quote_id)}` : null;
    const quote = path ? await request(path) : null;
    const receipt = quote?.status === "committed" ? await request(`${path}/receipt`) : null;
    if (conversationId !== null && conversationId !== record.request_id) resetConversation();
    clearAgentRun();
    clearPolicySearch();
    continuationReady = false;
    showRequest(record);
    showReservation(reservation);
    manualPriceUncertain = false;
    if (quote) showQuote(quote);
    else clearChineseQuote("该申请当前没有有效方案。");
    if (receipt) {
      showReceipt(receipt);
      if (receipt.receipt) addMessage("改签助手", bookingResultMessage(receipt.receipt));
    } else if (record.operation !== "cancellation" && agentEnabled()) {
      await readCurrentChatRun(record);
    }
    say("已恢复申请。");
  });
}

$("loadRequest").addEventListener("click", async (event) => {
  const id = $("lookupRequestId").value.trim();
  if (state.session?.role !== "traveler" || !id) return;
  event.stopImmediatePropagation();
  await restoreChatRequest(id);
}, true);

function bookingResultMessage(receipt) {
  const completed = receipt.operation === "cancel_refund"
    ? `取消退款已办理。已模拟原路退款 ${money(receipt.refund_cents ?? Math.abs(receipt.signed_delta_cents))}。`
    : "这份方案已经办理。";
  return `${completed}凭据 ID：${receipt.receipt_id}。`;
}

function applyBookingReceipt(result) {
  if (result.receipt && result.receipt.quote_id === state.quote?.quote_id) {
    showReceipt(result);
    if (state.request?.request_id === state.quote.request_id) {
      state.request = {...state.request, state: "closed"};
      $("requestState").textContent = "已办理";
    }
  }
}

function addBookingReviewAction(target, quoteId, inChat) {
  const label = "提交办理结果核验";
  const button = node("button", label, "secondary");
  button.type = "button";
  button.addEventListener("click", () => run(async () => {
    let result;
    try {
      result = await request(`/quotes/${encodeURIComponent(quoteId)}/receipt-review`, {});
    } catch (error) {
      if (!error.status || error.status >= 500) {
        throw agentLocalError("核验结果待查询。请保留方案 ID，可再次提交本项核验。");
      }
      throw error;
    }
    button.remove();
    if (result.receipt) {
      applyBookingReceipt(result);
      if (inChat) appendChatExchange(label, bookingResultMessage(result.receipt));
      else say(bookingResultMessage(result.receipt));
    } else {
      const message = "已登记办理结果核验。请按待办 ID 查询进度。";
      if (inChat) {
        appendChatExchange(label, message);
        chatLog.lastElementChild.append(reviewDetails(result.task));
        chatLog.scrollTop = chatLog.scrollHeight;
      } else {
        target.append(reviewDetails(result.task));
        say(message);
      }
    }
  }));
  target.append(button);
}

function canReviewBookingOutcome(quote) {
  return isConfirmed(quote) || quote?.traveler_confirmed === true;
}

const originalReceiptDisplay = showReceipt;
showReceipt = function (result) {
  originalReceiptDisplay(result);
  if ((result.receipt || result.receipt_id) && state.quote) {
    updateListedCase(state.quote.request_id, {...state.quote, status: "committed"});
  }
  if (result.status === "pending" && reviewEnabled("operator") && canReviewBookingOutcome(state.quote)) {
    addBookingReviewAction($("receiptDetails"), state.quote.quote_id, false);
  }
};

async function answerBookingResult(text, quoteId) {
  const id = quoteId || state.quote?.quote_id;
  if (!id) {
    appendChatExchange(text, "当前没有可查询的方案。可发送「查看办理结果 方案ID」。");
    return;
  }
  const path = `/quotes/${encodeURIComponent(id)}`;
  const result = await request(`${path}/receipt`);
  if (result.receipt) {
    applyBookingReceipt(result);
    appendChatExchange(text, bookingResultMessage(result.receipt));
    return;
  }
  const eligible = reviewEnabled("traveler") && canReviewBookingOutcome(await request(path));
  appendChatExchange(text, "暂未查到这份方案的办理凭据。");
  if (eligible) {
    addBookingReviewAction(chatLog.lastElementChild, id, true);
    chatLog.scrollTop = chatLog.scrollHeight;
  }
}

const chatControls = controls;
controls = function () {
  chatControls();
  const role = state.session?.role;
  const traveler = role === "traveler";
  const running = state.agentRun?.state === "running";
  const uncertain = Boolean(agentStartRecord()?.unknown || unresolvedWrite || manualPriceUncertain);
  const closed = state.request?.state === "closed";
  const exhausted = budgetIsSpent();
  const consult = consultationEnabled();
  const compare = comparisonEnabled();
  const review = reviewEnabled("traveler");
  const selectingUnknown = Boolean(lastComparison?.selectionUnknown);
  if (exhausted || cancellationQuote(state.quote) || state.request?.operation === "cancellation") $("startAgent").disabled = true;
  if (selectingUnknown) {
    $("travelerControls").disabled = true;
    $("agentControls").disabled = true;
    $("startAgent").disabled = true;
  }
  orderGroup.disabled = $("travelerControls").disabled;
  chatPanel.hidden = role === "operator" || role === "viewer";
  developerToggle.hidden = !traveler;
  auditTools.hidden = !traveler || !developerVisible;
  travelerPanel.hidden = role === "operator" || role === "viewer";
  quotePanel.hidden = role === "viewer";
  travelerReviews.hidden = !review;
  travelerReviews.disabled = state.busy;
  recoverAftersales.hidden = !aftersalesAgentEnabled() || !pendingAftersalesRun;
  recoverAftersales.disabled = state.busy;
  casePanel.hidden = !aftersalesCasesEnabled();
  caseTitle.textContent = traveler ? "我的售后" : "待办理方案";
  reloadCases.textContent = traveler ? "刷新售后" : "刷新待办理";
  reloadCases.disabled = state.busy;
  caseControls.disabled = state.busy || (traveler && (running || uncertain || selectingUnknown));
  operatorReviews.hidden = !reviewEnabled("operator");
  for (const control of operatorReviews.querySelectorAll("button,select,textarea")) {
    control.disabled = state.busy;
  }
  quotePanel.classList.toggle("quote-awaiting-content", traveler && !state.quote);
  $("receiptControls").hidden = !state.quote;
  if (role === "operator" && !state.quote && !state.busy) recovery.open = true;
  chatText.disabled = !traveler || state.busy || running || uncertain || selectingUnknown;
  chatSend.disabled = chatText.disabled;
  consultationHistory.hidden = !consult;
  consultationSelect.disabled = state.busy || !consult;
  chatTitle.textContent = consult ? "航空售后对话" : "改签对话";
  $("quote-title").textContent = compare || cancellationQuote(state.quote) ? "售后方案" : "改签方案";
  const offers = currentFlightOffers();
  for (const button of chatLog.querySelectorAll("[data-flight-offer], [data-flight-tradeoff]")) {
    button.disabled = state.busy || !offers || button.closest(".chat-bubble") !== offers.reply
      || running || selectingUnknown || Boolean(unresolvedWrite || state.unknownSubmit || manualPriceUncertain);
  }
  for (const button of chatLog.querySelectorAll("[data-flight-refund]")) {
    button.disabled = state.busy || offers?.turnKey !== button.dataset.flightRefund;
  }
  const comparisonButtons = lastComparison && comparisonIsCurrent(lastComparison);
  for (const button of chatLog.querySelectorAll("[data-comparison-action]")) {
    button.disabled = state.busy || !comparisonButtons || button.closest(".chat-bubble") !== lastComparison.reply
      || (selectingUnknown && button.dataset.comparisonAction !== "cancellation")
      || (button.dataset.comparisonAction === "review" && Boolean(lastComparison.reviewTaskId));
  }
  $("confirmQuote").disabled = selectingUnknown;
  newChat.disabled = !traveler || state.busy || running
    || selectingUnknown || (!state.request && !unresolvedWrite && !paidTurn && !proposedChange
      && !consultation && !pendingConsultation && !lastComparison && !pendingAftersalesRun && !offers);
  chatRead.hidden = !traveler || !state.request || (!uncertain && Boolean(state.agentRun) && !running);
  chatRead.disabled = state.busy;
  paymentRead.disabled = !traveler || !state.reservation || state.busy;
  applyDecision.hidden = !proposedChange || !traveler;
  applyDecision.disabled = state.busy || running || uncertain || closed || exhausted;
  recoverDecision.hidden = !paidTurn || !traveler;
  recoverDecision.disabled = state.busy;
  if (state.agentCaps?.conversation_model_routing && !consult) chatSend.textContent = "发送给真实模型";
  else chatSend.textContent = "发送";
  if (state.agentCaps?.flight_discovery) liveAftersalesHint.textContent = "选航和退改比较使用 DeepSeek，发送问题可能计费。";
  liveAftersalesHint.hidden = !aftersalesAgentEnabled() || state.agentCaps.aftersales_real_model_configured !== true;
  chatRead.textContent = continuationReady ? "继续本轮" : "查看本轮结果";
  const clarification = state.agentRun?.state === "needs_info";
  chatText.placeholder = !state.reservation && state.agentCaps?.flight_discovery ? "说出航线、日期和预算，或直接问票规"
    : !state.reservation ? (consult ? "问票规，例如「自愿和非自愿退票有什么区别？」"
    : "先选择订单，或输入「恢复申请 申请ID」")
    : closed ? "可查看办理结果，或新建对话"
    : exhausted ? "仍可查询航班、差额和付款方式"
    : clarification ? "补充助手询问的信息"
    : state.agentCaps?.flight_discovery ? "说出想改到哪天、几点前起飞、预算多少"
    : compare ? "比较改签和取消退款，或查询航班与付款方式" : "输入改签需求，或查询航班、差额与付款方式";
  chatHint.textContent = !traveler ? "连接旅客账号后开始。"
    : unresolvedWrite === "create" ? "创建申请的结果未确认。可在「恢复申请或读取方案」查询；新建对话会另起申请。"
    : unresolvedWrite === "supplement" ? "补充是否保存尚未确认，请先点击「查看本轮结果」。"
    : unresolvedWrite === "quote" ? "核价结果未确认，请点击「查看本轮结果」。"
    : manualPriceUncertain ? "手工核价结果未确认，请点击「查看本轮结果」。"
    : selectingUnknown ? "取消退款方案准备结果待核对，请再次点击同一选项。"
    : uncertain ? "启动结果待核对，请点击「查看本轮结果」。"
    : continuationReady ? "已找到保存的需求，还没有运行。点击「继续本轮」即可启动。"
    : running && $("agentNotice").textContent.startsWith("状态查询已暂停") ? "连接暂时中断，请点击「查看本轮结果」。"
    : running ? "正在查找政策、航班或报价。"
    : pendingAftersalesRun?.status === "queued" ? "已排队，完成后会自动显示。"
    : pendingAftersalesRun?.status === "running" ? "正在查询，完成后会自动显示。"
    : pendingDemoFare() && clarification ? "也可用「查模拟费率：」开头，补充模拟费率问题的条件。"
    : pendingDemoFare() ? "可直接补充模拟费率问题中缺少的条件。"
    : closed ? "这笔申请已办理。可查看凭据、查询付款方式或新建对话。"
    : exhausted ? "累计 Agent 预算已用完。仍可查询航班、差额和付款方式。"
    : !state.reservation && state.agentCaps?.flight_discovery ? "可直接说出航线、日期和预算，或查询票规。"
    : !state.reservation ? (consult ? "查票规无需选订单。要试算或改签，请选择本人订单。"
      : "选中本人订单后开始，已有申请也可直接恢复。")
    : clarification ? (aftersalesAgentEnabled() && pendingComparison
      ? "回复会优先补充改签申请。若要继续退改比较，请加「退改比较补充：」。"
      : "在下方回复即可继续同一笔申请。")
    : state.request && !state.agentRun && !state.quote ? "若这笔申请已有运行，可先查看本轮结果。"
    : state.agentCaps?.conversation_model_routing ? "真实模型请求可能计费；改签在模拟系统中办理。"
    : "本地模拟 · 最终办理需要旅客确认和办理人员提交。";
};

newChat.addEventListener("click", () => {
  if (state.busy || state.agentRun?.state === "running") return;
  state.request = state.candidate = null;
  manualPriceUncertain = false;
  consultation = null;
  pendingConsultation = null;
  consultationSelect.value = "";
  consultationStatus.textContent = "";
  forgetAnalysis();
  resetConversation();
  clearAgentRun();
  clearPolicySearch();
  clearChineseQuote("方案将在核价后显示。");
  for (const id of ["lookupRequestId", "lookupQuoteId", "requestText", "supplementText", "targetDate"]) $(id).value = "";
  $("requestInfo").textContent = "尚未建立申请";
  $("requestState").textContent = "尚无申请";
  $("flightResults").textContent = "尚未查询。";
  if (state.reservation) showReservation(state.reservation);
  controls();
  chatText.focus();
});

async function saveChange(text, modelDirected = false) {
  flightOffers = null;
  pendingPreview = null;
  pendingComparison = null;
  lastComparison = null;
  if (state.request?.operation === "cancellation") {
    say("这笔申请已选为取消退款。要比较改签，请新建对话。", true);
    controls();
    return;
  }
  const paymentId = modelDirected ? null : paymentReplacement(text);
  if (paymentId) {
    await run(() => repricePayment(text, paymentId));
    return;
  }
  if (state.request?.state === "closed" || budgetIsSpent()) {
    say(state.request.state === "closed" ? "这笔申请已办理。要变更行程，请新建对话。"
      : "这笔申请的累计 Agent 预算已用完。要准备新方案，请新建对话。", true);
    return;
  }
  if (!modelDirected && paymentCommand.test(text) && !clarificationReply(text)) {
    addMessage("旅客", text);
    addMessage("改签助手", "当前没有可沿用的报价行程。请在对话里发送完整日期、航班、舱位和付款方式。");
    chatText.value = "";
    return;
  }
  const additionalText = state.request?.text ? `${state.request.text}\n${text}` : text;
  if (Array.from(additionalText).length > 1024) {
    say("这笔申请的需求文本已超过 1024 字。请新建对话并简要写明完整条件。", true);
    return;
  }
  continuationReady = false;
  let saved = false;
  await run(async () => {
    const current = state.request;
    let record;
    try {
      record = current
        ? await request(`/requests/${encodeURIComponent(current.request_id)}/supplements`, {revision: current.revision, text})
        : await request("/requests", {reservation_id: state.reservation.reservation_id, text});
    } catch (error) {
      if (!error.status || error.status >= 500) unresolvedWrite = current ? "supplement" : "create";
      throw error;
    }
    showRequest(record);
    clearChineseQuote("方案将在核价后显示。");
    chatText.value = "";
    unresolvedWrite = null;
    saved = true;
    await loadAftersalesCases();
  });
  if (saved) $("startAgent").click();
}

function sameTurn(turn) {
  return turn.reservation_id === state.reservation?.reservation_id
    && turn.request_id === (state.request?.request_id ?? null)
    && turn.revision === (state.request?.revision ?? null);
}

async function showModelDecision(turn, result) {
  if (!sameTurn(turn)) { paidTurn = null; return; }
  if (result.state === "unknown" || result.state === "absent") {
    say(result.state === "absent" ? "暂未读取到本轮决策。可继续查询，或开始新对话。"
    : "本轮结果未知。可继续查询本轮状态，或新建对话。", true);
    return;
  }
  paidTurn = null;
  if (result.state === "limit") { say("真实模型实例已达到调用或费用上限。仍可查看付款方式与办理结果。", true); return; }
  if (result.state !== "ready") { say("模型判断已过期，请恢复最新申请。", true); return; }
  const decision = result.decision;
  if (decision.intent === "preview") return answerChangePreview(turn.text, pendingPreview?.params, decision);
  if (decision.intent === "payment_methods") return answerPaymentMethods(turn.text);
  pendingPreview = null;
  chatText.value = "";
  if (decision.intent === "change" && (state.request?.state === "closed" || budgetIsSpent())) {
    addMessage("旅客", turn.text);
    addMessage("改签助手", "当前申请已办理或已达到运行上限。要准备新方案，请新建对话。");
  } else if (decision.intent === "change") {
    proposedChange = turn;
    addMessage("旅客", turn.text);
    addMessage("改签助手", "我把这条消息理解为改签需求。点「按这条需求生成方案」，或继续询问。");
  } else {
    addMessage("旅客", turn.text);
    addMessage("改签助手", decision.reason === "mixed_intent" ? "请把查询与改签需求分开发送。"
      : "请说明要查询的条件或明确的改签需求。");
  }
}

applyDecision.addEventListener("click", async () => {
  if (applyDecision.disabled || !proposedChange) return;
  const turn = proposedChange;
  if (sameTurn(turn)) await saveChange(turn.text, true);
  proposedChange = null;
  controls();
});

recoverDecision.addEventListener("click", () => run(async () => {
  const turn = paidTurn;
  if (turn) await showModelDecision(turn, await request(`/conversation-decisions/${encodeURIComponent(turn.turn_key)}`));
}));

chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (chatText.disabled || !chatText.value.trim()) return;
  const text = chatText.value.trim();
  clearFlightOfferOrderChoice();
  if (flightDataQuestion(text)) {
    await run(() => showFlightDataReference(text));
    return;
  }
  if ((state.reservation?.party_size ?? 2) > 1 && /改签|改期|退票|退款|取消|改到|只改|只退|拆单/.test(text)
      && /(?:只(?:想|要|能)?(?:给|帮|替|为|改|退)?(?:我(?:自己|一个人|一人|那张票)|其中[一两二1-5]|[一两二1-5](?:个|位|名)人?|同伴|同行人|孩子|小孩|家人)|其中(?:一位|一个人|一人)|拆单|部分(?:旅客|乘客|人)|(?:其他|其余|剩下).{0,6}(?:不变|不动|照旧))/.test(text)) {
    if (state.quote && !terminal(state.quote) && !state.unknownSubmit) {
      clearChineseQuote("本次只办理部分旅客的需求需要人工核验。");
    }
    if (flightOffers) flightOffers.selected = null;
    const order = state.reservation;
    appendChatExchange(text, order
      ? `当前订单有 ${order.party_size} 位乘机人，自助改签和退票按整单办理。只处理部分旅客需要人工核验分开办理的条件。`
      : "只处理部分旅客时，需要先选择原订单并由人工核验。");
    if (order && reviewEnabled("traveler")) {
      const button = node("button", "申请人工核验", "secondary");
      const session = state.session;
      button.type = "button";
      button.addEventListener("click", () => {
        if (session === state.session && order.reservation_id === state.reservation?.reservation_id
            && order.version === state.reservation.version) run(() => sendReviewTask("申请人工核验部分旅客办理"));
      });
      chatLog.lastElementChild.append(button);
    }
    controls();
    return;
  }
  const restore = /^恢复申请\s+([0-9a-f]{32})[。！!]?$/.exec(text);
  if (restore) {
    await restoreChatRequest(restore[1]);
    chatText.value = "";
    return;
  }
  if (/^恢复申请[。！!？?]?$/.test(text)) {
    appendChatExchange(text, "请发送「恢复申请 申请ID」，或从右侧恢复申请。");
    return;
  }
  const receipt = /^(?:查看|查询|核对)办理结果(?:\s+([0-9a-f]{32}))?[。！!？?]?$/.exec(text);
  if (receipt) {
    await run(() => answerBookingResult(text, receipt[1]));
    return;
  }
  if (aftersalesAgentEnabled()) {
    const readAnalysis = /^(?:查看|查询)退改分析(?:\s+([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}))?[。！!？?]?$/.exec(text);
    if (readAnalysis) {
      const turnKey = readAnalysis[1] || pendingAftersalesRun?.turnKey;
      if (turnKey) await run(() => readAftersalesAnalysis(turnKey, text));
      else appendChatExchange(text, "请发送「查看退改分析 运行ID」。打开「开发者详情」后可在「查看退改分析依据」中复制运行 ID。");
      return;
    }
    const aftersalesReply = /^退改比较补充[:：]\s*(.+)$/s.exec(text);
    if (aftersalesReply) {
      const previousTurnKey = rawComparisonContext();
      if (previousTurnKey) {
        await run(() => answerRawAftersalesComparison(text, previousTurnKey));
      } else if (comparisonFollowup(aftersalesReply[1], true)) {
        await run(() => answerAftersalesComparison(aftersalesReply[1], true, text));
      } else {
        appendChatExchange(text, "请提供本次退改比较还需补充的条件，也可以重新发送完整比较需求。");
      }
      return;
    }
  }
  if (reviewEnabled("traveler")) {
    const reviewQuery = /^(?:查看|查询)人工核验(?:\s+([0-9a-f]{32}))?[。！!？?]?$/.exec(text);
    if (reviewQuery) {
      await run(() => showTravelerReviews(text, reviewQuery[1]));
      return;
    }
    if (/^(?:请)?(?:帮我)?(?:转人工|提交人工核验)[。！!]?$/.test(text)) {
      await run(() => sendReviewTask(text));
      return;
    }
  }
  if (comparisonEnabled() && wantsCancellation(text)) {
    await run(() => state.reservation ? answerAftersalesComparison(text, false, text, true) : chooseCancellationOrder(text));
    return;
  }
  if (comparisonEnabled() && pendingComparison?.cancellationOnly && comparisonFollowup(text)) {
    await run(() => answerAftersalesComparison(text, true));
    return;
  }
  const browsingFares = currentFlightOffers()?.mode === "schedule";
  if (!browsingFares && rawAftersalesEnabled() && asksForAftersalesComparison(text) && !consultationPrompt(text)) {
    await run(() => answerRawAftersalesComparison(text));
    return;
  }
  if (!browsingFares && comparisonEnabled() && !rawAftersalesEnabled() && (asksForAftersalesComparison(text) || comparisonFollowup(text))) {
    await run(() => answerAftersalesComparison(text, !asksForAftersalesComparison(text)));
    return;
  }
  if (asksAboutQuotedFare(text)) {
    await run(() => explainQuotedFare(text));
    return;
  }
  if (await handleFlightOfferMessage(text)) return;
  if (consultationEnabled() && consultationPrompt(text)) {
    await run(() => answerConsultation(text));
    return;
  }
  if (consultationEnabled() && ownOrderLookup(text)) {
    await run(async () => {
      await refreshChineseOrders();
      appendChatExchange(text, $("chineseOrderAccess").textContent);
    });
    return;
  }
  if (!state.reservation) {
    appendChatExchange(text, "请先选中本人订单，或发送「恢复申请 申请ID」。");
    return;
  }
  if (state.agentCaps?.conversation_model_routing) {
    if (paidTurn) { say("请先查询上次模型判断。", true); return; }
    proposedChange = null;
    const turn = {turn_key: crypto.randomUUID(), reservation_id: state.reservation.reservation_id,
      request_id: state.request?.request_id ?? null, revision: state.request?.revision ?? null, text,
      pending_preview: Boolean(pendingPreview)};
    paidTurn = turn;
    await run(async () => {
      let result;
      try { result = await request("/conversation-decisions", turn); }
      catch (error) {
        if (error.status && error.status < 500) paidTurn = null;
        throw error;
      }
      await showModelDecision(turn, result);
    });
    return;
  }
  const change = requestsChange(text);
  if (asksForPaymentMethods(text)) {
    if (mixedPaymentRequest(text)) {
      addMessage("旅客", text);
      addMessage("改签助手", "请分开发送查询与变更。你可以先问「有哪些付款方式，余额多少」，再另发明确的改签需求。");
      chatText.value = "";
    } else {
      await run(() => answerPaymentMethods(text));
    }
    return;
  }
  if (rawAftersalesEnabled()) {
    if (couldBeAftersalesComparison(text)) {
      await run(() => answerRawAftersalesComparison(text));
      return;
    }
    if (couldSupplyComparisonCondition(text) && !asksForChangePreview(text)) {
      await run(() => answerRawAftersalesComparison(text, rawComparisonContext()));
      return;
    }
    if (comparisonFollowup(text)) {
      await run(() => answerAftersalesComparison(text, true));
      return;
    }
  }
  if (asksForChangePreview(text)) {
    await run(() => answerChangePreview(text));
    return;
  }
  if (pendingPreview && ((pendingPreview.missing.includes("target_date") && dateReply.test(text))
      || (pendingPreview.missing.includes("flight_number") && flightReply.test(text)))) {
    await run(() => answerChangePreview(text, pendingPreview.params));
    return;
  }
  if (isNonAction(text) || (!change && !clarificationReply(text))) {
    addMessage("旅客", text);
    addMessage("改签助手", "这条消息没有变更申请。可以在这里问航班、差额或付款方式。要改签，请明确提供日期、航班、舱位和付款方式。");
    chatText.value = "";
    return;
  }
  await saveChange(text);
});

async function readCurrentChatRun(latest = null) {
  const requestId = requireRequest().request_id;
  const previousText = savedText;
  stopAgentPolling();
  state.agentEpoch += 1;
  const record = latest || await request(`/requests/${encodeURIComponent(requestId)}`);
  if (record.revision !== state.request.revision) clearChineseQuote("申请修订已更新，请核对当前结果。");
  showRequest(record);
  const recoveringQuote = unresolvedWrite === "quote" || manualPriceUncertain;
  if (recoveringQuote) {
    if (record.quote_id) showQuote(await request(`/quotes/${encodeURIComponent(record.quote_id)}`));
    else clearChineseQuote("该申请当前没有有效方案。");
  }
  const current = await request(`/requests/${encodeURIComponent(requestId)}/agent-runs/current`);
  rememberBudget(requestId, current.request_budget);
  if (!current.run) {
    const startRecord = agentStartRecord();
    if (startRecord) { startRecord.unknown = false; startRecord.runId = null; }
    clearAgentRun();
    continuationReady = !recoveringQuote && !budgetIsSpent() && Boolean(record.text?.trim())
      && record.state !== "closed" && !record.quote_id;
  } else if (current.run.action?.quote_id && current.run.action.quote_id !== record.quote_id) {
    clearAgentRun();
    agentNotice("旧运行的报价已被更新，可按对应运行 ID 核对历史。当前方案以申请为准。");
  } else {
    const next = await readAndDeliverAgent(current.run.run_id, agentContext(), {projection: current.run});
    if (next) scheduleAgentPoll(next);
  }
  if (unresolvedWrite === "supplement" && savedText !== previousText) chatText.value = "";
  unresolvedWrite = null;
  manualPriceUncertain = false;
  say("已读取本轮状态。");
}

chatRead.addEventListener("click", () => {
  if (continuationReady) {
    continuationReady = false;
    $("startAgent").click();
    controls();
    return;
  }
  run(readCurrentChatRun);
});

resetConversation();
controls();
