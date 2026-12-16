# -*- coding: utf-8 -*-
"""体裁检查：写稿和分镜之前，先确定这个知识点属于哪种体裁。

为什么要先判体裁：不判体裁就直接写，所有知识点都会退回同一个样子——
三段正文、每段三张卡片、最后一句结论 chip。体裁决定叙事骨架和视觉语法。

只检查「结构充分性」：
    体裁是否判定、正文段数是否在该体裁区间、必需场景角色是否齐全、
    每张分镜卡是否写了 intent（这段画面要让观众看到什么在发生）。

不检查数量：元素几个、动作几种、形体几种、同时动几个——这些不归它管。
数量型规则会让画面同质化，那正是要避免的。

用法：
    py genre_lint.py --project <工程目录> [--json]

读取：
    分镜.json   顶层的 genre / genre_note，每张卡的 role / intent
    script.json 段落数，用来确定正文段范围

退出码：没有 FAIL 返回 0，否则返回 1。
"""
import argparse
import json
import sys
from pathlib import Path

# 体裁定义：叙事骨架、视觉语法、段数区间、必需/可选场景角色。
# 只列「必须有哪几类场景」，不列「必须有几个元素」。
GENRES = {
    "sequence": {
        "name": "时序类",
        "grammar": "一条贯穿全片的轴，后续每段是镜头沿轴推进，不重画",
        "span": (5, 9),
        "required": ("axis", "step", "close"),
        "optional": ("edge",),
        "anti": "每段重画一套卡片、轴只在第一段出现一次",
    },
    "spatial": {
        "name": "空间类",
        "grammar": "一张地图，先建空间记忆，后续推近局部",
        "span": (4, 7),
        "required": ("map", "zoom"),
        "optional": ("shift", "close"),
        "anti": "第一段画了完整结构，后面全换成卡片",
    },
    "interaction": {
        "name": "交互类",
        "grammar": "双轨/泳道，每次往返是一条带编号的箭头",
        "span": (4, 6),
        "required": ("parties", "round", "outcome"),
        "optional": (),
        "anti": "双方画成并排两卡，靠字幕说「它发过去了」",
    },
    "threshold": {
        "name": "条件类",
        "grammar": "闸门/天平 + 连续参数轴，让跨过那一刻看得见",
        "span": (3, 6),
        "required": ("branch", "verdict"),
        "optional": ("axis",),
        "anti": "直接说「大于 8 就走红黑树」，画面是两个静态方块",
    },
    "fault": {
        "name": "故障类",
        "grammar": "症状与根因同屏可对照，中间连一条定位路径",
        "span": (4, 7),
        "required": ("symptom", "root"),
        "optional": ("trace", "workaround"),
        "anti": "症状一段、根因一段，中间隔 20 秒",
    },
    "contrast": {
        "name": "对比类",
        "grammar": "双栏 + 共享对照轴，同一时刻两边都在",
        "span": (3, 5),
        "required": ("sides", "dimension", "verdict"),
        "optional": (),
        "anti": "左栏讲完再讲右栏，观众靠记忆比较",
    },
}

ALL_ROLES = set()
for _g in GENRES.values():
    ALL_ROLES |= set(_g["required"]) | set(_g["optional"])

# intent 写得太空的判定：以这些词起头、且没有描述「谁对谁做了什么」的，是复述主题
VAGUE_START = ("讲", "介绍", "说明", "展示", "体现", "呈现", "阐述", "讲解", "讲述")
# 描述画面该有的成分：出现方位词、动作词或具名主体，才说明能照着画
CONCRETE = ("合拢", "推进", "进入", "离开", "套住", "包住", "穿过", "展开", "收拢",
            "合并", "分开", "落下", "升起", "推近", "拉远", "沿", "从", "向", "被",
            "左", "右", "上", "下", "内", "外", "之间")


def load(path: Path):
    # utf-8-sig：Windows 编辑器常写 BOM，纯 utf-8 会抛 JSONDecodeError
    return json.loads(path.read_text(encoding="utf-8-sig"))


def body_segments(script):
    """正文段下标：去掉片头、知识一览、片尾。"""
    n = len(script)
    fixed = {0, n - 2, n - 1} if n >= 4 else {0, n - 1}
    return [i for i in range(n) if i not in fixed]


def check_intent(intent):
    """返回问题描述，没问题返回空串。"""
    s = str(intent or "").strip()
    if not s:
        return "没写 intent；一句话说清这段画面要让观众看到什么在发生"
    if len(s) < 8:
        return f"intent「{s}」太短，写到能直接照着画出来"
    if s in ("并列", "并排", "并排展示") or s.replace(" ", "") in ("并排展示", "并列展示"):
        return f"intent「{s}」退化成并列；并列是最弱的一种，说明还没想清楚这个知识点自己的形状"
    # 以「讲/介绍/说明…」起头且不含任何画面成分的，是复述主题而不是描述画面
    if s.startswith(VAGUE_START) and not any(k in s for k in CONCRETE):
        return (f"intent「{s}」是在复述主题，不是描述画面；"
                f"写成「谁从哪个方向对谁做了什么」，例如「夹具从上方合拢，把三个入口一起包住」")
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    plan_path, script_path = project / "分镜.json", project / "script.json"
    if not script_path.exists():
        raise SystemExit("缺少 script.json：先写讲稿")
    script = load(script_path)
    body = body_segments(script)

    if not plan_path.exists():
        raise SystemExit("缺少 分镜.json：写动画代码前先写分镜表，字段见 references/体裁与叙事.md")
    plan = load(plan_path)

    fails, warns = [], []
    genre = str(plan.get("genre") or "").strip()

    scenes = [s for s in (plan.get("scenes") or []) if isinstance(s.get("seg"), int)]
    by_seg = {}
    for sc in scenes:
        by_seg.setdefault(sc["seg"], []).append(sc)

    # 老工程兼容：完全没有体裁痕迹的分镜表（早期写法，只有 elements/beats）
    # 整体降级为 WARN，不打断既有工程的返工；一旦开始写 genre/role/intent，
    # 就必须写全，不能再半途而废。
    used_any = bool(genre) or any(
        str(s.get("role") or "").strip() or str(s.get("intent") or "").strip()
        for s in scenes)
    legacy = not used_any

    # ---- 体裁是否判定 ----
    if not genre:
        msg = ("没有判定体裁（分镜.json 顶层的 genre）；先按 references/体裁与叙事.md 的判定顺序选一个，"
               "不判体裁直接写，所有知识点都会退回同一个样子")
        (warns if legacy else fails).append(msg)
    elif genre not in GENRES:
        fails.append(f"genre「{genre}」不在六种体裁里（可选 {'/'.join(GENRES)}）")
    elif not str(plan.get("genre_note") or "").strip():
        warns.append(f"体裁「{GENRES[genre]['name']}」没写 genre_note；补一句为什么归到这一类，"
                     f"换个人看分镜也能认同")

    # ---- 段数区间 ----
    if genre in GENRES:
        lo, hi = GENRES[genre]["span"]
        n_body = len(body)
        if n_body < lo:
            warns.append(f"{GENRES[genre]['name']}的正文通常 {lo}–{hi} 段，现在只有 {n_body} 段；"
                         f"骨架可能压得太扁，讲不出「{GENRES[genre]['grammar']}」")
        elif n_body > hi:
            warns.append(f"{GENRES[genre]['name']}的正文通常 {lo}–{hi} 段，现在有 {n_body} 段；"
                         f"考虑合并，或拆成系列")

    # ---- 必需场景角色 ----
    roles_used = {}
    for seg, items in by_seg.items():
        if seg not in body:
            continue
        for sc in items:
            r = str(sc.get("role") or "").strip()
            if r:
                roles_used.setdefault(r, []).append(seg)

    if genre in GENRES:
        g = GENRES[genre]
        missing = [r for r in g["required"] if r not in roles_used]
        if missing:
            detail = "、".join(f"{r}（{ROLE_HINT.get(r, r)}）" for r in missing)
            fails.append(f"{g['name']}缺少必需场景角色：{detail}；"
                         f"这类体裁的视觉语法是「{g['grammar']}」，缺了它就讲不成")
        if g["optional"] and not any(r in roles_used for r in g["optional"]):
            warns.append(f"{g['name']}没有用任何可选角色（{'/'.join(g['optional'])}）；"
                         f"不是必须，但用了画面层次会更清楚")

    # ---- 未知角色 ----
    unknown = sorted(set(roles_used) - ALL_ROLES)
    if unknown:
        warns.append(f"场景角色 {unknown} 不在体裁定义里；"
                     f"可选 {'/'.join(sorted(ALL_ROLES))}，确认写法")

    # ---- 每张卡的 intent ----
    no_intent = []
    for seg in sorted(by_seg):
        if seg not in body:
            continue
        for sc in by_seg[seg]:
            tag = f"第{seg + 1}段「{sc.get('title') or sc.get('goal') or ''}」"
            bad = check_intent(sc.get("intent"))
            if bad:
                if not sc.get("intent"):
                    no_intent.append(tag)
                else:
                    warns.append(f"{tag} {bad}")
    if no_intent:
        if legacy:
            warns.append(f"{len(no_intent)} 张分镜卡没写 intent（{no_intent[0]} 等）；"
                         f"老工程不强制，新写的分镜每张都要有一句")
        else:
            for tag in no_intent:
                fails.append(f"{tag} 没写 intent；一句话说清这段画面要让观众看到什么在发生")

    # ---- 正文段覆盖面 ----
    missing_cards = [i for i in body if i not in by_seg]
    for i in missing_cards:
        fails.append(f"第{i + 1}段没有分镜卡")

    if a.json:
        print(json.dumps({"genre": genre,
                          "fails": fails, "warns": warns}, ensure_ascii=False, indent=2))
        return 1 if fails else 0

    if genre in GENRES:
        g = GENRES[genre]
        print(f"体裁：{g['name']}（{genre}）")
        print(f"  视觉语法  {g['grammar']}")
        print(f"  段数区间  {g['span'][0]}–{g['span'][1]} 段正文，实际 {len(body)} 段")
        print(f"  必需角色  {' / '.join(g['required'])}")
        print(f"  常见反例  {g['anti']}\n")
    elif genre:
        print(f"体裁：{genre}（未识别）\n")
    else:
        print("体裁：未判定\n")

    for f in fails:
        print(f"FAIL  {f}")
    for w in warns:
        print(f"WARN  {w}")

    if fails:
        print(f"\n{len(fails)} 项不通过，先补体裁或场景角色，再写画面")
        return 1
    print("体裁结构完整" + (f"（{len(warns)} 条 WARN）" if warns else ""))
    return 0


ROLE_HINT = {
    "axis": "立轴，全片只立一次",
    "step": "沿轴推进一拍",
    "close": "收束",
    "edge": "边界、退化、异常分支",
    "map": "总布局，建立空间记忆",
    "zoom": "推近局部",
    "shift": "结构发生变化",
    "parties": "双方就位",
    "round": "一次往返",
    "outcome": "结果落定",
    "branch": "分支点",
    "verdict": "跨过之后的后果",
    "symptom": "症状",
    "root": "根因",
    "trace": "定位过程",
    "workaround": "规避",
    "sides": "两栏就位",
    "dimension": "一个对照维度",
}


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
