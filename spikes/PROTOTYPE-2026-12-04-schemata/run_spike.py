"""PROTOTYPE (throwaway) — lysis schemata spike supervisor.

Question: can lysis get schemata speed WITHOUT fork (so one design covers Linux, macOS and
Windows and sidesteps fork-safety), by switching mutants in-process inside long-lived warm
workers, and let a verdict-audit layer catch the state leaks that come with that — while
staying invisible to introspection and covering import-time code via fresh-import workers?

Run:   uv run --with pytest python run_spike.py              (full run)
       uv run --with pytest python run_spike.py --conflict   (simulate assertion-rewrite hook conflict)
       uv run --with pytest python run_spike.py --sigkill 3  (SIGKILL the run after 3 s; check tree + orphans)
"""
import argparse
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE / "sample_project"
TARGETS = "shop"
sys.path.insert(0, str(HERE))
from lysis_spike.mutate import list_mutants  # noqa: E402

BOOT = f"import sys; sys.path.insert(0, {str(HERE)!r}); from lysis_spike.worker import main; main()"
STATS = Counter()
TIMES = {"warm": [], "fresh": [], "fresh_startup": []}
AUDIT = []  # (mutant id, event, reason)
QUIET = False


def say(*a):
    if not QUIET:
        print(*a, flush=True)


class Crash(Exception):
    def __init__(self, rc):
        self.rc = rc


class Timeout(Exception):
    pass


def crash_name(rc):
    names = {0xC0000005: "ACCESS_VIOLATION (Windows SIGSEGV)", 0xC00000FD: "STACK_OVERFLOW",
             -11: "SIGSEGV", -9: "SIGKILL", -6: "SIGABRT", 3: "CRT raise()/abort() (Windows exit 3: SIGSEGV or SIGABRT, ambiguous)",
             86: "worker watchdog exit"}
    return names.get(rc & 0xFFFFFFFF if rc > 0 else rc, f"exit code {rc}")


class Worker:
    def __init__(self, mutant="", record_imports=False, conflict=False, log=None):
        cmd = [sys.executable, "-c", BOOT, "--project", str(PROJECT), "--targets", TARGETS]
        if mutant:
            cmd += ["--mutant", mutant]
        if record_imports:
            cmd.append("--record-imports")
        if conflict:
            cmd.append("--conflict")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(cmd, cwd=PROJECT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=log or subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
        self.q = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        if os.environ.get("LYSIS_SPIKE_PRINT_PIDS"):
            print(f"WORKER_PID {self.proc.pid}", flush=True)
        self.ready = self.recv(60)
        self.startup = time.perf_counter() - t0
        STATS["workers_started"] += 1

    def _pump(self):
        for line in self.proc.stdout:
            self.q.put(json.loads(line))
        self.q.put(None)

    def recv(self, timeout):
        try:
            msg = self.q.get(timeout=timeout)
        except queue.Empty:
            raise Timeout()
        if msg is None:
            raise Crash(self.proc.wait())
        return msg

    def request(self, obj, timeout):
        try:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
        except OSError:
            raise Crash(self.proc.wait())
        return self.recv(timeout)

    def kill(self):
        self.proc.kill()
        self.proc.wait()

    def close(self):
        try:
            self.proc.stdin.write('{"op": "exit"}\n')
            self.proc.stdin.close()
            self.proc.wait(10)
        except Exception:
            self.kill()


def tree_hash(root):
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def all_mutants():
    out = []
    for path in sorted((PROJECT / TARGETS).rglob("*.py")):
        rel = path.relative_to(PROJECT).with_suffix("")
        mod = ".".join(rel.parts).removesuffix(".__init__")
        out += list_mutants(path.read_text(encoding="utf-8"), mod)
    return out


# ---------------------------------------------------------------------------------------
def run_fresh(m, tests, budget, why, log):
    """Fresh-import path: new interpreter with the mutant switched on BEFORE import.
    Used for import-time mutants and as the escalation/safe path."""
    t0 = time.perf_counter()
    try:
        w = Worker(mutant=m.id, log=log)
    except Crash as c:
        return {"verdict": "crashed", "detail": f"during import: {crash_name(c.rc)}"}
    TIMES["fresh_startup"].append(w.startup)
    if w.ready["collect_errors"]:
        w.close()
        return {"verdict": "unviable", "detail": "import-time error: " + w.ready["collect_errors"][0][:120]}
    try:
        r = w.request({"op": "run", "mutant": m.id, "tests": tests, "confirm": False}, budget)
    except Timeout:
        w.kill()
        return {"verdict": "timeout", "detail": f"no result within {budget:.1f}s in fresh worker"}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc)}
    w.close()
    TIMES["fresh"].append(time.perf_counter() - t0)
    STATS["fresh_runs"] += 1
    return classify(r, fresh=True, why=why)


def classify(r, fresh, why=""):
    path = "fresh" if fresh else "warm"
    act = r["activations"]
    if r["failed"]:
        if act == 0:
            return {"verdict": "suspect", "detail": f"{r['killer']} failed but mutant never executed", "r": r}
        if not fresh and not r.get("confirm_ok"):
            return {"verdict": "suspect", "detail": f"killer failed again with mutant OFF in same worker: "
                                                    f"{r.get('confirm_msg')}", "r": r}
        # fresh path: killer is known to pass in a pristine unmutated interpreter (the baseline run)
        return {"verdict": f"killed ({r['kind']})", "detail": f"{r['killer']} [{path}, activations={act}]"
                                                              f"{' - ' + why if why else ''}", "r": r}
    if act == 0:
        return {"verdict": "not activated", "detail": f"{r['tests_run']} covering tests passed, "
                                                      f"mutated code never ran [{path}]", "r": r}
    return {"verdict": "survived", "detail": f"{r['tests_run']} tests passed, activations={act} [{path}]", "r": r}


def main():
    global QUIET
    ap = argparse.ArgumentParser()
    ap.add_argument("--conflict", action="store_true")
    ap.add_argument("--sigkill", type=float)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--compare", action="store_true",
                    help="also run function-body mutants with ALL audits off and diff the verdicts")
    ap.add_argument("--worker-log")
    args = ap.parse_args()
    QUIET = args.quiet
    if args.sigkill:
        return sigkill_check(args.sigkill)
    log = open(args.worker_log, "w") if args.worker_log else None
    t_start = time.perf_counter()
    before = tree_hash(PROJECT)

    # ---- 1. mutation map -------------------------------------------------------------
    mutants = all_mutants()
    by_id = {m.id: m for m in mutants}
    assert len(by_id) == len(mutants), "mutant id collision"
    say(f"== Mutation map ({len(mutants)} mutants) ==")
    for mod in sorted({m.module for m in mutants}):
        ms = [m for m in mutants if m.module == mod]
        c = Counter(m.region for m in ms)
        say(f"  {mod:14} runtime={c['runtime']:3}  import-time={c['import-time']:3}")
    say("  import-time mutants (mutmut 3 cannot generate these):")
    for m in mutants:
        if m.region == "import-time":
            say(f"    {m.id} {m.module}:{m.line:<3} {m.scope:10} {m.before!r} -> {m.after!r}")

    # ---- 2. baseline + coverage (fresh, pristine) ----------------------------------
    cov_w = Worker(record_imports=True, conflict=args.conflict, log=log)
    say(f"\n== Baseline/coverage worker: startup {cov_w.startup:.2f}s, "
        f"{len(cov_w.ready['tests'])} tests collected once ==")
    say(f"  instrumented modules: {cov_w.ready['instrumented']}")
    if cov_w.ready["bypassed"]:
        for mod, loader in cov_w.ready["bypassed"].items():
            say(f"  !! INSTRUMENTATION BYPASSED: {mod} was loaded by {loader}; its mutants cannot be "
                f"activated -> reported as 'not instrumented', never as survived")
            AUDIT.append((mod, "bypass detected", f"loaded by {loader}"))
    cov = cov_w.request({"op": "coverage"}, 120)["coverage"]
    cov_w.close()
    bad = {t: c["msg"] for t, c in cov.items() if not c["passed"]}
    if bad:
        say(f"  BASELINE FAILED: {bad}")
        return 2
    import_reached = set(cov_w.ready["import_reached"])
    covering = {}
    for t, c in cov.items():
        for mid in c["reached"]:
            covering.setdefault(mid, []).append(t)
    dur = {t: c["dur"] for t, c in cov.items()}
    by_speed = sorted(cov, key=dur.get)
    say(f"  baseline: all {len(cov)} tests pass; suite time {sum(dur.values()):.3f}s")
    bypassed_mods = set(cov_w.ready["bypassed"])

    verdicts = {}

    def record(m, v, path):
        verdicts[m.id] = {**v, "path": path}
        say(f"  {m.id} {m.module}:{m.line:<3} {m.op:24} {m.before!r:>22} -> {m.after!r:<22} "
            f"=> {v['verdict'].upper()}: {v['detail']}")

    # ---- 3. runtime mutants: warm worker, in-process switching, audited -------------
    say("\n== Runtime (function-body) mutants: warm worker, no fork ==")
    warm = Worker(log=log)
    for m in [m for m in mutants if m.region == "runtime"]:
        if m.module in bypassed_mods:
            record(m, {"verdict": "not instrumented", "detail": "module bypassed overlay"}, "-")
            continue
        tests = sorted(covering.get(m.id, []), key=dur.get)
        if not tests:
            record(m, {"verdict": "no coverage", "detail": "no test reaches this mutation point"}, "-")
            continue
        budget = 10 * sum(dur[t] for t in tests) + 1.0
        t0 = time.perf_counter()
        try:
            r = warm.request({"op": "run", "mutant": m.id, "tests": tests, "confirm": True,
                              "clear_hits": True}, budget)
        except Timeout:
            warm.kill()
            warm = Worker(log=log)
            STATS["warm_recycled"] += 1
            v = run_fresh(m, tests, 2 * budget, "re-confirmed in fresh worker (VER-8)", log)
            AUDIT.append((m.id, "timeout in warm worker -> re-run fresh with 2x budget", v["verdict"]))
            record(m, v if v["verdict"] == "timeout" else v, "warm->fresh")
            continue
        except Crash as c:
            warm = Worker(log=log)
            STATS["warm_recycled"] += 1
            v = run_fresh(m, tests, budget, "", log)
            AUDIT.append((m.id, f"warm worker died ({crash_name(c.rc)}) -> re-run fresh", v["verdict"]))
            record(m, v, "warm->fresh")
            continue
        TIMES["warm"].append(time.perf_counter() - t0)
        v = classify(r, fresh=False)
        if v["verdict"] in ("suspect", "not activated"):
            # Escalate to the safe path (AI-2 direction: only ever towards more isolation).
            reason = v["detail"]
            if v["verdict"] == "suspect":
                warm.kill()
                warm = Worker(log=log)
                STATS["warm_recycled"] += 1
            v2 = run_fresh(m, tests, budget, f"escalated: {v['verdict']} in warm worker", log)
            AUDIT.append((m.id, f"warm verdict '{v['verdict']}' ({reason}) -> fresh", v2["verdict"]))
            record(m, v2, "warm->fresh")
            continue
        record(m, v, "warm")
    warm.close()

    # ---- 4. import-time mutants: fresh-import worker ---------------------------------
    say("\n== Import-time mutants: fresh-import worker per mutant ==")
    for m in [m for m in mutants if m.region == "import-time"]:
        if m.module in bypassed_mods:
            record(m, {"verdict": "not instrumented", "detail": "module bypassed overlay"}, "-")
            continue
        if m.id not in import_reached:
            record(m, {"verdict": "no coverage", "detail": "never evaluated at import"}, "-")
            continue
        budget = 10 * sum(dur.values()) + 1.0
        # Per-test attribution of import-time code is unknown: run every test, fastest first.
        record(m, run_fresh(m, by_speed, budget, "", log), "fresh")

    # ---- 5. survivor re-confirmation in a pristine interpreter, full suite (VER-4) -----
    say("\n== Survivor re-confirmation: pristine fresh worker, FULL suite ==")
    for mid, v in list(verdicts.items()):
        if v["verdict"] != "survived":
            continue
        m = by_id[mid]
        v2 = run_fresh(m, by_speed, 10 * sum(dur.values()) + 1.0, "found only by full-suite re-run", log)
        if v2["verdict"] != "survived":
            AUDIT.append((mid, "survivor re-confirmation changed verdict", v2["verdict"]))
            record(m, v2, v["path"] + "+reconfirm")
        else:
            verdicts[mid]["detail"] += " (re-confirmed: full suite, pristine)"
            say(f"  {mid} survived (re-confirmed)")

    # ---- 6. reports --------------------------------------------------------------------
    after = tree_hash(PROJECT)
    counts = Counter(v["verdict"] for v in verdicts.values())
    killed = sum(n for k, n in counts.items() if k.startswith("killed"))
    survived = counts["survived"]
    say("\n== Verdicts (VER-1 taxonomy, nothing merged) ==")
    for k, n in sorted(counts.items()):
        say(f"  {k:22} {n}")
    score = killed / (killed + survived) if killed + survived else 0
    say(f"  score = killed/(killed+survived) = {killed}/{killed + survived} = {score:.0%} "
        f"(timeouts, crashes, suspects, unviable, no-coverage reported separately)")

    say("\n== Trust report (VER-9) ==")
    for mid, event, outcome in AUDIT:
        say(f"  {mid}: {event} => {outcome}")
    say(f"  workers started: {STATS['workers_started']}, warm workers recycled: {STATS['warm_recycled']}")
    say(f"  platform: {sys.platform}, python {sys.version.split()[0]}, fork used: never")

    avg = lambda xs: (sum(xs) / len(xs)) if xs else 0  # noqa: E731
    say("\n== Cost per mutant ==")
    say(f"  warm (in-process switch): n={len(TIMES['warm'])}  mean {avg(TIMES['warm']) * 1000:.1f} ms")
    say(f"  fresh-import worker:      n={len(TIMES['fresh'])}  mean {avg(TIMES['fresh']) * 1000:.1f} ms "
        f"(of which interpreter+pytest startup {avg(TIMES['fresh_startup']) * 1000:.1f} ms)")
    say(f"  total wall time {time.perf_counter() - t_start:.1f}s")

    say("\n== Working tree (EXE-4) ==")
    say(f"  tree hash before {before}  after {after}  -> {'UNCHANGED' if before == after else 'CHANGED!'}")

    if args.compare:
        compare_naive(mutants, covering, dur, verdicts, log)

    gate = 0
    if counts["crashed"]:
        say(f"\nRUN FAILED (VER-2): {counts['crashed']} crashed mutant(s); crashes are never kills.")
        gate = 3
    return gate


def compare_naive(mutants, covering, dur, verdicts, log):
    """What a warm in-process-switching tool WITHOUT the audit layer would have reported."""
    say("\n== Counterfactual: same warm worker, audits OFF (no confirm, no activation check, "
        "no recycle, no survivor re-run) ==")
    w = Worker(log=log)
    wrong = 0
    for m in [m for m in mutants if m.region == "runtime"]:
        tests = sorted(covering.get(m.id, []), key=dur.get)
        if not tests:
            continue
        budget = 10 * sum(dur[t] for t in tests) + 1.0
        try:
            r = w.request({"op": "run", "mutant": m.id, "tests": tests, "clear_hits": True}, budget)
            naive = "killed" if r["failed"] else "survived"
        except Timeout:
            w.kill(); w = Worker(log=log); naive = "timeout"
        except Crash:
            w = Worker(log=log); naive = "crashed"
        audited = verdicts[m.id]["verdict"]
        same = audited.startswith(naive)
        if not same:
            wrong += 1
            say(f"  {m.id} {m.module}:{m.line:<3} {m.before!r} -> {m.after!r}: naive={naive.upper()}  "
                f"audited={audited.upper()}")
    w.close()
    say(f"  => {wrong} wrong verdict(s) out of "
        f"{sum(1 for m in mutants if m.region == 'runtime' and covering.get(m.id))} without the audit layer")


def sigkill_check(after_s):
    root_before = tree_hash(PROJECT)
    env = dict(os.environ, LYSIS_SPIKE_PRINT_PIDS="1")
    p = subprocess.Popen([sys.executable, __file__, "--quiet"], stdout=subprocess.PIPE, text=True, env=env)
    pids = []
    threading.Thread(target=lambda: [pids.append(int(l.split()[1])) for l in p.stdout
                                     if l.startswith("WORKER_PID")], daemon=True).start()
    time.sleep(after_s)
    p.kill()  # TerminateProcess on Windows, SIGKILL on POSIX: no handler runs
    p.wait()
    print(f"killed supervisor after {after_s}s; it had started {len(pids)} worker(s)")
    time.sleep(7)  # worker watchdog grace period is 5s
    alive = [pid for pid in pids if pid_alive(pid)]
    print(f"orphaned workers still alive after 7s: {alive or 'none'}")
    after = tree_hash(PROJECT)
    print(f"tree hash before {root_before} after {after} -> {'UNCHANGED' if after == root_before else 'CHANGED!'}")
    return 0 if (after == root_before and not alive) else 1


def pid_alive(pid):
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main())
