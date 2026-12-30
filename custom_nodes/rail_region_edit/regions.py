"""Rasterize marked regions without burning annotations into source pixels."""

import json
import math

from PIL import Image, ImageDraw


COLORS = {
    "0,0,0": "black",
    "255,255,255": "white",
    "255,0,0": "red",
    "0,255,0": "green",
    "0,0,255": "blue",
    "128,128,128": "gray",
}


def parse_strokes(value):
    if not isinstance(value, str) or len(value) > 1_000_000:
        raise ValueError("区域标记数据无效")
    strokes = []
    for raw in value.split("|"):
        if not raw:
            continue
        parts = raw.split(":")
        if len(parts) not in (6, 7):
            raise ValueError("区域标记格式无效")
        mode, shape, size, opacity, color = parts[:5]
        marker = parts[5] if len(parts) == 7 else None
        if mode not in ("brush", "erase") or shape not in ("free", "box", "square"):
            raise ValueError("区域标记工具无效")
        if color not in COLORS or (
            marker is not None
            and (shape != "square" or marker not in "123456" or len(marker) != 1)
        ):
            raise ValueError("区域颜色或编号无效")
        size, opacity = float(size), float(opacity)
        if (
            not math.isfinite(size)
            or not 1 <= size <= 256
            or not math.isfinite(opacity)
            or not 0 < opacity <= 1
        ):
            raise ValueError("区域画笔参数无效")
        points = []
        for item in parts[-1].split(";"):
            pair = item.split(",")
            if len(pair) != 2:
                raise ValueError("区域坐标无效")
            point = tuple(float(x) for x in pair)
            if not all(math.isfinite(x) and abs(x) <= 1_000_000 for x in point):
                raise ValueError("区域坐标无效")
            points.append(point)
        if len(points) < 2 or len(points) > 30_000:
            raise ValueError("区域笔迹点数无效")
        xs, ys = zip(*points)
        strokes.append(
            {
                "mode": mode,
                "shape": shape,
                "size": round(size),
                "color": color,
                "marker": marker,
                "points": points,
                "box": (min(xs), min(ys), max(xs), max(ys)),
            }
        )
    if len(strokes) > 2000:
        raise ValueError("区域笔迹过多")
    return strokes


def stroke_keys(strokes):
    keys = [
        f"number_{s['marker']}" if s["marker"] else f"color_{COLORS[s['color']]}"
        for s in strokes
    ]
    labels = set()
    # A small old-style number badge inside a color frame labels that whole frame.
    for i, stroke in enumerate(strokes):
        if not stroke["marker"] or stroke["mode"] != "brush":
            continue
        x0, y0, x1, y1 = stroke["box"]
        candidates = []
        for j, frame in enumerate(strokes):
            a, b, c, d = frame["box"]
            if (
                not frame["marker"]
                and frame["mode"] == "brush"
                and frame["shape"] == "box"
                and a <= x0 <= x1 <= c
                and b <= y0 <= y1 <= d
                and (x1 - x0) * (y1 - y0) < (c - a) * (d - b) * 0.5
            ):
                candidates.append((max(0, c - a) * max(0, d - b), j))
        if candidates:
            j = min(candidates)[1]
            if j in labels and keys[j] != keys[i]:
                raise ValueError("同一方框存在多个编号，请分别框选完整区域")
            keys[j] = keys[i]
            labels.add(j)
    return keys


def instructions(value):
    value = json.loads(value) if isinstance(value, str) else value
    allowed = {f"number_{x}" for x in "123456"} | {
        f"color_{x}" for x in COLORS.values()
    }
    if not isinstance(value, dict) or any(
        k not in allowed or not isinstance(v, str) or len(v) > 2000
        for k, v in value.items()
    ):
        raise ValueError("每区域修改要求无效")
    return value


def build_regions(width, height, brush_data, prompt, region_prompts):
    if not isinstance(prompt, str) or len(prompt) > 8000:
        raise ValueError("编辑指令过长或无效")
    if width * height > 32_000_000:
        raise ValueError("区域编辑图片不能超过3200万像素")
    values = instructions(region_prompts)
    strokes = parse_strokes(brush_data)
    keys = stroke_keys(strokes)
    masks = {}
    for stroke, key in zip(strokes, keys):
        painted = Image.new("L", (width, height))
        draw = ImageDraw.Draw(painted)
        if stroke["shape"] in ("box", "square"):
            draw.rectangle(stroke["box"], fill=255)
        else:
            draw.line(stroke["points"], fill=255, width=stroke["size"], joint="curve")
        if stroke["mode"] == "erase":
            for mask in masks.values():
                mask.paste(0, mask=painted)
        else:
            for other, mask in masks.items():
                if other != key:
                    mask.paste(0, mask=painted)
            masks.setdefault(key, Image.new("L", (width, height))).paste(
                255, mask=painted
            )
    result = []
    for key, mask in masks.items():
        if not mask.getbbox():
            continue
        individual = values.get(key, "").strip()
        text = prompt.strip()
        if individual:
            text = (
                f"当前区域的修改要求：{individual}\n共同约束：{text}"
                if text
                else individual
            )
        if not text:
            raise ValueError("请填写主提示词或当前区域的修改要求")
        text += "\n只修改当前遮罩覆盖的区域，保留其余结构与光照；不要生成任何辅助编号、方框或标签。"
        result.append((key, mask, text))
    if not result:
        raise ValueError("未检测到有效编辑范围，请重新绘制区域")
    return result
