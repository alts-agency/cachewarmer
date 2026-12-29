"""Build CacheWarmer's icon files from assets/coffee-fill.svg (Phosphor's coffee, MIT: assets/LICENSE-phosphor.txt).

    python tools/build_assets.py            write assets/
    python tools/build_assets.py --check    exit 1 if any asset is out of date

It needs Pillow and, to build only, resvg-py (pip install resvg-py==0.5.0). Every size is drawn from the path itself,
never shrunk from a larger one. The PNGs are black: the tray gives them their colour. The .ico, for the login
shortcut on Windows, has it already.
"""
import io
import struct
import sys
from pathlib import Path

from PIL import Image

ASSETS = Path(__file__).resolve().parent.parent / "assets"
ACCENT = "#2E6B60"                                       # tray.pyw's; a test holds the two together
SIZES = (16, 20, 24, 28, 32, 40, 48, 56, 64, 96, 256)    # the window's at 100 to 200% scaling; 256 for any other
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)


def draw(size):
    """The path at this size, black on nothing."""
    import resvg_py
    data = resvg_py.svg_to_bytes(svg_string=(ASSETS / "coffee-fill.svg").read_text(encoding="utf-8"),
                                 width=size, height=size)
    alpha = Image.open(io.BytesIO(bytes(data))).convert("RGBA").getchannel("A")
    image = Image.new("RGBA", alpha.size, "black")
    image.putalpha(alpha)
    return image


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def _ico(images):
    """An ICO with a PNG per size, so that every size keeps its own drawing."""
    blobs = [_png(image) for image in images]
    offset = 6 + 16 * len(images)
    entries = b""
    for image, blob in zip(images, blobs):
        side = 0 if image.width >= 256 else image.width
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    return struct.pack("<HHH", 0, 1, len(images)) + entries + b"".join(blobs)


def coloured(image):
    result = Image.new("RGBA", image.size, ACCENT)
    result.putalpha(image.getchannel("A"))
    return result


def render():
    """name -> bytes: everything made from the SVG."""
    made = {f"coffee-{size}.png": _png(draw(size)) for size in SIZES}
    made["cachewarmer.ico"] = _ico([coloured(draw(size)) for size in ICO_SIZES])
    return made


def pixels(data):
    """What a PNG or ICO shows. Its bytes also depend on the zlib in this system's Pillow."""
    with Image.open(io.BytesIO(data)) as image:
        if image.format == "ICO":
            return [(size, image.ico.getimage(size).convert("RGBA").tobytes()) for size in sorted(image.ico.sizes())]
        return [(image.size, image.convert("RGBA").tobytes())]


def up_to_date(path, data):
    try:
        return pixels(path.read_bytes()) == pixels(data)
    except OSError:                                      # missing, or no picture
        return False


def main(argv):
    made = render()
    if "--check" in argv:
        stale = [name for name, data in made.items() if not up_to_date(ASSETS / name, data)]
        if stale:
            print("stale (run python tools/build_assets.py): " + ", ".join(stale))
            return 1
        print(f"{len(made)} assets are up to date")
        return 0
    for name, data in made.items():
        (ASSETS / name).write_bytes(data)
        print(f"wrote assets/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
