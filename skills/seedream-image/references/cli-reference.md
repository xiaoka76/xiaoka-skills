# CLI 参数与接口细节（低频参考）

本文件承接 `SKILL.md` 里不必每次都读的细节：安装方式、端点套餐、多模型规格对比、各子命令完整参数、分辨率像素表、
参考图约束、精细图层拆分与富文本 OCR、`mark` 的绘制规则、`--optimize`、编辑模板匹配、提示词自查。

> 所有默认值以当前 CLI（v3.1.0）的 `--help` 与实际代码为准。

---

## 一、安装

```bash
# ① 安装为全局工具（推荐）
cd skills/seedream-image && uv tool install . && seedream --help

# ② 用 uv run 直接运行
cd skills/seedream-image && uv run seedream --help

# ③ 安装依赖后在项目中使用
cd skills/seedream-image && pip install -e . && seedream --help
```

依赖：`Pillow`（用于 `mark` 绘制与参考图尺寸校验）；要求 Python ≥ 3.11。

---

## 二、环境变量、端点与模型选择

| 变量 | 说明 |
|------|------|
| `ARK_API_KEY` | **必填**。读取优先级：`ARK_API_KEY` > `MODEL_IMAGE_API_KEY` > `MODEL_AGENT_API_KEY` |
| `ARK_BASE_URL` | 可选。优先级：`ARK_BASE_URL` > `MODEL_IMAGE_API_BASE` > 默认 `https://ark.cn-beijing.volces.com/api/v3`。请求发往 `{Base URL}/images/generations` |
| `SEEDREAM_MODEL` | 可选。默认模型标识（优先级：命令行 `--model` > `SEEDREAM_MODEL` > 默认 `5.5`） |
| `SEEDREAM_HOME` | 可选。生成记录存放根目录；不设置时为**当前工作目录**下的 `.seedream/`（每个 agent/项目天然隔离） |

**端点按套餐区分，Key 与端点必须匹配**（火山方舟三套前缀）：

| 套餐 | Base URL | 说明 |
|------|----------|------|
| 按量后付费 | `https://ark.cn-beijing.volces.com/api/v3` | 默认 |
| coding plan | `https://ark.cn-beijing.volces.com/api/coding/v3` | 无图像接口，传入会被**自动归一到** `/api/v3` |
| agent plan | `https://ark.cn-beijing.volces.com/api/plan/v3` | 支持本技能模型，图像用量计入套餐「图像/视频生成」额度 |

> ⚠️ agent plan 的 Key 打默认 `/api/v3` 会返回 401（反之亦然）；换套餐时 Base URL 与 Key 要一起换。

### 多模型对照表

可通过 `--model` / `-m` 或 `SEEDREAM_MODEL` 传入短别名、完整 Model ID（含同系列新日期快照）或自定义推理接入点 `ep-...`：

| 规格项 | `5.5`（默认） | `5.0-pro`（别名 `5.0`/`pro`） | `5.0-flash`（别名 `flash`） | `ep-...` 接入点 |
|--------|--------------|------------------------------|----------------------------|-----------------|
| Model ID | `doubao-seedream-5-5-261028` | `doubao-seedream-5-0-pro-260628` | `doubao-seedream-5-0-flash-260915` | 原样透传 `ep-...` |
| 文生 RGBA 透明图 | ✅ 支持 | ❌ 本地拦截 | ❌ 本地拦截 | 放行交由服务端判断 |
| 图生 RGBA 透明图 | ✅ 1~10 张参考图，无需带 alpha（支持 JPG） | 仅 1 张带 alpha 的参考图 | 仅 1 张带 alpha 的参考图 | 放行交由服务端判断 |
| `--background` 可选值 | `opaque` / `transparent` / `auto` | `opaque` / `transparent` | `opaque` / `transparent` | `opaque` / `transparent` / `auto` |
| 图层拆分最大输出 | 1 底图 + **最多 99 层**（`--max-images 2~100`，默认 30） | 1 底图 + 最多 16 层（不支持 `--max-images`） | 1 底图 + 最多 16 层（不支持 `--max-images`） | 显式传参时下发 |
| 规整文字富文本 OCR | ✅ 默认开启 `--ocr`（可用 `--no-ocr` 关） | ❌ 不支持 | ❌ 不支持 | 显式传 `--ocr` 时下发 |
| 自定义 `宽x高` 像素上限 | `8,294,400`（`2880x2880` / `3840x2160` 4K） | `4,624,220`（`2048x2048x1.1025`） | `4,624,220`（`2048x2048x1.1025`） | `8,294,400` |
| `--optimize` 可选值 | `standard` | `standard` / `fast` | `standard` | `standard` / `fast` |
| 默认账号限流参考 | 50 IPM | 500 IPM | 500 IPM | 取决于接入点配置 |

---

## 三、子命令完整参数

四个生成子命令：`draw` / `edit` / `split` / `cutout`。

| 参数 | draw | edit | split | cutout | 默认 |
|------|:----:|:----:|:-----:|:------:|------|
| 位置参数 | `{prompt}` | `{prompt}` | `{image}` | `{images}...` | — |
| `--images`（可多次） | — | ✅ 必填（≤10 张） | — | —（直接用位置参数传 1~10 张） | — |
| `--prompt` / `-p` | — | — | 可选 | 可选 | split 无；cutout 按单图/多图内置提取指令 |
| `--model` / `-m` | ✅ | ✅ | ✅ | ✅ | `5.5`（或 `$SEEDREAM_MODEL`） |
| `--size` / `-s` | ✅ | ✅ | ✅ | ✅ | `2K`（split 为 `auto`） |
| `--format`（`png`/`jpeg`） | ✅ | ✅ | ✅（只作用于底图） | ❌ **无此选项** | `opaque` 下 `jpeg`；`transparent`/`auto` 自动切 `png`；`split` 底图 `png` |
| `--background` / `-b` | ✅ | ✅ | ❌（禁止传，自动透明图层） | 固定 `transparent` | `opaque` |
| `--max-images`（`2~100`） | — | — | ✅（仅 5.5） | — | 接口默认 `30` |
| `--ocr` / `--no-ocr` | — | — | ✅（仅 5.5） | — | 5.5 默认开启 `--ocr` |
| `--watermark` | ✅ | ✅ | ✅ | ✅ | 关闭 |
| `--optimize` | ✅ | ✅ | ✅ | ✅ | `standard`（`fast` 仅 `5.0-pro`） |
| `--timeout` / `-t` | ✅ | ✅ | ✅ | ✅ | `300` |

> `cutout` 的输出**恒为 png**（透明通道不能存 jpeg），因此 CLI 不暴露 `--format`，从源头避免误用。
>
> `draw` / `edit` 在常规 `--background opaque` 下默认输出 **`jpeg`**（体积小、可直接查看与发送）；
> 当切换 `--background transparent` 或 `auto` 且未显式指定 `--format` 时，CLI **自动切换为 `png`**。
> 多轮连续编辑场景推荐传 `--format png` 保持 `--background opaque`，避免有损重压缩并获得最佳一致性。

记录类子命令：

| 命令 | 参数 | 默认 |
|------|------|------|
| `seedream ls` | `--limit`/`-n`、`--all`（附带 v2 遗留目录，只读不迁移）、`--json` | `-n 20` |
| `seedream show [ref]` | `ref` = 任务 id 或 `last`；`--json` | `last` |
| `seedream replay [ref]` | `--run`（真跑）、`--model`/`-m`（跨模型对比复现）、`--timeout`/`-t` | 预演（不扣额度） |

---

## 四、分辨率

**图片生成场景**（draw/edit/cutout）：档位 `1K` / `1.5K` / `2K`（推荐），或自定义 `宽x高`，**不可混用**。

**图层拆分场景**（split）：**仅档位** `1K`/`1.5K`/`2K`/`auto`，不支持自定义宽x高。

档位在不同宽高比下的实际像素值（5.5 / 5.0 系列通用）：

| 分辨率 | 1:1 | 4:3 | 3:4 | 16:9 | 9:16 | 3:2 | 2:3 | 21:9 |
|--------|-----|-----|-----|------|------|-----|-----|------|
| 1K | 1024x1024 | 1152x864 | 864x1152 | 1424x800 | 800x1424 | 1248x832 | 832x1248 | 1568x672 |
| 1.5K | 1536x1536 | 1792x1344 | 1344x1792 | 2048x1152 | 1152x2048 | 1872x1248 | 1248x1872 | 2352x1008 |
| 2K | 2048x2048 | 2368x1776 | 1776x2368 | 2816x1584 | 1584x2816 | 2496x1664 | 1664x2496 | 3136x1344 |

- 档位模式下，宽高比用自然语言写进 prompt（如 `--size 2K` 配合 prompt 写"宽高比 16:9"）。
- `1.5K` 与 `1K` 价格相同、画质更优，性价比档位优先选 `1.5K`。
- 自定义像素（需同时满足总像素与宽高比 `[1/16, 16]`）：
  - **Seedream 5.5**：总像素 `[921600, 8294400]`（`1280x720` ~ `2880x2880`；16:9 最高支持 **`3840x2160`** 4K UHD-1 标准）。
  - **Seedream 5.0 Pro / Flash**：总像素 `[921600, 4624220]`（`1280x720` ~ `2048x2048x1.1025`）。

**图层拆分 `auto` 适配规则**：

- 原始尺寸落在 `[921600, 4624220]` 总像素区间内 → 按**原尺寸**输出，各自保持原宽高比
- 原始尺寸**小于 1K** → 按 **1K** 输出
- 原始尺寸**大于 2K** → 按 **2K** 输出

---

## 五、参考图约束

单张参考图必须同时满足：

| 约束项 | 要求 |
|--------|------|
| 格式 | `jpeg`、`png`、`webp`、`bmp`、`tiff`、`gif`、`heic`、`heif` |
| 宽高比（宽/高） | `[1/16, 16]` |
| 宽高长度 | 均 **> 14 px** |
| 大小 | ≤ 30 MB |
| 总像素（宽×高） | `[196, 6000×6000]`（196 ~ 3600 万） |

- 张数：图片生成场景最多 **10 张**；图层拆分场景**仅 1 张**，且格式仅 `png`/`jpeg`、总像素 `[512×512, 6000×6000]`。
- 本地路径会在发请求前校验；超限时给出可执行的等比缩放/放大建议，**不会自动改图**。

---

## 六、图层拆分产出、图层还原与富文本 OCR

命令行会打印底图、图层数量、每个图层的 `z_index` / 名称 / **原图像素 bbox** / **可直接写进 prompt 的 `<bbox>` 标签**，以及规整文字图层的 **OCR 摘要**；完整信息落在 `run.json`。

### 图层还原公式

1. 把 `z_index = 0` 的对象（底图）作为画布背景（尺寸 `bbox_base_size`）
2. 其余图层按 `z_index` 从小到大依次叠放
3. 使用底图坐标系 `bbox_base = [left, top, right, bottom]` 放置图层：

```
x = left, y = top, w = right - left, h = bottom - top
将图层缩放到 w×h，放到底图的 (x, y)
```

> `run.json` 给两套像素坐标：`bbox_base` + `bbox_base_size` 为**底图坐标系**（还原/重组用）；`bbox_pixel` / `prompt_fragment` 为**原输入图坐标系**（写进 prompt 继续编辑用）。

### 富文本 OCR（Seedream 5.5 `--ocr`）

仅**规整文字图层**返回 `text_recognition`（底图、非文字图层、艺术字/手写体为 `null`）：

- `text`：图层完整纯文本，按从上到下、从左到右排列，行间 `\n` 分隔
- `lines[]`：逐行信息
  - `bbox_base`：该行文字在输出底图坐标系中的像素框 `[left, top, right, bottom]`（已剥离接口原始 `0~1000` `normalized`，防止坐标口径混淆）
  - `bbox_pixel`：换算回原输入图坐标系的像素框 `[left, top, right, bottom]`
  - `runs[]`：行内同样式片段，含 `text` 与 8 项近似视觉样式 `style`：
    - `similar_font_family`（最相似字体名，无法识别时为 `"unknown"`）
    - `foreground_color`（大写 `#RRGGBB`）
    - `bold` / `italic` / `underline` / `strikethrough` / `shadow` / `translucent`（布尔值）

> **限流提示**：Seedream 5.5 图层拆分按 `--max-images`（未传时默认 `30`）预扣 IPM，生成结束后返还多余额度；5.5 默认账号限流为 **50 IPM**，若只需拆少量核心元素建议显式调小 `--max-images`（如 `--max-images 15`）。

---

## 七、标记预览 `mark`

```bash
seedream mark <图> [--point x,y[:标签]] [--box x1,y1,x2,y2[:标签]] [--grid/--no-grid] [--plain] [-o 路径] [--max-edge N] [--json]
```

| 参数 | 说明 | 默认 |
|------|------|------|
| `<图片>`（位置参数） | 原图路径（**不支持 URL**，先下载到本地） | 必填 |
| `--point x,y[:标签]` | 点选坐标（像素，可多次指定） | — |
| `--box x1,y1,x2,y2[:标签]` | 框选坐标（像素，可多次指定） | — |
| `--grid` / `--no-grid` | 预览图是否叠加坐标网格 | 开启 |
| `--plain` | **提交模式**：输出纯标记图（无网格/无文字），**默认严格原图尺寸**，可直接作参考图传给模型；要控体积再显式加 `--max-edge` | 关闭 |
| `--out` / `-o` | 输出路径（后缀决定格式：`.jpg` 默认，`.png` 无损） | `<数据根>/mark/<id>.jpg` |
| `--max-edge` | 输出最长边上限；`0` = 强制原始尺寸且不降档 | 预览模式自动，提交模式 `0` |
| `--json` | 以 JSON 输出结果 | 关闭 |

- 刻度数字位于图片上方与左侧的留白区，**始终是原图像素**（含边界值 `x=图片宽`、`y=图片高`）。
- 预览模式产物达 **2MB** 时自动降档重渲染；`--plain` 提交模式默认保持严格原图尺寸。

---

## 八、提示词优化模式（`--optimize`）

| 模式 | 说明 | 支持模型 |
|------|------|----------|
| `standard` | 标准模式（默认），质量更高 | `5.5`、`5.0-pro`、`5.0-flash` |
| `fast` | 快速模式，耗时更短 | **仅 `5.0-pro`**（在 `5.5` / `5.0-flash` 下传 `fast` 会被本地拦下） |

对时延敏感时，可用 `--model 5.0-pro --optimize fast` 或切换 `--model 5.0-flash`。

---

## 九、编辑模板匹配

按用户的编辑意图关键词匹配模板，把模板结构套进 `seedream edit` 的指令：

| 用户意图关键词 | 匹配模板 |
|---------------|---------|
| "换成" / "替换为" / "改成" | `editing-workflows/local-object-replacement.md` |
| "去掉" / "移除" / "删除" / "去除" | `editing-workflows/object-removal.md` |
| "换背景" | `editing-workflows/background-replacement.md` |
| "换发型" / "换衣服" / "化妆" | `editing-workflows/portrait-local-edit.md` |
| "精修" / "质感" / "锐化" | `editing-workflows/product-retouching.md` |

---

## 十、文生图 prompt 自查（反例）

文生图 prompt 必须覆盖 6 维度（主体 / 场景 / 风格 / 光影 / 构图 / 质量），不得生成一句话简短 prompt：

| 错误示例 | 问题 |
|----------|------|
| `"一只猫"` | 只有主体，无场景、风格、光影、构图、质量词 |
| `"美丽的风景"` | 过于笼统，无任何具体细节 |
| `"科技风海报"` | 只有风格意向，无主体、场景、构图 |
| `"一个穿西装的商务人士"` | 缺少场景、光影、风格、构图描述 |

合格示例：

```
"黄昏时分的赛博朋克茶馆，雨水顺着发光的霓虹窗户流下。屋内，一位银发少女坐在窗边，捧着一杯热茶。
窗外，全息龙形灯笼在雨街上漂浮。暖黄灯光自右侧打入，湿地面反着霓虹，中景构图。"
```
