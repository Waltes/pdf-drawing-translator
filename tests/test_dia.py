# -*- coding: utf-8 -*-
"""
直径符号的读字端修复。

客户报的是「32 前面那个直径符号，有时候能识别有时候不行」。查下来两条路都不牢靠：
形状那一路对小字无效（12.5pt 的 ø 在整页 300dpi 下闭运算就把两个洞糊掉），
翻译模型那一路看上下文心情。所以要在读字这一端定死。

这个用例守的是「改哪几个、不改哪几个」—— 改错一个符号等于把孔径加工错，
所以边界比命中更重要。
"""

import unittest

from core.image_text import _dia_case, fix_dia_symbols


class TestLeadingZero(unittest.TestCase):
    """ø 被读成数字零。"""

    def test_pipe_label(self):
        self.assertEqual(fix_dia_symbols("032*2mm圆管"), "ø32*2mm圆管")

    def test_hole_label(self):
        self.assertEqual(fix_dia_symbols("020mm排水孔"), "ø20mm排水孔")

    def test_replaces_not_inserts(self):
        """替换不是插入：多留一个零，孔径就写成 032 了。"""
        got = fix_dia_symbols("032mm")
        self.assertEqual(got, "ø32mm")
        self.assertNotIn("0", got)

    def test_decimal_is_not_a_symbol(self):
        self.assertEqual(fix_dia_symbols("0.5mm"), "0.5mm")

    def test_range_is_not_a_symbol(self):
        self.assertEqual(fix_dia_symbols("0-3mm"), "0-3mm")

    def test_zero_padded_drawing_is_left_alone(self):
        """别处也在补零的，说明这张图的 0 是真零。"""
        self.assertEqual(fix_dia_symbols("05x05x1.5mm"), "05x05x1.5mm")

    def test_no_unit_no_change(self):
        """前段没单位的（零件编号之类）不动。"""
        self.assertEqual(fix_dia_symbols("0601A"), "0601A")


class TestAlphaMisread(unittest.TestCase):
    """ø 被读成希腊字母 α。"""

    def test_mid_string(self):
        self.assertEqual(fix_dia_symbols("正中开α20mm排水孔，"), "正中开ø20mm排水孔，")

    def test_no_number_no_change(self):
        """真正的角度符号 α 不能动。"""
        self.assertEqual(fix_dia_symbols("α=30°"), "α=30°")

    def test_ghost_after_shape_pass(self):
        """形状那一路先补过 ø 的重影要并成一个。"""
        self.assertEqual(fix_dia_symbols("两端αø12mm小孔"), "两端ø12mm小孔")


class TestSymbolCase(unittest.TestCase):
    """符号大小写跟原文走，不受「句首大写」影响。"""

    def test_lowercase_source_forces_lower(self):
        self.assertEqual(_dia_case("ø32*2mm圆管", "Ø32×2mm round tube"),
                         "ø32×2mm round tube")

    def test_uppercase_source_forces_upper(self):
        self.assertEqual(_dia_case("Ø50孔", "ø50 hole"), "Ø50 hole")

    def test_no_symbol_in_source_leaves_output(self):
        self.assertEqual(_dia_case("12mm", "Ø12"), "Ø12")

    def test_empty_output(self):
        self.assertEqual(_dia_case("ø12mm", ""), "")


if __name__ == "__main__":
    unittest.main()
