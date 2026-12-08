"""PROTOTYPE (throwaway): the fresh-import worker, one process per run.

  python -B -P fresh.py <spec.json>

spec:
  project, src, targets [prefixes], excludes [prefixes]
  collect     pytest arguments: paths to collect plus the project's options (-m, --deselect, -p ...)
  order       list of node ids to run, in this order; null = every collected test in collection order
  stop_first  stop at the first failing test
  mutant      {"id", "module"} or null. The mutant is applied BEFORE import, as plain code plus an
              activation probe (VER-5) next to the mutated node: import-time code cannot be switched
              in process, so this is EXE-1's fresh-import path.
  reach       record per-test reach (sys.monitoring PY_START): which code objects run in which context
  out         result file (JSON)

Reach contexts (reach mode only):
  pre               outside any module collection and any test: conftest imports, plugin set-up,
                    session start
  collect:<file>    while pytest collects (imports) one test module: module-level parametrize lists,
                    test data built at import
  fix:<key>         a fixture's set-up (any scope), key = "<scope>:<baseid>::<name>"
  test:<nodeid>     the test call, its teardown, and anything not inside a fixture set-up
Module and class bodies (`<module>`, class-body code objects) are recorded too but flagged, since the
supervisor handles import-time data flow statically.
"""
import importlib.machinery as mach
import json
import os
import sys
import time

T0 = time.perf_counter()


def main():
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    if sys.pycache_prefix is None:
        sys.dont_write_bytecode = True     # with -X pycache_prefix (EXE-4) bytecode goes to lysis's cache
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, here)
    from lysis_spike.switch import SWITCH
    from lysis_spike.mutate import _bind_switch
    from lysis_spike.probe import ProbeApplier
    import ast

    out = {"pid": os.getpid()}
    mut = spec.get("mutant")
    loaded = {}

    if mut:
        class MutLoader(mach.SourceFileLoader):
            def get_code(self, fullname):
                src = self.get_data(self.path).decode("utf-8")
                ap = ProbeApplier(fullname, mut["id"])
                tree = ap.visit(ast.parse(src, self.path))
                if ap.found is None:
                    loaded["error"] = "mutant not found"
                    return compile(src, self.path, "exec", dont_inherit=True)
                ast.fix_missing_locations(tree)
                loaded["loaded"] = loaded.get("loaded", 0) + 1
                return _bind_switch(compile(tree, self.path, "exec", dont_inherit=True), SWITCH)

        class MutFinder:
            def find_spec(self, name, path=None, target=None):
                if name != mut["module"]:
                    return None
                s = mach.PathFinder.find_spec(name, path)
                if s is None or not (s.origin or "").endswith(".py"):
                    return None
                s.loader = MutLoader(name, s.origin)
                return s

        finder = MutFinder()
        sys.meta_path.insert(0, finder)

    sys.path.insert(0, os.path.join(spec["project"], spec["src"]))

    # ---- reach recording -------------------------------------------------------------------------
    reach = None
    if spec.get("reach"):
        mon = sys.monitoring
        TOOL = 4
        mon.use_tool_id(TOOL, "lysis-reach")
        codes = {}      # id(code) -> int index into keep (code objects kept alive by `keep`)
        keep = []
        ctx_sets = {}   # context -> set(code key)
        cur = {"ctx": "pre"}
        DISABLE = mon.DISABLE
        prefixes = tuple(spec["targets"])

        def cb(code, offset):
            k = codes.get(id(code))
            if k is None:
                k = codes[id(code)] = len(keep)
                keep.append(code)
            ctx_sets.setdefault(cur["ctx"], set()).add(k)
            return DISABLE

        mon.register_callback(TOOL, mon.events.PY_START, cb)
        mon.set_events(TOOL, mon.events.PY_START)

        def switch_ctx(c):
            cur["ctx"] = c
            mon.restart_events()

        reach = {"ctx": ctx_sets, "codes": codes, "keep": keep}

    import pytest

    results = []
    logged = []
    collect_errors = []
    fixture_closure = {}
    ctx_stack = []

    def fkey(fd):
        return f"{fd.scope}:{fd.baseid}::{fd.argname}"

    class Plugin:
        if reach is not None:
            @pytest.hookimpl(wrapper=True)
            def pytest_make_collect_report(self, collector):
                if isinstance(collector, pytest.Module):
                    prev = cur["ctx"]
                    switch_ctx("collect:" + os.path.relpath(str(collector.path), spec["project"]).replace("\\", "/"))
                    try:
                        return (yield)
                    finally:
                        switch_ctx(prev)
                return (yield)

            @pytest.hookimpl(wrapper=True)
            def pytest_fixture_setup(self, fixturedef, request):
                prev = cur["ctx"]
                switch_ctx("fix:" + fkey(fixturedef))
                try:
                    return (yield)
                finally:
                    switch_ctx(prev)

        def pytest_collectreport(self, report):
            if report.failed:
                collect_errors.append(f"{report.nodeid}: {str(report.longrepr)[-300:]}")

        def pytest_runtest_logreport(self, report):
            if report.failed:
                logged.append(report)

        def pytest_runtestloop(self, session):
            t_ready = time.perf_counter()
            items = {i.nodeid: i for i in session.items}
            out["collected"] = list(items)
            out["collect_errors"] = collect_errors[:]
            out["ready"] = t_ready - T0
            order = spec.get("order")
            run = list(items) if order is None else [n for n in order if n in items]
            out["missing"] = [] if order is None else [n for n in order if n not in items]
            for i, nid in enumerate(run):
                item = items[nid]
                nxt = items[run[i + 1]] if i + 1 < len(run) else None
                logged.clear()
                if reach is not None:
                    n2d = getattr(getattr(item, "_fixtureinfo", None), "name2fixturedefs", {}) or {}
                    fixture_closure[nid] = sorted({fkey(d[-1]) for n, d in n2d.items() if d and n in item.fixturenames})
                    switch_ctx("test:" + nid)
                t = time.perf_counter()
                item.ihook.pytest_runtest_protocol(item=item, nextitem=nxt)
                dt = time.perf_counter() - t
                if reach is not None:
                    switch_ctx("pre")
                r = {"nid": nid, "dur": round(dt, 5)}
                if logged:
                    rep = logged[0]
                    lr = rep.longrepr
                    msg = getattr(getattr(lr, "reprcrash", None), "message", None) or str(lr)[-300:]
                    r.update(ok=False, when=rep.when, msg=(msg.splitlines() or [""])[0][:200],
                             sub=type(rep).__name__ == "SubtestReport")
                else:
                    r["ok"] = True
                results.append(r)
                if logged and spec.get("stop_first"):
                    break
            out["run_elapsed"] = time.perf_counter() - t_ready
            return True

    args = ["-q", "-p", "no:cacheprovider", "-p", "no:randomly", "--continue-on-collection-errors",
            "--rootdir", spec["project"], "-W", "ignore::pytest.PytestUnknownMarkWarning"] + spec["collect"]
    rc = pytest.main(args, plugins=[Plugin()])
    out["pytest_rc"] = int(rc)
    out["results"] = results
    if mut:
        out["probe_hits"] = SWITCH.hits.get(mut["id"], 0)
        out["mut_loaded"] = loaded.get("loaded", 0)
        out["mut_error"] = loaded.get("error")
        out["mut_in_modules"] = mut["module"] in sys.modules
    if reach is not None:
        sys.monitoring.set_events(4, 0)
        from lysis_spike.probe import code_info
        out["reach"] = {"ctx": {c: sorted(s) for c, s in reach["ctx"].items()},
                        "codes": [code_info(c) for c in reach["keep"]], "fixture_closure": fixture_closure,
                        "modules": sorted(m for m in sys.modules
                                          if any(m == p or m.startswith(p + ".") for p in spec["targets"]))}
    else:
        out["modules"] = sorted(m for m in sys.modules
                                if any(m == p or m.startswith(p + ".") for p in spec["targets"]))
    out["elapsed"] = time.perf_counter() - T0
    with open(spec["out"], "w", encoding="utf-8") as f:
        json.dump(out, f)
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
