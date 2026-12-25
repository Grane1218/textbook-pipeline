---
name: textbook-pipeline
description: 大学教材 PDF 处理流程：找书、校验、转 Markdown、按书签或页数拆成章节，自动按学科归档到教材库并生成可检索目录。Use when the user wants a university textbook as PDF, wants a PDF converted into Markdown/text for uploading to DeepSeek web chat, wants a PDF split into chapters (one file or folder per chapter), or wants converted textbooks filed into a searchable library (教材库). Covers locating the book, verifying the file, converting to Markdown, splitting by bookmarks, auto-classifying into a library, and reporting per-chapter sizes.
---

# 教材 PDF：获取 → 转 Markdown → 按章节拆分

目标：给用户一本教材，输出一堆可直接上传 DeepSeek 网页版的章节 Markdown 文件，按学科自动归档进教材库，并报告每章大小。

本 skill 自带脚本 `scripts/textbook.py`（下文记作 `T`）。调用方式：

```bash
python "<skill-dir>/scripts/textbook.py" <子命令> ...
```

路径含中文或空格时必须加引号。先跑一次 `doctor` 确认依赖。

## 0. 先确认三件事

1. **书**：书名、作者/出版社/版次（越具体越不会拿错书）。
2. **存放位置**：默认存进当前目录的 `./教材库`（自动按学科分类），问用户是否换库位置或指定分类。
3. **用途**：只转 Markdown，还是也要保留章节 PDF。

不要在没有书名的情况下瞎猜；同名教材版本差异很大，先问清楚版次。

## 1. 找 PDF

按优先级尝试（详见 `references/sources.md`）：

1. LibGen / Anna's Archive 的直链镜像；
2. Z-Library、鸠摩搜索等聚合站（多数需要登录或网盘，只把链接给用户）；
3. 出版社/作者公开的样章、开放课件（OpenStax 等）。

检索式示例（用 web_search，多语言各试一次）：

```text
"书名" 作者 filetype:pdf
site:libgen.is 书名
书名 作者 第N版 pdf 下载
书名 作者 教材 pdf 百度网盘
```

**下载规则**：

- 只有拿到**直接指向 PDF 的 HTTP(S) 链接**才自动下载，用：

  ```bash
  python "<skill-dir>/scripts/textbook.py" download "<url>" -o "./books/<书名>.pdf"
  ```

  下载后确认 `content-type` 是 `application/pdf`、文件头是 `%PDF`、体积合理（教材通常 5–200 MB）。
- 遇到网盘、需要登录、需要关注公众号、要积分的链接：**不要**尝试自动化，把这些链接列给用户，让用户自己下载后放到 `./books/`，然后继续下一步。
- 找不到任何来源时，如实说明，并给出 2–3 个候选站点让用户自行处理。

**验证拿到的书是否正确**：打开目录页（`T convert book.pdf -o tmp.md --pages 1-8`），核对书名、版次、作者、章节标题。版次不对就换文件，不要将错就错。

## 2. 识别结构

```bash
python "<skill-dir>/scripts/textbook.py" toc "./books/book.pdf"
```

读输出并判断：

- **有书签**：记住「建议拆分级别 L1/L2」和章节数，向用户确认这个粒度（L1 通常是「章」，L2 是「节」）。
- **提示扫描件**（平均字符/页 < 30）：先告诉用户，这本书需要 OCR；没有 OCR 时不要继续转换，见「失败分支」。
- **没有书签**：转成按固定页数拆分，或让用户看目录页给出章节起始页。

## 3. 转换 + 拆分（主步骤，自动归档）

```bash
python "<skill-dir>/scripts/textbook.py" chapters "./books/book.pdf" --level 1
```

默认写入当前目录的 `教材库/<学科分类>/<书名>/`，并自动刷新 `教材库/目录.md` 与 `目录.json`。脚本会先打印判断出的分类，转换结束再写总目录。

- `-o <目录>`：换一个教材库根目录；不写就是 `./教材库`。
- `--category 数学`：书名判断不准时手动指定分类。
- `--flat`：不分类，按老布局输出到 `<目录>/<书名>/`（不写总目录）。
- `--level N`：用 toc 的建议值；要更细的粒度就调大。
- `--max-chars`：单个 md 的上限，默认 60000。DeepSeek 网页版单文件建议 3–6 万字符，太大就让它切分（会自动加 `_p2`、`_p3` 后缀）。
- `--formats md,pdf`：同时输出每章 PDF 到 `pdf/` 子目录。
- `--pages-per-chunk 20`：没有书签时按固定页数拆。
- `--dry-run`：先看计划再执行；`--overwrite`：覆盖已有输出（会先清掉该书目录上一轮生成的 `.md`/`.json` 和 `pdf/`，其他文件保留）。

输出结构：

```text
教材库/
├── 目录.md              # 总目录：分类 / 书名 / 页数 / 章数 / 字符数 / 位置
├── 目录.json            # 机器可读的总目录
└── 数学/
    ├── 目录.md          # 该分类的小目录
    └── 线性代数 第5版/
        ├── 01_第一章 行列式.md
        ├── 02_第二章 矩阵.md
        ├── index.md     # 章节/页码/字符数清单
        ├── manifest.json
        └── pdf/         # 仅 --formats 含 pdf 时
```

## 4. 教材库与检索

```bash
python "<skill-dir>/scripts/textbook.py" library              # 重建并列出全部
python "<skill-dir>/scripts/textbook.py" library --find 线性   # 按书名/分类过滤
python "<skill-dir>/scripts/textbook.py" library --json       # 给脚本用
```

- 分类依据文件名（或 `--book-name`）里的关键词；判断不出进 `未分类`。
- 内置分类：计算机、电子电气、机械、土木建筑、材料、数学、生物、化学、物理、农学、医学、法学、经济管理、外语、人文社科、艺术设计、环境地学、未分类。
- 自定义分类：在 `教材库/分类规则.json` 写 `{"分类名": ["关键词", ...]}`，用户规则优先于内置规则；改完重跑 `library` 即可。
- 书名换了分类重转时，旧分类下的同名目录不会自动删除，脚本会打印提示位置，提醒用户手动删。

## 5. 验收并交付

1. 抽查第一章前 30 行，确认标题、正文、公式/表格没有明显错乱。
2. 看 `index.md`：章节数与 toc 一致；单章字符数是否在可上传范围。
3. 向用户报告：书名、页数、章节数、每章字符数范围、分类与存储路径（如 `教材库/数学/线性代数 第5版/`），并说明可以在 `教材库/目录.md` 里检索。
4. 提示用户**按章上传**：网页版一次传 1–2 章，比整本上传稳定。
5. 若某章明显过大（> 8 万字符），用更细的 `--level` 重跑，或手动对该章再切。

## 失败分支

| 现象 | 处理 |
|---|---|
| 没有书签 | `toc` 只能给页数；用 `--pages-per-chunk` 先拆，或让用户看目录页给出章节起始页 |
| 扫描件/文本层为空 | `chapters` 退出码为 2 且总字符为 0：需要 OCR（`marker_single --ocr` 或 PaddleOCR）；告知用户耗时与质量风险，问是否继续 |
| PDF 加密 | 请用户提供无密码版本，不要尝试破解 |
| 转换结果乱码/断行严重 | 换后端：`pip install marker-pdf` 后用 `marker_single`，或 FlipMD（中文排版）；见 `references/conversion.md`；紧急时可设 `TEXTBOOK_TEXT_ONLY=1` 退回纯文本抽取 |
| 章节标题带编号导致文件名很长 | 脚本已截断到 80 字符；必要时用 `--book-name` 控制目录名 |
| 分类判断不准 | 加 `--category 数学` 指定；或在 `教材库/分类规则.json` 里补关键词后重跑 `library` |
| 总目录里没有刚转的书 | 用了 `--flat` 或自定义 `-o` 到库外；总目录只统计 `教材库/<分类>/<书>/manifest.json` |
| 同书出现两个分类 | 换过分类规则重转：旧分类目录还在，按提示删掉旧目录再跑 `library` |

## 依赖

```bash
python -m pip install pymupdf4llm pypdf   # 推荐
python "<skill-dir>/scripts/textbook.py" doctor
```

- `pymupdf4llm`：PyMuPDF + Markdown 转换，默认后端。
- `pypdf`：无 PyMuPDF 时的轻量后备（只能读目录/拆页/纯文本）。
- 可选高质量后端：`marker-pdf`（公式、版面、OCR）、FlipMD（中文排版）。

## 合规

只从公开、合法或用户有权访问的来源获取教材；不绕过付费墙、不自动抓取需登录的资源。版权责任由使用者承担；交付时保留这句话。
