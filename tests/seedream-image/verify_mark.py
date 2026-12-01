"""mark 标记预览验收：网格 / 留白偏移定位 / 边界刻度 / 提交模式 / 分辨率自动降档（纯本地，零成本）。

mark 是「先核对再提交」的工作流核心，坐标读数直接依赖它，所以做**像素级**断言：
不只是"命令退出码为 0"，而是去量输出图里留白、刻度与准星的实际像素位置。

运行：  python3 tests/seedream-image/verify_mark.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image

REPO = Path(__file__).resolve().parents[2] / "skills/seedream-image"
sys.path.insert(0, str(REPO / "src"))

import seedream.mark as mark_mod  # noqa: E402

WORK = Path(__file__).resolve().parent / "work_mark"
if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True, exist_ok=True)

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  — {detail}" if detail and not cond else ""))


def mark(*args: str, expect_ok: bool = True) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    env["ARK_API_KEY"] = "test-key"
    env["SEEDREAM_HOME"] = str(WORK / "home")
    p = subprocess.run([sys.executable, "-m", "seedream", "mark", *args],
                       capture_output=True, text=True, env=env, cwd=str(WORK), timeout=300)
    if expect_ok and p.returncode != 0:
        print(f"    !! {p.stderr[-300:]}")
    return p


def mark_json(*args: str) -> dict[str, Any]:
    """带 --json 跑一次，拿结构化结果（像素级断言都基于它）。"""
    return json.loads(mark(*args, "--json").stdout)


# 测试素材：一张真 2K 噪点图（触发自动降档）+ 一张小图 + 一张透明 RGBA PNG
SMALL = WORK / "small.png"
ALPHA_SRC = WORK / "alpha_src.png"
INPLACE = WORK / "inplace.png"
PHOTO = WORK / "photo.png"
BIG = WORK / "huge_px.png"
RATIO = WORK / "huge_ratio.png"

Image.frombytes("RGB", (2496, 1664), os.urandom(2496 * 1664 * 3)).save(PHOTO)
Image.new("RGB", (8000, 6000), (30, 30, 60)).save(BIG)
Image.new("RGB", (20000, 120), (30, 30, 60)).save(RATIO)
Image.new("RGB", (320, 200), (40, 60, 90)).save(SMALL)
Image.new("RGBA", (200, 160), (0, 0, 0, 0)).save(ALPHA_SRC)
Image.new("RGB", (200, 160), (50, 70, 90)).save(INPLACE)

with Image.open(PHOTO) as _probe:
    src_w, src_h = _probe.size

print("1) 网格默认开启与画布几何")
d = mark_json(str(PHOTO))
check("grid 默认 True", d["grid"] is True)
check("左/上留白 > 0，右/下不留白",
      d["margin_left"] > 0 and d["margin_top"] > 0
      and d["output_size"][0] == round(src_w * d["scale"]) + d["margin_left"]
      and d["output_size"][1] == round(src_h * d["scale"]) + d["margin_top"],
      f"{d['output_size']}")
check("默认不主动缩小：小图按原始尺寸（scale=1.0）",
      mark_json(str(SMALL))["scale"] == 1.0)
check("无标记时 fragments 为空", d["fragments"] == [])

d2 = mark_json(str(PHOTO), "--no-grid")
check("--no-grid 时无留白", d2["margin_left"] == 0 and d2["margin_top"] == 0)

print("\n2) 网格刻度与留白偏移像素级核验（回归：准星必须落在图像区而非左上留白角）")
with Image.open(d["preview_path"]) as _raw_im:
    im = _raw_im.convert("RGB")
check("预览图尺寸与 output_size 一致", im.size == tuple(d["output_size"]), f"{im.size}")
check("预览图里有刻度文字（图片外留白区非空）",
      im.crop((0, 0, d["margin_left"], im.size[1])).getbbox() is not None)

ORIGIN_OUT = WORK / "origin_pt.png"
d_origin = mark_json(str(SMALL), "--point", "0,0", "-o", str(ORIGIN_OUT))
with Image.open(ORIGIN_OUT) as _orig_im:
    orig_rgb = _orig_im.convert("RGB")
    tl_corner = orig_rgb.getpixel((1, 1))
    img_origin = orig_rgb.getpixel((d_origin["margin_left"], d_origin["margin_top"]))
check("【回归】--point 0,0 准星画在图像原点 (margin_left, margin_top) 而非留白左上角 (1,1)",
      tl_corner == (14, 16, 26) and img_origin != (40, 60, 90),
      f"corner={tl_corner} img_origin={img_origin}")

print("\n3) 标记渲染与编号顺序")
d3 = mark_json(str(PHOTO), "--point", "100,200:点A", "--box", "300,400,600,700:框B", "--point", "800,900")
check("点数与片段数一致", len(d3["marks"]) == 3 and len(d3["fragments"]) == 3)
check("编号顺序：点选在前、框选在后",
      [m["kind"] for m in d3["marks"]] == ["point", "point", "bbox"], str([m["kind"] for m in d3["marks"]]))
check("内联标签被识别", d3["marks"][0]["label"] == "点A" and d3["marks"][2]["label"] == "框B")
check("fragments 是可直接粘进 prompt 的 <bbox>/<point> 标签",
      d3["fragments"][2].startswith("<bbox>") and d3["fragments"][0].startswith("<point>"))
check("mark 对外只给像素坐标（无归一化字段）",
      all("normalized" not in json.dumps(m, ensure_ascii=False) for m in d3["marks"]))

print("\n4) 边界刻度一致性与越界拦截（回归：网格标了 width/height，mark 必须接受）")
d_edge = mark_json(str(SMALL), "--point", "320,200", "--box", "0,0,320,200")
check("【回归】右/下边界刻度值 (width, height) 在 mark 中合法通过（与 tags.py 一致）",
      d_edge["fragments"] == ["<point>320 200</point>", "<bbox>0 0 320 200</bbox>"],
      str(d_edge["fragments"]))
p = mark(str(PHOTO), "--point", f"{src_w + 10},100", expect_ok=False)
check("点选真正越界被拦", p.returncode != 0 and "超出" in (p.stdout + p.stderr))
d_rev = mark_json(str(PHOTO), "--box", "100,100,50,50")
check("框写反 → 自动纠正为 (50 50 100 100)，不产生错框",
      d_rev["marks"][0]["pixel"] == [50, 50, 100, 100], str(d_rev["marks"][0]["pixel"]))
p = mark(str(PHOTO), "--box", "abc,1,2,3", expect_ok=False)
check("非法数字被拦", p.returncode != 0)

print("\n5) 提交模式（--plain）、透明通道保留与原地覆盖（Windows 文件锁回归）")
PLAIN = WORK / "plain.png"
d5 = mark_json(str(PHOTO), "--box", "300,400,600,700", "--plain", "-o", str(PLAIN))
check("--plain 输出原图尺寸（无留白）", d5["margin_left"] == 0 and d5["margin_top"] == 0)
with Image.open(PLAIN) as _pl:
    pl_size = _pl.size
check("--plain 保持原图宽高比（比例不变）",
      abs(pl_size[0] / pl_size[1] - src_w / src_h) < 0.02, str(pl_size))
check("【核心】--plain 默认严格原图尺寸（提交物不因 2MB 预览上限缩水）",
      d5["auto_scaled"] is False and d5["scale"] == 1.0 and pl_size == (src_w, src_h),
      f"auto_scaled={d5['auto_scaled']} scale={d5['scale']} size={pl_size}")
check("--plain 想控体积可显式传 --max-edge",
      mark_json(str(PHOTO), "--box", "300,400,600,700", "--plain",
                "-o", str(WORK / "p_me.png"), "--max-edge", "1200")["scale"] < 1.0)
_p0 = mark_json(str(SMALL), "--box", "50,50,150,120", "--plain", "-o", str(WORK / "p0.png"), "--max-edge", "0")
with Image.open(WORK / "p0.png") as _p0_im:
    p0_size = _p0_im.size
check("--plain --max-edge 0 → 严格原图尺寸", p0_size == (320, 200), str(p0_size))
check("--plain 至少需要标记（纯网格请去掉 --plain）",
      mark(str(PHOTO), "--plain", expect_ok=False).returncode != 0)
check("--plain 产物可直接当参考图传（存在且非空）", PLAIN.is_file() and PLAIN.stat().st_size > 0)

ALPHA_OUT = WORK / "alpha_plain.png"
mark_json(str(ALPHA_SRC), "--box", "40,40,120,120", "--plain", "-o", str(ALPHA_OUT))
with Image.open(ALPHA_OUT) as _ao:
    check("【回归】透明 PNG 经 --plain -o .png 导出后仍保留 RGBA 透明背景",
          _ao.mode == "RGBA" and _ao.getpixel((2, 2))[3] == 0, f"mode={_ao.mode} px={_ao.getpixel((2, 2))}")

check("【回归】同名路径原地覆盖输出不触发 Windows 文件句柄锁（WinError 32）",
      mark(str(INPLACE), "--point", "20,20", "--plain", "-o", str(INPLACE)).returncode == 0)

print("\n6) 输出格式由后缀决定")
JPG = WORK / "o.jpg"
d6 = mark_json(str(PHOTO), "--point", "10,10", "-o", str(JPG))
with Image.open(JPG) as _jpg_im:
    jpg_fmt = _jpg_im.format
check(".jpg 输出为 JPEG", jpg_fmt == "JPEG", str(jpg_fmt))
check("产物 < 2MB（超出即预览失效）", d6["output_bytes"] < 2 * 1024 * 1024,
      f"{d6['output_bytes'] / 1024:.0f} KB")

print("\n7) 分辨率自动降档与大图缩略纵轴留白（预览可用性保障）")
d_auto = mark_json(str(PHOTO), "--point", "10,10")
check("默认（原始尺寸）产物仍压进 2MB", d_auto["output_bytes"] < 2 * 1024 * 1024,
      f"{d_auto['output_bytes'] / 1024:.0f} KB")
check("【核心】2K 噪点图触发自动降档（并明确告知）",
      d_auto["auto_scaled"] is True and d_auto["scale"] < 1.0 and any("降" in w for w in d_auto["warnings"]),
      f"auto_scaled={d_auto['auto_scaled']} scale={d_auto['scale']} warn={d_auto['warnings']}")
check("自动降档后返回的 pixel 与 fragments 仍保持原图像素",
      d_auto["marks"][0]["pixel"] == [10, 10] and d_auto["fragments"] == ["<point>10 10</point>"])
d7 = mark_json(str(PHOTO), "--point", "10,10", "--max-edge", "0")
check("--max-edge 0 = 强制原始尺寸且不降档",
      d7["auto_scaled"] is False and d7["scale"] == 1.0
      and d7["output_size"][0] == src_w + d7["margin_left"],
      f"{d7['output_size']} scale={d7['scale']}")
check("强制原始尺寸时体积可超 2MB（2K 噪点图）", d7["output_bytes"] > 2 * 1024 * 1024,
      f"{d7['output_bytes'] / 1024:.0f} KB")

print("\n8) mark 是纯本地工具：超限大图与极端缩放纵轴刻度留白")
d8 = mark_json(str(BIG), "--max-edge", "600")
check("超限大图 mark 仍能出预览（不做联网校验）", Path(d8["preview_path"]).is_file())
check("超限大图记录原图尺寸（8000x6000）", d8["image_size"] == [8000, 6000], str(d8["image_size"]))
# 6000（4位数）缩到 <600（3位数）时，左留白必须按 4 位数测量
_, m_left_big, _, _, fnt_big = mark_mod._layout(8000, 6000, 600, True)
assert fnt_big is not None
check("【回归】大图降采样时左留白足以容纳原图 4 位数高度刻度",
      m_left_big >= mark_mod._text_width(fnt_big, "6000") + 8, f"m_left={m_left_big}")

print("\n9) 中文标签与无 CJK 字体优雅降级（真实 monkeypatch 验证）")
d9 = mark_json(str(SMALL), "--box", "50,50,150,120:手部")
check("中文标签被接受且产物生成", d9["marks"][0]["label"] == "手部" and Path(d9["preview_path"]).is_file())

orig_cjk = mark_mod._cjk_available
try:
    mark_mod._cjk_available = lambda: False
    ms = mark_mod.build_marks([], [[50, 50, 150, 120]], (320, 200), box_labels=["手部ABC"])
    res_nocjk = mark_mod.render_preview(str(SMALL), ms, output_path=str(WORK / "nocjk.jpg"))
    check("【回归】无 CJK 字体时剥离非 ASCII 并发出提示而不崩溃",
          res_nocjk["marks"][0]["label"] == "ABC"
          and any("中日韩字体" in w for w in res_nocjk["warnings"]))
finally:
    mark_mod._cjk_available = orig_cjk

print("\n10) 预览图不能当参考图（设计约束的文档化断言）")
check("预览模式带留白（当参考图会污染输入）", d["margin_left"] > 0)
check("提交模式无留白（专为当参考图设计）", d5["margin_left"] == 0)

print(f"\n{'=' * 58}\nPASS {len(PASS)} / FAIL {len(FAIL)}  （共 {len(PASS) + len(FAIL)} 项）")
if FAIL:
    print("失败项:")
    for f in FAIL:
        print("  -", f)
sys.exit(1 if FAIL else 0)
