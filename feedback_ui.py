"""
「报告问题」对话框：点一下，把这次的材料收齐并直接发出去。

设计上只有一条原则 —— **不给用户增加负担**。

原来的界面要求用户：写一段「哪里不对」、勾选带不带图纸、再自己找文件
用微信发过来。结果是多数人懒得报，反馈量低到没法指导下一版改什么。
现在的流程是：点「发送报告」→ 后台打包 → 自动发到内置的开发者邮箱。
全程只有一次点击，描述可以不写（日志能说明大部分问题）。

隐私上有两条不动的底线：

**第一，图纸默认不带。** 图纸里有尺寸、结构、客户名，替用户做外发决定
    是不可接受的。要带必须去设置里显式打开，且界面上写明后果。

**第二，发出去之前必须打码。** API 密钥、token 都在 core/runlog.scrub 和
    feedback._scrub_obj 里处理，别绕过它们自己拼内容。

发送通道（邮件 / 上传地址）和收件人由 core/feedback.deliver 决定，
这个文件只管界面和线程调度，不判断能不能发。
"""

import os
import queue
import threading
import tkinter as tk

from core import feedback, runlog
from ui_kit import CARD_BG, GLASS_TINT, TEXT, TEXT_DIM, TEXT_FAINT
from ui_kit import RoundButton, apply_round_region

# 打包结果轮询间隔。打包通常 1 秒内完成，80ms 的粒度用户感觉不到延迟
POLL_MS = 80


class FeedbackDialog:
    """独立窗口，模态。app 传进来时提供当前任务的源文件/成品清单。"""

    def __init__(self, app, src_files=None, out_files=None, stats=None):
        self.app = app
        self.theme = app.theme
        self.src_files = list(src_files or ())
        self.out_files = list(out_files or ())
        self.stats = dict(stats or {})
        self.zip_path = None
        self._busy = False
        # 打包/投递的结果都从这里回主线程，工作线程一律不碰 Tk
        self._q = queue.Queue()

        t = self.theme
        self.win = tk.Toplevel(app.win)
        self.win.title("报告问题")
        self.win.overrideredirect(True)
        self.win.configure(bg=GLASS_TINT)
        w = t.px(560)
        h = t.px(248)
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        self.win.geometry("%dx%d+%d+%d" % (w, h, (sw - w) // 2,
                                          max(0, (sh - h) // 3)))
        self.win.update_idletasks()
        try:
            apply_round_region(self.win.winfo_id(), w, h, t.px(14))
        except Exception:
            pass

        self._build()
        self.win.bind("<Escape>", lambda e: self._close())
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.attributes("-topmost", True)
            self.win.after(400, lambda: self.win.attributes("-topmost", False))
            self.win.focus_force()
            self.win.grab_set()
        except Exception:
            pass

    # ---------------------------------------------------------------- 界面
    def _build(self):
        t = self.theme
        body = tk.Frame(self.win, bg=CARD_BG)
        body.pack(fill="both", expand=True, padx=t.px(14), pady=t.px(14))

        # 标题行：左侧标题，右侧关闭
        head = tk.Frame(body, bg=CARD_BG)
        head.pack(fill="x")
        tk.Label(head, text="报告问题", bg=CARD_BG, fg=TEXT,
                 font=t.font(t.font_size + 2, bold=True)).pack(side="left")
        RoundButton(head, t, "×", kind="ghost", width=28, height=24,
                    font_size=t.font_size,
                    command=self._close).pack(side="right")

        # 一句话说清「点下去会发生什么」，不再让用户填表
        to = ""
        try:
            to = feedback.recipient(self.app.cfg)
        except Exception:
            pass
        tip = ("点下方按钮，程序会把本次运行日志和参数打包，直接发给我们排查。"
               "包里不含图纸 —— 尺寸、结构、客户名都不会出去。")
        if not to:
            tip = ("点下方按钮，程序会把本次运行日志和参数打包。"
                   "这台机器还没配置发信通道，包会存在本机，可点「打开文件夹」取走。")
        tk.Label(body, text=tip, bg=CARD_BG, fg=TEXT_DIM, justify="left",
                 wraplength=t.px(500),
                 font=t.font(t.font_size - 1)).pack(fill="x", pady=(t.px(10), 0))

        # 把「发什么 / 不发什么」摆出来。用户对「自动往外发东西」天然警惕，
        # 与其让他猜，不如一行写清；这两句也是出事时最容易解释的证据。
        tk.Label(body,
                 text="包含：运行日志 · 系统信息 · 本次参数（密钥已打码）\n"
                      "不含：图纸、成品文件、截图",
                 bg=CARD_BG, fg=TEXT_FAINT, justify="left", anchor="w",
                 wraplength=t.px(500),
                 font=t.font(t.font_size - 2)).pack(fill="x", pady=(t.px(8), 0))

        # 结果提示行。成功/失败都只在这里出一句话，不弹二次窗口
        self.lbl_result = tk.Label(body, text="", bg=CARD_BG, fg=TEXT_DIM,
                                   font=t.font(t.font_size - 1),
                                   justify="left", wraplength=t.px(500),
                                   anchor="w")
        self.lbl_result.pack(fill="x", pady=(t.px(14), 0))

        # 底部按钮
        bar = tk.Frame(body, bg=CARD_BG)
        bar.pack(fill="x", side="bottom", pady=(t.px(12), 0))
        self.btn_go = RoundButton(bar, t, "发送报告", kind="primary",
                                  height=38, width=140,
                                  command=self._send)
        self.btn_go.pack(side="right")
        RoundButton(bar, t, "取消", kind="ghost", height=38, width=90,
                    command=self._close).pack(side="right", padx=(0, t.px(8)))
        self.btn_open = RoundButton(bar, t, "打开文件夹", kind="ghost",
                                    height=38, width=124,
                                    command=self._open_folder)
        self.btn_open.pack(side="left")
        self.btn_open.set_enabled(False)
        # 结果轮询：主线程唯一的地方，工作线程只往队列里放
        try:
            self._poll_job = self.win.after(POLL_MS, self._poll)
        except Exception:
            self._poll_job = None

    # ---------------------------------------------------------------- 动作
    def _send(self):
        if self._busy:
            return
        self._busy = True
        self.btn_go.set_enabled(False)
        self.btn_go.set_text("正在发送…")
        self.lbl_result.config(text="正在打包并对日志脱敏…", fg=TEXT_DIM)

        # ---- 所有 Tk 状态必须在这里读掉，不能带进工作线程 ----
        # BooleanVar.get() 会问 Tcl 解释器；从工作线程问 Tcl，Python 3.12+
        # 直接抛 "main thread is not in main loop"。Tk 的单线程约束没有例外。
        extra = dict(self.stats)
        try:
            st = self.app.translator.stats
            extra.setdefault("翻译通道", {
                "本地术语库": st.get("dict", 0),
                "AI 模型": st.get("llm", 0),
                "免费机翻": st.get("online", 0),
                "缓存命中": st.get("cache", 0),
                "保留原文": st.get("failed", 0),
            })
            extra.setdefault("方向", "%s → %s" % (self.app.sel_src.get(),
                                                  self.app.sel_dst.get()))
            extra.setdefault("模型", getattr(self.app.translator.llm, "model", ""))
        except Exception:
            pass
        cfg = None
        try:
            cfg = dict(self.app.cfg)
        except Exception:
            pass

        # 打包 + 发信都要读几十兆日志、可能压缩文件，放后台线程做。
        # 结果只走队列回主线程 —— 线程里碰任何 Tk 对象（包括 after）都不安全。
        def run():
            try:
                zp, summary = feedback.build(
                    desc="", src_files=self.src_files,
                    out_files=self.out_files,
                    # 图纸默认不带：用户点「报告问题」不等于同意把图纸外发
                    include_source=bool(self.app.fb_include_docs()),
                    include_output=False,
                    extra=extra)
            except Exception as exc:
                runlog.exception("生成诊断包失败")
                self._q.put(("fail", exc, None))
                return
            try:
                ok, note, channel = feedback.deliver(zp, cfg)
            except Exception as exc:
                runlog.exception("投递诊断包失败")
                ok, note, channel = False, str(exc), "none"
            self._q.put(("done", (zp, summary, ok, note, channel), None))

        threading.Thread(target=run, name="feedback-send", daemon=True).start()

    def _poll(self):
        """主线程轮询打包结果。"""
        try:
            if not self.win.winfo_exists():
                return
        except Exception:
            return
        try:
            while True:
                kind, a, _b = self._q.get_nowait()
                if kind == "done":
                    self._done(*a)
                else:
                    self._fail(a)
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            self._poll_job = self.win.after(POLL_MS, self._poll)
        except Exception:
            pass

    def _done(self, zip_path, summary, ok, note, channel):
        self._busy = False
        self.zip_path = zip_path
        self.btn_go.set_enabled(True)
        self.btn_go.set_text("再发一次")
        self.btn_open.set_enabled(True)
        # 路径放进剪贴板：发不出去时用户还要用微信传，能粘贴比手打强
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(zip_path)
        except Exception:
            pass
        if ok:
            self.lbl_result.config(
                text="已发送，谢谢。\n（日志已脱敏，不含图纸；路径也已复制到剪贴板）",
                fg=TEXT)
        else:
            self.lbl_result.config(
                text="没能自动发出去：%s\n包已保存在本机，路径已复制到剪贴板；"
                     "也可以点「打开文件夹」取走。" % note,
                fg=self.theme.warn)

    def _fail(self, exc):
        self._busy = False
        self.btn_go.set_enabled(True)
        self.btn_go.set_text("重试")
        self.lbl_result.config(
            text="打包失败：%s\n可以点「打开文件夹」看看 logs 里有没有线索。"
                 % exc, fg=self.theme.err)

    def _open_folder(self):
        if not self.zip_path:
            return
        try:
            # /select 让资源管理器打开并选中这个文件，而不是只打开文件夹
            os.system('explorer /select,"%s"' % self.zip_path.replace("/", "\\"))
        except Exception:
            try:
                os.startfile(os.path.dirname(self.zip_path))
            except Exception:
                pass

    def _close(self):
        try:
            if self._poll_job:
                self.win.after_cancel(self._poll_job)
        except Exception:
            pass
        self._poll_job = None
        try:
            self.win.grab_release()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
