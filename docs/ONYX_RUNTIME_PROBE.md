# Onyx 原循环接入验证（2026-11-07，Asia/Shanghai）

结论：**原 Onyx Agent runtime 可在本机独立依赖环境、操作系统断网条件下运行，并接入模型/工具额度拦截。** 13 项机制检查通过。下一段实现沿用这个原循环，不另写 Agent 调度器。此结论不等于完整 Onyx 应用、ChatAgent、RAG、社区鉴权或 M1 业务流程已通过。

## 执行范围

- 固定提交 `a757433ddef3b75a4286e026ee943c6bc63950bc`。实际导入 `onyx.agents.runtime.Agent`，没有 monkeypatch 循环、调度器、工具执行或恢复逻辑。
- 新增代码仅为 `integration/onyx_probe/` 中模型替身、工具替身和检查；复用 `src/support_workbench/guard.py` 的本地额度账本。
- 本次取到的 72 个 Onyx 参考文件逐一计算 Git blob SHA1，与该提交的 Git tree 对照。初次通过文本工具保存时每份文件多了一个末尾换行，现仅在移除该字符后恰好匹配 Git blob 时规范化；变化记录在 `evidence/onyx-source-normalization.json`。没有修改上游逻辑。
- 旧清单保存在 `evidence/m0-initial-source-manifest.json`；当前清单包含新增依赖，且排除 Python 自动生成的 `__pycache__`。`evidence/onyx-source-verification.json` 独立于本地 SHA256 清单验证上游原始字节。
- 不是整个仓库安装。只抓取此导入链的 Python 模块、上游许可证和必要元数据。模型目录仅取 `_supplement.json`；使用无目录条目的本地替身模型 `ollama/support-fixture`，不验证真实模型能力目录。
- `.venv-onyx` 与前次数据复现的两个环境分开；Python 3.13.5、Pydantic 2.12.5、FastAPI 0.133.1、LiteLLM 1.100.4、tiktoken 0.13.0 等按上游直接版本安装，完整解析版本见 `evidence/onyx-probe-requirements.lock`。它是探针环境锁，不是完整 Onyx uv.lock 的等价环境。

## 隔离与可复现命令

准备依赖需要下载包，准备 tiktoken 需要下载分词表；这些均已在独立目录完成，没有调用模型。tiktoken 使用项目内 `runtime/tokenizer-cache`。

```sh
cd /home/zry/workspace/Support-Workbench
# 新输出目录；脚本会拒绝覆盖已有运行，保留首次失败
sh scripts/run_onyx_probe.sh evidence/onyx-probe-new-run
python scripts/verify_onyx_sources.py
python scripts/validate_artifacts.py
```

脚本以 `env -i` 清空继承的应用环境，不注入凭据；`ONYX_AIRGAPPED=true` 和 `LITELLM_LOCAL_MODEL_COST_MAP=True` 禁用在线目录更新；`unshare --user --map-root-user --net` 创建独立用户/网络命名空间，恢复子进程继承断网环境。未启动 API 或任何监听端口。

`prlimit` 设置每进程 4 GiB 虚拟地址空间和 60 CPU 秒，外层 `timeout 60` 限定运行时间。**这是每进程限制，不是整棵进程树的 4 GiB RSS 总额度**，没有将其包装成部署级 cgroup 限制。也没有挂载/文件系统隔离，不能当作解析不可信附件的沙箱完成证据。参考代码只执行受控测试，不执行社区问题中抓取的代码。

## 首次失败及修正

首次 `evidence/onyx-probe-first/tests.log`：12 项，10 通过、2 错误。

1. 重试测试只给当前请求，没有历史；注入上下文错误后，没有可压缩的完整历史，上游结束为 ERROR，未进入重试。修正为提供已完成历史，并把预期设为 **一逻辑步骤、三次模型替身调用**：首次生成失败 → 历史摘要 → 再次生成。同时新增“没有历史时停止且只派发一次”检查，保留首次发现。
2. deadline 测试用 `Exception` 捕获取消，但上游 `AgentCancelled` 继承 `BaseException`，用于绕开普通模型/工具错误恢复。改为精确捕获该类。该设计也要求宿主清理使用 finally，不能只依赖 `except Exception`。

首轮还有模型目录缺失的日志；补入同提交的 `_supplement.json` 后复测不再出现该警告。未用假目录内容替代，也未请求在线模型目录。

复测 `evidence/onyx-probe-retest/tests.log`：**13/13 通过**。日志里的工具故障、模型额度拒绝和无历史压缩错误是有意注入并断言的失败路径，不是被忽略的测试失败。

## 机制证据

| 场景 | 实测结果 | 边界 |
|---|---|---|
| 明确请求 | 1 次替身调用完成 | 替身不证明真实回答正确率 |
| 零命中反馈 | first 查询无命中 → 模型替身读到 ToolResultMessage → 换查询 → 收到证据 → 完成；3 次替身调用 | 替身明确按工具回执分支，无题号路由；仅证明反馈可达和循环机制 |
| 非法工具 | 请求 shell 被上游拒绝，合法工具未被误执行；错误进入下一次决策 | 不测试真实 Shell；没有执行权限 |
| 模型伪造 workspace 参数 | 宿主参数检查拒绝；工具未执行 | 不是 Onyx 真实身份/ACL 端到端测试 |
| 模型额度 | 试图运行 9 步，实际只派发 4 次，第五次在模型替身执行前拒绝 | 上游最终为 ERROR；业务层仍需映射为预算耗尽终态 |
| 一步内额外调用 | 1 步出现 3 次替身调用，摘要 invoke 也计数；首个失败派发额度保留 | 真实供应商 SDK 内部重试尚未接入，不能保证生产传输层计数 |
| 无历史上下文错误 | 1 次派发后 ERROR 停止 | 并非所有上下文错误都会自动重试 |
| 并行工具额度 | 一批 9 个工具请求，仅 6 个执行，其余反馈预算错误 | 使用本地 SQLite 事务；非两 Worker/PostgreSQL 竞争验证 |
| 原生步骤上限 | 持续请求工具在 2 步后 LIMIT | 不能代替实际模型/工具派发额度 |
| 取消 | 取消后模型替身的迟到输出不成为最终答案，状态 CANCELLED | 不能撤销已经发生的供应商费用 |
| 截止时间 | 已过期 run 在派发前停止，调用 0 | 不是阻塞网络调用的超时测试 |
| 工具异常 | 工具失败成为 is_error 回执，下一次决策可给出无法查证的结果 | 未测试真实索引/存储故障 |
| 跨进程暂停恢复 | 一个已完成工具 + 一个待补充工具；持久化 JSON 并 handoff；新解释器重建，补充后继续；已完成工具重放次数 0 | 只测原生 ExecutionCheckpoint；未走 ChatRunStore/PostgreSQL 租约/鉴权，也未实现业务请求修订恢复 |

每个场景保存 `test_*.json` 的运行快照和模型替身输入。`checkpoint.json`、`resume-trace.json`、`resumed.json` 保存跨进程恢复证据。仅有结构化行动、工具回执和最终输出，没有要求或记录模型隐式思维链。

## 实测资源

复测 `/usr/bin/time -v`：墙钟约 4.27 秒，最大驻留内存 245,376 KiB（约 239.6 MiB）。该读数按 time 的进程/子进程资源统计口径，**不是并存进程 RSS 总和，也不是服务性能指标**。单次短测试不能代表长期泄漏、生产并发或真实模型延迟。

新增环境约 325 MiB，分词缓存约 1.7 MiB，上游参考目录约 2.3 MiB（测量时包含先前导入生成的字节码，不含 pip 共享下载缓存）。没有拉取数据库、OpenSearch、对象存储或模型服务镜像；完整 Onyx RAG 的峰值内存/启动时间仍未测。

## 对后续实现的决定

**已确认**：受限 Agent 的循环优先复用该提交的社区 runtime。预算拦截要同时覆盖 stream 和 invoke；错误/重试、历史压缩均不能绕过。暂停恢复必须使用持久检查点和所有权交接，不能把 SSE 回放当执行恢复。宿主需处理 BaseException 取消路径及明确的业务停止原因。

**尚未确认**：完整 Onyx Web/API/RAG 栈作为应用底座；ChatAgent/ChatRunStore 的可部署依赖、社区身份的查询/回读/缓存隔离、完整栈资源成本。M0 仍未整体关闭，不因此另换框架或将固定基线改名为 Agent。

接下来实现的最小垂直切片应把固定资料检索与证据回读绑定到宿主身份，让固定 RAG 和原 runtime 共用检索及模型网关，然后在两个身份下验权限。资源试验应先用独立持久数据库与最小检索组件，不直接启动上游默认整栈。业务 needs_info、新消息修订、草稿版本确认仍是 M1 待办，不能用此处原生工具输入恢复代替。

实际真实模型调用 0，新增模型费用 0；无远程 commit/push/发布；第一项目未修改、未重启。
