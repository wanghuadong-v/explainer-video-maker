# -*- coding: utf-8 -*-
"""一键校验：把渲染后该跑的 4 个校验脚本串起来，给一个结论。

为什么要这个脚本：
    交付前要依次跑 lint_motion → stills → motion_check → check，
    四个脚本各自要 --project，check/stills 还要求成片已存在。
    漏跑一个就可能把"整镜是空的""静止 20 秒"这种问题带进交付。
    这里一条命令跑完，只输出每条 PASS/FAIL/WARN 摘要与最终结论。

它不改变任何校验逻辑——判定标准全在各自脚本里，这里只负责调度与汇总。

用法：
    py verify.py --project video/<slug>            # 有 frames/ 就跑全量
    py verify.py --project video/<slug> --fast     # 跳过最慢的其一
    py verify.py --project video/<slug> --only check,lint_motion
    py verify.py --project video/<slug> --list     # 只看会跑哪些

退出码：0 全通过；1 有 FAIL。
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# (key, 脚本, 说明, 是否强制) —— 顺序即执行顺序：先便宜后昂贵
STEPS = [
    ("lint_motion", "lint_motion.py", "动效代码静态检查（缓动、状态、禁用写法）", True),
    ("stills", "stills.py", "每镜抽帧 + 接触表，查空场与幻灯片", False),
    ("motion_check", "motion_check.py", "逐帧量静止时长，查长时间卡住", False),
    ("check", "check.py", "成片参数核验（时长/分辨率/帧率/音频）", False),
]


def run_step(script: Path, project: Path, name: str):
    """跑一个校验脚本，返回 (退出码, 输出)。"""
    cmd = [sys.executable, str(script), "--project", str(project)]
    if script.name == "check.py" and name:
        cmd += ["--name", name]
    t0 = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or ""), time.perf_counter() - t0


def summarize(out: str):
    """从脚本输出里挑出 PASS/FAIL/WARN 行，避免刷屏。"""
    keep = []
    for ln in out.splitlines():
        s = ln.strip()
        if (re.match(r"^(PASS|FAIL|WARN|ERROR)\b", s)
                or s.startswith(("ALL ", ">>>", "结果：", "接触表", "静帧 "))
                or "<<<" in s):
            keep.append(s)
    return keep


def detect_warn(out: str):
    """子脚本返回 0 也可能只是 WARN（motion_check 就是这样）。

    不能只看退出码：退出码 0 一律记 PASS 会把「5 镜末拍落位偏晚」这种
    已经明确报出来的问题吞掉，最后给出一个假的「全部通过」。
    """
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("结果：WARN") or s.startswith("WARN "):
            return True
    return False


def main():
    ap = argparse.ArgumentParser(description="一键校验：串起 4 个校验脚本")
    ap.add_argument("--project", default=".")
    ap.add_argument("--name", default=None, help="成片名，默认取工程目录名")
    ap.add_argument("--only", default=None, help="只跑指定项，逗号分隔")
    ap.add_argument("--fast", action="store_true", help="跳过 stills（最慢的一项）")
    ap.add_argument("--list", action="store_true", help="只列出会跑哪些，不执行")
    ap.add_argument("-v", "--verbose", action="store_true", help="失败时打印完整输出")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    if not project.exists():
        raise SystemExit(f"工程目录不存在：{project}")
    if not (project / "timeline.json").exists():
        raise SystemExit(f"缺少 timeline.json：{project}（先配音或生成时间轴）")

    name = a.name or project.name
    steps = list(STEPS)
    if a.only:
        want = {s.strip() for s in a.only.split(",")}
        unknown = want - {k for k, *_ in STEPS}
        if unknown:
            raise SystemExit(f"未知校验项：{sorted(unknown)}；可选 {[k for k, *_ in STEPS]}")
        steps = [s for s in steps if s[0] in want]
    if a.fast:
        steps = [s for s in steps if s[0] != "stills"]

    print(f"工程：{project}")
    print(f"成片名：{name}")
    print(f"计划：{' → '.join(s[0] for s in steps)}\n")
    if a.list:
        for k, f, desc, _ in steps:
            print(f"  {k:14s} {desc}")
        return 0

    results = []
    for key, fname, desc, required in steps:
        script = HERE / fname
        if not script.exists():
            print(f"SKIP  {key:14s} 找不到 {fname}")
            results.append((key, "SKIP", desc, ""))
            continue
        print(f"------ {key}：{desc} ------")
        rc, out, dt = run_step(script, project, name)
        if rc != 0:
            status = "FAIL"
        elif detect_warn(out):
            status = "WARN"
        else:
            status = "PASS"
        for ln in summarize(out):
            print(f"  {ln}")
        print(f"  [{status}] {key}  ({dt:.1f}s)\n")
        results.append((key, status, desc, out))

    # 汇总
    fails = [k for k, st, *_ in results if st == "FAIL"]
    warns = [k for k, st, *_ in results if st == "WARN"]
    skips = [k for k, st, *_ in results if st == "SKIP"]
    passes = [k for k, st, *_ in results if st == "PASS"]

    print("=" * 52)
    for k, st, desc, _ in results:
        print(f"  {st:5s} {k}")
    print("=" * 52)

    if fails:
        print(f"\nFAIL  未通过：{', '.join(fails)}")
        print("      每一项的完整输出见上面；需要更多细节可单独跑该脚本。")
        if a.verbose:
            for k, st, _, out in results:
                if st == "FAIL":
                    print(f"\n===== {k} 完整输出 =====")
                    print(out)
        return 1

    if warns:
        # WARN 不阻断交付，但必须显式说出来，不能混进 PASS 里
        print(f"\nWARN  通过，但 {', '.join(warns)} 有需要你判断的警告：")
        for k, st, _, out in results:
            if st != "WARN":
                continue
            for ln in out.splitlines():
                s = ln.strip()
                if s.startswith("结果：") or "<<<" in s:
                    print(f"  {s}")
        print("      这些不一定非改不可，但要你看过再决定；改法见 references/校验清单.md。")
        return 0

    if skips:
        print(f"\nPASS  通过（跳过：{', '.join(skips)}）")
    else:
        print(f"\nPASS  全部 {len(passes)} 项通过")
    print("\n下一步：眼睛过一遍 out/stills/接触表.png 与 out/check/ 抽帧——"
          "标签压住方框、空白过多这类问题，指标看不出来。")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
