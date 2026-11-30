"""Render icon.svg into the app's PNG icons with headless Chrome, then downscale with Pillow.

  python make-icons.py            -> icon-192.png, icon-512.png (rounded square, transparent corners)
                                     icon-maskable.png (full-bleed background, mark shrunk into the 80% safe zone)
                                     icon-preview.png (the three side by side, for a look)
"""
import os, re, subprocess, tempfile
from PIL import Image

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "icons")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
SVG = open(os.path.join(HERE, "icon.svg"), encoding="utf-8").read()
BIG = 1024


def render(svg, out):
    html = f"<html><body style='margin:0;background:transparent'>{svg.replace('<svg ', f'<svg width=\"{BIG}\" height=\"{BIG}\" ', 1)}</body></html>"
    with tempfile.TemporaryDirectory() as tmp:
        page = os.path.join(tmp, "icon.html")
        open(page, "w", encoding="utf-8").write(html)
        shot = os.path.join(tmp, "shot.png")
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={BIG},{BIG}",
                        "--default-background-color=00000000", f"--screenshot={shot}", "file:///" + page.replace("\\", "/")],
                       check=True, capture_output=True, timeout=60)
        img = Image.open(shot).convert("RGBA").crop((0, 0, BIG, BIG))
    img.save(out)
    return img


def maskable(svg):
    # full-bleed square background, and the mark scaled to 82% around the centre (inside the 80%-diameter safe circle)
    svg = svg.replace('rx="116" fill="url(#bg)"', 'fill="url(#bg)"').replace('rx="116" fill="url(#glow)"', 'fill="url(#glow)"')
    return svg.replace('<g id="mark" ', '<g id="mark" transform="translate(256 262) scale(0.78) translate(-256 -256)" ', 1)


if __name__ == "__main__":
    tmp = os.path.join(HERE, "_icon_big.png")
    any_big = render(SVG, tmp)
    mask_big = render(maskable(SVG), tmp)
    os.remove(tmp)
    for size in (192, 512):
        any_big.resize((size, size), Image.LANCZOS).save(os.path.join(HERE, f"icon-{size}.png"), optimize=True)
    mask_big.resize((512, 512), Image.LANCZOS).save(os.path.join(HERE, "icon-maskable.png"), optimize=True)
    # preview: any, maskable cropped to a circle (how Android shows it), and small sizes
    prev = Image.new("RGBA", (1180, 560), (17, 18, 20, 255))
    prev.alpha_composite(any_big.resize((512, 512), Image.LANCZOS), (24, 24))
    m = mask_big.resize((512, 512), Image.LANCZOS)
    circle = Image.new("L", (512, 512), 0)
    from PIL import ImageDraw
    ImageDraw.Draw(circle).ellipse((0, 0, 511, 511), fill=255)
    m.putalpha(circle)
    prev.alpha_composite(m, (560, 24))
    for i, s in enumerate((96, 48, 32)):
        prev.alpha_composite(any_big.resize((s, s), Image.LANCZOS), (1090 - s // 2, 60 + i * 150))
    prev.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon-preview.png"))
    print("icons written")
