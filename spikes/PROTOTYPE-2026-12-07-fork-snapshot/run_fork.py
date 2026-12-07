"""PROTOTYPE (throwaway) - lysis fork-snapshot spike supervisor (Linux, in Docker).

Question: after PERF-7's test selection, interpreter start-up, imports and collection are the floor of an
import-time mutant on the fresh-import path (3-9 s on Windows). Can a POSIX fork server (EXE-1's optional
accelerator) take that floor away without changing a verdict? The zygote runs the same start-up as a fresh worker
and pauses at the latest point that is still identical for every mutant of a module: the first import of the
mutated module, or the start of collection if that comes first. Each mutant is a fork of it.

Per sampled import-time mutant (the import-time spike's Windows sample, same mutant ids), on its S2 (binding-reach)
selection in suite order:
  F   fresh interpreter (today's fresh-import path)
  Z   fork of a SHALLOW zygote (fork point: start of collection, or the module's import if a conftest or plugin
      imports it earlier); the child collects only the selected files, like F. Inherited output made private (priv)
  Zd  fork of a DEEP zygote (fork point: the module's first import during a whole-suite collection, or the start
      of the test loop); the child skips unselected files in the rest of collection (pytest_ignore_collect)
  Zn  (ablation, --zn) Z with nothing made private (a naive fork server)
agree   F, Z (, Zn) without stopping at the first failure: per-test outcome vectors, collected sets, probe hits,
        verdicts; then VER-3: each kill confirmed by a no-mutant run of the prefix up to the killer, fresh and forked
timing  F and Z stopping at the first failure (the real path), on a quiet machine at low parallelism

Phases: map null reach sample select zygotes agree timing analyze
  docker exec -u runner lysis-fork sh /src/docker/run.sh /work/fs/venv-mit/bin/python -B run_fork.py --project mit --phase map,null
"""
import argparse
import ast
import hashlib
import json
import os
import queue
import random
import shutil
import signal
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

BASE = Path("/work/fs")
RESULTS = Path(os.environ.get("LYSIS_RESULTS", HERE / "results"))
WORKER = str(HERE / "lysis_spike" / "worker.py")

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
DETECTED = {"killed", "killed (collection)", "unviable", "timeout", "crashed"}


def _match(name, prefixes):
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def norm(p):
    return os.path.normcase(os.path.abspath(p))


def tfile(nid):
    return nid.split("::")[0]


def read_result(d, status):
    out = d / "out.json"
    if status == "ok":
        try:
            return json.load(open(out, encoding="utf-8")), "ok"
        except Exception:  # noqa: BLE001 - spike
            return {"log_tail": (d / "log.txt").read_text(encoding="utf-8", errors="replace")[-1500:]}, "crashed"
    return {}, status


class Zygote:
    """Client side of one zygote: a worker paused at its fork point, serving one fork per request."""

    def __init__(self, ctx, module, deep=False):
        self.ctx = ctx
        self.module = module
        self.deep = deep
        self.d = ctx.newdir(("zygd-" if deep else "zyg-") + (module or "shared"))
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        spec = ctx.spec(ctx.full_collect(), None, False, None, self.d / "never.json")
        spec.update(zygote_module=module, zlog=str(self.d / "log.txt"), deep=deep)
        (self.d / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        self.t0 = time.perf_counter()
        self.log = open(self.d / "log.txt", "w", encoding="utf-8", errors="replace")
        self.p = subprocess.Popen([ctx.py, "-B", "-P", WORKER, str(self.d / "spec.json"), "--zygote", str(r1), str(w2)],
                                  cwd=ctx.proj, env=ctx.env(str(self.d)), stdout=self.log, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, pass_fds=(r1, w2), start_new_session=True)
        os.close(r1)
        os.close(w2)
        self.w = w1
        self.rf = os.fdopen(r2, "rb")
        self.wlock = threading.Lock()
        self.waiters = {}
        self.ready = None
        self.ready_ev = threading.Event()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for line in self.rf:
            msg = json.loads(line)
            if "ready" in msg:
                self.ready = msg
                self.ready_wall = time.perf_counter() - self.t0
                self.ready_ev.set()
                continue
            q = self.waiters.get(msg.get("key"))
            if q is not None:
                q.put(msg)
        self.ready_ev.set()

    def wait_ready(self, timeout=900):
        self.ready_ev.wait(timeout)
        if not self.ready or not self.ready.get("ready"):
            raise RuntimeError(f"zygote {self.module} not ready: {self.ready} "
                               f"{(self.d / 'log.txt').read_text(errors='replace')[-800:]}")
        return self.ready["ready"]

    def request(self, tag, rspec, budget, priv=True):
        key = hashlib.sha1(f"{tag}|{time.time_ns()}".encode()).hexdigest()[:12]
        d = self.ctx.newdir("z")
        rspec = dict(rspec, out=str(d / "out.json"), tmp=str(d), log=str(d / "log.txt"))
        q = queue.Queue()
        self.waiters[key] = q
        t0 = time.perf_counter()
        with self.wlock:
            os.write(self.w, (json.dumps({"key": key, "spec": rspec, "priv": priv}) + "\n").encode())
        m1 = q.get(timeout=120)
        pid = m1["pid"]
        status = "ok"
        try:
            m2 = q.get(timeout=budget)
        except queue.Empty:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            m2 = q.get(timeout=120)
            status = "timeout"
        wall = time.perf_counter() - t0
        del self.waiters[key]
        if status == "ok" and m2["exit"] != 0:
            status = "crashed"
        r, status = read_result(d, status)
        r.update(status=status, rc=m2.get("exit"), wall=wall, tag=tag, fork_ms=m1.get("fork_ms"), zygote=self.module,
                 deep=self.deep)
        shutil.rmtree(d, ignore_errors=True)
        return r

    def close(self):
        try:
            os.close(self.w)
        except OSError:
            pass
        try:
            self.p.wait(timeout=600)
        except subprocess.TimeoutExpired:
            os.killpg(self.p.pid, signal.SIGKILL)
        self.log.close()


class Ctx:
    def __init__(self, name, pool):
        self.name = name
        self.p = PROJECTS[name]
        self.proj = str(BASE / "clones" / self.p["dir"])
        self.py = str(BASE / f"venv-{name}" / "bin" / "python")
        self.res = RESULTS / name
        self.res.mkdir(parents=True, exist_ok=True)
        self.tmp = BASE / "scratch" / "tmp" / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.pool = pool
        self.n = 0
        self.nlock = threading.Lock()
        self.zygotes = {}
        self.zlock = threading.Lock()
        self.zstats = {}

    # -- files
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

    def newdir(self, tag):
        with self.nlock:
            self.n += 1
            n = self.n
        h = hashlib.sha1(f"{tag}|{time.time_ns()}|{n}".encode()).hexdigest()[:10]
        d = self.tmp / f"{tag[:20].replace('/', '_')}-{h}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def env(self, tmpdir):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith("PYTHON") and k not in ("DATEUTIL_MAY_CHANGE_TZ", "VIRTUAL_ENV", "LYSIS_RESULTS")}
        e.update(PYTHONHASHSEED="0", TMPDIR=tmpdir, PYTHONIOENCODING="utf-8")
        return e

    def spec(self, collect, order, stop_first, mutant, out, reach=False):
        return {"project": self.proj, "src": self.p["src"], "targets": self.p["targets"], "collect": collect,
                "order": order, "stop_first": stop_first, "mutant": mutant, "reach": reach, "out": str(out)}

    def full_collect(self):
        return self.p["paths"] + self.p["opts"]

    def files_collect(self, files):
        return sorted(files) + self.p["opts"]

    # -- a fresh interpreter (F)
    def run(self, tag, collect, order=None, stop_first=False, mutant=None, reach=False, budget=600):
        d = self.newdir(tag.split(":")[0])
        spec = self.spec(collect, order, stop_first, mutant, d / "out.json", reach)
        (d / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        t0 = time.perf_counter()
        log = open(d / "log.txt", "w", encoding="utf-8", errors="replace")
        pr = subprocess.Popen([self.py, "-B", "-P", WORKER, str(d / "spec.json")], cwd=self.proj, env=self.env(str(d)),
                              stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        status = "ok"
        try:
            rc = pr.wait(timeout=budget)
        except subprocess.TimeoutExpired:
            os.killpg(pr.pid, signal.SIGKILL)
            pr.wait()
            rc = None
            status = "timeout"
        wall = time.perf_counter() - t0
        log.close()
        r, status = read_result(d, status)
        r.update(status=status, rc=rc, wall=wall, tag=tag)
        shutil.rmtree(d, ignore_errors=True)
        return r

    # -- zygotes (Z)
    def zygote(self, module, deep=False):
        """The zygote that serves `module`: the shared one (forks at collection) unless the module is already
        imported there, then one paused at the module's own first import. Deep: always one per module."""
        with self.zlock:
            if deep:
                if ("deep", module) not in self.zygotes:
                    self.zygotes[("deep", module)] = self._start(module, True)
                return self.zygotes[("deep", module)]
            if None not in self.zygotes:
                self.zygotes[None] = self._start(None)
            shared = self.zygotes[None]
            if module is None or module not in shared.ready["ready"]["targets_loaded"]:
                return shared
            if module not in self.zygotes:
                self.zygotes[module] = self._start(module)
            return self.zygotes[module]

    def _start(self, module, deep=False):
        z = Zygote(self, module, deep)
        info = z.wait_ready()
        self.zstats[("deep:" if deep else "") + (module or "")] = {"ready_wall": z.ready_wall, **info}
        print(f"  {'deep ' if deep else ''}zygote {module or '(shared)'}: fork point {info['point']} after {z.ready_wall:.2f}s "
              f"(in-process {info['t']:.2f}s), threads {info['threads']}, capture {info['capture']}, "
              f"rss {info['rss_kb'] // 1024} MB, {len(info['targets_loaded'])} target modules loaded", flush=True)
        return z

    def all_files(self):
        if not hasattr(self, "_all_files"):
            self._all_files = sorted({tfile(n) for n in self.load("null.json")["null1"]["collected"]})
        return self._all_files

    def zrun(self, tag, files, order, stop_first, mutant, budget, priv=True, deep=False, module=None):
        z = self.zygote(module or (mutant["module"] if mutant else None), deep)
        return z.request(tag, {"collect_files": sorted(files) if files is not None else None, "order": order,
                               "stop_first": stop_first, "mutant": mutant,
                               "all_files": self.all_files() if deep else None}, budget, priv)

    def close_zygotes(self):
        for z in self.zygotes.values():
            z.close()
        self.zygotes = {}

    def pmap(self, fn, xs):
        with ThreadPoolExecutor(self.pool) as ex:
            return list(ex.map(fn, xs))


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
    print(f"{ctx.name}: {len(allm)} mutants {dict(c)}")


# --------------------------------------------------------------------------------------------- null
def outcomes(r):
    return {x["nid"]: x["ok"] for x in r.get("results", [])}


def phase_null(ctx):
    """Two fresh suite-order null runs (flakiness, collection stability) and one forked from the shared zygote."""
    log_tree(ctx, "before null")
    n1, n2 = ctx.pmap(lambda t: ctx.run(t, ctx.full_collect(), budget=1800), ["null1", "null2"])
    nz = ctx.zrun("nullz", None, None, False, None, 1800)
    for n in (n1, n2, nz):
        fails = [r["nid"] for r in n.get("results", []) if not r["ok"]]
        print(f"{n['tag']}: {n['status']} wall {n['wall']:.1f}s ready {n.get('ready', 0):.1f}s "
              f"tests {len(n.get('results', []))} failed {len(fails)} {fails[:3]} "
              f"collect_errors {len(n.get('collect_errors', []))}")
    o1, o2, oz = outcomes(n1), outcomes(n2), outcomes(nz)
    ctx.save("null.json", {"null1": n1, "null2": n2, "nullz": nz,
                           "flaky_suite_order": sorted(k for k in o1 if o1[k] != o2.get(k)),
                           "zygote_differs": sorted(k for k in set(o1) | set(oz) if o1.get(k) != oz.get(k)),
                           "collected_same": n1["collected"] == n2["collected"] == nz["collected"],
                           "zstats": ctx.zstats})
    print(f"flaky (fresh vs fresh): {sum(1 for k in o1 if o1[k] != o2.get(k))}; "
          f"zygote vs fresh outcome differences: {sum(1 for k in set(o1) | set(oz) if o1.get(k) != oz.get(k))}; "
          f"collected same: {n1['collected'] == n2['collected'] == nz['collected']}")
    log_tree(ctx, "after null")


# -------------------------------------------------------------------------------------------- reach
def phase_reach(ctx):
    r = ctx.run("reach", ctx.full_collect(), reach=True, budget=3600)
    fails = [x["nid"] for x in r.get("results", []) if not x["ok"]]
    print(f"reach: {r['status']} wall {r['wall']:.1f}s tests {len(r.get('results', []))} failed {len(fails)} "
          f"codes {len(r['reach']['codes'])} contexts {len(r['reach']['ctx'])}")
    r["failed"] = fails
    ctx.save("reach.json", r)


# ------------------------------------------------------------------------------------------- sample
def phase_sample(ctx):
    """The import-time spike's Windows sample (content-based ids: same mutants)."""
    win = json.load(open(ctx.res / "win" / "sample.json", encoding="utf-8"))
    mb = mutants_by_id(ctx)
    have = [i for i in win if i in mb and mb[i]["region"] == "import-time"]
    ctx.save("sample.json", have)
    print(f"sample: {len(have)} of {len(win)} Windows sample ids found; "
          f"by kind {dict(Counter(mb[i]['kind'] for i in have))}")


def mutants_by_id(ctx):
    return {m["id"]: m for m in ctx.load("mutants.json")}


def budget_for(ctx, k=3):
    w = ctx.load("null.json")["null1"]["wall"]
    return max(k * w, w + 90)


# ------------------------------------------------------------------------------------------- select
def _units_of(path, cache):
    if path not in cache:
        try:
            cache[path] = importsel.module_units(ast.parse(Path(path).read_text(encoding="utf-8")).body)
        except Exception:  # noqa: BLE001
            cache[path] = []
    return cache[path]


def phase_select(ctx):
    """S2 (binding reach), unchanged from the import-time spike."""
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    null = ctx.load("null.json")["null1"]
    reach = ctx.load("reach.json")["reach"]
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
            if ctxs.get("test:" + n, set()) & match or (fix_hit and fix_hit & set(closure_of.get(n, []))):
                sel.add(n)
        s2 = set(tests) if pre_hit else sel
        out[mid] = {"pre_fallback": pre_hit, "s2": sorted(s2), "bstar_size": len(bstar)}
    ctx.save("select.json", out)
    sizes = [len(v["s2"]) for v in out.values()]
    print(f"select: mean S2 {sum(sizes) / len(sizes):.0f} of {len(tests)} tests "
          f"({100 * sum(sizes) / len(sizes) / len(tests):.0f}%), empty {sizes.count(0)}, "
          f"pre fallbacks {sum(v['pre_fallback'] for v in out.values())}")


def suite_order(ctx, tests):
    pos = {n: i for i, n in enumerate(ctx.load("null.json")["null1"]["collected"])}
    return sorted(tests, key=lambda n: pos[n])


# ------------------------------------------------------------------------------------------ zygotes
def phase_zygotes(ctx):
    """Start every zygote the sample needs (no request): fork points, start-up cost, state at the fork point."""
    mb = mutants_by_id(ctx)
    mods = sorted({mb[i]["module"] for i in ctx.load("sample.json")})
    ctx.zygote(None)
    for m in mods:
        ctx.zygote(m)
    for m in mods:
        ctx.zygote(m, deep=True)
    allit = sorted({m["module"] for m in ctx.load("mutants.json") if m["region"] == "import-time"})
    shared = ctx.zstats[""]
    out = {"zstats": ctx.zstats, "modules_sampled": mods, "modules_with_import_time_mutants": allit,
           "need_own_zygote": sorted(m for m in allit if m in shared["targets_loaded"])}
    ctx.close_zygotes()
    ctx.save("zygotes.json", out)
    print(f"zygotes: {len(out['need_own_zygote'])} of {len(allit)} modules with import-time mutants are imported "
          f"before collection and need their own zygote")


# -------------------------------------------------------------------------------------------- agree
def phase_agree(ctx, zn=False, resume=False):
    log_tree(ctx, "before agree")
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    sel = ctx.load("select.json")
    null = ctx.load("null.json")["null1"]
    b = budget_for(ctx)
    prev = ctx.load("agree.json") if resume and ctx.has("agree.json") else {}
    variants = ["F", "Z", "Zd"] + (["Zn"] if zn else [])
    jobs = [(mid, v) for mid in ids for v in variants if f"{mid}|{v}" not in prev and sel[mid]["s2"]]
    random.Random(ctx.p["seed"]).shuffle(jobs)      # interleave F and Z under the same load

    def one(job):
        mid, v = job
        m = mb[mid]
        mut = {"id": mid, "module": m["module"]}
        order = suite_order(ctx, sel[mid]["s2"])
        files = {tfile(n) for n in order}
        if v == "F":
            r = ctx.run(f"F:{mid}", ctx.files_collect(files), order=order, mutant=mut, budget=b)
        else:
            r = ctx.zrun(f"{v}:{mid}", files, order, False, mut, b, priv=(v != "Zn"), deep=(v == "Zd"))
        print(f"  {v:2} {mid} {m['module']}:{m['line']} {r['status']} {r['wall']:.1f}s ready {r.get('ready', 0):.2f}s "
              f"ran {len(r.get('results', []))} failed {sum(1 for x in r.get('results', []) if not x['ok'])} "
              f"probe {r.get('probe_hits')}", flush=True)
        return f"{mid}|{v}", r

    for k, r in ctx.pmap(one, jobs):
        prev[k] = r
        ctx.save("agree.json", prev)

    # VER-3: the first killer (first failing test that passes in the null run) confirmed by a no-mutant run of the
    # prefix up to and including it, in a fresh interpreter (Fc) and in a fork (Zc) of the same zygote
    null_pass = {r["nid"] for r in null["results"] if r["ok"]}
    conf = ctx.load("confirm.json") if resume and ctx.has("confirm.json") else {}
    cjobs = []
    for mid in ids:
        r = prev.get(f"{mid}|F")
        if not r or r["status"] != "ok":
            continue
        killer = next((x["nid"] for x in r["results"] if not x["ok"] and x["nid"] in null_pass), None)
        if killer is None:
            continue
        order = suite_order(ctx, sel[mid]["s2"])
        prefix = order[:order.index(killer) + 1]
        for v in ("Fc", "Zc", "Zdc"):
            if f"{mid}|{v}" not in conf:
                cjobs.append((mid, v, prefix, killer))

    def cone(job):
        mid, v, prefix, killer = job
        files = {tfile(n) for n in suite_order(ctx, sel[mid]["s2"])}
        if v == "Fc":
            r = ctx.run(f"Fc:{mid}", ctx.files_collect(files), order=prefix, budget=b)
        else:
            r = ctx.zrun(f"{v}:{mid}", files, prefix, False, None, b, deep=(v == "Zdc"), module=mb[mid]["module"])
        killer_ok = next((x["ok"] for x in r.get("results", []) if x["nid"] == killer), None)
        return f"{mid}|{v}", {"status": r["status"], "wall": r["wall"], "ready": r.get("ready"), "len": len(prefix),
                              "killer": killer, "killer_ok": killer_ok,
                              "failed": [x["nid"] for x in r.get("results", []) if not x["ok"]]}

    for k, r in ctx.pmap(cone, cjobs):
        conf[k] = r
        ctx.save("confirm.json", conf)
    ctx.save("zstats-agree.json", ctx.zstats)
    ctx.close_zygotes()
    log_tree(ctx, "after agree")


def phase_retime(ctx):
    """VER-8: re-run every timed-out agree run one at a time (pool 1) with twice the budget, once nothing else
    runs. The first result is kept under "first"; the re-run decides."""
    mb = mutants_by_id(ctx)
    sel = ctx.load("select.json")
    ag = ctx.load("agree.json")
    b = 2 * budget_for(ctx)
    todo = [k for k, r in ag.items() if r["status"] == "timeout"]
    for k in todo:
        mid, v = k.split("|")
        mut = {"id": mid, "module": mb[mid]["module"]}
        order = suite_order(ctx, sel[mid]["s2"])
        files = {tfile(n) for n in order}
        if v == "F":
            r = ctx.run(f"rF:{mid}", ctx.files_collect(files), order=order, mutant=mut, budget=b)
        else:
            r = ctx.zrun(f"r{v}:{mid}", files, order, False, mut, b, priv=(v != "Zn"), deep=(v == "Zd"))
        r["first"] = {"status": ag[k]["status"], "wall": ag[k]["wall"]}
        ag[k] = r
        ctx.save("agree.json", ag)
        print(f"  retime {k}: {r['first']['status']} {r['first']['wall']:.0f}s -> {r['status']} {r['wall']:.0f}s", flush=True)
    ctx.close_zygotes()
    print(f"retimed {len(todo)}")


def verdict(r, null, files):
    """VER-1 verdict against the fresh suite-order null run restricted to the collected files."""
    if r["status"] == "timeout":
        return "timeout", ""
    if r["status"] != "ok":
        return "crashed", r.get("log_tail", "")[-200:]
    if r.get("collect_errors"):
        return "unviable", r["collect_errors"][0][:200]
    null_pass = {x["nid"] for x in null["results"] if x["ok"]}
    fails = [x for x in r["results"] if not x["ok"] and x["nid"] in null_pass]   # not tests failing with no mutant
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


# ------------------------------------------------------------------------------------------- timing
def phase_timing(ctx, k=12, pool=2):
    """The real path on a quiet machine: F and Z stopping at the first failure, interleaved per mutant, at low
    parallelism. Zygote start-up is measured separately (zygotes are started before the clock runs)."""
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    sel = ctx.load("select.json")
    sub = sorted(random.Random(ctx.p["seed"] + 1).sample([i for i in ids if sel[i]["s2"]], min(k, len(ids))))
    b = 2 * budget_for(ctx)
    for mid in sub:                                    # start the zygotes first (their cost is reported apart)
        ctx.zygote(mb[mid]["module"])
        ctx.zygote(mb[mid]["module"], deep=True)
    jobs = [(mid, v) for mid in sub for v in ("F", "Z", "Zd")]

    def one(job):
        mid, v = job
        m = mb[mid]
        mut = {"id": mid, "module": m["module"]}
        order = suite_order(ctx, sel[mid]["s2"])
        files = {tfile(n) for n in order}
        if v == "F":
            r = ctx.run(f"tF:{mid}", ctx.files_collect(files), order=order, stop_first=True, mutant=mut, budget=b)
        else:
            r = ctx.zrun(f"t{v}:{mid}", files, order, True, mut, b, deep=(v == "Zd"))
        print(f"  timing {v} {mid} {r['status']} {r['wall']:.2f}s ready {r.get('ready', 0):.2f}s "
              f"ran {len(r.get('results', []))}", flush=True)
        return job, r

    out = {}
    with ThreadPoolExecutor(pool) as ex:
        for (mid, v), r in ex.map(one, jobs):
            out[f"{mid}|{v}"] = r
    ctx.save("timing.json", {"subset": sub, "pool": pool, "runs": out, "zstats": ctx.zstats})
    ctx.close_zygotes()
    for v in ("F", "Z", "Zd"):
        w = [out[f"{m}|{v}"]["wall"] for m in sub]
        rd = [out[f"{m}|{v}"].get("ready", 0) for m in sub]
        print(f"{v}: mean wall {sum(w) / len(w):.2f}s, mean ready {sum(rd) / len(rd):.2f}s")


# ------------------------------------------------------------------------------------------ analyze
def phase_analyze(ctx):
    mb = mutants_by_id(ctx)
    ids = ctx.load("sample.json")
    nullf = ctx.load("null.json")
    null = nullf["null1"]
    sel = ctx.load("select.json")
    ag = ctx.load("agree.json")
    conf = ctx.load("confirm.json") if ctx.has("confirm.json") else {}
    win = json.load(open(ctx.res / "win" / "analysis.json", encoding="utf-8"))
    variants = [v for v in ("F", "Z", "Zd", "Zn") if any(k.endswith("|" + v) for k in ag)]
    rows = {}
    for mid in ids:
        m = mb[mid]
        sfiles = {tfile(n) for n in sel[mid]["s2"]}
        row = {"module": m["module"], "line": m["line"], "kind": m["kind"], "op": m["op"], "before": m["before"],
               "after": m["after"], "sel": len(sel[mid]["s2"]), "win_G": win.get(mid, {}).get("G"),
               "win_S2": win.get(mid, {}).get("S2")}
        if not sel[mid]["s2"]:
            for v in variants:
                row[v] = "no coverage"
            rows[mid] = row
            continue
        for v in variants:
            r = ag[f"{mid}|{v}"]
            files = sfiles | {tfile(n) for n in r.get("collected", [])}
            row[v], row[v + "_detail"] = verdict(r, null, files)
            row[v + "_wall"] = r["wall"]
            row[v + "_ready"] = r.get("ready")
            row[v + "_probe"] = r.get("probe_hits")
            row[v + "_point"] = (r.get("fork") or {}).get("point")
        f = ag[f"{mid}|F"]
        for v in variants[1:]:
            z = ag[f"{mid}|{v}"]
            of, oz = outcomes(f), outcomes(z)
            row[v + "_outcomes_equal"] = of == oz
            row[v + "_outcome_diffs"] = sorted(n for n in set(of) | set(oz) if of.get(n) != oz.get(n))[:10]
            row[v + "_collected_equal"] = (sorted(n for n in f.get("collected", []) if tfile(n) in sfiles) ==
                                           sorted(n for n in z.get("collected", []) if tfile(n) in sfiles))
            row[v + "_probe_equal"] = f.get("probe_hits") == z.get("probe_hits")
        for v in ("Fc", "Zc", "Zdc"):
            c = conf.get(f"{mid}|{v}")
            if c:
                row[v] = "confirmed" if c["killer_ok"] else ("suspect" if c["killer_ok"] is False else c["status"])
                row[v + "_wall"] = c["wall"]
        rows[mid] = row
    ctx.save("analysis.json", rows)

    def det(v):
        return v in DETECTED
    print(f"\n== {ctx.name}: {len(rows)} sampled import-time mutants; null {null['wall']:.1f}s "
          f"(ready {null['ready']:.1f}s); zygote null differs on {len(nullf['zygote_differs'])} tests")
    for v in variants:
        print(f"{v}: {dict(Counter(r[v] for r in rows.values()))}")
    for v in variants[1:]:
        have = [r for r in rows.values() if v + "_outcomes_equal" in r]
        print(f"{v} vs F: verdict equal {sum(1 for r in rows.values() if r[v] == r['F'])}/{len(rows)}, "
              f"detection equal {sum(1 for r in rows.values() if det(r[v]) == det(r['F']))}/{len(rows)}, "
              f"outcome vectors equal {sum(r[v + '_outcomes_equal'] for r in have)}/{len(have)}, "
              f"collected equal {sum(r[v + '_collected_equal'] for r in have)}/{len(have)}, "
              f"probe hits equal {sum(r[v + '_probe_equal'] for r in have)}/{len(have)}")
        for k, r in rows.items():
            if r[v] != r["F"] or not r.get(v + "_outcomes_equal", True):
                print(f"   DIFF {k} {r['module']}:{r['line']} F={r['F']} {v}={r[v]} diffs={r.get(v + '_outcome_diffs')}")
    print(f"F vs Windows G detection equal: "
          f"{sum(1 for r in rows.values() if r['win_G'] and det(r['F']) == det(r['win_G']))}/"
          f"{sum(1 for r in rows.values() if r['win_G'])}")
    cr = [r for r in rows.values() if "Fc" in r]
    print(f"VER-3 prefix confirmations: {len(cr)} kills; Fc {dict(Counter(r['Fc'] for r in cr))} "
          f"{sum(r['Fc_wall'] for r in cr):.0f}s; Zc {dict(Counter(r.get('Zc') for r in cr))} "
          f"{sum(r.get('Zc_wall', 0) for r in cr):.0f}s; Zdc {dict(Counter(r.get('Zdc') for r in cr))} "
          f"{sum(r.get('Zdc_wall', 0) for r in cr):.0f}s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--phase", required=True)
    ap.add_argument("--pool", type=int, default=6)
    ap.add_argument("--k", type=int, default=12)
    ap.add_argument("--zn", action="store_true")
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    ctx = Ctx(a.project, a.pool)
    try:
        for ph in a.phase.split(","):
            t = time.perf_counter()
            print(f"--- {a.project}: {ph}", flush=True)
            {"map": lambda: phase_map(ctx), "null": lambda: phase_null(ctx), "reach": lambda: phase_reach(ctx),
             "sample": lambda: phase_sample(ctx), "select": lambda: phase_select(ctx),
             "zygotes": lambda: phase_zygotes(ctx), "agree": lambda: phase_agree(ctx, a.zn, a.resume),
             "timing": lambda: phase_timing(ctx, a.k, a.pool), "retime": lambda: phase_retime(ctx), "analyze": lambda: phase_analyze(ctx)}[ph]()
            print(f"--- {a.project}: {ph} done in {time.perf_counter() - t:.0f}s", flush=True)
    finally:
        ctx.close_zygotes()


if __name__ == "__main__":
    main()
