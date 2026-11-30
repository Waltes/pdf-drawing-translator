# -*- coding: utf-8 -*-
"""量「框外探尾」这条改动的影响面：哪些条目的涂白范围被拉宽了、拉多宽。

只做测量，不改文件、不翻译、不渲染输出 —— 目的是在批量图纸上确认
_ink_tail 只挑到行末标点，没有顺着剖线一路拉出去。

判据对比：
  · 关掉探尾（INK_TAIL_REACH=0）时的 ink_box
  · 打开探尾后的 ink_box
两者之差就是这条改动吃掉的范围。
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
    hits = []          # (文件, 页, 文本, 左侧扩, 右侧扩, 字高, 框)
    total = 0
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
            rows = []
            for item in (result or []):
                box, raw, score = item[0], item[1], item[2]
                try:
                    score = float(score)
                except Exception:
                    score = 0.0
                if score < IT.MIN_CONF:
                    continue
                text = IT.fix_dia_symbols(IT.fix_ocr_spacing(IT.clean_ocr_text(raw)))
                if not text or IT.ocr_lang(text) == "none" or len(text) < 2:
                    continue
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                r = pymupdf.Rect(clip.x0 + min(xs) / zoom, clip.y0 + min(ys) / zoom,
                                 clip.x0 + max(xs) / zoom, clip.y0 + max(ys) / zoom)
                rows.append((text, r))
            # 先把这一页的框都收齐，才能判断「扩出去的那几pt有没有压到邻条」
            for idx, (text, r) in enumerate(rows):
                total += 1
                h, on = IT._measure_ink_h(rgb, clip, r, zoom)
                keep = IT.INK_TAIL_REACH
                IT.INK_TAIL_REACH = 0.0
                try:
                    _h2, off = IT._measure_ink_h(rgb, clip, r, zoom)
                finally:
                    IT.INK_TAIL_REACH = keep
                if off is None or on is None:
                    continue
                dx0 = off.x0 - on.x0
                dx1 = on.x1 - off.x1
                if dx0 > 1.0 or dx1 > 1.0:
                    # 扩出去的部分有没有切进别的标注框
                    bitten = []
                    for j, (_t2, r2) in enumerate(rows):
                        if j == idx:
                            continue
                        hit = on & r2
                        if hit.is_empty or hit.width <= 1.0:
                            continue
                        # 只在「扩展出来的那段」里才算数
                        grown = pymupdf.Rect(r.x0, r.y0, r.x1, r.y1)
                        if hit.width > 0 and (hit.x1 > r.x1 + 0.5 or hit.x0 < r.x0 - 0.5):
                            bitten.append("%s(%.1fpt)" % (_t2[:12], hit.width))
                    hits.append((name, pno + 1, text, dx0, dx1, h, r, bitten))
            print("  完成 %s p%d" % (name, pno + 1))
        doc.close()

    print("\n共测条目 %d，被探尾改动的 %d 条\n" % (total, len(hits)))
    print("%-26s %3s %-26s %7s %7s %6s  %s" % ("文件", "页", "文本", "左扩", "右扩", "字高", "压到邻条"))
    for name, pno, text, dx0, dx1, h, r, bitten in sorted(hits, key=lambda t: -(t[3] + t[4])):
        flag = "  <== 扩得最多" if max(dx0, dx1) > 6.0 else ""
        print("%-26s %3d %-26r %7.2f %7.2f %6.2f  %s%s" %
              (name[:26], pno, text[:26], dx0, dx1, h,
               ("、".join(bitten) if bitten else "-"), flag))
    if hits:
        wide = [max(t[3], t[4]) for t in hits]
        print("\n扩宽幅度：中位 %.2fpt，最大 %.2fpt" %
              (sorted(wide)[len(wide) // 2], max(wide)))
        bad = [t for t in hits if t[7]]
        print("压到邻条：%d 条" % len(bad))
        for t in bad:
            print("   %s p%d %r -> %s" % (t[0][:24], t[1], t[2][:24], t[7]))


if __name__ == "__main__":
    main()
