"""Extract and query the reviewed fictional fare table with page provenance."""

from dataclasses import dataclass
from decimal import Decimal
from html.parser import HTMLParser
import re
import unicodedata


TITLE = "模拟航空退改费率表"
SOURCE_ID = "demo-fare-table"
PROFILE = "demo-fare-table"
_HEADER = ("行号", "舱位", "改签A", "改签B", "退票A", "退票B")
_ROWS = {"F01": "基础经济舱", "F02": "经济舱", "F03": "商务舱"}
_NOTES = (
    "时段A:距离计划起飞48小时及以上。",
    "时段B:距离计划起飞不足48小时且尚未起飞。",
    "本表仅用于自愿改签和自愿退票模拟咨询。航班起飞后、非自愿退改及其他舱位不适用。",
    "这些费率仅针对模拟票面价。本表不对应任何真实航空公司或模拟订单的实际计价。",
)
_OPERATION = {"change": "改签", "refund": "退票"}
_CABIN = {
    "basic_economy": "基础经济舱",
    "economy": "经济舱",
    "business": "商务舱",
}
_LABELS = {"operation": "办理类型（自愿改签或自愿退票）",
           "cabin": "舱位（基础经济舱、经济舱或商务舱）", "hours": "距离计划起飞的小时数"}
_PREFIX = re.compile(r"^(?:请)?(?:帮我)?(?:仅|只|限定)?(?:查(?:一下)?|查询)?模拟(?:航空)?(?:退改)?费率(?:表)?"
                     r"(?:[:，,。!？?\s]+|$)")
_GREETING = re.compile(r"^(?:你好|您好|嗨|哈喽|谢谢|hi|hello)[,。!、\s]+", re.IGNORECASE)
_TIME_PREFIX = r"(?:(?:距离?|离)?(?:计划)?起飞前?(?:还(?:有|剩)|只剩)?|还剩|只剩|剩余)"
_HOUR_VALUE = r"[0-9]{1,4}(?:\.[0-9]{1,2})?"
_HOUR_UNIT = r"(?:小时|时)"
_HOUR_QUALIFIER = r"(?:正好|恰好|刚好|整整)?"
_EXACT_TIME = rf"(?:{_TIME_PREFIX})?{_HOUR_QUALIFIER}(?P<hours>{_HOUR_VALUE}){_HOUR_UNIT}"
_TIME = re.compile(rf"(?<![0-9.+\-−]){_EXACT_TIME}(?![\d.])")
_ACTUAL_DURATION = re.compile(
    rf"实际(?={_TIME_PREFIX}{_HOUR_QUALIFIER}{_HOUR_VALUE}{_HOUR_UNIT}(?![\d.]|及?[以][上下]))"
)
_CABIN_WORD = r"基础经济舱|经济舱|商务舱"
_CABINS = re.compile(_CABIN_WORD)
_NOTE_TIME = r"(?:(?:距离?|离)?(?:计划)?起飞前?)?"
_NOTE_A = rf"{_NOTE_TIME}(?:48{_HOUR_UNIT}及以上|(?:从(?:计划)?起飞往前算)?至少48{_HOUR_UNIT})"
_NOTE_B = rf"{_NOTE_TIME}不足48{_HOUR_UNIT}(?:[,，]?(?:且|但)?尚未起飞)?"
_DEFINITION = r"(?::|写的是|写着|指的是|指|是|说|为)"
_DEFINED_A = rf"(?:时段A|A段){_DEFINITION}{_NOTE_A}"
_DEFINED_B = rf"(?:时段B|B段){_DEFINITION}{_NOTE_B}"
_NOTE_CONTENT = rf"(?:{_DEFINED_A}|{_DEFINED_B}|{_NOTE_A}|{_NOTE_B})"
_NOTE_SOURCE = r"(?:(?:表(?:上|末|后)|脚注)(?:写的是|写着|写了|有|说)?|第3页)"
_QUOTED_NOTE = re.compile(
    rf'(?:按|满足)?(?:{_NOTE_SOURCE})?(?:(?:时段[AB]|[AB]段){_DEFINITION})?'
    rf'(?:「{_NOTE_CONTENT}」|“{_NOTE_CONTENT}”|"{_NOTE_CONTENT}")'
    r"(?:的(?:规定|定义|时段)|时段|这(?:条|一条)脚注)?",
    re.IGNORECASE,
)
_WRITTEN_NOTE = re.compile(
    rf"(?:{_NOTE_SOURCE}(?:{_DEFINED_A}|{_DEFINED_B}|{_NOTE_A}|{_NOTE_B})"
    rf"|{_DEFINED_A}|{_DEFINED_B})(?=$|[,，。;；!！?？])",
    re.IGNORECASE,
)
_BAND_REFERENCE = re.compile(
    rf"""(?<![0-9.+\-−])(?:按|也就是)?["“「]?(?:{_TIME_PREFIX})?(?:
        (?P<band_a>48{_HOUR_UNIT}及以上)|
        (?:虽然)?不足48{_HOUR_UNIT}(?:[,，]?(?:且|但)?尚未起飞)?
    )["”」]?(?:的?时段|这(?:条|一条)脚注)?""",
    re.VERBOSE,
)
_BAND_LABEL = re.compile(r"(?:按|(?:我?这次)?属于)?(?:时段([AB])|([AB])段)(?![A-Za-z0-9])", re.IGNORECASE)
_SIMULATION_ONLY = re.compile(
    r"(?<![^,，。;；])不对应真实(?:航司|航空公司)(?=$|[,，。;；])"
)
_UNCERTAIN_CABINS = re.compile(
    rf"({_CABIN_WORD})(?:和|或|还是)({_CABIN_WORD})[,，]?我?(?:还没确认|尚未确认|不确定)"
    r"(?:是哪一个|是哪种|是哪个)?(?=$|[,，。;；!！?？])"
)
_EXTERNAL_SCOPE = re.compile(r"航司|航空|航班号|实际|真实|订单|我的|这张|[A-Z]{2,}\d", re.IGNORECASE)
_AFTER_DEPARTURE = r"(?:航班)?(?:起飞后|已(?:经)?起飞)"
_TABLE_EXCLUSION = re.compile(rf"{_AFTER_DEPARTURE}|非自愿|头等舱|超级经济舱")
_UNSUPPORTED = re.compile(r"逾期|中转|联程")
_FARE_TERMS = (
    r"基础经济舱|经济舱|商务舱|自愿|改签|退票|"
    r"舱位(?:是|为|:)?|操作(?:是|为|:)?|费率|费用|金额|多少钱|百分之多少|"
    r"(?:是|要|应|会|该)?收多少|多少元|多少|怎么收|按?哪个比例收|请问|"
    r"(?:按|仅用于)?模拟票面价(?:演示)?|模拟费率|咨询|确定|若|属于|"
    r"(?:的|是|要|会|收取|请|吗|呢)"
)
_FARE_PUNCTUATION = r"[:;，,。!？?]"
_KNOWN_FARE_TEXT = re.compile(rf"{_TIME.pattern}|{_FARE_TERMS}|{_FARE_PUNCTUATION}")
_KNOWN_EXCLUDED_FARE_TEXT = re.compile(
    rf"{_AFTER_DEPARTURE}(?:{_HOUR_VALUE}{_HOUR_UNIT})?|{_TABLE_EXCLUSION.pattern}|"
    rf"{_TIME.pattern}|还可以|能否|可以|按哪个时段|扣多少比例|{_FARE_TERMS}|{_FARE_PUNCTUATION}"
)
_NOTE_QUESTION_WORDS = re.compile(
    r"我要办(?:理)?(?=基础经济舱|经济舱|商务舱|自愿)|我想查|如果(?=是非自愿)|"
    r"按模拟表(?=收|计|算)|应该查哪个时段的|对应(?=费率)|(?:这次|该)(?=模拟费率)|适用(?=吗)"
)
_SUPPORTED = "这份模拟表只适用于自愿改签和自愿退票的演示。"
_NOT_APPLICABLE = "航班起飞后、非自愿退改及其他舱位不适用。"
_SCOPE_REFUSAL = f"{_SUPPORTED} 真实航司、订单及非适用场景的费率需要另行核对。"
_SCOPE = "以下是自制模拟资料中的费率，仅用于演示，不能用于实际订单计价。"
_BOUNDARY_HUNDREDTH_HOURS = 4800


class FareTableError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class _Evidence:
    page: int
    block_id: str
    excerpt: str


@dataclass(frozen=True)
class _RateRow:
    row_id: str
    cabin: str
    rates: tuple[int, int, int, int]
    evidence: _Evidence


@dataclass(frozen=True)
class FareTable:
    header: _Evidence
    rows: tuple[_RateRow, ...]
    footnotes: tuple[_Evidence, ...]


@dataclass(frozen=True)
class FareRequest:
    values: dict | None = None
    message: str | None = None
    pending: dict | None = None
    cite_scope: bool = False


def _require(condition, code="invalid_demo_fare_table"):
    if not condition:
        raise FareTableError(code)


class _Rows(HTMLParser):
    """Read the exact flat table form produced by MinerU for the fixture."""

    def __init__(self, document):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.stack = []
        self.table_count = 0
        self.row = []
        self.cell = []
        self.feed(document)
        self.close()
        _require(not self.stack and self.table_count == 1 and self.rows)

    def handle_starttag(self, tag, attributes):
        parent = self.stack[-1] if self.stack else None
        _require(not attributes and len(self.stack) < 5)
        if tag == "table":
            _require(parent is None and not self.table_count)
            self.table_count += 1
        elif tag in ("thead", "tbody"):
            _require(parent == "table")
        elif tag == "tr":
            _require(parent in ("table", "thead", "tbody") and len(self.rows) < 12)
            self.row = []
        elif tag in ("td", "th"):
            _require(parent == "tr" and len(self.row) < len(_HEADER))
            self.cell = []
        else:
            raise FareTableError("invalid_demo_fare_table")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        _require(self.stack and self.stack.pop() == tag)
        if tag in ("td", "th"):
            self.row.append("".join(self.cell).strip())
        elif tag == "tr":
            _require(len(self.row) == len(_HEADER))
            self.rows.append(tuple(self.row))

    def handle_data(self, data):
        if self.stack and self.stack[-1] in ("td", "th"):
            self.cell.append(data)
        else:
            _require(not data.strip())


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _span_text(value):
    _require(isinstance(value, list) and len(value) <= 16)
    _require(all(isinstance(span, dict) and span.get("type") == "text"
                 and isinstance(span.get("content"), str) for span in value))
    return "".join(span["content"] for span in value)


def _evidence(page, block, text):
    return _Evidence(page, f"p{page:04d}-b{block['index']:04d}", text)


def _table(page, caption):
    blocks = [block for block in page["blocks"] if block.get("type") == "table"]
    _require(len(blocks) == 1, "demo_fare_table_block_missing")
    block = blocks[0]
    content = block.get("content")
    _require(isinstance(content, list) and all(isinstance(span, dict) for span in content))
    captions = [span.get("content") for span in content if span.get("type") == "table_caption"]
    html = [span.get("content") for span in content if span.get("type") == "table_body"]
    _require(len(captions) == len(html) == 1 and _compact(_span_text(captions[0])) == caption)
    _require(isinstance(html[0], str) and 0 < len(html[0]) <= 8192)
    return block, _Rows(html[0]).rows


def _check_pages(parsed, page_range):
    _require(isinstance(parsed, dict) and parsed.get("is_full_document") is True
             and parsed.get("schema") == "docvortex.middle" and parsed.get("schema_version") == "2.0")
    metadata = parsed.get("metadata")
    extensions = parsed.get("extensions")
    document = metadata.get("document") if isinstance(metadata, dict) else None
    _require(isinstance(metadata, dict) and metadata.get("file_suffix") == "pdf"
             and metadata.get("producer") == {"name": "mineru", "version": "4.2.3"}
             and isinstance(document, dict) and document.get("page_count") == 3
             and document.get("page_count_kind") == "physical"
             and isinstance(extensions, dict)
             and extensions.get("mineru") == {"tier": "flash", "parse_mode": "txt"})
    pages = parsed.get("pages")
    _require(isinstance(pages, list) and len(pages) == 3 and page_range == (1, 3))
    for page_index, page in enumerate(pages):
        _require(isinstance(page, dict) and page.get("page_idx") == page_index
                 and isinstance(page.get("blocks"), list) and len(page["blocks"]) <= 32)
        indexes = set()
        for block in page["blocks"]:
            index = block.get("index") if isinstance(block, dict) else None
            _require(type(index) is int and 0 <= index <= 9999 and index not in indexes)
            indexes.add(index)
        labels = {
            _compact(_span_text(block.get("content"))) for block in page["blocks"]
            if block.get("type") == "header"
        }
        _require({TITLE, "自制模拟资料·仅供演示"} <= labels, "demo_fare_scope_missing")
    return pages


def parse_fare_table(parsed: dict, page_range: tuple[int, int]) -> FareTable:
    """Review the continuation, physical page sequence, fee columns and footnotes."""
    pages = _check_pages(parsed, page_range)
    first_block, first_rows = _table(pages[0], "表1自愿改签与自愿退票费率")
    continuation, next_rows = _table(pages[1], "表1续表")
    _require(len(first_rows) == 2 and tuple(map(_compact, first_rows[0])) == _HEADER,
             "demo_fare_header_changed")
    header = _evidence(1, first_block, " | ".join(first_rows[0]))
    rows = []
    for cells, page, block in [(first_rows[1], 1, first_block), *((row, 2, continuation) for row in next_rows)]:
        row_id, cabin, *fees = map(_compact, cells)
        _require(_ROWS.get(row_id) == cabin and all(re.fullmatch(r"(?:100|[1-9]?\d)%", fee) for fee in fees),
                 "demo_fare_rate_row_invalid")
        rates = tuple(int(fee[:-1]) for fee in fees)
        rows.append(_RateRow(row_id, cabin, rates, _evidence(page, block, " | ".join(cells))))
    _require(tuple(row.row_id for row in rows) == tuple(_ROWS)
             and tuple(row.evidence.page for row in rows) == (1, 2, 2), "demo_fare_continuation_changed")

    footnote_page = pages[2]["blocks"]
    footnote_title = [block for block in footnote_page if block.get("type") == "paragraph_title"]
    _require(len(footnote_title) == 1
             and _compact(_span_text(footnote_title[0].get("content"))) == "表1时段和适用范围"
             and not any(block.get("type") == "table" for block in footnote_page), "demo_fare_footnotes_changed")
    raw_notes = [(block, _span_text(block.get("content"))) for block in footnote_page
                 if block.get("type") == "text"]
    _require(tuple(_compact(text) for _, text in raw_notes) == _NOTES, "demo_fare_footnotes_changed")
    notes = tuple(_evidence(3, block, text) for block, text in raw_notes)
    return FareTable(header, tuple(rows), notes)


def _match_prefix(query):
    if isinstance(query, str):
        return _PREFIX.match(_GREETING.sub("", unicodedata.normalize("NFKC", query).strip()))
    return None


def is_fare_query(query) -> bool:
    return _match_prefix(query) is not None


def _pending_values(pending):
    fields = {"kind", "missing", "operation", "cabin", "hundredth_hours"}
    if not isinstance(pending, dict) or set(pending) - {"time_band"} != fields:
        return None
    values = {key: pending[key] for key in ("operation", "cabin", "hundredth_hours")}
    time = values["hundredth_hours"]
    if (pending["kind"] != "demo_fare" or values["operation"] not in (*_OPERATION, None)
            or values["cabin"] not in (*_CABIN, None)
            or (time is not None and (type(time) is not int or not 0 < time < 1_000_000))):
        return None
    if "time_band" in pending:
        if time is not None or pending["time_band"] not in ("A", "B"):
            return None
        values["time_band"] = pending["time_band"]
    missing = _missing(values)
    return values if missing and missing == pending["missing"] else None


def _missing(values):
    return [label for label, field in (("operation", "operation"), ("cabin", "cabin"), ("hours", "hundredth_hours"))
            if values[field] is None]


def _followup(text, values):
    text = re.sub(r"[。!？?]+$", "", text)
    if values["cabin"] is None and re.fullmatch(r"(?:舱位(?:是|为|:))?(?:基础经济舱|经济舱|商务舱)", text):
        return True
    if values["operation"] is None and re.fullmatch(r"(?:操作(?:是|为|:))?(?:自愿)?(?:改签|退票)", text):
        return True
    return values["hundredth_hours"] is None and re.fullmatch(_EXACT_TIME, text) is not None


def _result(answer, evidence=(), pending=None):
    return {"answer": answer, "citations": [
        {"page": item.page, "block_id": item.block_id, "excerpt": item.excerpt} for item in evidence
    ], "pending": pending}


def _strip_time_bands(text):
    # A table definition describes a band. Only remaining references assert a trip band.
    bands = {(match[1] or match[2]).upper() for match in _BAND_LABEL.finditer(text)}
    bands.update("A" if match["band_a"] else "B" for match in _BAND_REFERENCE.finditer(text))
    return _BAND_LABEL.sub(",", _BAND_REFERENCE.sub(",", text)), bands


def _extract(values, text, bands):
    operations = {key for key, label in _OPERATION.items() if label in text}
    cabins = set(_CABINS.findall(text))
    hours = {Decimal(match.group("hours")) for match in _TIME.finditer(text)}
    if operations:
        values["operation"] = next(iter(operations)) if len(operations) == 1 else None
    if cabins:
        values["cabin"] = next((key for key, label in _CABIN.items() if cabins == {label}), None)
    if hours:
        values["hundredth_hours"] = int(next(iter(hours)) * 100) if len(hours) == 1 else None
    time = values["hundredth_hours"]
    if time == 0:
        values["hundredth_hours"] = None
        return "请提供尚未起飞且大于 0 的起飞前小时数。"
    if "time_band" in values:
        bands.add(values.pop("time_band"))
    if len(bands) > 1 or (bands and time is not None and _fare_band(time) not in bands):
        values["hundredth_hours"] = None
        return "提供的起飞前时间和时段不一致。请重新确认距离计划起飞的准确小时数。"
    if bands and time is None:
        values["time_band"] = bands.pop()
    if len(operations) > 1 or len(hours) > 1:
        return "请一次提供一种办理类型和一个明确的起飞前时间。"
    return None


def _fare_band(hundredth_hours):
    return "A" if hundredth_hours >= _BOUNDARY_HUNDREDTH_HOURS else "B"


def parse_fare_request(query: str, *, pending=None) -> FareRequest | None:
    """Parse explicit simulation conditions without reading any table cells."""
    prefix = _match_prefix(query)
    values = _pending_values(pending)
    text = _compact(query) if isinstance(query, str) else ""
    if prefix:
        suffix = prefix.string[prefix.end():]
        # A repeated explicit qualifier may be used for a short follow-up
        # during another booking question; any fuller explicit query starts anew.
        text = _compact(suffix)
        if values is None or not _followup(text, values):
            values = {"operation": None, "cabin": None, "hundredth_hours": None}
    elif values is None or not _followup(text, values):
        return None

    text = _SIMULATION_ONLY.sub(",", text)
    text = _ACTUAL_DURATION.sub("", text)
    if _EXTERNAL_SCOPE.search(text) or _UNSUPPORTED.search(text):
        return FareRequest(message=_SCOPE_REFUSAL)
    text, quoted_notes = _QUOTED_NOTE.subn(",", text)
    text, written_notes = _WRITTEN_NOTE.subn(",", text)
    if quoted_notes or written_notes:
        text = _NOTE_QUESTION_WORDS.sub("", text)
    if _TABLE_EXCLUSION.search(text):
        if not _KNOWN_EXCLUDED_FARE_TEXT.sub("", text):
            return FareRequest(message=f"{_SUPPORTED} {_NOT_APPLICABLE}", cite_scope=True)
        return FareRequest(message=_SCOPE_REFUSAL)

    text, bands = _strip_time_bands(text)
    text = _UNCERTAIN_CABINS.sub(r"\1,\2", text)
    # Keep the opt-in vocabulary closed: other carrier names or arbitrary
    # locations may be absent from a denylist but still change applicability.
    if _KNOWN_FARE_TEXT.sub("", text):
        return FareRequest(message=f"{_SUPPORTED} 请只提供要查的操作、舱位和一个明确的起飞前小时数。")

    issue = _extract(values, text, bands)
    missing = _missing(values)
    next_pending = {"kind": "demo_fare", "missing": missing, **values} if missing else None
    if issue:
        return FareRequest(message=issue, pending=next_pending)
    if missing:
        question = "、".join(_LABELS[key] for key in missing)
        return FareRequest(message=f"{_SUPPORTED} 请补充{question}。", pending=next_pending)
    return FareRequest(values=values)


def lookup_fare(table: FareTable, query: str, *, pending=None) -> dict | None:
    """Return the scoped fare response, or None for an unrelated turn."""
    request = parse_fare_request(query, pending=pending)
    if request is None:
        return None
    if request.values is None:
        evidence = (table.footnotes[2],) if request.cite_scope else ()
        return _result(request.message, evidence, pending=request.pending)
    values = request.values
    operation = values["operation"]
    cabin = _CABIN[values["cabin"]]
    time = values["hundredth_hours"]
    label = _fare_band(time)
    window = 0 if label == "A" else 1
    row = next(item for item in table.rows if item.cabin == cabin)
    rate = row.rates[(0 if operation == "change" else 2) + window]
    hours = Decimal(time) / 100
    amount = f"{hours:.2f}".rstrip("0").rstrip(".")
    first = f"{cabin}自愿{_OPERATION[operation]}，距计划起飞 {amount} 小时属于时段 {label}，对应模拟费率为 {rate}%。"
    return _result(f"{first}\n\n{_SCOPE}", (table.header, row.evidence, table.footnotes[window],
                                                 *table.footnotes[2:]))
