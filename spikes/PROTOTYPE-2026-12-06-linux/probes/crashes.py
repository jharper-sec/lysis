"""PROTOTYPE (Linux spike): VER-1's per-platform exit-code map, and EXE-7's tree memory limit, on Linux.

    python3.14 probes/crashes.py            # writes results/probes/crashes.json

Part 1 (VER-1): a worker-like Python process dies in each way a mutant can make it die; what does the supervisor
see, directly and through each containment wrapper (reaper/cgroup, pid namespace)? Which outcomes are ambiguous?
Part 2 (EXE-7): a test's process tree allocates more memory than the cap, spread over 4 children (no single
process over the cap). A per-process limit (RLIMIT_AS) vs the cgroup's tree limit; what the test, the worker and
the supervisor see.
"""
import json
import os
import resource
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
from run_linux import crash_name  # noqa: E402

PY = sys.argv[sys.argv.index("--python") + 1] if "--python" in sys.argv else sys.executable
REAPER = str(HERE / "lysis_spike" / "reaper.py")
CASES = {
    "exit 0": "import sys; sys.exit(0)",
    "sys.exit(3)": "import sys; sys.exit(3)",
    "os._exit(139)": "import os; os._exit(139)",       # what a shell reports for a SIGSEGV'd child
    "uncaught exception": "raise RuntimeError('x')",
    "null deref (ctypes)": "import ctypes; ctypes.string_at(0)",
    "os.abort()": "import os; os.abort()",
    "raise SIGSEGV": "import signal; signal.raise_signal(signal.SIGSEGV)",
    "faulthandler._sigfpe": "import faulthandler; faulthandler._sigfpe()",
    "raise SIGBUS": "import signal; signal.raise_signal(signal.SIGBUS)",
    "Python recursion (limit 10**6)": "import sys; sys.setrecursionlimit(10**6)\ndef f(n): return f(n + 1)\nf(0)",
    "C stack overflow": "import sys, json; sys.setrecursionlimit(10**7); "
                        "x = []\nfor _ in range(200000): x = [x]\njson.dumps(x)",
    "SIGKILL self": "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
    "SIGTERM self": "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
    "MemoryError (RLIMIT_AS 1 GB)": "import resource; resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30)); "
                                   "b = bytearray(2 << 30)",
    "OOM kill (cgroup 512 MB)": "b = bytearray(1 << 30)",   # only under the cgroup wrapper (limit 0.5 GB)
}


def wrapped(mech, code, report):
    base = [PY, "-I", "-S", "-B", "-c", code]
    if mech == "direct":
        return base
    if mech == "cgroup":
        return [PY, "-I", "-S", "-B", REAPER, "--subreaper", "--cgroup", "p-" + uuid.uuid4().hex[:8],
                "--memory-gb", "0.5", "--report", report, "--"] + base
    if mech == "pidns":
        return ["unshare", "--user", "--map-current-user", "--pid", "--fork", "--kill-child", "--mount-proc",
                PY, "-I", "-S", "-B", REAPER, "--init", "--report", report, "--"] + base
    raise ValueError(mech)


def part1():
    rows = {}
    for name, code in CASES.items():
        row = {}
        for mech in ("direct", "cgroup", "pidns"):
            if name.startswith("OOM") and mech != "cgroup":
                continue
            rep = f"/tmp/crash-{uuid.uuid4().hex[:8]}.json"
            r = subprocess.run(wrapped(mech, code, rep), capture_output=True, text=True, timeout=120)
            try:
                rj = json.loads(Path(rep).read_text())
                os.unlink(rep)
            except (OSError, ValueError):
                rj = {}
            row[mech] = {"rc": r.returncode, "seen_as": crash_name(r.returncode),
                         "stderr_tail": r.stderr.strip().splitlines()[-1][:120] if r.stderr.strip() else "",
                         **({"report": {k: rj.get(k) for k in ("worker_signal", "worker_exit", "oom_kills")}}
                            if rj else {})}
        rows[name] = row
        print(f"{name:30} " + "  ".join(f"{m}: {v['rc']} ({v['seen_as']})" for m, v in row.items()), flush=True)
    return rows


TREE = r'''
import os, subprocess, sys, time
n, mb = int(sys.argv[1]), int(sys.argv[2])
code = ("import sys, time\ntry:\n    b = bytearray(%d << 20)\n    b[::4096] = b'x' * len(b[::4096])\n"
        "    print('ok', flush=True); time.sleep(3)\nexcept MemoryError:\n    print('MemoryError', flush=True)\n" % mb)
ps = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) for _ in range(n)]
out = []
for p in ps:
    o = p.stdout.read().strip()
    out.append((o or "-", p.wait()))
print(repr(out))
'''


def part2():
    """4 children x 1.5 GB (6 GB tree), cap 4 GB."""
    res = {}
    rlim = lambda: resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))  # noqa: E731
    for name, argv, kw in (
            ("RLIMIT_AS 4 GB per process", [PY, "-c", TREE, "4", "1536"], {"preexec_fn": rlim}),
            ("cgroup memory 4 GB (tree)", [PY, "-I", "-S", "-B", REAPER, "--subreaper", "--cgroup",
                                          "t-" + uuid.uuid4().hex[:8], "--memory-gb", "4", "--report", "/tmp/t.json",
                                          "--", PY, "-c", TREE, "4", "1536"], {})):
        t0 = time.time()
        r = subprocess.run(argv, capture_output=True, text=True, timeout=300, **kw)
        rep = {}
        if "cgroup" in name:
            try:
                rep = json.loads(Path("/tmp/t.json").read_text())
            except (OSError, ValueError):
                pass
        res[name] = {"worker_rc": r.returncode, "children (stdout, rc)": r.stdout.strip()[-300:],
                     "elapsed": round(time.time() - t0, 1), "peak_tree_mb": rep.get("peak_mb"),
                     "oom_kills": rep.get("oom_kills")}
        print(name, res[name], flush=True)
    return res


if __name__ == "__main__":
    ver = subprocess.run([PY, "-c", "import sys; print(sys.version.split()[0])"], capture_output=True,
                         text=True).stdout.strip()
    out = {"python": ver, "kernel": os.uname().release, "crashes": part1()}
    if "--no-tree" not in sys.argv:
        out["tree_memory"] = part2()
    d = Path(os.environ.get("LYSIS_RESULTS") or (HERE / "results")) / "probes"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"crashes-{ver.rsplit('.', 1)[0]}.json").write_text(json.dumps(out, indent=1))
