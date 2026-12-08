"""PROTOTYPE conformance cases for EXE-6 on Linux and macOS (macOS spike: the posix_spawn path through subprocess,
which macOS builds take only with close_fds=False since they lack POSIX_SPAWN_CLOSEFROM, and /usr/bin/arch): each test starts a child interpreter one way; the child
computes childpkg.<case>(3) and the test asserts the exact value.

POSIX specifics: subprocess takes the posix_spawn path when the executable has a directory, cwd is None,
start_new_session is off, ... and the interpreter was built with POSIX_SPAWN_CLOSEFROM (official/distro 3.13+
builds; not python-build-standalone); otherwise _posixsubprocess.fork_exec. `run_script`/`env_explicit` pass cwd
(fork_exec), `run_spawn`/`env_explicit_spawn` do not (posix_spawn where available). multiprocessing 'fork' and
os.fork copy the worker without exec; 'forkserver' forks from a long-lived exec'd server."""
import asyncio
import json
import multiprocessing
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

import childpkg

ROOT = Path(__file__).resolve().parent.parent
CALL = str(ROOT / "scripts" / "call.py")
PY = sys.executable
OTHER_PY = os.environ.get("LYSIS_CONF_OTHER_PY", "/opt/uvpy/cpython-3.13-linux-x86_64-gnu/bin/python3.13")
PATHV = os.environ.get("PATH", "/usr/bin:/bin")


def run(args, cwd=str(ROOT), **kw):
    return subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=cwd, **kw)


def test_inproc():                      # control: in the worker itself
    assert childpkg.inproc(3) == 13


def test_import_child():                # import-time constant, read only in the child
    assert run([PY, CALL, "import_child", "3"]).stdout.strip() == "21"


def test_run_script():                  # cwd given: _posixsubprocess.fork_exec
    assert run([PY, CALL, "run_script", "3"]).stdout.strip() == "14"


def test_run_spawn():                   # cwd None: os.posix_spawn where the build allows it
    assert run([PY, CALL, "run_spawn", "3"], cwd=None).stdout.strip() == "15"


def test_run_c():
    assert run([PY, "-c", "import childpkg; print(childpkg.run_c(3))"]).stdout.strip() == "16"


def test_run_m():
    assert run([PY, "-m", "childpkg", "run_m", "3"]).stdout.strip() == "17"


def test_env_explicit():                # explicit minimal env, fork_exec path
    r = run([PY, CALL, "env_explicit", "3"], env={"PATH": PATHV})
    assert r.stdout.strip() == "18", r.stderr


def test_env_explicit_spawn():          # explicit minimal env, posix_spawn path
    r = run([PY, CALL, "env_explicit_spawn", "3"], cwd=None, env={"PATH": PATHV})
    assert r.stdout.strip() == "19", r.stderr


def test_environ_clear():               # the test empties os.environ; the child inherits the C environment
    saved = dict(os.environ)
    os.environ.clear()
    os.environ["PATH"] = saved["PATH"]
    try:
        r = run([PY, CALL, "environ_clear", "3"])
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert r.stdout.strip() == "20", r.stderr


def test_isolated():                    # -I
    assert run([PY, "-I", CALL, "isolated", "3"]).stdout.strip() == "21"


def test_ignore_env():                  # -E
    assert run([PY, "-E", CALL, "ignore_env", "3"]).stdout.strip() == "22"


def test_no_site():                     # -S: site.py (and every .pth) skipped
    assert run([PY, "-S", CALL, "no_site", "3"]).stdout.strip() == "23"


def test_os_system(tmp_path):           # C system(): /bin/sh -c, inherited C environment
    out = tmp_path / "r.txt"
    assert os.system(f"'{PY}' '{CALL}' os_system 3 '{out}'") == 0
    assert out.read_text() == "24"


def test_os_execve():                   # a child that execve()s with an explicit env (no token in it)
    assert run([PY, str(ROOT / "scripts" / "execer.py"), "os_execve", "3"]).stdout.strip() == "25"


def test_posix_spawn_environ(tmp_path):  # os.posix_spawn(..., os.environ): os.environ never holds the token
    out = tmp_path / "r.txt"
    pid = os.posix_spawn(PY, [PY, CALL, "posix_spawn_environ", "3", str(out)], os.environ)
    _, st = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(st) == 0
    assert out.read_text() == "26"


def _mp_process(method, fn, want):
    ctx = multiprocessing.get_context(method)
    q = ctx.Queue()
    p = ctx.Process(target=fn, args=(3, q))
    p.start()
    try:
        assert q.get(timeout=60) == want
    finally:
        p.join(30)


def _mp_pool(method, fn, want):
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context(method)) as ex:
        assert list(ex.map(fn, [3])) == [want]


def test_mp_fork_process():             # fork without exec: the child is a copy of the worker
    _mp_process("fork", childpkg.mp_fork_process, 27)


def test_mp_fork_pool():
    _mp_pool("fork", childpkg.mp_fork_pool, 28)


def test_mp_forkserver_process():       # forked from a server exec'd on first use
    _mp_process("forkserver", childpkg.mp_forkserver_process, 29)


def test_mp_forkserver_pool():
    _mp_pool("forkserver", childpkg.mp_forkserver_pool, 30)


def test_mp_spawn_process():
    _mp_process("spawn", childpkg.mp_spawn_process, 31)


def test_mp_spawn_pool():
    _mp_pool("spawn", childpkg.mp_spawn_pool, 32)


def test_os_fork():                     # raw os.fork(): the child computes and exits with os._exit
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        os.write(w, str(childpkg.os_fork(3)).encode())
        os._exit(0)
    os.close(w)
    data = os.read(r, 64)
    os.close(r)
    os.waitpid(pid, 0)
    assert data == b"33"


def test_grandchild():                  # child starts a grandchild
    assert run([PY, str(ROOT / "scripts" / "parent.py"), "grandchild", "3"]).stdout.strip() == "34"


def test_killed():                      # child is SIGKILLed right after using the code (no atexit)
    p = subprocess.Popen([PY, str(ROOT / "scripts" / "hang.py"), "3"], stdout=subprocess.PIPE, text=True,
                         cwd=str(ROOT))
    try:
        assert p.stdout.readline().strip() == "35"
    finally:
        p.kill()
        p.wait()


@pytest.fixture(scope="session")
def server():                           # long-lived child started before any mutant (warm-up)
    p = subprocess.Popen([PY, str(ROOT / "scripts" / "server.py"), "long_lived"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, cwd=str(ROOT))
    yield p
    p.stdin.close()
    p.wait(30)


def test_long_lived(server):
    server.stdin.write("3\n")
    server.stdin.flush()
    assert server.stdout.readline().strip() == "36"


@pytest.fixture(scope="session")
def fs_pool():                          # a forkserver pool created before any mutant (session fixture)
    ex = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("forkserver"))
    yield ex
    ex.shutdown()


def test_fs_long_lived(fs_pool):
    assert fs_pool.submit(childpkg.fs_long_lived, 3).result(60) == 37


@pytest.mark.skipif(not os.path.exists(OTHER_PY), reason="no second interpreter")
def test_other_python():                # another interpreter: no lysis bootstrap installed there
    assert run([OTHER_PY, CALL, "other_python", "3"]).stdout.strip() == "38"


def test_stderr_empty():                # child stderr must stay empty (cloudpickle's helpers check this)
    r = run([PY, "-W", "ignore", CALL, "stderr_empty", "3"])
    assert r.stderr == "" and r.stdout.strip() == "39"


def test_env_dump():                    # the child's os.environ is exactly what the test passed
    r = run([PY, str(ROOT / "scripts" / "envdump.py")], env={"PATH": PATHV, "FOO": "1"})
    d = json.loads(r.stdout)
    # macOS: CoreFoundation (linked by framework builds) adds __CF_USER_TEXT_ENCODING to every process it starts in
    keys = [k for k in d["keys"] if k not in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")]
    assert keys == ["FOO", "PATH"], d["keys"]
    assert d["r"] == 40


def test_shell_cmd():                   # through /bin/sh, inherited env
    assert run(f"'{PY}' '{CALL}' shell_cmd 3", shell=True).stdout.strip() == "41"


def test_shell_env():                   # through /bin/sh, explicit env
    r = run(f"'{PY}' '{CALL}' shell_env 3", shell=True, env={"PATH": PATHV})
    assert r.stdout.strip() == "42", r.stderr


def test_async_exec():
    async def go():
        p = await asyncio.create_subprocess_exec(PY, CALL, "async_exec", "3", stdout=subprocess.PIPE,
                                                 cwd=str(ROOT))
        out, _ = await p.communicate()
        return out.decode().strip()
    assert asyncio.run(go()) == "43"


_BORN = {}


def test_born_server():                 # a child started by a test and kept for later tests (outlives a mutant)
    p = _BORN.get("p")
    if p is None or p.poll() is not None:
        p = _BORN["p"] = subprocess.Popen([PY, str(ROOT / "scripts" / "server.py"), "born_server"],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(ROOT))
    p.stdin.write("3\n")
    p.stdin.flush()
    assert p.stdout.readline().strip() == "44"


def test_setsid_child():                # start_new_session=True: leaves the worker's process group
    assert run([PY, CALL, "setsid_child", "3"], start_new_session=True).stdout.strip() == "45"


def test_daemon(tmp_path):              # double-fork daemon: escapes process group and session, lingers 20 s
    out = tmp_path / "r.txt"
    run([PY, str(ROOT / "scripts" / "daemon.py"), "daemon", "3", str(out), "20"])
    t0 = time.time()
    while not out.exists() and time.time() - t0 < 30:
        time.sleep(0.02)
    assert out.read_text() == "46"


def test_run_spawn_nocf():              # close_fds=False, cwd None: subprocess takes os.posix_spawn on macOS
    assert run([PY, CALL, "run_spawn_nocf", "3"], cwd=None, close_fds=False).stdout.strip() == "47"


def test_env_explicit_nocf():           # the same with an explicit minimal env
    r = run([PY, CALL, "env_explicit_nocf", "3"], cwd=None, close_fds=False, env={"PATH": PATHV})
    assert r.stdout.strip() == "48", r.stderr


@pytest.mark.skipif(not os.path.exists("/usr/bin/arch"), reason="macOS only")
def test_arch_exec():                   # a SIP platform binary between the test and the interpreter, explicit env
    r = run(["/usr/bin/arch", "-arm64", PY, CALL, "arch_exec", "3"], env={"PATH": PATHV})
    assert r.stdout.strip() == "49", r.stderr
