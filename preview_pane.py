"""
界面右侧的预览框：翻译前看原图，翻完后看成品。

几个决定，都是在实际用下来之后才定的：

**为什么默认「铺满宽度」而不是「整页可见」**
图纸是横着读的。整页塞进一个 400 像素宽的框，A3 图上 12pt 的字只剩 4 像素高，
连标题都认不出，用户会以为预览坏了。铺满宽度至少能看清说明文字，
要看全貌再点「整页」。

**为什么滚轮是滚动、Ctrl+滚轮才是缩放**
小框里最常见的是「往下看下一段说明」。滚轮一滚就缩放的话，用户想往下翻
却把图放大了，还得再缩回去 —— 这是 PDF 阅读器里最招人烦的一种交互。
缩放另有 −／＋ 两个按钮，需要的人找得到。

**为什么渲染要单独一条线程**
见 core/preview.py 开头。这里的职责只有一件：把「现在要看哪一页、多大倍率」
放进队列，把渲染好的图贴到画布上。渲染失败不弹窗，在预览区里写一行原因 ——
预览失败不该打断翻译流程，那是两件事。
"""

import os
import queue
import threading
import tkinter as tk

from PIL import ImageTk

from core import preview as preview_mod
from core import runlog
from ui_kit import CARD_BG, CARD_BG_ALT, TEXT, TEXT_DIM, TEXT_FAINT, WARN
from ui_kit import Card, RoundButton

# 图片四周留白。贴边会让白底的图纸看不出边界，像画布漏了一块
MARGIN = 6

# 渲染结果回到界面的轮询间隔。60ms 约等于 16 帧，用户翻页后感觉不到等待
POLL_MS = 60


class PreviewPane(Card):
    """右侧预览卡片。用 self.body 放内容。"""

    def __init__(self, master, theme, on_close=None, on_user_action=None):
        super().__init__(master, theme, radius=14, padding=8, shadow=12,
                         shadow_alpha=100)
        self._t = theme
        self._on_close = on_close
        # 用户手动操作（翻页、切原文/译文、缩放）时通知外部。
        # 外部靠它决定「译文出来了还要不要抢画面」—— 用户正在看某一页，
        # 成品一到就把画面换掉是很粗暴的。
        self._on_user_action = on_user_action
        self._alive = True
        # 提前绑好 after：Canvas 的 <Configure> 可能在构造函数里就触发，
        # 那时再去取 winfo_toplevel 有可能还没挂到窗口树上
        self.win_after = self.winfo_toplevel().after
        self.win_after_cancel = self.winfo_toplevel().after_cancel
        # 画布可用尺寸由主线程维护，渲染线程只读这两个数字
        self._cw, self._ch = (420, 520)

        # 两个文件的路径：src 原文、dst 成品。成品翻完才有
        self._paths = {"src": None, "dst": None}
        self._mode = "src"
        self._page = 0
        self._count = 0
        self._level = 1.0          # 缩放档位，1.0 = 铺满宽度
        self._fit_mode = "width"   # width / page
        self._photo = None         # 必须留引用，否则图被回收后画布变空白
        self._token = 0            # 只认最新一次请求的结果，旧的丢弃
        self._pending = False
        # 页面尺寸缓存（点，1/72 英寸），算倍率要用
        self._page_wh = (595.0, 842.0)

        self._build_toolbar()

        self._canvas = tk.Canvas(self.body, bg=CARD_BG_ALT, bd=0,
                                 highlightthickness=0, xscrollincrement=8,
                                 yscrollincrement=8)
        self._canvas.pack(fill="both", expand=True, pady=(self._t.px(4), 0))
        self._img_id = self._canvas.create_image(0, 0, anchor="nw")
        self._hint_id = self._canvas.create_text(
            0, 0, text="", anchor="center",
            fill=TEXT_FAINT, font=theme.font(theme.font_size - 1),
            justify="center", width=self._t.px(260))

        # 占位文案
        self._hint_text = "还没有可预览的文件\n\n把 PDF 拖进来，或从左边列表里选一份"

        self._canvas.bind("<Configure>", self._on_canvas_resize)
        self._canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self._canvas.bind("<B1-Motion>", self._on_drag_move)
        # Windows 上是 MouseWheel，Linux 上是 Button-4/5。两个都接，
        # 免得哪天在别的机器上跑，滚轮没反应
        self._canvas.bind("<MouseWheel>", self._on_wheel)
        self._canvas.bind("<Control-MouseWheel>", self._on_ctrl_wheel)
        self._canvas.bind("<Button-4>", lambda e: self._scroll(-3))
        self._canvas.bind("<Button-5>", lambda e: self._scroll(3))

        # 渲染线程：整个 pane 只有这一条，Document 也只由它碰
        self._req = queue.Queue()
        self._out = queue.Queue()
        self._renderer = preview_mod.PageRenderer()
        threading.Thread(target=self._render_loop, name="preview-render",
                         daemon=True).start()
        self._poll_job = self.win_after(POLL_MS, self._poll)

        self._show_hint()

    # ---------------------------------------------------------------- 工具栏
    def _build_toolbar(self):
        t = self._t
        bar = tk.Frame(self.body, bg=CARD_BG)
        bar.pack(fill="x")

        # 第一行：标题 + 收起
        top = tk.Frame(bar, bg=CARD_BG)
        top.pack(fill="x")
        tk.Label(top, text="预览", bg=CARD_BG, fg=TEXT,
                 font=t.font(t.font_size)).pack(side="left")
        self._lbl_name = tk.Label(top, text="", bg=CARD_BG, fg=TEXT_FAINT,
                                  font=t.font(t.font_size - 2), anchor="w")
        self._lbl_name.pack(side="left", padx=(t.px(8), 0), fill="x", expand=True)
        if self._on_close:
            RoundButton(top, t, "×", kind="ghost", width=26, height=22,
                        font_size=t.font_size - 2,
                        command=self._on_close).pack(side="right")

        # 第二行：翻页 + 原文/译文 + 缩放
        row = tk.Frame(bar, bg=CARD_BG)
        row.pack(fill="x", pady=(t.px(4), 0))

        self._btn_prev = RoundButton(row, t, "◀", kind="ghost", width=28,
                                     height=24, font_size=t.font_size - 2,
                                     command=lambda: self.goto(-1))
        self._btn_prev.pack(side="left")
        self._lbl_page = tk.Label(row, text="–/–", bg=CARD_BG, fg=TEXT_DIM,
                                  font=t.font(t.font_size - 2), width=6)
        self._lbl_page.pack(side="left", padx=t.px(2))
        self._btn_next = RoundButton(row, t, "▶", kind="ghost", width=28,
                                     height=24, font_size=t.font_size - 2,
                                     command=lambda: self.goto(1))
        self._btn_next.pack(side="left")

        # 原文 / 译文 切换。两个都用 ghost，当前那个改用 primary 是为了
        # 一眼看出现在看的是哪一份 —— 光靠颜色深浅区别，在深色界面上分不清。
        self._btn_src = RoundButton(row, t, "原文", kind="primary", width=52,
                                    height=24, font_size=t.font_size - 3,
                                    command=lambda: self.set_mode("src"))
        self._btn_src.pack(side="left", padx=(t.px(6), 0))
        self._btn_dst = RoundButton(row, t, "译文", kind="ghost", width=52,
                                    height=24, font_size=t.font_size - 3,
                                    command=lambda: self.set_mode("dst"))
        self._btn_dst.pack(side="left", padx=(t.px(2), 0))

        # 缩放。放最右，和翻阅动作分开
        RoundButton(row, t, "整页", kind="ghost", width=40, height=24,
                    font_size=t.font_size - 3,
                    command=self.fit_page).pack(side="right")
        self._btn_plus = RoundButton(row, t, "＋", kind="ghost", width=26,
                                     height=24, font_size=t.font_size - 2,
                                     command=lambda: self.zoom(1))
        self._btn_plus.pack(side="right", padx=(t.px(2), 0))
        self._lbl_zoom = tk.Label(row, text="100%", bg=CARD_BG, fg=TEXT_DIM,
                                  font=t.font(t.font_size - 3), width=5)
        self._lbl_zoom.pack(side="right")
        self._btn_minus = RoundButton(row, t, "－", kind="ghost", width=26,
                                      height=24, font_size=t.font_size - 2,
                                      command=lambda: self.zoom(-1))
        self._btn_minus.pack(side="right", padx=(0, t.px(2)))

        self._btn_dst.set_enabled(False)
        self._btn_prev.set_enabled(False)
        self._btn_next.set_enabled(False)

    # ---------------------------------------------------------------- 对外
    def set_source(self, path):
        """载入原文。传 None 表示清空。"""
        self._paths["src"] = path
        # 换了源文件，上一份的成品就不该还挂在预览上了
        self._paths["dst"] = None
        self._btn_dst.set_enabled(False)
        if self._mode == "dst":
            self._mode = "src"
        if not path:
            self._count = 0
            self._page = 0
            self._show_hint()
            return
        self._open(self._paths["src"], reset_page=True)

    def set_output(self, path, activate=True):
        """
        载入成品。activate=False 只登记、不切画面。

        为什么要这个开关：成品出炉时用户可能正在预览里翻原件看细节，
        替他换掉画面等于把书抽走。但「不换画面」不等于「不载入」——
        早先直接不载入，结果「译文」按钮一直是灰的、点了没反应，
        底部还写着「译文已生成」，等于告诉用户有东西却打不开。
        """
        self._paths["dst"] = path
        self._btn_dst.set_enabled(bool(path))
        if not path:
            return
        if not activate:
            # 只让「译文」可点。用户点了才走 set_mode("dst") 载入并停在同一页
            return
        self._mode = "dst"
        self._sync_mode_buttons()
        self._open(path, reset_page=True)

    def clear(self):
        self._paths = {"src": None, "dst": None}
        self._mode = "src"
        self._count = 0
        self._page = 0
        self._lbl_name.config(text="")
        self._lbl_page.config(text="–/–")
        self._btn_dst.set_enabled(False)
        self._btn_prev.set_enabled(False)
        self._btn_next.set_enabled(False)
        self._show_hint()

    def _notify_user(self):
        """告诉外部「用户在手动操作预览」。回调异常不能影响预览本身。"""
        cb = self._on_user_action
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    def set_mode(self, mode):
        if mode not in ("src", "dst"):
            return
        if mode == "dst" and not self._paths.get("dst"):
            return
        if mode == self._mode and self._count:
            return
        self._mode = mode
        self._sync_mode_buttons()
        self._notify_user()
        p = self._paths.get(mode)
        if p:
            self._open(p, reset_page=False)
        else:
            self._show_hint()

    def _sync_mode_buttons(self):
        self._btn_src.set_kind("primary" if self._mode == "src" else "ghost")
        self._btn_dst.set_kind("primary" if self._mode == "dst" else "ghost")

    def goto(self, delta):
        if not self._count:
            return
        p = self._page + delta
        if 0 <= p < self._count:
            self._page = p
            self._notify_user()
            self._request()

    def zoom(self, step):
        """
        放大/缩小一档。

        档位是**相对「铺满宽度」**的倍数，不是相对 PDF 原始尺寸 ——
        面板宽度会随窗口变，用绝对比例的话，用户拉大窗口后
        「150%」看起来反而变小了，没法理解。
        """
        levels = preview_mod.ZOOM_STEPS
        try:
            i = min(range(len(levels)),
                    key=lambda k: abs(levels[k] - self._level))
        except Exception:
            i = 0
        i = max(0, min(len(levels) - 1, i + step))
        self._level = levels[i]
        self._fit_mode = "custom"
        self._notify_user()
        self._request()

    def fit_page(self):
        """整页可见。宽高都要满足，取小的那个倍率。"""
        self._fit_mode = "page"
        self._level = 1.0
        self._notify_user()
        self._request()

    def _zoom_label(self):
        """
        缩放标签。别直接印百分比 —— 「100%」在铺满宽度时是指相对宽度，
        用户会当成 PDF 原始尺寸（实际只有 84%），看到模糊就以为程序坏了。
        改成说清楚是「适宽」还是「×1.5」。
        """
        if self._fit_mode == "page":
            return "整页"
        if self._fit_mode == "custom":
            return "×%.1f" % self._level
        return "适宽"

    def apply_theme(self, theme):
        """
        换配色。整个界面会重建，这个实例随之销毁 ——
        留着这个方法是为了将来能把预览区做成独立不重建的部件。
        """
        self._t = theme

    # ---------------------------------------------------------------- 打开
    def _open(self, path, reset_page=False):
        name = os.path.basename(path)
        if len(name) > 26:
            name = name[:12] + "…" + name[-11:]
        self._lbl_name.config(text=name)
        if reset_page:
            self._page = 0
        self._token += 1
        self._pending = True
        self._req.put(("open", self._token, path, self._page, self._level,
                       self._fit_mode))
        self._set_hint("正在载入…")

    def _request(self):
        p = self._paths.get(self._mode)
        if not p:
            return
        self._token += 1
        self._pending = True
        self._req.put(("page", self._token, p, self._page, self._level,
                       self._fit_mode))

    # ---------------------------------------------------------------- 渲染线程
    def _render_loop(self):
        """
        唯一的渲染线程。收到的每个请求都带着 token，只把结果原样送回去 ——
        是不是最新一次，由界面那边判。
        """
        cur_path = None
        while True:
            try:
                item = self._req.get()
            except Exception:
                return
            if item is None:           # 退出哨兵
                try:
                    self._renderer.close()
                except Exception:
                    pass
                return
            kind, token, path, page, level, fit = item
            try:
                if path != cur_path:
                    self._renderer.open(path)
                    cur_path = path
                # 页数随结果一起送回去，绝不在这里写 self._count：
                # 那是主线程的状态。早年写过一次，结果主线程一看到 _count 有值
                # 就以为图已经好了，其实渲染线程才刚读完页数 —— 界面上一片空白，
                # 而检查脚本却报「成功」。
                count = self._renderer.page_count
                pw, ph = self._renderer.page_size(page)
                # 倍率在渲染线程里算：要用画布尺寸，而画布尺寸只能从界面问。
                # 这里用一个近似值 —— 界面会把真实画布宽随请求一起传过来，
                # 见 _canvas_metrics
                cw, ch = self._canvas_metrics()
                zoom = _fit_zoom(pw, ph, cw, ch, level, fit)
                img = self._renderer.render(page, zoom)
                self._out.put(("ok", token, img, page, count, pw, ph))
            except preview_mod.PreviewError as exc:
                self._out.put(("err", token, str(exc), page, 0, 0, 0))
            except Exception as exc:
                self._out.put(("err", token, "预览失败：%s" % exc, page, 0, 0, 0))

    def _canvas_metrics(self):
        """
        画布可用宽高（像素）。

        必须回主线程问 Tk：`winfo_width` 不是线程安全的，在工作线程里调
        结果是不可靠的（有时返回 1，有时直接抛异常）。所以这里用主线程
        每帧维护的两个数字，读的是普通 Python 属性。
        """
        return (getattr(self, "_cw", 400), getattr(self, "_ch", 500))

    # ---------------------------------------------------------------- 主线程轮询
    def _poll(self):
        if not self._alive:
            return
        try:
            while True:
                kind, token, payload, page, count, pw, ph = self._out.get_nowait()
                # 只认最新一次请求的结果。用户连点三下「下一页」时，
                # 前两次的图会依次回来，全贴上去就是闪三下
                if token != self._token:
                    continue
                self._pending = False
                if kind == "err":
                    self._count = 0
                    self._show_hint(payload)
                    continue
                self._display(payload, page, count, pw, ph)
        except queue.Empty:
            pass
        except Exception:
            # 显示环节出错不能让轮询断掉：断掉之后预览就永远停在最后一帧，
            # 用户以为是自己操作没生效，反复点。记下来，继续跑。
            if runlog:
                runlog.exception("预览显示异常")
        try:
            self._poll_job = self.win_after(POLL_MS, self._poll)
        except Exception:
            pass

    def _display(self, img, page, count, pw, ph):
        self._count = count
        self._page = page
        self._page_wh = (pw, ph)
        try:
            photo = ImageTk.PhotoImage(img)
        except Exception as exc:
            # 这个失败以前是静默的（界面只显示一句「无法显示」），
            # 排查时完全不知道原因 —— PhotoImage 失败的形态有很多种：
            # 没有默认 root、PIL 的 Tk 支持没装、图像模式不被接受。
            if runlog:
                runlog.exception("预览图转 Tk 图像失败（%sx%s %s）",
                                 img.size[0], img.size[1], img.mode)
            self._show_hint("预览图无法显示：%s" % exc)
            return
        self._photo = photo
        self._cancel_hint()
        self._canvas.coords(self._img_id, MARGIN, MARGIN)
        self._canvas.itemconfig(self._img_id, image=photo)
        w, h = img.size
        self._canvas.config(scrollregion=(0, 0, w + MARGIN * 2, h + MARGIN * 2))
        # 翻页后回到顶部：新的一页从中间开始看是很怪的
        self._canvas.yview_moveto(0)
        self._lbl_page.config(text="%d/%d" % (page + 1, count))
        self._btn_prev.set_enabled(page > 0)
        self._btn_next.set_enabled(page < count - 1)
        self._lbl_zoom.config(text=self._zoom_label())

    # ---------------------------------------------------------------- 提示
    def _show_hint(self, text=None):
        """画布中央的提示文案。没有图可显示时占住那块地方，免得一片空白。"""
        self._cancel_hint()
        msg = text or self._hint_text
        self._canvas.config(scrollregion=(0, 0, 0, 0))
        self._canvas.delete(self._hint_id)
        self._hint_id = self._canvas.create_text(
            self._t.px(150), self._t.px(120), text=msg, anchor="center",
            fill=TEXT_FAINT if not text else WARN,
            font=self._t.font(self._t.font_size - 1),
            justify="center", width=self._t.px(260))
        self._canvas.itemconfig(self._img_id, image="")
        self._photo = None

    def _set_hint(self, text):
        self._show_hint(text)

    def _cancel_hint(self):
        try:
            self._canvas.delete(self._hint_id)
        except Exception:
            pass

    # ---------------------------------------------------------------- 交互
    def _on_canvas_resize(self, event):
        """
        画布尺寸变了：记下来给渲染线程用，并按新宽度重渲一次图。

        重渲是必要的，不是优化：铺满宽度是按画布宽算倍率的，画布一变，
        已经渲染好的那张图就不对了（窗口拉宽后图变小、右边留一片空白）。
        220ms 防抖 —— 拖动窗口边框时每像素都会触发一次 Configure，
        不防抖就是在拖拽过程中不停地起渲染。
        """
        self._cw = max(80, event.width - MARGIN * 2)
        self._ch = max(80, event.height - MARGIN * 2)
        try:
            self._canvas.coords(self._hint_id, event.width / 2, event.height / 2)
        except Exception:
            pass
        if not self._paths.get(self._mode):
            return
        job = getattr(self, "_resize_job", None)
        if job:
            try:
                self.win_after_cancel(job)
            except Exception:
                pass
        self._resize_job = self.win_after(220, self._request)

    def _on_drag_start(self, event):
        self._canvas.scan_mark(event.x, event.y)
        self._canvas.config(cursor="fleur")

    def _on_drag_move(self, event):
        self._canvas.scan_dragto(event.x, event.y, gain=1)

    def _on_wheel(self, event):
        # 只有一句「滚轮滚动」：Tk 的 Windows delta 是 120 的整数倍
        self._scroll(-1 if event.delta > 0 else 1)

    def _on_ctrl_wheel(self, event):
        self.zoom(1 if event.delta > 0 else -1)
        return "break"       # 吃掉事件，别让它再触发一次普通滚动

    def _scroll(self, units):
        self._canvas.yview_scroll(units, "units")

    # ---------------------------------------------------------------- 销毁
    def destroy(self):
        self._alive = False
        try:
            self.win_after_cancel(self._poll_job)
        except Exception:
            pass
        try:
            self._req.put(None)
        except Exception:
            pass
        try:
            super().destroy()
        except Exception:
            pass


def _fit_zoom(pw, ph, cw, ch, level, fit_mode):
    """
    算出这次渲染该用多大倍率。

    fit_mode 是整页时，取宽高两个方向的较小倍率 —— 否则横向刚好铺满、
    纵向被截掉一半，用户看到的是半张图。

    基准倍率交给 core.preview.fit_zoom 算，这里只负责乘上用户的放大档位。
    两处各写一遍的后果是「后端算出来 0.5、界面按 0.6 渲染」这种错位，
    界面上不报错，只是图看着有点糊。
    """
    if pw <= 0 or ph <= 0:
        return 1.0
    by_w, by_page = preview_mod.fit_zoom(pw, ph, cw, ch)
    if fit_mode == "page":
        return max(0.05, by_page)
    return max(0.05, by_w * max(0.1, level))
