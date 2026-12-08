# -*- coding: utf-8 -*-
"""
设置窗三页的布局与配置往返检查。

加了「问题反馈」这一页之后，有三件事必须实测，代码里看不出来：

1. **三页内容都不能被卡片裁掉。** 卡片是 Canvas，不会因内容变多自动变高；
   窗口高度又得按「最高的那一页」定（_fit_height 取 max）。少算一页，
   切过去时最后几行字段就在卡片外面 —— 而这种裁切不报错，只是看不见。
2. **上传地址要能存进去、读回来。** 存不进去的话用户填完白填，
   下次打开又是空的，反馈还是会变成「手动发文件」。
3. **每页的动作条都要在窗口里。** 动作条是共用的，按页换按钮；
   某一页少挂一个按钮，那页就只剩「保存并关闭」，看着像功能没做。

跑法：
    python _ui_check_settings.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

from PIL import ImageGrab                                  # noqa: E402

import app as A                                            # noqa: E402

OK = "  ok"
BAD = "  ✗ "

PAGES = (("api", "AI 接口"), ("look", "外观"), ("fb", "问题反馈"))


def main():
    a = A.App()
    d = A.SettingsDialog(a)
    a.win.update()

    factor = 1.0
    try:
        factor = ImageGrab.grab().size[0] / float(a.win.winfo_screenwidth())
    except Exception:
        pass

    total = 0
    print("=== 三页布局")
    for key, label in PAGES:
        d._show_tab(key)
        for _ in range(8):
            d.win.update()
            time.sleep(0.04)
        card = getattr(d, "_card_" + key, None)
        if card is None:
            print(BAD + "%s：找不到卡片对象" % label)
            total += 1
            continue
        body_need = card.body.winfo_reqheight()
        card_avail = card.body.winfo_height()
        # 差 2 像素以内算正常（Tk 的行高取整）
        fits = body_need <= card_avail + 2
        print((OK if fits else BAD) + "%s：内容需要 %d，卡片给了 %d"
              % (label, body_need, card_avail))
        if not fits:
            total += 1

        # 动作条：至少有一个按钮且完整在窗口内
        act = getattr(d, "act_" + key, None)
        win_bot = d.win.winfo_rooty() + d.win.winfo_height()
        visible = bool(act is not None and act.winfo_ismapped()
                       and act.winfo_rooty() + act.winfo_height() <= win_bot)
        print((OK if visible else BAD) + "%s：动作条在窗内" % label)
        if not visible:
            total += 1

        # 截图留档
        try:
            x = int(d.win.winfo_rootx() * factor)
            y = int(d.win.winfo_rooty() * factor)
            w = int(d.win.winfo_width() * factor)
            h = int(d.win.winfo_height() * factor)
            ImageGrab.grab(bbox=(x, y, x + w, y + h)).save("_set_%s.png" % key)
        except Exception:
            pass

    # ---- 上传地址往返 ----
    print("\n=== 上传地址往返")
    d._show_tab("fb")
    d.win.update()
    probe = "https://example.invalid/upload"
    d.ent_fb.delete(0, "end")
    d.ent_fb.insert(0, probe)
    cfg = d._collect()
    got = (cfg.get("feedback") or {}).get("upload_url")
    ok = got == probe
    print((OK if ok else BAD) + "填了地址 → 配置里带上（%s）" % (got or "空"))
    if not ok:
        total += 1

    # 清空要能落成空串，而不是把整段 feedback 删掉
    d.ent_fb.delete(0, "end")
    cfg = d._collect()
    ok = isinstance(cfg.get("feedback"), dict) and \
        cfg["feedback"].get("upload_url") == ""
    print((OK if ok else BAD) + "留空 → 存成空串（不是删键）")
    if not ok:
        total += 1

    print("\n==== 失败项合计：%d ====" % total)
    try:
        d._close()
    except Exception:
        pass
    try:
        a.win.destroy()
    except Exception:
        pass
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
