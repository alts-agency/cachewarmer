import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from importlib import util
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import scratch   # noqa: E402,F401
import build_assets  # noqa: E402
import tray  # noqa: E402

from PIL import Image, ImageColor  # noqa: E402


class Coffee(unittest.TestCase):
    def test_every_size_comes_in_the_asked_colour(self):
        for size in (*build_assets.SIZES, 36):                     # 36: not rendered, made from the large one
            for colour in (tray.ACCENT, tray.ON_DARK):
                image = tray.coffee(size, colour)
                self.assertEqual((image.mode, image.size), ("RGBA", (size, size)))
                solid = {pixel[:3] for _, pixel in image.getcolors(size * size) if pixel[3] == 255}
                self.assertEqual(solid, {ImageColor.getrgb(colour)}, size)
                self.assertEqual(image.getpixel((0, 0))[3], 0)

    def test_the_steam_stays_three_sharp_lines_at_16_pixels(self):
        alpha = tray.coffee(16).getchannel("A")
        row = [alpha.getpixel((x, 2)) for x in range(16)]
        self.assertEqual([x for x in range(16) if row[x] > 230], [5, 7, 9])
        self.assertEqual([x for x in range(16) if row[x] < 25], [x for x in range(16) if x not in (5, 7, 9)])

    def test_windows_gets_the_size_it_will_load_where_the_ico_can_hold_it(self):
        for asked, given in ((32, 32), (48, 48), (64, 64), (40, 64), (56, 64), (0, 64)):
            windll = mock.Mock()
            windll.user32.GetSystemMetrics.return_value = asked
            with mock.patch.object(tray.ctypes, "windll", windll, create=True):
                self.assertEqual(tray.tray_size(), given, asked)
            windll.user32.GetSystemMetrics.assert_called_once_with(11)           # SM_CXICON

    def test_elsewhere_the_icon_is_given_large(self):
        with mock.patch.object(tray, "ctypes", mock.Mock(spec=[])):
            self.assertEqual(tray.tray_size(), 64)

    def test_the_shortcut_icon_holds_each_size_in_the_window_colour(self):
        self.assertEqual(build_assets.ACCENT, tray.ACCENT)
        with Image.open(ROOT / "assets/cachewarmer.ico") as ico:
            self.assertEqual(ico.info["sizes"], {(size, size) for size in build_assets.ICO_SIZES})
            for size in build_assets.ICO_SIZES:
                self.assertEqual(ico.ico.getimage((size, size)).convert("RGBA").tobytes(),
                                 tray.coffee(size, tray.ACCENT).tobytes(), size)

    def test_the_licence_travels_with_the_icon(self):
        self.assertIn("Copyright (c) 2023 Phosphor Icons", (ROOT / "assets/LICENSE-phosphor.txt").read_text("utf-8"))


@unittest.skipIf(util.find_spec("resvg_py") is None, "resvg-py is only needed to build the assets")
class Build(unittest.TestCase):
    def run_main(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            code = build_assets.main(list(argv))
        return code, out.getvalue()

    def test_the_committed_assets_are_up_to_date(self):
        self.assertEqual(self.run_main("--check")[0], 0, self.run_main("--check")[1])

    def test_a_changed_or_missing_asset_fails_the_check(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp, \
                mock.patch.object(build_assets, "ASSETS", Path(temp)):
            (Path(temp) / "coffee-fill.svg").write_bytes((ROOT / "assets/coffee-fill.svg").read_bytes())
            self.assertEqual(self.run_main()[0], 0)
            self.assertEqual(self.run_main("--check")[0], 0)
            Image.new("RGBA", (16, 16)).save(Path(temp) / "coffee-16.png")
            (Path(temp) / "cachewarmer.ico").unlink()
            code, said = self.run_main("--check")
            self.assertEqual(code, 1)
            self.assertIn("coffee-16.png, cachewarmer.ico", said)

    def test_the_same_pixels_packed_differently_are_up_to_date(self):    # zlib differs between systems
        (ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp, \
                mock.patch.object(build_assets, "ASSETS", Path(temp)):
            (Path(temp) / "coffee-fill.svg").write_bytes((ROOT / "assets/coffee-fill.svg").read_bytes())
            self.run_main()
            path = Path(temp) / "coffee-32.png"
            before = path.read_bytes()
            with Image.open(path) as image:
                image.load()
            image.save(path, "PNG", compress_level=0)
            self.assertNotEqual(path.read_bytes(), before)
            self.assertEqual(self.run_main("--check")[0], 0)


if __name__ == "__main__":
    unittest.main()
