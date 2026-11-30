"""
Excel 工作表混入类的离线集成测试。

不启动 Tk、不联网、不读客户文件：翻译器用假对象，表格用临时目录现造。
覆盖三件事：方向映射、后台转换能出译文和清单、预检拒收时会停下来问用户。
"""

import inspect
import os
import queue
import tempfile
import unittest
from unittest import mock

from openpyxl import Workbook, load_workbook

from core import i18n
from excel_sheet import ExcelSheetMixin, XLS_SHEET
from xcore import engine, guard


class StubTranslator:
    """假翻译器：给每条原文加个前缀，顺便记下方向同步调用。"""

    def __init__(self):
        self.calls = []

    def set_direction(self, **kw):
        self.calls.append(kw)

    def translate_many(self, items):
        return ["译:" + text for text, _lang in items]


class Host(ExcelSheetMixin):
    """只提供 worker 要用到的属性，不建任何界面控件。"""

    def __init__(self, src="en", dst="zh", ask_answer=False):
        self.msg_q = queue.Queue()
        self.translator = StubTranslator()
        self.sel_src = mock.Mock(get=mock.Mock(return_value=src))
        self.sel_dst = mock.Mock(get=mock.Mock(return_value=dst))
        self.out_dir = ""
        self.cfg = {}
        self.sheet = XLS_SHEET
        self._ask_answer = ask_answer
        self.asked = []

    def _ask_main(self, title, question, timeout=300):
        self.asked.append((title, question))
        return self._ask_answer

    def _messages(self):
        out = []
        while True:
            try:
                out.append(self.msg_q.get_nowait())
            except queue.Empty:
                return out


class SheetMixinTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "询价信息.xlsx")
        wb = Workbook()
        ws = wb.active
        ws["A1"] = "Description"
        ws["B1"] = "25 lb"
        wb.save(self.path)

    def test_direction_mapping(self):
        """中英互译直接映射；自动识别按目标语言反推；小语种明确不支持。

        自动识别→中文是 PDF 页的默认设置，方向两表共用。这里必须能映射出
        引擎方向，否则用户切到 Excel 页按下开始转换会毫无反应。
        """
        self.assertEqual(guard.EN2ZH, Host("en", "zh")._sheet_direction())
        self.assertEqual(guard.ZH2EN, Host("zh", "en")._sheet_direction())
        self.assertEqual(guard.EN2ZH, Host("auto", "zh")._sheet_direction())
        self.assertEqual(guard.ZH2EN, Host("auto", "en")._sheet_direction())
        with mock.patch.object(i18n, "auto_target", return_value="zh"):
            self.assertEqual(guard.EN2ZH, Host("auto", "auto")._sheet_direction())
        self.assertIsNone(Host("zh", "ja")._sheet_direction())
        self.assertIsNone(Host("ja", "zh")._sheet_direction())

    def test_worker_produces_output_and_report(self):
        """一份表格跑完：译文、清单、完成消息都要有，方向同步不能清缓存。"""
        h = Host()
        h._xlsx_worker([self.path], guard.EN2ZH)
        msgs = h._messages()

        done = [payload for kind, payload in msgs if kind == "done"]
        self.assertEqual(1, len(done))
        self.assertEqual("__xlsx__", done[0][0])
        self.assertEqual(1, done[0][1])          # 成功份数
        self.assertEqual(1, done[0][2])          # 总份数
        self.assertTrue(os.path.isfile(done[0][4]))   # 复核清单

        out = load_workbook(os.path.join(self.tmp.name, "【中文】询价信息.xlsx"))
        ws = out.active
        self.assertEqual("译:Description", ws["A1"].value)
        self.assertIn("KG", str(ws["B1"].value))   # 非公制在本地换成公制
        out.close()

        # 关键：不带 doc_type，否则内核会清空 PDF 页攒下的翻译缓存
        self.assertTrue(h.translator.calls)
        self.assertNotIn("doc_type", h.translator.calls[0])
        self.assertEqual("metric", h.translator.calls[0].get("units"))
        self.assertFalse(h.translator.calls[0].get("save"))

    def test_worker_applies_fixed_font_without_config(self):
        """2026-12-01 口径：不读 config，译文格直接落固定字体（英→中=宋体）。"""
        h = Host()
        h._xlsx_worker([self.path], guard.EN2ZH)
        out = load_workbook(os.path.join(self.tmp.name, "【中文】询价信息.xlsx"))
        self.assertEqual(engine.DEFAULT_FONT_ZH, out.active["A1"].font.name)
        out.close()

    def test_auto_source_resolves_in_real_translator(self):
        """真实内核在「自动识别→中文」下会按英文格去翻，不是空跑。

        工作表把方向映射成 EN2ZH 后，送给 translate_many 的 hint 是 "en"；
        内核 src_lang="auto" 时信这个 hint，才真的产出中文译文。
        """
        from core.translate import Translator
        tr = Translator.__new__(Translator)
        tr.src_lang, tr.dst_lang = "auto", "zh"
        self.assertEqual(("en", "zh"), tr._resolve("en"))
        self.assertIsNone(tr._resolve("zh")[1])   # 已是中文的格不送翻

    def _start_host(self, src, dst):
        """给 _start_xlsx 用的假界面：按钮、日志换成 Mock，不建 Tk 控件。"""
        h = Host(src, dst)
        h.busy = False
        h.files = [self.path]
        h._say = mock.Mock()
        h.btn = mock.Mock()
        h.log = mock.Mock()
        return h

    def test_start_xlsx_unsupported_direction_warns(self):
        """小语种方向：弹窗提示，后台线程不启动，按钮状态不变。"""
        h = self._start_host("zh", "ja")
        with mock.patch("excel_sheet._warn_user") as warn, \
                mock.patch("excel_sheet.threading.Thread") as thread:
            h._start_xlsx()
        self.assertTrue(warn.called)
        self.assertFalse(thread.called)
        self.assertFalse(h.busy)
        h._say.assert_called()

    def test_start_xlsx_default_auto_direction_runs(self):
        """截图里的默认设置（自动识别→中文）必须真的起线程并带上语言快照。"""
        h = self._start_host("auto", "zh")
        with mock.patch("excel_sheet.threading.Thread") as thread:
            h._start_xlsx()
        self.assertTrue(thread.called)
        args = thread.call_args.kwargs["args"]
        self.assertEqual(guard.EN2ZH, args[1])
        self.assertEqual(("auto", "zh"), args[2:4])
        # 字体固定后不再往后台传字体配置快照，只剩 文件/方向/源语言/目标语言
        self.assertEqual(4, len(args))
        self.assertTrue(h.busy)
        # 推断结果要写进日志，不能闷头按猜出来的方向跑
        self.assertTrue(any("英文→中文" in str(c) for c in h._say.call_args_list))

    def test_worker_start_failure_is_logged(self):
        """批次还没开始逐份处理就异常：日志里要有原因，不能静默结束。"""
        h = Host()
        h.translator.set_direction = mock.Mock(side_effect=RuntimeError("方向同步失败"))
        h._xlsx_worker([self.path], guard.EN2ZH, "en", "zh")
        msgs = h._messages()
        self.assertTrue([p for k, p in msgs if k == "log" and p[1] == "err"])
        self.assertTrue([p for k, p in msgs if k == "done"])
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp.name, "【中文】询价信息.xlsx")))

    def test_rejected_file_stops_when_user_declines(self):
        """预检命中未验证部件：用户点否就停，不产出文件，但完成消息照发。"""
        h = Host(ask_answer=False)
        with mock.patch.object(engine, "translate_workbook",
                               side_effect=engine.RejectedFile("含原生图表")):
            h._xlsx_worker([self.path], guard.EN2ZH)
        msgs = h._messages()
        done = [payload for kind, payload in msgs if kind == "done"]
        self.assertEqual(0, done[0][1])
        self.assertEqual(1, len(h.asked))
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp.name, "【中文】询价信息.xlsx")))


class FixedFontUiTest(unittest.TestCase):
    """2026-12-01 口径的静态门禁：字体不可选，且只改表格译文格。

    不启动 Tk（无图形环境下建不了窗口），直接扫源码确认下拉、配置读写
    都已移除，同时确认界面字体 / PDF 图纸译文那条路径一行没被误删。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _src(self, name):
        with open(os.path.join(self.ROOT, name), encoding="utf-8") as f:
            return f.read()

    def test_engine_defaults_are_fixed(self):
        """引擎缺省值就是宋体 / Arial，调用方不传也生效。"""
        sig = inspect.signature(engine.translate_workbook)
        self.assertEqual("宋体", sig.parameters["font_zh"].default)
        self.assertEqual("Arial", sig.parameters["font_en"].default)
        self.assertEqual("宋体", engine.DEFAULT_FONT_ZH)
        self.assertEqual("Arial", engine.DEFAULT_FONT_EN)

    def test_settings_page_has_no_font_dropdown(self):
        """设置页的「表格译文字体」整段已删；界面字体那段仍在。"""
        app = self._src("app.py")
        for gone in ("var_font_zh", "var_font_en", "sel_font_zh",
                     "_output_font_families", "self.xlsx_font =",
                     'cfg["xlsx_font"] =', 'T("表格译文字体")'):
            self.assertNotIn(gone, app, "设置页仍残留字体选择：%s" % gone)
        self.assertIn("def _font_families(self)", app)
        self.assertIn("clean_font(", app)

    def test_worker_does_not_read_font_config(self):
        """后台不再读 config 的字体，直接用引擎常量。"""
        src = self._src("excel_sheet.py")
        self.assertNotIn("xlsx_font", src)
        self.assertNotIn("load_config", src)
        self.assertIn("engine.DEFAULT_FONT_ZH", src)
        self.assertIn("engine.DEFAULT_FONT_EN", src)

    def test_retired_i18n_keys_are_gone(self):
        """下拉撤掉后，对应的英文词条也不该留在词表里。"""
        from core.i18n_en import EN
        for key in ("表格译文字体", "只作用于 Excel 译文", "译文字体",
                    "保留原件字体"):
            self.assertNotIn(key, EN)


if __name__ == "__main__":
    unittest.main()
