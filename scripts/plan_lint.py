# -*- coding: utf-8 -*-
"""分镜表检查 + 线框图：写动画代码之前，先审画面安排。

用法：
    py plan_lint.py --project <工程目录> [--no-wireframe]

读取：
    分镜.json      每个正文场景的画面安排（字段写法见 references/画面设计与审查.md）
    script.json    段落数，用来确定哪些是正文段
    timeline.json  每条字幕的时刻，用来换算动作的时间

检查（FAIL 阻止进入写代码，WARN 只提示）：
    结构    分镜表存在；每个正文段都有一张分镜卡；必填字段齐全；自审结论已写且不是「不通过」
    逻辑性  每条字幕都有动作回应（或显式 hold）；动作之间不空转；动作和 carry 指向的元素存在；
            同名对象在各段形体一致；旁白里的数字在画面上有显示；正文场景不止一种形体和动作
    美观性  元素在主区内、不低于安全线、互不重叠、彼此留有间距；文字按字数估算放得下；
            同时运动的元素不超过 3 个；主体、强调色、字号、单页文字量不超限；全片版式不超过 3 种

产物（加 --no-wireframe 则不生成）：
    out/storyboard/线框图.html   每个场景一张方框示意图
    out/storyboard/线框图.png    同一内容的截图，写代码前先看一眼间距、对齐和疏密

退出码：没有 FAIL 返回 0，否则返回 1。
"""
import argparse
import html
import json
import re
import sys
from pathlib import Path

MAIN_W, MAIN_H, SAFE_Y = 1920, 848, 818      # 主区坐标；安全线对应页面 y=880
GAP_MAX = 1.2                                # 相邻动作之间允许的最长停顿（秒）
MOVE_TOGETHER_MAX = 3                        # 同一时刻运动的元素上限（--free 下不检查）
GROUP_MAX, ACCENT_MAX, LAYOUT_MAX = 4, 3, 4
TEXT_TOTAL_MAX, ELEMENT_MAX = 60, 16
# --free 下关掉的「统一化压力」规则：它们为了消 WARN 会把每段逼成同一套视觉语言。
# 关掉不等于不检查构图——构图交给 compose_review.py 量占用率、重心、留白与灰度。
FREE_OFF = {"shape_variety", "act_variety", "move_together", "layout_variety"}
NEAR_PX = 16                                 # 两个元素的最小间距（像素）
ROLE_MIN = {"title": 56, "code": 42, "card": 36, "body": 31, "note": 28, "label": 20}
# 15 个动作，与模板 EG 导出表一致（line 2004-2007）。
# highlight 是分镜层的"只做高亮"标注，模板无同名函数，单独放行不列入此表。
VERBS = ("enter", "hold", "carry", "morph", "grow", "gateOpen", "exit", "count",
         "orbit", "flip", "unfold", "assemble", "shatter", "dissolve", "focus")
EASINGS = ("linear", "out", "outQuad", "outExpo", "outBack", "inOutQuart", "outElastic")
# 13 个形体，与模板 EG 导出表一致（line 2002-2003）。
# field 是"场"，画网格/分区/背景容器，不算第七种主体，但它确实是可用的形体。
SHAPES = ("token", "lane", "vessel", "gate", "node", "link", "field",
          "plane", "arc", "column", "beam", "ribbon", "lattice")
FX = ("glow", "grain", "vignette", "scanline", "blur", "dof", "grade",
      "sweep", "stageline", "ghost", "halo", "heroglow", "bignumber", "glitch", "flash")
FX_MAX_PER_SCENE = 2
# P0 表现力：运镜预算、高光白名单、主角尺寸与光、落位停留
CAM_MOVES = ("push", "pull", "carry", "pan", "parallax", "whip")
CAM_MAX_PER_SCENE = 1            # 每镜头最多一次运镜
HERO_MIN = 170                   # 主角图形最小高度（px）
HERO_BIG_MIN = 96                # 主角若是大字，最小字号（px）
SETTLE_MIN = 1.0                 # 末拍落位后至少停留 1.0s（30fps 下 30 帧）
GLITCH_MAX_PER_SCENE = 1        # 每镜头最多一处 GlitchIn
SWEEP_MAX_FILM = 2               # 三轮扫光全片最多 2 处
LAYERS = ("dom", "c2", "gl")
# 八骨架：原四套 + P1 新增四套（layered / fanout / timeline3d / metric）
LAYOUTS = ("capacity", "tree", "growth", "decision",
           "layered", "fanout", "timeline3d", "metric")
# 每套骨架的读法依赖哪些形体；缺了就讲不清（语义检查用）
LAYOUT_SHAPES = {
    "capacity": ("vessel", "gate", "token"),
    "tree": ("gate", "node", "link"),
    "growth": ("node", "link"),
    "decision": ("gate",),
    "layered": ("plane", "beam", "token"),
    "fanout": ("gate", "link", "node", "arc"),
    "timeline3d": ("ribbon", "node"),
    "metric": ("column", "token", "beam"),
}
# 历史别名：早期分镜卡用过这些自由写法，语义等价于某套骨架。
# 保留是为了不把既有工程的正常内容报成问题（别名不参与骨架语义检查）。
LAYOUT_ALIAS = {
    "concept": "growth", "flow": "capacity", "compare": "metric",
    "pipeline": "layered", "parallel": "fanout", "chapters": "timeline3d",
}
# 动作 → 允许作用的形体（语义检查，防止"用错动词"）
VERB_SHAPES = {
    "orbit": ("arc", "node", "token"),
    "flip": ("plane", "node", "vessel", "card"),
    "unfold": ("plane", "ribbon", "vessel"),
    "assemble": ("node", "token", "vessel", "plane"),
    "shatter": ("node", "token", "vessel", "ribbon"),
    "dissolve": ("node", "token", "vessel", "ribbon", "beam"),
    "focus": ("node", "token", "plane", "beam", "arc", "vessel"),
}
NOT_PASSED = re.compile(r"不通过|未通过|待改|未审|有问题|未完成")
STATE_COLOR = {"active": "#2f9e44", "done": "#2f9e44", "data": "#1f6feb",
               "cost": "#d97706", "idle": "#8b95a5"}


def load(path: Path):
    # utf-8-sig：Windows 上不少编辑器和 PowerShell 会写入 BOM，
    # 用纯 utf-8 读会直接抛 JSONDecodeError，报错信息还指向行号，容易误导。
    return json.loads(path.read_text(encoding="utf-8-sig"))


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def rect(e):
    x, y, w, h = num(e.get("x")), num(e.get("y")), num(e.get("w")), num(e.get("h"))
    return {"l": x, "t": y, "r": x + w, "b": y + h, "w": w, "h": h}


def area(r):
    return max(0.0, r["r"] - r["l"]) * max(0.0, r["b"] - r["t"])


def inter(a, b):
    l, t = max(a["l"], b["l"]), max(a["t"], b["t"])
    r, b_ = min(a["r"], b["r"]), min(a["b"], b["b"])
    if r <= l or b_ <= t:
        return None
    return (r - l) * (b_ - t)


def dist(a, b):
    """两个矩形的间距（重叠时为 0）。"""
    dx = max(0.0, a["l"] - b["r"], b["l"] - a["r"])
    dy = max(0.0, a["t"] - b["b"], b["t"] - a["b"])
    return max(dx, dy)


def est_width(text, size):
    """按字数估文字宽度：中日韩字符算 1 个字号，其余算 0.55 个。"""
    return sum(1.0 if ord(ch) > 0x2E80 else 0.55 for ch in text) * size


def check_scene(sc, seg, tl_seg, shape_of, marks, free=False, plan_wl=None):
    """free=True 时不做「形体/动作种类数」「同时运动数」这类统一化检查。

    这些规则本意是防止画面退回卡片淡入，但它们的副作用是：为了让 WARN 消失，
    每段都被凑成「多形体 + 多动作 + 同时只动 3 个」，反而产出同一套视觉语言。
    构图好不好由 compose_review.py 用占用率、重心、留白、灰度语义来量。
    """
    off = FREE_OFF if free else set()
    """检查一张分镜卡。shape_of 是此前各段出现过的对象及其形体。"""
    fails, warns = [], []
    tag = f"第{seg + 1}段「{sc.get('title') or ''}」"
    elements = sc.get("elements") or []
    beats = sc.get("beats") or []
    cues = tl_seg.get("cues") or []
    names = [e.get("name") for e in elements]

    # 结构与自审
    if len(set(names)) != len(names):
        fails.append(f"{tag} 元素名称重复：{[n for n in names if names.count(n) > 1]}")
    review = sc.get("review") or {}
    for key, label in (("logic", "逻辑性"), ("look", "美观性")):
        v = str(review.get(key) or "").strip()
        if not v:
            fails.append(f"{tag} 没有写{label}自审结论（review.{key}）")
        elif NOT_PASSED.search(v):
            fails.append(f"{tag} {label}自审未通过：{v}")

    # 逻辑性：每条字幕都有动作回应
    used = set()
    for i, b in enumerate(beats):
        k = b.get("cue")
        if not isinstance(k, int) or k < 0 or k >= len(cues):
            fails.append(f"{tag} 第 {i + 1} 个动作的 cue={k} 超出范围（本段共 {len(cues)} 条字幕）")
            continue
        used.add(k)
        if num(b.get("dur")) <= 0:
            fails.append(f"{tag} 第 {i + 1} 个动作的时长必须大于 0")
        elif num(b.get("dur")) > 4:
            warns.append(f"{tag} 第 {i + 1} 个动作持续 {num(b['dur']):.1f}s，偏长；拆成两拍更容易看清")
        if b.get("target") and b["target"] not in names:
            fails.append(f"{tag} 动作「{b.get('action')}」指向的元素「{b['target']}」不在本场景的元素表里")
    for k, c in enumerate(cues):
        if k not in used:
            fails.append(f"{tag} 第 {k + 1} 条字幕「{c.get('t', '')}」没有对应的画面动作；"
                         f"是有意停顿就在这条字幕上加一个 hold 动作")

    # 逻辑性：动作之间不空转
    spans = sorted((tl_seg["start"] + num(cues[b["cue"]]["s"]),
                    tl_seg["start"] + num(cues[b["cue"]]["s"]) + num(b.get("dur")))
                   for b in beats if isinstance(b.get("cue"), int) and 0 <= b["cue"] < len(cues))
    cur_end, busy = None, []
    for s, e in spans:
        if cur_end is not None and s - cur_end > GAP_MAX:
            warns.append(f"{tag} 两个动作之间空转 {s - cur_end:.1f}s（超过 {GAP_MAX}s），观众会以为画面卡住")
        busy.append((s, e))
        cur_end = e if cur_end is None else max(cur_end, e)
    for s, e in busy:
        moving = {b.get("target") for b in beats
                  if isinstance(b.get("cue"), int) and 0 <= b["cue"] < len(cues)
                  and tl_seg["start"] + num(cues[b["cue"]]["s"]) < e
                  and tl_seg["start"] + num(cues[b["cue"]]["s"]) + num(b.get("dur")) > s}
        if "move_together" not in off and len(moving) > MOVE_TOGETHER_MAX:
            warns.append(f"{tag} 同一时刻有 {len(moving)} 个元素在动（{sorted(x for x in moving if x)}），"
                         f"超过 {MOVE_TOGETHER_MAX} 个观众不知道看哪里")
            break

    # 逻辑性：对象身份连续
    for name in sc.get("carry") or []:
        if name not in names:
            fails.append(f"{tag} carry 里的「{name}」不在本场景的元素表里")
        elif name not in shape_of:
            warns.append(f"{tag} carry 里的「{name}」在之前的场景中没有出现过")
    carried = set(sc.get("carry") or [])
    for e in elements:
        n, sh = e.get("name"), e.get("shape")
        if n in carried and n in shape_of and sh and shape_of[n] != sh:
            warns.append(f"{tag} 「{n}」之前是 {shape_of[n]}，这里是 {sh}；同一对象跨场景要用同一种形体")
        if n and sh and n not in carried:
            shape_of[n] = sh          # 延续过来的对象保留它最初的形体

    # 逻辑性：正文场景不止一种形体和动作
    shapes = {e.get("shape") for e in elements if e.get("shape")}
    if ("shape_variety" not in off and len(shapes) < 2
            and not sc.get("static")):   # 标题页、结论页可以只有一种形体
        warns.append(f"{tag} 只用到 {len(shapes)} 种形体；正文场景至少 2 种，否则容易退回卡片淡入")
    acts = {b.get("action") for b in beats}
    if "act_variety" not in off and len(acts) < 2 and not sc.get("static"):
        warns.append(f"{tag} 只有 {len(acts)} 种动作；至少 2 个不同动作，画面才讲得清过程")
    for a in acts:
        if a not in VERBS and a != "highlight":
            warns.append(f"{tag} 动作「{a}」不在形体语法的十五个动作里，确认是否有等价的写法")

    # 逻辑性：形体名必须是已知形体（基线 6 种 + P1 扩展 7 种，共 13 种）
    for sh in shapes:
        if sh not in SHAPES and sh not in ("field", "chip", "text", "card", "label"):
            warns.append(f"{tag} 形体「{sh}」不在十三个形体里；确认是否有等价的写法")

    # 逻辑性：动作与形体匹配（防止"用错动词"）
    shape_of_el = {e.get("name"): e.get("shape") for e in elements if e.get("name")}
    for b in beats:
        act, tgt = b.get("action"), b.get("target")
        allowed = VERB_SHAPES.get(act)
        if allowed and tgt in shape_of_el:
            sh = shape_of_el[tgt]
            if sh and sh not in allowed:
                warns.append(f"{tag} 动作「{act}」作用在 {sh}「{tgt}」上不匹配；"
                             f"{act} 只适用于 {'/'.join(allowed)}")
        ez = b.get("easing")
        if ez and ez not in EASINGS:
            warns.append(f"{tag} 动作「{act}」的 easing「{ez}」不在缓动库里（可选 {'/'.join(EASINGS)}）")

    # 逻辑性：声明的 shapes 必须在 elements 里真的出现
    for sh in sc.get("shapes") or []:
        if sh and sh not in shapes:
            warns.append(f"{tag} shapes 里声明了「{sh}」，但没有任何元素用它；删掉或补上元素")

    # 表现力：FX 克制 + 3D 场景纪律
    fx = sc.get("fx") or []
    if len(fx) > FX_MAX_PER_SCENE:
        warns.append(f"{tag} 启用了 {len(fx)} 种光效（{'/'.join(fx)}），超过 {FX_MAX_PER_SCENE} 种；"
                     f"光效过多会糊，也会掩盖信息")
    for f in fx:
        if f not in FX:
            warns.append(f"{tag} 光效「{f}」不在可用光效里（可选 {'/'.join(FX)}）")
    layer = sc.get("layer")
    if layer and layer not in LAYERS:
        warns.append(f"{tag} layer「{layer}」不合法，只能是 dom / c2 / gl")
    if layer == "gl":
        if not sc.get("camera"):
            fails.append(f"{tag} 声明了 layer:'gl' 但没有写 camera；三维场景必须给出镜头参数")
        else:
            cam = sc.get("camera")
            if not isinstance(cam, dict):
                fails.append(f"{tag} camera 应写成对象，例如 "
                             f'{{"yaw":0.6,"pitch":0.42,"dist":9.5}}')
            else:
                miss = [k for k in ("yaw", "pitch", "dist") if k not in cam]
                if miss:
                    fails.append(f"{tag} camera 缺少 {'/'.join(miss)}；"
                                 f"镜头要有 yaw/pitch/dist 才能确定视角")
                pitch = num(cam.get("pitch"), 0.0)
                if pitch > 1.35:
                    warns.append(f"{tag} camera.pitch={pitch:.2f} 接近正俯视（π/2≈1.57），"
                                 f"层与层的重叠会看不清；建议 0.3–0.9")
                elif pitch < 0.08:
                    warns.append(f"{tag} camera.pitch={pitch:.2f} 几乎平视，"
                                 f"层板会压成一条线；建议 0.3–0.9")
                cam_dist = num(cam.get("dist"), 0.0)
                if cam_dist and cam_dist < 4:
                    warns.append(f"{tag} camera.dist={cam_dist:.1f} 太近，几何容易出画；建议 ≥6")
        # 3D 层不许放文字：文字一律留在 DOM / Canvas2D，否则版式预检查不到
        for e in elements:
            if e.get("depth") is not None and e.get("text"):
                fails.append(f"{tag} 三维元素「{e.get('name')}」带了 text；"
                             f"文字必须留在 DOM / Canvas2D 层（三维层只画几何）")

    # 表现力（P0）：运镜预算
    cam = sc.get("camera")
    if isinstance(cam, list):
        moves = [m for m in cam if m]
        if len(moves) > CAM_MAX_PER_SCENE:
            warns.append(f"{tag} 运镜 {len(moves)} 次（{'/'.join(moves)}），每镜头最多 {CAM_MAX_PER_SCENE} 次")
        for m in moves:
            if m not in CAM_MOVES:
                warns.append(f"{tag} 运镜「{m}」不在运镜词汇里（可选 {'/'.join(CAM_MOVES)}）")

    # 表现力（P0）：高光白名单与克制
    hl = [f for f in fx if f in ("sweep", "stageline", "ghost", "halo", "heroglow", "bignumber", "glitch", "flash")]
    if "glitch" in hl:
        if len([x for x in hl if x == "glitch"]) > GLITCH_MAX_PER_SCENE:
            warns.append(f"{tag} 本场景 GlitchIn 超过 {GLITCH_MAX_PER_SCENE} 处；闪烁只给重点词，满屏闪会像掉帧")
    if "sweep" in hl or "stageline" in hl or "ghost" in hl:
        wl = plan_wl.get("sweep") if plan_wl else None
        if wl is not None and seg not in wl:
            fails.append(f"{tag} 用了扫光/舞台光线/幽灵轮廓，但没写进分镜.json 的 whitelist.sweep；"
                         f"三轮扫光是全片最贵的一招，只给白名单里的镜头（全片 ≤{SWEEP_MAX_FILM} 处）")

    # 表现力（P0）：主角尺寸与光
    hero = sc.get("hero")
    if hero:
        he = next((e for e in elements if e.get("name") == hero), None)
        if he is None:
            warns.append(f"{tag} 声明了主角「{hero}」，但元素表里没有这个对象")
        else:
            h = num(he.get("h"))
            size = num(he.get("size"))
            big = size >= HERO_BIG_MIN
            if not big and h < HERO_MIN:
                warns.append(f"{tag} 主角「{hero}」高 {h:.0f}px，小于 {HERO_MIN}px；"
                             f"主角要么图形 ≥{HERO_MIN}px，要么大字 ≥{HERO_BIG_MIN}px")
            has_light = (he.get("light") or he.get("glow")
                         or any(f in ("halo", "heroglow") for f in hl))
            if not has_light:
                warns.append(f"{tag} 主角「{hero}」没有带光；主角必带光，配角才不发光")

    # 表现力（P0）：落位停留
    exit_beats = [b for b in beats if b.get("action") == "exit"]
    if exit_beats:
        last_hold = max((num(b.get("dur")) for b in beats if b.get("action") in ("hold", "enter", "carry", "morph", "grow", "gateOpen")),
                        default=0.0)
        if last_hold < SETTLE_MIN:
            warns.append(f"{tag} 末拍落位后只停 {last_hold:.1f}s，少于 {SETTLE_MIN:.1f}s；"
                         f"落位后要留出稳定期再离场，观众才看得清结论")

    # 逻辑性：骨架名合法 + 骨架与形体/动作一致（P1 新增四骨架）
    raw_plan = sc.get("layout") or sc.get("plan")
    plan_name = LAYOUT_ALIAS.get(raw_plan, raw_plan)   # 历史别名先归一
    is_alias = raw_plan in LAYOUT_ALIAS
    if plan_name and not is_alias:
        if plan_name not in LAYOUTS:
            warns.append(f"{tag} 骨架「{plan_name}」不在八骨架里（可选 {'/'.join(LAYOUTS)}）")
        else:
            need = LAYOUT_SHAPES.get(plan_name) or ()
            lack = [s for s in need if s not in shapes]
            if lack:
                warns.append(f"{tag} 用了 {plan_name} 骨架，但没画 {'/'.join(lack)}；"
                             f"这套骨架的读法依赖这些形体")

    # 逻辑性：分层骨架必须真的"分层"（≥2 层才有深度关系可读）
    if plan_name == "layered" and not is_alias:
        n_plane = shapes.count("plane")
        if n_plane < 2:
            warns.append(f"{tag} layered 骨架只有 {n_plane} 个 plane；"
                         f"分层的本质是深度关系，至少 2 层才读得出")
        if "beam" not in shapes:
            warns.append(f"{tag} layered 骨架没画 beam；跨层调用要靠光柱才看得见「穿过了几层」")

    # 逻辑性：并行骨架必须"同时出发"（各 lane 的 t0 差距过大就不是并行）
    if plan_name == "fanout" and not is_alias:
        t0s = [num(b.get("t0")) for b in beats if b.get("t0") is not None]
        if len(t0s) >= 2:
            spread = max(t0s) - min(t0s)
            if spread > 0.8:
                warns.append(f"{tag} fanout 骨架的各路起点相差 {spread:.2f}s；"
                             f"并行的「同时性」要求各路几乎同时出发（≤0.8s）")

    # 逻辑性：量纲骨架的柱必须"物理可感"（最高柱至少是最矮柱的 2 倍）
    if plan_name == "metric" and not is_alias:
        vals = [num(e.get("value")) for e in elements
                if e.get("shape") == "column" and num(e.get("value")) > 0]
        if len(vals) >= 2:
            ratio = max(vals) / max(vals and min(vals) or 1, 1e-9)
            if ratio < 2.0:
                warns.append(f"{tag} metric 骨架的最高柱只比最矮柱高 {ratio:.1f} 倍；"
                             f"数量差异要物理可感（建议 ≥2 倍），否则观众读不出差别")

    # 逻辑性：时空骨架的时间必须单调递增（缎带不能倒流）
    if plan_name == "timeline3d" and not is_alias:
        ts = [num(b.get("t")) for b in beats if b.get("t") is not None]
        if len(ts) >= 2 and any(ts[i] > ts[i + 1] + 1e-6 for i in range(len(ts) - 1)):
            warns.append(f"{tag} timeline3d 骨架的节点时间不是递增的；"
                         f"时间轴要按发生顺序排，倒流会让「过去/现在/未来」读不出来")

    # 逻辑性：旁白里的数字要上画面
    shown = " ".join(str(x) for x in [sc.get("title"), sc.get("goal")]
                     + [e.get("text", "") for e in elements] + [b.get("note", "") for b in beats]
                     + list(marks.get("shown", [])))
    missing = []
    for n in re.findall(r"\d+(?:\.\d+)?", str(tl_seg.get("text") or "")):
        if n not in shown and n.lstrip("0") not in shown:
            missing.append(n)
    if missing:
        warns.append(f"{tag} 旁白念到的数字 {missing} 没有出现在画面文字里；关键数字应当在画面上标出来")

    # 美观性：位置、重叠、间距、文字宽度
    over = {frozenset((e.get("over"), e.get("name"))) for e in elements if e.get("over")}
    rects = [rect(e) for e in elements]
    for i, e in enumerate(elements):
        r = rects[i]
        if r["w"] <= 0 or r["h"] <= 0:
            warns.append(f"{tag} 元素「{e.get('name')}」没有填写宽高，无法检查位置")
            continue
        if r["l"] < 0 or r["t"] < 0 or r["r"] > MAIN_W or r["b"] > MAIN_H:
            fails.append(f"{tag} 元素「{e.get('name')}」超出主区（x {r['l']:.0f}–{r['r']:.0f}，y {r['t']:.0f}–{r['b']:.0f}；"
                         f"主区为 0–{MAIN_W} × 0–{MAIN_H}）")
            marks["bad"].add((seg, e.get("name")))
        elif r["b"] > SAFE_Y:
            warns.append(f"{tag} 元素「{e.get('name')}」底边 y={r['b']:.0f} 低于安全线 {SAFE_Y}（页面 y=880），"
                         f"字幕出现时会被压住")
        for j in range(i + 1, len(elements)):
            o = elements[j]
            if rects[j]["w"] <= 0 or rects[j]["h"] <= 0:
                continue
            ov = inter(r, rects[j])
            allowed = frozenset((e.get("name"), o.get("name"))) in over
            if ov and not allowed:
                ratio = ov / max(1.0, min(area(r), area(rects[j])))
                fails.append(f"{tag} 元素「{e.get('name')}」和「{o.get('name')}」重叠 {ratio:.0%}；"
                             f"有意叠放（标签压在节点上）就给上层元素写 over 字段")
                marks["bad"].add((seg, e.get("name")))
                marks["bad"].add((seg, o.get("name")))
            elif not ov and dist(r, rects[j]) < NEAR_PX:
                warns.append(f"{tag} 元素「{e.get('name')}」和「{o.get('name')}」只隔 {dist(r, rects[j]):.0f}px，"
                             f"显得挤；建议留 {NEAR_PX}px 以上")
        text = str(e.get("text") or "")
        if text:
            size = num(e.get("size"), ROLE_MIN.get(e.get("role"), ROLE_MIN["body"]))
            lines = max(1, int((r["h"] - 8) // (size * 1.4)))
            need = est_width(text, size)
            if need > r["w"] * lines * 0.94:
                warns.append(f"{tag} 「{e.get('name')}」的文字约需 {need:.0f}px 宽，元素只有 {r['w']:.0f}px × {lines} 行；"
                             f"加宽、缩短文案或减小字号")
            if size < 18:
                fails.append(f"{tag} 「{e.get('name')}」字号 {size:g}px 太小，手机上看不清")
            elif size < ROLE_MIN.get(e.get("role"), 0):
                warns.append(f"{tag} 「{e.get('name')}」字号 {size:g}px，低于{e.get('role')}一档的下限 "
                             f"{ROLE_MIN[e.get('role')]}px")

    # 美观性：数量上限
    side = {"chip", "text", "card", "label"}        # 说明、卡片不算主体
    groups = sc.get("groups") or len({e.get("shape") for e in elements
                                      if e.get("shape") not in side and e.get("name") not in carried})
    if groups > GROUP_MAX:
        warns.append(f"{tag} 有 {groups} 组主体，超过 {GROUP_MAX} 组；拆成两段讲")
    states = {e.get("state") for e in elements if e.get("state") and e.get("state") != "idle"}
    colors = {STATE_COLOR.get(x) for x in states}
    if len(colors) > ACCENT_MAX:
        warns.append(f"{tag} 用了 {len(colors)} 种状态色（{sorted(states)}），超过 {ACCENT_MAX} 种")
    total = sum(len(str(e.get("text") or "")) for e in elements)
    if total > TEXT_TOTAL_MAX:
        warns.append(f"{tag} 画面文字共 {total} 字，超过 {TEXT_TOTAL_MAX} 字；一页只留要讲的那几句")
    if len(elements) > ELEMENT_MAX:
        warns.append(f"{tag} 画面上有 {len(elements)} 个元素，偏多；观众一次记不住")
    return fails, warns


def scene_badges(sc):
    """场景头右侧的小徽标：显示主层、光效、镜头，一眼看出"这场景用了什么表现力"。"""
    bits = []
    layer = sc.get("layer")
    if layer:
        bits.append(f'<u class="ly">{html.escape(str(layer))}</u>')
    for f in sc.get("fx") or []:
        bits.append(f'<u class="fx">{html.escape(str(f))}</u>')
    cam = sc.get("camera")
    if cam:
        bits.append('<u class="cam">cam</u>')
    return "".join(bits)


def build_html(plan, problems):
    """把分镜表画成方框示意图：每个场景一张，下方列出动作。"""
    sc_html = []
    for sc in plan.get("scenes", []):
        seg = sc.get("seg")
        boxes = []
        for e in sc.get("elements") or []:
            r = rect(e)
            color = STATE_COLOR.get(e.get("state"), "#6b7686")
            bad = (seg, e.get("name")) in problems["bad"]
            dash = "" if e.get("state") else "border-style:dashed;"
            label = html.escape(str(e.get("name") or ""))
            text = html.escape(str(e.get("text") or ""))
            # 等轴测投影：三维元素（带 depth）按 (x - z*0.5, y + z*0.35) 投到平面，
            # 这样写代码前就能看出"层与层有没有错开、是否挤在一起"。
            d = num(e.get("depth"), 0.0)
            x = r["l"] - d * 0.5
            y = r["t"] + d * 0.35
            dtag = f'<em>d{d:.0f}</em>' if e.get("depth") is not None else ""
            boxes.append(
                f'<div class="el{" bad" if bad else ""}" style="left:{x:.0f}px;top:{y:.0f}px;'
                f'width:{max(8, r["w"]):.0f}px;height:{max(8, r["h"]):.0f}px;border-color:{color};{dash}">'
                + (f'<b>{label}</b>{dtag}<i>{text}</i>' if r["h"] < 60 and text
                   else f'<b>{label}</b>{dtag}')
                + (f'<span>{text}</span>' if text and not (r["h"] < 60) else "") + "</div>")
        beats = "".join(
            f'<li><em>#{b.get("cue")}</em> {html.escape(str(b.get("action")))} '
            f'<b>{html.escape(str(b.get("target") or ""))}</b> {num(b.get("dur")):.1f}s'
            + (f' · {html.escape(str(b.get("note")))}' if b.get("note") else "") + "</li>"
            for b in sc.get("beats") or [])
        sc_html.append(
            f'<section><div class="hd"><b>第{num(seg) + 1:.0f}段 · {html.escape(str(sc.get("title") or ""))}</b>'
            f'<span>{html.escape(str(sc.get("goal") or ""))}</span>'
            f'{scene_badges(sc)}</div>'
            f'<div class="wrap"><div class="main"><div class="safe"></div><div class="sub">字幕区</div>'
            + "".join(boxes) + "</div></div>"
            + (f'<ul class="bt">{beats}</ul>' if beats else "") + "</section>")
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><meta charset=\"utf-8\"><title>分镜线框图</title><style>"
            "body{margin:0;padding:24px;background:#f4f5f7;color:#1f2937;"
            "font-family:\"Microsoft YaHei\",\"PingFang SC\",sans-serif}"
            "main{display:grid;grid-template-columns:repeat(2,984px);gap:24px}"
            "section{background:#fff;border:1px solid #d9dde3;border-radius:8px;padding:14px 12px 10px}"
            ".hd{display:flex;gap:14px;align-items:baseline;font-size:17px;margin-bottom:10px}"
            ".hd span{color:#5b6472;font-size:14px}"
            ".wrap{width:960px;height:424px;overflow:hidden;border:1px solid #c9ced6;background:#fbfcfd}"
            ".main{position:relative;width:1920px;height:848px;transform:scale(.5);transform-origin:0 0;"
            "background:linear-gradient(#ffffff,#f7f9fb)}"
            ".safe{position:absolute;left:0;right:0;top:818px;border-top:2px dashed #e0a800}"
            ".sub{position:absolute;left:0;right:0;top:818px;height:30px;background:rgba(224,32,32,.07);"
            "font-size:20px;color:#b42318;padding-left:16px}"
            ".el{position:absolute;border:3px solid;border-radius:8px;background:rgba(255,255,255,.9);"
            "padding:6px 8px;overflow:hidden}"
            ".el b{display:block;font-size:26px;line-height:1.2}"
            ".el span{display:block;font-size:22px;color:#374151}"
            ".el i{font-style:normal;font-size:20px;color:#374151;margin-left:8px}"
            ".el em{font-style:normal;font-size:18px;color:#1f6feb;font-weight:700;margin-left:8px}"
            ".el.bad{background:rgba(224,32,32,.12);box-shadow:0 0 0 3px #e02020}"
            "u.ly,u.fx,u.cam{font-style:normal;font-size:13px;padding:2px 8px;border-radius:10px;"
            "background:#eef2f7;color:#334155;margin-left:6px}"
            "u.fx{background:#fff4e5;color:#9a5b00}u.cam{background:#e8f7ee;color:#1f7a44}"
            ".bt{margin:10px 0 0;padding-left:20px;font-size:14px;line-height:1.6;color:#374151}"
            ".bt em{font-style:normal;color:#1f6feb;margin-right:6px}"
            "</style><main>" + "".join(sc_html) + "</main></html>")


def shoot(project: Path, page_html: str):
    """用浏览器把线框页截成一张图；浏览器起不来时只保留网页。"""
    out = project / "out" / "storyboard"
    out.mkdir(parents=True, exist_ok=True)
    (out / "线框图.html").write_text(page_html, encoding="utf-8")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 2016, "height": 900}, device_scale_factor=1)
            page.goto((out / "线框图.html").as_uri())
            page.wait_for_timeout(200)
            page.screenshot(path=str(out / "线框图.png"), full_page=True)
            browser.close()
    except Exception as exc:  # 线框图只是辅助，失败不阻塞检查
        return f"线框图截图失败（{str(exc).splitlines()[0][:80]}），可手动用浏览器打开 out/storyboard 里的网页查看"
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--no-wireframe", action="store_true", help="只检查，不生成线框图")
    ap.add_argument("--free", action="store_true",
                    help="放松模式：不检查形体/动作种类数、同时运动数、全片版式种类；"
                         "构图交给 compose_review.py 度量")
    a = ap.parse_args()
    project = Path(a.project).resolve()
    fails, warns = [], []
    marks = {"bad": set(), "shown": []}

    def out(sev, msg):
        print(f"{sev}  {msg}")

    plan_path, script_path, tl_path = project / "分镜.json", project / "script.json", project / "timeline.json"
    for p, hint in ((script_path, "先写入讲稿"), (tl_path, "先运行 build_voice.py")):
        if not p.exists():
            raise SystemExit(f"缺少 {p.name}：{hint}")
    script, tl = load(script_path), load(tl_path)
    n = len(script)
    fixed = {0, n - 2, n - 1} if n >= 4 else {0, n - 1}
    body = [i for i in range(n) if i not in fixed]

    plan_path_check = plan_path.exists()
    if not plan_path_check:
        raise SystemExit("缺少 分镜.json：写动画代码前先按 references/画面设计与审查.md 写分镜表")
    plan = load(plan_path)
    scenes = plan.get("scenes") or []
    by_seg = {}
    for sc in scenes:
        by_seg.setdefault(sc.get("seg"), []).append(sc)

    style = None
    tpl = project / "index.template.html"
    if tpl.exists():
        m = re.search(r"style:\s*'([abc])'", tpl.read_text(encoding="utf-8"))
        style = m.group(1) if m else None
    if style and plan.get("style") and plan["style"] != style:
        warns.append(f"分镜表写的风格是 {plan['style']}，模板 CONFIG.style 是 {style}；以模板为准，改分镜表或模板其中之一")

    missing = [i for i in body if i not in by_seg]
    for i in missing:
        fails.append(f"第{i + 1}段没有分镜卡；每个正文段都要先写画面安排")
    out("PASS" if not missing else "FAIL", f"正文段分镜卡 {len(body) - len(missing)}/{len(body)} 张齐全")
    for seg, items in by_seg.items():
        if seg not in body:
            (warns if isinstance(seg, int) and 0 <= seg < n else fails).append(
                f"第{num(seg) + 1:.0f}段是固定段（片头 / 知识一览 / 片尾），不需要分镜卡")
        if len(items) > 1:
            fails.append(f"第{num(seg) + 1:.0f}段有 {len(items)} 张分镜卡，只能有一张")

    plan_wl = plan.get("whitelist") or {}
    sweep_scenes = plan_wl.get("sweep") or []
    if len(sweep_scenes) > SWEEP_MAX_FILM:
        fails.append(f"扫光白名单有 {len(sweep_scenes)} 处（{sweep_scenes}），超过全片 {SWEEP_MAX_FILM} 处；"
                     f"扫光只给核心概念首次登场，宁少勿多")
    shape_of = {}
    for seg in sorted(k for k in by_seg if isinstance(k, int) and k in body):
        sc = by_seg[seg][0]
        f, w = check_scene(sc, seg, tl["segments"][seg], shape_of, marks, free=a.free,
                           plan_wl=plan.get("whitelist"))
        fails += f
        warns += w
        for e in sc.get("elements") or []:
            if e.get("text"):
                marks["shown"].append(str(e["text"]))
    layouts = {sc.get("layout") for items in by_seg.values() for sc in items
               if sc.get("layout") and not sc.get("static")}      # 标题页、结论页不计入版式种类
    if "layout_variety" not in (FREE_OFF if a.free else set()) and len(layouts) > LAYOUT_MAX:
        warns.append(f"全片用了 {len(layouts)} 种版式（{sorted(x for x in layouts if x)}），超过 {LAYOUT_MAX} 种，看起来不统一")

    for f in fails:
        out("FAIL", f)
    for w in warns:
        out("WARN", w)
    if not a.no_wireframe:
        note = shoot(project, build_html(plan, marks))
        if note:
            out("WARN", note)
        else:
            print(f"线框图：{project / 'out' / 'storyboard' / '线框图.png'}")

    if fails:
        print(f"NOT READY: {len(fails)} 项不通过，先改分镜表，再写动画代码")
        return 1
    print("ALL PASS" + (f"（{len(warns)} 条 WARN，逐条确认是否有意为之）" if warns else ""))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
