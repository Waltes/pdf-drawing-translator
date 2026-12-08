# -*- coding: utf-8 -*-
"""
产出登记必须在报告之前 —— 1.3.16「成品生成了却说没有产出文件」的顺序用例。

事故（2026-12-09）：
    转换收尾时抛 TypeError，`folders.append(folder)` 排在整套报告
    （未译清单、Word、日志）的末尾，异常一发生它就没执行。
    成品 PDF 已经 3.4 MB 落盘，界面却按 `if not folders` 判「没有产出文件」，
    客户以为白跑一趟。

修法：登记紧跟 outputs.append(out_path)，报告和 Word 都是附加物，
失败也不该让一份已经存在的图纸变成不存在。

这里用源码顺序做断言 —— 这段逻辑在 Tk 主线程的 _worker 里，
真跑一遍要起窗口、造任务队列，成本远大于收益；而这次要守的
恰恰就是「两行代码的先后」，顺序错了这条立刻红。
"""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _src():
    with open(os.path.join(ROOT, "app.py"), "r", encoding="utf-8") as f:
        return f.read()


class TestFinishOrder(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.text = _src()

    def test_register_before_report(self):
        """folders.append 必须出现在未译清单之前"""
        i_out = self.text.index("outputs.append(out_path)")
        i_reg = self.text.index("folders.append(folder)", i_out)
        i_report = self.text.index('miss_file = plan["untranslated"]')
        self.assertLess(i_reg, i_report,
                        "产出登记被排到报告之后了 —— 报告一炸就会被判「没有产出」")

    def test_register_right_after_paint(self):
        """登记要贴着落盘那两行，中间不能隔太多逻辑"""
        i_out = self.text.index("outputs.append(out_path)")
        i_reg = self.text.index("folders.append(folder)", i_out)
        gap = self.text[i_out:i_reg]
        # 中间只允许注释和空行，不许再插一段业务代码
        code_lines = [ln for ln in gap.splitlines()
                      if ln.strip() and not ln.strip().startswith("#")]
        self.assertLessEqual(len(code_lines), 1,
                             "登记和落盘之间插入了业务代码，异常会重新把它跳过")

    def test_report_failure_is_not_silent(self):
        """清单写入失败必须留痕，不许再是 except: pass"""
        seg = self.text[self.text.index("miss_file = plan[\"untranslated\"]"):]
        head = seg[:3000]
        self.assertNotIn("except Exception:\n                    pass", head)
        self.assertIn("未译清单写入失败", head)

    def test_no_duplicate_register(self):
        """收尾里不许再登记一次：重复登记会让同一文件夹出现两遍"""
        n = len(re.findall(r"^\s*folders\.append\(folder\)", self.text, re.M))
        self.assertEqual(n, 1, "folders.append(folder) 只应有一处（紧跟落盘）")


if __name__ == "__main__":
    unittest.main()
