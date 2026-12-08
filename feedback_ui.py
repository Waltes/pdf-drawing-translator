"""
「报告问题」对话框：用户觉得这次翻译不对时，点一下把材料收齐。

设计上有两条底线：

**第一，不能让用户裸奔。** 他并不知道该给我们什么。所以这里替他把该收的
都列出来（日志、配置、未译清单），并且默认勾好 —— 让「什么都不懂」的人
点两下也能交出一份能查的材料。

**第二，不能替用户做外发决定。** 图纸里有尺寸、结构、客户名。
「附带图纸」默认不勾，勾选框旁边直接写明后果。悄悄替用户把商业文件
发出去，是比译错十处更严重的事故。

问题描述框不做校验：用户写不写都能出包。硬要填字只会让人放弃反馈，
而一条「就是不对」也比什么都没有强 —— 日志能说明大部分问题。
"""

import os
import queue
import threading
import tkinter as tk

from core import feedback, runlog
from ui_kit import CARD_BG, CARD_BG_ALT, GLASS_TINT, TEXT, TEXT_DIM, TEXT_FAINT
from ui_kit import RoundButton, apply_round_region

# 描述框的高度（行数）。够写三四句话，又不至于把窗口撑到屏幕外
DESC_ROWS = 5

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
        # 打包/上传的结果都从这里回主线程，工作线程一律不碰 Tk
        self._q = queue.Queue()

        t = self.theme
        self.win = tk.Toplevel(app.win)
        self.win.title("报告问题")
        self.win.overrideredirect(True)
        self.win.configure(bg=GLASS_TINT)
        w = t.px(560)
        h = t.px(470)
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
        tk.Label(head, text="报告翻译问题", bg=CARD_BG, fg=TEXT,
                 font=t.font(t.font_size + 2, bold=True)).pack(side="left")
        RoundButton(head, t, "×", kind="ghost", width=28, height=24,
                    font_size=t.font_size,
                    command=self._close).pack(side="right")

        tk.Label(body,
                 text="把你这次遇到的翻译问题告诉我们。点下面的按钮，"
                      "程序会把运行日志和本次参数打包，你直接把生成的压缩包"
                      "发过来就行 —— 不用自己去翻目录、找文件。",
                 bg=CARD_BG, fg=TEXT_DIM, justify="left", wraplength=t.px(500),
                 font=t.font(t.font_size - 1)).pack(fill="x", pady=(t.px(8), 0))

        # 描述框
        tk.Label(body, text="这次是哪里不对？（可不填）", bg=CARD_BG,
                 fg=TEXT_DIM, font=t.font(t.font_size - 1),
                 anchor="w").pack(fill="x", pady=(t.px(12), t.px(4)))
        wrap = tk.Frame(body, bg=CARD_BG_ALT)
        wrap.pack(fill="x")
        self.desc = tk.Text(wrap, height=DESC_ROWS, bg=CARD_BG_ALT, fg=TEXT,
                            bd=0, relief="flat", highlightthickness=0,
                            wrap="word", font=t.font(t.font_size - 1),
                            padx=t.px(6), pady=t.px(6), insertbackground=TEXT)
        self.desc.pack(fill="x")

        # 勾选项
        opt = tk.Frame(body, bg=CARD_BG)
        opt.pack(fill="x", pady=(t.px(12), 0))

        # 日志必带。做成勾上且灰掉：用户会问「那我不勾呢」——
        # 不勾就没东西可查，这个功能本身也就没有意义了。
        self.v_log = tk.BooleanVar(value=True)
        cb = self._check(opt, "附带运行日志和本次参数（必需）", self.v_log)
        cb.config(state="disabled")
        tk.Label(opt, text="   日志里没有你的密钥 —— 发出去前会自动打码。",
                 bg=CARD_BG, fg=TEXT_FAINT, font=t.font(t.font_size - 2),
                 anchor="w").pack(fill="x", padx=t.px(20))

        self.v_src = tk.BooleanVar(value=False)
        self._check(opt, "附带本次翻译的原始图纸（%d 份）" % len(self.src_files),
                    self.v_src)
        tk.Label(opt,
                 text="   注意：图纸里有尺寸、结构，可能还有客户名称。"
                      "确认可以外发再勾。",
                 bg=CARD_BG, fg=t.warn,
                 font=t.font(t.font_size - 2), justify="left",
                 wraplength=t.px(500), anchor="w").pack(fill="x", padx=t.px(20))
        if not self.src_files:
            self.v_src.set(False)

        self.v_out = tk.BooleanVar(value=False)
        self._check(opt, "附带本次翻译成品（%d 份）" % len(self.out_files),
                    self.v_out)
        if not self.out_files:
            self.v_out.set(False)

        # 结果提示行
        self.lbl_result = tk.Label(body, text="", bg=CARD_BG, fg=TEXT_DIM,
                                   font=t.font(t.font_size - 2),
                                   justify="left", wraplength=t.px(500),
                                   anchor="w")
        self.lbl_result.pack(fill="x", pady=(t.px(10), 0))

        # 底部按钮
        bar = tk.Frame(body, bg=CARD_BG)
        bar.pack(fill="x", side="bottom", pady=(t.px(12), 0))
        self.btn_go = RoundButton(bar, t, "生成报告包", kind="primary",
                                  height=38, width=140,
                                  command=self._generate)
        self.btn_go.pack(side="right")
        RoundButton(bar, t, "取消", kind="ghost", height=38, width=90,
                    command=self._close).pack(side="right", padx=(0, t.px(8)))
        self.btn_open = RoundButton(bar, t, "打开所在文件夹", kind="ghost",
                                    height=38, width=140,
                                    command=self._open_folder)
        self.btn_open.pack(side="left")
        self.btn_open.set_enabled(False)
        # 结果轮询：主线程唯一的地方，工作线程只往队列里放
        try:
            self._poll_job = self.win.after(POLL_MS, self._poll)
        except Exception:
            self._poll_job = None

    def _check(self, parent, text, var):
        """勾选框。原生 Checkbutton 在深色底上会带一圈系统灰，只能手动压掉。"""
        t = self.theme
        cb = tk.Checkbutton(parent, text=text, variable=var, bg=CARD_BG,
                            fg=TEXT, activebackground=CARD_BG,
                            activeforeground=TEXT, selectcolor=CARD_BG_ALT,
                            bd=0, highlightthickness=0, anchor="w",
                            font=t.font(t.font_size - 1), cursor="hand2")
        cb.pack(fill="x", pady=(t.px(6), 0))
        return cb

    # ---------------------------------------------------------------- 动作
    def _generate(self):
        if self._busy:
            return
        self._busy = True
        self.btn_go.set_enabled(False)
        self.btn_go.set_text("正在打包…")
        self.lbl_result.config(text="", fg=TEXT_DIM)

        # ---- 所有 Tk 状态必须在这里读掉，不能带进工作线程 ----
        #
        # 这条踩过：原来在 run() 里直接 self.v_src.get()，而 BooleanVar.get()
        # 会去问 Tcl 解释器。从工作线程问 Tcl，Python 3.12+ 直接抛
        # "main thread is not in main loop" —— 打好的包一个都出不来，
        # 界面上只留一句空白。Tk 的单线程约束没有例外，变量也一样。
        desc = ""
        try:
            desc = self.desc.get("1.0", "end-1c").strip()
        except Exception:
            pass
        want_src = bool(self.v_src.get())
        want_out = bool(self.v_out.get())

        # 凑 report.json 里的「本次统计」。这些数字是最直接的线索：
        # 「84/86 条已译」和「0/86」是两个完全不同的问题。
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

        # 打包本身要读几十兆日志、可能压缩 PDF，放后台线程做，
        # 否则点下去窗口会僵住一两秒，用户会以为点坏了又点一次。
        # 结果只走队列回主线程 —— 线程里碰任何 Tk 对象（包括 after）都不安全。
        def run():
            try:
                zp, summary = feedback.build(
                    desc=desc,
                    src_files=self.src_files, out_files=self.out_files,
                    include_source=want_src,
                    include_output=want_out,
                    extra=extra)
                self._q.put(("ok", zp, summary))
            except Exception as exc:
                runlog.exception("生成诊断包失败")
                self._q.put(("fail", exc, None))

        threading.Thread(target=run, name="feedback-build", daemon=True).start()

    def _poll(self):
        """主线程轮询打包结果。"""
        try:
            if not self.win.winfo_exists():
                return
        except Exception:
            return
        try:
            while True:
                kind, a, b = self._q.get_nowait()
                if kind == "ok":
                    self._done(a, b)
                elif kind == "upload":
                    ok, note = a, b
                    self.lbl_result.config(
                        text="%s\n上传结果：%s" % (getattr(self, "_upload_msg", ""),
                                                note),
                        fg=TEXT if ok else self.theme.warn)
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

    def _done(self, zip_path, summary):
        self._busy = False
        self.zip_path = zip_path
        self.btn_go.set_enabled(True)
        self.btn_go.set_text("重新生成")
        self.btn_open.set_enabled(True)
        size_kb = (summary.get("zip_size") or 0) / 1024.0
        # 路径直接复制到剪贴板：多数人是用微信发文件，能粘贴路径比手打强得多
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(zip_path)
        except Exception:
            pass
        msg = ("已生成：%s\n（%.0f KB）\n路径已复制到剪贴板。"
               "把它发给我就行 —— 压缩包别解压、别改名。"
               % (zip_path, size_kb))
        # 配置了上传地址就直接传，不配置就交给用户手动发
        url = ""
        try:
            url = (self.app.cfg.get("feedback") or {}).get("upload_url") or ""
        except Exception:
            pass
        if url:
            msg += "\n正在上传到 %s …" % url
            self.lbl_result.config(text=msg, fg=TEXT_DIM)
            self._upload_msg = msg.split("\n正在上传")[0]

            def up():
                ok, note = feedback.upload(zip_path, url)
                self._q.put(("upload", ok, note))

            threading.Thread(target=up, name="feedback-upload",
                             daemon=True).start()
        else:
            self.lbl_result.config(text=msg, fg=TEXT)

    def _fail(self, exc):
        self._busy = False
        self.btn_go.set_enabled(True)
        self.btn_go.set_text("重新生成")
        self.lbl_result.config(
            text="打包失败：%s\n%s" % (exc, "可以把上面这行连同截图一起发过来。"),
            fg=self.theme.err)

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
