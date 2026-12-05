"""PROTOTYPE (throwaway): mutant generation + schemata instrumentation in one AST pass.

Every mutated expression becomes, in place, inside the original function body:

    (<mutant> if SWITCH.id == "<mutant id>" and SWITCH.hit("<mutant id>") else <original>)

where SWITCH is not a name at all: the AST references a placeholder string constant,
and after compile() the placeholder is replaced in co_consts by the real switch object.
So: no wrapper functions, no generated names in the module namespace, original
function objects, original line numbers, original __file__.
"""
import ast
import copy
import hashlib
import types
from dataclasses import dataclass, asdict

PLACEHOLDER = "__lysis_switch__7c1e9b__"

BIN_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
CMP_BOUNDARY = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
                ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}
CMP_NEGATE = {ast.Lt: ast.GtE, ast.LtE: ast.Gt, ast.Gt: ast.LtE, ast.GtE: ast.Lt}


@dataclass
class Mutant:
    id: str
    module: str
    scope: str
    region: str  # "runtime" (inside a function body) | "import-time"
    op: str
    line: int
    before: str
    after: str

    def as_dict(self):
        return asdict(self)


def _sw(attr):
    return ast.Attribute(value=ast.Constant(PLACEHOLDER), attr=attr, ctx=ast.Load())


def _switch_test(mid):
    eq = ast.Compare(left=_sw("id"), ops=[ast.Eq()], comparators=[ast.Constant(mid)])
    hit = ast.Call(func=_sw("hit"), args=[ast.Constant(mid)], keywords=[])
    return ast.BoolOp(op=ast.And(), values=[eq, hit])


def _is_none(n):
    return isinstance(n, ast.Constant) and n.value is None


class Instrumenter(ast.NodeTransformer):
    def __init__(self, module):
        self.module = module
        self.scope = []
        self.region = ["import-time"]
        self.mutants = []
        self._seen = {}

    # ---- ids -------------------------------------------------------------
    def _new(self, node, op, before, after):
        scope = ".".join(self.scope) or "<module>"
        key = (scope, op, before, after)
        n = self._seen.get(key, 0)
        self._seen[key] = n + 1
        # Content-based: survives line shifts and unrelated edits (CI-1).
        raw = f"{self.module}|{scope}|{op}|{before}|{after}|{n}"
        mid = hashlib.sha256(raw.encode()).hexdigest()[:10]
        self.mutants.append(Mutant(mid, self.module, scope, self.region[-1], op,
                                   node.lineno, before, after))
        return mid

    def _wrap(self, orig, node, variants):
        """variants: [(op, display_node_from_original, runnable_node_with_instrumented_children)]"""
        before = ast.unparse(orig)
        for op, disp, run in variants:
            mid = self._new(orig, op, before, ast.unparse(disp))
            node = ast.copy_location(ast.IfExp(test=_switch_test(mid), body=run, orelse=node), orig)
        return node

    # ---- scoping / regions ----------------------------------------------
    def _body(self, stmts):
        out = []
        for s in stmts:
            r = self.visit(s)
            if r is not None:
                out.extend(r if isinstance(r, list) else [r])
        return out

    def visit_FunctionDef(self, node):
        # Decorators and defaults run at definition time -> enclosing (usually import-time) region.
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        node.args.defaults = [self.visit(d) for d in node.args.defaults]
        node.args.kw_defaults = [d if d is None else self.visit(d) for d in node.args.kw_defaults]
        self.scope.append(node.name)
        self.region.append("runtime")
        node.body = self._body(node.body)
        self.region.pop()
        self.scope.pop()
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        node.bases = [self.visit(b) for b in node.bases]
        self.scope.append(node.name)
        node.body = self._body(node.body)
        self.scope.pop()
        return node

    def visit_Lambda(self, node):
        node.args.defaults = [self.visit(d) for d in node.args.defaults]
        self.scope.append("<lambda>")
        self.region.append("runtime")
        node.body = self.visit(node.body)
        self.region.pop()
        self.scope.pop()
        return node

    def visit_AnnAssign(self, node):
        if node.value is not None:
            node.value = self.visit(node.value)
        return node  # never mutate annotations

    def visit_arg(self, node):
        return node

    # ---- operators -------------------------------------------------------
    def visit_BinOp(self, node):
        orig = copy.deepcopy(node)
        self.generic_visit(node)
        v = []
        if type(node.op) in BIN_SWAP:
            new = BIN_SWAP[type(node.op)]
            disp, run = copy.copy(orig), copy.copy(node)
            disp.op = run.op = new()
            v.append(("arithmetic", disp, run))
        return self._wrap(orig, node, v)

    def visit_Compare(self, node):
        orig = copy.deepcopy(node)
        self.generic_visit(node)
        v = []
        if len(node.ops) == 1:
            t = type(node.ops[0])
            for table, name in ((CMP_BOUNDARY, "compare-boundary"), (CMP_NEGATE, "compare-negate")):
                if t in table:
                    disp, run = copy.copy(orig), copy.copy(node)
                    disp.ops = [table[t]()]
                    run.ops = [table[t]()]
                    v.append((name, disp, run))
            # Python-specific (QUA-2): `x is not None` -> truthiness, `x is None` -> `not x`.
            if t is ast.IsNot and _is_none(node.comparators[0]):
                v.append(("none-check->truthiness", orig.left, node.left))
            if t is ast.Is and _is_none(node.comparators[0]):
                v.append(("none-check->truthiness",
                          ast.UnaryOp(ast.Not(), orig.left), ast.UnaryOp(ast.Not(), node.left)))
        return self._wrap(orig, node, v)

    def visit_BoolOp(self, node):
        orig = copy.deepcopy(node)
        self.generic_visit(node)
        new = ast.Or if isinstance(node.op, ast.And) else ast.And
        disp, run = copy.copy(orig), copy.copy(node)
        disp.op = run.op = new()
        return self._wrap(orig, node, [("boolean", disp, run)])

    def visit_Constant(self, node):
        if type(node.value) in (int, float):
            orig = copy.deepcopy(node)
            new = node.value + 1
            return self._wrap(orig, node, [("number", ast.Constant(new), ast.Constant(new))])
        return node

    def visit_AugAssign(self, node):
        orig = copy.deepcopy(node)
        self.generic_visit(node)
        if type(node.op) in (ast.Add, ast.Sub):
            new = ast.Sub if isinstance(node.op, ast.Add) else ast.Add
            disp, run = copy.copy(orig), copy.copy(node)
            disp.op = run.op = new()
            mid = self._new(orig, "augmented-assign", ast.unparse(orig), ast.unparse(disp))
            return ast.copy_location(ast.If(test=_switch_test(mid), body=[run], orelse=[node]), orig)
        return node


def _bind_switch(code, switch):
    consts = tuple(
        switch if (type(c) is str and c == PLACEHOLDER)
        else _bind_switch(c, switch) if isinstance(c, types.CodeType)
        else c
        for c in code.co_consts
    )
    return code.replace(co_consts=consts)


def instrument(source, module, filename, switch):
    tree = ast.parse(source, filename)
    ins = Instrumenter(module)
    tree = ins.visit(tree)
    ast.fix_missing_locations(tree)
    code = compile(tree, filename, "exec", dont_inherit=True)
    return _bind_switch(code, switch), ins.mutants


def list_mutants(source, module):
    ins = Instrumenter(module)
    ins.visit(ast.parse(source))
    return ins.mutants


# ---- stateful-suites spike: plain-source mutants for the uninstrumented oracle (c') --------------
class Applier(Instrumenter):
    """Same traversal as Instrumenter (so the same content-based ids), but applies ONE mutant as
    plain code and remembers the original node, so the mutant can also be spliced into the source
    text. No switch, no guards: what a source-rewriting tool would run."""

    def __init__(self, module, target):
        super().__init__(module)
        self.target = target
        self.found = None

    def _wrap(self, orig, node, variants):
        before = ast.unparse(orig)
        out = node
        for op, disp, run in variants:
            mid = self._new(orig, op, before, ast.unparse(disp))
            if mid == self.target:
                self.found = (orig, op, disp)
                out = ast.copy_location(run, orig)
        return out

    def visit_AugAssign(self, node):
        orig = copy.deepcopy(node)
        self.generic_visit(node)
        if type(node.op) in (ast.Add, ast.Sub):
            new = ast.Sub if isinstance(node.op, ast.Add) else ast.Add
            disp, run = copy.copy(orig), copy.copy(node)
            disp.op = run.op = new()
            mid = self._new(orig, "augmented-assign", ast.unparse(orig), ast.unparse(disp))
            if mid == self.target:
                self.found = (orig, "augmented-assign", disp)
                return run
        return node


class _Flatten(ast.NodeTransformer):
    """For comparison only: `a and (b and c)` == `a and b and c` (and/or are associative)."""
    def visit_BoolOp(self, node):
        self.generic_visit(node)
        vals = []
        for v in node.values:
            vals.extend(v.values if isinstance(v, ast.BoolOp) and type(v.op) is type(node.op) else [v])
        node.values = vals
        return node


SYM = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.Lt: "<", ast.LtE: "<=",
       ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!="}


def _offsets(src_bytes):
    starts = [0]
    for i, b in enumerate(src_bytes):
        if b == 10:
            starts.append(i + 1)
    return lambda line, col: starts[line - 1] + col


def _sub_token(gap, old, new):
    import re
    pat = {"+": r"(?<![+*/=<>!-])\+(?![+=])", "-": r"(?<![+*/=<>!-])-(?![-=>])",
           "*": r"(?<!\*)\*(?![*=])", "/": r"(?<!/)/(?![/=])",
           "<": r"(?<![<>=!])<(?![<=])", ">": r"(?<![<>=!-])>(?![>=])",
           "<=": r"<=", ">=": r">=", "==": r"==", "!=": r"!=", "+=": r"\+=", "-=": r"-=",
           "and": r"\band\b", "or": r"\bor\b"}[old]
    m = re.search(pat, gap)
    if not m:
        raise ValueError(f"token {old!r} not found in {gap!r}")
    return gap[:m.start()] + new + gap[m.end():]


def mutated_source(source, module, target):
    """Return (new_source, info) with exactly mutant `target` written as plain source. Text outside
    the mutated operator/literal is untouched (same line numbers, comments, formatting). The
    result is verified against the AST-level application; a mismatch raises."""
    tree = ast.parse(source)
    ap = Applier(module, target)
    applied = ap.visit(copy.deepcopy(tree))
    ast.fix_missing_locations(applied)
    if ap.found is None:
        raise KeyError(f"mutant {target} not found in {module}")
    orig, op, disp = ap.found
    b = source.encode("utf-8")
    off = _offsets(b)

    def span(n):
        return off(n.lineno, n.col_offset), off(n.end_lineno, n.end_col_offset)

    def splice_gap(a_node, b_node, old, new, text):
        s, _ = span(b_node)
        _, e = span(a_node)
        gap = text[e:s].decode("utf-8")
        return text[:e] + _sub_token(gap, old, new).encode("utf-8") + text[s:]

    if op == "arithmetic":
        new = splice_gap(orig.left, orig.right, SYM[type(orig.op)], SYM[type(disp.op)], b)
    elif op in ("compare-boundary", "compare-negate"):
        new = splice_gap(orig.left, orig.comparators[0], SYM[type(orig.ops[0])], SYM[type(disp.ops[0])], b)
    elif op == "boolean":
        old_w, new_w = ("and", "or ") if isinstance(orig.op, ast.And) else ("or", "and")
        new = b
        # right to left so earlier offsets stay valid
        for left, right in reversed(list(zip(orig.values, orig.values[1:]))):
            new = splice_gap(left, right, old_w, new_w.strip(), new)
        # and/or differ in precedence: parenthesise the mutated expression (`a and b or c`)
        s, e = span(orig)
        e += len(new) - len(b)
        new = new[:s] + b"(" + new[s:e] + b")" + new[e:]
    elif op == "augmented-assign":
        new = splice_gap(orig.target, orig.value, SYM[type(orig.op)] + "=", SYM[type(disp.op)] + "=", b)
    elif op == "number":
        s, e = span(orig)
        new = b[:s] + repr(disp.value).encode() + b[e:]
    elif op == "none-check->truthiness":
        s, e = span(orig)
        ls, le = span(orig.left)
        left = b[ls:le].decode("utf-8")
        lost = b[s:e].count(b"\n") - left.count("\n")
        text = (f"({left}" if isinstance(orig.ops[0], ast.IsNot) else f"(not ({left})") + "\n" * lost + ")"
        new = b[:s] + text.encode("utf-8") + b[e:]
    else:
        raise ValueError(op)
    out = new.decode("utf-8")
    if ast.dump(_Flatten().visit(ast.parse(out))) != ast.dump(_Flatten().visit(applied)):
        raise ValueError(f"splice of {target} ({op}) does not match the AST-level mutant")
    if out.count("\n") != source.count("\n"):
        raise ValueError(f"splice of {target} changed the line count")
    return out, {"op": op, "line": orig.lineno}
