"""PROTOTYPE: a long-lived test worker. Imports + collects the suite ONCE, then serves
commands over a private pipe (dup'd stdin/stdout fds, not visible to tests):

  {"op": "coverage"}                               per-test reachability of every mutation point
  {"op": "run", "mutant": id, "tests": [...],      switch mutant on, run tests until first failure,
   "confirm": bool, "clear_hits": bool}            optionally re-run the killer with the mutant OFF
  {"op": "exit"}

No fork anywhere: mutants are switched in-process, so the same design runs on Windows.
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
    ap.add_argument("--targets", required=True)
    ap.add_argument("--mutant", default="")
    ap.add_argument("--record-imports", action="store_true")
    ap.add_argument("--conflict", action="store_true")
    args = ap.parse_args(sys.argv[1:])
    prefixes = args.targets.split(",")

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
    finder = overlay.install(prefixes)
    sys.path.insert(0, args.project)

    import pytest
    from _pytest.runner import runtestprotocol  # NB: private pytest API (see INS-5)

    def run_item(item):
        t0 = time.perf_counter()
        reports = runtestprotocol(item, log=False, nextitem=None)
        dt = time.perf_counter() - t0
        failed = [r for r in reports if r.failed]
        if not failed:
            return True, dt, None, None
        lr = failed[0].longrepr
        msg = getattr(getattr(lr, "reprcrash", None), "message", None) or str(lr)[-300:]
        kind = "assertion" if msg.startswith(("assert", "AssertionError")) else "exception"
        return False, dt, msg.splitlines()[0][:160], kind

    class Plugin:
        collect_errors = []

        def pytest_configure(self, config):
            if args.conflict:
                # Simulate the pytest-gremlins #607/#616 failure: pytest's rewrite hook claims a
                # target module and sits in front of our finder.
                pytest.register_assert_rewrite("shop.net")
            else:
                sys.meta_path.remove(finder)
                sys.meta_path.insert(0, finder)

        def pytest_collectreport(self, report):
            if report.failed:
                self.collect_errors.append(f"{report.nodeid}: {str(report.longrepr)[-200:]}")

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
                "bypassed": overlay.bypassed(prefixes),
                "instrumented": {m: len(v) for m, v in overlay.INSTRUMENTED.items()},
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
                    send({"coverage": out})
                elif cmd["op"] == "run":
                    mid = cmd["mutant"]
                    if cmd.get("clear_hits"):
                        SWITCH.hits.clear()
                    SWITCH.id = mid
                    t0 = time.perf_counter()
                    res = {"failed": False, "tests_run": 0}
                    for nid in cmd["tests"]:
                        ok, dt, msg, kind = run_item(items[nid])
                        res["tests_run"] += 1
                        if not ok:
                            res.update(failed=True, killer=nid, kind=kind, msg=msg)
                            break
                    res["activations"] = SWITCH.hits.get(mid, 0)
                    SWITCH.id = ""
                    if res["failed"] and cmd.get("confirm"):
                        ok, _, cmsg, _ = run_item(items[res["killer"]])
                        res["confirm_ok"] = ok
                        res["confirm_msg"] = cmsg
                    res["elapsed"] = time.perf_counter() - t0
                    send(res)
            return True

    pytest.main(
        ["-q", "-p", "no:cacheprovider", "--continue-on-collection-errors",
         "--rootdir", args.project, os.path.join(args.project, "tests")],
        plugins=[Plugin()],
    )
    proto_out.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
