"""
英文译文大小写规则的离线测试。不联网、不建界面、不碰客户文件。

覆盖：表头行判定、表头全大写、内容常规句式、缩写/单位/型号保护、
小数点不当句号、混合大小写与英→中方向不受影响，以及引擎端到端接入。
"""

import os
import tempfile
import unittest

from openpyxl import Workbook, load_workbook

from xcore import casing, engine, guard


class Stub:
    """假翻译器：按原文映射成指定英文，其余加前缀，方便造全大写译文。"""

    def __init__(self, overrides=None):
        self.overrides = overrides or {}

    def translate_many(self, items, **kwargs):
        return [self.overrides.get(text, "【译】" + text) for text, _lang in items]


class TestHeaderRows(unittest.TestCase):
    def test_title_row_and_field_row_are_headers(self):
        """报价单常见：标题行 + 字段名行都算表头，出现数量的那行即正文。"""
        wb = Workbook()
        ws = wb.active
        ws["A1"] = "QUOTATION"
        ws["A2"] = "Description"
        ws["B2"] = "Qty"
        ws["C2"] = "Unit Price"
        ws["A3"] = "Steel bracket"
        ws["B3"] = 100
        self.assertEqual({1, 2}, casing.header_rows(ws))
        wb.close()

    def test_numeric_first_row_is_data_not_header(self):
        wb = Workbook()
        ws = wb.active
        ws["A1"] = "100"
        ws["A2"] = "Description"
        self.assertEqual(set(), casing.header_rows(ws))
        wb.close()

    def test_empty_sheet_has_no_headers(self):
        wb = Workbook()
        self.assertEqual(set(), casing.header_rows(wb.active))
        wb.close()

    def test_long_sentence_stops_header_area(self):
        wb = Workbook()
        ws = wb.active
        ws["A1"] = "This is a rather long descriptive sentence in a report"
        ws["A2"] = "Description"
        self.assertEqual(set(), casing.header_rows(ws))
        wb.close()


class TestNormalize(unittest.TestCase):
    def test_header_is_all_caps(self):
        self.assertEqual("DESCRIPTION",
                         casing.normalize("Description", header=True,
                                          direction=guard.ZH2EN))

    def test_all_caps_content_becomes_sentence_case(self):
        self.assertEqual("Stainless steel bracket",
                         casing.normalize("STAINLESS STEEL BRACKET",
                                          direction=guard.ZH2EN))

    def test_units_and_dimensions_keep_original_writing(self):
        self.assertEqual("Net weight 11.34KG",
                         casing.normalize("NET WEIGHT 11.34KG",
                                          direction=guard.ZH2EN))
        self.assertEqual("Post square tube 50X50X2.5MM",
                         casing.normalize("POST SQUARE TUBE 50X50X2.5MM",
                                          direction=guard.ZH2EN))

    def test_acronyms_and_standard_codes_keep_original_writing(self):
        self.assertEqual("Supply PVC-U pipe per ISO 9001",
                         casing.normalize("SUPPLY PVC-U PIPE PER ISO 9001",
                                          direction=guard.ZH2EN))

    def test_decimal_point_is_not_sentence_end(self):
        """11.34 里的小数点不能让后面的词被当成新句首重新大写。"""
        self.assertEqual("Weight 11.34KG net",
                         casing.normalize("WEIGHT 11.34KG NET",
                                          direction=guard.ZH2EN))

    def test_real_sentence_end_capitalizes_next_word(self):
        self.assertEqual("Bracket. Post square tube",
                         casing.normalize("BRACKET. POST SQUARE TUBE",
                                          direction=guard.ZH2EN))

    def test_mixed_case_translation_is_left_alone(self):
        """模型已给正常大小写时不插手，免得把专有名词改坏。"""
        original = "Walter's DeepSeek note"
        self.assertEqual(original, casing.normalize(original, direction=guard.ZH2EN))

    def test_en2zh_direction_is_untouched(self):
        original = "DESCRIPTION"
        self.assertEqual(original, casing.normalize(
            original, header=True, direction=guard.EN2ZH))


class TestEngineIntegration(unittest.TestCase):
    def test_header_and_content_get_different_casing(self):
        """端到端：表头全大写，正文行按常规句式，且只动译文。"""
        with tempfile.TemporaryDirectory(prefix="xlsx_casing_") as tmp:
            src = os.path.join(tmp, "明细.xlsx")
            wb = Workbook()
            ws = wb.active
            ws.title = "明细"
            ws["A1"] = "品名"          # 表头行
            ws["A2"] = "材质"          # 同行有数值，判为正文
            ws["B2"] = 100
            wb.save(src)
            wb.close()

            stub = Stub({"品名": "DESCRIPTION",
                         "材质": "STAINLESS STEEL BRACKET"})
            report = engine.translate_workbook(
                src, direction=guard.ZH2EN, translator=stub)
            out = load_workbook(report.output)
            self.assertEqual("DESCRIPTION", out.active["A1"].value)
            self.assertEqual("Stainless steel bracket", out.active["A2"].value)
            self.assertEqual(100, out.active["B2"].value)
            out.close()


if __name__ == "__main__":
    unittest.main()
