# 独立组合与队列界面

最新量测：[容器混合负载](CONTAINER_PERFORMANCE_RESULTS.md) 已完成；新容器模式与下文宿主模式按各自范围报告，不自动迁移现有演示。

后续部署更新：[容器组合](CONTAINER_STACK.md) 提供独立新状态入口及进程树资源限制，21/21 检查通过。该文档的旧宿主启动方式继续保留，现有演示未迁移；不要将新容器限额用于描述它们。

最新可靠性：[离线备份与恢复](BACKUP_RESTORE.md) 支持停止后的导入组合备份、全新状态恢复及新凭据。恢复初始化始终不可启动，直到数据库与原件共同检查通过。现有 18182/18186 未停机；宿主资源缺口见 [工程范围](ENGINEERING_STATUS.md)。

当前更新：[资料管理与组合导入](LIBRARY_UI.md) 已接通。**全新状态**默认增加导入 Worker、独立原件目录及 demo-editor 凭据，共四个宿主进程；旧 manifest 保持原进程集合。当前 18186 演示保留运行，使用 `--state runtime/library-demo-20261107 --port 18186` 管理；原 18182 未重启/迁移。新流程使用说明以链接报告为准，下文保留原组合交付记录。

后续导入更新：[持久导入后端](DURABLE_IMPORTS.md) 已完成独立 API/Worker/本地原件适配及 23 项专项检查。当前组合启动器和页面尚未接入导入模块；运行中的 18182 没有自动增加上传功能，未原地迁移其数据库。下一切片在全新状态接组合与资料管理页面。

后续观测更新：[本地诊断与出口故障隔离](OBSERVABILITY.md) 已接入授权 trace/工作区指标及脱敏日志，新专项 12 项通过；原 18182 进程保持运行，新增接口下次重启生效。以下保留各阶段的预算与实施边界。

后续实测更新：[本地并发与内存报告](PERFORMANCE_RESULTS.md) 已完成 1/5/20 并发替身量测，78/78 草稿与权限/幂等检查通过。以下预算及交付时的待办描述保留为阶段记录；当前仍未实施 API/Worker RSS/cgroup 强制限额，真实模型效果未验证。

2026-11-07。已把 PostgreSQL、业务 API、两个 Worker 和原有页面接成可单独启停的本地组合。模型仍为明确启用的替身，固定 Onyx 原循环与固定 RAG 对照保留；两个 Worker 是任务消费者，不代表两个 Agent 或真实模型质量验收。

## 使用

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_local_stack.sh start --fixture
sh scripts/run_local_stack.sh status
sh scripts/run_local_stack.sh stop
```

打开 `http://127.0.0.1:18182`。支持人员及审核人员的随机令牌保存在 `runtime/stack-demo/access.json`，目录权限 700、凭据与配置权限 600。命令仅打印文件路径，不打印令牌。首次启动自动建立独立卷、数据库角色、迁移和四个固定资料章节；请求由页面创建。省略 `--fixture` 拒绝启动。当前验证完成后已停止新组合，保留空业务库、资料和独立凭据；原 18180 SQLite 演示服务没有重启或写入。

`stop` 保留本组合的 PostgreSQL 容器、专属命名卷和凭据。再次 `start --fixture` 使用原数据，启动 API 和两个新的 Worker；已完整运行时重复 start 不重复创建进程。没有自动删除/重建数据命令。初始化中断会保留现场并拒绝自动覆盖；部分进程存活时先 stop 再 start。可用 `--state runtime/另一个专用目录 --port 18184` 建立其他独立组合，后续所有命令需传相同参数；状态目录必须是本项目 runtime 的直接子目录。拒绝第一项目端口及现有 18180。

## 页面及持久事实

- 新请求先保存，用户点击“开始分析”后进入持久队列，HTTP 202 后页面查询状态。显示排队、处理中、澄清、草稿、失败和确认工单。
- 排队或运行中可以停止；补充信息提高请求修订号，同时取消旧活动任务。页面展示历史任务、领取次数、恢复事件及执行尝试。
- 请求查询在同一次授权数据库事务内读取业务与任务，避免把两次查询拼成互相矛盾的状态。刷新不入队、不派发模型；入队响应丢失时查询持久状态，不自动重复提交。
- 页面展示租约过期后“已有派发记录，未自动重放”。已有任何派发的失败由用户核对后显式重试，累计预算保留；派发前的有界接管规则沿用[任务报告](DURABLE_TASKS.md)。刷新恢复的是业务事实，不宣称恢复任意模型执行栈。
- 同一页面仍兼容 SQLite 同步切片。`/session` 区分 `execution_mode=queued/inline` 与 `runtime_mode=fixture/disabled`，不会把队列模式描述成真实模型适配器。人工确认仍绑定草稿版本/摘要及审核角色。

## 启停和资源边界

`local_stack.py` 通过私有 manifest、Docker 专有 label、进程 boot ID/start ticks 和 Linux pidfd 核对管理对象；关闭时仅信号通知本组合已登记的进程。Python 环境没有 os/signal 的 pidfd 封装，当前通过本机 glibc 的 pidfd 函数调用，限 Linux。本地文件锁防止同一状态目录并发启停；启动失败停止已启动的本组合组件，保留数据以便排查。API 启动有认证就绪检查，数据库迁移校验历史摘要。

使用已存在的 PostgreSQL 17.11 固定镜像，不拉新镜像。数据库 network=none、没有 TCP 端口映射，只挂本项目私有 Unix socket；512 MiB 内存/同额 memory-swap、1 CPU、128 PID。宿主至少需 4 GiB 可用内存，启动前检查端口。API/Worker 使用清空后重建的环境，不继承供应商密钥；API 仅监听回环地址。

API 和两个协调进程运行于宿主，尚无各自的 RSS/cgroup 限额、容器文件沙箱或强制禁网。执行子进程沿用 4 GiB 虚拟地址空间、60 秒 CPU 和 58 秒协调上限，不将其写成 768 MiB RSS 限额。组合浏览器检查限制页面请求到测试回环地址，但整个组合并非网络 namespace 沙箱；原队列/SQLite 探针另在禁网 namespace 内执行。

当前是显式启停的开发组合，没有开机自启、自动重启守护、生产高可用、备份恢复或性能 SLA。`status` 报告进程及容器存活，不证明所有组件业务健康。Worker 被停止时，数据库保留任务和租约，重启后按保守恢复规则处理；远端已发生的费用不能靠杀本地进程撤销，本项目尚未启用远端模型。

## 检查与失败记录

| 证据目录 | 结果 |
|---|---|
| `web-probe-stack-regression` | 原 SQLite 页面 9/9，12.982 秒。 |
| `queue-probe-stack-regression` | 18/19；新增对象身份一致性检查过严，两个对象指向同库也被拒。已移除此限制，未放松用户权限/租约校验。 |
| `queue-probe-stack-final` | 队列回归 19/19，13.250 秒；数据库重启及临时资源清理通过。 |
| `stack-probe-first` | 3/5；立即重启时端口预检查重绑失败，改为 SO_REUSEADDR 以兼容旧连接的 TIME_WAIT。实际端口被其他监听者占用仍拒绝。临时资源清理通过。 |
| `stack-probe-second` | 4/5，另有清理错误；当前 Python 缺少 os.pidfd_open / signal.pidfd_send_signal。改用已核验存在的 glibc 包装；遗留测试容器、卷和凭据随后清理，另存 cleanup-followup.json。 |
| `stack-probe-final` | 6/6，23.094 秒；增加运行取消/新修订排队与刷新。独立示例组合另做实际 stop/start/stop，状态与凭据保留。 |
| `stack-probe-release` | 最终界面追加未知派发恢复原因后 6/6，19.233 秒；截图 queued.png、confirmed.png、recovered-failure.png。最终启动器另做 start/stop 和过期进程身份拒绝信号检查。 |
| `workflow-probe-stack-regression` | SQLite 共享业务回归 22/22，12.555 秒。 |

六项组合检查使用真实 Chromium、HTTP、独立 PostgreSQL 和两个 Worker 进程，覆盖排队刷新/取消、入队响应丢失不重复提交、两个消费者分别执行原循环并生成草稿、人工审核确认与刷新、完整停止重启后待办保留/未知回执不重放、重复 start 幂等/无 fixture 拒绝、运行取消和新修订取消旧队列。执行前暂停 Worker 以及 SQL 置零租约属于明确的故障注入，不伪称真实等待了完整租约。双 Worker 产物每请求替身模型/工具 3/2，不是模型效果或吞吐指标。

```sh
sh scripts/run_stack_probe.sh evidence/stack-probe-NEW
```

探针使用临时独立目录、18183 端口和专属卷，结束删除测试资源；普通 stop 则保留数据。没有新依赖安装、镜像下载、付费调用或远程推送/发布。下一步按 1/5/20 并发场景实际量测排队耗时、吞吐、P50/P95 和内存峰值；对象存储、资料解析沙箱、完整观测及人工题集审核仍未完成。
