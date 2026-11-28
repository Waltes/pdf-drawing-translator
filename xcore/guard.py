"""
「不许翻」判定（第一版）。

Excel 里不能碰的东西比 PDF 多一个量级：型号、单号、金额、公司名、公式混在
同一列里，翻错一格就是改坏报价单。这个模块只回答一个问题——「这个单元格
要不要送进翻译器」——不读写文件、不调接口、不碰单元格对象，方便单测。

规则表与真实样本依据见 docs/不翻判定规则.md。原则是宁可漏翻、不可翻坏：
所有跳过的格都带原因码返回，由 engine 写进「未翻译清单」交人复核。

一个必须记住的坑（保真实测里踩到）：openpyxl 加载后**公式格的 value 是字符串**
（'=D2*E2'），只判 isinstance(value, str) 会把公式送进翻译器，必须用
cell.data_type == 'f' 拦。engine 会把这两个值一起传进 classify()。
"""

from __future__ import annotations

import re
from typing import NamedTuple

# 原因码直接写进 CSV 清单，用常量避免在实现和清单里写出两种说法
REASON_FORMULA = "公式"
REASON_NON_TEXT = "非文本（数字/日期/布尔/空值）"
REASON_BLANK = "空白"
REASON_EMAIL = "邮箱/账号"
REASON_URL = "网址"
REASON_COMPANY = "公司/机构名"
REASON_HAS_CHINESE = "含中文（中英混排/已为中文）"
REASON_NO_ENGLISH = "无英文"
REASON_NO_CHINESE = "无中文"
REASON_NUMERIC_SPEC = "数值/规格"
REASON_MODEL = "型号/编号"
REASON_CODE = "缩写/代号"
REASON_SYMBOL = "符号/单字符"

# 方向常量。en2zh = 英文询价单翻中文（启动方案的主流程）；
# zh2en = 中文品名/合同翻英文（交付件方向，译文会显著变长）
EN2ZH = "en2zh"
ZH2EN = "zh2en"
DIRECTIONS = (EN2ZH, ZH2EN)

_CJK = re.compile(r"[\u4e00-\u9fff]")
_ASCII_LETTER = re.compile(r"[A-Za-z]")

# 邮箱/网址/公司名的拦截。公司后缀单独列，是因为报关单里的收发货人
# 整格都是英文，翻成中文会直接毁掉报关信息；不带后缀的客户名第一版
# 靠术语表锁定词处理，不在这里猜（见规则文档第五节）。
_URL = re.compile(r"^\s*(?:https?://|www\.)", re.I)
_COMPANY = re.compile(
    r"(?i)\b(?:LTD|LIMITED|LLC|INC|CORP|CORPORATION|GMBH|PTE|PTY|S\.A\.|"
    r"CO\.,?\s*(?:LTD|LIMITED)?|CO\.)\b")

# 数值/规格判定用的一组正则。目标不是精确解析数值，而是回答
# 「剥掉数字、单位、尺寸分隔符、标点之后，还剩不剩下该翻的实词」。
# 例：'2.4m x 1.05m' → 空（拦）；'Fixed Leg 2.4m' → 'Fixed Leg'（送翻）。
_DIM_X = re.compile(r"(?<!\w)[xX×*](?!\w)")          # 独立的 x / × 尺寸分隔符
_NUMBER = re.compile(r"\d[\d,.\s]*")                   # 数字及紧跟的小数、千分位
_UNIT = re.compile(
    r"(?i)\b(?:mm2|mm3|m2|m3|sqm|sq|mm|cm|km|kg|mg|lb|ft|in|inch|oz|"
    r"pcs|pc|set|ea|box|boxs|ctn|carton|pallet|thk|dia|od|id|qty|"
    r"galv|ss|ms|min|max|rev|typ|std|ref|g|m|lbs|kgs)\b")
_PUNCT = re.compile(r"[^\w\s]")                        # 标点（中文属 \w，不会被吃掉）
_SINGLE_LETTER = re.compile(r"\b[A-Za-z]\b")
_WORD = re.compile(r"[A-Za-z]{2,}")

# 型号/单号：全大写数字串，含数字，且带连字符、斜杠等结构符号。
# 'DES-FFW-40-C' / 'PO-2026-001' / 'DY-YT914' 都落在这里。
# 不收 ×：它是尺寸乘号（'M8×40'、'1200×1000×810mm'），归数值/规格更准。
_MODEL = re.compile(r"[A-Z0-9][A-Z0-9\s\-_/.×#()]*")
_MODEL_SEP = re.compile(r"[-_/#]")
# 缩写/代号：全大写、无空格、长度 ≤ 6。长度分界是为了不误拦
# 'DESCRIPTION' / 'QUANTITY' 这类该翻的全大写表头。
_CODE = re.compile(r"[A-Z][A-Z0-9.&]{0,5}")


class Verdict(NamedTuple):
    """一格判定结果。reason 为空表示送翻；note 是给清单的补充提示。"""
    should_translate: bool
    reason: str
    note: str = ""


def src_lang(direction: str) -> str:
    """方向 → 送给翻译内核的源语言标记（内核要的是这条文字本身的语言）。"""
    return "zh" if direction == ZH2EN else "en"


def _skip(reason: str, note: str = "") -> Verdict:
    """构造「不翻」结果。单独一个函数，避免各处漏写 should_translate=False。"""
    return Verdict(False, reason, note)


def _has_content_word(text: str, direction: str) -> bool:
    """
    剥掉数字、单位、尺寸符号、标点后，是否还有 2 个字母以上的英文实词。

    这是数值/规格拦截的核心：没有实词说明整格是尺寸、重量、数量或代号，
    送进翻译器只会让内核的单位换算去动客户填的数字。
    zh2en 方向额外放行含中文的串（'45公斤' 这类要翻），因为中文不是
    [A-Za-z] 实词，不加这个分支会被误判成纯数值。
    """
    s = _DIM_X.sub(" ", text)
    # 单位词只在「文本里带数字」时才当噪声剥掉。否则 'Qty'、'Min' 这类
    # 常见表头会被单位词表吃掉，整格判成数值/规格而漏翻（实测踩到）。
    has_digit = bool(re.search(r"\d", text))
    s = _NUMBER.sub(" ", s)
    if has_digit:
        s = _UNIT.sub(" ", s)
    s = _PUNCT.sub(" ", s)
    s = _SINGLE_LETTER.sub(" ", s)
    if _WORD.search(s):
        return True
    return direction == ZH2EN and bool(_CJK.search(text))


def classify(value, data_type: str = "s", *, direction: str = EN2ZH) -> Verdict:
    """
    判定一个单元格要不要送翻。

    参数：
        value      —— openpyxl 的 cell.value（原样传，不做清洗）
        data_type  —— openpyxl 的 cell.data_type，用来认公式
        direction  —— EN2ZH / ZH2EN，决定「哪种字算源语言」

    返回 Verdict(should_translate, reason, note)。判定顺序与规则文档一致：
    公式 → 非文本 → 空白 → 联系方式/公司名 → 语言 → 符号 → 型号 → 缩写
    → 数值规格 → 送翻。型号与缩写排在数值前面，是为了让清单写「型号/编号」
    而不是笼统的「数值/规格」（'H-0623-A'、'D01' 都曾落在数值规则里）。
    """
    if direction not in DIRECTIONS:
        raise ValueError("未知翻译方向：%r（可选 %s）" % (direction, "/".join(DIRECTIONS)))

    # 1. 公式整格跳过。data_type 必须是 openpyxl 传来的原值，不能只看 value。
    if data_type == "f":
        return _skip(REASON_FORMULA)

    # 2. 非字符串格（数字、日期、布尔、空值、错误值）不翻。
    #    这里同时挡住 data_type 为 'n'/'b'/'d'/'e' 但 value 恰是字符串的异常文件。
    if data_type not in ("s", "inlineStr", None) or not isinstance(value, str):
        return _skip(REASON_NON_TEXT)

    text = value.strip()
    # 3. 空白格。清单里不记这些，否则 S3 那种上百万行维度的表会被刷屏。
    if not text:
        return _skip(REASON_BLANK)

    # 4. 联系方式与网址：即使文本里夹了中文也按联系方式处理，原因更准确。
    if "@" in text:
        return _skip(REASON_EMAIL)
    if _URL.match(text):
        return _skip(REASON_URL)
    if _COMPANY.search(text):
        return _skip(REASON_COMPANY)

    # 5. 方向语言检查。en2zh 下含中文的整格跳过：客户自己写的中文备注、
    #    中英混排规格串被改写，比漏翻更糟。zh2en 反向，只认含中文的格。
    if direction == EN2ZH:
        if _CJK.search(text):
            return _skip(REASON_HAS_CHINESE)
        if not _ASCII_LETTER.search(text):
            return _skip(REASON_NO_ENGLISH)
    elif not _CJK.search(text):
        return _skip(REASON_NO_CHINESE)

    # 6. 纯符号/单字符。中文也算「有内容」，否则 zh2en 方向的纯中文格
    #    （'舞台斜坡'）会被当成符号拦掉，整份表一条都不翻。
    if not re.search(r"[A-Za-z0-9\u4e00-\u9fff]", text):
        return _skip(REASON_SYMBOL)

    # 7. 型号/单号：全大写数字串 + 结构分隔符。
    if (re.search(r"\d", text) and _MODEL_SEP.search(text)
            and _MODEL.fullmatch(text)):
        return _skip(REASON_MODEL)

    # 8. 短全大写缩写/代号。排在数值前面：'QTY' 本身在单位词表里，
    #    让数值规则先跑会把它归成「数值/规格」，清单上就看不出是缩写了。
    if _CODE.fullmatch(text):
        return _skip(REASON_CODE)

    # 9. 数值/规格：剥完没有实词 = 尺寸、重量、数量，不翻。
    if not _has_content_word(text, direction):
        return _skip(REASON_NUMERIC_SPEC)

    # 10. 剩下的才送翻。全大写但含空格或长度 > 6 的，视为表头/品名短语，
    #     由术语表和人工清单兜底，不在这里猜它是不是专名。
    return Verdict(True, "")
