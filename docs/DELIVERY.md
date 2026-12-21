# 本地工程交付入口

当前交付是可操作、可复核的技术支持工作台工程版本：固定 Onyx 原 runtime + 独立业务宿主，模型使用显式替身。可以复现工具反馈循环、持久澄清、人工确认、资料生命周期和故障恢复；真实模型效果及开发题人工审核仍待完成，不据此宣布整个项目最终验收结束。

## 先看什么

| 目的 | 入口 |
|---|---|
| 从业务到源码系统学习项目 | [11 章实战教程](tutorial/README.md)、[当前 API 参考](tutorial/API_REFERENCE.md) |
| 看当前系统和技术取舍 | [架构](ARCHITECTURE.md) |
| 核对上游复用与新增工作 | [贡献边界](CONTRIBUTIONS.md) |
| 操作一次完整业务演示 | [演示步骤](DEMO_GUIDE.md) |
| 看六类要求的证据与限制 | [工程范围](ENGINEERING_STATUS.md) |
| 对照检查日志和性能结果 | [机器可读证据索引](DELIVERY_EVIDENCE.json) |
| 审核开发样本与核对原题检索缺口 | [审核包/评测准备](EVALUATION_PREPARATION.md) |
| 核对 RAG 与 Agent 共用查询规则 | [混合中英检索](MIXED_QUERY_RETRIEVAL.md) |
| 核对尚未启用的旧版本资料 | [官方版本资料候选](VERSION_EVIDENCE_CANDIDATE.md) |
| 查历史判断、失败与修正 | [M0 时间线](M0_REVIEW.md)、[完整记录](../evidence/RESULTS.md) |

本轮交付核验：只读检查通过，三段代表性回放 **3/3，29.364 秒**。直接查看 [业务回放记录](../evidence/delivery-replay-final/walkthrough.json)、[脱敏 trace](../evidence/delivery-replay-final/trace.json)、[待审核截图](../evidence/delivery-replay-final/02-draft.png)、[清理结果](../evidence/delivery-replay-final/cleanup.json)。这些是工程演示，未新增真实模型成绩。

## 本机检查与回放

本机已准备 Python 3.13.5 的独立 `.venv-onyx`、参考源码、固定 Docker 镜像、Chromium/字体及 tokenizer 缓存。运行环境是 Linux/WSL + 可访问 Docker；需要至少 4 GiB MemAvailable、新状态目录和空闲端口。这里的“本地可复现”依赖这些缓存，尚未交付一条命令从空白新机器安装全部内容的发行包。

```sh
cd /home/zry/workspace/Support-Workbench
# 只读核对源码、开发样本、证据和本机运行条件；不启动服务。
sh scripts/run_delivery_check.sh
# 只有文件/历史证据核对，不要求 Docker/浏览器就绪。
sh scripts/run_delivery_check.sh --artifacts-only
# 全新输出目录；复现代表性业务/资料/未知派发流程，结束删除测试资源。
sh scripts/run_delivery_replay.sh evidence/delivery-replay-NEW
```

当前直接核对 80 个上游参考文件 Git blob、85 项来源清单 SHA256；早期 72 文件记录保留为当时快照。检查器还验证待人工审核标签、历史测试末尾结果、138 请求/30 导入证据、镜像和源码匹配、浏览器缓存、18189 空闲及解析槽空闲。它不读取令牌/密码内容，不拉镜像，不替任何演示停止服务；就绪检查不会预留资源，真正启动仍会复查。首次就绪检查把仅缓存 headless shell 误认为缺 Chromium；修正检测以匹配现有 Playwright 默认无头启动方式，没有下载新浏览器，原始失败保留在 `evidence/delivery-readiness-check/`。缺少环境时返回失败，而不是自动下载或改系统设置。

代表性回放使用新容器组合、真实 Chromium/HTTP/PG 和解析容器，模型为替身；包含“澄清→补充后新 run→检索/回读→草稿→人工确认→刷新保留”、资料上传/纯文本预览/下载/角色隔离，以及停止重启后未知派发不重放。它是便于审阅的三段回放，不重跑整套负载或把继承用例重新累计成测试总数。输出 preflight、walkthrough、脱敏 trace、截图、重启/清理记录和测试日志；凭据留在临时私有状态中并随清理删除。

## 持续操作一个实例

```sh
# NEW 必须换为全新目录；端口空闲时才启动。
sh scripts/run_container_stack.sh start --state runtime/review-demo-NEW --port 18189 --fixture
sh scripts/run_container_stack.sh status --state runtime/review-demo-NEW --port 18189
sh scripts/run_container_stack.sh stop --state runtime/review-demo-NEW --port 18189
```

令牌在 `runtime/review-demo-NEW/access.json`，角色分别是 `demo-support`、`demo-reviewer`、`demo-editor`。stop 保留专属卷、原件和凭据；再次 start 同目录/端口继续原状态。当前 18182/18186 是原宿主实例，已有业务数据未搬迁，也未获得容器限额。不要用新目录命令覆盖它们。

固定应用镜像约 674.1 MiB。若镜像/源码不匹配，先查 [容器说明](CONTAINER_STACK.md)，只在新证据目录构建并使用全新状态验证；不能绕过摘要检查热换旧实例。初次复制到新机器的依赖、参考源码获取、镜像构建与系统兼容尚需单独准备；`requirements.lock` 是已解出的环境记录，不等于已验收跨平台一键安装。

## 如何复核关键结果

| 范围 | 证据与复现方式 |
|---|---|
| 原循环、停止/原生暂停机制 | [原循环报告](ONYX_RUNTIME_PROBE.md)，`sh scripts/run_onyx_probe.sh evidence/onyx-probe-NEW` |
| 工作台、角色、容器限额/故障 | [容器报告](CONTAINER_STACK.md)，`sh scripts/run_container_probe.sh evidence/container-probe-NEW` |
| 数据库与原件同版离线恢复 | [恢复报告](BACKUP_RESTORE.md)，`sh scripts/run_backup_probe.sh evidence/backup-probe-NEW` |
| 并发及导入混合负载 | [性能报告](CONTAINER_PERFORMANCE_RESULTS.md)，`scripts/run_container_performance.py` 后接 `scripts/summarize_container_performance.py` |

真实解析探针共用本项目单槽，以上探针应顺序运行。完整性能数据已经保存，不必为了阅读报告再次量测。失败记录保留，已有目录拒绝覆盖，命令均显式使用替身；没有远端模型配置步骤。

## 停止、恢复与回滚

- 正常结束使用对应启动器的 stop，作用范围由专属 label、状态目录和镜像/进程身份核对。普通 stop 不删业务数据，测试回放则只删除它新建的测试资源。
- 数据回滚先按 [备份恢复](BACKUP_RESTORE.md) 停止待备份实例，再导出；恢复始终写入新目录/卷和新凭据，当前输出 `backend=host`、服务停止。容器部署恢复转换尚未实现，不自动继承容器配额。
- 版本回退不修改历史 SQL 或忽略校验。当前没有应用镜像/数据库的自动降级功能；保留原实例停止状态，在新目标恢复同版本备份并核验，是否切换入口由操作者明确决定。
- 发现运行中的源实例、损坏原件、错版本或恢复中断时保留现场并拒绝可启动发布。未知模型派发仍保留预算和失败事实，不能靠恢复清空后再次派发。

已处理 [混合中英查询阻断](MIXED_QUERY_RETRIEVAL.md)，保持固定 RAG 与 Agent 共用规则；纯中文语义检索仍未实现。下一步人工核准当前样本包、补足版本证据和独立验收集；真实模型接口/隐藏重试/费用预算也须另行落实。当前没有这些成绩。工程范围以 [六类表](ENGINEERING_STATUS.md) 为准，未实现集中告警、多机高可用、S3、PDF 或生产运维 SLA。
