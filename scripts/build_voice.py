# -*- coding: utf-8 -*-
"""按 script.json 生成分段旁白、逐句字幕、时间轴与完整音轨。

用法：
    py build_voice.py --project <工程目录> [--voice zh-CN-XiaoxiaoNeural] [--rate "+15%"]
    py build_voice.py --project <工程目录> --dry-run

--dry-run 不联网、不调用 edge-tts，只打印每段字数与估算时长，
用于讲稿定稿阶段核对总时长是否落在目标区间（口径见 references/讲稿规范.md）。
要在配音前就生成可预览的 timeline.json，用 scripts/draft_timeline.py。

产物（写入工程目录）：
    voice/seg01.mp3 ...   每段配音（script.json 里带 "silent": N 的段会生成等长静默）
    voice/seg01.srt ...   每段字幕（词边界时间戳）
    timeline.json         全局时间轴，供动画与字幕使用
    voice/track.wav       48kHz 立体声完整音轨
    index.html            由 index.template.html 注入时间轴生成
"""
import argparse
import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import edge_tts

import speech_estimate


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def probe_duration(path: Path) -> float:
    r = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(path)])
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"ffprobe 读不到时长：{path}\n{r.stderr}")
    return float(r.stdout.strip())


def srt_ts(s: str) -> float:
    s = s.strip().replace(",", ".")
    h, m, rest = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def parse_srt(text: str):
    cues = []
    for block in text.replace("\r\n", "\n").strip().split("\n\n"):
        lines = [l for l in block.split("\n") if l.strip()]
        if len(lines) < 2:
            continue
        i = 0 if "-->" in lines[0] else 1
        if i >= len(lines) or "-->" not in lines[i]:
            continue
        a, b = lines[i].split("-->")
        body = "".join(lines[i + 1:]).strip()
        if body:
            cues.append({"s": srt_ts(a), "e": srt_ts(b), "t": body})
    return cues


def fallback_cues(text: str, dur: float):
    parts = [p for p in re.findall(r"[^，。；：！？,!?;:]+[，。；：！？,!?;:]?", text) if p.strip()]
    total = sum(len(p) for p in parts) or 1
    cues, t = [], 0.0
    for p in parts:
        d = max(0.9, dur * len(p) / total)
        cues.append({"s": round(t, 3), "e": round(min(dur, t + d), 3), "t": p.strip()})
        t += d
    return cues


PUNCT = "，。；：！？、…,.!?;:"


STRONG = "。！？…!?"


def _align(cues, text):
    """把逐词时间戳对回原文位置，返回每个词的 [起, 止) 字符下标。

    edge-tts 的 WordBoundary 不含标点，所以只能逐字对齐，标点靠原文补回来。
    """
    spans, pos = [], 0
    for c in cues:
        # WordBoundary 里的 token 也可能带点、连字符，与原文标点同源，这里一并剔掉，
        # 否则 "AutoConfiguration.imports" 这类写法会让逐字对齐整体错位。
        wt = "".join(ch for ch in c["t"] if not ch.isspace() and ch not in PUNCT)
        while pos < len(text) and (text[pos].isspace() or text[pos] in PUNCT):
            pos += 1
        a, i = pos, 0
        while i < len(wt) and pos < len(text):
            ch = text[pos]
            if ch.isspace() or ch in PUNCT:
                pos += 1
                continue
            if ch == wt[i]:
                i += 1
            pos += 1
        spans.append((a, pos))
    return spans


def merge_cues(cues, dur, text, max_len=16, max_span=3.2):
    """把逐词 cue 合并成逐句 cue：遇标点断句，单条不超过 max_len 字 / max_span 秒。

    edge-tts 的 WordBoundary 是逐词时间戳，直接烧进字幕会两三个字闪一次；
    这里按原文标点与长度合并，正常语速下得到 1.2–3.2 秒、6–16 字一条，且字幕保留标点。
    """
    cues = [c for c in cues if c["t"].strip()]
    if len(cues) <= 1:
        return cues
    spans = _align(cues, text)
    groups, s = [], 0
    for i in range(len(cues)):
        if i == len(cues) - 1:
            groups.append((s, i))
            break
        gap = text[spans[i][1]:spans[i + 1][0]]
        if (any(ch in PUNCT for ch in gap)
                or (cues[i + 1]["e"] - cues[s]["s"]) > max_span
                or (spans[i + 1][1] - spans[s][0]) > max_len):
            groups.append((s, i))
            s = i + 1

    out = []
    for a, b in groups:
        s0, e0 = spans[a][0], spans[b][1]
        while e0 < len(text) and text[e0] in STRONG:
            e0 += 1
        out.append({
            "s": round(cues[a]["s"], 3),
            "e": round(cues[b]["e"], 3),
            "t": text[s0:e0].strip(),
        })
    for i in range(len(out) - 1):
        out[i]["e"] = min(out[i]["e"], out[i + 1]["s"])
    out[-1]["e"] = min(out[-1]["e"], dur)
    return out


async def synth(text: str, voice: str, rate: str, mp3: Path, srt: Path):
    # edge-tts 7.x 默认 boundary='SentenceBoundary'，不显式要 WordBoundary 会拿到空 SRT
    comm = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    sub = edge_tts.SubMaker()
    with open(mp3, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                sub.feed(chunk)
    srt.write_text(sub.get_srt(), encoding="utf-8")


def dry_run(args, segments):
    """不联网，只按字数估算时长，供讲稿定稿阶段核对总时长。"""
    cps, warn = speech_estimate.cps_for_rate(args.rate)
    if warn:
        print("WARN", warn)
    print(f"估算口径：{cps:.2f} 字/秒（语速 {args.rate}），未调用 TTS")
    total = args.lead
    for i, seg in enumerate(segments):
        if seg.get("silent"):
            dur = float(seg["silent"])
            print(f'  第{i + 1:2d}段 {dur:6.2f}s  静默  {seg.get("id", "")}')
        else:
            n = speech_estimate.spoken_len(seg.get("text", ""))
            dur = max(1.2, n / cps)
            print(f'  第{i + 1:2d}段 {dur:6.2f}s  {n:4d} 字  {seg.get("id", "")}')
        total += dur + args.gap
    total = total - args.gap + args.tail
    print(f"TOTAL {total:.2f}s ({total / 60:.2f} min)  〔估算值，实际以配音后的 timeline.json 为准〕")
    if total > 300:
        print("WARN 超过 5 分钟，按边界要求应拆成系列。")
    return total


async def build(args, project: Path):
    script_path = project / "script.json"
    if not script_path.exists():
        raise SystemExit(f"缺少讲稿：{script_path}")
    segments = json.loads(script_path.read_text(encoding="utf-8"))
    if not segments:
        raise SystemExit("script.json 为空")
    for i, s in enumerate(segments):
        if s.get("silent"):
            if float(s["silent"]) <= 0:
                raise SystemExit(f"第 {i + 1} 段 silent 时长必须大于 0")
        elif not str(s.get("text", "")).strip():
            raise SystemExit(f"第 {i + 1} 段没有 text")

    if getattr(args, "dry_run", False):
        return dry_run(args, segments)

    voice_dir = project / "voice"
    voice_dir.mkdir(parents=True, exist_ok=True)
    timeline, t = [], args.lead
    files = []

    for i, seg in enumerate(segments):
        mp3 = voice_dir / f"seg{i + 1:02d}.mp3"
        srt = voice_dir / f"seg{i + 1:02d}.srt"
        if seg.get("silent"):
            # 纯画面页：不配音，按 silent 秒数铺一段静默，时间轴照常往前走
            dur = float(seg["silent"])
            r = sh(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", f"{dur:.3f}", "-c:a", "libmp3lame", "-q:a", "9", str(mp3)])
            if r.returncode != 0:
                raise SystemExit("静默段生成失败：\n" + r.stderr[-800:])
            cues = []
        else:
            await synth(seg["text"], args.voice, args.rate, mp3, srt)
            dur = probe_duration(mp3)
            cues = parse_srt(srt.read_text(encoding="utf-8")) if srt.exists() else []
            if cues:
                cues = merge_cues(cues, dur, seg["text"])
            else:
                cues = fallback_cues(seg["text"], dur)
        timeline.append({
            "index": i,
            "id": seg.get("id", f"s{i + 1}"),
            "text": seg.get("text", ""),
            "file": mp3.name,
            "start": round(t, 3),
            "dur": round(dur, 3),
            "end": round(t + dur, 3),
            "cues": [{"s": round(c["s"], 3), "e": round(c["e"], 3), "t": c["t"]} for c in cues],
        })
        files.append(mp3.name)
        print(f"seg{i + 1:02d}  {dur:6.2f}s  cues={len(cues):2d}  {seg.get('id', '')}")
        t += dur + args.gap

    total = round(t - args.gap + args.tail, 3)
    data = {"voice": args.voice, "rate": args.rate, "total": total, "segments": timeline}
    (project / "timeline.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    n = len(timeline)
    chains = []
    for i, s in enumerate(timeline):
        ms = int(s["start"] * 1000)
        chains.append(f"[{i}:a]adelay={ms}|{ms},aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
    mix = "".join(f"[a{i}]" for i in range(n)) + f"amix=inputs={n}:duration=longest:normalize=0"
    fc = ";".join(chains) + ";" + mix + ",loudnorm=I=-16:TP=-1.5:LRA=11,apad[aout]"

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for f in files:
        cmd += ["-i", str(voice_dir / f)]
    cmd += ["-filter_complex", fc, "-map", "[aout]", "-t", str(total),
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(voice_dir / "track.wav")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("音轨合成失败：\n" + r.stderr[-1500:])

    print(f"TOTAL {total:.2f}s  ({total / 60:.2f} min)")
    if total > 300:
        print("WARN 超过 5 分钟，按边界要求应拆成系列。")

    tpl = project / "index.template.html"
    if tpl.exists():
        html = tpl.read_text(encoding="utf-8")
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if "/*__TIMELINE__*/null" not in html:
            print("WARN 模板里找不到 /*__TIMELINE__*/null 占位符，未注入。")
        else:
            (project / "index.html").write_text(
                html.replace("/*__TIMELINE__*/null", payload), encoding="utf-8")
            print("index.html 已生成")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".", help="工程目录")
    ap.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    ap.add_argument("--rate", default="+15%", help="语速，默认 +15%%（相对正常语速；+10%% 更稳，+5%% 明显放慢）")
    ap.add_argument("--lead", type=float, default=1.6, help="片头留白秒数")
    ap.add_argument("--gap", type=float, default=1.0,
                    help="段间停顿秒数。默认 1.0：交叉淡化要 0.45s，"
                         "再加每镜末拍至少要停 1.0s，0.35 的停顿会让末拍落位偏晚")
    ap.add_argument("--tail", type=float, default=3.0, help="片尾留白秒数")
    ap.add_argument("--dry-run", action="store_true",
                    help="不联网不配音，只按字数估算每段时长与总时长，供讲稿定稿核对")
    args = ap.parse_args()
    project = Path(args.project).resolve()
    if not project.exists():
        raise SystemExit(f"工程目录不存在：{project}")
    asyncio.run(build(args, project))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
