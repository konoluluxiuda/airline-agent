# 第 4 课　从旅客的问题查到 PDF 原页

[课程目录](README.md) · [上一课](03-agent-loop.md) · [下一课](05-runtime-reliability.md)

旅客问：“表里提到起飞前不足 48 小时，我还有 49 小时，要改经济舱，按哪个费率？”这道题有两个数字。48 是条款里划分时段的阈值，49 是旅客自己的条件。把二者混在一起，即使引了正确的文件也会选错列。这一课从一个可复现的问题出发，追到跨页表格的列头、费率行和脚注，再看这些证据怎样进入会话和评测。

## 1. 先判断需要哪种资料

当前工作台有三个容易混淆的问题入口。判断数据来源是这节课的第一步。

| 旅客的问题 | 主要依据 | 可以得到的结果 |
|---|---|---|
| “我这个订单改到 HAT008 要补多少钱？” | 本人模拟订单的历史票价、目标航班价格与人数 | 业务服务只读试算差额，例如两人合计补 42 模拟元；明确发起改签并提供登记付款方式后才准备方案 |
| “这个模拟环境允许基础经济舱改航班吗？” | τ²-Bench 英文业务政策及宿主执行的资格规则 | 核价和查政策可读同版本的条款，改签服务在生成方案时还要独立验资格 |
| “自愿和非自愿退票有什么区别？”或“演示表里说的 10% 适用谁？” | 已登记的规章 PDF 或项目自制费率表 | 旅客可以从答复打开指定版本的原件，核对引用页和适用范围 |

英文业务政策索引用父子块 BM25。BM25 在子块上根据词项匹配和文档频率排名，再回读上级章节。中文办理入口用核验过的中英词表扩展检索词，原始 BM25 路径保留下来供对照。PDF 咨询则使用登记资料、主题和适用条件来选择证据块，页面按原文摘录或结构化表格生成答复。项目还另设 PDF 检索实验来比较不同上下文组织方式。读一份结果时，先确认它来自哪条路径。[业务政策与 BM25](../../src/support_workbench/airline/policy_index.py) · [中文政策查询适配](../../src/support_workbench/airline/candidate_policy.py) · [PDF 网页咨询实现](../../src/support_workbench/airline/pdf_consultation.py)

全新默认资料库中，实际登记范围如下。以前保存的命名工作区重开时使用原来的目录。可在旅客页发送 **“资料库覆盖哪些国家？”** 查询本次实例的实际列表。[跨地区网页回放](../../evidence/airline-policy-jurisdiction-20261129-152102/report.json)

| 登记资料 | 核对页与业务用途 |
|---|---|
| 中国《公共航空运输旅客服务管理规定》 | 第 6、7 页，自愿与非自愿改退、退款手续时限、联程中航段变更后的协助 |
| 中国《航班正常管理规定》 | 第 8、9 页，延误或取消的信息通知、书面证明、食宿及特殊旅客服务 |
| 美国《14 CFR Part 260》，2025-01-01 年版 | 第 3、6、7 页，适用航班、增加转机点等重大变更、旅客拒绝替代安排及退款方式 |
| 项目自制《模拟航空退改费率表》v1 | 第 1 页列头、第 2 页舱位费率行、第 3 页时段和适用脚注，供演示条件判断 |

## 2. 实验一：从补问读到三页证据

从项目根目录执行下方命令。上一课的离线实例仍开着时，直接使用「旅客」标签页，点「新建对话」。咨询不要求先选订单，也不产生真实模型调用。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py --offline
```

1. 发 **“查模拟费率：自愿改签”**。系统需要舱位和距起飞时间。接着发 **“经济舱”**，应只追问时间。
2. 刷新，等身份恢复。展开「票规咨询会话」，从「已保存会话」中选回刚才的问题，再发 **“起飞前48小时”**。应得到 A 段、10% 模拟费率。分别点答复中的引用去看原页。第 1 页说明列对应哪种操作，第 2 页指明经济舱这一行，第 3 页界定时段。少一项就很难从原件独立重算。
3. 再发 **“查模拟费率：经济舱自愿改签，起飞前47.99小时。”** 只把时间跨过边界，预期变为 B 段、30%。这两个数字属于自制模拟表。
4. 最后试试课程开头的完整问法。第一句是在引用规则，第二句才是旅客的时刻。

```text
查模拟费率：表上写着「时段 B：距离计划起飞不足 48 小时且尚未起飞」。我要办经济舱自愿改签，离计划起飞还有 49 小时，模拟费率是多少？
```

应显示 A 段、10%，并给出上述三页的依据。若此前还生成过改签报价，旅客问“表里写 10%，为什么我只补 42？”时，应从报价中核对两位旅客各自的新旧票价。两种计算使用不同的数据。 [费率边界与逐页核验](../AIRLINE_POSTGRES_USER_MANUAL.md#22-跨页费率与刷新恢复) · [跨页浏览器记录](../../evidence/airline-postgres-pdf-20261127-footnote-final/report.json)

## 3. 读懂导入、在线检索和原件回读

**准备。** PDF 标记的是版面，而程序要用可定位的条款和表格。项目用 MinerU 生成带页、块、文字或表格结构的 `middle.json`。从 `register_pdf` 开始阅读：输入有 `source_id`、版本、原件预期 SHA-256、采用的资料类型及核对页范围。它校验原件字节，对登记的类型执行相应提取，将 `original.pdf`、`middle.json` 和记录各自摘要的 `manifest.json` 写入版本目录。目录还维护活动修订。因而“在源文件中找到某词”和“这一页已被核对并向这个实例提供咨询”是两个不同条件。正常启动可复用已核验的解析产物。[导入函数与目录格式](../../src/support_workbench/airline/pdf_consultation.py) · [美国法规原件和摘要](../../data/airline-policy/us-dot/README.md)

**请求。** 网页向 `POST /consultations` 发送 `text`、`turn_id`，追问时还带 `conversation_id`。路由 `ask_consultation` 先验旅客身份，然后调用 `PostgresConsultationHistory.ask`。它读取同一账号、同一会话最近提交的 `pending` 条件，在数据库锁外检索；保存前重新核验权限和当前待补状态。相同轮次标识配上相同文本可读回已有结果；相同标识改了文本则冲突。刷新找回会话依靠已保存的问答、引用和待补条件。[咨询 HTTP 路由](../../scripts/airline_chinese_web.py) · [会话事务与去重](../../src/support_workbench/airline/postgres_consultation_history.py)

**选证据。** `PdfPublications.search` 取得当前实例的活动目录，再调用 `PdfConsultationLibrary.search`。普通条款咨询根据资料名称、主题、核对范围和版本取出原文块。模拟费率走 `parse_fare_request`、`lookup_fare`，将旅客的舱位、操作和时段映射到具体列与行。观察 `_strip_time_bands` 对时段定义的处理，就能解释实验一为何使用旅客自己的 49 小时。没有明确答案时，可以补问或说明当前资料范围。[活动目录与查询](../../scripts/airline_postgres_pdf_publications.py) · [费率表和输入解析](../../src/support_workbench/airline/fare_table.py)

**读原件。** 一条引用包含来源 ID、版本、物理页、块 ID、标题和摘录。点击后，前端访问 `GET /consultations/{conversation_id}/documents/{source_id}/{version}`。服务先查该旅客的会话，确认该版本曾被这段会话引用，再读取对应的原 PDF。授权给到**该会话引用过的原件版本**，返回完整文件，浏览器按引用跳到物理页。纸面印刷页码可能与 PDF 阅读器显示的页码不同。[原件授权](../../src/support_workbench/airline/consultation_history.py) · [网页打开引用](../../web/airline-chinese/chat.js)

## 4. 实验二：同一个“中转”问题换了地区

在同一旅客页另开一段对话，按下表逐条发送。观察第一轮有没有引用，第二轮引用来自哪份文书。

| 顺序 | 输入 | 应观察到什么 |
|---|---|---|
| 1 | 国际航班从直飞改成中转，我拒绝替代航班能退款吗？ | 先追问出发地、目的地或要核对的地区 |
| 2 | 美国境内 | 按已登记的 2025 年版美国法规核对增加转机点、拒绝替代安排及退款条件，引用第 3、6 页 |
| 3 | 那信用卡多久到账？ | 继承上轮美国主题，给出该版时限与原付款方式相关依据；可回读第 3、7 页 |
| 4 | 日本国内航班取消能退款吗？ | 明确当前目录缺少所查地区的专项规则，不给出该地退款结论 |

程序在 `international_reply` 处理地区或版本相关追问。请结合第 2 课理解这里的职责：读到一条关于航司重大变更的官方规定，可以解释需要核对哪些条件；“本人的航司确已取消、该笔原付款应退多少”还要看特定订单和航变记录。模拟班表拼出的两段行程也不会自动取得受保障联票的资格。[地区判断与已核对页块](../../src/support_workbench/airline/us_refund_reference.py) · [带实际引用的六轮记录](../../evidence/airline-policy-jurisdiction-20261129-152102/report.json)

## 5. RAG 优化究竟改善了哪一步

固定检索对照和候选检索共享问题、活动版本、BM25 排名和预算，便于定位变化从哪里来。离线实验 `PdfPolicyContext.retrieve` 提供全文、固定 BM25、续表扩展，以及可选的脚注补行四种路径。固定 BM25 取 Top 3，再在预算内组织命中页；续表扩展从表行补同表表头和脚注。剩下的失败发生在先命中脚注、却没命中经济舱或商务舱具体行时。脚注补行在已确定舱位与适用条件时，沿同一活动版本的表格补入正确行。[上下文构建实现](../../experiments/airline_rag/pdf_policy_context.py)

在根目录执行下方只读小实验，重算三组归档数据。输出的顺序是可答轮数、旧续表候选取齐证据轮数、新候选取齐轮数、网页咨询逻辑回归通过轮数。

```sh
.venv-airline-agent/bin/python - <<'PY'
import json
from pathlib import Path

for name in ("original", "footnote", "transfer"):
    path = Path(f"evidence/airline-pdf-rag-20261127-{name}-final/report.json")
    report = json.loads(path.read_text())
    lanes = report["lanes"]
    print(name, report["answer_turns"],
          lanes["table_continuation"]["complete_evidence_turns"],
          lanes["table_footnote_backfill"]["complete_evidence_turns"],
          report["host"]["passed_turns"])
PY
```

预期三行依次为 `original 13 12 13 22`、`footnote 10 6 10 18`、`transfer 6 2 6 8`。三组已知题合计有 29 个需要答案的轮次，证据齐全的轮次从旧续表候选的 20 增至 29。最后一列还包括应当补问、拒答的轮次，分母不同。两批新题曾用于定位问题，最终数字用来说明修复后的回归；这项指标没有测量真实模型回答的语义准确率。要亲自重新构造候选和评分，可跟做手册中的 `prepare` 和 `run`，使用新的输出目录，保留历史轨迹。[四路评测与题集口径](../AIRLINE_PDF_FOOTNOTE_EVALUATION.md) · [复验 RAG 对照](../AIRLINE_POSTGRES_USER_MANUAL.md#复验-rag-对照)

## 6. 换资料版本时要保护谁

假设管理员重新解析了同一份规章。一个旅客昨天的回复引用旧版第 7 页，另一个旅客今天第一次问。前者需要当时的原件，后者应读到当前批准的修订。这个需求决定了发布的顺序：

1. `PdfImportJobs.enqueue` 登记任务，独立 Worker 的 `_parse_candidate` 生成私有候选。演示可以复用已登记 `middle.json`；选择真正的解析模式时，需已有可执行 MinerU。解析进程有文件系统、网络及运行时间隔离。[解析任务](../../scripts/airline_postgres_pdf_jobs.py) · [实际解析、限并发与沙箱验收](../AIRLINE_POSTGRES_PDF_JOBS.md)
2. 管理人员预览候选条款和 PDF 原件，`PdfPublications.review` 将审批意见绑定到候选摘要和当前活动版本。通过审核后，再调用 `publish`。发布前重验摘要和生效条件，写好版本文件后在数据库事务中提交发布记录。[审核与发布实现](../../scripts/airline_postgres_pdf_publications.py)
3. 新咨询读取新的活动修订，已存在的咨询带原来存下的引用，按旧版本打开。操作示例用的是同一份中国规章的解析修订；查验时保留旧会话、发布、再开新会话，分别查两条引用的 `version`。[逐步发布手册](../AIRLINE_POSTGRES_USER_MANUAL.md#8-在当前演示实例审核并发布一份-pdf-修订) · [发布与历史引用实测](../../evidence/airline-postgres-pdf-publication-20261126-final/report.json)

**自测。** 试着回答三个问题，然后打开页面验证：只写“第 27 条”、没写文件名，能否明确是哪份规定？只给经济舱和“改签”，缺起飞时间，能否给出费率？把另一账号的会话 ID 和引用拼成 URL，能否打开原件？正确系统应分别核实条款所属文件、补问缺少的费率条件、校验会话归属。完成这三步，你已经走过一次“提问 → 找来源 → 判断适用 → 回读原文 → 处理无答案”的业务过程。
