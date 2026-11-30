# -*- coding: utf-8 -*-
"""
单位符号写法的规范化（casing.fix_units）。

注意：本文件不叫 test_units.py —— 那个名字已被 xcore 那套表格换算用例占用
（它测的是英制转公制、符号全大写 KG / MM），两者职责不同不能混：
那份管「数值换不换」，这份管「单位写没写错」。

客户原话：「2Mm 这种单位错误是不可接受的」。

来源是模型，不是本地规则。2026-11-19 的运行记录里：
    032*2mm圆管  -> 032×2Mm round tube
    25*1.5mm方管 -> 25×1.5Mm square tube
同一批里 ø20mm 又是对的，所以不是稳定错读，是模型偶发把单位首字母大写。
定制版侥幸挡住了（全大写路径会把数字后的单位先降小写再还原），通用版
一路放行 —— 因为通用版的设计是「不做任何大小写转换」。

但 mm / Mm 在国际单位制里差六个数量级（毫 vs 兆），这是量纲不是风格。
这个用例守两件事：
  ① 错写法一定被改回来（三种大小写变体、含随 × 出现的形态）；
  ② 长得像单位其实不是单位的一律不碰（2H 硬度、2A 等级、2T 容量、
     M8×30 螺纹、2Mm3 规格代号）—— 改坏型号比漏改更不可接受。
"""

import unittest

from core import casing


class TestWrongCaseFixed(unittest.TestCase):
    """模型把单位首字母大写。"""

    def test_mm_title_case(self):
        self.assertEqual(casing.fix_units("032×2Mm round tube"),
                         "032×2mm round tube")

    def test_thickness_in_spec_chain(self):
        self.assertEqual(casing.fix_units("25×1.5Mm square tube"),
                         "25×1.5mm square tube")

    def test_all_upper(self):
        self.assertEqual(casing.fix_units("2MM thick plate"),
                         "2mm thick plate")

    def test_tail_upper(self):
        self.assertEqual(casing.fix_units("2mM"), "2mm")

    def test_space_between_number_and_unit_kept(self):
        """数字与单位之间有空格时，只改单位，不替作者重排空格。"""
        self.assertEqual(casing.fix_units("2 Mm"), "2 mm")

    def test_other_length_units(self):
        for bad, want in [("5Cm", "5cm"), ("3Km", "3km"), ("8Dm", "8dm")]:
            self.assertEqual(casing.fix_units(bad), want)


class TestCaseCanonicalised(unittest.TestCase):
    """本身带大写的单位，写成全大写或全小写都要归一。"""

    def test_pascal(self):
        self.assertEqual(casing.fix_units("2PA"), "2Pa")
        self.assertEqual(casing.fix_units("2pa"), "2Pa")

    def test_kilo_and_mega_pascal(self):
        self.assertEqual(casing.fix_units("2kpa"), "2kPa")
        self.assertEqual(casing.fix_units("2KPA"), "2kPa")
        self.assertEqual(casing.fix_units("2MPA"), "2MPa")

    def test_hertz_and_minute(self):
        self.assertEqual(casing.fix_units("10HZ"), "10Hz")
        self.assertEqual(casing.fix_units("2MIN"), "2min")


class TestAlreadyCorrectUntouched(unittest.TestCase):
    """写对的连一个字符都不动。"""

    def test_plain_mm(self):
        for s in ["2mm", "ø20mm drain hole", "1118×3050mm", "3.05m"]:
            self.assertEqual(casing.fix_units(s), s)

    def test_abbreviations_are_not_units(self):
        """pcs / pc 是缩写不是单位，大小写由风格层管，不在这里改。"""
        for s in ["750pcs", "3kg/pc", "20 pcs"]:
            self.assertEqual(casing.fix_units(s), s)

    def test_empty(self):
        self.assertEqual(casing.fix_units(""), "")
        self.assertIsNone(casing.fix_units(None))


class TestNotAUnit(unittest.TestCase):
    """长得像单位但其实是型号、等级、代号 —— 一律不碰。"""

    def test_single_letter_codes(self):
        # 2H 铅笔硬度、2A 等级、2T 容量、2M 长度代号
        for s in ["2H pencil", "2A grade", "2T capacity", "2M long"]:
            self.assertEqual(casing.fix_units(s), s)

    def test_thread_and_standard(self):
        for s in ["M8×30", "DN50", "Q235"]:
            self.assertEqual(casing.fix_units(s), s)

    def test_unit_followed_by_alnum_is_a_code(self):
        """2Mm3 后面还接字母数字，是规格代号不是「2 兆米」。"""
        self.assertEqual(casing.fix_units("2Mm3 code"), "2Mm3 code")

    def test_bare_unit_without_number(self):
        """没有数字打头的单位不在本函数职责内。"""
        for s in ["MM thick", "all MM sizes"]:
            self.assertEqual(casing.fix_units(s), s)


class TestThroughStyleLayer(unittest.TestCase):
    """出口那个统一入口也要修，两个版次都要。"""

    def setUp(self):
        self._orig = casing.edition.upper_case

    def tearDown(self):
        casing.edition.upper_case = self._orig

    def test_standard_edition(self):
        casing.edition.upper_case = lambda: False
        self.assertEqual(casing.apply_style("032×2Mm round tube"),
                         "032×2mm round tube")

    def test_dynamic_edition_keeps_unit_lowercase(self):
        """定制版整条转大写，但单位必须还是小写。"""
        casing.edition.upper_case = lambda: True
        got = casing.apply_style("25×1.5Mm square tube")
        self.assertEqual(got, "25×1.5mm SQUARE TUBE")

    def test_dynamic_edition_pascal_not_flattened(self):
        """全大写路径过去会把 2Pa 压成 2pa —— SI 里 pa 是错的。"""
        casing.edition.upper_case = lambda: True
        self.assertEqual(casing.apply_style("2Pa"), "2Pa")
        self.assertEqual(casing.apply_style("2PA"), "2Pa")


class TestSwitchOffFails(unittest.TestCase):
    """关掉这道修复，用例必须失效 —— 证明它抓得住回归。"""

    def test_without_fix_the_typo_survives(self):
        orig = casing.fix_units
        casing.fix_units = lambda t: t
        try:
            got = casing.apply_style("032×2Mm round tube")
            self.assertIn("2Mm", got,
                          "关掉 fix_units 之后仍然是错的，说明用例抓的是这条路")
        finally:
            casing.fix_units = orig


if __name__ == "__main__":
    unittest.main()
