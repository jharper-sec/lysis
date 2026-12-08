"""PROTOTYPE (throwaway) - lysis macOS spike supervisor. The Linux spike's harness (run_linux.py on branch
spike/linux-2026-12-06), ported to macOS: libproc instead of /proc (lysis_spike/macproc.py), the macOS EXE-7
mechanisms of lysis_spike/reaper.py instead of cgroups/subreapers/PID namespaces, and v0.13's EXE-4 bytecode
redirection (-X pycache_prefix=<lysis cache>, also set by the child hook) instead of -B.

Question: does v0.13 hold on macOS, where there is no cgroup, subreaper, parent-death signal, PID namespace or
memory rlimit, `spawn` is the default start method, and subprocess reaches posix_spawn only with close_fds=False?

Variants per sampled mutant (all under the v0.9 pipeline: code swap in warm workers, fresh escalation):
  prop-win  the subprocess spike's mechanism as written for Windows, run on Linux: token via os.putenv + .pth
            bootstrap; nothing wrapped (Windows wrapped _winapi.CreateProcess); no at-fork hook; coverage cannot
            see forks of the worker
  prop      prop-win + the POSIX additions in lysis_spike/child.py: wrappers for fork_exec, posix_spawn(p) and
            execve; an at-fork hook for children that fork without exec; multiprocessing's forkserver stopped at
            every mutant start and boundary; the resource tracker is not a born-alive carrier
  c'        oracle: the mutant as plain source in a disposable copy; fresh interpreter; no lysis code; children
            import the copy (LYSIS_ORACLE_SRC puts it first on their sys.path)
Every worker runs under one EXE-7 containment mechanism (--mech, default resp): none | pgroup | track | resp
(see Tree below and lysis_spike/reaper.py).
"""
import argparse
import hashlib
import json
import os
import queue
import random
import re
import shutil
import signal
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
from lysis_spike.swap import Swapper, target_shape  # noqa: E402

STRATA = {"child-only": 40, "both": 30, "parent-only": 10, "import-child": 15}   # Linux spike: smaller caps
POOL = 4
WORK = os.environ.get("LYSIS_WORK", "/private/tmp/lysis-work")
SCRATCH = os.path.join(WORK, "scratch")
RESULTS = Path(os.environ.get("LYSIS_RESULTS") or (HERE / "results"))

# Clones and venvs under $LYSIS_WORK (setup/setup_projects.sh; Homebrew CPython 3.14.5, a framework build,
# pytest 9.2.0); site/install_boot.py puts the child bootstrap (.pth) into each venv. Same pins and seeds as Linux.
PROJECTS = {
    "werkzeug": dict(seed=20261221, dir=f"{WORK}/clones/werkzeug", venv=f"{WORK}/venv-werkzeug", src="src",
                     targets="werkzeug", pkg="src/werkzeug", args=["tests"]),
    "cloudpickle": dict(seed=20261222, dir=f"{WORK}/clones/cloudpickle", venv=f"{WORK}/venv-cloudpickle",
                        src=".", targets="cloudpickle", pkg="cloudpickle", args=["tests"]),
    # conformance: one launch style per test (conformance/); every mutant is sampled
    "conf": dict(seed=20261224, dir=str(HERE / "conformance"), venv=f"{WORK}/venv-conf", src=".",
                 targets="childpkg", pkg="childpkg", args=["tests"], sample_all=True,
                 env={"LYSIS_CONF_OTHER_PY": f"{WORK}/uvpy/cpython-3.13-macos-aarch64-none/bin/python3.13"}),
}

VARIANTS = {"swap": dict(mode="swap", children=False, level="posix"),
            "prop-win": dict(mode="swap", children=True, level="win"),
            "prop": dict(mode="swap", children=True, level="posix")}
LIFETIME = "worker"

BOOT = (f"import sys; sys.path.insert(0, {str(HERE)!r}); "
        f"from lysis_spike.worker import main; main()")

class Crash(Exception):
    def __init__(self, rc):
        self.rc = rc


class Timeout(Exception):
    pass


def crash_name(rc):
    """Linux: a negative return code is the signal that killed the process (VER-1's exit-code map); 128+n comes
    from a pid-namespace init (reaper --init), which cannot re-raise a default-action signal on itself."""
    import signal as _sig
    if rc is not None and rc < 0:
        try:
            return f"signal {_sig.Signals(-rc).name}"
        except ValueError:
            return f"signal {-rc}"
    if rc is not None and 128 < rc < 160:
        try:
            return f"signal {_sig.Signals(rc - 128).name} (128+n)"
        except ValueError:
            pass
    return {86: "worker watchdog exit", 1: "exit 1", 70: "reaper: supervisor died first"}.get(rc, f"exit code {rc}")


# ------------------------------------------------------------------------- PERF-5 resource monitor
def dynamic_port_range():
    """macOS: net.inet.ip.portrange.first/last (49152-65535 by default: 16384 ports, against Linux's 28232)."""
    try:
        lo, hi = (int(subprocess.run(["sysctl", "-n", f"net.inet.ip.portrange.{k}"], capture_output=True,
                                     text=True).stdout) for k in ("first", "last"))
        return lo, hi - lo + 1
    except Exception:  # noqa: BLE001
        return 49152, 16384


def time_wait_count():
    """TCP sockets in TIME_WAIT on loopback, from netstat (macOS has no /proc/net)."""
    try:
        out = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return 0
    return sum(1 for ln in out.splitlines() if "TIME_WAIT" in ln and ("127.0.0.1" in ln or "::1" in ln))


class ResMon:
    """PERF-5: caps worker parallelism by an OS-wide resource. On Windows: loopback sockets in TIME_WAIT
    against the dynamic port range (each asyncio loop's self-pipe is a loopback TCP pair). A job reserves
    its estimated socket use (per-test rate from the baseline x tests) until it ends; after that its
    sockets show up in the TIME_WAIT count. A job starts only if count + reserved + estimate stays under
    the threshold (always allow one job, so nothing deadlocks)."""

    def __init__(self, enabled=True, frac=0.85, per_test=0.0, per_start=8.0):   # v0.7: near exhaustion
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
# macOS spike: http.server's server_bind() calls socket.getfqdn() -> gethostbyaddr -> mDNS, which waits ~30 s when the
# machine's own name has no reverse record (every werkzeug dev server here)
ENV_STALL_ANY = [("in getfqdn", "reverse lookup of the host name (socket.getfqdn -> mDNS on macOS)"),
                 ("in gethostbyaddr", "reverse DNS / mDNS lookup")]


def classify_dump(text):
    if not text:
        return None
    for pat, why in ENV_STALL:
        if pat in text and ("accept" in text or "connect" in text):
            return why
    for pat, why in ENV_STALL_ANY:
        if pat in text:
            return why
    return None


# ------------------------------------------------------------------------------------- context

class Ctx:
    def __init__(self, name, scratch, tag=""):
        self.name = name
        self.p = PROJECTS[name]
        self.scratch = Path(scratch)
        self.root = Path(self.p["dir"])
        self.py = Path(self.p["venv"]) / "bin" / "python"
        self.out = RESULTS / name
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
        self.children = False   # EXE-6 propagation in every worker this phase starts
        self.level = "posix"    # child.py level: 'win' (the Windows mechanism as written) or 'posix'
        self.mech = "resp"      # EXE-7 containment: none | pgroup | track | resp
        self.bytecode = "prefix"   # EXE-4: prefix (v0.13: lysis-owned sys.pycache_prefix) | off (-B)
        self.pycache = f"{WORK}/pycache"
        self.mod_of = {}
        if (self.out / "mutants.json").exists():
            self.mod_of = {m["id"]: m["module"] for m in self.load("mutants.json")["mutants"]}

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

# ------------------------------------------------------------------ EXE-7: macOS process-tree containment
TREE_MEMORY_GB = 6
REAPER = str(HERE / "lysis_spike" / "reaper.py")
from lysis_spike import macproc  # noqa: E402


def tree_cmd(ctx, mech, cmd, report):
    """Wrap a worker command in a containment mechanism. Returns (argv, popen kwargs, extra worker args, disclaim)."""
    rp = [str(ctx.py), "-I", "-S", "-B", REAPER]
    if mech == "none":
        return cmd, {}, [], False
    if mech == "pgroup":       # own process group; the worker's watchdog killpg()s it if the supervisor dies
        return cmd, {"start_new_session": True}, ["--orphan-action", "killpg"], False
    if mech == "track":        # reaper: kqueue on the supervisor + descendants polled by parent links
        return rp + ["--watch-parent", "--track", "--memory-gb", str(TREE_MEMORY_GB), "--report", report, "--"] + cmd, \
            {}, [], False
    if mech == "resp":         # reaper spawned disclaimed: responsible for the whole tree; kqueue on the supervisor
        return rp + ["--watch-parent", "--resp", "--memory-gb", str(TREE_MEMORY_GB), "--report", report, "--"] + cmd, \
            {}, [], True
    raise ValueError(mech)


def proc_tree(pid):
    """(pid, cmdline) of every descendant by parent links (libproc)."""
    return [(p, " ".join(macproc.argv(p))) for p, _ in macproc.descendants(pid)]


def worker_host_pid(top):
    """The worker interpreter's pid as the supervisor sees it (under a reaper it is not proc.pid)."""
    for p, _ in [(top, "")] + proc_tree(top):
        argv = macproc.argv(p)
        if any(a.endswith("reaper.py") for a in argv):
            continue
        if any("lysis_spike.worker" in a for a in argv):
            return p
    return None


class Worker:
    def __init__(self, ctx, mutant="", record_imports=False, no_instrument=False, lifetime="run", root=None,
                 mode="guard", children=None, env_extra=None):
        p = ctx.p
        root = Path(root) if root else ctx.root
        # EXE-4 (v0.13): bytecode goes to a lysis-owned cache outside the project; the oracle (plain source in a
        # disposable copy, rewritten per mutant) and ctx.bytecode == "off" run with -B, as the Linux spike did
        if no_instrument or ctx.bytecode == "off":
            bc = ["-B"]
        else:
            bc = ["-X", f"pycache_prefix={ctx.pycache}"]
        cmd = [str(ctx.py)] + bc + ["-P", "-s", "-c", BOOT, "--project", str(root), "--src", p["src"],
               "--targets", p["targets"], "--exclude", p.get("exclude", ""), "--extra-path", p.get("extra_path", ""),
               "--pytest-args", json.dumps(p["args"]), "--lifetime", lifetime, "--mode", mode]
        if mutant:
            cmd += ["--mutant", mutant]
        if record_imports:
            cmd.append("--record-imports")
        if no_instrument:
            cmd.append("--no-instrument")
        children = ctx.children if children is None else children
        if children:
            cmd += ["--children", "--child-level", ctx.level]
            if mutant:
                cmd += ["--mutant-module", ctx.mod_of.get(mutant, "")]
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PYTHON", "PYTEST", "VIRTUAL_ENV", "UV_", "DJANGO"))}
        self.tmpdir = tempfile.mkdtemp(dir=ctx.tmp)  # EXE-7: own temp dir; test DBs/tmp_path land here
        if bc == ["-B"]:
            env["PYTHONDONTWRITEBYTECODE"] = "1"
        elif os.environ.get("LYSIS_NO_PREFIX_ENV") is None:
            # run 1 of the conformance baseline (results/notes.md): -X alone left .pyc files from children the hook
            # cannot reach (-S, another interpreter); the variable reaches them unless they also pass -E or -I
            env["PYTHONPYCACHEPREFIX"] = ctx.pycache
        env.update(PYTHONHASHSEED="0", PYTHONUTF8="1",
                   TMPDIR=self.tmpdir, TEMP=self.tmpdir, TMP=self.tmpdir, **p.get("env", {}))
        env.pop("LYSIS_CHILD", None)
        env.pop("LYSIS_ORACLE_SRC", None)
        env.update(env_extra or {})
        self.ctx = ctx
        t0 = time.perf_counter()
        self.mech = ctx.mech
        self.report = os.path.join(self.tmpdir + ".tree.json")
        argv, kw, extra, disclaim = tree_cmd(ctx, self.mech, cmd, self.report)
        if extra:
            argv = argv + extra
        if disclaim:
            self.proc = macproc.DisclaimedPopen(argv, cwd=str(root), env=env, stderr=ctx.log)
        else:
            self.proc = subprocess.Popen(argv, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=ctx.log, text=True, encoding="utf-8", env=env, **kw)
        self.pid = self.proc.pid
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
        for _ in range(3):
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            if not os.path.exists(self.tmpdir):
                return
            time.sleep(0.5)

    def kill(self):
        """Supervisor-side kill (warm timeout, recycle): the whole tree, by the mechanism's own means."""
        try:
            if self.mech in ("track", "resp"):
                self.proc.terminate()          # the reaper kills the worker, then the tree
                try:
                    self.proc.wait(30)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            elif self.mech == "pgroup":
                os.killpg(self.proc.pid, 9)
            else:                               # none: the worker only
                self.proc.kill()
            self.proc.wait()
        except Exception:  # noqa: BLE001
            pass
        self._end_tree()
        self._rm()

    def _end_tree(self):
        """EXE-7: descendants still running when the worker is gone are killed, and counted."""
        if self.mech == "pgroup":
            left = [d for d in macproc.all_pids() if _pgid(d) == self.proc.pid]
            if left:
                self.ctx.stat("tree_leftover_procs", len(left))
                self.ctx.stat("tree_leftover_workers")
                try:
                    os.killpg(self.proc.pid, 9)
                except OSError:
                    pass
            return
        try:
            rep = json.loads(Path(self.report).read_text())
        except (OSError, ValueError):
            return
        finally:
            try:
                os.unlink(self.report)
            except OSError:
                pass
        if rep.get("killed_after_worker"):
            self.ctx.stat("tree_leftover_procs", rep["killed_after_worker"])
            self.ctx.stat("tree_leftover_workers")
        if rep.get("memory_cap"):
            self.ctx.stat("tree_memory_cap_kills")
        if rep.get("mode") and rep["mode"] != self.mech:
            self.ctx.stat(f"tree_mode_degraded:{rep['mode']}")
        pk = rep.get("peak_mb") or 0
        with self.ctx.lock:
            if pk > self.ctx.stats.get("tree_peak_mem_mb_max", 0):
                self.ctx.stats["tree_peak_mem_mb_max"] = pk
        if rep.get("oom_kills"):
            self.ctx.stat("tree_oom_kills", rep["oom_kills"])

    def close(self):
        try:
            self.proc.stdin.write('{"op": "exit"}\n')
            self.proc.stdin.close()
            self.proc.wait(30)
        except Exception:  # noqa: BLE001
            self.kill()
            return
        self._end_tree()
        self._rm()


def _pgid(pid):
    try:
        return os.getpgid(pid)
    except OSError:
        return None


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
    w = Worker(ctx, record_imports=True, lifetime="run", children=True)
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
        w = Worker(ctx, lifetime=lt, children=True)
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
        w = Worker(ctx, lifetime=lt, children=True)
        o = w.request({"op": "run", "mutant": "", "tests": ff, "stop_first": False, "per_test": True}, 3600)
        w.close()
        unsafe = sorted(set(o["failures"]) - set(p1["failures"]))
        order[lt] = {"ff_failures": o["failures"], "unsafe": unsafe, "safe": not unsafe, "elapsed": o["run_elapsed"]}
        print(f"  [{lt}] order safety: new failures fastest-first {unsafe[:5]} -> {'SAFE' if not unsafe else 'UNSAFE'}")
    cc = cov.get("child_cov") or {}
    n_child = sum(1 for c in cov["coverage"].values() if c.get("child_reached"))
    print(f"  child coverage: {n_child} tests reach target code in children; children {cc.get('summary')}")
    ctx.save("baseline.json", {"ready": r, "coverage": cov["coverage"], "fix_reach": cov["fix_reach"],
                               "child_cov": cc,
                               "edges": cov["edges"], "scopes": cov["scopes"],
                               "final_teardown_call": cov["final_teardown_call"],
                               "session_events_cov": cov["session_events"],
                               "failing": failing, "cov_elapsed": cov_elapsed, "passes": passes, "order": order})

class Base:
    """Derived baseline facts for one lifetime ('run' or 'worker')."""

    def __init__(self, ctx, lt, child=True, wf=True):
        b = ctx.load("baseline.json")
        self.child = child   # False = v0.8: coverage sees only the worker process
        self.wf = wf         # False = level 'win': reach seen only in forks of the worker is invisible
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
        self.parent_reach, self.child_reach = set(), set()
        self.child_tests = set()
        for t in self.tests:
            keys = closure(cov[t]["fixtures"])
            self.test_fixtures[t] = keys
            if t not in gs:
                continue
            reach = set(cov[t]["reached"])
            for k in keys:
                if scopes.get(k, "function") != "function":
                    reach |= fr.get(k + "|setup", set()) | fr.get(k + "|teardown", set())
            creach = set(cov[t].get("child_reached", ()))
            if wf:
                creach |= set(cov[t].get("child_reached_wf", ()))
            self.parent_reach |= reach
            self.child_reach |= creach
            if creach:
                self.child_tests.add(t)
            if child:
                reach |= creach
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
              root=None, dump=False, mon_slot=True, env_extra=None):
    """New interpreter; mutant switched on BEFORE import (or no mutant for null runs)."""
    mon = ctx.mon
    cm = mon.slot(len(tests), starts=1) if (mon and mon_slot) else _null()
    with cm:
        return _run_fresh(ctx, mid, tests, budget, lifetime, stop_first, mutant_on, no_instrument, root, dump,
                          env_extra)


@contextmanager
def _null():
    yield


def _run_fresh(ctx, mid, tests, budget, lifetime, stop_first, mutant_on, no_instrument, root, dump, env_extra=None):
    t0 = time.perf_counter()
    lt = "run" if lifetime in ("run", "worker") else lifetime
    try:
        w = Worker(ctx, mutant=mid if (mutant_on and not no_instrument) else "", lifetime=lt,
                   no_instrument=no_instrument, root=root, env_extra=env_extra,
                   children=False if no_instrument else None)
    except Crash as c:
        return {"verdict": "crashed", "detail": f"during import/collection: {crash_name(c.rc)}",
                "cost": time.perf_counter() - t0}
    except Timeout:
        return {"verdict": "timeout", "detail": "startup", "cost": time.perf_counter() - t0}
    if len(w.ready["collect_errors"]) > ctx.base_collect_errors:
        w.close()
        return {"verdict": "unviable", "detail": "collection error: " + w.ready["collect_errors"][0][:160],
                "cost": time.perf_counter() - t0, "startup": w.startup}
    # a test id can embed the project's absolute path (werkzeug parametrizes on a file path): in a copy, map ids
    # back to the original tree's for the collected-set check and the test list, and forward for the request
    to_copy = {}
    if root is not None and Path(root) != ctx.root:
        pairs = []
        for a, b in ((str(root), str(ctx.root)),):
            for f in (lambda x: x, lambda x: x.replace("\\", "\\\\"), lambda x: x.replace("\\", "\\\\\\\\"),
                      lambda x: x.replace("\\", "/")):
                pairs.append((f(a), f(b)))
        pairs.sort(key=lambda ab: -len(ab[0]))

        def back(t):
            for a, b in pairs:
                if a in t:
                    return t.replace(a, b)
            return t
        for t in w.ready["tests"]:
            to_copy[back(t)] = t
        got = set(to_copy)
    else:
        got = set(w.ready["tests"])
    if ctx.base_tests is not None and got != ctx.base_tests:
        gone, new = sorted(ctx.base_tests - got), sorted(got - ctx.base_tests)
        w.close()
        if mutant_on:
            return {"verdict": "killed (collection)", "detail": f"collected set changed: -{gone[:2]} +{new[:2]}",
                    "cost": time.perf_counter() - t0, "startup": w.startup}
        return {"verdict": "tool error", "detail": "no-mutant collection differs", "cost": time.perf_counter() - t0}
    if to_copy:
        tests = [to_copy.get(t, t) for t in tests]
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
             tests_run=r["tests_run"], activations=r["activations"], teardown_error=r.get("teardown_error"),
             child=r.get("child"), activations_child=r.get("activations_child"))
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

def cpu_load(dt=2.0):
    """Machine-wide CPU busy % (psutil: host_processor_info on macOS)."""
    import psutil
    return psutil.cpu_percent(interval=dt)


def wait_quiet(cpu=60.0):
    t0 = time.perf_counter()
    while cpu_load() > cpu:
        time.sleep(10)
    return time.perf_counter() - t0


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
def reach_stratum(B, m):
    mid = m["id"]
    if m["region"] == "import-time":
        return "import-child" if mid in B.child_reach else "import-other"
    if mid in B.collection_reached:
        return "collection"
    p, c = mid in B.parent_reach, mid in B.child_reach
    return "both" if p and c else "child-only" if c else "parent-only" if p else "uncovered"


def phase_sample(ctx):
    """Strata by where the coverage run saw the mutation point execute: only in children, in both, only in the
    worker (control), and import-time points that children execute when they import the module."""
    muts = ctx.load("mutants.json")["mutants"]
    B = Base(ctx, LIFETIME, child=True)
    rng = random.Random(ctx.p["seed"])
    pop = defaultdict(list)
    for m in muts:
        pop[reach_stratum(B, m)].append(m["id"])
    pick = {}
    if ctx.p.get("sample_all"):
        for st, ids in pop.items():
            for mid in ids:
                pick[mid] = st
    for st, n in ({} if ctx.p.get("sample_all") else STRATA).items():
        ids = sorted(pop.get(st, []))
        for mid in rng.sample(ids, min(n, len(ids))):
            pick[mid] = st
    sample = []
    for m in muts:
        if m["id"] in pick:
            m = dict(m)
            m["stratum"] = pick[m["id"]]
            sample.append(m)
    info = {"seed": ctx.p["seed"], "population": len(muts), "strata_population": {k: len(v) for k, v in pop.items()},
            "strata_sample": dict(Counter(pick.values())),
            "tests": len(B.tests), "tests_reaching_children": len(B.child_tests),
            "child_reach_points": len(B.child_reach), "parent_reach_points": len(B.parent_reach)}
    ctx.save("sample.json", {"info": info, "sample": sample})
    print(f"[{ctx.name}] sample: {json.dumps(info, indent=1)}")


# --------------------------------------------------------------------------------- audited
class Warm:
    """One warm worker under v0.7 rules: warm-up on every (re)start, gc.freeze() after it (swap mode: the
    live-function index is built right before), boundary gc, narrowed recycle trigger."""

    def __init__(self, ctx, B, variant):
        self.ctx, self.B, self.variant = ctx, B, variant
        self.mode = VARIANTS[variant]["mode"]
        self.children = VARIANTS[variant]["children"]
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
                    self.w = Worker(self.ctx, lifetime=LIFETIME, mode=self.mode, children=self.children)
                break
            except (Timeout, Crash) as e:
                # a start-up crash is environmental here (it happened only while the machine's commit limit was
                # exhausted: STATUS_DLL_INIT_FAILED); retry instead of losing the pool thread
                self.ctx.stat("warm_start_" + ("timeout" if isinstance(e, Timeout) else "crash"))
                if attempt == 2:
                    raise
                time.sleep(5)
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
    if not cov:
        rec.update(path="none", final={"verdict": "no coverage", "detail": "no covering test"}, cost=0.0)
        ctx.stat("no_coverage")
        return rec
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
                       "sess_setup_raised": r.get("sess_setup_raised"), "swap": r.get("swap"),
                       "child": r.get("child"), "activations_parent": r.get("activations_parent"),
                       "activations_child": r.get("activations_child")}
        ch = r.get("child") or {}
        if ch:
            ctx.stat("child_procs", ch.get("children", 0))
            if ch.get("child_hit_procs"):
                ctx.stat("runs_child_activated")
                if not r.get("activations_parent"):
                    ctx.stat("runs_child_only_activation")
            if ch.get("unbootstrapped"):
                ctx.stat("runs_unbootstrapped_python_child")
                ctx.event("unbootstrapped-child", mutant=mid, exes=ch.get("unbootstrapped_exes"))
            if ch.get("born_alive"):
                ctx.stat("runs_child_born_alive")
            if ch.get("foreign_hits"):
                ctx.stat("runs_foreign_child_hits")
                ctx.event("foreign-child-hits", mutant=mid, mids=ch["foreign_hits"])
            if ch.get("errors"):
                ctx.event("child-bootstrap-error", mutant=mid, errors=ch["errors"])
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
    born_alive = bool(r and (r.get("child") or {}).get("born_alive")) and variant.startswith("prop")
    trig = r and (r.get("sess_setup_activations") or r.get("sess_setup_raised") or born_alive)
    if trig and not rec.get("recycled"):
        # PERF-1 v0.7: activated inside a session fixture's set-up, or that set-up raised
        rc = warm.restart()
        recycle_cost += rc
        rec["cost"] += rc
        rec["recycled_session"] = {"activations": r.get("sess_setup_activations"),
                                   "raised": r.get("sess_setup_raised"), "born_alive": born_alive}
        ctx.stat("warm_recycled")
        ctx.stat("recycle:child-born-alive" if born_alive and not (r.get("sess_setup_activations")
                                                                   or r.get("sess_setup_raised"))
                 else "recycle:session-setup")
    rec["recycle_cost"] = recycle_cost
    return rec


def phase_audited(ctx, variant, pool=1, monitor=True, tag="", limit=0, resume=False):
    sample = ctx.load("sample.json")["sample"]
    prev = {}
    if resume and ctx.has(f"audited-{variant}{tag}.json"):
        old = ctx.load(f"audited-{variant}{tag}.json")
        prev = old["results"]
        print(f"[{ctx.name}] resume: {len(prev)} results kept, {len([m for m in sample if m['id'] not in prev])} to run")
    if limit:
        keep = set(random.Random(ctx.p["seed"] + 3).sample([m["id"] for m in sample], limit))
        sample = [m for m in sample if m["id"] in keep]
    ctx.level = VARIANTS[variant]["level"]
    B = Base(ctx, LIFETIME, child=VARIANTS[variant]["children"], wf=ctx.level == "posix")
    ctx.children = VARIANTS[variant]["children"]
    ctx.stats = Counter()
    ctx.events = []
    ctx.null_cache = {}
    ctx.mon = ResMon(enabled=monitor, per_test=B.tw_per_test)
    out = dict(prev)
    t_start = time.perf_counter()
    jobs = queue.Queue()
    for m in sample:
        if m["id"] not in prev:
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
            ch = (rec.get("warm") or {}).get("child") or {}
            print(f"  [{variant}{tag}] {m['id']} {m['stratum']:12} {m['module']}:{m['line']} {m['op']:16} "
                  f"=> {rec['final']['verdict']}"
                  + (f" [{rec.get('route') or rec.get('escalation')}]" if rec['path'] != 'warm' else "")
                  + (f" reach={sw.get('reach')}" if sw else "")
                  + (f" child[procs={ch.get('children')} hit={ch.get('child_hit_procs')} unboot={ch.get('unbootstrapped')}"
                     f" born_alive={ch.get('born_alive')}]" if ch else "")
                  + (" [recycle:session]" if rec.get("recycled_session") else ""), flush=True)
        warm.close()

    threads = [threading.Thread(target=loop) for _ in range(pool)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    mon = ctx.mon
    if prev:
        for k, v in old["stats"].items():
            ctx.stats[k] += v
        ctx.events = old["events"] + ctx.events
    res = {"results": out, "stats": dict(ctx.stats), "resumed_from": len(prev), "events": ctx.events, "null_cache": ctx.null_cache,
           "elapsed": time.perf_counter() - t_start + (old["elapsed"] if prev else 0), "order_safe": B.safe, "pool": pool,
           "mech": ctx.mech, "level": ctx.level,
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
def oracle_tests(B, m):
    """Every covering test (child-aware coverage), suite order: the oracle stops at the first failure."""
    ts = B.suite_order(B.covering.get(m["id"]) or B.good)
    return ts, 2 * B.budget(ts) + 10


class Copies:
    """Disposable copies of the project for the plain-source oracle (one per pool slot, in scratch)."""

    def __init__(self, ctx, n, tag="cprime"):
        self.ctx = ctx
        self.slots = queue.Queue()
        self.dirs = []
        for i in range(n):
            # short on purpose: a test id can embed the tree's absolute path (werkzeug's test_path[<abs path>]) and
            # pytest replaces a long string id with "<argname><index>" (test_path[path1]), so a copy whose path is
            # longer than the original's changes the collected set and every mutant looks "killed (collection)"
            dst = ctx.scratch / {"cprime": "c", "cprime-check": "k", "cprime-an": "a"}.get(tag, tag) / f"{ctx.name[0]}{i}"
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(ctx.root, dst, ignore=shutil.ignore_patterns(".git"))
            self.dirs.append(dst)
            self.slots.put(dst)
        for d in self.dirs:
            for pc in d.rglob("__pycache__"):
                shutil.rmtree(pc, ignore_errors=True)
        self.hash = tree_hash(self.dirs[0])

    @contextmanager
    def mutated(self, m):
        dst = self.slots.get()
        f = dst / m["file"]
        orig = f.read_bytes()
        try:
            if m is not None and m.get("id"):
                new, _ = mutated_source(orig.decode("utf-8"), m["module"], m["id"])
                f.write_bytes(new.encode("utf-8"))
            yield dst
        finally:
            f.write_bytes(orig)
            # children that were started with an explicit env write bytecode; a .pyc of the mutated source can be
            # taken as valid for the restored one (same size, same mtime second): drop them all
            for pc in dst.rglob("__pycache__"):
                shutil.rmtree(pc, ignore_errors=True)
            self.slots.put(dst)

    def close(self):
        after = [tree_hash(c) for c in self.dirs]
        for c in self.dirs:
            shutil.rmtree(c, ignore_errors=True)
        return all(h == self.hash for h in after)


def oracle_one(ctx, B, m, copies):
    """c': the mutant as plain source in a disposable copy; fresh interpreter; no lysis code anywhere, children
    included (LYSIS_ORACLE_SRC only puts the copy first on a child's sys.path); VER-8 for timeouts."""
    ts, budget = oracle_tests(B, m)
    try:
        with copies.mutated(m) as dst:
            kw = dict(no_instrument=True, root=dst,
                      env_extra={"LYSIS_ORACLE_SRC": str(dst / ctx.p["src"])})
            v = run_fresh(ctx, m["id"], ts, budget, **kw)
            v = ver8(ctx, m["id"], ts, budget, v, **kw)
    except Exception as e:  # noqa: BLE001
        v = {"verdict": "tool error", "detail": f"{type(e).__name__}: {e}"[:300]}
    return v


def phase_oracle(ctx, ids=None):
    s = ctx.load("sample.json")
    byid = {m["id"]: m for m in s["sample"]}
    ids = ids if ids is not None else sorted(byid)
    B = Base(ctx, "run", child=True)
    prev = ctx.load("oracle.json")["results"] if ctx.has("oracle.json") else {}
    todo = [i for i in ids if i not in prev]
    ctx.children = False
    ctx.mon = ResMon(enabled=True, per_test=B.tw_per_test)
    copies = Copies(ctx, POOL)
    # sanity: the unmutated copy passes the child-reaching tests (children really import the copy: see check)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(POOL) as ex:
        res = dict(zip(todo, ex.map(lambda i: oracle_one(ctx, B, byid[i], copies), todo)))
    ctx.mon.stop()
    restored = copies.close()
    prev.update(res)
    ctx.save("oracle.json", {"results": prev, "elapsed": time.perf_counter() - t0, "copies_restored": restored})
    print(f"[{ctx.name}] oracle +{len(todo)} ({time.perf_counter() - t0:.0f}s): "
          f"{Counter(cat(v['verdict']) for v in prev.values())}; copies restored: {restored}")


def phase_oraclecheck(ctx):
    """Does the oracle's copy reach the children? Run the child-reaching tests in a copy whose target package's
    __init__ raises in child processes only: every child-reaching test must fail, and pass in the clean copy."""
    B = Base(ctx, "run", child=True)
    ts = B.suite_order(sorted(B.child_tests))[:40]
    copies = Copies(ctx, 1, tag="cprime-check")
    dst = copies.dirs[0]
    init = dst / ctx.p["pkg"] / "__init__.py"
    orig = init.read_bytes()
    env = {"LYSIS_ORACLE_SRC": str(dst / ctx.p["src"])}
    clean = run_fresh(ctx, "", ts, 3 * B.budget(ts) + 30, stop_first=False, mutant_on=False, no_instrument=True,
                      root=dst, env_extra=env)
    init.write_bytes(b"import os as _o, sys as _s\nif 'pytest' not in _s.modules and 'lysis_spike' not in _s.modules:\n"
                     b"    raise ImportError('oracle check: child imported the copy')\n" + orig)
    poisoned = run_fresh(ctx, "", ts, 3 * B.budget(ts) + 30, stop_first=False, mutant_on=False, no_instrument=True,
                         root=dst, env_extra=env)
    init.write_bytes(orig)
    copies.close()
    out = {"tests": len(ts), "clean_failures": clean.get("failures"), "poisoned_failures": poisoned.get("failures"),
           "not_failing_when_poisoned": sorted(set(ts) - set(poisoned.get("failures") or []))}
    ctx.save("oraclecheck.json", out)
    print(f"[{ctx.name}] oracle check: {len(ts)} child-reaching tests; clean failures {len(clean.get('failures') or [])}; "
          f"poisoned failures {len(poisoned.get('failures') or [])}; not failing {out['not_failing_when_poisoned'][:5]}")


# -------------------------------------------------------------------------------- analyze
def warm_clean(ctx, B, m, mode, children=True):
    """A brand-new warm worker under v0.7 (warm-up + freeze), this mutant only."""
    mid = m["id"]
    ts = B.order([t for t in B.covering.get(mid, []) if t not in B.nonrerun]) if B.ver7a == "narrow" \
        else B.order(B.covering.get(mid, []))
    if not ts:
        return {"verdict": "no coverage"}
    try:
        w = Worker(ctx, lifetime=LIFETIME, mode=mode, children=children)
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
             msg=r.get("msg"), swap=r.get("swap"), child=r.get("child"))
    return v


def final_cat(rec):
    return cat(rec["final"]["verdict"])




# -------------------------------------------------------------------------------- analyze
def phase_analyze(ctx):
    """Per mutant: c' (oracle) vs swap (v0.8) vs prop; every prop/oracle disagreement is re-run: c' twice more,
    prop fresh-import path, and a clean prop warm worker."""
    s = ctx.load("sample.json")
    sample = {m["id"]: m for m in s["sample"]}
    orc = ctx.load("oracle.json")["results"]
    aud = {v: ctx.load(f"audited-{v}.json") for v in VARIANTS if ctx.has(f"audited-{v}.json")}
    B = Base(ctx, LIFETIME, child=True)
    rows = []
    for mid, m in sample.items():
        r = {"id": mid, "stratum": m["stratum"], "module": m["module"], "line": m["line"], "op": m["op"],
             "oracle": cat(orc[mid]["verdict"]) if mid in orc else None}
        for v, d in aud.items():
            rec = d["results"].get(mid)
            if rec:
                r[v] = final_cat(rec)
                r[v + "_path"] = rec["path"] + (f":{rec.get('route') or rec.get('escalation')}" if rec["path"] != "warm" else "")
                w = rec.get("warm") or {}
                r[v + "_act"] = (w.get("activations_parent"), w.get("activations_child"))
                r[v + "_child"] = w.get("child")
        rows.append(r)
    # re-run disagreements
    prev = ctx.load("analysis.json").get("reruns", {}) if ctx.has("analysis.json") else {}
    reruns = dict(prev)
    copies = None
    for r in rows:
        if "prop" not in r or r["oracle"] is None or r["prop"] == r["oracle"] or r["id"] in reruns:
            continue
        if copies is None:
            ctx.children = False
            copies = Copies(ctx, 1, tag="cprime-an")
            ctx.mon = ResMon(enabled=True, per_test=B.tw_per_test)
        m = sample[r["id"]]
        e = {"oracle2": oracle_one(ctx, B, m, copies)["verdict"], "oracle3": oracle_one(ctx, B, m, copies)["verdict"]}
        ctx.children = True
        ctx.level = "posix"
        ts = B.order(B.covering.get(m["id"], []))
        f = run_fresh(ctx, m["id"], ts, 2 * B.budget(ts) + 10)
        e["prop_fresh"] = f["verdict"]
        e["prop_fresh_child"] = f.get("child")
        wc = warm_clean(ctx, B, m, "swap", children=True)
        e["prop_warm_clean"] = wc["verdict"]
        e["prop_warm_clean_child"] = wc.get("child")
        ctx.children = False
        reruns[r["id"]] = e
        print(f"  rerun {r['id']} {r['stratum']} oracle={r['oracle']} prop={r['prop']} -> {e}", flush=True)
    if copies is not None:
        copies.close()
        ctx.mon.stop()
    summary = {}
    for st in list(STRATA) + ["all"]:
        rs = [r for r in rows if st == "all" or r["stratum"] == st]
        row = {"n": len(rs), "oracle": dict(Counter(r["oracle"] for r in rs))}
        for v in aud:
            have = [r for r in rs if v in r and r["oracle"] is not None]
            row[v] = {"verdicts": dict(Counter(r[v] for r in have)),
                      "disagree": sum(1 for r in have if r[v] != r["oracle"]),
                      "flips": sum(1 for r in have if flip(r[v], r["oracle"])),
                      "missed_kills": sum(1 for r in have if r["oracle"] in DETECTED and r[v] not in DETECTED),
                      "false_kills": sum(1 for r in have if r[v] in DETECTED and r["oracle"] in UNDETECTED),
                      "paths": dict(Counter(r[v + "_path"] for r in have)),
                      "child_activated": sum(1 for r in have if (r.get(v + "_act") or (0, 0))[1]),
                      "child_only_activation": sum(1 for r in have if (r.get(v + "_act") or (0, 0))[1]
                                                   and not (r.get(v + "_act") or (0, 0))[0])}
        summary[st] = row
    stats = {v: d["stats"] for v, d in aud.items()}
    out = {"rows": rows, "reruns": reruns, "summary": summary, "stats": stats,
           "elapsed": {v: d["elapsed"] for v, d in aud.items()},
           "warm_cost_median": {v: _median([rec.get("cost", 0) for rec in d["results"].values()
                                            if rec["path"] == "warm"]) for v, d in aud.items()},
           "child_tests": len(B.child_tests), "tests": len(B.tests),
           "coverage_children": ctx.load("baseline.json").get("child_cov", {}).get("summary")}
    ctx.save("analysis.json", out)
    for st, row in summary.items():
        print(f"[{ctx.name}] {st:12} n={row['n']:3} oracle={row['oracle']}")
        for v in aud:
            x = row[v]
            print(f"      {v:15} disagree={x['disagree']} flips={x['flips']} missed_kills={x['missed_kills']} "
                  f"false_kills={x['false_kills']} child_act={x['child_activated']} {x['verdicts']}")


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else None


# --------------------------------------------------------------------------------- timing
def phase_timing(ctx, reps=3):
    """Cost of propagation with no mutant active (best of `reps`, one warm worker per measurement, idle machine):
    the child-reaching tests with children off vs the bootstrap in 'off' mode; the mutated-module build a child
    pays in 'mut' mode (offline); and the coverage run of those tests with and without child coverage."""
    B = Base(ctx, LIFETIME, child=True)
    ts = B.suite_order(sorted(B.child_tests))
    res = {"tests": len(ts)}
    for children in (False, True):
        best, info = None, None
        for _ in range(reps):
            w = Worker(ctx, lifetime=LIFETIME, mode="swap", children=children)
            r = w.request({"op": "run", "mutant": "", "tests": ts, "stop_first": False}, 3600)
            w.close()
            if best is None or r["run_elapsed"] < best:
                best, info = r["run_elapsed"], r.get("child")
        res["children" if children else "plain"] = {"best": best, "child": info}
    n = (res["children"]["child"] or {}).get("children") or 0
    res["per_child_ms"] = 1000 * (res["children"]["best"] - res["plain"]["best"]) / n if n else None
    # mut-mode build in a child: parse + ProbeApplier + compile of the whole module, per sampled child mutant
    from lysis_spike.swap import ProbeApplier
    import ast as _ast
    builds = []
    for m in ctx.load("sample.json")["sample"]:
        if m["stratum"] not in ("child-only", "both"):
            continue
        src = (ctx.root / m["file"]).read_text(encoding="utf-8")
        t0 = time.perf_counter()
        tree = _ast.parse(src)
        ap = ProbeApplier(m["module"], m["id"])
        tree = ap.visit(tree)
        _ast.fix_missing_locations(tree)
        compile(tree, m["file"], "exec", dont_inherit=True)
        t1 = time.perf_counter()
        compile(src, m["file"], "exec", dont_inherit=True)
        builds.append((t1 - t0, time.perf_counter() - t1))
    res["mut_build_ms_median"] = 1000 * _median([b[0] for b in builds]) if builds else None
    res["plain_compile_ms_median"] = 1000 * _median([b[1] for b in builds]) if builds else None
    # coverage of the child-reaching tests: worker-only vs with child coverage (guard overlay in each child)
    for children in (False, True):
        best = None
        for _ in range(reps):
            w = Worker(ctx, lifetime="run", children=children)
            t0 = time.perf_counter()
            r = w.request({"op": "run", "mutant": "", "tests": ts, "stop_first": False}, 3600)
            w.close()
            best = min(best or 1e9, r["run_elapsed"])
        res["guard_" + ("children" if children else "plain")] = best
    res["startup_plain_ms"], res["startup_boot_ms"] = _startup_ms(ctx)
    ctx.save("timing.json", res)
    print(f"[{ctx.name}] timing: {json.dumps(res, indent=1, default=str)[:3000]}")


def _startup_ms(ctx, n=15):
    """Interpreter start-up with the .pth installed: no token (every Python start in the venv pays this) vs an 'off'
    token (each child of a lysis run)."""
    tok_dir = ctx.tmp / "startup-ctrl"
    tok_dir.mkdir(exist_ok=True)
    tok = json.dumps({"dir": str(tok_dir), "mode": "off", "mid": "", "module": "", "targets": [], "excludes": []})
    out = []
    for env_tok in (None, tok):
        env = dict(os.environ)
        env.pop("LYSIS_CHILD", None)
        if env_tok:
            env["LYSIS_CHILD"] = env_tok
        ts = []
        for _ in range(n):
            t0 = time.perf_counter()
            subprocess.run([str(ctx.py), "-c", "pass"], env=env, check=True)
            ts.append(time.perf_counter() - t0)
        out.append(1000 * _median(ts))
    shutil.rmtree(tok_dir, ignore_errors=True)
    return out


# -------------------------------------------------------------------------------- floor (PERF-6, EXE-4)
def _bytecode_shipped(py):
    """How much of the stdlib and of the venv's site-packages ship bytecode (EXE-4, PERF-6)."""
    code = ("import sysconfig, pathlib, sys, json\nout = {}\n"
            "for k in ('stdlib', 'purelib'):\n"
            "    root = pathlib.Path(sysconfig.get_paths()[k])\n"
            "    pys = [p for p in root.rglob('*.py') if 'site-packages' not in p.parts or k == 'purelib']\n"
            "    tag = sys.implementation.cache_tag\n"
            "    have = sum(1 for p in pys if (p.parent / '__pycache__' / f'{p.stem}.{tag}.pyc').exists())\n"
            "    out[k] = [have, len(pys)]\n"
            "print(json.dumps(out))")
    return json.loads(subprocess.run([str(py), "-I", "-c", code], capture_output=True, text=True).stdout)


def phase_floor(ctx, reps=5):
    """PERF-6 / EXE-4 on macOS: fresh-worker start-up to a collected suite (interpreter, pytest, conftests, collection),
    with bytecode disabled (-B: the Linux spike's harness), with a cold lysis cache (emptied before each start) and with
    a warm one. Median of `reps`, quiet machine, no mutant, no child propagation."""
    import psutil
    res = {"bytecode_shipped": _bytecode_shipped(ctx.py), "reps": reps}
    cache = Path(WORK) / "pycache-floor" / ctx.name
    saved = (ctx.bytecode, ctx.pycache)
    for mode in ("off", "cold", "warm"):
        ctx.bytecode = "off" if mode == "off" else "prefix"
        ctx.pycache = str(cache)
        if mode == "warm":
            Worker(ctx, lifetime="run", mode="swap", children=False).close()     # fill once
        ts, cpu = [], []
        for _ in range(reps):
            if mode == "cold":
                shutil.rmtree(cache, ignore_errors=True)
            w = Worker(ctx, lifetime="run", mode="swap", children=False)
            ts.append(w.startup)
            try:
                wp = worker_host_pid(w.pid)
                c = psutil.Process(wp).cpu_times()
                cpu.append(c.user + c.system)
            except Exception:  # noqa: BLE001
                pass
            w.close()
        res[mode] = {"median_s": _median(ts), "all": [round(t, 2) for t in ts],
                     "cpu_median_s": _median(cpu) if cpu else None}
        print(f"[{ctx.name}] floor {mode}: median {res[mode]['median_s']:.2f}s cpu {res[mode]['cpu_median_s']} {res[mode]['all']}",
              flush=True)
    ctx.bytecode, ctx.pycache = saved
    res["cache_files"] = sum(1 for _ in cache.rglob("*.pyc"))
    res["machine"] = {"cpus": os.cpu_count(), "load": cpu_load(1.0)}
    ctx.save("floor.json", res)


# -------------------------------------------------------------------------------- orphans
def _tree(pid):
    return [p for p, _ in proc_tree(pid)]


def _alive(pids):
    from lysis_spike.child import alive
    return alive(pids)


class _Watch:
    """Every descendant of a root process, polled every 0.1 s until stop(), keyed (pid, start time) so a reused
    pid is not miscounted. It also follows the children of every process it has seen, so after the root dies a
    child spawned in the instant before the kill (which a single snapshot misses) is still found."""

    def __init__(self, root):
        self.seen = {}
        self.root = root
        self.stop_ev = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    @staticmethod
    def _start(pid):
        return macproc.start_time(pid)

    def _scan(self):
        for r in [self.root] + [p for p, _ in list(self.seen)]:
            for c, cl in proc_tree(r):
                st = self._start(c)
                if st is not None and (c, st) not in self.seen:
                    self.seen[(c, st)] = cl[-90:]

    def _run(self):
        while not self.stop_ev.is_set():
            self._scan()
            time.sleep(0.1)

    def stop(self):
        self.stop_ev.set()
        self.t.join()
        self._scan()

    def alive(self):
        return [(p, st) for (p, st) in list(self.seen) if self._start(p) == st]


def _kill_pids(pids):
    for p in pids:
        try:
            os.kill(p, 9)
        except OSError:
            pass


MECHS = ["none", "pgroup", "track", "resp"]


def _now_ticks():
    return time.time() - 0.5


def _venv_procs(ctx, since):
    """Every live process started after `since` that runs this project's code or interpreter, found by scanning the
    whole process table, not by parentage: a double-forked daemon's middle process exits within milliseconds and the
    daemon is re-parented to launchd. The reaper and this harness are not counted."""
    out = []
    keys = (str(ctx.py), str(ctx.root), "lysis_spike", "childpkg")
    for p in macproc.all_pids():
        if p == os.getpid():
            continue
        i = macproc.info(p)
        if i is None or i["zombie"] or i["start"] < since:
            continue
        argv = macproc.argv(p)
        s_ = " ".join(argv)
        if not any(k in s_ for k in keys) or any(a.endswith(("reaper.py", "run_macos.py")) for a in argv):
            continue
        out.append((p, s_[-90:]))
    return out


def phase_orphans(ctx, reps=5):
    """EXE-7 for descendants, per containment mechanism. (a) The worker is SIGKILLed (a warm timeout, an OOM
    kill) while the child-reaching tests have children running; (b) the supervisor itself is SIGKILLed. Count the
    worker's descendants (and the worker) still alive afterwards. Survivors are cleaned up after each count."""
    B = Base(ctx, LIFETIME, child=True)
    ts = B.suite_order(sorted(B.child_tests))
    flt = os.environ.get("LYSIS_ORPHAN_TESTS")   # e.g. 'setsid,daemon': only tests whose id contains one
    sfx = ""
    if flt:
        ts = [t for t in ts if any(k in t for k in flt.split(","))]
        sfx = "@" + flt
    res = {}
    mechs = [m for m in (os.environ.get("LYSIS_MECHS") or ",".join(MECHS)).split(",") if m]
    for mech in mechs:
        ctx.mech = mech
        rows = []
        for i in range(reps):
            since = _now_ticks()
            w = Worker(ctx, lifetime=LIFETIME, mode="swap", children=True)
            wpid = worker_host_pid(w.pid)
            watch = _Watch(w.pid)
            w.proc.stdin.write(json.dumps({"op": "run", "mutant": "", "tests": ts, "stop_first": False}) + "\n")
            w.proc.stdin.flush()
            tree, t0 = [], time.perf_counter()
            while time.perf_counter() - t0 < 60:   # wait until a test has a child running
                time.sleep(0.2)
                tree = _tree(wpid)
                if len(tree) >= 1 and time.perf_counter() - t0 > 1.5 + 0.7 * i:
                    break
            os.kill(wpid, 9)
            if mech == "pgroup":
                # the mechanism: the supervisor sees its worker die and kills the worker's process group
                try:
                    w.proc.wait(5)
                    os.killpg(w.proc.pid, signal.SIGKILL)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            time.sleep(3)
            watch.stop()
            left = [k for k in watch.alive() if k[0] != w.pid]
            vs = _venv_procs(ctx, since)
            rows.append({"descendants_at_kill": len(tree), "descendants_seen": len(watch.seen),
                         "survivors": len(left), "survivor_cmds": sorted({watch.seen[k] for k in left})[:3],
                         "venv_survivors": len(vs), "venv_survivor_cmds": sorted({c for _, c in vs})[:3]})
            _kill_pids([p for p, _ in left] + [p for p, _ in vs])
            w.kill()
        res[f"kill_worker:{mech}{sfx}"] = rows
        print(f"[{ctx.name}] orphans kill-worker {mech}: {[r['survivors'] for r in rows]} venv {[r['venv_survivors'] for r in rows]} "
              f"{rows[0]['survivor_cmds'] or rows[0]['venv_survivor_cmds']}",
              flush=True)
        rows = []
        for i in range(reps):
            code = (f"import sys, json, time; sys.path.insert(0, {str(HERE)!r}); import run_macos as rc; "
                    f"ctx = rc.Ctx({ctx.name!r}, {str(ctx.scratch)!r}, tag='orph'); ctx.mech = {mech!r}; "
                    f"w = rc.Worker(ctx, lifetime='worker', mode='swap', children=True); "
                    f"w.proc.stdin.write(json.dumps({{'op': 'run', 'mutant': '', 'tests': {ts!r}, "
                    f"'stop_first': False}}) + '\\n'); w.proc.stdin.flush(); "
                    f"print(rc.worker_host_pid(w.pid), flush=True); time.sleep(600)")
            since = _now_ticks()
            sup = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, text=True)
            wpid = int(sup.stdout.readline())
            watch = _Watch(sup.pid)
            tree, t0 = [], time.perf_counter()
            while time.perf_counter() - t0 < 60:
                time.sleep(0.2)
                tree = _tree(wpid)
                if len(tree) >= 1 and time.perf_counter() - t0 > 1.5 + 0.7 * i:
                    break
            sup.kill()
            sup.wait()
            time.sleep(8)     # the worker's own watchdog exits 5 s after its pipe closes
            watch.stop()
            left = watch.alive()
            wl = [k for k in left if k[0] == wpid]
            vs = _venv_procs(ctx, since)
            rows.append({"processes_at_kill": len(tree) + 1, "descendants_seen": len(watch.seen),
                         "survivors": len(left), "worker_survived": bool(wl),
                         "survivor_cmds": sorted({watch.seen[k] for k in left})[:3],
                         "venv_survivors": len(vs), "venv_survivor_cmds": sorted({c for _, c in vs})[:3]})
            _kill_pids([p for p, _ in left] + [p for p, _ in vs])
        res[f"kill_supervisor:{mech}{sfx}"] = rows
        print(f"[{ctx.name}] orphans kill-supervisor {mech}: {[r['survivors'] for r in rows]} "
              f"venv {[r['venv_survivors'] for r in rows]} {rows[0]['survivor_cmds'] or rows[0]['venv_survivor_cmds']}",
              flush=True)
    ctx.mech = "resp"
    prev = ctx.load("orphans.json") if ctx.has("orphans.json") else {}
    prev.update(res)
    ctx.save("orphans.json", prev)


# ---------------------------------------------------------------------------------- main
PHASES = ["map", "baseline", "sample", "audited", "oracle", "oraclecheck", "analyze", "timing", "orphans", "floor"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, choices=list(PROJECTS))
    ap.add_argument("--scratch", default=SCRATCH)
    ap.add_argument("--phase", required=True)
    ap.add_argument("--variant", default="prop", choices=list(VARIANTS))
    ap.add_argument("--pool", type=int, default=2)
    ap.add_argument("--tag", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--mech", default="resp", choices=MECHS)
    ap.add_argument("--bytecode", default="prefix", choices=["prefix", "off"])
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()
    # No ReportCrash .ips files or "Python quit unexpectedly" dialogs for anything this harness starts (plain pytest
    # baselines, the oracle, mech "none" workers included); inherited by every descendant. See macproc.
    macproc.suppress_crash_reports()
    ctx = Ctx(args.project, args.scratch)
    ctx.mech = args.mech
    ctx.bytecode = args.bytecode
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
            phase_audited(ctx, args.variant, pool=args.pool, tag=args.tag, limit=args.limit, resume=args.resume)
        else:
            globals()[f"phase_{ph}"](ctx)
        if ph == "baseline":
            rd = ctx.load("baseline.json")["ready"]
            ctx.base_collect_errors = len(rd["collect_errors"])
            ctx.base_tests = set(rd["tests"])
        if ph == "map":
            ctx.mod_of = {m["id"]: m["module"] for m in ctx.load("mutants.json")["mutants"]}
        print(f"===== [{ctx.name}] phase {ph} done in {time.perf_counter() - t0:.0f}s", flush=True)
    after = tree_hash(ctx.root)
    print(f"[{ctx.name}] tree hash before {before} after {after} -> {'UNCHANGED' if before == after else 'CHANGED!'}")
    with open(ctx.out / "treehash.log", "a") as f:
        f.write(f"{time.strftime('%H:%M:%S')} {','.join(phases)} {args.variant} {args.tag} {args.mech} {before} {after}\n")
    return 0 if before == after else 1


if __name__ == "__main__":
    sys.exit(main())
