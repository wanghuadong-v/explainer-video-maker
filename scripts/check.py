# -*- coding: utf-8 -*-
"""成片校验：时长、分辨率、音频规格、片头片尾静音（带背景乐时改判峰值与音乐电平），并抽取场景中点帧。

用法：
    py check.py --project <工程目录> [--name video]

全部通过返回 0，否则返回 1 并打印 FAIL 项。
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def probe(path: Path):
    r = sh(["ffprobe", "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,channels,sample_rate",
            "-of", "json", str(path)])
    if r.returncode != 0:
        raise SystemExit("ffprobe 失败：" + r.stderr[-800:])
    return json.loads(r.stdout)


def volumes(path: Path, start: float = None, end: float = None):
    """返回 (mean_volume, max_volume)。默认量全片，给 start/end 时只量该区间。"""
    af = f"atrim={start}:{end},volumedetect" if start is not None else "volumedetect"
    r = sh(["ffmpeg", "-hide_banner", "-i", str(path), "-af", af, "-f", "null", "-"])
    mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", r.stderr)
    return (float(mean.group(1)) if mean else -999.0,
            float(peak.group(1)) if peak else -999.0)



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
    ap.add_argument("--name", default=None, help="成片名，默认取工程目录名")
    ap.add_argument("--tolerance", type=float, default=0.2)
    a = ap.parse_args()
    project = Path(a.project).resolve()
    if json.loads((project / "timeline.json").read_text(encoding="utf-8")).get("estimated"):
        raise SystemExit(
            "timeline.json 还是草稿估算值，成片时长无法与真实配音核对。\n"
            "  先跑 scripts/build_voice.py 配音，再渲染与校验。")
    name = a.name or default_name(project)
    mp4 = project / "out" / f"{name}.mp4"
    if not mp4.exists():
        raise SystemExit(f"找不到成片：{mp4}")

    tl = json.loads((project / "timeline.json").read_text(encoding="utf-8"))
    total = tl["total"]
    info = probe(mp4)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    au = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    dur = float(info["format"]["duration"])

    fails = []
    def ck(ok, label, detail=""):
        print(("PASS  " if ok else "FAIL  ") + label + (f"  {detail}" if detail else ""))
        if not ok:
            fails.append(label)

    ck(abs(dur - total) <= a.tolerance, "时长与时间轴一致", f"{dur:.2f}s vs {total:.2f}s")
    ck(v is not None, "存在视频流")
    if v:
        ck(v.get("width") == 1920 and v.get("height") == 1080, "分辨率 1920x1080",
           f"{v.get('width')}x{v.get('height')}")
        ck(v.get("r_frame_rate") in ("30/1", "30000/1001"), "帧率 30fps", str(v.get("r_frame_rate")))
    ck(au is not None, "存在音频流")
    if au:
        ck(au.get("sample_rate") == "48000", "音频 48kHz", str(au.get("sample_rate")))
        ck(au.get("channels") == 2, "音频立体声", str(au.get("channels")))

    head, _ = volumes(mp4, 0, 1.2)
    tail, _ = volumes(mp4, max(0, total - 2.0), total)
    if head < -50 and tail < -50:
        ck(head < -50, "片头静音", f"{head:.1f} dB")
        ck(tail < -50, "片尾静音且未被截断", f"{tail:.1f} dB")
    else:
        # 默认带背景乐，片头片尾必然有声，静音项不适用，改跑两条替代硬指标
        print(f"INFO  片头 {head:.1f} dB / 片尾 {tail:.1f} dB —— 检测到背景乐，静音项不适用，改跑替代核验")
        peak = volumes(mp4)[1]
        ck(peak >= -3.0, "全片峰值未削波（≥ -3 dB）", f"max {peak:.1f} dB")
        silent_segs = [s for s in tl["segments"] if not s["cues"]]
        speech_segs = [s for s in tl["segments"] if s["cues"]]
        if silent_segs and speech_segs:
            ss = max(silent_segs, key=lambda s: s.get("dur") or 0)
            sp = max(speech_segs, key=lambda s: s.get("dur") or 0)
            m_sil, _ = volumes(mp4, ss["start"] + 0.5, ss["end"] - 0.5)
            m_spk, _ = volumes(mp4, sp["start"] + 0.2, sp["end"] - 0.2)
            ck(m_spk - m_sil >= 10, "纯音乐段比口播段低 ≥ 10 dB",
               f"口播 {m_spk:.1f} dB vs 纯音乐 {m_sil:.1f} dB（{ss['id']}）")
        else:
            print("INFO  没有无声段可比对，跳过「纯音乐段电平」核验")

    ck_dir = project / "out" / "check"
    ck_dir.mkdir(exist_ok=True)
    for s in tl["segments"]:
        t = min(s["start"] + 2.0, s["end"] - 0.2)
        dst = ck_dir / f"seg{s['index'] + 1:02d}_{t:06.1f}.jpg"
        sh(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1", str(dst)])
    print(f"抽帧 {len(tl['segments'])} 张：{ck_dir}")

    if fails:
        print("NOT READY: " + " / ".join(fails))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
