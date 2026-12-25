#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""textbook.py - 教材 PDF 的目录识别、章节拆分与 Markdown 转换。

子命令:
  doctor                         检查可用的 PDF / Markdown 后端
  toc      <pdf> [--json]        列出书签目录、建议拆分级别，并检测扫描件
  chapters <pdf> [--flat]        按章节拆分，自动归档到教材库（默认 ./教材库）
  convert  <pdf> -o <file.md>    整本转换成一个 Markdown 文件
  library  [root]                重建并查看教材库目录，可按关键词检索

依赖（按需）:
  pip install pymupdf4llm        # 推荐：PyMuPDF + Markdown 转换
  pip install pypdf              # 仅拆分/读目录时的轻量后备
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------
# 后端探测
# --------------------------------------------------------------------------

def load_fitz():
    for name in ("pymupdf", "fitz"):
        try:
            module = __import__(name)
        except Exception:
            continue
        if hasattr(module, "open"):
            return module
    return None


def load_md_backend():
    try:
        return __import__("pymupdf4llm")
    except Exception:
        return None


def load_pypdf():
    try:
        from pypdf import PdfReader  # noqa: F401
        return PdfReader
    except Exception:
        return None


# pymupdf4llm 转换时会往 PyMuPDF 的消息通道打印固定提示
# （典型的是没装 RapidOCR 时的警告）。这些提示对使用者没有信息量，
# 转换时统一收进缓冲区，只把真正陌生的告警转给 stderr。
_NOISE_MESSAGE_PREFIXES = (
    "=== Document parser messages ===",
    "Warning: RapidOCR is missing.",
)


def _drop_noise_messages(text: str) -> str:
    kept = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(stripped.startswith(prefix) for prefix in _NOISE_MESSAGE_PREFIXES):
            continue
        kept.append(line.rstrip())
    return "\n".join(kept)


@contextlib.contextmanager
def quiet_backend_messages(fitz_module):
    """临时接管 PyMuPDF / pymupdf4llm 的 stdout 与消息通道。"""
    sink = io.StringIO()
    saved_stdout = sys.stdout
    old_stream = getattr(fitz_module, "_g_out_message", None) if fitz_module else None
    can_route = old_stream is not None and hasattr(fitz_module, "set_messages")
    try:
        if can_route:
            fitz_module.set_messages(stream=sink)
        sys.stdout = sink
        yield
    finally:
        sys.stdout = saved_stdout
        if can_route:
            try:
                fitz_module.set_messages(stream=old_stream)
            except Exception:
                pass
        leftover = _drop_noise_messages(sink.getvalue())
        if leftover:
            print(leftover, file=sys.stderr)


# --------------------------------------------------------------------------
# PDF 封装
# --------------------------------------------------------------------------

class Book:
    """对 PyMuPDF 与 pypdf 的统一薄封装。"""

    def __init__(self, path: str):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise SystemExit(f"找不到 PDF 文件: {self.path}")

        self.fitz = load_fitz()
        self.pypdf_reader = None
        self.doc = None

        if self.fitz is not None:
            try:
                self.doc = self.fitz.open(str(self.path))
            except Exception as exc:  # pragma: no cover - 依赖具体文件
                raise SystemExit(f"无法打开 PDF: {exc}")
            if getattr(self.doc, "needs_pass", False) and not self.doc.authenticate(""):
                raise SystemExit("PDF 已加密，需要密码，无法处理。")
            self.backend = "pymupdf"
        else:
            reader_cls = load_pypdf()
            if reader_cls is None:
                raise SystemExit(
                    "缺少 PDF 库。请运行: python -m pip install pymupdf4llm pypdf"
                )
            self.pypdf_reader = reader_cls(str(self.path))
            self.backend = "pypdf"

    # -- 基本信息 ---------------------------------------------------------

    @property
    def page_count(self) -> int:
        if self.backend == "pymupdf":
            return int(self.doc.page_count)
        return len(self.pypdf_reader.pages)

    def page_text(self, index0: int) -> str:
        if self.backend == "pymupdf":
            try:
                return self.doc.load_page(index0).get_text("text") or ""
            except Exception:
                return ""
        try:
            return self.pypdf_reader.pages[index0].extract_text() or ""
        except Exception:
            return ""

    # -- 目录 -------------------------------------------------------------

    def toc(self) -> list[tuple[int, str, int]]:
        if self.backend == "pymupdf":
            try:
                raw = self.doc.get_toc(simple=True) or []
            except Exception:
                raw = []
            out = []
            for level, title, page in raw:
                if not title or not isinstance(page, int) or page < 1:
                    continue
                if page > self.page_count:
                    continue
                out.append((int(level), str(title).strip(), int(page)))
            return out

        return self._pypdf_toc()

    def _pypdf_toc(self) -> list[tuple[int, str, int]]:
        reader = self.pypdf_reader
        try:
            outline = reader.outline
        except Exception:
            return []

        result: list[tuple[int, str, int]] = []

        def walk(items, level: int):
            for item in items:
                if isinstance(item, list):
                    walk(item, level + 1)
                    continue
                try:
                    page = reader.get_destination_page_number(item) + 1
                    title = item.title
                except Exception:
                    continue
                if isinstance(title, bytes):
                    title = title.decode("utf-8", "replace")
                if title:
                    result.append((level, str(title).strip(), page))

        try:
            walk(outline, 1)
        except Exception:
            return []
        return [entry for entry in result if 1 <= entry[2] <= self.page_count]

    # -- 转换 -------------------------------------------------------------

    def markdown(self, pages0: list[int], title: str | None = None) -> str:
        """把若干页（0 基）转换成 Markdown。"""
        pages0 = [p for p in pages0 if 0 <= p < self.page_count]
        if not pages0:
            return ""

        text = ""
        if self.backend == "pymupdf":
            backend = None if os.environ.get("TEXTBOOK_TEXT_ONLY") else load_md_backend()
            if backend is not None and hasattr(backend, "to_markdown"):
                text = self._markdown_via_backend(backend, pages0)
            if not text.strip():
                chunks = [self.page_text(p) for p in pages0]
                text = "\n\n".join(c.strip() for c in chunks if c.strip())
        else:
            chunks = [self.page_text(p) for p in pages0]
            text = "\n\n".join(c.strip() for c in chunks if c.strip())

        text = clean_markdown(text)
        if title and text and should_prepend_title(text, title):
            text = f"# {title}\n\n{text}"
        return text

    def _markdown_via_backend(self, backend, pages0: list[int]) -> str:
        """调用 pymupdf4llm；顺手屏蔽它固定的提示输出。"""
        try:
            with quiet_backend_messages(self.fitz):
                try:
                    return backend.to_markdown(self.doc, pages=pages0) or ""
                except TypeError:
                    return backend.to_markdown(
                        self.doc, pages=pages0, show_progress=False
                    ) or ""
        except Exception:
            return ""

    # -- 写章节 PDF -------------------------------------------------------

    def write_pdf(self, pages0: list[int], out_path: Path) -> None:
        pages0 = sorted(p for p in pages0 if 0 <= p < self.page_count)
        if not pages0:
            return
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if self.backend == "pymupdf":
            new = self.fitz.open()
            try:
                new.insert_pdf(self.doc, from_page=pages0[0], to_page=pages0[-1])
                new.save(str(out_path))
            finally:
                new.close()
            return

        from pypdf import PdfWriter

        writer = PdfWriter()
        for p in pages0:
            writer.add_page(self.pypdf_reader.pages[p])
        with open(out_path, "wb") as handle:
            writer.write(handle)

    def close(self) -> None:
        if self.doc is not None:
            try:
                self.doc.close()
            except Exception:
                pass


# --------------------------------------------------------------------------
# 文本工具
# --------------------------------------------------------------------------

def clean_markdown(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_for_match(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", "", text)


def title_core(title: str) -> str:
    core = re.sub(
        r"^(chapter|chap\.?|part|section|第)\s*[0-9一二三四五六七八九十百IVXLC]+\s*[章节節篇部]?\s*",
        "",
        title,
        flags=re.I,
    )
    return core.strip() or title


def should_prepend_title(text: str, title: str) -> bool:
    """正文首行已是本章标题时不再重复加 H1。"""
    match = re.search(r"^#{1,2}[ \t]+(.+?)[ \t]*$", text, re.M)
    if not match:
        return True
    head = normalize_for_match(match.group(1))
    if not head:
        return True
    core = normalize_for_match(title_core(title))
    whole = normalize_for_match(title)
    return not (core and (core in head or head in whole))


def safe_name(text: str, limit: int = 80) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > limit:
        text = text[:limit].rstrip(" .")
    return text or "untitled"


def split_markdown(text: str, max_chars: int) -> list[str]:
    """按段落边界把长 Markdown 切成若干块，尽量不超过 max_chars。"""
    if max_chars <= 0 or len(text) <= max_chars:
        return [text] if text else []

    parts: list[str] = []
    current = ""
    for para in re.split(r"\n{2,}", text):
        if len(para) > max_chars:
            if current:
                parts.append(current)
                current = ""
            parts.extend(hard_split(para, max_chars))
            continue
        if current and len(current) + len(para) + 2 > max_chars:
            parts.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        parts.append(current)
    return parts or [text]


def hard_split(text: str, max_chars: int) -> list[str]:
    out: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > max_chars:
            if current:
                out.append(current)
                current = ""
            out.append(line[:max_chars])
            line = line[max_chars:]
        if current and len(current) + len(line) + 1 > max_chars:
            out.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        out.append(current)
    return out


def format_size(size: int) -> str:
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / 1048576:.1f} MB"


def parse_page_spec(spec: str, page_count: int) -> list[int]:
    """'1-40,50,60-62' -> 0 基页码列表。"""
    pages: list[int] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            start, end = chunk.split("-", 1)
            lo, hi = int(start), int(end)
            pages.extend(range(lo, hi + 1))
        else:
            pages.append(int(chunk))
    return sorted({p - 1 for p in pages if 1 <= p <= page_count})


# --------------------------------------------------------------------------
# 章节规划
# --------------------------------------------------------------------------

def recommend_level(toc: list[tuple[int, str, int]]) -> int:
    levels = sorted({level for level, _, _ in toc})
    if not levels:
        return 1
    counts = {level: sum(1 for item in toc if item[0] == level) for level in levels}
    # 优先最高层级中条目数在合理范围内的
    best = levels[0]
    for level in levels:
        if counts[level] >= 2:
            best = level
            break
    return best


def chapters_from_toc(
    toc: list[tuple[int, str, int]], page_count: int, level: int
) -> list[dict]:
    entries = [
        (lvl, title, page)
        for lvl, title, page in toc
        if 1 <= page <= page_count
    ]
    chapters = []
    for index, (lvl, title, start) in enumerate(entries):
        if lvl != level:
            continue
        # 结束页 = 下一个同级或更高级条目的前一页
        end = page_count
        for later_level, _later_title, later_page in entries[index + 1:]:
            if later_level <= level:
                end = later_page - 1
                break
        if end < start:
            end = start
        chapters.append({"title": title, "start": start, "end": end})

    if chapters and chapters[0]["start"] > 1:
        chapters.insert(
            0,
            {
                "title": "前置内容",
                "start": 1,
                "end": chapters[0]["start"] - 1,
            },
        )
    return chapters


def chapters_by_pages(page_count: int, step: int) -> list[dict]:
    step = max(1, step)
    chapters = []
    for start in range(1, page_count + 1, step):
        end = min(start + step - 1, page_count)
        chapters.append({"title": f"第{start:03d}-{end:03d}页", "start": start, "end": end})
    return chapters


def scan_warning(book: Book, sample: int = 8) -> str | None:
    if book.page_count == 0:
        return "PDF 没有页面。"
    step = max(1, book.page_count // sample)
    indices = list(range(0, book.page_count, step))[:sample]
    total = sum(len(book.page_text(i)) for i in indices)
    per_page = total / max(1, len(indices))
    if per_page < 30:
        return (
            "文本层几乎为空（平均 %.0f 字符/页），很可能是扫描件；"
            "无 OCR 时转换结果会不可用。" % per_page
        )
    return None


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------

def cmd_doctor(_args) -> int:
    fitz = load_fitz()
    md = load_md_backend()
    pypdf = load_pypdf()

    print(f"Python : {sys.version.split()[0]}")
    print(f"PyMuPDF: {'未安装' if fitz is None else getattr(fitz, 'VersionBind', '已安装')}")
    print(f"pymupdf4llm: {'未安装' if md is None else getattr(md, '__version__', '已安装')}")
    print(f"pypdf  : {'未安装' if pypdf is None else '已安装'}")

    if fitz is not None and md is not None:
        print("状态: 完整（章节识别 + 高质量 Markdown 转换）")
        return 0
    if fitz is not None or pypdf is not None:
        print("状态: 可拆分/可读目录，Markdown 质量为纯文本级")
        print("建议: python -m pip install pymupdf4llm")
        return 0
    print("状态: 缺少依赖。请运行: python -m pip install pymupdf4llm pypdf")
    return 1


def cmd_toc(args) -> int:
    book = Book(args.pdf)
    try:
        toc = book.toc()
        page_count = book.page_count
        levels = {}
        for level, title, page in toc:
            levels.setdefault(level, {"count": 0, "first": page, "title": title})
            levels[level]["count"] += 1
        recommended = recommend_level(toc) if toc else None
        warning = scan_warning(book)

        if args.json:
            payload = {
                "pdf": str(book.path),
                "pages": page_count,
                "toc_count": len(toc),
                "levels": levels,
                "recommended_level": recommended,
                "toc": [
                    {"level": level, "title": title, "page": page}
                    for level, title, page in toc
                ],
                "warning": warning,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        print(f"文件: {book.path}")
        print(f"页数: {page_count}")
        print(f"书签: {len(toc)} 条")
        if not toc:
            print("目录: 没有内置书签，章节边界无法自动识别。")
            print("建议: 用 --pages-per-chunk 按固定页数拆分，或先看目录页后手动指定范围。")
            if warning:
                print(f"警告: {warning}")
            return 0

        print(
            "级别分布: "
            + ", ".join(f"L{level}×{info['count']}" for level, info in sorted(levels.items()))
        )
        print(f"建议拆分级别: L{recommended}")
        chapters = chapters_from_toc(toc, page_count, recommended)
        print(f"按 L{recommended} 拆分得到 {len(chapters)} 个章节:")
        for index, chapter in enumerate(chapters, 1):
            print(
                f"  {index:02d}. p{chapter['start']}-{chapter['end']}"
                f"  {chapter['title']}"
            )
        if warning:
            print(f"警告: {warning}")
        return 0
    finally:
        book.close()


def build_chapters(book: Book, args) -> tuple[list[dict], int | None, str | None]:
    toc = book.toc()
    page_count = book.page_count
    warning = None

    if args.pages_per_chunk:
        return chapters_by_pages(page_count, args.pages_per_chunk), None, warning

    if not toc:
        return chapters_by_pages(page_count, 20), None, "没有书签，按每 20 页拆分"

    level = args.level or recommend_level(toc)
    chapters = chapters_from_toc(toc, page_count, level)
    if not chapters:
        available = sorted({item[0] for item in toc})
        raise SystemExit(f"L{level} 没有书签条目，可选级别: {available}")
    return chapters, level, warning


def clear_previous_output(book_dir: Path) -> None:
    """--overwrite 时清掉上一轮生成的章节文件，避免新旧结果混在同一目录。"""
    for child in book_dir.iterdir():
        if child.is_dir():
            if child.name == "pdf":
                shutil.rmtree(child, ignore_errors=True)
            continue
        if child.suffix.lower() in {".md", ".json"}:
            try:
                child.unlink()
            except OSError:
                pass


def cmd_chapters(args) -> int:
    book = Book(args.pdf)
    try:
        chapters, level, warning = build_chapters(book, args)
        formats = {item.strip().lower() for item in args.formats.split(",") if item.strip()}
        unknown = formats - {"md", "pdf"}
        if unknown:
            raise SystemExit(f"未知格式: {sorted(unknown)}（只支持 md,pdf）")
        if not formats:
            raise SystemExit("--formats 不能为空")

        out_root = Path(args.output or DEFAULT_LIBRARY).expanduser().resolve()
        book_name = safe_name(args.book_name or book.path.stem, 60)
        custom_rules = load_category_rules(out_root)

        if args.flat:
            category = None
            book_dir = out_root / book_name
            if args.category:
                print("提示: 已使用 --flat，忽略 --category。")
        else:
            category = args.category or detect_category(
                args.book_name or book.path.stem, custom_rules
            )
            book_dir = out_root / safe_name(category, 40) / book_name
            print(f"分类    : {category}")
            if out_root.is_dir():
                for other in out_root.iterdir():
                    if other.is_dir() and other.name != category and (other / book_name).is_dir():
                        print(
                            f"提示    : 同名书籍已存在于 "
                            f"{(other / book_name).relative_to(out_root).as_posix()}/，"
                            "如需迁移请删除旧目录。"
                        )
                        break

        if args.dry_run:
            print(f"将输出到: {book_dir}")
            for index, chapter in enumerate(chapters, 1):
                print(
                    f"  {index:02d}. p{chapter['start']}-{chapter['end']}"
                    f"  {chapter['title']}"
                )
            print(f"共 {len(chapters)} 章，格式: {','.join(sorted(formats))}")
            return 0

        if book_dir.exists() and any(book_dir.iterdir()):
            if not args.overwrite:
                raise SystemExit(
                    f"输出目录已存在且非空: {book_dir}\n    加 --overwrite 覆盖（只清 .md/.json 和 pdf/）。"
                )
            clear_previous_output(book_dir)

        book_dir.mkdir(parents=True, exist_ok=True)
        pdf_dir = book_dir / "pdf"

        manifest = []
        for index, chapter in enumerate(chapters, 1):
            pages0 = list(range(chapter["start"] - 1, chapter["end"]))
            base = f"{index:02d}_{safe_name(chapter['title'])}"
            record = {
                "index": index,
                "title": chapter["title"],
                "level": level,
                "start": chapter["start"],
                "end": chapter["end"],
                "pages": len(pages0),
                "files": [],
                "pdf": None,
                "chars": 0,
            }

            if "pdf" in formats:
                pdf_path = pdf_dir / f"{base}.pdf"
                book.write_pdf(pages0, pdf_path)
                record["pdf"] = str(pdf_path.relative_to(book_dir))
                record["files"].append(record["pdf"])

            if "md" in formats:
                text = book.markdown(pages0, title=chapter["title"])
                if not text.strip():
                    print(f"警告: 第 {index} 章没有提取到文本: {chapter['title']}")
                parts = split_markdown(text, args.max_chars)
                for part_index, part in enumerate(parts, 1):
                    suffix = "" if len(parts) == 1 else f"_p{part_index}"
                    name = f"{base}{suffix}.md"
                    (book_dir / name).write_text(part + "\n", encoding="utf-8")
                    record["files"].append(name)
                record["chars"] = len(text)

            manifest.append(record)
            print(
                f"[{index:02d}/{len(chapters):02d}] p{chapter['start']}-{chapter['end']}"
                f" {record['chars']:>7} chars  {chapter['title'][:40]}"
            )

        data = {
            "source": str(book.path),
            "book": book_name,
            "pages": book.page_count,
            "split_level": level,
            "formats": sorted(formats),
            "chapters": manifest,
            "warning": warning,
        }
        (book_dir / "manifest.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        total_chars = sum(item["chars"] for item in manifest)
        write_index(book_dir, data, total_chars)
        if category:
            try:
                write_catalog(out_root)
            except OSError as exc:
                print(f"警告: 教材库目录更新失败（章节文件不受影响）: {exc}")
            print(f"目录    : {out_root / '目录.md'}")
        print(f"\n完成: {book_dir}")
        print(f"章节: {len(manifest)}  |  总字符: {total_chars:,}")
        if warning:
            print(f"注意: {warning}")
        if "md" in formats and total_chars == 0:
            print("失败: 整本没有提取到任何文本，几乎可以确定是扫描件。")
            print("      请先用 OCR 处理（marker_single --ocr 或 PaddleOCR），再重跑。")
            return 2
        return 0
    finally:
        book.close()


def write_index(book_dir: Path, data: dict, total_chars: int) -> None:
    lines = [
        f"# {data['book']}",
        "",
        f"- 源文件: `{data['source']}`",
        f"- 页数: {data['pages']}",
        f"- 拆分级别: {data['split_level'] if data['split_level'] else '按固定页数'}",
        f"- 章节数: {len(data['chapters'])}",
        f"- 总字符: {total_chars:,}",
        "",
        "| # | 章节 | 页码 | 字符数 | 文件 |",
        "|---|------|------|--------|------|",
    ]
    for item in data["chapters"]:
        files = ", ".join(f"`{name}`" for name in item["files"] if name.endswith(".md"))
        lines.append(
            f"| {item['index']} | {item['title']} | {item['start']}-{item['end']} "
            f"| {item['chars']:,} | {files or '-'} |"
        )
    if data.get("warning"):
        lines.extend(["", f"> {data['warning']}"])
    (book_dir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# 教材库：自动分类归档 + 总目录
# --------------------------------------------------------------------------

DEFAULT_LIBRARY = "教材库"
UNCATEGORIZED = "未分类"

# 顺序即匹配优先级：越靠前越先匹配。关键词按“包含”判断，尽量写具体词，
# 避免「力学」这种会把「材料力学」抢走的短词。
CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "计算机": (
        "计算机", "编程", "程序设计", "数据结构", "操作系统", "计算机网络",
        "数据库", "软件工程", "人工智能", "机器学习", "深度学习", "编译原理",
        "算法", "C语言", "C++", "Java", "Python", "单片机", "微机原理",
        "网络安全", "信息安全", "前端", "Web开发",
    ),
    "电子电气": (
        "电路", "电工", "模拟电子", "数字电子", "电子技术", "信号与系统",
        "信号处理", "通信原理", "通信", "电磁场", "微波", "射频", "自动控制",
        "控制理论", "电力电子", "电机", "电气", "半导体", "集成电路", "嵌入式",
    ),
    "机械": (
        "机械", "工程制图", "机械制图", "材料力学", "流体力学", "液压",
        "工程热力学", "工程力学", "金属材料", "制造技术", "数控", "车辆工程",
        "汽车",
    ),
    "土木建筑": (
        "土木", "结构力学", "混凝土", "钢结构", "建筑施工", "建筑工程",
        "建筑", "城市规划", "工程测量", "岩土", "地基", "桥梁", "隧道",
    ),
    "材料": (
        "材料科学", "材料成型", "金属学", "陶瓷", "复合材料", "高分子材料",
        "材料物理", "材料化学",
    ),
    "数学": (
        "数学", "微积分", "高等数学", "线性代数", "高等代数", "概率论",
        "概率统计", "数理统计", "随机过程", "离散数学", "数值分析", "计算方法",
        "复变函数", "实变函数", "泛函分析", "抽象代数", "近世代数", "拓扑",
        "微分几何", "解析几何", "运筹学", "常微分方程", "偏微分方程",
        "数学分析", "初等数论", "统计学", "数论", "图论", "微分方程",
    ),
    "生物": (
        "生物", "生态学", "遗传学", "细胞", "分子生物学", "微生物", "植物学",
        "动物学", "生物化学",
    ),
    "化学": (
        "化学", "有机化学", "无机化学", "分析化学", "物理化学", "高分子",
        "化工原理", "生物化学",
    ),
    "物理": (
        "物理", "理论力学", "电动力学", "量子力学", "统计物理", "热力学",
        "光学", "电磁学", "原子物理", "固体物理", "大学物理",
    ),
    "农学": (
        "农业", "农学", "植物保护", "畜牧", "兽医", "园艺", "林学", "水产",
        "作物", "土壤", "动物科学", "植物", "动物医学",
    ),
    "医学": (
        "医学", "解剖", "生理学", "病理", "药理", "药剂", "药学", "诊断学",
        "内科学", "外科学", "护理", "影像学", "临床", "中医", "中药", "针灸",
    ),
    "法学": (
        "法学", "宪法", "民法", "刑法", "商法", "诉讼法", "法理", "国际法",
        "知识产权", "经济法", "行政法", "金融法",
    ),
    "经济管理": (
        "经济", "微观经济", "宏观经济", "金融", "会计", "财务", "管理学",
        "市场营销", "营销", "人力资源管理", "国际贸易", "电子商务", "审计",
        "计量经济", "税收", "保险", "投资",
    ),
    "外语": (
        "英语", "日语", "法语", "德语", "俄语", "翻译", "语言学", "综合教程",
        "听说", "读写", "新视野", "交互英语",
    ),
    "人文社科": (
        "哲学", "历史", "史学", "文学", "社会学", "心理学", "教育学",
        "政治学", "马克思主义", "毛泽东思想", "邓小平理论", "三个代表",
        "思想道德", "近代史", "近现代史", "新闻", "传播", "伦理", "美学",
        "宗教学", "大学语文", "逻辑学", "人类学",
    ),
    "艺术设计": (
        "艺术", "音乐", "美术", "设计", "摄影", "舞蹈", "戏剧", "影视",
        "广告", "工业设计", "视觉传达", "环境设计",
    ),
    "环境地学": (
        "环境", "地理", "地质", "气象", "资源", "生态", "测绘", "遥感",
        "水文", "大气",
    ),
}

CATEGORY_ORDER = list(CATEGORY_KEYWORDS)
CATEGORY_RULES = [(name, CATEGORY_KEYWORDS[name]) for name in CATEGORY_ORDER]


def _normalize(text: str) -> str:
    """分类匹配用：去掉空白和常见标点，统一大小写。"""
    return re.sub(r"[\s《》〈〉()（）\[\]【】·、,，.。/\\\-_]+", "", text.lower())


def load_category_rules(root: Path) -> list[tuple[str, tuple[str, ...]]]:
    """读取 <教材库>/分类规则.json，用户规则优先于内置规则。"""
    rules_path = root / "分类规则.json"
    if not rules_path.is_file():
        return []
    try:
        raw = json.loads(rules_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"警告: 分类规则无法解析，已忽略: {rules_path} ({exc})")
        return []
    if not isinstance(raw, dict):
        print(f"警告: 分类规则应为 {{分类: [关键词]}}，已忽略: {rules_path}")
        return []
    rules: list[tuple[str, tuple[str, ...]]] = []
    for category, keywords in raw.items():
        if isinstance(keywords, str):
            keywords = [keywords]
        if not isinstance(keywords, list):
            continue
        words = tuple(str(k).strip() for k in keywords if str(k).strip())
        if str(category).strip() and words:
            rules.append((str(category).strip(), words))
    return rules


def detect_category(
    title: str, custom_rules: list[tuple[str, tuple[str, ...]]] | None = None
) -> str:
    """按书名关键词判断学科分类，判断不出就归入「未分类」。"""
    text = _normalize(title)
    if not text:
        return UNCATEGORIZED
    for category, keywords in list(custom_rules or []) + CATEGORY_RULES:
        for keyword in keywords:
            needle = _normalize(keyword)
            if needle and needle in text:
                return category
    return UNCATEGORIZED


def scan_library(root: Path) -> list[dict]:
    """扫描教材库，汇总每个书目录里的 manifest.json。"""
    books: list[dict] = []
    if not root.is_dir():
        return books
    for category_dir in sorted(root.iterdir()):
        if not category_dir.is_dir() or category_dir.name.startswith("."):
            continue
        for book_dir in sorted(category_dir.iterdir()):
            if not book_dir.is_dir():
                continue
            manifest_path = book_dir / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                print(f"警告: 跳过损坏的 manifest: {manifest_path}")
                continue
            chapters = data.get("chapters") or []
            try:
                pages = int(data.get("pages") or 0)
            except (TypeError, ValueError):
                pages = 0
            try:
                updated = datetime.fromtimestamp(manifest_path.stat().st_mtime)
                updated_text = updated.strftime("%Y-%m-%d")
            except OSError:
                updated_text = "-"
            books.append(
                {
                    "category": category_dir.name,
                    "book": str(data.get("book") or book_dir.name),
                    "pages": pages,
                    "chapters": len(chapters),
                    "chars": sum(int(item.get("chars") or 0) for item in chapters),
                    "files": sum(len(item.get("files") or []) for item in chapters),
                    "updated": updated_text,
                    "path": book_dir.relative_to(root).as_posix(),
                    "source": str(data.get("source") or ""),
                    "sort": CATEGORY_ORDER.index(category_dir.name)
                    if category_dir.name in CATEGORY_ORDER
                    else len(CATEGORY_ORDER),
                }
            )
    return books


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_catalog(books: list[dict]) -> str:
    groups: dict[str, list[dict]] = {}
    for book in sorted(books, key=lambda item: (item["sort"], item["book"])):
        groups.setdefault(book["category"], []).append(book)

    total_chars = sum(book["chars"] for book in books)
    lines = [
        "# 教材库目录",
        "",
        f"- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 书籍: {len(books)} 本",
        f"- 总字符: {total_chars:,}",
        "",
    ]
    if not books:
        lines.append("（空。用 `python scripts/textbook.py chapters <pdf>` 转换后会自动归档到这里。）")
        return "\n".join(lines) + "\n"

    for category, items in groups.items():
        subtotal = sum(item["chars"] for item in items)
        lines.extend(
            [
                f"## {category}（{len(items)} 本，{subtotal:,} 字符）",
                "",
                "| 书名 | 页数 | 章节 | 字符 | 更新 | 位置 |",
                "|------|------|------|------|------|------|",
            ]
        )
        for item in items:
            lines.append(
                f"| {_cell(item['book'])} | {item['pages']} | {item['chapters']} "
                f"| {item['chars']:,} | {item['updated']} | `{item['path']}` |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_category_catalog(category: str, items: list[dict]) -> str:
    subtotal = sum(item["chars"] for item in items)
    lines = [
        f"# {category}",
        "",
        f"- 书籍: {len(items)} 本",
        f"- 总字符: {subtotal:,}",
        "",
        "| 书名 | 页数 | 章节 | 字符 | 更新 |",
        "|------|------|------|------|------|",
    ]
    for item in items:
        lines.append(
            f"| {_cell(item['book'])} | {item['pages']} | {item['chapters']} "
            f"| {item['chars']:,} | {item['updated']} |"
        )
    return "\n".join(lines) + "\n"


def write_catalog(root: Path) -> list[dict]:
    """重建 目录.md / 目录.json，并在每个分类目录下写一份小目录。"""
    books = scan_library(root)
    root.mkdir(parents=True, exist_ok=True)
    ordered = sorted(books, key=lambda item: (item["sort"], item["book"]))
    payload = {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "library": str(root),
        "books": [{k: v for k, v in book.items() if k != "sort"} for book in ordered],
    }
    (root / "目录.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (root / "目录.md").write_text(render_catalog(books), encoding="utf-8")

    groups: dict[str, list[dict]] = {}
    for book in sorted(books, key=lambda item: (item["sort"], item["book"])):
        groups.setdefault(book["category"], []).append(book)
    for category, items in groups.items():
        category_dir = root / category
        if category_dir.is_dir():
            (category_dir / "目录.md").write_text(
                render_category_catalog(category, items), encoding="utf-8"
            )
    return books


def cmd_library(args) -> int:
    root = Path(args.root or DEFAULT_LIBRARY).expanduser().resolve()
    books = write_catalog(root)
    keyword = (args.find or "").strip().lower()
    shown = [
        book
        for book in books
        if not keyword
        or keyword in book["book"].lower()
        or keyword in book["category"].lower()
    ]
    if args.json:
        print(
            json.dumps(
                {
                    "library": str(root),
                    "total": len(books),
                    "matched": len(shown),
                    "books": [{k: v for k, v in b.items() if k != "sort"} for b in shown],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"教材库: {root}")
    current = None
    for book in shown:
        if book["category"] != current:
            current = book["category"]
            print(f"\n[{current}]")
        print(
            f"  {book['book']}  {book['pages']}页/{book['chapters']}章/"
            f"{book['chars']:,}字符  更新 {book['updated']}\n    {book['path']}"
        )
    if keyword:
        print(f"\n共 {len(books)} 本，匹配 {len(shown)} 本")
    else:
        print(f"\n共 {len(books)} 本")
    print(f"目录: {root / '目录.md'}")
    return 0


def cmd_download(args) -> int:
    import urllib.error
    import urllib.request

    url = args.url
    out = Path(args.output).expanduser().resolve()
    if out.exists() and not args.overwrite:
        raise SystemExit(f"文件已存在: {out}\n    加 --overwrite 覆盖。")
    out.parent.mkdir(parents=True, exist_ok=True)

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
        },
    )

    tmp = out.with_name(out.name + ".part")
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            content_type = (response.headers.get("Content-Type") or "").lower()
            final_url = response.geturl()
            declared = response.headers.get("Content-Length")
            with open(tmp, "wb") as handle:
                while True:
                    chunk = response.read(1 << 16)
                    if not chunk:
                        break
                    handle.write(chunk)
    except urllib.error.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"HTTP {exc.code}: {exc.reason}  ({url})")
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"下载失败: {exc}\n    （网络/证书问题可改用浏览器手动下载）")

    size = tmp.stat().st_size
    with open(tmp, "rb") as handle:
        head = handle.read(1024)

    print(f"最终地址: {final_url}")
    print(f"类型    : {content_type or '未知'}（声明大小: {declared or '未知'}）")
    print(f"大小    : {format_size(size)}")

    is_html = "html" in content_type or head.lstrip()[:1] == b"<"
    if b"%PDF-" not in head and not args.allow_any:
        tmp.unlink(missing_ok=True)
        if is_html:
            raise SystemExit("下载到的是网页（多半是登录页/错误页），不是 PDF。")
        raise SystemExit("文件缺少 %PDF 头。确认无误要保留，请加 --allow-any。")

    tmp.replace(out)
    if size < 51200:
        print(f"警告: 文件只有 {format_size(size)}，可能只是样章或错误页。")
    print(f"已保存: {out}")
    return 0


def cmd_convert(args) -> int:
    book = Book(args.pdf)
    try:
        pages0 = (
            parse_page_spec(args.pages, book.page_count)
            if args.pages
            else list(range(book.page_count))
        )
        if not pages0:
            raise SystemExit("页码范围无效。")
        text = book.markdown(pages0, title=args.title)
        out = Path(args.output).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"已写入: {out}")
        print(f"页数: {len(pages0)}  字符: {len(text):,}")
        return 0
    finally:
        book.close()


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="textbook.py",
        description="教材 PDF 目录识别、章节拆分与 Markdown 转换",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="检查可用后端")

    toc_parser = sub.add_parser("toc", help="列出书签目录与建议拆分级别")
    toc_parser.add_argument("pdf")
    toc_parser.add_argument("--json", action="store_true", help="输出 JSON")

    chapters_parser = sub.add_parser("chapters", help="按章节拆分，自动归档到教材库")
    chapters_parser.add_argument("pdf")
    chapters_parser.add_argument(
        "-o",
        "--output",
        help=f"教材库根目录（默认 ./{DEFAULT_LIBRARY}，会按学科分类建子目录）",
    )
    chapters_parser.add_argument(
        "--category", help="指定学科分类（默认按书名关键词自动判断）"
    )
    chapters_parser.add_argument(
        "--flat", action="store_true", help="不分类，直接输出到 <输出根目录>/<书名>/"
    )
    chapters_parser.add_argument("--level", type=int, help="按第几级书签拆分")
    chapters_parser.add_argument(
        "--pages-per-chunk", type=int, help="忽略书签，按固定页数拆分"
    )
    chapters_parser.add_argument(
        "--formats", default="md", help="输出格式，逗号分隔: md,pdf（默认 md）"
    )
    chapters_parser.add_argument(
        "--max-chars",
        type=int,
        default=60000,
        help="单个 Markdown 文件的最大字符数（默认 60000，0 表示不切分）",
    )
    chapters_parser.add_argument("--book-name", help="输出文件夹名（默认取 PDF 文件名）")
    chapters_parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有输出")
    chapters_parser.add_argument("--dry-run", action="store_true", help="只打印计划")

    convert_parser = sub.add_parser("convert", help="整本转换为一个 Markdown 文件")
    convert_parser.add_argument("pdf")
    convert_parser.add_argument("-o", "--output", required=True, help="输出 .md 路径")
    convert_parser.add_argument("--pages", help="页码范围，如 1-40 或 1-40,50")
    convert_parser.add_argument("--title", help="标题（会写入一级标题）")

    download_parser = sub.add_parser("download", help="下载 PDF 并校验文件头")
    download_parser.add_argument("url")
    download_parser.add_argument("-o", "--output", required=True, help="保存路径，如 ./books/book.pdf")
    download_parser.add_argument("--timeout", type=int, default=120)
    download_parser.add_argument("--overwrite", action="store_true")
    download_parser.add_argument("--allow-any", action="store_true", help="非 PDF 也保留")

    library_parser = sub.add_parser("library", help="重建并查看教材库目录")
    library_parser.add_argument(
        "root", nargs="?", help=f"教材库根目录（默认 ./{DEFAULT_LIBRARY}）"
    )
    library_parser.add_argument("--find", help="按书名/分类关键词过滤")
    library_parser.add_argument("--json", action="store_true", help="输出 JSON")

    args = parser.parse_args(argv)

    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "toc":
        return cmd_toc(args)
    if args.command == "chapters":
        return cmd_chapters(args)
    if args.command == "convert":
        return cmd_convert(args)
    if args.command == "download":
        return cmd_download(args)
    if args.command == "library":
        return cmd_library(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
