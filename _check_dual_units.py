# -*- coding: utf-8 -*-
"""
多值度量的换算回归：尺寸序列 + 双标注括号。

为什么单独一份脚本：
    这两类写法是图纸里最常见、也是单值正则会做错的那两类 ——
    错法不是「没换」，而是「换了一半」：
        20.0 × 16.0 × 1.69 in   → 20.0 × 16.0 × 42.93mm
        713 N (160 lb)          → 713 N（72.57kg）
    换一半比不换更危险：数看着像换了，其实是错数，检验员照着重做料。
    这类错误只在真实语料里出现，普通单值用例（4-1/8" → 104.78mm）测不到，
    所以要有一份专门盯多值的回归。

验的四件事：
    1) 双标注只留目标单位那一侧（metric 留公制、imperial 留英制）
    2) 序列整体换算，后缀只写一次（公制）/ 每个都带符号（英制）
    3) 认不出来的括号一个字都不动（备注、型号、半句话）
    4) 换算幂等：同一段文字换两遍结果不变（否则复核与重译会来回抖）

用法：
    python _check_dual_units.py
"""
import os
import re
import sys

sys.path.insert(0, ".")

import pymupdf

from core.translate import convert_units, dedupe_dual_units

FAILS = []


def check(name, ok, detail=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name
          + ("  | " + str(detail) if detail else ""))
    if not ok:
        FAILS.append(name)


# 真实语料里抓出来的原句 + 期望输出。左边一律取 DES-FFW-40-C 那两份文件的原文，
# 期望值按「中文图纸习惯」写：尺寸只写单位一次、括号里不留重复值。
METRIC = [
    # 双标注：公制主值 + 英制括注 → 只留公制
    ("508 × 406 × 42.9 mm (20.0 × 16.0 × 1.69 in)", "508 × 406 × 42.9 mm"),
    ("18.14 kg (40.0 lb) ± 0.45 kg (± 1.0 lb)", "18.14 kg ± 0.45 kg"),
    ("The finished unit must weigh 18.14 kg ± 0.45 kg (40.0 ± 1.0 lb).",
     "The finished unit must weigh 18.14 kg ± 0.45 kg."),
    ("15.875 mm (5/8 in) Q235B or ASTM A36 plate.", "15.875 mm Q235B or ASTM A36 plate."),
    ("Is the 2 in (50 mm) gap right?", "Is the 50 mm gap right?"),
    ("about 486 mm (19.1 in) tall", "about 486 mm tall"),
    # 双标注：英制主值 + 公制括注 → 留括号里的公制
    ("48 × 40 in (1219 × 1016 mm) 4-way block pallet", "1219 × 1016 mm 4-way block pallet"),
    # 力值：lb 在 N 旁边是磅力，不是磅质量
    ("713 N (160 lb) pull at mid-span", "713 N pull at mid-span"),
    # 括号里带 ± 的成对写法
    ("about 1,002 kg (2,210 lb) gross", "about 1,002 kg gross"),
    # 纯序列（没有括号）：每个数都要换，后缀只留一个
    ("48 × 40 in", "1219.20 × 1016.00mm"),
    ("20.0 × 16.0 × 1.69 in", "508.00 × 406.40 × 42.93mm"),
]

IMPERIAL = [
    ("508 × 406 × 42.9 mm (20.0 × 16.0 × 1.69 in)", "20.0 × 16.0 × 1.69 in"),
    ("18.14 kg (40.0 lb) ± 0.45 kg (± 1.0 lb)", "40.0 lb ± 1.0 lb"),
    ("15.875 mm (5/8 in)", "5/8 in"),
    ("2 in (50 mm)", "2 in"),
    ("713 N (160 lb) pull", "160 lb pull"),
    ("48 × 40 in (1219 × 1016 mm)", "48 × 40 in"),
    ("800 × 100 × 12 mm", '31.496" × 3-15/16" × 0.472"'),
    # 406mm 不是整 16"（15.984"），换算要按实际值走，不能顺着原文的 16.0 in 凑整
    ("508 × 406 × 42.9 mm", '20" × 15-63/64" × 1-11/16"'),
]

# 两种模式下都不许动的：备注、型号、螺纹代号、角度、介词 in
KEEP_BOTH = [
    "1.5 × 45° chamfer one edge",
    '1/4"-20 UNC',
    'NPT 1/2"',
    "10 × 20 in the drawing",
    "Rev C (2026-11-20)",
    "M8 × 30 螺栓",
]

# 只有公制模式下才整句不动（英制模式下 mm 本来就要换成英寸）
KEEP_METRIC = [
    "112 mm wide × 11 mm high (from ground) × 380 mm",
    "(or 16 mm)",
]


def norm(s):
    return re.sub(r"\s+", " ", s or "").strip()


def main():
    print("[1] 公制方向：双标注去重 + 序列整体换算")
    for src, want in METRIC:
        got = convert_units(src, "metric")
        check(src[:44], norm(got) == want, repr(got))

    print("\n[2] 英制方向：同一套判定，反过来留英制")
    for src, want in IMPERIAL:
        got = convert_units(src, "imperial")
        check(src[:44], norm(got) == want, repr(got))

    print("\n[3] 认不出来的括号：一个字都不动")
    for src in KEEP_BOTH:
        for mode in ("metric", "imperial"):
            got = convert_units(src, mode)
            check("%s [%s]" % (src[:36], mode), got == src, repr(got))
    for src in KEEP_METRIC:
        got = convert_units(src, "metric")
        check("%s [metric]" % src[:36], got == src, repr(got))
        # 英制模式下 mm 本来就要换，只要括号里那句备注还在就算对
        imp = convert_units(src, "imperial")
        note = "from ground" if "from ground" in src else "or"
        check("%s [imperial 备注保住]" % src[:28], note in imp, repr(imp))

    print("\n[4] 幂等：同一段换两遍必须一样")
    for src, _w in METRIC:
        for mode in ("metric", "imperial"):
            once = convert_units(src, mode)
            twice = convert_units(once, mode)
            check("%s [%s]" % (src[:34], mode), once == twice, repr(twice))

    print("\n[5] 不留双空格 / 不在标点前留空格（去括号后的排版杂质）")
    for src, _w in METRIC + IMPERIAL:
        for mode in ("metric", "imperial"):
            got = convert_units(src, mode)
            bad = "  " in got or re.search(r"\s+[,.;:，。；]", got)
            check("%s [%s]" % (src[:34], mode), not bad, repr(got))

    print("\n[6] 真实语料：换算后不留英制残留（螺纹代号除外）")
    files = [r"C:\Users\stanl\Desktop\DES-FFW-40-C_RevC_RFQ.pdf",
             r"C:\Users\stanl\Desktop\DES-FFW-40-C_RevC_Renderings.pdf"]
    left = 0
    total = 0
    for f in files:
        if not os.path.exists(f):
            print("  跳过（文件不在）：%s" % os.path.basename(f))
            continue
        d = pymupdf.open(f)
        seen = set()
        for p in d:
            for line in (p.get_text() or "").split("\n"):
                s = line.strip()
                if not s or s in seen:
                    continue
                seen.add(s)
                if not re.search(r"\d", s):
                    continue
                total += 1
                out = convert_units(s, "metric")
                # 排除螺纹/管件代号：1/4"-20、NPT 1/2"
                probe = re.sub(r'\d+(?:-\d+/\d+|/\d+)"\s*-\s*\d+', "", out)
                probe = re.sub(r'(?:NPT|BSP|UNC|UNF)[^,;)]{0,8}', "", probe)
                m = re.search(r'\d\s*(?:in|inch|inches|ft|feet|lb|lbs|oz)\b', probe)
                if m:
                    left += 1
                    if left <= 8:
                        print("    残留 %-8s %s" % (m.group(0), out[:88]))
        d.close()
    check("语料 %d 行，换算后无英制残留" % total, left == 0, "残留 %d 行" % left)

    print("\n%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), ", ".join(FAILS[:6]))))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
