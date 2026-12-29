"""Start one Prime session, on the 1-hour prompt cache; the one start for every lead.

  uv run --no-project --with pywinpty python start.py --cwd <folder> --name <name> --prompt-file <file> [--cache 1h]
         [--model <provider/model>] [--thinking <level>] [--purpose "<what for>"]

The cache is chosen by PI_CACHE_RETENTION in the environment of the `prime-agent` terminal client that creates the
session. `rlm.create_session` cannot set it (its sessions get the daemon's, "long"), so this runs a client in a
pseudo-terminal, waits for the first reply, renames the session, registers it with CacheWarmer (the cache it was started
on, the purpose; only where the setting `lead_tools` is on) and closes the client; the session stays in the daemon.
Windows only (pywinpty); it starts the session in the daemon of the machine it runs on.

stdout: on success one line, {"session_id": "...", "name": "...", "first_reply_seen": true}; all else goes to stderr.
Exit 0: running on the 1-hour cache, on the model asked; 2: running, but its log shows the other cache or another model
than asked (no line: the id is on stderr); 1: refused, or no session or reply (no line, the reason on stderr).
"""
import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import cachewarmer

MODEL = "anthropic/claude-fable-5-2"
STEP_TIMEOUT = cachewarmer.SEND_TIMEOUT      # for each call to prime-agent
LOCK_WAIT = 420      # seconds a second start waits for the one running: --wait 240, a loop step and the rename's 60, with room
# what a Prime kernel or `uv run` puts in the environment of a command, none of it for a new session
DROP = ("RLM_", "UV_", "PRIME_AGENT_INTERNAL_", "PRIME_AGENT_KERNEL_OWNER", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME")


def session_env(env, venvs):
    """The caller's environment, made fit to become the new session's, on the 1-hour cache."""
    kept = {key: value for key, value in env.items() if not key.upper().startswith(DROP)}
    inside = tuple(os.path.normcase(folder) + os.sep for folder in venvs if folder)
    for key in [key for key in kept if key.upper() == "PATH"]:
        kept[key] = os.pathsep.join(part for part in kept[key].split(os.pathsep)
                                    if not os.path.normcase(part).startswith(inside))
    kept[cachewarmer.CACHE_VAR] = "long"
    kept.setdefault("PRIME_AGENT_CODING_AGENT_DIR", str(Path.home() / ".prime" / "agent"))
    return kept


def say(text):
    print(text, file=sys.stderr, flush=True)


def folder(path):
    return os.path.normcase(os.path.abspath((path or "").removeprefix("\\\\?\\")))


def new_row(rows, before, cwd, prompt):
    """The session the client just made: not there before, a root one, in our folder, starting with our prompt."""
    start = cachewarmer.one_line(prompt)[:30]
    for row in rows:
        if (row.get("sessionId") not in before and row.get("rlmDepth") == 0 and folder(row.get("cwd")) == folder(cwd)
                and cachewarmer.one_line(row.get("firstMessage") or "").startswith(start)):
            return row
    return None


def rows():
    return cachewarmer.prime_rows(timeout=STEP_TIMEOUT)


# what a prime-agent that does not answer, or answers oddly, raises
UNREAD = (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired)


def daemon_runs():
    """A client started with no daemon would start one, and its cache setting would then be every new session's."""
    try:
        done = cachewarmer.prime("status", "--json", timeout=STEP_TIMEOUT)
        return done.returncode == 0 and any(d.get("isDefault") and d.get("pid") for d in json.loads(done.stdout))
    except UNREAD:
        return False


def reply_model(path):
    """The model of the newest reply in a session's log; None when it does not say."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, TypeError):
        return None
    for line in reversed(lines):
        try:
            message = json.loads(line)["message"]
            if message["role"] == "assistant":
                return message["model"]
        except (KeyError, TypeError, ValueError):
            continue
    return None


def parse(argv):
    """(the arguments, the first prompt): a session needs --cwd, --name and a prompt."""
    parser = argparse.ArgumentParser(description="Start one Prime session on the 1-hour prompt cache.")
    parser.add_argument("--cwd")
    parser.add_argument("--name")
    parser.add_argument("--purpose", help="what it is registered as; default: lead of <the folder's name>")
    parser.add_argument("--cache", choices=["1h"], default="1h", help="the 1-hour cache, the only one there is")
    first = parser.add_mutually_exclusive_group()
    first.add_argument("--prompt")
    first.add_argument("--prompt-file")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--thinking", default="medium")
    parser.add_argument("--wait", type=int, default=240, help="seconds to wait for the first reply")
    args = parser.parse_args(argv)
    if sys.stderr:                      # a name the output cannot hold must not fail a start that worked
        getattr(sys.stderr, "reconfigure", lambda **_: None)(errors="replace")
    prompt = args.prompt or (args.prompt_file and Path(args.prompt_file).read_text(encoding="utf-8-sig"))
    if not (args.cwd and args.name and prompt):
        parser.error("a session needs --cwd, --name and a prompt")
    if args.purpose is None:
        path = Path(os.path.abspath(args.cwd))
        args.purpose = f"lead of {path.name or path}"
    return args, prompt


def before_start(args, listed):
    """What must hold before the client is started: the exit code to end with when something does not (and what it
    says), else None."""
    name = cachewarmer.one_line(args.name)
    for row in listed:
        if row.get("lifecycle") == "live" and cachewarmer.one_line(row.get("sessionName") or "") == name:
            say(f"{row.get('sessionId')} already runs as {ascii(name)}: use it, or give another --name")
            return 1
    if not daemon_runs():
        say("no prime-agent daemon answers: a client started now would give it its cache setting. Start one first.")
        return 1
    return None


def watch(args, prompt, before, winpty):
    """Start the client and wait for the session's first reply: (its row, what its log bills for the write, whether it
    was renamed, what the terminal showed). The client is ended in any case."""
    venvs = [os.environ.get("VIRTUAL_ENV"), sys.prefix if sys.prefix != sys.base_prefix else None]
    command = cachewarmer.prime_command() + ["--cwd", os.path.abspath(args.cwd), "--model", args.model,
                                             "--thinking", args.thinking, "--", prompt]
    client = winpty.PtyProcess.spawn(command, env=session_env(os.environ, venvs), dimensions=(40, 160))
    screen = []

    def drain():                         # an unread terminal blocks the client
        try:
            while True:
                screen.append(client.read(4096))
                del screen[:-20]
        except Exception:
            pass

    threading.Thread(target=drain, daemon=True).start()
    row, billed, renamed, end = None, None, False, time.monotonic() + args.wait
    try:
        while billed is None and time.monotonic() < end:
            time.sleep(3)
            try:
                found = new_row(rows(), before, args.cwd, prompt)
            except UNREAD:
                found = None             # the session may be running: keep what is known and ask again
            if found and not row:
                say(f"session {found.get('sessionId')}")     # known even if this launcher dies
            row = found or row
            billed = row and cachewarmer.last_write(row.get("sessionFile"))
        try:
            renamed = bool(row) and cachewarmer.prime("rename", row["sessionId"], args.name).returncode == 0
        except UNREAD:
            renamed = False
    finally:
        client.terminate(force=True)
    return row, billed, renamed, "".join(screen)


def report(args, row, billed, renamed, screen):
    """Say how it went; the exit code: 0 on the 1-hour cache (and one json line on stdout), 2 on the other cache or
    another model than asked, 1 no session or reply."""
    if not row:
        text = re.sub(r"\x1b(\[[0-9;?]*[ -/]*[@-~]|\][^\x07]*\x07)", "", screen)
        say(f"no session seen after {args.wait} s; one may still have started: look in `prime-agent sessions` before "
            f"running this again. The terminal showed: {ascii(text[-600:])}")
        return 1
    right = billed is None or not billed[0]
    try:                                 # a log that shows the other cache is not declared as the one asked
        off = cachewarmer.tools_off()
        if not off:
            cachewarmer.register(row["sessionId"], args.purpose, "warm", args.cache if right else None)
            off = cachewarmer.off_line(row["sessionId"])
        if off:                          # nothing is registered, or: no lead, and no reason to keep it warm was given
            say(off)
    except Exception as error:
        say(f"WARNING: not registered with CacheWarmer ({type(error).__name__}: {error})")
    name = args.name if renamed else f"(not renamed: run prime-agent rename {row['sessionId']} {args.name})"
    if billed is None:
        say(f"{row['sessionId']} {name}: no reply after {args.wait} s, cache not confirmed")
        return 1
    say(f"{row['sessionId']} {name}: " + ("on the 1-hour cache" if right else
                                          "WARNING, its log shows a 5-minute cache write; stop it"))
    used = reply_model(row.get("sessionFile"))
    other = bool(used) and args.model.split("/")[-1].split(":")[0] not in used
    if other:
        say(f"WARNING: it answers on {used}, not on {args.model}; stop it if that is wrong")
    if not right or other:
        return 2
    print(json.dumps({"session_id": row["sessionId"], "name": args.name if renamed else row.get("sessionName") or "",
                      "first_reply_seen": True}), flush=True)
    return 0


def main(argv=None):
    args, prompt = parse(argv)
    import winpty                        # only here: the tests need no pseudo-terminal
    with contextlib.ExitStack() as stack:
        # one start at a time: from the list to the reply, the new session is the one that was not in the list, so two at
        # once could take each other's
        try:
            stack.enter_context(cachewarmer._locked("start.lock", LOCK_WAIT))
        except OSError as error:
            say(f"another start has held {cachewarmer.HOME / 'start.lock'} for over {LOCK_WAIT} s: nothing started "
                f"({type(error).__name__}); run this again when it has ended")
            return 1
        listed = rows()
        code = before_start(args, listed)
        if code is not None:
            return code
        row, billed, renamed, screen = watch(args, prompt, {row.get("sessionId") for row in listed}, winpty)
    return report(args, row, billed, renamed, screen)


if __name__ == "__main__":
    sys.exit(main())
