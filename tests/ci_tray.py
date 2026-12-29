"""CI only: a click on the installed icon, which must open its window, and a picture of the screen with it.
Step f of ci_install.py starts it with the installed Python, which has pystray and Pillow, with the path for the
picture and with the ids of the icon's processes:

    ~/.cachewarmer/venv/Scripts/python.exe tests/ci_tray.py <picture.png> <process id> ...        on Windows
    ~/.cachewarmer/venv/bin/python tests/ci_tray.py <picture.png> <process id>                    on Linux, with an X screen; on a Mac

The click is the message that Windows sends the icon's window when someone clicks the icon. It goes to windows of these
processes and to no other, waits for the window to open and says what it found. It cannot see whether the icon is drawn.
On Linux it is the press of the left button, sent to the window that pystray makes for the icon on an X screen, also where no
panel takes it. An X window does not say whose process it is, so there the icon's is told by its class.
On a Mac a click on the icon only opens its menu: so System Events, asked by osascript, clicks the icon and chooses the entry
`Open CacheWarmer`, in the process with the given id and in no other.
Once the window had time to fill, the whole screen is saved as the picture, also one that is then refused because the part
under the window is a single colour. Without the permission for the screen a Mac gives a picture too, of the desktop alone: so
there the screen is also grabbed before the click, and the part under the window must have changed since.
As that message is no real click, Windows does not let the icon's process come to the front, and the runner's console may lie
over the window. So on Windows the opened window is put above all others, without the focus, and a picture on which another
window still covers its middle or a corner is refused with the class and the title of that one.
"""
import functools
import os
import re
import subprocess
import sys
import time
from pathlib import Path

missing = [f"{name}=true" for name in ("CI", "GITHUB_ACTIONS") if os.environ.get(name) != "true"]
if missing:
    sys.exit("ci_tray.py clicks the installed icon and takes a picture of the screen, so it runs only on a GitHub runner; "
             f"missing here: {' and '.join(missing)}.")
# the class of pystray's two windows on Windows, of which the one that is no icon ignores a click; on Linux of its one, no number
ICON = re.compile(r"CacheWarmer\d*SystemTrayIcon")
TITLE = "CacheWarmer"
ENTRY = "Open CacheWarmer"      # of the icon's menu, which a Mac's click only opens
# What osascript is asked, always the process with this id: by its name it could be another Python. A line for each menu that
# hangs from a menu bar: the numbers of the bar and of the item in it, and its entries, with a tab between.
MENUS = """tell application "System Events"
    tell first process whose unix id is {number}
        set foundLines to {{}}
        repeat with barNumber from 1 to (count of menu bars)
            repeat with itemNumber from 1 to (count of menu bar items of menu bar barNumber)
                set entryNames to {{}}
                if (exists menu 1 of menu bar item itemNumber of menu bar barNumber) then
                    set entryNames to name of every menu item of menu 1 of menu bar item itemNumber of menu bar barNumber
                end if
                set AppleScript's text item delimiters to tab
                set end of foundLines to (barNumber as text) & tab & (itemNumber as text) & tab & (entryNames as text)
            end repeat
        end repeat
        set AppleScript's text item delimiters to linefeed
        return foundLines as text
    end tell
end tell"""
# The process comes first, in brackets: named after {what}, AppleScript asks the menu bar item, not the process, for its unix id.
CLICK = 'tell application "System Events" to tell (first process whose unix id is {number}) to click {what}'
ANSWERED_WITHIN = 30            # seconds for each osascript: the click that opens the menu may come back only after some
OPENED_WITHIN = 30              # seconds after the click
# What is cut off a Mac's window before it is judged, in points and generously: the title bar, and at the other edges the round
# corners, which show what is behind. With them an empty window too would have more than one colour.
TITLE_BAR, EDGE = 40, 10
FILLED_WITHIN = 10              # seconds in which the opened window has asked for its list anew and shown it
CORNER = 16                     # pixels from a corner of the window's inside to the point asked there: Windows 11 rounds them


@functools.cache
def x_display():
    """The connection to the X screen that DISPLAY names."""
    from Xlib import display, error
    try:
        return display.Display()
    except (error.DisplayError, OSError) as problem:
        sys.exit(f"ci_tray.py found no X screen: {problem}")


def x_windows():
    """As `windows`, but all on the screen, whichever process they are of."""
    from Xlib import X, error
    found = []
    for window in x_display().screen().root.query_tree().children:
        try:
            kind, title = (window.get_wm_class() or ("",))[0], window.get_wm_name() or ""
            found.append((window, kind, title, window.get_attributes().map_state == X.IsViewable))
        except error.XError:            # it closed meanwhile
            continue
    return found


def mac_windows(processes):
    """As `windows`, with the layer as the class: 0 is that of ordinary windows, the icon and its menu have others. A title
    comes only with the permission for the screen, so there is none."""
    import Quartz
    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or ()
    return [(window["kCGWindowNumber"], window["kCGWindowLayer"], None, bool(window.get("kCGWindowIsOnscreen")))
            for window in listed if window["kCGWindowOwnerPID"] in processes]


def kind_and_title(user32, window):
    import ctypes
    kind, title = ctypes.create_unicode_buffer(257), ctypes.create_unicode_buffer(257)
    user32.GetClassNameW(window, kind, 257)
    user32.GetWindowTextW(window, title, 257)
    return kind.value, title.value


def windows(processes):
    """The top-level windows of these processes: [(handle, class, title, visible)]."""
    if sys.platform == "linux":
        return x_windows()
    if sys.platform == "darwin":
        return mac_windows(processes)
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.WinDLL("user32"), []

    def look(handle, _):
        window, process = wintypes.HWND(handle), wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(process))
        if process.value in processes:
            found.append((handle, *kind_and_title(user32, window), bool(user32.IsWindowVisible(window))))
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look), 0)
    return found


def x_click(window):
    """With an empty event mask the press goes to the program that made the window, which did not ask for any."""
    from Xlib import X, error
    from Xlib.protocol import event
    refused, display = error.CatchError(), x_display()
    window.send_event(event.ButtonPress(time=X.CurrentTime, root=display.screen().root, window=window, child=X.NONE, root_x=0,
                                        root_y=0, event_x=0, event_y=0, state=0, detail=1, same_screen=1),
                      event_mask=X.NoEventMask, onerror=refused)
    display.sync()
    return not refused.get_error()


def osascript(script, doing):
    """What it answers. `doing`: what it was asked, for the sentence when it does not."""
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", script], stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=ANSWERED_WITHIN)
    except subprocess.TimeoutExpired:
        sys.exit(f"osascript hangs: asked to {doing}, it gave no answer within {ANSWERED_WITHIN} seconds.")
    if done.returncode:
        sys.exit(f"osascript was asked to {doing} and ended with exit {done.returncode}: {' '.join(done.stderr.split())}")
    return done.stdout


def mac_menus(number):
    """{(number of the menu bar, of the item in it): the entries of its menu} of this process, which is also shown."""
    found = {}
    for line in osascript(MENUS.format(number=number), f"list the menus of the process {number}").splitlines():
        if line:
            menu_bar, item, *entries = line.split("\t")
            found[int(menu_bar), int(item)] = [entry for entry in entries if entry]
            print(f"menu bar {menu_bar}, item {item}: {', '.join(entries) or 'no menu'}", flush=True)
    return found


def mac_click(number):
    """Clicks the icon of this process and chooses ENTRY in the menu that it opens. The icon is not always in the same menu
    bar, because Tk makes one too; and its menu may be listed only once it is open."""
    menus = mac_menus(number)
    places = [place for place, entries in menus.items() if ENTRY in entries]
    for menu_bar, item in places[:1] or [place for place, entries in menus.items() if not entries]:
        icon = f"menu bar item {item} of menu bar {menu_bar}"
        osascript(CLICK.format(what=icon, number=number), f"click {icon}")
        if places or ENTRY in mac_menus(number).get((menu_bar, item), ()):
            osascript(CLICK.format(what=f'menu item "{ENTRY}" of menu 1 of {icon}', number=number), f"choose {ENTRY}")
            return True
    sys.exit(f"The process {number} has no menu with the entry {ENTRY} in a menu bar.")


def click(handle):
    """Whether the system took the message."""
    if sys.platform == "linux":
        return x_click(handle)
    if sys.platform == "darwin":
        return mac_click(handle)
    from pystray._util import win32
    return bool(win32.PostMessage(handle, win32.WM_NOTIFY, 0, win32.WM_LBUTTONUP))


def opened(processes):
    """The handle of the open window; None: it is not open."""
    if sys.platform == "darwin":
        return next((handle for handle, layer, _, visible in windows(processes) if visible and layer == 0), None)
    return next((handle for handle, kind, title, visible in windows(processes) if visible and title == TITLE and not ICON.fullmatch(kind)),
                None)


def put_on_top(handle):
    """Above all other windows, without the focus. Whether Windows took the request."""
    import ctypes
    from ctypes import wintypes
    topmost = wintypes.HWND(-1)
    # SWP_ASYNCWINDOWPOS | SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE: without the first it hangs when the window does not answer
    return bool(ctypes.WinDLL("user32").SetWindowPos(wintypes.HWND(handle), topmost, 0, 0, 0, 0, 0x4013))


def on_top(x, y):
    """The top-level window that lies on top at this point of the screen: (handle, class, title); None: there is none."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    user32.GetAncestor.argtypes, user32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    handle = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(x, y)), 2)          # GA_ROOT
    return (handle, *kind_and_title(user32, wintypes.HWND(handle))) if handle else None


def covering(handle, place):
    """The class and the title of another window that lies over this one's inside, in the middle or near a corner; None: none
    does. Asked on Windows alone."""
    if sys.platform != "win32":
        return None
    left, top, right, bottom = place
    points = [((left + right) // 2, (top + bottom) // 2),
              *((x, y) for x in (left + CORNER, right - 1 - CORNER) for y in (top + CORNER, bottom - 1 - CORNER))]
    return next((found[1:] for x, y in points if (found := on_top(x, y)) and found[0] != handle), None)


def count_in_pixels():
    """Else Windows gives this process the places of a screen at 100 %, and the picture has the real pixels. X has no other,
    and a Mac always counts in points: see `in_pixels`."""
    if sys.platform != "win32":
        return
    import ctypes
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(1)


def x_area(window):
    corner, size = x_display().screen().root.translate_coords(window, 0, 0), window.get_geometry()
    return corner.x, corner.y, corner.x + size.width, corner.y + size.height


def mac_area(number):
    """In points, from the left upper corner of the main screen, which is the one that is grabbed."""
    import Quartz
    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or ()
    whole = next(window["kCGWindowBounds"] for window in listed if window["kCGWindowNumber"] == number)
    left, top = whole["X"], whole["Y"]
    return left + EDGE, top + TITLE_BAR, left + whole["Width"] - EDGE, top + whole["Height"] - EDGE


def in_pixels(place, image):
    """This place of a Mac's screen in its picture, which may have twice as many pixels as the screen has points."""
    import Quartz
    scale = image.width / Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size.width
    return tuple(round(edge * scale) for edge in place)


def area(handle):
    """Where the window's inside is on the screen, without title bar and border: (left, top, right, bottom)."""
    if sys.platform == "linux":
        return x_area(handle)
    if sys.platform == "darwin":
        return mac_area(handle)
    import ctypes
    from ctypes import wintypes
    user32, window, corner, size = ctypes.WinDLL("user32"), wintypes.HWND(handle), wintypes.POINT(), wintypes.RECT()
    user32.ClientToScreen(window, ctypes.byref(corner))
    user32.GetClientRect(window, ctypes.byref(size))
    return corner.x, corner.y, corner.x + size.right, corner.y + size.bottom


def grab():
    from PIL import ImageGrab
    return ImageGrab.grab(xdisplay="") if sys.platform == "linux" else ImageGrab.grab()      # "": the screen of DISPLAY


def screen(when=""):
    """The picture of the whole screen. `when`: for the sentence when there is none."""
    try:
        return grab()
    except (OSError, subprocess.CalledProcessError) as error:           # the second: a Mac's screencapture failed
        sys.exit(f"The screen gave no picture{when}: {str(error).rstrip('.')}.")


def part(image, place):
    """The picture at this place, None: there is nothing. What lies outside the picture is no part."""
    left, top, right, bottom = max(place[0], 0), max(place[1], 0), min(place[2], image.width), min(place[3], image.height)
    return image.crop((left, top, right, bottom)) if left < right and top < bottom else None


def shows_something(image, place):
    """Whether the part of the picture at this place has two colours or more."""
    under = part(image, place)
    return under is not None and under.getcolors(1) is None


def take_picture(path, processes, before=None):
    """`before`: the screen as it was before the click, on a Mac."""
    window = opened(processes)
    if window is None:
        sys.exit(f"The window was closed again within {FILLED_WITHIN} seconds, so there is no picture of it.")
    place = area(window)
    cover = covering(window, place)
    image = screen()
    cover = cover or covering(window, place)            # one that came or went just then may be on the picture
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    if sys.platform == "darwin":
        place = in_pixels(place, image)
    print(f"the screen, {image.width} x {image.height}, is in {path}; the window is at {place}", flush=True)
    if cover:
        kind, title = cover
        sys.exit(f"The window is covered: class {kind}, title `{' '.join(title.split())}`, lies over it, so the picture does not "
                 "show it.")
    if not shows_something(image, place):
        sys.exit(f"The picture shows nothing of the window: the part under it, {place}, is one single colour or off the screen.")
    under = part(image, place)
    if before and (was := part(before, place)) and under.tobytes() == was.tobytes():        # `==` also compares their notes
        sys.exit(f"The picture shows nothing of the window: the part under it, {place}, looks as it did before the click.")


def main(args):
    if sys.platform not in ("win32", "linux", "darwin"):
        sys.exit("ci_tray.py has no way to click the icon on this system yet.")
    count_in_pixels()
    picture, *numbers = args
    processes = set(map(int, numbers))
    named = f"the processes {', '.join(numbers)}"
    if sys.platform == "darwin":            # there the icon is found by its menu
        icons = [(number, f"the icon of the process {number}, and {ENTRY} in its menu") for number in processes]
    else:
        icons = [(handle, kind) for handle, kind, _, _ in windows(processes) if ICON.fullmatch(kind)]
    if not icons and sys.platform == "linux":
        sys.exit(f"The icon of {named} has no X window, so pystray shows it in another way and there is nothing to click.")
    if not icons:
        sys.exit(f"ci_tray.py found no window of the icon in {named}.")
    if opened(processes):
        sys.exit(f"The window of {named} was open before the click, so a click shows nothing.")
    before = screen(" before the click") if sys.platform == "darwin" else None
    for handle, kind in icons:
        print(f"click on {kind}: {'sent' if click(handle) else 'refused'}", flush=True)
    clicked = time.monotonic()
    while not (window := opened(processes)):
        if time.monotonic() - clicked >= OPENED_WITHIN:
            if sys.platform == "darwin":
                print(f"its windows as (number, layer, no title, on the screen): {windows(processes)}", flush=True)
            sys.exit(f"The window did not open within {OPENED_WITHIN} seconds after the click on the icon.")
        time.sleep(0.2)
    print(f"the window {TITLE} opened {time.monotonic() - clicked:.1f} seconds after the click", flush=True)
    if sys.platform == "win32":
        print(f"put above all other windows: {'sent' if put_on_top(window) else 'refused'}", flush=True)
    time.sleep(FILLED_WITHIN)
    take_picture(Path(picture), processes, before)


if __name__ == "__main__":
    main(sys.argv[1:])
