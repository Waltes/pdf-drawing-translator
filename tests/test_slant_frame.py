# -*- coding: utf-8 -*-
"""
斜排标注不许写出图框。

背景：2026-11-30 客户指着一张输出说「斜着的部分就有出格了」。查下来真出格：
3.05 米护栏第 2 页那条 28.5° 的「032×2mm round tube」，墨迹顶端离图框线
只剩 0.3pt，字形框还越出页顶 1pt（打出来就是上半截被裁掉）。

根因不在排版算错，而在量界限的办法不对称：沿文字走向量得很细（逐点探到
碰线为止），垂直方向只按 ±0.42 字高取样 —— 取样带够不到字身上缘。方向一斜，
字尾就顶到框线上去了。修法是写完前按字身真实上下缘再判一次图框。

这个用例用真页面渲染判定，不碰 OCR、不调模型：写一遍、转成像素、看有没有
任何一个墨点在框线以上。抓的是「字到底有没有出格」，不是中间那几个数。
"""

import unittest

import numpy as np
import pymupdf

from core import image_text as IT
from core import pdf_engine as PE

FRAME = pymupdf.Rect(20.0, 20.0, 380.0, 280.0)


class _FakeSpace:
    """只给 _plan_slant 用到的那几样：图框、沿走向量界限、登记。"""

    def __init__(self, frame=FRAME, clear=400.0, ux=0.879, uy=-0.477):
        self.frame = pymupdf.Rect(frame)
        self._clear = clear
        self._ux, self._uy = ux, uy
        self.reserved = []

    def clear_along(self, p0, u, half_h, limit, keep=None):
        # 形状照实测那条来：往「开始那一端」几乎没地方（被引线挡着），
        # 往「字尾那一端」一路畅通 —— 于是整条只能往右上借，正好顶到框线。
        return 0.1 if (u[0] * self._ux + u[1] * self._uy) < 0 else self._clear

    def reserve(self, rect):
        self.reserved.append(pymupdf.Rect(rect))


def make_page():
    """一张带图框的白页，框线画在 FRAME 上（1pt 描边）。"""
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.draw_rect(FRAME, color=(0, 0, 0), width=1)
    return doc, page


def make_cand(angle=-28.5, text="032*2mm圆管"):
    """照着实测那条标注的尺寸造：OCR 框 70×34，字高 15，斜 28.5°。

    框顶离图框只有 6pt —— 实测那条是 21.8pt，但这里要的是「同样的毛病」，
    把距离压低一点，好让「不缩字号就一定出格」在合成页上确定发生。
    """
    rect = pymupdf.Rect(150.0, 26.0, 220.0, 60.0)
    return {
        "text": text,
        "rect": rect,
        "ink_box": pymupdf.Rect(rect),
        "quad": [pymupdf.Point(150, 54), pymupdf.Point(216, 26),
                 pymupdf.Point(220, 32), pymupdf.Point(154, 60)],
        "angle": angle,
        "ink_h": 15.0,
        "fg": (0.0, 0.0, 0.0),
        "bg": (255, 255, 255),
    }


PLAN_TEXT = "032×2mm round tube"


def plan_and_paint(clear=400.0):
    """排一条、写上去，返回 (page, size, doc)；排不下返回 None。"""
    doc, page = make_page()
    cand = make_cand()
    font = PE.font_for(PLAN_TEXT)
    untranslated = []
    plan = IT._plan_slant(cand, PLAN_TEXT, font, cand["rect"],
                          _FakeSpace(clear=clear), untranslated)
    if plan is None:
        doc.close()
        return None
    IT.paint_plans(page, [plan])
    return doc, page, plan[3]


def ink_above_frame(page, dpi=300):
    """框线以上有没有墨点 —— 只数框线真正占住的那一带以上。"""
    sc = dpi / 72.0
    pix = page.get_pixmap(dpi=dpi)
    arr = np.frombuffer(pix.samples, dtype=np.uint8)
    arr = arr.reshape(pix.height, pix.width, pix.n)[:, :, :3].astype(int)
    dark = arr.min(axis=2) < 200          # 白底上的黑字
    top = int((FRAME.y0 - 0.8) * sc)      # 0.8 = 半个线宽，框线自己的上沿之上
    return int(dark[:max(top, 0), :].sum()) if top > 0 else 0


class TestSlantStaysInFrame(unittest.TestCase):
    """斜排写出去以后，墨迹必须全在图框以内。"""

    def test_long_slanted_label_stays_inside_frame(self):
        got = plan_and_paint()
        self.assertIsNotNone(got, "这条标注应当排得下（框外有空白可借）")
        doc, page, size = got
        try:
            self.assertEqual(ink_above_frame(page), 0,
                             "字号 %.2f 时字越出图框（框线以上还有墨点）" % size)
        finally:
            doc.close()

    def test_guard_is_what_keeps_it_inside(self):
        """把护栏关掉，同一条就会出格 —— 证明上面的用例真能抓住回归。"""
        saved = IT.SLANT_EDGE_PAD
        IT.SLANT_EDGE_PAD = -400.0        # 图框往里收 -400 = 等于不判
        try:
            got = plan_and_paint()
            self.assertIsNotNone(got)
            doc, page, _size = got
            try:
                self.assertGreater(ink_above_frame(page), 0,
                                   "护栏关掉后本应出格，用例失去判别力")
            finally:
                doc.close()
        finally:
            IT.SLANT_EDGE_PAD = saved

    def test_shrinks_but_keeps_reading_size(self):
        """护栏只缩字号，不许把这条丢掉。

        这个合成框离图框只有 6pt，比真实图纸那条（21.8pt）挤得多，所以缩得
        更狠；真实件上是 12.46 → 11.95（缩 4%）。这里只守下限：不能缩到
        MIN_SIZE 以下，也不能变成「留原文」。
        """
        got = plan_and_paint()
        self.assertIsNotNone(got)
        doc, page, size = got
        try:
            self.assertGreaterEqual(size, PE.typography.MIN_SIZE - 1e-6)
            self.assertGreater(size, 4.0, "缩得过头，这条标注会看不清")
        finally:
            doc.close()


if __name__ == "__main__":
    unittest.main()
