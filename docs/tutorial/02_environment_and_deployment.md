# 02｜检查环境并启动一个独立实例

状态：说明当前本机入口；命令提供给读者按需执行，本轮写文档没有启动这些服务。日期：2026-11-13。

## 1. 本章目标与准备条件

本章完成三件事：理解当前可复现环境，学会在全新状态中启停一个 fixture 实例，知道如何保留数据和定位启动失败。已有演示地址不能代替环境准备；复制仓库也不等于复制了全部本机缓存。

| 条件 | 当前入口依赖 |
|---|---|
| 系统 | Linux/WSL、可使用 Docker、Python 隔离环境。 |
| Python | 本项目 `.venv-onyx`，历史环境为 Python 3.13.5。 |
| 参考源码 | 固定 Onyx 必要文件，以及数据使用的固定 FastAPI 参考。 |
| 镜像 | 记录在 runtime/evidence 的固定应用、PG 和解析镜像，启动时不拉取。 |
| 可用资源 | 启动前至少 4 GiB MemAvailable，独立空闲端口及状态目录。 |
| 浏览器回放 | 需要已有 Playwright、headless shell 与中文字体缓存。仅看 HTTP 页面不要求安装本地 Node。 |

当前还没有从空白新机器自动安装全部依赖的发行包。遇到缺少参考文件、镜像或 Python 包，先定位准备缺项，不用浮动 latest 或覆盖已有环境来绕过校验。

## 2. 目录分别放什么

```text
Support-Workbench/
├── src/support_workbench/  业务、检索、任务、工具和资源控制
├── scripts/               检查、启动、备份、复现入口
├── integration/           契约与故障验证
├── web/dist/              当前原生页面
├── data/                  默认资料、开发题及评测草案
├── reference/             固定上游与课程复用材料
├── evidence/              有版本边界的历史结果、新复现输出
├── runtime/               本机镜像记录、私有实例状态、缓存
└── docs/                  当前说明、专题报告与本教程
```

runtime 下的 postgres.json/access.json 等不是普通教材附件，里面是该实例的秘密。reference 里的课程 `.env` 也不是当前配置来源。示例和验证结果不应复制这些内容。

## 3. 先做只读核对

以下命令不启动服务、模型或下载依赖。输出需要保存时使用未存在的 evidence 文件名。

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_delivery_check.sh --artifacts-only
```

它核对来源摘要、上游 Git blob、历史证据、题集待审状态和候选资料等。通过意味着这些材料相互匹配，不意味着真实模型效果已验收。

准备实际操作时再执行就绪检查：

```sh
sh scripts/run_delivery_check.sh
```

完整检查还会核对本机镜像、Docker、浏览器缓存、可用内存、18189 与解析槽。检查会临时绑定测试端口，结束后不保留占用；到真正启动之间，端口或资源仍可能变化，启动器会再次检查。

入口是 [run_delivery_check.sh](../../scripts/run_delivery_check.sh) 与 [check_delivery.py](../../scripts/check_delivery.py)。壳脚本使用干净环境，不把终端里的供应商 Key 隐式继承给服务。

## 4. 选择容器或宿主组合

| 入口 | 进程位置 | 适用范围 |
|---|---|---|
| `run_container_stack.sh` | API、双 Worker、导入 Worker、broker 在各自受限容器中。 | 新的独立操作实例，验证资源与进程树边界。 |
| `run_local_stack.sh` | API/Worker 在宿主运行，PG 和解析使用容器。 | 已有宿主实例、同版本备份恢复输出的操作。 |

两个入口不能拿同一个状态目录互换。旧 18182/18186 在历史交付中属于宿主组合，本章不迁移它们，也不把容器限额自动记到它们身上。

源码中容器角色为 api、worker1、worker2、import_worker、broker，另有独立 PG，解析时临时创建子容器。Worker 是任务消费者；没有因为启动两个 Worker 就变成双 Agent 对话系统。

## 5. 创建自己的容器实例

以下是**会创建并启动专属容器、网络、PG 卷和私有配置**的操作步骤。把 `tutorial-NEW` 换成自己的新名称；先确认 18189 空闲，不使用第一项目的端口。启动只接受显式 fixture。

```sh
sh scripts/run_container_stack.sh start \
  --state runtime/tutorial-NEW --port 18189 --fixture
```

再查询该状态目录：

```sh
sh scripts/run_container_stack.sh status \
  --state runtime/tutorial-NEW --port 18189
```

预期启动器完成身份与镜像检查，各服务运行，浏览器可打开 `http://127.0.0.1:18189`。它不是本教程本轮已得到的运行结果。

该实例的 access.json 在 `runtime/tutorial-NEW/`，包含 demo-support、demo-reviewer、demo-editor。由操作者本地取用相应令牌登录，不用把文件内容输出到公共终端记录。角色和操作流程见第 09 章。

## 6. 启动器实际上做了什么

参考 [container_stack.py](../../scripts/container_stack.py) 与 [local_stack.py](../../scripts/local_stack.py)：

1. 将用户提供的位置限制在本项目 runtime 范围，取得状态锁并检查端口。
2. 新建独立标识、PG 卷、数据库角色和随机凭据，设置私有文件权限。
3. 按不可变迁移创建业务表，初始化演示成员和默认 corpus-v1。
4. 为容器固定应用镜像及源文件摘要，拒绝来源变更后的陈旧快照。
5. 设置网络、只读根目录、资源配额、最小挂载，再启动服务。
6. 用受保护的 session 检查 API 就绪，并确认解析 RPC socket 存在。

启动中途失败可能保留部分状态，便于定位。不能根据“目录已经出现”判断完整启动；也不能删除该目录后留下未登记的容器和卷。

## 7. 资源配置与测量要分开

| 组件 | 内存上限 | CPU 上限 | PID 上限 |
|---|---:|---:|---:|
| API | 384 MiB | 0.5 | 64 |
| 每个 Agent Worker | 768 MiB | 1 | 96 |
| 导入 Worker | 192 MiB | 0.25 | 32 |
| 解析 broker | 192 MiB | 0.25 | 32 |
| PostgreSQL | 512 MiB | 1 | 128 |
| 单次解析容器 | 128 MiB | 0.5 | 16 |

这些是当前单实例配置上限，包含各自 cgroup 子进程，不是各组件实际常驻占用。合计 2,944 MiB / 4.5 CPU，不能据此说所有进程会同时达到上限，也不能据某次低采样保证高并发容量。更不能用它限制所有历史宿主实例的总资源。

## 8. 正常停止与再次开始

普通 stop 保留专属业务卷、原件、状态和凭据：

```sh
sh scripts/run_container_stack.sh stop \
  --state runtime/tutorial-NEW --port 18189
```

需要继续同一实例时，用原 state/port 再 start。启动器会核对 resource label、镜像和状态身份，而不是按进程名杀掉所有 Python。不要用 `docker system prune`、删除整个 runtime 或停止第一项目来代替专属停止。

停止不会清空未知派发；再次开始也不会自动续发已经存在 dispatch 的任务。业务恢复规则在第 06 章。

## 9. 备份与恢复是另外一个操作

完整步骤见[备份恢复](../BACKUP_RESTORE.md)。只对自己创建且已停止的实例操作，备份时也停止独立写库脚本。容器源实例先用容器入口 stop：

```sh
sh scripts/run_local_backup.sh backup \
  --state runtime/tutorial-NEW --output runtime/tutorial-backup-NEW
sh scripts/run_local_backup.sh verify --backup runtime/tutorial-backup-NEW
sh scripts/run_local_backup.sh restore \
  --backup runtime/tutorial-backup-NEW \
  --state runtime/tutorial-restored-NEW --port 18190
```

其中 backup/restore 会临时启动 PG 完成导出/恢复，并创建备份或新目标；verify 只校验备份文件。恢复输出当前是 **backend=host、服务停止、新凭据**，不是自动重建容器组合，也不会自动监听端口。检查后使用 `run_local_stack.sh` 的 status/start，而不是拿容器入口直接接管恢复目录。

不覆盖历史 SQL、不绕过镜像校验、不把应用降级当作数据库回滚。当前备份仅承诺已验证的同版本、本机、停机恢复范围。

## 10. 常见启动失败如何定位

| 现象 | 检查方向 | 处理原则 |
|---|---|---|
| 固定镜像不存在 | runtime 镜像记录及历史构建证据。 | 先准备匹配版本；启动器不自动拉 latest。 |
| `runtime_image_source_changed_rebuild_required` | 执行文件与镜像中的摘要不同。 | 在新 evidence 目录构建并用新状态回归，不热换旧实例。 |
| `partial_stack_stop_before_restart` | 部分服务还活着，组合处于中间态。 | 用原启动器核对并停止专属组合后再开始。 |
| 端口占用或资源不足 | 原 state 的端口、MemAvailable、解析槽。 | 选择自己的空闲资源；不挤占第一项目。 |
| backend/状态类型不匹配 | 是否混用了 host 与 container 入口。 | 依据 manifest 的 backend 使用对应入口。 |
| 模型入口被禁用 | 是否调用旧同步 /runs，或缺 fixture。 | 持久队列走 /tasks；不随意加入供应商 Key 绕过。 |

## 11. 本章验收与练习

只读学习的验收：能解释检查器不等于启动器、状态目录不等于数据库卷、stop 不等于销毁，以及恢复为何不会自动回到容器模式。

可选动手验收：在资源允许时创建自己的独立实例，完成 status→页面读取→stop→同状态 start，确认用户数据保留。保存新证据文件，不把预期当作已通过，也不为运行教程重测历史性能。

练习：查看 `create_arguments()` 对五种应用角色挂载了什么，说明为什么 Worker 没有 access.json 和 Docker socket，而 broker 是可信权限组件。

下一章：[业务状态与 API](03_business_and_api.md)。
