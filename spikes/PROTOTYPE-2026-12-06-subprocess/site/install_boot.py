"""PROTOTYPE: put the child bootstrap into a venv's site-packages, as a lysis wheel would ship it (pytest-cov
and coverage.py use the same mechanism: a .pth line that is a no-op unless an env var is set).

  python site/install_boot.py <venv python> [--remove]

zz_lysis.pth          `import _lysis_boot`  (processed by site.py at start-up, also under -I and -E; not -S)
_lysis_boot.py        no-op unless LYSIS_CHILD (lysis propagation) or LYSIS_ORACLE_SRC (oracle only: put the
                      disposable mutated copy first on sys.path, so children import the mutant as plain source)
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent

BOOT = f'''# PROTOTYPE lysis child bootstrap (see {HERE}/site/install_boot.py)
import os as _os
import sys as _sys
_p = _os.environ.get("LYSIS_ORACLE_SRC")
if _p:
    _sys.path.insert(0, _p)
if "LYSIS_CHILD" in _os.environ:
    _sys.path.insert(0, {str(HERE)!r})
    try:
        from lysis_spike.child import bootstrap as _b
        _b()
    finally:
        _sys.path.remove({str(HERE)!r})
del _os, _sys, _p
'''

py = sys.argv[1]
sp = Path(subprocess.check_output([py, "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                  text=True).strip())
if "--remove" in sys.argv:
    for n in ("zz_lysis.pth", "_lysis_boot.py"):
        (sp / n).unlink(missing_ok=True)
else:
    (sp / "_lysis_boot.py").write_text(BOOT, encoding="utf-8")
    (sp / "zz_lysis.pth").write_text("import _lysis_boot\n", encoding="utf-8")
print(sp)
