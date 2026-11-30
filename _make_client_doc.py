# -*- coding: utf-8 -*-
"""
生成给 DYNAMIC 客户的《升级说明》Word 文档。

为什么单独写脚本、不直接交付 Markdown：
    客户拿到的是 .docx，口径也和内部 release notes 不同 —— 内部写机制和
    命中条数，客户版只写「以前是什么样、现在是什么样、怎么验」。两边分开
    维护，避免把开发口径漏给客户。

用法：
    python _make_client_doc.py            # 重新生成 docx

改版时只改下面的 CONTENT / STEPS / CHECKS 文字，版式不用动。
"""

import os

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "packaging", "升级说明_DYNAMIC_1.3.10_客户版.docx")

# 版式常量：客户文档要稳，配色只用一种低饱和蓝
INK = RGBColor(0x1F, 0x1F, 0x1F)       # 正文色，不用纯黑，打印更柔和
MUTED = RGBColor(0x60, 0x60, 0x60)     # 次要信息（日期、备注）
ACCENT = RGBColor(0x1F, 0x4E, 0x79)    # 标题与小标题
HEAD_FILL = "DCE6F1"                   # 表头底纹
BODY_FONT = "微软雅黑"

TITLE = "PDF 翻译工具 · DYNAMIC 定制版"
SUBTITLE = "升级说明｜版本 1.3.10"
DATE_LINE = "发布日期：2026 年 12 月 1 日"

INTRO = [
    "这一版处理的是「转曲图纸」（文字已转成线条、没有可选文字层的那类图纸）上"
    "反复出现的六处细节问题。每一条都有实际出图作依据，不是为了凑版本号。",
    "对贵司影响最大的是第 5 条：同一份图纸现在跑两遍结果一致，返工时不会出现"
    "「上一版和这一版对不上」的情况。",
]

TABLE_ROWS = [
    ("1", "直径符号 ø 时有时无，同一份图里有的带、有的不带",
          "统一补全，同一份图内保持一致"),
    ("2", "译文末尾压着原稿的句号，出图是个双影的点",
          "原句号被彻底盖掉，只留干净的译文"),
    ("3", "中文段末的句号翻成英文后变成多余的句点，挤在最后一个词后面",
          "段末句号不再带进译文"),
    ("4", "相邻文字被重复识别，偶尔多出一个字，出现半截词",
          "重复识别的字被剔除，不再多字"),
    ("5", "同一份图纸跑两次，个别用词会不一样；批量处理时结果不稳定",
          "第二次起直接复用第一次的结果，两次交付一致"),
    ("6", "单位偶尔写成 2Mm（兆米，比毫米大六个数量级）",
          "统一纠正为 2mm，这是错误数值，不是风格问题"),
]

WHY_5 = ("第 5 条的来由值得说一句：定制版积累了术语表和历史译文，以前这部分只在"
         "界面导出时才保存，批量处理时不保存，等于每次都要重算，模型每次给的措辞"
         "可能略有差别。现在会随时保存，同一批图纸多次处理结果稳定。")

STEP_TITLE = "怎么升级"
STEPS = [
    "关闭正在运行的旧版本。",
    "运行新的安装包 PDFTranslatorDynamic_Setup_1.3.10.exe，直接覆盖安装。",
    "术语表、客户偏好、历史译文缓存全部保留，不需要重新配置。",
]
STEP_NOTE = ("安装包与旧版共用同一个程序标识，覆盖安装不会产生两个入口，"
             "也不需要先卸载旧版。")

CHECK_TITLE = "升级后建议这样验一遍"
CHECK_LEAD = "拿一份最近做过的转曲图纸，连续处理两遍："
CHECKS = [
    ("两遍译文应当完全一致", "这是第 5 条的验证点，也是这一版最重要的变化。"),
    ("抽三到五处直径标注，看 ø 是否都在、写法是否统一", "对应第 1 条。"),
    ("看每段译文末尾，有没有残留的点或双影", "对应第 2、3 条。"),
    ("找几处原来有多字的地方，确认字数正常", "对应第 4 条。"),
    ("抽查带尺寸的行，确认单位都是 mm、pcs 这类正确写法", "对应第 6 条。"),
]
BATCH_NOTE = ("我们内部用 5 份图纸共 22 页做过逐页比对：这一版改动 14 处，"
              "没有出现涂错、多涂或误删的情况。")

OPEN_TITLE = "还有两处没有改"
OPEN_ITEMS = [
    ("数字前缺空格（如 QTY:900）",
     "这类行在原稿里被拆成了几段，合并后会改变原来的换行位置。是否合并涉及版面"
     "观感，等贵司确认偏好后再定。"),
    ("加号的含义",
     "图纸上的「+」既可能是「和」，也可能是「相加」。目前按原样保留，不做自动替换 ——"
     "改错会改变尺寸含义，风险比不改大。"),
]
OPEN_NOTE = "以上两条需要贵司给一个口径，我们再按口径调整。"

FEEDBACK_TITLE = "反馈"
FEEDBACK = ("升级后如遇到问题，请把原稿与出图一并保留（同一份文件的两版最有价值），"
            "注明页码和大致位置，我们按坐标定位后处理。")


def set_run_font(run, size=None, bold=None, color=None, font=BODY_FONT):
    """统一设置中英文字体。

    python-docx 只设 run.font.name 时，中文字符仍走主题字体，必须同时写
    w:eastAsia，否则 Word 里中文是宋体、英文是雅黑，看着像两个文档拼的。
    """
    run.font.name = font
    run._element.rPr.rFonts.set(qn("w:eastAsia"), font)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def shade(cell, hex_fill):
    """给表格单元格加底纹（Word 里没有现成 API，得写 w:shd）。"""
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def spacing(par, before=0, after=6, line=None):
    """段前段后与行距。客户文档行距给 1.5 倍，读起来不挤。"""
    pf = par.paragraph_format
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    if line is not None:
        pf.line_spacing = line


def body(doc, text, after=6, line=1.5, color=INK, size=10.5, before=0):
    """正文段落。"""
    p = doc.add_paragraph()
    run = p.add_run(text)
    set_run_font(run, size=size, color=color)
    spacing(p, before=before, after=after, line=line)
    return p


def heading(doc, text, keep_next=False):
    """一级小标题：加粗深蓝，上面留白多一点，形成分节感。

    keep_next 用于防止「标题留在页底、内容翻到下一页」的孤行。
    """
    p = doc.add_paragraph()
    run = p.add_run(text)
    set_run_font(run, size=13, bold=True, color=ACCENT)
    spacing(p, before=14, after=6)
    if keep_next:
        p.paragraph_format.keep_with_next = True
    return p


def bullet(doc, head, tail, keep_next=False):
    """要点句：前半句加粗，后半句常规，靠缩进区分层次。"""
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(0.6)
    p.paragraph_format.first_line_indent = Cm(-0.6)
    r1 = p.add_run("· " + head)
    set_run_font(r1, size=10.5, bold=True, color=INK)
    if tail:
        r2 = p.add_run("　" + tail)
        set_run_font(r2, size=10.5, color=INK)
    spacing(p, after=4, line=1.4)
    if keep_next:
        p.paragraph_format.keep_with_next = True
    return p


def build():
    doc = Document()

    # 页面：A4、左右留白 2.2cm，客户常打印
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.2)
    sec.top_margin, sec.bottom_margin = Cm(2.4), Cm(2.2)

    # 标题区
    p = doc.add_paragraph()
    set_run_font(p.add_run(TITLE), size=18, bold=True, color=ACCENT)
    spacing(p, after=2)

    p = doc.add_paragraph()
    set_run_font(p.add_run(SUBTITLE), size=13, color=ACCENT)
    spacing(p, after=2)

    p = doc.add_paragraph()
    set_run_font(p.add_run(DATE_LINE), size=9.5, color=MUTED)
    spacing(p, after=12)

    for t in INTRO:
        body(doc, t, after=8)

    # 对照表
    heading(doc, "这一版改了什么", keep_next=True)
    table = doc.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    # 关掉自动撑满：不关的话 Word 会按内容重新分配列宽，上面设的宽度白设
    table.autofit = False
    widths = [Cm(1.0), Cm(8.8), Cm(6.6)]

    def fill(cell, txt, bold=False, size=9.5):
        """写单元格：清掉默认空段、设字重/字号/行距，并垂直居中。

        行距给 1.25 而不是正文的 1.5：表格里字小，1.5 倍会把六行拉成一页，
        1.25 倍在 A4 上刚好读得开。
        """
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        cell.text = ""
        par = cell.paragraphs[0]
        run = par.add_run(txt)
        set_run_font(run, size=size, bold=bold, color=INK)
        spacing(par, before=1.5, after=1.5, line=1.25)

    head = table.rows[0].cells
    for i, txt in enumerate(("#", "以前的样子", "现在的样子")):
        fill(head[i], txt, bold=True, size=10)
        shade(head[i], HEAD_FILL)
        head[i].width = widths[i]

    for no, before, after in TABLE_ROWS:
        cells = table.add_row().cells
        for i, txt in enumerate((no, before, after)):
            fill(cells[i], txt)
            cells[i].width = widths[i]

    body(doc, WHY_5, after=6, before=6)
    body(doc, "注：第 6 条以前出现过 2Mm 这样的写法，属数值错误，已按标准写法统一纠正。",
         after=6, color=MUTED, size=9.5)

    # 升级步骤：整节不拆页，否则会出现「第 1 步」孤在第 1 页底
    heading(doc, STEP_TITLE, keep_next=True)
    for i, s in enumerate(STEPS, 1):
        bullet(doc, "第 %d 步" % i, s, keep_next=True)
    body(doc, STEP_NOTE, after=6, color=MUTED, size=9.5)

    # 验证清单
    heading(doc, CHECK_TITLE, keep_next=True)
    body(doc, CHECK_LEAD, after=4)
    for head_txt, tail_txt in CHECKS:
        bullet(doc, head_txt, tail_txt)
    body(doc, BATCH_NOTE, after=6, color=MUTED, size=9.5)

    # 未处理项
    heading(doc, OPEN_TITLE, keep_next=True)
    for head_txt, tail_txt in OPEN_ITEMS:
        bullet(doc, head_txt, tail_txt)
    body(doc, OPEN_NOTE, after=6)

    # 反馈
    heading(doc, FEEDBACK_TITLE, keep_next=True)
    body(doc, FEEDBACK, after=6)

    doc.save(OUT)
    print("已生成：" + OUT)


if __name__ == "__main__":
    build()
