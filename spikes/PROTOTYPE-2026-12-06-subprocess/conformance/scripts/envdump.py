import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import childpkg  # noqa: E402

print(json.dumps({"r": childpkg.env_dump(3), "keys": sorted(os.environ)}), flush=True)
