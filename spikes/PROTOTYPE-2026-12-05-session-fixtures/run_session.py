"""PROTOTYPE (throwaway) - lysis session-fixtures spike supervisor.

Question: when a suite's session-scoped fixtures are built by the code under test, does PERF-1 as
written in v0.6 (session fixtures live as long as the warm worker, with a no-mutant warm-up, a recycle
rule and a boundary gc.collect()) still give verdicts that agree with a fresh-interpreter oracle, and
at what cost? Do points that run during a session fixture's set-up need routing to the fresh path?

Variants per sampled mutant (all audited: v0.5/v0.6 rules VER-3, VER-5, VER-7a/b, VER-10, EXE-1,
VER-8 for every timeout):
  a3raw    session fixtures for the worker's lifetime; no warm-up, no recycle, no boundary gc
           (= the stateful-suites spike's a3)
  a3nowarm a3 without the warm-up (recycle + gc on): how often recycling fires without a warm-up
  a3       PERF-1 v0.6: warm-up + recycle + boundary gc.collect()
  a3route  a3 + every point coverage saw running during a session fixture's set-up goes fresh
  a2       fixtures torn down at every mutant boundary (reference)
  c        oracle: fresh interpreter, mutant on before import, covering tests in suite order
  c'       uninstrumented oracle (subsample): mutant as plain source in a disposable copy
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
from lysis_spike.mutate import list_mutants, instrument, mutated_source  # noqa: E402

N_BODY = 200
N_SESS_MIN = 60
N_SESS_MAX = 80
N_IMPORT = 30
N_CPRIME = 30
POOL = 4
SCRATCH = "C:/Users/jonny/AppData/Local/Temp/claude/s/844112927846/scratchpad"
PREV = "spike/stateful-suites-2026-12-04"
PREVDIR = "spikes/PROTOTYPE-2026-12-04-stateful-suites/results"

PROJECTS = {
    "guardian": dict(seed=20261207, dir="clones/guardian", venv="venv-guardian", src=".", targets="guardian",
                     exclude="guardian.testapp", pkg="guardian", extra_path=f"{SCRATCH}/shims",
                     args=["guardian/testapp/tests", "--ds=guardian_spike_settings"]),
    "dot": dict(seed=20261210, dir="clones/dot", venv="venv-dot", src=".", targets="oauth2_provider",
                pkg="oauth2_provider",
                args=["tests", "-o", "addopts=--ignore=tests/e2e", "--ds=tests.settings",
                      "--deselect=tests/test_device.py::TestDeviceFlow::test_token_view_returns_error_if_device_in_invalid_state"]),
    "pint": dict(seed=20261208, dir="clones/pint", venv="venv-pint", src=".", targets="pint",
                 exclude="pint.testsuite", pkg="pint", ver7a="narrow",
                 args=["pint/testsuite", "-p", "no:benchmark", "--ignore=pint/testsuite/benchmarks"]),
    "conn": dict(seed=20261209, dir="clones/connexion", venv="venv-conn", src=".", targets="connexion", pkg="connexion",
                 args=["tests", "--deselect=tests/test_api.py::test_remote_api",
                       "--deselect=tests/test_api.py::test_relative_refs[openapi.yaml]",
                       "--deselect=tests/test_api.py::test_relative_refs[swagger.yaml]",
                       "--deselect=tests/test_references.py::test_resolve_invalid_reference"]),
    # previous spike's projects, same pins/seeds/samples (VER-8/PERF-5 pool sizes, VER-7b fallback cost)
    "star": dict(seed=20261206, dir="clones/starlette", venv="venv-star", src=".", targets="starlette", pkg="starlette",
                 reuse_sample=True,
                 args=["tests", "--deselect=tests/test_config.py::test_missing_env_file_raises",
                       "--deselect=tests/test_staticfiles.py::test_staticfiles_with_invalid_dir_permissions_returns_401[asyncio]",
                       "--deselect=tests/test_staticfiles.py::test_staticfiles_with_invalid_dir_permissions_returns_401[trio]"]),
    "fsa": dict(seed=20261205, dir="clones/flask-sqlalchemy", venv="venv-fsa", src="src", targets="flask_sqlalchemy",
                pkg="src/flask_sqlalchemy", reuse_sample=True,
                args=["tests", "-W", "ignore:datetime.datetime.utcnow:DeprecationWarning", "-W", "ignore::ResourceWarning"]),
}

VARIANTS = {
    #           lifetime  warmup  recycle  gc     route_sess
    "a3raw":    ("worker", False, False, False, False),
    "a3nowarm": ("worker", False, True, True, False),
    "a3":       ("worker", True, True, True, False),
    "a3route":  ("worker", True, True, True, True),
    "a2":       ("run", False, False, True, False),
}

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
        self.root = self.scratch / self.p["dir"]
        self.py = self.scratch / self.p["venv"] / "Scripts" / "python.exe"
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
    def __init__(self, ctx, mutant="", record_imports=False, no_instrument=False, lifetime="run", root=None):
        p = ctx.p
        root = Path(root) if root else ctx.root
        cmd = [str(ctx.py), "-B", "-P", "-s", "-c", BOOT, "--project", str(root), "--src", p["src"],
               "--targets", p["targets"], "--exclude", p.get("exclude", ""), "--extra-path", p.get("extra_path", ""),
               "--pytest-args", json.dumps(p["args"]), "--lifetime", lifetime]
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


def prev_json(name, fn):
    out = subprocess.run(["git", "show", f"{PREV}:{PREVDIR}/{name}/{fn}"], capture_output=True, text=True,
                         encoding="utf-8", cwd=HERE)
    return json.loads(out.stdout)


# ------------------------------------------------------------------------------------- map
def is_excluded(mod, ex):
    return any(mod == e or mod.startswith(e + ".") for e in ex.split(",") if e)


def phase_map(ctx):
    pkgroot = ctx.root / ctx.p["pkg"]
    srcroot = ctx.root / ctx.p["src"]
    muts, errors, per_mod, splice_err = [], {}, {}, {}
    for path in sorted(pkgroot.rglob("*.py")):
        rel = path.relative_to(srcroot).with_suffix("")
        mod = ".".join(rel.parts).removesuffix(".__init__")
        if is_excluded(mod, ctx.p.get("exclude", "")):
            continue
        src = path.read_text(encoding="utf-8")
        try:
            ms = list_mutants(src, mod)
            instrument(src, mod, str(path), object())
        except Exception as e:  # noqa: BLE001
            errors[mod] = f"{type(e).__name__}: {e}"
            continue
        per_mod[mod] = dict(Counter(m.region for m in ms))
        for m in ms:
            d = m.as_dict()
            d["file"] = str(path.relative_to(ctx.root)).replace("\\", "/")
            try:
                mutated_source(src, mod, m.id)
            except Exception as e:  # noqa: BLE001
                splice_err[m.id] = f"{type(e).__name__}: {e}"
            muts.append(d)
    ids = [m["id"] for m in muts]
    dup = [k for k, n in Counter(ids).items() if n > 1]
    ctx.save("mutants.json", {"mutants": muts, "errors": errors, "per_module": per_mod, "dup_ids": dup,
                              "splice_errors": splice_err})
    print(f"[{ctx.name}] map: {len(muts)} mutants ({dict(Counter(m['region'] for m in muts))}), {len(per_mod)} "
          f"modules, errors {errors or 'none'}, dup ids {len(dup)}, splice errors {len(splice_err)}")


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


# ---------------------------------------------------------------------------------- strata / sample
def phase_strata(ctx):
    B = Base(ctx, "worker")
    muts = ctx.load("mutants.json")["mutants"]
    body = [m for m in muts if m["region"] == "runtime"]
    cov_body = [m for m in body if B.covering.get(m["id"])]
    sess = [m for m in cov_body if m["id"] in B.sess_setup]
    info = {
        "population": len(muts), "body": len(body), "body_covered": len(cov_body),
        "import_time": len(muts) - len(body),
        "body_reached_during_collection": sum(1 for m in body if m["id"] in B.collection_reached),
        "body_sess_setup": len(sess),
        "body_sess_only": sum(1 for m in cov_body if m["id"] in B.sess_only),
        "body_sess_also": sum(1 for m in cov_body if m["id"] in B.sess_also),
        "body_sess_teardown": sum(1 for m in cov_body if m["id"] in B.sess_teardown),
        "body_package_setup": sum(1 for m in cov_body if m["id"] in B.pkg_setup),
        "session_fixtures": B.sess_keys,
        "session_fixtures_with_project_code": {k: len([m for m in body if m["id"] in B.fix_reach.get(k + "|setup", ())])
                                               for k in B.sess_keys},
        "warmup": B.warmup_tests(),
        "import_time_reached_in_sess_setup": sum(1 for m in muts if m["region"] != "runtime" and m["id"] in B.sess_setup),
    }
    by_mod = Counter(m["module"] for m in sess)
    info["sess_by_module"] = dict(by_mod.most_common(15))
    ctx.save("strata.json", info)
    print(json.dumps(info, indent=1))


def phase_sample(ctx):
    muts = ctx.load("mutants.json")["mutants"]
    B = Base(ctx, "worker")
    seed = ctx.p["seed"]
    rng = random.Random(seed)
    if ctx.p.get("reuse_sample"):
        prev = prev_json(ctx.name, "sample.json")
        ids = {m["id"] for m in muts}
        sample = prev["sample"]
        miss = [m["id"] for m in sample if m["id"] not in ids]
        info = {**prev["info"], "reused_from": PREV, "missing_ids": miss}
        cp = prev["cprime"]
    else:
        body = [m["id"] for m in muts if m["region"] == "runtime" and B.covering.get(m["id"])
                and m["id"] not in B.collection_reached]
        sess = [mid for mid in body if mid in B.sess_setup]
        other = [mid for mid in body if mid not in B.sess_setup]
        k_sess = min(len(sess), max(N_SESS_MIN, min(N_SESS_MAX, len(sess))))
        s_sess = rng.sample(sorted(sess), k_sess)
        s_other = rng.sample(sorted(other), min(len(other), N_BODY - k_sess))
        it = [m["id"] for m in muts if m["region"] != "runtime"
              and (m["id"] in B.collection_reached or B.covering.get(m["id"]))]
        s_it = rng.sample(sorted(it), min(N_IMPORT, len(it)))
        pick = set(s_sess) | set(s_other) | set(s_it)
        sample = [m for m in muts if m["id"] in pick]
        rng2 = random.Random(seed + 1)
        cs = sorted(set(s_sess))
        co = sorted(set(s_other) | set(s_it))
        k1 = min(len(cs), 20)
        cp = sorted(rng2.sample(cs, k1) + rng2.sample(co, min(len(co), N_CPRIME - k1)))
        info = {"seed": seed, "population": len(muts), "body_covered_not_collection": len(body),
                "sess_population": len(sess), "sess_only_population": len(B.sess_only & set(body)),
                "sess_also_population": len(B.sess_also & set(body)),
                "other_population": len(other), "import_time_reached": len(it),
                "sampled_sess": len(s_sess), "sampled_sess_only": sum(1 for x in s_sess if x in B.sess_only),
                "sampled_sess_also": sum(1 for x in s_sess if x in B.sess_also),
                "sampled_other": len(s_other), "sampled_import_time": len(s_it), "cprime": len(cp),
                "cprime_sess": k1, "note": "body points reached during collection excluded (EXE-1 routes them)"}
    for m in sample:
        m["stratum"] = B.stratum(m["id"], m["region"])
    ctx.save("sample.json", {"info": info, "sample": sample, "cprime": cp})
    print(f"[{ctx.name}] sample: {info}")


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


# --------------------------------------------------------------------------------- audited
class Warm:
    """One warm worker under a variant's rules: warm-up on every (re)start, recycle on a session fixture set
    up under a mutant, gc at the boundary."""

    def __init__(self, ctx, B, variant):
        self.ctx, self.B, self.variant = ctx, B, variant
        self.lt, self.warmup, self.recycle, self.gc, self.route_sess = VARIANTS[variant]
        self.w = None
        self.started = 0
        self.warmup_costs = []
        self.start()

    def start(self):
        t0 = time.perf_counter()
        mon = self.ctx.mon
        for attempt in range(3):  # a worker that can't even start under CPU saturation is an environment stall
            try:
                with (mon.slot(0, starts=1) if mon else _null()):
                    self.w = Worker(self.ctx, lifetime=self.lt)
                break
            except Timeout:
                self.ctx.stat("warm_start_timeout")
                self.ctx.event("warm-start-timeout", attempt=attempt)
                if attempt == 2:
                    raise
        self.started += 1
        if self.warmup:
            ts, missing = self.B.warmup_tests()
            t1 = time.perf_counter()
            with (mon.slot(len(ts)) if mon else _null()):
                r = self.w.request({"op": "run", "mutant": "", "tests": ts, "stop_first": False, "gc": self.gc},
                                   self.B.budget(ts) + 60)
            self.warmup_costs.append({"tests": len(ts), "elapsed": time.perf_counter() - t1,
                                      "session_setups": r["session_setups"], "failures": r["failures"],
                                      "startup": self.w.startup})
            if r["failures"]:
                self.ctx.event("warmup-failure", failures=r["failures"][:5])
        return time.perf_counter() - t0

    def restart(self):
        self.w.kill()
        return self.start()

    def close(self):
        self.w.close()


def route_for(B, m, variant):
    mid = m["id"]
    cov = B.covering.get(mid, [])
    if m["region"] == "import-time":
        return "import-time"
    if mid in B.collection_reached:
        return "collection-time"
    if set(cov) & B.nonrerun and (B.ver7a != "narrow" or not (set(cov) - B.nonrerun)):
        return "non-rerunnable"
    if VARIANTS[variant][4] and mid in B.sess_setup:
        return "session-setup"
    return None


def audited_one(ctx, B, warm, m, variant):
    mid = m["id"]
    rec = {"region": m["region"], "stratum": m.get("stratum")}
    cov = B.covering.get(mid, [])
    route = route_for(B, m, variant)
    if route:
        ts = B.order(B.good) if route == "import-time" else B.order(cov)
        budget = B.full_budget() if route == "import-time" else 2 * B.budget(ts) + 10
        if not ts:
            ts, budget = B.order(B.good), B.full_budget()
        v = fresh_confirmed(ctx, mid, ts, budget)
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
            r = warm.w.request({"op": "run", "mutant": mid, "tests": ts, "confirm": True, "clear_hits": True,
                                "gc": warm.gc}, budget)
        wv = classify(r, fresh=False)
        rec["warm"] = {**wv, "elapsed": r["elapsed"], "tests_run": r["tests_run"], "activations": r["activations"],
                       "hi_scope_setups": r["hi_scope_setups"], "session_setups": r["session_setups"],
                       "session_setups_confirm": r.get("session_setups_confirm", []),
                       "teardown_error": r.get("teardown_error"), "confirm_elapsed": r.get("confirm_elapsed"),
                       "gc_elapsed": r.get("gc_elapsed"), "unraisable": r.get("unraisable")}
        if r.get("unraisable"):
            ctx.stat("boundary_unraisable")
            ctx.event("unraisable-at-boundary", mutant=mid, items=r["unraisable"][:3])
        if r.get("teardown_error"):
            ctx.stat("boundary_teardown_errors")
    except Timeout:
        wv = {"verdict": "timeout", "reason": "timeout"}
        rec["warm"] = wv
    except Crash as c:
        wv = {"verdict": "crashed", "reason": f"crashed:{crash_name(c.rc)}"}
        rec["warm"] = wv
    warm_cost = time.perf_counter() - t0
    sess_events = (r["session_setups"] + r.get("session_setups_confirm", [])) if r else []
    if sess_events:
        ctx.stat("runs_with_session_setup_under_mutant")
        ctx.event("session-setup-under-mutant", mutant=mid, fixtures=sess_events, variant=variant)
    reason = wv.get("reason")
    if B.ver7a == "narrow" and nr_cov and wv.get("verdict") in ("survived", "not activated"):
        reason = "nonrerun-coverage"     # narrowed VER-7a: let the excluded tests have their say, fresh
        ts = B.order(cov)
        budget = B.budget(ts)
    recycle_cost = 0.0
    if reason:  # VER-10: escalate, don't settle
        recycle = reason in ("confirm-failed", "killed-without-activation", "timeout") or reason.startswith("crashed")
        if recycle:
            recycle_cost = warm.restart()
            ctx.stat("warm_recycled")
            ctx.stat(f"recycle:{reason.split(':')[0]}")
        fb = 2 * budget + 10
        v = fresh_confirmed(ctx, mid, ts, fb)
        ctx.stat(f"escalated:{reason}")
        rec.update(path="warm->fresh", escalation=reason, recycled=recycle, final=v,
                   cost=warm_cost + recycle_cost + v["cost"] + v.get("null_cost", 0), warm_cost=warm_cost)
    else:
        rec.update(path="warm", final=wv, cost=warm_cost)
    if sess_events and warm.recycle and not rec.get("recycled"):
        # PERF-1 v0.6: a session fixture first set up under a mutant marks the worker for recycling
        rc = warm.restart()
        recycle_cost += rc
        rec["cost"] += rc
        rec["recycled_session"] = sess_events
        ctx.stat("warm_recycled")
        ctx.stat("recycle:session-setup")
    rec["recycle_cost"] = recycle_cost
    return rec


def phase_audited(ctx, variant, pool=1, monitor=None, tag="", order=None, limit=0):
    sample = ctx.load("sample.json")["sample"]
    if limit:
        keep = set(random.Random(ctx.p["seed"] + 3).sample([m["id"] for m in sample], limit))
        sample = [m for m in sample if m["id"] in keep]
    B = Base(ctx, VARIANTS[variant][0])
    B.force_order = order
    ctx.stats = Counter()
    ctx.events = []
    ctx.null_cache = {}
    if monitor is not None:
        ctx.mon = ResMon(enabled=monitor, per_test=B.tw_per_test)
    out = {}
    t_start = time.perf_counter()
    jobs = queue.Queue()
    for m in sample:
        jobs.put(m)
    warms = []
    lock = threading.Lock()
    # Fresh-routed results (import-time, collection-time, non-re-runnable) involve no warm state and are the
    # same in every variant: in the main pipeline they are computed once (a3raw) and shared.
    shared = {}
    if (not tag or tag.startswith(("-fix", "-suite", "-ff"))) and variant != "a3raw" and ctx.has("audited-a3raw.json"):
        for mid, rec in ctx.load("audited-a3raw.json")["results"].items():
            if rec.get("route") in ("import-time", "collection-time", "non-rerunnable"):
                shared[mid] = {**rec, "shared_from": "a3raw"}

    def loop():
        warm = Warm(ctx, B, variant)
        with lock:
            warms.append(warm)
        while True:
            try:
                m = jobs.get_nowait()
            except queue.Empty:
                break
            if m["id"] in shared and route_for(B, m, variant) == shared[m["id"]]["route"]:
                rec = shared[m["id"]]
                ctx.stat(f"routed:{rec['route']}")
            else:
                rec = audited_one(ctx, B, warm, m, variant)
            # VER-8 for a warm path that ended in timeout without a fresh decision is already covered:
            # every fresh decision goes through fresh_confirmed -> ver8.
            with lock:
                out[m["id"]] = rec
            print(f"  [{variant}{tag}] {m['id']} {m.get('stratum', ''):9} {m['module']}:{m['line']} {m['op']:16} "
                  f"=> {rec['final']['verdict']}"
                  + (f" [{rec.get('route') or rec.get('escalation')}]" if rec['path'] != 'warm' else "")
                  + (" [recycle:session]" if rec.get("recycled_session") else ""), flush=True)
        warm.close()

    threads = [threading.Thread(target=loop) for _ in range(pool)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    mon = ctx.mon
    res = {"results": out, "stats": dict(ctx.stats), "events": ctx.events, "null_cache": ctx.null_cache,
           "elapsed": time.perf_counter() - t_start, "order_safe": B.safe, "force_order": order, "pool": pool,
           "monitor": None if mon is None else {"enabled": mon.enabled, "threshold": mon.threshold,
                                                "range": mon.range, "peak_time_wait": mon.peak,
                                                "waited": mon.waited, "waits": mon.waits,
                                                "per_test": mon.per_test},
           "warm_workers_started": sum(w.started for w in warms),
           "warmup": [c for w in warms for c in w.warmup_costs]}
    if mon is not None:
        mon.stop()
        ctx.mon = None
    ctx.save(f"audited-{variant}{tag}.json", res)
    print(f"[{ctx.name}] audited[{variant}{tag}] {res['elapsed']:.0f}s: "
          f"{Counter(cat(r['final']['verdict']) for r in out.values())} stats {dict(ctx.stats)}")


# -------------------------------------------------------------------------------- oracle
def oracle_tests(B, m, warm_order=False):
    if m["region"] == "import-time" or not B.covering.get(m["id"]):
        ts = B.good
        return (B.order(ts) if warm_order else B.suite_order(ts)), B.full_budget()
    ts = B.covering[m["id"]]
    ts = B.order(ts) if warm_order else B.suite_order(ts)
    return ts, 2 * B.budget(ts) + 10


def oracle_one(ctx, B, m, warm_order=False, mutant_on=True, no_instrument=False, root=None, confirm=True):
    ts, budget = oracle_tests(B, m, warm_order)
    v = run_fresh(ctx, m["id"], ts, budget, mutant_on=mutant_on, no_instrument=no_instrument, root=root)
    if confirm and mutant_on:
        v = ver8(ctx, m["id"], ts, budget, v, no_instrument=no_instrument, root=root)
    return v


def phase_oracle(ctx):
    sample = ctx.load("sample.json")["sample"]
    B = Base(ctx, "run")
    ctx.mon = ResMon(enabled=True, per_test=B.tw_per_test)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip([m["id"] for m in sample], ex.map(lambda m: oracle_one(ctx, B, m), sample)))
    ctx.mon.stop()
    ctx.save("oracle.json", {"results": res, "elapsed": time.perf_counter() - t0, "stats": dict(ctx.stats)})
    print(f"[{ctx.name}] oracle ({time.perf_counter() - t0:.0f}s): {Counter(cat(v['verdict']) for v in res.values())}")


def phase_cprime(ctx):
    s = ctx.load("sample.json")
    byid = {m["id"]: m for m in s["sample"]}
    B = Base(ctx, "run")
    ctx.mon = ResMon(enabled=True, per_test=B.tw_per_test)
    slots = queue.Queue()
    copies = []
    for i in range(POOL):
        dst = ctx.scratch / "cprime" / f"{ctx.name}-{i}"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(ctx.root, dst, ignore=shutil.ignore_patterns(".git"))
        copies.append(dst)
        slots.put(dst)
    copy_hash = tree_hash(copies[0])

    def one(mid):
        m = byid[mid]
        dst = slots.get()
        f = dst / m["file"]
        orig = f.read_bytes()
        try:
            new, info = mutated_source(orig.decode("utf-8"), m["module"], mid)
            f.write_bytes(new.encode("utf-8"))
            v = oracle_one(ctx, B, m, no_instrument=True, root=dst)
        except Exception as e:  # noqa: BLE001
            v = {"verdict": "tool error", "detail": f"{type(e).__name__}: {e}"}
        finally:
            f.write_bytes(orig)
            slots.put(dst)
        return v

    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip(s["cprime"], ex.map(one, s["cprime"])))
    after = [tree_hash(c) for c in copies]
    for c in copies:
        shutil.rmtree(c, ignore_errors=True)
    ctx.mon.stop()
    ctx.save("cprime.json", {"results": res, "elapsed": time.perf_counter() - t0,
                             "copy_hash_before": copy_hash, "copy_hash_after": after})
    print(f"[{ctx.name}] c' ({time.perf_counter() - t0:.0f}s): {Counter(cat(v['verdict']) for v in res.values())}; "
          f"copies restored: {all(h == copy_hash for h in after)}")


# -------------------------------------------------------------------------------- analyze
def warm_clean(ctx, B, m, warmup, variant="a3"):
    """A brand-new warm worker, this mutant only: with the warm-up (session fixtures built with no mutant)
    or without it (session fixtures built under this mutant, as for a3raw's first mutant)."""
    mid = m["id"]
    ts = B.order(B.covering.get(mid, []))
    if not ts:
        return {"verdict": "no coverage"}
    try:
        w = Worker(ctx, lifetime=B.lt)
        if warmup:
            wt, _ = B.warmup_tests()
            w.request({"op": "run", "mutant": "", "tests": wt, "stop_first": False, "gc": True}, B.budget(wt) + 60)
        r = w.request({"op": "run", "mutant": mid, "tests": ts, "confirm": True, "clear_hits": True, "gc": True},
                      B.budget(ts) + 60)
        w.close()
    except Timeout:
        return {"verdict": "timeout"}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc)}
    v = classify(r, fresh=False)
    v.update(raw="killed" if r["failed"] else "survived", activations=r["activations"],
             session_setups=r["session_setups"], killer=r.get("killer"), msg=r.get("msg"))
    return v


AUDITED = ["a3raw", "a3nowarm", "a3", "a3route", "a2"]


def phase_analyze(ctx):
    sample = ctx.load("sample.json")
    byid = {m["id"]: m for m in sample["sample"]}
    aud = {v: ctx.load(f"audited-{v}.json") for v in AUDITED if ctx.has(f"audited-{v}.json")}
    orc = ctx.load("oracle.json")["results"]
    cpr = ctx.load("cprime.json")["results"] if ctx.has("cprime.json") else {}
    Bw, Br = Base(ctx, "worker"), Base(ctx, "run")
    ctx.mon = ResMon(enabled=True, per_test=Bw.tw_per_test)
    rows = []
    for m in sample["sample"]:
        mid = m["id"]
        r = {"id": mid, "region": m["region"], "stratum": m.get("stratum"), "c": cat(orc[mid]["verdict"])}
        for v, a in aud.items():
            if mid in a["results"]:
                r[v] = cat(a["results"][mid]["final"]["verdict"])
                r[f"path_{v}"] = a["results"][mid]["path"]
        if mid in cpr:
            r["cp"] = cat(cpr[mid]["verdict"])
        rows.append(r)

    def c_vs_cp(r):
        if "cp" not in r:
            return False
        c = "survived" if r["c"] == "not activated" else r["c"]
        return c != r["cp"]

    dis = [r for r in rows if any(r.get(v) not in (None, r["c"]) for v in aud) or c_vs_cp(r)]
    print(f"[{ctx.name}] analyze: {len(dis)} mutants with a disagreement; explaining each")

    def explain(r):
        m = byid[r["id"]]
        ex = {"c2": oracle_one(ctx, Br, m), "null": oracle_one(ctx, Br, m, mutant_on=False),
              "d": oracle_one(ctx, Bw, m, warm_order=True)}
        if m["region"] == "runtime":
            ex["e_warmup"] = warm_clean(ctx, Bw, m, warmup=True)
            ex["e_raw"] = warm_clean(ctx, Bw, m, warmup=False)
        if c_vs_cp(r):
            ex["cp2"] = run_cp_again(ctx, Br, m)
        return ex

    with ThreadPoolExecutor(2) as ex:
        exps = list(ex.map(explain, dis))
    for r, e in zip(dis, exps):
        r["explain"] = e
        for v in aud:
            if r.get(v) not in (None, r["c"]):
                r[f"label_{v}"] = label(r[v], r, e, aud[v]["results"][r["id"]], aud[v], byid[r["id"]], Bw)
        r["label_cp"] = label_cp(r, e) if c_vs_cp(r) else None
    ctx.mon.stop()
    ctx.save("analysis.json", {"rows": rows, "disagreements": dis})
    summarize(ctx, rows, dis, list(aud))


def run_cp_again(ctx, B, m):
    dst = ctx.scratch / "cprime" / f"{ctx.name}-x-{m['id']}"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(ctx.root, dst, ignore=shutil.ignore_patterns(".git"))
    f = dst / m["file"]
    new, _ = mutated_source(f.read_text(encoding="utf-8"), m["module"], m["id"])
    f.write_bytes(new.encode("utf-8"))
    try:
        return oracle_one(ctx, B, m, no_instrument=True, root=dst)
    finally:
        shutil.rmtree(dst, ignore_errors=True)


def label_cp(r, e):
    if cat(e["c2"]["verdict"]) != r["c"] or cat(e["cp2"]["verdict"]) != r["cp"]:
        return "flaky (c or c' changes on re-run)"
    if e["null"]["verdict"] == "failed":
        return "oracle artefact (test fails with no mutant)"
    return "INSTRUMENTER: instrumented and plain-source mutant behave differently"


def label(x, r, e, arec, ares, m, B):
    c, c2 = r["c"], cat(e["c2"]["verdict"])
    if c2 != c:
        return "oracle flaky"
    if e["null"]["verdict"] == "failed":
        return "oracle artefact (test fails with no mutant in this order/subset)"
    if x in ("tool error",) or "environment" in (arec["final"].get("verdict") or ""):
        return "environment (tool error)"
    if x == "suspect":
        return "audit: suspect (unconfirmed kill), oracle " + c
    d = cat(e.get("d", {}).get("verdict"))
    path = arec["path"]
    if path != "warm":
        if d == x:
            return "test-order effect on the fresh path"
        if x == "timeout" or c == "timeout":
            return "timeout/budget artefact on the fresh path"
        return "fresh-path verdict differs (no warm state involved)"
    if d == x:
        return "test-order effect (fresh in warm order agrees with warm)"
    ew = cat((e.get("e_warmup") or {}).get("verdict"))
    er = cat((e.get("e_raw") or {}).get("verdict"))
    sess = r["id"] in B.sess_setup
    if x == "timeout" and c != "timeout":
        return "timeout budget artefact"
    if sess and ew == x and er == c:
        return ("SESSION-SET-UP: mutant's effect on the session fixture never happened in the warm worker "
                f"(built with no mutant); fixtures {B.point_sess.get(r['id'])}")
    # frozen effect: an earlier mutant built a session fixture in this worker
    built = [ev for ev in ares.get("events", []) if ev["kind"] == "session-setup-under-mutant"]
    if (ew == c or er == c) and built:
        return f"SESSION-SET-UP: frozen effect of an earlier mutant ({built[0]['mutant']} built {built[0]['fixtures'][:2]})"
    if ew == x:
        return "warm-path effect, single mutant (clean warm worker reproduces it)"
    if ew == c:
        return "CROSS-MUTANT STATE LEAK (clean warm worker agrees with oracle)"
    return "unexplained"


def summarize(ctx, rows, dis, variants):
    s = {"n": len(rows)}
    strata = sorted({r["stratum"] for r in rows})
    for v in variants:
        for st in strata + ["body"]:
            rs = [r for r in rows if r.get(v) is not None and
                  (r["stratum"] == st if st != "body" else r["region"] == "runtime")]
            s[f"{v}|{st}"] = {"n": len(rs), "dis": sum(1 for r in rs if r[v] != r["c"]),
                              "flips": sum(1 for r in rs if flip(r[v], r["c"]))}
        s[f"labels_{v}"] = dict(Counter(r.get(f"label_{v}") for r in dis if r.get(f"label_{v}")))
        s[f"verdicts_{v}"] = dict(Counter(r[v] for r in rows if r.get(v) is not None))
    s["verdicts_c"] = dict(Counter(r["c"] for r in rows))
    s["cp_n"] = sum(1 for r in rows if "cp" in r)
    s["c_vs_cp"] = sum(1 for r in dis if r.get("label_cp"))
    s["labels_cp"] = dict(Counter(r["label_cp"] for r in dis if r.get("label_cp")))
    ctx.save("summary.json", s)
    print(json.dumps(s, indent=1))
    for r in dis:
        print(f"  {r['id']} {r['stratum']:11} " + " ".join(f"{v}={r.get(v) or '-'}" for v in variants)
              + f" c={r['c']} c'={r.get('cp', '-')} | "
              + " | ".join(f"{k}:{r.get('label_' + k)}" for k in variants + ['cp'] if r.get('label_' + k)))


# ------------------------------------------------------------------------- naive + gc (Starlette 9135b11f79)
def phase_gcfreeze(ctx):
    """Added after the gc timing: the boundary gc.collect() costs 80-120 ms on an idle machine, 7x a fast
    mutant's tests. Same worker, same full no-mutant pass, then 20 gc boundaries before and 20 after
    gc.freeze() (warm heap moved to the permanent generation)."""
    wait_quiet(30.0)
    B = Base(ctx, "worker")
    w = Worker(ctx, lifetime="worker")
    w.request({"op": "run", "mutant": "", "tests": w.ready["tests"], "stop_first": False}, 3600)
    few = sorted(B.good, key=lambda t: B.dur.get(t, 1.0))[:5]
    rows, fr = [], None
    for i in range(40):
        if i == 20:
            fr = w.request({"op": "freeze"}, 600)
        t0 = time.perf_counter()
        r = w.request({"op": "run", "mutant": "", "tests": few, "stop_first": False, "gc": True}, 600)
        rows.append({"frozen": i >= 20, "elapsed": time.perf_counter() - t0, "gc_elapsed": r.get("gc_elapsed"),
                     "gc_collected": r.get("gc_collected")})
    w.close()
    ctx.save("gcfreeze.json", {"freeze": fr, "rows": rows})
    med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
    for f in (False, True):
        xs = [x for x in rows if x["frozen"] == f]
        print(f"[{ctx.name}] gcfreeze frozen={f}: gc median {med([x['gc_elapsed'] for x in xs]) * 1000:.1f} ms, "
              f"boundary median {med([x['elapsed'] for x in xs]) * 1000:.1f} ms")
    print(f"[{ctx.name}] freeze: {fr}")


def phase_naive(ctx, gc_on=False, freeze=False):
    """Audits off, a2 lifetime, fastest-first, recycle only on timeout/crash; with or without the boundary
    gc.collect(). Reproduces the previous spike's naive leak 9135b11f79 (an unclosed SpooledTemporaryFile from
    an earlier mutant's multipart test, collected during a later CORS test)."""
    sample = ctx.load("sample.json")["sample"]
    B = Base(ctx, "run")
    out = {}
    w = Worker(ctx, lifetime="run")
    if freeze:
        w.request({"op": "freeze"}, 600)
    t_start = time.perf_counter()
    for m in sample:
        mid = m["id"]
        ts = B.ff(B.covering.get(mid, []))
        if m["region"] != "runtime" or not ts:
            continue
        t0 = time.perf_counter()
        try:
            r = w.request({"op": "run", "mutant": mid, "tests": ts, "gc": gc_on}, B.budget(ts))
            v = {"verdict": "killed" if r["failed"] else "survived", "killer": r.get("killer"), "msg": r.get("msg"),
                 "activations": r["activations"], "gc_elapsed": r.get("gc_elapsed"), "unraisable": r.get("unraisable")}
        except Timeout:
            w = Worker(ctx, lifetime="run")
            if freeze:
                w.request({"op": "freeze"}, 600)
            v = {"verdict": "timeout"}
        except Crash as c:
            w = Worker(ctx, lifetime="run")
            if freeze:
                w.request({"op": "freeze"}, 600)
            v = {"verdict": "crashed", "detail": crash_name(c.rc)}
        v["cost"] = time.perf_counter() - t0
        out[mid] = v
    w.close()
    tag = ("-gc" if gc_on else "") + ("-freeze" if freeze else "")
    ctx.save(f"naive{tag}.json", {"results": out, "elapsed": time.perf_counter() - t_start})
    print(f"[{ctx.name}] naive{tag}: {Counter(v['verdict'] for v in out.values())}; 9135b11f79 -> "
          f"{out.get('9135b11f79')}")


# --------------------------------------------------------------------------------- timing
def phase_timing(ctx, reps=3):
    res = {}
    for _ in range(reps):
        modes = [("harness_plain_a3", dict(no_instrument=True, lifetime="worker")),
                 ("instrumented_a3", dict(lifetime="worker"))]
        for name, kw in modes:
            wait_ports()
            w = Worker(ctx, **kw)
            tests = w.ready["tests"]
            r = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False}, 3600)
            w.close()
            res.setdefault(name, []).append({"startup": w.startup, "suite": r["run_elapsed"],
                                             "failed": len(r["failures"]), "n": len(tests)})
        wait_ports()
        w = Worker(ctx, record_imports=True, lifetime="run")
        t0 = time.perf_counter()
        w.request({"op": "coverage"}, 3600)
        res.setdefault("coverage_attrib", []).append({"startup": w.startup, "suite": time.perf_counter() - t0})
        w.close()
        wait_ports()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST", "DJANGO"))}
        tmpd = tempfile.mkdtemp(dir=ctx.tmp)
        env.update(TEMP=tmpd, TMP=tmpd, PYTHONDONTWRITEBYTECODE="1")
        extra = ctx.p.get("extra_path", "")
        t0 = time.perf_counter()
        subprocess.run([str(ctx.py), "-B", "-P", "-s", "-c",
                        f"import sys; sys.path.insert(0, {ctx.p['src']!r}); "
                        + (f"sys.path.insert(0, {extra!r}); " if extra else "")
                        + "import pytest; sys.exit(pytest.main(sys.argv[1:]))", "-q", "-p", "no:cacheprovider"]
                       + ctx.p["args"], cwd=ctx.root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        res.setdefault("pytest_cli", []).append({"total": time.perf_counter() - t0})
        shutil.rmtree(tmpd, ignore_errors=True)
    # boundary gc.collect() on an idle machine: one warm a3 worker after a full no-mutant pass (a realistic
    # heap), then 20 boundaries over the 5 fastest passing tests, alternating gc off / on
    wait_quiet(30.0)
    B = Base(ctx, "worker")
    w = Worker(ctx, lifetime="worker")
    w.request({"op": "run", "mutant": "", "tests": w.ready["tests"], "stop_first": False}, 3600)
    few = sorted(B.good, key=lambda t: B.dur.get(t, 1.0))[:5]
    rows = []
    for i in range(40):
        g = bool(i % 2)
        t0 = time.perf_counter()
        r = w.request({"op": "run", "mutant": "", "tests": few, "stop_first": False, "gc": g}, 600)
        rows.append({"gc": g, "elapsed": time.perf_counter() - t0, "gc_elapsed": r.get("gc_elapsed"),
                     "gc_collected": r.get("gc_collected")})
    w.close()
    res["gc_boundary"] = rows
    ctx.save("timing.json", res)
    for k, v in res.items():
        print(f"[{ctx.name}] timing {k}: {v}")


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


PHASES = ["map", "baseline", "strata", "sample", "audited", "oracle", "quiet", "cprime", "analyze", "naive", "timing",
          "gcfreeze"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--scratch", default=SCRATCH)
    ap.add_argument("--phase", required=True)
    ap.add_argument("--variant", default="a3", choices=list(VARIANTS))
    ap.add_argument("--pool", type=int, default=1)
    ap.add_argument("--monitor", choices=["none", "on", "off"], default="none")
    ap.add_argument("--order", choices=["auto", "suite", "ff"], default="auto")
    ap.add_argument("--tag", default="")
    ap.add_argument("--gc", action="store_true")
    ap.add_argument("--freeze", action="store_true")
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
            mon = {"none": None, "on": True, "off": False}[args.monitor]
            phase_audited(ctx, args.variant, pool=args.pool, monitor=mon, tag=args.tag,
                          order=None if args.order == "auto" else args.order, limit=args.limit)
        elif ph == "naive":
            phase_naive(ctx, gc_on=args.gc, freeze=args.freeze)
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
