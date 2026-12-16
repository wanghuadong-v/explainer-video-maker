# -*- coding: utf-8 -*-
"""分镜画板 v2：把分镜卡画成帧板，用真实帧坐标，按形体语言区分图形。

   与 plan_lint 的「线框图」的区别：
     线框图把所有元素画成同样的方框，只能看出大概位置；
     画板按 shape 画成 node / token / gate / vessel / lane / link / label
     各自的形状与状态浓度，标出每个 beat 的动作，
     一眼能看出"这一镜谁在动、经过什么、被什么限制"。

   实现要点（v1 踩过的坑）：
     v1 把元素放进一个 transform:scale() 的画布里，结果文字跟着缩到 6px 不可读。
     v2 在 Python 里就把坐标与字号缩到最终像素，画布里不再有 transform，
     文字始终清晰。长文案放不下时截断加省略号，完整文案在下方旁白与动作表里。

   产物：
     out/storyboard/画板.html   每个正文镜头一张帧板 + 旁白 + 动作表
     out/storyboard/画板.png    整页截图

   用法：
     py scripts/storyboard_board.py --project video/<slug>
"""
import argparse
import html
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

W, H = 1920, 848           # 模板渲染区（不含字幕带）
SUB_Y = 818                 # 字幕带上沿，和模板 .safe 一致
SCALE = 0.46
BW, BH = int(W * SCALE), int(H * SCALE)

SHAPE_COLOR = {
    "node":  "#58a6ff",
    "token": "#7ee787",
    "gate":  "#ffa657",
    "vessel":"#a371f7",
    "lane":  "#8b949e",
    "link":  "#484f58",
    "label": "#8fb6e8",
}
SHAPE_CN = {
    "node": "节点", "token": "令牌", "gate": "门", "vessel": "容器",
    "lane": "轨道", "link": "链路", "label": "标注",
}
ACTION_COLOR = {
    "enter": "#7ee787", "carry": "#58a6ff", "highlight": "#ffa657",
    "morph": "#a371f7", "grow": "#3fb950", "gateOpen": "#f0883e",
    "hold": "#8b949e", "move": "#79c0ff", "exit": "#f85149",
}
FILL = {"active": "3d", "data": "20", "idle": "0d", "cost": "2b"}


def el_html(e):
    s = e.get("shape") or "label"
    c = SHAPE_COLOR.get(s, "#8b949e")
    st = e.get("state") or "data"
    x, y = e["x"] * SCALE, e["y"] * SCALE
    w, h = max(7, e["w"] * SCALE), max(7, e["h"] * SCALE)

    radius = {"token": "16px", "gate": "5px", "label": "3px", "lane": "3px"}.get(s, "8px")
    border = "2.4px solid" if st == "active" else "1.5px solid"
    bg = f"{c}{FILL.get(st, '20')}"
    extra = ""
    if s == "gate":
        border = "2.2px dashed"
    elif s == "lane":
        extra = (f"background:repeating-linear-gradient(90deg,{c}14 0 {14}px,"
                 f"transparent 14px 22px);")
    elif s == "link":
        extra = "border-style:dashed;"

    # 文字：短标签放盒内居中；长到放不下就逐步缩小字号，仍不行才折行
    label = str(e.get("text") or e.get("name") or "")
    base_fs = max(10.0, min(15.0, (e.get("size") or 22) * SCALE * 1.3))
    if label:
        # 汉字按 1 个字宽、ASCII 按 0.55 估算，留 8px 内边距
        def est_w(s, fs):
            return sum(fs * (0.55 if ord(ch) < 128 else 1.0) for ch in s)
        fs = base_fs
        while fs > 8.0 and est_w(label, fs) > w - 8:
            fs -= 0.5
        fits = est_w(label, fs) <= w - 8
        # 放不下就折行；折行仍高过盒子时由 CSS 裁掉，完整文案在下方旁白里
        wrap = "" if fits else "white-space:normal;line-height:1.12;text-align:center;"
        inner = (f'<span class="lb" style="font-size:{fs:.1f}px;{wrap}">'
                 f'{html.escape(label)}</span>')
    else:
        inner = ""
    # 形体徽章放在框外上方，避免压住盒内文字
    tag = (f'<em style="background:{c}">{SHAPE_CN.get(s, s)}</em>')
    return (f'<div class="el" style="left:{x:.1f}px;top:{y:.1f}px;width:{w:.1f}px;'
            f'height:{h:.1f}px;border:{border} {c};border-radius:{radius};'
            f'background:{bg};{extra}">{inner}{tag}</div>')


def scene_html(sc, seg_no, seg_text, dur):
    els = sc.get("elements") or []
    beats = sc.get("beats") or []

    bl = []
    for b in beats:
        a = str(b.get("action") or "")
        col = ACTION_COLOR.get(a, "#8b949e")
        bl.append(
            f'<li><i style="background:{col}">{html.escape(a)}</i>'
            f'<b>#{b.get("cue")}</b>'
            f'{html.escape(str(b.get("target") or ""))}'
            f'<s>{(b.get("dur") or 0):.1f}s</s>'
            + (f'<span>{html.escape(str(b.get("note")))}</span>' if b.get("note") else "")
            + "</li>")

    cnt = {}
    for e in els:
        k = e.get("shape") or "label"
        cnt[k] = cnt.get(k, 0) + 1
    shp = " ".join(f'{SHAPE_CN.get(k, k)}×{v}' for k, v in sorted(cnt.items()))

    return (
        '<section>'
        '<div class="hd">'
        f'<b>第{seg_no}段 · {html.escape(str(sc.get("title") or ""))}</b>'
        f'<span class="goal">{html.escape(str(sc.get("goal") or ""))}</span>'
        f'<span class="meta">{dur:.1f}s · {html.escape(shp)} · 动作 {len(beats)}</span>'
        '</div>'
        f'<div class="board" style="width:{BW}px;height:{BH}px">'
        + "".join(el_html(e) for e in els)
        + f'<div class="safe" style="top:{int(SUB_Y * SCALE)}px"></div>'
        f'<div class="subzone" style="height:{BH - int(SUB_Y * SCALE)}px">字幕带</div>'
        '</div>'
        f'<div class="say">{html.escape(seg_text) if seg_text else "（本段无旁白，画面自成一段）"}</div>'
        + (f'<ul class="bt">{"".join(bl)}</ul>' if bl else "")
        + '</section>')


def main():
    global SCALE, BW, BH   # 由 --scale 覆盖；必须声明在读取 SCALE 之前
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--name", default="画板")
    ap.add_argument("--scale", type=float, default=SCALE, help="帧板缩放，默认 0.46")
    args = ap.parse_args()

    SCALE = args.scale
    BW, BH = int(W * SCALE), int(H * SCALE)

    proj = Path(args.project).resolve()
    plan_p = proj / "分镜.json"
    if not plan_p.exists():
        raise SystemExit("缺少 分镜.json，无法生成画板（画板就是分镜卡的可视化）")
    plan = json.loads(plan_p.read_text(encoding="utf-8-sig"))

    tl = {}
    if (proj / "timeline.json").exists():
        tl = json.loads((proj / "timeline.json").read_text(encoding="utf-8"))
    segs = {s["index"]: s for s in (tl.get("segments") or [])}

    boards = []
    for sc in plan.get("scenes") or []:
        seg = int(sc.get("seg") or 0)
        s = segs.get(seg) or {}
        boards.append(scene_html(sc, seg + 1, s.get("text") or "", float(s.get("dur") or 0)))

    page = (
        '<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>分镜画板</title><style>'
        'body{margin:0;padding:24px;background:#0d1117;color:#c9d1d9;'
        'font-family:"Microsoft YaHei","PingFang SC",sans-serif}'
        f'main{{display:grid;grid-template-columns:repeat(2,{BW + 38}px);gap:22px;justify-content:center}}'
        'section{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:13px 16px 12px}'
        '.hd{display:flex;gap:11px;align-items:baseline;margin-bottom:9px;flex-wrap:wrap}'
        '.hd b{font-size:17px}'
        '.hd .goal{color:#8b949e;font-size:13px}'
        '.hd .meta{margin-left:auto;color:#6e7681;font-size:11.5px}'
        '.board{position:relative;border:1px solid #30363d;background:#0d1117;'
        'overflow:hidden;border-radius:5px}'
        '.safe{position:absolute;left:0;right:0;border-top:1.5px dashed #d29922}'
        '.subzone{position:absolute;left:0;right:0;bottom:0;background:rgba(248,81,73,.09);'
        'color:#f85149;font-size:10px;padding-left:6px;line-height:1.6}'
        '.el{position:absolute;overflow:visible}'
        '.lb{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);'
        'color:#e6edf3;white-space:nowrap;font-weight:600;max-width:100%}'
        '.el em{position:absolute;left:0;top:-11px;font-style:normal;font-size:8px;'
        'color:#0d1117;padding:0 3px;border-radius:3px;font-weight:700;line-height:1.45;'
        'white-space:nowrap;opacity:.95}'
        '.say{margin:8px 0 0;font-size:12.5px;line-height:1.5;color:#adbac7;'
        'border-left:3px solid #1f6feb;padding-left:8px}'
        '.bt{margin:8px 0 0;padding:0;list-style:none;font-size:11.5px;line-height:1.7;color:#8b949e;'
        'columns:2;column-gap:16px}'
        '.bt li{break-inside:avoid}'
        '.bt i{font-style:normal;color:#0d1117;padding:0 4px;border-radius:5px;'
        'font-weight:700;margin-right:4px}'
        '.bt b{color:#58a6ff;margin-right:3px}'
        '.bt s{text-decoration:none;color:#6e7681;margin-left:5px}'
        '.bt span{color:#6e7681;margin-left:5px}'
        '.lg{margin:0 0 16px;background:#161b22;border:1px solid #30363d;'
        'border-radius:8px;padding:7px 12px;font-size:12px;color:#8b949e;text-align:center}'
        '</style>'
        '<div class="lg">' + " &nbsp; ".join(
            f'<span style="color:{c}">■</span> {SHAPE_CN[k]}'
            for k, c in SHAPE_COLOR.items())
        + ' &nbsp;|&nbsp; 浓度：实=active 中=data 淡=idle'
        ' &nbsp;|&nbsp; 虚线框=门（要通过）&nbsp;|&nbsp; 黄虚线=字幕带上沿</div>'
        '<main>' + "".join(boards) + "</main></html>")

    out = proj / "out" / "storyboard"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.name}.html").write_text(page, encoding="utf-8")
    print(f"画板网页 → {out / (args.name + '.html')}")

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": BW * 2 + 120, "height": 1000},
                            device_scale_factor=1)
            pg.goto((out / f"{args.name}.html").as_uri())
            pg.wait_for_timeout(250)
            pg.screenshot(path=str(out / f"{args.name}.png"), full_page=True)
            b.close()
        print(f"画板截图 → {out / (args.name + '.png')}")
    except Exception as exc:
        print(f"截图失败（网页仍可手动打开）：{str(exc).splitlines()[0][:90]}")


if __name__ == "__main__":
    main()
