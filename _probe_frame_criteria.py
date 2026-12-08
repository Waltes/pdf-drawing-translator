# -*- coding: utf-8 -*-
"""比几种「图框」判据在这份 11 页图纸上的区分度。

对每页的候选矩形（现有逻辑：面积最大的描边矩形）量四组指标：

  贴边数      四条边里有几条离页面边缘 ≤5pt
  外侧长线    矩形外还有几条「长而细」的描边（长边>60pt、短边<3pt）——尺寸线/引线
  外侧墨迹率  矩形以外那块面积的暗像素占比
  内含图元    矩形内部还有几个描边图元（图形本体）

目的是找一个判据：第 11 页（把白板当图框，错）能分出来，
而第 1~9 页（真图框）不受影响。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import layout

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
EDGE_TOL = 5.0

d = pymupdf.open(SRC)

print("%-3s %-28s %4s %6s %8s %8s"
      % ("页", "候选矩形", "贴边", "外侧长线", "外侧墨迹率", "内含图元"))

for i in range(d.page_count):
    pg = d[i]
    frame = layout._detect_frame(pg)
    pr = pg.rect

    # 贴边数
    touch = sum([
        abs(frame.x0 - pr.x0) <= EDGE_TOL,
        abs(frame.y0 - pr.y0) <= EDGE_TOL,
        abs(frame.x1 - pr.x1) <= EDGE_TOL,
        abs(frame.y1 - pr.y1) <= EDGE_TOL,
    ])

    # 外侧「长而细」的描边：尺寸线、引线、中心线都长这样；字形团块不会
    long_out, inner = 0, 0
    for dr in pg.get_drawings():
        if not dr.get("color"):
            continue
        r = dr["rect"]
        w, h = r.width, r.height
        thin = min(w, h)
        fat = max(w, h)
        if frame.contains(r):
            inner += 1
        elif fat > 60 and thin < 3:
            long_out += 1

    # 外侧墨迹率：用占用图（150dpi）算「矩形以外」的暗像素占比
    sp = layout.PageSpace(pg)
    sc = sp.scale
    ox, oy = sp._origin

    def px(x, y):
        return (max(0, min(sp._w - 1, int((x - ox) * sc))),
                max(0, min(sp._h - 1, int((y - oy) * sc))))

    x0, y0 = px(frame.x0, frame.y0)
    x1, y1 = px(frame.x1, frame.y1)
    total = sp._occ.size
    inside = int(sp._occ[y0:y1, x0:x1].sum())
    ratio = (int(sp._occ.sum()) - inside) / float(max(1, total - (y1 - y0) * (x1 - x0)))

    print("%-3d %-28s %2d/4 %8d %8.3f%% %8d"
          % (i + 1,
             "(%6.1f,%6.1f,%6.1f,%6.1f)" % (frame.x0, frame.y0, frame.x1, frame.y1),
             touch, long_out, ratio * 100, inner))

print("\n页面尺寸 %s" % (tuple(round(v, 1) for v in d[0].rect),))
print("第 11 页是误判页（白板当图框），其余为真图框。")
