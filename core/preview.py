"""
PDF 页面渲染：把某一页画成图片交给界面右边的预览框。

为什么单独一层，而不是直接把 pymupdf 调用塞进界面：

1. **渲染是慢的，界面不能等。** 一份 A3 图纸按屏幕宽度渲染要几十到几百毫秒，
   复杂图纸（上千条矢量路径 + 位图）更久。在 Tk 主线程里直接调，翻页时
   整个窗口会僵一下 —— 用户连续点下一页，点三次卡三次。

2. **Document 不是线程安全的。** 界面会并发要图（翻页、缩放、换文件几乎总是
   叠在一起发生）。多个线程共用一个 Document 会出现画到一半的图、
   或者直接 segfault —— 这类崩溃在客户那里表现为「预览时闪退」，
   而堆栈什么都看不出来。所以所有渲染都在同一条线程里排队。

3. **渲染精度要能控制。** 预览面板窄的时候按 1:1 渲染就够（省内存、快）；
   用户放大看细节时要按新倍率重渲，而不是把小图拉伸（拉伸出来是糊的，
   图纸上的小字根本认不出）。

内存按「一次只留几张」控制：A3 图纸 200% 渲染一张约 36 MB，
留十张就是 300 MB，客户机器直接吃满。这里只留最近 3 张。
"""

import collections
import io
import os
import threading

import pymupdf

# 渲染缓存保留几张。翻回上一页时能立刻出图，再往前的就重渲
CACHE_PAGES = 3

# 单张图的最大像素边长。再大不是为了看清，是纯粹在烧内存：
# PDF 页面到这里已经超出屏幕能显示的信息量了。
MAX_SIDE = 6000

# 缩放档位。预览面板不会给出任意倍率，只在几档之间跳 ——
# 任意倍率会让缓存彻底失效（每次缩放都是新 key），而且用户感觉不到差别。
# 1.0 = 适应宽度时用的基准倍率（由调用方按面板宽度算好传入）。
ZOOM_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0)


class PreviewError(Exception):
    """预览失败。带着给用户看的一句话说明，不往上抛原始堆栈。"""


class PageRenderer:
    """
    一个 PDF 文件的页面渲染器。一个实例只管一个文件，换文件就 close 再开。

    所有方法都应当**在同一条线程**里调用（见模块开头第 2 条）。
    预览面板用一条常驻工作线程专门喂它。
    """

    def __init__(self):
        self.path = None
        self.page_count = 0
        self._doc = None
        # 缓存：(页码, 倍率取整) -> PIL.Image。倍率取到 2 位小数，
        # 免得浮点误差把同一个档位算成两个 key
        self._cache = collections.OrderedDict()
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- 开关
    def open(self, path):
        """
        打开一个 PDF。返回页数。打不开抛 PreviewError。

        加密的 PDF 在这里就要拦住：后面每次渲染都失败、界面上只是空白，
        用户会以为是预览功能坏了。直接说清楚「这份文件有密码」更有用。
        """
        with self._lock:
            self._close_locked()
            if not path or not os.path.isfile(path):
                raise PreviewError("文件不存在")
            try:
                doc = pymupdf.open(path)
            except Exception as exc:
                raise PreviewError("无法打开：%s" % exc)
            if doc.needs_pass:
                try:
                    doc.close()
                except Exception:
                    pass
                raise PreviewError("这份 PDF 有打开密码，无法预览")
            if doc.page_count <= 0:
                try:
                    doc.close()
                except Exception:
                    pass
                raise PreviewError("这份 PDF 没有页面")
            self._doc = doc
            self.path = path
            self.page_count = doc.page_count
            return self.page_count

    def close(self):
        with self._lock:
            self._close_locked()

    def _close_locked(self):
        if self._doc is not None:
            try:
                self._doc.close()
            except Exception:
                pass
        self._doc = None
        self.path = None
        self.page_count = 0
        self._cache.clear()

    # ---------------------------------------------------------------- 页面尺寸
    def page_size(self, index):
        """某一页的版面尺寸（PDF 点，1/72 英寸）。用来算适应宽度。"""
        with self._lock:
            if self._doc is None:
                return (595.0, 842.0)      # A4 兜底，调用方拿到就能算，不用判空
            try:
                r = self._doc[max(0, min(index, self.page_count - 1))].rect
                return (float(r.width), float(r.height))
            except Exception:
                return (595.0, 842.0)

    # ---------------------------------------------------------------- 渲染
    def render(self, index, zoom=1.0):
        """
        渲染一页，返回 PIL.Image（RGB）。

        zoom 是相对 PDF 原生尺寸的倍率（1.0 就是 72dpi 的原始像素）。
        调用方按「面板宽度 / 页面宽度」算出基准倍率，再乘用户的放大档位。
        """
        from PIL import Image        # 延迟导入：不用预览的路径不付这个代价

        with self._lock:
            if self._doc is None:
                raise PreviewError("没有打开的文件")
            if not (0 <= index < self.page_count):
                raise PreviewError("页码超出范围")

            key = (index, round(float(zoom), 2))
            hit = self._cache.get(key)
            if hit is not None:
                # 命中就提到队尾，让它晚一点被淘汰（LRU 而不是 FIFO）
                self._cache.move_to_end(key)
                return hit

            # 倍率要夹一下：面板宽度算出来的基准倍率乘以最大档位，
            # 在超大页面上会得到一张一万像素宽的图，纯属浪费内存
            page_rect = self._doc[index].rect
            z = float(zoom)
            long_side = max(page_rect.width, page_rect.height) * z
            if long_side > MAX_SIDE:
                z = z * (MAX_SIDE / long_side)
            z = max(0.05, z)

            try:
                pix = self._doc[index].get_pixmap(matrix=pymupdf.Matrix(z, z),
                                                  alpha=False)
            except Exception as exc:
                raise PreviewError("渲染失败：%s" % exc)

            try:
                img = Image.frombytes("RGB", (pix.width, pix.height),
                                      pix.samples)
            except Exception:
                # 极少数颜色空间（CMYK 且带特殊 profile）走 frombytes 会失败，
                # 退回 PNG 解码这条路，慢一点但能出图
                try:
                    img = Image.open(io.BytesIO(pix.tobytes("png")))
                    img = img.convert("RGB")
                except Exception as exc:
                    raise PreviewError("渲染失败：%s" % exc)

            self._cache[key] = img
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_PAGES:
                self._cache.popitem(last=False)
            return img


def fit_zoom(page_w, page_h, view_w, view_h=None):
    """
    算「整页塞进视口」和「铺满宽度」两个倍率。

    返回 (宽度铺满的倍率, 整页可见的倍率)。
    预览默认用宽度铺满：图纸是横着看的，整页塞进去时字会小到看不清，
    而用户翻开一张图纸第一眼想看的是「这页讲了什么」，不是「整页的构图」。

    参数按「页面 → 视口」的先后排，且都是 (宽, 高) 成对 ——
    早先写成 (page_w, view_w, view_h, page_h) 那样交错，调用时几乎必然传错，
    而传错的表现是倍率算出来离谱，界面上只是「预览大小不对」，很难追。
    """
    if page_w <= 0 or view_w <= 0:
        return (1.0, 1.0)
    by_w = float(view_w) / float(page_w)
    if not page_h or not view_h or view_h <= 0:
        return (by_w, by_w)
    by_h = float(view_h) / float(page_h)
    return (by_w, min(by_w, by_h))
