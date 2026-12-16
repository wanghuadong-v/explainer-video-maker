# -*- coding: utf-8 -*-
"""给已配音的工程混入背景音乐，音量按实测压在人声之下。

用法（默认即用技能自带的背景乐模板，不需要传 --bgm）：
    py add_bgm.py --project <工程目录>
    py add_bgm.py --project <工程目录> --bgm <自定义音乐>
        [--below 13] [--start 4] [--fade-in 1.2] [--fade-out 2.5] [--no-loop]

规则：
    默认音乐：<技能目录>/assets/bgm/default-bgm.wav（A · 钢琴 City Pop，跨片统一音色）
    音乐平均电平 = 人声平均电平 - below（默认 13 dB），保证音乐永远不盖过口播。
    切片从音乐第 start 秒起（默认 4 秒，跳过弱起前奏），不够长自动循环，首尾淡入淡出。
    第一次运行会把 voice/track.wav 备份成 voice/vocals.wav，之后每次都从 vocals 重混，
    重复执行不会把音乐叠两遍。重新配音后必须先删 vocals.wav 与 bgm_bed.wav。

产物：
    voice/bgm_bed.wav   铺好的音乐底（可留作检查）
    voice/track.wav     人声 + 背景乐，render.py 直接用它
"""
import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path


SKILL = Path(__file__).resolve().parent.parent
DEFAULT_BGM = SKILL / "assets" / "bgm" / "default-bgm.wav"


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def mean_volume(path: Path, trim_silence: bool = False) -> float:
    """读平均电平。测人声时先掐掉静音，否则片头留白和段间停顿会把均值拉低。"""
    af = ("silenceremove=stop_periods=-1:stop_duration=0.3:stop_threshold=-40dB,volumedetect"
          if trim_silence else "volumedetect")
    r = sh(["ffmpeg", "-hide_banner", "-i", str(path), "-af", af, "-f", "null", "-"])
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    if not m:
        raise SystemExit(f"读不到响度：{path}\n{r.stderr[-800:]}")
    return float(m.group(1))


def duration(path: Path) -> float:
    r = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(path)])
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit(f"ffprobe 读不到时长：{path}\n{r.stderr}")
    return float(r.stdout.strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--bgm", default=str(DEFAULT_BGM),
                    help="背景音乐文件；不传则用技能自带的 assets/bgm/default-bgm.wav")
    ap.add_argument("--below", type=float, default=13.0,
                    help="音乐比人声低多少 dB，默认 13")
    ap.add_argument("--start", type=float, default=4.0,
                    help="从音乐的第几秒开始用，默认 4（跳过弱起前奏）")
    ap.add_argument("--fade-in", type=float, default=1.2)
    ap.add_argument("--fade-out", type=float, default=2.5)
    ap.add_argument("--no-loop", action="store_true", help="音乐不够长时不循环")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    voice = project / "voice"
    track = voice / "track.wav"
    vocals = voice / "vocals.wav"
    bgm = Path(a.bgm).expanduser().resolve()

    if not track.exists():
        raise SystemExit(f"缺少人声音轨：{track}（先跑 build_voice.py）")
    if not bgm.exists():
        raise SystemExit(f"找不到背景音乐：{bgm}")

    if vocals.exists():
        src = vocals
    else:
        shutil.copy2(track, vocals)
        src = vocals

    total = duration(track)
    voc_db = mean_volume(src, trim_silence=True)

    bed = voice / "bgm_bed.wav"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(a.start)]
    if not a.no_loop:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-i", str(bgm), "-t", f"{total:.3f}",
            "-af", f"afade=t=in:st=0:d={a.fade_in},"
                   f"afade=t=out:st={max(0, total - a.fade_out):.3f}:d={a.fade_out}",
            "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(bed)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("音乐底制作失败：\n" + r.stderr[-1200:])

    mus_db = mean_volume(bed)
    gain_db = round((voc_db - a.below) - mus_db, 1)
    gain = 10 ** (gain_db / 20)

    mix = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(src), "-i", str(bed),
           "-filter_complex",
           f"[1:a]volume={gain:.4f}[bg];[0:a][bg]amix=inputs=2:duration=first:normalize=0[a]",
           "-map", "[a]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(track)]
    r = subprocess.run(mix, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("混音失败：\n" + r.stderr[-1200:])

    print(f"人声 {voc_db:6.1f} dB / 音乐原始 {mus_db:6.1f} dB")
    print(f"音乐增益 {gain_db:+.1f} dB（{gain:.3f}），比人声低 {a.below:.0f} dB")
    print(f"成片音轨均值 {mean_volume(track):.1f} dB，总长 {total:.2f}s")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
