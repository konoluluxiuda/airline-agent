# 开发样本审核与效果评测准备

2026-11-07。离线审核包、原始问题检索诊断和审核声明校验已完成，并已随 [共用混合查询修复](MIXED_QUERY_RETRIEVAL.md) 重新生成当前包。**没有真实模型答题或效果成绩**。10 条原样本/评分草案保持不变且全部 human_pending；人工审核、真实模型适配与调用预算仍未完成。

## 原始检索缺口与当前变化

在全新、禁网、不发布端口的 PostgreSQL 17.11 容器中，使用生产同款 `PostgresKnowledgeStore.search`、四个官方章节、相同 reader/工作区、精确版本和 K≤5：

| 输入 | v1 首次记录 | 当前 v2 | 解释 |
|---|---:|---:|---|
| 原始中文问题 | 0/10 | 2/10 | 007/008 原题现已能命中同版本资料 |
| 人工英文诊断词 | 2/10 | 2/10 | 只用于人工清点，不能作为模型输入 |
| 正向答案资料候选中的原题 | 0/2 | 2/2 | 资料存在与原题能够检索到是两件事 |

这是非空计数，**不是 Recall@5、MRR、答案准确率或 Agent 优胜率**。路径相交也不是人工相关性标签。其余八题还存在未知/不适用版本、未入库或证据不足等不同原因，不能把全部零命中都归为中文问题。

首次 v1 的全部 Unicode 词段 AND 查询让 007/008 原题中的中文词段阻断英文文档。当前 v2 对含汉字和英文词的查询提取 ASCII 字面词，保留严格版本/权限过滤；规则同时用于固定 RAG 与 Agent，不读取题号、答案或人工诊断词。它会省略中文条件，不是翻译或完整语义检索；命中仍需人工判断。原始 [v1 包](../evidence/evaluation-preparation-final/review-packet.json) 和全部失败现象保留，固定 RAG 仍一次检索生成。

## 可审阅产物

当前生成于 [mixed-query-evaluation-release](../evidence/mixed-query-evaluation-release)：

后续另有 [旧版本资料候选](VERSION_EVIDENCE_CANDIDATE.md)，尚未启用；以下审核包仍绑定 corpus-v1，不能自动当作九条候选资料的评分包。切换资料配置前需重新形成规则/审核材料，不能沿用旧包制造效果提升。

- [review-packet.md](../evidence/mixed-query-evaluation-release/review-packet.md)：逐题原问题、来源性质/版本、原预期与提议动作、必要点、禁项、资料缺口和参考文件。
- [review-packet.json](../evidence/mixed-query-evaluation-release/review-packet.json)：数据/评分草案/资料及参考文件 SHA256、原题与人工诊断查询的真实检索结果；另绑定查询规则与三份检索源码 SHA256。仅限审核，不能给待测模型。
- [review-decisions.json](../evidence/mixed-query-evaluation-release/review-decisions.json)：10 条空白人工声明，与审核包摘要绑定；本轮全部待审，不填写分数。
- [model-inputs.jsonl](../evidence/mixed-query-evaluation-release/model-inputs.jsonl)：逐题只含 `case_id` 与 `input{question,version}`；将来只发送 `input`，不附审核包、诊断词、必要点或预期答案。
- [evaluation-plan.json](../evidence/mixed-query-evaluation-release/evaluation-plan.json)：未授权的两条 synthetic 开发题试跑提案，非独立验收集。

人工在决定文件填写 `status`（human_pending / approved / needs_revision / excluded）、`reviewer`、带时区 ISO 时间 `reviewed_at`、`notes`，并逐项确认 `checks`。动作/必要点不认可时标退修并说明；校验器不会替人改题或认可评分。保留 DEV-004 唯一答案评分排除。原始 data 文件继续保留历史，后续若改变资料或评分草案应重建新的审核包，不能直接沿用旧审核。

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_evaluation_preparation.sh evidence/evaluation-preparation-NEW
env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
 .venv-onyx/bin/python scripts/check_evaluation_review.py \
 evidence/mixed-query-evaluation-release/review-packet.json \
 evidence/mixed-query-evaluation-release/review-decisions.json \
 --cases DEV-007 DEV-008
```

准备命令要求新输出目录；复用已有 PostgreSQL 探针的独立 512 MiB/1 CPU/128 PID 容器与临时凭据/卷，结束清理，不读取已有业务状态。Python 核验进程也在禁网 namespace 下运行，无模型模块导入/派发。依赖当前缓存镜像和 `.venv-onyx`，不拉镜像或安装依赖。

校验命令只读：退出 0 表示选中题目的声明完整，3 表示仍待审/退修/排除，2 表示声明或绑定不合法。当前包实际返回 3，结果见 [pending-review-check.json](../evidence/mixed-query-evaluation-release/pending-review-check.json)。无实现绑定的旧 v1 包现在返回 2，必须按当前检索实现新建审核包，不能沿用旧声明。这只验证文件结构与新鲜度，不能验证审核人身份，也**不构成调用模型的授权**；没有修改待审状态、打分或运行供应商的入口。

## 真实模型之前还缺什么

提案只选 DEV-007/008 两条同版本 synthetic 开发候选。固定 RAG 每题最多 1 模型/1 检索，Agent 最多 4 模型/6 工具；各题各组只尝试一次，合计至多 **10 次模型派发、14 次工具执行**，未知派发计数后停止，不自动重放。两组必须使用同一真实模型、资料、身份、基础检索与版本规则；Agent 额外选择查询和回读的调用另记，不能称同成本比较。

当前模型供应商、模型名、token 上限、价格、货币费用硬上限均未确定，供应商派发/隐式重试计数适配也未实现；60 秒等预算需在真实传输上再次验证。不能靠填一个配置开关启用。这份提案只让后续范围可审阅，不能执行调用。混合查询修复后仍需人工审核，再依据用户明确的第二项目调用授权实现与运行，不复用第一项目授权或密钥。

两条正向题只能用于接口/产物试跑；不能覆盖澄清、查询调整、冲突、工具失败/预算、越权、取消等全部 Agent 行为。已有替身工程轨迹和将来的真实行为/语义评分分别报告。答案语义与禁项由人工判断，模型不能给自己打分。真实对照仍需记录行动/工具反馈、终态、实际模型/工具次数、token/费用、延迟以及逐题失败，未测项留空。

## 本轮验证

当前专项 **6/6**，覆盖真实 PostgreSQL 原题诊断、输入不泄漏评分资料、待审阻断、声明完整性与绑定/过期检查（含检索实现）、DEV-004 排除不被改写、已有审核文件不覆盖。测试中的 approved 声明是临时目录内明确标记的 synthetic 夹具，没有写入正式审核文件。日志与清理结果见 [evaluation-tests.log](../evidence/mixed-query-evaluation-release/evaluation-tests.log)、[result.json](../evidence/mixed-query-evaluation-release/result.json)。

复用的 PostgreSQL 启动器支持 evaluation / retrieval 分支，当前 storage 回归 **38/38**（18.479 秒），数据库重启持久性也通过，见 [原分支回归](../evidence/mixed-query-postgres-regression/result.json)。不将它们累加为新样本或效果成绩。

共用检索已更新并重建本地镜像，规则/限制见 [专项报告](MIXED_QUERY_RETRIEVAL.md)。现有 18182/18186 实例未重启或迁移；第一项目保持冻结。真实模型派发 0、模型费用 0，无远程提交/推送/发布。新增脚本属于评测准备工具，不是已接入真实供应商的评测服务。
