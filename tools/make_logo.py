# -*- coding: utf-8 -*-
"""Генератор логотипа Pearl Miner: золотая жемчужина с буквой K.

Запуск: python tools/make_logo.py
Создаёт assets/logo.png, assets/logo_256.png, assets/logo_48.png и assets/logo.ico
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
ASSETS.mkdir(exist_ok=True)

S = 1024  # рисуем в большом размере, потом уменьшаем


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))


def radial_gradient(size, center, radius, stops, offset=(0, 0)):
    """stops: [(t, (r,g,b)), ...] — радиальный градиент от offset-центра."""
    w, h = size
    img = Image.new("RGBA", size)
    px = img.load()
    cx, cy = center[0] + offset[0], center[1] + offset[1]
    maxd = radius * 1.6
    for y in range(h):
        for x in range(w):
            d = math.hypot(x - cx, y - cy) / maxd
            if d >= 1:
                px[x, y] = stops[-1][1] + (255,)
                continue
            t = d
            for i in range(len(stops) - 1):
                t0, c0 = stops[i]
                t1, c1 = stops[i + 1]
                if t0 <= t <= t1:
                    k = (t - t0) / (t1 - t0) if t1 > t0 else 0
                    px[x, y] = lerp(c0, c1, k) + (255,)
                    break
    return img


def vertical_gradient(size, top, bottom):
    w, h = size
    img = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=lerp(top, bottom, t) + (255,))
    return img


def build_icon() -> Image.Image:
    # фон — скруглённый квадрат с градиентом
    radius = int(S * 0.225)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=radius, fill=255)

    bg = vertical_gradient((S, S), (36, 39, 50), (14, 15, 20)).convert("RGBA")

    # тёплое свечение за жемчужиной
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cx = cy = S // 2
    for r in range(int(S * 0.48), 0, -1):
        t = 1 - r / (S * 0.48)
        a = int(120 * (t ** 2.2))
        gd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(242, 163, 60, a))
    glow = glow.filter(ImageFilter.GaussianBlur(40))
    bg.alpha_composite(glow)

    # тонкое внешнее кольцо-орбита
    ring = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    R = int(S * 0.395)
    ring_w = int(S * 0.022)
    for i in range(360):
        a0 = i
        a1 = i + 1
        # градиент кольца: оранжевый → золотой → тёмно-янтарный
        t = (math.sin(math.radians(a0 * 2 - 90)) + 1) / 2
        col = lerp((242, 163, 60), (255, 214, 120), t)
        rd.arc([cx - R, cy - R, cx + R, cy + R], a0, a1, fill=col + (235,), width=ring_w)
    ring = ring.filter(ImageFilter.GaussianBlur(1.2))
    bg.alpha_composite(ring)

    # жемчужина
    PR = int(S * 0.335)
    pearl_stops = [
        (0.00, (255, 252, 242)),
        (0.16, (255, 243, 214)),
        (0.34, (250, 214, 140)),
        (0.55, (240, 176, 82)),
        (0.76, (214, 132, 44)),
        (0.92, (158, 84, 24)),
        (1.00, (110, 54, 16)),
    ]
    pearl = radial_gradient((S, S), (cx, cy), PR, pearl_stops, offset=(-PR * 0.30, -PR * 0.34))
    pmask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(pmask).ellipse([cx - PR, cy - PR, cx + PR, cy + PR], fill=255)
    pearl.putalpha(pmask)

    # лёгкая тень под жемчужиной
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse(
        [cx - PR * 0.96, cy - PR * 0.86, cx + PR * 0.96, cy + PR * 1.08], fill=(0, 0, 0, 150)
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(30))
    bg.alpha_composite(shadow)
    bg.alpha_composite(pearl)

    # блик на жемчужине
    hi = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)
    hx, hy = cx - PR * 0.36, cy - PR * 0.42
    hd.ellipse([hx - PR * 0.34, hy - PR * 0.19, hx + PR * 0.34, hy + PR * 0.19], fill=(255, 255, 255, 165))
    hi = hi.filter(ImageFilter.GaussianBlur(18))
    bg.alpha_composite(hi)
    # маленький резкий блик
    sp = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sp)
    sd.ellipse([hx - PR * 0.16, hy - PR * 0.09, hx + PR * 0.10, hy + PR * 0.05], fill=(255, 255, 255, 235))
    sp = sp.filter(ImageFilter.GaussianBlur(5))
    bg.alpha_composite(sp)

    # нижний отражённый свет
    refl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(refl).ellipse(
        [cx - PR * 0.55, cy + PR * 0.52, cx + PR * 0.55, cy + PR * 0.86], fill=(255, 236, 200, 70)
    )
    refl = refl.filter(ImageFilter.GaussianBlur(22))
    bg.alpha_composite(refl)

    # буква K
    font_path = Path(r"C:\Windows\Fonts\ariblk.ttf")
    if not font_path.exists():
        font_path = Path(r"C:\Windows\Fonts\arialbd.ttf")
    font = ImageFont.truetype(str(font_path), int(S * 0.56))
    letter = "K"
    bbox = font.getbbox(letter)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    # визуальный центр: чуть поднимаем K
    tx = cx - tw / 2 - bbox[0]
    ty = cy - th / 2 - bbox[1] - int(S * 0.012)

    # лёгкая тень буквы + сама буква с градиентом (светлый верх → более тёмный низ)
    k_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(k_mask).text((tx, ty), letter, font=font, fill=255)
    k_shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ks = ImageDraw.Draw(k_shadow)
    ks.bitmap((0, 0), k_mask, fill=(80, 38, 8, 170))
    k_shadow = k_shadow.filter(ImageFilter.GaussianBlur(10))
    bg.alpha_composite(Image.composite(k_shadow, Image.new("RGBA", (S, S), (0, 0, 0, 0)), k_mask.point(lambda v: 255 if v > 0 else 0)))

    k_grad = vertical_gradient((S, S), (38, 27, 18), (14, 12, 16)).convert("RGBA")
    k_layer = Image.composite(k_grad, Image.new("RGBA", (S, S), (0, 0, 0, 0)), k_mask)
    bg.alpha_composite(k_layer)

    # рамка скруглённого квадрата
    border = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border)
    bd.rounded_rectangle([3, 3, S - 4, S - 4], radius=radius, outline=(70, 76, 96, 255), width=8)
    bg.alpha_composite(border)

    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(bg, (0, 0), mask)
    return out


def main():
    icon = build_icon()
    icon.resize((512, 512), Image.LANCZOS).save(ASSETS / "logo.png")
    icon.resize((256, 256), Image.LANCZOS).save(ASSETS / "logo_256.png")
    icon.resize((96, 96), Image.LANCZOS).save(ASSETS / "logo_96.png")
    icon.resize((48, 48), Image.LANCZOS).save(ASSETS / "logo_48.png")
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon.save(ASSETS / "logo.ico", format="ICO", sizes=ico_sizes)
    print("logo written to", ASSETS)


if __name__ == "__main__":
    main()
