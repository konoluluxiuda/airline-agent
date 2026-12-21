# PostgreSQL PDF 候选审核与发布

解析 Worker 将已登记民航局 PDF 的解析结果写入任务自己的候选目录。办理人员在中文 PostgreSQL 实例的管理接口预览条款、读取原件并提交审核。审核通过后要再执行一次发布。发布生成同一资料的解析修订，例如 `2021-03-r-<运行ID>`，原件、来源和规章发布日期沿用 2021 年 3 月的原始资料。

新咨询按活动修订检索。已保存的咨询保留原版号和页码，原旅客可在原会话回读原件。解析修订和发布决定均独立于订单的金额、资格、库存及结算。当前入口用于已登记的 `caac-passenger-service / 2021-03`。

## 手动验收

先按 [中文 PostgreSQL PDF 入口](AIRLINE_POSTGRES_PDF.md#启动方式) 启动航空专用实例，并按 [解析队列手册](AIRLINE_POSTGRES_PDF_JOBS.md#本地命令) 创建一个完成的候选。可以用已登记的 MinerU 产物验收发布链路。

```sh
export AIRLINE_PDF_STATE=runtime/airline-a12-pdf-local
export AIRLINE_PDF_PORT=18240
export PYTHONPATH=src:tools/airline-a11-postgres16/python

.venv-airline-agent/bin/python scripts/airline_postgres_pdf_jobs.py \
  enqueue --state "$AIRLINE_PDF_STATE" --job-key caac-release-check --middle-json

.venv-airline-agent/bin/python scripts/airline_postgres_pdf_jobs.py \
  worker --state "$AIRLINE_PDF_STATE" --once
```

可以用以下终端函数在本地调用管理接口。令牌取自该实例的 `credentials.json`，放入请求头。打印的是响应内容。

```sh
pdf_admin() {
  .venv-airline-agent/bin/python - "$AIRLINE_PDF_STATE" "$AIRLINE_PDF_PORT" "$@" <<'PY'
from http.client import HTTPConnection
from pathlib import Path
import json
import sys

state, port, method, path, *payload = sys.argv[1:]
credentials = json.loads((Path(state) / "credentials.json").read_bytes())
token = credentials["accounts"]["operator"]["token"]
connection = HTTPConnection("127.0.0.1", int(port), timeout=15)
try:
    connection.request(method, path, payload[0] if payload else None,
                       {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    response = connection.getresponse()
    sys.stdout.buffer.write(response.read())
    raise SystemExit(0 if response.status == 200 else 1)
finally:
    connection.close()
PY
}
```

1. 发布前用旅客身份发送「自愿改签和非自愿改签有什么区别？」。保存会话，查看民航局文件第 6、7 页。新实例的引用版本为 `2021-03`。
2. 查询 `pdf_admin GET /pdf-catalog`，记录 `active` 中 `caac-passenger-service` 的当前值。查询 `pdf_admin GET /pdf-candidates/caac-release-check/preview`，记录 `manifest_sha256`，核对条款、块和物理页号。用 `pdf_admin GET /pdf-candidates/caac-release-check/original > candidate-original.pdf` 保存用于对照的原件。
3. 提交审核。把下面 `ACTIVE_VERSION` 和 `CANDIDATE_SHA` 替换成上一步读到的值。审批通过后，可以在旅客对话重新发问一次，引用仍来自原活动修订。审核不通过时使用 `rejected` 并填写实际原因。

   ```sh
   pdf_admin POST /pdf-candidates/caac-release-check/review \
     '{"manifest_sha256":"CANDIDATE_SHA","decision":"approved","note":"已核对第二十二至二十七条及原件第6、7页","expected_active_version":"ACTIVE_VERSION"}'
   ```

4. 发布同一摘要，响应中的 `publication.version` 是新解析修订。再次发送票规问题时会用该修订，原会话的旧引用仍可打开。重复发送相同发布请求会读回同一次发布。

   ```sh
   pdf_admin POST /pdf-candidates/caac-release-check/publish \
     '{"manifest_sha256":"CANDIDATE_SHA"}'
   ```

5. 用另一个旅客身份尝试打开原会话和原引用，确认访问被拒绝。旅客和只读账号也无权预览候选、审核或发布。

## 提交边界

审核固定绑定任务、候选 manifest 摘要和当时的活动修订。相同审核可读回，已提交的审核意见保持历史记录。待处理、派发结果未知或失败的任务无法进入审核。发布要求明确的通过记录、当前有效的办理人员权限、仍匹配的活动修订，以及原件、manifest 和解析产物的完整校验。活动修订变化后，应按最新版本重新发起候选任务及审核。

发布先把经过核验的文件写入私有目录并同步落盘，再在 PostgreSQL 事务中写入发布记录。从记录提交起，新请求按新修订检索。事务提交前中断时，文件只有私有目录，查询仍使用原版本。重试会重新核验已落盘的文件，按原审批继续提交。原目录摘要、实例启动标记与既有引用保持原值。已下载的历史资料按其原版号读取。当前实例的文件需要和 PostgreSQL 发布记录成套保存，可发布版本总数沿用资料库上限。

## 本地回放

```sh
.venv-airline-agent/bin/python scripts/airline_postgres_pdf_publication_replay.py \
  --output evidence/airline-postgres-pdf-publication-local \
  --mineru /absolute/path/to/mineru-kit
```

使用 `--mineru` 时，待发布候选通过实际解析生成。省略该参数时，回放复用已登记的 MinerU 产物。两种回放都使用新数据库和临时本机端口 `18244`。

2026 年 11 月 26 日，实际 MinerU 解析、候选审核和受控发布的 PostgreSQL 联合回放 **24 项通过**。原件共 22 页，候选包含第 22 至 27 条。回放检查第 6、7 页原件，拒绝候选损坏、审批摘要错误、已拒绝候选和活动版本已变化的发布。预先放置的未提交目录不影响咨询。两个并发发布返回同一次切换，只有一条发布审计。新咨询无需重启即可引用新修订，API 和 PostgreSQL 重启后新旧原件均可按各自会话读回。订单、库存、付款和售后任务保持原值。[正式发布报告](../evidence/airline-postgres-pdf-publication-20261126-final/report.json)

文件隔离更新后的 PostgreSQL 解析队列回放 **18 项通过**，原咨询浏览器回放 **17 项通过**。解析隔离专项 **6 项通过**，航空全量回归 **667 项通过**。验收使用同一份已登记规章，真实模型请求和真实航司交易均为 **0**。[解析队列报告](../evidence/airline-postgres-pdf-jobs-20261126-filesystem/report.json) · [咨询浏览器报告](../evidence/airline-postgres-pdf-20261126-publication-regression/report.json)
