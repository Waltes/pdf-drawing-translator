"""
运行日志的离线用例。

只测不碰 GUI、不碰真实用户目录的部分：脱敏、环形缓冲、上下文、span 计时。
「日志文件真的落盘了」这类事情用探针脚本实测（见 _probe_runlog.py），
在单元测试里读真实 %APPDATA% 会把测试绑死在某一台机器上。
"""

import contextlib
import io
import logging
import logging.handlers
import os
import shutil
import sys
import tempfile
import time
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


class _BusyRolloverHandler(runlog._GuardedFileHandler):
    """把改名动作改成「必然失败」，模拟另一个实例正持有日志文件。

    为什么不真的开第二个进程去锁文件：Windows 上跨进程锁的行为受共享模式
    影响，测起来依赖环境；而失败点是确定的 —— `rotate()` 抛 WinError 32。
    在这里注入同一个异常，测的就是那条降级路径。
    """

    def rotate(self, source, dest):
        raise PermissionError(32, "另一个程序正在使用此文件", source)


class _NaiveRolloverHandler(logging.handlers.TimedRotatingFileHandler):
    """修复前的样子：不覆盖 doRollover，改名失败就丢日志。只用于反证。"""

    def rotate(self, source, dest):
        raise PermissionError(32, "另一个程序正在使用此文件", source)


class TestBusyFileRollover(unittest.TestCase):
    """
    日志文件被另一个实例占着时，轮转失败不能把整段日志吞掉。

    2026-12-09 实测踩到：机器上同时跑着旧版窗口，新版启动时正是跨天、
    handler 要把 run.log 改名成 run.log.2026-12-08，改名失败（WinError 32），
    之后每条日志都再失败一次 —— 那个会话的日志一条都没落盘，而窗口版没有
    stderr，客户看不到任何提示。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pdflogbusy")
        self.path = os.path.join(self.tmp, "run.log")
        self._old_broken = runlog._file_broken
        self._old_blocked = runlog._rollover_blocked
        runlog._file_broken = False
        runlog._rollover_blocked = False

    def tearDown(self):
        runlog._file_broken = self._old_broken
        runlog._rollover_blocked = self._old_blocked
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _emit_after_rollover_failure(self, handler):
        """把轮转时间设成过去 → emit 必然先走一次 doRollover。"""
        handler.setFormatter(logging.Formatter(runlog.FMT, runlog.DATEFMT))
        handler.rolloverAt = 0
        rec = logging.LogRecord("pdfdt", logging.INFO, __file__, 1,
                                "退一步就看不见的这行", None, None)
        handler.emit(rec)
        handler.flush()

    def _read(self):
        with open(self.path, "r", encoding="utf-8") as f:
            return f.read()

    def test_log_still_written_when_rename_fails(self):
        h = _BusyRolloverHandler(self.path, when="midnight", backupCount=3,
                                 encoding="utf-8", delay=False)
        self._emit_after_rollover_failure(h)
        try:
            self.assertIn("退一步就看不见的这行", self._read())
        finally:
            h.close()

    def test_no_traceback_on_stderr(self):
        """不能再往 stderr 喷 --- Logging error ---。窗口版没有 stderr。"""
        buf = io.StringIO()
        h = _BusyRolloverHandler(self.path, when="midnight", backupCount=3,
                                 encoding="utf-8", delay=False)
        try:
            with contextlib.redirect_stderr(buf):
                self._emit_after_rollover_failure(h)
        finally:
            h.close()
        self.assertEqual(buf.getvalue(), "")

    def test_broken_flag_and_hint(self):
        """轮转被占这件事要能被报告包带出来，不能悄悄少几行。"""
        h = _BusyRolloverHandler(self.path, when="midnight", backupCount=3,
                                 encoding="utf-8", delay=False)
        try:
            self.assertFalse(runlog._rollover_blocked)
            self._emit_after_rollover_failure(h)
            self.assertTrue(runlog._rollover_blocked)
            # 降级成功时日志是完整的，口径要说「未按天归档」而不是「不完整」
            self.assertIn("轮转", runlog.session_text())
        finally:
            h.close()

    def test_write_failure_marks_incomplete(self):
        """连追加都打不开才叫「不完整」：这时必须明说日志缺行。"""
        class _DeadHandler(runlog._GuardedFileHandler):
            def rotate(self, source, dest):
                raise PermissionError(32, "另一个程序正在使用此文件", source)

            def _open(self):
                raise PermissionError(13, "拒绝访问", self.baseFilename)

        # delay=True：构造时不就开文件（否则这次就死在构造里了），
        # 让失败发生在轮转之后的「重开」那一步 —— 那才是要测的位置
        h = _DeadHandler(self.path, when="midnight", backupCount=3,
                         encoding="utf-8", delay=True)
        try:
            self._emit_after_rollover_failure(h)
            self.assertTrue(runlog._file_broken)
            self.assertIn("不完整", runlog.session_text())
        finally:
            h.close()

    def test_rollover_time_moves_on(self):
        """失败后要把下次轮转时间往前推，否则每写一行都再试一次改名。"""
        h = _BusyRolloverHandler(self.path, when="midnight", backupCount=3,
                                 encoding="utf-8", delay=False)
        try:
            self._emit_after_rollover_failure(h)
            self.assertGreater(h.rolloverAt, int(time.time()) - 60)
        finally:
            h.close()

    def test_later_lines_still_written(self):
        """降级之后每一行都还能写，不是只有第一行侥幸成功。"""
        h = _BusyRolloverHandler(self.path, when="midnight", backupCount=3,
                                 encoding="utf-8", delay=False)
        try:
            h.setFormatter(logging.Formatter(runlog.FMT, runlog.DATEFMT))
            h.rolloverAt = 0
            for i in range(5):
                h.emit(logging.LogRecord("pdfdt", logging.INFO, __file__, 1,
                                         "第%d行" % i, None, None))
            h.flush()
            txt = self._read()
            for i in range(5):
                self.assertIn("第%d行" % i, txt)
        finally:
            h.close()

    def test_old_behaviour_really_loses_the_line(self):
        """
        反证：不覆盖 doRollover 就会丢这一行。

        没有这条，上面五个用例只是在证明「我们的代码能跑」，证明不了
        「原来的样子是坏的」。这里让父类实现去撞同一个失败，断言那行没了。
        """
        h = _NaiveRolloverHandler(self.path, when="midnight", backupCount=3,
                                  encoding="utf-8", delay=False)
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                self._emit_after_rollover_failure(h)
            self.assertNotIn("退一步就看不见的这行", self._read())
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
