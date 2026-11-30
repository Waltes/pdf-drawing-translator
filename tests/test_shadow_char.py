# -*- coding: utf-8 -*-
"""OCR 重影裁字的用例。

守的是什么：同一个汉字被前后两条各认一次时（「表面处理」的「表」被前一条
读成「美」），前一条必须把那个字吐出来，否则译文里会凭空多出别的东西
（实测 `900个，美` → `QTY: 900 pcs, US`，客户看到「US」）。

反面同样重要：正常紧排、真整条重复、西文相邻、上下两行，一条都不许裁。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from core.image_text import _drop_shadow_chars


def cand(text, x0, x1, y0=567.7, y1=586.0, ink_h=18.7, ink_box=None):
    """造一条候选：框、字高、墨迹框按实测那两条的来源给。"""
    r = pymupdf.Rect(x0, y0, x1, y1)
    return {"text": text, "rect": r, "ink_h": ink_h,
            "ink_box": pymupdf.Rect(ink_box) if ink_box else pymupdf.Rect(r),
            "angle": 0.0}


def source_pair():
    """照 3.05 米护栏第 2 页真实那两条：A 压进 B 6.67pt。"""
    a = cand("900个，美", 210.3, 273.7, 567.7, 586.0, 17.04,
             (210.3, 567.7, 273.7, 586.0))
    b = cand("表面处理:", 267.0, 338.3, 568.0, 586.3, 18.66,
             (267.0, 568.0, 338.3, 586.3))
    return a, b


class ShadowCharTest(unittest.TestCase):

    def test_drops_the_echo_char(self):
        """复现那条：末字「美」是「表」的重影，必须去掉。"""
        a, b = source_pair()
        out = _drop_shadow_chars([a, b])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["text"], "900个，")
        self.assertAlmostEqual(out[0]["rect"].x1, 267.0, places=2)

    def test_keeps_right_side_text(self):
        """右边那条是把整字读对的那条，一个字都不许动。"""
        a, b = source_pair()
        out = _drop_shadow_chars([a, b])
        self.assertEqual(out[1]["text"], "表面处理:")

    def test_normal_tight_pair_untouched(self):
        """正常紧排（不重叠或只贴边）不许碰。"""
        a = cand("材料：", 100.0, 140.0)
        b = cand("外方管", 142.0, 200.0)
        out = _drop_shadow_chars([a, b])
        self.assertEqual([c["text"] for c in out], ["材料：", "外方管"])

    def test_whole_block_duplicate_untouched(self):
        """重叠超过一个字：那是整条重复识别，不归这条规则管。"""
        a = cand("表面处理:", 240.0, 338.0)
        b = cand("表面处理:", 267.0, 338.3)
        out = _drop_shadow_chars([a, b])
        self.assertEqual([c["text"] for c in out], ["表面处理:", "表面处理:"])

    def test_latin_pair_untouched(self):
        """西文按词切框，不会出现半个字母被认成另一个字母。"""
        a = cand("MATERIAL:", 100.0, 160.0)
        b = cand("OUTER", 157.0, 200.0)
        out = _drop_shadow_chars([a, b])
        self.assertEqual([c["text"] for c in out], ["MATERIAL:", "OUTER"])

    def test_different_rows_untouched(self):
        """上下两行的框挨着不算重叠 —— 行距小于字高时很容易撞上。"""
        a = cand("方块支撑", 100.0, 180.0, 250.0, 267.3)
        b = cand("红色部分", 172.0, 240.0, 268.0, 285.0)
        out = _drop_shadow_chars([a, b])
        self.assertEqual([c["text"] for c in out], ["方块支撑", "红色部分"])

    def test_single_char_block_dropped(self):
        """左边只有一个字、且整条压在右边里 —— 整条都是重影，删掉。"""
        a = cand("美", 254.7, 273.7)
        b = cand("表面处理:", 267.0, 338.3)
        out = _drop_shadow_chars([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["text"], "表面处理:")

    def test_close_switch_restores_old_behaviour(self):
        """对照：把阈值收到不可能命中，就等于关掉这条修复 —— 应当原样返回。
        有这一条才能证明上面的用例真抓得住回归，而不是本来就没动。"""
        a, b = source_pair()
        out = _drop_shadow_chars([a, b], ov_em=(9.0, 9.0))
        self.assertEqual(out[0]["text"], "900个，美")


if __name__ == "__main__":
    unittest.main()
