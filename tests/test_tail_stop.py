# -*- coding: utf-8 -*-
"""段末句号剥离的用例。

为什么要守：中文标注末尾的句号在英文里没有对应物，送给模型只会多一个
标点；更糟的是它落在 OCR 框外时没人认领，原句号会留在译文底下
（客户截图里 GALV 下面那个空心圈）。
反面同样重要：小数、缩写里的点不能碰。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.image_text import clean_ocr_text as clean


class TailFullstopTest(unittest.TestCase):

    def test_strips_chinese_fullstop(self):
        """中文段末句号剥掉 —— 这是本次要修的。"""
        self.assertEqual(clean("热镀锌材料喷塑黑色。"), "热镀锌材料喷塑黑色")
        self.assertEqual(clean("数量：900个。"), "数量：900个")

    def test_strips_with_trailing_space(self):
        """句号后面带空格（OCR 常见）也要剥干净。"""
        self.assertEqual(clean("热镀锌材料喷塑黑色。  "), "热镀锌材料喷塑黑色")

    def test_keeps_halfwidth_dot(self):
        """半角点是小数点，绝不能剥。"""
        self.assertEqual(clean("1.5"), "1.5")
        self.assertEqual(clean("ø32*2.0mm圆管"), "ø32*2.0mm圆管")

    def test_keeps_inner_fullstop(self):
        """句子中间的句号不动，只动末尾那个。"""
        self.assertEqual(clean("第一段。第二段"), "第一段。第二段")

    def test_only_one_trailing(self):
        """连着两个句号只剥一个 —— 多剥会把「省略」的意思改掉。"""
        self.assertEqual(clean("待定。。"), "待定。")

    def test_lone_fullstop_becomes_empty(self):
        """整条只有一个句号：剥完为空，上层会当纯标点丢掉。"""
        self.assertEqual(clean("。"), "")


if __name__ == "__main__":
    unittest.main()
