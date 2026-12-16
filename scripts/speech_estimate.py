# -*- coding: utf-8 -*-
"""中文 TTS 时长估算与「草稿时间轴」生成。

配音前的画面预览需要一条时间轴，但真实时间轴只有跑完 edge-tts 才有。
本模块用与 `references/讲稿规范.md` 一致的口径（默认语速 +15% 下约 5.4 字/秒）
估算每段时长与字幕切分，产出格式与 build_voice.py 完全一致的时间轴，
因此动画、分镜检查、页面预检都能在配音前先跑一遍。

被谁用：
    build_voice.py --estimate-only --write-timeline
    draft_timeline.py（独立入口）
"""
import re

# 各语速下的中文朗读速度（字/秒）。口径见 references/讲稿规范.md：
# 默认 +15% 实测 5.1–5.7 字/秒，规划用 5.4；+10% 更稳、+5% 明显放慢。
RATE_CPS = {
    "+20%": 5.75,
    "+15%": 5.40,
    "+10%": 5.05,
    "+5%": 4.80,
    "+0%": 4.55,
    "-5%": 4.30,
    "-10%": 4.05,
}

PUNCT = "，。；：！？、…,.!?;:"
STRONG = "。！？…!?"

# 字幕合并口径，与 build_voice.merge_cues 一致
MAX_LEN = 16
MAX_SPAN = 3.2


def cps_for_rate(rate):
    """把语速参数映射成字/秒；未知值按 +15% 处理并提示。"""
    if rate in RATE_CPS:
        return RATE_CPS[rate], None
    m = re.match(r"\s*([+-]?\d+)%", str(rate or ""))
    if m:
        pct = int(m.group(1))
        # 以 +15%→5.4、+0%→4.55 两点做线性插值
        return max(3.0, 4.55 + pct * (5.40 - 4.55) / 15.0), None
    return RATE_CPS["+15%"], f"未知语速 {rate!r}，按 +15% 估算"


def spoken_len(text):
    """朗读字数：去掉空白，符号不计入。"""
    return len(re.sub(r"[\s\u3000]", "", text or ""))


def split_sentences(text):
    """按中文标点切句，保留标点，与 fallback_cues 的切法一致。"""
    parts = [p for p in re.findall(r"[^，。；：！？,!?;:]+[，。；：！？,!?;:]?", text or "") if p.strip()]
    return parts or [text or ""]


def estimate_cues(text, dur):
    """按句切分并分配时间，产出 [{s,e,t}]；超长句再按字数均分。"""
    parts = split_sentences(text)
    total = sum(spoken_len(p) for p in parts) or 1
    cues, t = [], 0.0
    for p in parts:
        d = max(0.6, dur * spoken_len(p) / total)
        cues.append({"s": round(t, 3), "e": round(min(dur, t + d), 3), "t": p.strip()})
        t += d
    if cues:
        cues[-1]["e"] = round(dur, 3)
    for i in range(len(cues) - 1):
        cues[i]["e"] = min(cues[i]["e"], cues[i + 1]["s"])
    return cues


def build_draft(segments, rate="+15%", lead=1.6, gap=1.0, tail=3.0, voice="zh-CN-XiaoxiaoNeural"):
    """按 script.json 的分段结构生成草稿时间轴（与 build_voice 的 timeline 结构一致）。

    gap 默认 1.0，与 build_voice.py 对齐：段间停顿要够一镜"讲完 + 定格"，
    太小的话每镜末拍都停不满 settle-min，切走时画面还在动。
    """
    cps, warn = cps_for_rate(rate)
    timeline, t = [], float(lead)
    for i, seg in enumerate(segments):
        if seg.get("silent"):
            dur = float(seg["silent"])
            cues = []
            text = ""
        else:
            text = seg.get("text", "")
            dur = max(1.2, spoken_len(text) / cps)
            cues = estimate_cues(text, dur)
        timeline.append({
            "index": i,
            "id": seg.get("id", f"s{i + 1}"),
            "text": text,
            "file": f"seg{i + 1:02d}.mp3",
            "start": round(t, 3),
            "dur": round(dur, 3),
            "end": round(t + dur, 3),
            "cues": cues,
        })
        t += dur + gap
    total = round(t - gap + tail, 3)
    return {
        "voice": voice,
        "rate": rate,
        "total": total,
        "segments": timeline,
        "estimated": True,
        "cps": cps,
    }, warn
