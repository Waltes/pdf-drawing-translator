"""
把 PDF 翻译项目的翻译内核挂到本项目的 import 路径上。

Excel 翻译器**不复制内核代码**。术语表、单位换算、AI 通道、缓存、大小写规则、
质检全部复用 PDF 项目那份：修一次两边生效，不会出现「同一句话 PDF 版和 Excel 版
译得不一样」这种查不出原因的问题。

代价：本项目运行时要能找到 PDF 项目目录。默认按同级目录找，可用环境变量
PDF_TRANSLATOR_HOME 覆盖。找不到就当场报清楚，不静默降级成「没有翻译器」。
"""

import os
import sys

# 两种摆法都要能找到内核：
# 1) xcore 就在 PDF 项目里（桌面版，含打包后的 exe）——core/ 与 xcore/ 同级；
# 2) xcore 在独立的 xlsx_translator 项目里——PDF 项目是它的同级目录。
# 先看自己所在目录有没有 core/，有就用它；没有再退回同级目录查找。
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_HERE)
_SIBLING_ROOT = os.path.join(
    os.path.dirname(_PROJECT_ROOT), "pdf_drawing_translator")
# PyInstaller 冻结后没有源码目录：core/ 已被打进 PYZ 字节码，磁盘上
# 不存在同名文件夹。此时不能再按路径找内核，直接交给 import 机制即可。
_FROZEN = bool(getattr(sys, "frozen", False))
_DEFAULT_HOME = (_PROJECT_ROOT if os.path.isdir(os.path.join(_PROJECT_ROOT, "core"))
                 else _SIBLING_ROOT)


def core_home():
    """返回 PDF 翻译项目的根目录（含 core/ 的那一层）"""
    if _FROZEN:
        # 打进 exe 后调用方只需要一个能用的路径标识，内核本身由
        # PyInstaller 的 hiddenimports 收集进 PYZ，import 时自然能找到。
        return os.path.dirname(os.path.abspath(sys.executable))
    home = os.environ.get("PDF_TRANSLATOR_HOME") or _DEFAULT_HOME
    home = os.path.abspath(home)
    if not os.path.isdir(os.path.join(home, "core")):
        raise RuntimeError(
            "找不到 PDF 翻译项目的 core/ 目录：%s\n"
            "本项目复用它的翻译内核，请把本目录放在 pdf_drawing_translator 同级，"
            "或设置环境变量 PDF_TRANSLATOR_HOME 指向该项目根目录。" % home)
    return home


def add_core_to_path():
    """幂等地把 PDF 项目根目录加进 sys.path"""
    if _FROZEN:
        # 冻结环境里 core 已在 PYZ 中，往 sys.path 塞一个不存在的源码目录
        # 没有意义；core_module() 会直接 importlib 拿到打进来的模块。
        return core_home()
    home = core_home()
    if home not in sys.path:
        sys.path.insert(0, home)
    return home


def get_translator(config=None):
    """
    拿一个配好的 Translator。

    配置（方向、单位模式、文档类型、API key）与 PDF 版共用同一份，
    这样术语表和缓存在两个工具之间是通的。doc_type 传 "document" ——
    报价单、BOM 表属于文档类，不是图纸标注。
    """
    add_core_to_path()
    from core.translate import Translator
    return Translator(config)


def core_module(name):
    """按名字取内核里的模块，例如 core_module("translate")"""
    add_core_to_path()
    import importlib
    return importlib.import_module("core." + name)
