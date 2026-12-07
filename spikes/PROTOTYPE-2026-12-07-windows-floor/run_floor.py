"""PROTOTYPE (throwaway) - lysis Windows-floor spike supervisor.

Question: on Windows, which has no fork, an import-time mutant's fresh-import run costs 2.3-6.5 s before its first
selected test (import-time spike, quiet machine). What is that floor made of, and which lever cuts it without
changing a verdict?

Variants (every run: the mutant's S2 selection from the import-time spike, in suite order):
  F    today's fresh-import worker: new interpreter, -B (nothing cached; the venvs were built by uv, which does not
       compile bytecode, so pytest and every dependency are compiled from source in every worker)
  Fc   F with a lysis-owned bytecode cache: -X pycache_prefix=<scratch>/pyc/<project>, bytecode writes on.
       Writes go only there (importlib and pytest's assertion rewriter both honour sys.pycache_prefix).
  R    re-import worker: one long-lived interpreter (with Fc's cache) runs a whole pytest session per mutant,
       then purges every module from the project tree (package, tests, conftests) and restores sys.path,
       sys.meta_path, os.environ, cwd and warnings filters. pytest, plugins and third-party modules stay loaded.

Phases (comma-separated): warm null agree retime timing importtime analyze
  <venv python> -B run_floor.py --project werkzeug --phase warm,null,agree,retime,analyze --pool 4
"""
import argparse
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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
OLD = Path("C:/Users/jonny/AppData/Local/Temp/claude/s/930393834021/scratchpad")     # clones + venvs (import-time spike)
SCRATCH = Path("C:/Users/jonny/AppData/Local/Temp/claude/s/095769922890/scratchpad")  # this spike: pyc caches, tmp
WORKER = HERE / "lysis_spike" / "worker.py"

PROJECTS = {
    "dateutil": dict(seed=20261241, dir="dateutil", src="src", targets=["dateutil"], paths=["tests"],
                     opts=["--ignore=tests/property",
                           "--deselect=tests/test_imports.py::test_version_matches_distribution_metadata",
                           "--deselect=tests/test_imports.py::test_import_without_six"]),
    "werkzeug": dict(seed=20261242, dir="werkzeug", src="src", targets=["werkzeug"], paths=["tests"],
                     opts=["-m", "not dev_server"]),
    "pint": dict(seed=20261243, dir="pint", src=".", targets=["pint"], paths=["pint/testsuite"],
                 opts=["-p", "no:benchmark", "--ignore=pint/testsuite/benchmarks"]),
    "mit": dict(seed=20261244, dir="mit", src=".", targets=["more_itertools"], paths=["tests"], opts=[]),
}
VARIANTS = ("F", "Fc", "R")
DETECTED = {"killed", "killed (collection)", "unviable", "timeout", "crashed"}


def tfile(nid):
    return nid.split("::")[0]


class Ctx:
    def __init__(self, name, pool):
        self.name = name
        self.p = PROJECTS[name]
        self.proj = (OLD / "clones" / self.p["dir"]).as_posix()
        self.py = str(OLD / f"venv-{name}" / "Scripts" / "python.exe")
        self.res = HERE / "results" / name
        self.res.mkdir(parents=True, exist_ok=True)
        self.tmp = SCRATCH / "tmp" / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.pyc = SCRATCH / "pyc" / name
        self.pool = pool
        self.n = 0
        self.lock = threading.Lock()

    def load(self, f):
        for cand in (f, "from-import-time-" + f):
            if (self.res / cand).exists():
                return json.load(open(self.res / cand, encoding="utf-8"))
            if (self.res / (cand + ".gz")).exists():
                return json.load(gzip.open(self.res / (cand + ".gz"), "rt", encoding="utf-8"))
        raise FileNotFoundError(f)

    def has(self, f):
        return (self.res / f).exists() or (self.res / (f + ".gz")).exists()

    def save(self, f, obj):
        with self.lock:
            with open(self.res / f, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, indent=1, sort_keys=True)

    def env(self, tmpdir):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("PYTHON") and k not in ("DATEUTIL_MAY_CHANGE_TZ", "VIRTUAL_ENV")}
        e.update(PYTHONHASHSEED="0", TEMP=tmpdir, TMP=tmpdir, PYTHONIOENCODING="utf-8")
        return e

    def interp(self, variant):
        if variant == "F":
            return [self.py, "-B", "-P"]
        return [self.py, "-X", f"pycache_prefix={self.pyc}", "-P"]

    def spec(self, d, collect, order, stop_first, mutant):
        out = d / "out.json"
        s = {"project": self.proj, "src": self.p["src"], "targets": self.p["targets"], "collect": collect,
             "order": order, "stop_first": stop_first, "mutant": mutant, "out": str(out)}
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

    def run_once(self, variant, tag, collect, order=None, stop_first=False, mutant=None, budget=600, extra=()):
        d = self.newdir(tag)
        sp, out = self.spec(d, collect, order, stop_first, mutant)
        t0 = time.perf_counter()
        log = open(d / "log.txt", "w", encoding="utf-8", errors="replace")
        pr = subprocess.Popen(self.interp(variant) + list(extra) + [str(WORKER), "once", str(sp)], cwd=self.proj,
                              env=self.env(str(d)), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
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
                r["log_tail"] = (d / "log.txt").read_text(encoding="utf-8", errors="replace")[-1500:]
        r.update(status=status, rc=rc, wall=wall, tag=tag, variant=variant)
        if "marks" in r:     # once: marks are from the worker's T0; add interpreter start (wall - in-process)
            r["startup"] = wall - r["elapsed"]
            r["ready_wall"] = r["startup"] + r["marks"]["ready"][0] if "ready" in r["marks"] else None
        shutil.rmtree(d, ignore_errors=True)
        return r


class RWorker:
    """Variant R client: one long-lived serve-mode worker."""

    def __init__(self, ctx, idx):
        self.ctx, self.idx = ctx, idx
        self.start()

    def start(self):
        self.dir = self.ctx.newdir(f"R{self.idx}")
        self.log = self.dir / "serve.log"
        t0 = time.perf_counter()
        self.pr = subprocess.Popen(self.ctx.interp("R") + [str(WORKER), "serve", str(self.log)], cwd=self.ctx.proj,
                                   env=self.ctx.env(str(self.dir)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        self.q = queue.Queue()
        threading.Thread(target=self._reader, args=(self.pr, self.q), daemon=True).start()
        line = self.q.get(timeout=300)
        self.boot = {"wall": time.perf_counter() - t0, "line": line}
        self.served = 0
        self.restarts = getattr(self, "restarts", -1) + 1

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
        if status != "ok":
            r["log_tail"] = self.log.read_text(encoding="utf-8", errors="replace")[-1500:] if self.log.exists() else ""
            self.kill()
            self.start()        # a timed-out or crashed R worker is replaced (VER-10 would escalate to F)
        else:
            self.served += 1
        r.update(status=status, wall=wall, tag=tag, variant="R", worker=self.idx, restarts=self.restarts)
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
        if ".git" in p.relative_to(root).parts or not p.is_file():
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


def base_null(ctx):
    return ctx.load("from-import-time-null.json")["null1"]     # the import-time spike's Windows suite-order null run (F)


def budget_for(ctx, mult=1):
    w = base_null(ctx)["wall"]
    return mult * max(3 * w, w + 90)


def verdict(r, null, files=None):
    """As the import-time spike (VER-1), against the no-mutant suite-order reference restricted to the files run."""
    if r["status"] == "timeout":
        return "timeout", ""
    if r["status"] != "ok" or r.get("session_error"):
        return "crashed", (r.get("session_error") or r.get("log_tail", ""))[-200:]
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


def jobs_for(ctx):
    ids = ctx.load("sample.json")
    mb = {m["id"]: m for m in ctx.load("mutants.json")}
    sel = ctx.load("select.json")
    null = base_null(ctx)
    pos = {n: i for i, n in enumerate(null["collected"])}
    out = []
    for mid in ids:
        order = sorted(sel[mid]["s2"], key=lambda n: pos[n])
        out.append((mid, mb[mid]["module"], order))
    return out


# --------------------------------------------------------------------------------------------- warm
def phase_warm(ctx):
    """Populate the bytecode cache: one collection of the whole suite (no test run) per cache. Cold vs warm cost."""
    log_tree(ctx, "before warm")
    if ctx.pyc.exists():
        shutil.rmtree(ctx.pyc)
    out = {}
    for tag in ("cold", "warm1", "warm2"):
        r = ctx.run_once("Fc", "warm-" + tag, full_collect(ctx), order=[], budget=1800)
        out[tag] = {k: r.get(k) for k in ("wall", "startup", "ready_wall", "marks", "cpu_total", "status")}
        print(f"  Fc collect {tag}: wall {r['wall']:.2f}s ready {r.get('ready_wall') or 0:.2f}s cpu {r.get('cpu_total', 0):.2f}s")
    r = ctx.run_once("F", "warm-F", full_collect(ctx), order=[], budget=1800)
    out["F"] = {k: r.get(k) for k in ("wall", "startup", "ready_wall", "marks", "cpu_total", "status")}
    print(f"  F  collect: wall {r['wall']:.2f}s ready {r.get('ready_wall') or 0:.2f}s cpu {r.get('cpu_total', 0):.2f}s")
    n = sum(1 for _ in ctx.pyc.rglob("*.pyc"))
    out["pyc_files"] = n
    out["pyc_mb"] = round(sum(p.stat().st_size for p in ctx.pyc.rglob("*.pyc")) / 2**20, 1)
    proj_pyc = sum(1 for _ in Path(ctx.proj).rglob("*.pyc"))
    out["pyc_in_project"] = proj_pyc
    print(f"  cache: {n} pyc, {out['pyc_mb']} MB; .pyc files in the project tree: {proj_pyc}")
    ctx.save("warm.json", out)
    log_tree(ctx, "after warm")


# --------------------------------------------------------------------------------------------- null
def outcomes(r):
    return {x["nid"]: x["ok"] for x in r.get("results", [])}


def phase_null(ctx):
    """Whole suite, no mutant: F, Fc, and R twice in one worker (does a second session in the same interpreter
    behave as the first?). Each compared with the import-time spike's null run."""
    log_tree(ctx, "before null")
    ref = base_null(ctx)
    refo = outcomes(ref)
    b = budget_for(ctx)
    res = {}

    def fresh(v):
        return v, ctx.run_once(v, "null-" + v, full_collect(ctx), budget=b)

    def rr():
        w = RWorker(ctx, 0)
        a = w.run("null-R1", full_collect(ctx), budget=b)
        c = w.run("null-R2", full_collect(ctx), budget=b)
        w.close()
        return [("R1", a), ("R2", c), ("Rboot", {"wall": w.boot["wall"], "status": "ok"})]

    with ThreadPoolExecutor(3) as ex:
        fs = [ex.submit(fresh, "F"), ex.submit(fresh, "Fc"), ex.submit(rr)]
        for f in fs:
            x = f.result()
            for k, r in (x if isinstance(x, list) else [x]):
                res[k] = r
    for k, r in res.items():
        if k == "Rboot":
            continue
        o = outcomes(r)
        diff = sorted(n for n in set(o) | set(refo) if o.get(n) != refo.get(n))
        r["diff_vs_ref"] = diff
        print(f"  {k}: {r['status']} wall {r['wall']:.1f}s ready {r.get('ready_wall') or 0:.2f}s tests {len(o)} "
              f"failed {sum(1 for v in o.values() if not v)} diff-vs-import-time-null {len(diff)} {diff[:3]} "
              f"collected-same {r.get('collected') == ref['collected']}")
    ctx.save("floor-null.json", {"ref_wall": ref["wall"], **{k: v for k, v in res.items()}})
    log_tree(ctx, "after null")


# -------------------------------------------------------------------------------------------- agree
def phase_agree(ctx, variants, resume=False):
    """Every sampled mutant on its S2 selection, suite order, no stop at the first failure, per variant."""
    log_tree(ctx, "before agree " + ",".join(variants))
    jobs = jobs_for(ctx)
    b = budget_for(ctx)
    prev = ctx.load("agree.json") if resume and ctx.has("agree.json") else {}
    save_lock = threading.Lock()

    def record(key, r):
        with save_lock:
            prev[key] = r
            ctx.save("agree.json", prev)

    def summary(v, mid, r):
        print(f"  {v} {mid} {r['status']} {r['wall']:.1f}s ready {r.get('ready_wall') or 0:.2f}s "
              f"ran {len(r.get('results', []))} failed {sum(1 for x in r.get('results', []) if not x['ok'])} "
              f"probe {r.get('probe_hits')}", flush=True)

    for v in variants:
        todo = [(mid, mod, order) for mid, mod, order in jobs if f"{mid}|{v}" not in prev]
        empty = [(mid, mod, order) for mid, mod, order in todo if not order]
        for mid, _, _ in empty:
            record(f"{mid}|{v}", {"status": "no-coverage", "wall": 0.0, "variant": v})
        todo = [j for j in todo if j[2]]
        if v in ("F", "Fc"):
            def one(job, v=v):
                mid, mod, order = job
                r = ctx.run_once(v, f"{v}:{mid}", files_collect(ctx, {tfile(n) for n in order}), order=order,
                                 mutant={"id": mid, "module": mod}, budget=b)
                summary(v, mid, r)
                record(f"{mid}|{v}", r)
            with ThreadPoolExecutor(ctx.pool) as ex:
                list(ex.map(one, todo))
        else:
            # R: `pool` long-lived workers, each serving a seeded-shuffled share of the mutants, so a mutant's
            # predecessors in its interpreter are arbitrary. Each worker ends with a whole-suite null canary.
            rnd = random.Random(ctx.p["seed"])
            rnd.shuffle(todo)
            shares = [todo[i::ctx.pool] for i in range(ctx.pool)]
            canaries = {}

            def serve(i):
                w = RWorker(ctx, i)
                warm = w.run(f"R{i}-warmup", full_collect(ctx), order=[], budget=b)
                for k, (mid, mod, order) in enumerate(shares[i]):
                    r = w.run(f"R:{mid}", files_collect(ctx, {tfile(n) for n in order}), order=order,
                              mutant={"id": mid, "module": mod}, budget=b)
                    r["boot"] = w.boot["wall"]
                    r["warmup_wall"] = warm["wall"]
                    summary("R", mid, r)
                    record(f"{mid}|R", r)
                c = w.run(f"R{i}-canary", full_collect(ctx), budget=b)
                canaries[i] = {"wall": c["wall"], "status": c["status"], "served": w.served,
                               "restarts": w.restarts, "outcomes": outcomes(c), "collected": c.get("collected"),
                               "mem": c.get("mem"), "kept_new_n": c.get("kept_new_n"), "threads": c.get("threads")}
                w.close()

            with ThreadPoolExecutor(ctx.pool) as ex:
                list(ex.map(serve, range(ctx.pool)))
            ref = base_null(ctx)
            refo = outcomes(ref)
            for i, c in canaries.items():
                diff = sorted(n for n in set(c["outcomes"]) | set(refo) if c["outcomes"].get(n) != refo.get(n))
                c["diff_vs_ref"] = diff
                c["collected_same"] = c["collected"] == ref["collected"]
                del c["outcomes"], c["collected"]
                print(f"  R{i} canary after {c['served']} mutants ({c['restarts']} restarts): {c['status']} "
                      f"diff vs null {len(diff)} {diff[:3]} collected-same {c['collected_same']} mem {c['mem']}")
            ctx.save("canary.json", canaries)
    log_tree(ctx, "after agree " + ",".join(variants))


def phase_retime(ctx):
    """VER-8: every timed-out agree run is re-run alone, same variant, twice the budget. The re-run decides."""
    agree = ctx.load("agree.json")
    jobs = {mid: (mod, order) for mid, mod, order in jobs_for(ctx)}
    todo = [k for k, r in agree.items() if r["status"] == "timeout"]
    for k in todo:
        mid, v = k.split("|")
        mod, order = jobs[mid]
        args = (f"retime-{v}:{mid}", files_collect(ctx, {tfile(n) for n in order}))
        kw = dict(order=order, mutant={"id": mid, "module": mod}, budget=budget_for(ctx, 2))
        if v == "R":
            w = RWorker(ctx, 99)
            w.run("retime-warmup", full_collect(ctx), order=[], budget=budget_for(ctx))
            r = w.run(*args, **kw)
            w.close()
        else:
            r = ctx.run_once(v, *args, **kw)
        r["first"] = {"status": agree[k]["status"], "wall": agree[k]["wall"]}
        agree[k] = r
        print(f"  retime {k}: {r['status']} {r['wall']:.1f}s", flush=True)
        ctx.save("agree.json", agree)
    print(f"retimed {len(todo)}")


# ------------------------------------------------------------------------------------------- timing
def phase_timing(ctx, k=12, pool=2):
    """Quiet machine: a seeded subset, stop at the first failure (the real path), F / Fc / R interleaved.
    Each of `pool` threads owns one R worker (booted and warmed up before timing starts)."""
    jobs = jobs_for(ctx)
    jobs = [j for j in jobs if j[2]]
    sub = sorted(random.Random(ctx.p["seed"] + 1).sample(jobs, min(k, len(jobs))))
    b = budget_for(ctx, 2)
    work = [(j, v) for j in sub for v in VARIANTS]
    shares = [work[i::pool] for i in range(pool)]
    out = {}

    def thread(i):
        w = RWorker(ctx, i)
        warm = w.run(f"T{i}-warmup", full_collect(ctx), order=[], budget=b)
        boot = {"boot": w.boot["wall"], "warmup": warm["wall"]}
        for (mid, mod, order), v in shares[i]:
            args = (f"timing-{v}:{mid}", files_collect(ctx, {tfile(n) for n in order}))
            kw = dict(order=order, stop_first=True, mutant={"id": mid, "module": mod}, budget=b)
            r = w.run(*args, **kw) if v == "R" else ctx.run_once(v, *args, **kw)
            r["selected"] = len(order)
            out[f"{mid}|{v}"] = r
            print(f"  timing {v:2} {mid} {r['status']} wall {r['wall']:.2f}s ready {r.get('ready_wall') or 0:.2f}s "
                  f"cpu {r.get('cpu_total') or 0:.2f}s ran {len(r.get('results', []))}", flush=True)
        w.close()
        return boot

    with ThreadPoolExecutor(pool) as ex:
        boots = list(ex.map(thread, range(pool)))
    ctx.save("timing.json", {"subset": [j[0] for j in sub], "pool": pool, "runs": out, "r_boot": boots})


# --------------------------------------------------------------------------------------- importtime
def phase_importtime(ctx):
    """Where F's start-up goes: -X importtime of a no-test whole-suite collection, F and Fc (warm), self time
    grouped by origin: stdlib, third-party, project package, tests/conftests, lysis."""
    out = {}
    for v in ("F", "Fc"):
        d = ctx.newdir("it-" + v)
        sp, o = ctx.spec(d, full_collect(ctx) + ["-s"], [], False, None)   # -s: pytest captures fd 2 while collecting
        pr = subprocess.run(ctx.interp(v) + ["-X", "importtime", str(WORKER), "once", str(sp)], cwd=ctx.proj,
                            env=ctx.env(str(d)), capture_output=True, text=True, encoding="utf-8", errors="replace")
        rows = []
        for line in pr.stderr.splitlines():
            if line.startswith("import time:") and "self [us]" not in line:
                a, _, name = line.split("|", 2)
                rows.append((name.strip(), int(a.split(":")[1])))
        r = json.load(open(o, encoding="utf-8"))
        sys_mods = json.loads(subprocess.run(
            [ctx.py, "-c", "import sys,json;print(json.dumps(sorted(sys.stdlib_module_names)))"],
            capture_output=True, text=True).stdout)
        tgt = tuple(ctx.p["targets"])
        groups = Counter()
        for name, us in rows:
            top = name.split(".")[0]
            if top in sys_mods:
                g = "stdlib"
            elif top in tgt:
                g = "project"
            elif top in ("lysis_spike",):
                g = "lysis"
            elif top.startswith("test") or top == "conftest":
                g = "tests"
            elif top in ("pytest", "_pytest", "pluggy", "iniconfig", "packaging", "pygments", "colorama"):
                g = "pytest"
            else:
                g = "third-party"
            groups[g] += us
        out[v] = {"groups_ms": {g: round(us / 1000) for g, us in groups.most_common()},
                  "n_modules": len(rows), "marks": r["marks"], "cpu_total": r["cpu_total"],
                  "top": sorted(rows, key=lambda x: -x[1])[:15]}
        print(f"  {v}: {len(rows)} imports; self time by origin (ms) {out[v]['groups_ms']}; marks {r['marks']}")
        shutil.rmtree(d, ignore_errors=True)
    ctx.save("importtime.json", out)


# ------------------------------------------------------------------------------------------ analyze
def phase_analyze(ctx):
    null = base_null(ctx)
    truth = ctx.load("truth.json")
    agree = ctx.load("agree.json")
    sel = ctx.load("select.json")
    ids = ctx.load("sample.json")
    rows = {}
    for mid in ids:
        files = {tfile(n) for n in sel[mid]["s2"]}
        row = {"G": verdict(truth[mid], null)[0]}
        for v in VARIANTS:
            r = agree.get(f"{mid}|{v}")
            if r is None:
                continue
            if r["status"] == "no-coverage":
                row[v] = "no coverage"
                continue
            row[v] = verdict(r, null, files)[0]
            row[v + "_out"] = outcomes(r)
            row[v + "_coll"] = sorted(r.get("collected", []))
            row[v + "_probe"] = r.get("probe_hits")
            row[v + "_wall"] = r["wall"]
            row[v + "_ready"] = r.get("ready_wall")
            row[v + "_serve_n"] = r.get("serve_n")
        rows[mid] = row
    rep = {"n": len(rows), "G": dict(Counter(r["G"] for r in rows.values()))}
    for v in VARIANTS:
        rep[v] = dict(Counter(r.get(v) for r in rows.values()))
    for a, b in (("Fc", "F"), ("R", "F")):
        both = [r for r in rows.values() if a in r and b in r and r[a] != "no coverage"]
        vd = [k for k, r in rows.items() if a in r and b in r and r[a] != r[b]]
        od = [k for k, r in rows.items() if a + "_out" in r and b + "_out" in r and r[a + "_out"] != r[b + "_out"]]
        cd = [k for k, r in rows.items() if a + "_coll" in r and b + "_coll" in r and r[a + "_coll"] != r[b + "_coll"]]
        pd = [k for k, r in rows.items() if a + "_probe" in r and b + "_probe" in r and r[a + "_probe"] != r[b + "_probe"]]
        rep[f"{a}_vs_{b}"] = {"compared": len(both), "verdict_diff": vd, "outcome_diff": od, "collected_diff": cd,
                              "probe_diff": pd}
        print(f"  {a} vs {b}: verdict {len(both) - len(vd)}/{len(both)} equal, outcome vectors differ {len(od)}, "
              f"collected differ {len(cd)}, probe hits differ {len(pd)}  {vd[:3]}")
    gd = [k for k, r in rows.items() if "F" in r and (r["F"] in DETECTED) != (r["G"] in DETECTED)
          and r["F"] != "no coverage"]
    rep["F_vs_G_detection_diff"] = gd
    for v in VARIANTS:
        w = [r[v + "_wall"] for r in rows.values() if r.get(v + "_wall")]
        rd = [r[v + "_ready"] for r in rows.values() if r.get(v + "_ready")]
        if w:
            rep[v + "_wall_mean"] = round(st.mean(w), 2)
            rep[v + "_ready_median"] = round(st.median(rd), 2)
            print(f"  {v}: verdicts {rep[v]}; wall mean {st.mean(w):.1f}s (under load), ready median {st.median(rd):.2f}s")
    print(f"  G: {rep['G']}; F vs G detection differences {len(gd)} {gd[:4]}")
    if ctx.has("timing.json"):
        t = ctx.load("timing.json")
        rep["timing"] = {}
        for v in VARIANTS:
            rs = [r for k, r in t["runs"].items() if k.endswith("|" + v) and r["status"] == "ok"]
            if not rs:
                continue
            m = {"n": len(rs), "wall_mean": round(st.mean(r["wall"] for r in rs), 3),
                 "wall_median": round(st.median(r["wall"] for r in rs), 3),
                 "ready_median": round(st.median(r["ready_wall"] for r in rs), 3),
                 "cpu_mean": round(st.mean(r["cpu_total"] for r in rs), 3),
                 "loop_median": round(st.median(r["marks"]["loop_done"][0] - r["marks"]["ready"][0] for r in rs), 3)}
            for mk in ("sessionstart", "collection", "ready"):
                m[mk + "_median"] = round(st.median(r["marks"][mk][0] + r.get("startup", 0) for r in rs), 3)
            if v != "F":
                m["startup_median"] = round(st.median(r.get("startup", 0) for r in rs), 3)
            else:
                m["startup_median"] = round(st.median(r["startup"] for r in rs), 3)
            rep["timing"][v] = m
            print(f"  timing {v:2}: {m}")
        tv = {}
        for k, r in t["runs"].items():
            mid, v = k.split("|")
            files = {tfile(n) for n in sel[mid]["s2"]}
            tv.setdefault(mid, {})[v] = verdict(r, null, files)[0]
        rep["timing_verdicts_equal"] = sum(1 for x in tv.values() if len(set(x.values())) == 1)
        rep["timing_verdicts_n"] = len(tv)
        print(f"  timing verdicts equal across F/Fc/R: {rep['timing_verdicts_equal']}/{len(tv)}")
    rows_small = {k: {kk: vv for kk, vv in r.items() if not kk.endswith(("_out", "_coll"))} for k, r in rows.items()}
    ctx.save("analysis.json", {"report": rep, "rows": rows_small})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--phase", required=True)
    ap.add_argument("--pool", type=int, default=4)
    ap.add_argument("--variants", default="F,Fc,R")
    ap.add_argument("--k", type=int, default=12)
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    ctx = Ctx(a.project, a.pool)
    for ph in a.phase.split(","):
        t = time.perf_counter()
        print(f"--- {a.project}: {ph}", flush=True)
        {"warm": lambda: phase_warm(ctx), "null": lambda: phase_null(ctx),
         "agree": lambda: phase_agree(ctx, a.variants.split(","), a.resume), "retime": lambda: phase_retime(ctx),
         "timing": lambda: phase_timing(ctx, a.k, a.pool), "importtime": lambda: phase_importtime(ctx),
         "analyze": lambda: phase_analyze(ctx)}[ph]()
        print(f"--- {a.project}: {ph} done in {time.perf_counter() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
