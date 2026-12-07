"""PROTOTYPE (Linux spike): can a warm worker restart multiprocessing's forkserver between mutants, while a
session-scoped pool (started from that forkserver) is still alive?

    python3.14 probes/forkserver_stop.py      # prints JSON

Why it matters: the forkserver process imports the target modules once (its `preload` / the parent's __main__)
and forks every pool child from that image. A mutant activated in the worker after the forkserver started is not
in the forkserver's image, so a fresh pool process would run the original code. The first design restarted the
forkserver at every activation (ForkServer._stop()). Three ways to stop it are tried here, each in a fresh
interpreter: _stop() (blocks?), SIGKILL of the server (does the live pool survive?), and leaving it alone.
"""
import json
import os
import signal
import subprocess
import sys

CHILD = r'''
import json, multiprocessing, os, signal, sys, threading, time
from concurrent.futures import ProcessPoolExecutor
import multiprocessing.forkserver as fsm

def f(x): return x + 1

if __name__ == "__main__":
    how = sys.argv[1]
    out = {"how": how}
    ex = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("forkserver"))   # the "session" pool
    out["pool_before"] = ex.submit(f, 1).result()
    fs = fsm._forkserver
    t = time.time()
    if how == "_stop":
        th = threading.Thread(target=fs._stop, daemon=True)
        th.start()
        th.join(5)
        out["stop_returned"] = not th.is_alive()
    elif how == "sigkill":
        os.kill(fs._forkserver_pid, signal.SIGKILL)
        time.sleep(0.5)
    out["stop_s"] = round(time.time() - t, 2)
    try:
        out["session_pool_after"] = ex.submit(f, 2).result(timeout=10)
    except Exception as e:  # noqa: BLE001
        out["session_pool_after"] = f"{type(e).__name__}: {e}"[:120]
    if how != "_stop" or out["stop_returned"]:
        try:
            ex2 = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("forkserver"))
            out["new_pool"] = ex2.submit(f, 3).result(timeout=10)
        except Exception as e:  # noqa: BLE001
            out["new_pool"] = f"{type(e).__name__}: {e}"[:120]
    with open(sys.argv[2], "w") as fh:
        json.dump(out, fh)
    os._exit(0)
'''

if __name__ == "__main__":
    import tempfile
    d = tempfile.mkdtemp()
    script = f"{d}/fs_child.py"          # pool children re-import __main__: it must be a file
    with open(script, "w") as fh:
        fh.write(CHILD)
    res = []
    for how in ("leave", "_stop", "sigkill"):
        rf = f"{d}/{how}.json"
        # the forkserver and the pool outlive the parent and hold its stdio: no pipes, and kill the session after
        p = subprocess.Popen([sys.executable, "-B", script, how, rf], stdout=subprocess.DEVNULL,
                             stderr=open(f"{d}/{how}.err", "w"), start_new_session=True)
        try:
            p.wait(60)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            res.append(json.load(open(rf)))
        except (OSError, ValueError):
            res.append({"how": how, "stderr": open(f"{d}/{how}.err").read()[-300:]})
    print(json.dumps({"python": sys.version.split()[0], "results": res}, indent=1))
