# -*- coding: utf-8 -*-
"""渲染前测速：先渲一小批采样帧，估算整片耗时，慢得离谱就别硬着头皮渲。

为什么要先测：
    __seek 单帧在 1ms 量级，但截图（JPEG 编码 + 合成）通常才是大头，
    整片 2000+ 帧时这个开销乘以帧数就是几分钟到十几分钟。
    先花十几秒测出真实 ms/帧，才知道该不该换并行、该不该先砍掉重渲。

用法：
    py test_render.py --project <工程目录> [--fps 30] [--frames 30]

判定：
    PASS  预计整片渲染在预算内
    WARN  偏慢，建议加 --jobs 并行
    FAIL  慢到不该在这个阶段全量渲染，先查原因是哪一步慢
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

# 预算按「2 分钟成片」标定。超过就得先解决速度问题再谈渲染。
BUDGET_OK_MIN = 6.0     # 整片预计渲染时间低于此值：PASS
BUDGET_BAD_MIN = 18.0   # 高于此值：FAIL


def pick_times(total: float, n: int):
    """均匀采样整片，不要只测片头：片头通常最便宜，测出来会偏乐观。"""
    if total <= 0:
        return [0.0]
    n = max(1, n)
    return [total * (i + 0.5) / n for i in range(n)]


def measure(project: Path, fps: int, n: int):
    html_path = project / "index.html"
    tl_path = project / "timeline.json"
    if not html_path.exists() or not tl_path.exists():
        raise SystemExit("缺少 index.html 或 timeline.json；先跑 build_voice.py 或注入时间轴")

    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    total = float(tl["total"])
    frames = int(round(total * fps))
    times = pick_times(total, n)

    tmp = project / "_testrender_tmp"
    tmp.mkdir(exist_ok=True)

    seek_ms, shot_ms = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--force-color-profile=srgb", "--hide-scrollbars"])
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page.goto(html_path.as_uri())
        page.wait_for_timeout(500)
        page.evaluate("document.fonts && document.fonts.ready")
        # 预热：第一帧含字体栅格化与图层初始化，计入会严重高估
        page.evaluate("t => window.__seek(t)", 0.0)
        page.screenshot(path=str(tmp / "warm.jpg"), type="jpeg", quality=94)
        for i, t in enumerate(times):
            a = time.perf_counter()
            page.evaluate("t => window.__seek(t)", t)
            b = time.perf_counter()
            page.screenshot(path=str(tmp / f"{i:03d}.jpg"), type="jpeg", quality=94)
            c = time.perf_counter()
            seek_ms.append((b - a) * 1000)
            shot_ms.append((c - b) * 1000)
        browser.close()

    for f in tmp.glob("*.jpg"):
        f.unlink()
    tmp.rmdir()

    return {
        "total": total,
        "frames": frames,
        "samples": len(times),
        "seek_avg": statistics.mean(seek_ms),
        "seek_max": max(seek_ms),
        "shot_avg": statistics.mean(shot_ms),
        "shot_max": max(shot_ms),
        "per_frame": statistics.mean(seek_ms) + statistics.mean(shot_ms),
        "estimated": tl.get("estimated"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--frames", type=int, default=24, help="采样帧数")
    ap.add_argument("--budget", type=float, default=None, help="覆盖整片预算（分钟）")
    a = ap.parse_args()

    m = measure(Path(a.project).resolve(), a.fps, a.frames)
    per = m["per_frame"]
    est_min = m["frames"] * per / 1000 / 60
    ok, bad = BUDGET_OK_MIN, BUDGET_BAD_MIN
    if a.budget is not None:
        ok = bad = a.budget

    print(f"整片 {m['total']:.2f}s  @{a.fps}fps  = {m['frames']} 帧")
    print(f"采样 {m['samples']} 帧（均匀分布整片）")
    print(f"  __seek  平均 {m['seek_avg']:.2f}ms  最大 {m['seek_max']:.2f}ms")
    print(f"  截图    平均 {m['shot_avg']:.2f}ms  最大 {m['shot_max']:.2f}ms")
    print(f"  单帧合计 {per:.2f}ms")
    print(f"预计整片渲染 {est_min:.1f} 分钟（单进程）")
    if m["estimated"]:
        print("注意：timeline.json 是草稿估算值，帧数按估算时长算；配音后会略有出入")

    verdict = "PASS"
    if per > 120:
        verdict = "FAIL"
    elif est_min > bad:
        verdict = "FAIL"
    elif est_min > ok:
        verdict = "WARN"

    if verdict == "PASS":
        print("PASS  速度正常，可以直接全量渲染")
    elif verdict == "WARN":
        print(f"WARN  预计 {est_min:.0f} 分钟偏慢；加 --jobs 4 并行可显著缩短")
    else:
        print(f"FAIL  预计 {est_min:.0f} 分钟，太慢，先查清是哪一步慢再渲染")
        print("      截图通常是大头：先确认没有超大阴影/模糊，再考虑并行")
    return 0 if verdict != "FAIL" else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
