"""Gera o ícone do Jarvis (orbe ciano/violeta) em src/jarvis/assets/jarvis.ico."""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
OUT = Path(__file__).resolve().parents[1] / "src" / "jarvis" / "assets"


def _lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    cx = cy = SIZE / 2

    # brilho externo
    glow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for r, alpha in ((236, 40), (212, 70), (190, 110)):
        gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(34, 211, 238, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(18))
    img = Image.alpha_composite(img, glow)

    # núcleo com gradiente radial
    core = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    px = core.load()
    radius = 172
    light = (150, 240, 255)
    cyan = (34, 211, 238)
    blue = (59, 130, 246)
    violet = (109, 40, 217)
    dark = (24, 20, 70)
    fx, fy = cx - radius * 0.34, cy - radius * 0.38
    max_d = radius * 1.75
    for y in range(SIZE):
        for x in range(SIZE):
            dx, dy = x - cx, y - cy
            dist = math.hypot(dx, dy)
            if dist > radius + 1:
                continue
            # alpha suave na borda (antialiasing)
            alpha = 255 if dist <= radius - 1.5 else int(255 * max(0.0, (radius + 1 - dist) / 2.5))
            # cor: gradiente radial deslocado (fonte de luz) + sombreamento pela borda
            ld = min(1.0, math.hypot(x - fx, y - fy) / max_d)
            edge = min(1.0, dist / radius)
            t = min(1.0, ld * 0.72 + edge * 0.45)
            if t < 0.22:
                col = _lerp(light, cyan, t / 0.22)
            elif t < 0.5:
                col = _lerp(cyan, blue, (t - 0.22) / 0.28)
            elif t < 0.78:
                col = _lerp(blue, violet, (t - 0.5) / 0.28)
            else:
                col = _lerp(violet, dark, (t - 0.78) / 0.22)
            px[x, y] = (*col, alpha)
    img = Image.alpha_composite(img, core)

    # reflexo superior
    gloss = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    gdr = ImageDraw.Draw(gloss)
    gdr.ellipse((cx - 120, cy - 142, cx + 52, cy - 52), fill=(255, 255, 255, 120))
    gloss = gloss.filter(ImageFilter.GaussianBlur(16))
    # recorta o reflexo ao círculo do orbe
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).ellipse((cx - radius + 2, cy - radius + 2, cx + radius - 2, cy + radius - 2), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    gloss.putalpha(Image.composite(gloss.getchannel("A"), Image.new("L", (SIZE, SIZE), 0), mask))
    img = Image.alpha_composite(img, gloss)

    # ondinha de voz no centro (barras brancas)
    bars = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bars)
    heights = (56, 118, 168, 100, 62)
    bar_w, gap = 22, 16
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x0 = cx - total / 2
    for i, hgt in enumerate(heights):
        bx = x0 + i * (bar_w + gap)
        bd.rounded_rectangle((bx, cy - hgt / 2 + 6, bx + bar_w, cy + hgt / 2 + 6), radius=bar_w / 2, fill=(255, 255, 255, 232))
    bars = bars.filter(ImageFilter.GaussianBlur(0.6))
    img = Image.alpha_composite(img, bars)

    png = OUT / "jarvis.png"
    img.save(png, "PNG")
    ico = OUT / "jarvis.ico"
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ico, format="ICO", sizes=sizes)
    print("salvo:", png, ico, img.size)


if __name__ == "__main__":
    main()
