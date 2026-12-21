# 已解压的课程复用材料

2026-11-13（Asia/Shanghai）。**已从固定课程包选择性解压 82 个文件，合计 1,190,731 字节，约 1.14 MiB，存放在 `reference/course-reuse-20261113/`。** 这是一份可直接浏览和改造的材料目录，尚未集成到当前工作台；现有 Onyx 底座和应用行为没有改变。

入口：[目录说明](../reference/course-reuse-20261113/README.md) · [文件及摘要清单](../reference/course-reuse-20261113/manifest.json)

综合接入依据：[参考课程框架的接入方案与工程约束](FRAMEWORK_ADOPTION_PLAN.md)，统一说明采用顺序、宿主保留范围、六类要求、预算/恢复/数据对照及资源隔离。

## 值得复用的部分

以下路径均相对于上述复用目录。

| 优先级 | 文件 | 可复用内容及接入条件 |
|---|---|---|
| 优先 | `upstream/agent-service/app/agents/insurance_advisor.py`、`tools.py` | `create_agent` 和工具注册方式；需替换保险提示词和工具，接入现有 search_knowledge/read_evidence 及宿主预算网关。 |
| 优先 | `examples/day10/10.Agent-带工具调用的Graph.ipynb`、`11.Agent-预定义的工具调用Graph.ipynb` | 显式模型/工具反馈循环及 ToolNode/tools_condition 对照；用于运行时适配，不把预设例子当真实模型效果。 |
| 优先 | `upstream/agent-service/app/infra/checkpointer.py` | PG saver 与池生命周期参考；需独立配置、业务 run/revision 映射，不能用 checkpoint 代替派发账本或保证不重放。 |
| 优先 | `notes/day11/Day11.优化保险顾问Agent.md` | 中断、批准后恢复、引用进入 State 和历史恢复的教程；需处理示例排版、模块命名和当前快照缺少的方案模块。 |
| 后续 UI | `upstream/frontend/src/MarkdownMessage.tsx`、`additionalInfo.ts`、`AdvisorPage.tsx` | Markdown、来源引用、会话和确认界面；需改为技术支持字段、可信授权和实际事件协议，链接还需校验允许的协议。 |
| 后续传输 | `upstream/frontend/src/api.ts` | fetch/SSE 事件解析及 API 调用组织；需接当前工作台 API/身份，不能直接沿用客户端指定 user_id 的方案。 |
| 后续 RAG | `upstream/agent-service/app/rag/pipeline.py`、`retriever.py` | 父子块、子块召回后回查父块的组织方式；需补工作区、可见性、精确版本及原子发布规则。 |
| 部署参考 | `deployment-reference/02-init-agent-schema.sql`、`docker-compose.reference.yml` | 查看会话/父块表及组件关系；未执行 SQL、未创建这些服务或采用其默认配置。 |

## 实际解压范围

| 类别 | 文件数 | 内容 |
|---|---:|---|
| 后端源码与依赖记录 | 45 | 完整 `app/` Python 文件、RAG 导入脚本、pyproject 和 uv.lock，保留原始字节。 |
| 前端源码与构建材料 | 23 | 全部前端 `src/`、CSS、HTML、package/package-lock、TS/Vite 配置、Dockerfile/Nginx 和说明；不含 dist、编译缓存与环境配置文件。 |
| 运行示例 | 7 | Day05 阻塞/流式 Agent、Day06 PG checkpoint、Day07 RAG Agent、Day10 工具图/ToolNode/子图。 |
| 后续教程 | 5 | 重新上传的 Day11 Markdown 及四张配图，保持相对路径。 |
| 部署参考 | 2 | Compose 和 Agent 表结构，原文件字节保留；Compose 目标名改为 reference。 |

Notebook 保留所有 cell source，但清空 outputs、execution_count 和原 metadata，移除 27 条历史输出；这种处理已在清单中标记为转换，不会把清理后的文件伪装成原始字节。原文件 SHA256 和清理后 SHA256 分别记录。Notebook 内仍有模型、数据库与服务调用，清除输出不意味着可以无外部调用地执行。

本轮没必要取用的内容：旧 robot 演示和重复课前前端、虚拟机、预打包镜像、SSH 客户端、模型包、其它软件、保险条款/费率 PDF 和 BGE-M3 扩展 PDF。旧 `04` 的少量文件仍在上一轮参考目录，本轮不重复复制。没有把这些二进制包当成接入 LangGraph 的前置条件，也没有将保险资料混入 FastAPI 评测库。

## 可用程度与下一步落点

材料齐备与应用可运行是两件事。后端原包要求 Python >=3.14，当前工作台为 3.13.5；前端本机未提供可执行的 Linux Node，尚未执行 npm 安装或构建。原前后端的审批、引用和恢复协议差异见[源码接口参考](CANDIDATE_CHAT_API.md)。这份目录不是当前工作台的可运行发行包。

最先采用 Agent 入口、显式工具图和 Day11 的中断设计，做独立 LangGraph 运行时适配：只开放现有两个工具，复用宿主权限、预算、修订、任务和交付；固定 RAG 对照保持相同模型/资料/检索条件。前端框架和向量数据库可以随后分别适配，不必和运行时一起迁移。这个次序是建议，不能写作已经完成的实现。

上游课程源码的应用级许可未在提供资料中确认；保留来源，不将其归为本项目原创或发布到远程。当前没有更换底座、配置模型、复用包内凭据、运行课程脚本或调用真实模型。

## 可复核方式

```sh
python scripts/prepare_course_reuse.py --check reference/course-reuse-20261113
```

检查仅核对摘要、原样文件标记、Python 语法和 Notebook 清理状态，不导入课程模块或运行 cell。对新的独立目标目录，可用 `--output reference/NEW-NAME` 重做同一固定快照的筛选；目标已存在或输入摘要发生变化会拒绝覆盖，不能用于直接升级当前运行环境。

原 RAR、Day11 ZIP、每个源文件/目标文件的 SHA256 及跳过清单见 manifest。后续验证原始记录保存在 `evidence/course-reuse-20261113/`，没有把语法或路径检查当成框架功能、前端构建或真实模型验收。

本轮复核：82 个目标逐一对照原归档；七个 Notebook 的 cell source 均保留；43 个 Python 源文件可静态解析；28 处前端相对导入均能找到对应文件，package 与 package-lock 的项目名/版本匹配。当前运行镜像记录的 115 个源文件摘要未变，14 个原始课程下载文件摘要也未变。上述均是材料完整性和静态检查。
