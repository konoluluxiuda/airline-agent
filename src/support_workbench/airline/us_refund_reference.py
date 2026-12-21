"""Reviewed page references in the U.S. DOT's 2025 edition of 14 CFR Part 260."""
import re
import unicodedata


SOURCE_ID = "us-dot-airline-refunds"
VERSION = "2025-01-01"
TITLE = "美国交通部航空退款规定（14 CFR Part 260，2025 年版）"
PROFILE = "us-refund-rule"
URL = "https://www.govinfo.gov/content/pkg/CFR-2025-title14-vol4/pdf/CFR-2025-title14-vol4-part260.pdf"
PDF_SHA = "5fcd6d97ba42a46d8d0c06799683235013418f650635c9f5b943ad3f3eda0dcb"
MIDDLE_SHA = "77c76847859d5a812f1231b7ad89d4f0d1038af2ed15787856b4bfcf64b92780"
# Physical PDF page, MinerU block index, anchors verified on the printed page.
ANCHORS = {
    "scope": (3, 4, "to, from, or within the United States"),
    "merchant": (3, 8, "Merchant of record"),
    "time": (3, 9, "7 business days"),
    "connection": (3, 16, "more connection points"),
    "eligibility": (6, 5, "merchant of record must provide a full and prompt refund"),
    "alternative": (6, 6, "accept rebooking on an alternative flight"),
    "voucher": (6, 7, "voucher, credit"),
    "rejection": (6, 10, "A consumer rejects"),
    "form": (7, 25, "original form of payment"),
}
_US = re.compile(r"美国|美國|美国交通部|赴美|飞美|飞往美|抵美|离美|美境内|纽约|西雅图|迈阿密|洛杉矶|旧金山|芝加哥|费城|波士顿|"
                 r"(?<![A-Za-z0-9])(?:DOT|USA?|JFK|LAX|SFO|MIA|SEA|PHL|LGA|ORD|EWR|ATL|BOS|CLT|DEN|DFW|DTW|IAH|LAS|MCO|MSP|PHX)(?![A-Za-z0-9])|14\s*CFR", re.I)
_CN = re.compile(r"中国|中国民航|民航局|公共航空运输旅客服务管理规定|航班正常管理规定")
_OTHER = re.compile(r"欧洲|欧盟|英国|日本|加拿大|澳大利亚|澳洲|新加坡|韩国|法国|德国|印度|巴西|泰国|香港|台湾|东京|巴黎|伦敦|\b(?:EU|UK|EC261)\b", re.I)
_GENERAL = re.compile(r"全球|世界各地|各国|国际(?:机票|旅客|航班|航线|行程)|国外|境外|跨境|国内航班")
_INVENTORY = re.compile(r"(?:资料库|资料|PDF|票规库).{0,15}(?:哪些(?:国家|地区|资料|文件|内容)|有哪(?:些|几)|什么(?:资料|内容|信息)|主要提供|覆盖|适用地区|全球|国内还是)|"
                        r"(?:哪些国家|哪些地区|有哪些|有哪几份|几份|全球|国内还是国外).{0,12}(?:资料|PDF|票规库)", re.I)
_REFUND = re.compile(r"退票|退款|退费|退钱|返还|原路退|能退吗|能退么|可以退吗")
_CONNECTION = re.compile(r"增加.{0,6}(?:中转|转机|转乘)|(?:直飞|直达).{0,12}(?:转机|中转|转乘)|(?:中转|转机|转乘).{0,5}(?:增加|变多)")
_TIME = re.compile(r"多久|几天|多少天|期限|时限|什么时候|到账|工作日")
_FORM = re.compile(r"原路|退到|退回|信用卡|代金券|旅行券")
_ELIGIBLE = ("在往返美国或美国境内的适用定期客运航班上，如果账单收款方为承运人，航司取消或重大变更航班，"
             "旅客放弃乘坐变更后的航班、拒绝替代航班及代金券等补偿，则本条要求退还票款，即使原票注明不可退。")


def page_blocks(parsed, text_of, make_block):
    reviewed = {}
    for key, (page, index, anchor) in ANCHORS.items():
        item = next(b for b in parsed["pages"][page - 1]["blocks"] if b["index"] == index)
        text = text_of(item)
        if anchor not in text:
            raise ValueError("us_refund_anchor_changed")
        reviewed[key] = [make_block(page, f"p{page:04d}-b{index:04d}", text)]
    return reviewed


def is_named_us_reference(text):
    return bool(re.search(r"美国航空(?:退款)?(?:规定|法规|规则)|美国交通部|DOT|14\s*CFR", text, re.I))


def is_chinese_region_reply(text):
    return len(text) <= 40 and bool(_CN.search(text))


def international_reply(query, documents, pending):
    query = unicodedata.normalize("NFKC", query.strip())
    us = documents.get(SOURCE_ID)
    if _INVENTORY.search(query):
        descriptions = {
            "passenger-service": "中国来源。自愿与非自愿改退、退款办理和联程衔接，已核对第 6、7 页",
            "flight-regularity": "中国来源。延误或取消的通知、书面证明、食宿与特殊旅客服务，已核对第 8、9 页",
            "demo-fare-table": "项目自制。按舱位、起飞前时段核对模拟费率，第 1 至 3 页",
            PROFILE: "美国来源。美国境内及往返美国的适用航班，其取消、重大变更、退款时限与原路退回，已核对第 3、6、7 页",
        }
        rows = [f"《{source.title}》：{descriptions.get(source.profile, '已登记资料')}。"
                for source in documents.values()]
        return {"answer": f"本实例已登记 {len(rows)} 份 PDF。\n" + "\n".join(rows)
                + "\n覆盖地区和适用范围需按航段、承运人及出票渠道核对。",
                "citations": [], "pending": None}

    has_us, has_cn, has_other = (_US.search(query), _CN.search(query), _OTHER.search(query))
    if (pending and pending.get("kind") == "us_refund_topic" and not (has_us or has_cn or has_other)
            and not _GENERAL.search(query) and re.search(r"退款|退票|退回|原路|信用卡|代金券|到账|几天|多久|中转|转机|那如果|那如果改", query)
            and "模拟" not in query and not re.search(r"规定第|航班正常管理规定|公共航空运输", query)):
        has_us = True
        if not _REFUND.search(query):
            query = "美国航班退款，" + query
    if pending and pending.get("kind") == "policy_jurisdiction" and len(query) <= 60 and (has_us or has_cn or has_other):
        query = pending["question"] + "。" + query
    if (has_us and "美国航空" in query and not is_named_us_reference(query)
            and not _US.search(query.replace("美国航空公司", "").replace("美国航空", ""))):
        return {"answer": "适用地区需要看航段。请说明出发地和目的地；仅凭航司名称无法确定适用美国退款规定。",
                "citations": [], "pending": None}
    if has_us and (has_cn or has_other):
        # A route can fall within more than one legal regime. Avoid silently treating a
        # multi-jurisdiction comparison as a complete answer about all named regions.
        if re.search(r"比较|区别|分别|哪个|各自|都适用", query):
            return {"answer": "这趟行程可能涉及多个法域。请指定要核对的法规，例如「按美国 DOT 规则，航班被取消可退款吗？」",
                    "citations": [], "pending": None}
    if not has_us:
        if has_other:
            return {"answer": "当前资料库没有覆盖所问地区的专项票规。请按出发地、目的地、承运人及出票方核对当地官方规则。",
                    "citations": [], "pending": None}
        if (_GENERAL.search(query) or (_CONNECTION.search(query) and _REFUND.search(query))) and not has_cn:
            return {"answer": "同一条退款或衔接规则不会自动适用于全球航班。请补充航段的出发地和目的地，或说明希望核对的法规地区。",
                    "citations": [], "pending": {"kind": "policy_jurisdiction", "question": query[:500]}}
        return None

    def abstain(message):
        return {"answer": message, "citations": [], "pending": None}

    if not us:
        return abstain("当前实例未登记美国航空退款规则，无法给出美国票规结论。")
    # Explicitly reject an unavailable edition, including any newer year.
    editions = re.findall(r"(20\d{2}(?:[-年]\d{1,2}(?:[-月]\d{1,2})?)?)\s*年?\s*版", query)
    if (any(re.sub("[年月]", "-", edition) not in ("2025", "2025-01", VERSION) for edition in editions)
            or re.search(r"(?:仅|只|限定|要求).{0,6}(?:最新版|最新版本|现行版)|版本\s*(?:v\d+|号?为?\s*(?!2025)20\d{2})", query, re.I)):
        return abstain("本实例只登记了美国 14 CFR Part 260 的 2025-01-01 年版，所问版本未收录。")
    if re.search(r"赔偿|赔付|行李|酒店|食宿|保险|签证|入境|安检|航站楼|(?<!非)自愿退|自己.{0,4}(?:取消|退票)|退票费|费率", query):
        return abstain("本实例核对的美国条款限于承运人取消或重大变更时的票款退款。所问条件需要其他规则、客票条款或机场资料。")
    connection = bool(_CONNECTION.search(query))
    if not connection and not _REFUND.search(query):
        return abstain("美国资料已核对航司取消或重大变更时的退款。可以问「直飞被改成中转，放弃替代安排能否退款？」")
    keys = ["eligibility", "alternative", "voucher"]
    notes = []
    if connection:
        notes.append("第 260.2 节将航司增加原行程的转机点列为重大变更。")
        keys.insert(0, "connection")
    notes.append(_ELIGIBLE)
    if _TIME.search(query):
        notes.append("若旅客明确拒绝上述替代安排，按该版法规从拒绝之日起，信用卡应在 7 个工作日内退款，现金、借记卡等其他方式为 20 个自然日。")
        keys += ["rejection", "time"]
    if _FORM.search(query) or _TIME.search(query):
        notes.append("应退票款一般按原付款方式退还。")
        keys += ["form"]
    if re.search(r"旅行社|代理|第三方|平台", query):
        notes.append("可核对账单所列收款方。若收款方是代理，须另查代理商的退款规则。")
        keys += ["merchant"]
    notes.append("依据为美国 14 CFR Part 260 的 2025-01-01 年版。实际行程请核对适用版本及出票记录。")
    citations = []
    for key in keys:
        block, = us.clauses[key]
        citations.append({"source_id": us.source_id, "version": us.version, "page": block.page,
                          "block_id": block.block_id, "title": us.title, "excerpt": block.text})
    return {"answer": "\n".join(notes), "citations": citations, "pending": {"kind": "us_refund_topic"}}
