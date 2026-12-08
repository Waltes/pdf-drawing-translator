"""
PDF 图纸翻译核心引擎

职责：
  1. 提取图纸上的文字，连同位置、字号、颜色、书写方向一起拿到
  2. 定向擦除文字（关键：只删文字，图形线稿一根不动）
  3. 在原始位置写回译文，字号自适应、旋转还原、颜色沿用

为什么不栅格化：一旦把页面转成图片再贴回去，线条会变糊、缩放会失真。
本引擎全程在 PDF 矢量层操作，输出文件除文字外与原件完全一致。
"""

import math
import os
import re
import unicodedata

import pymupdf

from . import edition
from . import image_text
from . import i18n
from . import layout_policy
from . import paragraph as paragraph_mod
from . import textfit
from . import typography
from . import review as review_mod
# 单位换算的判定要和翻译层用同一套规则，不能各写一份：
# 「这条原文里有没有会被换算的量」直接问翻译层要答案，
# 否则这边改了那边没改，会出现「单位声明改了、数值却没换算」的错位。
from .translate import (DOC_DRAWING, DOC_GENERAL, UNIT_IMPERIAL, UNIT_KEEP,
                        UNIT_METRIC, convert_to_metric, convert_units,
                        has_imperial, has_metric)


def needs_convert(text, mode=UNIT_METRIC):
    """
    按输出单位判断「这条文字里有没有要换算的量」。

    公制模式看英制（英寸→毫米），英制模式看公制（毫米→英寸），
    保持原样模式一律 False —— 这时候连标注版都不该生成，
    否则会出现一份「标了一堆黄块、数值一个没变」的图，比不标更让人困惑。
    """
    if mode == UNIT_IMPERIAL:
        return has_metric(text)
    if mode == UNIT_KEEP:
        return False
    return has_imperial(text)

# ---------------------------------------------------------------------------
# 字体池
# 中文和西文必须分开：中文用系统中文字体，西文用 PDF 内置的西文字体。
# 这里刻意**不**再挂 Arial：PyMuPDF 写系统 TTF 时，ToUnicode 表是按字形反查
# 码位生成的，Arial 把连字符/软连字符、空格/不换行空格、·/U+A78F 画成同一个
# 字形，反查会挑错 —— 肉眼一模一样，复制出来却是断的。具体见 font_for。
# ---------------------------------------------------------------------------
FONT_FILES = {
    "cjk": [
        ("C:/Windows/Fonts/msyh.ttc", "微软雅黑"),
        ("C:/Windows/Fonts/simhei.ttf", "黑体"),
        ("C:/Windows/Fonts/simsun.ttc", "宋体"),
    ],
}

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

# 假名（日文）与谚文（韩文）。它们不在 CJK_RE 的汉字区里，但同样不能用西文字体：
# 内置西文字体没有假名字形，写进去就是一片空白。
# 这两个语种是国际版的目标语之一，不单独认出来，译文直接变白纸。
KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")

# 纯 ASCII：能直接被 PDF 的 WinAnsi 编码装下，用内置西文字体最稳
ASCII_ONLY_RE = re.compile(r"[\x00-\x7f]*\Z")


# 图纸上有一类文字根本不该翻译：图号（BR-01）、修订号（E）、日期、纯型号。
# 它们不是"没翻"，而是"不需要翻"，混进未译清单会让覆盖率看起来很差，也会误导用户。
#
# 最后那个 `[A-Za-z]{1,2}\d{1,3}` 是 v1.0.9 补的：图签栏里的版本号
# 就是 "v1" 这种「一两个字母 + 一两位数字」的短代号。它原来没被认出来，
# 被送去翻译后要写进一格 7.9pt 宽、12pt 高的格子里 —— 中文"版本1"怎么排
# 都塞不下，硬写会横向溢出两倍盖住右边。代号本来就该原样留着。
# 刻意只收 1-2 个字母：放宽到 4 个会把 page1、item2 这类正常英文也算成代号。
ID_ONLY_RE = re.compile(r"^(?:[A-Z]{1,4}[-\s]?\d+[A-Za-z0-9\-\/\.]*|[A-Z]|[A-Z](?:-[A-Z])+"
                        r"|\d+[A-Za-z]{0,2}|[A-Za-z]{1,2}\d{1,3})$")

# 联系方式不是「没翻」而是「翻了就错」：邮箱、@handle、网址。
# @handle 允许带空格的人名（图纸和技术文件里常见 "@Alex Rausch" 这种
# 「邮箱前缀 + 姓名」的写法，前半段是账号、后半段是人名，整条都不该进译文）。
#
# 文件名也算同一类：交付物清单里的 DES-FFW-40-C_RevC.step、
# DES-FFW-40-C_plate_cut_profile.dxf、..._drawings.pdf 翻成中文没有任何意义，
# 留在未译清单里却会让用户以为正文漏翻了（2026-11-29 真翻译实测 8 条未译里
# 有 3 条是这种东西）。
NO_TRANSLATE_RE = re.compile(
    r"^(?:@[A-Za-z0-9_.\-]+(?:\s+[A-Za-z0-9_.\-]+)*"
    r"|[A-Za-z0-9_.\-+]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+"
    r"|(?:https?://|www\.)\S+"
    r"|[A-Za-z0-9_.\-]+\.(?:step|stp|igs|iges|stl|obj|3dm|sldprt|sldasm"
    r"|dxf|dwg|pdf|docx?|xlsx?|pptx?|zip|rar|7z|csv|txt|png|jpe?g|tiff?"
    r"|mp4|mov|avi))$", re.IGNORECASE)


def is_identifier(text: str) -> bool:
    """判断这串文字是不是图号/修订号/型号/联系方式这类不需要翻译的串"""
    t = (text or "").strip()
    if not t:
        return False
    if has_chinese(t):
        return False
    # 联系方式类先判：邮箱、@handle、网址。
    # 它们不是「没翻」而是「翻了就错」——把 @Alex Rausch 译成中文人名，
    # 或者留在未译清单里让用户去追一条本不该翻的东西，都是噪音。
    # 2026-11-29 实测：RFQ 第 1 页 28 条目标里有 1 条是 @Alex Rausch，
    # 它同时占了未译清单一项、还触发一条 residue 复核项。
    # 必须放在长度上限之前：邮箱大多超过 16 字符，否则又会被放回去翻译。
    if NO_TRANSLATE_RE.match(t):
        return True
    if len(t) > 16:
        return False
    return bool(ID_ONLY_RE.match(t))


class FontPool:
    """字体加载与缓存。字体文件只读一次，后续复用"""

    # 不读磁盘、直接用 PyMuPDF 内置的两个字体：
    #   helv —— 内置 Helvetica，纯 ASCII 用它（字符映射干净，见 font_for）
    #   cjk  —— 内置 CJK 字体，覆盖最广，韩文只认它
    BUILTIN = {"latin_ascii": "helv", "builtin_cjk": "cjk"}

    def __init__(self):
        self._cache = {}

    def get(self, kind):
        """kind: 'cjk' / 'latin' / 'latin_ascii' / 'builtin_cjk'"""
        if kind in self._cache:
            return self._cache[kind]
        if kind in self.BUILTIN:
            font = pymupdf.Font(self.BUILTIN[kind])
            self._cache[kind] = font
            return font
        font = None
        for path, _name in FONT_FILES.get(kind, []):
            if os.path.exists(path):
                try:
                    font = pymupdf.Font(fontfile=path)
                    break
                except Exception:
                    continue
        if font is None:
            # 兜底：PyMuPDF 内置 CJK 字体（宋体风格），保证不崩
            font = pymupdf.Font("cjk") if kind == "cjk" else pymupdf.Font("helv")
        self._cache[kind] = font
        return font


FONTS = FontPool()


def font_for(text):
    """
    按文字内容挑字体。四处写字的地方都走这里，别各挑各的。

    四档，按「这个字体到底有没有这个字、写进去还是不是原来那个码位」定：

    1. 韩文 → 内置 CJK 字体。实测 Windows 的雅黑、黑体、宋体、Arial
       **没有一个**带韩文字形（has_glyph 全 False），用系统字体就是满屏空白。
    2. 汉字 / 日文假名 → 雅黑（沿用原来的观感）。假名必须一起判：
       内置西文字体没有假名字形，日文译文会写成白纸。
    3. 内置西文字体能覆盖的（ASCII、西欧重音字母、西里尔字母、
       · ° × — “ ” • 这些符号）→ 内置 Helvetica。
       这一档存在的唯一理由是**字符映射准确**：PyMuPDF 写系统 TTF 时，
       ToUnicode 表按字形反查码位生成，而 Arial、雅黑都把若干字符画成
       同一个字形，反查会挑中错的那个 —— 实测「·」写成 U+A78F、
       「•」写成 U+00A0、「-」写成 U+00AD。肉眼一模一样，但复制出来是断的、
       搜索也搜不到；图纸上的数值是要被复制去下料的。内置字体的映射是干净的，
       宽度上 Helvetica 与 Arial 度量兼容，混排在同一页看不出差别。
    4. 内置西文字体装不下的（⑤⑭ 这类图纸编号、⌀ 等工程符号）
       → 内置 CJK 字体。它覆盖最广，映射同样干净。
       **不回退系统 Arial**：一行里混进一个⑤，整行的连字符和空格都会被
       写成软连字符和不换行空格（实测踩到过，就是这条注释的由来）。
    """
    s = text or ""
    if HANGUL_RE.search(s):
        return FONTS.get("builtin_cjk")
    if CJK_RE.search(s) or KANA_RE.search(s):
        return FONTS.get("cjk")
    helv = FONTS.get("latin_ascii")
    if ASCII_ONLY_RE.match(s) or all(helv.has_glyph(ord(c)) for c in set(s)):
        return helv
    return FONTS.get("builtin_cjk")


def has_chinese(text: str) -> bool:
    """判断字符串里是否含汉字"""
    return bool(CJK_RE.search(text or ""))


def detect_lang(text: str) -> str:
    """
    判断这段文字该往哪个方向翻：
      含汉字        -> 'zh'   需要转英文
      有可译的字母  -> 'en'   需要转中文
      纯符号数字    -> 'none' 不需要翻译

    「有可译的字母」这一条不能写成「有字母」：ø12mm、25mm、0.75kg 里的 mm/kg
    是单位后缀，不是词。按「有字母」判的话，这类纯尺寸在英译中方向会被送进模型，
    模型一高兴就把 ø 写成 @、把 12 写成 12.00（客户报的就是这个）。
    判定交给 typography.needs_translation，它先把「数字+单位」整体剥掉再看。
    """
    if has_chinese(text):
        return "zh"
    if re.search(r"[A-Za-z]", text or "") and typography.needs_translation(text):
        return "en"
    return "none"


# ---------------------------------------------------------------------------
# 文字块提取
# ---------------------------------------------------------------------------
class TextGroup:
    """
    一个「语义文字块」。
    图纸里一行标注常被 PDF 切成多个 span（每个字一个 span 很常见），
    必须按间距合并，否则翻译会逐字进行，语义全断。
    """

    __slots__ = ("text", "rect", "origin", "size", "color", "angle",
                 "dir", "spans", "lang", "index", "block", "extra")

    def __init__(self):
        self.text = ""
        self.rect = None
        self.origin = None
        self.size = 0.0
        self.color = 0
        self.angle = 0.0
        self.dir = (1.0, 0.0)
        self.spans = []
        self.lang = "none"
        self.index = -1
        self.block = -1        # 所属 PDF 文字块编号，用于段落重组
        # 与这一条重合、已被合并掉的另一份文字的位置（见 _dedupe_groups）。
        # 擦除时要连它一起擦，否则留下来的那一份原样印在页面上。
        self.extra = []

    def __repr__(self):
        return f"<Group {self.text!r} size={self.size:.1f} angle={self.angle:.0f}>"


def _span_projection(span, line_dir):
    """
    计算 span 沿书写方向的起止投影位置，用于判断相邻 span 是否连在一起。
    水平文字 d=(1,0) 投影就是 x；竖排文字 d=(0,-1) 投影是 -y。
    注意：dir 是 line 级属性，span 里没有这个键。
    """
    dx, dy = line_dir
    ox, oy = span["origin"]
    start = ox * dx + oy * dy
    # 用 bbox 在书写方向上的实际跨度，比字体测量更准
    b = pymupdf.Rect(span["bbox"])
    extent = abs(b.width * dx) + abs(b.height * dy)
    return start, extent


def _dup_key(text):
    """判「同一条文字」用的归一化：只留字母、数字和汉字。

    同一行被画两遍时，两份的写法常差一个全角括号、一个不换行空格、
    或者破折号被写成「一」（`询价 — DES...` 与 `询价一DES...`）。
    这些差异一个都不能当区别，否则重影照样合不掉 —— 只留「实字」来比。
    """
    s = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", s)


def _dedupe_groups(groups):
    """
    合并「同一处文字被画了两遍」的重复块，返回合并后的列表。

    为什么需要（2026-11-29 客户截图）：有些 PDF 在几乎相同的位置把同一行
    文字画了两次 —— 二次转换、套模板、或者我们自己上一版处理过的文件都会
    这样。人眼只看到一行，程序读到两行：两条各自送去翻译（模型两次输出还
    不一样），两条各自写回原处，图上就成了两行字压在一起。
    客户说的「格式突然错乱」就是这种重影。

    判据两条同时成立才合并：归一化后文字相同、矩形重叠超过小的一半的 55%。
    只看重合、不看文字相同的话，会把「标题」和「页眉」这种真·两处合并掉
    （它们文字一样但位置不重合，所以安全）。

    合并方向：留面积大的那一份（字号大的那条更像正文），
    把另一份的矩形记进 keep.extra，擦除时一起擦掉 —— 只留一份不擦，
    页面上会剩一条原文没被替换。
    """
    keep = []
    for g in groups:
        key = _dup_key(g.text)
        merged = False
        for k in keep:
            a, b = k["g"].rect, g.rect
            inter = (a & b).get_area()
            if inter <= 0:
                continue
            small = min(a.get_area(), b.get_area())
            ratio = inter / small if small > 0 else 0.0
            # 判定一：文字相同、重合过半 → 同一行画了两遍
            same_text = bool(key) and k["key"] == key and ratio > 0.55
            # 判定二：文字不同、但重合到 70% 以上、字号也接近 → 也是同一处
            # 画了两遍，只是两次译法不同（`询价 — DES…` 与 `询价一DES…`）。
            # 光靠文字判据合不掉这种 —— 它们本来就不是同一个串。
            # 阈值定得高，是为了不误伤真的叠在一起的东西（印章压字、
            # 尺寸标注压引线），那种情形字号通常差得远。
            size_ok = (0.8 <= (g.size / k["g"].size if k["g"].size else 0) <= 1.25)
            ghost = ratio > 0.70 and size_ok and abs(g.angle - k["g"].angle) < 1
            if not (same_text or ghost):
                continue
            # 面积大的留下，另一份的位置挂到它身上
            if g.rect.get_area() > k["g"].rect.get_area():
                k["g"], g = g, k["g"]
                k["g"].extra.extend(g.extra)
                k["key"] = key
            k["g"].extra.append(pymupdf.Rect(g.rect))
            merged = True
            break
        if not merged:
            keep.append({"key": key, "g": g})
    return [k["g"] for k in keep]


def extract_groups(page, page_no: int = 0):
    """
    从页面提取文字块列表。
    合并规则：同一行内、同字号、间距小于 0.6 个字高的 span 视为同一段文字。
    """
    groups = []
    raw = page.get_text("dict")

    for block in raw.get("blocks", []):
        if block.get("type") != 0:      # 0 = 文字块，其他是图片
            continue
        block_no = block.get("number", -1)

        for line in block.get("lines", []):
            line_dir = tuple(line.get("dir", (1.0, 0.0)))
            pending = []                # 当前正在累积的 span 集合
            last_end = None
            last_size = None

            for span in line.get("spans", []):
                text = span.get("text", "")
                # 纯空白 span 直接丢弃，避免占据位置
                if not text.strip():
                    continue

                start, extent = _span_projection(span, line_dir)
                size = span.get("size", 10)

                # 判断是否需要断开成新块：
                #   字号变了 或 与上一个 span 间距过大（超过 0.6 字高）
                need_split = False
                if pending:
                    if last_size and abs(size - last_size) > 0.5:
                        need_split = True
                    elif last_end is not None and (start - last_end) > 0.6 * size:
                        need_split = True
                    elif (start - last_end) < -0.5 * size:
                        # 位置回退说明是另一排（换行或不同基线）
                        need_split = True

                if need_split and pending:
                    groups.append(_make_group(pending, line_dir, page_no, block_no))
                    pending = []

                pending.append(span)
                last_end = start + extent
                last_size = size

            if pending:
                groups.append(_make_group(pending, line_dir, page_no, block_no))

    # 先合并「同处被画两遍」的重复块，再编号 —— 编号是后面登记/回读用的键，
    # 合并完再编才不会留空号
    groups = _dedupe_groups(groups)
    for i, g in enumerate(groups):
        g.index = i
        g.lang = detect_lang(g.text)
    return groups


def _en_vocab():
    """
    术语表里的英文词表，用来把粘连串拆回词。

    只在第一次调用时读一遍 CSV（669 条），之后复用。
    读不到就返回空集 —— 拆不动时保持原样，绝不让提取环节抛异常。
    """
    global _EN_VOCAB
    if _EN_VOCAB is not None:
        return _EN_VOCAB
    words = set()
    try:
        from . import dict_engine
        for en in dict_engine.Glossary().en2zh:
            for w in en.split():
                w = w.strip(".,;:()[]{}/\\-\"'")
                # 只收纯字母，且长度 >=2：单词表里混进 1 个字母的缩写
                # 会把任何串都拆开，反而制造新的粘连
                if len(w) >= 2 and w.isalpha():
                    words.add(w.upper())
    except Exception:
        pass
    _EN_VOCAB = words
    return _EN_VOCAB


_EN_VOCAB = None


def _make_group(spans, line_dir, page_no, block_no=-1):
    """把若干个相邻 span 合成一个文字块"""
    g = TextGroup()
    g.spans = list(spans)
    g.block = block_no
    # 用排版模块拼接，不用 "".join：CAD 导出常把一句话切成多个 span，
    # 词与词之间没有空格字符、只有坐标上的空隙。直接拼接会拼出
    # QTY750panels 这种串，翻译器会当成型号原样返回，图上就留下一串粘字。
    g.text = typography.join_spans(spans)
    # 拼接之后仍然可能粘着：QTY750panels 这种串本身就是由一个 span 送出来的
    # （CAD 导出、或者上游 OCR 已经吃掉了空格），join_spans 没有边界可依据。
    # 按术语表把它拆回 QTY 750 panels，翻译器才认得这是「数量 + 数字 + 单位」。
    g.text = typography.split_glued_text(g.text, _en_vocab())
    # 冒号后面补空格：SURFACE TREATMENT:Hot-dip 粘成一条时，
    # 翻译器会当成一段完整规格原样返回，图上就留着英文。
    g.text = typography.fix_word_gaps(g.text)
    g.dir = line_dir

    # 位置取并集，保证擦除时覆盖所有字符
    rect = pymupdf.Rect(spans[0]["bbox"])
    for s in spans[1:]:
        rect |= pymupdf.Rect(s["bbox"])
    g.rect = rect

    # 字号取最大（混合字号时按最大的排版，视觉上更接近原图）
    g.size = max(s.get("size", 10) for s in spans)
    # 颜色沿用第一个 span（同一段文字颜色通常一致）
    g.color = spans[0].get("color", 0)
    # 起点用第一个 span 的 baseline 起点
    g.origin = pymupdf.Point(spans[0]["origin"])

    # 旋转角：由书写方向反算（PDF 的 y 轴向下，所以取负号）
    dx, dy = line_dir
    g.angle = -math.degrees(math.atan2(dy, dx))
    return g


# ---------------------------------------------------------------------------
# 擦除与写回
# ---------------------------------------------------------------------------
def erase_text(page, groups):
    """
    定向擦除文字。
    fill=None      -> 不加白色遮盖块，擦完露出下面的原始图形
    graphics=NONE  -> 不移除线稿，这是图形不失真的关键
    images=NONE    -> 不移除图片，扫描件背景得以保留
    """
    for g in groups:
        # 略微外扩，避免字符边缘残留（0.3pt 足够，不会误伤邻近线条）
        rects = [g.rect] + list(getattr(g, "extra", ()) or ())
        for base in rects:
            r = pymupdf.Rect(base)
            r.x0 -= 0.3
            r.y0 -= 0.3
            r.x1 += 0.3
            r.y1 += 0.3
            page.add_redact_annot(r, fill=None)

    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )


def _int_to_rgb(c):
    """PDF 里颜色是整数（0xRRGGBB），转成 0-1 浮点三元组"""
    return ((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255


def _ink_quad(font, texts, size, origin, angle=0.0):
    """
    这一笔字实际会占到的四边形（按基线方向算，斜排也准）。

    为什么不能只给外包矩形：38° 的斜排文字，外包矩形的左上角是一块
    空白三角，拿它去判「有没有压到上面的字」必然误报 —— 源文件里
    那条 108" pivot to pivot 就是这么被算成压住 sits on the extender's
    bottom rail 的，实际两行根本没碰。判压字必须按真实字形范围。

    返回 [P0, P1, P2, P3]（基线起点 → 右上 → 右下 → 左下），算不出来返回 None。
    """
    return _ink_corners(font, texts, size, origin, angle)


def _ink_corners(font, texts, size, origin, angle=0.0):
    """四角 + 宽高的底层实现，_ink_quad / _ink_rect 共用，避免算两遍。"""
    if not texts:
        return None
    try:
        w = max(font.text_length(t or "", fontsize=size) for t in texts)
    except Exception:
        return None
    try:
        asc = font.ascender * size
        desc = font.descender * size        # descender 是负值
    except Exception:
        asc, desc = size * 0.8, -size * 0.2
    # 折行的第一行在基线之上 (n-1) 个行距处，占高要一起算进去
    lift = (len(texts) - 1) * size * WRAP_LINE_LEAD
    w = max(w, 0.5)
    asc += lift

    if abs(angle) < 0.5:
        pts = [pymupdf.Point(origin.x, origin.y - asc),
               pymupdf.Point(origin.x + w, origin.y - asc),
               pymupdf.Point(origin.x + w, origin.y - desc),
               pymupdf.Point(origin.x, origin.y - desc)]
        return pts
    # 方向要取反：写入用的 morph=(origin, Matrix(angle)) 画出来的字，
    # 朝向正好是 Matrix(angle) 的逆（PyMuPDF 里 Point*Matrix 与 morph 反着来）。
    # 实测 angle=-38 写出来是右下斜，按 Matrix(-38) 算四角却跑到左上去 ——
    # 镜像的墨迹框会让复核去错地方读字（判「原位空白」），重写时也擦不干净。
    try:
        m = pymupdf.Matrix(-angle)
    except Exception:
        return None
    pts = []
    for dx, dy in ((0, -asc), (w, -asc), (w, -desc), (0, -desc)):
        q = pymupdf.Point(dx, dy) * m
        pts.append(pymupdf.Point(origin.x + q.x, origin.y + q.y))
    return pts


def _ink_rect(font, texts, size, origin, angle=0.0):
    """
    这一笔字实际会占到的矩形。

    为什么要单独算：擦除和回读都只认原框（TextGroup.rect），但写入是允许
    适度溢出的 —— 单行最多可以写到框宽的 1.4 倍（FIT_MAX_RATIO），
    折行时第二行贴着原基线往上叠。按原框擦，上一版溢出的那一截就擦不掉，
    打回重写时新旧两版叠在一起，页面上留下半截旧词（实测残留过一个 H）；
    按原框回读，溢出的部分也读不到，写好的会被误判成空白块。

    返回 Rect；算不出来返回 None（调用方按原框处理即可）。
    """
    pts = _ink_corners(font, texts, size, origin, angle)
    if not pts:
        return None
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    return pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))


def _erase_rects(page, rects):
    """
    按一组矩形擦除文字。用于「上一版写出去的范围比原框大」的情形：
    erase_text 只吃 TextGroup.rect，覆盖不到溢出部分。
    """
    rects = [r for r in rects if r is not None]
    if not rects:
        return
    for r in rects:
        page.add_redact_annot(pymupdf.Rect(r), fill=None)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )


def _fit_to_width(font, text, base_size, width, floor=3.5):
    """
    把字号缩到「整串宽度不超过 width」，且不低于 floor。

    与 fit_font_size 的区别：那个允许 1.25 倍溢出、并有 0.62 的字号下限，
    用来排正常标注很合适；但单位声明格、说明行这类**必须待在格子里**的位置
    不能溢出一丝 —— 溢出去压的就是隔壁格子里的字。
    """
    if width <= 0 or not text:
        return base_size
    try:
        natural = font.text_length(text, fontsize=base_size)
    except Exception:
        return base_size
    if natural <= 0 or natural <= width:
        return base_size
    return max(floor, base_size * width / natural)


def _rects_overlap(a, b, pad=0.0):
    """两个矩形有没有重叠。pad 是允许的贴合余量（格子紧挨着时不算撞上）"""
    try:
        return not (a.x1 <= b.x0 + pad or b.x1 <= a.x0 + pad
                    or a.y1 <= b.y0 + pad or b.y1 <= a.y0 + pad)
    except AttributeError:
        return False


def _same_rect(a, b, tol=0.6):
    """两个矩形是不是同一处（避免「自己挡自己」）"""
    try:
        return (abs(a.x0 - b.x0) < tol and abs(a.y0 - b.y0) < tol
                and abs(a.x1 - b.x1) < tol and abs(a.y1 - b.y1) < tol)
    except AttributeError:
        return False


def fit_font_size(font, text, base_size, max_len, min_scale=0.62, overflow=1.25):
    """
    计算写回字号。
    思路：译文比原文长是常态，硬缩字号会让图纸看起来不协调。
    所以优先允许适度溢出（标注周围通常有空白），只有溢出太夸张才缩字号。
    缩字号也设下限，避免小到看不清。
    """
    if max_len <= 0:
        return base_size
    natural = font.text_length(text, fontsize=base_size)
    if natural <= 0:
        return base_size
    if natural <= max_len * overflow:
        return base_size                     # 小幅溢出，保持字号不变
    scaled = base_size * max_len / natural
    return max(scaled, base_size * min_scale)


# ---------------------------------------------------------------------------
# 折行：单行放不下时换两行
# ---------------------------------------------------------------------------
# 图纸上有一个绕不过去的矛盾：中文「门板」两个字，译成英文是 DOOR PANEL 九个字符，
# 而那个格子只有 14pt 宽。硬缩字号能把字塞进去，但 2.5pt 的字等于没写 ——
# 打印出来是一道灰线。折成两行能把可用字号抬近一倍（实测 2.5pt → 4.8pt），
# 代价是多占一行高度。
#
# 三条约束缺一不可，少一条都会把图纸搞坏：
#   1. 只在词边界断行（中文、日文、韩文可以逐字断），绝不把 DOOR 劈成 DOO / R；
#   2. 最多两行，两行总高不超过上面的净空；
#   3. 上方没有空间就不折 —— 折出来的第二行会压到上面那一行字，
#      比「这处没翻译」难看得多，也更难发现。
# 折行规则放在 core/textfit.py：文字层和位图层共用同一套，不做两份。
# 同一份图纸里两处一样宽的框，一处折行一处留白，看着就不可信。
WRAP_MAX_LINES = textfit.WRAP_MAX_LINES
WRAP_LINE_LEAD = textfit.WRAP_LINE_LEAD
WRAP_MIN_SIZE = textfit.WRAP_MIN_SIZE
wrap_tokens = textfit.tokens
wrap_text = textfit.wrap_text
wrap_fit = textfit.wrap_fit

# 单行算完仍然超框宽这么多倍，就判「写不下」，保留原文。
# 1.4 的来由：正常标注允许 1.25 倍溢出（fit_font_size 的默认值），
# 再大就会盖到相邻文字或尺寸线上，宁可这处保留原文。
FIT_MAX_RATIO = 1.4

# 竖排标注最多能借多长的空白（按字号倍数）。竖排的框长就是那串数字的长度，
# 译文变长很常见（96" → 2438.40mm 是两倍半），而尺寸线上下通常空着。
# 上限按 6 倍字高定：再长就不像沿着尺寸线写的了，宁可缩字号。
VERT_BLEED_EM = 6.0

# 字号缩放的两条线，与位图层共用（规则放在 typography，两边各写一份迟早走偏：
# 同一份图纸里两处一样宽的框会出现两种缩放结果）
#   SHRINK_FLOOR 优先线 —— 缩到这里就先想办法救（折行），别再往下压
#   SHRINK_HARD  保底线 —— 低于它就不写，保留原文并如实汇报
SHRINK_FLOOR = typography.SHRINK_FLOOR
SHRINK_HARD = typography.SHRINK_HARD
# 可读下限：写进图纸的字不小于这个值，低于它宁可保留原文
MIN_READABLE = typography.MIN_READABLE


def _run_length(rect, angle, size):
    """
    这条标注沿文字方向能排多长。

    原文一直按「框宽 / 框高」算，对横排和 90° 竖排没问题，但斜排全错：
    38° 斜排文字的外包矩形宽 = 长×cos38 + 字高×sin38，只有真正长度的
    八成，按它算等于把可用长度砍掉两成 —— BR-01 那条 `108" pivot to
    pivot` 因此从 7.4pt 被压到 5.8pt，比源文件小了一圈。
    折行时更明显：外包矩形的左上角是块空白三角，那段根本不能写字。

    解法是把外包矩形的宽高换成沿基线方向的长度：
        宽 ≈ L·cos + h·sin  ；高 ≈ L·sin + h·cos
    两式各解出 L，取小的那个（两个约束都得满足）。
    0° 时 sin=0，只剩宽；90° 时 cos=0，只剩高 —— 与原来的取值一致，
    所以只有斜排会变。
    """
    t = math.radians(abs(angle) % 180)
    c, s = abs(math.cos(t)), abs(math.sin(t))
    w = (rect.width - size * s) / c if c > 1e-3 else rect.height
    h = (rect.height - size * c) / s if s > 1e-3 else rect.width
    return max(min(w, h), 0.0)


def _poly_hits_rect(pts, rect, tol=0.4):
    """
    凸四边形和矩形是否**真的**相交（分离轴判定）。

    tol 是允许的重叠深度：字框本来就比字形大一圈（含升降部），
    挨着但不碰的情况很多，重叠不到 tol 一律不算压字。
    """
    r = pymupdf.Rect(rect.x0 + tol, rect.y0 + tol,
                     rect.x1 - tol, rect.y1 - tol)
    if r.is_empty:
        return False
    a = [(p.x, p.y) for p in pts]
    b = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
    for poly in (a, b):
        for i in range(len(poly)):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % len(poly)]
            ax, ay = y1 - y2, x2 - x1          # 边的法线
            pa = [ax * px + ay * py for px, py in a]
            pb = [ax * px + ay * py for px, py in b]
            if max(pa) <= min(pb) or max(pb) <= min(pa):
                return False                   # 找到分离轴，不相交
    return True


def _same_rect(a, b, tol=0.8):
    """两块框是不是「同一处文字」（自己那条原文）。"""
    return (abs(a.x0 - b.x0) <= tol and abs(a.y0 - b.y0) <= tol
            and abs(a.x1 - b.x1) <= tol and abs(a.y1 - b.y1) <= tol)


def _rotated_shift(g, text, size, font, obstacles, skip=(), max_em=2.2):
    """
    斜排文字起点压到邻字时，沿自己的方向把起点后移，直到让开。

    为什么只能沿方向挪：斜排标注是贴着尺寸线写的，往侧面挪会骑到管壁
    或虚线上；沿方向挪只是「晚一点起笔」，观感最轻。
    为什么必须挪：中文是全角字，比英文窄字宽一倍 —— 源文件里一个细
    `1` 从 `sits` 缝里穿过去不显眼，换成「转」就直接糊在别人的字上了。

    返回 (dx, dy)；让不开（或本来就没压上）返回 None，调用方按原位写。
    """
    if not obstacles or abs(g.angle) < 1.0:
        return None
    base = _ink_corners(font, [text], size, g.origin, g.angle)
    if not base:
        return None
    keep = [r for r in obstacles
            if not _same_rect(r, g.rect)
            and not any(_same_rect(r, s) for s in skip)]
    if not any(_poly_hits_rect(base, r) for r in keep):
        return None                            # 没压上，别动
    try:
        # 与 _ink_corners 同一套方向约定：取 -angle 才是文字真正前进的方向
        d = pymupdf.Point(1, 0) * pymupdf.Matrix(-g.angle)
    except Exception:
        return None
    step = max(size * 0.25, 0.3)
    k = step
    while k <= max_em * size + 1e-6:
        o = pymupdf.Point(g.origin.x + d.x * k, g.origin.y + d.y * k)
        pts = _ink_corners(font, [text], size, o, g.angle)
        if pts and not any(_poly_hits_rect(pts, r) for r in keep):
            return (d.x * k, d.y * k)
        k += step
    return None


def _room_below(rect, obstacles, limit):
    """这条标注正下方到最近文字之间的净空高度，最多按 limit 算。

    竖排文字往下写的（dir 朝下）要用它：和 _room_above 是一个镜面对称的算法，
    同样的容差理由见那边。
    """
    room = limit
    for r in obstacles:
        if r.y0 < rect.y1 - 0.5:               # 只算在脚下的
            continue
        if r.x1 < rect.x0 - 1 or r.x0 > rect.x1 + 1:
            continue
        room = min(room, r.y0 - rect.y1)
    return max(room, 0.0)


def _free_run_along(g, obstacles, limit, page_rect=None):
    """
    这条标注从原文末尾继续往前写，还能写多长（沿自己的书写方向）。

    竖排的尺寸标注框长就是那串数字的长度，翻译成中文往往更长
    （96" 要写成 2438.40mm），按框长算就只有「写不下、保留原文」一条路，
    可尺寸线上的上下常常是一大片空白。这里量一下这段空白，
    有就借来用 —— 只在竖排（90°/270°）上做，横排的借法另有一套
    （_free_run_right），斜排的伸展方向不好判断，不动。
    """
    if abs(abs(g.angle) % 180 - 90) > 1.0:
        return 0.0
    try:
        d = pymupdf.Point(1, 0) * pymupdf.Matrix(-g.angle)
    except Exception:
        return 0.0
    if abs(d.y) < 0.9:
        return 0.0
    if d.y < 0:                                  # 往上写
        room = _room_above(g.rect, obstacles, limit)
        if page_rect is not None:                # 别顶出纸面
            room = min(room, max(g.rect.y0 - page_rect.y0 - 2.0, 0.0))
        return room
    room = _room_below(g.rect, obstacles, limit)
    if page_rect is not None:
        room = min(room, max(page_rect.y1 - g.rect.y1 - 2.0, 0.0))
    return room


def text_obstacles(page, extra=()):
    """
    页面上「已有文字」的位置，用来判断某条标注上方还有多少净空。

    只看文字，不看线条。线条（表格框、尺寸线）取不到稳定语义，
    把它们也算进来会让绝大多数标注都不敢折行 —— 图纸全是线。
    文字是真正会被压住看不清的东西，先保住它。
    """
    rects = []
    try:
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                for sp in ln.get("spans", []):
                    if str(sp.get("text", "")).strip():
                        rects.append(pymupdf.Rect(sp["bbox"]))
    except Exception:
        pass
    for r in extra:
        if r is not None:
            rects.append(pymupdf.Rect(r))
    return rects


def _room_above(rect, obstacles, limit):
    """这条标注正上方到最近文字之间的净空高度，最多按 limit 算。

    注意这里的 0.5pt 容差是有用的：这批源文件的注释区行距比字高还紧，
    上一行的字框下边缘本来就探进下一行顶边零点几磅（字框高 4.6pt、行距 4.0pt），
    把这种正常紧排当成「头顶没地方」会把整片注释的折行全禁掉 ——
    实测一份 10 页文件因此多出 9 行中文没翻。真正的判断交给
    _wrap_hits_neighbor：折出来的第一行到底压没压到别人的字，按实算的墨迹框看。
    """
    room = limit
    for r in obstacles:
        if r.y1 > rect.y0 + 0.5:               # 只算在头顶上的
            continue
        if r.x1 < rect.x0 - 1 or r.x0 > rect.x1 + 1:   # 横向不重叠的不挡路
            continue
        room = min(room, rect.y0 - r.y1)
    return max(room, 0.0)


def _wrap_hits_neighbor(g, lines, size, obstacles, font):
    """折行写回时，抬上去的第一行会不会压在上一行字上。

    折行是往上叠的（最后一行对齐原 baseline，其余往上排），所以只可能压到
    「上一行」。判断依据是**第一行字身的上沿**，不是行框的上沿：
    这批源文件注释区的行距比字框还小，上下两行的框本来就互相探进去一截，
    按框算会把明明错开的也算成压字 —— BR-01 第 5 页三行注释就是这么被误判，
    整页多留了中文。按字身算才分得开：上一行的框底刚碰到第一行字顶，不算压；
    真的探进字身里，才算。

    只要碰上了就返回 True —— 调用方据此放弃折行，改走「往右侧空白写」或
    保留原文，两条路都不会印出两行互相压着的字。
    """
    if not lines or len(lines) < 2:
        return False
    gap = size * WRAP_LINE_LEAD
    base1 = g.origin.y - (len(lines) - 1) * gap       # 折出来第一行的基线
    top = base1 - typography.INK_TOP * size           # 第一行字身的上沿
    tol = size * 0.10                                 # 正常紧排那点探入不算压字
    try:
        widest = max(font.text_length(seg, fontsize=size) for seg in lines)
    except Exception:
        widest = g.rect.width
    left = g.origin.x
    right = g.origin.x + max(widest, 1.0)
    for o in obstacles:
        if abs(o.x0 - g.rect.x0) < 0.01 and abs(o.y0 - g.rect.y0) < 0.01:
            continue                                  # 自己那一条
        if o.y0 >= base1 - 0.5:                       # 起点在本行基线下方的，不是「上一行」
            continue
        if o.x1 < left - 0.5 or o.x0 > right + 0.5:   # 横向错开的
            continue
        if o.y1 > top + tol:                          # 框底探进第一行字身了
            return True
    return False


def _free_run_right(rect, obstacles, limit):
    """这条标注右侧到最近文字之间的净空宽度，最多按 limit 算。

    表格里的中文标签（「要求」「厚度」「材质」）只有两三个字，框宽就是
    那两三个字，二十来磅。译成英文变成 Requirement / Thickness，
    按框宽算永远写不下 —— 结果整列留着中文，客户看到的就是「中英混掺」。
    而这几格的右边通常是大片空白（格子比字宽得多），按「框宽 + 右侧净空」
    重新排一次就写得下了。
    """
    room = limit
    for r in obstacles:
        if r.y1 <= rect.y0 + 1 or r.y0 >= rect.y1 - 1:   # 垂直不重叠的不挡路
            continue
        if r.x0 < rect.x1 - 1:                  # 只算右边的
            continue
        room = min(room, r.x0 - rect.x1)
    return max(room, 0.0)


def plan_group(g, text, obstacles=(), policy=None, skip=(), page_rect=None):
    """
    给一条标注排版：单行 / 折两行 / 写不下。

    返回 {"g","text","font","size","lines","fits","why"}。
    fits=False 表示无论怎么排都写不下，调用方**必须保留原文** ——
    擦了又写不上，原位就成一块空白，比「这里没翻译」糟得多。

    policy 是排版策略（core/layout_policy.py）：能不能借右侧空白、能不能折行、
    保底字号下限这些，中译英和英译中该不一样。不传就用默认策略，
    默认值逐项等于这套逻辑原来的写死取值，所以老调用点行为不变。

    判断顺序是「先看实际宽度」，不看字号数字：
    fit_font_size 有 0.62 的字号下限，极端窄框里它返回的字号看着不小，
    实际写出来却溢出两倍（SledBox 的 v1 那格就是这么坏的 ——
    7.9pt 的框写 6.2pt 的字，实际宽 16pt）。所以这里一律按算完的
    实际宽度判，字号只是中间量。
    """
    policy = policy or layout_policy.DEFAULT_POLICY
    font = font_for(text)
    # 可排版长度：沿文字方向算。横排就是框宽，90° 竖排是框高，
    # 斜排按外包矩形反解（见 _run_length）—— 早先按 abs(angle) 一刀切成
    # 「宽」或「高」，斜排两头不靠，只能拿到真实长度的八成。
    box = _run_length(g.rect, g.angle, g.size)

    # 写入前的排版规范化：压掉多余空格、补上标点后的空格、
    # 中文换全角标点。这一步只改写法不改字义。
    text = typography.normalize(text)
    # 再把模型凭空写长的尺寸收回原件的长度：3.00mm→3mm、50.00×50.00×2.50
    # →50×50×2.5。省下的是实打实的版面宽度，也是把精度表达还原回原文。
    text = typography.tighten_numbers(text)
    # 中英之间留半个字的空隙是中文排版的通行做法，但它会占宽。
    # 所以只在「加了还放得下」时才加 —— 窄框里先保证塞得进去，
    # 空隙是锦上添花，不能为了好看把一整条挤成写不下。
    spaced = typography.space_cjk_latin(text) if policy.add_cjk_latin_space else text
    if spaced != text and box > 0:
        try:
            if (font.text_length(spaced, fontsize=g.size)
                    <= box * FIT_MAX_RATIO):
                text = spaced
        except Exception:
            pass

    out = {"g": g, "text": text, "font": font, "size": g.size,
           "lines": None, "fits": True, "why": ""}
    if box <= 0:
        return out

    size = fit_font_size(font, text, g.size, box, min_scale=policy.hard_shrink)
    need = font.text_length(text, fontsize=size)
    single_ok = need <= box * FIT_MAX_RATIO
    # 这条标注允许缩到的最小字号（原字号与可读下限取小，见 typography.readable_floor）
    # 两个比例都从策略里取：译成中文时笔画密，下限该比译成英文高。
    floor_size = typography.readable_floor(
        g.size, policy.hard_shrink, policy.min_readable)

    # 折行是「候选方案」，不是必经步骤：只有它写得出**比单行更大**的字号时才用。
    # 早先无条件优先折行，出现过「折成一行、字号还更小」的荒唐结果 ——
    # wrap_fit 在窄框里会把两行压回一行并降字号，那还不如老实单行缩一点。
    #
    # 什么时候值得试：字号已经掉到优先线以下（说明被压得厉害），
    # 或者干脆超框 1.4 倍写不进去。
    if (policy.allow_wrap and abs(g.angle) < 0.5
            and (size < g.size * policy.soft_shrink or not single_ok)):
        # 可用高度 = 自己这行的高度 + 上方净空（封顶 2 倍字高：
        # 再往上的空间多半已经越过了表格线，占用会压到别的格子）
        room = min(g.rect.height + _room_above(g.rect, obstacles, 3.0 * g.size),
                   g.rect.height * 2.0 + 2.0)
        # 折行的可用宽**就是框宽，一点不给余量**。v1.0.9 这里给的是 box*1.1，
        # 想着「折一下总能多挤 10%」，实际结果是折出来的两行都超框：
        # 擦除只擦到框边，上一版超出那一截擦不掉，页面残留半截旧词。
        plan = wrap_fit(font, text, g.size, box, room)
        if (plan and len(plan[1]) >= 2 and plan[0] > size
                and plan[0] >= floor_size - 1e-6
                # 折上去那几行不能压在上一行字上：注释区行距紧的时候，
                # 「上方净空」是按行框估的，估得出来但字真摆上去就叠在别人身上了。
                # 碰上了就不折，交给下面的「往右侧空白写」，宁可不折也不叠印。
                and not _wrap_hits_neighbor(g, plan[1], plan[0], obstacles, font)):
            out["size"], out["lines"] = plan
            return out

    if single_ok and size >= floor_size - 1e-6:
        # 缩到优先线以下、折行又救不回来的，仍然写进去 —— 字偏小但读得出，
        # 比留着原文让人再手工补一遍强。这类要记下来，让用户知道哪几处偏小。
        if size < g.size * policy.soft_shrink:
            out["small"] = True
        out["size"] = size
        # 斜排：起点正落在邻字身上时，沿尺寸线后移一点起笔（见 _rotated_shift）。
        # 只对单行斜排做 —— 折行往上叠的字本来就要靠 _wrap_hits_neighbor 管。
        sh = _rotated_shift(g, text, size, font, obstacles, skip)
        if sh:
            out["shift"] = sh
        return out

    # 单行写不下、折行也救不回来 —— 最后试一次「往右边空白处写」。
    # 只对横排做（竖排的伸展方向是纵向，借横向空白没意义），
    # 而且只在右侧净空够宽时做：净空不到框宽一半，借了也还是写不下。
    # 中译英才真需要这一招：英文通常是中文的两到四倍长，二十来磅宽的表格格里
    # 怎么缩字号都装不下。英译中不借 —— 中文更短，格子本来就够，借了反而
    # 把标签甩到很远的地方，看着像排错了。借不借由策略按语言方向给。
    if policy.allow_bleed_right and abs(g.angle) < 0.5:
        room = _free_run_right(g.rect, obstacles,
                               limit=g.size * policy.bleed_limit_em)
        wide = box + room
        if room > max(box * policy.bleed_min_ratio, g.size):
            size2 = fit_font_size(font, text, g.size, wide,
                                  min_scale=policy.hard_shrink)
            need2 = font.text_length(text, fontsize=size2)
            if (need2 <= wide * FIT_MAX_RATIO
                    and size2 >= floor_size - 1e-6 and size2 > size + 1e-3):
                out["size"] = size2
                out["bleed"] = room      # 借了右侧多少空间，回调给排版记录
                return out

    # 竖排同理，只是借的方向改成沿尺寸线上下：把换算后的中文写长一点，
    # 只要前面是空白就走得通。不这么做的话，`96" fence (72" + 24")`
    # 这类竖排尺寸标注永远停在「框太窄」，留一行英文英寸在毫米图上 ——
    # 车间看着单位栏的 mm、读着 96 这个数，比不译更危险。
    if abs(abs(g.angle) % 180 - 90) <= 1.0:
        room = _free_run_along(g, obstacles, g.size * VERT_BLEED_EM, page_rect)
        if room > max(g.size * 0.5, box * 0.15):
            wide = box + room
            size2 = fit_font_size(font, text, g.size, wide,
                                  min_scale=policy.hard_shrink)
            need2 = font.text_length(text, fontsize=size2)
            if (need2 <= wide * FIT_MAX_RATIO
                    and size2 >= floor_size - 1e-6):
                out["size"] = size2
                out["bleed"] = room
                sh = _rotated_shift(g, text, size2, font, obstacles, skip)
                if sh:
                    out["shift"] = sh
                return out

    out["fits"] = False
    out["why"] = "框太窄，译文放不下"
    return out


def write_paragraph(page, lines, new_text, out_layout=None, policy=None,
                    obstacles=()):
    """
    整段译文写回：按原来的行数、每行宽度重新断行，再逐行放回原来的 baseline。

    为什么不整段写成一行：图纸上的段落在版面上占固定高度，
    写成一行会压到下面的图形或表格线上；
    按原行数回填，版面高度和行距完全不变，只有字变了。

    例外：两三行的「短标签」（例如 ⑥ Lock pin / spring loaded, pull ring），
    中文往往一个短句就说完，硬按原行数拆会把词语劈开（「弹簧加」/「载，带拉环」）。
    这种一律合成一行，字号按最宽那行的空间自适应。

    out_layout 传一个空字典进来，会回填 {"size","parts"}：这次实际排出来的
    字号和每行落点。打回重写时靠它把上一版写出去的范围一起擦掉 ——
    段落最后一行会吃下全部剩余文字，可能比原行宽出一截，
    只擦原框就会留下半截旧词。
    """
    # 段落回填也走同一套标点/空格规范。两处各写一份的话，
    # 同一张图上段落和单行标注会出现两种逗号，看着像是两个人做的。
    new_text = typography.normalize(new_text)
    font = font_for(new_text)

    if len(new_text) <= 26 and len(lines) <= 2:
        box = max(g.rect.width for g in lines)
        right = max(g.rect.x1 for g in lines)
        top = min(g.rect.y0 for g in lines)
        bot = max(g.rect.y1 for g in lines)
        # 右邻文字有多远。图纸上标注周围通常空着，允许适度溢出没问题；
        # 但表格和列表里右边就是相邻列的内容，25% 的溢出空间会直接把字
        # 压到对方身上 —— 2026-11-29 实测：RFQ 第 2 页一格中文越过列线 19pt，
        # 把 Qty 列的「1」整个盖住，读起来像「1」丢了。
        # 所以只有确认右边没东西时才吃溢出余量，有东西就按实际净空算，
        # 一分不许越过。
        room = None
        for ob in obstacles or ():
            try:
                if ob.x0 <= right - 1:              # 不在本行右侧
                    continue
                if ob.y1 <= top + 1 or ob.y0 >= bot - 1:   # 不在同一行带内
                    continue
            except AttributeError:
                continue
            gap = ob.x0 - right
            room = gap if room is None else min(room, gap)
        if room is None:
            size = fit_font_size(font, new_text, lines[0].size, box)
        else:
            avail = box + max(room - 2.0, 0.0)      # 留 2pt 净空
            size = fit_font_size(font, new_text, lines[0].size, avail,
                                 overflow=1.0)
        # 只有「合成一行还看得清」时才合成；缩得太厉害就退回按行回填，
        # 宁可两行，也不要把字缩到看不清
        if size >= lines[0].size * 0.8:
            g = lines[0]
            tw = pymupdf.TextWriter(page.rect)
            tw.append(g.origin, new_text, font=font, fontsize=size)
            color = _int_to_rgb(g.color)
            if abs(g.angle) < 0.5:
                tw.write_text(page, color=color)
            else:
                tw.write_text(page, color=color, morph=(g.origin, pymupdf.Matrix(g.angle)))
            if out_layout is not None:
                out_layout.update(size=size, parts=[(g, new_text)])
            return (paragraph_mod.join_text(lines), new_text,
                    round(size, 1) != round(g.size, 1))

    # 断行单位从策略取：英文按词断（不许切开 bet|ween），中文按字断。
    policy = policy or layout_policy.DEFAULT_POLICY
    parts, size = paragraph_mod.fit_paragraph(new_text, lines, font, lines[0].size,
                                              break_on_word=policy.break_on_word)

    used = []
    for g, seg in zip(lines, parts):
        if not seg:
            continue
        tw = pymupdf.TextWriter(page.rect)
        tw.append(g.origin, seg, font=font, fontsize=size)
        color = _int_to_rgb(g.color)
        if abs(g.angle) < 0.5:
            tw.write_text(page, color=color)
        else:
            tw.write_text(page, color=color, morph=(g.origin, pymupdf.Matrix(g.angle)))
        used.append((g, seg))

    if out_layout is not None:
        out_layout.update(size=size, parts=used)

    return (paragraph_mod.join_text(lines), new_text,
            round(size, 1) != round(lines[0].size, 1))


def write_groups(page, entries, obstacles=None, plans=None, skipped=None,
                 policy=None):
    """
    把译文写回原位。
    entries: [(TextGroup, 新文字), ...]
    返回 [(原文, 译文, 是否缩字号)，...] 供界面展示

    obstacles  页面上其它文字的位置，折行前要确认上方真放得下第二行
    plans      已经排好版的清单。主流程会先排一遍再决定擦哪些 ——
               擦除不可逆，擦了才发现写不上，原位就是一块空白
    skipped    回填装不下的条目 [(TextGroup, 译文, 原因)]，
               调用方据此把它们记进未译清单，原文留在页面上不动

    字号一致性处理：图纸对字号统一很讲究，同一段落里三行字如果大小不一，
    一眼就能看出是后贴的。所以先算出每条需要多大字号，再把「原始字号相同」
    的标注统一成一个字号，避免译文长短不同导致字号参差。
    """
    # ---- 第一轮：排版（单行 / 折两行 / 写不下）----
    if plans is None:
        if obstacles is None:
            obstacles = text_obstacles(page, [g.rect for g, _ in entries])
        plans = [plan_group(g, text, obstacles, policy,
                            page_rect=page.rect)
                 for g, text in entries if text]

    writeable = []
    for p in plans:
        if p["fits"]:
            writeable.append(p)
        elif skipped is not None:
            skipped.append((p["g"], p["text"], p["why"]))

    # ---- 第二轮：同一段落内的标注统一字号 ----
    # 只按「原始字号」整页统一是错的：标题栏的小字会被技术要求的长行连累一起缩小。
    # 所以再按纵向距离做一次聚类，只在真正相邻（同一段落）的标注之间统一。
    # 折过行的条目不参与：它的字号已经是为了塞进那块地方能用的最大值，
    # 再往下压就白折了。
    by_size = {}
    for item in writeable:
        if item["lines"]:
            continue
        key = round(item["g"].size * 2) / 2      # 按 0.5pt 取整分组
        by_size.setdefault(key, []).append(item)

    clusters = []
    for size_key, items in by_size.items():
        # 旋转文字的方向不同，不参与纵向聚类，各自独立
        for it in (i for i in items if abs(i["g"].angle) >= 0.5):
            clusters.append([it])

        flat = [i for i in items if abs(i["g"].angle) < 0.5]
        # 按 baseline 纵向位置排序，间距超过 4 倍字高即视为另一段
        flat.sort(key=lambda i: (round(i["g"].origin.y, 1), i["g"].origin.x))
        cur, last_y = [], None
        for it in flat:
            y = it["g"].origin.y
            if last_y is not None and (y - last_y) > 4 * size_key:
                clusters.append(cur)
                cur = []
            cur.append(it)
            last_y = y
        if cur:
            clusters.append(cur)

    for items in clusters:
        if len(items) < 2:
            continue
        # 组内最费空间的那条决定统一字号；同时设一个下限，
        # 防止一条超长文字把同类标注整体拖到看不清
        smallest = min(it["size"] for it in items)
        base = max(it["g"].size for it in items)
        unified = max(smallest, base * 0.75)
        for it in items:
            # 不能超过自己实际需要的字号，否则会溢出
            it["size"] = min(it["size"], unified)

    # ---- 第三轮：写回 ----
    report = []
    for it in writeable:
        g, new_text, font, size = it["g"], it["text"], it["font"], it["size"]
        color = _int_to_rgb(g.color)
        lines = it["lines"]
        # 落笔点：斜排压字时 plan_group 会给一个沿尺寸线的后移量，横排永远是 0
        sx, sy = it.get("shift") or (0.0, 0.0)
        org = (pymupdf.Point(g.origin.x + sx, g.origin.y + sy)
               if (sx or sy) else g.origin)

        if lines and len(lines) > 1:
            # 折行写回：最后一行落在原 baseline 上，其余逐行往上叠。
            # 落点必须从原基线往上算，不能从原框顶往下排 ——
            # 往上叠才能保证末行与原文字对齐，折歪的观感最轻。
            gap = size * WRAP_LINE_LEAD
            for k, seg in enumerate(lines):
                base = pymupdf.Point(
                    g.origin.x, g.origin.y - (len(lines) - 1 - k) * gap)
                tw = pymupdf.TextWriter(page.rect)
                tw.append(base, seg, font=font, fontsize=size)
                tw.write_text(page, color=color)
        else:
            tw = pymupdf.TextWriter(page.rect)
            tw.append(org, new_text, font=font, fontsize=size)
            if abs(g.angle) < 0.5:
                tw.write_text(page, color=color)
            else:
                # 任意角度：绕 baseline 起点旋转，保证与原标注同角度
                tw.write_text(page, color=color,
                              morph=(org, pymupdf.Matrix(g.angle)))

        report.append((g.text, new_text, round(size, 1) != round(g.size, 1)))
        # 记下实际占到的范围，交给调用方登记（打回重写时要按它擦、
        # 复核要按它回读）。算不准就留空，调用方退回按原框处理。
        # 斜排可能挪过起点，必须以**实际落笔点**算，否则复核会去原位读，
        # 读到空白判「没写上」，再打回一轮。
        it["ink"] = _ink_rect(font, lines or [new_text], size, org, g.angle)
        it["origin"] = (org.x, org.y)
    return report


# ---------------------------------------------------------------------------
# 单位声明栏改写
# ---------------------------------------------------------------------------
# 图纸标题栏里有一格写着「单位 / 英寸」（英文图是 UNITS / inch）。
# 图面尺寸全部换算成毫米之后，这一格如果继续写英寸，会出大事故：
# 车间看到单位是英寸、数值是 38.10，就会按 38.10 英寸下料，
# 实际要的是 38.10 毫米 —— 差 25.4 倍，比不换算更危险。
# 不换算至少原文还写着英寸符号，看得出是英制；换算了却不改单位，
# 等于给了一个确定的错误读数。
#
# 但只改成「毫米」也不够：看图纸的人核对原件时会对不上数，
# 所以还要注明「原图是英寸、数值已经换算过」。
_UNIT_WORD_RE = {
    # 公制输出时，图上的「单位：英寸」要认出来并改写
    UNIT_METRIC: re.compile(r"(?<![A-Za-z])(inch(?:es)?|英寸|英制|imperial)(?![A-Za-z])",
                            re.I),
    # 英制输出时反过来：认 mm / 毫米 / 公制
    UNIT_IMPERIAL: re.compile(r"(?<![A-Za-z])(mm|毫米|公制|metric|millimet(?:er|re)s?)"
                              r"(?![A-Za-z])", re.I),
}

# 判定「这是单位声明块」的长度上限。
# 声明块就是「英寸」「inch」这种一个词的短格子；
# 正文里的「3 英寸间隙」长度更长且带数字，走正常翻译流程。
UNIT_DECL_MAXLEN = 24


def is_unit_declaration(text, mode=UNIT_METRIC):
    """
    这一块文字是不是单位的声明（而不是某个具体尺寸）。

    三条同时成立才算：长度短、含单位词、不含数字。
    不含数字这条是关键 —— 「9 英尺」是尺寸，「英寸」才是声明。

    单位词按输出模式选：公制模式认 inch/英寸，英制模式认 mm/毫米。
    只认一边的话，反方向输出时这一格根本不会被改写，
    图纸上就会出现「数值是 78.74"、单位栏还写着毫米」的矛盾。
    """
    s = (text or "").strip()
    if not s or len(s) > UNIT_DECL_MAXLEN:
        return False
    if any(ch.isdigit() for ch in s):
        return False
    pat = _UNIT_WORD_RE.get(mode, _UNIT_WORD_RE[UNIT_METRIC])
    return bool(pat.search(s))


# 我们自己写下的说明行（见 write_unit_decl）。
# 认它的唯一用处是「二次处理时整块擦掉」：用户拿我们出过的图纸再跑一遍
# （客户退回、换个语种重出、接着上一版继续改）是很常见的用法，
# 那一行只有 3pt 高，被当成普通文字送去翻译再写回去会塞不下、
# 在图上留下半截字，和新写的说明行叠成两套。
_DECL_NOTE_RE = re.compile(r"(?:已换算|原图(?:英寸|毫米)|converted\s+from)", re.I)


def is_decl_note(text):
    """这一小块是不是我们上一版留下的单位说明行（而不是图纸原本的内容）"""
    s = (text or "").strip()
    if not s or len(s) > UNIT_DECL_MAXLEN:
        return False
    return bool(_DECL_NOTE_RE.search(s))


def write_unit_decl(page, g, src_text, mode=UNIT_METRIC, doc_lang="zh",
                    obstacles=(), out_layout=None):
    """
    改写单位声明格：第一行写新单位，第二行小字注明原单位和已换算。

    为什么分两行：这一格宽度通常只有 20~90pt（BR-01 是 90pt），
    写成一行「毫米（原图英寸，已换算）」会被自动缩到 4pt 以下，打印出来是糊的。
    分两行后主行能保住原字号大小，说明文字用 0.55 倍字号，看得清也不占地方。

    mode 决定写哪一边：公制模式「毫米 / 原图英寸」，英制模式「英寸 / 原图毫米」。
    写反了比不改更糟 —— 车间会照着错的单位下料。

    doc_lang 决定写哪种文字，指**这份产出文件**的语言，不是界面语言。
    中文界面的中国工程师翻一份英文图给国外客户，声明格里写「毫米」，
    收图的人一个字都看不懂；反过来英文界面的用户出中文图也一样。
    非中文的目标语（日/德/法…）一律用英文 —— 这些语言没有词表，
    写中文更看不懂，英文至少是图纸的通用语。

    v1.1.0 起三条硬规矩（都是实测踩出来的）：

      1. **主行不许超出格宽**。原来用 fit_font_size，它有 0.62 的字号下限，
         24pt 宽的格子里写 19 个字符的说明行，缩到底还有 35.9pt 宽 ——
         横向压到隔壁格子上。
      2. **说明行放不下就不写**。宁可只写「mm」少一句注解，也不能把字压到
         隔壁格子；标题栏的格子是紧挨着的，溢出必然盖住别人的字。
      3. **写完要能被复核读回来**。这个函数原来不返回任何位置信息，
         复核完全看不到这一格 —— 擦错了、写空了都没人知道。
         现在把实际写入的两个框交出去，主流程据此登记回读。

    out_layout 传空字典进来会回填 {"main","note","rects"}：
    主行文字、说明行文字（没写就是 None）、这次实际占到的矩形列表。
    """
    if (doc_lang or "zh") == "zh":
        main, note = ("英寸", "原图毫米，已换算") if mode == UNIT_IMPERIAL \
            else ("毫米", "原图英寸，已换算")
    else:
        main, note = ("INCHES", "converted from mm") if mode == UNIT_IMPERIAL \
            else ("mm", "converted from inch")

    font = font_for(main)
    color = _int_to_rgb(g.color)
    box = max(g.rect.width, 0.1)

    # 主行：严格缩到格宽以内，绝不外溢
    size = min(g.size, _fit_to_width(font, main, g.size, box))
    tw = pymupdf.TextWriter(page.rect)
    tw.append(g.origin, main, font=font, fontsize=size)
    tw.write_text(page, color=color)
    rects = []
    ink = _ink_rect(font, [main], size, g.origin, g.angle)
    if ink is not None:
        rects.append(ink)

    # ---- 说明行：三道关都过才写 ----
    note_written = None
    nfont = font_for(note)
    nsize = max(4.5, size * 0.55)
    nsize = _fit_to_width(nfont, note, nsize, box, floor=4.0)
    wide_enough = nfont.text_length(note, fontsize=nsize) <= box + 0.5

    # 第一道：宽度得进得了格子。4pt 是印刷下限，再小等于没写
    if wide_enough and nsize >= 4.0:
        # 第二道：垂直方向得有空位。格高够就写在格内第二行（最稳），
        # 否则只能往格下方借一行 —— 但下方紧挨着别的格子时不许借。
        inside_room = g.rect.height >= size + nsize * 1.15
        if inside_room:
            norg = pymupdf.Point(g.origin.x, g.rect.y1 - nsize * 0.28)
        else:
            norg = pymupdf.Point(g.origin.x, g.rect.y1 + nsize * 0.85)
            # 第三道：下方这一条横带上有没有别人的字
            band = pymupdf.Rect(g.rect.x0, g.rect.y1 - 0.5,
                                g.rect.x1, norg.y + nsize * 0.35)
            if any(_rects_overlap(band, r) for r in obstacles
                   if r is not None and not _same_rect(r, g.rect)):
                norg = None
        if norg is not None:
            tw2 = pymupdf.TextWriter(page.rect)
            tw2.append(norg, note, font=nfont, fontsize=nsize)
            tw2.write_text(page, color=color)
            note_written = note
            nink = _ink_rect(nfont, [note], nsize, norg, 0.0)
            if nink is not None:
                rects.append(nink)

    if out_layout is not None:
        out_layout.update(main=main, note=note_written, rects=rects,
                          width_ok=wide_enough)

    # 清单回执里的括号跟界面语言走：父级登记的是给人看的报表行，
    # 一份英文清单里夹一对全角括号（），排版上很扎眼。
    # 没写上说明行的时候只回执主单位 —— 回执里写着「mm（已换算说明）」
    # 而图上其实没有那行注解，用户对照原图会找不到。
    if note_written:
        pair = (f"{main} ({note})" if i18n.is_en() else f"{main}（{note}）")
    else:
        pair = main
    return (i18n.T("单位声明"), src_text, pair)


# ---------------------------------------------------------------------------
# 换算数据标黄：【标注】版
# ---------------------------------------------------------------------------
# 输出的第二版要在所有被换算过的数值上画荧光笔底。
# 做法上有个坑：draw_rect(overlay=False) 看似「画在文字下面」最理想，
# 实测这份图纸整页铺了一层白色底图，画在最底层的黄块被白底完全盖住，
# 一个字都看不见。所以改成 overlay=True + 半透明填充 ——
# 效果和荧光笔一样：黄底压在字上，字照样黑得清楚，而且文字仍是矢量、
# 可以选中和搜索，不是把页面转成图片。
MARK_FILL = (1.0, 0.92, 0.45)     # 淡黄，(255, 235, 115)
MARK_OPACITY = 0.45

# 数值 与 「数值(–数值) 单位」两种形态，标注和抽取都用这两个
_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")

# 标注版要认的单位，跟着输出单位走：
# 公制模式标 104.78mm / 11.34kg，英制模式标 4-1/8" / 11.34 lb。
# 认错了就会出现「黄块画在数字上、单位却是另一种」的怪图。
#
# 中文单位必须一起认：中文产出的译文里写「100 毫米」很常见，
# 只认 mm/kg 的话这些数一个都标不上 —— 标注版是拿去下料对照的，
# 漏标比标错更危险（看着全绿，实际一半没标）。
_MARK_UNIT_RE = {
    UNIT_METRIC: re.compile(r"(?:mm|kg|毫米|千克|公斤)", re.I),
    UNIT_IMPERIAL: re.compile(r'(?:"|″|”|lb|lbs|英寸|磅)', re.I),
}


def _num_unit_re(mode):
    """「数值 + 目标单位」的匹配式。范围写法的前一个数也要跟着抓"""
    unit = (r'(?:[\"″”]|lbs?|英寸|磅)' if mode == UNIT_IMPERIAL
            else r"(?:mm|kg|毫米|千克|公斤)")
    return re.compile(
        r"\d[\d,]*(?:\.\d+)?(?:\s*[–—~～-]\s*\d[\d,]*(?:\.\d+)?)?\s*" + unit, re.I)


def paint_metric_marks(doc, converted_texts, mode=UNIT_METRIC):
    """
    给所有换算出来的数值画荧光笔底。

    converted_texts: {页码(0基): [该页换算后的译文, ...]}
    返回实际标注的数值个数。

    只标「这一条确实被换算过」的数值：
    原文本来就写目标单位的（公制模式下的 2000mm）不在这个集合里，不会被误标。
    """
    painted = 0
    num_unit = _num_unit_re(mode)
    unit_re = _MARK_UNIT_RE.get(mode, _MARK_UNIT_RE[UNIT_METRIC])
    for page_no, texts in converted_texts.items():
        if page_no >= len(doc):
            continue
        page = doc[page_no]

        # 该页换算产生的所有目标单位数值。
        # 存「纯数字」而不是「数字+单位」：范围写法 0.363–0.454kg 里的
        # 前一个值后面跟的是破折号不是 kg，按整串比对会把它漏掉。
        want = set()
        for t in texts:
            for m in num_unit.finditer(t or ""):
                for n in _NUM_RE.findall(m.group(0)):
                    want.add(n)
        if not want:
            continue

        # 先按「行」判定哪些行里有换算结果。
        #
        # 为什么加这一道：中文写法的单位（100 毫米）会被排版切成两个词，
        # 「100」和「毫米」各是一个词 —— 逐个词找「既含单位又含数值」
        # 一个都匹配不上，整页标不出一处。这是中文产出时标注版的通病：
        # 看着没报错，实际上黄块一个都没画。
        # 行级判定把这两个词重新拼回一句，再落回单词的 bbox 上去标，
        # 位置仍然是准的，观感不变。
        ok_lines = set()
        try:
            for blk in page.get_text("dict").get("blocks", []):
                if blk.get("type") != 0:
                    continue
                bno = blk.get("number")
                for ln in blk.get("lines", []):
                    line_text = "".join(sp.get("text", "")
                                        for sp in ln.get("spans", []))
                    if not unit_re.search(line_text):
                        continue
                    if any(n in want for n in _NUM_RE.findall(line_text)):
                        ok_lines.add((bno, ln.get("number")))
        except Exception:
            ok_lines = set()

        for w in page.get_text("words"):
            token = w[4].strip().rstrip(",.;:，。；：")
            # 只有含目标单位的词才可能是换算结果，
            # 这一条同时挡住了「数量 2」「角度 38」这类纯数字被误标。
            # 中文两词分写的情况走上面的行级门禁，这里放宽。
            on_marked_line = (w[5], w[6]) in ok_lines if len(w) > 6 else False
            if not unit_re.search(token) and not on_marked_line:
                continue
            # R88.90mm / Ø12.70mm / 0.363–0.454kg 这类，只要词里有任意一个
            # 换算出来的数值就整词标黄（和人工用荧光笔划一下的习惯一致）
            if not any(n in want for n in _NUM_RE.findall(token)):
                continue
            r = pymupdf.Rect(w[:4])
            r.x0 -= 1.0
            r.y0 -= 1.2
            r.x1 += 1.0
            r.y1 += 1.2
            page.draw_rect(r, color=None, fill=MARK_FILL,
                           fill_opacity=MARK_OPACITY, overlay=True)
            painted += 1
    return painted


def doc_has_metric(doc, mode=UNIT_METRIC):
    """
    这份文档里到底有没有会在本次设置下被换算的数值。

    为什么要预扫：单位声明栏在不同图纸的页面上都有（多页图纸每页都印标题栏），
    而第 1 页可能一个英制尺寸都没有。逐页决定「这一页要不要改单位声明」
    会因为「翻译到这一页时还不知道后面有没有换算」而出错，
    所以先整篇扫一遍，再统一决定。

    用 convert_units 判断而不是 has_imperial：
    后者把 NPT 1/2" 这类螺纹代号也算成「有英制」，而代号是不换算的，
    那样会出现「单位改成毫米、数值却一个没变」的矛盾文件。
    英制模式同理：判断的是「毫米→英寸会不会真的变」。
    """
    if mode == UNIT_KEEP:
        return False
    for page in doc:
        t = page.get_text() or ""
        if t and convert_units(t, mode) != t:
            return True
    return False


# ---------------------------------------------------------------------------
# 整份文档处理
# ---------------------------------------------------------------------------
def analyze_pdf(path):
    """
    体检：判断这份 PDF 能不能处理。
    矢量图纸能提取到大量文字；扫描件/图片版几乎提取不到，
    提前告诉用户，省得他等半天拿到一份没变化的文件。

    另外单独认一种情况：文字已转成曲线（traced）。
    CAD 导出 PDF 时勾了「文字转曲」，中文被画成矢量路径，
    结果既没有文字层、也没有位图对象，get_image_info() 是空的。
    这类文件在原来那套判据里跟「正常但字很少的图纸」长得一样，
    跑完一条都翻不出来、输出跟原文几乎一致，用户只会认为程序坏了。
    """
    doc = pymupdf.open(path)
    pages = len(doc)
    chars = 0
    images = 0
    paths = 0            # 矢量路径总数：用来区分「转曲的文字」和「真的空白页」
    # 逐页留档。整份累加会互相抵消：一份图纸里只要有一页是位图（附表、
    # 扫描封面、插图），images 就不是 0，整份文件被当成「扫描件」，
    # 另外十页转曲图纸一条都翻不出来 —— 2026-12-08 客户那份 11 页护栏图纸
    # 就是这么废掉的（第 10 页 6 张位图 + 10 个字符，第 1~9、11 页全转曲）。
    per_page_stats = []
    for page in doc:
        pg_chars = len(re.sub(r"\s", "", page.get_text() or ""))
        try:
            pg_images = len(page.get_images())
        except Exception:
            pg_images = 0
        try:
            pg_paths = len(page.get_drawings())
        except Exception:
            pg_paths = 0
        chars += pg_chars
        images += pg_images
        paths += pg_paths
        per_page_stats.append((pg_chars, pg_images, pg_paths))
    doc.close()

    def _is_traced(ch, im, pa):
        """这一页是不是转曲页：几乎没有文字、没有位图、但矢量路径很多。

        三条一起判才算，缺一条就会误伤：正常页有文字，扫描页有位图，
        空白页路径少。路径下限 20 是原来定的，纯图框页打不到。
        """
        return ch < 20 and im == 0 and pa >= 20

    def _is_scan(ch, im):
        """这一页是不是扫描/位图页：几乎没有文字但有位图。"""
        return ch < 20 and im > 0

    traced_pages = [i for i, (ch, im, pa) in enumerate(per_page_stats)
                    if _is_traced(ch, im, pa)]
    scan_pages = [i for i, (ch, im, _pa) in enumerate(per_page_stats)
                  if _is_scan(ch, im)]

    per_page = chars / pages if pages else 0
    # 每页不到 20 个字符、又存在图片，基本可以断定是扫描件
    scan_like = pages > 0 and per_page < 20 and images > 0
    traced = False
    if pages > 0:
        density = paths / pages
        if per_page < 20 and density >= 20:
            # 整份几乎没有可选中文字、矢量路径又密：不管其中夹了几页位图，
            # 主体就是转曲图纸。位图那几页交给常规位图 OCR，见 process_pdf
            # 的 traced_pages 参数。
            traced = True
        else:
            # 文字正常但夹着若干转曲页（说明页、附表常这样导出）：
            # 至少三成页是转曲才拦，一页纯图框的图纸不该被打成转曲。
            need = max(1, int(round(pages * 0.3)))
            traced = len(traced_pages) >= need
    return {"pages": pages, "chars": chars, "images": images,
            "paths": paths, "scan_like": scan_like, "traced": traced,
            "traced_pages": traced_pages, "scan_pages": scan_pages}


# ---------------------------------------------------------------------------
# 复核打回后的定向重译
# ---------------------------------------------------------------------------
# 复核最多跑几轮。3 轮 = 初次复核 + 两次重译后的复审。
# 定 3 而不是「一直重试到全过」：图纸上确实有改不动的东西（印章、水印、
# 局部框窄到放不下一个字），无限重试只会持续烧接口额度而始终不出文件。
_MAX_REVIEW_ROUNDS = 3


def _metric_items(hint_obj):
    """
    把换算账本拆成三组，供复核使用：

      warn    确凿疑点（数值与复算不符、原文数值在译文里找不到）
      soft    可查证但没定论（同一句里数值个数对不上，可能有数值被合并/漏算）
      notice  纯启发式提示（数量不对但配不到具体位置等）

    warn / soft 都要带上页码和原文：复核靠这两样把问题配对到
    「能重写这一条」的登记记录上，配上了才能打回重译。

    soft 这一档是 v1.1.0 加的。以前它和普通提示混在一起「只提示、不处理」，
    结果原文两个尺寸、译文给三个数也能判「复核通过」—— 那已经不是误报问题，
    是把真丢数的文件放过去了。现在给它一次重译机会，但不阻断出图。
    """
    warn, soft, notice, seen = [], [], [], set()
    ledger = getattr(hint_obj, "metric_report", None)
    for item in (getattr(ledger, "issues", None) or []):
        try:
            level, pno, s_txt, o_txt, detail = item
        except (TypeError, ValueError):
            continue
        key = (pno, re.sub(r"\s+", "", s_txt or ""))
        if level == "warn":
            # 同一条被反复校验（每轮重译都会重算）时会重复入账，
            # 只留最后一次 —— 前几次的复算结果已经被后来的覆盖了
            if key in seen:
                warn = [w for w in warn if w["_k"] != key]
            seen.add(key)
            warn.append({"_k": key, "page": pno, "src": s_txt,
                         "text": f"第 {pno or '?'} 页 {s_txt} → {o_txt}：{detail}"})
        elif level == "notice":
            text = f"第 {pno or '?'} 页 {s_txt} → {o_txt}：{detail}"
            if key in seen:
                continue
            seen.add(key)
            soft.append({"page": pno, "src": s_txt, "text": text,
                         "detail": detail})
    for w in warn:
        w.pop("_k", None)
    return warn, soft, notice


def _rewrite_record(doc, rec, new_text, policy=None):
    """
    把一条打回的记录在原位重写一遍，成功返回 True。

    三条写入路径各自沿用原来的函数，不另写一套排版：
    文字层单个标注走 write_groups，整段说明走 write_paragraph，
    位图里的字走 image_text.rewrite_one，单位声明格走 write_unit_decl。

    重写前一律先擦。擦除是幂等的 —— 同一块再擦一次只是把上一版写的
    译文也擦掉，不擦的话新旧两版字会叠在一起，看着比空白更糟。

    **擦的范围要按上一版实际写到的位置**（rec["ink"]），不是原框。
    v1.0.9 只擦原框，而写入是允许溢出的（单行到 1.4 倍框宽、折行第二行往上叠、
    段落最后一行吃下剩余文字），溢出的那一截擦不掉 —— 重写后页面上就留着
    上一版的半截旧词，实测残留过一个 H。
    """
    try:
        page = doc[rec["page"] - 1]
    except (IndexError, TypeError, KeyError):
        return False
    obj = rec.get("obj")
    if obj is None:
        return False

    # 上一版写出去的全部范围：原框 + 实际字形框
    stale = [r for r in (rec.get("rect"),) + tuple(rec.get("ink") or ())
             if r is not None]
    try:
        if rec.get("kind") == "image":
            # 先擦再写。图内这条路以前漏了擦，重写结果直接叠在上一版上：
            # 2026-11-19 实测第 3 页一条标注被写成两遍（8.67pt 三行 + 14.93pt
            # 单行），两版错位叠着，比空白更糟。擦除范围用 stale（原框 +
            # 上一版实际写到的位置），只擦文字、不动线条。
            _erase_rects(page, stale)
            box = image_text.rewrite_one(page, obj, new_text)
            if box is None:
                return False
            # 记下这一版的写框，下一轮重写要按它擦 —— 不更新就会留下残字
            rec["ink"] = [r for r in (rec.get("rect"), box) if r is not None]
            # mark 的 ink 也要跟着换：复核是拿 mark 回读文本的，
            # 留着上一版的位置去读，读到的可能是被擦掉的空白或者上一版的残字，
            # 于是「明明写上了」被判空白块，再打回一轮 —— 斜排那条标注
            # 就是这么被写成两版的（2026-11-19 合成图实测）。
            if rec.get("mark") is not None:
                rec["mark"]["ink"] = list(rec["ink"])
            return True
        if rec.get("kind") == "decl":
            # 声明格没有「翻译」可重做，重写就是按同一套规则再写一遍。
            # 它被打回的唯一原因是「格子里读不到字」，重写一次通常就好了。
            _erase_rects(page, stale)
            write_unit_decl(page, obj, rec.get("src") or "", 
                            rec.get("mode") or UNIT_METRIC,
                            rec.get("doc_lang") or "zh")
            return True
        if rec.get("kind") == "para":
            _erase_rects(page, stale)
            lay = {}
            # 重写也按同一套净空规则：右边有字就不许溢出压上去
            write_paragraph(page, obj, new_text, out_layout=lay, policy=policy,
                            obstacles=text_obstacles(page))
            inks = [r for r in (rec.get("rect"),) if r is not None]
            for g, seg in (lay.get("parts") or []):
                ir = _ink_rect(font_for(seg), [seg],
                               lay.get("size") or g.size, g.origin, g.angle)
                if ir is not None:
                    inks.append(ir)
            rec["ink"] = inks
            if rec.get("mark") is not None:
                rec["mark"]["ink"] = inks
            return True
        # 单条标注：**先算能不能写进去，再决定动不动手**。
        # 顺序反了就是一块白斑 —— 擦完才发现新译文还是塞不下，
        # 而原文字已经没了，页面上什么都不剩。
        # skip 里放的是「马上会被擦掉的东西」：自己那条原文和上一版写的译文。
        # 不排除它们，斜排压字的判定会把上一版当邻居，越挪越远。
        plan = plan_group(obj, new_text, text_obstacles(page, [obj.rect]),
                          policy, skip=[obj.rect] + list(stale),
                          page_rect=page.rect)
        if not plan["fits"]:
            return False
        _erase_rects(page, stale)
        write_groups(page, [(obj, new_text)], plans=[plan])
        # 新的一版占到的范围要写回登记表：下一轮再打回时擦的是这一版，
        # 不是最早那一版 —— 用旧的 ink 擦会漏掉这一版新溢出的部分
        new_ink = [r for r in (obj.rect, plan.get("ink")) if r is not None]
        rec["ink"] = new_ink
        if rec.get("mark") is not None:
            rec["mark"]["ink"] = new_ink
        return True
    except Exception:
        return False


def _payload_rect(payload):
    """
    一处待译内容的覆盖范围。

    单个标注就是个 TextGroup，直接取 rect；整段说明是一组行，取并集 ——
    重译之后复核要拿这个范围去回读「字到底写上了没有」，
    给错了就会把写好的判成空白，或者把邻行的字当成自己的。
    """
    rect = getattr(payload, "rect", None)
    if rect is not None:
        return rect
    try:
        union = pymupdf.Rect(payload[0].rect)
        for ln in payload[1:]:
            union |= ln.rect
        return union
    except Exception:
        return None


def _retry_feedback(rec, issue, round_no):
    """
    给模型的「这条为什么要重做」说明。

    这段话决定了重写有没有意义：只说「再翻一次」，模型给回来的往往还是
    原来那句，第二轮第三轮就纯属空转。所以必须把具体问题说清楚
    （数值对不上、原框太窄写不下、上次直接退了原文），并说明这一轮的约束。
    """
    if issue.kind == "number":
        msg = (f"这一条的数值与原文复算不符：{issue.detail}。"
               f"请按原文重新翻译，数值必须与原文换算结果一致。")
    elif issue.kind == "ai":
        msg = (f"这一条上一次的译文被判为「{issue.detail}」。"
               f"请按原文重新翻译，数字、单位、规格不得改动，也不得漏内容。")
    elif issue.kind == "blank":
        msg = ("这一条上一次的译文没能写进图上的原位置（原框太窄，"
               "或者字号已缩到不可读）。请给出更短的译文，"
               "优先使用标准缩写和符号，不要展开成完整句子。")
    else:
        msg = ("这一条上一次没有译出（返回了原文，或与原文完全相同）。"
               "请务必译成目标语言，数字和单位按原文保留。")
    if round_no >= 2:
        msg += "注意：上一轮按同样要求重译后仍不合格，这次必须换一种表达。"
    return msg


def _drop_metric(owner, page, src):
    """
    把账本里这一条的旧记录清掉。

    为什么必须清：账本只追加不覆盖。一条译文第一次算错、被复核打回、
    重译后算对了 —— 但如果不清旧账，下一轮复核仍然按「第一次算错」报同一处，
    于是再打回一次、再翻一遍，最后报告里还挂着一条早就修好的「数值可疑」。
    实测就是这么空转的：页面已经是正确的 1270.00 mm，报告仍判数值不符。
    """
    ledger = getattr(owner, "metric_report", None)
    if ledger is None:
        return
    drop = getattr(ledger, "drop", None)
    if callable(drop):
        try:
            drop(page, src)
            return
        except Exception:
            pass
    # 账本没实现 drop 时的兜底：按 (页码, 去空白原文) 手工过滤
    try:
        key = (int(page or 0), re.sub(r"\s+", "", src or ""))
        ledger.issues = [it for it in ledger.issues
                         if (it[0] == "fix"
                             or (int(it[1] or 0), re.sub(r"\s+", "", it[2] or "")) != key)]
    except Exception:
        pass


def _retry_batch(doc, targets, retranslate, round_no, marks, policy=None):
    """
    执行一轮定向重译：只重翻被复核打回的那几条，返回真正写成多少条。

    写成后要把「回读校验的期望文本」一起换掉（rec["mark"]["out"]），
    否则下一轮复核还拿着旧译文去页面上找，永远判空白 —— 这是重试
    最容易踩的坑：明明写好了，报告里还是一片空白块。

    v1.1.0 起按页分组调用：账本里记的页码来自 translator.page_no，
    整批混在一起发的话，第 7 页的问题会被记到最后一页上，复核再想配对
    就打回不动。分组之后每页的账目各自对准。
    """
    owner = getattr(retranslate, "__self__", None)
    by_page = {}
    for rec, issue in targets:
        by_page.setdefault(rec.get("page") or 0, []).append((rec, issue))

    written = 0
    for pno, group in by_page.items():
        # 单位声明格没有「翻译」可重做：它写的不是译文，是「毫米 / 原图英寸已换算」
        # 这种固定说明。送进翻译接口只会把它再翻一遍，白白花一次调用，
        # 而且回来的是另一种语言 —— 直接按原样重写一遍即可。
        plain = []
        for rec, _issue in group:
            if rec.get("kind") == "decl":
                if _rewrite_record(doc, rec, rec.get("out") or "", policy):
                    written += 1
                continue
            plain.append((rec, _issue))
        if not plain:
            continue

        if owner is not None and pno:
            try:
                owner.page_no = pno
            except Exception:
                pass
        items = []
        for rec, issue in plain:
            src = rec.get("src") or ""
            items.append((src, rec.get("lang") or detect_lang(src),
                          _retry_feedback(rec, issue, round_no)))
        try:
            outs = retranslate(items)
        except Exception:
            continue
        if not outs:
            continue

        for (rec, _issue), new in zip(plain, outs):
            if not new or not str(new).strip():
                continue
            new = str(new).strip()
            if new == (rec.get("out") or "").strip():
                # 模型给了与上一版一字不差的译文，再重试也是同一句，别浪费轮次
                continue
            if not _rewrite_record(doc, rec, new, policy):
                continue
            rec["out"] = new
            mark = rec.get("mark")
            if mark is not None:
                mark["out"] = new
            else:
                marks.append({"page": rec.get("page"), "rect": rec.get("rect"),
                              "out": new, "src": rec.get("src")})
                rec["mark"] = marks[-1]
            # 这一条已经重算并通过，账本里的旧账必须清掉，
            # 否则下一轮还按上一版报同一处（见 _drop_metric）
            _drop_metric(owner, rec.get("page"), rec.get("src"))
            written += 1
    return written


def _prune_untranslated(stat, fixes):
    """
    重译写成之后，把对应条目从未译清单里划掉。

    不划掉的话，下一轮复核还按「这条没译出来」报残留，
    于是又被打回一次、又翻一遍 —— 白烧两轮额度才收敛。

    **必须按「同一处全部写成」才算划掉**。v1.0.9 是按 (页码, 原文) 划的，
    而一页上完全可能有两处一模一样的文字（两个 DOOR PANEL）：一处框宽写成了、
    另一处框窄没写成，结果写成那处的记录把没写成那处的未译条目一起划掉了 ——
    清单里写「全部译出」，图上还留着一处英文原文，复核也查不出来
    （目标中文时不做文字层残留扫描）。
    """
    groups = {}
    for rec in fixes:
        key = review_mod.fix_key(rec.get("page"), rec.get("src"))
        groups.setdefault(key, []).append(rec)
    done = {k for k, recs in groups.items()
            if recs and all(r.get("out") for r in recs)}
    if not done:
        return
    stat["untranslated"] = [
        (p, t) for (p, t) in stat.get("untranslated", [])
        if review_mod.fix_key(p, t) not in done]


def _review_with_retries(doc, marks, stat, fixes, hint_obj, dst_hint,
                         progress=None, policy=None):
    """
    复核 → 不过就打回重译 → 再复核，直到通过、改不动、或轮次用尽。

    返回 (review, unresolved)。unresolved 为真表示「还有没解决的问题」，
    **但不再是「不许出文件」的意思**：v1.0.9 起一律照常出图，
    这些位置写进未译清单交给用户核对。理由见 process_pdf 里复核那段。

    这里体现的是 v1.0.8 引入的流程：检测 → 翻译 → 复核 →（有错）定向重译
    → 复核 → 出图。复核是流程中间的一环，不是最后一次投票。
    """
    # 登记表：{（页码, 去空白原文）: [记录]}。复核就是靠它判断
    # 「这条问题有没有可擦写的框」，有框才谈得上打回重写。
    fixmap = {}
    for rec in fixes:
        if not rec.get("page"):
            continue
        # 纯尺寸标注是本地换算出来的，没有「翻译」可重做。
        # 数值复算不符说明换算规则本身有问题，重试只会得到同一个数，
        # 所以不入表 —— 这类问题直接进阻断，让人对照原图核。
        if rec.get("kind") == "size":
            continue
        fixmap.setdefault(review_mod.fix_key(rec["page"], rec.get("src")),
                          []).append(rec)

    retranslate = getattr(hint_obj, "retranslate", None)
    history, retried, round_no, rep = [], 0, 0, None

    while True:
        round_no += 1
        warn_items, soft_items, notice_items = _metric_items(hint_obj)
        rep = review_mod.review_document(
            doc, marks, dst_hint or i18n.get_lang(),
            untranslated=stat.get("untranslated"),
            metric_issues=warn_items,
            metric_notes=soft_items,
            translator=hint_obj, fixmap=fixmap,
            round_no=round_no, retried=retried)

        targets = rep.retry_targets()
        # 「通过」的判据从「没有硬错误」改成「没有硬错误、也没有可重译的存疑」。
        # 只按前者的话，soft（数值个数对不上）会当场放行 —— 那正是
        # 「原文两个尺寸、译文三个数也判通过」的老毛病。
        if not rep.blocking and not targets:
            history.append(f"第 {round_no} 轮：通过")
            break
        if not rep.blocking:
            history.append(f"第 {round_no} 轮：{len(rep.soft)} 处数值待核"
                           f"，可重译 {len(targets)} 处")
        else:
            history.append(f"第 {round_no} 轮：{len(rep.issues)} 处问题"
                           + (f"，可重译 {len(targets)} 处" if targets
                              else "，无法自动修复"))

        # 三条停手条件，缺一条就会无限循环烧额度
        if not targets:
            break                      # 剩下的全是改不动的（印章水印 / 整页无译文）
        if round_no >= _MAX_REVIEW_ROUNDS:
            history[-1] += "（已达轮次上限）"
            break                      # 轮次用尽
        if retranslate is None:
            history[-1] += "（翻译器不支持定向重译）"
            break

        got = _retry_batch(doc, targets, retranslate, round_no, marks,
                           policy=policy)
        history[-1] += f"，写成 {got} 处"
        if progress:
            # 复核这段不推进页码进度条，但必须把消息吐出去 ——
            # 一次重译要调模型，界面静默几十秒会让人以为卡死了
            progress(0, 0, f"第 {round_no} 轮复核打回 {len(targets)} 处，"
                           f"重译写成 {got} 处")
        if got == 0:
            break                      # 一条都没写成，再来一轮还是这样
        retried += got
        _prune_untranslated(stat, fixes)

    rep.history = history
    rep.round = round_no
    rep.retried = retried

    # 收尾判：还有「可修却没修好」或「本身就不是翻译问题」的，记一笔。
    # 注意这不再是「拦下」—— 调用方照样落盘，只是要把这些位置写明。
    # 只剩印章水印那批（tolerable）时这里为假：那类技术上没法原位替换，
    # 界面走「复核通过 + 另行列出无法定位的残留」那条路，不必再喊一遍。
    unresolved = rep.blocking
    stat["tolerated"] = [it.line().strip() for it in rep.tolerable]
    return rep, unresolved


def process_pdf(src_path, dst_path, translate_fn, progress=None,
                render_preview=True, translate_batch=None, scan_images=True,
                stats_out=None, annotate_path=None, unit_mode=UNIT_METRIC,
                ocr_full_pages=False, traced_pages=None, verify=True,
                dst_lang=None, reviewer=None, detect_outlined=True,
                doc_type=DOC_DRAWING, policy=None, src_lang=None):
    """
    处理整份 PDF。
    translate_fn(text, lang) -> str      逐条翻译（兼容旧用法）
    translate_batch(items) -> list       批量翻译，items=[(text,lang)]。
                                         传了它就走批量并发，速度快十倍以上。
    scan_images                          是否用 OCR 处理位图里的文字
                                         （3D 渲染图上的零件标注等，需要装 OCR 库）
    progress(done, total, msg)           进度回调
    stats_out                            传入一个字典，回填覆盖率统计：
                                         targets / translated / untranslated(清单)
                                         有了它才能对用户如实交代「有没有全部译完」
    annotate_path                        传了就在出完译文版之后，再出一份带荧光笔标注的版本，
                                         把所有换算过的数值标黄。
                                         两版内容完全一样，区别只在标注。
    unit_mode                            输出单位：metric / imperial / keep。
                                         它决定了「什么算需要换算」「单位声明改成哪边」
                                         「标注版标哪些数」三件事，必须一路传到底，
                                         任何一处按公制写死都会造出自相矛盾的文件。
                                         单位声明格用哪种文字不在这里传 ——
                                         按 translate_fn 的目标语言定，见 write_unit_decl。
    ocr_full_pages                       把每页整页当位图做 OCR。
                                         给「文字已转曲」的 PDF 用：这类文件
                                         既没有文字层也没有位图对象，常规 OCR
                                         一个区域都找不到，只能整页渲染后识别。
                                         代价是慢（每页数秒）且覆盖原字时可能
                                         压到穿过的线框，属于有损方案。
    traced_pages                         哪几页是转曲页（0 起算，analyze_pdf 给）。
                                         传了它，整页 OCR 只对这些页生效 ——
                                         一份图纸里夹着扫描页/位图页时，那些页
                                         仍走常规位图 OCR，不会被整页 OCR 重涂一遍。
                                         不传（None）时按 ocr_full_pages 全页生效，
                                         兼容老调用方。
    verify                               落盘前整份复核（core/review.py），
                                         不过关就打回定向重译，重译后复审。
                                         最多 _MAX_REVIEW_ROUNDS 轮。
                                         三轮回仍不过**照样出文件**，遗留问题
                                         回填到 stats_out["review"]，
                                         stats_out["review_unresolved"] 置真，
                                         由界面逐条写进未译清单。
                                         定这个规矩的理由：图纸上总有改不动的
                                         东西（一格 8pt 宽的版本号、印章里的
                                         汉字），「不过就不给」只会让人反复
                                         重跑却永远拿不到文件。文件够不够用
                                         该由拿着图纸的人判断。
    dst_lang                             产出的目标语言，复核判「残留」要用。
                                         不传就从 reviewer / 批量方法的绑定实例上猜，
                                         猜不到会退回界面语言 —— 那会让残留检查
                                         整个失效（界面是中文、产出是英文时，
                                         页面上所有汉字都不会被判成残留）。
                                         所以调用方**应当显式传**。
    src_lang                             源语言，只用来取排版策略（中译英和
                                         英译中的版面打法不一样）。可能是 "auto"，
                                         认不出来就按默认策略排 —— 默认值等于
                                         改动前的行为，不会因为缺这个参数变差。
    policy                               显式指定排版策略（core/layout_policy.py），
                                         传了就不再按方向推。主要给测试用：
                                         同一份输入换两套策略，验证参数真被读取。
    reviewer                             翻译器实例，语义抽查要用。同 dst_lang，
                                         显式传最稳，别指望从 translate_batch 上反推。
    detect_outlined                      逐页查一遍「转曲文字」：导出时被转成
                                         矢量轮廓的字，图上看得见、文字层里没有，
                                         常规流程够不着。
                                         能对上术语表的就地改成中文，回填
                                         stats_out["outlined_fixed"]；对不上、
                                         或框里压着尺寸线的保持原样，回填
                                         stats_out["outlined"] 给未译清单如实交代。
                                         整页 OCR 模式下自动跳过（那种模式本来就把
                                         轮廓字一起处理了）。
    doc_type                             文档类型 drawing / general。它决定图片层
                                         OCR 用的术语库（通用文档模式只采信锁定词），
                                         也决定要不要做长度统一（见 unify_length 的
                                         调用点）。默认 drawing —— 老调用方不传时
                                         行为与改造前一致。
    """
    # 图片层的术语库按文档类型取，与翻译主链路同源
    image_text.set_doc_type(doc_type)
    doc = pymupdf.open(src_path)
    total = len(doc)
    all_report = []
    stat = {"targets": 0, "translated": 0, "untranslated": [], "image_texts": 0,
            "paragraphs": 0, "unit_decl_fixed": 0, "unit_decl_nonote": 0,
            "metric_marks": 0,
            # 转曲文字（导出时被转成矢量轮廓）：文字层里没有，常规流程够不着。
            # outlined_fixed 是已经就地改成中文的条数；
            # outlined 是改不动、仍是原文的（对不上术语表、或框里压着线条）。
            "outlined": [], "outlined_fixed": 0,
            # 字号被压到下限仍照写的条目 [(页, 原文, 译文)]。
            # 定制版「必须翻、不许保留原文」，所以这几处照样写；
            # 但写出来小到看不见，得在未译清单里点名，不能当成功。
            "small_text": []}
    # 写入记录 [{page, rect, out, src}]，供输出前的复核回读校验。
    # 擦除是不可逆的，只有写完再读回来才能证明「这里没有被擦成空白」。
    marks = []
    # 复核打回后能重写这一条的登记记录（v1.0.8）。
    # 每写一处就记一条：哪一页、什么类型的写入、原位对象、原文、这次写的译文。
    # 复核发现某处不对时，靠它把问题配回具体位置，才能定向重译而不是整份重跑。
    fixes = []

    # 整篇先扫一遍有没有会换算的量。
    # 有才改单位声明栏 —— 没有换算却把「英寸」改成「毫米」，
    # 等于把一份英制图纸谎称成公制，比不改更糟。
    need_metric = doc_has_metric(doc, unit_mode)

    # 单位声明格写哪种文字（见 write_unit_decl）：跟**产出文件**的语种走，
    # 不是跟界面语言走。语种只有翻译器知道（目标语言下拉），从它身上读。
    # 两个入口都要看：调用方可能只传 translate_batch（走批量并发时是常态），
    # 那时 translate_fn 是 None，语种得从批量接口的绑定对象上取
    # （translate_many 是 Translator 的绑定方法，__self__ 就是那个实例）。
    # 都取不到就退回界面语言 —— 自检里就是这种情况，和改造前的行为一致。
    hint_obj = reviewer if reviewer is not None else (
        translate_fn if translate_fn is not None else
        getattr(translate_batch, "__self__", None))
    dst_hint = dst_lang or getattr(hint_obj, "dst_lang", "") or ""
    if dst_hint == "auto":
        # 目标选「自动」＝翻成系统语言，跟 Translator._resolve 用同一口径，
        # 否则会出现「文字翻了、单位声明格还写着另一种语言」的错位
        dst_hint = i18n.auto_target()
    # 非中文产出（含日/德/法这些没有词表的目标语）一律写英文声明：
    # 收图的人看不懂中文，英文至少是图纸通用语
    doc_lang = "zh" if dst_hint == "zh" else ("en" if dst_hint else i18n.get_lang())

    # 排版策略按语言方向取：中译英和英译中的版面冲突是反的（译文变长 vs 变短），
    # 该不该借右侧空白、保底字号下限多少，两个方向不该共用一套。
    # 目前策略表里 DIRECTIONAL_ENABLED=False，两个方向拿到同一套默认值，
    # 所以这行不改变任何输出；开关打开后才按方向分化。
    # src_lang 可能是 "auto"（源语言由翻译层逐条判断）或 None，认不出来就退回默认。
    policy = policy or layout_policy.policy_for(src_lang, dst_hint or doc_lang)

    # 换算产生的译文按页留档，最后用来画荧光笔标注
    converted_texts = {}

    for page_no in range(total):
        page = doc[page_no]
        # 这一页要不要整页当位图 OCR。
        # 给了 traced_pages 就只打那几页：一份图纸里混着扫描页时，扫描页
        # 本身有位图、走常规位图 OCR 更干净，整页重涂反而把图框线一起盖掉。
        page_full_ocr = bool(ocr_full_pages) and (
            traced_pages is None or page_no in traced_pages)
        # 告诉翻译器当前在第几页。翻译器只在出口校验计量数据时用它记页码，
        # 好让「数据校验清单」能指到具体页，用户改图时不用满文件搜。
        # 用 try 包住：translate_fn 也可能是个普通函数（老用法），没有这个属性。
        try:
            translate_fn.page_no = page_no + 1
        except Exception:
            pass
        groups = extract_groups(page, page_no)

        # ---- 段落重组 ----
        # 把被 PDF 折成多行的同一段说明合成一句再翻译，
        # 否则中文会断在句子中间（「…6英尺」/「面板。」），这是机翻腔的最大来源。
        # 旋转文字（竖排标注）不参与段落合并，避免按宽度断行时算错方向。
        horizontal = [g for g in groups if abs(g.angle) < 0.5]
        rotated = [g for g in groups if abs(g.angle) >= 0.5]
        paras, singles = paragraph_mod.build_paragraphs(horizontal)
        singles.extend(rotated)

        units = []      # (kind, payload, 原文, lang)
        for p in paras:
            txt = paragraph_mod.join_text(p)
            lg = detect_lang(txt)
            if is_identifier(txt):
                continue
            if lg in ("zh", "en") or needs_convert(txt, unit_mode):
                units.append(("para", p, txt, lg if lg != "none" else "en"))
        for g in singles:
            t = g.text.strip()
            if not t or is_identifier(t):
                continue
            # 纯尺寸标注（76-1/2"、108"、1-1/2"）里没有一个字母，
            # detect_lang 判成 none，原来会直接跳过 ——
            # 而这是图纸上最常见的一种标注：尺寸线上只有数字和单位符号。
            # 结果就是正文里的单位都换算了，偏偏尺寸线上一个都没动。
            # 标成 size 单独走：这类没有文字可译，只有数值要算。
            if g.lang == "none" and needs_convert(t, unit_mode):
                units.append(("size", g, t, "en"))
            elif g.lang in ("zh", "en"):
                units.append(("single", g, t, g.lang))
            elif is_unit_declaration(t, unit_mode):
                # 单位声明格里的写法可能短到认不出语种（`mm`、`MM`、`IN`）。
                # detect_lang 判 none，又没有任何数字可换算，原先在上一行就被
                # 直接丢掉 —— 英制输出时单位栏从头到尾没人碰，图上数值是英寸、
                # 单位栏还写着 mm，车间按毫米读。
                # 只兜这一种：认成单位声明才收，别的 none 条目照旧跳过。
                units.append(("single", g, t, "en"))

        stat["targets"] += len(units)
        stat["paragraphs"] += len(paras)

        if progress:
            extra = f"（含 {len(paras)} 段整段说明）" if paras else ""
            progress(page_no, total,
                     f"第 {page_no + 1}/{total} 页：发现 {len(units)} 处标注{extra}")

        # ---------- 文字层：提取出来的矢量文字 ----------
        if units:
            # 纯尺寸标注（76-1/2"、4-1/8"）不送翻译通道。
            # 这类文本里没有一个可译的词，送去只会白花 token：
            # 模型多半原样返回 76-1/2" 或改写成 76.5"，两种结果都会被
            # 自己的质检判成不合格（「与原文相同」或「中英混杂」），
            # 一整批因此全军覆没，界面还报「AI 接口调用失败」——
            # 实测就是这么误报的。数值一律本地算，不询价。
            todo = [(u[2], u[3]) for u in units if u[0] != "size"]
            got = []
            if todo:
                if translate_batch:
                    if progress:
                        progress(page_no, total,
                                 f"第 {page_no + 1}/{total} 页：翻译 {len(todo)} 条…")
                    got = translate_batch(todo)
                else:
                    for text, lang in todo:
                        try:
                            got.append(translate_fn(text, lang))
                        except Exception:
                            got.append(text)
            # 把本地算好的尺寸结果按原顺序插回去，保证和 units 一一对应
            new_texts = []
            it = iter(got)
            for u in units:
                new_texts.append(next(it) if u[0] != "size" else u[2])

            para_entries, single_entries, decl_entries, stale_entries = [], [], [], []
            for (kind, payload, text, lang), new_text in zip(units, new_texts):
                if not text:
                    continue

                # 纯尺寸标注不采信翻译通道的结果。
                # 这类文本里没有一个可译的词，模型要么原样返回、要么把
                # 76-1/2" 改写成 76.5" 或 6 英尺 4 英寸 —— 一旦改写，
                # 后面基于符号的正则换算就认不出来了。数值一律用自己算的。
                if kind == "size":
                    # 尺寸标注不送翻译，但同样要统一到 mm —— 客户的
                    # 「1.118×3.05米」如果不走翻译通道，就没人替它改了。
                    #
                    # 通用文档模式不做这一步：那是图纸才有的需要（尺寸链上
                    # 单位和写法要齐）。文档里的「2.79 米」译成英文该是
                    # 2.79 m，改成 2790mm 是把读者的算术强加给读者。
                    new_text = convert_units(text, unit_mode)
                    if doc_type != DOC_GENERAL:
                        new_text = typography.unify_length(new_text)

                # 上一版自己写下的说明行（「原图英寸，已换算」/
                # 「converted from inch」）：整块擦掉，不重写。
                # 用户拿我们出过的图再处理一次（客户退回、改语种重出）很常见，
                # 那时说明行会被当成普通文字送去翻译 —— 它只有 3pt 高，
                # 写回去塞不下几个字，图上就留下半截「换算」，
                # 和新写的说明行叠在一起，等于两套说明互相打架。
                # 新说明由 write_unit_decl 紧跟着主行重新写，不会漏。
                if need_metric and kind in ("single", "size") and \
                        is_decl_note(text):
                    stale_entries.append(payload)
                    continue

                # 单位声明格先拦下来：它不是尺寸，不能参与换算，
                # 也不能当普通文字翻（翻成「英寸」就等于没处理）。
                #
                # 这两条判断必须排在下面「内容没变就跳过」之前。
                # 声明格就是 `mm`、`inch`、`英寸` 这种一个单位词的短格子，
                # 正是 `needs_translation` 判成「无需处理」的那一类：
                # 只要它没被翻译通道改写（同语种输出、或本来就没什么可翻），
                # 就会在下面被静默跳过，单位声明永远轮不到改写 ——
                # 于是「数值换成 78.74"、单位栏还写着 mm」这种自相矛盾的图
                # 就产出去了。自检里「英制输出的单位声明已改写」长期红的就是这条。
                if need_metric and kind in ("single", "size") and \
                        is_unit_declaration(text, unit_mode):
                    decl_entries.append((payload, text))
                    continue

                # 内容和原文一样（只差数字尾零、空格这些写法）就什么都别做。
                #
                # 原来这里只判 `new_text != text`，于是「25mm → 25.00mm」这种
                # 纯粹由后处理补出来的差异也被当成译文：原字被擦掉、用我们的
                # 字体重写一遍。上游一旦把符号弄错（OCR 把 ø 认成 @、
                # PDF 字体缺 ToUnicode 把 ⌀ 抽成 ·），错字就印到图上了 ——
                # 客户报的 ø12mm 变 @12.00mm 正是这条路。
                #
                # 只有「原文里既无汉字也无拉丁字母」才静默跳过（纯尺寸、纯代号，
                # 本来就不需要处理）。别的条目内容没变就是没翻出来，要照常记漏译，
                # 不能在这里把真实的失败悄悄吃掉。
                if typography.same_content(new_text, text) and \
                        not typography.needs_translation(text):
                    continue

                # 记下「这一条确实换算过」的最终译文，供【标注】版标黄。
                # 三个条件都要满足：原文含可换算的量、有译文、译文里真的有目标单位。
                # 螺纹代号（NPT 1/2"）原文含英寸但不换算，不会被记进来。
                if (new_text and convert_units(text, unit_mode) != text
                        and _num_unit_re(unit_mode).search(new_text)):
                    converted_texts.setdefault(page_no, []).append(new_text)

                # 译文必须非空且确实变了，否则不处理，防止把原文搞丢
                if new_text and new_text.strip() and new_text.strip() != text:
                    if kind == "para":
                        para_entries.append((payload, new_text.strip(), text, lang))
                    else:
                        # 单个标注带上 kind：size 是本地换算出来的纯尺寸，
                        # 后面登记重译时要把它排除掉（见下方写入循环）
                        single_entries.append((payload, new_text.strip(),
                                               text, lang, kind))
                else:
                    # 没翻出来的记进清单，最后如实告诉用户漏了哪些
                    stat["untranslated"].append((page_no + 1, text))
                    # 这类正是复核会判「原文未处理」的对象。原文还在页面上、
                    # 框也还在手上，所以照样登记：重译拿到新译文后能直接写进去。
                    if kind != "size":
                        fixes.append({"page": page_no + 1, "kind": kind,
                                      "obj": payload, "src": text,
                                      "rect": _payload_rect(payload),
                                      "out": None, "lang": lang, "mark": None})

            # ---- 写入前排版：装不下的那几条不擦、保留原文 ----
            # 擦除不可逆。先把「这两行到底塞不塞得进去」算清楚，再决定擦不擦：
            # 擦了才发现塞不下，原位就留一块空白，比「这里没翻译」糟得多 ——
            # 空白要等客户翻到那一页才发现，保留原文至少字还在。   
            single_plans = []
            obst = []
            if single_entries or decl_entries:
                # 障碍要在**擦除之前**取：擦完页面上的原文字就没了，
                # 判断「说明行下方有没有别人的字」得看擦之前的样子
                obst = text_obstacles(
                    page, [g.rect for g, _t, _s, _l, _k in single_entries])
            if single_entries:
                for g, txt, src, lang, k in single_entries:
                    p = plan_group(g, txt, obst, policy,
                                   page_rect=page.rect)
                    if not p["fits"]:
                        stat["untranslated"].append((page_no + 1, src))
                        # 框太窄恰恰是最该重译的理由：让模型给个更短的译法，
                        # 下一轮也许就塞得进去了。所以照样登记，别一上来就放弃。
                        if k != "size":
                            fixes.append({"page": page_no + 1, "kind": "single",
                                          "obj": g, "src": src, "rect": g.rect,
                                          "out": None, "lang": lang, "mark": None})
                        if progress:
                            progress(page_no + 1, total,
                                     f"第 {page_no + 1}/{total} 页："
                                     f"{src[:14]} 框太窄，保留原文")
                        continue
                    p["src"], p["lang"], p["kind"] = src, lang, k
                    single_plans.append(p)

            if para_entries or single_plans or decl_entries or stale_entries:
                # 先擦后写，顺序不能反
                to_erase = []
                for p, _t, _s, _l in para_entries:
                    to_erase.extend(p)
                for it in single_plans:
                    to_erase.append(it["g"])
                for g, _ in decl_entries:
                    to_erase.append(g)
                to_erase.extend(stale_entries)
                erase_text(page, to_erase)

                # 障碍只算一次：本页该擦的原字已经擦掉了，还留在页面上的
                # 都是不翻译的（型号、纯数字、编号），正是绝不能被压住的东西。
                # 逐段重扫一遍 get_text 会让整份文件的耗时从 85s 涨到 222s
                # （2026-11-29 实测），所以这里算一次，写完再把新字的位置补进去。
                para_obs = text_obstacles(page) if para_entries else []
                for p, txt, src, lang in para_entries:
                    lay = {}
                    all_report.append((page_no + 1,) +
                                      write_paragraph(page, p, txt, out_layout=lay,
                                                      policy=policy,
                                                      obstacles=para_obs))
                    stat["translated"] += 1
                    # 整段占的是一组行，取并集当作回读区域
                    pr = pymupdf.Rect(p[0].rect)
                    for ln in p[1:]:
                        pr |= ln.rect
                    # 段落最后一行会吃下全部剩余文字，可能比原来那行宽出一截。
                    # 回读和日后重写的擦除都要按**实际写到**的范围来，
                    # 只按原框会漏掉溢出的那一截（重写时新旧叠字、回读判空白）。
                    inks = [pr]
                    for g, seg in (lay.get("parts") or []):
                        ir = _ink_rect(font_for(seg), [seg],
                                       lay.get("size") or g.size,
                                       g.origin, g.angle)
                        if ir is not None:
                            inks.append(ir)
                        # 这一版新写出去的字也是障碍：后面的段不能压上来
                        para_obs.append(ir if ir is not None else g.rect)
                    mark = {"page": page_no + 1, "rect": pr, "ink": inks,
                            "out": txt, "src": src}
                    marks.append(mark)
                    fixes.append({"page": page_no + 1, "kind": "para", "obj": p,
                                  "src": src, "rect": pr, "out": txt,
                                  "lang": lang, "mark": mark, "ink": inks})

                if single_plans:
                    # 排版结果直接传进去：这一步刚算过，重算一遍既慢，
                    # 又可能因为页面已经擦过而算出不同的可用空间
                    page_report = write_groups(
                        page, [(it["g"], it["text"]) for it in single_plans],
                        plans=single_plans, policy=policy)
                    all_report.extend((page_no + 1,) + r for r in page_report)
                    stat["translated"] += len(page_report)
                    for it in single_plans:
                        g, txt, src = it["g"], it["text"], it["src"]
                        # 实际占到哪儿：原框 + 这一版写出去的字形范围。
                        # write_groups 已经把 ink 算在 plan 上了（它知道最终字号）
                        inks = [r for r in (g.rect, it.get("ink")) if r is not None]
                        mark = {"page": page_no + 1, "rect": g.rect, "ink": inks,
                                "out": txt, "src": src}
                        marks.append(mark)
                        # 纯尺寸标注不登记重译：那条译文是本地按原文换算出来的，
                        # 复算不符说明换算规则本身有问题，重翻只会得到同一个数。
                        if it["kind"] == "size":
                            continue
                        fixes.append({"page": page_no + 1, "kind": "single",
                                      "obj": g, "src": src, "rect": g.rect,
                                      "out": txt, "lang": it["lang"], "mark": mark,
                                      "ink": inks, "size": it.get("size"),
                                      "lines": it.get("lines")})

                for g, src in decl_entries:
                    lay = {}
                    all_report.append((page_no + 1,) + write_unit_decl(
                        page, g, src, unit_mode, doc_lang,
                        obstacles=obst, out_layout=lay))
                    stat["unit_decl_fixed"] += 1
                    if not lay.get("note"):
                        # 格子太窄，说明行放不进去 —— 只写了单位本身。
                        # 要单独计数：界面那句「并注明原图英寸已换算」
                        # 对这种格子是不成立的，得如实说少写了注
                        stat["unit_decl_nonote"] += 1
                    # 声明格也要登记：不登记的话复核根本看不见这一格，
                    # 写空了、被后面的操作擦掉了都没人知道（v1.0.9 就是这样）
                    rects = lay.get("rects") or [g.rect]
                    mark = {"page": page_no + 1, "rect": g.rect, "ink": rects,
                            "out": lay.get("main") or "", "src": src}
                    marks.append(mark)
                    fixes.append({"page": page_no + 1, "kind": "decl", "obj": g,
                                  "src": src, "rect": g.rect,
                                  "out": lay.get("main"), "lang": "none",
                                  "mark": mark, "ink": rects,
                                  "mode": unit_mode, "doc_lang": doc_lang})

                if progress:
                    total_w = len(para_entries) + len(single_plans) + len(decl_entries)
                    progress(page_no + 1, total,
                             f"第 {page_no + 1}/{total} 页：写入 {total_w} 处译文")

        # ---------- 位图层：烤进图片里的文字，只能靠 OCR ----------
        if scan_images:
            used = [g.rect for g in groups]
            img_misses = []
            n_rep, n_mark, n_fix = len(all_report), len(marks), len(fixes)
            n_img = image_text.process_page_images(
                page, translate_fn, used, all_report, translate_batch,
                untranslated=img_misses, force_full=page_full_ocr,
                write_marks=marks, fixes=fixes)
            # 图片层不知道自己处理的是第几页，这里统一补页码
            for i in range(n_rep, len(all_report)):
                if all_report[i][0] is None:
                    all_report[i] = (page_no + 1,) + all_report[i][1:]
                # 第四项 True = 字号被压到下限。只登记，不拦出图。
                # 通用版不登记：2026-12-08 定「通用版不参与本次修改」，
                # 它的报告内容保持原样。
                if all_report[i][3] and edition.strict_layout():
                    stat["small_text"].append(
                        (all_report[i][0], all_report[i][1], all_report[i][2]))
            for i in range(n_mark, len(marks)):
                if marks[i].get("page") is None:
                    marks[i]["page"] = page_no + 1
            for i in range(n_fix, len(fixes)):
                rec = fixes[i]
                if rec.get("page") is None:
                    rec["page"] = page_no + 1
                # 登记记录和回读记录是同一处的两个视角，页码要一起补
                if rec.get("mark") is not None and rec["mark"].get("page") is None:
                    rec["mark"]["page"] = page_no + 1
            if n_img:
                stat["image_texts"] += n_img
                if progress:
                    progress(page_no + 1, total,
                             f"第 {page_no + 1}/{total} 页：替换图内标注 {n_img} 处")
            for item in img_misses:
                stat["untranslated"].append((page_no + 1, item[1]))

        # ---------- 转曲文字：图上看得见、文字层里却没有 ----------
        # 先改写，改不动的照实交代。
        # 能改的只限「对得上术语表」的那几处：OCR 读空心字会认错字母，
        # 直接交给模型翻会把错字当真词照译，图上被写进另一个词比留英文更难发现。
        # 对不上、或填充框里压着尺寸线的，一律不动，记进未译清单。
        #
        # 整页 OCR 模式不用查：那种模式本来就把整页当位图识别，
        # 轮廓字会被当成普通图内文字一并处理掉。
        #
        # **只在产出中文时做**。这条路径写出来的一律是中文（术语表只有
        # 英→中，见 image_text.lookup_outline_term），方向是英文产出时
        # 它会往英文页面上刷中文：客户实测「中文译成英文」的成品里，
        # 页眉那行 RFQ 被改写成「RFQ-DES围栏底座重量18.14kg（修订C）」，
        # 就压在英文译文上面。目标语不是中文时，图上原有的英文本来就是
        # 对的，没有可改的东西。
        if detect_outlined and not page_full_ocr and doc_lang == "zh":
            done = 0
            left = []
            try:
                done, left = image_text.rewrite_outlined(page)
            except Exception:
                # 改写这条路出任何问题都退回纯检测：至少把「图上还有原文」说出来。
                # 绝不能因为改写失败就什么都不报 —— 那正是 1.1.0 的老毛病。
                left, done = [], 0
                try:
                    left = image_text.scan_outlined_text(page)
                except Exception:
                    left = []
            if done:
                stat["outlined_fixed"] += done
                if progress:
                    progress(page_no + 1, total,
                             f"第 {page_no + 1}/{total} 页：把 {done} 处"
                             f"曲线文字改成了中文")
            if left:
                # 只记进 outlined 这一本账。
                # 不能同时塞进 untranslated：那本账会被复核当成「页面上残留原文」
                # 逐条报警并触发重译，而这批字本来就在文字层外，重译一万次也改不动。
                # 两本账一起记的后果是未译条数翻倍、日志里同一处报两遍。
                stat["outlined"].extend((page_no + 1, text) for _box, text in left)
                if progress:
                    progress(page_no + 1, total,
                             f"第 {page_no + 1}/{total} 页：另有 {len(left)} 处"
                             f"文字是曲线（转曲），改不动")

    # ---------- 输出前复核（含打回重译） ----------
    # 位置在落盘之前：复核要回读页面、拿改完还没存的那份去查才有意义。
    #
    # v1.0.9 起改了处置方式：**复核再差也出图**。
    # v1.0.7/1.0.8 是「不过就不出文件」，实际用下来问题很大 ——
    # 图纸上总有改不动的东西（一格 8pt 宽的版本号、印章里的汉字），
    # 于是用户反复重跑，每次都拿到一句「处理上述问题后重跑」，
    # 而那些问题恰恰是他改不动的。既没拿到文件，也没得到可用的东西。
    # 现在一律落盘，把「哪里没翻译」逐条写进未译清单：
    # 文件能不能用、哪些地方要自己补，交给拿着图纸的人判断，
    # 而不是让程序替他决定「没有就不给」。
    if verify:
        review, unresolved = _review_with_retries(
            doc, marks, stat, fixes, hint_obj, dst_hint, progress=progress,
            policy=policy)
        stat["review"] = review
        stat["review_unresolved"] = bool(unresolved)
        if unresolved and progress:
            # 必须说清楚「出图了，但有问题」，不能让人以为全干净了
            progress(0, 0, f"复核仍有 {len(review.issues)} 处未解决，"
                           f"照常出图，位置写进未译清单")

    # 子集化字体，只保留实际用到的字形，避免文件体积暴涨
    try:
        doc.subset_fonts()
    except Exception:
        pass

    doc.save(dst_path, garbage=3, deflate=True)
    doc.close()

    # ---- 第二版：把所有换算出来的数值标黄 ----
    # 在刚存好的译文版上重新打开再画，而不是直接改内存里那份 doc ——
    # 那样标注会跟着一起存进第一版，两版就分不开了。
    if annotate_path:
        try:
            d2 = pymupdf.open(dst_path)
            n = paint_metric_marks(d2, converted_texts, unit_mode)
            if n:
                d2.save(annotate_path, garbage=3, deflate=True)
                stat["metric_marks"] = n
            d2.close()
        except Exception as exc:
            # 不能静默吞掉：标注版生成失败时用户会以为文件没出，
            # 而译文版其实是好的 —— 必须让界面能说清是哪一步出的问题。
            stat["annotate_error"] = f"{type(exc).__name__}: {exc}"

    if render_preview:
        try:
            render_comparison(dst_path, dst_path.replace(".pdf", "_预览.png"))
        except Exception:
            pass

    if stats_out is not None:
        stats_out.update(stat)
    return all_report


def render_comparison(pdf_path, png_path, page_no=0, dpi=110):
    """把输出 PDF 首页渲染成图片，方便用户快速肉眼核对"""
    doc = pymupdf.open(pdf_path)
    if page_no >= len(doc):
        page_no = 0
    pix = doc[page_no].get_pixmap(dpi=dpi)
    pix.save(png_path)
    doc.close()
    return png_path
