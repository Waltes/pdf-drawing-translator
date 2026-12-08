# -*- coding: utf-8 -*-
"""按客户那次的真实条件复现：客户的 data 目录 + 客户那份 cache.json，
只把联网通道关掉（那次 AI 未配置、免费机翻也没成功过，关掉不影响结论）。

为什么先改 paths.DATA_DIR 再 import translate：缓存签名是术语库+纠错表的 md5，
数据目录不同 → 术语表内容不同 → 签名不符 → 整份缓存作废。必须让 translate
在 import 时就取到客户那个目录（模块级常量是 import 时算的）。

整份 11 页一次跑 —— 单页跑 OCR 断句会和整份不同，缓存键对不上。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import paths

# 1) 先把数据目录指到客户机器那份，再 import 翻译器
paths.DATA_DIR = os.path.expandvars(r"%APPDATA%\PDFTranslatorDynamic\data")

from core import edition, image_text as IT, pdf_engine as PE, typography
from core import translate as TR

print("CACHE_PATH =", TR.CACHE_PATH)
print("存在:", os.path.exists(TR.CACHE_PATH))

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
HERE = os.path.dirname(os.path.abspath(__file__))

edition.strict_layout = lambda: True

cfg = {
    "llm": {"enabled": False, "provider": "deepseek", "api_key": "",
            "base_url": "", "model": "deepseek-chat", "batch_size": 30,
            "timeout": 30},
    "online_fallback": False,
    "min_font_scale": 0.62,
    "translate": {"src": "zh", "dst": "en", "units": "metric",
                  "doc_type": "drawing"},
}
tr = TR.Translator(cfg)
print("载入缓存条数:", len(tr.cache))

records = []
_state = {"page": 0}

_orig_paint = IT.paint_plans


def spy_paint(page, plans, report=None):
    for p in plans or []:
        try:
            c, out, size = p[0], p[1], p[3]
            rest = p[6:]
            small = bool(rest[0]) if rest else False
            ink = c.get("cls_ink")
            expect = (float(ink) / typography.CJK_INK_RATIO) if ink \
                else float(c["rect"].height) * 0.85
            records.append({"page": _state["page"], "src": c.get("text", ""),
                            "dst": out, "size": float(size), "expect": expect,
                            "ratio": (float(size) / expect) if expect else 0.0,
                            "small": small})
        except Exception as exc:
            records.append({"err": repr(exc)})
    return _orig_paint(page, plans, report)


IT.paint_plans = spy_paint

_orig_ppi = IT.process_page_images


def spy_ppi(page, *a, **kw):
    try:
        _state["page"] = int(page.number) + 1
    except Exception:
        pass
    return _orig_ppi(page, *a, **kw)


IT.process_page_images = spy_ppi

st = {}
PE.process_pdf(SRC, os.path.join(HERE, "_smallout.pdf"), tr.translate,
               stats_out=st, unit_mode="metric", render_preview=False,
               ocr_full_pages=True, verify=False, dst_lang="en")

print("\n" + "=" * 78)
print("一、被判「偏小」的条目")
print("=" * 78)
smalls = [r for r in records if r.get("small")]
print("复现条数：%d（客户那次 34）  本次落笔总条数：%d" % (len(smalls), len(records)))
for r in sorted(smalls, key=lambda x: x["ratio"]):
    print("  p%-2d %6.2f / %6.2f = %.2f  %s"
          % (r["page"], r["size"], r["expect"], r["ratio"],
             (r["dst"] or "")[:48]))

from collections import Counter


def band(x):
    if x < 0.5:
        return "A <0.50 几乎读不出"
    if x < 0.62:
        return "B 0.50~0.62 明显偏小"
    if x < 0.85:
        return "C 0.62~0.85 轻微偏小"
    return "D >=0.85 接近正常"


print("\n分布：")
for k, v in sorted(Counter(band(r["ratio"]) for r in smalls).items()):
    print("  %-24s %d" % (k, v))

print("\n" + "=" * 78)
print("二、未译条目")
print("=" * 78)
for p, t in st.get("untranslated") or []:
    print("  p%s  %s" % (p, str(t)[:80]))

print("\n" + "=" * 78)
print("三、翻译来源统计")
print("=" * 78)
print("  ", tr.stats)
for k in ("targets", "translated", "image_texts"):
    v = st.get(k)
    print("  %-14s %s" % (k, len(v) if isinstance(v, list) else v))
print("  small_text     %d" % len(st.get("small_text") or []))
