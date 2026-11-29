# -*- coding: utf-8 -*-
"""
按版面特征给 PDF 分类：能不能放弃「原位回填」。

只做一件事，判定分三档：
  DRAW  有图形（图纸）      → 必须原位回填，走现有链路
  SCAN  扫描件（整页是图）  → 必须原位回填，且需要 OCR
  TEXT  纯文字（单据/说明书）→ 可以走「转结构化格式再翻」这条路

判据为什么这么定（依据是 9 个已知样本的实测）：
  · 矢量线条/页 > 500  → 有图形。图纸普遍 1100~4000，纯文字文档 < 200
  · 图片面积 > 12%     → 有图形。应对「图形被栅格化」的图纸
    （br01 就是这种：线条只剩 61/页，但 18% 页面面积是图片）
  · 图片面积 > 80% 且 文字 < 100 字/页 → 扫描件

判错的方向是安全的：宁可判成 DRAW（走原位回填），也不误判成 TEXT。
误判成 DRAW 只是没走更省事的路，不会产出坏文件；反过来才会。

用法：
  py -3.14 _classify_docs.py <目录或文件> [更多...]
  py -3.14 _classify_docs.py --all      # 统计默认的几个目录
选项：
  --pages N   每份最多看前 N 页（默认 6，判定"有没有图形"够用了）
  --verbose   逐份列出，默认只列 TEXT 和 SCAN
"""
import os
import sys
import time

import pymupdf

# ---- 判据阈值（都来自实测样本的分界，不要随手改）----
# 分三档而不是两档，是因为存在真正分不清的文件：
#   7_br01（图纸，但图形被栅格化）图 21%、线 69
#   RFQ（询价单）              图 12%、线 94
# 两者在文本统计上只差 9 个百分点 —— 任何单一阈值都会误判其中一边。
# 所以中间地带不硬判，标 UNCERTAIN 让用户自己看一眼。
LINES_PER_PAGE = 500      # 线 > 此值 → 确定有图形（图纸普遍 1100~4000）
IMG_AREA_DRAW = 0.15      # 图 > 此值 → 确定有图形（应对栅格化图纸）
LINES_TEXT = 100          # 线 < 此值 且（原设 200 会把 Fence Wheel Bracket 误判成 TEXT）
IMG_AREA_TEXT = 0.08      # 图 < 此值 → 确定是纯文字文档
SCAN_IMG_RATIO = 0.80     # 图片面积超过此值 → 扫描件
SCAN_CHARS_PER_PAGE = 100  # 配合上一条：文字也要足够少才算扫描件

# ⚠ 已知局限（2026-11-29 拿 350 份真实微信文件验证过）：
#   这套判据在真实数据上**不可靠**，只适合粗筛，不能拿它做自动路由。实测反例：
#     · Fence Wheel Bracket10.30.pdf  真图纸，线 182/页、图 0% → 判成 TEXT
#     · TP-11月爆款内容ppt.pdf          PPT，图 18%          → 判成 DRAW
#   原因是工程图纸、PPT 导出、研报、发票这几类在这几个指标上分布严重重叠，
#   任何阈值都只能把其中一边判对。
#   真能分开的是**文件名**（图号 / 零件名 / 项目代号），不是版面指标。
#   要判断"这份文件该不该走转格式翻译"，别依赖本脚本的结论，看文件名。

DEFAULT_DIRS = [
    r"C:\Users\stanl\Documents\xwechat_files\F100002984032727_9834\msg\file",
    r"C:\Users\stanl\Downloads",
    r"C:\Users\stanl\Desktop",
    r"C:\Users\stanl\Documents",
]


def measure(path, max_pages=6):
    """量一份 PDF 的版面特征。任何异常都返回 None，不中断整批。"""
    try:
        doc = pymupdf.open(path)
    except Exception:
        return None
    if doc.page_count == 0:
        doc.close()
        return None

    n_scan = min(doc.page_count, max_pages)
    lines = 0            # 矢量绘图条目数
    img_area = 0.0       # 图片累计面积（占页面比例，逐页累加）
    chars = 0
    sizes = []
    for i in range(n_scan):
        p = doc[i]
        sizes.append((round(p.rect.width), round(p.rect.height)))
        chars += len(p.get_text().strip())
        # get_drawings 在复杂图纸上很慢，用 cdrawings 取条目数（快得多）
        try:
            lines += len(p.get_cdrawings())
        except Exception:
            try:
                lines += len(p.get_drawings())
            except Exception:
                pass
        pa = abs(p.rect)
        try:
            for info in p.get_image_info():
                r = pymupdf.Rect(info["bbox"])
                img_area += (abs(r) / pa) if pa else 0.0
        except Exception:
            pass
    total = doc.page_count
    doc.close()

    per_page_lines = lines / float(n_scan)
    per_page_img = min(img_area / n_scan, 1.0)     # 多张图会叠加，夹到 1
    per_page_chars = chars / float(n_scan)

    if per_page_img >= SCAN_IMG_RATIO and per_page_chars < SCAN_CHARS_PER_PAGE:
        kind = "SCAN"
    elif per_page_lines > LINES_PER_PAGE or per_page_img > IMG_AREA_DRAW:
        kind = "DRAW"          # 确定有图形
    elif per_page_lines < LINES_TEXT and per_page_img < IMG_AREA_TEXT:
        kind = "TEXT"          # 确定是纯文字
    else:
        kind = "UNCERT"        # 落在模糊带：可能是带插图的说明文档，也可能是栅格化图纸

    return {
        "kind": kind,
        "pages": total,
        "page": "%dx%d" % sizes[0],
        "lines": per_page_lines,
        "img": per_page_img,
        "chars": per_page_chars,
    }


def collect(targets):
    files = []
    for t in targets:
        if os.path.isfile(t) and t.lower().endswith(".pdf"):
            files.append(t)
        elif os.path.isdir(t):
            for root, _dirs, names in os.walk(t):
                for nm in names:
                    if nm.lower().endswith(".pdf"):
                        files.append(os.path.join(root, nm))
    # 去重（同一文件可能被软链或在多个目录）
    seen = set()
    uniq = []
    for f in files:
        key = os.path.realpath(f)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
    return uniq


def main():
    args = [a for a in sys.argv[1:]]
    verbose = "--verbose" in args
    args = [a for a in args if not a.startswith("--") or a == "--all"]
    max_pages = 6
    if "--pages" in sys.argv:
        i = sys.argv.index("--pages")
        try:
            max_pages = int(sys.argv[i + 1])
        except Exception:
            pass
        if sys.argv[i + 1] in args:
            args.remove(sys.argv[i + 1])

    targets = DEFAULT_DIRS if ("--all" in sys.argv or not args) else args
    files = collect(targets)
    if not files:
        print("没找到 PDF")
        return

    print("共 %d 份，每份最多看前 %d 页\n" % (len(files), max_pages))
    stat = {"DRAW": 0, "SCAN": 0, "TEXT": 0, "UNCERT": 0, "FAIL": 0}
    text_files = []
    scan_files = []
    uncert_files = []
    t0 = time.time()

    for idx, f in enumerate(files, 1):
        m = measure(f, max_pages)
        if not m:
            stat["FAIL"] += 1
            continue
        stat[m["kind"]] += 1
        if m["kind"] == "TEXT":
            text_files.append((f, m))
        elif m["kind"] == "SCAN":
            scan_files.append((f, m))
        elif m["kind"] == "UNCERT":
            uncert_files.append((f, m))
        if verbose or m["kind"] != "DRAW":
            # 路径显示缩短，两种分隔符都处理，避免 Windows/Git Bash 混用出错
            short = f.replace("C:\\Users\\stanl\\", "~/").replace("C:/Users/stanl/", "~/")
            print("[%-6s] p%-3d %-9s 线%6.0f 图%3.0f%% 字%5.0f  %s"
                  % (m["kind"], m["pages"], m["page"], m["lines"],
                     100 * m["img"], m["chars"], short))
        if idx % 40 == 0:
            print("  ... 已处理 %d/%d，用时 %.0fs" % (idx, len(files), time.time() - t0))

    total = sum(stat.values())
    print("\n" + "=" * 74)
    print("汇总（%d 份，用时 %.0fs）" % (total, time.time() - t0))
    print("  图纸/含图形 DRAW : %-4d  %5.1f%%   必须原位回填" % (stat["DRAW"], 100.0 * stat["DRAW"] / total))
    print("  扫描件     SCAN : %-4d  %5.1f%%   必须原位 + OCR" % (stat["SCAN"], 100.0 * stat["SCAN"] / total))
    print("  纯文字     TEXT : %-4d  %5.1f%%   ← 这部分可考虑走「转格式翻译」"
          % (stat["TEXT"], 100.0 * stat["TEXT"] / total))
    print("  分不清  UNCERT : %-4d  %5.1f%%   需人工看一眼" % (stat["UNCERT"], 100.0 * stat["UNCERT"] / total))
    if stat["FAIL"]:
        print("  打不开     FAIL : %d" % stat["FAIL"])
    print("=" * 74)

    if text_files and not verbose:
        print("\n判为纯文字的（前 30 份）：")
        for f, m in text_files[:30]:
            print("  p%-3d 线%5.0f 图%3.0f%% 字%5.0f  %s"
                  % (m["pages"], m["lines"], 100 * m["img"], m["chars"],
                     os.path.basename(f)))
    if uncert_files and not verbose:
        print("\n分不清的（前 20 份，人工判断）：")
        for f, m in uncert_files[:20]:
            print("  p%-3d 线%5.0f 图%3.0f%% 字%5.0f  %s"
                  % (m["pages"], m["lines"], 100 * m["img"], m["chars"],
                     os.path.basename(f)))


if __name__ == "__main__":
    main()
