# -*- coding: utf-8 -*-
"""页面预检：控制台报错、逐帧确定性、Canvas2D 图层规格、单帧耗时、元素版式。

用法：
    py probe_page.py --project <工程目录> [--samples 6] [--threshold 35]
                          [--layout-samples 90] [--min-font 18] [--no-layout]

检查 index.html（无声版、可 __seek），不依赖音频与成片：
    1. pageerror / console.error 有则 FAIL
    2. window.__seek 缺失或 __meta.total 为 0 → FAIL
    3. 同一时刻两次独立 seek 的截屏应逐像素一致（PNG 字节相同）→ 确定性
    4. Canvas 图层：backing/CSS 尺寸比等于 devicePixelRatio(≤2)、逻辑尺寸合理、
       pointer-events:none；数量与规格异常给 WARN
    5. 单帧 __seek 平均耗时 > 阈值 → WARN（提示拆图元或减少粒子）
    6. 页面尺寸应为 1920x1080
    7. 元素版式：沿时间轴抽样，逐个时刻量出可见文字与面板的位置，检查
         出画 / 压顶栏 / 压字幕区（FAIL）
         文字互相重叠、文字压在别的面板上、面板互相重叠（重叠明显 FAIL，轻微 WARN）
         文字撑出自己的面板、文字被容器裁切、字幕超过两行（WARN 或 FAIL）
         字号低于下限、文字与背景对比度不足（WARN）
       画布上的文字靠模板 C2.text 的 __probeRec 钩子记录；旧模板没有这个钩子时，
       画布标签不参与检查，会有一条提示。

静态扫描 index.template.html 的禁用写法（Math.random / Date.now / transition 等），只给 WARN。
退出码：全过 0，有 FAIL 返回 1。警告不影响退出码。
"""
import argparse
import json
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

W, H, TOP, SUB_TOP, SAFE_Y = 1920, 1080, 62, 910, 880

# 在页面里量出当前时刻的可见文字与面板。只读布局，不改页面。
LAYOUT_JS = r"""() => {
  const main = document.getElementById('main');
  const sub = document.getElementById('subtitle');
  const subSpan = sub && sub.querySelector('span');
  const alpha = c => {
    const m = /rgba?\(([^)]+)\)/.exec(c || '');
    if (!m) return 0;
    const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number);
    return p.length > 3 ? p[3] : 1;
  };
  const shown = e => {
    let o = 1;
    for (let n = e; n && n !== document.body; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.display === 'none' || cs.visibility === 'hidden') return 0;
      o *= cs.opacity === '' ? 1 : parseFloat(cs.opacity);
    }
    return o;
  };
  const rect = e => {
    const b = e.getBoundingClientRect();
    return {l: b.left, t: b.top, r: b.right, b: b.bottom};
  };
  const tagOf = e => (e && typeof e.className === 'string' && e.className.trim())
    ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : ((e && e.tagName) || '?');
  const bgOf = e => {
    for (let n = e; n; n = n.parentElement) {
      const c = getComputedStyle(n).backgroundColor;
      if (alpha(c) >= 0.9) return c;
      if (n.id === 'stage') break;
    }
    return null;
  };
  const out = {items: [], panels: [], scene: -1, rec: 0, bgDefault: ''};
  if (!main) return out;
  out.bgDefault = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();

  // 面板：有底色或边框、面积够大的容器（卡片、方框、高亮块）
  const panels = out.panels;
  main.querySelectorAll('*').forEach(e => {
    const cs = getComputedStyle(e);
    const ba = alpha(cs.backgroundColor);
    const bordered = parseFloat(cs.borderTopWidth) > 0 && alpha(cs.borderTopColor) > 0.05;
    if (ba < 0.05 && !bordered) return;
    const R = rect(e);
    if ((R.r - R.l) * (R.b - R.t) < 6000) return;
    const op = shown(e);
    if (op < 0.3) return;
    panels.push(Object.assign({el: e, tag: tagOf(e), op: op, solid: ba >= 0.9 ? cs.backgroundColor : null,
                               up: [], idx: panels.length}, R));
  });
  const pIdx = new Map(panels.map(p => [p.el, p.idx]));
  const panUp = e => {
    const a = [];
    for (let n = e.parentElement; n && n !== main; n = n.parentElement)
      if (pIdx.has(n)) a.push(pIdx.get(n));
    return a;
  };
  panels.forEach(p => { p.up = panUp(p.el); });

  // 文字：按最近的块级元素归组，行内高亮（<b>、<span>）与所在句子算一条
  const items = out.items, byEl = new Map();
  const blockOf = e => {
    let n = e;
    while (n && n !== main && n.parentElement && n.parentElement !== main
           && getComputedStyle(n).display.indexOf('inline') === 0) n = n.parentElement;
    return n;
  };
  const addText = (node, kind) => {
    const pe = node.parentElement, op = shown(pe);
    if (op < 0.05 || !node.nodeValue || !node.nodeValue.trim()) return;
    const el = kind === 'sub' ? pe : blockOf(pe);
    const range = document.createRange();
    range.selectNodeContents(node);
    let R = null;
    Array.from(range.getClientRects()).forEach(cr => {
      if (cr.width < 1 || cr.height < 1) return;
      R = R ? {l: Math.min(R.l, cr.left), t: Math.min(R.t, cr.top), r: Math.max(R.r, cr.right), b: Math.max(R.b, cr.bottom)}
            : {l: cr.left, t: cr.top, r: cr.right, b: cr.bottom};
    });
    if (!R) return;
    const cs = getComputedStyle(pe);
    let it = byEl.get(el);
    if (!it) {
      it = Object.assign({kind: kind, el: el, txt: '', op: 0, minfs: 1e9, tag: tagOf(el),
                          color: cs.color, bg: kind === 'sub' ? null : bgOf(el), up: [], down: [], clip: null}, R);
      byEl.set(el, it); items.push(it);
    } else {
      it.l = Math.min(it.l, R.l); it.t = Math.min(it.t, R.t);
      it.r = Math.max(it.r, R.r); it.b = Math.max(it.b, R.b);
    }
    it.txt += node.nodeValue;
    it.op = Math.max(it.op, op);
    it.minfs = Math.min(it.minfs, parseFloat(cs.fontSize));
    if (kind !== 'sub') {
      it.p = panUp(el)[0]; if (it.p === undefined) it.p = -1;
      panels.forEach((q, qi) => { if (q.el !== el && el.contains(q.el)) it.down.push(qi); });
      for (let n = el.parentElement; n && n !== main; n = n.parentElement) {
        const s = getComputedStyle(n);
        if (s.overflow !== 'visible' || s.overflowX !== 'visible' || s.overflowY !== 'visible') {
          it.clip = Object.assign({tag: tagOf(n)}, rect(n)); break;
        }
      }
    }
  };
  if (main) {
    const tw = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) addText(n, 'dom');
  }
  if (subSpan) {
    const tw = document.createTreeWalker(subSpan, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) addText(n, 'sub');
  }
  const iIdx = new Map(items.map((it, i) => [it.el, i]));
  items.forEach(it => {
    for (let n = it.el.parentElement; n && n !== main; n = n.parentElement)
      if (iIdx.has(n)) it.up.push(iIdx.get(n));
  });

  // 画布上的文字：来自模板 C2.text 的 __probeRec 记录，坐标是画布内坐标
  const rec = window.__probeRec;
  out.rec = Array.isArray(rec) ? rec.length : -1;
  let off = null;
  Array.from(main.children).some((sc, i) => {
    if (parseFloat(getComputedStyle(sc).opacity) <= 0.2) return false;
    out.scene = i;
    const cv = sc.querySelector('canvas');
    if (cv) { const R = rect(cv); off = {l: R.l, t: R.t}; return true; }
    return true;
  });
  if (off && Array.isArray(rec)) {
    rec.forEach(r => {
      if (r.a < 0.05 || r.w < 1) return;
      items.push({kind: 'canvas', l: off.l + r.x, t: off.t + r.y - r.h / 2, r: off.l + r.x + r.w,
                  b: off.t + r.y + r.h / 2, txt: r.t, op: r.a, minfs: r.h, tag: '画布文字',
                  up: [], down: [], clip: null, p: -1, color: null, bg: null});
    });
  }
  out.items = items.map(({el, ...rest}) => rest);
  out.panels = panels.map(({el, ...rest}) => rest);
  return out;
}"""


def strip_comments(text: str) -> str:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    return text


def static_lint(tpl: Path):
    """只做提示，不判失败：模板里这些写法会让逐帧渲染漂移。"""
    warns = []
    if not tpl.exists():
        return warns
    body = strip_comments(tpl.read_text(encoding="utf-8"))
    checks = [
        (r"Math\.random\s*\(", "Math.random()"),
        (r"Date\.now\s*\(", "Date.now()"),
        (r"performance\.now\s*\(", "performance.now()"),
        (r"requestAnimationFrame\s*\(", "requestAnimationFrame"),
        (r"@keyframes", "@keyframes"),
        (r"(?<![\w-])transition\s*:", "CSS transition"),
        (r"(?<![\w-])animation\s*:", "CSS animation"),
    ]
    for pat, name in checks:
        if re.search(pat, body):
            warns.append(f"模板里出现 {name}，逐帧渲染会漂移；动画一律由 render(t) 计算")
    if "getContext('2d')" in body or 'getContext("2d")' in body:
        if "clearRect" not in body:
            warns.append("页面用了 Canvas2D 却没清屏，检查每帧是否从 L.begin() 起手")
        if "setTransform" not in body:
            warns.append("Canvas2D 没有每帧复位变换，画面会逐帧累积偏移")
        if len(re.findall(r"\.fillText\s*\(", body)) > 1:
            warns.append("有文字绕过 C2.text 直接用 fillText 绘制，版式预检查不到这些文字；改用 C2.text / C2.chip")
    return warns


# ---------- 版式计算 ----------

def _area(r):
    return max(0.0, r["r"] - r["l"]) * max(0.0, r["b"] - r["t"])


def _inter(a, b):
    l, t = max(a["l"], b["l"]), max(a["t"], b["t"])
    r, b_ = min(a["r"], b["r"]), min(a["b"], b["b"])
    if r <= l or b_ <= t:
        return None
    return {"l": l, "t": t, "r": r, "b": b_}


def _rgba(c):
    m = re.search(r"rgba?\(([^)]+)\)", c or "")
    if not m:
        return None
    p = [float(x) for x in re.split(r"[ ,/]+", m.group(1).strip()) if x]
    return p if len(p) >= 3 else None


def _lum(rgb):
    def f(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])


def _contrast(fg, bg):
    a, b = _rgba(fg), _rgba(bg)
    if not a or not b:
        return None
    k = a[3] if len(a) > 3 else 1.0
    if k < 1.0:  # 半透明前景先合成到背景上
        a = [a[i] * k + b[i] * (1 - k) for i in range(3)]
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _label(it):
    t = re.sub(r"\s+", " ", it["txt"].strip())
    t = t[:14] + "…" if len(t) > 14 else t
    return f"「{t}」{it['tag']}"


def _exceed(r, box):
    """r 超出 box 的方向与像素，没超出返回 None。"""
    d = {"左": box["l"] - r["l"], "上": box["t"] - r["t"], "右": r["r"] - box["r"], "下": r["b"] - box["b"]}
    k = max(d, key=d.get)
    return (k, d[k]) if d[k] > 0 else None


class Layout:
    """逐个采样时刻收集版式问题，按内容去重后汇总输出。"""

    def __init__(self, min_font):
        self.min_font = min_font
        self.issues = {}   # key -> {sev, kind, msg, times, segs}
        self.samples = 0

    def add(self, sev, kind, key, msg, t, seg):
        it = self.issues.get(key)
        if it is None:
            self.issues[key] = {"sev": sev, "kind": kind, "msg": msg, "times": [t], "segs": [seg.get("index", 0)]}
        else:
            if sev == "FAIL":
                it["sev"] = "FAIL"
            it["times"].append(t)
            k = seg.get("index", 0)
            if k not in it["segs"]:
                it["segs"].append(k)

    def feed(self, t, seg, d, settled):
        items, panels = d["items"], d["panels"]
        self.samples += 1
        vis = [it for it in items if it["op"] >= 0.05]
        if settled and not vis:
            self.add("WARN", "空镜", ("empty", seg.get("index", 0)), "整段没有任何可见文字，只有背景或图形", t, seg)

        for it in vis:
            lab, r = _label(it), it
            if r["r"] > W + 1 or r["l"] < -1 or r["b"] > H + 1 or r["t"] < -1:
                ex = _exceed(r, {"l": 0, "t": 0, "r": W, "b": H})
                self.add("FAIL", "出画", ("frame", it["tag"], it["txt"]), f"文字超出画面：{lab} {ex[0]}侧超出 {ex[1]:.0f}px", t, seg)
            elif it["kind"] != "sub":
                if r["t"] < TOP - 1:
                    self.add("FAIL", "压顶栏", ("hdr", it["tag"], it["txt"]), f"文字压到顶栏：{lab} 顶边 y={r['t']:.0f}（顶栏到 y={TOP}）", t, seg)
                elif r["b"] > SUB_TOP + 1:
                    self.add("FAIL", "压字幕", ("sub", it["tag"], it["txt"]), f"文字压到字幕区：{lab} 底边 y={r['b']:.0f}（字幕区从 y={SUB_TOP} 开始）", t, seg)
                elif r["b"] > SAFE_Y:
                    self.add("WARN", "贴字幕线", ("safe", it["tag"], it["txt"]), f"文字低于安全线 y={SAFE_Y}：{lab} 底边 y={r['b']:.0f}，字幕出现时会被压住", t, seg)
            if it["kind"] == "sub":
                lines = (r["b"] - r["t"]) / 60.0
                if lines > 2.5:
                    self.add("FAIL", "字幕行数", ("sublines",), f"字幕超过三行（高 {r['b'] - r['t']:.0f}px），会盖住主区画面", t, seg)
                elif lines > 1.5:
                    self.add("WARN", "字幕行数", ("sublines",), "字幕排成两行，上行会伸进主区下方；可把这条字幕断成两条", t, seg)
            if it["minfs"] < self.min_font:
                self.add("WARN", "字号偏小", ("fs", it["tag"], it["minfs"]),
                         f"字号偏小：{lab} {round(it['minfs'], 1):g}px（下限 {self.min_font:g}px，手机上看不清）", t, seg)
            if it.get("clip"):
                ex = _exceed(r, it["clip"])
                if ex and ex[1] > 2:
                    self.add("WARN", "文字被裁切", ("clip", it["tag"], it["txt"]),
                             f"文字被裁切：{lab} 超出 {it['clip']['tag']} {ex[0]}侧 {ex[1]:.0f}px", t, seg)

        # 文字与文字、文字与面板
        opaque_foreign = set()
        for i, a in enumerate(vis):
            for j in range(i + 1, len(vis)):
                b = vis[j]
                if j in a["up"] or i in b["up"]:
                    continue
                I = _inter(a, b)
                if not I or I["r"] - I["l"] < 6 or I["b"] - I["t"] < 6:
                    continue
                ratio = _area(I) / max(1.0, min(_area(a), _area(b)))
                if ratio < 0.03:
                    continue
                pair = tuple(sorted((a["tag"] + a["txt"], b["tag"] + b["txt"])))
                if ratio >= 0.15 and min(a["op"], b["op"]) >= 0.6:
                    self.add("FAIL", "文字重叠", pair, f"文字重叠：{_label(a)} × {_label(b)}，重叠 {ratio:.0%}", t, seg)
                else:
                    self.add("WARN", "文字贴边", pair, f"文字贴边或轻微重叠：{_label(a)} × {_label(b)}，重叠 {ratio:.0%}", t, seg)
                opaque_foreign.add(i); opaque_foreign.add(j)

            if a["kind"] != "dom":
                continue
            own = {a.get("p", -1)}
            if a.get("p", -1) >= 0:
                own |= set(panels[a["p"]]["up"])
            for q in panels:
                qi = q["idx"]
                if qi in own or qi in a["down"]:
                    continue
                I = _inter(a, q)
                if not I:
                    continue
                ratio = _area(I) / max(1.0, _area(a))
                if ratio >= 0.1:
                    opaque_foreign.add(i)
                    sev = "FAIL" if ratio >= 0.5 else "WARN"
                    self.add(sev, "压别的面板", (a["tag"] + a["txt"], q["tag"]),
                             f"文字压在别的面板上：{_label(a)} 压住 {q['tag']}，占文字面积 {ratio:.0%}", t, seg)
            if a.get("p", -1) >= 0:
                ex = _exceed(a, panels[a["p"]])
                if ex and ex[1] > 4:
                    self.add("WARN", "撑出面板", (a["tag"] + a["txt"], "own"),
                             f"文字撑出自己的面板：{_label(a)} 超出 {panels[a['p']]['tag']} {ex[0]}侧 {ex[1]:.0f}px", t, seg)

        # 面板与面板
        for p in panels:
            for q in panels:
                if q["idx"] <= p["idx"]:
                    continue
                if q["idx"] in p["up"] or p["idx"] in q["up"]:
                    continue
                I = _inter(p, q)
                if not I:
                    continue
                ratio = _area(I) / max(1.0, min(_area(p), _area(q)))
                if ratio < 0.05:
                    continue
                pair = tuple(sorted((p["tag"], q["tag"])))
                if ratio >= 0.2 and min(p["op"], q["op"]) >= 0.8:
                    self.add("FAIL", "面板重叠", pair, f"面板重叠：{p['tag']} × {q['tag']}，重叠 {ratio:.0%}", t, seg)
                else:
                    self.add("WARN", "面板贴边", pair, f"面板贴边或轻微重叠：{p['tag']} × {q['tag']}，重叠 {ratio:.0%}", t, seg)

        # 对比度：只看压在纯色底上的 DOM 文字
        for i, a in enumerate(vis):
            if (a["kind"] != "dom" or i in opaque_foreign or not a.get("bg") or not a.get("color")
                    or a["op"] < 0.8 or not re.search(r"[\w\u4e00-\u9fff]{2,}", a["txt"].strip())):
                continue  # 纯符号（箭头、序号点）与入场中的半透明文字不查
            cr = _contrast(a["color"], a["bg"])
            if cr is None:
                continue
            floor = 4.5 if a["minfs"] >= 28 else 3.0
            if cr < floor:
                sev = "FAIL" if cr < 2.0 else "WARN"
                self.add(sev, "对比度", (a["tag"], a["color"], a["bg"]),
                         f"文字对比度偏低：{_label(a)} {cr:.1f}:1（前景 {a['color']}，背景 {a['bg']}；"
                         f"{'正文建议不低于 4.5:1' if floor > 3 else '小字建议不低于 3:1'}）", t, seg)

    def report(self):
        rows = sorted(self.issues.values(), key=lambda x: (x["sev"] != "FAIL", x["times"][0]))
        return self.samples, rows


def sample_times(tl, cap):
    """每段取字幕出现后的时刻和段末定格时刻；静默段取首、中、末。"""
    pts = []
    for s in tl.get("segments", []):
        cues = s.get("cues") or []
        a, b = float(s["start"]), float(s["end"])
        if cues:
            step = max(1, len(cues) // 4)
            ts = [a + cues[k]["s"] + 0.6 for k in range(0, len(cues), step)]
        else:
            ts = [a + 0.8, (a + b) / 2]
        ts.append(b - 0.3)
        for t in ts:
            t = min(max(t, 0.0), tl["total"])
            if not pts or abs(t - pts[-1][0]) > 0.05:
                pts.append((t, s))
    if len(pts) > cap:
        keep = [pts[round(i * (len(pts) - 1) / (cap - 1))] for i in range(cap)]
        pts = [k for n, k in enumerate(keep) if n == 0 or abs(k[0] - keep[n - 1][0]) > 0.05]
    return pts


def fmt_time(t):
    return f"{int(t // 60):d}:{t % 60:04.1f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--samples", type=int, default=6, help="确定性采样点数量")
    ap.add_argument("--threshold", type=float, default=35.0,
                    help="单帧 __seek 平均耗时告警阈值（毫秒）")
    ap.add_argument("--layout-samples", type=int, default=90, help="版式检查的采样时刻数上限")
    ap.add_argument("--min-font", type=float, default=18.0,
                    help="文字字号下限（像素），低于它给 WARN；注释与正文按规范应不低于 28px，可调成 28 严查")
    ap.add_argument("--no-layout", action="store_true", help="跳过元素版式检查")
    a = ap.parse_args()
    project = Path(a.project).resolve()
    html_path = project / "index.html"
    tpl_path = project / "index.template.html"
    if not html_path.exists():
        raise SystemExit("缺少 index.html，先运行 build_voice.py 生成页面")

    fails = []
    warns = list(static_lint(tpl_path))

    def ck(ok, label, detail=""):
        print(("PASS  " if ok else "FAIL  ") + label + (f"  {detail}" if detail else ""))

    def note(msg):
        warns.append(msg)

    layout = None if a.no_layout else Layout(a.min_font)

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--force-color-profile=srgb", "--hide-scrollbars"])
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        errors = []
        page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))
        page.on("console", lambda m: errors.append("console.error: " + m.text)
                if m.type == "error" else None)

        page.goto(html_path.as_uri())
        page.wait_for_timeout(500)
        page.evaluate("document.fonts && document.fonts.ready")

        ck(not errors, "页面加载无报错", "；".join(errors[:3]))
        has_seek = page.evaluate("typeof window.__seek === 'function'")
        ck(has_seek, "window.__seek 可用")

        total = page.evaluate("(window.__meta && window.__meta.total) || 0") if has_seek else 0
        ck(bool(total), "时间轴已注入", f"total {float(total or 0):.2f}s")

        # 页面尺寸
        size = page.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
        if size and (size[0] > 1920 or size[1] > 1080):
            note(f"页面内容溢出画布：{size[0]}x{size[1]}，应为 1920x1080")

        # Canvas 图层规格
        canvases = page.evaluate("""() => {
          const out = [];
          document.querySelectorAll('canvas').forEach((cv, i) => {
            const cs = getComputedStyle(cv);
            const cw = parseFloat(cs.width) || 0, ch = parseFloat(cs.height) || 0;
            out.push({
              i, w: cv.width, h: cv.height, cw, ch,
              ratio: cw ? cv.width / cw : 0,
              dpr: window.devicePixelRatio || 1,
              pe: cs.pointerEvents, cls: cv.className || ''
            });
          });
          return out;
        }""")
        if canvases:
            dpr_cap = page.evaluate("Math.min(2, window.devicePixelRatio || 1)")
            ok = True
            for cv in canvases:
                if abs(cv["ratio"] - dpr_cap) > 0.01:
                    ok = False
                    note(f"画布 #{cv['i']} backing/CSS = {cv['ratio']:.2f}，应为 {dpr_cap:.2f}（否则预览发虚）")
                stage_layer = (cv["cw"], cv["ch"]) == (1920, 1080)
                if cv["cw"] > 1920 or (cv["ch"] > 848 and not stage_layer):
                    note(f"画布 #{cv['i']} 逻辑尺寸 {cv['cw']:.0f}x{cv['ch']:.0f}，"
                         f"超出场景区 1920x848（只有整屏层才用 1920x1080）")
                if cv["pe"] != "none":
                    note(f"画布 #{cv['i']} 没有 pointer-events:none，预览时会挡住点击")
            ck(ok, f"Canvas 图层规格（{len(canvases)} 个）")
            if len(canvases) > 8:
                note(f"画布数量 {len(canvases)} 个，偏多；每个场景 ≤2 层，其余场景用完即弃")

            # 三维层检查（仅在模板含 GL3 时执行）
            gl_info = page.evaluate("""() => {
              const out = {has: !!window.__GL3, avail: false, layers: 0, reason: ''};
              if (!window.__GL3) return out;
              try { out.avail = !!window.__GL3.available(); }
              catch (e) { out.reason = String(e); }
              out.layers = document.querySelectorAll('.gl3layer').length;
              return out;
            }""")
            if gl_info["has"]:
                gl_cvs = [c for c in canvases if "gl3layer" in (c.get("cls") or "")]
                if not gl_info["avail"]:
                    print("INFO  模板含三维层，但当前环境没有 WebGL2；"
                          "三维场景会自动降级（请确认 EG.plane 等 2D 兜底可用）")
                if gl_cvs:
                    for cv in gl_cvs:
                        # GL 必须垫在最下层，z-index 高了会盖住文字
                        z = page.evaluate(
                            "i => getComputedStyle(document.querySelectorAll('.gl3layer')[i]).zIndex",
                            gl_cvs.index(cv))
                        if z not in ("1", "auto", "0"):
                            note(f"三维画布 z-index={z}；应垫在最底层（1），否则会盖住文字层")
                    # 三维场景必须有文字层：文字进 GL 就失去版式预检
                    has_text_layer = page.evaluate("""() => {
                      const scene = document.querySelector('.scene');
                      if (!scene) return false;
                      const domText = (scene.innerText || '').trim().length > 0;
                      const c2 = scene.querySelectorAll('canvas:not(.gl3layer)').length > 0;
                      return domText || c2;
                    }""")
                    if not has_text_layer:
                        note("三维场景没有文字层（既无 DOM 文字、也无 Canvas2D 覆盖层）；"
                             "文字必须留在 L0/L1，GL 只画几何")
                    else:
                        print("INFO  三维层已垫底，文字层存在（L0/L1），符合纪律")
                ck(True, f"三维层检查（可用={gl_info['avail']}，GL 画布 {gl_info['layers']} 个）")
        else:
            print("INFO  未使用 Canvas2D 图层（纯 DOM 场景，跳过画布规格检查）")

        # 单帧耗时（同步 __seek：样式计算 + Canvas 绘制）
        if has_seek and total:
            ms = page.evaluate("""() => {
              const T = window.__meta.total;
              const n = 60, t0 = performance.now();
              for (let i = 0; i < n; i++) window.__seek(T * (i + 0.5) / n);
              return (performance.now() - t0) / n;
            }""")
            if ms > a.threshold:
                note(f"单帧 __seek 平均 {ms:.1f}ms，超过 {a.threshold:.0f}ms；"
                     f"减少图元/粒子，或把静态底图缓存到离屏 canvas")
            else:
                print(f"INFO  单帧 __seek 平均 {ms:.1f}ms")

        # 元素版式：沿时间轴抽样，量可见文字与面板的位置
        if layout is not None and has_seek and total:
            tl_path = project / "timeline.json"
            tl = json.loads(tl_path.read_text(encoding="utf-8")) if tl_path.exists() else {"segments": [], "total": total}
            if tl.get("estimated"):
                print("INFO  时间轴是草稿估算值（配音前检查），采样时刻按估算时长分布；"
                      "配音后请再跑一次本脚本确认版式")
            pts = sample_times(tl, max(10, a.layout_samples))
            has_hook = tpl_path.exists() and "__probeRec" in tpl_path.read_text(encoding="utf-8")
            rec_seen = False
            for t, s in pts:
                page.evaluate("() => { window.__probeRec = []; }")
                page.evaluate("t => window.__seek(t)", t)
                d = page.evaluate(LAYOUT_JS)
                rec_seen = rec_seen or d["rec"] > 0
                layout.feed(t, s, d, settled=(abs(t - (float(s["end"]) - 0.3)) < 0.06))
            if canvases and not rec_seen and not has_hook:
                print("INFO  模板是旧版（C2.text 里没有 __probeRec 钩子），画布上的文字不参与重叠检查；"
                      "可从 assets/starter 复制新的 C2.text 和 render 开头两行")
            n, rows = layout.report()
            n_fail = sum(1 for r in rows if r["sev"] == "FAIL")
            print(("PASS  " if not n_fail else "FAIL  ") + f"元素版式（{n} 个采样时刻：出画 / 压字幕 / 重叠 / 字号 / 对比度）")
            shown = 0
            for r in rows:
                if shown >= 40:
                    break
                ts = r["times"]
                segs = "、".join(f"第{i + 1}段" for i in r["segs"][:3]) + ("等" if len(r["segs"]) > 3 else "")
                print(f"  {r['sev']}  [{fmt_time(ts[0])} 起，{len(ts)} 个采样点，{segs}] {r['msg']}")
                shown += 1
            if len(rows) > shown:
                print(f"  …另有 {len(rows) - shown} 条同类问题未列出")
            for r in rows:
                if r["sev"] == "FAIL":
                    fails.append(f"{r['kind']}（{fmt_time(r['times'][0])}）")

        # 确定性：同一时刻两次独立 seek，截屏应逐像素一致
        if has_seek and total:
            page.evaluate("() => { window.__probeRec = undefined; window.__probeOp = undefined; }")
            same, bad = 0, []
            samples = max(3, a.samples)
            for k in range(samples):
                t = total * (k + 0.5) / samples
                page.evaluate("t => window.__seek(t)", t)
                shot_a = page.screenshot(type="png")
                page.evaluate("() => window.__seek(0)")
                page.evaluate("t => window.__seek(t)", t)
                shot_b = page.screenshot(type="png")
                if shot_a == shot_b:
                    same += 1
                else:
                    bad.append(f"{t:.1f}s")
            ck(same == samples, "同一时刻画面可复现",
               f"{same}/{samples} 采样一致" + (f"，不一致：{'、'.join(bad)}" if bad else ""))

        ck(not errors, "渲染期间无报错", "；".join(errors[:3]))

    for w in warns:
        print("WARN  " + w)
    if fails:
        print("NOT READY: " + " / ".join(dict.fromkeys(fails)))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
