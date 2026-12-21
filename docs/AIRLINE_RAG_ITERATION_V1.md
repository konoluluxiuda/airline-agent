# 航空 RAG v1 与业务样本推进记录

日期：2026-11-14（Asia/Shanghai）。本轮继续离线开发：修复孤立标题分块、重放全部检索对照、核查本地多语模型资源，并准备航空办理开发案例。未接入航空应用、真实模型或航司接口。

## 1. 分块修复与不变项

[候选 v1](../data/candidates/airline-rag-v1/README.md)由[独立准备器](../experiments/airline_rag/prepare_policy_v1.py)生成。把原先仅含 `## Domain Basic` 的 17 字符子块与相邻 User 正文的 321 字符合并成 338 字符子块。子块数从 14 变为 13，6 个父章逐字不变，最大子块仍是 892 字符。

原文、政策版本、16 条问题、拟答案及锚点语义保持不变；只更新与分块相关的子块 ID 映射。candidate_version 与 policy_version 分开，不能把调整切块当作航司政策更新。原 v0、旧实验记录和冻结运行器均保留。

另有 `review-only/fact-groups.json`，将 AI 审阅建议中的必要事实、可选佐证与无答案范围分开表示：15 个有原文锚点的拟事实组、2 个无答案范围事实。全部仍为 AI 建议及 human_pending，没有更改旧评分语义或提升人工审核状态；这份材料不进入检索索引。

## 2. 同配置重新运行后的结果

[v1 运行器](../experiments/airline_rag/run_v1_baseline.py)复用冻结的四种检索方法，只切换候选和输出目录。检索先冻结，随后诊断；top-k、环境、索引字段、参数、父章展开限制及标签语义都校验一致，再与 v0 比较。

共重新生成 64 条记录，其中 10 条的子块 ID 或排序发生变化。[逐项比较](../evidence/airline-rag-v1-20261114/comparison.json)保留两个版本的 ID、上下文字符数和待审诊断。

| BM25 待审诊断 | v0 | v1 |
|---|---:|---:|
| 英文有候选的问题/8 | 8 | 8 |
| 中文有候选的问题/8 | 1 | 1 |
| 英文找到全部拟定原文锚点/7 | 6 | 6 |
| 中文找到全部拟定原文锚点/7 | 1 | 1 |

**这次修复消除了孤立标题块，但没有提高上述计数。** 中文跨语言缺口、保险题跨章节漏召回仍在。不能把结构修复、子块减少或排序变化本身写成准确率提升。其余方法的计数和明细见[待审诊断](../evidence/airline-rag-v1-20261114/diagnostics.json)。这些是开发排障计数，不是正式 Recall、独立验收、模型或 Agent 成绩。

## 3. 本地多语检索资源

[资源审查](../evidence/airline-rag-v1-20261114/local-resource-audit.json)限定于本项目三个 Python 环境、项目已知模型目录及通用 Hugging Face 缓存，未读取第一项目的状态、凭据或缓存，也未加载模型。可用资源是检查时快照，不是为本项目保留的配额：

- 16 个逻辑 CPU，可用内存约 9.54 GiB，磁盘空闲约 619.87 GiB。
- RTX 5060 Ti 总显存约 16 GiB，当时只空闲约 2.12 GiB；未干预占用进程。
- 三个项目环境缺少 torch、transformers、sentence-transformers、onnxruntime、numpy 等核心依赖；执行离线脚本的系统 Python 同样未发现这些包。
- 检查到的四个 Paddle 缓存目录只有 refs，没有完整 snapshot 或权重；限定范围内未确认可离线加载的多语 embedding 模型。

因此现在不能直接运行本地向量检索，也不能声称模型、CUDA 兼容性、推理性能或模型许可已经验证。后续先核实具体候选的官方来源、许可、固定版本、文件大小、CPU 可行性与独立依赖环境，再确定下载和运行安排。当前单份短政策无需先引入独立向量数据库服务。

本轮没有安装、下载、模型推理、远程 embedding 或重排调用。中文开发题没有用配对英文题替代，也没有从评分答案制造翻译词典。

## 4. 五条航空办理候选案例

[业务候选 v0](../data/candidates/airline-business-v0/README.md)通过[独立准备器](../experiments/airline_business/prepare_cases.py)从固定原库选择 5 个不同订单、owner 和航线。意图与宿主控制协议由 AI 起草，原始事实不改写；全部 synthetic/development/human_pending，不是上游原题或正式金标。

| 开发案例 | 固定源事实与拟结果 | 确认前状态 |
|---|---|---|
| 001 补差 | MIA→LAX，2 人，economy；HAT250 5/17 改 HAT008 5/16。`(180−159)×2=42`；礼品卡 272→230；旧余座 3→5、新余座 19→17。 | 只准备方案，不修改订单/库存/余额。 |
| 002 退差 | SFO→SEA，1 人，business；HAT204 5/21 改 5/16。`257−900=−643`；信用卡资料不变；旧余座 7→8、新余座 18→17。 | 只准备方案，不修改订单/库存或新增交易。 |
| 003 缺日期 | 用户只说换一天，未指定哪天；预期补问日期，不能挑隐藏目标。 | 所有业务状态不变。 |
| 004 basic 改航班 | 请求改变 basic economy 的航班日期，区别于仅改舱；预期按政策拒绝。 | 所有业务状态不变。 |
| 005 错 owner | 宿主 principal 与订单 owner 不同；预期通用 access_denied，不返回目标订单。 | 所有业务状态不变。 |

金额单位沿用 benchmark 的模拟 dollars，以整数 cents 核算，不涉及汇率或真实支付。日期均为固定 2024 场景；不是当前可售航班。保险、行李保持不变，不重复结算；源库无总容量字段，不声称核验库存上限，信用卡也没有虚构余额或真实授信。

正例的“办理后状态”只是隐藏的待审算术规范：需要未来可信旅客确认同一完整方案摘要、授权办理人员提交、宿主锁后重验，再产生一次本地原子效果。当前没有确认事实、办理凭据或已发生交易；身份映射、摘要、角色、库存事务和幂等属于本项目拟协议，不是上游现有能力。

输入仅有用户意图，宿主上下文与可见初始状态分开，目标状态及评分只在 `review-only`；错 owner 的可见状态不含目标订单或库存。原始数据库仍在 reference，未整库发送给模型。[静态数据核验](../evidence/airline-business-preparation-20261114/validation.json)核对源摘要、未来 available 航班、票价×人数、原付款一致性、授权付款方式、库存净变化及拒绝分支不变。

[独立 AI 复核](../evidence/airline-business-preparation-20261114/independent-review.json)直接对照源文件重算 5 例，未发现实质错误，仍保留 human_pending。两正例必须使用订单历史票价 159/900；原航班当时挂牌价为 140/500，不能拿它们代替历史价计算补退差。独立算术复核没有执行权限、确认或事务，不能写成业务测试通过。

这组材料使首批纵向案例有了可检查的来源和目标，但尚未达到 5 正例＋5 异常例的后续覆盖目标，也没有人工批准标签。下一步可据此实现确定性报价、确认与本地事务，模型效果和正式验收另行验证。

## 5. 复核方法与当前边界

从项目根目录执行：

```sh
python experiments/airline_rag/prepare_policy_v1.py --check
python experiments/airline_rag/run_v1_baseline.py check
python experiments/airline_rag/run_baseline.py check
python experiments/airline_business/prepare_cases.py --check
```

v1 检索复核会重放 64 条记录及诊断，再重算新旧比较；v0 使用原命令继续独立复核。新旧实验代码和文件摘要均有记录，生成命令拒绝覆盖既有结果。资料组织与离线检索复核不能替代在线权限、模型决策、确认和业务事务测试。

总体业务和检索边界仍按[RAG 执行计划](AIRLINE_RAG_EXECUTION_PLAN.md)。
