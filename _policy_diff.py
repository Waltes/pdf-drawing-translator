# -*- coding: utf-8 -*-
"""逐字对比两份 span dump，证明改动前后输出一致（或指出差在哪）。

用法：py -3.14 _policy_diff.py <before.json> <after.json>
"""
import json
import sys


def key(s):
    """排序键：先页码，再位置，最后内容。位置取整到 0.1pt，避免浮点抖动。"""
    b = s["bbox"]
    return (s["p"], round(b[1], 1), round(b[0], 1), s["text"])


def load(path):
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    return sorted(rows, key=key)


def main():
    a = load(sys.argv[1])
    b = load(sys.argv[2])

    print("改动前 %d 片段，改动后 %d 片段" % (len(a), len(b)))

    if len(a) != len(b):
        print("[!] 片段数量不同，直接列前后各 5 条供比对")
        for row in a[:5]:
            print("  前 p%-3d %-38r" % (row["p"], row["text"][:36]))
        for row in b[:5]:
            print("  后 p%-3d %-38r" % (row["p"], row["text"][:36]))
        return 1

    diffs = []
    for x, y in zip(a, b):
        for field in ("text", "font", "size", "bbox"):
            if x[field] != y[field]:
                diffs.append((x, y, field))
                break

    if not diffs:
        print("[零差异] 每一段的文字、字体、字号、坐标都完全一致")
        return 0

    print("[!] %d 处不同" % len(diffs))
    for x, y, field in diffs[:12]:
        print("  p%d 字段 %s" % (x["p"], field))
        print("    前 %r" % (x[field],))
        print("    后 %r" % (y[field],))
    if len(diffs) > 12:
        print("  …… 另有 %d 处" % (len(diffs) - 12))
    return 1


if __name__ == "__main__":
    sys.exit(main())
