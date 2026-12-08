"""PROTOTYPE: warm worker (EXE-1 function-body path).

    python -m lysis_proto.warm <cmd_fd> <res_fd> <project.json>

Imports and collects once, runs a warm-up (PERF-1), indexes live functions and freezes the heap, then
serves one command at a time over private pipes (not stdout: pytest captures it).
Commands: baseline (no mutant, optional rerun-each), run (one mutant, VER-3 confirm in place), exit.
"""
import gc
import json
import os
import sys
import time
from pathlib import Path

import pytest

from .plugin import Recorder, summarize, kill_class
from .swap import Probe, Swapper


class _Next:
    """A stand-in `nextitem` whose chain ends at `chain`: teardown_exact() then tears down everything
    below it. Used to end a mutant (keep only the session: PERF-1) or to re-run one test."""

    def __init__(self, chain):
        self._chain = chain

    def listchain(self):
        return self._chain


class WarmPlugin(Recorder):
    def __init__(self, proj, cmd_fd, res_fd):
        super().__init__()
        self.proj = proj
        self.cmd = os.fdopen(cmd_fd, "r", buffering=1)
        self.res = os.fdopen(res_fd, "w", buffering=1)
        self.items = {}
        self.order = []
        self.probe = None
        self.mutant_active = False
        self.t_start = time.perf_counter()

    def send(self, obj):
        self.res.write(json.dumps(obj) + "\n")
        self.res.flush()

    def pytest_collection_finish(self, session):
        self.order = [i.nodeid for i in session.items]
        self.items = {i.nodeid: i for i in session.items}

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session):
        self.session = session
        self.session_next = _Next([session])
        t_collect = time.perf_counter() - self.t_start
        warm = self.warm_up()
        files = [str(p) for p in Path(self.proj["src"]).rglob("*.py")]
        self.swapper = Swapper(files)
        gc.collect()
        n_index = self.swapper.build_index()
        gc.freeze()
        self.send(dict(event="ready", pid=os.getpid(), items=self.order, collect_s=t_collect,
                       warmup=warm, indexed_functions=n_index, collect_errors=self.collect_errors))
        for line in self.cmd:
            msg = json.loads(line)
            op = msg["op"]
            if op == "exit":
                break
            try:
                if op == "baseline":
                    self.send(self.baseline(msg["tests"], msg.get("rerun", False)))
                elif op == "run":
                    self.send(self.run_mutant(msg))
            except BaseException as e:  # a tool error: leave evidence, then die (the supervisor escalates)
                import traceback
                sys.stderr.write(f"lysis warm worker: {type(e).__name__} during {op}\n")
                traceback.print_exc(file=sys.stderr)
                sys.stderr.flush()
                raise
        self.session_teardown_ok = True
        return True

    # ---------------------------------------------------------------- execution primitives
    def run_items(self, ids, stop_first, end_chain=None):
        """Run ids in order with pytest's public protocol; module/class fixtures persist between them,
        everything but the session is torn down at the end."""
        self.reports = []
        end = end_chain or self.session_next
        ran = []
        for i, nid in enumerate(ids):
            item = self.items[nid]
            nxt = self.items[ids[i + 1]] if i + 1 < len(ids) else end
            item.ihook.pytest_runtest_protocol(item=item, nextitem=nxt)
            ran.append(nid)
            if stop_first and any(r[0] == nid and r[2] == "failed" for r in self.reports):
                if i + 1 < len(ids):
                    self._teardown(end)
                break
        return ran, summarize(self.reports)

    def _teardown(self, end):
        try:
            self.session._setupstate.teardown_exact(end)
        except BaseException as e:  # a teardown error belongs to the last test; record it
            self.reports.append(("<boundary>", "teardown", "failed", type(e).__name__, 0.0))

    def warm_up(self):
        """PERF-1: set up every session-scoped fixture, from tests that actually set it up."""
        wanted, chosen = {}, []
        for nid in self.order:
            item = self.items[nid]
            info = getattr(item, "_fixtureinfo", None)
            for name, defs in (info.name2fixturedefs.items() if info else ()):
                if defs and defs[-1].scope == "session" and name not in wanted:
                    wanted[name] = nid
        tried = []
        for name, nid in wanted.items():
            if name in self.session_fixtures_set_up:
                continue
            cands = [n for n in self.order if name in getattr(self.items[n], "fixturenames", ())]
            for cand in cands[:5]:
                tried.append(cand)
                self.run_items([cand], stop_first=False)
                if name in self.session_fixtures_set_up:
                    break
        missing = sorted(set(wanted) - self.session_fixtures_set_up)
        return dict(fixtures=sorted(self.session_fixtures_set_up), not_set_up=missing, tests_run=len(tried))

    def baseline(self, tests, rerun):
        t0 = time.perf_counter()
        if not rerun:
            _, res = self.run_items(tests, stop_first=False)
            return dict(event="baseline", results=res, wall=time.perf_counter() - t0)
        # VER-7a: each test twice in one worker
        first, second = {}, {}
        for nid in tests:
            item = self.items[nid]
            parent = _Next(item.listchain()[:-1])
            self.reports = []
            item.ihook.pytest_runtest_protocol(item=item, nextitem=parent)
            first.update(summarize(self.reports))
            self.reports = []
            item.ihook.pytest_runtest_protocol(item=item, nextitem=self.session_next)
            second.update(summarize(self.reports))
        return dict(event="baseline", first=first, second=second, wall=time.perf_counter() - t0)

    # ---------------------------------------------------------------- one mutant
    def run_mutant(self, msg):
        m, tests = msg["mutant"], msg["tests"]
        filename = str(Path(self.proj["root"]) / m["path"])
        t0 = time.perf_counter()
        self.probe = Probe(self.context)
        self.session_fixture_errors = []
        state = self.swapper.activate(m, filename, self.probe)
        t_swap = time.perf_counter() - t0
        self.mutant_active = True
        try:
            ran, res = self.run_items(tests, stop_first=True)
        finally:
            info = self.swapper.deactivate(state)
            self.mutant_active = False
        hits, sess_hits = self.probe.hits, self.probe.session_fixture_hits
        first_ctx = self.probe.first_ctx
        self.probe = None
        # PERF-1: boundary collection, unraisables attributed to this mutant
        unraisable = []
        old_hook = sys.unraisablehook
        sys.unraisablehook = lambda u: unraisable.append(f"{type(u.exc_value).__name__}: {u.err_msg}")
        tg = time.perf_counter()
        gc.collect()
        t_gc = time.perf_counter() - tg
        sys.unraisablehook = old_hook
        boundary_errors = [r for r in self.reports if r[0] == "<boundary>"]

        failed = [nid for nid in ran if res.get(nid, {}).get("outcome") == "failed"]
        out = dict(event="result", id=m["id"], ran=ran, results=res, probe_hits=hits,
                   session_fixture_hits=sess_hits, first_ctx=first_ctx, reach=state["reach"],
                   changed_code=state["changed"], swap=info, unraisable=unraisable, gc_s=t_gc,
                   swap_s=t_swap, boundary_errors=boundary_errors,
                   session_fixture_errors=list(self.session_fixture_errors))
        recycle = []
        if sess_hits:
            recycle.append("activated in session-fixture set-up")
        if self.session_fixture_errors:
            recycle.append("session-fixture set-up raised under the mutant")
        if failed:
            killer = failed[0]
            out["killer"] = killer
            out["kill"] = kill_class(res[killer]["exc"])
            # VER-3: the killing test must pass with no mutant, in this worker's state
            _, conf = self.run_items([killer], stop_first=False)
            out["confirm"] = conf.get(killer, {}).get("outcome")
            if out["confirm"] != "passed":
                recycle.append("kill not confirmed in place (state may be contaminated)")
        out["recycle"] = recycle
        out["wall"] = time.perf_counter() - t0
        return out


def main():
    cmd_fd, res_fd, proj_file = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
    proj = json.loads(Path(proj_file).read_text())
    plugin = WarmPlugin(proj, cmd_fd, res_fd)
    args = proj["pytest_args"] + ["-q", "-p", "no:randomly"] + proj["testpaths"]
    rc = pytest.main(args, plugins=[plugin])
    os._exit(0 if getattr(plugin, "session_teardown_ok", False) else 3)


if __name__ == "__main__":
    main()
