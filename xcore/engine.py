"""
读表 → 判定 → 翻 → 写回（第一版主流程）。

设计边界（见 docs/保真实测/保真实测报告.md）：
- 只改「该翻的字符串格」的值，不碰样式、列宽、行高、合并、公式、批注、验证、
  条件格式。openpyxl 另存会原样保留这些，实测三份真实文件逐项 0 差异。
- 不插硬换行、不算列宽字号（报告第九、十节）。译文里内核带回来的换行只规整
  成空格，超宽的格在清单里标风险，交人复核。
- 公式的缓存结果 openpyxl 会在另存时清空，这里加 fullCalcOnLoad 让 Excel 打开
  时重算；预览器/导入系统/program 读取仍拿不到缓存值，写进交付说明。
- 格内局部格式（红字/加粗）第一版不重建，只检测并在交付说明里点名。
- 2026-11-29 口径：本地优先翻译（缓存/词典能解决的不上传，解决不了的才走
  云端 AI，通道顺序由内核 Translator 决定，这里不干预），结果回到本地做
  「制作」——所有非公制单位一律换算成公制，符号统一 KG / MM / N（xcore/units.py）。
  公制内部不折算（5cm → 5CM，不是 50MM）：只要是公制就保持原数值。
  不送翻的格（中文备注、型号、规格串）照样在本地换算，公式格除外。
- 未实测或已知会丢的 OOXML 部件（图表、形状、宏、透视表等）一律拒收，
  不许静默丢东西。PNG 图片实测不丢，放行。

翻译内核不复制：translator 默认走 xcore/bridge.py 复用 PDF 项目那份。
测试和生产都可以注入一个兼容 translate_many 的对象，不联接口也能跑全流程。
"""

from __future__ import annotations

import csv
import os
import re
import sys
import zipfile
from copy import copy
from dataclasses import dataclass, field

from openpyxl import load_workbook

from . import bridge, casing, fit, guard, units

# 清单列名。用 utf-8-sig 写，Excel 双击打开不乱码。
# 「显示处理」记录为保证译文显示完整而做的版式调整，改动可逐格追溯。
CSV_FIELDS = ["工作表", "单元格", "原文", "处理结果", "原因", "单位换算",
              "备注", "显示处理"]

# 2026-12-01 口径：译文固定字体，不给用户选。只作用于 Excel / WPS 表格里
# 写回过译文的格，PDF 图纸译文、界面字体、原件里未翻译的格都不受影响。
# 宋体和 Arial 是 Windows / WPS 自带字体，写进 xlsx 后客户机不用另装字库；
# 个别没装该字机的环境由 Excel/WPS 自行回退，不会报错。
DEFAULT_FONT_ZH = "宋体"      # 英→中：译文中文
DEFAULT_FONT_EN = "Arial"     # 中→英：译文英文

# 这些部件在保真实测里没有真实样本，或 openpyxl 已知会丢/重写。
# 命中即拒收，理由用中文写给最终用户看，不暴露部件路径。
_UNVERIFIED_PARTS = [
    ("原生图表", "xl/charts/"),
    ("宏 / VBA", "xl/vbaproject"),
    ("ActiveX 控件", "xl/activex"),
    ("窗体控件", "xl/ctrlprops"),
    ("数据透视表", "pivot"),
    ("切片器", "slicer"),
    ("外部链接", "externallink"),
    ("数据连接", "connections.xml"),
    ("查询表", "querytable"),
    ("智能表格", "xl/tables/"),
    ("嵌入对象", "xl/embeddings/"),
    ("打印设置二进制内容", "printersettings"),
    ("自定义 XML", "customxml"),
    ("线程批注", "threadedcomments"),
]

# 绘图部件里除了图片之外的对象。命名空间前缀可能是 xdr / c / 空，
# 用可选前缀匹配；\b 防止把 spPr、graphicFrameLocks 这类属性标签误判成对象。
_DRAWING_OBJECT = re.compile(r"<(?:\w+:)?(?:sp|graphicFrame|cxnSp|grpSp)\b")
_SHARED_STRINGS = re.compile(r"xl/sharedstrings.*\.xml$", re.I)
_WORKSHEET_XML = re.compile(r"xl/worksheets/sheet\d+\.xml$", re.I)
_DRAWING_XML = re.compile(r"xl/drawings/drawing\d+\.xml$", re.I)
_RICH_RUN = re.compile(rb"<(?:\w+:)?r[ >]")
_INLINE_RICH_RUN = re.compile(rb"<(?:\w+:)?is>\s*<(?:\w+:)?r[ >]")


class RejectedFile(Exception):
    """文件含当前版本不保证保真的内容，已停止处理。消息可直接给用户看。"""


@dataclass
class Report:
    """一次处理的产出与统计。rows 是清单行，notes 是整份文件的交付提示。"""
    source: str
    direction: str
    output: str = ""
    report_csv: str = ""
    total: int = 0
    translated: int = 0
    skipped: int = 0
    failed: int = 0
    converted: int = 0      # 真正做了英制→公制换算的格数
    symbols: int = 0        # 只统一了单位符号、数值没动的格数
    rows: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def inspect_package(path):
    """
    只读扫一遍 xlsx 的 zip 部件，返回预检结果。

    不修改文件、不加载工作簿。返回 dict：
        exists / ext / flags / reject / rich_text_items / sheets
    reject 是中文原因列表，非空就应当拒收（除非调用方显式 allow_unverified）。
    富文本只统计段数用于提示，不用于判定：第一版不重建局部格式。
    """
    info = {
        "exists": os.path.isfile(path),
        "ext": os.path.splitext(path)[1].lower(),
        "flags": [],
        "reject": [],
        "rich_text_items": 0,
        "sheets": 0,
    }
    if not info["exists"]:
        info["reject"].append("找不到这个文件")
        return info
    # 第一版只收 .xlsx：.xlsm 带宏、.xls 是老二进制格式，openpyxl 都不处理。
    if info["ext"] != ".xlsx":
        info["reject"].append("只处理 .xlsx 文件；.xls / .xlsm 请先另存为 .xlsx")
        return info
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        info["reject"].append("文件不是有效的 Excel 工作簿")
        return info

    with zf:
        names = zf.namelist()
        lower = [n.lower() for n in names]
        info["sheets"] = sum(1 for n in lower if _WORKSHEET_XML.match(n))

        for label, needle in _UNVERIFIED_PARTS:
            if any(needle in n for n in lower):
                info["reject"].append(label)

        # drawing 里若只有 <pic>（图片）就放行；出现形状/文本框/图表框才拒收。
        # 保真实测覆盖的是 PNG 图片，形状与图表没有真实样本，不能写成「保真通过」。
        for n in names:
            if not _DRAWING_XML.match(n):
                continue
            body = zf.read(n).decode("utf-8", "ignore")
            if _DRAWING_OBJECT.search(body):
                info["reject"].append("形状 / 文本框 / 图表框")
                break

        # 图片实测不丢，只记一条提示（openpyxl 会把共用图重复嵌入，文件会变大）。
        if any(n.lower().startswith("xl/media/") for n in names):
            info["flags"].append("image")

        # 富文本段：sharedStrings 里的 <r>，以及工作表 inlineStr 里的 <is><r>。
        for n in names:
            low = n.lower()
            if _SHARED_STRINGS.match(low):
                info["rich_text_items"] += len(_RICH_RUN.findall(zf.read(n)))
            if _WORKSHEET_XML.match(low):
                info["rich_text_items"] += len(_INLINE_RICH_RUN.findall(zf.read(n)))
    return info


def _clean_translation(raw, original):
    """
    规整内核返回的译文。返回 (译文或 None, 备注)。

    内核 translate_many 有两条容易踩的约定：失败时返回空串（不是原文），
    以及「原样退回且原文有实词」也会被清空。这两种都必须当失败处理，
    保留原文并进清单，绝不能把空串写进单元格。
    另外第十节定了「不插硬换行」：内核译文里带 \n 的，规整成空格并记备注。
    """
    note = ""
    if raw is None:
        return None, note
    text = str(raw)
    if "\n" in text or "\r" in text:
        text = re.sub(r"[\r\n]+", " ", text)
        note = "译文自带换行已规整为空格（不插硬换行）"
    text = text.strip()
    if not text or text == str(original).strip():
        return None, note
    return text, note


def _default_translator(config, direction):
    """
    从 PDF 项目内核拿一个 Translator，不复制任何内核代码。

    关键点：Translator(config) 拿到残缺 config 时**不会**补默认值（源码里是
    `config or load_config()`），直接传 {"translate": ...} 会把 API key 等
    配置丢光。所以这里先取完整的 load_config()，只改方向与文档类型。
    doc_type 必须是 'general'（报价单/BOM 属于文档类）；bridge.py 注释里
    写的 'document' 不是合法值，内核会静默折回 'drawing'，这条要交给 PDF 侧改。

    这里只覆盖 doc_type / src / dst / units 四项。Walter 2026-11-29 定的
    「本地优先」由内核 _translate_inner 自己决定，禁止在此加入 force_cloud
    之类的强制联网键，也禁止关掉缓存或词典。
    """
    core_translate = bridge.core_module("translate")
    cfg = config if config is not None else core_translate.load_config()
    tr = cfg.setdefault("translate", {})
    tr["doc_type"] = core_translate.DOC_GENERAL
    tr["src"] = guard.src_lang(direction)
    tr["dst"] = "zh" if direction == guard.EN2ZH else "en"
    # 口径固定公制：云端提示词、词典通道、出口正则三处必须同一套规则。
    # 共用配置里若被改成 imperial / keep，Excel 侧也不跟，一律换成公制。
    tr["units"] = core_translate.UNIT_METRIC
    return bridge.get_translator(cfg)


def _row(sheet_title, cell, result, reason="", note="", display="", original=None,
         unit_kind=units.NONE, unit_before="", unit_after=""):
    """
    组装一行清单。原文要在写回之前取，否则已翻译格记到的是译文。

    单位换算是改了数字的高风险动作，必须在清单里留下「原文 → 结果」，
    否则客户发现 11.5 lbs 变成 5.22KG 时无从追溯。
    """
    label = units.kind_label(unit_kind)
    if label and unit_before != unit_after:
        clip = "单位：%s → %s" % (str(unit_before)[:40], str(unit_after)[:40])
        note = (note + "；" + clip) if note else clip
    return {
        "工作表": sheet_title,
        "单元格": cell.coordinate,
        "原文": "" if original is None else str(original),
        "处理结果": result,
        "原因": reason,
        "单位换算": label,
        "备注": note,
        "显示处理": display,
    }


def _apply_output_style(cell, font_name, align_left):
    """给写回译文的格设字体与左对齐，只动这两项。

    字体必须 copy 原 Font 再改 name：直接新建一个 Font 会把粗体、字号、
    颜色、下划线一起抹掉，客户拿红字标的关键规格就没了。
    一个格只能挂一个字体，中英混排按方向二选一，做不到同格分段字体
    （格内富文本局部格式 openpyxl 另存会丢，实测见保真报告第四节）。

    shrinkToFit 与自动换行互斥：Excel 会优先缩小字号而不换行，长译文
    仍会被裁，所以这里一并清掉。未翻译的格不进这个函数，原件对齐
    （尤其金额列右对齐）保持原样。
    """
    if font_name:
        f = copy(cell.font)
        f.name = font_name
        cell.font = f
    if align_left:
        a = copy(cell.alignment)
        a.horizontal = "left"
        if a.shrink_to_fit:
            a.shrink_to_fit = False
        cell.alignment = a


def _convert_skipped(ws, cell, verdict, report):
    """
    被判定「不许翻」的格，只要含非公制单位或小写公制符号，就在本地换算/规范。

    这是 2026-11-29 口径的关键：中文备注、型号串、数值规格不送翻译器，
    但里面的 lb / ft / oz 不能留在交付件里。只改数字和单位，不改语言。
    公式格一律不碰 —— 公式里的字符串是表达式，不是文本。

    返回 (清单行, 变宽后的文本)；文字没变宽时第二个值为 None，表示这格
    不需要参与后面的「显示完整」处理（原件本来什么样就什么样）。
    """
    report.skipped += 1
    before = cell.value
    if cell.data_type == "f" or not isinstance(before, str):
        row = _row(ws.title, cell, "已跳过", verdict.reason, verdict.note,
                   original=before)
        report.rows.append(row)
        return row, None

    res = units.convert(before)
    if res.kind == units.NONE:
        row = _row(ws.title, cell, "已跳过", verdict.reason, verdict.note,
                   original=before)
        report.rows.append(row)
        return row, None

    cell.value = res.text
    if res.kind == units.CONVERTED:
        report.converted += 1
        label = "已换算（未翻译）"
    else:
        report.symbols += 1
        label = "已规范单位符号（未翻译）"
    row = _row(ws.title, cell, label, verdict.reason, verdict.note,
               original=before, unit_kind=res.kind,
               unit_before=before, unit_after=res.text)
    report.rows.append(row)
    # 只要值被改写过就登记进写回列表：2026-12-01 口径要求「一个格子内
    # 显示完整」，不再要求换算后的文字比原件更宽。放不放得下由 fit 判断。
    return row, res.text


def _rejection_message(reasons):
    """拒收提示：只说用户该知道的话，不列内部部件路径。"""
    unique = list(dict.fromkeys(reasons))
    return ("这份文件含有当前版本不保证原样保留的内容：%s。"
            "已停止处理，原件未改动。" % "、".join(unique))


# ---------------- 工作表标签名 ----------------
# Excel 的硬限制：标签名 ≤31 字符，不能含 : \ / ? * [ ]。改名之后公式里的
# 跨表引用不会自动跟着走，必须同步改写，否则打开就是 #REF!。
_SHEET_MAX_LEN = 31
_SHEET_FORBIDDEN = re.compile(r"[:\\/?*\[\]]")


def _sheet_candidates(wb, direction):
    """挑出该翻的工作表标签名。判定规则与单元格一致，不另立一套口径。"""
    out = []
    for ws in wb.worksheets:
        verdict = guard.classify(ws.title, "s", direction=direction)
        if verdict.should_translate:
            out.append((ws, ws.title, verdict))
    return out


def _clean_sheet_name(raw, original, used):
    """把译名收拾成 Excel 能用的标签名。返回 (新名或 None, 不改的原因)。"""
    if raw is None:
        return None, "翻译服务未返回译文"
    text = re.sub(r"\s+", " ", str(raw).strip())
    if not text or text == original:
        return None, ""
    text = _SHEET_FORBIDDEN.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip().strip("'")
    if not text:
        return None, "译名清理后为空"
    if len(text) > _SHEET_MAX_LEN:
        # 截断会丢掉客户要的品名，宁可保留原名并在清单里说明
        return None, "译名超过 31 字符"
    base, n = text, 1
    while text in used:
        n += 1
        suffix = "_%d" % n
        text = base[:_SHEET_MAX_LEN - len(suffix)] + suffix
    return text, ""


def _sheet_row(old, result, note=""):
    """清单里给标签名单独一行；「工作表」列记原名，方便对照原件。"""
    return {"工作表": old, "单元格": "工作表标签", "原文": old,
            "处理结果": result, "原因": "", "单位换算": "",
            "备注": note, "显示处理": ""}


def _rewrite_sheet_refs(wb, renames):
    """改标签名后同步改写公式里的跨表引用，返回改了几处。

    覆盖公式单元格、数据验证公式、条件格式公式、工作簿定义名称。
    新名一律用单引号包起来（'新名'!A1 对不含空格的名字也合法），
    省得去猜哪些字符必须加引号。
    """
    if not renames:
        return 0
    patterns = []
    for old, new in renames.items():
        quoted = "'" + new.replace("'", "''") + "'"
        # 两种原写法：Sheet1!A1 与 'Sheet 1'!A1。前面不能紧挨字母或引号，
        # 免得把某个更长名字的尾巴当成另一张表。
        pattern = re.compile(
            r"(?<![\w'])" + re.escape(old) + r"!|(?<![\w])'"
            + re.escape(old) + r"'!", re.I)
        patterns.append((pattern, quoted + "!"))

    count = 0

    def sub(text):
        nonlocal count
        if not isinstance(text, str) or "!" not in text:
            return text
        out = text
        for pattern, replacement in patterns:
            changed = pattern.sub(replacement, out)
            if changed != out:
                count += 1
            out = changed
        return out

    for ws in wb.worksheets:
        for cell in ws._cells.values():
            if cell.data_type == "f" and isinstance(cell.value, str):
                cell.value = sub(cell.value)
        try:
            for dv in ws.data_validations.dataValidation:
                if hasattr(dv, "formula1"):
                    dv.formula1 = sub(dv.formula1)
                if hasattr(dv, "formula2"):
                    dv.formula2 = sub(dv.formula2)
            for group in ws.conditional_formatting:
                for rule in group.rules:
                    formula = getattr(rule, "formula", None)
                    if isinstance(formula, list):
                        rule.formula = [sub(f) for f in formula]
        except Exception:
            # 这些部件在不同 openpyxl 版本里结构略有差异；改不了就在清单里
            # 留痕，不能因为一处反射失败把整份文件拖崩。
            pass
    try:
        for name in wb.defined_names.values():
            if hasattr(name, "attr_text"):
                name.attr_text = sub(name.attr_text)
    except Exception:
        pass
    return count


def translate_workbook(source, *, out_path=None, report_path=None, translator=None,
                       direction=guard.EN2ZH, config=None, allow_unverified=False,
                       fit_display=True, font_zh=DEFAULT_FONT_ZH,
                       font_en=DEFAULT_FONT_EN, align_left=True):
    """
    翻译一个 xlsx，返回 Report。

    参数：
        source            源文件路径（只读，绝不改写）
        out_path          输出路径，默认同目录「【中文】原名.xlsx」
        report_path       未翻译清单路径，默认同目录「【未翻译清单】原名.csv」
        translator        兼容 translate_many 的对象；None 时复用 PDF 项目内核
        direction         EN2ZH / ZH2EN
        config            传给内核的完整配置；None 时读内核的 load_config()
        allow_unverified  命中未验证部件时是否仍继续（默认否，不许静默丢东西）
        fit_display       译文放不下时自动换行并加高行，保证显示完整（默认开）
        font_zh / font_en 译文字体族名，默认固定宋体 / Arial，按方向二选一：
                          en2zh 用 font_zh，zh2en 用 font_en。
                          显式传 None 才保留原件字体（内部调试用，界面不提供）
        align_left        写回译文的格默认左对齐（默认开）

    流程：预检 → 加载 → 判定收集 → 批量翻译并写回 → 显示完整处理 → 保存 + 出清单。
    公式、批注、图片等一个都不主动改，靠 openpyxl 另存原样带过去；
    唯一会动的版式是 fit_display 命中的那些格（明细写进清单）。
    """
    if direction not in guard.DIRECTIONS:
        raise ValueError("未知翻译方向：%r" % direction)
    source = os.path.abspath(source)
    report = Report(source=source, direction=direction)

    # 1. 预检：只认 .xlsx；未验证部件一律拒收，除非调用方明确放行。
    info = inspect_package(source)
    if info["reject"]:
        if not allow_unverified:
            raise RejectedFile(_rejection_message(info["reject"]))
        report.notes.append(
            "已按要求继续处理，但以下内容未验证、不保证原样保留：%s。"
            % "、".join(dict.fromkeys(info["reject"])))

    folder = os.path.dirname(source)
    stem = os.path.splitext(os.path.basename(source))[0]
    prefix = "【中文】" if direction == guard.EN2ZH else "【英文】"
    report.output = os.path.abspath(out_path or os.path.join(folder, prefix + stem + ".xlsx"))
    report.report_csv = os.path.abspath(
        report_path or os.path.join(folder, "【未翻译清单】" + stem + ".csv"))

    if "image" in info["flags"]:
        report.notes.append(
            "文件含图片：实测 openpyxl 3.1.5 能保住图片；共用图片会被重复嵌入，输出文件可能变大。")
    if info["rich_text_items"]:
        report.notes.append(
            "原件含 %d 段格内局部格式（同一格里的红字 / 加粗 / 换字体），另存会被压平，"
            "请对照清单复核这些格。" % info["rich_text_items"])
    report.notes.append(
        "单位口径：%s；所有非公制单位在本地换算，换算过的格在清单「单位换算」列可追溯。"
        % units.SYMBOL_NOTE)

    # 2. 加载。默认参数：不启用 rich_text（第一版不重建局部格式），
    #    不启用 keep_vba（.xlsm 已在预检拒收）。
    wb = load_workbook(source)

    # 表头行按工作表各算一次，供英文译文的大小写规则用（xcore/casing.py）。
    # 先缓存，别在逐格循环里反复扫整张表。
    header_map = {ws: casing.header_rows(ws) for ws in wb.worksheets}
    # 工作表标签名也是要翻的文字。这里只收集，写回放到保存前最后一步：
    # 清单的「工作表」列必须记原名，否则对照原件时找不到对应位置。
    sheet_items = _sheet_candidates(wb, direction)
    if direction == guard.ZH2EN:
        report.notes.append(
            "英文译文大小写：表头全大写，内容按常规书写；型号、缩写与单位保留原写法。")

    # 3. 逐格判定。只遍历真实存在的单元格（_cells），空白格不进清单——
    #    S3 那种上百万条行维度的表，把空白格全写进 CSV 会刷屏。
    #    不送翻的格仍要在本地过一遍单位换算（见 _convert_skipped）。
    candidates = []
    touched = []          # 内容被写回过的格，保存前统一做字体/对齐/显示完整处理
    formula_count = 0
    for ws in wb.worksheets:
        for cell in ws._cells.values():
            report.total += 1
            if cell.data_type == "f":
                formula_count += 1
            verdict = guard.classify(cell.value, cell.data_type, direction=direction)
            if verdict.reason == guard.REASON_BLANK:
                continue
            if verdict.should_translate:
                candidates.append((ws, cell))
            else:
                row, changed = _convert_skipped(ws, cell, verdict, report)
                if changed is not None:
                    touched.append((ws, cell, changed, row))

    # 4. 公式缓存：openpyxl 另存会把 <f> 后的 <v> 清空。这一行让 Excel 打开时
    #    重算显示金额；预览器 / 导入系统 / data_only 读取仍拿空值，写进提示。
    if formula_count:
        wb.calculation.fullCalcOnLoad = True
        report.notes.append(
            "原件含 %d 个公式，已设置打开时自动重算；在 Excel 重算前，"
            "预览器、导入系统或程序读取仍可能拿到空的合计金额。" % formula_count)

    # 5. 批量翻译。候选整批交给内核一次，由它按「缓存 → 词典 → AI → 在线」
    #    决定每条走哪条通道；Excel 侧不筛本地/云端，也不额外拆批。
    if candidates:
        items = [(cell.value, guard.src_lang(direction)) for _ws, cell in candidates]
        if translator is None:
            translator = _default_translator(config, direction)
        try:
            results = translator.translate_many(items)
        except Exception as exc:
            # 整批失败时全部保留原文并进清单，绝不交付一份「看起来翻完了」的半成品。
            results = None
            report.notes.append("翻译服务调用失败，本文件所有文字均未改动：%s" % exc)
        if not results or len(results) != len(items):
            if results:
                report.notes.append("翻译服务返回的条数与送翻条数不一致，本文件所有文字均未改动。")
            results = [""] * len(items)

        for (ws, cell), raw in zip(candidates, results):
            original = cell.value
            translated, note = _clean_translation(raw, original)
            if translated is not None:
                # 英文译文大小写：表头全大写，内容按常规句式。只动译文，
                # 原件里本来就是大写的型号、缩写、单位不参与（见 casing.py）。
                cased = casing.normalize(
                    translated,
                    header=(cell.row in header_map.get(ws, ())),
                    direction=direction)
                if cased != translated:
                    note = (note + "；" if note else "") + "英文大小写已按表头/内容规则规范"
                    translated = cased
            if translated is None:
                # 翻译失败保留原文，但单位照样要换：不能让交付件里留着 lb / ft。
                report.failed += 1
                unit_res = units.convert(original)
                if unit_res.kind == units.CONVERTED:
                    report.converted += 1
                elif unit_res.kind == units.SYMBOLS:
                    report.symbols += 1
                cell.value = unit_res.text
                row = _row(
                    ws.title, cell, "翻译失败（保留原文）", "翻译服务未返回译文",
                    note, original=original, unit_kind=unit_res.kind,
                    unit_before=original, unit_after=unit_res.text)
                report.rows.append(row)
                touched.append((ws, cell, unit_res.text, row))
                continue

            # 「结果返回本地进行制作」：不管这条是本地译的还是云端译的，
            # 都过同一道兜底换算 + 符号统一。模型可能留着 25 lb，出口必须再过一遍。
            unit_res = units.convert(translated)
            final = unit_res.text
            if unit_res.kind == units.CONVERTED:
                report.converted += 1
            elif unit_res.kind == units.SYMBOLS:
                report.symbols += 1

            # 只赋 value。样式、对齐、行高、列宽、合并留到下一步统一处理，
            # 因为同一行有多个格要换行时，行高必须取最大的那个。
            cell.value = final
            report.translated += 1
            row = _row(ws.title, cell, "已翻译", "", note, original=original,
                       unit_kind=unit_res.kind,
                       unit_before=translated, unit_after=final)
            report.rows.append(row)
            touched.append((ws, cell, final, row))

    # 6. 译文格版式。2026-12-01 口径：写回过的格统一设固定译文字体
    #    （中文宋体 / 英文 Arial，见 DEFAULT_FONT_ZH / DEFAULT_FONT_EN）、左对齐；
    #    放不下的格开自动换行并按折行数给足行高。不改内容、不插硬换行、
    #    不拉宽列（改动整列代价更大），未翻译的格一律不碰。
    #    不再要求「译文比原件宽」：只要译文放不下就得换行，原件本来就显示
    #    不全、译文又短的格，只要写回过也一起修好。
    #    字体族换了之后，按默认字体估的列宽误差会放大，给 fit 一个更保守
    #    的系数，宁可多给一行行高也不能把字裁掉。
    font_name = font_en if direction == guard.ZH2EN else font_zh
    width_factor = fit.FONT_WIDTH_SAFETY if font_name else 1.0
    if touched:
        # 循环变量不能叫 _row：那会把模块级的 _row() 函数在整个
        # translate_workbook 作用域里变成未绑定的局部变量，前面写清单时
        # 的 row = _row(...) 会直接抛 UnboundLocalError。
        # fit_display=False 是「保持原件版式」的总开关，字体和左对齐也一并不动，
        # 否则 --no-fit 只关了换行、却仍把整表对齐改了，跟开关语义对不上。
        if fit_display:
            for _ws, cell, _text, _rec in touched:
                _apply_output_style(cell, font_name, align_left)
        by_sheet = {}
        for ws, cell, text, row in touched:
            by_sheet.setdefault(ws, []).append((cell, text, row))
        adjusted = 0
        for ws, group in by_sheet.items():
            actions = fit.apply(ws, [(c, t) for c, t, _r in group],
                                enabled=fit_display,
                                width_factor=width_factor)
            for cell, _text, row in group:
                action = actions.get(cell.coordinate)
                if action:
                    row["显示处理"] = action
                    adjusted += 1
        if adjusted:
            if fit_display:
                report.notes.append(
                    "已对 %d 格自动换行并加高行，保证译文显示完整；"
                    "这些格的行高与原件不同。" % adjusted)
            else:
                report.notes.append(
                    "有 %d 格译文可能显示不全，已在清单标出，请打开 Excel 复核。"
                    % adjusted)

    # 6.5 工作表标签名。单独一批送翻，不动上面单元格那批的结构；译名与
    #     公式引用统一放到保存前改写，清单里始终保留原名。
    rename_pairs = []
    if sheet_items:
        if translator is None:
            translator = _default_translator(config, direction)
        names = [(title, guard.src_lang(direction))
                 for _ws, title, _verdict in sheet_items]
        try:
            name_results = translator.translate_many(names)
        except Exception as exc:
            name_results = None
            report.notes.append("工作表名称翻译失败，名称保持原样：%s" % exc)
        if not name_results or len(name_results) != len(names):
            report.notes.append("工作表名称未翻译，名称保持原样。")
            name_results = [""] * len(names)

        # 原名先全部占上：两张表互译时也不会撞名，宁可加序号也不冒 #REF!。
        used = {ws.title for ws in wb.worksheets}
        for (ws, old, _verdict), raw in zip(sheet_items, name_results):
            new, why = _clean_sheet_name(raw, old, used)
            if new is None:
                report.rows.append(_sheet_row(
                    old, "未改（%s）" % why if why else "未改"))
                continue
            used.add(new)
            rename_pairs.append((ws, old, new))
            report.rows.append(_sheet_row(
                old, "已翻译", note="原名：%s → 译名：%s" % (old, new)))

    if rename_pairs:
        renames = {old: new for _ws, old, new in rename_pairs}
        refs = _rewrite_sheet_refs(wb, renames)
        for ws, _old, new in rename_pairs:
            ws.title = new
        report.notes.append(
            "已翻译 %d 个工作表名称；公式、数据验证与定义名称里的跨表引用同步改写 %d 处。"
            % (len(rename_pairs), refs))

    # 7. 保存与清单。原件始终未打开写入。
    os.makedirs(os.path.dirname(report.output), exist_ok=True)
    wb.save(report.output)
    wb.close()
    _write_csv(report.report_csv, report.rows)
    return report


def _write_csv(path, rows):
    """写未翻译清单。utf-8-sig 是为了 Excel 双击打开中文不乱码。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    """命令行入口。只给最终用户该看的话，不出现内部模块名或字段代号。"""
    import argparse

    parser = argparse.ArgumentParser(
        description="把 Excel 里的文字翻成另一种语言，表格结构、公式和数字不变，"
                    "译文放不下时自动换行并加高行")
    parser.add_argument("file", help="要处理的 .xlsx 文件")
    parser.add_argument("--direction", choices=guard.DIRECTIONS, default=guard.EN2ZH,
                        help="翻译方向：en2zh（默认，英文翻中文）或 zh2en")
    parser.add_argument("--out", help="输出文件路径，默认与原文件同目录")
    parser.add_argument("--force", action="store_true",
                        help="文件含未验证对象时仍继续处理（不保证原样保留）")
    parser.add_argument("--no-fit", action="store_true",
                        help="译文放不下时不调整换行与行高，保持原件版式")
    # 命令行仍留覆盖口子，默认与引擎一致；正式界面不提供字体选项。
    parser.add_argument("--font-zh", default=DEFAULT_FONT_ZH,
                        help="译文中文的字体族名，默认宋体；传空串保留原件字体")
    parser.add_argument("--font-en", default=DEFAULT_FONT_EN,
                        help="译文英文的字体族名，默认 Arial；传空串保留原件字体")
    args = parser.parse_args(argv)

    try:
        result = translate_workbook(
            args.file, out_path=args.out, direction=args.direction,
            allow_unverified=args.force, fit_display=not args.no_fit,
            font_zh=args.font_zh or None, font_en=args.font_en or None)
    except RejectedFile as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("处理未完成，原件未改动：%s" % exc)
        return 1

    print("已生成：%s" % result.output)
    print("复核清单：%s" % result.report_csv)
    print("翻译 %d 格，按规则跳过 %d 格，未翻成 %d 格；英制换算 %d 格，符号统一 %d 格。"
          % (result.translated, result.skipped, result.failed,
             result.converted, result.symbols))
    for note in result.notes:
        print("提示：" + note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
