# 学习仓库目录结构与数据规范 (Workspace Schema)

`study-paper` 绑定并维护一个轻量的本地 Markdown 学习仓库，所有结构化读写均由 `scripts/paper_workspace.py` 完成。

---

## 一、标准目录布局

```text
<study-repo>/
├── .study-paper/
│   ├── config.json           # 仓库初始化标记（也是自动激活守卫文件）
│   └── cache/                # 临时 PDF、提取文本与裁剪图片缓存（已被 .gitignore 忽略）
│       ├── .gitkeep
│       └── <paper-slug>/
│           ├── paper.pdf
│           └── processed/
│               ├── fulltext.txt
│               ├── manifest.json
│               ├── pages/
│               └── figures/
├── .gitignore                # 自动忽略 .study-paper/cache/ 与 .DS_Store
├── README.md                 # 仓库说明（若原本已存在则绝不覆盖）
├── knowledge_twin.md         # 「知识分身」：已掌握概念与偏好
└── archive/
    ├── INDEX.md              # 分类归档总目录（懒加载入口）
    └── <category>.md         # 按领域分类的极简论文条目
```

---

## 二、核心文件格式

### 1. `.study-paper/config.json`
用于标识该目录已受 `study-paper` 管理。**其他非学习仓库只要不存在此文件，且用户未显式调用 `study-paper`，Skill 绝不得自动触发。**

```json
{
  "schema_version": "1.0",
  "skill": "study-paper",
  "created_at": "2026-12-02",
  "language": "zh",
  "cache_dir": ".study-paper/cache",
  "knowledge_twin": "knowledge_twin.md",
  "archive_dir": "archive",
  "archive_index": "archive/INDEX.md"
}
```

### 2. `knowledge_twin.md`
采用三段式轻量 Markdown，既方便人类直接阅读修改，也能被 `paper_workspace.py` 精确解析与原子增量更新：

```markdown
# 知识分身 (Knowledge Twin)

## 通用默认已知（无需解释）
- LLM
- AI
- GPU
- CPU
- API
- PDF
- Token

## 已掌握概念（Mastered）
| 概念 | 别名/缩写 | 领域 | 掌握程度 | 一句话锚点 | 更新日期 |
| --- | --- | --- | --- | --- | --- |
| GRPO | Group Relative Policy Optimization | RL | 理解直觉 | 用组内多个采样输出的相对奖励替代 Critic 价值网络来做策略更新 | 2026-12-02 |

## 表达与术语偏好
- 前期优先用大白话、类比与直觉解释，避免堆砌学术黑话
- 仅在用户追问具体原理或公式时切换严谨专业表述
- 客观中立评价论文工作，不吹不贬
```

### 3. `archive/INDEX.md`（懒加载总入口）

```markdown
# 论文归档索引 (Paper Archive Index)

## 分类目录
| 分类目录 | 文件 | 篇数 | 范围说明 |
| --- | --- | --- | --- |
| 强化学习 | `rl.md` | 1 | RLHF、GRPO、PPO、策略优化与奖励建模 |
```

### 4. `archive/<category>.md`（极简归档条目）
**严格禁止存入论文正文、整段摘要复制或大篇幅笔记**，每篇仅保留 4 行紧凑字段：

```markdown
# 强化学习

> 范围：RLHF、GRPO、PPO、策略优化与奖励建模

### DeepSeekMath: Pushing the Limits of Mathematical Reasoning in Open Language Models (2024)
- **ID**: `arXiv:2402.03300`
- **问题**: 现有开源模型数学推理能力受限于高质量预训练语料不足及传统 PPO 训练显存开销过大。
- **方法**: 构建 120B 数学语料进行持续预训练，并提出去掉独立 Critic 模型的 GRPO 算法，通过同组采样均值作为基线进行策略优化。
- **归档日期**: 2026-12-02
```

---

## 三、懒加载与上下文保护规则

1. **平时不读归档正文**：普通论文导读对话中，**禁止**全量扫描或读取 `archive/*.md`。
2. **三步按需检索**：
   - 仅当用户主动询问过往论文关联、或讲解新论文需要对比同方向前作时，先运行 `archive-index`（仅读取 `INDEX.md`）。
   - 确认目标分类后，只对该分类执行 `archive-show --category <slug>` 或精确关键词 `archive-search --query ... --limit 5`。
   - 若需要展开某篇旧作的具体做法（而非只提一嘴对比），按归档中的 `ID` 现场调用 `paper_fetch.py` 现查原文，不在本地仓库长期囤积 PDF。
3. **缓存清理**：
   - 论文导读收尾或完成归档后，运行 `cleanup-cache --mode pdfs-only` 删除临时 PDF（保留裁剪图若文档中仍在引用），或用 `--mode old --keep-latest 2` 定期清理旧工作缓存。
