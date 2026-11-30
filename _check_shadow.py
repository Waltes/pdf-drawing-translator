# -*- coding: utf-8 -*-
"""量两条新规则的影响面：重影裁字（_drop_shadow_chars）与段末句号剥离。

只做测量，不改文件、不翻译、不渲染 —— 目的是在批量图纸上确认：
  · 重影裁字只挑到「同一个汉字被前后两条各认一次」，没有误裁正常紧排的词；
  · 段末句号只在真末尾才剥，没有把小数或缩写里的点碰掉。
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
    shadow, stops, total = [], [], 0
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
                plain = IT.clean_ocr_text(raw)
                text = IT.fix_dia_symbols(IT.fix_ocr_spacing(plain))
                if not text or IT.ocr_lang(text) == "none":
                    continue
                if plain != (raw or "").strip():
                    stops.append((name, pno + 1, (raw or "").strip(), plain))
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                r = pymupdf.Rect(clip.x0 + min(xs) / zoom, clip.y0 + min(ys) / zoom,
                                 clip.x0 + max(xs) / zoom, clip.y0 + max(ys) / zoom)
                h, ib = IT._measure_ink_h(rgb, clip, r, zoom)
                cands.append({"text": text, "rect": r, "ink_h": h, "ink_box": ib,
                              "angle": IT._quad_angle(box)})
            total += len(cands)
            # 调用前留快照：_drop_shadow_chars 是原地改，不拍就比不出来了
            snap = [(id(c), c["text"], round(c["rect"].x1, 2), c["ink_h"]) for c in cands]
            after = IT._drop_shadow_chars(cands)
            alive = {id(c) for c in after}
            for cid, txt, x1, h in snap:
                cur = next((c for c in after if id(c) == cid), None)
                if cur is None:
                    shadow.append((name, pno + 1, "整条删除", txt, "", 0, x1))
                elif cur["text"] != txt:
                    shadow.append((name, pno + 1, "裁末字", txt, cur["text"],
                                   cur["rect"].x1 - x1, h))
            print("  完成 %s p%d（%d 条 -> %d 条）" % (name, pno + 1, len(cands), len(after)))
        doc.close()

    print("\n共测条目 %d" % total)
    print("\n段末句号被剥掉的 %d 条" % len(stops))
    for name, pno, a, b in stops:
        print("   %-24s p%-3d %r -> %r" % (name[:24], pno, a, b))
    print("\n重影被裁的 %d 条" % len(shadow))
    print("%-24s %3s %-8s %-28s %-28s %7s %6s" %
          ("文件", "页", "动作", "原文本", "新文本", "框收窄", "字高"))
    for name, pno, act, a, b, dx, h in shadow:
        print("%-24s %3d %-8s %-28r %-28r %7.2f %6.2f" %
              (name[:24], pno, act, a[:28], b[:28], -dx, h))


if __name__ == "__main__":
    main()
