"""PROTOTYPE (throwaway): fresh-import and re-import worker for the re-import spike (from the Windows-floor spike).

One-shot (variants F and Fc):   python [-B | -X pycache_prefix=DIR] -P worker.py once <spec.json>
Long-lived (variant R):         python -X pycache_prefix=DIR -P worker.py serve <log>
    reads one spec path per line on stdin, runs it as a whole pytest session in this interpreter, writes the
    result file, then PURGES every module from the project tree (package, tests, conftests) and restores
    process state, and replies "done" on a private pipe (the original stdout; fd 1 and 2 go to the log).

spec (as the import-time spike's fresh.py, minus reach):
  project, src, targets, collect, order (null = all), stop_first, mutant {"id","module"} or null, out

Bytecode: F runs with -B (today's harness: nothing is cached, every module the interpreter imports that has no
bytecode next to it is compiled from source). Fc and R run with a lysis-owned sys.pycache_prefix outside the
project: importlib and pytest's assertion rewriter read and write bytecode there only. The mutated module is
never cached: its loader compiles the mutant from the AST.
"""
import ctypes
import importlib
import importlib.machinery as mach
import json
import os
import sys
import time

T0 = time.perf_counter()
C0 = time.process_time()
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _PMC(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]


def mem_mb():
    try:
        c = _PMC()
        c.cb = ctypes.sizeof(c)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        f = k32.K32GetProcessMemoryInfo
        f.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        f(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return round(c.WorkingSetSize / 2**20, 1), round(c.PrivateUsage / 2**20, 1)
    except Exception:  # noqa: BLE001 - spike
        return None, None


class _PE(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong), ("th32ProcessID", ctypes.c_ulong),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_ulong), ("cntThreads", ctypes.c_ulong),
                ("th32ParentProcessID", ctypes.c_ulong), ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_ulong),
                ("szExeFile", ctypes.c_char * 260)]


def descendants(root_pid):
    """Live descendants of root_pid (Toolhelp snapshot): [(pid, exe)]. Ignores pid reuse (spike)."""
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        h = k32.CreateToolhelp32Snapshot(2, 0)
        e = _PE()
        e.dwSize = ctypes.sizeof(e)
        procs = []
        ok = k32.Process32First(ctypes.c_void_p(h), ctypes.byref(e))
        while ok:
            procs.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile.decode(errors="replace")))
            ok = k32.Process32Next(ctypes.c_void_p(h), ctypes.byref(e))
        k32.CloseHandle(ctypes.c_void_p(h))
    except Exception:  # noqa: BLE001
        return []
    kids, frontier = [], {root_pid}
    while frontier:
        nxt = {p for p, pp, _ in procs if pp in frontier and p not in frontier and p != root_pid}
        nxt -= {k for k, _ in kids}
        kids += [(p, x) for p, pp, x in procs if p in nxt]
        frontier = nxt
    return kids


def thread_names():
    import threading
    return sorted(f"{t.name}{'' if t.daemon else '(non-daemon)'}" for t in threading.enumerate()
                  if t is not threading.main_thread())


_SKIP = {("sys", k) for k in ("modules", "path", "meta_path", "path_hooks", "path_importer_cache", "stdout",
                               "stderr", "stdin", "last_type", "last_value", "last_traceback", "last_exc")}
_MISSING = object()


def snapshot(root, targets):
    """Shallow state of every module R keeps (not from the project tree): attribute -> (object, container size)."""
    s = {}
    for name, m in list(sys.modules.items()):
        if m is None or _under(getattr(m, "__file__", None), root) or                 any(name == p or name.startswith(p + ".") for p in targets):
            continue
        try:
            d = vars(m)
        except TypeError:
            continue
        s[name] = {k: (v, len(v) if type(v) in (dict, list, set) else None) for k, v in list(d.items())
                   if not (k.startswith("__") and k.endswith("__"))}
    return s


def restore(snap):
    """Rebind every attribute of a kept module that a session rebound; report rebinds and in-place size changes
    (in-place changes are NOT undone)."""
    rebound, grown, added = [], [], []
    for name, attrs in snap.items():
        m = sys.modules.get(name)
        if m is None:
            continue
        try:
            d = vars(m)
        except TypeError:
            continue
        for k, (v, n) in attrs.items():
            cur = d.get(k, _MISSING)
            if cur is not v:
                if (name, k) in _SKIP:
                    continue
                rebound.append(f"{name}.{k}")
                try:
                    setattr(m, k, v)
                except Exception:  # noqa: BLE001
                    pass
            elif n is not None and len(cur) != n:
                grown.append(f"{name}.{k}:{n}->{len(cur)}")
        for k in d.keys() - attrs.keys():
            if not (k.startswith("__") and k.endswith("__")):
                added.append(f"{name}.{k}")
    return rebound, grown, added


_ENV_ROOTS = tuple({os.path.normcase(os.path.abspath(p)) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix)})


def _from_env(m):
    spec = getattr(m, "__spec__", None)
    origin = getattr(spec, "origin", None) if spec else None
    if origin in ("built-in", "frozen"):
        return True
    f = getattr(m, "__file__", None) or origin
    if not f:
        locs = list(getattr(spec, "submodule_search_locations", None) or []) if spec else []
        return bool(locs) and all(os.path.normcase(os.path.abspath(x)).startswith(_ENV_ROOTS) for x in locs)
    return os.path.normcase(os.path.abspath(f)).startswith(_ENV_ROOTS)


_STD = os.path.normcase(os.path.abspath(sys.base_prefix))


def _is_ext(m):
    f = getattr(m, "__file__", None) or ""
    return f.endswith((".pyd", ".so")) or type(getattr(m, "__loader__", None)).__name__ == "ExtensionFileLoader"


def _site_pkg(m):
    f = getattr(m, "__file__", None)
    if not f:
        spec = getattr(m, "__spec__", None)
        locs = list(getattr(spec, "submodule_search_locations", None) or []) if spec else []
        f = locs[0] if locs else None
    return bool(f) and "site-packages" in os.path.normcase(f)


def clear_caches():
    """Clear the function caches held by kept modules: cache_clear() on every lru_cache/cache wrapper found in a
    kept module's namespace or in a class it defines, typing's cleanups, re's cache. Returns the count cleared."""
    import re as _re
    n = 0
    seen = set()
    for name, m in list(sys.modules.items()):
        try:
            d = vars(m)
        except TypeError:
            continue
        vals = list(d.values())
        for v in list(vals):
            if isinstance(v, type) and getattr(v, "__module__", None) == name:
                vals += list(vars(v).values())
        for v in vals:
            if id(v) in seen:
                continue
            seen.add(id(v))
            cc = getattr(v, "cache_clear", None)
            if cc is not None and callable(cc) and type(v).__name__ in ("_lru_cache_wrapper", "functools._lru_cache_wrapper"):
                try:
                    cc()
                    n += 1
                except Exception:  # noqa: BLE001
                    pass
    typing = sys.modules.get("typing")
    for f in getattr(typing, "_cleanups", []):
        try:
            f()
            n += 1
        except Exception:  # noqa: BLE001
            pass
    _re.purge()
    return n


def _under(path, root):
    return bool(path) and os.path.normcase(os.path.abspath(path)).startswith(root)


def run_session(spec, t_req, c_req):
    """One pytest session for one spec. Returns the result dict (not written)."""
    from lysis_spike.switch import SWITCH
    from lysis_spike.mutate import _bind_switch
    from lysis_spike.probe import ProbeApplier
    import ast
    import pytest

    out = {"pid": os.getpid()}
    marks = {}

    def mark(k):
        marks[k] = (round(time.perf_counter() - t_req, 4), round(time.process_time() - c_req, 4))

    mark("session")
    mut = spec.get("mutant")
    loaded = {}
    finder = None
    if mut:
        class MutLoader(mach.SourceFileLoader):
            def get_code(self, fullname):
                src = self.get_data(self.path).decode("utf-8")
                ap = ProbeApplier(fullname, mut["id"])
                tree = ap.visit(ast.parse(src, self.path))
                if ap.found is None:
                    loaded["error"] = "mutant not found"
                    return compile(src, self.path, "exec", dont_inherit=True)
                ast.fix_missing_locations(tree)
                loaded["loaded"] = loaded.get("loaded", 0) + 1
                return _bind_switch(compile(tree, self.path, "exec", dont_inherit=True), SWITCH)

        class MutFinder:
            def find_spec(self, name, path=None, target=None):
                if name != mut["module"]:
                    return None
                s = mach.PathFinder.find_spec(name, path)
                if s is None or not (s.origin or "").endswith(".py"):
                    return None
                s.loader = MutLoader(name, s.origin)
                return s

        finder = MutFinder()
        sys.meta_path.insert(0, finder)

    src_path = os.path.join(spec["project"], spec["src"])
    if src_path not in sys.path:
        sys.path.insert(0, src_path)

    results, logged, collect_errors = [], [], []

    class Plugin:
        def pytest_sessionstart(self, session):
            mark("sessionstart")       # plugins registered, initial conftests imported

        @pytest.hookimpl(tryfirst=True)
        def pytest_collection(self, session):
            mark("collection")

        def pytest_collectreport(self, report):
            if report.failed:
                collect_errors.append(f"{report.nodeid}: {str(report.longrepr)[-300:]}")

        def pytest_runtest_logreport(self, report):
            if report.failed:
                logged.append(report)

        def pytest_runtestloop(self, session):
            mark("ready")
            items = {i.nodeid: i for i in session.items}
            out["collected"] = list(items)
            out["collect_errors"] = collect_errors[:]
            order = spec.get("order")
            run = list(items) if order is None else [n for n in order if n in items]
            out["missing"] = [] if order is None else [n for n in order if n not in items]
            for i, nid in enumerate(run):
                item = items[nid]
                nxt = items[run[i + 1]] if i + 1 < len(run) else None
                logged.clear()
                t = time.perf_counter()
                item.ihook.pytest_runtest_protocol(item=item, nextitem=nxt)
                r = {"nid": nid, "dur": round(time.perf_counter() - t, 5)}
                if logged:
                    rep = logged[0]
                    lr = rep.longrepr
                    msg = getattr(getattr(lr, "reprcrash", None), "message", None) or str(lr)[-300:]
                    r.update(ok=False, when=rep.when, msg=(msg.splitlines() or [""])[0][:200])
                else:
                    r["ok"] = True
                results.append(r)
                if i == 0:
                    mark("first_test_done")
                if logged and spec.get("stop_first"):
                    break
            mark("loop_done")
            return True

    args = ["-q", "-p", "no:cacheprovider", "-p", "no:randomly", "--continue-on-collection-errors",
            "--rootdir", spec["project"], "-W", "ignore::pytest.PytestUnknownMarkWarning"] + spec["collect"]
    rc = pytest.main(args, plugins=[Plugin()])
    mark("end")
    out["pytest_rc"] = int(rc)
    out["results"] = results
    out["marks"] = marks
    if mut:
        out["probe_hits"] = SWITCH.hits.get(mut["id"], 0)
        out["mut_loaded"] = loaded.get("loaded", 0)
        out["mut_error"] = loaded.get("error")
        out["mut_in_modules"] = mut["module"] in sys.modules
    if finder is not None and finder in sys.meta_path:
        sys.meta_path.remove(finder)
    SWITCH.hits.clear()
    out["pycache_prefix"] = sys.pycache_prefix
    out["dont_write_bytecode"] = sys.dont_write_bytecode
    return out


def leak_paths(objs, wrefs, depth=12, n=4):
    """Diagnostic: for up to n purged-but-alive modules, a referrer chain (BFS over gc.get_referrers of the module's
    namespace dict) back to something still reachable from a kept module or the interpreter."""
    import gc
    import types
    dead = {id(o) for o in objs}
    dead_dicts = set()
    kept_dicts = {id(vars(m)): nm for nm, m in list(sys.modules.items()) if m is not None and hasattr(m, "__dict__")}
    kept_dicts.update({id(m): "obj " + nm for nm, m in list(sys.modules.items()) if m is not None})
    kept_dicts[id(sys.__dict__)] = "sys"
    paths = []
    frame = sys._getframe()
    for o in objs:
        if len(paths) >= n:
            break
        start = o
        prev = {id(start): None}
        objs_by_id = {id(start): start}
        q = [start]
        found = None
        for _ in range(depth):
            nq = []
            for x in q:
                for ref in gc.get_referrers(x):
                    if ref is frame or ref is q or ref is nq or ref is objs or isinstance(ref, types.FrameType):
                        continue
                    i = id(ref)
                    if i in prev or ref is objs_by_id or ref is prev or (i in dead and i != id(o)):
                        continue
                    prev[i] = id(x)
                    objs_by_id[i] = ref
                    if i in kept_dicts:
                        found = i
                        break
                    nq.append(ref)
                if found:
                    break
            if found or not nq:
                break
            q = nq[:400]
        if found:
            chain, i = [], found
            while i is not None:
                x = objs_by_id[i]
                d = type(x).__name__
                if i in kept_dicts:
                    d = "module " + kept_dicts[i]
                elif isinstance(x, dict):
                    ks = [k for k, v in x.items() if prev.get(id(v)) is not None or id(v) in prev][:2]
                    d = f"dict{ks}" if ks else f"dict(len {len(x)})"
                elif isinstance(x, (type, types.FunctionType)):
                    d = f"{type(x).__name__} {getattr(x, '__module__', '')}.{getattr(x, '__qualname__', '')}"
                chain.append(d)
                i = prev[i]
            paths.append({"module": o.__name__, "chain": chain[:12]})
        else:
            paths.append({"module": o.__name__, "chain": ["(no kept-module root within depth)"]})
    return paths


def once(spec_path):
    spec = json.load(open(spec_path, encoding="utf-8"))
    if sys.pycache_prefix is None:
        sys.dont_write_bytecode = True          # variant F: as the import-time spike
    sys.path.insert(0, HERE)
    out = run_session(spec, T0, C0)
    out["mem"] = mem_mb()
    out["cpu_total"] = time.process_time()
    out["elapsed"] = time.perf_counter() - T0
    with open(spec["out"], "w", encoding="utf-8") as f:
        json.dump(out, f)
    sys.stdout.flush()
    os._exit(0)


def serve(log_path, mode="v13"):
    """Variant R: one interpreter, one pytest session per request, project tree purged between sessions.

    mode  v13  the requirements' v0.13 purge: project tree + targets + modules the session imported from outside
               the environment (stdlib, site-packages, built-in) are deleted; environment modules are kept.
          all  every module that was not loaded when the worker booted (before its first session) is deleted,
               environment modules included: only the interpreter, the stdlib the worker itself needed and pytest
               core stay shared.
          v13c v13, then the function caches of every kept module are cleared (lru_cache/functools.cache wrappers
               in module and class namespaces, typing's caches, re's cache), as CPython's refleak hunter does.
          site v13c, and every third-party (site-packages) top-level package a session imported is purged too,
               unless one of its loaded modules is a compiled extension (which cannot be re-imported); the stdlib,
               pytest core (loaded at boot) and lysis stay.
    """
    import gc
    import linecache
    import threading
    import warnings
    import weakref

    proto = os.fdopen(os.dup(1), "w", encoding="utf-8")
    logf = open(log_path, "a", encoding="utf-8", errors="replace")
    os.dup2(logf.fileno(), 1)
    os.dup2(logf.fileno(), 2)
    sys.stdout = open(1, "w", encoding="utf-8", errors="replace", closefd=False)
    sys.stderr = open(2, "w", encoding="utf-8", errors="replace", closefd=False)
    sys.path.insert(0, HERE)
    import pytest  # noqa: F401  - shared by every session
    import lysis_spike.probe  # noqa: F401

    proto.write(f"ready {time.perf_counter() - T0:.4f} {time.process_time() - C0:.4f}\n")
    proto.flush()

    base_path = list(sys.path)
    base_env = dict(os.environ)
    base_cwd = os.getcwd()
    base_filters = list(warnings.filters)
    base_meta = list(sys.meta_path)
    boot_mods = set(sys.modules)
    n = 0
    for line in sys.stdin:
        spec_path = line.strip()
        if not spec_path:
            continue
        if spec_path == "exit":
            break
        t_req, c_req = time.perf_counter(), time.process_time()
        spec = json.load(open(spec_path, encoding="utf-8"))
        root = os.path.normcase(os.path.abspath(spec["project"]))
        targets = spec["targets"]
        t_snap = time.perf_counter()
        snap = snapshot(root, targets)
        snap_s = time.perf_counter() - t_snap
        before = set(sys.modules)
        n += 1
        try:
            out = run_session(spec, t_req, c_req)
        except BaseException as e:  # noqa: BLE001 - spike: a session that escapes pytest is a tool error
            out = {"session_error": repr(e)[:300]}
        t_purge = time.perf_counter()
        # ---- restore and purge (the R design) ----
        # Purge rule v2: anything from the project tree or the target packages, and anything a session imported that
        # does not come from the environment (stdlib, site-packages, built-in/frozen) - e.g. packages a test
        # writes to its tmpdir and imports (v1 kept those: werkzeug's `a`/`b` leaked into later sessions).
        added = set(sys.modules) - before
        purged = []
        wrefs = []
        keep_top = {"lysis_spike", "_pytest", "pytest", "pluggy"}
        if mode == "site":
            keep_top |= {nm.split(".")[0] for nm, mm in list(sys.modules.items()) if _is_ext(mm)}
        for name, m in list(sys.modules.items()):
            f = getattr(m, "__file__", None)
            drop = _under(f, root) or any(name == p or name.startswith(p + ".") for p in targets)
            if not drop and name in added and not _from_env(m):
                drop = True
            if not drop and mode == "all" and name not in boot_mods:
                drop = True
            if not drop and mode == "site" and name not in boot_mods and name.split(".")[0] not in keep_top                     and _site_pkg(m):
                drop = True
            if drop:
                del sys.modules[name]
                purged.append(name)
                try:
                    wrefs.append((name, weakref.ref(m)))
                except TypeError:
                    pass
        kept_new = sorted(added - set(purged))
        alive_threads = thread_names()
        kids = descendants(os.getpid())
        meta_changed = [type(x).__name__ for x in sys.meta_path if x not in base_meta]
        sys.meta_path[:] = base_meta
        sys.path[:] = base_path
        if dict(os.environ) != base_env:
            out["env_changed"] = sorted(set(os.environ.items()) ^ set(base_env.items()))[:10]
            os.environ.clear()
            os.environ.update(base_env)
        if os.getcwd() != base_cwd:
            out["cwd_changed"] = os.getcwd()
            os.chdir(base_cwd)
        warnings.filters[:] = base_filters
        rebound, grown, added_attrs = restore(snap)
        del snap
        if mode in ("v13c", "site"):
            out["caches_cleared"] = clear_caches()
        importlib.invalidate_caches()
        linecache.clearcache()
        gc.collect()
        alive = [nm for nm, r in wrefs if r() is not None]
        out["purged_alive_n"] = len(alive)
        out["purged_alive"] = alive[:40]
        if alive and os.environ.get("LYSIS_LEAK"):
            out["leak_paths"] = leak_paths([r() for nm, r in wrefs if r() is not None][:400], wrefs)
        del wrefs, alive
        out.update(serve_n=n, purged=len(purged), kept_new=kept_new[:60], kept_new_n=len(kept_new),
                   meta_changed=meta_changed, threads=threading.active_count(), thread_names=alive_threads[:30],
                   children=kids[:30], mode=mode,
                   root_handlers=len(__import__("logging").getLogger().handlers),
                   purge_s=round(time.perf_counter() - t_purge, 4), snap_s=round(snap_s, 4), mem=mem_mb(),
                   rebound=rebound[:80], rebound_n=len(rebound), grown=grown[:80], grown_n=len(grown),
                   added_attrs=added_attrs[:40], added_attrs_n=len(added_attrs),
                   cpu_total=round(time.process_time() - c_req, 4), elapsed=time.perf_counter() - t_req)
        with open(spec["out"], "w", encoding="utf-8") as f:
            json.dump(out, f)
        proto.write("done\n")
        proto.flush()
    proto.close()
    os._exit(0)


if __name__ == "__main__":
    if sys.argv[1] == "once":
        once(sys.argv[2])
    else:
        serve(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "v13")
