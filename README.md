# master-skill

跨 Agent Harness 通用的个人 Agent Skills 集合仓库，遵循标准 `skills/<skill-name>/SKILL.md` 目录规范，兼容 Antigravity、Claude Code、Codex、Gemini CLI、OpenCode、Cursor 等多种 Agent Harness。

## 已收录 Skills

| Skill | 路径 | 简介 |
| :--- | :--- | :--- |
| `study-paper` | [`skills/study-paper/`](./skills/study-paper/) | 跨 Agent 渐进式论文导读与个人知识库助手（动态知识分身 + 五阶段导读 + 轻量化懒加载归档，零外部 Skill 依赖）。 |

## 快速安装

### 方式一：使用 `npx skills` 一键安装（推荐）

```bash
npx skills add PotatoBoy-MMY/master-skill --skill study-paper
```

### 方式二：手动克隆并复制到指定 Harness 的技能目录

```bash
git clone https://github.com/PotatoBoy-MMY/master-skill.git
cp -R master-skill/skills/study-paper ~/.agents/skills/        # Codex / Antigravity 通用目录
# 或 ~/.claude/skills/ / ~/.gemini/skills/ / ~/.config/opencode/skills/ / ~/.cursor/skills/
```
