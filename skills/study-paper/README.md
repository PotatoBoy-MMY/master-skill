# `study-paper` — 跨 Agent 渐进式论文导读 Skill

`study-paper` 是一个**完全自包含、跨 Agent 通用**的论文精读与个人知识库助手 Skill，遵循通用 `SKILL.md` 规范，可在 Antigravity、Claude Code、Codex、Gemini CLI、OpenCode、DeepSeek Harness、WorkBuddy 等任何支持技能目录的 LLM Agent 中直接运行。

> **当前状态**：按你的要求，本 Skill 仅在当前仓库制作完成，**尚未安装或软链接到全局技能目录**。

---

## 核心特性

1. **严格的激活守卫（不误触发）**：仅当用户显式调用 `study-paper` 或当前工作区已存在 `.study-paper/config.json` 时激活；在普通代码仓库绝不擅自触发。首次在空仓库显式调用时自动初始化基础设施。
2. **「知识分身」动态联动 (`knowledge_twin.md`)**：读前先用 `twin-check` 筛查前置概念；对不熟悉的概念先用大白话讲透，掌握后无感增量记录与升级（`初识 → 理解直觉 → 熟悉细节`）并顺手告知。
3. **五阶段渐进导读**：
   - **Pre-Stage 0**：校验/合法获取完整 PDF（拿不到正文绝不硬讲，直接提示用户提供 PDF）+ 扫盲必要前置概念；
   - **Stage 1（初轮）**：只讲研究背景、痛点、前人思路融合与关键相关文献，绝不提前拆细节；
   - **Stage 2（方法鸟瞰）**：确认值得读后，抛开公式从设计直觉讲清系统全局，并混排论文原图裁剪（PNG）或 Mermaid/ASCII 示意图（严禁调用生图模型）；
   - **Stage 3（按需深潜）**：仅针对用户追问的具体细节展开严谨推导；
   - **Stage 4（尾声补漏 + 轻量化归档）**：适时提醒之前未注意的关键细节，按领域归档极简条目（仅 ID、标题、年份、1–2 句问题与方法）到 `archive/<category>.md` 并刷新 `archive/INDEX.md`。
4. **零外部 Skill 依赖 & 懒加载防撑爆上下文**：论文元信息解析、合法 OA 下载、跨进程文件锁限流（arXiv 3s 单连接、OpenAlex 5 req/s、Crossref Polite Pool）、PDF 文本/章节定位与图片裁剪全部内聚于 `scripts/`。

---

## 目录结构

```text
study-paper/
├── SKILL.md                     # Skill 主指令与激活守卫
├── README.md                    # 说明文档、安装方式、文件改动与问题记录
├── package_skill.py             # 跨 Harness 校验与打包脚本（仅用于构建，不打入分发包）
├── dist/                        # 打包产物（study-paper.skill 与 study-paper.zip）
├── scripts/
│   ├── paper_workspace.py       # 仓库检测/初始化、知识分身、分类归档与缓存清理 (纯标准库)
│   ├── paper_fetch.py           # 元信息解析、合法 OA PDF 获取与相关文献批量检索 (纯标准库)
│   └── paper_pdf.py             # 分页文本提取、章节/图表定位、整页渲染与裁剪 (PEP 723)
├── references/
│   ├── reading_protocol.md      # 渐进导读流程、语言规范、客观性准则与知识分身更新时机
│   ├── workspace_schema.md      # 学习仓库目录格式、Markdown 模板与懒加载规范
│   └── api_rate_limits.md       # arXiv / OpenAlex / Crossref 官方速率限制与合法边界
└── tests/
    └── test_study_paper.py      # 单元测试与合成 PDF 端到端测试
```

---

## 打包与跨 Harness 安装使用

### 方式一：一键打包为跨 Harness 分发包
在仓库根目录运行打包脚本（纯标准库，会自动校验 `SKILL.md` frontmatter、相对链接、脚本语法，并解压实跑自检）：
```bash
uv run package_skill.py
# 或
python3 package_skill.py
```
运行后会在 `dist/` 下生成两份内容完全一致、已清理缓存与测试文件的干净归档（顶层目录均为 `study-paper/`）：
- **`dist/study-paper.skill`**：适用于支持直接上传/导入 `.skill` 包的 Agent Harness（如 Claude Desktop / Claude.ai、WorkBuddy、OpenClaw 等）。
- **`dist/study-paper.zip`**：适用于支持 `.zip` 导入或直接解压到技能目录的任意 Harness。

### 方式二：解压安装到常见 Agent Harness
将 `dist/study-paper.zip`（或 `dist/study-paper.skill`）直接解压到对应 Harness 的全局或项目级 `skills/` 目录即可：
- **Codex / Antigravity 通用技能目录**：`unzip dist/study-paper.zip -d ~/.agents/skills/`
- **Antigravity 全局发现目录**：`unzip dist/study-paper.zip -d ~/.gemini/config/skills/`
- **Claude Code**：`unzip dist/study-paper.zip -d ~/.claude/skills/`
- **Gemini CLI**：`unzip dist/study-paper.zip -d ~/.gemini/skills/`
- **OpenCode**：`unzip dist/study-paper.zip -d ~/.config/opencode/skills/`
- **Cursor**：`unzip dist/study-paper.zip -d ~/.cursor/skills/`
- **项目级安装（仅对单个学习仓库生效）**：`unzip dist/study-paper.zip -d <你的学习仓库>/.agents/skills/`（或 `.claude/skills/`）

> 也可以不打包，直接将 `SKILL.md`、`README.md`、`references/`、`scripts/` 复制或软链接到上述目录的 `study-paper/` 子目录中。

### 方式三：运行测试验证
- 离线运行纯标准库核心测试：
  ```bash
  uv run --offline --no-project python3 -m unittest discover -s tests -v
  ```
- 运行含 `paper_pdf.py`（`pdfplumber`、`pypdfium2`、`pillow`）在内的完整验证（需先缓存一次依赖）：
  ```bash
  uv run --with pdfplumber --with pypdfium2 --with pillow python3 -m unittest discover -s tests -v
  ```

---

## 文件新增与改动记录 (Changelog)

| 日期 | 文件 | 操作 | 说明 |
| :--- | :--- | :--- | :--- |
| 2026-12-02 | `scripts/paper_workspace.py` | 新增 | 实现仓库初始化守卫 (`check`/`init`)、知识分身读写 (`twin-show`/`twin-check`/`twin-upsert`)、懒加载分类归档 (`archive-index`/`archive-show`/`archive-search`/`archive-upsert`) 与缓存清理 (`cleanup-cache`)。 |
| 2026-12-02 | `scripts/paper_fetch.py` | 新增 | 实现纯标准库论文元信息解析 (`resolve`)、合法 OA PDF 下载与 `%PDF-` 校验 (`fetch-pdf`)、以及前人关键参考文献批量拉取 (`related`)，内置跨进程文件锁限流。 |
| 2026-12-02 | `scripts/paper_pdf.py` | 新增 | 基于 PEP 723 (`pdfplumber`, `pypdfium2`, `pillow`) 实现带页码/行号映射的文本提取、章节定位、Figure/Table 题注与建议裁剪框识别、整页渲染与归一化坐标高清裁剪。 |
| 2026-12-02 | `references/reading_protocol.md` | 新增 | 编写 Pre-Stage 0 至 Stage 4 渐进导读协议、术语门控、客观评价改写表、掌握程度分级及跨 Agent 配图规范。 |
| 2026-12-02 | `references/workspace_schema.md` | 新增 | 编写学习仓库目录规范、`knowledge_twin.md` 与 `archive/` 模板及懒加载保护规则。 |
| 2026-12-02 | `references/api_rate_limits.md` | 新增 | 记录 arXiv / OpenAlex / Crossref 官方速率限制、可选 `~/.env` 变量说明与 HTTP 错误处理策略。 |
| 2026-12-02 | `SKILL.md` | 新增 | 编写 `study-paper` Skill 入口指令、YAML frontmatter 激活守卫、工作流与全部脚本命令参考。 |
| 2026-12-02 | `tests/test_study_paper.py` | 新增 | 编写覆盖工作区守卫、知识分身、归档去重、离线解析限流、Skill 结构完整性与合成 PDF 端到端测试。 |
| 2026-12-02 | `README.md` | 新增并更新 | 创建项目说明、跨 Agent 安装指南、文件改动记录，并补充实测验证状态与已知限制。 |
| 2026-12-02 | `实验用文件夹/.agents/skills/study-paper/` | 新增 | 将 `SKILL.md`、`README.md`、`references/`、`scripts/` 复制到实验目录的标准项目级技能路径，模拟用户首次下载 Skill 到空文件夹的场景。 |
| 2026-12-02 | `scripts/paper_workspace.py`、`tests/test_study_paper.py`、`实验用文件夹/.agents/skills/study-paper/` | 修改并同步 | 将常见 Agent 项目级配置目录（`.agents`、`.agent`、`_agents`、`_agent`、`.claude`、`.gemini`、`.codex`、`.opencode`、`.cursor`、`.windsurf`）加入 `BENIGN_ENTRIES`，补充对应单测，并同步更新主目录与实验文件夹两份副本。 |
| 2026-12-02 | `实验用文件夹/`（`.study-paper/`、`knowledge_twin.md`、`archive/INDEX.md`、`.gitignore`、`README.md`） | 初始化 | 通过实验副本中的 `paper_workspace.py init` 完成首次学习仓库初始化。 |
| 2026-12-04 | `SKILL.md` | 修改 | 在 `Dependencies` 中补充跨 Harness 路径说明，明确 `./scripts/...` 相对于 Skill 安装目录、`--workspace .` 指向用户学习仓库，避免全局安装后在其他工作区调用脚本时路径解析出错。 |
| 2026-12-04 | `package_skill.py`、`dist/study-paper.skill`、`dist/study-paper.zip` | 新增 | 新增纯标准库校验与打包脚本，生成不含测试/实验/缓存垃圾文件的标准 `.skill` 与 `.zip` 分发包，并在打包后自动解压执行 `paper_workspace.py check` 冒烟验证。 |
| 2026-12-04 | `README.md` | 更新 | 补充跨 Harness 打包命令、`.skill`/`.zip` 解压安装指南、目录结构及本次改动与注意事项记录。 |

---

## 已知问题与注意事项 (Known Issues & Limitations)

1. **`paper_pdf.py` 的新环境首次运行依赖**：在尚未缓存 `pdfplumber`、`pypdfium2`、`pillow` 的全新机器上，首次通过 `uv run scripts/paper_pdf.py` 执行时需要联网拉取这 3 个包（本机已完成 `uv` 缓存，现已可离线运行）。
2. **纯扫描版 PDF 限制**：对于没有内嵌文本层的扫描版 PDF，`paper_pdf.py extract` 会标记 `likely_scanned_pdf: true`，此时无法直接依赖文本检索，需通过 `render-pages` 渲染整页图片由多模态 Agent 阅读。
3. **非 OA 付费墙论文**：`paper_fetch.py` 严格遵守合法开放获取原则，遇到付费墙或无 OA 副本的论文会返回 `pdf_unavailable`，需用户手动提供本地 PDF。
4. **联网 API 未在当前自动化单测中实测**：`tests/test_study_paper.py` 中的 8 个用例（含合成 PDF 的提取、页面渲染、归一化坐标裁剪以及工作区守卫、知识分身、分类归档去重、本地 PDF 校验和文件锁限流）已全部通过；针对外部在线 API（arXiv / OpenAlex / Crossref）的真实网络抓取未包含在离线单测中，实际使用前建议用一篇真实 arXiv 论文（如 `2402.03300`）跑一次端到端实测。
5. **（已修复）项目级技能目录被 `check` 误判为非空**：此前 `scripts/paper_workspace.py` 的 `BENIGN_ENTRIES` 未包含 `.agents` 等目录；现已补充常见 Agent 配置目录，将 Skill 放进空文件夹的 `.agents/skills/study-paper/` 后 `check` 会正确返回 `uninitialized_empty`。
6. **打包产物与开发文件分离**：`package_skill.py`、`tests/`、`实验用文件夹/`、`__pycache__/` 与 `.DS_Store` 不会被打入 `dist/study-paper.skill` 和 `dist/study-paper.zip`；若后续修改了 `SKILL.md`、`references/` 或 `scripts/`，需重新运行 `python3 package_skill.py` 刷新分发包。
