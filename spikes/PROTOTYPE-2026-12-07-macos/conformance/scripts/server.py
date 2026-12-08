"""A long-lived child: reads ints on stdin, answers childpkg.<fn>(x) on stdout, until EOF."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import childpkg  # noqa: E402

fn = getattr(childpkg, sys.argv[1])
for line in sys.stdin:
    print(fn(int(line)), flush=True)
