# -*- coding: utf-8 -*-
"""
成品出炉时，预览必须「载入但不抢画面」。

背景：2026-12-08 客户反馈「预览点不了译文」。原因是 _preview_out 在用户
动过预览之后直接 return，成品连登记都没做：
    「译文」按钮一直是灰的 → set_mode("dst") 第一句就返回 → 点了没反应，
    可底部还写着「译文已生成」。

修法是把「载入」和「切画面」拆开：锁定时照样 set_output(activate=False)，
只不切画面。这个用例直接调真实方法（不建窗口），给一个假的 self 记录调用，
回退成早先那种「直接 return」就会失败。
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import app as A
from excel_sheet import PDF_SHEET


class _FakePreview:
    def __init__(self):
        self.calls = []
        self._paths = {"src": None, "dst": None}
        self._btn_dst = SimpleNamespace(_enabled=False)

    def set_output(self, path, activate=True):
        self.calls.append((path, activate))
        self._paths["dst"] = path
        self._btn_dst._enabled = bool(path)

    def set_mode(self, mode):
        self.calls.append(("mode", mode))
        if mode == "dst" and not self._paths.get("dst"):
            return
        self.mode = mode


class _FakeLabel:
    def __init__(self):
        self.text = ""

    def config(self, text=""):
        self.text = text


def _fake_self(locked):
    return SimpleNamespace(
        preview=_FakePreview(),
        sheet=PDF_SHEET,
        _preview_locked=locked,
        _preview_path=None,
        lbl_foot=_FakeLabel(),
    )


class PreviewOutputTest(unittest.TestCase):

    def test_locked_still_loads_output(self):
        """用户在预览里翻过页 —— 成品照样载入，只是不切画面。"""
        fake = _fake_self(locked=True)
        A.App._preview_out(fake, "译文.pdf")
        self.assertEqual(fake.preview.calls, [("译文.pdf", False)])
        self.assertTrue(fake.preview._btn_dst._enabled)
        self.assertIn("译文已生成", fake.lbl_foot.text)

    def test_after_locked_user_can_switch_to_output(self):
        """接着点「译文」应当能切过去 —— 这是客户当初点不动的那一步。"""
        fake = _fake_self(locked=True)
        A.App._preview_out(fake, "译文.pdf")
        fake.preview.set_mode("dst")
        self.assertEqual(fake.preview.mode, "dst")

    def test_unlocked_switches_right_away(self):
        fake = _fake_self(locked=False)
        A.App._preview_out(fake, "译文.pdf")
        self.assertEqual(fake.preview.calls, [("译文.pdf", True)])
        self.assertEqual(fake._preview_path, "译文.pdf")

    def test_no_preview_does_nothing(self):
        fake = _fake_self(locked=False)
        fake.preview = None
        A.App._preview_out(fake, "译文.pdf")   # 不抛异常即可

    def test_excel_sheet_ignored(self):
        fake = _fake_self(locked=False)
        fake.sheet = "xlsx"
        A.App._preview_out(fake, "译文.pdf")
        self.assertEqual(fake.preview.calls, [])


if __name__ == "__main__":
    unittest.main()
