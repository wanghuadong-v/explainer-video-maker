# -*- coding: utf-8 -*-
"""检查「知识一览」静默页的条目文字是否守约束。

用法：
    py lint_knowledge.py --project <工程目录>

读的是 index.template.html 里知识一览场景的 rows（形如 {k:'标签', s:'一句话'}）。
FAIL 返回 1，WARN 只提示、返回 0。
"""
import argparse
import re
import sys
from pathlib import Path

COLLOQUIAL = ["你看", "咱们", "顺手", "加一加", "就完事", "反正", "说白了", "搞一下", "搞定"]
VAGUE = ["大概", "可能", "应该", "或许", "差不多", "差不多吧", "大幅提升", "明显提升"]

ROW_RE = re.compile(r"\{\s*k\s*:\s*['\"]([^'\"]*)['\"]\s*,\s*s\s*:\s*['\"]([^'\"]*)['\"]\s*\}")


def extract(html: str):
    """取知识一览场景里的 rows。先按场景注释切片，切不到就全文找。"""
    m = re.search(r"知识一览.*?addScene", html, re.S)
    body = html[m.start():] if m else html
    end = body.find("场景 5")
    if end > 0:
        body = body[:end]
    return ROW_RE.findall(body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    a = ap.parse_args()
    project = Path(a.project).resolve()
    tpl = project / "index.template.html"
    if not tpl.exists():
        raise SystemExit(f"找不到模板：{tpl}")
    rows = extract(tpl.read_text(encoding="utf-8"))
    if not rows:
        print("FAIL  模板里没找到知识一览的条目（形如 {k:'标签', s:'一句话'}）")
        return 1

    fails, warns = [], []
    n = len(rows)
    if not 5 <= n <= 7:
        fails.append(f"条数 {n} 不在 5–7 条范围内")

    seen = {}
    for i, (k, s) in enumerate(rows, 1):
        label = k.strip()
        text = s.strip()
        if not 2 <= len(label) <= 4:
            fails.append(f"第 {i} 条标签「{label}」不是 2–4 字")
        if label in seen:
            fails.append(f"第 {i} 条标签「{label}」与第 {seen[label]} 条重复")
        seen[label] = i

        if len(text) < 10 or len(text) > 46:
            fails.append(f"第 {i} 条 {len(text)} 字，超出可读区间（10–46）")
        elif len(text) < 20 or len(text) > 40:
            warns.append(f"第 {i} 条 {len(text)} 字，不在建议的 20–40 字")
        if not text.endswith(("。", "；")):
            warns.append(f"第 {i} 条没有以句号收尾")

        for w in COLLOQUIAL:
            if w in text:
                fails.append(f"第 {i} 条含口语词「{w}」（应为书面语）")
        for w in VAGUE:
            if w in text:
                warns.append(f"第 {i} 条含模糊词「{w}」，请改成可核对的表述")
        if not re.search(r"[0-9A-Za-z〇零一二三四五六七八九十百千万亿]", text):
            warns.append(f"第 {i} 条没有数字或方法名，确认是否为定性表述")

    print(f"条目 {n} 条：" + " / ".join(f"{k}" for k, _ in rows))
    for w in warns:
        print("WARN  " + w)
    for f in fails:
        print("FAIL  " + f)
    if fails:
        print(f"NOT READY：{len(fails)} 项不合格")
        return 1
    print("ALL PASS" + (f"（{len(warns)} 条 WARN 可接受）" if warns else ""))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
