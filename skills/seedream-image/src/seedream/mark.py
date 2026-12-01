"""
Seedream 标记预览（agent 交互式编辑辅助）

把 agent 想在图上编辑的位置画成可见标记，并输出可直接写进 prompt 的**原图像素**
坐标标签（``<point>`` / ``<bbox>``），让 agent 能"先看一眼核对位置，再提交编辑"。

坐标约定（全流程唯一口径：原图像素）：

- 命令行输入的坐标一律是**原图像素坐标**——agent 从 ``--grid`` 网格刻度上直接读数。
- 本模块所有输出（网格刻度、图上标签块文字、JSON 中的 ``pixel`` 与 ``fragments``）
  **全部是原图像素**，即使预览图因超过 2MB 被自动降档缩放，文字标签依然印原图像素。
- 发送前的接口内部坐标换算由 ``seedream edit`` / ``seedream split`` 自动完成。

渲染分三层，顺序不可调换：

1. 半透明填充（框选区域底色）
2. 描边（十字准星 / 矩形边框）
3. 标签块（必须最上层，否则会被前面两层的填充覆盖）
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .config import PREVIEW_MAX_BYTES, resolve_home

# 标记配色：高对比、彼此可区分，10 色循环
PALETTE: list[str] = [
    "#ff5c8a", "#7c5cff", "#00a7e1", "#00b894", "#ff9f1c",
    "#e84393", "#2d9cdb", "#9b5de5", "#f15bb5", "#43aa8b",
]

# 拉丁字体：数字刻度用，字形更紧凑清晰
LATIN_FONTS: list[str] = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]

# 中日韩字体：覆盖 Linux / macOS（含 macOS 15 Sequoia）/ Windows
CJK_FONTS: list[str] = [
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:/Windows/Fonts/msyh.ttc",
]

GRID_STEPS: int = 10
MARGIN_MIN: int = 34
TICK_FONT_RATIO: float = 0.0135
CHIP_GAP: int = 6
CHIP_PAD_X: int = 8
CHIP_PAD_Y: int = 5


@dataclass
class Mark:
    """一个待绘制标记，坐标一律是原图像素。"""

    kind: str                      # "point" | "bbox"
    px: list[int]                  # 原图像素坐标（point: [x,y]；bbox: [x1,y1,x2,y2]）
    label: str = ""
    color: tuple[int, int, int] = (255, 255, 255)

    def fragment(self) -> str:
        """生成可直接粘进 prompt 的原图像素坐标标签片段。

        换算由 ``seedream edit`` / ``seedream split`` 在发送前自动完成。

        :return: ``<point>x y</point>`` 或 ``<bbox>x1 y1 x2 y2</bbox>`` 字符串
        """
        coords = " ".join(str(v) for v in self.px)
        tag = "point" if self.kind == "point" else "bbox"
        return f"<{tag}>{coords}</{tag}>"


# ── 基础工具 ──────────────────────────────────────────────────────────────────


def _first_existing(paths: Sequence[str]) -> str | None:
    for path in paths:
        if os.path.exists(path):
            return path
    return None


def _font_size(font: ImageFont.FreeTypeFont | ImageFont.ImageFont) -> int:
    """安全获取字体字号（兼容无 .size 属性的位图回退字体）。"""
    return int(getattr(font, "size", 12))


def _load_font(
    size: int,
    cjk: bool = False,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载可缩放字体（找不到 TrueType 时回退默认字体）。"""
    candidates = CJK_FONTS + LATIN_FONTS if cjk else LATIN_FONTS + CJK_FONTS
    path = _first_existing(candidates)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _needs_cjk(*texts: str) -> bool:
    """判断文本是否含非 ASCII 字符（需要中文/多语言字体）。"""
    return any(not ch.isascii() for text in texts for ch in text)


def _cjk_available() -> bool:
    return _first_existing(CJK_FONTS) is not None


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    raw = value.lstrip("#")
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


class _ChipPlacer:
    """标签块排布器：候选位择优 + 已放置矩形避让，保证不被遮挡、不出画布。"""

    def __init__(self, bounds: tuple[int, int, int, int]) -> None:
        self.left, self.top, self.right, self.bottom = bounds
        self.placed: list[tuple[int, int, int, int]] = []

    def _fits(self, rect: tuple[int, int, int, int]) -> bool:
        x1, y1, x2, y2 = rect
        if x1 < self.left or y1 < self.top or x2 > self.right or y2 > self.bottom:
            return False
        for px1, py1, px2, py2 in self.placed:
            if x1 < px2 + CHIP_GAP and px1 - CHIP_GAP < x2 and y1 < py2 + CHIP_GAP and py1 - CHIP_GAP < y2:
                return False
        return True

    def place(
        self,
        anchor: tuple[int, int, int, int],
        chip_w: int,
        chip_h: int,
        gap: int,
    ) -> tuple[int, int]:
        """按优先级挑选标签位置，返回标签左上角坐标。"""
        ax1, ay1, ax2, ay2 = anchor
        candidates = [
            (ax1, ay1 - gap - chip_h),              # 1 上方左对齐（首选：不压住标记区域）
            (ax1, ay2 + gap),                       # 2 下方左对齐
            (ax2 - chip_w, ay1 - gap - chip_h),     # 3 上方右对齐
            (ax1 + gap, ay1 + gap),                 # 4 标记内部左上
            (ax2 + gap, ay1),                       # 5 右侧
            (ax2 - chip_w, ay2 + gap),              # 6 下方右对齐
            (ax1, ay2 + gap * 2 + chip_h),          # 7 再往下一行（堆叠避让）
            (ax2 + gap, ay2 - chip_h),              # 8 右侧靠下
        ]
        fallback: tuple[int, int] | None = None
        for cx, cy in candidates:
            cx = _clamp(cx, self.left, max(self.left, self.right - chip_w))
            cy = _clamp(cy, self.top, max(self.top, self.bottom - chip_h))
            rect = (cx, cy, cx + chip_w, cy + chip_h)
            if self._fits(rect):
                self.placed.append(rect)
                return cx, cy
            if fallback is None:
                fallback = (cx, cy)

        assert fallback is not None
        cx, cy = fallback
        self.placed.append((cx, cy, cx + chip_w, cy + chip_h))
        return cx, cy


# ── 渲染 ──────────────────────────────────────────────────────────────────────


def _text_width(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, text: str) -> int:
    """测量文本宽度（优先用字体自带度量，退化时按字宽估算）。"""
    try:
        return round(font.getlength(text))
    except (AttributeError, TypeError):
        return round(len(text) * _font_size(font) * 0.62)


def _grid_ticks(width: int, height: int) -> tuple[list[int], list[int]]:
    """返回需要标注刻度的横纵坐标（**原图像素**，含右边界 width 与下边界 height）。"""
    xs = [round(width * i / GRID_STEPS) for i in range(1, GRID_STEPS)] + [width]
    ys = [0] + [round(height * i / GRID_STEPS) for i in range(1, GRID_STEPS)] + [height]
    return xs, ys


def _draw_grid(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    scale: float = 1.0,
    x_ticks: Sequence[int] | None = None,
    y_ticks: Sequence[int] | None = None,
) -> None:
    """在图片区域叠加坐标网格，刻度数字一律画在图片外的上方与左侧留白区。"""
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    fsize = _font_size(font)
    line_color = (255, 255, 255, 105)
    line_w = max(1, width // 1400)
    pad = max(4, round(fsize * 0.35))
    ink = (255, 255, 255, 235)

    edge = (255, 255, 255, 160)
    d.line([(left, top), (right - 1, top)], fill=edge, width=line_w)
    d.line([(left, top), (left, bottom - 1)], fill=edge, width=line_w)

    for i in range(1, GRID_STEPS):
        x = left + round(width * i / GRID_STEPS)
        y = top + round(height * i / GRID_STEPS)
        d.line([(x, top), (x, bottom)], fill=line_color, width=line_w)
        d.line([(left, y), (right, y)], fill=line_color, width=line_w)

    ty = max(0, top - pad - fsize)
    for value in (x_ticks or []):
        x = left + round(value * scale)
        label = str(value)
        tw = _text_width(font, label)
        tx = _clamp(round(x - pad - tw), 0, max(0, canvas.width - tw - 1))
        d.text((tx, ty), label, font=font, fill=ink)

    for value in (y_ticks or []):
        y = top + round(value * scale)
        label = str(value)
        tw = _text_width(font, label)
        tx = _clamp(round(left - pad - tw), 0, max(0, canvas.width - tw - 1))
        d.text(
            (tx, _clamp(round(y - pad - fsize), 0, max(0, canvas.height - fsize - 1))),
            label, font=font, fill=ink,
        )

    canvas.alpha_composite(layer)


def _draw_fills(canvas: Image.Image, drawn_marks: Sequence[Mark]) -> None:
    """第 1 层：框选区域的半透明底色（单独一层，避免覆盖描边）。"""
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for mark in drawn_marks:
        if mark.kind == "bbox":
            x1, y1, x2, y2 = mark.px
            d.rectangle([x1, y1, x2, y2], fill=mark.color + (40,))
    canvas.alpha_composite(layer)


def _draw_strokes(canvas: Image.Image, drawn_marks: Sequence[Mark], unit: int) -> None:
    """第 2 层：十字准星与矩形边框（白色光晕打底，明暗背景都看得见）。"""
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    lw = max(3, unit)
    halo = lw + max(2, unit // 2)
    halo_color = (255, 255, 255, 235)

    for mark in drawn_marks:
        if mark.kind == "point":
            x, y = mark.px
            r = max(14, unit * 4)
            for color, w in ((halo_color, halo), (mark.color + (255,), lw)):
                d.ellipse([x - r, y - r, x + r, y + r], outline=color, width=w)
                d.line([(x - r * 1.8, y), (x + r * 1.8, y)], fill=color, width=w)
                d.line([(x, y - r * 1.8), (x, y + r * 1.8)], fill=color, width=w)
        else:
            x1, y1, x2, y2 = mark.px
            d.rectangle([x1, y1, x2, y2], outline=halo_color, width=halo)
            d.rectangle([x1, y1, x2, y2], outline=mark.color + (255,), width=lw)

    canvas.alpha_composite(layer)


def _draw_chips(
    canvas: Image.Image,
    orig_marks: Sequence[Mark],
    drawn_marks: Sequence[Mark],
    placer: _ChipPlacer,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    unit: int,
) -> None:
    """第 3 层：标签块。

    注意：标签文字必须取自 ``orig_marks``（**原图像素**，不受缩放影响），
    而几何锚点位置取自 ``drawn_marks``（已含 ``m_left/m_top`` 留白偏移与缩放）。
    """
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    fsize = _font_size(font)
    gap = max(CHIP_GAP, unit * 2)
    for index, (orig, drawn) in enumerate(zip(orig_marks, drawn_marks), start=1):
        text = f"#{index} {orig.fragment()}"
        if orig.label:
            text += f" {orig.label}"
        text_w = _text_width(font, text)
        text_h = fsize
        chip_w, chip_h = text_w + CHIP_PAD_X * 2, text_h + CHIP_PAD_Y * 2
        if drawn.kind == "point":
            x, y = drawn.px
            r = max(14, unit * 4)
            anchor = (x - r, y - r, x + r, y + r)
        else:
            anchor = (drawn.px[0], drawn.px[1], drawn.px[2], drawn.px[3])
        cx, cy = placer.place(anchor, chip_w, chip_h, gap)
        d.rectangle([cx, cy, cx + chip_w, cy + chip_h], fill=orig.color + (235,))
        d.text((cx + CHIP_PAD_X, cy + CHIP_PAD_Y - fsize // 6), text, font=font,
               fill=(255, 255, 255, 255))
    canvas.alpha_composite(layer)


# ── 对外入口 ──────────────────────────────────────────────────────────────────


def build_marks(
    points: Sequence[Sequence[int]],
    boxes: Sequence[Sequence[int]],
    image_size: tuple[int, int],
    point_labels: Sequence[str] | None = None,
    box_labels: Sequence[str] | None = None,
) -> list[Mark]:
    """把命令行给的坐标整理成 Mark 列表（**坐标一律是原图像素**）。

    上界包含 ``width`` 与 ``height``（与 ``_grid_ticks`` 右/下边界刻度及 ``tags.py`` 严格一致），
    确保从网格读出的贴边坐标可直接用于 ``mark`` 核对与 ``edit`` 提交。

    标记编号顺序：**点选在前、框选在后**。

    :param points: 点选坐标序列，每项 ``[x, y]``（原图像素，``0 <= x <= width``）
    :param boxes: 框选坐标序列，每项 ``[x1, y1, x2, y2]``（原图像素）
    :param image_size: 原图 ``(宽, 高)``
    :param point_labels: 与 ``points`` 一一对应的标签
    :param box_labels: 与 ``boxes`` 一一对应的标签
    :return: Mark 列表
    :raises ValueError: 坐标数量不对或超出范围
    """
    width, height = image_size
    if width <= 0 or height <= 0:
        raise ValueError(f"图片尺寸必须为正数: {width}x{height}")

    marks: list[Mark] = []

    for coords in points:
        if len(coords) != 2:
            raise ValueError(f"点选坐标需要 2 个值（x,y），收到 {len(coords)} 个: {coords}")
        x, y = int(coords[0]), int(coords[1])
        if not (0 <= x <= width and 0 <= y <= height):
            raise ValueError(f"点选坐标超出图片范围 {width}x{height}: ({x}, {y})")
        marks.append(Mark("point", [x, y]))

    for coords in boxes:
        if len(coords) != 4:
            raise ValueError(f"框选坐标需要 4 个值（x1,y1,x2,y2），收到 {len(coords)} 个: {coords}")
        x1, y1, x2, y2 = (int(v) for v in coords)
        if not (0 <= x1 <= width and 0 <= y1 <= height and 0 <= x2 <= width and 0 <= y2 <= height):
            raise ValueError(f"框选坐标超出图片范围 {width}x{height}: {list(coords)}")
        if x1 > x2:
            x1, x2 = x2, x1
        if y1 > y2:
            y1, y2 = y2, y1
        marks.append(Mark("bbox", [x1, y1, x2, y2]))

    for index, mark in enumerate(marks):
        mark.color = _hex_to_rgb(PALETTE[index % len(PALETTE)])

    plabels = list(point_labels or []) + [""] * max(0, len(points) - len(point_labels or []))
    blabels = list(box_labels or []) + [""] * max(0, len(boxes) - len(box_labels or []))
    for mark, text in zip(marks, plabels + blabels):
        if text:
            mark.label = text

    return marks


def _layout(
    width: int,
    height: int,
    max_edge: int,
    use_grid: bool,
) -> tuple[float, int, int, int, ImageFont.FreeTypeFont | ImageFont.ImageFont | None]:
    """求解输出布局：``(缩放比, 左留白, 上留白, 刻度字号, 刻度字体)``。"""
    if not use_grid:
        scale = min(1.0, max_edge / max(width, height)) if max_edge > 0 else 1.0
        return scale, 0, 0, 0, None

    scale = min(1.0, max_edge / max(width, height)) if max_edge > 0 else 1.0

    def solve(
        scale_value: float,
    ) -> tuple[int, int, int, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
        """按给定缩放比推导 (左留白, 上留白, 字号, 字体)。"""
        disp_w = max(1, round(width * scale_value))
        disp_h = max(1, round(height * scale_value))
        base = max(disp_w, disp_h)
        size = max(12, round(base * TICK_FONT_RATIO))
        fnt = _load_font(size)
        pd = max(4, round(size * 0.35))
        # 纵轴刻度标注的是原图像素高度 str(height)，必须按 height 而非缩放后的 disp_h 预留左留白！
        widest_y = _text_width(fnt, str(height))
        m_left = max(MARGIN_MIN, widest_y + pd * 2, size + pd * 2)
        m_top = max(MARGIN_MIN, size + pd * 2)
        return m_left, m_top, size, fnt

    m_left = m_top = MARGIN_MIN
    font_size, font = 0, None
    for _ in range(10):
        m_left, m_top, font_size, font = solve(scale)
        if max_edge <= 0:
            break
        disp_w = max(1, round(width * scale))
        disp_h = max(1, round(height * scale))
        if max(disp_w + m_left, disp_h + m_top) <= max_edge:
            break
        scale *= max_edge / max(disp_w + m_left, disp_h + m_top)

    if max_edge > 0:
        while scale > 0.05:
            disp_w = max(1, round(width * scale))
            disp_h = max(1, round(height * scale))
            m_left, m_top, font_size, font = solve(scale)
            if max(disp_w + m_left, disp_h + m_top) <= max_edge:
                break
            scale *= 0.97

    return scale, m_left, m_top, font_size, font


def render_preview(
    image_path: str,
    marks: Sequence[Mark],
    grid: bool = True,
    output_path: str | None = None,
    plain: bool = False,
    max_edge: int | None = None,
    target_bytes: int | None = None,
) -> dict[str, Any]:
    """渲染带标记的预览图或纯标记提交图。

    :param image_path: 原图路径
    :param marks: Mark 序列（可为空——只看网格读坐标）
    :param grid: 预览模式下是否叠加坐标网格（默认开启）
    :param output_path: 输出路径，默认写入 ``.seedream/mark/<uid>.jpg``
    :param plain: 提交模式，输出纯标记图（无网格、无文字；导出 png/webp 时保留原图透明通道）
    :param max_edge: 输出最长边上限（像素）。``None`` = 自动；``0`` = 严格原尺寸不降档
    :param target_bytes: 产物体积上限，默认 2MB
    :return: 结果字典，含 preview_path / output_bytes / auto_scaled / marks / fragments
    :raises FileNotFoundError: 原图不存在
    :raises ValueError: 路径是目录或 Pillow 无法识别图片格式
    """
    if os.path.isdir(image_path):
        raise ValueError(f"原图路径是目录而非文件: {image_path}")
    if not os.path.isfile(image_path):
        raise FileNotFoundError(f"原图不存在: {image_path}")

    # 用 with 显式关闭文件句柄，避免 Windows NTFS 锁死原图（支持同名 -o 原地覆盖与即时清理）
    try:
        with Image.open(image_path) as opened:
            opened.load()
            source = opened.copy()
    except OSError as e:
        raise ValueError(f"无法读取图片（Pillow 不支持该格式？）: {image_path} ({e})") from e

    width, height = source.size
    use_grid = grid and not plain
    limit_bytes = PREVIEW_MAX_BYTES if target_bytes is None else target_bytes
    cap = 0 if (max_edge is None or max_edge <= 0) else max_edge
    auto_fit = max_edge != 0

    warnings: list[str] = []

    render_marks = [Mark(m.kind, list(m.px), m.label, m.color) for m in marks]
    chip_texts = [f"#{i} {m.fragment()} {m.label}".strip()
                  for i, m in enumerate(render_marks, start=1)]
    use_cjk_font = _needs_cjk(*chip_texts)
    if use_cjk_font and not _cjk_available():
        warnings.append("系统缺少中日韩字体，标签中的非 ASCII 字符已移除（不影响坐标）")
        for mark in render_marks:
            mark.label = "".join(ch for ch in mark.label if ch.isascii())
        use_cjk_font = _needs_cjk(
            *[f"#{i} {m.fragment()} {m.label}" for i, m in enumerate(render_marks, 1)]
        )

    if output_path is None:
        output_dir = resolve_home() / "mark"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = str(output_dir / f"{uuid.uuid4().hex[:12]}.jpg")
    else:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    suffix = Path(output_path).suffix.lower()
    preserve_alpha = plain and suffix in (".png", ".webp")

    def compose(cap_px: int) -> dict[str, Any]:
        """按给定最长边上限渲染一张画布（``cap_px=0`` 表示不缩放）。"""
        scale, m_left, m_top, _fs, tick_font = _layout(width, height, cap_px, use_grid)
        disp_w, disp_h = max(1, round(width * scale)), max(1, round(height * scale))
        img = source.resize((disp_w, disp_h), Image.LANCZOS) if scale < 1.0 else source
        bg_rgba = (0, 0, 0, 0) if preserve_alpha else (14, 16, 26, 255)
        canvas = Image.new("RGBA", (disp_w + m_left, disp_h + m_top), bg_rgba)
        canvas.alpha_composite(img.convert("RGBA"), (m_left, m_top))
        box = (m_left, m_top, m_left + disp_w, m_top + disp_h)

        # 绘制坐标 = 留白偏移 (m_left, m_top) + 原图像素 × scale（夹在图像显示区内）
        drawn: list[Mark] = []
        for mark in render_marks:
            if mark.kind == "point":
                dx = m_left + _clamp(round(mark.px[0] * scale), 0, disp_w - 1)
                dy = m_top + _clamp(round(mark.px[1] * scale), 0, disp_h - 1)
                drawn.append(Mark("point", [dx, dy], mark.label, mark.color))
            else:
                x1 = m_left + _clamp(round(mark.px[0] * scale), 0, disp_w - 1)
                y1 = m_top + _clamp(round(mark.px[1] * scale), 0, disp_h - 1)
                x2 = m_left + _clamp(round(mark.px[2] * scale), 0, disp_w - 1)
                y2 = m_top + _clamp(round(mark.px[3] * scale), 0, disp_h - 1)
                x2 = max(x1 + 1, min(m_left + disp_w - 1, x2))
                y2 = max(y1 + 1, min(m_top + disp_h - 1, y2))
                drawn.append(Mark("bbox", [x1, y1, x2, y2], mark.label, mark.color))

        unit = max(2, round(max(disp_w, disp_h) / 900))
        chip_font = _load_font(max(14, round(max(disp_w, disp_h) / 78)), cjk=use_cjk_font)
        x_ticks, y_ticks = _grid_ticks(width, height) if use_grid else ([], [])
        if use_grid and tick_font:
            _draw_grid(canvas, box, tick_font, scale, x_ticks, y_ticks)
        if drawn:
            _draw_fills(canvas, drawn)
            _draw_strokes(canvas, drawn, unit)
            if not plain:
                _draw_chips(canvas, render_marks, drawn, _ChipPlacer(box), chip_font, unit)
        return {
            "canvas": canvas, "scale": scale, "margin_left": m_left, "margin_top": m_top,
            "disp_w": disp_w, "disp_h": disp_h, "x_ticks": x_ticks, "y_ticks": y_ticks,
        }

    def save(canvas: Image.Image) -> None:
        if preserve_alpha:
            if suffix == ".webp":
                canvas.save(output_path, quality=92)
            else:
                canvas.save(output_path, optimize=True)
            return
        rgb = canvas.convert("RGB")
        if suffix in (".jpg", ".jpeg", ".webp"):
            rgb.save(output_path, quality=92)
        else:
            rgb.save(output_path, optimize=True)

    state = compose(cap)
    save(state["canvas"])
    auto_scaled = False

    if auto_fit and limit_bytes > 0:
        for _ in range(8):
            current = os.path.getsize(output_path)
            if current < limit_bytes:
                break
            factor = max(0.55, min(0.95, (limit_bytes / current) ** 0.5 * 0.97))
            longest = max(state["disp_w"], state["disp_h"])
            new_cap = max(320, round(longest * factor))
            if new_cap >= longest:
                break
            state = compose(new_cap)
            save(state["canvas"])
            auto_scaled = True

    output_bytes = os.path.getsize(output_path)
    if auto_scaled:
        warnings.append(
            f"产物超过 {limit_bytes / 1024 / 1024:.0f}MB 预览上限，已自动降到 "
            f"{state['disp_w']}x{state['disp_h']}（{output_bytes / 1024:.0f}KB）；"
            f"要强制原始尺寸请加 --max-edge 0"
        )

    return {
        "status": "success",
        "preview_path": os.path.abspath(output_path),
        "image_path": os.path.abspath(image_path),
        "image_size": [width, height],
        "output_size": list(state["canvas"].size),
        "output_bytes": output_bytes,
        "scale": round(state["scale"], 4),
        "auto_scaled": auto_scaled,
        "grid": use_grid,
        "plain": plain,
        "margin_left": state["margin_left"],
        "margin_top": state["margin_top"],
        "cjk_font": use_cjk_font,
        "warnings": warnings,
        # 全链路统一为原图像素口径，pixel 与 fragments 均不含任何归一化值
        "tick_labels": {"x": state["x_ticks"], "y": state["y_ticks"]},
        "marks": [
            {
                "index": index,
                "kind": mark.kind,
                "color": "#%02x%02x%02x" % mark.color,
                "pixel": mark.px,
                "label": mark.label,
            }
            for index, mark in enumerate(render_marks, start=1)
        ],
        "fragments": [mark.fragment() for mark in render_marks],
    }
