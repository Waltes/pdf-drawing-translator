# -*- coding: utf-8 -*-
"""
斜排（旋转）标注的版式用例。

背景：2026-11-29 在 BR-01 上查出三个问题，都跟「斜排」有关，
且都不联 AI —— 用真页面渲染就能判定，所以放在离线用例里守住：

1. 墨迹框算反了方向。写入用 morph=(origin, Matrix(angle))，
   按 Point*Matrix(angle) 反算四角却是镜像的 —— angle=-38 的字写在右下，
   算出来的框落在左上。复核拿着镜像框去回读，判「原位空白」，
   于是白白打回重译。
2. 可排长度只取了外包矩形的宽。38° 斜排的宽只有真实长度的八成，
   中文被多压了两成字号（BR-01 的 7.4pt 被压到 5.8pt）。
3. 全角字比英文窄字宽一倍，同一个起点上英文能「擦着过去」，
   中文直接糊在邻字上，需要沿尺寸线把起点往后挪一点。
"""

import unittest

import pymupdf

from core import pdf_engine as PE
from core import review

ORIGIN = pymupdf.Point(200.0, 300.0)


def rendered_bbox(angle, text="ABCDEFGH", size=20.0, origin=ORIGIN):
    """真写一遍再从页面读回外包框，作为「真值」。"""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=600)
    tw = pymupdf.TextWriter(page.rect)
    tw.append(origin, text, fontsize=size)
    tw.write_text(page, morph=(origin, pymupdf.Matrix(angle)))
    box = None
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln.get("spans", []):
                box = pymupdf.Rect(s["bbox"])
    doc.close()
    return box


class TestInkRectDirection(unittest.TestCase):
    """墨迹框必须跟真写出去的朝向一致（镜像已经害过复核一次）。"""

    def test_matches_rendered_box_at_every_angle(self):
        font = PE.font_for("ABCDEFGH")
        for ang in (-90, -38, -160, 0, 38, 90, 180):
            want = rendered_bbox(ang)
            got = PE._ink_rect(font, ["ABCDEFGH"], 20.0, ORIGIN, ang)
            self.assertIsNotNone(got, "angle=%s 算不出墨迹框" % ang)
            for a, b in zip((want.x0, want.y0, want.x1, want.y1),
                            (got.x0, got.y0, got.x1, got.y1)):
                self.assertAlmostEqual(a, b, delta=0.6,
                                       msg="angle=%s 墨迹框与实际不符" % ang)

    def test_quad_corners_follow_baseline(self):
        """基线两端点之间必须是「沿书写方向前进」，不能是镜像方向。"""
        font = PE.font_for("ABCDEFGH")
        pts = PE._ink_quad(font, ["ABCDEFGH"], 20.0, ORIGIN, -38)
        # pts[0] → pts[1] 是沿基线的推进：右下斜，x 与 y 都增大
        self.assertGreater(pts[1].x, pts[0].x)
        self.assertGreater(pts[1].y, pts[0].y)
        # 推进量应接近字串长度（斜边），而不是外包矩形的宽
        run = ((pts[1].x - pts[0].x) ** 2 + (pts[1].y - pts[0].y) ** 2) ** 0.5
        self.assertGreater(run, 0.9 * font.text_length("ABCDEFGH", fontsize=20))


class TestRunLength(unittest.TestCase):
    """可排长度：横排取宽、竖排取高、斜排按方向反解。"""

    rect = pymupdf.Rect(293.8, 220.3, 408.5, 312.9)   # BR-01 那条 38° 标注

    def test_horizontal_uses_width(self):
        self.assertAlmostEqual(PE._run_length(pymupdf.Rect(10, 10, 110, 30), 0, 7),
                               100.0, delta=0.01)

    def test_vertical_uses_height(self):
        self.assertAlmostEqual(PE._run_length(pymupdf.Rect(10, 10, 30, 110), 90, 7),
                               100.0, delta=0.01)

    def test_diagonal_recovers_real_length(self):
        # 真实长度约 140（外包宽 114.7 是它的八成），不能再按宽算
        got = PE._run_length(self.rect, -38, 7.4)
        self.assertGreater(got, 130.0)
        self.assertLess(got, 150.0)

    def test_upside_down_text_still_uses_width(self):
        # 180° 是「倒着写的横排」，伸展方向仍是横向
        self.assertAlmostEqual(PE._run_length(pymupdf.Rect(10, 10, 110, 30), 180, 7),
                               100.0, delta=0.01)


class TestPolyHits(unittest.TestCase):
    """凸四边形与矩形是否真相交（分离轴）。"""

    def test_overlap_and_clear(self):
        font = PE.font_for("ABCDEFGH")
        pts = PE._ink_quad(font, ["ABCDEFGH"], 20.0, ORIGIN, 0)
        self.assertTrue(PE._poly_hits_rect(pts, pymupdf.Rect(230, 280, 280, 300)))
        self.assertFalse(PE._poly_hits_rect(pts, pymupdf.Rect(230, 400, 280, 430)))

    def test_tolerance_swallows_touching(self):
        font = PE.font_for("ABCDEFGH")
        pts = PE._ink_quad(font, ["ABCDEFGH"], 20.0, ORIGIN, 0)
        top = min(p.y for p in pts)
        # 从上方探进来 0.2pt：字框本来就比字形大一圈，不算压字
        self.assertFalse(PE._poly_hits_rect(
            pts, pymupdf.Rect(230, top - 10, 280, top + 0.2), tol=0.4))
        # 探进来 2pt 就算真压上了
        self.assertTrue(PE._poly_hits_rect(
            pts, pymupdf.Rect(230, top - 10, 280, top + 2), tol=0.4))


class TestRotatedShift(unittest.TestCase):
    """斜排起点压到邻字时，沿尺寸线后移起笔。"""

    def _group(self, text="转轴间距 2743.20mm（管长 2743.20mm）"):
        g = PE.TextGroup()
        g.text = text
        g.size = 7.4
        g.angle = -38.0
        g.dir = (0.79, 0.62)
        g.origin = pymupdf.Point(295.07, 226.31)
        g.rect = pymupdf.Rect(293.81, 220.32, 408.48, 312.87)
        g.color = 0
        return g

    def test_shifts_away_from_label_above(self):
        g = self._group()
        font = PE.font_for(g.text)
        label = pymupdf.Rect(286.9, 218.4, 385.9, 228.1)   # 「位于加长件底轨上」
        shift = PE._rotated_shift(g, g.text, g.size, font, [label, g.rect])
        self.assertIsNotNone(shift, "起点正压在邻字上却没挪")
        dx, dy = shift
        self.assertGreater(dx, 0)      # 沿方向往后（右下）
        self.assertGreater(dy, 0)
        new_pt = pymupdf.Point(g.origin.x + dx, g.origin.y + dy)
        pts = PE._ink_quad(font, [g.text], g.size, new_pt, g.angle)
        self.assertFalse(PE._poly_hits_rect(pts, label), "挪完还是压着")

    def test_does_not_move_when_clear(self):
        g = self._group()
        font = PE.font_for(g.text)
        far = pymupdf.Rect(600, 600, 700, 700)
        self.assertIsNone(PE._rotated_shift(g, g.text, g.size, font, [far, g.rect]))

    def test_horizontal_text_never_shifts(self):
        g = self._group()
        g.angle = 0.0
        font = PE.font_for(g.text)
        label = pymupdf.Rect(286.9, 218.4, 385.9, 228.1)
        self.assertIsNone(PE._rotated_shift(g, g.text, g.size, font, [label]))


class TestReviewNorm(unittest.TestCase):
    """复核比对要抹平间隔号的写法差异（· 抽回来常变成 ∙）。"""

    def test_dot_variants_are_equal(self):
        self.assertEqual(review._norm("46°·锁紧环"),
                         review._norm("46° ∙ 锁紧环"))
        self.assertEqual(review._norm("前·外侧"), review._norm("前 ∙ 外侧"))

    def test_other_text_still_differs(self):
        self.assertNotEqual(review._norm("46°锁紧环"), review._norm("46°锁紧"))


class TestVerticalBleed(unittest.TestCase):
    """
    竖排尺寸标注：框短、上下空着时，允许沿着尺寸线写长一点。

    不借的话 `96" fence (72" + 24")` 永远停在「框太窄，保留原文」——
    毫米图上留一行英文英寸，车间照着单位栏的 mm 读 96，比不译更危险。
    """

    TEXT = "围栏 2438.40mm（1828.80mm + 609.60mm）"
    PAGE = pymupdf.Rect(0, 0, 792, 612)

    def _group(self):
        g = PE.TextGroup()
        g.text = '96" fence (72" + 24")'
        g.size = 7.4
        g.angle = 90.0
        g.dir = (0, -1)
        g.origin = pymupdf.Point(184.0, 319.8)
        g.rect = pymupdf.Rect(179.6, 226.4, 189.2, 319.8)
        return g

    def test_bleeds_into_free_space_above(self):
        plan = PE.plan_group(self._group(), self.TEXT, [], None,
                             page_rect=self.PAGE)
        self.assertTrue(plan["fits"], "上方一片空白却说写不下")
        self.assertGreater(plan.get("bleed") or 0, 0)
        self.assertGreaterEqual(plan["size"], 5.0)

    def test_wall_above_blocks_bleed(self):
        wall = pymupdf.Rect(170, 200, 205, 216)      # 正上方紧挨着一块字
        plan = PE.plan_group(self._group(), self.TEXT, [wall], None,
                             page_rect=self.PAGE)
        self.assertFalse(plan["fits"], "上面压着字还往外写")

    def test_page_edge_blocks_bleed(self):
        # 页面顶端就在上方几磅处：没有地方写，只能保留原文
        page = pymupdf.Rect(0, 210, 792, 612)
        plan = PE.plan_group(self._group(), self.TEXT, [], None, page_rect=page)
        self.assertFalse(plan["fits"])


if __name__ == "__main__":
    unittest.main()
