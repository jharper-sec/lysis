"""PROTOTYPE (throwaway) - lysis re-import spike supervisor.

Question: v0.13 adds an optional RE-IMPORT WORKER for import-time mutants (EXE-1): one interpreter runs a whole
pytest session per mutant, then purges the project and every non-environment module the session imported,
restores interpreter state and rebinds rebound attributes of kept modules. Its kills are confirmed by a no-mutant
session IN THE SAME WORKER (VER-3) and it runs periodic no-mutant canaries (VER-10). The windows-floor spike
validated it on four libraries. Does it hold on suites with framework-global set-up (Django), servers, threads,
process pools and child interpreters, over hundreds of sessions - and do VER-3-in-worker and the canaries catch
what leaks?

Variants (every mutant run: its PERF-7 (S2) selection, suite order, no stop at the first failure):
  Fc     fresh interpreter + lysis-owned bytecode cache (v0.13's fresh path; equal to F on 209/209 last spike).
         The REFERENCE.
  R13    re-import worker, v0.13 purge rule (environment modules kept)
  Rall   re-import worker, every module not loaded at worker boot is purged, environment modules included
  R13c   R13, then the function caches of kept modules are cleared after each session
  Rsite  R13c, and pure-Python third-party packages a session imported are purged too (packages with a loaded
         compiled extension, the stdlib and pytest core are kept)

Phases (comma-separated): warm null rnull map reach sample select agree retime long timing analyze
  <venv python> -B run_reimport.py --project drf --phase warm,null,rnull
"""
import argparse
import ast
import gzip
import hashlib
import json
import os
import queue
import random
import shutil
import statistics as st
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lysis_spike.mutate import list_mutants, Applier  # noqa: E402
from lysis_spike import importsel  # noqa: E402

T = Path("C:/Users/jonny/AppData/Local/Temp/claude/s")
SS = T / "684692927917/scratchpad"      # stateful-suites spike: drf, starlette, flask-sqlalchemy
SF = T / "844112927846/scratchpad"      # session-fixtures spike: dot, connexion, guardian
SP = T / "851856386684/scratchpad"      # subprocess spike: werkzeug (dev_server deps), cloudpickle, pebble
SCRATCH = T / "318599028623/scratchpad"  # this spike: pyc caches, tmp
WORKER = HERE / "lysis_spike" / "worker.py"
FRESH = HERE / "lysis_spike" / "fresh.py"

PROJECTS = {
    "drf": dict(seed=20261251, root=SS / "clones/drf", venv=SS / "venv-drf", src=".", targets=["rest_framework"],
                excludes=[], pkg="rest_framework", paths=["tests"], opts=[]),
    "dot": dict(seed=20261252, root=SF / "clones/dot", venv=SF / "venv-dot", src=".", targets=["oauth2_provider"],
                excludes=[], pkg="oauth2_provider", paths=["tests"],
                opts=["-o", "addopts=--ignore=tests/e2e", "--ds=tests.settings",
                      "--deselect=tests/test_device.py::TestDeviceFlow::"
                      "test_token_view_returns_error_if_device_in_invalid_state"]),
    "conn": dict(seed=20261253, root=SF / "clones/connexion", venv=SF / "venv-conn", src=".", targets=["connexion"],
                 excludes=[], pkg="connexion", paths=["tests"],
                 opts=["--deselect=tests/test_api.py::test_remote_api",
                       "--deselect=tests/test_api.py::test_relative_refs[openapi.yaml]",
                       "--deselect=tests/test_api.py::test_relative_refs[swagger.yaml]",
                       "--deselect=tests/test_references.py::test_resolve_invalid_reference"]),
    "werkzeug": dict(seed=20261254, root=SP / "clones/werkzeug", venv=SP / "venv-werkzeug", src="src",
                     targets=["werkzeug"], excludes=[], pkg="src/werkzeug", paths=["tests"], opts=[]),
    "cloudpickle": dict(seed=20261255, root=SP / "clones/cloudpickle", venv=SP / "venv-cloudpickle", src=".",
                        targets=["cloudpickle"], excludes=[], pkg="cloudpickle", paths=["tests"], opts=[]),
    "pebble": dict(seed=20261256, root=SP / "clones/pebble", venv=SP / "venv-pebble", src=".", targets=["pebble"],
                   excludes=[], pkg="pebble", paths=["test"],
                   opts=["--deselect=test/test_process_pool_spawn.py::TestProcessPool::"
                         "test_process_pool_broken_initializer"]),
    "star": dict(seed=20261257, root=SS / "clones/starlette", venv=SS / "venv-star", src=".", targets=["starlette"],
                 excludes=[], pkg="starlette", paths=["tests"],
                 opts=["--deselect=tests/test_config.py::test_missing_env_file_raises",
                       "--deselect=tests/test_staticfiles.py::test_staticfiles_with_invalid_dir_permissions_returns_401[asyncio]",
                       "--deselect=tests/test_staticfiles.py::test_staticfiles_with_invalid_dir_permissions_returns_401[trio]"]),
}
RMODES = {"R13": "v13", "Rall": "all", "R13c": "v13c", "Rsite": "site"}
DETECTED = {"killed", "killed (collection)", "unviable", "timeout", "crashed"}


def tfile(nid):
    return nid.split("::")[0]


def _match(name, prefixes):
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def norm(p):
    return os.path.normcase(os.path.abspath(p))


class Ctx:
    def __init__(self, name, pool):
        self.name = name
        self.p = PROJECTS[name]
        self.proj = Path(self.p["root"]).as_posix()
        self.py = str(Path(self.p["venv"]) / "Scripts" / "python.exe")
        self.res = HERE / "results" / name
        self.res.mkdir(parents=True, exist_ok=True)
        self.tmp = SCRATCH / "tmp" / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.pyc = SCRATCH / "pyc" / name
        self.pool = pool
        self.n = 0
        self.lock = threading.Lock()

    def load(self, f):
        if (self.res / f).exists():
            return json.load(open(self.res / f, encoding="utf-8"))
        return json.load(gzip.open(self.res / (f + ".gz"), "rt", encoding="utf-8"))

    def has(self, f):
        return (self.res / f).exists() or (self.res / (f + ".gz")).exists()

    def save(self, f, obj):
        with self.lock:
            with open(self.res / f, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, indent=1, sort_keys=True)

    def env(self, tmpdir):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("PYTHON") and k not in ("DJANGO_SETTINGS_MODULE", "VIRTUAL_ENV")}
        e.update(PYTHONHASHSEED="0", TEMP=tmpdir, TMP=tmpdir, PYTHONIOENCODING="utf-8")
        return e

    def interp(self):
        return [self.py, "-X", f"pycache_prefix={self.pyc}", "-P"]

    def spec(self, d, collect, order, stop_first, mutant, reach=False):
        out = d / "out.json"
        s = {"project": self.proj, "src": self.p["src"], "targets": self.p["targets"], "collect": collect,
             "order": order, "stop_first": stop_first, "mutant": mutant, "out": str(out), "reach": reach}
        sp = d / "spec.json"
        sp.write_text(json.dumps(s), encoding="utf-8")
        return sp, out

    def newdir(self, tag):
        with self.lock:
            self.n += 1
            n = self.n
        h = hashlib.sha1(f"{tag}|{time.time_ns()}|{n}".encode()).hexdigest()[:10]
        d = self.tmp / h
        d.mkdir(parents=True, exist_ok=True)
        return d

    def run_once(self, tag, collect, order=None, stop_first=False, mutant=None, budget=600, script=WORKER,
                 reach=False):
        """Fc: one fresh interpreter (bytecode cache on)."""
        d = self.newdir(tag)
        sp, out = self.spec(d, collect, order, stop_first, mutant, reach)
        t0 = time.perf_counter()
        log = open(d / "log.txt", "w", encoding="utf-8", errors="replace")
        args = [str(script), "once", str(sp)] if script == WORKER else [str(script), str(sp)]
        pr = subprocess.Popen(self.interp() + args, cwd=self.proj, env=self.env(str(d)), stdout=log,
                              stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        status = "ok"
        try:
            rc = pr.wait(timeout=budget)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pr.pid)], capture_output=True)
            pr.wait()
            rc, status = None, "timeout"
        wall = time.perf_counter() - t0
        log.close()
        r = {}
        if status == "ok":
            try:
                r = json.load(open(out, encoding="utf-8"))
            except Exception:  # noqa: BLE001
                status = "crashed"
        if status != "ok" or "collected" not in r:
            r["log_tail"] = (d / "log.txt").read_text(encoding="utf-8", errors="replace")[-2500:]
        r.update(status=status, rc=rc, wall=wall, tag=tag, variant="Fc")
        if "marks" in r:
            r["startup"] = wall - r["elapsed"]
            r["ready_wall"] = r["startup"] + r["marks"]["ready"][0] if "ready" in r["marks"] else None
        shutil.rmtree(d, ignore_errors=True)
        return r


class RWorker:
    """A long-lived serve-mode worker (re-import path)."""

    def __init__(self, ctx, idx, variant):
        self.ctx, self.idx, self.variant = ctx, idx, variant
        self.restarts = -1
        self.start()

    def start(self):
        self.dir = self.ctx.newdir(f"{self.variant}{self.idx}")
        self.log = self.dir / "serve.log"
        t0 = time.perf_counter()
        self.pr = subprocess.Popen(self.ctx.interp() + [str(WORKER), "serve", str(self.log), RMODES[self.variant]],
                                   cwd=self.ctx.proj, env=self.ctx.env(str(self.dir)), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                   bufsize=1)
        self.q = queue.Queue()
        threading.Thread(target=self._reader, args=(self.pr, self.q), daemon=True).start()
        line = self.q.get(timeout=300)
        self.boot = {"wall": time.perf_counter() - t0, "line": line}
        self.served = 0
        self.restarts += 1
        self.log_pos = 0

    @staticmethod
    def _reader(pr, q):
        for line in pr.stdout:
            q.put(line.strip())
        q.put(None)

    def kill(self):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pr.pid)], capture_output=True)
        self.pr.wait()

    def close(self):
        try:
            self.pr.stdin.write("exit\n")
            self.pr.stdin.flush()
            self.pr.wait(timeout=30)
        except Exception:  # noqa: BLE001
            self.kill()
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pr.pid)], capture_output=True)

    def recycle(self):
        self.kill()
        self.start()

    def _log_since(self):
        if not self.log.exists():
            return ""
        txt = self.log.read_text(encoding="utf-8", errors="replace")
        new = txt[self.log_pos:]
        self.log_pos = len(txt)
        return new

    def run(self, tag, collect, order=None, stop_first=False, mutant=None, budget=600):
        d = self.ctx.newdir(tag)
        sp, out = self.ctx.spec(d, collect, order, stop_first, mutant)
        t0 = time.perf_counter()
        self.pr.stdin.write(str(sp) + "\n")
        self.pr.stdin.flush()
        status = "ok"
        try:
            line = self.q.get(timeout=budget)
            if line != "done":
                status = "crashed"
        except queue.Empty:
            status = "timeout"
        wall = time.perf_counter() - t0
        r = {}
        if status == "ok":
            try:
                r = json.load(open(out, encoding="utf-8"))
            except Exception:  # noqa: BLE001
                status = "crashed"
        logtxt = self._log_since()
        if status != "ok" or "collected" not in r:
            r["log_tail"] = logtxt[-2500:]
        r.update(status=status, wall=wall, tag=tag, variant=self.variant, worker=self.idx, restarts=self.restarts,
                 served_before=self.served)
        if status != "ok":
            self.recycle()        # a timed-out or crashed worker is replaced; the result escalates (VER-10)
        else:
            self.served += 1
        if "marks" in r:
            r["startup"] = 0.0
            r["ready_wall"] = r["marks"]["ready"][0] if "ready" in r["marks"] else None
        shutil.rmtree(d, ignore_errors=True)
        return r


def treehash(ctx):
    h = hashlib.sha256()
    root = Path(ctx.proj)
    n = 0
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).parts
        if ".git" in rel or not p.is_file():
            continue
        h.update(p.relative_to(root).as_posix().encode())
        h.update(p.read_bytes())
        n += 1
    return f"{h.hexdigest()[:16]} ({n} files)"


def log_tree(ctx, phase):
    with open(ctx.res / "treehash.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {phase}: {treehash(ctx)}\n")


def full_collect(ctx):
    return ctx.p["paths"] + ctx.p["opts"]


def files_collect(ctx, files):
    return sorted(files) + ctx.p["opts"]


def outcomes(r):
    return {x["nid"]: x["ok"] for x in r.get("results", [])}


def null_ref(ctx):
    return ctx.load("null.json")["null1"]


def flaky(ctx):
    return set(ctx.load("null.json")["flaky"])


def budget_for(ctx, mult=1):
    w = null_ref(ctx)["wall"]
    return mult * max(3 * w, w + 120)


def verdict(r, null, files=None):
    """VER-1, against the no-mutant suite-order reference restricted to the files the run collected."""
    if r["status"] == "timeout":
        return "timeout", ""
    if r["status"] != "ok" or r.get("session_error"):
        return "crashed", (r.get("session_error") or r.get("log_tail", ""))[-200:]
    if "collected" not in r:
        return "tool error", r.get("log_tail", "")[-300:]
    if r.get("collect_errors"):
        return "unviable", r["collect_errors"][0][:200]
    fails = [x for x in r["results"] if not x["ok"]]
    files = files if files is not None else {tfile(n) for n in r["collected"]}
    ref = [n for n in null["collected"] if tfile(n) in files]
    if sorted(r["collected"]) != sorted(ref):
        return "killed (collection)", ""
    if fails:
        return "killed", f"{fails[0]['nid']}: {fails[0].get('msg')}"
    if not r.get("probe_hits"):
        return "not activated", ""
    return "survived", ""


def diff_vs(r, ref, skip=()):
    o, ro = outcomes(r), outcomes(ref)
    return sorted(n for n in set(o) | set(ro) if o.get(n) != ro.get(n) and n not in skip)


STATE_KEYS = ("caches_cleared", "purged_alive_n", "rebound_n", "rebound", "grown_n", "grown", "kept_new_n", "kept_new", "purged", "purge_s", "mem",
              "thread_names", "children", "env_changed", "cwd_changed", "meta_changed", "added_attrs_n",
              "root_handlers")


def state_of(r):
    return {k: r.get(k) for k in STATE_KEYS if k in r}


# ---------------------------------------------------------------------------------------------- warm
def phase_warm(ctx):
    """Fill the bytecode cache: one collection of the whole suite (no test run)."""
    log_tree(ctx, "before warm")
    out = {}
    for tag in ("cold", "warm"):
        r = ctx.run_once("warm-" + tag, full_collect(ctx), order=[], budget=1800)
        out[tag] = {k: r.get(k) for k in ("wall", "startup", "ready_wall", "status", "log_tail")}
        print(f"  Fc collect {tag}: {r['status']} wall {r['wall']:.2f}s ready {r.get('ready_wall') or 0:.2f}s "
              f"collected {len(r.get('collected', []))} errors {len(r.get('collect_errors', []))} "
              f"{(r.get('collect_errors') or [''])[0][:200]} {r.get('log_tail', '')[-300:] if 'collected' not in r else ''}")
    out["pyc_in_project"] = sum(1 for _ in Path(ctx.proj).rglob("*.pyc"))
    ctx.save("warm.json", out)
    log_tree(ctx, "after warm")


# ---------------------------------------------------------------------------------------------- null
def phase_null(ctx):
    """Two whole-suite no-mutant Fc runs: the reference, flakiness, collection stability."""
    log_tree(ctx, "before null")
    with ThreadPoolExecutor(2) as ex:
        n1, n2 = ex.map(lambda t: ctx.run_once(t, full_collect(ctx), budget=3600), ["null1", "null2"])
    for n in (n1, n2):
        fails = [r["nid"] for r in n.get("results", []) if not r["ok"]]
        print(f"  {n['tag']}: {n['status']} wall {n['wall']:.1f}s ready {n.get('ready_wall') or 0:.1f}s "
              f"tests {len(n.get('results', []))} failed {len(fails)} {fails[:4]} "
              f"collect_errors {len(n.get('collect_errors', []))}")
    fl = diff_vs(n1, n2)
    ctx.save("null.json", {"null1": n1, "null2": n2, "flaky": fl, "collected_same": n1.get("collected") == n2.get("collected")})
    print(f"  flaky (null1 vs null2): {len(fl)} {fl[:5]}")
    log_tree(ctx, "after null")


def phase_nullx(ctx, k):
    """VER-7 under load: k more whole-suite no-mutant Fc runs, all at once. A test whose outcome is not the same in
    every FRESH no-mutant run is flaky (re-import sessions never feed this set, so a leak cannot hide in it)."""
    with ThreadPoolExecutor(k) as ex:
        runs = list(ex.map(lambda i: ctx.run_once(f"nullx{i}", full_collect(ctx), budget=3600), range(k)))
    nf = ctx.load("null.json")
    allruns = [nf["null1"], nf["null2"]] + runs
    names = set().union(*(outcomes(r) for r in allruns))
    fl = sorted(n for n in names if len({outcomes(r).get(n) for r in allruns}) > 1)
    for r in runs:
        print(f"  nullx: {r['status']} wall {r['wall']:.1f}s failed "
              f"{[x['nid'].split('::', 1)[1] for x in r.get('results', []) if not x['ok']]}")
    nf["flaky"] = fl
    nf["nullx_fails"] = [[x["nid"] for x in r.get("results", []) if not x["ok"]] for r in runs]
    ctx.save("null.json", nf)
    print(f"  flaky across {len(allruns)} fresh null runs: {len(fl)} {fl}")


# --------------------------------------------------------------------------------------------- rnull
def phase_rnull(ctx, variants, k=4):
    """Eligibility: k consecutive whole-suite no-mutant sessions in one re-import worker per variant. Does a second
    (third, ...) session in the same interpreter behave like a fresh one?"""
    log_tree(ctx, "before rnull")
    ref = null_ref(ctx)
    fl = flaky(ctx)
    b = budget_for(ctx)
    res = {}

    def one(v):
        w = RWorker(ctx, 0, v)
        rows = []
        for i in range(k):
            r = w.run(f"rnull-{v}-{i}", full_collect(ctx), budget=b)
            d = diff_vs(r, ref, fl)
            vd = verdict(r, ref)
            row = {"i": i, "status": r["status"], "wall": r["wall"], "ready": r.get("ready_wall"),
                   "tests": len(r.get("results", [])), "diff": d[:40], "diff_n": len(d),
                   "collected_same": r.get("collected") == ref.get("collected"), "verdict": vd[0],
                   "fails": [(x["nid"], x.get("msg")) for x in r.get("results", []) if not x["ok"]][:15],
                   "log_tail": r.get("log_tail", "")[-1500:], "restarts": r["restarts"], **state_of(r)}
            rows.append(row)
            print(f"  {v} session {i}: {r['status']} wall {r['wall']:.1f}s ready {r.get('ready_wall') or 0:.2f}s "
                  f"tests {row['tests']} diff-vs-null {len(d)} {d[:3]} collected-same {row['collected_same']} "
                  f"rebound {r.get('rebound_n')} kept_new {r.get('kept_new_n')} threads {r.get('thread_names')} "
                  f"children {r.get('children')} mem {r.get('mem')}", flush=True)
            if row["log_tail"] and not row["tests"]:
                print("    log:", row["log_tail"][-600:].replace("\n", "\n    "))
        w.close()
        return v, rows

    with ThreadPoolExecutor(len(variants)) as ex:
        for v, rows in ex.map(one, variants):
            res[v] = rows
    prev = ctx.load("rnull.json") if ctx.has("rnull.json") else {}
    prev.update(res)
    ctx.save("rnull.json", prev)
    log_tree(ctx, "after rnull")


# ---------------------------------------------------------------------------------------------- map
def module_files(ctx):
    root = Path(ctx.proj) / ctx.p["pkg"]
    src = Path(ctx.proj) / ctx.p["src"]
    out = {}
    for f in sorted(root.rglob("*.py")):
        rel = f.relative_to(src).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mod = ".".join(parts)
        if _match(mod, ctx.p["excludes"]):
            continue
        out[mod] = f
    return out


def phase_map(ctx):
    allm = []
    for mod, f in module_files(ctx).items():
        src = f.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src)
            ms = list_mutants(src, mod)
        except Exception as e:  # noqa: BLE001
            print("skip", mod, e)
            continue
        for m in ms:
            if m.region != "import-time":
                continue
            d = m.as_dict()
            d["file"] = str(f)
            ap = Applier(mod, m.id)
            ap.visit(ast.parse(src))
            node = ap.found[0]
            u = importsel.mutant_unit(tree, node)
            d["col"] = node.col_offset
            d["unit"] = u.as_dict() if u else None
            d["kind"] = u.kind if u else "unknown"
            allm.append(d)
    ctx.save("mutants.json", allm)
    print(f"{ctx.name}: {len(allm)} import-time mutants; by unit kind {dict(Counter(m['kind'] for m in allm))}")


# --------------------------------------------------------------------------------------------- reach
def phase_reach(ctx):
    r = ctx.run_once("reach", full_collect(ctx), reach=True, budget=7200, script=FRESH)
    fails = [x["nid"] for x in r.get("results", []) if not x["ok"]]
    if "reach" not in r:
        print("reach failed:", r.get("log_tail", "")[-800:])
        return
    print(f"  reach: {r['status']} wall {r['wall']:.1f}s tests {len(r.get('results', []))} failed {len(fails)} "
          f"codes {len(r['reach']['codes'])} contexts {len(r['reach']['ctx'])}")
    r["failed"] = fails
    ctx.save("reach.json", r)


# -------------------------------------------------------------------------------------------- sample
def phase_sample(ctx, n):
    ms = ctx.load("mutants.json")
    imported = set(ctx.load("reach.json")["reach"]["modules"])
    reached = [m for m in ms if m["module"] in imported]
    by = defaultdict(list)
    for m in reached:
        by[m["kind"]].append(m)
    rnd = random.Random(ctx.p["seed"])
    total = len(reached)
    pick = []
    for k, lst in sorted(by.items()):
        want = max(min(4, len(lst)), round(n * len(lst) / total)) if total else 0
        pick += rnd.sample(lst, min(want, len(lst)))
    pick.sort(key=lambda m: (m["module"], m["line"], m["id"]))
    ctx.save("sample.json", [m["id"] for m in pick])
    print(f"  sample: {len(pick)} of {total} reached import-time ({len(ms)} total); "
          f"by kind {dict(Counter(m['kind'] for m in pick))}")


def mutants_by_id(ctx):
    return {m["id"]: m for m in ctx.load("mutants.json")}


# -------------------------------------------------------------------------------------------- select
def _units_of(path, cache):
    if path not in cache:
        try:
            cache[path] = importsel.module_units(ast.parse(Path(path).read_text(encoding="utf-8")).body)
        except Exception:  # noqa: BLE001
            cache[path] = []
    return cache[path]


def phase_select(ctx):
    """PERF-7 binding-reach selection (the import-time spike's S2), unchanged."""
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    reachf = ctx.load("reach.json")
    reach = reachf["reach"]
    tests = reachf["collected"]
    files_tests = defaultdict(list)
    for n in tests:
        files_tests[tfile(n)].append(n)
    proj = norm(ctx.proj)
    codes = reach["codes"]
    in_proj = [norm(c["file"]).startswith(proj) for c in codes]
    is_fn = [c["kind"] == "function" for c in codes]
    names = [set(c["names"]) for c in codes]
    cfile = [norm(c["file"]) for c in codes]
    ctxs = {k: set(v) for k, v in reach["ctx"].items()}
    closure_of = reach["fixture_closure"]
    cache = {}
    pkg_units = [(str(f), u) for mod, f in module_files(ctx).items() for u in _units_of(f, cache)]
    tfiles = sorted(files_tests)
    conftests = sorted(str(p.relative_to(ctx.proj).as_posix()) for p in Path(ctx.proj).rglob("conftest.py")
                       if ".git" not in p.parts)
    test_units = [(f, u) for f in tfiles + conftests for u in _units_of(Path(ctx.proj) / f, cache)]
    out = {}
    for mid in ids:
        m = mb[mid]
        u = m["unit"]
        b0 = set(u["binds"])
        bstar, readers, rounds = importsel.closure(b0, pkg_units + test_units)
        mfile = norm(m["file"])
        mstar = importsel.match_names(bstar)
        match = set()
        for i, c in enumerate(codes):
            if not is_fn[i]:
                continue
            if cfile[i] == mfile and u["lo"] <= c["line"] <= u["hi"]:
                match.add(i)
            elif in_proj[i] and names[i] & mstar:
                match.add(i)
        sel = set()
        pre_hit = bool(ctxs.get("pre", set()) & match)
        for k, s in ctxs.items():
            if k.startswith("collect:") and s & match:
                sel |= set(files_tests.get(k[len("collect:"):], []))
        for f in readers:
            rf = Path(f).as_posix()
            if rf in files_tests:
                sel |= set(files_tests[rf])
            elif rf.endswith("conftest.py"):
                d = rf[:-len("conftest.py")]
                for tf in tfiles:
                    if tf.startswith(d):
                        sel |= set(files_tests[tf])
        fix_hit = {k[len("fix:"):] for k, s in ctxs.items() if k.startswith("fix:") and s & match}
        for n in tests:
            if ctxs.get("test:" + n, set()) & match:
                sel.add(n)
            elif fix_hit and fix_hit & set(closure_of.get(n, [])):
                sel.add(n)
        s2 = set(tests) if pre_hit else sel
        out[mid] = {"pre_fallback": pre_hit, "s2": sorted(s2), "s2_nofallback": len(sel), "bstar_size": len(bstar)}
        print(f"  {mid} {m['kind']:13} {m['module']}:{m['line']} S2={len(s2)}"
              f"{' (pre fallback; ' + str(len(sel)) + ' without)' if pre_hit else ''}")
    ctx.save("select.json", out)
    s = [len(v["s2"]) for v in out.values()]
    print(f"  mean S2 {st.mean(s):.0f} of {len(tests)} tests ({100 * st.mean(s) / len(tests):.0f}%); "
          f"whole-suite fallbacks {sum(v['pre_fallback'] for v in out.values())}/{len(out)}")


def jobs_for(ctx):
    ids = ctx.load("sample.json")
    mb = mutants_by_id(ctx)
    sel = ctx.load("select.json")
    null = null_ref(ctx)
    pos = {n: i for i, n in enumerate(null["collected"])}
    return [(mid, mb[mid]["module"], sorted((n for n in sel[mid]["s2"] if n in pos), key=lambda n: pos[n]))
            for mid in ids]


# -------------------------------------------------------------------------------------------- agree
def phase_agree(ctx, variants, resume=False, canary_every=5):
    """Every sampled mutant on its S2 selection, suite order, every test run.
    Fc: one fresh interpreter per mutant (reference).
    R*: `pool` re-import workers, each serving a seeded-shuffled share. As v0.13 specifies:
      - every kill is confirmed by a no-mutant session IN THE SAME WORKER, of the prefix up to and including the
        killing test, same order and files (VER-3); for comparison the same prefix is also run in a FRESH
        interpreter (what VER-3 says for the fresh path);
      - a whole-suite no-mutant canary runs after every `canary_every` mutants and at the end (VER-10); a canary
        that differs from the reference recycles the worker (its kills since the last clean canary escalate:
        decided in analyze from the Fc result).
    """
    log_tree(ctx, "before agree " + ",".join(variants))
    jobs = jobs_for(ctx)
    b = budget_for(ctx)
    ref = null_ref(ctx)
    fl = flaky(ctx)
    prev = ctx.load("agree.json") if resume and ctx.has("agree.json") else {}
    canf = ctx.load("canary.json") if resume and ctx.has("canary.json") else {}
    save_lock = threading.Lock()

    def record(key, r):
        with save_lock:
            prev[key] = r
            ctx.save("agree.json", prev)

    def summary(v, mid, r):
        print(f"  {v} {mid} {r['status']} {r['wall']:.1f}s ready {r.get('ready_wall') or 0:.2f}s "
              f"ran {len(r.get('results', []))} failed {sum(1 for x in r.get('results', []) if not x['ok'])} "
              f"probe {r.get('probe_hits')}" + (f" served_before {r.get('served_before')}" if v != "Fc" else ""),
              flush=True)

    for v in variants:
        todo = [(mid, mod, order) for mid, mod, order in jobs if f"{mid}|{v}" not in prev]
        for mid, _, order in todo:
            if not order:
                record(f"{mid}|{v}", {"status": "no-coverage", "wall": 0.0, "variant": v})
        todo = [j for j in todo if j[2]]
        if v == "Fc":
            def one(job):
                mid, mod, order = job
                r = ctx.run_once(f"Fc:{mid}", files_collect(ctx, {tfile(n) for n in order}), order=order,
                                 mutant={"id": mid, "module": mod}, budget=b)
                summary(v, mid, r)
                record(f"{mid}|Fc", r)
            with ThreadPoolExecutor(ctx.pool) as ex:
                list(ex.map(one, todo))
            continue
        rnd = random.Random(ctx.p["seed"])
        rnd.shuffle(todo)
        shares = [todo[i::ctx.pool] for i in range(ctx.pool)]
        canaries = canf.setdefault(v, {})

        def serve(i, v=v, shares=shares, canaries=canaries):
            w = RWorker(ctx, i, v)
            warm = w.run(f"{v}{i}-warmup", full_collect(ctx), order=[], budget=b)
            since = []
            clist = canaries.setdefault(str(i), [])

            def canary(final=False):
                c = w.run(f"{v}{i}-canary", full_collect(ctx), budget=b)
                d = diff_vs(c, ref, fl)
                ok = c["status"] == "ok" and not d and c.get("collected") == ref.get("collected")
                clist.append({"after": since[:], "ok": ok, "diff": d[:20], "diff_n": len(d), "status": c["status"],
                              "wall": c["wall"], "served": w.served, "restarts": w.restarts, "final": final,
                              "fails": [(x["nid"], x.get("msg")) for x in c.get("results", []) if not x["ok"]][:10],
                              **state_of(c)})
                print(f"  {v}{i} canary after {len(since)} mutants: {'clean' if ok else 'DIFFERS'} {d[:3]} "
                      f"wall {c['wall']:.1f}s mem {c.get('mem')} threads {len(c.get('thread_names') or [])} "
                      f"children {len(c.get('children') or [])}", flush=True)
                since.clear()
                if not ok:
                    w.recycle()
                    w.run(f"{v}{i}-warmup", full_collect(ctx), order=[], budget=b)

            for mid, mod, order in shares[i]:
                files = {tfile(n) for n in order}
                r = w.run(f"{v}:{mid}", files_collect(ctx, files), order=order, mutant={"id": mid, "module": mod},
                          budget=b)
                r["boot"] = w.boot["wall"]
                r["warmup_wall"] = warm["wall"]
                vd, _ = verdict(r, ref, files)
                if vd == "killed":
                    ran = [x["nid"] for x in r["results"]]
                    killer = next(x["nid"] for x in r["results"] if not x["ok"])
                    prefix = ran[:ran.index(killer) + 1]
                    cw = w.run(f"{v}{i}-confirm", files_collect(ctx, files), order=prefix, budget=b)
                    r["confirm_worker"] = {"killer": killer, "len": len(prefix), "status": cw["status"],
                                           "wall": cw["wall"],
                                           "killer_failed": not outcomes(cw).get(killer, False),
                                           "failed": [x["nid"] for x in cw.get("results", []) if not x["ok"]][:10]}
                    cf = ctx.run_once(f"Fc-confirm:{mid}", files_collect(ctx, files), order=prefix, budget=b)
                    r["confirm_fresh"] = {"status": cf["status"], "wall": cf["wall"],
                                          "killer_failed": not outcomes(cf).get(killer, False)}
                summary(v, mid, r)
                record(f"{mid}|{v}", r)
                since.append(mid)
                if len(since) >= canary_every:
                    canary()
            canary(final=True)
            w.close()

        with ThreadPoolExecutor(ctx.pool) as ex:
            list(ex.map(serve, range(ctx.pool)))
        ctx.save("canary.json", canf)
    log_tree(ctx, "after agree " + ",".join(variants))


def phase_retime(ctx):
    """VER-8: every timed-out agree run is re-run alone, same variant, twice the budget (R: in a new worker)."""
    agree = ctx.load("agree.json")
    jobs = {mid: (mod, order) for mid, mod, order in jobs_for(ctx)}
    todo = [k for k, r in agree.items() if r["status"] == "timeout"]
    for k in todo:
        mid, v = k.split("|")
        mod, order = jobs[mid]
        args = (f"retime-{v}:{mid}", files_collect(ctx, {tfile(n) for n in order}))
        kw = dict(order=order, mutant={"id": mid, "module": mod}, budget=budget_for(ctx, 2))
        if v == "Fc":
            r = ctx.run_once(*args, **kw)
        else:
            w = RWorker(ctx, 99, v)
            w.run("retime-warmup", full_collect(ctx), order=[], budget=budget_for(ctx))
            r = w.run(*args, **kw)
            w.close()
        r["first"] = {"status": agree[k]["status"], "wall": agree[k]["wall"]}
        agree[k] = r
        print(f"  retime {k}: {r['status']} {r['wall']:.1f}s", flush=True)
        ctx.save("agree.json", agree)
    print(f"retimed {len(todo)}")


# --------------------------------------------------------------------------------------------- long
def phase_long(ctx, variant, sessions, canary_every):
    """Hundreds of sessions in ONE worker: the sample's mutants served cyclically (seeded shuffle each cycle),
    a whole-suite canary every `canary_every` sessions. Memory, purge cost, rebinds and container growth per
    session; every session's outcome vector is compared with that mutant's Fc result."""
    log_tree(ctx, f"before long {variant}")
    jobs = [j for j in jobs_for(ctx) if j[2]]
    agree = ctx.load("agree.json")
    ref = null_ref(ctx)
    fl = flaky(ctx)
    b = budget_for(ctx)
    rnd = random.Random(ctx.p["seed"] + 7)
    w = RWorker(ctx, 0, variant)
    w.run("long-warmup", full_collect(ctx), order=[], budget=b)
    rows, cans = [], []
    t0 = time.perf_counter()
    k = 0
    while k < sessions:
        cyc = jobs[:]
        rnd.shuffle(cyc)
        for mid, mod, order in cyc:
            if k >= sessions:
                break
            r = w.run(f"long:{mid}", files_collect(ctx, {tfile(n) for n in order}), order=order,
                      mutant={"id": mid, "module": mod}, budget=b)
            fc = agree.get(f"{mid}|Fc", {})
            d = sorted(n for n in set(outcomes(r)) | set(outcomes(fc))
                       if outcomes(r).get(n) != outcomes(fc).get(n) and n not in fl)
            rows.append({"k": k, "mid": mid, "status": r["status"], "wall": round(r["wall"], 3),
                         "diff_vs_fc": d[:10], "diff_n": len(d), "restarts": w.restarts,
                         **{kk: r.get(kk) for kk in ("mem", "purge_s", "snap_s", "rebound_n", "grown_n", "kept_new_n",
                                                     "purged", "threads")},
                         "grown": (r.get("grown") or [])[:20], "children": len(r.get("children") or [])})
            k += 1
            if k % 25 == 0:
                print(f"  {variant} long {k}: mem {r.get('mem')} purge {r.get('purge_s')}s rebound {r.get('rebound_n')} "
                      f"grown {r.get('grown_n')} threads {r.get('threads')} diffs so far "
                      f"{sum(1 for x in rows if x['diff_n'])} restarts {w.restarts} "
                      f"elapsed {time.perf_counter() - t0:.0f}s", flush=True)
            if k % canary_every == 0:
                c = w.run("long-canary", full_collect(ctx), budget=b)
                dd = diff_vs(c, ref, fl)
                cans.append({"k": k, "ok": c["status"] == "ok" and not dd, "diff": dd[:10], "wall": c["wall"],
                             "mem": c.get("mem")})
                print(f"  {variant} long canary at {k}: {'clean' if not dd else 'DIFFERS'} {dd[:3]}", flush=True)
            ctx.save(f"long-{variant}.json", {"rows": rows, "canaries": cans})
    w.close()
    log_tree(ctx, f"after long {variant}")


# -------------------------------------------------------------------------------------------- timing
def phase_timing(ctx, variants, k=10, pool=2):
    """Quiet machine: a seeded subset, stop at the first failure (the real path), Fc and R interleaved. Each of
    `pool` threads owns one R worker per R variant (booted and warmed up first)."""
    jobs = [j for j in jobs_for(ctx) if j[2]]
    sub = sorted(random.Random(ctx.p["seed"] + 1).sample(jobs, min(k, len(jobs))))
    b = budget_for(ctx, 2)
    work = [(j, v) for j in sub for v in ["Fc"] + variants]
    shares = [work[i::pool] for i in range(pool)]
    out = {}

    def thread(i):
        ws = {v: RWorker(ctx, i, v) for v in variants}
        for v, w in ws.items():
            w.run(f"T{i}-warmup", full_collect(ctx), order=[], budget=b)
        for (mid, mod, order), v in shares[i]:
            args = (f"timing-{v}:{mid}", files_collect(ctx, {tfile(n) for n in order}))
            kw = dict(order=order, stop_first=True, mutant={"id": mid, "module": mod}, budget=b)
            r = ctx.run_once(*args, **kw) if v == "Fc" else ws[v].run(*args, **kw)
            r["selected"] = len(order)
            out[f"{mid}|{v}"] = r
            print(f"  timing {v:4} {mid} {r['status']} wall {r['wall']:.2f}s ready {r.get('ready_wall') or 0:.2f}s "
                  f"cpu {r.get('cpu_total') or 0:.2f}s ran {len(r.get('results', []))}", flush=True)
        for w in ws.values():
            w.close()

    with ThreadPoolExecutor(pool) as ex:
        list(ex.map(thread, range(pool)))
    ctx.save("timing.json", {"subset": [j[0] for j in sub], "pool": pool, "runs": out})


# ------------------------------------------------------------------------------------------ analyze
def vclass(r, null, files):
    """verdict() plus: a run with no collection whose mutated module was loaded but never made it into sys.modules
    failed while importing it (e.g. during django.setup() in a conftest) - VER-1 calls that unviable."""
    v, d = verdict(r, null, files)
    if v == "tool error" and r.get("mut_loaded") and r.get("mut_in_modules") is False:
        return "unviable", d
    return v, d


def phase_analyze(ctx):
    null = null_ref(ctx)
    agree = ctx.load("agree.json")
    canf = ctx.load("canary.json") if ctx.has("canary.json") else {}
    jobs = jobs_for(ctx)
    variants = sorted({k.split("|")[1] for k in agree} - {"Fc"})
    rep = {"n": len(jobs), "runnable": sum(1 for j in jobs if j[2]), "suite": len(null["collected"]),
           "null_wall": null["wall"], "flaky": sorted(flaky(ctx))}
    fcv = {}
    for mid, mod, order in jobs:
        r = agree.get(f"{mid}|Fc")
        if r is None or r["status"] == "no-coverage":
            continue
        fcv[mid] = vclass(r, null, {tfile(n) for n in order})[0]
    rep["Fc"] = dict(Counter(fcv.values()))
    rows = {mid: {"Fc": v} for mid, v in fcv.items()}
    for v in variants:
        bad_after = set()
        cl = canf.get(v, {})
        for i, lst in cl.items():
            for c in lst:
                if not c["ok"]:
                    bad_after |= set(c["after"])
        raw, final, esc = Counter(), Counter(), Counter()
        dis_raw, dis_final, out_d, coll_d, probe_d = [], [], [], [], []
        fresh_conf_false = []
        walls, conf_w, conf_f = [], [], []
        for mid, mod, order in jobs:
            if mid not in fcv:
                continue
            r = agree.get(f"{mid}|{v}")
            if r is None:
                continue
            files = {tfile(n) for n in order}
            rv = vclass(r, null, files)[0]
            raw[rv] += 1
            walls.append(r["wall"])
            fv, why = rv, None
            if rv in ("tool error", "crashed", "timeout"):
                fv, why = fcv[mid], "not clean"
            elif rv == "killed" and r.get("confirm_worker", {}).get("killer_failed", True):
                fv, why = fcv[mid], "VER-3 suspect"
            elif mid in bad_after and rv in DETECTED:
                fv, why = fcv[mid], "canary"
            if rv == "killed":
                conf_w.append(r.get("confirm_worker", {}).get("wall", 0))
                conf_f.append(r.get("confirm_fresh", {}).get("wall", 0))
                cf = r.get("confirm_fresh", {})
                if fcv[mid] not in DETECTED and cf and not cf.get("killer_failed"):
                    fresh_conf_false.append(mid)
            if why:
                esc[why] += 1
            final[fv] += 1
            if (rv in DETECTED) != (fcv[mid] in DETECTED) and rv not in ("tool error",):
                dis_raw.append(mid)
            if (fv in DETECTED) != (fcv[mid] in DETECTED):
                dis_final.append(mid)
            fr = agree.get(f"{mid}|Fc")
            if rv == fcv[mid] and fv == rv:
                if outcomes(r) != outcomes(fr):
                    out_d.append(mid)
                if sorted(r.get("collected", [])) != sorted(fr.get("collected", [])):
                    coll_d.append(mid)
                if bool(r.get("probe_hits")) != bool(fr.get("probe_hits")):
                    probe_d.append(mid)
            rows[mid][v] = rv
            rows[mid][v + "_final"] = fv
        cans = [c for lst in cl.values() for c in lst]
        rep[v] = {"raw": dict(raw), "final": dict(final), "escalated": dict(esc),
                  "raw_detection_diff": dis_raw, "final_detection_diff": dis_final,
                  "same_verdict_outcome_diff": out_d, "same_verdict_collected_diff": coll_d,
                  "probe_diff": probe_d, "fresh_confirmation_would_confirm_false_kill": fresh_conf_false,
                  "canaries": len(cans), "canaries_failed": sum(1 for c in cans if not c["ok"]),
                  "kills_in_worker_unconfirmed": sum(1 for mid, mod, order in jobs if agree.get(f"{mid}|{v}", {})
                                                     .get("confirm_worker", {}).get("killer_failed")),
                  "wall_mean": round(st.mean(walls), 2) if walls else None,
                  "confirm_worker_wall_sum": round(sum(conf_w), 1), "confirm_fresh_wall_sum": round(sum(conf_f), 1),
                  "canary_wall_sum": round(sum(c["wall"] for c in cans), 1),
                  "mem_last": [c.get("mem") for c in cans if c.get("final")],
                  "threads_last": [len(c.get("thread_names") or []) for c in cans if c.get("final")],
                  "children_last": [len(c.get("children") or []) for c in cans if c.get("final")]}
        print(f"  {v}: raw {dict(raw)}\n      final {dict(final)} escalated {dict(esc)}\n"
              f"      raw detection differs {len(dis_raw)} {dis_raw[:4]}; FINAL differs {len(dis_final)} {dis_final[:4]}\n"
              f"      same verdict but outcomes differ {len(out_d)}, collected {len(coll_d)}, probe {len(probe_d)}; "
              f"fresh VER-3 would confirm a false kill: {len(fresh_conf_false)}\n"
              f"      canaries {len(cans)} failed {rep[v]['canaries_failed']}; mem at end {rep[v]['mem_last']}; "
              f"threads {rep[v]['threads_last']}; wall mean {rep[v]['wall_mean']}s")
    fw = [agree[f"{mid}|Fc"]["wall"] for mid in fcv]
    rep["Fc_wall_mean"] = round(st.mean(fw), 2) if fw else None
    print(f"  Fc: {rep['Fc']} wall mean {rep['Fc_wall_mean']}s")
    if ctx.has("timing.json"):
        t = ctx.load("timing.json")
        rep["timing"] = {}
        for v in ["Fc"] + variants:
            rs = [r for k, r in t["runs"].items() if k.endswith("|" + v) and r["status"] == "ok" and "marks" in r]
            if rs:
                rep["timing"][v] = {"n": len(rs), "wall_mean": round(st.mean(r["wall"] for r in rs), 3),
                                    "wall_median": round(st.median(r["wall"] for r in rs), 3),
                                    "ready_median": round(st.median(r["ready_wall"] for r in rs), 3),
                                    "cpu_mean": round(st.mean(r.get("cpu_total") or 0 for r in rs), 3)}
                print(f"  timing {v}: {rep['timing'][v]}")
    ctx.save("analysis.json", {"report": rep, "rows": rows})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--phase", required=True)
    ap.add_argument("--pool", type=int, default=4)
    ap.add_argument("--variants", default="Fc,R13")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--sessions", type=int, default=300)
    ap.add_argument("--canary-every", type=int, default=5)
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    ctx = Ctx(a.project, a.pool)
    vs = a.variants.split(",")
    rv = [v for v in vs if v != "Fc"]
    for ph in a.phase.split(","):
        t = time.perf_counter()
        print(f"--- {a.project}: {ph}", flush=True)
        {"warm": lambda: phase_warm(ctx), "null": lambda: phase_null(ctx), "nullx": lambda: phase_nullx(ctx, a.k),
         "rnull": lambda: phase_rnull(ctx, rv, a.k), "map": lambda: phase_map(ctx), "reach": lambda: phase_reach(ctx),
         "sample": lambda: phase_sample(ctx, a.n), "select": lambda: phase_select(ctx),
         "agree": lambda: phase_agree(ctx, vs, a.resume, a.canary_every), "retime": lambda: phase_retime(ctx),
         "long": lambda: phase_long(ctx, rv[0], a.sessions, a.canary_every),
         "timing": lambda: phase_timing(ctx, rv, a.k, a.pool), "analyze": lambda: phase_analyze(ctx),
         }[ph]()
        print(f"--- {a.project}: {ph} done in {time.perf_counter() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
