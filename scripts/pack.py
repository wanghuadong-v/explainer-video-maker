# -*- coding: utf-8 -*-
"""整理交付目录：成片、可播放 HTML、时间轴与旁白脚本。

用法：
    py pack.py --project <工程目录> --dest <交付目录> [--name video] [--title "中文片名"]
"""
import argparse
import json
import shutil
import sys
from pathlib import Path


def ts(x: float) -> str:
    return f"{int(x // 60):02d}:{x % 60:05.2f}"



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
    ap.add_argument("--dest", required=True)
    ap.add_argument("--name", default=None,
                    help="out 下的成片名，不含扩展名；默认取工程目录名")
    ap.add_argument("--title", default=None, help="交付文件名，默认与 name 相同")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    dest = Path(a.dest).resolve()
    tlp = project / "timeline.json"
    if tlp.exists() and json.loads(tlp.read_text(encoding="utf-8")).get("estimated"):
        raise SystemExit(
            "timeline.json 还是草稿估算值，说明这条片子还没真正配音。\n"
            "  先跑 scripts/build_voice.py 生成配音与实测时间轴，再交付。")
    name = a.name or default_name(project)
    mp4 = project / "out" / f"{name}.mp4"
    if not mp4.exists():
        raise SystemExit(f"找不到成片：{mp4}")
    dest.mkdir(parents=True, exist_ok=True)

    title = a.title or a.name
    shutil.copy2(mp4, dest / f"{title}.mp4")

    html = project / "index.html"
    if html.exists():
        shutil.copy2(html, dest / "动画源文件.html")

    tl = json.loads(tlp.read_text(encoding="utf-8"))
    shutil.copy2(tlp, dest / "时间轴.json")

    lines = [f"# {title} · 旁白脚本", "",
             f"音色：{tl['voice']}　语速：{tl['rate']}　总时长：{ts(tl['total'])}", ""]
    for s in tl["segments"]:
        lines += [f"## {ts(s['start'])} — {ts(s['end'])}　{s['id']}", "",
                  s["text"], "",
                  "字幕断句：" + " / ".join(c["t"] for c in s["cues"]), ""]
    (dest / "旁白脚本.md").write_text("\n".join(lines), encoding="utf-8")

    notes = project / "调研笔记.md"
    if notes.exists():
        shutil.copy2(notes, dest / "调研笔记.md")

    print(dest)
    for f in sorted(dest.iterdir()):
        print(f"  {f.stat().st_size / 1048576:6.2f} MB  {f.name}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
