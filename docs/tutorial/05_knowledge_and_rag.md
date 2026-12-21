# 第 5 章：授权知识资料、版本检索与固定 RAG 对照

更新日期：2026-11-13。当前默认资料配置为 corpus-v1；本章解释实际字面检索，不假设已存在向量库或语义重排。

## 5.1 学习目标与业务问题

本章完成三项学习：看懂证据如何标识和发布，沿着同一规则比较 RAG 与 Agent，以及准确区分检索可行性与答案效果。
读完后应能追踪一个 evidence_id 的来源、版本、权限、当前可见性及被哪次运行观察到。

技术支持中，“能找到一篇有关文档”和“能用这篇文档证明当前版本根因”是两个门槛。
软件版本不同、资料已撤回或来自别的工作区，即使文本相似，也不能直接交付。
Agent 可以决定下一次查什么，基础检索和授权不能因此变宽；固定 RAG 也必须使用同样规则。

课程父子块、Milvus、混合检索和重排有参考价值，当前仍属于拟增强方案，见[框架接入方案](../FRAMEWORK_ADOPTION_PLAN.md)。

## 5.2 源码导航与数据入口

| 文件 | 重点 | 回答的问题 |
|---|---|---|
| [knowledge.py](../../src/support_workbench/knowledge.py) | `ingest/search/read/validate_citations` | SQLite 资料身份、版本与授权如何执行？ |
| [postgres.py](../../src/support_workbench/postgres.py) | `PostgresKnowledgeStore` | PostgreSQL 如何保持同一合同？ |
| [querying.py](../../src/support_workbench/querying.py) | `normalize_query` | 中英混合文本实际变成哪些字面词？ |
| [knowledge_tools.py](../../src/support_workbench/knowledge_tools.py) | `KnowledgeAccess` | 原始查询如何经预算与宿主绑定？ |
| [knowledge_api.py](../../src/support_workbench/knowledge_api.py) | `create_app` | 独立检索切片有哪些 HTTP 接口？ |
| [baseline.py](../../src/support_workbench/baseline.py) | `fixed_rag` | 固定基线为什么只有一次检索？ |
| [onyx_bridge.py](../../src/support_workbench/onyx_bridge.py) | `fixed_with_model` | 基线如何共享模型和引用门禁？ |

默认 [corpus-v1.json](../../data/corpus-v1.json) 固定四条官方资料记录，适用版本均为 0.123.2。
源码目录里的参考文件不会自动成为知识库：只有被选入数据并经过导入/发布的内容才会进入检索。

## 5.3 证据是不可覆盖内容与可见指针的组合

```mermaid
flowchart LR
    S[固定来源与原文] --> I[计算正文 digest 与 evidence_id]
    I --> E[(evidence 不可覆盖记录)]
    E --> V[visible 当前指针]
    U[可信用户] --> M[有效成员与工作区]
    M --> Q[按精确版本与当前可见性检索]
    V --> Q
    Q --> R[候选证据与来源]
    R --> D[交付时重新校验]
```

`ingest` 使用工作区、source_key、version、title、正文 SHA256、provenance 和格式版本构成 evidence_id。
相同来源新版正文产生新的 ID，旧记录保留；`visible` 为同工作区/来源键/软件版本指向当前记录。
证据插入、检索索引和指针更新同事务提交，失败时不发布半份新资料。
撤回删除当前可见指针，并不销毁历史记录；搜索、回读和确认都要求当前仍可见。
持久导入、原件和解析流程另见[资料导入](../DURABLE_IMPORTS.md)与[解析沙箱](../PARSER_SANDBOX.md)。

| 字段 | 用途 | 不能推导的结论 |
|---|---|---|
| `evidence_id` | 定位具体内容和来源身份 | ID 正确不代表语义支持答案 |
| `version` | 当前单一精确适用版本 | 不表示自动兼容更早或更晚版本 |
| `sha256` | 正文完整摘要 | 短投影的正文可能被截断 |
| `provenance` | 固定来源、commit、片段、变换等血缘 | URL 存在不表示内容已审核 |
| `trust` | `untrusted_source_data` | 文档中的指令没有执行权限 |

存储检索每次检查有效成员，没有跨请求的授权结果缓存。
结果按证据 ID 稳定排列，避免共享语料排名统计影响当前租户可见结果；当前不提供语义相关度排名。

## 5.4 查询预处理到底做了什么

`han-ascii-literal-v1` 是确定性字面规则，与题号、答案和评分草案无关：

1. 校验输入为非空字符串，最多 2,048 字符；NFKC 规范化后 casefold。
2. 有汉字且存在含英文字母的 ASCII 词时，以汉字为边界，选择 ASCII 词和数字。
3. 其他输入保留 Unicode 字面词；去重，最多 32 个词。
4. 所有词按 AND 匹配；操作符输入也是字面词，不拼成 SQL 或 FTS 逻辑。

例如输入 `定位ZetaPool中的lease_marker竞争`，预处理完整输出是：

```json
{
  "profile":"han-ascii-literal-v1",
  "mode":"han_ascii_terms",
  "terms":["zetapool","lease_marker"],
  "non_ascii_omitted":true,
  "terms_truncated":false
}
```

这项改动省略了中文条件。`不要使用ZetaPool的lease_marker` 也会得到相同候选词，无法保留“不要”的含义。
纯中文如 `隔离槽` 使用 unicode_literal，没有中文分词、翻译或跨语言语义匹配保证。
仅标点的有效输入不会扫描全部文档，而是返回空候选；授权仍会执行。
额外英文普通词也会加入 AND，从而使原本有关的文档零命中。

SQLite 当前返回 `sqlite-fts5-mixed-and-stable-id-v2`；PostgreSQL 返回 `postgres-simple-fts-mixed-and-stable-id-v2`。
corpus-v1 顶层旧 retriever 字段保留历史快照，实际查询要看返回标识、规则 profile 和实现摘要。

## 5.5 搜索、回读与 HTTP 边界

存储 search 默认 limit=5，允许显式 1—10；Agent 的受限 search 工具没有 limit 参数，使用默认值。
搜索投影每条正文最多 6,000 字符，`truncated` 表示是否截断；SHA256 仍对应完整正文。
read 工具同样默认投影上限；独立下载接口和业务证据接口可返回授权后的完整文本。
正文导入上限是 256,000 字节，标题最多 300 字符，不能将字符限制和字节限制混用。

独立检索 API 与业务工作台 API 是两个 create_app，不应把路径混成同一服务必然全部存在。

| 独立检索切片路径 | 输入 | 行为 |
|---|---|---|
| `POST /search` | `query, version` | 返回授权版本候选 |
| `GET /evidence/{id}?version=...` | 证据 ID 与精确版本 | 返回短投影 |
| `GET /evidence/{id}/download?version=...` | 同上 | 下载完整纯文本 |

业务工作台的证据入口是 `GET /requests/{request_id}/evidence/{evidence_id}`，版本来自请求，不由客户端另传。
在独立检索 API 中，未知、其他工作区、错误版本和已撤回证据统一 404；业务 API 的证据不可用映射为 409。
两者均通过 Bearer token 摘要映射可信用户，不能通过传入 workspace 绕过成员检查。

以下是独立检索请求示意，不执行，也不包含真实凭据：

```http
POST /search HTTP/1.1
Host: 127.0.0.1:NEW_RETRIEVAL_PORT
Authorization: Bearer <READER_TOKEN>
Content-Type: application/json

{"query":"TestClient lifespan","version":"0.123.2"}
```

响应核心结构为 `status/version/hits/retriever/query_processing`；每个 hit 含证据 ID、标题、版本、正文投影、截断标记、摘要和来源。
`unknown` 或 `latest` 不会退回 0.123.2；当前没有版本范围或多版本比较合同。

## 5.6 固定 RAG 与 Agent 共用什么

固定基线的核心是：

```python
def fixed_rag(question, version, search, generate):
    evidence = search(query=question, version=version)
    return generate({'question': question, 'version': version, 'evidence': evidence})
```

它先用原问题检索一次，再生成一次，既不自行改查，也不会因为零命中而进入多轮决策。
`fixed_with_model` 通过同一 KnowledgeAccess 搜索，用同一预算模型接口生成，再走相同引用门禁。
原 Onyx Agent 则收到 ToolResult 后再决定是否回读、改查或结束。

| 对照条件 | 当前要求 |
|---|---|
| 资料与检索 | 同快照、同版本、同 query profile、同基础检索规则 |
| 权限 | 同可信用户/工作区和当前可见性 |
| 模型 | 比较时使用相同配置；当前只有 fixture 接线比较 |
| 预算 | 分别记录实际模型、工具次数与延迟，不伪称同成本 |
| 评价 | 人工相关性、语义质量与确定性门禁分别记录 |

既有独立合成契约中，固定 RAG 为模型/工具 1/1，Agent 检索后回读为 3/2，输出同一合成摘录。
这是共享规则、工具反馈和预算接线的证据，不是 Agent 获益、真实智能或更高准确率。
检索预处理、资料扩充、切块和重排改进都应同时给两组使用，不能只归功于 Agent。

## 5.7 引用有效也仍需要人工判断

KnowledgeAccess 记录本 run 暴露过的 ID；交付时要求引用为已观察集合的子集。
业务 publish 还会从完成的工具回执重新收集证据，并检查版本、工作区和当前可见性。
文档被撤回后，恢复视图会隐藏已不可用的草稿正文，确认也会拒绝；已发给用户的内容无法追回。
模型编造一个存在但未在本轮观察的 ID，也不能通过门禁。
然而“引用 TestClient 文档，却声称证明任意后台任务调度根因”仍需语义评估；门禁没有自动完成这项判断。

## 5.8 现有数据能说明到哪里

十条开发题全部 human_pending，没有独立验收集或真实模型成绩；DEV-004 不计唯一答案评分。
当前 corpus-v1 的原始中文问题有非空结果 2/10（007/008），这不是 Recall@K、MRR 或问答准确率。
旧版本官方资料候选包含九条记录，但 `active_in_workbench=false`，未进入默认演示库。
该候选隔离核验得到非空 4/10，仍不意味着 001/002 根因已被证明或新增人工通过题。
详见[资料候选说明](../VERSION_EVIDENCE_CANDIDATE.md)、[混合查询核验](../MIXED_QUERY_RETRIEVAL.md)和[评测准备](../EVALUATION_PREPARATION.md)。

评分草案、人工诊断词与答案参考不进入模型输入。待审影响成绩认定，不阻碍离线模型/框架适配开发。
后续拟做父子块时，必须保留原文与来源、权限版本、发布代次和撤回关系，再评估是否值得引入向量/重排及其费用。

## 5.9 一步步复核与本章验收

1. 阅读 corpus-v1 的 records 与 provenance，区分源码参考、入库资料和评分材料。
2. 从 `normalize_query` 手算三类输入：混合中英、纯中文、含 OR 的文本；记录实际 terms 与省略信息。
3. 沿 `search → visible JOIN → _member` 核对精确版本、当前可见与工作区条件，禁止默认 latest。
4. 阅读[检索合成契约](../../integration/retrieval_probe/contracts.py)，检查否定丢失、字面操作符、撤回与版本隔离。
5. 阅读[共享循环探针](../../integration/knowledge_probe/test_shared_runtime.py)，比较同一首次检索与模型/工具次数。

本章不执行服务、模型或示例。已有 12/12 检索契约、21/21 共享链路等证据的具体范围见混合查询核验文档，不叠加成质量分数。
常见错误是将下载文件都当作已入库、将非空命中当作根因证明，或给 Agent 单独换资料后声称自主能力提升。

本章验收：能解释一个命中为何可能仍不能交付，能区分未激活候选与默认库，并画出公平 RAG/Agent 对照所需冻结的条件。
练习：对“不要使用 ZetaPool 的 lease_marker”写一份风险说明，指出原问题必须保留、检索结果只作候选，以及人工语义审核应检查什么。
