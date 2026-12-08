# 打包版验证：用「包里的」core.runlog 代码，在「文件被占用 + 该轮转」条件下跑
#
# 为什么单独做这一步：源码里修好了、包内符号也在，仍不等于「客户那份 exe
# 的这条路径是好的」。而 1.3.16 正常启动时既不跨天也不超限，跑不出那条分支 ——
# 空 stderr 只能说明没撞上，说明不了撞上之后能活。
#
# 做法：把 PYZ 里的 core.runlog 解出来，造一个假包层级让它能执行
# （`from . import paths` 指向源码里那份纯路径计算的 paths 模块 —— 只用来
# 算目录，与打包版行为一致），然后另起一个真进程握住日志文件，写日志观察。
import os
import subprocess
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from core import paths as real_paths

EXE = (sys.argv[1] if len(sys.argv) > 1
       else r"dist/PDF翻译工具DYNAMIC定制版/PDF翻译工具DYNAMIC定制版.exe")
print("被测 exe:", EXE)

# 1) 从 exe 取 core.runlog 的 code object
c = CArchiveReader(EXE)
open("_pyz_busy.pyz", "wb").write(c.extract("PYZ.pyz"))
code = ZlibArchiveReader("_pyz_busy.pyz").extract("core.runlog")

# 2) 造假包 'pkd'，让相对导入 from . import paths 能落到源码那份 paths
pkg = types.ModuleType("pkd")
pkg.__path__ = []
pkg.paths = real_paths
sys.modules["pkd"] = pkg
sys.modules["pkd.paths"] = real_paths

mod = types.ModuleType("pkd.runlog")
mod.__package__ = "pkd"
sys.modules["pkd.runlog"] = mod
exec(code, mod.__dict__)

print("包内 runlog 含 _survive_busy_file:", hasattr(mod, "_GuardedFileHandler")
      and "_survive_busy_file" in dir(mod._GuardedFileHandler))

# 3) 另起进程占住日志文件，并把它伪装成「昨天的」，逼出轮转
tmp = tempfile.mkdtemp(prefix="pkdbusy")
log_dir = os.path.join(tmp, "logs")
os.makedirs(log_dir)
log_path = os.path.join(log_dir, "run.log")
with open(log_path, "w", encoding="utf-8") as f:
    f.write("昨天的日志\n")

holder = subprocess.Popen([
    sys.executable, "-c",
    "import sys,time; f=open(sys.argv[1],'a',encoding='utf-8');"
    "f.flush(); time.sleep(40)", log_path,
])
try:
    time.sleep(1.5)
    real_paths.LOG_DIR = log_dir
    mod._ready = False
    mod.logger.handlers = []
    mod.setup(version="1.3.16-包内验证", edition="定制版")

    # handler 建好了，但正常启动不会轮转 —— 手动把轮转时间调到过去，
    # 等于强行把「跨天那一刻」搬到现在
    fh = [h for h in mod.logger.handlers
          if isinstance(h, mod._GuardedFileHandler)]
    print("装上的文件 handler 数:", len(fh))
    for h in fh:
        h.rolloverAt = 0

    mod.info("降级之后写进来的这一行 packed-marker-456")
    for h in fh:
        try:
            h.flush()
        except Exception:
            pass

    print("轮转被占标记 =", mod._rollover_blocked)
    print("日志缺行标记 =", mod._file_broken)
    print("摘要有未按天归档说明 =", "未按天归档" in mod.session_text())
    with open(log_path, "r", encoding="utf-8") as f:
        txt = f.read()
    print("本次那行写进去了 =", "packed-marker-456" in txt)
    print("昨天的内容还在   =", "昨天的日志" in txt)
finally:
    holder.terminate()
    try:
        holder.wait(timeout=5)
    except Exception:
        holder.kill()
