"""PROTOTYPE: PERF-2 coverage run with sys.monitoring (first hit per code location per context).

    python -m lysis_proto.cov <project.json> <out.json>

Contexts: "session" (start-up and conftest imports), "collect" (per collected module), and per test the
innermost of: a fixture set-up (with its scope) or the test's own setup/call/teardown.
Records lines hit in the project's source, and code objects executed (with the names they read, for PERF-7).
"""
import json
import sys
import time
from pathlib import Path

T0 = time.perf_counter()
proj = json.loads(Path(sys.argv[1]).read_text())
ROOTS = (str(Path(proj["src"]).resolve()) + "/", str((Path(proj["root"]) / "tests").resolve()) + "/")

M = sys.monitoring
TOOL = 4
M.use_tool_id(TOOL, "lysis")
DISABLE = M.DISABLE

ctx_key = ["session", "", ""]
contexts = {}          # ctx -> {"lines": {file: set}, "codes": set}
code_names = {}        # code key -> names read
tracked = {}


def _cur():
    k = "|".join(ctx_key)
    c = contexts.get(k)
    if c is None:
        c = contexts[k] = {"lines": {}, "codes": set()}
    return c


CUR = [_cur()]


def _tracked(fn):
    t = tracked.get(fn)
    if t is None:
        t = tracked[fn] = fn.startswith(ROOTS)
    return t


def on_line(code, line):
    fn = code.co_filename
    if not _tracked(fn):
        return DISABLE
    CUR[0]["lines"].setdefault(fn, set()).add(line)
    return DISABLE


def on_start(code, offset):
    fn = code.co_filename
    if not _tracked(fn):
        return DISABLE
    key = f"{fn}|{code.co_qualname}|{code.co_firstlineno}"
    CUR[0]["codes"].add(key)
    if key not in code_names:
        code_names[key] = [list(code.co_names), code.co_flags]
    return DISABLE


M.register_callback(TOOL, M.events.LINE, on_line)
M.register_callback(TOOL, M.events.PY_START, on_start)
M.set_events(TOOL, M.events.LINE | M.events.PY_START)

import pytest  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lysis_proto.plugin import Recorder, summarize  # noqa: E402


class CovPlugin(Recorder):
    def on_context_change(self):
        if self.ctx_stack:
            kind, scope, name = self.ctx_stack[-1]
            test = self.current_test[0] if self.current_test else ""
            new = ["fixture", f"{scope}:{name}", test]
        elif self.current_test:
            new = ["test", self.current_test[1], self.current_test[0]]
        elif self._collecting:
            new = ["collect", "", self._collecting]
        else:
            new = ["session", "", ""]
        if new != ctx_key:
            ctx_key[:] = new
            CUR[0] = _cur()
            M.restart_events()

    _collecting = None

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector):
        prev = self._collecting
        if isinstance(collector, pytest.Module):
            self._collecting = collector.nodeid
            self.on_context_change()
        try:
            return (yield)
        finally:
            self._collecting = prev
            self.on_context_change()

    def pytest_collection_finish(self, session):
        self.collected = [i.nodeid for i in session.items]


plugin = CovPlugin()
args = proj["pytest_args"] + ["-q", "-p", "no:randomly"] + proj["testpaths"]
rc = pytest.main(args, plugins=[plugin])
M.set_events(TOOL, 0)
out = dict(rc=int(rc), wall=time.perf_counter() - T0, collected=plugin.collected,
           results=summarize(plugin.reports), code_names=code_names,
           contexts={k: {"lines": {f: sorted(v) for f, v in c["lines"].items()}, "codes": sorted(c["codes"])}
                     for k, c in contexts.items()})
Path(sys.argv[2]).write_text(json.dumps(out))
