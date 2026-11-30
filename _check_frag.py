# -*- coding: utf-8 -*-
"""量「一句话被 OCR 切碎成几条」的规模 —— 上下文误差的主要来源。

不翻译、不渲染，只跑 OCR + 现有合并判据（_merge_split_labels），
比较合并前后的条数：差多少条，就是多少条译文只拿到半句上下文。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import pymupdf

from core import image_text as IT

DESK = r"C:\Users\stanl\Desktop"
TARGETS = [
    "3.05米护栏托盘示意图2026-11-10.pdf",
    "3.05米黑色护栏示意图汇总2026-11-18.pdf",
    "斜撑底座示意图2026-11-15(1).pdf",
    "新储物柜示意图2025-12-19.pdf",
    "无侧板分体地毯托盘示意图2026-11-19.pdf",
]


def find(name):
    """图纸可能在桌面根上，也可能在它自己的子目录里。"""
    p = os.path.join(DESK, name)
    if os.path.exists(p):
        return p
    for dp, _dn, fn in os.walk(DESK):
        if dp.count(os.sep) - DESK.count(os.sep) > 2:
            continue
        if name in fn:
            return os.path.join(dp, name)
    return None


def main():
    ocr = IT._get_ocr()
    tmp = os.path.join(IT.DATA_DIR, "_ocr_tmp.png")
    total = merged_total = 0
    samples = []
    for name in TARGETS:
        src = find(name)
        if not src:
            print("缺文件:", name)
            continue
        doc = pymupdf.open(src)
        for pno, page in enumerate(doc):
            clip = pymupdf.Rect(0, 0, page.rect.width, page.rect.height)
            zoom = IT.ZOOM_LARGE if clip.width * clip.height > IT.LARGE_AREA else IT.ZOOM
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n)
            rgb = (arr[:, :, :3] if pix.n >= 3 else np.repeat(arr[:, :, :1], 3, axis=2)).astype(int)
            pix.save(tmp)
            result, _ = ocr(tmp)
            cands = []
            for item in (result or []):
                box, raw, score = item[0], item[1], item[2]
                try:
                    score = float(score)
                except Exception:
                    score = 0.0
                if score < IT.MIN_CONF:
                    continue
                text = IT.fix_dia_symbols(IT.fix_ocr_spacing(IT.clean_ocr_text(raw)))
                if not text or IT.ocr_lang(text) == "none":
                    continue
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                r = pymupdf.Rect(clip.x0 + min(xs) / zoom, clip.y0 + min(ys) / zoom,
                                 clip.x0 + max(xs) / zoom, clip.y0 + max(ys) / zoom)
                h, ib = IT._measure_ink_h(rgb, clip, r, zoom)
                cands.append({"text": text, "rect": r, "ink_h": h, "ink_box": ib,
                              "angle": IT._quad_angle(box), "hint": IT.ocr_lang(text)})
            cands = IT._drop_shadow_chars(cands)
            before = len(cands)
            after = IT._merge_split_labels(cands)
            total += before
            merged_total += len(after)
            print("  %-26s p%-2d  %3d 条 -> %2d 条（缩 %d）" %
                  (name[:26], pno + 1, before, len(after), before - len(after)))
            # 记录下来看看合出来的是什么句子
            for m in after:
                if len(m["text"]) >= 14 and ("，" in m["text"] or "：" in m["text"] or "," in m["text"]):
                    samples.append((name, pno + 1, m["text"]))
        doc.close()

    print("\n合计 %d 条，按现有判据能并成 %d 条 —— 也就是说有 %d 条（%.0f%%）"
          "在送翻译时只拿到半句上下文。"
          % (total, merged_total, total - merged_total,
             100.0 * (total - merged_total) / max(total, 1)))
    print("\n合并后的长句样本（这些本来是好几条各翻各的）：")
    for name, pno, t in samples[:14]:
        print("  p%-2d %s" % (pno, t[:76]))


if __name__ == "__main__":
    main()
