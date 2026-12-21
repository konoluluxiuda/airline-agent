# PDF 票规检索对照与咨询验收

2026 年 11 月 26 日，固定了 **19 个中文案例、15 个问题组和 22 个对话轮次**。材料来自两份已登记的公开规章和一份自制模拟费率表。新问法与条件组合独立编写，使用现有的资料和业务范围。人工复核仍待完成。[题集与出处](../experiments/airline_rag/pdf_policy_holdout.json)

案例涵盖条款、48 小时费率边界、不同舱位、跨轮补问、适用范围、错版本和无答案。每条需核对的证据绑定来源、版本、物理页码、块 ID 和原文片段。费率表中，同一个 PDF 块可以包含不同舱位的行，因此评分还核对行内原文。期望费率同时绑定办理类型、舱位、小时数和时段。

## 三路检索结果

三路使用相同的已审核文字、问题和活动版本门禁。全文提供三份资料的已审核片段，共 34 个片段、1,539 个正文字符。两条 BM25 路径采用同一汉字二元组分词、Okapi 计分、Top 3 和父页预算。命中后都带回相应物理页。续表路径在已选中费率行时补齐同版本表头和脚注，原始排名逐轮一致。原 τ²-Bench 固定 RAG 与全文对照继续作为该英文业务政策的独立基线。[PDF 检索实现](../experiments/airline_rag/pdf_policy_context.py) · [原业务政策基线](AIRLINE_A3_IMPLEMENTATION.md#5-固定-rag-与全文政策对照)

| 方法 | 需要答案的轮次中证据齐全 | 费率轮次中证据齐全 | 平均上下文字符数 |
|---|---:|---:|---:|
| 全文 | 13 / 13 | 6 / 6 | 1,539 |
| 固定 BM25 | 9 / 13 | 2 / 6 | 372 |
| BM25 加续表上下文 | 12 / 13 | 5 / 6 | 380 |

七个规章问答轮次在三路检索中都能找齐所需证据。续表候选补齐了三个费率轮次。剩余的 `PDF-08` 在请求商务舱、自愿退票、恰好 48 小时的条件下只命中脚注页，检索没有选中费率行。后续实验复验了这一缺口。[原对照报告](../evidence/airline-pdf-rag-20261126-final/report.json) · [逐题证据和缺项](../evidence/airline-pdf-rag-20261126-final/case_scores.json) · [脚注补行实验](AIRLINE_PDF_FOOTNOTE_EVALUATION.md)

两条明确请求不可用版本的题在三条路径均被拦截。另在临时目录登记一个内容相同、标签不同的非活动费率表版本，验证它无法进入普通检索，也无法通过显式请求该版本取回。四个无答案或范围外轮次在三条路径都取得了片段，答复端另外判断是否能给出适用结论。当前数值衡量证据覆盖和上下文大小，真实模型调用为 **0**，答复质量留待单独评测。

## 咨询入口回归

首次执行时，现有咨询按题集自动判定通过 **13 / 22 轮**。发现的错误包括用户指定未入库版本时仍摘录当前条文、自然时间补充未被识别、范围外费率缺少脚注、优先服务归错资料，以及真实航司费率问题缺少明确的适用边界。[修复前评测](../evidence/airline-pdf-rag-20261126-before/report.json)

修改后使用原输入与原标签复验，现有咨询入口的确定性答复 **22 / 22 轮通过**。旅客指定活动版本可以查询，指定不可用版本可以获得说明，历史引用仍可在原会话按已保存版本读回。旧 τ²-Bench 固定 RAG 的 16 条原题也全部通过排序和分数一致性复验。此处把首批已知问题作为回归用例，正式质量评价仍需后续人工复核和新增独立问题组。[修复后评测](../evidence/airline-pdf-rag-20261126-final/report.json)

真实 PostgreSQL 与 Chromium 回放通过 **21 项**，核对了错误版本不代答、优先服务查询、跨轮补问和第 3 页范围脚注。资料发布回归通过 **24 项**，复验了新旧会话各自的版本引用和原件权限。航空全量自动回归 **670 项通过**。[浏览器报告](../evidence/airline-postgres-pdf-20261126-rag-final/report.json) · [版本发布回归](../evidence/airline-postgres-pdf-publication-20261126-rag-final/report.json)

## 复现

从项目根目录执行。`prepare` 写入新目录，固定资料和源码摘要，保存输入与预期证据。`run` 先校验摘要，然后记录检索轨迹，最后读取预期证据并评分。

```sh
.venv-airline-agent/bin/python experiments/airline_rag/run_pdf_policy_holdout.py \
  prepare --output evidence/airline-pdf-rag-local

.venv-airline-agent/bin/python experiments/airline_rag/run_pdf_policy_holdout.py \
  run --output evidence/airline-pdf-rag-local
```

人工复核时，从 `inputs.json` 查看问题，从 `expectations.json` 查看页码、片段和拟定依据，从 `traces.json` 对照实际范围、证据与答复，再在独立副本记录裁定。建议优先核对 `PDF-08` 的缺行、`PDF-14` 和 `PDF-15` 的适用范围，以及 `PDF-19` 是否明确说明真实航司的具体费率无法由公开规章核定。
