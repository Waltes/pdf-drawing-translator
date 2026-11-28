# -*- coding: utf-8 -*-
"""
同语种方向（只换单位、不换语言）的单位换算回归。

验的是这条业务：客户要一份「英文图纸、公制尺寸」的版本 ——
界面选「源语言：自动识别 / 目标语言：英文 / 单位：公制」，语言一个字不动，
只把 25 lb 换成 11.34kg。反方向（公制图出英制版）同理。

为什么单独一份脚本：
    自检（app.py --selftest）把 AI 和在线通道全关了，取不到译文的条目会被
    判成漏译并清空，换算跟着被跳过 —— 它测不出这条链路，
    「只换单位」的样本在自检里永远是红的（那是样例的问题，不是产品的问题）。
    这里不依赖任何翻译通道，纯本地判定。

历史缺陷（2026-11-29 修）：
    translate_many 里「原样退回且原文有实词 = 没翻成」这条清空判断，
    把同语种方向的每一条带词标注都清空了 —— 同语种本来就不翻，通道必然
    原样退回，长得跟接口挂了完全一样。清空即 continue，单位换算全被跳过。
    结果是「一半换成 mm、一半还是英寸，单位声明还写着 mm」的矛盾文件。
    同一处还让「公制图出英制版」整个失效（单位声明栏从来不改写）。

用法：
    python _check_unit_same_lang.py
"""
import os
import sys
import tempfile

sys.path.insert(0, ".")

import pymupdf

from core import pdf_engine
from core.translate import Translator

FAILS = []


def check(name, ok, detail=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name + ("  | " + str(detail) if detail else ""))
    if not ok:
        FAILS.append(name)


def tr_of(src, dst, units):
    """不依赖任何翻译通道的翻译器：AI 关、在线关。"""
    return Translator({"online_fallback": False,
                       "llm": {"enabled": False},
                       "translate": {"src": src, "dst": dst, "units": units}})


def pdf_with(body, decl=None, decl_font=None):
    """造一份单页 PDF：一行正文 + 可选的单位声明格。"""
    tmp = tempfile.mkdtemp(prefix="unit_")
    src = os.path.join(tmp, "s.pdf")
    d = pymupdf.open()
    p = d.new_page(width=420, height=300)
    p.insert_text((40, 60), body, fontsize=12)
    if decl:
        p.insert_text((40, 90), "UNITS", fontsize=9)
        if decl_font:
            p.insert_text((40, 104), decl, fontsize=9, fontname=decl_font)
        else:
            p.insert_text((40, 104), decl, fontsize=9)
    d.save(src)
    d.close()
    return tmp, src


def run(src, dst_pdf, translator, mode):
    st = {}
    pdf_engine.process_pdf(src, dst_pdf, None, render_preview=False,
                           translate_batch=translator.translate_many,
                           scan_images=False, stats_out=st,
                           unit_mode=mode, verify=False)
    d = pymupdf.open(dst_pdf)
    text = d[0].get_text()
    d.close()
    return text, st


# ---------------------------------------------------------------- 1 同语种文本层
print("[1] 同语种方向的文本层换算（auto → en，公制）")
t = tr_of("auto", "en", "metric")
cases = [("Panel 25 lb", "11.34kg", "Panel"),          # 带实词：语言不动、单位换
         ("Bracket 2000mm wide", "2000mm", "Bracket"),  # 已经是公制：原样
         ("3/4\"", "19.05mm", None)]                    # 纯尺寸
for src_txt, want, keep in cases:
    out = t.translate_many([(src_txt, "en")])[0]
    check("%s → %s" % (src_txt, want), want in out, repr(out))
    if keep:
        check("  英文词保留 %s" % keep, keep in out, repr(out))

# ---------------------------------------------------------------- 2 反方向
print("[2] 同语种方向的文本层换算（auto → en，英制）")
t2 = tr_of("auto", "en", "imperial")
out = t2.translate_many([("Bracket 2000mm wide", "en")])[0]
check('2000mm → 78.74"', '78.74"' in out, repr(out))
check("  英文词保留 Bracket", "Bracket" in out, repr(out))

# ---------------------------------------------------------------- 3 不该被顺手放过
print("[3] 该翻的还是要翻、该清的还是要清（不能因为这次改动放宽）")
t3 = tr_of("auto", "zh", "metric")
check("en→zh 无通道时仍判漏译", t3.translate_many([("Brass bushing", "en")])[0] == "",
      repr(t3.translate_many([("Brass bushing", "en")])[0]))
check("纯尺寸仍然本地换算", t3.translate_many([("4\"", "en")])[0] == "101.60mm",
      repr(t3.translate_many([("4\"", "en")])[0]))
# 源语言选英、来了中文标注：按设计不翻，原文要保住（原先会被清空）
zh_out = t3.translate_many([("支架 25 英寸", "zh")])[0]
check("源语言过滤的中文标注保住原文", "支架" in zh_out, repr(zh_out))

# ---------------------------------------------------------------- 4 整链路 + 单位声明
print("[4] 整链路：改用单位声明格")
tmp, src = pdf_with('Bracket 2000mm wide', decl="mm")
text, st = run(src, os.path.join(tmp, "o1.pdf"), tr_of("auto", "en", "imperial"), "imperial")
check('正文 2000mm → 78.74"', '78.74"' in text, text.replace("\n", " | ")[:60])
check("单位声明改写 1 处", st.get("unit_decl_fixed", 0) == 1, st.get("unit_decl_fixed"))
check("声明格写成 INCHES", "INCHES" in text, text.replace("\n", " | ")[:60])

tmp, src = pdf_with('Bracket 4" wide', decl="inch")
text, st = run(src, os.path.join(tmp, "o2.pdf"), tr_of("auto", "zh", "metric"), "metric")
check("公制方向：声明格写成 毫米", st.get("unit_decl_fixed", 0) == 1 and "毫米" in text,
      text.replace("\n", " | ")[:60])

# 中文声明格（英寸→毫米）用中文字体写，否则样本自己就是乱码
tmp, src = pdf_with('Bracket 4" wide', decl="英寸", decl_font="china-s")
text, st = run(src, os.path.join(tmp, "o3.pdf"), tr_of("auto", "zh", "metric"), "metric")
check("中文声明格 英寸 → 毫米", st.get("unit_decl_fixed", 0) == 1 and "毫米" in text,
      text.replace("\n", " | ")[:60])

print()
if FAILS:
    print("失败 %d 项：" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过")
