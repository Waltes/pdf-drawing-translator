# -*- coding: utf-8 -*-
"""
数值密集句「原样返回」的成因探测。

待办第 2 项：RFQ 里有 5 条数值密集的句子被判「未译」，日志里记的是
「模型自己原样返回」22 次。这句话有两种完全不同的原因，处理方式也相反：

  A. 模型真的不译 —— 它把这些行当成规格/代号，按第 5 条原样照抄。
     对策是提示词（把「这一行也要翻，只译普通名词」写进 problem 反馈）。
  B. 模型译了，是我们自己的解析/校验把它丢了 —— JSON 条数对不上、
     数字保真校验误判、换算复算把值改坏。
     对策是本地代码，跟提示词无关。

不做这一步就去调提示词，等于对着症状开药。本脚本把原始应答打出来，
直接看模型到底回了什么。

配置来源：%APPDATA%\\PDFDrawingTranslator\\config.bak.json（只读，不改）
成本：一次批量调用，约 10 条。

用法：
    py -3.14 _probe_dense.py [drawing|general]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.translate import DOC_DRAWING, DOC_GENERAL, Translator

BAK = os.path.join(os.environ["APPDATA"], "PDFDrawingTranslator",
                   "config.bak.json")

# 原文取自桌面 DES-FFW-40-C_RevC_RFQ.pdf，由 extract_groups + build_paragraphs
# 拼出的真实段落（不是手写样本）：这几条正是复核清单里挂着的「未译」。
ITEMS = [
    "Rubber, black, compression molded, 2:1 beveled edges on 3 sides",
    "Q235B / A36, 15.875 mm (or 16 mm)",
    "1.15–1.25 g/cm³. Model assumes 1.20",
    "15.875 mm (5/8 in) Q235B or ASTM A36 plate. 16 mm metric plate is "
    "acceptable (Section 4)",
    "48 × 40 in (1219 × 1016 mm) 4-way block pallet with full bottom deck, "
    "ISPM-15 heat-treated and stamped. Stringer pallets without bottom "
    "boards are not accepted",
    "54 units, about 1,002 kg (2,210 lb) gross, about 486 mm (19.1 in) tall",
    "The body is compression molded around the plate and dowel in one shot. "
    "Rubber flows through the 8 lock holes and holds the plate in place "
    "mechanically, so the steel needs no blasting, primer or bonding agent.",
]


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else "drawing"
    doc_type = DOC_GENERAL if kind == "general" else DOC_DRAWING
    cfg = json.load(open(BAK, encoding="utf-8"))
    tr = Translator(cfg)
    tr.set_direction("en", "zh", units="metric", doc_type=doc_type,
                     save=False)
    print("接口 %s / %s  doc_type=%s"
          % (cfg["llm"].get("provider"), cfg["llm"].get("model"), doc_type))

    payload = [{"id": i, "text": t, "target": "中文"}
               for i, t in enumerate(ITEMS)]
    messages = [{"role": "system", "content": tr._system_prompt()},
                {"role": "user",
                 "content": json.dumps(payload, ensure_ascii=False)}]
    content, usage = tr.llm.chat(messages, max_tokens=4096)
    print("\n--- 原始应答 ---\n" + (content or "")[:4000])

    got = tr._parse_llm_json(content, len(ITEMS))
    print("\n--- 解析结果（%d/%d 条）---" % (sum(1 for g in got if g), len(ITEMS)))
    for i, t in enumerate(ITEMS):
        val = (got[i] or "").strip()
        if not val:
            print("[空] %s" % t[:60])
            continue
        same = val == t.strip()
        ok = tr._valid_translation(t, val, "zh")
        print("[%s%s] %s" % ("原样" if same else "译出",
                             "" if ok else " 但质检拒", val[:110]))


if __name__ == "__main__":
    main()
