# 航空售后 G01 真实模型试跑

2026 年 11 月 26 日完成 G01 真实试跑。批次只含 `AFTERSALES-HOLDOUT-01` 和 `02`。两条请求完全相同，目标商务舱余座分别为 0 和 2。模型每次收到一项工具反馈后给出下一步动作。同工具固定流程在本地执行，结果逐案比较。[G01 批次计划](../runtime/airline-aftersales-live-g01/plan.json) · [冻结样本与评分](AIRLINE_AFTERSALES_HOLDOUT.md)

批次硬上限是 **10 次尝试、1,000,000 microUSD 的本地费用估算**。每次可能发送前预占 315,802 microUSD，可信用量结算后才释放余量。任一上限先到即停止。真实模式单次最多 12 秒、每案最多 60 秒。只有本人订单的四项查询工具进入模型菜单，模型报文不包含订单号、原支付标识、金额和政策原文。公开文档的模型别名、版本及费率已核对，费用账本按核对时的峰值费率估算。[DeepSeek 官方计价](https://api-docs.deepseek.com/quick_start/pricing/)

## 真实试跑结果

两条用例均匹配同工具固定流程的结构化结果，全部评分和只读检查通过。两条均确认取消可以原路退回 2,928.00 模拟元。

| 目标商务舱余座 | 真实请求 | 模型在试算后采取的动作 | 宿主交付 | 整案耗时 |
|---|---:|---|---|---:|
| 0 | 4 | 收到余座不足后查同日备选 | 目标不可改，返回 HAT283、HAT009、HAT159 | 3.92 秒 |
| 2 | 3 | 收到可用结果后结束 | 目标可改，整单预计退差 2,220.00 模拟元 | 2.79 秒 |

7 次物理请求全部确认结算，无未知费用预占。按本地峰值费率估算为 853 microUSD（0.000853 美元），实际账单由供应商记录。调用次数与费用均在本批授权内。试跑从同一航空项目的私有被授权凭据文件读取密钥到内存，G01 使用独立的批次状态与预算账本。[正式执行报告](../runtime/airline-aftersales-live-g01/report.json)

本批验证一组库存变化下的真实模型选路，工具、业务结果和费用另有逐案复核。其余三个独立订单组已通过离线验证。[G01 证据复核](AIRLINE_AFTERSALES_G01_REVIEW.md) · [剩余批次准备](AIRLINE_AFTERSALES_LIVE_REMAINING.md)

读取结果使用以下只读命令，批次认领后 `run` 拒绝再次执行。

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_aftersales_live_batch.py status
```

## 验收记录

普通模拟批次完成两条对照，共 7 次模拟请求，逐案结果与固定流程一致。真实传输入口在测试中使用临时占位值和替换后的 HTTP 传输。验证固定端点、授权头、安全投影和不落盘，测试未访问真实提供商。另覆盖并发认领、文件或快照改变、费用边界、未知结果、保留已完成首案和中断后只读恢复。[预检摘要](../evidence/airline-aftersales-live-g01-preflight-20261126/prepared-plan.json) · [离线模拟报告](../evidence/airline-aftersales-live-g01-preflight-20261126/mock-report.json) · [批次测试](../tests/test_airline_aftersales_live_batch.py)

领取前的 `preflight` 核对冻结清单、当前代码、两份原始快照及空预算账本。真实传输只允许固定的 DeepSeek Chat Completions 地址，启用 TLS 校验，关闭代理继承、重定向与重试。每个派发先记账，批次先持久认领。
