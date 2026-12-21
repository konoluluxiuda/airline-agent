# 航空求职项目：收尾验收与主演示

当前 PostgreSQL 售后演示、简历文案和最新证据见 [航空售后求职交付](AIRLINE_INTERVIEW_DELIVERY.md)。本文记录 2026 年 11 月 18 日的首版改签交付。

2026 年 11 月 18 日，求职演示、工程回归和一次受控真实模型业务批次均已完成。首版业务限定本人已有的单程、单航段模拟订单变更。公开模拟数据上的 6 个业务场景和 4 个政策条目仍待人工裁定，暂不报告模型正确率或 RAG 增益。[验收工作单与逐项结果](AIRLINE_RELEASE_ACCEPTANCE.md)

## 1. 从一个入口开始

交付入口为 [航空求职项目主演示](../artifacts/airline-interview-20261118/index.html)。它把真实模型历史记录、完整业务互动演示、候选检索附加演示和当前工程边界放在同一页。历史真实记录可随包离线打开，两个互动服务只在本机运行。

| 入口 | 当前用途 | 模型与状态 |
|---|---|---|
| 包内真实记录 | 查看A5政策→航班→报价→方案及A7缺信息补问的已保存证据 | 历史真实模型记录；不发送新请求，不办理历史过期报价 |
| [首版真实批次逐项结果](AIRLINE_RELEASE_ACCEPTANCE.md#3-已执行的真实批次) | 查看两条正常方案、补问后新修订、政策提前拒绝、余额和归属门禁 | 新批次已归档在仓库，原离线包继续保留 A5／A7 历史快照 |
| <http://127.0.0.1:18220> | 主业务演示：准备方案→旅客确认→operator模拟办理→唯一凭据 | 全新A3／SQLite实例，原BM25与明确本地替身 |
| <http://127.0.0.1:18219> | 附加演示：冻结词汇展开→工具反馈→已见原文回读 | 独立A17实例，仅验证回读机制，不报价或办理 |

主业务演示的私有目录为 `runtime/airline-a3-final-demo-20261117`；A17目录为 `runtime/airline-a17-demo-20261117`。各自使用自己的 `credentials.json`。令牌由使用者在本地取用，不复制进交付包、截图、模型上下文或日志。

[按业务场景操作](AIRLINE_BUSINESS_RUNBOOK.md) · [手动验收清单与复验步骤](AIRLINE_MANUAL_TEST_GUIDE.md)

页面和文档中的实时服务地址不是便携包在其他机器上的自动部署承诺。复现使用项目已准备的依赖、固定公开源、浏览器缓存和启动器。

## 2. 六分钟主演示

1. **第0—1分钟：业务和数据。** 说明固定tau2-bench模拟源、2024年场景时钟、单笔单程单航段范围，以及模型准备方案、宿主核价和人工授权的职责。
2. **第1—3分钟：完整业务演示。** 在18220使用 `traveler-charge` 创建申请，演示输入为 `Change flight to 2024-05-16 HAT008 economy gift_card_1617909`。启动明确的替身，核对历史159／目标180／2人／补差42模拟美元。旅客确认前订单不变，operator提交须有同一方案的确认；确认后由独立operator模拟办理，查看唯一凭据与幂等回读。
3. **第3—4分钟：真实 Agent 证据。** 并排打开 001 和 007，指给面试官看相同政策片段之后，一条选择查航班，另一条直接拒绝。再用 008 说明模型收到了实际余额拒绝，改为请用户提供另一种登记付款方式。被问到正常报价顺序时，可指出真实提示词给过推荐路径，并打开离线同输入对照，展示运行时允许换序。补问和金额来源可用 006 补充说明。[决策证据与离线对照](AIRLINE_ARCHITECTURE.md#模型决策与宿主流程)
4. **第4—5分钟：RAG和失败边界。** 查看有版本与位置的原文；可打开18219观察候选回读。展示A16保留的缺章、操作歧义和来源越界问题，说明非空候选与回读成功不等于回答正确。
5. **第5—6分钟：工程设计和收尾状态。** 展示预算、修订、权限、幂等、持久队列、PG 部署与冷备的对应证据。说明本机验证的范围，再说明哪些模型答复还需人工裁定。

主业务互动使用的是替身；真实模型历史证据和替身新业务效果不拼接为“一次新的真实模型办理”。

## 3. 收尾必须完成什么

| 项目 | 当前结论 | 完成判据 |
|---|---|---|
| 窄业务闭环与宿主 | 已实现并有历史验收 | 归属、报价、确认、授权、锁后重验、唯一凭据和幂等效果可核对 |
| Agent／RAG机制 | 已接通实际图和工具反馈，真实质量证据有限 | 如实区分真实模型、替身、固定RAG和检索诊断 |
| 单一交付入口 | 2026-11-18 已导出并验证 | 本地包可打开，主演示可运行，说明和证据口径一致 |
| 人工来源与评价审核 | 待人工完成 | 审核所选6个业务、4个政策条目，留下明确意见和审核身份 |
| 受控真实模型批次 | 已获授权、执行并归档 | 六个业务场景，七个阶段，19 次已结算；区分真实模型答复、宿主门禁和故障回放 |

不要求所有模型回答完美或强行证明候选优于基线；要求任务范围明确、评价口径事先固定、失败可解释、证据可复核。当前没有独立未见集或正式模型质量分数。

语义向量、React、生产checkpointer、多机容错、集中告警及真实航司接口作为后续扩展，不追加为首版交付门槛。已有受限工具和应用权限隔离不等于已经完成操作系统或容器沙箱验收。

## 4. 人工审核材料

审核入口：[review-checklist.md](../evidence/airline-a18-closeout-20261117/review-pack/review-checklist.md)，填写模板：[review-template.json](../evidence/airline-a18-closeout-20261117/review-pack/review-template.json)。

材料沿用已有开发样本，不声称是新的独立验收集。AI提供来源与拟定检查项，所有意见保持待审；人工应核对任务范围、源事实、必要／替代依据和评价方式，再在副本中留下决定。原候选与旧标签保持冻结。

缺信息案例使用另行标记的模拟用户补充事件，已通过离线回放和真实模型批次。错 owner 在宿主建申请时被拒绝，模型调用为 0。两类结果及人工填写方式见[首版验收工作单](AIRLINE_RELEASE_ACCEPTANCE.md)。

## 5. 真实批次与报价展示修复

授权上限为 24 次新增物理请求、3 美元。实际执行 **19 次 DeepSeek 请求，19 次 HTTP 200 并结算，费用估算 0.011614 美元**；没有待定请求或未知结果。执行沿用单行动 JSON、实际 LangGraph 和原 BM25，A17 候选未用于该批。旧 8 次保持原账本，批次剩余 5 次不转用。[冻结提案](../evidence/airline-a18-closeout-20261117/review-pack/live-batch-proposal.json) · [批次证据与文件摘要](../evidence/airline-release-final-20261118/report.json)

本批交付三份待确认报价、一条补问和两条拒绝答复；错归属在模型前被拒绝。007 查政策后提前结束，008 实际触发余额不足。没有执行确认或提交，订单、付款、余座及其余受保护业务记录未变。旅客确认和 operator 办理由独立替身实例验证。[逐项执行及待审问题](AIRLINE_RELEASE_ACCEPTANCE.md#3-已执行的真实批次)

006 生成的宿主报价每人差 87.00，两人合计应退 174.00。模型把单人差额写成总额。报价页面对真实模型的 `proposal_ready` 只展示经宿主核验的结构化报价和人工确认提示，原答复保留在冻结轨迹中。Chromium 离线回放已复现旧冲突，并验证修复后的报价、补问、已结束和替身界面。[源码](../web/airline/app.js#L294) · [原始响应](../evidence/airline-release-live-20261118-01/phase-05.json) · [浏览器核验](../evidence/airline-release-final-20261118/report.json)

每次可能发送前都预留成本，未知结果保留预留且不自动重试。未知派发只在离线模拟超时回放中出现。四条政策材料留作人工审核，未使用真实模型执行固定 RAG／全文生成对照。[离线全批回放](../evidence/airline-release-batch-mock-20261118/report.json) · [首个超时即停止回放](../evidence/airline-release-batch-mock-timeout-20261118/report.json)

## 6. 本轮验证与复现

2026 年 11 月 18 日复验通过 **12 项主演示检查、25 项候选检索检查、592 项航空测试（0 跳过）**。历史离线验收使用原有 10 条开发样本，得到五份替身待确认方案、一次补问、三条 `answer` 终态和一次宿主授权拒绝。报价页修复后重新通过 12 项主演示检查和全部 592 项航空测试，新增 5 个针对冻结响应的浏览器回放场景。修复与离线回归未增加真实请求。[历史离线摘要](../evidence/airline-release-20261118/report.json) · [修复后回放](../evidence/airline-a18-closeout-20261118-post-live/report.json) · [最终核验](../evidence/airline-release-final-20261118/report.json)

只读核验现有包，或用新输出目录复跑：

```sh
.venv-airline-agent/bin/python scripts/airline_interview.py check \
  --output artifacts/airline-interview-20261118
.venv-airline-agent/bin/python scripts/airline_closeout_replay.py \
  --output evidence/airline-a18-closeout-NEW \
  --bundle artifacts/airline-interview-20261118
.venv-airline-agent/bin/python experiments/airline_business/run_release_mock.py \
  --output evidence/airline-release-NEW
.venv-airline-agent/bin/python evidence/airline-release-final-20261118/verify.py
```

互动服务停止后可从仓库根目录启动现有实例。两个命令各占一个终端，并使用上表的本机地址：

```sh
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --state runtime/airline-a3-final-demo-20261117 --port 18220
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index --query-profile bilingual_glossary_v0 \
  --state runtime/airline-a17-demo-20261117 --port 18219
```

已办理过主演示订单时，可在新实例从初始订单开始。以下命令使用项目已准备的隔离环境和固定源。`NEW` 需换成尚不存在的实例名，两个启动命令各占一个终端。新端口如已被占用，换另一个独立本机端口。浏览器用该实例自己的 `credentials.json`，演示结束在对应终端按 Ctrl+C。

```sh
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --state runtime/airline-a3-release-NEW --init
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index --query-profile bilingual_glossary_v0 \
  --state runtime/airline-a17-release-NEW --init

.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --state runtime/airline-a3-release-NEW --port 18222
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index --query-profile bilingual_glossary_v0 \
  --state runtime/airline-a17-release-NEW --port 18223
```

新实例直接用浏览器访问各启动命令显示的本机地址。候选页选择 `traveler-charge`，加载本人订单，在申请文本填写「我想改签，请说明付款方式规则。」，然后点击「运行本地替身」，查看检索、回读和最终反馈。[候选操作说明](AIRLINE_A17_CANDIDATE_INTEGRATION.md#7-本地运行)

## 7. 工程证据索引

| 工程要求 | 已核验的实现与范围 |
|---|---|
| 并发 | PostgreSQL 两个本机 Worker 分别领取任务，实际验证了成员锁、撤权和防重复领取。[部署回放](../evidence/airline-a12-postgres-deployment-20261117-run3/report.json) |
| 存储 | SQLite 主演示重启后仍可读取同一办理凭据。同机 PostgreSQL 冷备恢复核对了 13 张表和 4 个序列，要求原停机源仍可核验。[主演示回放](../evidence/airline-a18-closeout-20261118-release-check/report.json) · [冷备回放](../evidence/airline-a13-postgres-backup-20261117-run3/report.json) |
| 分布式 | API 与 Worker 是独立进程，共享 PostgreSQL 队列，通过租约和代次隔离工作。本地部署覆盖双 Worker 和重启，多机切换列入扩展。[部署操作](AIRLINE_A12_POSTGRES_DEPLOYMENT.md) |
| 异常兜底 | 零派发任务在原截止时间内可重新领取，已有未知派发停在未知状态。补充使用新的业务修订，保留申请累计预算。[恢复规则](AIRLINE_A13_BACKUP_RESTORE.md#6-预算停止与恢复含义) · [本次协议回放](../evidence/airline-release-20261118-lifecycle-run2/report.json) |
| 可观测性 | 可以核对模型与工具计数、持久状态、结构化反馈、脱敏审计及回放报告。A5 和 A7 的真实记录可随包离线查阅，集中告警列入扩展。[真实记录](../artifacts/airline-interview-20261118/real-records/index.html) · [候选回读报告](../evidence/airline-a17-candidate-20261118-release-check/report.json) |
| 权限沙箱 | 工具权限和参数白名单、本人订单绑定、独立旅客确认与办理角色、受限 PostgreSQL 运行账户均有实证。隔离范围在应用和数据库层，操作系统出站隔离尚未验收。[架构与工具合同](AIRLINE_ARCHITECTURE.md) · [PG 权限](AIRLINE_A12_POSTGRES_DEPLOYMENT.md#2-初始化与运行权限分开) |

原 BM25 固定 RAG 与全文政策对照已复核 16 条，适合解释检索与上下文差异。真实模型质量、人工金标与生成收益保留待验状态。[固定对照报告](../evidence/airline-rag-a3-parity-20261114/comparison.json)
