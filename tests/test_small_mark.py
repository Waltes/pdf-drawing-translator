# -*- coding: utf-8 -*-
"""
严格排版里「偏小」标记的语义用例。

背景（2026-12-09 客户那份 11 页图纸）：
    界面报「34 处译文放不下，字号被缩得很小，需要你手工核对」——
    34 是全部 64 条的一半以上，客户点开图发现多数地方只是折了行，
    字号和原文一样；真正小到读不出的只有个位数。
    原因是 _plan_strict 返回的第七项写的是 `len(lines) > 1`（折行标志），
    上层把它当成「偏小」报了。

    折行是客户明确授权的排版手段（「宽度不够允许加长，允许折行」），
    不是问题；把它算成问题是虚报，比漏报更消耗信任。

同时钉住第二个改动：缩字号的下限从固定 3.5pt 改成全局可读下限
（小字不少于 5.5pt，大字不少于原文四成）。第 1 页那条「QUANTITY:
1650 PIECES」就是 3.5pt 写出来的灰线，客户的截图原话是「几乎看不见了」。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from core import image_text as IT
from core import layout
from core import typography


def _space(w=842, h=595, wall_x=None, ink=12.0):
    """
    造一个带贴边图框的空白页，PageSpace 才好建占用图。

    wall_x：右侧立一块实心挡板。没有它，严格排版会一路往右延伸到图框边 ——
    整页空白，怎么排都放得下，测不出折行和缩字号。

    挡板必须是实心的：占用判据按面积占比算（CLEAR_TOL），
    一条 1pt 细线在某段矩形里的占比小到会被当成空白，
    实测 clear_width 根本探不到它。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=w, height=h)
    page.draw_rect(pymupdf.Rect(1, 1, w - 1, h - 1),
                   color=(0, 0, 0), width=1)
    if wall_x:
        page.draw_rect(pymupdf.Rect(wall_x, 30, wall_x + 20, h - 30),
                       color=None, fill=(0, 0, 0), width=0)
    return layout.PageSpace(page)


def _cand(rect, text="灰色部分", ink=12.0):
    return {"rect": rect, "text": text, "ink_h": ink}


class TestSmallMark(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.font = pymupdf.Font("helv")

    def plan(self, rect, out, ink=12.0, space=None):
        space = space or _space()
        c = _cand(rect, ink=ink)
        return IT._plan_strict(c, out, self.font, ink, pymupdf.Rect(rect),
                               space, None)

    def test_wrapped_line_is_not_small(self):
        """
        折行但字号没降 —— 不许报偏小。

        在右侧立一道墙，可用宽度只够放下一个词，整句必须折行。
        旧实现第七项返回 `len(lines) > 1`，这条会被误报成偏小。
        """
        out = "GRAY PARTS"
        base = typography.size_for_ink(self.font, out, 12.0)
        w_full = self.font.text_length(out, fontsize=base)
        stop = 100 + w_full * 0.72
        r = pymupdf.Rect(100, 100, stop - 2, 100 + base)
        p = self.plan(r, out, ink=12.0, space=_space(wall_x=stop))
        self.assertIsNotNone(p)
        size, lines, small = p[3], p[5], p[6]
        self.assertIsNotNone(lines, "这条应当折行")
        self.assertFalse(small, "折行不是偏小，第七项不该置真")
        # 折行是为了保住字号：缩幅超过两成就说明没保住
        self.assertGreater(size, base * 0.8)

    def test_single_line_is_not_small(self):
        r = pymupdf.Rect(100, 100, 500, 112)
        p = self.plan(r, "GRAY PARTS")
        self.assertIsNotNone(p)
        self.assertFalse(p[6])

    def test_really_small_is_marked(self):
        """
        字号确实降到原文八成以下 —— 必须报偏小。

        可用宽度只有几个 pt，整句折不开、也放不下，只能缩。
        """
        out = "GRAY PARTS AND PADS"
        r = pymupdf.Rect(100, 100, 108, 112)
        p = self.plan(r, out, ink=12.0, space=_space(wall_x=112))
        self.assertIsNotNone(p)
        base = typography.size_for_ink(self.font, out, 12.0)
        self.assertLess(p[3], base * typography.SMALL_MARK)
        self.assertTrue(p[6], "真缩小了必须留痕")

    def test_floor_is_readable_not_3_5(self):
        """
        兜底字号不得低于可读下限（12pt 原文 → 5.5pt），而不是老的 3.5pt。

        这条直接对应客户截图里那道灰线。把 MIN_SIZE 换回去就会失败。
        """
        out = "QUANTITY: 1650 PIECES"
        r = pymupdf.Rect(100, 100, 108, 112)
        p = self.plan(r, out, ink=12.0, space=_space(wall_x=112))
        self.assertIsNotNone(p)
        base = typography.size_for_ink(self.font, out, 12.0)
        floor = typography.readable_floor(base)
        self.assertGreaterEqual(p[3], floor - 0.01)
        self.assertGreaterEqual(p[3], typography.MIN_READABLE - 0.01)

    def test_center_fallback_size_matches_box(self):
        """
        居中标题的兜底：返回的字号和算框用的字号必须一致。

        改下限时这里曾经漏改一处 —— 框按 5.5pt 占位、字却返回 3.5pt，
        后面的条目被那块空位挡掉，页面上还留一条灰线。
        """
        out = "STACKING DIAGRAM"
        base = typography.size_for_ink(self.font, out, 28.0)
        r = pymupdf.Rect(300, 100, 340, 140)
        c = _cand(r, ink=28.0)
        c["align"] = "center"
        p = IT._plan_strict(c, out, self.font, 28.0,
                            pymupdf.Rect(r), _space(), None)
        self.assertIsNotNone(p)
        size, box = p[3], p[7]
        self.assertGreaterEqual(size, typography.readable_floor(base) - 0.01)
        # 框高必须就是按这个字号算出来的：多行会再叠行距，单行是 1.02 倍
        self.assertAlmostEqual(box.height,
                              size * (typography.INK_TOP + typography.DESCENDER),
                              delta=max(0.6, size * 0.15))


if __name__ == "__main__":
    unittest.main()
