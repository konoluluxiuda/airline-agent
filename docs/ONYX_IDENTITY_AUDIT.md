# Onyx CE 身份、会话与证据边界复核

2026-11-07。固定提交 `a757433ddef3b75a4286e026ee943c6bc63950bc`，只审计本项目所需路径。新增八个参考文件的 SHA256 / 上游 Git blob 见 [清单](../evidence/onyx-identity-source-manifest.json)。这些结论来自源码，**没有启动 Onyx 登录、会话、索引或缓存服务做联合验收**。

结论：上游已有身份、会话所有权和文档访问控制，可作为后续接入依据；它们不能直接代替本项目的 workspace、support/reviewer 和草稿确认约束。当前选定复用原 Agent runtime，并由独立业务宿主执行这些约束，见 [底座决策](BASE_DECISION.md)。

## 已核实路径与含义

以下路径相对于 `reference/onyx/backend/onyx/`，均可从上述固定提交定位。

| 边界 | 源码位置 | 已有机制和接入限制 |
|---|---|---|
| 当前身份 | `auth/users.py::double_check_user,current_user,current_chat_accessible_user` | 检查验证状态/身份有效性；匿名访问取决于入口及配置。不能把可选身份依赖等同允许匿名写业务数据。 |
| 权限与令牌上限 | `auth/permissions.py::get_effective_permissions,require_permission` | 用户有效权限与 token scope 分别检查；`BASIC_ACCESS` 推导 READ_SEARCH/READ_CHAT/WRITE_CHAT 等。CE 对非匿名用户额外开放 `ADD_AGENTS`；不代表 CE 没有权限检查。`allow_scope` 只允许到达处理器，资源级范围还需路由核查。 |
| 会话所有权 | `db/chat.py::get_chat_session_by_id`，`server/query_and_chat/chat_backend.py::get_chat_session` | 非共享查询以 owner 匹配或 owner 为空为条件；共享分支要求 PUBLIC 且未删除。内部 helper 的 `user_id=None` 跳过 owner 过滤，假定调用者已具备管理权限，不能对外直接暴露。路由有身份检查及空 owner 认领逻辑；这不是已证明的越权漏洞。 |
| 停止 | `chat_backend.py::stop_chat_session` | WRITE_CHAT、会话所有权校验后对指定 stream_id 发停止信号；避免旧停止请求影响后来流。不能撤销已发生的模型费用，也没有本项目的业务修订/草稿审批绑定。 |
| 断线回放 | `chat_backend.py::resume_chat_stream` | READ_CHAT、会话权限校验后检查流标识和缓存缓冲区，以 cursor 回放；缓存不存在会 404。回放不是重跑模型，也不是任意崩溃恢复。原 runtime 的 suspended/idle/handoff 恢复另见原循环报告。 |
| 用户文档 ACL | `access/access.py::_get_acl_for_user,get_acl_for_user` | 基础 CE 路径以 email、历史 email、公有文档标识组成 ACL；匿名只有公有范围。不是本项目工作区成员表，也不能用公开文档标识替代 workspace 限定。 |
| 检索过滤 | `document_index/opensearch/search.py::_get_search_filters` | ACL 与 connector/credential pair 权限共同决定过滤；`access_control_list=None` 有“不施加 ACL 限制”的特殊语义。必须由可信宿主传递，不能由模型填入或用 None 表示拒绝。 |
| 索引证据回读 | `server/documents/document.py::get_document_info,get_chunk_info` | 需要 BASIC_ACCESS 和向量库启用；构造用户访问过滤，按 ID 检索并做后处理。Lite 关闭向量库后不能把这些接口当成可用的 RAG 回读服务。 |
| 文件读取 | `access/access.py::user_can_access_chat_file,_user_can_access_connector_file` | 用户文件、Agent 附件、聊天文件、生成图像和 connector 文件有不同规则；connector 分支还受权限模式影响。只核对其中一个分支不足以证明所有下载安全。 |
| 关系库权限 | `db/document_access.py::apply_document_access_filter` | 结合 connector 状态、公开标识、已同步的用户/群组权限和 connector pair 范围。不能推断索引、下载、缓存已自动共享同一工作区授权。 |
| 租户 DB | `db/engine/sql_engine.py::get_session_with_tenant,get_session`；`shared_configs/configs.py` | schema 名称校验、tenant engine/schema 映射；MULTI_TENANT 默认关闭。部署租户、个人会话、本项目 workspace 是三个概念，不能以同一个字符串替换就宣称隔离成立。 |
| CE / EE 分派 | `utils/variable_functionality.py` | 基础实现可被 EE 路径动态替换；代码是否存在与功能授权不是一回事。`censor_chunks_for_user` 的 CE 后处理可直接返回，但索引 ACL 仍存在，不能因此说 CE 完全无 ACL。 |

## 当前选用的接入边界

目前只导入固定原 runtime 和受限工具接口；不启用完整 Onyx 应用、身份会话路由、默认 SearchTool、connector、MCP 或 Code Interpreter。现有 `onyx_bridge.py` / `workflow_runtime.py` 给循环绑定独立身份、资料范围、预算、修订和交付网关。模型不能传用户 ID、workspace、角色或审批标记来扩权。

工作台当前是本地静态随机令牌映射身份，每次业务和资料操作重新核对成员；support 和 reviewer 权限在宿主检查。它不是企业 SSO，也没有与 Onyx 用户表同步。现有双工作区 API、下载、撤销与确认检查证明的是**独立宿主边界**，不能改称 Onyx 身份集成通过。

如果后续接完整 Onyx，应新增显式、可信的 `local_user ↔ onyx_user` 与资源映射，再逐端点验证：同/跨工作区会话、PUBLIC 会话、匿名、空 owner、被撤销成员、缓存回放、直接证据与所有文件分支。每个缓存键包含授权范围/可见版本，交付前重新鉴权。未执行这些检查前，不能把 Onyx 登录成功当作接入验收。

## 停止与恢复的责任划分

原循环负责模型/工具消息推进及其原生暂停状态；宿主负责支持请求修订、累计预算、运行归属和最终发布。业务 `needs_info` 结束本次运行，补充后创建包含旧上下文的新运行；这已经实现并做了替身检查，**并非原生检查点续跑**。取消后屏蔽旧结果已经验证，同步阻塞供应商的强制终止仍待进程隔离。两 Worker 租约和旧 owner 写入保护尚未实现。
