"""PROTOTYPE (throwaway): EXE-6, the active mutant in child interpreters that tests spawn. macOS port of the
Linux spike's module: /proc reads go through macproc (libproc), and the bootstrap redirects bytecode to lysis's
cache (v0.13 EXE-4: sys.pycache_prefix from the token) instead of disabling it.

Linux port.

Under code swap (INS-6) the mutant lives only in the warm worker's memory: a child interpreter imports the
original code. This module carries the worker's mutant state into every child, grandchildren included.
It starts from the Windows mechanism of the subprocess spike (token + .pth bootstrap) and adds what POSIX
process creation needs. Which parts are on is set per run by the token's "level":

  level "win"   the Windows mechanism as written, run on Linux: the token is os.putenv()'d (inherited by every
                child that gets the C environment) and the .pth bootstrap reads it. Nothing is wrapped: Windows
                wrapped _winapi.CreateProcess, which does not exist here.
  level "posix" adds, in the worker and in every bootstrapped child:
     spawn     wrappers around every POSIX call that takes an explicit environment, which add the token to it
               and record the spawn: _posixsubprocess.fork_exec (subprocess, multiprocessing spawn and
               forkserver start-up), os.posix_spawn / os.posix_spawnp (subprocess's posix_spawn path, taken
               when the interpreter was built with POSIX_SPAWN_CLOSEFROM), os.execve (os.exec*e, os.spawn*e,
               os.execvpe). Calls that take no environment (os.system, env=None, os.execv) inherit the C
               environment, which holds the token.
     at-fork   os.register_at_fork(after_in_child=...): a child created by fork() WITHOUT exec (multiprocessing
               'fork', os.fork, forkserver's children) runs no .pth. It inherits the parent's memory, so it
               already runs the mutant (swapped code, or the child's mutant module), but its probe hits and
               coverage would land in a copy of the parent's in-memory counters and be lost. The hook resets
               the counters, redirects hits and coverage to the control dir under the child's own pid, and
               records the fork ("started" with fork=True).
  level "posix" in the worker also stops multiprocessing's forkserver at every mutant start and boundary
                (worker.py): the server is a long-lived exec'd child, armed with the token in force when it
                started, and every later multiprocessing child is forked from it.

Parent side (the worker, `Parent`):
  token     One env var, LYSIS_CHILD, holding JSON: the control dir, mode (off | cov | mut), mutant id and module,
            target prefixes, level. os.putenv() only: in the C environment children inherit, NOT in os.environ,
            so tests don't see it and os.environ.clear() doesn't remove it (VER-6). Re-put on every state change.
  spawns    The wrappers record each spawn (pid, executable, whether it looks like Python), so a Python child
            that never bootstrapped (-S, another interpreter, killed in start-up) is counted.
  epoch     An 8-byte mmap'd file the worker writes the current test index into (coverage mode): children read
            it on every new reach (fork children inherit the mapping).
  harvest   Reads the records children appended to the control dir since the last harvest.

Child side (`bootstrap`, run from a .pth file at interpreter start-up, before any user code):
  - reads the token, removes it from os.environ (child code sees the env the test passed) and re-puts it hidden,
    sets sys.dont_write_bytecode (EXE-4), installs the spawn wrappers and at-fork hook (level posix), records
    "started" (with argv, so multiprocessing's resource tracker and forkserver can be told apart);
  - mut: a meta-path finder serves the ONE mutated module, compiled from source with the mutant and its
    activation probe (swap.ProbeApplier on the whole module). The probe writes a record on the first hit in
    this process, immediately (a SIGKILLed child skips atexit). It also records "loaded" when it builds the
    mutated module;
  - cov: guard-instrumented overlay for the target packages with a recorder that appends (epoch, mutant id)
    the first time it sees the pair;
  - off: nothing but "started" and propagation.
  It never writes to stdout/stderr (tests compare a child's stderr with b"").
"""
import json
import os
import struct
import sys
import time

ENV = "LYSIS_CHILD"
_OUTS = []          # every _Out of this process: re-pointed at the child's own files after fork()


def _looks_python(exe):
    import re
    base = os.path.basename(exe or "").lower().removesuffix(".exe")
    return bool(re.fullmatch(r"(python|pythonw|py)(\d+(\.\d+)?)?", base))


def _s(x):
    return os.fsdecode(x) if isinstance(x, (bytes, bytearray)) else str(x)


class _Out:
    """Append-only JSON lines in the control dir; one file per process, flushed per record."""

    def __init__(self, d, kind):
        self.d, self.kind = d, kind
        self.pid = os.getpid()
        self.f = None
        _OUTS.append(self)

    def write(self, obj):
        try:
            if self.f is None or self.pid != os.getpid():
                self.pid = os.getpid()
                self.f = open(os.path.join(self.d, f"{self.kind}-{self.pid}.jsonl"), "a", encoding="utf-8")
            self.f.write(json.dumps(obj) + "\n")
            self.f.flush()
        except Exception:  # noqa: BLE001 - never disturb the program under test
            pass

    def after_fork(self):
        self.f = None           # the inherited file object is the parent's file: never write to it here
        self.pid = os.getpid()


# ============================================================================ POSIX spawn wrappers
def _add_token_list(env_list, tok):
    pre = (ENV + "=").encode()
    out = [e for e in env_list if not bytes(e).startswith(pre)]
    out.append(pre + tok.encode())
    return out


def _add_token_map(env, tok):
    e = dict(env)
    e[ENV] = tok
    return e


def install_posix_wrappers(get_token, out):
    """Wrap every call that passes an explicit environment to a new program. Idempotent."""
    import _posixsubprocess

    def record(pid, exe, argv, explicit, how):
        try:
            exe = _s(exe)
            argv = [_s(a) for a in (argv or [])][:8]
            out.write({"spawn": pid, "by": os.getpid(), "exe": exe, "python": _looks_python(exe),
                       "explicit_env": explicit, "cmd": " ".join(argv)[:200], "how": how, "t": time.time()})
        except Exception:  # noqa: BLE001
            pass

    orig_fe = getattr(_posixsubprocess.fork_exec, "__lysis_orig__", _posixsubprocess.fork_exec)

    def fork_exec(*a, **kw):
        a = list(a)
        explicit = a[5] is not None        # env_list: same position in CPython 3.10-3.15
        if explicit:
            a[5] = _add_token_list(a[5], get_token())
        pid = orig_fe(*a, **kw)
        exes = a[1] or []
        record(pid, exes[0] if exes else (a[0] or ["?"])[0], a[0], explicit, "fork_exec")
        return pid

    fork_exec.__lysis_orig__ = orig_fe
    _posixsubprocess.fork_exec = fork_exec
    sp = sys.modules.get("subprocess")
    if sp is not None and getattr(sp, "_fork_exec", None) is not None:
        sp._fork_exec = fork_exec           # 3.11+: subprocess binds it at import

    for name in ("posix_spawn", "posix_spawnp"):
        orig = getattr(os, name, None)
        if orig is None:
            continue
        orig = getattr(orig, "__lysis_orig__", orig)

        def make(orig=orig, name=name):
            def spawn(path, argv, env, *a, **kw):
                explicit = env is not None
                if explicit:
                    env = _add_token_map(env, get_token())
                pid = orig(path, argv, env, *a, **kw)
                record(pid, path, argv, explicit, name)
                return pid
            spawn.__lysis_orig__ = orig
            return spawn
        setattr(os, name, make())

    orig_ev = getattr(os.execve, "__lysis_orig__", os.execve)

    def execve(path, args, env):
        try:
            record(os.getpid(), path, args, True, "execve")
        except Exception:  # noqa: BLE001
            pass
        return orig_ev(path, args, _add_token_map(env, get_token()))

    execve.__lysis_orig__ = orig_ev
    os.execve = execve


_FORK_HOOK = []


def install_fork_hook(fn):
    """os.register_at_fork cannot be undone: register one trampoline, swap what it calls."""
    if not _FORK_HOOK:
        def tramp():
            for o in _OUTS:
                o.after_fork()
            if _FORK_HOOK[0] is not None:
                try:
                    _FORK_HOOK[0]()
                except Exception:  # noqa: BLE001
                    pass
        os.register_at_fork(after_in_child=tramp)
        _FORK_HOOK.append(fn)
    else:
        _FORK_HOOK[0] = fn


def _proc_cmd(pid):
    from lysis_spike import macproc
    return " ".join(macproc.argv(pid))[:200]


# ============================================================================ parent (worker)
class Parent:
    def __init__(self, ctrl_dir, targets, excludes=(), level="posix", switch=None, cov_switch_factory=None):
        import mmap
        self.dir = ctrl_dir
        os.makedirs(ctrl_dir, exist_ok=True)
        self.targets = list(targets)
        self.excludes = list(excludes)
        self.level = level
        ep = os.path.join(ctrl_dir, "epoch")
        with open(ep, "wb") as f:
            f.write(b"\0" * 8)
        self._epf = open(ep, "r+b")
        self.mm = mmap.mmap(self._epf.fileno(), 8)
        self.state = {"mode": "off", "mid": "", "module": ""}
        self.tok = ""
        self.offsets = {}
        self.out = _Out(ctrl_dir, "spawn")
        self.switch = switch
        self.set("off")
        if level == "posix":
            install_posix_wrappers(lambda: self.tok, self.out)
            install_fork_hook(self._after_fork)

    def _after_fork(self):
        """A fork of the WORKER (multiprocessing 'fork', os.fork in a test): it runs the swapped mutant code
        already; send its evidence to the control dir."""
        d, st = self.dir, self.state
        _Out(d, "started").write({"pid": os.getpid(), "ppid": os.getppid(), "mode": st["mode"], "mid": st["mid"],
                                  "fork": True, "argv": [], "exe": sys.executable, "flags": "", "t": time.time()})
        sw = self.switch
        if sw is None:
            return
        hit_out = _Out(d, "hit")
        sw.hits.clear()
        seen = set()

        def watch(mid):
            if mid not in seen:
                seen.add(mid)
                hit_out.write({"pid": os.getpid(), "mid": mid, "t": time.time(), "fork": True})
        sw.watch = watch
        if st["mode"] == "cov":
            sw.id = _ChildRecorder(_Out(d, "cov"), self.mm, wf=True)

    def set(self, mode, mid="", module=""):
        self.state = {"mode": mode, "mid": mid, "module": module}
        self.tok = json.dumps({"dir": self.dir, "mode": mode, "mid": mid, "module": module,
                               "targets": self.targets, "excludes": self.excludes, "level": self.level,
                               "pycache": sys.pycache_prefix})
        os.putenv(ENV, self.tok)       # C environment only: inherited, invisible to os.environ
        if self.level == "posix":      # long-lived children read the CURRENT state (not their birth token)
            tmp = os.path.join(self.dir, "state.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(self.tok)
            os.replace(tmp, os.path.join(self.dir, "state.json"))

    def set_epoch(self, n):
        struct.pack_into("<q", self.mm, 0, n)

    def harvest(self):
        out = {"started": [], "hit": [], "cov": [], "spawn": [], "count": [], "error": [], "loaded": []}
        try:
            names = os.listdir(self.dir)
        except OSError:
            return out
        for n in names:
            if not n.endswith(".jsonl"):
                continue
            kind = n.split("-", 1)[0]
            p = os.path.join(self.dir, n)
            off = self.offsets.get(n, 0)
            try:
                with open(p, "rb") as f:
                    f.seek(off)
                    data = f.read()
            except OSError:
                continue
            end = data.rfind(b"\n") + 1   # a partial last line stays for the next harvest
            self.offsets[n] = off + end
            for line in data[:end].splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if kind in out:
                    out[kind].append(rec)
        return out


INFRA = (("resource_tracker", "multiprocessing.resource_tracker"), ("forkserver", "multiprocessing.forkserver"))


def infra_kind(argv):
    s = " ".join(argv or [])
    for k, pat in INFRA:
        if pat in s:
            return k
    return None


def summarize(h, mid=None):
    """Reduce one harvest to the facts a verdict and the trust report need."""
    started = {r["pid"]: r for r in h["started"]}
    py_spawns = [s for s in h["spawn"] if s["python"] and s.get("how") != "execve"]
    execd = {s["spawn"] for s in h["spawn"] if s.get("how") == "execve"}
    booted = set(started) | {r.get("ppid") for r in started.values()}
    unboot = [s for s in py_spawns if s["spawn"] not in booted]
    hit_pids = {r["pid"] for r in h["hit"] if mid is None or r["mid"] == mid}
    fork_hit_pids = {r["pid"] for r in h["hit"] if (mid is None or r["mid"] == mid) and r.get("fork")}
    counts = {}
    for r in h["count"]:
        if mid is None or r["mid"] == mid:
            counts[r["pid"]] = counts.get(r["pid"], 0) + r["n"]
    by_child = booted_by_child(h, started)
    return {"children": len(started), "forked": sum(1 for r in started.values() if r.get("fork")),
            "python_spawns": len(py_spawns), "spawns": len(h["spawn"]), "execve": len(execd),
            "spawn_how": _count(s.get("how") for s in h["spawn"]),
            "infra": _count(infra_kind(r.get("argv")) for r in started.values() if infra_kind(r.get("argv"))),
            "unbootstrapped": len(unboot), "unbootstrapped_kinds": _unboot_kinds(unboot),
            "unbootstrapped_exes": sorted({os.path.basename(s["exe"] or "?") for s in unboot})[:5],
            "child_hit_procs": len(hit_pids), "fork_hit_procs": len(fork_hit_pids),
            "child_hits": sum(counts.get(p, 1) for p in hit_pids),
            "grandchildren": sum(1 for r in started.values() if r.get("ppid") in by_child),
            "foreign_hits": sorted({r["mid"] for r in h["hit"] if mid is not None and r["mid"] != mid})[:5],
            "loaded": len({r["pid"] for r in h["loaded"] if mid is None or r["mid"] == mid}),
            "errors": [r.get("error") for r in h["error"]][:3],
            "flags": sorted({r.get("flags", "") for r in started.values()})}


def _count(xs):
    out = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


def _unboot_kinds(unboot):
    """Why a Python child never reported start-up: -S (no site, so no .pth), an interpreter without the
    bootstrap, or neither (it died or was killed during start-up, before site ran: no user code ran either)."""
    import re
    out = {}
    for s in unboot:
        exe = os.path.realpath(s["exe"] or "")
        if re.search(r"(^|\s)-[A-Za-z]*S", s.get("cmd", "").split(".py", 1)[0]):
            k = "no-site"
        elif exe not in (os.path.realpath(sys.executable), os.path.realpath(getattr(sys, "_base_executable", ""))):
            k = "other-interpreter"
        else:
            k = "no-start-record"
        out[k] = out.get(k, 0) + 1
    return out


def booted_by_child(h, started):
    return {s["spawn"] for s in h["spawn"] if s["by"] in started}


def alive(pids):
    """Which of these pids are still running (not zombies)."""
    from lysis_spike import macproc
    return macproc.alive(pids)


# ============================================================================ child
class _ChildSwitch:
    __slots__ = ("id", "hits", "watch", "_out")

    def __init__(self, out):
        self.id = ""
        self.hits = {}
        self.watch = None
        self._out = out

    def hit(self, mid):
        n = self.hits.get(mid, 0)
        self.hits[mid] = n + 1
        if n == 0:
            self._out.write({"pid": os.getpid(), "mid": mid, "t": time.time(),
                             **({"fork": True} if _FORKED else {})})
        return True


_FORKED = False


class _ChildRecorder:
    __slots__ = ("seen", "out", "mm", "wf")

    def __init__(self, out, mm, wf=False):
        self.seen = set()
        self.out = out
        self.mm = mm
        self.wf = wf        # recorded in a fork of the worker: only level posix can see these

    def __eq__(self, mid):
        e = struct.unpack_from("<q", self.mm, 0)[0] if self.mm is not None else -1
        k = (e, mid)
        if k not in self.seen:
            self.seen.add(k)
            self.out.write({"e": e, "mid": mid, **({"wf": 1} if self.wf else {})})
        return False

    __hash__ = None


def _read_state(d):
    """The worker's CURRENT state (level posix): written atomically by Parent.set on every change."""
    try:
        with open(os.path.join(d, "state.json"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


_LOADED = set()     # mutant ids whose mutated module this process built (inherited by its forks)


def bootstrap():
    tok = os.environ.get(ENV)
    if not tok:
        return
    try:
        del os.environ[ENV]           # child code sees exactly the env the test passed
    except KeyError:
        pass
    os.putenv(ENV, tok)               # ... but grandchildren still inherit it
    t = json.loads(tok)
    d = t["dir"]
    err = _Out(d, "error")
    try:
        _bootstrap(t, d, tok)
    except Exception as e:  # noqa: BLE001
        err.write({"pid": os.getpid(), "error": f"{type(e).__name__}: {e}"[:300]})


def _bootstrap(t, d, tok):
    # EXE-4: lysis's -X pycache_prefix / PYTHONPYCACHEPREFIX (or -B) does not reach a child started with an
    # explicit env, -E or -I. v0.13: redirect bytecode to lysis's cache; disable it only when there is none.
    if t.get("pycache"):
        sys.pycache_prefix = t["pycache"]
    else:
        sys.dont_write_bytecode = True
    started = _Out(d, "started")
    flags = "".join(f for f, on in (("I", sys.flags.isolated), ("E", sys.flags.ignore_environment),
                                    ("S", sys.flags.no_site), ("s", sys.flags.no_user_site)) if on)
    argv = list(getattr(sys, "orig_argv", sys.argv))[:8]
    started.write({"pid": os.getpid(), "ppid": os.getppid(), "mode": t["mode"], "mid": t.get("mid", ""),
                   "argv": argv, "exe": sys.executable, "flags": flags, "t": time.time()})
    posix = t.get("level") == "posix"
    cur = {"tok": tok}

    def token():
        """level posix: the worker's current state, not the one this process was born with (a long-lived
        child, such as multiprocessing's forkserver, outlives many mutants)"""
        if posix:
            s_ = _read_state(d)
            if s_:
                cur["tok"] = s_
        return cur["tok"]

    if posix:
        install_posix_wrappers(token, _Out(d, "spawn"))
    mode = t["mode"]
    sw = rec = None
    if posix:
        # one finder for the process's whole life: it serves the mutated module of whatever mutant is active
        # in the worker AT IMPORT TIME (a child born under one mutant can import under the next)
        sw = _install_mutant(t, _Out(d, "hit"), _Out(d, "count"), _Out(d, "loaded"), dynamic=lambda: json.loads(token()))
    elif mode == "mut" and t.get("module"):
        sw = _install_mutant(t, _Out(d, "hit"), _Out(d, "count"), _Out(d, "loaded"))
    if mode == "cov":
        import mmap
        mm = None
        try:
            f = open(os.path.join(d, "epoch"), "rb")
            mm = mmap.mmap(f.fileno(), 8, access=mmap.ACCESS_READ)
        except OSError:
            pass
        from lysis_spike.switch import SWITCH
        from lysis_spike import overlay
        rec = SWITCH.id = _ChildRecorder(_Out(d, "cov"), mm)
        overlay.install(t["targets"], t.get("excludes", ()))
    if posix:
        loaded_out = _Out(d, "loaded")

        def after_fork():
            global _FORKED
            _FORKED = True
            st = json.loads(token())
            _Out(d, "started").write({"pid": os.getpid(), "ppid": os.getppid(), "mode": st["mode"],
                                      "mid": st.get("mid", ""), "fork": True, "argv": [], "exe": sys.executable,
                                      "flags": flags, "t": time.time()})
            for m in _LOADED:       # a fork of a process that built a mutated module carries it too
                loaded_out.write({"pid": os.getpid(), "mid": m, "inherited": True})
            if sw is not None:
                sw.hits.clear()     # the first hit in THIS process is written again
            if rec is not None:
                rec.seen.clear()
        install_fork_hook(after_fork)


def _install_mutant(t, hit_out, count_out, loaded_out, dynamic=None):
    """Static (level win): serve t's mutant for t's module. Dynamic (level posix): on every import of a target
    module, read the worker's current state and serve that mutant if it is in this module."""
    import ast
    import atexit
    import copy
    import importlib.machinery as mach
    from lysis_spike.mutate import _bind_switch
    from lysis_spike.swap import ProbeApplier

    sw = _ChildSwitch(hit_out)
    targets = t.get("targets") or []

    class MutantLoader(mach.SourceFileLoader):
        def __init__(self, name, path, mid):
            super().__init__(name, path)
            self.mid = mid

        def get_code(self, fullname):
            source = self.get_data(self.path).decode("utf-8")
            tree = ast.parse(source, self.path)
            ap = ProbeApplier(fullname, self.mid)
            tree = ap.visit(copy.deepcopy(tree))
            if ap.found is None:
                return compile(source, self.path, "exec", dont_inherit=True)
            ast.fix_missing_locations(tree)
            _LOADED.add(self.mid)
            loaded_out.write({"pid": os.getpid(), "mid": self.mid})
            return _bind_switch(compile(tree, self.path, "exec", dont_inherit=True), sw)

    class Finder:
        def find_spec(self, name, path=None, target=None):
            if dynamic is not None:
                if not any(name == p or name.startswith(p + ".") for p in targets):
                    return None
                st = dynamic()
                if st.get("mode") != "mut" or st.get("module") != name:
                    return None
                mid = st["mid"]
            else:
                if name != t["module"]:
                    return None
                mid = t["mid"]
            spec = mach.PathFinder.find_spec(name, path)
            if spec is None or not (spec.origin or "").endswith(".py"):
                return None
            spec.loader = MutantLoader(name, spec.origin, mid)
            return spec

    sys.meta_path.insert(0, Finder())

    def at_exit():
        for k, n in sw.hits.items():
            count_out.write({"pid": os.getpid(), "mid": k, "n": n})
    atexit.register(at_exit)
    return sw
