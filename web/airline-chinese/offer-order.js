// Bind a recommendation to a visible, owned order before starting a search.
let flightOfferOrderChoice = null;

function clearFlightOfferOrderChoice() {
  flightOfferOrderChoice?.buttons.forEach(button => { button.disabled = true; });
  flightOfferOrderChoice = null;
}

async function withFlightOfferOrder(text, onSelected, previousMode = null, previousOffers = null) {
  if (state.busy || state.session?.role !== "traveler") return;
  clearFlightOfferOrderChoice();
  const session = state.session;
  let response;
  await run(async () => { response = await request("/flight-search-orders", {text}); });
  if (!response || session !== state.session) return;
  const orders = response.items;
  const transferSearch = /中转|转机|转乘|换乘|联程/.test(text) && asksForConnectionSearch(text);
  if (response.prompt && previousMode !== "schedule" && !transferSearch) {
    appendChatExchange(text, response.prompt);
    return;
  }
  const newRoute = previousOffers && Object.entries(response.route || {}).some(
    ([key, value]) => previousOffers[key] && previousOffers[key] !== value);
  const browse = () => onSelected(null, "schedule", !newTrip && !newRoute);
  const wantsChange = /改签|改期|补差|最多补|多补|原订单/.test(text);
  const newTrip = /新行程|另买|新买|新订|没有(?:原)?订单|准备买票|想买票|新购|买机票|查新航班|另外(?:一张|一趟)|查新票|只(?:看|查)(?:机票|票价)|不(?:办|是)?改签/.test(text);
  if (transferSearch || newTrip || (previousMode === "schedule" && !wantsChange)
      || (!orders.length && !wantsChange)
      || (!state.reservation && !wantsChange && !Object.keys(response.route).length
          && !/原票|原行程|这趟|我的票/.test(text))) {
    await browse();
    return;
  }
  if (!orders.length) {
    appendChatExchange(text, "没有找到这条航线的本人订单。改签需要原订单，查询普通航班票价可以直接继续。");
    const button = node("button", "查这条航线的票价", "secondary");
    button.type = "button";
    const choice = {buttons:[button]};
    flightOfferOrderChoice = choice;
    button.addEventListener("click", async () => {
      if (flightOfferOrderChoice !== choice || session !== state.session || state.busy) return;
      clearFlightOfferOrderChoice();
      await browse();
    });
    chatLog.lastElementChild.append(button);
    return;
  }
  const select = async id => {
    if (session !== state.session || state.busy) return;
    clearFlightOfferOrderChoice();
    if (id !== state.reservation?.reservation_id) {
      if (state.request || state.quote || state.unknownSubmit || pendingAftersalesRun) {
        appendChatExchange(text, "当前订单还有正在处理的事项。请先核对该事项，再从「本人订单」切换到要查询的行程。");
        return;
      }
      await run(async () => {
        forgetAnalysis();
        resetConversation();
        clearChineseOrderInputs();
        $("reservationSelect").value = id;
        await loadSelectedReservation(id);
      });
    }
    if (session === state.session && state.reservation?.reservation_id === id) await onSelected(id, "change");
  };
  const current = orders.find(order => order.reservation_id === state.reservation?.reservation_id);
  if (current || orders.length === 1) {
    await select((current || orders[0]).reservation_id);
    return;
  }
  appendChatExchange(text, "你要查哪一笔原订单？选好后会沿用刚才说的条件。");
  const box = chatLog.lastElementChild;
  const choice = {buttons: []};
  flightOfferOrderChoice = choice;
  for (const order of orders) {
    const button = node("button", `${order.origin} → ${order.destination} · ${order.party_size}人 · ${order.reservation_id}`, "secondary");
    button.type = "button";
    choice.buttons.push(button);
    button.addEventListener("click", () => {
      if (choice === flightOfferOrderChoice) select(order.reservation_id);
    });
    box.append(button);
  }
}
