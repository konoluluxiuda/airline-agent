# 先核数据，再决定业务方向

2026-11-14（Asia/Shanghai）。用户明确排除电商，要求先审查可用数据。本轮仅做候选数据调查、少量公开文件获取与静态解析；没有确定新业务、迁移底座、启动服务、运行上游程序或调用模型。

后续范围细化见[航空初步方案](AIRLINE_CHANGE_PRELIMINARY_PLAN.md)和[合同送审初步方案](CONTRACT_REVIEW_PRELIMINARY_PLAN.md)：航空域级数据较齐，但严格“单程、单航段、非 basic 改签”的原任务为 0，212 条符合订单形状的记录不是已标注题集。15/16 等原 train/test 还存在近重复。因此下文数据初筛不能解释成航空窄范围已具备完整测试条件；具体建议以两份方案的范围与门槛为准。

## 判断标准

候选需要分别回答：原始数据是否实际可取、来源及许可是什么、包含哪些业务事实、有没有配套规则和标注、能评什么结果，以及还要自建多少任务。真实业务文档不等于真实业务办理轨迹，公开模拟订单也不等于真实企业客户记录。

本轮读取官方发布页、官方仓库与数据卡。对三个主要候选固定 commit，保存实际文件并核对摘要；共 27 个获取目标，26 个成功，保存 11,513,895 字节（约 11 MiB）。没有下载整套 benchmark、模型或镜像。一次工业维修数据元信息请求未成功，不能据此声称该数据源永久不可用。

原件位于 `reference/data-first-audit-20261114/`；[获取清单](../evidence/data-first-audit-20261114/capture-manifest.json)记录 URL、commit、大小、SHA256 和失败情况；[最终静态检查](../evidence/data-first-audit-20261114/verification-v2.json)记录解析结果。原题集、默认知识库、候选知识库均未变更；现有镜像清单覆盖的 115 个运行源码摘要保持一致。

## 三个具备实物数据的候选

| 方向 | 实际取到并解析的材料 | 来源性质、许可 | 当前结论 |
|---|---|---|---|
| 合同条款核验与人工复核 | CUAD 完整标注 CSV：510 行、83 列、41 类条款；一份 26,346 字节服务合同及其唯一对应标注 | 发布方说明合同来自 SEC EDGAR；数据 CC BY 4.0，底层合同权利另有免责声明；英文 | 文档和字段金标可用，适合继续核验；业务审查清单、补件与审批任务尚缺。 |
| 企业预算异常复核 | TheAgentCompany 的预算/实际两张 XLSX，各 420 行；任务说明、原评分代码 | 模拟公司数据，仓库 MIT；不是实际客户财务账 | 文件可用且轻量，但只有一个配对表格任务；规则矛盾须先解决，暂不足以单独支撑完整项目。 |
| 航空客票改签/取消办理 | τ-bench 航空域：政策、50 题、train/test、工具、完整 DB | 公开模拟业务环境，仓库 MIT；非真实航司旅客记录 | 任务与状态最完整，可继续做办理契约核验；不能照搬未完成交易细节或直接运行模型评测。 |

这些是进入后续核验的候选，不是已经选定的实现。

## CUAD：合同条款核验

来源：[官方页](https://www.atticusprojectai.org/cuad/)、[数据发布目录](https://huggingface.co/datasets/theatticusproject/cuad)、[QA 数据说明与许可](https://huggingface.co/datasets/theatticusproject/cuad-qa)。固定数据 commit 为 `a3c393f5d103fd0c516374e4fdff676c8176dcb1`，说明文件为 `6d9a118fb629814c4384a1e63cfc84f5c01894b3`。

### 已核实

- 实际解析 `master_clauses.csv` 的 510 行，不是仅引用主页数字。83 列为文件名与 41 类条款的原文/答案字段对；有一个答案列的连字符后带空格，解析时已统一处理。
- 下载 `ABILITYINC_06_15_2020-EX-4.25-SERVICES AGREEMENT` 的完整 TXT，按文件名精确匹配唯一 CSV 行；该样本 9 类非空、16 个原文 span，经空白归一化后均能在合同找到。
- [样本原文](../reference/data-first-audit-20261114/cuad/contract.txt)与[审核专用标注行](../evidence/data-first-audit-20261114/cuad-review-only-matched-row.json)分开保存。标注行只能给评分/人工审核，不能当作待测模型输入。
- 发布方提供专家标注及来源说明。数据卡声明 CC BY 4.0，同时明确不担保底层合同的许可状态；合同还可能有删节、表格丢失和 PDF 转文本文字误差。

### 可以评什么，还缺什么

可评合同条款的定位、抽取、对应原文及缺失字段识别；单份样本定位成功不等于 510 份合同全部完成验证。没有审批结论、公司风险偏好、补件记录或 Agent 工具轨迹，不能拿条款标注评“法律合规率”或“企业审批准确率”。

可以考虑“供应商合同条款核验与人工复核”：模型选择需要查的条款、回读原文、核对明确清单、缺材料时提问并形成待审核报告。企业审查规则、任务输入和审批状态须另建，明确标为合成/改编；条款事实则保留原始来源。需设置固定抽取/RAG 对照，检验多轮决策是否有额外价值。

下一轮应按合同类型和条款难度抽检一批完整原文及其标注、统计空值/删节/超长文本，核对官方分组；开发与验收按完整合同及近重复来源划分，不能把同合同不同条款拆到两组。当前是英文资料，中文改写要保留原文对照并另行审核。

## TheAgentCompany：预算异常复核

来源：[官方项目](https://github.com/TheAgentCompany/TheAgentCompany)、[预算任务目录](https://github.com/TheAgentCompany/TheAgentCompany/tree/main/workspaces/tasks/finance-budget-variance)。固定 commit：`98b68ef82a47690c316f42fddb05baafaab56851`。

### 已核实

- 两张 XLSX 共约 27 KiB，实际是可解析 ZIP/XML，不是空文件或 Git LFS 指针；只读取存储单元格，没有运行公式、宏或上游脚本。
- 各 420 行，均覆盖 5 部门 × 7 费用类别 × 12 个月。部门/类别/月键唯一，两表键完全匹配，预算没有零值。
- 独立按原评分器的原始算法计算，`abs(四舍五入后的偏差百分比)>10` 且 `abs(金额偏差)>5000` 得到 8 个标记；这是静态算术结果，不是 Agent 测试成绩。
- [任务说明](../reference/data-first-audit-20261114/tac/workspaces/tasks/finance-budget-variance/task.md)要求识别并调整季节变化，但[评分源码](../reference/data-first-audit-20261114/tac/workspaces/tasks/finance-budget-variance/evaluator.py)没有实现季节调整，还要求结果严格按原顺序排列。这些会影响正确性标准。

### 可以评什么，还缺什么

能核验表格读取、差额计算、阈值判断与报告字段。420 行不是 420 道独立 Agent 任务；正确计算本身也不证明需要 Agent。原提交/评分依赖 ownCloud，完整模拟公司还含多个重服务，不宜为这个切片部署整套环境。

如果继续，应先形成无歧义的规则，再寻找多个期间、部门与政策版本的独立案例。询问政策缺失、选择查账证据、追查异常说明及人工确认可以成为 Agent 任务，但目前没有这些配套原始材料。不能把新建制度或解释当成上游真实记录。

## τ-bench：航空改签/取消办理

来源：[当前官方仓库](https://github.com/sierra-research/tau2-bench)、[航空数据](https://github.com/sierra-research/tau2-bench/tree/main/data/tau2/domains/airline)、[评测说明](https://github.com/sierra-research/tau2-bench/blob/main/docs/evaluation.md)。仓库路径仍为 tau2-bench，本次固定主线 `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4` 的 README 标为 τ-bench 2.0；不依据旧仓库跳转文字推断当前版本名称。

### 已核实

- 完整解析 50 道任务和约 6.72 MiB DB：300 条航班、500 个模拟用户、2,000 笔预订。
- train 30、test 20，ID 无重叠，合并覆盖全部 50 题。预订到用户、用户到预订的简单引用检查均无孤立引用；未检查全部航段、座位、金额等语义关系。
- 142 个参考 action 涵盖 10 类操作，名称均能在工具源码找到；7 题无参考 action，所有题配置均为 DB/COMMUNICATE。参考轨迹用于生成目标 DB 终态，不要求 Agent 逐步照抄。
- 这 7 题的 communicate_info 也为空；虽然有 nl_assertions，却未将 NL_ASSERTION 纳入 reward_basis。因此“不写数据库”可能满足现有评分，不能据总分认定拒绝理由或澄清正确。需要另设回复内容、确认记录和未写入检查，不把它们简单称作坏题。
- 存在业务政策、用户情景与写操作。工具源码仍明示取消没有回收座位、改签没有同步更新余座；政策文本要求确认，写工具却没有可信宿主确认票据。权限和审批不能只靠 prompt。

### 可以评什么，还缺什么

可以设计“查预订→补齐条件→查询可选航班/政策→形成变更方案→确认→本地事务”的办理切片。原业务政策是 benchmark 规则，不是任意现实航司的条款。现有宿主的审批、幂等、事务及未知派发控制可用于补足，但本轮没有进行这种适配。

原 benchmark 的 Agent、用户模拟器及语义评分可能分别调用模型；本轮均未运行。公开 test 不是未见的企业验收集，也可能存在预训练污染。若改为人工审核或确定性字段检查，需标为自建评测，不冒称复现官方总分。独立任务仍须明确数据隔离与事实金标。

## 本轮暂缓的其他来源

| 来源 | 实际证据与暂缓原因 |
|---|---|
| WorkArena 入职/资产/费用任务 | 官方有制度、任务生成与校验，Apache-2.0；原环境需要获批 ServiceNow 实例与登录。未取得可直接独立恢复的本地业务数据库。[实例申请](https://huggingface.co/datasets/ServiceNow/WorkArena-Instances) |
| CRMArena / Pro | 有任务、schema、工具，CC BY-NC 4.0；连接 Salesforce，未核到独立完整实体 DB，部分任务主要按回答评分。不能据任务名称认定审批事务已实现。[官方仓库](https://github.com/SalesforceAIResearch/CRMArena) |
| COMPASS 酒店/出行规划 | 官方 README 提及 SQLite，但本次查看酒店/航班文件均为 0 Bytes，另一 DB 路径 404；不能依据 README 把 DB 算作已取得。[官方仓库](https://github.com/sunnytqin/compass) |
| MAUD 并购协议 | 有公开合同和专家标签，但多数任务为给定条款后的选择题，包含编辑反事实样本；全文常超过当前 256,000 字节导入上限。标注映射和 Agent 任务仍缺，作为合同方向后续补充。[官方数据](https://huggingface.co/datasets/theatticusproject/maud) |
| PFL-DocVQA 发票 | 有原作者公开说明，但原数据下载需注册，本次未取得文件且数据许可未核实；发票 QA 不包含费用制度、报销审核结论。[原作者仓库](https://github.com/rubenpt91/PFL-DocVQA-Competition) |
| SF311 公共设施报修 | 已实际取到 PDDL 元信息及 100 条最新记录的非地址/非图片字段，全部有派单部门，57 条有 service_details；样本是结构化分类/状态，不保证是完整用户叙述，且没有审定的 Agent 任务、办理制度及结案正确性金标。适合继续研究，不宜直接称完整业务数据闭环。[政府目录与许可](https://catalog.data.gov/dataset/311-cases) |
| Nestor 工业维修记录 | NIST 有公开介绍和加载器，但原数据元信息本次网络请求未成功，NIST 软件许可也不能自动覆盖第三方维修数据。未固定数据授权与样本前不推荐实施。[NIST 页面](https://www.nist.gov/services-resources/software/nestor) |

## 下一步及停止条件

按数据成熟度，合同条款核验与航空办理值得继续；预算异常复核保持备选。前者有真实文档/专家字段标注，后者有完整模拟任务/状态，但两者都还不是已获验证的企业产品。是否常见、求职差异和个人领域兴趣，放在数据门槛之后比较，不用“冷门”替代可行性。

下一轮优先对 CUAD 再抽 10 份不同类型/长度的合同，核对原文和标注、删节与不连续片段、官方合同级分组；先选 5—8 类客观条款形成小型审核包。航空作为备选，手工核对完整办理任务的初始状态、政策时钟、参考参数与终态，并补宿主确认和拒绝解释检查。

审核包需要明确输入事实、允许读取的数据、业务规则、正确结果、不可做的动作，以及哪些部分来自上游/哪些需新建。先检查固定流程能否完成、Agent 是否有必要；资料或金标补不齐则淘汰，不先造整套系统再找数据。

第一项目保持冻结，第二项目现有状态、密钥、端口、知识库和底座均未切换。真实模型调用 0、未安装依赖、未推送或发布。

## 核验范围与复核入口

[capture.py](../evidence/data-first-audit-20261114/capture.py)是有界读取器，固定来源并记录 HTTP/摘要；[verify.py](../evidence/data-first-audit-20261114/verify.py)仅用标准库解析 JSON/CSV/XLSX/XML 和源码 AST，不执行上游代码。复核已有原件可指定全新输出文件：

```sh
python evidence/data-first-audit-20261114/verify.py --output evidence/data-first-audit-20261114/verification-NEW.json
```

本轮首次遇到 CSV 空字段解析失败，随后又修正一个带空格的答案列名和 SF311 范围说明；原首次报告保留但已由 v2 取代。[修正记录](../evidence/data-first-audit-20261114/verification-notes.json)。`static_checks_passed`只表示本地文件摘要、结构及列出的静态核验完成，不意味着业务语义、许可全部问题或 Agent 效果已验收。
