"""PROTOTYPE (throwaway): EXE-7 on macOS. A tiny process between the supervisor and one worker that makes the
worker's whole process tree end with the worker or with the supervisor. macOS has no cgroup, no
PR_SET_CHILD_SUBREAPER, no PR_SET_PDEATHSIG, no PID namespace, and refuses every memory rlimit (setrlimit
RLIMIT_AS / RLIMIT_DATA / RLIMIT_RSS fail with EINVAL), so each Linux piece needs a different stand-in:

    python -I -S -B reaper.py [--watch-parent] [--track | --resp] [--memory-gb N] [--report FILE] -- <worker...>

  --watch-parent  kqueue EVFILT_PROC/NOTE_EXIT on the supervisor (stand-in for PR_SET_PDEATHSIG: a process-level
                  event, fires on SIGKILL too, no thread caveat). The reaper then kills the tree.
  --track         remember every descendant by parent links, polled every 20 ms from the worker's start (stand-in
                  for a subreaper). A double-forked daemon whose middle process exits between two polls is
                  re-parented to launchd and lost.
  --resp          the reaper must have been started with responsibility_spawnattrs_setdisclaim (macproc.spawn): it
                  is then the RESPONSIBLE process of everything below it. Responsibility is inherited through fork,
                  exec and posix_spawn and survives setsid() and re-parenting to launchd, so "every process whose
                  responsible pid is mine" is the whole tree (stand-in for cgroup membership). It names only a live
                  process: the reaper, not the worker, must hold it, since it outlives the worker.
  --memory-gb N   tree memory cap by polling (every 100 ms) the sum of ri_phys_footprint over the tree; over the cap
                  the tree is stopped (SIGSTOP), then killed (stand-in for a cgroup memory limit and its oom_kill
                  count). Polling can overshoot between samples; the overshoot is reported.
  --crash-reports keep ReportCrash on. By default the reaper nulls its EXC_CRASH / EXC_CORPSE_NOTIFY exception ports
                  before it forks the worker (inherited by the whole tree, exec and posix_spawn included): without that,
                  every signal death writes an .ips file to ~/Library/Logs/DiagnosticReports, and the reaper's own
                  re-raise of the worker's signal writes a second one.
  --report FILE   JSON: processes killed after the worker ended, peak tree footprint, whether the cap fired, how
                  the reaper learnt of the end (worker exit, supervisor exit, SIGTERM).

The reaper closes its copies of the worker's protocol pipes (fds 0 and 1), so the supervisor sees EOF as soon as
the worker dies, and it exits the way the worker did (re-raising its signal).
"""
import json
import os
import select
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import macproc  # noqa: E402


def main():
    argv = sys.argv[1:]
    i = argv.index("--")
    opts, cmd = argv[:i], argv[i + 1:]
    o, j = {}, 0
    while j < len(opts):
        k = opts[j]
        if k in ("--watch-parent", "--track", "--resp", "--crash-reports"):
            o[k] = True
            j += 1
        else:
            o[k] = opts[j + 1]
            j += 2
    me = os.getpid()
    sup = os.getppid()
    resp_ok = macproc.responsible(me) == me
    mode = "resp" if o.get("--resp") and resp_ok else "track" if (o.get("--track") or o.get("--resp")) else "none"
    cap = int(float(o["--memory-gb"]) * (1 << 30)) if o.get("--memory-gb") else None
    stop = {"why": None}

    def on_term(sig, frm):
        stop["why"] = stop["why"] or f"signal {sig}"

    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, on_term)
    no_reports = None
    if not o.get("--crash-reports"):
        no_reports = macproc.suppress_crash_reports()
    pid = os.fork()
    if pid == 0:
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(s, signal.SIG_DFL)
        try:
            os.execv(cmd[0], cmd)
        finally:
            os._exit(127)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)

    kq = select.kqueue()
    evs = [select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT, select.KQ_NOTE_EXIT)]
    if o.get("--watch-parent"):
        evs.append(select.kevent(sup, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                 select.KQ_NOTE_EXIT))
    try:
        kq.control(evs, 0, 0)
    except OSError:                  # the supervisor is already gone
        stop["why"] = "supervisor gone at start"
    tracked = {}                     # pid -> start time (--track)
    peak = 0
    cap_fired = None
    last_poll = 0.0

    def tree_now():
        if mode == "resp":
            return macproc.responsible_tree(me)
        if mode == "track":
            for p, st in macproc.descendants(me):
                tracked.setdefault(p, st)
            return [p for p, st in list(tracked.items()) if macproc.start_time(p) == st]
        return [p for p, _ in macproc.descendants(me)]

    status = None
    while status is None and stop["why"] is None:
        try:
            got = kq.control(None, 4, 0.02 if mode == "track" else 0.1)
        except InterruptedError:
            continue
        for e in got:
            if e.ident == sup and e.ident != pid:
                stop["why"] = "supervisor exited"
        try:
            p, st = os.waitpid(pid, os.WNOHANG)
            if p == pid:
                status = st
                break
        except ChildProcessError:
            break
        now = time.monotonic()
        if mode == "track" or (cap and now - last_poll >= 0.1):
            last_poll = now
            procs = tree_now()
            if cap:
                fp = sum(macproc.footprint(q) for q in procs)
                peak = max(peak, fp)
                if fp > cap:
                    cap_fired = {"footprint_mb": fp >> 20, "procs": len(procs)}
                    for q in procs:
                        try:
                            os.kill(q, signal.SIGSTOP)
                        except OSError:
                            pass
                    stop["why"] = "memory cap"
    t_end = time.time()
    if status is None:               # supervisor died, SIGTERM, or the cap: the worker goes first
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        _, status = os.waitpid(pid, 0)
    killed = set()
    for _ in range(500):
        procs = tree_now()
        if not procs:
            break
        for q in procs:
            try:
                os.kill(q, signal.SIGSTOP)   # no fork race: stop the whole tree first, then kill it
            except OSError:
                pass
        for q in procs:
            try:
                os.kill(q, signal.SIGKILL)
                killed.add(q)
            except OSError:
                pass
        time.sleep(0.01)
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
    if o.get("--report"):
        try:
            with open(o["--report"], "w") as f:
                json.dump({"killed_after_worker": len(killed), "cleanup_s": time.time() - t_end, "mode": mode,
                           "resp_ok": resp_ok, "worker_signal": os.WTERMSIG(status) if os.WIFSIGNALED(status) else None,
                           "worker_exit": os.WEXITSTATUS(status) if os.WIFEXITED(status) else None,
                           "peak_mb": peak >> 20 if cap else None, "memory_cap": cap_fired,
                           "ended_by": stop["why"] or "worker exited",
                           "crash_reports_suppressed": no_reports == 0}, f)
        except OSError:
            pass
    if os.WIFSIGNALED(status):
        sig = os.WTERMSIG(status)
        if sig not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
        time.sleep(1)
    sys.exit(os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 72)


if __name__ == "__main__":
    main()
