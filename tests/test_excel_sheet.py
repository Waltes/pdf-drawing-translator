"""
Excel 工作表混入类的离线集成测试。

不启动 Tk、不联网、不读客户文件：翻译器用假对象，表格用临时目录现造。
覆盖三件事：方向映射、后台转换能出译文和清单、预检拒收时会停下来问用户。
"""

import os
import queue
import tempfile
import unittest
from unittest import mock

from openpyxl import Workbook, load_workbook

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
        """中英互译映射到引擎方向；其他语种组合明确返回空，不悄悄猜。"""
        self.assertEqual(guard.EN2ZH, Host("en", "zh")._sheet_direction())
        self.assertEqual(guard.ZH2EN, Host("zh", "en")._sheet_direction())
        self.assertIsNone(Host("auto", "en")._sheet_direction())
        self.assertIsNone(Host("zh", "ja")._sheet_direction())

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


if __name__ == "__main__":
    unittest.main()
