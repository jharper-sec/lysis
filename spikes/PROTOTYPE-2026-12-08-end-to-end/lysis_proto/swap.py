"""PROTOTYPE: INS-6 per-function code swapping, with the activation probe (VER-5).

The code under test is imported unchanged. To activate a mutant, the mutated module is compiled, its code
tree is paired with the original's, and every live function whose code changed (the function holding the
point and every enclosing function) gets the mutant code. Function objects are never replaced (INS-3).
At the boundary every swapped function, and every closure created under the mutant, is restored.
"""
import gc
from types import CodeType, FunctionType

from . import mutate


class Probe:
    """Compiled into the mutant only (as a constant). Counts hits and where they happened."""
    __slots__ = ("hits", "ctx", "session_fixture_hits", "first_ctx")

    def __init__(self, ctx):
        self.hits = 0
        self.ctx = ctx                 # callable -> current context tuple (kind, scope, name)
        self.session_fixture_hits = 0
        self.first_ctx = None

    def __call__(self):
        self.hits += 1
        if self.ctx is not None:
            c = self.ctx()
            if self.first_ctx is None:
                self.first_ctx = c
            if c and c[0] == "fixture" and c[1] == "session":
                self.session_fixture_hits += 1
        return None


def code_tree(code, depth=0, out=None):
    """Pre-order list of (code, depth) for every nested code object."""
    if out is None:
        out = []
    out.append((code, depth))
    for c in code.co_consts:
        if isinstance(c, CodeType):
            code_tree(c, depth + 1, out)
    return out


def _key(code):
    return (code.co_qualname, code.co_firstlineno)


def pair_trees(orig, mut):
    """Pair code objects of two trees compiled from sources that differ in one expression."""
    pairs = []

    def walk(o, m, depth):
        pairs.append((o, m, depth))
        oc = [c for c in o.co_consts if isinstance(c, CodeType)]
        mc = [c for c in m.co_consts if isinstance(c, CodeType)]
        if len(oc) != len(mc):
            raise RuntimeError(f"code trees differ in shape under {o.co_qualname}")
        for a, b in zip(oc, mc):
            # pair by position and name, not line: a splice can move nested code to another line
            if a.co_qualname != b.co_qualname:
                raise RuntimeError(f"code trees differ: {_key(a)} vs {_key(b)}")
            walk(a, b, depth + 1)

    walk(orig, mut, 0)
    return pairs


class Swapper:
    def __init__(self, files):
        self.files = set(files)
        self.index = {}      # (filename, qualname, firstlineno) -> [functions alive before gc.freeze()]
        self.orig_code = {}  # filename -> original module code compiled from source

    def build_index(self):
        """Must run right before gc.freeze(): a frozen heap is invisible to gc.get_objects() (PERF-1)."""
        self.index.clear()
        for o in gc.get_objects():
            if type(o) is FunctionType:
                c = o.__code__
                if c.co_filename in self.files:
                    self.index.setdefault((c.co_filename,) + _key(c), []).append(o)
        return sum(len(v) for v in self.index.values())

    def _orig(self, filename):
        if filename not in self.orig_code:
            with open(filename, "rb") as f:
                self.orig_code[filename] = mutate.compile_quiet(f.read(), filename)
        return self.orig_code[filename]

    def activate(self, m, filename, probe):
        with open(filename, "rb") as f:  # an unclosed file warns, and suites run with -W error
            src = f.read()
        mcode = mutate.inject_probe(mutate.compile_quiet(mutate.mutated_source(m, src, probe=True), filename),
                                    probe)
        pairs = pair_trees(self._orig(filename), mcode)
        changed = [(o, mc, d) for (o, mc, d) in pairs if d > 0 and o != mc]
        # functions created after the freeze (not in the index)
        young = [o for o in gc.get_objects() if type(o) is FunctionType and o.__code__.co_filename == filename]
        swapped, reach_depths = [], set()
        deepest = max((d for _, _, d in changed), default=0)
        for o, mc, d in changed:
            cands = self.index.get((filename,) + _key(o), []) + [f for f in young if _key(f.__code__) == _key(o)]
            for f in cands:
                if f.__code__ == o:
                    swapped.append((f, f.__code__))
                    f.__code__ = mc
                    reach_depths.add(d)
        if not swapped:
            reach = "unreachable"
        elif deepest in reach_depths:
            reach = "direct"
        else:
            reach = "enclosing"
        # every mutant code object under a changed one, for closure reversion
        back = {}
        for o, mc, d in pairs:
            if d > 0:
                back[id(mc)] = (mc, o)
        return dict(swapped=swapped, back=back, reach=reach, changed=len(changed))

    def deactivate(self, state):
        for f, old in state["swapped"]:
            f.__code__ = old
        closures = gens = 0
        back = state["back"]
        for o in gc.get_objects():
            t = type(o)
            if t is FunctionType:
                entry = back.get(id(o.__code__))
                if entry is not None and entry[0] is o.__code__:
                    o.__code__ = entry[1]
                    closures += 1
            elif t.__name__ in ("generator", "coroutine", "async_generator"):
                code = getattr(o, "gi_code", None) or getattr(o, "cr_code", None) or getattr(o, "ag_code", None)
                if code is not None and id(code) in back and back[id(code)][0] is code:
                    gens += 1
        return dict(closures_reverted=closures, generators_alive=gens, swapped=len(state["swapped"]))
