# 美国历史航班参考样本

`bts-mia-lax-2024-05-16.json` 来自美国交通统计局（BTS）的 Reporting Carrier On-Time Performance。筛选起飞日期 2024-05-16、出发机场 MIA、目的机场 LAX，保留当月原始 CSV 中符合条件的全部 11 条记录，包括取消航班。覆盖范围限于这张报表的报告承运人。机场时间使用当地时区。跨日到达保留实际日期；取消航班的实际起降时间为空。[官方字段说明](https://www.transtats.bts.gov/Fields.asp?gnoyr_VQ=FGJ) · [原始月报 ZIP，约 31 MB](https://transtats.bts.gov/PREZIP/On_Time_Reporting_Carrier_On_Time_Performance_1987_present_2024_5.zip)

在 PostgreSQL 工作台发“这些航班是真实的吗？有没有历史航班的例子？”，可展开真实记录。例如 AA2837 计划于洛杉矶当地 5 月 16 日 22:54 到达，实际于 5 月 17 日 00:17 到达，晚 83 分钟。此表独立提供历史查阅；可供选航的 HAT 班表、票价、可用座位和订单余额均来自 τ²-Bench 模拟实例。

将月报下载到本机后，可重新筛选并逐字核验精简 JSON。脚本先验证归档 SHA-256，再核对时刻和延误字段。原始大文件无需放入项目。

```sh
.venv-airline-agent/bin/python scripts/airline_bts_history.py /path/to/2024-05.zip --check
```
