"""PROTOTYPE (throwaway) - lysis code-swap spike supervisor.

Question: can per-function mutant activation by swapping code objects (INS-6), with the target modules
imported as plain uninstrumented code, replace inline guards in the warm worker, keeping verdicts identical
under the v0.7 audits, keeping INS-1/3/4, and with activation evidence for VER-5? Which function-body
mutation points can it not reach, and what does it cost?

Variants per sampled function-body mutant (both under v0.7 rules: worker-lifetime session fixtures,
warm-up, gc.freeze() after the warm-up, boundary gc.collect(), the narrowed recycle trigger, VER-3, VER-5,
VER-7a/b, VER-8, VER-10 escalation to the same fresh-import path):
  guard   inline guards in every mutated expression (all previous spikes)
  swap    no instrumentation; the mutant's code objects are swapped into the live functions (swap.py)
  c       oracle: fresh interpreter, mutant on before import, covering tests in suite order
"""
import argparse
import hashlib
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lysis_spike.mutate import list_mutants, instrument  # noqa: E402
from lysis_spike.swap import Swapper, target_shape  # noqa: E402

N_BODY = 200
N_SHAPE = 60       # oversample: up to this many body mutants whose code is not a plain top-level def/method
N_ORACLE = 40      # oracle on a seeded subset (previous spikes established guard ~ oracle); plus every disagreement
POOL = 4
SCRATCH = "C:/Users/jonny/AppData/Local/Temp/claude/s/855261726022/scratchpad"
OLD_REAL = "C:/Users/jonny/AppData/Local/Temp/claude/s/323248132869/scratchpad/real"
OLD_SESS = "C:/Users/jonny/AppData/Local/Temp/claude/s/844112927846/scratchpad"

# Clones and venvs of the earlier spikes, used read-only, same pins (CPython 3.13.1, pytest 9.2.0 / conn 8.4.2).
PROJECTS = {
    "mit": dict(seed=20261211, dir=f"{OLD_REAL}/mit", venv=f"{OLD_REAL}/venv-mit", src=".",
                targets="more_itertools", pkg="more_itertools", args=["tests"]),
    "dateutil": dict(seed=20261212, dir=f"{OLD_REAL}/dateutil", venv=f"{OLD_REAL}/venv-dateutil", src="src",
                     targets="dateutil", pkg="src/dateutil",
                     args=["tests", "--ignore=tests/property",
                           "--deselect=tests/test_imports.py::test_version_matches_distribution_metadata",
                           "--deselect=tests/test_imports.py::test_import_without_six"]),
    "werkzeug": dict(seed=20261213, dir=f"{OLD_REAL}/werkzeug", venv=f"{OLD_REAL}/venv-werkzeug", src="src",
                     targets="werkzeug", pkg="src/werkzeug", args=["tests", "-m", "not dev_server"]),
    "conn": dict(seed=20261214, dir=f"{OLD_SESS}/clones/connexion", venv=f"{OLD_SESS}/venv-conn", src=".",
                 targets="connexion", pkg="connexion",
                 args=["tests", "--deselect=tests/test_api.py::test_remote_api",
                       "--deselect=tests/test_api.py::test_relative_refs[openapi.yaml]",
                       "--deselect=tests/test_api.py::test_relative_refs[swagger.yaml]",
                       "--deselect=tests/test_references.py::test_resolve_invalid_reference"]),
    "pint": dict(seed=20261215, dir=f"{OLD_SESS}/clones/pint", venv=f"{OLD_SESS}/venv-pint", src=".",
                 targets="pint", exclude="pint.testsuite", pkg="pint", ver7a="narrow",
                 args=["pint/testsuite", "-p", "no:benchmark", "--ignore=pint/testsuite/benchmarks"]),
}

MAIN = ("guard", "swap")
VARIANTS = {"guard": "guard", "swap": "swap", "swap-noborn": "swap"}  # swap-noborn: ablation, closures born under a mutant are not reverted
LIFETIME = "worker"

BOOT = (f"import sys; sys.path.insert(0, {str(HERE)!r}); "
        f"from lysis_spike.worker import main; main()")

class Crash(Exception):
    def __init__(self, rc):
        self.rc = rc


class Timeout(Exception):
    pass


def crash_name(rc):
    names = {0xC0000005: "ACCESS_VIOLATION", 0xC00000FD: "STACK_OVERFLOW", 3: "exit 3 (abort/raise)",
             86: "worker watchdog exit", 1: "exit 1"}
    return names.get(rc & 0xFFFFFFFF if rc and rc > 0 else rc, f"exit code {rc}")


# ------------------------------------------------------------------------- PERF-5 resource monitor
def dynamic_port_range():
    try:
        out = subprocess.run(["netsh", "int", "ipv4", "show", "dynamicport", "tcp"], capture_output=True,
                             text=True).stdout
        nums = [int(x) for x in re.findall(r":\s*(\d+)", out)]
        return nums[0], nums[1]
    except Exception:  # noqa: BLE001
        return 49152, 16384


def time_wait_count():
    out = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True).stdout
    return sum(1 for ln in out.splitlines() if "TIME_WAIT" in ln and ("127.0.0.1" in ln or "[::1]" in ln))


class ResMon:
    """PERF-5: caps worker parallelism by an OS-wide resource. On Windows: loopback sockets in TIME_WAIT
    against the dynamic port range (each asyncio loop's self-pipe is a loopback TCP pair). A job reserves
    its estimated socket use (per-test rate from the baseline x tests) until it ends; after that its
    sockets show up in the TIME_WAIT count. A job starts only if count + reserved + estimate stays under
    the threshold (always allow one job, so nothing deadlocks)."""

    def __init__(self, enabled=True, frac=0.5, per_test=0.0, per_start=8.0):
        self.start_port, self.range = dynamic_port_range()
        self.threshold = frac * self.range
        self.enabled = enabled
        self.per_test = per_test
        self.per_start = per_start
        self.count = time_wait_count()
        self.peak = self.count
        self.reserved = 0.0
        self.running = 0
        self.waited = 0.0
        self.waits = 0
        self.cond = threading.Condition()
        self._stop = False
        threading.Thread(target=self._poll, daemon=True).start()

    def _poll(self):
        while not self._stop:
            c = time_wait_count()
            with self.cond:
                self.count = c
                self.peak = max(self.peak, c)
                self.cond.notify_all()
            time.sleep(1.0)

    def stop(self):
        self._stop = True

    @contextmanager
    def slot(self, n_tests, starts=0):
        est = self.per_test * n_tests + self.per_start * starts
        if not self.enabled:
            yield
            return
        t0 = time.perf_counter()
        with self.cond:
            waited = False
            while self.running and self.count + self.reserved + est > self.threshold:
                waited = True
                self.cond.wait(2.0)
            self.reserved += est
            self.running += 1
        dt = time.perf_counter() - t0
        if waited:
            with self.cond:
                self.waited += dt
                self.waits += 1
        try:
            yield
        finally:
            with self.cond:
                self.reserved -= est
                self.running -= 1
                self.cond.notify_all()

    def wait_below(self, frac=None):
        """VER-8: start a confirming worker only once the monitor is below its threshold."""
        lim = (frac or 0.25) * self.range
        t0 = time.perf_counter()
        while True:
            with self.cond:
                if self.count + self.reserved < lim:
                    break
                self.cond.wait(2.0)
        return time.perf_counter() - t0


ENV_STALL = [("_fallback_socketpair", "asyncio self-pipe socketpair fallback (loopback TCP accept)"),
             ("_make_self_pipe", "asyncio self-pipe creation")]


def classify_dump(text):
    if not text:
        return None
    for pat, why in ENV_STALL:
        if pat in text and ("accept" in text or "connect" in text):
            return why
    return None


# ------------------------------------------------------------------------------------- context

class Ctx:
    def __init__(self, name, scratch, tag=""):
        self.name = name
        self.p = PROJECTS[name]
        self.scratch = Path(scratch)
        self.root = Path(self.p["dir"])
        self.py = Path(self.p["venv"]) / "Scripts" / "python.exe"
        self.out = HERE / "results" / name
        self.out.mkdir(parents=True, exist_ok=True)
        self.tmp = self.scratch / "tmp" / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.dumps = self.scratch / "dumps" / name
        self.dumps.mkdir(parents=True, exist_ok=True)
        self.log = open(self.scratch / f"{name}-workers.log", "a", encoding="utf-8")
        self.stats = Counter()
        self.lock = threading.Lock()
        self.base_tests = None
        self.base_collect_errors = 0
        self.null_cache = {}
        self.startup_budget = 120
        self.mon = None
        self.events = []  # (kind, detail) log for the trust report

    def save(self, fn, obj):
        (self.out / fn).write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="utf-8")

    def load(self, fn):
        return json.loads((self.out / fn).read_text(encoding="utf-8"))

    def has(self, fn):
        return (self.out / fn).exists()

    def stat(self, k, n=1):
        with self.lock:
            self.stats[k] += n

    def event(self, kind, **kw):
        with self.lock:
            self.events.append({"kind": kind, **kw})

class Worker:
    def __init__(self, ctx, mutant="", record_imports=False, no_instrument=False, lifetime="run", root=None,
                 mode="guard"):
        p = ctx.p
        root = Path(root) if root else ctx.root
        cmd = [str(ctx.py), "-B", "-P", "-s", "-c", BOOT, "--project", str(root), "--src", p["src"],
               "--targets", p["targets"], "--exclude", p.get("exclude", ""), "--extra-path", p.get("extra_path", ""),
               "--pytest-args", json.dumps(p["args"]), "--lifetime", lifetime, "--mode", mode]
        if mutant:
            cmd += ["--mutant", mutant]
        if record_imports:
            cmd.append("--record-imports")
        if no_instrument:
            cmd.append("--no-instrument")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PYTHON", "PYTEST", "VIRTUAL_ENV", "UV_", "DJANGO"))}
        self.tmpdir = tempfile.mkdtemp(dir=ctx.tmp)  # EXE-7: own temp dir; test DBs/tmp_path land here
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0", PYTHONUTF8="1",
                   TEMP=self.tmpdir, TMP=self.tmpdir, **p.get("env", {}))
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=ctx.log, text=True, encoding="utf-8", env=env)
        self.q = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.ready = self.recv(ctx.startup_budget)
        self.startup = time.perf_counter() - t0
        ctx.stat("workers_started")

    def _pump(self):
        for line in self.proc.stdout:
            self.q.put(json.loads(line))
        self.q.put(None)

    def recv(self, timeout):
        try:
            msg = self.q.get(timeout=timeout)
        except queue.Empty:
            self.kill()
            raise Timeout()
        if msg is None:
            rc = self.proc.wait()
            self._rm()
            raise Crash(rc)
        return msg

    def request(self, obj, timeout):
        try:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
        except OSError:
            raise Crash(self.proc.wait())
        return self.recv(timeout)

    def _rm(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def kill(self):
        try:
            self.proc.kill()
            self.proc.wait()
        except Exception:  # noqa: BLE001
            pass
        self._rm()

    def close(self):
        try:
            self.proc.stdin.write('{"op": "exit"}\n')
            self.proc.stdin.close()
            self.proc.wait(30)
        except Exception:  # noqa: BLE001
            self.kill()
        self._rm()

def tree_hash(root):
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if rel.parts and rel.parts[0] == ".git":
            continue
        h.update(str(rel).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def cat(v):
    v = v or "?"
    if v == "killed (collection)":
        return "killed-collection"
    if v.startswith("killed"):
        return "killed"
    if v.startswith("tool error"):
        return "tool error"
    return v


DETECTED = {"killed", "killed-collection", "timeout", "unviable", "crashed"}
UNDETECTED = {"survived", "not activated"}


def flip(x, y):
    return (x in DETECTED and y in UNDETECTED) or (x in UNDETECTED and y in DETECTED)

# -------------------------------------------------------------------------------- baseline
def phase_baseline(ctx):
    """Coverage under a2 chaining with fixture attribution (PERF-2: same lifetime family as the warm workers),
    then per lifetime (run, worker) the suite twice in one worker (VER-7a, PERF-5 timings, loopback-socket
    rate for the monitor), and a fastest-first no-mutant run in a fresh worker (VER-7b)."""
    t0 = time.perf_counter()
    w = Worker(ctx, record_imports=True, lifetime="run")
    r = w.ready
    print(f"[{ctx.name}] coverage worker startup {w.startup:.1f}s, {len(r['tests'])} tests, collect errors "
          f"{len(r['collect_errors'])}, instrumented {len(r['instrumented'])}, errors {r['instrument_errors'] or 'none'}, "
          f"bypassed {r['bypassed'] or 'none'}")
    cov = w.request({"op": "coverage"}, 3600)
    w.close()
    cov_elapsed = time.perf_counter() - t0
    failing = {t: c["msg"] for t, c in cov["coverage"].items() if not c["passed"]}
    print(f"  coverage run {cov_elapsed:.1f}s; failing in coverage mode: {len(failing)}")
    for t, m in list(failing.items())[:15]:
        print(f"    FAIL {t}: {m}")
    tests = r["tests"]
    dur_cov = {t: c["dur"] for t, c in cov["coverage"].items()}
    ff = sorted(tests, key=dur_cov.get)
    passes, order = {}, {}
    for lt in ("run", "worker"):
        w = Worker(ctx, lifetime=lt)
        tw0 = time_wait_count()
        p1 = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False, "per_test": True}, 3600)
        tw1 = time_wait_count()
        p2 = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False, "per_test": True}, 3600)
        w.close()
        nonrerun = [t for t in tests if p1["per_test"][t]["passed"] and not p2["per_test"][t]["passed"]]
        passes[lt] = {"pass1": p1["per_test"], "pass2": p2["per_test"], "suite1": p1["run_elapsed"],
                      "suite2": p2["run_elapsed"], "startup": w.startup, "nonrerun": nonrerun,
                      "fail1": p1["failures"], "fail2": p2["failures"], "time_wait_delta": tw1 - tw0,
                      "teardown_errors": [p1.get("teardown_error"), p2.get("teardown_error")]}
        print(f"  [{lt}] pass1 {p1['run_elapsed']:.1f}s fail {len(p1['failures'])} {p1['failures'][:3]}, pass2 "
              f"{p2['run_elapsed']:.1f}s fail {len(p2['failures'])}, non-re-runnable {len(nonrerun)} {nonrerun[:4]}, "
              f"loopback TIME_WAIT +{tw1 - tw0}")
        if lt == "worker":
            order[lt] = order["run"]
            continue
        w = Worker(ctx, lifetime=lt)
        o = w.request({"op": "run", "mutant": "", "tests": ff, "stop_first": False, "per_test": True}, 3600)
        w.close()
        unsafe = sorted(set(o["failures"]) - set(p1["failures"]))
        order[lt] = {"ff_failures": o["failures"], "unsafe": unsafe, "safe": not unsafe, "elapsed": o["run_elapsed"]}
        print(f"  [{lt}] order safety: new failures fastest-first {unsafe[:5]} -> {'SAFE' if not unsafe else 'UNSAFE'}")
    ctx.save("baseline.json", {"ready": r, "coverage": cov["coverage"], "fix_reach": cov["fix_reach"],
                               "edges": cov["edges"], "scopes": cov["scopes"],
                               "final_teardown_call": cov["final_teardown_call"],
                               "session_events_cov": cov["session_events"],
                               "failing": failing, "cov_elapsed": cov_elapsed, "passes": passes, "order": order})

class Base:
    """Derived baseline facts for one lifetime ('run' or 'worker')."""

    def __init__(self, ctx, lt):
        b = ctx.load("baseline.json")
        self.b = b
        self.tests = b["ready"]["tests"]
        self.pos = {t: i for i, t in enumerate(self.tests)}
        ps = b["passes"]
        cov = b["coverage"]
        self.dur_cov = {t: c["dur"] for t, c in cov.items()}
        self.dur = {t: v["dur"] for t, v in ps[lt]["pass1"].items()}
        self.good = [t for t in self.tests if cov[t]["passed"] and ps[lt]["pass1"][t]["passed"]]
        gs = set(self.good)
        self.nonrerun = set(ps[lt]["nonrerun"])
        scopes = b["scopes"]
        fr = {k: set(v) for k, v in b["fix_reach"].items()}
        self.fix_reach = fr
        deps = defaultdict(set)
        for a, c in b["edges"]:
            deps[a].add(c)

        def closure(keys):
            seen, todo = set(), list(keys)
            while todo:
                k = todo.pop()
                if k in seen:
                    continue
                seen.add(k)
                todo.extend(deps.get(k, ()))
            return seen

        # PERF-2 for fixture-built state: a test covers what its own call reaches, plus the set-up and teardown
        # reach of every non-function fixture in its (static + dynamic) closure, wherever pytest actually ran it.
        self.test_fixtures = {}
        self.covering = defaultdict(list)
        for t in self.tests:
            keys = closure(cov[t]["fixtures"])
            self.test_fixtures[t] = keys
            if t not in gs:
                continue
            reach = set(cov[t]["reached"])
            for k in keys:
                if scopes.get(k, "function") != "function":
                    reach |= fr.get(k + "|setup", set()) | fr.get(k + "|teardown", set())
            for mid in reach:
                self.covering[mid].append(t)
        for mid in self.covering:
            self.covering[mid].sort(key=self.pos.get)
        self.collection_reached = set(b["ready"]["import_reached"])
        # strata
        sess_keys = [k for k, s in scopes.items() if s == "session"]
        self.sess_keys = sess_keys
        self.sess_setup = set().union(*[fr.get(k + "|setup", set()) for k in sess_keys]) if sess_keys else set()
        self.sess_teardown = set().union(*[fr.get(k + "|teardown", set()) for k in sess_keys]) if sess_keys else set()
        self.pkg_setup = set().union(*[fr.get(k + "|setup", set()) for k, s in scopes.items() if s == "package"] or [set()])
        elsewhere = set()
        for t in self.tests:
            elsewhere |= set(cov[t]["call"])
        for k, v in fr.items():
            if not any(k == s + "|setup" for s in sess_keys):
                elsewhere |= v
        self.elsewhere = elsewhere
        self.sess_only = self.sess_setup - elsewhere
        self.sess_also = self.sess_setup & elsewhere
        # which session fixtures each point is built into
        self.point_sess = defaultdict(list)
        for k in sess_keys:
            for mid in fr.get(k + "|setup", ()):
                self.point_sess[mid].append(k)
        self.safe = b["order"][lt]["safe"]
        self.force_order = None
        # VER-7a "narrow" (pint): non-re-runnable tests leave the warm covering set; a warm survivor they also
        # cover escalates fresh with the full set. "as-written": any coverage by one routes the mutant fresh.
        self.ver7a = ctx.p.get("ver7a", "as-written")
        self.suite_time = ps[lt]["suite1"]
        self.lt = lt
        n = max(1, len(self.tests))
        self.tw_per_test = max(0, *[v.get("time_wait_delta", 0) for v in ps.values()]) / n

    def stratum(self, mid, region="runtime"):
        if region != "runtime":
            return "import-time"
        if mid in self.sess_only:
            return "sess-only"
        if mid in self.sess_also:
            return "sess-also"
        return "other"

    def suite_order(self, ts):
        return sorted(ts, key=self.pos.get)

    def ff(self, ts):
        return sorted(ts, key=lambda t: (self.dur_cov.get(t, 1.0), self.pos[t]))

    def order(self, ts):
        if self.force_order == "suite":
            return self.suite_order(ts)
        if self.force_order == "ff":
            return self.ff(ts)
        return self.ff(ts) if self.safe else self.suite_order(ts)

    def budget(self, ts):
        """PERF-5: harness's own no-mutant durations on this lifetime + slack for one failing test and for
        fixture set-up a subset pays (the a2 coverage duration of the slowest test includes its set-up)."""
        s = sum(self.dur.get(t, 1.0) for t in ts)
        setup = max((self.dur_cov.get(t, 1.0) for t in ts), default=1.0)
        return min(10 * s + 3 * setup + 10, 600)

    def full_budget(self):
        return 3 * self.suite_time + 30

    def warmup_tests(self):
        """PERF-1 warm-up: for every session-scoped fixture, the fastest baseline-passing test whose closure
        includes it (greedy cover, fastest first). Parametrized session fixtures can only hold one instance."""
        need = set(self.sess_keys)
        chosen = []
        cov = self.b["coverage"]
        # a skipped test has the fixture in its closure but never sets it up (pint: the fastest tests holding
        # sess_registry were skipped numpy tests, 0.7 ms, nothing reached): only tests that ran count
        ran = [t for t in self.good if cov[t]["reached"] or cov[t]["dur"] > 0.01]
        for t in sorted(ran, key=lambda t: (self.dur.get(t, 1.0), self.pos[t])):
            got = self.test_fixtures[t] & need
            if got:
                chosen.append(t)
                need -= got
            if not need:
                break
        return self.suite_order(chosen), sorted(need)

# ---------------------------------------------------------------------------- run helpers
def classify(r, fresh):
    path = "fresh" if fresh else "warm"
    act = r["activations"]
    if r.get("missing"):
        return {"verdict": "tool error", "detail": f"unknown test ids {r['missing'][:2]}"}
    if r["failed"]:
        if act == 0:
            return {"verdict": "suspect", "reason": "killed-without-activation",
                    "detail": f"{r['killer']} failed but mutant never executed: {r.get('msg')}"}
        if not fresh and not r.get("confirm_ok"):
            return {"verdict": "suspect", "reason": "confirm-failed",
                    "detail": f"killer failed again with mutant OFF: {r.get('confirm_msg')}"}
        return {"verdict": f"killed ({r['kind']})", "killer": r["killer"],
                "detail": f"{r['killer']} [{path}] {r.get('msg')}"}
    if act == 0:
        return {"verdict": "not activated", "reason": "not-activated",
                "detail": f"{r['tests_run']} tests passed, mutated code never ran [{path}]"}
    return {"verdict": "survived", "detail": f"{r['tests_run']} tests passed, activations={act} [{path}]"}


def run_fresh(ctx, mid, tests, budget, lifetime="run", stop_first=True, mutant_on=True, no_instrument=False,
              root=None, dump=False, mon_slot=True):
    """New interpreter; mutant switched on BEFORE import (or no mutant for null runs)."""
    mon = ctx.mon
    cm = mon.slot(len(tests), starts=1) if (mon and mon_slot) else _null()
    with cm:
        return _run_fresh(ctx, mid, tests, budget, lifetime, stop_first, mutant_on, no_instrument, root, dump)


@contextmanager
def _null():
    yield


def _run_fresh(ctx, mid, tests, budget, lifetime, stop_first, mutant_on, no_instrument, root, dump):
    t0 = time.perf_counter()
    lt = "run" if lifetime in ("run", "worker") else lifetime
    try:
        w = Worker(ctx, mutant=mid if (mutant_on and not no_instrument) else "", lifetime=lt,
                   no_instrument=no_instrument, root=root)
    except Crash as c:
        return {"verdict": "crashed", "detail": f"during import/collection: {crash_name(c.rc)}",
                "cost": time.perf_counter() - t0}
    except Timeout:
        return {"verdict": "timeout", "detail": "startup", "cost": time.perf_counter() - t0}
    if len(w.ready["collect_errors"]) > ctx.base_collect_errors:
        w.close()
        return {"verdict": "unviable", "detail": "collection error: " + w.ready["collect_errors"][0][:160],
                "cost": time.perf_counter() - t0, "startup": w.startup}
    got = set(w.ready["tests"])
    if ctx.base_tests is not None and got != ctx.base_tests:
        gone, new = sorted(ctx.base_tests - got), sorted(got - ctx.base_tests)
        w.close()
        if mutant_on:
            return {"verdict": "killed (collection)", "detail": f"collected set changed: -{gone[:2]} +{new[:2]}",
                    "cost": time.perf_counter() - t0, "startup": w.startup}
        return {"verdict": "tool error", "detail": "no-mutant collection differs", "cost": time.perf_counter() - t0}
    req = {"op": "run", "mutant": mid if (mutant_on and not no_instrument) else "", "tests": tests,
           "confirm": False, "stop_first": stop_first}
    dump_path = None
    if dump:
        dump_path = str(ctx.dumps / f"{mid or 'null'}-{uuid.uuid4().hex[:8]}.txt")
        req.update(dump_after=max(1.0, budget - 3), dump_path=dump_path)
    try:
        r = w.request(req, budget)
    except Timeout:
        v = {"verdict": "timeout", "detail": f"no result within {budget:.0f}s [fresh]",
             "cost": time.perf_counter() - t0, "startup": w.startup}
        if dump_path:
            try:
                v["dump"] = Path(dump_path).read_text(encoding="utf-8", errors="replace")[-6000:]
            except OSError:
                v["dump"] = ""
        return v
    except Crash as c:
        dumped = ""
        if dump_path:
            try:
                dumped = Path(dump_path).read_text(encoding="utf-8", errors="replace")[-6000:]
            except OSError:
                pass
        if dumped:  # the budget was reached and faulthandler's watchdog dump took the process down: a timeout
            ctx.stat("crash_during_dump")
            return {"verdict": "timeout", "detail": f"no result within {budget:.0f}s [fresh]; worker died "
                    f"({crash_name(c.rc)}) while faulthandler wrote the stack dump", "dump": dumped,
                    "cost": time.perf_counter() - t0, "startup": w.startup}
        return {"verdict": "crashed", "detail": crash_name(c.rc), "cost": time.perf_counter() - t0,
                "startup": w.startup}
    w.close()
    if no_instrument and mutant_on:
        v = ({"verdict": f"killed ({r['kind']})", "killer": r["killer"], "detail": r.get("msg")} if r["failed"]
             else {"verdict": "survived", "detail": f"{r['tests_run']} tests passed [plain source]"})
    elif mutant_on:
        v = classify(r, fresh=True)
    else:
        v = {"verdict": "failed" if r["failed"] else "passed", "detail": r.get("msg")}
    v.update(cost=time.perf_counter() - t0, startup=w.startup, failures=r["failures"],
             tests_run=r["tests_run"], activations=r["activations"], teardown_error=r.get("teardown_error"))
    return v


def ver8(ctx, mid, tests, budget, v, **kw):
    """VER-8: a timeout counts only after a re-run in a fresh worker started once the resource monitor is
    below its threshold, with a faulthandler stack dump at the budget. PERF-5: a dump showing a known
    environment stall makes it 'tool error (environment)'."""
    if v["verdict"] != "timeout":
        return v
    t0 = time.perf_counter()
    waited = ctx.mon.wait_below() if ctx.mon else 0.0
    c = run_fresh(ctx, mid, tests, budget, dump=True, mon_slot=False, **kw)
    ctx.stat("ver8_confirmations")
    out = dict(c)
    out["ver8"] = {"first": {k: v.get(k) for k in ("verdict", "detail", "cost")}, "waited": waited,
                   "cost": time.perf_counter() - t0}
    if c["verdict"] == "timeout":
        why = classify_dump(c.get("dump"))
        if why:
            out["verdict"] = "tool error (environment)"
            out["detail"] = f"confirming run stalled: {why}"
            ctx.stat("ver8_env_stall")
        else:
            ctx.stat("ver8_confirmed_timeout")
    else:
        ctx.stat("ver8_reverted")
    ctx.event("ver8", mutant=mid, first=v.get("detail"), confirmed=out["verdict"])
    return out


def null_failures(ctx, tests, budget):
    """VER-3 for fresh kills: same tests, same order, no mutant, fresh interpreter; cached per order;
    a timed-out null run is retried with more slack and never cached."""
    key = hashlib.sha256("\n".join(tests).encode()).hexdigest()[:16]
    with ctx.lock:
        if key in ctx.null_cache:
            ctx.stats["null_hits"] += 1
            return set(ctx.null_cache[key]["failures"]), 0.0
    cost = 0.0
    for b in (budget * 2, budget * 6):
        v = run_fresh(ctx, "", tests, b, stop_first=False, mutant_on=False)
        cost += v["cost"]
        ctx.stat("null_runs")
        ctx.stat("null_cost", v["cost"])
        if v["verdict"] != "timeout":
            break
        ctx.stat("null_timeouts")
    fails = v.get("failures") or ([] if v["verdict"] == "passed" else ["<null run " + v["verdict"] + ">"])
    if v["verdict"] != "timeout":
        with ctx.lock:
            ctx.null_cache[key] = {"failures": fails, "cost": v["cost"], "n": len(tests)}
    return set(fails), cost


def fresh_confirmed(ctx, mid, tests, budget):
    v = run_fresh(ctx, mid, tests, budget)
    v = ver8(ctx, mid, tests, budget, v)
    if v["verdict"].startswith("killed (") and v["verdict"] != "killed (collection)":
        fails, cost = null_failures(ctx, tests, budget)
        v["null_cost"] = cost
        if v["killer"] in fails or any(f.startswith("<null run") for f in fails):
            v["unconfirmed"] = v["verdict"]
            v["verdict"] = "suspect"
            v["reason"] = "null-same-order-failed"
            ctx.stat("fresh_kill_rejected_by_null")
        else:
            ctx.stat("fresh_kill_confirmed_by_null")
    return v

def cpu_load():
    out = subprocess.run(["typeperf", r"\Processor(_Total)\% Processor Time", "-sc", "3"],
                         capture_output=True, text=True).stdout
    xs = [float(line.rsplit(",", 1)[1].strip('"')) for line in out.splitlines()[1:]
          if line.startswith('"') and line.count(",") == 1 and not line.startswith('"(PDH')]
    return sum(xs) / len(xs) if xs else 0.0


def wait_quiet(cpu=60.0):
    t0 = time.perf_counter()
    while cpu_load() > cpu:
        time.sleep(10)
    return time.perf_counter() - t0


def phase_quiet(ctx):
    """Load gate the spike found VER-8 lacks: every timeout or environment tool error left in the oracle
    and in each audited file is re-run fresh, one at a time, once total CPU is below 60%. Both results are
    kept; the quiet one replaces the first only in 'results' and the first moves to 'first_pass'."""
    sample = {m["id"]: m for m in ctx.load("sample.json")["sample"]}
    B = Base(ctx, "run")
    ctx.mon = ResMon(enabled=True, per_test=B.tw_per_test)
    files = ["oracle.json"] + sorted(f.name for f in ctx.out.glob("audited-*.json"))
    cache = {}
    for fn in files:
        d = ctx.load(fn)
        changed = 0
        for mid, rec in d["results"].items():
            v = rec if fn == "oracle.json" else rec["final"]
            crash_in_ver8 = cat(v["verdict"]) == "crashed" and "ver8" in v
            if (cat(v["verdict"]) not in ("timeout", "tool error") and not crash_in_ver8) or "quiet" in rec:
                continue
            if mid not in cache:
                waited = wait_quiet()
                q = oracle_one(ctx, B, sample[mid])
                q["quiet_wait"] = waited
                cache[mid] = q
                print(f"  [quiet] {fn} {mid} {v['verdict']} -> {q['verdict']} (waited {waited:.0f}s)", flush=True)
            q = cache[mid]
            if fn == "oracle.json":
                d["results"][mid] = {**q, "first_pass": rec, "quiet": True}
            else:
                rec["quiet"] = {"first_pass": rec["final"], "verdict": q["verdict"]}
                rec["final"] = {k: q.get(k) for k in ("verdict", "detail", "cost", "killer")}
            changed += 1
        if changed:
            ctx.save(fn, d)
        print(f"[{ctx.name}] quiet {fn}: {changed} re-run", flush=True)
    ctx.mon.stop()


def wait_ports(limit=4000):
    t0 = time.perf_counter()
    while time_wait_count() > limit:
        time.sleep(5)
    return time.perf_counter() - t0

# ------------------------------------------------------------------------------------- map
def is_excluded(mod, ex):
    return any(mod == e or mod.startswith(e + ".") for e in ex.split(",") if e)


class _Dummy:
    def hit(self, mid):
        return True


def phase_map(ctx):
    """Mutation map plus, per function-body mutant, the static shape of the code object a swap must reach
    (built offline with swap.py: no live objects)."""
    pkgroot = ctx.root / ctx.p["pkg"]
    srcroot = ctx.root / ctx.p["src"]
    muts, guard_err, per_mod = [], {}, {}
    sw = Swapper(_Dummy(), [])
    for path in sorted(pkgroot.rglob("*.py")):
        rel = path.relative_to(srcroot).with_suffix("")
        mod = ".".join(rel.parts).removesuffix(".__init__")
        if is_excluded(mod, ctx.p.get("exclude", "")):
            continue
        src = path.read_text(encoding="utf-8")
        try:
            ms = list_mutants(src, mod)
        except Exception as e:  # noqa: BLE001
            guard_err[mod] = f"list: {type(e).__name__}: {e}"
            continue
        try:
            instrument(src, mod, str(path), object())
        except Exception as e:  # noqa: BLE001 - the whole module runs uninstrumented under guards (COV-1)
            guard_err[mod] = f"{type(e).__name__}: {e}"
        per_mod[mod] = dict(Counter(m.region for m in ms))
        for m in ms:
            d = m.as_dict()
            d["file"] = str(path.relative_to(ctx.root)).replace("\\", "/")
            d["guard_ok"] = mod not in guard_err
            if m.region == "runtime":
                try:
                    prep = sw.prepare(m.id, mod, str(path), m.scope)
                    d["shape"] = target_shape(prep)
                    d["chain"] = prep.chain
                    d["mismatch"] = prep.mismatch
                    d["freevars_change"] = len(prep.freevars_change)
                    d["build_s"] = prep.build_s
                    d["fast"] = prep.fast
                except Exception as e:  # noqa: BLE001
                    d["shape"] = "build-error"
                    d["build_error"] = f"{type(e).__name__}: {e}"[:200]
            muts.append(d)
    ids = [m["id"] for m in muts]
    dup = [k for k, n in Counter(ids).items() if n > 1]
    body = [m for m in muts if m["region"] == "runtime"]
    info = {"population": len(muts), "body": len(body), "modules": len(per_mod), "guard_errors": guard_err,
            "dup_ids": dup, "shapes": dict(Counter(m.get("shape") for m in body).most_common()),
            "mismatch": sum(1 for m in body if m.get("mismatch")),
            "freevars_change": sum(1 for m in body if m.get("freevars_change")),
            "build_s_mean": sum(m.get("build_s", 0) for m in body) / max(1, len(body)),
            "guard_uninstrumentable_body": sum(1 for m in body if not m["guard_ok"])}
    ctx.save("mutants.json", {"mutants": muts, "info": info})
    print(f"[{ctx.name}] map: {json.dumps(info, indent=1)}")


# ------------------------------------------------------------------------------------- sample
PLAIN_SHAPES = {"def/top", "def/method"}


def phase_sample(ctx):
    muts = ctx.load("mutants.json")["mutants"]
    B = Base(ctx, LIFETIME)
    rng = random.Random(ctx.p["seed"])
    body = [m for m in muts if m["region"] == "runtime" and B.covering.get(m["id"])
            and m["id"] not in B.collection_reached]
    plain = sorted(m["id"] for m in body if m.get("shape") in PLAIN_SHAPES)
    other = sorted(m["id"] for m in body if m.get("shape") not in PLAIN_SHAPES)
    s_other = rng.sample(other, min(len(other), N_SHAPE))
    s_plain = rng.sample(plain, min(len(plain), N_BODY - len(s_other)))
    pick = set(s_other) | set(s_plain)
    sample = [m for m in muts if m["id"] in pick]
    for m in sample:
        m["stratum"] = "plain" if m.get("shape") in PLAIN_SHAPES else "nested-etc"
        m["sess"] = m["id"] in B.sess_setup
    ids = sorted(pick)
    oracle_ids = sorted(random.Random(ctx.p["seed"] + 1).sample(ids, min(N_ORACLE, len(ids))))
    info = {"seed": ctx.p["seed"], "population": len(muts), "body_covered_not_collection": len(body),
            "plain_population": len(plain), "other_population": len(other), "sampled_plain": len(s_plain),
            "sampled_other": len(s_other), "sampled_sess_setup": sum(1 for m in sample if m["sess"]),
            "shapes_population": dict(Counter(m.get("shape") for m in body).most_common()),
            "shapes_sample": dict(Counter(m.get("shape") for m in sample).most_common()),
            "body_reached_during_collection": sum(1 for m in muts if m["region"] == "runtime"
                                                  and m["id"] in B.collection_reached),
            "body_uncovered": sum(1 for m in muts if m["region"] == "runtime" and not B.covering.get(m["id"])),
            "oracle_subset": len(oracle_ids)}
    ctx.save("sample.json", {"info": info, "sample": sample, "oracle_ids": oracle_ids})
    print(f"[{ctx.name}] sample: {json.dumps(info, indent=1)}")


# --------------------------------------------------------------------------------- audited
class Warm:
    """One warm worker under v0.7 rules: warm-up on every (re)start, gc.freeze() after it (swap mode: the
    live-function index is built right before), boundary gc, narrowed recycle trigger."""

    def __init__(self, ctx, B, variant):
        self.ctx, self.B, self.variant = ctx, B, variant
        self.mode = VARIANTS[variant]
        self.w = None
        self.started = 0
        self.warmup_costs = []
        self.start()

    def start(self):
        t0 = time.perf_counter()
        mon = self.ctx.mon
        for attempt in range(3):
            try:
                with (mon.slot(0, starts=1) if mon else _null()):
                    self.w = Worker(self.ctx, lifetime=LIFETIME, mode=self.mode)
                break
            except Timeout:
                self.ctx.stat("warm_start_timeout")
                if attempt == 2:
                    raise
        self.started += 1
        ts, missing = self.B.warmup_tests()
        t1 = time.perf_counter()
        r = {"session_setups": [], "failures": []}
        if ts:
            with (mon.slot(len(ts)) if mon else _null()):
                r = self.w.request({"op": "run", "mutant": "", "tests": ts, "stop_first": False, "gc": True},
                                   self.B.budget(ts) + 60)
        fr = self.w.request({"op": "freeze"}, 600)
        self.warmup_costs.append({"tests": len(ts), "elapsed": time.perf_counter() - t1,
                                  "session_setups": r["session_setups"], "failures": r["failures"],
                                  "startup": self.w.startup, "freeze": fr})
        if r["failures"]:
            self.ctx.event("warmup-failure", failures=r["failures"][:5])
        return time.perf_counter() - t0

    def restart(self):
        self.w.kill()
        return self.start()

    def close(self):
        self.w.close()


def route_for(B, m):
    mid = m["id"]
    cov = B.covering.get(mid, [])
    if m["region"] == "import-time":
        return "import-time"
    if mid in B.collection_reached:
        return "collection-time"
    if set(cov) & B.nonrerun and (B.ver7a != "narrow" or not (set(cov) - B.nonrerun)):
        return "non-rerunnable"
    return None


def audited_one(ctx, B, warm, m, variant):
    mid = m["id"]
    rec = {"region": m["region"], "stratum": m.get("stratum"), "shape": m.get("shape")}
    cov = B.covering.get(mid, [])
    route = route_for(B, m)
    if route:
        ts = B.order(cov) or B.order(B.good)
        v = fresh_confirmed(ctx, mid, ts, 2 * B.budget(ts) + 10)
        rec.update(path="fresh-routed", route=route, final=v, cost=v["cost"] + v.get("null_cost", 0))
        ctx.stat(f"routed:{route}")
        return rec
    nr_cov = bool(set(cov) & B.nonrerun)
    ts = B.order([t for t in cov if t not in B.nonrerun]) if B.ver7a == "narrow" else B.order(cov)
    budget = B.budget(ts)
    t0 = time.perf_counter()
    mon = ctx.mon
    r = None
    try:
        with (mon.slot(len(ts)) if mon else _null()):
            r = warm.w.request({"op": "run", "mutant": mid, "module": m["module"], "scope": m["scope"], "tests": ts, "confirm": True,
                                "clear_hits": True, "gc": True, "born_revert": variant != "swap-noborn"}, budget)
        wv = classify(r, fresh=False)
        rec["warm"] = {**wv, "elapsed": r["elapsed"], "tests_run": r["tests_run"], "activations": r["activations"],
                       "session_setups": r["session_setups"], "teardown_error": r.get("teardown_error"),
                       "confirm_elapsed": r.get("confirm_elapsed"), "gc_elapsed": r.get("gc_elapsed"),
                       "unraisable": r.get("unraisable"), "sess_setup_activations": r.get("sess_setup_activations"),
                       "sess_setup_raised": r.get("sess_setup_raised"), "swap": r.get("swap")}
        if r.get("unraisable"):
            ctx.stat("boundary_unraisable")
            ctx.event("unraisable-at-boundary", mutant=mid, items=r["unraisable"][:3])
        if r.get("swap"):
            ctx.stat(f"swap_reach:{r['swap'].get('reach')}")
            if r["swap"].get("born_closures_reverted"):
                ctx.stat("swap_born_closures_reverted", r["swap"]["born_closures_reverted"])
                ctx.stat("swap_runs_with_born_closures")
            if r["swap"].get("born_live_generators"):
                ctx.stat("swap_born_live_generators", r["swap"]["born_live_generators"])
            if r["swap"].get("stale_live"):
                ctx.stat("swap_stale_live_runs")
    except Timeout:
        wv = {"verdict": "timeout", "reason": "timeout"}
        rec["warm"] = wv
    except Crash as c:
        wv = {"verdict": "crashed", "reason": f"crashed:{crash_name(c.rc)}"}
        rec["warm"] = wv
    warm_cost = time.perf_counter() - t0
    reason = wv.get("reason")
    if B.ver7a == "narrow" and nr_cov and wv.get("verdict") in ("survived", "not activated"):
        reason = "nonrerun-coverage"
        ts = B.order(cov)
        budget = B.budget(ts)
    recycle_cost = 0.0
    if reason:  # VER-10: escalate, don't settle
        recycle = reason in ("confirm-failed", "killed-without-activation", "timeout") or reason.startswith("crashed")
        if recycle:
            recycle_cost = warm.restart()
            ctx.stat("warm_recycled")
            ctx.stat(f"recycle:{reason.split(':')[0]}")
        v = fresh_confirmed(ctx, mid, ts, 2 * budget + 10)
        ctx.stat(f"escalated:{reason}")
        rec.update(path="warm->fresh", escalation=reason, recycled=recycle, final=v,
                   cost=warm_cost + recycle_cost + v["cost"] + v.get("null_cost", 0), warm_cost=warm_cost)
    else:
        rec.update(path="warm", final=wv, cost=warm_cost)
    trig = r and (r.get("sess_setup_activations") or r.get("sess_setup_raised"))
    if trig and not rec.get("recycled"):
        # PERF-1 v0.7: activated inside a session fixture's set-up, or that set-up raised
        rc = warm.restart()
        recycle_cost += rc
        rec["cost"] += rc
        rec["recycled_session"] = {"activations": r.get("sess_setup_activations"),
                                   "raised": r.get("sess_setup_raised")}
        ctx.stat("warm_recycled")
        ctx.stat("recycle:session-setup")
    rec["recycle_cost"] = recycle_cost
    return rec


def phase_audited(ctx, variant, pool=1, monitor=True, tag="", limit=0):
    sample = ctx.load("sample.json")["sample"]
    if limit:
        keep = set(random.Random(ctx.p["seed"] + 3).sample([m["id"] for m in sample], limit))
        sample = [m for m in sample if m["id"] in keep]
    B = Base(ctx, LIFETIME)
    ctx.stats = Counter()
    ctx.events = []
    ctx.null_cache = {}
    ctx.mon = ResMon(enabled=monitor, per_test=B.tw_per_test)
    out = {}
    t_start = time.perf_counter()
    jobs = queue.Queue()
    for m in sample:
        jobs.put(m)
    warms = []
    lock = threading.Lock()

    def loop():
        warm = Warm(ctx, B, variant)
        with lock:
            warms.append(warm)
        while True:
            try:
                m = jobs.get_nowait()
            except queue.Empty:
                break
            rec = audited_one(ctx, B, warm, m, variant)
            with lock:
                out[m["id"]] = rec
            sw = (rec.get("warm") or {}).get("swap") or {}
            print(f"  [{variant}{tag}] {m['id']} {m.get('shape', ''):22} {m['module']}:{m['line']} {m['op']:16} "
                  f"=> {rec['final']['verdict']}"
                  + (f" [{rec.get('route') or rec.get('escalation')}]" if rec['path'] != 'warm' else "")
                  + (f" reach={sw.get('reach')}" if sw else "")
                  + (" [recycle:session]" if rec.get("recycled_session") else ""), flush=True)
        warm.close()

    threads = [threading.Thread(target=loop) for _ in range(pool)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    mon = ctx.mon
    res = {"results": out, "stats": dict(ctx.stats), "events": ctx.events, "null_cache": ctx.null_cache,
           "elapsed": time.perf_counter() - t_start, "order_safe": B.safe, "pool": pool,
           "monitor": {"enabled": mon.enabled, "threshold": mon.threshold, "range": mon.range,
                       "peak_time_wait": mon.peak, "waited": mon.waited, "waits": mon.waits},
           "warm_workers_started": sum(w.started for w in warms),
           "warmup": [c for w in warms for c in w.warmup_costs]}
    mon.stop()
    ctx.mon = None
    ctx.save(f"audited-{variant}{tag}.json", res)
    print(f"[{ctx.name}] audited[{variant}{tag}] {res['elapsed']:.0f}s: "
          f"{Counter(cat(r['final']['verdict']) for r in out.values())} stats {dict(ctx.stats)}")


# -------------------------------------------------------------------------------- oracle
def oracle_tests(B, m, warm_order=False):
    ts = B.covering.get(m["id"]) or B.good
    ts = B.order(ts) if warm_order else B.suite_order(ts)
    return ts, 2 * B.budget(ts) + 10


def oracle_one(ctx, B, m, warm_order=False, mutant_on=True, confirm=True):
    ts, budget = oracle_tests(B, m, warm_order)
    v = run_fresh(ctx, m["id"], ts, budget, mutant_on=mutant_on)
    if confirm and mutant_on:
        v = ver8(ctx, m["id"], ts, budget, v)
    return v


def phase_oracle(ctx, ids=None):
    s = ctx.load("sample.json")
    byid = {m["id"]: m for m in s["sample"]}
    ids = ids if ids is not None else s["oracle_ids"]
    B = Base(ctx, "run")
    prev = ctx.load("oracle.json")["results"] if ctx.has("oracle.json") else {}
    todo = [i for i in ids if i not in prev]
    ctx.mon = ResMon(enabled=True, per_test=B.tw_per_test)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip(todo, ex.map(lambda i: oracle_one(ctx, B, byid[i]), todo)))
    ctx.mon.stop()
    prev.update(res)
    ctx.save("oracle.json", {"results": prev, "elapsed": time.perf_counter() - t0})
    print(f"[{ctx.name}] oracle +{len(todo)} ({time.perf_counter() - t0:.0f}s): "
          f"{Counter(cat(v['verdict']) for v in prev.values())}")


# -------------------------------------------------------------------------------- analyze
def warm_clean(ctx, B, m, mode):
    """A brand-new warm worker under v0.7 (warm-up + freeze), this mutant only."""
    mid = m["id"]
    ts = B.order([t for t in B.covering.get(mid, []) if t not in B.nonrerun]) if B.ver7a == "narrow" \
        else B.order(B.covering.get(mid, []))
    if not ts:
        return {"verdict": "no coverage"}
    try:
        w = Worker(ctx, lifetime=LIFETIME, mode=mode)
        wt, _ = B.warmup_tests()
        if wt:
            w.request({"op": "run", "mutant": "", "tests": wt, "stop_first": False, "gc": True}, B.budget(wt) + 60)
        w.request({"op": "freeze"}, 600)
        r = w.request({"op": "run", "mutant": mid, "module": m["module"], "scope": m["scope"], "tests": ts, "confirm": True,
                       "clear_hits": True, "gc": True}, B.budget(ts) + 60)
        w.close()
    except Timeout:
        return {"verdict": "timeout"}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc)}
    v = classify(r, fresh=False)
    v.update(raw="killed" if r["failed"] else "survived", activations=r["activations"], killer=r.get("killer"),
             msg=r.get("msg"), swap=r.get("swap"))
    return v


def final_cat(rec):
    return cat(rec["final"]["verdict"])


def phase_analyze(ctx):
    s = ctx.load("sample.json")
    byid = {m["id"]: m for m in s["sample"]}
    aud = {v: ctx.load(f"audited-{v}.json")["results"] for v in MAIN if ctx.has(f"audited-{v}.json")}
    g, w = aud["guard"], aud["swap"]
    Bw, Br = Base(ctx, LIFETIME), Base(ctx, "run")
    # every guard/swap disagreement gets the oracle too
    dis_ids = sorted(i for i in g if i in w and final_cat(g[i]) != final_cat(w[i]))
    phase_oracle(ctx, sorted(set(s["oracle_ids"]) | set(dis_ids)))
    orc = ctx.load("oracle.json")["results"]
    ctx.mon = ResMon(enabled=True, per_test=Bw.tw_per_test)
    rows = []
    for mid, m in byid.items():
        r = {"id": mid, "shape": m.get("shape"), "stratum": m.get("stratum"), "sess": m.get("sess"),
             "guard": final_cat(g[mid]), "swap": final_cat(w[mid]),
             "path_guard": g[mid]["path"], "path_swap": w[mid]["path"],
             "esc_guard": g[mid].get("escalation"), "esc_swap": w[mid].get("escalation"),
             "c": cat(orc[mid]["verdict"]) if mid in orc else None}
        gw, ww = g[mid].get("warm") or {}, w[mid].get("warm") or {}
        sw = ww.get("swap") or {}
        r.update(warm_guard=cat(gw.get("verdict")), warm_swap=cat(ww.get("verdict")),
                 act_guard=gw.get("activations"), act_swap=ww.get("activations"),
                 tests_guard=gw.get("tests_run"), tests_swap=ww.get("tests_run"),
                 killer_guard=gw.get("killer"), killer_swap=ww.get("killer"),
                 reach=sw.get("reach"), direct=sw.get("direct"), via=sw.get("via"), stale=sw.get("stale_live"),
                 pre_gens=sw.get("pre_existing_gens"), born=sw.get("born_closures_reverted"),
                 born_gens=sw.get("born_live_generators"))
        # partial reach: both warm, same tests run, same killer (or both passed), but fewer activations under swap
        same_run = (r["tests_guard"] == r["tests_swap"] and r["killer_guard"] == r["killer_swap"]
                    and r["act_guard"] is not None and r["act_swap"] is not None)
        r["act_cmp"] = (None if not same_run else "equal" if r["act_guard"] == r["act_swap"]
                        else "swap-fewer" if r["act_swap"] < r["act_guard"] else "swap-more")
        rows.append(r)
    dis = [r for r in rows if r["guard"] != r["swap"] or (r["c"] and (r["guard"] != r["c"] or r["swap"] != r["c"]))]
    print(f"[{ctx.name}] analyze: {len(dis)} mutants with a disagreement; explaining each")

    def explain(r):
        m = byid[r["id"]]
        return {"c2": oracle_one(ctx, Br, m), "null": oracle_one(ctx, Br, m, mutant_on=False),
                "d": oracle_one(ctx, Bw, m, warm_order=True),
                "clean_guard": warm_clean(ctx, Bw, m, "guard"), "clean_swap": warm_clean(ctx, Bw, m, "swap")}

    with ThreadPoolExecutor(2) as ex:
        exps = list(ex.map(explain, dis))
    for r, e in zip(dis, exps):
        r["explain"] = e
        for v in MAIN:
            if r[v] != r["c"]:
                r[f"label_{v}"] = label(v, r, e, aud[v][r["id"]])
    ctx.mon.stop()
    ctx.save("analysis.json", {"rows": rows, "disagreements": dis})
    summarize(ctx, rows, dis)


def label(v, r, e, rec):
    x, c, c2 = r[v], r["c"], cat(e["c2"]["verdict"])
    if c2 != c:
        return "oracle flaky"
    if e["null"]["verdict"] == "failed":
        return "oracle artefact (test fails with no mutant in this order/subset)"
    if x == "tool error" or "environment" in (rec["final"].get("verdict") or ""):
        return "environment (tool error)"
    if x == "suspect":
        return "audit: suspect (unconfirmed kill), oracle " + c
    d = cat(e["d"]["verdict"])
    if rec["path"] != "warm":
        if d == x:
            return "test-order effect on the fresh path"
        if "timeout" in (x, c):
            return "timeout/budget artefact on the fresh path"
        return "fresh-path verdict differs (no warm state involved)"
    if d == x:
        return "test-order effect (fresh in warm order agrees with warm)"
    if x == "timeout" and c != "timeout":
        return "timeout budget artefact"
    clean = cat(e[f"clean_{v}"]["verdict"])
    other = cat(e["clean_guard" if v == "swap" else "clean_swap"]["verdict"])
    if clean == x:
        if v == "swap" and other == c:
            return f"SWAP MECHANISM: clean swap worker reproduces, clean guard worker agrees with oracle (reach={r.get('reach')})"
        return "warm-path effect, single mutant (clean warm worker reproduces it)"
    if clean == c:
        return f"CROSS-MUTANT STATE LEAK ({v}; clean warm worker agrees with oracle)"
    return "unexplained"


def summarize(ctx, rows, dis):
    s = {"n": len(rows)}
    for st in ("plain", "nested-etc", "all"):
        rs = [r for r in rows if st == "all" or r["stratum"] == st]
        s[f"guard_vs_swap|{st}"] = {"n": len(rs), "dis": sum(1 for r in rs if r["guard"] != r["swap"]),
                                    "flips": sum(1 for r in rs if flip(r["guard"], r["swap"]))}
        for v in MAIN:
            rc = [r for r in rs if r["c"]]
            s[f"{v}_vs_c|{st}"] = {"n": len(rc), "dis": sum(1 for r in rc if r[v] != r["c"]),
                                   "flips": sum(1 for r in rc if flip(r[v], r["c"]))}
    s["warm_guard_vs_warm_swap"] = sum(1 for r in rows if r["warm_guard"] != r["warm_swap"])
    s["act_cmp"] = dict(Counter(r["act_cmp"] for r in rows))
    s["reach"] = dict(Counter(r["reach"] for r in rows))
    s["reach_by_shape"] = {sh: dict(Counter(r["reach"] for r in rows if r["shape"] == sh))
                           for sh in sorted({r["shape"] for r in rows})}
    for v in MAIN:
        s[f"verdicts_{v}"] = dict(Counter(r[v] for r in rows))
        s[f"paths_{v}"] = dict(Counter(r[f"path_{v}"] for r in rows))
        s[f"escalations_{v}"] = dict(Counter(r[f"esc_{v}"] for r in rows if r[f"esc_{v}"]))
        s[f"labels_{v}"] = dict(Counter(r.get(f"label_{v}") for r in dis if r.get(f"label_{v}")))
    s["verdicts_c"] = dict(Counter(r["c"] for r in rows if r["c"]))
    s["born_closure_runs"] = sum(1 for r in rows if r["born"])
    s["pre_gens_runs"] = sum(1 for r in rows if r["pre_gens"])
    s["stale_runs"] = sum(1 for r in rows if r["stale"])
    def strkeys(o):
        return {str(k): strkeys(v) for k, v in o.items()} if isinstance(o, dict) else o
    s = strkeys(s)
    ctx.save("summary.json", s)
    print(json.dumps(s, indent=1))
    for r in dis:
        print(f"  {r['id']} {r['shape']:22} guard={r['guard']} swap={r['swap']} c={r['c']} reach={r['reach']} "
              f"act g/s={r['act_guard']}/{r['act_swap']} | "
              + " | ".join(f"{v}:{r.get('label_' + v)}" for v in MAIN if r.get('label_' + v)))


def phase_ablation(ctx):
    """swap-noborn (closures created under a mutant keep the mutant's code after the boundary) against swap and
    guard. Every disagreement: oracle, clean swap worker (this mutant only)."""
    byid = {m["id"]: m for m in ctx.load("sample.json")["sample"]}
    nb = ctx.load("audited-swap-noborn.json")["results"]
    sw = ctx.load("audited-swap.json")["results"]
    gd = ctx.load("audited-guard.json")["results"]
    Bw, Br = Base(ctx, LIFETIME), Base(ctx, "run")
    rows = []
    for mid, rec in nb.items():
        w = (rec.get("warm") or {}).get("swap") or {}
        rows.append({"id": mid, "noborn": final_cat(rec), "swap": final_cat(sw[mid]), "guard": final_cat(gd[mid]),
                     "born_left": w.get("born_closures_reverted", 0), "path": rec["path"],
                     "esc": rec.get("escalation")})
    dis = [r for r in rows if r["noborn"] != r["swap"]]
    ctx.mon = ResMon(enabled=True, per_test=Bw.tw_per_test)
    for r in dis:
        m = byid[r["id"]]
        r["c"] = cat(oracle_one(ctx, Br, m)["verdict"])
        r["clean_swap"] = cat(warm_clean(ctx, Bw, m, "swap")["verdict"])
        r["label"] = ("CROSS-MUTANT LEAK via a closure born under an earlier mutant"
                      if r["clean_swap"] == r["swap"] == r["c"] else "other")
    ctx.mon.stop()
    # which earlier mutants left closures behind, in run order per worker is not recorded: count them
    out = {"n": len(rows), "dis_vs_swap": len(dis), "flips_vs_swap": sum(1 for r in dis if flip(r["noborn"], r["swap"])),
           "dis_vs_guard": sum(1 for r in rows if r["noborn"] != r["guard"]),
           "runs_leaving_closures": sum(1 for r in rows if r["born_left"]),
           "closures_left": sum(r["born_left"] for r in rows),
           "escalations": dict(Counter(r["esc"] for r in rows if r["esc"])),
           "labels": dict(Counter(r.get("label") for r in dis)), "disagreements": dis}
    ctx.save("ablation-noborn.json", out)
    print(json.dumps(out, indent=1))


# --------------------------------------------------------------------------------- timing
def phase_timing(ctx, reps=3):
    """Idle machine: full suite, no mutant, in one warm worker (worker lifetime): plain harness (no
    instrumentation), inline guards, swap mode. Then the pure swap cost per mutant (activate + revert with
    no tests) in a warm worker after a full pass, with the frozen-heap index and without it."""
    wait_quiet(30.0)
    res = {}
    for _ in range(reps):
        for name, kw in [("plain", dict(no_instrument=True)), ("guard", dict()), ("swap", dict(mode="swap"))]:
            wait_ports()
            w = Worker(ctx, lifetime=LIFETIME, **kw)
            tests = w.ready["tests"]
            r = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False}, 3600)
            w.close()
            res.setdefault(name, []).append({"startup": w.startup, "suite": r["run_elapsed"],
                                             "failed": len(r["failures"]), "n": len(tests)})
    sample = ctx.load("sample.json")["sample"]
    rng = random.Random(ctx.p["seed"] + 7)
    few = rng.sample(sample, min(60, len(sample)))
    for frozen, lean in ((True, False), (True, True), (False, False)):
        wait_quiet(30.0)
        w = Worker(ctx, lifetime=LIFETIME, mode="swap")
        w.request({"op": "run", "mutant": "", "tests": w.ready["tests"], "stop_first": False}, 3600)
        fr = w.request({"op": "freeze"}, 600) if frozen else None
        rows = []
        for m in few:
            t0 = time.perf_counter()
            r = w.request({"op": "run", "mutant": m["id"], "module": m["module"], "scope": m["scope"], "tests": [],
                           "gc": False, "lean": lean}, 600)
            sw = r.get("swap") or {}
            rows.append({"id": m["id"], "rt": time.perf_counter() - t0,
                         **{k: sw.get(k) for k in ("reach", "build_s", "scan_s", "activate_s", "revert_s")}})
        w.close()
        res[f"swapcost_{'frozen' if frozen else 'unfrozen'}{'_lean' if lean else ''}"] = {"freeze": fr, "rows": rows}
    # the guard's per-mutant switch cost on the same mutants: assigning SWITCH.id (round trip with no tests)
    w = Worker(ctx, lifetime=LIFETIME)
    w.request({"op": "run", "mutant": "", "tests": w.ready["tests"], "stop_first": False}, 3600)
    w.request({"op": "freeze"}, 600)
    rows = []
    for m in few:
        t0 = time.perf_counter()
        w.request({"op": "run", "mutant": m["id"], "tests": [], "gc": False}, 600)
        rows.append({"id": m["id"], "rt": time.perf_counter() - t0})
    w.close()
    res["guardcost"] = {"rows": rows}
    ctx.save("timing.json", res)
    med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None  # noqa: E731
    for k in ("plain", "guard", "swap"):
        print(f"[{ctx.name}] timing {k}: suite best {min(x['suite'] for x in res[k]):.2f}s, "
              f"startup best {min(x['startup'] for x in res[k]):.2f}s")
    print(f"[{ctx.name}] guardcost: round trip {med([x['rt'] for x in res['guardcost']['rows']]) * 1000:.1f} ms")
    for k in ("swapcost_frozen", "swapcost_frozen_lean", "swapcost_unfrozen"):
        rows = res[k]["rows"]
        print(f"[{ctx.name}] {k}: median build {med([x['build_s'] or 0 for x in rows]) * 1000:.1f} ms, scan "
              f"{med([x['scan_s'] or 0 for x in rows]) * 1000:.1f} ms, activate {med([x['activate_s'] or 0 for x in rows]) * 1000:.1f} ms, "
              f"revert {med([x['revert_s'] or 0 for x in rows]) * 1000:.1f} ms, round trip {med([x['rt'] for x in rows]) * 1000:.1f} ms")


def phase_overhead(ctx, passes=3):
    """Idle machine: three consecutive full passes in ONE worker per mode, so pass 1 (lazy imports, which guard
    mode instruments mid-suite) separates from the steady state (passes 2-3: pure guard cost)."""
    res = {}
    for name, kw in [("plain", dict(no_instrument=True)), ("guard", dict()), ("swap", dict(mode="swap"))]:
        wait_quiet(30.0)
        wait_ports()
        w = Worker(ctx, lifetime=LIFETIME, **kw)
        tests = w.ready["tests"]
        res[name] = {"startup": w.startup, "passes": []}
        for _ in range(passes):
            r = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False}, 3600)
            res[name]["passes"].append({"suite": r["run_elapsed"], "failed": len(r["failures"])})
        w.close()
        print(f"[{ctx.name}] overhead {name}: startup {w.startup:.2f}s, passes "
              + ", ".join(f"{p['suite']:.2f}s" for p in res[name]["passes"]), flush=True)
    ctx.save("overhead.json", res)
    for k in ("guard", "swap"):
        print(f"[{ctx.name}] overhead {k}/plain: pass1 {res[k]['passes'][0]['suite'] / res['plain']['passes'][0]['suite']:.2f}x, "
              f"steady {min(p['suite'] for p in res[k]['passes'][1:]) / min(p['suite'] for p in res['plain']['passes'][1:]):.2f}x")


PHASES = ["map", "baseline", "sample", "audited", "oracle", "quiet", "analyze", "ablation", "timing", "overhead"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--scratch", default=SCRATCH)
    ap.add_argument("--phase", required=True)
    ap.add_argument("--variant", default="swap", choices=list(VARIANTS))
    ap.add_argument("--pool", type=int, default=2)
    ap.add_argument("--tag", default="")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    ctx = Ctx(args.project, args.scratch)
    phases = args.phase.split(",")
    before = tree_hash(ctx.root)
    if ctx.has("baseline.json"):
        rd = ctx.load("baseline.json")["ready"]
        ctx.base_collect_errors = len(rd["collect_errors"])
        ctx.base_tests = set(rd["tests"])
        ctx.startup_budget = max(180, 10 * ctx.load("baseline.json")["passes"]["run"]["startup"])
    for ph in phases:
        t0 = time.perf_counter()
        print(f"===== [{ctx.name}] phase {ph}", flush=True)
        if ph == "audited":
            phase_audited(ctx, args.variant, pool=args.pool, tag=args.tag, limit=args.limit)
        else:
            globals()[f"phase_{ph}"](ctx)
        if ph == "baseline":
            rd = ctx.load("baseline.json")["ready"]
            ctx.base_collect_errors = len(rd["collect_errors"])
            ctx.base_tests = set(rd["tests"])
        print(f"===== [{ctx.name}] phase {ph} done in {time.perf_counter() - t0:.0f}s", flush=True)
    after = tree_hash(ctx.root)
    print(f"[{ctx.name}] tree hash before {before} after {after} -> {'UNCHANGED' if before == after else 'CHANGED!'}")
    with open(ctx.out / "treehash.log", "a") as f:
        f.write(f"{time.strftime('%H:%M:%S')} {','.join(phases)} {args.variant} {args.tag} {before} {after}\n")
    return 0 if before == after else 1


if __name__ == "__main__":
    sys.exit(main())
