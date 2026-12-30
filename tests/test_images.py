"""The README's two pictures and the tool that draws them, tools/build_images.py. No window opens here: the tool's data is
drawn on a hidden root, and what a picture shows against the window is the tool's own `--check`."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import scratch   # noqa: E402,F401
import build_images  # noqa: E402
import cachewarmer  # noqa: E402
import test_owner  # noqa: E402
import tray  # noqa: E402

from PIL import Image, ImageColor  # noqa: E402

LONG = "photo-library-for-the-club"
FOLDERS = {"website", "shop", LONG, "newsletter", "notes"}
ALTS = {"sessions.png": "The CacheWarmer window: five sessions with their model, context, time idle, next ping and a switch for each",
        "costs.png": "The Costs view: five folders, what each spent and what warming saved, with the total at the foot"}

# the tool as it is started, but for its window: what it would show is not put on the screen
RUN = """
import json, sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
import build_images
from PIL import Image
seen = {"early": "cachewarmer" in sys.modules or "tray" in sys.modules}
def capture(drawn, ground):
    import cachewarmer
    seen.update(home=str(cachewarmer.HOME), there=cachewarmer.HOME.is_dir(), state=drawn.root.state())
    return Image.new("RGB", (4, 4))
build_images.capture, build_images.IMAGES = capture, Path(sys.argv[3])
seen["code"] = build_images.main([])
print(json.dumps(seen))
"""


def temporary(test):
    (ROOT / "tmp").mkdir(exist_ok=True)
    folder = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
    test.addCleanup(folder.cleanup)
    return Path(folder.name)


def cents(words):
    return round(float(words.replace("$", "").replace(",", "")) * 100)


class Drawn(unittest.TestCase):
    """The tool's data in the program's own window, on a hidden root."""

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"no display: {error}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        patch = mock.patch.object(cachewarmer, "HOME", temporary(self))
        patch.start()
        self.addCleanup(patch.stop)
        self.window = build_images.window(self.root, tray)

    def labels(self, *frames):
        found = list(frames or (self.window.top, self.window.list, self.window.foot))
        for widget in found:
            found += widget.winfo_children()
        return [widget for widget in found if isinstance(widget, tk.Label) and widget.cget("text")]

    def words(self, *frames):
        return [label.cget("text") for label in self.labels(*frames)]

    def rows(self):
        return [words for strip in self.window.list.winfo_children() if (words := self.words(strip))]

    def test_the_sessions(self):
        self.assertEqual(self.words(self.window.top), ["4 of 5 warm", f"9:00 am  {tray.CHEVRON}", "Pause all until", "Session",
                                                      "Model", "Context", "Idle", "Next ping", "Warm"])
        self.assertEqual(self.rows(), [
            ["newsletter", "Opus 5.6", "96k", "2 min", "busy", "working"],
            ["notes", "Opus 5.6", "43k", "21 h", "off, by you, 15 Dec"],
            [LONG, "Sonnet 5.6", "158k", "47 min", "3:28 pm"], ["shop", "Opus 5.6", "301k", "12 min", "4:03 pm"],
            ["website", "Opus 5.6", "215k", "38 min", "3:37 pm"]])
        names = [row[0] for row in self.rows()]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(self.words(self.window.foot), ["Yesterday: warming saved $14.20", "Costs"])

    def test_a_next_ping_is_55_minutes_after_the_last_use(self):
        pinged = [row for row in build_images.listing()["sessions"] if not row["reason"]]
        self.assertEqual(len(pinged), 3)
        for row in pinged:
            self.assertEqual(datetime.fromisoformat(row["next_ping"]) - build_images.NOW, timedelta(minutes=55 - row["idle_min"]))

    def test_the_costs_add_up_to_the_cent_and_to_what_the_sessions_say(self):
        said = self.words(self.window.foot)[0]
        build_images.turn(self.window)
        rows, foot = self.rows(), self.words(self.window.foot)
        foot = foot[foot.index("Total"):]
        named = [row for row in rows if len(row) == 6]       # a folder's first line; one of its other models has 4 words
        self.assertEqual((len(named), {row[0] for row in named}, {len(row) for row in rows}), (5, FOLDERS, {6, 4}))
        self.assertEqual(sum(cents(row[4] if len(row) == 6 else row[3]) for row in rows), cents(foot[3]))
        self.assertEqual(sum(cents(row[5]) for row in named), cents(foot[4]))
        self.assertEqual(said, f"Yesterday: warming saved {foot[4]}")
        self.assertEqual(self.words(self.window.top)[:2], [f"Warming saved {foot[4]}", f"Yesterday  {tray.CHEVRON}"])

    def test_no_name_is_of_ours(self):
        words = self.words()
        build_images.turn(self.window)
        words += self.words()
        self.assertEqual({row["project"] for row in build_images.listing()["sessions"]}, FOLDERS)
        self.assertNotRegex(" ".join(words), re.compile(rf"\b{test_owner.NAMED}\b|{build_images.MACHINE}|others", re.IGNORECASE))

    def test_it_is_twice_the_size_and_stays_hidden(self):
        self.assertEqual((self.window.scale, self.window.px(tray.WIDTH), self.root.state()), (2, 1200, "withdrawn"))

    @unittest.skipUnless(sys.platform == "win32", "the pictures have the letters of Windows")
    def test_no_word_is_cut(self):
        for view in ("sessions", "costs"):
            for label in self.labels():
                self.assertNotIn("\u2026", label.cget("text"))
                if width := (label.place_info() or {}).get("width"):
                    self.assertGreaterEqual(int(width), label.winfo_reqwidth(), (view, label.cget("text")))
            build_images.turn(self.window)


class Files(unittest.TestCase):
    def test_both_are_1200_wide_with_the_windows_ground_to_every_edge(self):
        ground, black = ImageColor.getrgb(tray.BG), 60
        for name in ALTS:
            with Image.open(ROOT / "help/images" / name) as image:
                shown = image.convert("RGB")
            wide, high = shown.size
            self.assertEqual(wide, 1200, name)
            for y in (*range(0, 20), *range(high - 8, high)):                # the head above its buttons, and the foot's end
                self.assertEqual({shown.getpixel((x, y)) for x in range(wide)}, {ground}, (name, y))
            for x in (0, wide - 1):
                dark = [y for y in range(high) if max(shown.getpixel((x, y))) < black]
                self.assertLessEqual(len(dark), 1, name)                     # the line above the total

    def test_the_readme_shows_them(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual({Path(link).name: alt for alt, link in re.findall(r"!\[([^\]]*)\]\((help/images/[^)]+)\)", text)}, ALTS)
        self.assertIn("(help/images/sessions.png)", text.split("\n## ")[0])


class Tool(unittest.TestCase):
    def run_main(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return build_images.main(list(argv)), out.getvalue()

    def test_check_finds_a_picture_that_is_another_or_gone(self):
        folder, made = temporary(self), {name: Image.new("RGB", (6, 4), colour) for name, colour in
                                         (("sessions.png", "red"), ("costs.png", "blue"))}
        with mock.patch.object(build_images, "IMAGES", folder / "images"), \
                mock.patch.object(build_images, "render", return_value=made):
            self.assertEqual(self.run_main()[0], 0)
            self.assertEqual(self.run_main("--check")[0], 0)
            made["sessions.png"].save(folder / "images/costs.png")
            self.assertEqual(self.run_main("--check"), (1, "stale (run python tools/build_images.py): costs.png\n"))
            (folder / "images/costs.png").unlink()
            self.assertEqual(self.run_main("--check")[0], 1)
            self.assertFalse((folder / "images/costs.png").exists())

    def test_where_it_cannot_capture_it_says_so_and_writes_nothing(self):
        folder, home = temporary(self) / "images", os.environ["CACHEWARMER_HOME"]
        with mock.patch.object(build_images, "IMAGES", folder), mock.patch.object(build_images.sys, "platform", "linux"):
            for argv in ((), ("--check",)):
                self.assertEqual(self.run_main(*argv), (2, "No pictures made: the window is captured on Windows only.\n"))
        self.assertFalse(folder.exists())
        self.assertEqual(os.environ["CACHEWARMER_HOME"], home)

    @unittest.skipUnless(sys.platform == "win32", "the tool imports the program on Windows only")
    def test_the_program_gets_a_home_of_the_tools_own_which_is_gone_after(self):
        folder = temporary(self)
        users, temp = folder / "users", folder / "temp"
        users.mkdir()
        temp.mkdir()
        done = subprocess.run([sys.executable, "-c", RUN, str(ROOT), str(ROOT / "tools"), str(folder / "images")], text=True,
                              capture_output=True, env={**os.environ, "CACHEWARMER_HOME": str(users), "TEMP": str(temp),
                                                        "TMP": str(temp), "TMPDIR": str(temp)})
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = json.loads(done.stdout.splitlines()[-1])
        home = Path(seen["home"])
        self.assertEqual((seen["early"], seen["there"], seen["state"], seen["code"]), (False, True, "withdrawn", 0))
        self.assertEqual(home.resolve().parent, temp.resolve())
        self.assertFalse(home.exists())
        self.assertEqual((list(temp.iterdir()), list(users.iterdir())), ([], []))


if __name__ == "__main__":
    unittest.main()
