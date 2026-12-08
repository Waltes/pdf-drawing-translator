# -*- coding: utf-8 -*-
"""端到端：真跑一次翻译，看预览是不是从原文切到了成品。"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")
import app as A

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "samples", "demo-bracket-zh.pdf")
a = A.App()
a._add_paths([SRC])
a._preview_src(SRC)
for _ in range(40):
    a.win.update(); time.sleep(0.05)
    if a.preview._photo is not None:
        break
print("起始模式:", a.preview._mode, "| 页数", a.preview._count)

a._start()
t0 = time.time()
while a.busy and time.time() - t0 < 420:
    a.win.update(); time.sleep(0.2)
print("耗时 %.0fs" % (time.time() - t0))
for _ in range(30):
    a.win.update(); time.sleep(0.05)
    if a.preview._mode == "dst":
        break
print("结束后模式:", a.preview._mode)
print("成品路径:", a.preview._paths.get("dst"))
print("记账:", a._task_out)
print("预览页数:", a.preview._count, "| 已有图:", a.preview._photo is not None)
a.win.destroy()
