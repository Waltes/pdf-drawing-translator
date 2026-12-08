# -*- coding: utf-8 -*-
"""
fmt 的形参不许叫 s —— 1.3.16 那次「没有产出文件」的根因用例。

事故经过（2026-12-09 00:26）：
    成品 PDF 已经写盘（3.4 MB），界面却提示「没有产出文件」。
    查下来是 core/i18n.py 的 fmt(s, **kw) 第一个形参叫 s，
    而模板里用 {s} 表示原文，调用写的是 i18n.fmt("原文：{s}", s=src)，
    Python 直接抛 TypeError: fmt() got multiple values for argument 's'。

它炸了三处：
    app.py:3555  整轮收尾，异常发生在 folders.append 之前 → 判「没产出」
    app.py:3524  清单写入，被 except: pass 吞掉 → 清单只剩标题
    app.py:513   计量清单，同样的调用，迟早静默失败

这条用例守的是「参数名」这件事本身：只要有人把形参改回 s，
下面 test_src_placeholder 立刻失败。test_old_shape 是反证 ——
它证明这个用例抓得住那个回归，不是写完就过的摆设。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import i18n


class TestFmtPlaceholder(unittest.TestCase):

    def tearDown(self):
        i18n.set_lang("zh")

    def test_src_placeholder(self):
        """模板里出现 {s} 时，s= 作为关键字参数必须能用"""
        self.assertEqual(i18n.fmt("原文：{s}", s="中文"), "原文：中文")

    def test_old_shape_would_fail(self):
        """
        反证：形参叫 s 的旧实现，同样的调用必崩。

        没有这条，上面那条用例在任何人眼里都只是「调了一下 fmt」，
        看不出它到底在防什么。
        """
        def old_fmt(s, **kw):
            return s.format(**kw)

        with self.assertRaises(TypeError):
            old_fmt("原文：{s}", s="中文")

    def test_mixed_placeholders(self):
        """多个占位符混用，s 只是其中一个"""
        got = i18n.fmt("第 {p} 页  {s} → {d}", p=3, s="甲", d="A")
        for part in ("第 3 页", "甲", "A"):
            self.assertIn(part, got)

    def test_english_template_keeps_value(self):
        """切到英文后同样要能代入 —— 英文词表里的模板也用 {s}"""
        i18n.set_lang("en")
        got = i18n.fmt("原文：{s}", s="abc")
        self.assertIn("abc", got)

    def test_no_placeholder(self):
        self.assertEqual(i18n.fmt("全部译出"), "全部译出")


class TestFmtCallSites(unittest.TestCase):
    """
    三处真实调用点的形状用例。

    不跑 GUI：直接把当年那三句调用原样拿来跑一遍。
    它们曾经是事故现场，留着比删掉有用 —— 以后谁再改 fmt 的签名，
    这里会和上层调用一起失败，而不是等客户跑完一份图纸才发现。
    """

    def test_material_report_line(self):
        got = i18n.fmt("原文：{s}", s="底座铁板长660")
        self.assertIn("底座铁板长660", got)

    def test_small_text_line(self):
        got = i18n.fmt("第 {p} 页  {s} → {d}", p=8, s="数量：900个", d="QTY: 900")
        self.assertIn("QTY: 900", got)

    def test_metric_line(self):
        got = i18n.fmt("第 {p} 页  {t}", p=2, t="底座铁板")
        self.assertIn("底座铁板", got)


if __name__ == "__main__":
    unittest.main()
