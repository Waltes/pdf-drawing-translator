"""
engine.py 的端到端测试用例（先于实现写出）。

全部用临时目录里现造的 xlsx + 假翻译器，不联 AI 接口、不要 API key、
不碰客户原始文件。重点验证三件事：
1. 只改该改的格，公式/数字/型号/邮箱/中文/样式一个都不动；
2. 翻译内核按约定「失败返回空串」时，原文必须原样留住并进清单；
3. 保真实测里定的三条补救口径（公式重算标志、局部格式提示、超宽风险提示）落地。
"""

import copy
import csv
import os
import re
import tempfile
import unittest
import zipfile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment

from xcore import bridge, engine, guard


class StubTranslator:
    """
    假翻译器。接口照抄内核 Translator.translate_many：
    收 [(文本, 源语言), ...]，返回等长译文列表；失败时返回空串而不是原文
    （内核 translate_many 的真实行为，engine 必须能兜住）。
    """

    def __init__(self, prefix="【译】", fail_texts=(), overrides=None):
        self.prefix = prefix
        self.fail_texts = set(fail_texts)
        self.overrides = overrides or {}
        self.calls = []

    def translate_many(self, items, **kwargs):
        self.calls.append(list(items))
        out = []
        for text, _lang in items:
            if text in self.fail_texts:
                out.append("")                       # 模拟接口失败
            else:
                out.append(self.overrides.get(text, self.prefix + text))
        return out


def make_book(path):
    """造一份覆盖各种格形态的小 xlsx，顺便设置需要保真的版式属性。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "询价单"
    ws["A1"] = "Description"           # 该翻：表头
    ws["A2"] = "Low Barriers"          # 该翻：品名
    ws["A3"] = "=A2*2"                 # 公式：value 是字符串，靠 data_type 拦
    ws["A4"] = 42                      # 数字
    ws["A5"] = "DES-FFW-40-C"          # 型号
    ws["A6"] = "sales@example.com"     # 邮箱
    ws["A7"] = "中文备注"               # 中文（en2zh 不翻）
    ws["A8"] = "   "                   # 空白
    ws["A9"] = "FOB"                   # 缩写
    ws["A10"] = "Fixed Leg Assembly"   # 该翻
    ws["B1"] = "Qty"
    ws["B1"].number_format = "0.00"
    ws.merge_cells("C1:D1")
    ws["C1"] = "Merged header"
    ws.column_dimensions["A"].width = 23.89
    ws.row_dimensions[2].height = 30
    ws["A2"].alignment = Alignment(wrap_text=True)
    wb.save(path)
    return path


def read_report_csv(path):
    """用 utf-8-sig 读清单，返回 dict 行列表。"""
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class TestTranslateWorkbook(unittest.TestCase):
    """主流程：只改该改的格。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlsx_engine_test_")
        self.addCleanup(self.tmp.cleanup)
        self.src = make_book(os.path.join(self.tmp.name, "询价单.xlsx"))
        self.out = os.path.join(self.tmp.name, "【中文】询价单.xlsx")

    def run_engine(self, translator=None, **kwargs):
        return engine.translate_workbook(
            self.src, out_path=self.out,
            translator=translator or StubTranslator(), **kwargs)

    def test_only_translatable_cells_change(self):
        report = self.run_engine()
        self.assertTrue(os.path.exists(report.output))
        self.assertTrue(os.path.exists(self.src))          # 原件不动
        self.assertEqual(report.translated, 5)             # A1 A2 A10 B1 C1
        wb = load_workbook(report.output)
        ws = wb["询价单"]
        self.assertEqual(ws["A1"].value, "【译】Description")
        self.assertEqual(ws["A2"].value, "【译】Low Barriers")
        self.assertEqual(ws["A3"].value, "=A2*2")
        self.assertEqual(ws["A3"].data_type, "f")          # 公式仍是公式
        self.assertEqual(ws["A4"].value, 42)
        self.assertEqual(ws["A5"].value, "DES-FFW-40-C")
        self.assertEqual(ws["A6"].value, "sales@example.com")
        self.assertEqual(ws["A7"].value, "中文备注")
        self.assertEqual(ws["A9"].value, "FOB")
        wb.close()

    def test_layout_untouched(self):
        report = self.run_engine()
        wb = load_workbook(report.output)
        ws = wb["询价单"]
        self.assertEqual([str(r) for r in ws.merged_cells.ranges], ["C1:D1"])
        self.assertAlmostEqual(ws.column_dimensions["A"].width, 23.89, places=2)
        self.assertEqual(ws.row_dimensions[2].height, 30)
        self.assertTrue(ws["A2"].alignment.wrap_text)
        self.assertEqual(ws["B1"].number_format, "0.00")
        wb.close()

    def test_skipped_cells_are_listed(self):
        report = self.run_engine()
        rows = read_report_csv(report.report_csv)
        by_cell = {(r["工作表"], r["单元格"]): r for r in rows}
        self.assertEqual(by_cell[("询价单", "A3")]["原因"], guard.REASON_FORMULA)
        self.assertEqual(by_cell[("询价单", "A5")]["原因"], guard.REASON_MODEL)
        self.assertEqual(by_cell[("询价单", "A6")]["原因"], guard.REASON_EMAIL)
        self.assertEqual(by_cell[("询价单", "A9")]["原因"], guard.REASON_CODE)
        self.assertEqual(by_cell[("询价单", "A1")]["处理结果"], "已翻译")
        # 空白格不进清单，否则上百万行维度的表会被刷屏
        self.assertNotIn(("询价单", "A8"), by_cell)

    def test_failed_translation_keeps_original(self):
        # 内核失败时返回空串（不是原文）。engine 必须保留原文并标「翻译失败」。
        report = self.run_engine(StubTranslator(fail_texts=("Low Barriers",)))
        wb = load_workbook(report.output)
        self.assertEqual(wb["询价单"]["A2"].value, "Low Barriers")
        wb.close()
        self.assertEqual(report.failed, 1)
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "A2"]
        self.assertEqual(len(hit), 1)
        self.assertIn("失败", hit[0]["处理结果"])

    def test_unchanged_translation_is_treated_as_failure(self):
        # 通道原样退回也算没翻成，不能当成成功写回。
        stub = StubTranslator(overrides={"Low Barriers": "Low Barriers"})
        report = self.run_engine(stub)
        self.assertEqual(report.failed, 1)
        wb = load_workbook(report.output)
        self.assertEqual(wb["询价单"]["A2"].value, "Low Barriers")
        wb.close()

    def test_no_hard_newline_in_translation(self):
        # 报告第十节：不插 \n，也不把内核带回来的硬换行写进单元格。
        stub = StubTranslator(overrides={"Low Barriers": "低围栏\n第二行"})
        report = self.run_engine(stub)
        wb = load_workbook(report.output)
        self.assertNotIn("\n", wb["询价单"]["A2"].value)
        wb.close()
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "A2"][0]
        self.assertIn("换行", hit["备注"])

    def test_wide_translation_is_displayed_in_full_by_default(self):
        # 2026-11-29 新口径：A2 译文放不下时默认自动换行并抬高行高，
        # 不再只是「标个风险让人自己看」。清单要记下做了什么。
        stub = StubTranslator(overrides={
            "Low Barriers": "这是一个非常非常长的中文译文用来触发显示完整处理"})
        report = self.run_engine(stub)
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "A2"][0]
        self.assertIn("换行", hit["显示处理"])
        wb = load_workbook(report.output)
        self.assertGreater(wb["询价单"].row_dimensions[2].height, 30)
        self.assertTrue(wb["询价单"]["A2"].alignment.wrap_text)
        self.assertEqual(wb["询价单"].column_dimensions["A"].width, 23.89)
        wb.close()

    def test_formula_enables_recalc_flag(self):
        report = self.run_engine()
        with zipfile.ZipFile(report.output) as z:
            xml = z.read("xl/workbook.xml").decode("utf-8", "ignore")
        self.assertRegex(xml, r'fullCalcOnLoad="1"')
        self.assertTrue(any("重算" in n for n in report.notes))

    def test_output_and_csv_names(self):
        report = self.run_engine()
        self.assertEqual(os.path.basename(report.output), "【中文】询价单.xlsx")
        self.assertEqual(os.path.basename(report.report_csv), "【未翻译清单】询价单.csv")

    def test_source_language_passed_to_translator(self):
        stub = StubTranslator()
        self.run_engine(stub)
        langs = {lang for _items in stub.calls for _t, lang in _items}
        self.assertEqual(langs, {"en"})


def make_unit_book(path):
    """造一份含英制 / 公制 / 中英混排的表，验证「所有非公制单位全部换算」。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "规格"
    ws["A1"] = "11.5 lbs/木托视情况分托"   # 含中文 → 被拦，但英制必须换算
    ws["A2"] = "Weight: 25 lb"              # 送翻
    ws["A3"] = "45kg"                       # 纯公制 → 只统一符号
    ws["A4"] = "1200×1000×810mm"            # 纯公制 → 只统一符号
    ws["A5"] = "10 lbf 拉力"                # 内核不认的力单位，Excel 侧补
    ws["A6"] = "Low Barriers"               # 无单位，一个字都不该动
    wb.save(path)
    return path


class TestUnitConversion(unittest.TestCase):
    """
    翻译结果回到本地后的「制作」环节：换算 + 符号规范。
    被不翻规则拦下的格，只要含非公制单位，也要在本地换算（不改语言）。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlsx_units_test_")
        self.addCleanup(self.tmp.cleanup)
        self.src = make_unit_book(os.path.join(self.tmp.name, "规格表.xlsx"))

    def run_engine(self, translator=None, **kwargs):
        return engine.translate_workbook(
            self.src, out_path=os.path.join(self.tmp.name, "out.xlsx"),
            report_path=os.path.join(self.tmp.name, "list.csv"),
            translator=translator or StubTranslator(), **kwargs)

    def test_skipped_cell_with_imperial_still_converted(self):
        report = self.run_engine()
        wb = load_workbook(report.output)
        v = wb["规格"]["A1"].value
        self.assertNotIn("lbs", v)
        self.assertIn("KG", v)
        self.assertIn("木托", v)                 # 中文一个字没被翻
        wb.close()
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "A1"][0]
        self.assertEqual(hit["处理结果"], "已换算（未翻译）")
        self.assertEqual(hit["单位换算"], "英制换算")
        self.assertEqual(hit["原因"], guard.REASON_HAS_CHINESE)

    def test_cloud_result_converted_locally(self):
        # 模拟模型没按提示词换算，本地出口必须兜住
        stub = StubTranslator(overrides={"Weight: 25 lb": "重量 25 lb"})
        report = self.run_engine(stub)
        wb = load_workbook(report.output)
        self.assertEqual(wb["规格"]["A2"].value, "重量 11.34KG")
        wb.close()
        rows = read_report_csv(report.report_csv)
        self.assertEqual([r["单位换算"] for r in rows if r["单元格"] == "A2"],
                         ["英制换算"])

    def test_failed_translation_still_converted(self):
        # 翻译失败保留原文，但单位照样要换；清单必须同时记失败和换算
        stub = StubTranslator(fail_texts=("Weight: 25 lb",))
        report = self.run_engine(stub)
        wb = load_workbook(report.output)
        self.assertEqual(wb["规格"]["A2"].value, "Weight: 11.34KG")
        wb.close()
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "A2"][0]
        self.assertIn("失败", hit["处理结果"])
        self.assertEqual(hit["单位换算"], "英制换算")

    def test_metric_symbols_and_force_units(self):
        report = self.run_engine()
        wb = load_workbook(report.output)
        ws = wb["规格"]
        self.assertEqual(ws["A3"].value, "45KG")
        self.assertEqual(ws["A4"].value, "1200×1000×810MM")
        self.assertEqual(ws["A5"].value, "44.48N 拉力")
        self.assertEqual(ws["A6"].value, "【译】Low Barriers")
        wb.close()
        self.assertGreaterEqual(report.converted, 3)
        self.assertGreaterEqual(report.symbols, 2)

    def test_delivery_note_states_metric_mode(self):
        report = self.run_engine()
        self.assertTrue(any("公制" in n for n in report.notes))
        self.assertTrue(any("KG" in n for n in report.notes))

    def test_metric_cells_keep_their_number(self):
        # Walter「只要是公制单位就行」：端到端也要保证公制内部不折算
        with tempfile.TemporaryDirectory(prefix="xlsx_metriconly_") as tmp:
            src = os.path.join(tmp, "公制表.xlsx")
            wb = Workbook()
            ws = wb.active
            ws["A1"] = "5cm"
            ws["A2"] = "45.72cm"
            ws["A3"] = "2.79 m"
            wb.save(src)
            report = engine.translate_workbook(
                src, out_path=os.path.join(tmp, "out.xlsx"),
                report_path=os.path.join(tmp, "list.csv"),
                translator=StubTranslator())
            out = load_workbook(report.output)
            self.assertEqual(out.active["A1"].value, "5CM")
            self.assertEqual(out.active["A2"].value, "45.72CM")
            self.assertEqual(out.active["A3"].value, "2.79 m")
            out.close()


class TestLocalFirstPolicy(unittest.TestCase):
    """
    Walter 2026-11-29 二次拍板：「能走本地的走本地，本地无法解决的再走云端 AI」。

    内核 `_translate_inner` 的顺序本来就是 缓存 → 本地词典 → AI → 免费在线兜底，
    Excel 侧不干预通道、不加 `--cloud-only` 之类的强制联网开关。这两条用例
    锁住「Excel 侧没有偷偷改通道优先级」；顺序本身由内核负责，属跨项目契约。
    """

    def test_no_forced_cloud_override(self):
        core = bridge.core_module("translate")
        cfg = copy.deepcopy(core.load_config())
        before = set((cfg.get("translate") or {}).keys())
        tr = engine._default_translator(cfg, guard.EN2ZH)
        after = set((tr.cfg.get("translate") or {}).keys())
        # 出现这些新增键，就意味着有人把「本地优先」改成了「强制联网」
        forced = {"force_cloud", "cloud_only", "cloud-only", "online_only",
                  "disable_cache", "disable_dict", "skip_local"}
        self.assertFalse((after - before) & forced)
        # 强制公制这条仍在，不能被顺手改掉
        self.assertEqual(tr.cfg["translate"]["units"], core.UNIT_METRIC)

    def test_all_candidates_go_to_translator_in_one_batch(self):
        # engine 不分「本地解决」和「云端解决」，候选整批交给内核一次，
        # 由内核自己决定走哪条通道；Excel 侧不做二次筛选。
        with tempfile.TemporaryDirectory(prefix="xlsx_localfirst_") as tmp:
            src = make_book(os.path.join(tmp, "询价单.xlsx"))
            stub = StubTranslator()
            engine.translate_workbook(src, translator=stub)
            self.assertEqual(len(stub.calls), 1)
            sent = [text for _call in stub.calls for text, _lang in _call]
            self.assertIn("Description", sent)
            self.assertIn("Low Barriers", sent)
            self.assertNotIn("中文备注", sent)     # 判定规则该拦的仍然拦住


class TestDisplayFit(unittest.TestCase):
    """
    截图等价场景：窄列、居中、固定行高、未开自动换行，中文翻成长英文。

    Walter 2026-11-29 拍板：这种情况下要换行或拉伸单元格，保证内容显示完整。
    端到端验证「默认开、可关闭、清单可追溯、原件格式尽量不动」。
    """

    LONG_EN = ("Horizontal Pull Force Test / Vertical Pull Force Test / "
               "Horizontal Tensile Force Test")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlsx_display_test_")
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "测试记录.xlsx")
        self.out = os.path.join(self.tmp.name, "【英文】测试记录.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "测试记录"
        ws.column_dimensions["B"].width = 20
        ws.column_dimensions["C"].width = 12
        ws["B1"] = "测试位置"
        ws["B1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 54
        ws["C1"] = "Date"                 # 右邻有内容：不换行就会被两边裁
        ws["B2"] = "=1+1"                 # 公式格：任何显示处理都不能碰
        wb.save(self.src)
        wb.close()

    def run_engine(self, **kwargs):
        stub = StubTranslator(overrides={"测试位置": self.LONG_EN})
        return engine.translate_workbook(
            self.src, out_path=self.out, direction=guard.ZH2EN,
            translator=stub, **kwargs)

    def test_long_english_is_wrapped_and_row_raised(self):
        report = self.run_engine()
        self.assertEqual(report.translated, 1)
        wb = load_workbook(report.output)
        ws = wb.active  # 标签名现在也会翻译，按原名索引会失效
        self.assertEqual(ws["B1"].value, self.LONG_EN.upper())  # 表头按口径全大写
        self.assertTrue(ws["B1"].alignment.wrap_text)
        # 2026-12-01 口径：写回译文的格左对齐，未翻译的格一律不碰
        self.assertEqual(ws["B1"].alignment.horizontal, "left")
        self.assertIsNone(ws["C1"].alignment.horizontal)
        self.assertGreater(ws.row_dimensions[1].height, 54)
        self.assertEqual(ws.column_dimensions["B"].width, 20)       # 不拉宽列
        self.assertEqual(ws["B2"].value, "=1+1")                    # 公式不碰
        wb.close()
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "B1"][0]
        self.assertIn("换行", hit["显示处理"])
        self.assertTrue(any("显示完整" in n or "加高" in n for n in report.notes))

    def test_fit_can_be_turned_off(self):
        report = self.run_engine(fit_display=False)
        wb = load_workbook(report.output)
        ws = wb.active  # 标签名现在也会翻译，按原名索引会失效
        self.assertEqual(ws["B1"].value, self.LONG_EN.upper())  # 表头按口径全大写
        self.assertFalse(bool(ws["B1"].alignment.wrap_text))
        self.assertEqual(ws.row_dimensions[1].height, 54)
        self.assertEqual(ws.column_dimensions["B"].width, 20)
        wb.close()
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "B1"][0]
        self.assertIn("确认", hit["显示处理"])

    def test_short_translation_leaves_layout_alone(self):
        # 译文放得下时不许动格式，否则整张表会被无谓地改一遍。
        stub = StubTranslator(overrides={"测试位置": "Test"})
        report = engine.translate_workbook(
            self.src, out_path=self.out, direction=guard.ZH2EN, translator=stub)
        wb = load_workbook(report.output)
        ws = wb.active  # 标签名现在也会翻译，按原名索引会失效
        self.assertFalse(bool(ws["B1"].alignment.wrap_text))
        self.assertEqual(ws.row_dimensions[1].height, 54)
        wb.close()
        rows = read_report_csv(report.report_csv)
        hit = [r for r in rows if r["单元格"] == "B1"][0]
        self.assertEqual(hit["显示处理"], "")


class TestDirectionZh2En(unittest.TestCase):
    """中→英方向：含中文才送翻，输出名改前缀。"""

    def test_zh2en(self):
        with tempfile.TemporaryDirectory(prefix="xlsx_engine_zh2en_") as tmp:
            src = os.path.join(tmp, "品名表.xlsx")
            wb = Workbook()
            ws = wb.active
            ws["A1"] = "舞台斜坡"
            ws["A2"] = "Aluminum Stage"
            ws["A3"] = "45公斤"
            wb.save(src)
            stub = StubTranslator(prefix="EN:")
            report = engine.translate_workbook(
                src, translator=stub, direction=guard.ZH2EN)
            self.assertEqual(os.path.basename(report.output), "【英文】品名表.xlsx")
            langs = {lang for _items in stub.calls for _t, lang in _items}
            self.assertEqual(langs, {"zh"})
            out = load_workbook(report.output)
            self.assertEqual(out.active["A1"].value, "EN:舞台斜坡")
            self.assertEqual(out.active["A2"].value, "Aluminum Stage")
            out.close()


class TestPreflight(unittest.TestCase):
    """包预检：未实测/已知会丢的部件一律拒收，不许静默丢东西。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xlsx_engine_preflight_")
        self.addCleanup(self.tmp.cleanup)

    def test_reject_chart_part(self):
        path = make_book(os.path.join(self.tmp.name, "带图表.xlsx"))
        # 往 zip 里塞一个图表部件：预检只看部件清单，不需要它是合法图表。
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("xl/charts/chart1.xml", "<chartSpace/>")
        info = engine.inspect_package(path)
        self.assertTrue(info["reject"])
        with self.assertRaises(engine.RejectedFile):
            engine.translate_workbook(path, translator=StubTranslator())

    def test_allow_unverified_opt_in(self):
        path = make_book(os.path.join(self.tmp.name, "带图表.xlsx"))
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("xl/charts/chart1.xml", "<chartSpace/>")
        report = engine.translate_workbook(
            path, translator=StubTranslator(), allow_unverified=True)
        self.assertTrue(os.path.exists(report.output))
        self.assertTrue(any("未验证" in n or "不保证" in n for n in report.notes))

    def test_png_image_is_allowed(self):
        # 保真实测：openpyxl 3.1.5 不丢 PNG，图片不该触发拒收。
        path = make_book(os.path.join(self.tmp.name, "带图.xlsx"))
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("xl/media/image1.png", b"\x89PNG\r\n")
        info = engine.inspect_package(path)
        self.assertFalse(info["reject"])
        self.assertIn("image", info["flags"])

    def test_xls_and_xlsm_are_rejected(self):
        path = os.path.join(self.tmp.name, "老格式.xls")
        with open(path, "wb") as f:
            f.write(b"not really xls")
        with self.assertRaises(engine.RejectedFile):
            engine.translate_workbook(path, translator=StubTranslator())
        xlsm = os.path.join(self.tmp.name, "带宏.xlsm")
        make_book(xlsm)
        with self.assertRaises(engine.RejectedFile):
            engine.translate_workbook(xlsm, translator=StubTranslator())

    def test_rich_text_is_detected_not_rejected(self):
        # 格内局部格式（红字/加粗）不拒收，但要能被检测出来写进交付说明。
        path = make_book(os.path.join(self.tmp.name, "带红字.xlsx"))
        rich_xml = (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'count="1" uniqueCount="1"><si><r><rPr><b/></rPr><t>Red</t></r>'
            '<r><t> text</t></r></si></sst>')
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("xl/sharedStrings.xml", rich_xml)
        info = engine.inspect_package(path)
        self.assertFalse(info["reject"])
        self.assertGreater(info["rich_text_items"], 0)


if __name__ == "__main__":
    unittest.main()
