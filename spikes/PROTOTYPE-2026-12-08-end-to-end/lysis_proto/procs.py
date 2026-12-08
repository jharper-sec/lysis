"""PROTOTYPE: starting, talking to, timing out and containing worker processes.

Containment here is a process group per worker, killed at its end and at supervisor exit. That is the degraded
mode of EXE-7 on macOS; the responsibility-reaper was validated by the macOS spike and is not rebuilt here.
"""
import atexit
import json
import os
import select
import signal
import subprocess
import time
from pathlib import Path

from .config import PROTO, PYC_CACHE, TMP_ROOT

_live = set()


def _cleanup():
    for pgid in list(_live):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass


atexit.register(_cleanup)


def env_for(tag):
    tmp = TMP_ROOT / tag
    tmp.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    env.update(PYTHONPATH=str(PROTO), PYTHONPYCACHEPREFIX=str(PYC_CACHE), TMPDIR=str(tmp) + "/",
               PYTHONHASHSEED="0")
    return env


def classify_rc(rc, killed_by_us):
    """VER-1, macOS map: a negative code is the signal (Darwin numbering)."""
    if killed_by_us:
        return "timeout"
    if rc is None:
        return "crashed (unclassified)"
    if rc < 0:
        try:
            return f"crashed (signal {signal.Signals(-rc).name})"
        except ValueError:
            return "crashed (unclassified)"
    return f"tool error (exit {rc})"


class Died(Exception):
    pass


class Timeout(Exception):
    pass


class WarmProc:
    def __init__(self, proj_file, python, cwd, tag):
        cr, cw = os.pipe()
        rr, rw = os.pipe()
        self.proc = subprocess.Popen(
            [str(python), "-X", f"pycache_prefix={PYC_CACHE}", "-m", "lysis_proto.warm", str(cr), str(rw),
             str(proj_file)],
            cwd=cwd, env=env_for(tag), pass_fds=(cr, rw), start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=open(TMP_ROOT / f"{tag}.err", "ab"))
        os.close(cr)
        os.close(rw)
        _live.add(self.proc.pid)
        self.w = os.fdopen(cw, "w", buffering=1)
        self.r = rr
        self.buf = b""
        self.started = time.perf_counter()

    def _readline(self, timeout):
        deadline = time.perf_counter() + timeout
        while b"\n" not in self.buf:
            left = deadline - time.perf_counter()
            if left <= 0:
                raise Timeout()
            ready, _, _ = select.select([self.r], [], [], min(left, 0.5))
            if ready:
                chunk = os.read(self.r, 1 << 20)
                if not chunk:
                    self.proc.wait()
                    raise Died(self.proc.returncode)
                self.buf += chunk
            elif self.proc.poll() is not None:
                raise Died(self.proc.returncode)
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def ready(self, timeout=180):
        return self._readline(timeout)

    def call(self, msg, timeout):
        try:
            self.w.write(json.dumps(msg) + "\n")
            self.w.flush()
        except BrokenPipeError:
            self.proc.wait()
            raise Died(self.proc.returncode)
        return self._readline(timeout)

    def kill(self):
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except OSError:
            pass
        self.proc.wait()
        _live.discard(self.proc.pid)

    def exit(self):
        try:
            self.w.write(json.dumps({"op": "exit"}) + "\n")
            self.w.flush()
            self.proc.wait(timeout=30)
        except Exception:
            pass
        self.kill()


def run_fresh(proj, python, spec, tag, timeout):
    """One fresh interpreter. Returns (result dict or None, status, wall)."""
    d = TMP_ROOT / "specs"
    d.mkdir(parents=True, exist_ok=True)
    sp = d / f"{tag}.json"
    out = d / f"{tag}.out.json"
    if out.exists():
        out.unlink()
    sp.write_text(json.dumps(dict(spec, proj=proj)))
    t0 = time.perf_counter()
    p = subprocess.Popen([str(python), "-X", f"pycache_prefix={PYC_CACHE}", "-m", "lysis_proto.fresh", str(sp),
                          str(out)], cwd=proj["root"], env=env_for(tag.split("-")[0]),
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    _live.add(p.pid)
    killed = False
    try:
        _, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        killed = True
        os.killpg(p.pid, signal.SIGKILL)
        _, err = p.communicate()
    try:
        os.killpg(p.pid, signal.SIGKILL)  # anything the tests left behind
    except OSError:
        pass
    _live.discard(p.pid)
    wall = time.perf_counter() - t0
    if not killed and p.returncode == 0 and out.exists():
        return json.loads(out.read_text()), "ok", wall
    status = classify_rc(p.returncode, killed)
    res = None
    dump = Path(str(out) + ".dump")
    if dump.exists():
        res = {"dump": dump.read_text()[-3000:]}
    if not killed:
        res = dict(res or {}, stderr=(err or b"").decode(errors="replace")[-2000:])
    return res, status, wall
