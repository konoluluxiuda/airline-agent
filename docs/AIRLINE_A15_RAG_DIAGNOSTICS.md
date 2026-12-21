# A15 中文词汇缺口与跨章节 RAG 诊断

本轮新增一个**离线候选查询适配器**：保留原中文问题，只对命中的中文术语追加政策中实际出现的英文词，再交给原BM25。正式 `PolicyIndex`、Agent、API、旧演示及固定RAG／全文对照没有切换到该候选。

正式[run2](../evidence/airline-a15-rag-diagnostics-20261117-run2/diagnostics.json)完成32条检索和32条待审诊断，三阶段只读重算通过。原16条BM25与A3冻结排名、分数和父章展开完全一致，8条英文问题的候选检索排名也保持原样。新增真实模型、embedding、重排及网络调用均为0。

## 1. 数据与本轮能证明什么

仍使用同一份tau2-bench模拟政策，固定commit为`c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`，政策SHA为`10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4`。资料为7676字符／UTF-8字节、6父章、13子块。没有添加真实航司票规、实时航班或客户数据。

问题还是原16条，实际只有8个中英配对族。作者已看过这些题、旧排名和A4审阅；**本轮不是盲测或独立未见验收**。冻结当前配置再运行，只能防止按本轮成绩反复改配置，不能消除已有开发集暴露。

原annotations、v1事实组、A4最小支持建议、全部人工模板都保持原样，状态仍是`human_pending`。本轮不生成回答，不评模型、Agent或办理质量，正式质量分数保持`null`。

## 2. 可复现的词汇缺口

原生产分词是NFKC／casefold后取Unicode `\w+`。连续中文是一整个字面词；中英文相邻时也可能粘成一个token。英文政策没有对应中文词，BM25无法凭语义建立关系。

原中文8题只有002得到候选，主要共享词是`basic`，不能称为中文理解。其余6条有拟定政策依据的中文题没有候选；016无候选也不能证明检索器识别了“真实航司／实时库存不可回答”。

本轮每条检索记录保留：原始输入、实际查询、原token、命中的中文别名、新增英文词、未映射中文片段、与语料词表的交集、各子块实际共享词、章节排名、原文位置、父章展开字符数和省略状态。可以区分“没有共同词”“排序变化”与“父章顺带带回其他条款”，而不把非空检索当作正确答案。

## 3. 候选查询适配器

| 文件 | 职责 |
|---|---|
| [bilingual_query.py](../experiments/airline_rag/bilingual_query.py) | 标准库纯函数式适配器，不读取文件，只接收显式词典、政策正文和查询 |
| [bilingual_glossary_v0.json](../experiments/airline_rag/bilingual_glossary_v0.json) | 冻结38个通用概念及AI起草的待审中文别名 |
| [run_a15_diagnostics.py](../experiments/airline_rag/run_a15_diagnostics.py) | 独立retrieve／diagnose／check三阶段运行器 |
| [test_airline_rag_a15.py](../tests/test_airline_rag_a15.py) | 查询边界、原词锚点、阶段隔离、产物绑定与空指标测试 |

例如“改航班、旅行券、信用卡、付款、退款”分别追加`change flights`、`travel certificate`、`credit card`、`payment`、`refund`等查询词。**不追加**用户没表达的答案条件，例如保险不能自动扩成健康／天气，付款不能自动扩成单一方式／已登记。

每个英文短语必须以完整英文词边界出现在固定policy中；输出首个原文位置、行号、UTF-8字节区间及出现次数，见[词汇来源锚点](../evidence/airline-a15-rag-diagnostics-20261117-run2/glossary-source-anchors.json)。这只证明英文词的字面来源；中文别名由AI编写，英文政策本身不提供中文翻译，不能称为已批准的翻译词典。

匹配规则是从左到右、最长非重叠中文别名；重复英文词只追加一次，原始输入逐字保留在查询前缀中。查询长度上限1024字符、展开后2048字符、最多64个新增词；超限拒绝，不静默删条件。匹配位置明确属于**NFKC／casefold后查询的字符位置**，不是原始用户文本位置或政策原文锚点。未映射片段单独返回，不声称整句已翻译。

英文题没有中文别名命中时，原查询原样送入检索器。两组仍使用相同BM25参数`k1=1.2,b=0.75`、相同13子块正文、top‑3、相同6000字符父章预算，不增加标题索引、不调整权重、不按case或family路由章节。

[配置冻结记录](../evidence/airline-a15-rag-diagnostics-20261117/candidate-freeze.json)在本轮候选排名执行前产生；看过结果后没有调整38项词典或适配器。适配器不接case_id、配对英文问题、family、拟答案或评分锚点。它运行时不读标签，但作者对开发题的已有了解仍须披露。

## 4. 三种待审支持口径分别报告

以下只统计**展开后的父上下文能否完整包含待审支持**，不称Recall、准确率、回答正确或泛化收益。8条中文中7条有拟定正向政策依据；无答案016不进入这7条的分母。

| 已见中文开发诊断 | 原BM25 | 术语展开＋同BM25 |
|---|---:|---:|
| 非空候选，包含无答案题／8 | 1 | 8 |
| 旧annotations全部拟定锚点可得／7 | 1 | 6 |
| v1全部拟定必要事实组可得／7 | 1 | 6 |
| A4最小支持建议可得／7 | 1 | 7 |

三份规则都是AI建议且尚未人工裁定，不能挑数值最高的一列称为通过率。英文对照的父章可得性仍是旧锚点6／7、v1事实组6／7、A4最小支持7／7，没有变化。

诊断分别保留原始子块、展开父章和完整政策三个上下文口径。全文为完整7676字符，只作为输入范围参照，**不受6000字符检索展开预算约束，也不是额外排名算法**。没有生成或模型tokenizer调用，token、费用和回答质量不估算。

## 5. 尚未解决的业务风险

### 付款：包含正确条款，不代表首位章节正确

007英文原BM25首个子块仍来自`Book flight`，同时父上下文包含`Modify flight`第131行。候选不会改变英文输入，不能宣称修复这个问题。008中文候选首章是`Domain Basic`，随后包含Modify和Book，总父上下文4642字符。

改航班的单一付款方式约束与新订票的组合付款数量不同。两套规则同时出现时，生成阶段仍可能误用；取回第131行不等于模型一定选对。当前不按“预订／付款”硬过滤Book或Modify，否则会误删操作比较题或全局确认条款。

### 保险：先明确回答范围，再判断是否缺必要章节

013英文及014中文候选展开Cancel、Modify和Refunds章，共3523字符，包含第141／143／147行，可以满足A4提议的最小解释：保险不是任意理由取消的无条件许可，已飞需转人工，其他独立取消条件不能被忽略。

它们仍缺Book第101行的健康／天气及保险全退说明。因此旧锚点和v1事实组仍显示不齐。若回答主动展开这些具体承保与退款例子，必须补取对应原文；若只作上述最小解释，是否必需第101行仍待人工裁定。**不能把“缺101”直接定为所有答案错误，也不能因为最小支持齐就允许编造具体承保说明。**

本轮32条检索最大父上下文4642字符，没有任何父章因6000预算被省略。这里的跨章缺失来自top‑3候选没有选中Book，不是父章截断。

### 无答案：词汇命中会增加不适用证据

016从空检索变成Book、Modify两章，追加词包括`free change flights seats`。其中`free`在政策的首个语境是免费托运行李额度，不是现实航司免费改签；`seats`也不是CA1234实时余座。

015／016所有正向支持口径保持`null`，不参与有依据问题的分母。当前没有生成错误答复，但这个结果说明词汇覆盖改善不能替代来源适用性、时效或拒答判断。保留原否定词也不等于BM25理解了否定、例外或上下文。

## 6. 两阶段隔离与复现

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python experiments/airline_rag/run_a15_diagnostics.py \
  retrieve --output evidence/airline-a15-rag-NEW
.venv-airline-agent/bin/python experiments/airline_rag/run_a15_diagnostics.py \
  diagnose --output evidence/airline-a15-rag-NEW
.venv-airline-agent/bin/python experiments/airline_rag/run_a15_diagnostics.py \
  check --output evidence/airline-a15-rag-NEW
```

`retrieve`仅打开显式公有原文／语料、16条原输入、词典和代码；把32行检索、词汇来源锚点、源码快照与execution manifest冻结之后，`diagnose`才允许读取review-only。`check`重新执行并逐字核对，不改写结果文件。任何代码／词典／语料／检索／来源锚点或诊断摘要漂移都会拒绝；已有输出不覆盖。

| 尝试 | 保留结果 |
|---|---|
| [run1](../evidence/airline-a15-rag-diagnostics-20261117-run1/attempt-status.json) | 已完成32行检索。审查发现无答案题事实组非空但来源方案全空的诊断分支问题，未执行diagnose；保留原源码、清单及检索，不手补旧绑定。 |
| [run2](../evidence/airline-a15-rag-diagnostics-20261117-run2/diagnostics.json) | 修复空来源组返回null、部分未定组不计成完整成功后，新目录重跑retrieve／diagnose／check全部通过。词典和候选查询逻辑没有改动。 |

新增14项边界测试覆盖最长别名、NFKC位置、原文／否定保留、长度与词项上限、英文原词定位、查询只读、case_id与顺序无关、阶段／配置／产物绑定、只读重算、替代证据all-of／any-of及无答案非空事实组。它们是实现测试，不能作为新增用户场景或人工标签。

完整航空回归**565项通过、0跳过，53.103秒**，包含新增14项边界测试，见[完整日志](../evidence/airline-a15-rag-diagnostics-20261117/full-airline-tests.log)。36个测试模块均绑定源码摘要；[独立复核](../evidence/airline-a15-rag-diagnostics-20261117/independent-review.md)和[人工审核队列](../evidence/airline-a15-rag-diagnostics-20261117/reviewer-queue.md)在[阶段证据目录](../evidence/airline-a15-rag-diagnostics-20261117/)记录。旧基线、原问题、政策及标签保持不变；没有新依赖、模型下载、数据库／应用服务或真实模型请求。

## 7. 当前取舍与后续

候选继续保持离线，不将开发诊断写成正式效果，也不改变A3／A12的检索版本和演示。下一步先补新订票、改航班、同时比较两种操作、未说明操作及来源不适用的对抗查询，按问题族隔离并冻结，再判断是否在全新实例显式接入候选。

人工审核需先裁定任务范围和必要／替代依据，再查看排名；新审核结果写副本，不能由AI自动提升旧标签。真实模型证据仍只有此前有界试跑，原8次额度已耗尽；额外真实生成或语义模型试验需要独立范围和预算，不包含在本轮。
