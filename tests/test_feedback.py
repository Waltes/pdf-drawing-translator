"""
诊断包（「报告问题」生成的 zip）的离线用例。

这里守的是两条线：

1. **包里必须有能查的东西。** README、report.json、本次日志 —— 少一样，
   客户发来的包就等于一句「就是不对」，还是要来回问。
2. **包里绝不能有密钥。** 这条比第一条更重要：发出去就收不回来了。
   所以除了常规字段，还专门测「按字段名脱敏」——中转站的 key 常常就是
   一串普通字母数字，内容正则认不出来。
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pymupdf

from core import feedback
from core import paths
from core import runlog


class TestFeedbackPackage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pdffb")
        # 三个目录全部指到临时区：不能往真实 %APPDATA% 里写测试垃圾
        cls._old = (paths.DATA_DIR, paths.LOG_DIR, paths.FEEDBACK_DIR)
        paths.DATA_DIR = os.path.join(cls.tmp, "data")
        paths.LOG_DIR = os.path.join(cls.tmp, "logs")
        paths.FEEDBACK_DIR = os.path.join(cls.tmp, "feedback")
        os.makedirs(paths.DATA_DIR, exist_ok=True)
        os.makedirs(paths.LOG_DIR, exist_ok=True)

        # 装一套指向临时目录的日志（测试顺序可能在上一个用例之后，
        # 这里强制重置，避免写到别人那个已被删除的目录）
        runlog._ready = False
        runlog.logger.handlers = []
        runlog.setup(version="9.9.9", edition="测试版")
        runlog.info("诊断包用例 marker-xyz-789")
        runlog.note_task(当前文件="护栏图纸.pdf", 页数=11)

        # 造一份源 PDF 和一份成品
        cls.src = os.path.join(cls.tmp, "src.pdf")
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "source")
        doc.save(cls.src)
        doc.close()
        cls.out = os.path.join(cls.tmp, "out.pdf")
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "output")
        doc.save(cls.out)
        doc.close()

        # 一份假配置，含各种形态的密钥
        cls.cfg = os.path.join(paths.DATA_DIR, "config.json")
        with open(cls.cfg, "w", encoding="utf-8") as f:
            json.dump({
                "src": "zh", "dst": "en", "units": "metric",
                "llm": {
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "api_key": "plainkey1234567890",
                    "token": "tok-should-be-hidden",
                },
                "ui": {"palette": "dark", "font_size": 10},
            }, f, ensure_ascii=False)

    @classmethod
    def tearDownClass(cls):
        paths.DATA_DIR, paths.LOG_DIR, paths.FEEDBACK_DIR = cls._old
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _build(self, **kw):
        zp, summary = feedback.build(desc="测试描述", **kw)
        self.addCleanup(lambda: os.path.exists(zp) and os.remove(zp))
        return zp, summary

    def test_zip_created(self):
        zp, _ = self._build()
        self.assertTrue(os.path.isfile(zp))
        self.assertTrue(zp.startswith(paths.FEEDBACK_DIR))

    def test_required_members(self):
        zp, _ = self._build()
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
        self.assertIn("README.txt", names)
        self.assertIn("report.json", names)
        self.assertIn("logs/run-current.log", names)

    def test_readme_human_readable(self):
        zp, _ = self._build()
        with zipfile.ZipFile(zp) as z:
            txt = z.read("README.txt").decode("utf-8")
        self.assertIn("测试描述", txt)
        self.assertIn("9.9.9", txt)
        # 必须告诉用户「这个文件直接发过来」，否则他不知道该拿它干什么
        self.assertIn("发给开发者", txt)

    def test_log_content_included(self):
        zp, _ = self._build()
        with zipfile.ZipFile(zp) as z:
            txt = z.read("logs/run-current.log").decode("utf-8")
        self.assertIn("marker-xyz-789", txt)

    def test_report_json_task(self):
        zp, _ = self._build()
        with zipfile.ZipFile(zp) as z:
            rep = json.loads(z.read("report.json").decode("utf-8"))
        self.assertEqual(rep["task"].get("当前文件"), "护栏图纸.pdf")
        self.assertEqual(rep["version"], "9.9.9")
        self.assertIn("system", rep)

    def test_api_key_scrubbed_by_field_name(self):
        """
        配置里的 api_key 必须打码，且不能靠「内容长得像不像密钥」来判断 ——
        plainkey1234567890 这种纯字母数字的，内容正则认不出来，只能按字段名判。
        """
        zp, _ = self._build()
        with zipfile.ZipFile(zp) as z:
            raw = z.read("report.json").decode("utf-8")
        self.assertNotIn("plainkey1234567890", raw)
        self.assertNotIn("tok-should-be-hidden", raw)

    def test_other_config_kept(self):
        # 脱敏不能把整份配置都抹了：方向、模型名正是排查要看的
        zp, _ = self._build()
        with zipfile.ZipFile(zp) as z:
            raw = z.read("report.json").decode("utf-8")
        self.assertIn("deepseek-chat", raw)
        self.assertIn("metric", raw)

    def test_source_not_included_by_default(self):
        zp, _ = self._build(src_files=[self.src], out_files=[self.out])
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
        self.assertFalse(any(n.startswith("source/") for n in names),
                         "默认不该把客户图纸打进去")

    def test_source_included_when_asked(self):
        zp, _ = self._build(src_files=[self.src], include_source=True)
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
        self.assertTrue(any(n.startswith("source/") for n in names))

    def test_output_included_when_asked(self):
        zp, _ = self._build(out_files=[self.out], include_output=True)
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
        self.assertTrue(any(n.startswith("output/") for n in names))

    def test_included_flags_recorded(self):
        # 包里带没带图纸，report.json 里要写清楚 —— 事后追责靠这个
        zp, _ = self._build(src_files=[self.src], include_source=True)
        with zipfile.ZipFile(zp) as z:
            rep = json.loads(z.read("report.json").decode("utf-8"))
        self.assertTrue(rep["included"]["source_pdf"])
        self.assertFalse(rep["included"]["output_pdf"])

    def test_privacy_note_changes_with_choice(self):
        """
        README 里的隐私说明必须跟着勾选变。

        不带图纸时说「不含图纸」，带了就得明确警告 —— 用户很可能没意识到
        自己刚把客户的图纸发出去了。
        """
        z1, _ = self._build(src_files=[self.src])
        with zipfile.ZipFile(z1) as z:
            t1 = z.read("README.txt").decode("utf-8")
        z2, _ = self._build(src_files=[self.src], include_source=True)
        with zipfile.ZipFile(z2) as z:
            t2 = z.read("README.txt").decode("utf-8")
        self.assertIn("不含图纸", t1)
        self.assertIn("包含图纸", t2)

    def test_extra_fields_kept(self):
        zp, _ = self._build(extra={"翻译通道": {"AI 模型": 71}})
        with zipfile.ZipFile(zp) as z:
            rep = json.loads(z.read("report.json").decode("utf-8"))
        self.assertEqual(rep["extra"]["翻译通道"]["AI 模型"], 71)


class TestScrubObj(unittest.TestCase):
    """按字段名脱敏的单元测试。递归到底，列表里也要过。"""

    def test_nested_and_list(self):
        obj = {"a": {"api_key": "x1"}, "b": [{"secret": "y2"}, {"ok": "keep"}]}
        out = feedback._scrub_obj(obj)
        self.assertEqual(out["a"]["api_key"], "***")
        self.assertEqual(out["b"][0]["secret"], "***")
        self.assertEqual(out["b"][1]["ok"], "keep")

    def test_empty_key_kept_empty(self):
        # 没填的 key 保持空串：显示成 *** 会让人以为「配了但读不到」
        self.assertEqual(feedback._scrub_obj({"api_key": ""})["api_key"], "")


if __name__ == "__main__":
    unittest.main()
