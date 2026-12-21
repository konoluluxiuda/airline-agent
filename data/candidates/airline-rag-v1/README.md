# 航空政策 RAG 离线候选 v1

2026-11-14（Asia/Shanghai）。candidate_version=v1，candidate_only，未激活；独立于policy_version。仅标准库准备，不运行应用、上游工具、模型、embedding或网络。

## 与 v0 的唯一分片差异

冻结的 v0 和旧基线不改。v0有14个子片段，其中 `## Domain Basic` 独占17字符且没有正文；v1将它与同父章的后续User正文321字符连续合为338字符，子片段14→13。其余子片段不变；6个父章节逐字不变，原文仍连续覆盖、无重叠，最大子片段892字符，严格不超过900。不得据此预称检索改善。

原政策仍为7676字符／UTF-8字节，SHA256 `10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4`，来源 `sierra-research/tau2-bench@c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`。policy_version仍为 `tau-airline-c06b07dd7c4d-10dc05254215`。MIT原许可保留在 `source/LICENSE`。authority_kind=benchmark_policy，不代表真实航司现行条款。

模拟场景时钟 `2024-05-15 15:00:00 EST` 不是政策生效日期，不平移至今天、不推定已失效；effective_from/to仍未知。字符偏移为从0开始的Unicode code point半开区间；UTF-8字节偏移另计；行号从1开始、两端包含。新子片段ID随源SHA及区间确定，合并前两个ID由新ID替代；所有锚点的子片段映射已重新计算。

## 文件与使用边界

| 文件 | 用途 |
|---|---|
| `source/policy.md` / `source/LICENSE` | 逐字原件及许可；不是自动全文模型输入。 |
| `corpus/parents.jsonl` / `corpus/children.jsonl` | 6父章、13子片段；唯一候选索引白名单，父子层级不可当作无区别重复文档。 |
| `development/inputs.jsonl` | 原16条中英问题逐字保留；仅input可进入模型消息，case_id只作内部关联。 |
| `review-only/annotations.jsonl` | 保留原拟答案/原文锚点语义，仅重新计算子块映射。 |
| `review-only/fact-groups.json` | 基于既有AI审阅的必要事实/可选佐证/无答案分支建议；不是已批准的新版金标。 |
| `manifest.json` / `validation.json` | 来源、脚本依赖、分片变更、产物摘要及静态检查。 |

全部16条问题由AI起草，仍为synthetic_ai_authored、development、human_pending；8个问题族中的中英文不是16个独立业务场景。没有人工批准金标、独立验收集或真实模型成绩。review-only、问题和本说明均不得递归加入索引。

原17个不同来源锚点并不等于17个独立必需事实。fact-groups保留第128行作为乘客人数限制的可选佐证，第147行作为保险取消的佐证；必要事实分组仍待人工复核。无答案问题没有相关证据集合，不应放入可回答样本Recall/MRR分母，也不要求词法检索必须空命中。拟评分还须允许等价证据，不得将列出的锚点冒充唯一检索轨迹。

本轮没有运行v1检索评测；后续比较要冻结查询/算法/参数和oracle处理，分别展示分片变化与评分口径变化，不把放宽评分当作检索提升。固定RAG与Agent共用政策、权限、检索配置；仅7.7KB单文档仍不能证明向量或重排收益。后续可另做全文上下文对照，但不能预先向这份输入注入全文并称为检索结果。

政策问答不授权办理；更新前明确确认规则不等于可信确认令牌。真实航司政策与模拟执行政策仍须隔离。现有4次模型/6次工具及请求累计预算不因RAG放宽；无额外路由、翻译、总结或隐藏模型调用。

## 首次准备与只读复核

```sh
python -B experiments/airline_rag/prepare_policy_v1.py
python -B experiments/airline_rag/prepare_policy_v1.py --check
```

脚本复用并校验冻结v0纯函数及产物；首次运行拒绝已存在输出，同时写独立 `evidence/airline-rag-v1-20261114/preparation-check.json`。--check只读，不修改候选或证据。旧prepare_policy.py、retrieval.py、run_baseline.py及旧evidence均不修改；不得拿旧run-manifest声称已验证v1，后续需要独立评测入口/证据。
