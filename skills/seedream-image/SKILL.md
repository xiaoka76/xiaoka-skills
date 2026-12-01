---
name: seedream-image
description: Seedream 5.5 / 5.0 图像生成技能（默认 Seedream 5.5）。支持文生图 / 图生图 / 多轮一致编辑 / 原生 RGBA 透明背景生成（文生透明图、任意无透明通道或多参考图抠图）/ 交互编辑（<point>/<bbox> 像素坐标定位）/ 精细图层拆分（1 底图 + 最多 99 个透明图层 + 规整文字富文本 OCR）。每次生成自动保存完整记录（模型、提示词、参考图副本、参数、产物与 OCR 数据），可查询、可跨模型复现。内置 17 类 93 个提示词模板。使用该技能时：用户想画图、生成图片、改图、连续多轮修图、做海报/UI/产品图/插画/角色/地图/信息图/分镜/贴纸图标，或需要把设计稿拆成可编辑图层与提取文字样式 / 抠出透明背景素材。
license: MIT
tags: ["image-generation", "seedream-5.5", "seedream-5.0-pro", "seedream", "volcengine", "text-to-image", "image-to-image", "native-rgba", "interactive-edit", "layer-decomposition", "rich-text-ocr", "transparent-background", "local-save", "reproducible", "cli"]
version: 3.1.0
---

# Seedream 5.5 / 5.0 图像生成

默认模型：**Seedream 5.5**（`doubao-seedream-5-5-261028`），可通过 `--model` / `-m` 或 `$SEEDREAM_MODEL` 切换 `5.0-pro`（`doubao-seedream-5-0-pro-260628`）、`5.0-flash`（`doubao-seedream-5-0-flash-260915`）或火山方舟接入点 `ep-...`。
支持文生图 / 图生图 / 多轮一致编辑 / 原生 RGBA 透明背景 / 交互编辑 / 精细图层拆分与富文本 OCR。每次生成都会在数据根目录落地一条完整记录，任何产物都能追回来源并一键复现。不支持组图（`sequential_image_generation`）与流式输出。

> 参考文档：[`references/cli-reference.md`](references/cli-reference.md)（安装/端点/模型差异全表/分辨率像素表/参考图约束/`mark` 与 OCR 细节）
> · [`references/run-format.md`](references/run-format.md)（记录与 OCR 字段）
> · [`references/prompt-guide.md`](references/prompt-guide.md)（官方 5 条硬要求 + 各场景范例）
> · [`references/prompt-writing.md`](references/prompt-writing.md)（模板方法论）
> · [`references/README.md`](references/README.md)（17 类 93 个模板索引）

## 模型选择与能力差异

| 维度 | `5.5`（默认） | `5.0-pro` | `5.0-flash` |
|------|--------------|-----------|-------------|
| Model ID | `doubao-seedream-5-5-261028` | `doubao-seedream-5-0-pro-260628` | `doubao-seedream-5-0-flash-260915` |
| 原生 RGBA 透明图 | **文生图 + 1~10 张任意格式参考图**（JPG 可直接抠图） | 仅 1 张带 alpha 的 PNG 参考图 | 仅 1 张带 alpha 的 PNG 参考图 |
| 图层拆分上限 | 1 底图 + **最多 99 层**（`--max-images 2~100`，默认 30） | 1 底图 + 最多 16 层 | 1 底图 + 最多 16 层 |
| 规整文字富文本 OCR | **支持**（`split` 默认开启 `--ocr`） | — | — |
| 自定义 `宽x高` 上限 | `2880x2880`（829 万像素，支持 **4K `3840x2160`**） | `2048x2048x1.1025`（462 万像素） | `2048x2048x1.1025`（462 万像素） |
| `--background` | `opaque` / `transparent` / `auto` | `opaque` / `transparent` | `opaque` / `transparent` |
| `--optimize` | `standard` | `standard` / `fast` | `standard` |
| 默认限流参考 | 50 IPM | 500 IPM | 500 IPM |

## 四个生成子命令

| 命令 | 用途 |
|------|------|
| `seedream draw "<提示词>"` | 文生图（5.5 加 `--background transparent` 可直接生成透明 PNG 贴纸/图标） |
| `seedream edit "<指令>" --images <图…>` | 图生图 / 交互编辑 / 多轮一致编辑（`--images` 必填，最多 10 张） |
| `seedream split <图>` | 图层拆分（5.5 最多 99 层 + 默认开启规整文字富文本 OCR） |
| `seedream cutout <图…>` | 透明背景素材（恒输出 png；5.5 支持 JPG 等无透明通道图及 1~10 张多图提取） |

外加 `seedream mark`（标记预览 / 坐标标签）与 `seedream ls` / `show` / `replay`（记录查询与跨模型复现）。

关键参数（完整表见 [`references/cli-reference.md`](references/cli-reference.md)）：

| 参数 | 默认 | 说明 |
|------|------|------|
| `--model` / `-m` | `5.5` | `5.5` / `5.0-pro` / `5.0-flash` / `ep-...`（也可设 `$SEEDREAM_MODEL`） |
| `--size` / `-s` | `2K`（`split` 为 `auto`） | `1K` / `1.5K` / `2K`；draw/edit/cutout 另支持 `宽x高`，`split` 仅档位 + `auto` |
| `--format` | `jpeg`（`split` 或透明/自动背景为 `png`） | `png` / `jpeg`；`draw`/`edit` 选 `--background transparent\|auto` 时自动切 `png`；**`cutout` 无此选项** |
| `--background` / `-b` | `opaque` | 仅 `draw` / `edit`：`opaque` / `transparent` / `auto`（`auto` 仅 5.5） |
| `--max-images` | 接口默认 `30` | 仅 `split`（5.5）：`2~100`（含底图），**按该值预扣 IPM**，值越大拆分越细 |
| `--ocr` / `--no-ocr` | 5.5 默认开启 | 仅 `split`（5.5）：为规整文字图层返回文本、逐行像素坐标与近似字体/颜色/粗斜体等样式 |
| `--watermark` | 关闭 | 加此开关才带水印 |
| `--optimize` | `standard` | `standard` / `fast`（`fast` 仅 `5.0-pro` 支持） |
| `--timeout` / `-t` | `300` | API 超时（秒） |

### 安装与环境变量

```bash
cd skills/seedream-image && uv tool install .   # 或 uv run seedream / pip install -e .
export ARK_API_KEY="..."                        # 必填（优先级：ARK_API_KEY > MODEL_IMAGE_API_KEY > MODEL_AGENT_API_KEY）
export SEEDREAM_MODEL="5.5"                     # 可选，默认 5.5；可设 5.0-pro / 5.0-flash / ep-...
export SEEDREAM_HOME="/path/to/data"            # 可选，记录存放根；默认 cwd/.seedream/
```

- Base URL 优先级：`ARK_BASE_URL` > `MODEL_IMAGE_API_BASE` > 默认 `https://ark.cn-beijing.volces.com/api/v3`。
- ⚠️ **端点按套餐区分，Key 与端点必须匹配**（agent plan 用 `/api/plan/v3`，否则 401）。

## 原生 RGBA 透明背景与多轮一致编辑

```bash
# 1) 文生 RGBA 透明素材（5.5 特色：自动输出 png）
seedream draw "透明亚克力立牌，圣诞黑胶唱片手账拼贴风，四周白色细描边，设为透明背景" --background transparent

# 2) 无透明通道 JPG 直接抠图，或多张参考图提取贴纸合成到一张透明 PNG（5.5 特色）
seedream cutout ./product.jpg
seedream cutout ./sheet1.png ./sheet2.png -p "分别提取图1和图2中的贴纸元素放在同一张透明背景图中，互不重叠"

# 3) 多轮连续编辑（5.5 增强主体/构图一致性：推荐用 RGB 图 + 默认 --background opaque + --format png 无损传递）
seedream edit "让人物吹出半透明粉色泡泡糖，保持面部特征、发型、服装、背景和构图不变" --images ./portrait.png --format png
```

## 坐标口径：agent 只写原图像素

**agent 只写原图像素标签，换算由 CLI 内部完成**——不需要也不应关心接口内部归一化格式。

```
你写：  将图1<bbox>300 1240 610 1590</bbox>区域换成马克杯    ← 网格上直接读数
```

| 环节 | 口径 |
|------|------|
| agent 在 prompt 里写的 `<point>` / `<bbox>` | **原图像素**（零心算；多图用紧邻标签前的「图1 / 图2」标明归属） |
| `mark` 的输入 / 网格刻度 / 输出标签、`split` 的 `prompt_fragment` | **原图像素**，可直接粘进 prompt |
| `split` 图层与 OCR 文字行的坐标 | `bbox_base`＝底图像素（还原/排版用）· `bbox_pixel`＝原图像素（写 prompt 用）；**剥离 `0~1000` `normalized`** |
| `run.json` | `prompt`＝像素（**复用用这个**）· `prompt_sent`＝换算后（**仅供审计，勿当输入**） |

## 标记预览（`mark`）→ 编辑（`edit`）

```bash
seedream mark photo.png                                # 1) 出网格图，读像素坐标
seedream mark photo.png --box 820,520,1180,860:手部     # 2) 画框核对（偏了就改数字重跑）
seedream edit "把图1<bbox>332 310 478 512</bbox>区域换成白瓷马克杯，保持其他部分不变" --images photo.png
```

- ⚠️ **预览图不能当 `--images` 传**（带留白与刻度）；要传标记图加 `--plain`，且 prompt **必须写「移除所有标记」**。
- 更稳的做法：**先 `seedream split`** 让模型自动圈定区域并给出原图像素的 `<bbox>` 标签，再拿去编辑。

## 图层拆分（`split`）与富文本 OCR

```bash
seedream split ./poster.png                                                    # 5.5 默认最多 30 张 + 开启文字 OCR
seedream split ./illustration.jpg --max-images 40 -p "每只动物拆为独立图层"     # 精细拆分（最多 100 张：1 底图 + 99 层）
seedream split ./poster.png -p "人物 <bbox>347 305 642 997</bbox>" --no-ocr    # 坐标圈定拆分对象，关闭 OCR
```

**`split` 约束**（本地预检拦下并给可执行缩放建议，**不自动改图**）：

- 仅 **1 张**输入图；格式仅 `png` / `jpeg`；总像素 `[512×512, 6000×6000]`；`--size` 仅支持 `1K`/`1.5K`/`2K`/`auto`
- `--format` **只控制底图格式**，图层恒为透明 `png`；任一图层失败即整体报错
- 5.5 每次请求按 `--max-images`（默认 30）预扣 IPM（5.5 默认限流 50 IPM，勿盲目传 100 连发），生成完按实际张数返还
- 5.5 开启 `--ocr` 时，规整文字图层在 `run.json` 的 `outputs[].text_recognition` 返回全文 `text`、逐行 `bbox_base`/`bbox_pixel` 及 `runs[].style`（相似字体 `similar_font_family`、十六进制颜色 `foreground_color`、粗体/斜体/下划线/删除线/阴影/半透明）

## 生成记录与跨模型复现（`ls` / `show` / `replay`）

```bash
seedream ls [-n N] [--all] [--json]               # 列出历史任务（含模型标识，最新在前）
seedream show [<id>|last] [--json]                # 查看完整记录（模型 / 提示词 / 参考图 / 产物 / OCR）
seedream replay [<id>|last] [--model 5.5] [--run] # 默认只预演；加 --run 真跑，可加 --model 跨模型对比
```

- 记录落在 `$SEEDREAM_HOME`（默认 `cwd/.seedream/`）的 `runs/<run_id>/`：`run.json` + `inputs/`（参考图副本）+ `outputs/`。
- 不要直接 Read 二进制图片产物或记录文件——统一用 `show --json` / `ls --json`。字段说明见 [`references/run-format.md`](references/run-format.md)。

## Agent 使用规范（强制）

1. **文生图必须先查模板并展开**：在 [`references/README.md`](references/README.md) 的 17 类 93 个模板索引中找最接近的骨架，覆盖 **主体 / 场景 / 风格 / 光影 / 构图 / 质量** 6 个维度（中文 ≤ 300 字、英文 ≤ 600 词），用**连贯自然语言**写画面信息，不堆砌形容词（不写 `"超精细8K"` 等堆词），禁止一句话敷衍。若模板 JSON 默认值用单引号 `'文字'` 包裹画面文案，展开成最终自然语言 prompt 时**必须转为双引号 `"文字"` 或 `“文字”`**。
2. **先读提示词规范**：执行前阅读 [`references/prompt-guide.md`](references/prompt-guide.md)（5 条硬要求：连贯自然语言 / 写明用途 / 精准风格词 / **画面文字加双引号** / **编辑时显式声明保持不变的部分**）与 [`references/prompt-writing.md`](references/prompt-writing.md)。
3. **图生图 / 编辑简洁明确**：用「图1」「图2」（或「图一」「图二」）指代参考图，明确各图职责；**禁止编造参考图中不存在的细节**。多轮编辑优先基于无透明通道图保持 `--background opaque`。
4. **图层拆分**：按 `split` 的三种 `-p` 写法（省略自动全拆 / 自然语言指定对象 / `<bbox>` 像素坐标圈定）。

## 参考图约束（本地预检）

单张参考图：格式 `jpeg`/`png`/`webp`/`bmp`/`tiff`/`gif`/`heic`/`heif`；宽高均 **> 14px**；宽高比 `[1/16, 16]`；≤ **30MB**；总像素 `[196, 3600万]`；最多 **10 张**（`split` 仅 1 张 `png`/`jpeg` 且总像素 ≥ `512×512`）。超限时本地拦下并给出缩放建议（不会自动改图）。
