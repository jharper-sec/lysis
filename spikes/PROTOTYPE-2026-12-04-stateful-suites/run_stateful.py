"""PROTOTYPE (throwaway) - lysis stateful-suites spike supervisor.

Question: on test suites built around long-lived stateful fixtures (a Django test DB, a Flask app +
SQLAlchemy engine/registry, an anyio event loop + portal threads), does the AUDITED warm path still
agree with a fresh-interpreter oracle; which fixture lifetime is correct and affordable; and do the
v0.5 rules catch what they are meant to, at an acceptable cost?

Per sampled mutant:
  a_test / a_run / a_worker   audited warm pipeline with the v0.5 rules, under fixture lifetime
                              a1 (nextitem=None), a2 (torn down at the mutant boundary: PERF-1),
                              a3 (session fixtures live for the worker's lifetime)
  b      naive warm, every audit and v0.5 rule off, a2 lifetime
  c      oracle: fresh interpreter, mutant on BEFORE import, covering tests in suite order
  c'     uninstrumented oracle (subsample): mutant written as plain source into a disposable copy of
         the project, no overlay at all

v0.5 rules implemented in the audited pipeline:
  VER-7a re-runnability: baseline runs the suite twice in one worker (per lifetime); mutants covered
         by a test that passes once and then fails go to the fresh path
  VER-7b order safety: fastest-first is used only if a no-mutant fastest-first full run passes
         (per lifetime); otherwise suite order everywhere
  VER-3  warm kills: killer re-run in-process, mutant off, after the boundary teardown;
         fresh kills (routed or escalated): killer must pass in a no-mutant fresh run of the same
         tests in the same order (cached per order)
  EXE-1  function-body points reached during collection go to the fresh path
  VER-4  sampled survivors, full suite, suite order (or a safe order), budget from the harness's own
         no-mutant full run, conversions confirmed against the same-order no-mutant run
  PERF-5 budgets from the harness's own no-mutant runs per lifetime, with slack for failing tests
  VER-1  killed (collection): a fresh run whose collected test set differs from the baseline

Usage (supervisor runs with the PROJECT's venv python so ast ids match the workers):
  <venv>/python -I -B run_stateful.py --project dmu --scratch <dir> --phase map,baseline,sample
  <venv>/python -I -B run_stateful.py --project dmu --scratch <dir> --phase audited --lifetime run
  phases: map baseline sample audited naive oracle cprime ver4 freshseq analyze timing
"""
import argparse
import hashlib
import json
import os
import queue
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lysis_spike.mutate import list_mutants, instrument, mutated_source  # noqa: E402

N_RUNTIME = 250
N_IMPORT = 30
N_CPRIME = 50
POOL = 4
LIFETIMES = ["test", "run", "worker"]
OLD = "C:/Users/jonny/AppData/Local/Temp/claude/s/323248132869/scratchpad/real"

PROJECTS = {
    "drf": dict(seed=20261204, dir="clones/drf", venv="venv-drf", src=".", targets="rest_framework",
                pkg="rest_framework", env={}, args=["tests"]),
    "fsa": dict(seed=20261205, dir="clones/flask-sqlalchemy", venv="venv-fsa", src="src", targets="flask_sqlalchemy",
                pkg="src/flask_sqlalchemy", env={},
                args=["tests", "-W", "ignore:datetime.datetime.utcnow:DeprecationWarning",
                      "-W", "ignore::ResourceWarning"]),
    "star": dict(seed=20261206, dir="clones/starlette", venv="venv-star", src=".", targets="starlette",
                 pkg="starlette", env={},
                 args=["tests", "--deselect=tests/test_config.py::test_missing_env_file_raises",
                       "--deselect=tests/test_staticfiles.py::test_staticfiles_with_invalid_dir_permissions_returns_401[asyncio]",
                       "--deselect=tests/test_staticfiles.py::test_staticfiles_with_invalid_dir_permissions_returns_401[trio]"]),
    # timing only (README question: is dateutil's 3x harness overhead the per-test fixture teardown?)
    "dateutil": dict(seed=0, root=f"{OLD}/dateutil", py=f"{OLD}/venv-dateutil/Scripts/python.exe", src="src",
                     targets="dateutil", pkg="src/dateutil", env={},
                     args=["tests", "--ignore=tests/property",
                           "--deselect=tests/test_imports.py::test_version_matches_distribution_metadata",
                           "--deselect=tests/test_imports.py::test_import_without_six"]),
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


def single(lt):
    """Fixture lifetime of a single fresh run: a2 and a3 only differ ACROSS mutants."""
    return "test" if lt == "test" else "run"


class Ctx:
    def __init__(self, name, scratch):
        self.name = name
        self.p = PROJECTS[name]
        self.scratch = Path(scratch)
        self.root = Path(self.p["root"]) if "root" in self.p else self.scratch / self.p["dir"]
        self.py = Path(self.p["py"]) if "py" in self.p else self.scratch / self.p["venv"] / "Scripts" / "python.exe"
        self.out = HERE / "results" / name
        self.out.mkdir(parents=True, exist_ok=True)
        self.tmp = self.scratch / "tmp" / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.log = open(self.scratch / f"{name}-workers.log", "a", encoding="utf-8")
        self.stats = Counter()
        self.lock = threading.Lock()
        self.base_tests = None
        self.base_collect_errors = 0
        self.null_cache = {}
        self.startup_budget = 120

    def save(self, fn, obj):
        (self.out / fn).write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="utf-8")

    def load(self, fn):
        return json.loads((self.out / fn).read_text(encoding="utf-8"))

    def has(self, fn):
        return (self.out / fn).exists()


class Worker:
    def __init__(self, ctx, mutant="", record_imports=False, no_instrument=False, lifetime="run", root=None):
        p = ctx.p
        root = Path(root) if root else ctx.root
        cmd = [str(ctx.py), "-B", "-P", "-s", "-c", BOOT, "--project", str(root), "--src", p["src"],
               "--targets", p["targets"], "--pytest-args", json.dumps(p["args"]), "--lifetime", lifetime]
        if mutant:
            cmd += ["--mutant", mutant]
        if record_imports:
            cmd.append("--record-imports")
        if no_instrument:
            cmd.append("--no-instrument")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PYTHON", "PYTEST", "DATEUTIL_", "VIRTUAL_ENV", "UV_", "DJANGO"))}
        self.tmpdir = tempfile.mkdtemp(dir=ctx.tmp)  # EXE-7: own temp dir; test DBs/tmp_path land here
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0", PYTHONUTF8="1",
                   TEMP=self.tmpdir, TMP=self.tmpdir, **p["env"])
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=ctx.log, text=True, encoding="utf-8", env=env)
        self.q = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.ready = self.recv(ctx.startup_budget)
        self.startup = time.perf_counter() - t0
        with ctx.lock:
            ctx.stats["workers_started"] += 1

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
        except Exception:
            pass
        self._rm()

    def close(self):
        try:
            self.proc.stdin.write('{"op": "exit"}\n')
            self.proc.stdin.close()
            self.proc.wait(30)
        except Exception:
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
    """Normalise a verdict to a comparison category."""
    v = v or "?"
    if v == "killed (collection)":
        return "killed-collection"
    if v.startswith("killed"):
        return "killed"
    return v


DETECTED = {"killed", "killed-collection", "timeout", "unviable", "crashed"}
UNDETECTED = {"survived", "not activated"}


def flip(x, y):
    return (x in DETECTED and y in UNDETECTED) or (x in UNDETECTED and y in DETECTED)


# ------------------------------------------------------------------------------------- map
def phase_map(ctx):
    pkgroot = ctx.root / ctx.p["pkg"]
    srcroot = ctx.root / ctx.p["src"]
    muts, errors, per_mod, splice_err = [], {}, {}, {}
    for path in sorted(pkgroot.rglob("*.py")):
        rel = path.relative_to(srcroot).with_suffix("")
        mod = ".".join(rel.parts).removesuffix(".__init__")
        src = path.read_text(encoding="utf-8")
        try:
            ms = list_mutants(src, mod)
        except Exception as e:  # noqa: BLE001
            errors[mod] = f"generate: {type(e).__name__}: {e}"
            continue
        try:
            instrument(src, mod, str(path), object())
        except Exception as e:  # noqa: BLE001
            errors[mod] = f"compile: {type(e).__name__}: {e}"
            continue
        per_mod[mod] = dict(Counter(m.region for m in ms))
        for m in ms:
            d = m.as_dict()
            d["file"] = str(path.relative_to(ctx.root)).replace("\\", "/")
            try:  # every mutant must be writable as plain source (c')
                mutated_source(src, mod, m.id)
            except Exception as e:  # noqa: BLE001
                splice_err[m.id] = f"{type(e).__name__}: {e}"
            muts.append(d)
    ids = [m["id"] for m in muts]
    dup = [k for k, n in Counter(ids).items() if n > 1]
    for i, m in enumerate(muts):
        m["idx"] = i
    ctx.save("mutants.json", {"mutants": muts, "errors": errors, "per_module": per_mod, "dup_ids": dup,
                              "splice_errors": splice_err})
    c = Counter(m["region"] for m in muts)
    print(f"[{ctx.name}] map: {len(muts)} mutants ({dict(c)}), {len(per_mod)} modules, "
          f"instrumentation errors: {errors or 'none'}, duplicate ids: {len(dup)}, "
          f"plain-source splice errors: {len(splice_err)}")
    for k, v in list(splice_err.items())[:10]:
        print(f"    splice {k}: {v}")
    print(f"  by op: {dict(Counter((m['region'], m['op']) for m in muts))}")


# -------------------------------------------------------------------------------- baseline
def phase_baseline(ctx):
    """Coverage (a1, per-test reach + collection-time reach), then per lifetime: the suite twice in one
    worker (VER-7a re-runnability; harness's own no-mutant timings for PERF-5), and a no-mutant
    fastest-first full run in a fresh worker (VER-7b order safety)."""
    t0 = time.perf_counter()
    w = Worker(ctx, record_imports=True, lifetime="test")
    r = w.ready
    print(f"[{ctx.name}] coverage worker startup {w.startup:.1f}s, {len(r['tests'])} tests, "
          f"collect errors {len(r['collect_errors'])}, instrumented modules {len(r['instrumented'])}, "
          f"instrument errors {r['instrument_errors'] or 'none'}, bypassed {r['bypassed'] or 'none'}")
    cov = w.request({"op": "coverage"}, 3600)
    w.close()
    cov_elapsed = time.perf_counter() - t0
    failing = {t: c["msg"] for t, c in cov["coverage"].items() if not c["passed"]}
    print(f"  coverage run {cov_elapsed:.1f}s; tests failing in coverage mode: {len(failing)}")
    for t, m in list(failing.items())[:20]:
        print(f"    FAIL {t}: {m}")
    late = {m: n for m, n in cov["late_imports"].items() if m not in r["instrumented"]}
    print(f"  modules first imported DURING tests (lazy imports): {late or 'none'}")
    tests = r["tests"]
    dur_cov = {t: c["dur"] for t, c in cov["coverage"].items()}
    ff = sorted(tests, key=dur_cov.get)
    passes, order = {}, {}
    for lt in LIFETIMES:
        w = Worker(ctx, lifetime=lt)
        p1 = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False, "per_test": True}, 3600)
        p2 = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False, "per_test": True}, 3600)
        w.close()
        nonrerun = [t for t in tests if p1["per_test"][t]["passed"] and not p2["per_test"][t]["passed"]]
        passes[lt] = {"pass1": p1["per_test"], "pass2": p2["per_test"], "suite1": p1["run_elapsed"],
                      "suite2": p2["run_elapsed"], "startup": w.startup, "nonrerun": nonrerun,
                      "fail1": p1["failures"], "fail2": p2["failures"],
                      "teardown_errors": [p1.get("teardown_error"), p2.get("teardown_error")]}
        print(f"  [{lt}] pass1 {p1['run_elapsed']:.1f}s fail {len(p1['failures'])}, pass2 {p2['run_elapsed']:.1f}s "
              f"fail {len(p2['failures'])}, non-re-runnable {len(nonrerun)} {nonrerun[:5]}")
        if lt == "worker":
            order[lt] = order["run"]  # one fresh run: a3 == a2
            continue
        w = Worker(ctx, lifetime=lt)
        o = w.request({"op": "run", "mutant": "", "tests": ff, "stop_first": False, "per_test": True}, 3600)
        w.close()
        unsafe = sorted(set(o["failures"]) - set(p1["failures"]))
        order[lt] = {"ff_failures": o["failures"], "unsafe": unsafe, "safe": not unsafe, "elapsed": o["run_elapsed"]}
        print(f"  [{lt}] order safety (fastest-first, no mutant): failures {len(o['failures'])}, "
              f"new vs suite order {unsafe[:5]} -> {'SAFE' if not unsafe else 'UNSAFE: fall back to suite order'}")
    ctx.save("baseline.json", {"ready": r, "coverage": cov["coverage"], "failing": failing,
                               "late_imports": late, "startup": w.startup, "cov_elapsed": cov_elapsed,
                               "passes": passes, "order": order})


def phase_coverage2(ctx):
    """Second coverage run under a2 (chained nextitem), for suites that a1 breaks."""
    t0 = time.perf_counter()
    w = Worker(ctx, lifetime="run")
    cov = w.request({"op": "coverage"}, 3600)
    w.close()
    b = ctx.load("baseline.json")
    b["coverage_run"] = cov["coverage"]
    b["cov2_elapsed"] = time.perf_counter() - t0
    ctx.save("baseline.json", b)
    failing = [t for t, c in cov["coverage"].items() if not c["passed"]]
    print(f"[{ctx.name}] a2 coverage run {b['cov2_elapsed']:.1f}s, failing {len(failing)} {failing[:5]}")


class Base:
    """Derived baseline facts for one lifetime."""

    def __init__(self, ctx, lt):
        b = ctx.load("baseline.json")
        self.b = b
        self.tests = b["ready"]["tests"]
        self.pos = {t: i for i, t in enumerate(self.tests)}
        ps = b["passes"]
        self.dur_cov = {t: c["dur"] for t, c in b["coverage"].items()}
        self.dur_a1 = {t: v["dur"] for t, v in ps["test"]["pass1"].items()}
        self.dur = {t: v["dur"] for t, v in ps[lt]["pass1"].items()}
        # Coverage: the a1 run (per-test reach includes every fixture's setup). Where an a2 coverage
        # run exists (drf: a1 breaks the suite, so a1 coverage fails 143 tests), a2/a3 use the union
        # of both runs' reach, restricted to tests that pass in the a2 coverage run.
        cov2 = b.get("coverage_run") if lt != "test" else None
        cpass = (lambda t: cov2[t]["passed"]) if cov2 else (lambda t: b["coverage"][t]["passed"])
        self.good = [t for t in self.tests if cpass(t) and ps[lt]["pass1"][t]["passed"]]
        gs = set(self.good)
        self.nonrerun = set(ps[lt]["nonrerun"])
        self.covering = {}
        for t in self.tests:
            if t not in gs:
                continue  # a test that fails in the baseline cannot kill anything
            reach = set(b["coverage"][t]["reached"]) | (set(cov2[t]["reached"]) if cov2 else set())
            for mid in sorted(reach):
                self.covering.setdefault(mid, []).append(t)
        self.collection_reached = set(b["ready"]["import_reached"])
        self.safe = b["order"][lt]["safe"]
        self.suite_time = ps[lt]["suite1"]
        self.lt = lt

    def suite_order(self, ts):
        return sorted(ts, key=self.pos.get)

    def ff(self, ts):
        return sorted(ts, key=lambda t: (self.dur_cov.get(t, 1.0), self.pos[t]))

    def order(self, ts):
        """PERF-3 / VER-7b: fastest first only where the order-safety check passed."""
        return self.ff(ts) if self.safe else self.suite_order(ts)

    def budget(self, ts):
        """PERF-5: harness's own no-mutant durations on this lifetime, plus a setup allowance (in a2/a3
        a subset pays fixture setup that the full run attributed to other tests: use the a1 per-test
        time, which includes full setup), plus slack for failing tests."""
        s = sum(self.dur.get(t, 1.0) for t in ts)
        setup = max((self.dur_a1.get(t, 1.0) for t in ts), default=1.0)
        # stop at the first failure: at most ONE failing test per run, so one failing-test allowance
        # (10 s: tracebacks, teardown of a broken fixture), not one per covering test
        return min(10 * s + 3 * setup + 10, 600)

    def full_budget(self):
        return 3 * self.suite_time + 30


# ---------------------------------------------------------------------------------- sample
def phase_sample(ctx):
    muts = ctx.load("mutants.json")["mutants"]
    bs = Base(ctx, "run" if "coverage_run" in ctx.load("baseline.json") else "test")
    seed = ctx.p["seed"]
    rt = [m for m in muts if m["region"] == "runtime"]
    it = [m for m in muts if m["region"] == "import-time"]
    rt_cov = [m["id"] for m in rt if bs.covering.get(m["id"])]
    it_reached = [m["id"] for m in it if m["id"] in bs.collection_reached or bs.covering.get(m["id"])]
    rng = random.Random(seed)
    s_rt = set(rng.sample(rt_cov, min(N_RUNTIME, len(rt_cov))))
    s_it = set(rng.sample(it_reached, min(N_IMPORT, len(it_reached))))
    sample = [m for m in muts if m["id"] in s_rt or m["id"] in s_it]  # mutation-map order
    rng2 = random.Random(seed + 1)
    cprime = sorted(rng2.sample([m["id"] for m in sample], min(N_CPRIME, len(sample))))
    info = {"seed": seed, "population": len(muts), "runtime": len(rt), "runtime_covered": len(rt_cov),
            "import_time": len(it), "import_time_reached": len(it_reached),
            "runtime_reached_during_collection": sum(1 for m in rt if m["id"] in bs.collection_reached),
            "sampled_runtime": len(s_rt), "sampled_import_time": len(s_it), "cprime": len(cprime)}
    ctx.save("sample.json", {"info": info, "sample": sample, "cprime": cprime})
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
              root=None):
    """New interpreter; mutant switched on BEFORE import (or no mutant at all for null runs)."""
    t0 = time.perf_counter()
    try:
        w = Worker(ctx, mutant=mid if (mutant_on and not no_instrument) else "", lifetime=single(lifetime),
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
        if mutant_on:  # VER-1: the mutant changed which tests are collected
            return {"verdict": "killed (collection)", "detail": f"collected set changed: -{gone[:2]} +{new[:2]}",
                    "gone": len(gone), "new": len(new), "cost": time.perf_counter() - t0, "startup": w.startup}
        return {"verdict": "tool error", "detail": "no-mutant collection differs", "cost": time.perf_counter() - t0}
    try:
        r = w.request({"op": "run", "mutant": mid if (mutant_on and not no_instrument) else "", "tests": tests,
                       "confirm": False, "stop_first": stop_first}, budget)
    except Timeout:
        return {"verdict": "timeout", "detail": f"no result within {budget:.0f}s [fresh]",
                "cost": time.perf_counter() - t0, "startup": w.startup}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc), "cost": time.perf_counter() - t0,
                "startup": w.startup}
    w.close()
    if no_instrument and mutant_on:  # c': no activation evidence available
        v = ({"verdict": f"killed ({r['kind']})", "killer": r["killer"], "detail": r.get("msg")} if r["failed"]
             else {"verdict": "survived", "detail": f"{r['tests_run']} tests passed [plain source]"})
    elif mutant_on:
        v = classify(r, fresh=True)
    else:
        v = {"verdict": "failed" if r["failed"] else "passed", "detail": r.get("msg")}
    v.update(cost=time.perf_counter() - t0, startup=w.startup, failures=r["failures"],
             tests_run=r["tests_run"], activations=r["activations"], teardown_error=r.get("teardown_error"))
    return v


def null_failures(ctx, lifetime, tests, budget):
    """VER-3 for fresh kills: same tests, same order, no mutant, fresh interpreter; cached per order."""
    key = hashlib.sha256((single(lifetime) + "|" + "\n".join(tests)).encode()).hexdigest()[:16]
    with ctx.lock:
        if key in ctx.null_cache:
            ctx.stats["null_hits"] += 1
            return set(ctx.null_cache[key]["failures"]), 0.0
    cost = 0.0
    for b in (budget * 2, budget * 6):  # a timed-out null run is retried with more slack, never cached
        v = run_fresh(ctx, "", tests, b, lifetime=lifetime, stop_first=False, mutant_on=False)
        cost += v["cost"]
        with ctx.lock:
            ctx.stats["null_runs"] += 1
            ctx.stats["null_cost"] += v["cost"]
        if v["verdict"] != "timeout":
            break
        with ctx.lock:
            ctx.stats["null_timeouts"] = ctx.stats.get("null_timeouts", 0) + 1
    fails = v.get("failures") or ([] if v["verdict"] == "passed" else ["<null run " + v["verdict"] + ">"])
    if v["verdict"] != "timeout":
        with ctx.lock:
            ctx.null_cache[key] = {"failures": fails, "cost": v["cost"], "n": len(tests)}
    return set(fails), cost


def fresh_confirmed(ctx, lt, mid, tests, budget):
    """Fresh run + VER-3 same-order no-mutant confirmation of a kill."""
    v = run_fresh(ctx, mid, tests, budget, lifetime=lt)
    if v["verdict"].startswith("killed (") and v["verdict"] != "killed (collection)":
        fails, cost = null_failures(ctx, lt, tests, budget)
        v["null_cost"] = cost
        if v["killer"] in fails or any(f.startswith("<null run") for f in fails):
            v["unconfirmed"] = v["verdict"]
            v["verdict"] = "suspect"
            v["reason"] = "null-same-order-failed"
            with ctx.lock:
                ctx.stats["fresh_kill_rejected_by_null"] += 1
        else:
            with ctx.lock:
                ctx.stats["fresh_kill_confirmed_by_null"] += 1
    return v


# --------------------------------------------------------------------------------- audited
def phase_audited(ctx, lt, limit=0):
    sample = ctx.load("sample.json")["sample"]
    if limit:  # bounded run (drf a1): a seeded subsample, in mutation-map order
        keep = set(random.Random(ctx.p["seed"] + 3).sample([m["id"] for m in sample], limit))
        sample = [m for m in sample if m["id"] in keep]
    B = Base(ctx, lt)
    out = {}
    t_start = time.perf_counter()
    warm = Worker(ctx, lifetime=lt)
    warm_started = 1
    for m in sample:
        mid = m["id"]
        rec = {"region": m["region"]}
        route = None
        cov = B.covering.get(mid, [])
        if m["region"] == "import-time":
            route = "import-time"
        elif mid in B.collection_reached:
            route = "collection-time"          # EXE-1 (v0.5)
        elif set(cov) & B.nonrerun:
            route = "non-rerunnable"           # VER-7a (v0.5)
        if route:
            ts = B.order(B.good) if route == "import-time" else B.order(cov)
            budget = B.full_budget() if route == "import-time" else 2 * B.budget(ts) + 10
            if not ts:
                ts = B.order(B.good)
                budget = B.full_budget()
            v = fresh_confirmed(ctx, lt, mid, ts, budget)
            rec.update(path="fresh-routed", route=route, final=v, cost=v["cost"] + v.get("null_cost", 0))
            ctx.stats[f"routed:{route}"] += 1
            out[mid] = rec
            print(f"  [{lt}] {mid} {route} {m['module']}:{m['line']} => {v['verdict']}", flush=True)
            continue
        ts = B.order(cov)
        budget = B.budget(ts)
        t0 = time.perf_counter()
        try:
            r = warm.request({"op": "run", "mutant": mid, "tests": ts, "confirm": True, "clear_hits": True},
                             budget)
            wv = classify(r, fresh=False)
            rec["warm"] = {**wv, "elapsed": r["elapsed"], "tests_run": r["tests_run"],
                           "hi_scope_setups": r["hi_scope_setups"], "teardown_error": r.get("teardown_error"),
                           "confirm_elapsed": r.get("confirm_elapsed")}
            if r["hi_scope_setups"]:
                ctx.stats["runs_with_hi_scope_setup_under_mutant"] += 1
            if r.get("teardown_error"):
                ctx.stats["boundary_teardown_errors"] += 1
        except Timeout:
            wv = {"verdict": "timeout", "reason": "timeout"}
            rec["warm"] = wv
        except Crash as c:
            wv = {"verdict": "crashed", "reason": f"crashed:{crash_name(c.rc)}"}
            rec["warm"] = wv
        warm_cost = time.perf_counter() - t0
        reason = wv.get("reason")
        if reason:  # VER-10: escalate, don't settle
            t1 = time.perf_counter()
            recycle = reason in ("confirm-failed", "killed-without-activation", "timeout") or \
                reason.startswith("crashed")
            if recycle:
                warm.kill()
                warm = Worker(ctx, lifetime=lt)
                warm_started += 1
                ctx.stats["warm_recycled"] += 1
            recycle_cost = time.perf_counter() - t1
            fb = 2 * budget + 10
            v = fresh_confirmed(ctx, lt, mid, ts, fb)
            ctx.stats[f"escalated:{reason}"] += 1
            rec.update(path="warm->fresh", escalation=reason, recycled=recycle, final=v,
                       cost=warm_cost + recycle_cost + v["cost"] + v.get("null_cost", 0), warm_cost=warm_cost,
                       recycle_cost=recycle_cost)
        else:
            rec.update(path="warm", final=wv, cost=warm_cost)
        out[mid] = rec
        print(f"  [{lt}] {mid} {m['module']}:{m['line']} {m['op']:18} {m['before'][:24]!r}->{m['after'][:24]!r} "
              f"=> {rec['final']['verdict']}" + (f"  [escalated: {reason} -> {rec['final']['verdict']}]"
                                                if reason else ""), flush=True)
    warm.close()
    ctx.save(f"audited-{lt}.json", {"results": out, "stats": dict(ctx.stats), "null_cache": ctx.null_cache,
                                    "elapsed": time.perf_counter() - t_start, "order_safe": B.safe,
                                    "warm_workers_started": warm_started})
    print(f"[{ctx.name}] audited[{lt}] done: {Counter(cat(r['final']['verdict']) for r in out.values())} "
          f"stats {dict(ctx.stats)}")


# -------------------------------------------------------------------------------- naive
def phase_naive(ctx):
    """Audits and v0.5 rules off: no confirmation, no activation check, no routing, no order check,
    recycle only after a timeout/crash. a2 fixture lifetime."""
    sample = ctx.load("sample.json")["sample"]
    B = Base(ctx, "run")
    out = {}
    w = Worker(ctx, lifetime="run")
    t_start = time.perf_counter()
    for m in sample:
        mid = m["id"]
        ts = B.ff(B.covering.get(mid, []))
        if not ts:
            out[mid] = {"verdict": "no coverage", "detail": "no test reaches it after import"}
            continue
        t0 = time.perf_counter()
        try:
            r = w.request({"op": "run", "mutant": mid, "tests": ts}, B.budget(ts))
            v = {"verdict": "killed" if r["failed"] else "survived", "killer": r.get("killer"),
                 "msg": r.get("msg"), "activations": r["activations"]}
        except Timeout:
            w = Worker(ctx, lifetime="run")
            v = {"verdict": "timeout"}
        except Crash as c:
            w = Worker(ctx, lifetime="run")
            v = {"verdict": "crashed", "detail": crash_name(c.rc)}
        v["cost"] = time.perf_counter() - t0
        out[mid] = v
    w.close()
    ctx.save("naive.json", {"results": out, "elapsed": time.perf_counter() - t_start})
    print(f"[{ctx.name}] naive: {Counter(v['verdict'] for v in out.values())}")


# -------------------------------------------------------------------------------- oracle
def oracle_tests(B, m, warm_order=False):
    if m["region"] == "import-time" or not B.covering.get(m["id"]):
        ts = B.good
        return (B.order(ts) if warm_order else B.suite_order(ts)), B.full_budget()
    ts = B.covering[m["id"]]
    ts = B.order(ts) if warm_order else B.suite_order(ts)
    return ts, 2 * B.budget(ts) + 10


def oracle_one(ctx, B, m, warm_order=False, mutant_on=True, no_instrument=False, root=None):
    ts, budget = oracle_tests(B, m, warm_order)
    return run_fresh(ctx, m["id"], ts, budget, lifetime=B.lt, mutant_on=mutant_on, no_instrument=no_instrument,
                     root=root)


def phase_oracle(ctx):
    sample = ctx.load("sample.json")["sample"]
    B = Base(ctx, "run")
    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip([m["id"] for m in sample], ex.map(lambda m: oracle_one(ctx, B, m), sample)))
    ctx.save("oracle.json", {"results": res, "elapsed": time.perf_counter() - t0})
    print(f"[{ctx.name}] oracle ({time.perf_counter() - t0:.0f}s): "
          f"{Counter(cat(v['verdict']) for v in res.values())}")


def phase_freshseq(ctx):
    """Fresh-only cost: sequential, first 20 runtime mutants of the sample, fresh interpreter, mutant
    before import, covering tests in the (safe) warm order, stop at first failure."""
    sample = ctx.load("sample.json")["sample"]
    B = Base(ctx, "run")
    seq = []
    for m in [m for m in sample if m["region"] == "runtime"][:20]:
        wait_ports()
        v = oracle_one(ctx, B, m, warm_order=True)
        seq.append({"id": m["id"], "cost": v["cost"], "startup": v.get("startup"), "verdict": v["verdict"]})
    ctx.save("fresh_seq.json", seq)
    print(f"[{ctx.name}] fresh-only mean {sum(s['cost'] for s in seq) / len(seq):.2f}s")


# -------------------------------------------------------------------------------- c'
def phase_cprime(ctx):
    """Uninstrumented oracle on a subsample: the mutant is written as plain source into a disposable
    copy of the project (one copy per pool slot, in scratch), no overlay; fresh interpreter,
    covering tests in suite order. Any c != c' that is not flaky is an instrumenter bug."""
    s = ctx.load("sample.json")
    byid = {m["id"]: m for m in s["sample"]}
    B = Base(ctx, "run")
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
    ctx.save("cprime.json", {"results": res, "elapsed": time.perf_counter() - t0,
                             "copy_hash_before": copy_hash, "copy_hash_after": after})
    print(f"[{ctx.name}] c' ({time.perf_counter() - t0:.0f}s): {Counter(cat(v['verdict']) for v in res.values())}; "
          f"copies restored: {all(h == copy_hash for h in after)}")


# -------------------------------------------------------------------------------- ver4
def phase_ver4(ctx):
    """VER-4 sampled: survivors (union over the three lifetimes), seed, 25% (min 10); full suite, pristine
    fresh interpreter, suite order or a safe order (VER-7b), budget from the harness's own no-mutant
    full run (PERF-5); a conversion counts only if the killer passes in the same-order null run."""
    s = ctx.load("sample.json")
    surv = set()
    for lt in LIFETIMES:
        for mid, r in ctx.load(f"audited-{lt}.json")["results"].items():
            if r["final"]["verdict"] == "survived":
                surv.add(mid)
    surv = sorted(surv)
    rng = random.Random(ctx.p["seed"] + 2)
    k = min(len(surv), max(10, round(0.25 * len(surv))))
    pick = sorted(rng.sample(surv, k))
    B = Base(ctx, "run")
    ts = B.order(B.good)
    budget = B.full_budget()
    print(f"[{ctx.name}] VER-4: {k}/{len(surv)} survivors, {'fastest-first' if B.safe else 'suite order'}, "
          f"budget {budget:.0f}s")
    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip(pick, ex.map(lambda mid: fresh_confirmed(ctx, "run", mid, ts, budget), pick)))
    for mid, v in res.items():
        if v["verdict"] != "survived":
            print(f"  {mid}: survived -> {v['verdict']}: {v.get('detail')}")
    ctx.save("ver4.json", {"results": res, "survivors": len(surv), "checked": k, "elapsed": time.perf_counter() - t0,
                           "null_cache": ctx.null_cache, "stats": dict(ctx.stats), "order_safe": B.safe})


# -------------------------------------------------------------------------------- analyze
def warm_clean(ctx, B, m):
    """A brand-new warm worker of this lifetime, this mutant only: in-process switching without
    earlier mutants (and, in a3, without session fixtures built under earlier mutants)."""
    mid = m["id"]
    ts = B.order(B.covering.get(mid, []))
    if not ts:
        return {"verdict": "no coverage"}
    try:
        w = Worker(ctx, lifetime=B.lt)
        r = w.request({"op": "run", "mutant": mid, "tests": ts, "confirm": True, "clear_hits": True},
                      B.budget(ts) + 60)
        w.close()
    except Timeout:
        return {"verdict": "timeout"}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc)}
    v = classify(r, fresh=False)
    v.update(naive="killed" if r["failed"] else "survived", activations=r["activations"])
    return v


def phase_analyze(ctx):
    sample = ctx.load("sample.json")
    byid = {m["id"]: m for m in sample["sample"]}
    aud = {lt: ctx.load(f"audited-{lt}.json")["results"] for lt in LIFETIMES}
    nai = ctx.load("naive.json")["results"]
    orc = ctx.load("oracle.json")["results"]
    cpr = ctx.load("cprime.json")["results"]
    v4 = ctx.load("ver4.json")["results"] if ctx.has("ver4.json") else {}
    Bs = {lt: Base(ctx, lt) for lt in LIFETIMES}
    rows = []
    for m in sample["sample"]:
        mid = m["id"]
        r = {"id": mid, "region": m["region"], "c": cat(orc[mid]["verdict"]), "b": cat(nai[mid]["verdict"])}
        for lt in LIFETIMES:
            if mid not in aud[lt]:  # bounded subsample (drf a1)
                r[lt] = None
                continue
            r[lt] = cat(aud[lt][mid]["final"]["verdict"])
            r[f"path_{lt}"] = aud[lt][mid]["path"]
        if mid in cpr:
            cp = cat(cpr[mid]["verdict"])
            r["cp"] = cp
        rows.append(r)

    def c_vs_cp(r):
        if "cp" not in r:
            return False
        c = "survived" if r["c"] == "not activated" else r["c"]
        return c != r["cp"]

    dis = [r for r in rows if any(r[lt] is not None and r[lt] != r["c"] for lt in LIFETIMES) or r["b"] != r["c"] or c_vs_cp(r)]
    print(f"[{ctx.name}] analyze: {len(dis)} mutants with any disagreement; explaining each")
    B2 = Bs["run"]

    def explain(r):
        m = byid[r["id"]]
        ex = {"c2": oracle_one(ctx, B2, m), "null": oracle_one(ctx, B2, m, mutant_on=False)}
        for lt in LIFETIMES:
            if (r[lt] is not None and r[lt] != r["c"]) or (lt == "run" and r["b"] != r["c"]):
                key = "test" if lt == "test" else "run"
                if f"d_{key}" not in ex:
                    ex[f"d_{key}"] = oracle_one(ctx, Bs[lt], m, warm_order=True)
                if m["region"] == "runtime":
                    ex[f"e_{lt}"] = warm_clean(ctx, Bs[lt], m)
        if c_vs_cp(r):
            ex["cp2"] = run_cp_again(ctx, B2, m)
        return ex

    with ThreadPoolExecutor(POOL) as ex:
        exps = list(ex.map(explain, dis))
    for r, e in zip(dis, exps):
        r["explain"] = e
        for lt in LIFETIMES:
            r[f"label_{lt}"] = (label(r[lt], r, e, lt, aud[lt][r["id"]])
                                if r[lt] is not None and r[lt] != r["c"] else None)
        r["label_b"] = label(r["b"], r, e, "run", None, naive=True) if r["b"] != r["c"] else None
        r["label_cp"] = label_cp(r, e) if c_vs_cp(r) else None
    ctx.save("analysis.json", {"rows": rows, "disagreements": dis})
    summarize(ctx, rows, dis)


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
    c2 = cat(e["c2"]["verdict"])
    cp2 = cat(e["cp2"]["verdict"])
    if c2 != r["c"] or cp2 != r["cp"]:
        return "flaky (c or c' changes on re-run)"
    if e["null"]["verdict"] == "failed":
        return "oracle artefact (test fails with no mutant)"
    return "INSTRUMENTER: instrumented and plain-source mutant behave differently"


def label(x, r, e, lt, arec, naive=False):
    c, c2 = r["c"], cat(e["c2"]["verdict"])
    if c2 != c:
        return "oracle flaky"
    if e["null"]["verdict"] == "failed":
        return "oracle artefact (test fails with no mutant in this order/subset)"
    if x == "no coverage" and r["region"] == "import-time":
        return "naive: import-time mutant has no runtime coverage"
    if naive and x == "survived" and c == "not activated":
        return "naive: no activation check (audit would label not activated)"
    key = "test" if lt == "test" else "run"
    d = cat(e.get(f"d_{key}", {}).get("verdict"))
    if x == "suspect":
        return "audit: suspect (unconfirmed kill), oracle " + c
    path = arec["path"] if arec else "warm"
    if path != "warm" and d == x:
        return "test-order effect on the fresh path (fresh in the pipeline's order agrees with a)"
    if path != "warm":
        return "fresh-path verdict differs (no warm state involved)"
    if d == x:
        return "test-order effect (fresh in warm order agrees with warm)"
    ev = cat((e.get(f"e_{lt}") or {}).get("naive" if naive else "verdict"))
    if x == "timeout" and c != "timeout" and (d == c or ev == c):
        return "timeout budget artefact (a run with more slack gives the oracle's verdict)"
    if ev == x:
        return "warm-path effect, single mutant (a clean warm worker reproduces it)"
    if ev == c:
        return "CROSS-MUTANT STATE LEAK (clean warm worker agrees with oracle)"
    return "unexplained"


def summarize(ctx, rows, dis):
    rt = [r for r in rows if r["region"] == "runtime"]
    it = [r for r in rows if r["region"] == "import-time"]

    def rate(rs, k):
        rs = [r for r in rs if r[k] is not None]
        return sum(1 for r in rs if r[k] != r["c"]), len(rs)

    def flips(rs, k):
        return sum(1 for r in rs if r[k] is not None and flip(r[k], r["c"]))

    s = {"n": len(rows), "runtime": len(rt), "import_time": len(it)}
    for k in LIFETIMES + ["b"]:
        s[f"{k}_vs_c_runtime"] = rate(rt, k)
        s[f"{k}_vs_c_import"] = rate(it, k)
        s[f"{k}_flips_runtime"] = flips(rt, k)
        s[f"{k}_flips_import"] = flips(it, k)
        s[f"labels_{k}"] = dict(Counter(r[f"label_{k}"] for r in dis if r.get(f"label_{k}")))
        s[f"verdicts_{k}"] = dict(Counter(r[k] for r in rows if r[k] is not None))
    s["verdicts_c"] = dict(Counter(r["c"] for r in rows))
    cps = [r for r in rows if "cp" in r]
    s["cp_n"] = len(cps)
    s["c_vs_cp"] = sum(1 for r in dis if r.get("label_cp"))
    s["labels_cp"] = dict(Counter(r["label_cp"] for r in dis if r.get("label_cp")))
    ctx.save("summary.json", s)
    print(json.dumps(s, indent=1))
    for r in dis:
        print(f"  {r['id']} {r['region']:11} a1={r['test'] or '-':10} a2={r['run']:10} a3={r['worker']:10} "
              f"b={r['b']:10} c={r['c']:10} c'={r.get('cp', '-'):10} | "
              + " | ".join(f"{k}:{r.get('label_' + k)}" for k in LIFETIMES + ['b', 'cp'] if r.get('label_' + k)))


# --------------------------------------------------------------------------------- quiet
def time_wait_count():
    out = subprocess.run(["netstat", "-an"], capture_output=True, text=True).stdout
    return sum(1 for ln in out.splitlines() if "TIME_WAIT" in ln)


def wait_ports(limit=8000):
    """Starlette: each TestClient portal makes a new asyncio loop, whose Windows self-pipe is a loopback TCP
    socketpair; ~1,600 TIME_WAIT sockets per suite run. Wait until the 16,384-port dynamic range has room."""
    t0 = time.perf_counter()
    while time_wait_count() > limit:
        time.sleep(5)
    return time.perf_counter() - t0


def phase_quiet(ctx):
    """Re-run, one at a time with the port range drained, every run that ended in a timeout: the oracle (c),
    each lifetime's fresh-path run, c', and VER-4 checks."""
    an = ctx.load("analysis.json")
    byid = {m["id"]: m for m in ctx.load("sample.json")["sample"]}
    Bs = {lt: Base(ctx, lt) for lt in LIFETIMES}
    aud = {lt: ctx.load(f"audited-{lt}.json")["results"] for lt in LIFETIMES}
    out, waited = {}, 0.0
    t_start = time.perf_counter()
    for r in an["rows"]:
        lts = [lt for lt in LIFETIMES if r[lt] == "timeout"]
        if not (lts or r["c"] == "timeout" or r.get("cp") == "timeout"):
            continue
        m, q = byid[r["id"]], {}
        waited += wait_ports()
        q["c"] = oracle_one(ctx, Bs["run"], m)
        for lt in lts:
            waited += wait_ports()
            q[f"a_{lt}"] = {"path": aud[lt][r["id"]]["path"], **oracle_one(ctx, Bs[lt], m, warm_order=True)}
        if r.get("cp") == "timeout":
            waited += wait_ports()
            q["cp"] = run_cp_again(ctx, Bs["run"], m)
        out[r["id"]] = q
        print(f"  {r['id']} {m['region']:11} " + " ".join(f"{k}={cat(v['verdict'])}" for k, v in q.items()), flush=True)
    v4 = ctx.load("ver4.json")
    B = Base(ctx, "run")
    ts, budget = B.order(B.good), B.full_budget()
    v4q = {}
    for mid, v in v4["results"].items():
        if v["verdict"] == "timeout":
            waited += wait_ports()
            v4q[mid] = fresh_confirmed(ctx, "run", mid, ts, budget)
            print(f"  VER-4 {mid}: {v4q[mid]['verdict']}", flush=True)
    ctx.save("quiet.json", {"rows": out, "ver4": v4q, "waited": waited, "elapsed": time.perf_counter() - t_start})
    print(f"[{ctx.name}] quiet: {len(out)} mutants + {len(v4q)} VER-4 re-run; waited {waited:.0f}s for ports")


# --------------------------------------------------------------------------------- timing
def phase_timing(ctx, reps=3, lite=False):
    """Suite time, best of 3, machine otherwise idle. Harness rows run every baseline-passing test."""
    b = ctx.load("baseline.json") if ctx.has("baseline.json") else None
    res = {}
    for _ in range(reps):
        modes = [("harness_plain_a1", dict(no_instrument=True, lifetime="test")),
                 ("harness_plain_a2", dict(no_instrument=True, lifetime="run"))]
        if not lite:
            modes += [("instrumented_a1", dict(lifetime="test")), ("instrumented_a2", dict(lifetime="run"))]
        for name, kw in modes:
            if any(x["suite"] > 120 for x in res.get(name, [])):
                continue  # bounded: a mode over 2 min (drf a1) is measured once
            wait_ports()
            w = Worker(ctx, **kw)
            tests = w.ready["tests"]
            r = w.request({"op": "run", "mutant": "", "tests": tests, "stop_first": False}, 3600)
            w.close()
            res.setdefault(name, []).append({"startup": w.startup, "suite": r["run_elapsed"],
                                             "failed": len(r["failures"]), "n": len(tests)})
        if not lite and not any(x["suite"] > 120 for x in res.get("coverage_a1", [])):
            w = Worker(ctx, record_imports=True, lifetime="test")
            t0 = time.perf_counter()
            w.request({"op": "coverage"}, 3600)
            res.setdefault("coverage_a1", []).append({"startup": w.startup, "suite": time.perf_counter() - t0})
            w.close()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST", "DATEUTIL_", "DJANGO"))}
        tmpd = tempfile.mkdtemp(dir=ctx.tmp)
        env.update(TEMP=tmpd, TMP=tmpd, **ctx.p["env"])
        t0 = time.perf_counter()
        subprocess.run([str(ctx.py), "-B", "-P", "-s", "-c",
                        f"import sys; sys.path.insert(0, {ctx.p['src']!r}); import pytest; "
                        f"sys.exit(pytest.main(sys.argv[1:]))", "-q", "-p", "no:cacheprovider"] + ctx.p["args"],
                       cwd=ctx.root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        res.setdefault("pytest_cli", []).append({"total": time.perf_counter() - t0})
        shutil.rmtree(tmpd, ignore_errors=True)
    ctx.save("timing.json" if not lite else "timing-lite.json", res)
    for k, v in res.items():
        print(f"[{ctx.name}] timing {k}: {v}")


PHASES = ["map", "baseline", "coverage2", "sample", "audited", "naive", "oracle", "cprime", "ver4", "freshseq", "analyze", "quiet",
          "timing"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--phase", required=True)
    ap.add_argument("--lifetime", default="run", choices=LIFETIMES)
    ap.add_argument("--lite", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    ctx = Ctx(args.project, args.scratch)
    phases = args.phase.split(",")
    before = tree_hash(ctx.root)
    if ctx.has("baseline.json"):
        rd = ctx.load("baseline.json")["ready"]
        ctx.base_collect_errors = len(rd["collect_errors"])
        ctx.base_tests = set(rd["tests"])
        ctx.startup_budget = max(60, 10 * ctx.load("baseline.json")["passes"]["run"]["startup"])
    for ph in phases:
        t0 = time.perf_counter()
        print(f"===== [{ctx.name}] phase {ph}", flush=True)
        if ph == "audited":
            phase_audited(ctx, args.lifetime, args.limit)
        elif ph == "timing":
            phase_timing(ctx, lite=args.lite)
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
        f.write(f"{time.strftime('%H:%M:%S')} {','.join(phases)} {args.lifetime} {before} {after}\n")
    return 0 if before == after else 1


if __name__ == "__main__":
    sys.exit(main())
