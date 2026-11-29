# -*- coding: utf-8 -*-
"""用「确定性假翻译」跑整份文件，专测排版层有没有被改动。

为什么不用真翻译：翻译是实时调模型，同一份文件两次跑出来的措辞就不一样
（这个项目只有内存缓存、不落盘），拿真译文的 PDF 做逐字对比，比出来的是
模型抖动，不是代码差异。

这里把翻译层换成按源文 hash 生成的固定串：
  · 同样的输入永远得到同样的译文，两次运行唯一的变量就是排版代码；
  · 长度按中文字符数放大 2.6 倍、英文 1.15 倍，接近真实的中译英/英译中，
    该折行、该借宽、该缩字号的都会照常触发，不是把所有分支都绕过去。

用法：py -3.14 _policy_mock.py <源PDF> <输出PDF> <dump.json> [mode] [src] [dst]

必须显式给方向：全局配置写死在 zh→en，英文图纸不切方向会被当成同语种
整份跳过（实测 45 个目标全未译），那样零差异比的是「两边都没干活」。
"""
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from core import pdf_engine as PE
from core.translate import Translator, load_config


def dump_spans(pdf_path, dump_path):
    doc = pymupdf.open(pdf_path)
    rows = []
    for pno in range(doc.page_count):
        for b in doc[pno].get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                for s in l.get("spans", []):
                    t = s.get("text", "")
                    if not t.strip():
                        continue
                    rows.append({"p": pno + 1,
                                 "bbox": [round(v, 3) for v in s["bbox"]],
                                 "size": round(s.get("size", 0), 3),
                                 "font": s.get("font", ""),
                                 "text": t})
    doc.close()
    with open(dump_path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    return len(rows)


def fake_translate(text):
    """按源文 hash 造一段固定长度的假译文，同输入必同输出。"""
    h = hashlib.md5(text.encode("utf-8")).hexdigest()
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    ratio = 2.6 if cjk > len(text) * 0.3 else 1.15
    n = max(6, int(len(text) * ratio))
    base = (h * ((n // len(h)) + 2))[:n]
    return " ".join(base[i:i + 5] for i in range(0, len(base), 5))


def fake_batch(items):
    return [fake_translate(t) for t, _hint in items]


def make_policy(mode):
    try:
        from core import layout_policy as LP
    except ImportError:
        if mode != "default":
            print("[warn] 没有策略层，%s 退化成 default" % mode)
        return None
    if mode == "default":
        return None
    if mode == "nobleed":
        return LP.policy_for(None, None, allow_bleed_right=False)
    if mode == "nowrap":
        return LP.policy_for(None, None, allow_wrap=False)
    raise SystemExit("未知 mode: %s" % mode)


def main():
    src, out, dump = sys.argv[1], sys.argv[2], sys.argv[3]
    mode = sys.argv[4] if len(sys.argv) > 4 else "default"
    dst = sys.argv[6] if len(sys.argv) > 6 else "en"
    # 第 7 个参数 = 1 时打开复核：复核不过会打回定向重译，
    # 那条链走的是 _rewrite_record → plan_group / write_paragraph，
    # 跟主流程不是同一处代码，必须单独比一遍。
    verify = len(sys.argv) > 7 and sys.argv[7] == "1"
    policy = make_policy(mode)

    st = {}
    t0 = time.time()
    kw = dict(render_preview=False, translate_batch=fake_batch,
              scan_images=False, stats_out=st, unit_mode="metric",
              verify=verify, dst_lang=dst)
    if policy is not None:
        kw["policy"] = policy
    PE.process_pdf(src, out, None, **kw)

    n = dump_spans(out, dump)
    print("mode=%s  用时 %.1fs  片段 %d  目标 %s  译出 %s  未译 %d"
          % (mode, time.time() - t0, n, st.get("targets"),
             st.get("translated"), len(st.get("untranslated") or [])))


if __name__ == "__main__":
    main()
