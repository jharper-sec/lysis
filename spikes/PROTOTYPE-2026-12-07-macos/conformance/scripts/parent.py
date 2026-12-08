"""A child that starts a grandchild (call.py) and relays its output."""
import os
import subprocess
import sys

here = os.path.dirname(os.path.abspath(__file__))
print(subprocess.run([sys.executable, os.path.join(here, "call.py")] + sys.argv[1:], capture_output=True,
                     text=True, check=True).stdout.strip(), flush=True)
