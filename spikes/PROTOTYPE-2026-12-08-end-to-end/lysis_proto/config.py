"""PROTOTYPE: project definitions and paths."""
import os
from pathlib import Path

PROTO = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("LYSIS_WORK", Path.home() / "lysis-work"))
PYC_CACHE = WORK / "pyc"          # EXE-4: lysis-owned bytecode cache, outside every project
TMP_ROOT = Path("/tmp/lz")         # EXE-7: short per-worker TMPDIR (macOS 104-byte socket paths)

PROJECTS = {
    "werkzeug": dict(
        root=WORK / "clones" / "werkzeug",
        src=WORK / "clones" / "werkzeug" / "src",
        package="werkzeug",
        python=WORK / "venv-werkzeug" / "bin" / "python",
        # dev-server tests start child interpreters; EXE-6 propagation is out of scope here.
        pytest_args=["-p", "no:cacheprovider", "-m", "not dev_server",
                     "--ignore=tests/middleware/test_http_proxy.py"],
        testpaths=["tests"],
    ),
}


def project(name):
    p = dict(PROJECTS[name])
    p["name"] = name
    p["results"] = PROTO / "results" / name
    p["results"].mkdir(parents=True, exist_ok=True)
    return p


def to_json(p):
    return {k: (str(v) if isinstance(v, Path) else v) for k, v in p.items()}
