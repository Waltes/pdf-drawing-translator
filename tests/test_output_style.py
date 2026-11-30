"""
译文字体 / 左对齐 / 显示完整（2026-12-01 口径）回归测试。

离线：不联网、不启动界面，用假翻译器直接跑引擎。
覆盖三条硬约束：
1. 字体只改 name，粗体、字号、颜色必须保住；
2. 左对齐只作用于写回过的译文格，数字、公式等未翻译格一律不碰；
3. 放宽「必须比原件宽」的前置过滤后，译文更窄但同样放不下的格也要换行。
"""

import os
import tempfile
import unittest

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font

from xcore import engine, fit, guard


class StubTranslator:
    """按前缀造译文，长短可控；不碰任何网络。"""

    def __init__(self, mapping=None):
        self.mapping = mapping or {}

    def translate_many(self, items):
        return [self.mapping.get(text, "译:" + text) for text, _lang in items]


class OutputStyleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "源表.xlsx")
        self.out = os.path.join(self.tmp.name, "输出.xlsx")
        self.report = os.path.join(self.tmp.name, "清单.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, direction=guard.ZH2EN, **kwargs):
        return engine.translate_workbook(
            self.src, out_path=self.out, report_path=self.report,
            direction=direction, translator=StubTranslator(), **kwargs)

    def _make(self, *, text="名称", font=None, alignment=None, width=None):
        wb = Workbook()
        ws = wb.active
        ws["A1"] = text
        ws["B1"] = 123                       # 数字格：不翻、不该被改版式
        ws["B1"].alignment = Alignment(horizontal="right")
        if font:
            ws["A1"].font = font
        if alignment:
            ws["A1"].alignment = alignment
        if width:
            ws.column_dimensions["A"].width = width
        wb.save(self.src)
        wb.close()

    def test_zh2en_uses_english_font_and_keeps_other_font_attrs(self):
        """中文→英文用 font_en；粗体、字号、红色必须原样保留。"""
        original = Font(name="宋体", bold=True, sz=14, color="FFFF0000")
        self._make(text="名称", font=original)
        rep = self._run(font_en="Arial", font_zh="微软雅黑")

        ws = load_workbook(rep.output).active
        got = ws["A1"].font
        self.assertEqual("Arial", got.name)
        self.assertTrue(got.bold)
        self.assertEqual(14, got.sz)
        self.assertIn("FFFF0000", got.color.rgb)

    def test_en2zh_uses_chinese_font(self):
        """英文→中文用 font_zh，不会错拿英文那个字体。"""
        self._make(text="Description")
        rep = self._run(direction=guard.EN2ZH,
                        font_en="Arial", font_zh="微软雅黑")

        ws = load_workbook(rep.output).active
        self.assertEqual("微软雅黑", ws["A1"].font.name)

    def test_no_font_keeps_original_family(self):
        """两个字体都留空 = 保留原件字体，一个字节都不改。"""
        self._make(text="名称", font=Font(name="宋体", sz=12))
        rep = self._run()

        ws = load_workbook(rep.output).active
        self.assertEqual("宋体", ws["A1"].font.name)
        self.assertEqual(12, ws["A1"].font.sz)

    def test_written_cell_left_aligned_untouched_cells_keep_alignment(self):
        """写回格左对齐；数字格仍是右对齐，全表对齐没被一刀切。"""
        self._make(text="名称", alignment=Alignment(horizontal="center"))
        rep = self._run()

        ws = load_workbook(rep.output).active
        self.assertEqual("left", ws["A1"].alignment.horizontal)
        self.assertEqual("right", ws["B1"].alignment.horizontal)

    def test_shrink_to_fit_is_cleared_so_wrap_can_work(self):
        """shrinkToFit 会让 Excel 缩字号而不换行，必须清掉。"""
        self._make(text="名称", alignment=Alignment(horizontal="center",
                                                    shrink_to_fit=True))
        rep = self._run()

        ws = load_workbook(rep.output).active
        self.assertFalse(ws["A1"].alignment.shrink_to_fit)
        self.assertEqual("left", ws["A1"].alignment.horizontal)

    def test_align_left_can_be_turned_off(self):
        """align_left=False 时保留原件水平对齐，供调用方按客户口径关掉。"""
        self._make(text="名称", alignment=Alignment(horizontal="center"))
        rep = self._run(align_left=False)

        ws = load_workbook(rep.output).active
        self.assertEqual("center", ws["A1"].alignment.horizontal)

    def test_no_fit_changes_no_format_at_all(self):
        """--no-fit 是「保持原件版式」总开关：字体、对齐、换行都不动。"""
        self._make(text="名称", font=Font(name="宋体"),
                   alignment=Alignment(horizontal="center"))
        rep = self._run(font_en="Arial", fit_display=False)

        ws = load_workbook(rep.output).active
        self.assertEqual("宋体", ws["A1"].font.name)
        self.assertEqual("center", ws["A1"].alignment.horizontal)
        self.assertFalse(ws["A1"].alignment.wrap_text)

    def test_shorter_translation_still_wraps_when_column_is_narrow(self):
        """旧口径要求「译文比原件宽」；新口径只要放不下就得换行。

        列宽 2，原文 12 字符，译文 4 字符 —— 比原文窄，但仍塞不进。
        """
        self._make(text="很长的中文原名", width=2)
        # 用混合大小写短译文，避开 casing 对「整条全大写」的改写
        rep = engine.translate_workbook(
            self.src, out_path=self.out, report_path=self.report,
            direction=guard.ZH2EN,
            translator=StubTranslator({"很长的中文原名": "Abc"}))

        ws = load_workbook(rep.output).active
        self.assertEqual("Abc", ws["A1"].value)
        self.assertTrue(ws["A1"].alignment.wrap_text)

    def test_font_change_tightens_width_estimate(self):
        """换了字体族，可用宽度估算必须更保守，否则行高给不够。"""
        plain = fit.usable_width(20, 11, fit.FIT_MARGIN, 1.0)
        tight = fit.usable_width(20, 11, fit.FIT_MARGIN,
                                 fit.FONT_WIDTH_SAFETY)
        self.assertLess(tight, plain)
        self.assertEqual(0.88, fit.FONT_WIDTH_SAFETY)
        self.assertTrue(fit.needs_wrap("A" * 12, 10, 11,
                                       fit.FONT_WIDTH_SAFETY))


if __name__ == "__main__":
    unittest.main()
