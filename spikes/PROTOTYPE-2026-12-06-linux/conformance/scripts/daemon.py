"""A classic double-fork daemon: detaches (setsid, second fork), computes, writes the result file, then lingers
(a background service a test starts and never stops). It leaves the test's process group and session."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
out, linger = sys.argv[3], float(sys.argv[4]) if len(sys.argv) > 4 else 20.0
if os.fork():
    os._exit(0)
os.setsid()
if os.fork():
    os._exit(0)
import childpkg  # noqa: E402

with open(out + ".tmp", "w") as f:
    f.write(str(getattr(childpkg, sys.argv[1])(int(sys.argv[2]))))
os.replace(out + ".tmp", out)
time.sleep(linger)
os._exit(0)
