"""PROTOTYPE (throwaway) - lysis import-time spike supervisor.

Question: import-time mutants (module-, class-, decorator- and default-argument code) cannot be switched in
process (EXE-1), so each runs in a fresh-import worker, and today every one runs the WHOLE suite there. Can a
fresh-import run be given only a SELECTED subset of tests without missing kills the full suite finds, and how
much does that save?

Per sampled import-time mutant:
  G   ground truth: fresh, mutant applied before import, whole suite, suite order, every test run
      (no stop at first failure). Killing tests = failing in G and passing in the null run.
  S0  today's path: fresh, whole suite, fastest-first (suite order if that order is not order-safe),
      stop at the first failure
  S1  PERF-7 as written: only test files whose import graph (target modules in sys.modules after running
      the file alone in a fresh interpreter) contains the mutated module
  S2  binding reach: tests whose run (call + every fixture in their closure) executes project code that
      reads a name the mutated unit can change (static closure over import-time units), or that is defined
      inside the mutated unit; plus every test of a test module whose collection does; plus EVERY test if
      code outside collection and tests (conftest import, session start) does
  S3  S1 and S2 together (their intersection): each is meant to be sound on its own
S0-S2 stop at the first failure; a kill is confirmed (VER-3) by a no-mutant run of the same selection in
the same order, cached per distinct order.

Phases (comma-separated): map null reach graph sample truth select strat analyze
  <venv python> -B run_import.py --project dateutil --phase map,null,reach,graph,sample,truth,select,strat,analyze
"""
import argparse
import ast
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lysis_spike.mutate import list_mutants, Applier  # noqa: E402
from lysis_spike import importsel  # noqa: E402

SCRATCH = Path("C:/Users/jonny/AppData/Local/Temp/claude/s/930393834021/scratchpad")
DEFAULT_SAMPLE = 60

PROJECTS = {
    "dateutil": dict(seed=20261231, dir="dateutil", src="src", targets=["dateutil"], excludes=[], pkg="src/dateutil",
                     paths=["tests"],
                     opts=["--ignore=tests/property",
                           "--deselect=tests/test_imports.py::test_version_matches_distribution_metadata",
                           "--deselect=tests/test_imports.py::test_import_without_six"]),
    "werkzeug": dict(seed=20261232, dir="werkzeug", src="src", targets=["werkzeug"], excludes=[], pkg="src/werkzeug",
                     paths=["tests"], opts=["-m", "not dev_server"]),
    "pint": dict(seed=20261233, dir="pint", src=".", targets=["pint"], excludes=["pint.testsuite"], pkg="pint",
                 paths=["pint/testsuite"], opts=["-p", "no:benchmark", "--ignore=pint/testsuite/benchmarks"]),
    "mit": dict(seed=20261234, dir="mit", src=".", targets=["more_itertools"], excludes=[], pkg="more_itertools",
                paths=["tests"], opts=[]),
}


def _match(name, prefixes):
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def norm(p):
    return os.path.normcase(os.path.abspath(p))


class Ctx:
    def __init__(self, name, pool):
        self.name = name
        self.p = PROJECTS[name]
        self.proj = (SCRATCH / "clones" / self.p["dir"]).as_posix()
        self.py = str(SCRATCH / f"venv-{name}" / "Scripts" / "python.exe")
        self.res = HERE / "results" / name
        self.res.mkdir(parents=True, exist_ok=True)
        self.tmp = SCRATCH / "tmp" / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.pool = pool
        self.n = 0

    def load(self, f):
        if not (self.res / f).exists() and (self.res / (f + ".gz")).exists():
            import gzip
            return json.load(gzip.open(self.res / (f + ".gz"), "rt", encoding="utf-8"))
        return json.load(open(self.res / f, encoding="utf-8"))

    def has(self, f):
        return (self.res / f).exists() or (self.res / (f + ".gz")).exists()

    def save(self, f, obj):
        with open(self.res / f, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=1, sort_keys=True)

    def env(self, tmpdir):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("PYTHON") and k not in ("DATEUTIL_MAY_CHANGE_TZ", "VIRTUAL_ENV")}
        e.update(PYTHONHASHSEED="0", TEMP=tmpdir, TMP=tmpdir, PYTHONIOENCODING="utf-8")
        return e

    def run(self, tag, collect, order=None, stop_first=False, mutant=None, reach=False, budget=600):
        """One fresh-import worker. Returns its result dict plus wall time; timeout / crash recorded."""
        self.n += 1
        h = hashlib.sha1(f"{tag}|{time.time_ns()}|{self.n}".encode()).hexdigest()[:10]
        d = self.tmp / h
        d.mkdir(parents=True, exist_ok=True)
        out = d / "out.json"
        spec = {"project": self.proj, "src": self.p["src"], "targets": self.p["targets"], "collect": collect,
                "order": order, "stop_first": stop_first, "mutant": mutant, "reach": reach, "out": str(out)}
        sp = d / "spec.json"
        sp.write_text(json.dumps(spec), encoding="utf-8")
        t0 = time.perf_counter()
        log = open(d / "log.txt", "w", encoding="utf-8", errors="replace")
        pr = subprocess.Popen([self.py, "-B", "-P", str(HERE / "lysis_spike" / "fresh.py"), str(sp)],
                              cwd=self.proj, env=self.env(str(d)), stdout=log, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL)
        status = "ok"
        try:
            rc = pr.wait(timeout=budget)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pr.pid)], capture_output=True)
            pr.wait()
            rc = None
            status = "timeout"
        wall = time.perf_counter() - t0
        log.close()
        if status == "ok":
            try:
                r = json.load(open(out, encoding="utf-8"))
            except Exception:  # noqa: BLE001 - spike
                r = {}
                status = "crashed"
                r["log_tail"] = (d / "log.txt").read_text(encoding="utf-8", errors="replace")[-1500:]
        else:
            r = {}
        r.update(status=status, rc=rc, wall=wall, tag=tag)
        shutil.rmtree(d, ignore_errors=True)
        return r

    def pmap(self, fn, xs):
        with ThreadPoolExecutor(self.pool) as ex:
            return list(ex.map(fn, xs))

    def full_collect(self):
        return self.p["paths"] + self.p["opts"]

    def files_collect(self, files):
        return sorted(files) + self.p["opts"]


def tfile(nid):
    return nid.split("::")[0]


def treehash(ctx):
    h = hashlib.sha256()
    root = Path(ctx.proj)
    n = 0
    for p in sorted(root.rglob("*")):
        if ".git" in p.relative_to(root).parts or not p.is_file():
            continue
        h.update(p.relative_to(root).as_posix().encode())
        h.update(p.read_bytes())
        n += 1
    return f"{h.hexdigest()[:16]} ({n} files)"


def log_tree(ctx, phase):
    with open(ctx.res / "treehash.log", "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {phase}: {treehash(ctx)}\n")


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
        tree = ast.parse(src)
        try:
            ms = list_mutants(src, mod)
        except Exception as e:  # noqa: BLE001
            print("skip", mod, e)
            continue
        for m in ms:
            d = m.as_dict()
            d["file"] = str(f)
            if m.region == "import-time":
                ap = Applier(mod, m.id)
                ap.visit(ast.parse(src))
                node = ap.found[0]
                u = importsel.mutant_unit(tree, node)
                d["col"] = node.col_offset
                d["unit"] = u.as_dict() if u else None
                d["kind"] = u.kind if u else "unknown"
            allm.append(d)
    ctx.save("mutants.json", allm)
    c = Counter(m["region"] for m in allm)
    k = Counter(m.get("kind") for m in allm if m["region"] == "import-time")
    print(f"{ctx.name}: {len(allm)} mutants {dict(c)}; import-time by unit kind {dict(k)}")


# --------------------------------------------------------------------------------------------- null
def phase_null(ctx):
    """Two suite-order null runs (flakiness, collection stability), then a fastest-first null run
    (VER-7b order safety for S0's order)."""
    log_tree(ctx, "before null")
    n1, n2 = ctx.pmap(lambda t: ctx.run(t, ctx.full_collect(), budget=1800), ["null1", "null2"])
    for n in (n1, n2):
        fails = [r["nid"] for r in n.get("results", []) if not r["ok"]]
        print(f"{n['tag']}: {n['status']} wall {n['wall']:.1f}s ready {n.get('ready', 0):.1f}s "
              f"tests {len(n.get('results', []))} failed {len(fails)} collect_errors {len(n.get('collect_errors', []))}")
    dur = {r["nid"]: r["dur"] for r in n1["results"]}
    ff = sorted(dur, key=lambda k: (dur[k], k))
    nf = ctx.run("null-ff", ctx.full_collect(), order=ff, budget=1800)
    fails_ff = [r["nid"] for r in nf["results"] if not r["ok"]]
    print(f"null-ff: wall {nf['wall']:.1f}s failed {len(fails_ff)} {fails_ff[:5]}")
    unstable = sorted({r["nid"] for r in n1["results"] if not r["ok"]} ^ {r["nid"] for r in n2["results"] if not r["ok"]})
    ctx.save("null.json", {"null1": n1, "null2": n2, "null_ff": nf, "fastest_first_safe": not fails_ff,
                           "flaky_suite_order": unstable,
                           "collected_same": n1["collected"] == n2["collected"]})
    log_tree(ctx, "after null")


# -------------------------------------------------------------------------------------------- reach
def phase_reach(ctx):
    r = ctx.run("reach", ctx.full_collect(), reach=True, budget=3600)
    fails = [x["nid"] for x in r.get("results", []) if not x["ok"]]
    print(f"reach: {r['status']} wall {r['wall']:.1f}s tests {len(r.get('results', []))} failed {len(fails)} "
          f"codes {len(r['reach']['codes'])} contexts {len(r['reach']['ctx'])}")
    r["failed"] = fails
    ctx.save("reach.json", r)


# -------------------------------------------------------------------------------------------- graph
def phase_graph(ctx):
    """PERF-7: per test file, the target modules imported when that file runs alone in a fresh interpreter."""
    null = ctx.load("null.json")["null1"]
    files = sorted({tfile(n) for n in null["collected"]})
    rs = ctx.pmap(lambda f: ctx.run("graph:" + f, ctx.files_collect([f]), budget=1800), files)
    out = {}
    for f, r in zip(files, rs):
        out[f] = {"modules": r.get("modules", []), "wall": r["wall"], "ready": r.get("ready"),
                  "status": r["status"], "failed": [x["nid"] for x in r.get("results", []) if not x["ok"]]}
    ctx.save("graph.json", out)
    print(f"graph: {len(files)} files, wall sum {sum(v['wall'] for v in out.values()):.0f}s; "
          f"files with failures alone: {[f for f, v in out.items() if v['failed']]}")


# ------------------------------------------------------------------------------------------- sample
def phase_sample(ctx, n):
    ms = [m for m in ctx.load("mutants.json") if m["region"] == "import-time"]
    null = ctx.load("null.json")["null1"]
    imported = set(null["modules"])
    reached = [m for m in ms if m["module"] in imported]
    by = defaultdict(list)
    for m in reached:
        by[m["kind"]].append(m)
    rnd = random.Random(ctx.p["seed"])
    total = len(reached)
    pick = []
    for k, lst in sorted(by.items()):
        want = max(min(5, len(lst)), round(n * len(lst) / total)) if total else 0
        pick += rnd.sample(lst, min(want, len(lst)))
    pick.sort(key=lambda m: (m["module"], m["line"], m["id"]))
    ctx.save("sample.json", [m["id"] for m in pick])
    print(f"sample: {len(pick)} of {total} reached import-time ({len(ms)} total); "
          f"by kind {dict(Counter(m['kind'] for m in pick))} (population {dict((k, len(v)) for k, v in by.items())})")


def mutants_by_id(ctx):
    return {m["id"]: m for m in ctx.load("mutants.json")}


def budget_for(ctx, order="suite"):
    """PERF-5: calibrated on lysis's own no-mutant run of the same order (the fastest-first full run can be
    several times slower than suite order: higher-scoped fixtures are set up again and again)."""
    n = ctx.load("null.json")
    w = n["null_ff"]["wall"] if order == "ff" and n["fastest_first_safe"] else n["null1"]["wall"]
    return max(3 * w, w + 90)


# -------------------------------------------------------------------------------------------- truth
def phase_truth(ctx, resume=False):
    log_tree(ctx, "before truth")
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    prev = {}
    if resume and ctx.has("truth.json"):
        prev = ctx.load("truth.json")
    todo = [i for i in ids if i not in prev]
    b = budget_for(ctx)

    def one(mid):
        m = mb[mid]
        r = ctx.run("truth:" + mid, ctx.full_collect(), mutant={"id": mid, "module": m["module"]}, budget=b)
        print(f"  truth {mid} {m['module']}:{m['line']} {r['status']} {r['wall']:.1f}s "
              f"failed {sum(1 for x in r.get('results', []) if not x['ok'])} probe {r.get('probe_hits')}", flush=True)
        return mid, r

    for mid, r in ctx.pmap(one, todo):
        prev[mid] = r
        ctx.save("truth.json", prev)
    log_tree(ctx, "after truth")


def verdict(r, null, files=None):
    """VER-1 verdict of a mutant run against the no-mutant suite-order reference (restricted to the files the run
    collected). Returns (verdict, detail)."""
    if r["status"] == "timeout":
        return "timeout", ""
    if r["status"] != "ok":
        return "crashed", r.get("log_tail", "")[-200:]
    if r.get("collect_errors"):
        return "unviable", r["collect_errors"][0][:200]
    fails = [x for x in r["results"] if not x["ok"]]
    files = files if files is not None else {tfile(n) for n in r["collected"]}
    ref = [n for n in null["collected"] if tfile(n) in files]
    if sorted(r["collected"]) != sorted(ref):
        extra = sorted(set(r["collected"]) - set(ref))
        lost = sorted(set(ref) - set(r["collected"]))
        return "killed (collection)", f"+{len(extra)} -{len(lost)} {(extra + lost)[:2]}"
    if fails:
        return "killed", f"{fails[0]['nid']}: {fails[0].get('msg')}"
    if not r.get("probe_hits"):
        return "not activated", ""
    return "survived", ""


DETECTED = {"killed", "killed (collection)", "unviable", "timeout", "crashed"}


# ------------------------------------------------------------------------------------------- select
def _units_of(path, cache):
    if path not in cache:
        try:
            cache[path] = importsel.module_units(ast.parse(Path(path).read_text(encoding="utf-8")).body)
        except Exception:  # noqa: BLE001
            cache[path] = []
    return cache[path]


def phase_select(ctx, ablate=None):
    """ablate (static recall only, nothing is run): None, or a set of components to drop:
       closure (B* = B0), within (no 'defined inside the unit' match), names (no name match), fixtures,
       collect (no collection readers, static or dynamic), pre (no fallback to every test)."""
    ablate = set(ablate or ())
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    null = ctx.load("null.json")["null1"]
    reach = ctx.load("reach.json")["reach"]
    graph = ctx.load("graph.json")
    tests = null["collected"]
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

    # every import-time unit in the target package and in test modules / conftests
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
        if "closure" in ablate:
            bstar = set(b0)
            mb0 = importsel.match_names(bstar)
            readers = {f for f, uu in pkg_units + test_units if uu.reads & mb0}
        mfile = norm(m["file"])
        mstar = importsel.match_names(bstar)
        match = set()
        for i, c in enumerate(codes):
            if not is_fn[i]:
                continue
            if "within" not in ablate and cfile[i] == mfile and u["lo"] <= c["line"] <= u["hi"]:
                match.add(i)            # defined inside the mutated unit (def header, class body)
            elif "names" not in ablate and in_proj[i] and names[i] & mstar:
                match.add(i)
        sel = set()
        why = Counter()
        pre_hit = bool(ctxs.get("pre", set()) & match) and "pre" not in ablate
        if "collect" in ablate:
            readers = set()
        for k, s in ctxs.items():
            if "collect" not in ablate and k.startswith("collect:") and s & match:
                f = k[len("collect:"):]
                for n in files_tests.get(f, []):
                    sel.add(n)
                why["collect-dyn"] += 1
        for f in readers:
            rf = Path(f).as_posix()
            if rf in files_tests:
                sel |= set(files_tests[rf])
                why["collect-static"] += 1
            elif rf.endswith("conftest.py"):
                d = rf[:-len("conftest.py")]
                for tf in tfiles:
                    if tf.startswith(d):
                        sel |= set(files_tests[tf])
                why["conftest-static"] += 1
        fix_hit = {k[len("fix:"):] for k, s in ctxs.items() if k.startswith("fix:") and s & match}
        if "fixtures" in ablate:
            fix_hit = set()
        for n in tests:
            if ctxs.get("test:" + n, set()) & match:
                sel.add(n)
                why["test"] += 1
            elif fix_hit and fix_hit & set(closure_of.get(n, [])):
                sel.add(n)
                why["fixture"] += 1
        s2 = set(tests) if pre_hit else sel
        s1_files = [f for f, g in graph.items() if m["module"] in g["modules"]]
        s1 = {n for f in s1_files for n in files_tests[f]}
        out[mid] = {"b0": sorted(b0), "bstar_size": len(bstar), "bstar_sample": sorted(bstar)[:40], "rounds": rounds,
                    "pre_fallback": pre_hit, "why": dict(why), "matched_codes": len(match),
                    "s1": sorted(s1), "s2": sorted(s2), "s3": sorted(s1 & s2), "s2_nofallback": len(sel)}
        if ablate:
            continue
        print(f"  {mid} {m['kind']:13} {m['module']}:{m['line']} B0={sorted(b0)[:4]} |B*|={len(bstar)} "
              f"S1={len(s1)} S2={len(s2)} S3={len(s1 & s2)}{' (pre fallback; ' + str(len(sel)) + ' without)' if pre_hit else ''}")
    if ablate:
        return out
    ctx.save("select.json", out)


def phase_ablate(ctx):
    """Static recall of S2 with each component removed: does the selection still hold a test that detects
    the mutant in G (a killing test; a test of a file whose collection changed; a file importing the module)?"""
    null = ctx.load("null.json")["null1"]
    truth = ctx.load("truth.json")
    graph = ctx.load("graph.json")
    mb = mutants_by_id(ctx)
    null_pass = {r["nid"] for r in null["results"] if r["ok"]}
    need = {}
    for mid, g in truth.items():
        v, _ = verdict(g, null)
        if v == "killed":
            need[mid] = ("kill", {x["nid"] for x in g["results"] if not x["ok"]} & null_pass)
        elif v == "killed (collection)":
            ch = set(g["collected"]) ^ set(null["collected"])
            need[mid] = ("coll", {tfile(n) for n in ch})
        elif v == "unviable":
            need[mid] = ("imp", {f for f, gg in graph.items() if mb[mid]["module"] in gg["modules"]})
    out = {}
    for ab in [(), ("closure",), ("within",), ("names",), ("fixtures",), ("collect",), ("pre",)]:
        sel = phase_select(ctx, ab or {"none"})
        lost, size = [], 0
        for mid, (kind, want) in need.items():
            s2 = set(sel[mid]["s2"])
            ok = bool(s2 & want) if kind == "kill" else bool({tfile(n) for n in s2} & want)
            if not ok:
                lost.append(f"{mid}:{kind}")
        size = sum(len(v["s2"]) for v in sel.values()) / len(sel)
        out["-".join(ab) or "full"] = {"lost": lost, "mean_selected": size}
        print(f"  ablate {'-'.join(ab) or 'full':9} detected-in-G lost {len(lost)}/{len(need)} mean selected {size:.0f} "
              f"{lost[:4]}")
    ctx.save("ablate.json", out)


# -------------------------------------------------------------------------------------------- strat
def phase_strat(ctx, strategies, resume=False):
    log_tree(ctx, "before strat")
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    nullf = ctx.load("null.json")
    null = nullf["null1"]
    sel = ctx.load("select.json")
    dur = {r["nid"]: r["dur"] for r in null["results"]}
    suite_pos = {n: i for i, n in enumerate(null["collected"])}
    ff_safe = nullf["fastest_first_safe"]
    b = budget_for(ctx, "ff")
    prev = ctx.load("strat.json") if resume and ctx.has("strat.json") else {}

    def order_of(tests):
        if ff_safe:
            return sorted(tests, key=lambda n: (dur.get(n, 0), n))
        return sorted(tests, key=lambda n: suite_pos[n])

    jobs = []
    for mid in ids:
        for s in strategies:
            if f"{mid}|{s}" in prev:
                continue
            tests = null["collected"] if s == "S0" else sel[mid][s.lower()]
            jobs.append((mid, s, tests))

    def one(job):
        mid, s, tests = job
        m = mb[mid]
        if not tests:
            return f"{mid}|{s}", {"status": "no-coverage", "wall": 0.0, "selected": 0}
        order = order_of(tests)
        files = {tfile(n) for n in order}
        collect = ctx.full_collect() if s == "S0" else ctx.files_collect(files)
        r = ctx.run(f"{s}:{mid}", collect, order=order, stop_first=True,
                    mutant={"id": mid, "module": m["module"]}, budget=b)
        r["selected"] = len(order)
        r["files"] = len(files)
        r["order_hash"] = hashlib.sha1(json.dumps(order).encode()).hexdigest()[:12]
        print(f"  {s} {mid} {r['status']} {r['wall']:.1f}s sel {len(order)} ran {len(r.get('results', []))} "
              f"failed {sum(1 for x in r.get('results', []) if not x['ok'])}", flush=True)
        return f"{mid}|{s}", r

    for k, r in ctx.pmap(one, jobs):
        prev[k] = r
        ctx.save("strat.json", prev)

    # VER-3: confirm every kill with a no-mutant run of the same selection in the same order (cached per order)
    conf = ctx.load("confirm.json") if ctx.has("confirm.json") else {}
    need = {}
    for k, r in prev.items():
        mid, s = k.split("|")
        if r.get("status") == "ok" and any(not x["ok"] for x in r.get("results", [])):
            if s == "S0":
                continue   # S0's order is the project's full fastest-first (or suite) order: the null phase ran it
            if r["order_hash"] not in conf and r["order_hash"] not in need:
                tests = sel[mid][s.lower()]
                need[r["order_hash"]] = order_of(tests)

    def cone(item):
        h, order = item
        files = {tfile(n) for n in order}
        r = ctx.run(f"confirm:{h}", ctx.files_collect(files), order=order, budget=b)
        return h, {"wall": r["wall"], "status": r["status"], "failed": [x["nid"] for x in r.get("results", []) if not x["ok"]],
                   "collected": r.get("collected", [])}

    for h, r in ctx.pmap(cone, list(need.items())):
        conf[h] = r
        ctx.save("confirm.json", conf)
    log_tree(ctx, "after strat")


def phase_retime(ctx):
    """VER-8: re-run every timed-out run (G and S0-S3) at low parallelism with twice the budget. The first result
    is kept under "first"; the re-run decides."""
    mb = mutants_by_id(ctx)
    null = ctx.load("null.json")["null1"]
    sel = ctx.load("select.json")
    nullf = ctx.load("null.json")
    dur = {r["nid"]: r["dur"] for r in null["results"]}
    suite_pos = {n: i for i, n in enumerate(null["collected"])}
    b = 2 * budget_for(ctx, "ff")
    jobs = []
    truth = ctx.load("truth.json")
    strat = ctx.load("strat.json")
    for mid, r in truth.items():
        if r["status"] == "timeout":
            jobs.append(("truth", mid, None))
    for k, r in strat.items():
        if r["status"] == "timeout":
            mid, s = k.split("|")
            jobs.append(("strat", mid, s))

    def order_of(tests):
        if nullf["fastest_first_safe"]:
            return sorted(tests, key=lambda n: (dur.get(n, 0), n))
        return sorted(tests, key=lambda n: suite_pos[n])

    def one(job):
        kind, mid, s = job
        m = mb[mid]
        mut = {"id": mid, "module": m["module"]}
        if kind == "truth":
            r = ctx.run("retime-truth:" + mid, ctx.full_collect(), mutant=mut, budget=b)
        else:
            tests = null["collected"] if s == "S0" else sel[mid][s.lower()]
            order = order_of(tests)
            files = {tfile(n) for n in order}
            collect = ctx.full_collect() if s == "S0" else ctx.files_collect(files)
            r = ctx.run(f"retime-{s}:{mid}", collect, order=order, stop_first=True, mutant=mut, budget=b)
            r["selected"] = len(order)
            r["files"] = len(files)
            r["order_hash"] = hashlib.sha1(json.dumps(order).encode()).hexdigest()[:12]
        print(f"  retime {kind} {mid} {s or ''} {r['status']} {r['wall']:.1f}s", flush=True)
        return job, r

    for (kind, mid, s), r in ctx.pmap(one, jobs):
        if kind == "truth":
            r["first"] = {k: truth[mid][k] for k in ("status", "wall")}
            truth[mid] = r
            ctx.save("truth.json", truth)
        else:
            r["first"] = {k: strat[f"{mid}|{s}"][k] for k in ("status", "wall")}
            strat[f"{mid}|{s}"] = r
            ctx.save("strat.json", strat)
    print(f"retimed {len(jobs)} runs; still timeout: "
          f"{sum(1 for r in truth.values() if r['status'] == 'timeout')} truth, "
          f"{sum(1 for r in strat.values() if r['status'] == 'timeout')} strat")


def phase_timing(ctx, k=12, pool=2):
    """Cost on a quieter machine: a seeded subset of the sample, S0, S3 (fastest-first where order-safe) and S3s
    (S3 in suite order), at low parallelism, interleaved per mutant. Verdicts are compared with G too."""
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    nullf = ctx.load("null.json")
    null = nullf["null1"]
    sel = ctx.load("select.json")
    dur = {r["nid"]: r["dur"] for r in null["results"]}
    suite_pos = {n: i for i, n in enumerate(null["collected"])}
    sub = sorted(random.Random(ctx.p["seed"] + 1).sample(ids, min(k, len(ids))))
    b = 2 * budget_for(ctx, "ff")
    jobs = [(mid, s) for mid in sub for s in ("S0", "S3", "S3s")]

    def one(job):
        mid, s = job
        m = mb[mid]
        tests = null["collected"] if s == "S0" else sel[mid]["s3"]
        if not tests:
            return job, {"status": "no-coverage", "wall": 0.0, "selected": 0}
        if s == "S3s" or not nullf["fastest_first_safe"]:
            order = sorted(tests, key=lambda n: suite_pos[n])
        else:
            order = sorted(tests, key=lambda n: (dur.get(n, 0), n))
        files = {tfile(n) for n in order}
        collect = ctx.full_collect() if s == "S0" else ctx.files_collect(files)
        r = ctx.run(f"timing-{s}:{mid}", collect, order=order, stop_first=True,
                    mutant={"id": mid, "module": m["module"]}, budget=b)
        r["selected"] = len(order)
        print(f"  timing {s} {mid} {r['status']} {r['wall']:.1f}s ready {r.get('ready', 0):.1f}s "
              f"ran {len(r.get('results', []))} failed {sum(1 for x in r.get('results', []) if not x['ok'])}", flush=True)
        return job, r

    out = {}
    with ThreadPoolExecutor(pool) as ex:
        for (mid, s), r in ex.map(one, jobs):
            out[f"{mid}|{s}"] = r
    truth = ctx.load("truth.json")
    rows = {}
    for mid in sub:
        gv, _ = verdict(truth[mid], null)
        row = {"G": gv}
        for s in ("S0", "S3", "S3s"):
            r = out[f"{mid}|{s}"]
            if r["status"] == "no-coverage":
                v = "no coverage"
            else:
                files = {tfile(n) for n in (null["collected"] if s == "S0" else sel[mid]["s3"])}
                v, _ = verdict(r, null, files)
            row[s] = v
            row[s + "_wall"] = r["wall"]
            row[s + "_ready"] = r.get("ready")
        rows[mid] = row
    ctx.save("timing.json", {"subset": sub, "pool": pool, "runs": out, "rows": rows})
    for s in ("S0", "S3", "S3s"):
        w = [r[s + "_wall"] for r in rows.values()]
        sv = [r[s + "_wall"] for r in rows.values() if r["G"] == "survived"]
        dv = [r[s + "_wall"] for r in rows.values() if r["G"] != "survived"]
        agree = sum(1 for r in rows.values() if (r[s] in DETECTED) == (r["G"] in DETECTED))
        print(f"{s}: mean {sum(w) / len(w):.1f}s; survivors {sum(sv) / max(1, len(sv)):.1f}s (n={len(sv)}), "
              f"detected {sum(dv) / max(1, len(dv)):.1f}s (n={len(dv)}); detection agrees with G {agree}/{len(rows)}")


def phase_confirmp(ctx):
    """VER-3 alternative: confirm each kill with a no-mutant run of only the PREFIX up to and including the killer
    (same order, same collected files), cached per (order, killer position). Compared with confirm.json (whole
    selection, cached per order)."""
    ids = ctx.load("sample.json")
    null = ctx.load("null.json")["null1"]
    sel = ctx.load("select.json")
    strat = ctx.load("strat.json")
    out = ctx.load("confirmp.json") if ctx.has("confirmp.json") else {}
    need = {}
    for mid in ids:
        for s in ("S0", "S1", "S2", "S3"):
            r = strat.get(f"{mid}|{s}")
            if not r or r.get("status") != "ok":
                continue
            fails = [x for x in r["results"] if not x["ok"]]
            if not fails:
                continue
            order = [x["nid"] for x in r["results"]]          # what ran, killer last
            key = hashlib.sha1(json.dumps(order).encode()).hexdigest()[:12]
            files = null["paths_all"] if False else ({tfile(n) for n in null["collected"]} if s == "S0"
                                                    else {tfile(n) for n in sel[mid][s.lower()]})
            if key not in out:
                need[key] = (order, sorted(files), s)

    def one(item):
        key, (order, files, s) = item
        collect = ctx.full_collect() if s == "S0" else ctx.files_collect(files)
        r = ctx.run(f"confirmp:{key}", collect, order=order, budget=budget_for(ctx))
        return key, {"wall": r["wall"], "ready": r.get("ready"), "status": r["status"], "len": len(order),
                     "killer": order[-1], "failed": [x["nid"] for x in r.get("results", []) if not x["ok"]]}

    for k, r in ctx.pmap(one, list(need.items())):
        out[k] = r
        ctx.save("confirmp.json", out)
    print(f"prefix confirmations: {len(out)} runs, {sum(v['wall'] for v in out.values()):.0f}s; "
          f"killer failed with no mutant in {sum(1 for v in out.values() if v['killer'] in v['failed'])}")


# ------------------------------------------------------------------------------------------ analyze
def phase_analyze(ctx):
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    nullf = ctx.load("null.json")
    null = nullf["null1"]
    truth = ctx.load("truth.json")
    sel = ctx.load("select.json")
    strat = ctx.load("strat.json")
    conf = ctx.load("confirm.json") if ctx.has("confirm.json") else {}
    null_pass = {r["nid"] for r in null["results"] if r["ok"]}
    null_ff_fail = {r["nid"] for r in nullf["null_ff"]["results"] if not r["ok"]}
    rows = {}
    for mid in ids:
        m = mb[mid]
        g = truth[mid]
        gv, gd = verdict(g, null)
        killers = sorted({x["nid"] for x in g.get("results", []) if not x["ok"]} & null_pass)
        row = {"module": m["module"], "line": m["line"], "kind": m["kind"], "op": m["op"],
               "before": m["before"], "after": m["after"], "G": gv, "G_detail": gd, "G_killers": len(killers),
               "G_wall": g["wall"], "G_probe": g.get("probe_hits")}
        for s in ("S0", "S1", "S2", "S3"):
            r = strat.get(f"{mid}|{s}")
            if r is None:
                continue
            if r["status"] == "no-coverage":
                v, d = "no coverage", ""
            else:
                files = {tfile(n) for n in (sel[mid][s.lower()] if s != "S0" else null["collected"])}
                v, d = verdict(r, null, files)
                if v == "killed":
                    killer = next(x["nid"] for x in r["results"] if not x["ok"])
                    if s == "S0":
                        ok = killer not in (null_ff_fail if nullf["fastest_first_safe"] else set()) and killer in null_pass
                    else:
                        c = conf.get(r["order_hash"])
                        ok = c is not None and killer not in c["failed"]
                    if not ok:
                        v = "suspect"
            sel_set = set(null["collected"]) if s == "S0" else set(sel[mid][s.lower()])
            row[s] = v
            row[s + "_detail"] = d
            row[s + "_wall"] = r["wall"]
            row[s + "_ready"] = r.get("ready")
            row[s + "_sel"] = len(sel_set)
            row[s + "_ran"] = len(r.get("results", []))
            row[s + "_has_killer"] = bool(set(killers) & sel_set) if killers else None
        row["pre_fallback"] = sel[mid]["pre_fallback"]
        row["bstar"] = sel[mid]["bstar_size"]
        rows[mid] = row
    ctx.save("analysis.json", rows)

    def det(v):
        return v in DETECTED
    n = len(rows)
    print(f"\n== {ctx.name}: {n} import-time mutants; suite {len(null['collected'])} tests, null wall "
          f"{null['wall']:.1f}s (ready {null['ready']:.1f}s); fastest-first order-safe: {nullf['fastest_first_safe']}")
    print("G verdicts:", dict(Counter(r["G"] for r in rows.values())))
    conf_cost = sum(c["wall"] for c in conf.values())
    for s in ("S0", "S1", "S2", "S3"):
        have = [r for r in rows.values() if s in r]
        if not have:
            continue
        miss = [(k, r) for k, r in rows.items() if s in r and det(r["G"]) and not det(r[s])]
        extra = [(k, r) for k, r in rows.items() if s in r and not det(r["G"]) and det(r[s])]
        flips = [(k, r) for k, r in rows.items() if s in r and r[s] != r["G"]]
        wall = sum(r[s + "_wall"] for r in have)
        selm = sum(r[s + "_sel"] for r in have) / len(have)
        print(f"{s}: verdicts {dict(Counter(r[s] for r in have))}")
        print(f"    mean selected {selm:.0f} tests ({100 * selm / len(null['collected']):.1f}% of suite); "
              f"wall {wall:.0f}s total, {wall / len(have):.1f}s/mutant; "
              f"misses vs G {len(miss)}; extra detections {len(extra)}; label differences {len(flips)}")
        for k, r in miss:
            print(f"    MISS {k} {r['kind']} {r['module']}:{r['line']} {r['before']!r}->{r['after']!r} G={r['G']} "
                  f"({r['G_detail'][:90]}) {s}={r[s]} sel={r[s + '_sel']} has_killer={r[s + '_has_killer']}")
    print(f"confirmation runs (S1/S2, cached per order): {len(conf)}, {conf_cost:.0f}s")
    print(f"S2 pre-fallbacks: {sum(r['pre_fallback'] for r in rows.values())}/{n}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--phase", required=True)
    ap.add_argument("--pool", type=int, default=6)
    ap.add_argument("--n", type=int, default=DEFAULT_SAMPLE)
    ap.add_argument("--strategies", default="S0,S1,S2,S3")
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    ctx = Ctx(a.project, a.pool)
    for ph in a.phase.split(","):
        t = time.perf_counter()
        print(f"--- {a.project}: {ph}", flush=True)
        if ph == "map":
            phase_map(ctx)
        elif ph == "null":
            phase_null(ctx)
        elif ph == "reach":
            phase_reach(ctx)
        elif ph == "graph":
            phase_graph(ctx)
        elif ph == "sample":
            phase_sample(ctx, a.n)
        elif ph == "truth":
            phase_truth(ctx, a.resume)
        elif ph == "select":
            phase_select(ctx)
        elif ph == "strat":
            phase_strat(ctx, a.strategies.split(","), a.resume)
        elif ph == "retime":
            phase_retime(ctx)
        elif ph == "ablate":
            phase_ablate(ctx)
        elif ph == "timing":
            phase_timing(ctx, a.n if a.n != DEFAULT_SAMPLE else 12, a.pool)
        elif ph == "confirmp":
            phase_confirmp(ctx)
        elif ph == "analyze":
            phase_analyze(ctx)
        print(f"--- {a.project}: {ph} done in {time.perf_counter() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
