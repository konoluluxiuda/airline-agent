# 航空售后工作台与保险顾问的业务对照

截至 2026 年 11 月 29 日。保险顾问最值得借鉴的是**从用户的目标出发寻找候选**。客户只知道想保什么、预算多少，也能开始咨询。航空工作台现已把这一点用于普通航班查询和已有客票的改签咨询。旅客可先报行程和预算，再查候选、调整条件、决定是否办理。[网页操作示例](AIRLINE_POSTGRES_USER_MANUAL.md#按行程和预算选航)[保险候选筛选源码][products] · [航空备选航班源码][alternatives] · [航空退款网页实测][refund]

## 保险项目的业务做到哪一步

| 用户要做的事 | 本地资料可以核实的内容 |
|---|---|
| 按需求找保险 | 初始化 SQL 写入 12 款产品，覆盖医疗、重疾、寿险和意外险。顾问工具按险种、上架状态和产品最低保费上限筛选，再让模型读取指定产品的条款。这个价格字段可以初筛产品，个人最终保费还需要试算。[种子数据][seed] · [候选查询][products] · [顾问注册的两个工具][advisor] |
| 比较保障、组合方案 | Day06 用画像、总预算、分险种预算和推荐理由组织方案。Day11 演示保存前中断、用户批准后恢复、历史引用回读。所附顾问源码注册了查候选和查条款，聊天服务的输入为新消息；因此保存方案和批准恢复在此次核查中按教程设计记录。[方案教程][plans] · [确认教程][day11] · [聊天服务][chat] |
| 投保、查保单和理赔 | 配套业务接口定义保费试算、保单、理赔记录、指引和申请表。文档将费率适配器标为教学 mock。所附投保页面允许跳过中间步骤，点击支付调用“标记方案项已投保”；接口约定由此生成教学保单。顾问图的理赔节点返回“尚未完成”，转人工节点返回提示。资料支持描述教学商城流程；本次核查未运行保险服务，也没有对接保险公司或真实支付的记录。[保险业务接口][insurance-api] · [投保页面][application] · [顾问图][graph] |
| 追问、切换话题、查历史 | 顾问图将上一轮工作流及上次回复提供给意图识别。完整问候、致谢和告别走固定回复，一般闲聊子图最多连续生成两轮，再引导回业务。顾问前端有会话列表、切换和历史读取，聊天服务实现 SSE 文本输出。[意图识别][router] · [闲聊子图][chitchat] · [会话页面][threads] · [聊天服务][chat] |
| 解释具体产品的条款 | 课程实现将检索范围限定为产品 ID，用 Milvus 稠密与稀疏向量查子块，配置模型重排，再从 PostgreSQL 回读父块。该设计依赖已导入的产品条款、可用的嵌入与重排服务；本地静态源码可以核实检索逻辑，无法据此评定回答准确率。[索引配置][index] · [检索实现][retriever] |

## 从对照发现的问题及处理结果

1. **改造前缺少按条件选航的入口。** 原退改分析接收目标日期、航班、舱位和取消原因。遇到目标不可用等情况，可以查同日同航线的备选，按差额排序，最多返回三班。旅客说“16 日下午三点或更早起飞，两位都要有座，先找经济舱最便宜的”时，现在先按人数、时刻和预算筛选再排序。对已有票分别核算新票总价和补退差，对其他航线可以单查班表。[航空意图字段][intent] · [现有备选工具][alternatives]
2. **让连续追问围绕同一笔订单。** 航空已有票规咨询历史、同一订单退改补条件、售后申请和办理凭据。更接近顾问业务的验收是“先看最省钱的 → 这班能退吗 → 那就改下午那班 → 先别提交”。每一轮都要能指明“这班”对应哪个候选、沿用了哪条限制、旅客有没有明确确认。当前支持引用最新列表中的序号、解释两个候选的价差、调整预算后重排及区分原票退款。跨订单时重新确定查询对象。[保险会话实现][threads] · [航空手册][manual]
3. **把一般票规和本单报价一起解释清楚。** 保险按具体产品选条款。航空已有公开规章的原页、模拟费率表的跨页证据和订单报价。旅客问“表里写 10%，为什么我的卡只补 42？”时，需要说清两项数字的来源和适用范围，分别指出 PDF 页码和本单报价的计算依据。已有改签方案时，可以直接追问差额的计算，按方案的两份每人票价、人数和政策依据回答；更复杂的票规适用问题仍需逐条验证。[航空票规对照][pdf] · [订单核价与手册][manual]
4. **验证陌生人能否一次办成。** 冻结的中文退改集含 4 个订单组、8 个会话和 11 条消息。两类已暴露问题的真实模型回归能证明修复了对应输入，整组真实对照与人工裁定仍待完成。可由一位未参与开发的人独立给出措辞，在测试前冻结期望的动作、金额、引用和停止位置，分别记下“查到正确结果”和“无需提示即可完成”，保留固定工具及固定 RAG 对照。[评测范围][eval]

一个能直接落到数据上的选航场景是订单 `0BMOWC` 的两名经济舱旅客，原票每人 159 模拟元。核对 2024 年 5 月 16 日 MIA → LAX 的固定快照，以源字段 `scheduled_departure_time_est` 计时，限制**最晚 15:00 起飞**，可选的有 HAT008（11:00、每人 180，整单补 42）、HAT232（13:00、每人 173，整单补 28）和 HAT019（15:00、每人 147，整单退 24）。HAT189 虽在 09:00 起飞，经济舱余座为 0。HAT200 每人只要 111，却在 17:00 起飞。这一组原始快照数据已用于网页验收，预算从补差改成总价后会得到不同的候选。[原始航班与订单快照][snapshot]

航空项目已有值得保留的业务深度。真实 DeepSeek 参与的网页回放验证了缺日期补问、退改比较、旅客确认、管理人员提交以及双方读回同一退款凭据；办理后的余额由 299 增至 1199 模拟元。航司取消通知或复杂支付等超出自动资格判定的情况，可以进入持久人工待办。扩展选航时，可以继续让模型理解偏好、选择只读工具，由订单服务计算余座和金额，由旅客确认具体方案。实际航变调度则需要带时间和来源的事件、有效库存及相应票规。[退款实测][refund] · [人工核验][review] · [现有数据边界][scope]

[seed]: ../reference/framework-review-20261113/source/deploy/postgres/init/01-init-biz-schema.sql#L170
[products]: ../reference/course-reuse-20261113/upstream/agent-service/app/modules/product/repository.py#L33
[advisor]: ../reference/course-reuse-20261113/upstream/agent-service/app/agents/insurance_advisor.py#L30
[plans]: <../reference/course-download-review-20261113/documents/Day06. 保险顾问Agent.md>
[day11]: ../reference/course-reuse-20261113/notes/day11/Day11.优化保险顾问Agent.md
[chat]: ../reference/course-reuse-20261113/upstream/agent-service/app/modules/chat/service.py#L18
[insurance-api]: <../AI Native应用开发-LangChain和LangGraph项目实战/保险业务接口文档.md>
[application]: ../reference/course-reuse-20261113/upstream/frontend/src/ApplicationPage.tsx#L40
[graph]: ../reference/course-reuse-20261113/upstream/agent-service/app/agents/orchestrator.py#L66
[router]: ../reference/course-reuse-20261113/upstream/agent-service/app/agents/intent_router.py#L38
[chitchat]: ../reference/course-reuse-20261113/upstream/agent-service/app/agents/chitchat.py#L30
[threads]: ../reference/course-reuse-20261113/upstream/frontend/src/AdvisorPage.tsx#L70
[index]: ../reference/course-reuse-20261113/upstream/agent-service/app/rag/__init__.py#L8
[retriever]: ../reference/course-reuse-20261113/upstream/agent-service/app/rag/retriever.py#L28
[intent]: ../scripts/airline_aftersales_raw_intent.py#L23
[alternatives]: ../scripts/airline_aftersales_agent.py#L65
[manual]: AIRLINE_POSTGRES_USER_MANUAL.md
[pdf]: AIRLINE_PDF_FOOTNOTE_EVALUATION.md
[eval]: AIRLINE_INTERVIEW_DELIVERY.md#人工复核与待验项
[refund]: ../evidence/airline-postgres-human-browser-20261127-confirmed/report.json
[review]: AIRLINE_MANUAL_REVIEW.md
[scope]: AIRLINE_AFTERSALES_ROADMAP.md#第二阶段-改签与取消退款比较
[snapshot]: ../reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json
