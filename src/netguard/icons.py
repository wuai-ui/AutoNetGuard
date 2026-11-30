"""托盘与应用图标（Pillow 动态绘制，无需外部图片资源）。"""

from __future__ import annotations

from PIL import Image, ImageDraw

_GREEN = (16, 185, 129)
_GRAY = (71, 85, 105)
_RED = (239, 68, 68)
_AMBER = (245, 158, 11)
_WHITE = (255, 255, 255)


def _draw_power(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], width: int) -> None:
    left, top, right, bottom = box
    draw.arc(box, start=120, end=60, fill=_WHITE, width=width)
    center_x = (left + right) // 2
    draw.line(
        [(center_x, top - width), (center_x, (top + bottom) // 2)],
        fill=_WHITE,
        width=width,
    )


def create_tray_image(state: str = 'up', size: int = 64) -> Image.Image:
    """state: up / down / paused"""
    scale = size / 64.0
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def box(values: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        return tuple(int(value * scale) for value in values)  # type: ignore[return-value]

    if state == 'paused':
        draw.ellipse(box((4, 4, 60, 60)), fill=_AMBER)
        draw.rectangle(box((23, 20, 29, 44)), fill=_WHITE)
        draw.rectangle(box((35, 20, 41, 44)), fill=_WHITE)
        return img

    if state == 'down':
        draw.ellipse(box((4, 4, 60, 60)), fill=_GRAY)
        draw.line(box((18, 18, 46, 46)), fill=_RED, width=max(2, int(6 * scale)))
        draw.line(box((18, 46, 46, 18)), fill=_RED, width=max(2, int(6 * scale)))
        return img

    draw.ellipse(box((4, 4, 60, 60)), fill=_GREEN)
    _draw_power(draw, box((17, 19, 47, 49)), max(2, int(5 * scale)))
    return img


def create_app_icon(size: int = 256) -> Image.Image:
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((4, 4, size - 4, size - 4), fill=_GREEN)
    margin = int(size * 0.27)
    _draw_power(
        draw,
        (margin, margin + 4, size - margin, size - margin + 4),
        max(3, int(size * 0.075)),
    )
    return img


def save_ico(path: str, sizes: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)) -> None:
    image = create_app_icon(256)
    image.save(
        path,
        format='ICO',
        sizes=[(size, size) for size in sizes],
    )
