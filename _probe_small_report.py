# -*- coding: utf-8 -*-
"""验「字号偏小」这条记录真的从排版一路走到统计里。

把 paint_plans 收到的计划里那条「偏小」标记强制打开（只影响报告，不影响写什么），
然后看 stats["small_text"] 有没有收到这两条。没有这条链，客户就永远看不到提示。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import edition, image_text as IT, pdf_engine as PE

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
HERE = os.path.dirname(os.path.abspath(__file__))

edition.strict_layout = lambda: True

FAKE = {
    "8.3公斤/块": "8.3kg/BLOCK",
    "10毫米厚白板*66块": "10mm THICK WHITEBOARD * 66 PIECES",
}


def fake(text, lang):
    return FAKE.get(text.strip(), text)


orig = IT.paint_plans


def spy(page, plans, report=None):
    """把第七条（偏小）强制成 True，其余原样 —— 只动报告口径"""
    forced = []
    for p in plans or []:
        if p and p[0].get("text") in FAKE:
            p = tuple(list(p[:6]) + [True] + list(p[7:]))
        forced.append(p)
    return orig(page, forced, report)


IT.paint_plans = spy

d = pymupdf.open(SRC)
one = pymupdf.open()
one.insert_pdf(d, from_page=10, to_page=10)
tmp_in = os.path.join(HERE, "_small_in.pdf")
one.save(tmp_in)
one.close()
d.close()

st = {}
PE.process_pdf(tmp_in, os.path.join(HERE, "_small_out.pdf"), fake,
               stats_out=st, unit_mode="metric", render_preview=False,
               ocr_full_pages=True, verify=False, dst_lang="en")

got = st.get("small_text") or []
print("\nsmall_text 条数：%d" % len(got))
for pg, src_t, dst_t in got:
    print("  第 %s 页  %s → %s" % (pg, src_t, dst_t))

print("\n结论：%s" % ("链通了" if len(got) >= 2 else "没收到 —— 报告链断了"))
