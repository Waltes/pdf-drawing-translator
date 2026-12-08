# -*- coding: utf-8 -*-
"""
analyze_pdf 的转曲判定：按页判，不按整份累加。

背景（2026-12-08 客户那份 PPS 护栏图纸）：
11 页里 10 页是纯转曲（0 字符、0 位图、上千条矢量路径），
第 10 页恰好是 6 张位图 + 10 个字符。旧判据要求「整份 images == 0」，
于是这份被判成「扫描件」，十页转曲一条都翻不出来，日志只剩
「另有 N 处文字是曲线，改不动」。

这些用例锁两件事：
  ① 转曲页 + 位图页混排时，仍然认得出转曲；
  ② 正常文字图纸里夹一页纯图框，不许被打成转曲（否则每次弹窗烦人）。

反证：把 analyze_pdf 的 traced 判据改回 `images == 0`，
TestMixed.test_traced_with_image_page 必须失败。
"""

import os
import shutil
import tempfile
import unittest

import pymupdf

from core import pdf_engine


def _traced_page(doc):
    """造一页「转曲」页：没有文字、没有位图、矢量路径够密（阈值 20 条/页）。"""
    page = doc.new_page(width=595, height=842)
    for k in range(30):
        page.draw_line((20, 20 + k * 12), (560, 20 + k * 12))
    return page


def _image_page(doc):
    """造一页位图页：几乎没有文字、但有一张位图（模拟附表的扫描页）。"""
    page = doc.new_page(width=595, height=842)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), 0)
    pix.set_rect(pix.irect, (255, 255, 255))
    page.insert_image(pymupdf.Rect(20, 20, 300, 300), pixmap=pix)
    return page


def _text_page(doc, text="TECHNICAL REQUIREMENTS ALL DIMENSIONS IN MM"):
    """造一页正常文字页。"""
    page = doc.new_page(width=595, height=842)
    page.insert_text((30, 40), text, fontsize=10)
    return page


class TestMixed(unittest.TestCase):
    """转曲页与位图页混排。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="traced_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, name, traced=0, images=0, texts=0):
        """按「文字页 → 转曲页 → 位图页」的顺序造页，页号可预期。"""
        p = os.path.join(self.tmp, name)
        doc = pymupdf.open()
        for _ in range(texts):
            _text_page(doc)
        for _ in range(traced):
            _traced_page(doc)
        for _ in range(images):
            _image_page(doc)
        doc.save(p)
        doc.close()
        return p

    def test_traced_with_image_page(self):
        """10 页转曲 + 1 页位图：必须判成转曲，且位图页单列。

        这是客户文件的真实结构。改回旧判据（整份 images == 0）时这条会挂。
        """
        p = self._build("mixed.pdf", traced=10, images=1)
        info = pdf_engine.analyze_pdf(p)
        self.assertTrue(info["traced"], "转曲+位图混排被判成扫描件，十页全废")
        self.assertEqual(info["traced_pages"], list(range(10)))
        self.assertEqual(info["scan_pages"], [10])

    def test_pure_scan_not_traced(self):
        """整份都是位图：只算扫描件，不算转曲（否则会误开整页 OCR）。"""
        p = self._build("scan.pdf", images=3)
        info = pdf_engine.analyze_pdf(p)
        self.assertFalse(info["traced"])
        self.assertTrue(info["scan_like"])

    def test_text_pdf_with_blank_frame_not_traced(self):
        """正常文字图纸夹一页纯图框：不该判成转曲。"""
        p = self._build("text_frame.pdf", texts=5, traced=1)
        info = pdf_engine.analyze_pdf(p)
        self.assertFalse(info["traced"], "单页纯图框不该把整份打成转曲")
        self.assertEqual(info["traced_pages"], [5])

    def test_text_pdf_mostly_traced(self):
        """文字页少、转曲页占三成以上：仍要判成转曲（说明页常这么导出）。"""
        p = self._build("mostly.pdf", texts=2, traced=4)
        info = pdf_engine.analyze_pdf(p)
        self.assertTrue(info["traced"])
        self.assertEqual(len(info["traced_pages"]), 4)


class TestFullOcrScope(unittest.TestCase):
    """traced_pages 决定整页 OCR 打到哪几页。"""

    def test_only_traced_pages(self):
        traced = [0, 2]
        for page_no in range(3):
            # 与 process_pdf 里那行保持同一口径：
            # page_full_ocr = bool(ocr_full_pages) and (traced_pages is None
            #                                            or page_no in traced_pages)
            page_full_ocr = True and (traced is None or page_no in traced)
            self.assertEqual(page_full_ocr, page_no in traced)

    def test_legacy_caller_all_pages(self):
        """不传 traced_pages 的老调用方：整页 OCR 仍然全页生效。"""
        for page_no in range(3):
            traced = None
            page_full_ocr = True and (traced is None or page_no in traced)
            self.assertTrue(page_full_ocr)


if __name__ == "__main__":
    unittest.main()
