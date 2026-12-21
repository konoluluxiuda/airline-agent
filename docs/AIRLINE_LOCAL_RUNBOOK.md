# 航空 A1 本地运行与操作手册

日期：2026-11-14（Asia/Shanghai）。本手册对应已实现的确定性航空业务切片 A1，操作以当前[业务合同](../src/support_workbench/airline/CONTRACT.md)、[业务服务](../src/support_workbench/airline/service.py)、[HTTP 接口](../src/support_workbench/airline/api.py)与[独立页面](../web/airline/index.html)为准。

当前入口可以读取模拟订单、查询目标航班、核算方案，由旅客明确确认后交给授权办理人员提交，并查询持久凭据。运行标识为 `sqlite-reference` / `deterministic_business_only`。当前页面没有模型对话、Agent 工具循环、LangGraph checkpoint、真实航司接口或真实支付。

## 1. 业务对象与可用范围

本版本办理本人已有的单笔、单程、单航段订单，乘客人数为 1—5 人，原舱位为 `economy` 或 `business`。起终点、行程类型和乘客保持不变，可以在已捕获的航班日期实例中选择目标日期、航班及支持的舱位。一次方案对应整个订单的所有乘客。

初始化会导入完整源事实，不表示所有源订单都可办理。联程、往返、基础经济舱正向变更、新订票、取消、赔付、行李和乘客修改均没有作为 A1 正向办理开放。原始 `basic_economy` 订单改变航班或日期返回 `policy_denied`；保持原航班而变舱在本版本也不支持。这是当前宿主范围，不能推广成真实航司的通用规则。

报价按原订单的**历史每人票价**与目标实例的当前每人票价核算：

```text
模拟差额 =（目标每人票价 − 原订单历史每人票价）× 乘客人数
```

服务内部使用整数分。正数表示模拟补差，负数表示模拟退差。数据币种标识是 `BENCHMARK_DOLLARS`，页面显示为“模拟元”，不代表人民币换算或真实付款授权。礼品卡有源余额，办理时更新本地余额；信用卡只记录模拟支付历史与账本，不虚构余额或额度。

## 2. 数据、时钟与来源

初始化只读取以下固定公开快照，不执行上游代码，不读取任务答案或 `review-only`：

| 内容 | 本地原件 | 固定 SHA256 |
|---|---|---|
| 模拟订单、用户、航班 | [db.json](../reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json) | `1af9fea6e03ca7ca15a22bb3fcaf3e351393e3fc9070b6777947da8996f7531b` |
| benchmark 执行政策 | [policy.md](../reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md) | `10dc0525421521208be39cee235bba84a16e2bcba9899eb93d92cd81d2f62fc4` |
| MIT 归属与许可 | [LICENSE](../reference/data-first-audit-20261114/tau/LICENSE) | `e67c5aa0074dfcaefd3c3a1aedb94cb539234aecd15d5a972574e3200e6252fe` |

上游是 Sierra Research 的 tau2-bench，固定提交为 `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`。[捕获清单](../evidence/data-first-audit-20261114/capture-manifest.json)保存原始 URL、字节数与摘要。[初始化代码](../src/support_workbench/airline/bootstrap.py)同时核对预设摘要、清单记录与提交号，不以浮动分支代替本地原件。新状态保留 MIT 原文。

源数据包含 500 个用户、2000 个订单、300 个航班，共 9000 个航班日期实例。它们是公开模拟业务事实，不是实际客户数据、实时余座或企业生产订单。新状态使用全新本地身份和随机令牌；源用户 ID 只作为模拟订单归属依据。

必须区分两个时钟：

- **业务场景时钟**固定为 `2024-05-15 15:00:00 EST`，用于判断源航班是否尚未起飞。演示日期也使用源快照中的 2024 年日期，不能填今天再假定会有结果。这不是政策生效日期；`effective_from/to` 未知。
- **报价期限时钟**使用当前 Unix 时间，默认有效期 300 秒。初始化发生在 2026 年，不会把报价有效期改成 2024 年，也不会把旧快照解释为当前航司政策。

## 3. 独立初始化与启动

在项目根目录运行。使用已有 `.venv-onyx` 解释器，只复用已准备的 Python 依赖，不加载旧业务配置、数据库或令牌：

```bash
cd /home/zry/workspace/Support-Workbench
./.venv-onyx/bin/python scripts/airline_web.py --help
```

选择一个未使用的新名字，初始化只建状态并退出：

```bash
./.venv-onyx/bin/python scripts/airline_web.py \
  --sqlite-reference --state runtime/airline-local-NEW --init
```

`--state` 只能是本项目 `runtime` 下直接一级的 `airline-*` 目录。干净副本尚无 `runtime` 时，`--init` 在来源核验后以 `0700` 创建它；已有父目录保持原权限，父目录符号链接或允许组/其他用户写入的父目录会被拒绝。初始化拒绝已存在状态目录、符号链接、路径穿越和项目外位置；失败留下的局部目录也不会被下一次初始化自动覆盖。需要干净演示时使用另一个新目录名。

新目录权限为 `0700`，以下文件为 `0600`：

| 文件 | 用途 |
|---|---|
| `airline.sqlite3` | 本实例订单、库存、方案、确认、幂等记录、模拟账本和审计。运行时可能出现同目录 SQLite WAL/SHM 辅助文件。 |
| `state.json` | 实例/workspace、来源版本、身份别名、公开演示订单提示及初始计数，不含原始访问令牌。 |
| `credentials.json` | 本实例五个身份的全新随机访问令牌，仅供本地连接页面。 |
| `LICENSE.tau2-bench` | 上游 MIT 原文。 |

初始化成功会输出路径、别名和初始计数，不输出令牌。用本地编辑器查看**这个新实例**的 `credentials.json`，将所选别名下的 `token` 填入页面；不要把令牌加入文档或验收日志。

启动前可以只读核验：

```bash
./.venv-onyx/bin/python scripts/airline_web.py \
  --sqlite-reference --state runtime/airline-local-NEW --check
```

`--check` 核对私有文件、状态标记、凭据结构和固定来源，并以 `mode=ro&immutable=1` 检查现有 SQLite 的完整性、必需表/迁移、workspace 内活动政策原文摘要、各账号的角色/有效状态及固定源 owner 映射。它不初始化 Repository、不迁移、不修复、不建缺失数据库，也不会新建 WAL/SHM。合法办理后的行程、余额与余座不要求等于初始快照。输出的 `seed_counts` 仍只是初始化计数，不代表进行了全部业务对象的逐项语义审计。

为避免不可变只读连接忽略尚未 checkpoint 的 WAL，发现非空 WAL/回滚 journal，或核对前后文件签名变化时，返回 `storage_state_busy`，要求空闲时重查，不当作数据库损坏。检查前正常停止该实例服务更可靠；`--check` 本身不停止服务、不删除日志、不创建缺失的 `runtime`。

实际启动需要显式独立端口。下例 `18195` 仅为命令示例，不保证空闲，实际演示以另行检查的端口为准：

```bash
./.venv-onyx/bin/python scripts/airline_web.py \
  --sqlite-reference --state runtime/airline-local-NEW --port 18195
```

入口只监听 `127.0.0.1`。它拒绝已保留的 `7896/7934/3037/3038/18180/18182/18186/18189/18190`，并实际绑定所选端口，将同一 socket 交给 Uvicorn；被占用时退出，不停止其他进程。`--init/--check` 不接受 `--port`，正常启动不接受隐式默认端口。

浏览器打开本次输出的地址即可。第一医疗项目与原技术支持工作台保持原状态，不向它们发送试验请求，不复用其凭据或状态。正常停止使用当前启动终端的 `Ctrl+C`；保留航空目录后，可用同一目录和空闲独立端口再次启动，不再添加 `--init`。

## 4. 五个本地身份

身份由令牌映射到服务端成员记录，角色与订单归属每次由业务服务检查。填写订单 ID、修改前端或伪造请求 JSON 都不能自行获得新身份。

| 凭据别名 | 角色 | 推荐演示订单 | 可执行操作 |
|---|---|---|---|
| `traveler-charge` | traveler | `0BMOWC` | 本人订单、建立/补充申请、查询/报价、确认本人方案、查凭据。 |
| `traveler-refund` | traveler | `00GMVN` | 同上，用于退差例。 |
| `traveler-basic` | traveler | `1KUOX2` | 同上，用于基础经济舱改日期拒绝例。 |
| `operator` | operator | 读取旅客提供的方案 ID | 检查订单/申请/方案、提交已确认方案、查凭据；不能代旅客建立需求、报价或确认。 |
| `viewer` | viewer | 无 | 当前仅可读会话身份，用于拒绝访问检查；没有订单、方案、凭据或政策读取权限。 |

三种 traveler 是三个不同源订单 owner 的本地身份，不是三种角色权限。其订单列表可能包含该 owner 的其他源订单；演示时选择表中明确订单。新 actor ID 每次初始化随机生成，别名仅用于本地找令牌。

浏览器令牌只保存在当前页面内存，刷新后重新连接。可以用两个标签页分别连接旅客和 operator；各标签页使用自己的身份。退出或切换身份会清除当前页面业务显示与提交键，不删除服务端持久申请或凭据。

## 5. 补差办理：`traveler-charge`

以下数值对应**新初始化且未办理过的快照**。同一实例已经办理后，应读取当前事实，不能把旧预期重复当成新交易。

1. 用 `traveler-charge` 连接，点“刷新订单”，选择 `0BMOWC`。核对原航线 MIA → LAX、2 名乘客、经济舱，原航班 `HAT250`，日期 `2024-05-17`，历史每人票价 159。
2. 填写变更需求，点“建立改签申请”。保存显示的申请 ID。此时申请修订为 1，订单尚未变更。
3. 目标日期填 `2024-05-16`，舱位选经济舱，点“查询可用航班”，选择 `HAT008`。源初始价为每人 180，初始余座 19；查询本身不占座。
4. 本人已登记付款方式选择 `gift_card_1617909`，点“核算变更方案”。预期差额是 `(180−159)×2 = +42.00` 模拟元。核对原/目标行程、人数、付款方式、政策证据、有效期和方案摘要。
5. 保存方案 ID，勾选旅客确认声明，再点“旅客明确确认方案”。此时只保存确认，订单、余座和礼品卡余额仍未修改。
6. 在 operator 标签页输入方案 ID，点“读取方案”。核对同一方案为旅客已确认；勾选办理声明，点“办理人员提交”。
7. 成功后保存 receipt ID，点“核对办理结果”。旅客重新读取订单可见目标行程；该方案查询返回唯一已办理凭据。

初始礼品卡余额为 272，成功后应为 230；原航班经济舱释放 2 个座位，目标 `HAT008@2024-05-16` 经济舱扣减 2 个座位。库存、礼品卡与账本净变化由[业务测试](../tests/test_airline_business.py)核对；页面没有库存管理后台或完整账本浏览器。

## 6. 退差办理与拒绝分支

### 6.1 `traveler-refund`：同航班号改日期退差

按上一节相同流程选择 `00GMVN`，原 SFO → SEA、1 人、商务舱，`HAT204@2024-05-21`，历史价 900。目标选 `2024-05-16`、商务舱、`HAT204`，付款方式 `credit_card_3029145`。目标价 257，预期差额 `−643.00` 模拟元。

旅客确认后由 operator 提交。相同航班号的不同日期是不同库存实例。办理更新本地订单、支付历史与模拟账本，并调整两个日期的余座；信用卡 profile 不会产生人为设置的“退款余额”。没有连接支付网关，凭据不表示现实信用卡退款完成。

### 6.2 `traveler-basic`：基础经济舱改日期拒绝

连接 `traveler-basic`，选择 `1KUOX2`，原 MSP → MCO、1 人、基础经济舱，`HAT036@2024-05-22`。建立申请后，查询 `2024-05-16`、经济舱，选择 `HAT036`，填写本人登记的 `credit_card_1697462` 并尝试核算。

预期返回 `policy_denied`，不生成可办理方案，不修改订单、余座或模拟资金。**查到有座航班不等于原订单具备变更资格**；资格仍由报价和提交服务核验。

### 6.3 缺条件、范围外与身份拒绝

- 已建立申请但不填目标日期，查询返回 `needs_info` 和缺少的 `target_date`，不会猜测目标日期或从开发答案选择航班。当前这是查询结果，不是已接入的模型追问或图状态。
- 点“保存补充”会增加申请修订并清除当前方案指针；后续需要重新报价和确认。只在输入框修改尚未保存的文本，不会自动修改服务端修订。
- 用其他 traveler 的令牌读取不属于自己的申请、方案或凭据会被拒绝；不存在对象与不属于本人对象使用同类安全错误，避免泄露归属。
- operator 不能代确认；traveler 不能执行最终提交。限制在 HTTP/Service 层生效，不只依赖按钮禁用。

## 7. 方案、确认与办理的分工

| 阶段 | 服务端保存的事实 | 是否改变订单/库存/模拟资金 |
|---|---|---|
| 建立/补充申请 | 申请 ID、owner、需求文本与 revision。 | 否。 |
| 核算方案 | 不可变 proposal、SHA256 digest、有效期、读版本及原文证据。 | 否。 |
| 旅客确认 | 可信 traveler、同一 quote ID 与 digest 的确认记录。 | 否。 |
| operator 提交 | 锁后重验，原子更新订单、库存、模拟支付/账本、凭据和幂等记录。 | 成功提交后才改变。 |
| 查询凭据 | 已提交的唯一持久结果，或查询时尚无凭据。 | 否。 |

确认绑定完整行程、人数、历史价与目标价、差额、付款方式、政策版本、申请修订和事实版本。需求文本里写“我同意”“confirmed=true”，模型输出已批准，或前端只勾复选框，都不能代替可信确认接口保存的记录。

提交会重新检查成员角色、旅客确认仍有效、当前申请指向同一方案、报价未过期、订单/政策/价格/库存/余额版本一致。条件变化必须重新报价并确认；operator 不能自行改成另一航班后沿用旧确认。

关键 HTTP 路径如下，详细字段见[合同](../src/support_workbench/airline/CONTRACT.md)：

| 请求 | 作用与权限 |
|---|---|
| `GET /session` | 核对当前可信身份。 |
| `GET /reservations`、`GET /reservations/{id}` | traveler 本人订单；operator 可读业务订单。 |
| `POST /requests`、`POST /requests/{id}/supplements` | traveler 建立/补充本人申请。 |
| `POST /requests/{id}/flights` | traveler/operator 按当前订单固定端点查询。 |
| `POST /requests/{id}/quotes` | traveler 生成本人方案。 |
| `GET /requests/{id}`、`GET /quotes/{id}` | traveler 本人或 operator 读取持久对象。 |
| `POST /quotes/{id}/confirm` | traveler 确认同一 digest。 |
| `POST /quotes/{id}/submit` | operator 提交 digest 与幂等键。 |
| `GET /quotes/{id}/receipt`、`GET /receipts/{id}` | traveler 本人或 operator 查询办理结果。 |
| `GET /policy` | traveler/operator 读取固定版本政策片段。 |

初始化、成员管理、Repository 原始写入与故障注入不暴露为 HTTP 路由或模型工具。

## 8. 失败、刷新与恢复

刷新或重启后，先重新连接同一实例的身份，再使用已保存的申请 ID“恢复申请”，或用方案 ID“读取方案”。这些操作读取持久状态，不重新执行交易。缺少对应 ID 时，目前没有通用申请搜索/操作员队列页。

| 现象/错误 | 当前正确操作 |
|---|---|
| `needs_info` / 查询为空 | 补全日期，或调整允许的日期/舱位并重新查询。无候选不表示已办理。 |
| `stale_revision` | 恢复最新申请，按最新修订补充或报价。 |
| `stale_quote`、`quote_expired`、`digest_mismatch` | 重新读取事实，生成新方案，旅客重新确认。旧方案卡不代表仍可提交。 |
| `insufficient_seats`、`insufficient_funds`、`invalid_payment` | 重新查候选或选择本人允许的登记付款方式，再核价；页面不能覆盖服务端判断。 |
| `policy_denied`、`unsupported_itinerary`、`unsupported_cabin` | 当前操作拒绝，不通过改前端字段绕过范围。 |
| `confirmation_required` | 请该订单所属 traveler 明确确认当前方案，operator 不能代办确认。 |
| 提交超时、断线、`storage_unavailable` 或 `operation_outcome_unavailable` | 保留方案 ID，先点“核对办理结果”；必要时重连后按方案 ID 查询，不立即新建申请或盲目重复提交。 |
| 启动/`--check` 返回 `storage_state_busy` | 状态正有未合并 WAL 或检查期间变化；正常停止该实例服务、等待当前操作结束后重查，不删除 WAL 来强行通过。 |
| 已有 `committed` 凭据 / `already_committed` | 使用既有凭据核对结果，不把错误当成需要再执行一次交易。 |
| `idempotency_conflict` | 已用提交键对应其他内容，核对原结果；不要用换键方式尝试绕过。 |

`pending` 只表示本次查询时尚无已提交凭据，不能单独证明先前请求从未执行。连接或存储状态不能确认时，等待服务恢复后重查；持续无法确认则停止提交并检查本实例状态。

同一页面对同一方案复用内存中的提交键。提交结果未知时，页面禁用再次办理，保留结果核对入口；刷新会丢失页面内存中的提交键，因此恢复应优先查询凭据。后端支持**同一授权 actor、同一键、同一 quote/digest**重放原凭据，即使报价后来过期也不产生第二次效果；不同键也不能再次提交已经办理的方案。这是服务端约束，不依靠页面记忆。

提交前五个测试故障点验证整笔回滚；`after_commit` 测试模拟“已经成功提交但响应丢失”，通过持久凭据恢复。它们是可信构造参数注入的测试，不是网页可触发的故障接口。

## 9. 存储、并发与当前验证边界

| 项目 | 当前实现与证据 | 尚不能据此声称 |
|---|---|---|
| SQLite 本地参考 | 独立文件；写事务 `BEGIN IMMEDIATE`；版本 CAS、唯一幂等键与全事务回滚。测试覆盖同键并发和两个订单竞争最后余座。 | 细粒度并行写入、高吞吐或 PostgreSQL 行为等价。SQLite 会串行化文件写入。 |
| PostgreSQL 适配 | [Repository](../src/support_workbench/airline/repository.py)和[迁移](../migrations/airline_001.sql)已提供；显式 DSN、新 `airline_*` schema、workspace advisory 写锁、写事务读行锁与 CAS。 | 当前环境没有完成真实 PG 服务验收；驱动存在、SQL 文件存在或 SQLite 通过都不能替代 PG 测试。 |
| 本地事务 | 订单、旧/新库存、礼品卡、模拟账本、receipt、确认/方案状态与幂等记录共同提交。 | 跨真实航司和支付服务的分布式事务、扣款、退款到账。 |
| 恢复 | 已有持久申请/修订/方案、确认、receipt；Repository 重开后可查已提交结果。 | 航空 Worker 接管、LangGraph checkpoint/resume、多机故障转移。当前启动器是独立 HTTP 进程。 |
| 可观测性 | 提案创建、旅客确认、办理提交的结构化审计；HTTP 响应关联 ID；安全错误码。 | 已有航空端到端模型轨迹、生产监控、性能 SLO 或日志看板。 |
| 权限 | 服务端令牌映射、workspace 成员、角色、owner、严格输入与独立状态。 | 已完成航空模型工具网关或容器/系统级沙箱。 |

源数据没有总容量或信用卡信用额度字段，当前实现不补造它们。库存测试验证已给定 `available_seats` 的净变化与不超售，不宣称恢复了真实航司全部容量约束。

本阶段统一复测 **79 项 unittest 全部通过：45 项业务、6 项 HTTP/页面资源、14 项受限工具、14 项初始化/健康检查**。见[业务测试](../tests/test_airline_business.py)、[接口测试](../tests/test_airline_api.py)、[工具测试](../tests/test_airline_tools.py)与[初始化测试](../tests/test_airline_bootstrap.py)。测试使用独立临时状态和进程内 HTTP，不调用模型，不启动长期服务。可统一或分别重放：

```bash
PYTHONPATH=src ./.venv-onyx/bin/python -m unittest discover -s tests -p 'test_airline_*.py' -v
./.venv-onyx/bin/python -m unittest discover -s tests -p 'test_airline_business.py' -v
./.venv-onyx/bin/python -m unittest discover -s tests -p 'test_airline_api.py' -v
```

这 79 项不是 79 条独立业务数据或未见金标；现有业务开发候选仍为 AI 起草、`human_pending`。实际 Chromium 点击、提交、进程重启与持久事实核对见[A1 实现记录](AIRLINE_A1_IMPLEMENTATION.md)；单元测试本身不能证明浏览器演示通过。

[初始化与健康检查回归](../tests/test_airline_bootstrap.py)另行覆盖干净父目录、拒覆盖、伪 SQLite/缺表/政策/成员映射拒绝、只读文件不变、非空 WAL 拒绝，以及活动端口拒绝与关闭后复用。全部状态在临时项目根下；端口测试只使用短暂的本机空闲端口监听替身，没有启动 HTTP 服务。可以单独执行：

```bash
./.venv-onyx/bin/python -m unittest discover -s tests -p 'test_airline_bootstrap.py' -v
```

## 10. 与保险顾问参考代码的对应

| 课程参考 | 已采用的边界/组织方式 | 航空 A1 当前状态 |
|---|---|---|
| [agents/tools.py](../reference/course-reuse-20261113/upstream/agent-service/app/agents/tools.py)：`@tool → Service → Repository` | 业务服务与底层存储分层，接口返回结构化事实。 | HTTP 与独立 `AirlineTools` 门面调用同一套 `AirlineService/Repository`；尚未注册到模型运行时，业务不会由模型直接写库。 |
| [insurance_advisor.py](../reference/course-reuse-20261113/upstream/agent-service/app/agents/insurance_advisor.py)：`create_agent(model, tools, checkpointer=True)` | 后续单 Agent 可调用领域查询/报价，并消费反馈再次决策。 | A1 没有初始化模型或调用 `create_agent`。人工页面流程和 79 项测试不能作为该 Agent 循环的完成证据。 |
| [agents/orchestrator.py](../reference/course-reuse-20261113/upstream/agent-service/app/agents/orchestrator.py)：图节点、路由、人工分支 | 明确状态转换和人工交接位置。 | 本阶段只有业务申请、报价、确认和办理状态。课程 `human_handoff_node` 的固定回复不等于已实现授权办理；航空使用独立 operator 提交接口。 |
| [infra/checkpointer.py](../reference/course-reuse-20261113/upstream/agent-service/app/infra/checkpointer.py)：独立 PG saver 生命周期 | 图状态与业务状态分别持久化。 | 当前恢复依赖业务表和凭据，不是图 checkpoint。课程 saver 没有在本实例中启动，checkpoint 不能代替确认或交易账本。 |
| [Day11 教程](../reference/course-reuse-20261113/notes/day11/Day11.优化保险顾问Agent.md)：state/context、方案、interrupt/resume | 待确认交互与可信上下文分离。 | 当前由可信 HTTP 身份、request revision、quote digest 和确认记录实现业务边界；没有原生 `interrupt/Command(resume)`。 |

政策父子块与 BM25 仍是[独立离线 RAG 实验](AIRLINE_RAG_ITERATION_V1.md)，尚未接入航空页面。当前 `GET /policy` 与方案引用返回从固定原文中验证过的指定片段，带政策版本、SHA、证据 ID 与原文偏移；不能写成已经运行 query-driven RAG、向量检索或重排。

后续 Agent/RAG 适配继续调用这套业务服务，宿主保留身份、修订、预算、确认和提交控制；课程配置、模型密钥、端口、历史会话与数据库不会随参考代码迁入本实例。[架构路线](AIRLINE_ARCHITECTURE.md)与[首版范围](AIRLINE_PROJECT_SCOPE.md)分别记录后续建设和范围，完成状态以相应实现与验证记录为准。
