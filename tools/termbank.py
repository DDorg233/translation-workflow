#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""termbank.py — 跨项目术语库（Python 标准库，零第三方依赖）

一句话：把 翻译\\<项目>\\术语表_*.md 抽成一张全局 CSV，并给项目表做体检。

用法（本机 PATH 上的 python 是 Anaconda 2.7，务必用 py -3）：
    py -3 tools/\termbank.py seed
    py -3 tools/\termbank.py check --project "翻译\\2026-01_example"
    py -3 tools/\termbank.py add --src "creative destruction" --tgt "创造性破坏" --scope "Author/BookA" --status 定 --note "经济学通行译名"
    py -3 tools/\termbank.py render --project "翻译\\2026-01_example" [--scope 前缀] [--out 文件]

CSV 字段：source,translation,scope,status,note,first_seen
    - 编码 UTF-8（带 BOM，Excel 直接可读）；读写都用标准 csv 模块。
    - 状态五值：定 / 暂 / 待核 / 占位 / 不译。
    - "定（加注）"等旧写法归一到五值，括号里的话进 note。
    - scope 默认 = 项目目录名（如 2026-01_example）；add 可写更细的书/作者级 scope。
    - first_seen 是首次入库日期；重复 seed 保留旧日期。

设计原则：
- 只读项目术语表，绝不改写项目文件（render 也只写 --out 指定的新文件）。
- 同一 source（大小写、空白、英式 ae/oe 拼写归一后）+ 同一 translation + 同一 scope 只留一条；
  同 source 不同 translation 全部保留，并在 note 里互标"冲突"。
- 检查项：①项目表条目库里没有 ②库里同 source 有不同译名（冲突）③项目表内同 source 重复
  ④预留节与已译节重叠 ⑤状态不在五值内。全部给 文件:行号。
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import re
import sys
import unicodedata
from pathlib import Path

# 本机控制台默认 GBK，脚本一律按 UTF-8 输出，免得中文全变问号
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent          # <repo-root>
import os
TRANSLATION_DIR = Path(os.environ.get("TRANSLATION_PROJECTS_DIR", ROOT / "projects"))
TERMBANK_DIR = ROOT / "glossary"
DEFAULT_DB = TERMBANK_DIR / "terminology.csv"

CSV_FIELDS = ["source", "translation", "scope", "status", "note", "first_seen"]
STATUS_SET = ("定", "暂", "待核", "占位", "不译")
# 旧状态写法 → 五值（seed/check 共用）
STATUS_ALIASES = {
    "待确认": "待核",
    "待核实": "待核",
    "待查": "待核",
    "暂定": "暂",
    "待定": "暂",
}
PLACEHOLDERS = {"", "—", "-", "–", "－", "——", "/", "（空）", "(空)"}
# 预留节识别：节标题里出现这些词即视为"后续书目预留"
RESERVED_HINTS = ("预留", "后续书目", "尚未开译", "未落地", "未开译", "待译")

TODAY = _dt.date.today().isoformat()


class UserError(Exception):
    """可直接给用户看的中文错误。"""


# ---------------------------------------------------------------- 基础工具

def read_text(path: Path) -> str:
    """尽量读成文本：UTF-8(BOM) → UTF-8 → GB18030 → UTF-16。"""
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in CSV_FIELDS})


def load_db(path: Path) -> list[dict]:
    if not path.exists():
        raise UserError(
            f"术语库不存在：{path}\n"
            f"  先跑：py -3 tools/\termbank.py seed"
        )
    rows: list[dict] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        if not r.fieldnames:
            raise UserError(f"术语库为空或格式不对：{path}")
        missing = [c for c in CSV_FIELDS if c not in r.fieldnames]
        if missing:
            raise UserError(f"术语库缺列 {'、'.join(missing)}：{path}")
        for rec in r:
            rows.append({k: (rec.get(k) or "").strip() for k in CSV_FIELDS})
    return rows


def norm_key(s: str) -> str:
    """严格归一：NFC + 大小写 + 空白折叠。用于 ③ 重复行。"""
    s = unicodedata.normalize("NFC", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s.casefold()


def loose_key(s: str) -> str:
    """宽松归一：在 norm_key 基础上统一英式 ae/oe、全角斜杠与括号。
    只用于「这算同一个词吗」的判断；CSV 里永远保留原文原样。"""
    k = norm_key(s)
    k = k.replace("æ", "ae").replace("œ", "oe")
    k = k.replace("／", "/").replace("（", "(").replace("）", ")")
    k = k.replace("—", "-").replace("–", "-")
    k = re.sub(r"\s*/\s*", "/", k)
    k = re.sub(r"\s*\(\s*", "(", k)
    k = re.sub(r"\s*\)\s*", ")", k)
    k = re.sub(r"[‘’]", "'", k)
    # aesthetic / esthetic 视为同一词
    k = re.sub(r"ae", "e", k)
    k = re.sub(r"oe", "e", k)
    return k


def rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except Exception:
        return path.name


def resolve_project(arg: str) -> Path:
    """把用户给的 --project 解析成真实目录。"""
    p = Path(arg)
    candidates = []
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates += [ROOT / p, TRANSLATION_DIR / p]
    for c in candidates:
        if c.is_dir():
            return c
    tried = "；".join(str(c) for c in candidates)
    raise UserError(f"找不到项目目录：{arg}\n  试过：{tried}")


def term_files(project: Path) -> list[Path]:
    files = sorted(p for p in project.glob("术语表_*.md") if p.is_file())
    if not files:
        files = sorted(p for p in project.rglob("术语表_*.md") if p.is_file())
    return files


def split_md_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def is_separator(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells if c.strip() != "") and any(
        c.strip() for c in cells
    )


def classify_header(header_line: str) -> dict | None:
    """识别表头：返回 {'source':idx,'translation':idx,'note':idx?,'status':idx?}。
    认不出「源」与「译名」两列（或成对语言名列如 英文|中文），就不是术语表（如"现象／处理"表）。"""
    cells = split_md_row(header_line)
    src = tgt = note = status = None
    lang_cols: list[int] = []
    for idx, cell in enumerate(cells):
        h = re.sub(r"\s+", "", cell)
        hl = h.casefold()
        if not h:
            continue
        if h in ("状态",) or hl == "status":
            status = idx
        elif h in ("源", "原文", "原词", "英文原词", "术语") or "原文" in h or hl in ("term", "source", "src"):
            src = idx
        elif "译" in h and "原文" not in h:
            tgt = idx
        elif re.fullmatch(r"(?:英文|英语|日文|日语|中文|汉语|德文|德语|法文|法语|外文|拉丁文)", h):
            lang_cols.append(idx)
        else:
            note = idx if note is None else note
    if (src is None or tgt is None) and len(lang_cols) >= 2:
        if src is None:
            src = lang_cols[0]
        if tgt is None:
            tgt = lang_cols[1] if lang_cols[1] != src else lang_cols[0]
    if src is None or tgt is None:
        return None
    return {"source": src, "translation": tgt, "note": note, "status": status}


def normalize_status(raw: str, note: str) -> tuple[str, str, str]:
    """返回 (五值状态, 新 note, 归一说明)。留空默认「定」，不再刷屏提示。"""
    raw = (raw or "").strip()
    if not raw or raw in PLACEHOLDERS:
        return "定", note, ""
    if raw in STATUS_SET:
        return raw, note, ""
    m = re.fullmatch(r"(定|暂|待核|占位|不译)\s*[（(](.+?)[）)]", raw)
    if m:
        base, extra = m.group(1), m.group(2).strip()
        note = (note + "；" if note else "") + (extra or "加注")
        return base, note, f"旧状态 {raw} → {base}（附注进 note）"
    if raw in STATUS_ALIASES:
        target = STATUS_ALIASES[raw]
        return target, note, f"旧状态 {raw} → {target}"
    extra_note = (note + "；" if note else "") + f"〔原状态「{raw}」不在五值内，暂记待核〕"
    return "待核", extra_note, f"非法状态 {raw} → 待核"


def parse_term_file(path: Path) -> tuple[list[dict], list[dict], int]:
    """解析一份术语表。返回 (条目行, 跳过行, 术语表个数)。"""
    text = read_text(path)
    lines = text.splitlines()
    rows: list[dict] = []
    skipped: list[dict] = []
    section = ""
    table_count = 0
    relpath = rel(path)
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            section = m.group(2).strip()
            i += 1
            continue
        if not line.strip().startswith("|"):
            i += 1
            continue
        # 收集整张表
        j = i
        block: list[tuple[int, str]] = []
        while j < n and lines[j].strip().startswith("|"):
            block.append((j + 1, lines[j]))
            j += 1
        header = block[0][1]
        cols = classify_header(header)
        if cols is None:
            skipped.append({
                "file": relpath, "line": block[0][0],
                "reason": f"非术语表（表头无「源/原文/译名」列，{max(0, len(block) - 1)} 行）",
            })
            i = j
            continue
        table_count += 1
        for lineno, raw in block[1:]:
            cells = split_md_row(raw)
            if is_separator(cells):
                continue
            if not cells or not any(c.strip() for c in cells):
                continue
            width = len(split_md_row(header))
            cells = (cells + [""] * width)[:width]

            def cell(k):
                idx = cols.get(k)
                return cells[idx].strip() if idx is not None and idx < len(cells) else ""

            source = cell("source")
            translation = cell("translation")
            note = cell("note")
            raw_status = cell("status")
            if not source or source in PLACEHOLDERS:
                skipped.append({"file": relpath, "line": lineno, "reason": "原文为空"})
                continue
            if not translation or translation in PLACEHOLDERS:
                skipped.append({
                    "file": relpath, "line": lineno,
                    "reason": f"译名为空/占位符（原文：{source}）",
                })
                continue
            status, note, norm_msg = normalize_status(raw_status, note)
            rows.append({
                "source": source,
                "translation": translation,
                "scope": "",          # 由调用方填
                "status": status,
                "note": note,
                "first_seen": "",
                "raw_status": raw_status,
                "norm_msg": norm_msg,
                "section": section,
                "file": relpath,
                "line": lineno,
                "_path": path,
            })
        i = j
    return rows, skipped, table_count


# ---------------------------------------------------------------- 合并

STATUS_PRIORITY = {"待核": 5, "暂": 4, "定": 3, "占位": 2, "不译": 1}


def merge_group(items: list[dict]) -> dict:
    """同 source+translation+scope 合并成一行：note 汇总，状态取最保守的。"""
    first = items[0]
    notes: list[str] = []
    for it in items:
        t = (it.get("note") or "").strip()
        if t and t not in notes:
            notes.append(t)
    statuses = [it["status"] for it in items]
    status = max(statuses, key=lambda s: STATUS_PRIORITY.get(s, 0))
    return {
        "source": first["source"],
        "translation": first["translation"],
        "scope": first["scope"],
        "status": status,
        "note": "；".join(notes),
        "first_seen": first.get("first_seen") or TODAY,
        "raw_status": first.get("raw_status", ""),
        "norm_msg": first.get("norm_msg", ""),
        "section": first.get("section", ""),
        "file": first.get("file", ""),
        "line": first.get("line", 0),
    }


def merge_rows(rows: list[dict]) -> tuple[list[dict], list[dict], int]:
    """按 (loose_key(source), scope) 分组；同译名合并，异译名各自成行并互标冲突。
    返回 (合并后行, 冲突组信息, 合并掉的行数)。"""
    groups: dict[tuple[str, str], list[dict]] = {}
    order: list[tuple[str, str]] = []
    for r in rows:
        k = (loose_key(r["source"]), r["scope"])
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(r)

    merged: list[dict] = []
    conflicts: list[dict] = []
    dropped = 0
    for k in order:
        items = groups[k]
        by_tr: dict[str, list[dict]] = {}
        tr_order: list[str] = []
        for it in items:
            t = it["translation"]
            if t not in by_tr:
                by_tr[t] = []
                tr_order.append(t)
            by_tr[t].append(it)
        if len(tr_order) == 1:
            dropped += len(items) - 1
            merged.append(merge_group(items))
        else:
            dropped += len(items) - len(tr_order)
            conflicts.append({
                "source": items[0]["source"], "scope": items[0]["scope"],
                "translations": tr_order,
                "locations": [f'{it["file"]}:{it["line"]}' for it in items],
            })
            for t in tr_order:
                row = merge_group(by_tr[t])
                others = "、".join(f"「{x}」" for x in tr_order if x != t)
                marker = f"〔冲突：同 source 同 scope 另有译名 {others}〕"
                row["note"] = (row["note"] + "；" if row["note"] else "") + marker
                merged.append(row)
    return merged, conflicts, dropped


# ---------------------------------------------------------------- seed

def cmd_seed(args) -> int:
    db = Path(args.db) if args.db else DEFAULT_DB
    if not db.is_absolute():
        db = ROOT / db
    projects = sorted(
        d for d in TRANSLATION_DIR.iterdir()
        if d.is_dir() and not d.name.startswith("_") and not d.name.startswith(".")
    ) if TRANSLATION_DIR.is_dir() else []
    if not projects:
        raise UserError(f"没有找到任何项目目录：{TRANSLATION_DIR}")

    all_rows: list[dict] = []
    all_skipped: list[dict] = []
    project_stats: list[dict] = []

    for proj in projects:
        files = term_files(proj)
        if not files:
            project_stats.append({"project": proj.name, "files": 0, "tables": 0,
                                  "raw": 0, "skip": 0, "note": "无术语表_*.md，跳过"})
            continue
        raw = 0
        skipped: list[dict] = []
        tables = 0
        for f in files:
            rows, sk, tcount = parse_term_file(f)
            for r in rows:
                r["scope"] = proj.name
            raw += len(rows)
            skipped += sk
            tables += tcount
            all_rows += rows
        all_skipped += skipped
        project_stats.append({"project": proj.name, "files": len(files), "tables": tables,
                              "raw": raw, "skip": len(skipped), "note": ""})

    if not all_rows:
        raise UserError("没有抽到任何术语条目；请检查 翻译\\<项目>\\术语表_*.md 是否存在。")

    # 保守：重复 seed 时沿用旧 first_seen
    old_seen: dict[tuple[str, str, str], str] = {}
    if db.exists():
        for old in load_db(db):
            old_seen[(loose_key(old["source"]), old["translation"], old["scope"])] = old["first_seen"]
    for r in all_rows:
        r["first_seen"] = old_seen.get((loose_key(r["source"]), r["translation"], r["scope"]), "") or TODAY

    merged, conflicts, dropped = merge_rows(all_rows)
    merged.sort(key=lambda r: (r["scope"], r["source"].casefold(), r["translation"]))
    for r in merged:
        r.setdefault("first_seen", TODAY)

    print(f"[seed] 扫描 {TRANSLATION_DIR}，发现 {len(projects)} 个项目目录")
    for st in project_stats:
        if st["note"]:
            print(f"  {st['project']:<28} {st['note']}")
        else:
            print(f"  {st['project']:<28} {st['files']} 份表 / {st['tables']} 张表 / "
                  f"抽出 {st['raw']} 条 / 跳过 {st['skip']} 行")
    status_dist = {s: 0 for s in STATUS_SET}
    for r in merged:
        status_dist[r["status"]] = status_dist.get(r["status"], 0) + 1
    print(f"[seed] 去重前 {len(all_rows)} 条 → 合并后 {len(merged)} 条"
          f"（合并掉 {dropped} 行；冲突 {len(conflicts)} 组）")
    print("[seed] 状态分布：" + " ｜ ".join(f"{s} {status_dist[s]}" for s in STATUS_SET))
    if conflicts:
        print("[seed] 冲突（同 source 同 scope 不同译名，均已保留并标注）：")
        for c in conflicts:
            print(f"  - {c['source']}：{'、'.join(c['translations'])}  〔{'; '.join(c['locations'])}〕")
    if all_skipped:
        print(f"[seed] 跳过/解析失败 {len(all_skipped)} 项（最多列 25 条）：")
        for sk in all_skipped[:25]:
            print(f"  - {sk['file']}:{sk['line']}  {sk['reason']}")
        if len(all_skipped) > 25:
            print(f"  …… 其余 {len(all_skipped) - 25} 条略")
    # 归一化说明（只列有变化的条目类型，去重计数）
    norm_notes: dict[str, int] = {}
    for r in merged:
        if r.get("norm_msg"):
            norm_notes[r["norm_msg"]] = norm_notes.get(r["norm_msg"], 0) + 1
    if norm_notes:
        print("[seed] 状态/写法归一：")
        for msg, cnt in sorted(norm_notes.items(), key=lambda x: -x[1]):
            print(f"  - {msg} ×{cnt}")

    if args.dry_run:
        print("[seed] --dry-run：未写文件")
        return 0
    write_csv(db, merged)
    print(f"[seed] 写出 → {db}（{len(merged)} 条，UTF-8 BOM）")
    return 0


# ---------------------------------------------------------------- check

def cmd_check(args) -> int:
    project = resolve_project(args.project)
    files = term_files(project)
    if not files:
        raise UserError(f"项目里没有 术语表_*.md：{project}")
    db = Path(args.db) if args.db else DEFAULT_DB
    if not db.is_absolute():
        db = ROOT / db
    lib = load_db(db)

    scope = project.name
    rows: list[dict] = []
    for f in files:
        rs, _sk, _tc = parse_term_file(f)
        for r in rs:
            r["scope"] = scope
        rows += rs
    if not rows:
        raise UserError(f"项目术语表里没有解析出条目：{project}")

    lib_scope = [r for r in lib if r["scope"] == scope]
    lib_any: dict[str, list[dict]] = {}
    for r in lib:
        lib_any.setdefault(loose_key(r["source"]), []).append(r)
    lib_idx: dict[str, list[dict]] = {}
    for r in lib_scope:
        lib_idx.setdefault(loose_key(r["source"]), []).append(r)

    print(f"[check] 项目：{scope}")
    print(f"[check] 项目表 {len(files)} 份 / 条目 {len(rows)} 条；库中同 scope 条目 {len(lib_scope)} 条")

    counts = {"missing": 0, "conflict": 0, "dup": 0, "overlap": 0, "status": 0}

    # ① 项目表条目库里没有（同 scope 完全查无此 source；译名不一致归 ②）
    missing: list[dict] = []
    for r in rows:
        k = loose_key(r["source"])
        if lib_idx.get(k):
            continue
        hint = ""
        other = [x for x in lib_any.get(k, []) if x["scope"] != scope]
        if other:
            hint = "；库中其他 scope 有：" + "、".join(
                f"{x['scope']}→{x['translation']}" for x in other[:3])
        missing.append({"row": r, "hint": hint})
    counts["missing"] = len(missing)
    print(f"[1] 项目表条目库里没有：{len(missing)} 条")
    for m in missing:
        r = m["row"]
        print(f"  - {r['file']}:{r['line']}  {r['source']} → {r['translation']}{m['hint']}")

    # ② 库里同 source 有不同 translation（冲突）
    conflicts: list[str] = []
    seen_msgs: set[str] = set()
    for r in rows:
        k = loose_key(r["source"])
        cand = lib_idx.get(k, [])
        if not cand:
            continue
        lib_trs = sorted({x["translation"] for x in cand})
        if len(lib_trs) > 1:
            msg = f"库内冲突：{r['source']} 有译名 {'、'.join(lib_trs)}"
            if msg not in seen_msgs:
                seen_msgs.add(msg)
                conflicts.append(msg)
        if norm_key(r["translation"]) not in {norm_key(t) for t in lib_trs}:
            msg = (f"{r['file']}:{r['line']}  {r['source']} → 项目表「{r['translation']}」，"
                   f"库中「{lib_trs[0]}」")
            if msg not in seen_msgs:
                seen_msgs.add(msg)
                conflicts.append(msg)
    counts["conflict"] = len(conflicts)
    print(f"[2] 同项目库内同 source 不同译名（冲突）：{len(conflicts)} 条")
    for c in conflicts:
        print(f"  - {c}")

    # ②b 跨项目同名异译（供跨项目保持术语口径一致）
    cross_diffs: list[str] = []
    seen_cross: set[str] = set()
    for r in rows:
        k = loose_key(r["source"])
        others = [
            x for x in lib_any.get(k, [])
            if x["scope"] != scope and norm_key(x["translation"]) != norm_key(r["translation"])
        ]
        if not others or k in seen_cross:
            continue
        seen_cross.add(k)
        sample = "、".join(f"{x['scope']}→「{x['translation']}」" for x in others[:3])
        if len(others) > 3:
            sample += f" 等 {len(others)} 处"
        cross_diffs.append(
            f"{r['file']}:{r['line']}  {r['source']} → 本项目「{r['translation']}」，他项 {sample}"
        )
    print(f"[2b] 跨项目同名异译（供核对）：{len(cross_diffs)} 条")
    for cd in cross_diffs[:15]:
        print(f"  - {cd}")
    if len(cross_diffs) > 15:
        print(f"  …… 其余 {len(cross_diffs) - 15} 条略")

    # ③ 项目表内同 source 重复
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for r in rows:
        k = loose_key(r["source"])
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(r)
    dups = [(k, groups[k]) for k in order if len(groups[k]) > 1]
    counts["dup"] = len(dups)
    print(f"[3] 项目表内同 source 重复：{len(dups)} 组")
    for k, items in dups:
        trs = {norm_key(x["translation"]) for x in items}
        kind = "同源同译（纯重复行）" if len(trs) == 1 else "同源异译"
        locs = "；".join(f"{x['file']}:{x['line']}（{x['section']}，{x['status']}）" for x in items)
        print(f"  - {items[0]['source']}  ×{len(items)}  [{kind}]  {locs}")

    # ④ 预留节与已译节重叠
    def reserved(r: dict) -> bool:
        return any(h in (r["section"] or "") for h in RESERVED_HINTS) or r["status"] == "占位"

    res_groups: dict[str, list[dict]] = {}
    land_groups: dict[str, list[dict]] = {}
    for r in rows:
        (res_groups if reserved(r) else land_groups).setdefault(loose_key(r["source"]), []).append(r)
    overlaps = [k for k in res_groups if k in land_groups]
    counts["overlap"] = len(overlaps)
    print(f"[4] 预留节与已译节重叠：{len(overlaps)} 条")
    for k in overlaps:
        a = res_groups[k]
        b = land_groups[k]
        ra = "；".join(f"{x['file']}:{x['line']}（{x['section']}，{x['translation']}/{x['status']}）" for x in a)
        rb = "；".join(f"{x['file']}:{x['line']}（{x['section']}，{x['translation']}/{x['status']}）" for x in b)
        print(f"  - {a[0]['source']}\n      预留：{ra}\n      已译：{rb}")

    # ⑤ 状态不在五值内
    bad: list[dict] = []
    for r in rows:
        raw = (r.get("raw_status") or "").strip()
        if not raw or raw in STATUS_SET:
            continue
        m = re.fullmatch(r"(定|暂|待核|占位|不译)\s*[（(](.+?)[）)]", raw)
        if m:
            bad.append({"row": r, "suggest": f"改「{m.group(1)}」，加注信息写进备注"})
            continue
        if raw in STATUS_ALIASES:
            bad.append({"row": r, "suggest": f"改「{STATUS_ALIASES[raw]}」"})
            continue
        bad.append({"row": r, "suggest": "改成 定/暂/待核/占位/不译 之一"})
    counts["status"] = len(bad)
    print(f"[5] 状态不在五值内：{len(bad)} 条")
    for b in bad:
        r = b["row"]
        print(f"  - {r['file']}:{r['line']}  {r['source']}  原状态「{r['raw_status']}」：{b['suggest']}")

    total = sum(counts.values())
    print(f"[check] 合计 {total} 项待处理（①{counts['missing']} ②{counts['conflict']} "
          f"③{counts['dup']} ④{counts['overlap']} ⑤{counts['status']}）")
    if total:
        print("[check] 处理口径：①③④按项目骨架 §2.3「去重／合并重叠节」；②先定一名再回改全文；"
              "⑤统一五值：定/暂/待核/占位/不译，加注写进备注。")
    return 0


# ---------------------------------------------------------------- add

def cmd_add(args) -> int:
    db = Path(args.db) if args.db else DEFAULT_DB
    if not db.is_absolute():
        db = ROOT / db
    src = (args.src or "").strip()
    tgt = (args.tgt or "").strip()
    scope = (args.scope or "").strip()
    status = (args.status or "定").strip()
    note = (args.note or "").strip()
    if not src or not tgt or not scope:
        raise UserError("--src、--tgt、--scope 都不能为空")
    if status not in STATUS_SET:
        raise UserError(f"--status 必须是五值之一：{' / '.join(STATUS_SET)}（收到「{status}」）")

    if db.exists():
        rows = load_db(db)
    else:
        rows = []
        print(f"[add] 术语库不存在，将新建：{db}")

    k = loose_key(src)
    same = [r for r in rows if loose_key(r["source"]) == k and r["scope"] == scope]
    exact = [r for r in same if norm_key(r["translation"]) == norm_key(tgt)]
    if exact:
        r = exact[0]
        changed = False
        if r["status"] != status:
            r["status"] = status
            changed = True
        if note and r["note"] != note:
            r["note"] = note
            changed = True
        write_csv(db, rows)
        print(f"[add] 已存在：{src} → {tgt}（scope={scope}，状态={r['status']}）"
              f"{'，已更新状态/备注' if changed else '，未改动'}")
        return 0

    if same:
        others = "、".join(f"「{r['translation']}」" for r in same)
        print(f"[add] 注意：同 scope 同 source 已有其他译名 {others}；按约定保留并互标冲突")
        for r in same:
            marker = f"〔冲突：同 source 同 scope 另有译名「{tgt}」〕"
            if marker not in r["note"]:
                r["note"] = (r["note"] + "；" if r["note"] else "") + marker

    row = {"source": src, "translation": tgt, "scope": scope, "status": status,
           "note": note, "first_seen": TODAY}
    if same:
        row["note"] = (row["note"] + "；" if row["note"] else "") + \
            "〔冲突：同 source 同 scope 另有译名 " + "、".join(f"「{r['translation']}」" for r in same) + "〕"
    rows.append(row)
    rows.sort(key=lambda r: (r["scope"], r["source"].casefold(), r["translation"]))
    write_csv(db, rows)
    print(f"[add] 新增：{src} → {tgt}（scope={scope}，状态={status}）；库中现有 {len(rows)} 条")
    return 0


# ---------------------------------------------------------------- render

def md_cell(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ").strip()


def cmd_render(args) -> int:
    db = Path(args.db) if args.db else DEFAULT_DB
    if not db.is_absolute():
        db = ROOT / db
    lib = load_db(db)
    if args.project:
        project = resolve_project(args.project)
        project_name = project.name
        prefix = args.scope if args.scope else project_name
        command = f'py -3 tools/\termbank.py render --project "{args.project}"'
    else:
        if not args.scope:
            raise UserError("--project 与 --scope 至少给一个")
        project_name = "（按 scope 前缀）"
        prefix = args.scope
        command = f'py -3 tools/\termbank.py render --scope "{args.scope}"'
    if args.scope:
        command += f' --scope "{args.scope}"'
    rows = [r for r in lib if r["scope"].startswith(prefix)]
    if not rows:
        raise UserError(f"库里没有 scope 以「{prefix}」开头的条目；先 seed，或核对 --scope 前缀")
    rows.sort(key=lambda r: (r["scope"], r["source"].casefold(), r["translation"]))

    by_scope: dict[str, list[dict]] = {}
    for r in rows:
        by_scope.setdefault(r["scope"], []).append(r)

    out: list[str] = []
    out.append(f"# 术语表 · {project_name}（骨架 · 由 termbank.py render 生成）")
    out.append("")
    out.append(f"> 生成自 `{rel(db)}`；生成日期 {TODAY}；筛选 scope 前缀 `{prefix}`；共 {len(rows)} 条。")
    out.append("> 状态五值：定 / 暂 / 待核 / 占位 / 不译。**这是骨架，不是定稿**：逐条核对后并入项目正式术语表。")
    out.append(f"> 生成命令：`{command}`")
    for sc in sorted(by_scope):
        out.append("")
        out.append(f"## {sc}")
        out.append("")
        out.append("| 源 | 译 | 备注 | 状态 |")
        out.append("|---|---|---|---|")
        for r in by_scope[sc]:
            out.append(f"| {md_cell(r['source'])} | {md_cell(r['translation'])} | "
                       f"{md_cell(r['note'])} | {md_cell(r['status'])} |")
    text = "\n".join(out) + "\n"

    if args.out:
        dest = Path(args.out)
        if not dest.is_absolute():
            dest = ROOT / dest
        if dest.exists() and not args.force:
            raise UserError(f"目标已存在，不覆盖：{dest}\n  确实要覆盖请加 --force")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        print(f"[render] 写出 → {dest}（{len(rows)} 条）")
    else:
        print(text, end="")
        print(f"[render] 已输出到标准输出（{len(rows)} 条；要存文件加 --out <路径>，不覆盖已有文件）",
              file=sys.stderr)
    return 0


# ---------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="termbank.py",
        description="跨项目术语库：从 翻译\\<项目>\\术语表_*.md 抽取合并，并检查项目表。",
        epilog="例：py -3 tools/\termbank.py seed\n"
               "    py -3 tools/\termbank.py check --project \"翻译\\2026-01_example\"",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd", required=True, metavar="{seed,check,add,render}")

    s = sub.add_parser("seed", help="抽取所有项目术语表，合并去重，写 翻译\\_术语库\\terminology.csv")
    s.add_argument("--db", help="术语库路径（默认 翻译\\_术语库\\terminology.csv；自测可指到临时目录）")
    s.add_argument("--dry-run", action="store_true", help="只统计不写文件")
    s.set_defaults(func=cmd_seed)

    c = sub.add_parser("check", help="检查项目术语表：是否⊆库、重复行、重叠节、状态五值")
    c.add_argument("--project", required=True, help="项目目录，如 翻译\\2026-01_example")
    c.add_argument("--db", help="术语库路径（默认 翻译\\_术语库\\terminology.csv）")
    c.set_defaults(func=cmd_check)

    a = sub.add_parser("add", help="手工向术语库追加/更新一条")
    a.add_argument("--src", required=True, help="原文")
    a.add_argument("--tgt", required=True, help="译名")
    a.add_argument("--scope", required=True, help="所属书/作者/项目")
    a.add_argument("--status", default="定", help="状态：定/暂/待核/占位/不译（默认 定）")
    a.add_argument("--note", default="", help="备注（依据／语境／为什么不译成别的）")
    a.add_argument("--db", help="术语库路径（默认 翻译\\_术语库\\terminology.csv）")
    a.set_defaults(func=cmd_add)

    r = sub.add_parser("render", help="按 scope 从库里渲染项目术语表骨架（默认打到标准输出）")
    r.add_argument("--project", help="项目目录；默认用项目名作 scope 前缀")
    r.add_argument("--scope", help="scope 前缀（给了就按前缀筛，可跨项目）")
    r.add_argument("--out", help="写到文件（不覆盖已有文件，除非 --force）")
    r.add_argument("--force", action="store_true", help="允许覆盖 --out 指定的已有文件")
    r.add_argument("--db", help="术语库路径（默认 翻译\\_术语库\\terminology.csv）")
    r.set_defaults(func=cmd_render)
    return p


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except UserError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    except FileNotFoundError as e:
        print(f"错误：文件不存在：{e.filename or e}", file=sys.stderr)
        return 2
    except PermissionError as e:
        print(f"错误：没有权限写入：{e.filename or e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
