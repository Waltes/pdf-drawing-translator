"""
单位换算与符号规范化的测试用例（先于 xcore/units.py 写出）。

口径（Walter 2026-11-29）：沿用 PDF 的公制换算逻辑，所有非公制单位一律换成
公制；符号统一用大写 KG / MM / N。换算本身复用内核 convert_units，
内核缺的力单位（lbf / kgf → N）和符号大写在 Excel 侧补。
同日二次拍板：「只要是公制单位就行」——公制内部不折算，见 TestMetricOnlyPolicy。
"""

import unittest

from xcore import units


class TestConvert(unittest.TestCase):
    """英制 → 公制，符号大写。"""

    def test_imperial_length_and_mass(self):
        cases = {
            "25 lb": "11.34KG",
            "150 lb": "68.04KG",
            "8 oz": "0.227KG",
            '4-1/8"': "104.78MM",
            '3/4"': "19.05MM",
            "2 ft": "609.60MM",
            "9英尺": "2743.20MM",
        }
        for src, expect in cases.items():
            with self.subTest(src=src):
                result = units.convert(src)
                self.assertEqual(result.text, expect, src)
                self.assertEqual(result.kind, "converted", src)

    def test_existing_metric_symbols_are_uppercased(self):
        self.assertEqual(units.convert("45kg").text, "45KG")
        self.assertEqual(units.convert("1200×1000×810mm").text, "1200×1000×810MM")
        self.assertEqual(units.convert("45kg").kind, "symbols")
        # 米的 SI 符号是小写 m，大写 M 不是米，不改（见 docs/单位口径.md）
        self.assertEqual(units.convert("2.79 m").text, "2.79 m")
        self.assertEqual(units.convert("2.79 m").kind, "none")

    def test_force_units_to_newton(self):
        # 内核完全不认力单位，这两种必须在 Excel 侧补上
        self.assertEqual(units.convert("10 lbf").text, "44.48N")
        self.assertEqual(units.convert("10 lbf").kind, "converted")
        self.assertEqual(units.convert("1 kgf").text, "9.81N")

    def test_thread_codes_are_protected(self):
        # 内核有意保留 1/4"-20 这类标准件代号：换算过去国内买不到对应件
        for src in ('1/4"-20', 'NPT 1/2"-14'):
            with self.subTest(src=src):
                result = units.convert(src)
                self.assertEqual(result.text, src)
                self.assertEqual(result.kind, "none")

    def test_plain_text_is_untouched(self):
        for src in ("Low Barriers", "DESCRIPTION", "sales@example.com", "DES-FFW-40-C"):
            with self.subTest(src=src):
                result = units.convert(src)
                self.assertEqual(result.text, src)
                self.assertEqual(result.kind, "none")

    def test_idempotent(self):
        once = units.convert("25 lb").text
        self.assertEqual(units.convert(once).text, once)

    def test_no_double_conversion(self):
        # 已经是公制的数字不能被再乘一次换算率
        self.assertEqual(units.convert("11.34KG").text, "11.34KG")
        self.assertEqual(units.convert("104.78MM").kind, "none")


class TestHasImperial(unittest.TestCase):
    """中英混排格里的英制单位也要认出来，否则「全部换算」落空。"""

    def test_mixed_chinese(self):
        self.assertTrue(units.has_imperial("11.5 lbs/木托视情况分托"))
        self.assertTrue(units.has_imperial("6oz PE热饮杯"))
        self.assertTrue(units.has_imperial("10 lbf 拉力"))

    def test_metric_only(self):
        self.assertFalse(units.has_imperial("45kg"))
        self.assertFalse(units.has_imperial("1200×1000×810mm"))
        self.assertFalse(units.has_imperial("Low Barriers"))


class TestNormalizeTranslation(unittest.TestCase):
    """翻译结果（本地词典或云端 AI）回到本地后的制作：兜底换算 + 符号统一。"""

    def test_leftover_imperial_is_converted(self):
        # 模型可能没按提示词换算，出口必须再兜一次
        self.assertEqual(units.normalize_translation("重量 25 lb"), "重量 11.34KG")

    def test_lowercase_symbols_from_cloud(self):
        self.assertEqual(units.normalize_translation("重量 11.34kg"), "重量 11.34KG")
        self.assertEqual(units.normalize_translation("长度 104.78mm"), "长度 104.78MM")

    def test_empty_and_plain(self):
        self.assertEqual(units.normalize_translation(""), "")
        self.assertEqual(units.normalize_translation("低围栏"), "低围栏")


class TestMetricOnlyPolicy(unittest.TestCase):
    """
    Walter 2026-11-29 二次拍板：「只要是公制单位就行」。

    cm / m / g / kN 本来就是公制，不做内部折算（5cm 不写成 50MM），只统一
    符号大小写。这条用例锁住口径，防止以后有人把公制数值也一起改掉，
    导致交付件和原件对不上。
    """

    def test_metric_units_keep_their_number(self):
        cases = {
            "5cm": "5CM",
            "45.72cm": "45.72CM",
            "16.8kg": "16.8KG",
            "3g": "3G",
            "5 kN": "5 KN",
            "50m": "50m",          # 米在 SI 里是小写 m，不跟着大写
            "2.79 m": "2.79 m",
        }
        for src, expect in cases.items():
            with self.subTest(src=src):
                result = units.convert(src)
                self.assertEqual(result.text, expect, src)
                # 只允许「统一符号」或「没动」，绝不许判定成英制换算
                self.assertIn(result.kind, (units.SYMBOLS, units.NONE), src)

    def test_no_metric_internal_rescaling(self):
        # 关键回归点：公制数值绝不能因为单位换算被乘除
        self.assertNotIn("50MM", units.convert("5cm").text)
        self.assertNotIn("0.05", units.convert("5cm").text)
        self.assertNotIn("0.05KG", units.convert("50g").text)
        self.assertTrue(units.convert("5cm").text.startswith("5"))

    def test_non_metric_still_fully_converted(self):
        # 「只要是公制就行」不等于「放过英制」：非公制仍一律换成公制
        for src in ("25 lb", "8 oz", '4-1/8"', "10 lbf"):
            with self.subTest(src=src):
                result = units.convert(src)
                self.assertEqual(result.kind, units.CONVERTED, src)
                self.assertFalse(units.has_imperial(result.text), src)


if __name__ == "__main__":
    unittest.main()
