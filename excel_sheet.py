"""
Excel 表格翻译工作表 —— 挂到主窗口 App 上的混入类。

分工：
- 界面控件仍在 app.py 的 _build_ui 里建（页签、按钮、拖拽区文案），
  这样共用同一套卡片，_fit_vertical 的高度分配不用推倒重来；
- 本模块只管「当前是哪张工作表、各自的文件清单、后台转换、输出动作」。

共用关系：翻译走 xcore/engine.py，engine 通过 xcore/bridge.py 取内核的
Translator。这里直接把 App 自己那个 Translator 实例传进去，账号、AI 接口、
术语表、缓存、用量记账就都是同一份，不会出现两个工具各记一笔账。
"""

import os
import subprocess
import sys
import threading
import traceback

from core import i18n
from core.i18n import T
from core.translate import UNIT_METRIC
from xcore import engine, guard

# 页签 key。用 "pdf" / "xlsx"，和文件后缀、日志缓存的键保持一致。
PDF_SHEET = "pdf"
XLS_SHEET = "xlsx"


def _warn_user(title, message, parent=None):
    """主线程弹一个用户看得见的提示框。

    日志区在窗口底部，窗口稍高就被挤出视野。方向不支持这类拦截如果只写
    一行日志，用户按下「开始转换」后按钮不变、进度不动，看起来就是程序坏了。
    """
    try:
        from tkinter import messagebox
        messagebox.showwarning(title, message, parent=parent)
    except Exception:
        # 无图形组件的环境（离线测试）里静默退回日志，不拖垮调用方
        pass


class ExcelSheetMixin:
    """提供第二张工作表所需的全部行为，App 多重继承它。"""

    # ---------------------------- 状态 ----------------------------
    def _init_sheet_state(self):
        """在 App.__init__ 里替代原来的 self.files = []。

        两张表各有自己的待翻译列表；self.files 始终指向当前那张表的列表，
        这样 _fill_list / _dequeue / _clear_files 这些既有代码一行都不用改。
        """
        self.sheet = getattr(self, "sheet", PDF_SHEET)
        self.files_pdf = []
        self.files_xlsx = []
        self.files = self.files_pdf if self.sheet == PDF_SHEET else self.files_xlsx
        self._log_cache = {}
        self.sheet_btns = {}
        self.last_out_dir = ""
        self.last_report_csv = ""

    def _sheet_ready(self, key):
        """切换页签时，没跑过任务的那一侧给一句准备就绪。"""
        return (T("准备就绪。把 PDF 图纸拖进来，或点击上方区域选择文件。")
                if key == PDF_SHEET else
                T("准备就绪。把 Excel 表格拖进来，或点击上方区域选择文件。"))

    # ---------------------------- 切换 ----------------------------
    def _switch_sheet(self, key):
        """换工作表：换文件清单、拖拽区文案、日志和两个专属按钮。

        转换中不允许切换：worker 手里攥着这一轮的文件清单，切走会让
        「第几份 / 共几份」和 dequeue 对不上。
        """
        if key not in (PDF_SHEET, XLS_SHEET) or key == self.sheet:
            return
        if getattr(self, "busy", False):
            self._say(T("正在转换，等这一轮跑完再切换。"), "warn")
            return

        # 日志用一个 Text 控件，切换时把内容存进缓存再换过来。
        # 不建两套 Text：card_log 的高度是 _fit_vertical 算好的，
        # 多一个控件就得重算，容易把主按钮挤出窗口。
        try:
            self.log.config(state="normal")
            self._log_cache[self.sheet] = self.log.get("1.0", "end-1c")
            self.log.delete("1.0", "end")
            self.log.insert("1.0", self._log_cache.get(key) or self._sheet_ready(key) + "\n")
            self.log.config(state="disabled")
        except Exception:
            pass

        self.sheet = key
        self.files = self.files_pdf if key == PDF_SHEET else self.files_xlsx
        self._fill_list()

        # 右侧预览跟着页签走：Excel 页没有 PDF 可看，右栏直接收起，
        # 把宽度还给表格那边的清单和日志；切回 PDF 页再展开。
        try:
            self._fit_preview()
            if key == PDF_SHEET:
                self._preview_src(self.files[0] if self.files else None)
            else:
                self._preview_locked = False
                self.lbl_foot.config(text="")
        except Exception:
            pass

        # 拖拽区文案跟着换，Draw 由 DropZone.draw() 自己按 mode 取
        if hasattr(self, "drop"):
            self.drop.mode = key
            try:
                self.drop.draw()
            except Exception:
                pass

        for k, btn in self.sheet_btns.items():
            btn.set_kind("primary" if k == key else "ghost")

        # 「转 Word」只在 PDF 页；「复核清单」只在 Excel 页；
        # 「打开输出文件夹」两页都在，状态由最近一次产出决定。
        if getattr(self, "btn_word", None) is not None:
            self.btn_word.pack_forget()
        if getattr(self, "btn_review", None) is not None:
            self.btn_review.pack_forget()
        pad = (self.theme.px(10), 0)
        if key == PDF_SHEET:
            if getattr(self, "btn_word", None) is not None:
                self.btn_word.pack(side="left", padx=pad)
        elif getattr(self, "btn_review", None) is not None:
            self.btn_review.pack(side="left", padx=pad)
        if getattr(self, "btn_open", None) is not None:
            self.btn_open.set_enabled(bool(self.last_out_dir))
        if getattr(self, "btn_review", None) is not None:
            self.btn_review.set_enabled(bool(self.last_report_csv))

        self.set_progress(0, 1)

    # ---------------------------- 打开产出 ----------------------------
    def _open_path(self, path):
        """用系统默认程序打开文件或文件夹。失败只给一句用户能懂的话。"""
        if not path or not os.path.exists(path):
            self._say(T("还没有生成译文，先转换一次。"), "warn")
            return
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            self._say(T("打不开这个位置：") + str(exc), "warn")

    def _open_output(self):
        """打开本轮译文所在的文件夹；没跑过就退回用户选的输出目录。"""
        self._open_path(self.last_out_dir or self.out_dir)

    def _open_review(self):
        """打开最近一份未翻译清单（CSV，双击会用 Excel 打开）。"""
        self._open_path(self.last_report_csv)

    # ---------------------------- 转换 ----------------------------
    def _sheet_direction(self):
        """把共用的源/目标语言下拉翻译成引擎认识的方向。

        源语言「自动识别」按目标语言反推：目标中文 → 英文译中文，目标英语 →
        中文译英语。这一条不能省：方向是两张表共用的，PDF 页默认「自动识别
        → 中文」，用户切到 Excel 页不会特意改设置，早期版本在这里直接返回，
        只在窗口底部日志写一行，按下「开始转换」看起来像完全没反应。

        目标语言是「自动」时按系统语言解析，和 PDF 页的口径一致。小语种仍
        明确不支持：判定器只认中英，硬猜会把整张表的文字判错。
        """
        src, dst = self.sel_src.get(), self.sel_dst.get()
        if dst == "auto":
            dst = i18n.auto_target()
        if src == "zh" and dst == "en":
            return guard.ZH2EN
        if src == "en" and dst == "zh":
            return guard.EN2ZH
        if src == "auto":
            if dst == "en":
                return guard.ZH2EN
            if dst == "zh":
                return guard.EN2ZH
        return None

    def _sheet_direction_note(self, direction):
        """自动识别是推断出来的，把推断结果明写给用户，不闷头跑。"""
        if direction is None or self.sel_src.get() != "auto":
            return ""
        return (T("自动识别按目标语言推断，本轮按中文→英文处理。")
                if direction == guard.ZH2EN else
                T("自动识别按目标语言推断，本轮按英文→中文处理。"))

    def _start_xlsx(self):
        """Excel 页的「开始转换」：校验方向，然后起后台线程。"""
        if self.busy:
            return
        if not self.files:
            msg = T("还没有文件。先拖一份 Excel 表格进来。")
            self._say(msg, "warn")
            _warn_user(T("还没有文件"), msg, getattr(self, "win", None))
            return
        direction = self._sheet_direction()
        if direction is None:
            msg = T("表格翻译目前只支持中文与英文互译，请在「翻译方向」里改选中文或英文。")
            self._say(msg, "warn")
            _warn_user(T("翻译方向不支持"), msg, getattr(self, "win", None))
            return

        # 语言下拉是 Tk 控件，只能在主线程读。把值快照传给 worker，
        # 后台线程不再碰界面控件（Tk 不是线程安全的）。
        src, dst = self.sel_src.get(), self.sel_dst.get()

        self.busy = True
        self.btn.set_enabled(False)
        self.btn.set_text(T("转换中，请稍候…"))
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")
        self._say(i18n.fmt("开始处理 {n} 个文件", n=len(self.files)) + "\n", "hi")
        note = self._sheet_direction_note(direction)
        if note:
            self._say(note, "dim")
        # 译文字体固定（中文宋体 / 英文 Arial，见 xcore/engine.py），不读配置、
        # 没有主线程快照这一层；只有语言下拉的值需要快照。
        threading.Thread(target=self._xlsx_worker,
                         args=(list(self.files), direction, src, dst),
                         daemon=True).start()

    def _xlsx_worker(self, batch, direction, src=None, dst=None):
        """后台逐份翻译。所有界面动作都走 msg_q 回主线程，Tk 不是线程安全的。

        src / dst 是主线程读好的快照；留空时回退读下拉，供离线测试直调。
        """
        total, ok = len(batch), 0
        last_dir, last_csv = "", ""
        try:
            # 方向、单位与主窗口共用同一个 Translator 实例：术语表、缓存、
            # 用量都挂在这一份上，不另建第二个，免得两处各记一笔账。
            # 刻意不传 doc_type：换文档类型会清空翻译缓存、重建术语库，
            # 翻一次表格就把 PDF 页攒的缓存抹掉，代价太大。
            # save=False：方向用户已选好并存过盘，这里只做热同步。
            self.translator.set_direction(
                src=src if src is not None else self.sel_src.get(),
                dst=dst if dst is not None else self.sel_dst.get(),
                units=UNIT_METRIC, save=False)
            for idx, path in enumerate(batch, 1):
                name = os.path.basename(path)
                self.msg_q.put(("log", ("── " + name, "accent")))
                stem = os.path.splitext(name)[0]
                prefix = "【英文】" if direction == guard.ZH2EN else "【中文】"
                # 用户选了输出目录就放那儿，否则沿用引擎默认的「源文件旁」。
                out = (os.path.join(self.out_dir, prefix + stem + ".xlsx")
                       if self.out_dir else None)
                report = (os.path.join(self.out_dir, "【未翻译清单】" + stem + ".csv")
                          if self.out_dir else None)
                rep = None
                allow = False
                try:
                    while True:
                        try:
                            rep = engine.translate_workbook(
                                path, out_path=out, report_path=report,
                                translator=self.translator, direction=direction,
                                allow_unverified=allow, fit_display=True,
                                # 固定译文字体只作用于表格译文格，PDF 图纸
                                # 译文和界面字体都不走这条路径。
                                font_zh=engine.DEFAULT_FONT_ZH,
                                font_en=engine.DEFAULT_FONT_EN)
                            break
                        except engine.RejectedFile as exc:
                            # 预检命中未验证部件：先问用户要不要继续，不静默丢东西。
                            if allow:
                                raise
                            self.msg_q.put(("log", (str(exc), "warn")))
                            yes = self._ask_main(
                                T("仍然处理"),
                                str(exc) + "\n\n" + T("原件不会被改动，是否仍然处理？"))
                            if not yes:
                                break
                            allow = True
                    if rep is None:
                        self.msg_q.put(("log", (T("已停止处理：") + name, "warn")))
                    else:
                        ok += 1
                        last_dir = os.path.dirname(rep.output)
                        last_csv = rep.report_csv
                        self.msg_q.put(("log", (
                            i18n.fmt("   翻译 {t} 格 · 按规则跳过 {s} 格 · 单位换算 {c} 格 · 统一写法 {y} 格",
                                     t=rep.translated, s=rep.skipped,
                                     c=rep.converted, y=rep.symbols), "dim")))
                        self.msg_q.put(("log", (T("   已生成：") + rep.output, "ok")))
                        for note in rep.notes:
                            self.msg_q.put(("log", ("   " + note, "dim")))
                        self.msg_q.put(("dequeue", path))
                except Exception:
                    self.msg_q.put(("log", (
                        T("这份文件处理失败，原件未改动：") + name + "\n"
                        + traceback.format_exc(limit=3), "err")))
                self.msg_q.put(("progress", (idx, total)))
        except Exception:
            # 批次在逐份处理之前就炸了（典型是方向同步失败）：必须把原因写回
            # 日志，否则按钮一闪就复位、日志空着，用户又一次看到「点了没反应」。
            self.msg_q.put(("log", (T("表格转换启动失败：") + "\n"
                                    + traceback.format_exc(limit=3), "err")))
        finally:
            self.msg_q.put(("strip", None))
            self.msg_q.put(("done", ("__xlsx__", ok, total, last_dir, last_csv)))

    def _finish_xlsx(self, ok, total, last_dir, last_csv):
        """Excel 页收尾：记录最近产出，放开两个按钮，给复核提醒。"""
        if last_dir:
            self.last_out_dir = last_dir
        if last_csv:
            self.last_report_csv = last_csv
        if getattr(self, "btn_open", None) is not None:
            self.btn_open.set_enabled(bool(self.last_out_dir))
        if getattr(self, "btn_review", None) is not None:
            self.btn_review.set_enabled(bool(self.last_report_csv))
        self._say("\n" + i18n.fmt("全部完成：{a} 份成功，共 {b} 份。", a=ok, b=total),
                  "ok" if ok == total else "warn")
        self._say(T("请逐处复核译文和单位换算后再使用：机器翻译和自动换算都可能出错，"
                    "直接拿去做报价、下单或加工可能造成损失。"), "alert")
