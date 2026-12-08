# 真复现：另一个进程握住 run.log，本进程跨天写日志
#
# 场景来自 2026-12-09 实测：客户机同时跑着旧版窗口（或用户双击了两次），
# 新版启动时正好跨天，handler 要把 run.log 改名成 run.log.<昨天>，
# 改名失败（WinError 32），之后每条日志都失败 —— 那个会话一行日志都没落盘。
#
# 这里用真进程占住文件（不是 mock），验证三件事：
#   1. 降级后日志仍然写进文件
#   2. stderr 不再出现 --- Logging error ---
#   3. 会话摘要里说明「未按天归档」
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import paths, runlog

tmp = tempfile.mkdtemp(prefix="pdflogreal")
log_dir = os.path.join(tmp, "logs")
os.makedirs(log_dir)
log_path = os.path.join(log_dir, "run.log")

# 先写一份「昨天的」日志，并把它的修改时间往前拨一天，
# 让 handler 一启动就认为该轮转（真实场景里是跨零点）
with open(log_path, "w", encoding="utf-8") as f:
    f.write("昨天的日志\n")
old = os.path.getmtime(log_path) - 86400
os.utime(log_path, (old, old))

# 另起一个进程握住这个文件不放 —— 模拟「另一个实例还开着」
holder = subprocess.Popen([
    sys.executable, "-c",
    "import sys,time; f=open(sys.argv[1],'a',encoding='utf-8');"
    "f.write(''); f.flush(); time.sleep(30)",
    log_path,
])
try:
    # 等占用方真的把句柄拿到手
    import time as _t
    _t.sleep(1.5)

    paths.LOG_DIR = log_dir
    runlog._ready = False
    runlog.logger.handlers = [h for h in runlog.logger.handlers
                              if not isinstance(h, (runlog._MemoryHandler,
                                                    runlog._GuardedFileHandler))]
    runlog.setup(version="1.3.16-探针", edition="定制版")
    runlog.info("降级之后写进来的这一行 marker-xyz-789")
    for h in runlog.logger.handlers:
        try:
            h.flush()
        except Exception:
            pass

    print("轮转被占标记 _rollover_blocked =", runlog._rollover_blocked)
    print("日志缺行标记 _file_broken     =", runlog._file_broken)
    print("会话摘要是否提示未按天归档    =", "未按天归档" in runlog.session_text())

    with open(log_path, "r", encoding="utf-8") as f:
        txt = f.read()
    print("文件里是否有本次那一行        =", "marker-xyz-789" in txt)
    print("文件里昨天的内容还在          =", "昨天的日志" in txt)
    print()
    print("--- 文件内容 ---")
    print(txt.strip())
finally:
    holder.terminate()
    try:
        holder.wait(timeout=5)
    except Exception:
        holder.kill()
