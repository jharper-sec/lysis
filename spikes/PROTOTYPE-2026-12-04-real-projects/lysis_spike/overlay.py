"""PROTOTYPE: import overlay. Serves instrumented code from memory for target packages.
Nothing is written to the user's tree (EXE-4) and nothing is copied (EXE-5)."""
import importlib.machinery as mach
import sys

from .mutate import instrument
from .switch import SWITCH

INSTRUMENTED = {}  # module name -> [Mutant]
ERRORS = {}        # module name -> instrumentation error (module then runs UNinstrumented: COV-1 finding)


class OverlayLoader(mach.SourceFileLoader):
    # SourceFileLoader keeps __file__, get_source (so inspect/linecache see the ORIGINAL
    # source) and package semantics; we only replace get_code, which also bypasses .pyc I/O.
    def get_code(self, fullname):
        source = self.get_data(self.path).decode("utf-8")
        try:
            code, mutants = instrument(source, fullname, self.path, SWITCH)
        except Exception as e:  # noqa: BLE001 - spike: record, run original code
            ERRORS[fullname] = f"{type(e).__name__}: {e}"
            return compile(source, self.path, "exec", dont_inherit=True)
        INSTRUMENTED[fullname] = mutants
        return code


class OverlayFinder:
    def __init__(self, prefixes):
        self.prefixes = prefixes

    def find_spec(self, name, path=None, target=None):
        if not any(name == p or name.startswith(p + ".") for p in self.prefixes):
            return None
        spec = mach.PathFinder.find_spec(name, path)
        if spec is None or not (spec.origin or "").endswith(".py"):
            return None
        spec.loader = OverlayLoader(name, spec.origin)
        return spec


def install(prefixes):
    finder = OverlayFinder(prefixes)
    sys.meta_path.insert(0, finder)
    return finder


def bypassed(prefixes):
    """Detector: target modules that got imported by some OTHER loader (e.g. pytest's
    assertion-rewrite hook) and so carry no mutants at all."""
    out = {}
    for name, mod in list(sys.modules.items()):
        if any(name == p or name.startswith(p + ".") for p in prefixes):
            loader = getattr(getattr(mod, "__spec__", None), "loader", None)
            if not isinstance(loader, OverlayLoader):
                out[name] = type(loader).__name__
    return out
