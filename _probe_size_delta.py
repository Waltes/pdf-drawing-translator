# -*- coding: utf-8 -*-
"""量字号：批量跑 5 份图纸，逐条记录「实际写出的字号 / 原文应得字号」。

为什么要单独量：`_check_overflow.py` 只看「有没有出格」，
分辨率不到字号这一层 —— 把下限从 3.5pt 抬到 5.5pt，出格数可以不变，
但每条的实际字号变了。改字号必须先知道变了多少条、幅度多大。

译文沿用 `_check_overflow` 的做法：有真实缓存用缓存，没有的按 1.5 倍长度造，
全程不联网、不碰任何用户数据目录。

用法：
    _probe_size_delta.py --tag after
    （切回旧版 core/image_text.py 再跑 --tag before）
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ---- 必须先切到定制版再 import core（理由同 _check_overflow）----
if "--dynamic" in sys.argv:
    import atexit
    import shutil

    _ROOT = os.path.dirname(os.path.abspath(__file__))
    _ED = os.path.join(_ROOT, "edition.json")
    _BAK = os.path.join(_ROOT, "_edition_backup_probe.json")
    shutil.copy2(_ED, _BAK)
    shutil.copy2(os.path.join(_ROOT, "editions", "dynamic.json"), _ED)
    atexit.register(lambda: (shutil.copy2(_BAK, _ED), os.remove(_BAK)))

from core import image_text as IT
from core import pdf_engine as PE
from core import typography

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

OUTDIR = os.path.join(HERE, "_sz", tag)
os.makedirs(OUTDIR, exist_ok=True)

CACHE = {}
for fn in os.listdir(HERE):
    if fn.startswith("_probe_cache_") or fn.startswith("_ocr_cache_"):
        try:
            CACHE.update(json.load(open(os.path.join(HERE, fn), encoding="utf-8")))
        except Exception:
            pass


def cached_batch(items):
    out = []
    for src, _ctx in items:
        out.append(CACHE.get(src) or "X" * max(1, int(len(src) * 1.5)))
    return out


rows = []
_state = {"page": 0}
_orig_paint = IT.paint_plans
_orig_ppi = IT.process_page_images


def spy_paint(page, plans, report=None):
    """
    paint_plans 拿到的就是最终要画的计划，字号、字号标记都在这里定死。

    第七项是 small（是否偏小），就是要对照的那个值：
    旧版它等于「折行了没有」，新版它才是「字号掉到原文八成以下」。
    """
    for p in plans or []:
        try:
            c, out, size = p[0], p[1], float(p[3])
            small = bool(p[6]) if len(p) > 6 else False
            ink = c.get("ink_h") or (c["rect"].height / 0.85)
            base = typography.size_for_ink(p[4], out, ink)
            rows.append({"file": _state["file"], "page": _state["page"],
                         "size": size, "base": base,
                         "ratio": (size / base) if base else 0.0,
                         "small": small, "text": (out or "")[:40]})
        except Exception as exc:
            rows.append({"err": repr(exc)})
    return _orig_paint(page, plans, report)


def spy_ppi(page, *a, **kw):
    try:
        _state["page"] = int(page.number) + 1
    except Exception:
        pass
    return _orig_ppi(page, *a, **kw)


IT.paint_plans = spy_paint
IT.process_page_images = spy_ppi

for name in TARGETS:
    src = os.path.join(DESK, name)
    if not os.path.exists(src):
        print("%-40s 源文件不在，跳过" % name[:40])
        continue
    _state["file"] = name
    st = {}
    out = os.path.join(OUTDIR, name)
    try:
        PE.process_pdf(src, out, None, translate_batch=cached_batch,
                       scan_images=True, ocr_full_pages=True,
                       render_preview=False, stats_out=st,
                       unit_mode="metric", src_lang="zh", dst_lang="en",
                       verify=False)
    except Exception as exc:
        print("%-40s 失败 %s" % (name[:40], exc))

ok = [r for r in rows if "err" not in r]


def band(x):
    if x < 0.50:
        return "A <0.50"
    if x < 0.62:
        return "B 0.50~0.62"
    if x < 0.85:
        return "C 0.62~0.85"
    return "D >=0.85"


print("\n=== tag=%s ===" % tag)
print("落笔条目 %d；small 标记 %d；ratio<0.85 %d；ratio<0.50 %d"
      % (len(ok), sum(1 for r in ok if r["small"]),
         sum(1 for r in ok if r["ratio"] < 0.85),
         sum(1 for r in ok if r["ratio"] < 0.50)))
from collections import Counter
for k, v in sorted(Counter(band(r["ratio"]) for r in ok).items()):
    print("  %-14s %d" % (k, v))
print("\n最小的 15 条：")
for r in sorted(ok, key=lambda x: x["ratio"])[:15]:
    print("  p%-2d %6.2f / %6.2f = %.2f  %s  %s"
          % (r["page"], r["size"], r["base"], r["ratio"],
             "SMALL" if r["small"] else "     ", r["text"]))

with open(os.path.join(OUTDIR, "rows.json"), "w", encoding="utf-8") as f:
    json.dump(ok, f, ensure_ascii=False, indent=1)
print("\n明细：%s" % os.path.join(OUTDIR, "rows.json"))
