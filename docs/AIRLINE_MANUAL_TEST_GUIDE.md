# 航空改签工作台手动验收手册

当前一键 PostgreSQL 演示使用 [航空售后操作与验收手册](AIRLINE_POSTGRES_USER_MANUAL.md)。本文保留首版改签及各历史实例的手测步骤。

可以先在浏览器逐项测试，再按需要复验并发和故障恢复。浏览器步骤使用公开模拟订单、本地替身与固定政策，费用为零。日常改签用中文入口。页面显示的「模拟元」是数据集计价单位。目标航班使用下文给出的 **2024 年日期**，报价有效期按实际时间计，默认 5 分钟。

退改比较、取消退款和办理回读可在独立的 18230 实例按 [退改比较手动验收](AIRLINE_REFUND_COMPARISON.md) 跟做，里面包含可直接复制的对话和对应的本机令牌文件。

人工核验的旅客提交、办理人员领取和结果读回可在 18232 实例按 [人工核验手动验收](AIRLINE_MANUAL_REVIEW.md) 跟做。

退改 Agent 的补问、查备选、政策回读和运行恢复可在 18233 实例按 [退改 Agent 手动验收](AIRLINE_AFTERSALES_AGENT.md) 跟做。

## 1. 打开手测环境

| 用途 | 本机入口 | 本地令牌文件 |
|---|---|---|
| 中文改签、身份、报价、确认、办理 | [中文业务手测页（18225）](http://127.0.0.1:18225/) | `runtime/airline-zh-manual-20261120/credentials.json` |
| 原始 BM25 历史基线，按 M09 复验检索和回读 | [原手工基线页（18222）](http://127.0.0.1:18222/) | `runtime/airline-a3-manual-20261119/credentials.json` |
| 中文词汇展开、检索、原文回读 | [候选检索手测页（18223）](http://127.0.0.1:18223/) | `runtime/airline-a17-manual-20261119/credentials.json` |
| 阅读真实模型的历史操作 | [离线主演示](../artifacts/airline-interview-20261118/index.html) | 无；其中的互动链接指向原演示端口 |

### 手测账号与登录令牌

平时从 **18225** 一列复制 `traveler-charge` 的令牌，粘贴到「本实例访问令牌」并点「连接」。看到「已读取 3 笔本人订单」后，在「本人订单」下拉框选择 `0BMOWC`。若连接的是 `viewer`，页面会提示无法查看订单。可点「退出」后换用旅客令牌。办理时可另开标签页，用同端口的 `operator` 令牌登录。

下表仅用于这三个本机模拟实例。按访问端口选列，只复制令牌文本。新建实例会生成新值，届时使用新目录中的 `credentials.json`。

| 账号别名 | 角色与用途 | 示例订单 | 18225 中文业务 | 18222 原 BM25 | 18223 候选检索 |
|---|---|---|---|---|---|
| `traveler-charge` | 旅客。补差、补问、余额不足 | `0BMOWC` | `Fz8_UuMpMBPlQyj6w7biR7oEbiuEYX2GxgoWOqYxZsg` | `zs4mU24mBziRA520C2LXkUD3leU8KP_UP8dKPqAjZ-o` | `rZ3-OAFdwC5XhlTT_3iSy99EQr5rqfel7RsWWsUIB4g` |
| `traveler-refund` | 旅客。退差、跨账号检查 | `00GMVN` | `CeettQOi1iY_PzxiVsWZ5sj6BW2PUq2jv6gUqsfg7Eo` | `5HJw4N8NM0Tbe5bkecS20xnhRUfEX0BKJs9qkXosdPg` | `6c-M1ubvsZjcStTsEzCSi9zpViwqxcbtnSQJNOC4xDg` |
| `traveler-basic` | 旅客。基础经济舱拒绝 | `1KUOX2` | `ehGlOXUres1PL5JNqu_WDiKKfIjAuFM-pl6arMNLuVE` | `6xTw9-gaQdXmlfGXRFQmOFo3SRuE5a5dEkp4TXP6cxw` | `TBXYojV5LmHEiIlwT5xeKIEmfhHdHZMIdB5rKM41Nkg` |
| `operator` | 办理人员。读取方案并提交已确认方案 | 按方案 ID 读取 | `BK5GypQ1Ve_N0YavkJXWBDVP2lfSFMeY-pCYCGggBaI` | `G0ZlrYtI3XwFXYhoywmsOZsUKlfqqNGukpnyzpsDQ98` | `0P85gTlv7dkLKiYGhkdge11YoN-176qT9YVSXDIymtU` |
| `viewer` | 只读身份。验证权限拦截 | 无 | `z9j00IYf0JgzuZc-GUNo4vAU_2H_P9TfL7GbnAhLB_Y` | `G5x3sx1YEP6r5zayoFxZ2vgCJ137-M65KBn2SMiJkjU` | `F2x7Dw5x9AaczRdkyBwecbBGJbyiJH-_uyflXGdTekg` |

中文入口在用户侧支持中文日期（如 `2024年5月16日`）、中文舱位和中文变更描述。航班号、付款方式 ID 和政策证据 ID 是系统标识，照原值填写。政策输入通过固定中文词汇扩展查找英文政策原文，仍可核对版本和引用位置。这个入口使用规则替身，演示的是明确字段下的业务闭环，暂不解析「明天」「最早一班」等相对时间或含糊条件。

### 只查询时停在哪一步

| 想看什么 | 操作 | 是否要建立改签申请 |
|---|---|---|
| 本人订单、原航班、人数、登记付款方式及礼品卡余额 | 登录后在「本人订单」选择一笔订单。付款方式和余额显示在左侧订单区域。 | 无需 |
| 本实例的固定政策摘录 | 验收时展开「验收工具」，点击「查看本实例固定政策」。 | 无需 |
| 指定航班是否可改、当前余座与试算差额 | 在 18225 对话询问具体日期和航班，例如 `请帮我查一下能否改签至2024年5月16日的HAT008航班`。 | 无需 |
| 指定日期和舱位的候选列表、每人价格及余座 | 验收时用「验收工具」里的「手工操作」建立申请，填写目标条件后点「查询可用航班」。 | 需要，用于绑定订单 |
| 可确认的正式方案 | 在「改签对话」发送完整需求，核对右侧「改签方案」，按需点击「旅客明确确认方案」。 | 需要，由对话创建或继续 |
| 检索政策及回读已返回的原文 | 验收时展开「验收工具」，在已建立的本人申请中检索政策并回读依据。 | 需要，用于绑定当前申请修订 |
| 已保存的申请、报价或办理结果 | 旅客可在对话发送 `恢复申请 <申请ID>` 或 `查看办理结果 <方案ID>`。已打开方案时，可以只发 `查看办理结果`。办理人员用右侧「恢复申请或读取方案」及「核对办理结果」。 | 无需建立新申请 |

**建立申请、查看航班、核价都可以先做再决定是否办理。** 申请保存想查的订单和已说明的改签需求。旅客明确确认后，还须由 `operator` 提交，才会修改模拟订单、座位和礼品卡余额。只想查信息时，可以停在所需结果页。

### 服务没有启动时

按需要启动对应服务，命令分别占用一个终端。目录已初始化时直接启动。若提示端口正在使用，先访问对应地址检查是否已启动。

### 中文真实模型模式

日常回归使用 18225 的本地替身。真实模式使用新的目录和端口，启动不自动发请求。旅客点「发送给真实模型」后，模型判断当前消息是查卡、查目标航班与差额、补问，还是明确的改签需求。查卡、查航班和试算调用宿主的只读接口。模型判断需要改签时，旅客点「按这条需求生成方案」，才保存申请并启动现有 LangGraph 工具循环。报价确认和办理人员提交仍有单独的权限和按钮。

初始化时填入本实例允许的实际调用次数和费用上限，费用单位为 microUSD，1 美元等于 1,000,000 microUSD。下面数字是配置示例。初始化不会读取密钥或产生费用：

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-live-NEW --init --live-model \
  --max-attempts 12 --max-cost-microusd 1000000
```

启动前设置 `DEEPSEEK_API_KEY`，或将专用密钥文件放在该新实例目录下，设为 `0600`，启动时加 `--key-file` 指向该文件路径。不要在命令中直接传密钥值。用新实例 `credentials.json` 中的 `traveler-charge` 令牌登录 18228。

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-live-NEW --port 18228 --live-model
```

每次消息判断和后续 Agent 决策共用此实例的独立费用账本。身份、订单和当前修订不匹配时不交付旧判断。若启动响应丢失，使用「查询模型决策」读取该消息已有结果；未知结果保留预占，页面不自动重发。真实模式的供应商行为另行验收。

### 启动本地替身实例

中文对话、确认和模拟办理使用 18225。18222 保留早期 A3 界面供历史对照；其核价失败后仍可能显示原报价，不能把旧卡片当成本次核价结果。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-manual-20261120 --port 18225
```

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_rag_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --state runtime/airline-a3-manual-20261119 --port 18222
```

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_candidate_web.py \
  --sqlite-reference --agent-fixture --policy-index \
  --query-profile bilingual_glossary_v0 \
  --state runtime/airline-a17-manual-20261119 --port 18223
```

需要把已办理订单恢复到初始种子用于复测时，初始化新目录并用新端口启动。新状态会生成新令牌。候选页也可以用自己的命令将 `--port` 参数换为 `--init` 来初始化一个尚不存在的目录。

```sh
cd /home/zry/workspace/Support-Workbench
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-manual-repeat1 --init
.venv-airline-agent/bin/python scripts/airline_chinese_web.py \
  --state runtime/airline-zh-manual-repeat1 --port 18226
```

复测实例使用新地址 `http://127.0.0.1:18226/` 和新目录中的 `credentials.json`。如果该目录已经存在，再换新名字。

### 测试顺序

**日常对话流程**

- [ ] M01：登录并选择本人订单。
- [ ] M04–M06：在对话中补日期、查余额、试算改签差额、明确换卡，检查余额不足和政策拒绝的回复。
- [ ] M11：刷新后在对话中恢复申请。
- [ ] M12–M14：核对方案、完成补差和退差模拟办理、回读办理结果。

**补充验收**

- [ ] M02–M03：手工表单的日期限制和核价门禁。
- [ ] M07–M10：权限、旧修订、报价过期、原始 BM25 和候选检索。
- [ ] M11a：累计模型预算停止。
- [ ] E01–E06：工程回放及已保存的真实模型记录。

先完成 M03–M11 再做 M12。`0BMOWC` 一旦办理到目标航班，旧行程和余额就变了。M12 和 M13 都重新建立申请，避免复用已经等待超过 5 分钟的报价。每个用例要求记录的 ID，以当前实例生成的值为准。

## 2. 浏览器用例与可复制输入

以下业务用例默认使用 **18225**。要输入的文本都放在对应步骤下。登录、选订单后，查卡、查目标航班、试算差额、补问和准备报价都从「改签对话」开始。已有申请可在对话发送 `恢复申请 <申请ID>`，办理结果可在对话查询。只读查询和恢复不会创建或修改申请。需要接受报价时，核对右侧宿主生成的方案并明确确认；最后由办理人员提交。独立用例从「新建对话」开始，标明「继续」的用例沿用已有申请。

手工表单、政策查验以及运行 ID、预算与日志集中在页面下方的「验收工具」。里面的「手工操作」和「运行与政策详情」分别用于表单门禁复验和核对运行证据。M09 使用 18222 复验原 BM25，M10 使用 18223。

「变更需求」空白框里的灰字是**输入示例**，没有填入或保存。只走手工流程时，使用该用例给出的文本建立申请。

Agent 读取提交时保存的「变更需求」和后来通过「保存补充」保存的内容。「目标日期」「目标舱位」及付款方式下拉框用于手工查航班和核价。选择这些字段不会替代向 Agent 填写或保存文字。

### M01 登录和角色

1. 在 18225 输入任意错误值，例如 `invalid-demo-login`，点「连接」。
2. 预期页面提示「令牌无效，请重新连接」，无法刷新订单。再用 `viewer` 令牌登录，预期身份显示「只读身份」，订单刷新、方案读取、政策查看、启动 Agent 均不可用。
3. 用 `traveler-charge` 令牌重新连接。页面自动载入 3 笔本人订单。也可以点「刷新订单」，再在下拉框选 `0BMOWC`。预期看到 MIA → LAX、`HAT250@2024-05-17`、2 名乘客、经济舱，以及 `gift_card_1617909` 初始余额 272.00。订单号 `00GMVN` 属于另一位旅客，本人列表无该订单。
4. 点「退出」，核对页面中的订单、报价、凭据和运行结果已清空。重新连接后可按已存 ID 读取自己的业务。

### M02 手工查询的缺日期和预订日期范围

1. 以 `traveler-charge` 选择 `0BMOWC`，展开「验收工具」→「手工操作」，在「变更需求」粘贴下方文字，点「建立改签申请」。保持「目标日期」为空，点击「查询可用航班」。预期提示补充目标日期。

   ```text
   先查这个订单可改签的航班和差额。
   ```

2. 打开日期控件，核对 **2024-05-15 至 2024-05-30** 为允许范围，包含首末两天。尝试选择 `2024-05-14` 和 `2024-05-31`，预期日历不允许选择。若浏览器允许键入，尝试查询也应被拦截。这个范围按模拟时钟和航班快照计算，与电脑当前日期无关。
3. 选择 `2024-05-15`、经济舱查询。当前快照中的 `0BMOWC` 航线当日没有可用候选。日期在范围内只表示可以查询，实际还要满足航班尚未起飞、同一航线和座位可用。
4. 选择 `2024-05-16`、经济舱后重新查询，预期能选到 `HAT008`，显示每人 180.00 和初始余座 19。此时 Agent 仍为「尚无运行」。

### M03 手工核价、付款方式归属和未提交结果

1. 继续 M02，在候选列表选 `HAT008`。从付款方式下拉选 `gift_card_1617909` 并点击「核算变更方案」。预期 `需补差 42.00`、状态「待旅客确认」、两人及正确的原／目标行程。记下方案 ID。
2. 直接用付款下拉改选 `gift_card_5483230`。原报价和确认状态应从当前卡片清除。点击「核算变更方案」，预期礼品卡余额不足，当前仍无可确认方案。此时按第 1 步的旧 ID 查阅，报价卡应标「已被更新」，确认按钮不可用。回到申请中重新查询航班和选择付款方式时，无须先删除旧 ID。
3. 验证归属限制时，可以选「手动输入其他 ID」，填另一位旅客的 `credit_card_3029145` 并核价。预期「该付款方式不符合本次变更要求」，当前无可确认方案。
4. 下拉选回 `gift_card_1617909`，再次核价，核对使用的是该卡和本次的新方案 ID。点「核对办理结果」，预期「尚无已提交凭据」。Agent 仍未启动，原订单为 `HAT250`，余额仍为 272.00。此例停在报价。

在 18225，日期、舱位、候选航班和付款方式一改，页面立即清除当前报价与确认状态。仅编辑表单时，服务端还没有收到新条件。同一申请有旧报价时，点击「核算变更方案」发起新报价会撤回旧报价。若因余额不足或付款方式不符被拒绝，申请没有可确认报价。可按旧 ID 查看历史报价和当时的条件。

### M04 Agent 补问后继续

1. `traveler-charge` 选择 `0BMOWC`，在新对话粘贴以下消息并点「发送」。首轮保持日期缺项。

   ```text
   请帮我改签至HAT008航班，经济舱，用礼品卡gift_card_1617909支付。
   ```

2. 对话应出现助手询问目标出发日期，右侧没有报价。需要核对计数时，展开「验收工具」→「运行与政策详情」。运行状态为「需要补充」，本轮替身模型／工具为 `3／3`。
3. 在同一个对话框发送下方补充。页面保存新修订并启动下一轮。

   ```text
   目标日期是2024年5月16日。
   ```

4. 预期同一申请变为修订 2，生成新的运行 ID，右侧显示补差 **42.00**、待旅客确认。本轮 `4／4`，申请累计 `7／7`。停在报价，不提交。

如果已建立申请，在对话发送下方指令，把 `<申请ID>` 替换为该笔申请的实际 ID。如果对话显示询问日期，直接执行第 3 步。

```text
恢复申请 <申请ID>
```

### M04a 在同一对话查看付款方式

1. 用 `traveler-charge` 选中 `0BMOWC`，发送下方问题。可在首条改签需求前查询，也可在已有报价后再问。

   ```text
   当前有哪些可以使用的卡，余额多少
   ```

2. 助手列出本人登记礼品卡及当前余额。未办理过的初始状态下，`gift_card_1617909` 为 272.00、`gift_card_3505102` 为 121.00、`gift_card_5483230` 为 3.00 模拟元。信用卡若有登记，展示方式 ID，不显示未提供的额度。
3. 验证此问只读取订单。查询前已有的申请修订、当前报价和调用计数保持不变；尚未建申请时也只返回卡列表。随后确认是否足够支付的最终依据是宿主核价。
4. 会话等待 Agent 或写入结果待核对时，可点「查看付款方式」。此按钮只读取订单，不改变当前改签状态或输入框内容。

### M04b 查询航班、试算差额与模糊消息

1. 用 `traveler-charge` 选择 `0BMOWC`，继续已有 HAT008 经济舱报价的对话。如果还没有该报价，先在新对话发送下方需求，等报价出现。

   ```text
   请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。
   ```

2. 发送询价消息。预期按当前方案的 HAT008 经济舱重新读库存和票价，为两人试算补差 **42.00 模拟元**。查价未核验付款方式。

   ```text
   如果改到2024年5月16日需要多少钱
   ```

3. 发送航班查询消息。初始种子应显示该航班可改、经济舱余座 19，足够本单两位旅客。若订单已办理或余座变化，以页面实际读取为准。

   ```text
   请帮我查一下能否改签至2024年5月16日的HAT008航班
   ```

4. 分别发送以下两句，预期页面告知未变更申请。第 2–4 步都不增加修订、不清空报价、不消耗 Agent 次数。

   ```text
   不要改签至2024年5月16日
   ```

   ```text
   谢谢，HAT008
   ```

5. **补充验收。** 在这笔申请展开「验收工具」→「手工操作」，修改日期或舱位，然后发送下方换卡消息。系统应要求提供完整行程或手工核价，不能沿用修改前的行程。

   ```text
   请改用礼品卡gift_card_5483230支付。
   ```

6. 点「新建对话」，先发送下方询价。助手补问目标航班时，再单独回复第二个文本框中的值。预期返回试算结果，申请区仍没有申请 ID。

   ```text
   请查一下2024年5月16日改签需要多少钱
   ```

   ```text
   HAT008
   ```

### M05 余额不足与用户明确换卡

1. `traveler-charge` 选 `0BMOWC`，核对小额卡 `gift_card_5483230` 余额 3.00。在新对话发送下方文字。

   ```text
   请改签至2024年5月16日的HAT008航班，经济舱，用礼品卡gift_card_5483230支付。
   ```

2. 预期助手提示礼品卡余额不足并附 `insufficient_funds`，没有方案或凭据。再在同一对话发送下方换卡消息。

   ```text
   请改用我已登记的礼品卡gift_card_1617909支付。
   ```

3. 预期修订 2、方案就绪、补差 42.00，报价卡明确显示 `gift_card_1617909`。再次核对原行程和余额，停在报价。

**可选复验，已有报价后直接换卡**

1. 在已有 HAT008 经济舱报价且未修改行程的对话发送下方消息。预期宿主直接核价，回复余额不足。

   ```text
   请改用礼品卡gift_card_5483230支付。
   ```

2. 再发送下方消息，预期生成新的 42.00 待确认报价。同一行程换卡会保存业务修订，Agent 的累计次数不增。若没有可复用行程，可手工核价或新建对话发送完整需求。

   ```text
   请改用我已登记的礼品卡gift_card_1617909支付。
   ```

### M06 基础经济舱拒绝

1. 用 `traveler-basic` 选 `1KUOX2`，核对原 `HAT036@2024-05-22`、基础经济舱。
2. 在对话发送下方文字。预期助手说明订单不符合政策，并附 `policy_denied`，无方案。查看原行程，应保持 5 月 22 日。

   ```text
   请将我的订单改签至2024年5月16日的HAT036航班，目标经济舱，使用信用卡credit_card_1697462。
   ```

3. 需要复核直接业务门禁时，展开「验收工具」→「手工操作」，填 `2024-05-16`、选经济舱 →「查询可用航班」→ 选 `HAT036` → 从付款下拉选 `credit_card_1697462` →「核算变更方案」。预期页面显示「此项变更不符合本实例政策，尚未办理」。

### M07 跨账号读取和确认权限

本用例特意让 `traveler-refund` 恢复 `traveler-charge` 的申请。看到「当前身份无权访问或办理该对象」就表示归属检查通过。要测试自己申请的恢复，请用创建该申请时的账号和实例。

1. 用 `traveler-charge` 给 `0BMOWC` 开新对话并发送下方文字，到报价就停。从右侧恢复区和「验收工具」→「运行与政策详情」记下申请、方案和运行 ID。

   ```text
   请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。
   ```

2. 在新标签页用 `traveler-refund` 登录。在对话发送下方指令，把 `<申请ID>` 换成 `traveler-charge` 的申请 ID。再展开「恢复申请或读取方案」，填对方方案 ID 点「读取方案」。最后在「验收工具」→「运行与政策详情」填对方运行 ID 并点「按 ID 恢复」。预期均显示当前身份无权访问。

   ```text
   恢复申请 <申请ID>
   ```
3. 在另一标签页用 `operator` 登录，填该方案 ID →「读取方案」。能读取待确认方案；无旅客确认入口，「办理人员提交」不可用。回到旅客页，仅勾选确认框但暂不点确认按钮，再让 `operator` 读取，结果仍为「待旅客确认」。

### M08 旧修订和过期方案

1. **旧修订。** 继续 M07，在旅客页记下旧方案和运行 ID。展开「验收工具」→「手工操作」，在「补充条件」粘贴下方文字，点「保存补充」。预期修订递增、当前报价区清空。

   ```text
   仍请保留原来指定的日期、航班、舱位和礼品卡。
   ```

2. 在「验收工具」→「运行与政策详情」填旧运行 ID，点「按 ID 恢复」。预期提示「旧运行结果未显示」。再用「读取方案」打开旧方案 ID，预期显示历史报价和「已被更新」，「旅客明确确认方案」不可用。为验证是修订变化所致，这两步在旧报价有效期内做。
3. **过期。** 用 `traveler-charge` 为初始的 `0BMOWC` 新建对话，发送下方文字。等未确认报价的「有效期」过去后再次读取该方案，应直接显示「已过期」，确认按钮不可用。若从未刷新的标签页尝试确认或提交，服务端也会拒绝，并刷新该页显示。需要继续时按同一申请重新核价，确认的是新 ID。

   ```text
   请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。
   ```

### M09 原 BM25 查询、回读和已见范围

1. 用 `traveler-charge` 在 18222 选择 `0BMOWC`，保持「变更需求」为空并点「建立改签申请」。在「手工政策检索与原文回读」粘贴下方关键词，点「手工检索政策（最多 3 个片段）」。

   ```text
   modify flight payment
   ```

2. 预期有命中子片段、扩展父章、版本、来源摘要和原文位置。选一个本修订已返回的依据 ID，点「回读已见原文」。预期出现「已重新核验的原文」，Agent 仍为「尚无运行」。
3. 把一个未返回的 ID（如 `unseen-test-evidence`）填入同一栏再次点回读，预期提示先手工检索、选择已返回 ID。记录第 2 步的合法 ID，保存任一条补充形成修订 2 后直接尝试该 ID，预期仍需先检索。
4. 在「政策问题或原文关键词」粘贴下方中文问题，重新手工检索。原 BM25 预期显示未命中字面片段。点击「查看本实例固定政策」仍可查看固定政策摘录。

   ```text
   我想改签，请说明付款方式规则。
   ```

### M10 候选检索和 Agent 回读

1. 打开 18223，确认页面顶部显示「词汇展开候选 + 原BM25」。用该实例的 `traveler-charge` 令牌点「读取本人订单」。选 `0BMOWC`，在「保存的问题」粘贴下方文字，点「创建申请」。

   ```text
   我想改签，请说明付款方式规则。
   ```

2. 点击「检索政策」。在结果中查看 `query_processing`、`hits`、`parents`，应有词汇展开和命中；页面会填入一个已见证据 ID。点「回读已见证据」，预期显示对应原文。
3. 点「运行本地替身」，待运行终止，预期 `state: completed`。在 `transcript` 中找政策检索及 `read_policy`，并核对回读使用的是检索返回的依据 ID。这个入口展示词汇展开与证据回读，未进入报价或提交。

### M11 刷新与恢复运行

1. 用 `traveler-charge` 选择 `0BMOWC`，在新对话发送下方文字。等右侧出现报价后，记下申请、运行和方案 ID，核对本轮和累计均为 `4／4`。

   ```text
   请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。
   ```

2. 刷新浏览器，重新用所属旅客令牌连接。在对话发送下方指令，替换 `<申请ID>`。预期读到同一报价和最近一轮答复。也可用右侧「恢复申请或读取方案」完成同样的读取。

   ```text
   恢复申请 <申请ID>
   ```

3. 需要核对时，在「验收工具」→「运行与政策详情」查看同一运行 ID 和预算。也可直接填运行 ID，点「按 ID 恢复」。读取不会增加调用计数。可在浏览器开发者工具的 Network 面板验证恢复使用 GET。
4. 需要手测断线时，将开发者工具 Network 临时设为 Offline，再次在对话发送恢复指令。恢复网络后重试读取。已提交但响应丢失由 E03 的业务专项复现，E05 模拟的是模型 HTTP 超时。

### M11a 累计预算停止

1. 用 `traveler-charge` 为尚未办理的 `0BMOWC` 新建对话，发送下方文字，到报价为止。

   ```text
   请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。
   ```

2. 在同一对话分别发送两次下方文字。每次等报价出现再继续。修订 2 和 3 应分别达到累计模型／工具 `8／8` 和 `12／12`。

   ```text
   保留原来指定的航班。
   ```

3. 第三次发送下方文字。页面应提示累计预算已用完，不保存新修订，也不启动下一轮。刷新后按申请 ID 恢复，应该仍能看到预算提示。仍可查看付款方式或手工核价。

   ```text
   保留原来指定的航班。
   ```

### M12 完整补差办理

1. 用 `traveler-charge` 为尚未办理的 `0BMOWC` 开新对话，发送下方文字。核对原 `HAT250@2024-05-17`，目标 `HAT008@2024-05-16`，两人从每人 159 变成 180，合计 `需补差 42.00`。记下新方案 ID。

   ```text
   请把我的订单改签至2024年5月16日的HAT008航班，经济舱，用本人已登记的礼品卡gift_card_1617909支付。
   ```

2. 旅客勾选「我已核对当前方案……」，点击「旅客明确确认方案」。预期「旅客已确认」。可点击「核对办理结果」看到尚无已提交凭据，再复读订单确认原行程和余额还没变。
3. 在 `operator` 标签页用同一实例的办理人员令牌连接，填该方案 ID →「读取方案」。核对状态已经是「旅客已确认」。勾选办理声明 →「办理人员提交」→「核对办理结果」。应看到「已办理」、同一方案 ID 和唯一凭据 ID。
4. 在旅客页点「刷新订单」，再读 `0BMOWC`（若未触发重新读取，可先切换下拉项再选回）。预期变为目标航班，礼品卡从 272.00 变为 230.00。若要从页面验证目标航班余座，可在一笔新的同航线申请里手工查询目标日期；在初始状态只提交过本单时为 17。验证完不必再报价。

### M13 完整退差办理

本用例从 **18225 的 `traveler-refund`** 账号下新建对话开始。如果还没有为 `00GMVN` 建过申请，先执行第 1 步，等页面生成申请 ID。之后恢复时填这个申请 ID；订单号用于选择订单，方案 ID 用于「读取方案」。

1. 以 `traveler-refund` 选 `00GMVN`，在新对话发送下方文字。

   ```text
   请把我的航班改签至2024年5月16日的HAT204航班，商务舱，使用本人已登记的信用卡credit_card_3029145。
   ```

2. 核对是同一航班号 `HAT204`，由 `2024-05-21` 改至 `2024-05-16`，商务舱一位乘客，原每人 900、目标 257。预期 `应退差 643.00`，登记信用卡 ID 正确。
3. 记下方案 ID。旅客勾选确认声明并点「旅客明确确认方案」。另开标签页以 `operator` 登录，填方案 ID 点「读取方案」。核对已确认后，勾选办理声明，点「办理人员提交」和「核对办理结果」。凭据的带符号差额应为 `-643.00`，重新查询订单应显示 5 月 16 日。

### M14 结果回读与重启恢复

1. 使用 M12 或 M13 已办方案，记下方案和凭据 ID。刷新浏览器，用创建申请时的旅客令牌连接。在对话发送下方指令，替换 `<方案ID>`。如果已经打开对应方案，可只发送第二条指令。

   ```text
   查看办理结果 <方案ID>
   ```

   ```text
   查看办理结果
   ```

2. 预期读到办理时的**同一个凭据 ID**。也可用 `operator` 按方案 ID「读取方案」→「核对办理结果」，办理按钮应不可用。多次查询不产生新凭据。如要验证服务重启，按第 1 节用同一 `--state` 重启自己的测试进程，再重复读取。
3. 收到提交超时或连接中断时，按本用例先读持久结果。若暂未读到凭据，保留方案 ID 继续核对；一次查不到记录不足以判定该笔提交没有发生。

## 3. 工程复验与真实轨迹核对

下列命令在项目根目录运行。含 `NEW` 的输出目录换成尚不存在的名字。前台替身的推理和工具很快，浏览器可能难以稳定抢到「运行中」取消窗口，故障时序用 E03、E04 的可控回放核对。无需停止 18222 和 18223 的手测实例。

| 编号 | 要验证的能力 | 结果看哪里 |
|---|---|---|
| E01 | 无付费的完整航空回归 | `unittest` 终端汇总，含中文入口专项 |
| E02 | 中文会话、浏览器办理闭环、提交前拦截、真实重启、候选词汇回读 | 三个新输出目录的 `report.json` |
| E03 | 最后一席竞争、幂等重放、模拟提交后响应丢失、迟到结果取消 | 业务和 Agent runtime 专项的测试名及终端结果 |
| E04 | 持久队列、PostgreSQL 双 Worker、租约接管、撤权、冷备和恢复 | 各自 `report.json`，已有通过数为 34／24／28 |
| E05 | 超时未知状态、协议拒绝、费用和次数上限 | 路由批次 mock 的 `report.json`，故障模式退出码 1 表示批次按预期停止时也会出现 |
| E06 | 首版真实模型行为、报价冲突修复、固定 RAG／全文基线 | 已归档轨迹、只读核验摘要及政策对照输出 |

**E01、E03：回归和故障专项。** 可以先选择专项。完整回归已经包含它们。

```sh
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -q
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_business.py' -v
PYTHONPATH=src .venv-airline-agent/bin/python -m unittest discover -s tests -p 'test_airline_agent_runtime.py' -v
```

业务专项可找 `test_two_independent_orders_compete_for_last_seat_without_oversell`、`test_concurrent_same_key_has_one_receipt_and_one_booking_effect` 和 `test_lost_response_after_commit_is_queryable_and_retry_is_safe`。运行时专项可找 `test_cancel_fences_late_model_and_no_second_tool_or_delivery_occurs`，验证取消后迟到模型结果不能继续派发工具。

**E02：页面自动回放。** 中文对话回放会覆盖只读查卡、询问或否定不写入、换卡和丢失报价响应后的恢复，使用空闲临时端口。原 A3 主页面回放使用 18221，候选回放默认使用 18217 和 18218。回放使用新临时实例，完成后自行清理。

```sh
.venv-airline-agent/bin/python scripts/airline_chinese_chat_replay.py \
  --output evidence/airline-chinese-chat-manual-NEW
.venv-airline-agent/bin/python scripts/airline_closeout_replay.py \
  --output evidence/airline-a18-manual-replay-NEW
.venv-airline-agent/bin/python scripts/airline_candidate_replay.py \
  --output evidence/airline-a17-manual-replay-NEW
```

**E04：持久队列、PG 和冷备。** SQLite 队列回放用 18210。PG 部署和冷备回放依赖当前工作区的 `tools/airline-a11-postgres16`，API 分别使用固定 18213 和 18215。脚本自行准备和回收测试数据库与 Worker，保留回放证据。在 `checks` 里看任务是否只领取一次、撤权后是否阻止交付、已派发未知任务是否停止。冷备结束时看业务、预算与凭据是否保持一致。若想在自己的独立实例里看「先入队、后启动 Worker」，可按 A10 的手动步骤操作，初始 `0／0`，正常领取后是 `4／4` 的待确认报价。 [队列手动启动](AIRLINE_A10_DEPLOYMENT_REPLAY.md#第一步实际初始化新实例) · [部署与权限](AIRLINE_A12_POSTGRES_DEPLOYMENT.md#5-实际回放与证据边界) · [备份恢复](AIRLINE_A13_BACKUP_RESTORE.md)

```sh
.venv-airline-agent/bin/python scripts/airline_queue_replay.py \
  --output evidence/airline-a10-manual-replay-NEW --port 18210 --agent-fixture --fault-injection
.venv-airline-agent/bin/python scripts/airline_postgres_replay.py \
  --output evidence/airline-a12-manual-replay-NEW
.venv-airline-agent/bin/python scripts/airline_postgres_backup_replay.py \
  --output evidence/airline-a13-manual-replay-NEW
```

**E05：批次超时和上限。** 下面用 `mock` 模式，按需选择一条。超时和协议错误在第 5 次模拟派发停止；前者保留一次未知费用预留，后者即使收到 HTTP 200，也因行动 JSON 无效而终止。低额度回放分别只进入 2 次与 1 次模拟 HTTP。看报告中的 `transport_entries`、`halt_reason`、`budget.unknown_attempts`、`real_request_upper_bound`。 [账本和说明](AIRLINE_RELEASE_ACCEPTANCE.md#5-真实模型选路对照准备)

```sh
.venv-airline-agent/bin/python experiments/airline_business/run_routing_batch.py mock \
  --simulate timeout --output evidence/airline-routing-batch-mock-manual-timeout-NEW
.venv-airline-agent/bin/python experiments/airline_business/run_routing_batch.py mock \
  --simulate protocol --output evidence/airline-routing-batch-mock-manual-protocol-NEW
.venv-airline-agent/bin/python experiments/airline_business/run_routing_batch.py mock \
  --simulate attempt-cap --output evidence/airline-routing-batch-mock-manual-attempt-NEW
.venv-airline-agent/bin/python experiments/airline_business/run_routing_batch.py mock \
  --simulate cost-cap --output evidence/airline-routing-batch-mock-manual-cost-NEW
```

**E06：真实模型只读验收。** 查看 A18 逐项记录的 `transcript`、`tool_feedback_summary`、`counters` 和 `quote`。001 查完政策继续查航班，007 提前拒绝，008 收到实际 `insufficient_funds` 后答复。006 新修订的宿主报价应退 174.00，模型原文误写成 87.00。浏览器核验脚本用保存的响应复现冲突并核对修复后的报价卡。现有 19 次真实物理请求属于 A18 历史批次，归档 ID 对应历史运行。四组新选路结果以验收工作单及对应报告为准。 [真实批次](AIRLINE_RELEASE_ACCEPTANCE.md#3-已执行的真实批次) · [最终核验](../evidence/airline-release-final-20261118/report.json)

固定 RAG 和全文的对照核验使用同一政策和原文回显替身。命令应返回 `matched_cases: 16`，并分别记录固定 RAG 的搜索次数与全文的零次搜索；这项测试的指标是排序和对照可复算。

```sh
.venv-airline-agent/bin/python evidence/airline-release-final-20261118/verify.py
.venv-airline-agent/bin/python experiments/airline_rag/run_online_parity.py check \
  --output evidence/airline-rag-a3-parity-20261114
```

## 4. 记录问题并复测

每个用例记一行即可。手工结果、回放脚本结果和人工评价可以按这个模板区分：

| 用例 | 实例端口／角色 | 申请 ID／修订 | 运行 ID 或方案／凭据 ID | 实际结果 | 判定 |
|---|---|---|---|---|---|
| M04 | 18225／traveler-charge |  |  | 首轮补问；补充后修订 2，累计 7／7 | 待测 |

| 遇到的现象 | 先检查什么 |
|---|---|
| 打不开网页 | 核对端口和对应启动终端。手测实例的日志在各状态目录的 `manual-server.log`（使用已启动的后台实例时）。 |
| 令牌无效 | 核对令牌来自上表对应端口的一列。新建实例请用新目录的 `credentials.json`。 |
| 已连接，但无法刷新订单 | 看「连接身份」处的角色。如果显示「只读身份」或 `viewer`，退出后复制上表对应端口的 `traveler-charge` 令牌。 |
| 同一用例的金额或航班与预期不符 | 先核对订单号、原行程、目标 2024 年日期及舱位，查看是否已经在本实例成功办理过。 |
| 日历不能选择想要的日期 | 用允许范围内的日期。中文实例按模拟数据只开放 `2024-05-15` 至 `2024-05-30`，是否有可用航班以查询结果为准。 |
| 更换付款方式后旧报价消失 | 这是当前方案等待重新核价。重新核价成功后，核对新卡和新方案 ID。 |
| 对话不能发送 | 核对旅客身份、所选订单和当前运行状态。已有申请可先恢复读取；需要补充条件时，在同一对话发送。 |
| 恢复申请提示无权访问 | M07 中这是验证通过。恢复自己的申请时，用创建申请的同一账号和端口，在对话发送 `恢复申请 <申请ID>`。若当前账号还没有申请，先通过该账号发送需求建立申请。 |
| 方案不能确认或提交 | 核对申请修订、方案有效期和身份。办理人员需重新「读取方案」，确认页面看到「旅客已确认」。 |
| 原文无法回读 | 在当前身份、申请、修订下重新手工检索再选返回的 ID。 |
| 回放报目录已存在或端口占用 | 输出目录换新。固定端口的脚本需要专用端口空闲，可先关闭自己在该端口启动的临时实例。 |

完成手动验收后，若要裁定真实模型答复的金额、政策依据和越界断言，单独填写[人工验收工作单](AIRLINE_RELEASE_ACCEPTANCE.md#1-人工审核怎样填写)。本手册的界面和系统测试用于核验功能及边界。
