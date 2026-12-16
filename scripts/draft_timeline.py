# -*- coding: utf-8 -*-
"""配音前生成「草稿时间轴」，让画面可以先行预览、先行审核。

用法：
    py draft_timeline.py --project <工程目录> [--rate "+15%"] [--force]

背景：
    真实时间轴要跑完 edge-tts 才有，但画面结构、场景切换、字幕断句都依赖 cue 时刻。
    本脚本按 references/讲稿规范.md 的字/秒口径估算，产出与 build_voice.py 同构的
    timeline.json（带 "estimated": true），于是：

        draft_timeline.py → probe_page.py → preview.py → 用户确认 → build_voice.py

    跑完真实配音后 timeline.json 被覆盖为实测值，"estimated" 字段消失，
    画面按 cue(i,k) 锚定，会自动跟着真实时长走，不需要改动画代码。

注意：
    - 已存在实测时间轴（无 estimated 标记）时默认不覆盖，加 --force 才覆盖。
    - 草稿时间轴上的字幕时刻是估算值，只能用来审画面节奏与断句，
      不能用它核对音画同步——那一步必须在真实配音后做。
"""
import argparse
import json
import sys
from pathlib import Path

import speech_estimate


def load(p):
    return json.loads(p.read_text(encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--rate", default="+15%", help="语速，与实际配音保持一致")
    ap.add_argument("--lead", type=float, default=1.6)
    ap.add_argument("--gap", type=float, default=1.0,
                    help="段间停顿秒数，须与 build_voice.py 一致（默认都是 1.0）")
    ap.add_argument("--tail", type=float, default=3.0)
    ap.add_argument("--force", action="store_true", help="覆盖已存在的实测时间轴")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    script_path = project / "script.json"
    if not script_path.exists():
        raise SystemExit(f"缺少讲稿：{script_path}")

    tl_path = project / "timeline.json"
    if tl_path.exists():
        try:
            old = load(tl_path)
        except Exception:
            old = {}
        if not old.get("estimated") and not a.force:
            raise SystemExit(
                "已存在实测时间轴 timeline.json（配音产物），草稿不会覆盖它。\n"
                "  要重新配音：py scripts/build_voice.py --project <工程>\n"
                "  确实要用草稿覆盖：加 --force")

    segments = load(script_path)
    data, warn = speech_estimate.build_draft(
        segments, rate=a.rate, lead=a.lead, gap=a.gap, tail=a.tail)
    if warn:
        print("WARN", warn)

    tl_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print("草稿时间轴（估算，非实测）：")
    for s in data["segments"]:
        tag = "静默" if not s["cues"] else f'{len(s["cues"]):2d} 条字幕'
        print(f'  第{s["index"] + 1}段 {s["start"]:6.2f}-{s["end"]:6.2f}  {s["dur"]:6.2f}s  {tag}')
    print(f'TOTAL {data["total"]:.2f}s ({data["total"] / 60:.2f} min)，'
          f'按 {data["cps"]:.2f} 字/秒（语速 {a.rate}）估算')
    print(f"已写入 {tl_path}")
    print("下一步：py scripts/probe_page.py --project . && py scripts/preview.py --project . --draft")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
