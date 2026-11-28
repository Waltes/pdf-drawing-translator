"""
「不许翻」判定规则的测试用例。

按 README 开工顺序第 2 步：这份文件**先于** xcore/guard.py 写出，
规则见 docs/不翻判定规则.md。测试里的原文取自 3 份真实客户/业务文件里
实际出现过的形态（型号、公司名、公式、规格串、表头），不是凭空造的。
只测判定，不碰 openpyxl 工作簿、不调翻译接口。
"""

import unittest

from xcore import guard


class TestFormulaAndNonText(unittest.TestCase):
    """第 1~3 条：公式、非字符串、空白一律不翻。"""

    def test_formula_value_is_a_string(self):
        # 实测坑：openpyxl 加载后公式格的 value 是 '=D2*E2' 这样的字符串，
        # 只判 isinstance(value, str) 会把公式送进翻译器。必须看 data_type。
        v = guard.classify("=D2*E2", "f")
        self.assertFalse(v.should_translate)
        self.assertEqual(v.reason, guard.REASON_FORMULA)
        self.assertFalse(guard.classify("=SUM(A1:A9)", "f").should_translate)

    def test_numeric_date_bool_none(self):
        for value in (18.14, 0, True, False, None):
            with self.subTest(value=value):
                v = guard.classify(value, "n")
                self.assertFalse(v.should_translate)
                self.assertEqual(v.reason, guard.REASON_NON_TEXT)

    def test_blank(self):
        self.assertEqual(guard.classify("", "s").reason, guard.REASON_BLANK)
        self.assertEqual(guard.classify("   \t ", "s").reason, guard.REASON_BLANK)


class TestDirection(unittest.TestCase):
    """第 7 条：按方向决定「有没有源语言的字」。"""

    def test_en2zh_needs_english_words(self):
        self.assertTrue(guard.classify("Low Barriers", "s").should_translate)
        self.assertTrue(guard.classify("Fixed Leg Assembly", "s").should_translate)

    def test_en2zh_skips_chinese_and_mixed(self):
        # 客户自己写的中文备注、中英混排规格串，英→中方向不改写。
        for text in ("中文品名", "石家庄黛妮特贸易有限公司(91130102MA0FCMMB6C)",
                     "2.4m x 1.05m  光泽黑 看情况", "HS编码"):
            with self.subTest(text=text):
                self.assertEqual(guard.classify(text, "s").reason,
                                 guard.REASON_HAS_CHINESE)
        self.assertEqual(guard.classify("2026-11-19", "s").reason,
                         guard.REASON_NO_ENGLISH)
        # 纯数字串先被「无英文字母」拦下，不会走到数值/规格那条规则。
        for text in ("45", "18.14", "1,250.00"):
            with self.subTest(text=text):
                self.assertEqual(guard.classify(text, "s").reason,
                                 guard.REASON_NO_ENGLISH)

    def test_zh2en_needs_chinese(self):
        self.assertTrue(guard.classify("舞台斜坡", "s", direction="zh2en").should_translate)
        self.assertTrue(guard.classify("HS编码", "s", direction="zh2en").should_translate)
        self.assertEqual(guard.classify("Aluminum Stage", "s", direction="zh2en").reason,
                         guard.REASON_NO_CHINESE)


class TestIdentifiers(unittest.TestCase):
    """第 4~6 条：邮箱、网址、公司名（排在方向检查之前）。"""

    def test_email_and_account(self):
        for text in ("a@b.com", "sales@dynamic.com.cn", "李经理 alini66888@163.com"):
            with self.subTest(text=text):
                self.assertEqual(guard.classify(text, "s").reason, guard.REASON_EMAIL)

    def test_url(self):
        for text in ("https://example.com/spec", "http://example.com", "www.example.com"):
            with self.subTest(text=text):
                self.assertEqual(guard.classify(text, "s").reason, guard.REASON_URL)

    def test_company_names(self):
        # S3 报关单真实值；公司名翻坏了比不翻严重得多。
        for text in ("SHIJIAZHUANG DYNAMIC TRADING CO.,LTD",
                     "Dynamic Event Services, LLC", "ACME Holdings Inc."):
            with self.subTest(text=text):
                self.assertEqual(guard.classify(text, "s").reason, guard.REASON_COMPANY)


class TestNumbersAndModels(unittest.TestCase):
    """第 9~11 条：型号编号、缩写代号、数值规格。"""

    def test_numeric_specs(self):
        for text in ("5.3KG", "1200×1000×810mm", "2.4m x 1.05m", "45kg",
                     "M8×40", "25 lb", "1-1/2\" sq"):
            with self.subTest(text=text):
                v = guard.classify(text, "s")
                self.assertFalse(v.should_translate, text)
                self.assertEqual(v.reason, guard.REASON_NUMERIC_SPEC, text)

    def test_model_numbers(self):
        for text in ("DES-FFW-40-C", "PO-2026-001", "DY-YT914", "H-0623-A"):
            with self.subTest(text=text):
                v = guard.classify(text, "s")
                self.assertFalse(v.should_translate, text)
                self.assertEqual(v.reason, guard.REASON_MODEL, text)

    def test_short_uppercase_codes(self):
        for text in ("FOB", "CIF", "USD", "HS", "D01", "QTY", "MOQ"):
            with self.subTest(text=text):
                self.assertEqual(guard.classify(text, "s").reason, guard.REASON_CODE)


class TestTranslatable(unittest.TestCase):
    """第 12 条：剩下的必须真送翻，别把表头和品名误拦。"""

    def test_headers_and_product_names(self):
        for text in ("DESCRIPTION", "QUANTITY", "WALL BALL ARMS",
                     "Barriers: Low Made In China", "Tolerance", "Qty", "Min",
                     "Please check the surface before packing"):
            with self.subTest(text=text):
                v = guard.classify(text, "s")
                self.assertTrue(v.should_translate, text)
                self.assertEqual(v.reason, "", text)

    def test_pure_symbols_are_skipped(self):
        self.assertFalse(guard.classify("-", "s").should_translate)
        self.assertFalse(guard.classify("A", "s").should_translate)


if __name__ == "__main__":
    unittest.main()
