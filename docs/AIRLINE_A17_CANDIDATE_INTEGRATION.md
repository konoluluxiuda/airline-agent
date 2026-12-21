# A17 显式候选检索接入与 Agent 证据回读

本轮在独立入口中接入 A15 冻结词典，保留可选的原始BM25路径。正式A3／A12入口、既有演示、固定RAG／全文对照与原预算不变。接入范围是**本地工程替身通过实际LangChain／LangGraph执行检索、接收反馈、回读已见原文和交付机制记录**，不是新增真实模型效果或办理成功证据。

## 1. 入口和模式

新入口为 [airline_candidate_web.py](../scripts/airline_candidate_web.py)，只接受全新 `runtime/airline-a17-*` 目录。两个模式均需在初始化和启动命令里明确指定：

| query profile | 查询处理 | 用途 |
|---|---|---|
| `raw_bm25` | 原问题直接交给原PolicyIndex | 在相同回读替身下关闭词汇候选，核对原检索路径 |
| `bilingual_glossary_v0` | 原问题逐字保留，只追加冻结别名命中的英文原词，再交给同PolicyIndex | 独立实例中的显式候选机制验证 |

配置固定在实例的 `candidate-agent-state.json` 中，包含实例、workspace、原索引和词典／适配器摘要。用另一模式启动同目录会在监听和恢复账本前拒绝。关闭候选时另建raw实例；这不是重置同一申请预算的途径。工具参数、HTTP检索参数和页面没有模式切换权限。

两个模式使用同一份7676字符模拟政策、13子块、top‑3和6000字符父章预算。原文、evidence ID、字符／UTF-8字节／行号及政策版本保持原样。底层 `retriever` 仍描述原BM25算法，外层 `candidate_pipeline`、能力接口和页面明确披露实际查询模式，不能只凭底层名称把候选说成未展开的原检索。

## 2. 代码分层与来源

| 新文件 | 职责 |
|---|---|
| [candidate_policy.py](../src/support_workbench/airline/candidate_policy.py) | 组合原PolicyIndex，验证固定词典与纯适配器，附加可回溯查询记录 |
| [candidate_runtime.py](../src/support_workbench/airline/candidate_runtime.py) | 继承原宿主预算／权限／交付约束，增加模式说明与已保存轨迹校验 |
| [airline_candidate_web.py](../scripts/airline_candidate_web.py) | 独立初始化／只读检查／启动，绑定模式和新凭据、数据库、端口 |
| [验证页面](../web/airline-candidate/index.html) | 披露模式、本人订单、申请、手工检索回读、替身运行与持久预算 |
| [airline_candidate_replay.py](../scripts/airline_candidate_replay.py) | 全新实例的实际CLI／HTTP／浏览器回放与清理 |

词典仍为38概念版本，SHA为 `cdc7eb93bd1704be0ad887c9f0d74650ac047ad3ed8b61a4177a0cc6976f3eb1`；适配器SHA为 `0e46abad75ccba9dd4dbfdf4c3e58507f71549f295d10de43f3f47d225cef846`。没有按A16排名改词、注入答案条件或按case／family过滤章节。运行模块不导入旧实验runner，不读取题目、待审预期或评分文件；它读取的查询来自当前已授权申请。

加载时先验证适配器文件的精确摘要，再从这些已验证字节构造纯适配器，避免使用未核实的旧模块缓存。搜索、原文回读和能力读取继续核对配置摘要。raw输入上限2048字符，候选原输入上限1024字符、展开上限2048字符；超限拒绝或由替身明确请求缩短，不静默截断，不自动退回另一模式。

## 3. 实际反馈链和预算

```mermaid
sequenceDiagram
    participant H as 宿主与持久账本
    participant G as 实际图／本地替身
    participant P as 模式包装与原索引
    H->>H: 预占工具额度，读取绑定订单
    H->>G: 原申请、订单反馈、模式说明
    G->>H: search_policy（原保存问题）
    H->>P: 原查询或冻结词汇展开
    P-->>G: 实际候选、来源、原问题与展开记录
    G->>H: read_policy（首个已交付父块ID）
    H->>P: 校验已见ID并回读原文
    P-->>G: 完整canonical原文与位置
    G-->>H: 机制answer，不作政策适用判断
    H->>H: 校验模式、证据、预算与当前权限后交付
```

正常有命中链为 **3次替身模型决策／3次工具派发**，工具包含宿主计数的订单准备、政策检索和原文回读。raw中文空检索则通常为2／2，交付 `needs_info`。这里的 `completed` 只代表替身机制运行结束，不代表问题已正确回答、行程已批准或订单已办理。

首个父章由固定替身策略选择，只验证“反馈中的ID确实成为下一次行动参数”。它不理解政策、操作、否定或承保条件，不证明自主规划或最优章节选择。检索非空也不会使替身进入报价或提交。

图仍收到原五个受限工具定义，其中包括 `search_flights` 和 `quote_change`；本轮是固定 `PolicyReadbackFixture` 只选择政策链，没有把宿主改成仅开放三个只读工具。未来真实模型接入不能直接从本轮结果推断其行动范围与行为。

原每run最多4次模型／6次工具、申请累计12／18、60秒deadline及未知派发不重放继续由原宿主持久控制。若把回读再接入“查航班→报价→交付”，会涉及更多决策轮数，本轮没有提高上限来隐藏该成本。真实模型链或新的预算方案需另定范围；原8／8真实调用账本保持用尽，未读取旧密钥或重建账本。

交付时会从已保存工具反馈重新核对查询模式、展开记录、实际检索和canonical原文；这属于确定性的宿主验证，可能重算索引，不是新的Agent模型调用或工具派发。应按持久派发账本统计模型／工具数，不能把本地校验重算与一次模型行动混为一谈。

## 4. 权限、状态与交付

继续复用原身份、订单归属、申请修订、已见证据、确认和提交门禁。当前申请之外、另一旅客、旧修订或未见证据ID不能通过手工回读；手工已见缓存不会自动变成图内已见记录。页面只提供机制验证操作；共享API仍继承原有确定性业务与确认权限，不能宣称整个服务不存在业务写接口。

检索与回读结果进入持久转录，模式说明同时进入系统消息和交付投影。已保存的answer也须复核实际反馈链；配置变化、轨迹不符或原文漂移时阻断旧内容交付，不能拿新模式重新解释旧记录。失联、取消、新修订和撤权仍遵循原宿主逻辑。

新入口是SQLite、本机单HTTP进程、最多两个本地任务的独立机制验证实例。没有将候选接入PG Worker、增加图checkpointer或验证多机容错。第一项目及旧航空状态、密钥和端口不复用。

## 5. 已知限制仍保留

[A16](AIRLINE_A16_OPERATION_CONTRASTS.md)的24题仍为已暴露背景下的AI待审开发压力题。英文011旅客信息题仍可能缺Modify，英文007未说明操作题仍可能只取回一种付款语境，否定新订票仍可能首位Book；现实航司和实时库存问题也会非空。

本轮不加入操作分类器、拒答器、章节路由或新语料。即使替身成功回读了首章，以上缺口也没有因此解决。引用校验与授权门禁不能替代语义质量验收；不把fixture、多个Worker、固定RAG或非空检索写成自主Agent效果。

## 6. 实测与复核

正式 [run1报告](../evidence/airline-a17-candidate-20261117-run1/report.json) **25项实际CLI／HTTP／浏览器检查通过**。两个全新实例分别初始化完整公开模拟源：500个profile、2000笔预订、9000个航班日期实例、5个成员及1份政策。状态、workspace和新凭据独立，不复制旧演示状态。

共执行8条实际图运行（6条HTTP、2条真实浏览器表单），累计22次**模型替身**回调、22次工具派发，包含8次订单准备。6条有父章的链为3／3，两条raw中文空检索链为 `needs_info`、2／2。它们不是8条人工业务验收或真实模型样本。

| 机制 | 直接执行得到的证据 |
|---|---|
| 显式模式 | 能力接口、初始化marker和页面均披露同一profile；用另一profile启动原目录退出2，marker与数据库不变 |
| 查询与原文 | 示例英文在两个profile下的排名、分数和父上下文不变；中文raw空／候选非空仅作为机制差异 |
| 工具反馈 | 实际转录含计数的订单准备、原保存问题检索、从反馈取首父章ID回读，以及接收回读后的最终answer |
| 已见证据与权限 | 未知ID、另一旅客／角色、旧修订拒绝；进程重启后手工需重新检索，图内证据与canonical原文一致 |
| 账本与修订 | API真重启后原run、deadline、dispatch和整个账本摘要不变；同键返回原run；修订2累计6／6，旧结果隐去 |
| 业务效果 | 八类保护实体及members／operations共10组摘要前后一致；无quote、confirmation、receipt或办理提交 |
| 页面 | 两个实例均实际连接、选择订单、建申请、手工检索与回读、单击启动；各只产生1次启动POST，0页面错误、0外部请求 |
| 清理 | 两个回放API进程与私有状态已清理，18217／18218实测可重新绑定；本节末的独立演示另外保留 |

浏览器截图前令牌输入框已清空，localStorage／sessionStorage均为空；产物不包含新令牌、凭据原件或私有状态副本。可查看[候选页面截图](../evidence/airline-a17-candidate-20261117-run1/ui-bilingual_glossary_v0.png)、[原始模式截图](../evidence/airline-a17-candidate-20261117-run1/ui-raw_bm25.png)、[实际转录](../evidence/airline-a17-candidate-20261117-run1/graph-runs.json)与[重启账本核对](../evidence/airline-a17-candidate-20261117-run1/restart-budget.json)。

执行前冻结28份实现／测试／公开输入绑定；回放自身绑定26份源码／资料。预审发现回放脚本在初始化失败时过早认领清理目录的问题，正式执行前已修为“成功初始化且新marker／凭据元数据一致才认领，并核对目录inode后清理”；run1没有失败后覆盖或追改绑定。

新增17项边界测试，完整航空回归 **592项通过、0跳过，60.394秒**，39个测试模块绑定不变，见[完整回归](../evidence/airline-a17-candidate-20261117/full-airline-tests.json)。其中覆盖原查询／旧候选结果一致性、不读取review或私有运行资料、冻结漂移、真实图反馈、越权回读、累计预算、旧结果篡改以及新实例启动门禁。独立实现／产物复核见[评审记录](../evidence/airline-a17-candidate-20261117/independent-review.md)。

本轮真实模型、embedding、reranker和外部网络调用均为0，没有下载或安装。原生产源码、旧页面、样本、标签与A15／A16证据等371个保护文件核验不变；候选仅在新A17入口可显式使用，旧A3／A12默认没有切换。全部人工标签继续 `human_pending`，模型与回答质量分数仍为 `null`。

另保留一个候选演示：**<http://127.0.0.1:18219>**，私有状态在 `runtime/airline-a17-demo-20261117`，模式为 `bilingual_glossary_v0`，没有运行真实模型。它与已清理的两个回放实例分开，见[演示记录](../evidence/airline-a17-candidate-20261117/demo-instance.json)。

## 7. 本地运行

使用已准备的 `.venv-airline-agent`，不安装依赖或下载模型；以下目录名均须全新。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --query-profile bilingual_glossary_v0 --state runtime/airline-a17-candidate-NEW --init
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --query-profile bilingual_glossary_v0 --state runtime/airline-a17-candidate-NEW --check
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --query-profile bilingual_glossary_v0 --state runtime/airline-a17-candidate-NEW --port 18219
```

访问新端口页面，从该实例的私有 `credentials.json` 取对应账户令牌。凭据不写入评测产物、页面存储或日志。连接 `traveler-charge`，选择本人订单并创建验证申请，可先手工检索／回读，再启动本地替身查看实际转录。

关闭候选时，把上述命令的模式改为 `raw_bm25`、目录改为另一个全新 `runtime/airline-a17-raw-NEW`，并使用另一空闲端口。不要对已有目录重复初始化，也不要为了续跑复制或重置旧账本。原A3演示继续使用原入口及原状态。
