"""Draws the VoiceFlow app icon in every size the Mac and Windows builds need.

    python desktop_app/assets/make_icons.py
Creates icon.png, icon.ico and icon.iconset/ (turned into icon.icns with `iconutil` on a Mac).
"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent


def draw(size: int) -> Image.Image:
    s = size / 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = 100 * s  # macOS icons sit inside a margin
    d.rounded_rectangle((pad, pad, size - pad, size - pad), radius=185 * s, fill=(28, 25, 23, 255))
    bars = [(300, 230), (420, 420), (540, 560), (660, 330)]  # x, height
    for x, h in bars:
        w = 72 * s
        cx, cy = x * s + 30 * s, size / 2
        d.rounded_rectangle((cx - w / 2, cy - h * s / 2, cx + w / 2, cy + h * s / 2), radius=w / 2, fill=(250, 250, 249, 255))
    return img


def main() -> None:
    big = draw(1024)
    big.save(HERE / "icon.png")
    big.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    iconset = HERE / "icon.iconset"
    iconset.mkdir(exist_ok=True)
    for n in (16, 32, 128, 256, 512):
        draw(n).save(iconset / f"icon_{n}x{n}.png")
        draw(n * 2).save(iconset / f"icon_{n}x{n}@2x.png")
    print("icons written to", HERE)


if __name__ == "__main__":
    main()
