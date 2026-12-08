# -*- coding: utf-8 -*-
"""打包版验证：包内的 core.i18n.fmt 与 core.feedback.deliver 是不是新的。

源码里改好、单元测试全绿，仍不等于客户手里那个 exe 是对的 ——
1.3.16 交付时就是这样：源码修了，包内还是旧行为。
所以每次发版都要在「包里的代码对象」上真跑一遍，而不是 import 源码。

验三件事：
  1. fmt("原文：{s}", s=...) 不抛 TypeError（1.3.16 的事故现场）
  2. feedback 里存在 deliver / send_mail / recipient（上报简化那条路）
  3. i18n 的形参不叫 s（拿到 code object 的参数名表看一眼）

用法：python _probe_packed_fmt.py [exe路径]
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

EXE = (sys.argv[1] if len(sys.argv) > 1
       else os.path.join("dist", "PDF翻译工具DYNAMIC定制版",
                         "PDF翻译工具DYNAMIC定制版.exe"))
print("被测 exe:", EXE)
print("大小 %.1f MB" % (os.path.getsize(EXE) / 1048576.0))

c = CArchiveReader(EXE)
pyz_tmp = "_pyz_fmt.pyz"
with open(pyz_tmp, "wb") as f:
    f.write(c.extract("PYZ.pyz"))
z = ZlibArchiveReader(pyz_tmp)

# 1) 取包内 core.i18n，造一个假包层级让它能执行
code = z.extract("core.i18n")
pkg = types.ModuleType("pkd")
pkg.__path__ = []
sys.modules["pkd"] = pkg
mod = types.ModuleType("pkd.i18n")
mod.__package__ = "pkd"
sys.modules["pkd.i18n"] = mod
exec(code, mod.__dict__)

# 2) 参数名：fmt 的第一个形参绝不能叫 s
argnames = mod.fmt.__code__.co_varnames[:mod.fmt.__code__.co_argcount]
print("包内 fmt 形参:", argnames)
assert argnames[0] != "s", "包内还是旧签名（形参叫 s）"

# 3) 真跑：模板里带 {s} 的三处调用
cases = [
    ("原文：{s}", {"s": "底座铁板"}),
    ("第 {p} 页  {s} → {d}", {"p": 8, "s": "数量：900个", "d": "QTY: 900"}),
    ("第 {p} 页  {t}", {"p": 2, "t": "底座铁板"}),
]
for tpl, kw in cases:
    got = mod.fmt(tpl, **kw)
    assert all(str(v) in got for v in kw.values()), got
    print("  ok %s" % got)

# 4) 上报通道的符号在不在包里
#    core.feedback 依赖 `from . import paths` 和 `from . import runlog`，
#    要把这两个也装进假包，否则 exec 到 import 那行就断（第一版就断在这里）。
from core import paths as real_paths
pkg.paths = real_paths
sys.modules["pkd.paths"] = real_paths

rl = types.ModuleType("pkd.runlog")
rl.__package__ = "pkd"
exec(z.extract("core.runlog"), rl.__dict__)
pkg.runlog = rl
sys.modules["pkd.runlog"] = rl

fb = z.extract("core.feedback")
fbmod = types.ModuleType("pkd.feedback")
fbmod.__package__ = "pkd"
exec(fb, fbmod.__dict__)
for name in ("deliver", "send_mail", "recipient", "mail_ready", "_recent"):
    assert hasattr(fbmod, name), "包内缺 %s" % name
    print("  ok feedback.%s" % name)

os.remove(pyz_tmp)
print("\n结论：包内 fmt 与 feedback 都是新代码")
