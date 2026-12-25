# PDF → Markdown 转换后端

脚本默认链路：**pymupdf4llm → PyMuPDF 纯文本 → pypdf 纯文本**。下面这些后端在质量不够时手动切换。

## 对比

| 后端 | 安装 | 优势 | 代价 |
|---|---|---|---|
| pymupdf4llm | `pip install pymupdf4llm` | 快、保留标题层级/列表/表格，中文可用 | 复杂双栏版面偶尔错序 |
| marker-pdf | `pip install marker-pdf` | 版面分析最强，公式转 LaTeX，可 OCR | 首次下载模型；CPU 慢，GPU 快 |
| FlipMD (pdf2md) | 见项目 README | 中文断行/标题修复好 | 生态较新，覆盖有限 |
| MarkItDown | `pip install markitdown` | 通用、轻 | 教材版面还原一般 |

## 切换方式

脚本内置的 `chapters` / `convert` 只调用默认链路。两个开关：

```bash
# 强制纯文本后端（pymupdf4llm 结果错乱时的退路）
TEXTBOOK_TEXT_ONLY=1 python scripts/textbook.py chapters book.pdf -o out --level 1
```

```powershell
# PowerShell 写法
$env:TEXTBOOK_TEXT_ONLY='1'; python scripts\textbook.py chapters book.pdf -o out --level 1
```

需要换第三方后端时：

```bash
# marker：整本转 md（输出在 <out>/<name>.md）
marker_single "book.pdf" "./out/" --langs zh,en

# marker：扫描件加 OCR
marker_single "book.pdf" "./out/" --langs zh,en --ocr

# 然后把 marker 的整本 md 交给用户，或按页范围手工切
```

marker 的输出通常是单文件 + 图片目录；章节拆分用脚本的 `chapters --formats pdf` 先切 PDF，再对每个章节 PDF 跑 marker。

## 质量检查

- 标题是否变成 `##`/`###`，而不是普通段落。
- 公式：`$...$` 或 LaTeX 片段是否完整；行内公式断行是常见问题。
- 表格：是否保留为 Markdown 表格，还是散成逐行文本。
- 中文：有没有把「第 一 章」拆成逐字空格；断行是否把词切断。
- 页眉页脚、页码是否大量混入正文（可接受，但要在交付时说明）。

## 常见故障

| 现象 | 原因 | 处理 |
|---|---|---|
| 输出几乎为空 | 扫描件 | OCR（marker --ocr / PaddleOCR），先告知用户耗时 |
| 转换时提示 `RapidOCR is missing` | pymupdf4llm 没装 OCR 后端 | 脚本已自动屏蔽该提示；确实要 OCR 时 `pip install rapidocr-onnxruntime` 或改用 marker `--ocr` |
| 全篇乱码 | CID 字体、缺少 ToUnicode | 换 marker 或 OCR；通常无法靠脚本修复 |
| 双栏串行 | 版面分析失败 | 换 marker，或先按栏切页 |
| 大量 `-` 连字符断词 | PDF 连字 | 交付时说明，或用 FlipMD 修复 |
| 表格错位 | 复杂跨页表 | marker 的表格模式；否则提示用户看原 PDF |

## 大文件

- 整本 > 300 页时，先 `chapters --formats pdf` 拆成单章 PDF，再逐章转换，避免一次转换超时。
- 单章 md 超过 6 万字符时，脚本会自动按段落切分为 `_p2`、`_p3`。
