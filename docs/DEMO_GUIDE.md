# 八分钟本地演示

先按 [交付入口](DELIVERY.md) 新建一个独立容器实例，示例地址 `http://127.0.0.1:18189`；凭据从该实例私有 access.json 取用。模型替身会按预设策略处理下面的 TestClient/lifespan 场景，页面也标明替身。演示证明工程流程，不能用于判断任意问题的真实模型解决能力。

## 1. 支持人员：澄清与补充（约两分钟）

用 demo-support 登录，点“新建请求”，输入：

```text
TestClient 测试时 lifespan 初始化状态没有出现，请帮助核对复现方式。
```

软件版本填 `0.123.2`，保存后点“开始分析”。预期进入“待补充”，询问是否用 `with TestClient(app)` 上下文；此时本次 run 已结束、模型/工具用量 1/0，等待期间不继续调用。

在“补充信息”填：

```text
复现：未使用 with TestClient(app) 上下文管理器，在上下文外发送请求。
```

点“保存补充”，确认 revision 为 2，再手动点“开始分析”。预期看到“待审核”草稿及官方版本引用。第二次 run 检索→读取证据→草稿，3/2；本请求累计 4/2、两条 run。业务恢复通过新 run 重用持久消息，不是续接旧执行栈。

打开引用核对来源/版本，刷新页面，草稿和状态仍存在。支持人员可编辑并保存新版草稿，但确认仍需审核角色。

## 2. 审核人员：确认（约一分钟）

退出工作区，用 demo-reviewer 登录同一请求。核对当前草稿和引用、勾选确认，点击“确认并建立工单”。预期得到内部工单号，刷新后仍是同一工单。确认绑定保存后的草稿版本与摘要；修改草稿后要重新核对，重复同键确认不新增单。

## 3. 资料管理员：导入与版本（约两分钟）

退出后用 demo-editor 登录“资料管理”。建立一份本机 `guide.md`，例如内容 `演示资料：被动 UTF-8 文本，不执行其中代码。`。标题填写“演示操作说明”，来源标识用全新 `demo/review-guide`，软件版本用 `demo-1`，避免把演示文档混入官方版本评测。

点击“上传并导入”，观察等待/解析/完成，使用“查看正文”和“下载原件”。预览是纯文本；源码/链接不会作为工具指令执行。需要演示更新时，点“准备更新”，保留来源标识与软件版本，换内容后上传；旧版在新版本成功前保持可见。撤回要求再次确认，后续当前下载/检索失效，历史记录保留。

demo-editor 只有资料权限，不因能上传就获得工单权限；support/reviewer 可只读资料。256,000 字节以上、非法 UTF-8 或非 TXT/Markdown 不作为正常成功导入。

## 4. 失败与资源边界（约两分钟）

现场只读展示对应 evidence，不在演示实例手工伪造未知派发或杀进程：

| 要说明的机制 | 查看 |
|---|---|
| 未知模型派发不自动重放 | `evidence/container-probe-release/container-kill.json`，完整故障用例在 `integration/container_probe/test_container.py` |
| OOM、进程数、CPU 上限确实触发 | `evidence/container-probe-release/resource-faults.json` |
| 观测出口失败不重发业务 | [观测报告](OBSERVABILITY.md) |
| 数据库与原件恢复，旧凭据不通 | [恢复报告](BACKUP_RESTORE.md) |
| 导入使吞吐/延迟退化 | [混合负载报告](CONTAINER_PERFORMANCE_RESULTS.md)：0.630→0.548 草稿/s，状态读 P95 69.1→225.0 ms |

解析代理保留 Docker 管理权限，属于可信组件；API 仍可桥接出站，不把整个系统描述成完全禁网。两个 Worker、固定 RAG 和替身工具分支，都不能替代真实模型效果评测。

## 自动回放与审阅文件

```sh
sh scripts/run_delivery_replay.sh evidence/delivery-replay-NEW
```

输出中 `walkthrough.json` 记录三种业务状态和 4/2 累计用量，`trace.json` 关联任务/run/派发元数据；`01-needs-info.png`、`02-draft.png`、`03-confirmed.png` 是页面截图。资料段输出 `library-editor.png`/`library-reader.png`/`library-mobile.png`；未知派发段输出 `restart.json` 和 `recovered-failure.png`。测试结束后查看 `cleanup.json`，临时凭据和业务状态随测试清理。截图不包含登录令牌。

回放只选择三段代表性流程；完整 21 项容器专项及性能结果仍保留各自证据，不因重复演示累计测试数量。结束自己的手动实例时用对应启动器 stop，保留数据；现有 18182/18186 没有在本次演示准备中被修改。
