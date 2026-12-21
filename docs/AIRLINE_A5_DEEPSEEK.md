# A5：DeepSeek 接入、费用账本与首次试跑准备

后续更新（2026-11-16）：[首次两次真实试跑](AIRLINE_A5_LIVE_PILOT.md)行动协议被拒绝；用户继续后，[单行动 JSON 通道](AIRLINE_A5_PROTOCOL.md)已在一个开发样本走完真实检索、航班、报价和方案，累计七次调用。以下保留 11 月 15 日接口准备阶段的零真实调用记录，原证据不覆盖。

日期：2026-11-15（Asia/Shanghai）。本阶段在已有航空业务、实际 LangChain/LangGraph 循环及 A3 政策工具上增加可选的 DeepSeek 通道。**适配代码和本地模拟验证已完成；真实 provider 调用为 0，实际密钥已保存到独立私有文件，真实鉴权尚未验证。** 原 A3 仍为显式 fixture。用户提供的密钥引用经不回显的 stdin 成功解析后保存，未打印明文或将未解析的模板冒充密钥。

## 1. 这一步接入了什么

`DeepSeekController` 继承已有宿主控制器，使用同一 `create_agent` 图、五个受限工具、Service 和 Repository。只有模型回调、provider 协议以及独立费用账本是新通道。原 `agent_runtime.py`、`agent_graph.py`、`agent_store.py` 和业务服务无需改写。

```mermaid
sequenceDiagram
    participant U as 已鉴权旅客
    participant H as 宿主控制器
    participant B as 两份持久账本
    participant M as DeepSeek 单次适配器
    participant T as 受限工具与业务服务
    U->>H: 保存申请修订并显式启动
    H->>T: 已授权订单准备（计一次工具）
    loop 最多四次模型决策
        H->>B: 预占模型次数及 provider 次数/费用
        H->>H: 再查身份、修订、政策、取消和截止时间
        H->>M: POST 当前消息与工具定义
        M-->>H: 单个工具行动或最终 JSON、可信用量
        H->>B: 记录用量或保留未知费用
        H->>H: 再查交付权限与状态
        opt 模型选择工具
            H->>T: 白名单与预算检查后执行
            T-->>H: 实际反馈进入下一轮消息
        end
    end
    H-->>U: 补问、回答或未办理的报价方案
```

这条路径允许模型自己选择检索词和工具。测试使用模拟 HTTP 返回来验证协议和宿主边界，不能证明 DeepSeek 已理解业务，也不能作为 Agent 自主决策或 RAG 增益的成绩。真实试跑仍需逐条检查模型依据了哪些反馈。

| 文件 | 职责 |
|---|---|
| [deepseek_provider.py](../src/support_workbench/airline/deepseek_provider.py) | 固定 HTTPS 端点、原生函数调用、消息转换、严格解析和单次 HTTP 请求。 |
| [deepseek_runtime.py](../src/support_workbench/airline/deepseek_runtime.py) | 沿用宿主循环，连接模型预占与费用预占，在发送和交付前检查当前权限/状态。 |
| [provider_store.py](../src/support_workbench/airline/provider_store.py) | 实例共享的持久次数与费用账本；原子竞争、保守未知结果和只读核验。 |
| [airline_deepseek_web.py](../scripts/airline_deepseek_web.py) | 全新 A5 状态准备、只读检查和显式真实模式启动。 |
| [页面脚本](../web/airline/app.js) | 区分 fixture、DeepSeek 已配置但禁用、DeepSeek 已启用；展示安全用量及预算。 |

## 2. provider 协议与当前模型

实现依据当日核对的官方 [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)、[Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/) 与[价格表](https://api-docs.deepseek.com/quick_start/pricing/)。固定模型为 `deepseek-flash`，端点为 `https://api.deepseek.com/chat/completions`；显式关闭 thinking，非流式，temperature 为 0，每次最多输出 1024 tokens。不把旧模型别名当作当前已验证模型。

一次响应只能包含一个原生函数调用，或一个最终 JSON：`needs_info`、`answer`、`proposal`。并行工具、混合行动、截断输出、重复 JSON 字段、未声明工具、非法参数和伪造办理动作都会停止，不调用模型自动修复。

宿主原来会在模型前准备本人订单。该历史中的准备调用并非 provider 生成；按照当前工具协议，把它转换为明确标注的 `HOST PREPARATION DATA`，不伪造 provider 工具调用。后续真正的 provider 工具 ID 由适配器保存，并核对图内新工具消息的名称、参数和反馈，再恢复为 provider 原生历史。

单次请求最多 160,000 字节，响应最多 131,072 字节；禁重定向、环境代理与压缩响应。HTTPX 不设置物理重试，也没有外层补偿请求。每个接收 chunk 检查 monotonic 截止时间，返回后宿主再次检查总 deadline。HTTPX 本身采用分阶段超时，因此不能声称在任何阻塞条件下都能在精确墙钟秒数内强行终止网络线程；过期或取消的结果不能继续派发工具或交付。

## 3. 两份账本怎样共同限制调用

原 AgentStore 继续限制每 run **4 次模型 / 6 次工具**、每申请累计 **12 / 18** 和 **60 秒**总截止。准备订单计入工具次数；补充需求开启新修订和新 run，但不清空申请累计预算。

ProviderBudgetStore 增加实例范围的 **最多 8 次预留、3,000,000 microUSD（3 美元）**配置上限。这是待批准试跑的技术上限，不代表已经获得支出授权。费用账本与业务库、Agent 库分开；费用预占成功后必须再查当前身份、修订、政策、run 状态和截止时间，才能发送 HTTP。

| 参数 | 当前固定值与含义 |
|---|---|
| 输入保守界 | 1,048,576 tokens，以官方 1M context 的保守解释预留；没有靠字符数准确预测 tokenizer。 |
| 输出界 | 1024 tokens，明确传给 provider。 |
| 输入未缓存 / 缓存 / 输出单价 | 峰值每百万 tokens 0.30 / 0.006 / 1.20 USD；不用低谷折扣缩小未知结果预算。 |
| 单次保留 | `ceil(1048576 × 0.30 + 1024 × 1.20)` = **315,802 microUSD**，约 0.315802 USD。 |
| 8 次均未知 | 保留 2,526,416 microUSD，小于配置的 3 美元上限。次数仍然消耗，不能借较低费用重新获得第 9 次。 |
| 有可信 usage | 核对输入/输出/缓存计数、token 界和模型后，以 Decimal 向上取整记录峰值估算。 |
| 超时、丢包、无 usage、错模型或异常 usage | 保留全额预留；不自动退款、补请求或把未知结果当成功。 |

价格、模型和 context 上限是明确假设。估算不包含税费、汇率、其他收费项目或未来价格变化，也不等于 provider 账单。价格或协议变化必须复核并使用新的受审配置，不能直接沿用历史估算宣称实际支出保证。

账本中只存 actor/request/run/dispatch 的关联、安全请求 ID、状态、tokens、估算费用和本地错误码，不存密钥、prompt 或原始响应。次数和成本在 `BEGIN IMMEDIATE` 内竞争；损坏、丢失或配置不符拒绝启动。已存在未知结果时，重启不会退回次数或重放。已正常结算的重复完成仅在内容一致时幂等。

## 4. 停止、恢复和交付

| 发生的事件 | 宿主行为 |
|---|---|
| 明确达到 provider 次数/费用上限 | 物理请求前停止为 `limit`，不隐藏重试。宿主已经预占的模型次数照常记录。 |
| provider 账本故障 | 保留宿主未知派发并停止，不能误报为正常预算用完。 |
| 取消、改修订或撤权发生在请求途中 | 有可信迟到 usage 时先记费用，再拦截行动；不把取消当作未收费。 |
| 费用预留期间政策撤回 | 发送前再次检查并阻止 HTTP；保留预留，避免竞态释放预算。 |
| provider 返回非法动作 | 若 usage 可信仍结算费用；不执行动作，不追加修复调用。 |
| 应用进程中断 | Agent 启动恢复沿用原机制，把悬挂派发封为未知/取消；费用保留。只读检查和查询不会续跑网络调用。 |
| 用户补充缺失信息 | 保存新修订，显式启动新 run，继续扣申请累计预算。未知旧派发不能自动重放。 |

模型没有确认、提交、支付、Shell 或任意 SQL 工具。`proposal` 仍必须引用当前 run 实际观察到、尚未过期的本人报价；旅客确认与独立 operator 办理继续走已有宿主路径。

## 5. 独立状态和密钥配置

正式准备目录为 `runtime/airline-a5-deepseek-20261115`。它使用独立 workspace、凭据、业务库、`airline-deepseek-agent.sqlite3`、`airline-provider-budget.sqlite3` 及 `deepseek-agent-state.json`。没有从 A1/A2/A3 演示或第一项目读取密钥/状态。

```sh
.venv-airline-agent/bin/python scripts/airline_deepseek_web.py \
  --state runtime/airline-a5-deepseek-20261115 --check
```

`--prepare` 只适用于全新 `runtime/airline-a5-*` 目录，不能覆盖原实例。`--check` 只读核验既有 schema、workspace、政策、框架版本和费用账本，不初始化数据库、不恢复任务、不读取 provider 文件/环境密钥、不导入 provider 或绑定端口。它输出的 `provider_calls: 0` 表示本次检查没有发请求；历史尝试以持久 `attempts_reserved` 等字段为准。

本轮已把用户提供的实际密钥保存到 `runtime/airline-a5-deepseek-20261115/deepseek.key`。文件属于当前用户、权限为 `0600`、单链接普通文件；父目录为 `0700`。保存时关闭 TTY 回显，未把值放进源码、命令行参数、截图、文档或证据，证据也不记录密钥哈希。只核验本地格式和私有文件条件，没有向 provider 验证密钥。后续更换可由本地密码管理器写入；启动器也支持在显式真实模式下读取本项目独立配置的 `DEEPSEEK_API_KEY`，未解析的模板引用会被拒绝。

**下面的命令只供明确批准首次付费试跑之后使用，本轮没有执行。** `--port` 与 `--enable-live` 必须同时提供；预留旧演示端口会拒绝。建议新端口 18204，绑定 localhost，不是已经运行的服务地址。

```sh
.venv-airline-agent/bin/python scripts/airline_deepseek_web.py \
  --state runtime/airline-a5-deepseek-20261115 \
  --port 18204 --enable-live \
  --key-file runtime/airline-a5-deepseek-20261115/deepseek.key
```

页面仅在明确识别 DeepSeek 且 live 已启用时允许启动。禁用状态仍可查询、取消和手工核验；fixture 页面仍明确显示本地替身。真实启动不自动产生请求，只有旅客显式启动 Agent 才进入预算流程。

## 6. 本地验证与证据入口

新测试覆盖单次适配器、账本并发/持久化、独立启动和实际图集成；所有 provider 响应均由 `httpx.MockTransport` 提供。正常图轨迹实际经过政策检索→航班搜索→报价→方案，4 次模拟模型和 4 次工具（含订单准备），没有确认或办理效果。取消、超时、非法动作、修订变化、deadline、预留期间撤回政策及账本故障分别检查。

```sh
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_*.py' -v
```

本轮全套航空测试 **294 项通过、0 skip**，包含 A5 新增 74 项（适配器 18、费用账本 28、启动 18、实际图集成 10）。A1/A2/A3 页面回归分别 **25/20/30 项**，DeepSeek 禁用模式另有 **10 项**。这些数量不累加为独立业务成功数。完整日志、页面回归、冻结资产核对和只读准备结果统一见 [report.json](../evidence/airline-a5-deepseek-20261115/report.json)。测试通过不解除首次真实调用的支出限制，也不替代 A4 人工金标。

六类工程继续以实际范围为准：并发验证 provider 最后次数/费用争抢；存储验证私有账本与重启持久；异常验证未知不重放及迟到拦截；可观测性提供关联 ID、状态、用量及估算；权限沙箱限制工具、来源和宿主确认。**分布式仍未完成航空多机/持久任务队列验证**，本地多线程/SQLite 原子性不能当作多机容错。没有新增向量模型、包安装或真实航司/支付接入。

## 7. 首次真实试跑的边界

拟议试跑只使用公开 benchmark 的模拟业务，最多两个新申请、最多 8 个物理请求、配置总上限 3 美元；固定上述 flash/non-thinking/1024 输出，不自动重试，不运行确认或提交。先冻结运行输入，再留存模型工具选择、真实反馈、tokens、费用估算和停止原因，不把试跑后临时修 prompt 的结果合并为独立验收成绩。

用户之前明确要求“不追加付费模型调用”。本轮提供密钥引用后，已经完成所有不依赖真实支出的适配、私有配置与本地验证；首次真实调用仍需明确解除该限制并确认上述范围。密钥本地格式合格不代表有效，网络鉴权尚未验证。

后续在批准并完成小额试跑后，再判断四次模型预算是否够用、原生工具协议是否兼容、中文检索词是否合理。A4 政策评分歧义仍要人工裁定；固定 RAG、全文上下文与 A3 fixture 对照继续保留，不把这次接口接入当作质量提升结论。
