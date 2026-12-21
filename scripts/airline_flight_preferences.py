"""Validate supported traveler constraints before a flight discovery tool call."""

from datetime import date
from decimal import Decimal
import re
import unicodedata


# Named airports in the benchmark; city names serving multiple airports require an airport code.
_AIRPORTS = {
    "ATL": "亚特兰大", "BOS": "波士顿", "CLT": "夏洛特", "DEN": "丹佛", "DFW": "达拉斯",
    "DTW": "底特律", "EWR": "纽瓦克", "IAH": "休斯敦|休斯顿", "JFK": "肯尼迪",
    "LAS": "拉斯维加斯", "LAX": "洛杉矶", "LGA": "拉瓜迪亚", "MCO": "奥兰多",
    "MIA": "迈阿密", "MSP": "明尼阿波利斯", "ORD": "芝加哥", "PHL": "费城",
    "PHX": "菲尼克斯|凤凰城", "SEA": "西雅图", "SFO": "旧金山|三藩市",
}
_ALIASES = {name: code for code, names in _AIRPORTS.items() for name in names.split("|")}
_ALIASES.update({"miami":"MIA", "los angeles":"LAX", "san francisco":"SFO", "seattle":"SEA",
                 "minneapolis":"MSP", "orlando":"MCO", "boston":"BOS", "denver":"DEN",
                 "atlanta":"ATL", "chicago":"ORD", "phoenix":"PHX", "detroit":"DTW",
                 "philadelphia":"PHL", "charlotte":"CLT", "houston":"IAH", "las vegas":"LAS",
                 "newark":"EWR", "dallas":"DFW"})
_AIRPORT = re.compile(r"(?<![a-zA-Z0-9])(?:" + "|".join(_AIRPORTS) + r")(?![a-zA-Z0-9])|" + "|".join(_ALIASES), re.I)
_NUMBER = r"(?:\d+(?:\.\d{1,2})?|[零一二两三四五六七八九十百千万]+)"
_AMOUNT = re.compile(rf"({_NUMBER})\s*(?:模拟元|元|块钱?|人民币)")
_ADULT = r"成人|大人|成年人"
_CHILD = r"儿童|小孩(?:子)?|孩子|婴儿"
_PARTY = re.compile(rf"(?P<count>{_NUMBER})\s*(?:(?:名|位|个)?(?P<kind>{_ADULT}|{_CHILD})"
                    r"|(?:名|位)(?:旅客|乘客)?|个人|人)(?!民币|均)")
_PARTY_PROMPT = "请确认全组一共几位旅客，成人和儿童都计入总人数。"
_FAMILY_FARE_PROMPT = "此处只能按相同模拟舱价试算每位旅客。要继续查班表，请确认按同价计算。"
_CLOCK = re.compile(rf"(凌晨|上午|中午|下午|晚上)?\s*({_NUMBER})\s*(?:[:：](\d{{2}})|[点时](?:(半)|({_NUMBER})分?)?)")
_DATE = re.compile(r"(?<!\d)(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})[日号]?(?!\d)")
_BASIS = {"extra": "max_extra_cents", "total": "max_total_cents"}
_BUDGET = re.compile(r"预算|补(?:差|贴|交|付|款|价|钱)|(?:最多|多|再)补|票价|票款|总价|总额|花费|上限|(?:元|块)(?:以内|以下|封顶)")
_DATE_PROMPT = "请告诉我完整的出发日期，例如 2024年5月16日。"
_BUDGET_PROMPT = "这笔预算指整单新票总价，还是在原订单基础上最多补多少钱？"
_FIELDS = {"origin","destination","party_size","target_date","cabin","earliest_departure","latest_departure",
           "max_extra_cents","max_total_cents","sort_by","budget_per_person_cents","budget_amount_cents","budget_basis","budget_unit","budget_pending","departure_pending"}


def number(s):
    if re.fullmatch(r"\d+(?:\.\d{1,2})?", s):
        return Decimal(s)
    digits = {ch: i for i, ch in enumerate("零一二三四五六七八九")}
    digits["两"] = 2
    group = value = total = 0
    for ch in s:
        if ch in digits:
            value = digits[ch]
        elif ch == "万":
            total += (group + value or 1) * 10000
            group = value = 0
        else:
            group += (value or 1) * {"十":10,"百":100,"千":1000}[ch]
            value = 0
    return Decimal(total + group + value)


def _party_preferences(text, criteria):
    """Resolve a party total without treating the last subgroup as the whole party."""
    mentions = list(_PARTY.finditer(text))
    pending = criteria.get("party_pending")

    def clarify(message):
        criteria["party_pending"] = message
        return message

    # A correction can replace the entire earlier count, including its breakdown.
    for index in range(1, len(mentions)):
        between = text[mentions[index - 1].end():mentions[index].start()]
        negated = re.search(r"不是\s*$", text[:mentions[index - 1].start()])
        if (re.search(r"(?:更正(?:为|成)?|改(?:为|成)|而是|实际是|其实是)\s*$", between)
                or negated and re.fullmatch(r"[，,\s]*(?:是|而是)\s*", between)):
            return _party_preferences(text[mentions[index].start():], criteria)

    if mentions:
        counts = [number(m["count"]) for m in mentions]
        invalid = any(count != int(count) or count < 0 for count in counts)
        gaps = [text[a.end():b.start()] for a, b in zip(mentions, mentions[1:])]
        approximate = any(re.search(r"或者|还是|或|至|到|[-~～—]", gap) for gap in gaps)
        approximate |= bool(re.search(r"(?:两三|[三四五六七八九][四五六七八九十])(?:个|名|位)?(?:人|成人|大人|儿童)", text))
        approximate |= bool(re.search(rf"{_NUMBER}\s*[-~～—至到或]\s*{_NUMBER}\s*(?:人|名|位|个)", text))
        approximate |= bool(re.search(r"(?:并非|不是|不要|负|-)\s*$", text[:mentions[0].start()]))
        # A named but uncounted subgroup (e.g. “两位大人带孩子”) leaves the
        # total unknown unless the traveler also supplies an explicit total.
        unmatched_text = _PARTY.sub("", text)
        uncounted = re.search(r"(?:加上|还有|另有|带(?:着|上)?|和|以及)(?:小?孩子|儿童|大人|成人)", unmatched_text)
        if invalid or approximate or uncounted:
            criteria.pop("party_size", None)
            return clarify(_PARTY_PROMPT)

        generic = [int(n) for n, m in zip(counts, mentions) if m["kind"] is None]
        groups = [int(n) for n, m in zip(counts, mentions) if m["kind"] is not None]
        if len(mentions) == 1:
            total = int(counts[0])
        elif groups and not generic and all(re.fullmatch(r"[\s,、和及加+与带上另有还共计]*", gap) for gap in gaps):
            total = sum(groups)
        elif groups and len(generic) == 1 and generic[0] == sum(groups):
            total = generic[0]
        elif (len(generic) == 1 and sum(groups) <= generic[0]
              and re.search(r"其中|包括|包含", text)):
            total = generic[0]
        else:
            criteria.pop("party_size", None)
            return clarify(_PARTY_PROMPT)
        criteria["party_size"] = total
        if pending == _PARTY_PROMPT:
            pending = None
    # A child fare/discount has no source in the benchmark; only seat counts and
    # per-cabin adult-equivalent amounts are available for this simulation.
    if re.search(r"(?:儿童|孩子|小孩|婴儿)(?:票|免票|半价|打折|优惠|折扣|价格)", text):
        return clarify(_FAMILY_FARE_PROMPT)
    if pending == _FAMILY_FARE_PROMPT and re.search(r"(?:按|接受|可以|确认)(?:相同|统一|同一|同)价", text):
        pending = None
    if pending:
        return pending
    criteria.pop("party_pending", None)
    return None


_VIA_CODE = r"(?:" + _AIRPORT.pattern + r")"
_VIA_BEFORE = re.compile(rf"(?:经由|途经|经停|中转地(?:点|机场)?(?:是|为)?|经|via)\s*({_VIA_CODE})", re.I)
_VIA_AFTER = re.compile(rf"(?:在\s*)?({_VIA_CODE})\s*(?:机场)?(?:中转|换乘|转乘|转机)", re.I)
_ONE_STOP = re.compile(r"转机|中转|转乘|换乘|转一次|一次换机|一站转|one[- ]stop|connect(?:ing|ion)", re.I)
_DIRECT = re.compile(r"直达|直飞|不停站|non[- ]?stop|direct", re.I)
_NO_STOP = re.compile(r"(?:不(?:要|用|想要?|能|需(?:要)?|接受|考虑|允许|打算)?|拒绝|避免|无需|免)\s*(?:中转|转乘|换乘|转机)(?!.{0,2}(?:太久|超过|少于|短于|长于))")
_CONNECTION_FIELDS = {"connection_mode", "via_airport", "min_layover_minutes", "max_layover_minutes", "same_day_arrival"}


def _transfer_airports(text):
    via = []
    for pattern in (_VIA_BEFORE, _VIA_AFTER):
        def remember(match):
            if pattern is _VIA_AFTER and not match[0].startswith("在"):
                # “从 MIA 到 ORD 转机一次” still names ORD as the destination.
                endpoint = re.search(r"(?:从|到|去|飞往|目的地是)\s*$", text[:match.start()])
                onward = re.match(r"\s*(?:去|到|飞往)", text[match.end():])
                if endpoint and not onward:
                    return match[0]
            place = match[1]
            via.append(_ALIASES.get(place.lower(), place.upper()))
            return " "
        text = pattern.sub(remember, text)
    return text, set(via)


def _layover_bounds(text, criteria):
    for clause in re.split(r"[,，;；。]", text):
        if not re.search(r"中转|转机|衔接|换乘|等候|停留|(?:最多|至少|最长|最短)等", clause):
            continue
        times = list(re.finditer(rf"({_NUMBER}|半)\s*(分钟|个?小时)", clause))
        for i, match in enumerate(times):
            quantity = Decimal("0.5") if match[1] == "半" else number(match[1])
            amount = quantity * (1 if match[2] == "分钟" else 60)
            left = clause[times[i-1].end() if i else 0:match.start()]
            right = clause[match.end():]
            if re.search(r"最[多长]|至多|不超过|不能超过|别超过|不长于|上限", left) or re.match(r"以内|以下", right):
                key = "max_layover_minutes"
            elif re.search(r"至少|最[少短]|不低于|不少于|下限|不短于|留足|预留", left) or re.match(r"以上", right):
                key = "min_layover_minutes"
            else:
                return "请说明中转等候时间的上限或下限，例如「转机至少90分钟」或「中转最多3小时」。"
            if amount != int(amount) or not 60 <= amount <= 720:
                return "一次中转支持 60 至 720 分钟内的整分钟等候范围，请调整后再查。"
            criteria[key] = int(amount)
            criteria.pop("connection_pending", None)
    if criteria.get("min_layover_minutes", 60) > criteria.get("max_layover_minutes", 240):
        return "中转时间上下限冲突。请说明最短和最长等候时间，默认窗口是60至240分钟。"
    return None


def _connections(text, criteria, schedule):
    if _NO_STOP.search(text) or (_DIRECT.search(text) and not _ONE_STOP.search(text)):
        if _DIRECT.search(text) and re.search(r"不(?:要|想|坐|选)直[达飞]", text):
            # No direct service requested. Continue to the one-stop path below.
            criteria["connection_mode"] = "one_stop"
        else:
            for key in _CONNECTION_FIELDS:
                criteria.pop(key, None)
            criteria.pop("connection_pending", None)
            return None
    if re.search(r"(?:两|二|2|三|3|多)(?:次|段)?(?:中转|转机)|(?:转机|中转)(?:两|二|2|三|3|多)次", text):
        criteria["connection_pending"] = "目前可查一次同机场中转。可以改查一次中转，或只查直达。"
        return criteria["connection_pending"]
    _, via = _transfer_airports(text)
    if _ONE_STOP.search(text) or via or criteria.get("connection_mode") == "one_stop":
        criteria["connection_mode"] = "one_stop"
        if _ONE_STOP.search(text) or via:
            criteria.pop("connection_pending", None)
        if not schedule:
            return "原客票只支持单航段改签。可以另查一次中转的班表和分段票价。"
        if _DIRECT.search(text) and not re.search(r"(?:不要|没有|不坐|不想|不选)直[达飞]", text):
            criteria["connection_pending"] = "这次要只查直达，还是查一次中转的组合？"
            return criteria["connection_pending"]
        if via and re.search(r"(?:不要|不想|不考虑|别|不|避开|排除)\s*(?:经由|经|在|去)?\s*" + _VIA_CODE, text, re.I):
            criteria.pop("via_airport", None)
            criteria["connection_pending"] = "请指定一个可接受的换乘机场，例如「在 LAX 转机」。"
            return criteria["connection_pending"]
        if len(via) > 1:
            criteria.pop("via_airport", None)
            criteria["connection_pending"] = "一次中转只能指定一个换乘机场，请说明在哪个机场转机。"
            return criteria["connection_pending"]
        if via:
            criteria["via_airport"] = next(iter(via))
        elif re.search(r"(?:经由|途经|经停|中转地(?:点|机场)?(?:是|为)|在[^，。；,;]{1,10}(?:机场)?转机)", text):
            criteria["connection_pending"] = "请提供中转机场的三字代码，例如「在 LAX 转机」。"
            return criteria["connection_pending"]
        if re.search(r"(?:不限|不限制)(?:中转|转机)(?:地|机场)|任意中转机场|哪里转都行", text):
            criteria.pop("via_airport", None)
        if re.search(r"不过夜|不要过夜|不跨天|当[日天]到达", text):
            criteria["same_day_arrival"] = True
        elif re.search(r"允许过夜|可以过夜|可以跨天|隔天到也行", text):
            criteria.pop("same_day_arrival", None)
        if re.search(r"(?:直挂|联程保障|保证赶上|必须同一张票|不能重新托运|换机场|跨机场|签证)", text):
            criteria["connection_pending"] = "当前班表能核对同机场的两段时刻、余座和模拟票价。行李直挂、签证和联程保障需向承运人核实。若只查班表，请说明「只查一次中转」。"
            return criteria["connection_pending"]
        prompt = _layover_bounds(text, criteria)
        if prompt:
            criteria["connection_pending"] = prompt
    return criteria.get("connection_pending")


def extract_route(text):
    """Resolve labeled endpoints before using the order in a conventional route."""
    text = unicodedata.normalize("NFKC", text)
    text, _ = _transfer_airports(text)
    found = list(_AIRPORT.finditer(text))
    clarify = "请说明一段行程的出发地和目的地，例如「从 MIA 到 LAX」。"
    if len(found) > 2:
        return {}, clarify

    # An explicitly named place outside the snapshot must not be replaced with
    # the current order's endpoint just because the other place was recognized.
    for label in re.finditer(r"(?:起点|出发地|终点|目的地)\s*(?:是|为|:)\s*", text):
        if not _AIRPORT.match(text, label.end()):
            return {}, clarify
    for direction in re.finditer(r"(?:想去|飞往)\s*(?=[^，。！？,?\s])", text):
        tail = text[direction.end():]
        if not _AIRPORT.match(tail) and not re.match(r"看看|查询|比较|找|查", tail):
            return {}, clarify
    unknown_route = re.search(r"从(?!低到高|早到晚|高到低)[^，。？！,? ]{1,18}(?:飞往|到|去)[^，。？！,? ]{1,18}", text)
    if not found:
        if unknown_route or re.search(r"飞往|目的地是|出发地是|纽约|北京|上海|东京", text):
            return {}, clarify
        return {}, None

    roles = []
    for index, airport in enumerate(found):
        start = found[index - 1].end() if index else 0
        end = found[index + 1].start() if index + 1 < len(found) else len(text)
        left, right = text[start:airport.start()], text[airport.end():end]
        prefix = r"(?:是|为|:)?\s*$"
        origin = re.search(r"(?:从|出发地|起点|\bfrom)\s*" + prefix, left, re.I)
        destination = re.search(r"(?:飞往|飞到|抵达|到达|目的地|终点|去|到|\bto)\s*" + prefix, left, re.I)
        origin = origin or re.match(r"\s*(?:出发|起飞|(?:为|是)出发地)", right)
        destination = destination or re.match(r"\s*(?:落地|(?:为|是)(?:目的地|终点))", right)
        if origin and destination:
            return {}, clarify
        roles.append("origin" if origin else "destination" if destination else None)

    codes = [_ALIASES.get(m.group().lower(), m.group().upper()) for m in found]
    if len(found) == 1:
        if not roles[0] or unknown_route:
            return {}, clarify
        return {roles[0]: codes[0]}, None

    connector = text[found[0].end():found[1].start()].strip()
    if codes[0] == codes[1] or re.search(r"或者|还是|或|\bor\b", connector, re.I):
        return {}, clarify
    if not any(roles):
        # Common compact itinerary forms include “MIA-LAX” and “MIA飞LAX”.
        if not re.fullmatch(r"(?:[-–—→]+|飞|直飞|飞往|至|到|去|to)", connector, re.I):
            return {}, clarify
        roles = ["origin", "destination"]
    elif not all(roles):
        unassigned = roles.index(None)
        roles[unassigned] = "destination" if "origin" in roles else "origin"
    if roles[0] == roles[1]:
        return {}, clarify
    return dict(zip(roles, codes)), None


_PERIODS = {
    "凌晨": ("00:00", "05:59"), "清晨": ("05:00", "07:59"), "早上": ("06:00", "11:59"),
    "上午": ("06:00", "11:59"), "中午": ("11:00", "13:59"), "下午": ("12:00", "17:59"),
    "傍晚": ("17:00", "19:59"), "晚上": ("18:00", "23:59"),
}
_PERIOD = "|".join(_PERIODS)
_CN_NUM = "零一二两三四五六七八九十百千万"
_RANGE_JOIN = r"(?:到|至|[-~～—–])"
_FULL_CLOCK = re.compile(rf"({_PERIOD})?\s*({_NUMBER})\s*(?:[:：](\d+)|[点时](?:(半)|({_NUMBER})分?)?)")
_SHORT_RANGE = re.compile(rf"((?:{_PERIOD})?\s*[{_CN_NUM}\d]{{1,3}})\s*({_RANGE_JOIN})\s*((?:{_PERIOD})?\s*[{_CN_NUM}\d]{{1,3}}[点时])")
_TIME_PROMPT = "请说明可接受的起飞时刻，例如「不晚于15:00」或「13:00至15:00」。"
_PENDING_BUDGET = "请说明整单新票总价或最多补差的上限，金额用模拟元表示。"
_AMOUNT_ERROR = "请输入非负的模拟元金额，最多保留两位小数。"
_BUDGET_KEYS = (*_BASIS.values(), "budget_per_person_cents", "budget_amount_cents", "budget_basis", "budget_unit", "budget_pending")


def _minute_value(match, inherited_period):
    period, hour, minute, half, zh_minute = match.groups()
    hour = number(hour)
    minute = number(minute or zh_minute) if minute or zh_minute else 30 if half else 0
    period = period or (inherited_period if hour <= 12 else None)
    if hour != int(hour) or minute != int(minute) or minute > 59 or hour > 23 or (period and hour > 12):
        return None
    if period in ("下午", "晚上", "傍晚", "中午") and hour < (11 if period == "中午" else 12):
        hour += 12
    elif period == "凌晨" and hour == 12:
        hour = 0
    return int(hour) * 60 + int(minute)


def _time_bound(left, right):
    # Qualify this clock, not an earlier budget or clock in the same sentence.
    tail = r"(?:在|是|为|起飞|出发)?\s*$"
    if re.search(r"(?:最晚|最迟|不(?:要|能|可|得)?晚于|不晚过|不迟于|不超过)" + tail, left) or re.match(r"(?:或更早|及以前|及之前)", right):
        return "latest_departure", 0
    if re.search(r"(?:最早|不(?:要|能|可|得)?早于|不早过)" + tail, left) or re.match(r"(?:或更晚|及以后|及之后)", right):
        return "earliest_departure", 0
    if re.search(r"早于" + tail, left) or re.match(r"(?:起飞)?(?:之前|以前|前)", right):
        return "latest_departure", -1
    if re.search(r"晚于" + tail, left) or re.match(r"(?:起飞)?(?:之后|以后|后)", right):
        return "earliest_departure", 1
    return None, 0


def _departure_time(text, criteria):
    def clarify(message):
        criteria["departure_pending"] = message
        return message

    if re.search(r"(?:不限|取消|不限制|放宽).{0,5}(?:出发|起飞)?时间|时间不限", text):
        for key in ("earliest_departure", "latest_departure", "departure_pending"):
            criteria.pop(key, None)
    # One departure interval cannot represent both sides of an excluded period.
    # Ask for an allowed interval instead of accidentally including the excluded one.
    negative_period = re.compile(
        rf"(?:不要|不想|不坐|不考虑|避开|排除|别选|不选|跳过|不方便)(?:要|选|坐|看)?\s*({_PERIOD})"
        rf"|({_PERIOD})(?:出发|起飞)?(?:的(?:航班|班次|班)?)?(?:不要|不行|不方便|排除|不考虑)")
    exclusions = list(negative_period.finditer(text))
    if exclusions:
        excluded = {match[1] or match[2] for match in exclusions}
        remaining = negative_period.sub("", text)
        positives = re.findall(rf"(?:只看|只要|只选|只坐|改成|改为|就选)\s*({_PERIOD})", remaining)
        distinct = set(positives)
        if len(distinct) == 1 and not _FULL_CLOCK.search(text):
            allowed = _PERIODS[positives[0]]
            overlaps = any(allowed[0] <= _PERIODS[item][1] and _PERIODS[item][0] <= allowed[1]
                           for item in excluded)
            if not overlaps:
                criteria["earliest_departure"], criteria["latest_departure"] = allowed
                criteria.pop("departure_pending", None)
                return None
        criteria.pop("earliest_departure", None)
        criteria.pop("latest_departure", None)
        return clarify("已了解你要避开的时段。请再说明可接受的起飞范围，例如「只看上午」或「18:00到22:00」。")
    text = _SHORT_RANGE.sub(lambda m: m[1] + "点" + m[2] + m[3], text)
    matches = list(_FULL_CLOCK.finditer(text))
    lower, upper = criteria.get("earliest_departure"), criteria.get("latest_departure")
    if not matches:
        periods = re.findall(_PERIOD, text)
        if len(periods) == 1:
            lower, upper = _PERIODS[periods[0]]
        elif periods:
            return clarify(_TIME_PROMPT)
        else:
            return criteria.get("departure_pending")
    else:
        between = text[matches[0].end():matches[-1].start()].strip()
        is_range = len(matches) == 2 and re.fullmatch(_RANGE_JOIN, between) is not None
        for i, match in enumerate(matches):
            inherited = matches[0][1] if is_range and i else None
            minutes = _minute_value(match, inherited)
            if minutes is None:
                return clarify(_TIME_PROMPT)
            if is_range:
                key, offset = ("earliest_departure" if i == 0 else "latest_departure"), 0
            else:
                left = re.split(r"[,。，；;、]", text[matches[i-1].end() if i else 0:match.start()])[-1]
                key, offset = _time_bound(left, text[match.end():].lstrip())
            if not key or not 0 <= minutes + offset < 1440:
                return clarify(_TIME_PROMPT)
            minutes += offset
            value = f"{minutes // 60:02d}:{minutes % 60:02d}"
            if key == "earliest_departure":
                lower = value
            else:
                upper = value
    if lower and upper and lower > upper:
        return clarify("最早起飞时间晚于最晚时间，请重新给出时间范围。")
    if lower:
        criteria["earliest_departure"] = lower
    if upper:
        criteria["latest_departure"] = upper
    criteria.pop("departure_pending", None)
    return None


def _budget(text, criteria, *, party_size=None, schedule=False):
    def clarify(message):
        criteria["budget_pending"] = message
        return message

    if re.search(r"预算(?:不限|没有限制|不设上限)|(?:取消|不设|去掉|不限制)(?:补差|票价)?(?:预算|上限)|不限预算", text):
        for key in _BUDGET_KEYS:
            criteria.pop(key, None)
        return None
    zero = re.search(r"不(?:想|用|愿)?(?:再)?补(?:钱|差(?:价)?)|不加钱|不额外付", text)
    extra = zero or re.search(r"补差|差价|补(?:钱|交|款|贴|付|价)|(?:多|再|愿意|只能)补|补\s*(?:[\d一二三四五六七八九十百千万]|不超过)", text)
    total = re.search(r"票价|票款|总价|总票款|总金额", text)
    old_basis = criteria.get("budget_basis")
    for kind, key in _BASIS.items():
        if key in criteria:
            old_basis = kind
    if extra and total:
        return clarify("请明确本轮调整哪项上限，是整单新票总价还是最多补差？")
    basis = "extra" if extra else "total" if total else (old_basis or ("total" if schedule else None))
    pending = criteria.get("budget_pending")
    money = list(_AMOUNT.finditer(text))
    has_budget = bool(money or zero or _BUDGET.search(text))
    prior_per_person = criteria.get("budget_per_person_cents")
    if not pending and not has_budget:
        if prior_per_person is not None:
            if type(party_size) is not int or not 1 <= party_size <= 5:
                criteria["budget_amount_cents"] = prior_per_person
                criteria["budget_unit"] = "per_person"
                return clarify("请说明旅客人数，或给出整单合计的上限。")
            total = prior_per_person * party_size
            if total > 2_147_483_647:
                return clarify(_AMOUNT_ERROR)
            criteria[_BASIS[old_basis]] = total
        return None
    if not pending and not money and not zero and re.search(r"最便宜|按票价|按价格|省钱|票价最低", text):
        return None
    if basis:
        criteria["budget_basis"] = basis
    if re.search(r"美元|美金|欧元|港币|人民币|[¥￥$€]", text):
        criteria.pop("budget_amount_cents", None)
        return clarify("请用模拟元说明整单新票价或最多补差的上限。")
    numeric_error = re.search(
        rf"(?<![0-9])[-−负]\s*(?:[\d{_CN_NUM}]+(?:\.\d+)?)\s*(?:元|块|模拟元|$)|"
        rf"\d+\.\d{{3,}}(?:元|块|模拟元|$)|(?<![0-9])\.\d+\s*(?:元|块)|"
        rf"[\d.]+\.\d*\.\d+|\d,\d{{3}}\s*(?:元|块|模拟元)|\d[eE][+-]?\d+\s*(?:元|块)|"
        rf"[{_CN_NUM}]点[{_CN_NUM}]+元", text)
    if numeric_error:
        criteria.pop("budget_amount_cents", None)
        return clarify(_AMOUNT_ERROR)
    comparison = text
    if len(money) > 1:
        correction = re.search(r"改[为成]|调[整低高]?到|更正(?:为|成)?|而是", text[money[0].end():money[-1].start()])
        if len(money) == 2 and correction:
            comparison = text[money[0].end() + correction.end():]
            money = money[-1:]
        else:
            criteria.pop("budget_amount_cents", None)
            return clarify("请给出一个确定的整单预算上限。")
    if re.search(rf"{_NUMBER}\s*{_RANGE_JOIN}\s*{_NUMBER}\s*(?:元|块|模拟元)", comparison):
        criteria.pop("budget_amount_cents", None)
        return clarify("目前按金额上限筛选，请提供最多补多少或整单票价最高多少。")
    previous_amount = criteria.get("budget_amount_cents")
    amount_text = money[0][1] if money else None
    if not amount_text:
        value = re.search(rf"(?:预算|补差|票价|总价|最多补|改为|改成|调到)\s*(?:最多|上限|不超过|是|为|改成|改为|调到|只有|不高于|严格低于|低于|少于|不到|小于)?\s*({_NUMBER})(?![\d.年月日号点时人])(?=$|[，,。！？!?\s])", text)
        if not value and pending:
            value = re.fullmatch(rf"\s*({_NUMBER})\s*[。！!]?\s*", text)
        amount_text = value[1] if value else None
    if not amount_text and not zero and previous_amount is None:
        return clarify(pending or (_PENDING_BUDGET if not basis else "请给出整笔订单的金额上限，单位为模拟元。"))
    explicit_person = bool(re.search(r"每人|人均|单人", text))
    # “一共三人，每人100元” gives a party count and a per-person cap.
    budget_context = _PARTY.sub("人数", text)
    explicit_party = bool(re.search(r"整单|整笔|(?:一共|总共|合计)(?!\s*人数)", budget_context))
    if explicit_person and explicit_party:
        return clarify("请给出一个上限，并说明金额是每人还是整单合计。")
    per_person = explicit_person or ((criteria.get("budget_unit") == "per_person" or prior_per_person is not None)
                                     and not explicit_party)
    if per_person:
        criteria["budget_unit"] = "per_person"
    else:
        criteria.pop("budget_unit", None)
    if amount_text:
        amount = int(number(amount_text) * 100)
        amount_offset = comparison.rfind(amount_text)
        before_amount = comparison[:amount_offset].rstrip()
        after_amount = comparison[amount_offset + len(amount_text):]
        if re.search(r"不少于$|不低于$|至少$|不小于$|大于(?:等于)?$", before_amount) or re.match(r"\s*(?:模拟元|元|块钱?)?(?:以上|起步)", after_amount):
            criteria.pop("budget_amount_cents", None)
            return clarify("目前按金额上限筛选，请提供最多补多少或整单票价最高多少。")
        if re.search(r"(?:少于|低于|不到|小于)$", before_amount):
            amount -= 1
    else:
        amount = 0 if zero else previous_amount
    if not 0 <= amount <= 2_147_483_647:
        criteria.pop("budget_amount_cents", None)
        return clarify(_AMOUNT_ERROR)
    if per_person and (type(party_size) is not int or not 1 <= party_size <= 5):
        criteria["budget_amount_cents"] = amount
        return clarify("需要核对原订单人数才能按每人预算筛选。也可直接说明整单合计上限。")
    if not basis:
        criteria["budget_amount_cents"] = amount
        return clarify(_BUDGET_PROMPT)
    for key in _BUDGET_KEYS:
        criteria.pop(key, None)
    whole_order = amount * party_size if per_person else amount
    if whole_order > 2_147_483_647:
        return clarify(_AMOUNT_ERROR)
    criteria[_BASIS[basis]] = whole_order
    if per_person:
        criteria["budget_per_person_cents"] = amount
    return None


def parse_preferences(text, previous, *, date_window=None, party_size=None, schedule=False):
    from airline_flight_negotiation import negotiation_clauses, remember_negotiation

    previous = previous or {}
    terms, change = negotiation_clauses(text, previous, _PERIODS)
    criteria, missing, prompt = _parse_exact_preferences(
        terms, previous, date_window=date_window, party_size=party_size, schedule=schedule)
    bound_prompt = remember_negotiation(previous, criteria, change)
    if bound_prompt:
        return criteria, ["negotiation_bound"], bound_prompt
    return criteria, missing, prompt


def _parse_exact_preferences(text, previous, *, date_window=None, party_size=None, schedule=False):
    criteria = {k:v for k,v in (previous or {}).items() if (k in _FIELDS or k in _CONNECTION_FIELDS or k in ("connection_pending", "cabin_pending", "party_pending", "pending_airport")) and v is not None}
    text = unicodedata.normalize("NFKC", text)
    connection_prompt = _connections(text, criteria, schedule)
    route, route_prompt = extract_route(text)
    if schedule and route_prompt:
        airport = _AIRPORT.fullmatch(text.strip(" .。！？!?"))
        remaining = [key for key in ("origin", "destination") if key not in criteria]
        if airport and remaining and (len(remaining) == 1 or criteria.get("pending_airport") == remaining[0]):
            # In a continued schedule search the prompt asks for origin first, then destination.
            route = {remaining[0]: _ALIASES.get(airport[0].lower(), airport[0].upper())}
            route_prompt = None
    criteria.update(route)
    if criteria.get("pending_airport") in route:
        criteria.pop("pending_airport")
    party_prompt = _party_preferences(text, criteria)
    dates = _DATE.findall(text)
    if len(set(dates)) > 1:
        criteria.pop("target_date", None)
        return criteria, ["target_date"], "请先选一天作为目标出发日期。"
    if dates:
        try:
            criteria["target_date"] = date(*map(int,dates[0])).isoformat()
        except ValueError:
            criteria.pop("target_date", None)
    elif re.search(r"\d+[月号日]|明天|后天|星期|周[一二三四五六日天]",text):
        criteria.pop("target_date", None)
        month_day = re.findall(r"(?<![0-9])(\d{1,2})月(\d{1,2})[日号]", text)
        if len(month_day) == 1 and date_window:
            start, end = (date.fromisoformat(date_window[key]) for key in ("min", "max"))
            matches = []
            for year in range(start.year, end.year + 1):
                try:
                    candidate = date(year, *map(int, month_day[0]))
                except ValueError:
                    continue
                if start <= candidate <= end:
                    matches.append(candidate)
            if len(matches) == 1:
                criteria["target_date"] = matches[0].isoformat()
    cabin_aliases = {"基础经济舱":"basic_economy", "基本经济舱":"basic_economy",
                    "经济舱":"economy", "商务舱":"business"}
    cabin_mentions = list(re.finditer("|".join(cabin_aliases), text))
    if cabin_mentions:
        allowed = [m for m in cabin_mentions if not re.search(r"(?:不要|不坐|不是|不选)\s*$", text[:m.start()])]
        if len({m[0] for m in allowed}) == 1:
            criteria["cabin"] = cabin_aliases[allowed[-1][0]]
        elif allowed and re.search(r"(?:换成|改成|改为|换|改到)\s*$", text[:allowed[-1].start()]):
            criteria["cabin"] = cabin_aliases[allowed[-1][0]]
        else:
            criteria.pop("cabin", None)
            criteria["cabin_pending"] = True
        if "cabin" in criteria:
            criteria.pop("cabin_pending", None)
    if re.search(r"最早(?:出发|起飞|的|一班)|尽早|越早越好|按起飞(?:早晚|时[刻间])|按时间排序",text):
        criteria["sort_by"] = "earliest"
    elif re.search(r"便宜|省钱|最低价|按价格|按票价",text):
        criteria["sort_by"] = "cheapest"
    arrival_text = re.sub(r"当[日天]到达", "", text)
    arrival = re.search(r"(?:到达|落地|抵达)", arrival_text) and (_CLOCK.search(text) or re.search(r"上午|下午|晚上", text))
    if arrival:
        time_prompt = "目前按起飞时刻筛选，请说明可接受的起飞范围。"
        criteria["departure_pending"] = time_prompt
    else:
        time_prompt = _departure_time(text, criteria)
    budget_prompt = _budget(text, criteria, party_size=criteria.get("party_size") if schedule else party_size, schedule=schedule)
    if connection_prompt:
        return criteria, ["connection_mode"], connection_prompt
    if route_prompt:
        return criteria, ["route"], route_prompt
    if party_prompt:
        return criteria, ["party_size"], party_prompt
    if time_prompt:
        return criteria, ["departure_time"], time_prompt
    if budget_prompt:
        return criteria, ["budget"], budget_prompt
    if criteria.get("cabin_pending"):
        return criteria, ["cabin"], "这笔订单希望查询经济舱还是商务舱？"
    if schedule:
        if "max_extra_cents" in criteria:
            return criteria, ["budget"], "普通航班查询按新票价筛选。请给出全体旅客的票价上限，或说明预算不限。"
        for key, label in (("origin", "出发地"), ("destination", "目的地")):
            if not criteria.get(key):
                criteria["pending_airport"] = key
                return criteria, [key], f"请告诉我{label}，可以说城市名或三字机场代码。"
        if type(criteria.get("party_size")) is not int or not 1 <= criteria["party_size"] <= 5:
            return criteria, ["party_size"], "请告诉我有几位旅客一起乘机。本次可查询 1 至 5 人的整组票价。"
        criteria.setdefault("cabin", "economy")
    if not criteria.get("target_date"):
        return criteria, ["target_date"], _DATE_PROMPT
    return criteria, [], ""
