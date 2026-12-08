"""PROTOTYPE (throwaway, macOS spike): the process table on macOS, without /proc and without psutil.

Everything here is libSystem through ctypes, so it also runs in the reaper (python -I -S, no site-packages):

  all_pids()            proc_listallpids
  info(pid)             proc_pidinfo(PROC_PIDTBSDINFO): ppid, pgid, status (zombie), start time, comm, uid
  argv(pid)             sysctl(KERN_PROCARGS2)
  footprint(pid)        proc_pid_rusage(RUSAGE_INFO_V2).ri_phys_footprint: the memory figure Activity Monitor and
                        jetsam use (anonymous + compressed + IOKit, not shared file pages)
  responsible(pid)      responsibility_get_pid_responsible_for_pid (libquarantine, exported through libSystem):
                        the process the kernel holds responsible for pid (TCC uses it). Inherited across fork,
                        exec and posix_spawn, and NOT reset by setsid() or by re-parenting to launchd. A process
                        spawned with responsibility_spawnattrs_setdisclaim(attr, 1) becomes responsible for
                        itself and so for its whole tree. When the responsible process dies, survivors become
                        responsible for themselves: the attribute only names a LIVE process.
  spawn_disclaimed(..)  posix_spawn with that attribute (plus POSIX_SPAWN_CLOEXEC_DEFAULT, dup2 file actions for
                        fds 0-2 and a chdir file action), wrapped in a small Popen-like object.
"""
import ctypes
import os
import signal
import struct
import time

_libc = ctypes.CDLL(None, use_errno=True)

_libc.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
_libc.proc_listallpids.restype = ctypes.c_int
_libc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
_libc.proc_pidinfo.restype = ctypes.c_int
_libc.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
_libc.proc_pid_rusage.restype = ctypes.c_int
_libc.responsibility_get_pid_responsible_for_pid.argtypes = [ctypes.c_int]
_libc.responsibility_get_pid_responsible_for_pid.restype = ctypes.c_int
_libc.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                         ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]

PROC_PIDTBSDINFO = 3
SZOMB = 5
RUSAGE_INFO_V2 = 2


class BsdInfo(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint32), ("status", ctypes.c_uint32), ("xstatus", ctypes.c_uint32),
                ("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("uid", ctypes.c_uint32),
                ("gid", ctypes.c_uint32), ("ruid", ctypes.c_uint32), ("rgid", ctypes.c_uint32),
                ("svuid", ctypes.c_uint32), ("svgid", ctypes.c_uint32), ("rfu_1", ctypes.c_uint32),
                ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32), ("nfiles", ctypes.c_uint32),
                ("pgid", ctypes.c_uint32), ("pjobc", ctypes.c_uint32), ("e_tdev", ctypes.c_uint32),
                ("e_tpgid", ctypes.c_uint32), ("nice", ctypes.c_int32), ("start_sec", ctypes.c_uint64),
                ("start_usec", ctypes.c_uint64)]


def all_pids():
    n = _libc.proc_listallpids(None, 0)
    buf = (ctypes.c_int * (n + 256))()
    n = _libc.proc_listallpids(buf, ctypes.sizeof(buf))
    return [p for p in buf[:max(0, n)] if p > 0]


def info(pid):
    """dict(ppid, pgid, zombie, start, comm, uid) or None if the process is gone."""
    b = BsdInfo()
    if _libc.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, ctypes.byref(b), ctypes.sizeof(b)) != ctypes.sizeof(b):
        return None
    return {"ppid": b.ppid, "pgid": b.pgid, "zombie": b.status == SZOMB,
            "start": b.start_sec + b.start_usec / 1e6, "comm": b.comm.decode(errors="replace"), "uid": b.uid}


def start_time(pid):
    i = info(pid)
    return None if i is None or i["zombie"] else i["start"]


def argv(pid):
    mib = (ctypes.c_int * 3)(1, 49, pid)          # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    if _libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
        return []
    buf = ctypes.create_string_buffer(size.value)
    if _libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return []
    raw = buf.raw[:size.value]
    argc = struct.unpack_from("i", raw, 0)[0]
    rest = raw[4:]
    exe_end = rest.find(b"\0")
    rest = rest[exe_end:].lstrip(b"\0")
    parts = rest.split(b"\0")
    return [p.decode(errors="replace") for p in parts[:argc]]


def footprint(pid):
    buf = ctypes.create_string_buffer(512)
    if _libc.proc_pid_rusage(pid, RUSAGE_INFO_V2, buf) != 0:
        return 0
    return struct.unpack_from("Q", buf.raw, 16 + 7 * 8)[0]     # ri_phys_footprint


def responsible(pid):
    return _libc.responsibility_get_pid_responsible_for_pid(pid)


def alive(pids):
    out = []
    for p in pids:
        i = info(p)
        if i is not None and not i["zombie"]:
            out.append(p)
    return out


def children_map():
    kids, meta = {}, {}
    for p in all_pids():
        i = info(p)
        if i is None or i["zombie"]:
            continue
        kids.setdefault(i["ppid"], []).append(p)
        meta[p] = i
    return kids, meta


def descendants(pid):
    """[(pid, start)] of every live descendant, by parent links (misses anything re-parented to launchd)."""
    kids, meta = children_map()
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        for c in kids.get(p, ()):
            out.append((c, meta[c]["start"]))
            todo.append(c)
    return out


def responsible_tree(owner):
    """Every live process (other than owner) the kernel holds `owner` responsible for."""
    me = os.getpid()
    out = []
    for p in all_pids():
        if p in (owner, me):
            continue
        try:
            if responsible(p) == owner:
                i = info(p)
                if i is not None and not i["zombie"]:
                    out.append(p)
        except Exception:  # noqa: BLE001
            continue
    return out


def suppress_crash_reports():
    """Null this task's EXC_CRASH and EXC_CORPSE_NOTIFY exception ports, so a signal death writes no ReportCrash .ips
    file to ~/Library/Logs/DiagnosticReports. Inherited across fork, exec and posix_spawn; the exit status is
    unchanged (still a negative return code). Returns the kern_return_t."""
    task = ctypes.c_uint.in_dll(_libc, "mach_task_self_")
    exc_mask_crash, exc_mask_corpse_notify = 1 << 10, 1 << 13
    exception_default, thread_state_none_arm64 = 1, 5
    return _libc.task_set_exception_ports(task, exc_mask_crash | exc_mask_corpse_notify, 0, exception_default,
                                          thread_state_none_arm64)


# ------------------------------------------------------------------------------ disclaimed posix_spawn
POSIX_SPAWN_CLOEXEC_DEFAULT = 0x4000
POSIX_SPAWN_SETSIGDEF = 0x04
POSIX_SPAWN_SETSIGMASK = 0x08


def _cstrs(xs):
    arr = (ctypes.c_char_p * (len(xs) + 1))()
    arr[:-1] = [os.fsencode(x) for x in xs]
    arr[-1] = None
    return arr


def spawn(argv_, env, cwd=None, fds=(0, 1, 2), disclaim=True):
    """posix_spawn(argv_[0]) with fds[i] at i in the child and nothing else inherited. Returns the pid."""
    attr = ctypes.c_void_p()
    fa = ctypes.c_void_p()
    assert _libc.posix_spawnattr_init(ctypes.byref(attr)) == 0
    assert _libc.posix_spawn_file_actions_init(ctypes.byref(fa)) == 0
    try:
        flags = POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF
        assert _libc.posix_spawnattr_setflags(ctypes.byref(attr), ctypes.c_short(flags)) == 0
        empty = ctypes.create_string_buffer(8)          # sigset_t (uint32 on Darwin)
        assert _libc.posix_spawnattr_setsigmask(ctypes.byref(attr), empty) == 0
        full = ctypes.create_string_buffer(b"\xff\xff\xff\xff", 8)
        _libc.posix_spawnattr_setsigdefault(ctypes.byref(attr), full)
        if disclaim:
            rc = _libc.responsibility_spawnattrs_setdisclaim(ctypes.byref(attr), ctypes.c_int(1))
            if rc != 0:
                raise OSError(rc, "responsibility_spawnattrs_setdisclaim")
        for target, fd in enumerate(fds):
            assert _libc.posix_spawn_file_actions_adddup2(ctypes.byref(fa), fd, target) == 0
        if cwd is not None:
            assert _libc.posix_spawn_file_actions_addchdir_np(ctypes.byref(fa), os.fsencode(cwd)) == 0
        pid = ctypes.c_int()
        envl = [f"{k}={v}" for k, v in env.items()]
        rc = _libc.posix_spawn(ctypes.byref(pid), os.fsencode(argv_[0]), ctypes.byref(fa), ctypes.byref(attr),
                               _cstrs(argv_), _cstrs(envl))
        if rc != 0:
            raise OSError(rc, f"posix_spawn {argv_[0]}: {os.strerror(rc)}")
        return pid.value
    finally:
        _libc.posix_spawn_file_actions_destroy(ctypes.byref(fa))
        _libc.posix_spawnattr_destroy(ctypes.byref(attr))


class DisclaimedPopen:
    """Just enough of subprocess.Popen for the harness: text pipes on stdin/stdout, stderr to a file object."""

    def __init__(self, argv_, cwd, env, stderr, disclaim=True):
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        try:
            self.pid = spawn(argv_, env, cwd=cwd, fds=(in_r, out_w, stderr.fileno()), disclaim=disclaim)
        finally:
            os.close(in_r)
            os.close(out_w)
        self.stdin = os.fdopen(in_w, "w", encoding="utf-8")
        self.stdout = os.fdopen(out_r, "r", encoding="utf-8")
        self.returncode = None

    def poll(self):
        if self.returncode is None:
            try:
                p, st = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                return self.returncode
            if p:
                self.returncode = os.waitstatus_to_exitcode(st)
        return self.returncode

    def wait(self, timeout=None):
        t0 = time.monotonic()
        while self.poll() is None:
            if timeout is not None and time.monotonic() - t0 > timeout:
                import subprocess
                raise subprocess.TimeoutExpired(str(self.pid), timeout)
            time.sleep(0.02)
        return self.returncode

    def send_signal(self, sig):
        if self.poll() is None:
            try:
                os.kill(self.pid, sig)
            except ProcessLookupError:
                pass

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def kill(self):
        self.send_signal(signal.SIGKILL)
