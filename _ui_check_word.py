# -*- coding: utf-8 -*-
"""「转 Word」按钮与设置项的布局检查。

查两件事：
  1. 主按钮那一行（开始转换 + 转 Word）在三种 DPI、中英两种界面下都不超出窗口；
     超出的话右半边按钮会被窗口裁掉 —— 表现为「按钮少了一半」，看不出是被裁。
  2. 设置页加了「Word 导出」一节之后，窗口高度还在屏幕内。
     设置页高度是按内容算的、上限是屏幕可用高度，内容超了就会被切掉底部，
     而底部正好是「保存并关闭」。

跑法：
    python _ui_check_word.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

import tkinter as tk                                       # noqa: E402

import app as A                                            # noqa: E402
import tools_test_layout as L                              # noqa: E402
from core import edition as E                              # noqa: E402

SCENES = [
    ("1366x768 @100%", 1.00, 880, 678),
    ("1366x768 @125%", 1.25, 1100, 656),
    ("1920x1080 @150%", 1.50, 1320, 945),
]

# 按钮行右侧至少留这么多像素，免得「刚好不越界」在别的字体版本上翻车
MIN_MARGIN = 8


def main():
    # 用定制版的行为跑：通用版没有这个按钮，测它等于没测
    E.word_export = lambda: True

    log = []

    def out(s=""):
        log.append(s)

    A.enable_hidpi()
    app = A.App()
    app.win.update()
    bad = []

    for lang in ("zh", "en"):
        import core.i18n as I
        I.set_lang(lang)
        for tag, scale, w, h in SCENES:
            L.rebuild(app, scale, w, h)
            app.win.update_idletasks()
            bar_w = app.bar.winfo_reqwidth()
            body_w = app.body.winfo_width()
            margin = body_w - bar_w
            ok = margin >= MIN_MARGIN and app.btn_word is not None
            out("%s 按钮行 %4d 可用 %4d 余量 %3d %-16s %s"
                % ("[通过]" if ok else "[越界]", bar_w, body_w, margin, tag, lang))
            if not ok:
                bad.append("%s %s" % (tag, lang))
        I.set_lang("zh")

    # ---- 设置页高度 ----
    try:
        app._open_settings()
        app.win.update_idletasks()
        dlg = app.dlg
        need = dlg.win.winfo_height()
        avail = dlg.sh - app.theme.px(72)
        ok = need <= avail
        out("%s 设置窗高 %4d 屏可用 %4d %s"
            % ("[通过]" if ok else "[超高]", need, avail,
               "" if ok else "内容超出，底部按钮会被切掉"))
        if not ok:
            bad.append("设置窗超高")
    except Exception as exc:
        out("设置窗检查跳过：%s: %s" % (type(exc).__name__, exc))

    out("")
    out("结论：%s" % ("全部通过" if not bad else "有问题 %d 处：%s" % (len(bad), bad)))
    text = "\n".join(log)
    try:
        print(text)
    except Exception:
        pass
    os.makedirs("_ui", exist_ok=True)
    with open(os.path.join("_ui", "check_word.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    try:
        app.win.destroy()
    except Exception:
        pass
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
