# 验收工具：译文 PDF -> Word -> 再让 Word 自己导出 PDF -> 逐条比对文字位置
#
# 为什么要绕这一圈：docx 里写的是什么坐标不代表 Word 认什么坐标。
# 只有让 Word 自己渲染一遍，才能看出「框放对了没有、行距顶到哪、字有没有被裁」。
# 只在本机跑（需要装 Office），不进安装包，也不被程序调用。
#
#   python _word_check.py                     # 跑默认样本
#   python _word_check.py a.pdf b.pdf         # 指定文件
import os
import sys
import traceback

import pymupdf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import word_export

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_word")
DEFAULT = ["_batch/8_tuopan1119.pdf", "_batch/7_br01.pdf", "_batch/3_hulan1118.pdf"]


def docx_to_pdf(docx_path, pdf_path):
    """用本机 Word 把 docx 导成 PDF。Word 不在就抛异常，由调用方报"""
    import win32com.client as wc
    app = wc.DispatchEx("Word.Application")
    app.Visible = False
    app.DisplayAlerts = 0
    try:
        d = app.Documents.Open(os.path.abspath(docx_path), ReadOnly=False,
                              AddToRecentFiles=False)
        d.SaveAs(os.path.abspath(pdf_path), FileFormat=17)   # 17 = PDF
        d.Close(0)
    finally:
        try:
            app.Quit()
        except Exception:
            pass


def _norm(t):
    """比对用的归一化：Word 会把不间断空格、软连字符之类重新编码，
    原样比会把「排好了但字符不同」误判成「没排出来」"""
    return (t.replace("\xa0", " ").replace("\u00ad", "")
             .replace("\u200b", "").strip())


def spans_of(page):
    """
    取文字块。**带 origin（基线起点）**。

    比对必须用基线，不能用 bbox 顶：bbox 顶 = 基线 - 字体 ascent，
    而源 PDF 的 Helvetica 和 Word 排出来的 Arial 的 ascent 不一样
    （0.72em vs 0.90em），拿 bbox 顶比，字明明画在一条线上也会显示差 2~3pt，
    逼着人去调一个本来没错的参数。基线是几何量，跟字体无关。
    """
    out = []
    for b in page.get_text("dict").get("blocks", []):
        if b.get("type") != 0:
            continue
        for line in b.get("lines", []):
            for s in line.get("spans", []):
                t = s.get("text", "").strip()
                if t:
                    out.append((t, tuple(s["bbox"]), s["size"], tuple(s["origin"])))
    return out


def compare(src_pdf, out_pdf):
    """逐条比对：同一段文字在两份 PDF 里的基线起点差多少"""
    a = pymupdf.open(src_pdf)
    b = pymupdf.open(out_pdf)
    print(f"   页数 {len(a)} vs {len(b)}")
    rows = []
    for i in range(min(len(a), len(b))):
        sa = spans_of(a[i])
        sb = spans_of(b[i])
        used = set()
        for t, box, size, org in sa:
            hit = None
            for j, (t2, _b2, _s2, org2) in enumerate(sb):
                if j in used or _norm(t2) != _norm(t):
                    continue
                hit = (j, org2)
                break
            if hit is None:
                rows.append((999, 999, i + 1, t[:30], size, "Word 里没找到"))
                continue
            used.add(hit[0])
            dx = hit[1][0] - org[0]
            dy = hit[1][1] - org[1]
            rows.append((abs(dx), abs(dy), i + 1, t[:30], size, f"dx={dx:+.2f} dy={dy:+.2f}"))
    rows.sort(reverse=True)
    ok = [r for r in rows if r[0] < 900]
    if ok:
        dxs = sorted(r[0] for r in ok)
        dys = sorted(r[1] for r in ok)
        print(f"   基线水平偏差 中位 {dxs[len(dxs) // 2]:.2f}pt 最大 {max(dxs):.2f}pt")
        print(f"   基线垂直偏差 中位 {dys[len(dys) // 2]:.2f}pt 最大 {max(dys):.2f}pt")
    miss = [r for r in rows if r[0] >= 900]
    if miss:
        print(f"   Word 里找不到的文字 {len(miss)} 条")
    print("   偏差最大的 5 条：")
    for w in rows[:5]:
        print(f"     第{w[2]}页 {w[5]}  {w[3]!r}  {w[4]:.1f}pt")
    a.close()
    b.close()
    return rows


def render(pdf, png, dpi=110):
    d = pymupdf.open(pdf)
    d[0].get_pixmap(dpi=dpi).save(png)
    d.close()


def main():
    os.makedirs(OUT, exist_ok=True)
    files = sys.argv[1:] or DEFAULT
    for f in files:
        if not os.path.exists(f):
            print("跳过（不存在）", f)
            continue
        print("=" * 64)
        print(f)
        base = os.path.splitext(os.path.basename(f))[0]
        dx = os.path.join(OUT, base + ".docx")
        rp = os.path.join(OUT, base + "_word.pdf")
        info = word_export.export_pdf(f, dx)
        print(f"   导出：{info['pages']} 页 / {info['boxes']} 个文本框 / "
              f"{info['seconds']}s / 底图 {info['images'] // 1024} KB / "
              f"docx {os.path.getsize(dx) // 1024} KB")
        try:
            docx_to_pdf(dx, rp)
            render(f, os.path.join(OUT, base + "_orig.png"))
            render(rp, os.path.join(OUT, base + "_word.png"))
            compare(f, rp)
        except Exception:
            print("   Word 回渲染失败（比对跳过）：")
            traceback.print_exc()


if __name__ == "__main__":
    main()
