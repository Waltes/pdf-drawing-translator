# -*- coding: utf-8 -*-
"""
大小写风格：定制版全大写，通用版按一般翻译规则（原样保留模型输出）

为什么需要单独一层
------------------
中文源图纸没有大小写可跟。中文「边框方管」译成英文，是 OUTER SQ. TUBE 还是
Outer sq. tube，源文件给不出答案 —— 早先的做法是「看原文大写字母占比，
占比高就整条转大写」，在中文源上这条永远走到 else 分支，于是同一页里
MATERIAL 是全大写、hot-dip galv. material 是全小写，客户看到的是一份
自己打自己脸的图纸。

两种取向，按发行版分流（见 core/edition.py 的 upper_case）
---------------------------------------------------------
定制版（客户：外贸五金建材，图纸发车间与海外买家）—— 硬规则**全部大写**，
只留两类例外，两类都有硬依据，不是风格偏好：

1. 国际单位制符号
   mm 不是 MM —— SI 里 M 是「兆」，MM 在计量上是错的；同理 kg、Pa、N、m。
   客户把这份图纸发给车间或海外买家，单位写法错了就是规格歧义。

2. 客户指定写法
   对照表里新增的「指定写法」列。客户对自己的产品叫法有最终解释权，
   比如坚持 rack 用小写、DN50 不能变成 dn50。

通用版 —— **不做任何大小写转换**，模型译成什么样就写什么样。理由：
    全大写是机械制图标注的行业惯例，不是翻译规则。通用版面对的是各种图纸
    和各种用途，一页产品说明、一段技术要求被整段大写，读起来全是重音，
    用户会当成排版事故。通用版按一般翻译规则走（句首大写、专有名词大写、
    其余小写），这也是模型默认就会给的形态。

为什么要保护缩写以外的词
------------------------
不是所有词都能无脑 upper：`pcs` 是 piece 的缩写而非单位，图纸惯例小写；
`galv.` 缩写成全大写 GALV. 是对的（图纸本来就大写）；`Ø50` 里的 Ø 是符号，
upper 不动它。

判定顺序：先切出受保护片段（单位、指定写法、已定型的符号串），
其余一律大写，最后拼回去。
"""

import re

from . import edition

# SI 单位符号与制图通用单位，**必须小写**。
# 按长度降序排列，保证 mm 不被 m 先吃掉。
LOWER_UNITS = (
    "µmm", "μm", "µm", "mm", "cm", "dm", "km",
    "kg", "mg", "kpa", "mpa", "pa",
    "kw", "w", "hz", "ml", "min",
    "pcs", "pc", "sets", "set",
    "mm2", "mm3", "m2", "m3",
)

# 只在**紧跟数字**时才保护的单位。
# 这些单个字母同时也是普通字母、型号前缀或冠词，独立出现时不能当单位处理：
#   m —— 也是「米」的符号，但单独一个 M 可能是型号后缀
#   g —— 克，也可能是尺寸代号
#   s / t / n / a / v / l —— 单独出现歧义太大
_NUM_UNITS = ("mm", "cm", "dm", "km", "kg", "mg", "g", "m", "t", "s",
              "min", "h", "pa", "kpa", "mpa", "n", "w", "kw", "j",
              "hz", "v", "a", "l", "ml", "rpm", "pcs", "pc")

# 紧跟数字的单位：3.05m / 20mm / 750pcs
_UNIT_AFTER_NUM = re.compile(
    r"(?<=[0-9])\s*(?:" + "|".join(
        sorted({u for u in _NUM_UNITS}, key=len, reverse=True)) + r")(?![\w])",
    re.IGNORECASE)

# 独立成词的单位：只有这几个不会有歧义
_STANDALONE_UNITS = re.compile(
    r"(?<![\w])(?:mm|cm|km|kg|kpa|mpa|pa|pcs|pc|min)(?![\w])",
    re.IGNORECASE)

# ---- 单位写法规范化 ------------------------------------------------
# 2026-12-01 客户原话：「2Mm 这种单位错误是不可接受的」。
#
# 数据来源是模型，不是本地规则。2026-11-19 的运行记录里：
#   032*2mm圆管  -> 032×2Mm round tube
#   25*1.5mm方管 -> 25×1.5Mm square tube
# 同一批里 `ø20mm` 又是对的 —— 不是稳定错读，是模型偶发把单位首字母大写。
# 定制版侥幸挡住了（全大写路径先把数字后的单位降成小写再还原），通用版
# 一路放行，因为通用版的设计是「不做任何大小写转换」。
#
# 但单位不是大小写风格，是量纲：mm 写成 Mm 在国际单位制里是「兆米」，
# 和毫米差六个数量级；车间照着加工就是全批报废。所以这一条不受
# 「通用版不转换」的限制 —— 它纠正的是错，不是替人决定风格。
#
# 只收两个字母以上、且紧跟数字、后面不再接字母数字的单位：
#   · 单字母（m / g / t / n / s / h / A / V）在图纸上同时是型号、硬度、
#     等级、编号，2M、2H、2A、2T 这种写法远多于单位，改了就把人家的
#     型号改坏了 —— 宁可漏，不可误；
#   · 后面还接字母数字的是规格代号（2Mm3 之类），整串不碰。
_UNIT_CANON = {
    "mm": "mm", "cm": "cm", "dm": "dm", "km": "km",
    "kg": "kg", "mg": "mg",
    "pa": "Pa", "kpa": "kPa", "mpa": "MPa",
    "hz": "Hz", "min": "min",
}

# 数字 +（可选空格）+ 单位。单位按长度降序，免得 kpa 里的 pa 先被吃掉。
_UNIT_TYPO = re.compile(
    r"(?P<num>[0-9])(?P<gap>\s*)(?P<unit>"
    + "|".join(sorted(_UNIT_CANON, key=len, reverse=True))
    + r")(?![\w])",
    re.IGNORECASE)


def _unit_canon(raw):
    """把一个单位符号归一成 SI 正确写法；不在表里就原样返回。"""
    return _UNIT_CANON.get((raw or "").strip().lower(), raw)


def fix_units(text):
    """
    把数字后面写错的单位符号改回正确写法：2Mm / 2MM / 2mM -> 2mm。

    只动「数字紧跟单位」这一种形态，且只动表里的双字母以上单位。
    已经写对的（2mm、2Pa）原样返回，不做任何多余转换 —— 这一步是
    「纠正跑偏的」，不是「统一风格」，改得越少越安全。
    """
    if not text:
        return text

    def sub(m):
        want = _unit_canon(m.group("unit"))
        if want == m.group("unit"):
            return m.group(0)          # 本来就对，连空格都不重排
        return m.group("num") + m.group("gap") + want

    return _UNIT_TYPO.sub(sub, text)


# 私有区字符做占位符：upper() 不会改动它们，还原时也不会与正文冲突
_PLACE_BASE = 0xE000
_PLACE_RE = re.compile("[\ue000-\ue0ff]")


def _protect(text, overrides):
    """
    把该保持原样的片段换成占位符，返回 (占位化文本, 还原表)。

    顺序有讲究：指定写法优先于单位表。客户明确指定了写法，就按客户的来，
    不再走单位小写的默认规则。
    """
    table = []
    out = text

    def stash(m, keep):
        idx = len(table)
        table.append(keep)
        return chr(_PLACE_BASE + idx % 256)

    # 1) 客户指定写法（按长度降序，长词先匹配，避免 rack 抢了 racking）
    if overrides:
        for word in sorted(overrides, key=len, reverse=True):
            if not word:
                continue
            pat = re.compile(r"(?<![\w])" + re.escape(word) + r"(?![\w])",
                             re.IGNORECASE)
            out = pat.sub(lambda m, k=overrides[word]: stash(m, k), out)

    # 2) 紧跟数字的单位
    #    这里不是简单 .lower()：Pa / kPa / MPa / Hz 的正确写法本身带大写，
    #    一律降小写会把 2Pa 写成 2pa（SI 里 pa 是错的）。查表归一。
    out = _UNIT_AFTER_NUM.sub(
        lambda m: stash(m, _unit_canon(m.group(0).strip())
                       if m.group(0).strip().lower() in _UNIT_CANON
                       else m.group(0).lower()), out)
    # 3) 独立成词的单位
    out = _STANDALONE_UNITS.sub(lambda m: stash(m, m.group(0).lower()), out)
    return out, table


def _restore(text, table):
    """占位符还原成原片段"""
    if not table:
        return text
    return _PLACE_RE.sub(lambda m: table[ord(m.group(0)) - _PLACE_BASE], text)


def normalize_case(text, overrides=None):
    """
    把一条译文规范成图纸写法：全大写 + 单位小写 + 客户指定写法。

    text      译文原文
    overrides {英文词: 指定写法}，来自对照表「指定写法」列

    已全大写的输入会原样返回（快速通道）：图纸上大部分译文本来就是这个形态，
    每次都走一遍正则没有意义，而这份图纸一页五十多条。
    """
    if not text:
        return text
    if not overrides and text == text.upper():
        return text
    protected, table = _protect(text, overrides)
    return _restore(protected.upper(), table)


def apply_style(text, overrides=None):
    """
    按当前发行版套用大小写风格。**译文出口只调这一个函数。**

    定制版：全大写 + 单位小写 + 客户指定写法（normalize_case）。
    通用版：把「整条全大写」的降成正常书写，其余原样（plain_case）。

    为什么做成统一入口而不是在各出口写 if：
        译文有三条通道（AI / 词典 / 在线免费接口）加一条重译旁路，
        每条各有自己的出口。逐个加条件必然漏掉一个 —— 2026-11-19 实测就是
        重译那条旁路漏了大小写和标点。条件集中在这里，出口只需调一次。
    """
    if not text:
        return text
    # 先修单位写法：这是量纲，不是风格，两个版次都要过。
    # 放在分支之前，因为通用版走 plain_case 且对「本来就混合大小写」的文本
    # 直接返回 —— 而 2Mm 恰好是混合大小写，从那条路进来永远不会被修。
    # 重复调用无害（幂等）：译文出口在目标语言不是英文时也会单独调一次，
    # 那条路没有大小写风格可套、却同样可能带单位。留着这一层是为了让
    # 任何新调用方都不必记得先修单位。
    text = fix_units(text)
    if not edition.upper_case():
        return plain_case(text)
    return normalize_case(text, overrides)


# 通用版降级时必须保留原样的缩写。只收**公认缩写与材料代号**，
# 不收普通名词 —— 把 FRAME、TUBE、CAP 收进来等于没降级。
#
# 判定失败的方向是安全的：漏收的缩写会被写成小写（hdg → Hdg 难看但读得懂），
# 收多了则是把普通词留在大写（更难看，而且整条看起来还是全大写）。
_ACRONYMS = {
    # 材料与工艺
    "PVC", "UPVC", "CPVC", "HDPE", "LDPE", "PE", "PP", "ABS", "PU", "POM",
    "PMMA", "PA", "PC", "EPDM", "NBR", "SUS", "SPCC", "SPHC", "Q235", "Q345",
    "HDG", "GI", "TIG", "MIG", "CNC", "EDM",
    # 图纸与工艺用语
    "QTY", "DIA", "THK", "MAX", "MIN", "TOL", "REF", "TYP", "NTS", "STD",
    "OD", "ID", "RPM", "EQ", "REV", "DWG", "NO", "ITEM", "SPEC", "MATL",
    # 标准与规格
    "ISO", "DIN", "GB", "ANSI", "ASTM", "EN", "JIS", "BS", "SCH", "DN", "PN",
    "PT", "MT", "UT", "HT",
    # 管型
    "RHS", "SHS", "CHS",
}


def _keep_token(core):
    """这个 token 要不要保持原样（全大写）"""
    if not core:
        return True
    if any(ch.isdigit() for ch in core):
        return True                    # 型号、标准号、尺寸：DN50、M8×30、Ra3.2
    key = core.upper()
    if key in _ACRONYMS:
        return True
    # S.S. / C.S. / G.I. 这类点分缩写。
    # 尾点会被上面的切分剥到 tail 里，留下的 core 是 "S.S"，所以这里允许
    # 末尾没有点 —— 只按 "S.S." 匹配的话，S.S. 会被降成 "S.s."。
    if re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]?", core):
        return True
    return False


def plain_case(text):
    """
    把「整条被写成大写」的文本降成正常书写，已经是混合大小写的原样返回。

    只处理占比 > 0.6 的全大写条目。为什么：
        词表和模型都可能给全大写（图纸标注惯例），但一份图纸里
        「MATERIAL:」「QTY:」「SURFACE TREATMENT:」与「size: 1118×3050mm」
        并排时，看起来像两个人写的。降级只对全大写的条目动手，本来
        正常的句子一个字符都不碰 —— 这一步是「纠正跑偏的」，不是
        「替模型决定风格」。

    保护三类 token：含数字的（型号/尺寸）、公认缩写（_ACRONYMS）、无字母的。
    其余转小写，然后把整条的第一个字母大写（句首大写）。
    """
    if not text:
        return text
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return text
    up = sum(1 for c in letters if c.isupper()) / len(letters)
    if up <= 0.6:
        return text                    # 正常书写或本就混合，不动

    parts = re.split(r"(\s+)", text)
    out = []
    for part in parts:
        if not part or part.isspace():
            out.append(part)
            continue
        # 保留首尾标点，只改中间那几个字母
        m = re.match(r"^([^\w]*)(.*?)([^\w]*)$", part, re.S)
        lead, core, tail = (m.group(1), m.group(2), m.group(3)) if m else ("", part, "")
        if core and not _keep_token(core):
            core = core.lower()
        out.append(lead + core + tail)
    got = "".join(out)

    # 句首大写：找第一个字母，把它大写（缩写已全大写，upper() 不动它）
    for idx, ch in enumerate(got):
        if ch.isalpha():
            got = got[:idx] + ch.upper() + got[idx + 1:]
            break
    return got


def case_report(text, overrides=None):
    """
    这条文本被改了哪些地方，给自检和报告用。
    返回 [(原片段, 改后片段), ...]，没改返回空列表。
    """
    got = normalize_case(text, overrides)
    if got == text:
        return []
    return [(text, got)]
