# -*- coding: utf-8 -*-
"""
诊断包投递通道的离线用例。

为什么要有这一段：1.3.16 那次生成的诊断包躺在客户机器的 feedback 目录里，
配置里没有 upload_url，界面上也没有任何「发给我」的入口 —— 客户只能截图
发微信，等于没有反馈。现在收件人内置在发行配置里，通道有三种结局：
    mail    发信成功
    upload  旧的上传地址（仍在用的人保留）
    none    都没配 → 包留在本机，界面必须把路径说清楚

这里只测「配置判定」和「失败时的返回值」，不发真实邮件 ——
单元测试不该联网，也不该把测试邮件发进开发者邮箱。
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import edition
from core import feedback


def _dummy_zip():
    """造一个最小的 zip 文件，够 deliver 判断路径存在即可"""
    tmp = tempfile.mkdtemp(prefix="pdffbm")
    p = os.path.join(tmp, "report_test.zip")
    with open(p, "wb") as f:
        f.write(b"PK\x05\x06" + b"\x00" * 18)
    return p


class TestRecipient(unittest.TestCase):

    def test_builtin_recipient(self):
        """没配置时用发行版内置的收件人 —— 客户不该被问「发给谁」"""
        self.assertEqual(feedback.recipient({}), edition.feedback_to())
        self.assertTrue(feedback.recipient({}))

    def test_config_overrides(self):
        cfg = {"feedback": {"mail_to": "dev@example.com"}}
        self.assertEqual(feedback.recipient(cfg), "dev@example.com")

    def test_blank_falls_back(self):
        cfg = {"feedback": {"mail_to": "   "}}
        self.assertEqual(feedback.recipient(cfg), edition.feedback_to())


class TestMailReady(unittest.TestCase):

    def test_not_ready_without_account(self):
        """只有收件人、没有发信账号 —— 不能算能发"""
        self.assertFalse(feedback.mail_ready({}))

    def test_not_ready_with_half_config(self):
        cfg = {"feedback": {"smtp": {"host": "smtp.qq.com"}}}
        self.assertFalse(feedback.mail_ready(cfg))

    def test_ready_with_full_config(self):
        cfg = {"feedback": {"smtp": {"host": "smtp.qq.com", "user": "a@qq.com",
                                     "password": "x", "port": 465}}}
        self.assertTrue(feedback.mail_ready(cfg))


class TestDeliver(unittest.TestCase):

    def test_none_channel_keeps_local_copy(self):
        """没配通道：返回 none，但必须告诉用户包在哪，不能只说失败"""
        p = _dummy_zip()
        ok, note, ch = feedback.deliver(p, {"feedback": {}})
        self.assertFalse(ok)
        self.assertEqual(ch, "none")
        self.assertIn("已保存在", note)
        self.assertIn(os.path.basename(p), note)

    def test_send_mail_without_account(self):
        """半截配置不许抛异常，只能返回一句人话"""
        p = _dummy_zip()
        ok, note = feedback.send_mail(p, to="a@b.c", cfg={})
        self.assertFalse(ok)
        self.assertIn("发信账号", note)

    def test_send_mail_without_recipient(self):
        p = _dummy_zip()
        ok, note = feedback.send_mail(p, to="", cfg={"feedback": {}})
        self.assertFalse(ok)
        self.assertTrue(note)


if __name__ == "__main__":
    unittest.main()
