"""
运行日志：程序每一步干了什么、错在哪一步，事后能查、能一键打包发回来。

为什么不把界面上的日志直接抄一份到文件：

1. **界面日志会蒸发。** 它只活在窗口开着的这段时间，程序一关就没了。
   客户报「昨天翻那份图纸不对」时，昨天的东西早就不在了；能查的只有
   `启动错误.log`，而它只在启动崩溃时才写。
2. **界面日志写的是结论，不是过程。** 「完成：84/86 条已译」是给人看的；
   排查要的是中间量 —— 哪一页、哪套参数、走的哪个通道、每步多久。
   这些刷到界面上是噪音，落到文件里才是证据。
3. **光有文件不够。** 让客户自己去 %APPDATA% 里翻日志，等于没有。
   所以配套一个「报告问题」按钮，把日志 + 本次任务上下文打成包
   （见 core/feedback.py）。

日志落在数据目录同级的 `logs/`，不放进 `data/` —— 卸载时删的是 data，
用户清配置不该顺手把排查材料一起删掉。

一个进程只装一次 handler（`setup()` 幂等）。工作线程写日志是安全的：
logging 内部有锁，deque 的 append 也是原子的，不需要另外加锁。
"""

import collections
import datetime
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import traceback

from . import paths

# 日志保留天数。超过这个天数的旧文件在启动时清掉。
# 图纸翻译不是高频操作，两周足够覆盖「客户隔几天才反馈一次」的节奏；
# 再长也没人看，只是占硬盘。
KEEP_DAYS = 14

# 内存里留最近多少条，供「报告问题」随包带走。
# 4000 条大约对应一份 200 页图纸的完整过程，纯文本只占几个 MB。
MEMORY_LINES = 4000

# 单个日志文件的上限。按天轮转之外再加一道「太大就换」的保险：
# 万一某份图纸进了死循环疯狂重试，不至于写满用户硬盘。
MAX_BYTES = 8 * 1024 * 1024

# 日志格式：时间精确到毫秒（判并发先后要用）、级别定宽（终端里对得齐）、
# 线程名放进去（翻译是多线程的，出问题要能分清是哪条线）
FMT = "%(asctime)s.%(msecs)03d %(levelname)-5s [%(name)s] %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"

logger = logging.getLogger("pdfdt")

# 最近若干条的内存副本。报错包从这里取，不依赖去磁盘读文件
# （文件可能正被别的进程锁着，也可能刚轮转过）。
_memory = collections.deque(maxlen=MEMORY_LINES)
_ready = False
_setup_lock = threading.Lock()

# 写盘出过故障吗。只用于在报告包里提醒一句「这次的日志不全」——
# 宁可承认日志缺了，也不能让客户拿着半份日志当完整证据。
_file_broken = False

# 轮转失败但降级成功（日志还在，只是没按天分文件）。跟上面分开记：
# 前者是「缺行」，后者只是「归档方式变了」，提示的口径不一样。
_rollover_blocked = False

# 本次运行的上下文。报错包要带这些东西才能复现：
# 版本、系统、配置摘要、当前/最近一次任务的关键参数。
SESSION = {
    "session_id": "",
    "started": "",
    "version": "",
    "edition": "",
    "task": {},
}


# ---------------------------------------------------------------- 脱敏
#
# 日志会被打包发给别人，必须假设「发出去就不再受控」。
# API key 一旦进了包，等于把客户的计费额度公开了。
#
# 三条正则对应三种真实形态：OpenAI 系的 sk- 前缀、配置里的 api_key 字段、
# 以及 HTTP 头里的 Bearer。宁可多打几个码 —— 日志可读性差一点无所谓，
# 泄露一个 key 是实打实的损失。
_SECRETS = (
    (re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"), "sk-***"),
    (re.compile(r"(?i)(api[_-]?key[\"']?\s*[:=]\s*[\"']?)"
                r"([A-Za-z0-9_\-\.]{8,})"), r"\1***"),
    (re.compile(r"(?i)(bearer\s+)([A-Za-z0-9_\-\.]{12,})"), r"\1***"),
    # 自定义中转站常见的「一串长 token 直接当 key」形态。只打 32 位以上的，
    # 短了会把正常的内容（型号、哈希短码）也误伤。
    (re.compile(r"\b([A-Za-z0-9]{32,})\b"), "***"),
)


def scrub(text):
    """把文本里的密钥形态打码。所有出包路径都必须先过这里。"""
    if not text:
        return text
    try:
        for pat, rep in _SECRETS:
            text = pat.sub(rep, text)
    except Exception:
        # 脱敏失败宁可整段丢掉，也不能原样放行
        return "（内容因脱敏失败被省略）"
    return text


# ---------------------------------------------------------------- Handler
class _MemoryHandler(logging.Handler):
    """把格式化后的行塞进内存环形队列，供报错包取用。"""

    def emit(self, record):
        try:
            _memory.append(self.format(record))
        except Exception:
            pass


class _GuardedFileHandler(logging.handlers.TimedRotatingFileHandler):
    """
    按天轮转的文件 handler，多一道「单文件超限就切」的保险。

    TimedRotatingFileHandler 只在午夜轮转，一份图纸跑出几百万行日志的话，
    白天就先把盘写满了。所以每次 emit 前看一眼大小，超限就手动 rollover。

    为什么要自己接管轮转失败（2026-12-09 实测踩到）
    ------------------------------------------------
    轮转的做法是把 `run.log` 改名成 `run.log.2026-12-08`。可用户同时跑了
    两个实例时（点了没反应又双击一次、或旧版窗口开着就装了新版），另一个
    进程正持有这个文件，改名一定失败：`WinError 32 另一个程序正在使用此文件`。

    这时 logging 内部会把异常转成 `handleError()`，往 stderr 打一大段
    `--- Logging error ---` 堆栈，然后**这一条日志就丢了**；更糟的是
    `doRollover` 中途退出，句柄已关闭、轮转时间没往前推，于是**此后每一条
    都再失败一次**，整个会话的日志全部消失。打包版是窗口程序，没有 stderr，
    客户看不到任何提示，只会觉得「报告问题」发过来的包里怎么什么都没有。

    所以这里做两件事：轮转失败就继续往原文件追加（两个实例交错写，靠时间戳
    和会话号区分，总比全部丢掉强），并且不让失败往 stderr 喷。
    """

    def emit(self, record):
        # 白天就写超限的话先自己切一次。doRollover 已经做成「失败也能活」，
        # 这里兜异常只是为了「写日志绝不影响主流程」这条底线
        try:
            if (self.stream is not None
                    and self.stream.tell() > MAX_BYTES):
                self.doRollover()
        except Exception:
            pass
        try:
            super().emit(record)
        except Exception:
            # 磁盘满、文件被占用、权限没了 —— 写日志本身绝不能把程序搞崩
            pass

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            # 只接 OSError：改名/删旧备份失败是环境问题，可以降级；
            # 其它异常（代码写错了）要让它们照常暴露，别一起吞掉
            self._survive_busy_file()

    def _survive_busy_file(self):
        """轮转失败：不轮转了，回到「继续写原文件」的可用状态。"""
        global _rollover_blocked
        # doRollover 一进场就把 stream 关了，这里必须重开，
        # 否则后面的 emit 全写进 None，等于日志彻底停摆
        try:
            if self.stream:
                self.stream.close()
        except Exception:
            pass
        self.stream = None
        try:
            self.stream = self._open()
        except Exception:
            # 连追加都打不开（文件被独占/磁盘满/权限没了）：内存里还有，
            # 界面和诊断包仍能用，只是不再落盘
            self.stream = None
        if self.stream is not None and not _rollover_blocked:
            _rollover_blocked = True
            try:
                _memory.append(
                    "（日志轮转被另一个实例占用，本次继续写入原文件，"
                    "记录完整但未按天归档）")
            except Exception:
                pass
        # 把下次轮转推到下一个点。不推的话每一行都会再试一次改名，
        # 每行都要付一次「失败 + 关句柄 + 重开」的代价
        try:
            self.rolloverAt = self.computeRollover(int(time.time()))
        except Exception:
            self.rolloverAt = int(time.time()) + 86400

    def handleError(self, record):
        """
        写盘失败的收尾。故意不调父类实现。

        父类会往 stderr 打整段堆栈 —— windowed 打包版没有 stderr，打了也没人
        看见，却把失败伪装成「程序有问题」。这里只在内存队列记一行，
        「报告问题」时能带出来，让人知道这份日志是不完整的。
        """
        global _file_broken
        first = not _file_broken
        _file_broken = True
        if first:
            try:
                _memory.append(
                    "（日志写盘失败：本会话的记录可能不完整，"
                    "原因多为另一个实例正占用日志文件）")
            except Exception:
                pass


def _prune_old(log_dir):
    """启动时清掉超过 KEEP_DAYS 天的日志文件。清不掉就算了，不影响运行。"""
    try:
        cutoff = (datetime.datetime.now()
                  - datetime.timedelta(days=KEEP_DAYS)).timestamp()
        for fn in os.listdir(log_dir):
            if not fn.startswith("run.log"):
                continue
            p = os.path.join(log_dir, fn)
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except Exception:
                continue
    except Exception:
        pass


def setup(version="", edition=""):
    """
    装好日志。幂等 —— 重复调用只更新 session 头，不会装两套 handler。

    必须在任何可能出错的代码之前调：越早装，能记录到的启动问题越多。
    app.py 在 import 完 core 之后、建窗口之前调一次。
    """
    global _ready
    with _setup_lock:
        if _ready:
            return logger

        log_dir = paths.LOG_DIR
        try:
            os.makedirs(log_dir, exist_ok=True)
        except Exception:
            # 建不出目录（权限/漫游配置被锁）就只留内存日志和 stderr，
            # 不能因为日志装不上就不让程序开
            log_dir = None

        logger.setLevel(logging.DEBUG)
        # 不往 root 冒泡：PyInstaller 运行时 root 上可能挂着别的 handler，
        # 冒泡会让同一条日志在界面上被打印两遍
        logger.propagate = False

        fmt = logging.Formatter(FMT, DATEFMT)

        mem = _MemoryHandler()
        mem.setFormatter(fmt)
        mem.setLevel(logging.DEBUG)
        logger.addHandler(mem)

        if log_dir:
            _prune_old(log_dir)
            path = os.path.join(log_dir, "run.log")
            try:
                fh = _GuardedFileHandler(path, when="midnight", backupCount=KEEP_DAYS,
                                         encoding="utf-8", delay=False)
                fh.setFormatter(fmt)
                fh.setLevel(logging.DEBUG)
                logger.addHandler(fh)
            except Exception:
                pass

        _ready = True

    SESSION["started"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    SESSION["session_id"] = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    SESSION["version"] = version or SESSION.get("version") or ""
    SESSION["edition"] = edition or SESSION.get("edition") or ""

    info("=" * 58)
    info("启动 · 版本 %s · 版本类型 %s", SESSION["version"] or "?",
         SESSION["edition"] or "?")
    info("会话 %s", SESSION["session_id"])
    _log_env()
    return logger


def _log_env():
    """
    环境快照。

    这几行看着像凑数，实际是排查的第一分水岭：同样是「翻译不出来」，
    客户在 4K 150% 缩放的机器上和 1366x768 上，界面布局、字号下限、
    预览清晰度全不是一回事；打包版和源码运行也不是一回事。
    """
    try:
        info("系统 %s · Python %s · 打包运行 %s",
             sys.platform, sys.version.split()[0],
             "是" if getattr(sys, "frozen", False) else "否")
    except Exception:
        pass
    try:
        info("程序目录 %s", paths.APP_DIR)
        info("数据目录 %s", paths.DATA_DIR)
    except Exception:
        pass


# ---------------------------------------------------------------- 对外 API
def debug(msg, *a):
    logger.debug(msg, *a)


def info(msg, *a):
    logger.info(msg, *a)


def warn(msg, *a):
    logger.warning(msg, *a)


def error(msg, *a):
    logger.error(msg, *a)


def exception(msg, *a):
    """记录一个异常，自动带上当前堆栈。只能写在 except 块里。"""
    logger.error(msg, *a, exc_info=True)


def note_task(**kv):
    """
    更新本次任务上下文。报错包靠它还原「客户当时在干什么」。

    只覆盖给进来的键，其余保留 —— 一次任务里先设文件、后设统计，
    分两次写比攒一个大 dict 传进来更不容易漏。
    """
    try:
        SESSION.setdefault("task", {}).update(kv)
    except Exception:
        pass


def clear_task():
    """新一轮任务开始前清掉上一轮的痕迹，免得报错包把两次任务混在一起。"""
    SESSION["task"] = {}


def recent(n=MEMORY_LINES):
    """取内存里最近 n 条日志（纯文本，已格式化）。"""
    try:
        lines = list(_memory)
        return "\n".join(lines[-n:])
    except Exception:
        return ""


def session_text():
    """把本次运行上下文摊成可读的几行。报错包里单独存一份。"""
    out = []
    for k in ("session_id", "started", "version", "edition"):
        out.append("%s: %s" % (k, SESSION.get(k) or ""))
    # 日志写盘出过故障时先说清楚，别让人把残缺日志当完整证据
    if _file_broken:
        out.append("")
        out.append("注意：本次会话有日志未能写入磁盘，下面的记录可能不完整"
                   "（多为另一个实例占用了日志文件）。")
    elif _rollover_blocked:
        out.append("")
        out.append("注意：日志轮转被另一个实例占用，本次记录继续写在同一个"
                   "文件里，内容完整但未按天归档。")
    task = SESSION.get("task") or {}
    if task:
        out.append("")
        out.append("[最近一次任务]")
        for k, v in task.items():
            out.append("%s: %s" % (k, v))
    return "\n".join(out)


# ---------------------------------------------------------------- 异常钩子
def _hook_excepthook(exc_type, exc, tb):
    """主线程未捕获异常。默认行为是把堆栈打到 stderr —— 打包后没有 stderr。"""
    if issubclass(exc_type, KeyboardInterrupt):
        return
    try:
        logger.error("未捕获异常", exc_info=(exc_type, exc, tb))
    except Exception:
        pass
    # 仍然走原钩子：开发时希望看到控制台输出，行为不要悄悄变
    try:
        sys.__excepthook__(exc_type, exc, tb)
    except Exception:
        pass


def _hook_thread(args):
    """工作线程未捕获异常。翻译全在子线程里跑，这里的漏网之鱼最致命。"""
    try:
        logger.error("线程 %s 未捕获异常", getattr(args.thread, "name", "?"),
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    except Exception:
        pass


def install_hooks():
    """
    接管未捕获异常。要在建界面前调 —— Tk 的回调异常另外由
    App._report_callback_exception 接（Tkinter 自己会吞掉它们，
    只调 sys.excepthook 是收不到的）。
    """
    try:
        sys.excepthook = _hook_excepthook
    except Exception:
        pass
    try:
        if hasattr(threading, "excepthook"):
            threading.excepthook = _hook_thread
    except Exception:
        pass


class span:
    """
    记一「段」的耗时，进出各一条，失败时带堆栈。

    用法：
        with runlog.span("process_pdf", pages=11):
            ...

    正常结束写 `完成 · 12.3s`；抛异常写 `失败 · 1.2s` + 堆栈，然后原样抛出 ——
    这里只负责记录，不负责兜底。吞异常的日志比没有日志更坏：
    上层看到的是「正常返回」，排查时会以为根本没出错。
    """

    def __init__(self, name, **fields):
        self.name = name
        self.fields = fields
        self.t0 = None

    def __enter__(self):
        self.t0 = datetime.datetime.now()
        if self.fields:
            extra = " ".join("%s=%s" % (k, v) for k, v in self.fields.items())
            logger.info("▶ %s · %s", self.name, extra)
        else:
            logger.info("▶ %s", self.name)
        return self

    def __exit__(self, exc_type, exc, tb):
        dt = (datetime.datetime.now() - self.t0).total_seconds()
        if exc_type is None:
            logger.info("■ %s · 完成 %.1fs", self.name, dt)
        else:
            logger.error("■ %s · 失败 %.1fs", self.name, dt,
                         exc_info=(exc_type, exc, tb))
        return False
