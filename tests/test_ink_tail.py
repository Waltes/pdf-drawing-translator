# -*- coding: utf-8 -*-
"""
行末标点必须一起涂掉。

背景：2026-11-30 客户截图指着译文说「GALV 下面好像有个符号」。查下来是原句号：
3.05 米护栏第 2 页 `热镀锌材料喷塑黑色。` 的句号落在 OCR 框右边界外 1.0pt。
它没有出现在 26 条识别结果里（所以没有任何一条会去涂它），墨迹又在框外
（量不到），于是原句号留在页面上，正压在新写的译文底下。

修法是 _ink_tail：从框内墨迹的左右沿往外探，紧贴着的矮墨块并进遮盖范围。
这个用例造几块白纸黑块，分别验证「该并的并进来、不该并的一个都不许并」——
后一半更重要：并错了就是把图纸上的竖线、剖线一起涂掉。

不碰 OCR、不调模型，纯像素判定。
"""

import unittest

import numpy as np
import pymupdf

from core import image_text as IT

ZOOM = 4


def render(page):
    """整页转成 RGB 像素数组，和主流程 _measure_ink_h 吃的格式一致。"""
    pix = page.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM))
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        pix.height, pix.width, pix.n)
    if pix.n >= 3:
        return arr[:, :, :3].astype(int)
    return np.repeat(arr[:, :, :1], 3, axis=2).astype(int)


# 一"行字"：20×14 的黑块，相当于 14pt 的一行标注
GLYPH = pymupdf.Rect(50.0, 50.0, 70.0, 64.0)
# OCR 框：比墨迹宽 2pt，和真实情况一样（框带留白，但盖不住框外的标点）
BOX = pymupdf.Rect(49.0, 49.0, 72.0, 65.0)
CLIP = pymupdf.Rect(0.0, 0.0, 200.0, 120.0)


def make_page(*shapes):
    """白页 + 一行字 + 若干附加墨块。shapes 里给的是 pymupdf.Rect。"""
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=120)
    page.draw_rect(GLYPH, color=None, fill=(0, 0, 0))
    for r in shapes:
        page.draw_rect(r, color=None, fill=(0, 0, 0))
    return doc, page


def measure(page):
    rgb = render(page)
    return IT._measure_ink_h(rgb, CLIP, BOX, ZOOM)


class TailTest(unittest.TestCase):
    """探尾的四条边界。"""

    def test_period_outside_box_gets_caught(self):
        """紧贴框外的小句号（3×4pt，间隙 3pt）要并进遮盖范围。"""
        doc, page = make_page(pymupdf.Rect(73.0, 58.0, 76.0, 62.0))
        try:
            _h, ink = measure(page)
            self.assertIsNotNone(ink)
            self.assertGreaterEqual(ink.x1, 76.0,
                                    "句号没被并进来，页面上会留一个圆点压着译文")
        finally:
            doc.close()

    def test_far_away_blob_ignored(self):
        """隔了 15pt 的墨块不是这一行的标点，不许拉进来。"""
        doc, page = make_page(pymupdf.Rect(85.0, 58.0, 88.0, 62.0))
        try:
            _h, ink = measure(page)
            self.assertIsNotNone(ink)
            self.assertLess(ink.x1, 80.0, "把远处的墨块也并进来了，会多擦一块")
        finally:
            doc.close()

    def test_vertical_line_ignored(self):
        """紧贴框边的竖线（和字一样高）不是标点 —— 并进来就是切图线。"""
        doc, page = make_page(pymupdf.Rect(73.0, 50.0, 74.0, 64.0))
        try:
            _h, ink = measure(page)
            self.assertIsNotNone(ink)
            self.assertLess(ink.x1, 74.0, "竖线被当成标点涂掉了")
        finally:
            doc.close()

    def test_long_bar_ignored(self):
        """紧贴框边的横线（比标点宽得多）也不许并。"""
        doc, page = make_page(pymupdf.Rect(73.0, 57.0, 95.0, 58.0))
        try:
            _h, ink = measure(page)
            self.assertIsNotNone(ink)
            self.assertLess(ink.x1, 74.0, "横线被并进来了，会顺着线一直涂")
        finally:
            doc.close()

    def test_leader_line_head_ignored(self):
        """引线的头（短横 + 往下一竖）不是标点 —— 并进来会切出一个缺口。"""
        doc, page = make_page(pymupdf.Rect(73.0, 57.0, 76.0, 58.0))
        try:
            # 从那个横头往下画一段线，模拟引线
            page.draw_line(pymupdf.Point(74.0, 58.0), pymupdf.Point(74.0, 80.0),
                           color=(0, 0, 0), width=1.0)
            _h, ink = measure(page)
            self.assertIsNotNone(ink)
            self.assertLess(ink.x1, 74.0, "引线头被当成句号并进遮盖范围了")
        finally:
            doc.close()

    def test_close_switch_restores_old_behaviour(self):
        """关掉探尾要能退回原样 —— 批量回归靠这个开关取基线。"""
        doc, page = make_page(pymupdf.Rect(73.0, 58.0, 76.0, 62.0))
        keep = IT.INK_TAIL_REACH
        IT.INK_TAIL_REACH = 0.0
        try:
            _h, ink = measure(page)
            self.assertIsNotNone(ink)
            self.assertLess(ink.x1, 74.0, "开关没生效，基线取不准")
        finally:
            IT.INK_TAIL_REACH = keep
            doc.close()


if __name__ == "__main__":
    unittest.main()
