"""Bounded local MinerU corpus for policy consultation, separate from booking."""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unicodedata
from urllib.parse import urlsplit

from . import fare_table, us_refund_reference as us_refund


_PARSER_VERSION = "4.2.3"
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ARTICLE = re.compile(r"第[一二三四五六七八九十百零两0-9]+条")
_CHAPTER = re.compile(r"^第[一二三四五六七八九十百零两0-9]+章")
_VERSION_CODE = r"(?:v\d+(?:[._-][a-z0-9]+)*|\d{4}-\d{1,2}(?:-r-[a-f0-9]{32})?)"
_BEFORE_VERSION = re.compile(rf"版本(?:号)?\s*(?:为|是|:)?\s*({_VERSION_CODE})(?![a-z0-9_]|[.-][a-z0-9])",
                             re.IGNORECASE)
_AFTER_VERSION = re.compile(rf"(?<![a-z0-9_-])({_VERSION_CODE})\s*版本?", re.IGNORECASE)
_DATE_EDITION = re.compile(r"(?<![\d-])(\d{4})(?:\s*年(?:\s*(\d{1,2})\s*月)?)?\s*版(?:本)?")
_EXCLUDED_VERSION = re.compile(r"(?:请勿|不要|禁止|不得|别)(?:使用|采用|引用|参考|用|按)")
_PRIORITY_TOPIC = re.compile(r"照料|老年人|老人|儿童|孕妇|有身孕|残疾|优先服务")
_NUMERALS = "零一二三四五六七八九"
_PDF_LIMIT = 10_000_000
_RESULT_LIMIT = 8_000_000
_MANIFEST_LIMIT = 65_536
_MAX_DOCUMENTS = 32
_MAX_ARTICLE_BLOCKS = 12
_NO_ANSWER = (
    "本咨询库目前可核对公开资料中的自愿和非自愿改退、退款办理时限、联程处置和航班异常服务。"
    "如果要查具体订单金额或办理进度，请选择本人订单。"
)
_FEE_INFORMATION = (
    "这份通用规定未列出各航司的自愿改退费率，也无法核定具体订单金额。"
    "需结合该票适用的运输总条件和客票使用条件。"
)
_CONSULTATION_NOTE = "以下摘自中国来源的民航规章，适用范围需结合具体航线和承运人核对。模拟订单的资格与金额另按订单规则核验。"
_PASSENGER_SERVICE = {
    22: ("客票变更", "自愿退票", "非自愿退票"),
    23: ("自愿变更", "自愿退票", "客票使用条件"),
    24: ("非自愿变更", "可利用座位", "客票变更费", "非承运人原因"),
    25: ("非自愿退票", "退票费"),
    26: ("有效退款申请", "工作日", "金融机构"),
    27: ("联程航班", "最终目的地"),
}
_FLIGHT_REGULARITY = {
    26: ("通告", "延误", "取消"),
    27: ("延误", "退票", "改签", "书面证明"),
    28: ("运输总条件", "旅客服务"),
    29: ("食宿服务", "承运人自身原因", "天气", "始发地", "经停", "备降", "费用由旅客自理"),
    30: ("优先", "需特别照料"),
}
_PROFILES = {"passenger-service": _PASSENGER_SERVICE, "flight-regularity": _FLIGHT_REGULARITY}
_DOCUMENT_SCOPE = "public_passenger_service_reference"
_DEMO_FARE_SCOPE = "synthetic_fare_reference"


class PdfConsultationError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class _Block:
    page: int
    block_id: str
    text: str


@dataclass(frozen=True)
class _Document:
    source_id: str
    version: str
    title: str
    source_url: str | None
    profile: str
    directory: Path
    pdf_sha256: str
    clauses: dict[int | str, tuple[_Block, ...]]
    fare: fare_table.FareTable | None = None


def _require(condition, code: str):
    if not condition:
        raise PdfConsultationError(code)


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _strict_json(body: bytes):
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise PdfConsultationError("invalid_json") from None


def _json_bytes(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def _directory(path: Path) -> Path:
    absolute = Path(os.path.abspath(path))
    _require(absolute.is_dir() and absolute.resolve() == absolute, "invalid_directory")
    return absolute


def _read(path: Path, maximum: int) -> bytes:
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        _require(stat.S_ISREG(os.fstat(descriptor).st_mode), "invalid_file")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            data = handle.read(maximum + 1)
    except OSError:
        raise PdfConsultationError("file_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
    _require(0 < len(data) <= maximum, "file_size_out_of_range")
    return data


def _label(label) -> bool:
    return isinstance(label, str) and _LABEL.fullmatch(label) is not None


def _digest(digest) -> bool:
    return isinstance(digest, str) and _SHA256.fullmatch(digest) is not None


def _valid_title(title) -> bool:
    return (isinstance(title, str) and 1 <= len(title.strip()) <= 160
            and not any(unicodedata.category(char).startswith("C") for char in title))


def _valid_url(url) -> bool:
    if not isinstance(url, str) or len(url) > 1024 or any(
        char.isspace() or unicodedata.category(char).startswith("C") for char in url
    ):
        return False
    try:
        value = urlsplit(url)
        return value.scheme == "https" and bool(value.hostname) and not (
            value.username or value.password or value.fragment
        )
    except ValueError:
        return False


def _article_label(number: int) -> str:
    tens, ones = divmod(number, 10)
    prefix = "" if tens == 0 else ("十" if tens == 1 else f"{_NUMERALS[tens]}十")
    suffix = _NUMERALS[ones] if ones else ""
    return f"第{prefix}{suffix}条"


def _parser_text(block: dict) -> str:
    if block.get("type") not in {"text", "paragraph_title"}:
        return ""
    spans = block.get("content")
    if not isinstance(spans, list):
        return ""
    return "".join(
        span["content"] for span in spans
        if isinstance(span, dict) and span.get("type") == "text"
        and isinstance(span.get("content"), str)
    ).strip()


def _select_clauses(body: bytes, article_range: tuple[int, int],
                    page_range: tuple[int, int], profile: str):
    parsed = _strict_json(body)
    _require(isinstance(parsed, dict) and parsed.get("is_full_document") is True
             and parsed.get("schema") == "docvortex.middle" and parsed.get("schema_version") == "2.0",
             "unsupported_parser_schema")
    metadata = parsed.get("metadata")
    _require(isinstance(metadata, dict) and metadata.get("file_suffix") == "pdf"
             and metadata.get("producer") == {"name": "mineru", "version": _PARSER_VERSION},
             "unsupported_parser_producer")
    extensions = parsed.get("extensions")
    _require(isinstance(extensions, dict)
             and extensions.get("mineru") == {"tier": "flash", "parse_mode": "txt"},
             "unsupported_parser_mode")
    pages = parsed.get("pages")
    document = metadata.get("document")
    _require(isinstance(pages, list) and 1 <= len(pages) <= 100
             and isinstance(document, dict) and document.get("page_count") == len(pages)
             and document.get("page_count_kind") == "physical", "invalid_pdf_pages")
    _require(page_range[1] <= len(pages), "invalid_reviewed_pages")
    selected = {
        label: number
        for number in range(article_range[0], article_range[1] + 1)
        for label in (_article_label(number), f"第{number}条")
    }
    clauses = {}
    current = None
    for page_index, page in enumerate(pages):
        _require(isinstance(page, dict) and page.get("page_idx") == page_index
                 and isinstance(page.get("blocks"), list) and len(page["blocks"]) <= 1000,
                 "invalid_pdf_pages")
        if not page_range[0] <= page_index + 1 <= page_range[1]:
            continue
        seen = set()
        for block in page["blocks"]:
            idx = block.get("index") if isinstance(block, dict) else None
            _require(type(idx) is int and 0 <= idx <= 9999 and idx not in seen, "invalid_pdf_block")
            seen.add(idx)
            text = _parser_text(block)
            if not text or text.isdecimal():
                continue
            article = _ARTICLE.match(text)
            if article:
                current = selected.get(article.group())
                if current is not None:
                    _require(current not in clauses, "duplicate_pdf_article")
                    clauses[current] = []
            elif _CHAPTER.match(text):
                current = None
            if current is not None:
                _require(len(text) <= 2048 and len(clauses[current]) < _MAX_ARTICLE_BLOCKS,
                         "pdf_article_too_large")
                clauses[current].append(_Block(page_index + 1, f"p{page_index + 1:04d}-b{idx:04d}", text))
    _require(set(clauses) == set(selected.values()), "reviewed_articles_missing")
    _require(all(all(term in "".join(block.text for block in clauses[number]) for term in anchors)
                 for number, anchors in _PROFILES[profile].items()),
             "reviewed_article_content_missing")
    return clauses, len(pages)


def _profile(value):
    _require(isinstance(value, str) and (value in _PROFILES or value in (fare_table.PROFILE, us_refund.PROFILE)), "invalid_pdf_profile")
    return value


def _article_range(value, profile: str):
    _require(isinstance(value, (tuple, list)) and len(value) == 2
             and all(type(number) is int for number in value)
             and 1 <= value[0] <= value[1] <= 99 and value[1] - value[0] <= 20
             and set(_PROFILES[profile]).issubset(range(value[0], value[1] + 1)), "invalid_article_range")
    return value


def _page_range(value):
    _require(isinstance(value, (tuple, list)) and len(value) == 2
             and all(type(number) is int for number in value)
             and 1 <= value[0] <= value[1] <= 100 and value[1] - value[0] <= 20,
             "invalid_reviewed_pages")
    return value


def _load_catalog(directory: Path, *, create=False):
    path = directory / "catalog.json"
    if create and not os.path.lexists(path):
        return {"schema": 1, "versions": {}, "active": {}}
    catalog = _strict_json(_read(path, _MANIFEST_LIMIT))
    _require(isinstance(catalog, dict) and catalog.get("schema") == 1
             and isinstance(catalog.get("versions"), dict)
             and isinstance(catalog.get("active"), dict), "invalid_pdf_catalog")
    versions, active = catalog["versions"], catalog["active"]
    _require(sum(len(body) if isinstance(body, dict) else _MAX_DOCUMENTS + 1
                 for body in versions.values()) <= _MAX_DOCUMENTS, "pdf_catalog_full")
    _require(set(versions) == set(active) and all(
        _label(source_id) and _label(active[source_id]) and active[source_id] in records
        and all(_label(version) and _digest(digest) for version, digest in records.items())
        for source_id, records in versions.items()
    ), "invalid_pdf_catalog")
    return catalog


def _load_document(parent: Path, source_id: str, version: str, digest: str) -> _Document:
    folder = _directory(parent / source_id / version)
    manifest_body = _read(folder / "manifest.json", _MANIFEST_LIMIT)
    _require(_sha(manifest_body) == digest, "pdf_manifest_digest_mismatch")
    manifest = _strict_json(manifest_body)
    _require(isinstance(manifest, dict) and manifest.get("schema") == 1
             and manifest.get("source_id") == source_id and manifest.get("version") == version
             and _valid_title(manifest.get("title")), "invalid_pdf_manifest")
    profile = _profile(manifest.get("profile"))
    _require(_valid_provenance(source_id, manifest["title"], manifest.get("source_url"), profile)
             and manifest.get("scope") == _scope(profile), "invalid_pdf_manifest")
    parser = manifest.get("parser")
    _require(isinstance(parser, dict) and parser.get("name") == "mineru"
             and parser.get("version") == _PARSER_VERSION and parser.get("tier") == "flash"
             and parser.get("mode") == "txt" and parser.get("middle_schema") == "docvortex.middle/2.0"
             and parser.get("input") in {"local_parse", "operator_supplied_middle_json"},
             "invalid_pdf_manifest")
    pdf, parsed = _read(folder / "original.pdf", _PDF_LIMIT), _read(folder / "middle.json", _RESULT_LIMIT)
    _require(pdf.startswith(b"%PDF-") and _sha(pdf) == manifest.get("pdf_sha256")
             and _sha(parsed) == manifest.get("middle_sha256"), "pdf_artifact_digest_mismatch")
    if profile == us_refund.PROFILE:
        _require(version == us_refund.VERSION and manifest["pdf_sha256"] == us_refund.PDF_SHA
                 and manifest["middle_sha256"] == us_refund.MIDDLE_SHA, "unexpected_us_refund_revision")
    clauses, fare, page_count = _extract_document(
        parsed, manifest.get("article_range"), _page_range(manifest.get("page_range")), profile
    )
    _require(page_count == manifest.get("pages"), "invalid_pdf_manifest")
    return _Document(source_id, version, manifest["title"], manifest["source_url"], profile, folder,
                     manifest["pdf_sha256"], {number: tuple(blocks) for number, blocks in clauses.items()}, fare)


def _scope(profile):
    if profile == us_refund.PROFILE:
        return "us_federal_refund_reference"
    return _DEMO_FARE_SCOPE if profile == fare_table.PROFILE else _DOCUMENT_SCOPE


def _valid_provenance(source_id, title, source_url, profile):
    if profile == fare_table.PROFILE:
        return source_id == fare_table.SOURCE_ID and title.strip() == fare_table.TITLE and source_url is None
    if profile == us_refund.PROFILE:
        return (source_id, title.strip(), source_url) == (us_refund.SOURCE_ID, us_refund.TITLE, us_refund.URL)
    return source_id not in (fare_table.SOURCE_ID, us_refund.SOURCE_ID) and _valid_url(source_url)


def _extract_document(parsed, article_range, page_range, profile):
    if profile == us_refund.PROFILE:
        _require(article_range is None and tuple(page_range) == (3, 7)
                 and _sha(parsed) == us_refund.MIDDLE_SHA, "unexpected_us_refund_parse")
        body = _strict_json(parsed)
        return us_refund.page_blocks(body, _parser_text, _Block), None, len(body["pages"])
    if profile == fare_table.PROFILE:
        _require(article_range is None, "demo_fare_article_range_not_allowed")
        try:
            fare = fare_table.parse_fare_table(_strict_json(parsed), tuple(page_range))
        except fare_table.FareTableError as error:
            raise PdfConsultationError(error.code) from None
        return {}, fare, 3
    clauses, pages = _select_clauses(parsed, _article_range(article_range, profile), page_range, profile)
    return clauses, None, pages


def _run_mineru(executable: Path, temporary: Path) -> bytes:
    _require(executable.is_absolute() and executable.is_file() and os.access(executable, os.X_OK),
             "local_mineru_executable_required")
    output = temporary / "middle.json"
    environment = {
        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
        "MINERU_HOME": str(temporary / "mineru-home"),
        "XDG_CACHE_HOME": str(temporary / "mineru-cache"),
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "MINERU_TELEMETRY_DISABLED": "1",
    }
    command = [
        "/usr/bin/unshare", "-Urn", "--", str(executable), "parse",
        str(temporary / "original.pdf"), "--output", str(output), "--format", "middle_json",
        "--tier", "flash", "--ocr-mode", "txt",
    ]
    try:
        result = subprocess.run(command, cwd=temporary, env=environment, timeout=60,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise PdfConsultationError("local_mineru_timeout") from None
    except OSError:
        raise PdfConsultationError("local_mineru_unavailable") from None
    _require(result.returncode == 0, "offline_mineru_failed")
    return _read(output, _RESULT_LIMIT)


def _publish_version(parent: Path, stage: Path, manifest: dict, manifest_digest: str):
    source_id, version = manifest["source_id"], manifest["version"]
    with _import_lock(parent) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        catalog = _load_catalog(parent, create=True)
        existing = catalog["versions"].get(source_id, {}).get(version)
        if existing is not None:
            _require(existing == manifest_digest, "pdf_version_conflict")
            _load_document(parent, source_id, version, existing)
            return "already_registered"
        _require(sum(map(len, catalog["versions"].values())) < _MAX_DOCUMENTS, "pdf_catalog_full")
        source = parent / source_id
        source.mkdir(mode=0o700, exist_ok=True)
        _directory(source)
        destination = source / version
        if os.path.lexists(destination):
            # A completed rename may precede an interrupted catalog update.
            _load_document(parent, source_id, version, manifest_digest)
        else:
            stage.rename(destination)
        catalog["versions"].setdefault(source_id, {})[version] = manifest_digest
        catalog["active"][source_id] = version
        with tempfile.NamedTemporaryFile(dir=parent, prefix=".catalog-", delete=False) as stream:
            catalog_draft = Path(stream.name)
            try:
                stream.write(_json_bytes(catalog))
                stream.flush()
                os.fsync(stream.fileno())
                catalog_draft.replace(parent / "catalog.json")
            finally:
                catalog_draft.unlink(missing_ok=True)
        return "registered"


def _import_lock(parent: Path):
    descriptor = os.open(parent / ".import.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise PdfConsultationError("invalid_import_lock")
    return os.fdopen(descriptor, "r+b")


def register_pdf(directory: Path, *, pdf: Path, source_id: str, version: str, title: str,
                 expected_sha256: str, source_url: str | None = None, article_range: tuple[int, int] | None = None,
                 page_range: tuple[int, int],
                 mineru: Path | None = None, middle_json: Path | None = None,
                 profile: str = "passenger-service") -> dict:
    profile = _profile(profile)
    _require(_label(source_id) and _label(version) and _valid_title(title.strip() if isinstance(title, str) else title)
             and _valid_provenance(source_id, title, source_url, profile)
             and _digest(expected_sha256), "invalid_source_metadata")
    articles = _article_range(article_range, profile) if profile in _PROFILES else None
    _require(profile != fare_table.PROFILE or article_range is None, "demo_fare_article_range_not_allowed")
    if profile == us_refund.PROFILE:
        _require(article_range is None and version == us_refund.VERSION
                 and expected_sha256 == us_refund.PDF_SHA, "unexpected_us_refund_revision")
    pages = _page_range(page_range)
    _require((mineru is None) != (middle_json is None), "choose_one_parser_input")
    raw = _read(pdf, _PDF_LIMIT)
    _require(raw.startswith(b"%PDF-") and _sha(raw) == expected_sha256, "unexpected_pdf_or_digest")
    root = Path(directory)
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        parent = _directory(root)
        with tempfile.TemporaryDirectory(dir=parent, prefix=".parse-") as temp:
            temporary = Path(temp)
            (temporary / "original.pdf").write_bytes(raw)
            parsed = _run_mineru(mineru, temporary) if mineru is not None else _read(middle_json, _RESULT_LIMIT)
            clauses, fare, page_count = _extract_document(parsed, articles, pages, profile)
            manifest = {
                "schema": 1, "scope": _scope(profile),
                "source_id": source_id, "version": version, "title": title.strip(), "source_url": source_url,
                "pdf_sha256": expected_sha256, "middle_sha256": _sha(parsed),
                "pages": page_count, "article_range": list(articles) if articles is not None else None,
                "page_range": list(pages),
                "profile": profile,
                "parser": {"name": "mineru", "version": _PARSER_VERSION, "tier": "flash",
                           "mode": "txt", "middle_schema": "docvortex.middle/2.0",
                           "input": "local_parse" if mineru is not None else "operator_supplied_middle_json"},
            }
            stage = temporary / "version"
            stage.mkdir(mode=0o700)
            manifest_body = _json_bytes(manifest)
            for name, content in (("original.pdf", raw), ("middle.json", parsed), ("manifest.json", manifest_body)):
                (stage / name).write_bytes(content)
            outcome = _publish_version(parent, stage, manifest, _sha(manifest_body))
    except (OSError, RuntimeError):
        raise PdfConsultationError("pdf_import_unavailable") from None
    counts = {"fare_rows": len(fare.rows)} if fare is not None else {"articles": len(clauses)}
    return {"status": outcome, "source_id": source_id, "version": version, "pages": page_count,
            "pdf_sha256": expected_sha256, **counts}


def _passenger_selection(text: str) -> tuple[tuple[int, ...], str]:
    change = bool(re.search(r"改签|改期|签转|变更客票|客票变更|改航班|改退", text))
    refund = bool(re.search(r"退票|退款|取消|改退", text))
    involuntary = bool(re.search(r"非自愿|航司原因|航空公司原因|承运人原因|航司取消|航空公司取消|航班取消", text))
    voluntary = bool(re.search(r"自愿|自己|我方|主动|旅客原因", text.replace("非自愿", "")))
    comparison = bool(re.search(r"区别|分别|比较|差别|有什么不同", text))
    exact_fee = bool(re.search(
        r"费率|百分之|百分比|扣多少比例|确切比例|多少钱|补多少|退多少|差价|收费标准|收多少|价格|费用|\d(?:\.\d+)?%",
        text,
    ))
    amount_question = bool(re.search(r"这张票|这趟|我的|订单|[A-Za-z0-9]{6}", text))
    if refund and re.search(r"多久|几天|多少天|时限|什么时候|到账", text) and not amount_question:
        return (26,), "规定中的时限针对办理退款手续，到账还需看金融机构处理时间。"
    if (change or refund) and exact_fee:
        if amount_question:
            return (), "公开规章无法核定这笔订单的实际退改费用。请选择本人订单后查询或试算。"
        qualifier = "具体票价和可退金额需要对应订单与适用票规。"
        if involuntary and not voluntary and not comparison:
            relevant = (24,) if change and not refund else (25,) if refund and not change else (24, 25)
            return relevant, qualifier
        return (23,), _FEE_INFORMATION
    if "联程" in text and re.search(r"改签|改期|变更|退票|取消|延误|到达|后续", text):
        return (27,), ""
    if change and refund and (comparison or (voluntary and involuntary)):
        return (23, 24, 25), ""
    if change and (comparison or (voluntary and involuntary)):
        return (23, 24), ""
    if refund and (comparison or (voluntary and involuntary)):
        return (23, 25), ""
    if (change or refund) and involuntary:
        return ((24,) if change and not refund else (25,) if not change else (24, 25)), ""
    if (change or refund) and voluntary:
        return (23,), ""
    return (), _NO_ANSWER


def _flight_selection(text: str) -> tuple[tuple[int, ...], str]:
    if re.search(r"食宿|餐食|住宿|住酒店|餐饮|供餐|备降|经停", text):
        return (29,), "原文区分始发地、经停地和备降。请结合实际地点与航班异常原因阅读。"
    if re.search(r"证明|凭证|改签|退票", text):
        return (27,), ""
    if re.search(r"通知|通告|短信", text):
        return (26,), ""
    if _PRIORITY_TOPIC.search(text):
        return (30,), ""
    if re.search(r"延误|取消", text):
        return (27, 28, 29), ""
    return (), _NO_ANSWER


def _clause_text(blocks: tuple[_Block, ...]) -> str:
    text = ""
    for block in blocks:
        if text and text.endswith(("。", "；", "！", "？", ";")):
            text += "\n"
        text += block.text
    return text


def _version_requests(query, aliases):
    """Recognize explicit registry versions and dated editions in user text."""
    text = unicodedata.normalize("NFKC", query)
    parts = _EXCLUDED_VERSION.split(text, maxsplit=1)
    affirmative = parts[0]
    excluded = {code.casefold() for code in re.findall(_VERSION_CODE, parts[-1], re.IGNORECASE)} if len(parts) == 2 else set()
    versions, editions = set(), set()
    named = "|".join(re.escape(name) for name in aliases)
    adjacent = re.compile(rf"((?:{named})[》】]?)\s*({_VERSION_CODE})(?![a-z0-9_]|[.-][a-z0-9])",
                          re.IGNORECASE)

    def record(match):
        versions.add(match[1].casefold())
        return " "

    def record_adjacent(match):
        versions.add(match[2].casefold())
        return match[1] + " "

    def record_edition(match):
        editions.add(f"{match[1]}-{int(match[2]):02}" if match[2] else match[1])
        return " "

    cleaned = _BEFORE_VERSION.sub(record, affirmative)
    cleaned = _AFTER_VERSION.sub(record, cleaned)
    cleaned = adjacent.sub(record_adjacent, cleaned)
    cleaned = _DATE_EDITION.sub(record_edition, cleaned)
    return versions, editions, excluded, cleaned if versions or editions or excluded else query


def _version_unavailable(document, versions, editions, excluded):
    active = document.version.casefold()
    edition = re.sub(r"-r-[a-f0-9]{32}$", "", document.version.casefold())
    if (versions - {active} or active in excluded
            or any(value != edition and value != edition.partition("-")[0] for value in editions)):
        return {"answer": f"所请求的资料版本当前不可用于咨询。《{document.title}》的活动版本是 {document.version}。",
                "citations": [], "pending": None, "reason": "version_unavailable"}
    return None


class PdfConsultationLibrary:
    """Only explicit, versioned consultation imports can be searched or served."""

    def __init__(self, directory: Path, *, catalog=None):
        self._directory = _directory(directory)
        if catalog is None:
            catalog = _load_catalog(self._directory)
        self._versions = catalog["versions"]
        self._active = {
            source_id: _load_document(self._directory, source_id, version, self._versions[source_id][version])
            for source_id, version in catalog["active"].items()
        }
        _require(bool(self._active), "pdf_catalog_empty")

    @property
    def fare_enabled(self) -> bool:
        return fare_table.SOURCE_ID in self._active

    def search(self, query: str, *, pending=None) -> dict:
        if not isinstance(query, str) or not query.strip() or len(query) > 1024:
            return {"answer": _NO_ANSWER, "citations": []}
        regional = us_refund.international_reply(query, self._active, pending)
        if regional is not None:
            return regional
        if isinstance(pending, dict) and pending.get("kind") in ("policy_jurisdiction", "us_refund_topic"):
            # A region reply resumes the original subject. An unrelated new question
            # replaces it and must not inherit or resolve the pending fee-table input.
            if pending["kind"] == "policy_jurisdiction" and us_refund.is_chinese_region_reply(query):
                query = pending["question"].replace("国际航班", "航班") + "。" + query
            result = self.search(query)
            return {"pending": None, **result}
        is_fare = fare_table.is_fare_query(query)
        fare_source = self._active.get(fare_table.SOURCE_ID)
        fare_names = (fare_table.TITLE, "模拟费率表", fare_table.SOURCE_ID)
        if is_fare or any(name in query for name in fare_names):
            requested, editions, excluded, cleaned = _version_requests(query, fare_names)
            if requested or editions or excluded:
                if fare_source is None:
                    return {"answer": "所请求的模拟费率表版本当前不可用于咨询。",
                            "citations": [], "pending": None, "reason": "version_unavailable"}
                unavailable = _version_unavailable(fare_source, requested, editions, excluded)
                if unavailable:
                    return unavailable
                query, is_fare = cleaned, fare_table.is_fare_query(cleaned)
        if is_fare and fare_source is None:
            return {"answer": "当前实例未启用自制模拟费率表。", "citations": [], "pending": None}
        if fare_source is not None and (is_fare or pending is not None):
            # A partial query is tied to the version shown when it started.
            fare_pending = None
            if isinstance(pending, dict) and pending.get("source_version") == fare_source.version:
                fare_pending = {key: value for key, value in pending.items() if key != "source_version"}
            elif isinstance(pending, dict) and pending.get("kind") == "demo_fare" and not is_fare:
                return {"answer": "模拟费率表版本已更新，请重新发起模拟费率查询。", "citations": [], "pending": None}
            fee_result = fare_table.lookup_fare(fare_source.fare, query, pending=fare_pending)
            if fee_result is not None:
                for citation in fee_result["citations"]:
                    citation.update(source_id=fare_source.source_id, version=fare_source.version, title=fare_source.title)
                if fee_result["pending"] is not None:
                    fee_result["pending"]["source_version"] = fare_source.version
                return fee_result
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", query))
        named = [source for source in self._active.values()
                 if source.fare is None and (source.title in text or source.source_id in text)]
        if len(named) > 1:
            return {"answer": "请按资料名称分开查询，两份规定的条款编号含义不同。", "citations": []}
        if named:
            source = named[0]
        else:
            flight_topic = re.search(
                r"食宿|餐食|住宿|住酒店|餐饮|供餐|备降|延误证明|取消证明|特殊旅客|特别照料", text
            ) or (re.search(r"航班|乘机|承运人|旅客", text) and _PRIORITY_TOPIC.search(text)) or (
                "联程" not in text and (
                    "延误" in text
                    or (re.search(r"航班.{0,4}取消", text) and re.search(r"通知|通告|短信|证明|怎么办|怎么做", text))
                )
            )
            profile = "flight-regularity" if flight_topic else "passenger-service"
            candidates = [document for document in self._active.values() if document.profile == profile]
            if len(candidates) > 1:
                return {"answer": "该主题有多个资料来源。请提供希望查询的文件名称。", "citations": []}
            if not candidates:
                return {"answer": "当前实例未启用这个主题的 PDF 资料。", "citations": []}
            source = candidates[0]
        known_articles = _PROFILES[source.profile]
        labels = set(_ARTICLE.findall(text))
        articles = tuple(number for number in known_articles if
                         {_article_label(number), f"第{number}条"} & labels)
        if labels and not named:
            return {"answer": "请提供规定名称，避免查到另一份规定的同号条款。", "citations": []}
        requested, editions, excluded, _ = _version_requests(query, (source.title, source.source_id))
        unavailable = _version_unavailable(source, requested, editions, excluded)
        if unavailable:
            return unavailable
        if labels:
            scoped_labels = {label for number in articles for label in (_article_label(number), f"第{number}条")}
            if labels - scoped_labels:
                return {"answer": "这份资料的所查条款超出已核对的咨询范围。", "citations": []}
            articles, note = articles[:3], ""
        else:
            choose = _flight_selection if source.profile == "flight-regularity" else _passenger_selection
            articles, note = choose(text)
        if not articles:
            return {"answer": note, "citations": []}
        if any(article not in source.clauses for article in articles):
            return {"answer": _NO_ANSWER, "citations": []}
        blocks = tuple(block for article in articles for block in source.clauses[article])
        excerpts = [_clause_text(source.clauses[article]) for article in articles]
        if len(blocks) > 12 or sum(map(len, excerpts)) > 6000:
            return {"answer": "相关条款较长。请指定想了解的操作或条款编号。", "citations": []}
        answer = "\n\n".join(filter(None, (note, _CONSULTATION_NOTE, *excerpts)))
        citations = [{
            "source_id": source.source_id, "version": source.version, "page": block.page,
            "block_id": block.block_id, "title": source.title, "excerpt": block.text,
        } for block in blocks]
        return {"answer": answer, "citations": citations}

    def document(self, source_id: str, version: str) -> Path:
        if not (_label(source_id) and _label(version)):
            raise LookupError("pdf_document_unavailable")
        digest = self._versions.get(source_id, {}).get(version)
        if digest is None:
            raise LookupError("pdf_document_unavailable")
        try:
            document = _load_document(self._directory, source_id, version, digest)
        except (PdfConsultationError, OSError, RuntimeError):
            raise LookupError("pdf_document_unavailable") from None
        return document.directory / "original.pdf"
