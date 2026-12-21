# 共享检索与权限垂直切片（2026-11-07，Asia/Shanghai）

**已实现：固定官方资料入库、持久关键词检索、受限证据回读、HTTP 身份边界，以及固定 RAG / 原 Onyx runtime 共用的检索和模型预算适配器。21 项检查通过。** 生成模型仍是显式替身，不能称真实模型回答效果已验收；没有选择或部署完整 Onyx 应用栈。

## 新增实现及职责

| 文件 | 实现 |
|---|---|
| `src/support_workbench/knowledge.py` | SQLite 持久文档与成员表、FTS5、不可变证据 ID、当前可见版本指针、入库去重/替换/撤回、检索/回读/引用权限检查 |
| `knowledge_tools.py` | 服务端绑定身份与目标版本；工具白名单/参数检查；工具额度预占与回执；最终引用存在、已读取、当前授权、版本和请求修订检查 |
| `onyx_bridge.py` | 原 `AgentTool` 接口的两个工具；同时包裹 LLM invoke/stream 的预算网关；实际检索接入固定 RAG；没有另写 Agent 循环 |
| `knowledge_api.py` | 最小 FastAPI 查询/回读/下载入口；服务端 token 摘要→用户映射；用户→工作区/角色从数据库读取；模型/请求体不能指定可信工作区 |
| `scripts/build_corpus.py` | 从固定来源构建四个官方章节，展开引用的代码文件，保存路径、原文行号、摘要及来源提交 |
| `scripts/local_knowledge.py` | 独立本地库初始化及开发者查询；初始化拒绝覆盖已有库 |

当前采用 SQLite/FTS5 是可替换的本地接入适配器，便于验证权限和闭环；没有把 PostgreSQL、对象存储、Worker 要求删除。该代码是新增业务访问层，不是 Onyx 自带功能，也不证明 Onyx 社区鉴权已经覆盖这些边界。

## 资料范围与来源

`data/corpus-v1.json` 仅包含 FastAPI 官方固定提交 `3c54a8f07b70cdd40e3d81ea319e9fcccd2481d2` 的四个选择：

1. Testing Events / lifespan（含两段完整示例代码）。
2. Response Model / Add an output model（包含输出模型示例）。
3. CORS（含中间件配置代码）。
4. Background Tasks / Caveat。

没有把 `development.json` 的预期答案、社区解决线程或测试用的私有文档入库。快照精确标记为 0.123.2，不推断它对所有历史/未来版本都适用。新增四个 `docs_src` 文件已进入源清单；抓取时按文档目录相对路径尝试曾得到 404，改用仓库根 `docs_src` 后成功，所有 include 均已展开。代码仅作为检索数据，不执行。

发布资料保持上游 MIT 许可证和来源定位。测试里的私有 canary、提示注入、替换和超长文档均单独标记 synthetic，位于临时数据库，不属于官方知识库。题集仍为原来的 10 条开发候选、全部待人工审核；这四个章节不能代表已覆盖全部题目。

构建会校验每个原文/代码文件与固定源清单的 SHA256；正文转换记录在 provenance。脚本展开完整代码并忽略高亮显示指令，因此重复引用同一示例时可能重复代码；后续切片质量优化尚未做。

## 检索和授权契约

- FTS5 对文本提取的词做 AND 查询；查询中的 OR、引号、SQL 字符只按文字处理，不能改变 SQL 或授权条件。过滤条件包含服务端工作区、请求版本和当前可见证据。
- 当前按证据 ID 稳定排序；没有向量、混合检索、重排、BM25 质量评测或中文语义处理。中文问题若缺少能匹配英文资料的词可能零命中，不能以此声称已支持高质量中文检索。
- 证据 ID 包含工作区、来源键、版本、标题、正文摘要、provenance 与解析配置。重复导入相同资料复用 ID；新内容与索引、可见指针在同一事务中提交；旧内容仍保留但不可交付。
- 所有读取都重新检查成员有效性、工作区、版本和可见指针。没有共享查询缓存；HTTP 响应统一 `Cache-Control: no-store`。这不是缓存实现或缓存性能验收。
- 他人证据、未知 ID、失效 ID、错误版本在 HTTP 回读/下载均统一为 404；无凭据 401，已撤销成员 403。下载返回纯文本 attachment，不渲染资料中的 HTML。
- 模型工具只注册 `search_knowledge`、`read_evidence`。工具参数不能带 workspace/role；检索版本必须与宿主绑定版本一致；读取他人 ID 只返回 unavailable。
- 检索和普通回读最多提供 6,000 字符并标记 truncated，文档入库限制 256,000 字节；完整下载依然检查身份。这里的限制不是附件解析沙箱。
- 最终交付门禁只接受结构化 text/citations；引用必须是本运行见过的证据，再次确认请求修订、成员权限和资料可见性。它检查确定性属性，**不判断引用语义是否支撑结论**。
- 权限/可见性以数据库操作事务快照为检查点，已经返回的正文不能远程收回；最终检查后再发生的撤回仍需交付服务设计来处理。跨数据库的业务事务与资料事务尚未合并。

HTTP 接口已用 ASGI TestClient 和两组运行时随机凭据验证，没有创建监听服务，也没有将这些凭据写入磁盘。该身份适配器是项目本地接口，未对接 Onyx 用户会话。开发者 CLI 使用固定本地身份直接读库，属于可信本机运维入口，不能作为客户端认证方式。

## 原循环和固定基线的共享证据

见 `evidence/knowledge-probe-final/shared-comparison.json` 和 `shared-corpus-agent.json`。

| 模式 | 同一资料/身份/版本/模型替身配置 | 实际替身派发 | 实际工具执行 |
|---|---|---:|---:|
| 固定 RAG | TestClient lifespan 查询，0.123.2，alpha | 1 | 1 次检索 |
| 原 Onyx Agent | 相同输入和检索结果；搜索→回读→结束 | 3 | 1 次检索 + 1 次回读 |

两条路径命中并引用相同官方资料，模型替身用同一个策略函数读取实际工具返回。Agent 的三次决策由上游 runtime 调度，工具回执进入后续上下文。本次替身故意返回相同截取文本；**没有真实问答准确率，没有同成本提升，也没有 Agent 优于基线的结论**。

预算网关同时计数 invoke 与 stream；第五次模型调用在派发前拒绝；失败/结果未知保留预占额度。工具达到 6 次后拒绝继续执行。实际供应商 SDK 内部重试、流式响应中途新消息取消、完整业务终态映射仍须后续接入。

资料内扩大权限的文本只作为数据返回。检查让模型替身读到此文本后尝试 shell，原 runtime 拒绝未注册工具。此实验只验证宿主控制，不证明真实模型能识别所有提示注入。

## 首次失败、修正与结果

- `knowledge-probe-first/tests.log`：18 项，16 通过、2 失败。
- 替换测试修改正文但保留包含 lifespan 的标题，却断言 lifespan 不能命中；修正为查询只存在旧正文的 TestClient，同时将替换材料来源标为 synthetic。
- 查询转义测试预期 `" OR *` 零命中，但字面词 or 出现在授权文档中；修正为与字面 or 的检索结果一致，并核对无跨区 canary。没有放宽权限或隐藏命中。
- `knowledge-probe-retest/tests.log`：18/18 通过。
- 因新网关失败计数与超长正文边界仍未覆盖，再补第五次派发拒绝、未知派发保留预算、截断标记三项，`knowledge-probe-final/tests.log`：**21/21 通过**。没有重跑此前独立的 13 项数据/账本或 13 项 runtime 检查来累加成绩。

其他覆盖：真实源码 include 摘要、双身份检索/回读/直接下载、伪造请求字段/头、成员撤销、reader 写入拒绝、去重、替换、撤回、最终引用拒绝、精确版本、注入字面化、工具预算、数据库重开、新消息修订拒绝、固定流程和 Agent 共用检索、生成期间撤回后的交付拒绝。

测试在与前轮相同的断网命名空间及进程资源限制下运行；最终墙钟约 6.68 秒，time 报告最大驻留内存 123,708 KiB。这不是完整 RAG/Onyx 服务成本，也不是 1/5/20 并发容量测试。

## 可直接复核

独立资料库已创建于 `runtime/knowledge.sqlite`，约 96 KiB，初始四个可见章节。它不复用任何第一项目状态。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-onyx/bin/python scripts/local_knowledge.py search --query 'TestClient lifespan'
.venv-onyx/bin/python scripts/local_knowledge.py search --query 'TestClient lifespan' --version 0.135.1
# 新输出目录，不会覆盖旧失败记录
sh scripts/run_knowledge_probe.sh evidence/knowledge-probe-another-run
python scripts/validate_artifacts.py
```

第一条返回真实官方资料；第二条为空，不自动放宽版本。初始化记录、实际查询、错误版本查询分别在 `evidence/local-corpus-init.json`、`local-corpus-query.json`、`local-corpus-wrong-version.json`。没有启动网络端口。

## 仍未完成及下一步

当前闭环是带实际资料检索的离线工程链路。尚缺：业务请求/澄清状态的持久恢复、恢复后已见证据集合重建、工单草稿与版本绑定的人工确认、UI、Onyx 会话鉴权接入、PostgreSQL/对象存储/两个 Worker、完整部署资源测量和真实模型验收。

下一条业务链应先把支持请求、澄清补充与引用集合持久化，再将已核验引用组织成工单草稿，通过人工确认绑定版本和摘要、唯一幂等键建内部工单。继续复用原 runtime 与本次共享工具；不因需要界面/工单另换 Agent 框架。

本轮实现未提交，远程推送/发布为零，真实模型调用和新增模型费用为零；第一项目未修改。
