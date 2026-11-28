"""
单位换算与符号规范化（Excel 侧，2026-11-29 口径）。

Walter 定的口径：沿用 PDF 的公制换算逻辑，所有非公制单位一律换算成公制，
符号统一写成大写 KG / MM / N 这一种。翻译本地优先（缓存/词典解决不了才上
云端 AI），结果回到本地后在这里做「制作」——兜底换算 + 统一符号，再写回单元格。

同日两条追加拍板：①「只要是公制单位就行」→ 公制内部不折算，`5cm` 只变成
`5CM`，不写成 `50MM`；②「能走本地的走本地」→ 通道顺序由内核决定，本模块
不碰。详见 docs/单位口径.md 第六节。

分工（不复制内核）：
- 长度、质量：复用 `core.translate.convert_units(text, UNIT_METRIC)`。
  英寸/英尺 → mm，磅/盎司 → kg，中文单位词（9英尺/25磅）也认；
  标准件代号 1/4"-20、NPT 1/2"-14 内核有意保留，不换算。
- 力单位：内核完全不认 lbf / kgf，这里补成 N（1 lbf = 4.4482216152605 N，
  1 kgf = 9.80665 N）。这条要交给 PDF 侧统一补，见 docs/内核待改清单.md。
- 符号：内核输出小写 `11.34kg` / `104.78mm`，这里统一成 `11.34KG` / `104.78MM`。

一个必须说清的事实：国际单位制（SI）里千克是小写 `kg`、毫米是小写 `mm`、
牛顿是 `N`；`KG` / `MM` 是外贸单据和车间图纸常见的大写习惯，不是 SI 写法。
本模块按 Walter 要的大写执行，符号表 `_UNIT_SYMBOL` 是唯一开关，想切回 SI
只改这一张表。米保留小写 `m` —— 大写 `M` 在 SI 里不是米，不能跟着大写。
详见 docs/单位口径.md。
"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from typing import NamedTuple

from . import bridge

# 只处理「数字后面紧跟的公制单位」，不会碰普通英文单词里的字母。
# 单独 g / n 也收，因为 '3g'、'10N' 在规格表里是单位而不是字母。
_UNIT_SYMBOL = {
    "kg": "KG", "mm": "MM", "cm": "CM", "mg": "MG", "g": "G",
    "kn": "KN", "n": "N", "mpa": "MPA", "kpa": "KPA",
}
_SYMBOL_RE = re.compile(
    r"(?<=\d)\s*(kg|mm|cm|mg|g|kn|n|mpa|kpa)\b", re.I)

# 内核不认的英制力单位。放在内核换算之前处理：'10 lbs-force' 里的 lbs
# 若先过内核，会被当成磅换掉，剩下的 '-force' 就成了垃圾文本。
_FORCE_RE = re.compile(
    r"(?<![\w.])(?P<num>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>lbf|lbs-force|lb-force|pounds?-force|kgf|kp|kilopond)\b",
    re.I)
_FORCE_FACTOR = {
    "lbf": 4.4482216152605, "lbs-force": 4.4482216152605,
    "lb-force": 4.4482216152605, "pound-force": 4.4482216152605,
    "pounds-force": 4.4482216152605,
    "kgf": 9.80665, "kp": 9.80665, "kilopond": 9.80665,
}

# 交付说明里写的单位口径
SYMBOL_NOTE = "公制（KG / MM / N，米保留 m）"

_CONVERTED = "converted"   # 真做了英制→公制的数值换算
_SYMBOLS = "symbols"       # 只统一了符号，数值没动
_NONE = "none"             # 一个字没改

# 对外常量：engine 写清单时要按 kind 分支，别让它抄字符串字面量
CONVERTED, SYMBOLS, NONE = _CONVERTED, _SYMBOLS, _NONE

_CORE = None


class ConvertResult(NamedTuple):
    """text = 处理后的文本；kind 见上面三个常量，清单靠它写处理结果。"""
    text: str
    kind: str


def _core():
    """延迟拿内核模块。找不到时由 bridge 报清楚，不静默降级成「不换算」。"""
    global _CORE
    if _CORE is None:
        _CORE = bridge.core_module("translate")
    return _CORE


def _convert_force(text):
    """把英制力单位算成牛顿。用 Decimal 避免浮点在两位小数上掉精度。"""
    def repl(m):
        factor = _FORCE_FACTOR[m.group("unit").lower()]
        value = Decimal(m.group("num")) * Decimal(str(factor))
        return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) + "N"
    return _FORCE_RE.sub(repl, text)


def _upper_symbols(text):
    """只改数字后面的单位字母，保留数字与空格。已大写的映射回自身，幂等。"""
    def repl(m):
        return m.group(0)[:-len(m.group(1))] + _UNIT_SYMBOL[m.group(1).lower()]
    return _SYMBOL_RE.sub(repl, text)


def has_imperial(text):
    """这句里有没有非公制单位。内核认长度/质量，力单位由本模块补。"""
    if not isinstance(text, str) or not text.strip():
        return False
    if _FORCE_RE.search(text):
        return True
    return bool(_core().has_imperial(text))


def convert(text):
    """
    本地制作：把一句文本里的非公制单位换算成公制，并把符号统一成大写。

    不改语言、不碰螺纹/标准件代号（内核自己会放行）、不动普通文字。
    公制内部不折算：cm / m / g / kN 保持原数值，只改符号大小写
    （Walter「只要是公制单位就行」）。返回 ConvertResult，kind 用来在清单里
    区分「英制换算」和「只统一符号」。
    """
    if not isinstance(text, str) or not text.strip():
        return ConvertResult(text, _NONE)

    # 顺序不能换：先吃掉力单位 → 内核换算长度/质量 → 最后统一符号。
    after_force = _convert_force(text)
    core = _core()
    core_out = core.convert_units(after_force, core.UNIT_METRIC)
    out = _upper_symbols(core_out)

    if out == text:
        return ConvertResult(text, _NONE)
    if after_force != text or core_out != after_force:
        return ConvertResult(out, _CONVERTED)
    return ConvertResult(out, _SYMBOLS)


def normalize_translation(text):
    """翻译结果（本地或云端）回到本地后的兜底：残留英制照样换算，小写符号统一大写。"""
    if not isinstance(text, str) or not text.strip():
        return text
    return convert(text).text


def kind_label(kind):
    """把内部 kind 翻成清单里给人看的话。"""
    return {_CONVERTED: "英制换算", _SYMBOLS: "符号统一"}.get(kind, "")
