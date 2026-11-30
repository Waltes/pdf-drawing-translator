# -*- coding: utf-8 -*-
"""标定「沿字身方向量字高」相对现有做法的比例。

现有 `_measure_ink_h` 量的是「框内墨迹的竖直跨度」。它对横排全大写没问题，
但斜排会被撑大（一条 30° 的标注，竖直跨度 = 长×sinθ + 字高×cosθ），
框里穿过引线时也会把跨度拉长。结果是同一页同款标注量出 12 / 16 / 22 三种，
写出来就是 12pt / 15pt / 22pt 三种字号。

新做法：先算墨迹主轴（PCA），把墨迹投影到「垂直于字身」的方向，
取包含 95% 墨点的最短区间当字高。引线只占少量像素，被这段区间排除。

这个脚本不翻译（假译文），只把两种测量的比值打出来，用来定系数。

用法：
    _probe_ink.py [--limit N]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np

import pymupdf
from core import image_text as IT
from core import pdf_engine as PE

DESK = r"C:\Users\stanl\Desktop"
TARGETS = [
    "3.05米护栏托盘示意图2026-11-10.pdf",
    "3.05米黑色护栏示意图汇总2026-11-18.pdf",
    "斜撑底座示意图2026-11-15(1).pdf",
    "新储物柜示意图2025-12-19.pdf",
    "无侧板分体地毯托盘示意图2026-11-19.pdf",
]
LIMIT = 99
if "--limit" in sys.argv:
    LIMIT = int(sys.argv[sys.argv.index("--limit") + 1])


def mass_span(a, frac):
    """排序后，包含 frac 比例样本的最短区间长度（像素）。"""
    n = len(a)
    k = max(int(n * frac), 2)
    if k >= n:
        return float(a[-1] - a[0])
    span = a[k - 1:] - a[:n - k + 1]
    return float(span.min())


def body_h(rgb, clip, box, zoom):
    """沿「垂直于文字走向」方向量字高（95% 质量区间），并返回主轴角。"""
    x0 = max(int((box.x0 - clip.x0) * zoom), 0)
    y0 = max(int((box.y0 - clip.y0) * zoom), 0)
    x1 = min(int((box.x1 - clip.x0) * zoom), rgb.shape[1])
    y1 = min(int((box.y1 - clip.y0) * zoom), rgb.shape[0])
    sub = rgb[y0:y1, x0:x1]
    if sub.size == 0:
        return 0.0, 0.0, 1.0
    dark = sub.min(axis=2) < 180
    ys, xs = np.nonzero(dark)
    if len(xs) < 24:
        return 0.0, 0.0, 1.0
    X = xs - xs.mean()
    Y = ys - ys.mean()
    cov = np.cov(np.vstack([X, Y]))
    w, v = np.linalg.eigh(cov)
    if w[1] <= 0:
        return 0.0, 0.0, 1.0
    ratio = float(np.sqrt(w[1] / max(w[0], 1e-6)))
    ang = float(np.degrees(np.arctan2(v[1, 1], v[0, 1])))
    while ang > 90:
        ang -= 180
    while ang <= -90:
        ang += 180
    th = np.radians(ang)
    # 字身方向：主轴转 90°
    vx, vy = -np.sin(th), np.cos(th)
    proj = X * vx + Y * vy
    return mass_span(proj, 0.95) / zoom, ang, ratio


rows = []
orig = IT._measure_ink_h


def spy(rgb, clip, box, zoom):
    old, ink_box = orig(rgb, clip, box, zoom)
    h, ang, ratio = body_h(rgb, clip, box, zoom)
    if h > 0:
        rows.append((old, h, ang, ratio))
    return old, ink_box


IT._measure_ink_h = spy


def fake_batch(items):
    # 只求长度像译文，不调模型
    return ["X" * max(1, int(len(t) * 0.5)) for t, _ in items]


for i, name in enumerate(TARGETS):
    if i >= LIMIT:
        break
    src = os.path.join(DESK, name)
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_ink_probe_out.pdf")
    st = {}
    try:
        PE.process_pdf(src, out, None, translate_batch=fake_batch,
                       scan_images=True, ocr_full_pages=True,
                       render_preview=False, stats_out=st,
                       unit_mode="metric", src_lang="zh", dst_lang="en",
                       verify=False)
        print("%-42s 候选 %d" % (name[:42], len(rows)))
    except Exception as e:
        print("%-42s 失败 %s" % (name[:42], e))

IT._measure_ink_h = orig

if not rows:
    print("没收到样本")
    sys.exit(1)

old = np.array([r[0] for r in rows])
new = np.array([r[1] for r in rows])
r = new / np.maximum(old, 1e-6)

print("\n样本 %d 条" % len(rows))
print("旧值 中位 %.2f  新值 中位 %.2f" % (np.median(old), np.median(new)))
print("比值 中位 %.3f  25%% %.3f  75%% %.3f  最小 %.2f 最大 %.2f"
      % (np.median(r), np.percentile(r, 25), np.percentile(r, 75),
         r.min(), r.max()))

# 按倾斜程度看差异：斜排应该差得最多（旧值被撑大）
for lo, hi, tag in ((-2, 2, "近水平"), (2, 12, "略斜"), (12, 78, "斜排")):
    m = [i for i, b in enumerate(rows) if lo <= abs(b[2]) < hi]
    if not m:
        continue
    rr = np.array([r[i] for i in m])
    print("  %-6s %3d 条  旧中位 %5.1f  新中位 %5.1f  比值中位 %.3f"
          % (tag, len(m), np.median(old[m]), np.median(new[m]),
             np.median(rr)))
