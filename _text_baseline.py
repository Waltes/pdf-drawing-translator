# -*- coding: utf-8 -*-
"""文字层文档（说明文档 / 图文册）的排版基线，与 _ocr_baseline.py 互补。

为什么单独一个脚本：_ocr_baseline 测的是「整页渲染 + 位图 OCR + 填充块盖字」
那条路（转曲图纸专用），而 RFQ、Renderings 这类文件有完整文字层，
走的是 extract_groups → build_paragraphs → plan_group → write_paragraph →
redaction 擦除 这一条，两者的失效方式完全不同，不能混着算。

假译文按目标语言生成：
  · 英→中：按「英文 100 字符 ≈ 32 个汉字」造中文串。英译中的显示宽度
    约为原文的 0.6 倍，如果这边还拿英文假词顶着写，会凭空造出一堆折行
    和缩字号，量出来的数字全是假的。
  · 中→英：沿用 _policy_mock 的 2.6 倍膨胀口径（与本项目实测一致）。

用法：
  py -3.14 _text_baseline.py            # 跑桌面新增两份（英→中）
  py -3.14 _text_baseline.py a.pdf b.pdf  # 指定文件，方向仍按文件名后缀猜
"""
import hashlib
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import pdf_engine as PE
from core.translate import load_config

HERE = os.path.dirname(os.path.abspath(__file__))
DESK = r"C:\Users\stanl\Desktop"
OUT_DIR = os.path.join(HERE, "_text_out")

DEFAULT_FILES = [
    (os.path.join(DESK, "DES-FFW-40-C_RevC_RFQ.pdf"), "en", "zh"),
    (os.path.join(DESK, "DES-FFW-40-C_RevC_Renderings.pdf"), "en", "zh"),
]

# 造中文假译文用的字池：只求字形密度接近，不求语义
POOL = "材料规格说明安装支架底座护栏表面处理数量尺寸重量颜色结构连接紧固件"

# 目标语言。translate_batch 收到的第二个元素是**源**语言（units 里存的是
# detect_lang 的结果），不是目标语言，所以造什么文字必须看这一边。
DST = "zh"


def fake_translate_batch(items):
    """把翻译层整体换掉，返回固定串；同输入必同输出，两次运行只差排版代码。

    注意 items 里第二项是源语言：process_pdf 把 detect_lang 的结果原样
    塞进 units，翻译层自己是按配置的目标语言出译文的。所以这里一律按
    模块级 DST 决定造中文还是英文假词。
    """
    out = []
    for text, _src in items:
        h = hashlib.md5((text + "|" + DST).encode("utf-8")).hexdigest()
        if DST == "zh":
            # 英→中：按词数估字数，约 1.6 个汉字/英文词（"Mass"→2 字、
            # 10 词的规格句→16 字），再用 0.45 倍字符数封顶。
            # 之前按 0.32 倍字符数、且最低 4 字，会把 "Mass" 这类短标注
            # 撑成 4 个汉字，凭空造出缩字号和右溢，量出来的数全是假的。
            words = max(1, len(text.split()))
            n = max(1, min(int(round(words * 1.6)), int(len(text) * 0.45) or 1))
            s = "".join(POOL[int(h[i % 32:i % 32 + 2], 16) % len(POOL)]
                        for i in range(n))
        else:
            # 中→英：按 2.6 倍膨胀，跟实测比例一致
            n = max(6, int(len(text) * 2.6))
            base = (h * ((n // len(h)) + 2))[:n]
            s = " ".join(base[i:i + 5] for i in range(0, len(base), 5))
        out.append(s)
    return out


def spans_of(page):
    """取页面上所有非空文字片段及其包围框。"""
    rows = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            for s in l.get("spans", []):
                if s.get("text", "").strip():
                    rows.append({"rect": pymupdf.Rect(s["bbox"]),
                                 "size": s.get("size", 0),
                                 "text": s["text"]})
    return rows


def overlap(a, b):
    r = a & b
    return 0.0 if r.is_empty else r.get_area()


def pair(src_spans, out_spans):
    """每个输出片段配一个源片段：取重叠面积最大的那个（同页内）。"""
    res = []
    for o in out_spans:
        best, bi = 0.0, -1
        for i, s in enumerate(src_spans):
            ov = overlap(o["rect"], s["rect"])
            if ov > best:
                best, bi = ov, i
        res.append((o, src_spans[bi] if bi >= 0 and best > 0 else None, best))
    return res


def ink_in(page, rect, skip_rects):
    """数 rect 内、除去自身文字框之外还剩多少墨 —— 判断原字有没有擦干净。"""
    import numpy as np
    Z = 150 / 72.0
    pix = page.get_pixmap(dpi=150)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        pix.height, pix.width, pix.n)[:, :, :3].astype(int)
    dark = arr.sum(axis=2) < 660
    x0, y0, x1, y1 = (int(round(v * Z)) for v in
                      (rect.x0, rect.y0, rect.x1, rect.y1))
    x0, y0 = max(x0, 0), max(y0, 0)
    x1, y1 = min(x1, dark.shape[1]), min(y1, dark.shape[0])
    if x1 <= x0 or y1 <= y0:
        return 0, 0
    sub = dark[y0:y1, x0:x1].copy()
    for r in skip_rects:
        sx0, sy0, sx1, sy1 = (int(round(v * Z)) for v in
                              (r.x0, r.y0, r.x1, r.y1))
        ax0, ay0 = max(sx0, x0), max(sy0, y0)
        ax1, ay1 = min(sx1, x1), min(sy1, y1)
        if ax1 > ax0 and ay1 > ay0:
            sub[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = False
    return int(sub.sum()), int(sub.size)


def detail(r, limit=20):
    """把最该看的几条挑出来：右溢出最大的、叠字的、疑似丢字的。"""
    rows = r["rows"]
    flat = []
    for row in rows:
        for o in row["overs"]:
            flat.append((o, row["page"]))
    flat.sort(reverse=True)
    print("\n  右溢出最大的 %d 条（输出右边界 - 源右边界，pt）：" % min(limit, len(flat)))
    for o, p in flat[:limit]:
        print("    p%-2d %+7.1f" % (p, o))
    if r.get("lost"):
        print("\n  疑似丢字 %d 条，前 10：" % len(r["lost"]))
        for x in r["lost"][:10]:
            print("    p%-2d 覆盖%3.0f%%  %s" % (x[0], x[1] * 100, x[2][:56]))
    if r.get("clashes"):
        print("\n  叠字 %d 处，前 10：" % len(r["clashes"]))
        for x in r["clashes"][:10]:
            print("    p%-2d %s || %s" % (x[0], x[1][:26], x[2][:26]))


def run(src, src_lang, dst_lang):
    global DST
    DST = dst_lang
    name = os.path.basename(src)
    out = os.path.join(OUT_DIR, name)
    st = {}
    t0 = time.time()
    PE.process_pdf(src, out, None, render_preview=False,
                   translate_batch=fake_translate_batch, scan_images=False,
                   stats_out=st, unit_mode="metric", verify=True,
                   dst_lang=dst_lang, src_lang=src_lang)
    sec = time.time() - t0

    # ---- 结果侧度量：只比输入输出两个 PDF，不看内部实现 ----
    d_src = pymupdf.open(src)
    d_out = pymupdf.open(out)
    rows, lost, clashes = [], [], []
    for pno in range(min(d_src.page_count, d_out.page_count)):
        sp_s, sp_o = spans_of(d_src[pno]), spans_of(d_out[pno])
        pairs = pair(sp_s, sp_o)
        ratios, overs, changed = [], [], 0
        for o, s, ov in pairs:
            if s is None:
                continue
            # 只统计「文字真被换掉」的片段；未译/原样保留的英文不参与字号统计
            if o["text"].strip() == s["text"].strip():
                continue
            changed += 1
            if s["size"] >= 3:
                ratios.append(o["size"] / s["size"])
            # 右溢出：输出右边界比源片段右边界多出多少
            overs.append(o["rect"].x1 - s["rect"].x1)
        # 叠字：两个输出片段框重叠超过较小框的 35%
        clash = 0
        for i in range(len(sp_o)):
            for j in range(i + 1, len(sp_o)):
                a, b = sp_o[i]["rect"], sp_o[j]["rect"]
                ov = overlap(a, b)
                if ov > 0 and ov > min(a.get_area(), b.get_area()) * 0.35:
                    clash += 1
                    clashes.append((pno + 1, sp_o[i]["text"], sp_o[j]["text"]))
        # 丢字：源片段被擦掉后，对应位置没有新文字盖上（覆盖率 < 20%）
        for s_ in sp_s:
            if s_["rect"].get_area() < 4 or len(s_["text"].strip()) < 2:
                continue
            cov = sum(overlap(s_["rect"], o["rect"]) for o in sp_o)
            if cov / s_["rect"].get_area() < 0.2:
                lost.append((pno + 1, cov / s_["rect"].get_area(), s_["text"]))
        # 残留墨：源片段框内、扣掉输出文字后还剩的墨
        skip = [o["rect"] for o in sp_o]
        res_ink = res_area = 0
        for s in sp_s:
            if s["rect"].width < 2 or s["rect"].height < 2:
                continue
            a, b = ink_in(d_out[pno], s["rect"], skip)
            res_ink += a
            res_area += b
        rows.append(dict(page=pno + 1, src=len(sp_s), out=len(sp_o),
                         changed=changed, ratios=ratios, overs=overs,
                         clash=clash, res=res_ink, res_area=res_area))
    d_src.close()
    d_out.close()
    return dict(name=name, out=out, st=st, sec=sec, rows=rows,
                lost=lost, clashes=clashes)


def guess_lang(path):
    """按汉字占比判方向：>5% 算中文源，否则英文源。"""
    d = pymupdf.open(path)
    t = "".join(p.get_text() or "" for p in d)
    d.close()
    cjk = sum(1 for c in t if "\u4e00" <= c <= "\u9fff")
    return ("zh", "en") if cjk > len(t) * 0.05 else ("en", "zh")


def main():
    args = sys.argv[1:]
    jobs = DEFAULT_FILES
    if args:
        jobs = []
        for a in args:
            sl, dl = guess_lang(a) if os.path.exists(a) else ("en", "zh")
            jobs.append((a, sl, dl))
    os.makedirs(OUT_DIR, exist_ok=True)

    results = []
    print("%-34s %4s %6s %6s %6s %7s %7s %8s %7s"
          % ("文件", "页", "源片段", "新写入", "叠字", "字号中位", "右溢>3pt",
             "残留墨%", "用时"))
    for src, sl, dl in jobs:
        if not os.path.exists(src):
            print("跳过（不存在）:", src)
            continue
        r = run(src, sl, dl)
        results.append(r)
        ratios = [x for row in r["rows"] for x in row["ratios"]]
        overs = [o for row in r["rows"] for o in row["overs"]]
        n_src = sum(row["src"] for row in r["rows"])
        n_chg = sum(row["changed"] for row in r["rows"])
        n_clash = sum(row["clash"] for row in r["rows"])
        ink = sum(row["res"] for row in r["rows"])
        area = sum(row["res_area"] for row in r["rows"]) or 1
        over3 = sum(1 for o in overs if o > 3)
        print("%-34s %4d %6d %6d %6d %7.2f %7d %8.3f %6.1fs"
              % (r["name"][:32], len(r["rows"]), n_src, n_chg, n_clash,
                 statistics.median(ratios) if ratios else 0, over3,
                 ink / area * 100, r["sec"]))
        # 未译清单（假译文路径下若有，说明候选阶段就漏了，不是模型问题）
        rep = r["st"].get("review")
        print("   targets=%s translated=%s 未译=%s 复核问题=%s 复核轮次=%s"
              % (r["st"].get("targets"), r["st"].get("translated"),
                 len(r["st"].get("untranslated") or []),
                 len(getattr(rep, "issues", []) or []),
                 getattr(rep, "round", "-")))
        for it in (getattr(rep, "issues", []) or [])[:8]:
            print("      [%s] p%s %s" % (getattr(it, "kind", "?"),
                                        getattr(it, "page", "?"),
                                        str(getattr(it, "detail", "") or "")[:80]))
        detail(r)
        un = r["st"].get("untranslated") or []
        if un:
            print("   未译 %d 条，前 5：" % len(un))
            for u in un[:5]:
                print("     ", str(u)[:100])

    if len(results) == 1:
        r = results[0]
        print("\n--- %s 逐页 ---" % r["name"])
        for row in r["rows"]:
            med = statistics.median(row["ratios"]) if row["ratios"] else 0
            print("  p%-2d 源%3d 出%3d 改%3d 字号中位%.2f 叠%d 残留%d/%d"
                  % (row["page"], row["src"], row["out"], row["changed"],
                     med, row["clash"], row["res"], row["res_area"]))


if __name__ == "__main__":
    main()
