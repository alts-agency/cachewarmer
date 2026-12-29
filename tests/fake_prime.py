"""Stands in for prime-agent: lists the sessions in FAKE_DIR/sessions.json and records every send.

FAKE_DIR/plan.json, if there, says what the next sends do: one entry each, {"exit": code, "files": {path: text}}.
FAKE_DIR/closed.txt, if there: Prime is not open, and each call fails with this text on stderr.
FAKE_DIR/schedule.json, if there, is what `schedule list --json` answers; each such call is a line of schedules.jsonl.
`run` is the whole of it: this file as a program calls it, and tests/support.py calls it in the test process."""
import json
import os
import sys
from pathlib import Path


def run(argv, environ=None):
    """(exit code, what it printed, what it wrote to stderr) of `prime-agent <argv>`."""
    environ = os.environ if environ is None else environ
    folder = Path(environ["FAKE_DIR"])
    if (folder / "closed.txt").exists():
        return 1, "", (folder / "closed.txt").read_text(encoding="utf-8")
    if argv[:2] == ["sessions", "--json"]:
        if environ.get("FAKE_FAIL") == "sessions":
            return 2, '{"firstMessage": "SECRET FIRST MESSAGE"}\n', ""
        listed = json.loads((folder / "sessions.json").read_text(encoding="utf-8"))
        saved = folder / "saved.json"           # stopped sessions: only `--all` names them
        if "--all" in argv and saved.exists():
            listed["sessions"] += json.loads(saved.read_text(encoding="utf-8"))["sessions"]
        return 0, json.dumps(listed) + "\n", ""
    if argv[0] == "send":
        with (folder / "sent.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")
        plan = folder / "plan.json"
        steps = json.loads(plan.read_text()) if plan.exists() else []
        step = steps.pop(0) if steps else {}
        if steps or plan.exists():
            plan.write_text(json.dumps(steps))
        for name, text in step.get("files", {}).items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        return step.get("exit", 1 if environ.get("FAKE_FAIL") == "send" else 0), "", ""
    if argv[0] == "stop":                       # a stopped session is no longer listed
        with (folder / "stops.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")
        if environ.get("FAKE_FAIL") == "stop":
            return 1, "", ""
        path = folder / "sessions.json"
        listed = json.loads(path.read_text(encoding="utf-8"))
        listed["sessions"] = [s for s in listed["sessions"] if s["sessionId"] != argv[1]]
        path.write_text(json.dumps(listed), encoding="utf-8")
        return 0, "ok\n", ""
    if argv == ["schedule", "list", "--json"]:
        with (folder / "schedules.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")
        if environ.get("FAKE_FAIL") == "schedule":
            return 2, '{"prompt": "SECRET PROMPT"}\n', ""
        jobs = folder / "schedule.json"
        return 0, jobs.read_text(encoding="utf-8") if jobs.exists() else '{"jobs": []}\n', ""
    return 64, "", ""


if __name__ == "__main__":
    code, out, err = run(sys.argv[1:])
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.exit(code)
