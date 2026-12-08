# 打包后验收：把「包里的」core.layout 代码对象解出来实际跑一遍
#
# 为什么不能只在源码里验证：PyInstaller 打的是字节码快照。源码改了但打包时
# 用了旧缓存、或 spec 里漏了改动的模块，产物就是旧的，而程序照样能启动。
# 这里直接从 exe 归档里取代码对象，在隔离的模块命名空间里执行，再对客户
# 第 11 页调用图框判定 —— 跑的是客户手里那份 exe 的代码。
#
# 计数（框内图元 / 框外长细线）只是为了让结论看得见，按同一规则在脚本里复算；
# 「是不是零件」这个结论完全由包内 frame_looks_like_part 给出。
import sys, types
import pymupdf
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

EXE = r"dist/PDF翻译工具DYNAMIC定制版/PDF翻译工具DYNAMIC定制版.exe"
PDF = r"C:\Users\stanl\Desktop\PPS第二批护栏图纸汇总2026-12-7.pdf"

# 1) 从 exe 里取出内嵌 PYZ，再取 core.layout 的 code object
c = CArchiveReader(EXE)
open("_pyz_chk.pyz", "wb").write(c.extract("PYZ.pyz"))
z = ZlibArchiveReader("_pyz_chk.pyz")
code = z.extract("core.layout")

# 2) 在干净的模块对象里执行这段字节码 —— 执行的就是包内代码
mod = types.ModuleType("packed_layout")
mod.__file__ = "<packed>"
sys.modules["packed_layout"] = mod
exec(code, mod.__dict__)
print("包内 layout 含 frame_looks_like_part:", hasattr(mod, "frame_looks_like_part"))

def count(page, frame):
    """按 frame_looks_like_part 里的同一规则数一数，只为把判据摊开给人看"""
    inside = out_lines = 0
    for dr in page.get_drawings():
        if not dr.get("color"):
            continue
        r = dr["rect"]
        if frame.contains(r):
            inside += 1
        elif max(r.width, r.height) > 60 and min(r.width, r.height) < 3:
            out_lines += 1
    return inside, out_lines

doc = pymupdf.open(PDF)
print("\n页   认定图框                              框内图元  框外长细线  包内判定=零件")
for i in range(doc.page_count):
    pg = doc[i]
    f = mod._detect_frame(pg)
    inside, out_lines = count(pg, f)
    part = mod.frame_looks_like_part(pg, f)   # ← 包内代码作答
    print("p%-3d %-38s %8d %10d   %s" % (
        i + 1, "(%6.1f,%6.1f,%6.1f,%6.1f)" % (f.x0, f.y0, f.x1, f.y1),
        inside, out_lines, "是" if part else "否"))
