"""Draw the README's two pictures, help/images/sessions.png and costs.png: the real window, with made sessions and costs.

    python tools/build_images.py            write help/images/
    python tools/build_images.py --check    exit 1 if a picture is not what the window shows now

It needs Windows, Pillow and a screen of 1200 pixels or more in width. The window stands on it for a moment, drawn at
twice its size; the picture is its inside, without the system's title bar. The program gets an empty home of its own, so
it reads and writes nothing of yours. `--check` compares pixels: Windows draws letters a little differently from one
computer to another, so check on the one that made the pictures. Exit 2: no picture can be made here.
"""
import contextlib
import ctypes
import io
import os
import sys
import tempfile
import tkinter as tk
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGES = ROOT / "help/images"
SCALE = 2
NOW = datetime(2026, 12, 16, 15, 20, tzinfo=timezone.utc)       # fixed: the same picture each time
YESTERDAY = (NOW - timedelta(days=1)).date().isoformat()
MACHINE = "laptop"                                               # not in the pictures, as there is no second one
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
# folder, saved, and what each model read, wrote and cost
COSTS = [("website", 4.72, [(OPUS, 31_400_000, 602_000, 13.21), (SONNET, 0, 226_000, 1.69)]),
         ("shop", 4.32, [(OPUS, 38_600_000, 583_000, 14.08)]),
         ("photo-library-for-the-club", 2.16, [(SONNET, 28_300_000, 412_000, 8.31), (OPUS, 3_700_000, 61_000, 1.44)]),
         ("newsletter", 2.22, [(OPUS, 14_900_000, 236_000, 5.52), (SONNET, 0, 127_000, 0.94)]),
         ("notes", 0.78, [(OPUS, 10_800_000, 58_000, 3.12)])]


class NoPicture(Exception):
    """Why this computer cannot make the pictures."""


# ---- what the window is told -----------------------------------------------------------------------------------

def session(folder, started, idle, context, model="claude-opus-5-6", reason=None):
    """A row of `list --json`, as a new install has it. `reason`: why it gets no ping; None: it gets the next one."""
    name = f"{folder}_UTC{started:%d%m%y%H%M}"
    changed = {"what": "set off", "by": "the user", "at": (NOW - timedelta(minutes=idle)).isoformat()}
    return {"sessionId": f"durable-{name}", "name": name, "project": folder, "idle_min": idle,
            "busy_min": idle if reason == "busy" else None, "warm": reason != "off", "cache": "1h",
            "changed": changed if reason == "off" else None,
            "next_ping": None if reason else (NOW + timedelta(minutes=55 - idle)).isoformat(), "reason": reason,
            "state": {"busy": "working", "off": "off"}.get(reason, "idle"), "clients": 1, "context": context, "model": model}


def listing():
    today = lambda hour, minute: NOW.replace(hour=hour, minute=minute)
    return {"lead_tools": False, "paused_until": None, "unchecked_min": 0, "cache_long": True, "context_sizes": None,
            "saved": {"date": YESTERDAY, "machine": MACHINE, "usd": round(sum(saved for _, saved, _ in COSTS), 2)},
            "sessions": [
                session("shop", today(8, 30), 12, 301_400),
                session("website", today(9, 5), 38, 214_800),
                session("newsletter", today(13, 40), 2, 96_300, reason="busy"),
                session("photo-library-for-the-club", today(10, 15), 47, 158_200, "claude-sonnet-5-6"),
                session("notes", NOW - timedelta(days=1, hours=3), 1290, 42_700, reason="off")]}


def costs():
    rows = [{"name": name, "spent": round(sum(one[3] for one in models), 2), "saved": saved,
             "models": [dict(zip(("model", "read", "written", "spent"), one)) for one in models]} for name, saved, models in COSTS]
    return {"machine": MACHINE, "at": NOW.isoformat(), "days": [{"date": YESTERDAY, "rows": rows},
                                                                {"date": NOW.date().isoformat(), "rows": []}]}


class AtOnce:
    """The model's worker, without a thread: the answer is there when the call returns."""

    def submit(self, function, *args):
        future = Future()
        future.set_result(function(*args))
        return future

    def shutdown(self, **_):
        pass


# ---- the window ------------------------------------------------------------------------------------------------

def window(root, tray):
    """The program's own window on this root, at twice its size, showing the sessions."""
    root.tk.call("tk", "scaling", 96 * SCALE / 72)               # the letters are measured by it, or a last one is cut
    root.winfo_fpixels = lambda distance: 96.0 * SCALE           # it does not reach 2 exactly: the window is told so
    model = tray.Model({MACHINE: lambda call: costs() if call == "costs" else listing()}, now=lambda: NOW, pool=AtOnce)
    drawn = tray.Window(root, model)
    model.refresh()
    model.drain()
    drawn.render()
    return drawn


def turn(drawn):
    """A click on `Costs`, and its answer."""
    drawn.turn()
    drawn.model.drain()
    drawn.render()


def capture(drawn, ground):
    """What the window shows on the screen, as an image; `ground`: the colour of its head and foot."""
    from PIL import ImageColor, ImageGrab
    root = drawn.root
    root.update_idletasks()
    width, height = drawn.px(600), sum(part.winfo_reqheight() for part in (drawn.top, drawn.list, drawn.foot))
    left, top, right, bottom = drawn.work_area()
    if width > right - left or height > bottom - top:
        raise NoPicture(f"the screen has no room for a window of {width} x {height} pixels")
    root.geometry(f"{width}x{height}+{left}+{top}")
    root.deiconify()
    root.lift()
    root.update()
    try:
        image = ImageGrab.grab(window=root.winfo_id()).convert("RGB")
    except OSError as error:
        raise NoPicture(f"Windows gave no picture of the window ({error})") from error
    corners = {image.getpixel((x, y)) for x in (0, image.width - 1) for y in (0, image.height - 1)}
    if image.size != (width, height) or corners != {ImageColor.getrgb(ground)}:
        raise NoPicture("Windows gave a wrong picture of the window, as it does while the screen is locked")
    return image


def render():
    """name -> image: both pictures."""
    if sys.platform != "win32":
        raise NoPicture("the window is captured on Windows only")
    import tray
    with contextlib.suppress(AttributeError, OSError):
        ctypes.windll.shcore.SetProcessDpiAwareness(1)           # else Windows enlarges what is drawn
    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise NoPicture(f"there is no screen ({error})") from error
    try:
        root.withdraw()
        root.overrideredirect(True)                              # no title bar: the system draws that at the screen's scale
        root.attributes("-disabled", True)                       # a mouse that rests on it changes no colour
        drawn = window(root, tray)
        made = {"sessions.png": capture(drawn, tray.BG)}
        turn(drawn)
        made["costs.png"] = capture(drawn, tray.BG)
        return made
    finally:
        root.destroy()


# ---- the files -------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def own_home():
    """An empty CACHEWARMER_HOME while the tool runs. The program reads it when it is imported: import it in here only."""
    before = os.environ.get("CACHEWARMER_HOME")
    with tempfile.TemporaryDirectory(prefix="cachewarmer-images-") as home:
        os.environ["CACHEWARMER_HOME"] = home
        try:
            yield
        finally:
            del os.environ["CACHEWARMER_HOME"]
            if before is not None:
                os.environ["CACHEWARMER_HOME"] = before


def up_to_date(path, image):
    from PIL import Image
    try:
        with Image.open(path) as there:
            return there.size == image.size and there.convert("RGB").tobytes() == image.tobytes()
    except OSError:                                              # missing, or no picture
        return False


def main(argv):
    try:
        with own_home():
            made = render()
    except NoPicture as why:
        print(f"No pictures made: {why}.", file=sys.stderr)
        return 2
    if "--check" in argv:
        stale = [name for name, image in made.items() if not up_to_date(IMAGES / name, image)]
        if stale:
            print("stale (run python tools/build_images.py): " + ", ".join(stale))
            return 1
        print(f"{len(made)} pictures are up to date")
        return 0
    IMAGES.mkdir(parents=True, exist_ok=True)
    for name, image in made.items():
        packed = io.BytesIO()
        image.save(packed, "PNG", optimize=True)
        (IMAGES / name).write_bytes(packed.getvalue())
        print(f"wrote help/images/{name}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main(sys.argv[1:]))
