# -*- coding: utf-8 -*-
"""构图诊断：不判断「合不合规」，只量「画面实际怎么排的」。

plan_lint.py 管的是硬伤（出画、重叠、压字幕、字号、cue 越界）。
它检查不出来的，是这些构图层面的问题：

    半屏空着       元素都合格，但全挤在右半边
    重心失衡       左边一块巨物，右边一串小方块
    死元素         从没被任何动作点到，永远停在初始状态
    尺寸霸权       单个元素吃掉近半版面，真正的主角被压小
    兄弟不齐       同一 shape 的兄弟尺寸差 30% 以上
    灰度语义       元素停在 idle（灰），但旁白讲到这里时它应当已完成

用法：
    py compose_review.py --project <工程目录> [--json] [--min-fill 12]

读取 分镜.json + timeline.json，按场景输出度量值，最后给一句总评。
退出码：没有「严重」问题返回 0，有一项及以上返回 1。
"""
import argparse
import json
import sys
from pathlib import Path

MAIN_W, MAIN_H = 1920, 848          # 主区（页面去掉顶栏与字幕区）
GRID_X, GRID_Y = 48, 24             # 占用率采样网格；误差约 0.1%

# 阈值：偏保守，只报「明显不对」，避免变成又一套绑人的规则
FILL_MIN = 12.0                     # 占用率低于此值 → 画面太空（百分比）
QUAD_MIN = 4.0                      # 单象限低于此值 → 该象限基本空
COM_X_MAX = 260                     # 重心横向偏移上限（像素）
COM_Y_MAX = 120                     # 重心纵向偏移上限（像素）
DOMINANCE_MAX = 45.0                # 最大元素占全部元素面积的百分比上限
SIBLING_SPREAD = 30.0               # 同形兄弟尺寸差异上限（百分比）
# 灰度语义只对「带文字的实体元素」有意义：连线和轨道（link/lane/beam/arc）没有
# 状态可言，纯文本块也常常整段保持同一种颜色。把它们算进来会全是假阳性。
STATE_SHAPES = ("token", "node", "gate", "vessel", "column", "plane", "chip", "card")


def load(path: Path):
    # utf-8-sig：Windows 编辑器常写 BOM，纯 utf-8 会抛 JSONDecodeError
    return json.loads(path.read_text(encoding="utf-8-sig"))


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def rect(e):
    x, y = num(e.get("x")), num(e.get("y"))
    w, h = num(e.get("w")), num(e.get("h"))
    return {"l": x, "t": y, "r": x + w, "b": y + h, "w": w, "h": h}


def area(r):
    return max(0.0, r["w"]) * max(0.0, r["h"])


def coverage(rects, box):
    """网格采样：返回 rects 合起来盖住 box 的百分比（重叠只算一次）。"""
    if not rects:
        return 0.0
    cw, ch = (box["r"] - box["l"]) / GRID_X, (box["b"] - box["t"]) / GRID_Y
    hit = 0
    for i in range(GRID_X):
        cx = box["l"] + (i + 0.5) * cw
        for j in range(GRID_Y):
            cy = box["t"] + (j + 0.5) * ch
            for r in rects:
                if r["l"] <= cx <= r["r"] and r["t"] <= cy <= r["b"]:
                    hit += 1
                    break
    return 100.0 * hit / (GRID_X * GRID_Y)


def center_of_mass(rects):
    """面积加权重心；没有元素时返回画面中心。"""
    total = sum(area(r) for r in rects)
    if total <= 0:
        return MAIN_W / 2, MAIN_H / 2
    cx = sum(area(r) * (r["l"] + r["r"]) / 2 for r in rects) / total
    cy = sum(area(r) * (r["t"] + r["b"]) / 2 for r in rects) / total
    return cx, cy


def quadrants(rects):
    """四象限占用率，顺序：左上 / 右上 / 左下 / 右下。"""
    half_w, half_h = MAIN_W / 2, MAIN_H / 2
    boxes = [
        {"l": 0, "t": 0, "r": half_w, "b": half_h},
        {"l": half_w, "t": 0, "r": MAIN_W, "b": half_h},
        {"l": 0, "t": half_h, "r": half_w, "b": MAIN_H},
        {"l": half_w, "t": half_h, "r": MAIN_W, "b": MAIN_H},
    ]
    return [coverage(rects, b) for b in boxes]


def review_scene(sc, seg, tl_seg):
    """量一个场景，返回 (度量字典, 问题列表)。问题 = [(严重度, 文案)]"""
    elements = [e for e in (sc.get("elements") or []) if e.get("w") and e.get("h")]
    beats = sc.get("beats") or []
    title = sc.get("title") or sc.get("goal") or ""
    tag = f"第{seg + 1}段「{title}」"
    issues = []

    if not elements:
        return {"seg": seg, "title": title, "note": "没有元素"}, issues

    rects = [rect(e) for e in elements]
    main = {"l": 0, "t": 0, "r": MAIN_W, "b": MAIN_H}

    fill = coverage(rects, main)
    com_x, com_y = center_of_mass(rects)
    quads = quadrants(rects)
    areas = [area(r) for r in rects]
    total_area = sum(areas) or 1.0
    biggest_idx = max(range(len(rects)), key=lambda i: areas[i])
    dominance = 100.0 * areas[biggest_idx] / total_area

    # 死元素：既没有动作点它、也不在 carry 里，那它永远不会出现在画面上。
    # carry 是「上一段延续下来、本段继续在场」的上下文元素：一条贯穿全片的轴、
    # 地图上始终亮着的区域，本来就该常驻而不必每段重新入场一次。
    targeted = {b.get("target") for b in beats if b.get("target")}
    carried = set(sc.get("carry") or [])
    dead = [e.get("name") for e in elements
            if e.get("name") not in targeted and e.get("name") not in carried]

    # 停滞元素：被点到过，但最后一个动作之后仍停在 idle（灰）状态
    last_state = {}
    for b in beats:
        if b.get("target"):
            last_state[b["target"]] = b.get("action")
    grey_stuck = [e.get("name") for e in elements
                  if e.get("name") in targeted
                  and str(e.get("state") or "") == "idle"
                  and e.get("shape") in STATE_SHAPES
                  and str(e.get("text") or "").strip()
                  and last_state.get(e.get("name")) == "hold"]

    # 同形兄弟尺寸不齐
    by_shape = {}
    for e, r in zip(elements, rects):
        by_shape.setdefault(e.get("shape"), []).append((e.get("name"), r))
    sibling_notes = []
    for sh, group in by_shape.items():
        if sh in (None, "link", "lane", "text", "label", "chip") or len(group) < 3:
            continue
        ws = [r["w"] for _, r in group]
        hs = [r["h"] for _, r in group]
        if not ws or max(ws) == 0 or max(hs) == 0:
            continue
        spread_w = 100.0 * (max(ws) - min(ws)) / max(ws)
        spread_h = 100.0 * (max(hs) - min(hs)) / max(hs)
        if spread_w > SIBLING_SPREAD or spread_h > SIBLING_SPREAD:
            nums = "、".join(f"{n}({r['w']:.0f}×{r['h']:.0f})" for n, r in group)
            sibling_notes.append((sh, nums, spread_w, spread_h))

    # ---- 判定 ----
    if fill < FILL_MIN:
        issues.append(("严重", f"{tag} 画面占用率只有 {fill:.1f}%，主区大面积空着"))
    elif fill < FILL_MIN * 1.6:
        issues.append(("提示", f"{tag} 画面占用率 {fill:.1f}%，偏空"))

    off_x, off_y = com_x - MAIN_W / 2, com_y - MAIN_H / 2
    if abs(off_x) > COM_X_MAX:
        side = "右" if off_x > 0 else "左"
        issues.append(("严重", f"{tag} 重心偏{side} {abs(off_x):.0f}px（重心 x={com_x:.0f}，中心 {MAIN_W // 2}）"))
    elif abs(off_x) > COM_X_MAX * 0.6:
        issues.append(("提示", f"{tag} 重心略偏{'右' if off_x > 0 else '左'} {abs(off_x):.0f}px"))
    if abs(off_y) > COM_Y_MAX:
        side = "下" if off_y > 0 else "上"
        issues.append(("提示", f"{tag} 重心偏{side} {abs(off_y):.0f}px"))

    empty_quads = [(i, q) for i, q in enumerate(quads) if q < QUAD_MIN]
    if len(empty_quads) >= 2:
        names = ["左上", "右上", "左下", "右下"]
        issues.append(("严重", f"{tag} 有 {len(empty_quads)} 个象限几乎全空（"
                              f"{'、'.join(f'{names[i]} {q:.1f}%' for i, q in empty_quads)}）"))

    if dominance > DOMINANCE_MAX:
        big = elements[biggest_idx]
        issues.append(("提示", f"{tag} 「{big.get('name')}」占了元素总面积的 {dominance:.0f}%"
                              f"（{rects[biggest_idx]['w']:.0f}×{rects[biggest_idx]['h']:.0f}，文字仅 "
                              f"{len(str(big.get('text') or ''))} 字），版面权重压过其他元素"))

    for name in dead:
        issues.append(("严重", f"{tag} 「{name}」从没被任何动作点到，会一直停在初始状态"))

    for name in grey_stuck:
        issues.append(("提示", f"{tag} 「{name}」最后一个动作是 hold，停在灰色（idle）；"
                              f"若旁白此时说它已完成，颜色方向是反的"))

    for sh, nums, sw, sh_ in sibling_notes:
        issues.append(("提示", f"{tag} 同形体「{sh}」的兄弟尺寸不齐：{nums}"
                              f"（宽差 {sw:.0f}%，高差 {sh_:.0f}%）"))

    metrics = {
        "seg": seg, "title": title,
        "fill": round(fill, 1),
        "com": [round(com_x, 0), round(com_y, 0)],
        "offset": [round(off_x, 0), round(off_y, 0)],
        "quads": [round(q, 1) for q in quads],
        "dominance": round(dominance, 1),
        "biggest": elements[biggest_idx].get("name"),
        "dead": dead,
        "grey_stuck": grey_stuck,
        "elements": len(elements),
    }
    return metrics, issues


def main():
    global FILL_MIN
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--json", action="store_true", help="只输出 JSON，便于脚本消费")
    ap.add_argument("--min-fill", type=float, default=None, help="占用率下限，百分比（默认 %d）" % FILL_MIN)
    ap.add_argument("--lenient", action="store_true", help="所有「严重」降级为「提示」，退出码恒为 0")
    a = ap.parse_args()

    if a.min_fill is not None:
        FILL_MIN = a.min_fill

    project = Path(a.project).resolve()
    plan_path = project / "分镜.json"
    if not plan_path.exists():
        raise SystemExit("缺少 分镜.json：先写分镜表，再跑构图诊断")
    plan = load(plan_path)
    scenes = [s for s in (plan.get("scenes") or []) if isinstance(s.get("seg"), int)]

    all_rows, all_issues = [], []
    for sc in sorted(scenes, key=lambda s: s["seg"]):
        m, iss = review_scene(sc, sc["seg"], None)
        all_rows.append(m)
        all_issues += iss

    if a.json:
        print(json.dumps({"scenes": all_rows,
                          "issues": [{"sev": s, "msg": t} for s, t in all_issues]},
                         ensure_ascii=False, indent=2))
        # 机器消费时也要能当闸门用：有「严重」仍然返回 1，--lenient 除外
        return 1 if (any(s == "严重" for s, _ in all_issues) and not a.lenient) else 0

    print("构图诊断（度量画面实际怎么排的，不判断合规）\n")
    print(f"{'段':<4}{'标题':<14}{'占用率':>8}{'重心偏移':>12}{'象限(左上/右上/左下/右下)':>30}{'最大占比':>10}")
    for r in all_rows:
        print(f"{r['seg'] + 1:<4}{r['title'][:12]:<14}{r['fill']:>7.1f}%"
              f"{r['offset'][0]:>+8.0f},{r['offset'][1]:>+5.0f}"
              f"{'  '.join(f'{q:>5.1f}%' for q in r['quads']):>30}"
              f"{r['dominance']:>9.0f}%")

    sev = [t for s, t in all_issues if s == "严重" and not a.lenient]
    soft = [t for s, t in all_issues if s == "提示" or (s == "严重" and a.lenient)]
    if sev or soft:
        print()
    for t in sev:
        print(f"严重  {t}")
    for t in soft:
        print(f"提示  {t}")

    if sev:
        print(f"\n{len(sev)} 项构图问题，改分镜或改版式后重跑")
        return 1
    print("\n构图未发现明显问题" + (f"（{len(soft)} 条提示，可逐条看）" if soft else ""))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
