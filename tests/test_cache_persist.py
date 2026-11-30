# -*- coding: utf-8 -*-
"""翻译缓存落盘的用例。

守的是什么：脚本 / 批处理路径不调 save_cache，缓存就永远只活在内存里。
实测 data/cache.json 长期 0 条 —— 第一层缓存从没工作过，每跑一次全量重译，
同一句原文两次给两种译法（`+`/`and`、`Base plan view`/`Foot plan view`）。

这里不联网、不碰真实 data 目录：缓存路径指到临时文件。
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import translate as T


def bare_translator():
    """绕开 __init__ 造一个只带缓存状态的实例。

    不构造真的 Translator 是为了离线跑：__init__ 会读配置、读词典，
    那是集成测试的事，这里只验落盘链路。
    """
    tr = T.Translator.__new__(T.Translator)
    tr.cache = {}
    tr.doc_type = T.DOC_DRAWING
    tr._cache_dirty = 0
    tr._cache_saved_at = time.time()
    tr._cache_lock = threading.RLock()
    return tr


class CachePersistTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pt_cache_")
        self.path = os.path.join(self.tmp, "cache.json")
        self.patch = mock.patch.object(T, "CACHE_PATH", self.path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        for f in (self.path, self.path + ".tmp"):
            if os.path.exists(f):
                os.remove(f)
        os.rmdir(self.tmp)

    def test_save_then_load_roundtrip(self):
        """存进去的能读回来 —— 这是整条链路的基本要求。"""
        tr = bare_translator()
        tr._cache_put("zh>en::ø32*2mm圆管", "Ø32×2mm round tube")
        tr.save_cache()
        self.assertTrue(os.path.exists(self.path))

        again = bare_translator()
        again.cache = again._load_cache()
        self.assertEqual(again.cache.get("zh>en::ø32*2mm圆管"), "Ø32×2mm round tube")

    def test_auto_save_without_explicit_call(self):
        """不发话也自己存 —— 脚本路径就是没人发话的那种。

        把节流阈值临时改成 3，写 3 条就该落盘。
        """
        old = T.CACHE_SAVE_EVERY
        T.CACHE_SAVE_EVERY = 3
        try:
            tr = bare_translator()
            for i in range(3):
                tr._cache_put("zh>en::条目%d" % i, "item %d" % i)
        finally:
            T.CACHE_SAVE_EVERY = old
        self.assertTrue(os.path.exists(self.path), "攒够条数仍未落盘")
        again = bare_translator()
        self.assertEqual(len(again._load_cache()), 3)

    def test_done_flushes_small_batches(self):
        """translate_many 的出口必须把零星几条也存掉。

        只攒了 1 条、没到节流阈值，靠出口这一下写盘；否则这几条
        一旦进程退出就白翻了。
        """
        tr = bare_translator()
        tr._cache_put("zh>en::数量：", "QTY:")
        self.assertFalse(os.path.exists(self.path), "阈值没到却落盘了，前提不成立")

        out = tr._done(["QTY:"])
        self.assertEqual(out, ["QTY:"])
        self.assertTrue(os.path.exists(self.path), "出口没有落盘")

    def test_sig_mismatch_invalidates(self):
        """词典改过、指纹对不上时旧缓存整批作废 —— 原有行为不许被这次改动破坏。"""
        tr = bare_translator()
        tr._cache_put("zh>en::材料：", "MATERIAL:")
        tr.save_cache()
        with mock.patch.object(T.Translator, "_data_sig", lambda self: "deadbeefdeadbeef"):
            again = bare_translator()
            self.assertEqual(again._load_cache(), {})

    def test_temp_file_cleaned_up(self):
        """临时文件不该留在 data 目录里（写完就换成正式文件）。"""
        tr = bare_translator()
        tr._cache_put("zh>en::a", "b")
        tr.save_cache()
        self.assertFalse(os.path.exists(self.path + ".tmp"))


if __name__ == "__main__":
    unittest.main()
