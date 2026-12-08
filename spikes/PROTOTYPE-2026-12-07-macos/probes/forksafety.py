"""PROTOTYPE (macOS spike): EXE-3's "macOS SystemConfiguration proxy lookups" detector, and what a test that forks
sees on macOS. Each case runs in a fresh interpreter: do something in the parent, os.fork(), do something in the
child, report how the child ended. Also checks whether the parent's process can still be identified as "has
loaded the dangerous framework" by a deterministic check (the loaded-image list, via _dyld_image_count/name).

    python probes/forksafety.py [--python PY]     # writes results/probes/forksafety.json
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
from run_macos import crash_name  # noqa: E402

PY = sys.argv[sys.argv.index("--python") + 1] if "--python" in sys.argv else sys.executable

PRE = {
    "nothing": "pass",
    "urllib getproxies (SystemConfiguration via _scproxy)": "import urllib.request; urllib.request.getproxies()",
    "requests-style proxy_bypass": "import urllib.request; urllib.request.proxy_bypass('example.com')",
    "ctypes Foundation + NSString": ("import ctypes, ctypes.util; F = ctypes.cdll.LoadLibrary(ctypes.util.find_library("
                                     "'Foundation')); o = ctypes.cdll.LoadLibrary('/usr/lib/libobjc.dylib'); "
                                     "o.objc_getClass.restype = ctypes.c_void_p; o.objc_getClass(b'NSString')"),
    "a live thread": "import threading, time; threading.Thread(target=time.sleep, args=(5,), daemon=True).start()",
}
CHILD = {
    "exit": "pass",
    "urllib getproxies": "import urllib.request; urllib.request.getproxies()",
    "http request to a closed local port": ("import urllib.request\ntry:\n    urllib.request.urlopen('http://127.0.0.1:9/',"
                                            " timeout=2)\nexcept Exception: pass"),
}
DETECT = r'''
import ctypes
d = ctypes.CDLL(None)
d._dyld_image_count.restype = ctypes.c_uint32
d._dyld_get_image_name.restype = ctypes.c_char_p
names = [d._dyld_get_image_name(i).decode() for i in range(d._dyld_image_count())]
flag = sorted({n.rsplit("/", 1)[-1] for n in names if any(k in n for k in ("SystemConfiguration", "Foundation.framework", "CoreFoundation", "libobjc"))})
'''


def case(pre, child, env_extra=None):
    code = f"""
import os, sys, json, threading
{PRE[pre]}
{DETECT}
pid = os.fork()
if pid == 0:
    try:
{chr(10).join('        ' + ln for ln in CHILD[child].splitlines())}
    finally:
        os._exit(0)
_, st = os.waitpid(pid, 0)
print(json.dumps({{"child_status": st, "loaded": flag, "threads": threading.active_count()}}))
"""
    env = dict(os.environ)
    env.pop("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", None)
    env.update(env_extra or {})
    t0 = time.perf_counter()
    r = subprocess.run([PY, "-I", "-c", code], capture_output=True, text=True, timeout=60, env=env)
    out = {}
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        pass
    st = out.get("child_status")
    return {"parent_rc": r.returncode, "child": crash_name(os.waitstatus_to_exitcode(st)) if st is not None else None,
            "loaded": out.get("loaded"), "threads": out.get("threads"), "elapsed": round(time.perf_counter() - t0, 2),
            "stderr": " | ".join(r.stderr.strip().splitlines()[-2:])[:200]}


if __name__ == "__main__":
    if "--crash-reports" not in sys.argv:          # the crashing cases would each pop a "quit unexpectedly" dialog
        from lysis_spike import macproc
        macproc.suppress_crash_reports()
    res = {}
    for pre in PRE:
        for child in CHILD:
            for objc in (False, True):
                k = f"{pre} -> fork -> {child}" + (" [OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES]" if objc else "")
                res[k] = case(pre, child, {"OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES"} if objc else None)
                print(f"{k:100} child={res[k]['child']} loaded={res[k]['loaded']} {res[k]['stderr'][:80]}", flush=True)
    d = Path(os.environ.get("LYSIS_RESULTS") or (HERE / "results")) / "probes"
    d.mkdir(parents=True, exist_ok=True)
    (d / "forksafety.json").write_text(json.dumps({"python": sys.version.split()[0], "cases": res}, indent=1))
