# -*- coding: utf-8 -*-
"""验证「译文」按钮点不动的原因。

两种时序各跑一遍：
  A 拖进来直接翻 → 成品出来 → 点译文     （预期：能点）
  B 拖进来先在预览里翻了一页 → 成品出来 → 点译文（预期：点不动）

不改产品代码，只读状态。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as A

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
DST = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7_英文版.pdf"


def drain(app, sec=1.0):
    """让主线程跑一会儿，等预览线程把图渲染出来"""
    end = time.time() + sec
    while time.time() < end:
        app.win.update()
        time.sleep(0.02)


def probe(label, touch_preview_first):
    print("\n=== %s ===" % label)
    app = A.App()
    app.win.update()

    # 走真实入口：加入文件 → 预览源文件
    app._add_paths([SRC]) if hasattr(app, "_add_paths") else app.files.append(SRC)
    app._preview_src(SRC)
    drain(app, 1.0)
    print("载入源：mode=%s dst路径=%s 按钮可用=%s 页数=%s"
          % (app.preview._mode, app.preview._paths["dst"],
             app.preview._btn_dst._enabled, app.preview._count))

    if touch_preview_first:
        # 模拟用户翻页（会触发 _on_preview_action → 加锁）
        before = app._preview_locked
        app.preview.goto(1)
        drain(app, 0.4)
        print("用户翻页后：_preview_locked %s → %s" % (before, app._preview_locked))

    # 成品出来了
    app._preview_out(DST)
    drain(app, 0.8)
    print("成品到达后：mode=%s dst路径=%s 按钮可用=%s"
          % (app.preview._mode, app.preview._paths["dst"],
             app.preview._btn_dst._enabled))

    # 用户点「译文」
    app.preview.set_mode("dst")
    drain(app, 0.4)
    print("点译文后：mode=%s 页数=%s 底部提示=%r"
          % (app.preview._mode, app.preview._count, app.lbl_foot.cget("text")))

    ok = (app.preview._mode == "dst")
    print("结论：%s" % ("点了有效" if ok else "点了没反应（按钮禁用或 dst 未载入）"))

    app.preview.destroy()
    app.win.destroy()
    return ok


if __name__ == "__main__":
    a = probe("A 没碰预览，直接翻完", False)
    b = probe("B 先翻了一页，再翻完", True)
    print("\n合计：A=%s B=%s" % (a, b))
