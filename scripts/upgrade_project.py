# -*- coding: utf-8 -*-
"""把老工程升级到当前技能模板的基础设施版本。

背景
    init_project.py 只负责"从模板新建"，工程一旦建好就与模板脱钩。
    之后技能模板新增 P0/P1 基础设施（版式栅格、节奏引擎、缓动库、CAM2 运镜、
    高光编排），老工程不会自动继承。表现是"能力明明造好了，工程里却没有"。

本工具做什么
    1. 按模板的区域标记探测工程缺哪些基础设施模块
    2. 只注入缺失的模块，已存在的一律不碰，用户场景代码绝不被覆盖
    3. 自动区分 CSS 块与 JS 块，注入到正确的区块（插错区块会直接语法错误）
    4. 自动补齐被注入模块依赖的辅助函数（按调用关系求闭包）
    5. 写入前检查标识符冲突，写入后立刻做 node 语法检查，失败自动回滚
    6. 默认演练，加 --apply 才真正写入；写入前自动备份

用法
    py upgrade_project.py --project <工程目录>            # 只看差异
    py upgrade_project.py --project <工程目录> --apply    # 执行迁移
    py upgrade_project.py --project <工程目录> --apply --modules cam2,fx
"""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
STARTER_TPL = SKILL / "assets" / "starter" / "index.template.html"

# 模块定义：block 指明注入到 <style> 还是 <script>
MODULES = {
    "grid": {
        "title": "版式栅格（CSS 变量，只补 :root 里缺失的令牌）",
        "block": "style",
        "kind": "cssvars",   # 特殊处理：按变量名逐个补，不搬整块 CSS
        "vars": ["--gx", "--gw", "--gcol", "--ggap", "--band-title", "--band-sub",
                 "--band-body", "--band-bodyh", "--band-take", "--safe", "--subzone"],
    },
    "gridjs": {
        "title": "版式栅格（JS 常量，与 CSS :root 成对）",
        "block": "script",
        "start": "/* ====== 版式栅格（与 CSS :root 的 --gx/--band-* 成对维护）======",
        "end": "/* ====== 节奏引擎",
    },
    "rhythm": {
        "title": "节奏引擎（入场/退场时长与缓动收敛到一处）",
        "block": "script",
        "start": "/* ====== 节奏引擎（C：入场/退场时长与缓动收敛到一处）======",
        "end": "/* ====== 缓动库",
    },
    "easing": {
        "title": "缓动库",
        "block": "script",
        "start": "/* ====== 缓动库（P0）======",
        "end": "/* ====== CAM2 2D 运镜",
    },
    "cam2": {
        "title": "CAM2 2D 运镜",
        "block": "script",
        "start": "/* ====== CAM2 2D 运镜（P0）======",
        "end": "/* ====== Canvas2D 助手",
    },
}

# 注入锚点：模块插在这些标记之前
ANCHORS = {
    "style": "/* ============ 视觉风格预设",
    "script": "/* ====== Canvas2D 助手",
}
# style 块的插入位置要放在风格预设之前（栅格在预设之后定义会覆盖变量），
# 但工程若已有风格预设，就插在预设之后更安全。这里统一用"预设之后"。
STYLE_ANCHOR_ALT = "/* ---------- 正文场景通用"

FX_BLOCK_START = "function lightSweep("
FX_BLOCK_END = "return {pal:pal"
FX_EXPORTS = ["lightSweep", "stageLine", "ghostText", "haloRing", "heroGlow",
              "bigNumber", "glitchIn", "whiteFlash", "setPiece", "SET_PIECE"]
FX_DEPS = [
    ("clamp", r"var clamp=function\(x,a,b\)\{[^\n]*\n"),
    ("lerp", r"var lerp=function\(a,b,x\)\{[^\n]*\n"),
    ("out", r"var out=function\(x\)\{[^\n]*\n"),
    ("ph", r"var ph=function\(t,t0,dur\)\{[^\n]*\n"),
    ("count", r"function count\(t,t0,dur,from,to\)\{(?:.|\n)*?\n    \}\n"),
    ("hlColor", r"function hlColor\(\)\{[^\n]*\n"),
]
ORDER = ["grid", "gridjs", "rhythm", "easing", "cam2"]


def read(p):
    return Path(p).read_text(encoding="utf-8")


def extract_module(tpl, start, end):
    i = tpl.find(start)
    if i < 0:
        return None
    j = tpl.find(end, i + len(start))
    if j < 0:
        return None
    return tpl[i:j].rstrip() + "\n"


def iife_body(t, name):
    m = re.search(r"var " + name + r"=\(function\(\)\{", t)
    if not m:
        return None
    start = m.end()
    depth, j = 1, start
    while j < len(t) and depth:
        if t[j] == "{":
            depth += 1
        elif t[j] == "}":
            depth -= 1
        j += 1
    return t[start:j]


def has_func(t, name):
    return bool(re.search(r"function\s+" + name + r"\s*\(|(?:var|let|const)\s+" + name + r"\s*=", t))


def block_bounds(t, tag):
    """返回某个标签块的 (start, end) 字符位置。tag='style' 或 'script'。
    script 取主块（跳过 timeline JSON 那个）。"""
    if tag == "style":
        i = t.find("<style>")
        j = t.find("</style>", i)
        return (i, j) if i >= 0 and j > i else (None, None)
    i = t.find('<script id="timeline"')
    i = t.find(">", i) + 1
    i = t.find("</script>", i)
    i = t.find("<script>", i)
    j = t.find("</script>", i)
    return (i, j) if i >= 0 and j > i else (None, None)


def top_decls(seg, inside_iife=False):
    """收集"顶层"声明：跳过缩进更深、且位于 IIFE 内部的成员。
    做法：只认同级缩进的声明行。对整块 JS，顶层就是 2 空格缩进。"""
    out = {}
    for ln in seg.splitlines():
        m = re.match(r"^( *)(?:var|let|const)\s+(\w+)\s*=", ln)
        m2 = re.match(r"^( *)function\s+(\w+)\s*\(", ln)
        mm = m or m2
        if mm:
            out.setdefault(mm.group(2), []).append((len(mm.group(1)), ln.strip()))
    return out


def check_clash(tpl, proj, keys):
    """只在"同名且定义原文不同"时报冲突，且只比同名中缩进最小（最外层）的那份。"""
    proj_d = top_decls(proj)
    clashes = []
    for k in keys:
        m = MODULES[k]
        if m.get("kind") == "cssvars":
            continue   # 变量级模块不涉及 JS 标识符，无冲突可能
        seg = extract_module(tpl, m["start"], m["end"]) or ""
        new_d = top_decls(seg)
        for name, items in new_d.items():
            if name not in proj_d:
                continue
            nb = min(items)[1]
            ob = min(proj_d[name])[1]
            # 缩进更深的是函数体内局部变量，不参与比较
            if min(items)[0] > 2 or min(proj_d[name])[0] > 2:
                continue
            if nb != ob:
                clashes.append((k, name, nb, ob))
    return clashes


def check_syntax(path):
    """用 node --check 校验 <script> 主块。返回 (True|False|None, msg)。"""
    try:
        t = read(path)
        i, j = block_bounds(t, "script")
        if i is None:
            return None, "找不到 <script> 主块"
        js = t[i + len("<script>"):j]
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(js)
            tmp = f.name
        r = subprocess.run(["node", "--check", tmp], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        Path(tmp).unlink(missing_ok=True)
        if r.returncode == 0:
            return True, ""
        return False, (r.stderr or "").strip().splitlines()[:6]
    except FileNotFoundError:
        return None, "node 不可用，跳过语法检查"
    except Exception as e:
        return None, "语法检查异常：%s" % e


def detect(proj, tpl):
    missing = []
    for k, m in MODULES.items():
        if m.get("kind") == "cssvars":
            # 变量级模块：当作缺失，除非工程 :root 里已有全部变量
            i, j = block_bounds(proj, "style")
            css = proj[i:j] if i is not None else ""
            if not all(v + ":" in css for v in m["vars"]):
                missing.append(k)
        elif m["start"] not in proj:
            missing.append(k)
    # 保持 MODULES 定义顺序
    missing = [k for k in MODULES if k in missing]
    c2 = iife_body(proj, "C2")
    need_fx = bool(c2) and not has_func(c2, "heroGlow")
    return missing, need_fx


def extract_cssvars(tpl, proj, var_names):
    """只抽取模板 :root 里指定变量的定义行，绝不带其他 CSS。
    返回 (代码, 缺失变量列表)。"""
    i, j = block_bounds(tpl, "style")
    if i is None:
        return None, var_names
    css = tpl[i:j]
    # 定位 :root 块
    m = re.search(r":root\s*\{(.*?)\n\s*\}", css, re.S)
    if not m:
        return None, var_names
    root = m.group(1)
    lines, got = [], []
    for ln in root.splitlines():
        hit = [v for v in var_names if v + ":" in ln]
        if hit:
            lines.append(ln.strip())
            got.extend(hit)
    missing = [v for v in var_names if v not in got]
    return ("\n".join(lines) if lines else None), missing


def insert_cssvars(proj, code):
    """把变量定义插进工程 :root 块的末尾（} 之前）。"""
    i, j = block_bounds(proj, "style")
    if i is None:
        return None, "找不到 <style> 块"
    css = proj[i:j]
    m = re.search(r"(:root\s*\{)", css, re.S)
    if not m:
        return None, "找不到 :root 块"
    # 找 :root 的结束 }
    # 花括号配对定位 :root 结束（不能用 "\n}"，工程的收尾格式不固定）
    depth, k = 1, m.end()
    while k < len(css) and depth:
        if css[k] == "{":
            depth += 1
        elif css[k] == "}":
            depth -= 1
        k += 1
    if depth:
        return None, (":root 块未闭合（花括号不配对）。"
                      "常见原因：工程 :root 的收尾 \"}\" 与最后一条声明同行，"
                      "却被别的工具/脚本删掉了那行——先手工确认 :root 闭合再迁移")
    pos = i + k - 1   # 指向 "}" 本身，变量插在它之前
    line_start = proj.rfind("\n", i, pos) + 1
    if proj[line_start:pos].strip():
        # "}" 与别的声明同行：切到 "}" 之前，自己补换行与缩进
        line_start, tail = pos, "\n  "
    else:
        # "}" 独占一行：切到该行行首，原文自带的缩进会跟着 proj[line_start:] 走，
        # 这里只需补一个换行，**不要再加缩进**（加了两边叠加会变成 4 空格）。
        tail = "\n"
    add = ("    /* 版式栅格令牌（由 upgrade_project.py 从技能模板补入） */\n"
           + code.replace("\n", "\n    ") + tail)
    return proj[:line_start] + add + proj[line_start:], None


def build_fx(tpl, proj):
    i0 = tpl.find(FX_BLOCK_START)
    i1 = tpl.find(FX_BLOCK_END, i0)
    if i0 < 0 or i1 < 0:
        return None, "技能模板里找不到高光块"
    block = tpl[i0:i1].rstrip()

    c2 = iife_body(proj, "C2") or ""
    dep_lines = []
    for name, pat in FX_DEPS:
        if not has_func(c2, name):
            m = re.search(pat, tpl)
            if not m:
                return None, "技能模板里找不到依赖 %s" % name
            dep_lines.append("    " + m.group(0).strip())

    parts = []
    if dep_lines:
        parts.append("    /* ====== 高光块依赖的数学助手（与技能模板同源）====== */\n"
                     + "\n".join(dep_lines) + "\n")
    body = "\n".join(("    " + ln.strip()) if ln.strip() else "" for ln in block.splitlines())
    parts.append("    /* ====== 高光编排（P0）：登场型 set piece ====== */\n" + body + "\n")
    return "\n".join(parts), None


def insert_fx(proj, fx_code):
    m = re.search(r"\n([ \t]*)return\s*\{pal:pal", proj)
    if not m:
        return None, "C2 里找不到 return 导出表"
    pos = m.start() + 1
    new = proj[:pos] + fx_code + "\n" + proj[pos:]
    anchor = re.search(r"([ \t]*)alpha\s*:\s*alpha\s*,", new)
    if not anchor:
        return None, "C2 导出表里找不到 alpha 锚点"
    add = "".join("\n%s%s:%s," % (anchor.group(1), fn, fn) for fn in FX_EXPORTS)
    return new[:anchor.end()] + add + new[anchor.end():], None


def upgrade(proj: Path, apply_changes: bool, only=None):
    tpl_path = proj / "index.template.html"
    if not tpl_path.exists():
        print("错误：%s 不存在" % tpl_path)
        return 2
    tpl, cur = read(STARTER_TPL), read(tpl_path)

    missing, need_fx = detect(cur, tpl)
    if only:
        missing = [k for k in missing if k in only]
        need_fx = need_fx and ("fx" in only)

    print("工程：%s" % proj)
    print("模板：%s（%d 行）" % (STARTER_TPL.name, len(tpl.splitlines())))
    print("当前：%d 行\n" % len(cur.splitlines()))

    if not missing and not need_fx:
        print("已是最新，无需迁移。")
        return 0

    print("=== 缺失的基础设施 ===")
    for k in missing:
        print("  x %-8s %s" % (k, MODULES[k]["title"]))
    if need_fx:
        print("  x %-8s 高光编排（%d 个函数）" % ("fx", len(FX_EXPORTS)))

    clashes = check_clash(tpl, cur, missing)
    if clashes:
        print("\n=== 冲突警告 ===")
        for mod, name, nb, ob in clashes:
            print("  ! %s.%s" % (mod, name))
            print("      模板: %s" % nb[:84])
            print("      工程: %s" % ob[:84])
        print("  注入后以模板定义为准，工程原有行为可能改变。")

    if not apply_changes:
        print("\n演练模式，未修改文件。确认后加 --apply。")
        return 0

    bak = tpl_path.with_suffix(".html.bak")
    shutil.copy2(tpl_path, bak)
    print("\n已备份 -> %s" % bak.name)

    new = cur
    # 按区块分组注入
    by_block = {"style": [], "script": []}
    for k in ORDER:
        if k not in missing:
            continue
        # 变量级模块（grid）：只补 :root 里缺失的令牌，不搬 CSS 块。
        # 搬整块的风险已被实测证明：会把 header 字号等无关规则一起带进来。
        if MODULES[k].get("kind") == "cssvars":
            code, gone = extract_cssvars(tpl, new, MODULES[k]["vars"])
            if not code:
                print("  ! %s 抽取变量失败" % k)
                continue
            new, err = insert_cssvars(new, code)
            if err:
                print("  ! %s 注入失败：%s" % (k, err))
                shutil.copy2(bak, tpl_path)
                print("  已回滚，未做任何修改")
                return 1
            print("  + 注入 %-8s %s（%d 个令牌）" % (k, MODULES[k]["title"], len(MODULES[k]["vars"]) - len(gone)))
            if gone:
                print("      模板中也缺这些变量：%s" % gone)
            continue
        blk = extract_module(tpl, MODULES[k]["start"], MODULES[k]["end"])
        if not blk:
            print("  ! 抽取 %s 失败" % k)
            continue
        by_block[MODULES[k]["block"]].append((k, blk))

    for tag, items in by_block.items():
        if not items:
            continue
        i, j = block_bounds(new, tag)
        if i is None:
            print("  ! 找不到 <%s> 块，跳过" % tag)
            continue
        # 插入点：块内锚点的**行首**；无锚点则块尾。
        # 必须对齐到行首：锚点行自身带缩进（实测 +2 空格），
        # 直接插在字符位置会把锚点行的缩进并进注入代码，
        # 表现为「莫名少两个空格、多一个空行」——语法能过，但文件被悄悄改脏。
        key = ANCHORS[tag]
        pos = new.find(key, i)
        if pos < 0 or pos > j:
            pos = j
        else:
            pos = new.rfind("\n", i, pos) + 1
        code = "\n".join(b for _, b in items)
        if not code.endswith("\n"):
            code += "\n"
        new = new[:pos] + code + new[pos:]
        for k, b in items:
            print("  + 注入 %-8s %s（%d 行，<%s>）" % (k, MODULES[k]["title"], len(b.splitlines()), tag))

    if need_fx:
        fx_code, err = build_fx(tpl, new)
        if err:
            print("  ! %s" % err)
        else:
            new, err = insert_fx(new, fx_code)
            if err:
                print("  ! %s" % err)
            else:
                print("  + 注入 %-8s 高光编排（含依赖与导出，<script> 内 C2）" % "fx")

    tpl_path.write_text(new, encoding="utf-8")
    print("\n写入完成：%d 行（原 %d 行）" % (len(new.splitlines()), len(cur.splitlines())))

    syn_ok, syn_msg = check_syntax(tpl_path)
    if syn_ok is False:
        print("\n=== 语法检查失败，已自动回滚 ===")
        for ln in syn_msg:
            print("  " + ln)
        shutil.copy2(bak, tpl_path)
        print("  已从 %s 恢复" % bak.name)
        return 1
    print("\n语法检查：%s" % ("通过" if syn_ok else syn_msg))

    chk = read(tpl_path)
    print("\n=== 校验 ===")
    ok = True
    for k in missing:
        m = MODULES[k]
        if m.get("kind") == "cssvars":
            i, j = block_bounds(chk, "style")
            css = chk[i:j] if i is not None else ""
            e = all(v + ":" in css for v in m["vars"])
        else:
            e = m["start"] in chk
        print("  %s %s" % ("OK  " if e else "FAIL", k))
        ok = ok and e
    if need_fx:
        c2 = iife_body(chk, "C2") or ""
        rm = re.search(r"return\s*\{pal:pal", c2)
        ret = c2[rm.start():] if rm else ""
        # 导出表核对：模板导出的每一项都必须出现在工程 return 表里
        for fn in FX_EXPORTS:
            e = (fn + ":") in ret
            print("  %s fx export %s" % ("OK  " if e else "FAIL", fn))
            ok = ok and e
        # 定义核对：SET_PIECE 是常量，其余是函数
        for fn in FX_EXPORTS:
            e = (("var SET_PIECE=" in c2) if fn == "SET_PIECE" else has_func(c2, fn))
            if not e:
                print("  FAIL fx def %s" % fn)
                ok = False
    print("\n" + ("迁移成功。下一步：py scripts/preview.py --project <工程> 刷新页面，"
                  "再跑 probe_page.py 验证画面。" if ok else "有项目失败，请检查。"))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="把老工程升级到当前技能模板的基础设施")
    ap.add_argument("--project", required=True)
    ap.add_argument("--apply", action="store_true", help="真正写入（默认只演练）")
    ap.add_argument("--modules", default=None, help="只处理指定模块，逗号分隔")
    a = ap.parse_args()
    only = [s.strip() for s in a.modules.split(",")] if a.modules else None
    return upgrade(Path(a.project).resolve(), a.apply, only)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
