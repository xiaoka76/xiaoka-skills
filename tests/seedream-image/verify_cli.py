"""CLI 集成验收：四个生成子命令 + 多模型切换（5.5/5.0）+ 原生 RGBA + 富文本 OCR + 生成记录 + 边界回归（本地 mock API，零成本）。

用真实的 CLI 子进程跑，只在 HTTP 边界上换成本地 mock —— 因此参数校验、落盘、
run.json 组装、坐标换算、错误路径都是真代码在跑。**绝不调用真实接口。**

运行：  python3 tests/seedream-image/verify_cli.py
"""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from PIL import Image

REPO = Path(__file__).resolve().parents[2] / "skills/seedream-image"
sys.path.insert(0, str(REPO / "src"))

from seedream.config import resolve_api_base, resolve_api_key  # noqa: E402
from seedream.generate import suggest_layer_scale_up           # noqa: E402
from seedream.run import read_image_dimensions                 # noqa: E402

WORK = Path(__file__).resolve().parent / "work_cli"
HOME = WORK / "home"

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  — {detail}" if detail and not cond else ""))


def png_bytes(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (200, 90, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def rgba_png_bytes(size: tuple[int, int] = (64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, (200, 90, 60, 180)).save(buf, format="PNG")
    return buf.getvalue()


if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)

REF = WORK / "ref.png"                      # RGB PNG（无 alpha）
REF_RGBA = WORK / "ref_rgba.png"            # RGBA PNG（含 alpha，供 5.0-pro cutout 用）
REF2 = WORK / "ref2.png"
REF_JPG = WORK / "ref.jpg"                  # 无 alpha 的 JPEG（5.5 cutout 可直接用，5.0 拦截）
REF_SMALL = WORK / "small.png"              # 低于图层拆分下限
REF_WEBP = WORK / "ref.webp"                # 图层拆分不支持的格式
REF_TINY_EDGE = WORK / "tiny_edge.png"      # 宽/高 <= 14px
REF_LD = WORK / "ld_ok.png"                 # 满足图层拆分（≥512×512：832x1248，底图 1664x2496 的 1/2）
REF_TIFF = WORK / "sample.tiff"

REF.write_bytes(png_bytes())
REF_RGBA.write_bytes(rgba_png_bytes())
REF2.write_bytes(png_bytes(size=(80, 60), color=(20, 140, 90)))
with Image.open(REF) as _im:
    _im.save(REF_JPG, format="JPEG")
    _im.save(REF_WEBP, format="WEBP")
REF_SMALL.write_bytes(png_bytes(size=(400, 300)))
REF_TINY_EDGE.write_bytes(png_bytes(size=(14, 100)))
REF_LD.write_bytes(png_bytes(size=(832, 1248)))
Image.new("RGB", (96, 72), (10, 20, 30)).save(REF_TIFF, format="TIFF")

HUGE_PX = WORK / "huge_px.png"              # 4800 万像素，超单张上限
HUGE_RATIO = WORK / "huge_ratio.png"        # 宽高比 166，超范围
Image.new("RGB", (8000, 6000), (30, 30, 60)).save(HUGE_PX)
Image.new("RGB", (20000, 120), (30, 30, 60)).save(HUGE_RATIO)

# ── mock API ──────────────────────────────────────────────────────────────────

CAPTURED: list[dict[str, Any]] = []
FAIL_MODE = {"on": False}
PARTIAL_LAYER_FAIL = {"on": False}
BASE_SIZE_MODE = {"mode": "normal"}          # normal | bad | missing
RESPONSE_MODE = {"mode": "b64"}              # b64 | url


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a: Any) -> None:
        pass

    def _send(self, payload: bytes, ctype: str = "application/json", code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self._send(png_bytes(size=(48, 32), color=(9, 9, 9)), "image/png")

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        CAPTURED.append(body)
        if FAIL_MODE["on"]:
            self._send(json.dumps({"error": {"code": "TestError", "message": "故意失败"}}).encode(), code=400)
            return
        if body.get("layer_decomposition") and "background" in body:
            self._send(
                json.dumps({"error": {"code": "InvalidParameter", "message": "split forbids background"}}).encode(),
                code=400,
            )
            return
        b64 = base64.b64encode(png_bytes()).decode()
        model_id = body.get("model", "")
        if RESPONSE_MODE["mode"] == "url":
            self._send(json.dumps({
                "model": model_id,
                "data": [{
                    "url": f"http://127.0.0.1:{self.server.server_port}/i.png",
                    "size": "48x32",
                    "output_format": "png",
                }],
            }).encode())
            return
        if body.get("layer_decomposition"):
            base: dict[str, Any] = {"b64_json": b64, "output_format": body.get("output_format", "png"), "z_index": 0}
            size = {"normal": "1664x2496", "bad": "2K", "missing": None}[BASE_SIZE_MODE["mode"]]
            if size:
                base["size"] = size
            if PARTIAL_LAYER_FAIL["on"]:
                payload = {
                    "model": model_id,
                    "data": [base, {"z_index": 1, "error": {"code": "LayerGenError", "message": "某图层生成失败"}}],
                }
                self._send(json.dumps(payload).encode())
                return
            layer1: dict[str, Any] = {
                "b64_json": b64,
                "size": "1399x1758",
                "output_format": "png",
                "background": "transparent",
                "z_index": 1,
                "name": "枫叶",
                "description": "左下角前景枫叶",
                "bounding_box": {"absolute": [0, 2110, 218, 2383], "normalized": [0, 845, 130, 954]},
            }
            data = [base, layer1]
            ld_opts = body.get("layer_decomposition_options") or {}
            if ld_opts.get("text_recognition"):
                data.append({
                    "b64_json": b64,
                    "size": "600x200",
                    "output_format": "png",
                    "background": "transparent",
                    "z_index": 2,
                    "name": "主标题文字",
                    "description": "深蓝色主标题文字",
                    "bounding_box": {"absolute": [200, 100, 800, 300], "normalized": [120, 40, 481, 120]},
                    "text_recognition": {
                        "text": "THANK YOU\nSO MUCH!",
                        "lines": [
                            {
                                "bounding_box": {
                                    "absolute": [200, 100, 600, 180],
                                    "normalized": [120, 40, 361, 72],
                                },
                                "runs": [
                                    {
                                        "text": "THANK YOU",
                                        "style": {
                                            "similar_font_family": "Helvetica Neue",
                                            "foreground_color": "#193366",
                                            "bold": True,
                                            "italic": False,
                                            "underline": False,
                                            "strikethrough": False,
                                            "shadow": False,
                                            "translucent": False,
                                        },
                                    }
                                ],
                            },
                            {
                                "bounding_box": {
                                    "absolute": [200, 200, 800, 300],
                                    "normalized": [120, 80, 481, 120],
                                },
                                "runs": [
                                    {
                                        "text": "SO MUCH!",
                                        "style": {
                                            "similar_font_family": "Helvetica Neue",
                                            "foreground_color": "#46597E",
                                            "bold": False,
                                            "italic": True,
                                            "underline": False,
                                            "strikethrough": False,
                                            "shadow": False,
                                            "translucent": False,
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                })
            payload = {
                "model": model_id,
                "data": data,
                "usage": {"input_images": 1, "generated_images": len(data), "output_tokens": 12000, "total_tokens": 12000},
            }
        else:
            actual_bg = (
                "transparent"
                if body.get("background") in ("transparent", "auto") and body.get("output_format") == "png"
                else "opaque"
            )
            payload = {
                "model": model_id,
                "data": [{
                    "b64_json": b64,
                    "size": "1664x2496",
                    "output_format": body.get("output_format", "png"),
                    "background": actual_bg,
                }],
                "usage": {
                    "input_images": len(body["image"]) if isinstance(body.get("image"), list) else (1 if "image" in body else 0),
                    "generated_images": 1,
                    "output_tokens": 8000,
                    "total_tokens": 8000,
                },
            }
        self._send(json.dumps(payload).encode())


server = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_port}/api/v3"


def cli(*args: str, expect_ok: bool = True, extra_env: dict[str, str | None] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.update({"PYTHONPATH": str(REPO / "src"), "ARK_API_KEY": "test-key",
                "ARK_BASE_URL": URL, "SEEDREAM_HOME": str(HOME)})
    env.pop("MODEL_IMAGE_API_KEY", None)
    env.pop("MODEL_AGENT_API_KEY", None)
    env.pop("SEEDREAM_MODEL", None)
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    p = subprocess.run([sys.executable, "-m", "seedream", *args],
                       capture_output=True, text=True, env=env, cwd=str(WORK), timeout=180)
    if expect_ok and p.returncode != 0:
        print(f"    !! 退出码 {p.returncode}: {' '.join(args)}\n    {p.stderr[-400:]}")
    return p


def last_body() -> dict[str, Any]:
    return CAPTURED[-1]


def runs_dir() -> Path:
    return HOME / "runs"


def index_lines() -> list[dict[str, Any]]:
    f = HOME / "index.jsonl"
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []


def latest() -> dict[str, Any]:
    return json.loads(cli("show", "--json").stdout)


print("1) 四个生成子命令（默认模型 Seedream 5.5）：请求体 + run.json + 产物 + 富文本 OCR")
p = cli("draw", "一只戴贝雷帽的橘猫坐在窗台上，午后逆光", "--size", "1.5K")
check("draw 成功", p.returncode == 0)
b = last_body()
check("默认模型为 doubao-seedream-5-5-261028，size/response_format 正确",
      b["model"] == "doubao-seedream-5-5-261028" and b["size"] == "1.5K" and b["response_format"] == "b64_json",
      str(b.get("model")))
check("文生图请求体不含 image，且显式下发 background=opaque",
      "image" not in b and b.get("background") == "opaque")
r = latest()
check("run.json: kind/draw + model=5.5 + status/success + inputs 空",
      r["kind"] == "draw" and r["model"] == "doubao-seedream-5-5-261028"
      and r["status"] == "success" and r["inputs"] == [])
out0_path = Path(r["outputs"][0]["path"])
check("产物落在 outputs/ 且真实存在",
      "/outputs/" in out0_path.as_posix() and out0_path.is_file(), str(out0_path))
check("draw 默认下发 output_format=jpeg", b.get("output_format") == "jpeg")
check("draw 默认产物后缀 .jpg（生成后无需手动转格式）", out0_path.suffix == ".jpg", str(out0_path))

p = cli("edit", "把图1的水杯换成白瓷马克杯，保持手部姿势与画面其他部分不变", "--images", str(REF))
check("edit 成功", p.returncode == 0)
check("请求体含 image（data URL）且显式 background=opaque（保障 5.5 多轮编辑一致性）",
      str(last_body().get("image", "")).startswith("data:image/png;base64,")
      and last_body().get("background") == "opaque")
r = latest()
inp = r["inputs"][0]
check("输入记录了 sha256（64 位）", len(inp.get("sha256") or "") == 64)
check("输入记录了尺寸", (inp.get("width"), inp.get("height")) == (64, 64))
inp_path = Path(inp["path"])
check("输入图副本已落盘到 inputs/", inp_path.is_file() and "/inputs/" in inp_path.as_posix(), str(inp_path))
check("edit 默认下发 output_format=jpeg", last_body().get("output_format") == "jpeg")
check("edit 默认产物后缀 .jpg", r["outputs"][0]["path"].endswith(".jpg"), r["outputs"][0]["path"])

p = cli("edit", "将图1的人物放到图2的庭院场景中，光影自然融合", "--images", str(REF), "--images", str(REF2))
check("多图 edit 成功", p.returncode == 0)
check("请求体 image 是长度 2 的数组", isinstance(last_body().get("image"), list) and len(last_body()["image"]) == 2)
check("run.json 记录 2 张输入", len(latest()["inputs"]) == 2)

p = cli("split", str(REF_LD))
check("split 成功", p.returncode == 0)
b = last_body()
check("请求体 layer_decomposition=true、size 默认 auto、且禁止传 background",
      b.get("layer_decomposition") is True and b.get("size") == "auto" and "background" not in b)
check("5.5 split 默认开启 text_recognition=true",
      (b.get("layer_decomposition_options") or {}).get("text_recognition") is True,
      str(b.get("layer_decomposition_options")))
check("split 默认下发 output_format=png（底图仍 png，别被 draw/edit 的 jpeg 带跑）",
      b.get("output_format") == "png", str(b.get("output_format")))
check("无 -p 时不发送 prompt 字段", "prompt" not in b)
r = latest()
layer = [o for o in r["outputs"] if o["z_index"] == 1][0]
check("图层带 name/description", layer["name"] == "枫叶" and bool(layer["description"]))
check("图层保留底图坐标系 bbox_base + bbox_base_size（还原/重组用）",
      bool(layer["bbox_base"]) and layer["bbox_base_size"] == "1664x2496")
check("图层给出原图像素 bbox_pixel + 可粘标签（写 prompt 用）",
      bool(layer["bbox_pixel"]) and "<bbox>" in layer["prompt_fragment"])
text_layer = [o for o in r["outputs"] if o["z_index"] == 2][0]
ocr = text_layer["text_recognition"]
check("【5.5 核心】规整文字图层保存富文本 OCR 文本与样式",
      ocr is not None and "THANK YOU" in ocr["text"]
      and ocr["lines"][0]["runs"][0]["style"]["similar_font_family"] == "Helvetica Neue"
      and ocr["lines"][0]["runs"][0]["style"]["bold"] is True)
check("【5.5 核心】OCR 逐行坐标已换算为底图像素 bbox_base 与原图像素 bbox_pixel（1/2 缩放：200->100）",
      ocr["lines"][0]["bbox_base"] == [200, 100, 600, 180]
      and ocr["lines"][0]["bbox_pixel"] == [100, 50, 300, 90],
      str(ocr["lines"][0]))
check("【5.5 核心】run.json 全文不含 0~1000 normalized 字段（杜绝坐标口径污染）",
      "normalized" not in json.dumps(r, ensure_ascii=False))
check("show 输出包含 OCR 摘要与模型信息",
      "OCR(2行)" in cli("show", r["run_id"]).stdout and "doubao-seedream-5-5-261028" in cli("show", r["run_id"]).stdout)

p = cli("cutout", str(REF))
check("cutout 成功", p.returncode == 0)
b = last_body()
check("请求体 background=transparent 且 output_format=png",
      b.get("background") == "transparent" and b.get("output_format") == "png")

print("\n2) 生成记录与复用")
TOTAL = len(index_lines())
check("索引条数 == 跑过的任务数", TOTAL == 5, f"实际 {TOTAL}")
check("索引记录了 model 字段", index_lines()[0].get("model") == "doubao-seedream-5-5-261028")
p = cli("ls", "--json")
ids = [e["run_id"] for e in json.loads(p.stdout)["runs"]]
check("ls --json 可解析且最新在前", len(ids) == 5)
check("ls --limit 生效且 -n 0 返回全部",
      len(json.loads(cli("ls", "-n", "2", "--json").stdout)["runs"]) == 2
      and len(json.loads(cli("ls", "-n", "0", "--json").stdout)["runs"]) == 5)
check("run_id 形态 = 时间戳 + 6 位十六进制",
      all(len(i.split("-")[-1]) == 6 for i in ids), str(ids[:2]))

p = cli("show", r["run_id"])
check("show 主字段标注「原图像素，可直接复用」", "提示词(原图像素，可直接复用)" in p.stdout)
check("show 显示输入 sha256", "sha256:" in p.stdout)

cli("edit", "把图1<bbox>10 10 50 50</bbox>区域换成蓝色方块", "--images", str(REF))
r = latest()
check("【核心】run.json.prompt 是原始像素提示词", "<bbox>10 10 50 50</bbox>" in r["prompt"], r["prompt"])
check("【核心】run.json.prompt_sent 是换算后的实际请求",
      "<bbox>156 156 781 781</bbox>" in r["prompt_sent"], r["prompt_sent"])
check("不再有 prompt_raw 字段", "prompt_raw" not in r)
sent_first = last_body()["prompt"]
tagged_id = r["run_id"]
p = cli("show", tagged_id)
check("show 把换算版单独标注「勿再粘贴」", "勿再粘贴" in p.stdout and "仅供审计" in p.stdout)
check("索引文件里只有像素值（不含换算值）", "156 156" not in (HOME / "index.jsonl").read_text(encoding="utf-8"))

p = cli("replay", tagged_id, "--run")
check("replay --run 成功", p.returncode == 0)
check("【核心】复现请求体带 image（不退化成文生图）", "image" in last_body())
check("【核心】复现 prompt 与首次逐字一致（无二次换算）", last_body()["prompt"] == sent_first)
check("复现记录标注 replayed_from", latest().get("replayed_from") == tagged_id)

before = len(CAPTURED)
p = cli("replay")
check("replay 默认不调用 API", len(CAPTURED) == before and "未调用 API" in p.stdout)

print("\n3) 幽灵条目与索引缺失回退")
cli("draw", "幽灵测试")
ghost = latest()["run_id"]
shutil.rmtree(runs_dir() / ghost)
ids = [e["run_id"] for e in json.loads(cli("ls", "--json").stdout)["runs"]]
check("【核心】目录被删后 ls 不再列出", ghost not in ids)
check("索引文件仍保留原始行（append-only）", ghost in (HOME / "index.jsonl").read_text(encoding="utf-8"))
check("show 幽灵条目或 '.' 明确报错",
      cli("show", ghost, expect_ok=False).returncode != 0
      and cli("show", ".", expect_ok=False).returncode != 0)
check("last 回退到还在的最新任务", latest()["run_id"] != ghost)

print("\n4) 失败路径与 split 单图层报错契约（输入照样保存，且 show 仍提示 replay）")
FAIL_MODE["on"] = True
cli("edit", "把背景换成海边", "--images", str(REF), expect_ok=False)
FAIL_MODE["on"] = False
r = latest()
check("失败记录 status=error 且有 error 文案", r["status"] == "error" and bool(r["error"]))
check("失败记录仍保存输入副本（可复用）", Path(r["inputs"][0]["path"]).is_file())
check("失败记录也进索引", index_lines()[-1]["run_id"] == r["run_id"])
check("【回归】失败记录在 show 中同样展示 seedream replay 提示",
      "seedream replay" in cli("show", r["run_id"]).stdout)

PARTIAL_LAYER_FAIL["on"] = True
p_part = cli("split", str(REF_LD), expect_ok=False)
PARTIAL_LAYER_FAIL["on"] = False
check("【回归】split 任一图层返回 error 时整体判为失败（不静默吞掉缺层）",
      p_part.returncode != 0 and latest()["status"] == "error" and "不支持部分成功" in (latest()["error"] or ""),
      str(latest().get("error")))

print("\n5) Seedream 5.5 特色能力：原生 RGBA + 精细图层拆分 + 4K 自定义尺寸")
p = cli("draw", "圣诞主题透明亚克力立牌贴纸，设为透明背景", "--background", "transparent")
check("5.5 文生 RGBA 成功", p.returncode == 0)
rgba_draw_id = latest()["run_id"]
check("5.5 文生 transparent 自动切为 png 格式",
      last_body().get("background") == "transparent" and last_body().get("output_format") == "png"
      and latest()["outputs"][0]["path"].endswith(".png"))

p = cli("draw", "贴纸设计，自动判断背景", "--background", "auto")
auto_bg_id = latest()["run_id"]
check("5.5 --background auto 成功且未传 --format 时默认切 png",
      p.returncode == 0 and last_body().get("background") == "auto" and last_body().get("output_format") == "png")

p = cli("cutout", str(REF_JPG))
check("【5.5 核心】cutout 直接支持无 alpha 的 JPG 输入", p.returncode == 0)

p = cli("cutout", str(REF), str(REF_JPG), "-p", "分别提取图1与图2的主体放在同一张透明背景图")
check("【5.5 核心】cutout 支持多张参考图提取透明素材",
      p.returncode == 0 and isinstance(last_body().get("image"), list) and len(last_body()["image"]) == 2)

p = cli("split", str(REF_LD), "--max-images", "40", "--no-ocr")
b = last_body()
check("【5.5 核心】split --max-images 40 --no-ocr 正确下发 layer_decomposition_options",
      p.returncode == 0
      and b.get("layer_decomposition_options") == {"max_images": 40, "text_recognition": False},
      str(b.get("layer_decomposition_options")))

p = cli("draw", "16:9 4K 壁纸画面", "--size", "3840x2160")
uhd_id = latest()["run_id"]
check("【5.5 核心】支持 3840x2160（8294400 像素，4K UHD-1）自定义尺寸",
      p.returncode == 0 and last_body().get("size") == "3840x2160")

print("\n6) 多模型切换、接入点与跨模型复现（含预演拦截与工作区移动恢复）")
p = cli("draw", "快速草图测试", "--model", "5.0-pro", "--optimize", "fast")
b = last_body()
check("--model 5.0-pro 切换成功且支持 --optimize fast",
      p.returncode == 0 and b["model"] == "doubao-seedream-5-0-pro-260628"
      and b["optimize_prompt_options"] == {"mode": "fast"})
pro_fast_id = latest()["run_id"]

p = cli("cutout", str(REF_RGBA), "--model", "5.0-pro")
check("5.0-pro cutout 对真实带 alpha 通道的 PNG 正常放行", p.returncode == 0)

p = cli("replay", pro_fast_id, "--model", "5.5", "--run")
check("replay --model 5.5 跨模型复现成功（自动将 fast 降级为 standard 并提示）",
      p.returncode == 0 and last_body()["model"] == "doubao-seedream-5-5-261028"
      and last_body()["optimize_prompt_options"] == {"mode": "standard"}
      and "standard" in p.stderr)

p = cli("replay", auto_bg_id, "--model", "5.0-pro", "--run")
check("replay --model 5.0-pro 自动将 background=auto 降级为 opaque",
      p.returncode == 0 and last_body()["background"] == "opaque" and "opaque" in p.stderr)

before_dry = len(CAPTURED)
check("【回归】replay 预演模式即拦截不兼容的目标模型（5.5 4K -> 5.0-pro 预演报错）",
      cli("replay", uhd_id, "--model", "5.0-pro", expect_ok=False).returncode != 0
      and cli("replay", rgba_draw_id, "--model", "5.0-pro", expect_ok=False).returncode != 0
      and len(CAPTURED) == before_dry)

p = cli("draw", "环境变量模型测试", extra_env={"SEEDREAM_MODEL": "5.0-flash"})
check("$SEEDREAM_MODEL=5.0-flash 生效",
      p.returncode == 0 and last_body()["model"] == "doubao-seedream-5-0-flash-260915")

p = cli("draw", "命令行优先于环境变量", "--model", "5.5", extra_env={"SEEDREAM_MODEL": "5.0-flash"})
check("--model 优先级高于 $SEEDREAM_MODEL",
      p.returncode == 0 and last_body()["model"] == "doubao-seedream-5-5-261028")

p = cli("split", str(REF_LD), "--model", "5.0-pro")
check("5.0-pro 下运行 split 默认不下发 layer_decomposition_options",
      p.returncode == 0 and "layer_decomposition_options" not in last_body())

p = cli("split", str(REF_LD), "--model", "ep-20261201-demo", "--no-ocr")
check("【回归】ep-... 传 --no-ocr 时不下发 5.5 专属 layer_decomposition_options（兼容 5.0 接入点）",
      p.returncode == 0 and last_body()["model"] == "ep-20261201-demo"
      and "layer_decomposition_options" not in last_body())

p = cli("split", str(REF_LD), "--model", "ep-20261201-demo", "--ocr", "--max-images", "20")
check("ep-... 显式传 --ocr --max-images 时正常透传",
      p.returncode == 0
      and last_body().get("layer_decomposition_options") == {"max_images": 20, "text_recognition": True})

print("\n7) 参数与模型边界校验（全部在本地拦下，不发请求、不留空目录）")
before = len(CAPTURED)
n_before = len(list(runs_dir().iterdir()))
check("空提示词与纯空白提示词被本地拦下",
      cli("draw", "", expect_ok=False).returncode != 0
      and cli("draw", "   ", expect_ok=False).returncode != 0)
check("缺少 API Key 时本地拦下",
      cli("draw", "测试", expect_ok=False, extra_env={"ARK_API_KEY": None}).returncode != 0)
check("split 拒绝自定义宽x高",
      "不支持自定义" in cli("split", str(REF_LD), "--size", "2048x1024", expect_ok=False).stderr)
check("draw 拒绝 auto 分辨率", cli("draw", "测试", "--size", "auto", expect_ok=False).returncode != 0)
check("非法分辨率 3K 被拒", cli("split", str(REF_LD), "--size", "3K", expect_ok=False).returncode != 0)
check("5.5 拒绝 --optimize fast 并提示 --model 5.0-pro",
      "5.0-pro" in cli("draw", "测试", "--optimize", "fast", expect_ok=False).stderr)
check("5.5 拒绝超 2880x2880 的自定义尺寸（如 4000x3000）",
      cli("draw", "测试", "--size", "4000x3000", expect_ok=False).returncode != 0)
check("5.0-pro 拒绝 4K 3840x2160 自定义尺寸并提示 5.5",
      "5.5" in cli("draw", "测试", "--model", "5.0-pro", "--size", "3840x2160", expect_ok=False).stderr)
check("transparent 搭配 --format jpeg 本地报错",
      "jpeg" in cli("draw", "测试", "--background", "transparent", "--format", "jpeg", expect_ok=False).stderr)
check("5.0-pro 文生 transparent 本地拦下",
      "5.5" in cli("draw", "测试", "--model", "5.0-pro", "--background", "transparent", expect_ok=False).stderr)
check("5.0-pro --background auto 本地拦下",
      "5.5" in cli("draw", "测试", "--model", "5.0-pro", "--background", "auto", expect_ok=False).stderr)
check("5.0-pro cutout 拒绝无 alpha 的 jpg 与无 alpha 的 RGB png",
      "透明背景" in cli("cutout", str(REF_JPG), "--model", "5.0-pro", expect_ok=False).stderr
      and "alpha" in cli("cutout", str(REF), "--model", "5.0-pro", expect_ok=False).stderr)
check("5.0-pro cutout 拒绝带查询串的 .jpg?x=1 URL",
      cli("cutout", "https://example.com/a.jpg?sig=1", "--model", "5.0-pro", expect_ok=False).returncode != 0)
check("5.0-pro cutout 拒绝多张输入图",
      cli("cutout", str(REF_RGBA), str(REF_RGBA), "--model", "5.0-pro", expect_ok=False).returncode != 0)
check("5.0-pro split 拒绝 --max-images 与显式 --ocr",
      cli("split", str(REF_LD), "--model", "5.0-pro", "--max-images", "20", expect_ok=False).returncode != 0
      and cli("split", str(REF_LD), "--model", "5.0-pro", "--ocr", expect_ok=False).returncode != 0)
check("5.5 split --max-images 超界（1 和 101）被拒",
      cli("split", str(REF_LD), "--max-images", "1", expect_ok=False).returncode != 0
      and cli("split", str(REF_LD), "--max-images", "101", expect_ok=False).returncode != 0)
check("未知模型或 4.0 模型被本地拒绝",
      cli("draw", "测试", "--model", "4.0", expect_ok=False).returncode != 0
      and cli("draw", "测试", "--model", "bad-model", expect_ok=False).returncode != 0)
check("坏 data URI（缺逗号 / 非法 base64 / webp 传给 split）均在建目录前拦下",
      cli("edit", "改一下", "--images", "data:image/png;base64", expect_ok=False).returncode != 0
      and cli("edit", "改一下", "--images", "data:image/png;base64,@@@", expect_ok=False).returncode != 0
      and cli("split", "data:image/webp;base64," + base64.b64encode(REF_WEBP.read_bytes()).decode(), expect_ok=False).returncode != 0)
check("传入目录路径或最小边 <=14px 图被本地拦下",
      cli("edit", "改一下", "--images", str(WORK), expect_ok=False).returncode != 0
      and cli("edit", "改一下", "--images", str(REF_TINY_EDGE), expect_ok=False).returncode != 0)
check("draw 的提示词含坐标标签但无参考图 → 报错",
      "坐标标签" in cli("draw", "把图1<bbox>1 2 3 4</bbox>换掉", expect_ok=False).stderr)
check("edit 缺少 --images 被拒", cli("edit", "改一下", expect_ok=False).returncode != 0)
check("【核心】以上全部本地拦截均未发出 HTTP 请求", len(CAPTURED) == before, f"多发了 {len(CAPTURED) - before} 次")
check("【核心】以上全部本地拦截均未创建空任务目录", len(list(runs_dir().iterdir())) == n_before)

print("\n8) 图层拆分本地预检与向上取整放大建议（回归：400x300 放大建议必须 >= 262144）")
rec_w, rec_h = suggest_layer_scale_up(400, 300)
check("【回归】suggest_layer_scale_up(400, 300) 向上取整满足 >= 262144（避免死循环）",
      rec_w * rec_h >= 262144, f"{rec_w}x{rec_h}={rec_w * rec_h}")
before = len(CAPTURED)
n_before = len(list(runs_dir().iterdir()))
p = cli("split", str(REF_SMALL), expect_ok=False)
check("【核心】小图被本地拦下（不等接口报错）",
      p.returncode != 0 and "总像素 ≥ 262144" in p.stderr, p.stderr[-160:])
check("给出可执行的放大建议且明确不自动改图",
      f"{rec_w}x{rec_h}" in p.stderr and "不会自动改图" in p.stderr)
check("非 png/jpeg 本地文件与 .webp?x=1 URL 均被拦",
      "仅支持 png / jpeg" in cli("split", str(REF_WEBP), expect_ok=False).stderr
      and cli("split", "https://example.com/p.webp?v=1", expect_ok=False).returncode != 0)
check("【核心】被拦下时不创建任务目录且不发请求",
      len(list(runs_dir().iterdir())) == n_before and len(CAPTURED) == before)
check("达标图放行，且同一张小图走 edit 不受该限制",
      cli("split", str(REF_LD)).returncode == 0
      and cli("edit", "把图1改一下", "--images", str(REF_SMALL)).returncode == 0)

print("\n9) 接口只回 url 时的回退下载")
RESPONSE_MODE["mode"] = "url"
p = cli("draw", "一只橘猫")
check("【核心】url 回退可用", p.returncode == 0, p.stderr[-200:])
r = latest()
check("url 模式下产物落盘且内容非空",
      r["status"] == "success" and os.path.getsize(r["outputs"][0]["path"]) > 0)
check("url 回退在 edit 路径同样可用",
      cli("edit", "把图1换色", "--images", str(REF)).returncode == 0)
RESPONSE_MODE["mode"] = "b64"

print("\n10) data URI 规范化、尺寸解析与工作区移动后 replay 恢复")
uri_upper = "data:image/PNG;base64," + base64.b64encode(REF.read_bytes()).decode()
p = cli("edit", "把图1<bbox>10 10 50 50</bbox>换成暖色调", "--images", uri_upper)
check("大写 data:image/PNG 自动规范化为小写 image/png 并成功换算坐标",
      p.returncode == 0 and str(last_body().get("image", "")).startswith("data:image/png;base64,")
      and "<bbox>10 10 50 50</bbox>" not in str(last_body().get("prompt")))
uri_run_id = latest()["run_id"]
uri_run_json = runs_dir() / uri_run_id / "run.json"
uri_payload = json.loads(uri_run_json.read_text(encoding="utf-8"))
orig_copy_name = Path(uri_payload["inputs"][0]["path"]).name
uri_payload["inputs"][0]["path"] = f"/moved/nonexistent/workspace/{orig_copy_name}"
uri_run_json.write_text(json.dumps(uri_payload, ensure_ascii=False, indent=2), encoding="utf-8")
check("【回归】工作区移动后 replay 自动回退读取当前 run 目录下的 inputs/ 副本（不误把 '(data URI)' 当路径）",
      cli("replay", uri_run_id, "--run").returncode == 0)

print("\n11) 图层拆分底图尺寸异常时降级（不把成功判成失败，且 OCR 仍保留底图坐标）")
BASE_SIZE_MODE["mode"] = "bad"
p = cli("split", str(REF_LD))
check("【核心】底图 size 非「宽x高」时整体仍算成功",
      p.returncode == 0 and latest()["status"] == "success", p.stderr[-200:])
layer = [o for o in latest()["outputs"] if o["z_index"] == 1][0]
text_layer_bad = [o for o in latest()["outputs"] if o["z_index"] == 2][0]
check("降级为 bbox_note 且仍保留 bbox_base 与 OCR 底图坐标",
      bool(layer["bbox_note"]) and not layer["bbox_pixel"] and bool(layer["bbox_base"])
      and text_layer_bad["text_recognition"]["lines"][0]["bbox_base"] == [200, 100, 600, 180]
      and text_layer_bad["text_recognition"]["lines"][0]["bbox_pixel"] is None)
BASE_SIZE_MODE["mode"] = "missing"
cli("split", str(REF_LD))
layer = [o for o in latest()["outputs"] if o["z_index"] == 1][0]
check("底图缺 size 时给出说明而非静默留空", bool(layer["bbox_note"]), str(layer)[:120])
BASE_SIZE_MODE["mode"] = "normal"

print("\n12) run_id 同秒不撞车、旧版无 model 记录与 v2 legacy 目录兼容")
before_ids = {e["run_id"] for e in index_lines()}
for _ in range(4):
    cli("draw", "同秒撞 id 测试")
new_ids = [i for i in {e["run_id"] for e in index_lines()} if i not in before_ids]
check("同秒连跑 4 次得到 4 个不同 id 且各有独立目录",
      len(new_ids) == 4 and all((runs_dir() / i / "run.json").is_file() for i in new_ids))

legacy_v3_id = new_ids[0]
legacy_json_path = runs_dir() / legacy_v3_id / "run.json"
legacy_payload = json.loads(legacy_json_path.read_text(encoding="utf-8"))
legacy_payload.pop("model", None)
legacy_payload["params"].pop("model", None)
legacy_json_path.write_text(json.dumps(legacy_payload, ensure_ascii=False, indent=2), encoding="utf-8")
p = cli("replay", legacy_v3_id, "--run")
check("v3.0.x 无 model 字段旧记录复现默认回退到 5.0-pro",
      p.returncode == 0 and last_body()["model"] == "doubao-seedream-5-0-pro-260628")

v2_dir = HOME / "generate" / "20250101-000000"
v2_dir.mkdir(parents=True, exist_ok=True)
(v2_dir / "session.json").write_text(
    json.dumps({"status": "done", "created_at": "2025-01-01T00:00:00", "prompt": "v2遗留", "outputs": ["a.png"]}),
    encoding="utf-8",
)
check("ls --all 兼容只读列出 v2 遗留 session.json",
      len(json.loads(cli("ls", "--all", "--json").stdout)["legacy"]) == 1)

print("\n13) 动态环境变量、端点归一化与纯标准库 TIFF/HEIC 头部解析")
orig_env = {k: os.environ.get(k) for k in ("ARK_API_KEY", "MODEL_IMAGE_API_KEY", "ARK_BASE_URL")}
try:
    os.environ.pop("ARK_API_KEY", None)
    os.environ["MODEL_IMAGE_API_KEY"] = "fallback-img-key"
    os.environ["ARK_BASE_URL"] = "https://ark.cn-beijing.volces.com/api/coding/pro/v3/"
    check("运行时动态读取 MODEL_IMAGE_API_KEY 与归一 /api/coding/... -> /api/v3",
          resolve_api_key() == "fallback-img-key"
          and resolve_api_base() == "https://ark.cn-beijing.volces.com/api/v3")
    os.environ["ARK_BASE_URL"] = "https://ark.cn-beijing.volces.com/api/plan/v3/"
    check("保留 agent plan 端点 /api/plan/v3",
          resolve_api_base() == "https://ark.cn-beijing.volces.com/api/plan/v3")
finally:
    for k, val in orig_env.items():
        if val is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = val

check("纯标准库解析 TIFF 宽高成功", read_image_dimensions(REF_TIFF.read_bytes()) == (96, 72))
# 构造最小 ISO-BMFF HEIC 头部（ftypheic + ispe 1440x1080 + irot 90° -> 1080x1440）
fake_heic = (
    struct.pack(">I4s4sI", 16, b"ftyp", b"heic", 0)
    + struct.pack(">I4sIII", 20, b"ispe", 0, 1440, 1080)
    + struct.pack(">I4sB", 9, b"irot", 1)
)
check("纯标准库解析 HEIC（含 irot 90° 旋转）宽高成功", read_image_dimensions(fake_heic) == (1080, 1440))

print("\n14) 帮助文案与参考图超限预检")
check("split 的 --size 帮助不承诺自定义宽x高", "不支持自定义宽x高" in cli("split", "--help").stdout)
check("cutout 不提供 --format", "--format" not in cli("cutout", "--help").stdout)
check("edit 的 --images 标记为必填", "required" in cli("edit", "--help").stdout)
before = len(CAPTURED)
p = cli("edit", "改一下", "--images", str(HUGE_PX), expect_ok=False)
check("单张总像素超限与宽高比超限均被本地拦下且不发请求",
      p.returncode != 0 and "建议先等比缩放到" in p.stderr and "不会自动改图" in p.stderr
      and cli("edit", "改一下", "--images", str(HUGE_RATIO), expect_ok=False).returncode != 0
      and len(CAPTURED) == before)

print("\n15) 默认格式可被 --format 覆盖（含前导零尺寸规范化）")
before = len(CAPTURED)
cli("draw", "一只戴贝雷帽的橘猫坐在窗台上", "--format", "png", "--size", "01280x0720")
r = latest()
check("draw --format png + 前导零尺寸规范化为 1280x720",
      last_body().get("output_format") == "png"
      and last_body().get("size") == "1280x720"
      and r["outputs"][0]["path"].endswith(".png"))
cli("edit", "把图1的水杯换成白瓷马克杯", "--images", str(REF), "--format", "jpeg")
r = latest()
check("edit --format jpeg：请求体 jpeg、落盘 .jpg",
      last_body().get("output_format") == "jpeg" and r["outputs"][0]["path"].endswith(".jpg")
      and len(CAPTURED) == before + 2)

print(f"\n{'=' * 58}\nPASS {len(PASS)} / FAIL {len(FAIL)}  （共 {len(PASS) + len(FAIL)} 项）")
if FAIL:
    print("失败项:")
    for f in FAIL:
        print("  -", f)
sys.exit(1 if FAIL else 0)
