"""A child that replaces itself (os.execve, explicit env without the token) with call.py <args>."""
import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
os.execve(sys.executable, [sys.executable, os.path.join(here, "call.py")] + sys.argv[1:],
          {"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
