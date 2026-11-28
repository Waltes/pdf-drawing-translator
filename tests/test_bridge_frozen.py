"""xcore/bridge.py 在 PyInstaller 冻结环境下的路径解析测试。

背景：源码运行时 bridge 靠磁盘上的 core/ 目录定位 PDF 翻译内核；但打包成
exe 后，core/ 已被收进 PYZ 字节码，磁盘上根本没有这个目录。若不区分两种
环境，表格页一做单位换算就会抛「找不到 core/ 目录」，而这个错误只会出现
在客户机器上，源码测试和离线测试都抓不到。
"""

import importlib
import os
import sys
import unittest
from unittest import mock

from xcore import bridge


class TestFrozenBridge(unittest.TestCase):
    def tearDown(self):
        # 重新载入，把模块级 _FROZEN 恢复成这台机器的真实状态，
        # 避免污染同进程里后面跑的其他测试。
        importlib.reload(bridge)

    def test_frozen_core_home_skips_disk_check(self):
        """冻结时即使环境变量指向不存在的目录，也不能报找不到内核。"""
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.dict(os.environ,
                             {"PDF_TRANSLATOR_HOME": "/definitely/not/here"}):
            mod = importlib.reload(bridge)
            self.assertTrue(mod._FROZEN)
            self.assertTrue(os.path.isabs(mod.core_home()))
            self.assertEqual(mod.core_home(), mod.add_core_to_path())

    def test_source_mode_still_rejects_bad_home(self):
        """源码运行时的严格校验不能被这次改动削弱。"""
        with mock.patch.dict(os.environ,
                             {"PDF_TRANSLATOR_HOME": "/definitely/not/here"}):
            mod = importlib.reload(bridge)
            self.assertFalse(mod._FROZEN)
            with self.assertRaises(RuntimeError):
                mod.core_home()


if __name__ == "__main__":
    unittest.main()
