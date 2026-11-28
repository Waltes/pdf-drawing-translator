# -*- coding: utf-8 -*-
"""钉住「转 Word」的登记时机：译文一写出来就登记，不等收尾跑完。

1.3.2 让翻译收尾（done）把按钮接回来了，但登记本身排在 process_pdf 之后
十几步收尾的末尾。中间任何一步抛异常都会跳出整个 for 循环（外层只有一个
except），此刻 PDF 已经躺在磁盘上，按钮却仍然是灰的 —— 用户只能重翻一遍。

本脚本不联网、不真翻：把 process_pdf 换成一个「写出文件就返回」的假函数，
再让收尾里的 write_metric_report 抛异常，检查登记有没有在异常之前发生。

最后做反证：取「修复之前」那一版 app.py（固定提交 3f5698f，不跟着 HEAD 走）
跑同一套假环境，那条必须失败，否则说明这个测试根本没测到东西。

跑法：
    python _check_wordjob_order.py
"""
import os
import sys
import queue
import shutil
import tempfile
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("PDF_TRANSLATOR_NO_POPUP", "1")

# 反证用的旧版本：1.3.2 的提交，登记还在收尾末尾。
# 不要改成 HEAD —— 修复提交之后 HEAD 就是新版，反证会假通过。
OLD_REF = "3f5698f"

import app as A                                            # noqa: E402


# ---------------------------------------------------------------- 假环境
class FakeUsage:
    session = {"calls": 0}          # 0 → 不走用量统计那几行

    def summary(self, *_a):
        return ""

    def cumulative_text(self, *_a):
        return ""

    def add_run(self, *_a):
        pass


class FakeLLM:
    usage = FakeUsage()

    def is_local(self):
        return True


class FakeRep:
    """计量报告：有 issues，收尾时一定会去写清单文件"""
    issues = [("p1", "25 lb")]

    def summary(self):
        return "计量：1 处需核对"

    def has_warning(self):
        return True


class FakeTranslator:
    stats = {"dict": 0, "llm": 0, "online": 0, "cache": 0, "failed": 0}
    metric_report = FakeRep()
    last_llm_error = None
    last_llm_reject = None
    _rate_limited = False
    llm = FakeLLM()
    dst_lang = "zh"
    doc_type = None
    unit_mode = "metric"

    def reset_metric_report(self):
        pass

    def llm_ready(self):
        return True

    def save_cache(self):
        pass

    def translate_many(self, *_a, **_k):
        return []


def make_app(mod, tmp, auto=False):
    """不经 __init__（那会开 Tk 窗口），只装 _worker 真正会碰的属性"""
    app = mod.App.__new__(mod.App)
    app.msg_q = queue.Queue()
    app.translator = FakeTranslator()
    app.out_dir = tmp
    app.busy = True
    app.cfg = {"export": {"word_auto": auto}}
    if auto:
        # 自动导出这条路不测内容，只测它不会把登记搞成两条
        app._export_one = lambda p, d, mode=None: (True, "假的导出完成")
    return app


def run_worker(mod, tmp, explode, auto=False):
    """跑一遍 _worker：一份源文件，收尾阶段按 explode 决定要不要炸"""
    src = os.path.join(tmp, "src.pdf")
    with open(src, "wb") as f:
        f.write(b"%PDF-1.4 fake")

    real = (mod.pdf_engine.analyze_pdf, mod.pdf_engine.process_pdf,
            mod.pdf_engine.render_comparison, mod.write_metric_report)

    def fake_analyze(_p):
        return {"pages": 1, "chars": 100, "images": 0,
                "scan_like": False, "traced": False}

    def fake_process(_path, out_path, _translator=None, **kw):
        # 译文写出来了：文件落盘 + 记两笔账
        with open(out_path, "wb") as f:
            f.write(b"%PDF-1.4 translated")
        kw["stats_out"].update({"translated": 10, "targets": 10,
                                "metric_marks": 0, "unit_decl_fixed": 0})

    def boom(*_a, **_k):
        raise RuntimeError("收尾故意炸")

    mod.pdf_engine.analyze_pdf = fake_analyze
    mod.pdf_engine.process_pdf = fake_process
    mod.pdf_engine.render_comparison = lambda *_a, **_k: None
    if explode:
        mod.write_metric_report = boom

    try:
        app = make_app(mod, tmp, auto=auto)
        mod.App._worker(app, [src])
        msgs = []
        while True:
            try:
                msgs.append(app.msg_q.get_nowait())
            except queue.Empty:
                break
    finally:
        (mod.pdf_engine.analyze_pdf, mod.pdf_engine.process_pdf,
         mod.pdf_engine.render_comparison, mod.write_metric_report) = real

    jobs = [p for k, p in msgs if k == "wordjob"]
    kinds = [k for k, _p in msgs]
    return jobs, kinds, msgs


def load_head_app(tmp):
    """捞出「修复之前」那一版的 app.py 当另一个模块导入，用作反证。

    引用的是**固定提交**，不是 HEAD —— 修复一旦提交，HEAD 就变成修好的版本，
    反证会自己失效（变成「改动前也能登记」的假绿灯，白留一条测不出东西的检查）。
    这里钉在 3f5698f（1.3.2，登记仍在收尾末尾）。
    """
    import subprocess
    src = subprocess.run(["git", "show", OLD_REF + ":app.py"], cwd=HERE,
                         capture_output=True, check=True).stdout
    path = os.path.join(HERE, "_app_head_tmp.py")
    with open(path, "wb") as f:
        f.write(src)
    spec = importlib.util.spec_from_file_location("_app_head_tmp", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_app_head_tmp"] = mod
    spec.loader.exec_module(mod)
    return mod, path


def main():
    problems = []

    def check(label, ok, detail=""):
        print(f"  {label}: {'OK' if ok else '× 失败'}{('  ' + detail) if detail else ''}")
        if not ok:
            problems.append(label)

    A._edition.word_export = lambda: True

    # 1) 正常收尾：登记一条，路径就是规划好的 docx 位置
    tmp = tempfile.mkdtemp(prefix="wjob_ok_")
    jobs, kinds, _msgs = run_worker(A, tmp, explode=False)
    check("正常收尾有登记", len(jobs) == 1, f"{len(jobs)} 条")
    if jobs:
        out_pdf, out_docx = jobs[0]
        check("登记的是本轮译文", out_pdf.endswith(".pdf")
              and os.path.exists(out_pdf), os.path.basename(out_pdf))
        check("目标 docx 名对得上", out_docx.endswith(".docx")
              and os.path.basename(out_docx).startswith("【Word】"),
              os.path.basename(out_docx))
    check("收尾消息照样到达", "done" in kinds)
    shutil.rmtree(tmp, ignore_errors=True)

    # 2) 收尾抛异常：PDF 已生成，登记必须还在
    tmp = tempfile.mkdtemp(prefix="wjob_boom_")
    jobs, kinds, msgs = run_worker(A, tmp, explode=True)
    check("收尾炸了仍登记", len(jobs) == 1, f"{len(jobs)} 条")
    errs = [p for k, p in msgs if k == "log" and isinstance(p, tuple)
            and p[1] == "err"]
    check("异常确实发生了（不是假炸）", len(errs) >= 1)
    check("收尾消息照样到达", "done" in kinds)
    shutil.rmtree(tmp, ignore_errors=True)

    # 3) 自动导出开着：只登记一条，不重复
    tmp = tempfile.mkdtemp(prefix="wjob_auto_")
    jobs, _kinds, _msgs = run_worker(A, tmp, explode=False, auto=True)
    check("自动导出时只有一条登记", len(jobs) == 1, f"{len(jobs)} 条")
    shutil.rmtree(tmp, ignore_errors=True)

    # 4) 反证：改动前的 app.py 在同样条件下必须登记不到
    print(f"\n反证（{OLD_REF}，1.3.2 登记仍在收尾末尾）：")
    try:
        mod, path = load_head_app(HERE)
        mod._edition.word_export = lambda: True
        tmp = tempfile.mkdtemp(prefix="wjob_old_")
        jobs_old, _k, _m = run_worker(mod, tmp, explode=True)
        check("改动前应当登记不到", len(jobs_old) == 0, f"{len(jobs_old)} 条")
        shutil.rmtree(tmp, ignore_errors=True)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass

    if problems:
        print("\n失败：" + " / ".join(problems))
        return 1
    print("\n全部通过：登记已提前到译文写出来那一刻")
    return 0


if __name__ == "__main__":
    sys.exit(main())
