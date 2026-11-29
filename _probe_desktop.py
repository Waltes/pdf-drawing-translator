# -*- coding: utf-8 -*-
"""桌面 PDF 源文件体检：页数、文字量、线条/图片占比、源语言。

只做统计，不改文件。用于确认测试语料到底长什么样。
"""
import os
import re
import sys

import fitz

DESK = r"C:\Users\stanl\Desktop"

# 排除已是输出的文件：翻译/测试产物
SKIP_PAT = re.compile(r"(_translated|^【翻译|^【测试)")

CJK = re.compile(r"[\u4e00-\u9fff]")
LAT = re.compile(r"[A-Za-z]")


def probe(path):
    doc = fitz.open(path)
    pages = doc.page_count
    chars = 0
    cjk = 0
    lat = 0
    lines = 0      # 矢量绘制指令数（近似线条密度）
    img_area = 0.0  # 图片覆盖面积占页面比例（取最大页）
    text_blocks = 0
    max_img = 0.0
    for pg in doc:
        txt = pg.get_text("text") or ""
        chars += len(txt.strip())
        cjk += len(CJK.findall(txt))
        lat += len(LAT.findall(txt))
        try:
            drawings = pg.get_drawings()
            lines += len(drawings)
        except Exception:
            pass
        blocks = pg.get_text("dict").get("blocks", [])
        text_blocks += sum(1 for b in blocks if b.get("type") == 0)
        area = abs(pg.rect.width * pg.rect.height) or 1
        cov = 0.0
        for b in blocks:
            if b.get("type") == 1:
                r = fitz.Rect(b["bbox"])
                cov += abs(r.width * r.height)
        max_img = max(max_img, cov / area)
    img_area = max_img
    # 语言判定：汉字数量 vs 拉丁字母数量
    if cjk == 0 and lat == 0:
        lang = "无文字"
    elif cjk >= lat * 0.3:
        lang = "中"
    else:
        lang = "英"
    doc.close()
    return dict(pages=pages, chars=chars, cjk=cjk, lat=lat, lines=lines,
                text_blocks=text_blocks, img=img_area, lang=lang)


def main():
    files = [f for f in sorted(os.listdir(DESK))
             if f.lower().endswith(".pdf") and not SKIP_PAT.search(f)]
    print("%-52s %4s %6s %5s %5s %6s %6s %5s %s" %
          ("文件", "页", "字符", "汉字", "字母", "绘制", "文字块", "图占", "语言"))
    print("-" * 110)
    rows = []
    for f in files:
        p = os.path.join(DESK, f)
        try:
            r = probe(p)
        except Exception as e:
            print("%-52s 读取失败：%s" % (f[:50], e))
            continue
        rows.append((f, r))
        print("%-52s %4d %6d %5d %5d %6d %6d %5.2f %s" %
              (f[:50], r["pages"], r["chars"], r["cjk"], r["lat"],
               r["lines"], r["text_blocks"], r["img"], r["lang"]))
    print("-" * 110)
    print("源文件合计 %d 份" % len(rows))


if __name__ == "__main__":
    main()
