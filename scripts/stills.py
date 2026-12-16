# -*- coding: utf-8 -*-
"""静态帧抽查 + 接触表：把成片按镜头抽成静帧，拼成一张大图整体看。

为什么需要它：
    probe_page 检查的是「元素有没有出界/重叠/压字幕」，但它查不出
    「这一镜其实像张幻灯片」「中间大段是空的」——这些只有把帧并排看才能发现。
    anything2explainer 的做法是每镜抽 6 张静帧拼接触表，本脚本照做。

判据（都相对，不用绝对阈值）：
    空场    单帧有效内容占比远低于本镜中位数（多半是过渡帧，或真的没人画东西）
    幻灯片  本镜内「连续几乎不变的时长」超过 --static-max 秒
            片头卡 3 秒静止是正常的，24 秒长镜后 20 秒静止才是问题；
            所以按"最长静止时长"判，而不是逐对比较。

用法：
    py stills.py --project <工程目录> [--per-scene 6]

产出：
    out/stills/            每个镜头单独的静帧
    out/stills/接触表.png   全部镜头拼成一张，用于整体扫一眼
    out/stills/index.json  每张静帧的来源（场景、时刻、帧号、指标）
"""
import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

VIEWPORT = {"width": 1920, "height": 1080}
BG_CUT = 42        # 亮度高于此值视为"有内容"，深色风格背景约 15–25
MOTION_CUT = 8     # 灰度差高于此值视为"该像素变了"


CROSS = 0.45   # 与模板 RHYTHM.cross 一致；段尾这段画面在交叉淡化，不能当风格样本


def scene_windows(tl):
    segs = tl["segments"]
    total = float(tl["total"])
    wins = []
    for i, s in enumerate(segs):
        a = 0.0 if i == 0 else float(s["start"]) - 0.5
        b = total if i == len(segs) - 1 else float(segs[i + 1]["start"]) - 0.5 + CROSS
        wins.append({"i": i, "a": a, "b": max(a, b), "id": s.get("id") or f"seg{i+1}"})
    return wins


def pick_times(a, b, n):
    """镜头内均匀取样，避开首尾过渡区：过渡区里上一镜正在淡出、本镜还没画完，
       拿去判"空场"会全是误报。"""
    pad = min(max(CROSS + 0.25, (b - a) * 0.06), (b - a) * 0.25)
    lo, hi = a + pad, b - pad
    if hi <= lo:
        lo, hi = a, b
    if n == 1:
        return [(lo + hi) / 2]
    return [lo + (hi - lo) * k / (n - 1) for k in range(n)]


def gray(path, w, h):
    from PIL import Image
    return Image.open(path).convert("L").resize((w, h))


def ink_ratio(path, w=480):
    im = gray(path, w, w * 9 // 16)
    px = im.tobytes()
    return sum(1 for v in px if v > BG_CUT) / len(px)


def motion_ratio(A, B):
    """内容区里发生明显变化的像素比例。只看有内容的区域，
       避免 95% 的深色背景把差异稀释成噪声。"""
    pa, pb = A.tobytes(), B.tobytes()
    mask = [1 if (x > BG_CUT or y > BG_CUT) else 0 for x, y in zip(pa, pb)]
    n = sum(mask)
    if n == 0:
        return 0.0
    da, db = pa, pb
    changed = sum(1 for k, mk in enumerate(mask) if mk and abs(da[k] - db[k]) > MOTION_CUT)
    return changed / n


def contact_sheet(shots, dst, cols, tile_w):
    from PIL import Image, ImageDraw
    ims = [Image.open(s["path"]).convert("RGB") for s in shots]
    tile_h = int(tile_w * 9 / 16)
    ims = [im.resize((tile_w, tile_h)) for im in ims]
    rows = (len(ims) + cols - 1) // cols
    pad, label_h = 8, 26
    W = cols * tile_w + (cols + 1) * pad
    H = rows * (tile_h + label_h) + (rows + 1) * pad
    sheet = Image.new("RGB", (W, H), (18, 20, 24))
    dr = ImageDraw.Draw(sheet)
    for k, (im, s) in enumerate(zip(ims, shots)):
        r, c = divmod(k, cols)
        x = pad + c * (tile_w + pad)
        y = pad + r * (tile_h + label_h + pad)
        sheet.paste(im, (x, y))
        dr.text((x + 2, y + tile_h + 4), s["label"], fill=(190, 196, 204))
    sheet.save(dst)
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--per-scene", type=int, default=6)
    ap.add_argument("--width", type=int, default=480, help="接触表每格宽度")
    ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--ink-floor", type=float, default=0.005,
                    help="整镜内最满的一帧内容占比仍低于此值，判该镜几乎没画东西")
    ap.add_argument("--static-max", type=float, default=6.0,
                    help="镜内连续几乎不变的时长超过此秒数，判疑似幻灯片")
    ap.add_argument("--still-cut", type=float, default=0.03,
                    help="相邻静帧内容区变化率低于此值算「没变」")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    tl = json.loads((project / "timeline.json").read_text(encoding="utf-8"))
    wins = scene_windows(tl)
    out_dir = project / "out" / "stills"

    items = []
    for w in wins:
        for k, t in enumerate(pick_times(w["a"], w["b"], a.per_scene)):
            items.append({"t": t, "scene": w["i"] + 1, "id": w["id"],
                          "frame": int(round(t * 30)),
                          "name": f"s{w['i']+1:02d}_{k+1}.png",
                          "label": f"[{w['i']+1}] {w['id']} {t:.1f}s"})

    out_dir.mkdir(parents=True, exist_ok=True)
    shots = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--force-color-profile=srgb", "--hide-scrollbars"])
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=1)
        page.goto((project / "index.html").as_uri())
        page.wait_for_timeout(400)
        page.evaluate("document.fonts && document.fonts.ready")
        for it in items:
            page.evaluate("t => window.__seek(t)", it["t"])
            path = out_dir / it["name"]
            page.screenshot(path=str(path))
            shots.append({**it, "path": path})
        browser.close()

    for s in shots:
        s["ink"] = ink_ratio(s["path"])
    # 缩放后的灰度图缓存，用于相邻帧比较
    vig = {s["path"]: gray(s["path"], 320, 180) for s in shots}
    by_scene = {}
    for s in shots:
        by_scene.setdefault(s["scene"], []).append(s)

    # 空场：看整镜「最满的那一帧」是否仍然几乎没有内容。
    # 单帧偏低是正常的入场动画（元素正在逐个画上来），不报警。
    empty = []
    for sc, group in by_scene.items():
        inks = sorted(x["ink"] for x in group)
        med = inks[len(inks) // 2]
        best = max(group, key=lambda s: s["ink"])
        for s in group:
            s["ink_rel"] = (s["ink"] / med) if med > 0 else 0.0
        if best["ink"] < a.ink_floor:
            empty.append((sc, group[0]["id"], best))

    # 最长静止时长：相邻静帧"没变"就连起来算
    flat = []
    for sc, group in by_scene.items():
        run_start = None
        for i in range(len(group) - 1):
            m = motion_ratio(vig[group[i]["path"]], vig[group[i + 1]["path"]])
            group[i]["next_change"] = m
            if m < a.still_cut:
                if run_start is None:
                    run_start = i
                # 记录连续段
            else:
                if run_start is not None:
                    dur = group[i]["t"] - group[run_start]["t"]
                    if dur > a.static_max:
                        flat.append((sc, group[run_start]["t"], group[i]["t"], dur))
                    run_start = None
        if run_start is not None:
            dur = group[-1]["t"] - group[run_start]["t"]
            if dur > a.static_max:
                flat.append((sc, group[run_start]["t"], group[-1]["t"], dur))

    sheet = contact_sheet(shots, out_dir / "接触表.png", a.cols, a.width)
    (out_dir / "index.json").write_text(json.dumps(
        [{k: v for k, v in s.items() if k not in ("path",)} for s in shots],
        ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"静帧 {len(shots)} 张 → {out_dir}")
    print(f"接触表 → {sheet}")
    print()

    for sc, sid, best in empty:
        print(f"FAIL  [{sc}] {sid} 整镜最满的一帧内容占比也只有 "
              f"{best['ink']*100:.2f}%（@{best['t']:.1f}s）；这一镜几乎没有画面内容")
    for sc, t1, t2, dur in flat:
        print(f"WARN  [{sc}] {t1:.1f}s → {t2:.1f}s 连续 {dur:.1f}s 画面几乎不变；"
              f"这一镜可能像幻灯片，确认是否本来就不需要动作")

    if empty:
        print("\n结果：FAIL")
        return 1
    if flat:
        print("\n结果：WARN（逐条确认；片头/片尾卡静止属正常）")
        return 0
    print("结果：PASS")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
