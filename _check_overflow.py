# -*- coding: utf-8 -*-
"""查「译文写出图框」：批量跑 5 份转曲图纸，逐字把字形框跟图框比。

为什么要单独查这个
------------------
横排、竖排都有 is_clear() 这道门，越出图框一律不放。斜排走的是另一套
（沿文字走向逐点探界限），垂直方向只按 ±0.42 字高取样，够不到字身上缘 ——
方向一斜，字尾就顶到框线上去（实测墨迹顶端离框线只剩 0.3pt，字还越出页顶
1pt 被切掉）。这个脚本量的是客户看到的那一面：字是不是真的出格了。

译文用 _probe_cache_*.json 里的真实缓存，没有缓存的按 1.5 倍长度造，
比 "X"*0.5 接近真实英文（中文 7 字 → 英文约 20 字符）。

用法：
  _check_overflow.py --tag before      # 输出到 _ovf/before/
  _check_overflow.py --tag after
  _check_overflow.py --tag after --only 1   # 只跑第 1 份
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf

# ---- 必须先切到定制版再 import core ----
# edition.py 在 import 时就把版本定死了。不切的话这里跑的是通用版路径
# （_plan_one，那套逻辑对字号的处理完全不同），量出来的数字不能用来
# 判断定制版的严格排版 —— 2026-12-09 第一轮回归就是这么跑错的：
# before/after 数字一模一样，因为两版都走的同一条通用版分支。
if "--dynamic" in sys.argv:
    import atexit
    import shutil

    _ROOT = os.path.dirname(os.path.abspath(__file__))
    _ED = os.path.join(_ROOT, "edition.json")
    _BAK = os.path.join(_ROOT, "_edition_backup_probe.json")
    shutil.copy2(_ED, _BAK)
    shutil.copy2(os.path.join(_ROOT, "editions", "dynamic.json"), _ED)
    atexit.register(lambda: (shutil.copy2(_BAK, _ED), os.remove(_BAK)))

from core import pdf_engine as PE
from core.layout import _detect_frame

HERE = os.path.dirname(os.path.abspath(__file__))
DESK = r"C:\Users\stanl\Desktop"

TARGETS = [
    "3.05米护栏托盘示意图2026-11-10.pdf",
    "3.05米黑色护栏示意图汇总2026-11-18.pdf",
    "斜撑底座示意图2026-11-15(1).pdf",
    "新储物柜示意图2025-12-19.pdf",
    "无侧板分体地毯托盘示意图2026-11-19.pdf",
]

tag = "run"
if "--tag" in sys.argv:
    tag = sys.argv[sys.argv.index("--tag") + 1]
only = None
if "--only" in sys.argv:
    only = int(sys.argv[sys.argv.index("--only") + 1])

OUTDIR = os.path.join(HERE, "_ovf", tag)
os.makedirs(OUTDIR, exist_ok=True)

# 真实译文缓存：几份图纸跑过真实翻译，把结果存下来了
CACHE = {}
for fn in os.listdir(HERE):
    if fn.startswith("_probe_cache_") or fn.startswith("_ocr_cache_"):
        try:
            CACHE.update(json.load(open(os.path.join(HERE, fn), encoding="utf-8")))
        except Exception:
            pass


def cached_batch(items):
    """有缓存用缓存，没有就按 1.5 倍长度造（只求长度像英文）"""
    out = []
    for src, _ctx in items:
        dst = CACHE.get(src)
        if not dst:
            dst = "X" * max(1, int(len(src) * 1.5))
        out.append(dst)
    return out


def scan(path):
    """逐字量：字形框越出图框的条数、最狠的一条"""
    d = pymupdf.open(path)
    bad = []
    total = 0
    for pno, page in enumerate(d):
        frame = _detect_frame(page)
        for sp in page.get_texttrace():
            chars = sp.get("chars") or []
            if not chars:
                continue
            txt = "".join(chr(c[0]) for c in chars)
            if not txt.strip():
                continue
            total += 1
            over = 0.0
            for ch in chars:
                x0, y0, x1, y1 = ch[3]
                over = max(over,
                           frame.x0 - x0, frame.y0 - y0,
                           x1 - frame.x1, y1 - frame.y1)
            if over > 0.5:          # 半个点以内算舍入，不算出格
                bad.append((pno + 1, txt, round(over, 1), sp.get("size")))
    d.close()
    return total, bad


print("=== tag=%s ===" % tag)
for i, name in enumerate(TARGETS):
    if only is not None and i + 1 != only:
        continue
    src = os.path.join(DESK, name)
    if not os.path.exists(src):
        print("%-40s 源文件不在，跳过" % name[:40])
        continue
    out = os.path.join(OUTDIR, os.path.basename(name))
    st = {}
    try:
        PE.process_pdf(src, out, None, translate_batch=cached_batch,
                       scan_images=True, ocr_full_pages=True,
                       render_preview=False, stats_out=st,
                       unit_mode="metric", src_lang="zh", dst_lang="en",
                       verify=False)
    except Exception as e:
        print("%-40s 失败 %s" % (name[:40], e))
        continue
    total, bad = scan(out)
    print("%-40s 文字块 %3d  出格 %2d" % (name[:40], total, len(bad)))
    for pno, txt, over, size in sorted(bad, key=lambda r: -r[2])[:6]:
        print("    p%-2d 超 %-5.1fpt  %-28r  字号 %s"
              % (pno, over, txt[:28], round(size or 0, 1)))
