"""Child entry point: call.py <function> <arg> [outfile]. Finds childpkg by path (works under -I, -E, -S)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import childpkg  # noqa: E402

r = getattr(childpkg, sys.argv[1])(int(sys.argv[2]))
if len(sys.argv) > 3:
    with open(sys.argv[3], "w") as f:
        f.write(str(r))
else:
    print(r, flush=True)
