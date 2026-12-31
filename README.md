# translation-workflow

面向人文社科、哲学理论、学术论文与思想随笔的 **AI 辅助精译工作流**（Agent Skills ＋ 零依赖 Python 确定性质检工具链）。

与常见的“批量调 API 翻译整本电子书/技术文档”不同，这套工作流专为**认真精读、学术引用、公开发表**的长文翻译设计：**规程管语域、可核性与去 AI 味，确定性脚本管机械质检**（对照 diff、注号连续、术语漂移、数字与语种体量比、发表版格式与内部信息防泄漏）。

---

## 核心特性

- **双轨骨架（轻量轨 / 重型轨）**：
  - **轻量轨（默认）**：日常单篇 / 自读 / 博客自译，仅建 3 个文件（`译文_` + 单表 `术语表_` + 精简 `笔记_`），不强建 `README` 与逐段对照。
  - **重型轨（`--track full`）**：整书 / 论文 / 正式发表 / 学术引用，按需叠加 `对照_`、`README.md`、空白新会话盲审与纯净发表版 PDF。
- **甲 / 乙 / 丙三档分级**：速览（甲）、自读全译（乙，译注从宽）、发表版（丙，零行内标记、注释 ≤3、版权核查）严格分流。
- **多语种支持**：除英↔中外，内置日→中 / 中→日双向专项避坑指南（`skills/translation/references/ja-notes.md`）与自动语种体量比核对。
- **零第三方依赖 Python 工具链**（Python 3.9+ 标准库即可运行）：
  - `tools/new_project.py`：一键生成轻量轨或重型轨项目骨架；
  - `tools/transqa.py`：6 项确定性质检（对照 diff、注号、术语、数字、结构/体量比、发表版格式与内部词防泄漏）；
  - `tools/termbank.py`：跨项目术语库（支持跨项目同名异译主动提示）；
  - `tools/finish_project.py`：一键收尾（串联 `transqa` + `termbank check` + 登记检查 + 可选 `--sync` 术语库同步）。

---

## 目录结构

```text
translation-workflow/
├── skills/
│   ├── translation/           # 主翻译技能（SKILL.md + references/）
│   └── pun-translation/       # 双关 / 谐音 / 文化梗专项技能
├── tools/                     # 零依赖 Python 质检与工程脚本
│   ├── new_project.py         # 双轨脚手架
│   ├── finish_project.py      # 一键收尾与同步
│   ├── transqa.py             # 六项确定性质检
│   └── termbank.py            # 跨项目术语库
├── templates/                 # Markdown 模板 + 纯净发表版 PDF 脚本骨架
├── projects/                  # 你的翻译项目目录（可用 TRANSLATION_PROJECTS_DIR 覆盖）
└── glossary/                  # 跨项目术语库输出目录（terminology.csv）
```

---

## 快速上手

### 1. 接入你的 AI 工具

- **Antigravity / Claude Code / Cursor / Codex**：将 `skills/translation` 和 `skills/pun-translation` 链接或复制到对应工具的 `skills/` 目录即可自动加载。
- **纯网页版大模型（ChatGPT / Claude / Gemini）**：直接把 `skills/translation/SKILL.md` 作为 Project Instructions / 系统提示词使用。

### 2. 新建一个翻译项目

```bash
# 默认轻量轨（3 文件：译文 + 术语表 + 精简笔记）
python tools/new_project.py --name "2026-01_my-essay" --title "My Essay"

# 重型轨（整书 / 论文 / 学术引用：额外建对照与 README）
python tools/new_project.py --name "2026-01_my-book" --title "My Book" --track full
```

### 3. 一键收尾质检与术语入库

```bash
# 质检 + 跨项目术语异译检查
python tools/finish_project.py --project "projects/2026-01_my-essay"

# 质检通过（0 ERROR）后同步写入跨项目术语库 glossary/terminology.csv
python tools/finish_project.py --project "projects/2026-01_my-essay" --sync

# 无对照项目补跑源文年份/数字/体量比核对
python tools/finish_project.py --project "projects/2026-01_my-book" --source "path/to/source_dir" --sync
```

### 4. 跨项目查旧译

```bash
python tools/termbank.py render --scope "2026-01"
```

---

## 许可

MIT License. 详见 [LICENSE](LICENSE)。
