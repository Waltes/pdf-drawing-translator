# -*- coding: utf-8 -*-
"""
查「页 11 译文小到看不见」的字号来源。

不打接口、不改产品代码：只把定制版的严格原位分支强制打开，
用假翻译把英文按截图里实际出现的写法塞进去，然后记录
`_plan_strict` 对每一条给出的字号，以及它为什么一路判「放不下」。

    python _probe_p11_size.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import edition, image_text as IT, layout, pdf_engine as PE
from core import typography

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
PNO = 11

# 强制定制版的严格原位分支（当前工作区 edition.json 是 standard）
edition.strict_layout = lambda: True

# 截图里实际写出来的英文，长度必须与生产一致，否则量出来的宽度不作数
FAKE = {
    "8.3公斤/块": "8.3kg/BLOCK",
    "10毫米厚白板*66块": "10mm THICK WHITEBOARD * 66 PIECES",
}


def fake(text, lang):
    return FAKE.get(text.strip(), text)


rows = []
orig = IT._plan_strict


def spy(c, out, font, want_ink, fill, space, untranslated):
    res = orig(c, out, font, want_ink, fill, space, untranslated)
    r = c["rect"]
    base = typography.size_for_ink(font, out, want_ink)
    got = res[3] if res else None
    row = {
        "src": c["text"], "out": out, "base": base, "got": got,
        "ratio": (got / base) if (got and base) else None,
        "ink": want_ink, "rect": tuple(round(v, 1) for v in r),
        "fill": tuple(round(v, 1) for v in fill),
        "cls": c.get("cls_ink"), "vert": bool(c.get("vertical")),
        "ang": c.get("angle") or 0, "lines": (len(res[5]) if res and res[5] else 0),
    }
    # 若缩过字号，把「在高一档字号下到底卡在哪」逐项查出来
    if got and base and got < base * 0.95 and space is not None and not row["vert"]:
        s2 = got / 0.85
        w2 = font.text_length(out, fontsize=s2)
        b2 = r.y1 - s2 * typography.DESCENDER
        box2 = IT._box_from(r.x0, b2, s2, w2, 1)
        probe = pymupdf.Rect(box2.x0 - layout.EXTRA_CLEAR,
                             box2.y0 - layout.EXTRA_CLEAR,
                             box2.x1 + layout.EXTRA_CLEAR,
                             box2.y1 + layout.EXTRA_CLEAR)
        hit = [tuple(round(v, 1) for v in rv) for rv in space._reserved
               if probe.intersects(rv)]
        row["diag"] = {
            "big_size": round(s2, 2), "big_w": round(w2, 1),
            "room": round(space.clear_width(
                pymupdf.Rect(r.x0, r.y1 - base * typography.INK_TOP, r.x1,
                             r.y1 + base * typography.DESCENDER),
                max(space.frame.x1 - r.x0, r.width), ignore=fill), 1),
            "frame_in": space.frame.contains(box2),
            "occ": round(space.occupied_ratio(probe, ignore=fill), 3),
            "tol": layout.CLEAR_TOL,
            "reserved_hit": hit[:4],
            "n_reserved": len(space._reserved),
        }
    rows.append(row)
    return res


IT._plan_strict = spy

# 只跑这一页
d = pymupdf.open(SRC)
one = pymupdf.open()
one.insert_pdf(d, from_page=PNO - 1, to_page=PNO - 1)
tmp_in = os.path.join(os.path.dirname(__file__), "_p11_in.pdf")
one.save(tmp_in)
one.close()
d.close()

st = {}
PE.process_pdf(tmp_in, os.path.join(os.path.dirname(__file__), "_p11_out.pdf"),
               fake, stats_out=st, unit_mode="metric", render_preview=False,
               ocr_full_pages=True, verify=False, dst_lang="en")

print("\n%-22s %-34s %6s %6s %6s %5s %s"
      % ("原文", "译文", "字号", "应得", "比例", "行数", "框"))
for row in sorted(rows, key=lambda x: (x["ratio"] if x["ratio"] else 9)):
    print("%-22s %-34s %6s %6s %6s %5d %s"
          % (row["src"][:22], (row["out"] or "")[:34],
             "%.2f" % row["got"] if row["got"] else "-",
             "%.2f" % row["base"],
             "%.2f" % row["ratio"] if row["ratio"] else "-",
             row["lines"], row["rect"]))

print("\n=== 缩过字号的条目，查卡在哪 ===")
for row in rows:
    if "diag" not in row:
        continue
    print("\n[%s] → %s" % (row["src"], row["out"]))
    print("   原框 %s  盖字框 %s" % (row["rect"], row["fill"]))
    print("   实际 %.2fpt / 应得 %.2fpt" % (row["got"], row["base"]))
    for k, v in row["diag"].items():
        print("   %-13s %s" % (k, v))

print("\n未译 %d 条: %s" % (len(st.get("untranslated") or []),
                          [u[1][:18] for u in (st.get("untranslated") or [])][:6]))
