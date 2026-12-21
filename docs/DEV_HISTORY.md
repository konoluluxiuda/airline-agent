> 归档说明：以下为首页改版前的 README 原文，保留 A1–A18 演进记录，文中相对路径仍以仓库根目录为准。
# 航空行程选择与售后办理 Agent 工作台

第一次学习本项目，从[航空项目实战课](docs/airline-course/README.md)开始。教程从一笔两人订单讲到工具循环、PDF 引用、分角色办理和故障恢复，附可运行的小实验与判读示例。

HAT 班表和模拟票价来自公开 τ²-Bench 快照。旅客还可查看[美国 BTS 历史航班样本](data/airline-reference/README.md)及独立的[地区票规咨询](docs/AIRLINE_POSTGRES_USER_MANUAL.md#2-查询票规回读-pdf-与补问)。

在项目根目录执行 `.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py`，在终端按隐藏提示输入 DeepSeek 密钥。工作台默认启动真实 Agent，选航、条件协商和退改比较可能计费。终端显示 `live_aftersales` 和 `ready` 后打开输出的网址。需要离线演示时，在命令末尾加 `--offline`。终端会显示 `local_fixture`，无需密钥。[启动与模式说明](docs/AIRLINE_POSTGRES_USER_MANUAL.md#启动工作台)

当前求职入口是 [航空售后 Agent 工作台求职交付](docs/AIRLINE_INTERVIEW_DELIVERY.md)，包含简历项目文案、六分钟演示、真实模型轨迹和逐项工程证据。[PostgreSQL 操作与验收手册](docs/AIRLINE_POSTGRES_USER_MANUAL.md) 提供一键启动、登录、可复制的对话文本和预期结果，覆盖 PDF 咨询、改签与取消退款、人工核验及工程回放。

旅客可以先说行程、日期、人数和预算，再决定查直达还是一次中转。工作台从航班快照中筛选候选，按整组票价或本人订单需补的差额解释结果。可从[按行程和预算选航](docs/AIRLINE_POSTGRES_USER_MANUAL.md#按行程和预算选航)开始手测。

项目按[定题与交付范围](docs/AIRLINE_PROJECT_SCOPE.md)推进。A1 业务闭环、A2 实际 LangChain/LangGraph 工具循环及持久预算之上，A3 已接入同版本父子政策 BM25、已见引用回读，以及离线固定 RAG/全文对照。旧演示保留 fixture／SQLite；A11 已验证真实 PG 后端，A12 新增独立 PG API／Worker 入口，A13 完成同机冷备与一次性恢复演练。A14检查点暂缓生产接入；A15／A16完成离线词汇与操作对照，A17新增全新实例的显式候选接入及证据回读验证，旧默认检索不变。真实模型质量及语义检索仍待验证。

首版操作与历史归档见 [航空项目实战指南](docs/AIRLINE_PROJECT_GUIDE.md) · [2026 年 11 月 18 日主演示](artifacts/airline-interview-20261118/index.html) · [按业务场景操作](docs/AIRLINE_BUSINESS_RUNBOOK.md) · [手动验收手册](docs/AIRLINE_MANUAL_TEST_GUIDE.md) · [首版复现指南](docs/AIRLINE_CLOSEOUT.md)。首版互动演示使用两个本地替身实例，分别展示模拟改签和候选检索回读。

后续改造见 [航空售后工作台升级计划](docs/AIRLINE_AFTERSALES_ROADMAP.md)，按 PDF 票规咨询、改退比较与办理、PostgreSQL 工程验收、评测与交付推进。

第一阶段的 [PDF 票规咨询验收](docs/AIRLINE_PDF_CONSULTATION.md) 提供独立本地入口、两份规章和一份模拟跨页费率表。按手册可复验条件补问、原页回读和刷新恢复。

首版已完成本地交付和一批受控真实模型验证。主演示 12 项、候选检索 25 项、航空回归 592 项全部通过。真实批次 19 次 DeepSeek 请求全部结算，费用估算 **0.011614 美元**；保留正常方案、补问后新修订、模型提前拒绝和实际宿主门禁的证据。10 个业务／政策条目的人工裁定仍空，暂无正式质量分数。[最终核验](evidence/airline-release-final-20261118/report.json) · [逐项结果与人工验收](docs/AIRLINE_RELEASE_ACCEPTANCE.md)

改签方案由单 Agent 根据工具反馈准备，旅客确认与办理提交由宿主执行。真实模型轨迹显示，收到相同政策片段后，一例继续查航班，一例提前拒绝。报价返回余额不足时，模型再请用户提供登记付款方式。另有同一需求、仅改变目标余座的离线对照，验证图可先查航班，并根据工具反馈继续报价或补问。[决策边界与轨迹](docs/AIRLINE_ARCHITECTURE.md#模型决策与宿主流程)

**A17独立验证页面：<http://127.0.0.1:18219>**。词汇展开候选在此新实例显式开启，模型为本地替身，展示检索→反馈→已见原文回读；不报价或办理。使用该新实例私有 credentials.json 中的令牌，不使用旧状态。[模式关闭方式与完整记录](docs/AIRLINE_A17_CANDIDATE_INTEGRATION.md)。

| 当前入口 | 运行方式与证据边界 |
|---|---|
| A5 真实四轮记录 | 模型选择政策、航班与报价工具，再根据实际反馈交付方案；一个开发输入。 |
| A7 真实单轮记录 | 历史模型询问缺失目标日期；本条只覆盖补问。 |
| A18 真实批次 006 | 模型先补问，在明确的模拟用户补充后以新修订运行并生成待确认报价。累计 5 次真实模型、5 次工具，宿主总额可与模型原文对照。 |
| A3 交互业务演示 | 实际图和业务工具，模型明确为本地 fixture；另建独立状态操作。 |
| A9 持久队列入口 | API 只入队，独立本机 Worker 领取；模型仍为 fixture，新建 A9 专属状态。 |
| A10 部署回放 | 已实际启动独立 API 与两个 Worker，验证重启、真实租约等待和进程故障；回放后清理实例。 |
| A11 PostgreSQL 探针 | 实际 PG 业务／队列／原图契约及数据库重启；使用新私有集群和模型替身，结束清理。 |
| A12 PostgreSQL 部署入口 | 独立 init／API／Worker，初始化与运行角色分开；实际新 PG 与两个 Worker 回放，结束清理。 |
| A13 冷备恢复入口 | 全集群和私有状态一致冷备，同机一次性恢复且封存源；13表／4序列一致，未知派发不重放。 |
| A14 检查点语义探针 | 原生图暂停／续跑与模拟门禁，全部进程内存；未接入生产saver或跨进程恢复。 |
| A15 中文RAG离线对照 | 同BM25对比原查询与38概念词典展开，检索冻结后才读待审标签；不是语义模型或线上效果验收。 |
| A16 操作与来源压力诊断 | 24条新开发压力题对照原检索与未调整词典；操作混淆、缺章和越界候选单列，不评回答或办理质量。 |
| A17 显式候选与回读 | 独立新入口绑定原BM25或冻结词典候选；实际图／HTTP／浏览器验证反馈回读、账本重开和权限，模型为机制替身。 |

A17已完成 **25项实际CLI／HTTP／浏览器检查**，当前完整航空回归 **592项通过、0 skip**，新增真实模型调用0。两个新实例执行8条替身图运行，有命中链为3次替身决策／3次工具派发；重启保留原deadline和账本，旧默认检索没有切换，见[A17接入与限制](docs/AIRLINE_A17_CANDIDATE_INTEGRATION.md)。A16的[48条待审检索诊断](docs/AIRLINE_A16_OPERATION_CONTRASTS.md)与A15／A14历史结果保留；缺章、操作歧义和越界候选仍未解决，不能把回读成功当作回答正确。正式checkpoint接入继续暂缓。

A13的 **28项同机恢复检查／541项回归**、A12的 **24项部署检查／503项回归**、A11的 **45＋16项PG专项／441项回归**及A10的 **34项部署检查／421项回归**分别保留历史证据。A13要求原停机源目录仍可核验，不覆盖源盘丢失的灾难恢复，见[A13操作](docs/AIRLINE_A13_BACKUP_RESTORE.md)。生产图checkpoint、多机容错及真实模型质量仍待完成。

A7 冻结快照：342 项航空测试通过，累计 8 次真实请求包含 3 次原生协议拒绝，费用估算 USD 0.004011，原调用额度已用尽。查看包保留 A8 时点的[六类工程边界](docs/AIRLINE_DELIVERY.md#5-六类工程的当前交付边界)，后续进展单独留证。

只读核验和导出新目录：

```sh
.venv-airline-agent/bin/python scripts/airline_delivery.py check
.venv-airline-agent/bin/python scripts/airline_delivery.py export --output artifacts/airline-records-NEW
```

## 航空阶段记录

**A18 收尾、模拟办理和真实模型业务批次已完成**：独立 A3 实例实测报价、确认前拒绝、授权办理、幂等回读和重启恢复。真实模型批次覆盖六个场景、七个阶段，其中 006 从补问进入同一申请的修订 2。模型把每人退差 87 写成总额，宿主的两人总额 174 正确；修复后的页面使用宿主报价卡，原答复保留。五个浏览器回放场景、修复后 12 项主演示检查和 592 项航空回归通过。[收尾指南](docs/AIRLINE_CLOSEOUT.md) · [修复后回放](evidence/airline-a18-closeout-20261118-post-live/report.json)。

**A17 已完成独立实例的显式候选接入与回读验证**：新CLI必须明确选择raw或冻结38概念词典，模式绑定新目录、marker与账本，关闭候选使用另建raw实例。实际图把检索反馈的父章ID用于下一次回读，固定替身仅交付机制记录；原模型4／工具6、申请12／18与60秒deadline不变。25项回放检查通过，8条替身图运行；新增17项边界测试，完整**592项通过／0 skip**，0新真实调用。候选仅在新A17入口启用，旧A3／A12、词典、样本和固定对照不变；不是语义、真实模型或办理质量验收。[实现与操作](docs/AIRLINE_A17_CANDIDATE_INTEGRATION.md) · [正式回放](evidence/airline-a17-candidate-20261117-run1/report.json)。

**A16 已完成操作对照与来源越界压力诊断**：另建24条AI起草、12个中英变体族，输入／待审预期／旧词典与代码在新排名前冻结；48条检索和诊断三阶段通过。中文12条非空0→12，其中含2条越界题；18条拟定有来源支持题的父依据8→17，不是质量分数。英文011旅客题缺Modify、007未说明操作题缺另一种付款语境、023否定新订票仍首位Book；4条越界候选的正向支持均null。新增10项边界测试，完整**575项通过／0 skip**；0新模型调用，正式检索未切换。[方法与接入判断](docs/AIRLINE_A16_OPERATION_CONTRASTS.md) · [正式run1](evidence/airline-a16-rag-contrasts-20261117-run1/diagnostics.json)。

**A15 已完成中文词汇与跨章节RAG诊断**：原16题、8配对族及固定资料不变，38概念词典在当前排名前冻结，只给用户已表达的中文术语追加政策原词。中文非空候选1／8→8／8，其中无答案题仍无正向支持；7条有拟定依据的问题，父章旧锚点／v1事实组可得1→6，A4最小支持建议1→7，全部待审且不合并为质量分数。付款章节混淆和保险扩展依据不足单列，原16条BM25与历史排名／分数精确一致。新14项边界测试，完整**565项通过／0 skip**；0新模型调用，无线上切换。[方法与诊断](docs/AIRLINE_A15_RAG_DIAGNOSTICS.md) · [正式run2](evidence/airline-a15-rag-diagnostics-20261117-run2/diagnostics.json)。

**A14 已完成检查点可行性探针，暂缓生产接入**：固定原生`create_agent`两次工具后暂停，共用同一内存saver重建图后续跑，已完成工具不重复；动态`interrupt()`反例确认节点前缀会再次执行。16个案例包含13个模拟宿主门禁，不能作实际PG授权或租约验收。新增10项边界测试，完整**551项通过／0 skip**；无新依赖、服务或真实模型调用。正式图仍无checkpointer，原预算与未知派发规则保留。[实验、缺口与决定](docs/AIRLINE_A14_CHECKPOINT_FEASIBILITY.md) · [探针报告](evidence/airline-a14-checkpoint-20261117-run1/report.json)。

**A13 已完成业务／预算账本与私有状态冷备恢复**：保留原catalog OID、workspace、修订、预算、派发和deadline，只更新恢复端点；源已推进则拒绝旧备份，正常恢复先封存源、持久认领备份，再发布离线目标。真实回放**28项检查**通过，13表及4序列精确一致，未知预占不重放、零派发按原run恢复；新增38项边界测试，完整**541项通过／0 skip**。模型全部fixture，0新真实调用；测试进程／私有备份／状态已清理。当前只支持原源目录完整保留的同机停机恢复，不提供源盘丢失、PITR或跨机恢复。[操作与限制](docs/AIRLINE_A13_BACKUP_RESTORE.md) · [正式回放](evidence/airline-a13-postgres-backup-20261117-run3/report.json)。

**A12 已完成独立 PG API／Worker 部署**：新 init 使用单独 provision 配置建表、全量 seed 和授权；运行账号无 DDL／TEMP、成员或版本元数据修改权限，仅通过固定函数保留成员行锁。移除初始化配置后，实际 API／两个 Worker 仍独立启动、重启和执行原图；撤权、硬退出、租约及未知派发不重放均通过。正式 **24 项回放检查**、新增 **62 项离线边界测试**、完整 **503 项通过／0 skip**；本轮模型替身，0 新真实调用，测试状态／进程／端口已清理。[操作与限制](docs/AIRLINE_A12_POSTGRES_DEPLOYMENT.md) · [正式回放](evidence/airline-a12-postgres-deployment-20261117-run3/report.json)。

**A11 已完成 PG 后端验证**：新 PG 队列适配复用原预算／取消／租约状态机，schema 级短事务锁后读取数据库时间；独立测试集群实际通过 45 项业务契约、16 项队列及原图测试，并完成服务器重启。模型为本地 fixture，新增真实模型调用 0；两笔业务／队列事务仍不原子，没有图 checkpoint 或多机验收。原源码、依赖锁和演示保持原样，失败尝试及正式 run4 源码绑定单独留证。[实现、成本与限制](docs/AIRLINE_A11_POSTGRES.md) · [正式后端报告](evidence/airline-a11-postgres-20261116-run4/report.json)。

**A10 已完成新实例部署与故障回放**：使用全量固定公开模拟数据，实际启动生产 API／Worker CLI；两个循环 Worker 各交付 2 个任务，政策→航班→报价反馈链、补问后的新修订和累计预算通过核验。独立故障辅助进程验证真硬退出、真实 2 秒租约等待、暂停恢复、迟到结果和运行中取消；API 重启不取消活跃 Worker。七类受保护实体及成员／操作保持不变，仅新增已验证报价对应的审计事件。最终 **34 项回放检查通过**，新增 **4＋14＋11 项离线测试**，统一 **421 项通过、0 skip**；本轮真实模型调用为零，自有测试实例、进程和端口均已清理。[详细复现与限制](docs/AIRLINE_A10_DEPLOYMENT_REPLAY.md) · [阶段报告](evidence/airline-a10-deployment-20261116/report.json)。

**A9 已完成本机持久队列与租约 Worker**：运行与队列同事务入库，API 只排队，独立 Worker 运行原图；每次预算预占、反馈完成、最终交付及短报价事务核验有效租约。真实多进程争抢与硬退出、旧 epoch 隔离、真实图跨线程、取消／撤权／修订和预算持久化均有离线测试。只有零派发任务可重新领取；已有派发不重跑整图。本轮新增 **20 项队列＋13 项启动测试**，全套 **392 项通过、0 skip**，新增真实模型调用为零。[详细说明](docs/AIRLINE_A9_QUEUE.md) · [阶段验收](evidence/airline-a9-queue-offline-20261116/report.json)。

**A8 已完成历史记录交付与离线复现**：独立查看包呈现 A5 真实工具循环、A7 真实补问、政策原文、结构化报价及三次协议拒绝；全套航空 **359 项通过、0 skip**，正式查看包浏览器 **26/26 通过**。本轮没有新增真实模型调用，未推进分布式实现，也未产生模型质量分数。[演示与复现指南](docs/AIRLINE_DELIVERY.md) · [交付验收](evidence/airline-delivery-offline-20261116/report.json)。

**A5 已跑通首个真实单行动 Agent 开发样本**：2026-11-16 在用户继续指令后，以显式 JSON 行动协议实际完成政策检索→航班→报价→方案；**4 次真实模型 / 4 次工具（含准备）**，生成补差 **42 模拟美元**的未提交方案，订单/余额/库存未变。原生诊断另确认新增样本带额外 `index` 字段，旧拒绝记录不重判。沿用原账本，A5 该轮结束时累计 7 次真实请求、峰值估算 **0.003793 美元**，不把一次开发成功写成质量分数。[已实现协议与真实轨迹](docs/AIRLINE_A5_PROTOCOL.md) · [A5 证据](evidence/airline-a5-protocol-20261116/report.json)。

A5 协议轮全套航空 **310 项通过、0 skip**；显式启动参数为 `--action-protocol single_action_json`，默认 native 保留。未启动真实模式 Web 服务，完整重跑需新的明确调用范围；A7 已用完原账本八次额度。首轮两次协议拒绝的[历史记录](docs/AIRLINE_A5_LIVE_PILOT.md)及[证据](evidence/airline-a5-live-20261116/report.json)保持原样；更多真实异常及独立验收待完成。

**A6 已新增仅生成方案的离线评测入口**：同一批 10 个源事实开发案例，固定 Mock 经实际 Provider 适配器、LangGraph 和工具运行到方案、补问、安全答复或宿主拒绝，执行轨迹冻结后才读取待审标签；新增 JSON 补问后新修订、取消、迟到响应隔离及评测器反例验证，统一全套 **335 项通过、0 skip**。此阶段没有新增真实模型调用，Mock 结果不计作质量分数。[实现与复现](docs/AIRLINE_A6_EVALUATION_PREPARATION.md) · [阶段报告](evidence/airline-a6-eval-preparation-20261116/report.json)。

**A7 已验证一个真实缺日期补问**：原账本最后一次请求由模型直接询问 HAT008 的目标日期，交付 `needs_info`；没有猜日期或新增报价，旧业务记录保持不变，仅新建本次申请。全套 **342 项通过、0 skip**。累计 **8 次真实请求、0.004011 美元峰值估算**，原八次额度已用尽。这次单轮补问不等于真实补充后恢复或新的工具反馈循环。[详细说明](docs/AIRLINE_A7_REAL_CLARIFICATION.md) · [当前证据](evidence/airline-a7-clarification-20261116/report.json)。

A5 的固定 `deepseek-flash` 非 thinking、无自动重试、宿主 run/request 预算及实例次数/费用账本继续保留。11 月 15 日离线全套 **294 项通过、0 skip**；页面回归 **25/20/30 项**，DeepSeek 禁用页面 **10 项**通过。上述历史本地验证不等于真实模型工具协议已验收。[接口准备与操作指南](docs/AIRLINE_A5_DEEPSEEK.md) · [原准备证据](evidence/airline-a5-deepseek-20261115/report.json)。

**A4 数据与执行验收已完成开发轮次**：新增 10 个不复用旧案例的订单/owner，5 正例 + 5 异常；Service 与 A3 fixture 共 20 条实际轨迹的业务效果核验通过，评测器新增 10 项反例/隔离测试通过。政策 16 题逐题审阅发现保险跨章必需证据等评分歧义，提供 8 族人工填写模板。全部仍 `human_pending`，未产生真实模型质量或独立验收分数。[A4 详细说明](docs/AIRLINE_A4_EVALUATION.md) · [业务执行](evidence/airline-a4-business-20261115-final/report.json) · [人工审核入口](evidence/airline-a4-policy-review-20261115/human-review-checklist.md)。A4 轮次没有修改应用、页面、依赖或正式演示状态；后续 A5 页面修改已单独回归。

[航空实施架构](docs/AIRLINE_ARCHITECTURE.md)参考保险顾问代码，已落地 `create_agent`、工具→Service→Repository 分层及独立确认流程。A1/A2/A3 状态、身份和端口独立；这些历史入口沿用原内存调度，A9 在全新状态内接入持久任务队列，PG graph checkpoint 仍待实现。[A3 实现与验证](docs/AIRLINE_A3_IMPLEMENTATION.md) · [A3 操作指南](docs/AIRLINE_A3_RUNBOOK.md)。

**当前 A3 演示：<http://127.0.0.1:18201>**。凭据在 `runtime/airline-a3-demo-20261114/credentials.json`。先用 `traveler-charge` 建申请，可手工政策查询/回读，也可明确保存 `Change flight 2024-05-16 HAT008 economy gift_card_1617909` 后启动本地替身。正常轨迹的订单准备也计入预算，共 4 次模型替身、4 次工具派发；每 run 上限仍为 4/6，申请累计 12/18，60 秒截止。确认和办理由旅客与 operator 分别完成。

```sh
.venv-airline-agent/bin/python scripts/airline_rag_web.py --sqlite-reference --agent-fixture --policy-index --state runtime/airline-a3-demo-20261114 --port 18201
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -v
```

A3 统一测试 **210 项通过、0 skip**，新浏览器回放 **30 项通过**；A2/A1 页面回归分别 **20/25 项通过**。生产检索对 16 条原始开发输入与冻结 v1 BM25 的顺序、分数及父章完全一致。各检查不累加为业务成功率；模型替身不能证明自主决策质量，一份短政策的检索也未证明优于全文。[集成证据](evidence/airline-a3-integration-20261114/) · [页面回放](evidence/airline-a3-replay-20261114-checked/report.json) · [排序/固定对照](evidence/airline-rag-a3-parity-20261114/validation.json)。

A2 演示保留在 <http://127.0.0.1:18198>，凭据 `runtime/airline-a2-demo-20261114/credentials.json`。[A2 历史实现](docs/AIRLINE_A2_IMPLEMENTATION.md) · [操作指南](docs/AIRLINE_A2_RUNBOOK.md)。A3 仅用原样 Unicode 字面 BM25，无中文语义映射；空检索触发补问，不能推断规则不存在。

A1 人工业务页面保留：<http://127.0.0.1:18195>。凭据为 `runtime/airline-a1-demo-20261114/credentials.json`，与 A2/A3 不同；使用 `traveler-charge`、`traveler-refund`、`traveler-basic`、`operator` 或 `viewer`。[A1 实现记录](docs/AIRLINE_A1_IMPLEMENTATION.md) · [A1 操作指南](docs/AIRLINE_LOCAL_RUNBOOK.md)。浏览器验收均用新临时状态，不使用正式演示数据。

```sh
.venv-onyx/bin/python scripts/airline_web.py --sqlite-reference --state runtime/airline-a1-demo-20261114 --port 18195
```

## 技术支持宿主历史资产

以下保留原技术支持方向的宿主与证据，其性能和 Agent 机制数字不作为航空成绩。

原技术支持方向的独立宿主。**固定 Onyx 原 runtime + 独立 FastAPI 业务宿主**：模型接口在受限工具内选择行动，工具结果反馈到原循环；宿主控制权限、预算、请求修订、任务所有权和人工交付。当前模型使用显式替身，真实模型效果尚未验收。

已接通：支持请求→持久澄清→补充后新运行→实际检索/证据回读→可编辑草稿→审核人员幂等确认内部工单；资料支持 UTF-8 TXT/Markdown 上传、隔离解析、版本更新/撤回、授权预览下载。固定 RAG 对照与 Agent 共用身份/版本/资料规则，两个 Worker 用于任务消费。

[交付与复现入口](docs/DELIVERY.md) · [架构/取舍](docs/ARCHITECTURE.md) · [上游与新增贡献](docs/CONTRIBUTIONS.md) · [八分钟演示](docs/DEMO_GUIDE.md) · [六类工程范围](docs/ENGINEERING_STATUS.md)

[完整实战教程：11 章与接口附录](docs/tutorial/README.md)，按业务、源码、操作和验收逐章讲解当前实现，并单列尚未落地的 LangGraph 演进方案。[当前 API 参考](docs/tutorial/API_REFERENCE.md)。

2026-11-14：[业务方向的数据可用性审查](docs/DATA_FIRST_PROJECT_REVIEW.md)保留选题阶段对合同、预算与航空数据的核验。业务主线现按航空定题推进；新航空应用独立运行，旧宿主和演示保留。

选题阶段资料：[航空客票变更初步方案](docs/AIRLINE_CHANGE_PRELIMINARY_PLAN.md) · [企业合同送审初步方案](docs/CONTRACT_REVIEW_PRELIMINARY_PLAN.md)。原题缺口、流程、六类工程落点与工作量估计作为依据保留；后续不再平行扩展合同项目。

航空方向新增 RAG 目标的[执行计划](docs/AIRLINE_RAG_EXECUTION_PLAN.md)已明确政策检索、数据权限、分阶段实验和对照；离线准备与生产接入分别记录。

已运行航空[离线词法检索基线](docs/AIRLINE_RAG_BASELINE.md)：BM25、AND/OR 及 SQLite 配置对照；16 条待审开发问题只作诊断。A3 已独立接入相同 BM25，保留旧结果，未接真实模型。

后续[v1 迭代与业务样本](docs/AIRLINE_RAG_ITERATION_V1.md)已合并孤立标题、保留旧结果并重跑对照，另准备 5 条待审办理案例；本地多语模型及依赖仍缺，未新增下载或付费调用。

## 本机核对与回放

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_delivery_check.sh
sh scripts/run_delivery_replay.sh evidence/delivery-replay-NEW
```

依赖本机已准备的 `.venv-onyx`、固定参考源码/镜像、tokenizer 和 Chromium/字体缓存。检查只读，回放用新状态、18189、独立网络/卷和模型替身，结束清理测试资源；输出目录必须全新。[详细准备与限制](docs/DELIVERY.md)。没有从空白新机器安装全部内容的一键发行包。

需要持续操作一个资源受限实例：

```sh
sh scripts/run_container_stack.sh start --state runtime/review-demo-NEW --port 18189 --fixture
sh scripts/run_container_stack.sh status --state runtime/review-demo-NEW --port 18189
sh scripts/run_container_stack.sh stop --state runtime/review-demo-NEW --port 18189
```

令牌在该实例的 `access.json`，使用 demo-support/demo-reviewer/demo-editor；stop 保留其数据。当前已有演示为 <http://127.0.0.1:18186>，凭据在 `runtime/library-demo-20261107/access.json`；它和 18182 仍是原宿主模式，未迁移，也没有新容器配额。

## 已验证结果

| 范围 | 结果与证据 |
|---|---|
| 代表性本地交付回放 | [3/3](docs/DELIVERY.md)，澄清/补充/确认、资料与未知派发 |
| Onyx 原循环机制 | [13/13](docs/ONYX_RUNTIME_PROBE.md)，实际导入固定 Agent，模型为替身 |
| 容器工作台及资源故障 | [22/22](docs/CONTAINER_STACK.md)，含真实 OOM、PID/CPU 限制、未知派发不重放和新查询规则 |
| 持久导入 | [25/25](docs/DURABLE_IMPORTS.md)，原件、任务、代次和可见性 |
| 离线备份恢复 | [13/13](docs/BACKUP_RESTORE.md)，数据库/原件一起恢复，新卷与凭据 |
| 容器并发与导入混合 | [138/138 草稿、30/30 导入](docs/CONTAINER_PERFORMANCE_RESULTS.md)，138 张幂等工单、612 次跨域拒绝 |

各专项存在继承/重叠，不累加为总测试数。20 并发无导入/有导入的状态读 P95 为 69.1/225.0 ms，有限突发吞吐 0.630/0.548 草稿/s，低于历史宿主约 0.926；这些是固定 100 ms/调用替身的本机结果。六容器 current 同时刻采样最大合计 572.5 MiB，不含临时解析容器，不能与历史 RSS 混比。原始日志与首次失败见 [证据索引](docs/DELIVERY_EVIDENCE.json)、[完整记录](evidence/RESULTS.md)。

性能数字对应查询修复前的固定镜像；本轮新镜像已做功能/故障回归，没有重测负载或据此外推真实模型速度。

## 实现与范围

Python/FastAPI + PostgreSQL 业务/事务队列/全文检索 + 两个 Agent Worker + 独立导入 Worker + 本地内容寻址原件 + Docker 解析沙箱/可选服务容器 + 原生 HTML/CSS/JS。未使用候选列表里的 Redis/Celery、React、向量库或 S3 来充当已有能力。

Onyx 固定 `a757433ddef3b75a4286e026ee943c6bc63950bc`，复用原循环/工具/模型接口；工作区、预算、请求修订、工单、资料生命周期和队列由独立宿主实现。未部署完整 Onyx CE，许可证和 Git blob 校验保留。[归属与限制](docs/CONTRIBUTIONS.md)。

10 条开发候选仍为 human_pending：6 条公开讨论改写、4 条 synthetic；仅 007/008 当前有精确版本正向答案资料，004 不计唯一答案评分。没有真实模型对照成绩、独立验收集或生产收益。[样本复核](docs/DEVELOPMENT_REVIEW.md)。

[混合中英查询修复](docs/MIXED_QUERY_RETRIEVAL.md) 已同时接入固定 RAG 与 Agent：原始十题非空从 0/10 变为 2/10，007/008 原题均能命中。它只提取混合句中的 ASCII 字面词，未理解省略的中文条件，也没有翻译/语义检索能力。非空计数不作为 Recall@K 或模型成绩；[当前审核包](docs/EVALUATION_PREPARATION.md) 全部待审。

[旧版本资料候选](docs/VERSION_EVIDENCE_CANDIDATE.md) 已补 001/002 的旧标签文档和 003 的中间件顺序，10 份官方文件校验、隔离核验 9/9。新增五片段仅在候选快照中，原题非空 4/10；默认资料仍是 corpus-v1（同规则隔离核验 2/10），既有演示未切换，未新增合格答案题。

Agent 运行最多 4 次模型/6 次工具，请求累计 12/18；已有未知派发不自动重放，模型不能自行批准工单。API 可桥接出站，可信解析代理保留 Docker 管理权限；本地双 Worker 不代表多机容错。PDF、S3、SSO、集中告警和自动部署守护尚未交付。

第一项目保持冻结，第二项目独立状态、凭据和端口。航空真实请求分成历史 8 次及首版验收 19 次，两批各自记账；旧技术支持章节仍使用替身。未远程提交、推送或发布。[M0 时间线](docs/M0_REVIEW.md)保留早期选型判断。
