"""PROTOTYPE: parse, generate (default-tier operators), filter, and compile mutants.

A mutant is a byte-range splice of one expression in the original source. The same splice is used by
every path: the warm worker (code swap), the fresh-import overlay and the oracle (plain source in a copy),
so all three run the same mutated program. Line numbers never shift (multi-line nodes are padded).
"""
import ast
import hashlib
import warnings
from dataclasses import dataclass, asdict
from pathlib import Path
from types import CodeType

PROBE_SENTINEL = "__lysis_probe_e2e__"

BINOP_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
              ast.FloorDiv: ast.Div, ast.Mod: ast.FloorDiv, ast.Pow: ast.Mult,
              ast.BitOr: ast.BitAnd, ast.BitAnd: ast.BitOr, ast.LShift: ast.RShift, ast.RShift: ast.LShift}
CMP_SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq,
            ast.NotEq: ast.Eq, ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In}
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


@dataclass
class Mutant:
    id: str
    module: str
    path: str            # relative to project root
    lineno: int
    col: int
    end_lineno: int
    end_col: int
    op: str
    original: str
    replacement: str
    kind: str            # body | module | class | decorator | default
    scope: str           # display qualname of the enclosing definition(s)
    top_stmt: int        # index of the module-level statement holding the mutant
    sub_stmt: list       # [start, end] lines of the innermost class-body / module statement (PERF-7)
    stmt_lineno: int     # first line of the innermost enclosing statement (coverage lookup, PERF-2)

    def to_dict(self):
        return asdict(self)


def _parents(tree):
    for node in ast.walk(tree):
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                for v in value:
                    if isinstance(v, ast.AST):
                        v._parent, v._field = node, field
            elif isinstance(value, ast.AST):
                value._parent, value._field = node, field


def _excluded(node):
    """Annotations, match patterns, format specs and docstrings are never mutated (COV-1 skips, reported)."""
    n = node
    while hasattr(n, "_parent"):
        p, f = n._parent, n._field
        if f in ("annotation", "returns", "type_params", "type_comment"):
            return "annotation"
        if isinstance(p, ast.AnnAssign) and f == "annotation":
            return "annotation"
        if isinstance(p, ast.match_case) and f == "pattern":
            return "match-pattern"
        if isinstance(p, ast.FormattedValue) and f == "format_spec":
            return "format-spec"
        if isinstance(p, ast.TypeAlias):
            return "type-alias"
        n = p
    return None


def _classify(node):
    """(kind, scope, top_stmt node, innermost module/class-body statement)."""
    chain, kind, n = [], None, node
    inner_stmt = None
    while hasattr(n, "_parent"):
        p, f = n._parent, n._field
        if kind is None and isinstance(p, FUNCS):
            if f == "body":
                kind = "body"
            elif f == "args":
                kind = "default"
            elif f == "decorator_list":
                kind = "decorator"
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            chain.append(p.name)
        elif isinstance(p, ast.Lambda):
            chain.append("<lambda>")
        if kind is None and isinstance(p, ast.ClassDef) and f == "decorator_list":
            kind = "decorator"
        if kind is None and isinstance(p, ast.ClassDef) and f == "body" and inner_stmt is None:
            inner_stmt = n
            kind = "class"
        if isinstance(p, ast.Module):
            top = n
            if inner_stmt is None:
                inner_stmt = n
            break
        n = p
    return kind or "module", ".".join(reversed(chain)) or "<module>", top, inner_stmt


def _stmt_line(node):
    n = node
    while hasattr(n, "_parent") and not isinstance(n, ast.stmt):
        n = n._parent
    return getattr(n, "lineno", node.lineno)


def _candidates(node):
    """Yield (op name, replacement node) for one AST node."""
    if isinstance(node, ast.BinOp) and type(node.op) in BINOP_SWAP:
        new = type(node.op).__name__ + "->" + BINOP_SWAP[type(node.op)].__name__
        yield new, ast.BinOp(left=node.left, op=BINOP_SWAP[type(node.op)](), right=node.right)
    elif isinstance(node, ast.Compare):
        for i, o in enumerate(node.ops):
            if type(o) in CMP_SWAP:
                ops = list(node.ops)
                ops[i] = CMP_SWAP[type(o)]()
                yield f"{type(o).__name__}->{type(ops[i]).__name__}", ast.Compare(
                    left=node.left, ops=ops, comparators=node.comparators)
    elif isinstance(node, ast.BoolOp):
        other = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        yield f"{type(node.op).__name__}->{type(other).__name__}", ast.BoolOp(op=other, values=node.values)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield "Not->remove", node.operand
    elif isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool):
            yield "Bool->negate", ast.Constant(not v)
        elif isinstance(v, int):
            yield "Int->plus1", ast.Constant(v + 1)
        elif isinstance(v, float):
            yield "Float->plus1", ast.Constant(v + 1.0)


def _line_starts(src: bytes):
    starts, pos = [0], 0
    for line in src.splitlines(keepends=True):
        pos += len(line)
        starts.append(pos)
    return starts


def generate(root: Path, src_root: Path, package: str):
    """All default-tier mutants in the package, plus the skip counts for the mutation map (COV-3)."""
    mutants, skipped, seen = [], {}, set()
    for path in sorted((src_root / package).rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        mod = ".".join(path.relative_to(src_root).with_suffix("").parts)
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        src = path.read_bytes()
        tree = ast.parse(src)
        _parents(tree)
        docstrings = {id(s.value) for s in ast.walk(tree)
                      if isinstance(s, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      for s in s.body[:1] if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)}
        starts = _line_starts(src)
        occ = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.expr) or not hasattr(node, "_parent") or id(node) in docstrings:
                continue
            if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
                continue
            why = _excluded(node)
            for op, repl in _candidates(node):
                if why:
                    skipped[why] = skipped.get(why, 0) + 1
                    continue
                kind, scope, top, inner = _classify(node)
                a = starts[node.lineno - 1] + node.col_offset
                b = starts[node.end_lineno - 1] + node.end_col_offset
                original = src[a:b].decode()
                replacement = ast.unparse(repl)
                key = (mod, scope, op, original, replacement)
                occ[key] = occ.get(key, 0) + 1
                # CI-1: content-based id, stable across line moves and machines
                mid = hashlib.sha1(repr(key + (occ[key],)).encode()).hexdigest()[:12]
                if mid in seen:
                    continue
                seen.add(mid)
                mutants.append(Mutant(
                    id=mid, module=mod, path=rel, lineno=node.lineno, col=node.col_offset,
                    end_lineno=node.end_lineno, end_col=node.end_col_offset, op=op, original=original,
                    replacement=replacement, kind=kind, scope=scope,
                    top_stmt=tree.body.index(top), sub_stmt=[inner.lineno, inner.end_lineno],
                    stmt_lineno=_stmt_line(node)))
    return mutants, skipped


def mutated_source(m: dict, src: bytes, probe: bool) -> bytes:
    """The project file with mutant m spliced in; optionally wrapped in the activation probe (VER-5)."""
    starts = _line_starts(src)
    a = starts[m["lineno"] - 1] + m["col"]
    b = starts[m["end_lineno"] - 1] + m["end_col"]
    pad = "\n" * (m["end_lineno"] - m["lineno"])  # keep every later line where it was
    expr = f"({m['replacement']}{pad})"
    if probe:
        # the probe fires *before* the mutated expression is evaluated: a mutant that raises is still activated
        expr = f'("{PROBE_SENTINEL}"() or {expr})'
    return src[:a] + expr.encode() + src[b:]


def compile_quiet(src: bytes, filename: str) -> CodeType:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "'str' object is not callable" from the probe call; suites run -W error
        return compile(src, filename, "exec", dont_inherit=True)


def inject_probe(code: CodeType, probe) -> CodeType:
    """Replace the sentinel constant with the probe object: no name a test can reach (VER-5/VER-6)."""
    consts = []
    for c in code.co_consts:
        if type(c) is str and c == PROBE_SENTINEL:
            consts.append(probe)
        elif isinstance(c, CodeType):
            consts.append(inject_probe(c, probe))
        else:
            consts.append(c)
    return code.replace(co_consts=tuple(consts))


def syntax_ok(m: dict, root: Path) -> bool:
    """QUA-3 (syntax only): the splice must compile, with and without the probe."""
    src = (root / m["path"]).read_bytes()
    try:
        compile_quiet(mutated_source(m, src, probe=False), m["path"])
        compile_quiet(mutated_source(m, src, probe=True), m["path"])
        return True
    except SyntaxError:
        return False


def dedupe_key(m: dict, root: Path):
    """QUA-5 (simplified): two mutants that compile to identical module code are duplicates."""
    src = (root / m["path"]).read_bytes()
    code = compile_quiet(mutated_source(m, src, probe=False), m["path"])
    return (m["path"], hashlib.sha1(_code_fingerprint(code).encode()).hexdigest())


def _code_fingerprint(code):
    parts = [code.co_code.hex(), repr([c for c in code.co_consts if not isinstance(c, CodeType)]),
             repr(code.co_names)]
    parts += [_code_fingerprint(c) for c in code.co_consts if isinstance(c, CodeType)]
    return "|".join(parts)
