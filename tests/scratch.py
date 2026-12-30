"""Imported before cachewarmer by every test module: nothing here may reach the real ~/.cachewarmer or ~/.prime."""
import atexit
import json
import os
import shutil
import sys
import tempfile
from importlib import machinery, util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOAL_FILE = ('Eve, 10 Dec: "ship it"\nComplete only when all of this is true on the real thing:\n'
             "1. the release job is green\n2. the page shows it\n")
(ROOT / "tmp").mkdir(exist_ok=True)
HOME = Path(tempfile.mkdtemp(dir=ROOT / "tmp", prefix="home-"))      # one for each process and never one a killed run left (a pid is reused)
os.environ["CACHEWARMER_HOME"] = str(HOME)
atexit.register(shutil.rmtree, HOME, ignore_errors=True)
PRIME = Path(tempfile.mkdtemp(dir=ROOT / "tmp", prefix="prime-"))    # the user's folder of Prime's settings: not the real one, and empty
os.environ["PRIME_AGENT_CODING_AGENT_DIR"] = str(PRIME)
atexit.register(shutil.rmtree, PRIME, ignore_errors=True)
os.environ.pop("RLM_SESSION_ID", None)           # the tests may run inside a Prime session

# The tools for leads are off until switched on, and nearly every test is about them: here they are on by default, and
# the owner has the name that the tests give with `--by`.
# `SHIPPED` is the default as it is; a test that starts a real process writes both settings with `tools_on`.
sys.path.insert(0, str(ROOT))
import cachewarmer  # noqa: E402

SHIPPED = cachewarmer.default_state


def with_tools():
    state = SHIPPED()
    state["settings"].update(lead_tools=True, owner="Eve")
    return state


def without_tools():
    """As shipped, but for the owner of the tests."""
    state = SHIPPED()
    state["settings"]["owner"] = "Eve"
    return state


cachewarmer.default_state = with_tools


def tools_on(home, **state):
    """The state file of a home, with the tools for leads on and the owner of the tests, for a program that runs as its own process."""
    home.mkdir(parents=True, exist_ok=True)
    state["settings"] = {"lead_tools": True, "owner": "Eve", **state.get("settings", {})}
    (home / "state.json").write_text(json.dumps(state), encoding="utf-8")


if ".pyw" not in machinery.SOURCE_SUFFIXES:      # only Windows imports a .pyw by its name
    loader = machinery.SourceFileLoader("tray", str(ROOT / "tray.pyw"))
    module = util.module_from_spec(util.spec_from_loader("tray", loader))
    sys.modules["tray"] = module
    loader.exec_module(module)
