# -*- coding: utf-8 -*-
"""只改段间停顿（gap），不重跑 TTS：重算时间轴、重混音轨、重注入 index.html。

为什么需要它：
    改 gap 只是把每段的起点整体往后推，每段配音本身（voice/segNN.mp3）一个字节都不用变。
    重跑 build_voice.py 会重新联网合成全部旁白，几十分钟白花，而且新语音的
    时长会有几百毫秒抖动，字幕时刻得全部重对。这里只做三件事：算新起点、重混、
    重注入，全程离线、秒级完成。

用法：
    py retime.py --project <工程目录> --gap 1.0
    py retime.py --project <工程目录> --gap 1.0 --dry-run    # 只打印，不写文件

改的是什么：
    lead 与 tail 保持原值（从旧时间轴反推：lead = 首段 start，
    tail = total - 末段 end），每段 dur、cues 原样保留，
    只有 start/end 与 total 按新 gap 重算。

产物：
    timeline.json          新时间轴
    voice/track.wav        按新起点重混的完整音轨
    index.html             由 index.template.html 重新注入时间轴生成
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path


def probe_gap(tl):
    """从旧时间轴反推原来的 gap（取各段间隔的中位数，避开静默段的手工微调）。"""
    segs = tl["segments"]
    gaps = [round(float(segs[i + 1]["start"]) - float(segs[i]["end"]), 3)
            for i in range(len(segs) - 1)]
    if not gaps:
        return 0.0
    gaps.sort()
    return gaps[len(gaps) // 2]


def rebuild(tl, gap):
    """按新 gap 重排起点，返回 (新 timeline, lead, tail)。"""
    segs = tl["segments"]
    lead = round(float(segs[0]["start"]), 3)
    tail = round(float(tl["total"]) - float(segs[-1]["end"]), 3)
    out, t = [], lead
    for s in segs:
        dur = float(s["dur"])
        out.append({**s, "start": round(t, 3), "end": round(t + dur, 3)})
        t += dur + gap
    total = round(t - gap + tail, 3)
    return {**tl, "total": total, "segments": out}, lead, tail


def mix(project: Path, tl):
    """与 build_voice.py 的混音链路完全一致，只换 adelay 的毫秒数。"""
    voice_dir = project / "voice"
    segs = tl["segments"]
    chains, files = [], []
    for i, s in enumerate(segs):
        f = voice_dir / s["file"]
        if not f.exists():
            raise SystemExit(f"缺少配音文件：{f}\n（这只能在 build_voice.py 之后用）")
        files.append(f)
        ms = int(round(float(s["start"]) * 1000))
        chains.append(f"[{i}:a]adelay={ms}|{ms},"
                      f"aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
    n = len(segs)
    mix_part = "".join(f"[a{i}]" for i in range(n)) + \
               f"amix=inputs={n}:duration=longest:normalize=0"
    fc = ";".join(chains) + ";" + mix_part + ",loudnorm=I=-16:TP=-1.5:LRA=11,apad[aout]"

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for f in files:
        cmd += ["-i", str(f)]
    cmd += ["-filter_complex", fc, "-map", "[aout]", "-t", str(tl["total"]),
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(voice_dir / "track.wav")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("音轨合成失败：\n" + r.stderr[-1500:])


def inject(project: Path, tl):
    tpl = project / "index.template.html"
    if not tpl.exists():
        print("WARN 缺 index.template.html，index.html 未更新")
        return False
    html = tpl.read_text(encoding="utf-8")
    if "/*__TIMELINE__*/null" not in html:
        print("WARN 模板里找不到 /*__TIMELINE__*/null 占位符，未注入。")
        return False
    payload = json.dumps(tl, ensure_ascii=False, separators=(",", ":"))
    (project / "index.html").write_text(
        html.replace("/*__TIMELINE__*/null", payload), encoding="utf-8")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--gap", type=float, required=True, help="新的段间停顿秒数")
    ap.add_argument("--dry-run", action="store_true", help="只打印新时间轴，不写文件")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    tl_path = project / "timeline.json"
    if not tl_path.exists():
        raise SystemExit(f"缺少 {tl_path}，先跑 build_voice.py")
    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    if tl.get("estimated"):
        raise SystemExit("timeline.json 是草稿估算值，没有配音文件，直接改 gap 重跑 "
                         "draft_timeline.py 即可。")

    old_gap = probe_gap(tl)
    new_tl, lead, tail = rebuild(tl, a.gap)

    print(f"gap  : {old_gap:.2f} → {a.gap:.2f}")
    print(f"lead : {lead:.2f}s   tail: {tail:.2f}s（均保持不变）")
    print(f"TOTAL: {float(tl['total']):.3f}s → {new_tl['total']:.3f}s "
          f"（{new_tl['total'] - float(tl['total']):+.3f}s）")
    print()
    for s in new_tl["segments"]:
        old = tl["segments"][s["index"]]
        print(f"  [{s['index'] + 1}] {s['id']:16} {old['start']:7.2f} → {s['start']:7.2f}"
              f"   dur {float(s['dur']):6.3f}   cues {len(s.get('cues') or []):2d}")

    if a.dry_run:
        print("\n--dry-run：未写任何文件")
        return

    mix(project, new_tl)
    print("\nvoice/track.wav 已重混")
    tl_path.write_text(json.dumps(new_tl, ensure_ascii=False, indent=2), encoding="utf-8")
    print("timeline.json 已更新")
    if inject(project, new_tl):
        print("index.html 已生成")
    print("下一步：motion_check --live 复核，再 render.py 整片重渲"
          "（frames/ 里的旧帧已与新版不同步）")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
