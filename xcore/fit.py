"""
单元格「显示完整」处理（2026-11-29 Walter 截图反馈后新增）。

问题：中文翻成长英文后，列宽不够、又没开自动换行时，文字左右两边都会被裁
（截图里 "rizontal Pull Fo"、"Vertical Pull Forc"），内容显示不全。

口径：这种情况下要换行或拉伸单元格，保证内容显示完整。本版选
「自动换行 + 按折行数给足行高」：

- 不开拉伸列宽：改一列会牵动整列所有行和打印分页，破坏面比抬高一行大；
- 不插硬换行符：那会改单元格内容，影响查找匹配、公式引用、下拉选项；
- 不依赖 Excel 自动撑高：合并单元格不会触发自动行高，且本机没有 Excel
  渲染环境可验证，所以行高由这里算出来写死，合并格也一定显示得下；
- 只处理真正放不下的格，放得下的一律不碰，避免整张表被无谓改一遍。

所有改动都可在清单「显示处理」列追溯。开关关闭时只提示复核、不改任何格式。
"""

import math
import unicodedata
from copy import copy

from openpyxl.utils import get_column_letter

# Excel 未设置列宽时的默认宽度（字符数），以及默认行高（磅）。
DEFAULT_COL_WIDTH = 8.43
DEFAULT_ROW_HEIGHT = 15.0
DEFAULT_FONT_PT = 11.0

# 判断「放不下」时留的余量：列宽单位约等于默认字体（11 磅）下数字 0 的宽度，
# 字体、边距、中英混排都有误差，宁可多折一行也不要裁字。
FIT_MARGIN = 0.9

# 估算折行数时再收紧一档。英文是按单词折行的，实际行数常比「总宽度 ÷ 列宽」
# 算出来的多；字号大于默认字体时，一列能放下的字符也更少（见 usable_width）。
LINE_MARGIN = 0.8

# 单行文字约占字号的 1.4 倍行距，再加一点上下边距。
LINE_FACTOR = 1.4
LINE_PADDING = 4.0

# Excel 行高上限 409.5 磅，超长文本要截到合法值，不能写出打不开的文件。
MAX_ROW_HEIGHT = 409.0

# 用户改了译文字体后，列宽估算要再收紧一档。列宽单位基于默认字体里数字 0
# 的宽度，等线、Arial Narrow、思源黑体的字宽差别很大；本机没有 Excel 渲染
# 环境可实测，也没有可靠的字体度量库，所以统一按 0.88 折算——宁可多给
# 一行行高，也不能让换了字体的长译文被裁掉。
FONT_WIDTH_SAFETY = 0.88

# 清单里给最终用户看的两种说明，不出现内部字段名。
ACTION_DONE = "已自动换行并加高行"
ACTION_RISK = "译文较长，请打开 Excel 确认这一格显示完整"


def display_width(text):
    """Excel 显示宽度粗算：中文全角按 2 个半角单位，其余按 1。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in str(text))


def _merged_span_map(ws):
    """
    预建「坐标 → (起始列, 结束列)」映射，避免在循环里反复遍历合并区域。
    用坐标字符串拼，不走 iter_rows —— 那会在 _cells 里凭空造出空单元格。
    """
    spans = {}
    for rng in ws.merged_cells.ranges:
        pair = (rng.min_col, rng.max_col)
        for row in range(rng.min_row, rng.max_row + 1):
            for col in range(rng.min_col, rng.max_col + 1):
                spans["%s%d" % (get_column_letter(col), row)] = pair
    return spans


def _column_width(ws, col):
    """取某列宽度；没设过就用 Excel 默认值。"""
    dim = ws.column_dimensions.get(get_column_letter(col))
    return float(dim.width) if dim and dim.width else DEFAULT_COL_WIDTH


def available_width(ws, cell, merged=None):
    """
    该格实际能用来显示文字的宽度。

    跨列合并的格（截图里常见）可用宽度是所跨所有列之和，只看左上角那一列
    会把 B2:C2 误判成放不下、把行高算得离谱。
    """
    if merged is None:
        merged = _merged_span_map(ws)
    span = merged.get(cell.coordinate)
    if span:
        return sum(_column_width(ws, c) for c in range(span[0], span[1] + 1))
    return _column_width(ws, cell.column)


def usable_width(width, font_pt=DEFAULT_FONT_PT, margin=FIT_MARGIN,
                 width_factor=1.0):
    """
    一行真正能放下的显示单位数。

    列宽是「默认 11 磅字体下数字 0 的个数」，字号越大能放的越少，
    所以按 11 / 实际字号 缩放。margin 用来留边距与折行误差。
    width_factor 是译文字体变化后的额外收紧系数，见 FONT_WIDTH_SAFETY。
    """
    scale = DEFAULT_FONT_PT / max(float(font_pt or DEFAULT_FONT_PT), 1.0)
    return max(1.0, width * margin * scale * width_factor)


def needs_wrap(text, width, font_pt=DEFAULT_FONT_PT, width_factor=1.0):
    """文字宽度超过可用宽度 = 放不下 = 需要处理。"""
    return bool(str(text).strip()) and display_width(text) > usable_width(
        width, font_pt, FIT_MARGIN, width_factor)


def lines_needed(text, width, font_pt=DEFAULT_FONT_PT, width_factor=1.0):
    """按可用宽度估算折行数，至少 1 行；这里用更保守的余量。"""
    return max(1, math.ceil(display_width(text) / usable_width(
        width, font_pt, LINE_MARGIN, width_factor)))


def _font_pt(cell):
    """取字号；默认字体没写 sz 时按 11 磅算。"""
    try:
        return float(cell.font.sz) if cell.font and cell.font.sz else DEFAULT_FONT_PT
    except (TypeError, ValueError):
        return DEFAULT_FONT_PT


def apply(ws, targets, *, enabled=True, width_factor=1.0):
    """
    处理一张表里写回过的格，返回 {单元格坐标: 清单说明}。

    targets 是 [(cell, 写回后的文本), ...] —— 用写回后的文本算，才是客户
    真正会看到的宽度。enabled=False 时一个字节的格式都不改，只返回风险提示。
    width_factor 由调用方在译文字体变化时传入，收紧可用宽度估算。

    同一行有多个格放不下时，取所需行高的最大值，一次设好，避免后一个
    覆盖前一个。原行高固定时不降低它（版式不塌），只往上抬。
    """
    merged = _merged_span_map(ws)
    actions = {}
    needed_by_row = {}

    for cell, text in targets:
        # 公式格、非文本格都不在这里处理。调用方本来就不会把它们放进 targets，
        # 这里再挡一道，防止以后改调用方时把公式的显示格式改坏。
        if cell is None or cell.data_type == "f" or not isinstance(text, str):
            continue
        width = available_width(ws, cell, merged)
        font_pt = _font_pt(cell)
        if not needs_wrap(text, width, font_pt, width_factor):
            continue

        if not enabled:
            actions[cell.coordinate] = ACTION_RISK
            continue

        # 只改 wrap_text，水平/垂直对齐、缩进、旋转等原样保留。
        # 译文格的字体与左对齐由 engine._apply_output_style 统一设置，
        # 这里不重复改，免得两处写同一份 alignment 互相覆盖。
        alignment = copy(cell.alignment)
        alignment.wrap_text = True
        cell.alignment = alignment

        lines = lines_needed(text, width, font_pt, width_factor)
        needed = lines * font_pt * LINE_FACTOR + LINE_PADDING
        row = cell.row
        needed_by_row[row] = max(needed_by_row.get(row, 0.0), needed)
        actions[cell.coordinate] = ACTION_DONE

    # 写死行高，不赌 Excel 自动撑高（合并格不会触发自动行高）。
    # 设 height 会让 openpyxl 自动带 customHeight="1"，无需手动设只读属性。
    for row, needed in needed_by_row.items():
        dim = ws.row_dimensions[row]
        base = float(dim.height) if dim.height else DEFAULT_ROW_HEIGHT
        dim.height = round(min(MAX_ROW_HEIGHT, max(base, needed)), 2)

    return actions
