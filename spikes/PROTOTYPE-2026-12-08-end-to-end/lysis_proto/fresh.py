"""PROTOTYPE: fresh-import worker (EXE-1 import-time path, escalation path, confirmations, VER-4/VER-8 re-runs).

    python -m lysis_proto.fresh <spec.json> <result.json>

spec: {proj, mutant|null, files|null, tests|null (ordered), stop_first, dump_after|null}
The mutant is served by an import overlay (never written anywhere, never cached: EXE-4); the mutated module is
imported once before any test is chosen, so an import failure is *unviable* (VER-1, PERF-7).
"""
import faulthandler
import importlib
import importlib.abc
import importlib.util
import json
import os
import sys
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

T0 = time.perf_counter()

import pytest  # noqa: E402

from . import mutate  # noqa: E402
from .plugin import Recorder, summarize  # noqa: E402
from .swap import Probe  # noqa: E402


class MutantLoader(SourceFileLoader):
    def __init__(self, fullname, path, mutant, probe):
        super().__init__(fullname, path)
        self.mutant, self.probe = mutant, probe

    def get_code(self, fullname):
        src = Path(self.path).read_bytes()
        code = mutate.compile_quiet(mutate.mutated_source(self.mutant, src, probe=True), self.path)
        return mutate.inject_probe(code, self.probe)

    def set_data(self, *a, **k):  # never write bytecode for the mutated module
        pass


class Overlay(importlib.abc.MetaPathFinder):
    def __init__(self, mutant, path, probe):
        self.mutant, self.path, self.probe = mutant, path, probe

    def find_spec(self, fullname, path=None, target=None):
        if fullname != self.mutant["module"]:
            return None
        is_pkg = self.path.endswith("__init__.py")
        loader = MutantLoader(fullname, self.path, self.mutant, self.probe)
        return importlib.util.spec_from_file_location(
            fullname, self.path, loader=loader,
            submodule_search_locations=[str(Path(self.path).parent)] if is_pkg else None)


class FreshPlugin(Recorder):
    def __init__(self, tests):
        super().__init__()
        self.tests = tests
        self.t_first = None

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, session, config, items):
        self.collected = [i.nodeid for i in items]
        if self.tests is not None:
            by = {i.nodeid: i for i in items}
            items[:] = [by[t] for t in self.tests if t in by]
        self.t_collected = time.perf_counter() - T0

    def pytest_runtest_logstart(self, nodeid, location):
        if self.t_first is None:
            self.t_first = time.perf_counter() - T0


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    out_path = sys.argv[2]
    proj, m = spec["proj"], spec.get("mutant")
    result = dict(pid=os.getpid())
    if spec.get("dump_after"):
        fh = open(out_path + ".dump", "w")
        faulthandler.dump_traceback_later(spec["dump_after"], exit=False, file=fh)
    probe = None
    if m:
        probe = Probe(None)
        path = str(Path(proj["root"]) / m["path"])
        sys.meta_path.insert(0, Overlay(m, path, probe))
        t = time.perf_counter()
        try:
            if spec.get("import_first", True):  # v16: only for a module the suite itself loads
                importlib.import_module(m["module"])
        except BaseException as e:  # VER-1: the mutated module itself fails to import
            result.update(unviable=f"{type(e).__name__}: {e}"[:300], probe_hits=probe.hits,
                          import_s=time.perf_counter() - t)
            Path(out_path).write_text(json.dumps(result))
            os._exit(0)
        result["import_probe_hits"] = probe.hits
    plugin = FreshPlugin(spec.get("tests"))
    if spec.get("tests") is not None and not spec["tests"] and not spec.get("collect_only"):
        result.update(results={}, collected=[], ran=[])
        result["probe_hits"] = probe.hits if probe else 0
        Path(out_path).write_text(json.dumps(result))
        os._exit(0)
    args = proj["pytest_args"] + ["-q", "-p", "no:randomly"]
    if spec.get("stop_first"):
        args.append("-x")
    if spec.get("collect_only"):
        args.append("--collect-only")
        plugin.tests = None
    args += spec.get("files") or proj["testpaths"]
    rc = pytest.main(args, plugins=[plugin])
    result.update(rc=int(rc), results=summarize(plugin.reports), collected=plugin.collected,
                  collect_errors=plugin.collect_errors,
                  ran=list(dict.fromkeys(r[0] for r in plugin.reports)),
                  probe_hits=probe.hits if probe else 0,
                  t_collected=getattr(plugin, "t_collected", None), t_first_test=plugin.t_first,
                  wall=time.perf_counter() - T0,
                  modules_under_test=bool(m) and sys.modules.get(m["module"]) is not None)
    Path(out_path).write_text(json.dumps(result))
    os._exit(0)


if __name__ == "__main__":
    main()
