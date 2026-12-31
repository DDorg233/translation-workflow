#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新建翻译项目骨架（支持轻量轨 light 与重型轨 full）。

用法：
  py -3 tools/\new_project.py --name "2026-12_XX" --title "XX"                # 默认轻量轨（3 文件）
  py -3 tools/\new_project.py --name "2026-12_XX" --title "XX" --track full   # 重型轨（含对照与 README）
  py -3 tools/\new_project.py --name ... --title ... --type 选译 --dry-run

轻量轨（默认，单篇/自读/博客自译）：术语表_<name>.md / 译文_<name>_<date>.md / 笔记_<name>_<date>.md
重型轨（整书/论文/发表/学术引用）：额外建 对照_<name>.md / README.md
"""
from __future__ import annotations

import argparse
import datetime as _dt
import re
import sys
from pathlib import Path

# 本机控制台默认 GBK；脚本统一按 UTF-8 输出，避免终端管道中文乱码
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
import os
TRANSLATION = Path(os.environ.get("TRANSLATION_PROJECTS_DIR", ROOT / "projects"))
TEMPLATES = ROOT / "templates"

LIGHT_TEMPLATES = {
    "术语表_模板.md": "术语表_{name}.md",
    "译文_模板.md": "译文_{name}_{date}.md",
    "笔记_模板.md": "笔记_{name}_{date}.md",
}
FULL_EXTRA_TEMPLATES = {
    "对照_模板.md": "对照_{name}.md",
    "README_模板.md": "README.md",
}

TYPE_HINTS = {
    "单篇": ["1. 填术语表（单表即可，状态只标「待核/暂」；可先用 termbank.py render 查跨项目旧译）",
            "2. 初稿与审校分开；普通自读可不建对照与 README",
            "3. 收尾跑 `py -3 tools/\finish_project.py --project 翻译\\{name}`"],
    "选译": ["1. 先写选目表（书｜选段｜理由｜状态）与落选/未译理由",
            "2. 每个选段一组 译文_/对照_，术语表共用一份",
            "3. 收尾跑 `py -3 tools/\finish_project.py --project 翻译\\{name} --sync`"],
    "多篇": ["1. 每篇一个 译文_，建 `索引_<主题>.md` 登记篇目/字数/注数/状态",
            "2. 术语表跨篇共用，收尾抽查漂移",
            "3. 全部译完后通读终校，跑 `finish_project.py --project 翻译\\{name} --sync`"],
    "全书": ["1. `parts\\` 分章译，组装后出 `全译`；笔记里维护章节滚动摘要",
            "2. 源件与抽取件放 `_sources\\`，脚本放 `_tools\\`",
            "3. 收尾跑 `finish_project.py --project 翻译\\{name} --source <原文目录> --sync`"],
    "网页": ["1. 抓取记录（正文页/字数/可见性）写进笔记；原件落 `_sources\\`",
            "2. 发表版走 publish-format.md",
            "3. 收尾跑 `py -3 tools/\finish_project.py --project 翻译\\{name}`"],
}


def render(text: str, name: str, title: str, date: str) -> str:
    return (text.replace("{{TOPIC}}", name)
                .replace("{{TITLE}}", title)
                .replace("{{DATE}}", date))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="新建翻译项目骨架")
    ap.add_argument("--name", required=True, help="项目名，如 2026-11_XX（不要带路径分隔符）")
    ap.add_argument("--title", default="", help="原文标题/主题，填模板里的 {{TITLE}}")
    ap.add_argument("--type", default="单篇", choices=sorted(TYPE_HINTS), help="项目类型，影响提示与默认轨道")
    ap.add_argument("--track", choices=("light", "full"), default=None,
                    help="骨架轨道：light=3文件（默认用于单篇/网页），full=5文件含对照与README（默认用于选译/多篇/全书）")
    ap.add_argument("--date", default=_dt.date.today().isoformat(), help="日期 YYYY-MM-DD")
    ap.add_argument("--dry-run", action="store_true", help="只打印将创建的文件")
    args = ap.parse_args(argv)

    name = args.name.strip()
    if not name or re.search(r'[\\/:*?"<>|]', name):
        print("[错误] --name 不能为空，也不能含路径分隔符或 Windows 非法字符", file=sys.stderr)
        return 2
    if not TEMPLATES.is_dir():
        print(f"[错误] 模板目录不存在：{TEMPLATES}", file=sys.stderr)
        return 2

    title = args.title.strip() or name
    target = TRANSLATION / name
    if target.exists():
        print(f"[错误] 项目目录已存在，未覆盖：{target}", file=sys.stderr)
        return 2

    track = args.track or ("full" if args.type in ("选译", "多篇", "全书") else "light")
    tpl_map = dict(LIGHT_TEMPLATES)
    if track == "full":
        tpl_map.update(FULL_EXTRA_TEMPLATES)

    planned: list[tuple[Path, Path]] = []
    for tpl_name, out_pat in tpl_map.items():
        src = TEMPLATES / tpl_name
        if not src.is_file():
            print(f"[错误] 缺少模板：{src}", file=sys.stderr)
            return 2
        out_name = out_pat.format(name=name, date=args.date)
        planned.append((src, target / out_name))

    if args.dry_run:
        print(f"[dry-run] 将创建 {target}")
        for _, dst in planned:
            print(f"  {dst.relative_to(TRANSLATION)}")
        return 0

    target.mkdir(parents=True)
    for src, dst in planned:
        text = render(src.read_text(encoding="utf-8"), name, title, args.date)
        dst.write_text(text, encoding="utf-8")
        print(f"[创建] {dst.relative_to(TRANSLATION)}")

    print(f"\n[完成] 项目骨架（{track} 轨）：{target}")
    print("下一步：")
    for line in TYPE_HINTS.get(args.type, []):
        print("  " + line.format(name=name))
    print("参考：skills/translation/references/project-layout.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
