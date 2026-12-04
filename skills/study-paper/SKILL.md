---
name: study-paper
description: >-
  Guided, progressive academic paper reading companion bound to a local study
  repository with a dynamic Knowledge Twin (`knowledge_twin.md`) and lightweight
  categorized archive (`archive/INDEX.md`). ACTIVATION GUARD: Activate ONLY when
  (1) the user explicitly invokes `study-paper` (e.g. `/study-paper` or asks to
  initialize/use the paper-reading repository), OR (2) `.study-paper/config.json`
  already exists in the current workspace. NEVER auto-activate in unrelated
  codebases or uninitialized directories.
---

# Study Paper Companion (`study-paper`)

## Overview

`study-paper` 是一个**完全自包含、跨 Agent 通用**（支持 Antigravity、Claude Code、Codex、Gemini CLI、OpenCode、DeepSeek Harness、WorkBuddy 等所有遵循 `SKILL.md` 规范的 LLM Agent）的渐进式论文导读与个人知识库助手。

它围绕“**个人知识分身 + 分层渐进讲解 + 轻量化懒加载归档**”设计：
1. 先检查绑定仓库里的 `knowledge_twin.md`，遇到你不熟的前置基础概念先用大白话讲明白，掌握后无感记录；
2. 初轮只讲背景、痛点、前人思路与关键相关文献，绝不抢跑拆细节；
3. 确认值得读后再从设计直觉鸟瞰系统全局，配合论文原图裁剪（PNG）与 Mermaid/ASCII 图示；
4. 只在你追问具体细节时才切入严谨专业推导；收尾时适时补漏提醒，并按领域写入极简分类归档。

详细规则见：
- [渐进式导读协议](./references/reading_protocol.md)
- [学习仓库结构与规范](./references/workspace_schema.md)
- [API 速率限制与合法获取策略](./references/api_rate_limits.md)

## Dependencies

**无任何外部 Skill 或插件依赖**（100% 自包含）。仅需终端具备 `uv`（推荐，会自动通过 PEP 723 隔离拉取 `paper_pdf.py` 所需 PDF 解析库）或 Python 3.10+。

> **跨 Harness 路径说明**：下文中所有 `./scripts/...` 与 `./references/...` 均相对于**本 `SKILL.md` 所在的 Skill 安装目录**（例如 `~/.agents/skills/study-paper` 或 `~/.claude/skills/study-paper`）；而 `--workspace .` 始终指向**用户当前打开的学习仓库目录**。在不同 Agent Harness 中执行脚本时，请用本 Skill 的实际目录路径拼接 `scripts/*.py`。

## Activation & Initialization Guard (Step 0)

每次进入流程前，**必须**先检查当前工作区状态：

```bash
uv run ./scripts/paper_workspace.py check --workspace . --output /tmp/sp_check.json
```

严格按返回 JSON 中的 `status` 决策：

| `status` | 是否被用户显式调用 `study-paper`？ | 必须执行的动作 |
| :--- | :--- | :--- |
| **`initialized`** | 任意（显式或自动） | 直接进入下方 **Pre-Stage 0**，开始或继续读论文。 |
| **`uninitialized_empty`** | **是**（显式调用） | 自动运行 `init` 创建基础设施（`.study-paper/config.json`、`knowledge_twin.md`、`archive/INDEX.md`、`.gitignore`），随后继续 Pre-Stage 0。 |
| **`uninitialized_empty`** | **否**（未显式调用） | **禁止静默初始化或接管流程**；仅当用户明确同意或显式调用时才执行 `init`。 |
| **`uninitialized_non_empty`** | **是**（显式调用） | 列出 `non_benign_entries` 并停下来提醒用户：当前目录包含非空文件，询问是切换到一个空文件夹，还是确认在此 `--force` 初始化。 |
| **`uninitialized_non_empty`** | **否**（未显式调用） | **立即安静退出，绝不干预该项目的正常对话**。 |
| **`corrupted`** | 任意 | 告知缺失或损坏的 `missing_files` / `config_error`，询问用户是否用 `init --force` 修复（`init` 绝不覆盖已有 `knowledge_twin.md` 与 `archive/INDEX.md`）。 |

## Quick Start

1. 在空学习仓库首次显式调用初始化并准备读论文：
```bash
uv run ./scripts/paper_workspace.py init --workspace . --output /tmp/sp_init.json
```
2. 拉取或校验论文 PDF（支持本地 PDF、arXiv ID/URL、DOI、OpenAlex ID 或标题）：
```bash
uv run ./scripts/paper_fetch.py fetch-pdf --query "2402.03300" --download-dir ./.study-paper/cache --output /tmp/sp_fetch.json
```
3. 提取分页文本、章节索引与图表位置（并渲染含图页面以便裁剪）：
```bash
uv run ./scripts/paper_pdf.py extract --pdf ./.study-paper/cache/arxiv_2402.03300/paper.pdf --out-dir ./.study-paper/cache/arxiv_2402.03300/processed --render-figure-pages --output /tmp/sp_extract.json
```

## Progressive Reading Workflow (Stages 0 → 4)

严格遵循由浅入深的多轮节奏（详见 [reading_protocol.md](./references/reading_protocol.md)）：

1. **Pre-Stage 0：拿全文 + 扫盲前置概念**
   - 运行 `paper_fetch.py fetch-pdf`。**若返回 `status: "pdf_unavailable"`（如遇付费墙），必须停下来直接告诉用户：未拿到正文 PDF，请提供本地 PDF 文件后再讲；严禁只凭摘要硬讲，也严禁使用任何影子库。**
   - 运行 `paper_pdf.py extract --render-figure-pages`。通过 `manifest.json` 的 `sections` 与 `page_line_ranges` 按需读取 `fulltext.txt` 对应片段（禁止一次性读完整篇长文撑爆上下文）。
   - 提取论文核心前置概念，运行 `paper_workspace.py twin-check`。对 `unknown` 且影响初轮理解的概念，先用大白话+生活类比讲清楚；用户听懂后无感运行 `twin-upsert` 记入 `knowledge_twin.md`，并在回复末尾顺手带一句告知。
2. **Stage 1：初轮导读（仅背景、痛点与相关文献）**
   - 可选运行 `paper_fetch.py related --limit 8` 获取最关键前人文献；若需关联自己以前读过的同方向论文，先运行 `archive-index` 再按需查阅单类归档。
   - 只讲清 4 点：**研究背景与要解决的问题**、**前人方法为什么不行**、**本文综合借用了哪些前人思想**、**2–4 篇关键相关文献**。
   - **禁止**在初轮拆解具体系统内部设计、公式或实验细节。结尾询问用户是否值得继续往下看方法。
3. **Stage 2：方法鸟瞰（设计直觉 + 图示）**
   - 仅当用户决定展开读后进入本阶段。先抛开公式、超参和底层实现，从**设计直觉**讲清楚“整个系统大致怎么设计出来、主链路怎么走”。
   - 在合适位置用 `paper_pdf.py crop` 裁剪原论文系统图（PNG），或手写 Mermaid / ASCII 流程示意图混合在文本中。**绝不调用生图模型**。
   - 随着理解推进，无感调用 `twin-upsert` 新增或将概念升级为 `理解直觉`。
4. **Stage 3：按需深潜（针对提问展开技术细节）**
   - 只针对用户点名的具体模块、公式、训练技巧或实验展开。此时允许切换为**严谨、精确的专业学术表述**，并用 `paper_pdf.py` 定点取证（必要时裁剪实验图/表格辅助）。
   - 吃透细节后，无感调用 `twin-upsert` 将对应概念升级为 `熟悉细节`。
5. **Stage 4：尾声补漏 + 轻量化归档 + 缓存清理**
   - 当用户读得差不多时（切忌过早抢跑），适时温和提醒 1–3 个之前未聊到但关键的技术细节或局限边界。
   - 运行 `archive-index` 查看已有分类后，调用 `archive-upsert` 将论文以极简条目（仅 ID、标题、年份、1–2 句问题与方法）写入 `archive/<category>.md`；随后调用 `cleanup-cache --mode pdfs-only` 清理临时 PDF，并在回复末尾顺手告知用户。

## Cross-Cutting Rules

- **语言与术语门控**：前期尽量用用户日常语言、少用学术黑话；缩写只限 `knowledge_twin.md` 默认已知（如 `LLM`）或经 `twin-check` 确认用户已掌握的概念，其余必须附大白话解释。
- **绝对客观中立**：禁止情绪化夸赞（如“惊艳/碾压/突破性”）或贬低（如“水论文/缝合怪”），只陈述具体的机制差异、定量表现与适用代价。
- **无感动态更新**：`twin-upsert` 与 `archive-upsert` 应在合适时机自动执行，结束后用一两句轻描淡写告知用户即可，不反复弹窗打断阅读。
- **归档懒加载**：日常对话绝不读取 `archive/*.md`；只有明确需要对比旧文或联想相关工作时，才先读 `archive/INDEX.md`（`archive-index`），再按需读单一分类（`archive-show` / `archive-search`），要看旧文细节则按 ID 用 `paper_fetch.py` 现查原文。

## Utility Scripts

所有脚本位于 `./scripts/`，均遵循“结果写 `--output` JSON、stdout 仅输出单行状态、错误退出码 `1`”规范：

### 1. [paper_workspace.py](./scripts/paper_workspace.py)（纯标准库）
- `check --workspace <dir> --output <json>`：检测仓库状态（`initialized` / `uninitialized_empty` / `uninitialized_non_empty` / `corrupted`）。
- `init --workspace <dir> [--language zh] [--force] --output <json>`：初始化基础设施。
- `twin-show --workspace <dir> --output <json>`：读取完整知识分身。
- `twin-check --workspace <dir> --concepts "A,B,C" --output <json>`：批量核对已知/未知概念。
- `twin-upsert --workspace <dir> --concept <name> [--aliases "a,b"] --domain <domain> --level <初识|理解直觉|熟悉细节> --note <one_line> --output <json>`：无感新增或升级概念。
- `archive-index --workspace <dir> --output <json>`：只读 `archive/INDEX.md`。
- `archive-show --workspace <dir> --category <slug_or_name> --output <json>`：只读单个分类文件。
- `archive-search --workspace <dir> --query <kw> --limit <N> [--category <slug>] --output <json>`：关键词检索归档（`--limit` 必填）。
- `archive-upsert --workspace <dir> --category <slug> [--category-name <name>] [--category-scope <scope>] --id <id> --title <title> --year <YYYY> --problem <text> --method <text> --output <json>`：写入/去重更新极简归档并刷新 `INDEX.md`。
- `cleanup-cache --workspace <dir> --mode <pdfs-only|old|all> [--keep-latest N] [--paper <slug>] --output <json>`：安全清理 `.study-paper/cache/`。

### 2. [paper_fetch.py](./scripts/paper_fetch.py)（纯标准库）
- `resolve --query <input> --limit <N> --output <json>`：解析元信息（`--limit` 必填）。
- `fetch-pdf --query <input> --download-dir <dir> [--copy-local] --output <json>`：校验本地 PDF 或从合法 OA 源下载。
- `related --query <input> --limit <N> --output <json>`：批量获取核心被引用/相关工作（`--limit` 必填）。

### 3. [paper_pdf.py](./scripts/paper_pdf.py)（PEP 723：`pdfplumber`, `pypdfium2`, `pillow`）
- `extract --pdf <path> --out-dir <dir> [--render-figure-pages] [--extract-rasters] [--page-dpi 150] --output <json>`：提取带页码与行号映射的 `fulltext.txt`、章节目录、图表题注与建议裁剪坐标。
- `render-pages --pdf <path> --pages "1,2,4-6" --out-dir <dir> [--dpi 150] --output <json>`：渲染指定页为 PNG。
- `crop --pdf <path> --page <N> --box <x0,y0,x1,y1> --out-image <path.png> [--dpi 250] [--pad 0.01] --output <json>`：按归一化 `[0,1]` 坐标裁剪原论文图示。

## Rate Limiting & Lawful Access

- `paper_fetch.py` 使用基于临时文件锁和 `time.monotonic()` 的跨进程限流：arXiv **1 req / 3s（单连接串行）**、OpenAlex **5 req/s**、Crossref **1 req/s（配置 `USER_EMAIL` 后 0.35s 间隔）**、其他 OA 源 **1 req/s**。
- 可在 `~/.env` 中可选配置 `OPENALEX_API_KEY` 与 `USER_EMAIL`（均非必需，无配置时完全可用）。详见 [api_rate_limits.md](./references/api_rate_limits.md)。

## Common Mistakes

1. **未检查仓库就自动激活**：在普通代码库中用户只是随便贴了一篇论文链接讨论，千万不要擅自触发或创建 `knowledge_twin.md`；必须严格遵守 Activation Guard。
2. **初轮剧透全部细节 / 没拿到 PDF 硬讲**：Stage 1 严禁展开架构公式与实现细节；遇付费墙拿不到 PDF 时必须停下来向用户索要 PDF。
3. **一次性读取整篇 `fulltext.txt` 或全部 `archive/*.md`**：务必先看 `manifest.json`（`sections`）和 `archive/INDEX.md`，按阶段懒加载，避免撑爆上下文。
