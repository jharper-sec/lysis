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
