# 选航与退改：离线多轮评测

这是开发回归，不是独立留出集，也不评估真实大模型的准确率。四个场景复用同一份公开模拟订单 `0BMOWC`，每个场景从空对话开始。选航走中文输入；退改使用结构化字段，不覆盖退改原话解析或浏览器显示。

## 运行

在 WSL 项目根目录执行。沿用现成的 `.venv-airline-agent`、项目内 PostgreSQL 16、固定业务快照和 [离线工作台](AIRLINE_POSTGRES_USER_MANUAL.md) 的本地 PDF 目录。无需密钥或已有数据库，不会付费请求模型。

```sh
.venv-airline-agent/bin/python -B -m unittest discover -s tests -p "test_airline_scenario_eval.py" -v
out=evidence/airline-scenarios-$(cat /proc/sys/kernel/random/uuid)
.venv-airline-agent/bin/python -B experiments/airline_business/run_offline_scenario_eval.py --output "$out"
cat "$out/report.json"
```

[入口](../experiments/airline_business/run_offline_scenario_eval.py) 启动独立 PostgreSQL、回环 HTTP API 和本机 Worker，决策由固定替身产生。通过订单的 `aftersales-runs` 接口入队，沿用上一轮标识追问，再读取最终结果。只试算，不确认或提交。结束时自动停止自建服务并删除临时状态；报告的 `cleanup` 应全部为真。已有输出目录不会被覆盖。

## 预期如何确定

[合成用例](../experiments/airline_business/offline_scenarios.json) 的 input 进入应用，expected 只用于评分。金额单位为模拟分；候选三元组是航班号、整单总票价、相对旧票的整单差额，负数为退差。手工对照固定时刻表、余座和每人票价，并沿用[退改评分器](../experiments/airline_business/run_aftersales_pair.py) 核对政策出处。

| 用例 | 分组 | 核对点 |
|---|---|---|
| date-budget | 已知回归 | 16 日改问 17 或 18 日，只补预算仍需问日期，两轮均不查航班；确定 18 日后保留 30 元补差和 15:00 上限。 |
| price-clock-boundary | 新开发例 | 16 日 13:00 前后，HAT232 每人 173 元。整单从 345 调至 346 后正好可选，严格早于 13:00 又无结果，放宽到 15:00 得两班。空结果也要有搜索记录。 |
| two-passenger-refund | 新开发例 | 18 日 HAT189 改签差额为 (108−159)×2 = −102 元，不是 −51 元。原单含保险且已超过 24 小时，取消资格需人工核实，不能直接承诺退款。 |
| change-without-cancel-reason | 新开发例 | 16 日 HAT232 两人补差 (173−159)×2 = 28 元；缺取消原因时继续补问。 |

## 读报告

输出目录保留本次用例快照 frozen-cases.json 和 report.json。先看 status 和各场景 passed，再看 turns 中的 checks 与 actual。除逐轮终态、条件、候选、金额和工具轨迹外，整批还核对受保护业务数据、审计及人工任务数量，绑定源码和数据摘要。fixture_decisions 只计本地替身决策，不是模型请求数。失败返回非零。[评分器反例](../tests/test_airline_scenario_eval.py) 单独统计，不计入业务场景数。
