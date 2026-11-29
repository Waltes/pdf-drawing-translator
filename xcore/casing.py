"""
英文译文的大小写规范（Walter 2026-11-29 定口径，2026-11-30 实现）。

口径原话：「英语不能全大写」「表头都用大写」「格子内容用英语通用的
书写规则来进行大小写的切换」。落到规则上：

- 只在「中文→英文」方向作用于**译文**；英文→中文的目标是中文，不涉及大小写。
- 表头行一律全大写；其余格按常规句式书写（句首字母大写，其余小写）。
- 缩写、单位、型号、标准号、含数字的尺寸串保持原写法，不参与转换。

为什么放在 Excel 侧而不改 PDF 内核的 `_case_rule()`：定制版出口会把整条
转成全大写，那是客户已验收的图纸标注风格；Excel 表格复用主窗口同一个
Translator 实例且刻意不切文档类型，只能在写回单元格之前单独规范化。
改内核提示词或出口会连带改动 PDF 图纸译文，风险不在同一个量级。

一个明说的边界：只有「整条字母全大写」的译文会被改成常规句式。模型若已经
给出混合大小写（例如专有名词 Walter、DeepSeek），本模块不动它 —— 出口转小写
要认全专有名词，误伤比留着更难查。这条与 `core/translate.py::_case_rule()`
注释里的取舍一致。
"""

from __future__ import annotations

import re

from . import guard

# 表头区判定：从第一条有内容的行开始，连续「短文本、不含数字」的行都算表头。
# 报价单常见「QUOTATION」标题行 + 「Description / Qty / Unit Price」字段行，
# 两行都该大写；出现数量、金额或长句的那一行即视为数据行，表头区到此为止。
# 只扫 8 行，避免在上百万行维度的大表上白跑。
_HEADER_SCAN = 8
_HEADER_MAX_LEN = 40

# 必须保持原写法的全大写词：缩写、标准号前缀、单位、外贸常见代号。
# 不在表里的短大写词（NET、BOX 之类）按正常英文单词转换，不误当代号。
_KEEP_UPPER = frozenset("""
PVC HDPE LDPE PP PE ABS PC PU ISO ASTM GB DIN ANSI JIS EN ASME API CE UL ROHS REACH
QTY PCS USD EUR RMB CNY FOB CIF EXW MOQ OEM ODM SKU ETA ETD PO NO
KG MM CM MG KN MPA KPA LB LBS IN FT OZ PSI LBF KGF MIL DIA ID OD
T/T L/C B/L HS PVC-U XLPE SGS TUV FDA LFGB
""".split())

# 一个「词」：字母开头、后面可跟字母或数字。尺寸串 50X50X2.5MM 会被切成
# X / X / MM 三个词，靠「贴着数字」和「白名单」两条规则保住原写法。
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def header_rows(ws):
    """返回这张工作表里被视为表头的行号集合。

    只遍历 `_cells` 里真实存在的格，不用 `ws[row]` —— 后者会实例化整行空
    单元格，在宽表里是白占内存。每张表各自算，不跨表共享。
    """
    by_row = {}
    for cell in ws._cells.values():
        value = cell.value
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        # 数字、日期也收进来：一行里出现数值就是正文，不是表头。
        by_row.setdefault(cell.row, []).append(value)
    if not by_row:
        return set()
    start = min(by_row)
    rows = set()
    for row in range(start, start + _HEADER_SCAN):
        values = by_row.get(row)
        if not values:
            break
        # 数字格、带数字的文字（数量/金额/型号）或长句，都说明已经进正文了
        if any((not isinstance(v, str)) or len(v) > _HEADER_MAX_LEN
               or re.search(r"\d", v) for v in values):
            break
        rows.add(row)
    return rows


def _protected(text, match, token):
    """这个词是不是必须保持原写法（缩写/单位/型号/尺寸串里的字母）。"""
    if len(token) == 1:
        # 单字母：尺寸乘号 X、代号 U/A/I、PVC-U 里的 U，一律不动
        return True
    if any(ch.isdigit() for ch in token):
        return True
    if token.upper() in _KEEP_UPPER:
        return True
    before = text[match.start() - 1] if match.start() else ""
    after = text[match.end()] if match.end() < len(text) else ""
    if before.isdigit() or after.isdigit():
        # 贴着数字的字母：50X50 的 X、11.34KG 的 KG
        return True
    return False


def _sentence_case(text):
    """把整条全大写的英文改成常规句式：句首大写，其余小写，保护词原样。"""
    out = []
    last = 0
    sentence_start = True
    for match in _WORD_RE.finditer(text):
        gap = text[last:match.start()]
        out.append(gap)
        # 只有后面接空格或结尾的标点才是句末；小数点（11.34）不算，
        # 否则 "NET WEIGHT 11.34KG" 后面的词会被误当成新句首大写。
        if re.search(r"[.!?](?=\s|$)", gap):
            sentence_start = True
        token = match.group(0)
        if _protected(text, match, token):
            out.append(token)
        else:
            out.append(token[:1].upper() + token[1:].lower()
                       if sentence_start else token.lower())
            sentence_start = False
        last = match.end()
    out.append(text[last:])
    return "".join(out)


def normalize(text, *, header=False, direction=guard.EN2ZH):
    """规范化一条英文译文。返回处理后的文本（没命中规则时原样返回）。

    header    该格是否位于表头行（由 header_rows() 判定）
    direction 翻译方向，只有 ZH2EN（目标英文）才动大小写
    """
    if direction != guard.ZH2EN or not isinstance(text, str) or not text.strip():
        return text
    if header:
        # 「表头都用大写」按字面执行。表头通常是字段名，不含型号或单位串。
        return text.upper()
    letters = [ch for ch in text if ch.isascii() and ch.isalpha()]
    if not letters or not all(ch.isupper() for ch in letters):
        # 模型已经给了正常大小写，别去改专有名词
        return text
    return _sentence_case(text)
