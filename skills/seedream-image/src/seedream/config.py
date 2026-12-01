"""
Seedream 图像生成 — 模型规格注册表与全局配置常量

默认使用最新的 Seedream 5.5（``doubao-seedream-5-5-261028``），同时兼容
Seedream 5.0 Pro / 5.0 Flash 与火山方舟自定义推理接入点（``ep-...``）。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

# ── 模型规格注册表 ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ModelSpec:
    """单个 Seedream 模型的能力与参数边界规格。"""

    key: str                        # 标准短名：5.5 / 5.0-pro / 5.0-flash / endpoint
    model_id: str                   # 请求体实际下发的 model 字段（Model ID 或 ep-...）
    display_name: str               # 展示名称
    max_custom_pixels: int          # 自定义宽x高的单张总像素上限
    max_layers: int                 # 图层拆分最多输出的透明图层数（不含底图）
    supports_split_options: bool    # 是否支持 layer_decomposition_options (max_images / text_recognition)
    default_split_ocr: bool         # split 未显式传 --ocr/--no-ocr 时，是否默认开启富文本 OCR
    supports_native_rgba: bool      # 是否支持文生 RGBA、无 alpha 输入图生 RGBA、多图生 RGBA
    backgrounds: tuple[str, ...]    # 支持的 background 取值
    optimize_modes: tuple[str, ...] # 支持的 optimize_prompt_options.mode 取值


MODELS: dict[str, ModelSpec] = {
    "5.5": ModelSpec(
        key="5.5",
        model_id="doubao-seedream-5-5-261028",
        display_name="Seedream 5.5",
        max_custom_pixels=8_294_400,    # 2880x2880（16:9 最高支持 3840x2160 4K UHD-1）
        max_layers=99,                  # 1 底图 + 最多 99 图层（共 100 张）
        supports_split_options=True,
        default_split_ocr=True,
        supports_native_rgba=True,
        backgrounds=("opaque", "transparent", "auto"),
        optimize_modes=("standard",),
    ),
    "5.0-pro": ModelSpec(
        key="5.0-pro",
        model_id="doubao-seedream-5-0-pro-260628",
        display_name="Seedream 5.0 Pro",
        max_custom_pixels=4_624_220,    # 2048x2048x1.1025
        max_layers=16,                  # 1 底图 + 最多 16 图层
        supports_split_options=False,
        default_split_ocr=False,
        supports_native_rgba=False,
        backgrounds=("opaque", "transparent"),
        optimize_modes=("standard", "fast"),
    ),
    "5.0-flash": ModelSpec(
        key="5.0-flash",
        model_id="doubao-seedream-5-0-flash-260915",
        display_name="Seedream 5.0 Flash",
        max_custom_pixels=4_624_220,    # 2048x2048x1.1025
        max_layers=16,                  # 1 底图 + 最多 16 图层
        supports_split_options=False,
        default_split_ocr=False,
        supports_native_rgba=False,
        backgrounds=("opaque", "transparent"),
        optimize_modes=("standard",),
    ),
}

DEFAULT_MODEL_KEY: str = "5.5"
DEFAULT_MODEL_ID: str = MODELS[DEFAULT_MODEL_KEY].model_id
# v3.0.x 旧记录未写入 model 字段，复现时回退到当时的固定模型 5.0-pro 以保持原有行为
LEGACY_RUN_MODEL_ID: str = MODELS["5.0-pro"].model_id

_MODEL_ALIASES: dict[str, str] = {
    # 5.5
    "5.5": "5.5",
    "5-5": "5.5",
    "seedream-5.5": "5.5",
    "seedream-5-5": "5.5",
    "doubao-seedream-5.5": "5.5",
    "doubao-seedream-5-5": "5.5",
    MODELS["5.5"].model_id: "5.5",
    # 5.0-pro
    "5.0-pro": "5.0-pro",
    "5.0": "5.0-pro",
    "5.0pro": "5.0-pro",
    "5-0-pro": "5.0-pro",
    "pro": "5.0-pro",
    "seedream-5.0-pro": "5.0-pro",
    "seedream-5-0-pro": "5.0-pro",
    "doubao-seedream-5.0-pro": "5.0-pro",
    "doubao-seedream-5-0-pro": "5.0-pro",
    MODELS["5.0-pro"].model_id: "5.0-pro",
    # 5.0-flash
    "5.0-flash": "5.0-flash",
    "5.0flash": "5.0-flash",
    "5-0-flash": "5.0-flash",
    "flash": "5.0-flash",
    "seedream-5.0-flash": "5.0-flash",
    "seedream-5-0-flash": "5.0-flash",
    "doubao-seedream-5.0-flash": "5.0-flash",
    "doubao-seedream-5-0-flash": "5.0-flash",
    MODELS["5.0-flash"].model_id: "5.0-flash",
}


def resolve_model(model: str | None = None) -> ModelSpec:
    """
    将用户传入或环境变量配置的模型标识解析为 :class:`ModelSpec`。

    优先级：显式参数 ``model`` > 环境变量 ``$SEEDREAM_MODEL`` > 默认 ``5.5``。

    支持：
    - 短别名：``5.5`` / ``5.0-pro``（或 ``5.0``、``pro``）/ ``5.0-flash``（或 ``flash``）
    - 完整 Model ID（含同系列新日期快照，如 ``doubao-seedream-5-5-xxxxxx``）
    - 火山方舟在线推理接入点 ID（``ep-...``）：本地放宽为超集能力，但未显式传 ``--ocr`` 时不默认附带 5.5 专属字段

    :param model: 模型别名、Model ID 或接入点 ID；为 ``None`` 时读取环境变量或取默认值
    :return: 对应的 :class:`ModelSpec`
    :raises ValueError: 模型标识未知或不受本技能支持
    """
    raw = (model or os.getenv("SEEDREAM_MODEL") or DEFAULT_MODEL_KEY).strip()
    if not raw:
        raw = DEFAULT_MODEL_KEY
    low = raw.lower()

    if low in _MODEL_ALIASES:
        return MODELS[_MODEL_ALIASES[low]]

    # 同系列未来日期快照版本：继承对应代际规格，保留用户传入的精确 model_id
    if low.startswith("doubao-seedream-5-5-"):
        return replace(MODELS["5.5"], model_id=raw)
    if low.startswith("doubao-seedream-5-0-pro-"):
        return replace(MODELS["5.0-pro"], model_id=raw)
    if low.startswith("doubao-seedream-5-0-flash-"):
        return replace(MODELS["5.0-flash"], model_id=raw)

    # 自定义推理接入点（ep-...）：放行全部能力超集，交由接入点背后绑定的模型做最终裁决
    if low.startswith("ep-"):
        return ModelSpec(
            key="endpoint",
            model_id=raw,
            display_name=f"Seedream Endpoint ({raw})",
            max_custom_pixels=MODELS["5.5"].max_custom_pixels,
            max_layers=MODELS["5.5"].max_layers,
            supports_split_options=True,
            default_split_ocr=False,
            supports_native_rgba=True,
            backgrounds=("opaque", "transparent", "auto"),
            optimize_modes=("standard", "fast"),
        )

    if "4-0" in low or "4.0" in low or "4-5" in low or "4.5" in low:
        raise ValueError(
            f"不支持模型 '{raw}'：本技能面向 Seedream 5 系列（支持 5.5 / 5.0-pro / 5.0-flash 或接入点 ep-...）"
        )

    raise ValueError(
        f"未知模型 '{raw}'。支持: 5.5（默认，{MODELS['5.5'].model_id}）、"
        f"5.0-pro（{MODELS['5.0-pro'].model_id}）、"
        f"5.0-flash（{MODELS['5.0-flash'].model_id}），或火山方舟接入点 ID（ep-...）"
    )


# ── API 凭证与端点（动态解析，支持运行时/测试期修改环境变量）────────────────
# 请求发往 {resolve_api_base()}/images/generations。
# 火山方舟按套餐区分端点前缀，Key 与端点必须匹配，否则返回 401：
#   按量后付费   https://ark.cn-beijing.volces.com/api/v3        （默认）
#   coding plan  https://ark.cn-beijing.volces.com/api/coding/v3 （无图像接口，自动归一到 /api/v3）
#   agent plan   https://ark.cn-beijing.volces.com/api/plan/v3   （图像用量计入套餐额度）

DEFAULT_API_BASE: str = "https://ark.cn-beijing.volces.com/api/v3"


def resolve_api_key() -> str | None:
    """
    动态读取当前环境变量中的 API Key。

    优先级：``ARK_API_KEY`` > ``MODEL_IMAGE_API_KEY`` > ``MODEL_AGENT_API_KEY``。

    :return: API Key 字符串；均未设置时返回 ``None``
    """
    return (
        os.getenv("ARK_API_KEY")
        or os.getenv("MODEL_IMAGE_API_KEY")
        or os.getenv("MODEL_AGENT_API_KEY")
    )


def resolve_api_base() -> str:
    """
    动态读取并规范化当前环境变量中的 API Base URL。

    优先级：``ARK_BASE_URL`` > ``MODEL_IMAGE_API_BASE`` > 默认北京按量端点；
    若传入 coding plan 端点（无图像接口），自动归一到 ``/api/v3``。

    :return: 去除末尾斜杠且已归一化的 Base URL
    """
    raw = (
        os.getenv("ARK_BASE_URL")
        or os.getenv("MODEL_IMAGE_API_BASE")
        or DEFAULT_API_BASE
    ).rstrip("/")
    return re.sub(r"/api/coding/(?:lite/|pro/)?v3$", "/api/v3", raw)


# 保留模块级同名常量以兼容外部脚本直接 import（内部代码一律调 resolve_* 函数动态获取）
try:
    MODEL_ID: str = resolve_model().model_id
except ValueError:
    MODEL_ID = DEFAULT_MODEL_ID
API_KEY: str | None = resolve_api_key()
API_BASE: str = resolve_api_base()

# ── 数据根目录 ────────────────────────────────────────────────────────────────
# 解析顺序：$SEEDREAM_HOME（显式指定）> 当前工作目录/.seedream

HOME_DIRNAME: str = ".seedream"
RUNS_DIRNAME: str = "runs"
INDEX_FILENAME: str = "index.jsonl"


def resolve_home() -> Path:
    """
    返回数据根目录。

    :return: ``$SEEDREAM_HOME`` 解析后的绝对路径；未设置时为 ``cwd/.seedream``
    """
    override = os.getenv("SEEDREAM_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.cwd() / HOME_DIRNAME


def runs_dir() -> Path:
    """
    返回存放各次生成任务的目录：``<home>/runs``。

    :return: runs 子目录路径
    """
    return resolve_home() / RUNS_DIRNAME


def index_path() -> Path:
    """
    返回任务索引文件路径：``<home>/index.jsonl``（append-only，一行一条）。

    :return: 索引文件路径
    """
    return resolve_home() / INDEX_FILENAME


def ensure_home() -> Path:
    """
    确保数据根目录与 runs 子目录存在。

    :return: 数据根目录路径
    """
    runs_dir().mkdir(parents=True, exist_ok=True)
    return resolve_home()


MAX_REF_IMAGES: int = 10

# ── 参考图限制（对齐官方《图片生成 API》）───────────────────────────────────────
# 单张参考图：总像素 [196, 6000×6000]，宽高 > 14px，宽高比 [1/16, 16]，≤ 30MB
MAX_REF_PIXELS: int = 36_000_000
MIN_REF_PIXELS: int = 196
MIN_REF_EDGE: int = 14
MAX_REF_ASPECT: float = 16.0
MAX_REF_BYTES: int = 30 * 1024 * 1024

# 平台内联预览上限：产物达到这个体积就自动降档重渲染
PREVIEW_MAX_BYTES: int = 2 * 1024 * 1024

# ── 分辨率档位与像素下限 ──────────────────────────────────────────────────────
SIZE_TIERS: set[str] = {"1K", "1.5K", "2K"}
MIN_CUSTOM_PIXELS: int = 921_600  # 1280x720（5.5 / 5.0 系列通用下限；上限见 ModelSpec.max_custom_pixels）

# ── 图层拆分 ──────────────────────────────────────────────────────────────────
MAX_LAYERS: int = MODELS[DEFAULT_MODEL_KEY].max_layers
SPLIT_MIN_MAX_IMAGES: int = 2
SPLIT_MAX_MAX_IMAGES: int = 100

LAYER_ALLOWED_FORMATS: set[str] = {".png", ".jpg", ".jpeg"}
MIN_LAYER_PIXELS: int = 512 * 512   # 262_144

# 5.0 系列透明背景模式仅支持带透明通道的 PNG 输入图（5.5 无此限制）
ALPHA_LESS_FORMATS: set[str] = {".jpg", ".jpeg", ".bmp"}

IMAGE_FORMAT_MAP: dict[str, str] = {
    ".jpg": "jpeg", ".jpeg": "jpeg",
    ".png": "png",
    ".webp": "webp",
    ".bmp": "bmp",
    ".tiff": "tiff", ".tif": "tiff",
    ".gif": "gif",
    ".heic": "heic", ".heif": "heif",
}
