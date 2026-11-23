# -*- coding: utf-8 -*-
"""「转 Word」按钮的端到端检查（不联网、不翻译）。

只验证按钮这一条线：登记 -> 点按钮 -> 工作线程导出 -> 消息回主线程 ->
按钮状态恢复。翻译那一段不重复跑（要花钱，而且和本功能无关）。

跑法：
    python _ui_check_word_e2e.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

import app as A                                            # noqa: E402
from core import edition as E                              # noqa: E402

SRC = "_batch/8_tuopan1119.pdf"
OUT = "_word/e2e_【Word】8_tuopan1119.docx"


def main():
    E.word_export = lambda: True
    A.enable_hidpi()
    app = A.App()
    app.win.update()

    problems = []
    if app.btn_word is None:
        problems.append("按钮没建出来")
        print("失败：按钮没建出来")
        return 1

    # 初始必须是灰的：还没有译文可转
    if app.btn_word._enabled:
        problems.append("初始应禁用")

    before = app.btn_word._enabled
    print(f"初始按钮可用={before}")

    os.makedirs("_word", exist_ok=True)
    if os.path.exists(OUT):
        os.remove(OUT)
    app.word_jobs = [(SRC, OUT)]

    app._export_word()
    # 主线程抽消息，直到 worddone
    deadline = time.time() + 120
    while time.time() < deadline:
        app.win.update()
        app._poll_queue()
        if not app.busy:
            break
        time.sleep(0.05)

    ok = os.path.exists(OUT)
    size = os.path.getsize(OUT) // 1024 if ok else 0
    print(f"生成 docx：{'是' if ok else '否'}  {size} KB")
    print(f"结束后按钮可用={app.btn_word._enabled}  主按钮可用={app.btn._enabled}")
    if not ok:
        problems.append("没生成 docx")
    if not app.btn_word._enabled:
        problems.append("结束后按钮没恢复")
    if app.busy:
        problems.append("busy 没复位")

    # 自动导出那条路：直接调单份导出，确认返回值和日志一致
    ok2, note = app._export_one(SRC, OUT + ".auto.docx")
    print(f"单份导出：{ok2}  {note}")
    if not ok2:
        problems.append("单份导出失败")

    print("")
    print("结论：" + ("全部通过" if not problems else "有问题：" + "；".join(problems)))
    try:
        app.win.destroy()
    except Exception:
        pass
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
