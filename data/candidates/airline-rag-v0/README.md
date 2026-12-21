# 航空政策 RAG 离线候选 v0

2026-11-14（Asia/Shanghai）。candidate_only；未激活、未接入当前应用；没有模型、embedding、网络或上游代码执行。独立脚本仅依赖 Python 标准库。

## 来源与适用范围

- 上游：Sierra Research `tau2-bench@c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`，MIT；原版权与许可见 `source/LICENSE`。
- 原政策：`reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md`；SHA256 `10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4`。准备器先核对 capture-manifest 的 commit、固定 URL、长度及摘要。
- 原件 `7676` UTF-8 字节、`7676` 字符，原样保留。policy_version 为 `tau-airline-c06b07dd7c4d-10dc05254215`。
- authority_kind=benchmark_policy。这是公开模拟环境的执行规则，不是现实航司现行条款；政策生效/失效日期未知。
- `2024-05-15 15:00:00 EST` 只表示上游固定场景时钟，不是政策生效日期，不转换为当前时间。

## 文件与读取边界

| 文件 | 内容与用途 |
|---|---|
| `source/policy.md` | 原件，只做来源核验；本候选没有自动将全文注入模型。 |
| `corpus/parents.jsonl` | 6 个父章节，最大 1673 字符，均严格小于当前 6000 字符投影上限。 |
| `corpus/children.jsonl` | 14 个子片段，最大 892 字符；原文连续覆盖、无重叠，保留父章与标题路径。 |
| `development/inputs.jsonl` | 16 条中英开发问题，仅 case_id 与 input；case_id 为内部关联，模型消息只取 input。 |
| `review-only/annotations.jsonl` | 8 个问题族、每族中英各一条；拟答案检查点、相关父章及原文锚点，只供人工审阅/评分。 |
| `manifest.json` / `validation.json` | 来源、白名单、文件摘要与静态自检结果；不代表检索或模型成绩。 |

仅 `corpus/parents.jsonl`、`corpus/children.jsonl` 在候选索引白名单；这是层级数据，不应把父子块当作两套无区别重复文档。原文、开发问题、review-only、README、manifest、validation 均不得被目录递归导入检索索引。当前没有导入应用。

字符偏移以 Python Unicode code point 计、从0开始、右端不包含；UTF-8字节偏移单独计算、从0开始、右端不包含。行号从1开始且两端包含。父子文本及审阅用原文锚点均可精确回到原件；stable evidence_id 绑定固定源SHA与原文区间，不承诺跨政策版本保持同一个ID。

## 开发样本与尚未验证的内容

全部16条是由 AI 起草的 synthetic 开发样本，标记为 development、human_pending，没有人工批准金标或独立验收集。中英文同族不能拆到不同评测分组；尚未验证中文检索表现。8族覆盖basic改航班与保持航班改舱、端点/全程同舱、保留航段与差额、登记付款、更新前确认、乘客/行李/保险边界、取消保险问答、真实航司/实时余座无答案。

规则答案来自原文，但本候选不自动授权订单办理，也不把政策文本的yes等同于可信确认令牌。取消/行李/乘客问题仅用于政策问答，不能据此扩大已提议首版范围。没有实际订单/库存工具，不回答实时价格或余座。

本轮不实现BM25、向量或重排，也不报告Recall、准确率或Agent收益。一份约7.7KB文档不能证明向量/重排优势。后续可用全文上下文作独立对照，但不得预先塞入本文件的模型输入并称为RAG检索。

固定RAG/Agent须共用政策快照、权限、检索器及模型配置；全上下文、固定检索和Agent分别记录输入范围、实际调用与费用。现有每run 4次模型/6次工具限制不因RAG增加而放宽：3次顺序工具反馈再最终输出通常已用完4次模型，政策检索、回读、订单、航班、报价不能默认都能顺序跑完。上下文准备与工具执行须可计数；不得加隐藏路由、总结或重试调用。

## 本地准备与只读复核

```sh
python experiments/airline_rag/prepare_policy.py
python experiments/airline_rag/prepare_policy.py --check
```

从项目根目录执行。第一条只允许首次生成，输出目录存在即拒绝；不会覆盖已有候选。第二条只读重验来源、所有产物摘要、片段/问题及静态验证报告。删除或保留候选由使用者决定，准备器不会清理或迁移当前数据、状态、密钥或端口。
