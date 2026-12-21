"""Traveler permission for read-only price/time tradeoffs after an empty search."""

from dataclasses import dataclass, field
import re
import unicodedata


_DIMENSIONS = ("budget", "time")
_PRICE = r"(?:预算|费用|价钱|价格|票价|票款|补差|差价|钱)"
_TIME = r"(?:(?:起飞|出发)(?:时间|时刻)?|时间|时限|时刻)"
_FLEXIBLE = r"(?:也?可以|可|能够|愿意|接受|允许|能)(?:稍微|稍|适当|再|先|试着)?(?:商量|调整|放宽|浮动|让步|松动|加一点|多付一点|多补一点|多花一点|提高一点|晚一点|晚一些|推迟一点)"
_PRICE_OK = re.compile(rf"{_PRICE}(?:方面)?(?:上限)?{_FLEXIBLE}|(?:可以|愿意|允许)(?:再)?(?:多(?:花|付|补)(?:一点|一些)|加点钱)|"
                       rf"(?:试算|试试|看看|查查|算算)(?:只)?(?:放宽|提高|增加|松动){_PRICE}|"
                       rf"(?:只许|允许|同意)(?:试着)?(?:放宽|提高){_PRICE}|"
                       r"(?:最低|至少)(?:得|要|需)?(?:多花|多付|多补|加多少)|(?:看看|查查|算算|想知道)(?:(?:维持|保持).{0,6}?)?(?:要|得|需要)?(?:多花|多付|多补)多少")
_TIME_OK = re.compile(rf"{_TIME}(?:方面)?(?:上限)?{_FLEXIBLE}|(?:可以|愿意|允许)(?:稍微|稍)?(?:晚些|晚一点|晚点|推迟)(?:出发|起飞)?|"
                      rf"(?:试算|试试|看看|查查|算算)(?:只)?(?:放宽|推迟|延后){_TIME}|"
                      r"(?:晚点|晚些|晚一点|晚一些)(?:出发|起飞)?(?:也行|也可以|可以接受)|"
                      r"(?:需要|最少|至少|要)(?:晚|推迟|延后)(?:到几点|多久|多少)|(?:只许|允许|同意)(?:试着)?放宽(?:出发|起飞)?时间")
_LOCK = r"(?:绝对|绝|严格|一定|肯定|坚决)?(?:不能再|不能|不可以|不允许|不同意|不接受|不可|不要|别|不许|不准|不得)(?:再)?(?:超(?:出|过)?|动|放宽|放松|调整|增加|提高|推迟|延后|变|松动|多补|多付|多花)"
_FIXED = r"(?:不变|不动|固定|是?硬(?:性)?(?:条件|要求|上限|限制)|必须保(?:持|留|住))"
_PRICE_HARD = re.compile(rf"{_PRICE}(?:的?上限)?(?:{_LOCK}|{_FIXED})|{_LOCK}{_PRICE}|"
                         rf"(?:保持|保住|坚守|守住|不能突破|不能超出|不能超过)(?:原(?:来|本)?的?)?{_PRICE}|一分(?:钱)?(?:也|都)?(?:不能|不愿|不想)(?:多|加)|不能加钱")
_TIME_HARD = re.compile(rf"{_TIME}(?:的?上限)?(?:{_LOCK}|{_FIXED})|{_LOCK}{_TIME}|"
                        rf"(?:保持|保住|坚守|守住)(?:原(?:来|本)?的?)?{_TIME}|(?:绝对不能|不能再|坚决不要|不许)(?:晚点|晚走|晚出发|推迟)|"
                        r"(?:必须|只能)(?:在)?(?:早上|上午)|(?:早上|上午)(?:必须|一定要)(?:出发|走|起飞)|"
                        r"(?:早上|上午)(?:的)?(?:绝对|绝|坚决)(?:不变|不能改|不能动)")
_PERIOD = r"凌晨|清晨|早上|上午|中午|下午|傍晚|晚上"
_EXCLUDED = re.compile(rf"({_PERIOD})(?:出发|起飞)?(?:的(?:航班|班次|班)?)?(?:绝对|绝|肯定|坚决|一定)(?:不行|不要|不考虑|不能接受)|"
                       rf"(?:(?:绝对|绝|坚决|一定)(?:不要|不考虑|不能接受)|不接受|不允许)({_PERIOD})|"
                       rf"({_PERIOD})(?:的(?:航班|班次|班)?)?(?:别查|别看|别选)")
_BOTH = re.compile(r"(?:时间和预算|预算和时间|预算和时限|时限和预算|两(?:个|项)?条件|两者|两条)"
                   r".{0,18}(?:不能同时满足|冲突|都满足不了|无法兼顾|顾不过来|无法同时满足|不能兼顾)"
                   r".{0,22}(?:(?:告诉我|列|看看|比较|试算|分析|对比).{0,10}(?:差在哪|差多少|取舍|差别|差异|选择|方案|选项|各差什么)"
                   r"|都(?:可(?:以)?)?(?:比较|试算|分别查))|"
                   r"(?:分别|各自|两种都)(?:看(?:看)?|试(?:算|试)?|查(?:查)?|算(?:算)?).{0,14}(?:预算.{0,8}(?:时间|晚)|(?:时间|晚).{0,8}预算)|"
                   r"(?:预算和时间|时间和预算|两个条件)(?:都)?(?:可以|允许)(?:分别|各自|试着)(?:放宽|调整|试算)|"
                   r"(?:分别|都)(?:看(?:看)?|试算|查(?:查)?|算(?:算)?).{0,8}(?:多花|多补|多付).{0,10}(?:晚点|晚些)|"
                   r"(?:分别|都)(?:看(?:看)?|试算|查(?:查)?|算(?:算)?).{0,8}(?:晚点|晚些).{0,10}(?:多花|多补|多付|多花)")
_STOP = re.compile(r"(?:两(?:个|项)?条件|两者|两条|都)(?:都)?(?:绝对)?(?:不(?:能|要|许)动|不能放宽|不变|不能变|不能改)|"
                   r"(?:先)?(?:别|不要|不必|不用|停止|取消)(?:再)?(?:作|做)?(?:取舍|超限试算|试算备选|试算两种|比较取舍|额外试算)|"
                   r"(?:只|严格|就|先不要再试算.{0,3})(?:按|查)(?:原来|原有|原本|原)(?:的)?条件|(?:按原条件查|按原条件再查)"
                   r"|(?:别|不用|不要|不再|不想|取消)(?:再|继续)?(?:查|看|算|作|做)?(?:试算|比较|替代方案|备选方案|放宽条件)")
_NEGATED = re.compile(r"(?:不是|不表示|不代表|并非|没说|别以为|不要|不想|不能|不许|(?<!分)别|不准|不愿意|不|没)(?:再|去|说|要|真)?\s*$")
_FIRST = re.compile(r"(?:找到|查到|看到)(?:一(?:个|项|种|条)|一个可行(?:的)?)(?:可行(?:的)?)?(?:就|即)(?:停|够|行|好)|"
                    r"只要一(?:个|项|种|条)(?:能办|可行|能走|能选)(?:的)?(?:就行|即可|就够|就好)|"
                    r"(?:只|先)给(?:我)?一(?:个|项|种|条)(?:可行)?(?:的)?(?:选择|方案)?(?:就行|即可|就够|就好)")
_PREFER = {
    "budget": re.compile(rf"(?:先|优先)(?:试算|试试|试|查查|看看|看|查|算).{{0,3}}(?:加钱|放宽预算|提高预算|多花|多补|多付|预算)|(?:先|优先)(?:守住|保住|保证|保持){_TIME}"),
    "time": re.compile(rf"(?:先|优先)(?:试算|试试|试|查查|看看|看|查|算).{{0,3}}(?:晚点|推迟|晚走|放宽时间|延后|时间)|(?:先|优先)(?:守住|保住|保证|保持){_PRICE}"),
}

@dataclass
class PermissionChange:
    allowed: set = field(default_factory=set)
    locked: set = field(default_factory=set)
    stop: bool = False
    bounded: bool = False
    goal: str | None = None
    preferred: str | None = None

# Each counterfactual holds the *other* dimension fixed. Two such clauses may
# be requested together even though neither number should change in the exact query.
_COUNTERFACTS = {
    "budget": re.compile(rf"(?:守住|保持|保住|坚持|维持){_TIME}(?:不变)?.{{0,10}}(?:多花|多补|多付|超(?:出)?预算).{{0,4}}(?:多少|几块)|"
                         rf"{_TIME}不变.{{0,8}}(?:多花|多补|多付).{{0,4}}多少"),
    "time": re.compile(rf"(?:守住|保持|保住|坚持|维持){_PRICE}(?:不变)?.{{0,10}}(?:最早|最晚|几点|晚多久|晚多少).{{0,6}}(?:出发|起飞|能走|走)?|"
                       rf"{_PRICE}不变.{{0,7}}(?:最早几点|晚到几点|晚多久)"),
}
# A traveler may attach a second hard ceiling to a hypothetical. The available
# tools can probe one unbounded axis or search a new exact cap, but cannot drop
# that secondary ceiling. Ask which exact cap/time to use in such cases.
_BOUNDED_PROBE = re.compile(
    rf"(?:如果|假设|假如|要是|能否|试算|试试|试着|看看|可以|愿意)(?:把|将)?(?:{_PRICE}|{_TIME})?"
    r"(?:最多)?(?:再)?(?:多补|加|多花|多付|额外补|再晚|推迟|放宽到|放宽至|提高到|增加到|调到)"
    r"\s*[0-9零一二两三四五六七八九十百千万]+(?:\.\d+)?\s*(?:元|块|点|时|分钟|小时|:)"
    r"|(?:最多|至多)(?:还能|只能|可以)?(?:再多补|再多给|再加|再晚|额外再?补|额外再?加)"
    r"\s*[0-9零一二两三四五六七八九十百千万]+(?:元|块|点|分|小时)"
)
_LIMIT_PROMPT = "请把愿意尝试的新上限说成整单金额或最晚起飞时刻，例如「按整单最多补40元重查」。此前的筛选条件仍保留。"
_NUMERIC = re.compile(r"\d|[零〇一二两三四五六七八九十百千万]+(?:元|点|时|分|块)")
_SCOPE_FIELDS = ("origin", "destination", "target_date", "party_size", "cabin", "connection_mode",
                 "via_airport", "min_layover_minutes", "max_layover_minutes", "same_day_arrival",
                 "earliest_departure", "latest_departure", "max_extra_cents", "max_total_cents")


def _enabled(pattern, clause):
    return any(not _NEGATED.search(clause[max(0, match.start() - 5):match.start()])
               for match in pattern.finditer(clause))


def _active(criteria, direction):
    if direction == "time":
        return bool(criteria.get("latest_departure"))
    return any(isinstance(criteria.get(key), int) for key in ("max_extra_cents", "max_total_cents"))


def negotiation_clauses(text, previous, periods):
    """Extract diagnostic permissions; keep hypothetical constraints out of the real filters."""
    text = unicodedata.normalize("NFKC", text)
    change, actual = PermissionChange(), []
    granted, locked = change.allowed, change.locked
    compact = re.sub(r"[\s，,。；;、！？!?]+", "", text)
    both = _enabled(_BOTH, compact)
    change.stop = bool(_STOP.search(compact))
    if both:
        granted.update(_DIMENSIONS)
    if _enabled(_FIRST, compact):
        change.goal = "first_feasible"
    elif both or re.search(r"全部比较|两种都要|两项都看|都列出来", compact):
        change.goal = "compare"
    preferred = [d for d, p in _PREFER.items() if _enabled(p, compact)]
    change.preferred = preferred[0] if len(preferred) == 1 else None

    for clause in re.split(r"[，,。；;、！？!?]+", text):
        if not clause:
            continue
        bounded_text = re.sub(r"(?<=推迟)一点(?!钟|半|到)|(?<=加)一点(?!元|块)", "一些", clause)
        if _BOUNDED_PROBE.search(bounded_text):
            change.bounded = True
            continue
        for direction, pattern in _COUNTERFACTS.items():
            if _enabled(pattern, clause):
                granted.add(direction)
                clause = pattern.sub(" ", clause)
        hard_price = _PRICE_HARD.search(clause)
        hard_time = _TIME_HARD.search(clause)
        if hard_price:
            locked.add("budget")
        if hard_time:
            locked.add("time")
        for direction, pattern in (("budget", _PRICE_OK), ("time", _TIME_OK)):
            if any(_NEGATED.search(clause[:m.start()]) for m in pattern.finditer(clause)):
                locked.add(direction)
        price = _enabled(_PRICE_OK, clause)
        later = _enabled(_TIME_OK, clause)
        if price:
            granted.add("budget")
        if later:
            granted.add("time")

        # Prior accepted windows can already exclude the explicitly forbidden period.
        # Otherwise delegate to the standard "which interval is acceptable?" clarification.
        for excluded in _EXCLUDED.finditer(clause):
            period = next(value for value in excluded.groups() if value)
            low, high = periods[period]
            locked.add("time")
            prior_low, prior_high = previous.get("earliest_departure", "00:00"), previous.get("latest_departure", "23:59")
            replacement = " " if prior_high < low or high < prior_low else "不要" + period
            clause = clause.replace(excluded[0], replacement)

        # A conditional that negates the proposed relaxation is a veto even when
        # phrased outside the usual command order, e.g. “不同意调整时间”.
        veto = re.search(r"(?:不允许|不同意|不接受|绝对不能|坚决不|不愿意|拒绝).{0,4}(?:放宽|提高|变更|调整|改变|多花|多补|多付|晚走|晚出发)", clause)
        if veto:
            dimensions = {dim for dim, pattern in (("budget", _PRICE), ("time", _TIME)) if re.search(pattern, clause)}
            if re.search(r"多花|多补|多付", veto[0]):
                dimensions.add("budget")
            if re.search(r"晚走|晚出发", veto[0]):
                dimensions.add("time")
            locked.update(dimensions or _DIMENSIONS)

        # Expressions such as “预算可以商量” describe what may be investigated;
        # feeding them to a price setter would clear the old amount or ask for a new one.
        for pattern in (_PRICE_OK, _TIME_OK):
            clause = pattern.sub(" ", clause)
        if not _NUMERIC.search(clause):
            if change.preferred and (both or previous.get("negotiation")):
                clause = _PREFER[change.preferred].sub(" ", clause)
            if hard_price:
                clause = _PRICE_HARD.sub(" ", clause)
            if hard_time and not re.search(_PERIOD, hard_time[0]):
                clause = _TIME_HARD.sub(" ", clause)
            if both:
                clause = _BOTH.sub(" ", clause)
                clause = re.sub(r"(?:预算和时间|时间和预算|预算和时限|时限和预算)(?:不能同时满足|冲突|无法兼顾|不能兼顾)", " ", clause)
        actual.append(clause)
    if not (granted or locked or change.stop or change.bounded or change.preferred):
        return text, change
    return "，".join(actual), change


def remember_negotiation(previous, criteria, change):
    """Persist permissions only for the bound search; an actual filter revision must opt in again."""
    old = previous.get("negotiation", {})
    granted, locked = change.allowed, change.locked
    # Filling a previously missing slot completes the same search; replacing an existing
    # fact is a revision. Previous permissions never travel to another order/run lineage.
    revised = any(k in previous and previous.get(k) != criteria.get(k) for k in _SCOPE_FIELDS)
    prior_locked = set(old.get("locked", [])) if not revised else set()
    prior_allowed = set(old.get("allowed", [])) if not revised else set()
    if change.bounded or (old.get("needs_bound") and not change.stop and not revised and not granted):
        criteria["negotiation"] = {"allowed": [], "locked": sorted(prior_locked | locked), "needs_bound": True}
        return _LIMIT_PROMPT
    if change.stop:
        prior_allowed.clear()
        granted = set()
        prior_locked.update(_DIMENSIONS)
    allowed = granted if granted else prior_allowed
    # An explicit later permission can revoke a previous veto for that dimension.
    hard = (prior_locked - granted) | locked
    allowed = [d for d in _DIMENSIONS if d in allowed and d not in hard and _active(criteria, d)]
    if allowed or hard:
        policy = {"allowed": allowed, "locked": [d for d in _DIMENSIONS if d in hard]}
        criteria["negotiation"] = policy
        if allowed:
            goal = change.goal or (None if revised else old.get("goal"))
            if goal == "first_feasible":
                policy["goal"] = goal
            preferred = change.preferred or (None if revised else old.get("preferred"))
            if preferred in allowed:
                policy["preferred"] = preferred
