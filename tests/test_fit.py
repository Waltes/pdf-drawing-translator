"""
单元格「显示完整」处理的测试用例（先于 xcore/fit.py 写出）。

口径（Walter 2026-11-29 截图反馈）：译文太长放不下时，要在单元格内换行或
拉伸单元格，保证内容显示完整。第一版选「自动换行 + 给足行高」这条路：

- 不改列宽：改一列会牵动整列所有行和打印分页，破坏面比抬高一行大；
- 不插硬换行：那会改单元格内容，影响查找、公式引用和下拉选项匹配；
- 不依赖 Excel 自动撑高：合并单元格不会触发自动行高，本机也没有 Excel
  渲染环境可验证，所以行高由这里按折行数算出来写死。

测试全部用临时目录里现造的 xlsx，不碰客户文件、不联网。
"""

import os
import tempfile
import unittest

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font

from xcore import fit


class FitCase(unittest.TestCase):
    """公共夹具：造一个列宽固定、行高固定的小表。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlsx_fit_test_")
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "t.xlsx")
        self.wb = Workbook()
        self.ws = self.wb.active
        self.ws.title = "测试记录"
        self.ws.column_dimensions["B"].width = 20
        self.ws.column_dimensions["C"].width = 12

    def save_reload(self):
        self.wb.save(self.path)
        self.wb.close()
        wb = load_workbook(self.path)
        self.addCleanup(wb.close)
        return wb.active


class TestWidthAndLines(FitCase):
    """可用宽度与折行数的计算。"""

    def test_normal_column_uses_its_own_width(self):
        self.ws["B1"] = "Test Location"
        self.assertEqual(fit.available_width(self.ws, self.ws["B1"]), 20)

    def test_unset_column_uses_excel_default(self):
        # 没设 width 的列，Excel 默认约 8.43 个字符宽。
        self.ws["D1"] = "Test"
        self.assertAlmostEqual(fit.available_width(self.ws, self.ws["D1"]),
                               fit.DEFAULT_COL_WIDTH)

    def test_merged_cell_sums_all_spanned_columns(self):
        # 截图里那种跨列格：可用宽度是 B+C 两列之和，不是只看左上角那一列。
        self.ws.merge_cells("B2:C2")
        self.ws["B2"] = "Horizontal Pull Force Test"
        self.assertEqual(fit.available_width(self.ws, self.ws["B2"]), 32)

    def test_short_text_fits_long_text_does_not(self):
        self.ws["B1"] = "Test"
        w = fit.available_width(self.ws, self.ws["B1"])
        self.assertFalse(fit.needs_wrap("Date", w))
        self.assertTrue(fit.needs_wrap("Horizontal Pull Force Test", w))

    def test_chinese_counts_as_two_units(self):
        self.ws["B1"] = "测试"
        w = fit.available_width(self.ws, self.ws["B1"])
        # 中文按全角算 2，10 个汉字 = 20，正好顶到 20 宽也应判为放不下
        # （留了余量，宁可多折一行也不要裁字）。
        self.assertTrue(fit.needs_wrap("一二三四五六七八九十", w))
        self.assertFalse(fit.needs_wrap("日期", w))

    def test_lines_grow_with_text_length(self):
        self.assertEqual(fit.lines_needed("Date", 20), 1)
        self.assertGreaterEqual(fit.lines_needed("Horizontal Pull Force Test", 20), 2)
        self.assertGreaterEqual(
            fit.lines_needed("Horizontal Pull Force Test / Vertical Pull Force", 20), 3)

    def test_larger_font_means_fewer_chars_per_line(self):
        # 列宽是按默认 11 磅字体算的，16 磅字能放下的字符更少，
        # 折行数和所需行高都要跟着变大，否则大字号的表仍会裁字。
        text = "Horizontal Pull Force Test / Vertical Pull Force Test"
        self.assertGreater(fit.lines_needed(text, 20, 16),
                           fit.lines_needed(text, 20, 11))
        self.assertGreater(fit.usable_width(20, 11), fit.usable_width(20, 16))


class TestApply(FitCase):
    """真正写回：开换行、抬行高、不动其它。"""

    def setUp(self):
        super().setUp()
        # 截图等价场景：居中、固定行高 54、未开换行、右邻有内容。
        self.long = "Horizontal Pull Force Test"
        self.ws["B1"] = "位置"
        self.ws["B1"].alignment = Alignment(horizontal="center", vertical="center")
        self.ws.row_dimensions[1].height = 54
        self.ws["C1"] = "相邻内容"

    def test_opens_wrap_and_raises_fixed_row_height(self):
        before = self.ws.row_dimensions[1].height
        actions = fit.apply(self.ws, [(self.ws["B1"], self.long)])
        ws = self.save_reload()
        self.assertIn("B1", actions)
        self.assertTrue(ws["B1"].alignment.wrap_text)
        self.assertGreaterEqual(ws.row_dimensions[1].height, before)
        # 输出的行必须带 ht/customHeight，不能退回「靠 Excel 自己撑」。
        self.assertIsNotNone(ws.row_dimensions[1].height)

    def test_keeps_alignment_value_and_column_width(self):
        fit.apply(self.ws, [(self.ws["B1"], self.long)])
        ws = self.save_reload()
        self.assertEqual(ws["B1"].alignment.horizontal, "center")
        self.assertEqual(ws["B1"].alignment.vertical, "center")
        self.assertEqual(ws["B1"].value, "位置")       # 内容一个字没改
        self.assertEqual(ws.column_dimensions["B"].width, 20)
        self.assertEqual(ws["C1"].value, "相邻内容")

    def test_auto_row_height_gets_fixed_with_enough_height(self):
        # 原本没有固定行高的行，也要写死一个够用的高度：
        # 合并格不会触发 Excel 自动行高，不能赌 Excel 会撑。
        self.ws.row_dimensions[1].height = None
        fit.apply(self.ws, [(self.ws["B1"], self.long)])
        ws = self.save_reload()
        self.assertIsNotNone(ws.row_dimensions[1].height)
        self.assertGreater(ws.row_dimensions[1].height, 15)

    def test_merged_cell_uses_summed_width(self):
        self.ws.merge_cells("B2:C2")
        self.ws["B2"] = "位置"
        self.ws.row_dimensions[2].height = 20
        # B+C=32，"Horizontal Pull Force Test" 宽 26，放得下 → 不该动格式
        actions = fit.apply(self.ws, [(self.ws["B2"], self.long)])
        self.assertEqual(actions, {})
        ws = self.save_reload()
        self.assertFalse(bool(ws["B2"].alignment.wrap_text))

    def test_short_text_left_alone(self):
        actions = fit.apply(self.ws, [(self.ws["B1"], "Date")])
        self.assertEqual(actions, {})
        ws = self.save_reload()
        self.assertFalse(bool(ws["B1"].alignment.wrap_text))

    def test_disabled_keeps_layout_but_reports_risk(self):
        # 关掉开关时：一个字节的格式都不改，但仍要在清单里提醒复核。
        actions = fit.apply(self.ws, [(self.ws["B1"], self.long)], enabled=False)
        self.assertIn("B1", actions)
        ws = self.save_reload()
        self.assertFalse(bool(ws["B1"].alignment.wrap_text))
        self.assertEqual(ws.row_dimensions[1].height, 54)

    def test_several_cells_on_same_row_take_the_tallest(self):
        self.ws["C1"] = "位置"
        self.ws.row_dimensions[1].height = 20
        very_long = "Horizontal Pull Force Test / Vertical Pull Force / Tensile Test"
        actions = fit.apply(self.ws, [(self.ws["B1"], self.long),
                                      (self.ws["C1"], very_long)])
        self.assertIn("B1", actions)
        self.assertIn("C1", actions)
        ws = self.save_reload()
        self.assertTrue(ws["B1"].alignment.wrap_text)
        self.assertTrue(ws["C1"].alignment.wrap_text)
        self.assertGreater(ws.row_dimensions[1].height, 20)

    def test_big_font_gets_taller_row(self):
        # 同样长的译文，大字号要折更多行，行高必须给得更多。
        text = "Horizontal Pull Force Test / Vertical Pull Force Test"
        self.ws.row_dimensions[1].height = 20
        self.ws["B2"] = "位置"
        self.ws["B2"].font = Font(sz=16)
        self.ws.row_dimensions[2].height = 20
        fit.apply(self.ws, [(self.ws["B1"], text), (self.ws["B2"], text)])
        ws = self.save_reload()
        self.assertGreater(ws.row_dimensions[2].height, ws.row_dimensions[1].height)

    def test_row_height_is_capped(self):
        # Excel 行高上限 409.5pt，超长文本要截断到合法值，不能写出打不开的文件。
        huge = "Horizontal Pull Force Test " * 200
        fit.apply(self.ws, [(self.ws["B1"], huge)])
        ws = self.save_reload()
        self.assertLessEqual(ws.row_dimensions[1].height, fit.MAX_ROW_HEIGHT)


if __name__ == "__main__":
    unittest.main()
