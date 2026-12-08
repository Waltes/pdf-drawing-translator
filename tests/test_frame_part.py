# -*- coding: utf-8 -*-
"""
没有图框的页：不许把「零件」当图框。

背景：2026-12-08 客户截图，同一张图上「8.3公斤/块」译成 3.5pt，小到看不见。
查下来不是字号算法错，是 `_detect_frame` 把页面上最大的描边矩形当成了图框 ——
那是一张单件详图，最大的矩形就是白板本体，真正的图框根本不存在。于是框外的
标注全被判「越界」，`is_clear` 永远 False，字号一路缩到下限还照写。

这里用两页合成图把判定钉住：
  零件页  —— 框外还伸着尺寸线、框里只有一个图元   → 不算图框
  图框页  —— 框包住整张图、框外干净             → 算图框

再验一遍后果：同一块位于「零件框之外」的空白，
  直接建 PageSpace（旧行为）→ is_clear 判 False，写不进去；
  走 _make_space（修复后，仅定制版）→ 判 True，写得进去。
关掉修复这条就会失败，所以它不是摆设。
"""

import unittest
from unittest import mock

import pymupdf

from core import edition
from core import image_text as IT
from core import layout


def _blank_doc():
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    return doc, page


def _part_page():
    """模仿第 11 页：中间一个零件框，框外压着两条尺寸线。"""
    doc, page = _blank_doc()
    page.draw_rect(pymupdf.Rect(168.6, 99.5, 686.6, 495.2), color=(0, 0, 0),
                   width=0.8)
    # 长而细 = 尺寸线。放得离框远一点，别和后面要写的空白重叠
    page.draw_line(pymupdf.Point(200, 20), pymupdf.Point(700, 20),
                   color=(0, 0, 0), width=0.6)
    page.draw_line(pymupdf.Point(200, 575), pymupdf.Point(700, 575),
                   color=(0, 0, 0), width=0.6)
    return doc, page


def _frame_page():
    """正常图：外框贴边，框里塞满图形，框外干净。"""
    doc, page = _blank_doc()
    page.draw_rect(pymupdf.Rect(1.2, 2.2, 840.7, 593.2), color=(0, 0, 0),
                   width=1.0)
    for i in range(30):
        x = 40 + (i % 6) * 120
        y = 40 + (i // 6) * 100
        page.draw_rect(pymupdf.Rect(x, y, x + 60, y + 40), color=(0, 0, 0),
                       width=0.5)
    return doc, page


class FramePartTest(unittest.TestCase):

    def test_part_page_is_not_a_frame(self):
        doc, page = _part_page()
        frame = layout._detect_frame(page)
        self.assertAlmostEqual(frame.x0, 168.6, places=1)
        self.assertTrue(layout.frame_looks_like_part(page, frame))
        doc.close()

    def test_real_frame_is_a_frame(self):
        doc, page = _frame_page()
        frame = layout._detect_frame(page)
        self.assertFalse(layout.frame_looks_like_part(page, frame))
        doc.close()

    def test_lone_box_without_outside_lines_is_a_frame(self):
        """空图框：框外没线、框里也没东西 —— 仍算图框，别乱放宽。"""
        doc, page = _blank_doc()
        page.draw_rect(pymupdf.Rect(1.2, 2.2, 840.7, 593.2), color=(0, 0, 0),
                       width=1.0)
        frame = layout._detect_frame(page)
        self.assertFalse(layout.frame_looks_like_part(page, frame))
        doc.close()

    def test_strict_edition_widens_frame(self):
        """定制版：零件框 → 放宽到整页。"""
        doc, page = _part_page()
        probe = pymupdf.Rect(300, 40, 420, 60)      # 零件框之外的一块空白
        with mock.patch.object(edition, "strict_layout", return_value=True):
            space = IT._make_space(page)
        self.assertAlmostEqual(space.frame.x0, page.rect.x0, places=1)
        self.assertAlmostEqual(space.frame.y1, page.rect.y1, places=1)
        self.assertTrue(space.is_clear(probe))
        doc.close()

    def test_old_behaviour_rejects_that_spot(self):
        """反证：不修的话，同一块空白被判越界 —— 写不进去，字号只能一路缩。"""
        doc, page = _part_page()
        probe = pymupdf.Rect(300, 40, 420, 60)
        space = layout.PageSpace(page)              # 原始行为，不放宽
        self.assertFalse(space.is_clear(probe))
        doc.close()

    def test_standard_edition_untouched(self):
        """通用版 2026-12-08 定「不参与本次修改」：判定必须保持原样。"""
        doc, page = _part_page()
        with mock.patch.object(edition, "strict_layout", return_value=False):
            space = IT._make_space(page)
        self.assertAlmostEqual(space.frame.x0, 168.6, places=1)
        doc.close()


if __name__ == "__main__":
    unittest.main()
