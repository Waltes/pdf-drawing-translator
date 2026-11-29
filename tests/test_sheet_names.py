"""
工作表标签名翻译的离线测试。不联网、不建界面、不碰客户文件。

覆盖：标签名真的被翻、公式里两种跨表引用写法同步改写、译名超长/非法字符/
重名的兜底、清单可追溯、反方向不额外调用翻译、以及不翻的格不受影响。
"""

import csv
import os
import tempfile
import unittest

from openpyxl import Workbook, load_workbook

from xcore import engine, guard


class Stub:
    """假翻译器，顺便记下每批送翻的条目，验证不会多调一次接口。"""

    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.calls = []

    def translate_many(self, items, **kwargs):
        self.calls.append(list(items))
        return [self.overrides.get(text, "【译】" + text) for text, _lang in items]


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class TestCleanSheetName(unittest.TestCase):
    def test_forbidden_characters_are_replaced(self):
        self.assertEqual(("A B C", ""),
                         engine._clean_sheet_name("A/B:C", "old", set()))

    def test_overlong_translation_is_refused(self):
        name, why = engine._clean_sheet_name("产" * 40, "old", set())
        self.assertIsNone(name)
        self.assertIn("31", why)

    def test_duplicate_name_gets_suffix(self):
        self.assertEqual(("Same_2", ""),
                         engine._clean_sheet_name("Same", "old", {"Same"}))

    def test_same_as_original_is_a_noop(self):
        self.assertEqual((None, ""),
                         engine._clean_sheet_name("Old", "Old", set()))


class TestSheetNameTranslation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlsx_sheetname_")
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "book.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "Products"
        ws["A1"] = "Description"
        detail = wb.create_sheet("Specs")
        # 跨表引用的两种写法：不含空格可裸写，含空格（或保险起见）加单引号
        detail["A1"] = "=Products!A1"
        detail["A2"] = "='Products'!A1"
        detail["A3"] = "=1+1"           # 不含跨表引用的公式，一个字都不该动
        wb.save(self.src)
        wb.close()

    def test_names_and_formula_refs_are_both_updated(self):
        stub = Stub({"Products": "产品表", "Specs": "规格表",
                     "Description": "品名"})
        report = engine.translate_workbook(
            self.src, direction=guard.EN2ZH, translator=stub)
        out = load_workbook(report.output)
        self.assertIn("产品表", out.sheetnames)
        self.assertIn("规格表", out.sheetnames)
        self.assertNotIn("Products", out.sheetnames)
        detail = out.worksheets[1]
        self.assertEqual("='产品表'!A1", detail["A1"].value)
        self.assertEqual("='产品表'!A1", detail["A2"].value)
        self.assertEqual("=1+1", detail["A3"].value)
        out.close()

        rows = read_csv(report.report_csv)
        hits = [r for r in rows if r["单元格"] == "工作表标签"]
        self.assertEqual(2, len(hits))
        self.assertTrue(all(r["处理结果"] == "已翻译" for r in hits))
        # 清单里记的是原名，方便对照原件
        self.assertEqual({"Products", "Specs"}, {r["工作表"] for r in hits})
        self.assertTrue(any("跨表引用" in note for note in report.notes))

    def test_overlong_translation_keeps_original_name(self):
        stub = Stub({"Products": "产" * 40, "Specs": "规格表",
                     "Description": "品名"})
        report = engine.translate_workbook(
            self.src, direction=guard.EN2ZH, translator=stub)
        out = load_workbook(report.output)
        self.assertIn("Products", out.sheetnames)
        out.close()
        rows = read_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "工作表标签"
               and r["原文"] == "Products"][0]
        self.assertIn("未改（译名超过 31 字符）", hit["处理结果"])

    def test_reverse_direction_does_not_translate_english_names(self):
        """中→英方向，英文标签名不该送翻，也不该多起一批接口调用。"""
        wb = load_workbook(self.src)
        wb["Products"]["B1"] = "品名"     # 保证单元格那批确实发生了
        wb.save(self.src)
        wb.close()
        stub = Stub({"品名": "NAME"})
        report = engine.translate_workbook(
            self.src, direction=guard.ZH2EN, translator=stub)
        out = load_workbook(report.output)
        self.assertEqual(["Products", "Specs"], out.sheetnames)
        out.close()
        self.assertEqual(1, len(stub.calls))
        self.assertFalse(any("工作表名称" in note for note in report.notes))


if __name__ == "__main__":
    unittest.main()
