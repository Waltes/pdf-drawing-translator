"""
运行期路径：只读资源从哪读、可写数据往哪写。

为什么单独一个模块：
源码运行时，「程序目录」和「数据目录」是同一个地方（项目根 + data/），
写哪儿都行。但打包成 exe 装进 C:\\Program Files 之后，这两件事必须分开——

  · 只读资源（术语库、纠错表、音效、图标）跟程序走，PyInstaller 打包后
    落在解包目录里（sys._MEIPASS），用户看不到也不该改；
  · 可写数据（配置、缓存、用量记账）在安装目录里**写不进去**：
    Program Files 默认不允许普通用户写入，硬写会抛 PermissionError，
    表现就是「装完一打开就闪退」。而且 UAC 虚拟化会把它偷偷重定向到
    VirtualStore，用户改的配置和程序读的不是同一份，排查起来极费劲。

所以打包后把可写数据放到 %APPDATA%\\PDFDrawingTranslator\\data；源码运行照旧用 ./data，
开发时不用改任何习惯。
"""

import os
import shutil
import sys

from . import edition

# 用户数据目录名，用纯 ASCII。
#
# 1.0.0 之前叫「PDF图纸翻译」，跟开始菜单里的名字一致，看着亲切。但它有个
# 硬伤：非中文的系统上这个目录名会显示成一串方块（资源管理器、备份工具、
# 命令行 ls 都一样），用户照着文档去翻 config.json 时根本对不上号；
# 而 README 里抄路径的人，只要输入法差一点就打不开。
# 名字统一成 ASCII 之后，文档里那句 %APPDATA%\PDFDrawingTranslator\data
# 谁都能一字不差地敲出来。
#
# 定制版用另一个目录名（见 editions/dynamic.json）。两版装在同一台机器上时
# 绝不共用目录：共用意味着缓存互相覆盖、术语库互相污染 —— 客户改了自己的
# 词表，通用版那边的结果也跟着变，两边都没法排查。
DATA_DIR_NAME = edition.data_dir_name()

# 老版本用过的目录名。升级时要把里面的东西搬过来 ——
# 不搬的话用户装完新版，API key、术语库、两万条翻译缓存全都「没了」，
# 在他看来就是这版更新把他的配置删了。
#
# 定制版不继承通用版的数据目录：那个目录里的缓存是按通用词库算出来的，
# 搬过去反而让客户拿到一批「旧词库翻译的结果」。定制版是全新交付，
# 没有需要继承的历史数据。
LEGACY_DIR_NAMES = () if edition.is_custom() else ("PDF图纸翻译",)

FROZEN = bool(getattr(sys, "frozen", False))


def _program_dir():
    """exe 所在目录。onedir 打包时就是安装目录；源码运行时是项目根"""
    if FROZEN:
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _res_dir():
    """
    只读资源目录。

    PyInstaller 打包后一律是 sys._MEIPASS：
    onefile 解到临时目录，onedir 指向 exe 旁边的 _internal。
    两者行为一致，所以这里不用区分。
    """
    if FROZEN:
        return getattr(sys, "_MEIPASS", _program_dir())
    return _program_dir()


def _writable(path):
    """真的试着写一下。只看 os.access 在 Windows 上不可靠（ACL 判不准）"""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".wtest")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(probe)
        return True
    except Exception:
        return False


def _migrate_legacy_dirs(base):
    """
    把 %APPDATA% 下老的中文数据目录搬到新目录。返回搬过来的文件数（只用于日志）。

    两种情形分开处理：
      · 新目录不存在 → 整个目录一次 move 过去。最干净，用户完全感觉不到换过名字，
        配置、缓存、术语库、用量记录一样不少。
      · 新目录已存在（用户先用过新版，又装回旧版跑了一次）→ 只把新目录里没有的
        文件补进去，绝不覆盖，也绝不删老目录。宁可硬盘里多留一份，也不能动
        用户已经在用的数据。
    """
    moved = 0
    new_dir = os.path.join(base, DATA_DIR_NAME)
    for name in LEGACY_DIR_NAMES:
        old = os.path.join(base, name)
        if not os.path.isdir(old):
            continue
        if not os.path.exists(new_dir):
            try:
                os.makedirs(base, exist_ok=True)
                shutil.move(old, new_dir)
                moved += 1
                continue
            except Exception:
                # 跨卷、文件被占用、权限不足都走逐文件补，不在这里抛异常：
                # 搬不动也得能把程序打开，配置丢了只是体验问题，起不来是故障
                pass
        for root, _dirs, files in os.walk(old):
            rel = os.path.relpath(root, old)
            dst_root = new_dir if rel == "." else os.path.join(new_dir, rel)
            try:
                os.makedirs(dst_root, exist_ok=True)
            except Exception:
                continue
            for fn in files:
                dst = os.path.join(dst_root, fn)
                if os.path.exists(dst):
                    continue
                try:
                    shutil.copy2(os.path.join(root, fn), dst)
                    moved += 1
                except Exception:
                    pass
    return moved


def _data_dir():
    """
    可写数据目录。

    源码运行：项目根 / data（和以前完全一样，不打扰开发习惯）
    打包运行：%APPDATA% / PDFDrawingTranslator / data
              —— APPDATA 写不进去这种极端情况（某些域环境、漫游配置被锁），
                 退回程序目录，至少还能跑起来，不至于一装就废。

    注意探针要打在**最终那个目录**上，不能只探父目录：
    只建了 PDFDrawingTranslator 却没建 data，后面写配置时才会炸，
    而且错误发生在离现场很远的地方，很难查。
    """
    if not FROZEN:
        d = os.path.join(_program_dir(), "data")
        os.makedirs(d, exist_ok=True)
        return d

    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    # 先搬迁再探可写：_writable 会顺手建目录，建完新目录就变成
    # 「新目录已存在」的情形，move 分支永远走不到
    try:
        _migrate_legacy_dirs(base)
    except Exception:
        pass
    d = os.path.join(base, DATA_DIR_NAME, "data")
    if _writable(d):            # 内部已 makedirs + 真写过一次
        return d

    d = os.path.join(_program_dir(), "data")
    os.makedirs(d, exist_ok=True)
    return d


APP_DIR = _program_dir()
RES_DIR = _res_dir()
DATA_DIR = _data_dir()

# 素材目录：示例图纸之类，装完给用户直接试一试
SAMPLE_DIR = os.path.join(RES_DIR, "sample")


# 首次运行时从资源目录复制到数据目录的种子文件。
# 都是「程序自带的默认内容」，复制过去之后用户可以照着改（术语库就是要能改的）。
# 已经存在就绝不覆盖 —— 用户辛苦加的术语不能被一次升级抹掉。
#
# 定制版的专属词库也要铺过去：它是客户自己的锁标词表，客户有权在软件里
# 看见并修改。留在程序目录里（打包后是 _internal，用户找不到）等于把
# 客户最关心的那份东西藏起来了。
SEED_FILES = ("glossary.csv", "fixes.csv", "done.wav", "prices.json")
if edition.extra_glossary():
    SEED_FILES += (edition.extra_glossary(),)
if edition.extra_fixes():
    SEED_FILES += (edition.extra_fixes(),)


def ensure_seed_files():
    """
    把默认数据铺到数据目录。启动时调一次，失败不影响运行（只是缺默认值）。
    """
    for name in SEED_FILES:
        dst = os.path.join(DATA_DIR, name)
        if os.path.exists(dst):
            continue
        src = os.path.join(RES_DIR, "data", name)
        if not os.path.exists(src):
            continue
        try:
            shutil.copy2(src, dst)
        except Exception:
            pass


def user_file(name):
    """数据目录下一个文件的完整路径"""
    return os.path.join(DATA_DIR, name)


def secret_file():
    """
    API key 独立备份文件的路径（内容由 core.secret 负责加解密）。

    位置刻意比数据目录高一级：

        %APPDATA%\\PDFDrawingTranslator\\apikey.dat          ← 这里，卸载不碰
        %APPDATA%\\PDFDrawingTranslator\\data\\config.json    ← 卸载删的是这个

    卸载程序会问「术语库和翻译缓存要不要一起删」，用户点「是」时删的是
    data 子目录。key 要是也躺在 config.json 里，就跟着一起没了 —— 客户正是
    这么丢过 key。放进 data 里等于这份备份白做，所以必须放在它的上一级。

    源码运行时同理，落在项目根（data 的上一级）。不做 FROZEN 分支：
    开发时和打包后走两套路径，测出来的结论就不作数了 —— 这个坑真踩过，
    自测全绿，装完照样丢。
    """
    return os.path.join(os.path.dirname(DATA_DIR), "apikey.dat")


def config_backup_file():
    """
    安装器在覆盖安装前留下的配置备份。

    和 apikey.dat 一样放在数据目录的上一级：用户选「删配置」时它还在，
    重装后程序发现 config.json 没了可以从这里捞回来（翻译方向、输出单位、
    AI 模型名都在里面）。
    """
    return os.path.join(os.path.dirname(DATA_DIR), "config.bak.json")


# 运行日志目录。刻意放在 data 的**同级**，不放进 data 里面：
# 安装器卸载时问的是「术语库和翻译缓存要不要一起删」，删的是 data 子目录。
# 日志若也躺在里面，用户勾了那一下，出问题要用的排查材料就一起没了 ——
# 而这恰恰是最需要保留的东西。和 apikey.dat 同样的道理。
LOG_DIR = os.path.join(os.path.dirname(DATA_DIR), "logs")

# 「报告问题」生成的诊断包放这里。同样不进 data：那是用户主动清理的范畴。
# 不直接丢桌面：桌面被一堆「报告_20261208_2231.zip」占满，比不给还烦。
FEEDBACK_DIR = os.path.join(os.path.dirname(DATA_DIR), "feedback")
