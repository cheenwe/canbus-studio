#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成应用图标（开发工具，运行需要 Pillow，非运行时依赖）。

    python tools/make_icon.py

产出 assets/logo.png（界面图标）与 assets/app.ico（Windows exe 图标）。
图形语言：深海军蓝底 + 蓝色 CAN 波形 + 两个端点，缩到 16px 仍可辨认。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
S = 1024


def _lerp(c1, c2, t):
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))


def build() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    top, bottom = (19, 49, 92), (8, 29, 56)
    grad = Image.new("RGB", (S, S))
    px = grad.load()
    for y in range(S):
        color = _lerp(top, bottom, y / (S - 1))
        for x in range(S):
            px[x, y] = color
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=228, fill=255)
    img.paste(grad, (0, 0), mask)

    draw = ImageDraw.Draw(img)
    points = [
        (0.13 * S, 0.60 * S), (0.28 * S, 0.60 * S), (0.37 * S, 0.28 * S),
        (0.49 * S, 0.76 * S), (0.59 * S, 0.45 * S), (0.67 * S, 0.60 * S),
        (0.87 * S, 0.60 * S),
    ]
    draw.line(points, fill="#1D4ED8", width=96, joint="curve")
    draw.line(points, fill="#3B82F6", width=64, joint="curve")
    draw.line(points, fill="#BFDBFE", width=26, joint="curve")
    for x, y in (points[0], points[-1]):
        draw.ellipse([x - 34, y - 34, x + 34, y + 34], fill="#E0F2FE")
        draw.ellipse([x - 18, y - 18, x + 18, y + 18], fill="#2563EB")
    return img


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    img = build()
    img.resize((256, 256), Image.LANCZOS).save(ASSETS / "logo.png")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ASSETS / "app.ico", sizes=sizes)
    print("已生成:", ASSETS / "logo.png", ASSETS / "app.ico")


if __name__ == "__main__":
    main()
