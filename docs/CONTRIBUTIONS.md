# 上游复用、依赖与新增实现

本表描述可核对的代码归属和接入工作，不把上游功能归为自研，也不代表使用者个人独立完成了全部代码。项目以固定 Onyx 原 runtime + 独立业务宿主为底座，当前模型效果未验收。

## 复用与新增边界

| 部分 | 代码位置/来源 | 本项目实际工作 |
|---|---|---|
| Agent 循环、消息/工具调用推进、原生停止及暂停恢复 | `reference/onyx/backend/onyx/agents/`，固定 `a757433ddef3b75a4286e026ee943c6bc63950bc` | 使用原 `Agent`，接入自定义传输网关和两个受限工具；没有改写或 monkeypatch 调度循环。 |
| 模型/工具接口及取消、tracing 类型 | 同提交的 `onyx/llm`、`onyx/tracing` 等必要导入模块 | 为独立宿主身份、预算和交付做适配；不启用原默认 SearchTool、真实供应商、MCP/子 Agent 或代码解释器。 |
| 业务运行及预算 | [guard.py](../src/support_workbench/guard.py)、[onyx_bridge.py](../src/support_workbench/onyx_bridge.py)、[workflow_runtime.py](../src/support_workbench/workflow_runtime.py) | 累计派发账本、未知结果计数、可信身份/版本绑定、宿主取消/修订/交付检查。 |
| 资料与固定 RAG 对照 | [knowledge.py](../src/support_workbench/knowledge.py)、[querying.py](../src/support_workbench/querying.py)、[knowledge_tools.py](../src/support_workbench/knowledge_tools.py)、[baseline.py](../src/support_workbench/baseline.py) | 固定快照展开、精确版本、检索/回读与引用授权、共用中英混合字面查询、固定一次检索生成对照；不是语义翻译，没有真实模型 A/B 成绩。 |
| 请求/澄清/草稿/确认 | [workflow.py](../src/support_workbench/workflow.py)、[workflow_api.py](../src/support_workbench/workflow_api.py) | 持久消息、revision、新 run、草稿摘要绑定审批、内部工单幂等、角色 API。 |
| PG 与双 Worker | [postgres.py](../src/support_workbench/postgres.py)、[tasks.py](../src/support_workbench/tasks.py)、[worker.py](../src/support_workbench/worker.py) | SQL 迁移、事务队列、租约/所有权版本、旧交付拒绝、未知派发不重放、子进程清理。 |
| 原件/导入/沙箱 | [objects.py](../src/support_workbench/objects.py)、[imports.py](../src/support_workbench/imports.py)、[parsing.py](../src/support_workbench/parsing.py)、[parser_rpc.py](../src/support_workbench/parser_rpc.py) | 内容寻址、文件/DB 引用一致性、幂等任务、资料代次与原子可见性、授权原件下载、受限解析和可信代理协议。 |
| 诊断与观测故障隔离 | [observability.py](../src/support_workbench/observability.py) | 脱敏白名单、有界异步日志、授权 trace/指标、出口失败不重发。没有独立 tracing 后端/集中告警。 |
| 页面与启动/恢复 | [web/dist](../web/dist/)、[container_stack.py](../scripts/container_stack.py)、[local_backup.py](../scripts/local_backup.py) | 本地角色界面、私有启停/资源所有权、容器配额及离线恢复。 |
| 数据和工程验证 | [data](../data/)、[integration](../integration/)、[evidence](../evidence/) | 10 条候选标注/复核草案、替身机制与真实进程故障检查、浏览器回放、原始性能数据及失败记录。人工审核未代签。 |

FastAPI、psycopg、PostgreSQL FTS、Docker/cgroup、Chromium/Playwright、Pydantic、LiteLLM 等均是第三方基础设施/依赖，不属于新增算法或自研数据库。没有用 Redis/Celery、React、向量库或 S3 的候选名称代替实现证据。

## 上游身份与许可证

只保存必要参考文件，不是完整仓库 checkout；[Git blob 验证](../evidence/onyx-source-verification.json) 和 [来源清单](../evidence/source-manifest.json) 固定具体字节。Onyx 的 [LICENSE](../reference/onyx/LICENSE) 保留，参考 FastAPI 的 [LICENSE](../reference/fastapi/LICENSE) 也保留；实际取用文件范围与身份/EE 边界见 [审计](ONYX_IDENTITY_AUDIT.md)。不能用 MIT 标签推断任意 Enterprise 路径或第三方依赖可自由再许可。当前没有给整个新增项目另行确定统一开源许可证或发布到远程。

本项目不调用 Onyx 用户表、聊天会话路由或上游 DB schema；工作区及审核角色是独立实现。四章固定官方文档是检索内容，不是本项目原创知识。六条社区问题只保留来源链接和改写，另外四条继续标记 synthetic，不将这些开发题宣称未见测试集。

## 可陈述的结果与未取得的结果

可据证据描述：接入原 Agent runtime 与受限工具反馈；实现持久澄清/人工确认闭环和派发治理；用两个 Worker、独立 PG/真实解析容器验证故障边界；在固定替身条件完成 138 草稿/30 导入的混合量测。对应日志和限制在 [证据索引](DELIVERY_EVIDENCE.json)。

当前不具备真实模型准确率、Agent 优于固定 RAG、真实客户收益或生产高可用成绩。模型替身会按工具反馈进入预设分支，因此证明接线/状态机制，不能证明模型自主推理质量；两 Worker 同样不能作为多 Agent 或业务效果证据。
