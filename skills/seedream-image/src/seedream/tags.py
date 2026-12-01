"""prompt 内坐标标签的校验与换算。

**坐标口径（全流程统一为原图像素）**

- agent 在 prompt 里**直接写像素标签**：``<point>x y</point>`` / ``<bbox>x1 y1 x2 y2</bbox>``
- 本模块负责两件事：
  1. **校验**——标签是否有效、格式是否正确、疑似错误格式检测；
  2. **换算**——像素坐标 → 接口要求的 0~999 内部值。
- 换算是**内部行为**：换算后的 prompt 才是真正发给接口的内容，agent 全程只需使用原图像素。

多图场景下，标签归属由紧邻其前面的「图1 / 图一 / 图片2 / 第3张 / image 1」字样决定；
只有一张参考图时全部归属该图。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from .generate import normalize_coords

# 完整成对的坐标标签（point / bbox，名称大小写不敏感）
_PAIRED_TAG = re.compile(r"<\s*(point|bbox)\s*>(.*?)<\s*/\s*\1\s*>", re.IGNORECASE | re.DOTALL)

# 任意尖括号片段——用来找"没配对/写错名"的可疑标签
_ANY_TAG = re.compile(r"<[^<>\n]{0,60}>")

# 开标签 + 紧随其后的标签体（到下一个尖括号为止），用来判断"是不是想写坐标标签"
_TAG_START = re.compile(r"<\s*(?P<name>[^\s<>/]+)\s*>(?P<body>[^<>]*)")

# 只由数字与分隔符组成的标签体（如 "120 180 640 760"），才是坐标标签的形态
_NUMERIC_BODY = re.compile(r"^[\s\d,;，、+\-\.]+$")

# 坐标标签的合法名称
_COORD_NAMES: tuple[str, ...] = ("point", "bbox")

# 「高置信」标签名：只有严格等于这些，才够格在没有参考图时把请求拦下来
_STRICT_NAMES: tuple[str, ...] = ("point", "bbox", "box")

# 中文序号（参考图最多 10 张，覆盖一~十）
_CN_DIGITS: dict[str, int] = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

# 标签前的图片归属指示：
# - 「图1」「图一」「图片 2」「参考图1」「Image 2」
# - 「第3张」「第三张图」「第2幅图片」（严格要求量词「张/幅」，防止「书架第2层」「第3个按钮」误匹配！）
_IMAGE_REF = re.compile(
    r"(?:(?:参考)?(?:图片|图)|image)\s*(?P<n1>[0-9０-９]+|[一二三四五六七八九十])"
    r"|第\s*(?P<n2>[0-9０-９]+|[一二三四五六七八九十])\s*(?:张|幅)(?:参考)?(?:图片|图)?",
    re.IGNORECASE,
)

# 允许的坐标分隔符（除了空格）
_SEPARATORS = re.compile(r"[,;，、]")

_INT = re.compile(r"^[+-]?\d+$")


@dataclass
class TagIssue:
    """一条校验结论。``error`` 会中止发送，``warning`` 只提示。"""

    level: Literal["error", "warning"]
    message: str


@dataclass
class ConvertResult:
    """换算结果。"""

    prompt: str
    issues: list[TagIssue] = field(default_factory=list)
    converted: int = 0

    @property
    def errors(self) -> list[TagIssue]:
        """返回所有阻断发送的错误项。"""
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[TagIssue]:
        """返回所有不阻断发送的提示项。"""
        return [i for i in self.issues if i.level == "warning"]


def _parse_ref_number(raw_num: str) -> int:
    """将阿拉伯数字、全角数字或中文数字（一~十）解析为 1 基序号。"""
    if raw_num in _CN_DIGITS:
        return _CN_DIGITS[raw_num]
    normalized = raw_num.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return int(normalized)


def _resolve_image_ref(prompt: str, position: int, image_count: int) -> tuple[int | None, str | None]:
    """解析紧邻标签前的参考图归属序号（0 基）。

    :return: ``(0基索引, 错误原因)``。错误原因非空时应直接报错中止（例如引用了不存在的「图3」），
        严禁静默回退到更早出现的「图1」。
    """
    matches = list(_IMAGE_REF.finditer(prompt, 0, position))
    if matches:
        last = matches[-1]
        token = last.group("n1") or last.group("n2") or ""
        matched_text = last.group(0).strip()
        num = _parse_ref_number(token)
        if num < 1:
            return None, f"参考图编号从 1 开始（如 图1），不支持「{matched_text}」"
        if num > image_count:
            return None, (
                f"前面引用了「{matched_text}」，但本次只传入了 {image_count} 张参考图"
                f"（有效范围：图1 ~ 图{image_count}）"
            )
        return num - 1, None

    if image_count == 1:
        return 0, None
    return None, None


def _edit_distance(a: str, b: str) -> int:
    """Levenshtein 距离（只用于判断标签名是否近似 point / bbox）。"""
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _looks_like_coord_name(name: str) -> bool:
    """判断标签名是否「疑似坐标标签名」（宽松口径：只用于提示，不用于拦截）。"""
    low = name.lower().strip()
    if low in _STRICT_NAMES:
        return True
    if any(key in low for key in ("point", "box")):
        return True
    return 3 <= len(low) <= 6 and any(_edit_distance(low, t) <= 2 for t in _COORD_NAMES)


def _numeric_token_count(text: str) -> int:
    """统计"坐标式"整数的个数：纯数字 + 分隔符，且每个 token 都是整数。"""
    body = _SEPARATORS.sub(" ", text).strip()
    if not body or not _NUMERIC_BODY.match(body):
        return 0
    return len([t for t in body.split() if _INT.match(t)])


def _coordinate_candidates(prompt: str) -> list[tuple[str, str, bool]]:
    """列出 prompt 里本来想写坐标标签的片段，并给出置信度。

    :return: ``[(可展示的片段, 标签名, 是否高置信), ...]``
    """
    found: list[tuple[str, str, bool]] = []
    seen: set[str] = set()

    for match in _TAG_START.finditer(prompt):
        name = match.group("name")
        body = match.group("body").strip()
        numeric = _numeric_token_count(body) >= 2
        strict = name.lower().strip() in _STRICT_NAMES
        if not (strict or numeric or _looks_like_coord_name(name)):
            continue
        tag = f"<{name}>"
        if tag in seen:
            continue
        seen.add(tag)
        found.append((tag, name, strict or numeric))

    for match in _ANY_TAG.finditer(prompt):
        snippet = match.group(0)
        inner = snippet.strip("<>").strip()
        if _numeric_token_count(inner) < 2 or snippet in seen:
            continue
        seen.add(snippet)
        found.append((snippet, inner.split()[0], True))

    return found


def convert_prompt_tags(
    prompt: str,
    image_sizes: Sequence[tuple[int, int] | None],
) -> ConvertResult:
    """校验 prompt 里的像素坐标标签，并换算成内部请求坐标。

    :param prompt: 原始 prompt（原图像素标签形态）
    :param image_sizes: 参考图尺寸序列（顺序与传入的 ``--images`` 一致）；
        未知尺寸（如网络 URL）用 ``None`` 占位
    :return: :class:`ConvertResult`
    """
    result = ConvertResult(prompt=prompt)
    if not prompt:
        return result

    has_tag = bool(_PAIRED_TAG.search(prompt)) or any(
        confident for _, _, confident in _coordinate_candidates(prompt)
    )
    if has_tag and not image_sizes:
        result.issues.append(TagIssue(
            "error",
            "prompt 里有坐标标签，但本次没有参考图。坐标标签只用于图生图 / 编辑场景；"
            "文生图请去掉标签，或加上 --images",
        ))
        return result

    out: list[str] = []
    residual: list[str] = []
    cursor = 0

    for match in _PAIRED_TAG.finditer(prompt):
        segment = prompt[cursor:match.start()]
        residual.append(segment)
        out.append(segment)
        name = match.group(1).lower()
        raw = match.group(2)
        needed = 2 if name == "point" else 4
        span_text = prompt[match.start():match.end()]

        index, ref_err = _resolve_image_ref(prompt, match.start(), len(image_sizes))
        if ref_err is not None:
            result.issues.append(TagIssue("error", f"标签 {span_text} {ref_err}"))
            out.append(span_text)
            cursor = match.end()
            continue
        if index is None:
            result.issues.append(TagIssue(
                "error",
                f"标签 {span_text} 无法判断属于哪张参考图（本次有 {len(image_sizes)} 张）。"
                f"请在其前面写明「图1 / 图2」等归属，例如：将图1{span_text}…",
            ))
            out.append(span_text)
            cursor = match.end()
            continue

        size = image_sizes[index]
        if size is None or size[0] <= 0 or size[1] <= 0:
            result.issues.append(TagIssue(
                "error",
                f"标签 {span_text} 对应的参考图（第 {index + 1} 张）尺寸未知（如网络 URL），"
                f"无法换算像素坐标。请先下载并改用本地图片路径",
            ))
            out.append(span_text)
            cursor = match.end()
            continue

        # ── 格式校验 ──
        body = raw.strip()
        if _SEPARATORS.search(body):
            result.issues.append(TagIssue(
                "warning",
                f"标签 {span_text} 用了逗号等分隔符，已按空格兼容处理（推荐写法："
                f"<{name}>" + " ".join(["x"] * needed) + f"</{name}>）",
            ))
            body = _SEPARATORS.sub(" ", body)
        tokens = body.split()

        if len(tokens) != needed:
            hint = ""
            if name == "point" and len(tokens) == 4:
                hint = "（4 个值看起来是框选，请改用 <bbox>x1 y1 x2 y2</bbox>）"
            elif name == "bbox" and len(tokens) == 2:
                hint = "（2 个值看起来是点选，请改用 <point>x y</point>）"
            elif len(tokens) == 3:
                hint = "（<point> 需要 2 个值、<bbox> 需要 4 个值）"
            result.issues.append(TagIssue(
                "error",
                f"标签 {span_text} 的坐标个数不对：<{name}> 需要 {needed} 个值，"
                f"实际给了 {len(tokens)} 个{hint}",
            ))
            out.append(span_text)
            cursor = match.end()
            continue

        if not all(_INT.match(t) for t in tokens):
            bad = next(t for t in tokens if not _INT.match(t))
            result.issues.append(TagIssue(
                "error",
                f"标签 {span_text} 含非整数坐标「{bad}」。坐标必须是整数（不接受小数、单位或百分号）",
            ))
            out.append(span_text)
            cursor = match.end()
            continue

        values = [int(t) for t in tokens]
        width, height = size

        # ── 范围校验（上界含图片宽高，与 mark 网格边界刻度对齐）──
        dims = [width, height] if needed == 2 else [width, height, width, height]
        over = [(v, d) for v, d in zip(values, dims) if v < 0 or v > d]
        if over:
            v, d = over[0]
            result.issues.append(TagIssue(
                "error",
                f"标签 {span_text} 的坐标 {v} 超出图片范围（该方向 {d}px）。"
                f"坐标必须是**原图像素**：左上角 (0,0)，右下角为图片宽高",
            ))
            out.append(span_text)
            cursor = match.end()
            continue

        # ── 疑似错误格式检测（在原图像素上判断，不提前减 1 以免误判贴边 1px 窄框）──
        if needed == 4 and (values[0] > values[2] or values[1] > values[3]):
            result.issues.append(TagIssue(
                "warning", f"标签 {span_text} 的框是反的（左上角大于右下角），已自动纠正顺序",
            ))
            values = [
                min(values[0], values[2]), min(values[1], values[3]),
                max(values[0], values[2]), max(values[1], values[3]),
            ]
        if needed == 4 and (values[0] == values[2] or values[1] == values[3]):
            result.issues.append(TagIssue(
                "warning", f"标签 {span_text} 的框宽或高为 0，模型可能无法定位区域",
            ))

        # ── 换算（normalize_coords 内部将 [0, size] 映射到 [0, 999]）──
        nums = normalize_coords(width, height, *values)
        tag = "point" if needed == 2 else "bbox"
        out.append(f"<{tag}>{' '.join(str(n) for n in nums)}</{tag}>")
        result.converted += 1
        cursor = match.end()

    residual.append(prompt[cursor:])
    out.append(prompt[cursor:])
    result.prompt = "".join(out)

    # ── 配对之外的可疑片段（只在残留文本里找）──
    seen: set[str] = set()
    for snippet, name_seen, _ in _coordinate_candidates("".join(residual)):
        if name_seen in seen:
            continue
        seen.add(name_seen)
        if name_seen.lower().strip() in _STRICT_NAMES:
            result.issues.append(TagIssue(
                "warning",
                f"prompt 里有未闭合或格式可疑的坐标片段 {snippet}——"
                f"正确写法：<point>x y</point> / <bbox>x1 y1 x2 y2</bbox>",
            ))
        else:
            result.issues.append(TagIssue(
                "warning",
                f"prompt 里有形如坐标标签的片段 {snippet}；"
                f"若你想写坐标，正确写法是 <point>x y</point> / <bbox>x1 y1 x2 y2</bbox>；"
                f"若不是，可以忽略",
            ))

    return result
