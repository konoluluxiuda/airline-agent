# 第 0 课 · 启动工作台、辨认数据和进程

[课程目录](README.md) · [下一课：从旅客原话找到航班](01-traveler-journey.md)

本课解决第一次上手最常见的两个问题：浏览器里显示的是什么数据，点“发送”以后由谁工作。只要会用终端和浏览器，就可以完成前半部分；后半部分适合打开源码跟读。

## 1. 启动前，先核对教学环境

以下命令从 Linux 或 WSL 的项目根目录执行。本工作区已有 Python 环境、本机 PostgreSQL 16 程序、固定航班快照和已登记的 PDF 语料。产品页面用普通浏览器即可打开；自动化网页回放另用本地 Chromium。读取已解析的 PDF 和重新运行 MinerU 是两种不同的练习，首次启动只需要前者。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python -V
.venv-airline-agent/bin/python - <<'PY'
from importlib.metadata import version
from pathlib import Path

for package in ("fastapi", "langchain", "langgraph"):
    print(package, version(package))
for name in (
    "tools/airline-a11-postgres16/root/usr/lib/postgresql/16/bin/initdb",
    "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json",
    "runtime/airline-zh-pdf-20261125/pdf-consultation/catalog.json",
    "data/airline-policy/us-dot/original.pdf",
):
    print("就绪" if Path(name).is_file() else "缺少", name)
PY
```

当前已验证的组合为 Python 3.13.5、FastAPI 0.133.1、LangChain 1.3.14 和 LangGraph 1.2.10；上述四个文件在教学工作区均应显示“就绪”。检查输出可以区分工作目录错误、环境缺包和缺少原件。Python 依赖和两个框架 wheel 的位置记录在[版本锁文件](../../requirements/airline-agent.lock)。如果换到空白机器，还要准备本地 PG 程序、驱动、固定数据和语料；现有一键入口针对已准备工作区。[PostgreSQL 准备说明](../AIRLINE_A12_POSTGRES_DEPLOYMENT.md#4-操作方式) · [PDF 原件和导入步骤](../AIRLINE_PDF_CONSULTATION.md#资料与重新导入)

## 2. 第一次启动，先选好模式

只想学习页面和办理过程时，在终端 A 执行：

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py --offline
```

等待终端输出一行 JSON，其中 `status` 为 `ready`、`mode` 为 `local_fixture`，再打开其中的 `url`，默认是 `http://127.0.0.1:18246`。保留这个终端。浏览器的“演示身份”默认是旅客，可以在第二个标签页选择管理人员。先发 **“资料库覆盖哪些国家？”**。一个全新默认语料实例应列出两份中国规章、一份美国法规和一份项目自制费率表。这个动作不需要先选订单，也不会产生模型费用。

如果这次只做离线课程，保持当前终端运行，直接做第 3 节。想单独体验真实 DeepSeek，可以先在终端 A 按 `Ctrl+C`，等待临时实例报告 `stopped` 和 `cleanup: confirmed`，再执行：

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_interview_demo.py
```

在终端隐藏提示中输入本项目的 DeepSeek 密钥。等到 `ready` 且 `mode` 为 `live_aftersales` 后再进入网站。默认真实模式在选航、协商或退改比较的对话中可能计费，启动和读取旧结果本身不发模型请求。查卡、票规咨询和办理事务各有自己的本地路径，单独发起改签报价仍使用本地替身。每次准备做可能计费的新一轮时，看页面的模式提示。[真实启动记录](../../evidence/airline-default-live-launcher-20261129/report.json)

体验真实模式后，如要继续第 1、2 课的离线练习，请正常停止这次进程，再用本节第一条带 `--offline` 的命令启动。

| 你遇到的情况 | 可以当场核对的处理方法 |
|---|---|
| 18246 已占用 | 另用空闲端口，例如在命令末尾加 `--port 18249`；以后以这次 `ready` 输出的地址为准 |
| 关掉服务再开，订单又恢复初始余额 | 无 `--workspace` 的启动会创建临时实例。要练习跨次交接，用同一名称、同一模式的命名工作区；例如两次都用 `--offline --workspace course-offline` |
| 已有工作区切不到另一种模式 | 复开时沿用创建时模式。希望体验另一模式时，开新的临时实例或用新名称 |
| 看到了旧的令牌输入框、五个角色或 18225 端口 | 那是另一套历史演示入口。重新打开本节命令输出的 URL；本课程使用旅客和管理人员两个演示身份 |
| 还没寄出模型消息、页面却叫“本地模拟” | 页面标注模拟班表和模拟结算；模型执行模式另看启动日志或下面的能力接口 |

## 3. 用第二个终端确认浏览器连到的实例

保持服务运行，从终端 B 执行。若改过端口，替换代码中的 18246。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python - <<'PY'
import json
from urllib.request import urlopen

with urlopen("http://127.0.0.1:18246/agent-capabilities", timeout=5) as response:
    caps = json.load(response)
for key in ("flight_discovery", "pdf_consultation", "aftersales_real_model_configured"):
    print(key, caps.get(key))
PY
```

在新建离线实例里，应依次得到 `True`、`True`、`False`；真实实例第三项为 `True`。前两项回答“能做什么”，第三项回答“售后 Worker 配置了什么”。一次实际调用是否成功，要等用户发起查询，再查本轮运行依据和调用账本。这个 GET 可以在未登录时检查。本人订单、凭据和历史咨询另由服务端校验权限。[中文能力接口](../../scripts/airline_chinese_web.py#L404) · [真实模式开关与绑定](../../scripts/airline_postgres_web.py#L204)

## 4. 分清三种数据，自己复算一次

同一句“票价是真的吗”可能指三个不同的东西。报价需要同一订单的历史票价、指定日期的候选票价和余座；延误举例要查运营记录；条款问题需要知道文件的地区和版本。

| 想知道什么 | 实际来源 | 课堂中怎样验证 |
|---|---|---|
| 这张模拟票改到 HAT019 要补还是退？ | τ²-Bench 固定快照，共 500 位模拟用户、2,000 笔订单、300 个航班号、9,000 条航班日期记录，20 个美国机场 | 在下面的代码里按日期读价钱与余座，再对照网页；快照采用自己的 EST 时钟 |
| 真航班是否曾延误到次日？ | 美国交通统计局 BTS 的独立历史样本。2024-05-16 MIA → LAX 有 11 条报送记录 | 在页面问“有没有真实历史航班的例子？”。AA2837 实际到达时间是洛杉矶当地 5 月 17 日 00:17；这张表没有当前可售座位和票价 |
| 发生航变时有哪些一般规定？ | 默认新实例登记四份 PDF；规章、模拟费率表和订单的计费规则分别维护 | 按第 4 课从回答打开原件。真实行程还需核对适用地区、承运人、出票渠道和具体票规 |

从本项目的源校验函数读快照，可以避免在练习时选错同航班的日期。下面的代码只读原始资料，不需要启动服务：

```sh
PYTHONPATH=src .venv-airline-agent/bin/python - <<'PY'
from support_workbench.airline.bootstrap import validate_sources

db, policy, license_text, provenance = validate_sources()
order = db["reservations"]["0BMOWC"]
date = "2024-05-16"
party = len(order["passengers"])
original = order["flights"][0]["price"]
print("航线", order["origin"], order["destination"], "人数", party, "原票每人", original)
for number in ("HAT019", "HAT232"):
    flight = db["flights"][number]["dates"][date]
    price = flight["prices"][order["cabin"]]
    seats = flight["available_seats"][order["cabin"]]
    print(number, "目标每人", price, "余座", seats, "整单差额", (price - original) * party)
PY
```

你应看到原票每人 159、人数 2；HAT019 每人 147，整单差额 **−24**；HAT232 每人 173，整单差额 **+28**。此处是在不可变输入上演算。网页还要查询数据库内当前订单版本和实际剩余席位；有人提交过方案以后，以实例中的更新结果为准。[原始快照校验](../../src/support_workbench/airline/bootstrap.py#L136) · [模拟核价实现](../../src/support_workbench/airline/flight_options.py) · [BTS 样本及复算方法](../../data/airline-reference/README.md)

## 5. 沿一条请求认识项目目录

假设你在浏览器选了原订单，问“条件不变能改哪班？”。先找发送请求的一行，再沿着调用栈读四层。目录里有多代原型，把这几个文件打开就能找到当前入口。

```mermaid
flowchart LR
    T[旅客或管理人员浏览器] --> A[FastAPI 中文入口]
    A -->|提交选航任务| Q[(PostgreSQL 持久队列)]
    Q --> W[售后 Worker]
    W -->|真实模式下请求决策| M[DeepSeek]
    M -->|一个受限动作| W
    W -->|带身份和版本查库存| D[(模拟订单与库存)]
    W -->|保存可交付结果| Q
    T -->|查本轮结果| A
    A -->|确认或授权提交| D
    A -->|票规咨询与引用| P[活动 PDF 版本与已保存会话]
```

| 层 | 打开什么，找什么 | 能回答哪个问题 |
|---|---|---|
| 启动器 | [airline_postgres_interview_demo.py](../../scripts/airline_postgres_interview_demo.py)，找 `main`、`start_worker`；[prepare_instance](../../scripts/airline_postgres_pdf_jobs_replay.py#L59) | 模式如何传入？何时建立隔离数据库、加载 PDF、启动 API 和 Worker？ |
| 浏览器 | [flight-offers.js](../../web/airline-chinese/flight-offers.js)，找 `handleFlightOfferMessage`；[chat.js](../../web/airline-chinese/chat.js)，找 `startAftersalesRun` | 页面沿用的是哪张订单？点击选择、发送新查询与刷新旧结果分别发了什么请求？ |
| API 和队列 | [中文路由](../../scripts/airline_chinese_web.py)，找 `start_schedule_run`、`start_aftersales_run`；[队列适配](../../scripts/airline_postgres_aftersales.py)，找 `start_raw`、`_enqueue` | 无原订单的普通查票与改签选航在哪里分开？调用者身份和本轮编号如何绑定？ |
| 决策和工具 | [选航决策](../../scripts/airline_discovery_agent.py)，找 `run_discovery`；[选航工具](../../src/support_workbench/airline/flight_options.py)，找 `search_flight_options`、`_rank_options` | 哪一步负责询问预算口径？哪一步按先筛选再排序返回前三个候选？ |
| 落账与读回 | [业务服务](../../src/support_workbench/airline/service.py)，找 `confirm`、`submit`；[取消退款](../../src/support_workbench/airline/cancellation.py)，找 `submit` | 确认了哪一版方案？成功提交后，凭什么查回同一次办理？ |

具体看网络请求时，打开浏览器开发者工具的 Network 面板，选中订单并发一条比较问题。寻找 `POST /reservations/{订单号}/aftersales-runs`，再看 `GET /aftersales-runs/{运行ID}`。第一次 POST 的含义是创建分析任务。这时看不到退款凭据是正确的。等结果卡出现，点“查看退改分析依据”，核对工具名称和次数。若想判断任务怎样结束，查看同一轮 GET 响应里的 `state` 和 `stop_reason`。等第 2 课办理成功，再对照原业务凭据。若走的是普通班表查票，提交路径变成 `POST /flight-search-runs`。[选航与退改 API](../../scripts/airline_chinese_web.py#L605)

## 课堂自查

1. **为什么查询“5 月 16 日”可以有结果，问今天的真实余票却不行？** 课程的可售库存使用 2024 年的固定快照。查询窗口与快照相配，BTS 文件只用来回顾历史运行。
2. **要试另一个例子，要不要删数据库？** 对临时实例，在自己的终端正常停止，等清理完成后重新启动即可。要保留一笔业务跨天接手，用命名工作区且保持同一模式。[命名工作区](../AIRLINE_POSTGRES_USER_MANUAL.md#跨次打开同一工作区)
3. **这时能证明真实模型完成了改签吗？** 看结果属于哪一层。能力接口说明配置，工具轨迹说明本轮查了什么，业务凭据证明哪次模拟办理成功。第 1 课先只做选航，第 2 课再核对实际办理效果。
