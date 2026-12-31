#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""build_pdf_模板.py —— 发表版 A4 中文图书 PDF 排版通用模板（纯净图书版式）。

规范依据：skills/translation/references/publish-format.md §8
核心红线：
  1. 严禁在封面、目录、部扉页、注释、文末或 PDF 元数据中放入任何工作区或 AI 说明
     （禁止「丙档／试译／底本范围／字数统计／定稿日期／详参项目笔记／工作区名」等）。
  2. 封面仅保留：书名、副题、外文原题、作者、原版极简出版信息（出版社·年份·ISBN）。
  3. 字体搭配：华文宋体（STSONG.TTF）＋ Garamond（GARA.TTF，size-adjust: 108%）匹配视觉灰度；
     章题用华文中宋，题词用华文楷体，长引文用华文仿宋，节题与页眉用 HarmonyOS Sans SC。
  4. 技术铁律：
     - Edge Headless (--headless=new --no-pdf-header-footer) 双轮渲染回填精确目录页码；
     - PyMuPDF 压印动态分章页眉与居中页码前，必须调用 page.wrap_contents() 隔离 Chromium CTM；
     - 保存前必须调用 doc.subset_fonts() 压缩字体体积；
     - 交付前加 --preview 导出关键样页 PNG 目检版面。

使用方式：
  复制本文件到项目目录 `projects/<项目>\_build\build_pdf.py`，按需修改下方 BOOK_CONFIG 与 PARTS_SPEC，
  然后用馆藏工具环境（含 PyMuPDF）执行：
  python projects/<项目>/_build/build_pdf.py --preview
"""
from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pymupdf

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

EDGE_EXE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
WIN_FONTS = Path(r"C:\Windows\Fonts")
USER_FONTS = Path.home() / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts"

# ==================== 1. 按项目修改此处配置 ====================
BOOK_CONFIG = {
    "pdf_name": "译文_{{TOPIC}}_{{DATE}}.pdf",
    "html_name": "book_publish.html",
    "top_running_en": "BOOK TITLE : SUBTITLE",
    "title_zh": "主书名",
    "subtitle_zh": "副书名（无副题可留空）",
    "title_en": "Original English Title: Subtitle",
    "author_zh": "〔国别〕作者名　著",
    "author_en": "Author Name",
    "imprint_left": "PUBLISHER · YEAR",
    "imprint_right": "ISBN 000-0-00-000000-0",
    "dedication": "",  # 题献；原书无题献则留空，自动跳过题献页
    "running_book_title": "主书名：副书名",
    "keywords": "关键词1, 关键词2",
    "notes_file": "parts/99_注释.md",  # 若无译注可留空
}

# (分章文件名, 英文眉标, 中文章题, 页眉章名, 部信息或 None)
# 部信息格式：(part_id, "PART I", "第一部", ["第一章　……", "第二章　……"])
# 注意：部扉页严格按原书编排，不要擅自加译者概括副题。
PARTS_SPEC: list[tuple[str, str, str, str, tuple[str, str, str, list[str]] | None]] = [
    ("01_正文.md", "CHAPTER ONE", "第一章　标题", "第一章　标题", None),
]
# ===============================================================

CIRCLED_IDS = {ch: f"tn-{i}" for i, ch in enumerate("①②③", 1)}


@dataclass
class AnchorEntry:
    anchor_id: str
    level: int
    title: str
    kind: str  # "part" | "chapter" | "subsec" | "notes"
    running_title: str
    in_toc: bool = True


def render_inline(text: str, link_notes: bool = True) -> str:
    s = html.escape(text, quote=False)
    if link_notes:
        def _repl(m: re.Match[str]) -> str:
            ch = m.group(1)
            return f'<a class="tn-ref" href="#{CIRCLED_IDS[ch]}"><sup class="tnote">{ch}</sup></a>'
        s = re.sub(r"([①②③])", _repl, s)
    return s


def parse_chapter_blocks(md_text: str) -> list[tuple[str, str]]:
    raw_blocks = [b.strip() for b in re.split(r"\n\s*\n", md_text.strip()) if b.strip()]
    parsed: list[tuple[str, str]] = []
    for i, blk in enumerate(raw_blocks):
        if blk.startswith("## "):
            parsed.append(("h2", blk[3:].strip()))
        elif blk.startswith("### "):
            parsed.append(("h3", blk[4:].strip()))
        elif "\n——" in blk:
            parsed.append(("epigraph", blk))
        elif i > 0 and not raw_blocks[i - 1].startswith("#") and raw_blocks[i - 1].endswith("："):
            parsed.append(("bq", blk))
        else:
            parsed.append(("p", blk))
    return parsed


def build_font_css() -> str:
    def ff(family: str, path: Path, weight: str = "normal", style: str = "normal",
           urange: str = "", size_adjust: str = "") -> str:
        if not path.exists():
            return ""
        fmt = "truetype" if path.suffix.lower() in (".ttf", ".ttc") else "opentype"
        ur = f"\n  unicode-range: {urange};" if urange else ""
        sa = f"\n  size-adjust: {size_adjust};" if size_adjust else ""
        return (
            f"@font-face {{\n  font-family: '{family}';\n"
            f"  src: url('{path.resolve().as_uri()}') format('{fmt}');\n"
            f"  font-weight: {weight};\n  font-style: {style};{ur}{sa}\n}}\n"
        )

    latin = "U+0020-007E, U+00A0-00FF, U+2013, U+2018-2019"
    return "\n".join(filter(None, [
        ff("LatinSerif", WIN_FONTS / "GARA.TTF", "normal", "normal", latin, "108%"),
        ff("LatinSerif", WIN_FONTS / "GARAIT.TTF", "normal", "italic", latin, "108%"),
        ff("LatinSerif", WIN_FONTS / "GARABD.TTF", "700", "normal", latin, "108%"),
        ff("STSongBook", WIN_FONTS / "STSONG.TTF"),
        ff("STZhongsongBook", WIN_FONTS / "STZHONGS.TTF"),
        ff("STFangsongBook", WIN_FONTS / "STFANGSO.TTF"),
        ff("STKaitiBook", WIN_FONTS / "STKAITI.TTF"),
        ff("HSSans", USER_FONTS / "HarmonyOS_Sans_SC_Regular.ttf", "400"),
        ff("HSSans", USER_FONTS / "HarmonyOS_Sans_SC_Medium.ttf", "500"),
        ff("HSSans", USER_FONTS / "HarmonyOS_Sans_SC_Bold.ttf", "700"),
    ]))


CSS_BODY = """
@page { size: A4 portrait; margin: 26mm 28mm 25mm 28mm; }
@page cover { margin: 24mm 26mm 22mm 26mm; }
@page dedication { margin: 28mm 32mm 28mm 32mm; }
@page tocpage { margin: 25mm 28mm 24mm 28mm; }
@page partpage { margin: 28mm 30mm 28mm 30mm; }
* { box-sizing: border-box; }
html, body {
  margin: 0; padding: 0; background: #fff; color: #1a1d21;
  font-family: 'LatinSerif', 'STSongBook', 'SimSun', serif;
  font-size: 10.4pt; line-height: 1.88; font-kerning: normal;
  line-break: strict; hanging-punctuation: allow-end;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
a { color: inherit; text-decoration: none; }
.cover-page { page: cover; height: 251mm; display: flex; flex-direction: column; justify-content: space-between; }
.cover-top-band { border-top: 2.2pt solid #1c2e40; padding-top: 9pt; font-family: 'LatinSerif', serif; font-size: 8.2pt; letter-spacing: 0.14em; color: #5b6772; }
.cover-center { margin-top: 32mm; margin-bottom: auto; padding-left: 2mm; }
.cover-accent-rule { width: 34mm; height: 2pt; background: #9c7a44; margin-bottom: 14pt; }
h1.book-main-title { font-family: 'STZhongsongBook', serif; font-size: 32pt; font-weight: normal; letter-spacing: 0.16em; color: #13212f; margin: 0 0 8pt 0; line-height: 1.25; }
.book-subtitle { font-family: 'STZhongsongBook', serif; font-size: 15.5pt; letter-spacing: 0.28em; color: #3a4a58; margin: 0 0 18pt 0; }
.book-en-title { font-family: 'LatinSerif', serif; font-style: italic; font-size: 12.5pt; color: #5a6570; margin: 0 0 28pt 0; }
.book-author-block { border-left: 1.8pt solid #1c2e40; padding: 2pt 0 2pt 12pt; }
.book-author-cn { font-family: 'STZhongsongBook', serif; font-size: 12pt; letter-spacing: 0.1em; color: #1d2730; margin: 0 0 3pt 0; }
.book-author-en { font-family: 'LatinSerif', serif; font-size: 9.8pt; color: #5a6570; letter-spacing: 0.05em; margin: 0; }
.cover-footer-imprint { border-top: 0.7pt solid #cfd5db; padding-top: 10pt; display: flex; justify-content: space-between; font-family: 'LatinSerif', serif; font-size: 8.6pt; letter-spacing: 0.12em; color: #6b7580; }
.dedication-page { page: dedication; break-before: page; height: 241mm; display: flex; flex-direction: column; justify-content: center; align-items: center; text-align: center; padding-bottom: 34mm; }
.dedication-text { font-family: 'STKaitiBook', serif; font-size: 13pt; letter-spacing: 0.1em; color: #262b30; margin: 0 0 14pt 0; }
.dedication-orn { font-size: 10pt; color: #9c7a44; letter-spacing: 0.4em; margin: 0; }
.toc-page { page: tocpage; break-before: page; }
.toc-header { margin: 4mm 0 16pt 0; padding-bottom: 8pt; border-bottom: 1.2pt solid #1c2e40; display: flex; justify-content: space-between; align-items: baseline; }
.toc-header h2 { font-family: 'STZhongsongBook', serif; font-size: 17pt; font-weight: normal; letter-spacing: 0.35em; color: #13212f; margin: 0; }
.toc-header .en { font-family: 'LatinSerif', serif; font-size: 9pt; letter-spacing: 0.18em; color: #7c8791; }
.toc-row { display: flex; align-items: baseline; line-height: 2.05; }
.toc-row.kind-part { margin: 11pt 0 2pt 0; font-family: 'HSSans', sans-serif; font-size: 9.6pt; font-weight: 500; color: #8f6e3b; letter-spacing: 0.08em; }
.toc-row.kind-chapter { font-family: 'STZhongsongBook', serif; font-size: 10.4pt; color: #1c242b; }
.toc-row.kind-chapter.indented { padding-left: 1.6em; }
.toc-row.kind-notes { margin-top: 10pt; padding-top: 6pt; border-top: 0.5pt solid #dce0e4; font-family: 'STZhongsongBook', serif; font-size: 10pt; color: #39444e; }
.toc-title { flex: 0 0 auto; }
.toc-dots { flex: 1 1 auto; border-bottom: 0.6pt dotted #b8c0c8; margin: 0 7pt 3pt 7pt; min-width: 12pt; }
.toc-page-num { flex: 0 0 auto; font-family: 'LatinSerif', serif; font-size: 9.6pt; color: #46525e; min-width: 22pt; text-align: right; }
.part-opener { page: partpage; break-before: page; height: 241mm; display: flex; flex-direction: column; justify-content: center; padding-bottom: 28mm; }
.part-en-label { font-family: 'LatinSerif', serif; font-size: 10pt; letter-spacing: 0.24em; color: #9c7a44; margin: 0 0 8pt 0; }
.part-zh-title { font-family: 'STZhongsongBook', serif; font-size: 24pt; font-weight: normal; letter-spacing: 0.28em; color: #13212f; margin: 0 0 10pt 0; }
.part-rule { width: 26mm; height: 1.5pt; background: #1c2e40; margin: 0 0 18pt 0; }
.part-chapters { list-style: none; margin: 0; padding: 0; font-family: 'HSSans', sans-serif; font-size: 9.2pt; line-height: 2.0; color: #69747e; }
section.chapter, section.notes-chapter { break-before: page; }
.chapter-head { padding-top: 14mm; margin-bottom: 16pt; padding-bottom: 10pt; border-bottom: 0.9pt solid #1c2e40; break-after: avoid; }
.chapter-en-kicker { font-family: 'LatinSerif', serif; font-size: 8.2pt; letter-spacing: 0.2em; color: #9c7a44; margin: 0 0 5pt 0; }
h2.chapter-title { font-family: 'STZhongsongBook', serif; font-size: 18pt; font-weight: normal; line-height: 1.38; letter-spacing: 0.06em; color: #13212f; margin: 0; }
.epigraph-box { margin: 0 0 13pt 1.6em; padding: 3pt 0 3pt 11pt; border-left: 1.5pt solid #b8a078; font-family: 'STKaitiBook', serif; font-size: 9.9pt; line-height: 1.78; color: #2f363d; break-inside: avoid; }
.epigraph-body { margin: 0 0 3pt 0; text-indent: 0; text-align: justify; }
.epigraph-attr { margin: 0; text-indent: 0; text-align: right; font-size: 9.3pt; color: #57626c; }
h3.sec-title { font-family: 'HSSans', sans-serif; font-size: 11.6pt; font-weight: 500; line-height: 1.45; letter-spacing: 0.04em; color: #162838; margin: 20pt 0 9pt 0; padding-left: 7pt; border-left: 2.2pt solid #9c7a44; break-after: avoid; }
p.body-p { margin: 0 0 6.5pt 0; text-indent: 2em; text-align: justify; orphans: 2; widows: 2; }
blockquote.bq { margin: 9pt 1.1em 10.5pt 1.8em; padding: 4pt 0 4pt 11pt; border-left: 1.4pt solid #939ea8; font-family: 'LatinSerif', 'STFangsongBook', serif; font-size: 9.8pt; line-height: 1.80; color: #24292e; text-align: justify; orphans: 2; widows: 2; }
blockquote.bq p { margin: 0; text-indent: 2em; }
blockquote.bq.verse p { text-indent: 0; }
sup.tnote { font-family: 'HSSans', sans-serif; font-size: 0.68em; font-weight: 700; line-height: 0; vertical-align: super; color: #8c2d2d; margin: 0 0.6pt; }
p.trans-note { font-size: 9.4pt; line-height: 1.76; color: #24292e; margin: 0 0 8.5pt 0; padding-left: 1.9em; text-indent: -1.9em; text-align: justify; }
p.trans-note .t-num { font-family: 'HSSans', sans-serif; font-weight: 700; color: #8c2d2d; }
"""


def build_html(proj: Path, page_numbers: dict[str, int] | None = None) -> tuple[str, list[AnchorEntry]]:
    parts_dir = proj / "parts"
    anchors: list[AnchorEntry] = []
    cache = []
    in_part = False
    sub_n = 0

    for idx, spec in enumerate(PARTS_SPEC):
        fname, en_kicker, zh_title, run_title, part_info = spec
        blocks = parse_chapter_blocks((parts_dir / fname).read_text(encoding="utf-8"))
        cache.append((spec, blocks))
        if part_info is not None:
            pid, _, pzh, _ = part_info
            anchors.append(AnchorEntry(pid, 1, pzh, "part", "", True))
            in_part = True
        clevel = 2 if in_part else 1
        anchors.append(AnchorEntry(f"chap-{idx:02d}", clevel, zh_title, "chapter", run_title, True))
        for btype, bcontent in blocks:
            if btype == "h3":
                sub_n += 1
                anchors.append(AnchorEntry(f"sub-{sub_n:03d}", clevel + 1, bcontent, "subsec", run_title, False))

    notes_path = proj / BOOK_CONFIG["notes_file"] if BOOK_CONFIG["notes_file"] else None
    has_notes = bool(notes_path and notes_path.is_file())
    if has_notes:
        anchors.append(AnchorEntry("chap-notes", 1, "注释", "notes", "注释", True))

    chunks: list[str] = []
    sub_html = f'<p class="book-subtitle">{html.escape(BOOK_CONFIG["subtitle_zh"])}</p>' if BOOK_CONFIG["subtitle_zh"] else ""
    chunks.append(f"""
<section class="cover-page" id="cover-page">
  <div class="cover-top-band"><span>{html.escape(BOOK_CONFIG["top_running_en"])}</span></div>
  <div class="cover-center">
    <div class="cover-accent-rule"></div>
    <h1 class="book-main-title">{html.escape(BOOK_CONFIG["title_zh"])}</h1>
    {sub_html}
    <p class="book-en-title">{html.escape(BOOK_CONFIG["title_en"])}</p>
    <div class="book-author-block">
      <p class="book-author-cn">{html.escape(BOOK_CONFIG["author_zh"])}</p>
      <p class="book-author-en">{html.escape(BOOK_CONFIG["author_en"])}</p>
    </div>
  </div>
  <div class="cover-footer-imprint">
    <span>{html.escape(BOOK_CONFIG["imprint_left"])}</span>
    <span>{html.escape(BOOK_CONFIG["imprint_right"])}</span>
  </div>
</section>
""")

    if BOOK_CONFIG["dedication"]:
        chunks.append(
            '<section class="dedication-page" id="dedication-page">\n'
            f'  <p class="dedication-text">{html.escape(BOOK_CONFIG["dedication"])}</p>\n'
            '  <p class="dedication-orn">＊　＊　＊</p>\n</section>\n'
        )

    toc_rows = []
    for a in anchors:
        if not a.in_toc:
            continue
        pstr = str(page_numbers[a.anchor_id]) if (page_numbers and a.anchor_id in page_numbers) else "…"
        cls = "toc-row kind-part" if a.kind == "part" else (
            "toc-row kind-notes" if a.kind == "notes" else (
                "toc-row kind-chapter indented" if a.level == 2 else "toc-row kind-chapter"
            )
        )
        toc_rows.append(
            f'<a class="{cls}" href="#{a.anchor_id}">'
            f'<span class="toc-title">{html.escape(a.title)}</span>'
            f'<span class="toc-dots"></span><span class="toc-page-num">{pstr}</span></a>'
        )
    chunks.append(
        '<section class="toc-page" id="toc-page">\n'
        '  <div class="toc-header"><h2>目录</h2><span class="en">CONTENTS</span></div>\n'
        '  <div class="toc-list">\n' + "\n".join("    " + r for r in toc_rows) + '\n  </div>\n</section>\n'
    )

    sub_i = 0
    for idx, (spec, blocks) in enumerate(cache):
        _, en_kicker, zh_title, _, part_info = spec
        if part_info is not None:
            pid, pen, pzh, pchaps = part_info
            lis = "".join(f"<li>{html.escape(c)}</li>" for c in pchaps)
            chunks.append(
                f'<section class="part-opener" id="{pid}">\n'
                f'  <p class="part-en-label">{html.escape(pen)}</p>\n'
                f'  <h2 class="part-zh-title">{html.escape(pzh)}</h2>\n'
                f'  <div class="part-rule"></div>\n  <ul class="part-chapters">{lis}</ul>\n</section>\n'
            )
        sec = [
            f'<section class="chapter" id="chap-{idx:02d}">',
            f'  <header class="chapter-head"><p class="chapter-en-kicker">{html.escape(en_kicker)}</p>'
            f'<h2 class="chapter-title">{html.escape(zh_title)}</h2></header>',
        ]
        for btype, bcontent in blocks:
            if btype == "h2":
                continue
            if btype == "h3":
                sub_i += 1
                sec.append(f'  <h3 class="sec-title" id="sub-{sub_i:03d}">{render_inline(bcontent)}</h3>')
            elif btype == "epigraph":
                lns = bcontent.splitlines()
                body_q = "<br>".join(render_inline(x.strip()) for x in lns[:-1] if x.strip())
                sec.append(
                    f'  <div class="epigraph-box"><p class="epigraph-body">{body_q}</p>'
                    f'<p class="epigraph-attr">{render_inline(lns[-1].strip())}</p></div>'
                )
            elif btype == "bq":
                if "\n" in bcontent:
                    inner = "<br>".join(render_inline(x.strip()) for x in bcontent.splitlines() if x.strip())
                    sec.append(f'  <blockquote class="bq verse"><p>{inner}</p></blockquote>')
                else:
                    sec.append(f'  <blockquote class="bq"><p>{render_inline(bcontent)}</p></blockquote>')
            else:
                sec.append(f'  <p class="body-p">{render_inline(bcontent)}</p>')
        sec.append("</section>\n")
        chunks.append("\n".join(sec))

    if has_notes and notes_path:
        raw_n = notes_path.read_text(encoding="utf-8").strip()
        np_list = [b.strip() for b in re.split(r"\n\s*\n", raw_n) if b.strip() and not b.strip().startswith("#")]
        nsec = [
            '<section class="notes-chapter" id="chap-notes">',
            '  <header class="chapter-head"><p class="chapter-en-kicker">NOTES</p><h2 class="chapter-title">注释</h2></header>',
        ]
        for np in np_list:
            np = np.replace("，详参项目笔记。", "，特作说明。")
            m = re.match(r"^([①②③])\s*(.*)$", np, re.S)
            if m:
                num, rest = m.group(1), m.group(2).strip()
                nsec.append(f'  <p class="trans-note" id="{CIRCLED_IDS[num]}"><span class="t-num">{num}</span>　{render_inline(rest, False)}</p>')
            else:
                nsec.append(f'  <p class="trans-note">{render_inline(np, False)}</p>')
        nsec.append("</section>\n")
        chunks.append("\n".join(nsec))

    full_html = (
        f'<!DOCTYPE html>\n<html lang="zh-CN">\n<head><meta charset="utf-8">'
        f'<title>{html.escape(BOOK_CONFIG["title_zh"])}</title>'
        f'<style>{build_font_css()}{CSS_BODY}</style></head>\n<body>\n'
        + "\n".join(chunks) + "\n</body></html>\n"
    )
    return full_html, anchors


def render_edge(html_path: Path, out_pdf: Path, profile_dir: Path) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    res = subprocess.run([
        str(EDGE_EXE), "--headless=new", "--disable-gpu", "--no-sandbox",
        "--allow-file-access-from-files", "--no-pdf-header-footer",
        f"--user-data-dir={profile_dir}", f"--print-to-pdf={out_pdf}",
        html_path.resolve().as_uri(),
    ], capture_output=True, text=True, timeout=180)
    if res.returncode != 0 or not out_pdf.exists():
        raise RuntimeError(f"Edge failed (rc={res.returncode}): {res.stderr[:400]}")


def locate_anchors(pdf_path: Path, anchors: list[AnchorEntry]) -> tuple[dict[str, int], int]:
    doc = pymupdf.open(str(pdf_path))
    n = doc.page_count
    found: dict[str, int] = {}
    for pno in range(min(6, n)):
        for lk in doc[pno].get_links():
            nd, pg = lk.get("nameddest"), lk.get("page")
            if nd and isinstance(pg, int) and pg >= 0 and nd not in found:
                found[nd] = pg
    plines = [[re.sub(r"\s+", "", ln) for ln in doc[p].get_text("text").splitlines() if ln.strip()] for p in range(n)]
    majors = [i for i, a in enumerate(anchors) if a.kind != "subsec"]
    for mp, ai in enumerate(majors):
        sp = found.get(anchors[ai].anchor_id, 0)
        ep = found.get(anchors[majors[mp + 1]].anchor_id, n) if mp + 1 < len(majors) else n
        cur = sp
        end_ai = majors[mp + 1] if mp + 1 < len(majors) else len(anchors)
        for si in range(ai + 1, end_ai):
            key = re.sub(r"\s+", "", anchors[si].title)
            hit = next((p for p in range(cur, min(ep, n)) if any(ln == key or key in ln for ln in plines[p])), cur)
            found[anchors[si].anchor_id] = hit
            cur = hit
    doc.close()
    return found, n


def postprocess(raw_pdf: Path, out_pdf: Path, anchors: list[AnchorEntry],
                ap: dict[str, int], body_start: int, toc_pno_1idx: int) -> tuple[int, int]:
    doc = pymupdf.open(str(raw_pdf))
    n = doc.page_count
    no_hdr, no_ftr = set(range(body_start)), set(range(body_start))
    spans: list[tuple[int, str]] = []
    for a in anchors:
        p = ap.get(a.anchor_id)
        if p is None:
            continue
        if a.kind == "part":
            no_hdr.add(p)
            no_ftr.add(p)
        elif a.kind in ("chapter", "notes"):
            no_hdr.add(p)
            spans.append((p, a.running_title))
    spans.sort()

    f_sans = pymupdf.Font(fontfile=str(USER_FONTS / "HarmonyOS_Sans_SC_Regular.ttf"))
    f_serif = pymupdf.Font(fontfile=str(WIN_FONTS / "STSONG.TTF"))
    mm = 72.0 / 25.4
    mx, hy, ry, fy = 28.0 * mm, 16.5 * mm, 18.8 * mm, 297.0 * mm - 13.5 * mm

    for pno in range(n):
        page = doc[pno]
        if (pno not in no_hdr) or (pno not in no_ftr):
            page.wrap_contents()  # 必调：隔离 Chromium CTM 矩阵
        w = page.rect.width
        if pno not in no_hdr:
            rtitle = next((rt for sp, rt in reversed(spans) if sp <= pno), "")
            tw = pymupdf.TextWriter(page.rect)
            tw.append((mx, hy), BOOK_CONFIG["running_book_title"], font=f_sans, fontsize=7.8)
            if rtitle:
                tw.append((w - mx - f_sans.text_length(rtitle, fontsize=7.8), hy), rtitle, font=f_sans, fontsize=7.8)
            tw.write_text(page, color=(0.45, 0.49, 0.53))
            sh = page.new_shape()
            sh.draw_line(pymupdf.Point(mx, ry), pymupdf.Point(w - mx, ry))
            sh.finish(color=(0.82, 0.84, 0.86), width=0.45)
            sh.commit()
        if pno not in no_ftr:
            lbl = f"—  {pno - body_start + 1}  —"
            twf = pymupdf.TextWriter(page.rect)
            twf.append(((w - f_serif.text_length(lbl, fontsize=8.4)) / 2.0, fy), lbl, font=f_serif, fontsize=8.4)
            twf.write_text(page, color=(0.38, 0.41, 0.45))

    doc.set_page_labels([
        {"startpage": 0, "style": "r", "firstpagenum": 1},
        {"startpage": body_start, "style": "D", "firstpagenum": 1},
    ])
    toc = [[1, "封面", 1], [1, "目录", toc_pno_1idx]]
    for a in anchors:
        if a.anchor_id in ap:
            toc.append([a.level, a.title, ap[a.anchor_id] + 1])
    doc.set_toc(toc)
    doc.set_metadata({
        "title": BOOK_CONFIG["running_book_title"],
        "author": f'{BOOK_CONFIG["author_zh"]}（{BOOK_CONFIG["author_en"]}）',
        "subject": BOOK_CONFIG["title_en"],
        "keywords": BOOK_CONFIG["keywords"],
        "creator": "",
        "producer": "",
    })
    doc.subset_fonts()
    tmp = out_pdf.with_suffix(".tmp.pdf")
    doc.save(str(tmp), garbage=4, deflate=True, clean=True)
    doc.close()
    tmp.replace(out_pdf)
    return n, len(toc)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--preview", action="store_true")
    args = ap.parse_args()

    proj = Path(args.project).resolve()
    bdir = proj / "_build"
    bdir.mkdir(parents=True, exist_ok=True)
    hpath, p1, p2, prof = bdir / BOOK_CONFIG["html_name"], bdir / "pass1.pdf", bdir / "pass2.pdf", bdir / "edge_profile"
    out = proj / BOOK_CONFIG["pdf_name"]

    h1, anchors = build_html(proj, None)
    hpath.write_text(h1, encoding="utf-8")
    render_edge(hpath, p1, prof)
    ap1, _ = locate_anchors(p1, anchors)
    bs1 = ap1["chap-00"]
    nums1 = {k: v - bs1 + 1 for k, v in ap1.items()}

    h2, _ = build_html(proj, nums1)
    hpath.write_text(h2, encoding="utf-8")
    render_edge(hpath, p2, prof)
    ap2, _ = locate_anchors(p2, anchors)
    bs2 = ap2["chap-00"]
    toc_pno = 3 if BOOK_CONFIG["dedication"] else 2
    n, nbm = postprocess(p2, out, anchors, ap2, bs2, toc_pno)
    print(f"[OK] {out.name}: {n} 页, 书签 {nbm} 条, {out.stat().st_size / 1048576:.2f} MB")

    if args.preview:
        prev = bdir / "preview"
        prev.mkdir(exist_ok=True)
        doc = pymupdf.open(str(out))
        for p in sorted({1, toc_pno, bs2 + 1, min(bs2 + 2, n), n}):
            doc[p - 1].get_pixmap(dpi=140).save(str(prev / f"page_{p:03d}.png"))
        doc.close()
        print(f"[Preview] 样页已输出至 {prev}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
