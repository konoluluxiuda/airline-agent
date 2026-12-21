# 旧版本官方资料候选：001/002/003

2026-11-07。已固定并校验 10 份官方文件，生成含原四章节加五片段的九条资料候选。**尚未接入演示库或默认启动器，当前工作台仍使用 corpus-v1。** 原始十题、评分草案及人工待审状态保留；新增资料不自动变成合格答案题。

## 来源与可支持的范围

| 题目/资料 | 固定上游来源 | 已补内容与剩余限制 |
|---|---|---|
| 001，可选上传 0.115.6 | [request-files](https://github.com/fastapi/fastapi/blob/bb8c2a64981d3e806575a445115f29eddf014c77/docs/en/docs/tutorial/request-files.md) | Optional File Upload 及完整 Python 示例；说明省略文件与默认 None，不单独证明空字符串报错根因，也不把后来的修复当旧版事实。 |
| 002，后台任务 0.110.0 | [background-tasks](https://github.com/fastapi/fastapi/blob/e40747f10ae911910e9cb9a9684576f3b21304c9/docs/en/docs/tutorial/background-tasks.md)、[async](https://github.com/fastapi/fastapi/blob/e40747f10ae911910e9cb9a9684576f3b21304c9/docs/en/docs/async.md) | 任务函数、重计算限制、直接调用 utility 与框架管理函数的区别；实际后台派发依赖、I/O/CPU 内容及完整环境仍需核实。 |
| 003，中间件顺序 | [0.123.2 middleware](https://github.com/fastapi/fastapi/blob/3c54a8f07b70cdd40e3d81ea319e9fcccd2481d2/docs/en/docs/tutorial/middleware.md) | 多层中间件最后加入者在最外层。原题版本/注册顺序/预检和 401 响应头未知，仍需澄清，不据此确定根因。 |

0.110.0 的 [pyproject](https://github.com/fastapi/fastapi/blob/e40747f10ae911910e9cb9a9684576f3b21304c9/pyproject.toml) 声明 Starlette 范围 `>=0.36.3,<0.37.0`；它不是用户实际安装版本。[FastAPI BackgroundTasks 包装源码](https://github.com/fastapi/fastapi/blob/e40747f10ae911910e9cb9a9684576f3b21304c9/fastapi/background.py) 与依赖文件只作审计参考，未注入问答资料来冒充运行依赖已确认。

两个旧标签通过 GitHub GET 解析到固定 commit，参考文件同时核对 Git blob SHA1 与 SHA256。旧标签各保留 MIT LICENSE；0.123.2 沿用原固定许可文件。原社区讨论全文没有复制。来源清单与抓取元数据在 [version-source-capture](../evidence/version-source-capture/manifest.json)，实际文件在 [fastapi-versioned](../reference/fastapi-versioned/)。没有执行下载的 Python 文件。

## 候选数据与时间规则

[versioned-corpus-candidate-v1.json](../data/versioned-corpus-candidate-v1.json) 标记 `candidate_not_active_not_human_approved`，`active_in_workbench=false`。五个新增片段分别是 0.115.6 可选上传、0.110.0 任务函数/技术与重任务限制/utility 调用、0.123.2 中间件顺序。原四条记录逐字段保留。

现代 `{* ... *}` 与旧 `{! ... !}` 引用均展开为完整、已固定的代码文本；旧引用原有代码围栏保留。只接受捕获清单里的 docs_src，拒绝越界和未固定引用。每片段低于工具 6,000 字符投影上限，记录原文行范围、源码摘要、许可摘要和变换方式。

新记录分开标注来源 release/commit、适用版本、观察时间及回顾式支持知识时间。适用版本只取该来源标签，不把 0.123.2 文档改成 0.115.6，也不把当前抓取资料称为原事故发生时已经可用。当前查询仍只支持单一精确版本；这些元数据没有实现历史时点筛选、版本范围或 DEV-009 双版本比较。

[version-evidence-notes-v1.json](../data/version-evidence-notes-v1.json) 绑定候选/来源摘要，列出三题的资料边界与人工待办；全部 human_pending、得分为空。旧 corpus-v1 评分草案不能自动当作新候选配置的评分依据；新配置的动作/必要点和人工认可仍待形成。

## 实际核验

最终 [version-evidence-final](../evidence/version-evidence-final/version_data-tests.log) **9/9，2.166 秒**。包含来源/版本/摘要、两类 include、原数据保留、已有文件拒绝覆盖、只读重建核验，以及 SQLite/PostgreSQL 的精确版本、工作区、成员撤销、资料撤回与回读隔离。首次生成脚本有一处括号语法错误，未生成数据文件，已修正并保留 [记录](../evidence/version-source-capture/candidate-build-first.json)；两轮专项检查均通过，原始日志不覆盖。

两个存储均使用相同 reader、工作区和查询规则，在独立新数据库比较资料配置：

| 十条原始问题的非空结果 | 数量 | 哪些题 |
|---|---:|---|
| 当前 corpus-v1 | 2/10 | 007、008 |
| 未启用的九条候选资料 | 4/10 | 001、002、007、008 |

原始结果：[SQLite](../evidence/version-evidence-final/retrieval-sqlite.json)、[PostgreSQL](../evidence/version-evidence-final/retrieval-postgres.json)。上述两组均为当前查询源码的隔离核验，未向已有宿主演示发送请求或补记其新行为。007/008 的正文摘要保持不变；003 的 unknown 查询仍为空，给定 0.123.2 后才可检索新增顺序段。新资料没有使 unknown/latest/0.135.1/双版本字符串回退到其他版本。

**这是两种资料配置的检索可行性，不是固定 RAG 与 Agent 效果对照。** 非空不等于相关性、完整语义支撑或能直接回答；没有 Recall@K、MRR、模型评分或新增人工通过数。001/002 仍有上表的根因证据缺口。

```sh
cd /home/zry/workspace/Support-Workbench
# 只读重建核对候选文件；不启动服务、联网或运行模型。
env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
 .venv-onyx/bin/python scripts/build_version_candidates.py \
 --check data/versioned-corpus-candidate-v1.json
# 全新证据目录；使用独立禁网、无端口的 512 MiB PostgreSQL，结束清理。
sh scripts/run_version_evidence_probe.sh evidence/version-evidence-NEW
```

若需要另建候选文件，用 `--output data/NEW.json`，已存在路径拒绝覆盖。接入前仍需决定新资料配置的动作/评分草案并人工审核；采用时固定 RAG 与 Agent 必须共用同一配置。现有演示/默认启动器/镜像未切换，也未实现资料配置选择界面。

本轮未修改业务源码、网页、索引 schema 或运行镜像，没有安装依赖或重跑性能。临时 PostgreSQL、卷和凭据已清理；第一项目和已有 18182/18186 保留。真实模型调用 0、模型费用 0，无远程提交/推送/发布。后续真实模型适配与预算仍须按独立授权落实。
