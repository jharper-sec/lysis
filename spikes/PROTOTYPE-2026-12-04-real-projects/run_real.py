"""PROTOTYPE (throwaway) - lysis real-projects spike supervisor.

Question: on real projects, how often does the AUDITED warm-worker verdict disagree with a
fresh-interpreter oracle (i.e. how many state-leak errors does the audit layer miss), and what
do escalations and instrumentation overhead cost at real scale?

Per sampled mutant, three verdicts:
  a  audited warm  - prototype pipeline: warm in-process switch, activation evidence (VER-5),
                     kill confirmation (VER-3), escalation to fresh + recycle (VER-10)
  b  naive warm    - a separate long-lived warm worker, same mutant order, every audit off
  c  oracle        - fresh interpreter, mutant switched on BEFORE import, covering tests in suite
                     order, every covering test run (full suite in suite order for import-time)
plus a' = a after full-suite survivor re-confirmation (VER-4).

Every a!=c (and b!=c) is re-run to explain it:
  c2   oracle again                         -> flaky if it changes
  null fresh, NO mutant, same tests/order   -> oracle artefact if a test fails
  d    fresh, mutant before import, warm's test order (fastest first)  -> order effect if d==a
  e    clean warm worker (no earlier mutants), in-process switch, warm order, audited
       -> e==a and d!=a : switching-after-import effect (not a leak between mutants)
       -> e==c and a!=c : cross-mutant state leak the audit missed

Usage (from this directory, with the PROJECT's venv python so ast/ids match the workers):
  <venv>/python -I -B run_real.py --project mit --scratch <dir> --phase all
  phases: map baseline sample audited ver4 naive oracle analyze timing  (comma-separated or 'all')
"""
import argparse
import hashlib
import json
import os
import queue
import random
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lysis_spike.mutate import list_mutants, instrument  # noqa: E402

SEED = 20261204
N_RUNTIME = 250
N_IMPORT = 30
POOL = 8

PROJECTS = {
    # plain: measured plain `pytest` wall time (s); full-suite budgets derive from it (PERF-5),
    # not from coverage-mode durations, which are 2.5-7x inflated.
    "mit": dict(plain=19, dir="mit", src=".", targets="more_itertools", pkg="more_itertools",
                args=["tests"]),
    "dateutil": dict(plain=18, dir="dateutil", src="src", targets="dateutil", pkg="src/dateutil",
                     args=["tests", "--ignore=tests/property",
                           # need an installed distribution / a child interpreter: env artefacts
                           "--deselect=tests/test_imports.py::test_version_matches_distribution_metadata",
                           "--deselect=tests/test_imports.py::test_import_without_six"]),
    "werkzeug": dict(plain=9, dir="werkzeug", src="src", targets="werkzeug", pkg="src/werkzeug",
                     args=["tests", "-m", "not dev_server"]),  # dev_server = subprocess (EXE-6)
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


class Ctx:
    def __init__(self, name, scratch):
        self.name = name
        self.p = PROJECTS[name]
        self.root = Path(scratch) / self.p["dir"]
        self.py = Path(scratch) / f"venv-{name}" / "Scripts" / "python.exe"
        self.out = HERE / "results" / name
        self.out.mkdir(parents=True, exist_ok=True)
        self.log = open(Path(scratch) / f"{name}-workers.log", "a", encoding="utf-8")
        self.stats = Counter()
        self.lock = threading.Lock()

    def save(self, fn, obj):
        (self.out / fn).write_text(json.dumps(obj, indent=1, sort_keys=True), encoding="utf-8")

    def load(self, fn):
        return json.loads((self.out / fn).read_text(encoding="utf-8"))

    def has(self, fn):
        return (self.out / fn).exists()


class Worker:
    def __init__(self, ctx, mutant="", record_imports=False, no_instrument=False):
        p = ctx.p
        cmd = [str(ctx.py), "-B", "-P", "-s", "-c", BOOT, "--project", str(ctx.root), "--src", p["src"],
               "--targets", p["targets"], "--pytest-args", json.dumps(p["args"])]
        if mutant:
            cmd += ["--mutant", mutant]
        if record_imports:
            cmd.append("--record-imports")
        if no_instrument:
            cmd.append("--no-instrument")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PYTHON", "PYTEST", "DATEUTIL_", "VIRTUAL_ENV", "UV_"))}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0", PYTHONUTF8="1")
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(cmd, cwd=ctx.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=ctx.log, text=True, encoding="utf-8", env=env)
        self.q = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.ready = self.recv(300)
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
        try:
            self.proc.kill()
            self.proc.wait()
        except Exception:
            pass

    def close(self):
        try:
            self.proc.stdin.write('{"op": "exit"}\n')
            self.proc.stdin.close()
            self.proc.wait(20)
        except Exception:
            self.kill()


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
    if v.startswith("killed"):
        return "killed"
    return v


# ------------------------------------------------------------------------------------- map
def phase_map(ctx):
    pkgroot = ctx.root / ctx.p["pkg"]
    srcroot = ctx.root / ctx.p["src"]
    muts, errors, per_mod = [], {}, {}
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
        muts += [m.as_dict() for m in ms]
    ids = [m["id"] for m in muts]
    dup = [k for k, n in Counter(ids).items() if n > 1]
    for i, m in enumerate(muts):
        m["idx"] = i
    ctx.save("mutants.json", {"mutants": muts, "errors": errors, "per_module": per_mod, "dup_ids": dup})
    c = Counter(m["region"] for m in muts)
    print(f"[{ctx.name}] map: {len(muts)} mutants ({dict(c)}), {len(per_mod)} modules, "
          f"instrumentation errors: {errors or 'none'}, duplicate ids: {len(dup)}")
    ops = Counter((m["region"], m["op"]) for m in muts)
    print(f"  by op: {dict(ops)}")


# -------------------------------------------------------------------------------- baseline
def phase_baseline(ctx):
    t0 = time.perf_counter()
    w = Worker(ctx, record_imports=True)
    r = w.ready
    print(f"[{ctx.name}] coverage worker startup {w.startup:.1f}s, {len(r['tests'])} tests, "
          f"collect errors {len(r['collect_errors'])}, instrumented modules {len(r['instrumented'])}, "
          f"instrument errors {r['instrument_errors'] or 'none'}, bypassed {r['bypassed'] or 'none'}")
    cov = w.request({"op": "coverage"}, 3600)
    w.close()
    elapsed = time.perf_counter() - t0
    failing = {t: c["msg"] for t, c in cov["coverage"].items() if not c["passed"]}
    print(f"  coverage run {elapsed:.1f}s; tests failing in coverage mode: {len(failing)}")
    for t, m in list(failing.items())[:20]:
        print(f"    FAIL {t}: {m}")
    late = {m: n for m, n in cov["late_imports"].items() if m not in r["instrumented"]}
    print(f"  modules first imported DURING tests (lazy imports): {late or 'none'}")
    ctx.save("baseline.json", {"ready": r, "coverage": cov["coverage"], "failing": failing,
                               "late_imports": late, "startup": w.startup, "elapsed": elapsed})


def covering_map(ctx):
    b = ctx.load("baseline.json")
    tests = b["ready"]["tests"]
    order = {t: i for i, t in enumerate(tests)}
    covering = {}
    for t, c in b["coverage"].items():
        if not c["passed"]:
            continue  # a test that fails in the baseline cannot kill anything
        for mid in c["reached"]:
            covering.setdefault(mid, []).append(t)
    dur = {t: c["dur"] for t, c in b["coverage"].items()}
    good = [t for t in tests if b["coverage"][t]["passed"]]
    return b, tests, order, covering, dur, good


# ---------------------------------------------------------------------------------- sample
def phase_sample(ctx):
    muts = ctx.load("mutants.json")["mutants"]
    b, tests, order, covering, dur, good = covering_map(ctx)
    imp_reached = set(b["ready"]["import_reached"])
    rt = [m for m in muts if m["region"] == "runtime"]
    it = [m for m in muts if m["region"] == "import-time"]
    rt_cov = [m["id"] for m in rt if covering.get(m["id"])]
    # import-time points reached at import during collection, or during a test (lazy import)
    it_reached = [m["id"] for m in it if m["id"] in imp_reached or covering.get(m["id"])]
    it_lazy = [m["id"] for m in it if m["id"] not in imp_reached and covering.get(m["id"])]
    rng = random.Random(SEED)
    s_rt = set(rng.sample(rt_cov, min(N_RUNTIME, len(rt_cov))))
    s_it = set(rng.sample(it_reached, min(N_IMPORT, len(it_reached))))
    sample = [m for m in muts if m["id"] in s_rt or m["id"] in s_it]  # mutation-map order
    info = {"seed": SEED, "population": len(muts), "runtime": len(rt), "runtime_covered": len(rt_cov),
            "import_time": len(it), "import_time_reached": len(it_reached),
            "import_time_reached_only_lazily": len(it_lazy),
            "sampled_runtime": len(s_rt), "sampled_import_time": len(s_it)}
    ctx.save("sample.json", {"info": info, "sample": sample})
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
        return {"verdict": f"killed ({r['kind']})", "detail": f"{r['killer']} [{path}] {r.get('msg')}"}
    if act == 0:
        return {"verdict": "not activated", "reason": "not-activated",
                "detail": f"{r['tests_run']} tests passed, mutated code never ran [{path}]"}
    return {"verdict": "survived", "detail": f"{r['tests_run']} tests passed, activations={act} [{path}]"}


def run_fresh(ctx, mid, tests, budget, stop_first=True, mutant_on=True):
    """New interpreter; mutant switched on BEFORE import (or no mutant at all for the null oracle)."""
    t0 = time.perf_counter()
    try:
        w = Worker(ctx, mutant=mid if mutant_on else "")
    except Crash as c:
        return {"verdict": "crashed", "detail": f"during import/collection: {crash_name(c.rc)}",
                "cost": time.perf_counter() - t0}
    except Timeout:
        return {"verdict": "timeout", "detail": "startup", "cost": time.perf_counter() - t0}
    base_errs = ctx.base_collect_errors
    if len(w.ready["collect_errors"]) > base_errs:
        w.close()
        return {"verdict": "unviable", "detail": "collection error: " + w.ready["collect_errors"][0][:160],
                "cost": time.perf_counter() - t0, "startup": w.startup}
    try:
        r = w.request({"op": "run", "mutant": mid if mutant_on else "", "tests": tests,
                       "confirm": False, "stop_first": stop_first}, budget)
    except Timeout:
        return {"verdict": "timeout", "detail": f"no result within {budget:.0f}s [fresh]",
                "cost": time.perf_counter() - t0, "startup": w.startup}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc), "cost": time.perf_counter() - t0,
                "startup": w.startup}
    w.close()
    v = classify(r, fresh=True) if mutant_on else {"verdict": "failed" if r["failed"] else "passed",
                                                   "detail": r.get("msg")}
    v.update(cost=time.perf_counter() - t0, startup=w.startup, failures=r["failures"],
             tests_run=r["tests_run"], activations=r["activations"])
    return v


def full_budget_for(ctx, good, dur):
    return min(3 * sum(dur[t] for t in good) + 60, 4 * ctx.p["plain"] + 30)


def budget_for(tests, dur, mult=10, extra=2.0, cap=60):
    return min(mult * sum(dur.get(t, 1.0) for t in tests) + extra, cap)


# --------------------------------------------------------------------------------- audited
def phase_audited(ctx):
    sample = ctx.load("sample.json")["sample"]
    b, tests, order, covering, dur, good = covering_map(ctx)
    by_speed = sorted(good, key=dur.get)
    full_budget = full_budget_for(ctx, good, dur)
    out = {}
    t_start = time.perf_counter()
    warm = Worker(ctx)
    for m in sample:
        mid = m["id"]
        rec = {"region": m["region"]}
        if m["region"] == "import-time":
            v = run_fresh(ctx, mid, by_speed, full_budget)
            rec.update(path="fresh-only", final=v, cost=v["cost"])
            out[mid] = rec
            print(f"  {mid} import-time {m['module']}:{m['line']} {m['before']!r}->{m['after']!r} => {v['verdict']}")
            continue
        ts = sorted(covering[mid], key=dur.get)
        budget = budget_for(ts, dur)
        t0 = time.perf_counter()
        try:
            r = warm.request({"op": "run", "mutant": mid, "tests": ts, "confirm": True, "clear_hits": True},
                             budget)
            wv = classify(r, fresh=False)
            rec["warm"] = {**wv, "elapsed": r["elapsed"], "tests_run": r["tests_run"]}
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
                warm = Worker(ctx)
                ctx.stats["warm_recycled"] += 1
            recycle_cost = time.perf_counter() - t1
            fb = budget * 2 if reason == "timeout" else budget + 30
            v = run_fresh(ctx, mid, ts, fb)
            rec.update(path="warm->fresh", escalation=reason, recycled=recycle, final=v,
                       cost=warm_cost + recycle_cost + v["cost"], warm_cost=warm_cost, recycle_cost=recycle_cost)
        else:
            rec.update(path="warm", final=wv, cost=warm_cost)
        out[mid] = rec
        print(f"  {mid} {m['module']}:{m['line']} {m['op']:18} {m['before'][:28]!r}->{m['after'][:28]!r} "
              f"=> {rec['final']['verdict']}" + (f"  [escalated: {reason} -> {rec['final']['verdict']}]"
                                                if reason else ""), flush=True)
    warm.close()
    ctx.save("audited.json", {"results": out, "stats": dict(ctx.stats),
                              "elapsed": time.perf_counter() - t_start})


# -------------------------------------------------------------------------------- ver4
def phase_ver4(ctx):
    aud = ctx.load("audited.json")["results"]
    b, tests, order, covering, dur, good = covering_map(ctx)
    by_speed = sorted(good, key=dur.get)
    full_budget = full_budget_for(ctx, good, dur)
    surv = [mid for mid, r in aud.items() if r["final"]["verdict"] == "survived"]
    print(f"[{ctx.name}] VER-4: re-confirming {len(surv)} survivors, full suite, pristine fresh, pool={POOL}")
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip(surv, ex.map(lambda mid: run_fresh(ctx, mid, by_speed, full_budget), surv)))
    for mid, v in res.items():
        if v["verdict"] != "survived":
            print(f"  {mid}: survived -> {v['verdict']}: {v.get('detail')}")
    ctx.save("ver4.json", res)


def phase_ver4null(ctx):
    """No mutant, fresh, full suite in the order VER-4 and escalations use (fastest first), every test
    run. A test failing here fails for reasons of order, not mutation: VER-4 'kills' by it are artefacts."""
    b, tests, order, covering, dur, good = covering_map(ctx)
    by_speed = sorted(good, key=dur.get)
    out = []
    for _ in range(2):
        r = run_fresh(ctx, "", by_speed, 3600, stop_first=False, mutant_on=False)
        out.append(r)
        print(f"[{ctx.name}] null run, fastest-first full suite, no mutant: {r['verdict']}, failures {r.get('failures')}")
    ctx.save("ver4null.json", out)


def phase_ver4retry(ctx):
    """Re-run VER-4 timeouts with a budget calibrated on the harness's own no-mutant full-suite time
    (ver4null), as a real tool would calibrate in its baseline (PERF-5)."""
    v4 = ctx.load("ver4.json")
    b, tests, order, covering, dur, good = covering_map(ctx)
    by_speed = sorted(good, key=dur.get)
    base = max(r["cost"] for r in ctx.load("ver4null.json"))
    budget = 3 * base + 30
    retry = [mid for mid, v in v4.items() if v["verdict"] == "timeout"]
    print(f"[{ctx.name}] VER-4 retry: {len(retry)} timeouts, budget {budget:.0f}s (null run {base:.0f}s), pool 4")
    with ThreadPoolExecutor(4) as ex:
        res = dict(zip(retry, ex.map(lambda mid: run_fresh(ctx, mid, by_speed, budget), retry)))
    for mid, v in res.items():
        print(f"  {mid}: timeout -> {v['verdict']}")
        v["first_attempt"] = v4[mid]
        v4[mid] = v
    ctx.save("ver4.json", v4)


# -------------------------------------------------------------------------------- naive
def phase_naive(ctx):
    sample = ctx.load("sample.json")["sample"]
    b, tests, order, covering, dur, good = covering_map(ctx)
    out = {}
    w = Worker(ctx)
    t_start = time.perf_counter()
    for m in sample:
        mid = m["id"]
        ts = sorted(covering.get(mid, []), key=dur.get)
        if not ts:
            out[mid] = {"verdict": "no coverage", "detail": "no test reaches it after import"}
            continue
        t0 = time.perf_counter()
        try:
            r = w.request({"op": "run", "mutant": mid, "tests": ts}, budget_for(ts, dur))
            v = {"verdict": "killed" if r["failed"] else "survived", "killer": r.get("killer"),
                 "msg": r.get("msg"), "activations": r["activations"]}
        except Timeout:
            w = Worker(ctx)
            v = {"verdict": "timeout"}
        except Crash as c:
            w = Worker(ctx)
            v = {"verdict": "crashed", "detail": crash_name(c.rc)}
        v["cost"] = time.perf_counter() - t0
        out[mid] = v
    w.close()
    ctx.save("naive.json", {"results": out, "elapsed": time.perf_counter() - t_start})
    print(f"[{ctx.name}] naive: {Counter(v['verdict'] for v in out.values())}")


# -------------------------------------------------------------------------------- oracle
def oracle_one(ctx, m, covering, order, good, dur, warm_order=False, mutant_on=True, stop_first=False):
    mid = m["id"]
    if m["region"] == "import-time":
        ts = sorted(good, key=dur.get) if warm_order else list(good)
        return run_fresh(ctx, mid, ts, full_budget_for(ctx, good, dur), stop_first=True, mutant_on=mutant_on)
    ts = covering[mid]
    ts = sorted(ts, key=dur.get) if warm_order else sorted(ts, key=order.get)
    return run_fresh(ctx, mid, ts, budget_for(ts, dur, cap=120) + 30, stop_first=stop_first, mutant_on=mutant_on)


def phase_oracle(ctx):
    sample = ctx.load("sample.json")["sample"]
    b, tests, order, covering, dur, good = covering_map(ctx)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip([m["id"] for m in sample],
                       ex.map(lambda m: oracle_one(ctx, m, covering, order, good, dur), sample)))
    ctx.save("oracle.json", {"results": res, "elapsed": time.perf_counter() - t0})
    print(f"[{ctx.name}] oracle ({time.perf_counter() - t0:.0f}s): "
          f"{Counter(cat(v['verdict']) for v in res.values())}")
    # fresh-only cost, measured sequentially on the first 20 runtime mutants of the sample
    seq = []
    for m in [m for m in sample if m["region"] == "runtime"][:20]:
        v = oracle_one(ctx, m, covering, order, good, dur, warm_order=True)
        seq.append({"id": m["id"], "cost": v["cost"], "startup": v.get("startup")})
    ctx.save("fresh_seq.json", seq)


# -------------------------------------------------------------------------------- analyze
def warm_clean(ctx, m, covering, dur):
    """A brand-new warm worker, this mutant only: in-process switching without earlier mutants."""
    mid = m["id"]
    ts = sorted(covering.get(mid, []), key=dur.get)
    if not ts:
        return {"verdict": "no coverage"}
    try:
        w = Worker(ctx)
        r = w.request({"op": "run", "mutant": mid, "tests": ts, "confirm": True, "clear_hits": True},
                      budget_for(ts, dur) + 60)
        w.close()
    except Timeout:
        return {"verdict": "timeout"}
    except Crash as c:
        return {"verdict": "crashed", "detail": crash_name(c.rc)}
    v = classify(r, fresh=False)
    v.update(naive="killed" if r["failed"] else "survived", activations=r["activations"])
    return v


def phase_analyze(ctx):
    sample = ctx.load("sample.json")["sample"]
    aud = ctx.load("audited.json")["results"]
    nai = ctx.load("naive.json")["results"]
    orc = ctx.load("oracle.json")["results"]
    v4 = ctx.load("ver4.json") if ctx.has("ver4.json") else {}
    b, tests, order, covering, dur, good = covering_map(ctx)
    rows = []
    for m in sample:
        mid = m["id"]
        a = cat(aud[mid]["final"]["verdict"])
        a2 = cat(v4[mid]["verdict"]) if mid in v4 else a
        bb = cat(nai[mid]["verdict"])
        c = cat(orc[mid]["verdict"])
        rows.append({"id": mid, "region": m["region"], "a": a, "a_ver4": a2, "b": bb, "c": c,
                     "path": aud[mid]["path"], "escalation": aud[mid].get("escalation")})
    dis = [r for r in rows if r["a"] != r["c"] or r["b"] != r["c"] or r["a_ver4"] != r["c"]]
    print(f"[{ctx.name}] analyze: {len(dis)} mutants with any disagreement; explaining each")
    byid = {m["id"]: m for m in sample}

    def explain(r):
        m = byid[r["id"]]
        ex = {}
        ex["c2"] = oracle_one(ctx, m, covering, order, good, dur)
        ex["null"] = oracle_one(ctx, m, covering, order, good, dur, mutant_on=False)
        # d mirrors the warm path: fastest first, stop at first failure
        ex["d"] = oracle_one(ctx, m, covering, order, good, dur, warm_order=True, stop_first=True)
        if cat(orc[r["id"]]["verdict"]) == "timeout":
            # suite order but stop at first failure: was the oracle's timeout a hang AFTER the kill?
            ex["cs"] = oracle_one(ctx, m, covering, order, good, dur, stop_first=True)
        if m["region"] == "runtime":
            ex["e"] = warm_clean(ctx, m, covering, dur)
        return ex

    with ThreadPoolExecutor(4) as ex:
        exps = list(ex.map(explain, dis))
    for r, e in zip(dis, exps):
        r["explain"] = e
        r["label_a"] = label(r["a"], r, e) if r["a"] != r["c"] else None
        r["label_b"] = label(r["b"], r, e, naive=True) if r["b"] != r["c"] else None
        r["label_a_ver4"] = label(r["a_ver4"], r, e) if r["a_ver4"] != r["c"] else None
    ctx.save("analysis.json", {"rows": rows, "disagreements": dis})
    summarize(ctx, rows, dis, aud, nai, orc, v4)


def phase_resummarize(ctx):
    """Recompute a' (after VER-4) and the summary from saved runs, without new explanation runs."""
    an = ctx.load("analysis.json")
    aud, nai, orc = ctx.load("audited.json")["results"], ctx.load("naive.json")["results"],         ctx.load("oracle.json")["results"]
    v4 = ctx.load("ver4.json") if ctx.has("ver4.json") else {}
    rows, dis = an["rows"], an["disagreements"]
    for r in rows + dis:
        r["a_ver4"] = cat(v4[r["id"]]["verdict"]) if r["id"] in v4 else r["a"]
    for r in dis:
        e = r["explain"]
        r["label_a"] = label(r["a"], r, e) if r["a"] != r["c"] else None
        r["label_b"] = label(r["b"], r, e, naive=True) if r["b"] != r["c"] else None
        r["label_a_ver4"] = label(r["a_ver4"], r, e) if r["a_ver4"] != r["c"] else None
    ctx.save("analysis.json", {"rows": rows, "disagreements": dis})
    summarize(ctx, rows, dis, aud, nai, orc, v4)


def label(x, r, e, naive=False):
    c, c2 = r["c"], cat(e["c2"]["verdict"])
    if c2 != c:
        return "oracle flaky"
    if c == "timeout" and "cs" in e and cat(e["cs"]["verdict"]) == x:
        return "oracle artefact: runs every covering test, a later one hangs after the kill"
    if e["null"]["verdict"] == "failed":
        return "oracle artefact (test fails with no mutant in this order/subset)"
    if x == "no coverage" and r["region"] == "import-time":
        return "naive: import-time mutant has no runtime coverage"
    d = cat(e["d"]["verdict"])
    if d == x:
        return "test-order effect (fresh in warm order agrees with warm)"
    if x == "timeout" and c != "timeout" and (d == c or cat(e.get("e", {}).get("verdict")) == c):
        return "timeout budget artefact (a run with more slack gives the oracle's verdict)"
    if not naive and r.get("path") == "warm->fresh":
        return "fresh-path verdict differs (no warm state involved)"
    if "e" in e:
        ev = cat(e["e"]["naive"] if naive else e["e"]["verdict"])
        if naive and x == "survived" and c == "not activated":
            return "naive: no activation check (audit would label not activated)"
        if ev == x:
            return "switch-after-import (a clean warm worker reproduces it)"
        if ev == c:
            return "cross-mutant state leak (clean warm worker agrees with oracle)"
    if x == "survived" and c == "killed" and r.get("a_ver4") == "killed" and not naive:
        return "covering-set gap (killed only by full suite)"
    return "unexplained"


def summarize(ctx, rows, dis, aud, nai, orc, v4):
    null_fail = set()
    if ctx.has("ver4null.json"):
        for r in ctx.load("ver4null.json"):
            null_fail |= set(r.get("failures") or [])
    n = len(rows)
    rt = [r for r in rows if r["region"] == "runtime"]
    it = [r for r in rows if r["region"] == "import-time"]

    def rate(rs, k):
        bad = [r for r in rs if r[k] != r["c"]]
        return len(bad), len(rs)

    esc = Counter(aud[r["id"]].get("escalation") for r in rt if aud[r["id"]].get("escalation"))
    s = {
        "n": n, "runtime": len(rt), "import_time": len(it),
        "a_vs_c_runtime": rate(rt, "a"), "b_vs_c_runtime": rate(rt, "b"), "a_ver4_vs_c_runtime": rate(rt, "a_ver4"),
        "a_vs_c_import": rate(it, "a"), "b_vs_c_import": rate(it, "b"),
        "escalations": dict(esc), "escalated": sum(esc.values()),
        "labels_a": dict(Counter(r["label_a"] for r in dis if r.get("label_a"))),
        "labels_b": dict(Counter(r["label_b"] for r in dis if r.get("label_b"))),
        "verdicts_a": dict(Counter(r["a"] for r in rows)),
        "verdicts_c": dict(Counter(r["c"] for r in rows)),
        "ver4_converted": {mid: v["verdict"] for mid, v in v4.items() if v["verdict"] != "survived"},
        "ver4_converted_order_artefact": sorted(mid for mid, v in v4.items() if v["verdict"] != "survived"
                                                and set(v.get("failures") or []) & null_fail),
        "null_fastest_first_failures": sorted(null_fail),
        "ver4_checked": len(v4),
    }
    ctx.save("summary.json", s)
    print(json.dumps(s, indent=1))
    for r in dis:
        print(f"  {r['id']} {r['region']:11} a={r['a']:14} a'={r['a_ver4']:14} b={r['b']:14} c={r['c']:14} "
              f"| a:{r.get('label_a')} | b:{r.get('label_b')}")


# --------------------------------------------------------------------------------- timing
def phase_timing(ctx, reps=3):
    b, tests, order, covering, dur, good = covering_map(ctx)
    res = {"plain_harness": [], "instrumented_inactive": [], "coverage": [], "pytest_cli": []}
    for _ in range(reps):
        for mode in ("plain_harness", "instrumented_inactive"):
            w = Worker(ctx, no_instrument=(mode == "plain_harness"))
            r = w.request({"op": "run", "mutant": "", "tests": good, "stop_first": False}, 3600)
            w.close()
            res[mode].append({"startup": w.startup, "suite": r["elapsed"], "failed": len(r["failures"])})
        w = Worker(ctx, record_imports=True)
        t0 = time.perf_counter()
        w.request({"op": "coverage"}, 3600)
        res["coverage"].append({"startup": w.startup, "suite": time.perf_counter() - t0})
        w.close()
        # the project's own suite run the normal way (one pytest session, normal fixture scoping)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST", "DATEUTIL_"))}
        t0 = time.perf_counter()
        subprocess.run([str(ctx.py), "-B", "-P", "-s", "-c",
                        f"import sys; sys.path.insert(0, {ctx.p['src']!r}); import pytest; "
                        f"sys.exit(pytest.main(sys.argv[1:]))", "-q", "-p", "no:cacheprovider"] + ctx.p["args"],
                       cwd=ctx.root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        res["pytest_cli"].append({"total": time.perf_counter() - t0})
    ctx.save("timing.json", res)
    for k, v in res.items():
        print(f"[{ctx.name}] timing {k}: {v}")


PHASES = ["map", "baseline", "sample", "audited", "ver4", "ver4null", "ver4retry", "naive", "oracle", "analyze", "resummarize", "timing"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--phase", default="all")
    args = ap.parse_args()
    ctx = Ctx(args.project, args.scratch)
    phases = PHASES if args.phase == "all" else args.phase.split(",")
    before = tree_hash(ctx.root)
    if ctx.has("baseline.json"):
        ctx.base_collect_errors = len(ctx.load("baseline.json")["ready"]["collect_errors"])
    for ph in phases:
        t0 = time.perf_counter()
        print(f"===== [{ctx.name}] phase {ph}", flush=True)
        globals()[f"phase_{ph}"](ctx)
        if ph == "baseline":
            ctx.base_collect_errors = len(ctx.load("baseline.json")["ready"]["collect_errors"])
        print(f"===== [{ctx.name}] phase {ph} done in {time.perf_counter() - t0:.0f}s", flush=True)
    after = tree_hash(ctx.root)
    print(f"[{ctx.name}] tree hash before {before} after {after} -> {'UNCHANGED' if before == after else 'CHANGED!'}")
    hist = ctx.out / "treehash.log"
    with open(hist, "a") as f:
        f.write(f"{time.strftime('%H:%M:%S')} {','.join(phases)} {before} {after}\n")
    return 0 if before == after else 1


if __name__ == "__main__":
    sys.exit(main())
