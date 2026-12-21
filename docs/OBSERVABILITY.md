# 本地观测关联、脱敏与故障隔离

2026-11-07。已在独立业务宿主内接通 request → task → attempt → host run → dispatch 的诊断关联、工作区指标和白名单结构化日志。原 Onyx 循环、模型/工具预算和固定 RAG 对照保持。此次模型全部为替身，没有安装新监控服务或开放外部出口。

## 两个授权查询接口

| 接口 | 返回内容 | 权限与边界 |
|---|---|---|
| `GET /requests/{request_id}/trace` | 请求 trace_id、修订、累计预算、最近 50 个任务、领取尝试、run、派发引用/种类/回执状态、任务事件及快照可用标记 | 沿用当前成员、工作区、业务角色校验；跨工作区/已撤销身份拒绝；不触发模型、续租、重试或恢复。超过 50 个任务返回 truncated=true。 |
| `GET /observability/metrics` | 本工作区 task 状态计数、模型/工具派发的 completed/reserved_unknown 数、已结束但没有私有快照的尝试数 | 只汇总当前授权工作区，不暴露其他工作区计数或全局 Worker 指标。是数据库当前累计事实，不是 Prometheus/OTel 实时指标服务。 |

所有查询继续使用 loopback API 的 Bearer 认证和 no-store/CSP 头。新路由只挂到 PostgreSQL 队列组合；旧 SQLite 演示不提供这两个队列诊断接口。示例输出见 `evidence/observation-probe-release/trace-redacted.json`。

trace_id 从宿主生成的请求 ID 派生，在补充信息、重试、领取接管之间保持稳定。attempt_id 从 task ID、owner_version、host run ID 派生，因此接管后不同。worker_ref 与日志 owner 都是相同的 Worker ID 摘要；dispatch_ref 绑定 host run 与原派发 ID，不直接公开模型可控制的 tool call ID。它们是本项目关联标识，不是认证凭据、匿名化保证或 W3C/OTel span 实现。

查询直接投影已有业务事实，不新增业务状态表，不建立另一份可能影响交付的日志账本。选择列不读取输入上下文、工具结果、草稿正文或 runtime_audit.snapshot。快照状态只显示是否存在和原 runtime 是否 idle；快照缺失可能是尚未完成收尾、取消/失去所有权或存储故障，不能仅凭该计数断言模型运行失败。

## 普通日志允许输出的内容

新增 `observability.py` 对出口执行字段及值白名单。Worker 的 attempt_started/attempt_exited 事件带宿主 request/task/run、修订、attempt_id、所有权版本、时间和退出码；退出事件的 child_exit 只是子进程生命周期原因，业务成功与否仍查持久 task/run 终态。正常日志例子见 `worker-redacted.json`。

API 的 http_completed 事件只记录服务端生成的 http_id、方法、固定路由模板、状态码及延迟。HTTP 回应增加 `X-Workbench-HTTP-ID`；不采信同名入站头。只有成功的业务请求才可附带经格式筛选的路径关联 ID，拒绝响应不回显调用者提供的 ID，防止 UUID 形态的秘密被当作合法关联字段记录。未知路径只记录 unmatched。可用 http_id 关联一次 HTTP 请求，再用持久请求/任务 ID 与 Worker 记录对应。

日志不收集 Authorization、查询字符串、请求正文、工具参数/结果、草稿、原始异常字符串或私有上游快照。未知 reason 归为 other，Worker 身份转换为摘要，额外字段丢弃。这里处理的是普通结构化出口；原始 runtime_audit 私有快照仍可能包含上下文，不通过新增接口导出。其数据库权限沿用原宿主，尚未提供加密、自动留存清理或面向外部的快照下载功能。

API 日志写入本组合私有 `api.log`，Worker 日志写入 `worker1.log` / `worker2.log`；这些文件继续 600 权限。上游执行子进程 stdout/stderr 仍不转发到普通日志。SQLite 默认入口没有新增日志出口配置。

## 出口故障与业务交付

原实现同步调用 Worker 的 emit 回调，写日志抛错可能进入执行收尾，提前结束任务。本次改为每进程一个 daemon 导出线程和最多 64 条待导出记录，业务线程只执行白名单处理和 put_nowait。写入异常只增加进程内 export_errors，队列满增加 export_dropped；不递归记录异常、不重试出口、不新建模型派发或执行线程。出口永久阻塞时，导出线程可能一直被占用，后续日志会丢弃；线程和队列数量有界，业务继续执行。

Worker 收尾最多等待 100 ms 刷出日志；这是最佳努力出口，允许进程退出时丢失尾部日志，不宣称日志可靠投递或 exactly-once。错误/丢弃计数目前是进程内统计，可通过 run_once 返回的 observation 或正常可用的退出事件看到，未建立独立持久告警出口。API 不等待导出线程完成请求日志。

私有 runtime_audit 写入现在与业务结果分离：先完成原预算/交付事务，再尝试保存诊断快照；快照存储/序列化错误增加 runtime.audit_failures，释放运行句柄，不覆盖已提交终态，不把成功变为客户端异常，不自动重放模型。业务事务自身失败仍按原规则处理，未知派发继续计入预算；新增 trace/metrics 可读到 missing snapshot 和 reserved_unknown，但不会“修复”或重发它们。

## 验证

| 证据 | 结果 |
|---|---|
| `observation-probe-first/tests.log` | PostgreSQL 36/36，17.511 秒；原快照故障检查更新为验证正常返回已提交状态、计数 1、仅一次模型调用及运行句柄释放。固定 RAG/Agent 共享预算资料检查仍在其中。 |
| `observation-probe-first/queue-tests.log` | 首轮队列 18/19；新增路由被放在 app 初始化之前，创建队列 API 时失败。修正注册位置；原始失败及该轮清理保留，专项尚未执行。 |
| `queue-probe-observation-final/queue-tests.log` | 队列回归 19/19，10.913 秒；重启和清理通过。 |
| `observation-probe-final/observation-tests.log` | 新专项 12/12，9.141 秒。 |
| `observation-probe-release/observation-tests.log` | 加强拒绝响应的路径 ID 处理，增加 UUID 形态秘密检查后 12/12，8.938 秒；重启和清理通过。 |
| `workflow-probe-observation-regression/tests.log` | SQLite 业务 22/22，13.331 秒。 |
| `stack-probe-observation-regression/tests.log` | 真实 Chromium/API/PostgreSQL/双 Worker 组合 6/6，18.936 秒；临时状态和卷清理通过。 |

12 项专项覆盖：各层标识关联；普通日志/查询无私有内容；跨工作区与成员撤销；未知派发反复查询不重发；快照存储失败后草稿有效且幂等确认；真实 Worker 的日志抛错；永久阻塞与队列溢出；正常日志与 trace 对应；HTTP 正文/头/query/未知路径/UUID 形态秘密脱敏；HTTP 出口抛错后仍只提交一个任务；有界队列行为；最多 50 个历史任务；接管前后 attempt 更新而 request trace 保持。这些条件组合在 12 个测试方法中，不按断言数累计测试成绩。

真实 Worker 故障注入中，出口抛错两次或阻塞溢出时仍以一次 attempt 生成草稿，替身模型/工具预算为 3/2，后续 claim 无任务可重放。快照故障测试返回原草稿、快照缺失计数为 1，重复相同确认键只产生一个工单。敏感值均为专用合成 canary，未使用第一项目或其他服务凭据。

## 使用与剩余范围

启动方式沿用 `sh scripts/run_local_stack.sh start --fixture`。本轮开始时已有 18182 实例运行（PID 51795），保持未重启，因此不能假定该进程已加载新接口；新代码已在全新隔离实例中验证，下次正常 stop/start 后生效。读取诊断时使用当前工作区支持/审核人员令牌，令牌仍从本项目 access.json 获取，不放入日志或文档。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-onyx/bin/python scripts/run_postgres_probe.py evidence/observation-probe-NEW --suite observation
```

`--suite all` 现在依次执行 storage、queue、observation 三组；只跑 queue/storage 保留原选项。探针使用独立禁网 namespace、专属 PG 容器/卷/凭据，结束清理。本次未重跑整套性能压测，前一轮 1/5/20 数字是添加这些观测代码前的性能基线，不能写成当前版本已复测的指标。

已有的是本地诊断和结构化出口，没有部署 OpenTelemetry collector、集中日志平台、指标面板或告警，没有端到端供应商 token/费用统计，也未完成日志轮转和跨进程持久丢失计数。第一项目冻结，无付费模型调用或远程发布。下一步推进资料导入的独立解析沙箱和资源/文件/网络隔离；对象存储和资料生命周期仍需按实际选型推进，人工题集审核及真实模型验收继续待办。
