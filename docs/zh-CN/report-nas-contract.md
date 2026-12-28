# DPTK 报告与 NAS 网站交接

NAS 网站以 `report.json` 和同目录的 `images/` 为输入。DPTK 继续生成本地交互报告和单文件分享版。共享目录中的静态 HTML 可选。配置本机 NAS 模板后，本地报告可以使用与网站一致的展示规则。

## 当前报告从哪里生成

本地交互版由 [unified.py](../../core/report/unified.py) 集成 从本机配置加载的 NAS 离线资源。[unified_data.py](../../core/report/unified_data.py) 根据公开模型生成器件目录与章节。局部适配脚本和样式位于 [report-templates](../../assets/report-templates/)。脚本内容独立于数据，模板在生成时内嵌，浏览器从同级资源目录读取图片。

单文件版、NAS 静态页和回退模板源码在 [core/report/render.py](../../core/report/render.py)。`_BODY`、`_STYLE` 和 `_COMMON` 分别提供页面结构、样式和共用浏览逻辑。`_document()` 组装内联 HTML、CSS、JavaScript 和 `<script type="application/json" id="model">`。`_LIVE`、`_SNAPSHOT`、`_RELATIVE` 与 `_READ_ONLY` 提供各模式所需的图像加载和交互。

| 产物 | 正常入口和运行方式 |
| --- | --- |
| 本地 `<器件> Report.html` | DPTK 关联、导入、保存分析结果或后台更新时，`Report.publish()` 调用 `Report.render()`。可在 Report 中打开。手动刷新编排可点 **Refresh layout**，源码环境也可运行 `python -m core.report "<报告目录>"`。浏览器通过同级 `<器件> Report.assets/images/` 加载图像，通过本地文件轮询读取新版。只有已在本机绑定且本地 DPTK 服务可用的图才支持打开分析界面。同步整个本地报告目录时保留 `layout.json` 和 `.assets`。 |
| 单文件 `<器件> Report - Share <短标识>.html` | Report 的 **Export shareable HTML snapshot** 调用 `Report.snapshot()`，继而调用 `Report.render(standalone=True)`。结构图和各版本原图内嵌为 PNG data URL，可用的完整 X 轴预览去重后内嵌。收到单个文件即可离线浏览、筛选、放大和切换历史。 |
| NAS 的 `report.json`、`images/` 和可选 `index.html` | 本机登记的专用目录才会发布。源码环境用 `python -m core.report --nas-link <器件> "<发布目录>"` 登记并首次发布，`--nas-sync <器件>` 复核运行状态后重试已保存报告，不重新导入图片，已登记的报告也可由后台更新。`core/report/nas.py` 调用 `public_report()` 建立公开投影，校验所引用的 PNG，再原子发布 `report.json`。静态 HTML 开启时，随后用 `render_html(model, relative_images=True)` 生成 `index.html`。 |

在 Report 的 **Settings** 可用 **Also publish index.html to NAS** 切换静态页面，默认开启。偏好只写本机设置，断网时也能修改。关闭时跳过静态页读写，已有页面可停留在旧修订。本地交互 HTML 和单文件导出照常保留。**Open NAS report** 打开配置的 HTTP(S) 网站报告入口，用 URL 片段 `#<经 URL 编码的器件标识>` 定位器件，可经本机 NAS 绑定的 `site_url` 指定入口，静态页面开关与网站入口独立。

图片校验和发布前复核通过后，先提交 JSON，再独立尝试发布可选页面。发布结果中的 `html_status` 可为 `updated`、`unchanged`、`disabled`、`skipped` 或 `failed`。符号链接、其他页面或核对后被外部修改的页面会跳过，渲染或 I/O 错误记录为失败，已提交的 JSON 继续可用。NAS 发布仍要求本地报告的 HTML、目录和编排文件齐备并一致。同一报告的更旧索引和同版本内容冲突会被拒绝，重试相同版本可以补传缺图。取消 NAS 关联或隐藏图后，先前复制的 PNG 仍在共享目录，网站只应展示当前 JSON 中引用的资源。

当前还有供 NAS 网站构建时使用的 `nas_viewer_template()`。它生成无数据的只读模板，含一个 `__DPTK_MODEL_JSON__` 占位符。网站可在部署时随可信发布打包该产物，由服务端验证模型后以标准 JSON 序列化，将字面量 `<` 转义为 `\u003c`，并恰好替换一次占位符。静态发布页通过 `_page_data()` 再挑选字段，嵌入的数据可能少于 `report.json`，例如省去了版本的 `dat_sha256`。模板并不会自行请求 `report.json`。

## `report.json` 的 schema 1

字段来自 [core/report/public.py](../../core/report/public.py) 的 `public_report()`。除注明“可省略”的字段外，发布投影会输出下列键。允许为空的字符串用 `""`，可空数字用 `null`，空列表和对象分别用 `[]` 和 `{}`。下文的数字均为有限 JSON 数字。

### 顶层

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `format` | 字符串常量 `dptk-report` | 文件格式标识。 |
| `schema` | 整数常量 `1` | 数据结构版本。 |
| `report_id` | 字符串 | 报告身份，发布时为 32 位小写十六进制。用它区分同名报告。 |
| `device` | 字符串 | 已关联的器件或样品标识。发布前校验样品身份与本地链接匹配。 |
| `title`、`description` | 字符串 | 报告标题和说明。 |
| `revision` | 整数 | DPTK 保存的报告修订号，同一报告的有效新发布使用更大的值，可跳号。公共投影的数值回退为 `0`。 |
| `synced_utc` | 字符串，可省略 | DPTK 最近写入导入数据的 UTC ISO 8601 时间。浏览器刷新、纯编排修改和重复无变化扫描没有新的数据导入时间。 |
| `map` | 字符串 | 器件结构图的相对 PNG 引用，必填，须指向有效 PNG。没有结构图的报告不发布到 NAS，见「发布前检查」。 |
| `sections` | 对象数组 | 有可见图引用的编排章节。 |
| `points` | 对象数组 | 已配置的器件结构测点。 |
| `zh` | 字符串到字符串的对象 | 公开的原文到中文译文映射，只保留页面用到且通过文本筛选的键值。 |
| `figures` | 对象数组 | 可见图及各图的版本数组。 |
| `status` | 字符串，可省略 | 最近一次可识别的采集状态，值为 `running` 或 `finished`。省略表示未知。 |

### `sections[]` 和 `points[]`

DPTK 优先使用人工章节，并保留同系列和图卡原有的章节继承规则。仍未归章的栅压扫描按测点、磁场和扫描轴分章。测点优先使用 `position`，缺失时使用 `point`。例如 `p1n1`、`9 T`、`TG+BG` 生成「p1n1 · 9 T 栅压扫描」。其他支持的轴 `TG`、`BG`、`TG-BG` 在章名中保留轴名。信息不足时不自动补章。测点名称不能用来推断材料层序。

本地 HTML 与公开 JSON 使用同一份章节归属。首次为旧报告补章时，下一次正常发布将修订号增加一次，保留原有图卡标识、时间及人工编排。单纯重复导出不会再次增加修订号。

| 路径 | 类型 | 含义 |
| --- | --- | --- |
| `sections[].title` | 字符串 | 章节显示名称。保留既有人工章节的标题引用。 |
| `sections[].note`、`caption`、`details` | 字符串，可省略 | 章节备注、图注和详细说明。 |
| `sections[].anchor` | 字符串，可省略 | 自定义章节锚点。当前浏览页只使用合法且不重复的锚点。 |
| `points[].name` | 字符串 | 测点名。 |
| `points[].x`、`y` | 数字 | 相对结构图左上角的位置，范围 `0–1`，向右、向下为正。缺失或无效的坐标不发布，也不填假坐标，见「发布前检查」。没有测点时 `points` 为 `[]`。 |
| `points[].layers` | 字符串数组 | 从上到下的材料层名称。 |

### `figures[]`

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `id` | 字符串 | 图条目的 ID，在同一报告内选择图和历史时使用。作为不透明值处理。 |
| `device` | 字符串 | 与顶层 `device` 相同。已有只读模板兼容早期仅在顶层给出的器件名。 |
| `workflow` | 字符串 | 工作流显示名，例如 `PL`、`DRR`、`Compare`、`Power`、`MCD`、`MCD Peak Shift`、`SHG`、`Megasweep`。读取端按开放字符串处理。 |
| `product`、`kind`、`width` | 字符串、字符串、数字 | `product` 是原图产品标签，可有 ` · 2×` 之类的宽度后缀。`kind` 为去掉该后缀的标签，例如 `Linear`、`Log`、`DR/R`、`d²(DR/R)/dE²`。`width` 为该后缀解析出的宽度倍数，默认 `1`。 |
| `point`、`position` | 字符串 | `point` 是解析并可由编排覆盖的测点名，`position` 是导出中的位置标签。 |
| `temperature`、`field`、`angle`、`scan` | 字符串 | 温度、磁场、旋转角、扫描轴或扫描类型的显示标签。保留原显示单位。 |
| `date` | 字符串 | 图的测量日期标签，正常为 `YYYY-MM-DD`，可能来自回退来源。 |
| `date_source` | 字符串，可省略 | `acquisition` 来自采集元数据，`filename` 来自文件名，`modified_utc` 来自源文件修改时间，`created_utc` 来自导出元数据创建时间，`png_mtime` 或 `csv_mtime` 来自相应文件修改时间。 |
| `title`、`note`、`section` | 字符串 | 图题、备注和章节引用。自动栅压章使用稳定的 `sections[].anchor`，人工章节保留原有标题或锚点。未指定章节时可为空。 |
| `source` | 字符串 | 经筛选的来源文件基本名，可能为空。 |
| `priority` | 数字或 `null` | 编排 `order` 的零基序号，无显式顺序时为 `null`。同节固定电压系列可能共享该组最小序号。页面先按较小序号排，空值排在有序号之后，再按测量条件等排序。 |
| `average_count` | 数字 | 当前图所代表的平均次数，缺失或无效时为 `0`。历史版本可各有计数。 |
| `card` | 字符串，可省略 | 同一次测量的多个产品或宽图共用的图卡 ID。图卡键取 `card || id`，每个产品仍保留其 `id` 和自己的版本列表。 |
| `earlier_for` | 字符串，可省略 | 较早 DRR 图所属卡片可折叠到的目标图卡键，目标可能用 `card`，也可能直接用 `id`。当前结果集里目标不存在时，让较早图独立显示。 |
| `drr_background` | 字符串，可省略 | DRR 背景模式，公开值为 `BN`、`N`、`P`、`P+N`、`First`、`Last` 或 `Fitted`。 |
| `gate` | 数字，可省略 | 从合成栅压扫掠文件名解析的固定电压，单位 V，绝对值小于 `1e9`。 |
| `versions` | 对象数组 | 图的保存版本，按发布源给出的顺序使用，最后一项为默认显示版本。不要按时间重新排序。每张图 1–256 个版本，只在末尾追加，不插入、重排、覆盖或移除已发布的版本。 |

### `figures[].versions[]`

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `src` | 字符串 | 当前版本所保存视图的 PNG 引用。 |
| `full_src` | 字符串，可省略 | 同版本的完整 X 轴 PNG 引用。缺失时直接显示 `src`。 |
| `when` | 字符串 | 版本保存或导出时间，通常为 UTC ISO 8601。经筛选后可能为空。 |
| `average_count` | 数字，可省略 | 此版本的平均次数，字段存在但数值无效时为 `0`。 |
| `source` | 字符串，可省略 | 此版本的来源文件基本名，经筛选后可能为空。 |
| `dat_sha256` | 字符串，可省略 | 这一版本对应的 DAT 内容 SHA-256，64 位小写十六进制。只用于按确切版本匹配 NAS 已有的处理数据。DR/R、D2E 和 PL 有。PL 的 `Linear`、`Log` 和宽图共用一份 DAT，摘要相同。 |
| `data_file` | 对象，可省略 | 没有 DAT 的图的数据文件，见「数据文件」。与 `dat_sha256` 不会同时出现。 |

所有公开 PNG 引用使用 `images/[a-f0-9]{64}.png`，相对于 `report.json` 所在目录。文件名的摘要绑定 PNG 内容。`dat_sha256` 绑定数值源，只能使用所选版本给出的值。DPTK 优先保留显式版本绑定。只有普通 DRR 的同源编辑历史，或旧报告最后一版的 PNG 与当前导出摘要确切匹配时，才从图记录继承 DAT 摘要。摘要缺失时仍可看图，并将对应数值数据视为不可匹配。

公开投影只包含白名单元数据、可见图及其历史、被使用的章节、配置测点、公开翻译和图片引用。`source` 的目录部分被去除，检测到路径、URL 或标记模式的文本会被清空或筛掉。可见文本和基本文件名仍可能包含实验信息，网站应按普通文本渲染，并以当前索引中的引用决定资产可见性。私有内容包括原始 DAT 和 CSV、原始数据路径、完整导出和处理元数据、测点别名、隐藏图编排、内部导出及平均分组、本地配置和端口、编辑令牌及其种子、目录或布局文件摘要。网站配套功能不要读取 `catalog.json`、`layout.json` 或本机设置来补齐公开索引。

### 数据文件

Megasweep 图的数据是 CSV，SHG 分析的数据是 Excel 工作簿，都不是 DAT，所以另用 `versions[].data_file`。网站可以先只提供下载，不要按 DAT 解析。

```json
"data_file": {
  "format": "csv",
  "content": "megasweep_map",
  "name": "rc_at_1.65eV.csv",
  "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "size_bytes": 48213
}
```

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `format` | 字符串 | `csv` 或 `xlsx`，与实际文件格式一致 |
| `content` | 字符串 | `megasweep_map`、`megasweep_slice`、`megasweep_slices`（一批切片的目录表）、`megasweep_curve` 或 `shg_workbook`，按开放字符串处理 |
| `name` | 字符串 | 文件名，不含目录，用作下载名。不同的 SHG 分析都叫 `shg.xlsx`，不能用它查找文件 |
| `sha256` | 字符串 | 文件内容的 SHA-256，64 位小写十六进制，用它匹配 NAS 上的文件 |
| `size_bytes` | 整数 | 文件大小，大于 0 |

- 文件在 NAS 实验目录的 `Processed Data/Megasweep/` 和 `Processed Data/SHG/` 下，与 DR/R 的 DAT 由同一途径送达。`report.json` 不含目录。
- CSV 为 UTF-8，第一行是列名。`megasweep_map` 的前两列是坐标，其余列是数值。
- `megasweep_slice` 每行一条光谱。第一列是变化轴，列名带单位，如 `TG (V)`。随后每个能量一列，列名为能量（eV）。最后是说明列，每行相同：`fixed_axis`、`fixed_value`、`definition` 和 `ratio`（仅掺杂、电场切片）、`background_files`、`signal`、`derivative_window`（仅二阶导数）。光谱是能还原同一单精度值的最短数字。较早的切片 CSV 列名不同，没有 `fixed_axis` 列。
- `megasweep_slices` 每行一条切片：`fixed_axis`、`fixed_value`、`unit`、`points`、`csv`、`png`、`csv_sha256`、`title`。`csv` 和 `png` 是同一文件夹里的文件名，用 `csv_sha256` 匹配文件。
- `fixed_axis`、`settings.json` 的 `fixed.name` 和 `varying.name`、切片的第一列列名，以及文件夹和文件名，都用报告 `slice_fixed_axis` 的写法：`BG`、`TG`、`doping`、`efield`。3d2407a 及更早导出的文件写作 `Doping`、`E-field`，文件夹名写作 `Efield`。
- SHG 的 `Angular` 和 `Polar` 是同一次分析的两种画法，`data_file` 相同。
- `data_file` 以后可能增加键，读取端忽略不认识的键。

**已有报告补绑定。** 新版 DPTK 首次启动时，给已发布但缺绑定的 PL、SHG 和 Megasweep 版本补上 `dat_sha256` 或 `data_file`，手动建立的报告也补。
图不重画，图片不重传，图和版本的其他内容不变，`revision` 只加 1。读取端须接受已有版本新增这两个键。已经写出的值不再改变。
PL 的 metadata 记有 DAT 摘要时，与实际文件不符就不补。原文件已删除或改动的图也不补。

### 发布前检查

以下任一情况都不发布新的 `report.json`，NAS 保留上一份有效报告，DPTK 提示原因：

- 没有结构图。
- 列出的测点缺少 `x` 或 `y`，或数值不在 `0–1` 内。
- 图 ID 重复，或不符合 1–128 位 ASCII 字母、数字、下划线和连字符。
- 某张图的版本数不在 1–256 内。
- 已发布的图缺失，或其已有版本的 `src`、`when`、`dat_sha256`、`data_file` 或顺序会改变。补上原来没有的绑定不算改变。

本地报告不受影响。

### 数据先到位，再发布报告

默认关闭，按报告启用。启用后，`report.json` 只在新版本引用的文件都完整到位后才前进：

```text
python -m core.report --nas-data DEVICE "NAS 上的实验目录"
```

- 检查对象是带有 `dat_sha256` 或 `data_file`，而 NAS 索引里还没有这一版本或这项绑定的版本。其余已发布的历史不检查，也不改动。
- 每个版本需要三个文件：DAT 的 SHA-256 等于 `dat_sha256`；metadata 列出对应的原始 PNG；该 PNG 的 SHA-256 等于 `src` 中的摘要。带 `data_file` 的版本同理，三个文件是 CSV 或工作簿、同组的设置 JSON 和 PNG。在报告里改过显示的 PL 图只查 DAT 和 metadata。
- PL、SHG 和 Megasweep 的文件若在导入后被删除或改动，不再等待，照常发布图和已登记的摘要，网站按未匹配处理。DR/R 仍然等待。
- 三个文件从本机一次读取并核对，在 NAS 上回读校验，再校验报告图片，最后原子替换 `report.json`。
- 任何一个文件未就绪时，整份新报告都不发布，保留上一份有效报告。未就绪每分钟重试一次；网络错误逐步延长，最长 15 分钟。程序重启后会从现有文件继续，不重传已到位的文件。
- 只处理 `Processed Data` 里已完成的结果。原始采集文件不读取、不上传，仍由备份任务按稳定期处理。

**与备份任务共用的规则。** 目标路径是 `<target>/<path>`。同名但内容不同时不覆盖，改存到 `<target>/_versions/<sha256>/<path>`。
两边都先按内容比较，用临时文件写完并校验后再改名；目标已存在时不替换。因此先到的一方有效，后到的一方只核对，不重传。
两边恰好同时开始时可能各传一次，但只会留下一份。

**交接清单。** 本机配置目录中的 `nas-handoff-<report_id>.json` 在传输前写入，原子更新，可以反复读取：

| 字段 | 含义 |
|---|---|
| `format`、`schema` | `dptk-nas-handoff`、`1` |
| `device`、`report_id`、`revision` | 等待发布的报告和修订号 |
| `state` | `pending` 或 `ready`。`ready` 只表示文件已到位，是否发布以 `report.json` 为准 |
| `uploader` | `dptk`：DPTK 上传。`backup`：DPTK 只检查，由备份任务上传 |
| `target` | NAS 上实验目录的上一级 |
| `files[]` | `path`、`sha256`、`size`、`state`，到位后还有实际位置 `remote`。`path` 相对于 `target`，也相对于本机实验目录的上一级 |
| `problems[]` | 未就绪的图或文件及原因 |

备份任务可以优先处理清单中 `pending` 的文件。加上 `--wait-for-backup` 后，DPTK 不上传，只等备份任务完成。
目录写成 `-` 可停用检查。

### 历史与隐藏

- 隐藏只影响 DPTK 本地显示。NAS 索引中已有的图保留原 `id`、位置和版本，仍继续更新。
- DPTK 用本地发布台账区分三种状态：已发布、确认未发布、历史未知。已发布状态按 `report_id` 和图 ID 长期保留。索引缺项本身不能证明从未发布，可用 NAS 上留存的 `report.json` 快照补充记录。
- 台账把“写入 NAS”和“网站已登记”分开记录。登记以服务器导出的凭证为准，按 `report_id`、图 ID 和版本位置对应。两者有其一即为曾发布；只写入、尚无登记凭证的版本交服务器补索引。凭证中的 `not_unique_in_manifest` 不否认登记。
- 图或版本换过 ID 时保留新旧键的双向对应，只供核对，不恢复，也不重复发布。
- 历史未知的隐藏图不发布，标记待核对。曾发布但已从索引消失的图不自动恢复：先排除换 ID，再核对。恢复需要完整原记录、版本顺序和可验证的原件，在隔离副本按原 ID 和原顺序验证并另行审核；不能只凭台账重建或覆盖当前版本。两者都不影响其他图发布。
- 普通平均和滚动平均都只追加。新旧按来源文件、测量时间和更正依据判定，平均次数和导出时间不能单独决定。
- 以下情况作为下一版追加：测量窗口的截止时间向前推进，包括次数变少（例如 12→8）；同一窗口补齐批次后重算；经确认剔除坏批次的更正；成员不变但重新出图。
- 窗口更早的结果只存 DPTK 本地。缺少来源或时间，或同一窗口少了批次却没有更正依据时，也只存本地并标记待核对。
- 与当前版本的 PNG、DAT、平均次数和成员完全相同的重试不追加。

### 待联调字段

下列字段**尚未发布**，真实报告暂不包含。服务端能校验并传给网页、联调通过后再启用。

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `figures[].continues_figure_id` | 字符串，可省略 | 续图所接的前一张图的 `id`。原图省略此键。 |

续图规则：

- 一张图满 256 个版本后，下一版本放进新图。新图使用独立 `id`，原图及其 ID、版本和历史链接都保留。
- 只有新的当前结果才开续图，迟到的旧结果和重试不开。
- 前一张图不在当前报告中时，无论从未发布还是历史未知，都省略此键，不改指更早的图。
- 只指向同一报告内直接相连的前一张图，该图须恰好有 256 个版本。多次续图时逐张相连，不跳到第一张。
- 每张图最多有一张续图，不得指向自己或形成循环。
- 前后两张图的产品、测点、角度、背景、宽度和系列一致，`drr_group` 启用后也保持不变。

### PL、SHG 和固定栅压字段

下列字段只写进自动建立的报告，都可省略，网站服务端从 v37 起接收。没有这个键表示未登记，不能当成 0，也不能推断。

已有的自动报告在新版 DPTK 首次启动后补上这些字段：`report.json` 重写一次，`revision` 只加 1（同时有新图或采集状态变化时仍合并为这一次）。
图的 `id`、`versions` 的数量、`src`、`when` 和 `dat_sha256` 都不变，图片和 DAT 不重传。之后再启动不再变化。
`shg_` 结果写进它所属的那个版本。原始 CSV 已移走或大小与保存时不同的图不补固定栅压。手动建立的报告不补。

同一测量的图共用现有的 `card`：PL 的 `Linear` 和 `Log`，SHG 的 `Angular` 和 `Polar`。重复测量的 `card` 不同。
DPTK 只写 `card`，网站内部的 `linked` 由它得出，同一 `card` 的图必须归到一起。

| `figures[]` 字段 | 类型 | 含义 | 省略 |
| --- | --- | --- | --- |
| `fixed_bg_v`、`fixed_tg_v` | 数字，V | 单栅扫描时固定的另一栅设定值，取自原始 CSV 的设定值列。两个不会同时出现 | 两栅都变、没有设定值列、来源不一致或读不出 |
| `excitation_nm` | 数字，nm | 激发波长 | 没有登记，或来源不一致 |
| `excitation_power_uw` | 数字，µW | 文件名里的标称激发功率，不是实测 | 没写、写了不止一个，或来源不一致 |
| `shg_planned_points`、`shg_missing_points` | 整数 | 计划的角度点数，和其中没测到的点数。`0` 表示确认测全 | 计划点数未知，两个一起省略 |

| `figures[].versions[]` 字段 | 类型 | 含义 | 省略 |
| --- | --- | --- | --- |
| `shg_fit_status` | 字符串 | `ok`、`no_peak`、`multiplier_unclear`、`poor_fit`（R² 低于 0.7）、`failed` 或 `off`，按开放字符串处理 | 旧版保存的图 |
| `shg_xc_deg` | 数字，度 | 第一个极大的角度，`0 ≤ x < 90`，已乘倍数并加偏移 | 没有可用角度 |
| `shg_xc_error_deg` | 数字，度 | 上一项的 1σ 误差 | 没有角度，或算不出 |
| `shg_r_squared` | 数字 | 拟合的 R²，可能为负 | 没有拟合 |
| `shg_angle_multiplier` | 数字 | 半波片倍数，通常为 `1`（出射侧）或 `2`（入射侧） | 没有定下来 |
| `shg_window_nm` | `[低, 高]`，nm | 积分窗口 | 没找到峰，或旧版保存的图 |
| `shg_twist_candidates_deg` | 两个数字，度 | 用户手动比较两份得到的两个可能转角，带正负号，相差 60，两个都要显示 | 不是比较图，或两份中有一份定不出角度。有转角的比较图一定带这个字段，网站据此与普通角度扫描区分 |
| `shg_twist_error_deg` | 数字，度 | 转角的 1σ 误差 | 没有转角，或算不出 |

`poor_fit` 仍带角度时是用户手动设定的，要标明不可靠。比较图的其他 `shg_` 字段写的是样品，不是参考。

## 全背景发布

字段兼容 schema 1，是可选项。启用前先确认站点能接收。用 `python -m core.report --all-backgrounds 器件名` 按报告单独启用后，发布全部有效的 BN、P、N 结果。每种背景的每个产品有独立且稳定的图 ID，`card` 只归并同一背景。未启用时输出不变。

| 字段 | 位置 | 含义 |
|---|---|---|
| `drr_group` | 图 | 同一次测量、同一角度的不同背景和产品共用。均值与单次测量不同组 |
| `drr_default` | 图，可省略 | DPTK 当前推荐。推荐背景的一张卡为 `true`，其他背景为 `false`，会随重新评选改变，不能缓存为固定值。省略表示没有推荐依据，不等于 `false` |
| `drr_is_average` | 版本 | 是否为多次测量的平均。次数未知时省略 |
| `drr_batch_ids` | 版本 | 该版本来源的采集批次 ID，去重。无法证明时省略 |

- 同一背景换用新的参考文件时，在原图追加版本。
- P/N 参考与测量角度不同的图保留历史，但省略 `drr_default`。整组只有这类图时，全组省略。
- 推荐背景另有重复保存的卡时，只有一张为 `true`，其余省略，同一背景不会同时出现 `true` 和 `false`。
- 缺少来源证据的旧图不带这些字段。
- `drr_residual`、`drr_quality`、`drr_gap_minutes` 仍暂缓。

## 自动建立的报告

DPTK 为新样品自动建立的报告仍是 schema 1，目录为 `<报告总目录>/<样品>/`，并启用全背景发布。
下列可选字段只写进这类报告。Megasweep 的二维图、切片和批次例外：手动建立的报告也写同样的字段，包括探测器和采集条件。手动报告的其他图不变。旧读取端忽略它们即可。

| 字段 | 位置 | 含义 |
|---|---|---|
| `map_placeholder` | 顶层，可省略 | `true` 表示 `map` 是“器件结构图未登记”的占位图。登记真实结构图后省略 |
| `detector` | 图，可省略 | `PIXIS`、`Andor InGaAs`、`InGaAs` 或 `Andor`，按开放字符串处理 |
| `center_wavelength_nm` | 图，可省略 | 中心波长，单位 nm |
| `integration_seconds` | 图，可省略 | 单次积分时间，单位 s |
| `accumulations` | 图，可省略 | 累计次数，整数 |
| `map_quantity` | Megasweep 二维图，可省略 | 画的量：`rc_energy`、`rc_p2p`、`rc_peak`、`intensity`、`peak`、`ibias` 或 `resistance` |
| `map_coordinates` | Megasweep 二维图，可省略 | `BG-TG` 或 `D-E`（掺杂–电场） |
| `energy_ev` | Megasweep 二维图，可省略 | 固定能量，单位 eV |
| `energy_range_ev` | Megasweep 二维图，可省略 | 能量范围 `[低, 高]`，单位 eV |
| `map_method` | `rc_p2p`、`rc_peak` 和 `peak`，可省略 | 取法。PL 峰能：`local_maximum` 表示只取 `energy_range_ev` 内的局部最高点，省略表示取整条光谱的最高点。峰峰值：`fixed_range`（能量范围内最高减最低）或 `tracked_peak`（只取跟踪到的峰）。峰位：`auto`、`peak`、`dip` 或 `tracked_peak`。缺少时按 `fixed_range` 或未知处理 |
| `map_feature` | 跟踪的峰位，可省略 | 图上显示的是 `peak`（峰）还是 `dip`（谷）。CSV 另有 `peak_energy_ev`、`dip_energy_ev` 两列，`shown` 列与此相同 |
| `map_baseline` | 跟踪的峰峰值，可省略 | `linear`：弱峰扣掉了局部直线本底。省略表示直接相减 |
| `peak_energy_ev` | `tracked_peak`，可省略 | 跟踪的是哪个峰：该峰最强处的能量，单位 eV |
| `lever_arm_ratio` | `D-E` 图，可省略 | 换算掺杂和电场所用的比值 r |
| `lever_arm_convention` | `D-E` 图，可省略 | `TG+rBG`：D = TG + r·BG，E = TG − r·BG。`rTG+BG`：D = r·TG + BG，E = r·TG − BG |
| `map_background` | 反射二维图和切片，可省略 | 参考谱：`N`、`P`、`BN` 或 `Custom` |
| `acquisition_id` | Megasweep 二维图和切片，可省略 | 同一次扫描的各张二维图、单条切片和切片批次相同，不透明字符串。两个探测器同时测的数据表也相同，用 `detector` 区分 |
| `full_spectrum` | `intensity`，可省略 | `true` 表示对全部通道积分，此时没有特定的峰。`energy_range_ev` 为整个光谱的范围 |
| `background_method` | PL 二维图、切片和批次，可省略 | 扣本底的办法：`dark_spectrum`（每条谱减同一条暗光谱）、`flat_percentile`（旧办法，每通道减同一个数）、`typed`（手动填写）或 `none`（没有扣）。省略表示未登记 |
| `background_version` | `dark_spectrum`，可省略 | 办法的版本，整数，目前为 1 |
| `background_spectra` | `dark_spectrum`，可省略 | 估计暗光谱所用的谱数 |
| `background_floor` | 同上及 `flat_percentile`、`typed`，可省略 | 暗光谱的 F 值，或每通道所减的数，单位 counts |
| `background_confidence` | `dark_spectrum`，可省略 | `normal`，或 `low`（完整的谱不足 20 条） |
| `log_scale` | Megasweep 二维图、切片和批次，可省略 | `true` 表示对数色阶，零和负值为灰色 |
| `cmap`、`vmin`、`vmax` | 同上，可省略 | 手动选择的配色和上下限。批次使用同一套色阶时，`vmin`、`vmax` 为共用上下限。省略表示自动 |
| `slice_fixed_axis`、`slice_fixed_unit` | 切片和批次 | 固定轴 `BG`、`TG`、`doping`、`efield` 或扫描列的原名，及其单位 |
| `slice_fixed_value` | 单条切片 | 固定值 |
| `slice_varying_axis`、`slice_varying_unit` | 切片和批次 | 变化轴及其单位，取值同上 |
| `slice_quantity` | 切片和批次 | `DRR`、`D2E`、`PL` 或 `PL_D2E` |
| `slice_count` | 批次 | 切片条数 |
| `slice_color_scale` | 批次 | `shared`（全部切片同一套）、`own`（每条各自）或 `manual`（手动） |
| `slice_batch_id`、`slice_batch_utc` | 批次 | 批次标识和导出时间（UTC） |
| `slice_batch_latest` | 批次 | 同一扫描、固定轴、数据种类和背景中，最新一批为 `true`，其余为 `false`，会随新导出改变 |
| `slice_movie`、`slice_movie_sha256` | 批次，可省略 | 同一文件夹里的 MP4 文件名及内容 SHA-256。视频生成失败时省略 |

- 探测器和采集条件只取自来源文件名，且全部来源一致时才写。`map_` 和能量字段取自随图保存的设置。缺少的键表示未登记，不能推断。
- 一次保存的 `BG-TG` 和 `D-E` 是两张独立的图，`energy_ev`（或 `energy_range_ev`）和 `map_background` 相同。
- 一次「Export all slices」每个轴登记成一条，`product` 为 `Slices`。`versions[].src` 是中间那条切片的图，`versions[].data_file` 指向目录表 `index.csv`，其中列出全部切片。单张切片图不逐条登记，未完成的批次也不登记。
- PL 切片 CSV 原有各列的名称、顺序和数值（原始 counts）不变，扣本底后的 counts 在最后的 `background_subtracted_<能量>` 列。图上画的是后者。按列名读取原有各列的程序照常工作。
- PL Auto Save 自动保存的切片批次和全谱总强度图与手动导出的登记方式相同，各为一条。
- 切片的 `energy_range_ev` 是图上的能量范围，`lever_arm_ratio` 和 `lever_arm_convention` 只在固定轴为 `doping` 或 `efield` 时出现。
- 升级前登记的条目不补这些字段。
- 同一次扫描的两个探测器是两份 DAT，各有独立的图 ID、`card` 和 `drr_group`，不要合并。
- 没有实测背景时，Self First 和 Self Last 是同一 `drr_group` 里的两张图，`drr_background` 分别为 `First` 和 `Last`。
- 首次登记前，DPTK 按样品编号检查总目录：`YZ900`、`YZD900` 和 `D900` 视为同一样品。已有报告、无法读取的
  `report.json` 或来历不明的文件都会使 DPTK 停止发布，不改动该目录。
- 写入顺序是 `images/`，然后 `report.json`，最后可选的 `index.html`。`report.json` 原子替换，它出现或 `revision`
  增大才表示一次发布完成。以 `.` 开头的文件是临时文件或锁。后台两次发布一般至少相隔 3 分钟，
  关闭或重新打开 DPTK 时可能更短。

### 切片批次示例

以下为虚构数据，只列出批次特有的字段。

```json
{
  "product": "Slices",
  "title": "fixed_doping_DRR_P",
  "acquisition_id": "3f0c5a1e9b7d4c2688aa01d2",
  "slice_fixed_axis": "doping",
  "slice_fixed_unit": "V",
  "slice_varying_axis": "efield",
  "slice_varying_unit": "V",
  "slice_quantity": "DRR",
  "slice_count": 61,
  "slice_color_scale": "shared",
  "vmin": -0.12,
  "vmax": 0.12,
  "map_background": "P",
  "energy_range_ev": [1.55, 1.95],
  "lever_arm_ratio": 0.93,
  "lever_arm_convention": "TG+rBG",
  "slice_batch_id": "9d2b6f40c1e85a7733be90f4",
  "slice_batch_utc": "2026-01-05T12:30:00+00:00",
  "slice_batch_latest": true,
  "slice_movie": "fixed_doping_DRR.mp4",
  "slice_movie_sha256": "89abcdef0123456789abcdef0123456789abcdef0123456789abcdef01234567",
  "versions": [{
    "src": "images/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef.png",
    "when": "2026-01-05T12:31:00+00:00",
    "data_file": {
      "format": "csv",
      "content": "megasweep_slices",
      "name": "index.csv",
      "sha256": "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210",
      "size_bytes": 9120
    }
  }]
}
```

### 最小示例

```json
{
  "format": "dptk-report",
  "schema": 1,
  "report_id": "0123456789abcdef0123456789abcdef",
  "device": "DEMO",
  "title": "DEMO Report",
  "description": "",
  "revision": 1,
  "map": "images/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef.png",
  "sections": [],
  "points": [],
  "zh": {},
  "figures": []
}
```

## 采集状态

- [measurement.py](../../core/report/measurement.py) 只检查实验根目录及 `Initial Data`、`Initial Data/REF`、`Initial Data/PL` 下的 `*.experiment.metadata.json` 运行级元数据，匹配该报告器件，以 `experiment_id` 和 `run_id` 对同一器件的副本去重，再按带时区的 `started_utc` 选唯一的最近一轮。元数据的路径和运行标识留在采集端。
- 明确标为 `running` 且无 `completed_utc` 才发布 `running`。只有 `status=completed`、`completed_utc` 有效且不早于 `started_utc`，才发布 `finished`。存在 `result.status` 时，值须与顶层一致。失败、取消、冲突、最近一轮不唯一、另有未结束运行或无法判断时省略。文件修改时间、分析结果导入、DPTK 后台状态和 NAS 复制进度都无法确认采集状态。若采集程序异常退出并留下唯一一份仍标成 `running` 的元数据，DPTK 无从确认进程是否还在运行。需要采集端写入可靠终态，不使用超时猜测。
- 状态单独变化也会推进报告 `revision`，包括从已知状态变为省略。`synced_utc` 仍记录数据导入时间。`render._page_data()` 也传递有效状态，现有 HTML 页面交互和显示保持原样。兼容早期 schema 1 时，将缺失或未知的状态值视为未知。

### 新增字段所在位置

公开 JSON 本次只增加可选的顶层 `status`。以下字段不属于网站数据契约。

| 文件 | 字段路径 | 类型和取值 |
| --- | --- | --- |
| 本机 `report-links.json` | `reports.<report_id>.nas.publish_html` | 可选布尔值，缺省或 `true` 启用，`false` 停用。 |
| 本机 `report-links.json` | `reports.<report_id>.nas.site_url` | 可选 HTTP(S) 入口字符串，无用户信息或片段。缺省使用应用内置入口。 |
| 本机 `report-background-status.json` | `reports.<report_id>.nas.html_status` | 尚未发布时为空串，之后取 `updated`、`unchanged`、`disabled`、`skipped` 或 `failed`。 |
| 本地报告 `catalog.json` | `status` | 可选，取值与同一修订公开的 `status` 相同。 |
| 本地报告 `catalog.json` | `public_text_version` | 内部整数标记，当前为 `1`，旧报告可能没有。公开过滤规则变化时用于一次性迁移。 |

只清理发布副本中的可识别路径、网址和常见凭据文本，保留本机原始编排。多行说明和翻译去除实验相对路径行后仍可保留其余说明。自动筛选不能识别任意形式的敏感内容，公开之前仍需审阅备注。旧版已经发布的文件不会因本地升级而被删除。

## 模板依赖、离线和回退

当前查看器在浏览器运行内联 JavaScript 和 CSS，无 CDN 或外部前端框架。桌面交互所需的同级 `.assets` 和回环服务仅用于本地交互报告。NAS 只读查看器只需要经过验证的模型和相对 PNG 路径，网站部署产物可以不携带 DPTK 或 Python。现有脚本的 CSP 哈希绑定可执行脚本，注入 JSON 时应保持脚本字节不变。如嵌入同源页面，只读查看器可发送 `dptk-select` 事件，包含 `device`、`revision`、图 `id`、零基 `version` 和 `range`（`focus` 或 `full`）。匹配数值数据时，再从对应修订、图及版本的 JSON 查找 `dat_sha256`。

### 源码版的本地模板

测量地图直接复用 NAS 的 atlas.js、conditions.js 和 browse.js。按测点和类型进入实验条件与图卡。DRR 与 D2E 共用入口，在图卡中切换。偏振对照按中心波长区分，同条件下优先显示已完成且平均次数较多的结果。可从详细信息查看原组和其他记录。章节导航、锚点、历史版本及公开 JSON 不因地图升级而改变。

v17 沿用共享模板的重画图归并和中心波长规则。同组内标题、图注、条件一致且只有一项精确关联数据时，纯图片重画图可作为该项的附加视图。DPTK 离线投影不提供 NAS 文件索引，不会为了归并而构造数据关联。DRR、D2E 和 REF 优先采用实测光谱窗口。仅从符合规则的裸波长推断时显示“按文件名”。波长后带功率的激发线以及 PL、VP 的裸波长不用于该推断。

本地适配支持 v17。由站点维护者提供已审核的离线 ZIP。在本机环境中设置
DPTK_REPORT_TEMPLATE_ZIP 和 DPTK_REPORT_TEMPLATE_SHA256，分别指向本机 ZIP 的绝对路径
和从可信渠道独立取得的 SHA-256。DPTK 校验 ZIP，再从中读取四个离线运行资源。NAS 交接目录只用于版本检查。
首次生成及报告有更新时，若模板缺失、校验失败或不兼容，DPTK 使用内置查看器。

仅更换模板时，DPTK 原子重建本地 HTML。`report_id`、`revision`、`synced_utc` 和公开 JSON 均不变。自动更新启用时启动检查可迁移旧页面。手动可用 **Refresh layout**。新模板缺失、校验失败或不兼容时，无内容变化的自动检查保留已有完整页面。需要写入新内容时使用内置经典模板。缺失采集记录仅省略单项信息。原有的冲突检测和外部修改保护继续生效。

以下字段只用于本地，不扩展 `report.json`。网页数据在两个不可执行的 JSON 节点中。`model` 保留原有回编信息。`nas-data` 不包含端口、回编令牌、实验路径或原始数据。

| 位置 | 含义及值 |
| --- | --- |
| 私有 `catalog.json` 顶层 `gate_sections_version` | 可选整数。省略表示未启用，`1` 保留原有标题引用，`2` 为自动章启用锚点。 |
| 私有 `catalog.json` 顶层 `card_aliases` | 可选对象。编辑测点时若图卡成员完全相同，保存新算出的标识到既有标识的对应关系，保留已有链接。 |
| 私有 `catalog.json` 顶层 `html_template` | 可选字符串。当前为 `nas-v17+local.1`。经典模板省略。 |
| 本地 HTML 的 `body[data-template]` | 统一模板版本，同上。 |
| `nas-data.index` 和 `nas-data.device` | NAS 交接包的 INDEX 和 DEVICE 对象。本地只含当前器件。按单个图号、版本和图像分别计数。 |
| `nas-data.device.sections[].items[].acquisition` | 可选对象。仅由相同器件、实验、运行、文件事件及唯一 CSV 基名确认，歧义或来源不明时省略。当前平均图还需核实全部输入的名称与原成员摘要，且所有采集均已完成并属于同一批次。未证实的历史平均图不继承最新批次。 |
| `acquisition.start`、`acquisition.end` | ISO 8601 UTC 字符串。开始时间必需，结束时间可选。若日志中有唯一且有效的批次开始时间，`start` 供统一模板显示该时间，其他情况保留已验证的文件开始时间。 |
| `nas-data.device.sections[].items[].measurementStartUtc` | 可选 UTC 字符串。显示批次时间时保留该 CSV 或已证实的整组平均输入中的最早采集时间。 |
| `acquisition.batch`、`acquisition.status` | 不透明批次字符串及文件状态 `running`、`completed`、`failed`、`cancelled`。顶层报告状态仍仅用 `running` 或 `finished`，无法确定则省略。 |

### 共享模板与版本提示

测量地图的行列、测点结构、条件筛选与偏振排列沿用 NAS 的 `app.js` 和 `app.css`。用清单中 `runtime_sources_in_order` 指示的顺序以换行符合并源文件，结果须与四份离线资源一致。组名取自报告章节。原始文件名保持不变，中心波长、单次积分、累计、RotIn、RotOut 和显式通道由共享模板识别。没有证据时保留角度。DPTK 的本地图卡检索只筛选独立索引。它不修改测量地图、章节、历史或偏振配对。

Qt Quick 启动后在后台只读检查交接目录。手动入口为 **Help → Check NAS Report Template for Updates…**。交接目录优先取设置 `reports/handoff_directory`，其次为环境变量 `DPTK_REPORT_HANDOFF_DIR`。未配置时跳过启动检查。仅执行源码树中的 `check_update.py`。版本检查的总时限为 10 秒。发现新版时核对字节数及 SHA-256，只显示版本和变更摘要。超时、离线、清单或包校验失败均保留本地模板。

### 可选的后续独立更新机制

这一部分是下一阶段设计。源码版当前直接读取随源码提供的模板，目前只提示版本，不自动安装。

1. NAS 项目维护同一份展示源码，按版本打包为自包含的 HTML、CSS、JS。发布清单记录模板版本、支持的报告 schema、可用运行模式和文件 SHA-256。用受信任的发行包或签名清单验证来源，模板版本独立于数据 `revision`。
2. 站点可以单独提供验证过的离线模板。每个版本在本机应用数据目录的 `templates/<版本>/` 独立存放。只接受来自可信发布流程的包，禁止从实验目录、报告 JSON 或共享目录直接执行模板脚本。离线打开报告时无需获取清单或联系 NAS。
3. 在 `render_html()` 与 `_document()` 之间增加模板加载入口，按当前运行模式选择兼容版本。DPTK 继续负责组装数据和注入图片解析方式。本地交互版使用同级资源并按需接入本机编辑服务，单文件版内嵌图片，网站和 NAS 静态版使用相对路径。仅本地交互版允许传递编辑令牌及本机端口。
4. 在独立暂存目录校验完整性、schema、模式和唯一数据占位符。用包含中文、特殊字符、历史图、完整范围、缺失状态和离线图片的样例验证渲染。数据只进入非可执行的 JSON 节点，转义字面量 `<`，按最终脚本内容生成 CSP 哈希。验证通过后原子切换本机当前版本指针，保留上一版。
5. 离线加载依次尝试当前已验证版、上一可用版、安装包内置版。生成的 HTML 包含所需脚本与样式，旧报告保持独立可读。新页面先在同目录写临时文件并验证，失败时保留上一次成功的 HTML 和图片。模板故障不应改动报告数据或触发报告版本递增。

- **网络中断。** DPTK 本地报告可用时照常打开，也可提前导出单文件离线查看。NAS 可继续展示其最后一次成功验证的 JSON 和关联图片。新图传输失败后保留旧索引，恢复连接后重试已登记的发布。未引用的旧图留存是正常现象。
- **模板升级失败。** 保留上一版已验证模板和当前数据。只有新模板验证及样例渲染都成功才原子切换。新模板不兼容或发现运行问题时切回已验证模板，当前 JSON 发布继续进行。
- **数据异常或不支持的 schema。** NAS 保留最后一次通过验证的报告快照及图片并标记陈旧。只读页可独立回退到与该数据修订配套的旧页面。恢复生产者时依照报告身份和递增修订规则重新发布，避免覆盖当前 NAS 索引为旧修订。可选静态页的修订可能滞后，网站以经过验证的 JSON 为准。

代码核对点见 [test_report_public.py](../../tests/test_report_public.py)、[test_report_nas.py](../../tests/test_report_nas.py) 和 [test_report_render.py](../../tests/test_report_render.py)。接入前核对采集侧对器件和运行 ID 的填写方式、网站入口对器件 URL 片段的处理，以及已部署查看器的版本和同源嵌入方式。
