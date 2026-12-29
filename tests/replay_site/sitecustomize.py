"""Put on PYTHONPATH by tests/replay.py: fixes the clock of the program it runs (the program is not changed).

REPLAY_NOW (an ISO time with a zone) is "now" for `datetime.now()` and `time.time()`; the local zone is +08:00;
REPLAY_SSH, a script, stands in for the ssh program the code starts by its full path."""
import datetime as dt
import os
import subprocess
import sys
import time

if os.environ.get("REPLAY_NOW"):
    FIXED = dt.datetime.fromisoformat(os.environ["REPLAY_NOW"])
    SGT = dt.timezone(dt.timedelta(hours=8))
    real = dt.datetime

    class Clock(real):
        @classmethod
        def fromtimestamp(cls, stamp, tz=None):
            moment = real.fromtimestamp(stamp, tz or SGT)
            moment = cls(moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second,
                         moment.microsecond, moment.tzinfo)
            return moment if tz else moment.replace(tzinfo=None)

        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(FIXED.timestamp(), tz)

        def astimezone(self, tz=None):
            return real.astimezone(self if self.tzinfo else self.replace(tzinfo=SGT), tz or SGT)

    dt.datetime = Clock
    began, stamp = time.time(), FIXED.timestamp()
    time.time = lambda: stamp
    stat = os.stat

    class Stat:
        """A file this run wrote has the fixed time as its time, so that a marker it touches is as old as the clock
        says. Files of earlier runs are stamped by the replay itself."""
        def __init__(self, found):
            self.found = found
            self.st_mtime, self.st_mtime_ns = stamp, int(stamp * 1e9)

        def __getattr__(self, name):
            return getattr(self.found, name)

    def stat_fixed(*args, **named):
        found = stat(*args, **named)
        return Stat(found) if found.st_mtime >= began - 1 else found

    os.stat = stat_fixed

if os.environ.get("REPLAY_SSH"):
    started = subprocess.Popen.__init__

    def init(self, args, *more, **named):
        if isinstance(args, list) and args and str(args[0]).replace("\\", "/").lower().endswith(("/ssh.exe", "/ssh")):
            args = [sys.executable, os.environ["REPLAY_SSH"], *args[1:]]
        started(self, args, *more, **named)

    subprocess.Popen.__init__ = init
