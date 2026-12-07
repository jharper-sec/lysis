"""PROTOTYPE (throwaway): activation probe for a mutant applied before import (copied from the code-swap
spike's swap.ProbeApplier), plus code-object facts for the reach map."""
import ast
import inspect

from .mutate import Applier, PLACEHOLDER

FUNC_FLAGS = inspect.CO_OPTIMIZED | inspect.CO_NEWLOCALS


def code_info(c):
    fn = (c.co_flags & FUNC_FLAGS) == FUNC_FLAGS
    kind = "function" if fn else ("module" if c.co_name == "<module>" else "class-body")
    return {"file": c.co_filename, "line": c.co_firstlineno, "qualname": c.co_qualname, "kind": kind,
            "names": sorted(set(c.co_names))}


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
