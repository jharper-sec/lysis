"""PROTOTYPE (throwaway): EXE-7 on Linux. A tiny process between the supervisor and one worker that makes the
worker's whole process tree end with the worker or with the supervisor.

    python -I -S -B reaper.py [--pdeathsig TERM] [--subreaper] [--cgroup NAME --memory-gb N] [--init]
                              [--report FILE] -- <worker command...>

  --pdeathsig TERM  prctl(PR_SET_PDEATHSIG): the kernel signals the reaper when the supervisor (strictly: the
                    supervisor THREAD that started it) dies, SIGKILL included. The reaper then kills the tree.
  --subreaper       prctl(PR_SET_CHILD_SUBREAPER): every orphaned descendant (a daemon that double-forked and
                    called setsid, a server whose parent died) is re-parented to the reaper instead of init, so
                    "all my children, repeatedly" is the whole tree. Unprivileged; no tree memory limit.
  --cgroup NAME     put the worker into its own cgroup (v1 here: memory, freezer, pids under .../lysis/NAME;
                    needs a delegated subtree, as systemd's Delegate=yes gives on cgroup v2). Membership cannot
                    be escaped by setsid or double fork; the memory limit applies to the tree; the tree is killed
                    frozen (no fork race).
  --init            run as pid 1 of a PID namespace (started by `unshare --pid --fork --kill-child`): reap
                    orphans, forward SIGTERM; when it exits the kernel kills every process in the namespace.
  --report FILE     JSON: processes killed after the worker ended, peak tree memory (cgroup), OOM kills.

The reaper closes its copies of the worker's protocol pipes (fds 0 and 1), so the supervisor sees EOF as soon
as the worker dies. It exits the way the worker did (re-raising its signal), so the supervisor's return-code
handling is unchanged.
"""
import ctypes
import json
import os
import signal
import sys
import time

PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36
CG_ROOT = "/sys/fs/cgroup"
CTRLS = ("memory", "freezer", "pids")


def prctl(opt, val):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(opt, val, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), f"prctl({opt})")


def cg_dir(c, name):
    return os.path.join(CG_ROOT, c, "lysis", name)


def cg_write(c, name, f, v):
    with open(os.path.join(cg_dir(c, name), f), "w") as fh:
        fh.write(str(v))


def cg_read(c, name, f):
    try:
        with open(os.path.join(cg_dir(c, name), f)) as fh:
            return fh.read()
    except OSError:
        return ""


def cg_procs(name):
    return [int(x) for x in cg_read("pids", name, "cgroup.procs").split()]


def my_children():
    me = os.getpid()
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat", "rb") as f:
                st = f.read()
            rest = st[st.rfind(b")") + 2:].split()
            if int(rest[1]) == me:
                out.append(int(d))
        except (OSError, ValueError, IndexError):
            continue
    return out


def reap_all():
    while True:
        try:
            p, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if p == 0:
            return


def main():
    argv = sys.argv[1:]
    i = argv.index("--")
    opts, cmd = argv[:i], argv[i + 1:]
    o = {}
    j = 0
    while j < len(opts):
        k = opts[j]
        if k in ("--subreaper", "--init"):
            o[k] = True
            j += 1
        else:
            o[k] = opts[j + 1]
            j += 2
    ppid0 = os.getppid()
    if o.get("--pdeathsig"):
        prctl(PR_SET_PDEATHSIG, getattr(signal, "SIG" + o["--pdeathsig"]))
        if os.getppid() != ppid0:      # the supervisor died before prctl took effect
            sys.exit(70)
    if o.get("--subreaper"):
        prctl(PR_SET_CHILD_SUBREAPER, 1)
    cg = o.get("--cgroup")
    if cg:
        for c in CTRLS:
            os.makedirs(cg_dir(c, cg), exist_ok=True)
        cg_write("memory", cg, "memory.limit_in_bytes", int(float(o.get("--memory-gb", "6")) * (1 << 30)))
        try:
            cg_write("memory", cg, "memory.memsw.limit_in_bytes", int(float(o.get("--memory-gb", "6")) * (1 << 30)))
        except OSError:
            pass
    stop = {"sig": None}

    def on_term(sig, frm):
        stop["sig"] = sig
        try:
            os.kill(pid, signal.SIGKILL)
        except (OSError, NameError):
            pass

    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, on_term)
    pid = os.fork()
    if pid == 0:
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(s, signal.SIG_DFL)
        if cg:
            for c in CTRLS:
                cg_write(c, cg, "cgroup.procs", os.getpid())
        try:
            os.execv(cmd[0], cmd)
        finally:
            os._exit(127)
    # not the worker's protocol: let the supervisor see EOF as soon as the worker dies
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    t_end = None
    status = None
    while status is None:
        try:
            p, st = os.waitpid(-1, 0)
        except ChildProcessError:
            break
        except InterruptedError:
            continue
        if p == pid:
            status = st
    t_end = time.time()
    killed = set()
    peak = oom = None
    if cg:
        peak = int(cg_read("memory", cg, "memory.max_usage_in_bytes") or 0) >> 20
        oom = cg_read("memory", cg, "memory.oom_control")
        oom = int(oom.split("oom_kill ")[1].split()[0]) if "oom_kill " in oom else None
        for _ in range(200):
            procs = cg_procs(cg)
            if not procs:
                break
            cg_write("freezer", cg, "freezer.state", "FROZEN")
            for p in cg_procs(cg):
                try:
                    os.kill(p, signal.SIGKILL)
                    killed.add(p)
                except OSError:
                    pass
            cg_write("freezer", cg, "freezer.state", "THAWED")
            reap_all()
            time.sleep(0.02)
    # the subtree (and, as subreaper / pid 1, every orphan re-parented here)
    for _ in range(500):
        kids = my_children()
        if not kids:
            break
        for p in kids:
            try:
                os.kill(p, signal.SIGKILL)
                killed.add(p)
            except OSError:
                pass
        time.sleep(0.01)
        reap_all()
    reap_all()
    if cg:
        for c in CTRLS:
            for _ in range(50):
                try:
                    os.rmdir(cg_dir(c, cg))
                    break
                except OSError:
                    time.sleep(0.02)
    if o.get("--report"):
        try:
            with open(o["--report"], "w") as f:
                json.dump({"killed_after_worker": len(killed), "cleanup_s": time.time() - t_end,
                           "worker_signal": os.WTERMSIG(status) if status is not None and os.WIFSIGNALED(status) else None,
                           "worker_exit": os.WEXITSTATUS(status) if status is not None and os.WIFEXITED(status) else None,
                           "peak_mb": peak, "oom_kills": oom, "terminated_by": stop["sig"]}, f)
        except OSError:
            pass
    if status is None:
        sys.exit(71)
    if os.WIFSIGNALED(status) and o.get("--init"):
        sys.exit(128 + os.WTERMSIG(status))   # pid 1 ignores default-action signals: report as 128+n
    if os.WIFSIGNALED(status):
        sig = os.WTERMSIG(status)
        if sig not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
        time.sleep(1)
    sys.exit(os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 72)


if __name__ == "__main__":
    main()
