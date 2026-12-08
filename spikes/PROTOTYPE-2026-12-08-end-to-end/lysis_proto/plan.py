"""PROTOTYPE: routing (EXE-1), covering sets (PERF-2), test order (PERF-3, VER-7b), PERF-7 selection."""
import ast
from collections import defaultdict
from pathlib import Path

CO_NEWLOCALS = 0x2


def is_dunder(n):
    return n.startswith("__") and n.endswith("__")


# ------------------------------------------------------------------ coverage index
class Coverage:
    def __init__(self, cov, root):
        self.root = Path(root).resolve()
        self.code_names = {k: (set(v[0]), v[1]) for k, v in cov["code_names"].items()}
        self.line_hits = defaultdict(set)     # (abs file, line) -> {(kind, scope, test)}
        self.test_codes = defaultdict(set)    # test -> code keys from its call / setup / teardown / fixtures
        self.session_fixture_codes = set()
        self.collect_codes = defaultdict(set) # test module nodeid -> code keys run while collecting it
        self.session_codes = set()
        self.files_run = set()
        for key, c in cov["contexts"].items():
            self.files_run.update(c["lines"])
            kind, scope, test = key.split("|", 2)
            for f, lines in c["lines"].items():
                for ln in lines:
                    self.line_hits[(f, ln)].add((kind, scope, test))
            if kind in ("test", "fixture") and test:
                self.test_codes[test].update(c["codes"])
                if scope.startswith("session:"):
                    self.session_fixture_codes.update(c["codes"])
            elif kind == "collect":
                self.collect_codes[test].update(c["codes"])
            elif kind == "session" or (kind == "fixture" and not test):
                self.session_codes.update(c["codes"])

    def hits(self, m, stmt_lines=True):
        """Lines from the enclosing statement's first line to the node's end: a constant the compiler folds
        (e.g. a multi-line set literal) has no bytecode on its own line, so it never raises a LINE event."""
        f = str((self.root / m["path"]).resolve())
        out = set()
        first = m.get("stmt_lineno", m["lineno"]) if stmt_lines else m["lineno"]
        for ln in range(min(first, m["lineno"]), m["end_lineno"] + 1):
            out |= self.line_hits.get((f, ln), set())
        return out


# ------------------------------------------------------------------ PERF-7 static data flow
def _reads(node):
    """Names read by a module/class-level statement at import time (not inside function bodies)."""
    out = set()

    def walk(n, in_func):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                walk(d, False)
            for d in n.args.defaults + [d for d in n.args.kw_defaults if d is not None]:
                walk(d, False)
            return
        if isinstance(n, ast.Lambda):
            for d in n.args.defaults:
                walk(d, False)
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            out.add(n.id)
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
            out.add(n.attr)
        for c in ast.iter_child_nodes(n):
            walk(c, in_func)

    walk(node, False)
    return {n for n in out if not is_dunder(n)}


def _binds(node, local_names=None, v16=False):
    """Names a module/class-level statement can change.
    v16: comprehension variables are not bindings, and a method call on a name bound in the same module (not an
    imported one) changes that name: `_cookie_slash_map.update(...)` mutates it in place."""
    out = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out.add(node.name)
        return out

    def walk(n):
        if v16 and isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda)):
            return
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.attr)
            if v16 and isinstance(n.value, ast.Name) and local_names and n.value.id in local_names:
                out.add(n.value.id)
        elif v16 and isinstance(n, ast.Subscript) and isinstance(n.ctx, (ast.Store, ast.Del)):
            if isinstance(n.value, ast.Name) and local_names and n.value.id in local_names:
                out.add(n.value.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                out.add((a.asname or a.name).split(".")[0])
        elif v16 and isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and isinstance(n.func.value, ast.Name) and local_names and n.func.value.id in local_names:
            out.add(n.func.value.id)
        for c in ast.iter_child_nodes(n):
            walk(c)

    walk(node)
    return {n for n in out if not is_dunder(n)}


def _function_writes(fn, local_names):
    """v16: what a function can change at module level: the names it declares global, and module-level names (not
    bound locally, not parameters) that it stores into by subscript or attribute."""
    out = {fn.name}
    declared = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Global):
            declared |= set(n.names)
    a = fn.args
    params = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg] if x is not None}
    assigned = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    assigned |= {n.name for n in ast.walk(fn) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                 and n is not fn}
    module_visible = (set(local_names) - params - assigned) | declared
    out |= declared
    # stores into module-level objects; a method call is not counted here (`_etag_re.match(...)` reads)
    for n in ast.walk(fn):
        if isinstance(n, (ast.Subscript, ast.Attribute)) and isinstance(n.ctx, (ast.Store, ast.Del)) \
                and isinstance(n.value, ast.Name) and n.value.id in module_visible:
            out.add(n.value.id)
    return {n for n in out if not is_dunder(n)}


def _local_names(tree):
    """Names bound by module-level statements (not class bodies, not imports)."""
    names = set()
    def walk(body):
        for st in body:
            if isinstance(st, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                subs = []
                for field in ("body", "orelse", "finalbody"):
                    subs += getattr(st, field, []) or []
                for h in getattr(st, "handlers", []) or []:
                    subs += h.body
                walk(subs)
            elif not isinstance(st, (ast.Import, ast.ImportFrom)):
                names.update(_binds(st))
    walk(tree.body)
    return names


def _flat_statements(body):
    """Module- and class-level statements, descending into compound statements and class bodies."""
    for st in body:
        if isinstance(st, ast.ClassDef):
            yield st
            yield from _flat_statements(st.body)
        elif isinstance(st, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            for field in ("body", "orelse", "finalbody", "handlers"):
                for sub in getattr(st, field, []) or []:
                    if isinstance(sub, ast.ExceptHandler):
                        yield from _flat_statements(sub.body)
                    else:
                        yield from _flat_statements([sub])
        else:
            yield st


def _innermost(body, line):
    """The innermost module/class-level statement holding `line`."""
    for st in body:
        if st.lineno <= line <= st.end_lineno:
            if isinstance(st, ast.ClassDef):
                inner = _innermost(st.body, line)
                return inner or st
            if isinstance(st, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                subs = []
                for field in ("body", "orelse", "finalbody"):
                    subs += getattr(st, field, []) or []
                for h in getattr(st, "handlers", []) or []:
                    subs += h.body
                inner = _innermost(subs, line)
                return inner or st
            return st
    return None


class Flow:
    """Import-time data flow over the package, test modules and conftests."""

    def __init__(self, root, src, package, test_root, v16=False):
        self.root = Path(root)
        self.v16 = v16
        self.trees = {}
        self.local = {}
        self.stmts = []          # (file rel, reads, binds)
        self.test_module_reads = {}
        self.conftest_reads = set()
        files = list((Path(src) / package).rglob("*.py")) + list(Path(test_root).rglob("*.py"))
        for p in files:
            rel = p.relative_to(self.root).as_posix()
            try:
                tree = ast.parse(p.read_bytes())
            except SyntaxError:
                continue
            self.trees[rel] = tree
            self.local[rel] = _local_names(tree)
            reads_all = set()
            for st in _flat_statements(tree.body):
                r, b = _reads(st), _binds(st, self.local[rel], v16)
                self.stmts.append((rel, r, b))
                reads_all |= r
            if rel.startswith("tests/"):
                if v16:  # the runner inspects every name a test module holds, imported ones included
                    for n in ast.walk(tree):
                        if isinstance(n, ast.ImportFrom):
                            reads_all |= {a.asname or a.name for a in n.names}
                if p.name == "conftest.py":
                    self.conftest_reads |= reads_all
                else:
                    self.test_module_reads[rel] = reads_all

    def close(self, changed):
        grew = True
        while grew:
            grew = False
            for _, r, b in self.stmts:
                if r & changed and not b <= changed:
                    changed |= b
                    grew = True
        return changed

    def state_writes(self, m):
        """v16: module-level state the function holding a body point writes (e.g. a memoized `global`)."""
        tree = self.trees[m["path"]]
        fns = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and n.lineno <= m["lineno"] <= n.end_lineno]
        if not fns:
            return set(), None
        outer = min(fns, key=lambda n: n.lineno)  # nested helpers write through the enclosing function
        writes = set()
        for fn in fns:
            writes |= _function_writes(fn, self.local[m["path"]]) - {fn.name}
        if not writes:
            return set(), None
        return self.close(set(writes)), (outer.lineno, outer.end_lineno)

    def changed_names(self, m):
        tree = self.trees[m["path"]]
        local = self.local[m["path"]]
        st = _innermost(tree.body, m["lineno"])
        if self.v16 and m["kind"] == "body":
            # a function body run at import or collection: what the function writes (v16)
            fn = st
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn = next((n for n in ast.walk(st) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                           and n.lineno <= m["lineno"] <= n.end_lineno), None) if st is not None else None
            changed = _function_writes(fn, local) if fn is not None else set()
        else:
            changed = set(_binds(st, local, self.v16)) if st is not None else set()
        if m["kind"] in ("default", "decorator") and st is not None:
            changed |= {st.name} if hasattr(st, "name") else set()
        if self.v16 and m["kind"] == "class" and st is not None:
            # a dunder in a class body is read by protocols (pytest reads __test__): readers are the class's readers
            raw = set()
            for n in ast.walk(st):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    raw.add(n.id)
            if any(is_dunder(n) for n in raw):
                cls = [c for c in ast.walk(tree) if isinstance(c, ast.ClassDef)
                       and c.lineno <= m["lineno"] <= c.end_lineno]
                if cls:
                    changed.add(cls[-1].name)
        changed = {n for n in changed if not is_dunder(n)}
        return self.close(changed), ((st.lineno, st.end_lineno) if st is not None else (m["lineno"], m["end_lineno"]))


def select_import_time(m, flow, cov, order, test_file, given=None):
    """PERF-7: tests that can observe the mutated statement. Returns (tests in suite order, reason)."""
    changed, (s0, s1) = given if given is not None else flow.changed_names(m)
    mfile = str((Path(flow.root) / m["path"]).resolve())

    def reader(key):
        fn, qual, first = key.rsplit("|", 2)
        if fn == mfile and s0 <= int(first) <= s1:
            return True  # code defined inside the statement
        names, flags = cov.code_names.get(key, (set(), 0))
        if not flags & CO_NEWLOCALS:
            return False  # module or class body: covered by the static closure
        return bool(names & changed)

    if flow.conftest_reads & changed:
        return list(order), "whole suite: a conftest reads a changed name", changed
    if any(reader(k) for k in cov.session_codes):
        return list(order), "whole suite: code run at session start reads a changed name", changed
    if any(reader(k) for k in cov.session_fixture_codes):
        return list(order), "whole suite: a session-scoped fixture reads a changed name", changed
    picked = set()
    for t in order:
        if any(reader(k) for k in cov.test_codes.get(t, ())):
            picked.add(t)
    mods = set()
    for modid, codes in cov.collect_codes.items():
        if any(reader(k) for k in codes):
            mods.add(modid)
    for rel, reads in flow.test_module_reads.items():
        if reads & changed:
            mods.add(rel)
    for t in order:
        if test_file(t) in mods:
            picked.add(t)
    return [t for t in order if t in picked], f"selected ({len(changed)} changed names)", changed


# ------------------------------------------------------------------ routing
def route(m, cov, flow, base, order_safe):
    """Returns a plan dict: path warm|fresh|none, tests, reason."""
    passing = base["passing"]          # suite order, passed in every baseline run
    pset = set(passing)
    test_file = lambda t: t.split("::", 1)[0]
    if m["kind"] != "body":
        tests, reason, changed = select_import_time(m, flow, cov, passing, test_file)
        return dict(path="fresh", tests=tests, reason=f"import-time ({m['kind']}); {reason}",
                    changed_names=sorted(changed)[:50], n_changed=len(changed))
    hits = cov.hits(m)
    covering = {t for (k, s, t) in hits if k in ("test", "fixture") and t} & pset
    in_collect = {t for (k, s, t) in hits if k == "collect"}
    at_session = any(k == "session" or (k == "fixture" and not t) for (k, s, t) in hits)
    if at_session:
        return dict(path="fresh", tests=list(passing), reason="body point runs at session start (conftest/package import)")
    if in_collect:
        sel = covering | {t for t in passing if test_file(t) in in_collect}
        extra = ""
        if flow.v16:  # v16: select by what the function writes, as for import-time statements (PERF-7)
            more, why, changed = select_import_time(m, flow, cov, passing, test_file)
            sel |= set(more)
            extra = f"; {why}"
        return dict(path="fresh", tests=[t for t in passing if t in sel],
                    reason="body point runs during collection" + extra)
    if not covering:
        return dict(path="none", tests=[], reason="no covering test")
    node_only = {t for (k, s, t) in cov.hits(m, stmt_lines=False) if k in ("test", "fixture") and t} & pset
    folded = not node_only
    state_note = ""
    if flow.v16:
        writes, span = flow.state_writes(m)
        if writes:
            readers, _, _ = select_import_time(m, flow, cov, passing, test_file, given=(writes, span))
            added = set(readers) - covering
            if added:
                covering |= added
                state_note = f"; +{len(added)} readers of module state it writes ({', '.join(sorted(writes)[:3])})"
    warm = [t for t in passing if t in covering and t not in base["nonrerunnable"]]
    if not warm:
        return dict(path="fresh", tests=[t for t in passing if t in covering],
                    reason="only non-re-runnable tests cover it (VER-7a)")
    if order_safe:
        dur = base["warm_durations"]
        warm = sorted(warm, key=lambda t: dur.get(t, 1.0))  # PERF-3 fastest first
    return dict(path="warm", tests=warm, all_covering=[t for t in passing if t in covering],
                reason="function body" + state_note, covered_only_by_statement_line=folded)
