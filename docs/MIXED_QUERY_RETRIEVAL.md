# 共用检索：中文描述中的英文标识符

2026-11-07。修复原始中文问题包含英文 API 名时被全部中文词段阻断的情况。固定 RAG 和原 Onyx Agent 的工具都通过同一个 `normalize_query` 和已授权存储适配器处理查询；固定 RAG 仍是一次检索、一次生成，Agent 原循环未替换。

## 实际规则与边界

[querying.py](../src/support_workbench/querying.py) 的 `han-ascii-literal-v1`：

1. 查询最多 2,048 字符；NFKC 宽度规范化、casefold。
2. 同时存在汉字和含英文字母的 ASCII 词时，把汉字作为边界，取 ASCII 词/数字，按字面 AND 查询；重复词去重，最多 32 项。没有读取题号、预期答案、评分草案或英文诊断词。
3. 不满足混合条件时保留 Unicode 字面词，包括纯中文。纯中文没有分词、翻译或跨语言语义检索保证。
4. 不增加检索重试、模型调用、同义词或放宽版本。权限、工作区、精确版本、当前可见性在原存储查询中继续执行，结果仍按证据 ID 稳定排列、K≤5（已有接口允许显式 K≤10）。

例如 `定位ZetaPool中的lease_marker竞争` 以 `zetapool AND lease_marker` 搜索；`看看 ＺｅｔａＰｏｏｌ 的 ＬＥＡＳＥ＿ＭＡＲＫＥＲ` 得到相同词。英文查询保留字面词，`OR` 等输入也只作为词，不成为 SQL/FTS 操作符。纯中文 `隔离槽` 能命中包含同一字面词段的中文测试文档；这不表示已经具备中文分词。

**省略中文会丢失限制、否定和关系。** `不要使用ZetaPool的lease_marker` 仍会返回这些词的候选资料，不能把结果解释为理解了“不要”。中英混合句中的额外英文普通词仍可能阻断 AND 匹配；非 ASCII 标识符、仅中文描述或仅含数字的中英问题也可能没有结果。它是一项范围明确的字面检索修复，不是翻译器、语义排名或完整多语检索。

返回结果新增 `query_processing`：规则版本、实际词、处理模式、是否省略非 ASCII 内容、是否截断。受限工具说明也明确候选不等于语义支撑；原始用户问题仍传给模型，引用语义依然待人工判断。普通日志不新增问题/词列表输出。

SQLite/PostgreSQL 分别标识 `sqlite-fts5-mixed-and-stable-id-v2`、`postgres-simple-fts-mixed-and-stable-id-v2`。只改查询预处理，未改变文档字节、证据 ID、索引存储或 SQL 迁移，无需重新标注资料版本或重建已有索引。

`corpus-v1.json` 顶层旧 retriever 字段是初次构建的历史元数据，未改写该固定数据快照；实际查询以返回结果中的 v2 标识、规则版本与审核包实现摘要为准。

## 诊断结果与对照范围

| 相同四章节资料、相同精确版本 | v1 原记录 | 当前 v2 |
|---|---:|---:|
| 十条原始中文问题有非空结果 | 0/10 | 2/10 |
| 人工英文诊断词有非空结果 | 2/10 | 2/10 |
| 正向资料候选 007/008 的原题 | 0/2 | 2/2 |

当前 007/008 各命中一条同版本官方资料，其余八条仍因版本/资料缺口等返回空。原始记录 [v1 review-packet](../evidence/evaluation-preparation-final/review-packet.json) 保留；当前 [v2 review-packet](../evidence/mixed-query-evaluation-release/review-packet.json) 使用相同原题/评分草案/资料，不给模型附加人工英文词。

这些是非空计数，**不是 Recall@K、MRR、问答准确率或 Agent 胜率**。两题仍为助手自拟开发候选，全部十题 human_pending，未产生人工相关性标签、语义评分或独立验收集。固定 RAG 同样获得本修复，不能只给 Agent 使用后宣称自主改写或效果提升。

## 已执行验证

| 范围 | 结果与证据 |
|---|---|
| 独立 synthetic 标识符，两种存储同契约 | [12/12，3.637 秒](../evidence/mixed-query-first/retrieval-tests.log) |
| 原共享检索/模型网关/权限 | [21/21，9.242 秒](../evidence/mixed-query-shared-regression/tests.log) |
| PostgreSQL 原业务、状态与重启 | [38/38，18.479 秒](../evidence/mixed-query-postgres-regression/tests.log)，[清理/重启结果](../evidence/mixed-query-postgres-regression/result.json) |
| 新审核包、输入隔离和审核阻断 | [6/6](../evidence/mixed-query-evaluation-release/evaluation-tests.log) |
| 新镜像完整容器与页面/故障回归 | [22/22，83.461 秒](../evidence/mixed-query-container-release/tests.log)，[镜像内实际查询](../evidence/mixed-query-container-release/mixed-query-image.json)、[清理](../evidence/mixed-query-container-release/cleanup.json) |

独立契约只使用 `ZetaPool` / `lease_marker` / `隔离槽` 等合成资料，没有加载十题或评分文件。覆盖相邻中英标识符、大小写/全角/数字、全部词必需、操作符/SQL 字面处理、纯中文/空查询、授权/撤回/版本不回退、32 词上限和零命中不隐藏重试。两个存储的原循环替身对照保留 [SQLite trace](../evidence/mixed-query-first/sqlite-mixed-shared-trace.json)、[PostgreSQL trace](../evidence/mixed-query-first/postgres-mixed-shared-trace.json)：相同原始混合问题和首次检索结果，固定 RAG 1 模型/1 工具，Agent 3/2。替身按反馈回读后输出同一合成摘录，只证明接线与预算，不证明真实自主决策或同成本收益。

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_query_probe.sh evidence/mixed-query-NEW
sh scripts/run_evaluation_preparation.sh evidence/mixed-query-evaluation-NEW
```

复用探针只创建本项目全新 512 MiB PostgreSQL、禁网 namespace、独立凭据/卷，不发布端口，结束清理。模型为明确替身；真实模型调用 0。纯查询规则不依赖外部模型或新安装的依赖。

## 审核、镜像与下一步

新的审核包增加查询规则和三份检索实现 SHA256。审核检查拒绝没有实现绑定的旧包或代码已改变的包；旧 v1 文件保留为诊断历史，不能沿用它的声明审核新检索行为。当前 [review-decisions.json](../evidence/mixed-query-evaluation-release/review-decisions.json) 全部待审；[model-inputs.jsonl](../evidence/mixed-query-evaluation-release/model-inputs.jsonl) 仍只有问题与版本，真实调用提案仍未授权。

本地使用缓存基础镜像/现有依赖重新构建 [新镜像](../evidence/mixed-query-image-build/image.json)，ID `sha256:2c112bbc29c03992d87b441c7c0bd11d47375079c9e674f99a6ab0347207f077`，706,800,229 字节（约 674.1 MiB）。与旧镜像应用文件相比只新增 querying.py，修改两个存储查询和工具说明；见 [文件差异](../evidence/mixed-query-image-build/source-diff.json)。构建禁网、不拉镜像、不安装依赖；旧构建记录保留。

收尾保护核验发现：Docker 替换唯一可变标签后，旧 `dd9d…` 外层镜像 ID 已不可直接访问，原“旧镜像保留”的判断不成立。[失败记录](../evidence/mixed-query-image-preservation/incident.json) 保留。已在临时构建目录按旧 SHA256 清单恢复全部 114 个应用文件并从缓存重建，未改当前源码/指针/业务状态。容器内摘要及 v1 检索行为验证通过；旧平台 manifest/config 摘要与重建结果完全一致，[等价核对](../evidence/mixed-query-image-preservation/platform-equivalence.json)。外层 index/attestation ID 不同，**没有恢复原外层 ID**；可访问的旧版快照为 `support-workbench-runtime:before-mixed-query`，`sha256:9a8430a55c2643b26f5dafc7dcdc7a08765257f59bc4b392176b9cd30f0795b1`，见 [恢复记录](../evidence/mixed-query-image-preservation/recovery.json)。不能自动用它改写旧实例固定 ID。

[构建器](../scripts/build_runtime_image.py) 已补“覆盖可变标签前保留上一版独立标签并核对 ID”，缺失或身份不符则停止。实际标签替换/非法身份/缺失镜像检查 [3/3](../evidence/mixed-query-image-preservation/tests-final.log)，只处理本项目临时标签；当前已验证的新镜像也有独立 retained 标签。这不增加自动升级或数据库降级能力。

现有 18182/18186 宿主实例没有重启或迁移，不据新源码给其补记新规则。后续新启动必须使用匹配的新镜像/源码；旧固定镜像实例仍按自身状态与摘要检查处理，不绕过校验热升级。下一步是人工核准当前审核包、补足其他题的版本资料，并在明确供应商/token/费用预算和单独调用授权后接真实模型对照。纯中文语义检索及更大独立题集仍未实现。
