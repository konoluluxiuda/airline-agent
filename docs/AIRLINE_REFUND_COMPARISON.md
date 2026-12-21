# 航空改签与取消退款手动验收

## 打开本地实例

打开浏览器访问 `http://127.0.0.1:18230/`，从 [本机验收令牌](../runtime/airline-zh-aftersales-20261125/credentials.json) 的 `accounts` 中复制 `traveler-refund` 的 `token`，填入「本实例访问令牌」后点「连接」。从「本人订单」选 `00GMVN`。办理时再使用同一文件里的 `operator` 令牌。

当前是本地模拟。样本订单原定 2024 年 5 月 21 日乘坐 HAT204 商务舱，单人原票价 900.00 模拟元。以下目标日期沿用样本时钟。正式报价按实际时间计，默认五分钟有效。

服务未运行时，在项目根目录执行以下命令。

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-aftersales-20261125 --port 18230 \
  --cancellation-comparison --pdf-consultation
```

## 先比较，再选方案

在对话中粘贴下面的消息。

```text
行程有变，帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？
```

应出现两张卡。「改签」显示目标 HAT204 商务舱、预计退差 **643.00**，计算为 900.00 减去目标票价 257.00。「取消退款」显示预计原路退回 **900.00** 至 `gift_card_7654035`，可展开查看模拟政策依据。试算阶段可直接退出。订单、原礼品卡余额、库存和已有报价保持原值。

| 想验收的路径 | 做法与预期 |
|---|---|
| 取消原因补问 | 发送 `帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？`。取消卡应询问原因。回复 `行程有变` 后可选择取消。 |
| 需要人工核实 | 发送 `航司取消航班，帮我比较改到2024年5月16日的HAT204商务舱和直接取消，各退多少？`。取消卡提示需要人工核实，改签试算仍可查看。 |
| 选择改签 | 点「选择改签方案」。输入框会带出日期、航班和舱位。接着粘贴 `本人已登记的信用卡credit_card_3029145支付。` 并发送。原有改签 Agent 本地替身准备 **643.00** 的改签退差方案。只验收到这一步可以直接回到对话重新比较。 |
| 选择取消 | 使用上面的「行程有变」文本发起比较，点「选择取消退款方案」。右侧生成一份待确认方案，显示要取消的原行程、退款金额和原礼品卡。 |

## 确认取消、提交和读回

1. 旅客核对取消方案、900.00 模拟元退款及 `gift_card_7654035`，勾选同意并点「旅客明确确认方案」。看到「旅客已确认」后复制方案 ID。
2. 用 `operator` 登录，展开「恢复申请或读取方案」，填入方案 ID 并点「读取方案」。勾选办理人确认后点「办理人员提交」。
3. 核对办理凭据显示取消退款 **900.00**。返回同一旅客身份，重新选择订单。预期原礼品卡余额由 **299.00** 变为 **1199.00**。原航班释放一席，目标航班库存保持原值。
4. 刷新并重新登录，用方案 ID 再读一次。在旅客对话中可发送 `查看办理结果 <方案ID>`，将占位符替换为刚复制的值。办理人员可以在方案区点「核对办理结果」。两次读回的凭据 ID 应一致。

改签和取消共用订单版本。先办成的结果会使同版本另一份方案失效。准备取消方案的响应丢失时，在原页面再点同一选项可找回方案。已选择取消、又想准备改签方案时，可先点「新建对话」再比较。提交响应丢失时，按原方案 ID 核对结果。要从初始余额重测，可用以下命令初始化一个独立实例。

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-aftersales-repeat1 --init --cancellation-comparison
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-aftersales-repeat1 --port 18231 --cancellation-comparison
```

## 本次验收范围

改退试算使用同一个 SQLite 读取快照。取消资格、金额、原付款、版本、旅客确认和提交幂等由宿主控制。已乘机、航司取消事实、保险理赔、多条支付历史等超出自动处理范围的订单提示人工核实。持久人工待办在独立的 18232 实例验收。真实模型根据工具反馈比较两个选项和 PostgreSQL 入口在后续阶段验收。[人工核验步骤](AIRLINE_MANUAL_REVIEW.md) · [PDF 票规咨询验收](AIRLINE_PDF_CONSULTATION.md)

本地回放使用独立临时状态，浏览器测试包含准备方案响应丢失、办理响应丢失、同键重试及重启读回。运行命令时请指定一个尚未存在的输出目录。

```sh
.venv-airline-agent/bin/python scripts/airline_refund_comparison_replay.py \
  --output evidence/airline-refund-comparison-local
```

2026 年 11 月 25 日验收通过 616 项航空测试、11 项退改浏览器检查、9 项原中文改签浏览器检查和 11 项 PDF 浏览器检查。退改专项还覆盖并发互斥、越权、旧方案回放和事务回滚。浏览器回放产生零外部浏览器请求和零付费模型调用。[退改回放报告](../evidence/airline-refund-comparison-20261125-run4/report.json) · [原改签回归报告](../evidence/airline-chinese-chat-aftersales-final-20261125/report.json)
