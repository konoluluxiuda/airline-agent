# 新提供保险 Agent 项目的框架复核

2026-11-13（Asia/Shanghai）。范围：静态源码、固定依赖包源码、公开官方文档及本机资源读取。**可作为 LangChain/LangGraph 运行时替代候选；本轮没有替换当前 Onyx 底座，也没有完成候选运行验收。**

后续资料补充：已读取新下载的 Day01—Day11 讲义，详见[下载完整性检查](COURSE_DOWNLOAD_COMPLETENESS.md)。Day06/Day09/Day11 确有 Context、保存方案、引用及人工中断/恢复的教程和示例；下文“源码尚未实现”的判断限定于原 `07.项目源码.rar` 快照，不能扩大为课程没有讲这些能力。新教程尚未自动合入候选源码或当前工作台。

重新上传核对：Day11 新包校验通过，主要为配图编号调整。用户确认官方未提供独立智能客服接口文档，已撤销“缺少这份文档”的判断；六个会话/聊天路由及前后端协议已直接从源码整理为[接口参考](CANDIDATE_CHAT_API.md)，不再以独立说明缺失为开发阻碍。

复用准备已完成：选择性解压 82 个文件到 `reference/course-reuse-20261113/`，包含前后端源码、清除历史输出的七个 Notebook、Day11 和部署参考，详见[复用材料说明](COURSE_REUSE.md)。所有材料仍处于待适配状态，未安装课程依赖、运行其应用或替换现有底座。

结论：值得借用 Agent 循环、模型适配和图状态的组织方式，优先做可替换运行时的小切片；不建议整套保险商城搬入技术支持工作台。现有工作台的权限、派发预算、持久任务、修订隔离和审核交付仍有复用价值。真实模型表现需要之后另行获准的同条件对照，换框架本身不能证明提升。

## 资料范围与可复核性

- 原始资料为工作区 `资料.zip`，6.84 GiB，9 个 RAR。只从 ZIP 取出 `04.课前代码.rar`、`07.项目源码.rar`、`09.拓展资料.rar`，合计约 37.4 MiB；没有解压虚拟机、镜像、SSH 客户端、模型或其它软件。
- `07` 选择性读取应用源码、配置结构、SQL、前端源文件、依赖声明和锁文件；原始 `.env`、Notebook 输出、PDF、已编译文件与前端构建产物不进入执行环境。`04` 补充读取旧聊天机器人部署和身份相关文件；它是另一个 MySQL 聊天机器人，不能当作保险应用已接好的身份服务。
- `09` 目录仅见 BGE-M3 介绍 PDF，本轮不需要阅读或抽取正文。
- [飞书说明](https://my.feishu.cn/wiki/C3BywxnLViqBrEkJ1gvcxtccnMe) 在本环境返回 302，跳转飞书登录；公开网页读取工具也未取到正文。因此**尚未核验飞书完整说明**，不能判断其中是否另有后续章节、源码或授权条款。后续可补充公开可读链接或本地导出文档。
- 存档中的安装、启动、填写 API Key 等文字只作为项目资料，没有据此运行命令或调用模型。

快照与 SHA256 清单位于 [复核目录](../reference/framework-review-20261113/)。其中 `source-manifest.json` 记录首批 65 个文件；锁文件另由 `dependency-snapshot.json` 绑定，补充文件由 `supplemental-manifest.json` 绑定；`review-audit.json` 记录读取范围。42 个应用 Python 文件通过 AST 解析，只能证明本机解析器可以读取其语法，不能证明依赖可安装、服务可启动或功能通过。

## Agent 循环、停止与恢复

| 项目 | 已读到的实现 | 判断 |
|---|---|---|
| 模型与工具 | `insurance_advisor.py:20` 使用 `init_chat_model`，`create_agent` 注册 `query_candidate_products` 与 `retrieve_insurance_clause`。 | 有真实模型接入代码和工具循环入口；本次未实际调用。 |
| 循环语义 | 锁定 LangChain 1.3.14 的 `agents/factory.py:933`：模型产生工具调用，工具结果加入消息，再调用模型，无工具调用时结束。 | 满足我们需要的循环形式；尚不能证明该项目实测会改写查询或得到更好答案。 |
| 外层流程 | `orchestrator.py:82` 的图先做意图路由，再进入咨询、闲聊、理赔、人工或兜底分支，各分支连到 END。 | 路由和多个节点不单独构成 Agent 完成证据；咨询分支内部的工具循环才是关键。 |
| 停止边界 | 项目没有配置模型/工具调用限额 middleware、明确 deadline 或 SDK 重试策略。固定 `create_agent` 源码 `factory.py:1780` 默认 `recursion_limit=9999`。 | 有框架递归防护，但不等于业务预算；不能依赖默认值控制费用。闲聊两轮限制也不是咨询 Agent 的调用限额。 |
| 状态持久化 | `infra/checkpointer.py:24` 创建 `AsyncPostgresSaver`；外层 compile 注入 saver，子图使用 `checkpointer=True`，请求按 thread_id 运行并读取历史。 | 已接入图 checkpoint 的代码路径；未运行验证崩溃恢复、并发同线程或子图状态。 |
| 人工暂停/恢复 | 前端 `AdvisorPage.tsx:267` 可以提交 decision；后端 `ChatRequest` 只有 thread_id、message，`chat/service.py:28` 只传新 HumanMessage；未见 `interrupt()` 或 `Command(resume=...)`。 | 当前快照的前后端协议不完整，不能把审批界面当作已完成暂停/恢复。仅 decision 的请求缺必填 message；这里是源码契约判断，未做 HTTP 实测。 |
| 转人工与理赔 | `orchestrator.py:66` 理赔返回“尚未完成”；`:74` 人工分支仅返回已转人工的文本。 | 未见人工队列、分配或处理状态的后端实现，不能视作实际转交。 |

固定包来自 PyPI：LangChain 1.3.14 wheel 139,560 字节、LangGraph 1.2.10 wheel 247,753 字节，均按发布元数据 SHA256 核对，只解包读取相关源码，没有安装。清单见 `framework-source-manifest.json`、`package-verification.json`。这可避免把官网最新功能直接归到项目的锁定版本。特别是官网现有 `interrupt(response_schema=...)` 功能要求更高的 LangGraph 版本，不能套用到该锁文件。

框架本身确有模型/工具限额及人工中断扩展点，固定包中也有相应 middleware。但它们没有被这个项目启用，框架计数也不能直接代替跨进程派发账本和 SDK 实际重试计数。官方 [Agent 说明](https://docs.langchain.com/oss/python/langchain/agents)、[中断说明](https://docs.langchain.com/oss/python/langgraph/interrupts) 同时指出工具反馈循环与 `Command(resume=...)` 的用法；恢复会重进中断节点，副作用仍须幂等。

## 与本项目六类工程要求的差距

| 要求 | 候选源码中已有 | 仍需开发或验证 |
|---|---|---|
| 并发 | 异步 HTTP/SSE、SQLAlchemy 连接池、checkpoint 连接池。 | 未见执行并发/排队上限、同请求互斥、同 thread 修订冲突处理；图内路由和闲聊使用同步模型 invoke，其并发开销待测。 |
| 存储 | PostgreSQL 会话及父块、checkpoint，Milvus 子块；Compose 含 MinIO。 | 导入先删旧 Milvus 子块再写新块，之后独立 PG 事务替换父块；中途失败可能出现不一致。未见不可变资料版本、发布指针、撤回/引用门禁或恢复验收。MinIO 作为 Milvus 组件不等于已实现业务原件管理。 |
| 分布式 | 服务与数据库等组件分离，图状态写 PG。 | 未见 API/执行 Worker 持久任务、租约/owner fencing、接管及未知派发不重放协议；checkpoint 不自动提供这些保证。 |
| 异常兜底 | 意图识别异常转 fallback，统一业务异常返回，连接池等待配置。 | 未见端到端 deadline、429/超时的明确重试与计费规则、取消后的提交隔离、检索/重排降级验收。 |
| 可观测性 | structlog、SSE、意图识别日志。 | 未见派发/任务/attempt 贯通、预算余量、完整工具行动审计、费用统计和观测出口故障测试。配置 merge_contextvars 的注释不能当作实际已绑定 trace。 |
| 权限与沙箱 | 会话查询按 user_id、thread_id 检查归属。 | chat 和会话接口直接接收客户端 x-user-id；所附 Nginx 未见清洗并重建可信身份，保险后端未见 JWT 验证。产品检索按 product_id 过滤，未见工作区/角色、软件版本与资料可见性约束；也未见受限解析沙箱。 |

以上“未见”限于所提供快照，不断言飞书未能读取的后续章节也没有实现。

## 检索与数据是否值得借用

源码 `rag/__init__.py` 配置本地 Ollama `qwen3-embedding:0.6b`、Milvus dense/sparse、中文 BM25；`retriever.py:28` 查询子块后回读 PG 父块，并配置阿里 `gte-rerank-v2`。这些是有价值的检索候选设计，**尚未验证组合兼容性、召回效果或重排服务可用性**。

技术支持场景必须把 product_id 条件改为宿主控制的工作区、可见性、精确软件版本与不可变资料标识，并返回可核验的证据 ID、来源和版本。当前工具只返回章节路径与内容，没有当前工作台的交付门禁。父子块方案可以试用，但不应直接替换现有授权和版本契约。

`rag/pipeline.py:77` 先调用远端 MinerU 解析 PDF，再让模型优化整份 Markdown。这不是纯本地无调用导入；提示词“不要修改条款”也不能证明内容保真。技术文档导入需保留原文、转换来源和校验，不能直接把模型改写后的正文当成无损官方快照。

保险 PDF 和商城 SQL 不适合直接并入当前 FastAPI 题集；没有可比的固定 RAG 对照或真实模型质量结果。保留当前开发样本、资料/评分隔离与固定 RAG，候选 Agent 和对照使用同一资料、模型、身份、基础检索及预算记录。

## 依赖与本地成本

- 项目 `pyproject.toml` 和锁文件要求 Python >=3.14；当前工作台隔离环境是 Python 3.13.5，未安装 LangChain/LangGraph，FastAPI 0.133.1。候选锁定 FastAPI 0.141.1、LangChain 1.3.14、LangGraph 1.2.10、checkpoint-postgres 3.1.2、pymilvus 3.0.1，共 141 个锁文件包记录。
- 这五个核心固定版本均在 PyPI 返回有效发布元数据。LangChain/LangGraph 自身 Python 最低要求是 3.10，因此**原项目的 3.14 要求不等于框架只能用 3.14**。如只取运行时，仍需在全新环境重新解析最小依赖并核验 SSE/事件 API，不能直接覆盖现有环境或任意降低原锁文件要求。
- Compose 声明 PostgreSQL、etcd、MinIO、Milvus、Attu 五个服务；Agent API、React 前端和 Ollama 仍另有运行需求。所附前端 README 的 `docker compose up frontend --build` 与此 Compose 的实际服务清单不匹配，不能据此宣称整套一键启动已经成立。
- 本轮读取本机总内存 15,568 MiB、可用 9,226 MiB，磁盘可用约 587 GiB；这是一次主机快照，未启动候选服务或量测其峰值。
- Milvus 官方当前 [Standalone 要求](https://milvus.io/docs/prerequisite-docker.md) 列出内存最低 8 GB、建议 16 GB，数据量会影响需要。它不是该资料包的小库实测占用，也不能直接与容器限额相加当成绩；但在保留既有项目的本机上，足以构成不直接启动整套服务的资源理由。
- 聊天使用 DeepSeek API，检索使用本地 embedding 及远端重排，导入使用 MinerU 及模型整理；路由本身也可能调用模型。这些都要纳入请求与导入预算，而不只是计算咨询 Agent 节点。未核对供应商单价，也未使用包内配置进行任何调用。

## 建议的采用范围与下一步

建议先开发**独立的 LangGraph 运行时适配实验**，暂不变更当前 `BASE_DECISION.md` 的已选底座：

1. 保留现有 API、PG 业务事实、任务队列、权限、派发账本、审核工单和解析隔离，提供统一运行时接口，让 Onyx 与 LangGraph 都可接同一模型/工具网关；基线继续单次检索生成。
2. 候选只注册 `search_knowledge`、`read_evidence`，宿主注入可信身份、版本、run/revision，不向模型开放身份或预算修改。默认关闭供应商隐式重试，实际派发前预占，未知结果不重放。
3. 先以可控模型替身核对工具反馈、改写查询的消息路径、4/6 调用上限、重复行动停止、取消/新修订、明确中断与恢复，以及重进节点不重复副作用。这些只能证明工程机制，不能证明模型自主能力。
4. 用本地假 HTTP 供应商核对真实适配器的工具参数、流式事件、429、超时和连接中断计数；不读取课程 `.env`，不复用第一项目密钥、状态或端口。
5. 通过上述机制与资源检查后，再判断是否把 LangGraph 升为主运行时。真实模型小批量对照仍需独立配置和明确费用授权，框架更换不自动获得调用许可。人工评分待审不阻碍这些离线开发。

父子块、向量/BM25、重排和 React 组件可分别作为后续实验；不应让它们成为先证明受限 Agent 循环的前置依赖。VM、完整镜像、模型包和保险条款包目前都不必解压。

PyPI 元数据显示 LangChain/LangGraph 使用 MIT；所检查的 `04`、`07`、`09` 归档中未见项目级 LICENSE/NOTICE。框架的开源许可不自动覆盖课程应用代码与资料，应用源码可公开复用的范围仍待说明文档或作者条款核实；当前没有发布或推送。

本轮仅新增本复核文档与参考快照。原工作代码、依赖环境、运行底座与演示服务未变更；未安装依赖、未启动候选服务，真实模型调用 0 次。
