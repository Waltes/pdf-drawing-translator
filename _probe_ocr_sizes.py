# -*- coding: utf-8 -*-
"""看转曲图纸某一页「每条标注写出来多大字」。

走的是真实 OCR + 真实翻译（译文按原文缓存，第二次跑不再调接口），
所以看到的就是客户拿到的字号。

用法：
  _probe_ocr_sizes.py <源PDF> <页码从1起> [--fresh]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import image_text as IT
from core import pdf_engine as PE
from core.translate import Translator

HERE = os.path.dirname(os.path.abspath(__file__))
BAK = os.path.join(os.environ["APPDATA"], "PDFDrawingTranslator",
                   "config.bak.json")

src, pno = sys.argv[1], int(sys.argv[2])
cache_path = os.path.join(HERE, "_ocr_cache_%s_p%d.json"
                          % (os.path.basename(src).split(".")[0][:16], pno))
cache = {}
if os.path.exists(cache_path) and "--fresh" not in sys.argv:
    cache = json.load(open(cache_path, encoding="utf-8"))

cfg = json.load(open(BAK, encoding="utf-8"))
tr = Translator(cfg)
tr.set_direction("zh", "en", units="metric", doc_type="drawing", save=False)


def real_batch(items):
    need = [it for it in items if it[0] not in cache]
    if need:
        outs = tr.translate_many(need)
        for it, o in zip(need, outs):
            cache[it[0]] = o
        json.dump(cache, open(cache_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    return [cache.get(it[0], it[0]) for it in items]


# 单页副本：只想看这一页，整份 8 页跑一次要四分钟
d = pymupdf.open(src)
one = pymupdf.open()
one.insert_pdf(d, from_page=pno - 1, to_page=pno - 1)
tmp_in = os.path.join(HERE, "_one_in.pdf")
tmp_out = os.path.join(HERE, "_one_out.pdf")
one.save(tmp_in)
one.close()
d.close()

rows = []
orig = IT.paint_plans


def spy(page, plans, *a, **kw):
    for p in plans or []:
        if not p:
            continue
        c, out = p[0], p[1]
        place = p[7] if len(p) > 7 and p[7] is not None else c["rect"]
        rows.append({
            "src": c.get("text") or "",
            "out": out,
            "size": p[3],
            "ink": c.get("ink_h") or 0.0,
            "rect": (round(c["rect"].x0,1), round(c["rect"].y0,1),
                     round(c["rect"].x1,1), round(c["rect"].y1,1)),
            "w": c["rect"].width,
            "h": c["rect"].height,
            "ang": c.get("angle") or 0.0,
            "vert": bool(c.get("vertical")),
            "cls": c.get("cls_ink"),
            "lines": len(p[5] or []),
            "place_h": place.height,
        })
    return orig(page, plans, *a, **kw)


IT.paint_plans = spy
st = {}
PE.process_pdf(tmp_in, tmp_out, None, translate_batch=real_batch,
               scan_images=True, ocr_full_pages=True, render_preview=False,
               stats_out=st, unit_mode="metric",
               src_lang="zh", dst_lang="en", verify=False)

print("\n%-30s %-30s %6s %6s %6s %4s %4s %s"
      % ("原文", "译文", "字号", "墨迹高", "类高", "行数", "斜", "框"))
for r in sorted(rows, key=lambda x: -x["size"]):
    print("%-30s %-30s %6.2f %6.1f %6s %4d %4s %s%s"
          % (r["src"][:30], (r["out"] or "")[:30], r["size"], r["ink"],
             "%.1f" % r["cls"] if r["cls"] else "-", r["lines"],
             "%.0f" % r["ang"] if r["ang"] else "-", r["rect"],
             " 竖" if r["vert"] else ""))

sizes = [round(r["size"], 1) for r in rows]
uniq = sorted(set(sizes))
print("\n共 %d 条，字号 %d 种：%s" % (len(rows), len(uniq), uniq))
print("未译 %s：%s" % (len(st.get("untranslated") or []),
                      [u[1][:20] for u in (st.get("untranslated") or [])][:5]))
