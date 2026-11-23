"""
文档型 PDF → 可编辑 docx（真表格 + 真段落）。

与 core/word_export.py 的区别，一句话：
    word_export  追求「版式一模一样」，所以用底图 + 绝对定位的浮动文本框；
    word_doc     追求「能接着编」，所以重建结构 —— 表格还原成 Word 表格，
                 段落还原成 Word 段落，让 Word 自己排版。

两者不能合并：图纸是「一张图」，重排就失真，必须绝对定位；
询价单、规格书是「一份文档」，不重排就没法加行改列。

已知边界（写在明面上，不要假装没有）：
1. 弱框线表格（只有外框、行与行之间没有横线）靠文字基线推断行，
   遇到「一格内垂直居中、邻格顶对齐」时会把文字归错行 —— 需要人工拖一下。
2. 跨页的同一个表会变成两个表，不做自动拼接。
3. 表格里的插图、勾选框等非文字元素不还原。
4. 版式与原文不会一致：字体替换、列宽按比例、行高自适应。
"""

import io
import os
import re

import pymupdf
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from core.word_export import _dedupe_ghosts, _spans_of, _has_cjk

# ---------------------------------------------------------------- 版式常量

# 正文字体。中文走雅黑（源文件是黑体系），英文走 Arial（源文件是 Helvetica）。
FONT_CJK = "微软雅黑"
FONT_LATIN = "Arial"

# 表格线粗细（Word 单位是 1/8 磅，这里 4 = 0.5pt）
BORDER_SZ = "4"

# 判断「同一行」时允许的基线差，占字号的比例。
# 取 0.5 是因为同一行里中英文混排时基线会差零点几磅（上下标、不同字族），
# 但真正换行的行距至少是字号的 1.1 倍，卡在中间不会误连。
SAME_LINE_K = 0.5

# 单元格内多段文字的行距
CELL_LINE_PT = 1.15

# 判断「这一行是上一行的续行」时允许的纵向间距，占字号的比例。
# 取 1.8：格子内换行（间距约 1.2~1.5 倍字号）算续行；
# 格子之间正常的分行间距（1.9 倍以上）算新行。
CELL_JOIN_K = 1.8

# 页面最底部这一条算页脚，不进表格（pt）。
# 表格识别会把「第 X 页，共 Y 页」框进表格底部，进 Word 就成了最后一格里的字。
FOOTER_ZONE = 30

# 判定「这是文档而不是图纸」的表格占比门槛。
# 询价单最低一页的大表占 24%，图纸标题栏不到 10%，取 20% 落在中间。
TABLE_DOC_RATIO = 0.20

# 图形主导的两条门槛：首页矢量图元数、首页位图覆盖面积比。
# 文档的图元基本只有表格线（询价单 92 个），图纸上万（托盘 1.8万）。
# 位图那条是给「图形是扫描/贴图」的图纸兜底（BR-01 只有 21 个图元）。
GRAPHIC_ITEMS = 500
GRAPHIC_AREA = 0.25


# ---------------------------------------------------------------- 表格模型

def _lines_by_baseline(spans, bbox):
    """
    把一个矩形区域里的文字按基线聚成「文本行」。

    为什么不用表格线切行：客户的询价单是**弱框线**表格 —— 只有外框和
    表头下面一条线，行与行之间根本没有横线（序号 3 和 4 就是靠留白分开的）。
    按线切会把两行并成一格，按基线聚才分得开。
    """
    x0, y0, x1, y1 = bbox
    inside = [s for s in spans
              if x0 - 2 <= s["origin"][0] <= x1 + 2
              and y0 - 2 <= s["origin"][1] <= y1 + 2]
    inside.sort(key=lambda s: s["origin"][1])
    lines, cur = [], []
    for s in inside:
        if not cur:
            cur = [s]
            continue
        prev = cur[-1]
        if abs(s["origin"][1] - prev["origin"][1]) < max(s["size"], prev["size"]) * SAME_LINE_K:
            cur.append(s)
        else:
            lines.append(cur)
            cur = [s]
    if cur:
        lines.append(cur)
    return [sorted(l, key=lambda s: s["origin"][0]) for l in lines]


def _col_bounds(table):
    """从识别结果拿列边界（竖线通常画得完整，比横线可靠）"""
    xs = set()
    for row in table.rows:
        for c in row.cells:
            if c:
                xs.add(round(c[0], 1))
                xs.add(round(c[2], 1))
    return sorted(xs)


def _assign_cols(line, cols):
    """把一行文字按横坐标归到各列"""
    cells = [[] for _ in range(max(1, len(cols) - 1))]
    for s in line:
        x = s["origin"][0]
        idx = len(cells) - 1
        for i in range(len(cells)):
            # 右边界减 1pt：贴着竖线右侧起排的字（缩进过）不该算进上一格
            if x < cols[i + 1] - 1:
                idx = i
                break
        cells[idx].append(s)
    return cells


def _table_model(table, spans, page_height=None):
    """
    生成一张表的二维模型：{cols: [x...], rows: [[cell, ...], ...]}

    cell = {
        "text": 合并后的文字（多段用 \\n 分隔）,
        "size": 字号（取该格文字的众数）,
        "bold": 是否加粗（表头判定见下）,
        "align": "left" / "center" / "right",
    }

    page_height 给了就剔除页面最底部那一条：表格识别常把页脚
    「第 X 页，共 Y 页」也框进表格底部，进 Word 后它就成了最后一格里的字。
    """
    cols = _col_bounds(table)
    if len(cols) < 2:
        return None

    if page_height:
        cut = page_height - FOOTER_ZONE
        spans = [s for s in spans if s["origin"][1] < cut]

    lines = _lines_by_baseline(spans, table.bbox)
    if not lines:
        return None

    grid = []          # 每项：{"cells": 各列 span 列表, "y0":, "y1":, "size":}
    for line in lines:
        cells = _assign_cols(line, cols)
        # 用**基线**而不是字形外框算纵向间距：外框上沿比基线高半个多字号，
        # 拿外框算间距会把「隔了一段距离的分行」算成「紧贴的续行」，
        # 「总计」就被并进上一行了。
        grid.append({
            "cells": cells,
            "y0": min(s["origin"][1] for s in line),
            "y1": max(s["origin"][1] for s in line),
            "size": max(s["size"] for s in line),
        })

    # ---- 清洗一：整行只有一个格子有字、且只有一两个字、且下一行同列也有字
    # → 这是个被竖排/换行拆开的表头（「序」+「号」、「注意」+「事项」），
    #   把孤字接到下一行同列的前面。
    i = 0
    merged = []
    while i < len(grid):
        row = grid[i]
        filled = [ci for ci, c in enumerate(row["cells"]) if c]
        if (len(filled) == 1 and i + 1 < len(grid)
                and len(grid[i + 1]["cells"][filled[0]]) > 0
                and sum(len(s["text"]) for s in row["cells"][filled[0]]) <= 2):
            ci = filled[0]
            grid[i + 1]["cells"][ci] = row["cells"][ci] + grid[i + 1]["cells"][ci]
            grid[i + 1]["y0"] = min(row["y0"], grid[i + 1]["y0"])
            i += 1
            continue
        merged.append(row)
        i += 1
    grid = merged

    # ---- 清洗二：第一列为空的行，内容并到上一行（续行）
    # 弱框线表格里一个格子的多行文字会被拆成多个文本行，
    # 第一列有值才是一次真正的换行。
    #
    # 但「总计」这种行第一列也是空的，它其实是独立的行 ——
    # 用纵向间距区分：紧贴上一行（间距不到 1.8 倍字号）才算续行，
    # 隔开一段距离就是新行。「反光带」那格文字多、行被撑高，
    # 它到「总计」的间距是 21pt（字号的 1.9 倍），正好卡在线上。
    out = []
    for row in grid:
        prev = out[-1] if out else None
        if prev is not None and not row["cells"][0] and any(row["cells"]):
            gap = row["y0"] - prev["y1"]
            if gap <= max(row["size"], prev["size"]) * CELL_JOIN_K:
                for ci, c in enumerate(row["cells"]):
                    if c:
                        prev["cells"][ci].extend(c)
                prev["y1"] = max(prev["y1"], row["y1"])
                continue
        out.append(row)

    # ---- 清洗三：去掉全空的列（识别器会把右边框外的空白也当成一列）
    keep_cols = [ci for ci in range(len(cols) - 1)
                 if any(r["cells"][ci] for r in out)]
    if not keep_cols:
        return None

    rows = []
    for ri, row in enumerate(out):
        cells = []
        for ci in keep_cols:
            sps = row["cells"][ci]
            # 表头（第一行）多行合并成一句：「序」+「号」在黑框里会被列宽竖切成两行
            cells.append(_make_cell(sps, join_lines=(ri == 0)))
        rows.append(cells)

    return {
        "cols": [cols[c] for c in keep_cols] + [cols[keep_cols[-1] + 1]],
        "rows": rows,
    }


def _make_cell(sps, join_lines=False):
    """
    一个格子的文字与样式。

    格内要**按原来的基线分行**、用 \\n 连起来，不能一路拼成一条长串：
    拼成一条交给 Word 自动换行，断点会落在栏宽处而不是原文的断点处 ——
    「18.13kg（18.13kg）」这种就会被断成三行，右括号孤零零占一行。

    join_lines=True 用于表头：表头里被竖排拆开的字（「序」+「号」）
    在 Word 里应该是一个词，分行反而会被列宽切成两行。
    """
    if not sps:
        return {"text": "", "size": 9.0, "bold": False, "align": "left"}

    ordered = sorted(sps, key=lambda s: (s["origin"][1], s["origin"][0]))
    lines, cur, last_y = [], [], None
    for s in ordered:
        y = s["origin"][1]
        if last_y is None or abs(y - last_y) < max(s["size"], 1.0) * SAME_LINE_K:
            cur.append(s["text"])
        else:
            lines.append("".join(cur))
            cur = [s["text"]]
        last_y = y
    if cur:
        lines.append("".join(cur))

    parts = [x.strip() for x in lines if x.strip()]
    text = "".join(parts) if join_lines else "\n".join(parts)

    sizes = [s["size"] for s in sps if s["text"].strip()]
    size = max(set(sizes), key=sizes.count) if sizes else 9.0
    return {"text": text, "size": round(size, 1), "bold": False, "align": "left"}


# ---------------------------------------------------------------- 段落块

def _paragraph_blocks(page, spans, table_boxes):
    """
    表格以外的文字 → 段落块。

    按 block 聚合而不是按行：PDF 里同一段话被拆成多行是排版行为，
    在 Word 里应该重新流式排，不该保留原来的硬换行。

    spans 传进来的是**整页去重后**的列表，用它当白名单过滤：
    双写文字层的两条常常落在不同的 block 里，只在块内去重会漏掉
    （页眉那两行就是这么重复出来的）。
    """
    kept = {(round(s["origin"][0], 1), round(s["origin"][1], 1), s["text"])
            for s in spans}
    foot_cut = page.rect.height - FOOTER_ZONE

    def inside_table(sp):
        x, y = sp["origin"]
        if y >= foot_cut:
            # 页脚区不算表格：表格识别会把它框进去，但它是段落
            return False
        for bx0, by0, bx1, by1 in table_boxes:
            if bx0 - 2 <= x <= bx1 + 2 and by0 - 2 <= y <= by1 + 2:
                return True
        return False

    blocks = []
    d = page.get_text("dict")
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        sps = []
        for line in b.get("lines", []):
            for s in line.get("spans", []):
                text = s.get("text", "").strip()
                if not text:
                    continue
                item = {
                    "text": text,
                    "size": float(s.get("size") or 10.0),
                    "color": s.get("color", 0),
                    "font": s.get("font", ""),
                    "origin": tuple(s.get("origin") or (0, 0)),
                    "bbox": tuple(s.get("bbox") or (0, 0, 0, 0)),
                }
                if inside_table(item):
                    continue
                key = (round(item["origin"][0], 1), round(item["origin"][1], 1), text)
                if key not in kept:
                    continue          # 这一条是双写文字层里被去掉的那份
                sps.append(item)
        if not sps:
            continue
        text = "".join(s["text"] for s in sps)
        if not text.strip():
            continue
        sizes = [s["size"] for s in sps]
        blocks.append({
            "text": text.strip(),
            "size": round(sum(sizes) / len(sizes), 1),
            "color": sps[0]["color"],
            "y": sps[0]["origin"][1],
        })
    return blocks


# ---------------------------------------------------------------- docx 生成

def _set_run_font(run, size, color=None):
    """同时设中西文字体。只设 run.font.name 中文不会跟着变（Word 的老规矩）"""
    run.font.size = Pt(size)
    run.font.name = FONT_LATIN
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = parse_xml('<w:rFonts xmlns:w="http://schemas.openxmlformats.org/'
                           'wordprocessingml/2006/main"/>')
        rpr.append(rfonts)
    rfonts.set(qn("w:ascii"), FONT_LATIN)
    rfonts.set(qn("w:hAnsi"), FONT_LATIN)
    rfonts.set(qn("w:eastAsia"), FONT_CJK)
    if color is not None:
        rgb = ((color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF)
        run.font.color.rgb = RGBColor(*rgb)


def _table_xml_borders():
    """表格边框：单线 0.5pt，颜色取黑。python-docx 没有边框 API，只能写 XML"""
    return parse_xml(
        f'<w:tblBorders xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:top w:val="single" w:sz="{BORDER_SZ}" w:space="0" w:color="000000"/>'
        f'<w:left w:val="single" w:sz="{BORDER_SZ}" w:space="0" w:color="000000"/>'
        f'<w:bottom w:val="single" w:sz="{BORDER_SZ}" w:space="0" w:color="000000"/>'
        f'<w:right w:val="single" w:sz="{BORDER_SZ}" w:space="0" w:color="000000"/>'
        f'<w:insideH w:val="single" w:sz="{BORDER_SZ}" w:space="0" w:color="000000"/>'
        f'<w:insideV w:val="single" w:sz="{BORDER_SZ}" w:space="0" w:color="000000"/>'
        f'</w:tblBorders>')


def _table_xml_cell_margins():
    """
    单元格内边距压到 2pt（Word 默认左右各 5.4pt）。

    默认值会把列宽吃掉 11pt：原表的「标称质量」列刚好放得下「（18.13kg）」，
    进了 Word 就窄了 11pt，右括号单独掉到下一行；「序号」也是这么被竖切成
    「序」「号」两行的。压到 2pt 后列宽基本还原成原表的可用宽度。
    """
    return parse_xml(
        '<w:tblCellMar xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:top w:w="14" w:type="dxa"/>'
        '<w:left w:w="40" w:type="dxa"/>'
        '<w:bottom w:w="14" w:type="dxa"/>'
        '<w:right w:w="40" w:type="dxa"/>'
        '</w:tblCellMar>')


def _add_table(docx, model, page_width_pt):
    """把表格模型写进 docx"""
    rows = model["rows"]
    ncol = len(rows[0])
    table = docx.add_table(rows=len(rows), cols=ncol)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False

    # 边框与内边距
    tblPr = table._tbl.tblPr
    for tag in ("w:tblBorders", "w:tblCellMar"):
        for old in tblPr.findall(qn(tag)):
            tblPr.remove(old)
    tblPr.append(_table_xml_borders())
    tblPr.append(_table_xml_cell_margins())

    # 列宽按原表的列边界比例换算
    bounds = model["cols"]
    total = bounds[-1] - bounds[0]
    widths = []
    for i in range(ncol):
        w = (bounds[i + 1] - bounds[i]) / total if total else 1.0 / ncol
        widths.append(max(0.04, w))
    for ci, w in enumerate(widths):
        col_w = Pt(page_width_pt * w)
        for row in table.rows:
            row.cells[ci].width = col_w

    # 逐格填字
    for ri, row in enumerate(rows):
        for ci, cell in enumerate(row):
            tc = table.cell(ri, ci)
            tc.text = ""
            p = tc.paragraphs[0]
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.line_spacing = CELL_LINE_PT
            if not cell["text"]:
                continue
            # 格内多段（原来一个格子里有几行字），逐段写，让 Word 自己换行
            parts = [x for x in cell["text"].split("\n") if x.strip()] or [cell["text"]]
            for k, seg in enumerate(parts):
                if k:
                    p = tc.add_paragraph()
                    p.paragraph_format.space_before = Pt(1)
                    p.paragraph_format.space_after = Pt(1)
                    p.paragraph_format.line_spacing = CELL_LINE_PT
                run = p.add_run(seg)
                _set_run_font(run, cell["size"])
                # 表头（第一行）加粗：客户表格的表头都是加粗的，
                # 靠字号判断不可靠，位置判断稳
                if ri == 0:
                    run.font.bold = True
    return table


def _add_paragraph(docx, blk):
    """把一个段落块写进 docx"""
    p = docx.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(2)
    run = p.add_run(blk["text"])
    _set_run_font(run, blk["size"], blk["color"])
    return p


def detect_mode(pdf_path, sample=3):
    """
    猜这份 PDF 应该按「文档」还是「图纸」转。

    三层判据，依次判，命中就返回。实测数据支撑（首页图元数 / 页面方向）：

        询价单 DES-FFW-40-C   纵版  92 个图元（全是表格线）→ 文档
        托盘 / 护栏 / 斜撑     横版  1.0万~1.9万 个图元   → 图纸
        6_sledbox              纵版  6678 个图元          → 图纸
        7_br01                 横版  21 个图元（图是位图） → 图纸

    1. **图形主导**：矢量图元超过 500 个，或首页有覆盖 25% 以上的位图。
       6_sledbox 是纵版，靠这条才认出来。
    2. **横版**：工程图纸几乎都是横版 A3/A4。7_br01 图元只有 21 个，
       靠这条认出来。横版的报价单/说明书会被误判，设置里能手动改。
    3. **表格占比 ≥ 20%**：文档的表格占页面 24%~60%，图纸标题栏不到 10%。

    都对不上就当图纸：图纸走绝对定位，转出来至少看得出来是什么；
    文档被当成图纸转，用户拿到的是一张不能编的图，那才是真的白转。
    """
    try:
        src = pymupdf.open(pdf_path)
    except Exception:
        return "drawing"
    try:
        pg = src[0]
        rect = pg.rect
        area = max(rect.width * rect.height, 1.0)

        items = sum(len(x["items"]) for x in pg.get_drawings())
        img_area = 0.0
        for b in pg.get_text("dict").get("blocks", []):
            if b.get("type") == 1 and b.get("bbox"):
                x0, y0, x1, y1 = b["bbox"]
                img_area += max(0.0, (x1 - x0)) * max(0.0, (y1 - y0))
        if items > GRAPHIC_ITEMS or img_area / area > GRAPHIC_AREA:
            return "drawing"

        if rect.width > rect.height:
            return "drawing"

        best = 0.0
        for i in range(min(sample, len(src))):
            p = src[i]
            pa = max(p.rect.width * p.rect.height, 1.0)
            for t in p.find_tables().tables:
                r = abs(t.bbox[2] - t.bbox[0]) * abs(t.bbox[3] - t.bbox[1])
                best = max(best, r / pa)
        return "doc" if best >= TABLE_DOC_RATIO else "drawing"
    except Exception:
        return "drawing"
    finally:
        src.close()


def export_pdf_doc(pdf_path, docx_path, progress=None):
    """
    主入口：文档型 PDF → docx。

    返回 {"pages": n, "tables": n, "paragraphs": n, "seconds": t}
    """
    import time
    t0 = time.time()

    src = pymupdf.open(pdf_path)
    docx = Document()

    # 页面尺寸照抄第一页（A4 竖版多见），四边距 1.8cm 左右
    first = src[0].rect
    sec = docx.sections[0]
    sec.page_width = Pt(first.width)
    sec.page_height = Pt(first.height)
    sec.left_margin = Pt(46)
    sec.right_margin = Pt(46)
    sec.top_margin = Pt(46)
    sec.bottom_margin = Pt(46)

    # 正文默认字体
    style = docx.styles["Normal"]
    style.font.name = FONT_LATIN
    style.font.size = Pt(10)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), FONT_CJK)

    n_tables = n_paras = 0
    total = len(src)

    for pno in range(total):
        if progress:
            progress(pno, total, f"第 {pno + 1}/{total} 页")
        page = src[pno]
        spans = _dedupe_ghosts(_spans_of(page))

        tables = page.find_tables().tables
        table_boxes = [t.bbox for t in tables]
        models = []
        for t in tables:
            m = _table_model(t, spans, page.rect.height)
            if m and len(m["rows"]) >= 2:
                models.append({"y": t.bbox[1], "model": m})

        paras = _paragraph_blocks(page, spans, table_boxes)

        # 按纵向位置把段落和表格穿插输出
        items = [("p", b["y"], b) for b in paras] + \
                [("t", m["y"], m["model"]) for m in models]
        items.sort(key=lambda it: it[1])

        for kind, _y, obj in items:
            if kind == "t":
                _add_table(docx, obj, first.width - 92)
                n_tables += 1
                docx.add_paragraph()
            else:
                _add_paragraph(docx, obj)
                n_paras += 1

        if pno < total - 1:
            docx.add_page_break()

    src.close()

    # 先写临时文件，成功再改名 —— 失败时不在输出目录留半成品
    tmp = docx_path + ".part"
    docx.save(tmp)
    os.replace(tmp, docx_path)

    return {"pages": total, "tables": n_tables, "paragraphs": n_paras,
            "seconds": round(time.time() - t0, 1)}
