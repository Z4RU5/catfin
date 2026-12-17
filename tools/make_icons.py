"""Catfin's mark: a black cat looking over the edge, its eyes two play signs. Drawn here once, written everywhere:

  python tools/make_icons.py   -> web/icons/icon.svg, icon-192.png, icon-512.png (rounded square, transparent corners),
                                  icon-maskable.png (full-bleed, the mark inside the safe circle), tools/icon-preview.png,
                                  and the Android app's icon layers (android/app/src/main/res/drawable/ic_*.xml)
Needs Chrome (it renders the SVG) and Pillow.
"""
import os
import pathlib
import subprocess
import tempfile

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
ICONS = os.path.join(APP, "web", "icons")
RES = os.path.join(APP, "android", "app", "src", "main", "res", "drawable")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
BIG = 1024
BLACK, LIGHT = "#121011", "#fff4ee"
GLOW = ("#ff6f68", "#e5484d", "#7d1823")  # from a light above the cat, down into the dark
GLOW_AT, GLOW_R, GLOW_MID = 0.16, 0.98, 0.42

# on a 512 square; the body runs on below it, so that any cut of the icon ends in cat
CAT = ("M64 900 L64 372 C64 290 76 214 98 146 C105 118 130 110 152 128 C184 152 206 174 220 192 C226 199 234 202 244 202 "
       "L268 202 C278 202 286 199 292 192 C306 174 328 152 360 128 C382 110 407 118 414 146 C436 214 448 290 448 372 L448 900 Z")
EYES = "M154 299 L154 377 L216 338 Z M298 299 L298 377 L360 338 Z"
EYE_EDGE = 25  # (a thick round line around them: the soft corners)
HOLES = "M144 282 L144 394 L232 338 Z M288 282 L288 394 L376 338 Z"  # the eyes cut out, for the one-colour versions


def svg(rx=116, scale=1.0):
    move = f' transform="translate(256 256) scale({scale}) translate(-256 -256)"' if scale != 1 else ""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <radialGradient id="glow" cx="0.5" cy="{GLOW_AT}" r="{GLOW_R}"><stop offset="0" stop-color="{GLOW[0]}"/><stop offset="{GLOW_MID}" stop-color="{GLOW[1]}"/><stop offset="1" stop-color="{GLOW[2]}"/></radialGradient>
  <clipPath id="tile"><rect width="512" height="512" rx="{rx}"/></clipPath>
  <g clip-path="url(#tile)">
    <rect width="512" height="512" fill="url(#glow)"/>
    <g{move}>
      <path fill="{BLACK}" d="{CAT}"/>
      <path fill="{LIGHT}" stroke="{LIGHT}" stroke-width="{EYE_EDGE}" stroke-linejoin="round" d="{EYES}"/>
    </g>
  </g>
</svg>
"""


def render(markup):
    html = "<html><body style='margin:0;background:transparent'>" + markup.replace("<svg ", f'<svg width="{BIG}" height="{BIG}" ', 1) + "</body></html>"
    with tempfile.TemporaryDirectory() as tmp:
        page, shot = os.path.join(tmp, "icon.html"), os.path.join(tmp, "shot.png")
        write(page, html)
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={BIG},{BIG}",
                        "--default-background-color=00000000", f"--screenshot={shot}", pathlib.Path(page).as_uri()],
                       check=True, capture_output=True, timeout=60)
        return Image.open(shot).convert("RGBA").crop((0, 0, BIG, BIG))


def layer(paths):
    """An adaptive icon layer: 108 units, of which a launcher shows the middle 72 (our 512 square)."""
    return f"""<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">
    <group android:translateX="18" android:translateY="18" android:scaleX="0.140625" android:scaleY="0.140625">
{paths}
    </group>
</vector>
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


if __name__ == "__main__":
    write(os.path.join(ICONS, "icon.svg"), svg())
    tile, full = render(svg()), render(svg(rx=0, scale=0.84))
    for size in (192, 512):
        tile.resize((size, size), Image.LANCZOS).save(os.path.join(ICONS, f"icon-{size}.png"), optimize=True)
    full.resize((512, 512), Image.LANCZOS).save(os.path.join(ICONS, "icon-maskable.png"), optimize=True)

    body = f'        <path android:fillColor="{BLACK}" android:pathData="{CAT}"/>'
    eyes = f'        <path android:fillColor="{LIGHT}" android:strokeColor="{LIGHT}" android:strokeWidth="{EYE_EDGE}" android:strokeLineJoin="round" android:pathData="{EYES}"/>'
    one = f'        <path android:fillColor="#ffffff" android:fillType="evenOdd" android:pathData="{CAT} {HOLES}"/>'
    write(os.path.join(RES, "ic_mark.xml"), layer(body + "\n" + eyes))
    write(os.path.join(RES, "ic_mark_mono.xml"), layer(one))  # Android's themed icons
    # (a layer is 108 wide, the tile its middle 72)
    write(os.path.join(RES, "ic_ground.xml"), f"""<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">
    <gradient android:type="radial" android:centerX="0.5" android:centerY="{(18 + 72 * GLOW_AT) / 108:.3f}" android:gradientRadius="{100 * 72 * GLOW_R / 108:.0f}%"
        android:startColor="{GLOW[0]}" android:centerColor="{GLOW[1]}" android:endColor="{GLOW[2]}" />
</shape>
""")
    short = one.replace("M64 900", "M64 470").replace("L448 900", "L448 470")
    write(os.path.join(RES, "ic_notify.xml"), f"""<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="24dp" android:height="24dp" android:viewportWidth="512" android:viewportHeight="512">
{short}
</vector>
""")

    # a look: the tile, the launcher's circle, and small
    prev = Image.new("RGBA", (1180, 560), (17, 18, 20, 255))
    prev.alpha_composite(tile.resize((512, 512), Image.LANCZOS), (24, 24))
    m, circle = full.resize((512, 512), Image.LANCZOS), Image.new("L", (512, 512), 0)
    ImageDraw.Draw(circle).ellipse((0, 0, 511, 511), fill=255)
    m.putalpha(circle)
    prev.alpha_composite(m, (560, 24))
    for i, s in enumerate((96, 48, 32)):
        prev.alpha_composite(tile.resize((s, s), Image.LANCZOS), (1090 - s // 2, 60 + i * 150))
    prev.save(os.path.join(HERE, "icon-preview.png"), optimize=True)
    print("icons written")
