# PDF 脚注命中后的费率行召回

本轮补的是费率表检索的一个缺口。查询命中第 3 页脚注时，第 1 页表头和第 2 页对应费率行可能没有进入上下文。新候选保留原 BM25 分词、打分、Top 3 和父页预算。只在同一活动版本的费率表已命中脚注、上下文还没有该表费率行、用户已经给出唯一舱位与完整适用条件时，补入对应行、表头和脚注。明示不适用、错版本和未齐备的条件由原有门禁处理。

检索候选通过共享的条件解析器读取用户原话和本轮会话字段。费率数字来自已登记原文行。实验轨迹分别记录 BM25 原始命中、补入的行及触发脚注。咨询入口沿用已有的票规路由和原文回读。

## 题集与标注复核

原题集的 **19 个案例、22 个轮次、37 个证据标注**已再次核对。35 条必需证据和 2 条允许引用都能在登记解析块唯一定位。复查了两份规章的物理页及自制费率表的三页原件。商务舱自愿退票在恰好 48 小时与 47.99 小时分别对应 5% 和 20%。范围脚注、旧版本限制及真实航司费率的来源边界与原标注一致。[原题集](../experiments/airline_rag/pdf_policy_holdout.json)

复核还发现评分中的两种误判。无引用的肯定答复需要有明确的未知或范围提示才能计为无答案。答复明确表示「无法确认是否为 60%」时，60% 是被核对的假设，评分与肯定宣称按 60% 扣款区分。专项测试覆盖了这两种情况。原题和预期标签保留，人工裁定待完成。[评分专项](../tests/test_airline_pdf_rag_footnote.py)

新题集包含 **16 个案例、14 个问题组和 18 个轮次**，同时覆盖规章、费率、跨轮补问、冲突舱位、错版本及范围外请求。题目与证据由独立任务在看不到检索输出的情况下编写。首轮比较中，旧续表和新候选均取齐 **6 / 10 个可答轮次**，现有咨询通过 **11 / 18 轮**。脚注阈值和旅客实际时间同时出现时，原解析器会混用两个数字或无法解析。保留这份首轮报告用于审查改动起因。[首轮报告](../evidence/airline-pdf-rag-20261126-footnote-first/report.json) · [新题集](../experiments/airline_rag/pdf_policy_footnote_holdout.json)

另冻结 **8 个新案例、7 个问题组**作为改动后的验证。包含 6 个需要计算模拟费率的事实题、1 个时段冲突和 1 个非自愿范围题。由独立任务按原件核对，共 25 个证据标注。[补充验证题集](../experiments/airline_rag/pdf_policy_footnote_transfer.json)

## 回归结果

补充验证题首次执行时，现有咨询通过 **0 / 8 轮**。例如，问题引用「B 段不足 48 小时」这条脚注，同时给出旅客自己的 49 小时。原解析器无法区分这些条件。修复后的解析器识别已登记的时段定义和脚注引用，用旅客的实际时间选列。只有引用规则时继续追问具体时间。若旅客明确声明的适用时段与给出的时间冲突，先补问。若两个舱位尚未确认，保留已知的操作和时间，只追问舱位。[补充题首轮报告](../evidence/airline-pdf-rag-20261127-footnote-transfer/report.json)

| 题集 | 旧续表候选证据齐全 | 补行候选证据齐全 | 确定性咨询回归 |
|---|---:|---:|---:|
| [原题](../evidence/airline-pdf-rag-20261127-original-final/report.json) | 12 / 13 | 13 / 13 | 22 / 22 |
| [第一批新题](../evidence/airline-pdf-rag-20261127-footnote-final/report.json) | 6 / 10 | 10 / 10 | 18 / 18 |
| [补充题](../evidence/airline-pdf-rag-20261127-transfer-final/report.json) | 2 / 6 | 6 / 6 | 8 / 8 |

在三组已知样本中补入了 **9 条**与标注匹配的费率行。遇到缺条件、错版本、范围外或无答案时，补行触发数为 **0**。两版候选的 BM25 排名和分数逐轮一致。原 τ²-Bench 固定 RAG 的 16 个基准也通过精确排序和分数一致性复验。修复过程中已使用两组新题定位问题，表中数据作为回归证据。真实模型调用为 **0**，人工语义裁定和新的外推评测仍待完成。

真实 PostgreSQL 与 Chromium 联合回放通过 **25 项**，核对了脚注规则与旅客时间分离、时段冲突补问、舱位澄清后沿用原条件及原件权限。航空全量自动回归 **677 项通过**。[浏览器报告](../evidence/airline-postgres-pdf-20261127-footnote-final/report.json)

用 [中文咨询入口](AIRLINE_POSTGRES_PDF.md#浏览器操作) 手测时，可直接粘贴以下问题。应读到 **49 小时属 A 段、模拟费率 10%**，并在第 1、2、3 页找到列头、费率行及适用脚注。

```text
查模拟费率：表上写着「时段 B：距离计划起飞不足 48 小时且尚未起飞」。我要办经济舱自愿改签，离计划起飞还有 49 小时，模拟费率是多少？
```

若旅客直接声明下方冲突条件，应先询问实际时间。随后答复「只剩 52 小时」可读到商务舱自愿退票的 **5%** 模拟费率。

```text
查模拟费率：商务舱自愿退票，起飞前 36 小时，时段 A。
```

## 复现

从项目根目录执行。新报告目录下的 manifest 绑定资料、代码、题目、标签和四条对照路径。需要重跑其他题集时，使用新的输出目录，并将 `--dataset transfer` 换成 `--dataset original` 或 `--dataset footnote`。

```sh
.venv-airline-agent/bin/python experiments/airline_rag/run_pdf_policy_holdout.py \
  prepare --dataset transfer --with-footnote-backfill \
  --output evidence/airline-pdf-rag-transfer-local

.venv-airline-agent/bin/python experiments/airline_rag/run_pdf_policy_holdout.py \
  run --output evidence/airline-pdf-rag-transfer-local
```
