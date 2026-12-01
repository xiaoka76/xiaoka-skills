"""
Seedream 5.5 / 5.0 图像生成命令行工具

四个生成子命令按「意图」划分，参数集合即该场景必需的信息：

  seedream draw   "<提示词>"                        文生图（5.5 支持原生透明背景）
  seedream edit   "<编辑指令>" --images <图...>      图生图 / 交互编辑 / 多轮一致编辑
  seedream split  <图>                              图层拆分（5.5 最多 99 层 + 富文本 OCR）
  seedream cutout <图...>                           透明背景素材（5.5 支持任意格式与多图）
  seedream mark   <图> --box ...                    标记预览与坐标标签
  seedream ls / show / replay                       任务记录（可查询、可跨模型复现）

每次生成都会在数据根目录（``$SEEDREAM_HOME`` 或 ``./.seedream``）落地一条完整记录：
模型、提示词、参考图副本、参数、产物与 OCR 结构化数据 —— 任何一张图都能追回"它是怎么做出来的"。
"""

from __future__ import annotations

import io
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Annotated, Any, Literal

import typer

from seedream.config import (
    LEGACY_RUN_MODEL_ID,
    MAX_REF_IMAGES,
    MIN_CUSTOM_PIXELS,
    MODELS,
    SIZE_TIERS,
    SPLIT_MAX_MAX_IMAGES,
    SPLIT_MIN_MAX_IMAGES,
    ModelSpec,
    resolve_api_key,
    resolve_home,
    resolve_model,
)
from seedream.generate import (
    check_layer_decomposition_limits,
    probe_image_size,
    resolve_image_path,
    single_generate,
)
from seedream.run import (
    RUN_KINDS,
    append_index,
    create_run,
    format_size,
    list_legacy_runs,
    load_run,
    parse_data_url,
    probe_bytes_dimensions,
    read_index,
    record_input,
    resolve_run,
    save_run,
)
from seedream.tags import ConvertResult, convert_prompt_tags

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Seedream 5.5 / 5.0 图像生成（默认 5.5，自动保存完整生成过程，可复用/可复现）",
)

# ── 参数校验 ──────────────────────────────────────────────────────────────────

_SIZE_PATTERN: re.Pattern[str] = re.compile(r"^(1K|1\.5K|2K|auto|\d+x\d+)$")


def _short_model_label(model_id: str | None) -> str:
    """将完整 Model ID 缩略为短标签以便在列表输出中对齐展示。"""
    if not model_id:
        return "-"
    for spec in MODELS.values():
        if model_id == spec.model_id:
            return spec.key
    low = model_id.lower()
    if low.startswith("doubao-seedream-5-5-"):
        return "5.5"
    if low.startswith("doubao-seedream-5-0-pro-"):
        return "5.0-pro"
    if low.startswith("doubao-seedream-5-0-flash-"):
        return "5.0-flash"
    return model_id[:14]


def _validate_size(
    size: str,
    *,
    spec: ModelSpec,
    allow_auto: bool = False,
    allow_custom: bool = True,
) -> str:
    """
    按当前模型的像素边界校验并规范化 --size 参数。

    :param size: 用户输入，支持 ``1K`` / ``1.5K`` / ``2K`` / ``auto`` / ``宽x高``
    :param spec: 目标模型规格（决定自定义宽x高的总像素上限）
    :param allow_auto: 是否允许 ``auto``（仅图层拆分场景）
    :param allow_custom: 是否允许自定义 ``宽x高``（图层拆分不支持）
    :return: 校验并去前导零规范化后的 size
    :raises typer.Exit: 校验失败
    """
    if not _SIZE_PATTERN.match(size):
        typer.secho(
            f"错误: 无效的分辨率 '{size}'，支持 1K / 1.5K / 2K"
            + (" / auto / 宽x高（如 2048x1024）" if allow_custom else " / auto"),
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    if size == "auto":
        if not allow_auto:
            typer.secho(
                "错误: 分辨率 'auto' 只有图层拆分（seedream split）支持",
                fg=typer.colors.RED, err=True,
            )
            raise typer.Exit(1)
        return size

    if size in SIZE_TIERS:
        return size

    if not allow_custom:
        typer.secho(
            "错误: 图层拆分只支持 1K / 1.5K / 2K / auto，不支持自定义宽x高",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    w_str, h_str = size.split("x")
    w, h = int(w_str), int(h_str)
    if w <= 0 or h <= 0:
        typer.secho(f"错误: 分辨率宽高必须大于 0: '{size}'", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    total = w * h
    max_px = spec.max_custom_pixels
    if total < MIN_CUSTOM_PIXELS or total > max_px:
        hint = (
            "（如需最高 2880x2880 或 3840x2160 4K 规格，请使用 --model 5.5）"
            if total > max_px and max_px < MODELS["5.5"].max_custom_pixels
            else ""
        )
        typer.secho(
            f"错误: {spec.display_name} 自定义尺寸总像素 {total} 不在有效范围 "
            f"[{MIN_CUSTOM_PIXELS}, {max_px}]{hint}",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    ratio = w / h
    if ratio < 1 / 16 or ratio > 16:
        typer.secho(
            f"错误: 宽高比 {ratio:.3f} 不在有效范围 [1/16, 16]",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    return f"{w}x{h}"


def _apply_prompt_tags(conv: ConvertResult, task: dict[str, Any]) -> None:
    """
    把 prompt 内坐标标签的校验结论落到任务上。

    :param conv: :func:`convert_prompt_tags` 的结果
    :param task: 生成任务字典（原地修改 prompt / prompt_received）
    :raises typer.Exit: 存在 error 时退出
    """
    for issue in conv.errors:
        typer.secho(f"错误: {issue.message}", fg=typer.colors.RED, err=True)
    if conv.errors:
        raise typer.Exit(1)

    for issue in conv.warnings:
        typer.secho(f"提示: {issue.message}", fg=typer.colors.YELLOW, err=True)

    if conv.converted:
        typer.secho(
            f"  已校验并换算 {conv.converted} 个像素坐标标签（坐标格式由本命令自动处理，无需自己算）",
            fg=typer.colors.GREEN,
        )
        task["prompt_received"] = task.get("prompt", "")
        task["prompt"] = conv.prompt


# ── 生成主干（四个子命令共用）────────────────────────────────────────────────


def _check_50_png_alpha(ref: str) -> tuple[bool, str]:
    """校验 5.0 系列透明背景对输入图的硬约束（必须为带透明通道的 PNG）。

    - ``http(s)://``：仅拦截路径后缀明显不是 ``.png`` 的链接（如 ``.jpg?x=1``），无后缀链接交由 API 判断
    - ``data:``：要求 ``image/png`` 且包含透明通道
    - 本地文件：要求后缀为 ``.png``；若文件存在则用 Pillow 检查 alpha / transparency 通道
    """
    low = ref.strip().lower()
    if low.startswith(("http://", "https://")):
        ext = os.path.splitext(urllib.parse.urlsplit(ref).path)[1].lower()
        if ext and ext != ".png":
            return False, f"URL（后缀 {ext}）不是带 alpha 通道的 PNG"
        return True, ""

    if low.startswith("data:"):
        try:
            fmt, raw = parse_data_url(ref)
        except ValueError:
            # 语法/base64 错误交由后续 resolve_image_path 统一报精确错误
            return True, ""
        if fmt != "png":
            return False, f"该 data URI 格式为 image/{fmt}（不含 alpha 通道或非 PNG）"
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im:
                has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            if not has_alpha:
                return False, "该 PNG data URI 不含透明（alpha）通道"
        except Exception:
            pass
        return True, ""

    ext = Path(ref).suffix.lower()
    if ext != ".png":
        return False, f"{Path(ref).name}（格式 {ext or '未知'}）不含 alpha 通道或不是 PNG"
    if os.path.isfile(ref):
        try:
            from PIL import Image

            with Image.open(ref) as im:
                has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            if not has_alpha:
                return False, f"{Path(ref).name} 是不含 alpha 透明通道的 PNG"
        except Exception:
            pass
    return True, ""


def _validate_inputs_and_options(
    images: list[str],
    *,
    spec: ModelSpec,
    output_format: str,
    background: str,
    optimize: str,
    layer_decomposition: bool,
    max_images: int | None,
    ocr: bool | None,
) -> None:
    """
    在创建任务目录与发请求之前，按目标模型规格拦下不合法的参数或输入组合。

    :raises typer.Exit: 校验失败
    """
    if optimize not in spec.optimize_modes:
        hint = "；如需 fast 快速模式请加 --model 5.0-pro" if optimize == "fast" else ""
        typer.secho(
            f"错误: {spec.display_name} 不支持 --optimize {optimize}"
            f"（支持: {', '.join(spec.optimize_modes)}{hint}）",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    if layer_decomposition:
        if len(images) != 1:
            typer.secho(
                f"错误: 图层拆分只支持 1 张输入图（当前 {len(images)} 张）",
                fg=typer.colors.RED, err=True,
            )
            raise typer.Exit(1)
        if max_images is not None:
            if not spec.supports_split_options:
                typer.secho(
                    f"错误: {spec.display_name} 图层拆分不支持 --max-images"
                    f"（固定最多 1 张底图 + {spec.max_layers} 个图层）；请切换 --model 5.5",
                    fg=typer.colors.RED, err=True,
                )
                raise typer.Exit(1)
            if not (SPLIT_MIN_MAX_IMAGES <= max_images <= SPLIT_MAX_MAX_IMAGES):
                typer.secho(
                    f"错误: --max-images 必须在 [{SPLIT_MIN_MAX_IMAGES}, {SPLIT_MAX_MAX_IMAGES}] 范围内"
                    f"（含 1 张底图 + 最多 99 个图层），当前为 {max_images}",
                    fg=typer.colors.RED, err=True,
                )
                raise typer.Exit(1)
        if ocr is True and not spec.supports_split_options:
            typer.secho(
                f"错误: {spec.display_name} 图层拆分不支持富文本 OCR（--ocr）；请切换 --model 5.5",
                fg=typer.colors.RED, err=True,
            )
            raise typer.Exit(1)
        return

    # 图片生成场景（draw / edit / cutout）
    if background not in spec.backgrounds:
        hint = "；如需 auto 自动背景请使用 --model 5.5" if background == "auto" else ""
        typer.secho(
            f"错误: {spec.display_name} 不支持 --background {background}"
            f"（支持: {', '.join(spec.backgrounds)}{hint}）",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    if background == "transparent" and output_format == "jpeg":
        typer.secho(
            "错误: 透明背景（transparent）不能搭配 jpeg 格式（jpeg 无透明通道），"
            "请改用 --format png 或去掉 --format jpeg",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    # 5.0 系列不具备原生 RGBA 能力：仅支持 1 张带透明通道的 PNG 输入图做透明背景
    if background == "transparent" and not spec.supports_native_rgba:
        if len(images) == 0:
            typer.secho(
                f"错误: {spec.display_name} 不支持文生透明背景（RGBA）图片；"
                f"请去掉 --model {spec.key} 改用默认的 Seedream 5.5",
                fg=typer.colors.RED, err=True,
            )
            raise typer.Exit(1)
        if len(images) != 1:
            typer.secho(
                f"错误: {spec.display_name} 透明背景只支持 1 张输入图（当前 {len(images)} 张）；"
                f"多图提取透明素材请使用 --model 5.5",
                fg=typer.colors.RED, err=True,
            )
            raise typer.Exit(1)
        for ref in images:
            ok, reason = _check_50_png_alpha(ref)
            if not ok:
                typer.secho(
                    f"错误: {spec.display_name} 透明背景需要带 alpha 通道的 PNG 输入图：{reason}"
                    f"（请改用带透明通道的 png，或切换 --model 5.5 直接处理无透明通道图片）",
                    fg=typer.colors.RED, err=True,
                )
                raise typer.Exit(1)


def _probe_input_size(ref: str) -> tuple[int, int] | None:
    """
    取参考图正整数像素尺寸（坐标标签换算与图层坐标还原用）。

    - 本地路径：Pillow / 纯标准库头部解析
    - ``data:image/``：解码校验后读取宽高
    - ``http(s)://``：返回 ``None``

    :param ref: 参考图（本地路径 / data URI / http(s) URL）
    :return: ``(width, height)``，未知时为 ``None``
    """
    low = ref.strip().lower()
    if low.startswith(("http://", "https://")):
        return None
    if low.startswith("data:"):
        try:
            _, raw = parse_data_url(ref)
            return probe_bytes_dimensions(raw)
        except ValueError:
            return None
    return probe_image_size(ref)


def _execute(
    *,
    kind: str,
    model: str | None = None,
    prompt: str | None,
    images: list[str] | None,
    size: str,
    output_format: str | None,
    watermark: bool,
    optimize: str,
    timeout: int,
    layer_decomposition: bool = False,
    max_images: int | None = None,
    ocr: bool | None = None,
    background: str = "opaque",
    replayed_from: str | None = None,
) -> dict[str, Any]:
    """
    所有生成子命令的执行主干：校验规格 → 落参考图 → 发请求 → 归档。

    :return: 生成结果字典（含 run_id / run_dir / outputs）
    :raises typer.Exit: 参数或参考图校验不通过
    """
    if not resolve_api_key():
        typer.secho(
            "错误: 请设置 ARK_API_KEY（或 MODEL_IMAGE_API_KEY / MODEL_AGENT_API_KEY）环境变量",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    try:
        spec = resolve_model(model)
    except ValueError as e:
        typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if not layer_decomposition and not (prompt or "").strip():
        typer.secho("错误: 提示词不能为空（仅图层拆分 seedream split 允许省略提示词）", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    images = images or []
    if kind in ("edit", "cutout") and not images:
        typer.secho(f"错误: {kind} 至少需要 1 张参考图", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if output_format is None:
        if layer_decomposition or background in ("transparent", "auto"):
            effective_format = "png"
        else:
            effective_format = "jpeg"
    else:
        effective_format = output_format

    validated_size = _validate_size(
        size,
        spec=spec,
        allow_auto=layer_decomposition,
        allow_custom=not layer_decomposition,
    )

    if len(images) > MAX_REF_IMAGES:
        typer.secho(f"错误: 最多支持 {MAX_REF_IMAGES} 张参考图", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    _validate_inputs_and_options(
        images,
        spec=spec,
        output_format=effective_format,
        background=background,
        optimize=optimize,
        layer_decomposition=layer_decomposition,
        max_images=max_images,
        ocr=ocr,
    )

    effective_ocr = (spec.default_split_ocr if ocr is None else ocr) if layer_decomposition else False

    # ① 参考图校验与解析（含本地路径、Data URI、URL）—— 放在建目录之前，坏输入绝不留空目录
    resolved: list[str] = []
    sizes: list[tuple[int, int] | None] = []
    for ref in images:
        try:
            resolved.append(resolve_image_path(ref))
            if layer_decomposition:
                check_layer_decomposition_limits(ref)
        except (FileNotFoundError, ValueError) as e:
            typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        sizes.append(_probe_input_size(ref))

    # ② 组装请求
    clean_prompt = (prompt or "").strip() if not layer_decomposition else (prompt or "")
    task: dict[str, Any] = {
        "model": spec.model_id,
        "prompt": clean_prompt,
        "size": validated_size,
        "output_format": effective_format,
        "watermark": watermark,
        "optimize_prompt_options": {"mode": optimize},
    }
    if layer_decomposition:
        task["layer_decomposition"] = True
        if spec.supports_split_options:
            ld_opts: dict[str, Any] = {}
            if max_images is not None:
                ld_opts["max_images"] = max_images
            # 对 5.5 显式记录 true/false；对 ep-... 仅当显式传 --ocr 或设置了 max_images 时才附带，
            # 避免对背后绑定 5.0 的接入点传 --no-ocr 时误发 5.5 专属对象
            if effective_ocr:
                ld_opts["text_recognition"] = True
            elif ocr is False and spec.key != "endpoint":
                ld_opts["text_recognition"] = False
            if ld_opts:
                task["layer_decomposition_options"] = ld_opts
    else:
        task["background"] = background

    if resolved:
        task["image"] = resolved if len(resolved) > 1 else resolved[0]

    # ③ 坐标标签校验 + 换算（放在建目录之前）
    _apply_prompt_tags(convert_prompt_tags(task["prompt"], sizes), task)
    if len(sizes) == 1 and sizes[0] and sizes[0][0] > 0 and sizes[0][1] > 0:
        task["input_size"] = list(sizes[0])

    # ④ 建任务目录，并把参考图落盘记录
    run_id, run_directory = create_run()
    created_at = _now()
    inputs: list[dict[str, Any]] = []
    for ref in images:
        try:
            inputs.append(record_input(run_directory, ref))
        except (FileNotFoundError, ValueError) as e:
            typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)

    params: dict[str, Any] = {
        "model": spec.model_id,
        "size": validated_size,
        "output_format": effective_format,
        "watermark": watermark,
        "optimize": optimize,
        "layer_decomposition": layer_decomposition,
    }
    if layer_decomposition:
        if max_images is not None:
            params["max_images"] = max_images
        if spec.supports_split_options and (effective_ocr or ocr is False):
            params["ocr"] = effective_ocr
    else:
        params["background"] = background

    prompt_received = task.get("prompt_received") or task.get("prompt", "")
    data: dict[str, Any] = {
        "run_id": run_id,
        "kind": kind,
        "model": spec.model_id,
        "created_at": created_at,
        "finished_at": None,
        "status": "running",
        "error": None,
        "prompt": prompt_received,
        "prompt_sent": task.get("prompt", ""),
        "params": params,
        "inputs": inputs,
        "outputs": [],
    }
    if replayed_from:
        data["replayed_from"] = replayed_from
    save_run(run_directory, data)

    _print_header(spec, kind, run_id, run_directory, task, inputs, params)

    # ⑤ 发请求
    outputs_dir = str(run_directory / "outputs")
    result = single_generate(task, outputs_dir, timeout=timeout)

    # ⑥ 归档
    data["finished_at"] = _now()
    data["model"] = result.get("model") or spec.model_id
    if result.get("usage") is not None:
        data["usage"] = result["usage"]
    data["status"] = result.get("status", "error")
    data["error"] = result.get("error")
    records = result.get("records") or []
    data["outputs"] = [
        {
            "index": i + 1,
            "path": rec.get("path"),
            "size": rec.get("size"),
            "output_format": rec.get("output_format"),
            "background": rec.get("background"),
            "z_index": rec.get("z_index"),
            "name": rec.get("name"),
            "description": rec.get("description"),
            "bbox_base": rec.get("bbox_base"),
            "bbox_base_size": rec.get("bbox_base_size"),
            "bbox_pixel": rec.get("bbox_pixel"),
            "prompt_fragment": rec.get("prompt_fragment"),
            "bbox_note": rec.get("bbox_note"),
            "text_recognition": rec.get("text_recognition"),
        }
        for i, rec in enumerate(records)
    ]
    save_run(run_directory, data)
    append_index(data)

    result["run_id"] = run_id
    result["run_dir"] = str(run_directory)
    result["data"] = data
    return result


def _now() -> str:
    """当前 ISO 时间戳。"""
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _summarize_ocr(ocr: dict[str, Any]) -> str:
    """将单个文字图层的富文本 OCR 压缩为一行易读摘要。"""
    text_preview = (ocr.get("text") or "").replace("\n", " / ")
    if len(text_preview) > 64:
        text_preview = text_preview[:64] + "..."
    lines = ocr.get("lines") or []
    style_summary = ""
    for line in lines:
        for run_item in line.get("runs") or []:
            st = run_item.get("style")
            if not isinstance(st, dict):
                continue
            flags = [
                flag for flag, enabled in (
                    ("bold", st.get("bold")),
                    ("italic", st.get("italic")),
                    ("underline", st.get("underline")),
                    ("strikethrough", st.get("strikethrough")),
                    ("shadow", st.get("shadow")),
                    ("translucent", st.get("translucent")),
                ) if enabled
            ]
            parts = [p for p in (st.get("similar_font_family"), st.get("foreground_color"), *flags) if p]
            if parts:
                style_summary = f" [{', '.join(parts)}]"
                break
        if style_summary:
            break
    return f'OCR({len(lines)}行): "{text_preview}"{style_summary}'


def _print_header(
    spec: ModelSpec,
    kind: str,
    run_id: str,
    run_directory: Path,
    task: dict[str, Any],
    inputs: list[dict[str, Any]],
    params: dict[str, Any],
) -> None:
    """打印任务头（所有生成子命令输出一致，便于 agent 稳定解析）。"""
    typer.echo(f"  {spec.display_name} ({spec.model_id}) · {kind}")
    typer.echo(f"  任务: {run_id}")
    typer.echo(f"  目录: {run_directory}")
    shown_prompt = task.get("prompt_received") or task.get("prompt") or ""
    if shown_prompt:
        typer.echo(f"  提示词: {shown_prompt[:100]}{'...' if len(shown_prompt) > 100 else ''}")
    extras: list[str] = []
    if params.get("layer_decomposition"):
        extras.append("图层拆分=开")
        if params.get("max_images") is not None:
            extras.append(f"max_images={params['max_images']}")
        if params.get("ocr") is not None:
            extras.append(f"OCR={'开' if params['ocr'] else '关'}")
    elif params.get("background") and params.get("background") != "opaque":
        extras.append(f"背景={params['background']}")
    extra_str = (" " + " ".join(extras)) if extras else ""
    typer.echo(f"  参数: size={params['size']} format={params['output_format']}{extra_str}")
    if inputs:
        typer.echo(f"  参考图: {len(inputs)} 张")
    typer.echo("")


def _print_result(result: dict[str, Any]) -> None:
    """打印生成结果，并在失败时以非零码退出。"""
    data = result.get("data", {})
    if result.get("status") != "success":
        typer.secho(f"  生成失败: {result.get('error')}", fg=typer.colors.RED, err=True)
        typer.secho(f"  记录已保存（输入可复用）: {result.get('run_dir')}", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(1)

    outputs = data.get("outputs", [])
    layers = [o for o in outputs if o.get("z_index") is not None]
    if layers:
        base = next((o for o in layers if o["z_index"] == 0), None)
        typer.secho("  生成成功!", fg=typer.colors.GREEN)
        if base is not None:
            typer.echo(f"  底图: {base['path']}")
        rest = [o for o in layers if o["z_index"] != 0]
        ocr_count = sum(1 for o in rest if o.get("text_recognition"))
        ocr_note = f"（其中 {ocr_count} 个规整文字图层含富文本 OCR）" if ocr_count else ""
        typer.echo(f"  图层: {len(rest)} 个{ocr_note}")
        for rec in rest:
            px = rec.get("bbox_pixel")
            box_str = f" bbox(原图像素)={' '.join(str(v) for v in px)}" if px else ""
            typer.echo(f"    - L{rec['z_index']} {rec.get('name') or ''}{box_str}")
            if rec.get("prompt_fragment"):
                typer.echo(f"        可直接粘进 prompt: {rec['prompt_fragment']}")
            if rec.get("text_recognition"):
                typer.echo(f"        {_summarize_ocr(rec['text_recognition'])}")
            if rec.get("bbox_note"):
                typer.echo(f"        注意: {rec['bbox_note']}")
        typer.echo("")
        typer.echo("  上面的标签是**原图像素**，直接粘进 prompt 即可（seedream edit 会自动换算）：")
        typer.echo('    seedream edit "把图1<bbox>…</bbox>区域改为…，其他部分不变" --images <原图>')
    else:
        typer.secho("  生成成功!", fg=typer.colors.GREEN)
        for rec in outputs:
            size = (
                f" ({format_size(os.path.getsize(rec['path']))})"
                if rec.get("path") and os.path.exists(rec["path"])
                else ""
            )
            bg_tag = f" [background={rec['background']}]" if rec.get("background") else ""
            typer.echo(f"  图片: {rec['path']}{size}{bg_tag}")

    typer.echo(f"  记录: {os.path.join(result['run_dir'], 'run.json')}")
    typer.echo("")
    typer.echo(f"  复用: seedream show {result['run_id']}  ·  复现: seedream replay {result['run_id']}")


# ── 生成子命令 ────────────────────────────────────────────────────────────────

_ModelOpt = Annotated[
    str | None,
    typer.Option(
        "--model", "-m",
        help="模型选择: 5.5（默认）/ 5.0-pro / 5.0-flash / 接入点 ep-...（或设置 $SEEDREAM_MODEL）",
    ),
]
_SizeOpt = Annotated[
    str,
    typer.Option(
        "--size", "-s",
        help="分辨率: 1K / 1.5K / 2K / 宽x高（5.5 最高 2880x2880 或 3840x2160，5.0 最高 2048x2048x1.1025）",
    ),
]
_SplitSizeOpt = Annotated[
    str,
    typer.Option("--size", "-s", help="分辨率: 1K / 1.5K / 2K / auto（不支持自定义宽x高）"),
]
_GenFormatOpt = Annotated[
    Literal["png", "jpeg"] | None,
    typer.Option("--format", help="输出格式: png / jpeg（默认 opaque 为 jpeg，transparent / auto 自动切为 png）"),
]
_SplitFormatOpt = Annotated[
    Literal["png", "jpeg"],
    typer.Option("--format", help="底图输出格式（图层恒为 png）"),
]
_BackgroundOpt = Annotated[
    Literal["opaque", "transparent", "auto"],
    typer.Option("--background", "-b", help="背景类型: opaque（默认）/ transparent（原生 RGBA，自动用 png）/ auto（仅 5.5）"),
]
_WatermarkOpt = Annotated[bool, typer.Option("--watermark", help="启用水印（默认关闭）")]
_OptimizeOpt = Annotated[
    Literal["standard", "fast"],
    typer.Option("--optimize", help="提示词优化模式: standard（默认）/ fast（仅 5.0-pro 支持）"),
]
_TimeoutOpt = Annotated[int, typer.Option("--timeout", "-t", min=1, help="API 超时秒数")]


@app.command()
def draw(
    prompt: Annotated[str, typer.Argument(help="提示词（用连贯自然语言描述画面）")],
    model: _ModelOpt = None,
    size: _SizeOpt = "2K",
    output_format: _GenFormatOpt = None,
    background: _BackgroundOpt = "opaque",
    watermark: _WatermarkOpt = False,
    optimize: _OptimizeOpt = "standard",
    timeout: _TimeoutOpt = 300,
) -> None:
    """
    文生图 —— 只给提示词，从零生成一张图（5.5 支持 --background transparent 直接生成透明 PNG）。

    示例：

      seedream draw "一只戴贝雷帽的橘猫坐在窗台上，午后逆光，胶片质感"

      seedream draw "圣诞主题透明亚克力立牌贴纸，白色细描边，设为透明背景" --background transparent
    """
    result = _execute(
        kind="draw",
        model=model,
        prompt=prompt,
        images=None,
        size=size,
        output_format=output_format,
        background=background,
        watermark=watermark,
        optimize=optimize,
        timeout=timeout,
    )
    _print_result(result)


@app.command()
def edit(
    prompt: Annotated[str, typer.Argument(help="编辑指令（用「图1/图2」指代参考图；可内嵌 <bbox>…</bbox> 像素坐标标签）")],
    images: Annotated[list[str], typer.Option("--images", help="参考图（本地路径、data URI 或 URL，可多次指定，最多 10 张）")],
    model: _ModelOpt = None,
    size: _SizeOpt = "2K",
    output_format: _GenFormatOpt = None,
    background: _BackgroundOpt = "opaque",
    watermark: _WatermarkOpt = False,
    optimize: _OptimizeOpt = "standard",
    timeout: _TimeoutOpt = 300,
) -> None:
    """
    图生图 / 交互编辑 / 多轮一致编辑 —— 给一张或多张参考图加编辑指令。

    Seedream 5.5 显著增强了多轮连续编辑的一致性（默认 --background opaque 保持主体与未修改区域稳定），
    并支持 --background transparent 从 1~10 张参考图中提取或合成透明背景图。

    示例：

      seedream edit "把图1的水杯换成白瓷马克杯，保持手部姿势与画面其他部分不变" --images photo.png

      seedream edit "把图1<bbox>820 520 1180 860</bbox>区域换成白瓷马克杯" --images photo.png

      seedream edit "分别提取图1和图2中的贴纸元素放在同一张透明背景图中" --images a.png --images b.png --background transparent
    """
    result = _execute(
        kind="edit",
        model=model,
        prompt=prompt,
        images=list(images),
        size=size,
        output_format=output_format,
        background=background,
        watermark=watermark,
        optimize=optimize,
        timeout=timeout,
    )
    _print_result(result)


@app.command()
def split(
    image: Annotated[str, typer.Argument(help="要拆分的图片（限 1 张，仅支持 png / jpeg，总像素 ≥ 512x512）")],
    prompt: Annotated[str | None, typer.Option("--prompt", "-p", help="可选：指定拆分意图，不传则自动识别主要元素")] = None,
    model: _ModelOpt = None,
    size: _SplitSizeOpt = "auto",
    max_images: Annotated[
        int | None,
        typer.Option(
            "--max-images",
            help="最大输出图片总数（含 1 张底图，取值 2~100，接口默认 30；仅 5.5 支持，按该值预扣 IPM）",
        ),
    ] = None,
    ocr: Annotated[
        bool | None,
        typer.Option(
            "--ocr/--no-ocr",
            help="规整文字图层富文本 OCR（5.5 默认开启，返回文字内容、逐行像素坐标与近似样式；5.0 不支持）",
        ),
    ] = None,
    output_format: _SplitFormatOpt = "png",
    watermark: _WatermarkOpt = False,
    optimize: _OptimizeOpt = "standard",
    timeout: _TimeoutOpt = 300,
) -> None:
    """
    图层拆分 —— 把单张图拆成 1 张底图 + 多个透明 PNG 图层。

    - Seedream 5.5（默认）：最多 99 个图层（--max-images 2~100，默认 30），默认开启规整文字富文本 OCR（--ocr）。
    - Seedream 5.0 Pro / Flash：最多 16 个图层，预扣 17 IPM。

    示例：

      seedream split poster.png

      seedream split illustration.jpg --max-images 40 -p "每只动物拆为独立图层，场景保留在底图"

      seedream split poster.png --no-ocr
    """
    result = _execute(
        kind="split",
        model=model,
        prompt=prompt,
        images=[image],
        size=size,
        output_format=output_format,
        watermark=watermark,
        optimize=optimize,
        timeout=timeout,
        layer_decomposition=True,
        max_images=max_images,
        ocr=ocr,
    )
    _print_result(result)


@app.command()
def cutout(
    images: Annotated[
        list[str],
        typer.Argument(help="要抠出主体或提取元素的图片（5.5 支持 1~10 张任意格式含 jpg；5.0 限 1 张带 alpha 通道的 png）"),
    ],
    prompt: Annotated[
        str | None,
        typer.Option("--prompt", "-p", help="可选：提取指令（不传则按单图抠主体或多图提取元素使用内置提示词）"),
    ] = None,
    model: _ModelOpt = None,
    size: _SizeOpt = "2K",
    watermark: _WatermarkOpt = False,
    optimize: _OptimizeOpt = "standard",
    timeout: _TimeoutOpt = 300,
) -> None:
    """
    透明背景素材 —— 提取画面主体并输出带 alpha 通道的 PNG（恒为 png）。

    - Seedream 5.5（默认）：支持 1~10 张参考图，输入图无需带透明通道（jpg/jpeg 可直接抠图）。
    - Seedream 5.0 Pro / Flash：仅支持 1 张带 alpha 通道的 PNG 参考图。

    示例：

      seedream cutout product.jpg

      seedream cutout sheet1.png sheet2.png -p "分别提取图1和图2中的贴纸元素放在同一张透明背景图中"
    """
    image_list = list(images)
    effective_prompt = (prompt or "").strip() or (
        "保留主体，清理边缘，输出干净的透明背景素材图，柔和侧光"
        if len(image_list) <= 1
        else "分别提取各参考图中的主体元素，放置在同一张透明背景图片中，保留原有颜色、形状与细节，各元素边缘清晰完整"
    )
    result = _execute(
        kind="cutout",
        model=model,
        prompt=effective_prompt,
        images=image_list,
        size=size,
        output_format="png",  # 透明背景必须是 png，不暴露 --format 以免误用
        watermark=watermark,
        optimize=optimize,
        timeout=timeout,
        background="transparent",
    )
    _print_result(result)


# ── mark 子命令 ──────────────────────────────────────────────────────────────


def _parse_coords(raw: str, count: int, kind: str) -> tuple[list[int], str]:
    """解析坐标参数，支持内联标签（``200,180`` 或 ``200,180:手部``）。"""
    body, _, label = raw.replace("：", ":").partition(":")
    parts = [p.strip() for p in body.replace("，", ",").split(",") if p.strip() != ""]
    if len(parts) != count:
        typer.secho(
            f"错误: {kind} 需要 {count} 个数字（当前 {len(parts)} 个）: {raw}",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)
    try:
        return [int(p) for p in parts], label.strip()
    except ValueError:
        typer.secho(f"错误: {kind} 含非法数字: {raw}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)


@app.command()
def mark(
    image: Annotated[str, typer.Argument(help="原图路径（不支持 URL，先下载到本地）")],
    point: Annotated[list[str] | None, typer.Option("--point", help="点选坐标 x,y（像素，可多次；可写 x,y:标签）")] = None,
    box: Annotated[list[str] | None, typer.Option("--box", help="框选坐标 x1,y1,x2,y2（像素，可多次；可写 x1,y1,x2,y2:标签）")] = None,
    grid: Annotated[bool, typer.Option("--grid/--no-grid", help="预览图是否叠加坐标网格（默认开启）")] = True,
    plain: Annotated[bool, typer.Option("--plain", help="提交模式：输出纯标记图（无网格/文字），严格按原图尺寸出图，可直接当参考图传给模型（要控体积另加 --max-edge）")] = False,
    output: Annotated[str | None, typer.Option("--out", "-o", help="输出路径（默认 <数据根>/mark/<id>.jpg；后缀决定格式，.png 无损）")] = None,
    max_edge: Annotated[int | None, typer.Option("--max-edge", min=0, help="输出最长边上限（预览模式默认自动：达 2MB 预览上限时降档；--plain 提交模式默认 0=严格原图尺寸）")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="以 JSON 输出结果，便于程序化处理")] = False,
) -> None:
    """
    在图片上画标记并输出坐标标签，供编辑前核对位置。

    坐标一律用**图片像素**（用 --grid 网格读数即可）；标签可直接粘进 prompt，
    其余由 seedream edit 自动处理。
    """
    try:
        from seedream.mark import build_marks, render_preview
    except ImportError as e:
        typer.secho(
            f"错误: 缺少依赖 Pillow（pip install pillow）: {e}",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    parsed_points = [_parse_coords(raw, 2, "点选坐标 --point") for raw in (point or [])]
    parsed_boxes = [_parse_coords(raw, 4, "框选坐标 --box") for raw in (box or [])]
    points = [coords for coords, _ in parsed_points]
    boxes = [coords for coords, _ in parsed_boxes]
    point_labels = [label for _, label in parsed_points]
    box_labels = [label for _, label in parsed_boxes]

    if not points and not boxes and plain:
        typer.secho(
            "错误: --plain 需要至少一个 --point 或 --box（纯网格图请去掉 --plain）",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)

    if os.path.isdir(image):
        typer.secho(f"错误: 原图路径是目录而非文件: {image}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    try:
        from PIL import Image

        with Image.open(image) as probe:
            image_size = probe.size
    except FileNotFoundError:
        typer.secho(f"错误: 原图不存在: {image}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    except OSError as e:
        typer.secho(f"错误: 无法读取图片（格式不支持？）: {image} ({e})", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    try:
        marks = build_marks(points, boxes, image_size,
                            point_labels=point_labels, box_labels=box_labels)
    except ValueError as e:
        typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    effective_max_edge = 0 if (plain and max_edge is None) else max_edge

    try:
        result = render_preview(image, marks, grid=grid, output_path=output, plain=plain,
                                max_edge=effective_max_edge)
    except (FileNotFoundError, ValueError) as e:
        typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        return

    mode = "提交模式（无网格/无文字，可直接作为参考图）" if plain else "预览模式（核对坐标用）"
    typer.secho("  标记图已生成", fg=typer.colors.GREEN)
    typer.echo(f"  模式: {mode}")
    typer.echo(f"  图片: {result['preview_path']}")
    typer.echo(f"  原图尺寸: {result['image_size'][0]}x{result['image_size'][1]}"
               f"  输出: {result['output_size'][0]}x{result['output_size'][1]}"
               + (f"（缩放 {result['scale']:.2f}x）" if result["scale"] < 1 else ""))
    if result["grid"]:
        typer.echo("  网格: 开启（刻度数字为像素坐标，位于图片外留白区）")
    for warning in result.get("warnings", []):
        typer.secho(f"  提示: {warning}", fg=typer.colors.YELLOW, err=True)
    for item in result["marks"]:
        pixel = " ".join(str(v) for v in item["pixel"])
        kind = "点选" if item["kind"] == "point" else "框选"
        typer.echo(f"  #{item['index']} {kind} [{item['color']}] 像素({pixel})"
                   + (f" {item['label']}" if item["label"] else ""))
    if result["fragments"]:
        typer.echo("")
        typer.echo("  可直接写进 prompt 的坐标标签：")
        typer.echo(f"    {' '.join(result['fragments'])}")


# ── 任务记录子命令 ────────────────────────────────────────────────────────────


@app.command(name="ls")
def list_runs(
    limit: Annotated[int, typer.Option("--limit", "-n", min=0, help="最多显示条数（默认 20，0 表示显示全部）")] = 20,
    all_runs: Annotated[bool, typer.Option("--all", help="同时列出 v2 遗留目录（只读，不迁移）")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="以 JSON 输出")] = False,
) -> None:
    """
    列出历史生成任务（最新在前）。

    每条记录都包含模型、提示词、参考图与产物 —— 想复用某张图时先在这里找。
    """
    effective_limit = None if limit == 0 else limit
    entries = read_index(limit=effective_limit)
    legacy = list_legacy_runs() if all_runs else []

    if as_json:
        typer.echo(json.dumps({"runs": entries, "legacy": legacy}, ensure_ascii=False, indent=2))
        return

    if not entries and not legacy:
        typer.echo(f"（还没有任何生成任务）数据根目录: {resolve_home()}")
        return

    typer.echo(f"数据根目录: {resolve_home()}")
    typer.echo("")
    for entry in entries:
        prompt = (entry.get("prompt") or "").replace("\n", " ")[:40]
        model_tag = _short_model_label(entry.get("model"))
        typer.echo(
            f"  {entry['run_id']}  {entry['kind']:<6} {model_tag:<9} {entry.get('status', '?'):<7}"
            f" 输入{entry.get('inputs', 0)} 输出{entry.get('outputs', 0)}"
            f"  {prompt}"
        )
    if legacy:
        typer.echo("")
        typer.secho(f"  v2 遗留目录 {len(legacy)} 个（只读列出，不被新命令使用）:", fg=typer.colors.YELLOW)
        shown_legacy = legacy if effective_limit is None else legacy[:effective_limit]
        for entry in shown_legacy:
            typer.echo(f"    {entry['run_id']}  {entry['kind']}  {entry.get('status', '?')}")


@app.command()
def show(
    ref: Annotated[str, typer.Argument(help="任务 id 或 'last'（默认最近一次）")] = "last",
    as_json: Annotated[bool, typer.Option("--json", help="以 JSON 输出完整记录")] = False,
) -> None:
    """查看一次生成任务的完整记录：模型、提示词、参数、参考图、产物与富文本 OCR。"""
    try:
        run_id, directory = resolve_run(ref)
    except FileNotFoundError as e:
        typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    try:
        data = load_run(directory)
    except (OSError, json.JSONDecodeError) as e:
        typer.secho(f"错误: 无法读取记录 {directory}: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if as_json:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
        return

    params = data.get("params", {})
    recorded_model = data.get("model") or params.get("model") or "(未记录)"
    typer.echo(f"任务: {data.get('run_id', run_id)} ({data.get('kind', '?')})")
    typer.echo(f"模型: {recorded_model}")
    typer.echo(f"状态: {data.get('status', '?')}    时间: {data.get('created_at', '?')}")
    if data.get("replayed_from"):
        typer.echo(f"复现自: {data['replayed_from']}")
    typer.echo(f"提示词(原图像素，可直接复用): {data.get('prompt') or '(空)'}")
    sent = data.get("prompt_sent") or ""
    if sent and sent != (data.get("prompt") or ""):
        typer.secho(f"实际请求(已换算，仅供审计，勿再粘贴): {sent}", fg=typer.colors.YELLOW)
    typer.echo("参数: " + "  ".join(f"{k}={v}" for k, v in params.items()))
    if data.get("error"):
        typer.secho(f"错误: {data['error']}", fg=typer.colors.RED)

    inputs = data.get("inputs", [])
    typer.echo(f"参考图 ({len(inputs)}):")
    for i, item in enumerate(inputs, 1):
        if item.get("path"):
            typer.echo(
                f"  #{i} {item.get('label') or ''}"
                f"  sha256:{str(item.get('sha256'))[:12]}  -> {item['path']}"
            )
        else:
            typer.echo(f"  #{i} {item.get('source')}（URL，未落盘）")

    outputs = data.get("outputs", [])
    typer.echo(f"产物 ({len(outputs)}):")
    for item in outputs:
        layer = ""
        if item.get("z_index") is not None:
            layer = f" [z_index={item['z_index']}]"
            if item.get("name"):
                layer += f" {item['name']}"
        size = ""
        path = item.get("path")
        if path and os.path.exists(path):
            size = f"（{format_size(os.path.getsize(path))}）"
        typer.echo(f"  #{item.get('index')}{layer}: {path} {size}")
        if item.get("prompt_fragment"):
            typer.echo(f"      可粘进 prompt: {item['prompt_fragment']}")
        if item.get("text_recognition"):
            typer.echo(f"      {_summarize_ocr(item['text_recognition'])}")
    typer.echo("")
    typer.echo(f"目录: {directory}")
    # 失败任务（outputs 为空）同样保留了输入与提示词，应展示复现命令
    if outputs or inputs or data.get("prompt"):
        typer.echo(f"复现: seedream replay {data.get('run_id', run_id)}")


def _recover_replay_inputs(directory: Path, recorded_inputs: list[dict[str, Any]]) -> list[str]:
    """从任务记录恢复参考图列表（支持工作区移动后的相对副本回退，拒绝静默丢图）。"""
    images: list[str] = []
    for idx, item in enumerate(recorded_inputs, start=1):
        raw_path = item.get("path")
        if raw_path:
            p = Path(raw_path)
            if p.is_file():
                images.append(str(p))
                continue
            # 工作区移动/重命名后绝对路径失效时，回退查找当前任务目录下的 inputs/<文件名>
            local_copy = directory / "inputs" / p.name
            if local_copy.is_file():
                images.append(str(local_copy))
                continue

        src = str(item.get("source") or "").strip()
        if src and not src.startswith(("data:", "(data URI)")):
            if src.lower().startswith(("http://", "https://")) or Path(src).is_file():
                images.append(src)
                continue

        typer.secho(
            f"错误: 第 {idx} 张参考图副本与原始来源均不可用（{item.get('label') or raw_path or src}），无法复现",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)
    return images


@app.command()
def replay(
    ref: Annotated[str, typer.Argument(help="任务 id 或 'last'（默认最近一次）")] = "last",
    run: Annotated[bool, typer.Option("--run", help="真的执行（默认只做预演，不消耗额度）")] = False,
    model: Annotated[
        str | None,
        typer.Option("--model", "-m", help="可选：覆盖原任务的模型（如用 5.5 复现旧的 5.0-pro 任务）"),
    ] = None,
    timeout: _TimeoutOpt = 300,
) -> None:
    """
    复现一次生成任务 —— 用原任务的模型、提示词、参考图与参数重新生成一次。

    **默认只预演**（校验目标模型兼容性并打印参数摘要，不消耗额度），确认无误后加 --run 真跑。
    """
    try:
        source_id, directory = resolve_run(ref)
    except FileNotFoundError as e:
        typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    try:
        data = load_run(directory)
    except (OSError, json.JSONDecodeError) as e:
        typer.secho(f"错误: 无法读取记录 {directory}: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    params = data.get("params", {})
    recorded_model = params.get("model") or data.get("model") or LEGACY_RUN_MODEL_ID
    target_model_raw = model or recorded_model
    try:
        target_spec = resolve_model(target_model_raw)
    except ValueError as e:
        typer.secho(f"错误: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    prompt = data.get("prompt") or ""
    recorded_inputs = data.get("inputs", [])
    images = _recover_replay_inputs(directory, recorded_inputs)

    kind = data.get("kind") if data.get("kind") in RUN_KINDS else "draw"
    is_split = bool(params.get("layer_decomposition", False))
    size = params.get("size", "auto" if is_split else "2K")
    output_format = params.get("output_format", "png" if is_split else "jpeg")
    optimize = params.get("optimize", "standard")
    background = params.get("background", "opaque")
    max_images = params.get("max_images")
    ocr = params.get("ocr")

    # 显式用 --model 跨模型复现时，平滑降级不兼容的模型专属模式并提示
    if model is not None:
        if optimize not in target_spec.optimize_modes:
            typer.secho(
                f"  提示: {target_spec.display_name} 不支持 optimize={optimize}，复现时自动改为 standard",
                fg=typer.colors.YELLOW, err=True,
            )
            optimize = "standard"
        if not is_split and background == "auto" and "auto" not in target_spec.backgrounds:
            typer.secho(
                f"  提示: {target_spec.display_name} 不支持 background=auto，复现时自动改为 opaque",
                fg=typer.colors.YELLOW, err=True,
            )
            background = "opaque"
        if is_split and not target_spec.supports_split_options and (max_images is not None or ocr is not None):
            typer.secho(
                f"  提示: {target_spec.display_name} 不支持 max_images/OCR 参数，复现时已忽略",
                fg=typer.colors.YELLOW, err=True,
            )
            max_images = None
            ocr = None

    if not images and not prompt:
        typer.secho("错误: 该任务既没有提示词也没有参考图，无法复现", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    # 在预演返回之前即执行目标模型像素上限与输入/背景兼容性预检（避免预演绿灯、加 --run 却失败）
    validated_size = _validate_size(
        size,
        spec=target_spec,
        allow_auto=is_split,
        allow_custom=not is_split,
    )
    _validate_inputs_and_options(
        images,
        spec=target_spec,
        output_format=output_format,
        background=background,
        optimize=optimize,
        layer_decomposition=is_split,
        max_images=max_images,
        ocr=ocr,
    )

    effective_ocr = (target_spec.default_split_ocr if ocr is None else ocr) if is_split else False
    split_extras = ""
    if is_split:
        split_extras = " 图层拆分=开"
        if max_images is not None:
            split_extras += f" max_images={max_images}"
        if target_spec.supports_split_options:
            split_extras += f" OCR={'开' if effective_ocr else '关'}"

    typer.echo(f"  复现来源: {data.get('run_id', source_id)} ({kind})")
    typer.echo(f"  目标模型: {target_spec.display_name} ({target_spec.model_id})")
    typer.echo(f"  提示词: {prompt or '(空)'}")
    typer.echo(
        f"  参数: size={validated_size} format={output_format}"
        + split_extras
        + (f" 背景={background}" if not is_split and background != "opaque" else "")
    )
    typer.echo(f"  参考图: {len(images)} 张")
    for i, p in enumerate(images, 1):
        typer.echo(f"    #{i} {p}")

    if not run:
        typer.echo("")
        typer.secho("  预演结束（未调用 API）。确认无误后加 --run 真跑。", fg=typer.colors.YELLOW)
        return

    typer.echo("")
    result = _execute(
        kind=kind,
        model=target_spec.model_id,
        prompt=prompt or None,
        images=images,
        size=validated_size,
        output_format=output_format,
        watermark=bool(params.get("watermark", False)),
        optimize=optimize,
        timeout=timeout,
        layer_decomposition=is_split,
        max_images=max_images,
        ocr=ocr,
        background=background,
        replayed_from=data.get("run_id", source_id),
    )
    _print_result(result)
