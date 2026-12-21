"""Select local course files for adaptation, without importing or running them."""

import argparse
import ast
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
ARCHIVE = PROJECT / "reference/framework-review-20261113/07.项目源码.rar"
ARCHIVE_SHA256 = "26318c968ec6c5bd387b388c821f1728dd352006fc23661e202148ac800bcbea"
DAY11 = PROJECT / "AI Native应用开发-LangChain和LangGraph项目实战/Day11.优化保险顾问Agent.zip"
DAY11_SHA256 = "484b912ab320cf4e7d68ec8e725e1f13f3898e83400c5559e1b8173d822bfd38"
NOTEBOOKS = {
    "agent-service/notebooks/day05/09.Agent阻塞调用.ipynb",
    "agent-service/notebooks/day05/10.Agent流式调用.ipynb",
    "agent-service/notebooks/day06/01.测试PostgreSql的Checkpointer.ipynb",
    "agent-service/notebooks/day07/09.RAG Agent.ipynb",
    "agent-service/notebooks/day10/10.Agent-带工具调用的Graph.ipynb",
    "agent-service/notebooks/day10/11.Agent-预定义的工具调用Graph.ipynb",
    "agent-service/notebooks/day10/13.Workflow-子图嵌套.ipynb",
}


def digest(data):
    return sha256(data).hexdigest()


def safe_name(name):
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or "\\" in name or "\x00" in name:
        raise ValueError("unsafe archive path")
    return p


def sanitize_notebook(raw):
    original = json.loads(raw)
    cleaned = {
        "cells": [],
        "metadata": {
            "kernelspec": {"display_name": "Python (isolated setup required)",
                           "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
            "course_reuse": {"reference_only": True, "executed_by_workbench": False},
        },
        "nbformat": original["nbformat"],
        "nbformat_minor": original["nbformat_minor"],
    }
    removed_outputs = 0
    for cell in original["cells"]:
        source = cell.get("source", [])
        text = "".join(source) if isinstance(source, list) else source
        if re.search(r"\bsk-[A-Za-z0-9_-]{12,}", text) or re.search(
            r"(?i)\b(?:api_key|access_token|app_secret)\s*[:=]\s*['\"][^'\"\n]{6,}['\"]",
            text,
        ):
            raise ValueError("notebook source has a possible credential literal; inspect locally")
        item = {"cell_type": cell["cell_type"], "metadata": {}, "source": source}
        if "id" in cell:
            item["id"] = cell["id"]
        if cell["cell_type"] == "code":
            removed_outputs += len(cell.get("outputs", []))
            item.update(execution_count=None, outputs=[])
        cleaned["cells"].append(item)
    data = (json.dumps(cleaned, ensure_ascii=False, indent=1) + "\n").encode()
    return data, removed_outputs


def classify(name):
    p = safe_name(name)
    if name.endswith("/") or p.name.startswith(".env"):
        return None
    if "__pycache__" in p.parts or p.suffix in {".pyc", ".tsbuildinfo"}:
        return None
    if name.startswith("agent-service/app/") and p.suffix == ".py":
        return "backend_source", "upstream/" + name
    if name in {"agent-service/pyproject.toml", "agent-service/uv.lock",
                "agent-service/scripts/ingest_rag.py"}:
        return "backend_source", "upstream/" + name
    if name.startswith("frontend/") and "dist" not in p.parts:
        return "frontend_source", "upstream/" + name
    if name == "deploy/docker-compose.yml":
        return "deployment_reference", "deployment-reference/docker-compose.reference.yml"
    if name == "deploy/postgres/init/02-init-agent-schema.sql":
        return "deployment_reference", "deployment-reference/02-init-agent-schema.sql"
    if name in NOTEBOOKS:
        return "notebook_source_only", "examples/" + name.removeprefix("agent-service/notebooks/")
    return None


def put(root, relative, data):
    p = root / safe_name(relative)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("xb") as f:
        f.write(data)
    p.chmod(0o600)


def prepare(root):
    for path, expected in ((ARCHIVE, ARCHIVE_SHA256), (DAY11, DAY11_SHA256)):
        if digest(path.read_bytes()) != expected:
            raise ValueError("input changed; review it before preparing this snapshot")
    tar = shutil.which("bsdtar")
    if not tar:
        raise RuntimeError("bsdtar is required to read the RAR")
    names = subprocess.check_output([tar, "-tf", str(ARCHIVE)], text=True).splitlines()
    if len(names) != len(set(names)):
        raise ValueError("duplicate archive entries")
    if not NOTEBOOKS.issubset(names):
        raise ValueError("selected notebook missing")
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    records = []
    excluded = []
    for name in names:
        selection = classify(name)
        if not selection:
            if not name.endswith("/"):
                excluded.append(name)
            continue
        group, target = selection
        raw = subprocess.check_output([tar, "-xOf", str(ARCHIVE), name])
        if len(raw) > 2_000_000:
            raise ValueError("selected file unexpectedly large")
        data, removed = sanitize_notebook(raw) if group == "notebook_source_only" else (raw, 0)
        put(root, target, data)
        records.append({"archive": "07.项目源码.rar", "source": name, "target": target,
                        "group": group, "source_sha256": digest(raw),
                        "target_sha256": digest(data), "source_bytes": len(raw),
                        "target_bytes": len(data), "removed_output_entries": removed,
                        "transformation": "source retained; outputs/execution/metadata removed"
                        if group == "notebook_source_only" else "none"})
    with zipfile.ZipFile(DAY11) as z:
        if z.testzip() is not None:
            raise ValueError("Day11 CRC failure")
        for info in z.infolist():
            if info.is_dir():
                continue
            safe_name(info.filename)
            if not info.filename.lower().endswith((".md", ".png")):
                raise ValueError("unexpected Day11 member")
            data = z.read(info)
            target = "notes/day11/" + info.filename
            put(root, target, data)
            records.append({"archive": DAY11.name, "source": info.filename, "target": target,
                            "group": "day11_notes", "source_sha256": digest(data),
                            "target_sha256": digest(data), "source_bytes": len(data),
                            "target_bytes": len(data), "removed_output_entries": 0,
                            "transformation": "none"})
    counts = dict(Counter(r["group"] for r in records))
    manifest = {"status": "extracted_for_local_adaptation_not_integrated",
                "archives": [{"path": str(ARCHIVE.relative_to(PROJECT)), "sha256": ARCHIVE_SHA256},
                             {"path": str(DAY11.relative_to(PROJECT)), "sha256": DAY11_SHA256}],
                "groups": counts, "files": records, "excluded_source_entries": excluded,
                "excluded_outer_archives": ["01.虚拟机.rar", "02.镜像.rar", "03.SSH客户端.rar",
                                            "04.课前代码.rar", "05.模型.rar", "06.其它软件.rar", "08.保险条款.rar",
                                            "09.拓展资料.rar"],
                "actions": {"dependencies_installed": False, "services_started": False,
                            "course_code_executed": False, "real_model_calls": 0,
                            "remote_mutations": False}}
    put(root, "manifest.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())
    readme = """# 课程复用准备目录

状态：已选择性解压，供本地适配；当前工作台仍使用既有 Onyx 底座。

| 内容 | 位置 | 当前用途 |
|---|---|---|
| Agent/工具、会话、checkpoint、RAG 源码 | `upstream/agent-service/app/` | 替代运行时和资料链路的参考，保持原文件字节。 |
| 后端依赖声明与锁文件 | `upstream/agent-service/` | 记录课程环境；要求 Python >=3.14，不直接安装到现有环境。 |
| React 源码、CSS、锁文件及构建配置 | `upstream/frontend/` | 引用、确认、会话 UI 的候选组件，尚未构建或接入。 |
| 七个工具循环/流式/checkpoint/RAG/子图 Notebook | `examples/` | 已清除历史输出、执行次数和 metadata，保留 cell source。未执行。 |
| Day11 讲义与四张配图 | `notes/day11/` | 查看教程后续的引用落库、interrupt/resume。 |
| Compose 与 Agent 表结构 | `deployment-reference/` | 只读参考；不是工作台启动入口，也未执行 SQL。 |

优先阅读：

1. `upstream/agent-service/app/agents/insurance_advisor.py` 与 `tools.py`：create_agent 和工具入口。
2. `examples/day10/10.Agent-带工具调用的Graph.ipynb`：工具消息回到模型的显式循环。
3. `examples/day10/11.Agent-预定义的工具调用Graph.ipynb`：ToolNode/tools_condition。
4. `upstream/agent-service/app/infra/checkpointer.py` 与 Day11“人工确认保险方案”。
5. `upstream/frontend/src/MarkdownMessage.tsx`、`additionalInfo.ts`、`AdvisorPage.tsx`：引用和确认界面。

这些原文件是上游课程代码，不计作本项目自研贡献。应用源码许可未在提供资料中确认，当前仅保留本地参考。

接入时需要把保险工具替换为本工作台的 search_knowledge/read_evidence，继续由宿主绑定身份、版本、预算、修订和审批。原课程的身份请求头、默认连接配置和部署端口不是当前工作台配置。Notebook 代码仍有 load_dotenv、模型/数据库/服务调用，清除历史输出不使运行它变成离线操作。

当前快照的前后端审批/引用协议尚未接齐，教程还有不同模块命名及带星号的示例排版。完整差异见 [源码接口参考](../../docs/CANDIDATE_CHAT_API.md)，采用顺序见 [复用说明](../../docs/COURSE_REUSE.md)。

manifest.json 固定来源和目标 SHA256，区分原样解压与 Notebook 清理。未复制 .env、编译缓存、dist 或保险 PDF，未生成密钥或运行服务。可运行 `python scripts/prepare_course_reuse.py --check <本目录>` 复核材料；该检查只读，不运行课程代码。
"""
    put(root, "README.md", readme.encode())
    return verify(root)


def verify(root):
    manifest = json.loads((root / "manifest.json").read_text())
    python_files = notebooks = removed = 0
    for entry in manifest["files"]:
        p = root / safe_name(entry["target"])
        if p.is_symlink():
            raise ValueError("symlink in prepared files")
        data = p.read_bytes()
        if digest(data) != entry["target_sha256"] or len(data) != entry["target_bytes"]:
            raise ValueError("prepared file changed: " + entry["target"])
        if entry["transformation"] == "none" and digest(data) != entry["source_sha256"]:
            raise ValueError("raw extraction does not match source digest")
        if p.suffix == ".py":
            ast.parse(data)
            python_files += 1
        if p.suffix == ".ipynb":
            notebook = json.loads(data)
            if any(c.get("outputs") or c.get("execution_count") is not None
                   for c in notebook["cells"]):
                raise ValueError("uncleared notebook execution")
            notebooks += 1
            removed += entry["removed_output_entries"]
    for p in root.rglob("*"):
        if p.is_file() and (p.name.startswith(".env") or "__pycache__" in p.parts
                            or p.suffix in {".pyc", ".tsbuildinfo"} or "dist" in p.parts):
            raise ValueError("excluded generated/config file found")
    return {"output": str(root), "status": manifest["status"], "files": len(manifest["files"]),
            "groups": manifest["groups"], "material_bytes": sum(r["target_bytes"] for r in manifest["files"]),
            "python_files_syntax_parsed": python_files, "notebooks_cleared": notebooks,
            "removed_output_entries": removed, "real_model_calls": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--check", type=Path)
    args = parser.parse_args()
    root = (args.output or args.check).absolute()
    reference = (PROJECT / "reference").resolve()
    if root.is_symlink():
        parser.error("output must not be a symlink")
    root = root.resolve()
    if root == reference or not root.is_relative_to(reference):
        parser.error("use an independent directory within this project's reference/")
    result = prepare(root) if args.output else verify(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
