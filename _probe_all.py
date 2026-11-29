# -*- coding: utf-8 -*-
"""统计一份 PDF 的排版结果分布：写不下 / 缩字号 / 折行 / 借宽各有几条。

用法：py -3.14 _probe_all.py <源PDF> <输出PDF> <src语种> <dst语种>
例：  py -3.14 _probe_all.py _batch/1_tuopan1110.pdf _o.pdf en zh

必须显式给方向：全局配置写死在 zh→en，英文图纸不切方向会被当成「同语种」
整份跳过（实测 45 个目标全未译、plan_group 一次没调用）。
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import pdf_engine as PE
from core.translate import Translator, load_config

rows = []
_orig = PE.plan_group


def hook(g, text, obstacles=(), policy=None):
    p = _orig(g, text, obstacles, policy)
    rows.append({"ok": p["fits"], "size": p["size"], "base": g.size,
                 "lines": len(p.get("lines") or []), "bleed": p.get("bleed", 0),
                 "small": p.get("small", False), "text": p["text"][:24]})
    return p


PE.plan_group = hook

src_pdf, out_pdf = sys.argv[1], sys.argv[2]
src, dst = (sys.argv[3], sys.argv[4]) if len(sys.argv) > 4 else ("zh", "en")

cfg = load_config()
cfg.setdefault("translate", {})["src"] = src
cfg["translate"]["dst"] = dst
tr = Translator(cfg)

st = {}
PE.process_pdf(src_pdf, out_pdf, None, render_preview=False,
               translate_batch=tr.translate_many, scan_images=False,
               stats_out=st, unit_mode="metric", verify=False,
               dst_lang=tr.dst_lang)

ok = [r for r in rows if r["ok"]]
bad = [r for r in rows if not r["ok"]]
print("方向 %s→%s  plan_group %d 次；目标 %s，译出 %s，未译 %d"
      % (src, dst, len(rows), st.get("targets"), st.get("translated"),
         len(st.get("untranslated") or [])))
print("写得下 %d / 写不下 %d" % (len(ok), len(bad)))
print("缩到优先线以下 %d 条 | 折行 %d 条 | 借宽 %d 条"
      % (len([r for r in ok if r["small"]]),
         len([r for r in ok if r["lines"]]),
         len([r for r in ok if r["bleed"]])))
if bad:
    print("写不下的：")
    for r in bad[:15]:
        print("  %r 字号 %.1f / 原 %.1f" % (r["text"], r["size"], r["base"]))

bleed = [r for r in ok if r["bleed"]]
if bleed:
    print("借宽明细：")
    for r in sorted(bleed, key=lambda x: -x["bleed"] / max(x["size"], 0.1)):
        print("  借 %.1fpt（%.1f 字高） %r"
              % (r["bleed"], r["bleed"] / max(r["size"], 0.1), r["text"]))
