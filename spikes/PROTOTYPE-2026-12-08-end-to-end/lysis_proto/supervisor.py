"""PROTOTYPE: the end-to-end pipeline (requirements §2): parse -> generate -> filter -> plan -> route ->
warm / fresh -> verdict audit -> reports. Writes every intermediate result to results/<project>/.
"""
import json
import os
import queue
import random
import shutil
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, mutate, plan, procs, macos
from .plugin import kill_class

DETECTED = {"killed (assertion)", "killed (exception)", "killed (collection)", "unviable", "timeout"}


def jdump(path, obj):
    Path(path).write_text(json.dumps(obj, indent=1, default=str))


class Slots:
    """Per-thread slot numbers: each concurrent worker gets its own TMPDIR."""

    def __init__(self, prefix):
        self.local, self.n, self.lock, self.prefix = threading.local(), 0, threading.Lock(), prefix

    def get(self):
        if not hasattr(self.local, "slot"):
            with self.lock:
                self.n += 1
                self.local.slot = f"{self.prefix}{self.n}"
        return self.local.slot


class Pipeline:
    def __init__(self, name, sample=None, seed=1, warm_workers=4, fresh_workers=4, survivor_rate=0.25, rules="v15"):
        self.rules = rules
        self.p = config.project(name)
        self.pj = config.to_json(self.p)
        self.res = self.p["results"]
        self.python = self.p["python"]
        self.proj_file = self.res / "project.json"
        jdump(self.proj_file, self.pj)
        self.sample, self.seed = sample, seed
        self.W, self.F, self.survivor_rate = warm_workers, fresh_workers, survivor_rate
        self.trust = defaultdict(Counter)
        self.trust_lists = defaultdict(list)
        self.lock = threading.RLock()  # note() and record() are called while holding it
        self.records = {}
        self.slots = Slots("f")
        self.confirm_cache = {}
        self.ncpu = os.cpu_count()
        self.monitor_waits = 0

    # ================================================================== helpers
    def log(self, *a):
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def note(self, section, key, n=1):
        with self.lock:
            self.trust[section][key] += n

    def wait_for_capacity(self, frac=0.9):
        """PERF-5 (simplified resource monitor): admit a process only below a machine-wide load."""
        waited = False
        while os.getloadavg()[0] > self.ncpu * frac:
            waited = True
            time.sleep(0.25)
        if waited:
            with self.lock:
                self.monitor_waits += 1

    def fresh(self, spec, budget, tag="x"):
        self.wait_for_capacity()
        return procs.run_fresh(self.pj, self.python, spec, f"{self.slots.get()}-{tag}", budget)

    def fresh_budget(self, tests):
        dur = self.base["fresh_durations"]
        return 3 * self.base["fresh_startup"] + 3 * sum(dur.get(t, 0.5) for t in tests) + 5

    def files_of(self, tests):
        return list(dict.fromkeys(t.split("::", 1)[0] for t in tests))

    # ================================================================== phases
    def tree_hash(self):
        import hashlib
        h, n = hashlib.sha256(), 0
        root = Path(self.p["root"])
        for path in sorted(root.rglob("*")):
            if ".git" in path.relative_to(root).parts or not path.is_file():
                continue
            h.update(path.relative_to(root).as_posix().encode())
            h.update(path.read_bytes())
            n += 1
        return h.hexdigest(), n

    def generate(self):
        t = time.perf_counter()
        ms, skipped = mutate.generate(self.p["root"], self.p["src"], self.p["package"])
        ms = [m.to_dict() for m in ms]
        n_all = len(ms)
        unviable_syntax = [m["id"] for m in ms if not mutate.syntax_ok(m, self.p["root"])]
        ms = [m for m in ms if m["id"] not in set(unviable_syntax)]
        seen, dups = {}, []
        for m in ms:  # QUA-5
            k = mutate.dedupe_key(m, self.p["root"])
            if k in seen:
                dups.append((m["id"], seen[k]))
            else:
                seen[k] = m["id"]
        dupset = {d for d, _ in dups}
        ms = [m for m in ms if m["id"] not in dupset]
        if self.sample:
            rnd = random.Random(self.seed)
            body = [m for m in ms if m["kind"] == "body"]
            imp = [m for m in ms if m["kind"] != "body"]
            nb, ni = self.sample
            ms = rnd.sample(body, min(nb, len(body))) + rnd.sample(imp, min(ni, len(imp)))
        self.mutants = ms
        jdump(self.res / "mutants.json", dict(generated=n_all, syntax_unviable=unviable_syntax, duplicates=dups,
                                              skipped=skipped, run=ms, seconds=time.perf_counter() - t))
        self.log(f"generate: {n_all} mutants, {len(unviable_syntax)} syntax-unviable, {len(dups)} duplicates, "
                 f"running {len(ms)}")

    def baseline(self):
        """VER-7: repeat runs (flaky), re-runnability, order safety; PERF-5 calibration on lysis's own paths."""
        t0 = time.perf_counter()
        # two fresh whole-suite runs, concurrently with the warm baseline (load: VER-7)
        pool = ThreadPoolExecutor(2)
        futs = [pool.submit(self.fresh, {"mutant": None, "files": None, "tests": None, "stop_first": False},
                            900, f"base{i}") for i in range(2)]
        wp = procs.WarmProc(self.proj_file, self.python, self.p["root"], "wbase")
        ready = wp.ready()
        order = ready["items"]
        b1 = wp.call({"op": "baseline", "tests": order}, 900)
        b2 = wp.call({"op": "baseline", "tests": order, "rerun": True}, 1800)
        warm_res = b1["results"]
        passing_warm = [t for t in order if warm_res.get(t, {}).get("outcome") == "passed"]
        dur = {t: warm_res[t]["duration"] for t in warm_res}
        fastest = sorted(passing_warm, key=lambda t: dur.get(t, 1.0))
        b3 = wp.call({"op": "baseline", "tests": fastest}, 900)
        wp.exit()
        fr = [f.result() for f in futs]
        for r, status, _ in fr:
            if status != "ok":
                raise SystemExit(f"fresh baseline failed: {status} {r}")
        f1, f2 = fr[0][0], fr[1][0]
        outcomes = lambda res: {t: v["outcome"] for t, v in res.items()}
        o1, o2, ow = outcomes(f1["results"]), outcomes(f2["results"]), outcomes(warm_res)
        flaky = sorted({t for t in set(o1) | set(o2) | set(ow) if len({o1.get(t), o2.get(t), ow.get(t)}) > 1})
        nonrerun = sorted(t for t, v in b2["first"].items()
                          if v["outcome"] == "passed" and b2["second"].get(t, {}).get("outcome") != "passed")
        order_fail = sorted(t for t, v in b3["results"].items() if v["outcome"] != "passed")
        passing = [t for t in order if o1.get(t) == "passed" and o2.get(t) == "passed" and ow.get(t) == "passed"]
        fresh_dur = {t: max(f1["results"][t]["duration"], f2["results"][t]["duration"]) for t in f1["results"]
                     if t in f2["results"]}
        collected_by_file = defaultdict(list)
        for t in f1["collected"]:
            collected_by_file[t.split("::", 1)[0]].append(t)
        self.base = dict(
            order=order, passing=passing, flaky=flaky, nonrerunnable=set(nonrerun), order_safe=not order_fail,
            order_unsafe_tests=order_fail, warm_durations=dur, fresh_durations=fresh_dur,
            fresh_startup=max(f1["t_first_test"], f2["t_first_test"]), collected_by_file=collected_by_file,
            warmup=ready["warmup"], collect_s=ready["collect_s"])
        jdump(self.res / "baseline.json", dict(self.base, nonrerunnable=nonrerun, fresh_walls=[f1["wall"], f2["wall"]],
                                              warm_wall=b1["wall"], rerun_wall=b2["wall"], fastest_wall=b3["wall"],
                                              seconds=time.perf_counter() - t0))
        self.log(f"baseline: {len(order)} tests, {len(passing)} passing, {len(flaky)} flaky, "
                 f"{len(nonrerun)} non-re-runnable, order-safe={not order_fail} ({len(order_fail)} fail fastest-first), "
                 f"fresh start-up {self.base['fresh_startup']:.2f}s, warm-up {ready['warmup']}")

    def coverage(self):
        import subprocess
        t0 = time.perf_counter()
        out = self.res / "coverage.json"
        subprocess.run([str(self.python), "-X", f"pycache_prefix={config.PYC_CACHE}", "-m", "lysis_proto.cov",
                        str(self.proj_file), str(out)], cwd=self.p["root"], env=procs.env_for("cov"),
                       stdout=subprocess.DEVNULL, check=True)
        cov = json.loads(out.read_text())
        self.cov = plan.Coverage(cov, self.p["root"])
        self.flow = plan.Flow(self.p["root"], self.p["src"], self.p["package"], Path(self.p["root"]) / "tests",
                              v16=self.rules == "v16")
        self.log(f"coverage: {cov['wall']:.2f}s ({len(cov['contexts'])} contexts)")
        self.cov_wall = cov["wall"]

    def make_plan(self):
        self.plans = {}
        for m in self.mutants:
            self.plans[m["id"]] = plan.route(m, self.cov, self.flow, self.base, self.base["order_safe"])
        c = Counter(p["path"] for p in self.plans.values())
        jdump(self.res / "plan.json", self.plans)
        self.log(f"plan: {dict(c)}")

    # ================================================================== verdicts
    def record(self, m, step, **kw):
        with self.lock:
            r = self.records.setdefault(m["id"], dict(id=m["id"], trail=[]))
            r["trail"].append(dict(step=step, **kw))
            return r

    def final(self, m, verdict, **kw):
        with self.lock:
            r = self.records.setdefault(m["id"], dict(id=m["id"], trail=[]))
            first = "verdict" not in r
            r.update(verdict=verdict, **kw)
            if first:
                self.n_final = getattr(self, "n_final", 0) + 1
                if self.n_final % 100 == 0:
                    self.log(f"progress: {self.n_final}/{len(self.mutants)} verdicts")

    def confirm_fresh(self, files, prefix):
        """VER-3 on the fresh path: the same tests, same order, same files, no mutant, fresh interpreter."""
        key = (tuple(files), tuple(prefix))
        with self.lock:
            if key in self.confirm_cache:
                self.note("VER-3", "fresh confirmations served from cache")
                return self.confirm_cache[key]
        budget = self.fresh_budget(prefix)
        for attempt in range(3):
            r, status, wall = self.fresh({"mutant": None, "files": files, "tests": prefix, "stop_first": False},
                                         budget, "conf")
            if status == "ok":
                out = r["results"].get(prefix[-1], {}).get("outcome")
                with self.lock:
                    self.confirm_cache[key] = out
                self.note("VER-3", "fresh no-mutant confirmation runs")
                return out
            # a no-mutant run that times out is retried with a larger budget at reduced parallelism; never cached
            self.note("VER-3", "no-mutant confirmation timed out, retried")
            budget *= 3
            self.wait_for_capacity(0.3)
        return None

    def collect_baseline(self, files):
        key = ("collect",) + tuple(files)
        with self.lock:
            if key in self.confirm_cache:
                return self.confirm_cache[key]
        r, status, _ = self.fresh({"mutant": None, "files": files, "tests": [], "stop_first": False,
                                   "collect_only": True}, 300, "coll")
        out = r["collected"] if status == "ok" else None
        with self.lock:
            self.confirm_cache[key] = out
        return out

    def fresh_job(self, m, tests, why, stop_first=True, budget_mult=1.0, dump=False):
        """Run one mutant on the fresh-import path and settle its verdict (with VER-3 / VER-10)."""
        files = self.files_of(tests)
        budget = self.fresh_budget(tests) * budget_mult
        spec = {"mutant": m, "files": files, "tests": tests, "stop_first": stop_first}
        if self.rules == "v16":
            loaded = str((Path(self.p["root"]) / m["path"]).resolve()) in self.cov.files_run
            spec["import_first"] = loaded
            if not loaded:
                self.note("VER-1 (v16)", "mutated module not loaded by the suite: no up-front import")
        if dump:
            spec["dump_after"] = budget * 0.9
        r, status, wall = self.fresh(spec, budget, m["id"])
        ev = dict(path="fresh", why=why, tests=len(tests), wall=round(wall, 3), status=status)
        if status != "ok":
            ev["detail"] = (r or {})
            self.record(m, "fresh", **ev)
            return status, ev
        ev.update(probe_hits=r.get("probe_hits"), import_probe_hits=r.get("import_probe_hits"),
                  t_first_test=r.get("t_first_test"))
        if r.get("unviable"):
            ev["unviable"] = r["unviable"]
            self.record(m, "fresh", **ev)
            return "unviable", ev
        if tests:
            base_coll = [t for f in files for t in self.base["collected_by_file"].get(f, [])]
            if r.get("collect_errors") or sorted(r["collected"]) != sorted(base_coll):
                # compare against a no-mutant collection of the same files, not the whole-suite baseline
                nm = self.collect_baseline(files)
                if r.get("collect_errors") or nm is None or sorted(r["collected"]) != sorted(nm):
                    ev["collection_diff"] = dict(
                        missing=sorted(set(nm or base_coll) - set(r["collected"]))[:10],
                        extra=sorted(set(r["collected"]) - set(nm or base_coll))[:10],
                        errors=[e[0] for e in r.get("collect_errors", [])][:5])
                    self.record(m, "fresh", **ev)
                    return "killed (collection)", ev
        ran = r.get("ran", [])
        failed = [t for t in ran if r["results"].get(t, {}).get("outcome") == "failed"]
        hits = r.get("probe_hits", 0)
        ev["ran"] = len(ran)
        if not tests:
            self.record(m, "fresh", **ev)
            return ("no coverage" if hits else "not activated"), ev
        if not hits:  # VER-5: no activation, no kill
            self.record(m, "fresh", **ev, failed=failed[:3])
            return "not activated", ev
        if failed:
            killer = failed[0]
            prefix = ran[: ran.index(killer) + 1]
            ev.update(killer=killer, exc=r["results"][killer]["exc"])
            if prefix == self.base["passing"][: len(prefix)] and files == self.files_of(self.base["passing"]):
                conf = "passed"  # whole suite in suite order: the baseline itself confirms
                self.note("VER-3", "fresh kills confirmed by the baseline run")
            else:
                conf = self.confirm_fresh(files, prefix)
            ev["confirm"] = conf
            self.record(m, "fresh", **ev)
            if conf == "passed":
                return kill_class(r["results"][killer]["exc"]), ev
            return "suspect", ev
        self.record(m, "fresh", **ev)
        return "survived", ev

    def settle_fresh(self, m, tests, why):
        v, ev = self.fresh_job(m, tests, why)
        self.final(m, v, path="fresh", tests_selected=len(tests))
        return v

    # ================================================================== warm path
    def warm_thread(self, q, tag):
        wp = None
        while True:
            m = q.get()
            if m is None:
                break
            pl = self.plans[m["id"]]
            if wp is None:
                t0 = time.perf_counter()
                wp = procs.WarmProc(self.proj_file, self.python, self.p["root"], tag)
                rd = wp.ready()
                self.note("PERF-1", "warm workers started")
                with self.lock:
                    self.trust_lists["warm starts"].append(dict(s=round(time.perf_counter() - t0, 2),
                                                                warmup=rd["warmup"],
                                                                indexed=rd["indexed_functions"]))
            budget = 3 * sum(self.base["warm_durations"].get(t, 0.5) for t in pl["tests"]) + 3
            esc = None
            try:
                r = wp.call({"op": "run", "mutant": m, "tests": pl["tests"]}, budget)
            except procs.Timeout:
                wp.kill()
                wp = None
                self.record(m, "warm", status="timeout", budget=round(budget, 2))
                esc = "timeout"
            except procs.Died as d:
                wp = None
                st = procs.classify_rc(d.args[0], False)
                self.record(m, "warm", status=st)
                esc = st
            else:
                ev = dict(status="ok", ran=len(r["ran"]), probe_hits=r["probe_hits"], reach=r["reach"],
                          swap=r["swap"], wall=round(r["wall"], 4), swap_s=round(r["swap_s"], 4),
                          gc_s=round(r["gc_s"], 5), killer=r.get("killer"), confirm=r.get("confirm"),
                          unraisable=r["unraisable"][:3], recycle=r["recycle"])
                self.record(m, "warm", **ev)
                self.note("INS-6 swap reach", r["reach"])
                if r["swap"]["closures_reverted"]:
                    self.note("INS-6", "closures created under a mutant and reverted", r["swap"]["closures_reverted"])
                if r["swap"]["generators_alive"]:
                    self.note("INS-6", "generators created under a mutant alive at the boundary",
                              r["swap"]["generators_alive"])
                if r["unraisable"]:
                    self.note("PERF-1", "mutants with unraisable exceptions at the boundary")
                with self.lock:
                    self.trust_lists["boundary gc ms"].append(r["gc_s"] * 1000)
                    self.trust_lists["swap ms"].append(r["swap_s"] * 1000)
                if r["probe_hits"] == 0 or r["reach"] == "unreachable":
                    esc = "not activated"
                elif r.get("killer"):
                    if r["confirm"] == "passed":
                        self.final(m, r["kill"], path="warm", tests_selected=len(pl["tests"]))
                    else:
                        esc = "suspect"
                else:
                    self.final(m, "survived", path="warm", tests_selected=len(pl["tests"]))
                for why in r["recycle"]:
                    self.note("PERF-1 recycles", why)
                if r["recycle"] and wp is not None:
                    wp.exit()
                    wp = None
            if esc:
                self.note("VER-10 escalations", esc)
                tests = pl.get("all_covering", pl["tests"])
                self.escalations.append(self.fresh_pool.submit(self.escalate, m, tests, esc))
        if wp is not None:
            wp.exit()

    def escalate(self, m, tests, reason):
        v, ev = self.fresh_job(m, tests, f"escalated: {reason}")
        prev = reason
        self.final(m, v, path="warm->fresh", escalated=reason, tests_selected=len(tests))
        if reason == "suspect" and v.startswith("killed"):
            self.note("VER-10", "self-poisoning (unconfirmed warm, confirmed fresh)")
        self.note("VER-10 escalation outcomes", f"{prev} -> {v}")
        return v

    # ================================================================== execute
    def execute(self):
        t0 = time.perf_counter()
        self.fresh_pool = ThreadPoolExecutor(self.F)
        self.escalations = []
        q = queue.Queue()
        fresh_futs = []
        for m in self.mutants:
            pl = self.plans[m["id"]]
            self.record(m, "plan", path=pl["path"], reason=pl["reason"], tests=len(pl["tests"]))
            if pl["path"] == "none":
                self.final(m, "no coverage", path="none")
            elif pl["path"] == "warm":
                q.put(m)
                if pl.get("covered_only_by_statement_line"):
                    self.note("PERF-2", "body points covered only through their statement's first line")
            else:
                fresh_futs.append(self.fresh_pool.submit(self.settle_fresh, m, pl["tests"], pl["reason"]))
                if m["kind"] == "body":
                    self.note("EXE-1 routing", "body point routed fresh: " + pl["reason"].split(" (")[0])
                if m["kind"] != "body":
                    self.note("PERF-7 selection", "whole-suite fallback" if "whole suite" in pl["reason"]
                              else "selected subset")
        threads = [threading.Thread(target=self.warm_thread, args=(q, f"w{i}")) for i in range(self.W)]
        for _ in threads:
            q.put(None)
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for f in fresh_futs + self.escalations:
            f.result()
        self.fresh_pool.shutdown()
        self.exec_wall = time.perf_counter() - t0
        self.log(f"execute: {self.exec_wall:.1f}s; verdicts {dict(Counter(r.get('verdict') for r in self.records.values()))}")

    # ================================================================== audit
    def reconfirm_timeouts(self):
        """VER-8: re-run every timeout one at a time, once machine-wide load is low, with a stack dump."""
        tos = [m for m in self.mutants if self.records[m["id"]].get("verdict") == "timeout"]
        for m in tos:
            self.wait_for_capacity(0.3)
            pl = self.plans[m["id"]]
            tests = pl.get("all_covering", pl["tests"])
            v, ev = self.fresh_job(m, tests, "VER-8 re-confirm", budget_mult=4.0, dump=True)
            self.note("VER-8", "timeouts re-confirmed")
            if v == "timeout":
                self.note("VER-8", "confirmed")
            else:
                self.note("VER-8", f"reverted to {v}")
                self.final(m, v, timeout_reverted=True)
        self.log(f"VER-8: {len(tos)} timeouts re-run")

    def confirm_survivors(self):
        """VER-4 (sample): re-run the full relevant suite in a pristine interpreter, without stopping."""
        surv = [m for m in self.mutants if self.records[m["id"]].get("verdict") == "survived"]
        rnd = random.Random(self.seed + 7)
        pick = rnd.sample(surv, int(round(len(surv) * self.survivor_rate))) if surv else []
        pool = ThreadPoolExecutor(self.F)

        def one(m):
            pl = self.plans[m["id"]]
            tests = pl.get("all_covering", pl["tests"])
            r, status, wall = self.fresh({"mutant": m, "files": self.files_of(tests), "tests": tests,
                                         "stop_first": False}, self.fresh_budget(tests) * 2, f"s{m['id']}")
            if status != "ok":
                self.record(m, "VER-4", status=status)
                self.note("VER-4", f"re-run {status}")
                return
            failed = [t for t in r.get("ran", []) if r["results"].get(t, {}).get("outcome") == "failed"]
            if not failed:
                self.record(m, "VER-4", status="survived again", tests=len(tests))
                self.note("VER-4", "confirmed survived")
                return
            conf = self.confirm_fresh(self.files_of(tests), r["ran"][: r["ran"].index(failed[0]) + 1])
            self.record(m, "VER-4", status="killed on re-run", killer=failed[0], confirm=conf)
            if conf == "passed":
                self.final(m, kill_class(r["results"][failed[0]]["exc"]), reclassified_by="VER-4")
                self.note("VER-4", "reclassified survived -> killed")
            else:
                self.final(m, "suspect", reclassified_by="VER-4")
                self.note("VER-4", "rejected (no-mutant run also fails): suspect")

        list(pool.map(one, pick))
        pool.shutdown()
        self.log(f"VER-4: {len(pick)} of {len(surv)} survivors re-run")

    # ================================================================== run all
    def run(self):
        t0 = time.perf_counter()
        self.ports = macos.null_crash_ports()
        h0 = self.tree_hash()
        self.generate()
        self.baseline()
        self.coverage()
        self.make_plan()
        self.execute()
        self.reconfirm_timeouts()
        self.confirm_survivors()
        h1 = self.tree_hash()
        self.total_wall = time.perf_counter() - t0
        self.tree = dict(before=h0, after=h1, identical=h0 == h1)
        from . import report
        report.write(self)
        self.log(f"done in {self.total_wall:.1f}s; tree identical: {h0 == h1}")
