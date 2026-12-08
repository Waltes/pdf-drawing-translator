"""
运行日志的离线用例。

只测不碰 GUI、不碰真实用户目录的部分：脱敏、环形缓冲、上下文、span 计时。
「日志文件真的落盘了」这类事情用探针脚本实测（见 _probe_runlog.py），
在单元测试里读真实 %APPDATA% 会把测试绑死在某一台机器上。
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import paths
from core import runlog


class TestScrub(unittest.TestCase):
    """密钥脱敏。这一条错了，就是把客户的计费额度公开了。"""

    def test_openai_style_key(self):
        s = runlog.scrub("api key = sk-abcdefghijklmnop1234")
        self.assertNotIn("sk-abcdefghijklmnop1234", s)
        self.assertIn("***", s)

    def test_api_key_field(self):
        s = runlog.scrub('{"api_key": "AbCdEf12345678"}')
        self.assertNotIn("AbCdEf12345678", s)

    def test_bearer_token(self):
        s = runlog.scrub("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9xxxx")
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9xxxx", s)

    def test_long_bare_token(self):
        # 中转站常见形态：直接一串 32 位以上的字母数字当 key
        token = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7r8"
        s = runlog.scrub("key=" + token)
        self.assertNotIn(token, s)

    def test_normal_text_untouched(self):
        # 不能把正常内容也打掉：型号、尺寸、文件名都得留着
        s = runlog.scrub("Weld ø32×2×125mm QTY:900 Surface treatment: GALV")
        self.assertEqual(s, "Weld ø32×2×125mm QTY:900 Surface treatment: GALV")

    def test_none_and_empty(self):
        self.assertEqual(runlog.scrub(""), "")
        self.assertEqual(runlog.scrub(None), None)


class TestMemoryBuffer(unittest.TestCase):
    """内存缓冲要能存能取，且是「最近 N 条」而不是「最早 N 条」。"""

    def test_recent_returns_string(self):
        txt = runlog.recent(50)
        self.assertIsInstance(txt, str)

    def test_memory_is_bounded(self):
        self.assertEqual(runlog._memory.maxlen, runlog.MEMORY_LINES)

    def test_append_and_tail(self):
        runlog._memory.append("第一条")
        runlog._memory.append("最后一条")
        out = runlog.recent(2)
        self.assertIn("最后一条", out)


class TestTaskContext(unittest.TestCase):
    """任务上下文：报错包靠它还原客户当时在干什么。"""

    def tearDown(self):
        runlog.clear_task()

    def test_note_and_clear(self):
        runlog.clear_task()
        runlog.note_task(文件="A.pdf", 页数=11)
        self.assertEqual(runlog.SESSION["task"]["文件"], "A.pdf")
        # 第二次只覆盖给进来的键，不能把第一次的清掉
        runlog.note_task(页数=22)
        self.assertEqual(runlog.SESSION["task"]["文件"], "A.pdf")
        self.assertEqual(runlog.SESSION["task"]["页数"], 22)
        runlog.clear_task()
        self.assertEqual(runlog.SESSION["task"], {})

    def test_session_text_contains_task(self):
        runlog.clear_task()
        runlog.note_task(当前文件="护栏.pdf")
        txt = runlog.session_text()
        self.assertIn("当前文件", txt)
        self.assertIn("护栏.pdf", txt)


class TestSpan(unittest.TestCase):
    """span 只记录，不吞异常 —— 吞了会让上层以为一切正常。"""

    def test_normal_exit_does_not_raise(self):
        with runlog.span("测试段", n=1):
            pass

    def test_exception_propagates(self):
        with self.assertRaises(ValueError):
            with runlog.span("会失败的段"):
                raise ValueError("boom")


class TestSetupWritesFile(unittest.TestCase):
    """
    setup 之后日志真的要落到那个目录里。

    这一条是整套功能的地基：如果 handler 没装好，界面照常跑、日志一行没有，
    等到客户反馈时才发现，那时候现场早没了。
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pdflog")
        cls._old_log_dir = paths.LOG_DIR
        cls._old_ready = runlog._ready
        paths.LOG_DIR = os.path.join(cls.tmp, "logs")
        runlog._ready = False
        # 清掉可能已经挂上的 handler，否则文件写到旧目录去
        runlog.logger.handlers = [h for h in runlog.logger.handlers
                                  if not isinstance(
                                      h, (runlog._MemoryHandler,
                                          runlog._GuardedFileHandler))]
        runlog.setup(version="9.9.9", edition="测试版")
        runlog.info("落盘探测 marker-abc-123")

    @classmethod
    def tearDownClass(cls):
        paths.LOG_DIR = cls._old_log_dir
        runlog._ready = cls._old_ready
        try:
            shutil.rmtree(cls.tmp, ignore_errors=True)
        except Exception:
            pass

    def test_file_created(self):
        p = os.path.join(self.tmp, "logs", "run.log")
        self.assertTrue(os.path.isfile(p), "日志文件没有生成")

    def test_content_present(self):
        p = os.path.join(self.tmp, "logs", "run.log")
        with open(p, "r", encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("marker-abc-123", txt)
        self.assertIn("9.9.9", txt)

    def test_version_in_session(self):
        self.assertEqual(runlog.SESSION["version"], "9.9.9")

    def test_memory_also_has_it(self):
        self.assertIn("marker-abc-123", runlog.recent())


if __name__ == "__main__":
    unittest.main()
