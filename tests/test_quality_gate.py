# -*- coding: utf-8 -*-
"""
译文质检（_valid_translation）的误杀回归。

为什么单独一份：这三类误杀都不会报错、不会崩，只会让**正确的译文**
被退回重译，重译回来还是同一句，再判不过 —— 几轮之后整条退回英文原文，
用户看到的是「这一格根本没翻」。日志里记成「模型自己原样返回」，
看起来像模型不肯翻，实际是我们自己的闸门。

三个真实案例（原文取自桌面 DES-FFW-40-C_RevC_RFQ.pdf 的真段落）：
  1) `4-way block pallet` → 「四面进叉垫块托盘」：数字 4 写成了「四」，
     数字保真校验找不到 ASCII 的 4，判丢数。
  2) `Q235B / A36, 15.875 mm` → 「Q235B / A36，15.88mm（或16.00mm）」：
     汉字只有「或」一个，单位倒有两个，被判成半中半英。
  3) `1.15–1.25 g/cm³` → 「1.15–1.25 g/cm³，模型取1.20」：
     复合单位里的 cm 前面是斜杠不是数字，走不到「紧跟数字的单位」豁免，
     被判成残留英文。

反向用例同样重要：放宽之后，「3 pcs → 5个」「4-way pallet → 4-way pallet托盘」
这类真问题必须照样拦住。

不需要接口、不需要网络：Translator 的 AI 通道全程关着。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.translate import Translator


def _tr(dst="zh", units="metric"):
    """不接任何通道的翻译器：只用来跑质检，不发请求、不写配置"""
    tr = Translator({"online_fallback": False,
                     "llm": {"enabled": False},
                     "translate": {"src": "en", "dst": dst, "units": units}})
    tr.set_direction("en", dst, units=units, save=False)
    return tr


class TestChineseNumeral(unittest.TestCase):
    """数量写成中文数字不算丢数（4 → 四）。"""

    @classmethod
    def setUpClass(cls):
        cls.tr = _tr()

    def test_count_in_chinese_numeral_passes(self):
        cases = [
            ("4-way block pallet", "四面进叉垫块托盘"),
            ("2:1 beveled edges on 3 sides", "三边2:1斜边"),
            ("2 lock holes", "两个锁孔"),
            ("12 bolts", "十二个螺栓"),
            ("20 pcs", "二十个"),
            ("100 units", "一百件"),
        ]
        for src, out in cases:
            with self.subTest(src=src):
                self.assertTrue(self.tr._valid_translation(src, out, "zh"))

    def test_wrong_count_is_still_rejected(self):
        # 值是「数」的时候，中文数字只是一个写法，不是免检牌
        for src, out in [("3 pcs", "5个"), ("3 pcs", "五个"),
                         ("4-way pallet", "六面进叉托盘")]:
            with self.subTest(src=src, out=out):
                self.assertFalse(self.tr._valid_translation(src, out, "zh"))

    def test_leading_zero_code_is_not_a_count(self):
        # 007 是编号，不该按「数量 7」去跟「七」比
        self.assertFalse(self.tr._cn_numeral_hit("007", "七号件"))


class TestUnitIsNotEnglish(unittest.TestCase):
    """计量单位不算「没翻干净的英文」。"""

    @classmethod
    def setUpClass(cls):
        cls.tr = _tr()

    def test_metric_only_line_passes(self):
        # 汉字只有一个「或」，单位两个 mm —— 这是标准的中文标注写法
        self.assertTrue(self.tr._valid_translation(
            "Q235B / A36, 15.875 mm (or 16 mm)",
            "Q235B / A36，15.88mm（或16.00mm）", "zh"))

    def test_compound_unit_is_not_leftover(self):
        # g/cm³ 里的 cm 是单位，不是残留英文
        self.assertTrue(self.tr._valid_translation(
            "1.15–1.25 g/cm³. Model assumes 1.20",
            "1.15–1.25 g/cm³，模型取1.20", "zh"))

    def test_real_leftover_english_still_rejected(self):
        # 真没翻的普通英文词照样拦：放宽单位不等于放行整句
        self.assertFalse(self.tr._valid_translation(
            "4-way pallet with bottom deck", "4-way pallet托盘", "zh"))


class TestRealParagraph(unittest.TestCase):
    """RFQ 原段落整句过闸，防止以后再被单条规则拦下。"""

    @classmethod
    def setUpClass(cls):
        cls.tr = _tr()

    def test_pallet_sentence(self):
        self.assertTrue(self.tr._valid_translation(
            "48 × 40 in (1219 × 1016 mm) 4-way block pallet with full bottom "
            "deck, ISPM-15 heat-treated and stamped.",
            "1219.20×1016.00mm 四面进叉垫块托盘，带全底板，经 ISPM-15 热处理并打钢印。",
            "zh"))

    def test_prose_paragraph(self):
        # 整段正文：本来就是通过的，留在这里防回归（prose 不该被任何规则拦）
        self.assertTrue(self.tr._valid_translation(
            "The body is compression molded around the plate and dowel in one "
            "shot. Rubber flows through the 8 lock holes.",
            "本体一次模压成型，将钢板与定位销整体包覆。橡胶流入8个锁紧孔。",
            "zh"))


class TestStandardCodes(unittest.TestCase):
    """
    标准号不是「词」，图上原样保留，也不该进漏译清单。

    RFQ 第 5 页有六条纯标准号（ASTM D412 之类），原来每条都被判成
    「有英文没翻」，清单上六条噪音把真正没翻的两条长注记盖住了。
    """

    def test_code_only_has_nothing_to_translate(self):
        from core import typography
        for s in ("ASTM D412", "ASTM G154; ASTM D1149", "ASTM D395 B",
                  "GB/T 700", "ISO 9001", "MIL-STD-810", "DIN 933",
                  "ISPM-15"):
            self.assertFalse(typography.needs_translation(s), s)

    def test_code_inside_a_sentence_still_needs_translation(self):
        from core import typography
        for s in ("Q235B（GB/T 700）或 ASTM A36，热轧",
                  "Panel meets ASTM D412 and ISO 9001",
                  "ISPM-15 heat-treated and stamped.",
                  "ASTM A36 steel"):
            self.assertTrue(typography.needs_translation(s), s)

    def test_plain_words_are_not_swallowed(self):
        # EN / ISO 单独出现时仍是词（缩写），不能被当成标准号吃掉
        from core import typography
        self.assertTrue(typography.needs_translation("EN"))
        self.assertTrue(typography.needs_translation("ISO"))


if __name__ == "__main__":
    unittest.main()
