"""
「报告问题」用的诊断包：把这次到底发生了什么，打包成一份能直接发出去的材料。

为什么要有这个东西：

客户说「这份图纸翻错了」时，开发者手上什么都没有 —— 不知道哪一版、走的哪条
通道、OCR 认出了什么、模型返回了什么、当时是几点、机器什么状态。来回问三轮，
客户早就不耐烦了。所以让用户点一下就把材料收齐。

包里装什么、不装什么，是有取舍的：

· **日志全带**（本次运行 + 最近几天的历史尾部）。这是主要材料，且不涉密。
· **配置带，但脱敏**。配置里的 api_key 绝不能出去，见 core/runlog.scrub。
· **源文件 / 成品默认不带**。图纸是客户的商业资料（尺寸、结构、客户名都
  在图框里），默认打包等于替他做了一次外发决定。要带必须由用户明确勾选，
  界面上写清后果。
· **不截图**。截图会把客户当时屏幕上的其它窗口一起拍进去，
  风险远大于收益（真需要时让客户自己截一张发过来更可控）。
"""

import datetime
import json
import os
import platform
import sys
import zipfile

from . import paths
from . import runlog

# 包里各部分的体积上限。日志再有用，也不能让一个包大到发不出微信。
# 微信对单个文件有上限，且客户往往用手机流量传。
MAX_LOG_BYTES = 6 * 1024 * 1024

# 历史日志带几份。只带最近几天的尾部就够了；十几份旧日志对这个
# 具体问题没有帮助，只会把包撑大。
HISTORY_DAYS = 3


def _read_text(path, limit=MAX_LOG_BYTES):
    """读文本文件，超长只取尾部。日志永远是「最后那段」最有用。"""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > limit:
                f.seek(size - limit)
                f.readline()            # 丢掉被截断的半行
                data = f.read()
                head = "（文件过大，仅保留最后 %d KB）\n" % (limit // 1024)
            else:
                data = f.read()
                head = ""
        return head + data.decode("utf-8", errors="replace")
    except Exception as exc:
        return "（无法读取：%s）" % exc


def _config_snapshot():
    """
    配置快照，脱敏后返回。

    读的是磁盘上的 config.json，而不是内存里的对象：客户报「我明明在设置里
    改了」的时候，磁盘上那份才是程序下次启动会读的东西，两者不一致本身就是
    一个重要线索。
    """
    p = paths.user_file("config.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = f.read()
    except Exception as exc:
        return {"_error": "无法读取配置：%s" % exc}
    try:
        cfg = json.loads(raw)
    except Exception:
        # 配置坏了本身就是个大问题（程序启动时会退回默认值），原样带出去
        return {"_parse_error": True, "_raw_head": runlog.scrub(raw[:2000])}
    return _scrub_obj(cfg)


def _scrub_obj(obj, key_hint=""):
    """
    递归脱敏。除了字符串内容本身要打码，键名带 key/token/secret 的值一律替换 ——
    有些中转站的 key 就是一串普通字母数字，正则认不出来，只能按字段名判。
    """
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(t in kl for t in ("key", "token", "secret", "password", "passwd")):
                out[k] = "***" if v else v
            else:
                out[k] = _scrub_obj(v, k)
        return out
    if isinstance(obj, list):
        return [_scrub_obj(v, key_hint) for v in obj]
    if isinstance(obj, str):
        return runlog.scrub(obj)
    return obj


def _system_info():
    """
    机器信息。排查布局类问题（「按钮看不见」「字被裁掉」）时，
    屏幕分辨率和缩放倍率是第一嫌疑，必须带上。
    """
    info = {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "frozen": bool(getattr(sys, "frozen", False)),
        "cpu_count": os.cpu_count(),
        "program_dir": getattr(paths, "APP_DIR", ""),
        "data_dir": getattr(paths, "DATA_DIR", ""),
        "log_dir": getattr(paths, "LOG_DIR", ""),
    }
    try:
        import ctypes

        class _MEMSTATUS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = _MEMSTATUS()
        st.dwLength = ctypes.sizeof(_MEMSTATUS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            info["mem_total_gb"] = round(st.ullTotalPhys / 2 ** 30, 1)
            info["mem_free_gb"] = round(st.ullAvailPhys / 2 ** 30, 1)
            info["mem_load_pct"] = int(st.dwMemoryLoad)
    except Exception:
        pass
    try:
        import ctypes
        # DPI：100% 是 96，125% 是 120。用户报「界面挤在一起」时先看这个
        info["dpi"] = int(ctypes.windll.user32.GetDpiForSystem())
    except Exception:
        pass
    return info


def _list_files(paths_in):
    out = []
    for p in paths_in or ():
        try:
            if os.path.isfile(p):
                out.append((p, os.path.getsize(p)))
        except Exception:
            continue
    return out


def _recent(path, slack_min=5):
    """
    这个文件是不是本次会话开始之后写的。

    为什么要判：启动崩溃日志是「上一次没打开」留下的，可能是半个月前
    的事故。夹在这次的包里，排查时先被它带偏方向（2026-12-09 那份包里
    就夹了 11-23 的启动错误，与本次无关）。
    判不出来就带上 —— 宁可多一份材料，也不能把线索丢掉。
    """
    try:
        started = runlog.SESSION.get("started") or ""
        t0 = datetime.datetime.strptime(started, "%Y-%m-%d %H:%M:%S").timestamp()
        return os.path.getmtime(path) >= t0 - slack_min * 60
    except Exception:
        return True


def build(desc="", src_files=None, out_files=None,
          include_source=False, include_output=False,
          extra=None):
    """
    生成诊断包。返回 (zip 路径, 摘要 dict)。

    desc            用户自己写的问题描述，原样保留（这是最有效的一条线索）
    src_files       本次任务的源 PDF 清单，勾选「附带源文件」时才装进去
    out_files       本次任务的成品清单，勾选「附带成品」时才装进去
    extra           其它要写进 report.json 的键值（例如本次翻译统计）
    """
    now = datetime.datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    os.makedirs(paths.FEEDBACK_DIR, exist_ok=True)
    zip_path = os.path.join(paths.FEEDBACK_DIR, "report_%s.zip" % stamp)

    task = dict(runlog.SESSION.get("task") or {})
    summary = {
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "session": {
            "id": runlog.SESSION.get("session_id"),
            "started": runlog.SESSION.get("started"),
        },
        "version": runlog.SESSION.get("version"),
        "edition": runlog.SESSION.get("edition"),
        "description": desc or "",
        "task": task,
        "system": _system_info(),
        "config": _config_snapshot(),
        "files": {
            "source": [os.path.basename(p) for p, _ in _list_files(src_files)],
            "output": [os.path.basename(p) for p, _ in _list_files(out_files)],
        },
        "extra": extra or {},
        "included": {
            "logs": True,
            "config": True,
            "source_pdf": bool(include_source),
            "output_pdf": bool(include_output),
        },
    }

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as z:
        # 1. 人类可读的摘要 —— 开发者打开包第一眼看这个，不用解 JSON
        z.writestr("README.txt", _readme(summary))
        # 2. 机器可读的完整快照
        z.writestr("report.json",
                   json.dumps(summary, ensure_ascii=False, indent=2,
                              default=str))
        # 3. 本次运行的完整日志（内存里的，比磁盘文件更新 ——
        #    磁盘 handler 可能还没 flush，或者刚轮转过）
        z.writestr("logs/run-current.log",
                   runlog.scrub(runlog.recent()))
        # 4. 磁盘上前几天的日志尾部，用于「昨天就不对」这类反馈
        _add_history(z)
        # 5. 崩溃日志（启动失败时写的那份）。只带本次会话开始之后写的：
        #    旧的启动错误是上一场事故，夹进来只会把排查带偏。
        crash = os.path.join(paths.DATA_DIR, "启动错误.log")
        if os.path.isfile(crash) and _recent(crash):
            z.writestr("logs/startup-crash.log",
                       runlog.scrub(_read_text(crash)))
        # 6. 未译清单之类的散落报告，往往能直接指出问题在哪一行
        _add_side_reports(z, out_files)
        # 7. 源文件 / 成品（用户明确勾选才带）
        if include_source:
            _add_pdfs(z, "source", src_files)
        if include_output:
            _add_pdfs(z, "output", out_files)

    summary["zip_path"] = zip_path
    try:
        summary["zip_size"] = os.path.getsize(zip_path)
    except Exception:
        summary["zip_size"] = 0
    runlog.info("已生成诊断包 %s（%.1f KB）", zip_path,
                summary["zip_size"] / 1024.0)
    return zip_path, summary


def _add_history(z):
    """
    附上历史日志尾部。只取最近几份，且每份只要尾部 ——
    「昨天那次也不对」这种反馈靠它，但它不该把包撑成几十兆。
    """
    try:
        log_dir = paths.LOG_DIR
        if not os.path.isdir(log_dir):
            return
        cands = []
        for fn in os.listdir(log_dir):
            if not fn.startswith("run.log"):
                continue
            p = os.path.join(log_dir, fn)
            try:
                cands.append((os.path.getmtime(p), fn, p))
            except Exception:
                continue
        cands.sort(reverse=True)
        # 第一个是当前正在写的 run.log，已经装过了（从内存取的那份更新）
        for _, fn, p in cands[1:1 + HISTORY_DAYS]:
            tail_limit = 1536 * 1024
            z.writestr("logs/history/%s" % fn,
                       runlog.scrub(_read_text(p, tail_limit)))
    except Exception:
        pass


def _add_side_reports(z, out_files):
    """
    把输出文件夹里的「未译清单」「数据校验清单」也带上。

    这两份文件是程序自己判出来的问题清单，比任何日志都直接 ——
    「哪一页哪一行没翻」「哪个数的单位判不准」都在里面。客户说「翻错了」时，
    十有八九答案就在这两行的某一处。
    """
    try:
        seen = set()
        for p in out_files or ():
            folder = os.path.dirname(p)
            if not folder or folder in seen or not os.path.isdir(folder):
                continue
            seen.add(folder)
            for fn in os.listdir(folder):
                if not fn.lower().endswith(".txt"):
                    continue
                fp = os.path.join(folder, fn)
                try:
                    if os.path.getsize(fp) > 2 * 1024 * 1024:
                        continue
                    z.writestr("reports/%s" % fn,
                               runlog.scrub(_read_text(fp)))
                except Exception:
                    continue
    except Exception:
        pass


def _add_pdfs(z, prefix, files):
    """把 PDF 装进包。按原文件名存，连同名也能在包里对上号。"""
    for p, size in _list_files(files):
        # 单份超过 40 MB 的不装：再大的图纸微信都发不动，
        # 而且大图纸的问题通常不需要整份原图才能复现
        if size > 40 * 1024 * 1024:
            z.writestr("%s/%s.超大未附带.txt" % (prefix, os.path.basename(p)),
                       "该文件 %.1f MB，超过 40 MB 未装入诊断包。" % (size / 2 ** 20))
            continue
        try:
            z.write(p, "%s/%s" % (prefix, os.path.basename(p)))
        except Exception:
            continue


def _readme(s):
    """包里那份给人看的说明。中文，混排少量英文，客户自己也能看懂。"""
    lines = []
    add = lines.append
    add("PDF 图纸翻译 · 问题诊断包")
    add("=" * 46)
    add("")
    add("生成时间：%s" % s["generated_at"])
    add("软件版本：%s（%s）" % (s.get("version") or "?", s.get("edition") or "?"))
    add("本次会话：%s（开始于 %s）" % (s["session"]["id"] or "?",
                                     s["session"]["started"] or "?"))
    add("")
    add("── 用户描述 ──")
    add(s["description"].strip() or "（未填写）")
    add("")
    add("── 本次任务参数 ──")
    task = s.get("task") or {}
    if task:
        for k, v in task.items():
            add("  %s: %s" % (k, v))
    else:
        add("  （无记录）")
    add("")
    add("── 包里有什么 ──")
    add("  README.txt            本说明")
    add("  report.json           完整快照（系统、配置、统计）")
    add("  logs/run-current.log  本次运行的完整日志")
    add("  logs/history/         最近几天的日志尾部")
    add("  logs/startup-crash.log 启动崩溃记录（有才带）")
    add("  reports/              未译清单、数据校验清单（有才带）")
    if s["included"].get("source_pdf"):
        add("  source/               本次翻译的原始 PDF（用户勾选附带）")
    if s["included"].get("output_pdf"):
        add("  output/               本次翻译的成品 PDF（用户勾选附带）")
    add("")
    add("── 这份包是怎么来的 ──")
    add("由程序里的「报告问题」自动生成，正常情况程序会直接发给开发者；")
    add("如果你是从本机文件里看到的这份包，说明发送没有成功，可以手动发过去。")
    add("")
    add("─" * 46)
    add("隐私说明：")
    add("  · AI 接口密钥已自动打码，不会出现在包内。")
    if s["included"].get("source_pdf") or s["included"].get("output_pdf"):
        add("  · 本包**包含图纸文件本身**，其中可能有尺寸、结构等商业信息，")
        add("    请确认可以外发后再发送。")
    else:
        add("  · 本包不含图纸文件本身，只有日志与运行参数。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 上传
def upload(zip_path, url, timeout=60, field="file"):
    """
    把包 POST 到指定的上传接口。返回 (是否成功, 说明)。

    默认不发：绝大多数客户不会有这台服务器，而悄悄往外发数据是不可接受的
    —— 就算发的是日志，用户也得先知道。所以只有配置里填了地址才调这里，
    且调用前界面上会明确提示「将上传到你配置的地址」。
    """
    import urllib.error
    import urllib.request

    if not url:
        return (False, "未配置上传地址")
    try:
        boundary = "----pdfdt%s" % datetime.datetime.now().strftime("%H%M%S%f")
        fn = os.path.basename(zip_path)
        with open(zip_path, "rb") as f:
            payload = f.read()
        body = b"".join([
            ("--%s\r\n" % boundary).encode(),
            ('Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
             % (field, fn)).encode(),
            b"Content-Type: application/zip\r\n\r\n",
            payload,
            ("\r\n--%s--\r\n" % boundary).encode(),
        ])
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type":
                     "multipart/form-data; boundary=%s" % boundary})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            if 200 <= code < 300:
                return (True, "已上传")
            return (False, "服务器返回 %s" % code)
    except Exception as exc:
        return (False, "上传失败：%s" % exc)


# ---------------------------------------------------------------- 邮件投递
#
# 为什么改成邮件：HTTP 上传要一台常年在线的服务器，这个工具没有；
# 而开发者本来就有邮箱。内置收件人 + SMTP 发信，客户那边就是
# 「点一下 → 报告到了」，中间不需要他理解什么是上传地址。
#
# 凭据存在用户配置的 feedback.smtp 里（host/user/password），
# 不进安装包源码：源码里的密码等于公开的密码。

# 附件上限。多数邮箱单封 25 MB，留出编码膨胀（base64 约 +37%）的余量
MAIL_MAX_BYTES = 16 * 1024 * 1024


def recipient(cfg=None):
    """收件人：用户配置优先，其次发行版内置（editions/*.json 的 feedback_to）"""
    try:
        c = (cfg or {}).get("feedback") or {}
        to = (c.get("mail_to") or "").strip()
        if to:
            return to
    except Exception:
        pass
    try:
        from . import edition
        return (edition.feedback_to() or "").strip()
    except Exception:
        return ""


def _smtp_conf(cfg=None):
    """发信账号。缺任何一项都返回 None —— 半截配置发不出去，只会卡在那里"""
    try:
        s = ((cfg or {}).get("feedback") or {}).get("smtp") or {}
    except Exception:
        return None
    host = (s.get("host") or "").strip()
    user = (s.get("user") or "").strip()
    pwd = s.get("password") or ""
    if not (host and user and pwd):
        return None
    use_ssl = str(s.get("ssl", "1")).strip().lower() in ("1", "true", "yes", "on")
    try:
        port = int(s.get("port") or (465 if use_ssl else 587))
    except Exception:
        port = 465 if use_ssl else 587
    return {"host": host, "port": port, "user": user, "password": pwd,
            "ssl": use_ssl, "sender": (s.get("from") or user).strip()}


def mail_ready(cfg=None):
    """能不能发信。界面据此决定按钮是「发送」还是「保存到本地」"""
    return bool(recipient(cfg) and _smtp_conf(cfg))


def send_mail(zip_path, to=None, cfg=None, timeout=45):
    """
    把诊断包当附件发出去。返回 (是否成功, 说明)。

    任何失败都只返回一句中文说明，不抛异常 —— 这个函数是在后台线程里
    为「用户本来就不顺心」的场景服务的，它自己不能再炸一次。
    """
    import smtplib
    import ssl as _ssl
    from email.message import EmailMessage

    to = (to or recipient(cfg)).strip()
    if not to:
        return (False, "未配置收件人")
    conf = _smtp_conf(cfg)
    if not conf:
        return (False, "未配置发信账号")

    try:
        size = os.path.getsize(zip_path)
    except Exception as exc:
        return (False, "读不到诊断包：%s" % exc)

    ver = runlog.SESSION.get("version") or "?"
    ed = runlog.SESSION.get("edition") or ""
    msg = EmailMessage()
    msg["Subject"] = "【%s %s】诊断包 %s" % (
        "PDF 翻译工具", ver + (" " + ed if ed else ""),
        os.path.basename(zip_path))
    msg["From"] = conf["sender"]
    msg["To"] = to
    body = [
        "这是用户点了「报告问题」后程序自动生成的诊断包。",
        "",
        "版本：%s %s" % (ver, ed),
        "时间：%s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "机器：%s" % platform.platform(),
        "",
    ]
    if size <= MAIL_MAX_BYTES:
        body.append("日志与运行参数见附件；包内不含图纸文件本身。")
    else:
        body.append("包体积 %.1f MB，超过邮件附件上限，未附带。"
                    "完整包留在客户机器的 feedback 目录里。" % (size / 2 ** 20))
    msg.set_content("\n".join(body))

    if size <= MAIL_MAX_BYTES:
        try:
            with open(zip_path, "rb") as f:
                msg.add_attachment(f.read(), maintype="application",
                                   subtype="zip",
                                   filename=os.path.basename(zip_path))
        except Exception as exc:
            return (False, "读取附件失败：%s" % exc)

    try:
        if conf["ssl"]:
            ctx = _ssl.create_default_context()
            with smtplib.SMTP_SSL(conf["host"], conf["port"],
                                  timeout=timeout, context=ctx) as srv:
                srv.login(conf["user"], conf["password"])
                srv.send_message(msg)
        else:
            with smtplib.SMTP(conf["host"], conf["port"],
                              timeout=timeout) as srv:
                srv.starttls(context=_ssl.create_default_context())
                srv.login(conf["user"], conf["password"])
                srv.send_message(msg)
    except Exception as exc:
        return (False, "发信失败：%s" % exc)
    runlog.info("诊断包已发往 %s（%.1f KB）", to, size / 1024.0)
    return (True, "已发送到 %s" % to)


def deliver(zip_path, cfg=None):
    """
    统一投递：能发信就发信，发不了再试上传地址，都不行就留在本地。

    返回值第三项是「通道」：mail / upload / none。界面按它说一句人话，
    不再要求用户理解「上传地址」这种词。
    """
    to = recipient(cfg)
    if mail_ready(cfg):
        ok, note = send_mail(zip_path, to, cfg)
        if ok:
            return (True, note, "mail")
        # 发信失败（授权码过期、网络被拦）再试 HTTP，最后才认输
        url = ((cfg or {}).get("feedback") or {}).get("upload_url") or ""
        if url:
            ok2, note2 = upload(zip_path, url)
            if ok2:
                return (True, "已上传", "upload")
            return (False, "%s；%s" % (note, note2), "none")
        return (False, note, "none")
    url = ((cfg or {}).get("feedback") or {}).get("upload_url") or ""
    if url:
        ok, note = upload(zip_path, url)
        return (ok, note, "upload" if ok else "none")
    if to:
        return (False, "本机还没配置发信账号，报告已保存在：%s" % zip_path, "none")
    return (False, "报告已保存在：%s" % zip_path, "none")
