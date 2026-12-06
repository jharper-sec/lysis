"""PROTOTYPE (throwaway): EXE-6, the active mutant in child interpreters that tests spawn.

Under code swap (INS-6) the mutant lives only in the warm worker's memory: a child interpreter imports the
original code. This module carries the worker's mutant state into every child, grandchildren included.

Parent side (the worker, `Parent`):
  token     One env var, LYSIS_CHILD, holding JSON: the control dir, mode (off | cov | mut), mutant id and module,
            target prefixes. Two ways into a child, so a test can neither clear nor forget it (VER-6):
              - os.putenv() only: it is in the C environment that children inherit (env=None, os.system,
                os.spawn*), but NOT in os.environ, so tests don't see it and os.environ.clear() doesn't remove it;
              - _winapi.CreateProcess is wrapped: an explicit env mapping (subprocess env={...},
                multiprocessing) gets the token added. Every subprocess and multiprocessing child on Windows
                goes through it (POSIX: _posixsubprocess.fork_exec / os.fork; not done here).
            The token is re-put on every state change (per mutant, per coverage epoch).
  spawns    The wrapper records each spawn (pid, executable, whether it looks like Python) in the control dir,
            so a Python child that never bootstrapped (-S, another interpreter without lysis) is counted.
  epoch     An 8-byte mmap'd file the worker writes the current test index into (coverage mode): children read
            it on every new reach, so a long-lived child (a session-scoped server) attributes reach to the test
            that caused it, not to the one that spawned it.
  harvest   Reads the records children appended to the control dir since the last harvest.

Child side (`bootstrap`, run from a .pth file at interpreter start-up, before any user code):
  - reads the token, removes it from os.environ (child code sees the env the test passed) and re-puts it hidden,
    wraps _winapi.CreateProcess the same way (grandchildren), records "started";
  - mut: a meta-path finder serves the ONE mutated module, compiled from source with the mutant and its
    activation probe (swap.ProbeApplier on the whole module). The probe writes a record on the first hit in
    this process, immediately: children are often killed (TerminateProcess skips atexit), and VER-5 needs
    only "it executed". Counts are written again at exit when there is an exit;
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
_PY_NAMES = ("python", "pythonw", "py")


def _looks_python(app, cmd):
    import re
    exe = app
    if not exe:
        c = (cmd or "").lstrip()
        exe = c[1:c.find('"', 1)] if c.startswith('"') else c.split(" ", 1)[0]
    base = os.path.basename(exe or "").lower().removesuffix(".exe")
    return bool(re.fullmatch(r"(python|pythonw|py)(\d+(\.\d+)?)?", base)), exe


class _Out:
    """Append-only JSON lines in the control dir; one file per process, flushed per record."""

    def __init__(self, d, kind):
        self.path = os.path.join(d, f"{kind}-{os.getpid()}.jsonl")
        self.f = None

    def write(self, obj):
        try:
            if self.f is None:
                self.f = open(self.path, "a", encoding="utf-8")
            self.f.write(json.dumps(obj) + "\n")
            self.f.flush()
        except Exception:  # noqa: BLE001 - never disturb the program under test
            pass


def _wrap_create_process(get_token, out):
    import _winapi
    orig = getattr(_winapi.CreateProcess, "__lysis_orig__", _winapi.CreateProcess)

    def CreateProcess(app, cmd, proc_attrs, thread_attrs, inherit, flags, env, cwd, startupinfo):
        tok = get_token()
        explicit = env is not None
        if explicit:
            env = dict(env)
            env[ENV] = tok
        res = orig(app, cmd, proc_attrs, thread_attrs, inherit, flags, env, cwd, startupinfo)
        try:
            is_py, exe = _looks_python(app, cmd)
            out.write({"spawn": res[2], "by": os.getpid(), "exe": exe, "python": bool(is_py),
                       "explicit_env": explicit, "cmd": (cmd or "")[:200], "t": time.time()})
        except Exception:  # noqa: BLE001
            pass
        return res

    CreateProcess.__lysis_orig__ = orig
    _winapi.CreateProcess = CreateProcess


# ============================================================================ parent (worker)
class Parent:
    def __init__(self, ctrl_dir, targets, excludes=()):
        import mmap
        self.dir = ctrl_dir
        os.makedirs(ctrl_dir, exist_ok=True)
        self.targets = list(targets)
        self.excludes = list(excludes)
        ep = os.path.join(ctrl_dir, "epoch")
        with open(ep, "wb") as f:
            f.write(b"\0" * 8)
        self._epf = open(ep, "r+b")
        self.mm = mmap.mmap(self._epf.fileno(), 8)
        self.state = {"mode": "off", "mid": "", "module": ""}
        self.tok = ""
        self.offsets = {}
        self.out = _Out(ctrl_dir, "spawn")
        self.set("off")
        if sys.platform == "win32":
            _wrap_create_process(lambda: self.tok, self.out)

    def set(self, mode, mid="", module=""):
        self.state = {"mode": mode, "mid": mid, "module": module}
        self.tok = json.dumps({"dir": self.dir, "mode": mode, "mid": mid, "module": module,
                               "targets": self.targets, "excludes": self.excludes})
        os.putenv(ENV, self.tok)       # C environment only: inherited, invisible to os.environ

    def set_epoch(self, n):
        struct.pack_into("<q", self.mm, 0, n)

    def harvest(self):
        """New records since the last harvest: {'started': [...], 'hits': [...], 'cov': [...], 'spawns': [...],
        'counts': [...], 'errors': [...]}"""
        out = {"started": [], "hit": [], "cov": [], "spawn": [], "count": [], "error": []}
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


def summarize(h, mid=None):
    """Reduce one harvest to the facts a verdict and the trust report need."""
    started = {r["pid"]: r for r in h["started"]}
    py_spawns = [s for s in h["spawn"] if s["python"]]
    # a venv's python.exe is a launcher: the interpreter that bootstraps is its child (ppid = spawned pid)
    booted = set(started) | {r.get("ppid") for r in started.values()}
    unboot = [s for s in py_spawns if s["spawn"] not in booted]
    hit_pids = {r["pid"] for r in h["hit"] if mid is None or r["mid"] == mid}
    counts = {}
    for r in h["count"]:
        if mid is None or r["mid"] == mid:
            counts[r["pid"]] = counts.get(r["pid"], 0) + r["n"]
    return {"children": len(started), "python_spawns": len(py_spawns), "spawns": len(h["spawn"]),
            "unbootstrapped": len(unboot), "unbootstrapped_kinds": _unboot_kinds(unboot), "unbootstrapped_exes": sorted({os.path.basename(s["exe"] or "?")
                                                                         for s in unboot})[:5],
            "child_hit_procs": len(hit_pids),
            "child_hits": sum(counts.get(p, 1) for p in hit_pids),
            "grandchildren": sum(1 for r in started.values() if r.get("ppid") in booted_by_child(h, started)),
            "foreign_hits": sorted({r["mid"] for r in h["hit"] if mid is not None and r["mid"] != mid})[:5],
            "errors": [r.get("error") for r in h["error"]][:3],
            "flags": sorted({r.get("flags", "") for r in started.values()})}


def _unboot_kinds(unboot):
    """Why a Python child never reported start-up: -S (no site, so no .pth), an interpreter without the
    bootstrap, or neither (it died or was killed during start-up, before site ran: no user code ran either)."""
    import re
    out = {}
    for s in unboot:
        exe = os.path.normcase(os.path.abspath(s["exe"] or ""))
        if re.search(r"(^|\s)-[A-Za-z]*S", s.get("cmd", "").split(".py", 1)[0]):
            k = "no-site"
        elif exe != os.path.normcase(os.path.abspath(sys.executable)) and                 exe != os.path.normcase(os.path.abspath(getattr(sys, "_base_executable", ""))):
            k = "other-interpreter"
        else:
            k = "no-start-record"
        out[k] = out.get(k, 0) + 1
    return out


def booted_by_child(h, started):
    """pids spawned by a bootstrapped child (spawn records written by children), launchers included"""
    return {s["spawn"] for s in h["spawn"] if s["by"] in started}


def alive(pids):
    """Windows: which of these pids are still running."""
    import _winapi
    out = []
    for p in pids:
        try:
            h = _winapi.OpenProcess(0x1000, False, p)   # PROCESS_QUERY_LIMITED_INFORMATION
        except OSError:
            continue
        try:
            if _winapi.GetExitCodeProcess(h) == 259:    # STILL_ACTIVE
                out.append(p)
        finally:
            _winapi.CloseHandle(h)
    return out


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
            self._out.write({"pid": os.getpid(), "mid": mid, "t": time.time()})
        return True


class _ChildRecorder:
    __slots__ = ("seen", "out", "mm")

    def __init__(self, out, mm):
        self.seen = set()
        self.out = out
        self.mm = mm

    def __eq__(self, mid):
        e = struct.unpack_from("<q", self.mm, 0)[0] if self.mm is not None else -1
        k = (e, mid)
        if k not in self.seen:
            self.seen.add(k)
            self.out.write({"e": e, "mid": mid})
        return False

    __hash__ = None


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
    # EXE-4: lysis's -B / PYTHONDONTWRITEBYTECODE does not reach a child started with an explicit env, -E or -I
    sys.dont_write_bytecode = True
    started = _Out(d, "started")
    flags = "".join(f for f, on in (("I", sys.flags.isolated), ("E", sys.flags.ignore_environment),
                                    ("S", sys.flags.no_site), ("s", sys.flags.no_user_site)) if on)
    started.write({"pid": os.getpid(), "ppid": os.getppid(), "mode": t["mode"], "argv": sys.orig_argv[:6],
                   "exe": sys.executable, "flags": flags, "t": time.time()})
    if sys.platform == "win32":
        _wrap_create_process(lambda: tok, _Out(d, "spawn"))
    mode = t["mode"]
    if mode == "mut" and t.get("module"):
        _install_mutant(t, _Out(d, "hit"), _Out(d, "count"))
    elif mode == "cov":
        import mmap
        mm = None
        try:
            f = open(os.path.join(d, "epoch"), "rb")
            mm = mmap.mmap(f.fileno(), 8, access=mmap.ACCESS_READ)
        except OSError:
            pass
        from lysis_spike.switch import SWITCH
        from lysis_spike import overlay
        SWITCH.id = _ChildRecorder(_Out(d, "cov"), mm)
        overlay.install(t["targets"], t.get("excludes", ()))


def _install_mutant(t, hit_out, count_out):
    import ast
    import atexit
    import copy
    import importlib.machinery as mach
    from lysis_spike.mutate import _bind_switch
    from lysis_spike.swap import ProbeApplier

    sw = _ChildSwitch(hit_out)
    mid, modname = t["mid"], t["module"]

    class MutantLoader(mach.SourceFileLoader):
        def get_code(self, fullname):
            source = self.get_data(self.path).decode("utf-8")
            tree = ast.parse(source, self.path)
            ap = ProbeApplier(fullname, mid)
            tree = ap.visit(copy.deepcopy(tree))
            if ap.found is None:
                return compile(source, self.path, "exec", dont_inherit=True)
            ast.fix_missing_locations(tree)
            return _bind_switch(compile(tree, self.path, "exec", dont_inherit=True), sw)

    class Finder:
        def find_spec(self, name, path=None, target=None):
            if name != modname:
                return None
            spec = mach.PathFinder.find_spec(name, path)
            if spec is None or not (spec.origin or "").endswith(".py"):
                return None
            spec.loader = MutantLoader(name, spec.origin)
            return spec

    sys.meta_path.insert(0, Finder())

    def at_exit():
        for k, n in sw.hits.items():
            count_out.write({"pid": os.getpid(), "mid": k, "n": n})
    atexit.register(at_exit)
