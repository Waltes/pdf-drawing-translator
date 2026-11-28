# Excel 翻译器 · 启动方案（新会话交接）

> 这份文件是给「新开一个会话做 Excel 翻译器」用的启动上下文。
> PDF 翻译器仍在原会话里修 bug，两边不要混。本文只写 Excel 侧的事实与决策点。

## 一、目标

给同一个客户（DYNAMIC，外贸五金建材）做 Excel 版翻译：把客户发来的英文询价单、
BOM 表、报价表翻译成中文，**保持表格结构、公式、数字、格式不变**。

场景与 PDF 版完全一致，只是载体从 PDF 换成 xlsx。不是新产品线，是同一工具的第二个入口。

## 二、结论先行（已判断，不需要重新论证）

| 层面 | 决定 | 依据 |
|---|---|---|
| 代码位置 | 同一个仓库，新增 `core/xlsx_engine.py` | 翻译内核与 PDF 已解耦 |
| 产品形态 | 同一个 exe 加 Excel 入口，不做第二个程序 | 用户不该为翻报价单再装一个程序、再配一遍 key 和术语表 |
| 会话 | 新开（本文所在会话） | PDF 侧还在修 bug，混做会污染上下文 |

## 三、能复用的（已核到代码）

`core/translate.py` 的 `Translator` 是统一入口，只收字符串，PDF 只是它的一个调用方：

```
Translator.translate_many(...) / Translator.translate(...)
```

直接复用的模块：

- `core/translate.py` — 翻译主流程、术语表、单位换算（`convert_to_metric` /
  `convert_to_imperial`）、缓存、大小写规则、语义抽查
- `core/llm_client.py` — AI 通道（含重试、限流、错误分类）
- `core/dict_engine.py` — 本地词典通道
- `core/casing.py` — 大写/术语大小写规则
- `core/review.py` — 译文质检
- `core/secret.py` / `core/paths.py` / `core/edition.py` — key 存储、路径、发行版开关
- `core/i18n.py` / `core/i18n_en.py` — 界面文案

## 四、不能复用的（要新写）

- `core/pdf_engine.py`、`core/layout.py`、`core/textfit.py` — 坐标定位、字号适配。
  Excel 有列宽，不需要算字号，这套全部不要。
- `core/word_export.py`、`core/word_doc.py` — PDF→Word 的导出，与 Excel 无关。
- 新的 `core/xlsx_engine.py`：读表 → 判定哪些单元格要翻 → 翻 → 写回。

## 五、已核实的现状（省去新会话重复排查）

1. **`requirements.txt` 里没有 openpyxl**，要新增。纯 Python，无原生编译，不影响打包。
2. **文件入口写死了 `.pdf`**：`app.py:2269`
   `if p.lower().endswith(".pdf") and os.path.isfile(p) ...`
   要改成同时收 `.xlsx` / `.xlsm`，并在后续流程里按扩展名分支。
3. 界面层只调 `Translator` 的公开方法，不碰内部状态 —— 加 Excel 通道不需要动翻译内核。
4. `packaging/PDFTranslator.spec` 的 hiddenimports 要加 `core.xlsx_engine`；
   如果用了 openpyxl，还要按 `word_export` 那套补 `collect_data_files` 与依赖清单。

## 六、真正的难点（不是翻译本身）

### 1. 哪些内容不许翻

Excel 里不能碰的东西比 PDF 多一个量级，判错就是改坏报价单：

| 类型 | 例子 | 处理 |
|---|---|---|
| 公式 | `=B2*C2`、`=SUM(...)` | 整格跳过（`data_type == 'f'`） |
| 纯数字 / 日期 / 布尔 | `18.14`、`2026-11-19` | 跳过，只处理字符串格 |
| SKU / 零件号 / 型号 | `DES-FFW-40-C`、`M8×40` | 正则拦截，不翻 |
| 客户名 / 地址 / 邮箱 / 电话 | — | 有歧义，第一版按「含 @ 或纯大写缩写」跳过 |
| 批注 | 内部备注 | 第一版不翻，但要保证不被删 |
| 图表标题 / 文本框 | — | 第一版不翻 |
| 下拉数据验证的选项 | — | 不翻，翻了公式引用会断 |

### 2. 文件保真（最大的坑）

`openpyxl` 保存后**图片、图表、形状会丢**。客户发来的询价单常带公司 logo、示意图。

`.xlsm` 用 `keep_vba=True` 能保住 VBA，但 ActiveX 控件仍然丢。

**必须先实测再定方案**：拿 3 份真实询价 Excel，读进来原样保存一次，
逐项比对（图片、图表、条件格式、数据验证、合并单元格、列宽行高、打印区域）。
结论只有两条路：

- 走 openpyxl：只支持纯数据表，遇到带图/图表的文件明确提示「不支持」，不能静默丢图。
- 走本机 Office（win32com）：100% 保真，但要求装 Office、速度慢，且打包分发时
  依赖用户机器环境。

我的倾向：**第一版 openpyxl + 明确拒收带图文件**，等实测数据出来再定要不要补 win32com 通道。

### 3. 单元格文字短，断句/术语上下文不足

PDF 版一条标注就是一个完整短语。Excel 单元格更是碎片（`Bolt` / `Qty` / `Tolerance`），
单格送 AI 会丢失表头语义。要么按行/按列打包送译（带表头上下文），要么靠术语表兜。
这是精度上的主要变量，第一版就要定策略。

## 七、第一版建议范围（够用就停）

1. 收 `.xlsx`，只处理**纯数据表**（无图、无图表、无宏）
2. 只翻字符串格；数字、公式、日期、SKU 一律不动
3. 保留：合并单元格、列宽、行高、单元格样式、数字格式
4. 输出到同目录 `【中文】原文件名.xlsx`
5. 翻完给一份「未翻译清单」（哪些格被判定为不翻、为什么），让人能复核

不做：图表标题、批注、文本框、条件格式里的公式文本、多 sheet 关联图。

## 八、需要拍板的点

1. 带图/图表的文件：**明确拒收**，还是硬上（会丢图）？
2. `.xls`（老格式）要不要支持？openpyxl 不支持，只能靠 win32com。
3. 术语表是否与 PDF 版共用一份？共用省事，但图纸术语和报价术语不完全重合。
4. 单位换算默认开还是关？PDF 版默认开的理由是图纸来自美国客户，Excel 询价单同理。

## 九、动工前先做的三件事

1. 找 3 份真实询价 Excel 样本（客户发来的原始文件，别用自己造的）
2. 跑保真实测：`openpyxl` 读→存→逐项比对，把丢的东西列清楚
3. 定「不翻清单」的判定规则，先写测试用例再写实现

## 十、相关路径

- 项目根：`C:/Users/stanl/WorkBuddy/2026-11-04-11-33-01/pdf_drawing_translator`
- 翻译内核：`core/translate.py`（`class Translator`，约 1256 行）
- 文件入口：`app.py:2269`
- 依赖：`requirements.txt`
- 打包：`packaging/build_edition.py dynamic`（发 1.3.1 时把旧 dist 目录先改名，
  否则 PyInstaller 删旧目录会触发保护、退出码 1）
