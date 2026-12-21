# 本地业务工作台：启动、验证与边界

2026-11-07。已把上一轮持久业务 API 接成可操作页面：支持请求列表、问题与补充、运行状态、草稿编辑、引用回读、审核确认和内部工单恢复。

本轮使用 Sites 技能的 **local-only** 路径，在现有目录实现原生 HTML/CSS/JavaScript，通过同一个 FastAPI 应用提供静态文件和业务 API。没有注册、同步或发布 Site，没有远程 Git 操作。这个轻量界面用于验证业务交互，不代表已经确认完整 Onyx 应用栈或最终前端框架；原 Onyx Agent runtime 继续复用。

## 启动与体验

```sh
cd /home/zry/workspace/Support-Workbench
sh scripts/run_local_web.sh --fixture
```

浏览器打开 `http://127.0.0.1:18180`。默认只绑定本机回环地址；端口被占用时会失败，不会停止已有服务或自动切换到第一项目端口。可通过 `--port` 指定其他空闲端口，脚本拒绝 7896、7934、3037、3038。

首次启动在 `runtime/web-demo/` 创建独立数据库和 `access.json`；该目录权限 700，访问令牌文件权限 600。此次已完成初始化，可直接重复启动，原数据保留。令牌不打印到启动日志，不写入网页源代码。使用本地编辑器打开 `runtime/web-demo/access.json`，复制对应值到登录页：

| 本地身份 | 角色与体验 |
|---|---|
| `demo-support` | 支持人员：新建请求、补充、分析、编辑草稿、查看引用；不能确认工单 |
| `demo-reviewer` | 审核人员：查看同工作区请求，核对正文与引用，勾选确认后创建内部工单 |

这是两个本地演示身份，不是真实组织 SSO。角色和工作区从服务端数据库读取，不能靠页面参数或角色请求头提升权限。

推荐操作顺序：

1. 用支持人员令牌登录，选中预置的 TestClient/lifespan 请求或新建同类请求。
2. 点击「开始分析」。替身提出测试复现方式的澄清；等待期间没有继续模型调用。
3. 填写补充内容并保存，手动再次开始分析；替身检索官方资料、回读证据、准备草稿。
4. 点击引用查看完整资料，修改草稿并保存。刷新页面可恢复已保存状态。
5. 退出，使用审核人员令牌登录，打开同一请求。核对保存后的草稿，勾选审核确认，再点击创建工单。
6. 刷新检查工单及确认版本。已确认请求不可继续编辑，重复提交仍由后端唯一约束兜底。

`--fixture` 明确启用 **TestClient/lifespan 预设模型替身**，页面始终显示该模式。它不是通用技术支持模型，不能把其他任意问题的返回内容当作真实诊断。省略 `--fixture` 时模型默认禁用，运行接口返回 503；仍可保存请求或操作已有草稿。

启动脚本清空继承环境，不读模型密钥或第一项目状态。用 Ctrl+C 停止。本轮实际启动验证后已停止服务，交付时没有留下监听端口。

## 页面与 API 的对应关系

| 页面能力 | 实际行为 |
|---|---|
| 登录 | Bearer 令牌校验后查询 `GET /session`；只保存在当前标签页 `sessionStorage`，退出删除；没有 localStorage 持久令牌 |
| 请求列表 | `GET /requests` 返回已授权工作区最近 50 条请求，客户端按状态筛选；不是虚构计数 |
| 刷新恢复 | URL fragment 仅保存请求 ID；重新登录/刷新读取服务端状态，不启动模型 |
| 运行与停止 | 显式 POST 启动原循环；运行中每 900 ms 仅 GET 当前请求，停止按钮提交宿主取消；进入待补充/终态后停止状态轮询 |
| 编辑草稿 | 未保存内容不会被普通刷新覆盖；发现新版本时保留本地文字并提示冲突，禁用旧版本保存/确认，须显式载入新版 |
| 人工确认 | 只有审核身份可操作，必须勾选审核确认；未保存修改或版本冲突时禁用。后台再次校验角色、修订、编号、摘要和引用 |
| 确认响应丢失 | 显示结果未知提示并读取持久状态，不自动重发；若服务器已建单，直接恢复已存在工单 |
| 引用回读 | `GET /requests/{id}/evidence/{eid}` 绑定当前请求版本、工作区、成员权限；未知/撤回/其他工作区引用被拒绝 |
| 审计侧栏 | 展示持久运行尝试、模型/工具派发数、累计额度、业务事件及操作人；没有展示隐式思维链 |

较旧的 HTTP 快照不能让页面回退到较低请求修订、事件序号或累计用量。切换请求/身份时，之前异步响应不能覆盖新页面。确认冲突后清除勾选状态，必须重新审核。

正文、日志和资料均以 `textContent`/文本输入框展示，不解释为 HTML。对恶意 `<img onerror=…>` 用户文本做了真实浏览器检查。所有响应带 no-store、nosniff、no-referrer 和同源 CSP；静态资源只开放三个明确路径，不挂载整个项目或 runtime 目录。成员权限撤销后，下次读取返回拒绝，页面清除可见数据并退回登录。

## 检查记录

新增检查在 `integration/web_probe/test_browser.py`，真实 Chromium 驱动页面，连接真实 loopback HTTP 服务，底层使用原 Onyx runtime、真实资料与 SQLite，只有模型决策为替身。测试 namespace 仅开启 lo，没有外网；浏览器额外拒绝其他 origin。

| 轮次 | 结果 |
|---|---|
| `evidence/web-probe-first/` | 7/7 功能通过；视觉检查发现容器缺中文字体、截图文字为方框。保留原始截图，不将此轮算作显示验证完成 |
| `evidence/web-probe-visual/` | 给浏览器测试环境补充隔离字体后 7/7，通过桌面截图复核 |
| `evidence/web-probe-final/` | 新增确认响应丢失与旧快照场景后 9/9；桌面、390 px 窄屏、登录与确认后截图已检查，无横向溢出 |
| `evidence/workflow-probe-web-regression/` | 业务、预算、权限、异常与原循环集成回归 22/22 |
| `evidence/web-launch-smoke.json` | 实际启动脚本验证：18180 页面 200、未登录身份接口 401、两身份角色正确、替身模式显式、令牌文件 600、初始请求模型计数为 0 |

9 项浏览器/HTTP 检查覆盖：创建→澄清→补充→草稿编辑→换身份确认→刷新恢复；文本注入；移动端退出；未保存修改与旧草稿冲突；旧确认拒绝；运行中取消和晚到结果；成员撤销；工作区/资料/静态文件权限；确认响应丢失不重发；旧快照不得回退。部分同一测试覆盖多项行为，不能把行为数当独立测试数。

最终 9 项探针墙钟 11.73 秒。`time -v` 报告最大 RSS 150,420 KiB；这是命令进程树的该统计项，不是多个 Chromium/服务器进程同时占用内存之和，也不是完整应用栈或真实模型性能。

查看截图：

- [支持人员工作区](../evidence/web-probe-final/desktop-support.png)
- [确认后恢复](../evidence/web-probe-final/desktop-confirmed.png)
- [窄屏工单状态](../evidence/web-probe-final/mobile-confirmed.png)
- [窄屏登录](../evidence/web-probe-final/mobile-login.png)

可重复运行，输出目录必须全新：

```sh
sh scripts/run_web_probe.sh evidence/web-probe-NEW
```

工具版本：`uvicorn==0.38.0`、`playwright==1.56.0`、Chromium `141.0.7390.37`；完整环境在 `evidence/web-requirements.lock`。这不是最新版声明。当前独立 venv 约 460 MiB（原约 325 MiB），浏览器缓存约 328 MiB，测试字体约 17 MiB，静态页面约 60 KiB。没有系统安装 Node，也不要求前端 npm 构建。

重建浏览器环境时，在本项目安装 lock 中依赖后执行：

```sh
PLAYWRIGHT_BROWSERS_PATH="$PWD/runtime/browser-cache" .venv-onyx/bin/python -m playwright install chromium --only-shell
.venv-onyx/bin/python scripts/prepare_browser_fonts.py
```

测试字体来自固定 `notofonts/noto-cjk@f8d157532fbfaeda587e826d4cd5b21a49186f7c`，保留文件摘要及原许可，仅用于本地浏览器 QA，没有修改系统字体或要求网页联网下载字体。[上游许可](https://github.com/notofonts/noto-cjk/blob/f8d157532fbfaeda587e826d4cd5b21a49186f7c/Sans/LICENSE)与本地 `evidence/browser-font-manifest.json` 可核对。

## 尚未交付的范围

当前是本地单应用切片，没有 Onyx 完整前端/身份接入，没有 PostgreSQL、对象存储、持久队列、双 Worker 接管，也没有真实模型评测。运行接口仍同步等待，页面通过只读轮询恢复状态，不把浏览器轮询称为分布式任务调度。

第一项目未修改，原有未提交文档状态保持不变。本轮真实模型调用 0，无远程发布、推送或对外建单。下一步应收敛 M0 的完整底座、权限接入和资源计划，再推进队列与存储；不因可操作界面已经出现就宣称六类工程要求全部完成。
