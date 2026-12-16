# -*- coding: utf-8 -*-
"""从模板初始化一个新的讲解视频工程。

用法：
    py init_project.py --dest <新工程目录> [--force] [--style a|b|c]

产物：
    index.template.html  动画模板（改场景）
    script.json          讲稿分段（替换成用户讲稿）
    voice/ frames/ out/  工作目录

风格：
    a 终端深色（默认）、b 浅色文档、c 杂志排版，写入模板的 CONFIG.style。
"""
import argparse
import re
import shutil
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
STARTER = SKILL / "assets" / "starter"


def set_style(tpl: Path, style: str):
    """只替换 CONFIG 里的 style 字段，其余字符不动。"""
    text = tpl.read_text(encoding="utf-8")
    new, n = re.subn(r"(style:\s*)'[abc]'", lambda m: m.group(1) + "'%s'" % style, text, count=1)
    if n == 0:
        print("warn  模板里没找到 CONFIG.style，风格未写入")
        return
    tpl.write_text(new, encoding="utf-8")
    print(f"style {tpl.name} → {style}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", required=True)
    ap.add_argument("--force", action="store_true", help="覆盖已存在的同名文件")
    ap.add_argument("--style", default="a", choices=["a", "b", "c"],
                    help="视觉风格：a 终端深色（默认）/ b 浅色文档 / c 杂志排版")
    a = ap.parse_args()

    dest = Path(a.dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    for src in STARTER.iterdir():
        dst = dest / src.name
        if dst.exists() and not a.force:
            print(f"skip  {dst.name}（已存在，加 --force 覆盖）")
            continue
        shutil.copy2(src, dst)
        print(f"copy  {src.name}")

    tpl = dest / "index.template.html"
    if tpl.exists() and a.style != "a":
        set_style(tpl, a.style)

    for d in ("voice", "frames", "out"):
        (dest / d).mkdir(exist_ok=True)

    print(f"\n工程已创建：{dest}")
    print(f"视觉风格：CONFIG.style = '{a.style}'（a 终端深色 / b 浅色文档 / c 杂志排版）")
    print("下一步：")
    print("  1. 写 script.json：首段片头、末段片尾保持固定，中间换成正文要点")
    print("  2. py scripts/plan_lint.py --project .   写分镜.json 后先自审线框图")
    print("  3. 按段落重写 index.template.html 的场景（首尾两张卡可不动）")
    print("  4. py scripts/draft_timeline.py --project .   草稿时间轴（不联网、不用配音）")
    print("  5. py scripts/probe_page.py --project .   画面预检（确定性 / 版式 / Canvas 规格）")
    print("  6. py scripts/preview.py --project . --draft   → draft.html，请用户确认画面")
    print("  7. py scripts/build_voice.py --project .   ← 画面确认后才配音")
    print("  8. py scripts/add_bgm.py --project .")
    print("  9. py scripts/preview.py --project .   → preview.html，请用户确认音画同步")
    print(" 10. py scripts/render.py --project . --name video")
print("")
print("老工程提示：若这个工程建于更早的技能版本、缺少 CAM2 运镜或高光编排，")
print("          先跑 py scripts/upgrade_project.py --project . 看差异，加 --apply 迁移。")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
