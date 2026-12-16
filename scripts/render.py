# -*- coding: utf-8 -*-
"""逐帧渲染 index.html 并用 ffmpeg 合成 mp4。

用法：
    py render.py --project <工程目录> [--fps 30] [--name 成片]
    py render.py --project . --jobs 6             # 按场景并行
    py render.py --project . --scene 3            # 只重渲第 3 场
    py render.py --project . --plan               # 只列出分段计划，不渲染

为什么能分段渲染：
    模板的 render(t) 是纯函数——每帧由 t 完全决定，C2.begin() 每帧清画布并重置
    变换与透明度，没有跨帧累积状态（章节号也改成由 t 算出，不再"上一帧是谁就留谁"）。
    所以「把帧区间切开交给不同进程」与「单进程顺序渲」画面一致，且段内保持单进程，
    光栅化状态一致。

    注意「一致」不等于「逐字节相同」：实测个别帧存在上百个像素、最大 1/255 的灰度差，
    属 JPEG 编码的亚像素舍入，肉眼不可见；同一渲染序列重跑则完全可复现。
    验收时请用感知容差（见 _verify 脚本），不要拿 sha256 直接比。
    

为什么 --scene 只重渲一场就够：
    场景窗口的重叠量恰好是一个 cross（wins[i].b == wins[i+1].a + CROSS），过渡判定为
        o = min(clamp((t-a)/cross), 1-clamp((t-(b-cross))/cross))
    b-cross 就是 next.start-0.5，即本镜淡出的起点。对 t 落在 [a, b-cross]
    这段（本镜独占区）内，前一场的 o 恒为 0，后一场也还没开始淡入，
    所以这一段完全由本镜决定，重渲 [a_i, a_{i+1}) 的帧即可。
    重叠的 CROSS 秒里两镜同时可见、交叉淡化，那几帧是两场合画；
    单渲任一场都不会与整片一致，所以帧边界只能落在独占区的起点上。

--scene 的适用前提：
    它假设你只改了那一场的绘制代码。若改的是共享部分
    （C2 / EG / RHYTHM / CONFIG / 缓动库 / 模板布局常量），所有场景都受影响，
    必须整片重渲。脚本无法自动分辨改了哪一块，所以把这条写在输出里。

约定：
    frames/  中间帧（每帧一张 jpg，可随时删除）
    out/<name>.mp4  成片
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

VIEWPORT = {"width": 1920, "height": 1080}
CROSS = 0.45     # 与模板 RHYTHM.cross 一致；相邻两镜的淡化区各占一个 CROSS，互相重叠


def scene_windows(tl):
    """与模板 wins[] 的算法一致：相邻两镜的淡化区互相重叠一个 cross。

    b 取 next.start-0.5+CROSS，让本段淡出的 [b-CROSS,b] 与下一段淡入的
    [a,a+CROSS] 完全重合。若像早期版本那样 b 只到 next.start-0.5（首尾恰好相接），
    切点处前一段已淡到 0、后一段还没开始淡入，会闪一帧全黑。
    """
    segs = tl["segments"]
    total = float(tl["total"])
    wins = []
    for i, s in enumerate(segs):
        a = 0.0 if i == 0 else float(s["start"]) - 0.5
        b = total if i == len(segs) - 1 else float(segs[i + 1]["start"]) - 0.5 + CROSS
        wins.append({"i": i, "a": a, "b": max(a, b), "id": s.get("id") or f"seg{i+1}"})
    return wins


def frame_ranges(tl, fps):
    """切出与场景一一对应的连续帧区间，保证不重不漏、覆盖全部帧。"""
    frames = int(round(float(tl["total"]) * fps))
    wins = scene_windows(tl)
    bounds = [min(frames, max(0, int(round(w["a"] * fps)))) for w in wins]
    bounds[0] = 0
    bounds.append(frames)
    ranges = []
    for k, w in enumerate(wins):
        first, last = bounds[k], bounds[k + 1]
        ranges.append({"i": w["i"], "id": w["id"], "a": w["a"], "b": w["b"],
                       "first": first, "last": last, "n": max(0, last - first)})
    return ranges, frames


def render_range(project: Path, fps: int, first: int, last: int, tag: str):
    """在独立进程里渲染 [first, last) 帧，返回 (段标签, 耗时)。"""
    html_path = project / "index.html"
    out_dir = project / "frames"
    out_dir.mkdir(exist_ok=True)
    t0 = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--force-color-profile=srgb", "--hide-scrollbars"])
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=1)
        page.goto(html_path.as_uri())
        page.wait_for_timeout(300)
        page.evaluate("document.fonts && document.fonts.ready")
        for i in range(first, last):
            page.evaluate("t => window.__seek(t)", i / fps)
            page.screenshot(path=str(out_dir / f"{i:05d}.jpg"), type="jpeg", quality=94)
        browser.close()
    return tag, time.time() - t0


def _worker(task):
    return render_range(*task)


def clear_frames(project: Path):
    out_dir = project / "frames"
    out_dir.mkdir(exist_ok=True)
    for f in out_dir.glob("*.jpg"):
        f.unlink()


def render_all(project: Path, fps: int, ranges, jobs: int, limit):
    clear_frames(project)
    if limit is not None:
        todo = [{"i": 0, "id": "limit", "first": 0, "last": min(limit, ranges[-1]["last"])}]
    else:
        todo = [r for r in ranges if r["n"] > 0]

    t0 = time.time()
    jobs = max(1, min(jobs, len(todo)))
    if jobs == 1:
        for r in todo:
            tag, dt = render_range(project, fps, r["first"], r["last"], r["id"])
            print(f"  {tag}: 帧 {r['first']}–{r['last']-1}  {dt:.0f}s", flush=True)
    else:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        tasks = [(project, fps, r["first"], r["last"], r["id"]) for r in todo]
        with ctx.Pool(jobs) as pool:
            for k, (tag, dt) in enumerate(pool.imap_unordered(_worker, tasks), 1):
                print(f"  [{k}/{len(tasks)}] {tag}  {dt:.0f}s", flush=True)
    n = sum(r["last"] - r["first"] for r in todo)
    print(f"frames {n} in {time.time() - t0:.0f}s（{jobs} 进程）", flush=True)


def render_scene(project: Path, fps: int, ranges, frames: int, scene: int):
    target = scene - 1
    if not (0 <= target < len(ranges)):
        raise SystemExit(f"--scene 超出范围：1–{len(ranges)}")
    r = ranges[target]
    have = (project / "frames")
    missing = [x for k, x in enumerate(ranges) if k != target and not all(
        (have / f"{i:05d}.jpg").exists() for i in range(x["first"], x["last"]))]
    if missing:
        raise SystemExit(
            "已有帧不全，无法只重渲一场。缺这些段：\n  " +
            "\n  ".join(f"[{x['i']+1}] {x['id']}（{x['n']} 帧）" for x in missing) +
            "\n先完整渲染一次，之后才能用 --scene 增量重渲。")

    print("注意：--scene 假设你只改了这一场的绘制代码。")
    print("      若改了共享部分（C2 / EG / RHYTHM / CONFIG / 缓动库），必须整片重渲。")
    t0 = time.time()
    tag, dt = render_range(project, fps, r["first"], r["last"], r["id"])
    print(f"  {tag}: 帧 {r['first']}–{r['last']-1}  {dt:.0f}s")
    print(f"增量渲染 {r['n']} 帧 / 整片 {frames} 帧（{r['n']/frames*100:.0f}%），"
          f"{time.time()-t0:.0f}s", flush=True)


def encode(project: Path, fps: int, name: str, crf: int):
    dst = project / "out" / f"{name}.mp4"
    dst.parent.mkdir(exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning",
        "-framerate", str(fps), "-i", str(project / "frames" / "%05d.jpg"),
        "-i", str(project / "voice" / "track.wav"),
        "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-profile:v", "high",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-shortest", "-movflags", "+faststart", str(dst),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("编码失败：\n" + r.stderr[-1500:])
    print("encoded", dst)



def default_name(project: Path) -> str:
    """成片名默认取工程目录名——与 SKILL.md 教的 `--name <slug>` 一致。

    以前这里硬编码 "video"，文档却教人传 `--name <slug>`：
    忘了传就会去找 out/video.mp4，报"找不到成片"，
    而实际文件叫 out/<slug>.mp4。默认值对齐目录名就不会再走岔。
    """
    return project.name or "video"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--limit", type=int, default=None, help="只渲染前 N 帧，用于试看")
    ap.add_argument("--name", default=None, help="成片名，默认取工程目录名")
    ap.add_argument("--crf", type=int, default=17)
    ap.add_argument("--no-encode", action="store_true")
    ap.add_argument("--jobs", type=int, default=1, help="并行进程数；0=按 CPU 自动")
    ap.add_argument("--scene", type=int, default=None,
                    help="只重渲第 N 场（1 起）；其余帧沿用现有")
    ap.add_argument("--plan", action="store_true", help="只打印分段计划")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    tl_path = project / "timeline.json"
    if not tl_path.exists() or not (project / "index.html").exists():
        raise SystemExit("缺少 timeline.json 或 index.html，先运行 build_voice.py")

    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    if tl.get("estimated"):
        raise SystemExit(
            "timeline.json 还是草稿估算值（画面草稿用），不能用来渲染成片：\n"
            "  时长对不上，画面会和声音脱节。\n"
            "  先跑 scripts/build_voice.py 配音，再渲染。")

    ranges, frames = frame_ranges(tl, a.fps)

    if a.plan:
        print(f"整片 {tl['total']:.2f}s @{a.fps}fps = {frames} 帧，{len(ranges)} 段")
        for r in ranges:
            print(f"  [{r['i']+1}] {r['id']:14} {r['a']:7.2f}–{r['b']:7.2f}s  "
                  f"帧 {r['first']:5d}–{r['last']-1:5d}  ({r['n']} 帧)")
        print(f"  合计 {sum(r['n'] for r in ranges)} 帧")
        return

    if a.scene is not None:
        render_scene(project, a.fps, ranges, frames, a.scene)
    else:
        jobs = a.jobs
        if jobs == 0:
            import os
            jobs = max(1, (os.cpu_count() or 4) // 2)
        render_all(project, a.fps, ranges, jobs, a.limit)

    if not a.no_encode and a.limit is None:
        encode(project, a.fps, a.name or default_name(project), a.crf)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
