# 可选容器组合：进程树资源限制与解析代理

最新查询更新：[共用中英混合字面查询](MIXED_QUERY_RETRIEVAL.md) 已本地重建并完整回归 **22/22，83.461 秒**，包含 API 镜像内部两条中文原题检索。当前镜像见 [mixed-query-image-build/image.json](../evidence/mixed-query-image-build/image.json)，`sha256:2c112bbc29c03992d87b441c7c0bd11d47375079c9e674f99a6ab0347207f077`，706,800,229 字节（约 674.1 MiB）。历史构建、首次故障与原性能数据保留；原旧外层镜像 ID 在覆盖标签后不可访问，已从缓存重建可核对的旧版快照并修复构建器标签保留，详见查询报告。没有重跑性能或迁移已有宿主演示。以下容器入口初次交付的 21 项及镜像 ID 为历史记录。

后续负载更新：[容器并发与导入混合量测](CONTAINER_PERFORMANCE_RESULTS.md) 已完成，138/138 草稿、30/30 导入，混合状态读 P95 225 ms；原始结果保留吞吐/排队退化。以下“未重跑容器性能”对应容器入口首次交付时状态，最新数字以专项报告为准。

2026-11-07。新增 `run_container_stack.sh`，在全新状态中运行 API、两个 Agent Worker、导入 Worker 和解析代理。数据库与单次解析容器沿用固定镜像及限额。真实 Chromium/HTTP/PG/容器专项最终 **21/21，81.425 秒**；模型仍为显式替身。

这是一个新增启动方式。现有 18182、18186 仍为原宿主进程组合，没有停止、迁移或获得本节的容器限额。本轮只保留本地应用镜像和证据，测试服务、网络、卷、状态均清理，不增加第三个常驻演示。

## 使用与版本

本机已构建镜像，最新记录在私有 `runtime/container-image.json`，以顶部最新更新为准。容器入口首次最终构建证据见 `evidence/container-image-build-final/image.json`，当时 ID 为 `sha256:dd9d4283d0f0a5441d6b90b8475765ab933aa51e614189b594d62d3e3d810b92`，Docker 报告 Size 为 706,795,381 字节（约 674.1 MiB，含基础层，不是独占磁盘增量或运行内存）。

```sh
cd /home/zry/workspace/Support-Workbench
# 另建实例；先核对端口与资源，替换 NEW 为新名称。
sh scripts/run_container_stack.sh start --state runtime/container-demo-NEW --port 18189 --fixture
sh scripts/run_container_stack.sh status --state runtime/container-demo-NEW --port 18189
sh scripts/run_container_stack.sh stop --state runtime/container-demo-NEW --port 18189
```

访问 `http://127.0.0.1:18189`，令牌在该实例的 `access.json`。正常 stop 保留实例容器、专用网络、数据库卷、原件和凭据；再次 start 使用原状态，不自动升级镜像。旧 `run_local_stack.sh` 拒绝操作容器状态，避免意外启动一套没有限额的宿主进程。

若源码改变，需要重新构建并核验；构建使用一个尚不存在的证据目录：

```sh
.venv-onyx/bin/python scripts/build_runtime_image.py --output evidence/container-image-build-NEW
```

构建先检查本机已有固定 Python 基础镜像，复制当前独立 `.venv-onyx` 的依赖、明确列出的源代码/静态文件/Onyx 参考模块/替身适配器和 tokenizer 缓存；不复制工作区、运行数据库、上传资料或凭据。没有 pip 安装或镜像拉取。BuildKit 使用 `--pull=false --network=none`，构建日志、依赖版本和应用文件 SHA256 保留。Onyx LICENSE 与依赖包元数据随文件保留。

当前构建器在覆盖 `local-fixture` 前给 `runtime/container-image.json` 中上一镜像建立 `retained-<ID前24位>` 标签，校验自身项目/镜像标签和 ID；上一镜像缺失或保留标签冲突时拒绝继续。保留记录在新构建输出目录的 `retained-previous-image.json`。首次构建无上一指针时按原流程；保留镜像不等于自动回滚业务或忽略源码摘要。

先以只读挂载探针确认现有 cp313 依赖在缓存镜像的 Python 3.13.18 中可以导入 FastAPI 0.133.1、psycopg 3.2.13 和原 Onyx runtime，随后用完整流程验证。宿主仍为 Python 3.13.5。这是本机缓存依赖的可复现快照，不是从空环境下载依赖的可移植发行包；镜像含当前项目绝对路径，换目录/机器须重新构建与验证。

实例固定镜像 ID 及构建记录。启动复核源摘要，拒绝源码/镜像混用；重建最新镜像不会自动改已有实例的固定 ID。当前未实现镜像热更新、数据原地升级或通用 compose 发布包。

## 限额与挂载

| 组件 | 内存 / 额外 swap | CPU | PID 上限 | 网络与主要挂载 |
|---|---|---|---|---|
| API | 384 MiB / 0 | 0.5 | 64 | 独立桥接网络，只发布到 127.0.0.1；只读 DB 配置/socket/访问令牌，原件目录可写 |
| Agent Worker × 2 | 每个 768 MiB / 0 | 每个 1 | 每个 96 | network=none；只读 DB 配置与 socket；无令牌/原件/Docker socket |
| 导入 Worker | 192 MiB / 0 | 0.25 | 32 | network=none；只读 DB 配置/socket/原件/解析 RPC socket |
| 解析代理 | 192 MiB / 0 | 0.25 | 32 | network=none；私有 RPC 和解析暂存可写，固定 Docker CLI/解析代码只读；可访问 Docker socket，无 DB/令牌/原件库挂载 |
| PostgreSQL | 512 MiB / 0 | 1 | 128 | 沿用独立禁网数据库配置 |
| 单个解析容器 | 128 MiB / 0 | 0.5 | 16 | 沿用非特权、禁网及有界解析沙箱 |

单实例容器配置合计 2,944 MiB / 4.5 CPU，包含正常进程的全部子进程，不包含宿主 Docker daemon、启动器和测试程序；不是正常负载实测用量，也没有跨所有实例强制执行的 4 GiB 总配额。启动仍要求宿主至少 4 GiB MemAvailable。不能据此给原有宿主演示补记限额。

五个服务均非 root、只读根、cap-drop ALL、no-new-privileges，16 MiB noexec tmpfs、core=0、文件描述符限额 256；每个服务日志限 2 MiB × 2。运行环境来自镜像固定值，不继承宿主供应商密钥。普通文件、数据库和对象权限仍由原宿主契约检查，容器限额不能替代业务鉴权。

API 的桥接网络允许出站通信，不是禁网沙箱。首次尝试 Docker 内部网络时，本机映射端口无法通过就绪检查；只更改该网络方式后浏览器可以访问。其余四个服务和单次解析容器保持 network=none。未修改 Docker 全局网络/防火墙，也没有给业务容器增加 NET_ADMIN 或宿主网络。

## Docker 权限与停止恢复

原宿主导入 Worker 直接调用 Docker。新方式将调度放到独立代理，导入 Worker 通过私有 0600 Unix socket 提交原件字节和文件名；代理只接受这两个字段，不接受镜像、命令、路径或挂载参数。协议使用长度前缀，输入上限 350,000 字节、输出上限 1 MiB、完整接收期限、单处理槽和小型连接积压；服务核对同 UID，只有导入容器挂载该 socket。现有文件类型/大小/内容校验及项目单解析槽继续生效。

代理是**可信的 Docker 管理组件**，Docker socket 权限仍相当于宿主管理能力，cap-drop/非 root 不能抵消它。代理被攻破时不能承诺保护宿主；此设计只让 API、模型执行和普通导入处理不直接获得该权限。解析输入容器没有 Docker socket、DB 凭据或 RPC 挂载。宿主同 UID 操作者及 Docker daemon 继续属于信任边界，不把此处描述成通用任意代码安全执行服务。

Worker 显式处理 SIGTERM，在退出时清理执行子进程。暂停容器直接由 Docker stop 处理，避免恢复消费后再发停止指令的窗口。纯解析被正常终止时释放本次尝试，使用已有 2/4 秒退避和最多三次尝试；即使重复正常终止也不能无限重试。Agent 已派发模型的预算/未知结果仍不重放。

解析容器是由 daemon 创建的独立子资源，不在代理 cgroup 内，单独受 128 MiB 等限额和监督超时约束。代理被强杀时可能留下短时解析/已退出容器，由现有单槽机制在下次解析时核对标签并回收，不能把代理 cgroup 清理等同全部 Docker 子资源已经消失。

[离线备份工具](BACKUP_RESTORE.md) 已支持停止后的容器实例，并拒绝服务仍运行时备份。恢复目前明确返回 `backend=host`，生成停止状态的新宿主组合，不自动继承容器限额或启动服务；恢复到容器部署的转换尚未实现。现有实例镜像/网络不会通过备份跨环境复制。

## 验证、实际故障及范围

| 证据 | 结果 |
|---|---|
| `container-image-build` / `-release` / `-final` | 三次本地构建记录。首次复制后补完整 RPC 接收期限；最终补 Worker SIGTERM 和纯解析关闭逻辑。未下载依赖/基础镜像。 |
| `container-probe-first` | 就绪超时，未进入用例；内部网络的本机端口不可达。容器、网络、卷、状态清理通过。 |
| `container-probe-second` | 17/20，162.890 秒；导入重启/后续导入等待失败、容器内 PID 1 暂停故障注入失败。原始记录保留。 |
| `container-probe-release` | 21/21，81.425 秒；停机处理修正，故障注入改为 Docker 发 STOP 并核对 `/proc/1` 状态为 T，补离线备份/恢复检查。 |

前 15 项复用原资料/业务浏览器契约：双 Worker 原循环、澄清与草稿/审核、取消/刷新/修订、未知派发、原件生命周期、跨域及迟到响应等；这些是同一批行为在新部署中的回归，不与旧测试相加充当独立用例。

新增检查保存 `isolation.json`：实际 cgroup 文件与 Docker 配置一致；Worker 看不到第一项目、访问令牌或 Docker socket，网络连接失败；API 仅发布本机端口。`resource-faults.json` 实际验证：768 MiB cgroup 内的超额子进程退出 -9、OOM kill 增量 1、memory.peak 为 805,306,368 字节；成功启动 94 个 sleep 子进程后后续创建被拒；两个计算子进程触发 CPU throttled 计数增量 21。故障子进程由操作员探针创建，未对用户任务故意耗尽资源；存活主 Worker 检查通过。这是资源强制执行证据，不是业务内存/吞吐基准。

还验证代理拒绝额外 command 字段、超长帧及不支持的文件类型；代理停止时不会发布资料，重启后按既有次数上限完成。故障辅助进程在 Worker cgroup 内领取任务并预占一次未知派发，随后真实 kill Worker 容器；SQL 置零租约加速恢复，最终只保留原 run/一次预算，不重放。保留这种人工注入方式，不宣称真实供应商故障。

```sh
sh scripts/run_container_probe.sh evidence/container-probe-NEW
```

探针使用全新状态、18189、独立网络/容器/卷，备份恢复临时目标预留 18190；结束仅删除自身资源。不要与其他真实解析探针同时运行。最终实现摘要与保护记录为交付快照，原始失败保留。首次版本与复测不相加为测试总数。后续兼容回归：`import-container-regression` 25/25（9.338 秒，新增三次正常终止后不再重试检查），`backup-container-regression` 13/13（29.359 秒），`library-container-host-regression` 15/15（45.681 秒）；对应临时资源均已清理。

没有重跑容器版 1/5/20 或导入混合负载，所以旧宿主性能数字不能当作本版成绩。下一步按同口径复测资源受限组合的查询、排队和导入并发。真实模型效果、人工题集、跨机器容错、部署守护及集中告警仍未完成。
