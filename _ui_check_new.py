# -*- coding: utf-8 -*-
"""
新界面（右侧预览 + 底部反馈条）的实机检查。

为什么必须真开窗口：这一版改的全是布局 —— 左右分栏、预览固定宽度、
底部多一条按钮。这些东西在单元测试里一条都测不出来：控件可以「都在」，
但预览被压成 12 像素宽、或者底部按钮落到窗口外面，代码不会报任何错。

检查四件事：
  1. 三档 DPI / 分辨率下，预览区都拿得到 >= 240 逻辑像素（否则收起）；
  2. 左栏的卡片没被预览挤扁（对比 card_opt 的实际宽和内容需要宽）；
  3. 底部「报告问题」「打开日志」完整落在窗口内；
  4. 真加载一份 PDF，预览能出图（不是空白/不是一块灰）。

顺带把界面截图存下来，肉眼过一遍 —— 像素说了算。

跑法：
    python _ui_check_new.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

import tkinter as tk                                       # noqa: E402

import app as A                                            # noqa: E402
import tools_test_layout as L                              # noqa: E402

# 三档场景（物理像素）。第三档故意给宽窗口，看预览会不会无限变宽。
SCENES = [
    ("1366x768 @100%", 1.00, 1366, 768),
    ("1366x768 @125%", 1.25, 1366, 768),
    ("1920x1080 @100%", 1.00, 1920, 1080),
]

MIN_PREVIEW = 240        # 逻辑像素，低于这个下次就会收起
OK = "  ok"
BAD = "  ✗ "


def check_scene(a, label, scale, w, h):
    L.rebuild(a, scale, w, h)
    t = a.theme
    rows = []

    mapped = bool(a.preview_holder.winfo_ismapped())
    pw = a.preview_holder.winfo_width() if mapped else 0
    # 预览在映射后宽度才生效，rebuild 里已经 update 过
    rows.append(("预览已展开", mapped))
    rows.append(("预览宽度 >= 下限", (not mapped) or pw >= t.px(MIN_PREVIEW)))

    # 左栏宽度：预览utako 之后剩下的空间必须装得下设置卡
    left_w = a.card_opt.winfo_width()
    need = a.sel_src.winfo_reqwidth() + a.sel_dst.winfo_reqwidth() \
        + a.sel_unit.winfo_reqwidth() + t.px(120)
    rows.append(("设置卡没被挤扁", left_w >= need))

    # 底部按钮要完整落在窗口内
    win_top = a.win.winfo_rooty()
    win_bot = win_top + a.win.winfo_height()
    for name, btn in (("报告问题", a.btn_feedback), ("打开日志", a.btn_logs)):
        top = btn.winfo_rooty()
        bot = top + btn.winfo_height()
        inside = top >= win_top and bot <= win_bot and btn.winfo_height() > 10
        rows.append(("%s按钮在窗内" % name, inside))

    # 预览画布也要有实际高度，不能是 0
    if a.preview is not None:
        ch = a.preview._canvas.winfo_height()
        rows.append(("预览画布有高度", ch > t.px(120)))

    print("\n=== %s （窗口 %dx%d）" % (label, w, h))
    print("    预览宽 %d px / 左栏宽 %d px（需要 %d）"
          % (pw, left_w, need))
    fail = 0
    for name, ok in rows:
        print((OK if ok else BAD) + name)
        if not ok:
            fail += 1
    return fail


def screen_factor():
    """
    逻辑像素 → 物理像素的换算比。

    这台机器上必须算：进程是 DPI 未感知的（IsProcessDPIAware=0），
    Tk 报的屏幕是 1600x1000，而实际屏幕更大；ImageGrab 拿到的是物理像素。
    直接按 winfo_* 的坐标去截，截出来的图只有窗口左上角约 80%，
    右边的预览栏和底部按钮全在画面外 —— 第一次截图就是这么废掉的，
    看图的时候还以为「预览没显示」，其实是没截到。

    用「全屏截图宽 / Tk 报告宽」现算，不查 DPI 接口 —— 那个在
    未感知进程里一律返回 96，跟实际缩放对不上。
    """
    try:
        from PIL import ImageGrab
        w = tk._default_root.winfo_screenwidth() if tk._default_root else 0
        if not w:
            return 1.0
        full = ImageGrab.grab()
        return float(full.size[0]) / float(w)
    except Exception:
        return 1.0


def shoot(win, path, factor=1.0):
    """截窗口图。坐标要乘换算比，否则截出来只有左上角一块。"""
    try:
        from PIL import ImageGrab
    except Exception:
        return False
    try:
        win.update()
        time.sleep(0.4)
        f = factor or 1.0
        x = int(win.winfo_rootx() * f)
        y = int(win.winfo_rooty() * f)
        w = int(win.winfo_width() * f)
        h = int(win.winfo_height() * f)
        ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(path)
        return True
    except Exception as exc:
        print("  截图失败：%s" % exc)
        return False


def main():
    a = A.App()
    try:
        a.win.attributes("-topmost", True)
    except Exception:
        pass

    total = 0
    for label, scale, w, h in SCENES:
        total += check_scene(a, label, scale, w, h)

    # 截图前把窗口调到屏幕装得下的尺寸：最后一档是 1920x1080，
    # 在 1366 的屏上会超出屏幕，截出来的图只剩左上角一块，
    # 右侧预览和底部按钮全在画面外（第一次就是这么截废的）。
    sw = a.win.winfo_screenwidth()
    sh = a.win.winfo_screenheight()
    shot_w = min(1300, sw - 60)
    shot_h = min(760, sh - 140)
    L.rebuild(a, 1.0, shot_w, shot_h)
    # 位置也要显式给：rebuild 只改尺寸不改坐标，上一档留下的 (x,y)
    # 可能已经把窗口推到屏幕外，截图时右边就被裁掉了
    a.win.geometry("%dx%d+20+20" % (shot_w, shot_h))
    a.win.update()

    # ---- 真加载一份图纸，看预览出不出图 ----
    src = None
    for cand in (
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "samples"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample"),
            os.path.join(os.path.expanduser("~"), "Desktop")):
        if not os.path.isdir(cand):
            continue
        for fn in sorted(os.listdir(cand)):
            if fn.lower().endswith(".pdf"):
                src = os.path.join(cand, fn)
                break
        if src:
            break

    if src:
        print("\n=== 预览实测：%s" % os.path.basename(src))
        a._add_paths([src])
        a._preview_src(src)
        # 渲染是异步的，给它几轮事件循环
        for _ in range(40):
            a.win.update()
            time.sleep(0.1)
            # 等「图真的贴上去了」，不是等 _count —— _count 只是页数，
            # 渲染失败时它一样会有值，拿它当成功标志会漏掉整类故障
            if a.preview._photo is not None:
                break
        ok = bool(a.preview._count) and a.preview._photo is not None
        print((OK if ok else BAD) + "预览出图（共 %d 页）" % a.preview._count)
        if not ok:
            total += 1
        # 翻一页
        if a.preview._count > 1:
            a.preview.goto(1)
            for _ in range(30):
                a.win.update()
                time.sleep(0.1)
                if a.preview._page == 1:
                    break
            ok2 = a.preview._page == 1
            print((OK if ok2 else BAD) + "翻页到第 2 页")
            if not ok2:
                total += 1
    else:
        print("\n（没找到可用的示例 PDF，跳过出图检查）")

    # ---- 预览联动的三条逻辑 ----
    # 真跑一次翻译要调模型，几分钟且要花额度。这三条是纯状态机，
    # 直接往消息队列里塞事件就能验，和真跑走的是同一条代码路径。
    print("\n=== 预览联动")
    zh = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "samples", "demo-bracket-zh.pdf")
    if os.path.isfile(zh):
        a._preview_src(zh)
        for _ in range(30):
            a.win.update()
            time.sleep(0.05)
            if a.preview._photo is not None:
                break
        ok = a.preview._mode == "src" and a.preview._paths["src"] == zh
        print((OK if ok else BAD) + "载入原文后停在「原文」")
        if not ok:
            total += 1

        # 模拟「这一份翻完了」：worker 发的就是这条消息
        a.msg_q.put(("preview", zh))
        for _ in range(20):
            a.win.update()
            time.sleep(0.05)
            if a.preview._mode == "dst":
                break
        ok = (a.preview._mode == "dst"
              and a.preview._paths.get("dst") == zh
              and zh in a._task_out)
        print((OK if ok else BAD) + "成品消息 → 自动切到「译文」并记账")
        if not ok:
            total += 1

        # 用户手动翻过页之后，再来成品消息不该抢画面
        a._preview_src(zh)
        for _ in range(20):
            a.win.update()
            time.sleep(0.05)
            if a.preview._photo is not None:
                break
        a.preview._notify_user()          # 等价于用户点了一下翻页
        before = a.preview._mode
        a.msg_q.put(("preview", zh))
        for _ in range(15):
            a.win.update()
            time.sleep(0.05)
        ok = a.preview._mode == before
        print((OK if ok else BAD) + "用户手动操作后不抢画面")
        if not ok:
            total += 1

    # ---- Excel 页要收起预览 ----
    print("\n=== 页签切换")
    a._switch_sheet(A.XLS_SHEET)
    a.win.update()
    ok = not a.preview_holder.winfo_ismapped()
    print((OK if ok else BAD) + "切到 Excel 页 → 预览收起")
    if not ok:
        total += 1
    a._switch_sheet(A.PDF_SHEET)
    a.win.update()
    ok = bool(a.preview_holder.winfo_ismapped())
    print((OK if ok else BAD) + "切回 PDF 页 → 预览展开")
    if not ok:
        total += 1

    factor = screen_factor()
    print("\n屏幕换算比 %.3f（全屏物理宽 / Tk 逻辑宽）" % factor)
    shoot(a.win, "_ui_new_main.png", factor)

    # ---- 反馈窗 ----
    a._open_feedback()
    for _ in range(15):
        a.win.update()
        time.sleep(0.06)
    if a._fb_dlg is not None:
        print("\n=== 反馈窗")
        try:
            a._fb_dlg.win.update()
            time.sleep(0.3)
            shoot(a._fb_dlg.win, "_ui_new_feedback.png", factor)
            print("  已截图 _ui_new_feedback.png")
            # 1.3.17 起窗口只剩一个「发送报告」按钮：
            # 没有描述框、没有勾选项，点下去就是打包 + 投递。
            # 这里验的是「点一下能出包」，不再往 desc 里填字。
            a._fb_dlg._send()
            for _ in range(60):
                a.win.update()
                time.sleep(0.1)
                if a._fb_dlg.zip_path:
                    break
            if a._fb_dlg.zip_path:
                size = os.path.getsize(a._fb_dlg.zip_path) / 1024.0
                print(OK + "诊断包已生成 %.0f KB" % size)
                print("    %s" % a._fb_dlg.zip_path)
            else:
                print(BAD + "诊断包没有生成")
                try:
                    print("    当前提示：%s" % a._fb_dlg.lbl_result.cget("text"))
                except Exception:
                    pass
                total += 1
        except Exception as exc:
            print(BAD + "反馈窗检查异常：%s" % exc)
            total += 1
        try:
            a._fb_dlg._close()
        except Exception:
            pass

    print("\n==== 失败项合计：%d ====" % total)
    try:
        a.win.destroy()
    except Exception:
        pass
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
