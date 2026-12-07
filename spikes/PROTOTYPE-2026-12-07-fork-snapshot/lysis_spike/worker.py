"""PROTOTYPE (throwaway): fresh-import worker and fork-snapshot zygote (Linux).

  python -B -P worker.py <spec.json>                   fresh: one run in a new interpreter, then exit
  python -B -P worker.py <spec.json> --zygote <R> <W>  zygote: start a run, pause at the fork point, serve forks

spec (fresh; for a zygote, the template its children start from):
  project, src, targets   the project, its import root, the package prefixes under test
  collect                 pytest arguments (paths + the project's options)
  order                   node ids to run, in this order (null = every collected test)
  stop_first              stop at the first failing test
  mutant                  {"id", "module"} or null; applied BEFORE import as plain code plus an activation probe
                          (VER-5), served by a sys.meta_path finder: EXE-1's fresh-import path
  reach                   (fresh only) record per-context reach with sys.monitoring, as in the import-time spike
  out                     result file (JSON)
  zygote_module           (zygote only) see below
  zlog                    (zygote only) the zygote's own log path, so a child can tell inherited log fds apart
  deep                    (zygote only) the deep design, below

The zygote runs exactly the start-up a fresh worker runs (interpreter, pytest, plugins, initial conftests, session
start) and stops at the FORK POINT: the first import of `zygote_module`, or the start of collection
(pytest_collection) if that comes first. A zygote with zygote_module = null forks at collection and can serve any
module not yet imported there; a module that a conftest or plugin imports needs a zygote of its own, paused inside
that import. At the fork point the zygote writes {"ready": {...}} on <W> and then reads requests (JSON lines) on <R>:
  {"key", "spec": {collect_files, order, stop_first, mutant, out, tmp, log}, "priv": true}
For each it forks; the parent answers {"key", "pid"} and, when the child exits, {"key", "pid", "exit"}.
The child continues the paused run as that request: it serves the mutated module (or the original when mutant is
null) at its import, narrows collection to collect_files (config.args), runs `order`. With priv, the child first
makes inherited output private (EXE-2): fds that point at the zygote's log are pointed at the child's log, and
unlinked temporary files (pytest's global capture files) are replaced by private ones at the same fd number.
EOF on <R> stops the zygote after its children exit.

Deep zygote (deep = true): the zygote collects the WHOLE suite and its fork point is the first import of
zygote_module wherever it happens (usually while a test module is being collected), or the start of the test loop if
collection never imports it. Everything imported and collected before that point is shared. The child does not
narrow config.args (collection has started); it skips the unselected test files in the rest of collection through
the public pytest_ignore_collect hook. Its collected set is therefore the files collected before the fork point plus
the selected files.
"""
import importlib.machinery as mach
import json
import os
import select
import sys
import time

T0 = time.perf_counter()
MARKS = {}


def mark(k):
    MARKS.setdefault(k, round(time.perf_counter() - T0, 4))


def fd_table():
    out = {}
    for fd in os.listdir("/proc/self/fd"):
        try:
            out[int(fd)] = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            pass
    return out


def rss_kb():
    # closed explicitly: the first version leaked this file object, every child inherited it, and its
    # ResourceWarning failed the first test of a suite run with filterwarnings=error (dateutil)
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return None


def main():
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    zyg = None
    if len(sys.argv) > 2 and sys.argv[2] == "--zygote":
        zyg = {"R": int(sys.argv[3]), "W": int(sys.argv[4]), "module": spec.get("zygote_module"),
               "deep": bool(spec.get("deep"))}
    sys.dont_write_bytecode = True
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, here)
    from lysis_spike.switch import SWITCH
    from lysis_spike.mutate import _bind_switch
    from lysis_spike.probe import ProbeApplier
    import ast

    out = {"pid": os.getpid(), "mode": "zygote-child" if zyg else "fresh"}
    st = {"mut": spec.get("mutant"), "forked": False, "collect_files": None, "config": None, "fork": None}
    loaded = {}

    def send(obj):
        os.write(zyg["W"], (json.dumps(obj) + "\n").encode())

    # ---- the fork point ------------------------------------------------------------------------------------
    def fork_point(point):
        """Called in the zygote at the fork point. Returns only in a child, already set up for its request."""
        global T0
        import threading
        st["forked"] = True
        capman = st["config"].pluginmanager.getplugin("capturemanager") if st["config"] else None
        gc_ = getattr(capman, "_global_capturing", None)
        info = {"point": point, "t": round(time.perf_counter() - T0, 4), "marks": dict(MARKS),
                "threads": [t.name for t in threading.enumerate()], "tasks": len(os.listdir("/proc/self/task")),
                "fds": fd_table(), "rss_kb": rss_kb(),
                "capture": getattr(gc_, "_state", None),
                "targets_loaded": sorted(m for m in sys.modules
                                         if any(m == p or m.startswith(p + ".") for p in spec["targets"])),
                "modules_loaded": len(sys.modules)}
        sys.stdout.flush()
        sys.stderr.flush()
        send({"ready": info})
        R, W = zyg["R"], zyg["W"]
        buf = b""
        kids = {}
        while True:
            r, _, _ = select.select([R], [], [], 0.02)
            if r:
                data = os.read(R, 1 << 16)
                if not data:                      # supervisor closed the channel: drain and stop
                    while kids:
                        pid, status = os.waitpid(-1, 0)
                        k = kids.pop(pid, None)
                        send({"key": k, "pid": pid, "exit": os.waitstatus_to_exitcode(status)})
                    os._exit(0)
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    req = json.loads(line)
                    t_fork = time.perf_counter()
                    pid = os.fork()
                    if pid == 0:
                        os.close(R)
                        os.close(W)
                        T0 = t_fork
                        MARKS.clear()
                        return child_setup(req, info)
                    kids[pid] = req["key"]
                    send({"key": req["key"], "pid": pid, "fork_ms": round(1000 * (time.perf_counter() - t_fork), 3)})
            while kids:
                pid, status = os.waitpid(-1, os.WNOHANG)
                if pid == 0:
                    break
                k = kids.pop(pid, None)
                send({"key": k, "pid": pid, "exit": os.waitstatus_to_exitcode(status)})

    def child_setup(req, info):
        import tempfile
        os.setpgid(0, 0)                          # own process group: the supervisor kills the tree on timeout
        rs = req["spec"]
        spec.update(rs)
        st["mut"] = rs.get("mutant")
        st["collect_files"] = rs.get("collect_files")
        st["all_files"] = set(rs.get("all_files") or ())
        os.environ["TMPDIR"] = rs["tmp"]
        tempfile.tempdir = None
        logfd = os.open(rs["log"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        actions = []
        if req.get("priv", True):
            for fd, tgt in sorted(fd_table().items()):
                if fd == logfd:
                    continue
                if tgt == spec.get("zlog"):
                    os.dup2(logfd, fd)
                    actions.append([fd, "log"])
                elif tgt.endswith(" (deleted)"):
                    nfd = os.open(rs["tmp"], os.O_TMPFILE | os.O_RDWR, 0o600)
                    os.dup2(nfd, fd)
                    os.close(nfd)
                    actions.append([fd, "tmpfile"])
                elif tgt.startswith(("socket:", "anon_inode:")):
                    actions.append([fd, "kept " + tgt.split(":")[0]])
        out["fork"] = {"point": info["point"], "zygote_t": info["t"], "priv": actions if req.get("priv", True) else None}
        mark("child_setup")

    # ---- mutant served before import -----------------------------------------------------------------------
    class MutLoader(mach.SourceFileLoader):
        def get_code(self, fullname):
            src = self.get_data(self.path).decode("utf-8")
            mut = st["mut"]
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
            if zyg and not st["forked"] and name == zyg["module"]:
                fork_point("import:" + name)      # returns in a child only
            mut = st["mut"]
            if not mut or name != mut["module"]:
                return None
            mark("t_mod")
            s = mach.PathFinder.find_spec(name, path)
            if s is None or not (s.origin or "").endswith(".py"):
                return None
            s.loader = MutLoader(name, s.origin)
            return s

    sys.meta_path.insert(0, MutFinder())
    sys.path.insert(0, os.path.join(spec["project"], spec["src"]))

    # ---- reach recording (fresh only; unchanged from the import-time spike) ---------------------------------
    reach = None
    cur = {"ctx": "pre"}
    if spec.get("reach"):
        mon = sys.monitoring
        TOOL = 4
        mon.use_tool_id(TOOL, "lysis-reach")
        codes = {}
        keep = []
        ctx_sets = {}
        DISABLE = mon.DISABLE

        def cb(code, offset):
            k = codes.get(id(code))
            if k is None:
                k = codes[id(code)] = len(keep)
                keep.append(code)
            ctx_sets.setdefault(cur["ctx"], set()).add(k)
            return DISABLE

        mon.register_callback(TOOL, mon.events.PY_START, cb)
        mon.set_events(TOOL, mon.events.PY_START)
        reach = {"ctx": ctx_sets, "codes": codes, "keep": keep}

    def switch_ctx(c):
        cur["ctx"] = c
        sys.monitoring.restart_events()

    import pytest
    mark("t_pytest")

    results = []
    logged = []
    collect_errors = []
    fixture_closure = {}

    def fkey(fd):
        return f"{fd.scope}:{fd.baseid}::{fd.argname}"

    class Plugin:
        @pytest.hookimpl(wrapper=True)
        def pytest_load_initial_conftests(self, early_config, parser, args):
            st["config"] = early_config
            mark("t_conftest")
            try:
                return (yield)
            finally:
                mark("t_conftest_end")

        @pytest.hookimpl(tryfirst=True)
        def pytest_collection(self, session):
            mark("t_collection")
            if zyg and not zyg["deep"] and not st["forked"]:
                fork_point("collection")          # returns in a child only
            if st["collect_files"] is not None and not (zyg and zyg["deep"]):
                session.config.args = list(st["collect_files"])

        def pytest_ignore_collect(self, collection_path, config):
            if zyg and zyg["deep"] and st["collect_files"] is not None and collection_path.suffix == ".py":
                rel = os.path.relpath(str(collection_path), spec["project"]).replace("\\", "/")
                if rel in st["all_files"] and rel not in st["collect_files"]:
                    return True
            return None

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

        else:
            @pytest.hookimpl(tryfirst=True)
            def pytest_make_collect_report(self, collector):
                """Deep child: pytest lists a directory, and asks pytest_ignore_collect about every file in it, before
                it imports any of them, so a fork taken while a test module is being imported cannot drop the rest of
                that directory with pytest_ignore_collect. An empty report for an unselected module skips its import."""
                if (zyg and zyg["deep"] and st["collect_files"] is not None and isinstance(collector, pytest.Module)):
                    rel = os.path.relpath(str(collector.path), spec["project"]).replace("\\", "/")
                    if rel in st["all_files"] and rel not in st["collect_files"]:
                        st["pruned"] = st.get("pruned", 0) + 1
                        return pytest.CollectReport(collector.nodeid, "passed", None, [])
                return None

        def pytest_collectreport(self, report):
            if report.failed:
                collect_errors.append(f"{report.nodeid}: {str(report.longrepr)[-300:]}")

        def pytest_runtest_logreport(self, report):
            if report.failed:
                logged.append(report)

        def pytest_runtestloop(self, session):
            if zyg and zyg["deep"] and not st["forked"]:
                fork_point("runtestloop")         # the module is never imported during collection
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
    if zyg and not st["forked"]:
        send({"ready": None, "error": f"pytest ended before the fork point (rc {int(rc)})"})
        os._exit(3)
    out["pytest_rc"] = int(rc)
    out["results"] = results
    out["marks"] = MARKS
    out["pruned"] = st.get("pruned", 0)
    if st["mut"]:
        out["probe_hits"] = SWITCH.hits.get(st["mut"]["id"], 0)
        out["mut_loaded"] = loaded.get("loaded", 0)
        out["mut_error"] = loaded.get("error")
        out["mut_in_modules"] = st["mut"]["module"] in sys.modules
    if reach is not None:
        sys.monitoring.set_events(4, 0)
        from lysis_spike.probe import code_info
        out["reach"] = {"ctx": {c: sorted(s) for c, s in reach["ctx"].items()},
                        "codes": [code_info(c) for c in reach["keep"]], "fixture_closure": fixture_closure,
                        "modules": sorted(m for m in sys.modules
                                          if any(m == p or m.startswith(p + ".") for p in spec["targets"]))}
    out["modules"] = sorted(m for m in sys.modules if any(m == p or m.startswith(p + ".") for p in spec["targets"]))
    out["elapsed"] = time.perf_counter() - T0
    with open(spec["out"], "w", encoding="utf-8") as f:
        json.dump(out, f)
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
