# -*- coding: utf-8 -*-
"""版式复现探针：整份跑一遍，把叠字/压字的位置、双方坐标都打出来。

为什么要缓存译文：模型每次回来的字长短不一，排版结果跟着变，
同一个 bug 时有时无，没法当回归基准。这里按原文做 JSON 缓存，
第一遍真翻译，之后完全复跑，只动排版相关代码才看得到差异。

用法：
  _probe_layout.py <源PDF> [--fresh] [--doc drawing|general]
  --fresh 丢掉缓存重翻（模型/提示词变了才需要）
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import pdf_engine as PE
from core.translate import Translator

HERE = os.path.dirname(os.path.abspath(__file__))
BAK = os.path.join(os.environ["APPDATA"], "PDFDrawingTranslator",
                   "config.bak.json")


def cached_fn(tr, cache, path):
    """带缓存的批量翻译：没见过的原文才真调模型。"""
    def fn(items):
        need = [it for it in items if it[0] not in cache]
        if need:
            outs = tr.translate_many(need)
            for it, o in zip(need, outs):
                cache[it[0]] = o
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, indent=1)
        return [cache.get(it[0], it[0]) for it in items]
    return fn


def dump_clash(doc, tag, min_ratio=0.30):
    """列出互相压住的文字对。ratio 按两者中较小的那块面积算。"""
    total = 0
    for pno in range(doc.page_count):
        sp = []
        for b in doc[pno].get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                for s in ln.get("spans", []):
                    if s["text"].strip():
                        sp.append((pymupdf.Rect(s["bbox"]), s["text"], s["size"]))
        for i in range(len(sp)):
            for j in range(i + 1, len(sp)):
                r = sp[i][0] & sp[j][0]
                if r.is_empty:
                    continue
                small = min(sp[i][0].get_area(), sp[j][0].get_area())
                if small <= 0:
                    continue
                if r.get_area() <= small * min_ratio:
                    continue
                total += 1
                a, b = sp[i], sp[j]
                print("  叠 p%d  %.1f,%.1f-%.1f,%.1f sz%.1f | %s"
                      % (pno + 1, a[0].x0, a[0].y0, a[0].x1, a[0].y1, a[2],
                         a[1][:40]))
                print("        %.1f,%.1f-%.1f,%.1f sz%.1f | %s"
                      % (b[0].x0, b[0].y0, b[0].x1, b[0].y1, b[2], b[1][:40]))
    print("%s：叠字 %d 处" % (tag, total))
    return total


def main():
    src = sys.argv[1]
    fresh = "--fresh" in sys.argv
    doc_type = "drawing"
    if "--doc" in sys.argv:
        doc_type = sys.argv[sys.argv.index("--doc") + 1]
    tag = os.path.splitext(os.path.basename(src))[0]
    cpath = os.path.join(HERE, "_probe_cache_%s.json"
                         % "".join(c if c.isalnum() else "_" for c in tag))
    cache = {}
    if not fresh and os.path.exists(cpath):
        cache = json.load(open(cpath, encoding="utf-8"))
    cfg = json.load(open(BAK, encoding="utf-8"))
    tr = Translator(cfg)
    tr.set_direction("en", "zh", units="metric", doc_type=doc_type, save=False)

    out = os.path.join(HERE, "_probe_out.pdf")
    st = {}
    PE.process_pdf(src, out, None, render_preview=False,
                   translate_batch=cached_fn(tr, cache, cpath),
                   scan_images=False, stats_out=st, unit_mode="metric",
                   verify=True, dst_lang="zh", src_lang="en", doc_type=doc_type)
    print("targets=%s translated=%s 未译=%s 复核=%s"
          % (st.get("targets"), st.get("translated"),
             len(st.get("untranslated") or []),
             len(getattr(st.get("review"), "issues", []) or [])))
    for u in (st.get("untranslated") or []):
        print("  未译：", str(u)[:110])
    for it in (getattr(st.get("review"), "issues", []) or []):
        print("  复核[%s] p%s %s" % (getattr(it, "kind", "?"),
                                    getattr(it, "page", "?"),
                                    str(getattr(it, "detail", ""))[:80]))
    d = pymupdf.open(out)
    dump_clash(d, "输出(" + doc_type + ")")
    d.close()


if __name__ == "__main__":
    main()
