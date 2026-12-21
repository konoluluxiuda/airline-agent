"use strict";

const chineseExample = "请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。";
const identityHelp = demoAccount ? "" : "请粘贴本实例凭据文件中对应账号的令牌。";
const orderAccess = node("p", identityHelp, "small muted");
orderAccess.id = "chineseOrderAccess";
$("identity").after(orderAccess);
$("requestText").placeholder = "例如：" + chineseExample;
const requestHelp = node("p", "灰色文字是输入示例。只查询时可直接建立申请；需要 Agent 时请填写具体需求。", "small muted");
$("requestText").after(requestHelp);
$("requestText").maxLength = 1024;
$("supplementText").maxLength = 1024;
$("policyQuery").placeholder = "例如：改签时可以用礼品卡支付吗？";
$("policyQuery").maxLength = 1024;
$("agentRagHint").textContent = "可用中文描述需求，写明日期、航班号、舱位和本人已登记的付款方式 ID。政策查询通过固定中文词汇匹配英文原文。";
$("policyQuery").closest(".policy-rag-panel").querySelector("p.small.muted:last-of-type").textContent =
  "检索会按固定词汇展开中文查询。政策卡保留英文原文、版本和引用位置，供核对。";
const dateHelp = $("targetDate").closest(".form-grid").nextElementSibling;
const paymentSelect = node("select");
paymentSelect.id = "paymentSelect";
const paymentInput = $("paymentId");
const paymentLabel = document.querySelector('label[for="paymentId"]');
paymentLabel.after(paymentInput, $("paymentOptions"));
paymentLabel.replaceChildren(document.createTextNode("本人已登记付款方式"), paymentSelect);
paymentLabel.htmlFor = paymentSelect.id;
paymentInput.removeAttribute("list");
paymentInput.setAttribute("aria-label", "手动输入其他付款方式 ID");
paymentInput.placeholder = "输入付款方式 ID";
paymentInput.hidden = true;
const manualPayment = "__manual";
errors.outside_booking_window = "目标日期超出可查询范围，请按日历提示重新选择。";
errors.request_budget_exhausted = "本申请的累计 Agent 预算已用完，可手工核价或新建对话。";
errors.agent_text_too_long = "已保存的改签需求太长，请新建对话并简要写明完整条件。";
Object.assign(errors, {
  cancellation_policy_denied: "这笔订单不符合当前的取消条件。",
  cancellation_flight_review: "需要人工核验原航班状态后处理。",
  cancellation_airline_review: "旅客反馈航司取消，需要人工核实。",
  cancellation_insurance_review: "需要人工核验保险条款及取消原因。",
  cancellation_payment_review: "需要人工核验原支付记录后退款。",
  cancellation_request_not_changeable: "这笔申请已选为取消退款。可新建对话比较改签。",
  reservation_cancelled: "这笔订单已取消，不能继续办理。",
});
let manualPriceUncertain = false;

const refundMethods = {gift_card: "原礼品卡", credit_card: "原信用卡"};
const consentLabel = $("ownerConsent").parentElement;
const consentText = consentLabel.lastChild;
const defaultConsent = consentText.textContent;

function originalPaymentText(kind, paymentId) {
  const name = refundMethods[kind] || "原付款方式";
  return paymentId ? `${name} · ${paymentId}` : name;
}

function cancellationQuote(quote) {
  return quote?.proposal?.operation === "cancel_refund";
}

function renderChinesePayments(reservation) {
  const placeholder = node("option", "请选择付款方式");
  placeholder.value = "";
  paymentSelect.replaceChildren(placeholder);
  for (const method of reservation?.payment_methods || []) {
    if (!["gift_card", "credit_card"].includes(method.source)) continue;
    const label = method.source === "gift_card" ? `礼品卡 · 余额 ${money(method.balance_cents)}` : "信用卡";
    const option = node("option", `${label} · ${method.id}`);
    option.value = method.id;
    paymentSelect.append(option);
  }
  if (reservation) {
    const manual = node("option", "手动输入其他 ID");
    manual.value = manualPayment;
    paymentSelect.append(manual);
  }
  paymentInput.value = "";
  paymentInput.hidden = true;
}

const baseShowReservation = showReservation;
showReservation = function (reservation) {
  baseShowReservation(reservation);
  renderChinesePayments(reservation);
  if (reservation.status === "cancelled") {
    $("reservationDetails").append(node("p", "订单已取消。可查询原办理凭据。", "small muted"));
  }
};
renderChinesePayments(null);

function clearChineseQuote(message) {
  if (state.quote) clearQuoteForRevision();
  $("quoteState").textContent = "尚无方案";
  $("quoteDetails").textContent = message;
  $("receiptDetails").textContent = "暂无当前方案的办理凭据。";
  $("ownerConsent").checked = $("operatorConsent").checked = false;
  consentText.textContent = defaultConsent;
}

function quoteInputsChanged() {
  if (state.quote) {
    clearChineseQuote("条件已修改，请重新核价。已保存的报价可按方案 ID 查询。");
    if (state.agentRun?.state === "proposal_ready") {
      $("agentState").textContent = "历史运行";
      agentNotice("此运行对应此前保存的需求。手工条件已修改，请以本次核价结果为准。");
    }
    controls();
  }
}

const baseShowQuote = showQuote;
showQuote = function (quote) {
  consentText.textContent = cancellationQuote(quote)
    ? "我已核对要取消的行程、模拟退款金额与原付款方式，确认此方案。" : defaultConsent;
  if (!cancellationQuote(quote)) {
    baseShowQuote(quote);
  } else {
    const {proposal: p} = quote;
    state.quote = quote;
    state.unknownSubmit = false;
    $("lookupQuoteId").value = quote.quote_id;
    $("quoteState").textContent = labelStatus(quote.status);
    $("ownerConsent").checked = $("operatorConsent").checked = false;
    clear("quoteDetails");
    const box = $("quoteDetails");
    line("方案 ID", quote.quote_id, box);
    line("申请修订", p.request_revision, box);
    line("办理内容", "取消订单", box);
    line("原行程", flightText(p.old_flight), box);
    line("办理范围", proposalPassengerScope(p), box);
    const refundLabel = quote.status === "committed" ? "已模拟原路退款" : "预计原路退款";
    box.append(node("p", `${refundLabel} ${money(p.refund_cents ?? Math.abs(p.delta_cents))}`, "fare"));
    line("退款去向", originalPaymentText(p.payment_kind, p.payment_id), box);
    line("有效期", new Date(quote.expires_at * 1000).toLocaleString("zh-CN"), box);
    line("政策版本", p.policy_version, box);
    line("方案摘要", quote.digest, box);
    showEvidence(p.evidence, box);
    $("receiptDetails").textContent = quote.status === "committed"
      ? "取消退款已办理，可按方案 ID 查询凭据。"
      : "旅客确认后由办理人员提交，可按方案 ID 查询办理结果。";
  }
  if (quote.status === "superseded") {
    $("receiptDetails").textContent = "这份报价已被更新，保留供历史查询。";
  } else if (quote.status === "expired") {
    $("receiptDetails").textContent = "这份报价已过期，请重新核价并确认新方案。";
  }
};

const baseShowReceipt = showReceipt;
showReceipt = function (result) {
  baseShowReceipt(result);
  const receipt = result.receipt || (result.receipt_id ? result : null);
  if (receipt?.operation === "cancel_refund" || (receipt && cancellationQuote(state.quote))) {
    const box = $("receiptDetails");
    line("办理内容", "订单已取消", box);
    line("已模拟原路退款", money(receipt.refund_cents ?? Math.abs(receipt.signed_delta_cents)), box);
  }
};

const baseChineseRequest = request;
request = async function (path, body) {
  try {
    return await baseChineseRequest(path, body);
  } catch (error) {
    if (state.quote && body && path.startsWith(`/quotes/${encodeURIComponent(state.quote.quote_id)}/`)
        && /\/(confirm|submit)$/.test(path) && ["stale_quote", "quote_expired", "digest_mismatch"].includes(error.code)) {
      const status = error.code === "quote_expired" ? "expired" : "superseded";
      showQuote({...state.quote, status});
    }
    throw error;
  }
};

const baseControls = controls;
controls = function () {
  baseControls();
  const cancellation = cancellationQuote(state.quote) || state.request?.operation === "cancellation";
  const preparing = state.busy || !state.reservation || state.agentRun?.state === "running";
  $("targetDate").disabled = preparing || cancellation;
  $("targetCabin").disabled = preparing || cancellation;
  $("searchFlights").disabled = preparing || !state.request || cancellation;
  paymentSelect.disabled = preparing || cancellation;
  paymentInput.disabled = preparing || cancellation;
  $("createQuote").disabled = preparing || !state.request || manualPriceUncertain || cancellation;
  $("supplement").disabled = cancellation;
};

function clearChineseOrderInputs() {
  manualPriceUncertain = false;
  $("targetDate").value = "";
  $("targetCabin").value = "economy";
  $("requestText").value = "";
  $("supplementText").value = "";
  renderChinesePayments(null);
}
$("reservationSelect").addEventListener("change", clearChineseOrderInputs, true);

for (const id of ["targetDate", "targetCabin"]) {
  $(id).addEventListener("input", () => {
    state.candidate = null;
    $("flightResults").textContent = "查询条件已变化，请重新查询目标航班。";
    quoteInputsChanged();
  });
}
$("flightResults").addEventListener("change", quoteInputsChanged);
paymentSelect.addEventListener("change", () => {
  paymentInput.hidden = paymentSelect.value !== manualPayment;
  paymentInput.value = "";
  if (!paymentInput.hidden) paymentInput.focus();
  quoteInputsChanged();
});
paymentInput.addEventListener("input", quoteInputsChanged);

$("searchFlights").addEventListener("click", (event) => {
  quoteInputsChanged();
  state.candidate = null;
  $("flightResults").textContent = "暂无当前条件的航班结果。";
  if ($("targetDate").validity.valid) return;
  event.stopImmediatePropagation();
  $("flightResults").textContent = "日期超出可查询范围。";
  say(dateHelp.textContent, true);
}, true);

for (const [button, input] of [["loadQuote", "lookupQuoteId"], ["loadRequest", "lookupRequestId"]]) {
  $(button).addEventListener("click", () => {
    const id = $(input).value;
    if (id.trim() && state.quote) {
      clearChineseQuote("正在读取指定记录。");
      $(input).value = id;
    }
  }, true);
}

$("createQuote").addEventListener("click", (event) => {
  event.stopImmediatePropagation();
  run(async () => {
    const r = requireRequest(), c = state.candidate;
    const paymentId = paymentSelect.value === manualPayment ? paymentInput.value.trim() : paymentSelect.value;
    if (!c || !paymentId) throw agentLocalError("请选择候选航班和付款方式。");
    clearChineseQuote("正在核价，请稍候。");
    $("requestState").textContent = "待核对";
    try {
      const quote = await request(`/requests/${encodeURIComponent(r.request_id)}/quotes`, {
        revision: r.revision, target_flight_number: c.flight_number,
        target_date: c.date, cabin: c.cabin, payment_id: paymentId
      });
      state.request = {...r, state: "proposal_ready", quote_id: quote.quote_id};
      $("requestState").textContent = labelStatus(state.request.state);
      showQuote(quote);
      say("方案已核算，请核对行程、差额和付款方式。");
    } catch (error) {
      manualPriceUncertain = !error.status || error.status >= 500;
      clearChineseQuote(manualPriceUncertain ? "核价结果尚未确认，请先按申请 ID 恢复。"
        : "本次报价未通过。请核对提示，再调整条件或恢复申请。");
      if (!manualPriceUncertain && !["stale_revision", "already_committed", "access_denied", "authentication_required"].includes(error.code)) {
        state.request = {...r, state: "open", quote_id: null};
        $("requestState").textContent = labelStatus(state.request.state);
      }
      throw error;
    }
  });
}, true);

async function refreshChineseOrders() {
  let data;
  try {
    data = await request("/reservations");
  } catch (error) {
    orderAccess.textContent = "暂时无法读取本人订单，可点击「刷新订单」重试。";
    throw error;
  }
  const select = $("reservationSelect");
  const selected = state.reservation?.reservation_id;
  const placeholder = node("option", data.items.length ? "请选择订单" : "当前没有可见订单");
  placeholder.value = "";
  select.replaceChildren(placeholder);
  for (const order of data.items) {
    const option = node("option", `${order.reservation_id} · ${order.origin} → ${order.destination} · ${cabins[order.cabin] || order.cabin}`);
    option.value = order.reservation_id;
    select.append(option);
  }
  if (data.items.some((order) => order.reservation_id === selected)) select.value = selected;
  const current = data.items.find((order) => order.reservation_id === selected);
  if (current) {
    const chosenCabin = $("targetCabin").value;
    const selectedPayment = paymentSelect.value;
    const customId = paymentInput.value;
    showReservation(current);
    $("targetCabin").value = chosenCabin;
    paymentSelect.value = selectedPayment;
    paymentInput.hidden = paymentSelect.value !== manualPayment;
    if (!paymentInput.hidden) paymentInput.value = customId;
  }
  orderAccess.textContent = data.items.length
    ? `已读取 ${data.items.length} 笔本人订单。请在「本人订单」下拉框中选择。`
    : demoAccount ? "当前旅客没有可见订单。请核对所选演示身份。"
      : "当前旅客没有可见订单。请确认使用手册中指定的旅客令牌。";
}

const baseLoadCapabilities = loadAgentCapabilities;
loadAgentCapabilities = async function () {
  await baseLoadCapabilities();
  $("agentExample").textContent = chineseExample;
  const bounds = state.agentCaps?.date_window;
  if (bounds) {
    $("targetDate").min = bounds.min;
    $("targetDate").max = bounds.max;
    dateHelp.textContent = `模拟可查询日期 ${bounds.min} 至 ${bounds.max}。当日仅显示尚未起飞的航班。`;
  }
  if (state.session?.role === "viewer") {
    orderAccess.textContent = demoAccount ? "只读观察身份无法查看旅客订单。"
      : "已连接只读账号（viewer）。此账号不能查看订单。测试改签请换成 traveler-charge 等旅客账号的令牌。";
  } else if (state.session?.role === "operator") {
    orderAccess.textContent = state.agentCaps?.aftersales_cases ? "在「待办理方案」选择旅客已确认的方案。"
      : demoAccount ? "请用旅客提供的方案 ID 读取报价。"
      : "已连接办理人员账号。请用旅客提供的方案 ID 读取报价。";
  } else if (state.session?.role === "traveler") {
    await refreshChineseOrders();
  }
};

const baseSay = say;
say = function (message, bad) {
  baseSay(message === "身份已连接，请读取本人订单。" ? orderAccess.textContent : message, bad);
};

$("loadOrders").addEventListener("click", (event) => {
  event.stopImmediatePropagation();
  run(refreshChineseOrders);
}, true);

const baseRenderPolicySearch = renderPolicySearch;
renderPolicySearch = function (result, target, options) {
  baseRenderPolicySearch(result, target, options);
  const expansion = result.query_expansion;
  if (expansion && result.query_used !== result.input_query) {
    line("词汇展开后的检索式", result.query_used, target.firstElementChild);
  }
};

const baseResetBusiness = resetBusiness;
resetBusiness = function () {
  baseResetBusiness();
  consentText.textContent = defaultConsent;
  manualPriceUncertain = false;
  renderChinesePayments(null);
  orderAccess.textContent = identityHelp;
};
controls();

function asksAboutQuotedFare(text) {
  if (!state.quote || !state.reservation) return false;
  return /(?:为什么|为啥|怎么(?:算|得)|如何计算|怎么算出|算式|计算依据)/.test(text)
    && /票价|补差|退差|差额|费率|[%％]|(?:补|退)[了我]?\s*\d/.test(text);
}

async function explainQuotedFare(text) {
  const quote = await request(`/quotes/${encodeURIComponent(state.quote.quote_id)}`);
  const p = quote.proposal;
  if (p?.reservation_id !== state.reservation.reservation_id || !p.new_flight
      || ![p.party_size, p.old_fare_cents, p.new_fare_cents, p.delta_cents].every(Number.isSafeInteger)) {
    appendChatExchange(text, "这笔方案没有可用于计算改签差额的两份票价，请查看方案中的办理内容和金额。");
    return;
  }
  const settled = quote.status === "committed";
  const activeQuote = isConfirmed(quote) || quote.status === "awaiting_confirmation";
  const prefix = settled ? "已办理方案的记录" : activeQuote ? "当前待办理方案的核价" : "这份历史方案当时的核价";
  const difference = p.delta_cents < 0 ? "退差" : p.delta_cents > 0 ? "补差" : "差额";
  const reference = /费率|[%％]|表里|表上/.test(text)
    ? " 本单按原票与目标票的价差计算。资料库中的模拟费率表用于票规咨询，具体比例需按表内舱位和时段核对。"
    : "";
  appendChatExchange(text, `${prefix}使用整单 ${p.party_size} 人的票价。原票每人 ${money(p.old_fare_cents)}，${p.new_flight.flight_number} 每人 ${money(p.new_fare_cents)}。两者每人相差 ${money(Math.abs(p.new_fare_cents-p.old_fare_cents))}，乘以 ${p.party_size} 人，整单${difference} ${money(Math.abs(p.delta_cents))}。${reference}`);
  const source = disclosure("查看本单核价的政策依据");
  showEvidence(p.evidence, source);
  chatLog.lastElementChild.append(source);
}

function flightDataQuestion(text) {
  const subject = /航班|班表|班次|余座|票价|库存|时刻表|HAT\d{3}/i.test(text);
  const source = /真实|真假|真的|捏造|虚构|模拟的|实时|数据来源|数据.{0,5}哪[里来]|历史记录|真有这/.test(text);
  return (subject && source && !/模拟费率|票规|条例/.test(text))
    || /^(?:查看|查一下|看一下|看看)?(?:真实历史航班|航班数据来源|历史航班记录)[。？?！!]?$/u.test(text);
}

async function showFlightDataReference(text) {
  const explanation = "HAT 航班的时刻、票价和余座来自 τ²-Bench 的航空模拟快照，覆盖 20 个美国机场。工作台按该快照计算候选和报价；查询今天的航班状态、余票或实付票价，请以承运航司提供的信息为准。";
  appendChatExchange(text, explanation);
  if (!state.agentCaps?.flight_discovery) return;
  const card = chatLog.lastElementChild;
  const sample = await request("/flight-history-reference");
  const reference = disclosure(`查看真实历史记录：${sample.date} 迈阿密 → 洛杉矶（${sample.records.length} 班）`);
  const stamp = value => value ? `${value.slice(5, 10)} ${value.slice(11, 16)}` : "—";
  reference.append(node("p", "美国交通统计局 BTS 当月报表。起飞时间为迈阿密当地时间，到达时间为洛杉矶当地时间。此参考表只记录历史运行情况。"));
  const grid = node("table");
  const header = grid.createTHead().insertRow();
  for (const label of ["航班", "计划起飞", "实际起飞", "计划到达", "实际到达", "到达情况"]) {
    const th = node("th", label);
    th.scope = "col";
    header.append(th);
  }
  const body = grid.createTBody();
  for (const f of sample.records) {
    const delay = f.arrival_delay_minutes;
    const status = f.status === "cancelled" ? "取消" : f.status === "diverted" ? "备降"
      : delay === null ? "未报告" : delay === 0 ? "准点" : `${delay > 0 ? "晚" : "早"} ${Math.abs(delay)} 分钟`;
    const row = body.insertRow();
    for (const value of [f.flight, stamp(f.scheduled_departure), stamp(f.actual_departure),
      stamp(f.scheduled_arrival), stamp(f.actual_arrival), status]) row.insertCell().textContent = value;
  }
  const scroll = node("div", undefined, "historical-flights");
  scroll.append(grid);
  const link = node("a", "查看 BTS 官方数据说明");
  link.href = "https://www.transtats.bts.gov/Fields.asp?gnoyr_VQ=FGJ";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  reference.append(scroll, link);
  card.append(reference);
  if (/历史|例子|真实飞过/.test(text)) reference.open = true;
  chatLog.scrollTop = chatLog.scrollHeight;
}
