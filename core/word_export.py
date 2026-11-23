"""
把译文 PDF 导成「可以改字」的 Word。

设计取向（为什么是这套做法，不是别的）：
    PDF 是**绝对坐标**排版，Word 是**流式**排版。要让图纸的版式不在 Word 里
    散架，只有一条路：把每个文字块变成钉在页面绝对位置的浮动文本框。
    剩下的图形（线条、填充、转曲成轮廓的尺寸数字）没有对应的 Word 原生概念，
    要么重画成几千个矢量图元（Word 会卡到不能用），要么当底图铺在文字下面。

    这里选后者，所以产出的 docx 是两层：
        底层  一张整页位图（译文 PDF 剥掉文字层后的样子），衬于文字下方
        上层  每个标注一个无边框、无填充的浮动文本框 —— 这些是真文字，
              在 Word 里点进去就能改，也能被查找替换

    代价必须说清：底图是位图，放大到 400% 有锯齿；转曲的尺寸数字
    （2220mm 这类）本来就不是文字，改不动。详见 使用说明 的「转 Word」一节。

为什么文字层不直接从 PDF 里「复制粘贴」：
    PDF 的字距是逐个定位出来的，粘到 Word 里会变成一堆断开的空格；
    字号、颜色、旋转也都丢了。按 span 逐条建文本框才能保住位置和外观。

依赖：python-docx（+lxml）。不引入 Word/LibreOffice 外部程序 ——
    客户机器上不一定装，装了的版本也未必肯被脚本调用。
"""

import difflib
import io
import math
import os
import re
import time
import unicodedata

import pymupdf

from docx import Document
from docx.enum.section import WD_SECTION
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import parse_xml
from docx.shared import Pt

# 1 pt = 12700 EMU（English Metric Unit），Word 内部长度单位
EMU_PER_PT = 12700

# 底图分辨率。300dpi 是印刷级的常用值：A4 横页约 3500×2480 像素，
# 单页 PNG 两三百 KB，放大到 400% 才看得出锯齿。
# 200dpi 体积只有一半，但在 200% 就糊了 —— 图纸是要打印出来给车间的，
# 省这点体积不值得。
DPI_DEFAULT = 300

# 正文字体。图纸上的英文字体多半是 Helvetica / Arial 系，
# 而 Helvetica 与 Arial 的字符宽度逐字相同，换过来不会引发重新折行。
FONT_LATIN = "Arial"
FONT_LATIN_COND = "Arial Narrow"   # 窄体（IBMPlexSansCond 这类）保持窄，否则一串长标注会顶到别处
FONT_MONO = "Consolas"             # 等宽（图号、料号）
FONT_CJK = "微软雅黑"               # 中文残留（未译条目）用它，Arial 里没有汉字

# 基线到文本框顶的距离（× 字号）。
# 为什么按「基线」而不是按「原框顶」定位：原框顶是字形外框的顶，而每个字体的
# 外框顶距基线的高度不同（Helvetica 0.72em、Arial 0.90em、等宽体又不一样）。
# 照框顶放，换字体就整体上下漂 —— 实测同一份图纸里 10pt 偏高 2.3pt、
# 17pt 偏高 0.7pt，一页里两种字混排就怎么调都对不齐。
# 基线的位置是精确的（PyMuPDF 给的 origin），按它定位所有字体都落在一条线上。
BASELINE_K = {
    FONT_LATIN: 0.95,
    FONT_LATIN_COND: 0.95,
    FONT_MONO: 0.95,
    FONT_CJK: 0.95,
}

# 行高（× 字号）。用固定行距，不让 Word 按 1.08 倍自动放大 ——
# 自动行距会把单行标注整体往下推，越往下误差累积越大。
LINE_FACTOR = 1.18


def _is_cjk(ch):
    o = ord(ch)
    return (0x4E00 <= o <= 0x9FFF) or (0x3400 <= o <= 0x4DBF) or (0x3000 <= o <= 0x303F)


def _has_cjk(text):
    return any(_is_cjk(c) for c in text)


def _pick_font(pdf_font, text):
    """
    PDF 字体名 -> 这台机器上装了的 Word 字体。

    规则按「宽度别变太多」排优先级：
      有汉字        -> 中文字体，且 ascii 也用中文字体（中英混排时对得齐）
      等宽          -> Consolas
      窄体（Cond）  -> Arial Narrow
      其余          -> Arial
    """
    if _has_cjk(text):
        return FONT_CJK
    n = (pdf_font or "").lower()
    if "mono" in n or "courier" in n or "consol" in n:
        return FONT_MONO
    if "cond" in n or "narrow" in n:
        return FONT_LATIN_COND
    return FONT_LATIN


# 测量用的字号。不按实际字号建字体对象：ImageFont 只收整数像素，
# 9.5pt 会被取整成 10pt，量出来偏宽 5% —— 框宽跟着偏，
# 竖排长标注会因此整体挪位（实测 9.5pt、188pt 长的一条偏了 11pt）。
# 统一在 100px 上量再按比例缩放，字的步进宽度与字号是线性的，除回去就是准的。
_MEASURE_PX = 100

_FONT_FILES = {
    FONT_LATIN: "arial.ttf",
    FONT_LATIN_COND: "arialn.ttf",
    FONT_MONO: "consola.ttf",
    FONT_CJK: "msyh.ttc",
}
_font_cache = {}


def _font_obj(name, size):
    """按字体名 + 磅值取一个可用于测量的字体对象，取不到返回 None"""
    from PIL import ImageFont
    key = (name, round(size, 2))
    if key in _font_cache:
        return _font_cache[key]
    fn = _FONT_FILES.get(name)
    obj = None
    if fn:
        path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", fn)
        try:
            obj = ImageFont.truetype(path, max(1, int(round(size))))
        except Exception:
            obj = None
    _font_cache[key] = obj
    return obj


def measure_width(text, font_name, size):
    """
    实测一行文字在目标字体下的宽度（pt）。

    为什么要实测而不是用 PDF 原框宽：PDF 里那一串字可能是被压缩过字距的，
    原框宽比 Word 排出来窄；照抄原框宽，Word 里文本框装不下，文字要么被
    裁掉一个尾巴，要么折行顶到下面那行标注上。宽度算准了才不会两者都发生。

    实现上在固定 100px 上量再按 size/100 缩放：ImageFont 只收整数像素，
    按 9.5pt 建字体对象会被取整到 10pt，量出来偏宽 5.3%，
    而框宽偏了会让竖排标注整体位移（实测偏 11pt）。
    """
    f = _font_obj(font_name, _MEASURE_PX)
    if f is not None:
        try:
            return float(f.getlength(text)) * size / _MEASURE_PX
        except Exception:
            pass
    # 兜底：按平均字宽估（西文 0.52em、汉字 1em）
    em = 0.0
    for c in text:
        em += 1.0 if _is_cjk(c) else 0.52
    return em * size


def _hex_color(color):
    """PyMuPDF 的 sRGB 整数 -> RRGGBB"""
    try:
        return "%06X" % (int(color) & 0xFFFFFF)
    except Exception:
        return "000000"


def _esc(text):
    """XML 文本转义。不能省：图纸上出现 & < > 是常事（如 A&B、φ<20）"""
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _spans_of(page):
    """
    取这一页的文字块，一块一行。

    为什么按 span 而不是按 block：一个 block 里可能挤着两组不相干的标注
    （见 pdf_engine._merge_paragraphs 的注释），按 block 建框会把它们
    锁进同一个文本框，改一处动两处；span 是「同字体同字号同一基线」的
    最小单位，正好对应「一个标注」。
    """
    out = []
    d = page.get_text("dict")
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for line in b.get("lines", []):
            dirx, diry = line.get("dir", (1.0, 0.0))
            # 文本走向的顺时针角度（屏幕坐标 y 向下，atan2 结果本身就是顺时针）
            rot = math.degrees(math.atan2(diry, dirx)) % 360.0
            if rot > 359.5:
                rot = 0.0
            for s in line.get("spans", []):
                text = s.get("text", "")
                if not text.strip():
                    continue
                # 去掉首尾空白。译文里常带一个不间断空格（\xa0），源 PDF 把它
                # 排成零宽，Word 却会按正常空格推 3pt —— 不去掉，这一处标注
                # 就比原图右移小半个字。首尾空白本来也没有可见内容，
                # 去掉不影响外观，还让「查找替换」能按干净的字串命中。
                out.append({
                    "text": text.strip(),
                    "size": float(s.get("size") or 10.0),
                    "color": s.get("color", 0),
                    "font": s.get("font", ""),
                    "bbox": tuple(s.get("bbox") or (0, 0, 0, 0)),
                    # origin 是这一行基线的起点，垂直定位靠它（见 BASELINE_K）
                    "origin": tuple(s.get("origin") or (0, 0)),
                    "rot": rot,
                })
    return out


def _ghost_key(text):
    """
    重影比对用的键：抹平「同一句话的两种写法」。

    客户这批 PDF 的文字层是双写的，两条之间常见三种差异：
        全角括号（GB/T 700） vs 半角括号 (GB/T 700)
        破折号「—」        vs 汉字「一」
        不间断空格 \\xa0     vs 普通空格
    这三种都要在比对时抹平，否则重影认不出来。破折号统一换成连字符而不是
    直接删掉：删掉的话「一档」和「档」会撞成同一个键，把两个真标注误合并。
    """
    t = unicodedata.normalize("NFKC", text)
    t = re.sub(r"[\s\u00a0]", "", t)
    return re.sub(r"[\u2014\u2013\u2012\u2015\u2500\uFF0D\u2010\u2011\u002D\u4E00]", "-", t)


def _looks_same(a, b):
    """
    两串文字像不像「同一句话的两个版本」。

    只判完全相等不够用：这份 PDF 的双写层里，两条连数字都写法不同 ——
    「最小厚度2.0 mm」对「最小厚度2 mm」、「3.0 mm。」对「3 mm.」。
    完全相等认不出它们，可它们在页面上叠成一团黑。

    处理顺序：先把「数字尾部的 .0」抹掉（2.0mm → 2mm）再判等，
    这一步能干净地吃掉两套写法的差异，又不会把 3mm 和 5mm 判成一句；
    剩下的残差交给相似度，阈值 0.9 —— 比这更松就会把「3 mm」和
    「5 mm」这种只差一个字符的真差异吞掉。
    """
    if a == b:
        return True
    la, lb = len(a), len(b)
    if min(la, lb) < 6:
        return False
    if max(la, lb) > min(la, lb) * 1.6 + 2:
        return False
    if re.sub(r"\.0+(?=\D)", "", a) == re.sub(r"\.0+(?=\D)", "", b):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.9


def _overlap_ratio(ba, bb):
    """
    两个矩形「压在一起」的程度：交叠面积 / 较小那个的面积。

    为什么不用「起点差多少」：这份文件的两套文字左边并不重合，
    字号不同导致起点就差 9pt，可它们整行是压在一起的。
    用面积比才对得上「视觉上是不是同一处」这件事。
    """
    ax0, ay0, ax1, ay1 = ba
    bx0, by0, bx1, by1 = bb
    w = min(ax1, bx1) - max(ax0, bx0)
    h = min(ay1, by1) - max(ay0, by0)
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    sa = max((ax1 - ax0) * (ay1 - ay0), 1e-6)
    sb = max((bx1 - bx0) * (by1 - by0), 1e-6)
    return inter / min(sa, sb)


def _dedupe_ghosts(spans):
    """
    去掉「同一句话被写了两遍」的重影。

    在 PDF 里两条位置几乎重合，渲染出来贴成一行，看着只是略粗；
    转进 Word 后它们变成两个各自独立排版的文本框，字号再被取整到半磅，
    两条就错开显出重影 —— 客户第一眼会认为「转坏了」。

    判据三条同时满足才算重影：外框重叠程度够高（≥0.75 的较小框面积）、
    字号相差不到 1.5pt（同一条被排两遍，字号不会差太多）、文字判同。
    重叠这一条是关键：图纸上两个不同标注不可能压在同一点，压了就谁也看不见。
    """
    out = []
    for sp in spans:
        k = _ghost_key(sp["text"])
        hit = -1
        for i in range(len(out) - 1, -1, -1):
            o = out[i]
            if abs(o["size"] - sp["size"]) >= 1.5:
                continue
            if _overlap_ratio(o["bbox"], sp["bbox"]) < 0.75:
                continue
            if _looks_same(_ghost_key(o["text"]), k):
                hit = i
                break
        if hit < 0:
            out.append(sp)
        elif sp["size"] > out[hit]["size"]:
            # 留字号大的那条：两条叠在一起时，视觉上盖在上面的是它
            out[hit] = sp
    return out


def _strip_text(page):
    """
    把这一页的文字层擦掉，只留线条和图片。

    参数与 core/pdf_engine.erase_text 完全一致，理由也一样：
        fill=None                    不画白块，擦完露出下面的图形
        graphics=LINE_ART_NONE       不移除线稿（这是图形不被擦坏的关键）
        images=IMAGE_NONE            不移除位图（扫描件背景得以保留）
    图纸上的线条和文字常常贴在一起，任何一条参数写错都会在图上留下白斑。
    """
    n = 0
    for b in page.get_text("dict").get("blocks", []):
        if b.get("type") != 0:
            continue
        for line in b.get("lines", []):
            for s in line.get("spans", []):
                if not s.get("text", "").strip():
                    continue
                r = pymupdf.Rect(s["bbox"])
                # 外扩 0.3pt：字符边缘常有一像素的残留，不扩会留半截旧笔画
                r.x0 -= 0.3
                r.y0 -= 0.3
                r.x1 += 0.3
                r.y1 += 0.3
                page.add_redact_annot(r, fill=None)
                n += 1
    if n:
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
    return n


# --------------------------------------------------------------- docx 片段

_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


def _anchor_image_xml(rid, idx, cx, cy):
    """
    整页底图：钉在页面左上角、铺满整页、衬于文字下方。

    behindDoc="1" 是关键 —— 不衬底就会盖住上面的文字，整页看着是一张图。
    relativeHeight 取最小，保证它永远在最下层。
    """
    return (
        f'<w:r {_NS}><w:drawing>'
        f'<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
        f'relativeHeight="1" behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1">'
        f'<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
        f'<wp:docPr id="{idx}" name="bg{idx}"/>'
        f'<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{idx}" name="bg{idx}.png"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
        f'</a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>'
    )


def _anchor_text_xml(idx, sp, x, y, cx, cy, rot, scale=1.0):
    """
    一个标注 = 一个浮动文本框。

    三个属性缺一不可，漏了就是「能用但不对」：
        a:noFill / a:ln noFill   不关掉，文本框默认白底黑框，会在图上糊一片白块
        w:noProof                关拼写检查，否则满屏红波浪线（图纸全是缩写和代号）
        bodyPr wrap="none"       不折行。一折行，标注就被拆成两行顶出原位
    """
    size = sp["size"] * scale
    half_pt = max(1, int(round(size * 2)))          # w:sz 单位是半磅
    line = max(1, int(round(size * LINE_FACTOR * 20)))   # w:line 单位是 1/20 磅
    font = _pick_font(sp["font"], sp["text"])
    color = _hex_color(sp["color"])
    rot_attr = f' rot="{int(round(rot * 60000))}"' if rot else ""
    # 旋转只能写一处。a:xfrm 的 rot 转整个形状，bodyPr 的 rot 转框内文字，
    # 两个都写会叠成双倍角度（实测 90° 的标注被转成 180°，字倒着躺）；
    # 只留 xfrm，因为位置是按「框中心 + 旋转」算的，bodyPr 再转一次就对不上。
    return (
        f'<w:r {_NS}><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
        f'<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
        f'relativeHeight="{idx + 2}" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
        f'<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{x}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{y}</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
        f'<wp:docPr id="{idx}" name="t{idx}"/>'
        f'<wp:cNvGraphicFramePr/>'
        f'<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        f'<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr>'
        f'<a:xfrm{rot_attr}><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:noFill/><a:ln><a:noFill/></a:ln></wps:spPr>'
        f'<wps:txbx><w:txbxContent>'
        f'<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="{line}" w:lineRule="exact"/>'
        f'<w:ind w:left="0" w:right="0" w:firstLine="0"/>'
        # 关掉中英文自动加空格：Word 默认会在「38.10mm」和「方管」之间插一个空格，
        # 图纸上的标注就多出原文没有的空格，位置也跟着变宽。
        # 用户回头搜「38.10mm方管」会搜不到 —— 这类差别肉眼几乎看不出，
        # 但会让「转出来的字和原图不一致」变成一句没法反驳的指责。
        f'<w:autoSpaceDE w:val="0"/><w:autoSpaceDN w:val="0"/>'
        f'<w:jc w:val="left"/>'
        f'<w:rPr><w:noProof/></w:rPr></w:pPr>'
        f'<w:r><w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:eastAsia="{FONT_CJK}" '
        f'w:cs="{font}"/><w:noProof/><w:color w:val="{color}"/>'
        f'<w:sz w:val="{half_pt}"/><w:szCs w:val="{half_pt}"/>'
        f'<w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr>'
        f'<w:t xml:space="preserve">{_esc(sp["text"])}</w:t></w:r></w:p>'
        f'</w:txbxContent></wps:txbx>'
        f'<wps:bodyPr vert="horz" wrap="none" lIns="0" tIns="0" rIns="0" bIns="0" '
        f'anchor="t" anchorCtr="0"><a:noAutofit/></wps:bodyPr>'
        f'</wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing>'
        f'</mc:Choice></mc:AlternateContent></w:r>'
    )


# --------------------------------------------------------------- 主流程

def export_pdf(pdf_path, docx_path, dpi=300, progress=None, measure=None):
    """
    译文 PDF -> 可编辑 docx。

    progress(done, total, msg)  每页回调一次，给界面报进度
    measure(text, font, size)   宽度测量函数，注入它是为了让验收脚本
                                能换成固定字宽，避免字体缺失导致结果漂移

    返回 {"pages": 页数, "boxes": 文本框数, "seconds": 秒, "images": 字节}
    失败抛异常，由调用方决定怎么报 —— 这里不做「悄悄降级」，
    半成品的 docx 比没有更糟：用户会以为转成功了，拿去改才发现少了半页。
    """
    t0 = time.time()
    to_pt = float(Pt(1))          # 1pt 对应多少 EMU，交给库算，别自己写死
    doc_pdf = pymupdf.open(pdf_path)
    docx = Document()

    # Normal 样式必须清干净：它的默认行距（1.08 倍）和段后距会渗进
    # 每个文本框里的段落，几十处标注一起往下沉，整页就偏了。
    normal = docx.styles["Normal"]
    normal.font.size = Pt(1)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.line_spacing = Pt(1)
    normal.paragraph_format.first_line_indent = Pt(0)

    total = len(doc_pdf)
    boxes = 0
    img_bytes = 0

    for page_no in range(total):
        page = doc_pdf[page_no]
        rect = page.rect
        w_emu = int(round(rect.width * to_pt))
        h_emu = int(round(rect.height * to_pt))

        # 文字先取出来（取完就擦），顺序不能反。
        # 擦除按页面里的全部文字来擦（_strip_text 自己遍历），
        # 去重只作用于建框用的这份列表：两条都擦干净，只摆一个框。
        spans = _dedupe_ghosts(_spans_of(page))
        _strip_text(page)

        # 底图：剥掉文字后渲染，所以图上不会重影（文字只有上面那层）
        pix = page.get_pixmap(dpi=dpi)
        png = pix.tobytes("png")
        img_bytes += len(png)

        # 每页一个 section：图纸页的尺寸/方向可能不一致，
        # 用同一节就得在页面中间改纸张大小，Word 会把内容挤成两页
        if page_no == 0:
            sec = docx.sections[0]
        else:
            sec = docx.add_section(WD_SECTION.NEW_PAGE)
        sec.page_width = Pt(rect.width)
        sec.page_height = Pt(rect.height)
        sec.left_margin = Pt(0)
        sec.right_margin = Pt(0)
        sec.top_margin = Pt(0)
        sec.bottom_margin = Pt(0)
        sec.header_distance = Pt(0)
        sec.footer_distance = Pt(0)

        # 浮动对象不占文本流，但承载它们的段落本身占高度。
        # 字号给 1pt、行距固定 1pt，这一页的正文高度就压到几乎为零，
        # 不会因为它自己撑出第二页。
        para = docx.add_paragraph()
        pf = para.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.line_spacing = Pt(1)

        # (rId, Image) —— 注意顺序，python-docx 返回的是 rId 在前
        rid, _image = docx.part.get_or_add_image(io.BytesIO(png))
        para._p.append(parse_xml(_anchor_image_xml(rid, 1, w_emu, h_emu)))

        for i, sp in enumerate(spans):
            size = sp["size"]
            rot = sp.get("rot") or 0.0
            if abs(rot) < 0.5:
                rot = 0.0

            family = _pick_font(sp["font"], sp["text"])
            if measure:
                text_w = measure(sp["text"], family, size)
            else:
                text_w = measure_width(sp["text"], family, size)

            # 框宽：水平标注留一点富余，旋转标注则必须按实测宽度给得很准。
            #
            # 这是踩出来的规矩：Word 会把框宽改成「它自己量出来的字宽」，
            # 而改宽度是保持左边不动、右边缩 —— 框中心因此左移。
            # 水平标注的基线起点在框左边，中心挪了它不动；
            # 旋转标注绕中心转，中心一挪整条标注就跟着平移（实测给宽 2pt，
            # 竖排标注整体偏 1~2pt；给宽 4pt 偏到 4pt 以上）。
            # 所以：谁都不给富余，宽度就是实测字宽。
            bx0, by0, bx1, by1 = sp["bbox"]
            if rot:
                len_ref = max(bx1 - bx0, by1 - by0)   # 旋转时 AABB 的长边是文字的走向
            else:
                len_ref = bx1 - bx0
            w_pt = max(text_w, len_ref if not rot else 0)
            h_pt = size * LINE_FACTOR
            k = BASELINE_K.get(family, 0.95)

            # 文本框内「基线起点」相对框中心的偏移（未旋转时）。
            # 旋转后 Word 绕框中心转，所以要反过来求出中心该落在哪：
            #     中心 = 基线起点 - R(rot) · 偏移
            # 再按中心反推左上角。水平和旋转走同一套式子，
            # 少一套分支就少一类只在竖排标注上出现的对齐错误。
            ox, oy = sp["origin"]
            vx = -w_pt / 2.0
            vy = k * size - h_pt / 2.0
            if rot:
                a = math.radians(rot)
                ca, sa = math.cos(a), math.sin(a)
                rx = vx * ca - vy * sa
                ry = vx * sa + vy * ca
            else:
                rx, ry = vx, vy
            left = ox - rx - w_pt / 2.0
            top = oy - ry - h_pt / 2.0

            x_emu = int(round(left * to_pt))
            y_emu = int(round(top * to_pt))
            cx = int(round(w_pt * to_pt))
            cy = int(round(h_pt * to_pt))
            para._p.append(parse_xml(
                _anchor_text_xml(i + 2, sp, x_emu, y_emu, cx, cy, rot)))

            boxes += 1

        if progress:
            progress(page_no + 1, total,
                     f"第 {page_no + 1}/{total} 页：{len(spans)} 处文字")

    # 先写临时文件再改名：中途失败不会在输出目录留一个打不开的半截 docx
    tmp = docx_path + ".part"
    try:
        docx.save(tmp)
        os.replace(tmp, docx_path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
    doc_pdf.close()

    return {"pages": total, "boxes": boxes,
            "seconds": round(time.time() - t0, 1), "images": img_bytes}
