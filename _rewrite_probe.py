# -*- coding: utf-8 -*-
"""探测页眉位置到底被登记了几次、每次的框在哪。

背景：11-26 的真实输出里，每页页眉都叠着两版文字
（6.0pt「询价 — DES 围栏底座配重 18.14kg（」压在 6.8pt
「询价一DES围栏底座配重18.14kg（修订C）」上），14 处叠字里 10 处是它。
要分清是「一条记录被写了两遍」还是「同一位置登记了两条记录」，
只能看 fixmap。

用法：py -3.14 _rewrite_probe.py <源PDF> [页号，默认1]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import pdf_engine as PE
from _text_baseline import fake_translate_batch


def main():
    src = sys.argv[1]
    pno = int(sys.argv[2]) if len(sys.argv) > 2 else 1

    # 只取一页，省时间
    tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_probe_p.pdf")
    d = pymupdf.open(src)
    one = pymupdf.open()
    one.insert_pdf(d, from_page=pno - 1, to_page=pno - 1)
    one.save(tmp)
    one.close()
    d.close()

    st = {}
    PE.process_pdf(tmp, tmp.replace(".pdf", "_out.pdf"), None,
                   render_preview=False, translate_batch=fake_translate_batch,
                   scan_images=False, stats_out=st, unit_mode="metric",
                   verify=True, dst_lang="zh", src_lang="en")
    rep = st.get("review")
    fm = getattr(rep, "fixmap", {}) or {}
    print("登记记录 %d 组，合计 %d 条" % (len(fm), sum(len(v) for v in fm.values())))
    bars = []
    for (p, key), recs in fm.items():
        for r in recs:
            rect = r.get("rect") if isinstance(r, dict) else None
            if rect is None:
                continue
            y = getattr(rect, "y0", None)
            if y is not None and y < 40:          # 页眉带
                bars.append((p, round(y, 1), str(r.get("text"))[:34],
                             r.get("kind"), len(recs)))
    print("\n页眉带（y<40pt）的登记：")
    for b in sorted(bars):
        print("  p%s y=%s kind=%s 组内%d条  %s" % (b[0], b[1], b[3], b[4], b[2]))
    if not bars:
        print("  （无）")

    out = tmp.replace(".pdf", "_out.pdf")
    doc = pymupdf.open(out)
    sp = []
    for b in doc[0].get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            for s in l.get("spans", []):
                if s["text"].strip() and s["bbox"][1] < 40:
                    sp.append((round(s["bbox"][0], 1), round(s["bbox"][1], 1),
                               round(s["size"], 1), s["text"][:40]))
    print("\n输出页眉带实际文字（%d 条）：" % len(sp))
    for x in sp:
        print("  x=%s y=%s sz=%s %s" % x)
    doc.close()
    for f in (tmp, out):
        if os.path.exists(f):
            os.remove(f)


if __name__ == "__main__":
    main()
