"""PROTOTYPE: a long-lived test worker. Imports + collects the suite ONCE, then serves
commands over a private pipe (dup'd stdin/stdout fds, not visible to tests):

  {"op": "coverage"}                               per-test reachability of every mutation point
  {"op": "run", "mutant": id, "tests": [...],      switch mutant on, run tests (until first failure
   "confirm": bool, "clear_hits": bool,            unless stop_first is false), tear down at the
   "stop_first": bool, "per_test": bool}           mutant boundary, optionally re-run the killer
                                                   with the mutant OFF (VER-3)
  {"op": "exit"}

Changes for the stateful-suites spike:
  --lifetime      fixture lifetime (PERF-1):
                    test   (a1) every test runs as if it were the last: nextitem=None, so every
                           fixture scope, session included, is torn down after every test
                    run    (a2) consecutive tests of one run get their real nextitem, so module/
                           class/session fixtures live between them; everything is torn down at
                           the mutant boundary (end of the run, or the first failure)
                    worker (a3) like run, but at the mutant boundary only nodes BELOW the session
                           are torn down: session-scoped fixtures live for the worker's lifetime
  fixture log     every module/class/package/session-scoped fixture set up while a mutant is
                  active is reported (in a3 those persist into later mutants)
  per_test        per-test outcome + duration (baseline passes, order-safety check)
  teardown errors at the boundary are reported, not swallowed
"""
import argparse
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
    ap.add_argument("--pytest-args", required=True)
    ap.add_argument("--mutant", default="")
    ap.add_argument("--record-imports", action="store_true")
    ap.add_argument("--no-instrument", action="store_true")
    ap.add_argument("--lifetime", default="run", choices=["test", "run", "worker"])
    args = ap.parse_args(sys.argv[1:])
    prefixes = args.targets.split(",")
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
        os._exit(86)

    threading.Thread(target=reader, daemon=True).start()

    def send(obj):
        proto_out.write(json.dumps(obj) + "\n")
        proto_out.flush()

    from lysis_spike.switch import SWITCH, Recorder
    from lysis_spike import overlay

    import_rec = None
    if args.mutant:
        SWITCH.id = args.mutant           # set BEFORE import: import-time mutants take effect
    elif args.record_imports:
        import_rec = Recorder()
        SWITCH.id = import_rec
    finder = None if args.no_instrument else overlay.install(prefixes)
    sys.path.insert(0, os.path.join(args.project, args.src))

    import pytest

    logged_failures = []
    hi_scope_setups = []
    state = {"session": None}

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
            # leave a clean stack whatever happened
            try:
                ss.teardown_exact(last_next())
            except BaseException:  # noqa: BLE001
                pass
            return f"{type(e).__name__}: {str(e)[:200]}"

    def run_item(item, nextitem):
        # Public hook, not _pytest.runner.runtestprotocol: the full pytest_runtest_protocol chain
        # runs, so hookwrappers apply (warnings' filterwarnings marks, pytest-timeout, ...). All
        # reports, including subtest reports, arrive through pytest_runtest_logreport.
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

    def run_list(items, nids, stop_first, per_test=False):
        """Run nids in order with the lifetime's nextitem rule; stop at first failure if asked.
        Returns (res, tests actually run)."""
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
            err = boundary()  # no-op if the last test already tore down to the boundary
            if err:
                res["teardown_error"] = err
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
            # Subtest reports are pushed through this hook even with log=False.
            if report.failed:
                logged_failures.append(report)

        def pytest_fixture_setup(self, fixturedef, request):
            if fixturedef.scope != "function" and isinstance(SWITCH.id, str) and SWITCH.id:
                hi_scope_setups.append((fixturedef.argname, fixturedef.scope))
            return None

        def pytest_runtestloop(self, session):
            state["session"] = session
            items = {i.nodeid: i for i in session.items}
            if import_rec is not None:
                SWITCH.id = ""
            send({
                "ready": True,
                "pid": os.getpid(),
                "tests": list(items),
                "collect_errors": self.collect_errors,
                "import_reached": sorted(import_rec.reached) if import_rec else [],
                "import_hits": dict(SWITCH.hits),
                "bypassed": overlay.bypassed(prefixes) if finder else {},
                "instrumented": {m: len(v) for m, v in overlay.INSTRUMENTED.items()},
                "instrument_errors": overlay.ERRORS,
            })
            while True:
                cmd = cmds.get()
                if cmd is None or cmd["op"] == "exit":
                    break
                if cmd["op"] == "coverage":
                    # Coverage under every lifetime is done test-by-test with nextitem=None
                    # semantics for 'test', chained otherwise; the supervisor uses the a1 run.
                    out = {}
                    nids = list(items)
                    for i, nid in enumerate(nids):
                        rec = Recorder()
                        SWITCH.id = rec
                        nxt = None if lifetime == "test" else (
                            items[nids[i + 1]] if i + 1 < len(nids) else last_next())
                        ok, dt, msg, kind = run_item(items[nid], nxt)
                        out[nid] = {"passed": ok, "dur": dt, "reached": sorted(rec.reached), "msg": msg}
                    SWITCH.id = ""
                    if lifetime != "test":
                        boundary()
                    send({"coverage": out, "late_imports": {m: len(v) for m, v in overlay.INSTRUMENTED.items()}})
                elif cmd["op"] == "run":
                    mid = cmd["mutant"]
                    if cmd.get("clear_hits"):
                        SWITCH.hits.clear()
                    hi_scope_setups.clear()
                    SWITCH.id = mid
                    t0 = time.perf_counter()
                    res = run_list(items, cmd["tests"], cmd.get("stop_first", True), cmd.get("per_test", False))
                    res["activations"] = SWITCH.hits.get(mid, 0) if mid else 0
                    res["hi_scope_setups"] = hi_scope_setups[:]
                    SWITCH.id = ""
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
