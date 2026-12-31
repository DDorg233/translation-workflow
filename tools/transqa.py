#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""transqa.py —— 翻译项目确定性质检（六项）

给翻译项目做**可判定**的机械质检：不做语义判断，只抓规则能抓的错。
半判定的项目一律降级成 WARN/INFO，并在条目里写清理由。

六项检查
    contrast  对照_*.md ↔ 译文_*.md：段对齐、逐段文本逐字一致、段末注号集合一致
    notes     正文角标 ↔ 文末注：体系唯一、编号连续唯一、条目数=角标数、原注/译注分家
    terms     术语表_*.md：重复行/预留节重叠（ERROR）、源词出现而译名缺失或漂移（WARN）
    numbers   有对照处：原文数字是否在译文出现（缺→WARN，疑似换算→INFO）
    structure 译文空段、连续重复段、对照↔终稿段数比异常、注节与正文角标失衡
    publish   译文_*_发表版.md：正文区行内标记/分隔线/H1（ERROR）、元信息/注释数（WARN）

用法
    py -3 tools/\transqa.py --project "翻译\\2026-11_XXX"
    py -3 tools/\transqa.py --project "翻译\\2026-12_XXX" --source "原文目录或文件"
    py -3 tools/\transqa.py --root 翻译
    py -3 tools/\transqa.py --root 翻译 --only contrast,notes
    py -3 tools/\transqa.py --project "翻译\\XXX" --json --out 报告.json

退出码
    0 = 无 ERROR          1 = 有 ERROR          2 = 读取/参数错误

只读：本脚本只读被检文件，只写 --out 指定的报告。
仅用 Python 标准库（3.9+，本机 3.14 实测）。
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

__version__ = "1.2"

# ---------------------------------------------------------------- 基础常量

CHECK_ORDER = ["contrast", "notes", "terms", "numbers", "structure", "publish"]
CHECK_TITLE = {
    "contrast": "对照同步",
    "notes": "注号",
    "terms": "术语表",
    "numbers": "数字",
    "structure": "结构",
    "publish": "发表版格式",
}
SEV_ORDER = {"ERROR": 0, "WARN": 1, "INFO": 2}

# 圈号 ①—⑳、㉑—㉟、㊱—㊿（任务口径：①–㊿）
CIRCLED_CHARS = (
    "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
    "㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟"
    "㊱㊲㊳㊴㊵㊶㊷㊸㊹㊺㊻㊼㊽㊾㊿"
)
CIRCLED_VALUE = {ch: i + 1 for i, ch in enumerate(CIRCLED_CHARS)}

RE_CIRCLED = re.compile("[" + re.escape(CIRCLED_CHARS) + "]")
RE_BRACKET_NOTE = re.compile(r"【(\d{1,2})】")
RE_FOOTNOTE = re.compile(r"\[\^([A-Za-z]{0,2}\d{1,3})\]")
RE_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
RE_HR = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
RE_WS = re.compile(r"\s+")

SEG_BRACKET_RE = re.compile(r"^(#{2,4})\s*\[([^\[\]]{1,40})\]\s*(.*)$")
SEG_SECTION_RE = re.compile(r"^(#{2,4})\s*(§\s*\d+[A-Za-z]?)\s*(.*)$")

# 文件类型
PAT_CONTRAST = re.compile(r"^对照_.+\.md$")
PAT_TRANSLATION = re.compile(r"^译文_.+\.md$")
PAT_PUBLISH = re.compile(r"^译文_.+_发表版\.md$")
PAT_TERMS = re.compile(r"^术语表_.+\.md$")
PAT_WHOLEBOOK = re.compile(r"全译.*\.md$")

# 对照头里若声明「译注不在本文件重复 / 角标不在本文件」，则跳过注号同步检查
RE_NO_MARKER_DECL = re.compile(
    r"(?:译注|角标|注号)[^\n]{0,30}(?:不在|不重复|不录|只出现在)"
)


class CliError(Exception):
    """参数 / 读取层面的致命错误（退出码 2）。"""


class ReadError(Exception):
    """单个文件读取 / 解码失败（不致命：记 WARN 后跳过该文件）。"""


# ---------------------------------------------------------------- 通用工具


def issue(check: str, severity: str, path, line, code: str, message: str) -> dict:
    """一条检查结果。line 为 1 基行号或 None；path 为显示用路径字符串。"""
    return {
        "check": check,
        "severity": severity,
        "path": str(path) if path is not None else "",
        "line": line,
        "code": code,
        "message": message,
    }


def sev_rank(sev: str) -> int:
    return SEV_ORDER.get(sev, 9)


def check_rank(check: str) -> int:
    try:
        return CHECK_ORDER.index(check)
    except ValueError:
        return len(CHECK_ORDER)


def norm_ws(text: str) -> str:
    return RE_WS.sub(" ", text).strip()


def strip_note_markers(text: str) -> str:
    text = RE_CIRCLED.sub("", text)
    text = RE_BRACKET_NOTE.sub("", text)
    text = RE_FOOTNOTE.sub("", text)
    return text


def strip_md(text: str) -> str:
    return text.replace("**", "").replace("`", "").replace("*", "")


def norm_for_compare(text: str) -> str:
    """对照↔终稿逐字比对口径：去注号后归一化空白。

    额外去掉「两个 CJK/全角字符之间的空格」——注号剥除后常留下一个孤立空格
    （如「示例。[^1] 但」→「示例。 但」），那不是文字差异。
    """
    t = norm_ws(strip_note_markers(text))
    return re.sub(
        r"(?<=[\u2e80-\u9fff\u3000-\u303f\uff00-\uffef])"
        r"[ \t]+(?=[\u2e80-\u9fff\u3000-\u303f\uff00-\uffef])",
        "", t)


def read_lines(path: Path):
    """读文本 → (按 \\n 切分的行列表, 编码)。UTF-8(BOM) → UTF-8 → GB18030。"""
    try:
        data = path.read_bytes()
    except OSError as ex:
        raise ReadError(f"读文件失败：{ex}")
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        return lines, enc
    raise ReadError("解码失败（UTF-8 / GB18030 均不可解）")


def display_path(path: Path, base: Path) -> str:
    """相对当前目录显示（不在其下则给绝对路径）。"""
    try:
        return str(path.relative_to(base))
    except ValueError:
        return str(path)


def short(text: str, width: int = 40) -> str:
    text = norm_ws(text)
    return text if len(text) <= width else text[:width] + "…"


def fmt_line(line) -> str:
    return "" if line is None else f":{line}"


# ---------------------------------------------------------------- 文档模型


class Block:
    """一个 Markdown 块：标题 / 段落 / 分隔线。"""

    __slots__ = ("kind", "start", "end", "lines", "level", "title", "section")

    def __init__(self, kind, start, end, lines, level=0, title=""):
        self.kind = kind          # heading / para / hr
        self.start = start        # 1 基起始行
        self.end = end            # 1 基结束行（含）
        self.lines = lines        # 原始行（未去 blockquote 前缀）
        self.level = level
        self.title = title
        self.section = ()         # 所在标题栈（tuple of str）

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def __repr__(self):  # pragma: no cover - 调试用
        return f"<Block {self.kind} {self.start}-{self.end} {self.title!r}>"


def _parse_blocks(lines):
    """把行切成块。blockquote 段落：去掉行首 '>'，单独一行 '>' 视为段内分隔。"""
    blocks = []
    i, n = 0, len(lines)
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s:
            i += 1
            continue
        m = RE_HEADING.match(raw)
        if m:
            blocks.append(Block("heading", i + 1, i + 1, [raw],
                                level=len(m.group(1)), title=m.group(2).strip()))
            i += 1
            continue
        if RE_HR.match(raw):
            blocks.append(Block("hr", i + 1, i + 1, [raw]))
            i += 1
            continue
        # 段落：一直吃到空行 / 标题 / 分隔线；quote 与普通行分开，裸 '>' 分段
        j = i
        cur_lines = []
        cur_quote = None
        para_blocks = []
        while j < n:
            lj = lines[j]
            sj = lj.strip()
            if not sj:
                break
            if RE_HEADING.match(lj) or RE_HR.match(lj):
                break
            if sj == ">":
                if cur_lines:
                    para_blocks.append((j, cur_lines))
                    cur_lines = []
                    cur_quote = None
                j += 1
                continue
            is_quote = sj.startswith(">")
            if cur_quote is not None and is_quote != cur_quote and cur_lines:
                para_blocks.append((j, cur_lines))
                cur_lines = []
            cur_quote = is_quote
            if is_quote:
                cur_lines.append(re.sub(r"^>\s?", "", sj))
            else:
                cur_lines.append(lj)
            j += 1
        if cur_lines:
            para_blocks.append((j, cur_lines))
        for end_i, plines in para_blocks:
            # 按块首行在 lines[i:j] 里重扫定位，保证行号（blockquote 的裸 `>` 不计数）
            start_ln = _para_start(lines, i, j, plines)
            blocks.append(Block("para", start_ln, start_ln + len(plines) - 1,
                                plines))
        i = j if j > i else i + 1
    return blocks


def _para_start(lines, i, j, plines) -> int:
    """在 lines[i:j] 里找 plines 的首行行号（1 基）。"""
    if not plines:
        return i + 1
    first = plines[0]
    for k in range(i, j):
        cand = lines[k]
        if cand.strip() == ">":
            continue
        if cand.strip().startswith(">"):
            cand = re.sub(r"^>\s?", "", cand.strip())
        if cand == first:
            return k + 1
    return i + 1


def assign_sections(blocks):
    stack = []
    for b in blocks:
        if b.kind == "heading":
            while stack and stack[-1][0] >= b.level:
                stack.pop()
            stack.append((b.level, b.title))
            b.section = tuple(t for _, t in stack)
        else:
            b.section = tuple(t for _, t in stack)


# 段落标题分类：注节 / 非正文节
RE_NOTE_ORIGIN = re.compile(
    r"^(注|原文注|原文注释|原注|注[（(]|notes?$|note\b)", re.I)
RE_NOTE_TRANS = re.compile(r"(学习附注|译注|译者注|翻译注|译注[（(])")
RE_NOTE_TITLE_EXACT_ORIGIN = {"注", "原文注", "原文注释", "原注"}
RE_NOTE_TITLE_EXACT_TRANS = {"注释", "译注", "译者注", "学习附注", "注释（译注）"}

RE_EXCLUDED_SECTION = re.compile(
    r"^(导读|译序|序言|说明|索引|待确认|未决|改动|初稿|审校|校订|备注|附录|附记|"
    r"接头|与前|文献|参考|译后|后记|自检|术语|对照|版本|写作|方法|致谢|目录|"
    r"题记|引言|脚注|译者按|编者按|摘要)"
)

RE_FRONT_META = re.compile(
    r"^(?:\*\*(底本|章节|档位|语域|页码|日期|中译说明|原题|副题|作者|出处|"
    r"类型|范围|说明)\*\*|-\s*(原题|作者|原文|中译|副题))"
)


def heading_note_kind(title: str):
    """标题 → 'origin' / 'trans' / None。"""
    t = (title or "").strip()
    if not t:
        return None
    if t in RE_NOTE_TITLE_EXACT_ORIGIN:
        return "origin"
    if t in RE_NOTE_TITLE_EXACT_TRANS:
        return "trans"
    if RE_NOTE_TRANS.search(t):
        return "trans"
    if RE_NOTE_ORIGIN.match(t):
        return "origin"
    if t.lower() in ("note", "notes"):
        return "origin"
    return None


def is_excluded_section(title: str) -> bool:
    t = (title or "").strip()
    if not t:
        return False
    # 「一、C1…」这类带序号的正文节不应被前缀误伤
    t2 = re.sub(r"^[一二三四五六七八九十百]+[、.．]\s*", "", t)
    t2 = re.sub(r"^[（(][一二三四五六七八九十百]+[）)]\s*", "", t2)
    t2 = re.sub(r"^\d+[、.．]\s*", "", t2)
    return bool(RE_EXCLUDED_SECTION.match(t2))


def entry_key(text: str):
    """文末注条目首行 → (system, range, value)。不能识别返回 None。

    system: circled / bracket / footnote / num
    range : n（普通注号）/ t（[^tN] 译注号段）
    """
    s = text.strip()
    if not s:
        return None
    s = re.sub(r"^(?:[-*+]\s+)", "", s)
    core = s
    while core.startswith("**"):
        core = core[2:]
    core = core.lstrip("*").lstrip()
    m = re.match(r"^([" + re.escape(CIRCLED_CHARS) + r"])", core)
    if m:
        return ("circled", "n", CIRCLED_VALUE[m.group(1)])
    m = re.match(r"^【(\d{1,2})】", core)
    if m:
        return ("bracket", "n", int(m.group(1)))
    m = re.match(r"^\[\^([A-Za-z]{0,2})(\d{1,3})\]\s*[:：]", core)
    if m:
        pref = m.group(1).lower()
        return ("footnote", "t" if pref else "n", int(m.group(2)))
    m = re.match(r"^(\d{1,2})[.、)）]\s*\S", core)
    if m:
        return ("num", "n", int(m.group(1)))
    return None


def find_markers(text: str):
    """一段文本里的全部注号 → [(system, range, value, offset)]。"""
    out = []
    for m in RE_CIRCLED.finditer(text):
        out.append(("circled", "n", CIRCLED_VALUE[m.group(0)], m.start()))
    for m in RE_BRACKET_NOTE.finditer(text):
        out.append(("bracket", "n", int(m.group(1)), m.start()))
    for m in RE_FOOTNOTE.finditer(text):
        key = m.group(1)
        pref = re.match(r"[A-Za-z]*", key).group(0).lower()
        num = int(re.sub(r"[A-Za-z]", "", key))
        out.append(("footnote", "t" if pref else "n", num, m.start()))
    out.sort(key=lambda x: x[3])
    return out


def marker_label(system: str, rng: str, value) -> str:
    if system == "circled":
        return CIRCLED_CHARS[value - 1] if 1 <= value <= len(CIRCLED_CHARS) else f"({value})"
    if system == "bracket":
        return f"【{value}】"
    if system == "footnote":
        return f"[^{'t' if rng == 't' else ''}{value}]"
    return str(value)


def marker_multiset(text: str):
    from collections import Counter
    return Counter((s, r, v) for s, r, v, _ in find_markers(text))


# ---------------------------------------------------------------- 文档解析


class Doc:
    """一份 Markdown 文件的结构化视图。"""

    def __init__(self, path: Path, display: str):
        self.path = path
        self.display = display
        self.lines, self.encoding = read_lines(path)
        self.blocks = _parse_blocks(self.lines)
        assign_sections(self.blocks)
        self.n_blocks = len(self.blocks)
        self.body_start = self._find_body_start()
        self.body_blocks = []
        self.notes_sections = []   # [{kind,title,line,entries:[{system,range,value,line,text}]}]
        self._split_regions()

    # ---- 分区

    def _find_body_start(self) -> int:
        # 优先：前 40 行内的第一条 ---（长破折号分隔线）之后即正文
        for b in self.blocks:
            if b.start > 40:
                break
            if b.kind == "hr":
                return b.end + 1
        # 退路：跳过 H1 标题与元信息行
        for b in self.blocks:
            if b.kind == "heading" and b.level == 1:
                continue
            t = b.text.strip()
            if t.startswith(">") or RE_FRONT_META.match(t) or t.startswith("- "):
                continue
            return b.start
        return 1

    def _split_regions(self):
        note_heads = []   # [(block_idx, kind)]
        for idx, b in enumerate(self.blocks):
            if b.start < self.body_start or b.kind != "heading":
                continue
            kind = heading_note_kind(b.title)
            if kind:
                note_heads.append((idx, kind))

        note_ranges = []   # [(idx, kind)]
        for pos, (idx, kind) in enumerate(note_heads):
            b = self.blocks[idx]
            end_idx = self.n_blocks
            for k in range(idx + 1, self.n_blocks):
                nb = self.blocks[k]
                if nb.kind == "heading" and nb.level <= b.level:
                    end_idx = k
                    break
            note_ranges.append((idx, end_idx, kind))

        child_of = {}
        for a in range(len(note_ranges)):
            ia, ea, _ = note_ranges[a]
            for c in range(len(note_ranges)):
                if c == a:
                    continue
                ic, ec, _ = note_ranges[c]
                if ia < ic < ea:
                    child_of.setdefault(a, []).append(c)

        # 正文块 & 注节
        note_block_ids = {}
        for ri, (idx, end_idx, kind) in enumerate(note_ranges):
            start = self.blocks[idx].start
            end = (self.blocks[end_idx].start - 1) if end_idx < self.n_blocks else 10 ** 9
            note_block_ids[ri] = (start, end, kind)

        hr_reset_excluded = False
        for idx, b in enumerate(self.blocks):
            if b.start < self.body_start:
                continue
            if b.kind == "heading":
                hr_reset_excluded = False
                continue
            owner = None
            for ri, (start, end, kind) in note_block_ids.items():
                if start <= b.start <= end:
                    if owner is None or start >= note_block_ids[owner][0]:
                        owner = ri
            if owner is not None:
                continue
            # 非正文节（导读/待确认/索引/目录…）；若节内遇 --- 分隔线，视为切回正文
            in_excluded = any(is_excluded_section(t) for t in b.section)
            if in_excluded and not hr_reset_excluded:
                if b.kind == "hr":
                    hr_reset_excluded = True
                continue
            if b.kind == "para":
                # 发表版的 4 行元信息（- 原题／作者／原文／中译）不算正文
                first = (b.lines[0] if b.lines else "").strip()
                if RE_FRONT_META.match(first):
                    continue
                self.body_blocks.append(b)

        for ri, (idx, end_idx, kind) in enumerate(note_ranges):
            entries = [] if ri in child_of else self._parse_note_entries(idx, end_idx)
            b = self.blocks[idx]
            self.notes_sections.append({
                "kind": kind,
                "title": b.title,
                "line": b.start,
                "entries": entries,
                "is_parent": ri in child_of,
            })

    def _parse_note_entries(self, idx, end_idx):
        entries = []
        for b in self.blocks[idx + 1:end_idx]:
            if b.kind != "para":
                continue
            first = b.lines[0] if b.lines else ""
            ek = entry_key(first)
            if not ek:
                continue
            system, rng, value = ek
            entries.append({
                "system": system,
                "range": rng,
                "value": value,
                "line": b.start,
                "text": b.text,
            })
        return entries

    # ---- 便捷视图

    def body_paras(self):
        return [b for b in self.body_blocks if b.kind == "para"]

    def body_markers(self):
        """正文（不含标题/注节）里的全部注号出现。"""
        out = []
        for b in self.body_blocks:
            text = b.text
            for system, rng, value, off in find_markers(text):
                line = b.start
                # 计算 offset 所在行（approximate：按 \n 切分）
                consumed = 0
                for k, ln in enumerate(b.lines):
                    if consumed + len(ln) + 1 > off:
                        line = b.start + k
                        break
                    consumed += len(ln) + 1
                out.append({
                    "system": system,
                    "range": rng,
                    "value": value,
                    "line": line,
                    "para": b,
                })
        return out


# ---------------------------------------------------------------- 对照解析


def split_paras_with_lines(pairs):
    """[(行号, 文本)] → [{line, text}]，空行分段。"""
    paras = []
    cur = []
    start = None
    for ln, text in pairs:
        if not text.strip():
            if cur:
                paras.append({"line": start, "text": "\n".join(cur)})
                cur = []
                start = None
        else:
            if not cur:
                start = ln
            cur.append(text)
    if cur:
        paras.append({"line": start, "text": "\n".join(cur)})
    return paras


class ContrastData:
    def __init__(self):
        self.segments = []       # [{id, group, line, src:[{line,text}], tgt:[{line,text}]}]
        self.group_heads = []
        self.orphan_paras = []   # 段外文本
        self.header_text = ""
        self.no_marker_decl = False
        self.total_src_paras = 0
        self.total_tgt_paras = 0


def parse_contrast(doc: Doc) -> ContrastData:
    data = ContrastData()
    lines = doc.lines
    body_start = doc.body_start
    data.header_text = "\n".join(lines[: max(0, body_start - 1)])
    data.no_marker_decl = bool(RE_NO_MARKER_DECL.search(data.header_text))

    cur = None
    mode = None
    group = ""
    last_group_heading = False
    orphan_pairs = []

    for idx in range(body_start - 1, len(lines)):
        raw = lines[idx]
        s = raw.strip()
        ln = idx + 1
        if not s:
            if cur is not None and mode in ("src", "tgt"):
                (cur[mode]).append((ln, ""))
            elif cur is None:
                orphan_pairs.append((ln, ""))
            continue
        m = SEG_BRACKET_RE.match(raw)
        if not m:
            m = SEG_SECTION_RE.match(raw)
        if m:
            kind = "bracket" if m.re is SEG_BRACKET_RE else "section"
            seg_id = m.group(2).strip() if kind == "bracket" else re.sub(r"\s+", "", m.group(2))
            gtitle = (m.group(3) or "").strip()
            cur = {"id": seg_id, "group": group, "line": ln,
                   "title": gtitle, "src": [], "tgt": []}
            data.segments.append(cur)
            last_group_heading = False
            mode = None
            continue
        if RE_HEADING.match(raw):
            # 非段标题 → 组标题；结束当前段
            if cur is not None:
                cur = None
                mode = None
            h = RE_HEADING.match(raw)
            group = h.group(2).strip() if h else group
            data.group_heads.append({"line": ln, "title": group})
            last_group_heading = True
            continue
        if RE_HR.match(raw):
            if cur is not None:
                cur = None
                mode = None
            continue
        mm = re.match(r"^\*\*(原文|译文)\*\*[:：]?[ 　]*(.*)$", s)
        if mm and cur is None and group and last_group_heading:
            # 有的对照用 `## 注（Note）` 这类 H2 直接当段头（没有 [ID] 也没有 §NN），
            # 后面跟 **原文** / **译文**：按隐式段收，否则整块会掉进「段外文本」。
            cur = {"id": group, "group": group, "line": ln,
                   "title": "", "src": [], "tgt": [], "implicit": True}
            data.segments.append(cur)
            last_group_heading = False
        if mm and cur is not None:
            mode = "src" if mm.group(1) == "原文" else "tgt"
            content = mm.group(2)
            if content.strip():
                cur[mode].append((ln, content))
            else:
                cur[mode].append((ln, ""))
            continue
        if cur is not None and mode in ("src", "tgt"):
            cur[mode].append((ln, s))
        else:
            orphan_pairs.append((ln, s))

    for seg in data.segments:
        seg["src_paras"] = split_paras_with_lines(seg["src"])
        seg["tgt_paras"] = split_paras_with_lines(seg["tgt"])
        data.total_src_paras += len(seg["src_paras"])
        data.total_tgt_paras += len(seg["tgt_paras"])
    data.orphan_paras = split_paras_with_lines(orphan_pairs)
    return data


# ---------------------------------------------------------------- 项目上下文


class Project:
    def __init__(self, path: Path, display_base: Path):
        self.path = path
        self.name = path.name
        self.display = display_path(path, display_base)
        self.files = {
            "contrast": [], "translation": [], "publish": [],
            "terms": [], "wholebook": [],
        }
        self._scan()
        self.docs = {}
        self.contrast = {}   # rel_path → ContrastData
        self.issues = []
        self.source_text = ""
        self.source_files = []

    def _scan(self):
        try:
            entries = sorted(self.path.iterdir(), key=lambda p: p.name)
        except OSError as ex:
            raise CliError(f"无法读取项目目录 {self.path}：{ex}")
        for p in entries:
            if not p.is_file() or p.suffix.lower() != ".md":
                continue
            n = p.name
            if PAT_TERMS.match(n):
                self.files["terms"].append(p)
            elif PAT_CONTRAST.match(n):
                self.files["contrast"].append(p)
            elif PAT_TRANSLATION.match(n):
                self.files["translation"].append(p)
                if PAT_PUBLISH.match(n):
                    self.files["publish"].append(p)
            elif PAT_WHOLEBOOK.search(n):
                self.files["wholebook"].append(p)

    def doc(self, path: Path) -> Doc:
        key = str(path)
        if key not in self.docs:
            self.docs[key] = Doc(path, display_path(path, Path.cwd()))
        return self.docs[key]

    def add(self, *args, **kwargs):
        self.issues.append(issue(*args, **kwargs))

    def text_docs(self):
        """注号/结构检查对象：译文_*.md + 全书（全译）.md。"""
        return sorted(self.files["translation"] + self.files["wholebook"],
                      key=lambda p: p.name)


def looks_like_project(d: Path) -> bool:
    try:
        for p in d.iterdir():
            if not p.is_file() or p.suffix.lower() != ".md":
                continue
            n = p.name
            if PAT_CONTRAST.match(n) or PAT_TRANSLATION.match(n) or PAT_TERMS.match(n):
                return True
            if PAT_WHOLEBOOK.search(n):
                return True
    except OSError:
        return False
    return False


def resolve_projects(projects_arg, roots_arg, base: Path):
    projects = []
    skipped = []
    seen = set()

    def add_project(p: Path):
        key = str(p.resolve()) if p.exists() else str(p)
        if key in seen:
            return
        seen.add(key)
        projects.append(Project(p, base))

    for pstr in projects_arg or []:
        p = Path(pstr)
        if not p.is_absolute():
            p = Path.cwd() / p
        if not p.exists():
            raise CliError(f"--project 路径不存在：{pstr}")
        if not p.is_dir():
            raise CliError(f"--project 必须是目录：{pstr}")
        if not looks_like_project(p):
            raise CliError(
                f"--project 目录里没有 对照_/译文_/术语表_/*（全译）.md：{pstr}")
        add_project(p)

    for rstr in roots_arg or []:
        r = Path(rstr)
        if not r.is_absolute():
            r = Path.cwd() / r
        if not r.exists():
            raise CliError(f"--root 路径不存在：{rstr}")
        if not r.is_dir():
            raise CliError(f"--root 必须是目录：{rstr}")
        children = sorted([c for c in r.iterdir() if c.is_dir()],
                          key=lambda c: c.name)
        found = 0
        for c in children:
            if c.name.startswith("_"):
                # `_规范` `_模板` `_TM` `_术语库` 等基础设施目录不是项目
                skipped.append(display_path(c, base))
                continue
            if looks_like_project(c):
                add_project(c)
                found += 1
            else:
                skipped.append(display_path(c, base))
        if found == 0:
            raise CliError(f"--root 下未找到可检项目（对照_/译文_/术语表_）：{rstr}")

    if not projects:
        raise CliError("没有指定任何项目（用 --project 或 --root）")
    return projects, skipped


# ---------------------------------------------------------------- 检查一：对照

RE_DATED = re.compile(r"_(\d{4}-\d{2}-\d{2})$")
RE_VNUM = re.compile(r"_v(\d+)$")


def match_target(contrast: Path, translations):
    """对照_<主题>.md → 优选 译文_<主题>_<最新日期>.md。"""
    subject = contrast.stem[len("对照_"):]
    prefix = "译文_" + subject
    cands = [p for p in translations if p.stem.startswith(prefix)]
    if not cands:
        return None, "找不到以「%s」开头的 译文_ 文件" % prefix
    scored = []
    for p in cands:
        stem = p.stem
        rest = stem[len(prefix):]
        date_m = RE_DATED.search(stem)
        v_m = RE_VNUM.search(stem)
        if stem.endswith("_发表版"):
            score = (0, "")
        elif date_m:
            score = (3, date_m.group(1))
        elif v_m:
            score = (1, v_m.group(1))
        else:
            score = (2, "")
        scored.append((score, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1], ""


def align_and_compare(segments, target_paras, max_window=8):
    """逐段把对照译文块对齐到终稿正文段落。

    返回 {seg_para_index: {target_index, status, ratio}} + 未用到的终稿段落下标列表。
    """
    result = {}
    used = set()
    unmatched_target = []
    p = 0
    n = len(target_paras)
    for si, seg in enumerate(segments):
        for pi, para in enumerate(seg.get("tgt_paras", [])):
            nm = norm_for_compare(para["text"])
            if not nm:
                continue
            found = None
            status = "exact"
            ratio = 1.0
            for q in range(p, min(n, p + max_window)):
                if norm_for_compare(target_paras[q].text) == nm:
                    found, status, ratio = q, "exact", 1.0
                    break
            if found is None:
                nm2 = strip_md(nm)
                for q in range(p, min(n, p + max_window)):
                    if strip_md(norm_for_compare(target_paras[q].text)) == nm2:
                        found, status, ratio = q, "md_only", 1.0
                        break
            if found is None:
                best_q, best_r = None, 0.0
                for q in range(p, min(n, p + max_window)):
                    r = difflib.SequenceMatcher(
                        None, nm, norm_for_compare(target_paras[q].text),
                        autojunk=False).ratio()
                    if r > best_r:
                        best_q, best_r = q, r
                if best_q is not None and best_r >= 0.55:
                    found, status, ratio = best_q, "diff", best_r
            if found is None:
                result[(si, pi)] = {"target_index": None, "status": "missing"}
                continue
            for q in range(p, found):
                if q not in used:
                    unmatched_target.append(q)
            used.add(found)
            result[(si, pi)] = {
                "target_index": found, "status": status, "ratio": ratio,
            }
            p = found + 1
        # 段内译文块为空（原文非空）→ 段外文本可能承载译文
    for q in range(p, n):
        if q not in used:
            unmatched_target.append(q)
    return result, unmatched_target


def diff_pair(a: str, b: str, width: int = 24):
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        left = a[max(0, i1 - width):min(len(a), i2 + width)]
        right = b[max(0, j1 - width):min(len(b), j2 + width)]
        return left, right
    return short(a, 60), short(b, 60)


def check_contrast(proj: Project, active):
    if "contrast" not in active:
        return
    if not proj.files["contrast"]:
        proj.add("contrast", "INFO", proj.display, None, "SKIP_NO_CONTRAST",
                 "本项目无 对照_*.md（对照检查跳过）")
        return
    targets = proj.files["translation"]
    for cpath in proj.files["contrast"]:
        crel = display_path(cpath, Path.cwd())
        try:
            cdoc = proj.doc(cpath)
        except ReadError as ex:
            proj.add("contrast", "WARN", crel, None, "SKIP_FILE",
                     f"读取失败，跳过该文件：{ex}")
            continue
        data = parse_contrast(cdoc)
        proj.contrast[crel] = data
        if not data.segments:
            proj.add("contrast", "WARN", crel, None, "SKIP_PARSE",
                     "解析不出任何 `### [ID]` / `## §NN` 段（跳过该对照文件）")
            continue

        target, why = match_target(cpath, targets)
        if target is None:
            proj.add("contrast", "WARN", crel, None, "PAIR_MISSING",
                     f"找不到配对的终稿（{why}；跳过文本/注号比对）")
            # 无终稿时仍检查段 ID 与段内段落比
            _check_contrast_ids(proj, crel, data)
            _check_contrast_shapes(proj, crel, data)
            continue
        trel = display_path(target, Path.cwd())
        try:
            tdoc = proj.doc(target)
        except ReadError as ex:
            proj.add("contrast", "WARN", crel, None, "SKIP_FILE",
                     f"终稿读取失败（{trel}），跳过比对：{ex}")
            continue
        tparas = tdoc.body_paras()
        if not tparas:
            proj.add("contrast", "WARN", crel, None, "SKIP_PARSE",
                     f"终稿 {trel} 解析不出正文段落（跳过比对）")
            continue

        # 1) 段 ID 连续性
        _check_contrast_ids(proj, crel, data)
        # 2) 段内原文/译文段落数
        _check_contrast_shapes(proj, crel, data)
        # 3) 段外文本
        if data.orphan_paras:
            snippet = short(data.orphan_paras[0]["text"], 36)
            sev = "WARN" if len(data.orphan_paras) >= 2 else "INFO"
            proj.add("contrast", sev, crel, data.orphan_paras[0]["line"],
                     "ORPHAN_TEXT",
                     f"有 {len(data.orphan_paras)} 段文字位于段外（不在任何 "
                     f"`### [ID]` 段内），首段第 {data.orphan_paras[0]['line']} 行"
                     f"「{snippet}」——若是说明性引文可忽略，若是对照译文块漏收"
                     f"则需修体例")
        # 4) 文本逐一比对 + 注号同步
        mapping, unmatched_target = align_and_compare(data.segments, tparas)
        text_err = 0
        for si, seg in enumerate(data.segments):
            for pi, para in enumerate(seg.get("tgt_paras", [])):
                info = mapping.get((si, pi))
                nm = norm_for_compare(para["text"])
                if not nm:
                    continue
                if info is None:
                    continue
                if info["status"] == "missing":
                    proj.add("contrast", "ERROR", crel, para["line"],
                             "CONTRAST_TEXT_MISSING",
                             f"段 [{seg['id']}] 的第 {pi + 1} 段在终稿正文中找不到"
                             f"（首 40 字「{short(para['text'])}」）；对照与终稿已脱钩")
                    text_err += 1
                    continue
                ti = info["target_index"]
                tpara = tparas[ti]
                if info["status"] == "md_only":
                    proj.add("contrast", "WARN", crel, para["line"],
                             "CONTRAST_MARKUP_ONLY",
                             f"段 [{seg['id']}] 与终稿仅 Markdown 标记不同"
                             f"（正文文本一致；终稿第 {tpara.start} 行）")
                elif info["status"] == "diff":
                    a, b = diff_pair(nm, norm_for_compare(tpara.text))
                    proj.add("contrast", "ERROR", crel, para["line"],
                             "CONTRAST_TEXT_DIFF",
                             f"段 [{seg['id']}] 与终稿不一致（首 40 字"
                             f"「{short(para['text'])}」）：对照「…{a}…」"
                             f" vs 终稿第 {tpara.start} 行「…{b}…」")
                    text_err += 1
        # 终稿里没被对照覆盖的段落
        if unmatched_target:
            first = tparas[unmatched_target[0]]
            proj.add("contrast", "WARN", trel, first.start, "TARGET_UNMATCHED",
                     f"终稿有 {len(unmatched_target)} 段未在对照中找到对应"
                     f"（首段第 {first.start} 行「{short(first.text, 30)}」）"
                     f"——对照可能漏收/终稿有新增段")
        # 5) 注号同步
        if data.no_marker_decl:
            proj.add("contrast", "INFO", crel, None, "NOTE_SYNC_DECLARED",
                     "对照头声明译注/角标不在本文件重复，注号同步检查跳过"
                     "（若终稿有角标，请确认对照头这句仍成立）")
        else:
            for si, seg in enumerate(data.segments):
                c_markers = []
                for pi, para in enumerate(seg.get("tgt_paras", [])):
                    c_markers.extend(find_markers(para["text"]))
                t_markers = []
                for pi, para in enumerate(seg.get("tgt_paras", [])):
                    info = mapping.get((si, pi))
                    if info and info.get("target_index") is not None:
                        t_markers.extend(find_markers(
                            tparas[info["target_index"]].text))
                cset = sorted(set((s, r, v) for s, r, v, _ in c_markers),
                              key=lambda x: (x[0], x[1], x[2]))
                tset = sorted(set((s, r, v) for s, r, v, _ in t_markers),
                              key=lambda x: (x[0], x[1], x[2]))
                if cset != tset:
                    def fmt(ms):
                        return "".join(marker_label(*m) for m in ms) or "（无）"
                    proj.add("contrast", "ERROR", crel, seg["line"],
                             "CONTRAST_NOTE_MISMATCH",
                             f"段 [{seg['id']}] 注号与终稿不一致：对照 {fmt(cset)}"
                             f" vs 终稿 {fmt(tset)}")


def _check_contrast_ids(proj: Project, crel: str, data: ContrastData):
    """段 ID：同前缀内编号必须连续、唯一。"""
    groups = {}
    for seg in data.segments:
        sid = seg["id"]
        m = re.match(r"^(.*?)[-_－]?(\d+)$", sid)
        if not m:
            continue
        prefix, num = m.group(1), int(m.group(2))
        groups.setdefault(prefix, []).append((num, seg))
    for prefix, items in groups.items():
        nums = [n for n, _ in items]
        seen = set()
        for n, seg in items:
            if n in seen:
                proj.add("contrast", "ERROR", crel, seg["line"],
                         "CONTRAST_ID_DUP",
                         f"段 ID 重复：{seg['id']}（编号 {n} 在本组出现两次）")
            seen.add(n)
        if nums:
            full = set(range(min(nums), max(nums) + 1))
            missing = sorted(full - set(nums))
            if missing:
                proj.add("contrast", "ERROR", crel, items[0][1]["line"],
                         "CONTRAST_ID_GAP",
                         f"段 ID 跳号（组「{prefix or '空'}」）：缺 "
                         + "、".join(str(x) for x in missing))


def _check_contrast_shapes(proj: Project, crel: str, data: ContrastData):
    for seg in data.segments:
        sp = seg.get("src_paras", [])
        tp = seg.get("tgt_paras", [])
        if sp and not tp:
            proj.add("contrast", "WARN", crel, seg["line"], "CONTRAST_EMPTY_TGT",
                     f"段 [{seg['id']}] 的译文块为空（原文 {len(sp)} 段）"
                     f"——对照漏收或标记缺失")
            continue
        if tp and not sp:
            proj.add("contrast", "WARN", crel, seg["line"], "CONTRAST_EMPTY_SRC",
                     f"段 [{seg['id']}] 的原文块为空（译文 {len(tp)} 段）")
            continue
        if len(sp) != len(tp):
            proj.add("contrast", "WARN", crel, seg["line"], "CONTRAST_PARA_COUNT",
                     f"段 [{seg['id']}] 原文 {len(sp)} 段 ≠ 译文 {len(tp)} 段"
                     f"（可能合并/拆分，对照要求一段一对）")


# ---------------------------------------------------------------- 检查二：注号


def _note_group_key(system: str, rng: str):
    return f"{system}\u0000{rng}"


def check_notes(proj: Project, active):
    if "notes" not in active:
        return
    files = proj.text_docs()
    if not files:
        proj.add("notes", "INFO", proj.display, None, "SKIP_NO_TEXT",
                 "本项目无 译文_*.md / *（全译）.md（注号检查跳过）")
        return
    for path in files:
        rel = display_path(path, Path.cwd())
        try:
            doc = proj.doc(path)
        except ReadError as ex:
            proj.add("notes", "WARN", rel, None, "SKIP_FILE",
                     f"读取失败，跳过该文件：{ex}")
            continue
        _check_notes_doc(proj, rel, doc)


def _check_notes_doc(proj: Project, rel: str, doc: Doc):
    body_marks = doc.body_markers()
    sections = [s for s in doc.notes_sections if s["entries"]]
    has_note_head = bool(doc.notes_sections)

    if not body_marks and not sections:
        if has_note_head:
            proj.add("notes", "INFO", rel, doc.notes_sections[0]["line"],
                     "NOTE_NO_NUMBERED",
                     "有文末注节但正文无角标、注节无编号条目（原注照译体例，跳过）")
        return
    if body_marks and not sections:
        proj.add("notes", "ERROR", rel, body_marks[0]["line"], "NOTE_NO_SECTION",
                 f"正文有 {len(body_marks)} 处角标，但找不到编号的文末注节"
                 f"（首处第 {body_marks[0]['line']} 行）")
        return
    if sections and not body_marks:
        sec = sections[0]
        proj.add("notes", "ERROR", rel, sec["line"], "NOTE_NO_BODY_MARK",
                 f"文末注节「{sec['title']}」有 {len(sec['entries'])} 条编号注，"
                 f"但正文没有任何角标")
        return

    # 体系唯一
    body_systems = sorted(set(m["system"] for m in body_marks))
    entry_systems = sorted(set(e["system"] for s in sections for e in s["entries"]))
    systems = sorted(set(body_systems) | set(entry_systems))
    if len(systems) > 1:
        proj.add("notes", "ERROR", rel, doc.notes_sections[0]["line"],
                 "NOTE_MIXED_SYSTEM",
                 "同一文件混用多种注号体系：正文 "
                 + "、".join(body_systems) + "；文末注 "
                 + "、".join(entry_systems)
                 + "（要求单文件只用一种：①②③ / 【n】 / [^n]）")
        return
    if body_systems and entry_systems and body_systems != entry_systems:
        proj.add("notes", "ERROR", rel, doc.notes_sections[0]["line"],
                 "NOTE_SYSTEM_MISMATCH",
                 f"正文角标体系（{'、'.join(body_systems)}）与文末注体系"
                 f"（{'、'.join(entry_systems)}）不一致")

    # 按 (system, range) 分组比对
    body_groups = {}
    for m in body_marks:
        body_groups.setdefault(_note_group_key(m["system"], m["range"]), []).append(m)
    entry_groups = {}
    for s in sections:
        for e in s["entries"]:
            entry_groups.setdefault(_note_group_key(e["system"], e["range"]), []).append(e)

    all_keys = sorted(set(body_groups) | set(entry_groups))
    for key in all_keys:
        marks = body_groups.get(key, [])
        entries = entry_groups.get(key, [])
        system, rng = key.split("\u0000")
        rng_label = "译注号段（t 前缀）" if rng == "t" else "注号"
        # 重复
        seen = {}
        for m in marks:
            seen.setdefault(m["value"], []).append(m)
        for value, occ in sorted(seen.items()):
            if len(occ) > 1:
                lines = "、".join(str(o["line"]) for o in occ)
                proj.add("notes", "ERROR", rel, occ[1]["line"], "NOTE_DUP",
                         f"正文注号 {marker_label(system, rng, value)} 重复"
                         f"出现 {len(occ)} 次（行 {lines}）")
        # 正文有、注节无
        entry_vals = set(e["value"] for e in entries)
        body_vals = set(m["value"] for m in marks)
        for m in marks:
            if m["value"] not in entry_vals:
                proj.add("notes", "ERROR", rel, m["line"], "NOTE_ORPHAN_MARK",
                         f"正文角标 {marker_label(system, rng, m['value'])} "
                         f"没有对应的文末注条目")
        # 注节有、正文无
        for e in entries:
            if e["value"] not in body_vals:
                proj.add("notes", "ERROR", rel, e["line"], "NOTE_MISSING_MARK",
                         f"文末注 {marker_label(system, rng, e['value'])} "
                         f"在正文中没有角标（只有附注无正文注号）")
        # 跳号（两边都缺）
        vals = body_vals | entry_vals
        if vals:
            full = set(range(1, max(vals) + 1))
            missing = sorted(full - vals)
            if missing:
                proj.add("notes", "ERROR", rel, (entries or marks)[0]["line"],
                         "NOTE_GAP",
                         f"{rng_label}跳号：缺 "
                         + "、".join(marker_label(system, rng, v) for v in missing))
        # 顺序（同体系多段时）
        vals_in_order = [m["value"] for m in marks]
        if vals_in_order != sorted(vals_in_order):
            bad = []
            for i in range(1, len(vals_in_order)):
                if vals_in_order[i] < vals_in_order[i - 1]:
                    bad.append(f"{marker_label(system, rng, vals_in_order[i - 1])}"
                               f"→{marker_label(system, rng, vals_in_order[i])}")
            if bad:
                proj.add("notes", "WARN", rel, None, "NOTE_ORDER",
                         "注号未按正文出现顺序递增（只提示：若注号按写作顺序"
                         "追加而非按正文顺序，可忽略）：" + "、".join(bad[:6]))

        # 锚点启发式：注文标题以引号英文词为主时，检查所注段落是否含该词
        _check_note_anchor(proj, rel, marks, entries, rng)

    # 原注/译注分家
    origin = [s for s in sections if s["kind"] == "origin"]
    trans = [s for s in sections if s["kind"] == "trans"]
    if origin and trans:
        o_sys = {(e["system"], e["range"]) for s in origin for e in s["entries"]}
        t_sys = {(e["system"], e["range"]) for s in trans for e in s["entries"]}
        overlap = o_sys & t_sys
        if overlap:
            sys_name = "、".join(sorted({s for s, _ in overlap}))
            proj.add("notes", "WARN", rel, trans[0]["line"], "NOTE_SEG_RANGE",
                     f"原注节与译注节都用 {sys_name} 号段（原注 "
                     f"{sum(len(s['entries']) for s in origin)} 条 / 译注 "
                     f"{sum(len(s['entries']) for s in trans)} 条）——须确认号段"
                     f"不混；若原注本无编号可忽略")


RE_QUOTED = re.compile(r'"([^"\n]{2,40})"|“([^”\n]{2,40})”|「([^」\n]{2,40})」'
                       r"|『([^』\n]{2,40})』|`([^`\n]{2,40})`")


def _check_note_anchor(proj, rel, marks, entries, rng):
    entry_by_val = {}
    for e in entries:
        entry_by_val.setdefault(e["value"], e)
    # 正文所有段落文本（用于判断关键词是否在别处）
    para_texts = {}
    for m in marks:
        if "para" in m:
            para_texts[id(m["para"])] = strip_note_markers(m["para"].text)
    all_body = "\n".join(strip_note_markers(m["para"].text)
                         for m in marks if "para" in m)
    for value, e in entry_by_val.items():
        first_line = e["text"].strip().split("\n")[0]
        title = first_line
        # 去注号前缀
        title = re.sub(r"^\*\*?", "", title)
        title = re.sub(r"^([" + re.escape(CIRCLED_CHARS) + r"]|【\d+】|\[\^[A-Za-z]?\d+\])",
                       "", title)
        # 取标题短句（到 ：/：/）），最长 40
        title = re.split(r"[：:）)]", title, maxsplit=1)[0]
        quoted = [x for grp in RE_QUOTED.findall(title) for x in grp if x]
        if not quoted:
            continue
        term = quoted[0].strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9 ,'.\-]{1,24}", term):
            continue
        # 只对「标题几乎就是这个英文词」的注做判断，压低误报
        residual = re.sub(r"[\s\"'“”「」『』`*]", "", title)
        residual = residual.replace(term.replace(" ", ""), "")
        if len(residual) > 6:
            continue
        occ = [m for m in marks if m["value"] == value]
        for m in occ:
            text = strip_note_markers(m["para"].text)
            if term.lower() in text.lower():
                continue
            if term.lower() not in all_body.lower():
                continue
            para = m["para"]
            proj.add("notes", "WARN", rel, m["line"], "NOTE_ANCHOR",
                     f"注 {marker_label(m['system'], rng, value)} 的注文关键词"
                     f"「{term}」不在其所注段落里（该段落第 {para.start} 行），"
                     f"但正文别处出现——疑似标错段；请人工核对（启发式，可能误报）")


# ---------------------------------------------------------------- 检查三：术语

RE_TABLE_LINE = re.compile(r"^\s*\|")


def parse_term_tables(doc: Doc):
    """解析 Markdown 表格 → 术语行。返回 (tables, skipped_headers)。"""
    tables = []
    skipped = []
    blocks = doc.blocks
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.kind != "para":
            i += 1
            continue
        lines = [ln.strip() for ln in b.lines if ln.strip()]
        if len(lines) < 2 or not all(RE_TABLE_LINE.match(ln) for ln in lines):
            i += 1
            continue
        # 一组连续的表格块（中间没有空行）合起来
        rows = []
        start_line = b.start
        j = i
        while j < len(blocks):
            bb = blocks[j]
            if bb.kind != "para":
                break
            blines = [ln.strip() for ln in bb.lines if ln.strip()]
            if not blines or not all(RE_TABLE_LINE.match(ln) for ln in blines):
                break
            for k, ln in enumerate(bb.lines):
                if not ln.strip():
                    continue
                cells = split_table_row(ln)
                rows.append({"cells": cells, "line": bb.start + k})
            j += 1
        i = j
        if len(rows) < 2:
            continue
        header = rows[0]["cells"]
        body_rows = rows[1:]
        # 跳过分隔行
        body_rows = [r for r in body_rows
                     if not all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in r["cells"] if c.strip())]
        col_src = col_dst = col_status = None
        lang_cols = []
        for ci, cell in enumerate(header):
            c = cell.strip().lower()
            if col_src is None and (c in ("源", "原文", "原词", "term", "terms", "source")
                                    or "原文" in c or "term" in c):
                col_src = ci
            if col_dst is None and ("译" in cell and "依据" not in cell
                                    and "备注" not in cell):
                col_dst = ci
            if col_status is None and "状态" in cell:
                col_status = ci
            if re.fullmatch(r"(?:英文|英语|日文|日语|中文|汉语|德文|德语|法文|法语|外文|拉丁文)", cell.strip()):
                lang_cols.append(ci)
        if (col_src is None or col_dst is None) and len(lang_cols) >= 2:
            if col_src is None:
                col_src = lang_cols[0]
            if col_dst is None:
                col_dst = lang_cols[1] if lang_cols[1] != col_src else lang_cols[0]
        # 表头第二列常叫「译文」「本稿译名」「拟译」——都含「译」
        if col_src is None or col_dst is None:
            head_txt = " ".join(header)
            is_syntax_table = ("现象" in head_txt and "处理" in head_txt)
            termish = (not is_syntax_table) and any(k in head_txt for k in ("源", "原文", "term", "译"))
            skipped.append({"line": start_line, "header": header,
                            "termish": termish})
            continue
        section = b.section
        # 「预留节」看最近的标题（父级文档标题里出现「预留」二字不算）
        nearest = section[-1] if section else ""
        reserved = bool(re.search(r"预留|尚未开译|未开译|未译|后续书目", nearest))
        for r in body_rows:
            cells = r["cells"]
            if len(cells) <= max(col_src, col_dst):
                continue
            src_raw = cells[col_src].strip()
            dst_raw = cells[col_dst].strip()
            if not src_raw or not dst_raw:
                continue
            if src_raw in ("—", "-", "——") or dst_raw in ("—", "-"):
                continue
            status_raw = ""
            if col_status is not None and len(cells) > col_status:
                status_raw = cells[col_status].strip()
            tables.append({
                "section": " / ".join(section),
                "reserved": reserved,
                "src_raw": src_raw,
                "dst_raw": dst_raw,
                "status_raw": status_raw,
                "line": r["line"],
            })
    return tables, skipped


def split_table_row(line: str):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    # 不处理 \| 转义（现有项目没有）
    return [c.strip() for c in s.split("|")]


def term_key(text: str) -> str:
    t = text.lower()
    t = t.replace("／", "/").replace("，", ",").replace("、", ",")
    t = re.sub(r"\s+", " ", t).strip()
    t = t.replace("/", " / ")
    t = re.sub(r"\s+", " ", t).strip()
    # 英式/美式 ae↔e 归一（aesthetic ↔ esthetic）
    t = t.replace("ae", "e")
    return t


def split_alts(text: str):
    """源/译列里的多写法：／、/ 分割。"""
    parts = re.split(r"\s*[/／]\s*", text)
    return [p.strip() for p in parts if p.strip()]


def term_status_map(raw: str) -> str:
    r = raw.strip()
    if not r:
        return "未标"
    if r.startswith("不译") or r.startswith("保留"):
        return "不译"
    if r.startswith("占位"):
        return "占位"
    if r.startswith("待核") or r.startswith("待确认") or r.startswith("暂"):
        return "待核"
    if r.startswith("定"):
        return "定"
    return r[:6] or "未标"


def find_term(text: str, term: str):
    """在文本里找术语（ASCII 词加词边界，中文直接子串）。返回出现次数。"""
    if not term:
        return 0
    if re.search(r"[A-Za-z]", term):
        pat = re.escape(term)
        left = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", term) else ""
        right = r"(?![A-Za-z0-9])" if re.search(r"[A-Za-z0-9]$", term) else ""
        regex = re.compile(left + pat + right, re.I)
        return len(regex.findall(text))
    return text.count(term)


def alt_variants(alt: str):
    """译名的可能写法变体：去括注、去外层引号/书名号、人名只留姓、去掉「的」。

    「无生命（状态）」→ 也认「无生命」；「扬弃（升华）」→ 也认「扬弃」；
    「本·伍达德」→ 也认「伍达德」；「枷刑示众式的羞辱」→ 也认「枷刑示众式羞辱」。
    只用于「译名是否出现过」这类宽松判断，降低误报（宁可漏判不可乱报）。
    """
    out = [alt]

    def add(v):
        v = (v or "").strip()
        if v and v not in out:
            out.append(v)

    for base in list(out):
        add(re.sub(r"[（(][^（()）]{1,24}[)）]", "", base))
    for base in list(out):
        add(base.strip("「」『』“”\"'《》"))
    for base in list(out):
        if "·" in base:
            for part in base.split("·"):
                if len(part) >= 2:
                    add(part)
    for base in list(out):
        if len(base) >= 3 and base.endswith("的"):
            add(base[:-1])
        if len(base) >= 4 and "的" in base:
            add(base.replace("的", ""))
    return [x for x in out if x]


def iter_term(text: str, term: str):
    """按 find_term 的边界口径逐个 match 地迭代术语出现（用于取上下文窗口）。"""
    if not term:
        return iter(())
    left = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", term) else ""
    right = r"(?![A-Za-z0-9])" if re.search(r"[A-Za-z0-9]$", term) else ""
    if re.search(r"[A-Za-z]", term):
        return re.finditer(left + re.escape(term) + right, text, re.I)
    return re.finditer(re.escape(term), text)


def same_form(a: str, b: str) -> bool:
    """译名与原词是否同一写法（保留原形，如 incel→Incel、WASP→WASP）。"""
    ka, kb = term_key(a), term_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    return (len(ka) >= 3 and ka in kb) or (len(kb) >= 3 and kb in ka)


def check_terms(proj: Project, active):
    if "terms" not in active:
        return
    if not proj.files["terms"]:
        proj.add("terms", "INFO", proj.display, None, "SKIP_NO_TERMS",
                 "本项目无 术语表_*.md（术语检查跳过；全书型项目可能不建）")
        return
    targets = proj.text_docs()
    if not targets:
        proj.add("terms", "INFO", proj.display, None, "SKIP_NO_TEXT",
                 "本项目无译文文件（术语检查跳过）")
        return
    all_text = []
    for p in targets:
        try:
            d = proj.doc(p)
        except ReadError:
            continue
        all_text.append("\n".join(d.lines))
    corpus = "\n".join(all_text)

    tables = []
    for tp in proj.files["terms"]:
        rel = display_path(tp, Path.cwd())
        try:
            doc = proj.doc(tp)
        except ReadError as ex:
            proj.add("terms", "WARN", rel, None, "SKIP_FILE",
                     f"读取失败，跳过该文件：{ex}")
            continue
        rows, skipped = parse_term_tables(doc)
        if not rows:
            proj.add("terms", "WARN", rel, None, "SKIP_PARSE",
                     "解析不出术语表格（表头需含「源/原文/term」与「译/译文」列）")
        for sk in skipped:
            sev = "WARN" if sk.get("termish") else "INFO"
            proj.add("terms", sev, rel, sk["line"], "TABLE_HEADER",
                     f"表格表头没有「源/原文/term」与「译/译文」两列，已跳过该表"
                     f"（表头：{' ｜ '.join(sk['header'])}）"
                     + ("" if sk.get("termish") else "——看起来不是术语表，属正常"))
        # 状态值异常：同一文件统一统计一次
        unknown = {}
        for r in rows:
            st = term_status_map(r["status_raw"])
            if st not in ("定", "待核", "占位", "不译", "未标"):
                unknown[st] = unknown.get(st, 0) + 1
        if unknown:
            detail = "、".join(f"「{k}」{v} 行" for k, v in sorted(unknown.items()))
            proj.add("terms", "INFO", rel, None, "STATUS_VALUES",
                     f"状态列出现五值表之外的值：{detail}（体例五值为 定/暂/待核/"
                     f"占位/不译；旧项目常见「待确认」，全文一致即可接受）")
        for r in rows:
            r["file"] = rel
            r["status"] = term_status_map(r["status_raw"])
            r["src_alts"] = split_alts(r["src_raw"])
            r["dst_alts"] = split_alts(r["dst_raw"])
        tables.extend(rows)

    # 1) 重复行 / 预留节重叠
    by_key = {}
    for r in tables:
        keys = set(term_key(a) for a in r["src_alts"] if a)
        if not keys:
            continue
        for k in keys:
            by_key.setdefault(k, []).append(r)
    reported = set()
    for key, rows in sorted(by_key.items()):
        if len(rows) < 2:
            continue
        if key in reported:
            continue
        reported.add(key)
        # 配成对报告，避免 N 行重复刷屏
        first = rows[0]
        for other in rows[1:]:
            kind = None
            if first["reserved"] != other["reserved"]:
                res, done = ((first, other) if first["reserved"]
                             else (other, first))
                kind = ("ERROR", "TERMS_RESERVED_OVERLAP",
                        f"预留节条目与已译节条目重叠：「{res['src_raw']}」"
                        f"（{res['file']}:{res['line']}，预留节）与"
                        f"「{done['src_raw']}」（{done['file']}:{done['line']}，"
                        f"已译节）——按 project-layout §2.3 应并入正式节去重")
            else:
                same = set(term_key(x) for x in first["dst_alts"]) == \
                    set(term_key(x) for x in other["dst_alts"])
                kind = ("ERROR", "TERMS_DUP",
                        f"术语表重复行：「{first['src_raw']}」出现 {len(rows)} 次"
                        f"（{first['file']}:{first['line']}、"
                        f"{other['file']}:{other['line']}），"
                        + ("译名相同" if same else
                           f"译名不同（「{first['dst_raw']}」vs「{other['dst_raw']}」）")
                        + "——同一原文词只应留一行")
            sev, code, msg = kind
            proj.add("terms", sev, other["file"], other["line"], code, msg)

    # 2) 源词出现但译名未出现 / 漂移
    body_by_file = {}
    for p in targets:
        try:
            d = proj.doc(p)
        except ReadError:
            continue
        body_by_file[display_path(p, Path.cwd())] = d

    def contains_any(text, alts):
        return any(find_term(text, a) for a in alts if a)

    drift_total = 0
    for r in tables:
        if r["status"] in ("占位", "不译"):
            continue
        if r["reserved"]:
            continue
        dst_alts = []
        for a in r["dst_alts"]:
            dst_alts.extend(alt_variants(a))
        dst_alts = list(dict.fromkeys(dst_alts))
        if not dst_alts:
            continue
        # 译名就是原词（保留原形，如 incel→Incel、WASP→WASP）：不做缺译/漂移判断
        retained = any(same_form(s, d)
                       for s in r["src_alts"] for d in dst_alts)
        if retained:
            continue
        src_hits = 0
        src_alt_hit = None
        for alt in r["src_alts"]:
            if len(alt) < 2 or not re.search(r"[A-Za-z\u4e00-\u9fff]", alt):
                continue
            c = find_term(corpus, alt)
            if c:
                src_hits += c
                if src_alt_hit is None:
                    src_alt_hit = alt
        if not src_hits:
            continue
        # 源词是否出现在正文（而不是只出现在注/元信息里）——只在注里出现不判缺译
        body_hits = 0
        for rel, d in body_by_file.items():
            for b in d.body_blocks:
                if b.kind != "para":
                    continue
                t = strip_note_markers(b.text)
                for alt in r["src_alts"]:
                    if len(alt) >= 2:
                        body_hits += find_term(t, alt)
        if contains_any(corpus, dst_alts):
            # 译名在项目里存在 → 查具体出现处是否在术语附近
            # 先剥除 Markdown 链接 URL 与括注拉丁外文题名，避免把 URL slug 或正常括注的原书/论文题名误报为术语漂移
            for rel, d in body_by_file.items():
                if drift_total >= 25:
                    break
                for b in d.body_blocks:
                    if b.kind != "para":
                        continue
                    text = strip_note_markers(b.text)
                    clean_text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
                    clean_text = re.sub(r"https?://\S+", " ", clean_text)
                    clean_text = re.sub(r"[（(]\s*\*?[A-Za-z][^（）()]{2,120}\*?\s*[）)]", " ", clean_text)
                    for alt in r["src_alts"]:
                        if len(alt) < 3 or not re.search(r"[A-Za-z]", alt):
                            continue
                        for m in iter_term(clean_text, alt):
                            window = clean_text[max(0, m.start() - 30):
                                                min(len(clean_text), m.end() + 30)]
                            if contains_any(window, dst_alts):
                                continue
                            snippet = short(clean_text[max(0, m.start() - 18):
                                                       m.end() + 18], 50)
                            proj.add("terms", "WARN", rel, b.start,
                                     "TERMS_DRIFT",
                                     f"术语「{r['src_raw']}」（译名"
                                     f"「{r['dst_raw']}」）在正文出现处附近 30 字内"
                                     f"未见译名：「{snippet}」——疑似第二种译法，"
                                     f"或译名在别处（WARN 级启发式，需人工核）")
                            drift_total += 1
                            break
                        if drift_total >= 25:
                            break
        elif body_hits == 0:
            proj.add("terms", "INFO", r["file"], r["line"], "TERMS_NOTE_ONLY",
                     f"源词「{src_alt_hit}」只在注/元信息里出现（正文 {body_hits} 次），"
                     f"译名「{r['dst_raw']}」未出现——该词尚未在正文落地，先不判缺译")
        else:
            proj.add("terms", "WARN", r["file"], r["line"], "TERMS_NOT_TRANSLATED",
                     f"源词「{src_alt_hit}」在正文出现 {body_hits} 次（全文 {src_hits} 次），"
                     f"但术语表译名「{r['dst_raw']}」在全部译文里一次也没出现——"
                     f"可能未按表译，或译名已改而未回改术语表")
    if drift_total >= 25:
        proj.add("terms", "INFO", proj.display, None, "TERMS_DRIFT_CAP",
                 "术语漂移 WARN 已达 25 条上限，其余未列出（先处理已列条目）")

    # 3) 若提供 --source 原文：反查「原文出现过该源词，但全部译文一次也没出现其规范译名」
    if proj.source_text:
        unmatched = 0
        for r in tables:
            if r["status"] in ("占位", "不译") or r["reserved"]:
                continue
            dst_alts = []
            for a in r["dst_alts"]:
                dst_alts.extend(alt_variants(a))
            dst_alts = list(dict.fromkeys(dst_alts))
            if not dst_alts:
                continue
            if any(same_form(s, d) for s in r["src_alts"] for d in dst_alts):
                continue
            if contains_any(corpus, dst_alts):
                continue
            orig_hits = 0
            hit_alt = None
            for alt in r["src_alts"]:
                if len(alt) < 3 or not re.search(r"[A-Za-z]", alt):
                    continue
                c = find_term(proj.source_text, alt)
                if c:
                    orig_hits += c
                    if hit_alt is None:
                        hit_alt = alt
            if orig_hits > 0:
                unmatched += 1
                if unmatched <= 25:
                    proj.add("terms", "WARN", r["file"], r["line"],
                             "SRC_TERM_UNMATCHED",
                             f"原文中「{hit_alt}」出现 {orig_hits} 次，但译文全程未见"
                             f"术语表译名「{r['dst_raw']}」——可能漂移为他译，或术语表"
                             f"尚未同步")
        if unmatched > 25:
            proj.add("terms", "INFO", proj.display, None, "SRC_TERM_UNMATCHED_CAP",
                     f"另有 {unmatched - 25} 条源文术语未命中未逐条列出")


# ---------------------------------------------------------------- 检查四：数字

RE_NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w])")
RE_DECADE = re.compile(r"(?<![0-9])(\d{4})s(?!\w)")
CN_DIGITS = "零一二三四五六七八九"


def int_to_cn(n: int) -> str:
    """0–9999 的阿拉伯数字 → 中文读法（用于「2 杯 ↔ 两杯」「1990 ↔ 九十年代」）。"""
    if n < 0 or n > 9999:
        return ""
    if n == 0:
        return "零"
    units = ["", "十", "百", "千"]
    digits = [int(d) for d in str(n)]
    out = ""
    zero_pending = False
    for idx, d in enumerate(digits):
        pos = len(digits) - 1 - idx
        if d == 0:
            zero_pending = True
            continue
        if zero_pending and out:
            out += "零"
        zero_pending = False
        if d == 1 and pos == 1 and not out:
            out += "十"
        else:
            out += CN_DIGITS[d] + units[pos]
    return out


def year_cn_digits(n: int) -> str:
    return "".join(CN_DIGITS[int(d)] for d in str(n))


def has_number(text: str, token: str) -> bool:
    clean = token.replace(",", "")
    # 1) 直接包含（带数字边界）
    pat = re.compile(r"(?<![\d.])" + re.escape(clean) + r"(?![\d])")
    if pat.search(text):
        return True
    if token != clean and token in text:
        return True
    # 2) 中文数字（2 另认「两」）
    if re.fullmatch(r"\d+", clean):
        n = int(clean)
        variants = {int_to_cn(n)}
        if len(clean) == 4:
            variants.add(year_cn_digits(n))
        if n == 2:
            variants |= {"两", "俩"}
        if n == 1:
            variants.add("一")
        for v in variants:
            if v and v in text:
                return True
    # 3) 小数/整除变体：数字串相同（换算）
    digits = "".join(ch for ch in clean if ch.isdigit())
    if len(digits) >= 4:
        for run in re.findall(r"\d{4,}", text.replace(",", "").replace(".", "")):
            if run == digits:
                return True
    return False


def is_convert_suspect(text: str, token: str) -> bool:
    """疑似换算：译文里有 万/亿/billion 之类缩放词，或 世纪/年代 改写，或数字串相同。"""
    if re.search(r"(万|亿|百万|千万|万亿|billion|million|thousand|percent|"
                 r"百分之|世纪|年代|century|decade)", text, re.I):
        return True
    digits = "".join(ch for ch in token.replace(",", "") if ch.isdigit())
    if len(digits) >= 4:
        flat = text.replace(",", "").replace(".", "").replace(" ", "")
        if digits in flat:
            return True
    return False


def _check_numbers_from_source(proj: Project):
    """无对照项目提供 --source 时，做源文↔译文四位年份、年代、百分比与大数核对。"""
    targets = proj.text_docs()
    if not targets:
        return
    chunks = []
    for p in targets:
        try:
            d = proj.doc(p)
        except ReadError:
            continue
        chunks.append("\n".join(d.lines))
    tgt_text = "\n".join(chunks)
    src_text = proj.source_text

    # 1) 四位年份（1500–2099）与年代（1980s）
    years = sorted(set(re.findall(r"(?<![\d.])(1[5-9]\d{2}|20\d{2})(?!\d)", src_text)))
    decades = sorted(set(re.findall(r"(?<![0-9])(1[5-9]\d0|20\d0)s(?!\w)", src_text)))
    decade_set = set(decades)
    miss_years = []
    for y in years:
        if has_number(tgt_text, y):
            continue
        # 若该年只以年代形态（如 1980s → 八十年代 / 80 年代）出现，放行年代变体
        if y in decade_set:
            short_y = y[-2:]
            cn_short = int_to_cn(int(short_y))
            if any(f and f in tgt_text for f in (
                short_y + "年代", short_y + " 年代",
                cn_short + "年代" if cn_short else "",
            )):
                continue
        miss_years.append(y)
    for y in miss_years[:15]:
        proj.add("numbers", "WARN", proj.display, None, "SRC_YEAR_MISSING",
                 f"原文年份「{y}」未在译文中出现（请核查是否漏译或改写为年代）")
    if len(miss_years) > 15:
        proj.add("numbers", "INFO", proj.display, None, "SRC_YEAR_MISSING_CAP",
                 f"另有 {len(miss_years) - 15} 个原文年份未逐条列出")

    # 2) 独立百分比（95% / 95 per cent）与千分位大数（10,000），避开 PDF 脚注上标噪音
    pct_nums = sorted(set(re.findall(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:%|per\s+cent\b)", src_text, re.I
    )))
    big_nums = sorted(set(re.findall(r"(?<![\d.])(\d{1,3}(?:,\d{3})+)(?!\d)", src_text)))
    miss_big = []
    conv_big = []
    for tok in pct_nums + big_nums:
        if has_number(tgt_text, tok):
            continue
        if is_convert_suspect(tgt_text, tok):
            conv_big.append(tok)
        else:
            miss_big.append(tok)
    for tok in miss_big[:15]:
        proj.add("numbers", "WARN", proj.display, None, "SRC_NUM_MISSING",
                 f"原文数字「{tok}」未在译文中出现（未见明显换算线索，请核查）")
    if conv_big:
        sample = "、".join(conv_big[:8]) + (f" 等 {len(conv_big)} 个" if len(conv_big) > 8 else "")
        proj.add("numbers", "INFO", proj.display, None, "SRC_NUM_CONVERT",
                 f"原文百分比/大数「{sample}」未直接原样出现（译文含中文数字或万/亿换算，供抽核）")

    proj.add("numbers", "INFO", proj.display, None, "SRC_NUM_SUMMARY",
             f"源文数字核对（{len(proj.source_files)} 个源文件）：核对四位年份 {len(years)} 个、"
             f"百分比 {len(pct_nums)} 个、千分位大数 {len(big_nums)} 个")


def check_numbers(proj: Project, active):
    if "numbers" not in active:
        return
    if not proj.files["contrast"]:
        if proj.source_text:
            _check_numbers_from_source(proj)
            return
        proj.add("numbers", "INFO", proj.display, None, "SKIP_NO_CONTRAST",
                 "本项目无 对照_*.md（数字检查只在有对照处做，可加 --source 启用源文数字核对）")
        return
    total = 0
    warns = 0
    for crel, data in proj.contrast.items():
        for seg in data.segments:
            src_paras = seg.get("src_paras", [])
            tgt_paras = seg.get("tgt_paras", [])
            if not src_paras or not tgt_paras:
                continue
            src_text = "\n".join(p["text"] for p in src_paras)
            tgt_text = "\n".join(p["text"] for p in tgt_paras)
            # 去掉 § 编号、[注n]、[^n] 之类，避免把体例数字当正文数字
            src_clean = re.sub(r"§\s*\d+", " ", src_text)
            src_clean = RE_BRACKET_NOTE.sub(" ", src_clean)
            src_clean = RE_FOOTNOTE.sub(" ", src_clean)
            src_clean = re.sub(r"\[注\s*\d+\]", " ", src_clean)
            tokens = []
            for m in RE_NUM.finditer(src_clean):
                tok = m.group(1)
                if len(tok.replace(",", "")) <= 2 and tok.isdigit():
                    # 1–2 位小数字仍检查（2 glasses ↔ 两杯），但不作为主要噪音来源
                    pass
                if tok not in tokens:
                    tokens.append(tok)
            for dec in RE_DECADE.finditer(src_clean):
                y = dec.group(1)
                if y not in tokens:
                    tokens.append(y + "s")
            for tok in tokens:
                total += 1
                is_decade = tok.endswith("s") and len(tok) == 5
                base = tok[:-1] if is_decade else tok
                ok = False
                if is_decade:
                    y = int(base)
                    short_y = str(y)[-2:]
                    forms = {base, short_y,
                             int_to_cn(y)[-3:] if y % 100 == 0 else "",
                             int_to_cn(int(short_y))}
                    forms |= {f + "年代" for f in forms if f}
                    forms |= {f + " 年代" for f in forms if f}
                    for f in forms:
                        if f and f in tgt_text:
                            ok = True
                            break
                    if not ok:
                        # 1990s → 九十年代
                        cn = int_to_cn(int(short_y))
                        if cn and (cn in tgt_text):
                            ok = True
                if not ok:
                    ok = has_number(tgt_text, base)
                if ok:
                    continue
                if is_convert_suspect(tgt_text, base):
                    proj.add("numbers", "INFO", crel, seg["line"], "NUM_CONVERT",
                             f"段 [{seg['id']}] 原文数字「{tok}」未直接出现在译文里，"
                             f"但译文含换算/缩放线索，需人工核对（可能是 万/亿/"
                             f"billion 换算）")
                else:
                    warns += 1
                    proj.add("numbers", "WARN", crel, seg["line"], "NUM_MISSING",
                             f"段 [{seg['id']}] 原文数字「{tok}」未在译文出现"
                             f"（译文首 40 字「{short(tgt_text)}」）")
    proj._num_checked = total  # noqa: SLF001  (仅供摘要)


# ---------------------------------------------------------------- 检查五：结构


def check_structure(proj: Project, active):
    if "structure" not in active:
        return
    files = proj.text_docs()
    if not files and not proj.files["contrast"]:
        proj.add("structure", "INFO", proj.display, None, "SKIP_NO_TEXT",
                 "本项目无译文/对照文件（结构检查跳过）")
        return
    for path in files:
        rel = display_path(path, Path.cwd())
        try:
            doc = proj.doc(path)
        except ReadError as ex:
            proj.add("structure", "WARN", rel, None, "SKIP_FILE",
                     f"读取失败，跳过该文件：{ex}")
            continue
        paras = doc.body_paras()
        if not paras:
            proj.add("structure", "WARN", rel, None, "SKIP_PARSE",
                     "解析不出正文段落（结构检查跳过该文件）")
            continue
        # 空段：正文内部连续 ≥2 空行
        blank_runs = []
        run_start = None
        for idx in range(doc.body_start - 1, len(doc.lines)):
            ln = doc.lines[idx].strip()
            if ln == "":
                if run_start is None:
                    run_start = idx + 1
            else:
                if run_start is not None:
                    if idx + 1 - run_start >= 2 and not RE_HR.match(doc.lines[idx]) \
                            and not RE_HEADING.match(doc.lines[idx]):
                        # 只算正文区域内的空段
                        if run_start > doc.body_start:
                            blank_runs.append((run_start, idx + 1 - run_start))
                    run_start = None
        if blank_runs:
            first = blank_runs[0]
            proj.add("structure", "WARN", rel, first[0], "EMPTY_PARAGRAPH",
                     f"正文出现 {len(blank_runs)} 处连续空行（首处第 {first[0]} 行起"
                     f" {first[1]} 个空行）——可能是多余空段")
        # 连续重复段
        dup_count = 0
        for i in range(1, len(paras)):
            a = norm_ws(strip_note_markers(paras[i - 1].text))
            b = norm_ws(strip_note_markers(paras[i].text))
            if not a or a != b or len(a) < 20:
                continue
            dup_count += 1
            if dup_count <= 5:
                proj.add("structure", "WARN", rel, paras[i].start, "DUP_PARAGRAPH",
                         f"连续两段完全相同（第 {paras[i - 1].start} 行与第 "
                         f"{paras[i].start} 行）：「{short(paras[i].text, 30)}」"
                         f"——若非原文重复，可能是复制粘贴")
        if dup_count > 5:
            proj.add("structure", "INFO", rel, None, "DUP_PARAGRAPH_CAP",
                     f"另有 {dup_count - 5} 处连续重复段未逐条列出")

    # 对照 ↔ 终稿段数比
    for crel, data in proj.contrast.items():
        if not data.segments:
            continue
        # 找配对终稿
        cpath = None
        for p in proj.files["contrast"]:
            if display_path(p, Path.cwd()) == crel:
                cpath = p
                break
        if cpath is None:
            continue
        target, _ = match_target(cpath, proj.files["translation"])
        if target is None:
            continue
        try:
            tdoc = proj.doc(target)
        except ReadError:
            continue
        tparas = tdoc.body_paras()
        c_total = sum(len(s.get("src_paras", [])) for s in data.segments)
        c_tgt = data.total_tgt_paras
        rel = display_path(target, Path.cwd())
        if c_tgt == 0 and c_total == 0:
            continue
        # 段数比：对照译文段数 vs 终稿正文段数
        if c_tgt and tparas:
            diff = abs(c_tgt - len(tparas))
            ratio = c_tgt / max(1, len(tparas))
            if diff > 3 and (ratio < 0.8 or ratio > 1.25):
                proj.add("structure", "WARN", rel, None, "PARA_RATIO",
                         f"对照译文段数（{c_tgt}）与终稿正文段数（{len(tparas)}）"
                         f"相差 {diff} 段（比 {ratio:.2f}）——可能有合并/拆分或脱钩")
        if c_total and c_tgt:
            diff2 = abs(c_total - c_tgt)
            if diff2 > 2 and diff2 / max(1, max(c_total, c_tgt)) > 0.15:
                proj.add("structure", "WARN", crel, None, "SRC_TGT_RATIO",
                         f"对照原文段数（{c_total}）与译文段数（{c_tgt}）相差 "
                         f"{diff2} 段——一段一对的体例可能被破坏")

    # 无对照但提供 --source 时：按语种自动核查源文↔译文体量比（抓整段漏译/重复）
    if proj.source_text and files:
        # 优先取单份主终稿（避免同时把发表版与普通译文重复累加）
        primary = [p for p in files if p in proj.files["publish"]] or files
        tgt_chunks = []
        for p in primary:
            try:
                d = proj.doc(p)
            except ReadError:
                continue
            tgt_chunks.append("\n".join(b.text for b in d.body_paras()))
        tgt_all = "\n".join(tgt_chunks)
        src_en = len(re.findall(r"\b[A-Za-z]+\b", proj.source_text))
        src_kana = len(re.findall(r"[\u3040-\u30ff]", proj.source_text))
        src_cjk = len(re.findall(r"[\u4e00-\u9fff]", proj.source_text))
        tgt_kana = len(re.findall(r"[\u3040-\u30ff]", tgt_all))
        tgt_cjk = len(re.findall(r"[\u4e00-\u9fff]", tgt_all))
        if src_kana >= 80 and tgt_kana < src_kana * 0.3 and tgt_cjk > 0:
            # 日→中
            src_ja = src_cjk + src_kana
            ratio = tgt_cjk / max(1, src_ja)
            if ratio < 0.55 or ratio > 1.15:
                proj.add("structure", "WARN", proj.display, None, "SRC_LEN_ANOMALY",
                         f"源文与译文体量比异常（日→中）：日文约 {src_ja} 字 → 中文 {tgt_cjk} 汉字"
                         f"（比 {ratio:.2f}，正常参考 0.55–1.15）——请排查漏译、跳段或重复")
            else:
                proj.add("structure", "INFO", proj.display, None, "SRC_LEN_RATIO",
                         f"源文体量核对（日→中，{len(proj.source_files)} 个源文件）：日文约 {src_ja} 字 → "
                         f"中文 {tgt_cjk} 汉字，比 {ratio:.2f}（正常参考 0.55–1.15）")
        elif tgt_kana >= 80 and src_cjk >= 100 and src_kana < tgt_kana * 0.3:
            # 中→日
            tgt_ja = tgt_cjk + tgt_kana
            ratio = tgt_ja / max(1, src_cjk)
            if ratio < 1.00 or ratio > 2.10:
                proj.add("structure", "WARN", proj.display, None, "SRC_LEN_ANOMALY",
                         f"源文与译文体量比异常（中→日）：中文约 {src_cjk} 汉字 → 日文 {tgt_ja} 字"
                         f"（比 {ratio:.2f}，正常参考 1.00–2.10）——请排查漏译、跳段或重复")
            else:
                proj.add("structure", "INFO", proj.display, None, "SRC_LEN_RATIO",
                         f"源文体量核对（中→日，{len(proj.source_files)} 个源文件）：中文约 {src_cjk} 汉字 → "
                         f"日文 {tgt_ja} 字，比 {ratio:.2f}（正常参考 1.00–2.10）")
        elif src_en >= 100 and tgt_cjk > 0:
            # 英→中
            ratio = tgt_cjk / src_en
            if ratio < 1.15 or ratio > 2.30:
                proj.add("structure", "WARN", proj.display, None, "SRC_LEN_ANOMALY",
                         f"源文与译文体量比异常（英→中）：英文约 {src_en} 词 → 中文 {tgt_cjk} 汉字"
                         f"（字/词比 {ratio:.2f}，正常参考 1.15–2.30）——请排查漏译、跳段或重复")
            else:
                proj.add("structure", "INFO", proj.display, None, "SRC_LEN_RATIO",
                         f"源文体量核对（英→中，{len(proj.source_files)} 个源文件）：英文约 {src_en} 词 → "
                         f"中文 {tgt_cjk} 汉字，字/词比 {ratio:.2f}（正常参考 1.15–2.30）")

    # 注节与正文角标失衡（「学习附注存在但正文零角标」）由 notes 检查给 ERROR，
    # 这里不重复报。


# ---------------------------------------------------------------- 检查六：发表版

RE_PUB_META = re.compile(r"^-\s+\S")
RE_H2 = re.compile(r"^##\s+(.*?)\s*$")
RE_H1 = re.compile(r"^#\s+\S")
RE_SECTION_NO = re.compile(r"^§\s*(\d+)")


def check_publish(proj: Project, active):
    if "publish" not in active:
        return
    if not proj.files["publish"]:
        proj.add("publish", "INFO", proj.display, None, "SKIP_NO_PUBLISH",
                 "本项目无 译文_*_发表版.md（发表版检查跳过）")
        return
    for path in proj.files["publish"]:
        rel = display_path(path, Path.cwd())
        try:
            doc = proj.doc(path)
        except ReadError as ex:
            proj.add("publish", "WARN", rel, None, "SKIP_FILE",
                     f"读取失败，跳过该文件：{ex}")
            continue
        lines = doc.lines
        # 说明块边界：前 20 行内第一条 ---
        region_start = None
        for i, ln in enumerate(lines[:20]):
            if RE_HR.match(ln):
                region_start = i + 1
                break
        if region_start is None:
            # 退路：最后一行连续 > 之后
            last_quote = -1
            for i, ln in enumerate(lines[:20]):
                if ln.strip().startswith(">"):
                    last_quote = i
            if last_quote >= 0:
                region_start = last_quote + 1
                proj.add("publish", "WARN", rel, None, "NO_SEPARATOR",
                         "说明块与粘贴区之间没有 `---`（发表版体例要求有）")
            else:
                region_start = 0
                proj.add("publish", "WARN", rel, None, "NO_SEPARATOR",
                         "找不到说明块分隔（既无 `---` 也无 `>` 说明块）")
        region = list(enumerate(lines[region_start:], start=region_start + 1))

        # 逐条扫描正文区
        star_lines, tick_lines, foot_lines, hr_lines, h1_lines, leak_lines = [], [], [], [], [], []
        re_internal_leak = re.compile(
            r"(?:[A-Za-z]:\\|transqa|termbank|乙档|丙档|笔记_|术语表_|对照_|工作区|审校改动表)"
        )
        for ln_no, ln in region:
            if "*" in ln:
                star_lines.append(ln_no)
            if "`" in ln:
                tick_lines.append(ln_no)
            if RE_FOOTNOTE.search(ln) or re.search(r"\[\^[^\]]{1,8}\]", ln):
                foot_lines.append(ln_no)
            if RE_HR.match(ln):
                hr_lines.append(ln_no)
            if RE_H1.match(ln):
                h1_lines.append(ln_no)
            if re_internal_leak.search(ln):
                leak_lines.append(ln_no)

        def agg(sev, code, arr, what):
            if not arr:
                return
            shown = "、".join(str(x) for x in arr[:8])
            more = "" if len(arr) <= 8 else f" 等 {len(arr)} 处"
            proj.add("publish", sev, rel, arr[0], code,
                     f"正文区出现{what}（行 {shown}{more}）")

        agg("ERROR", "PUB_STAR", star_lines,
            " `*` / `**` 行内标记（发表版禁行内标记，强调改中文引号）")
        agg("ERROR", "PUB_BACKTICK", tick_lines, " 反引号")
        agg("ERROR", "PUB_FOOTNOTE", foot_lines,
            " `[^n]` 脚注语法（平台会转成不受控的参考小节）")
        agg("ERROR", "PUB_HR", hr_lines, " `---` 分隔线（改 ＊　＊　＊）")
        agg("ERROR", "PUB_H1", h1_lines, " H1 标题（平台标题栏即标题，正文不重放）")
        agg("WARN", "PUB_INTERNAL_LEAK", leak_lines,
            "疑似工作区／内部元信息残留（如路径、档位名、脚本/笔记文件名；发表版应纯净）")

        # 元信息行数
        meta_count = 0
        mi = region_start
        while mi < len(lines) and not lines[mi].strip():
            mi += 1
        while mi < len(lines) and RE_PUB_META.match(lines[mi]):
            meta_count += 1
            mi += 1
        if meta_count > 4:
            proj.add("publish", "WARN", rel, region_start + 1, "PUB_META_ROWS",
                     f"元信息 {meta_count} 行（要求 ≤4 行：原题 / 作者·出处·日期 / "
                     f"原文链接 / 译者·日期）")
        elif meta_count == 0:
            proj.add("publish", "INFO", rel, region_start + 1, "PUB_META_NONE",
                     "正文区顶未见 `-` 元信息行（发表版体例：4 行）")

        # 注释节条目数
        note_entries, orig_entries = [], []
        h2_blocks = []
        for i in range(region_start, len(lines)):
            m = RE_H2.match(lines[i])
            if m:
                h2_blocks.append((i + 1, m.group(1).strip()))
        for bi, (ln_no, title) in enumerate(h2_blocks):
            end = h2_blocks[bi + 1][0] - 1 if bi + 1 < len(h2_blocks) else len(lines)
            kind = heading_note_kind(title)
            if not kind:
                continue
            cnt = 0
            for j in range(ln_no, min(end, len(lines))):
                ek = entry_key(lines[j])
                if ek:
                    cnt += 1
            if kind == "trans":
                note_entries.append((ln_no, title, cnt))
            elif cnt:
                orig_entries.append((ln_no, title, cnt))
            # 正文区不应出现 导读/译后记/待确认/术语表 等栏目
            if re.search(r"^(导读|译后记|后记|存疑|待确认|术语表|译事|译序|说明)", title):
                proj.add("publish", "WARN", rel, ln_no, "PUB_EXTRA_SECTION",
                         f"正文区出现发表版不应收录的栏目「{title}」"
                         f"（导语/译后记/存疑/术语表应进笔记）")
        if note_entries:
            total = sum(c for _, _, c in note_entries)
            if total > 3:
                proj.add("publish", "WARN", rel, note_entries[0][0], "PUB_NOTE_COUNT",
                         f"译者注释 {total} 条（发表版上限 3 条；超了说明该做的"
                         f"事在正文里没做到位）")
            # 正文标号与注释条目数
            body_marks = []
            for i in range(region_start, note_entries[0][0] - 1):
                body_marks.extend(find_markers(lines[i]))
            if len(body_marks) != total:
                proj.add("publish", "WARN", rel, note_entries[0][0],
                         "PUB_NOTE_MISMATCH",
                         f"正文角标 {len(body_marks)} 个 ≠ 注释条目 {total} 条")
        if orig_entries:
            proj.add("publish", "INFO", rel, orig_entries[0][0], "PUB_ORIG_NOTE",
                     f"原注节「{orig_entries[0][1]}」{orig_entries[0][2]} 条"
                     f"（原文自带注释照译，不计入 ≤3 的译注上限）")

        # 章号跳号
        sec_nums = []
        for i in range(region_start, len(lines)):
            m = RE_H2.match(lines[i])
            if not m:
                continue
            sm = RE_SECTION_NO.match(m.group(1).strip())
            if sm:
                sec_nums.append((int(sm.group(1)), i + 1))
        if sec_nums:
            nums = [n for n, _ in sec_nums]
            full = set(range(min(nums), max(nums) + 1))
            missing = sorted(full - set(nums))
            if missing:
                proj.add("publish", "INFO", rel, sec_nums[0][1], "PUB_SECTION_GAP",
                         f"分节号跳号：缺 "
                         + "、".join(f"§{x:02d}" for x in missing)
                         + "（原文节号有缺照原号保留，不是漏译——确认与原文一致）")


# ---------------------------------------------------------------- 报告


def counts_of(issues):
    c = {"ERROR": 0, "WARN": 0, "INFO": 0}
    for it in issues:
        c[it["severity"]] = c.get(it["severity"], 0) + 1
    return c


def sort_issues(issues):
    return sorted(issues, key=lambda it: (check_rank(it["check"]),
                                          sev_rank(it["severity"]),
                                          it["path"], it["line"] or 0))


def build_report(projects, skipped, active_checks, base: Path) -> tuple:
    all_issues = []
    for proj in projects:
        all_issues.extend(proj.issues)
    total = counts_of(all_issues)
    exit_code = 1 if total["ERROR"] else 0
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = []
    out.append("# transqa 质检报告")
    out.append("")
    out.append(f"- 生成时间：{stamp}")
    out.append(f"- 工作目录：`{Path.cwd()}`")
    out.append(f"- 检查范围：{len(projects)} 个项目")
    out.append("- 检查项：" + "、".join(active_checks))
    out.append(f"- 结果：**ERROR {total['ERROR']} ｜ WARN {total['WARN']} ｜ "
               f"INFO {total['INFO']}**，退出码 **{exit_code}**")
    if skipped:
        out.append("- 跳过目录：" + "、".join(f"`{s}`" for s in skipped)
                   + "（`_` 前缀视为基础设施目录，或目录内没有 "
                     "对照_/译文_/术语表_/全译 文件）")
    out.append("")

    for proj in projects:
        out.append(f"## {proj.name}")
        out.append("")
        files_desc = " ｜ ".join(
            f"{label} {len(proj.files[key])}"
            for key, label in (("contrast", "对照"), ("translation", "译文"),
                               ("wholebook", "全译"), ("terms", "术语表"),
                               ("publish", "发表版")))
        # 待检文件数：对照 + 译文（含发表版）+ 全译 + 术语表（发表版不重复计）
        total_files = sum(len(proj.files[k]) for k in
                          ("contrast", "translation", "wholebook", "terms"))
        out.append(f"> 路径：`{proj.display}` ｜ 待检文件 {total_files}：{files_desc}")
        out.append("")
        for chk in active_checks:
            items = sort_issues([x for x in proj.issues if x["check"] == chk])
            cc = counts_of(items)
            out.append(f"### {chk}（{CHECK_TITLE[chk]}）｜ ERROR {cc['ERROR']} ｜ "
                       f"WARN {cc['WARN']} ｜ INFO {cc['INFO']}")
            out.append("")
            if not items:
                out.append("- （无条目）")
                out.append("")
                continue
            for it in items:
                loc = f"`{it['path']}{fmt_line(it['line'])}`"
                out.append(f"- **{it['severity']}** {loc} `{it['code']}` "
                           f"{it['message']}")
            out.append("")

    # 末尾总表
    out.append("## 总表")
    out.append("")
    head = ["项目", "文件", *active_checks, "ERROR", "WARN", "INFO"]
    out.append("| " + " | ".join(head) + " |")
    out.append("|" + "|".join(["---"] * len(head)) + "|")
    per_check = {chk: counts_of([x for x in all_issues if x["check"] == chk])
                 for chk in active_checks}
    for proj in projects:
        c = counts_of(proj.issues)
        cells = [proj.name, str(sum(len(proj.files[k]) for k in
                                    ("contrast", "translation", "wholebook",
                                     "terms")))]
        for chk in active_checks:
            cc = counts_of([x for x in proj.issues if x["check"] == chk])
            cells.append(f"{cc['ERROR']}/{cc['WARN']}/{cc['INFO']}"
                         if (cc["ERROR"] or cc["WARN"] or cc["INFO"]) else "–")
        cells += [str(c["ERROR"]), str(c["WARN"]), str(c["INFO"])]
        out.append("| " + " | ".join(cells) + " |")
    out.append("| **合计** |  | " + " | ".join(
        f"{per_check[chk]['ERROR']}/{per_check[chk]['WARN']}/"
        f"{per_check[chk]['INFO']}" for chk in active_checks)
        + " | " + str(total["ERROR"]) + " | " + str(total["WARN"]) + " | "
        + str(total["INFO"]) + " |")
    out.append("")
    out.append("> 单元格格式 ERROR/WARN/INFO；「文件」列为该项目待检 md 文件数。")
    return "\n".join(out) + "\n", all_issues, exit_code


def build_json(projects, skipped, active_checks, base: Path):
    all_issues = []
    proj_json = []
    for proj in projects:
        issues = sort_issues(proj.issues)
        all_issues.extend(issues)
        proj_json.append({
            "name": proj.name,
            "path": proj.display,
            "files": {k: [display_path(p, Path.cwd()) for p in v]
                      for k, v in proj.files.items() if v},
            "counts": counts_of(issues),
            "check_counts": {chk: counts_of([x for x in issues
                                             if x["check"] == chk])
                             for chk in active_checks},
            "findings": issues,
        })
    total = counts_of(all_issues)
    return {
        "tool": "transqa",
        "version": __version__,
        "generated": datetime.now().isoformat(timespec="seconds"),
        "cwd": str(Path.cwd()),
        "checks": active_checks,
        "skipped_dirs": skipped,
        "counts": total,
        "check_counts": {chk: counts_of([x for x in all_issues
                                         if x["check"] == chk])
                         for chk in active_checks},
        "exit_code": 1 if total["ERROR"] else 0,
        "projects": proj_json,
    }


def print_summary(projects, skipped, active_checks, exit_code, out_path=None):
    all_issues = []
    for proj in projects:
        all_issues.extend(proj.issues)
    total = counts_of(all_issues)
    print(f"transqa {__version__}：ERROR {total['ERROR']} ｜ WARN "
          f"{total['WARN']} ｜ INFO {total['INFO']} ｜ 退出码 {exit_code}")
    print("检查项：" + "、".join(active_checks))
    if skipped:
        print("跳过目录：" + "、".join(skipped))
    for proj in projects:
        c = counts_of(proj.issues)
        line = (f"- {proj.name}：ERROR {c['ERROR']} ｜ WARN {c['WARN']} ｜ "
                f"INFO {c['INFO']}")
        print(line)
        items = sort_issues(proj.issues)
        errs = [x for x in items if x["severity"] == "ERROR"]
        warns = [x for x in items if x["severity"] == "WARN"]
        for it in errs:
            print(f"    ERROR {it['path']}{fmt_line(it['line'])} "
                  f"[{it['code']}] {it['message']}")
        for it in warns[:8]:
            print(f"    WARN  {it['path']}{fmt_line(it['line'])} "
                  f"[{it['code']}] {it['message']}")
        if len(warns) > 8:
            print(f"    … 另 {len(warns) - 8} 条 WARN（见 --out 报告）")
    if out_path:
        print(f"报告已写入：{out_path}")
    else:
        print("（完整报告：加 --out 路径；机器输出：加 --json）")


# ---------------------------------------------------------------- CLI


def parse_active_checks(only: str, skip: str):
    active = list(CHECK_ORDER)
    if only:
        wanted = [x.strip() for x in only.split(",") if x.strip()]
        bad = [x for x in wanted if x not in CHECK_ORDER]
        if bad:
            raise CliError(f"--only 里有未知检查项：{','.join(bad)}（可选："
                           f"{','.join(CHECK_ORDER)}）")
        if not wanted:
            raise CliError("--only 不能为空")
        active = [x for x in CHECK_ORDER if x in wanted]
    if skip:
        unwanted = [x.strip() for x in skip.split(",") if x.strip()]
        bad = [x for x in unwanted if x not in CHECK_ORDER]
        if bad:
            raise CliError(f"--skip 里有未知检查项：{','.join(bad)}")
        active = [x for x in active if x not in unwanted]
    return active


DEFAULT_SOURCE_EXCLUDE = r"(?:Half-title|Title|Copyright|Contents|Notes|Index)"


def load_source_bundle(source_args, exclude_pat: str) -> tuple[str, list[Path]]:
    """读取 --source 指定的原文文件或目录（.md/.txt），按 exclude_pat 过滤目录中的非正文文件。"""
    files: list[Path] = []
    ex_re = re.compile(exclude_pat, re.I) if exclude_pat else None
    for s in source_args or []:
        p = Path(s)
        if not p.is_absolute():
            p = Path.cwd() / p
        if not p.exists():
            raise CliError(f"--source 路径不存在：{s}")
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir(), key=lambda x: x.name):
                if not child.is_file() or child.suffix.lower() not in (".md", ".txt"):
                    continue
                if ex_re and ex_re.search(child.name):
                    continue
                files.append(child)
        else:
            raise CliError(f"--source 必须是文件或目录：{s}")
    if not files:
        raise CliError("--source 未匹配到任何 .md / .txt 原文文件（请检查路径或 --source-exclude）")
    texts = []
    for f in files:
        lines, _ = read_lines(f)
        texts.append("\n".join(lines))
    return "\n\n".join(texts), files


def build_parser():
    ap = argparse.ArgumentParser(
        prog="transqa.py",
        description="翻译项目确定性质检（对照/注号/术语/数字/结构/发表版）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="退出码：0=无 ERROR；1=有 ERROR；2=读取/参数错误",
    )
    ap.add_argument("--project", action="append", metavar="DIR",
                    help="单个翻译项目目录（可重复）")
    ap.add_argument("--root", action="append", metavar="DIR",
                    help="翻译根目录：检查其下所有项目（可重复）")
    ap.add_argument("--source", action="append", metavar="PATH",
                    help="原文文件或目录（无对照项目时启用年份/数字/术语漏命中/体量比核对）")
    ap.add_argument("--source-exclude", default=DEFAULT_SOURCE_EXCLUDE, metavar="REGEX",
                    help="当 --source 为目录时排除匹配文件名的正则（置空字符串则不排除）")
    ap.add_argument("--only", metavar="CHECKS",
                    help="只跑这些检查，逗号分隔：" + ",".join(CHECK_ORDER))
    ap.add_argument("--skip", metavar="CHECKS", help="跳过这些检查，逗号分隔")
    ap.add_argument("--json", action="store_true", help="输出 JSON（配合 --out）")
    ap.add_argument("--out", metavar="PATH", help="报告落盘路径（Markdown 或 JSON）")
    ap.add_argument("--version", action="version", version=f"transqa {__version__}")
    return ap


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover - 老环境兜底
        pass
    args = build_parser().parse_args(argv)
    base = Path.cwd()
    try:
        active = parse_active_checks(args.only, args.skip)
        projects, skipped = resolve_projects(args.project, args.root, base)
        src_bundle = None
        if args.source:
            if len(projects) != 1:
                raise CliError("--source 仅配合单个 --project 使用")
            src_bundle = load_source_bundle(args.source, args.source_exclude)
    except CliError as ex:
        print(f"transqa: 参数错误：{ex}", file=sys.stderr)
        return 2

    if src_bundle:
        projects[0].source_text, projects[0].source_files = src_bundle

    for proj in projects:
        try:
            if "contrast" in active:
                check_contrast(proj, active)
            if "notes" in active:
                check_notes(proj, active)
            if "terms" in active:
                check_terms(proj, active)
            if "numbers" in active:
                check_numbers(proj, active)
            if "structure" in active:
                check_structure(proj, active)
            if "publish" in active:
                check_publish(proj, active)
        except Exception as ex:  # 单项目失败不该拖垮整轮
            proj.add("structure", "WARN", proj.display, None, "SKIP_PROJECT",
                     f"该项目检查中途出错，已跳过其余部分：{type(ex).__name__}: {ex}")

    report, all_issues, exit_code = build_report(projects, skipped, active, base)
    data = build_json(projects, skipped, active, base)

    if args.out:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = base / out_path
        try:
            if out_path.parent and not out_path.parent.exists():
                out_path.parent.mkdir(parents=True, exist_ok=True)
            if args.json:
                out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2)
                                    + "\n", encoding="utf-8")
            else:
                out_path.write_text(report, encoding="utf-8")
        except OSError as ex:
            print(f"transqa: 写报告失败：{ex}", file=sys.stderr)
            return 2
        print_summary(projects, skipped, active, exit_code, out_path=out_path)
        return exit_code

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return exit_code
    print_summary(projects, skipped, active, exit_code)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
