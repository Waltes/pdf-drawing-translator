# -*- coding: utf-8 -*-
"""验「填充框再放宽 1.2pt」安不安全：5 份转曲图纸全部候选，量外环密度。

背景：
    输出里能在原字位置看到一排浅绿残点，是字形边缘的抗锯齿像素。
    _measure_ink_h 用 min<180 找墨，只认深色芯，那圈浅色不算墨，
    于是 _fill_rect 收在芯上、只留 0.5pt 余量，浅色边露在框外。

要回答的问题：
    把填充框从「墨迹 + 0.5pt」放宽到「墨迹 + 1.2pt」，
    会不会把旁边的图线一起涂掉？涂掉线条是客户明着反对过的（剖面线被切齐口）。

做法：
    对每个 OCR 框，原始页面像素里取「墨迹框外 1.2pt 的一圈」，
    量这一圈的墨密度。线条横穿一条带，密度会明显高；
    字的抗锯齿边只是零星几点，密度很低。
    再看构成：如果圈里的墨是「长横线」，它在 x 方向铺满、y 方向只有 1~2 像素。

用法：py -3.14 _ink_probe.py
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import pymupdf

from core import edition as ED
from core import image_text as IT
from core import pdf_engine as PE

ED.strict_layout = lambda: True
ED.upper_case = lambda: True

DESK = r"C:\Users\stanl\Desktop"
TARGETS = [
    "3.05米护栏托盘示意图2026-11-10.pdf",
    "3.05米黑色护栏示意图汇总2026-11-18.pdf",
    "斜撑底座示意图2026-11-15(1).pdf",
    "新储物柜示意图2025-12-19.pdf",
    "无侧板分体地毯托盘示意图2026-11-19.pdf",
]
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_ring_out")
RING = 1.2          # 待验证的放宽量（pt）
DARK = 230          # 比原实现的 180 宽：抗锯齿边也算墨，这样才能看出它有多宽


def fake_batch(items):
    out = []
    for t, _h in items:
        h = hashlib.md5(t.encode("utf-8")).hexdigest()
        cjk = sum(1 for c in t if "\u4e00" <= c <= "\u9fff")
        n = max(6, int(len(t) * (2.6 if cjk > len(t) * 0.3 else 1.15)))
        out.append(" ".join((h * 3)[:n][i:i + 5] for i in range(0, n, 5)))
    return out


ROWS = []


def main():
    os.makedirs(OUT, exist_ok=True)
    orig = IT._measure_ink_h

    def spy(rgb, clip, box, zoom):
        h, ink = orig(rgb, clip, box, zoom)
        if ink is None:
            return h, ink
        # 取「墨迹框外 RING 的一圈」：外框减内框
        try:
            def px(r):
                return (int((r.x0 - clip.x0) * zoom), int((r.y0 - clip.y0) * zoom),
                        int((r.x1 - clip.x0) * zoom), int((r.y1 - clip.y0) * zoom))
            ox0, oy0, ox1, oy1 = px(ink + (-RING, -RING, RING, RING))
            ix0, iy0, ix1, iy1 = px(ink)
            ox0, oy0 = max(ox0, 0), max(oy0, 0)
            ox1, oy1 = min(ox1, rgb.shape[1]), min(oy1, rgb.shape[0])
            if ox1 <= ox0 or oy1 <= oy0:
                return h, ink
            sub = rgb[oy0:oy1, ox0:ox1].copy()
            dark = sub.min(axis=2) < DARK
            # 挖掉内框
            ax0, ay0 = max(ix0 - ox0, 0), max(iy0 - oy0, 0)
            ax1, ay1 = min(ix1 - ox0, dark.shape[1]), min(iy1 - oy0, dark.shape[0])
            if ax1 > ax0 and ay1 > ay0:
                dark[ay0:ay1, ax0:ax1] = False
            n = int(dark.sum())
            dens = float(n) / max(dark.size, 1)
            # 圈里的墨是「一条线」还是「零星点」：按连通行数看
            rows_hit = int((dark.any(axis=1)).sum())
            ROWS.append((box, ink, n, dens, rows_hit, dark.shape[0]))
        except Exception:
            pass
        return h, ink

    IT._measure_ink_h = spy
    for name in TARGETS:
        st = {}
        PE.process_pdf(os.path.join(DESK, name), os.path.join(OUT, name), None,
                       translate_batch=fake_batch, scan_images=True,
                       ocr_full_pages=True, render_preview=False,
                       stats_out=st, unit_mode="metric",
                       src_lang="zh", dst_lang="en", verify=False)
        print("  %s  候选 %s" % (name[:24], sum(1 for _ in [0])))
    IT._measure_ink_h = orig

    print("\n共量 %d 个 OCR 框" % len(ROWS))
    dens = sorted(r[3] for r in ROWS)
    print("外环(%0.1fpt)密度：中位 %.4f，90%% 分位 %.4f，最大 %.4f"
          % (RING, dens[len(dens) // 2], dens[int(len(dens) * 0.9)], dens[-1]))
    # 分档看风险：密度高的才可能吃到线条
    for th in (0.02, 0.05, 0.10, 0.20):
        k = sum(1 for d in dens if d > th)
        print("  密度 >%.2f：%3d 个（%.1f%%）" % (th, k, 100.0 * k / len(dens)))
    hot = [r for r in ROWS if r[3] > 0.10]
    if hot:
        print("\n最该担心的 %d 个（密度 >0.10）：" % len(hot))
        for box, ink, n, d, rh, hgt in sorted(hot, key=lambda r: -r[3])[:8]:
            print("  框(%6.1f,%6.1f)-(%6.1f,%6.1f) 墨点%4d 密度%.3f 占用行%d/%d"
                  % (box.x0, box.y0, box.x1, box.y1, n, d, rh, hgt))


if __name__ == "__main__":
    main()
