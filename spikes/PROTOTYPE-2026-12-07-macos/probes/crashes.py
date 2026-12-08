"""PROTOTYPE (macOS spike): VER-1's per-platform exit-code map, and EXE-7's tree memory limit, on macOS.

    python probes/crashes.py [--python PY] [--no-tree]       # writes results/probes/crashes-<ver>.json

Part 1 (VER-1): a worker-like Python process dies in each way a mutant can make it die; what does the supervisor
see, directly and through the macOS reaper (spawned disclaimed, --resp)? How long does each death take (a signal
death goes through ReportCrash, which writes a .ips report), and how many crash reports does it leave behind?
Part 2 (EXE-7): a test's process tree allocates more memory than the cap, spread over 4 children (no single
process over the cap). macOS refuses every memory rlimit, so the only cap is the reaper's footprint poll.
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
from run_macos import crash_name  # noqa: E402
from lysis_spike import macproc  # noqa: E402

PY = sys.argv[sys.argv.index("--python") + 1] if "--python" in sys.argv else sys.executable
REAPER = str(HERE / "lysis_spike" / "reaper.py")
TMP = Path(tempfile.gettempdir())
CASES = {
    "exit 0": "import sys; sys.exit(0)",
    "sys.exit(3)": "import sys; sys.exit(3)",
    "os._exit(139)": "import os; os._exit(139)",
    "uncaught exception": "raise RuntimeError('x')",
    "null deref (ctypes)": "import ctypes; ctypes.string_at(0)",
    "os.abort()": "import os; os.abort()",
    "raise SIGSEGV": "import signal; signal.raise_signal(signal.SIGSEGV)",
    "faulthandler._sigfpe": "import faulthandler; faulthandler._sigfpe()",
    "raise SIGBUS": "import signal; signal.raise_signal(signal.SIGBUS)",
    "SIGILL (raise)": "import signal; signal.raise_signal(signal.SIGILL)",
    "Python recursion (limit 10**6)": "import sys; sys.setrecursionlimit(10**6)\ndef f(n): return f(n + 1)\nf(0)",
    "C stack overflow": "import sys, json; sys.setrecursionlimit(10**7); "
                        "x = []\nfor _ in range(200000): x = [x]\njson.dumps(x)",
    "SIGKILL self": "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
    "SIGTERM self": "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
    "setrlimit(RLIMIT_AS 1 GB)": "import resource; resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30)); "
                                 "b = bytearray(2 << 30)",
    "memory cap (reaper 0.5 GB)": "import time\nb = bytearray(1 << 30)\nb[::4096] = b'x' * len(b[::4096])\n"
                                  "time.sleep(2)",
}
REPORTS = os.path.expanduser("~/Library/Logs/DiagnosticReports")


def n_reports():
    return len(glob.glob(os.path.join(REPORTS, "*.ips")))


def run(mech, code, report, timeout=180, reports=False):
    base = [PY, "-I", "-S", "-B", "-c", code]
    env = {"PATH": "/usr/bin:/bin"}
    t0 = time.perf_counter()
    if mech == "direct":
        r = subprocess.run(base, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, r.stderr, time.perf_counter() - t0
    argv = [PY, "-I", "-S", "-B", REAPER, "--watch-parent", "--resp", "--memory-gb", "0.5", "--report", report] + \
        (["--crash-reports"] if reports else []) + ["--"] + base
    with open(TMP / f"crash-{uuid.uuid4().hex[:6]}.err", "w+") as err:
        p = macproc.DisclaimedPopen(argv, cwd=str(TMP), env=env, stderr=err)
        p.stdin.close()
        rc = p.wait(timeout)
        err.seek(0)
        return rc, err.read(), time.perf_counter() - t0


def part1():
    rows = {}
    for name, code in CASES.items():
        row = {}
        for mech in ("direct", "reaper+reports", "reaper"):
            if name.startswith("memory cap") and mech == "direct":
                continue
            rep = str(TMP / f"crash-{uuid.uuid4().hex[:8]}.json")
            n0 = n_reports()
            rc, err, dt = run(mech.split("+")[0], code, rep, reports=mech.endswith("+reports"))
            time.sleep(1.0)
            try:
                rj = json.loads(Path(rep).read_text())
                os.unlink(rep)
            except (OSError, ValueError):
                rj = {}
            row[mech] = {"rc": rc, "seen_as": crash_name(rc), "elapsed_s": round(dt, 2),
                         "new_crash_reports": n_reports() - n0,
                         "stderr_tail": err.strip().splitlines()[-1][:120] if err.strip() else "",
                         **({"report": {k: rj.get(k) for k in ("worker_signal", "worker_exit", "memory_cap",
                                                               "mode", "ended_by")}} if rj else {})}
        rows[name] = row
        print(f"{name:32} " + "  ".join(f"{m}: {v['rc']} ({v['seen_as']}, {v['elapsed_s']}s, "
                                        f"+{v['new_crash_reports']} ips)" for m, v in row.items()), flush=True)
    return rows


TREE = r'''
import os, subprocess, sys, time
n, mb = int(sys.argv[1]), int(sys.argv[2])
code = ("import sys, time\ntry:\n    b = bytearray(%d << 20)\n    b[::4096] = b'x' * len(b[::4096])\n"
        "    print('ok', flush=True); time.sleep(4)\nexcept MemoryError:\n    print('MemoryError', flush=True)\n" % mb)
ps = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) for _ in range(n)]
out = []
for p in ps:
    o = p.stdout.read().strip()
    out.append((o or "-", p.wait()))
print(repr(out), flush=True)
'''


def part2():
    """4 children x 1 GB (4 GB tree), cap 3 GB: no cap (macOS has no usable rlimit) vs the reaper's footprint poll."""
    res = {}
    for name, cap in (("no cap (rlimits refused)", None), ("reaper footprint poll, 3 GB", "3")):
        rep = str(TMP / "tree-mem.json")
        argv = [PY, "-c", TREE, "4", "1024"]
        if cap:
            argv = [PY, "-I", "-S", "-B", REAPER, "--watch-parent", "--resp", "--memory-gb", cap, "--report", rep,
                    "--"] + argv
        t0 = time.perf_counter()
        with open(TMP / "tree-mem.out", "w+") as out:
            p = macproc.DisclaimedPopen(argv, cwd=str(TMP), env={"PATH": "/usr/bin:/bin"}, stderr=out) if cap else None
            if p is None:
                r = subprocess.run(argv, capture_output=True, text=True, timeout=300)
                rc, stdout = r.returncode, r.stdout
            else:
                p.stdin.close()
                stdout = p.stdout.read()
                rc = p.wait(300)
        rj = {}
        if cap:
            try:
                rj = json.loads(Path(rep).read_text())
            except (OSError, ValueError):
                pass
        res[name] = {"worker_rc": rc, "seen_as": crash_name(rc), "children (stdout, rc)": stdout.strip()[-300:],
                     "elapsed": round(time.perf_counter() - t0, 1), "peak_tree_mb": rj.get("peak_mb"),
                     "memory_cap": rj.get("memory_cap"), "killed_after_worker": rj.get("killed_after_worker")}
        print(name, res[name], flush=True)
    return res


if __name__ == "__main__":
    # Every case here crashes on purpose: without this, each one writes a .ips report and pops a "Python quit
    # unexpectedly" dialog. --crash-reports keeps them, to measure ReportCrash's cost and report counts (the
    # "reaper+reports" mode is only meaningful then, since the reaper inherits nulled ports from this process).
    if "--crash-reports" not in sys.argv:
        macproc.suppress_crash_reports()
    ver =subprocess.run([PY, "-c", "import sys; print(sys.version.split()[0])"], capture_output=True,
                         text=True).stdout.strip()
    out = {"python": ver, "os": subprocess.run(["sw_vers", "-productVersion"], capture_output=True,
                                               text=True).stdout.strip(),
           "crash_reporter_reports_before": n_reports(), "crashes": part1()}
    if "--no-tree" not in sys.argv:
        out["tree_memory"] = part2()
    d = Path(os.environ.get("LYSIS_RESULTS") or (HERE / "results")) / "probes"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"crashes-{ver.rsplit('.', 1)[0]}.json").write_text(json.dumps(out, indent=1))
