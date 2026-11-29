# -*- coding: utf-8 -*-
"""排版与重影的四条回归（2026-11-29 客户截图那一批）。

对应四个实际症状：

  1. 同一行字被画两遍 → 两条各自翻译、各自写回 → 图上两行字压在一起（重影）
  2. 模型把 [[T0]] 写成 [T0] → 内部标记直接印在图上
  3. 表格里的中文标签译成英文变长三四倍 → 按原框宽判写不下 → 整列留中文
  4. 整段回填把英文单词切两半（distance bet / ween）、最后一行冲出页面

跑法（不联网、不花钱）：
    python _check_layout_fixes.py
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, ".")

import pymupdf

from core import paragraph as PM
from core import pdf_engine as PE
from core.translate import _fix_broken_masks

FAILS = []


def check(name, ok, detail=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name
          + ("  | " + str(detail) if detail else ""))
    if not ok:
        FAILS.append(name)


# ---------------------------------------------------------------- 1 重影去重
print("[1] 同一行画两遍：分组要合并，页面上只写一次")
tmp = tempfile.mkdtemp(prefix="fixchk_")
src = os.path.join(tmp, "dup.pdf")
d = pymupdf.open()
pg = d.new_page(width=420, height=200)
# 两份同义不同写法、位置差 1.2pt —— 客户文件里的重影就是这个样子
pg.insert_text((40, 60), "MATERIAL: Q235B (GB/T 700)", fontsize=11)
pg.insert_text((40, 61.2), "MATERIAL：Q235B（GB/T 700）", fontsize=11)
pg.insert_text((40, 90), "Unique line that appears once", fontsize=11)
d.save(src)
d.close()

gs = PE.extract_groups(pymupdf.open(src)[0], 0)
dup = [g for g in gs if "Q235B" in g.text]
check("两份重复只留一组", len(dup) == 1, "%d 组" % len(dup))
check("另一份的位置记进 extra（擦除时一起擦）",
      bool(dup) and len(dup[0].extra) == 1,
      len(dup[0].extra) if dup else "无")
check("正常文字没被误合并",
      any("Unique line" in g.text for g in gs))

out = os.path.join(tmp, "dup_out.pdf")
def _fake(items):
    # 只给那一条重复的原文固定译文，别的条目给另一串，
    # 否则两行都写同一串，数「写了几次」就数不清了
    return ["ROW-ONE" if "Q235B" in t else "OTHER" for t, _l in items]


PE.process_pdf(src, out, None, render_preview=False,
               translate_batch=_fake,
               scan_images=False, stats_out={}, unit_mode="keep", verify=False)
d2 = pymupdf.open(out)
spans = [s["text"] for b in d2[0].get_text("dict")["blocks"] if b.get("type") == 0
         for l in b["lines"] for s in l["spans"] if s["text"].strip()]
d2.close()
check("页面上只写一次", sum(1 for s in spans if "ROW-ONE" in s) == 1,
      [s for s in spans if "ROW-ONE" in s])

# ---------------------------------------------------------------- 2 占位符兜底
print("[2] 模型写坏的占位符不能印到图上")
pairs = [("[[T0]]", "FEET"), ("[[T1]]", "WEIGHT")]
cases = [("a [[T0]] b", "a FEET b"), ("a [T0] b", "a FEET b"),
         ("a ［T0］b", "a FEETb"), ("a [[T0] b", "a FEET b")]
for raw, want in cases:
    got = _fix_broken_masks(raw, pairs)
    check("修复 %r" % raw, got == want, repr(got))
check("没有占位符的不动",
      _fix_broken_masks("nothing here", pairs) == "nothing here")
check("编造的编号不留残迹",
      "[T9]" not in _fix_broken_masks("x [T9] y", pairs),
      repr(_fix_broken_masks("x [T9] y", pairs)))

# ---------------------------------------------------------------- 3 窄框借宽
print("[3] 窄格子里的标签允许往右侧空白处写")
g = PE.TextGroup()
g.text = "Requirements"
g.size = 11.3
g.rect = pymupdf.Rect(54, 100, 76.5, 115)      # 22.5pt 宽，真实表格标签就是这么窄
g.origin = pymupdf.Point(54, 111)
g.angle = 0.0
# 右紧邻就有字：不许借宽，必须判写不下、保留原文
blocked = PE.plan_group(g, "Requirements", [pymupdf.Rect(78, 95, 400, 118)])
# 右边 220pt 内没人：可以借，而且字号要明显大于「只能缩在原框里」的版本
wide = PE.plan_group(g, "Requirements", [pymupdf.Rect(300, 95, 400, 118)])
check("右侧紧邻有字时判写不下", not blocked["fits"], blocked["why"])
check("右侧空白时写得下且不缩字",
      wide["fits"] and wide.get("bleed", 0) > 0 and wide["size"] >= 11.3 - 1e-6,
      "size=%.1f bleed=%.0f" % (wide["size"], wide.get("bleed", 0)))

# ---------------------------------------------------------------- 4 断行
print("[4] 英文按词断行、末行不冲出页面")
text = ("Press into the drilled and reamed hole on the centerline, 342mm from "
        "the grip edge. Top flush with plate, 11.5mm below plate surface.")
font = PE.font_for(text)
widths = [300.0, 300.0, 300.0]
parts, size = PM.fit_paragraph(text, [type("L", (), {"rect": pymupdf.Rect(0, 0, w, 12)})()
                                      for w in widths], font, 11.0)
check("行数与原行数一致", len(parts) == 3, len(parts))
joined = re.sub(r"\s", "", "".join(parts))
check("一个字都没丢", joined == re.sub(r"\s", "", text),
      "%d/%d" % (len(joined), len(re.sub(r"\s", "", text))))
# 逐条检查断点：上一行结尾和下一行开头不能都是字母（那就是把词切了）
bad = []
for a, b in zip(parts, parts[1:]):
    if a and b and a[-1].isalpha() and b[0].isalpha():
        bad.append((a[-12:], b[:12]))
check("没有单词被切成两半", not bad, bad)
over = [(p, font.text_length(p, fontsize=size)) for p in parts
        if font.text_length(p, fontsize=size) > max(widths) * 1.05]
check("每行都没超出可用宽度", not over, [(p[-14:], round(w, 1)) for p, w in over])
check("字号没有被压得过小", size >= 11.0 * 0.78 - 1e-6, "%.1f" % size)

# ---------------------------------------------------------------- 5 折行不压上一行
print("[5] 折行往上叠时不许压在上一行字上")
# 场景取自真实文件：注释区行距 4.0pt、字框高 4.6pt，上下两行的框本来就互相探进去一截。
# 「上方净空」按行框估是够的，但字真折上去就盖在上一行身上 —— 印出来两行叠着。
g2 = PE.TextGroup()
g2.text = "into recess."
g2.size = 3.5
g2.rect = pymupdf.Rect(61.0, 383.8, 75.0, 388.4)   # 15pt 宽的小格子
g2.origin = pymupdf.Point(61.0, 387.6)
g2.angle = 0.0
above = pymupdf.Rect(61.0, 379.8, 353.0, 384.4)     # 上一行：下边缘探进本行 0.6pt
tight = PE.plan_group(g2, "into recess.", [above, g2.rect])
check("头顶那行探进来时不许折上去", not (tight["lines"] and len(tight["lines"]) > 1),
      "lines=%r size=%.1f" % (tight["lines"], tight["size"]))

# 同一段话，头顶是真空白：该折还得折，不能因为新规则把能翻的也判掉
def _fold_case(top_obstacle):
    """造一条「框窄、译文长、折两行正好放得下」的标注，塞一个上方障碍物进去。"""
    gx = PE.TextGroup()
    gx.text = "Grip rubber 27x20 R4"
    gx.size = 6.0
    gx.rect = pymupdf.Rect(61.0, 120.0, 101.0, 127.8)
    gx.origin = pymupdf.Point(61.0, 126.6)
    gx.angle = 0.0
    return PE.plan_group(gx, "Grip rubber 27x20 R4", [top_obstacle, gx.rect])


free = _fold_case(pymupdf.Rect(61.0, 60.0, 353.0, 64.6))     # 头顶 55pt 全是空白
check("头顶有真空当时照常折行",
      bool(free["lines"]) and len(free["lines"]) >= 2,
      "lines=%s size=%.1f" % (free["lines"], free["size"]))
# 只把头顶那个障碍物挪到紧贴本行（下边缘探进来 0.6pt），其余一模一样：必须判不折
squeezed = _fold_case(pymupdf.Rect(61.0, 113.6, 353.0, 120.6))
check("同一条换到行距紧的地方就不折",
      not (squeezed["lines"] and len(squeezed["lines"]) > 1),
      "lines=%r size=%.1f" % (squeezed["lines"], squeezed["size"]))

print()
if FAILS:
    print("失败 %d 项：" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过")
