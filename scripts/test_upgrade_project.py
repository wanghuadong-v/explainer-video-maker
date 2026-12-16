# -*- coding: utf-8 -*-
"""upgrade_project.py 的回归测试。

为什么单独给这个脚本写测试：
    它是整个技能里唯一"用正则直接改写用户工程源码"的脚本，
    改错了不会报错，只会让用户的画面悄悄变样——这种故障最难发现。
    写它的时候实测出 3 个缺陷，每一条都是靠手工反复验证才抓到的，
    下面 3 个 test_*_regression 就是把这 3 次事故钉死。

怎么造样本：
    不依赖任何真实工程（真实工程会变、不该进测试）。
    做法是拿技能模板**反向剥掉**基础设施，造出一个"建于早期版本的老工程"。
    模板一改，样本自动跟着变，测试不会过期。

用法：
    py test_upgrade_project.py            # 全部跑
    py test_upgrade_project.py -v         # 带每条断言的名字
"""
import io
import re
import shutil
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import upgrade_project as up


def read(p):
    return Path(p).read_text(encoding="utf-8")


def strip_module(t, start, end):
    """按字符位置精确删除一个模块（不走 extract_module，避免空白差异）。"""
    i = t.find(start)
    if i < 0:
        return t
    j = t.find(end, i + len(start))
    if j < 0:
        return t
    return t[:i] + t[j:]


def strip_cssvars(t, names):
    """删掉 :root 里指定变量的定义行。"""
    i, j = up.block_bounds(t, "style")
    css = t[i:j]
    kept = []
    for ln in css.splitlines():
        if any(v + ":" in ln for v in names):
            continue
        kept.append(ln)
    return t[:i] + "\n".join(kept) + t[j:]


def strip_fx(t):
    """删掉 C2 里的高光块与对应导出项。"""
    i0 = t.find(up.FX_BLOCK_START)
    i1 = t.find(up.FX_BLOCK_END, i0)
    if i0 >= 0 and i1 >= 0:
        t = t[:i0] + t[i1:]
    # 删导出项
    for fn in up.FX_EXPORTS:
        t = re.sub(r"\n[ \t]*" + re.escape(fn) + r"\s*:\s*" + re.escape(fn) + r"\s*,", "", t)
    # 删依赖助手（老工程的 C2 里本来就没有它们）
    for name, pat in up.FX_DEPS:
        t = re.sub(pat, "", t)
    return t


def make_old_project(dst: Path):
    """造一个"缺全部基础设施"的老工程样本。"""
    t = read(up.STARTER_TPL)

    # 1) 删 4 个 JS 模块（grid 是 CSS 变量级，单独处理）
    for key in ("gridjs", "rhythm", "easing", "cam2"):
        m = up.MODULES[key]
        t = strip_module(t, m["start"], m["end"])

    # 2) 删 CSS 栅格令牌
    t = strip_cssvars(t, up.MODULES["grid"]["vars"])

    # 3) 删高光块与导出
    t = strip_fx(t)

    dst.mkdir(parents=True, exist_ok=True)
    (dst / "index.template.html").write_text(t, encoding="utf-8")
    return dst


def quiet(fn, *a, **kw):
    """吃掉脚本的打印，只在失败时看得见。"""
    buf = io.StringIO()
    with redirect_stdout(buf):
        r = fn(*a, **kw)
    return r, buf.getvalue()


def css_vars(t):
    """取 <style> 里所有 CSS 变量的定义值。"""
    i, j = up.block_bounds(t, "style")
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", t[i:j]))


def drop_c2(t):
    """摘掉整个 C2 IIFE（连同 `var C2=(function(){...})();` 一行）。

    C2 是唯一会被合法改写的区域：注入高光块会插入函数、并往导出表追加条目，
    编辑导出表必然重排那几行的排版。其余部分应当"只增不删"。
    """
    body = up.iife_body(t, "C2")
    if body is None:
        return t
    start = t.find(body)
    # 连同外层 "var C2=(function(){" 与 "})();" 一起摘掉
    head = t.rfind("\n", 0, start) + 1
    end = t.find("})();", start)
    end = t.find("\n", end) + 1 if end >= 0 else len(t)
    return t[:head] + t[end:]


class TestOldProjectFixture(unittest.TestCase):
    """样本本身要真的是"老工程"，否则后面测的是假东西。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.proj = make_old_project(self.tmp / "old")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_fixture_looks_old(self):
        """样本必须缺失全部 6 项，不能一边缺一边有。"""
        t = read(self.proj / "index.template.html")
        missing, need_fx = up.detect(t, read(up.STARTER_TPL))
        self.assertEqual(sorted(missing),
                         sorted(["grid", "gridjs", "rhythm", "easing", "cam2"]),
                         "样本缺失模块不对：%s" % missing)
        self.assertTrue(need_fx, "样本应当被判定为缺高光编排")


class TestMigration(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.proj = make_old_project(self.tmp / "old")
        self.tpl_path = self.proj / "index.template.html"
        self.before = read(self.tpl_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def migrate(self):
        r, out = quiet(up.upgrade, self.proj, True)
        self.assertEqual(r, 0, "迁移失败，输出：\n%s" % out)
        return read(self.tpl_path), out

    # ---- 3 个事故的防回归 ----

    def test_regression_css_goes_into_style_not_script(self):
        """事故 1：CSS 变量被插进 <script>，直接语法错误。

        钉住：注入的 CSS 令牌必须落在 <style> 内，JS 模块必须落在 <script> 内。
        """
        after, _ = self.migrate()
        si, sj = up.block_bounds(after, "style")
        ji, jj = up.block_bounds(after, "script")
        self.assertIsNotNone(si, "迁移后找不到 <style>")

        style, script = after[si:sj], after[ji:jj]
        for v in up.MODULES["grid"]["vars"]:
            self.assertIn(v + ":", style, "CSS 令牌 %s 没进 <style>" % v)
            self.assertNotIn(v + ":", script, "CSS 令牌 %s 跑进了 <script>" % v)

        for key in ("gridjs", "rhythm", "easing", "cam2"):
            self.assertIn(up.MODULES[key]["start"], script,
                          "JS 模块 %s 没进 <script>" % key)

    def test_regression_does_not_touch_existing_css(self):
        """事故 2：按注释标记整块搬 CSS，把 header 字号从 25px 顶成 28px。

        两个钉子：
          (a) 迁移前已有的每个 CSS 变量，值必须一字不变；
          (b) `header .title` 只能有一条定义（搬整块会导致重复定义后者覆盖前者）。
        """
        after, _ = self.migrate()
        va, vb = css_vars(self.before), css_vars(after)

        for k, v in va.items():
            self.assertIn(k, vb, "迁移后变量 %s 消失了" % k)
            self.assertEqual(v.strip(), vb[k].strip(),
                             "迁移改动了已有变量 %s：%s -> %s" % (k, v.strip(), vb[k].strip()))

        for rule in ("header .title", "header .chapter"):
            n = len(re.findall(re.escape(rule) + r"\s*\{", after))
            self.assertEqual(n, 1,
                             "%s 出现了 %d 次（应为 1 次），说明整块 CSS 被搬进来了" % (rule, n))

    def test_regression_exports_all_ten_fx(self):
        """事故 3：导出漏了 SET_PIECE（它是常量对象不是函数）。

        钉住：10 个导出一个不能少，且必须在 C2 的 return 表里。
        """
        after, _ = self.migrate()
        c2 = up.iife_body(after, "C2")
        self.assertIsNotNone(c2, "迁移后找不到 C2 IIFE")
        rm = re.search(r"return\s*\{pal:pal", c2)
        self.assertIsNotNone(rm, "C2 里找不到 return 导出表")
        ret = c2[rm.start():]

        self.assertEqual(len(up.FX_EXPORTS), 10, "导出清单应当是 10 项")
        for fn in up.FX_EXPORTS:
            self.assertIn(fn + ":", ret, "导出表漏了 %s" % fn)

    # ---- 其它硬保证 ----

    def test_scene_code_untouched(self):
        """迁移只加基础设施，绝不能改场景代码。

        三条钉子，由粗到细：
          (a) CONFIG（用户调参区）逐字相同；
          (b) SCENES（用户写的场景代码）逐字相同；
          (c) **除 C2 导出表外**，原文每一行都必须原样保留（行的多重集合包含）。

        (c) 为什么必须做、且必须排除导出表：
          - 导出表是唯一会被合法改写的区域（`return {pal:pal, alpha:alpha, ...`
            被拆成两行并追加 10 个导出项），排除它，其余一律不许动。
          - 不能只用 difflib 的 `delete` 判断：锚点缩进被顶掉那种事故，
            difflib 报的是 `replace` 而不是 `delete`，会被漏掉
            （已用变异测试验证过：漏掉时本测试形同虚设）。
        """
        after, _ = self.migrate()

        # (a) CONFIG 用花括号配对精确提取，逐字比对
        def brace_block(t, head):
            i = t.find(head)
            self.assertGreaterEqual(i, 0, "找不到 %s" % head)
            j, depth = t.find("{", i) + 1, 1
            while j < len(t) and depth:
                if t[j] == "{":
                    depth += 1
                elif t[j] == "}":
                    depth -= 1
                j += 1
            return t[i:j]

        self.assertEqual(brace_block(self.before, "var CONFIG = {"),
                         brace_block(after, "var CONFIG = {"),
                         "CONFIG 调参区被改动了")

        # (b) 场景区逐字比对
        def block(t):
            i = t.find("var SCENES")
            j = t.find("window.__seek=render;", i)
            self.assertTrue(i >= 0 and j > i, "找不到 SCENES 哨兵区块")
            return t[i:j]

        self.assertEqual(block(self.before), block(after),
                         "SCENES 场景代码被改动了")

        # (c) 摘掉整个 C2 IIFE 后，其余部分只许增不许删
        old_c = Counter(drop_c2(self.before).splitlines())
        new_c = Counter(drop_c2(after).splitlines())
        lost = {ln: (n, new_c[ln]) for ln, n in old_c.items() if new_c[ln] < n}
        self.assertEqual(lost, {}, "迁移删改或减少了原有内容（行 -> 原/新次数）：%s"
                         % dict(list(lost.items())[:5]))

    def test_syntax_valid_after_migration(self):
        """迁移后 JS 必须能过 node --check。node 不在就跳过。"""
        after, _ = self.migrate()
        ok, msg = up.check_syntax(self.tpl_path)
        if ok is None:
            self.skipTest("node 不可用：%s" % msg)
        self.assertTrue(ok, "迁移后语法错误：%s" % msg)

    def test_idempotent(self):
        """跑第二遍必须识别"已是最新"，且文件不再变化。"""
        first, _ = self.migrate()

        before = read(self.tpl_path)
        r, out = quiet(up.upgrade, self.proj, True)
        self.assertEqual(r, 0)
        self.assertIn("已是最新", out, "第二遍没有识别出已是最新，输出：\n%s" % out)
        self.assertEqual(first, read(self.tpl_path), "第二遍又改了文件（不幂等）")

    def test_dry_run_writes_nothing(self):
        """演练模式绝不能写文件。"""
        r, out = quiet(up.upgrade, self.proj, False)
        self.assertEqual(r, 0)
        self.assertEqual(self.before, read(self.tpl_path), "演练模式竟然改了文件")
        self.assertIn("演练", out)
        self.assertFalse((self.proj / "index.template.html.bak").exists(),
                         "演练模式不该产生备份")

    def test_backup_created_on_apply(self):
        self.migrate()
        bak = self.proj / "index.template.html.bak"
        self.assertTrue(bak.exists(), "写入前必须备份")
        self.assertEqual(read(bak), self.before, "备份内容与迁移前不一致")

    def test_modules_filter(self):
        """--modules cam2 只补 CAM2，不应顺手补别的。"""
        r, out = quiet(up.upgrade, self.proj, True, ["cam2"])
        self.assertEqual(r, 0)
        after = read(self.tpl_path)
        self.assertIn(up.MODULES["cam2"]["start"], after, "CAM2 没补上")
        self.assertNotIn(up.MODULES["rhythm"]["start"], after,
                         "--modules cam2 不该顺带补 rhythm")


class TestDetect(unittest.TestCase):
    def test_fresh_template_is_latest(self):
        """直接拿技能模板当工程，应当判定为已是最新。"""
        tmp = Path(tempfile.mkdtemp())
        try:
            tpl = read(up.STARTER_TPL)
            (tmp / "index.template.html").write_text(tpl, encoding="utf-8")
            missing, need_fx = up.detect(tpl, tpl)
            self.assertEqual(missing, [], "新模板被判成缺模块：%s" % missing)
            self.assertFalse(need_fx, "新模板被判成缺高光")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestSyntaxGuard(unittest.TestCase):
    """语法检查这道安全网必须真的会"拒绝"。"""

    # block_bounds 要求主 <script> 必须排在那段 timeline JSON 之后，
    # 所以假样本也得照真实结构摆，否则会因"找不到主块"被跳过而不是被判错。
    HEAD = ("<style>:root{--a:1px;}</style>\n"
            '<script id="timeline" type="application/json">{"total":1}</script>\n'
            "<script>\n")

    def test_detects_broken_js(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            p = tmp / "bad.html"
            p.write_text(self.HEAD + "var a = 1;\nif (a {\n</script>", encoding="utf-8")
            ok, msg = up.check_syntax(p)
            if ok is None:
                self.skipTest("node 不可用：%s" % msg)
            self.assertFalse(ok, "坏语法没被 check_syntax 抓到")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_accepts_good_js(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            p = tmp / "ok.html"
            p.write_text(self.HEAD + "(function(){ var a = 1; })();\n</script>", encoding="utf-8")
            ok, msg = up.check_syntax(p)
            if ok is None:
                self.skipTest("node 不可用：%s" % msg)
            self.assertTrue(ok, "好语法被判成错：%s" % msg)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    unittest.main(verbosity=2)
