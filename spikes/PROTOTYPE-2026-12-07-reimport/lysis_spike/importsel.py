"""PROTOTYPE (throwaway): static side of import-time test selection.

A *unit* is a piece of code that runs at import time and binds names:
  - a simple module-level statement (assignment, import, expression),
  - the header of a def (decorators, defaults) -- the body does not run at import,
  - a statement in a class body (binds the attribute AND the class name: the class object changes),
  - the header of a class (bases, keywords, decorators),
  - the header of a compound statement (if/try/with/for test) -- binds everything bound inside it.

binds(unit) = names whose object can differ when the unit's code differs:
  assignment targets; for `X.attr = v` / `X[k] = v` also the receiver X (its object is mutated);
  def/class names; import aliases; receivers of method calls in the unit (`registry.add(...)` -> registry);
  for a bare expression statement (`register(f)`), every name it loads.
reads(unit) = every name and attribute name the unit loads (lambda bodies included: over-approximation).

closure(B0): the fixpoint of "a unit that reads a name in B binds names that join B", over every module-level
unit of the target package AND the collected test modules / conftests. Names only, no scopes: an over-
approximation by design. A test module with a unit that reads B* is a *collection reader*.
"""
import ast
import builtins

BUILTINS = set(dir(builtins))


def _target_names(t, out):
    if isinstance(t, ast.Name):
        out.add(t.id)
    elif isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            _target_names(e, out)
    elif isinstance(t, ast.Starred):
        _target_names(t.value, out)
    elif isinstance(t, ast.Attribute):
        out.add(t.attr)
        _base_names(t.value, out)
    elif isinstance(t, ast.Subscript):
        _base_names(t.value, out)


def _base_names(e, out):
    while isinstance(e, (ast.Attribute, ast.Subscript, ast.Call)):
        e = e.func if isinstance(e, ast.Call) else e.value
    if isinstance(e, ast.Name):
        out.add(e.id)


def _loads(nodes):
    out = set()
    for n in nodes:
        if n is None:
            continue
        for x in ast.walk(n):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
                out.add(x.id)
            elif isinstance(x, ast.Attribute):
                out.add(x.attr)
    return out


def _receivers0(nodes):
    out = set()
    for n in nodes:
        for x in ast.walk(n):
            if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute):
                _base_names(x.func.value, out)
    return out


COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)
if hasattr(ast, "TryStar"):
    COMPOUND = COMPOUND + (ast.TryStar,)


def header_exprs(s):
    if isinstance(s, (ast.If, ast.While)):
        return [s.test]
    if isinstance(s, (ast.For, ast.AsyncFor)):
        return [s.iter, s.target]
    if isinstance(s, (ast.With, ast.AsyncWith)):
        return [i.context_expr for i in s.items] + [i.optional_vars for i in s.items if i.optional_vars]
    if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
        return [h.type for h in s.handlers if h.type is not None]
    return []


def child_blocks(s):
    if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
        return [s.body] + [h.body for h in s.handlers] + [s.orelse, s.finalbody]
    return [getattr(s, "body", []), getattr(s, "orelse", [])]


class Unit:
    __slots__ = ("kind", "binds", "reads", "lo", "hi", "node", "cls")

    def __init__(self, kind, binds, reads, lo, hi, node, cls):
        self.kind, self.binds, self.reads, self.lo, self.hi, self.node, self.cls = kind, binds, reads, lo, hi, node, cls

    def as_dict(self):
        return {"kind": self.kind, "binds": sorted(self.binds), "reads": sorted(self.reads),
                "lo": self.lo, "hi": self.hi, "cls": self.cls}


def _all_binds(stmts, cls_names):
    out = set()
    for u in units(stmts, cls_names):
        out |= u.binds
    return out


def imported_names(stmts):
    """Names a module binds by import (at any nesting level): modules and imported objects, which a unit's
    method calls do not mutate as far as this module is concerned (`datetime.timedelta(0)`)."""
    out = set()
    for s in stmts:
        for x in ast.walk(s):
            if isinstance(x, ast.Import):
                out |= {a.asname or a.name.split(".")[0] for a in x.names}
            elif isinstance(x, ast.ImportFrom):
                out |= {a.asname or a.name for a in x.names}
    return out


def is_dunder(n):
    return n.startswith("__") and n.endswith("__") and len(n) > 4


def match_names(b):
    """Names usable for matching readers: dunders are looked up implicitly by the interpreter, never by a
    readable name, so they are dropped; the class name (in B) and the method's own code cover them."""
    return {n for n in b if not is_dunder(n)}


def module_units(stmts):
    return units(stmts, (), imported_names(stmts))


def units(stmts, cls=(), imported=frozenset()):
    """Every import-time unit in a block (recursing into compound statements and class bodies)."""
    out = []

    def _receivers(nodes):
        return {n for n in _receivers0(nodes) if n not in imported}

    for s in stmts:
        lo = min([s.lineno] + [d.lineno for d in getattr(s, "decorator_list", [])])
        hi = s.end_lineno
        extra = set(cls)
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = s.args
            exprs = s.decorator_list + a.defaults + [d for d in a.kw_defaults if d is not None]
            out.append(Unit("class-body" if cls else "def-header", {s.name} | extra, _loads(exprs),
                            lo, hi, s, ".".join(cls)))
        elif isinstance(s, ast.ClassDef):
            exprs = s.decorator_list + s.bases + [k.value for k in s.keywords]
            inner = units(s.body, cls + (s.name,), imported)
            binds = {s.name} | extra
            out.append(Unit("class-body" if cls else "class-header", binds, _loads(exprs), lo, hi, s, ".".join(cls)))
            out.extend(inner)
        elif isinstance(s, COMPOUND):
            hdr = header_exprs(s)
            inner = []
            for b in child_blocks(s):
                inner.extend(units(b, cls, imported))
            b_all = set(extra)
            for u in inner:
                b_all |= u.binds
            out.append(Unit("class-body" if cls else "module-other", b_all, _loads(hdr), lo, hi, s, ".".join(cls)))
            out.extend(inner)
        elif isinstance(s, ast.Match):
            inner = []
            for c in s.cases:
                inner.extend(units(c.body, cls, imported))
            b_all = set(extra)
            for u in inner:
                b_all |= u.binds
            out.append(Unit("class-body" if cls else "module-other", b_all,
                            _loads([s.subject] + [c.pattern for c in s.cases] + [c.guard for c in s.cases]),
                            lo, hi, s, ".".join(cls)))
            out.extend(inner)
        else:
            binds = set(extra)
            reads = _loads([s])
            if isinstance(s, (ast.Assign,)):
                for t in s.targets:
                    _target_names(t, binds)
                binds |= _receivers([s.value])
            elif isinstance(s, (ast.AugAssign, ast.AnnAssign)):
                _target_names(s.target, binds)
                if s.value is not None:
                    binds |= _receivers([s.value])
                if isinstance(s, ast.AnnAssign):
                    reads = _loads([s.target, s.value])   # annotations: not mutated, not followed
            elif isinstance(s, ast.Import):
                for a in s.names:
                    binds.add(a.asname or a.name.split(".")[0])
            elif isinstance(s, ast.ImportFrom):
                for a in s.names:
                    binds.add(a.asname or a.name)
                    reads.add(a.name)
            elif isinstance(s, ast.Expr):
                binds |= {n for n in _loads([s]) if n not in BUILTINS and n not in imported} | _receivers([s])
            elif isinstance(s, (ast.Delete,)):
                for t in s.targets:
                    _target_names(t, binds)
            elif isinstance(s, (ast.Global, ast.Nonlocal, ast.Pass, ast.Return, ast.Raise, ast.Assert,
                                ast.Break, ast.Continue)):
                binds |= _receivers([s])
            elif hasattr(ast, "TypeAlias") and isinstance(s, ast.TypeAlias):
                binds.add(s.name.id)
            kind = "class-body" if cls else ("module-assign" if isinstance(s, (ast.Assign, ast.AugAssign, ast.AnnAssign))
                                             else "module-other")
            out.append(Unit(kind, binds, reads, lo, hi, s, ".".join(cls)))
    return out


def _contains(outer, node):
    a = (outer.lineno, outer.col_offset)
    b = (outer.end_lineno, outer.end_col_offset)
    return a <= (node.lineno, node.col_offset) and (node.end_lineno, node.end_col_offset) <= b


def _in_body(s, node):
    """Is node inside the part of s that does NOT run at import (a def body), or inside a nested block?"""
    blocks = []
    if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        blocks = [s.body]
    elif isinstance(s, COMPOUND):
        blocks = child_blocks(s)
    elif isinstance(s, ast.Match):
        blocks = [c.body for c in s.cases]
    for b in blocks:
        for x in b:
            if _contains(x, node) or any(_contains(d, node) for d in getattr(x, "decorator_list", [])):
                return x, b
    return None, None


def mutant_unit(tree, node):
    """The innermost import-time unit whose own (import-time) code contains the mutated node."""
    def walk(stmts, cls):
        for s in stmts:
            spans = [s] + list(getattr(s, "decorator_list", []))
            if not any(_contains(x, node) for x in spans):
                continue
            inner, _ = _in_body(s, node)
            if inner is not None and not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                ncls = cls + (s.name,) if isinstance(s, ast.ClassDef) else cls
                return walk([inner], ncls)
            # node is in s's own header / simple statement: find the Unit object for s
            for u in units([s], cls, imported):
                if u.node is s:
                    return u
        return None
    imported = imported_names(tree.body)
    return walk(tree.body, ())


def closure(b0, all_units):
    """all_units: [(file, Unit)]. Returns (B*, set(files with a unit reading B*), rounds)."""
    B = set(b0)
    rounds = 0
    changed = True
    while changed:
        changed = False
        rounds += 1
        mB = match_names(B)
        for f, u in all_units:
            if u.reads & mB and not u.binds <= B:
                B |= u.binds
                changed = True
    mB = match_names(B)
    readers = {f for f, u in all_units if u.reads & mB}
    return B, readers, rounds
