# PostgreSQL PDF 解析任务与售后 Worker

PDF 解析使用独立 Worker 和任务空间。操作员在本地命令行提交已经登记的民航局 PDF，任务记录绑定资料版本、原件摘要和目录摘要。运行期间，中文 API 继续从已发布的目录回答票规问题，售后 Worker 继续处理退改分析。

解析完成后，产物保存在该任务的私有候选目录。队列状态和摘要可用任务键读回。办理人员可以预览候选、核对原件并单独执行发布，活动版本在发布事务提交后切换。当前入口支持 `caac-passenger-service / 2021-03`，来源为本项目已核验的《公共航空运输旅客服务管理规定》。[审核与发布操作](AIRLINE_POSTGRES_PDF_PUBLICATION.md)

## 本地命令

先按 [PDF 咨询启动说明](AIRLINE_POSTGRES_PDF.md#启动方式) 准备独立 PostgreSQL 实例。以下命令从项目根目录执行，使用该实例目录。配置驱动的方式见 [PostgreSQL 启动说明](AIRLINE_A12_POSTGRES_DEPLOYMENT.md#4-操作方式)。

```sh
export PYTHONPATH=src:tools/airline-a11-postgres16/python

.venv-airline-agent/bin/python scripts/airline_postgres_pdf_jobs.py \
  enqueue --state runtime/airline-a12-pdf-local --job-key caac-candidate-01

.venv-airline-agent/bin/python scripts/airline_postgres_pdf_jobs.py \
  worker --state runtime/airline-a12-pdf-local --once --mineru /absolute/path/to/mineru-kit

.venv-airline-agent/bin/python scripts/airline_postgres_pdf_jobs.py \
  status --state runtime/airline-a12-pdf-local --job-key caac-candidate-01
```

如果同一实例的售后模式是 `--aftersales-live`，解析任务命令也需带这个选项来匹配实例标记。解析命令无需模型凭据。`enqueue --middle-json` 可另建任务以复验已登记的 MinerU 产物。任务结果会分别标记 `local_parse` 和 `registered_middle_json`。相同任务键和输入返回原任务。

## 恢复行为

数据库租约允许派发前过期任务由另一 Worker 领取。解析派发已预占而结果待定时，回收后保留未知状态。用 `reap --state …` 对账，用 `status` 读取原任务。过期 Worker 无法把迟到结果登记成该任务的成功结果。历史咨询和当前目录保留，可以按资料摘要核对原件。

解析和售后共用 PostgreSQL，使用独立任务空间和进程。解析耗时发生在数据库事务外，队列仍复用短事务锁。

## 解析进程边界

每个实例通过文件锁只允许一个解析 Worker 占用解析槽。实际解析使用独立挂载、网络和 PID 命名空间。解析器在私有根目录运行，挂载只读原件、所需的本地解释器和运行库。任务目录接收解析结果，临时区使用 32 MiB 的私有 tmpfs。宿主在启动解析器前清除 Linux capabilities 和额外文件描述符。监督进程继承解析槽，Worker 被终止后仍保留该槽直到解析进程退出。

当前限制为 35 秒墙钟时间、30 秒 CPU、4 GiB 进程地址空间、单文件 16 MiB、96 个文件描述符。输入 PDF 上限为 10,000,000 字节，解析输出读取上限为 8,000,000 字节。依赖目录布局或命名空间挂载失败时任务停止。

离线探针实测了宿主回环断网、宿主文件与测试凭证不可读、工作区外链接不可达、原件和系统库无法写入、超时清理后代和 Worker 失联后的解析槽保护。实测环境是本机 WSL2 x86-64、操作员指定的 MinerU 4.2.3 及已经登记的固定 PDF。[解析限制实现](../src/support_workbench/airline/postgres_pdf_parser.py) · [Linux 探针](../tests/test_airline_postgres_pdf_parser.py)

## 实际回放

2026 年 11 月 26 日，固定源码后的真实 PostgreSQL 联合回放 **18 项检查通过**。保持一个已预占的解析任务暂停时，另一个解析 Worker 无法占用解析槽。票规咨询与原件读取约 **54 毫秒**，独立售后 Worker 完成了一条退改比较并成功读回，从入队到读回约 **1.62 秒**。上述时长来自一次阻塞场景观测。[正式回放报告](../evidence/airline-postgres-pdf-jobs-20261126-run2/report.json)

故障回放终止了已预占派发的解析 Worker。租约到期后任务保持 `unknown`，新 Worker 不重跑，旧租约的迟到结果也被拒绝。另一个任务使用实际 MinerU 4.2.3 解析 **22 页**，核对 **6 条条款**及第 **6、7 页**引用，生成私有候选。解析处理约 **1.86 秒**。独立的进程失败用例同样保留原目录和历史引用。回放中订单、库存、付款和办理审计的摘要保持一致，真实模型请求为 **0**，临时进程、数据库和端口已清理。

首轮运行时源码仍有变动，保留作诊断。第二轮在源码固定后完成正式验收。[首轮报告](../evidence/airline-postgres-pdf-jobs-20261126-run1/report.json)

该批次航空全量自动回归 **663 项通过**，PDF 解析专项回归 **6 项通过**。新增文件系统隔离后，真实 PostgreSQL 解析队列再次通过 **18 项**，实际解析 22 页原件并生成私有候选。[隔离后的正式报告](../evidence/airline-postgres-pdf-jobs-20261126-filesystem/report.json)

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_pdf_jobs_replay.py \
  --output evidence/airline-postgres-pdf-jobs-local \
  --mineru /absolute/path/to/mineru-kit
```
