# -*- coding: utf-8 -*-
"""量客户那份成品 PDF：每行英文实际画了多大，与源页对应原文的墨迹比是多少。

成品里的字才是客户看到的东西。内部分析与复现跑都可能因缓存签名、术语表版本
不同而偏，唯独成品不会骗人。

关键细节（第一版踩了）：
- 各条英文不是严格落在原文位置，上下有偏移（居中/换行会挪），所以不能按同一
  bbox 直接量，要在上下一个窗口内找「离得最近的那条墨迹带」；
- 不能用 get_pixmap(clip=…) 裁：这份图纸用 clip 渲染会返回一片均匀的 128 灰，
  量不出墨迹。整页渲染再用 PIL 裁。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from PIL import Image
from core import typography

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
OUT = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7_2\【翻译】PPS第二批护栏图纸汇总2026-12-7.pdf"
Z = 4.0
DARK = 110


def page_gray(page):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(Z, Z), alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")


def nearest_ink(gray, rect):
    """在 rect 上下各 1.2 倍字高的窗口里找墨迹带，返回（带高 pt, 偏移 pt）"""
    h = rect.height
    x0 = max(0, int((rect.x0 - 2) * Z))
    x1 = min(gray.width, int((rect.x1 + 2) * Z))
    y0 = max(0, int((rect.y0 - 1.2 * h) * Z))
    y1 = min(gray.height, int((rect.y1 + 1.2 * h) * Z))
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None
    crop = gray.crop((x0, y0, x1, y1)).point(lambda v: 0 if v < DARK else 255)
    b = crop.load()
    w, hh = crop.size
    on = []
    for y in range(hh):
        cnt = 0
        for x in range(w):
            if b[x, y] == 0:
                cnt += 1
                if cnt >= 2:
                    break
        on.append(cnt >= 2)
    # 切成连续的墨迹带
    bands = []
    start = None
    for y, v in enumerate(on):
        if v and start is None:
            start = y
        elif not v and start is not None:
            bands.append((start, y - 1))
            start = None
    if start is not None:
        bands.append((start, hh - 1))
    bands = [bd for bd in bands if bd[1] - bd[0] >= 2]
    if not bands:
        return None
    target = (rect.y0 + rect.y1) / 2.0 * Z - y0      # 目标中心（裁图坐标）
    best = min(bands, key=lambda bd: abs((bd[0] + bd[1]) / 2.0 - target))
    height = (best[1] - best[0] + 1) / Z
    center = y0 / Z + (best[0] + best[1]) / 2.0 / Z
    return height, center - (rect.y0 + rect.y1) / 2.0


src = pymupdf.open(SRC)
out = pymupdf.open(OUT)

rows = []
for i in range(out.page_count):
    gray = page_gray(src[i])
    for s in out[i].get_texttrace():
        if s.get("type") != 0:
            continue
        txt = "".join(chr(c[0]) for c in s["chars"]).strip()
        if not txt or any("\u4e00" <= ch <= "\u9fff" for ch in txt):
            continue
        size = float(s["size"])
        if size <= 0:
            continue
        got = nearest_ink(gray, pymupdf.Rect(s["bbox"]))
        if not got:
            continue
        ink, offset = got
        expect = ink / typography.CJK_INK_RATIO
        rows.append({"page": i + 1, "size": size, "expect": expect,
                     "ratio": size / expect, "offset": offset, "text": txt})

print("成品里可量的英文行：%d" % len(rows))


def band(x):
    if x < 0.5:
        return "A <0.50 几乎读不出"
    if x < 0.62:
        return "B 0.50~0.62 明显偏小"
    if x < 0.85:
        return "C 0.62~0.85 轻微偏小"
    return "D >=0.85 接近正常"


from collections import Counter
print("\n按比例分布：")
for k, v in sorted(Counter(band(r["ratio"]) for r in rows).items()):
    print("  %-24s %d" % (k, v))

print("\n最严重的 20 行（实际 / 应得）：")
for r in sorted(rows, key=lambda x: x["ratio"])[:20]:
    print("  p%-2d %6.2f / %6.2f = %.2f  %s"
          % (r["page"], r["size"], r["expect"], r["ratio"], r["text"][:50]))

print("\n逐页最小比例：")
by_page = {}
for r in rows:
    k = r["page"]
    if k not in by_page or r["ratio"] < by_page[k]["ratio"]:
        by_page[k] = r
for k in sorted(by_page):
    r = by_page[k]
    print("  p%-2d %6.2fpt / 应 %6.2fpt = %.2f   %s"
          % (k, r["size"], r["expect"], r["ratio"], r["text"][:42]))
