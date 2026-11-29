# -*- coding: utf-8 -*-
"""排版策略：把「怎么排」从「排什么」里拆出来，按语言方向给不同打法。

为什么需要这一层
----------------
引擎原来只有一份排版逻辑，所有方向共用。但两个方向的版面冲突是**反的**：
中文译成英文，译文普遍是原文的两到四倍长，二十来磅宽的表格格里怎么缩都
装不下，只能允许往右侧空白借地方；英文译成中文，译文通常短掉一半，格子本
来就够，一旦也允许借宽，标签会被甩到很远的地方，看着像排错了。

这些差异原来散在各处的隐式假设里：写死的字号下限、无条件的借宽、靠
`isalpha()` 猜「这是不是英文词」。改一个方向会牵连另一个，所以收成一份
策略表：每个决策点一个字段，**默认值等于改动前的实际行为**，语言方向只是
一组覆盖值。将来加中文→日/韩/俄只加一组配置，不动排版代码。

默认值为什么必须等于旧行为
--------------------------
这份模块的第一次提交只做「管道」：把散落的常量收进 dataclass、把方向信息
从翻译器传到排版层，但不改任何取值。所以 DIRECTIONAL_ENABLED 默认 False，
`policy_for()` 拿到的永远是默认值，输出必须与改动前逐字一致。
覆盖表先写好但不上电，等零差异验证过了再逐条打开。
"""
from dataclasses import dataclass, replace

from .typography import MIN_READABLE, SHRINK_FLOOR, SHRINK_HARD


@dataclass(frozen=True)
class LayoutPolicy:
    """一条标注排版时可调的决策点。全部带默认值，默认值 = 改动前的行为。"""

    # ---- 往右侧空白借宽 ----
    # 中译英的核心救命术：窄格里英文放不下，借右侧净空重排。
    # 英译中不该用 —— 中文更短，借了只会把标签甩远。
    allow_bleed_right: bool = True
    bleed_limit_em: float = 8.0      # 最多借出「字号 × 这个倍数」
    bleed_min_ratio: float = 0.5     # 净空至少要有框宽的这个比例才动手

    # ---- 折行 ----
    # 英译中多数一行放得下，折行反而是画蛇添足。
    allow_wrap: bool = True

    # ---- 字号 ----
    # 优先线：缩到这里就先想办法折行，别继续往下压。
    soft_shrink: float = SHRINK_FLOOR
    # 保底线：低于它就不写，保留原文并如实汇报。
    hard_shrink: float = SHRINK_HARD
    # 字面绝对下限（磅）。中文笔画密，这个值将来应该比英文高。
    min_readable: float = MIN_READABLE

    # ---- 断行单位 ----
    # True = 英文按词断（不许切开 bet|ween）；False = 按字断（中文无空格概念）。
    break_on_word: bool = True

    # ---- 中英之间插半个字的空隙 ----
    add_cjk_latin_space: bool = True

    # ---- 长度异常自检 ----
    # 译文长度 / 原文长度的合理区间。超出就说明方向识别错了或模型没翻。
    # None = 不检查（当前行为）。
    length_ratio_range: tuple = None


# 方向覆盖表。当前一律返回默认值（DIRECTIONAL_ENABLED=False），
# 打开后在默认值基础上套用下面这组差异。
DIRECTIONAL_ENABLED = False

_OVERRIDES = {
    # 中文 → 英文：译文变长，借宽和折行都是必需的；按词断。
    ("zh", "en"): {},
    # 英文 → 中文：译文变短，别借宽、别乱折；中文按字断。
    ("en", "zh"): {
        "allow_bleed_right": False,
        "break_on_word": False,
    },
}

DEFAULT_POLICY = LayoutPolicy()


def policy_for(src_lang, dst_lang, **overrides):
    """按语言方向取一份策略。

    src_lang / dst_lang 认不出来（None、"auto"）时退回默认策略。
    overrides 用来在测试里单独改某一项，不动全局。
    """
    base = DEFAULT_POLICY
    if DIRECTIONAL_ENABLED:
        key = ((src_lang or "").lower(), (dst_lang or "").lower())
        extra = _OVERRIDES.get(key)
        if extra:
            base = replace(base, **extra)
    if overrides:
        base = replace(base, **overrides)
    return base
