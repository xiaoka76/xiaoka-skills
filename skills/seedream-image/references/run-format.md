# 生成记录（run）文件格式

一次生成 = 一个 run，落在**数据根目录**（`$SEEDREAM_HOME`，未设置时为当前工作目录下的 `.seedream/`）：

```
<数据根>/
├── index.jsonl                     # 一行一条任务摘要，append-only，ls 直接读它
├── runs/
│   └── 20261201-143022-a1b2c3/     # run id = YYYYMMDD-HHMMSS-<6位随机>
│       ├── run.json                # 唯一真相
│       ├── inputs/                 # 参考图副本（sha256 前 12 位命名）
│       └── outputs/                # 产物
└── mark/                           # mark 的标记预览图
```

> 目录名以日期时间开头，所以 `ls runs/` 自带时间排序，人和 agent 都不必解析 JSON 就能按时间找。

## run.json

```json
{
  "run_id": "20261201-143022-a1b2c3",
  "kind": "split",
  "model": "doubao-seedream-5-5-261028",
  "created_at": "2026-12-01T14:30:22",
  "finished_at": "2026-12-01T14:30:51",
  "status": "success",
  "error": null,
  "prompt": "将海报元素拆分为独立图层",
  "prompt_sent": "将海报元素拆分为独立图层",
  "params": {
    "model": "doubao-seedream-5-5-261028",
    "size": "auto",
    "output_format": "png",
    "watermark": false,
    "optimize": "standard",
    "layer_decomposition": true,
    "max_images": 15,
    "ocr": true
  },
  "usage": {
    "input_images": 1,
    "generated_images": 8,
    "output_tokens": 23107,
    "total_tokens": 23107
  },
  "inputs": [
    {
      "source": "/home/me/poster.png",
      "path": "/.../runs/20261201-143022-a1b2c3/inputs/5be509078f9e.png",
      "sha256": "5be509078f9e...(64 位)",
      "size": 590399,
      "width": 1776,
      "height": 997,
      "label": "poster.png (1776x997, 577 KB)"
    }
  ],
  "outputs": [
    {
      "index": 1,
      "path": "/.../runs/20261201-143022-a1b2c3/outputs/3aa9a7aa925a-L00.png",
      "size": "1776x997",
      "output_format": "png",
      "background": "opaque",
      "z_index": 0,
      "name": null,
      "description": null,
      "bbox_base": null,
      "bbox_base_size": null,
      "bbox_pixel": null,
      "prompt_fragment": null,
      "bbox_note": null,
      "text_recognition": null
    },
    {
      "index": 2,
      "path": "/.../runs/20261201-143022-a1b2c3/outputs/3aa9a7aa925a-L06-演示者.png",
      "size": "1166x899",
      "output_format": "png",
      "background": "transparent",
      "z_index": 6,
      "name": "演示者",
      "description": "深蓝色与灰蓝色演示者署名文字",
      "bbox_base": [1142, 528, 1474, 784],
      "bbox_base_size": "1776x997",
      "bbox_pixel": [1142, 528, 1474, 784],
      "prompt_fragment": "<bbox>1142 528 1474 784</bbox>",
      "bbox_note": null,
      "text_recognition": {
        "text": "Presented By : \nAnna Katrina Marchesi",
        "lines": [
          {
            "bbox_base": [1196, 629, 1358, 658],
            "bbox_pixel": [1196, 629, 1358, 658],
            "runs": [
              {
                "text": "Presented By : ",
                "style": {
                  "similar_font_family": "Helvetica Neue",
                  "foreground_color": "#193366",
                  "bold": true,
                  "italic": false,
                  "underline": false,
                  "strikethrough": false,
                  "shadow": false,
                  "translucent": false
                }
              }
            ]
          }
        ]
      }
    }
  ],
  "updated_at": "2026-12-01T14:30:51"
}
```

### 字段说明

| 字段 | 说明 |
|------|------|
| `kind` | `draw` / `edit` / `split` / `cutout`，与四个生成子命令一一对应 |
| `model` | 实际执行的模型 ID（如 `doubao-seedream-5-5-261028`） |
| `status` | `running` → `success` / `error`（失败时 `error` 写错误信息） |
| `prompt` | CLI **实际接收**的提示词（含**原图像素**标签）—— **要复用/要粘贴就用这个** |
| `prompt_sent` | **实际发给接口**的提示词（坐标已换算）。**仅供审计，绝不要当输入** |
| `replayed_from` | 由 `seedream replay` 产生时，记录来源 run id |
| `params` | 请求开关全集（含 `model`、图片生成下的 `background`，或 5.5 拆分下的 `max_images` / `ocr`） |
| `usage` | 接口返回的用量统计（`input_images` / `generated_images` / `output_tokens` / `total_tokens`，可选） |
| `inputs[]` | 参考图副本，已复制入 `inputs/`，`path` 可寻址、`sha256` 可校验 —— 原图移动或删除也能复现 |
| `outputs[]` | 产物列表；5.5 返回实际透明度 `background`（`transparent`/`opaque`）；图层拆分含 `z_index`、双套坐标及规整文字图层的 `text_recognition` |

### 三个关键设计

1. **参考图在发请求之前就落盘**：即使生成失败，输入依旧保存在 `inputs/`，可直接复现或改参数重跑。
2. **换算只发生一次，且只从像素版出发**：`replay` 发送的是 `prompt`（像素版），重新走校验换算；`prompt_sent` 只写不读。v3.0.x 旧记录若无 `model` 字段，`replay` 默认回退到 `5.0-pro`，也可加 `--model 5.5` 跨模型对比复现。
3. **全链路剥离 `0~1000` 归一化坐标**：图层框与 OCR 文字行框都统一存为 `bbox_base`（底图像素）与 `bbox_pixel`（原图像素），不保留接口原始 `normalized` 字段，杜绝与输入标签 `0~999` 混淆。

### 图层与 OCR 文字行的两套像素坐标（别混用）

| 字段 | 坐标系 | 用途 |
|------|--------|------|
| `bbox_base` + `bbox_base_size` | **底图**坐标系（图层分辨率与底图一致） | 还原 / 重组图层、在底图画布上重排文字 |
| `bbox_pixel` / `prompt_fragment` | **原输入图**坐标系（像素） | 写进 prompt 对原图继续局部编辑 |

## index.jsonl

每完成一次任务追加一行（同一 run 出现多次时以最后一行为准），供 `seedream ls` 快速读取：

```json
{"run_id": "20261201-143022-a1b2c3", "kind": "edit", "model": "doubao-seedream-5-5-261028",
 "status": "success", "created_at": "2026-12-01T14:30:22",
 "prompt": "将图1<bbox>180 497 367 637</bbox>…", "inputs": 1, "outputs": 1}
```

## 读记录的方式

```bash
seedream ls                      # 列出最近 20 条任务（最新在前，显示模型简称；-n 0 列全部）
seedream ls -n 5 --json          # 程序化取最近 5 条
seedream show last               # 最近一次的完整记录
seedream show <run_id> --json    # 交给程序处理（读取完整 OCR 逐行样式推荐用这个）
```

> ⚠️ 不要用 Read 工具直接读 `outputs/` 里的图片，也不要把 `run.json` 当二进制读 —— 用 `show --json`。

## v2 遗留目录

v2 的 `.seedream/generate/<id>/` 与 `.seedream/edit/<id>/`（`session.json` 结构）**不再被新命令使用，也不会被迁移**。用 `seedream ls --all` 可以只读地列出它们。
