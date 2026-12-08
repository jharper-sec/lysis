"""PROTOTYPE: a long-lived test worker. Imports + collects the suite ONCE, then serves
commands over a private pipe (dup'd stdin/stdout fds, not visible to tests):

  {"op": "coverage"}                               per-test reachability of every mutation point,
                                                   with fixture attribution (see below)
  {"op": "run", "mutant": id, "tests": [...],      switch mutant on, run tests (until first failure
   "confirm": bool, "clear_hits": bool,            unless stop_first is false), tear down at the
   "stop_first": bool, "per_test": bool,           mutant boundary, optionally gc.collect() there
   "gc": bool, "dump_after": s, "dump_path": p}    (PERF-1 v0.6), optionally re-run the killer with
                                                   the mutant OFF (VER-3); faulthandler dump at
                                                   dump_after seconds (VER-8)
  {"op": "exit"}

Fixture lifetimes (--lifetime, PERF-1):
  test   (a1) nextitem=None for every test
  run    (a2) real nextitem within a run; everything torn down at the mutant boundary
  worker (a3) like run, but at the boundary only nodes BELOW the session are torn down

Code-swap spike additions (--mode swap):
  no instrumentation  target modules are imported as plain code; a "run" with a mutant first builds the
                      mutant's code objects and swaps them into the live functions (lysis_spike/swap.py),
                      and reverts after the boundary teardown + gc; activation evidence comes from a probe
                      that exists only in the mutant's code object
  freeze              also builds the live-function index right before gc.freeze()
  v0.7 recycle facts  every run reports whether the mutant activated while a session-scoped fixture's
                      set-up was open (per fixture) and whether such a set-up raised under the mutant

Session-fixtures spike additions:
  fixture attribution  pytest_fixture_setup (wrapper) pushes "<fixture>|setup" on an attribution
                       stack; a finalizer added right after setup (it runs FIRST at teardown,
                       FixtureDef pops finalizers LIFO) pushes "<fixture>|teardown", and
                       pytest_fixture_post_finalizer (registered by pytest as the fixture's first
                       finalizer, so it runs LAST) pops it. In coverage mode every reached mutation
                       point is attributed to every key on the stack, or to the test call if the
                       stack is empty. Collection/import reach is recorded separately at startup.
  session events       every session-scoped fixture set-up is logged with the mutant active at
                       the time (PERF-1 v0.6 recycle rule: the supervisor recycles on these)
  boundary gc          gc.collect() after the boundary teardown, with the mutant still active and
                       sys.unraisablehook swapped for a collector: unraisables are attributed to
                       the mutant, never delivered to pytest's per-test unraisable check
  --exclude            module prefixes NOT instrumented (test code shipped inside the package)
  --extra-path         prepended to sys.path (settings shims kept outside the clone)
"""
import argparse
import faulthandler
import gc
import json
import os
import queue
import sys
import threading
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--targets", required=True)
    ap.add_argument("--exclude", default="")
    ap.add_argument("--extra-path", default="")
    ap.add_argument("--pytest-args", required=True)
    ap.add_argument("--mutant", default="")
    ap.add_argument("--record-imports", action="store_true")
    ap.add_argument("--no-instrument", action="store_true")
    ap.add_argument("--lifetime", default="run", choices=["test", "run", "worker"])
    ap.add_argument("--mode", default="guard", choices=["guard", "swap"])
    ap.add_argument("--children", action="store_true")   # EXE-6 spike: propagate the mutant into child interpreters
    ap.add_argument("--mutant-module", default="")
    ap.add_argument("--child-level", default="posix", choices=["win", "posix"])   # Linux spike (child.py)
    ap.add_argument("--orphan-action", default="exit", choices=["exit", "killpg"])  # EXE-7 'pgroup' mechanism
    args = ap.parse_args(sys.argv[1:])
    prefixes = args.targets.split(",")
    excludes = [e for e in args.exclude.split(",") if e]
    if sys.pycache_prefix is None:      # v0.13 EXE-4: -X pycache_prefix=<lysis cache>; else no bytecode at all
        sys.dont_write_bytecode = True
    lifetime = args.lifetime

    # Private protocol channel. Test output on fd 1 is redirected to stderr; tests read EOF on fd 0.
    proto_in = os.fdopen(os.dup(0), "r", encoding="utf-8")
    proto_out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)

    cmds = queue.Queue()

    def reader():
        for line in proto_in:
            cmds.put(json.loads(line))
        cmds.put(None)
        # Supervisor died (even SIGKILL): don't linger as an orphan, even mid-infinite-loop.
        time.sleep(5)
        if args.orphan_action == "killpg":      # EXE-7 'pgroup': take the worker's process group with it
            import signal
            os.killpg(0, signal.SIGKILL)
        os._exit(86)

    threading.Thread(target=reader, daemon=True).start()

    def send(obj):
        proto_out.write(json.dumps(obj) + "\n")
        proto_out.flush()

    from lysis_spike.switch import SWITCH, Recorder
    from lysis_spike import overlay
    from lysis_spike.swap import Swapper
    swap_mode = args.mode == "swap"
    swapper = Swapper(SWITCH, []) if swap_mode else None

    stack = []          # attribution stack of "<fixture key>|setup" / "|teardown"
    fix_reach = {}      # "<fixture key>|phase" -> set of mutant ids (coverage mode only)
    edges = set()       # (outer fixture, inner fixture): inner set up DURING outer's set-up
                        # (getfixturevalue), e.g. pytest-django's _django_setup_unittest -> django_db_setup
    scopes = {}         # fixture key -> scope

    class CovRecorder:
        """Coverage-mode switch value with fixture attribution."""
        __slots__ = ("reached", "call")

        def __init__(self):
            self.reached = set()
            self.call = set()

        def __eq__(self, mid):
            self.reached.add(mid)
            if stack:
                for k in stack:
                    fix_reach.setdefault(k, set()).add(mid)
            else:
                self.call.add(mid)
            return False

        __hash__ = None

    parent = None
    if args.children:
        import tempfile
        from lysis_spike.child import Parent, summarize, alive, infra_kind
        parent = Parent(os.path.join(tempfile.gettempdir(), "lysis-ctrl"), prefixes, excludes,
                        level=args.child_level, switch=SWITCH)
        if args.mutant:
            parent.set("mut", args.mutant, args.mutant_module)
        elif args.record_imports:
            parent.set_epoch(-1)
            parent.set("cov")
    born = {}   # child pid -> mutant id it was started under (EXE-6: children that outlive their mutant)
    posix = args.child_level == "posix"

    def stop_forkserver():
        """Linux spike (level posix): multiprocessing's forkserver is a long-lived exec'd child armed with the
        token in force when it started; every later 'forkserver' child is forked from it. Stop it at each mutant
        start and boundary, so the next use starts a server armed with the current state."""
        fsm = sys.modules.get("multiprocessing.forkserver")
        fs = getattr(fsm, "_forkserver", None) if fsm else None
        if fs is None or getattr(fs, "_forkserver_pid", None) is None:
            return 0
        try:
            fs._stop()
            return 1
        except Exception:  # noqa: BLE001
            return -1

    def child_facts(mid):
        """Born-alive carriers (PERF-1): level win, as on Windows: every child started under the mutant. Level
        posix: only processes that can still run THIS mutant once it is over: those that built its mutated
        module (or are forks of one that did), and forks of the worker made while it was active (they carry the
        swapped code). A child that merely started under the mutant (the resource tracker, a forkserver) imports
        whatever mutant is current when it imports, so it is not a carrier."""
        h = parent.harvest()
        if posix:
            for r in h["loaded"]:
                born[r["pid"]] = r["mid"]
            for r in h["started"]:
                if r.get("fork") and r.get("ppid") == os.getpid() and r.get("mode") == "mut":
                    born[r["pid"]] = r.get("mid") or mid
        else:
            for r in h["started"]:
                if r.get("mode") == "mut":
                    born[r["pid"]] = r.get("mid") or mid
        cs = summarize(h, mid)
        live = alive([p for p, m in born.items()])
        cs["born_alive"] = len([p for p in live if born[p] == mid])
        cs["older_alive"] = len([p for p in live if born[p] != mid])
        for p in list(born):
            if p not in live:
                del born[p]
        return h, cs

    import_rec = None
    if args.mutant:
        SWITCH.id = args.mutant           # set BEFORE import: import-time mutants take effect
    elif args.record_imports:
        import_rec = Recorder()
        SWITCH.id = import_rec
    finder = None if (args.no_instrument or swap_mode) else overlay.install(prefixes, excludes)
    sys.path.insert(0, os.path.join(args.project, args.src))
    if args.extra_path:
        sys.path.insert(0, args.extra_path)

    import pytest

    logged_failures = []
    hi_scope_setups = []
    session_events = []   # every session-scoped set-up: (key, active mutant or "")
    tests_setups = []     # fixture keys set up during the current test (coverage)
    state = {"session": None, "active": ""}
    sess_act = {}         # session fixture key -> activations of the active mutant during its set-up
    sess_raised = []      # session fixture keys whose set-up raised while a mutant was active

    def active_mutant():
        return state["active"]

    def watch(mid):
        # PERF-1 v0.7 trigger: an activation while a session-scoped fixture's set-up is open
        for k in stack:
            if k.endswith("|setup") and scopes.get(k[:-6]) == "session":
                sess_act[k[:-6]] = sess_act.get(k[:-6], 0) + 1

    SWITCH.watch = watch

    def target_files():
        out = set()
        for name, mod in list(sys.modules.items()):
            if overlay._match(name, prefixes) and not overlay._match(name, excludes):
                f = getattr(getattr(mod, "__spec__", None), "origin", None)
                if f and f.endswith(".py"):
                    out.add(f)
        return out

    def fkey(fd):
        return f"{fd.scope}:{fd.baseid}::{fd.argname}"

    class SessionOnly:
        """nextitem stand-in for a3: its chain is just the session, so teardown_exact keeps the
        session node (and its fixtures' finalizers) and tears down everything below it."""
        def listchain(self):
            return [state["session"]]

    def last_next():
        return SessionOnly() if lifetime == "worker" else None

    def boundary():
        """Mutant boundary: tear down what the lifetime says must not outlive the run."""
        ss = state["session"]._setupstate
        try:
            ss.teardown_exact(last_next())
            return None
        except BaseException as e:  # noqa: BLE001 - spike: report teardown errors
            try:
                ss.teardown_exact(last_next())
            except BaseException:  # noqa: BLE001
                pass
            return f"{type(e).__name__}: {str(e)[:200]}"

    def boundary_gc():
        """PERF-1 v0.6: gc.collect() at the boundary; unraisables go to the mutant, not to pytest."""
        caught = []
        old = sys.unraisablehook

        def hook(u):
            caught.append(f"{type(u.exc_value).__name__}: {str(u.exc_value)[:120]} "
                          f"(object {type(u.object).__name__ if u.object is not None else '-'}; {u.err_msg or ''})")
        sys.unraisablehook = hook
        t0 = time.perf_counter()
        try:
            n = gc.collect()
        finally:
            sys.unraisablehook = old
        return {"gc_elapsed": time.perf_counter() - t0, "gc_collected": n, "unraisable": caught}

    def run_item(item, nextitem):
        # Public hook, not _pytest.runner.runtestprotocol: hookwrappers apply, subtest reports arrive.
        logged_failures.clear()
        t0 = time.perf_counter()
        item.ihook.pytest_runtest_protocol(item=item, nextitem=nextitem)
        dt = time.perf_counter() - t0
        failed = logged_failures[:]
        if not failed:
            return True, dt, None, None
        lr = failed[0].longrepr
        msg = getattr(getattr(lr, "reprcrash", None), "message", None) or str(lr)[-300:]
        kind = "assertion" if msg.startswith(("assert", "AssertionError")) else "exception"
        if type(failed[0]).__name__ == "SubtestReport":
            kind += "/subtest"
        if failed[0].when != "call":
            kind += f"/{failed[0].when}"
        return False, dt, (msg.splitlines() or [""])[0][:160], kind

    def run_list(items, nids, stop_first, per_test=False, do_gc=False):
        res = {"failed": False, "tests_run": 0, "failures": []}
        if per_test:
            res["per_test"] = {}
        known = [n for n in nids if n in items]
        missing = [n for n in nids if n not in items]
        if missing:
            res["missing"] = missing
        for i, nid in enumerate(known):
            if lifetime == "test":
                nxt = None
            else:
                nxt = items[known[i + 1]] if i + 1 < len(known) else last_next()
            ok, dt, msg, kind = run_item(items[nid], nxt)
            res["tests_run"] += 1
            if per_test:
                res["per_test"][nid] = {"passed": ok, "dur": dt, "msg": msg}
            if not ok:
                if not res["failed"]:
                    res.update(failed=True, killer=nid, kind=kind, msg=msg)
                res["failures"].append(nid)
                if stop_first:
                    break
        if lifetime != "test":
            err = boundary()
            if err:
                res["teardown_error"] = err
        if do_gc:
            res.update(boundary_gc())
        return res

    class Plugin:
        collect_errors = []

        def pytest_configure(self, config):
            if finder is not None:
                sys.meta_path.remove(finder)
                sys.meta_path.insert(0, finder)

        def pytest_collectreport(self, report):
            if report.failed:
                self.collect_errors.append(f"{report.nodeid}: {str(report.longrepr)[-200:]}")

        def pytest_runtest_logreport(self, report):
            if report.failed:
                logged_failures.append(report)

        @pytest.hookimpl(wrapper=True)
        def pytest_fixture_setup(self, fixturedef, request):
            key = fkey(fixturedef)
            mid = active_mutant()
            if fixturedef.scope != "function" and mid:
                hi_scope_setups.append((fixturedef.argname, fixturedef.scope))
            if fixturedef.scope == "session":
                session_events.append((key, mid))
            tests_setups.append(key)
            scopes[key] = fixturedef.scope
            if stack and stack[-1].endswith("|setup"):
                edges.add((stack[-1][:-len("|setup")], key))
            stack.append(key + "|setup")
            try:
                return (yield)
            except BaseException:
                if fixturedef.scope == "session" and mid:
                    sess_raised.append(key)
                raise
            finally:
                stack.pop()

                def teardown_start(k=key):
                    stack.append(k + "|teardown")
                fixturedef.addfinalizer(teardown_start)

        def pytest_fixture_post_finalizer(self, fixturedef, request):
            k = fkey(fixturedef) + "|teardown"
            if stack and stack[-1] == k:
                stack.pop()
            elif k in stack:  # defensive: unwind to it
                del stack[stack.index(k):]

        def pytest_runtestloop(self, session):
            state["session"] = session
            items = {i.nodeid: i for i in session.items}
            if import_rec is not None:
                SWITCH.id = ""
            coll_child = None
            if parent is not None:
                h0 = parent.harvest()
                coll_child = {"reached": sorted({r["mid"] for r in h0["cov"]}), "summary": summarize(h0)}
                if args.record_imports:
                    parent.set("off")
            send({
                "collection_child": coll_child,
                "ready": True,
                "pid": os.getpid(),
                "tests": list(items),
                "collect_errors": self.collect_errors,
                "import_reached": sorted(import_rec.reached) if import_rec else [],
                "import_hits": dict(SWITCH.hits),
                "bypassed": overlay.bypassed(prefixes, excludes) if finder else {},
                "instrumented": {m: len(v) for m, v in overlay.INSTRUMENTED.items()},
                "instrument_errors": overlay.ERRORS,
                "session_events": session_events[:],
            })
            while True:
                cmd = cmds.get()
                if cmd is None or cmd["op"] == "exit":
                    break
                if cmd["op"] == "freeze":
                    # PERF-1 v0.7: move the warm heap to the permanent generation so the boundary gc.collect()
                    # scans only objects created since. Swap mode: index live functions first (get_objects()
                    # skips the frozen generation afterwards).
                    t0 = time.perf_counter()
                    n = gc.collect()
                    idx = None
                    if swap_mode:
                        swapper.files = target_files()
                        idx = swapper.build_index()
                    gc.freeze()
                    send({"ok": True, "collected": n, "frozen": gc.get_freeze_count(), "index": idx,
                          "elapsed": time.perf_counter() - t0})
                    continue
                if cmd["op"] == "coverage":
                    out = {}
                    nids = list(items)
                    fix_reach.clear()
                    closure = {}
                    cov_recs = []
                    if parent is not None:
                        parent.set("cov")
                    for i, nid in enumerate(nids):
                        rec = CovRecorder()
                        SWITCH.id = rec
                        if parent is not None:
                            parent.set_epoch(i)
                        tests_setups.clear()
                        nxt = None if lifetime == "test" else (
                            items[nids[i + 1]] if i + 1 < len(nids) else last_next())
                        ok, dt, msg, kind = run_item(items[nid], nxt)
                        it = items[nid]
                        # private (_fixtureinfo), coverage only: the fixture closure of each test
                        n2d = getattr(getattr(it, "_fixtureinfo", None), "name2fixturedefs", {}) or {}
                        keys = {fkey(defs[-1]) for n, defs in n2d.items() if defs and n in it.fixturenames}
                        keys |= set(tests_setups)
                        out[nid] = {"passed": ok, "dur": dt, "reached": sorted(rec.reached),
                                    "call": sorted(rec.call), "msg": msg, "fixtures": sorted(keys)}
                        if parent is not None:
                            # spawn/started records of this test (cov records are attributed by epoch below)
                            h = parent.harvest()
                            cov_recs.extend(h["cov"])
                            if h["spawn"] or h["started"]:
                                out[nid]["children"] = summarize(h)
                    rec = CovRecorder()
                    SWITCH.id = rec
                    if parent is not None:
                        parent.set_epoch(len(nids))
                    if lifetime != "test":
                        boundary()       # tears down session too under 'run': teardown attribution
                    SWITCH.id = ""
                    child_cov = None
                    if parent is not None:
                        time.sleep(0.5)
                        h = parent.harvest()
                        parent.set("off")
                        by_e, by_e_wf = {}, {}
                        for r in cov_recs + h["cov"]:
                            (by_e_wf if r.get("wf") else by_e).setdefault(r["e"], set()).add(r["mid"])
                        for i, nid in enumerate(nids):
                            out[nid]["child_reached"] = sorted(by_e.get(i, ()))
                            # Linux spike: reach seen only in forks of the worker itself (multiprocessing 'fork',
                            # os.fork): the Windows mechanism ('win' level) cannot see these
                            out[nid]["child_reached_wf"] = sorted(by_e_wf.get(i, ()))
                        tot = {}
                        for c in out.values():
                            for k, v in (c.get("children") or {}).items():
                                if isinstance(v, int):
                                    tot[k] = tot.get(k, 0) + v
                        child_cov = {"final_teardown": sorted(by_e.get(len(nids), ())),
                                     "collection": sorted(by_e.get(-1, ())), "summary": tot,
                                     "tests_with_children": sum(1 for c in out.values() if c.get("children")),
                                     "tests_unbootstrapped": sorted(n for n, c in out.items()
                                                                   if (c.get("children") or {}).get("unbootstrapped"))}
                    send({"coverage": out, "fix_reach": {k: sorted(v) for k, v in fix_reach.items()},
                          "edges": sorted(edges), "scopes": scopes,
                          "final_teardown_call": sorted(rec.call),
                          "late_imports": {m: len(v) for m, v in overlay.INSTRUMENTED.items()},
                          "child_cov": child_cov,
                          "session_events": session_events[:]})
                elif cmd["op"] == "run":
                    mid = cmd["mutant"]
                    if cmd.get("clear_hits"):
                        SWITCH.hits.clear()
                    hi_scope_setups.clear()
                    ev0 = len(session_events)
                    dump_f = None
                    if cmd.get("dump_after"):
                        dump_f = open(cmd["dump_path"], "w", encoding="utf-8")
                        faulthandler.dump_traceback_later(cmd["dump_after"], repeat=False, file=dump_f)
                    sess_act.clear()
                    sess_raised.clear()
                    t0 = time.perf_counter()
                    swap_info = None
                    if mid and swap_mode:
                        swapper.lean = bool(cmd.get("lean"))
                        mod = sys.modules.get(cmd["module"])
                        path = getattr(getattr(mod, "__spec__", None), "origin", None) if mod else None
                        if path is None:
                            swap_info = {"reach": "module-not-loaded"}
                        else:
                            try:
                                prep = swapper.prepare(mid, cmd["module"], path, cmd.get("scope"))
                                swap_info = swapper.activate(prep)
                            except Exception as e:  # noqa: BLE001 - spike: record; nothing is swapped
                                swapper.active = None
                                swap_info = {"reach": "build-error", "reason": f"{type(e).__name__}: {e}"[:300]}
                    elif mid:
                        SWITCH.id = mid
                    fs_stops = 0
                    if parent is not None:
                        parent.harvest()                       # drop stale records
                        if mid:
                            parent.set("mut", mid, cmd.get("module", args.mutant_module))
                            if posix and os.environ.get("LYSIS_FS_STOP"):   # ablation only: see README
                                fs_stops += max(0, stop_forkserver())
                    state["active"] = mid
                    res = run_list(items, cmd["tests"], cmd.get("stop_first", True), cmd.get("per_test", False),
                                   cmd.get("gc", False))
                    res["activations"] = SWITCH.hits.get(mid, 0) if mid else 0
                    if parent is not None:
                        if mid and posix and os.environ.get("LYSIS_FS_STOP"):
                            fs_stops += max(0, stop_forkserver())
                            res["forkserver_stops"] = fs_stops
                        _, cs = child_facts(mid)
                        if not args.mutant:
                            parent.set("off")
                        res["activations_parent"] = res["activations"]
                        res["activations_child"] = cs["child_hits"] if mid else 0
                        res["activations"] += res["activations_child"]
                        res["child"] = cs
                    res["hi_scope_setups"] = hi_scope_setups[:]
                    res["session_setups"] = [k for k, m in session_events[ev0:]]
                    SWITCH.id = ""
                    state["active"] = ""
                    if swap_info is not None:
                        swap_info.update(swapper.revert(cmd.get("born_revert", True)))
                        swap_info.pop("per_key", None)
                        res["swap"] = swap_info
                    res["sess_setup_activations"] = dict(sess_act)
                    res["sess_setup_raised"] = sess_raised[:]
                    res["run_elapsed"] = time.perf_counter() - t0
                    if res["failed"] and cmd.get("confirm"):
                        # VER-3 in-process: killer alone, mutant OFF, after the boundary teardown.
                        nxt = last_next()
                        ok, cdt, cmsg, _ = run_item(items[res["killer"]], nxt)
                        if lifetime != "test":
                            boundary()
                        res["confirm_ok"] = ok
                        res["confirm_msg"] = cmsg
                        res["confirm_elapsed"] = cdt
                        res["session_setups_confirm"] = [k for k, m in session_events[ev0:]
                                                         if k not in res["session_setups"]]
                    if dump_f:
                        faulthandler.cancel_dump_traceback_later()
                        dump_f.close()
                    res["elapsed"] = time.perf_counter() - t0
                    send(res)
            return True

    pytest.main(
        ["-q", "-p", "no:cacheprovider", "-p", "no:randomly", "--continue-on-collection-errors",
         "--rootdir", args.project] + json.loads(args.pytest_args),
        plugins=[Plugin()],
    )
    proto_out.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
