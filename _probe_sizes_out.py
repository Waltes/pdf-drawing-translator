# -*- coding: utf-8 -*-
"""统计一份翻译输出里「每页写了哪几种字号」。

用来量化「同一页标注字号五花八门」：同类标注本应同一个字面高度，
实际却写成三四种。按页打印字号 → 条数，顺带列出该页字号最大与最小的两条。

用法：
  _probe_sizes_out.py <输出PDF> [起始页] [结束页]
"""
import sys
from collections import Counter

import pymupdf

src = sys.argv[1]
doc = pymupdf.open(src)
p0 = int(sys.argv[2]) - 1 if len(sys.argv) > 2 else 0
p1 = int(sys.argv[3]) - 1 if len(sys.argv) > 3 else doc.page_count - 1

total_pages = 0
mixed = []
for pno in range(p0, min(p1 + 1, doc.page_count)):
    rows = []
    for b in doc[pno].get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln.get("spans", []):
                t = s["text"].strip()
                if t:
                    rows.append((round(s["size"], 1), t))
    if not rows:
        continue
    total_pages += 1
    c = Counter(sz for sz, _ in rows)
    body = [(sz, n) for sz, n in c.most_common() if n >= 1]
    print("第 %d 页  %d 条  字号种类 %d：%s"
          % (pno + 1, len(rows), len(c),
             "  ".join("%.1f×%d" % (sz, n) for sz, n in body)))
    if len(c) >= 3:
        lo = min(rows, key=lambda r: r[0])
        hi = max(rows, key=lambda r: r[0])
        mixed.append((pno + 1, len(c), hi, lo))

print()
if mixed:
    print("字号超过 3 种的页：")
    for pno, n, hi, lo in mixed:
        print("  第 %d 页 %d 种 | 最大 %.1f「%s」 最小 %.1f「%s」"
              % (pno, n, hi[0], hi[1][:26], lo[0], lo[1][:26]))
else:
    print("没有超过 3 种字号的页")
