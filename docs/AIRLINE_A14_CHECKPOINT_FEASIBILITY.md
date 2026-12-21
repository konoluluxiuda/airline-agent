# A14 检查点语义与接入可行性

本阶段用固定 LangChain／LangGraph 和本地替身验证检查点的暂停、续跑及风险边界。[正式run1](../evidence/airline-a14-checkpoint-20261117-run1/report.json)的**16个案例通过**：3个框架行为案例与13个模拟宿主拒绝案例。**正式应用仍未接入 graph checkpointer，也没有新增生产 resume API。** 实验只使用进程内 `InMemorySaver`；模拟恢复门禁不等于业务库授权、PG租约或实际预算账本。

当前决定是暂缓正式接入。A12／A13的恢复规则保持不变：只有零派发任务可以重新领取，已有未知派发不能重新执行。检查点是否值得接入，应由业务中的长流程需要及验收证据决定，不能把增加框架组件当成Agent能力增强。

## 1. 本轮实现与已固定的条件

新增测试专用 [airline_checkpoint_probe.py](../scripts/airline_checkpoint_probe.py)，直接使用实际 `create_agent`、原航空图适配器中的模型／工具桥接、原生 `AIMessage`／`ToolMessage`及原生检查点机制。政策和航班反馈都明确是小型fixture，不访问业务库、政策索引、真实航司或模型服务，不产生报价或办理。

| 环境项 | 核对结果 |
|---|---|
| 固定框架 | LangChain1.3.14、LangGraph1.2.10、langgraph-checkpoint4.3.2 |
| 当前可用 saver | `BaseCheckpointSaver`、`InMemorySaver`；保存在RAM |
| 尚未安装 | langgraph-checkpoint-postgres、langgraph-checkpoint-sqlite、psycopg_pool、aiosqlite |
| 已缓存PG驱动 | 独立目录下的psycopg3.2.13；没有把它安装到旧环境或新增pool |
| 序列化 | 显式 `allowed_msgpack_modules=None`、`pickle_fallback=False`，不使用宽松模块恢复或pickle存盘 |
| 新资源 | 不下载、不安装、不启动PG／Web，不创建应用runtime，不追加真实模型调用 |

已绑定[环境与上游源码](../evidence/airline-a14-checkpoint-20261117/environment-and-upstream.json)。本轮读取官方当前文档并逐项核对本地固定版本；官方较新示例中的 `interrupt(response_schema=...)` 要求LangGraph至少1.2.12，不能直接用于本项目1.2.10。本轮没有使用这一API或升级框架。

## 2. 框架到底恢复什么

### 静态节点边界

实验在 `tools` 节点完成后静态暂停。第一次模型替身选择政策工具，工具产生原生反馈；暂停时下一节点是 `model`，尚未调用下一轮模型。重新构建一个图对象、保留同一个内存saver及thread后，通过 `invoke(None)`继续。

下一次模型应消费已保存政策反馈，再选择航班工具。第二次工具完成后再次暂停，最后续跑产生终态答复。正常路径检查两个已完成工具各执行一次，并核对模型观察到的历史反馈。它检验的是框架消息及节点续跑语义，不是持久化恢复、实际RAG检索或真实模型决策质量。

### 动态interrupt的反例

单独的原生 `StateGraph`节点先递增一个无害内存计数，再调用 `interrupt()`；`Command(resume=True)`后，节点开头会再次执行，前置计数变为2，中断后代码执行1次。这也是官方[interrupt说明](https://docs.langchain.com/oss/python/langgraph/interrupts)规定的行为。

因此，不能把“派发模型”“扣减预算”“写入报价”放在动态interrupt前，然后假定恢复会从该Python语句的下一行继续。即使图有检查点，节点副作用也需要由宿主单独约束。

### 内存saver与thread的边界

同一thread只负责查找图状态，本身不鉴权。测试中的跨actor／thread拒绝来自显式fixture门禁，不是LangGraph提供的账户隔离。

新建另一个 `InMemorySaver`不会获得旧实例的检查点；本轮没有测试跨进程恢复。官方[持久化说明](https://docs.langchain.com/oss/python/langgraph/persistence)明确区分内存saver与数据库持久化。重新compile图对象但共用原内存，不能写成“进程重启恢复”。

## 3. 为什么暂不照搬保险代码

参考[保险checkpointer](../reference/course-reuse-20261113/upstream/agent-service/app/infra/checkpointer.py)使用独立连接池、`AsyncPostgresSaver`与显式开关连接，分层值得借鉴。但它在启动时调用 `setup()`建表，也没有建立航空run／revision／派发预算及租约绑定；不能直接接到A12无DDL权限的运行账号。

当前航空 [agent_runtime.py](../src/support_workbench/airline/agent_runtime.py) 的 `_execute`除图消息外，还有：

- `seen_quotes`：该run确实观察过哪些报价，终态方案只能引用已观察且仍有效的报价。
- `retrieval`：最后一份经过固定来源校验的政策证据，用于交付时复核。
- `latest_tool_dispatch`及准备阶段订单反馈：关联宿主预占记录与工具消息。
- 模型桥接器的 `_final_action`：本次图完成后的终态输出。

恢复若只重建 `messages`，这些事实会缺失。若直接从消息内容重新相信报价或引用，又会跳过原交付门禁。它们必须从可信业务／派发账本重建并验证；不能把checkpoint中自报的身份、权限、报价或政策状态当作权威。

另外，[队列失租规则](../src/support_workbench/airline_queue.py)遇到任意已派发记录时会终结为unknown／failed。单独让图从一个节点继续，不会自动使队列接受该run，也不会重新赋予旧Worker写入权。

## 4. 实验恢复门禁的含义

实验只在内存中维护 `HostFacts`与`FixtureLedger`，在已完成工具节点后记录watermark：thread／checkpoint ID、workspace／actor／request／revision／run、原deadline、模拟generation、政策标识、调用计数及dispatch摘要。

恢复前比较当前模拟事实与watermark；每次模型／工具回调前仍执行模拟门禁及预算预占。已预占但未完成的记录保持 `reserved_unknown`。这些代码用于验证“条件不满足时必须在下一次派发前停止”的契约；它没有连接原AgentStore或PG，也没有提供实际跨进程并发安全性。

| 场景 | 期望行为与证据层次 |
|---|---|
| 两次静态暂停后续跑 | 原生图消费保存的工具反馈，已完成工具不重复执行 |
| 模拟账本推进而检查点落后 | 测试门禁拒绝，不新增模型／工具派发 |
| 模拟model／tool预占未完成 | 保持未知占用并拒绝，不推断调用未发生 |
| 原deadline已过、取消、actor inactive | 测试门禁拒绝，不重新分配60秒 |
| request／revision／政策／generation变化 | 测试门禁拒绝；不属于真实PG fencing验收 |
| 外部thread／actor作用域 | 由测试门禁拒绝，thread ID不承担认证 |
| 续跑前模型预算已耗尽 | 回调派发门禁拒绝，计数不增加 |
| 动态interrupt前的节点代码 | 原生反例表明恢复时会再次执行 |
| 换一份内存saver | 查不到原检查点；不作为跨进程持久性证据 |

watermark与摘要不是签名，也没有对内存所有者提供防篡改保证。对损坏／错配输入的拒绝只是探针边界，不是生产checkpoint数据库安全验收。

## 5. 若以后接入，必须先补齐什么

以下是候选接入要求，**尚未实现**：

1. 单独审查并固定持久saver依赖、许可、安装成本和序列化范围；由provision初始化独立schema，运行账号不执行DDL或借用provision凭据。
2. 服务端建立thread与workspace／actor／request／revision／run的唯一绑定；客户端不得任意指定其他thread或旧checkpoint。
3. 从实际业务／预算账本重建已见报价、政策证据与已完成反馈；检查点和账本不能互相覆盖。无法证明一致时保守终止，不重放外部调用。
4. 独立设计暂停／领取／恢复的队列状态转换；每次预占、完成、报价及交付重新校验有效token、generation、当前权限、政策和原deadline。
5. 保留每run4模型／6工具、申请累计12／18及原60秒截止规则。checkpoint不是新增run，不重置预算，也不暂停deadline。
6. 真实验证不同进程／Worker的恢复、旧租约、检查点落后／超前、预占与回执间崩溃、最终交付前失权及坏数据。未知dispatch继续不自动重放。
7. 把checkpoint纳入备份／恢复及版本兼容协议后重新验收；不能假定A13现有四文件／两schema绑定自动覆盖新状态。

`durability="sync"`只涉及图检查点写入等待，不等于与业务报价、派发预算组成同一事务，也不能替代上述状态协议。

## 6. 复现与阶段结论

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_checkpoint_probe.py \
  --output evidence/airline-a14-probe-NEW
```

输出必须是本项目evidence下的新目录。运行只产生源码快照和安全报告，不启动正式应用，不修改原图、队列、角色、预算或旧演示。

run1的正常路径共**3次模型替身、2次工具替身**，图对象编译3次、使用同一内存saver，模型看到的反馈依次是空列表、政策反馈、政策及航班反馈。两个已完成工具各执行1次；暂停期间没有发起下一次模型。动态中断反例的节点前置计数为2，中断后计数为1。换一份新内存saver后查不到旧检查点；没有执行跨进程恢复实验。

13个拒绝案例分别覆盖模拟账本推进、model／tool未完成预占、deadline、撤权、取消、修订、政策、generation、request身份、thread、actor作用域及预算耗尽。每例核对拒绝前后计数和派发摘要，追加模型／工具派发均为0。这里的generation与时间来自fixture内存事实及`monotonic`，不作为PG数据库时间或真实租约fencing证明。

探针报告中的**0.116秒**是进程启动之后、源码快照及案例执行的单次测量，不包含Python／框架导入，不作为吞吐、持久化写入或恢复性能指标。新增[10项边界测试](../tests/test_airline_checkpoint_probe.py)验证非法watermark／thread／scope、旧checkpoint地址、完成对象身份、CLI脱敏及输出目录碰撞；它们不重复计为16个案例的业务成功数。[执行源码快照](../evidence/airline-a14-checkpoint-20261117-run1/source-snapshot.json)绑定了脚本、原适配器、依赖锁及所用框架源码。

完整航空回归**551项通过、0跳过，54.425秒**，包括新增10项边界测试，见[完整日志](../evidence/airline-a14-checkpoint-20261117/full-airline-tests.log)。35个测试模块及所执行源码均保存摘要；[独立复核](../evidence/airline-a14-checkpoint-20261117/independent-review.md)与其他记录在[阶段证据目录](../evidence/airline-a14-checkpoint-20261117/)单独保存。fixture结果继续保持模型质量`null`、人工状态`human_pending`，新增真实调用0。

从求职项目的当前价值看，正式检查点接入不是这条60秒短流程的交付前置条件。已有PG队列、进程故障及同机备份验证可以展示可靠性边界；后续更应补齐政策RAG的中文／跨章错误分析、独立人工标签及有明确预算的真实模型验收。固定RAG与全文对照继续保留，人工标签仍为 `human_pending`、模型质量仍为 `null`，原真实调用额度8／8已用尽，本轮不扩额。
