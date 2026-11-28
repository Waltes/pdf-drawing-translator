# -*- coding: utf-8 -*-
"""真实链路检查：拖一份 → 点「开始转换」→ 翻译跑完 → 「转 Word」自己变亮。

前面两个脚本各测一半：
  _check_wordjob_order.py    登记时机（假 process_pdf）
  _ui_check_word_state.py    按钮状态机（假 done 消息）
这个脚本把两半接起来，用真翻译真界面跑一遍，验的是用户实际看到的那条路。

跑法：
    python _ui_check_word_flow.py
真翻一份图纸，约 1~2 分钟（走本地术语库与免费机翻，不配 AI 接口也能跑）。
"""
import os
import sys
import time
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

import app as A                                            # noqa: E402

SRC = os.path.abspath("_batch/8_tuopan1119.pdf")
TIMEOUT = 300


def pump(app, rounds=3):
    for _ in range(rounds):
        app._poll_queue()
        app.win.update()


def main():
    if not os.path.exists(SRC):
        print(f"跳过：找不到样本 {SRC}")
        return 0

    # 定制版的开关。app 里按模块引用，patch 同一模块就生效
    A._edition.word_export = lambda: True
    A.enable_hidpi()

    app = A.App()
    app.win.withdraw()

    problems = []

    def check(label, ok, detail=""):
        print(f"  {label}: {'OK' if ok else '× 失败'}"
              f"{('  ' + detail) if detail else ''}")
        if not ok:
            problems.append(label)

    tmp = tempfile.mkdtemp(prefix="wflow_")
    app.out_dir = tmp
    app.files = [SRC]
    app.busy = False
    app.word_jobs = []
    app.btn_word.set_enabled(False)
    check("翻译前按钮是灰的", app.btn_word._enabled is False)

    print("开始真翻译（不配 AI 接口也能跑）…")
    t0 = time.time()
    app._start()
    while app.busy and time.time() - t0 < TIMEOUT:
        pump(app, rounds=1)
        time.sleep(0.05)
    cost = time.time() - t0

    if app.busy:
        print(f"× 翻译 {TIMEOUT}s 还没结束，判定失败")
        app.win.destroy()
        shutil.rmtree(tmp, ignore_errors=True)
        return 1

    print(f"  翻译结束，用时 {cost:.0f}s")
    check("这一轮登记了可转文件", len(app.word_jobs) >= 1,
          f"{len(app.word_jobs)} 份")
    check("「转 Word」已变亮", app.btn_word._enabled is True)

    if app.word_jobs:
        pdf, docx = app.word_jobs[0]
        check("登记的就是本轮译文（文件在）", os.path.exists(pdf),
              os.path.basename(pdf))
        check("docx 目标路径落在输出文件夹里",
              os.path.dirname(docx) == os.path.dirname(pdf),
              os.path.basename(docx))

    # 按钮亮着，点一下必须真能出文件（这条以前由 e2e 单独覆盖，这里顺带串上）
    if app.btn_word._enabled:
        app._export_word()
        t1 = time.time()
        while app.busy and time.time() - t1 < TIMEOUT:
            pump(app, rounds=1)
            time.sleep(0.05)
        docx = app.word_jobs[0][1]
        check("点下去真的生成了 docx", os.path.exists(docx),
              f"{round(os.path.getsize(docx) / 1024)} KB"
              if os.path.exists(docx) else "没有文件")
        check("转完按钮回到可用", app.btn_word._enabled is True)

    app.win.destroy()
    shutil.rmtree(tmp, ignore_errors=True)

    if problems:
        print("\n失败：" + " / ".join(problems))
        return 1
    print("\n全部通过：真翻一遍，翻完按钮自己变亮，点下去出得了文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
