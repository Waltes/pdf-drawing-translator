# -*- coding: utf-8 -*-
"""「转 Word」按钮状态机检查（不联网、不翻译、不出文件）。

验的是一条真实时序，之前的 e2e 脚本漏掉的那段：

    翻译过程中登记 wordjob（此刻 busy=True，按钮只能禁用）
        → 翻译收尾 done（此刻必须把按钮接回来）
            → 有登记就变亮，没登记保持灰

之前的 _ui_check_word_e2e.py 直接往 app.word_jobs 里塞数据再点按钮，
绕过了「busy 时登记」这一步，所以 1.2.0~1.3.1 按钮翻完一直是灰的也没被测出来。

跑法：
    python _ui_check_word_state.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

import app as A                                            # noqa: E402
from core import edition as E                              # noqa: E402

SRC = "_batch/8_tuopan1119.pdf"
OUT = "_word/state_【Word】8_tuopan1119.docx"


def pump(app, rounds=6):
    """让主线程把队列抽干。_poll_queue 自己会重排下一次，多跑几轮更稳"""
    for _ in range(rounds):
        app._poll_queue()
        app.win.update()


def main():
    E.word_export = lambda: True
    A.enable_hidpi()
    app = A.App()
    app.win.update()

    problems = []
    if app.btn_word is None:
        print("失败：按钮没建出来")
        return 1

    def check(label, expect):
        got = app.btn_word._enabled
        ok = (got == expect)
        print(f"  {label}: 期望 {'亮' if expect else '灰'}，"
              f"实际 {'亮' if got else '灰'}  {'OK' if ok else '×'}")
        if not ok:
            problems.append(label)

    print("1) 初始状态（还没有译文）")
    check("初始", False)

    print("2) 翻译中登记一份（busy=True，此刻不该能点）")
    app.busy = True
    app.word_jobs = []
    app.msg_q.put(("wordjob", (SRC, OUT)))
    pump(app)
    check("翻译中登记后", False)

    print("3) 翻译收尾（done）—— 修复点，这里必须变亮")
    app.msg_q.put(("done", ([], None, 0)))
    pump(app)
    check("翻译完成后", True)

    print("4) 新一轮开始（清空登记，应重新变灰）")
    app.busy = True
    app.word_jobs = []
    app.btn_word.set_enabled(False)
    pump(app)
    check("新一轮开始", False)

    print("5) 这一轮没有任何产出，收尾后应保持灰")
    app.msg_q.put(("done", ([], None, 0)))
    pump(app)
    check("无产出收尾", False)

    app.win.destroy()
    if problems:
        print("\n失败：" + " / ".join(problems))
        return 1
    print("\n全部通过：4 个状态转折都正确")
    return 0


if __name__ == "__main__":
    sys.exit(main())
