"""
PDF 图纸翻译工具 —— 桌面窗口（macOS 风格界面）

用法：双击「启动.bat」，把 PDF 拖进窗口，点开始转换。

界面与逻辑的分工：
- ui_kit.py  负责长相：无边框窗口、圆角、毛玻璃、三色按钮、卡片、按钮
- core/      负责翻译和改 PDF
- 本文件      只做三件事：摆界面、转发用户操作、显示进度与花费

窗口为什么是无边框的：用户要 macOS 那种三色圆点标题栏。Tk 没有这个能力，
只能自己去系统标题栏、用 Canvas 重画一条。代价是拖动、缩放、最小化都要自己实现，
细节见 ui_kit.py 里的注释。
"""

import glob
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

# ===========================================================================
# 启动兜底（pythonw 没有控制台，出错必须自己找地方说）
# ===========================================================================
APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)

# 打包成 exe 之后，「程序目录」和「数据目录」不是同一个地方了：
# 装进 Program Files 时那里没有写权限，配置、缓存、日志都必须挪到 %APPDATA%。
# 具体规则见 core/paths.py 的说明。
try:
    from core.paths import APP_DIR as _APP_DIR
    from core.paths import DATA_DIR as _DATA_DIR
    from core.paths import RES_DIR, ensure_seed_files
except Exception:
    # core 目录缺失或损坏。这时候不能直接崩 —— 下面 _fatal 要能把原因说出来，
    # 所以先退回旧路径，让程序能走到报错那一步
    _APP_DIR = APP_DIR
    _DATA_DIR = os.path.join(APP_DIR, "data")
    RES_DIR = APP_DIR

    def ensure_seed_files():
        pass

LOG_PATH = os.path.join(_DATA_DIR, "启动错误.log")
ICON_ICO = os.path.join(RES_DIR, "icon.ico")     # 图标由 tools_make_icon.py 生成
ICON_PNG = os.path.join(RES_DIR, "icon.png")

for _name in ("stdout", "stderr"):
    if getattr(sys, _name, None) is None:
        try:
            setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))
        except Exception:
            pass


def _log_crash(exc_type, exc, tb):
    try:
        import datetime
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 60 + "\n")
            f.write(f"时间：{datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n")
            f.write(f"Python：{sys.version}\n")
            f.write(f"工作目录：{os.getcwd()}\n")
            f.write("".join(traceback.format_exception(exc_type, exc, tb)))
    except Exception:
        pass


def _tr(s):
    """
    启动早期的文案翻译。

    这些文字（启动失败、缺组件）出现在 main 之前，那时 i18n 可能还没导入成功 ——
    真的因为 core 目录缺失而起不来的时候，翻译层自己就是坏的。
    所以这里吞掉异常、退回原文：报错信息宁可只有中文，也不能因为翻译失败
    连「为什么起不来」都说不出来。
    """
    try:
        from core.i18n import T as _T
        return _T(s)
    except Exception:
        return s


def _popup(title, msg):
    """
    弹一个系统消息框给用户看结论（启动失败、自检报告）。

    自动化场景（命令行跑 --selftest、批量发版前验证）不该被模态框卡住：
    弹出后没人点「确定」，进程就一直挂着，脚本拿不到退出码。
    所以设 PDF_TRANSLATOR_NO_POPUP=1 时只打印不收口。
    """
    if os.environ.get("PDF_TRANSLATOR_NO_POPUP"):
        print(f"{title}: {msg}")
        return
    try:
        from ctypes import windll
        windll.user32.MessageBoxW(None, msg, title, 0x10)
    except Exception:
        try:
            print(f"{title}: {msg}")
        except Exception:
            pass


def _boot_title():
    """
    启动早期用的软件名。

    这条路跑在 core 还没导入成功的时候（正是它失败才走到这里），
    所以不能依赖 app_title() 那些已经导入好的模块。core.edition 只依赖
    标准库，正常情况下仍能导入；导不进来就退回通用版名字 ——
    这个对话框的作用是告诉用户「为什么打不开」，名字准不准是次要的。
    """
    try:
        from core import edition
        return edition.name(False)
    except Exception:
        return "PDF 图纸翻译"


def _fatal(msg):
    _log_crash(*sys.exc_info())
    _popup(_boot_title() + _tr(" · 启动失败"),
           msg + "\n\n" + _tr("详细信息已写入：") + f"\n{LOG_PATH}")
    sys.exit(1)


def _probe_tkinter(python_exe):
    """
    探测某个解释器能不能 import tkinter。

    只 import，不开窗口 —— 探测时要开窗口，用户屏幕上就会闪一下，
    试十来个候选就是闪十来下，比直接报错还难看。
    """
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run([python_exe, "-c", "import tkinter"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=20, creationflags=flags)
        return r.returncode == 0
    except Exception:
        return False


def _tkinter_candidates():
    """
    列出本机所有「可能带 tkinter」的 Python 解释器，按可信度排序。

    为什么需要这一步：Windows 上双击 .py 走的是文件关联的那个解释器。
    精简版、Microsoft Store 版、各种工具自带的便携 Python 都不带 tkinter，
    而机器上往往另有一个完整安装（python.org 版）。用户并不知道自己被哪个
    解释器接管了，看到「请重新安装 Python 并勾选 tcl/tk」只会更懵。
    与其教育用户，不如自己换过去。
    """
    seen, out = set(), []

    def add(p):
        if not p:
            return
        p = os.path.abspath(p.strip().strip('"'))
        key = os.path.normcase(p)
        # WindowsApps 里那个是应用商店的转发器，跑起来会弹商店，不能拿来用
        if "windowsapps" in key or key in seen or not os.path.isfile(p):
            return
        seen.add(key)
        out.append(p)

    # 1) 用户显式指定的优先 —— 机器情况太杂，留一个手动兜底的口子
    add(os.environ.get("PDF_TRANSLATOR_PYTHON"))

    # 2) 同目录的 python.exe。用户可能是被 pythonw 起的，正主就在旁边
    here = os.path.dirname(sys.executable or "")
    if here:
        add(os.path.join(here, "python.exe"))
        add(os.path.join(here, "pythonw.exe"))

    # 3) py 启动器登记过的版本 —— python.org 的安装器会登记在这
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(["py", "-0p"], capture_output=True, text=True,
                           timeout=20, creationflags=flags)
        for line in (r.stdout or "").splitlines():
            m = re.search(r"([A-Za-z]:\\.*?pythonw?\.exe)", line, re.I)
            if m:
                add(m.group(1))
    except Exception:
        pass

    # 4) 常见安装位置。倒序排，高版本排前面 —— 新装的更可能是完整的
    for pat in (
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python3*\python.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Python\Python3*\python.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Python\pythoncore-3*-64\python.exe"),
        r"C:\Program Files\Python3*\python.exe",
        r"C:\Program Files (x86)\Python3*\python.exe",
    ):
        for p in sorted(glob.glob(pat), reverse=True):
            add(p)

    # 5) 最后才试 PATH 上的 python —— 当前失败的很可能就是它，但同名的
    #    其它条目（另一份安装）也可能在这儿，所以还是要过一遍
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(["where", "python"], capture_output=True, text=True,
                           timeout=20, creationflags=flags)
        for line in (r.stdout or "").splitlines():
            add(line)
    except Exception:
        pass
    return out


def _relaunch_with_tkinter():
    """
    当前解释器没有 tkinter 时，找一个有的，用它重新启动自己。

    返回 True = 已经交接出去，调用方应当直接退出；
    返回 False = 一个能用的都没找到，只能照实报错。
    """
    # 打包版里 tkinter 是打进包的，缺了说明安装本身损坏，
    # 换解释器毫无意义，反而会让用户以为程序在乱开窗口
    if getattr(sys, "frozen", False):
        return False
    # 换过一次还是不行就停手。否则每一个候选都起不来时会无限套娃，
    # 用户屏幕上会连续闪出几十个窗口
    if os.environ.get("PDF_TRANSLATOR_RELAUNCHED"):
        return False

    me = os.path.abspath(__file__)
    for cand in _tkinter_candidates():
        if not _probe_tkinter(cand):
            continue
        # 有 pythonw 就用它，否则用户会因为「功能正常」而多看见一个黑框
        launch = cand
        pw = os.path.join(os.path.dirname(cand), "pythonw.exe")
        if os.path.isfile(pw):
            launch = pw
        try:
            proc = subprocess.Popen(
                [launch, me] + sys.argv[1:],
                cwd=os.getcwd(),
                env=dict(os.environ, PDF_TRANSLATOR_RELAUNCHED="1"),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            continue
        # 等一会儿确认它真的活着。立刻退出说明这个解释器也起不来
        # （缺依赖、缺 DLL），继续试下一个，别让用户对着空屏幕等
        time.sleep(1.5)
        if proc.poll() is None:
            return True
    return False


sys.excepthook = _log_crash

try:
    import tkinter as tk
    from tkinter import colorchooser, filedialog, font as tkfont, messagebox
except Exception:
    # 先自己想办法：换一个带 tkinter 的解释器重开。成功的话用户
    # 什么都不会看到，这句报错连出现的机会都没有
    if _relaunch_with_tkinter():
        sys.exit(0)
    _fatal(_tr("这个 Python 没有图形界面组件 tkinter，程序无法显示窗口。\n\n"
               "解决办法：用程序目录里的「启动.bat」启动，它会自动挑一个带"
               " tkinter 的 Python；或者安装 python.org 的完整版 Python，"
               "安装时勾选 tcl/tk 组件。"))

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except Exception:
    HAS_DND = False

try:
    from core import pdf_engine
    from core import i18n
    from core import image_text
    from core import typography
    # 发行版标识（哪一版、带不带某个功能）要整界面都能问，
    # 提在顶部；不必每次在函数里再 import 一遍
    from core import edition as _edition
    from core.i18n import T
    from core.llm_client import (PRESETS, generic_hint, is_local_url, key_guide,
                                 preset_for, preset_label)
    from core.sound import play as play_sound
    from core.translate import (DATA_DIR, UNIT_IMPERIAL, UNIT_KEEP, UNIT_METRIC,
                                Translator, load_config, save_config)
    from excel_sheet import ExcelSheetMixin, PDF_SHEET, XLS_SHEET
    from ui_kit import (BORDER, CARD_BG, CARD_BG_ALT, DEFAULT_PALETTE, ERR,
                        FONT_CHOICES, GLASS_TINT, OK, PALETTES, TEXT, TEXT_DIM,
                        TEXT_FAINT, WARN, Card, GlassWindow, RoundButton, Theme,
                        TitleBar, apply_palette, clean_font, clear_image_cache,
                        font_label, is_usable_font, palette_globals,
                        palette_preview_image, rounded_rect_image, SelectBox)
except ImportError as e:
    _fatal(_tr("缺少运行所需的组件：") + f"{e}\n\n" +
           _tr("解决办法：打开命令行执行以下命令安装依赖后重试：") +
           "\npython -m pip install pymupdf tkinterdnd2 pillow")

# 首次运行把自带术语库、纠错表、音效铺到数据目录。
# 已经存在的绝不覆盖 —— 用户加的术语不能被一次升级抹掉。
try:
    ensure_seed_files()
except Exception:
    pass


def app_title():
    """
    软件名。窗口标题、标题栏、自检、启动报错都用它。

    为什么不直接写 T("PDF 图纸翻译")：
        定制版的名字带客户名（「PDF 翻译工具 DYNAMIC 定制版」），
        这类名字不可能预先躺在翻译词表里，塞进去只会让词表变成
        「每来一个客户就加一条」的东西。发行名归发行配置管，
        界面词表管界面。
    """
    try:
        from core import edition
        return edition.name(i18n.is_en())
    except Exception:
        return T("PDF 图纸翻译")


def app_version():
    """版本号，跟随发行配置。定制版从 1.0.0 起算，和通用版不是同一条线"""
    try:
        from core import edition
        return edition.version()
    except Exception:
        return ""


def app_name_with_ver():
    """「名称 版本」的写法，关于/自检里用"""
    v = app_version()
    return f"{app_title()} {v}".strip()


# ---------------------------------------------------------------- 运行日志
#
# 装在这里的理由：app_version()/app_title() 已经有了，能写出「哪个版本出的问题」；
# 而窗口还没建，后面所有步骤（建界面、读配置、翻译）都能留痕。
# 上面那个 `sys.excepthook = _log_crash` 继续保留 —— 它管的是 core 导入失败
# 这种「日志模块自己都起不来」的情况，两者不冲突。
try:
    from core import runlog
    from core import feedback as feedback_mod
    runlog.setup(version=app_version(),
                 edition=("定制版" if _edition.is_custom() else "通用版"))
    runlog.install_hooks()
except Exception:
    # 日志装不上不能拦住启动。所有调用点都判空，不是到处 try
    runlog = None
    feedback_mod = None

try:
    from preview_pane import PreviewPane
except Exception:
    PreviewPane = None

try:
    from feedback_ui import FeedbackDialog
except Exception:
    FeedbackDialog = None


def _initial_lang(cfg):
    """
    首次运行用哪种界面语言。

    优先级：配置里存过 → 系统语言（中文系统给中文，其余一律英文）。

    为什么跟随系统：界面只有中英两套词表，能给的只有这两种。中文 Windows 的
    用户打开就是中文，不用先去设置里切一次；其他语言系统的用户拿到英文 ——
    这是国际版的公共语，也是唯一「谁都看得懂一半」的选择，而且查文档、
    搜报错时跟英文界面能对上号。

    注意这只决定**界面**文字。目标语言选「自动」时翻成哪种语言，同样看系统语言
    （见 i18n.auto_target），两者是同一个信号：这台机器上的人习惯什么语言。
    """
    code = (cfg.get("ui") or {}).get("lang")
    if code in ("zh", "en"):
        return code
    return "zh" if i18n.system_code() == "zh" else "en"


def _palette_label(zh):
    """
    配色在界面上的名字，跟随界面语言。

    为什么逐条写 T("…") 而不是 T(pal["label"])：tools_check_i18n.py 只认
    字面量入参，传变量的话这 7 条永远查不到漏翻 —— 同样的坑踩过一次
    （源语言下拉第一项在英文界面下一直显示中文），不再踩第二次。
    """
    if not i18n.is_en():
        return zh
    return {
        "深空蓝": T("深空蓝"),
        "午夜紫": T("午夜紫"),
        "冰青": T("冰青"),
        "墨松": T("墨松"),
        "暖沙": T("暖沙"),
        "石墨灰": T("石墨灰"),
        "晨雾白": T("晨雾白"),
    }.get(zh, zh)


def _font_items(families, current):
    """
    字体下拉的候选项，key 是真族名、label 是界面显示名。

    英文界面下中文字体族的两个名字（「微软雅黑」/「Microsoft YaHei」）会显示成
    同一个英文名，列表里就出现两条一模一样的 —— 用户只会觉得下拉坏了。
    这里按显示名去重，并且优先保留当前正在用的那个 key，
    否则下拉框会因为找不到自己的值而显示成空白。
    """
    items = []
    index_of_label = {}
    for name in families:
        lab = font_label(name)
        j = index_of_label.get(lab)
        if j is None:
            index_of_label[lab] = len(items)
            items.append((name, lab))
        elif name == current:
            # 同名的后一条才是配置里存的那个，用它替换掉前一条
            items[j] = (name, lab)
    return items


def enable_hidpi():
    """Windows 高分屏下避免界面模糊。必须在创建窗口之前调用"""
    if sys.platform != "win32":
        return
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    # 任务栏身份。不声明的话 Windows 会把 pythonw 当成 python 的子窗口，
    # 任务栏显示的是 python 那个蓝黄图标，不是本程序的图标，右键菜单也挂错。
    # 这个调用必须在创建任何窗口之前。
    try:
        from ctypes import windll
        windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "PDFDrawingTranslator.Desktop.1")
    except Exception:
        pass


def default_model(provider):
    """
    取某个服务商的默认模型名。

    不能直接写 PRESETS[p]["models"][0]：custom（自定义接口）的 models 是空列表，
    点一下服务商下拉就会 IndexError，设置面板整个空白（踩过）。
    """
    models = (PRESETS.get(provider) or {}).get("models") or []
    return models[0] if models else ""


def write_metric_report(name, out_path, rep, path=None):
    """
    把计量数据校验的结果写成一份清单，放在导出的图纸旁边。

    path 传了就按它写（现在的做法：输出文件夹内、跟其它产出同样命名风格）；
    不传就按 out_path 推导，兼容旧调用。

    为什么单独出文件而不是只写日志：这份东西是给下料和检验的人看的。
    图纸上某个尺寸被程序改过（可能是模型算错了 4-1/8"），改对了要能查得到；
    程序判不准的（数量对不上），要有人对着原图核一遍。
    只写进滚动日志里，用户翻不到，等于没做。

    返回写好的文件路径，失败返回 None —— 清单写不出来不能影响出图。
    """
    if not rep.issues:
        return None
    if not path:
        path = os.path.splitext(out_path)[0] + T("_数据校验清单.txt")

    # 同一句可能同时触发两条（先补小数位、再改数值），分开写会让用户
    # 以为有两处问题、对着原图找半天。按「级别 + 页码 + 原文」合并成一条。
    groups, order = {}, []
    for lvl, pg, s, o, d in rep.issues:
        key = (lvl, pg, s, o)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(d)

    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(i18n.fmt("{name} 计量数据校验清单", name=name) + "\n")
            f.write(f"{rep.summary()}\n\n")
            f.write(T("怎么读这份清单：\n"
                      "  已纠正 —— 程序按原文重新算过并改正的，不用处理，核对一眼即可；\n"
                      "  待确认 —— 程序判不准（多半是同句里数量对不上），请对照原图核实。\n\n"))
            for key in order:
                lvl, pg, s, o = key
                tag = T("已纠正") if lvl == "fix" else T("待确认")
                loc = i18n.fmt("第{p}页", p=pg) if pg else "——"
                f.write(f"[{tag}] {loc}  " + T("；").join(groups[key]) + "\n")
                f.write("        " + i18n.fmt("原文：{s}", s=s) + "\n")
                f.write("        " + i18n.fmt("原译：{o}", o=o) + "\n\n")
        return path
    except Exception:
        return None


# ===========================================================================
# 拖拽区
# ===========================================================================
class DropZone(tk.Canvas):
    """虚线框拖拽区。Tk 没有原生虚框，用线段拼，并按屏幕缩放定尺寸"""

    def __init__(self, master, theme, on_click=None, on_drop=None):
        self.theme = theme
        self._on_click = on_click
        self._hover = False
        self.mode = PDF_SHEET
        super().__init__(master, bg=CARD_BG, highlightthickness=0, bd=0,
                         height=theme.px(132), cursor="hand2")
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Button-1>", lambda e: self._on_click and self._on_click())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        if HAS_DND and on_drop:
            # 没有 tkdnd 扩展时（例如根窗口不是 TkinterDnD.Tk）会抛 TclError，
            # 这时退化成「点一下选文件」，不影响主流程
            try:
                self.drop_target_register(DND_FILES)
                self.dnd_bind("<<Drop>>", on_drop)
            except Exception:
                pass

    def _set_hover(self, on):
        self._hover = on
        self.draw()

    def draw(self):
        t = self.theme
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return

        # 背景：比卡片略亮的圆角块，鼠标悬停时透出主题色
        fill = t.accent_soft if self._hover else CARD_BG_ALT
        photo, pad = rounded_rect_image(w, h, t.px(12), fill,
                                        outline=t.accent if self._hover else BORDER,
                                        outline_w=1, scale=2)
        self.create_image(-pad, -pad, image=photo, anchor="nw")
        self._photo = photo

        color = t.accent if self._hover else TEXT_FAINT
        cy = h // 2

        # 下载箭头图标（手绘，避免依赖字体里的符号）
        ax, ay = w // 2, cy - t.px(26)
        self.create_line(ax, ay - t.px(11), ax, ay + t.px(5),
                         fill=color, width=t.px(2), capstyle="round")
        self.create_line(ax - t.px(5), ay, ax, ay + t.px(5),
                         fill=color, width=t.px(2), capstyle="round")
        self.create_line(ax + t.px(5), ay, ax, ay + t.px(5),
                         fill=color, width=t.px(2), capstyle="round")
        self.create_line(ax - t.px(9), ay + t.px(10), ax + t.px(9), ay + t.px(10),
                         fill=color, width=t.px(2), capstyle="round")

        if self.mode == XLS_SHEET:
            title = T("把 Excel 表格拖到这里")
            support = T("支持 Excel / WPS / 腾讯文档导出的 .xlsx")
        else:
            title = T("把 PDF 图纸拖到这里")
            support = T("支持矢量图纸与含位图标注的图纸")
        self.create_text(w // 2, cy + t.px(4), text=title,
                         fill=TEXT if self._hover else TEXT_DIM,
                         font=t.font(t.font_size + 3, bold=True))
        hint = T("也可以点这里选择文件") if HAS_DND else T("点击选择文件")
        self.create_text(w // 2, cy + t.px(28),
                         text=f"{hint} · {support}",
                         fill=TEXT_FAINT, font=t.font(t.font_size - 1))


# ===========================================================================
# 设置窗口
# ===========================================================================
class SettingsDialog:
    """
    AI 接口 + 外观设置。

    做成独立窗口而不是弹个对话框，是因为这里要放两类东西：
    接口配置（地址、模型、密钥）和外观配置（字体、字号、配色、提示音）。
    混在一张长表单里会很乱，所以分两页。
    """

    def __init__(self, app):
        self.app = app
        self.theme = app.theme
        self.cfg = load_config()
        self.llm_cfg = dict(self.cfg.get("llm", {}))
        self.ui_cfg = dict(self.cfg.get("ui", {}))
        # 表格译文字体已固定（中文宋体 / 英文 Arial，见 xcore/engine.py），
        # 不再存配置、不在设置页暴露；ui 这一段只管界面外观。

        self.win = tk.Toplevel(app.win)
        self.win.title(T("设置"))          # 任务栏和 Alt+Tab 靠它识别，不设会是「tk」
        self.win.overrideredirect(True)
        self.win.configure(bg=GLASS_TINT)
        w = self.theme.px(760)
        self.w = w
        self.sw, self.sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        h = self.theme.px(760)
        self.win.geometry(f"{w}x{h}+{(self.sw - w) // 2}+{max(0, (self.sh - h) // 3)}")
        # 不要用 transient：无边框窗口设了 transient 之后，在 Windows 上会变成
        # 「有 owner 但不显示」的状态，点了设置什么都不弹
        self.win.update_idletasks()

        # 设置窗口只做圆角，不开 DWM 亚克力。
        #
        # 两个原因，都是实测出来的：
        # 1) 主窗口是不透明的，设置窗口透了会把背后的正文和按钮糊出来，
        #    两层字叠在一起既脏又难读；
        # 2) 亚克力 + 整窗 -alpha 叠在一起，每次重绘都要重新合成整块区域，
        #    鼠标划过按钮会明显顿一下。
        try:
            from ui_kit import apply_round_region
            hwnd = self.win.winfo_id()
            apply_round_region(hwnd, w, h, self.theme.px(16))
        except Exception:
            pass

        self._style = None
        self._pending = None          # 正在跑的请求：None / "test" / "bal"
        self._pending_at = 0.0
        # 模型候选：先用预设，测试连接成功后换成服务商真实返回的列表
        self._choices_provider = self.llm_cfg.get("provider") or "deepseek"
        self._model_choices = list(
            (PRESETS.get(self._choices_provider) or {}).get("models") or [])
        self._build()
        # 高度按内容实际需要来，封顶到屏幕可用高度。
        #
        # 写死 760 的后果：字号调大、系统缩放不是 100%、或者屏幕矮一点的机器上，
        # 内容比窗口高，最下面那行就被裁掉 —— 客户看到的正是「设置里没有测试连接」。
        # 这里算一遍，内容多高就开多高；但也不能超过屏幕，否则底部落到任务栏下面。
        self._fit_height()
        # 设置窗口固定不透明。
        #
        # 原来跟着主窗口一起设 -alpha，而这个窗口正好压在主窗口正中间：
        # 半透明之后背后的日志、按钮全透上来，两层字叠在一起根本读不了。
        # 透明度只在主窗口上演示，设置窗保持实心。
        try:
            self.win.attributes("-alpha", 1.0)
        except Exception:
            pass
        self.win.bind("<Escape>", lambda e: self._close())
        # 无边框窗口不会被系统自动前置，必须自己顶上来
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.attributes("-topmost", True)
            self.win.after(400, lambda: self.win.attributes("-topmost", False))
            self.win.focus_force()
            self.win.grab_set()
        except Exception:
            pass

    # ---------------- 布局 ----------------
    def _build(self):
        t = self.theme
        # 无标题栏窗口，自己画一条：只有关闭键
        top = tk.Frame(self.win, bg=GLASS_TINT, height=t.px(52))
        top.pack(fill="x")
        top.pack_propagate(False)
        cv = tk.Canvas(top, bg=GLASS_TINT, highlightthickness=0, bd=0)
        cv.pack(fill="both", expand=True)
        r = t.px(6)
        cx, cy = t.px(24), t.px(26)
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#FF5F57", outline="")
        cv.create_text(t.px(52), cy, text=T("设置"), anchor="w", fill=TEXT,
                       font=t.font(t.font_size + 1, bold=True))
        cv.tag_bind(cv.create_rectangle(cx - r, cy - r, cx + r, cy + r, fill="",
                                       outline=""),
                    "<Button-1>", lambda e: self._close())

        # 分页按钮
        tabs = tk.Frame(self.win, bg=GLASS_TINT)
        tabs.pack(fill="x", padx=t.px(20), pady=(0, t.px(8)))
        self._tab_btns = {}
        for key, label in (("api", T("AI 接口")), ("look", T("外观")),
                           ("fb", T("问题反馈"))):
            b = RoundButton(tabs, t, label, kind="ghost", height=32, width=96,
                            command=lambda k=key: self._show_tab(k))
            b.pack(side="left", padx=(0, t.px(8)))
            self._tab_btns[key] = b

        # 底部动作条必须在页面之外，而且要用 side="bottom" 先占位。
        #
        # 原来它长在页面的卡片后面，pack 是按顺序切空间的：卡片先按下
        # expand 把剩余高度吃光，动作条只能捡剩下的。内容一长（字号调大、
        # 屏幕矮一点、缩放比例不是 100%），动作条就被压成 0 高。
        # 客户看到的现象就是「设置里没有测试连接」—— 控件在，只是没地方待。
        # 这种「按钮消失」不能靠调窗口高度解决：高度是死的，字号和 DPI 是活的。
        self._build_actions(self.win)

        self.page_host = tk.Frame(self.win, bg=GLASS_TINT)
        self.page_host.pack(fill="both", expand=True, padx=t.px(20),
                            pady=(0, t.px(10)))

        self.page_api = tk.Frame(self.page_host, bg=GLASS_TINT)
        self.page_look = tk.Frame(self.page_host, bg=GLASS_TINT)
        self.page_fb = tk.Frame(self.page_host, bg=GLASS_TINT)
        self._build_api(self.page_api)
        self._build_look(self.page_look)
        self._build_fb(self.page_fb)
        self._show_tab("api")

    def _fit_height(self):
        """
        按内容实际需要定窗口高度，并重切圆角。

        为什么不能直接读 winfo_reqheight：卡片是 Canvas（见 ui_kit.Card），
        Tk 不会因为它里面的东西变多而把 Canvas 撑高，读到的是几十像素的
        默认值。必须直接量卡片内容的 body，再加上卡片内边距。

        上限是屏幕可用区（减掉任务栏和边距）：超过它，窗口底部就沉到任务栏
        底下，那里的按钮等于不存在。下限 520，再小卡片会被挤成一条。

        圆角得跟着重切：窗口区域是按 h 切出来的，高度改了不重切，
        底下会留一截方角。
        """
        t = self.theme
        try:
            self.win.update_idletasks()
            pad = t.px(18) * 2 + t.px(14)      # 卡片内边距 + 投影余量
            # 三页取最高的那个。少算一页，切到那页时内容会被卡片下沿裁掉
            body = max(self._card_api.body.winfo_reqheight(),
                       self._card_look.body.winfo_reqheight(),
                       getattr(self, "_card_fb", None).body.winfo_reqheight()
                       if getattr(self, "_card_fb", None) is not None else 0)
            # 52 标题条 / 40 页签 / 10+14 页与动作条的外边距 / 36 动作条
            need = body + pad + t.px(52 + 40 + 10 + 14 + 36)
        except Exception:
            need = t.px(760)
        avail = self.sh - t.px(72)
        h = max(t.px(520), min(need, avail))
        self.win.geometry("%dx%d+%d+%d" % (
            self.w, h, (self.sw - self.w) // 2, max(0, (self.sh - h) // 3)))
        self.win.update_idletasks()
        try:
            from ui_kit import apply_round_region
            apply_round_region(self.win.winfo_id(), self.w, h, t.px(16))
        except Exception:
            pass
        self._win_h = h
        return h

    def _build_actions(self, parent):
        """
        窗口底部的动作条。两页共用一条，按当前页换按钮。

        共用而不是各页一条：各页一条的话，两条都要跟卡片抢高度，
        抢输那条就是「按钮不见了」。共用一条钉在窗口底部，
        任何字号、任何 DPI、任何屏幕高度都跑不掉。
        """
        t = self.theme
        self.actions = tk.Frame(parent, bg=GLASS_TINT)
        self.actions.pack(side="bottom", fill="x", padx=t.px(20),
                          pady=(0, t.px(14)))

        # ---- AI 接口页 ----
        # 主次跟原来一致：测试连接和查询余额是描边，保存并关闭是实心。
        # 三个都做成实心会互相抢眼，用户不知道该点哪个
        self.act_api = tk.Frame(self.actions, bg=GLASS_TINT)
        self.btn_test = RoundButton(self.act_api, t, T("测试连接"), kind="ghost",
                                    height=36, width=110, command=self._test)
        self.btn_test.pack(side="left", padx=(0, t.px(8)))
        self.btn_bal = RoundButton(self.act_api, t, T("查询余额"), kind="ghost",
                                   height=36, width=110, command=self._balance)
        self.btn_bal.pack(side="left", padx=(0, t.px(8)))
        RoundButton(self.act_api, t, T("保存并关闭"), kind="primary", height=36,
                    width=120, command=self._save).pack(side="right")

        # ---- 外观页 ----
        self.act_look = tk.Frame(self.actions, bg=GLASS_TINT)
        RoundButton(self.act_look, t, T("恢复默认"), kind="ghost", height=36,
                    width=110, command=self._reset_look).pack(side="left")
        RoundButton(self.act_look, t, T("保存并关闭"), kind="primary", height=36,
                    width=120, command=self._save).pack(side="right")

        # ---- 问题反馈页 ----
        # 这一页只有一个输入框，不需要专属按钮，只留「保存并关闭」
        self.act_fb = tk.Frame(self.actions, bg=GLASS_TINT)
        RoundButton(self.act_fb, t, T("打开日志目录"), kind="ghost", height=36,
                    width=120, command=self._open_log_dir).pack(side="left")
        RoundButton(self.act_fb, t, T("保存并关闭"), kind="primary", height=36,
                    width=120, command=self._save).pack(side="right")

    def _open_log_dir(self):
        """设置窗里也能直接打开日志目录（主界面底部那个按钮在窗口比较靠下）。"""
        try:
            from core import paths as _p
            d = _p.LOG_DIR
            if not os.path.isdir(d):
                self._write(T("还没有写过日志文件。"))
                return
            os.startfile(d)
        except Exception as exc:
            self._write(i18n.fmt("打开失败：{e}", e=exc))

    def _show_tab(self, key):
        self._tab = key
        pages = {"api": self.page_api, "look": self.page_look,
                 "fb": self.page_fb}
        acts = {"api": self.act_api, "look": self.act_look, "fb": self.act_fb}
        for f in pages.values():
            f.pack_forget()
        pages.get(key, self.page_api).pack(fill="both", expand=True)
        # 按钮跟着页签换：AI 页有测试连接和查询余额，外观页有恢复默认，
        # 反馈页不需要专门的按钮（保存并关闭各页共用）
        for f in acts.values():
            f.pack_forget()
        acts.get(key, self.act_api).pack(fill="x")
        # 选中的页签用主题色实心，未选中的是半透明。不加这一步两个页签
        # 长得一模一样，用户看不出自己在哪一页
        for k, b in self._tab_btns.items():
            b.set_kind("primary" if k == key else "ghost")

    # ---------------- AI 接口页 ----------------
    def _build_api(self, parent):
        t = self.theme
        card = Card(parent, t, radius=14, padding=18)
        card.pack(fill="both", expand=True)
        b = card.body
        # 记下来：窗口高度要按卡片内容算，Card 是 Canvas，
        # Tk 不会因为它里面的东西变多而把 Canvas 撑高
        self._card_api = card

        def row(label, widget_factory, hint=""):
            wrap = tk.Frame(b, bg=CARD_BG)
            wrap.pack(fill="x", pady=(0, t.px(10)))
            # 标签列宽按语言给：中文四个字就够，英文 "Items per batch" 要宽得多。
            # 固定 10 宽会把英文标签截成 "Items per…"，看着像界面坏了。
            tk.Label(wrap, text=label, bg=CARD_BG, fg=TEXT_DIM, anchor="w",
                     font=t.font(t.font_size - 1),
                     width=17 if i18n.is_en() else 10).pack(side="left")
            w = widget_factory(wrap)
            w.pack(side="left", fill="x", expand=True, ipady=t.px(4))
            if hint:
                tk.Label(wrap, text=hint, bg=CARD_BG, fg=TEXT_FAINT,
                         font=t.font(t.font_size - 2)).pack(side="left", padx=(t.px(8), 0))
            return w

        def entry(parent, show=None, value=""):
            e = tk.Entry(parent, bg=CARD_BG_ALT, fg=TEXT, insertbackground=t.accent,
                         relief="flat", bd=0, font=t.font(t.font_size),
                         highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=t.accent)
            e.insert(0, value)
            if show:
                e.config(show=show)
            return e

        # ---- 服务商 ----
        prov = self.llm_cfg.get("provider") or "deepseek"
        if prov not in PRESETS:
            prov = "deepseek"
        self.var_provider = tk.StringVar(value=prov)
        names = [(k, preset_label(k)) for k in PRESETS]

        def prov_factory(p):
            # 用自己的 SelectBox，不用 tk.OptionMenu：原生那个右侧指示器
            # 在自定义字体下会渲染成「⊟」方块，看着像控件坏了
            self.sel_provider = SelectBox(p, t, items=names, value=prov,
                                          command=self._on_provider_pick)
            return self.sel_provider
        row(T("服务商"), prov_factory)

        # ---- 接口地址 ----
        # 配置里存的是空串时也要给出预设地址，否则切到自定义再切回来是一片空白
        self.ent_base = row(T("接口地址"), lambda p: entry(
            p, value=(self.llm_cfg.get("base_url") or PRESETS[prov]["base_url"])),
            hint=T("以 /v1 结尾"))

        # ---- 模型名 + 候选下拉 ----
        # 模型名不该让用户手敲：写错一个字就是 404。右侧 ▾ 列出该服务商的常用型号，
        # 测试连接成功后还会换成服务商真实返回的模型列表。
        def model_factory(p):
            f = tk.Frame(p, bg=CARD_BG)
            self.ent_model = entry(
                f, value=(self.llm_cfg.get("model") or default_model(prov)))
            self.ent_model.pack(side="left", fill="x", expand=True)
            self.btn_models = RoundButton(f, t, "▾", kind="ghost", height=26,
                                          width=30, font_size=t.font_size - 2,
                                          radius=7, command=self._show_models)
            self.btn_models.pack(side="left", padx=(t.px(6), 0))
            return f
        row(T("模型名"), model_factory, hint=T("可下拉选"))

        # ---- API Key ----
        def key_factory(p):
            # 同理：Entry 和「显示」勾选框都在 f 里，必须返回 f 本身
            f = tk.Frame(p, bg=CARD_BG)
            e = entry(f, show="●", value=self.llm_cfg.get("api_key", ""))
            e.pack(side="left", fill="x", expand=True, ipady=t.px(4))
            self.ent_key = e
            self.var_show = tk.BooleanVar(value=False)
            cb = tk.Checkbutton(f, text=T("显示"), variable=self.var_show,
                                command=self._toggle_key, bg=CARD_BG, fg=TEXT_DIM,
                                activebackground=CARD_BG, activeforeground=TEXT,
                                selectcolor=CARD_BG_ALT, bd=0,
                                font=t.font(t.font_size - 1))
            cb.pack(side="left", padx=(t.px(8), 0))
            return f
        row("API Key", key_factory)

        self.ent_batch = row(T("每批条数"), lambda p: entry(
            p, value=str(self.llm_cfg.get("batch_size", 30))),
            hint=T("1–40，越大越省请求"))

        # 路径不在这里写死：打包安装后配置在 %APPDATA%，不是程序目录。
        # 完整路径显示在下面「配置文件：…」那一行，这里只说清楚不上传。
        # 本机部署时这行要换文案 —— 那句话的前提是「内容会发给云端服务商」，
        # 对着 ollama 说「不会上传」既没必要也容易让人以为软件在偷偷联网。
        self._lbl_keynote = tk.Label(
            b, text="", bg=CARD_BG, fg=TEXT_FAINT, font=t.font(t.font_size - 1),
            anchor="w", justify="left")
        self._lbl_keynote.pack(fill="x", pady=(0, t.px(8)))

        # ---- 结果输出框 ----
        box = tk.Text(b, height=4, bg=CARD_BG_ALT, fg=TEXT_DIM, relief="flat",
                      bd=0, font=t.font(t.font_size - 1), wrap="word",
                      highlightthickness=1, highlightbackground=BORDER,
                      padx=t.px(8), pady=t.px(6))
        box.pack(fill="x")
        box.insert("1.0", T("填好上面的三项，点下面的「测试连接」先确认能通。\n"
                            "常见错误：401 密钥无效 / 402 余额不足 / 404 地址或模型名写错。"))
        box.config(state="disabled")
        self.txt_status = box

        # ---- 密钥引导（跟着服务商变）----
        # 原来这里只写了 DeepSeek 一家怎么注册，用户手里是别家的 key 就只能干瞪眼。
        # 现在分两层：一句通用的（任何 OpenAI 兼容接口都适用）+ 当前服务商的申请入口。
        tk.Label(b, text=T("还没有 API Key？怎么拿"), bg=CARD_BG, fg=TEXT,
                 anchor="w", font=t.font(t.font_size, bold=True)).pack(
            fill="x", pady=(t.px(10), t.px(4)))
        self._guide_common = tk.Label(
            b, text=generic_hint(), bg=CARD_BG, fg=TEXT_FAINT, anchor="w",
            justify="left", wraplength=t.px(660),
            font=t.font(t.font_size - 2))
        self._guide_common.pack(fill="x", pady=(0, t.px(4)))
        self._guide_body = tk.Label(
            b, text="", bg=CARD_BG, fg=TEXT_DIM, anchor="w", justify="left",
            wraplength=t.px(660), font=t.font(t.font_size - 1))
        self._guide_body.pack(fill="x")

        self._guide_row = tk.Frame(b, bg=CARD_BG)
        self._guide_row.pack(fill="x")
        self._guide_btn = RoundButton(self._guide_row, t, T("打开申请页面"),
                                      kind="ghost", height=30, width=150,
                                      font_size=t.font_size - 1,
                                      command=self._open_apply_page)
        self._guide_btn.pack(side="left", pady=(t.px(6), 0))

        # 剩下的高度用弹簧吃掉，把路径说明压到卡片底部
        tk.Frame(b, bg=CARD_BG).pack(fill="both", expand=True)
        tk.Label(b, text=i18n.fmt("配置文件：{p}",
                                  p=os.path.join(DATA_DIR, "config.json")),
                 bg=CARD_BG, fg=TEXT_FAINT, font=t.font(t.font_size - 2),
                 anchor="w").pack(fill="x", pady=(t.px(6), 0))

        # 动作条不在这里：五六个按钮挤在卡片后面，卡片一长就被压没了。
        # 现在统一钉在窗口底部，见 _build_actions。

        self._sync_guide()
        self._sync_model_btn()

    # ---------------- 服务商 / 模型 ----------------
    def _on_provider_pick(self, key):
        """
        换服务商：地址、模型、密钥引导一起换。

        原来只换地址和模型，引导区还写着 DeepSeek 的注册步骤，选别家等于误导。
        key 是 SelectBox 传来的服务商 id，不是显示名 —— 早先用名字反查，
        改名字就找不到。
        """
        val = PRESETS.get(key)
        if not val:
            return
        self.var_provider.set(key)
        # 显示层也同步一次：这条路径可能不是从下拉框点进来的
        # （比如重建后恢复配置），只改 var 不改控件，界面就会和实际值对不上
        try:
            self.sel_provider.set_value(key)
        except Exception:
            pass
        self.ent_base.delete(0, "end")
        self.ent_base.insert(0, val.get("base_url") or "")
        self.ent_model.delete(0, "end")
        self.ent_model.insert(0, default_model(key))
        # 候选模型也跟着换；顺手把之前从服务器读到的列表作废
        self._model_choices = list(val.get("models") or [])
        self._choices_provider = key
        self._sync_model_btn()
        self._sync_guide()
        if key == "local":
            self._write(T("已切到本机部署。API Key 留空，直接点「测试连接」——\n"
                          "能读到本机有哪些模型，会自动帮你填进「模型名」。\n"
                          "服务没启动的话先执行 ollama serve。"))
        elif key == "custom":
            self._write(T("已切到自定义接口。地址填到 /v1 为止，模型名照对方文档抄；\n"
                          "本机跑的 ollama / vLLM 也能接。"))
        else:
            self._write(i18n.fmt("已带入「{name}」的接口地址和默认模型。\n"
                                 "接下来把 API Key 粘进去，点「测试连接」验证。",
                                 name=preset_label(key)))

    def _sync_model_btn(self):
        """没有候选模型时（自定义接口）把 ▾ 变灰，避免点了没反应"""
        try:
            self.btn_models.set_enabled(bool(self._model_choices))
        except Exception:
            pass

    def _show_models(self):
        """在 ▾ 按钮下方弹出候选模型菜单"""
        choices = self._model_choices or []
        if not choices:
            self._write(T("这个服务商没有预置模型名，按文档手动填写即可。"))
            return
        cur = self.ent_model.get().strip()
        m = tk.Menu(self.win, tearoff=0, bg=CARD_BG_ALT, fg=TEXT,
                    activebackground=self.theme.accent,
                    activeforeground=self.theme.on_accent, bd=0,
                    font=self.theme.font(self.theme.font_size))
        for name in choices[:40]:
            mark = "✓ " if name == cur else "   "
            m.add_command(label=mark + name,
                          command=lambda n=name: self._pick_model(n))
        try:
            x = self.btn_models.winfo_rootx()
            y = self.btn_models.winfo_rooty() + self.btn_models.winfo_height()
            m.tk_popup(x, y)
        finally:
            try:
                m.grab_release()
            except Exception:
                pass

    def _pick_model(self, name):
        self.ent_model.delete(0, "end")
        self.ent_model.insert(0, name)

    # ---------------- 密钥引导 ----------------
    def _sync_keynote(self):
        """
        密钥下方那句说明，随「接口在不在本机」变。

        这句话是用户判断「我的图纸会不会出网」最直接的一处，写错就是误导。
        """
        try:
            here = self.var_provider.get() == "local" or \
                is_local_url(self.ent_base.get().strip())
            self._lbl_keynote.config(
                text=(T("本机部署不需要密钥，这里留空即可。文字只在这台机器内部传递，不经过互联网。")
                      if here else
                      T("密钥只保存在本机配置文件里，不会上传到任何地方。")))
        except Exception:
            pass

    def _sync_guide(self):
        """把引导区换成当前服务商的内容"""
        g = key_guide(self.var_provider.get())
        try:
            self._guide_common.config(text=generic_hint())
            self._guide_body.config(text=g["steps"])
        except Exception:
            pass
        self._sync_keynote()
        try:
            if g.get("url"):
                self._guide_btn.set_text(g["btn"])
                self._guide_btn.set_enabled(True)
                if not self._guide_btn.winfo_ismapped():
                    self._guide_btn.pack(side="left", pady=(self.theme.px(6), 0))
            else:
                self._guide_btn.pack_forget()
        except Exception:
            pass

    def _open_apply_page(self):
        """用系统浏览器打开申请页。打不开也要给个能复制的地址"""
        g = key_guide(self.var_provider.get())
        url = g.get("url")
        if not url:
            return
        try:
            import webbrowser
            webbrowser.open(url)
            self._write(i18n.fmt("已在浏览器打开：{u}\n申请到密钥后粘到上面的 API Key 里。",
                                 u=url))
        except Exception:
            self._write(i18n.fmt("没能自动打开浏览器，请手动访问：{u}", u=url))

    def _toggle_key(self):
        self.ent_key.config(show="" if self.var_show.get() else "●")

    # ---------------- 问题反馈页 ----------------
    def _build_fb(self, parent):
        """
        问题反馈页：收件人 + 是否连带图纸。

        为什么还要这一页：
        收件人内置了开发者邮箱，正常情况客户一次都不用进来。但两件事必须
        留个手动入口 —— 换开发者（换地址）、以及偶尔要连带图纸排查
        （图纸是客户资料，得由他本人决定，不能默认勾上）。

        收件人默认为空时不发信，只在本地生成压缩包。
        一个会悄悄上传数据的翻译工具，客户单位的信息安全审查过不去。
        """
        t = self.theme
        card = Card(parent, t, radius=14, padding=18)
        card.pack(fill="both", expand=True)
        self._card_fb = card
        b = card.body

        fb_cfg = load_config().get("feedback") or {}

        tk.Label(b, text=T("问题反馈"), bg=CARD_BG, fg=TEXT, anchor="w",
                 font=t.font(t.font_size + 1, bold=True)).pack(fill="x")
        tk.Label(
            b,
            text=T("主界面右下角有「报告问题」。点一下就把运行日志和本次参数"
                   "打包发到下面这个邮箱，不用写描述、也不用自己找文件。"),
            bg=CARD_BG, fg=TEXT_DIM, justify="left", wraplength=t.px(560),
            font=t.font(t.font_size - 1), anchor="w").pack(
                fill="x", pady=(t.px(6), t.px(16)))

        wrap = tk.Frame(b, bg=CARD_BG)
        wrap.pack(fill="x")
        tk.Label(wrap, text=T("收件邮箱"), bg=CARD_BG, fg=TEXT_DIM, anchor="w",
                 width=10 if not i18n.is_en() else 14,
                 font=t.font(t.font_size - 1)).pack(side="left")
        self.ent_fb = tk.Entry(wrap, bg=CARD_BG_ALT, fg=TEXT,
                               insertbackground=t.accent, relief="flat", bd=0,
                               font=t.font(t.font_size), highlightthickness=1,
                               highlightbackground=BORDER, highlightcolor=t.accent)
        # 预填内置收件人：用户在设置里看到的是一个完整地址，
        # 不是空白框 —— 空白会让人以为「要自己填才能用」。
        try:
            _to = feedback_mod.recipient(load_config()) if feedback_mod else ""
        except Exception:
            _to = ""
        self.ent_fb.insert(0, fb_cfg.get("mail_to") or _to)
        self.ent_fb.pack(side="left", fill="x", expand=True, ipady=t.px(4))

        # 附带图纸开关。默认关，措辞直接写后果 —— 这个框一旦勾错，
        # 客户的结构尺寸就出去了，不能靠「应该不会有人勾」来兜底。
        self.var_fb_docs = tk.StringVar(
            value="1" if fb_cfg.get("include_docs") else "0")
        docs = tk.Frame(b, bg=CARD_BG)
        docs.pack(fill="x", pady=(t.px(14), 0))
        tk.Checkbutton(
            docs, text=T("报告时连同本次图纸一起发（默认不带）"),
            variable=self.var_fb_docs, onvalue="1", offvalue="0",
            bg=CARD_BG, fg=TEXT, activebackground=CARD_BG,
            activeforeground=TEXT, selectcolor=CARD_BG_ALT, bd=0,
            highlightthickness=0, anchor="w",
            font=t.font(t.font_size - 1), cursor="hand2").pack(fill="x")
        tk.Label(docs, text=T("   图纸里有尺寸、结构，可能还有客户名称。"
                             "只有你自己确认可以外发时才勾。"),
                 bg=CARD_BG, fg=t.warn, justify="left", wraplength=t.px(540),
                 font=t.font(t.font_size - 2), anchor="w").pack(fill="x")

        notes = (
            T("默认只发日志与运行参数：AI 接口密钥已自动打码，图纸不带。"),
            T("发信需要本机配置一个发信账号；没有配置时报告只保存在本机，"
              "界面会告诉你包在哪里。"),
            T("流程图与数据都在本机处理，程序不会在后台偷偷上传任何东西。"),
        )
        for i, n in enumerate(notes):
            tk.Label(b, text="· " + n, bg=CARD_BG,
                     fg=TEXT_DIM if i == 0 else TEXT_FAINT,
                     justify="left", wraplength=t.px(560),
                     font=t.font(t.font_size - 2), anchor="w").pack(
                         fill="x", pady=(t.px(8), 0))

    # ---------------- 外观页 ----------------
    def _build_look(self, parent):
        t = self.theme
        card = Card(parent, t, radius=14, padding=18)
        card.pack(fill="both", expand=True)
        b = card.body
        # 记下来：窗口高度要按卡片内容算，Card 是 Canvas，
        # Tk 不会因为它里面的东西变多而把 Canvas 撑高
        self._card_look = card

        def section(title, hint=""):
            f = tk.Frame(b, bg=CARD_BG)
            f.pack(fill="x", pady=(0, t.px(8)))
            tk.Label(f, text=title, bg=CARD_BG, fg=TEXT, anchor="w",
                     font=t.font(t.font_size, bold=True)).pack(side="left")
            if hint:
                tk.Label(f, text=hint, bg=CARD_BG, fg=TEXT_FAINT,
                         font=t.font(t.font_size - 2)).pack(side="left",
                                                            padx=(t.px(8), 0))

        def line(label):
            f = tk.Frame(b, bg=CARD_BG)
            f.pack(fill="x", pady=(0, t.px(14)))
            tk.Label(f, text=label, bg=CARD_BG, fg=TEXT_DIM, anchor="w",
                     width=17 if i18n.is_en() else 10,
                     font=t.font(t.font_size - 1)).pack(side="left")
            return f

        # ---- 界面语言 ----
        # 放第一项：国际版用户拿到中文界面时，第一件事就是找这个开关，
        # 埋在配色、字号后面等于让人翻三层菜单才能把软件看懂。
        section(T("界面语言"), T("切换后立即生效，不用重启"))
        fl = line(T("语言"))
        self.sel_ui = SelectBox(fl, t, items=i18n.ui_options(),
                                value=i18n.get_lang(),
                                command=self._pick_ui_lang, height=30)
        self.sel_ui.config(width=t.px(170))
        self.sel_ui.pack(side="left")

        # ---- 主题配色：七套整包色板，点一下换一套 ----
        # 不再让用户单独挑强调色：只换一个色，窗口底色和卡片还是原来那套，
        # 看着就像「没生效」。整包换，选哪套就是哪种气质。
        section(T("主题配色"), T("底色、卡片、描边、强调色一起换"))
        self.var_palette = tk.StringVar(value=t.palette_key)
        grid = tk.Frame(b, bg=CARD_BG)
        grid.pack(fill="x", pady=(0, t.px(16)))
        self._pal_cells = {}
        # 一排七个：两排会把下面的字号、透明度挤到窗口外面去
        sw_w, sw_h = t.px(74), t.px(46)
        for i, (key, pal) in enumerate(PALETTES.items()):
            cell = tk.Frame(grid, bg=CARD_BG)
            cell.grid(row=0, column=i, padx=(0, t.px(8)),
                      pady=(0, t.px(6)), sticky="w")
            cv = tk.Canvas(cell, width=sw_w, height=sw_h, bg=CARD_BG,
                           highlightthickness=t.px(2), highlightbackground=CARD_BG,
                           bd=0, cursor="hand2")
            photo, _ = palette_preview_image(pal, sw_w, sw_h, radius=9, scale=2)
            cv.create_image(0, 0, image=photo, anchor="nw")
            cv._photo = photo          # 不存引用图会被回收，界面变空白
            cv.pack()
            name = tk.Label(cell, text=_palette_label(pal["label"]), bg=CARD_BG,
                            fg=TEXT_DIM,
                            font=t.font(t.font_size - 2))
            name.pack(pady=(t.px(3), 0))
            for w in (cv, name):
                w.bind("<Button-1>", lambda e, k=key: self._pick_palette(k))
            self._pal_cells[key] = (cv, name)

        # ---- 字体与字号 ----
        section(T("字体与字号"))
        f1 = line(T("字体"))
        families = self._font_families()
        self.var_font = tk.StringVar(value=t.font_family)
        # 同样用 SelectBox：原生 OptionMenu 的箭头指示器在这儿会显示成
        # 一个「⊟」方块，深色界面里很显眼
        # key 是真族名（存配置、建字体都用它），label 是显示名：
        # 英文界面里「思源黑体 CN」显示成 Source Han Sans CN，否则会露出一串汉字
        self.sel_font = SelectBox(
            f1, t, items=_font_items(families, t.font_family),
            value=t.font_family, command=self._pick_font, height=30)
        self.sel_font.pack(side="left", fill="x", expand=True)

        f2 = line(T("字号"))
        self.var_size = tk.IntVar(value=t.font_size)
        sz = tk.Spinbox(f2, from_=8, to=16, textvariable=self.var_size, width=5,
                        bg=CARD_BG_ALT, fg=TEXT, relief="flat", bd=0,
                        buttonbackground=CARD_BG_ALT, insertbackground=t.accent,
                        font=t.font(t.font_size), highlightthickness=1,
                        highlightbackground=BORDER)
        sz.pack(side="left", ipady=t.px(2))
        tk.Label(f2, text=T("8 – 16，默认 10"), bg=CARD_BG, fg=TEXT_FAINT,
                 font=t.font(t.font_size - 2)).pack(side="left", padx=(t.px(10), 0))

        # ---- 窗口透明度 ----
        # 分档而不是滑杆：Tk 原生 Scale 在深色界面里是条亮灰槽，很扎眼；
        # 四档够用，点一下立刻能看到效果（主窗口跟着变，不用等保存）
        section(T("窗口透明度"), T("调低能和背后的窗口叠着看"))
        f5 = line(T("透明度"))
        self.var_opacity = tk.DoubleVar(value=t.opacity)
        self._op_btns = {}
        for label, val in ((T("不透明"), 1.0), (T("轻微"), 0.96),
                           (T("明显"), 0.92), (T("通透"), 0.85)):
            btn = RoundButton(f5, t, label, kind="ghost", height=32, width=78,
                              font_size=t.font_size - 1,
                              command=lambda v=val: self._pick_opacity(v))
            btn.pack(side="left", padx=(0, t.px(8)))
            self._op_btns[val] = btn

        # ---- 完成提示音 ----
        section(T("完成提示音"))
        f4 = line(T("提示音"))
        self.var_sound = tk.StringVar(value=self.ui_cfg.get("sound", "soft"))
        for label, val in ((T("柔和提示音"), "soft"), (T("系统提示音"), "system"),
                           (T("不响"), "none")):
            tk.Radiobutton(f4, text=label, value=val, variable=self.var_sound,
                           bg=CARD_BG, fg=TEXT_DIM, activebackground=CARD_BG,
                           activeforeground=TEXT, selectcolor=CARD_BG_ALT, bd=0,
                           font=t.font(t.font_size - 1),
                           command=lambda v=val: play_sound(v)).pack(
                side="left", padx=(0, t.px(14)))

        # ---- Word 导出 ----
        # 放在外观页而不是另开一页：只有一个开关，为它单开一页
        # 反而让人以为这里有一堆要配的东西。
        # 默认「手动」—— 多数图纸只要 PDF，多出一份几兆的 docx 只是占地方；
        # 而一次翻十份、每份都自动生成，用户会在输出目录里看到十份不想要的文件。
        self.var_word_auto = None
        if _edition.word_export():
            section(T("Word 导出"), T("翻完之后是否顺便出一份可编辑的 Word"))
            f6 = line(T("导出时机"))
            self.var_word_auto = tk.StringVar(
                value="1" if (self.cfg.get("export") or {}).get("word_auto") else "0")
            for label, val in ((T("手动：翻完点按钮"), "0"),
                               (T("自动：每次翻完都导出"), "1")):
                tk.Radiobutton(f6, text=label, value=val,
                               variable=self.var_word_auto,
                               bg=CARD_BG, fg=TEXT_DIM, activebackground=CARD_BG,
                               activeforeground=TEXT, selectcolor=CARD_BG_ALT, bd=0,
                               font=t.font(t.font_size - 1)).pack(
                    side="left", padx=(0, t.px(14)))

        # ---- 预览：颜色 + 字体一次看全 ----
        section(T("预览"), T("选配色和字号时会跟着变"))
        pv = tk.Frame(b, bg=CARD_BG_ALT, highlightthickness=1,
                      highlightbackground=BORDER, height=t.px(96))
        # 定高而不是 expand：让它吃掉剩余高度的话，整块会撑到两百多像素，
        # 里面只放两行字，看着像没画完
        pv.pack(fill="x")
        pv.pack_propagate(False)
        self._pv = pv
        self._preview = tk.Label(
            pv, text=T("把 PDF 图纸拖到这里\n翻译后文字位置保持原样，只换文字不换版式"),
            bg=CARD_BG_ALT, fg=TEXT, justify="left", anchor="nw",
            padx=t.px(16), pady=t.px(14),
            font=(self.var_font.get(), self.var_size.get()))
        self._preview.pack(fill="both", expand=True)
        # 剩余高度丢给弹簧，把底部按钮区压在窗口下沿
        tk.Frame(b, bg=CARD_BG).pack(fill="both", expand=True)

        # 先按当前配色点亮选中态，再挂改动监听
        self._pick_palette(t.palette_key, apply_alpha=False)
        self._pick_opacity(t.opacity, apply_alpha=False)
        self.var_font.trace_add("write", lambda *a: self._refresh_preview())
        self.var_size.trace_add("write", lambda *a: self._refresh_preview())

        # 按钮不在这里：两页共用窗口底部那一条，见 _build_actions

    def _pick_ui_lang(self, code):
        """
        换界面语言。主窗口和设置窗口当场重画，不用重启。

        为什么先存盘再重画：重画会把所有控件销毁重建，任何没落盘的界面状态
        都会丢。语言本身是「以后都用这个」，落盘优先级最高。
        """
        if code == i18n.get_lang():
            return
        i18n.set_lang(code)
        self.ui_cfg["lang"] = code
        self._persist_ui()
        try:
            self.app.apply_ui_config(self.ui_cfg)
            self.theme = self.app.theme
        except Exception:
            pass
        # 放进 after：此刻还在下拉控件自己的回调里，
        # 同步销毁会把自己的宿主拆掉（配色切换踩过同样的坑）
        self.win.after(1, self._rebuild)

    # ---------------- 外观页的交互 ----------------
    def _pick_palette(self, key, apply_alpha=True):
        """
        选中一套配色。

        改配色必须让整个界面跟着换。之前只点亮色板、给预览框染个色，
        用户点完看到的是「除了那块预览，别的一点没变」—— 等于没生效。
        所以这里直接重建主窗口和设置窗口本人。

        重建丢进 after：此刻正在色板自己的点击回调里，同步销毁会把自己的
        回调宿主拆掉，容易留下半截状态。
        """
        if key not in PALETTES:
            return
        pal = PALETTES[key]
        self.var_palette.set(key)
        for k, (cv, name) in self._pal_cells.items():
            on = (k == key)
            # 边框粗细始终不变，只换颜色 —— 改粗细会让整排色板跟着抖一下
            cv.config(highlightbackground=pal["accent"] if on else CARD_BG,
                      highlightcolor=pal["accent"] if on else CARD_BG)
            name.config(fg=pal["accent"] if on else TEXT_DIM,
                        font=self.theme.font(self.theme.font_size - 2, bold=on))
        # 预览块用这套配色自己的色，保存前也能看出实际效果
        try:
            self._pv.config(bg=pal["alt"], highlightbackground=pal["border"])
            self._preview.config(bg=pal["alt"], fg=pal["text"])
        except Exception:
            pass
        if apply_alpha:
            self.win.after(1, self._live_apply)

    def _live_apply(self):
        """把当前表单里的配色立刻套到两个窗口上，输入框里没保存的内容不能丢"""
        cfg = self._collect()          # 现成的收表逻辑，含 llm 与 ui
        self.llm_cfg = dict(cfg.get("llm", {}))
        self.ui_cfg = dict(cfg.get("ui", {}))
        self.app.apply_ui_config(self.ui_cfg)
        self.theme = self.app.theme
        self._rebuild()
        self._persist_ui()

    def _persist_ui(self):
        """
        只把 ui 段写盘。

        配色和透明度都是所见即所得，点了就生效，那就得记住 —— 不写盘的话
        用户关掉重开发现又变回去了，会当成 bug。
        接口配置不在这里写，仍要用户点「保存并关闭」，免得半截的 key 被顺手存进去。
        """
        try:
            saved = load_config()
            saved["ui"] = dict(self.ui_cfg)
            save_config(saved)
        except Exception:
            pass

    def _rebuild(self):
        """按新配色重建设置窗口自己的控件，并重算高度"""
        tab = getattr(self, "_tab", "api")
        for ch in list(self.win.winfo_children()):
            ch.destroy()
        self.win.configure(bg=GLASS_TINT)
        self._build()
        self._show_tab(tab)
        # 字号也在这条路径上改。重建之后内容高度已经变了，不重算高度的话
        # 窗口还是旧尺寸：字号调大 → 下面那截（含动作条）又被裁掉。
        self._fit_height()
        # 重建设置窗仍然保持不透明（原因见 __init__ 里的说明）
        try:
            self.win.attributes("-alpha", 1.0)
        except Exception:
            pass
        try:
            from ui_kit import apply_round_region
            apply_round_region(self.win.winfo_id(),
                              self.win.winfo_width(), self.win.winfo_height(),
                              self.theme.px(16))
        except Exception:
            pass

    def _pick_opacity(self, val, apply_alpha=True):
        self.var_opacity.set(float(val))
        for v, btn in getattr(self, "_op_btns", {}).items():
            btn.set_kind("primary" if abs(v - float(val)) < 1e-6 else "ghost")
        if apply_alpha:
            self._apply_alpha(float(val))
            # 透明度也是点了就生效，一并记住，不然下次打开又回到不透明
            try:
                self.ui_cfg["opacity"] = round(float(val), 2)
                self._persist_ui()
            except Exception:
                pass

    def _apply_alpha(self, val=None):
        """
        透明度只作用于主窗口。

        以前两个窗口一起设，结果这个 760×760 的设置窗正好盖在主窗口中间，
        半透明之后背后的日志和按钮全透上来，两层字叠着根本读不了。
        设置窗保持实心，主窗口四周露出来的部分仍然能看出通透程度。
        """
        try:
            v = float(self.var_opacity.get()) if val is None else float(val)
        except Exception:
            v = 1.0
        win = getattr(self.app, "win", None)
        if win is not None:
            try:
                win.attributes("-alpha", v)
            except Exception:
                pass

    def _pick_font(self, name):
        """下拉里选了字体：写进 var_font，预览靠它的 trace 自动重画"""
        self.var_font.set(name)

    def _refresh_preview(self):
        """预览区跟着字体、字号实时变。手敲字号时可能敲出非法值，容忍掉"""
        try:
            size = int(self.var_size.get())
        except Exception:
            return
        size = max(8, min(16, size))
        try:
            self._preview.config(font=(clean_font(self.var_font.get()), size))
        except Exception:
            pass

    def _reset_look(self):
        self._pick_palette(DEFAULT_PALETTE)
        self._pick_opacity(1.0)
        self.var_font.set("Microsoft YaHei UI")
        self.var_size.set(10)
        self.var_sound.set("soft")
        # 界面字体下拉自己也要回到默认项，否则显示和实际值对不上
        try:
            self.sel_font.set_value("Microsoft YaHei UI")
        except Exception:
            pass

    def _font_families(self):
        """
        只列能当界面字体的中文字体。

        必须滤掉三样东西，不然选进去界面直接废：
        - @ 开头的是 CJK 竖排变体（@新宋体、@黑体），中文会一个一个字竖着排，
          行高全部算错，界面立刻挤成一团
        - Wingdings / Webdings / Symbol 这类符号字体，中文进去全是方块
        - 当前配置里的字体如果不在系统里，也要补进列表，否则下拉框显示空白
        """
        try:
            have = set(tkfont.families(self.win))
        except Exception:
            return FONT_CHOICES[:4]

        def ok(name):
            return is_usable_font(name) and name in have

        out = [f for f in FONT_CHOICES if ok(f)]
        extra = sorted(x for x in have
                       if any(k in x for k in ("黑体", "雅黑", "宋体", "楷", "圆", "等线",
                                               "Hei", "Song", "Kai", "Yuan"))
                       and is_usable_font(x))
        for x in extra:
            if x not in out:
                out.append(x)
        cur = self.theme.font_family
        if cur and is_usable_font(cur) and cur in have and cur not in out:
            out.insert(0, cur)
        return out or FONT_CHOICES[:4]

    # ---------------- 动作 ----------------
    def _collect(self):
        try:
            batch = max(1, min(40, int(self.ent_batch.get().strip() or 12)))
        except ValueError:
            batch = 12
        # 本机/局域网部署通常不校验密钥，留空也算配置完整 ——
        # 这里如果还按「有 key 才启用」，用户选完本机部署保存后
        # 状态条会写「未配置」，看起来像功能坏了
        key = self.ent_key.get().strip()
        here = self.var_provider.get() == "local" or \
            is_local_url(self.ent_base.get().strip())
        self.llm_cfg = {
            "provider": self.var_provider.get(),
            "base_url": self.ent_base.get().strip(),
            "model": self.ent_model.get().strip(),
            "api_key": key,
            "batch_size": batch,
            # 填了 key 就是启用。不写这个字段的话读回来会落到默认的 False，
            # 界面上又变成「未配置」
            "enabled": bool(key) or here,
        }
        try:
            size = max(8, min(16, int(self.var_size.get())))
        except Exception:
            size = 10
        try:
            opacity = max(0.70, min(1.0, float(self.var_opacity.get())))
        except Exception:
            opacity = 1.0
        self.ui_cfg = {
            "palette": self.var_palette.get() or DEFAULT_PALETTE,
            "font": clean_font(self.var_font.get()),
            "font_size": size,
            "opacity": round(opacity, 2),
            "sound": self.var_sound.get(),
            # 界面语言存在 ui 段里，和其它外观项一起走。
            # 漏了这一行的话，用户切完语言点保存，语言又被打回默认
            "lang": i18n.get_lang(),
        }
        cfg = load_config()
        cfg["llm"] = self.llm_cfg
        cfg["ui"] = self.ui_cfg
        # 问题反馈：收件人 + 是否连带图纸。只在控件存在时写回 ——
        # 老界面（或反馈组件没加载起来）没有这些控件，写 None 进去会让
        # 下次 `cfg.get("feedback") or {}` 把整个键当假值，配置被静默清掉。
        # 必须 merge 而不是整个键覆盖 —— feedback 段里还有 smtp（发信账号）
        # 和 upload_url（旧的 HTTP 通道），覆盖掉的后果是「保存一次设置，
        # 发信账号就没了」，而界面不会有任何提示。
        if getattr(self, "ent_fb", None) is not None:
            fb = dict(cfg.get("feedback") or {})
            fb["mail_to"] = self.ent_fb.get().strip()
            if getattr(self, "var_fb_docs", None) is not None:
                fb["include_docs"] = self.var_fb_docs.get() == "1"
            cfg["feedback"] = fb
        # 旧版本存过的 xlsx_font 已作废：字体固定，保存时顺手清掉这个死键
        cfg.pop("xlsx_font", None)
        # Word 自动导出开关。只在开关控件存在时才写回去 ——
        # 通用版没有这个控件，写一个 None 进去会让下次读取抛异常
        if getattr(self, "var_word_auto", None) is not None:
            cfg["export"] = {"word_auto": self.var_word_auto.get() == "1"}
        return cfg

    # ---------------- 测试连接 / 查询余额 ----------------
    #
    # 这两个功能以前会永远停在「正在测试连接…」「正在查询余额…」，根因有两层：
    #
    # 1) core 里 test() / query_balance() 早就改成返回 **字典** 了，这里还在按
    #    元组解包（ok, msg = ...）。字典解包成键名，于是抛
    #    ValueError: too many values to unpack —— 请求其实发出去并且回来了。
    # 2) 解包异常发生在 daemon 线程里，没人接，被 threading 默认钩子吞掉；
    #    而 pythonw 下 stderr 指向 devnull，所以既看不到报错，也永远等不到回写。
    #
    # 现在统一走 _request()：结构化回传 + 异常兜底 + 看门狗。哪怕真卡住，
    # 也会在超时后给一句明确的话，不会让用户对着「正在…」干等。

    def _test(self):
        self.app.translator.reload_llm(self._collect())
        self._begin_request("test")

    def _balance(self):
        self.app.translator.reload_llm(self._collect())
        self._begin_request("bal")

    def _begin_request(self, kind):
        """发一个后台请求，并把按钮置成「进行中」"""
        self._pending = kind
        self._pending_at = time.time()
        try:
            btn = self.btn_test if kind == "test" else self.btn_bal
            btn.set_enabled(False)
            btn.set_text(T("测试中…") if kind == "test" else T("查询中…"))
        except Exception:
            pass
        self._write(T("正在测试连接…（一般 1–5 秒）") if kind == "test"
                    else T("正在查询余额…（一般 1–5 秒）"))

        # 服务商那头的超时比这更短就会先返回；这里是最后一道保险
        self._arm_watchdog(kind, 45 if kind == "test" else 30)

        def work():
            try:
                if kind == "test":
                    r = self.app.translator.llm.test()          # 返回字典
                    self.app.msg_q.put(("cfglog", (
                        bool(r.get("ok")), r.get("msg") or "",
                        list(r.get("models") or []),
                        float(r.get("latency") or 0))))
                else:
                    r = self.app.translator.llm.query_balance()  # 返回字典
                    self.app.msg_q.put(("cfgbal", (
                        bool(r.get("ok")), r.get("text") or "",
                        r.get("amount"), r.get("currency") or "")))
            except Exception as e:
                # 线程里的异常必须自己捞，否则界面永远停在「正在…」
                tip = T("测试连接时出错了") if kind == "test" else T("查询余额时出错了")
                self.app.msg_q.put(("cfglog" if kind == "test" else "cfgbal",
                                    (False, f"{tip}：{type(e).__name__} {e}", [], 0)
                                    if kind == "test" else
                                    (False, f"{tip}：{type(e).__name__} {e}", None, "")))

        threading.Thread(target=work, daemon=True).start()

    def _arm_watchdog(self, kind, seconds):
        """等了太久就自己收场，别让状态框一直挂着「正在…」"""
        def check():
            if getattr(self, "_pending", None) != kind:
                return              # 已经有结果了
            if time.time() - self._pending_at < seconds:
                self.win.after(500, check)
                return
            self._pending = None
            self._reset_btns()
            self._write(i18n.fmt("等了 {n} 秒还没收到回应，多半是网络不通或接口地址不对。\n"
                                 "可以先把这个地址复制到浏览器里打开试试：能打开说明地址通，"
                                 "打不开就是网络或代理的问题。\n"
                                 "国内网络访问 api.openai.com 通常不通，换 DeepSeek 或硅基流动即可。",
                                 n=seconds))
        self.win.after(seconds * 1000, check)

    def _reset_btns(self):
        try:
            self.btn_test.set_enabled(True)
            self.btn_test.set_text(T("测试连接"))
            self.btn_bal.set_enabled(True)
            self.btn_bal.set_text(T("查询余额"))
        except Exception:
            pass

    def _save(self):
        cfg = self._collect()
        save_config(cfg)
        self.app.translator.reload_llm(cfg)
        self.app.apply_ui_config(cfg.get("ui", {}))
        # 主窗口那份配置也要跟着换。不换的话，刚勾上的「翻译完自动导出 Word」
        # 要等下次启动才生效 —— 用户会以为这个开关是坏的。
        self.app.cfg = cfg
        self._close()

    def _write(self, text, tag="dim"):
        try:
            self.txt_status.config(state="normal")
            self.txt_status.delete("1.0", "end")
            self.txt_status.insert("1.0", text)
            self.txt_status.config(state="disabled")
            self._fit_status()
        except Exception:
            pass

    def _fit_status(self):
        """
        结果框按内容自动调高。

        固定 4 行时，失败提示（带四条排查建议）会被截掉一半，而 Text 又没有
        滚动条，等于把最要紧的排查步骤藏起来。这里让它在 3–8 行之间自适应。
        """
        try:
            self.txt_status.update_idletasks()
            n = int(self.txt_status.count("1.0", "end", "displaylines")[0])
        except Exception:
            return
        h = max(3, min(8, n))
        try:
            if int(self.txt_status.cget("height")) != h:
                self.txt_status.config(height=h)
        except Exception:
            pass

    def on_test_result(self, ok, text, models=None, latency=0.0):
        self._pending = None
        self._reset_btns()
        if ok:
            head = T("✓ 连接正常")
            if latency:
                head += i18n.fmt("，往返 {v:.1f} 秒", v=latency)
            # msg 自己就以「连接正常」开头，别重复两遍。
            # 中英两种前缀都剥一下：返回的文案跟着 core 的语言走，
            # 而界面语言可能刚被切过，两边不一定同步
            detail = (text or "").strip()
            for pre in ("连接正常，", "Connected. ", "Connected, "):
                if detail.startswith(pre):
                    detail = detail[len(pre):]
                    break
            body = head + ("\n" + detail if detail else "")
            # 服务商真实返回了模型列表，就拿来当候选 —— 比预设的准，
            # 型号改名、新上线的模型都能跟着走。但预设排前面：
            # 那些是确认过能稳定出译文的，服务商列表里可能混着推理型模型
            if models:
                preset = list((PRESETS.get(self.var_provider.get()) or {}).get("models") or [])
                merged = preset + [m for m in models if m not in preset]
                self._model_choices = merged[:40]
                self._choices_provider = self.var_provider.get()
                self._sync_model_btn()
                body += "\n" + i18n.fmt(
                    "接口一共报了 {n} 个模型，点「模型名」右侧的 ▾ 可以直接选。",
                    n=len(models))
                # 本机部署无法预置模型名（有哪些模型取决于用户 pull 过什么），
                # 连上之后直接把第一个填进去，否则用户还得自己抄一遍
                if not self.ent_model.get().strip():
                    self.ent_model.insert(0, models[0])
                    body += "\n" + i18n.fmt(
                        "已自动填入「{m}」，要换别的点 ▾ 选。", m=models[0])
            body += "\n" + T("确认无误后点「保存并关闭」，配置才会写进文件。")
        else:
            body = "✕ " + (text or T("连接失败"))
            if self.var_provider.get() == "local" or \
                    is_local_url(self.ent_base.get().strip()):
                # 本机部署最常见的原因是服务没启动，不是 key 写错
                body += ("\n\n" + T("本机部署按这个顺序排查：\n"
                                    "① 模型服务是否在跑（命令行 ollama serve，或 LM Studio 里"
                                    "打开本地服务器）；\n"
                                    "② 地址和端口是否和服务启动日志一致，默认 http://127.0.0.1:11434/v1；\n"
                                    "③ 模型名是否真的 pull 过（ollama list 能看到才算）。"))
            else:
                body += ("\n\n" + T("按这个顺序排查：\n"
                                    "① key 是否复制完整，前后有没有多带空格；\n"
                                    "② 接口地址是否以 /v1 结尾（末尾别再带 /chat/completions）；\n"
                                    "③ 模型名大小写和横杠是否和文档一致；\n"
                                    "④ 换服务商时 key 也要换，各家密钥不通用。"))
        self._write(body)

    def on_balance_result(self, ok, text, amount=None, currency=""):
        self._pending = None
        self._reset_btns()
        self._write(text)
        if ok and amount is not None:
            try:
                self.app.set_balance_text(text, float(amount))
            except Exception:
                pass

    def _close(self):
        try:
            self.win.grab_release()
        except Exception:
            pass
        self.app.dlg = None
        try:
            self.win.destroy()
        except Exception:
            pass


# ===========================================================================
# 主窗口
# ===========================================================================
class App(ExcelSheetMixin, GlassWindow):
    def __init__(self):
        cfg = load_config()
        self._cfg = cfg
        # 界面语言必须在建任何控件之前定下来：所有文案都在 _build_ui 里取
        i18n.set_lang(_initial_lang(cfg))
        self.theme = Theme(cfg.get("ui", {}))
        # 配色必须先落地再去建窗口：GlassWindow 建 body 时读的是模块级的
        # GLASS_TINT，晚一步就是旧颜色
        self._apply_palette_names()
        # 根窗口必须交给 TkinterDnD 创建，拖拽才可用；装不上就退回普通窗口
        root_cls = TkinterDnD.Tk if HAS_DND else None
        # theme 一定要传进去：GlassWindow 里是 `theme or Theme()`，
        # 不传就把上面刚按配置建好的主题覆盖成默认值，字体和配色全白设
        # 尺寸：(宽, 高)。宽度 1240 是为了容下右侧预览框 —— 原来的 880 是
        # 单栏布局的量，塞进一个 500 宽的预览会把左栏压到 380，
        # 三个下拉和文件列表全部变形。高度 900 给日志区和底部操作条留位置。
        # 屏幕不够大时 GlassWindow 会按屏幕夹紧，_fit_preview 再决定要不要收起预览。
        super().__init__(size=(1240, 900), theme=self.theme, root_cls=root_cls,
                         icon_path=ICON_ICO)

        self.win.title(app_title())
        self._set_window_icon()
        # 两张工作表各自一份待翻译清单，self.files 指向当前那张
        self._init_sheet_state()
        self.out_dir = ""
        self.msg_q = queue.Queue()
        self.busy = False
        # 整份配置留一份在 App 上：工作线程要问「翻完要不要自动出 Word」，
        # 不能每次都去读磁盘，也不该去问设置窗（它关掉之后就没了）。
        # 设置里保存完会把它换掉，见 SettingsDialog._save。
        self.cfg = load_config()
        # 本轮可转 Word 的文件：[(译文 PDF, 目标 docx)]。
        # 每轮开始时清空 —— 上一轮的文件还留在这里的话，用户换了目录再点
        # 「转 Word」会去写上一轮那个文件夹，甚至写进已被删掉的路径。
        self.word_jobs = []
        self.dlg = None
        self.balance_text = ""
        self.balance_amount = None
        self.translator = Translator()
        # 本轮任务的源文件 / 成品清单，「报告问题」要用它们决定
        # 「附带图纸」这几个勾选项是几份、能不能勾
        self._task_src = []
        self._task_out = []
        self._task_stats = {}
        # 用户在预览里手动翻过页之后，本轮就不再自动跳到成品 ——
        # 他正在看某页的某个位置，成品一到就把画面换掉，等于把书抽走
        self._preview_locked = False
        # 预览当前显示的是哪个文件（源或成品路径），换文件时用来判重
        self._preview_path = None
        self._fb_dlg = None
        # 自动上报的记账：本次运行已经报过的异常签名（同一异常不重复发），
        # 以及总次数上限 —— 一个人反复试同一份坏文件时，不该把邮箱刷满。
        self._auto_reported = set()
        self._auto_report_count = 0

        self._build_ui()
        self._fill_list()
        self.refresh_strip()
        self._poll_queue()
        self._apply_opacity()
        self._bring_to_front()
        # Tk 回调里的异常，Tkinter 会自己 print 到 stderr 然后吞掉。
        # 打包成 windowed 程序之后 stderr 是空的 —— 客户看到的现象就是
        # 「点了按钮什么都没发生」，而我们这边一条记录都没有。
        try:
            self.win.report_callback_exception = self._report_callback_exception
        except Exception:
            pass
        if runlog:
            runlog.info("界面已建立 · 窗口 %dx%d · 语言 %s",
                        self._size[0], self._size[1], i18n.get_lang())

    def _report_callback_exception(self, exc, val, tb):
        """Tk 控件回调里抛出的异常都到这里。只记录，不弹窗打断用户。"""
        try:
            if runlog:
                runlog.error("界面回调异常", exc_info=(exc, val, tb))
        except Exception:
            pass
        try:
            traceback.print_exception(exc, val, tb)
        except Exception:
            pass

    def _set_window_icon(self):
        """
        非 Windows 平台才补一次 iconphoto。

        Windows 上图标已经在 GlassWindow._apply_icon 里用 Win32 设好了，
        这里千万不能再调 iconphoto —— Tk 转 HICON 会丢 alpha，把刚才
        设好的图标覆盖成一个没有圆角的实心方块（实测踩到过）。
        """
        if sys.platform == "win32":
            return
        try:
            if os.path.exists(ICON_PNG):
                from PIL import Image, ImageTk
                # 必须存成实例属性：Tk 只持有弱引用，局部变量被回收后图标又会变空
                self._icon_photo = ImageTk.PhotoImage(Image.open(ICON_PNG))
                self.win.iconphoto(True, self._icon_photo)
        except Exception:
            pass

    def _apply_palette_names(self):
        """
        把当前配色同步到两处全局名。

        app.py 里到处直接写 GLASS_TINT / CARD_BG，ui_kit 里也一样。这些名字在
        import 时就绑定成了值，光改 Theme 对象不会影响它们，所以要显式刷一遍。
        换配色后必须重建控件（apply_ui_config 负责），否则旧控件还挂着旧颜色。
        """
        apply_palette(self.theme)
        globals().update(palette_globals(self.theme))

    def _apply_opacity(self):
        """整窗透明度。Windows 上 -alpha 对 Tk 顶层窗口有效，含子控件一起变"""
        try:
            self.win.attributes("-alpha", float(self.theme.opacity))
        except Exception:
            pass

    def _bring_to_front(self):
        """顶一下前台。无边框窗口不置顶容易被别的窗口盖住，用户以为没启动"""
        try:
            self.win.lift()
            self.win.attributes("-topmost", True)
            self.win.after(600, lambda: self.win.attributes("-topmost", False))
            self.win.focus_force()
        except Exception:
            pass

    # ----------------------------- 界面 -----------------------------
    def _build_ui(self):
        t = self.theme
        # 所有内容都放进 GlassWindow 提供的 self.body，别直接 pack 到 self.win ——
        # body 已经占满窗口，再往 win 上放会互相挤掉
        parent = self.body

        # 标题栏（三色圆点 + 标题 + 右侧设置入口）
        self.title_bar = TitleBar(parent, t, self, title=app_title(),
                                  on_settings=self._open_settings,
                                  icon_path=ICON_PNG)
        self.title_bar.pack(fill="x")

        host = tk.Frame(parent, bg=GLASS_TINT)
        host.pack(fill="both", expand=True, padx=t.px(16), pady=(0, t.px(12)))

        # ---- 底部操作条 ----
        # 必须先 pack 且 side="bottom"：放在中间内容之后 pack 的话，
        # 上面的卡片已经占满剩余空间，这条会被挤成 0 高度直接看不见。
        # 这里是「报告问题」唯一的入口，被挤掉了用户就没法反馈。
        self.foot = tk.Frame(host, bg=GLASS_TINT, height=t.px(28))
        self.foot.pack(side="bottom", fill="x", pady=(t.px(8), 0))
        # 关掉尺寸传播并显式给高度。
        #
        # 不这么做的话，_fit_vertical 在 _build_ui 末尾读它的 winfo_reqheight
        # 拿到的是 1 —— 那时 Tk 还没重新算几何（idle 任务没跑），而 Frame 的
        # 需求高度要等子控件摆完才出来。于是「底部条占用高度」少算 27 像素，
        # 日志区被多分了空间后又挤掉了，表现出来就是日志框只剩一条线。
        # Canvas 控件（按钮、卡片）没这个问题，它们在构造时就定死了高度。
        self.foot.pack_propagate(False)
        self.btn_feedback = RoundButton(
            self.foot, t, T("报告问题"), kind="ghost", height=28, width=104,
            font_size=t.font_size - 1, command=self._open_feedback)
        self.btn_feedback.pack(side="right")
        self.btn_logs = RoundButton(
            self.foot, t, T("打开日志"), kind="ghost", height=28, width=96,
            font_size=t.font_size - 1, command=self._open_logs)
        self.btn_logs.pack(side="right", padx=(0, t.px(8)))
        self.lbl_foot = tk.Label(
            self.foot, text="", bg=GLASS_TINT, fg=TEXT_FAINT,
            font=t.font(t.font_size - 2), anchor="w")
        self.lbl_foot.pack(side="left")

        main = tk.Frame(host, bg=GLASS_TINT)
        main.pack(fill="both", expand=True)

        # ---- 右侧预览 ----
        # 先 pack 右栏：pack 是按顺序分空间的，左边先占的话右边只能捡剩的，
        # 窗口一窄预览就被压成一条缝。右栏固定宽度，左边自然吃掉剩下的。
        self.preview_holder = tk.Frame(main, bg=GLASS_TINT, width=t.px(420))
        # 关掉尺寸传播，否则它会缩到内容（预览里那点工具栏按钮）的宽度，
        # 我们设的宽度等于白设
        self.preview_holder.pack_propagate(False)
        self.preview_holder.pack(side="right", fill="both", padx=(t.px(12), 0))
        self._preview_on = True
        self.preview = None
        if PreviewPane is not None:
            try:
                self.preview = PreviewPane(self.preview_holder, t,
                                           on_close=self._toggle_preview,
                                           on_user_action=self._on_preview_action)
                self.preview.pack(fill="both", expand=True)
            except Exception:
                # 预览装不上不该拖垮整个界面：翻译本身不依赖它
                if runlog:
                    runlog.exception("预览控件初始化失败")
                self.preview = None

        # 以下所有卡片本来都直接挂在 host 上。这里把 host 换成左栏，
        # 后面十几处父容器参数一个都不用改 —— 逐个改反而容易漏一个，
        # 漏的那个会跑到两栏外面去，肉眼还看不出来。
        host = tk.Frame(main, bg=GLASS_TINT)
        host.pack(side="left", fill="both", expand=True)

        # 状态条：模型 / 余额 / 本次花费
        self.card_strip = Card(host, t, radius=12, padding=14, shadow=12,
                               shadow_alpha=100, height=78)
        self.card_strip.pack(fill="x", pady=(0, t.px(12)))

        # 两张工作表共用一个窗口。页签放在全局状态条下面；切页只换内容，
        # 卡片数量不变，_fit_vertical 的分配逻辑不用推倒重来。
        #
        # 高度显式给 + 关掉传播，理由同下面的 foot：Frame 的 reqheight 在
        # idle 之前是 1，_fit_vertical 会少算这 32 像素。
        self.sheetbar = tk.Frame(host, bg=GLASS_TINT, height=t.px(32))
        self.sheetbar.pack(fill="x", pady=(0, t.px(12)))
        self.sheetbar.pack_propagate(False)
        for _key, _label in ((PDF_SHEET, T("PDF 图纸翻译")),
                             (XLS_SHEET, T("Excel 表格翻译"))):
            _b = RoundButton(self.sheetbar, t, _label,
                             kind="primary" if _key == self.sheet else "ghost",
                             height=32, width=150,
                             command=lambda k=_key: self._switch_sheet(k))
            _b.pack(side="left", padx=(0, t.px(8)))
            self.sheet_btns[_key] = _b

        # 用 Text 而不是 Label：一行里要分三种颜色（标签灰、状态绿、模型白），
        # Label 只能整段一个颜色，全绿会刺眼
        self.strip = tk.Text(self.card_strip.body, height=2, bg=CARD_BG,
                             fg=TEXT_DIM, bd=0, relief="flat", wrap="word",
                             highlightthickness=0, cursor="arrow",
                             font=t.font(t.font_size - 1), padx=0, pady=0,
                             spacing1=0, spacing3=2)
        self.strip.pack(fill="x")
        self.strip.tag_config("dim", foreground=TEXT_DIM)
        self.strip.tag_config("ok", foreground=OK)
        self.strip.tag_config("val", foreground=TEXT)
        self.strip.tag_config("warn", foreground=WARN)
        self.strip.config(state="disabled")

        # 拖拽区
        self.card_drop = Card(host, t, radius=14, padding=0, shadow=12,
                              shadow_alpha=100, height=132)
        self.card_drop.pack(fill="x", pady=(0, t.px(12)))
        self.drop = DropZone(self.card_drop.body, t, on_click=self._pick_files,
                             on_drop=self._on_drop)
        self.drop.pack(fill="both", expand=True)

        # 文件列表。不放滚动条：Windows 的原生滚动条是亮色，在深色界面上
        # 像贴了块白胶布；列表本来也不长，滚轮够用
        self.card_list = Card(host, t, radius=14, padding=12, shadow=12,
                              shadow_alpha=100, height=186)
        self.card_list.pack(fill="x", pady=(0, t.px(12)))
        lb = self.card_list.body
        head = tk.Frame(lb, bg=CARD_BG)
        head.pack(fill="x", pady=(0, t.px(6)))
        self.lbl_count = tk.Label(head, text=i18n.fmt("待翻译文件（{n}）", n=0),
                                  bg=CARD_BG,
                                  fg=TEXT_DIM, font=t.font(t.font_size - 1))
        self.lbl_count.pack(side="left")
        RoundButton(head, t, T("清空"), kind="ghost", height=26, width=72,
                    font_size=t.font_size - 2,
                    command=self._clear_files).pack(side="right")

        wrap = tk.Frame(lb, bg=CARD_BG_ALT)
        wrap.pack(fill="both", expand=True)
        self._list_wrap = wrap
        self.listbox = tk.Listbox(wrap, bg=CARD_BG_ALT, fg=TEXT, bd=0,
                                  highlightthickness=0, activestyle="none",
                                  selectbackground=t.accent_soft,
                                  selectforeground=TEXT,
                                  font=t.font(t.font_size), relief="flat")
        self.listbox.pack(fill="both", expand=True, padx=t.px(8), pady=t.px(6))
        self.listbox.bind("<Delete>", lambda e: self._remove_selected())
        # 点列表里某一项就预览它。用 <<ListboxSelect>> 而不是 <Button-1>：
        # 键盘上下键选中同样应该切预览，那条路不发 Button 事件
        self.listbox.bind("<<ListboxSelect>>", self._on_list_select)
        # 空列表要有个说法。一片空白会让人怀疑是不是坏了
        self.lbl_empty = tk.Label(
            wrap, text=T("还没有添加文件\n把 PDF 图纸拖进上面的方框，或点它选择"),
            bg=CARD_BG_ALT, fg=TEXT_FAINT, justify="center",
            font=t.font(t.font_size - 1))

        # ---- 翻译设置：方向 / 文档类型+单位 / 输出目录 ----
        # 这三项放一张卡里，是因为它们都属于「这一次转换怎么干」，
        # 和上面的文件列表、下面的开始按钮是同一条动线上的东西。
        # 高度必须显式给：Card 是 Canvas，不传 height 时它按 Tk 默认的
        # 字符高度报期望值（实测报到 265），_fit_vertical 拿它做预算就会
        # 把拖拽区和文件列表白压一截。这里按内容算：
        # 上下 padding 24 + 三个下拉行 30 + 两段行距 8 + 输出目录行 28 = 124，
        # 留 10 余量取 134。余量不能省：Card 的内容区高度是「卡片高 - padding×2」，
        # 恰好等于内容高时，最后一行会被裁掉一个像素的边（实测 128 时第三行
        # 「输出到」整行看不见，卡片看着像少了一块）。
        #
        # 为什么要三行而不是两行：1300 物理像素宽（100% 缩放下的 1366 屏）
        # 放不下四个下拉。原先「方向 + 单位」两行各占一个下拉的宽度刚好，
        # 再加一个「文档类型」就必须挤出右边那个 —— 实测行0 的输出单位
        # 在 880 逻辑宽的窗口里右边界到 1004，卡片只有 856，直接被裁掉。
        # 拆成三行后每行最多两个下拉，1300 宽下还剩 300 余量。
        self.card_opt = Card(host, t, radius=12, padding=12, shadow=12,
                             shadow_alpha=100, height=134)
        self.card_opt.pack(fill="x", pady=(0, t.px(12)))
        ob = self.card_opt.body

        row1 = tk.Frame(ob, bg=CARD_BG)
        row1.pack(fill="x", pady=(0, t.px(8)))
        tk.Label(row1, text=T("翻译方向"), bg=CARD_BG, fg=TEXT_DIM,
                 font=t.font(t.font_size - 1)).pack(side="left")

        tr = self.translator
        self.sel_src = SelectBox(row1, t, items=i18n.src_options(),
                                 value=tr.src_lang, command=self._on_src_change,
                                 height=30)
        self._fit_select(self.sel_src, 132)
        self.sel_src.pack(side="left", padx=(t.px(8), t.px(4)))

        tk.Label(row1, text="→", bg=CARD_BG, fg=TEXT_DIM,
                 font=t.font(t.font_size)).pack(side="left")
        self.sel_dst = SelectBox(row1, t, items=i18n.dst_options(tr.src_lang),
                                 value=tr.dst_lang, command=self._on_dst_change,
                                 height=30)
        self._fit_select(self.sel_dst, 150)
        self.sel_dst.pack(side="left", padx=(t.px(4), 0))
        # 配置里可能存着已经不在候选里的值（比如源语言改了），
        # 落到第一项，免得下拉显示空白让人以为坏了
        if tr.dst_lang not in [k for k, _ in i18n.dst_options(tr.src_lang)]:
            self.sel_dst.set_value(i18n.dst_options(tr.src_lang)[0][0])

        # ---- 第二行：文档类型 + 输出单位 ----
        # 这两者是一对：文档类型决定「要不要换算」，单位决定「换算成哪边」。
        # 放在同一行，用户一眼能看出它们有关系（切到「文档」时单位会被改成
        # 「保持原样」，就在旁边，看得见）。
        row2 = tk.Frame(ob, bg=CARD_BG)
        row2.pack(fill="x", pady=(0, t.px(8)))
        # 文档类型：决定用哪一套翻译规则（图纸标注体 vs 一般文体）。
        # 定制版不显示 —— 那个客户只发图纸，给一个能切错的下拉没有意义。
        self.sel_doc = None
        if not _edition.is_custom():
            tk.Label(row2, text=T("文档类型"), bg=CARD_BG, fg=TEXT_DIM,
                     font=t.font(t.font_size - 1)).pack(side="left")
            self.sel_doc = SelectBox(row2, t, items=i18n.doc_options(),
                                     value=tr.doc_type,
                                     command=self._on_doc_change, height=30)
            self._fit_select(self.sel_doc, 186)
            self.sel_doc.pack(side="left", padx=(t.px(8), t.px(16)))

        tk.Label(row2, text=T("输出单位"), bg=CARD_BG, fg=TEXT_DIM,
                 font=t.font(t.font_size - 1)).pack(side="left")
        # 两张工作表统一公制。保留 SelectBox 是为了让既有 sel_unit.get()
        # 读取点不用改：只给一个选项，值永远是 metric，用户也改不动。
        self.sel_unit = SelectBox(row2, t,
                                  items=[("metric", "KG / MM / N（公制）")],
                                  value="metric", command=self._on_unit_change,
                                  height=30)
        self._fit_select(self.sel_unit, 186)
        self.sel_unit.pack(side="left", padx=(t.px(8), 0))

        # ---- 第三行：输出目录 ----
        row3 = tk.Frame(ob, bg=CARD_BG)
        row3.pack(fill="x")
        tk.Label(row3, text=T("输出到"), bg=CARD_BG, fg=TEXT_DIM,
                 font=t.font(t.font_size - 1)).pack(side="left")
        self.lbl_out = tk.Label(row3, text=T("源文件旁"),
                                bg=CARD_BG, fg=TEXT,
                                font=t.font(t.font_size - 1))
        self.lbl_out.pack(side="left", padx=(t.px(10), 0))
        RoundButton(row3, t, T("选择目录"), kind="ghost", height=28, width=86,
                    font_size=t.font_size - 1,
                    command=self._pick_outdir).pack(side="right")

        # 主按钮 + 进度条
        # 「转 Word」放在主按钮右边同一行：它主的是同一件事的后半截
        # （翻译完了再出一个能改字的版本），另起一行会让人以为它是独立功能。
        # 定制版才有，通用版这行就只有一个居中的主按钮，和改造前一样。
        self.bar = tk.Frame(host, bg=GLASS_TINT)
        self.bar.pack(pady=(0, t.px(8)))
        self.btn = RoundButton(self.bar, t, T("开始转换"), kind="primary", height=46,
                               width=200, font_size=t.font_size + 2,
                               command=self._start)
        self.btn.pack(side="left")
        self.btn_word = None
        if _edition.word_export():
            self.btn_word = RoundButton(self.bar, t, T("转 Word"), kind="ghost",
                                        height=46, width=132,
                                        font_size=t.font_size + 1,
                                        command=self._export_word)
            self.btn_word.pack(side="left", padx=(t.px(10), 0))
            self.btn_word.set_enabled(False)

        # 「复核清单」只在 Excel 页出现，初始不 pack；「打开输出文件夹」两页都在。
        self.btn_review = RoundButton(self.bar, t, T("复核清单"), kind="ghost",
                                      height=46, width=112,
                                      font_size=t.font_size + 1,
                                      command=self._open_review)
        self.btn_review.set_enabled(False)
        self.btn_open = RoundButton(self.bar, t, T("打开输出文件夹"), kind="ghost",
                                    height=46, width=150,
                                    font_size=t.font_size + 1,
                                    command=self._open_output)
        self.btn_open.pack(side="left", padx=(t.px(10), 0))
        self.btn_open.set_enabled(False)

        self.pbar = tk.Canvas(host, height=t.px(5), bg=GLASS_TINT,
                              highlightthickness=0, bd=0)
        self.pbar.pack(fill="x", pady=(0, t.px(8)))
        self._pbar_value = 0
        self._pbar_max = 1
        self.pbar.bind("<Configure>", lambda e: self._draw_progress())

        # 日志
        # 高度不交给 expand 自动分：expand 会跟上面的卡片抢剩余空间，
        # 抢不到时整个区被压成 0，客户那边「提示框消失」就是这么来的。
        # 改成固定高度，由 _fit_vertical 按窗口实际高度算给它
        self.card_log = Card(host, t, radius=14, padding=12, shadow=12,
                             shadow_alpha=100)
        self.card_log.pack(fill="both")
        self.log = tk.Text(self.card_log.body, bg=CARD_BG, fg=TEXT_DIM, bd=0,
                           relief="flat", highlightthickness=0, wrap="word",
                           font=t.font(t.font_size - 1), padx=t.px(2),
                           pady=t.px(2), state="disabled", cursor="arrow")
        self.log.pack(fill="both", expand=True)
        self.log.tag_config("dim", foreground=TEXT_DIM)
        self.log.tag_config("ok", foreground=OK)
        self.log.tag_config("warn", foreground=WARN)
        self.log.tag_config("err", foreground=ERR)
        self.log.tag_config("hi", foreground=TEXT)
        self.log.tag_config("accent", foreground=t.accent)
        # 复核提醒专用标签：加粗 + 警示色 + 上下留白，让它在一片常规字里跳出来。
        # 这不是装饰性提示 —— 机翻会译错术语、单位换算会把公差取整，用户拿着
        # 成品直接报价下单是能赔钱的，所以它必须显眼到不可能被顺手划过去。
        # 用行内加粗而不是弹窗：弹窗会被习惯性点掉，而这一行留在窗口里，
        # 用户回头翻记录时还在。
        self.log.tag_config("alert", foreground=WARN,
                            font=t.font(t.font_size - 1, bold=True),
                            spacing1=t.px(10), spacing3=t.px(6))

        self._say(T("准备就绪。把 PDF 图纸拖进来，或点击上方区域选择文件。"), "dim")
        # 状态条也在这里刷一次：apply_ui_config 重建界面时，原来只有它自己
        # 调一次 refresh_strip，tools_test_layout.rebuild 那条路没调 ——
        # 结果是截图里顶部状态卡一片空白，看着像控件坏了。
        try:
            self.refresh_strip()
        except Exception:
            pass

        # 控件建完、拿到各自的期望高度之后再分配，顺序不能提前
        self._fit_vertical()

    # ----------------------------- 高度自适应 -----------------------------
    def _on_configure(self, event=None):
        """
        窗口被拖动改变尺寸后，重新分配高度。

        主窗口支持八向缩放（GlassWindow 自带），客户把窗口往上拉一点，
        内容就又会溢出，按钮重新消失。圆角那边由父类处理，这里只管布局。

        延迟 260ms 合并：拖动时每像素都会触发一次 Configure，
        每次都重排卡片会拖慢拖拽手感，而且 Card 重绘圆角阴影本身不便宜。
        """
        super()._on_configure(event)
        if event is not None and event.widget is not self.win:
            return
        # _fit_vertical 会改卡片高度，改高度又触发 Configure，不挡住就是死循环
        if getattr(self, "_in_fit", False):
            return
        job = getattr(self, "_fit_job", None)
        if job:
            try:
                self.win.after_cancel(job)
            except Exception:
                pass
        self._fit_job = self.win.after(260, self._refit)

    def _refit(self):
        """防抖后真正重排一次"""
        self._fit_job = None
        try:
            w, h = self.win.winfo_width(), self.win.winfo_height()
            # 最小化或还没映射时尺寸是 1x1，拿它算会把界面压没
            if w < 200 or h < 200:
                return
            # 高度没实质变化就跳过，避免在收敛点上来回抖
            if abs(h - getattr(self, "_fitted_h", 0)) < 6:
                return
            self._fitted_h = h
            self._size = (w, h)
            self._in_fit = True
            self._fit_vertical()
        finally:
            self._in_fit = False

    def _fit_vertical(self):
        """
        按窗口实际高度重新分配三块可变区域，保证「开始转换」和日志区留在窗内。

        为什么必须算：界面按 840 逻辑像素排，而窗口高度会被屏幕限制
        （GlassWindow 里 h = min(px(840), 屏幕高 - px(90))）。1280x768 的机器、
        或 125% 缩放的 1080p 屏，窗口只剩 650 上下，可卡片全是固定高度、
        pack 从上往下分，空间不够时最后打包的按钮和日志区直接拿到 0 高度。
        客户报的「按钮和提示框消失」就是这样来的，不是控件被删掉。

        分配顺序：固定区域先扣掉，剩下的给拖拽区、文件列表、日志区。
        三块都有下限，真的连下限都放不下时按 日志 > 列表 > 拖拽区 的
        顺序牺牲，主按钮和设置项必须留着 —— 那是用户能完成任务的唯一路径。
        """
        t = self.theme
        # 这里不能调 update_idletasks：Card 是 Canvas，尺寸一变就重画整张
        # 圆角阴影图，强制刷新会在初始化阶段反复触发 <Configure>，直接把
        # 启动卡死（实测）。winfo_reqheight 读的是期望高度，控件一建好就有效，
        # 不需要先把界面刷一遍。
        gap = t.px(12)
        title_h = self.title_bar.winfo_reqheight()
        # 底部操作条也要先扣掉。它固定贴在底边，漏算的话上面那些卡片会
        # 把它的位置吃掉 —— 表现就是「报告问题」按钮时有时无。
        foot_h = self.foot.winfo_reqheight() + t.px(8)
        # host 可用高度：窗口高 - 标题栏 - 底部条 - 底部留白
        avail = self._size[1] - title_h - t.px(12) - foot_h
        # 固定不动的部分，加上它们之间的间距（四段 12，两段 8）
        fixed = (self.card_strip.winfo_reqheight()
                 + self.sheetbar.winfo_reqheight()
                 + self.card_opt.winfo_reqheight()
                 + self.btn.winfo_reqheight()
                 + self.pbar.winfo_reqheight()
                 + gap * 5 + t.px(8) * 2)
        flex = avail - fixed

        d_max, l_max = t.px(132), t.px(186)      # 宽裕时的样子
        d_min, l_min = t.px(82), t.px(96)        # 保底高度
        g_min = t.px(60)

        room = flex - g_min
        if room >= d_max + l_max:
            drop_h, list_h = d_max, l_max
        elif room > 0:
            # 空间不够就按比例压，但不跌破各自下限
            r = float(room) / (d_max + l_max)
            drop_h = max(d_min, int(d_max * r))
            list_h = max(l_min, int(l_max * r))
        else:
            drop_h, list_h = d_min, l_min

        log_h = flex - drop_h - list_h
        # 日志区下限分两档，不能一味要大。
        #
        # 宽裕时给 84（约四行 11 号字）——「这 3 条没译出来」「曲线文字还有
        # 6 处改不动」这些判断要不要重跑的凭据全在日志里，只给一条细线等于没提示。
        #
        # 但 656 高的窗口（1366 屏 @125%，很常见的笔记本）连 44 都紧张：
        # 硬保 84 会把「开始转换」挤成 1 像素高 —— 那是用户完成任务的唯一入口，
        # 比少看两行日志严重得多。所以空间不够时退回 46，先把按钮保住。
        log_min = t.px(84)
        if flex < t.px(82) + t.px(96) + log_min:
            log_min = t.px(46)
        if log_h < log_min:
            # 按「列表 → 拖拽区」的顺序让位。拖拽区放到最后压：它只是入口，
            # 真被压没了还有「选择文件」这条路，而列表要用来确认翻的是哪几份。
            need = log_min - log_h
            cut = min(need, max(0, list_h - int(l_min * 0.72)))
            list_h -= cut
            need -= cut
            if need > 0:
                cut = min(need, max(0, drop_h - int(d_min * 0.72)))
                drop_h -= cut
                need -= cut
            log_h = flex - drop_h - list_h

        # 极端矮窗口（1100x656 @125%，逻辑只有 525 高）的兜底。
        #
        # 上面那套「各保地板」的逻辑在这种尺寸下会算出负的日志高度，
        # 随后 config(height=max(log_h, 34)) 又把日志强行撑到 34，
        # 总高度超过容器 —— pack 从上往下分，最后的「开始转换」和进度条
        # 直接拿到 1 像素。这是 1366x768 笔记本 125% 缩放下的真实尺寸，
        # 不是构造出来的极端值。
        #
        # 这时只能牺牲到底：三块按比例分剩下的空间，日志可以为 0，
        # 但主按钮必须留住。
        if log_h < 0:
            r = max(0, flex) / float(d_max + l_max)
            drop_h = max(0, int(d_max * r))
            list_h = max(0, int(l_max * r))
            log_h = max(0, flex - drop_h - list_h)

        self.card_drop.config(height=max(drop_h, t.px(24)))
        self.card_list.config(height=max(list_h, t.px(24)))
        self.card_log.config(height=max(log_h, t.px(1)))
        # 布局分配记一笔 debug：客户报「日志框看不见」时，
        # 光看截图分不出是「算小了」还是「被 pack 挤掉了」，这四个数字能直接判。
        if runlog:
            runlog.debug("高度分配 avail=%s fixed=%s flex=%s → drop=%s list=%s "
                         "log=%s q_min=%s", avail, fixed, flex, drop_h, list_h,
                         log_h, g_min)

        # 高度分完了，再分宽度：预览占多少由窗口宽度决定
        self._fit_preview()

    def _fit_preview(self):
        """
        右侧预览区的宽度分配。

        三条约束，任何一条不满足就收起预览：

        · 预览最窄要 240 逻辑像素 —— 比这更窄时，A3 图纸上的字缩到
          三四个像素，预览就成了个装饰性的灰块，占地方还没用；
        · 左侧内容区最窄要 560 —— 那里面是三个下拉、文件列表、主按钮，
          挤到 560 以下「输出单位」那一行会被裁掉（历史上出过这个 bug，
          见 card_opt 上面的注释）；
        · Excel 页没有 PDF 可预览，直接收起。

        窗口宽到 1240（默认）时，预览拿 42%，约 500 像素，
        够看清 A3 图的说明文字；拉到全屏则封顶 680，再多也没意义 ——
        预览再宽，用户也不会在软件里做审图，最后还是导出去看。
        """
        t = self.theme
        holder = getattr(self, "preview_holder", None)
        if holder is None:
            return
        if self.sheet == XLS_SHEET or not self._preview_on or self.preview is None:
            holder.pack_forget()
            return

        total = self._size[0] - t.px(32)          # host 左右各 16
        gap = t.px(12)
        min_left = t.px(560)
        want = int(total * 0.42)
        want = max(t.px(300), min(want, t.px(680)))
        if total - want - gap < min_left:
            want = total - gap - min_left
        if want < t.px(240):
            holder.pack_forget()
            return

        holder.config(width=want)
        if not holder.winfo_ismapped():
            holder.pack(side="right", fill="both", padx=(gap, 0))

    def _toggle_preview(self):
        """收起 / 展开预览。收起来之后左栏变宽，适合小屏或只想专心看日志。"""
        self._preview_on = not self._preview_on
        self._fit_preview()
        if runlog:
            runlog.info("预览区%s", "展开" if self._preview_on else "收起")

    # ----------------------------- 三个下拉 -----------------------------
    def _fit_select(self, sel, cap):
        """
        按最长的那个选项把下拉框撑到刚好放得下，最多不超过 cap（逻辑像素）。

        为什么不能写死宽度：同一个选项中文「保持原样，不换算」是 8 个字，
        英文是「No conversion」，德语还会更长。固定 168 像素在英文界面下
        会把文字截成半句 —— 用户看不到自己选的是什么，等于这个下拉没做成。
        这里按当前字体量一遍再定宽，换语言、换字号、换主题都跟着对。
        """
        f = tkfont.Font(font=self.theme.font(self.theme.font_size))
        items = getattr(sel, "_items", None) or []
        need = max([f.measure(lbl) for _k, lbl in items] + [0])
        # 左右各 10 的留白 + 右端那个 ▾ 的位置
        w = need + self.theme.px(10) * 2 + self.theme.px(18)
        sel.config(width=min(w, self.theme.px(cap)))

    def _on_src_change(self, *a):
        """
        源语言变了，目标语言候选跟着变：同语种那一项要移除，
        「自动」项只在源语言是「自动」时才给。

        存盘放在这里而不是等用户点开始：这三个选择是「我以后都这么用」，
        不是「这一次这么用」，下次开程序还该是这个设置。
        """
        src = self.sel_src.get()
        items = i18n.dst_options(src)
        cur = self.sel_dst.get()
        self.sel_dst.set_items(items)
        keys = [k for k, _ in items]
        self.sel_dst.set_value(cur if cur in keys else keys[0])
        # 候选换了（比如从「自动」切到「中文」，最长项会变），宽度要重新量
        self._fit_select(self.sel_dst, 150)
        self.translator.set_direction(src=src, dst=self.sel_dst.get())

    def _on_dst_change(self, *a):
        self.translator.set_direction(dst=self.sel_dst.get())

    def _on_unit_change(self, *a):
        self.translator.set_direction(units=self.sel_unit.get())

    def _on_doc_change(self, *a):
        """
        切文档类型，只换翻译规则。

        输出单位已经固定成公制，这里不再联动改单位：旧版切到「文档」会把
        units 落到 keep，和「两张工作表统一公制」的口径冲突。单位下拉只剩
        一项，用户也改不动，再写一次 set_direction(units=...) 是无效操作。
        """
        if self.sel_doc is None:
            return
        dt = self.sel_doc.get()
        self.translator.set_direction(doc_type=dt)

    def _draw_progress(self):
        """自绘进度条：Tk 原生 ttk 进度条在高分屏上又丑又不跟主题"""
        t = self.theme
        self.pbar.delete("all")
        w = self.pbar.winfo_width()
        h = t.px(5)
        if w < 4:
            return
        # 没开始跑的时候不画轨道：一条通长的空灰线看着像根莫名其妙的分隔线，
        # 宁可空着。控件本身留着占位，进度开始时不会跳版。
        if self._pbar_max <= 0 or self._pbar_value <= 0:
            return
        frac = min(1.0, self._pbar_value / self._pbar_max)
        y = h / 2
        # 用圆头粗线代替矩形：两端自带圆角，细长条也能看出是进度条不是分割线
        self.pbar.create_line(0, y, w, y, width=h, fill=CARD_BG_ALT,
                              capstyle="round")
        if frac > 0:
            self.pbar.create_line(0, y, max(h, int(w * frac)), y, width=h,
                                  fill=t.accent, capstyle="round")

    def set_progress(self, done, total):
        self._pbar_value = done
        self._pbar_max = max(total, 1)
        self._draw_progress()

    # ----------------------------- 外观应用 -----------------------------
    def apply_ui_config(self, ui_cfg):
        """设置里改完外观，就地重建界面，不要求用户重启"""
        self.theme = Theme(ui_cfg)
        self.theme.init_scale(self.win)
        # 先换全局颜色名，再重建控件 —— 顺序反了的话新控件拿到的还是旧色
        self._apply_palette_names()
        # 换主题后，之前生成的圆角图、按钮底色都是旧颜色，必须整块重画。
        # body 本身也要重建：它上面挂着所有子控件，销毁后原对象已经没用了。
        #
        # 预览面板要先显式销毁：它自带一条渲染线程和一个 after 轮询，
        # 控件被 Tk 递归销毁时 Python 侧的 destroy 并不会被调到，
        # 那条轮询会继续对着已经不存在控件跑。
        if getattr(self, "preview", None) is not None:
            try:
                self.preview.destroy()
            except Exception:
                pass
            self.preview = None
        for child in list(self.win.winfo_children()):
            # 设置窗口是主窗口的 Toplevel 子窗口，不能跟着一起销毁：
            # 点「保存并关闭」时它正在自己的回调里，销毁掉之后就再也关不掉了
            if isinstance(child, tk.Toplevel):
                continue
            child.destroy()
        self.body = tk.Frame(self.win, bg=GLASS_TINT)
        self.body.pack(fill="both", expand=True)
        self.win.configure(bg=GLASS_TINT)
        self._build_ui()
        self._refresh_count()
        self._fill_list()
        self.refresh_strip()
        self._draw_progress()
        # 重建后「转 Word」默认是灰的，但这一轮翻好的文件还在登记表里。
        # 不接回来的话，用户改个配色再想转 Word，按钮就点不动了，
        # 只能把图纸重翻一遍。
        if getattr(self, "btn_word", None) is not None and self.word_jobs:
            self.btn_word.set_enabled(not self.busy)
        # 预览也是新建的，得把当前文件重新喂进去。
        # 不接回来的话，用户改一下字号或配色，右边预览就变成一片空白 ——
        # 而他刚刚看的正是这份图纸。
        if self.preview is not None and self._preview_path:
            try:
                self._preview_src(self._preview_path)
            except Exception:
                pass
        self._apply_opacity()
        self._apply_shape()

    # ----------------------------- 状态条 -----------------------------
    def refresh_strip(self):
        t = self.translator
        usage = t.llm.usage
        w = self.strip
        w.config(state="normal")
        w.delete("1.0", "end")
        if t.llm_ready():
            # 状态条上只放服务商的短名：中文表写作「阿里通义千问（DashScope
            # 兼容模式）」这种，括注放进来会把后面「模型名」挤到看不见。
            # 中英文的括注符号不一样，两种括号都要切
            key = t.cfg.get("llm", {}).get("provider")
            if t.llm.is_local():
                # 「本机部署」比 "Local model (ollama / LM Studio / vLLM)" 短得多，
                # 而且状态条上用户最想看到的是「有没有出网」这个结论
                name = T("本机部署")
            else:
                name = re.split(r"[（(]", preset_label(key))[0].strip()
            w.insert("end", T("AI 接口："), "dim")
            w.insert("end", T("已启用"), "ok")
            w.insert("end", f" · {name} · {t.llm.model}", "val")
            if self.balance_amount is not None:
                w.insert("end", i18n.fmt(" · 余额 ¥{v:.2f}", v=self.balance_amount), "ok")
            w.insert("end", "\n" + usage.summary(t.llm.is_local()).replace("本次 ", "本次消耗："),
                     "dim")
        else:
            w.insert("end", T("AI 接口："), "dim")
            w.insert("end", T("未配置"), "warn")
            w.insert("end", T(" —— 只能靠本地术语库 + 免费机翻，长句译不了多少，"
                              "且免费机翻每天有配额、容易失败。"), "dim")
            w.insert("end", "\n" + T("点右上角「设置」填自己的 key 就能解决。"), "dim")
        w.config(state="disabled")

    def set_balance_text(self, text, amount):
        self.balance_text = text
        self.balance_amount = amount
        self.refresh_strip()

    def _open_settings(self):
        if self.dlg is not None:
            try:
                self.dlg.win.lift()
            except Exception:
                pass
            return
        self.dlg = SettingsDialog(self)

    # ----------------------------- 文件 -----------------------------
    @staticmethod
    def _short_name(path, limit=40):
        """列表里只显示文件名，过长就截断 —— 图纸名往往又长又是英文，
        整串塞进 Listbox 会横向溢出，看着像界面坏了"""
        n = os.path.basename(path)
        return n if len(n) <= limit else n[:limit - 1] + "…"

    def _fill_list(self):
        """按 self.files 重画列表，并处理空态"""
        self.listbox.delete(0, "end")
        for p in self.files:
            self.listbox.insert("end", "  " + self._short_name(p))
        self._refresh_count()
        try:
            if self.files:
                self.lbl_empty.place_forget()
            else:
                self.lbl_empty.place(relx=0.5, rely=0.5, anchor="center")
        except Exception:
            pass

    def _clean_paths(self, paths):
        """把拖进来/选进来的字符串收拾成一份去重后的路径清单。

        PDF 页只收 .pdf，Excel 页只收 .xlsx；拖拽事件给的是 Windows 风格
        的一串路径，重复拖同一份要过滤掉，否则列表里会翻两遍。
        """
        ext = ".xlsx" if self.sheet == XLS_SHEET else ".pdf"
        out = []
        for p in paths:
            p = (p or "").strip()
            if p.lower().endswith(ext) and os.path.isfile(p) and p not in out:
                out.append(p)
        return out

    def _add_paths(self, paths):
        """追加到待翻译列表（「选择文件」用）。返回实际加入的条数。"""
        added = 0
        for p in self._clean_paths(paths):
            if p not in self.files:
                self.files.append(p)
                added += 1
        if added:
            self._fill_list()
            # 列表本来是空的 → 第一份自动上预览。已经有一份在预览里就不动：
            # 用户可能正看着它，追加几份就换掉画面没有任何理由。
            if self.sheet == PDF_SHEET and not self._preview_path:
                self._preview_src(self.files[0])
        return added

    def _replace_paths(self, paths):
        """
        用这一批文件替换待翻译列表（拖拽用）。

        为什么拖拽是替换而不是追加：
        用户的直觉是「我拖了什么，就翻什么」。原来的做法是往后追加，
        上一次翻过的文件还赖在列表里，这次再点开始就会先翻旧的那份 ——
        客户就踩到了这个坑：拖入新图纸，结果日志里跑的是上一份。
        想攒一批再翻，用「选择文件」多次添加即可（那条路仍是追加）。

        返回 (放入的份数, 被移出的份数)。磁盘上的 PDF 一概不动。
        """
        clean = self._clean_paths(paths)
        if not clean:
            return 0, 0
        dropped = len([p for p in self.files if p not in clean])
        self.files = clean
        self._fill_list()
        # 拖进来就是要翻这几份，预览直接给第一份
        if self.sheet == PDF_SHEET:
            self._preview_src(clean[0])
        return len(clean), dropped

    def _on_drop(self, event):
        if self.busy:
            self._say(T("正在转换，等这一轮跑完再拖文件进来。"), "warn")
            return
        paths = [(a or b).strip() for a, b in re.findall(r"\{([^}]+)\}|(\S+)", event.data)]
        n, dropped = self._replace_paths(paths)
        if not n:
            return
        if dropped:
            # 移出列表这件事必须说清楚：用户可能上一轮特意攒了清单，
            # 一拖就被顶掉会以为文件丢了。强调「磁盘上的没动」。
            self._say(i18n.fmt("已换成刚拖入的 {n} 个文件，原来列表里的 {d} 个已移出"
                               "（磁盘上的 PDF 没动）。要接着翻那几份，"
                               "用「选择文件」加回来。", n=n, d=dropped), "ok")
        else:
            self._say(i18n.fmt("已加入 {n} 个文件。", n=n), "ok")

    def _pick_files(self):
        if self.busy:
            return
        if self.sheet == XLS_SHEET:
            picked = filedialog.askopenfilenames(
                title=T("选择 Excel 表格"),
                filetypes=[(T("表格文件"), "*.xlsx")])
        else:
            picked = filedialog.askopenfilenames(title=T("选择 PDF 图纸"),
                                                 filetypes=[(T("PDF 文件"), "*.pdf")])
        self._add_paths(list(picked))

    def _remove_selected(self):
        # 转换中不让改列表：worker 手里正攥着这一轮的清单，
        # 边跑边删会让「第几份 / 共几份」的进度对不上
        if self.busy:
            return
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            self.files.pop(i)
        self._fill_list()

    def _clear_files(self):
        if self.busy or not self.files:
            return
        # 清空会丢掉用户攒了一路的清单，先确认一下
        if not messagebox.askokcancel(
                T("清空列表"),
                i18n.fmt("要移除列表里的 {n} 个文件吗？\n"
                         "只是从列表里拿掉，磁盘上的文件不会被删除。",
                         n=len(self.files)),
                parent=self.win):
            return
        self.files.clear()
        self._fill_list()
        if self.sheet == PDF_SHEET:
            self._preview_src(None)

    def _refresh_count(self):
        self.lbl_count.config(text=i18n.fmt("待翻译文件（{n}）", n=len(self.files)))

    def _dequeue(self, path):
        """
        把已经翻完的这份从「待翻译」列表里拿掉。只改列表，磁盘上的 PDF 不动。

        列表的语义就是「还没翻的」：翻过的不划掉，用户下次拖入新文件时
        就会看到旧的一起排在前面，再点开始又把它翻一遍。
        """
        try:
            self.files.remove(path)
        except ValueError:
            # 执行期间列表被改过（理论上点「选择文件」已被 busy 拦住，
            # 这里只是兜底），找不到就什么也不做
            return
        self._fill_list()

    def _pick_outdir(self):
        d = filedialog.askdirectory(title=T("选择输出目录"))
        if d:
            self.out_dir = d
            self.lbl_out.config(text=d)

    # ----------------------------- 转 Word -----------------------------
    # 为什么按钮只在翻完之后才可用，而不是「拖进 PDF 就能转」：
    # 转的是**译文** PDF（中文已经换掉了、单位已经换算过了），
    # 拿原文去转只会得到一份「能改字的原图」。与其让用户点了才发现不对，
    # 不如先让他把这一轮的翻译跑完。

    def _word_auto(self):
        """设置里勾了「翻译完自动导出」就返回真。配置坏了当没勾"""
        try:
            return bool((self.cfg.get("export") or {}).get("word_auto"))
        except Exception:
            return False

    def fb_include_docs(self):
        """
        报告问题要不要连带图纸。

        默认关，而且只有用户自己到设置里打开才生效 —— 图纸是客户资料，
        「点报告问题」不等于「同意把图纸发出去」，这两件事必须分开授权。
        """
        try:
            return bool((self.cfg.get("feedback") or {}).get("include_docs"))
        except Exception:
            return False

    def _export_one(self, pdf_path, docx_path, mode=None):
        """
        转一份，返回 (是否成功, 说明)。在工作线程里调用。

        单独抽出来是为了让「按钮」和「自动」两条路共用同一段逻辑 ——
        两份实现早晚会分叉，比如一边改了 dpi、另一边没改，
        用户会发现同一次翻译里手转的和自动转的不一样。

        mode：
            "doc"     重建结构（真表格 + 真段落），给询价单、规格书这类文档用
            "drawing" 底图 + 浮动文本框，给图纸用
            None      现场判断（见 core.word_doc.detect_mode）
        """
        from core import word_export
        from core import word_doc
        name = os.path.basename(pdf_path)
        if not os.path.exists(pdf_path):
            return False, i18n.fmt("找不到译文：{f}", f=name)
        if mode is None:
            mode = word_doc.detect_mode(pdf_path)
        try:
            if mode == "doc":
                info = word_doc.export_pdf_doc(
                    pdf_path, docx_path,
                    # 进度只推进度条，不往日志里写：一页一行会把已有的翻译日志
                    # 冲得看不见，而转 Word 只要看「有没有出文件」就够了
                    progress=lambda d, t, m: self.msg_q.put(("progress", (d, t))))
            else:
                info = word_export.export_pdf(
                    pdf_path, docx_path, dpi=word_export.DPI_DEFAULT,
                    progress=lambda d, t, m: self.msg_q.put(("progress", (d, t))))
        except Exception as exc:
            # 报类型名和原文：单纯「转 Word 失败」没法排查，
            # 而这几种失败（文件被占用、磁盘满、docx 组件缺失）表现完全不同
            return False, i18n.fmt("转 Word 失败（{e}）",
                                   e=f"{type(exc).__name__}: {exc}")
        mb = os.path.getsize(docx_path) / 1048576.0
        # 文档模式转出来只有几十 KB（没有底图），按 MB 格式化会显示成 0.0 MB，
        # 看着像「什么都没生成」。不满 1 MB 就报 KB。
        size_txt = (f"{mb:.1f} MB" if mb >= 1
                    else f"{max(1, round(mb * 1024))} KB")
        if mode == "doc":
            return True, i18n.fmt(
                "已导出 {f}：{n} 页、{t} 个表格、{g} 张图、{sz}（按文档转，能加行改列）",
                f=os.path.basename(docx_path), n=info["pages"],
                t=info["tables"], g=info.get("figures", 0), sz=size_txt)
        return True, i18n.fmt(
            "已导出 {f}：{n} 页、{b} 个可编辑文本框、{sz}",
            f=os.path.basename(docx_path), n=info["pages"],
            b=info["boxes"], sz=size_txt)

    def _word_worker(self, jobs, modes=None):
        """按钮点下去之后的批处理。跑在工作线程，进度用消息送回主线程"""
        from core import word_doc
        done = 0
        used_doc = False
        for i, (pdf, dx) in enumerate(jobs, 1):
            mode = (modes or {}).get(pdf)
            if mode is None:
                mode = word_doc.detect_mode(pdf)
            self.msg_q.put(("log", (i18n.fmt(
                "转 Word（{i}/{n}）：{f} · {m}",
                i=i, n=len(jobs), f=os.path.basename(pdf),
                m=T("按文档转") if mode == "doc" else T("按图纸转")), "accent")))
            ok, msg = self._export_one(pdf, dx, mode)
            if ok:
                done += 1
                used_doc = used_doc or mode == "doc"
                self.msg_q.put(("log", ("   " + msg, "ok")))
            else:
                self.msg_q.put(("log", ("   " + msg, "err")))
        if done:
            # 这句必须说。用户看到「可以编辑」会以为整页都能改，
            # 结果去点尺寸数字点不动，会当成 bug 报回来。
            self.msg_q.put(("log", (T("线条和转曲的尺寸数字是底图，改不动；"
                                      "对外交付请用 PDF。")
                                    if not used_doc else
                                    T("按文档转出来的目标是接着编：表格能加行改列，"
                                      "版式会重排，跟原文不会一模一样。"), "dim")))
        self.msg_q.put(("worddone", (done, len(jobs))))

    def _export_word(self):
        """「转 Word」按钮：把这一轮已经翻好的文件各出一份 docx"""
        if self.busy:
            return
        jobs = [(p, d) for p, d in self.word_jobs if os.path.exists(p)]
        if not jobs:
            self._say(T("还没有可转的文件。先翻译，翻完再点这里。"), "warn")
            return

        # 有文档就跟用户确认一次：文档和图纸要的转法正好相反，
        # 自动判断猜错一次，用户拿到的就是不能编的图。
        # 图纸不弹窗 —— 那是绝大多数情况，不该每次都被问一句。
        from core import word_doc
        modes = {}
        for p, _d in jobs:
            modes[p] = word_doc.detect_mode(p)
        n_doc = sum(1 for m in modes.values() if m == "doc")
        if n_doc:
            from tkinter import messagebox
            ask = i18n.fmt(
                "其中 {n} 份看起来是文档（有整页表格）。\n\n"
                "是：按文档转 —— 表格还原成 Word 表格，能加行改列，版式会重排。\n"
                "否：按图纸转 —— 保持版式，但整页是一张图加浮字，不能加行。",
                n=n_doc)
            if not messagebox.askyesno(T("转成哪种 Word？"), ask, parent=self.win):
                modes = {p: "drawing" for p in modes}

        self.busy = True
        self.btn.set_enabled(False)
        self.btn_word.set_enabled(False)
        self.btn_word.set_text(T("转换中…"))
        threading.Thread(target=self._word_worker, args=(jobs, modes),
                         daemon=True).start()

    # ----------------------------- 日志 -----------------------------
    def _say(self, text, tag="dim"):
        """
        界面日志。同时抄一份进运行日志文件。

        为什么界面和文件要各留一份：界面是给用户当场看的，关窗即失；
        文件是给我们事后查的，客户昨天那次现在还在。两边内容一样，
        但用途不同 —— 所以这里只管往两边各写一次，不做任何过滤。

        级别按 tag 映射：err 记成 error，warn 记成 warning，其余 info。
        排查时按级别筛一遍，就能把「正常的进度」和「真的出事了」分开。
        """
        self.log.config(state="normal")
        self.log.insert("end", text + "\n", tag)
        self.log.see("end")
        self.log.config(state="disabled")
        if runlog:
            try:
                msg = text
                if tag == "err":
                    runlog.error("%s", msg)
                elif tag == "warn":
                    runlog.warn("%s", msg)
                else:
                    runlog.info("%s", msg)
            except Exception:
                pass

    # ----------------------------- 预览 -----------------------------
    #
    # 预览和数据流是三件事，别混着理解：
    #   源文件 → set_source（拖进来、点列表里某一项时触发）
    #   成品   → set_output（这一份翻完时触发，用户手动翻过页就不抢画面）
    #   收起   → Excel 页、窗口太窄、用户点了 ×
    def _preview_src(self, path=None):
        """预览某份源文件。path 为空时取列表第一份。"""
        if self.preview is None or self.sheet != PDF_SHEET:
            return
        if path is None:
            path = self.files[0] if self.files else None
        self._preview_path = path
        # 用户主动选了一份新的 → 重新接管自动跟随，之后成品出来可以跳
        self._preview_locked = False
        self.lbl_foot.config(text="")
        if path:
            self.preview.set_source(path)
        else:
            self.preview.clear()

    def _preview_out(self, path):
        """
        这一份翻完了，跳到成品。

        用户如果正在预览里翻页看细节，就不动他的画面 —— 成品一出来就把
        页面换掉，等于正看着的书被人抽走。只在底部提示一句「已生成」。

        注意「不动画面」只该管画面。早先这里直接 return，成品连登记都没做，
        于是「译文」按钮一直是灰的、点了没反应（2026-12-08 客户反馈）——
        底部明明写着已生成，却打不开。现在改成：照样载入、照样点亮按钮，
        只不切画面；用户点「译文」时再切，且停在他原来那一页。
        """
        if self.preview is None or self.sheet != PDF_SHEET:
            return
        if self._preview_locked:
            self.preview.set_output(path, activate=False)
            try:
                self.lbl_foot.config(
                    text=i18n.fmt("译文已生成：{f}（预览保持在你正在看的位置）",
                                  f=os.path.basename(path)))
            except Exception:
                pass
            return
        self._preview_path = path
        self.preview.set_output(path)

    def _on_list_select(self, event=None):
        """点了列表里某一份 → 预览它。"""
        if self.sheet != PDF_SHEET or self.preview is None:
            return
        try:
            sel = self.listbox.curselection()
        except Exception:
            return
        if not sel:
            return
        i = sel[0]
        if 0 <= i < len(self.files):
            self._preview_src(self.files[i])

    def _on_preview_action(self):
        """用户在预览里操作过（翻页 / 切原文译文 / 缩放）。"""
        self._preview_locked = True

    # ----------------------------- 反馈 -----------------------------
    # 每次运行最多自动发几份。反复失败的场景（同一份坏文件连点五次）
    # 不该把开发者邮箱刷满。
    AUTO_REPORT_MAX = 3

    def _auto_report(self, exc):
        """
        转换抛异常时自动上报：建包 → 投递 → 在日志里留一行结果。

        为什么自动（2026-12-09 定）：出问题时用户最没耐心，也最不知道
        该怎么描述；让他先点窗口、再找文件、再发微信，十有八九就放弃了，
        而这类异常恰恰是最需要现场材料的一种。所以默认替用户做完，
        只告诉他结果，不要求他配合任何一步。

        去重：同一异常签名一次运行只发一次；总数上限 AUTO_REPORT_MAX。
        带不带图纸：绝不带 —— 用户没有对这一次做过任何授权。
        """
        if feedback_mod is None:
            return
        if self._auto_report_count >= self.AUTO_REPORT_MAX:
            return
        sig = "%s: %s" % (type(exc).__name__, str(exc)[:80])
        if sig in self._auto_reported:
            return
        self._auto_reported.add(sig)
        self._auto_report_count += 1

        cfg = dict(self.cfg or {})
        src = list(self._task_src)
        out = list(self._task_out)
        extra = {"自动上报": True, "异常": sig}

        def run():
            # 工作线程不碰任何 Tk 对象，只往队列里放结果
            try:
                zp, _sum = feedback_mod.build(
                    desc="自动上报：转换过程中抛出异常",
                    src_files=src, out_files=out,
                    include_source=False, include_output=False,
                    extra=extra)
                ok, note, _ch = feedback_mod.deliver(zp, cfg)
            except Exception as exc2:
                if runlog:
                    runlog.exception("自动上报失败")
                ok, note = False, str(exc2)
            if ok:
                msg = T("   这次出错的信息已自动发给开发者（不含图纸），"
                        "你不用再做别的。")
            else:
                msg = "   " + i18n.fmt("出错信息没能自动发出（{r}），"
                                       "已保存在本机。", r=note)
            self.msg_q.put(("log", (msg, "dim")))

        try:
            threading.Thread(target=run, name="auto-report", daemon=True).start()
        except Exception:
            pass

    def _open_feedback(self):
        """
        打开「报告问题」。

        没有本轮任务也允许开 —— 用户可能刚开程序就发现某个界面问题。
        这时源文件清单退化成当前待翻译列表，成品为空（勾选框会自动禁用）。
        """
        if FeedbackDialog is None:
            d = ""
            try:
                from core import paths as _p
                d = _p.LOG_DIR
            except Exception:
                pass
            messagebox.showinfo(
                T("报告问题"),
                T("诊断组件没有加载成功，无法自动打包。\n"
                  "可以手动把 logs 目录里的日志文件发给我们：\n") + d,
                parent=self.win)
            return
        if self._fb_dlg is not None:
            try:
                self._fb_dlg.win.deiconify()
                self._fb_dlg.win.lift()
                return
            except Exception:
                self._fb_dlg = None
        src = list(self._task_src) or list(self.files)
        out = list(self._task_out)
        try:
            self._fb_dlg = FeedbackDialog(self, src_files=src, out_files=out,
                                         stats=self._task_stats)
            self._fb_dlg.win.bind(
                "<Destroy>", lambda e: setattr(self, "_fb_dlg", None), add="+")
        except Exception:
            if runlog:
                runlog.exception("打开反馈窗失败")
            self._fb_dlg = None

    def _open_logs(self):
        """打开日志目录。用户想自己看一眼、或者手动发文件时用得上。"""
        d = ""
        try:
            from core import paths as _p
            d = _p.LOG_DIR
        except Exception:
            d = ""
        if not d or not os.path.isdir(d):
            messagebox.showinfo(T("运行日志"),
                                T("还没有写过日志文件。"), parent=self.win)
            return
        try:
            os.startfile(d)
        except Exception:
            try:
                subprocess.Popen(["explorer", d])
            except Exception:
                messagebox.showinfo(T("运行日志"), d, parent=self.win)

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.msg_q.get_nowait()
                if kind == "log":
                    self._say(*payload)
                elif kind == "cfglog":
                    if self.dlg:
                        self.dlg.on_test_result(*payload)
                elif kind == "cfgbal":
                    if self.dlg:
                        self.dlg.on_balance_result(*payload)
                elif kind == "progress":
                    self.set_progress(*payload)
                elif kind == "dequeue":
                    # 工作线程报告「这份翻完了」。改列表和重画界面必须在主线程，
                    # Tk 控件不是线程安全的
                    self._dequeue(payload)
                elif kind == "wordjob":
                    # 这份的译文出来了，登记成「可转 Word」。
                    # 只登记不转：多数图纸要的是 PDF，多出一份几兆的 docx
                    # 只是占地方（要不要每次都出，见设置里的自动开关）
                    if self.btn_word is not None and payload not in self.word_jobs:
                        self.word_jobs.append(payload)
                        self.btn_word.set_enabled(not self.busy)
                elif kind == "preview":
                    # 这份的译文已经写进磁盘，切过去让用户当场看效果。
                    # 清单也在主线程维护，不去 worker 那边改共享 list ——
                    # 两个线程同时 append 虽然不会崩，但「报告问题」读到的
                    # 可能是半份清单，不如让唯一的消费者顺手记下来。
                    if payload not in self._task_out:
                        self._task_out.append(payload)
                    self._preview_out(payload)
                elif kind == "worddone":
                    ok, total = payload
                    self.busy = False
                    self.btn.set_enabled(True)
                    if self.btn_word is not None:
                        self.btn_word.set_text(T("转 Word"))
                        self.btn_word.set_enabled(bool(self.word_jobs))
                    self.set_progress(0, 1)
                    if ok < total:
                        self._say(i18n.fmt("Word 导出：成功 {a} 份，失败 {b} 份。",
                                           a=ok, b=total - ok), "warn")
                elif kind == "strip":
                    self.refresh_strip()
                elif kind == "ask":
                    # 工作线程要一个回答。弹窗必须在主线程做，结果用 Event 送回去
                    title, question, ev, box = payload
                    try:
                        box["answer"] = messagebox.askyesno(title, question)
                    except Exception:
                        box["answer"] = False
                    finally:
                        ev.set()
                elif kind == "done":
                    self.busy = False
                    self.btn.set_enabled(True)
                    self.btn.set_text(T("开始转换"))
                    # 「转 Word」必须在这里接回来。
                    # 登记 wordjob 的时刻一定还在翻译过程中（busy=True），那时
                    # 只能保持禁用；翻译收尾如果不把状态补上，按钮就一直是灰的 ——
                    # 用户翻完点不动，只能重翻一遍才拿得到 docx。1.2.0~1.3.1
                    # 一直是这个症状，之前的端到端检查直接塞 word_jobs，
                    # 绕过了「busy 时登记」这一步，所以没抓到。
                    if self.btn_word is not None:
                        self.btn_word.set_enabled(bool(self.word_jobs))
                    self.set_progress(0, 1)
                    if payload and payload[0] == "__xlsx__":
                        self._finish_xlsx(*payload[1:])
                    else:
                        self._finish(*payload)
        except queue.Empty:
            pass
        self.win.after(80, self._poll_queue)

    # ----------------------------- 转换 -----------------------------
    def _start(self):
        if self.sheet == XLS_SHEET:
            return self._start_xlsx()
        if self.busy:
            return
        if not self.files:
            self._say(T("还没有文件。先拖一份 PDF 进来。"), "warn")
            return

        self.busy = True
        self.btn.set_enabled(False)
        self.btn.set_text(T("转换中，请稍候…"))
        # 新一轮开始，上一轮登记的可转文件作废（路径可能已经换了目录）
        self.word_jobs = []
        if self.btn_word is not None:
            self.btn_word.set_enabled(False)
        # 「报告问题」要用的是**这一轮**的材料，不是上一轮的。
        # 用户翻完看到成品不对马上反馈，那时如果清单还挂着上一轮的文件，
        # 包里带的就是别的图纸 —— 比不带更糟。
        self._task_src = list(self.files)
        self._task_out = []
        self._task_stats = {}
        # 新一轮自动跟随成品，上一轮的手动锁定作废
        self._preview_locked = False
        self.lbl_foot.config(text="")
        if runlog:
            runlog.clear_task()
            runlog.note_task(
                文件数=len(self.files),
                第一份=os.path.basename(self.files[0]) if self.files else "",
                方向="%s → %s" % (self.sel_src.get(), self.sel_dst.get()),
                文档类型=(self.sel_doc.get() if self.sel_doc is not None
                          else "—"),
                输出目录=(self.out_dir or "源文件旁"),
                模型=getattr(self.translator.llm, "model", ""),
            )
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")
        self._say(i18n.fmt("开始处理 {n} 个文件", n=len(self.files)) + "\n", "hi")
        # 把三个下拉的当前值再同步一次：用户可能在上一轮之后改过设置，
        # 而 set_direction 已经存进配置，这里只是确保内存里也一致
        self.translator.set_direction(src=self.sel_src.get(),
                                      dst=self.sel_dst.get(),
                                      units=self.sel_unit.get())
        if not self.translator.llm_ready():
            self._say(T("提示：没有配置 AI 接口，长句只能交给免费机翻；它每天有配额，"
                        "用完后该句保留原文。") + "\n", "warn")

        self.translator.llm.usage.reset_session()
        # 快照这一轮要翻的清单：worker 跑起来之后列表还会变 ——
        # 每翻完一份就把它从「待翻译」里划掉，直接拿 self.files 迭代
        # 会在遍历途中被改，导致漏翻或多翻。
        threading.Thread(target=self._worker, args=(list(self.files),),
                         daemon=True).start()

    def _ask_main(self, title, question, timeout=300):
        """
        从工作线程请求主线程弹确认框，阻塞等用户点选。

        为什么不能在工作线程里直接调 messagebox：Tk 不是线程安全的，
        在非主线程弹窗会卡死或整窗无响应。只能走消息队列回到主线程，
        再用 Event 把结果带回来。

        超时按「否」处理：用户走开了不该把转换线程永远挂住。
        """
        ev = threading.Event()
        box = {"answer": False}
        self.msg_q.put(("ask", (title, question, ev, box)))
        ev.wait(timeout)
        return box["answer"]

    def _worker(self, batch):
        outputs = []      # 各份的主交付物（翻译版），只用于记账归属
        folders = []      # 本轮生成的输出文件夹，完成时按文件夹展示
        # 哪些文件夹没出标注版、以及为什么。三种原因给的说明完全不同：
        # 用户选了保持原样、图纸本来就没有要换的数、图像模式定位不到数值。
        # 混成一句「没有可换算的数值」，后两种情况下是错的。
        mark_skip = {}
        # 本轮曲线文字（转曲）的账：改成了几处、剩下几处仍是原文。
        # 收尾时要单独说一句 —— 这类字看不见文字层，用户只能靠这句提示
        # 知道「图上还有没有英文」，埋在中间的日志里等于没说。
        outline_total = {"fixed": 0, "left": 0}
        mode = self.translator.unit_mode
        try:
            for idx, path in enumerate(batch):
                name = os.path.basename(path)
                self.msg_q.put(("log", (f"── {name}", "accent")))

                info = pdf_engine.analyze_pdf(path)
                # 「报告问题」里最值钱的一段上下文：这一份到底被识别成了什么。
                # 「一行都没翻出来」和「翻出来 84 条但译错了」是两种完全不同的
                # 故障，靠这五个数字就能分开。
                if runlog:
                    runlog.note_task(
                        当前文件=name,
                        页数=info["pages"],
                        可提取字符=info["chars"],
                        位图=info["images"],
                        转曲页数=len(info.get("traced_pages") or []))
                self.msg_q.put(("log", (
                    i18n.fmt("   共 {p} 页 · 可提取文字 {c} 个字符 · 位图 {i} 张",
                             p=info["pages"], c=info["chars"], i=info["images"]), "dim")))
                if info["scan_like"] and not info["traced"]:
                    self.msg_q.put(("log", (
                        T("   注意：这份文件几乎没有可选中的文字（疑似扫描件），"
                          "将只依赖位图 OCR，效果可能有限。"), "warn")))

                # 文字已转成曲线：常规流程一条都翻不出来。
                # 必须拦下来 —— 不拦的话会照常输出一份和原文几乎一样的「翻译版」，
                # 用户以为成功了，实际一个字都没变（客户实际踩到过这个坑）。
                #
                # 判据必须是逐页的：2026-12-08 客户那份 11 页护栏图纸，
                # 第 1~9、11 页全是转曲，只有第 10 页带 6 张位图。
                # 按整份累加判「有没有位图」→ 认定不是转曲 → 走常规流程 →
                # 十页一条都翻不出来，日志里只剩「曲线文字改不动」。
                full_ocr = False
                if info["traced"]:
                    tp = info.get("traced_pages") or []
                    shown = "、".join(str(i + 1) for i in tp[:8])
                    if len(tp) > 8:
                        shown += " 等"
                    self.msg_q.put(("log", (
                        i18n.fmt("   这份 PDF 有 {n}/{p} 页的文字已转成曲线"
                                 "（CAD 导出时勾了「文字转曲」），提取不到可编辑文字。",
                                 n=len(tp), p=info["pages"]), "warn")))
                    if tp:
                        self.msg_q.put(("log", (
                            i18n.fmt("   转曲页：第 {p} 页", p=shown), "dim")))
                    self.msg_q.put(("log", (
                        T("   直接翻译不会有任何变化。要拿到干净译文，"
                          "请让制图方重新导出带文字的 PDF。"), "warn")))
                    if not image_text.ocr_available():
                        self.msg_q.put(("log", (
                            T("   已跳过。图像模式所需的 OCR 组件加载失败，"
                              "建议重新安装本程序。"),
                            "warn")))
                        continue
                    if not self._ask_main(
                            T("文字已转成曲线"),
                            i18n.fmt("这份 PDF 有 {n} 页的文字是图形，没有可编辑的"
                                     "文字层，常规翻译不会有任何变化。\n\n"
                                     "是否用图像模式尝试：把这 {n} 页整页识别，"
                                     "盖掉原文再写译文？其余页照常规处理。\n"
                                     "效果有限：字号会被压缩，个别位置可能压到线框。\n\n"
                                     "更好的办法是让制图方重新导出带文字的 PDF。",
                                     n=len(tp) or info["pages"])):
                        self.msg_q.put(("log", (T("   已跳过这份文件。"), "dim")))
                        continue
                    full_ocr = True


                # ---- 输出文件夹：一份源文件一个文件夹，文件夹名就是原文件名 ----
                plan = self._plan_outputs(path)
                folder = plan["folder"]
                out_path = plan["translated"]
                mark_path = plan["annotated"]
                try:
                    os.makedirs(folder, exist_ok=True)
                    # 源文件复制一份进文件夹：整个文件夹能独立拿出去，
                    # 对方拿到就能对照原文看译文，不用回头再要原图。
                    shutil.copy2(path, plan["source"])
                    self.msg_q.put(("log", (
                        i18n.fmt("   输出文件夹：{p}", p=folder), "dim")))
                except Exception as exc:
                    # 建文件夹失败就别装了，直接说清楚，别再往里写文件
                    self.msg_q.put(("log", (
                        i18n.fmt("   无法创建输出文件夹：{p}\n"
                                 "     {e}: {m}\n"
                                 "     请换一个输出目录（点「选择目录」）后重试。",
                                 p=folder, e=type(exc).__name__, m=exc), "err")))
                    continue

                self.msg_q.put(("progress", (idx, len(batch))))

                def on_page(done, total, msg):
                    self.msg_q.put(("log", ("    " + msg, "dim")))

                stats = {}
                # 每份文件单独记账，否则多份连跑时清单会串
                self.translator.reset_metric_report()
                # 必须显式传 translate_batch：不传的话 pdf_engine 会退化成
                # 一条一条调 translate_fn(text, lang)，句子之间不再并发，
                # 一份 2700 行的图纸能从二十几秒拖到几分钟
                #
                # render_preview 关掉：引擎默认会把预览图命名成
                # 「【翻译】xxx_预览.png」贴在 PDF 旁边，那是旧的散放做法。
                # 现在由下面自己调 render_comparison 输出到规定位置。
                #
                # unit_mode 一定要传：引擎要靠它决定「什么算需要换算」
                # 「单位声明改成哪边」「标注版标哪些数」。
                pdf_engine.process_pdf(path, out_path, self.translator,
                                       progress=on_page, stats_out=stats,
                                       translate_batch=self.translator.translate_many,
                                       annotate_path=mark_path,
                                       unit_mode=mode,
                                       render_preview=False,
                                       ocr_full_pages=full_ocr,
                                       # 只对真正转曲的那几页整页 OCR，
                                       # 夹在中间的位图页仍走常规位图识别
                                       traced_pages=info.get("traced_pages"),
                                       # 复核判「残留」和做语义抽查都要用到，
                                       # 显式传，别让引擎去猜 —— 猜错时
                                       # 残留检查会静默失效，等于这次复核白跑
                                       dst_lang=self.translator.dst_lang,
                                       reviewer=self.translator,
                                       # 文档类型：决定图片层 OCR 用哪套术语库、
                                       # 以及要不要做长度统一（米→毫米）
                                       doc_type=self.translator.doc_type)

                # ---- 译文一写出来就登记「可转 Word」 ----
                # 登记必须紧贴 process_pdf：后面还有计量校验、复核摘要、标注版、
                # 预览图十几步收尾，任一步抛异常都会跳出整个循环（外层只有一个
                # except），那时 PDF 明明已经在磁盘上，按钮却不会亮 —— 用户只能
                # 重翻一遍。原先登记放在这些步骤之后，就有这个窗口。
                # 只登记不转换：多数图纸要的是 PDF，多出一份几兆的 docx 只是
                # 占地方（要不要每次都出，见设置里的自动开关）。
                if _edition.word_export():
                    self.msg_q.put(("wordjob", (out_path, plan["word"])))

                # 译文已经落盘，让界面切预览过去。放在这里而不是整份收尾之后：
                # 后面还有计量校验、复核摘要、标注版、预览图十几步，任一步出问题
                # 都不该影响「让用户先看见译文」这件事。
                self.msg_q.put(("preview", out_path))

                # 复核还有没解决的问题：v1.0.9 起**不再拦文件**，文件照常生成，
                # 这里把清单完整打出来，让用户知道哪几处要自己看。
                # 早先的做法是「不过就不出文件」，实际用下来很糟 ——
                # 那些打回的位置恰恰是用户改不动的（一格 8pt 宽的版本号、
                # 印章里的汉字），他反复重跑，每次都只拿到一句「请处理后重跑」。
                review = stats.get("review")
                if stats.get("review_unresolved") and review is not None:
                    for line in review.lines():
                        self.msg_q.put(("log", (line, "warn")))
                    self.msg_q.put(("log", (
                        T("   文件已生成，上面这些位置保留了原文，"
                          "清单也写进了输出文件夹。"), "warn")))
                # 一条都没译出来时不能报「完成」：用户会以为成功了，
                # 拿着跟原文一样的文件继续往下走，最后发给客户才发现。
                # 注意文件仍然会生成（v1.0.9 起复核不拦文件），
                # 所以话要说准：是「没找到要译的字」还是「一条都没译成」，
                # 两者对用户意味着完全不同的下一步。
                if not stats.get("translated") and not stats.get("image_texts"):
                    if stats.get("targets"):
                        self.msg_q.put(("log", (
                            T("   一条都没有译成，输出的文件仍是原文，"
                              "清单见文件夹内「未译清单」。"), "warn")))
                    else:
                        self.msg_q.put(("log", (
                            T("   没有找到可翻译的文字，输出的文件与原件内容相同。"),
                            "warn")))
                else:
                    self.msg_q.put(("log", (
                        i18n.fmt("   完成：{a}/{b} 条已译 · 段落合并 {c} 处 · "
                                 "位图内文字 {d} 条",
                                 a=stats.get("translated", 0),
                                 b=stats.get("targets", 0),
                                 c=stats.get("paragraphs", 0),
                                 d=stats.get("image_texts", 0)), "ok")))
                if runlog:
                    runlog.note_task(
                        上次统计={"已译": stats.get("translated", 0),
                                 "目标": stats.get("targets", 0),
                                 "位图内文字": stats.get("image_texts", 0),
                                 "未译": stats.get("failed", 0)})
                # 复核结果要单独交代一句：用户得能确认「这份是核过才出的」，
                # 而不是又要自己翻一遍文件去找空白块
                if review is not None:
                    # 未通过时用告警色：这句话里写着「文件已照常生成」，
                    # 但底色是绿的会让人以为一切正常
                    self.msg_q.put(("log", ("   " + review.summary(),
                                            "warn" if review.blocking else "ok")))
                    # 打回重译过的要说明白：用户看到「重译过 5 处」才知道
                    # 这份文件不是一次就过的，哪些地方值得自己再看一眼
                    if len(review.history) > 1:
                        self.msg_q.put(("log", (
                            "   复核过程：" + " → ".join(review.history), "dim")))
                    # 有改不动的（印章水印）时，文件照样生成，但必须逐条摆出来，
                    # 不能让人以为整份都干净了
                    for line in review.tolerable_lines():
                        self.msg_q.put(("log", (line, "warn")))
                    if review.ai_checked == 0 and review.ai_note:
                        self.msg_q.put(("log", ("   " + review.ai_note, "dim")))
                # 翻译版是主交付物，记账时用它做归属
                outputs.append(out_path)
                # 产出文件夹在文件落盘这一刻就登记。
                # 原来登记在这串收尾的最后（Word、清单、日志全走完才记），
                # 结果 2026-12-09 那次收尾里的参数撞名异常把登记整段跳过：
                # 成品 3.4 MB 明明已经写好，界面却判「没有产出文件」，
                # 客户以为白跑一趟。登记必须紧跟落盘，不能被后面的
                # 「报告、清单、Word」取消掉 —— 那些都是附加物，失败也不该
                # 让一份已经存在的图纸变成不存在。
                folders.append(folder)

                # ---- 标注版 ----
                marks = stats.get("metric_marks") or 0
                if stats.get("annotate_error"):
                    self.msg_q.put(("log", (
                        i18n.fmt("   标注版没能生成（{e}）。翻译版是好的，可以正常用。",
                                 e=stats["annotate_error"]), "warn")))
                elif marks:
                    self.msg_q.put(("log", (
                        i18n.fmt("   标注版：{n} 处换算过的数值已标黄", n=marks), "ok")))
                    outputs.append(mark_path)
                elif mode == UNIT_KEEP:
                    self.msg_q.put(("log", (
                        T("   输出单位选了「保持原样」，未生成标注版。"), "dim")))
                    mark_skip[folder] = "keep"
                elif full_ocr:
                    # 图像模式下确实可能换算了（选英制时 mm 会变 inch），
                    # 但标黄要靠 PDF 的文字对象定位每个数字，转曲文件取不到
                    # 任何词，一笔都标不上。这时说「没有可换算的数值」是错的，
                    # 用户会以为图纸里的数字本就不用处理，回头对原图才发现对不上。
                    self.msg_q.put(("log", (
                        T("   图像模式不生成标注版：原文文字是曲线，"
                          "定位不到每个数值的位置。"), "dim")))
                    mark_skip[folder] = "image"
                else:
                    self.msg_q.put(("log", (
                        T("   这份文件没有可换算的数值，未生成标注版（两版内容会完全一样）"),
                        "dim")))
                    mark_skip[folder] = "none"

                # ---- 预览图：渲染译文的首页，不打开 PDF 也能一眼看效果 ----
                try:
                    pdf_engine.render_comparison(out_path, plan["preview"])
                except Exception as exc:
                    self.msg_q.put(("log", (
                        i18n.fmt("   预览图没能生成（{e}），不影响其它文件。",
                                 e=type(exc).__name__), "dim")))

                fixed = stats.get("unit_decl_fixed") or 0
                if fixed:
                    self.msg_q.put(("log", (
                        i18n.fmt("   单位声明栏已改写 {n} 处：{a}，并注明{a2}",
                                 n=fixed,
                                 a=T("改成毫米") if mode == UNIT_METRIC else T("改成英寸"),
                                 a2=T("原图英寸已换算") if mode == UNIT_METRIC
                                 else T("原图毫米已换算")), "ok")))
                    # 有的格子窄到只塞得下单位本身，注释放不进去。
                    # 不说清楚的话，用户会以为每处都带了「原图是英寸」的注解，
                    # 对着图纸找那行小字找不到
                    nonote = stats.get("unit_decl_nonote") or 0
                    if nonote:
                        self.msg_q.put(("log", (
                            i18n.fmt("   其中 {n} 处格子太窄，只写了单位、没放下"
                                     "「原图已换算」那行小字。",
                                     n=nonote), "dim")))
                miss = stats.get("untranslated") or []
                # 转曲文字：图上看得见、文字层里没有，程序够不着。
                # 它们也是「没译的」，必须算进未译条数 —— 否则标题写着「共 0 条」，
                # 图上却明明还有几行英文，这正是客户投诉过的那种自相矛盾。
                outlined = stats.get("outlined") or []
                # 字号被压到下限、几乎看不见但仍照写的那几条（定制版）。
                # 和「未译」是两回事：这些位置有译文，只是小到读不出来；
                # 不单独说，用户只会以为「翻得很干净」。
                small = stats.get("small_text") or []
                fixed_outline = stats.get("outlined_fixed") or 0
                outline_total["fixed"] += fixed_outline
                outline_total["left"] += len(outlined)
                if fixed_outline:
                    self.msg_q.put(("log", (
                        i18n.fmt("   曲线文字：{n} 处已就地改成中文"
                                 "（这些字是矢量轮廓，文字层里读不到）",
                                 n=fixed_outline), "ok")))
                # 未译清单始终写一份：没有未译就写「全部译出」。
                # 结构保持稳定，用户不用猜「这次是没漏，还是漏了没出清单」。
                miss_file = plan["untranslated"]
                try:
                    with open(miss_file, "w", encoding="utf-8") as f:
                        f.write(i18n.fmt("{name} 未译条目（共 {n} 条）",
                                         name=name, n=len(miss) + len(outlined))
                                + "\n\n")
                        if miss:
                            f.write(T("下面这些位置保留原文，没有译出。\n"
                                      "多为纯代号、人名、特殊符号或中英混排，"
                                      "硬翻反而毁图纸。\n\n"))
                            for pg, txt in miss:
                                f.write(i18n.fmt("第 {p} 页  {t}", p=pg, t=txt) + "\n")
                        elif not outlined:
                            f.write(T("全部译出，没有未译条目。") + "\n")
                        # 曲线文字单独一节：为什么没译和「故意保留原文」是两回事，
                        # 处理办法也不同（前者要找制图方重导，后者改不动也不必改）
                        if outlined:
                            f.write("\n\n" + T(
                                "曲线文字：导出时被转成了矢量轮廓，图上看得见、"
                                "文字层里却没有。\n"
                                "能和术语表对上的，程序已就地改成中文；"
                                "下面这些改不动，仍是原文 ——\n"
                                "对不上术语（不敢乱写），或者框里压着尺寸线"
                                "（盖掉会把线弄断）。\n"
                                "要改只能让制图方重新导出带文字的 PDF，"
                                "或者用本程序的图像模式整页重做一遍。\n\n"))
                            for pg, txt in outlined:
                                f.write(i18n.fmt("第 {p} 页  {t}", p=pg, t=txt) + "\n")
                        # 复核判出来的问题写进同一份清单。用户只需要看一个文件
                        # 就知道「哪里没翻、哪里要自己核」，拆成两份反而会漏看 ——
                        # 这份清单本来就是拿来对照原图逐处核的。
                        if review is not None and review.issues:
                            f.write("\n\n" + T("复核发现的位置：") + "\n")
                            for line in review.lines():
                                f.write(line + "\n")
                        # 字号偏小单独一节。它既不是「未译」也不是「译错」，
                        # 但客户会看到图上有一行字小到读不出 —— 不说清楚，
                        # 他会以为工具坏了重跑一遍，结果一模一样。
                        if small:
                            f.write("\n\n" + T(
                                "字号偏小的位置：\n"
                                "下面这些地方已经写上了译文，但原件的位置放不下、"
                                "程序又不许保留原文，\n"
                                "只能把字缩到很小。建议对照原图手工调整这一处。\n\n"))
                            for pg, src_t, dst_t in small:
                                f.write(i18n.fmt("第 {p} 页  {s} → {d}",
                                                 p=pg, s=src_t, d=dst_t) + "\n")
                except Exception as exc:
                    # 这里原来是一句 except: pass。后果是 2026-12-09 那次：
                    # fmt() 参数撞名，清单只写出一行标题就断了，界面照样
                    # 往下走「全部完成」，客户拿到一份没有内容的清单还以为
                    # 「这次没漏」。报告写不全必须让人知道，至少留进日志。
                    if runlog:
                        runlog.exception("未译清单写入失败（%s）", miss_file)
                    self.msg_q.put(("log", (
                        i18n.fmt("   未译清单没能写完整（{e}），"
                                 "译文文件本身不受影响。",
                                 e=type(exc).__name__), "warn")))
                if outlined:
                    self.msg_q.put(("log", (
                        i18n.fmt("   ✗ 还有 {n} 处曲线文字改不动，图上仍是英文：",
                                 n=len(outlined)), "warn")))
                    for pg, txt in outlined[:8]:
                        self.msg_q.put(("log", (
                            i18n.fmt("     第{p}页：{t}", p=pg, t=txt[:60]), "dim")))
                    if len(outlined) > 8:
                        self.msg_q.put(("log", (
                            i18n.fmt("     …另有 {n} 处，清单见文件夹内「{f}」",
                                     n=len(outlined) - 8,
                                     f=os.path.basename(miss_file)), "dim")))
                if miss:
                    for pg, txt in miss[:12]:
                        self.msg_q.put(("log", (
                            i18n.fmt("     未译 第{p}页：{t}", p=pg, t=txt[:60]), "warn")))
                    if len(miss) > 12:
                        self.msg_q.put(("log", (
                            i18n.fmt("     …另有 {n} 处，清单见文件夹内「{f}」",
                                     n=len(miss) - 12,
                                     f=os.path.basename(miss_file)), "warn")))
                if small:
                    self.msg_q.put(("log", (
                        i18n.fmt("   ! {n} 处译文放不下，字号被缩得很小，"
                                 "需要你手工核对：", n=len(small)), "warn")))
                    for pg, src_t, dst_t in small[:6]:
                        self.msg_q.put(("log", (
                            i18n.fmt("     第{p}页：{s} → {d}",
                                     p=pg, s=src_t[:30], d=dst_t[:30]), "warn")))
                    if len(small) > 6:
                        self.msg_q.put(("log", (
                            i18n.fmt("     …另有 {n} 处，清单见文件夹内「{f}」",
                                     n=len(small) - 6,
                                     f=os.path.basename(miss_file)), "warn")))
                # ---- 计量数据校验结果 ----
                # 这一步在图纸之外单独交代：换算对不对、有没有被程序改过数。
                # 用户要拿去下料的东西，不能只在日志里留一行「已处理」。
                rep = self.translator.metric_report
                self.msg_q.put(("log", ("   " + rep.summary(),
                                        "warn" if rep.has_warning() else "ok")))
                if rep.issues:
                    check_file = write_metric_report(name, out_path, rep,
                                                     path=plan["check"])
                    if check_file and rep.has_warning():
                        self.msg_q.put(("log", (
                            i18n.fmt("      判不准的条目已写入 {f}，"
                                     "请对照原图核实后再下料。",
                                     f=os.path.basename(check_file)), "warn")))

                # 登记已提前到译文落盘那一刻（见上面 outputs.append 之后）。
                # 在这里再记一次，只会在异常重入时重复登记，
                # 而真正要防的场景（收尾中途抛异常）照样救不回来。
                # ---- Word 版：设置里开了自动就当场转一份 ----
                # 登记不在这里 —— 译文写出来那一刻就登记过了（见 process_pdf
                # 之后），放在这一串收尾的末尾会让中途异常吃掉一整次翻译。
                if _edition.word_export() and self._word_auto():
                    self.msg_q.put(("log", (T("   顺带导出一份 Word"
                                              "（设置里开了自动导出）"), "dim")))
                    # 自动那条路不弹窗（用户不在，没人回答），
                    # 模式交给 detect_mode 自己定
                    w_ok, w_note = self._export_one(out_path, plan["word"])
                    self.msg_q.put(("log", ("   " + w_note,
                                            "ok" if w_ok else "err")))
                # 这一份翻完了，从「待翻译」里划掉。
                # 留着不出大事却会出事：下次再点开始，它会先翻这份旧的 ——
                # 客户拖入新图纸、点了开始、日志里跑的却是上一份，就是这么来的。
                # 跳过和失败的留在列表里，方便直接重试。
                self.msg_q.put(("dequeue", path))

        except Exception as exc:
            # 这里是最需要留痕的地方：整轮转换的外层兜底，吞掉之后
            # 界面上只有一行红字，客户把窗口一关就什么都不剩了。
            if runlog:
                runlog.exception("转换过程中抛出异常（当前文件：%s）",
                                 (runlog.SESSION.get("task") or {}).get("当前文件", "?"))
            self.msg_q.put(("log", (T("转换出错：") + "\n" + traceback.format_exc(), "err")))
            # 顺手把现场材料发给开发者。用户什么都不用做 —— 这一步
            # 失败也不影响他继续用，只是日志里多一行说明。
            try:
                self._auto_report(exc)
            except Exception:
                if runlog:
                    runlog.exception("自动上报调度失败")
        finally:
            st = self.translator.stats
            usage = self.translator.llm.usage
            self.msg_q.put(("log", (
                "\n" + i18n.fmt("翻译来源：本地术语库 {d} · AI 模型 {l} · "
                                "免费机翻 {o} · 缓存命中 {c} · 保留原文 {f}",
                                d=st['dict'], l=st['llm'], o=st['online'],
                                c=st['cache'], f=st['failed']), "dim")))
            if usage.session["calls"]:
                free = self.translator.llm.is_local()
                self.msg_q.put(("log", (usage.summary(free), "hi")))
                self.msg_q.put(("log", (usage.cumulative_text(free), "dim")))
                usage.add_run(outputs[0] if outputs else "", usage.session["items"])
            if self.translator.last_llm_error and st["llm"] == 0:
                self.msg_q.put(("log", (
                    T("AI 接口调用失败：") + self.translator.last_llm_error +
                    "\n" + T("     请到「设置」里点「测试连接」查看具体原因。"), "err")))
            elif st["llm"] == 0 and self.translator.last_llm_reject:
                # 接口是通的，是模型答的东西没过质检。这两件事必须分开说：
                # 报成「接口调用失败」会把人支到设置里测连接，白折腾。
                self.msg_q.put(("log", (
                    T("AI 有回应，但没有一条通过质检：")
                    + self.translator.reject_summary() +
                    "\n" + T("     这些条目已保留原文。多为译文里残留了英文、或数字对不上，"
                             "明细见输出文件夹内的「未译清单」。"), "warn")))
            elif st["llm"] and st["failed"]:
                self.msg_q.put(("log", (
                    i18n.fmt("{n} 条没能译好，已保留原文 —— 多为纯代号、特殊符号或"
                             "混排内容，硬翻反而毁图纸。明细见输出文件夹内的「未译清单」。",
                             n=st['failed']), "warn")))
            if self.translator._rate_limited and not self.translator.llm_ready():
                self.msg_q.put(("log", (
                    T("免费在线翻译（MyMemory）今日配额已用完 —— 它是没配 AI 接口时的备用机翻，"
                      "配额按天重置。配好 AI 接口后就不再依赖它。"), "warn")))
            self.translator.save_cache()
            self.msg_q.put(("strip", None))
            self.msg_q.put(("done", (folders, mark_skip, outline_total)))

    def _plan_outputs(self, src):
        """
        为一份源文件规划一个独立的输出文件夹，并把里面每个文件的位置算好。

        为什么不再往用户指定目录里直接扔文件：
        一次翻译会产出翻译版、标注版、未译清单、预览图（有换算异常时还有一份
        数据校验清单）。用户连跑几份图纸之后，那个目录里全是【翻译】xxx、
        【标注】xxx 混在一起，谁对应谁分不清，发文件时还容易漏发。
        改成一份源文件一个文件夹、文件夹名就是原文件名：
        要发给谁直接把整个文件夹拖走，里面是齐的。

        文件夹重名就加序号，绝不覆盖上一轮的结果 ——
        用户反复调参数时要能拿两版对比。
        """
        root = self.out_dir or os.path.dirname(src)
        filename = os.path.basename(src)
        base, ext = os.path.splitext(filename)
        if not ext:                      # 没扩展名的极端情况，补一个免得建出怪文件
            ext = ".pdf"
            filename = filename + ext

        folder = os.path.join(root, base)
        n = 1
        while os.path.exists(folder):
            folder = os.path.join(root, f"{base}_{n}")
            n += 1

        return {
            "folder": folder,
            # 源文件也复制一份进来：文件夹要能独立拿出去，
            # 别人拿到就能对照原文看译文，不用回头跟你要原图。
            "source": os.path.join(folder, filename),
            # 前缀跟着界面语言走：英文用户的文件夹里冒出「【翻译】」，
            # 他既读不懂也不知道该打开哪个。方括号和中文书名号一样能排序，
            # 资源管理器里五件产出天然挨在一起。
            "translated": os.path.join(folder, f"{T('【翻译】')}{base}.pdf"),
            "annotated": os.path.join(folder, f"{T('【标注】')}{base}.pdf"),
            "untranslated": os.path.join(folder, f"{T('【未译清单】')}{base}.txt"),
            "preview": os.path.join(folder, f"{T('【预览】')}{base}.png"),
            "check": os.path.join(folder, f"{T('【数据校验清单】')}{base}.txt"),
            # Word 版不是每次都要，所以先不生成，只把位置算好；
            # 用户点「转 Word」时才往这个路径写（见 _export_word）
            "word": os.path.join(folder, f"{T('【Word】')}{base}.docx"),
        }

    def _finish(self, folders, mark_skip=None, outline=None):
        """
        收尾展示。folders 是本轮生成的输出文件夹列表。

        按文件夹展示而不是按文件平铺：一份图纸的五六个产出本来就是一整套，
        平铺成一串路径反而让人对不上号。每个文件夹下把实际生成的文件列出来，
        用户能当场看出这套是不是齐的（比如标注版没出，就知道这份图纸没换算）。

        mark_skip: {文件夹: 原因}，记录哪些文件夹没出标注版以及为什么。
        缺标注版要说明，否则用户看到少一项会怀疑是漏出了；但原因必须说对 ——
        「图像模式定位不到数值」和「这份图纸没有要换的数」是两回事。
        """
        mark_skip = mark_skip or {}
        outline = outline or {}
        missing_note = {
            "keep": T("（输出单位选了「保持原样」，未生成标注版）"),
            "image": T("（图像模式不生成标注版：原文文字是曲线，定位不到数值位置）"),
            "none": T("（没有可换算的数值，标注版与翻译版完全一样，未单独生成）"),
        }
        if not folders:
            # v1.0.9 起复核不再阻断，正常流程一定会有文件夹产出。
            # 走到这里只剩两种情况：文件真的没有可译文字，或者中途出了异常 ——
            # 不能再写成「可能是 PDF 里没有可翻译的文字」，那会把异常盖成误判，
            # 用户看到「译了 8 条」配「没有可翻译的文字」只会更糊涂。
            self._say("\n" + T("没有产出文件。原因见上方日志："
                               "若显示转换出错，请把该段内容发给开发者。"), "warn")
            return
        self._say("\n" + i18n.fmt("全部完成，{n} 套图纸已生成：", n=len(folders)), "ok")
        for d in folders:
            self._say("  " + os.path.basename(d) + os.sep, "hi")
            try:
                names = sorted(os.listdir(d))
            except Exception:
                names = []
            for fn in names:
                self._say("    " + fn, "dim")
            if names and not any(n.startswith(T("【标注】")) for n in names):
                note = missing_note.get(mark_skip.get(d))
                if note:
                    self._say("    " + note, "dim")
        # 曲线文字必须在这里再说一遍。这类字是矢量轮廓，文字层里根本没有，
        # 换句话说「译了几条、覆盖率多少」这些数字都不包含它们 ——
        # 只在中间的日志里提一句，翻到末尾看到「全部完成」的人会以为都好了。
        # 客户就是这么踩着坑的：图上明明还有 6 行英文，报告一声没吭。
        n_done = outline.get("fixed") or 0
        n_left = outline.get("left") or 0
        if n_done and not n_left:
            self._say(i18n.fmt(
                "曲线文字 {n} 处已就地改成中文（原字是矢量轮廓，文字层里读不到）。",
                n=n_done), "ok")
        elif n_left:
            if n_done:
                self._say(i18n.fmt("曲线文字：{a} 处已改成中文，但还有 {b} 处改不动 —— "
                                   "图上仍是英文，逐条列在「【未译清单】」里。",
                                   a=n_done, b=n_left), "alert")
            else:
                self._say(i18n.fmt("⚠ 有 {n} 处曲线文字改不动 —— 图上仍是英文，"
                                   "逐条列在「【未译清单】」里。", n=n_left), "alert")
        # 最后这条是免责提醒，必须留在用户视线里：机器翻译可能把术语译反，
        # 单位换算可能把公差取整，而用户拿到成品往往直接就用于报价、下单、
        # 加工。放在日志末尾而不是弹窗：弹窗会被顺手点掉，日志行留下来，
        # 用户三天后回头翻记录时还看得见。
        self._say("", "dim")
        # Word 版：这一轮能转就提示一句去哪点。
        # 不提示的话按钮虽然在，但用户不知道它是给「翻完之后」用的，
        # 会当成又一个「开始转换」。
        if _edition.word_export() and self.word_jobs and not self._word_auto():
            self._say(T("要拿去做二次编辑（改字、发给别人改图）就点右边的「转 Word」，"
                        "会另存一份文字可直接修改的 docx。"), "dim")
        # 符号和文字之间刻意不留空格：Tk 的 word 折行会把这个空格当断点，
        # 而后面整段中文被当成一个超长单词，结果是 ⚠ 独占一行、正文从下一行
        # 顶格开始，看着像排版坏了。紧贴写反而稳定。
        self._say(T("⚠请逐处复核译文和单位换算后再使用：机器翻译和自动换算都可能出错，直接拿去做报价、下单或加工可能造成损失。"), "alert")
        self._say("", "dim")
        # 完成提示音，音色由外观设置决定
        try:
            play_sound(self._cfg.get("ui", {}).get("sound", "soft"))
        except Exception:
            pass
        # 只开第一个文件夹：开了五六个资源管理器窗口是灾难
        try:
            os.startfile(folders[0])
        except Exception:
            pass

    def run(self):
        self.win.mainloop()


def _selftest():
    """
    冒烟自检：不联网、不花钱，把「读 PDF → 单位换算 → 写回 → 出预览」跑一遍。

    为什么要这个：打包成 exe 之后出问题，表现往往只是「窗口一闪就没了」
    或者「点开始一直不动」，用户描述不出来，开发也复现不了。而这条链路上
    最容易在打包后失效的，恰恰都是沉默的事 —— 缺模块、目录不可写、
    系统字体找不到。跑一遍就能当场定位是哪一环断的。

    用法：
        PDF图纸翻译.exe --selftest
    结果写进数据目录的 selftest.log，同时弹窗显示结论。
    """
    import tempfile
    # 自检结果也要按用户的语言出：一个英文用户跑到 --selftest
    # 看到的是一屏中文，等于没法把问题描述给开发者
    try:
        from core.translate import load_config as _lc
        i18n.set_lang(_initial_lang(_lc()))
    except Exception:
        pass
    lines, ok = [], True

    def check(name, passed, detail=""):
        nonlocal ok
        ok = ok and passed
        lines.append(f"[{T('通过') if passed else T('失败')}] {name}" +
                     (f"    {detail}" if detail else ""))

    check(T("数据目录可写"), os.access(_DATA_DIR, os.W_OK), _DATA_DIR)

    # 配置读写：用临时文件名，绝不碰用户正在用的 config.json
    try:
        probe = os.path.join(_DATA_DIR, "_selftest.json")
        with open(probe, "w", encoding="utf-8") as f:
            f.write('{"ok": 1}')
        with open(probe, encoding="utf-8") as f:
            got = f.read()
        os.remove(probe)
        check(T("配置读写"), got == '{"ok": 1}')
    except Exception as exc:
        check(T("配置读写"), False, f"{type(exc).__name__}: {exc}")

    # API key 能不能在「卸载删配置」之后活下来。客户实际丢过一次，而他填完
    # key 没留底，丢了只能回来找我们 —— 这条盯的就是它。
    #
    # 要验的不是「能加密」，是两件在真机上缺一不可的事：
    #   1. 密文里不能出现明文。否则 apikey.dat 被别的程序拷走就等于送 key。
    #   2. 文件必须落在 data 的上一级。写进 data 里，卸载时跟配置一起被删，
    #      而这一步照样报通过 —— 这个坑真踩过，所以位置也断言进去。
    try:
        import shutil
        from core import paths as _paths
        from core import secret as _secret

        outside = (os.path.dirname(_paths.secret_file())
                   == os.path.dirname(_paths.DATA_DIR)
                   and os.path.dirname(_paths.config_backup_file())
                   == os.path.dirname(_paths.DATA_DIR))

        keep_dir = _paths.DATA_DIR
        tmp_dir = tempfile.mkdtemp()
        probe_key = "sk-selftest-0123456789"
        back, no_plain = "", False
        try:
            # 换到临时目录再跑，绝不能动用户真正在用的那一份
            _paths.DATA_DIR = os.path.join(tmp_dir, "data")
            _secret.save_key(probe_key)
            back = _secret.load_key()
            with open(_paths.secret_file(), "rb") as f:
                no_plain = probe_key.encode() not in f.read()
        finally:
            _paths.DATA_DIR = keep_dir
            shutil.rmtree(tmp_dir, ignore_errors=True)

        passed = bool(back == probe_key and no_plain and outside)
        check(T("API key 独立保存"), passed,
              T("加密后不含明文，存放在数据目录之外") if passed else
              f"readback={bool(back == probe_key)} no_plain={no_plain} outside={outside}")
    except Exception as exc:
        check(T("API key 独立保存"), False, f"{type(exc).__name__}: {exc}")

    # 系统字体：写入中文全靠它，缺了会出一堆空白方块
    cjk_font = None
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
              "C:/Windows/Fonts/simsun.ttc"):
        if os.path.exists(p):
            cjk_font = p
            break
    check(T("系统中文字体"), bool(cjk_font), cjk_font or T("一个都没找到"))

    # 界面语言词表：英文词表缺条目时界面上会露中文，
    # 打包装到别人电脑上再发现就晚了，这里先查一遍
    try:
        from core import i18n_en
        check(T("英文词表已载入"), bool(i18n_en.EN),
              i18n.fmt("{n} 条", n=len(i18n_en.EN)))
    except Exception as exc:
        check(T("英文词表已载入"), False, f"{type(exc).__name__}: {exc}")

    tmp = tempfile.mkdtemp(prefix="selftest_")
    try:
        import pymupdf
        from core import pdf_engine
        from core.translate import Translator, load_config

        cfg = load_config()
        cfg["online_fallback"] = False       # 自检绝不允许联网
        cfg["llm"] = dict(cfg.get("llm") or {})
        cfg["llm"]["enabled"] = False
        # 自检不能受用户当前设置影响：用户把单位改成「英制」或把目标语言
        # 改成日语，自检就会按那套跑，然后报「换算失败」—— 那是误报。
        # 固定成最核心的组合（英→中、公制）来验主链路。
        cfg["translate"] = {"src": "auto", "dst": "auto", "units": "metric"}
        tr = Translator(cfg)

        src = os.path.join(tmp, "selftest.pdf")
        doc = pymupdf.open()
        page = doc.new_page(width=420, height=300)
        y = 60
        for s in ('OD 4"', "THK 1-1/2''", "25 lb", "Brass bushing"):
            page.insert_text((40, y), s, fontsize=12)
            y += 26
        doc.save(src)
        doc.close()
        check(T("读取 PDF"), True, pymupdf.__doc__.split("\n")[0] if pymupdf.__doc__ else "")

        # 转曲 PDF 的识别：CAD 导出时勾了「文字转曲」，文字被画成矢量路径，
        # 既没有文字层也没有位图。认不出来的话程序会静默输出一份跟原文一样的
        # 「翻译版」，用户以为翻译成功了（客户实际踩到过）。这里现造一份验证判据。
        try:
            from core import image_text
            probe_pdf = os.path.join(tmp, "traced.pdf")
            pd = pymupdf.open()
            pg = pd.new_page()
            # 画一堆线模拟矢量图纸的线框，一个字都不放
            for i in range(40):
                pg.draw_line((20 + i, 20), (200, 60 + i), color=(0, 0, 0), width=0.4)
            pd.save(probe_pdf)
            pd.close()
            probe = pdf_engine.analyze_pdf(probe_pdf)
            check(T("转曲 PDF 识别"), probe.get("traced") is True,
                  f"paths={probe.get('paths')}")
        except Exception as exc:
            check(T("转曲 PDF 识别"), False, f"{type(exc).__name__}: {exc}")

        # OCR 文字的语言判定：中文不能因为「没有拉丁字母」被当噪声扔掉，
        # 纯数字（尺寸、零件序号）必须判成不翻，否则会被翻成英文单词
        try:
            check(T("OCR 文字语言判定"),
                  image_text.ocr_lang("零件") == "zh"
                  and image_text.ocr_lang("PART") == "en"
                  and image_text.ocr_lang("38.10") == "none")
        except Exception as exc:
            check(T("OCR 文字语言判定"), False, f"{type(exc).__name__}: {exc}")

        # OCR 引擎能不能真的跑起来（图像模式的全部依赖）。
        # 只判断「导入成功」不够：安装包里 onnxruntime 的 dll、cv2 的 pyd、
        # rapidocr 的三个 onnx 模型文件少任何一个，导入都能过，
        # 真正识别时才抛异常，而那时候用户已经在等结果了。
        # 所以这里现造一张带字的图，走一遍完整识别，拿到文字才算过。
        try:
            from core import image_text
            ok = image_text.ocr_available()
            detail = ""
            if ok:
                probe_png = os.path.join(tmp, "ocr_probe.png")
                pd3 = pymupdf.open()
                pg3 = pd3.new_page()
                rect3 = pymupdf.Rect(0, 0, 160, 90)
                try:
                    # 用内置中文字体写，识别结果才和实际图纸上的中文标注一致
                    pg3.insert_text((20, 55), "零件名称", fontsize=16,
                                    fontname="china-s")
                except Exception:
                    # 极少数环境没有内置中文字体，退化成拉丁字母，
                    # 同样能验证「模型加载 + 推理」这条链路是否通
                    pg3.insert_text((20, 55), "PART NAME", fontsize=16)
                pg3.get_pixmap(matrix=pymupdf.Matrix(3, 3), clip=rect3).save(probe_png)
                pd3.close()
                res, _ = image_text._get_ocr()(probe_png)
                texts = [str(r[1]).strip() for r in (res or []) if str(r[1]).strip()]
                ok = bool(texts)
                detail = "识别到：" + " / ".join(texts[:3]) if texts else "识别不到文字"
            else:
                detail = "OCR 组件不可用"
            check(T("OCR 引擎"), ok, detail)
        except Exception as exc:
            check(T("OCR 引擎"), False, f"{type(exc).__name__}: {exc}")

        dst = os.path.join(tmp, "out.pdf")
        stats = {}
        # verify=False：这份是自检现造的样例，只用来考换算出来的数值。
        # 它上面的文字本来就不按图纸规范写，交给复核会判成「原文未处理」——
        # 那是样例的问题，不是产品的问题。复核本身另有专门一项在下面。
        pdf_engine.process_pdf(src, dst, None, render_preview=False,
                               translate_batch=tr.translate_many,
                               scan_images=False, stats_out=stats,
                               unit_mode="metric", verify=False)

        d2 = pymupdf.open(dst)
        text = d2[0].get_text()
        d2.close()

        # 三条各考一种单位：英寸符号、两个单引号当英寸、磅。
        #
        # 磅这一条**不能**带实词（原来是 `Panel 25 lb`）。自检把 AI 和在线通道
        # 全关了（第 3244、3246 行，注释写着「绝不允许联网」），带实词的样本
        # 必然翻不出来、按漏译清空，换算跟着被跳过 —— 那测的是「有没有配翻译
        # 通道」，不是「换算对不对」，于是长期红着报「换算失败」，误导。
        # 纯单位样本走本地换算，才是这一项要验的东西；
        # 「英文图纸出英文版、只换单位」那条主场景由 _check_unit_same_lang.py 覆盖。
        for want, note in (("101.60mm", '4" → 101.60mm'),
                           ("38.10mm", "1-1/2'' → 38.10mm"),
                           ("11.34kg", "25 lb → 11.34kg")):
            check(f"{T('换算')} {note}", want in text)

        # 输出前复核：写完的字能不能读回来、没翻的那一句能不能判成残留。
        # 这两个判据是整道复核的基础 —— 它们错了，要么把好文件拦下来，
        # 要么把带中文的文件放过去，两种都比没有复核更糟。
        try:
            from core import review as _rv
            _d = pymupdf.open()
            _pg = _d.new_page(width=320, height=200)
            _pg.insert_text((60, 60), "FLANGE 5.00mm", fontsize=11)
            _box = pymupdf.Rect(58, 48, 210, 68)
            _pass = _rv.review_document(_d, [(1, _box, "FLANGE 5.00mm")], "en")
            _blank = _rv.review_document(_d, [(1, _box, "NEVER WRITTEN")], "en")
            _d.close()
            # 一句话没译，在英文产出里必须算残留；数字碎片不能算
            _leftover = _rv._is_leftover("2根5毫米厚镀锌铁板2.79米长", "en")
            _fragment = _rv._is_leftover("3mm", "en")
            check(T("输出前复核"),
                  (not _pass.blocking) and _blank.blocking
                  and _leftover and not _fragment,
                  f"读回={'正常' if not _pass.blocking else '异常'} · "
                  f"空白{'能识别' if _blank.blocking else '漏判'} · "
                  f"残留{'能识别' if _leftover else '漏判'}")
        except Exception as exc:
            check(T("输出前复核"), False, f"{type(exc).__name__}: {exc}")

        # 打回重译：复核判「没译出来」之后，能不能只重翻那一条、在原位写上，
        # 再在第二轮复核通过。这是 v1.0.8 流程的核心环节，必须真跑一遍 ——
        # 光测「能判出问题」没用，判出来之后修不回来，结果一样是不出文件。
        # 中文必须嵌真字体才回读得出来：insert_text 默认用的内置拉丁字体
        # 没有中文的 ToUnicode 映射，抽回来是一串「····」，
        # 那样测出来的「通过」是假的。
        try:
            from core import pdf_engine as _pe
            from core import review as _rv

            class _RetryStub:
                """只实现重译接口的替身：每次都给出合格的英文译文"""
                metric_report = None

                def review_candidates(self, limit=30):
                    return []

                def retranslate(self, items):
                    return ["Chinese label" for _ in items]

            _cjk = cjk_font     # 自检前面已经找到的系统中文字体

            def _cjk_page(text):
                d = pymupdf.open()
                pg = d.new_page(width=320, height=200)
                pg.insert_font(fontname="cjk", fontfile=_cjk)
                pg.insert_text((50, 55), text, fontname="cjk", fontsize=12)
                return d

            _d2 = _cjk_page("中文标注")
            _g = _pe.TextGroup()
            _g.text = "中文标注"
            _g.rect = pymupdf.Rect(48, 40, 160, 60)
            _g.origin = pymupdf.Point(50, 55)
            _g.size = 12
            _g.color = 0
            _rec = {"page": 1, "kind": "single", "obj": _g, "src": "中文标注",
                    "rect": _g.rect, "out": None, "lang": "zh", "mark": None}
            _stat = {"untranslated": [(1, "中文标注")]}
            _rep, _blocked = _pe._review_with_retries(
                _d2, [], _stat, [_rec], _RetryStub(), "en")
            _page_text = _d2[0].get_text()
            _d2.close()
            check(T("复核打回重译"),
                  (not _blocked) and _rep.round >= 2
                  and "Chinese" in _page_text
                  and not _rv._CJK.search(_page_text),
                  f"轮次={_rep.round} · "
                  f"{'重译后通过' if not _blocked else '仍被拦下'} · "
                  f"页面上{'已换成译文' if 'Chinese' in _page_text else '仍是原文'}")
        except Exception as exc:
            check(T("复核打回重译"), False, f"{type(exc).__name__}: {exc}")

        # 不可译内容要能放行：印章、水印这类字定位不到替换框，改不动。
        # 一律拦住的话，带印章的图纸永远出不来 —— 所以要提示但不阻断。
        try:
            _d4 = _cjk_page("公司图签")
            _rep4, _blocked4 = _pe._review_with_retries(
                _d4, [], {"untranslated": []}, [], _RetryStub(), "en")
            _d4.close()
            check(T("不可译内容放行"),
                  (not _blocked4) and len(_rep4.tolerable) >= 1,
                  f"{'已放行' if not _blocked4 else '仍被阻断'} · "
                  f"提示 {len(_rep4.tolerable)} 处")
        except Exception as exc:
            check(T("不可译内容放行"), False, f"{type(exc).__name__}: {exc}")

        # 折行：中文两个字换成英文九字符，框只有二十几点宽。
        # 单行硬塞要靠把字缩到 2pt，等于没写；折两行能把字号抬一倍。
        # 这里验的是排版判定本身 —— 真写下去要连版面一起看，那靠 tools_test_retry。
        try:
            _d5 = pymupdf.open()
            _p5 = _d5.new_page(width=320, height=200)
            _g5 = pdf_engine.TextGroup()
            _g5.text = "门板"
            _g5.rect = pymupdf.Rect(40, 40, 64, 52)     # 24pt 宽、12pt 高
            _g5.origin = pymupdf.Point(40, 50)
            _g5.size = 12
            _g5.angle = 0
            _g5.color = 0
            _plan5 = pdf_engine.plan_group(_g5, "DOOR PANEL",
                                           pdf_engine.text_obstacles(_p5))
            _lines5 = _plan5.get("lines") or []
            _font5 = _plan5["font"]
            _wide5 = max((_font5.text_length(ln, fontsize=_plan5["size"])
                          for ln in _lines5), default=0)
            _d5.close()
            check(T("文字层折行"),
                  _plan5["fits"] and len(_lines5) == 2
                  # 折出来的每一行都必须在框宽之内。v1.1.0 起不再给 1.1 倍余量：
                  # 折行是「塞进框里」的动作，超出框的那一截擦不掉、也读不回
                  and _wide5 <= _g5.rect.width + 0.5,
                  f"字号={_plan5['size']:.1f} · 行数={len(_lines5)} · "
                  f"最宽={_wide5:.1f}pt / 框宽={_g5.rect.width:.1f}pt")
        except Exception as exc:
            check(T("文字层折行"), False, f"{type(exc).__name__}: {exc}")

        # 复核不过也要出文件：这是 v1.0.9 的核心规矩。
        # 早先「不过就不出文件」，遇上改不动的位置（窄到 8pt 的版本号格、
        # 印章里的汉字）用户会反复重跑却永远拿不到东西。
        try:
            _src6 = os.path.join(tmp, "must_out_in.pdf")
            _out6 = os.path.join(tmp, "must_out_out.pdf")
            _d6 = pymupdf.open()
            _p6 = _d6.new_page(width=320, height=200)
            _p6.insert_font(fontname="cjk", fontfile=cjk_font)
            _p6.insert_text((50, 55), "托盘承重五百公斤", fontname="cjk",
                            fontsize=12)
            _d6.save(_src6)
            _d6.close()

            class _NeverOK:
                """永远给回中文的替身：三轮都改不对，只能靠「照出图 + 清单」"""
                dst_lang = "en"
                metric_report = None

                def translate_many(self, items, max_workers=12, progress=None):
                    return [t for t, _l in items]

                def review_candidates(self, limit=30):
                    return []

                def retranslate(self, items):
                    return ["仍未译出" for _ in items]

            _tr6 = _NeverOK()
            _st6 = {}
            pdf_engine.process_pdf(_src6, _out6, _tr6, render_preview=False,
                                   translate_batch=_tr6.translate_many,
                                   scan_images=False, stats_out=_st6,
                                   dst_lang="en", reviewer=_tr6, verify=True)
            _made6 = os.path.exists(_out6)
            check(T("复核不过也出文件"),
                  _made6 and bool(_st6.get("review_unresolved")),
                  f"文件{'已生成' if _made6 else '未生成'} · "
                  f"遗留 {len(_st6.get('review').issues) if _st6.get('review') else 0} 处 · "
                  f"未译 {len(_st6.get('untranslated') or [])} 条")
        except Exception as exc:
            check(T("复核不过也出文件"), False, f"{type(exc).__name__}: {exc}")

        # 复核的账不能串：一条译文第一次算错、重译算对之后，旧账要清掉。
        # 不清的话第二轮复核照旧报同一处 —— 打回一次空转一次，
        # 最后报告里还挂着一条早就修好的「数值可疑」，用户白核对一通。
        try:
            from core.translate import MetricReport as _MR
            _mr = _MR()
            _mr.add("warn", 3, "50 in. wide", "old", "算错")
            _mr.add("fix", 3, "50 in. wide", "new", "已改")
            _mr.drop(3, "50 in.  wide")     # 空白差异也要能配上同一处
            check(T("复核账本不串旧账"),
                  not [x for x in _mr.issues if x[0] == "warn"] and _mr.warned == 0,
                  f"残留疑点 {len([x for x in _mr.issues if x[0] != 'fix'])} 条 · "
                  f"计数 {_mr.warned}")
        except Exception as exc:
            check(T("复核账本不串旧账"), False, f"{type(exc).__name__}: {exc}")

        # 未译清单只在「同一处全部写成」时才划掉。
        # 一页上两处一样的英文、一处写成一处置空，以前会把整条划掉：
        # 清单说「全部译出」，图上还留着一处原文，而目标中文时复核
        # 不做文字层残留扫描，这一处就彻底没人发现了。
        try:
            _stA = {"untranslated": [(1, "DOOR PANEL")]}
            pdf_engine._prune_untranslated(
                _stA, [{"page": 1, "src": "DOOR PANEL", "out": "门板"},
                       {"page": 1, "src": "DOOR PANEL", "out": None}])
            _stB = {"untranslated": [(1, "DOOR PANEL")]}
            pdf_engine._prune_untranslated(
                _stB, [{"page": 1, "src": "DOOR PANEL", "out": "门板"}])
            check(T("未译清单不误划"),
                  bool(_stA["untranslated"]) and not _stB["untranslated"],
                  f"只写成一处的{'保留' if _stA['untranslated'] else '被误划'} · "
                  f"两处都写成的{'已划掉' if not _stB['untranslated'] else '没划掉'}")
        except Exception as exc:
            check(T("未译清单不误划"), False, f"{type(exc).__name__}: {exc}")

        # 同一句里数值个数对不上（原文两个尺寸、译文三个数）以前只当提示、
        # 永久放行，实测能被判成「复核通过」。现在要给一次重译机会，
        # 但不能因此把整份文件判成未通过 —— 这类也可能是写法被数错。
        try:
            from core import review as _rv8
            _d8 = pymupdf.open()
            _p8 = _d8.new_page(width=320, height=200)
            _p8.insert_font(fontname="cjk", fontfile=cjk_font)
            _p8.insert_text((50, 55), "中文标注", fontname="cjk", fontsize=12)
            # 页面上的中文要先擦掉：留着它会被文字层兜底扫描判成「原文未处理」，
            # 那是硬错误（有框可改），会把这一项测成「误判为未通过」，
            # 真正要验的「数值个数对不上只算存疑」反而看不出来
            _g8 = pdf_engine.extract_groups(_p8)[0]
            pdf_engine.erase_text(_p8, [_g8])
            _fx8 = [{"page": 1, "kind": "single", "obj": _g8, "src": "中文标注",
                     "rect": _g8.rect, "out": "中文标注", "lang": "zh",
                     "mark": None}]
            _rep8 = _rv8.review_document(
                _d8, [], "en", untranslated=[],
                metric_notes=[{"page": 1, "src": "中文标注", "text": "x",
                               "detail": "同一句数值个数对不上"}],
                fixmap={_rv8.fix_key(1, "中文标注"): _fx8})
            _d8.close()
            check(T("数值个数异常要重译"),
                  (not _rep8.blocking) and len(_rep8.soft) == 1
                  and bool(_rep8.retry_targets()),
                  f"存疑 {len(_rep8.soft)} 处 · 可重译 {len(_rep8.retry_targets())} 处 · "
                  f"{'不算未通过' if not _rep8.blocking else '误判为未通过'}")
        except Exception as exc:
            check(T("数值个数异常要重译"), False, f"{type(exc).__name__}: {exc}")

        # 单位声明格写完之后要能被复核读回来。以前这一格完全不登记，
        # 写空了、被后面的操作擦掉了都没人知道。
        try:
            from core import review as _rv9
            _d9 = pymupdf.open()
            _p9 = _d9.new_page(width=320, height=200)
            _p9.insert_font(fontname="cjk", fontfile=cjk_font)
            _p9.insert_text((50, 55), "英寸", fontname="cjk", fontsize=12)
            _g9 = pdf_engine.extract_groups(_p9)[0]
            _lay9 = {}
            pdf_engine.erase_text(_p9, [_g9])
            pdf_engine.write_unit_decl(_p9, _g9, "英寸", UNIT_METRIC, "en",
                                       out_layout=_lay9)
            _mk9 = [{"page": 1, "rect": _g9.rect,
                     "ink": _lay9.get("rects"),
                     "out": _lay9.get("main"), "src": "英寸"}]
            _rep9 = _rv9.review_document(_d9, _mk9, "en", untranslated=[])
            _d9.close()
            check(T("声明格写入可回读"),
                  bool(_lay9.get("rects")) and _rep9.checked_writes == 1
                  and not _rep9.issues,
                  f"写入框 {len(_lay9.get('rects') or [])} 个 · "
                  f"回读{'正常' if not _rep9.issues else '判成空白'}")
        except Exception as exc:
            check(T("声明格写入可回读"), False, f"{type(exc).__name__}: {exc}")

        # 英寸的裸写法（50 in wide / 1/2 in thick）要认，介词（1 in the box）不能认。
        # 以前整类不认，后果是复算彻底空转、单位声明栏也不改 ——
        # 模型一旦自己把数换成毫米，就成了「数值毫米 + 单位英寸」的矛盾文件。
        try:
            from core.translate import convert_units as _cu
            _hit = _cu("50 in wide", UNIT_METRIC) == "1270.00mm wide"
            _miss = _cu("1 in the box", UNIT_METRIC) == "1 in the box"
            check(T("英寸的裸写法"), _hit and _miss,
                  f"尺寸{'认得出' if _hit else '漏了'} · "
                  f"介词{'没误伤' if _miss else '被误算'}")
        except Exception as exc:
            check(T("英寸的裸写法"), False, f"{type(exc).__name__}: {exc}")

        # 标注版认不认中文单位：中文产出时译文写「100 毫米」很常见，
        # 只认 mm/kg 的话这些数一个都标不上，标注版看着干净、实际漏标一半。
        try:
            _re = pdf_engine._num_unit_re(UNIT_METRIC)
            check(T("标注版认中文单位"),
                  bool(_re.search("100 毫米")) and bool(_re.search("100 mm")),
                  "毫米/千克 可识别" if _re.search("100 毫米") else "只认 mm/kg")
        except Exception as exc:
            check(T("标注版认中文单位"), False, f"{type(exc).__name__}: {exc}")

        # 反方向：公制 → 英制。这是新增的输出单位，主链路里最容易接线漏掉的一环
        # （换算通了但单位声明没改、标注版标错单位，都属于这里能抓到的问题）
        tr2 = Translator(dict(cfg, translate={"src": "auto", "dst": "auto",
                                              "units": "imperial"}))
        dst2 = os.path.join(tmp, "out_inch.pdf")
        stats2 = {}
        pdf_engine.process_pdf(src, dst2, None, render_preview=False,
                               translate_batch=tr2.translate_many,
                               scan_images=False, stats_out=stats2,
                               unit_mode="imperial", verify=False)
        d3 = pymupdf.open(dst2)
        text2 = d3[0].get_text()
        d3.close()
        # 验算：4" 原样保留（本来就是英制），25 lb 也原样。
        # 真正的换算验证用一段公制文本单独跑，避免依赖翻译结果
        from core.translate import convert_to_imperial
        check(T("换算 公制 → 英制"), convert_to_imperial("2000mm") == '78.74"',
              convert_to_imperial("2000mm"))
        check(T("换算 25.40mm → 1 英寸"), convert_to_imperial("25.40mm") == '1"',
              convert_to_imperial("25.40mm"))

        # 公制图纸整链路走一遍英制输出：不翻译、只换单位，并且单位声明栏要跟着改。
        # 这段专门防「换算通了、单位声明还写着 mm」这种自相矛盾的产出 ——
        # 那样车间会按英寸读一份其实还是毫米的数，比不换算更危险。
        src_mm = os.path.join(tmp, "metric.pdf")
        docm = pymupdf.open()
        pm = docm.new_page(width=420, height=300)
        pm.insert_text((40, 60), "Bracket 2000mm wide", fontsize=12)
        pm.insert_text((40, 90), "UNITS", fontsize=9)
        pm.insert_text((40, 104), "mm", fontsize=9)
        docm.save(src_mm)
        docm.close()
        # src=dst=en：只换单位不换语言，正好是「客户要一份公制/英制版的英文图」那种用法
        tr3 = Translator(dict(cfg, translate={"src": "en", "dst": "en",
                                              "units": "imperial"}))
        dst3 = os.path.join(tmp, "out_mm2inch.pdf")
        stats3 = {}
        pdf_engine.process_pdf(src_mm, dst3, None, render_preview=False,
                               translate_batch=tr3.translate_many,
                               scan_images=False, stats_out=stats3,
                               unit_mode="imperial", verify=False)
        d4 = pymupdf.open(dst3)
        text3 = d4[0].get_text()
        d4.close()
        check(T("公制图纸转英制") + '  2000mm → 78.74"', '78.74"' in text3,
              text3.replace("\n", " ")[:60])
        check(T("英制输出的单位声明已改写"),
              stats3.get("unit_decl_fixed", 0) >= 1 and "INCHES" in text3,
              i18n.fmt("改写 {n} 处", n=stats3.get("unit_decl_fixed", 0)))

        # 目标语的字体覆盖：日文假名、韩文都要能写出来。
        # 缺字形不会报错，只会把字画成空白方块，打包装到别人电脑上才发现就晚了。
        # 实测 Windows 的中文字体都没有韩文字形，只有内置 CJK 字体覆盖得住。
        try:
            from core.pdf_engine import font_for
            # 这两串是取样字符，不是界面文案，所以不套 T()
            ja = all(font_for(c).has_glyph(ord(c)) for c in "日本語")
            ko = all(font_for(c).has_glyph(ord(c)) for c in "한국어")
            check(T("日文·韩文字形覆盖"), ja and ko,
                  f"ja={'ok' if ja else 'x'} ko={'ok' if ko else 'x'}")
        except Exception as exc:
            check(T("日文·韩文字形覆盖"), False, f"{type(exc).__name__}: {exc}")

        # 目标语言选「自动」必须等于系统语言，不是「按原文反向」。
        # 这条错了不会崩、不会报错，只会把日本用户的英文图纸悄悄翻成中文 ——
        # 界面看着一切正常，产出是错的，所以拿三种系统语言钉死它
        saved_sys = i18n._sys_cache
        try:
            got = {}
            for sys_code in ("ja", "zh", "en"):
                i18n._sys_cache = sys_code
                probe = Translator(dict(cfg, translate={"src": "auto",
                                                       "dst": "auto",
                                                       "units": "metric"}))
                got[sys_code] = probe._resolve("en")
            check(T("目标语言自动＝系统语言"),
                  got["ja"] == ("en", "ja") and got["zh"] == ("en", "zh")
                  and got["en"] == ("en", None),
                  f"ja→{got['ja'][1]} zh→{got['zh'][1]} en→{got['en'][1]}")
        except Exception as exc:
            check(T("目标语言自动＝系统语言"), False,
                  f"{type(exc).__name__}: {exc}")
        finally:
            i18n._sys_cache = saved_sys

        # 界面语言默认：配置里没存过时看系统语言。
        # 只认中文（只有中英两套词表），其他语言的系统一律给英文 ——
        # 没有对应词表却硬塞一个语种码，T() 查不到会整片落回中文原文，
        # 那种界面比英文更难懂，而且看起来像坏了。
        saved_sys = i18n._sys_cache
        try:
            got = {}
            for sys_code in ("zh", "en", "ja"):
                i18n._sys_cache = sys_code
                got[sys_code] = _initial_lang({})
            pinned = _initial_lang({"ui": {"lang": "en"}})
            check(T("界面语言默认跟随系统"),
                  got["zh"] == "zh" and got["en"] == "en"
                  and got["ja"] == "en" and pinned == "en",
                  f"zh→{got['zh']} en→{got['en']} ja→{got['ja']} "
                  f"配置优先→{pinned}")
        except Exception as exc:
            check(T("界面语言默认跟随系统"), False, f"{type(exc).__name__}: {exc}")
        finally:
            i18n._sys_cache = saved_sys

        png = os.path.join(tmp, "preview.png")
        pdf_engine.render_comparison(dst, png)
        check(T("生成预览图"), os.path.exists(png) and os.path.getsize(png) > 1000,
              f"{os.path.getsize(png) // 1024} KB" if os.path.exists(png) else T("没生成"))
    except Exception as exc:
        check(T("端到端流程"), False, f"{type(exc).__name__}: {exc}")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    # 转 Word：这一步只能靠「真出一份文件」来验。docx 的母版、字体测量、
    # 底图渲染任何一环在打包后失效，报错都指向库内部，看不出是打包漏了文件 ——
    # 而这三样恰恰都是静态分析容易漏的东西。定制版才有这个功能，通用版跳过。
    if _edition.word_export():
        import shutil
        import tempfile
        wdir = tempfile.mkdtemp(prefix="pdftr_word_")
        try:
            from core import word_export
            spdf = os.path.join(wdir, "w.pdf")
            dx = pymupdf.open()
            pg = dx.new_page(width=300, height=200)
            pg.insert_text((40, 80), "Frame 50x50x2.5mm", fontsize=11)
            dx.save(spdf)
            dx.close()
            out = os.path.join(wdir, "w.docx")
            info = word_export.export_pdf(spdf, out)
            size = os.path.getsize(out) if os.path.exists(out) else 0
            # 文件太小说明只写了个空壳；文本框数为 0 说明文字层没写进去
            check(T("转 Word 出得了可编辑文件"),
                  size > 3000 and info.get("boxes", 0) >= 1,
                  f"{size // 1024} KB · {info.get('boxes', 0)} 个文本框 · "
                  f"用时 {info.get('seconds', 0)}s")
        except Exception as exc:
            check(T("转 Word 出得了可编辑文件"), False,
                  f"{type(exc).__name__}: {exc}")
        finally:
            shutil.rmtree(wdir, ignore_errors=True)

        # 文档模式：造一份带整页表格的 PDF，看能不能还原成真表格。
        # 这项要保住的是「表格能加行改列」—— 真表格在 docx 里就是 w:tbl，
        # 不能用文本框拼，否则客户在 Word 里加不了行。
        wdir = tempfile.mkdtemp(prefix="pdftr_word_doc_")
        try:
            from core import word_doc
            spdf = os.path.join(wdir, "d.pdf")
            dx = pymupdf.open()
            pg = dx.new_page(width=595, height=842)
            # 画一张 3 列 6 行的完整网格，占页面 60%。
            # 线条必须画全：只画外框和几条内线时，表格识别会只框住表的左半边，
            # 占比算出来偏低，模式判断会误判成图纸（试过，0.125 对 0.20）。
            x0, y0, x1, y1 = 50, 90, 545, 700
            n_row, n_col = 6, 3
            rh = (y1 - y0) / n_row
            cw = (x1 - x0) / n_col
            for r in range(n_row + 1):
                pg.draw_line((x0, y0 + r * rh), (x1, y0 + r * rh),
                             color=(0, 0, 0), width=0.7)
            for c in range(n_col + 1):
                pg.draw_line((x0 + c * cw, y0), (x0 + c * cw, y1),
                             color=(0, 0, 0), width=0.7)
            cells = [("Feature", "Requirement", "Note"),
                     ("Material", "Q235B", "hot rolled"),
                     ("Thickness", "15.88 mm", "tolerance 0.5"),
                     ("Finish", "black", ""),
                     ("Holes", "8 x D16", "through"),
                     ("Weight", "18.14 kg", "approx")]
            for r, row in enumerate(cells):
                yy = y0 + r * rh + rh * 0.65
                for c, val in enumerate(row):
                    if val:
                        pg.insert_text((x0 + c * cw + 8, yy), val, fontsize=11)
            dx.save(spdf)
            dx.close()
            mode = word_doc.detect_mode(spdf)
            out = os.path.join(wdir, "d.docx")
            info = word_doc.export_pdf_doc(spdf, out)
            ok_tbl = info.get("tables", 0) >= 1
            # 再读回来确认 cell 里真有字（写到 w:tbl 里才算数）
            from docx import Document as _D
            dd = _D(out) if os.path.exists(out) else None
            texts = []
            if dd is not None and dd.tables:
                texts = [c.text.strip() for c in dd.tables[0].rows[0].cells]
            check(T("文档模式转出真表格"),
                  ok_tbl and any("Feature" in x for x in texts),
                  f"{info.get('tables', 0)} 个表 · 首行 {texts} · "
                  f"判为{'文档' if mode == 'doc' else '图纸'}")
        except Exception as exc:
            check(T("文档模式转出真表格"), False,
                  f"{type(exc).__name__}: {exc}")
        finally:
            shutil.rmtree(wdir, ignore_errors=True)

    # 转曲文字检测：绝不能把文字层里已经有的字报成「曲线文字」。
    # 误报的代价是每次出图都多出一串假警报要人工核，
    # 比不报更糟 —— 用户会直接无视整份清单。
    try:
        if image_text.ocr_available():
            d = pymupdf.open()
            p = d.new_page(width=320, height=220)
            p.insert_text((40, 100), "Front view", fontsize=12)
            got = image_text.scan_outlined_text(p)
            check(T("转曲文字不误报文字层"), len(got) == 0,
                  f"报出 {len(got)} 处：{[t for _b, t in got][:3]}")
            d.close()
        else:
            check(T("转曲文字不误报文字层"), True, T("OCR 组件不可用，跳过"))
    except Exception as exc:
        check(T("转曲文字不误报文字层"), False, f"{type(exc).__name__}: {exc}")

    # 转曲文字就地改写：认字这一步对不对，决定会不会往图上写错词。
    # OCR 读空心字会把 i 读成 l（Top vlew、Sldo vow 都实测出现过），
    # 这里钉住「错一个字母也要认回原词」，否则宁可留英文。
    try:
        t1 = image_text.lookup_outline_term("Top vlew")
        t2 = image_text.lookup_outline_term("Cut B - B")
        t3 = image_text.lookup_outline_term("Zzz qqq")
        check(T("曲线文字认词不出错"),
              t1 == "俯视图" and t2 == "B-B 剖视" and t3 is None,
              f"Top vlew->{t1} Cut B - B->{t2} Zzz qqq->{t3}")
    except Exception as exc:
        check(T("曲线文字认词不出错"), False, f"{type(exc).__name__}: {exc}")

    # 文字层里的字不该被这条路碰：它只负责「文字层里没有的那部分」。
    # 万一误吃进去，等于同一行字被写两遍（叠影），比不译更难看。
    try:
        d = pymupdf.open()
        p = d.new_page(width=320, height=220)
        p.insert_text((40, 100), "Front view", fontsize=12)
        n, left = image_text.rewrite_outlined(p)
        check(T("曲线文字不碰文字层"), n == 0 and not left,
              f"改写 {n} 处，残留 {len(left)} 处")
        d.close()
    except Exception as exc:
        check(T("曲线文字不碰文字层"), False, f"{type(exc).__name__}: {exc}")

    # 本机部署：不填密钥也要能用，而且不该冒出云端费用。
    # 这两条是「本机模型」这个选项能成立的前提，退了就等于让用户白配一场。
    try:
        from core.llm_client import LLMClient, price_of
        c = LLMClient({"provider": "local", "base_url": "http://127.0.0.1:11434/v1",
                       "model": "self-test", "api_key": ""})
        price = price_of("local", "self-test")
        check(T("本机部署免密钥"),
              bool(c.available()) and price == (0.0, 0.0),
              f"available={c.available()} price={price}")
    except Exception as exc:
        check(T("本机部署免密钥"), False, f"{type(exc).__name__}: {exc}")

    # 排版规则：这一版新加的三条，全部是客户看图看出来的问题。
    #
    # 1) 词距。CAD 导出把一句话切成多个 span、中间没有空格字符时，
    #    按坐标补空格，不能拼成 QTY750panels；
    #    但同一个数字被切开的（10|20）不能补成 10 20。
    try:
        spans = [{"text": "QTY", "bbox": (100, 100, 120, 110), "size": 10},
                 {"text": "750", "bbox": (123, 100, 140, 110), "size": 10},
                 {"text": "panels", "bbox": (143, 100, 175, 110), "size": 10}]
        glued = typography.join_spans(spans)
        kept = typography.join_spans(
            [{"text": "10", "bbox": (0, 0, 10, 10), "size": 10},
             {"text": "20", "bbox": (10, 0, 20, 10), "size": 10}])
        check(T("词距按坐标补空格"),
              glued == "QTY 750 panels" and kept == "1020",
              f"{glued!r} / {kept!r}")
    except Exception as exc:
        check(T("词距按坐标补空格"), False, f"{type(exc).__name__}: {exc}")

    # 2) 字号按字面高度反算。同一段墨迹高度，全大写的行要写更大的字号、
    #    带下伸部的行要写更小的字号，写出来的高度才一样 ——
    #    这是「看着不像后贴的」的关键。
    #    拉丁文另有 INK_SCALE_LATIN 折减（见 typography 里的说明）：中译英时
    #    英文墨迹高取汉字的七八成，否则字号数字变成中文的 1.33 倍、字宽翻两倍，
    #    客户看到的就是「英文字太大了」。所以断言按折减后的目标比，不按 1:1。
    try:
        f = pymupdf.Font("helv")
        caps = typography.size_for_ink(f, "SURFACE TREATMENT", 6.0)
        desc = typography.size_for_ink(f, "Hot-dip galvanized", 6.0)
        cjk = typography.size_for_ink(image_text._get_cjk_font(), "门板", 6.0)
        want_latin = 6.0 * typography.INK_SCALE_LATIN
        ok_size = (caps > desc + 0.5 and 5.5 < cjk < 7.0
                   and abs(caps * typography.ink_ratio(f, "SURFACE TREATMENT")
                           - want_latin) < 0.05
                   and abs(desc * typography.ink_ratio(f, "Hot-dip galvanized")
                           - want_latin) < 0.05)
        check(T("字号按字面高度反算"), ok_size,
              f"全大写 {caps:.2f} / 带下伸部 {desc:.2f} / 汉字 {cjk:.2f}"
              f" / 拉丁折减 {typography.INK_SCALE_LATIN}")
    except Exception as exc:
        check(T("字号按字面高度反算"), False, f"{type(exc).__name__}: {exc}")

    # 3) 标点与空格。中文用全角、英文冒号后补空格、数字里的点和逗号不许动。
    try:
        a = typography.normalize("SURFACE TREATMENT:Hot-dip  galvanized")
        b = typography.normalize("表面处理:热镀锌,厚度5.00mm(参考)")
        c2 = typography.normalize("5.00mm , 1,000 pcs")
        ok_punct = (a == "SURFACE TREATMENT: Hot-dip galvanized"
                    and b == "表面处理：热镀锌，厚度5.00mm（参考）"
                    and c2 == "5.00mm, 1,000 pcs")
        check(T("标点与空格规范"), ok_punct, f"{a} | {b} | {c2}")
    except Exception as exc:
        check(T("标点与空格规范"), False, f"{type(exc).__name__}: {exc}")

    # 4) 粘在一起的词要拆得开。客户图上的 QTY750 panels 和
    #    QTY750panels 两串都原样留着英文，就是因为没拆开、翻译器当成型号。
    #    同时要保证型号不被拆坏（M8X30、DN50 拆开就是另一个零件）。
    try:
        vocab = image_text._get_word_vocab()
        cut1 = typography.split_glued_text("QTY750panels", vocab)
        cut2 = typography.split_glued_text("QTY750 panels", vocab)
        keep1 = typography.split_glued_text("M8X30 BOLTS", vocab)
        keep2 = typography.split_glued_text("DN50", vocab)
        ok_glue = (cut1 == "QTY 750 panels" and cut2 == "QTY 750 panels"
                   and keep1 == "M8X30 BOLTS" and keep2 == "DN50")
        check(T("粘连的词拆得开"), ok_glue,
              f"{cut1!r} / {cut2!r} / {keep1!r} / {keep2!r}")
    except Exception as exc:
        check(T("粘连的词拆得开"), False, f"{type(exc).__name__}: {exc}")

    # 5) 标题栏的 DRAWING NO. 不能被译成「图纸不允许有.」。
    #    术语表里 NO 单独对应「不允许有」，只该在 NO SCRATCH 这类整句里用。
    try:
        from core import dict_engine as _de
        _gl = _de.Glossary()
        t1 = _de.en_to_zh("DRAWING NO.:SB-2024-001-REV", _gl)[0]
        t2 = _de.en_to_zh("DRAWING NO.: SB-2024-001-REV", _gl)[0]
        t3 = _de.en_to_zh("NO SCRATCH ON SURFACE", _gl)[0]
        ok_title = ("图纸编号" in t1 and "图纸编号" in t2
                    and "不允许有" not in t1 and "不允许有" not in t2
                    and "不允许有" in t3)
        check(T("标题栏编号不被译错"), ok_title, f"{t1} | {t2} | {t3}")
    except Exception as exc:
        check(T("标题栏编号不被译错"), False, f"{type(exc).__name__}: {exc}")

    # 6) 冒号粘着字母时整条也要能译。客户图上
    #    SURFACE TREATMENT:Hot-dip galvanized 整条留英文，就是卡在这里。
    try:
        s = "SURFACE TREATMENT:Hot-dip galvanized"
        one = _de.en_to_zh(s, _gl)[0]
        two = image_text.lookup_outline_term(s)
        junk = image_text.lookup_outline_term("XYZQW VLEW")
        ok_gap = ("表面处理" in one and "热浸锌" in one
                  and two and "表面处理" in two and junk is None)
        check(T("冒号粘连的整条能译"), ok_gap, f"{one} | {two} | {junk}")
    except Exception as exc:
        check(T("冒号粘连的整条能译"), False, f"{type(exc).__name__}: {exc}")

    # 7) 模型爱给数值补尾零（3mm→3.00mm、1000mm→1000.00mm），
    #    一处白长两三个字符，长句就被挤着缩字号。出口要把它们收回去。
    try:
        tight = {
            "3.00mm thick corner guard": "3mm thick corner guard",
            "POST 80*80*3.00mm": "POST 80×80×3mm",
            "1000.00mm long crossbar": "1000mm long crossbar",
            "25mm x 25mm x 1.5mm": "25×25×1.5mm",
        }
        bad = {k: typography.tighten_numbers(k) for k, v in tight.items()
               if typography.tighten_numbers(k) != v}
        check(T("模型补的尾零会收回"), not bad, str(bad) if bad else "4 例")
    except Exception as exc:
        check(T("模型补的尾零会收回"), False, f"{type(exc).__name__}: {exc}")

    # 8) 收紧数字不能碰带含义的位数：公差、螺纹、型号、千分位。
    try:
        keep = ["M8x30 bolts", "M8×1.25 thread", "tolerance ±0.50mm",
                "radius R0.50", "1,000 pcs", "DN50 SCH40", "SCH40"]
        changed = [s for s in keep if typography.tighten_numbers(s) != s]
        check(T("型号与公差原样不动"), not changed, str(changed) if changed else "7 例")
    except Exception as exc:
        check(T("型号与公差原样不动"), False, f"{type(exc).__name__}: {exc}")

    # 9) 字不能小到印出来是一道灰线。中文译成英文后长度是原来的一倍多，
    #    按原框硬缩会把 7pt 的标注写到 3.5pt（实测过）。
    #    这里造一条塞不下的长标注，要求它要么折行、要么保持可读、要么老实放弃。
    try:
        import pymupdf
        long_en = "Hot-dip galvanized square tube 25×25×1.5mm thick"
        g = pdf_engine.TextGroup()
        g.rect = pymupdf.Rect(100, 100, 152, 109)
        g.size, g.angle, g.dir = 7.0, 0.0, (1, 0)
        g.block, g.spans, g.text = 0, [], long_en
        p = pdf_engine.plan_group(g, long_en, obstacles=())
        ok_size = (not p["fits"]) or p["size"] >= typography.MIN_READABLE - 0.01
        check(T("译文字号不低于可读下限"), ok_size,
              "fits=%s size=%.2f 最低%.1f" % (p["fits"], p["size"],
                                            typography.MIN_READABLE))
    except Exception as exc:
        check(T("译文字号不低于可读下限"), False, f"{type(exc).__name__}: {exc}")

    # 空间感知：造一页「两条标注只隔一个字高」的图纸，跑真实的排版决策，
    # 看译文会不会叠在一起、会不会越出图框。
    #
    # 这两条盯的是客户实际报上来的病症（截图里 3mm THK corner guard 压住
    # Yellow parts、Inner frame 压住 Purple parts）。用合成样本是因为
    # 客户的原始文件不在我们手里，而这两种坏法跟文件无关，只跟间距有关。
    try:
        from core import layout as _layout
        from core import image_text as _it

        doc = pymupdf.open()
        page = doc.new_page(width=400, height=300)
        # 图框：右边故意留 60pt 空白，越界检测才有意义
        page.draw_rect(pymupdf.Rect(20, 20, 340, 280), color=(0, 0, 0), width=1)
        # 两块「图形」当障碍。要填色 —— 空心矩形框里面是白的，
        # 探针放在框内部会被正确判成空白，测不出「挡得住」这件事
        page.draw_rect(pymupdf.Rect(120, 90, 300, 120), color=(0, 0, 0),
                       fill=(0.75, 0.75, 0.75), width=1)
        page.draw_rect(pymupdf.Rect(120, 138, 300, 168), color=(0, 0, 0),
                       fill=(0.75, 0.75, 0.75), width=1)

        space = _layout.PageSpace(page)
        frame_ok = bool(space.frame.width < page.rect.width - 30)
        # 图形内部不许被判成空白
        blocked = not space.is_clear(pymupdf.Rect(130, 95, 290, 115))
        # 右上角是真空白
        free_ok = space.is_clear(pymupdf.Rect(200, 30, 320, 44))
        # 图框右侧那 60pt 空白在框外，不许放东西
        outside = not space.is_clear(pymupdf.Rect(345, 100, 390, 114))
        check(T("空间感知认得出图框与空白"),
              frame_ok and blocked and free_ok and outside,
              f"图框识别={frame_ok} 图形挡得住={blocked} 空白可用={free_ok} 框外拒绝={outside}")

        # 两条紧邻的标注：第一条的译文按原字号放不下、必须折行，
        # 折出来的行不许压到第二条的框上
        c1 = {"text": "内部框架20*30*2mm", "rect": pymupdf.Rect(40, 60, 106, 71),
              "bg": (255, 255, 255), "fg": (0, 160, 0), "hint": "zh",
              "vertical": False, "ink_h": 9.0}
        c2 = {"text": "紫色部分", "rect": pymupdf.Rect(60, 72, 90, 83),
              "bg": (255, 255, 255), "fg": (0, 160, 0), "hint": "zh",
              "vertical": False, "ink_h": 9.0}
        p1 = _it._plan_one(c1, "Inner frame 20×30×2mm", None, space=space)
        p2 = _it._plan_one(c2, "Purple parts", None, space=space)
        no_overlap = bool(p1 and p2 and not p1[7].intersects(p2[7]))
        inside = bool(p1 and space.frame.contains(p1[7]) and
                      p2 and space.frame.contains(p2[7]))
        check(T("两条相邻标注各写各的不叠"), no_overlap and inside,
              f"都写成={bool(p1 and p2)} 不重叠={no_overlap} 在图框内={inside}")
        doc.close()
    except Exception as exc:
        check(T("空间感知认得出图框与空白"), False, f"{type(exc).__name__}: {exc}")
        check(T("两条相邻标注各写各的不叠"), False, f"{type(exc).__name__}: {exc}")

    # 居中式标题：译文比原文长一倍时，重心必须原地不动，也不能一路长到图框线上。
    #
    # 客户报的病症是「原本在正中的标题，翻译后偏向一侧」「还有的几乎要出格子」。
    # 成因是排版只会「左端固定往右长」和「右端固定往左长」两种长法 ——
    # 文本一长一倍，重心必然被推走一半增量。这里造一页最小可复现的样本：
    # 标题对着下面的图形居中，译文长度是原文的两倍多。
    try:
        from core import layout as _layout2
        from core import image_text as _it2

        doc = pymupdf.open()
        page = doc.new_page(width=400, height=300)
        page.draw_rect(pymupdf.Rect(20, 20, 340, 280), color=(0, 0, 0), width=1)
        # 标题所标注的图形：中心 180，比标题宽一倍以上
        page.draw_rect(pymupdf.Rect(120, 120, 240, 210), color=(0, 0, 0),
                       fill=(0.75, 0.75, 0.75), width=1)
        sp2 = _layout2.PageSpace(page)

        # 标题框中心 180 = 图形中心，原件里就是居中的
        ct = {"text": "外框正视图", "rect": pymupdf.Rect(155, 60, 205, 75),
              "bg": (255, 255, 255), "fg": (0, 160, 0), "hint": "zh",
              "vertical": False, "ink_h": 9.0}
        _it2._assign_align(page, [ct], sp2)
        got = _it2._plan_one(ct, "Exterior Front View", None, space=sp2)
        shifted = (abs((got[7].x0 + got[7].x1) / 2.0 - 180.0) if got else 99.0)
        # 安全边距：字高 9pt，至少要离图框 9pt（框在 20 / 340 上）
        margin = (min(got[7].x0 - 20.0, 340.0 - got[7].x1) if got else -1.0)
        check(T("居中标题译文变长后重心不动"),
              bool(got) and ct.get("align") == "center" and shifted <= 9.0 * 0.5 + 0.01,
              "认出居中=%s 重心偏移=%.2fpt" % (ct.get("align") == "center", shifted))
        check(T("居中标题不贴着图框写"), bool(got) and margin >= 9.0 - 0.01,
              "离框边=%.2fpt 需要≥9pt" % margin)

        # 反面：不居中的标注不许被当成居中处理（左端应保持不动）
        ca = {"text": "蓝色部分", "rect": pymupdf.Rect(40, 60, 80, 75),
              "bg": (255, 255, 255), "fg": (0, 160, 0), "hint": "zh",
              "vertical": False, "ink_h": 9.0}
        _it2._assign_align(page, [ca], sp2)
        pa = _it2._plan_one(ca, "Blue parts", None, space=sp2)
        left_kept = bool(pa) and abs(pa[7].x0 - 40.0) <= 1.0
        check(T("不居中的标注仍靠左写"),
              ca.get("align") is None and left_kept,
              "误判居中=%s 左端=%.1f(应40)" % (ca.get("align") == "center",
                                              pa[7].x0 if pa else -1))
        doc.close()
    except Exception as exc:
        check(T("居中标题译文变长后重心不动"), False,
              f"{type(exc).__name__}: {exc}")
        check(T("居中标题不贴着图框写"), False, f"{type(exc).__name__}: {exc}")
        check(T("不居中的标注仍靠左写"), False, f"{type(exc).__name__}: {exc}")

    # 工程符号：OCR 读不出直径符号（实测整页 300dpi 直接丢弃、800dpi 读成 0），
    # 只能从字形结构上认 —— 圆环被斜线分成两个洞。
    # 这里造一张样张，正例必须认出来，反例（数字 8、百分号、汉字「日」）一个都不许认。
    try:
        from core import image_text as _it3
        from core import glyphs as _gl

        if not _it3.ocr_available():
            check(T("OCR 丢掉的直径符号能从字形找回来"), True, "OCR 组件未安装，跳过")
            check(T("数字与百分号不被当成直径符号"), True, "OCR 组件未安装，跳过")
            check(T("原文已有的直径符号一个字都不改"), True, "OCR 组件未安装，跳过")
        else:
            _np3 = _it3._numpy()
            doc2 = pymupdf.open()
            page2 = doc2.new_page(width=320, height=340)
            # 四种期望：补=该补上、不动=不许动、原样=原文已有真符号一个字不改
            _rows = [("ø12mm", "12mm", "补"), ("Ø50", "50", "补"),
                     ("25mm", "25mm", "不动"), ("8mm", "8mm", "不动"),
                     ("100%", "100%", "不动"), ("日", "日", "不动"),
                     # 带斜线的零：形状跟大写 Ø 分不开，只能靠「该位置已有
                     # 数字」这一道挡。挡住了就是不动，漏过去会变成 ø012mm。
                     ("ø12mm", "012mm", "不动"),
                     # 原文本来就是真符号：OCR 读对了，形状层一个字都不许改，
                     # 尤其不许把小写改判成大写。
                     ("ø12mm", "ø12mm", "原样")]
            _boxes, _yy = [], 30
            for _src, _ocr, _mode in _rows:
                _fn = "china-s" if _src == "日" else "helv"
                page2.insert_text((20, _yy), _src, fontsize=16,
                                  color=(0.5, 0.5, 0.5), fontname=_fn)
                _boxes.append((pymupdf.Rect(16, _yy - 18, 110, _yy + 6),
                               _ocr, _mode, _src))
                _yy += 34
            _pix3 = page2.get_pixmap(matrix=pymupdf.Matrix(3, 3))
            _arr = _np3.frombuffer(_pix3.samples, dtype=_np3.uint8).reshape(
                _pix3.height, _pix3.width, _pix3.n)
            _rgb = (_arr[:, :, :3] if _pix3.n >= 3
                    else _np3.repeat(_arr[:, :, :1], 3, axis=2)).astype(int)

            _hit, _miss, _false, _rewrite = [], [], [], []
            for _rect, _ocr, _mode, _src in _boxes:
                _new, _added = _gl.complete_symbols(
                    page2, page2.rect, _rect, 3, _ocr, rgb=_rgb)
                _got = ("ø" in _new) or ("Ø" in _new)
                if _mode == "补":
                    if _got and len(_new) > len(_ocr):
                        _hit.append(_src)
                    else:
                        _miss.append("%s→%s" % (_src, _new))
                elif _mode == "不动":
                    if _new != _ocr:
                        _false.append("%s→%s" % (_src, _new))
                else:
                    if _new != _ocr:
                        _rewrite.append("%s:%s→%s" % (_src, _ocr, _new))
            check(T("OCR 丢掉的直径符号能从字形找回来"),
                  not _miss, "认出=%s 漏掉=%s" % (_hit, _miss or "无"))
            check(T("数字与百分号不被当成直径符号"),
                  not _false, "误认=%s" % (_false or "无"))
            check(T("原文已有的直径符号一个字都不改"),
                  not _rewrite, "改写=%s" % (_rewrite or "无"))
            doc2.close()
    except Exception as exc:
        check(T("OCR 丢掉的直径符号能从字形找回来"), False,
              f"{type(exc).__name__}: {exc}")
        check(T("数字与百分号不被当成直径符号"), False,
              f"{type(exc).__name__}: {exc}")
        check(T("原文已有的直径符号一个字都不改"), False,
              f"{type(exc).__name__}: {exc}")

    # 纯尺寸标注必须原样留着，不许被"重画"一遍。
    #
    # 客户报的病症是「ø 符号被翻译成了 @」。链条有三段：
    #   ① 上游把符号弄坏（OCR 把 ø 认成 @ / 0 / ·，PDF 字体缺 ToUnicode 抽成 ·）；
    #   ② 出口后处理无条件给 mm 值补两位小数（ø12mm → ø12.00mm），文本"变了"；
    #   ③ 下游只判「变了没有」，于是擦掉原字、用我们的字体重写 → @12.00mm。
    # 修法是②不再乱补、③改成比"内容"（same_content）而不是比字符串。
    # 这一项盯的是③：一个内容没变的尺寸标注，排版层必须返回"不写"。
    try:
        from core import layout as _layout3
        from core import image_text as _it3
        from core import typography as _ty3
        from core import translate as _tr3

        doc = pymupdf.open()
        page = doc.new_page(width=400, height=300)
        page.draw_rect(pymupdf.Rect(20, 20, 340, 280), color=(0, 0, 0), width=1)
        sp3 = _layout3.PageSpace(page)
        box = pymupdf.Rect(60, 60, 130, 76)

        # ① 符号被上游弄坏、内容却没变：这条必须原样保留
        c_bad = {"text": "@12mm", "rect": box, "bg": (255, 255, 255),
                 "fg": (0, 160, 0), "hint": "none", "vertical": False,
                 "ink_h": 11.0}
        kept = _it3._plan_one(c_bad, "@12mm", None, space=sp3) is None
        check(T("坏符号的尺寸标注不会被重画"), kept,
              "写成=%s（应为不写）" % (not kept))

        # ② 尾零不再凭空补：25mm 不许变成 25.00mm
        zero = _tr3.normalize_metric_format("25mm")
        check(T("整数尺寸不再补两位小数"), zero == "25mm", "得到 %r" % zero)

        # ③ 真有内容的仍然照翻（别把闸门关死）
        c_ok = {"text": "外框正视图", "rect": box, "bg": (255, 255, 255),
                "fg": (0, 160, 0), "hint": "zh", "vertical": False,
                "ink_h": 11.0}
        wrote = _it3._plan_one(c_ok, "Frame front view", None, space=sp3)
        check(T("有可译内容的照常写"), bool(wrote) and wrote[1] == "Frame front view",
              "写成=%s" % (wrote[1] if wrote else None))

        # ④ 漏译清单不许把纯尺寸算进去（25mm 不是没翻，是不用翻）
        check(T("纯尺寸不算漏译"), not _ty3.needs_translation("25mm")
              and not _ty3.needs_translation("ø12mm")
              and _ty3.needs_translation("3公斤"),
              "25mm=%s ø12mm=%s 3公斤=%s" % (
                  _ty3.needs_translation("25mm"),
                  _ty3.needs_translation("ø12mm"),
                  _ty3.needs_translation("3公斤")))
        doc.close()
    except Exception as exc:
        for _k in ("坏符号的尺寸标注不会被重画", "整数尺寸不再补两位小数",
                   "有可译内容的照常写", "纯尺寸不算漏译"):
            check(T(_k), False, f"{type(exc).__name__}: {exc}")

    # 客户锁定的译名：只在这一版确实有锁定词时才需要验。
    #
    # 为什么值得占一项自检：这类词的价值全在「机器给出别的说法时能不能纠回来」。
    # 词库改一行、正则改一个字符，都可能让它悄悄失效 —— 而失效的表现是
    # 译文看起来完全正常（pallet 也是个合法的英文词），客户不比对旧图发现不了。
    try:
        _tr9 = Translator(load_config())
        _lk = getattr(_tr9.glossary, "locked", {}) or {}
        if not _lk:
            # 通用版没有锁定词，两项都登记成跳过 —— 两版自检项数保持一致，
            # 客户报「57 项」还是「58 项」时不会以为是装错了版本
            check(T("客户锁定译名不被机翻改掉"), True, "本版无锁定词，跳过")
            check(T("客户叫法只管标注不管整句"), True, "本版无锁定词，跳过")
        else:
            _miss = []
            for _zh, (_want, _wrongs) in _lk.items():
                if not _wrongs:
                    continue
                _fake = _wrongs[0].capitalize()
                _got = _tr9._apply_locked_terms(_zh, _fake)
                if _want.lower() not in (_got or "").lower():
                    _miss.append("%s→%s" % (_fake, _got))
            check(T("客户锁定译名不被机翻改掉"), not _miss,
                  "%d 条锁定词，%s" % (len(_lk), "全部生效" if not _miss
                                      else "没改回来：" + "、".join(_miss)))

            # 这一项管两边：整句里不许硬改，标注（含标题这种名词短语）仍要改。
            # 客户 2026-11-15 明确「出现在整句或文章里就不用遵守对译规则」，
            # 判据见 Translator._is_label。只测「不改」的话，一个永远返回
            # False 的 _is_label 也能过 —— 那等于把功能关掉了还报通过。
            _zh0 = next(iter(_lk))
            _ok0 = _lk[_zh0][0].lower()          # 客户要的写法
            _w0 = (_lk[_zh0][1] or ["wrong"])[0].lower()   # 机翻常给出的错写法
            _nochange = [
                "底层采用%s堆叠，按颜色分区" % _zh0,
                "底层采用%s堆叠" % _zh0,
                "%s堆叠时应错位码放以免倾倒，装柜前用缠绕膜固定" % _zh0,
            ]
            _yeschange = [
                _zh0,
                "临时%s俯视图" % _zh0,
                "3.05米%s示意图" % _zh0,
            ]
            _bad = []
            for _s in _nochange:
                if _tr9._apply_locked_terms(_s, "Text with %s inside" % _w0) \
                        != "Text with %s inside" % _w0:
                    _bad.append("整句被改：" + _s)
            for _s in _yeschange:
                if _ok0 not in _tr9._apply_locked_terms(
                        _s, "Text with %s inside" % _w0).lower():
                    _bad.append("标注没改：" + _s)
            check(T("客户叫法只管标注不管整句"), not _bad,
                  "锁定 %d 条；整句 3 例不动、标注 3 例照改" % len(_lk)
                  if not _bad else "；".join(_bad))
    except Exception as exc:
        check(T("客户锁定译名不被机翻改掉"), False,
              f"{type(exc).__name__}: {exc}")

    head = T("自检全部通过 —— 这个版本可以正常用。") if ok else \
        T("自检发现问题，请把下面内容发给开发者。")
    # 头部点名「哪个版本、数据在哪」：客户手上可能同时装着通用版和定制版，
    # 报问题时不写清楚版本，两边对不上号要靠猜。
    report = head + "\n\n" + app_name_with_ver() + "\n" + \
        "\n".join(lines) + "\n\n" + \
        i18n.fmt("数据目录：{p}", p=_DATA_DIR)
    try:
        os.makedirs(_DATA_DIR, exist_ok=True)
        with open(os.path.join(_DATA_DIR, "selftest.log"), "w",
                  encoding="utf-8") as f:
            f.write(report + "\n")
    except Exception:
        pass
    _popup(app_title() + T(" · 自检"), report)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        sys.exit(0)
    try:
        enable_hidpi()
        _app = App()
        _app.win.report_callback_exception = lambda *a: _log_crash(*a)
        _app.run()
    except SystemExit:
        raise
    except Exception:
        _fatal(_tr("程序启动时出错，窗口无法打开。"))
