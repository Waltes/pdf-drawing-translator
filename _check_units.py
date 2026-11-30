# -*- coding: utf-8 -*-
"""单位写法规范化的影响面：拿上次真跑的输出扫一遍，不调模型。

为什么不再跑一遍翻译：5 份 22 页 211 条，缓存只有十几条，
重跑会把额度烧在已经验证过的条目上。这一层是纯字符串后处理，
输入就是上次真跑的成品，直接过一遍就能给出「改几条、改了什么」。
"""
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf

from core import casing

DIRS = [("shadow", "_ovf/shadow"), ("before", "_ovf/before")]


def rows(path):
    """抽出每页每条文本行。"""
    d = pymupdf.open(path)
    out = []
    for i, pg in enumerate(d):
        for b in pg.get_text('dict')['blocks']:
            for ln in b.get('lines', []):
                t = ''.join(s['text'] for s in ln['spans'])
                if t.strip():
                    out.append((i + 1, t))
    d.close()
    return out


def main():
    for tag, root in DIRS:
        files = sorted(glob.glob(os.path.join(root, "*.pdf")))
        if not files:
            print("== %s: 无输出（跳过）" % tag)
            continue
        total = 0
        changes = []
        for p in files:
            name = os.path.basename(p)
            for pno, text in rows(p):
                total += 1
                got = casing.fix_units(text)
                if got != text:
                    changes.append((name, pno, text, got))
        print("\n== %s：%d 个文件 %d 条文本" % (tag, len(files), total))
        print("   被改动 %d 条" % len(changes))
        for name, pno, a, b in changes[:20]:
            print("   %-22s p%-2d\n      %r\n   -> %r" % (name[:22], pno, a, b))

    # 单独盯「看起来像单位但不是」的形态，确认没被误伤
    print("\n== 误伤检查：这些形态必须原样不动 ==")
    probes = ["2H", "2A", "2T", "2M", "M8×30", "DN50", "Q235", "2Mm3"]
    for p in probes:
        print("   %-8s -> %s" % (p, "不动" if casing.fix_units(p) == p else "【被改了 %r】" % casing.fix_units(p)))


if __name__ == "__main__":
    main()
