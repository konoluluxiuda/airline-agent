# 中文 PostgreSQL 入口的 PDF 票规咨询

旅客可以在选订单前查票规，也可以在同一页面选择本人订单并发起退改分析。票规咨询保存问题、答复、来源版本、物理页码和待补条件。退改分析则沿用 PostgreSQL 队列，由独立 Worker 执行。两个入口共用旅客身份，每次读取会话、原件或订单时重新检查当前权限。

## 启动方式

先按 [PostgreSQL 本地准备方式](AIRLINE_A12_POSTGRES_DEPLOYMENT.md#4-操作方式) 创建新数据库和两份私有配置。初始化命令加入以下选项。`--pdf-corpus` 指向已经登记的本地资料目录。

```sh
--aftersales-fixture --pdf-consultation \
  --pdf-corpus runtime/airline-zh-pdf-20261125/pdf-consultation
```

同一实例的 `api` 和 `worker` 命令都带 `--aftersales-fixture --pdf-consultation`。真实售后 Worker 使用对应的新实例模式。已运行实例可沿用原启动选项。初始化只复制目录登记的清单、PDF 和 MinerU 产物，核验各版本后将目录摘要绑定到新实例。运行时读取实例自己的资料副本，启动时校验摘要。资料快照、会话与旧演示相互独立。[初始化入口](../scripts/airline_postgres_web.py) · [资料复制与校验](../src/support_workbench/airline/postgres_pdf_corpus.py)

## 浏览器操作

1. 使用新实例 `credentials.json` 中的旅客令牌登录。未选订单时，发送「自愿改签和非自愿改签有什么区别？」。答复引用《公共航空运输旅客服务管理规定》第 6、7 页。
2. 发送「查模拟费率：自愿改签」，再发送「经济舱」。页面会追问距离计划起飞的小时数。
3. 刷新并以同一旅客身份登录，展开「票规咨询会话」，选择原会话，再发送「起飞前48小时」。答复给出 **10% 模拟费率**，引用模拟表第 1、2、3 页。点第 2 页可打开原文，亦可下载 PDF。
4. 选择本人订单，发起退改比较。页面会显示排队状态，Worker 完成后可按运行 ID 查回；原票规会话仍可从历史打开。

原件接口只接受当前旅客已经在该会话获得的引用。另一位旅客无法查询原会话，也无法凭文档编号读取原件。咨询模块本地检索和摘录资料，引用中的模拟费率用于咨询示例。模拟订单金额由退改工具按订单快照单独试算。[咨询历史实现](../src/support_workbench/airline/postgres_consultation_history.py) · [咨询资料说明](AIRLINE_PDF_CONSULTATION.md)

明确指定不可用版本时会提示当前活动版本。模拟费率补问支持「正好 48 小时」「离起飞还有 72 小时」等明确时间表述。对已起飞、非自愿退改或其他舱位等表内说明的不适用情况，答复可回读第 3 页的范围脚注。[独立题集与咨询回归](AIRLINE_PDF_RAG_EVALUATION.md)

## 本地回放

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_pdf_replay.py \
  --output evidence/airline-postgres-pdf-local
```

回放使用新 PostgreSQL 私有集群、Chromium 和既有本地资料快照，监听 `127.0.0.1:18240`。独立解析 Worker 的入队、并发隔离和故障验收见 [PDF 解析队列](AIRLINE_POSTGRES_PDF_JOBS.md)。办理人员可按 [候选审核与发布手册](AIRLINE_POSTGRES_PDF_PUBLICATION.md) 切换活动修订并复验旧引用。同一页面的模拟退改提交、办理结果核验及混合流量见 [完整办理与混合流量](AIRLINE_POSTGRES_MIXED_ACCEPTANCE.md)。

2026 年 11 月 26 日的正式回放 **17 项检查通过**。浏览器丢失一次咨询响应后使用同一个消息键重试，数据库保留一条消息。API 重启后，原会话的引用和待补时间条件可读回，继续答复后浏览器打开并下载的模拟表与登记原件一致。切换旅客后原会话与引用均无法访问。[正式回放报告](../evidence/airline-postgres-pdf-20261126-run4/report.json)

同一浏览器随后选择本人订单，提交了一次退改分析。独立 Worker 通过 3 次模拟模型请求和 2 次只读工具调用完成，读回 **643.00 模拟元改签退差**与 **900.00 模拟元原路退款试算**，咨询历史与受保护订单数据保持原状。本轮真实模型请求和浏览器外网请求均为 0。航空回归共 660 项通过，原 SQLite 咨询浏览器回放的 11 项检查也通过。临时服务、数据库与端口已清理。

前三轮发现回放脚本的等待条件和 PDF 读回判定需要调整。正式回放等待新增消息提交，分别核对带认证的 HTTP 响应与浏览器下载原件。[首轮报告](../evidence/airline-postgres-pdf-20261126-run1/report.json) · [第二轮报告](../evidence/airline-postgres-pdf-20261126-run2/report.json) · [第三轮报告](../evidence/airline-postgres-pdf-20261126-run3/report.json)
