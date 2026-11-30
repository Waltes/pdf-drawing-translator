# -*- coding: utf-8 -*-
"""看直径符号到底断在哪一环：是形状没判出来，还是判出来了被位置闸门挡住。

用法：
  _probe_dia.py "<源PDF>" <页码从1起>
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf

from core import glyphs
from core import pdf_engine as PE

src, pno = sys.argv[1], int(sys.argv[2])

_orig_judge = glyphs._judge
_orig_apply = glyphs._apply


def judge(cv, np, page, box, h_ref_pt):
    ok, why, ch = _orig_judge(cv, np, page, box, h_ref_pt)
    if ok:
        print("  [形状命中] %s  框=(%.1f,%.1f)-(%.1f,%.1f)"
              % (why, box.x0, box.y0, box.x1, box.y1))
    return ok, why, ch


def apply(out, pos, ch):
    r = _orig_apply(out, pos, ch)
    print("  [落位] %-28r pos=%d -> %r %s"
          % (out, pos, r[0], "补上" if r[1] else "没补"))
    return r


glyphs._judge = judge
glyphs._apply = apply


def fake(items):
    return [t for t, _ in items]


d = pymupdf.open(src)
one = pymupdf.open()
one.insert_pdf(d, from_page=pno - 1, to_page=pno - 1)
fn = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_dia_in.pdf")
one.save(fn)
one.close()
d.close()

print("=== 第 %d 页 ===" % pno)
PE.process_pdf(fn, fn.replace("_dia_in", "_dia_out"), None,
               translate_batch=fake, scan_images=True, ocr_full_pages=True,
               render_preview=False, stats_out={}, unit_mode="metric",
               src_lang="zh", dst_lang="en", verify=False)
