# airline-agent

航空行程选择与售后办理事务型 Agent 工作台，使用 Python 3.13、FastAPI、LangGraph、SQLite 与 PostgreSQL，前端采用原生 HTML、CSS 和 JavaScript，无需构建。

旅客说“预算 30 元”时，系统先区分整单票价与改签补差，再筛选航班、解释价差并准备方案。
旅客确认后，坐席可以接手办理。即使提交响应丢失，双方也能查回同一张模拟凭据。

- **宿主强边界的受限 Agent 循环**。LangGraph 只开放只读查询、试算和草案准备。宿主拒绝越权写入、虚构的结构化输入与超预算调用，模型没有直接落库权限。
- **服务端交易一致性**。宿主按当前价格、可用席位和历史票价复核退改报价。旅客显式确认方案摘要，坐席凭幂等键提交，重试可读回原凭据。
- **PostgreSQL 事务持久队列与故障恢复**。独立 Worker 按租约接管未派发任务，派发结果未知时停止自动重放。竞争提交只产生一张凭据和一条业务账本记录。
- **票规 PDF 证据检索与成本治理**。固定 Top 3，在同版本内按舱位补回脚注关联的费率行，负例回归零误补。真实 DeepSeek 请求先预占额度，再按用量结算。
- **三层上下文预算与展开式执行轨迹**。宿主按 `<80% / 80–90% / >90%` 水位线分层管理上下文，始终保留订单版本、`quote_id` 与 `evidence_id` 等不可压缩业务真相，超阈值工具输出外置引用、超 120 KB 硬顶仍 Fail-Closed 熔断，并提供独立 `SessionHub` 统一会话串联。前端默认展开每步工具轨迹与上下文水位条，中文工作台支持单意图取消直通，审计细节收进「开发者详情」开关。

[六分钟演示与验收证据](docs/AIRLINE_INTERVIEW_DELIVERY.md) · [可复制的业务对话](docs/AIRLINE_POSTGRES_USER_MANUAL.md) · [项目实战课](docs/airline-course/README.md)

## 系统架构与事务边界

```mermaid
flowchart LR
    UI["旅客 / 坐席前端<br/>web/"] --> API["FastAPI 宿主<br/>身份、范围、版本校验"]
    API -->|PG 异步分析| Q["PostgreSQL 持久队列"]
    Q --> W["独立 Worker<br/>租约接管、未知派发防重放"]
    W --> G["LangGraph 受限工具循环"]
    API -->|SQLite 本地替身| G
    G --> T["只读航班查询<br/>退改试算、备选报价"]
    T -->|工具反馈| G
    API --> P["票规 PDF 检索<br/>版本、页码、证据块"]
    G -->|查政策| R["只读政策检索"]
    R -->|引用| G
    G -->|真实模型请求| C["费用账本<br/>预算预占与结算"]
    G -->|候选方案| H["宿主复核价格、席位与原票"]
    H --> D["旅客确认<br/>Digest + 过期时间"]
    D --> S["坐席幂等提交<br/>重新校验权限与版本"]
    S --> X["业务事务<br/>锁定报价、更新席位与余额<br/>写入订单、凭据与业务账本"]
    X --> DB[("PostgreSQL")]
    X --> L[("SQLite 离线存储")]
```

**分析与办理分开执行。** 队列负责异步分析，Worker 返回可供核验的结果。
PDF 咨询由宿主提供确定性检索和原页引用。图中汇总了不同演示入口的能力，SQLite 与 PostgreSQL 按实例选用。

| 事务边界 | 服务端如何处理失败 |
|---|---|
| 工具调用 | 校验工具名、参数来源、旅客范围和预算，缺少必要条件时补问或拒绝 |
| 旅客确认 | 校验方案摘要与有效期，过期或内容变化时要求重新报价 |
| 坐席提交 | 校验角色、确认状态及订单版本，同键重试读回原凭据，竞争失败的旧方案被拒绝 |
| Worker 接管 | 未派发时允许重新领取，已派发且结果未知时保留预占，拒绝迟到回写 |
| 上下文与会话 | 分层裁剪冗余文本、外置超大工具输出，绝不丢失订单版本/`quote_id`/`evidence_id`；超 120 KB 熔断，会话摘要不具交易授权 |

可沿 [工具协议](src/support_workbench/airline/AGENT_CONTRACT.md) → [上下文预算](src/support_workbench/airline/context_budget.py) → [统一会话](src/support_workbench/airline/session_hub.py) → [业务服务](src/support_workbench/airline/service.py) → [队列实现](src/support_workbench/airline_queue.py) 核对各层职责。

## 快速开始

在仓库根目录执行下列命令。首次体验选 A，验证自动化回归选 B，演示完整中文业务流程选 C。

### 准备 Python 环境与本地资料

锁文件适用于 Linux x86_64、CPython 3.13。已有 `.venv-airline-agent` 时可直接激活。

```bash
python3.13 -m venv .venv-airline-agent
source .venv-airline-agent/bin/activate
pip install -r requirements.txt
```

[requirements.txt](requirements.txt) 引用 [requirements/airline-agent.lock](requirements/airline-agent.lock)。
全新克隆时，请在安装前补齐以下两个本地 wheel。可从对应版本的标准发行包获取，文件名和 SHA-256 须与锁文件一致。

```text
reference/framework-review-20261113/framework-packages/langchain-1.3.14-py3-none-any.whl
reference/framework-review-20261113/framework-packages/langgraph-1.2.10-py3-none-any.whl
```

`reference/` 被 Git 忽略，安装 Python 依赖不会自动补齐演示数据。
方式 A 初始化还需在 `reference/data-first-audit-20261114/tau/` 下准备 τ²-Bench 快照中的以下文件。

- `data/tau2/domains/airline/db.json` 和 `data/tau2/domains/airline/policy.md`
- `LICENSE`，以及仓库中的 [快照清单](evidence/data-first-audit-20261114/capture-manifest.json) 和 [政策索引](data/candidates/airline-rag-v1/README.md)

[初始化代码](src/support_workbench/airline/bootstrap.py) 会检查快照来源及文件摘要。
环境变量见 [.env.example](.env.example)。离线模式无需 API Key，也无需启动外部模型服务。

### 方式 A · SQLite 离线演示，零 PostgreSQL / 零 API Key

首次运行时使用尚不存在的状态目录。以下命令先初始化，成功后启动服务。

```bash
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index --state runtime/airline-a3-demo --init && \
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index --state runtime/airline-a3-demo --port 18299
```

打开 [http://127.0.0.1:18299/](http://127.0.0.1:18299/)，按终端提示找到本地身份凭据。
首页返回 **HTTP 200**（12,109 字节 HTML，标题为「航空客票变更工作台」），内置展开式执行时间线与上下文预算水位条。

- 按 `Ctrl+C` 停止服务。再次使用同一实例时只执行带 `--port` 的启动命令。
- 此入口使用固定模型替身、三层上下文预算器和本地政策索引，可检查工具循环、展开式执行时间线、上下文水位条、政策引用与方案确认。
- 操作步骤见 [A3 离线手册](docs/AIRLINE_A3_RUNBOOK.md)。完整 PDF 咨询与独立 Worker 演示见方式 C。

### 方式 B · 全套航空自动化回归

```bash
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -v
```

本地实测 **756/756 通过**，对应 70 个航空测试文件（新增三层上下文预算器与统一会话层单测）。运行耗时随环境变化。

```text
Ran 756 tests in 105.011s

OK
```

### 方式 C · PostgreSQL + 独立 Worker + DeepSeek 真实模型

准备本地 PostgreSQL 及演示资料后，运行 [面试演示启动器](scripts/airline_postgres_interview_demo.py)。

```bash
.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py
```

默认使用真实 DeepSeek，按终端隐藏提示输入密钥。选航、条件协商和退改比较可能计费。
等待终端显示 `live_aftersales` 和 `ready`，打开输出地址，默认端口为 `18246`。
如需保留 PostgreSQL 与 Worker 并改用模型替身，在命令末尾加 `--offline`。

**建议现场演示一笔两人改签**

1. 旅客输入「5 月 16 日从迈阿密到洛杉矶，两人，经济舱，最晚 15:00 起飞，预算 30 元，帮我选航班。」
2. 补充「我说的是整单最多补 30 元。」对比 HAT019 退差 24 与 HAT232 补差 28，核对 HAT008 因补差 42 被排除；也可单说「我要取消订单」直通取消退款评估。
3. 选第一班，指定礼品卡并确认方案；切换至「管理人员」提交，再回到旅客页查凭据与余额。需要查看运行 ID、预算与审计记录时，点右上角「开发者详情」展开。

[操作手册与预期结果](docs/AIRLINE_POSTGRES_USER_MANUAL.md) · [面试演示顺序](docs/AIRLINE_INTERVIEW_DELIVERY.md)

## 量化工程与评测总表

| 验证项 | 实测结果 | 可核验来源 |
|---|---|---|
| 航空自动化回归 | 70 个测试文件，**756 项单测全绿**，本地用时 105.011 s | [测试目录](tests/) 与方式 B 的运行记录 |
| PDF 脚注召回 | 可答轮次证据齐全率 **20/29（68.97%）→ 29/29（100%）**，补回 9 条正确费率行 | [交付汇总](docs/AIRLINE_INTERVIEW_DELIVERY.md) · [分题集结果](docs/AIRLINE_PDF_FOOTNOTE_EVALUATION.md) |
| 检索负例与稳定性 | 缺条件、错版本、范围外及无答案场景误补 **0 次**，16 个既有基准排序与分数精确复验通过 | [脚注评测](docs/AIRLINE_PDF_FOOTNOTE_EVALUATION.md) · [Top 3 实现](experiments/airline_rag/pdf_policy_context.py) |
| PG 混合并发 | 2 个 Worker，最多 12 个并发客户端，与 MinerU 并行，**4.33 s 完成 26 个流程，约 6.01 流程/s** | [混合流量验收](docs/AIRLINE_POSTGRES_MIXED_ACCEPTANCE.md) |
| 退改分析延迟 | 8 次分析，端到端 P95 **4.07 s**，队列等待 P95 **2.92 s** | [延迟分项](docs/AIRLINE_POSTGRES_MIXED_ACCEPTANCE.md) |
| 幂等与防重放 | **6 次竞争提交**，1 次成功、2 次复用凭据、3 次失效拒绝，最终仅 1 条账本记录、1 张凭据 | [并发提交结果](docs/AIRLINE_POSTGRES_MIXED_ACCEPTANCE.md) |
| 故障恢复 | 真实模型链路经历 **2 次 API 重启**，只提交 1 次任务，原运行 ID 可读回，**9/9 检查通过** | [售后队列与恢复](docs/AIRLINE_AFTERSALES_POSTGRES.md) |
| 真实模型评测 | V2 覆盖 **3 个订单组、6 条用例、20 次真实请求**，用例 **6/6 通过** | [V2 分组实跑](docs/AIRLINE_AFTERSALES_LIVE_REMAINING.md) |
| 费用账本 | 上述 G03/G04 子集的 **14 次请求全部结算**，本地估算 **$0.001408**，未结算预占 **0** | [分组费用与结算](docs/AIRLINE_AFTERSALES_LIVE_REMAINING.md) |

> **评测口径**：证据齐全率衡量已知回归题的检索覆盖，不能外推为新题回答准确率。V2 的 6 条用例验证只读分析。
> 并发数据来自单机小样本混合负载，含预期拒绝。模型费用为本地估算，未与供应商账单对账。
> 表内只统计航空项目，未混入早期技术支持宿主数据。

## 仓库结构与核心文档导航

### 航空主线

| 路径 | 从这里看什么 |
|---|---|
| [src/support_workbench/airline/](src/support_workbench/airline/) | FastAPI、退改交易、LangGraph、模型适配与 PDF 咨询 |
| [tests/](tests/) 下的 `test_airline_*.py` | 身份隔离、预算、幂等、故障恢复与检索回归 |
| [web/](web/) 下的 `airline*` | 旅客与坐席页面、候选方案及中文工作台 |
| [experiments/airline_rag/](experiments/airline_rag/) | 检索基线、脚注补行、冻结题集和评测脚本 |
| [migrations/airline_001.sql](migrations/airline_001.sql) | PostgreSQL 航空业务初始表结构 |

### 按岗位阅读

- **AI Agent 应用开发** · [退改 Agent 设计](docs/AIRLINE_AFTERSALES_AGENT.md) · [LangGraph 工具循环](src/support_workbench/airline/aftersales_graph.py) · [三层上下文预算器](src/support_workbench/airline/context_budget.py) · [统一会话层](src/support_workbench/airline/session_hub.py)
- **Forward Deployed Engineer** · [业务交付范围](docs/AIRLINE_PROJECT_SCOPE.md) · [操作与验收手册](docs/AIRLINE_POSTGRES_USER_MANUAL.md)
- **Python 后端** · [系统架构](docs/AIRLINE_ARCHITECTURE.md) · [交易契约](src/support_workbench/airline/CONTRACT.md) · [持久队列](docs/AIRLINE_A9_QUEUE.md)
- **AI 模型评测与测试** · [检索契约](src/support_workbench/airline/RAG_CONTRACT.md) · [PDF 评测入口](experiments/airline_rag/run_pdf_policy_holdout.py) · [真实模型失败与修复](docs/AIRLINE_AFTERSALES_LIVE_REMAINING.md)

### 历史与参考模块

[docs/DEV_HISTORY.md](docs/DEV_HISTORY.md) 原样归档旧首页，包含 A1–A18 演进记录与早期技术支持宿主说明。
早期工单、资料导入与容器实验留作工程参考，历史结果见 [evidence/RESULTS.md](evidence/RESULTS.md)。

## 已知边界与说明

- 内部 Python 包名沿用 `support_workbench`，保持已有导入路径与 756 项航空测试稳定。
- HAT 班表、旅客订单和钱包使用公开基准快照与模拟数据。项目不含私有密钥或真实客户数据。
- 真实模型调用可能产生费用。改签、退款与余额变化只作用于演示实例，不连接真实航司或支付系统。
- PostgreSQL 故障回放覆盖单机独立进程。跨主机接管、生产容量与未见题泛化仍需单独验证。
