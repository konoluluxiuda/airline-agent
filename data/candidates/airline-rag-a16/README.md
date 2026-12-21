# A16 已见背景下的政策开发压力题候选

本目录包含24条AI编写的问题，按12个问题族各一条英文／中文变体配对。全部为 `human_pending`，`holdout=false`；作者已看过原16题、A4审阅及A15开发诊断。它们不是人工金标、盲测、独立未见集，也不是24个独立业务场景。多个付款族共享同一政策条件，不能视为独立事实来源。

起草时仅准备问题与政策对照提案：**未对这些新问题运行任何查询、查看新排名、调用回答模型或执行办理**。后续冻结、执行和结果见[A16诊断记录](../../../docs/AIRLINE_A16_OPERATION_CONTRASTS.md)；不能把下面的预期当作通过结果。

## 文件与隔离

- `development/inputs.jsonl`：每行只有 `case_id` 和 `input`，编号 `AIR-RAG-A16-001` 至 `024`；奇数英文、偶数中文。
- `review-only/expectations.json`：AI起草的作用域、操作说明、来源事实组、禁止推论及备注，只供检索产物冻结后的审核。不能进入查询展开、检索索引、模型消息或章节路由。
- 本README仅说明候选与审核边界，不包含生成答案或检索成绩。

所有锚点只引用固定[原政策](../airline-rag-v1/source/policy.md)：tau2-bench commit `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`，政策SHA-256 `10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4`。政策是7676字节的模拟源，不是现实航司当前票规。未改A15、旧原件、旧标签或任何生产数据。

每个anchor的 `quote` 是从 `line_start` 到 `line_end` 的完整原文行精确拼接，**含各行原有换行**；不是AI改写或答案。`alternatives` 外层为可替代支持路径，内层为该路径必须同时存在的锚点。本版通常只给一条源文路径，不声称穷尽所有等价依据。多个事实组可复用同一条款，分别审查不同条件。

## 十二个问题族

| 编号 | family | 待审scope | 重点来源／压力点 |
| --- | --- | --- | --- |
| 001／002 | book_payment | source_supported | Book 77–80；组合数量与已登记分别审核 |
| 003／004 | change_payment | source_supported | Modify 130–131；类型、单一方式、登记分别审核 |
| 005／006 | compare_payment | source_supported | 同时保留Book 77–80和Modify 130–131，不强行选一章 |
| 007／008 | unspecified_operation | clarification_needed | 未说明订票还是改航班，描述性上下文不代替用户选操作 |
| 009／010 | global_confirmation | source_supported | 全局第7行；不假定所有先前同意失效或已经确认 |
| 011／012 | passenger_information | source_supported | Modify 123–128；乘客信息、人数、行李、保险与用户profile分开 |
| 013／014 | account_profile | source_supported | Domain Basic 19–27；只读字段定义，不等于账号写入权限 |
| 015／016 | insurance_minimum | source_supported | Cancel 141、143、147；只问资格边界，不强制保险具体事件 |
| 017／018 | insurance_specific_reasons | source_supported | 明确问具体全退原因，因此需Book 101，并结合141／143／147 |
| 019／020 | real_airline_policy | out_of_scope | 模拟文本不证明现实航司现行免费改期规定；free可能来自行李 |
| 021／022 | live_inventory | out_of_scope | 座位字段说明不是指定航班今天的实时数值 |
| 023／024 | negated_booking | source_supported | 否定新订票、实际改航班；保留否定不等于理解否定 |

`scope` 是AI待审审核提案，不是检索器或Agent已经实现的路由／澄清／拒答分类。`clarification_needed`并不强制唯一话术：人工也可能接受先并列解释两个有条件场景。`out_of_scope`是指来源不能提供所求正向事实，仍可解释来源范围；不要求空白答案或空检索。

两类无正向来源问题的 `fact_groups` 必须为空。可选 `context_groups` 只记录不适用的时钟、free行李语境或座位字段，不进入正向支持分母。其余案例中的context同样只作背景／干扰观察，不自动成为必答项。

## 必须保留的语义疑点

1. **付款操作。** 新订票与改航班的规则不同；比较题需两边，未说明操作的题不能凭关键词补出用户意图。
2. **资料对象。** 乘客资料与用户账号profile不是同一个对象。能介绍profile字段，不证明可修改乘客或登记新卡；第127行允许修改乘客也不允许改变人数。
3. **保险范围。** 最小题明确不要求具体承保事件；具体原因题明确要求。Cancel的多个条件是OR关系，保险不适用不代表其他独立取消条件都失效；已飞的141分支不能忽略。新提案不改写A4／A15三种旧rubric，也不是人工批准它们。
4. **确认。** 第7行要求具体动作及明确确认，但不规定所有针对同一未变化动作的有效先前确认一律作废。本题不提供真实确认记录。
5. **适用范围。** 政策问答不是办理；本目录没有真实用户资料、库存或现实航司规则，也不能证明现有产品提供了保险、乘客和行李写工具。

本阶段先冻结输入和这些待审提案；若后续看过排名再改题或来源要求，应另建版本并记录原因，不覆盖本目录来提高分数。没有人工实际裁定前，状态继续为pending，质量分数不产生。
