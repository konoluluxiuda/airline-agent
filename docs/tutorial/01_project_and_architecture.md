# 01｜从技术支持问题到可交付工单

状态：本章描述当前实现；涉及未来框架时明确标记。日期：2026-11-13。

## 1. 学习目标

读完本章，应能说明技术支持工作台的业务目标，区分模型决策和宿主控制，画出 API/Worker/数据库/解析之间的关系，并知道源码应该从哪里开始读。

先不讨论模型型号。假设用户问：“FastAPI 测试时 lifespan 初始化没执行，是什么原因？”支持人员通常需要知道软件版本、测试写法和实际现象，再找到对应文档、核对适用条件，给出建议并保留处理记录。一个流畅的聊天回复只完成了其中很小一部分。

## 2. 把需求拆成三个问题

**如何取得依据：** 同名功能在不同软件版本可能行为不同；某份资料可能刚被撤回，或只对另一个工作区可见。检索不能仅靠文本相似度，引用也不能直接相信模型写出的 ID。

**如何完成交付：** 支持人员可能补充信息、修改建议，审核人员随后确认。一次较早运行的结果不能覆盖后来消息；重复点击也不能重复建单。

**如何处理失败：** 模型请求发出后连接断开，供应商可能已处理。直接重发会增加费用，甚至重复副作用。数据库、任务和日志都需要记录它们各自能确认的事实。

项目因此采用“受限 Agent + 业务宿主”的结构。Agent 在有限工具内行动，宿主保留执行和提交的最终决定。

## 3. 一条完整业务链

```mermaid
sequenceDiagram
    actor S as 支持人员
    participant A as FastAPI 宿主
    participant Q as PG 业务与任务
    participant W as Agent Worker
    participant K as 授权资料工具
    actor R as 审核人员
    S->>A: 保存问题与软件版本
    A->>Q: 持久化支持请求
    S->>A: 点击开始分析
    A->>Q: 创建或复用待执行任务
    Q->>W: 领取 attempt、owner_version、租约
    W->>K: 模型选择检索/回读，宿主验证
    K-->>W: 证据、零命中或结构化错误
    W->>Q: 业务层持久化澄清、证据不足或草稿
    A->>Q: 查询已授权业务视图
    A-->>S: 持久状态与待审核内容
    R->>A: 确认 revision、草稿编号及摘要
    A-->>R: 唯一内部工单
```

这张图省略了模型传输的逐步事件。第 04 章会展开“模型→工具→反馈→模型”。如果需要澄清，当前 run 先结束；补充消息之后重新入队，不在等待期间持续运行模型。

图中是当前页面“先保存、再开始”的两段操作。另有 `/queued-requests` 合并接口，可同事务创建业务和任务。Worker 通过业务层直接写共享 PostgreSQL，不向 API 发 HTTP 回调。

## 4. 当前技术组合

| 部分 | 当前实现 | 选择的作用与限制 |
|---|---|---|
| HTTP 与页面 | FastAPI、原生 HTML/CSS/JS | 不需要前端构建工具即可操作；React 尚未接入。 |
| Agent | 固定 Onyx 原 runtime | 复用原循环、工具消息和原生机制；未部署完整 Onyx CE。 |
| 模型传输 | 显式 FakeLLM/fixture 注入 | 能控制故障和预算场景；不能证明真实模型自主性。 |
| 业务存储 | 独立 PostgreSQL，保留 SQLite 契约实验 | 请求、run、任务、派发、草稿、工单及资料事实落库。 |
| 后台执行 | PG 持久任务、两个 Agent Worker、独立导入 Worker | 本机竞争领取和恢复；不是跨主机高可用。 |
| 检索 | PG FTS/SQLite FTS5、共享字面查询规则 | 保留版本/权限；目前没有语义向量或重排成绩。 |
| 原件与解析 | 本地内容寻址目录、受限解析容器、可信 broker | 当前支持 UTF-8 TXT/Markdown；没有 S3/PDF 交付。 |
| 观测 | 授权 trace、指标、结构化脱敏出口 | 没有集中监控平台或告警系统。 |

后续拟优先验证 LangGraph 运行时，课程 React 和父子块设计也可逐步采用。详见第 10 章；它们不改变上表的现状。

## 5. 数据对象不要混为一个“会话”

| 对象 | 解决的问题 | 变化规律 |
|---|---|---|
| 支持请求 request | 稳定的业务目标属于哪个工作区？ | ID 保持，revision 随补充递增。 |
| 用户消息 | 用户最初说了什么，后来更正了什么？ | 持久追加，不用覆盖原话来模拟记忆。 |
| run | 在某次需求修订下执行了一轮分析吗？ | 有模型/工具预算、deadline 和终态。 |
| task/attempt | 后台工作如何排队，由谁执行？ | 任务可有多次安全领取，owner_version 用于隔离旧执行者。 |
| dispatch | 某次模型或工具是否已经派发？ | 派发前预占；有回执才从 unknown 转 completed。 |
| evidence/visible | 内容是什么，当前哪个版本可见？ | 证据不可变，可见指针可切换/撤回。 |
| draft | 哪一版建议等待审核？ | 草稿编号与摘要绑定 revision 和正文。 |
| ticket/confirmation | 谁确认了哪份内容？ | 唯一约束及幂等键防止重复有效工单。 |

源码依据是 [001 迁移](../../src/support_workbench/migrations/001_postgres.sql)、[任务迁移](../../src/support_workbench/migrations/002_tasks.sql)和[导入迁移](../../src/support_workbench/migrations/003_imports.sql)。图框架内部的线程或 snapshot 不能自动替代这些对象。

## 6. 架构中的控制点

```mermaid
flowchart TD
    UI[原生工作台] --> API[身份、角色、revision API]
    API --> PG[(PostgreSQL 业务与任务事实)]
    PG --> WORKER[受限 Worker 子进程]
    WORKER --> LOOP[Onyx 原 Agent 循环]
    LOOP --> MG[预算模型网关：当前 fixture]
    LOOP --> TG[search_knowledge / read_evidence]
    TG --> PG
    LOOP --> D[宿主交付检查]
    D --> PG
    API --> IMPORT[独立导入任务]
    IMPORT --> BROKER[可信解析代理]
    BROKER --> PARSER[禁网受限解析容器]
```

模型没有数据库连接串、浏览器角色决定权或 Docker 管理工具。它提出一个工具名和参数，宿主再核对允许列表、身份、版本、当前运行和预算。成功生成之后，交付阶段还会重新核对授权与证据可见性。

解析代理是另一条信任链。业务 Worker 不挂 Docker socket，broker 拥有创建固定解析容器的权限。这减少业务容器暴露的权限，却不意味着 broker 被攻破后仍能保护宿主。API 当前也允许桥接出站，不能把整个系统说成完全禁网。

## 7. 六类要求怎样落到业务

| 工程要求 | 用户会遇到的场景 | 本项目的落实点 |
|---|---|---|
| 并发 | 多人同时分析，另有人上传资料。 | 运行/等待上限、查询与导入分离、排队耗时。 |
| 存储 | 页面刷新，资料替换失败，服务重启。 | 持久业务事实、原件引用、可见版本、备份恢复。 |
| 分布式 | 两个 Worker 争任务，旧 Worker 迟到。 | 租约、owner_version、提交前检查。 |
| 异常兜底 | 超时、取消、未知模型回执。 | 有界执行、预算保留、明确终态。 |
| 可观测性 | 一个请求为什么失败？ | request/task/attempt/run/dispatch 关联。 |
| 权限沙箱 | 引用别的工作区资料，上传恶意文本。 | 服务端授权、只读工具、解析隔离及资源配额。 |

第 06—08 章会进一步解释机制。每项既有已验证内容，也有边界，不能用一个“完成百分比”替代它们。

## 8. 源码阅读顺序

1. [workflow_api.py](../../src/support_workbench/workflow_api.py)：先找 HTTP 如何取得可信 Principal，哪些接口入队。
2. [workflow.py](../../src/support_workbench/workflow.py)：看业务检查、消息修订、草稿和确认。
3. [tasks.py](../../src/support_workbench/tasks.py) 与 [worker.py](../../src/support_workbench/worker.py)：看后台谁可以提交结果。
4. [workflow_runtime.py](../../src/support_workbench/workflow_runtime.py)：找到 Agent 的接入点，不从头重写循环。
5. [knowledge_tools.py](../../src/support_workbench/knowledge_tools.py)：核对工具与交付门禁。
6. [imports.py](../../src/support_workbench/imports.py)：理解资料何时从“已上传”变成“可检索”。

第一次阅读，只跟一条成功路径。第二次再跟踪失败：调用权限检查失败后是否还可能写入，派发前后分别留了哪些记录。

## 9. 可以直接读的演示输入

```text
问题：TestClient 测试时 lifespan 初始化状态没有出现，请帮助核对复现方式。
软件版本：0.123.2
补充：未使用 with TestClient(app) 上下文管理器，在上下文外发送请求。
```

当前 fixture 对这条场景有预设策略，能展示一次澄清和新 run 的检索/回读。这用于观察工程链路，不能换一道任意问题就称模型同样能解决。实际操作入口在第 02 和第 09 章。

## 10. 本章自检

- 能否说明为什么 `task=succeeded` 不等于已经创建工单？
- 能否找到一条证据从工具返回到 reviewer 确认之间的再次授权位置？
- 能否解释多个 Worker 与模型自主决策之间的区别？
- 能否在架构图中指出仍属于可信宿主权限的组件？

练习：用自己的语言画出“用户补充版本后，旧运行晚到”的时序图，标出 revision、run、owner_version 各在何处检查。先按源码解释，不假设某个框架会自动完成。

下一章：[环境与独立部署](02_environment_and_deployment.md)。
