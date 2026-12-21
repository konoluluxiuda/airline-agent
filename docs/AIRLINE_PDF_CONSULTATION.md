# 航空 PDF 票规咨询验收

2026 年 11 月 25 日交付首个本地切片。旅客可以在选择订单前问候和查票规，从咨询记录回读带页码的原文依据，也可以在现有改签补问中插入咨询。票规咨询使用本地条款匹配和原文摘录。模拟订单的试算、确认与办理继续走原业务服务。

使用同一页面的 PostgreSQL 队列版时，按独立实例说明启动。[PostgreSQL 咨询手册](AIRLINE_POSTGRES_PDF.md)

2026 年 11 月 29 日，新建的默认 PostgreSQL 工作台另收录美国交通部《14 CFR Part 260》2025-01-01 年版，使用实际 MinerU 解析的第 3、6、7 页回复指定地区的退款问题。下文 11 月 25 日的独立实例有三份资料；当前有几份可直接在聊天中问“资料库覆盖哪些国家？”。[当前资料表与用例](AIRLINE_POSTGRES_USER_MANUAL.md#2-查询票规回读-pdf-与补问) · [美国原件来源](../data/airline-policy/us-dot/README.md)

## 登录并咨询

在项目根目录启动已准备好的独立实例。端口已有该实例监听时，直接打开页面。

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-pdf-20261125 --port 18229 --pdf-consultation
```

浏览器打开 `http://127.0.0.1:18229/`。从 `runtime/airline-zh-pdf-20261125/credentials.json` 读取 `traveler-charge` 的令牌，粘贴到页面并连接。

| 在对话中发送 | 预期结果 |
|---|---|
| `你好` | 可以直接开始咨询。无需先选订单。 |
| `自愿改签和非自愿改签有什么区别？` | 返回《公共航空运输旅客服务管理规定》中的相关条款，引用原 PDF 第 6、7 页。 |
| `天气延误，航空公司要提供食宿吗？` | 切换到《航班正常管理规定》，显示第 9 页的食宿条件。该条区分地点和延误原因。 |
| `航班取消后能否索取书面证明？` | 引用《航班正常管理规定》第 8 页。 |
| `退款多久到账？` | 说明规定的办理手续期限和金融机构的到账时间是两件事，引用第 7 页。 |
| `查票规：东航自愿改签费率是多少？` | 说明通用规定没有对应航司费率，提示核对适用的客票使用条件。 |
| `你好，帮我查一下我的订单` | 刷新本人订单列表。 |

点引用的页码按钮。浏览器允许弹窗和内置 PDF 阅读时，会请求打开所引页面。页码按钮下也提供原件下载。刷新并用同一旅客身份连接，展开「票规咨询会话」，选择历史记录，核对答复和原引用。换另一位旅客连接后，该会话不会出现在列表中。

要验证插话后继续改签，选择 `0BMOWC`，按 [M04](AIRLINE_MANUAL_TEST_GUIDE.md#m04-agent-补问后继续) 发缺日期的需求。收到补问后先发「谢谢」，再回复日期。预期同一笔申请继续生成 42.00 模拟元的报价，咨询轮次未增加业务 Agent 次数。

## 模拟跨页费率表

同一入口可查询自制的《模拟航空退改费率表》。第 1 页定义操作列，第 2 页的续表给出经济舱和商务舱数据，第 3 页定义起飞前时段和适用范围。费率针对自制样本。模拟订单的正式金额由原有报价服务计算。

| 操作 | 预期结果 |
|---|---|
| 发送 `查模拟费率：自愿改签` | 助手询问舱位和距计划起飞的时间。 |
| 回复 `经济舱`，刷新并打开同一段「票规咨询会话」 | 会话保留经济舱条件，仍等待距起飞的时间。 |
| 回复 `起飞前48小时` | 显示经济舱的自愿改签模拟费率 **10%**，同时引用第 1、2、3 页。正好 48 小时属于 A 时段。 |
| 发送 `查模拟费率：经济舱自愿改签，起飞前47小时` | 显示 B 时段的模拟费率 **30%**。 |
| 发送 `查票规：东航自愿改签费率是多少？` | 返回公开规章的参考范围，提示核对航司的客票使用条件。 |

PDF 生成源文件为 [airline_demo_fare_pdf.py](../scripts/airline_demo_fare_pdf.py)。该工具需要包含 ReportLab 的独立环境，可以使用准备 MinerU 的环境。当前页面只启用经过验证并已登记的模拟表版本。

## 资料与重新导入

| 原件 | 登记版本 | 已核对的咨询范围 |
|---|---|---|
| 《公共航空运输旅客服务管理规定》 | `caac-passenger-service / 2021-03` | PDF 共 22 页，取第 6、7 页的第 22 至 27 条。 |
| 《航班正常管理规定》 | `mot-flight-regularity / 2016-56` | PDF 共 28 页，取第 8、9 页的第 26 至 30 条。 |
| 《模拟航空退改费率表》 | `demo-fare-table / v1` | 自制三页 PDF，供跨页表格和边界条件验收。 |

两份政府规章用于独立参考咨询，模拟表用于演示检索和条件补问。资料来源、原件 SHA-256、MinerU 输出摘要与核对范围保存在实例的 `pdf-consultation` 目录。东航 PDF 用作离线解析验证样本。[民航局官方 PDF](https://www.caac.gov.cn/XXGK/XXGK/MHGZ/202103/P020210315454913013213.pdf) · [交通运输部官方 PDF](https://xxgk.mot.gov.cn/2020/gz/202112/W020211227509040047587.pdf)

复现解析需要独立安装的 MinerU 4.2.3 `mineru-kit` 和提供 `unshare -Urn` 的 Linux 环境。导入命令启动无外网的解析进程，使用 `flash` 文本档和 `middle_json`。Web 服务读取登记好的本地结果。将下面的输入与解析器路径换为本机实际路径。[MinerU 4.2.3](https://pypi.org/project/mineru/4.2.3/)

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-pdf-review --init --pdf-consultation

.venv-airline-agent/bin/python scripts/airline_pdf_import.py \
  --directory runtime/airline-zh-pdf-review/pdf-consultation \
  --pdf /absolute/path/to/passenger-service.pdf \
  --source-id caac-passenger-service --version 2021-03 \
  --title 公共航空运输旅客服务管理规定 \
  --source-url 'https://www.caac.gov.cn/XXGK/XXGK/MHGZ/202103/P020210315454913013213.pdf' \
  --expected-sha256 e0fa323de85f0dcb8b7d4d536783a197952d3bd97f9f0879a2437d207c36bd4f \
  --profile passenger-service --article-range 22 27 --page-range 6 7 \
  --mineru /absolute/path/to/mineru-kit

.venv-airline-agent/bin/python scripts/airline_pdf_import.py \
  --directory runtime/airline-zh-pdf-review/pdf-consultation \
  --pdf /absolute/path/to/flight-regularity.pdf \
  --source-id mot-flight-regularity --version 2016-56 \
  --title 航班正常管理规定 \
  --source-url 'https://xxgk.mot.gov.cn/2020/gz/202112/W020211227509040047587.pdf' \
  --expected-sha256 b76161e615601fcaf5498decd9fdc75a1857a86cf1b45d99bb6fae22ecdf3fe7 \
  --profile flight-regularity --article-range 26 30 --page-range 8 9 \
  --mineru /absolute/path/to/mineru-kit
```

生成并登记模拟费率表。`--expected-sha256` 使用实际生成文件的摘要。工作区已登记的 v1 使用 ReportLab 5.1.1 生成，摘要为 `d3dbc9fe88abb66c8f1a1ae71e13bdee3a67020dca7a13afa9781d15384aa0fc`。

```sh
/absolute/path/to/mineru-env/bin/python scripts/airline_demo_fare_pdf.py \
  --output /absolute/path/to/demo-fare.pdf

.venv-airline-agent/bin/python scripts/airline_pdf_import.py \
  --directory runtime/airline-zh-pdf-review/pdf-consultation \
  --pdf /absolute/path/to/demo-fare.pdf \
  --source-id demo-fare-table --version v1 --title 模拟航空退改费率表 \
  --expected-sha256 d3dbc9fe88abb66c8f1a1ae71e13bdee3a67020dca7a13afa9781d15384aa0fc \
  --profile demo-fare-table --page-range 1 3 \
  --mineru /absolute/path/to/mineru-kit
```

相同版本以相同配置重新导入返回 `already_registered`。版本经过校验后才更新活动目录。正在运行的实例重启后加载新活动版本，旧消息仍可回读其引用的原版本。

## 回放与范围

```sh
PYTHONPATH=src:scripts .venv-airline-agent/bin/python -m unittest discover \
  -s tests -p 'test_airline_*.py' -q
.venv-airline-agent/bin/python scripts/airline_pdf_chat_replay.py \
  --corpus runtime/airline-zh-pdf-20261125/pdf-consultation
```

浏览器回放在临时实例中核对引用与原件摘要、响应遗失后的消息去重、历史恢复、跨页费率以及已有改签补问。浏览器内置 PDF 阅读器的页内渲染可按上面的步骤手测。[升级计划](AIRLINE_AFTERSALES_ROADMAP.md)
