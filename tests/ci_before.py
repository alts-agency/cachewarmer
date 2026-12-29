"""CI only: the job `before` of `.github/workflows/clean.yml`, which the two Linux walks and the Mac's need. In step e each
of them waits for the scheduler's own check, which comes at a quarter hour. This waits once for all, so that they begin 390
to 450 seconds before one. Before it waits it says whether the Mac's walk runs at all, as `mac=true` or `mac=false` in the file
that GITHUB_OUTPUT names. It installs nothing and touches nothing else.

    EVENT=<github.event_name> COMMIT_BEFORE=<github.event.before> FAULT=<inputs.fault> python3 tests/ci_before.py
"""
import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# What a Mac installs, and the workflow. A minute on a Mac counts ten, so a push that changed none of these leaves it out.
MAC_FILES = ("install.sh", "uninstall.sh", "install.py", "tray.pyw", "requirements.txt", ".github/workflows/clean.yml")
# The commits that make a chain: those that touched a path of the workflow's push.
CHAIN_PATHS = ("install.ps1", "uninstall.ps1", "install.sh", "uninstall.sh", "install.py", "requirements.txt", "tests/ci_*.py",
               ".github/workflows/clean.yml", "tray.pyw")
# A new push ends the run before it, and a Mac is through only up to about 24 minutes after its push: 14 of the wait here, 10 of
# its own, and the start of the runners. So of two commits less than these seconds apart the older may never have been tried on
# a Mac, and its files count too, and so on back. After a longer gap the run before had the time to finish.
CHAIN_GAP = 30 * 60

QUARTER = 900
# The seconds before a quarter hour at which the walks may begin. They must hold the start of their runner and the steps a to d.
# A walk that takes longer misses the quarter hour. One of Linux waits for the next one as long as its time lasts, and is red in
# step e or later, or green all the same; a Mac's ends at once in step e when its time is over before the next one. A check that
# came after more than these seconds of step e shows a missed quarter hour also in a green walk.
# When a Mac missed it, repeat the run with `Re-run all jobs`. Where walks miss it again and again, on a Mac or on Linux, raise
# this, but only together with MAC_WALK_WITHIN in ci_install.py and the limit of the job `mac` in clean.yml, because a Mac whose
# runner comes at once waits that much longer. Mind the 150 counted minutes of a run: 10 on a Mac count 100.
BEFORE = 450
LATER = 60                      # so many seconds after that moment is still early enough


def until_quarter(now):
    return QUARTER - (now.minute * 60 + now.second) % QUARTER


def seconds_to_wait(now):
    early = until_quarter(now) - BEFORE
    return 0 if -LATER <= early <= 0 else early % QUARTER       # too late for this quarter hour: the one after it


def git(root, *arguments):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}     # a hook's name another repo
    return subprocess.run(["git", "--glob-pathspecs", *arguments], cwd=root, env=env, capture_output=True, check=True,
                          encoding="utf-8", errors="replace").stdout


def chain_files(root):
    """The files of the newest commit that touched CHAIN_PATHS and of those before it, up to the first gap of CHAIN_GAP."""
    files, newer = set(), None
    log = git(root, "log", "--first-parent", "-m", "--no-renames", "--name-only", "--format=%x00%ct", "HEAD", "--", *CHAIN_PATHS)
    for commit in log.split("\0")[1:]:
        at, *names = commit.split("\n")
        if newer is not None and newer - int(at) >= CHAIN_GAP:
            break
        files.update(names)
        newer = int(at)
    return files


def mac_runs(event, before, root, fault=""):
    """Whether the Mac's walk runs, and why. `before` is the commit that main was at before the push. `fault`: the one that a
    run by hand puts into the scripts (see ci_install.py); empty or `none`: none."""
    if event == "workflow_dispatch":
        if fault not in ("", "none"):
            return False, f"started by hand with the fault `{fault}`, which the walks of Linux try in the same scripts"
        return True, "started by hand"
    if event != "push":
        return False, "neither a push nor started by hand"
    try:
        pushed = git(root, "diff", "--no-renames", "--name-only", before, "HEAD", "--").splitlines()
        changed = chain_files(root).union(pushed)
    except (OSError, subprocess.SubprocessError) as problem:       # 40 zeros, or a commit that is gone
        said = (getattr(problem, "stderr", None) or str(problem)).strip().partition("\n")[0]
        return True, f"git does not say what changed: {said}"
    files = [name for name in MAC_FILES if name in changed]
    return bool(files), f"changed: {', '.join(files)}" if files else "nothing changed that a Mac installs"


def main():
    runs, why = mac_runs(os.environ.get("EVENT"), os.environ.get("COMMIT_BEFORE", ""), ROOT, os.environ.get("FAULT", ""))
    print(f"The Mac's walk {'runs' if runs else 'does not run'}, {why}.", flush=True)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"mac={'true' if runs else 'false'}\n")
    now = datetime.now()
    wait = seconds_to_wait(now)
    begin = now + timedelta(seconds=wait)
    quarter = begin + timedelta(seconds=until_quarter(begin))
    print(f"Waiting {wait} seconds, so that the walks that need it begin shortly before the quarter hour {quarter:%H:%M}.",
          flush=True)
    time.sleep(wait)


if __name__ == "__main__":
    main()
