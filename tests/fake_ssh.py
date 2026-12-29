"""Stands in for `ssh <options> <host> t3 thread show <id> --json`: the other machine's threads are in
FAKE_DIR/remote.json (none: it is not reached), every call is noted.
`run` is the whole of it: this file as a program calls it, and tests/support.py calls it in the test process."""
import json
import os
import sys
import time
from pathlib import Path


def hangs(argv, environ=None):
    """Whether this call would hang, for the caller that cannot wait for it."""
    path = Path((os.environ if environ is None else environ)["FAKE_DIR"]) / "remote.json"
    return path.exists() and json.loads(path.read_text(encoding="utf-8")).get(argv[-1].split()[3]) == "hang"


def run(argv, environ=None):
    """(exit code, what it printed, what it wrote to stderr) of `ssh <argv>`; a thread that hangs sleeps 60 seconds."""
    folder = Path((os.environ if environ is None else environ)["FAKE_DIR"])
    with (folder / "sshcalls.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(argv) + "\n")
    path = folder / "remote.json"
    if not path.exists():
        return 255, "", ""
    threads = json.loads(path.read_text(encoding="utf-8"))
    thread = argv[-1].split()[3]
    if thread not in threads:
        return 1, "", f"Thread {thread} is no longer available.\n"
    if threads[thread] == "hang":
        time.sleep(60)
    if threads[thread] == "junk":
        return 0, "not json\n", ""
    said = threads[thread] if isinstance(threads[thread], dict) else {"status": threads[thread]}
    return 0, json.dumps({"thread": {"threadId": thread, "pendingRequestCount": 0, **said}, "messages": []}) + "\n", ""


if __name__ == "__main__":
    code, out, err = run(sys.argv[1:])
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.exit(code)
