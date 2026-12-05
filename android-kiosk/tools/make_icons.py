"""Build the Zirp Kiosk launcher icon and logos from the Zirp mark.

Run from the repository root:  python android-kiosk/tools/make_icons.py

The source is app/assets/zirp-logo.png (the Zirp mark on white). This script
does not redraw the mark: it lifts it off its white canvas, turns it white and
sets it on a Zirp-navy tile with an amber receipt coming out of a slot, the
kiosk's part of the brand. Outputs:

- app/src/main/res/mipmap-*/ic_launcher.png and ic_launcher_round.png (Android 7.x)
- app/src/main/res/mipmap-*/ic_launcher_foreground.png + mipmap-anydpi-v26/*.xml (adaptive, Android 8+)
- app/src/main/res/drawable-nodpi/zirp_mark_white.png (header and start screen)
- android-kiosk/branding/zirp-kiosk-icon.png and zirp-kiosk-logo.png (docs, stickers)
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "app" / "assets" / "zirp-logo.png"
RES = ROOT / "android-kiosk" / "app" / "src" / "main" / "res"
BRANDING = ROOT / "android-kiosk" / "branding"

NAVY_TOP = (22, 48, 107)
NAVY_BOTTOM = (9, 27, 63)
AMBER = (242, 169, 0)
WHITE = (255, 255, 255)

DENSITIES = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}


def mark_alpha() -> Image.Image:
    """The Zirp mark as an alpha mask, tightly cropped."""
    rgb = Image.open(SOURCE).convert("RGB")
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, (255, 255, 255))).convert("L")
    alpha = diff.point(lambda v: 0 if v < 12 else min(255, v * 3))
    return alpha.crop(alpha.getbbox())


def colored(mask: Image.Image, color) -> Image.Image:
    layer = Image.new("RGBA", mask.size, color + (255,))
    layer.putalpha(mask)
    return layer


def gradient(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size))
    draw = ImageDraw.Draw(img)
    for y in range(size):
        t = y / (size - 1)
        draw.line([(0, y), (size, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(NAVY_TOP, NAVY_BOTTOM)))
    return img.convert("RGBA")


def receipt(draw: ImageDraw.ImageDraw, cx: float, top: float, width: float, height: float, scale: float):
    """A slot and an amber receipt with a torn edge, coming out of it."""
    slot_w = width * 1.45
    draw.rounded_rectangle([cx - slot_w / 2, top - 10 * scale, cx + slot_w / 2, top + 6 * scale],
                           radius=8 * scale, fill=WHITE + (235,))
    left, right, bottom = cx - width / 2, cx + width / 2, top + height
    teeth = 6
    step = width / teeth
    points = [(left, top), (right, top), (right, bottom)]
    for i in range(teeth):
        x = right - (i + 0.5) * step
        points += [(x, bottom - 12 * scale), (right - (i + 1) * step, bottom)]
    draw.polygon(points, fill=AMBER + (255,))
    for row in range(3):        # printed lines
        y = top + (22 + row * 22) * scale
        w = width * (0.62 if row != 1 else 0.42)
        draw.rounded_rectangle([cx - w / 2, y, cx + w / 2, y + 8 * scale], radius=4 * scale, fill=(120, 80, 0, 150))


def foreground(size: int, safe: float) -> Image.Image:
    """Mark and receipt on transparency, inside a centred square of side [safe] * size."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    box = size * safe
    mask = mark_alpha()
    mark_w = box * 0.70
    mark_h = mark_w * mask.height / mask.width
    mark = colored(mask, WHITE).resize((int(mark_w), int(mark_h)), Image.LANCZOS)
    content = mark_h + box * 0.09 + box * 0.25        # mark, gap, receipt: centred as one group
    top = (size - content) / 2 + box * 0.02
    layer.alpha_composite(mark, (int((size - mark_w) / 2), int(top)))
    scale = size / 1024
    receipt(ImageDraw.Draw(layer), size / 2, top + mark_h + box * 0.09, box * 0.32, box * 0.25, scale * safe / 0.66)
    return layer


def tile(size: int, round_icon: bool = False) -> Image.Image:
    """The legacy (pre-adaptive) icon: a navy rounded tile or circle with the foreground."""
    big = 1024
    shape = Image.new("L", (big, big), 0)
    pad = big * 0.04
    if round_icon:
        ImageDraw.Draw(shape).ellipse([pad, pad, big - pad, big - pad], fill=255)
    else:
        ImageDraw.Draw(shape).rounded_rectangle([pad, pad, big - pad, big - pad], radius=big * 0.22, fill=255)
    art = gradient(big)
    art.alpha_composite(foreground(big, 0.80 if not round_icon else 0.68))
    art.putalpha(shape)
    shadow = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    shadow.putalpha(shape.filter(ImageFilter.GaussianBlur(big * 0.015)).point(lambda v: v * 0.35))
    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out.alpha_composite(shadow, (0, int(big * 0.01)))
    out.alpha_composite(art)
    return out.resize((size, size), Image.LANCZOS)


def save(img: Image.Image, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)
    print(f"{path.relative_to(ROOT)}  {img.size[0]}x{img.size[1]}")


def main():
    for name, factor in DENSITIES.items():
        save(tile(int(48 * factor)), RES / f"mipmap-{name}" / "ic_launcher.png")
        save(tile(int(48 * factor), round_icon=True), RES / f"mipmap-{name}" / "ic_launcher_round.png")
        # Adaptive layer: 108 dp, the launcher masks it; keep the art inside the 66 dp safe zone.
        save(foreground(int(108 * factor), 0.60), RES / f"mipmap-{name}" / "ic_launcher_foreground.png")
    adaptive = RES / "mipmap-anydpi-v26"
    adaptive.mkdir(parents=True, exist_ok=True)
    for name in ("ic_launcher", "ic_launcher_round"):
        (adaptive / f"{name}.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '    <background android:drawable="@drawable/ic_launcher_background" />\n'
            '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
            '    <monochrome android:drawable="@mipmap/ic_launcher_foreground" />\n'
            '</adaptive-icon>\n', encoding="utf-8")

    mask = mark_alpha()
    white = colored(mask, WHITE)
    white.thumbnail((512, 512), Image.LANCZOS)
    save(white, RES / "drawable-nodpi" / "zirp_mark_white.png")

    save(tile(512), BRANDING / "zirp-kiosk-icon.png")
    # Wordmark for documents: icon + "Zirp Kiosk".
    logo = Image.new("RGBA", (1400, 400), (0, 0, 0, 0))
    logo.alpha_composite(tile(360), (20, 20))
    draw = ImageDraw.Draw(logo)
    fonts = Path("C:/Windows/Fonts")
    bold = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 170) if (fonts / "segoeuib.ttf").exists() else ImageFont.load_default()
    light = ImageFont.truetype(str(fonts / "segoeuil.ttf"), 170) if (fonts / "segoeuil.ttf").exists() else ImageFont.load_default()
    draw.text((420, 92), "Zirp", font=bold, fill=NAVY_BOTTOM + (255,))
    zirp_w = draw.textlength("Zirp ", font=bold)
    draw.text((420 + zirp_w, 92), "Kiosk", font=light, fill=(176, 118, 0, 255))
    save(logo.crop(logo.getbbox()), BRANDING / "zirp-kiosk-logo.png")


if __name__ == "__main__":
    main()
