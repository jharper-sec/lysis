"""PROTOTYPE (throwaway): per-function mutant activation by swapping code objects (INS-6).

No inline guards. The target modules are imported as plain, uninstrumented code. To activate one mutant:

  1. build:    apply the one mutant to the module's AST (same traversal as the instrumenter, so the same
               content-based id), with an activation probe next to the mutated node:
                   (<probe>.hit("<mid>") and <mutated expression>)       # hit() returns True
               The probe is not a name: the AST holds a placeholder string constant that is replaced in
               co_consts by the switch object after compile() (VER-6: no channel tests can reach; VER-5:
               activation evidence that exists only in the mutant's code object).
  2. diff:     compile the original and the mutant module with the same filename and walk both code trees
               in parallel. The changed code objects are the target function T and its enclosing code
               objects (functions, class bodies, the module). Only *function* code objects can be swapped:
               class bodies and the module have already run (EXE-1 sends such mutants fresh anyway).
  3. find:     every live function object whose __code__ is one of the changed function code objects, by
               (filename, co_qualname, co_firstlineno), checked by value against the compiled original.
               Live functions come from an index built when the heap is frozen (gc.freeze(): get_objects()
               then skips the frozen generation) plus a scan of the objects created since.
  4. swap:     f.__code__ = new for each of them. A changed *enclosing* function is swapped too, so closures,
               lambdas and generator expressions it creates from now on carry the mutant.
  5. revert:   at the mutant boundary every swapped function gets its original code object back, and a scan
               of the unfrozen heap reverts closures that were *created while the mutant was active* (they
               carry the mutant's code permanently; inline guards don't have this problem). Generators and
               coroutines created under the mutant cannot be reverted: they are counted.

Function objects keep their identity (INS-3); __name__, __qualname__, __module__, __doc__, __defaults__,
__dict__ and __wrapped__ are untouched; co_filename/co_firstlineno/line table point at the original source
(inspect.getsource, tracebacks).
"""
import ast
import copy
import gc
import inspect
import time
import types

from .mutate import Applier, PLACEHOLDER, _bind_switch

FUNC_FLAGS = inspect.CO_OPTIMIZED | inspect.CO_NEWLOCALS


def is_function_code(c):
    return (c.co_flags & FUNC_FLAGS) == FUNC_FLAGS


def code_children(c):
    return [k for k in c.co_consts if isinstance(k, types.CodeType)]


def qn(c):
    """co_qualname is 3.11+. On 3.10 the key falls back to co_name: (name, first line) is still unique except
    for same-line siblings (two lambdas), which keyed_children() numbers and activate() tells apart by value."""
    return getattr(c, "co_qualname", None) or c.co_name


def ckey(c):
    return (qn(c), c.co_firstlineno)


def keyed_children(c):
    """{(qualname, firstlineno, n): code}: n separates code objects that share a line (two lambdas)."""
    out, seen = {}, {}
    for k in code_children(c):
        base = ckey(k)
        i = seen.get(base, 0)
        seen[base] = i + 1
        out[base + (i,)] = k
    return out


class ProbeApplier(Applier):
    """Applier that also inserts the activation probe next to the mutated node."""

    def _probe(self):
        return ast.Call(func=ast.Attribute(value=ast.Constant(PLACEHOLDER), attr="hit", ctx=ast.Load()),
                        args=[ast.Constant(self.target)], keywords=[])

    _in_pattern = False

    def _wrap(self, orig, node, variants):
        out = super()._wrap(orig, node, variants)
        if out is not node and not self._in_pattern:  # this node was the target: `(probe and mutated)`
            out = ast.copy_location(ast.BoolOp(op=ast.And(), values=[self._probe(), out]), orig)
        return out

    def visit_Match(self, node):
        """A pattern accepts no expression: a mutant in a pattern gets its probe as a statement right before
        the `match` (weaker evidence: the match was reached, not necessarily that pattern). Same visiting
        order as generic_visit (subject, then each case's pattern, guard, body) so ids don't change."""
        node.subject = self.visit(node.subject)
        in_pat = False
        for c in node.cases:
            before = self.found
            self._in_pattern = True
            c.pattern = self.visit(c.pattern)
            self._in_pattern = False
            if self.found is not before:
                in_pat = True
            if c.guard is not None:
                c.guard = self.visit(c.guard)
            body = []
            for s in c.body:
                r = self.visit(s)
                if r is not None:
                    body.extend(r if isinstance(r, list) else [r])
            c.body = body
        if in_pat:
            probe = ast.copy_location(ast.If(test=self._probe(), body=[ast.Pass()], orelse=[]), node)
            return [probe, node]
        return node

    def visit_AugAssign(self, node):
        before = self.found
        out = super().visit_AugAssign(node)
        if self.found is not before and self.found and self.found[1] == "augmented-assign" and out is not node:
            return ast.copy_location(ast.If(test=self._probe(), body=[out], orelse=[]), node)
        return out


class Diff:
    """Changed code objects between the original and the mutant compile of one module."""

    def __init__(self):
        self.changed = []      # [(key, old_code, new_code, kind)] outermost first
        self.mismatch = None   # structural mismatch (code children differ): cannot pair

    def walk(self, o, n, depth=0):
        if o == n:
            return
        kind = "function" if is_function_code(o) else ("module" if o.co_name == "<module>" else "class-body")
        self.changed.append((ckey(o), o, n, kind, depth))
        oc = keyed_children(o)
        nc = keyed_children(n)
        if set(oc) != set(nc):
            self.mismatch = f"code children differ under {qn(o)}: {sorted(set(oc) ^ set(nc))[:3]}"
            return
        for k, c in oc.items():
            self.walk(c, nc[k], depth + 1)


class ModuleInfo:
    def __init__(self, name, path, source):
        self.name = name
        self.path = path
        self.source = source
        self.tree = ast.parse(source, path)
        self.orig = compile(self.tree, path, "exec", dont_inherit=True)
        # every module-level import (also inside if/try): CPython 3.12+ compiles `x.f()` differently when `x`
        # is import-bound at module level, so the fast path's mini-module must see the same bindings.
        # It is only compiled, never executed.
        self.imports = []

        def walk(stmts):
            for st in stmts:
                if isinstance(st, (ast.Import, ast.ImportFrom)):
                    self.imports.append(st)
                elif isinstance(st, (ast.If, ast.Try, ast.With)) or type(st).__name__ == "TryStar":
                    for f in ("body", "orelse", "finalbody"):
                        walk(getattr(st, f, []) or [])
                    for h in getattr(st, "handlers", []) or []:
                        walk(h.body)
        walk(self.tree.body)
        self.imports.sort(key=lambda st: not (isinstance(st, ast.ImportFrom) and st.module == "__future__"))


class Prepared:
    """A mutant ready to be swapped in: the changed function code objects, original and mutant."""

    def __init__(self, mid, mod, diff, build_s):
        self.mid = mid
        self.mod = mod
        self.build_s = build_s
        self.mismatch = diff.mismatch
        self.target = diff.changed[-1] if diff.changed else None   # innermost changed code object
        # only function code objects can be swapped; class bodies / the module already ran
        self.funcs = [(k, o, n) for (k, o, n, kind, d) in diff.changed if kind == "function"]
        self.siblings = {}
        parents = {id(o): o for (k, o, n, kind, d) in diff.changed}
        for (k, o, n, kind, d) in diff.changed:
            for p in parents.values():
                kids = code_children(p)
                if any(c is o for c in kids):
                    self.siblings[k] = [c for c in kids if ckey(c) == k and c is not o]
        # live functions are looked up by (qualname, firstlineno); same-line siblings are told apart by value
        self.target_kind = self.target[3] if self.target else None
        self.chain = [kind for (k, o, n, kind, d) in diff.changed]
        self.freevars_change = [k for k, o, n in self.funcs
                                if o.co_freevars != n.co_freevars or o.co_cellvars != n.co_cellvars]


def target_shape(prep):
    """Static shape of the innermost changed code object, for the reach strata."""
    if prep.target is None:
        return "none"
    k, o, n, kind, d = prep.target
    if kind != "function":
        return kind
    name = o.co_name
    func_parents = [c for c in prep.chain[:-1] if c == "function"]
    if name == "<lambda>":
        base = "lambda"
    elif name == "<genexpr>":
        base = "genexpr"
    elif name in ("<listcomp>", "<dictcomp>", "<setcomp>"):
        base = "comprehension"
    else:
        base = "def"
    gen = bool(o.co_flags & (inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR))
    nest = "nested" if func_parents else ("method" if prep.chain[-2:-1] == ["class-body"] else "top")
    return f"{base}/{nest}" + ("/gen" if gen else "")


DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _shell(node, parts):
    """A deep copy of `node`, keeping inside classes only the members named by the scope path."""
    if not isinstance(node, ast.ClassDef) or len(parts) < 2:
        return copy.deepcopy(node)
    keep = [_shell(st, parts[1:]) for st in node.body if isinstance(st, DEFS) and st.name == parts[1]]
    if not keep or any(k is None for k in keep):
        return None
    out = copy.copy(node)
    out.decorator_list = copy.deepcopy(node.decorator_list)
    out.bases = copy.deepcopy(node.bases)
    out.keywords = copy.deepcopy(node.keywords)
    out.body = keep
    return out


def _pair(o, n, parts, d, depth):
    """Pair the shell's code objects with the original module's along the scope path; walk the functions."""
    if not parts:
        return False
    oc = [c for c in code_children(o) if c.co_name == parts[0]]
    nc = [c for c in code_children(n) if c.co_name == parts[0]]
    if not oc or len(oc) != len(nc):
        return False
    for a, b in zip(oc, nc):
        if is_function_code(a):
            d.walk(a, b, depth)
        else:
            before = len(d.changed)
            if not _pair(a, b, parts[1:], d, depth + 1):
                return False
            if len(d.changed) > before:
                d.changed.insert(before, (ckey(a), a, None, "class-body", depth))
    return True


class Swapper:
    def __init__(self, switch, target_files):
        self.switch = switch
        self.files = set(target_files)   # filename -> module info is lazy
        self.mods = {}
        self.index = None                # (file, qualname, firstlineno) -> [functions] in the frozen heap
        self.index_s = 0.0
        self.active = None
        self.lean = False   # lean: no diagnostic generator scan; revert scan only when nested code was swapped

    # ---------------------------------------------------------------- build
    def module(self, name, path):
        mi = self.mods.get(name)
        if mi is None:
            with open(path, encoding="utf-8") as fh:
                mi = ModuleInfo(name, path, fh.read())
            self.mods[name] = mi
        return mi

    def prepare(self, mid, modname, path, scope=None):
        """Fast path (scope given): mutate and compile only a *shell* of the module: its import statements
        plus the top-level def/class holding the mutant, and inside a class only the members on the
        mutant's scope path (all same-name members, e.g. a property's getter and setter), at their original
        line numbers. Mutant ids stay the same because the id counter is per scope. Methods don't see the
        class body's names, so a method compiles the same inside a shell class. Falls back to the whole
        module when the shell cannot be built or paired."""
        t0 = time.perf_counter()
        mi = self.module(modname, path)
        parts = scope.split(".") if scope else []
        cands = [s for s in mi.tree.body if isinstance(s, DEFS) and s.name == parts[0]] if parts else []
        if len(cands) == 1:
            node = _shell(cands[0], parts)
            ap = ProbeApplier(modname, mid)
            node = ap.visit(node) if node is not None else None
            if node is not None and ap.found is not None:
                mini = ast.Module(body=mi.imports + [node], type_ignores=[])
                ast.fix_missing_locations(mini)
                new = _bind_switch(compile(mini, path, "exec", dont_inherit=True), self.switch)
                d = Diff()
                d.changed.append((ckey(mi.orig), mi.orig, None, "module", 0))
                if _pair(mi.orig, new, parts, d, 1) and not d.mismatch and len(d.changed) > 1:
                    p = Prepared(mid, mi, d, time.perf_counter() - t0)
                    p.fast = True
                    return p
        ap = ProbeApplier(modname, mid)
        tree = ap.visit(copy.deepcopy(mi.tree))
        if ap.found is None:
            raise KeyError(f"mutant {mid} not found in {modname}")
        ast.fix_missing_locations(tree)
        new = _bind_switch(compile(tree, path, "exec", dont_inherit=True), self.switch)
        d = Diff()
        d.walk(mi.orig, new)
        p = Prepared(mid, mi, d, time.perf_counter() - t0)
        p.fast = False
        return p

    # ---------------------------------------------------------------- live functions
    def _scan(self, objs, want_files=None):
        out = {}
        files = want_files or self.files
        FT = types.FunctionType
        for o in objs:
            if type(o) is FT:
                c = o.__code__
                if c.co_filename in files:
                    out.setdefault((c.co_filename, qn(c), c.co_firstlineno), []).append(o)
        return out

    def build_index(self):
        """Call right before gc.freeze(): the frozen heap is not returned by get_objects() afterwards."""
        t0 = time.perf_counter()
        objs = gc.get_objects()
        self.index = self._scan(objs)
        self.gen_index = [o for o in objs if type(o) in (types.GeneratorType, types.CoroutineType,
                                                         types.AsyncGeneratorType)]
        self.index_s = time.perf_counter() - t0
        return {"functions": sum(len(v) for v in self.index.values()), "keys": len(self.index),
                "elapsed": self.index_s}

    def live(self, path, keys):
        """Live functions for these code keys: frozen index + a scan of the unfrozen heap."""
        t0 = time.perf_counter()
        fresh = self._scan(gc.get_objects(), {path})
        out = {}
        for k in keys:
            fk = (path,) + k
            seen = set()
            lst = []
            for f in (self.index or {}).get(fk, []) + fresh.get(fk, []):
                if id(f) not in seen:
                    seen.add(id(f))
                    lst.append(f)
            out[k] = lst
        return out, time.perf_counter() - t0

    # ---------------------------------------------------------------- activate / revert
    def activate(self, prep):
        """Swap the mutant in. Returns reach facts. Never raises for a function it cannot swap: it counts it."""
        assert self.active is None
        t0 = time.perf_counter()
        info = {"build_s": prep.build_s, "shape": target_shape(prep), "chain": prep.chain,
                "mismatch": prep.mismatch, "freevars_change": len(prep.freevars_change)}
        swapped = []           # (function, original code object)
        per_key = {}
        new_to_orig = {}       # mutant code object -> the live original it replaces (for mutant-born closures)
        if prep.mismatch or prep.target is None:
            info.update(reach="unswappable", reason=prep.mismatch or "no changed code object")
            self.active = (prep, swapped, new_to_orig, set())
            info["activate_s"] = time.perf_counter() - t0
            return info
        keys = [k for k, o, n in prep.funcs]
        live, scan_s = self.live(prep.mod.path, keys)
        info["scan_s"] = scan_s
        errors = []
        stale = 0
        for k, o, n in prep.funcs:
            fs = live.get(k, [])
            ok = 0
            sib = prep.siblings.get(k, [])
            for f in fs:
                cur = f.__code__
                if cur != o:
                    if any(cur == x for x in sib):
                        continue   # a same-line sibling (two lambdas on one line), not this code object
                    stale += 1     # by value: the live code isn't the compiled original (a decorator rewrote it?)
                    continue
                try:
                    f.__code__ = n
                except ValueError as e:   # closure layout changed (co_freevars), etc.
                    errors.append(f"{k[0]}: {e}")
                    continue
                swapped.append((f, cur))
                new_to_orig.setdefault(n, cur)
                ok += 1
            per_key[k] = {"live": len(fs), "swapped": ok}
        tk = prep.target[0]
        direct = per_key.get(tk, {}).get("swapped", 0) if prep.target[3] == "function" else 0
        via = sum(v["swapped"] for k, v in per_key.items() if k != tk)
        if direct:
            reach = "direct"
        elif via:
            reach = "via-enclosing"
        else:
            reach = "unreachable"
        # live generators/coroutines already running the ORIGINAL target code will not see the mutant
        pre_gens = None if self.lean else self._gens({o for k, o, n in prep.funcs}, by_value=True)
        info.update(reach=reach, per_key={f"{k[0]}@{k[1]}": v for k, v in per_key.items()}, swap_errors=errors,
                    stale_live=stale, direct=direct, via=via, pre_existing_gens=pre_gens)
        self.active = (prep, swapped, new_to_orig, {n for k, o, n in prep.funcs})
        info["activate_s"] = time.perf_counter() - t0
        return info

    def _gens(self, codes, by_value=False):
        n = 0
        for o in gc.get_objects() + list(getattr(self, "gen_index", [])):
            t = type(o)
            if t is types.GeneratorType:
                c = o.gi_code
            elif t is types.CoroutineType:
                c = o.cr_code
            elif t is types.AsyncGeneratorType:
                c = o.ag_code
            else:
                continue
            if (c in codes) if by_value else any(c is x for x in codes):
                if (getattr(o, "gi_frame", None) or getattr(o, "cr_frame", None) or getattr(o, "ag_frame", None)) is not None:
                    n += 1
        return n

    def revert(self, born_revert=True):
        """Restore every swapped function, then revert closures born under the mutant (unfrozen heap).
        born_revert=False (ablation): count them but leave them carrying the mutant."""
        if self.active is None:
            return {}
        t0 = time.perf_counter()
        prep, swapped, new_to_orig, new_codes = self.active
        for f, cur in swapped:
            f.__code__ = cur
        born = 0
        born_err = 0
        born_gens = 0
        nested = any(code_children(n) for n in new_codes)
        if new_codes and (nested or not self.lean):
            # every mutant code object reachable from the swapped ones: nested closures created from them
            allnew = {}

            def collect(nc, oc):
                allnew[id(nc)] = (nc, oc)
                ocs = keyed_children(oc)
                for k, c in keyed_children(nc).items():
                    if k in ocs:
                        collect(c, ocs[k])

            for n, o in new_to_orig.items():
                collect(n, o)
            FT = types.FunctionType
            for o in gc.get_objects():
                t = type(o)
                if t is FT:
                    hit = allnew.get(id(o.__code__))
                    if hit is not None and hit[0] is o.__code__:
                        try:
                            if born_revert:
                                o.__code__ = hit[1]
                            born += 1
                        except ValueError:
                            born_err += 1
                elif t in (types.GeneratorType, types.CoroutineType, types.AsyncGeneratorType):
                    c = getattr(o, "gi_code", None) or getattr(o, "cr_code", None) or getattr(o, "ag_code", None)
                    if c is not None and id(c) in allnew and allnew[id(c)][0] is c:
                        fr = getattr(o, "gi_frame", None) or getattr(o, "cr_frame", None) or getattr(o, "ag_frame", None)
                        if fr is not None:
                            born_gens += 1
        self.active = None
        return {"reverted": len(swapped), "born_closures_reverted": born, "born_revert_errors": born_err,
                "born_live_generators": born_gens, "revert_s": time.perf_counter() - t0}
