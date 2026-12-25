# textbook-pipeline

> 大学教材 PDF 处理流程：找书 → 校验 → 转 Markdown → 按章节拆分 → 自动归档到教材库并生成可检索目录。

这是一个 DeepSeek Harness（DSH）skill，核心脚本 `scripts/textbook.py` 也可以独立作为命令行工具使用。

## 功能

- 查找并下载教材 PDF，校验 `content-type` 与 `%PDF` 文件头
- 读取 PDF 书签目录，给出建议拆分级别，并识别扫描件
- 将 PDF 转为 Markdown，并按章节拆分
- 单章默认限制 60,000 字符，过大时自动拆分为 `_p2`、`_p3` 分片，方便上传到网页版 AI 对话
- 按学科自动归档到 `教材库/`，同步生成可检索的 `目录.md`、`目录.json`
- 可选同时输出每章 PDF（`--formats md,pdf`）
- 支持关键词检索、自定义分类规则

## 仓库结构

```text
textbook-pipeline/
├── SKILL.md                  # skill 主说明（AI 执行时读取）
├── references/
│   ├── sources.md            # 教材来源、检索式与验证
│   └── conversion.md         # 转换后端对比与故障排查
├── scripts/
│   └── textbook.py           # 核心命令行脚本
├── README.md
└── .gitignore
```

## 安装

1. 将本仓库克隆到你的 DSH skills 目录（下面是项目级目录的示例）：

   ```bash
   git clone https://github.com/Grane1218/textbook-pipeline.git .dsh/skills/textbook-pipeline
   ```

2. 安装依赖：

   ```bash
   python -m pip install pymupdf4llm pypdf
   ```

   如需 OCR、公式或复杂版面，可再安装 `marker-pdf` 等可选后端，见 [references/conversion.md](references/conversion.md)。

3. 检查环境：

   ```bash
   python scripts/textbook.py doctor
   ```

## 快速开始

```bash
# 查看 PDF 书签目录与建议拆分级别
python scripts/textbook.py toc "./books/book.pdf"

# 转换 + 按章节拆分 + 自动归档
python scripts/textbook.py chapters "./books/book.pdf" --level 1

# 检索教材库
python scripts/textbook.py library --find 线性
```

默认输出到当前目录的 `教材库/`：

```text
教材库/
├── 目录.md              # 总目录：分类 / 书名 / 页数 / 章数 / 字符数 / 位置
├── 目录.json            # 机器可读的总目录
└── 数学/
    ├── 目录.md
    └── 线性代数 第5版/
        ├── 01_第一章 行列式.md
        ├── 02_第二章 矩阵.md
        ├── index.md     # 章节/页码/字符数清单
        ├── manifest.json
        └── pdf/         # 仅 --formats 含 pdf 时
```

## 子命令

| 命令 | 作用 |
|---|---|
| `doctor` | 检查可用的 PDF / Markdown 后端 |
| `toc <pdf> [--json]` | 列出书签目录、建议拆分级别，并检测扫描件 |
| `chapters <pdf>` | 按章节拆分并自动归档（主命令） |
| `convert <pdf> -o <file.md>` | 整本文档转换成一个 Markdown 文件 |
| `download <url> -o <pdf>` | 下载 PDF 并校验文件头 |
| `library [root]` | 重建并查看教材库目录，可按关键词检索 |

常用参数：

- `--level N`：拆分级别；`--max-chars`：单个 Markdown 字符上限（默认 60000）
- `--category 数学`：手动指定分类；`--flat`：不分类，按 `<目录>/<书名>/` 输出
- `--formats md,pdf`：同时输出每章 PDF；`--pages-per-chunk 20`：无书签时按固定页数拆分
- `--dry-run`：只查看计划；`--overwrite`：覆盖该书上一轮生成的输出

完整流程、参数和失败分支见 [SKILL.md](SKILL.md)。

## 文档

- [SKILL.md](SKILL.md) — skill 主说明与完整操作流程
- [references/sources.md](references/sources.md) — 教材来源、检索式与下载前后检查
- [references/conversion.md](references/conversion.md) — 转换后端对比、切换方式与常见故障

## 合规

只从公开、合法或用户有权访问的来源获取教材；不绕过付费墙、不破解 DRM、不自动抓取需要登录的资源。版权责任由使用者承担。
