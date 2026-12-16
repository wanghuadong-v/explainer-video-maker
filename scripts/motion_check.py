# -*- coding: utf-8 -*-
"""动效量化：成片里「多久没动」和「末拍停够没有」。

为什么需要它：
    stills.py 只抽 6 帧看，能发现"这一镜像幻灯片"，但说不清具体静止了几秒、
    从哪一秒到哪一秒。而观众感受到的是时长——静止 3 秒是留白，静止 20 秒是卡住。
    本脚本沿时间轴逐帧扫描，量出最长静止区间，并检查每镜末拍是否停够。

判据：
    最长静止   连续完全没变化的时长 ≤ --static-max 秒（默认 3.0）
               片头/片尾卡天然静止，用 --ignore-cards 跳过首末两镜
    末拍稳定   每镜结束前有一段"已画完、在定格"的时长 ≥ --settle-min 秒（默认 1.0）
               否则最后一句话还没讲完画面就切走了

            "结束前"指到本镜开始淡出为止，不含 0.45s 的交叉淡化区：
            那段时间里两镜在混合，画面一直在变，算进去会让每镜都量成 0。
            末镜没有下一镜，淡出是片尾渐黑（TOTAL-1.5 起），按那个时刻切。

数据来源：
    frames/ 里有渲染好的帧就直接用，几秒出结果；
    没有就用 playwright 现场截图（慢，约 --step 决定）。
"""
import argparse
import json
import re
import sys
from pathlib import Path

CROSS = 0.45     # 场景交叉淡化时长；main() 里会尝试从 index.html 的 RHYTHM.cross 覆盖
END_FADE = 1.5   # 片尾渐黑从 TOTAL-END_FADE 开始；与模板 endfade 的 1.5 一致

BG_CUT = 42      # 亮度高于此值算"有内容"
MOTION_CUT = 8   # 灰度差高于此值算"这个像素变了"


def load_frames(project, step_sec, fps):
    """返回 [(t, gray_bytes)] 序列；优先读已渲染的 frames/。"""
    from PIL import Image
    frames_dir = project / "frames"
    have = sorted(frames_dir.glob("*.jpg")) if frames_dir.exists() else []
    if len(have) > 10:
        stride = max(1, int(round(step_sec * fps)))
        picked = have[::stride]
        out = []
        for p in picked:
            idx = int(p.stem)
            im = Image.open(p).convert("L").resize((320, 180))
            out.append((idx / fps, im.tobytes(), f"帧{idx}"))
        return out, "frames/"
    return None, None


def shoot_live(project, fps, t0, t1, step_sec):
    from playwright.sync_api import sync_playwright
    out = []
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--force-color-profile=srgb", "--hide-scrollbars"])
        pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        pg.goto((project / "index.html").as_uri())
        pg.wait_for_timeout(400)
        pg.evaluate("document.fonts && document.fonts.ready")
        t = t0
        while t <= t1 + 1e-9:
            pg.evaluate("x => window.__seek(x)", t)
            buf = pg.screenshot(type="jpeg", quality=90)
            import io
            from PIL import Image
            im = Image.open(io.BytesIO(buf)).convert("L").resize((320, 180))
            out.append((t, im.tobytes(), f"{t:.2f}s"))
            t += step_sec
        b.close()
    return out


def motion(a, b, w=320, h=180, ignore_bottom=0):
    """内容区变化率：只在有内容的区域统计明显变化的像素。

       ignore_bottom：底部忽略这么多像素（字幕带）。字幕随旁白逐句切换，
       若计入会被当成"画面一直在动"，把真实的静止全部掩盖掉。
    """
    keep = (h - ignore_bottom) * w
    A, B = a[:keep], b[:keep]
    mask = [1 if (x > BG_CUT or y > BG_CUT) else 0 for x, y in zip(A, B)]
    n = sum(mask)
    if n == 0:
        return 0.0
    changed = sum(1 for k, mk in enumerate(mask) if mk and abs(A[k] - B[k]) > MOTION_CUT)
    return changed / n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--step", type=float, default=0.2, help="扫描步长（秒）")
    ap.add_argument("--static-max", type=float, default=3.0,
                    help="最长允许静止时长（秒）")
    ap.add_argument("--settle-min", type=float, default=1.0,
                    help="每镜内容在开始淡化前至少要停这么久（秒），与 plan_lint 的 SETTLE_MIN 对齐")
    ap.add_argument("--live", action="store_true", help="不用 frames/，现场截图")
    ap.add_argument("--ignore-bottom", type=int, default=170,
                    help="底部忽略多少像素（字幕带），不计入动效；0=全画面")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    tl = json.loads((project / "timeline.json").read_text(encoding="utf-8"))
    total = float(tl["total"])

    # 交叉淡化时长以工程实际配置为准，读不到才用默认值
    global CROSS
    html = (project / "index.html").read_text(encoding="utf-8")
    m = re.search(r"cross\s*:\s*([0-9.]+)", html)
    if m:
        CROSS = float(m.group(1))

    seq = None
    if not a.live:
        seq, src = load_frames(project, a.step, a.fps)
    if seq is None:
        seq = shoot_live(project, a.fps, 0.0, total, a.step)
        src = "现场截图"
    print(f"扫描 {len(seq)} 个采样点（步长 {a.step}s，来源 {src}）")
    print(f"底部 {a.ignore_bottom}px 字幕带不计入动效\n")

    # 逐点算变化率
    rates = []
    for i in range(len(seq) - 1):
        rates.append((seq[i][0], seq[i + 1][0],
                      motion(seq[i][1], seq[i + 1][1],
                             ignore_bottom=a.ignore_bottom * 180 // 1080)))

    # 场景窗口：与模板 wins[] 一致。b 比下一段的 a 多出一个 CROSS，
    # 本段淡出的 [b-CROSS,b] 与下一段淡入的 [a,a+CROSS] 完全重合，切点不会闪黑。
    segs = tl["segments"]
    wins = []
    for i, s in enumerate(segs):
        x = 0.0 if i == 0 else float(s["start"]) - 0.5
        y = total if i == len(segs) - 1 else float(segs[i + 1]["start"]) - 0.5 + CROSS
        wins.append({"i": i, "a": x, "b": max(x, y), "id": s.get("id") or f"seg{i+1}"})

    still_cut = 0.004   # 低于此变化率视为"没动"
    runs = []
    start = None
    for t1, t2, r in rates:
        if r < still_cut:
            if start is None:
                start = t1
        else:
            if start is not None:
                runs.append((start, t1))
                start = None
    if start is not None:
        runs.append((start, rates[-1][1] if rates else start))

    # 片头/片尾卡天然静止，单独标注但不判失败
    cards = {0, len(wins) - 1}

    def in_card(t):
        for k in cards:
            if wins[k]["a"] <= t <= wins[k]["b"]:
                return True
        return False

    bad = []
    ok_cards = []
    for x, y in runs:
        dur = y - x
        if dur < 0.4:
            continue
        if in_card(x) and in_card(y):
            ok_cards.append((x, y, dur))
            continue
        if dur > a.static_max:
            bad.append((x, y, dur))

    print("== 最长静止区间 ==")
    if not runs:
        print("  无（全片一直在动）")
    for x, y, dur in sorted(ok_cards, key=lambda r: -r[2]):
        print(f"  片头/片尾卡静止 {dur:5.1f}s（{x:.1f}–{y:.1f}s）——正常")
    for x, y, dur in sorted(bad, key=lambda r: -r[2]):
        # 找出这段落在哪一镜
        who = next((w for w in wins if w["a"] <= x < w["b"]), None)
        tag = f"[{who['i']+1}] {who['id']}" if who else "?"
        print(f"FAIL {tag} {x:.1f}–{y:.1f}s 连续 {dur:.1f}s 完全静止"
              f"（上限 {a.static_max}s）")

    # 末拍稳定期：本镜内容在切走之前停了多久。
    # 必须排除结尾的交叉淡化区——那 CROSS 秒里画面在和下一镜混合，一直在变，
    # 把它算进"稳定期"会让每一镜都量出 0.0s。
    # 窗口 b 已经含了一个 CROSS 的重叠量，所以 fade_start = b - CROSS 正好是
    # "下一段 start-0.5"，也就等于模板里 hold(rampEnd) 收敛结束的时刻。
    print("\n== 每镜末拍稳定期 ==")
    settle_bad = []
    last = len(wins) - 1
    for w in wins:
        # 末镜不走交叉淡化，走片尾渐黑（TOTAL-END_FADE 起整屏变暗）。
        # 若按 b-CROSS 算，会把"整屏渐黑"当成画面还在动，末镜永远判不合格。
        if w["i"] == last:
            fade_start = total - END_FADE
        else:
            fade_start = w["b"] - CROSS
        body = [(t1, t2, r) for t1, t2, r in rates
                if t1 >= w["a"] and t2 <= fade_start + 1e-9]
        if not body:
            print(f"  [{w['i']+1}] {w['id']:14} 镜头太短，跳过")
            continue
        last_motion = None
        for t1, t2, r in body:
            if r >= still_cut:
                last_motion = t2
        settled_at = fade_start if last_motion is None else last_motion
        dur = fade_start - settled_at
        flag = "" if dur >= a.settle_min else "   <<< 落位太晚，切走时还在动"
        if dur < a.settle_min:
            settle_bad.append((w, dur))
        print(f"  [{w['i']+1}] {w['id']:14} 内容停 {dur:4.1f}s 后才开始淡化"
              f"（要求 ≥{a.settle_min}s）{flag}")

    print()
    if bad:
        print(f"结果：FAIL（{len(bad)} 处静止超时）")
        return 1
    if settle_bad:
        print(f"结果：WARN（{len(settle_bad)} 镜末拍落位偏晚）")
        return 0
    print("结果：PASS")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
