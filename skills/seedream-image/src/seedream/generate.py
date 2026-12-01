"""
Seedream 图像生成核心函数模块（支持 Seedream 5.5 / 5.0 Pro / 5.0 Flash）

提供文生图、图生图、原生 RGBA 生成、交互编辑、精细图层拆分与富文本 OCR 的纯函数接口，
不包含 CLI 代码。任务记录（run.json / inputs / outputs）由 :mod:`seedream.run` 负责，
本模块只负责"把请求发出去、把产物与结构化字段落盘"。
"""

from __future__ import annotations

import base64
import math
import os
import re
import time
import urllib.parse
import uuid
from typing import Any

import httpx

from .config import (
    IMAGE_FORMAT_MAP,
    LAYER_ALLOWED_FORMATS,
    MAX_REF_ASPECT,
    MAX_REF_BYTES,
    MAX_REF_PIXELS,
    MIN_LAYER_PIXELS,
    MIN_REF_EDGE,
    MIN_REF_PIXELS,
    resolve_api_base,
    resolve_api_key,
    resolve_model,
)
from .run import parse_data_url, probe_bytes_dimensions, read_image_dimensions

# ── 共享 HTTP 客户端（连接池复用）──────────────────────────────────────────────

_http_client: httpx.Client | None = None


def _get_client() -> httpx.Client:
    """获取模块级 httpx.Client（连接池复用）。

    超时**按请求传**（``client.post(..., timeout=...)``），不改写共享实例的状态——
    否则并发或连续调用会互相覆盖超时设置。
    """
    global _http_client
    if _http_client is None:
        _http_client = httpx.Client()
    return _http_client


# ── API 重试配置 ──────────────────────────────────────────────────────────────

_MAX_RETRIES: int = 3
_RETRY_BACKOFF: float = 1.5  # 指数退避基数（秒）

# ── 输出格式映射 ──────────────────────────────────────────────────────────────

_FORMAT_TO_EXT: dict[str, str] = {
    "png": "png", "jpeg": "jpg", "jpg": "jpg", "webp": "webp",
}

# 常见明确不支持的媒体后缀（仅用于 URL 快速拦截，无扩展名的签名链接原样放行）
_KNOWN_UNSUPPORTED_URL_EXTS: set[str] = {
    ".svg", ".pdf", ".psd", ".ico", ".avif", ".mp4", ".mov", ".webm",
}


# ── 工具函数 ──────────────────────────────────────────────────────────────────


def normalize_coords(
    img_width: int, img_height: int,
    *coords: int,
) -> tuple[int, ...]:
    """
    将像素坐标转换为 Seedream 5 系列交互编辑所需的归一化坐标 (0-999)。

    点选: normalize_coords(w, h, x, y) -> (x_norm, y_norm)
    框选: normalize_coords(w, h, x1, y1, x2, y2) -> (x1_norm, y1_norm, x2_norm, y2_norm)

    坐标系统: (0,0) = 左上角, (999,999) = 右下角
    公式: norm = clamp(round(px / 尺寸 * 1000), 0, 999)

    :param img_width: 图片宽度（像素，必须 > 0）
    :param img_height: 图片高度（像素，必须 > 0）
    :param coords: 2 个坐标（点选）或 4 个坐标（框选）
    :return: 归一化后的坐标元组，每个值被 clamp 到 [0, 999]
    :raises ValueError: 坐标数量不是 2 或 4，或图片尺寸非正
    """
    if img_width <= 0 or img_height <= 0:
        raise ValueError(f"图片尺寸必须为正数，当前 width={img_width}, height={img_height}")

    def _norm(px: int, size: int) -> int:
        return max(0, min(999, round(px / size * 1000)))

    n = len(coords)
    if n == 2:
        x, y = coords
        return (_norm(x, img_width), _norm(y, img_height))
    if n == 4:
        x1, y1, x2, y2 = coords
        return (
            _norm(x1, img_width), _norm(y1, img_height),
            _norm(x2, img_width), _norm(y2, img_height),
        )
    raise ValueError("需要 2 个坐标（点选）或 4 个坐标（框选）")


# ── API 调用 ──────────────────────────────────────────────────────────────────


def _get_headers() -> dict[str, str]:
    """动态读取环境变量并构建 API 请求头。"""
    api_key = resolve_api_key()
    if not api_key:
        raise ValueError("请设置 ARK_API_KEY 或 MODEL_IMAGE_API_KEY 或 MODEL_AGENT_API_KEY 环境变量")
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }


def _build_request_body(item: dict[str, Any]) -> dict[str, Any]:
    """构建图像生成接口请求体。

    ⚠️ 维护者注意：几个关键参数**必须显式下发**，不能依赖接口默认值——
    - ``watermark`` 接口默认 ``true``（不传就带"AI 生成"水印）
    - ``output_format`` 接口默认因模型而异（5.5 默认 ``png``，5.0 默认 ``jpeg``）
    - ``background`` 接口默认因模型而异（5.5 默认 ``auto``，5.0 默认 ``opaque``；且图层拆分场景禁止传）
    - ``response_format`` 接口默认 ``url``（链接 24 小时后失效）
    CLI 统一显式覆盖这些字段，保证跨模型调用行为确定一致。

    :param item: 任务参数，包含 model、prompt、size、image 等字段
    :return: 发送给 API 的请求体字典
    """
    model_id = item.get("model") or resolve_model().model_id
    body: dict[str, Any] = {"model": model_id}

    # 图层拆分场景下 prompt 为可选参数：不传时模型自动识别主要元素
    prompt = item.get("prompt")
    if prompt:
        body["prompt"] = prompt

    supported_fields: list[str] = [
        "size", "response_format", "watermark", "image",
        "output_format", "optimize_prompt_options",
        "layer_decomposition", "layer_decomposition_options",
        "background",
    ]
    for field in supported_fields:
        if field in item and item[field] is not None:
            body[field] = item[field]

    return body


def _call_api(item: dict[str, Any], timeout: int) -> dict[str, Any]:
    """调用火山方舟图像生成 API（含指数退避重试）。

    :param item: 任务参数
    :param timeout: API 超时秒数
    :return: API 返回的 JSON 响应
    :raises httpx.HTTPStatusError: HTTP 非 2xx（不可重试的状态码直接抛出）
    :raises httpx.RequestError: 网络层错误（重试耗尽后抛出）
    """
    url = f"{resolve_api_base()}/images/generations"
    body = _build_request_body(item)
    client = _get_client()

    last_error: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = client.post(url, headers=_get_headers(), json=body,
                               timeout=httpx.Timeout(float(timeout)))
            if resp.status_code >= 400:
                detail = resp.text
                try:
                    parsed = resp.json()
                    if isinstance(parsed, dict) and "error" in parsed:
                        detail = str(parsed["error"])
                except (ValueError, TypeError):
                    pass
                # 4xx 错误（非 429）不可重试，直接抛出
                if resp.status_code != 429 and resp.status_code < 500:
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code} {resp.reason_phrase}: {detail}",
                        request=resp.request,
                        response=resp,
                    )
                # 429 / 5xx 可重试
                last_error = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code} {resp.reason_phrase}: {detail}",
                    request=resp.request,
                    response=resp,
                )
            else:
                return resp.json()
        except httpx.RequestError as e:
            last_error = e

        if attempt < _MAX_RETRIES - 1:
            wait = _RETRY_BACKOFF ** (attempt + 1)
            time.sleep(wait)

    raise last_error  # type: ignore[arg-type]


def _download_image(url: str, output_dir: str, filename: str, ext: str) -> str:
    """从 URL 下载图片并保存到本地。

    :param url: 图片 URL
    :param output_dir: 输出目录
    :param filename: 文件名（不含扩展名）
    :param ext: 文件扩展名
    :return: 保存的图片绝对路径
    """
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"{filename}.{ext}")
    client = _get_client()
    resp = client.get(url, timeout=httpx.Timeout(120.0))
    resp.raise_for_status()
    with open(path, "wb") as f:
        f.write(resp.content)
    return os.path.abspath(path)


def _save_b64(b64_data: str, output_dir: str, filename: str, ext: str) -> str:
    """解码 base64 并保存到本地。

    :param b64_data: Base64 编码的图片数据
    :param output_dir: 输出目录
    :param filename: 文件名（不含扩展名）
    :param ext: 文件扩展名
    :return: 保存的图片绝对路径
    """
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"{filename}.{ext}")
    with open(path, "wb") as f:
        f.write(base64.b64decode(b64_data))
    return os.path.abspath(path)


def suggest_reference_size(width: int, height: int) -> tuple[int, int]:
    """
    给出把参考图等比缩小到官方像素上限（3600 万像素）以内的建议尺寸。

    :param width: 原图宽度（正整数）
    :param height: 原图高度（正整数）
    :return: 建议的 ``(新宽度, 新高度)`` 元组
    :raises ValueError: 宽高非正
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"图片宽高必须为正数: {width}x{height}")
    ratio = (MAX_REF_PIXELS / (width * height)) ** 0.5
    if ratio >= 1:
        return width, height
    return max(MIN_REF_EDGE + 1, int(width * ratio)), max(MIN_REF_EDGE + 1, int(height * ratio))


def suggest_layer_scale_up(width: int, height: int) -> tuple[int, int]:
    """
    给出把小图等比放大到图层拆分像素下限（``512×512 = 262144``）之上的建议尺寸。

    使用向上取整 ``math.ceil``，确保返回的 ``new_w * new_h >= MIN_LAYER_PIXELS`` 恒成立，
    避免四舍五入后乘积仍差几百像素导致用户按建议缩放后再次被拒。

    :param width: 原图宽度（正整数）
    :param height: 原图高度（正整数）
    :return: 建议的 ``(新宽度, 新高度)`` 元组
    :raises ValueError: 宽高非正
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"图片宽高必须为正数: {width}x{height}")
    if width * height >= MIN_LAYER_PIXELS:
        return max(MIN_REF_EDGE + 1, width), max(MIN_REF_EDGE + 1, height)
    ratio = (MIN_LAYER_PIXELS / (width * height)) ** 0.5
    return max(MIN_REF_EDGE + 1, math.ceil(width * ratio)), max(MIN_REF_EDGE + 1, math.ceil(height * ratio))


def _validate_reference_metrics(
    num_bytes: int,
    dims: tuple[int, int] | None,
    label: str,
) -> None:
    """对本地文件或 Data URI 的字节大小与宽高像素执行统一的官方图生图限制预检。"""
    size_mb = num_bytes / (1024 * 1024)
    if num_bytes > MAX_REF_BYTES:
        raise ValueError(
            f"参考图超过 {MAX_REF_BYTES // (1024 * 1024)} MB 限制: {label}（{size_mb:.1f} MB）。"
            f"可先压缩再传入"
        )

    if dims is None:
        return
    width, height = dims

    if min(width, height) <= MIN_REF_EDGE:
        raise ValueError(
            f"参考图宽高必须大于 {MIN_REF_EDGE}px: {label}（{width}x{height}）"
        )
    pixels = width * height
    if pixels < MIN_REF_PIXELS:
        raise ValueError(f"参考图总像素过小: {label}（{pixels}，下限 {MIN_REF_PIXELS}）")

    aspect = width / height
    if aspect > MAX_REF_ASPECT or aspect < 1 / MAX_REF_ASPECT:
        raise ValueError(
            f"参考图宽高比超出 [1/{MAX_REF_ASPECT:.0f}, {MAX_REF_ASPECT:.0f}]: "
            f"{label}（{width}x{height}，比例 {aspect:.2f}）"
        )

    if pixels > MAX_REF_PIXELS:
        new_w, new_h = suggest_reference_size(width, height)
        raise ValueError(
            f"参考图总像素超限: {label}（{width}x{height} = {pixels / 10000:.0f} 万像素，"
            f"上限 {MAX_REF_PIXELS // 10000} 万像素）。"
            f"建议先等比缩放到 {new_w}x{new_h} 再传入——这一步交给你决定，不会自动改图"
        )


def _check_reference_limits(path: str) -> None:
    """校验本地参考图是否超出官方图生图限制。"""
    _validate_reference_metrics(os.path.getsize(path), probe_image_size(path), path)


def _url_path_ext(url: str) -> str:
    """提取 http(s) URL 路径部分的小写文件扩展名（剥离查询串与锚点）。"""
    parsed_path = urllib.parse.urlsplit(url).path
    return os.path.splitext(parsed_path)[1].lower()


def check_layer_decomposition_limits(ref: str) -> None:
    """校验图片引用（本地路径 / Data URI / URL）是否满足**图层拆分**对输入图的专属限制。

    官方对图层拆分比普通图生图更严：格式仅 ``png`` / ``jpeg``，总像素 ``[512×512, 6000×6000]``。

    :param ref: 本地图片路径、Data URI 或网络 URL
    :raises ValueError: 不满足图层拆分限制
    """
    low = ref.strip().lower()
    if low.startswith(("http://", "https://")):
        ext = _url_path_ext(ref)
        if ext and (ext in IMAGE_FORMAT_MAP or ext in _KNOWN_UNSUPPORTED_URL_EXTS) and ext not in LAYER_ALLOWED_FORMATS:
            raise ValueError(
                f"图层拆分仅支持 png / jpeg 输入: {ref}（URL 后缀为 {ext}）。请先转成 png 再传入"
            )
        return

    if low.startswith("data:"):
        fmt, raw = parse_data_url(ref)
        if fmt not in ("png", "jpeg"):
            raise ValueError(
                f"图层拆分仅支持 png / jpeg 输入: data URI（当前 image/{fmt}）。请先转成 png 再传入"
            )
        dims = probe_bytes_dimensions(raw)
        label = "data URI"
    else:
        ext = os.path.splitext(ref)[1].lower()
        if ext not in LAYER_ALLOWED_FORMATS:
            raise ValueError(
                f"图层拆分仅支持 png / jpeg 输入: {ref}（当前 {ext or '无扩展名'}）。"
                f"请先转成 png 再传入"
            )
        dims = probe_image_size(ref)
        label = ref

    if dims is None:
        return
    width, height = dims
    pixels = width * height
    if pixels < MIN_LAYER_PIXELS:
        new_w, new_h = suggest_layer_scale_up(width, height)
        raise ValueError(
            f"图层拆分要求输入图总像素 ≥ {MIN_LAYER_PIXELS}（512x512）: "
            f"{label}（{width}x{height} = {pixels / 10000:.1f} 万像素，不足）。"
            f"建议先等比放大到 {new_w}x{new_h} 再传入——这一步交给你决定，不会自动改图"
        )
    if pixels > MAX_REF_PIXELS:
        new_w, new_h = suggest_reference_size(width, height)
        raise ValueError(
            f"图层拆分输入图总像素超限: {label}（{width}x{height} = {pixels / 10000:.0f} 万像素，"
            f"上限 {MAX_REF_PIXELS // 10000} 万像素）。"
            f"建议先等比缩放到 {new_w}x{new_h} 再传入——这一步交给你决定，不会自动改图"
        )


def probe_image_size(path: str) -> tuple[int, int] | None:
    """
    读取本地图片正整数宽高（优先 Pillow，对 HEIC/HEIF 等无解码插件格式自动回退头部解析）。

    :param path: 本地图片路径
    :return: ``(width, height)`` 元组；无法识别或读取失败时返回 ``None``
    """
    try:
        from PIL import Image

        with Image.open(path) as im:
            w, h = im.size
            if w > 0 and h > 0:
                return (w, h)
    except Exception:
        pass
    try:
        with open(path, "rb") as f:
            header = f.read(512 * 1024)
        w, h = read_image_dimensions(header)
        return (w, h) if (w > 0 and h > 0) else None
    except OSError:
        return None


def resolve_image_path(path: str) -> str:
    """
    校验并将图片引用解析为火山方舟 API 可接受的标准格式。

    - 本地文件 -> 校验存在性/格式/体积/像素后编码为小写 ``data:image/<format>;base64,...``
    - Base64 Data URI -> 校验语法/Base64/格式/体积/像素并规范化头部大小写
    - 网络 URL -> 校验明显不支持的媒体后缀后原样返回

    :param path: 图片本地路径、URL 或 Base64 Data URI
    :return: 可传入 API 的图片引用字符串
    :raises FileNotFoundError: 本地文件不存在
    :raises ValueError: 格式不支持、Data URI 损坏或超出官方图片限制
    """
    low = path.strip().lower()
    if low.startswith(("http://", "https://")):
        ext = _url_path_ext(path)
        if ext in _KNOWN_UNSUPPORTED_URL_EXTS:
            raise ValueError(
                f"不支持的图片 URL 格式: {ext}，支持的格式: {', '.join(sorted(IMAGE_FORMAT_MAP))}"
            )
        return path.strip()

    if low.startswith("data:"):
        fmt, raw = parse_data_url(path)
        _validate_reference_metrics(len(raw), probe_bytes_dimensions(raw), "data URI")
        b64_clean = base64.b64encode(raw).decode("ascii")
        return f"data:image/{fmt};base64,{b64_clean}"

    if os.path.isdir(path):
        raise ValueError(f"参考图路径是目录而非文件: {path}")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"参考图文件不存在: {path}")

    ext = os.path.splitext(path)[1].lower()
    img_format = IMAGE_FORMAT_MAP.get(ext)
    if img_format is None:
        raise ValueError(f"不支持的图片格式: {ext or '(无扩展名)'}，支持的格式: {', '.join(sorted(IMAGE_FORMAT_MAP))}")

    _check_reference_limits(path)

    with open(path, "rb") as f:
        b64_data = base64.b64encode(f.read()).decode("ascii")

    return f"data:image/{img_format};base64,{b64_data}"


def _slugify(text: str, max_len: int = 24) -> str:
    """将图层名称转为安全的文件名片段（保留中英文与数字，其余转 -）。"""
    slug = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text).strip("-")
    return slug[:max_len] or "layer"


def bbox_base_to_input(
    bbox: list[int],
    base_size: str | tuple[int, int],
    input_size: tuple[int, int] | list[int],
) -> list[int] | None:
    """把图层 bbox 从**输出底图坐标系**换算到**原输入图**的像素坐标系。

    :param bbox: 底图坐标系下的 ``[left, top, right, bottom]``
    :param base_size: 底图尺寸（``"1664x2496"`` 或 ``(1664, 2496)``）
    :param input_size: 原输入图尺寸 ``(宽, 高)``
    :return: 原输入图像素坐标系下的 bbox；底图尺寸无法解析时返回 ``None``
    """
    if isinstance(base_size, str):
        try:
            base_w, base_h = (int(v) for v in base_size.lower().split("x"))
        except (ValueError, TypeError):
            return None
    else:
        base_w, base_h = base_size
    in_w, in_h = input_size
    if base_w <= 0 or base_h <= 0 or in_w <= 0 or in_h <= 0:
        return None
    scaled = [
        round(bbox[0] * in_w / base_w), round(bbox[1] * in_h / base_h),
        round(bbox[2] * in_w / base_w), round(bbox[3] * in_h / base_h),
    ]
    return [
        max(0, min(in_w - 1, scaled[0])), max(0, min(in_h - 1, scaled[1])),
        max(0, min(in_w - 1, scaled[2])), max(0, min(in_h - 1, scaled[3])),
    ]


def format_text_recognition(
    raw_ocr: dict[str, Any],
    base_size: str | tuple[int, int] | None,
    input_size: tuple[int, int] | list[int] | None,
) -> dict[str, Any]:
    """整理 Seedream 5.5 图层拆分的富文本 OCR 结果，并将逐行坐标统一为像素口径。

    接口原始 ``lines[].bounding_box`` 包含 ``absolute``（底图像素）与 ``normalized``
    （0~1000 离散值，与输入标签 0~999 不同源）。这里按全局坐标规范剥离 ``normalized``，
    为每一行文字提供与图层一致的两套像素坐标：``bbox_base`` 与 ``bbox_pixel``。

    :param raw_ocr: API 返回的 ``data[].text_recognition`` 字典
    :param base_size: 输出底图尺寸（如 ``"1664x2496"``）
    :param input_size: 原输入图尺寸 ``(宽, 高)``
    :return: 清洗并换算好像素坐标的富文本 OCR 字典
    """
    lines_out: list[dict[str, Any]] = []
    for line in raw_ocr.get("lines") or []:
        if not isinstance(line, dict):
            continue
        abs_box = (line.get("bounding_box") or {}).get("absolute")
        bbox_base = (
            [int(v) for v in abs_box]
            if isinstance(abs_box, list) and len(abs_box) == 4 and all(isinstance(v, (int, float)) for v in abs_box)
            else None
        )
        bbox_pixel: list[int] | None = None
        if bbox_base and base_size and input_size:
            try:
                bbox_pixel = bbox_base_to_input(bbox_base, base_size, input_size)
            except (ValueError, TypeError, ZeroDivisionError):
                bbox_pixel = None

        runs_out: list[dict[str, Any]] = []
        for run_item in line.get("runs") or []:
            if not isinstance(run_item, dict):
                continue
            runs_out.append({
                "text": run_item.get("text", ""),
                "style": run_item.get("style"),
            })

        lines_out.append({
            "bbox_base": bbox_base,
            "bbox_pixel": bbox_pixel,
            "runs": runs_out,
        })

    return {
        "text": raw_ocr.get("text", ""),
        "lines": lines_out,
    }


# ── 核心生成函数 ──────────────────────────────────────────────────────────────


def single_generate(
    item: dict[str, Any],
    output_dir: str,
    timeout: int = 300,
) -> dict[str, Any]:
    """
    执行一次图像生成（文生图 / 图生图 / 原生 RGBA / 交互编辑 / 图层拆分）。

    不修改调用方传入的 ``item`` 字典，且返回记录已剥离 ``0~1000`` ``normalized`` 坐标。

    :param item: 任务参数字典
    :param output_dir: 产物保存目录（通常是 run 目录下的 outputs/）
    :param timeout: API 超时秒数
    :return: 生成结果字典
    """
    req_item: dict[str, Any] = {**item, "response_format": "b64_json"}
    req_model = req_item.get("model") or resolve_model().model_id
    is_layer_mode = bool(req_item.get("layer_decomposition"))
    output_format = req_item.get("output_format", "png")
    uid = uuid.uuid4().hex[:12]

    try:
        response = _call_api(req_item, timeout)
        resp_model = response.get("model") or req_model

        if "error" in response:
            return {
                "status": "error",
                "image_path": None,
                "model": resp_model,
                "output_dir": os.path.abspath(output_dir),
                "error": str(response["error"]),
            }

        data_list = response.get("data", [])
        if not data_list:
            return {
                "status": "error",
                "image_path": None,
                "model": resp_model,
                "output_dir": os.path.abspath(output_dir),
                "error": "API 返回空数据",
            }

        records: list[dict[str, Any]] = []
        item_errors: list[str] = []
        for i, img_data in enumerate(data_list):
            if "error" in img_data and img_data["error"]:
                item_errors.append(str(img_data["error"]))
                continue

            img_format = img_data.get("output_format") or output_format
            ext = _FORMAT_TO_EXT.get(img_format, "png")

            z_index = img_data.get("z_index")
            if z_index is not None:
                filename = f"{uid}-L{z_index:02d}"
                if z_index > 0 and img_data.get("name"):
                    filename += f"-{_slugify(str(img_data['name']))}"
            else:
                filename = f"{uid}-{i}" if len(data_list) > 1 else uid

            local_path: str | None = None
            b64 = img_data.get("b64_json")
            if b64:
                local_path = _save_b64(b64, output_dir, filename, ext)
            else:
                url = img_data.get("url")
                if url:
                    local_path = _download_image(url, output_dir, filename, ext)

            if local_path:
                records.append({
                    "path": local_path,
                    "size": img_data.get("size", ""),
                    "output_format": img_format,
                    "background": img_data.get("background"),
                    "z_index": z_index,
                    "name": img_data.get("name"),
                    "description": img_data.get("description"),
                    "_raw_bbox": img_data.get("bounding_box"),
                    "_raw_ocr": img_data.get("text_recognition"),
                })

        # 图层拆分契约：任一图层失败或缺失底图（z_index=0）均整体报错，禁止静默返回缺层结果
        if is_layer_mode and item_errors:
            return {
                "status": "error",
                "image_path": None,
                "model": resp_model,
                "output_dir": os.path.abspath(output_dir),
                "error": f"图层拆分部分图层失败（不支持部分成功）: {'; '.join(item_errors)}",
            }

        if records:
            records.sort(key=lambda r: (r["z_index"] is None, r["z_index"] or 0))
            if is_layer_mode:
                base = next((r for r in records if r.get("z_index") == 0), None)
                if base is None:
                    return {
                        "status": "error",
                        "image_path": None,
                        "model": resp_model,
                        "output_dir": os.path.abspath(output_dir),
                        "error": "图层拆分响应异常：缺少底图（z_index=0）",
                    }
                base_size = base.get("size")
                input_size = req_item.get("input_size")
                for rec in records:
                    raw_bbox = rec.pop("_raw_bbox", None)
                    raw_ocr = rec.pop("_raw_ocr", None)
                    if isinstance(raw_ocr, dict):
                        rec["text_recognition"] = format_text_recognition(raw_ocr, base_size, input_size)
                    else:
                        rec["text_recognition"] = None

                    box = (raw_bbox or {}).get("absolute")
                    if not (rec.get("z_index") and isinstance(box, list) and len(box) == 4):
                        continue
                    rec["bbox_base"] = box
                    rec["bbox_base_size"] = base_size
                    if not base_size:
                        rec["bbox_note"] = (
                            "接口未返回底图尺寸，无法换算成原图像素标签；"
                            "可直接用 bbox_base + bbox_base_size 做图层还原"
                        )
                        continue
                    if not input_size:
                        rec["bbox_note"] = (
                            "参考图尺寸未知（网络 URL？），无法把底图坐标换算成原图像素标签；"
                            "改用本地图片路径即可获得可直接粘贴的 <bbox>"
                        )
                        continue
                    try:
                        px = bbox_base_to_input(box, base_size, input_size)
                    except (ValueError, TypeError, ZeroDivisionError) as e:
                        rec["bbox_note"] = (
                            f"底图坐标换算失败（{type(e).__name__}: {e}），"
                            f"已保留 bbox_base 原值供还原使用"
                        )
                        continue
                    if px is None:
                        rec["bbox_note"] = (
                            f"底图尺寸 {base_size!r} 不是「宽x高」形态，无法换算成原图像素标签；"
                            f"已保留 bbox_base 原值供还原使用"
                        )
                        continue
                    rec["bbox_pixel"] = px
                    rec["prompt_fragment"] = f"<bbox>{' '.join(str(v) for v in px)}</bbox>"
            else:
                for rec in records:
                    rec.pop("_raw_bbox", None)
                    rec.pop("_raw_ocr", None)
                    rec["text_recognition"] = None

            results = [r["path"] for r in records]
            return {
                "status": "success",
                "image_path": results[0],
                "all_images": results,
                "records": records,
                "layers": records if is_layer_mode else [],
                "uid": uid,
                "model": resp_model,
                "usage": response.get("usage"),
                "output_dir": os.path.abspath(output_dir),
                "error": None,
            }

        detail = f"（{'; '.join(item_errors)}）" if item_errors else ""
        return {
            "status": "error",
            "image_path": None,
            "model": resp_model,
            "output_dir": os.path.abspath(output_dir),
            "error": f"生成失败：未返回可用图片数据{detail}",
        }

    except httpx.HTTPStatusError as e:
        return {
            "status": "error",
            "image_path": None,
            "model": req_model,
            "output_dir": os.path.abspath(output_dir),
            "error": str(e),
        }
    except httpx.RequestError as e:
        return {
            "status": "error",
            "image_path": None,
            "model": req_model,
            "output_dir": os.path.abspath(output_dir),
            "error": f"网络请求失败: {e}",
        }
    except Exception as e:
        return {
            "status": "error",
            "image_path": None,
            "model": req_model,
            "output_dir": os.path.abspath(output_dir),
            "error": f"{type(e).__name__}: {e}",
        }
