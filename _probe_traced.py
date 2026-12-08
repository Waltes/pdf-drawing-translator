# -*- coding: utf-8 -*-
"""
复现 2026-12-08「11 页护栏图纸一条都翻不出来」并验证修复。

为什么单独留这个脚本：这份文件的特征很刁钻 —— 10 页纯转曲 + 1 页带位图，
旧判据按整份累加，位图把「转曲」判定否掉，十页全废。以后判据再动，
先跑它一眼，别等客户截图才发现。

    python _probe_traced.py <pdf> [--real]

不带 --real 时用假翻译（原样返回），只验证「每页识别出多少条」，
不花钱、不落成品；带 --real 走安装版配置，产出一份真译文。
"""

import os
import sys

sys.path.insert(0, ".")

from core import image_text, pdf_engine

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
SRC = ARGS[0] if ARGS and ARGS[0].lower().endswith(".pdf") else \
    r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
REAL = "--real" in sys.argv
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_probe_traced_out.pdf")

info = pdf_engine.analyze_pdf(SRC)
print("页数 %d / 字符 %d / 位图 %d" % (info["pages"], info["chars"], info["images"]))
print("traced=%s 转曲页=%s" % (info["traced"], [i + 1 for i in info["traced_pages"]]))
print("scan_like=%s 位图页=%s" % (info["scan_like"], [i + 1 for i in info["scan_pages"]]))

if not info["traced"]:
    print("[失败] 判定没有认出转曲，后面的流程会一条都翻不出来")
    sys.exit(1)
if not image_text.ocr_available():
    print("[失败] OCR 组件不可用")
    sys.exit(1)

stats = {}
if REAL:
    import json
    from core import translate as T
    from core.translate import Translator, load_config

    CFG = r"C:\Users\stanl\AppData\Roaming\PDFDrawingTranslator\data\config.json"
    T.CONFIG_PATH = CFG
    cfg = load_config()
    cfg.setdefault("llm", {})["api_key"] = json.load(open(CFG, encoding="utf-8"))["llm"]["api_key"]
    tr = Translator(cfg)
    # 目标语言显式给：配置里存的是「自动」，走 auto_target 会按界面语言反过来判，
    # 这份是中文图纸要英文，必须点明。--to 可覆盖。
    to = "en"
    if "--to" in sys.argv:
        to = sys.argv[sys.argv.index("--to") + 1]
    try:
        tr.dst_lang = to
    except Exception:
        pass
    pdf_engine.process_pdf(
        SRC, OUT, tr, translate_batch=tr.translate_many, stats_out=stats,
        unit_mode="metric", render_preview=False,
        ocr_full_pages=True, traced_pages=info["traced_pages"],
        dst_lang=to, reviewer=tr)
    print("翻译通道:", tr.stats)
else:
    def fake(text, lang):
        """假翻译：加前缀，保证「每条都被动过」，好统计识别条数。"""
        return "T:" + text

    pdf_engine.process_pdf(
        SRC, OUT, fake, stats_out=stats, unit_mode="metric",
        render_preview=False, ocr_full_pages=True,
        # 假翻译没有 review_candidates，复核跳过；这条只统计识别条数
        verify=False,
        traced_pages=info["traced_pages"], dst_lang="en")

print("targets=%s image_texts=%s outlines=%s" % (
    stats.get("targets"), stats.get("image_texts"), stats.get("outlined_fixed")))
print("未译条数:", len(stats.get("untranslated") or []))
print("成品:", OUT, os.path.getsize(OUT) if os.path.exists(OUT) else "未生成")
