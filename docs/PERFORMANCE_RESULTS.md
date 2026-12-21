# 本地组合并发与内存实测

后续容器量测：[资源受限容器与导入混合负载](CONTAINER_PERFORMANCE_RESULTS.md) 已完成。容器版 20 并发无导入/有导入吞吐为 0.630/0.548 草稿/秒，状态读 P95 69.1/225.0 ms；不能将下文历史宿主数字当当前容器成绩，cgroup 内存与 RSS 口径分开。

2026-11-07。按执行前的[量测协议](PERFORMANCE_PLAN.md)，使用固定 100 ms/调用的模型替身、10 KiB 用户输入和两个 Worker，完成 1/5/20 并发各三轮突发。**78/78 计时请求生成有效草稿，状态查询 P95 均低于预设 500 ms 目标**；逻辑 running 上限为 2。原 Onyx runtime、宿主预算和资料工具仍参与执行，但这些结果不证明真实模型效果或真实供应商吞吐。

## 延迟、吞吐和内存

| 并发 | 草稿数 | 状态读 P50/P95 ms | 排队 P50/P95 s | 执行 P50/P95 s | 观察到终态 P50/P95 s | 草稿/s |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3 | 12.6/16.8 | 0.318/0.356 | 1.212/1.226 | 1.613/1.617 | 0.620 |
| 5 | 15 | 13.0/18.9 | 2.102/4.024 | 1.201/1.236 | 3.496/5.417 | 0.930 |
| 20 | 60 | 14.5/53.5 | 9.250/19.261 | 1.352/2.203 | 11.798/20.920 | 0.926 |

| 并发 | API RSS MiB | Worker 1 含子孙 RSS MiB | Worker 2 含子孙 RSS MiB | 同时刻宿主服务 RSS 总和 MiB | PG current MiB |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 60.7 | 180.2 | 180.1 | 293.4 | 88.0 |
| 5 | 61.2 | 180.7 | 180.2 | 421.6 | 95.3 |
| 20 | 63.7 | 180.5 | 180.4 | 424.2 | 119.6 |

PG 生命周期 memory.peak：120.5 MiB；宿主 MemAvailable 最低 8058.6 MiB；生成器采样 RSS 最大 97.8 MiB。

以上 RSS/current 为约 200 ms 采样最大值。共享页在 RSS 总和可能重复计数；PG cgroup 含缓存和采样工具，不能与 RSS 混作同口径峰值。阶段内部最大采样间隔见 summary.json；原 result.json 的 scenario memory.sample_max_gap_s 也包含轮间准备间隔。

HTTP 原始记录包括预热，统计表排除预热。准备输入、后验核验和人工确认不进入吞吐窗口。1 并发仅 3 个完成样本，其 P95 为最大值。

## 结果解释

5 和 20 客户端的有限突发吞吐约为 0.93 草稿/秒，增加提交者后吞吐基本不增长，排队 P95 从 4.024 秒升至 19.261 秒；20 并发的入队 POST P95 为 431.8 ms，观察到草稿的端到端 P95 为 20.920 秒。读取仍响应较快，不代表所有任务会立即完成。

执行阶段含每次新建子进程、上游依赖导入、数据库访问和三次固定 100 ms 延迟；此次没有逐项 profile，不能将全部剩余时间归因于某一个组件。没有为了本轮数字改变 Worker 的 500 ms 消费轮询、两个执行槽、事务锁或预算，也没有换成固定 RAG 生成路径。

20 并发时 API 采样 RSS 最大 63.7 MiB、两个 Worker（各含其子孙进程）分别约 180.5/180.4 MiB。同一采样时刻的 API + Worker RSS 总和最大 424.2 MiB；不等于三个组件各自最大值的相加，也不等于独占物理内存。PG cgroup current 采样最大 119.6 MiB，生命周期 memory.peak 最大 120.5 MiB；其口径包含缓存及容器内采样工具，按 [Linux cgroup v2 定义](https://docs.kernel.org/admin-guide/cgroup-v2.html)单列，不与宿主 RSS 混加。

共 486 个内存样本，阶段内部最大采样间隔约 210.2 ms，PG 数据龄最大 203.0 ms；宿主可用内存最低约 7.87 GiB，高于预设 3 GiB 停止线。负载生成器的 RSS 最大 97.8 MiB，单列而非纳入服务开销。这里仅给出采样最大值，短于采样间隔的宿主 RSS 峰值可能遗漏；PG memory.peak 则为内核容器生命周期记录。PG 维持配置的 512 MiB / 1 CPU / 128 PID；API 与 Worker 仍没有独立 RSS/cgroup 强制限额。

本机 16 个逻辑 CPU、约 15.2 GiB 内存；已运行的 18182 服务原样保留，新测试用 18184、专用凭据及专属数据库卷。数据库只含四段固定资料和本轮合成请求；场景是同一工作区热点、三轮有限突发，不是多租户/大资料库/长期稳态/资料导入干扰测试，也没有模拟真实模型的延迟分布或错误率。

## 正确性核验与原始记录

- 78 个计时请求均恰好 1 task / 1 attempt / 1 run / 1 draft，替身模型/工具次数均为 3/2；全部派发回执为 completed。一个预热请求排除在统计之外，包含预热共 79 次入队。
- 逐个验证引用属于本工作区。对每个计时请求连续两次相同确认键提交，78 个请求各保留一张工单；第二工作区的请求、任务、证据及确认访问共 312 次，全部 403。确认和跨域验证在计时窗口外进行，不计入吞吐。
- 根据持久 attempt 开始/完成时间重建并发，最大为 2，最终归零。多个 Worker 仍仅是任务消费者，不是 Agent 完成证据。
- 成功读状态样本数分别为 21、191、2648；计时 HTTP 错误为 0。原始 http.jsonl 含预热，所以总数比统计表多 6 次 GET 和 1 次 POST。
- `result.json` 保存逐轮结果、DB 时戳、预算、核验与清理；`http.jsonl` 保存每次计时 HTTP；`memory.jsonl` 保存逐点资源采样；`requests.csv` 为逐请求便于复算的表；`summary.json` / `SUMMARY.md` 为派生统计。`worker1.log` / `worker2.log` 为本轮结构化任务日志；代码摘要保留于 implementation-sha256.json。

`result.json` 中 scenario.memory.sample_max_gap_s 同时包括轮间准备间隙；后处理使用原始样本相邻且同阶段的数据计算真正的阶段内部间隔，字段为 summary.json 的 sample_gap_within_phase_max_s，没有改写原始记录。

## 首次失败与收尾

`evidence/performance-probe-first/` 在启动负载前失败：Docker daemon 的 PID 命名空间对当前宿主不可见，直接读 `/proc/<container_pid>/cgroup` 得到 FileNotFoundError。该轮没有负载样本，不能计为性能失败或成绩；测试容器、卷和私有目录正常清理。

修正为单个持续 `docker exec --user=postgres` 只读采样本次测试容器的 cgroup 文件，相关 shell/cat/sleep 开销纳入 PG。正式有效记录在 `evidence/performance-probe-second/`；不覆盖首轮日志。所有门槛、正确性核验及清理通过。

本轮临时 API、Worker、PG 容器、专属卷和凭据全部清理。第一项目 git 状态与执行前一致，已有 18182 监听 PID 保持 51795。没有修改应用运行实现、安装新依赖、拉镜像、调用付费模型或远程提交/发布；新增的是量测工具和报告，固定 RAG 对照保留。

## 复现与下一步

```sh
cd /home/zry/workspace/Support-Workbench
env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 .venv-onyx/bin/python scripts/run_performance_probe.py evidence/performance-probe-NEW
.venv-onyx/bin/python scripts/summarize_performance.py evidence/performance-probe-NEW
```

使用新的输出目录，18184 必须空闲且启动前 MemAvailable 至少 4 GiB。脚本不重发失败请求；发生错误记录失败并清理。现有结果对应 implementation-sha256.json 中的版本；后处理摘要另外保存，统计不依赖再次运行模型。

下一步补 request/task/attempt/run/dispatch 的观测关联、结构化日志脱敏，以及观测出口失败不导致业务重发的故障验证。对象存储、资料解析沙箱、导入隔离、人工题集审核和真实模型效果仍待推进，六类工程要求尚未全项完成。
