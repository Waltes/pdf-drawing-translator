"""
预览渲染的离线用例。

界面那一层（Tk 画布、拖拽、滚轮）不在这里测 —— 那些只能靠真开窗口看。
这里管的是「后端给不给得出正确的图」：页数、尺寸、倍率、缓存、异常文件。
这几条错了，界面做得再对，用户看到的也是空白或者歪的。
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from core import preview


def _make_pdf(path, pages=2, w=842.0, h=595.0, text="Drawing Page"):
    """造一份横版多页 PDF。A3 横（842x595）对应图纸最常见的版面。"""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=w, height=h)
        page.insert_text((72, 72), "%s %d" % (text, i + 1), fontsize=18)
        # 加几条线，让这一页有点矢量内容，更接近真实图纸
        page.draw_line(pymupdf.Point(60, 120), pymupdf.Point(w - 60, 120))
        page.draw_rect(pymupdf.Rect(60, 140, w - 60, h - 60))
    doc.save(path)
    doc.close()
    return path


class TestPageRenderer(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pdfprev")
        cls.src = _make_pdf(os.path.join(cls.tmp, "a.pdf"), pages=3)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.r = preview.PageRenderer()

    def tearDown(self):
        self.r.close()

    def test_open_reports_page_count(self):
        self.assertEqual(self.r.open(self.src), 3)

    def test_page_size(self):
        self.r.open(self.src)
        w, h = self.r.page_size(0)
        self.assertAlmostEqual(w, 842.0, delta=1)
        self.assertAlmostEqual(h, 595.0, delta=1)

    def test_render_returns_image(self):
        self.r.open(self.src)
        img = self.r.render(0, 1.0)
        # 1.0 倍率 = PDF 原始尺寸，842x595 点
        self.assertEqual(img.mode, "RGB")
        self.assertAlmostEqual(img.size[0], 842, delta=2)
        self.assertAlmostEqual(img.size[1], 595, delta=2)

    def test_render_scales_with_zoom(self):
        self.r.open(self.src)
        small = self.r.render(0, 0.5)
        big = self.r.render(0, 2.0)
        self.assertAlmostEqual(big.size[0] / small.size[0], 4.0, delta=0.1)

    def test_cache_hit_returns_same_object(self):
        self.r.open(self.src)
        a = self.r.render(0, 1.0)
        b = self.r.render(0, 1.0)
        # 命中缓存必须返回同一个对象，否则每翻一次就多占一份内存
        self.assertIs(a, b)

    def test_cache_is_bounded(self):
        self.r.open(self.src)
        for z in (0.5, 0.7, 0.9, 1.1, 1.3):
            self.r.render(0, z)
            self.assertLessEqual(len(self.r._cache), preview.CACHE_PAGES)

    def test_max_side_clamped(self):
        self.r.open(self.src)
        img = self.r.render(0, 50.0)      # 明显超出上限的倍率
        self.assertLessEqual(max(img.size), preview.MAX_SIDE + 2)

    def test_out_of_range_page(self):
        self.r.open(self.src)
        with self.assertRaises(preview.PreviewError):
            self.r.render(99, 1.0)

    def test_missing_file(self):
        with self.assertRaises(preview.PreviewError):
            self.r.open(os.path.join(self.tmp, "nope.pdf"))

    def test_render_without_open(self):
        with self.assertRaises(preview.PreviewError):
            self.r.render(0, 1.0)

    def test_close_is_idempotent(self):
        self.r.open(self.src)
        self.r.close()
        self.r.close()          # 二次关闭不能抛

    def test_reopen_switches_file(self):
        other = _make_pdf(os.path.join(self.tmp, "b.pdf"), pages=1, w=595, h=842)
        self.r.open(self.src)
        self.assertEqual(self.r.page_count, 3)
        self.assertEqual(self.r.open(other), 1)
        self.assertEqual(self.r.page_count, 1)


class TestEncrypted(unittest.TestCase):
    """
    带打开密码的 PDF 必须当场报「有密码」，不能每次渲染都失败。

    差别在于用户能不能看懂：空白预览框什么都不说，用户会以为软件坏了。
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pdfenc")
        cls.src = os.path.join(cls.tmp, "enc.pdf")
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "secret")
        doc.save(cls.src, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 owner_pw="owner", user_pw="user")
        doc.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_encrypted_raises(self):
        r = preview.PageRenderer()
        try:
            with self.assertRaises(preview.PreviewError) as cm:
                r.open(self.src)
            self.assertIn("密码", str(cm.exception))
        finally:
            r.close()


class TestFitZoom(unittest.TestCase):

    def test_width_fit(self):
        # 842 宽的页面塞进 421 的视口 → 0.5
        by_w, by_page = preview.fit_zoom(842, 595, 421, 1000)
        self.assertAlmostEqual(by_w, 0.5, places=3)
        self.assertAlmostEqual(by_page, 0.5, places=3)

    def test_page_fit_limited_by_height(self):
        # 视口很矮：整页倍率要按高度算，不能按宽度
        by_w, by_page = preview.fit_zoom(842, 595, 421, 200)
        self.assertAlmostEqual(by_w, 0.5, places=3)
        self.assertAlmostEqual(by_page, 200.0 / 595, places=3)
        self.assertLess(by_page, by_w)

    def test_zero_guards(self):
        self.assertEqual(preview.fit_zoom(0, 595, 400), (1.0, 1.0))
        self.assertEqual(preview.fit_zoom(842, 595, 0), (1.0, 1.0))


if __name__ == "__main__":
    unittest.main()
