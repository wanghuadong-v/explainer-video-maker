# -*- coding: utf-8 -*-
"""风格打样：把同一批关键时刻在三套风格下各渲一张，拼成一张对比图，让用户先定风格。

   为什么需要：
     全片做完才发现风格不对，返工成本是整片重渲 + 重新配字幕节奏；
     而风格只影响配色与字体（模板把它写在 <html data-style> 上），
     换风格不动场景结构、不动时间轴。所以可以在写完全部场景之后、
     正式渲染之前，先花十几秒出三张小样让用户拍板。

   和 preview.py --draft 的区别：
     草稿预览只有一个风格，看的是"动作对不对";
     风格打样是三套并排，看的是"这套配色能不能接受"，尤其看低对比文字与强调色。

   用法：
     py scripts/style_sample.py --project video/<slug>
     py scripts/style_sample.py --project video/<slug> --at 0.25,0.55,0.85 --name 风格打样
"""
import argparse
import html
import io
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

STYLES = [("a", "A · 终端深色"), ("b", "B · 纸感浅色"), ("c", "C · 蓝图深蓝")]


def load_page(proj: Path):
    """按模板刷新 index.html，返回页面路径与时间轴。"""
    tpl, html_p, tl_p = proj / "index.template.html", proj / "index.html", proj / "timeline.json"
    tl = json.loads(tl_p.read_text(encoding="utf-8")) if tl_p.exists() else None
    if tpl.exists():
        src = tpl.read_text(encoding="utf-8")
        if "/*__TIMELINE__*/null" in src:
            if not tl:
                raise SystemExit("模板需要 timeline.json。先跑 draft_timeline.py 或 build_voice.py")
            src = src.replace("/*__TIMELINE__*/null",
                              json.dumps(tl, ensure_ascii=False, separators=(",", ":")))
        html_p.write_text(src, encoding="utf-8")
    if not html_p.exists():
        raise SystemExit("缺少 index.html 与 index.template.html")
    return html_p, tl


CROSS = 0.45   # 与模板 RHYTHM.cross 一致；段尾这段画面在交叉淡化，不能当风格样本


def pick_times(tl):
    """每段取中点作为风格样本。

    必须避开段尾 CROSS 秒：那是两镜交叉淡化的过渡区，画面发白、边界消失，
    看起来像配色坏掉（实测就误判过一次 C 风格）。中点最安全。
    """
    if not tl:
        return []
    out = []
    for s in tl.get("segments") or []:
        a = s["start"] + 1.2                 # 躲开段头淡入
        b = s["start"] + s["dur"] - CROSS - 0.6   # 躲开段尾交叉淡化
        if b > a:
            out.append(round((a + b) / 2, 2))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--at", default=None, help="逗号分隔的秒数；默认每段中点")
    ap.add_argument("--name", default="风格打样")
    ap.add_argument("--width", type=int, default=560, help="每张缩略图宽度")
    a = ap.parse_args()

    proj = Path(a.project).resolve()
    page_path, tl = load_page(proj)

    if a.at:
        times = [float(x) for x in a.at.split(",") if x.strip()]
    else:
        times = pick_times(tl)
        # 段太多时只取首、中、尾三段，够判断风格
        if len(times) > 4:
            times = [times[0], times[len(times) // 2], times[-1]]
    if not times:
        raise SystemExit("没有可采样时刻，先确定时间轴")

    shots = {}   # (style, t) -> png bytes
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--force-color-profile=srgb", "--hide-scrollbars"])
        for st, _ in STYLES:
            pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
            pg.goto(page_path.as_uri())
            pg.wait_for_function("() => typeof window.__seek === 'function'")
            pg.evaluate("s => document.documentElement.setAttribute('data-style', s)", st)
            pg.wait_for_timeout(120)
            for t in times:
                pg.evaluate("t => window.__seek(t)", t)
                pg.wait_for_timeout(40)
                shots[(st, t)] = pg.screenshot(type="png")
            pg.close()
        b.close()

    out = proj / "out" / "style"
    out.mkdir(parents=True, exist_ok=True)
    html_rows = []
    head = "".join(f'<th>{html.escape(lbl)}</th>' for _, lbl in STYLES)
    for t in times:
        cells = []
        for st, _ in STYLES:
            png = out / f"{a.name}_{st}_{t:.1f}s.png"
            png.write_bytes(shots[(st, t)])
            cells.append(f'<td><img src="{png.name}" alt="{st} {t:.1f}s"></td>')
        note = ""
        if tl:
            for s in tl.get("segments") or []:
                if s["start"] <= t < s["start"] + s["dur"]:
                    note = f'第{s["index"] + 1}段'
                    break
        html_rows.append(f'<tr><th>{t:.1f}s<br><small>{note}</small></th>{"".join(cells)}</tr>')

    page = ("<!DOCTYPE html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
            "<title>风格打样</title><style>"
            "body{margin:0;padding:20px;background:#111;color:#ddd;"
            "font-family:\"Microsoft YaHei\",sans-serif}"
            "table{border-collapse:collapse;margin:0 auto}"
            "th{font:600 14px/1.6 sans-serif;padding:6px 8px;color:#c9d1d9;white-space:nowrap}"
            "th small{font-weight:400;color:#6e7681;font-size:11px}"
            f"td{{padding:6px}}img{{width:{a.width}px;display:block;border:1px solid #333}}"
            "caption{font-size:15px;padding-bottom:10px;color:#aaa}"
            "</style><table><caption>同一批时刻 · 三套风格并排（看配色、强调色、正文对比度）"
            "<br><small>采样点均取段中点，已避开交叉淡化；若某格发白，先确认不是过渡帧</small>"
            f"</caption><tr><th></th>{head}</tr>" + "".join(html_rows) + "</table></html>")
    (out / f"{a.name}.html").write_text(page, encoding="utf-8")

    try:
        from playwright.sync_api import sync_playwright as sp2
        with sp2() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": a.width * 3 + 200, "height": 900},
                            device_scale_factor=1)
            pg.goto((out / f"{a.name}.html").as_uri())
            pg.wait_for_timeout(300)
            pg.screenshot(path=str(out / f"{a.name}.png"), full_page=True)
            b.close()
    except Exception as exc:
        print(f"拼图失败（网页仍可打开）：{str(exc).splitlines()[0][:80]}")

    print(f"风格打样 → {out / (a.name + '.png')}")
    print(f"           {out / (a.name + '.html')}")
    print(f"采样时刻：{', '.join(f'{t:.1f}s' for t in times)}")
    print("下一步：让用户选 a / b / c，把 index.template.html 里 CONFIG.style 改成该值，"
          "再跑 probe_page.py 复核对比度。")


if __name__ == "__main__":
    main()
