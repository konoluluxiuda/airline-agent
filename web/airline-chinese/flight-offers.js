"use strict";

// Render only host-projected schedule fares or candidates bound to one order version.
let flightOffers = null;

function currentFlightOffers() {
  return flightOffers && state.session?.role === "traveler" && !pendingAftersalesRun
    && flightOffers.session === state.session && (flightOffers.mode === "schedule"
      || (flightOffers.reservationId === state.reservation?.reservation_id
        && flightOffers.version === state.reservation?.version)) ? flightOffers : null;
}

function mentionsFlightRoute(text) {
  return /从.{1,18}(?:去|到|飞)|去[\p{Script=Han}A-Z]{2,}|[\p{Script=Han}]{2,6}(?:到|飞往?)[\p{Script=Han}]{2,6}|\b[A-Z]{3}\s*(?:到|去|飞往?|[-→])\s*[A-Z]{3}\b/iu.test(text);
}

function mentionsConnection(text) {
  return /中转|转机|转乘|换乘|联程|直飞|直达/.test(text);
}

function asksForConnectionSearch(text) {
  if (!mentionsConnection(text) || /政策|票规|规定|法规|签证|行李|直挂|登机口|航站楼|误机|误了|赔付|退票|退款/.test(text)) return false;
  return !/在哪里中转|哪[个座]机场中转|中转多久|中转时间够|转机时间够/.test(text);
}

function wantsFlightOffers(text) {
  if (asksForPaymentMethods(text) || consultationPrompt(text)
      || /退票|退款|取消订单|取消航班|改签规则|政策/.test(text)) return false;
  if (asksForConnectionSearch(text)) return true;
  const namedFlight = /HAT\d{3}/i.test(text);
  const preference = /预算|便宜|省钱|[最更]早|最晚|价格最低|合适|推荐|挑|筛|有哪些航班|有哪些班次|哪(?:些|一)?[趟班]|可选|不超过|最多.{0,3}补|之前.{0,4}(?:出发|起飞)/.test(text);
  const trip = mentionsFlightRoute(text) || /航班|机票|新票|新行程|班次|出发|起飞|改签|行程|经济舱|商务舱|(?:上午|下午|晚上|中午)(?:就)?走/.test(text);
  const pricedTrip = /\d+(?:\.\d+)?\s*(?:元|块)/.test(text);
  const ask = /帮我找|查(?:一下|查)?|挑|推荐|选(?:个|一|航班)|筛选|哪(?:些|一)?[趟班]|有什么|有哪些|有哪班/.test(text);
  return trip && (preference || ask || pricedTrip) && (!namedFlight || /其他|其它|另外|还有|替代/.test(text));
}

async function adjustsFlightSearch(text, offers) {
  if (!offers || asksForPaymentMethods(text) || /HAT\d{3}|政策|保险|退款|退票|礼品卡|信用卡|确认办理/i.test(text)) return false;
  if (asksForConnectionSearch(text) || (offers.connection && /不(?:要)?过夜|不跨天|当天到|当日到|允许过夜/.test(text))) return true;
  if (/预算|整单|总票价|总价|票价上限|补差|最多补|上限|不限|放宽|按.{0,7}(?:排序|排)|便宜|更早|更晚|最早|最晚|下午|上午|傍晚|中午|[前后]起飞|\d{1,2}[:：点时]|\d{1,2}月\d{1,2}[日号]|\d{4}-\d{2}-\d{2}|经济舱|商务舱/.test(text)) return true;
  if (/[\d一二两三四五六七八九十]\s*(?:个)?(?:人|位(?:旅客|乘客)?)/.test(text) || mentionsFlightRoute(text)) return true;
  if (/(?:改成|改为|换成|其实是|一共|总共|改到)?[\d一二两三四五六七八九十]+\s*(?:个)?(?:位旅客|名乘客|个人|人)(?!均)/.test(text)) return true;
  if (offers.status === "empty" && /取舍|差在哪|差在哪里|差多少|商量|通融|两个条件|两项条件|都不能|按原条件|只按原|停止试算|不要再试算|不再试算|不能晚|可以晚|晚点也行|分别.{0,10}(?:试算|列出|看看)/.test(text)) return true;
  if (!offers.missing?.length) return false;
  if (offers.missing.includes("party_size") && /^(?:按|接受|可以|确认)(?:相同|统一|同一|同)价(?:计算|试算)?[。！!]?$/u.test(text)) return true;
  const place = text.trim().replace(/[.。！？!?]+$/, "").trim();
  if (offers.mode === "schedule" && offers.missing.some(key => ["origin", "destination", "route"].includes(key))
      && /^(?:[\p{Script=Han}]{2,12}|[a-z][a-z -]{1,24})$/iu.test(place)) {
    // Ask the same local airport resolver as the search tool. Only a confirmed
    // location should dispatch a model turn. Other chat still reaches its own handler.
    const field = offers.origin ? "destination" : "origin";
    const label = field === "origin" ? "出发地" : "目的地";
    let recognized = false, ambiguous = false, completed = false;
    await run(async () => {
      const labeled = await request("/flight-search-orders", {text: label + "是" + place});
      recognized = Boolean(labeled.route?.[field]);
      if (!recognized) {
        const bare = await request("/flight-search-orders", {text: place});
        ambiguous = Boolean(bare.prompt) || /^[A-Z]{3}$/.test(place);
      }
      completed = true;
    });
    if (!completed || offers !== currentFlightOffers()) return null;
    if (recognized) return true;
    if (ambiguous) {
      appendChatExchange(text, `当前模拟班表无法确定“${place}”对应的机场。请提供${label}的具体机场名称或三字代码。`);
      return null;
    }
    return false;
  }
  return /出发地|目的地/.test(text) || /^\s*[A-Z]{3}\s*[。！!]?$/i.test(text)
    || /[元块]|^\d+[日号]|乘客|出发/.test(text);
}

function offerDifference(delta) {
  return delta === 0 ? "无需补退差额" : (delta < 0 ? "预计退差 " : "预计补差 ") + money(Math.abs(delta));
}

function showFlightOffers(text, record, pending) {
  const result = record.flight_options;
  const reply = analysisReply(text, record.action?.message || "已读取本次选航结果。", pending);
  const schedule = result.mode === "schedule";
  if (!schedule && (result.reservation_id !== state.reservation?.reservation_id
      || result.reservation_version !== state.reservation?.version)) {
    reply.querySelector("p").textContent = "这笔订单已变化，请按当前订单重新查找航班。";
    flightOffers = null;
    return;
  }
  const offers = {reservationId: result.reservation_id, version: result.reservation_version,
    mode: schedule ? "schedule" : "change", session: state.session, partySize: result.party_size,
    connection: schedule && (result.connection_mode === "one_stop" || result.criteria?.connection_mode === "one_stop"),
    date: result.target_date, cabin: result.cabin, filters: result.criteria || {},
    status: result.status, tradeoffs: result.tradeoffs || [],
    origin: result.origin || result.criteria?.origin, destination: result.destination || result.criteria?.destination,
    turnKey: record.run_id, items: result.items || [], missing: result.missing || [], reply};
  flightOffers = offers;
  if (schedule) reply.append(node("p", offers.connection
    ? "一次中转 · 模拟班表组合，两段票价分别计算"
    : "航班票价查询 · 仅供选航参考", "offer-conditions"));
  if (result.status === "available" || result.status === "empty") {
    const filters = result.criteria || {};
    const applied = [result.target_date, result.origin + " → " + result.destination,
      cabins[result.cabin], result.party_size + " 人"];
    if (offers.connection) {
      if (result.via_airport) applied.push("经 " + result.via_airport);
      applied.push(`中转停留 ${result.min_layover_minutes}–${result.max_layover_minutes} 分钟`);
      if (filters.same_day_arrival) applied.push("出发当天到达终点");
    }
    if (filters.earliest_departure) applied.push("最早 " + filters.earliest_departure + " 起飞");
    if (filters.latest_departure) applied.push("最晚 " + filters.latest_departure + " 起飞");
    if (Number.isInteger(filters.max_extra_cents)) applied.push("整单最多补 " + money(filters.max_extra_cents));
    if (Number.isInteger(filters.max_total_cents)) applied.push("整单票价上限 " + money(filters.max_total_cents));
    reply.append(node("p", applied.join(" · "), "offer-conditions"));
  }
  if (offers.items.length) {
    const orderLabel = result.sort_by === "earliest" ? "按出发时间从早到晚" : "按整单票价从低到高";
    reply.append(node("p", `${orderLabel}，显示 ${offers.items.length} 个，共 ${result.matched_count} 个符合条件。整组按同一模拟舱价计算，时刻采用模拟时区 EST。`));
    const list = node("ol", undefined, "flight-offer-list");
    for (const flight of offers.items) {
      const item = node("li");
      item.append(node("strong", `${flight.flight_number} · ${flight.departure_time} 起飞`));
      if (flight.segments?.length === 2) {
        for (const leg of flight.segments) {
          item.append(node("p", connectionLegText(leg)));
        }
        item.append(node("p", `${flight.transfer_airport} 换乘 · 停留 ${flight.layover_minutes} 分钟 · 全程 ${flight.elapsed_minutes} 分钟`));
      }
      item.append(node("p", `${cabins[flight.cabin]} · 余 ${flight.available_seats} 座 · 整单票价 ${money(flight.total_fare_cents)}`));
      if (!schedule) item.append(node("p", offerDifference(flight.delta_cents), "aftersales-amount"));
      const choose = node("button", `${schedule ? "查看" : "选择"} ${flight.flight_number}`, "secondary");
      choose.type = "button";
      choose.dataset.flightOffer = flight.flight_number;
      choose.addEventListener("click", () => {
        if (currentFlightOffers() === offers) selectFlightOffer(offers, flight, `我想看看 ${flight.flight_number}。`);
      });
      item.append(choose);
      list.append(item);
    }
    reply.append(list);
    if (offers.connection) reply.append(node("p", "余座取两段较少值。能否联票出票、行李直挂及受航司衔接保障，须向出票渠道或承运人核实。"));
  }
  if (offers.status === "empty" && offers.tradeoffs.length) {
    renderFlightTradeoffs(offers);
  }
  renderAftersalesRunDetails(reply, record);
  chatLog.scrollTop = chatLog.scrollHeight;
}

// Change exactly the bound from the host's read-only trial. The resulting
// search rechecks live availability and still requires a separate flight selection.
function trialSearchText(trial) {
  if (trial.dimension === "time") return `把最晚起飞时间改为${trial.item.departure_time}，按新条件重查。`;
  const total = trial.budget_field === "max_total_cents";
  const limit = total ? trial.item.total_fare_cents : trial.item.delta_cents;
  return `把整单${total ? "新票总价" : "补差"}上限改为${(limit / 100).toFixed(2)}元，按新条件重查。`;
}

async function applyFlightTradeoff(offers, trial, message) {
  if (currentFlightOffers() !== offers || state.busy || trial?.status !== "available" || !trial.item) return;
  const revised = trialSearchText(trial);
  return run(() => startAftersalesRun(message || revised, {
    text: revised, search_flights: true, previous_turn_key: offers.turnKey
  }, offers.mode));
}

function renderFlightTradeoffs(offers) {
  const list = node("ol", undefined, "flight-offer-list");
  for (const trial of offers.tradeoffs) {
    const budgetTrial = trial.dimension === "budget";
    const row = node("li");
    row.append(node("strong", budgetTrial ? "保留原起飞时段，试算多花多少钱" : "保留原预算，试算最早可推迟到几点"));
    const {item} = trial;
    if (item && trial.status === "available") {
      row.append(node("p", `${item.flight_number} · ${item.departure_time} 起飞 · 整单票价 ${money(item.total_fare_cents)}`
        + (offers.mode === "change" ? "，" + offerDifference(item.delta_cents) : "")));
      const label = trial.budget_field === "max_total_cents" ? "票价" : "补差";
      const cap = trial.budget_field === "max_total_cents" ? item.total_fare_cents : item.delta_cents;
      const detail = budgetTrial
        ? `比原${label}上限 ${money(trial.original_budget_cents)} 多 ${money(trial.over_budget_cents)}。`
        : `比原起飞上限 ${trial.original_latest_departure} 晚 ${trial.minutes_later} 分钟。`;
      row.append(node("p", detail));
      const action = node("button", budgetTrial ? `按整单${label}上限 ${money(cap)} 重查`
        : `按最晚 ${item.departure_time} 起飞重查`, "secondary");
      action.type = "button";
      action.dataset.flightTradeoff = trial.dimension;
      action.addEventListener("click", () => applyFlightTradeoff(offers, trial));
      row.append(action);
    } else {
      row.append(node("p", "仅调整这一项，仍无可用航班。"));
    }
    list.append(row);
  }
  offers.reply.append(list);
}

function respondToTradeoffChoice(offers, text) {
  // Only an explicit request to rerun a single displayed trial adopts its
  // limit. Other refinements are passed unchanged to the grounded parser.
  const choice = /^(?:好[的啊]?[,， ]*)?(?:请|那我|我|那)?(?:就)?(?:同意|接受|按|采用)(第一|第二|第1|第2|提高预算|增加预算|放宽预算|保留时间|推迟起飞|放宽时间|保留预算)(?:个|项|种)?(?:方案|选项|条件)?(?:来)?(?:[,， ]*(?:重新查(?:询)?|重查|再查(?:一下)?))?[。！!]?$/u.exec(text);
  if (choice) {
    const id = choice[1];
    const trial = id.startsWith("第") ? offers.tradeoffs[/[二2]/.test(id) ? 1 : 0]
      : offers.tradeoffs.find(item => item.dimension === (/提高预算|增加预算|放宽预算|保留时间/.test(id) ? "budget" : "time"));
    if (trial?.item) return applyFlightTradeoff(offers, trial, text).then(() => true);
  }
  if (choice || /^(?:请|我想|那我|那就)?(?:选|就选|看看|要|订|坐|给我订|帮我订)?(?:第[一二两三123][个班趟种项]?|这班|那班|HAT\d{3})(?:方案|航班)?(?:吧|呢)?[。！!?？]?$/i.test(text)
      || /gift_card_|credit_card_|直接提交|确认办理|直接付款/.test(text)) {
    appendChatExchange(text, "原条件下没有可选航班。请先明确要调整的上限，或点击相应的重查按钮。");
    return true;
  }
  return false;
}

function connectionLegText(leg) {
  return `${leg.flight_number} · ${leg.origin} ${leg.date} ${leg.departure_time} → ${leg.destination} ${leg.arrival_date} ${leg.arrival_time} · 余 ${leg.available_seats} 座 · 整组 ${money(leg.total_fare_cents)}`;
}

function selectFlightOffer(offers, flight, text) {
  offers.focused = flight;
  if (offers.connection && flight.segments?.length === 2) {
    appendChatExchange(text, flight.segments.map(connectionLegText).join("\n")
      + `\n在 ${flight.transfer_airport} 换乘，停留 ${flight.layover_minutes} 分钟。两段共 ${money(flight.total_fare_cents)}。`);
    return;
  }
  if (offers.mode === "schedule") {
    appendChatExchange(text, `${flight.date} · ${flight.flight_number} · ${flight.departure_time} 起飞 · ${cabins[flight.cabin]}。按 ${offers.partySize} 人计算，整单票价 ${money(flight.total_fare_cents)}。可继续比较起飞时间、调整日期或预算。`);
    return;
  }
  offers.selected = flight;
  appendChatExchange(text, `选中 ${flight.date} 的 ${flight.flight_number}，${flight.departure_time} 起飞，${cabins[flight.cabin]}。整单${offerDifference(flight.delta_cents)}。要准备改签方案，请提供本人登记的付款方式。也可以继续调整条件。`);
}

function namedOffers(text, offers) {
  const refs = text.matchAll(/第\s*([一二两三四五六七八九\d]+)\s*(?:个|班|趟|条|种|项)?|\b(HAT\d{3})\b/gi);
  return Array.from(refs, ([, ordinal, number]) => {
    if (number) {
      const found = offers.items.filter(item => item.flight_number === number.toUpperCase()
        || item.segments?.some(leg => leg.flight_number === number.toUpperCase()));
      return found.length === 1 ? found[0] : undefined;
    }
    const index = /^\d+$/.test(ordinal) ? Number(ordinal) : "一二三四五六七八九".indexOf(ordinal.replace("两", "二")) + 1;
    return offers.items[index - 1];
  });
}

function referencedFlight(text, offers, named) {
  if (named.length) return named.length === 1 ? named[0] : null;
  if (/最便宜|最省钱|最早(?:那|的)/.test(text)) {
    const key = /最早/.test(text) ? "departure_time" : "total_fare_cents";
    const best = offers.items.reduce((a, b) => a[key] <= b[key] ? a : b);
    return offers.items.filter(flight => flight[key] === best[key]).length === 1 ? best : null;
  }
  const time = /(\d{1,2})[:：](\d{2})/.exec(text);
  if (time) {
    const matches = offers.items.filter(f => f.departure_time === time[1].padStart(2, "0") + ":" + time[2]);
    return matches.length === 1 ? matches[0] : null;
  }
  const period = /(上午|下午|晚上|早上|早晨)/.exec(text);
  if (period) {
    const matches = offers.items.filter(f => {
      const hour = Number(f.departure_time.slice(0, 2));
      if (period[1] === "晚上") return hour >= 18;
      return period[1] === "下午" ? hour >= 12 && hour < 18 : hour < 12;
    });
    return matches.length === 1 ? matches[0] : null;
  }
  return offers.focused || (offers.items.length === 1 ? offers.items[0] : null);
}

function clarifyOffer(text, offers) {
  offers.focused = offers.selected = null;
  appendChatExchange(text, "请说明是上述哪一个候选，例如「选第二班」，也可以直接点击候选旁的选择按钮。");
}

function explainOfferPrice(text, offers, named, flight) {
  if (named.length === 2 && named.every(Boolean)) flight = named[0];
  if (!flight || named.length > 2 || named.some(item => !item)) return clarifyOffer(text, offers);
  const other = named.length === 2 ? named[1] : offers.items.find(item => item !== flight);
  const change = offers.mode === "change";
  let answer = `${flight.flight_number} 在 ${flight.departure_time} 起飞，${offers.partySize} 人整单票价为 ${money(flight.total_fare_cents)}`;
  answer += change ? `，相对原票${offerDifference(flight.delta_cents)}。` : "。";
  if (other && other !== flight) {
    const diff = flight.total_fare_cents - other.total_fare_cents;
    const minutes = item => Number(item.departure_time.slice(0, 2)) * 60 + Number(item.departure_time.slice(3, 5));
    const interval = minutes(flight) - minutes(other);
    const schedule = interval ? `${interval < 0 ? "早" : "晚"} ${Math.abs(interval)} 分钟起飞` : "同时起飞";
    answer += `同一条件下，${other.flight_number} 在 ${other.departure_time} 起飞，整单票价 ${money(other.total_fare_cents)}${change ? "，" + offerDifference(other.delta_cents) : ""}。两者相比，${flight.flight_number} ${schedule}，整单${diff ? (diff > 0 ? "贵 " : "便宜 ") + money(Math.abs(diff)) : "同价"}。`;
  }
  if (/为(?:什么|何)|原因/.test(text)) answer += "以上采用本次模拟航班报价，快照没有提供航司设定票价的原因。";
  if (offers.selected !== flight) offers.selected = null;
  offers.focused = flight;
  appendChatExchange(text, answer);
}

async function compareOriginalRefund(offers, flight, text) {
  if (offers !== currentFlightOffers() || offers.mode !== "change") return;
  const fields = flight ? {target_date: flight.date, flight_number: flight.flight_number, cabin: flight.cabin} : {};
  const reason = comparisonReason(text);
  if (reason) fields.reason = reason;
  await run(() => startAftersalesRun(text, fields));
}

async function answerOfferRefund(text, offers, flight) {
  if (offers.mode === "schedule") {
    appendChatExchange(text, "这份查询只包含模拟航班时刻和票价。尚未出票，无法给出可退金额。可选择一笔本人已有订单，按该订单核对退款条件。");
    return;
  }
  if (/(?:原(?:票|订单|机票)|当前订单|这张原票)/.test(text) && !/(?:不是|别查|不要查|先不查)/.test(text)) {
    await compareOriginalRefund(offers, flight, text);
    return;
  }
  if (flight && offers.selected !== flight) offers.selected = null;
  if (flight) offers.focused = flight;
  const subject = flight ? `${flight.flight_number} 是当前的改签候选` : "列表中的是改签候选";
  appendChatExchange(text, `${subject}，你仍持有原客票。现在可按原订单的取消原因试算退款；若想知道改签后再退的金额，需要按改签后的客票重新核验。`);
  const button = node("button", "查原订单退款", "secondary");
  button.type = "button";
  button.dataset.flightRefund = offers.turnKey;
  button.addEventListener("click", () => compareOriginalRefund(offers, flight, "查原订单退款"));
  chatLog.lastElementChild.append(button);
}

async function handleCandidateReference(text, offers) {
  const named = namedOffers(text, offers);
  const flight = referencedFlight(text, offers, named);
  if (offers.connection && /(?:中转|转机|转乘|换乘).{0,4}(?:多久|多长|哪里|哪[个座]机场|时间够|来得及)|(?:在哪|哪里|哪个机场).{0,3}(?:中转|转机|换乘)|(?:要等|等候|停留|衔接).{0,3}(?:多久|多长)/.test(text)) {
    if (!flight?.segments) clarifyOffer(text, offers);
    else {
      offers.focused = flight;
      const [first, second] = flight.segments;
      appendChatExchange(text, `在 ${flight.transfer_airport} 同机场换乘。前段 ${first.arrival_date} ${first.arrival_time} 抵达，后段 ${second.date} ${second.departure_time} 起飞，相隔 ${flight.layover_minutes} 分钟。为模拟班表时间差，实际能否赶上要结合航站楼、值机截止时间和航司衔接要求核实。`);
    }
    return true;
  }
  if (offers.connection && /(?:行李|直挂|航站楼|登机口|联票|联程票|同张票|保障|签证)/.test(text)
      && !/规定|法规|票规|政策|查资料/.test(text)) {
    appendChatExchange(text, "班表只提供航线、时间、余座与舱价，无法确定这两段能否联票出票、行李能否直挂或是否需要重新安检。请用两个航班号向承运人或出票渠道核对。");
    return true;
  }
  const changedTerms = /明天|后天|下周|换日期|改日|换舱|升舱|经济舱|商务舱|\d{1,2}月\d{1,2}|\d{4}-\d{2}-\d{2}|转机|中转|改航线|落地|换目的地|出发地|靠窗/.test(text);
  if (named.length && changedTerms) {
    offers.selected = null;
    appendChatExchange(text, "这份列表对应上面显示的日期、舱位和航线。请先单独说需要调整的条件，等新列表出现后再选航班。");
    return true;
  }
  if (/能退|可以退|退票|退款|如果取消|取消.{0,5}(?:呢|退多少)/.test(text) && !consultationPrompt(text)) {
    await answerOfferRefund(text, offers, flight);
    return true;
  }
  const priceQuestion = /为什么.{0,4}(?:贵|便宜)|为啥.{0,4}(?:贵|便宜)|(?:贵|便宜|差)(?:了)?多少|(?:多少(?:钱|元)|票价|差价|价格差异)|贵在哪/.test(text);
  if (priceQuestion && (named.length || /[这那]班/.test(text)) && !/预算|上限|付款|礼品卡/.test(text)) {
    explainOfferPrice(text, offers, named, flight);
    return true;
  }
  const choosing = /^(?:请|那|我|就|想|要|看|选|改签?到|换成|坐|用|[这那]班|第|HAT)/i.test(text)
    && (named.length || /[这那](?:一)?[班个趟]|最(?:便宜|省钱|早)的/.test(text))
    && !/预算|上限|最多补|不限|放宽|时间改为|改到\d|如果|比较|比价|和取消|哪些|为什么/.test(text)
    && !(named.length === 1 && /HAT\d{3}/i.test(text) && /改签至|改签到/.test(text));
  const barePayment = offers.selected && (paymentReply.test(text) || paymentCommand.test(text));
  if (!choosing && !barePayment) return false;
  if (offers.mode === "schedule" && !/退票|退款/.test(text)) {
    if (!flight) clarifyOffer(text, offers);
    else selectFlightOffer(offers, flight, text);
    return true;
  }
  const chosen = barePayment ? offers.selected : flight;
  if (!chosen) {
    clarifyOffer(text, offers);
    return true;
  }
  const payments = text.match(/(?:gift_card|credit_card)_\d+/gi) || [];
  const payForCandidate = /^(?:请|我想|那就|就)?(?:选(?:择)?|改到|坐|用)?(?:第[一二三两1-3]+[个班趟项]?|HAT\d{3}|[这那]班)[，,、 ]*(?:请)?(?:用|使用)(?:本人已登记的|我已登记的)?(?:礼品卡|信用卡)?(?:gift_card|credit_card)_\d+(?:支付|核价|准备方案)[。！!]?$/i.test(text);
  const prepare = barePayment || payForCandidate;
  if (isNonAction(text) || /(?:不|别)用|暂缓|算了|取消选择|先不|不要|别(?:动|选|提交|支付|扣)/.test(text) || payments.length > 1) {
    offers.focused = chosen;
    offers.selected = null;
    appendChatExchange(text, `${chosen.flight_number} 的整单${offerDifference(chosen.delta_cents)}。可以继续看候选，订单保持原行程。`);
  } else if (prepare && payments.length === 1) {
    if (state.request) {
      appendChatExchange(text, "当前还有已打开的售后申请。要另开一份改签方案，请点击「新建对话」后重新选择航班。");
    } else {
      const request = `请帮我改签至${chosen.date}的${chosen.flight_number}航班，${cabins[chosen.cabin]}，用${payments[0]}支付。`;
      await saveChange(request);
    }
  } else {
    selectFlightOffer(offers, chosen, text);
  }
  return true;
}

async function handleFlightOfferMessage(text) {
  if (state.agentCaps?.flight_discovery !== true || state.session?.role !== "traveler") return false;
  const offers = currentFlightOffers();
  if (offers?.tradeoffs.length && await respondToTradeoffChoice(offers, text)) return true;
  const connecting = /中转|转机|转乘|换乘|联程/.test(text) && asksForConnectionSearch(text);
  if (connecting && /改签|补差|改成联程票|用礼品卡|用信用卡|帮我订|直接订|直接买|要付款/.test(text)) {
    appendChatExchange(text, "可以查询一次中转的模拟班表和两段合计票价。已有客票的改签按原单的单航段办理。请说明只查中转、出发地、目的地、日期和人数。");
    return true;
  }
  if (connecting && offers?.mode === "change" && offers.origin && offers.destination && offers.date
      && !mentionsFlightRoute(text) && !/\d月|\d{4}-|预算|每人|整单|改到/.test(text)) {
    const route = `从${offers.origin}到${offers.destination}，${offers.date}，${offers.partySize}人，${cabins[offers.cabin]}`;
    const hours = (offers.filters.earliest_departure ? "，最早" + offers.filters.earliest_departure + "起飞" : "")
      + (offers.filters.latest_departure ? "，最晚" + offers.filters.latest_departure + "起飞" : "");
    const budget = Number.isInteger(offers.filters.max_total_cents) ? "，整组新票总价最多" + money(offers.filters.max_total_cents) : "";
    const query = route + hours + budget + "，" + text;
    appendChatExchange(text, `可按普通班表查询中转。查询条件为${query}。中转价格按两段票价合计，原票补差上限不适用于新票价。`);
    const search = node("button", "按此行程查中转", "secondary");
    search.type = "button";
    search.addEventListener("click", () => {
      if (currentFlightOffers() === offers) run(() => startAftersalesRun(query, {text: query, search_flights: true}, "schedule"));
    });
    chatLog.lastElementChild.append(search);
    return true;
  }
  const bookingFromSchedule = /gift_card_|credit_card_|扣款|付款|支付|确认办理|直接订票|帮我订|给我订|生成方案/.test(text)
    || /(?:改签|改到|改期|换成|改成|订)(?:至|到)?[^，,。]{0,24}(?:HAT\d{3}|第[一二三123][班个趟]?|[这那]班)/i.test(text);
  if (offers?.mode === "schedule" && bookingFromSchedule && !asksForPaymentMethods(text)) {
    appendChatExchange(text, "当前是航班票价查询，不能从这里订票、付款或生成改签方案。办理已有客票请在「本人订单」选择要变更的订单。");
    return true;
  }
  if (offers?.items.length && /^(?:请|我想|我|那我)?(?:先)?(?:取消(?:刚才的?|当前的?|这个|这次的?)?选择|放弃(?:这个|当前)?选择|(?:不要|不坐|不选|放弃|先别选)(?:这|那)(?:一)?(?:班|趟)(?:航班)?|(?:这|那)(?:一)?(?:班|趟)(?:航班)?(?:先)?(?:不要|不选|不坐)|算了)(?:了|吧)?[。！!]?$/u.test(text)) {
    offers.selected = offers.focused = null;
    appendChatExchange(text, "已取消候选选择。可以重新选一班，或继续调整查询条件。");
    return true;
  }
  if (offers?.mode === "change" && !offers.selected && !state.request
      && (paymentReply.test(text) || paymentCommand.test(text))) {
    appendChatExchange(text, "请先选择要改签的航班，再提供付款方式。");
    return true;
  }
  if (offers?.items.length && await handleCandidateReference(text, offers)) return true;
  if (!wantsFlightOffers(text)) {
    const continuation = await adjustsFlightSearch(text, offers);
    if (continuation === null) return true;
    if (!continuation) return false;
  }
  const previous = offers?.turnKey;
  await withFlightOfferOrder(text, (id, mode = "change", keepPrevious = true) => {
    const input = {text, search_flights: true};
    if (keepPrevious && previous && offers === currentFlightOffers() && mode === offers.mode
        && (mode === "schedule" || id === offers.reservationId)) input.previous_turn_key = previous;
    return run(() => startAftersalesRun(text, input, mode));
  }, offers?.mode, offers);
  return true;
}
