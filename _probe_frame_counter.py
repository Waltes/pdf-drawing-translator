# -*- coding: utf-8 -*-
"""反证：把「图框」判定换掉之后，字号是否恢复。

同一页、同一批译文，各跑两遍：
    frame=auto   当前逻辑（取页面上最大的描边矩形当图框）
    frame=page   直接拿整页当图框（仅内存里替换，不改产品代码）

再分别叠上定制版（严格原位）与通用版两个分支，看四种组合的字号。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import edition, image_text as IT, layout, pdf_engine as PE
from core import typography

SRC = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"
PNO = 11
HERE = os.path.dirname(os.path.abspath(__file__))

FAKE = {
    "8.3公斤/块": "8.3kg/BLOCK",
    "10毫米厚白板*66块": "10mm THICK WHITEBOARD * 66 PIECES",
}


def fake(text, lang):
    return FAKE.get(text.strip(), text)


_AUTO = layout._detect_frame


def use_page_frame():
    """把图框当成整页：绕开「最大描边矩形」那条判定"""
    layout._detect_frame = lambda page: pymupdf.Rect(page.rect)


def use_auto_frame():
    layout._detect_frame = _AUTO


def run(strict, tag):
    edition.strict_layout = (lambda: True) if strict else (lambda: False)
    rows = []
    orig_one, orig_strict = IT._plan_one, IT._plan_strict

    def spy_one(c, out, untranslated=None, font_cjk=None, font_latin=None,
                glyph_h_hint=None, space=None, max_shift=None):
        res = orig_one(c, out, untranslated, font_cjk, font_latin,
                       glyph_h_hint, space, max_shift)
        font = font_latin or font_cjk
        base = typography.size_for_ink(
            font, out, glyph_h_hint or c["rect"].height * 0.85)
        rows.append((c["text"], out, base, res[3] if res else None))
        return res

    def spy_strict(c, out, font, want_ink, fill, space, untranslated):
        res = orig_strict(c, out, font, want_ink, fill, space, untranslated)
        rows.append((c["text"], out, typography.size_for_ink(font, out, want_ink),
                     res[3] if res else None))
        return res

    IT._plan_one, IT._plan_strict = spy_one, spy_strict

    d = pymupdf.open(SRC)
    one = pymupdf.open()
    one.insert_pdf(d, from_page=PNO - 1, to_page=PNO - 1)
    tmp_in = os.path.join(HERE, "_p11_cmp_in.pdf")
    one.save(tmp_in)
    one.close()
    d.close()

    st = {}
    PE.process_pdf(tmp_in, os.path.join(HERE, "_p11_cmp_out.pdf"), fake,
                   stats_out=st, unit_mode="metric", render_preview=False,
                   ocr_full_pages=True, verify=False, dst_lang="en")
    IT._plan_one, IT._plan_strict = orig_one, orig_strict

    print("\n--- %s ---" % tag)
    for src, out, base, got in rows:
        if src not in FAKE:
            continue
        print("  %-20s → %-34s 应得 %5.2fpt  实际 %s"
              % (src, out, base,
                 ("%5.2fpt" % got) if got else "未写（保留原文）"))

    small = [(src, got) for src, _o, _b, got in rows
             if got and got < 3.6 and src in FAKE]
    print("  压到下限 3.5pt 的条数：%d" % len(small))
    print("  未译条数：%d" % len(st.get("untranslated") or []))


if __name__ == "__main__":
    use_auto_frame()
    run(True, "定制版分支 · 当前图框判定")
    run(False, "通用版分支 · 当前图框判定")
    use_page_frame()
    run(True, "定制版分支 · 图框取整页")
    run(False, "通用版分支 · 图框取整页")
    use_auto_frame()
