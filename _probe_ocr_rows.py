# -*- coding: utf-8 -*-
"""看整页 OCR 到底切成了几条，谁被「长度<2」扔掉了。

客户报：译文里 GALV 下方残留一个小空心圈。怀疑是 OCR 把原文标点切成
独立一条，程序按 len(text) < 2 跳过 —— 不翻译也不涂白，原文墨迹留在页上。

本探针只打印，不改任何东西：
  · 全页 OCR 的每一条（含被跳过的），带 pt 坐标、字数、判定结果
  · 单独标出「1 个字符」和「不含数字/字母」的条目
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf

from core import image_text as IT


def main(src, pno):
    doc = pymupdf.open(src)
    page = doc[pno - 1]
    # force_full：转曲图纸整页当一个位图
    regions = IT.find_image_regions(page, force_full=True)
    print("regions:", [(round(r.x0), round(r.y0), round(r.x1), round(r.y1)) for r in regions])
    np = IT._numpy()
    ocr = IT._get_ocr()
    tmp = os.path.join(IT.DATA_DIR, "_ocr_tmp.png")
    rows = []
    for clip in regions:
        zoom = IT.ZOOM_LARGE if clip.width * clip.height > IT.LARGE_AREA else IT.ZOOM
        print("clip", [round(v, 1) for v in clip], "zoom", zoom)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)
        pix.save(tmp)
        result, _ = ocr(tmp)
        for item in (result or []):
            box, raw, score = item[0], item[1], item[2]
            try:
                score = float(score)
            except Exception:
                score = 0.0
            text = IT.fix_dia_symbols(IT.fix_ocr_spacing(IT.clean_ocr_text(raw)))
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            r = pymupdf.Rect(clip.x0 + min(xs) / zoom, clip.y0 + min(ys) / zoom,
                             clip.x0 + max(xs) / zoom, clip.y0 + max(ys) / zoom)
            hint = IT.ocr_lang(text)
            skip = (not text) or hint == "none" or len(text) < 2
            rows.append((r, text, score, hint, skip))
    rows.sort(key=lambda t: (round(t[0].y0), t[0].x0))
    print("\n%-34s %6s %6s %6s %6s %5s %-5s %s" %
          ("识别文本", "x0", "y0", "x1", "y1", "conf", "lang", "处置"))
    for r, text, score, hint, skip in rows:
        mark = "跳过" if skip else "翻译"
        print("%-34r %6.1f %6.1f %6.1f %6.1f %5.2f %-5s %s" %
              (text, r.x0, r.y0, r.x1, r.y1, score, hint, mark))
    print("\n共 %d 条，被跳过 %d 条" % (len(rows), sum(1 for x in rows if x[4])))
    # 重点：y 550..600 这块（客户截图位置）
    print("\n=== y 在 545..600 的条目（客户截图那段）===")
    for r, text, score, hint, skip in rows:
        if r.y1 < 545 or r.y0 > 600:
            continue
        print("%-30r x=%.1f..%.1f y=%.1f..%.1f conf=%.2f %s" %
              (text, r.x0, r.x1, r.y0, r.y1, score, "跳过" if skip else "翻译"))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2)
