"""Рисует набор эмодзи Infragram: объёмные лаймовые плитки с выпуклым значком.

Запуск (один раз, результат лежит в репозитории):
    python deploy/emoji/render_infragram_emoji.py /путь/к/@tabler/icons/icons out_dir

Объём даёт карта высот: края плитки скруглены фаской, значок выдавлен над
плиткой; свет — сверху-слева, с бликом. Значки — Tabler Icons (MIT).
Формат под Telegram: 100×100 WEBP, прозрачный фон.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import cairosvg
import numpy as np
from PIL import Image, ImageFilter

S = 400                          # рисуем крупно, потом уменьшаем до 100
TILE = (0.07, 0.07, 0.93, 0.89)  # плитка, доли холста
RADIUS = 0.24
LIME = np.array([198, 242, 78]) / 255
LIME_DEEP = np.array([118, 168, 18]) / 255
INK = np.array([34, 44, 22]) / 255
LIGHT = np.array([-0.45, -0.65, 0.62])
LIGHT = LIGHT / np.linalg.norm(LIGHT)

ICONS = json.loads((Path(__file__).with_name("infragram_emoji.json")).read_text(encoding="utf-8"))


def _mask_from_svg(path: Path, box: int, stroke: float) -> np.ndarray:
    svg = path.read_text(encoding="utf-8").replace('stroke="currentColor"', 'stroke="#fff"')
    svg = svg.replace('fill="currentColor"', 'fill="#fff"').replace('stroke-width="2"', f'stroke-width="{stroke}"')
    png = cairosvg.svg2png(bytestring=svg.encode(), output_width=box, output_height=box)
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))[..., 3] / 255.0


def _blur(a: np.ndarray, r: float) -> np.ndarray:
    im = Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8))
    return np.asarray(im.filter(ImageFilter.GaussianBlur(r))) / 255.0


def _rounded_rect() -> np.ndarray:
    im = Image.new("L", (S, S), 0)
    from PIL import ImageDraw
    x0, y0, x1, y1 = (int(v * S) for v in TILE)
    ImageDraw.Draw(im).rounded_rectangle((x0, y0, x1, y1), radius=int(RADIUS * S), fill=255)
    return np.asarray(im) / 255.0


def _normals(h: np.ndarray, k: float) -> np.ndarray:
    gy, gx = np.gradient(h * k)
    n = np.dstack([-gx, -gy, np.ones_like(h)])
    return n / np.linalg.norm(n, axis=2, keepdims=True)


def _shade(n: np.ndarray, base: np.ndarray, spec_pow: float, spec_k: float) -> np.ndarray:
    lam = np.clip(n @ LIGHT, 0, 1)[..., None]
    half = LIGHT + np.array([0, 0, 1.0])
    half = half / np.linalg.norm(half)
    spec = np.clip(n @ half, 0, 1)[..., None] ** spec_pow * spec_k
    return np.clip(base * (0.35 + 0.8 * lam) + spec, 0, 1)


def render(icon_dir: Path, name: str, filled: bool) -> Image.Image:
    tile = _rounded_rect()
    # Фаска плитки: размытая маска даёт скруглённые края, середина плоская.
    tile_h = _blur(tile, 18)
    box = int(S * 0.56)
    sub = "filled" if filled else "outline"
    g = _mask_from_svg(icon_dir / sub / f"{name}.svg", box, 2.4)
    glyph = np.zeros((S, S))
    ox, oy = (S - box) // 2, int(S * 0.465) - box // 2
    glyph[oy:oy + box, ox:ox + box] = g
    glyph_h = _blur(glyph, 4.5) * glyph.clip(0, 1) ** 0.15
    # Цвет: плитка — лайм с переходом к глубокому сверху вниз, значок — графит.
    yy = np.linspace(0, 1, S)[:, None, None]
    tile_col = LIME * (1 - 0.55 * yy) + LIME_DEEP * (0.55 * yy)
    col = tile_col * (1 - glyph[..., None]) + INK * glyph[..., None]
    h = tile_h * 1.0 + glyph_h * 1.8
    rgb = _shade(_normals(h, 60), col, 40, 0.55)
    # Глянцевый блик в верхней части плитки.
    yy2, xx2 = np.mgrid[0:S, 0:S] / S
    gloss = np.exp(-(((xx2 - 0.42) / 0.36) ** 2 + ((yy2 - 0.2) / 0.1) ** 2)) * 0.34 * tile
    rgb = np.clip(rgb + gloss[..., None] * (1 - glyph[..., None]), 0, 1)
    # Тень под плиткой — объект стоит над поверхностью.
    shadow = np.roll(_blur(tile, 14), int(S * 0.035), axis=0) * 0.45
    alpha = np.maximum(tile, shadow)
    out = rgb * tile[..., None]
    a = np.clip(alpha, 0, 1)
    rgba = np.dstack([np.where(tile[..., None] > 0, out / np.maximum(tile[..., None], 1e-6), 0), a])
    im = Image.fromarray((np.clip(rgba, 0, 1) * 255).astype(np.uint8), "RGBA")
    return im.resize((100, 100), Image.LANCZOS)


def main() -> None:
    icon_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for it in ICONS:
        render(icon_dir, it["icon"], it.get("filled", False)).save(out / f"{it['key']}.webp", "WEBP", lossless=True)


if __name__ == "__main__":
    main()
