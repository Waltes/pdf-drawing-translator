# -*- coding: utf-8 -*-
"""桌面 5 份「文字转曲」图纸的整页 OCR 路径基线。

为什么要单独测这条路：
    桌面 9 份源文件里，5 份（22 页）一个文字层都没有 —— 字体表空、
    get_texttrace 为 0、每页几千条贝塞尔曲线，汉字被 CAD 导成了图形。
    这几份只能走「整页 OCR：盖掉原文再写译文」，跟文字层的排版
    不是同一套代码（image_text.py / paint_plans），要单独量。

翻译层换成确定性假译文，长度按中译英 2.6 倍膨胀：
    · OCR 是真的（本地 rapidocr），识别质量可以当真；
    · 译文措辞是假的，但长度接近真实，字号压缩、压框、折行都会照常触发；
    · 固定 hash 保证两次跑结果一致，改动前后能对比。

用法：
    py -3.14 _ocr_baseline.py            只量，不落盘
    py -3.14 _ocr_baseline.py --render   额外把每份输出第 1 页渲成 png
"""
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import edition as ED
from core import image_text as IT
from core import pdf_engine as PE

# 桌面上的真实客户是 DYNAMIC 定制版：strict_layout=1、uppercase=1。
# 这两项都改变排版结果（严格模式不做同类同字号归并、跳过字号归类），
# 不切过去量出来的数字不代表客户看到的东西。直接改模块函数，不动 edition.json
# —— 那份文件是打包脚本管的，手改会被下次打包覆盖。
if "--dynamic" in sys.argv:
    ED.strict_layout = lambda: True
    ED.upper_case = lambda: True

DESK = r"C:\Users\stanl\Desktop"
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "_ocr_out_dyn" if "--dynamic" in sys.argv else "_ocr_out")

# 桌面 5 份转曲图纸（文字层全无）
TARGETS = [
    "3.05米护栏托盘示意图2026-11-10.pdf",
    "3.05米黑色护栏示意图汇总2026-11-18.pdf",
    "斜撑底座示意图2026-11-15(1).pdf",
    "新储物柜示意图2025-12-19.pdf",
    "无侧板分体地毯托盘示意图2026-11-19.pdf",
]


# ---------------- 假翻译：同输入必同输出 ----------------
CAND_LOG = []   # 每次 translate_batch 收到的候选条数（= 过筛后真正要译的条数）


UPPER = "--dynamic" in sys.argv   # 定制版译文全大写，字宽略增，要跟着变


def fake_translate(text):
    """按源文 hash 造固定假译文，长度按中译英 2.6 倍放大。"""
    h = hashlib.md5(text.encode("utf-8")).hexdigest()
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    ratio = 2.6 if cjk > len(text) * 0.3 else 1.15
    n = max(6, int(len(text) * ratio))
    base = (h * ((n // len(h)) + 2))[:n]
    out = " ".join(base[i:i + 5] for i in range(0, len(base), 5))
    return out.upper() if UPPER else out


def fake_batch(items):
    """translate_batch 收到的就是「过筛后要翻的候选」—— 顺手记下条数。

    OCR 识别出来的一堆纯数字（尺寸、编号）在这一步之前就被滤掉了，
    没有这个分母，会把「按设计不翻的数字」误算成漏译。
    """
    CAND_LOG.append(len(items))
    return [fake_translate(t) for t, _hint in items]


# ---------------- 探针：记录 OCR / 排版两处内部数据 ----------------
class Probe:
    """把 image_text 里两个函数包一层，抄下它本来就算出来的东西。

    不碰逻辑，只在函数前后挂计数 —— 否则要改源码才拿得到分母。
    """

    def __init__(self):
        self.ocr_items = 0     # OCR 识别出来的原始条目数（未经置信度过滤）
        self.writes = []       # 每一条真正落笔的译文
        self._orig_paint = IT.paint_plans
        self._orig_ocr = IT._get_ocr

    def __enter__(self):
        me = self

        def paint_spy(page, plans, report=None):
            n = me._orig_paint(page, plans, report)
            for p in plans:
                c, out, size = p[0], p[1], p[3]
                lines = p[5]
                place = p[7] if len(p) > 7 and p[7] is not None else c["rect"]
                me.writes.append({
                    "page": page.number + 1,
                    "src": c["text"],
                    "out": out,
                    "size": size,
                    "nlines": len(lines or []),
                    "box_h": c["rect"].height,
                    "box_w": c["rect"].width,
                    # ink_h = 从像素量出来的原字实际墨迹高（pt），
                    # 才是「原文多大」的真分母；OCR 框高会被多行合并、
                    # 竖排、引线撑歪，拿它当分母会算出假压缩。
                    "ink_h": c.get("ink_h") or 0.0,
                    "place_h": place.height,
                    "place_w": place.width,
                    "vertical": bool(c.get("vertical")),
                    "slant": bool(c.get("slant_paint")),
                    # 盖字用的填充矩形：残留检测要知道「本该盖掉的区域」在哪
                    "fill": [round(v, 3) for v in p[2]] if p[2] is not None else None,
                })
            return n

        def ocr_spy():
            real = me._orig_ocr()

            def wrapped(path):
                result, cost = real(path)
                me.ocr_items += len(result or [])
                return result, cost

            return wrapped

        IT.paint_plans = paint_spy
        IT._get_ocr = ocr_spy
        return self

    def __exit__(self, *exc):
        IT.paint_plans = self._orig_paint
        IT._get_ocr = self._orig_ocr
        return False


def run_one(name, render=False):
    src = os.path.join(DESK, name)
    out = os.path.join(OUT_DIR, name)
    st = {}
    probe = Probe()
    CAND_LOG.clear()
    t0 = time.time()
    with probe:
        PE.process_pdf(src, out, None,
                       translate_batch=fake_batch,
                       scan_images=True,
                       ocr_full_pages=True,     # 整页 OCR：转曲图走这条
                       render_preview=False,
                       stats_out=st,
                       unit_mode="metric",
                       src_lang="zh",
                       dst_lang="en",
                       verify=False)
    dt = time.time() - t0
    d = pymupdf.open(out)
    pages = d.page_count
    if render:
        d[0].get_pixmap(dpi=110).save(
            os.path.join(OUT_DIR, "_p1_%s.png" % name.split(".")[0][:12]))
    d.close()
    return dict(name=name, out=out, st=st, writes=probe.writes, pages=pages,
                ocr_items=probe.ocr_items, cand=sum(CAND_LOG), cand_pages=len(CAND_LOG),
                sec=dt)


def ratio(w):
    """字号占原字墨迹高的几成。<1 表示被压缩，越小人越难认。"""
    return w["size"] / max(w["ink_h"], 0.1)


def residue(out_path, writes):
    """数「该盖掉的地方还剩多少墨」—— 原字没盖干净，就会在填充块里留下碎屑。

    判据：
      · 只看填充块内部（向内收 1pt，避开填充边缘的抗锯齿）；
      · 再减掉已写文字的包围框（输出页文字层直接给，比算出来的落点框准）；
      · 剩下的墨点就是原字的残肢。

    为什么可信：填充是画在原有内容之上的，块内原本的图线、原字都该被盖住。
    块内还有墨、又不是我们写的字，只可能是没盖净。
    """
    import numpy as np
    doc = pymupdf.open(out_path)
    byp = {}
    for w in writes:
        byp.setdefault(w["page"], []).append(w)
    rows = []
    for pno, ws in sorted(byp.items()):
        page = doc[pno - 1]
        Z = 150 / 72.0
        pix = page.get_pixmap(dpi=150)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
            pix.height, pix.width, pix.n)[:, :, :3].astype(int)
        dark = arr.sum(axis=2) < 660          # 非白就算墨（含浅绿文字）
        spans = [pymupdf.Rect(s["bbox"])
                 for b in page.get_text("dict")["blocks"]
                 for l in b.get("lines", []) for s in l.get("spans", [])
                 if s.get("text", "").strip()]
        ink, area = 0, 0
        for w in ws:
            if not w.get("fill"):
                continue
            f = pymupdf.Rect(w["fill"]) + (1, 1, -1, -1)   # 收 1pt 避边缘
            f = f & page.rect
            if f.is_empty or f.width < 1 or f.height < 1:
                continue
            x0, y0, x1, y1 = (int(round(v * Z)) for v in
                              (f.x0, f.y0, f.x1, f.y1))
            y1 = min(y1, dark.shape[0])
            x1 = min(x1, dark.shape[1])
            if y1 <= y0 or x1 <= x0:
                continue
            sub = dark[y0:y1, x0:x1].copy()
            area += sub.size
            for s in spans:                      # 抹掉自己写的字
                sx0, sy0, sx1, sy1 = (int(round(v * Z)) for v in
                                      (s.x0, s.y0, s.x1, s.y1))
                ax0, ay0 = max(sx0, x0), max(sy0, y0)
                ax1, ay1 = min(sx1, x1), min(sy1, y1)
                if ax1 > ax0 and ay1 > ay0:
                    sub[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = False
            ink += int(sub.sum())
        rows.append((pno, ink, area))
    doc.close()
    return rows


def main():
    render = "--render" in sys.argv
    os.makedirs(OUT_DIR, exist_ok=True)
    rows = []
    for name in TARGETS:
        try:
            r = run_one(name, render=render)
        except Exception as exc:
            print("[失败] %s：%s: %s" % (name, type(exc).__name__, exc))
            continue
        rows.append(r)
        W = r["writes"]
        st = r["st"]
        over = [w for w in W if ratio(w) < 0.6]
        tiny = [w for w in W if w["size"] < 6.0]
        res = residue(r["out"], W) if "--residue" in sys.argv else []
        r["residue"] = sum(x[1] for x in res)
        print("%-30s 页%2d OCR%4d→候选%4d→写%4d 未译%2d 折%3d 压<6成%2d <6pt%2d %5.1fs"
              % (name[:28], r["pages"], r["ocr_items"], r["cand"], len(W),
                 len(st.get("untranslated") or []),
                 sum(1 for w in W if w["nlines"] > 1), len(over), len(tiny),
                 r["sec"]), end="")
        if r.get("residue") is not None and "--residue" in sys.argv:
            print("  残留墨点 %d" % r["residue"], end="")
        print()

    # 汇总
    allw = [w for r in rows for w in r["writes"]]
    if allw:
        import statistics
        rs = sorted(ratio(w) for w in allw if w["ink_h"] >= 2)
        sizes = sorted(w["size"] for w in allw)
        print("\n合计写入 %d 条" % len(allw))
        print("字号绝对值：中位 %.1fpt，最小 %.1fpt，<6pt 共 %d 条（%.0f%%）"
              % (statistics.median(sizes), sizes[0],
                 sum(1 for s in sizes if s < 6),
                 100.0 * sum(1 for s in sizes if s < 6) / len(sizes)))
        print("字号/原字高：中位 %.2f，10%% 分位 %.2f，最小 %.2f"
              % (statistics.median(rs), rs[int(len(rs) * 0.1)], rs[0]))
        worst = sorted((w for w in allw if w["ink_h"] >= 2),
                       key=lambda w: ratio(w))[:8]
        print("\n压得最狠的 8 条：")
        for w in worst:
            print("  p%-2d 原字高%5.1f 字号%5.1f 比%4.2f 折%d行 %-22s"
                  % (w["page"], w["ink_h"], w["size"], ratio(w),
                     w["nlines"], w["src"][:18]))


if __name__ == "__main__":
    main()
