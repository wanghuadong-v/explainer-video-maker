#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""动效静态检查：场景数、EG 使用量、卡片依赖、禁用 API。

用法：
  python3 scripts/lint_motion.py --project video/<slug>
  python3 scripts/lint_motion.py --project .
"""

import argparse
import json
import re
import sys
from pathlib import Path

# 与模板 EG 的导出面对齐：十三形体 / 十五动作（见 references/形体语法.md）。
# highlight 是分镜层的"只做高亮"标注，模板无同名函数，但与这十五个动作同属合法 action。
SHAPES = ["token", "lane", "vessel", "gate", "node", "link", "field",
          "plane", "arc", "column", "beam", "ribbon", "lattice"]
VERBS = ["enter", "hold", "carry", "morph", "grow", "gateOpen", "exit", "count",
         "orbit", "flip", "unfold", "assemble", "shatter", "dissolve", "focus", "highlight"]
# P0 运镜：每镜头 <=1 次，且不进末拍
CAM_MOVES = ["push", "pull", "carry", "pan", "parallax", "whip"]
BANNED = [
    ("Math.random", r"Math\.random\s*\("),
    ("Date.now", r"Date\.now\s*\("),
    ("performance.now", r"performance\.now\s*\("),
    ("CSS transition", r"transition\s*:"),
    ("CSS @keyframes", r"@keyframes\s+"),
]
OPACITY_ONLY = r"\.style\.opacity\s*="
CARD = r"(?:mk\s*\(\s*'div'\s*,\s*')(?:fbox|sum|rc|kvrow)"  # 只统计明确建卡片的调用
ACCENT = re.compile(r"C\.(a1|a2|a3)\b")


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*[\s\S]*?\*/", "", text)
    text = re.sub(r"//[^\n]*", "", text)
    return text



def check_tree_spec(code: str):
    """判定树 spec 自检：节点存在、叶子有入边、分支标签不重复、route 走得通、回边不成自环。"""
    problems = []
    if "EG.treePlan" not in code:
        return problems, None
    m = re.search(r"var\s+spec\s*=\s*\{", code)
    if not m:
        return problems, None
    # 取 spec={...}; 的平衡括号片段
    start = m.end() - 1
    depth, end = 0, None
    for i in range(start, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end is None:
        return ["spec 大括号不闭合"], None
    body = code[start:end]

    gates = re.findall(r"\{\s*id\s*:\s*'([^']+)'\s*,\s*q\s*:", body)
    leaves = re.findall(r"\{\s*id\s*:\s*'([^']+)'\s*,\s*label\s*:", body)
    raw_edges = re.findall(
        r"\{\s*from\s*:\s*'([^']+)'\s*,\s*to\s*:\s*'([^']+)'\s*,\s*label\s*:\s*'([^']*)'([^}]*)\}",
        body)
    routes = re.findall(r"route\s*:\s*\[([^\]]*)\]", body)

    edges, backs = [], []
    for f, t, lab, rest in raw_edges:
        (backs if "back" in rest else edges).append((f, t, lab))

    ids = set(gates) | set(leaves)
    for f, t, lab in edges + backs:
        for k in (f, t):
            if k not in ids:
                problems.append(f"判定树边引用了不存在的节点：{k}")
    for f, t, lab in backs:
        if f == t:
            problems.append(f"回边 {f}->{t} 是自环，token 会死循环")
        if t in leaves:
            problems.append(f"回边 {f}->{t} 指向叶子，回边只能回到门")
    for leaf in leaves:
        if not any(t == leaf for _f, t, _l in edges):
            problems.append(f"叶子 {leaf} 没有入边，token 会无路可走")

    branch = {}
    for f, _t, lab in edges:
        branch.setdefault(f, []).append(lab)
    for g, labs in branch.items():
        if len(labs) != len(set(labs)):
            problems.append(f"门 {g} 的分支标签重复：{labs}")

    kids = {}
    for f, t, lab in edges:
        kids.setdefault(f, []).append((lab, t))
    for raw_route in routes:
        labels = re.findall(r"'([^']*)'", raw_route)
        cur = gates[0] if gates else None
        for lab in labels:
            nxt = None
            for l2, t2 in kids.get(cur, []):
                if l2 == lab:
                    nxt = t2
            if nxt is None:
                problems.append(f"route {labels} 在 {cur} 处走不通（没有标签 {lab}）")
                break
            cur = nxt

    indeg = {}
    for _f, t, _l in edges:
        indeg[t] = indeg.get(t, 0) + 1
    merged = {k: v for k, v in indeg.items() if v > 1}
    tips = ""
    if merged:
        tips = "；汇入点 " + "、".join(f"{k}×{v}" for k, v in merged.items())
    if backs:
        tips += "；回边 " + "、".join(f"{f}->{t}({lab})" for f, t, lab in backs)
    stats = (f"判定树 {len(gates)} 门 / {len(leaves)} 叶 / "
             f"{len(edges)} 前向边 / {len(backs)} 回边 / {len(routes)} 条输入" + tips)
    return problems, stats

def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def scene_bodies(code: str):
    """取出四套正文场景函数的函数体（按花括号配对），供按场景统计用色。"""
    out = {}
    for name in ("capacity", "decision", "tree", "growth"):
        m = re.search(r"function\s+" + name + r"\s*\(el\)\s*\{", code)
        if not m:
            continue
        start = m.end() - 1
        depth, end = 0, None
        for i in range(start, len(code)):
            if code[i] == "{":
                depth += 1
            elif code[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end is None:
            continue
        out[name] = code[start:end]
    return out


def check_accent_colors(code: str):
    """状态色纪律：每个正文场景「全不透明直接引用」的强调色 ≤2 种，且应走 stateColor。

    强调色一共就绿/蓝/橙三档。经 C2.alpha 压暗的用法（完成闪烁、回边虚线等）
    不算「亮起」；只统计全不透明直接写死的引用，超过 2 种说明该场景绿蓝橙一起亮，
    视觉焦点会散，给 WARN。
    """
    warnings = []
    for name, body in scene_bodies(code).items():
        # 去掉 C2.alpha(...) 里的压暗引用，只看全不透明的直接颜色
        dimmed = re.sub(r"C2\.alpha\s*\([^)]*\)", "", body)
        used = set(ACCENT.findall(dimmed))
        if len(used) > 2:
            warnings.append(f"场景 {name} 直接写死全部三种强调色（{sorted(used)}），"
                           f"应经 stateColor 按状态取色，避免绿蓝橙一起亮")
    return warnings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".", help="工程目录")
    args = ap.parse_args()
    root = Path(args.project).resolve()

    template = root / "index.template.html"
    html = template if template.exists() else root / "index.html"
    script = root / "script.json"
    problems = []
    warnings = []

    if not html.exists():
        print(f"FAIL 找不到 index.template.html / index.html：{root}")
        return 1
    raw = read_text(html)
    code = strip_comments(raw)

    # 1) 场景数 vs 段数
    calls = re.findall(r"addScene\s*\(", code)
    scene_count = len(calls) - (1 if "function addScene" in code else 0)
    scene_count = max(0, scene_count)
    seg_count = None
    if script.exists():
        try:
            data = json.loads(read_text(script))
            seg_count = len(data) if isinstance(data, list) else len(data.get("segments", []))
        except Exception as exc:
            problems.append(f"script.json 解析失败：{exc}")
    if seg_count is not None and scene_count != seg_count:
        problems.append(f"场景数 {scene_count} ≠ script.json 段数 {seg_count}")
    print(f"{'PASS' if seg_count is None or scene_count == seg_count else 'FAIL'}  场景数 {scene_count} / 段数 {seg_count}")

    # 2) 四套骨架
    for key in ("capacity", "tree", "growth"):
        ok = f"SCENES.{key}" in code
        print(f"{'PASS' if ok else 'WARN'}  SCENES.{key} {'存在' if ok else '缺失（若模板被重写需确认有等价的形体骨架）'}")
        if not ok:
            warnings.append(f"缺少 SCENES.{key}")

    # 3) EG 使用量
    eg_calls = len(re.findall(r"EG\.\w+\s*\(", code))
    used_shapes = {s for s in SHAPES if re.search(rf"EG\.{s}\s*\(", code)}
    used_verbs = {v for v in VERBS if re.search(rf"EG\.{v}\s*\(", code)}
    print(f"INFO  EG 调用 {eg_calls} 次；形体 {len(used_shapes)}/{len(SHAPES)}；动作 {len(used_verbs)}/{len(VERBS)}")
    # P0 运镜：只统计 CAM2 的实例化，运镜必须由 t 解析式算出，不能存状态
    cam_calls = len(re.findall(r"CAM2\.\w+\s*\(", code))
    if cam_calls:
        print(f"INFO  CAM2 运镜引用 {cam_calls} 次（每镜头 <=1 次，运镜不进末拍）")
    if eg_calls < 12:
        warnings.append("EG 调用偏少，正文可能仍在用卡片淡入")
    if len(used_shapes) < 3:
        warnings.append("使用的形体不足 3 种，可能只覆盖单一场面")
    # 只对基线六形体提示：P1 扩展形体本就是按讲稿需要才用，全片不用是常态
    missing = [s for s in SHAPES[:6] if s not in used_shapes]
    if missing:
        warnings.append("未使用基线形体：" + "、".join(missing))

    # 3b) 判定树 spec
    tree_problems, tree_stats = check_tree_spec(code)
    if tree_stats:
        print(f"{'PASS' if not tree_problems else 'FAIL'}  {tree_stats}")
        problems.extend(tree_problems)

    # 3c) 同场景强调色（状态色纪律）
    accent_warns = check_accent_colors(code)
    for w in accent_warns:
        warnings.append(w)
    print(f"{'PASS' if not accent_warns else 'WARN'}  同场景强调色（直接写死 ≤2 种）")

    # 4) 卡片依赖（只统计明确的 mk 调用，不把知识一览的 kvrow 当问题）
    card_calls = len(re.findall(CARD, code))
    print(f"INFO  显式卡片调用 {card_calls} 次（知识页 kvrow 也会计入，人工确认是否正文）")
    if card_calls > 16:
        warnings.append("卡片调用偏多，确认正文是否被卡片铺满")

    # 5) 禁用 API / 确定性
    for label, pattern in BANNED:
        hits = len(re.findall(pattern, code))
        status = "PASS" if hits == 0 else "FAIL"
        print(f"{status}  {label} 出现 {hits} 次")
        if hits:
            problems.append(f"{label} 出现 {hits} 次（确定性红线）")

    # 6) 画布性能提示
    shadow = len(re.findall(r"shadowBlur", code))
    if shadow:
        warnings.append(f"shadowBlur 出现 {shadow} 次，逐帧渲染会变慢")

    # 7) 主题开关
    m = re.search(r"style\s*:\s*'(a|b|c)'", code)
    if m:
        print(f"INFO  CONFIG.style = {m.group(1)}")
    else:
        warnings.append("未找到 CONFIG.style，确认主题开关是否被移除")

    # 8) 透明度依赖
    opacity = len(re.findall(OPACITY_ONLY, code))
    print(f"INFO  .style.opacity 赋值 {opacity} 次（片头/知识/片尾正常，正文应配合位移或形体动作）")

    print("---")
    for w in warnings:
        print(f"WARN  {w}")
    for p in problems:
        print(f"FAIL  {p}")
    if problems:
        print("结果：FAIL")
        return 1
    print("结果：PASS" if not warnings else "结果：PASS（有 WARN，逐条确认）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
