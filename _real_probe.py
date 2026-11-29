# -*- coding: utf-8 -*-
"""用真翻译跑单页，专门验「上一版输出里页眉被写成两遍」还在不在。

为什么必须真翻译：假译文长度受控、必定「译出」，复核全过，不会触发
打回重写；11-26 那份输出的 14 处叠字里 10 处是页眉两版叠写，
只有让复核真的打回才能复现或排除。

配置来源：%APPDATA%\\PDFDrawingTranslator\\config.bak.json
（当前机器上 config.json 不在，但备份里有完整接口配置）。
一页 30 条左右，走 deepseek-flash，成本可忽略。

用法：py -3.14 _real_probe.py <源PDF> <页号>
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import pdf_engine as PE
from core.translate import Translator

LAT = re.compile(r"[A-Za-z]{3,}")
BAK = os.path.join(os.environ["APPDATA"], "PDFDrawingTranslator",
                   "config.bak.json")


def check(pdf, tag):
    d = pymupdf.open(pdf)
    clash, left = [], []
    for pno in range(d.page_count):
        sp = []
        for b in d[pno].get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                for s in l.get("spans", []):
                    if s["text"].strip():
                        sp.append((pymupdf.Rect(s["bbox"]), s["text"],
                                   s["size"]))
        for i in range(len(sp)):
            for j in range(i + 1, len(sp)):
                r = sp[i][0] & sp[j][0]
                if (not r.is_empty and r.get_area() >
                        min(sp[i][0].get_area(), sp[j][0].get_area()) * 0.35):
                    clash.append((pno + 1, sp[i][1][:26], sp[j][1][:26]))
        for r, t, sz in sp:
            if (len(LAT.findall(t)) >= 2
                    and not any("\u4e00" <= c <= "\u9fff" for c in t)
                    and len(t) > 12):
                left.append((pno + 1, t[:64]))
    d.close()
    print("%s：叠字 %d 处，长英文残留 %d 条" % (tag, len(clash), len(left)))
    for c in clash[:12]:
        print("   叠 p%d %s || %s" % c)
    for x in left[:12]:
        print("   留 p%d %s" % x)
    return clash, left


def main():
    src, pno = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 1
    cfg = json.load(open(BAK, encoding="utf-8"))
    tr = Translator(cfg)
    tr.set_direction("en", "zh", units="metric", doc_type="general", save=False)
    print("接口：%s / %s" % (cfg["llm"].get("provider"),
                            cfg["llm"].get("model")))

    tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_real_in.pdf")
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_real_out.pdf")
    d = pymupdf.open(src)
    one = pymupdf.open()
    if pno <= 0:                       # 0 或负数 = 整份
        one.insert_pdf(d)
    else:
        one.insert_pdf(d, from_page=pno - 1, to_page=pno - 1)
    one.save(tmp)
    one.close()
    d.close()

    st = {}
    PE.process_pdf(tmp, out, None, render_preview=False,
                   translate_batch=tr.translate_many, scan_images=False,
                   stats_out=st, unit_mode="metric", verify=True,
                   dst_lang="zh", src_lang="en", doc_type="general")
    print("targets=%s translated=%s 未译=%s 复核问题=%s 轮次=%s 打回重译=%s"
          % (st.get("targets"), st.get("translated"),
             len(st.get("untranslated") or []),
             len(getattr(st.get("review"), "issues", []) or []),
             getattr(st.get("review"), "round", "-"),
             getattr(st.get("review"), "retried", "-")))
    print("通道：", tr.stats)
    print("质检拒绝原因：", tr.last_llm_reject or "（无）")
    if getattr(tr, "_reject_stats", None):
        print("拒绝分类：", tr._reject_stats)
    for u in (st.get("untranslated") or []):
        print("  未译：", str(u)[:120])
    rep = st.get("review")
    for it in (getattr(rep, "issues", []) or []):
        print("  复核[%s] p%s %s" % (getattr(it, "kind", "?"),
                                    getattr(it, "page", "?"),
                                    str(getattr(it, "detail", ""))[:90]))
    check(out, "当前代码 + 真翻译")
    check(src, "源文件（对照）")
    for f in (tmp, out):
        if os.path.exists(f):
            os.remove(f)


if __name__ == "__main__":
    main()
