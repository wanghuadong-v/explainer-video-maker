# -*- coding: utf-8 -*-
"""环境体检：确认 py / ffmpeg / ffprobe / edge-tts / playwright 真的能跑，而不只是装了。

用法：
    py check_env.py

重点不是版本号，而是：
  1. ffmpeg 能不能真的写出文件（某些目录下的二进制对任何输出都 Permission denied）；
  2. edge-tts 能不能联网；
  3. playwright 的 chromium 能不能起来。
任何一项 FAIL 都打印修复动作。
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

fails = []


def ck(ok, label, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(label)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def main():
    ck(sys.version_info >= (3, 9), "python >= 3.9", sys.version.split()[0])

    ff = shutil.which("ffmpeg")
    ck(ff is not None, "ffmpeg 在 PATH 上", ff or "找不到")
    fp = shutil.which("ffprobe")
    ck(fp is not None, "ffprobe 在 PATH 上", fp or "找不到")

    # 写入测试：能不能真的产出文件
    if ff:
        tmp = Path(tempfile.gettempdir()) / "evo_write_test.wav"
        r = run([ff, "-y", "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(tmp)])
        ok = r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 1000
        ck(ok, "ffmpeg 能写出文件", str(tmp) if ok else "返回 Permission denied 一类错误")
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        if not ok:
            print("      修复：把 ffmpeg/ffprobe 复制到普通目录（如 %TEMP%\\evo_bin），")
            print("      运行前把该目录前置到 PATH，不要改原目录权限：")
            print('        $tools="$env:TEMP\\evo_bin"; New-Item -ItemType Directory -Force $tools')
            print(f'        Copy-Item -LiteralPath "{Path(ff).parent}\\ffmpeg.exe","{Path(ff).parent}\\ffprobe.exe" $tools')
            print('        $env:PATH="$tools;$env:PATH"')

    try:
        import edge_tts  # noqa: F401
        ck(True, "edge-tts 已安装", getattr(edge_tts, "__version__", ""))
    except Exception as e:
        ck(False, "edge-tts 已安装", repr(e))
        print("      修复：py -m pip install edge-tts")

    # edge-tts 联网 + 词边界
    try:
        import asyncio
        import edge_tts

        async def probe():
            comm = edge_tts.Communicate("测试", "zh-CN-XiaoxiaoNeural", boundary="WordBoundary")
            types = {}
            async for chunk in comm.stream():
                types[chunk["type"]] = types.get(chunk["type"], 0) + 1
            return types

        types = asyncio.run(probe())
        ck(types.get("audio", 0) > 0, "edge-tts 能联网合成", str(types))
        ck(types.get("WordBoundary", 0) > 0, "能拿到逐词时间戳", str(types.get("WordBoundary", 0)))
    except Exception as e:
        ck(False, "edge-tts 能联网合成", repr(e))
        print("      网络不通或被限流时重试；逐词时间戳拿不到，字幕会退化成按字数估算。")

    try:
        from playwright.sync_api import sync_playwright
        ck(True, "playwright 已安装")
        try:
            with sync_playwright() as p:
                b = p.chromium.launch()
                v = b.version
                b.close()
            ck(True, "chromium 能启动", v)
        except Exception as e:
            ck(False, "chromium 能启动", repr(e)[:200])
            print("      修复：py -m playwright install chromium")
    except Exception as e:
        ck(False, "playwright 已安装", repr(e))
        print("      修复：py -m pip install playwright && py -m playwright install chromium")

    print()
    if fails:
        print("环境未就绪：" + " / ".join(fails))
        return 1
    print("ALL PASS，可以跑整条管线")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
