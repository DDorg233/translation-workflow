#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""finish_project.py —— 翻译项目一键收尾检查与同步

一条命令串联：
  1. transqa.py 确定性质检（支持透传 --source）
  2. termbank.py check（项目术语体检 + 跨项目同名异译提示）
  3. 检查 翻译\\README.md 是否已登记本项目（未登记则给出可直接粘贴的行）
  4. --sync：若 transqa 零 ERROR，自动跑 termbank.py seed 同步跨项目术语库
  5. 输出 翻译\\.git 未提交摘要（仅提醒，不自动 commit）

用法：
  py -3 tools/\finish_project.py --project "翻译\\2026-12_XX"
  py -3 tools/\finish_project.py --project "翻译\\2026-12_XX" --sync
  py -3 tools/\finish_project.py --project "翻译\\2026-12_XX" --source "原文目录" --sync
"""
from __future__ import annotations

import argparse
import datetime as _dt
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
import os
TOOLS = ROOT / "tools"
TRANS_DIR = Path(os.environ.get("TRANSLATION_PROJECTS_DIR", ROOT / "projects"))
TRANS_README = TRANS_DIR / "README.md"


def resolve_project(arg: str) -> Path:
    p = Path(arg)
    candidates = [p] if p.is_absolute() else [ROOT / p, TRANS_DIR / p]
    for c in candidates:
        if c.is_dir():
            return c.resolve()
    raise SystemExit(f"[错误] 找不到项目目录：{arg}")


def run_step(title: str, cmd: list[str], cwd: Path = ROOT) -> int:
    print(f"\n=== {title} ===", flush=True)
    res = subprocess.run(cmd, cwd=str(cwd))
    return res.returncode


def check_readme_entry(proj: Path) -> None:
    print("\n=== 3. 顶层登记检查（翻译\\README.md） ===")
    if not TRANS_README.is_file():
        print("  [跳过] 找不到 翻译\\README.md")
        return
    text = TRANS_README.read_text(encoding="utf-8", errors="replace")
    if proj.name in text:
        print(f"  [已登记] 翻译\\README.md 已包含 `{proj.name}`")
    else:
        today = _dt.date.today().isoformat()
        print(f"  [未登记] 可直接追加到 翻译\\README.md「项目登记」表：")
        print(f"  | `{proj.name}\\` | <一句话概括：档位＋体量＋主要产物> | {today} |")


def check_git_status() -> None:
    print("\n=== 5. Git 状态提醒（仅查看，不自动提交） ===")
    if not (TRANS_DIR / ".git").exists():
        print("  [跳过] 翻译\\.git 不存在")
        return
    res = subprocess.run(
        ["git", "-C", str(TRANS_DIR), "status", "-s"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
    if not lines:
        print("  [干净] 翻译\\.git 工作区无未提交变更")
        return
    print(f"  [未提交] 翻译\\.git 有 {len(lines)} 项待提交（大项目定稿时顺手 commit 即可）：")
    for ln in lines[:10]:
        print("   ", ln)
    if len(lines) > 10:
        print(f"    …… 其余 {len(lines) - 10} 项略")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="翻译项目一键收尾检查与术语库同步")
    ap.add_argument("--project", required=True, help="项目目录，如 翻译\\2026-12_XX")
    ap.add_argument("--source", action="append", metavar="PATH",
                    help="透传给 transqa.py 的原文文件或目录")
    ap.add_argument("--source-exclude", default=None, metavar="REGEX",
                    help="透传给 transqa.py 的 --source-exclude")
    ap.add_argument("--sync", action="store_true",
                    help="若 transqa 无 ERROR，自动跑 termbank.py seed 同步术语库")
    args = ap.parse_args(argv)

    proj = resolve_project(args.project)
    py = sys.executable

    qa_cmd = [py, str(TOOLS / "transqa.py"), "--project", str(proj)]
    for s in args.source or []:
        qa_cmd += ["--source", s]
    if args.source_exclude is not None:
        qa_cmd += ["--source-exclude", args.source_exclude]
    qa_rc = run_step("1. transqa 质检", qa_cmd)

    has_terms = any(proj.glob("术语表_*.md")) or any(proj.rglob("术语表_*.md"))
    if has_terms:
        run_step("2. termbank 术语检查（含跨项目异译提示）",
                 [py, str(TOOLS / "termbank.py"), "check", "--project", str(proj)])
    else:
        print("\n=== 2. termbank 术语检查 ===\n  [跳过] 本项目无 术语表_*.md")

    check_readme_entry(proj)

    if args.sync:
        if qa_rc != 0:
            print("\n=== 4. 术语库同步（已拦截） ===")
            print(f"  [拦截] transqa 返回退出码 {qa_rc}（存在 ERROR），请先修复后再跑 --sync")
        else:
            run_step("4. termbank seed 同步跨项目术语库",
                     [py, str(TOOLS / "termbank.py"), "seed"])
    else:
        print("\n=== 4. 术语库同步 ===\n  [未启用] 如需把本项目术语写入全局术语库，请加 --sync")

    check_git_status()
    return qa_rc


if __name__ == "__main__":
    raise SystemExit(main())
