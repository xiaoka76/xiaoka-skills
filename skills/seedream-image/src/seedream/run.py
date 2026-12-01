"""
任务记录（run）—— 目录布局、命名、索引与读写。

一次生成 = 一个 run，落在 ``<home>/runs/<run_id>/``：

.. code-block:: text

    .seedream/
    ├── index.jsonl                  # append-only，一行一条，供 ls 直接读
    └── runs/
        └── 20261008-143022-a1b2c3/
            ├── run.json             # 唯一真相：这图是怎么来的
            ├── inputs/              # 参考图副本（内容寻址命名，可复用）
            └── outputs/             # 产物

设计要点：
- 目录名以日期时间开头 → ``ls runs/`` 自带时间排序，人和 agent 都不必解析 JSON
- 参考图在**发请求之前**就落盘并记入 run.json → 即使生成失败，输入依旧可复用
- run.json 是唯一真相：不再另写 per-image 的 .md 元数据（旧版散在两处，口径不一）
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import struct
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import IMAGE_FORMAT_MAP, ensure_home, index_path, runs_dir

# ── 常量 ──────────────────────────────────────────────────────────────────────

# 四种生成意图，与四个子命令一一对应
RUN_KINDS: tuple[str, ...] = ("draw", "edit", "split", "cutout")

# run id 形态：YYYYMMDD-HHMMSS-<6 位随机十六进制>（放宽到 4~8 位兼容旧版）
RUN_ID_RE: re.Pattern[str] = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4,8}$")

_VALID_STATUS: set[str] = {"running", "success", "error"}

# 规范化 MIME / 格式名 → 本地扩展名（不依赖操作系统注册表的 mimetypes）
_MIME_TO_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
}

_SUPPORTED_DATA_FORMATS: set[str] = set(IMAGE_FORMAT_MAP.values())


# ── 命名与路径 ────────────────────────────────────────────────────────────────


def new_run_id() -> str:
    """
    生成新的 run id，形如 ``20261008-143022-a1b2c3``（日期时间 + 6 位随机十六进制）。

    :return: run id 字符串
    """
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


def run_dir(run_id: str) -> Path:
    """
    返回指定 run 的目录：``<home>/runs/<run_id>``。

    :param run_id: 任务 id
    :return: 任务目录路径
    """
    return runs_dir() / run_id


def _pick_free_run_id() -> str:
    """挑一个当前尚不存在的 run id，防止同秒内并发/连跑撞目录。"""
    for _ in range(20):
        candidate = new_run_id()
        if not (runs_dir() / candidate).exists():
            return candidate
    raise RuntimeError("无法分配新的任务 id（同一秒内连续创建过多任务），请稍后重试")


def create_run(run_id: str | None = None) -> tuple[str, Path]:
    """
    创建一次任务的目录骨架（run.json 由 :func:`save_run` 后续写入）。

    :param run_id: 指定 run id；为 None 时自动生成（并确保不与已有目录重名）
    :return: (run_id, run 目录路径) 元组
    """
    ensure_home()
    rid = run_id or _pick_free_run_id()
    directory = runs_dir() / rid
    (directory / "inputs").mkdir(parents=True, exist_ok=True)
    (directory / "outputs").mkdir(parents=True, exist_ok=True)
    return rid, directory


def resolve_run(ref: str | None = None) -> tuple[str, Path]:
    """
    把用户输入的任务引用解析成 (run_id, 目录)。

    支持三种写法：
    - ``None`` / ``"last"``：最近一次任务
    - run id（``20261008-143022-a1b2c3``）
    - 目录路径或 run.json 路径

    :param ref: 任务引用
    :return: (run_id, 目录) 元组
    :raises FileNotFoundError: 找不到目标任务
    """
    if ref is None or ref == "last":
        latest = read_index(limit=1)
        if latest:
            rid = latest[0]["run_id"]
            candidate = runs_dir() / rid
            if (candidate / "run.json").is_file():
                return rid, candidate
        best: tuple[str, str, Path] | None = None
        if runs_dir().is_dir():
            for p in runs_dir().iterdir():
                if not p.is_dir() or not RUN_ID_RE.match(p.name) or not (p / "run.json").is_file():
                    continue
                try:
                    created = load_run(p).get("created_at") or ""
                except (OSError, json.JSONDecodeError):
                    created = ""
                key = (created, p.name)
                if best is None or key > (best[0], best[1]):
                    best = (created, p.name, p)
        if best is not None:
            return best[1], best[2]
        raise FileNotFoundError("还没有任何生成任务（先用 draw / edit / split / cutout 生成一次）")

    # 显式路径（目录或 run.json 文件）
    p = Path(ref).expanduser()
    if p.exists():
        if p.is_file():
            p = p.parent
        if (p / "run.json").is_file():
            return p.name, p.resolve()

    # run id（排除 "." / ".." 等相对路径伪匹配）
    if ref not in (".", "..") and "/" not in ref and "\\" not in ref:
        candidate = runs_dir() / ref
        if candidate.is_dir() and (candidate / "run.json").is_file():
            return ref, candidate

    raise FileNotFoundError(f"找不到任务: {ref}")


# ── 读写 ──────────────────────────────────────────────────────────────────────


def save_run(directory: Path, data: dict[str, Any]) -> None:
    """
    原子写入 run.json（先写临时文件再 os.replace，避免中途崩溃留下坏文件）。

    :param directory: run 目录
    :param data: 完整记录
    """
    directory = Path(directory)
    data["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    tmp = directory / f"run.json.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, directory / "run.json")


def load_run(directory: Path) -> dict[str, Any]:
    """
    读取 run.json。

    :param directory: run 目录或 run.json 路径
    :return: 记录字典
    """
    directory = Path(directory)
    path = directory if directory.suffix == ".json" else directory / "run.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def append_index(data: dict[str, Any]) -> None:
    """
    把一条任务摘要追加到 index.jsonl（append-only，供 ``ls`` 快速读取）。

    :param data: 完整记录
    """
    ensure_home()
    entry = {
        "run_id": data.get("run_id", ""),
        "kind": data.get("kind", ""),
        "model": data.get("model") or (data.get("params") or {}).get("model") or "",
        "status": data.get("status", ""),
        "created_at": data.get("created_at", ""),
        "prompt": (data.get("prompt") or "")[:200],
        "inputs": len(data.get("inputs", [])),
        "outputs": len(data.get("outputs", [])),
    }
    with open(index_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _scan_runs_fallback() -> list[dict[str, Any]]:
    """当 index.jsonl 缺失时，扫描 runs/ 目录下的 run.json 重建摘要列表（按时间倒序）。"""
    rdir = runs_dir()
    if not rdir.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for directory in rdir.iterdir():
        if not directory.is_dir() or not RUN_ID_RE.match(directory.name):
            continue
        if not (directory / "run.json").is_file():
            continue
        try:
            payload = load_run(directory)
        except (OSError, json.JSONDecodeError):
            continue
        found.append({
            "run_id": payload.get("run_id") or directory.name,
            "kind": payload.get("kind", ""),
            "model": payload.get("model") or (payload.get("params") or {}).get("model") or "",
            "status": payload.get("status", ""),
            "created_at": payload.get("created_at", ""),
            "prompt": (payload.get("prompt") or "")[:200],
            "inputs": len(payload.get("inputs", [])),
            "outputs": len(payload.get("outputs", [])),
            "dir": str(directory),
        })
    found.sort(key=lambda e: (e.get("created_at") or "", e["run_id"]), reverse=True)
    return found


def read_index(limit: int | None = None) -> list[dict[str, Any]]:
    """
    倒序读取索引（最新在前）。同一 run 有多条时只保留最后一条。

    若 ``index.jsonl`` 被误删而 ``runs/`` 仍在，会自动回退扫描 ``runs/`` 目录。

    :param limit: 最多返回条数；``None`` 或 ``0`` 表示返回全部
    :return: 摘要字典列表
    """
    path = index_path()
    if not path.exists():
        alive = _scan_runs_fallback()
        if limit is not None and limit > 0:
            return alive[:limit]
        return alive

    latest: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = entry.get("run_id", "")
            if not rid:
                continue
            if rid not in latest:
                order.append(rid)
            latest[rid] = entry
    entries = [latest[rid] for rid in order]
    entries.reverse()
    alive = []
    for entry in entries:
        directory = runs_dir() / entry["run_id"]
        # 索引是 append-only 的：以磁盘上含 run.json 的真实任务目录为准，跳过已删除的幽灵条目
        if not (directory / "run.json").is_file():
            continue
        entry["dir"] = str(directory)
        alive.append(entry)
    if limit is not None and limit > 0:
        return alive[:limit]
    return alive


def list_legacy_runs() -> list[dict[str, Any]]:
    """
    列出 v2 遗留目录（``generate/``、``edit/``），只读，不迁移。

    :return: 摘要字典列表（按时间倒序）
    """
    home = ensure_home()
    legacy: list[dict[str, Any]] = []
    for kind in ("generate", "edit"):
        base = home / kind
        if not base.is_dir():
            continue
        for d in base.iterdir():
            if not d.is_dir():
                continue
            sess = d / "session.json"
            if not sess.exists():
                continue
            try:
                with open(sess, "r", encoding="utf-8") as f:
                    payload = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            legacy.append({
                "run_id": d.name,
                "kind": f"legacy-{kind}",
                "status": payload.get("status", payload.get("state_machine", {}).get("current_state", "?")),
                "created_at": payload.get("created_at", ""),
                "prompt": (payload.get("prompt") or "")[:200],
                "inputs": len(payload.get("ref_images", payload.get("images", []))),
                "outputs": len(payload.get("outputs", [])),
                "dir": str(d),
            })
    legacy.sort(key=lambda e: (e.get("created_at") or "", e["run_id"]), reverse=True)
    return legacy


# ── Data URI 与图片头部尺寸解析 ──────────────────────────────────────────────


def parse_data_url(data_url: str) -> tuple[str, bytes]:
    """
    解析并严格校验图片 Data URI（``data:image/<format>;base64,<payload>``）。

    会将 ``image/jpg`` 或大写 ``image/PNG`` 规范化为官方接口要求的小写格式名（如 ``jpeg``、``png``），
    并对载荷做严格的 Base64 校验。

    :param data_url: 原始 Data URI 字符串
    :return: ``(规范化小写格式名, 解码后的图片原始字节)`` 元组
    :raises ValueError: Data URI 缺逗号、非 base64 图片格式、含非法 base64 字符或内容为空
    """
    if "," not in data_url:
        raise ValueError("无效的 data URI（缺少逗号分隔符），应为 data:image/<格式>;base64,<编码>")

    header, b64_payload = data_url.split(",", 1)
    header_low = header.strip().lower()
    if not header_low.startswith("data:image/"):
        raise ValueError(f"不支持的 data URI 类型（仅支持 data:image/...）: {header[:40]}")
    if ";base64" not in header_low:
        raise ValueError("data URI 必须采用 ;base64 编码（如 data:image/png;base64,...）")

    mime = header_low.split(":", 1)[1].split(";", 1)[0].strip()
    fmt = mime.removeprefix("image/")
    if fmt == "jpg":
        fmt = "jpeg"
    elif fmt == "tif":
        fmt = "tiff"
    if fmt not in _SUPPORTED_DATA_FORMATS:
        raise ValueError(
            f"data URI 图片格式不支持: '{fmt}'，支持: {', '.join(sorted(_SUPPORTED_DATA_FORMATS))}"
        )

    cleaned = re.sub(r"\s+", "", b64_payload)
    if not cleaned:
        raise ValueError("data URI 的 base64 载荷为空")
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"data URI 含非法 base64 数据: {e}") from e
    if not raw:
        raise ValueError("data URI 解码后字节为空")

    return fmt, raw


def guess_ext_from_data_url(data_url: str) -> str:
    """
    从 data URL 的 MIME 推断标准文件扩展名。

    :param data_url: Data URI 字符串
    :return: 带点号的小写扩展名（如 ``.png``、``.jpg``）
    """
    mime = data_url.split(",", 1)[0].split(":", 1)[-1].split(";", 1)[0].strip().lower()
    return _MIME_TO_EXT.get(mime, ".png")


def data_url_to_bytes(data_url: str) -> bytes:
    """
    解码并校验 data URL 的 base64 载荷。

    :param data_url: Data URI 字符串
    :return: 解码后的原始字节
    :raises ValueError: Data URI 格式或 Base64 载荷不合法
    """
    _, raw = parse_data_url(data_url)
    return raw


def _parse_tiff_dimensions(data: bytes) -> tuple[int, int]:
    """从 TIFF 字节流头部解析 (width, height)（支持小端 II 与大端 MM）。"""
    endian = "<" if data[:4] == b"II*\x00" else ">"
    try:
        ifd_offset = struct.unpack(f"{endian}I", data[4:8])[0]
        if ifd_offset + 2 > len(data):
            return (0, 0)
        num_entries = struct.unpack(f"{endian}H", data[ifd_offset:ifd_offset + 2])[0]
        width = height = 0
        pos = ifd_offset + 2
        for _ in range(num_entries):
            if pos + 12 > len(data):
                break
            tag, field_type, count = struct.unpack(f"{endian}HHI", data[pos:pos + 8])
            val_bytes = data[pos + 8:pos + 12]
            pos += 12
            if count != 1 or tag not in (256, 257):
                continue
            if field_type == 3:  # SHORT (uint16)
                val = struct.unpack(f"{endian}H", val_bytes[:2])[0]
            elif field_type == 4:  # LONG (uint32)
                val = struct.unpack(f"{endian}I", val_bytes)[0]
            else:
                continue
            if tag == 256:
                width = val
            elif tag == 257:
                height = val
            if width and height:
                return (width, height)
    except struct.error:
        return (0, 0)
    return (0, 0)


def _parse_heif_dimensions(data: bytes) -> tuple[int, int]:
    """从 ISO-BMFF（HEIC/HEIF）字节流中提取最大 ispe 属性框的宽高，并兼容 irot 旋转。"""
    best_w = best_h = 0
    idx = 0
    while True:
        found = data.find(b"ispe", idx)
        if found < 4 or found + 16 > len(data):
            break
        box_size = struct.unpack(">I", data[found - 4:found])[0]
        if box_size >= 20:
            w, h = struct.unpack(">II", data[found + 8:found + 16])
            if 0 < w <= 65535 and 0 < h <= 65535 and w * h > best_w * best_h:
                best_w, best_h = w, h
        idx = found + 4
    if not (best_w and best_h):
        return (0, 0)
    # 检查是否有 90°/270° 旋转框 irot（size=9, type='irot', 1 byte angle_code: 1=90°, 3=270°）
    irot_pos = data.find(b"irot")
    if irot_pos >= 4 and irot_pos + 5 <= len(data):
        irot_size = struct.unpack(">I", data[irot_pos - 4:irot_pos])[0]
        if irot_size == 9 and (data[irot_pos + 4] & 0x03) in (1, 3):
            return (best_h, best_w)
    return (best_w, best_h)


def read_image_dimensions(data: bytes) -> tuple[int, int]:
    """
    从图片字节流头部解析宽高（纯标准库支持 PNG/JPEG/GIF/WebP/BMP/TIFF/HEIC/HEIF）。

    :param data: 图片原始字节
    :return: ``(width, height)``，无法识别时返回 ``(0, 0)``
    """
    if len(data) < 8:
        return (0, 0)

    # PNG: IHDR chunk 中 width/height 为 4 字节大端
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        try:
            return struct.unpack(">II", data[16:24])
        except struct.error:
            return (0, 0)

    # GIF: width/height 为 2 字节小端，偏移 6
    if data[:6] in (b"GIF87a", b"GIF89a"):
        try:
            return struct.unpack("<HH", data[6:10])
        except struct.error:
            return (0, 0)

    # BMP: width/height 为 4 字节小端，偏移 18
    if data[:2] == b"BM":
        try:
            width, height = struct.unpack("<ii", data[18:26])
            return (abs(width), abs(height))
        except struct.error:
            return (0, 0)

    # TIFF: II*\x00 或 MM\x00*
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return _parse_tiff_dimensions(data)

    # WebP: RIFF....WEBP，按子格式解析
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        try:
            if chunk == b"VP8 " and len(data) >= 30:
                width, height = struct.unpack("<HH", data[26:30])
                return (width & 0x3FFF, height & 0x3FFF)
            if chunk == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            if chunk == b"VP8X" and len(data) >= 30:
                return (
                    int.from_bytes(data[24:27], "little") + 1,
                    int.from_bytes(data[27:30], "little") + 1,
                )
        except struct.error:
            return (0, 0)

    # HEIC / HEIF (ISO-BMFF ftyp)
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (
        b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif",
    ):
        return _parse_heif_dimensions(data)

    # JPEG: 扫描 SOF 标记
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            # SOF 范围 0xC0~0xCF，排除 0xC4(DHT)/0xC8(JPG)/0xCC(DAC)
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[i + 5:i + 9])
                return (width, height)
            if i + 4 <= len(data):
                seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
                if seg_len < 2:
                    break
                i += 2 + seg_len
            else:
                break
        return (0, 0)

    return (0, 0)


def probe_bytes_dimensions(raw: bytes) -> tuple[int, int] | None:
    """
    从图片字节流提取正整数 ``(width, height)``（优先 Pillow，回退纯标准库头部解析）。

    :param raw: 图片原始字节
    :return: ``(width, height)``；无法识别或尺寸非正时返回 ``None``
    """
    try:
        import io
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if w > 0 and h > 0:
                return (w, h)
    except Exception:
        pass
    w, h = read_image_dimensions(raw)
    return (w, h) if (w > 0 and h > 0) else None


# ── 输入记录 ──────────────────────────────────────────────────────────────────


def record_input(directory: Path, ref: str) -> dict[str, Any]:
    """
    记录一张参考图：本地文件 / data URI 复制进 ``inputs/``（内容寻址命名），URL 只记链接。

    在**发请求之前**调用，因此即使生成失败，输入也已经被保存下来可复用。

    :param directory: run 目录
    :param ref: 用户传入的参考图（本地路径 / Data URI / http(s) URL）
    :return: 输入记录项 {source, path, sha256, size, width, height, label}
    :raises FileNotFoundError: 本地路径不存在
    :raises ValueError: Data URI 非法或路径指向目录
    """
    low = ref.strip().lower()
    if low.startswith(("http://", "https://")):
        return {
            "source": ref,
            "path": None,
            "sha256": None,
            "size": None,
            "width": None,
            "height": None,
            "label": ref,
        }

    if low.startswith("data:"):
        fmt, raw = parse_data_url(ref)
        ext = _MIME_TO_EXT.get(f"image/{fmt}", f".{fmt}")
        source = "(data URI)"
        name = f"data-uri{ext}"
    else:
        src = Path(ref).expanduser()
        if src.is_dir():
            raise ValueError(f"参考图路径是目录而非文件: {ref}")
        if not src.is_file():
            raise FileNotFoundError(f"参考图不存在: {ref}")
        raw = src.read_bytes()
        ext = src.suffix.lower() or ".png"
        source = str(src.resolve())
        name = src.name

    digest = hashlib.sha256(raw).hexdigest()
    target = Path(directory) / "inputs" / f"{digest[:12]}{ext}"
    if not target.exists():
        target.write_bytes(raw)

    dims = probe_bytes_dimensions(raw)
    width: int | None = dims[0] if dims else None
    height: int | None = dims[1] if dims else None
    dim_str = f"{width}x{height}, " if (width and height) else ""
    return {
        "source": source,
        "path": str(target.resolve()),
        "sha256": digest,
        "size": len(raw),
        "width": width,
        "height": height,
        "label": f"{name} ({dim_str}{format_size(len(raw))})",
    }


# ── 展示辅助 ──────────────────────────────────────────────────────────────────


def format_size(num_bytes: int | None) -> str:
    """
    把字节数格式化为易读字符串。

    :param num_bytes: 文件字节数；未知时传 ``None``
    :return: 格式化后的体积字符串（如 ``577 KB``、``2.4 MB``）
    """
    if num_bytes is None or num_bytes < 0:
        return "?"
    if num_bytes == 0:
        return "0 B"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / 1024 / 1024:.1f} MB"
    return f"{num_bytes / 1024:.0f} KB"
