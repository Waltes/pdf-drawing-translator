# -*- coding: utf-8 -*-
"""排版策略层自检：默认值等于旧行为、各开关真的改变排版结果。

为什么单独一个脚本：零差异（改了没影响）和「开关真起作用」（改了有影响）
是两件事。前者靠 _policy_mock.py + _policy_diff.py 逐字比，
后者靠这里 —— 同一格子换一套策略，结果必须不同，否则说明参数是死的。
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf

from core import pdf_engine as PE
from core import layout_policy as LP
from core import typography

ok_all = True


def check(name, cond, detail=""):
    global ok_all
    mark = "OK   " if cond else "FAIL "
    if not cond:
        ok_all = False
    print("  %s %s%s" % (mark, name, ("  | " + detail) if detail else ""))


def make_g(text, width, size, x=61.0, y=120.0):
    """按 _check_layout_fixes 的方式造一条标注。"""
    g = PE.TextGroup()
    g.text = text
    g.size = size
    g.rect = pymupdf.Rect(x, y, x + width, y + size * 1.3)
    g.origin = pymupdf.Point(x, y + size * 1.1)
    g.angle = 0.0
    return g


print("[1] 默认策略必须逐项等于改动前写死的值")
d = LP.DEFAULT_POLICY
check("优先线 0.80", abs(d.soft_shrink - 0.80) < 1e-9, "%.2f" % d.soft_shrink)
check("保底线 0.40", abs(d.hard_shrink - 0.40) < 1e-9, "%.2f" % d.hard_shrink)
check("字面下限 5.5", abs(d.min_readable - 5.5) < 1e-9, "%.1f" % d.min_readable)
check("借宽上限 8 个字高", abs(d.bleed_limit_em - 8.0) < 1e-9)
check("借宽最小净空比例 0.5", abs(d.bleed_min_ratio - 0.5) < 1e-9)
check("默认允许借宽", d.allow_bleed_right is True)
check("默认允许折行", d.allow_wrap is True)
check("默认按词断行", d.break_on_word is True)
check("与 typography 常量同源",
      d.soft_shrink == typography.SHRINK_FLOOR
      and d.hard_shrink == typography.SHRINK_HARD
      and d.min_readable == typography.MIN_READABLE)

print()
print("[2] 借宽开关：同一格子，开与关必须两样")
# 一条 22.5 磅宽的格子，右边一大片空白 —— 默认策略会借过来
g1 = make_g("Requirements", 22.5, 11.3)
obs1 = [pymupdf.Rect(300.0, 95.0, 400.0, 118.0)]
on = PE.plan_group(g1, "Requirements", obs1)
off = PE.plan_group(g1, "Requirements", obs1,
                    LP.policy_for(None, None, allow_bleed_right=False))
check("默认策略借到了右侧空白", on.get("bleed", 0) > 0,
      "bleed=%s size=%.1f" % (on.get("bleed"), on["size"]))
check("关掉借宽后不借（判写不下或缩字号无借宽）",
      not off.get("bleed") and (off["fits"] is False or off["size"] <= on["size"]),
      "fits=%s bleed=%s size=%.1f"
      % (off["fits"], off.get("bleed"), off["size"]))
check("两者结果不同（参数确实被读到）",
      (on.get("bleed", 0) != off.get("bleed", 0)) or (on["size"] != off["size"]))

print()
print("[3] 折行开关：关掉后不能再折")
g2 = make_g("Grip rubber 27x20 R4", 40.0, 6.0)
obs2 = [pymupdf.Rect(61.0, 60.0, 353.0, 64.6), g2.rect]
wrap_on = PE.plan_group(g2, "Grip rubber 27x20 R4", obs2)
wrap_off = PE.plan_group(g2, "Grip rubber 27x20 R4", obs2,
                         LP.policy_for(None, None, allow_wrap=False))
check("默认策略会折行", bool(wrap_on.get("lines")))
check("关掉折行后不折", not wrap_off.get("lines"),
      "lines=%s" % (wrap_off.get("lines"),))

print()
print("[4] 保底字号：抬高下限必须让「写不下」提前发生")
# 一条长文本塞进很窄的框，默认能缩到很小写进去；抬高下限就写不进
g3 = make_g("cross-sectioning the first article sample", 30.0, 12.0)
tight_default = PE.plan_group(g3, g3.text, [g3.rect])
tight_high = PE.plan_group(g3, g3.text, [g3.rect],
                           LP.policy_for(None, None, hard_shrink=0.95))
check("默认策略缩小后写得下", tight_default["fits"],
      "size=%.2f" % tight_default["size"])
check("下限抬到 0.95 后判写不下", tight_high["fits"] is False,
      "fits=%s size=%.2f" % (tight_high["fits"], tight_high["size"]))

print()
print("[5] 断行单位：关掉按词断，英文会被切在词中间")
text5 = "the distance between the centerline and the outer edge of the panel"
font5 = PE.font_for(text5)
word = PE.paragraph_mod.split_to_lines(text5, [78.0, 78.0, 78.0], font5, 11.0,
                                       break_on_word=True)
char = PE.paragraph_mod.split_to_lines(text5, [78.0, 78.0, 78.0], font5, 11.0,
                                       break_on_word=False)


def lines_cut_words(src, lines):
    """行边界有没有落在词内部：紧贴着切且两边都是字母，就是词被切开。"""
    bad = []
    went = 0
    for seg in [s.strip() for s in lines[:-1]]:
        idx = src.find(seg, went)
        if idx < 0:
            bad.append(seg)
            continue
        end = idx + len(seg)
        gap = end
        while gap < len(src) and src[gap] == " ":
            gap += 1
        # 中间有空格 = 干净的词边界；紧贴着且两边都是字母 = 词被切开
        if gap == end and end > 0 and end < len(src) \
                and src[end - 1].isalpha() and src[end].isalpha():
            bad.append(seg)
        went = gap
    return bad


check("按词断时没有词被切开", not lines_cut_words(text5, word), "%s" % (word,))
check("按字断时出现词被切开（开关确实生效）",
      bool(lines_cut_words(text5, char)), "%s" % (char,))

print()
print("[6] 方向覆盖表默认不上电")
check("DIRECTIONAL_ENABLED 为 False", LP.DIRECTIONAL_ENABLED is False)
p_zh = LP.policy_for("zh", "en")
p_en = LP.policy_for("en", "zh")
check("当前两个方向拿到同一套参数（零差异前提）",
      p_zh == p_en and p_zh == LP.DEFAULT_POLICY)

print()
print("全部通过" if ok_all else "有失败项")
sys.exit(0 if ok_all else 1)
