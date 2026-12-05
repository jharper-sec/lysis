"""PROTOTYPE: a long-lived test worker. Imports + collects the suite ONCE, then serves
commands over a private pipe (dup'd stdin/stdout fds, not visible to tests):

  {"op": "coverage"}                               per-test reachability of every mutation point
  {"op": "run", "mutant": id, "tests": [...],      switch mutant on, run tests (until first failure
   "confirm": bool, "clear_hits": bool,            unless stop_first is false), optionally re-run the
   "stop_first": bool}                             killer with the mutant OFF
  {"op": "exit"}

Changes for the real-projects spike:
  --src           sys.path entry for the code under test (src/ layouts), project itself never installed
  --pytest-args   JSON list of pytest args (paths, --ignore, -m, --deselect) per project
  --no-instrument no overlay at all: the 'plain' timing baseline
  public hook     items run through item.ihook.pytest_runtest_protocol, reports harvested from
                  pytest_runtest_logreport. The first prototype called _pytest.runner.runtestprotocol
                  (log=False), which (1) skips hookwrappers such as the filterwarnings-mark handling
                  and (2) never returns subtest reports, so subtest-only kills scored as survivors.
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
    args = ap.parse_args(sys.argv[1:])
    prefixes = args.targets.split(",")
    sys.dont_write_bytecode = True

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

    def run_item(item):
        # Public hook, not _pytest.runner.runtestprotocol: the full pytest_runtest_protocol chain
        # runs, so hookwrappers apply (warnings' filterwarnings marks, pytest-timeout, ...). All
        # reports, including subtest reports, arrive through pytest_runtest_logreport.
        logged_failures.clear()
        t0 = time.perf_counter()
        item.ihook.pytest_runtest_protocol(item=item, nextitem=None)
        dt = time.perf_counter() - t0
        failed = logged_failures[:]
        if not failed:
            return True, dt, None, None
        lr = failed[0].longrepr
        msg = getattr(getattr(lr, "reprcrash", None), "message", None) or str(lr)[-300:]
        kind = "assertion" if msg.startswith(("assert", "AssertionError")) else "exception"
        if type(failed[0]).__name__ == "SubtestReport":
            kind += "/subtest"
        return False, dt, (msg.splitlines() or [""])[0][:160], kind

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

        def pytest_runtestloop(self, session):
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
                    out = {}
                    for nid, item in items.items():
                        rec = Recorder()
                        SWITCH.id = rec
                        ok, dt, msg, kind = run_item(item)
                        out[nid] = {"passed": ok, "dur": dt, "reached": sorted(rec.reached), "msg": msg}
                    SWITCH.id = ""
                    send({"coverage": out, "late_imports": {m: len(v) for m, v in overlay.INSTRUMENTED.items()}})
                elif cmd["op"] == "run":
                    mid = cmd["mutant"]
                    stop_first = cmd.get("stop_first", True)
                    if cmd.get("clear_hits"):
                        SWITCH.hits.clear()
                    SWITCH.id = mid
                    t0 = time.perf_counter()
                    res = {"failed": False, "tests_run": 0, "failures": []}
                    for nid in cmd["tests"]:
                        if nid not in items:  # node id not stable across processes
                            res.setdefault("missing", []).append(nid)
                            continue
                        ok, dt, msg, kind = run_item(items[nid])
                        res["tests_run"] += 1
                        if not ok:
                            if not res["failed"]:
                                res.update(failed=True, killer=nid, kind=kind, msg=msg)
                            res["failures"].append(nid)
                            if stop_first:
                                break
                    res["activations"] = SWITCH.hits.get(mid, 0) if mid else 0
                    SWITCH.id = ""
                    if res["failed"] and cmd.get("confirm"):
                        ok, _, cmsg, _ = run_item(items[res["killer"]])
                        res["confirm_ok"] = ok
                        res["confirm_msg"] = cmsg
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
