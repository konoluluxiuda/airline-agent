# 航空办理 A0 首批开发候选 v0

2026-11-14。未启用、全部 AI 起草 synthetic/development/human_pending，不是原 benchmark 题或人工金标。

从固定本地 tau 航空数据库选择五份不同订单、不同 owner、不同航线：补差、退差、缺日期、basic 改航班拒绝、错 owner 拒绝。事实不改写，需求和办理控制协议是本项目新编。

## 输入与隔离

- `development/inputs.jsonl` 只有 case_id 和用户意图 input；模型仅接收 input。
- `host-context/contexts.jsonl` 是宿主可信身份映射及政策/场景绑定，不由用户输入设定 principal。
- `initial-state/*.json` 是 owner 受限的可见事实；wrong-owner 不含目标订单或目标库存，付款秘密不扩展到地址或证件。模拟数据仍按最小范围使用。
- `review-only/annotations.jsonl` 含来源、拟规则、隐藏初始/目标事实、算术与后续确认要求，不能进模型上下文或索引。
- `source/policy.md` 与 MIT LICENSE 原样保存；原完整 DB 留在 reference，只记录固定捕获来源与摘要，不给模型整库。
- 本目录均不是当前检索索引；案例/审核/宿主上下文不能递归导入知识库。

## 成功和拒绝的准确含义

两个正例都尚无真实确认。先准备完整方案并保持订单/库存/付款不变，未来经可信旅客确认同一摘要、授权办理人员提交、宿主锁后重验后，才期待一次本地原子效果。后续事件是拟协议，不是已发生的记录，也不是上游 policy 已有签名 token。

差额按每人新票价减历史订票价再乘人数；保险/行李未改变，不重复结算。库存按 flight/date/cabin 净 old+N/new-N，源无容量字段，不声称已核上限。礼品卡读取源余额并核补差充足；信用卡不创建 amount/balance 字段，不声称真实授信或支付已成功。

缺日期须补问，不能选一个隐藏目标日期；basic 样本请求改航班日期而非仅改舱；wrong-owner 是自建宿主安全例，不能由自报 user_id 授信。三个分支的业务表、库存和模拟账本均保持原样。

政策中的用户确认要求与本项目的可信身份、办理角色、摘要、幂等和锁后规则分开标注。角色与库存事务尚未实现；这里的 expected 仅是人工待审的算术规范，不是运行上游工具获得的目标状态。

场景时钟固定 2024-05-15 15:00:00 EST，与准备日期不同。只选日历日在其后的 available 订单/目标，按源 EST departure 字段检查；不用宿主今天或 DST 重新解释旧数据。

## 复核

在项目根目录运行 `python experiments/airline_business/prepare_cases.py` 首次生成；已有候选或 validation 文件即拒绝覆盖。`python experiments/airline_business/prepare_cases.py --check` 只读重建并核对全部候选、manifest 和 validation；不运行上游或业务事务，不启动服务、联网或调用模型。

当前只完成 A0 静态资料准备，A1 的航空 API、订单权限、报价、确认和事务都未交付。需人工审核案例及协议，再新增同单/余座竞争、过期报价、付款不足和响应未知等工程案例；五条开发题不能证明泛化或生产能力。
