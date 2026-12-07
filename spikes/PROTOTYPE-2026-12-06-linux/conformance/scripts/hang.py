"""Calls childpkg.killed, reports, then waits to be killed (TerminateProcess skips atexit)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import childpkg  # noqa: E402

print(childpkg.killed(int(sys.argv[1])), flush=True)
time.sleep(120)
