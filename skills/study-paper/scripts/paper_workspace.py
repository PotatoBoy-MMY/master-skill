#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""
程序作用 (Purpose):
    `study-paper` Skill 的本地学习仓库管理工具（纯 Python 标准库，零外部依赖）。
    负责管理绑定仓库的生命周期与轻量知识库状态，提供以下核心能力：
    1. `check`: 检查目标目录是否已初始化为学习仓库，防止在无关项目误触发。
    2. `init`: 安全初始化空仓库基础设施（config.json、knowledge_twin.md、archive/INDEX.md、.gitignore）。
    3. `twin-show` / `twin-check` / `twin-upsert`: 查看、批量校验及无感增量更新「知识分身」。
    4. `archive-index` / `archive-show` / `archive-search` / `archive-upsert`: 懒加载查看与按领域轻量归档论文。
    5. `cleanup-cache`: 安全清理 `.study-paper/cache/` 下的临时 PDF 或旧缓存。

程序如何运行 (How to Run):
    推荐使用 `uv run`（也兼容 `python3`）直接调用子命令，所有结果默认写入 `--output` 指定的 JSON 文件：
    - `uv run scripts/paper_workspace.py check --workspace <dir> --output <out.json>`
    - `uv run scripts/paper_workspace.py init --workspace <dir> [--language zh] [--force] --output <out.json>`
    - `uv run scripts/paper_workspace.py twin-show --workspace <dir> --output <out.json>`
    - `uv run scripts/paper_workspace.py twin-check --workspace <dir> --concepts "GRPO,LLM" --output <out.json>`
    - `uv run scripts/paper_workspace.py twin-upsert --workspace <dir> --concept GRPO --aliases "Group Relative Policy Optimization" --domain RL --level 理解直觉 --note "..." --output <out.json>`
    - `uv run scripts/paper_workspace.py archive-index --workspace <dir> --output <out.json>`
    - `uv run scripts/paper_workspace.py archive-show --workspace <dir> --category rl --output <out.json>`
    - `uv run scripts/paper_workspace.py archive-search --workspace <dir> --query GRPO --limit 10 [--category rl] --output <out.json>`
    - `uv run scripts/paper_workspace.py archive-upsert --workspace <dir> --category rl [--category-name "强化学习"] [--category-scope "..."] --id "arXiv:2402.03300" --title "..." --year 2024 --problem "..." --method "..." --output <out.json>`
    - `uv run scripts/paper_workspace.py cleanup-cache --workspace <dir> --mode <pdfs-only|old|all> [--keep-latest N] [--paper <slug>] --output <out.json>`

程序的输入和输出 (Inputs & Outputs):
    - 输入：工作区目录路径（`--workspace`）及各子命令对应的结构化参数；`--limit`（在 `archive-search` 中）为必填参数，避免静默截断。
    - 输出：向 `--output` 路径写入 UTF-8 编码的格式化 JSON 文件；标准输出仅打印简短单行状态提示；出错时向标准错误输出原因并以退出码 `1` 结束。

注意事项 (Caveats):
    - `init` 默认拒绝在包含非良性文件（如源码仓库）的目录初始化，除非显式传入 `--force`；目录内仅有用户放置的 `.pdf` 或 `.git`/`.gitignore`/`README.md` 等良性文件时允许初始化，且绝不覆盖已有 `knowledge_twin.md`、`archive/INDEX.md` 或 `README.md`。
    - 所有 Markdown 写入均通过临时文件 + `os.replace` 原子替换，并对表格中的 `|` 与换行符做转义清洗。
    - `cleanup-cache` 严格校验路径边界，只允许删除 `<workspace>/.study-paper/cache/` 内部文件。
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any


BENIGN_ENTRIES = {
    ".git",
    ".ds_store",
    ".gitignore",
    ".gitkeep",
    "readme.md",
    "license",
    "license.md",
    "license.txt",
    ".vscode",
    ".idea",
    ".agents",
    ".agent",
    "_agents",
    "_agent",
    ".claude",
    ".gemini",
    ".codex",
    ".opencode",
    ".cursor",
    ".windsurf",
}

ALLOWED_LEVELS = ("初识", "理解直觉", "熟悉细节")

DEFAULT_KNOWN_STARTER = [
    "LLM",
    "AI",
    "GPU",
    "CPU",
    "API",
    "PDF",
    "Token",
]

DEFAULT_PREFERENCES_STARTER = [
    "前期优先用大白话、类比与直觉解释，避免堆砌学术黑话",
    "仅在用户追问具体原理或公式时切换严谨专业表述",
    "客观中立评价论文工作，不吹不贬",
]


class WorkspaceError(Exception):
    """Raised for controlled CLI validation or workspace state errors."""


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically writes UTF-8 text to `path` via a sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def write_json_output(data: dict[str, Any], output_path: str) -> None:
    """Writes formatted JSON to `output_path` atomically."""
    out = Path(output_path).expanduser().resolve()
    atomic_write_text(out, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def sanitize_cell(text: str) -> str:
    """Sanitizes text for safe single-line Markdown table cell storage."""
    cleaned = re.sub(r"[\r\n]+", " ", text).strip()
    cleaned = cleaned.replace("|", "\\|")
    return re.sub(r"\s{2,}", " ", cleaned)


def normalize_token(text: str) -> str:
    """Normalizes concept names/aliases for case-insensitive matching."""
    cleaned = text.strip().lower()
    cleaned = re.sub(r"[\s\-_`'\".,;:!?()（）【】\[\]]+", "", cleaned)
    return cleaned


def split_aliases(raw: str) -> list[str]:
    """Splits comma/slash/semicolon separated aliases and deduplicates them."""
    if not raw:
        return []
    parts = re.split(r"[,，;/]+", raw)
    seen: set[str] = set()
    result: list[str] = []
    for p in parts:
        item = sanitize_cell(p)
        if not item or item in ("-", "—", "无"):
            continue
        key = normalize_token(item)
        if key and key not in seen:
            seen.add(key)
            result.append(item)
    return result


def normalize_category_slug(raw: str) -> str:
    """Normalizes a category slug to `[a-z0-9-]+`."""
    slug = raw.strip().lower()
    if slug.endswith(".md"):
        slug = slug[:-3]
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    if not slug or slug in ("index", ".", ".."):
        raise WorkspaceError(
            f"Invalid category slug '{raw}': must contain ASCII letters or digits (e.g. 'rl', 'llm-reasoning')."
        )
    return slug


def normalize_paper_id(raw_id: str) -> str:
    """Normalizes arXiv/DOI/OpenAlex/PMCID strings for deduplication."""
    val = raw_id.strip()
    low = val.lower()
    if low.startswith("https://arxiv.org/abs/") or low.startswith("http://arxiv.org/abs/"):
        val = "arXiv:" + val.split("/abs/", 1)[1]
    elif low.startswith("https://arxiv.org/pdf/") or low.startswith("http://arxiv.org/pdf/"):
        val = "arXiv:" + val.split("/pdf/", 1)[1].removesuffix(".pdf")
    elif low.startswith("arxiv:"):
        val = "arXiv:" + val.split(":", 1)[1].strip()

    if val.startswith("arXiv:"):
        core = re.sub(r"v\d+$", "", val[6:].strip(), flags=re.IGNORECASE)
        return f"arxiv:{core.lower()}"

    if low.startswith("https://doi.org/") or low.startswith("http://doi.org/"):
        return "doi:" + val.split("doi.org/", 1)[1].strip().lower()
    if low.startswith("doi:"):
        return "doi:" + val.split(":", 1)[1].strip().lower()
    if re.match(r"^10\.\d{4,9}/\S+$", val):
        return "doi:" + val.lower()

    if "openalex.org/" in low:
        return "openalex:" + val.rstrip("/").rsplit("/", 1)[-1].lower()

    return val.lower()


def inspect_workspace(workspace: Path) -> dict[str, Any]:
    """Inspects workspace initialization status without modifying files."""
    ws = workspace.expanduser().resolve()
    if not ws.exists():
        return {
            "workspace": str(ws),
            "exists": False,
            "status": "uninitialized_empty",
            "missing_files": [],
            "detected_pdfs": [],
            "non_benign_entries": [],
        }
    if not ws.is_dir():
        raise WorkspaceError(f"Workspace path is not a directory: {ws}")

    config_path = ws / ".study-paper" / "config.json"
    twin_path = ws / "knowledge_twin.md"
    index_path = ws / "archive" / "INDEX.md"

    entries = sorted(ws.iterdir(), key=lambda p: p.name.lower())
    detected_pdfs = [p.name for p in entries if p.is_file() and p.suffix.lower() == ".pdf"]
    non_benign = [
        p.name
        for p in entries
        if p.name.lower() not in BENIGN_ENTRIES
        and p.name != ".study-paper"
        and not (p.is_file() and p.suffix.lower() == ".pdf")
    ]

    if config_path.exists():
        missing: list[str] = []
        config_data: dict[str, Any] | None = None
        config_error: str | None = None
        try:
            config_data = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(config_data, dict):
                config_error = "config.json root must be a JSON object"
        except (OSError, json.JSONDecodeError) as exc:
            config_error = str(exc)

        if not twin_path.is_file():
            missing.append("knowledge_twin.md")
        if not index_path.is_file():
            missing.append("archive/INDEX.md")

        if config_error or missing:
            return {
                "workspace": str(ws),
                "exists": True,
                "status": "corrupted",
                "config_error": config_error,
                "missing_files": missing,
                "detected_pdfs": detected_pdfs,
                "non_benign_entries": non_benign,
            }

        return {
            "workspace": str(ws),
            "exists": True,
            "status": "initialized",
            "config": config_data,
            "missing_files": [],
            "detected_pdfs": detected_pdfs,
            "non_benign_entries": non_benign,
        }

    # Partial markers without config.json
    if twin_path.exists() or index_path.exists():
        missing = [".study-paper/config.json"]
        if not twin_path.is_file():
            missing.append("knowledge_twin.md")
        if not index_path.is_file():
            missing.append("archive/INDEX.md")
        return {
            "workspace": str(ws),
            "exists": True,
            "status": "corrupted",
            "config_error": "Missing .study-paper/config.json",
            "missing_files": missing,
            "detected_pdfs": detected_pdfs,
            "non_benign_entries": non_benign,
        }

    status = "uninitialized_non_empty" if non_benign else "uninitialized_empty"
    return {
        "workspace": str(ws),
        "exists": True,
        "status": status,
        "missing_files": [],
        "detected_pdfs": detected_pdfs,
        "non_benign_entries": non_benign,
    }


def require_initialized(workspace: Path) -> dict[str, Any]:
    """Ensures `workspace` is initialized before twin/archive/cache operations."""
    info = inspect_workspace(workspace)
    if info["status"] != "initialized":
        raise WorkspaceError(
            f"Workspace '{info['workspace']}' is not initialized (status={info['status']}). "
            "Run `init` explicitly first."
        )
    return info


def build_knowledge_twin_template() -> str:
    """Returns the initial Chinese Knowledge Twin Markdown template."""
    lines = [
        "# 知识分身 (Knowledge Twin)",
        "",
        "记录我已了解或已掌握的概念与表达偏好。每次讲解新论文前，Agent 会先读取此文件并只解释未知前置概念；掌握后以极简条目无感更新到这里。",
        "",
        "## 通用默认已知（无需解释）",
    ]
    for item in DEFAULT_KNOWN_STARTER:
        lines.append(f"- {item}")
    lines.extend([
        "",
        "## 已掌握概念（Mastered）",
        "| 概念 | 别名/缩写 | 领域 | 掌握程度 | 一句话锚点 | 更新日期 |",
        "| --- | --- | --- | --- | --- | --- |",
        "",
        "## 表达与术语偏好",
    ])
    for pref in DEFAULT_PREFERENCES_STARTER:
        lines.append(f"- {pref}")
    lines.append("")
    return "\n".join(lines)


def build_archive_index_template() -> str:
    """Returns the initial archive/INDEX.md template."""
    return "\n".join([
        "# 论文归档索引 (Paper Archive Index)",
        "",
        "本索引仅用于按主题懒加载定位归档目录，不存储论文正文。需要细看某篇旧作时，再按其中的 DOI / arXiv ID 现查原文。",
        "",
        "## 分类目录",
        "| 分类目录 | 文件 | 篇数 | 范围说明 |",
        "| --- | --- | --- | --- |",
        "",
    ])


def build_workspace_readme_template() -> str:
    """Returns a concise README.md for newly initialized study repositories."""
    return "\n".join([
        "# 个人论文学习仓库",
        "",
        "本仓库由 `study-paper` Skill 管理，用于渐进式论文导读、个人知识库沉淀与轻量化文献归档。",
        "",
        "## 目录结构",
        "- `knowledge_twin.md`：我的「知识分身」，记录已掌握的概念、缩写与表达偏好。",
        "- `archive/INDEX.md`：按研究方向分类的论文归档总索引（只做目录导航，避免上下文膨胀）。",
        "- `archive/<category>.md`：各方向的轻量化论文摘要条目（仅存 ID、标题、几句话的问题与方法概括）。",
        "- `.study-paper/config.json`：学习仓库标记与配置。",
        "- `.study-paper/cache/`：临时下载的 PDF 与裁剪图示缓存（已被 `.gitignore` 忽略）。",
        "",
    ])


def ensure_gitignore(workspace: Path) -> bool:
    """Creates or updates `.gitignore` with cache and macOS noise patterns."""
    gi_path = workspace / ".gitignore"
    required = [".study-paper/cache/", ".DS_Store"]
    existing_lines: list[str] = []
    if gi_path.is_file():
        existing_lines = gi_path.read_text(encoding="utf-8").splitlines()
    existing_set = {line.strip() for line in existing_lines}
    missing = [item for item in required if item not in existing_set]
    if not missing and gi_path.is_file():
        return False
    new_lines = list(existing_lines)
    if new_lines and new_lines[-1].strip() != "":
        new_lines.append("")
    if not gi_path.is_file():
        new_lines.append("# study-paper temporary cache")
    new_lines.extend(missing)
    atomic_write_text(gi_path, "\n".join(new_lines) + "\n")
    return True


def cmd_check(args: argparse.Namespace) -> dict[str, Any]:
    return inspect_workspace(Path(args.workspace))


def cmd_init(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    info = inspect_workspace(ws)
    if info["status"] == "uninitialized_non_empty" and not args.force:
        raise WorkspaceError(
            f"Refusing to initialize non-empty directory '{ws}' without --force. "
            f"Found non-benign entries: {info['non_benign_entries']}"
        )

    ws.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    preserved: list[str] = []

    config_path = ws / ".study-paper" / "config.json"
    if not config_path.is_file():
        cfg = {
            "schema_version": "1.0",
            "skill": "study-paper",
            "created_at": date.today().isoformat(),
            "language": args.language,
            "cache_dir": ".study-paper/cache",
            "knowledge_twin": "knowledge_twin.md",
            "archive_dir": "archive",
            "archive_index": "archive/INDEX.md",
        }
        atomic_write_text(config_path, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        created.append(".study-paper/config.json")
    else:
        try:
            json.loads(config_path.read_text(encoding="utf-8"))
            preserved.append(".study-paper/config.json")
        except json.JSONDecodeError:
            if args.force:
                cfg = {
                    "schema_version": "1.0",
                    "skill": "study-paper",
                    "created_at": date.today().isoformat(),
                    "language": args.language,
                    "cache_dir": ".study-paper/cache",
                    "knowledge_twin": "knowledge_twin.md",
                    "archive_dir": "archive",
                    "archive_index": "archive/INDEX.md",
                }
                atomic_write_text(config_path, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
                created.append(".study-paper/config.json")
            else:
                raise WorkspaceError(
                    ".study-paper/config.json exists but is malformed JSON. Pass --force to repair."
                )

    cache_keep = ws / ".study-paper" / "cache" / ".gitkeep"
    if not cache_keep.exists():
        atomic_write_text(cache_keep, "")
        created.append(".study-paper/cache/.gitkeep")

    if ensure_gitignore(ws):
        created.append(".gitignore")
    else:
        preserved.append(".gitignore")

    twin_path = ws / "knowledge_twin.md"
    if not twin_path.is_file():
        atomic_write_text(twin_path, build_knowledge_twin_template())
        created.append("knowledge_twin.md")
    else:
        preserved.append("knowledge_twin.md")

    index_path = ws / "archive" / "INDEX.md"
    if not index_path.is_file():
        atomic_write_text(index_path, build_archive_index_template())
        created.append("archive/INDEX.md")
    else:
        preserved.append("archive/INDEX.md")

    readme_path = ws / "README.md"
    if not readme_path.exists():
        atomic_write_text(readme_path, build_workspace_readme_template())
        created.append("README.md")
    else:
        preserved.append("README.md")

    return {
        "status": "initialized",
        "workspace": str(ws),
        "created": created,
        "preserved": preserved,
    }


def split_md_row(line: str) -> list[str]:
    """Splits a Markdown table row `| a | b |` respecting escaped pipes `\\|`."""
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in raw:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    cells.append("".join(buf).strip())
    return cells


def is_md_separator_row(line: str) -> bool:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return False
    cells = split_md_row(stripped)
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.strip()) for c in cells)


def parse_knowledge_twin(twin_path: Path) -> dict[str, Any]:
    """Parses `knowledge_twin.md` into structured sections."""
    text = twin_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    default_known: list[str] = []
    concepts: list[dict[str, Any]] = []
    preferences: list[str] = []

    section: str | None = None
    in_table_body = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            header = stripped[3:].strip()
            in_table_body = False
            if "通用默认已知" in header:
                section = "default_known"
            elif "已掌握概念" in header:
                section = "concepts"
            elif "表达与术语偏好" in header:
                section = "preferences"
            else:
                section = "other"
            continue

        if section == "default_known":
            if stripped.startswith("- "):
                val = stripped[2:].strip()
                if val:
                    default_known.append(val)
        elif section == "preferences":
            if stripped.startswith("- "):
                val = stripped[2:].strip()
                if val:
                    preferences.append(val)
        elif section == "concepts":
            if not stripped.startswith("|"):
                continue
            if is_md_separator_row(stripped):
                in_table_body = True
                continue
            cells = split_md_row(stripped)
            if not in_table_body:
                # Header row
                continue
            if len(cells) >= 6:
                aliases = split_aliases(cells[1])
                concepts.append({
                    "concept": cells[0],
                    "aliases": aliases,
                    "domain": cells[2],
                    "level": cells[3],
                    "note": cells[4],
                    "updated_at": cells[5],
                })

    return {
        "default_known": default_known,
        "concepts": concepts,
        "preferences": preferences,
        "total_concepts": len(concepts),
    }


def render_knowledge_twin(data: dict[str, Any]) -> str:
    """Renders structured Knowledge Twin data back into canonical Markdown."""
    default_known = data.get("default_known") or list(DEFAULT_KNOWN_STARTER)
    concepts = list(data.get("concepts") or [])
    preferences = data.get("preferences") or list(DEFAULT_PREFERENCES_STARTER)

    concepts.sort(key=lambda c: (c["domain"].lower(), c["concept"].lower()))

    lines = [
        "# 知识分身 (Knowledge Twin)",
        "",
        "记录我已了解或已掌握的概念与表达偏好。每次讲解新论文前，Agent 会先读取此文件并只解释未知前置概念；掌握后以极简条目无感更新到这里。",
        "",
        "## 通用默认已知（无需解释）",
    ]
    for item in default_known:
        lines.append(f"- {item}")

    lines.extend([
        "",
        "## 已掌握概念（Mastered）",
        "| 概念 | 别名/缩写 | 领域 | 掌握程度 | 一句话锚点 | 更新日期 |",
        "| --- | --- | --- | --- | --- | --- |",
    ])
    for row in concepts:
        alias_str = ", ".join(row["aliases"]) if row["aliases"] else "-"
        lines.append(
            "| "
            + " | ".join([
                sanitize_cell(row["concept"]),
                sanitize_cell(alias_str),
                sanitize_cell(row["domain"]),
                sanitize_cell(row["level"]),
                sanitize_cell(row["note"]),
                sanitize_cell(row["updated_at"]),
            ])
            + " |"
        )

    lines.extend([
        "",
        "## 表达与术语偏好",
    ])
    for pref in preferences:
        lines.append(f"- {pref}")
    lines.append("")
    return "\n".join(lines)


def cmd_twin_show(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    data = parse_knowledge_twin(ws / "knowledge_twin.md")
    data["workspace"] = str(ws)
    return data


def cmd_twin_check(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    twin = parse_knowledge_twin(ws / "knowledge_twin.md")

    lookup: dict[str, dict[str, Any]] = {}
    for item in twin["default_known"]:
        key = normalize_token(item)
        if key:
            lookup[key] = {"source": "default_known", "concept": item, "level": "通用默认已知"}

    for row in twin["concepts"]:
        entry = {
            "source": "mastered",
            "concept": row["concept"],
            "domain": row["domain"],
            "level": row["level"],
            "note": row["note"],
        }
        c_key = normalize_token(row["concept"])
        if c_key:
            lookup[c_key] = entry
        for alias in row["aliases"]:
            a_key = normalize_token(alias)
            if a_key:
                lookup[a_key] = entry

    queries = [q.strip() for q in re.split(r"[,，]+", args.concepts) if q.strip()]
    known: list[dict[str, Any]] = []
    unknown: list[str] = []

    for q in queries:
        match = lookup.get(normalize_token(q))
        if match:
            known.append({"query": q, **match})
        else:
            unknown.append(q)

    return {
        "workspace": str(ws),
        "total_checked": len(queries),
        "known": known,
        "unknown": unknown,
    }


def cmd_twin_upsert(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    if args.level not in ALLOWED_LEVELS:
        raise WorkspaceError(
            f"Invalid --level '{args.level}'. Must be one of: {', '.join(ALLOWED_LEVELS)}"
        )

    twin_path = ws / "knowledge_twin.md"
    twin = parse_knowledge_twin(twin_path)

    concept_clean = sanitize_cell(args.concept)
    if not concept_clean:
        raise WorkspaceError("--concept cannot be empty.")

    incoming_aliases = split_aliases(args.aliases or "")
    incoming_keys = {normalize_token(concept_clean)} | {
        normalize_token(a) for a in incoming_aliases
    }
    today = date.today().isoformat()

    matched_row: dict[str, Any] | None = None
    for row in twin["concepts"]:
        row_keys = {normalize_token(row["concept"])} | {
            normalize_token(a) for a in row["aliases"]
        }
        if incoming_keys & row_keys:
            matched_row = row
            break

    if matched_row is not None:
        previous_level = matched_row["level"]
        merged_aliases = split_aliases(
            ", ".join(matched_row["aliases"] + incoming_aliases)
        )
        # Keep existing concept name if incoming is an alias, or keep canonical if identical
        matched_row["aliases"] = [
            a for a in merged_aliases
            if normalize_token(a) != normalize_token(matched_row["concept"])
        ]
        if args.domain:
            matched_row["domain"] = sanitize_cell(args.domain)
        matched_row["level"] = args.level
        matched_row["note"] = sanitize_cell(args.note)
        matched_row["updated_at"] = today
        action = "updated"
        record = matched_row
    else:
        previous_level = None
        filtered_aliases = [
            a for a in incoming_aliases
            if normalize_token(a) != normalize_token(concept_clean)
        ]
        record = {
            "concept": concept_clean,
            "aliases": filtered_aliases,
            "domain": sanitize_cell(args.domain),
            "level": args.level,
            "note": sanitize_cell(args.note),
            "updated_at": today,
        }
        twin["concepts"].append(record)
        action = "added"

    atomic_write_text(twin_path, render_knowledge_twin(twin))
    return {
        "workspace": str(ws),
        "action": action,
        "previous_level": previous_level,
        "record": record,
        "total_concepts": len(twin["concepts"]),
    }


def parse_archive_index(index_path: Path) -> list[dict[str, Any]]:
    """Reads ONLY `archive/INDEX.md` and returns category descriptors."""
    if not index_path.is_file():
        return []
    lines = index_path.read_text(encoding="utf-8").splitlines()
    categories: list[dict[str, Any]] = []
    in_body = False
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if is_md_separator_row(stripped):
            in_body = True
            continue
        if not in_body:
            continue
        cells = split_md_row(stripped)
        if len(cells) >= 4:
            file_cell = cells[1].strip("` ")
            slug = Path(file_cell).stem
            try:
                count = int(re.sub(r"\D+", "", cells[2]) or "0")
            except ValueError:
                count = 0
            categories.append({
                "slug": slug,
                "name": cells[0],
                "file": file_cell,
                "count": count,
                "scope": cells[3],
            })
    return categories


def render_archive_index(categories: list[dict[str, Any]]) -> str:
    """Renders `archive/INDEX.md` sorted by slug."""
    sorted_cats = sorted(categories, key=lambda c: c["slug"])
    lines = [
        "# 论文归档索引 (Paper Archive Index)",
        "",
        "本索引仅用于按主题懒加载定位归档目录，不存储论文正文。需要细看某篇旧作时，再按其中的 DOI / arXiv ID 现查原文。",
        "",
        "## 分类目录",
        "| 分类目录 | 文件 | 篇数 | 范围说明 |",
        "| --- | --- | --- | --- |",
    ]
    for cat in sorted_cats:
        lines.append(
            f"| {sanitize_cell(cat['name'])} | `{sanitize_cell(cat['file'])}` | "
            f"{cat['count']} | {sanitize_cell(cat['scope'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_category_file(cat_path: Path) -> dict[str, Any]:
    """Parses a single `archive/<slug>.md` file."""
    slug = cat_path.stem
    if not cat_path.is_file():
        return {"slug": slug, "title": slug, "scope": "", "papers": []}

    lines = cat_path.read_text(encoding="utf-8").splitlines()
    heading = slug
    scope = ""
    papers: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# ") and not stripped.startswith("## "):
            heading = stripped[2:].strip()
        elif stripped.startswith("> 范围：") or stripped.startswith("> 范围:"):
            scope = stripped.split("：", 1)[-1].split(":", 1)[-1].strip()
        elif stripped.startswith("### "):
            if current:
                papers.append(current)
            raw_title = stripped[4:].strip()
            m = re.match(r"^(.*)\s+\((\d{4}|n\.d\.)\)\s*$", raw_title)
            if m:
                title, year = m.group(1).strip(), m.group(2)
            else:
                title, year = raw_title, ""
            current = {
                "title": title,
                "year": year,
                "id": "",
                "problem": "",
                "method": "",
                "archived_at": "",
            }
        elif current is not None and stripped.startswith("- "):
            item = stripped[2:].strip()
            if item.startswith("**ID**:") or item.startswith("**ID**："):
                val = item.split(":", 1)[-1].split("：", 1)[-1].strip().strip("`")
                current["id"] = val
            elif item.startswith("**问题**:") or item.startswith("**问题**："):
                current["problem"] = item.split(":", 1)[-1].split("：", 1)[-1].strip()
            elif item.startswith("**方法**:") or item.startswith("**方法**："):
                current["method"] = item.split(":", 1)[-1].split("：", 1)[-1].strip()
            elif item.startswith("**归档日期**:") or item.startswith("**归档日期**："):
                current["archived_at"] = item.split(":", 1)[-1].split("：", 1)[-1].strip()

    if current:
        papers.append(current)

    return {"slug": slug, "title": heading, "scope": scope, "papers": papers}


def render_category_file(cat_data: dict[str, Any]) -> str:
    """Renders a category archive Markdown file cleanly."""
    lines = [
        f"# {cat_data['title']}",
        "",
    ]
    if cat_data.get("scope"):
        lines.append(f"> 范围：{cat_data['scope']}")
        lines.append("")

    for p in cat_data["papers"]:
        year_part = f" ({p['year']})" if p.get("year") else ""
        lines.extend([
            f"### {p['title']}{year_part}",
            f"- **ID**: `{p['id']}`",
            f"- **问题**: {p['problem']}",
            f"- **方法**: {p['method']}",
            f"- **归档日期**: {p['archived_at']}",
            "",
        ])
    return "\n".join(lines)


def resolve_category_slug(ws: Path, category_arg: str) -> str:
    """Resolves either a category slug or Chinese display name from INDEX.md."""
    index_cats = parse_archive_index(ws / "archive" / "INDEX.md")
    raw_low = category_arg.strip().lower()
    for cat in index_cats:
        if cat["slug"].lower() == raw_low or cat["name"].lower() == raw_low:
            return cat["slug"]
    return normalize_category_slug(category_arg)


def cmd_archive_index(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    cats = parse_archive_index(ws / "archive" / "INDEX.md")
    total_papers = sum(c["count"] for c in cats)
    return {
        "workspace": str(ws),
        "categories": cats,
        "total_categories": len(cats),
        "total_papers": total_papers,
    }


def cmd_archive_show(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    slug = resolve_category_slug(ws, args.category)
    cat_path = ws / "archive" / f"{slug}.md"
    if not cat_path.is_file():
        raise WorkspaceError(f"Archive category '{slug}' not found at {cat_path}")
    parsed = parse_category_file(cat_path)
    return {
        "workspace": str(ws),
        "category": slug,
        "name": parsed["title"],
        "scope": parsed["scope"],
        "file": f"archive/{slug}.md",
        "count": len(parsed["papers"]),
        "papers": parsed["papers"],
    }


def cmd_archive_search(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    if args.limit <= 0:
        raise WorkspaceError("--limit must be a positive integer.")

    archive_dir = ws / "archive"
    query_low = args.query.strip().lower()
    if not query_low:
        raise WorkspaceError("--query cannot be empty.")

    if args.category:
        slug = resolve_category_slug(ws, args.category)
        target_files = [archive_dir / f"{slug}.md"]
        target_files = [p for p in target_files if p.is_file()]
    else:
        target_files = sorted(
            p for p in archive_dir.glob("*.md") if p.name != "INDEX.md"
        )

    matches: list[dict[str, Any]] = []
    for path in target_files:
        parsed = parse_category_file(path)
        for paper in parsed["papers"]:
            haystack = " ".join([
                parsed["slug"],
                parsed["title"],
                paper["id"],
                paper["title"],
                paper["year"],
                paper["problem"],
                paper["method"],
            ]).lower()
            if query_low in haystack:
                matches.append({
                    "category": parsed["slug"],
                    "category_name": parsed["title"],
                    **paper,
                })

    total_matches = len(matches)
    limited = matches[: args.limit]
    return {
        "workspace": str(ws),
        "query": args.query,
        "limit": args.limit,
        "total_matches": total_matches,
        "truncated": total_matches > args.limit,
        "matches": limited,
    }


def cmd_archive_upsert(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)

    slug = normalize_category_slug(args.category)
    archive_dir = ws / "archive"
    cat_path = archive_dir / f"{slug}.md"
    index_path = archive_dir / "INDEX.md"

    norm_id = normalize_paper_id(args.id)
    if not norm_id:
        raise WorkspaceError("--id cannot be empty.")

    problem_clean = re.sub(r"[\r\n]+", " ", args.problem).strip()
    method_clean = re.sub(r"[\r\n]+", " ", args.method).strip()
    title_clean = re.sub(r"[\r\n]+", " ", args.title).strip()
    year_clean = str(args.year).strip()

    warnings: list[str] = []
    if len(problem_clean) > 300:
        warnings.append(
            f"--problem is {len(problem_clean)} chars (>300); keep archive entries concise."
        )
    if len(method_clean) > 300:
        warnings.append(
            f"--method is {len(method_clean)} chars (>300); keep archive entries concise."
        )

    # Check other categories for cross-category duplicates
    duplicate_others: list[str] = []
    for other_path in sorted(archive_dir.glob("*.md")):
        if other_path.name == "INDEX.md" or other_path.stem == slug:
            continue
        other_parsed = parse_category_file(other_path)
        for p in other_parsed["papers"]:
            if normalize_paper_id(p["id"]) == norm_id:
                duplicate_others.append(other_path.stem)
                break
    if duplicate_others:
        warnings.append(
            f"Paper ID '{args.id}' also exists in other categories: {', '.join(duplicate_others)}"
        )

    existing_index = parse_archive_index(index_path)
    index_map = {c["slug"]: c for c in existing_index}

    if cat_path.is_file():
        cat_data = parse_category_file(cat_path)
    else:
        cat_data = {
            "slug": slug,
            "title": args.category_name or slug,
            "scope": args.category_scope or "相关领域论文归档",
            "papers": [],
        }

    if args.category_name:
        cat_data["title"] = args.category_name.strip()
    if args.category_scope:
        cat_data["scope"] = args.category_scope.strip()
    elif not cat_data.get("scope") and slug in index_map:
        cat_data["scope"] = index_map[slug]["scope"]

    today = date.today().isoformat()
    new_entry = {
        "title": title_clean,
        "year": year_clean,
        "id": args.id.strip(),
        "problem": problem_clean,
        "method": method_clean,
        "archived_at": today,
    }

    action = "added"
    updated_papers: list[dict[str, Any]] = []
    for p in cat_data["papers"]:
        if normalize_paper_id(p["id"]) == norm_id:
            updated_papers.append(new_entry)
            action = "updated"
        else:
            updated_papers.append(p)
    if action == "added":
        updated_papers.append(new_entry)

    cat_data["papers"] = updated_papers
    atomic_write_text(cat_path, render_category_file(cat_data))

    # Rebuild INDEX.md accurately from disk
    rebuilt_index: list[dict[str, Any]] = []
    for md_path in sorted(archive_dir.glob("*.md")):
        if md_path.name == "INDEX.md":
            continue
        c_slug = md_path.stem
        parsed = parse_category_file(md_path)
        prev = index_map.get(c_slug, {})
        rebuilt_index.append({
            "slug": c_slug,
            "name": parsed["title"] or prev.get("name") or c_slug,
            "file": f"{c_slug}.md",
            "count": len(parsed["papers"]),
            "scope": parsed["scope"] or prev.get("scope") or "相关领域论文归档",
        })

    atomic_write_text(index_path, render_archive_index(rebuilt_index))

    return {
        "workspace": str(ws),
        "action": action,
        "category": slug,
        "file": f"archive/{slug}.md",
        "category_count": len(cat_data["papers"]),
        "record": new_entry,
        "warnings": warnings,
    }


def _assert_inside_cache(cache_root: Path, target: Path) -> None:
    resolved_root = cache_root.resolve()
    resolved_target = target.resolve()
    if resolved_target == resolved_root:
        return
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise WorkspaceError(
            f"Safety check failed: '{resolved_target}' is outside '{resolved_root}'"
        ) from exc


def cmd_cleanup_cache(args: argparse.Namespace) -> dict[str, Any]:
    ws = Path(args.workspace).expanduser().resolve()
    require_initialized(ws)
    cache_root = (ws / ".study-paper" / "cache").resolve()
    if not cache_root.exists():
        return {
            "workspace": str(ws),
            "mode": args.mode,
            "removed_files": 0,
            "removed_dirs": 0,
            "freed_bytes": 0,
        }

    removed_files = 0
    removed_dirs = 0
    freed_bytes = 0

    def remove_file(fp: Path) -> None:
        nonlocal removed_files, freed_bytes
        _assert_inside_cache(cache_root, fp)
        if fp.name == ".gitkeep":
            return
        size = fp.stat().st_size if fp.exists() else 0
        fp.unlink()
        removed_files += 1
        freed_bytes += size

    def remove_dir_tree(dp: Path) -> None:
        nonlocal removed_files, removed_dirs, freed_bytes
        _assert_inside_cache(cache_root, dp)
        if dp == cache_root:
            raise WorkspaceError("Refusing to delete cache root directory itself.")
        for root, _, files in os.walk(dp):
            for fname in files:
                fpath = Path(root) / fname
                freed_bytes += fpath.stat().st_size
                removed_files += 1
        shutil.rmtree(dp)
        removed_dirs += 1

    if args.mode == "pdfs-only":
        search_root = cache_root / args.paper if args.paper else cache_root
        _assert_inside_cache(cache_root, search_root)
        if search_root.exists():
            for pdf_file in sorted(search_root.rglob("*.pdf")):
                if pdf_file.is_file():
                    remove_file(pdf_file)
    elif args.mode == "old":
        if args.keep_latest is None or args.keep_latest < 0:
            raise WorkspaceError("--keep-latest <N> (>= 0) is required when --mode old.")
        subdirs = [p for p in cache_root.iterdir() if p.is_dir()]
        subdirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old_dir in subdirs[args.keep_latest :]:
            remove_dir_tree(old_dir)
    elif args.mode == "all":
        for entry in sorted(cache_root.iterdir()):
            if entry.name == ".gitkeep":
                continue
            if entry.is_dir():
                remove_dir_tree(entry)
            elif entry.is_file():
                remove_file(entry)
    else:
        raise WorkspaceError(f"Unsupported cleanup mode: {args.mode}")

    return {
        "workspace": str(ws),
        "mode": args.mode,
        "removed_files": removed_files,
        "removed_dirs": removed_dirs,
        "freed_bytes": freed_bytes,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage study-paper workspace, knowledge twin, and lightweight archive."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_check = subparsers.add_parser("check", help="Check workspace initialization state.")
    p_check.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_check.add_argument("--output", required=True, help="Output JSON file path.")

    p_init = subparsers.add_parser("init", help="Initialize study-paper workspace infrastructure.")
    p_init.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_init.add_argument("--language", default="zh", help="Default language (default: zh).")
    p_init.add_argument(
        "--force",
        action="store_true",
        help="Allow initializing a non-empty directory or repairing malformed config.",
    )
    p_init.add_argument("--output", required=True, help="Output JSON file path.")

    p_tshow = subparsers.add_parser("twin-show", help="Read parsed knowledge_twin.md.")
    p_tshow.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_tshow.add_argument("--output", required=True, help="Output JSON file path.")

    p_tchk = subparsers.add_parser("twin-check", help="Check concepts against knowledge_twin.md.")
    p_tchk.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_tchk.add_argument("--concepts", required=True, help="Comma-separated concept list.")
    p_tchk.add_argument("--output", required=True, help="Output JSON file path.")

    p_tup = subparsers.add_parser("twin-upsert", help="Add or update a concept in knowledge_twin.md.")
    p_tup.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_tup.add_argument("--concept", required=True, help="Canonical concept name.")
    p_tup.add_argument("--aliases", default="", help="Comma-separated aliases/abbreviations.")
    p_tup.add_argument("--domain", required=True, help="Concept domain (e.g. RL, NLP, CV).")
    p_tup.add_argument(
        "--level",
        required=True,
        choices=list(ALLOWED_LEVELS),
        help="Mastery level.",
    )
    p_tup.add_argument("--note", required=True, help="Concise one-line memory anchor.")
    p_tup.add_argument("--output", required=True, help="Output JSON file path.")

    p_aidx = subparsers.add_parser("archive-index", help="Read ONLY archive/INDEX.md.")
    p_aidx.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_aidx.add_argument("--output", required=True, help="Output JSON file path.")

    p_ashow = subparsers.add_parser("archive-show", help="Read one archive/<category>.md.")
    p_ashow.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_ashow.add_argument("--category", required=True, help="Category slug or display name.")
    p_ashow.add_argument("--output", required=True, help="Output JSON file path.")

    p_asearch = subparsers.add_parser("archive-search", help="Search archived papers by keyword.")
    p_asearch.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_asearch.add_argument("--query", required=True, help="Search keyword.")
    p_asearch.add_argument("--limit", type=int, required=True, help="Max matches to return.")
    p_asearch.add_argument("--category", default=None, help="Optional category slug filter.")
    p_asearch.add_argument("--output", required=True, help="Output JSON file path.")

    p_aup = subparsers.add_parser("archive-upsert", help="Add or update a paper in archive.")
    p_aup.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_aup.add_argument("--category", required=True, help="Category slug (e.g. rl, llm-reasoning).")
    p_aup.add_argument("--category-name", default=None, help="Display name for category.")
    p_aup.add_argument("--category-scope", default=None, help="Scope note for INDEX.md.")
    p_aup.add_argument("--id", required=True, help="Canonical paper ID (arXiv/DOI/OpenAlex).")
    p_aup.add_argument("--title", required=True, help="Paper title.")
    p_aup.add_argument("--year", required=True, help="Publication year.")
    p_aup.add_argument("--problem", required=True, help="1-2 sentence problem summary.")
    p_aup.add_argument("--method", required=True, help="1-2 sentence method summary.")
    p_aup.add_argument("--output", required=True, help="Output JSON file path.")

    p_clean = subparsers.add_parser("cleanup-cache", help="Clean temporary files under .study-paper/cache/.")
    p_clean.add_argument("--workspace", required=True, help="Workspace directory path.")
    p_clean.add_argument(
        "--mode",
        required=True,
        choices=["pdfs-only", "old", "all"],
        help="Cleanup mode.",
    )
    p_clean.add_argument("--keep-latest", type=int, default=None, help="For --mode old: count to keep.")
    p_clean.add_argument("--paper", default=None, help="Optional paper cache subdirectory slug.")
    p_clean.add_argument("--output", required=True, help="Output JSON file path.")

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    dispatch = {
        "check": cmd_check,
        "init": cmd_init,
        "twin-show": cmd_twin_show,
        "twin-check": cmd_twin_check,
        "twin-upsert": cmd_twin_upsert,
        "archive-index": cmd_archive_index,
        "archive-show": cmd_archive_show,
        "archive-search": cmd_archive_search,
        "archive-upsert": cmd_archive_upsert,
        "cleanup-cache": cmd_cleanup_cache,
    }

    try:
        result = dispatch[args.command](args)
        write_json_output(result, args.output)
        print(f"Success! Result written to: {Path(args.output).expanduser().resolve()}")
    except WorkspaceError as exc:
        err_payload = {"status": "error", "command": args.command, "error": str(exc)}
        try:
            write_json_output(err_payload, args.output)
        except OSError:
            pass
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
