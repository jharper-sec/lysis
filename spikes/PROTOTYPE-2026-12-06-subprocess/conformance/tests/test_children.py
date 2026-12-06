"""PROTOTYPE conformance cases for EXE-6: each test starts a child interpreter one way; the child computes
childpkg.<case>(3) and the test asserts the exact value."""
import asyncio
import json
import multiprocessing
import os
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

import childpkg

ROOT = Path(__file__).resolve().parent.parent
CALL = str(ROOT / "scripts" / "call.py")
PY = sys.executable
OTHER_PY = "C:/Python314/python.exe"   # an interpreter without the lysis bootstrap


def run(args, **kw):
    kw.setdefault("cwd", str(ROOT))
    return subprocess.run(args, capture_output=True, text=True, timeout=60, **kw)


def test_inproc():                      # control: in the worker itself
    assert childpkg.inproc(3) == 13


def test_run_script():
    assert run([PY, CALL, "run_script", "3"]).stdout.strip() == "14"


def test_run_c():
    assert run([PY, "-c", "import childpkg; print(childpkg.run_c(3))"]).stdout.strip() == "15"


def test_run_m():
    assert run([PY, "-m", "childpkg", "run_m", "3"]).stdout.strip() == "16"


def test_env_explicit():                # explicit minimal env: the token is not in it
    r = run([PY, CALL, "env_explicit", "3"], env={"SYSTEMROOT": os.environ["SYSTEMROOT"]})
    assert r.stdout.strip() == "17", r.stderr


def test_environ_clear():               # the test empties os.environ, child inherits the (C) environment
    saved = dict(os.environ)
    os.environ.clear()
    os.environ["SYSTEMROOT"] = saved["SYSTEMROOT"]
    try:
        r = run([PY, CALL, "environ_clear", "3"])
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert r.stdout.strip() == "18", r.stderr


def test_isolated():                    # -I: no PYTHON* vars, no user site, no script dir
    assert run([PY, "-I", CALL, "isolated", "3"]).stdout.strip() == "19"


def test_ignore_env():                  # -E
    assert run([PY, "-E", CALL, "ignore_env", "3"]).stdout.strip() == "20"


def test_no_site():                     # -S: site.py (and every .pth) skipped
    assert run([PY, "-S", CALL, "no_site", "3"]).stdout.strip() == "21"


def test_os_system(tmp_path):           # C-level spawn through cmd.exe, not subprocess
    out = tmp_path / "r.txt"
    assert os.system(f'""{PY}" "{CALL}" os_system 3 "{out}""') == 0
    assert out.read_text() == "22"


def test_mp_process():
    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue()
    p = ctx.Process(target=childpkg.mp_process, args=(3, q))
    p.start()
    try:
        assert q.get(timeout=60) == 23
    finally:
        p.join(30)


def test_mp_pool():
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as ex:
        assert list(ex.map(childpkg.mp_pool, [3])) == [24]


def test_grandchild():                  # child starts a grandchild
    assert run([PY, str(ROOT / "scripts" / "parent.py"), "grandchild", "3"]).stdout.strip() == "25"


def test_killed():                      # child is killed right after using the code (no atexit)
    p = subprocess.Popen([PY, str(ROOT / "scripts" / "hang.py"), "3"], stdout=subprocess.PIPE, text=True,
                         cwd=str(ROOT))
    try:
        assert p.stdout.readline().strip() == "26"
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
    assert server.stdout.readline().strip() == "27"


@pytest.mark.skipif(not os.path.exists(OTHER_PY), reason="no second interpreter")
def test_other_python():                # another interpreter: no lysis bootstrap installed there
    assert run([OTHER_PY, CALL, "other_python", "3"]).stdout.strip() == "28"


def test_stderr_empty():                # child stderr must stay empty (cloudpickle's helpers check this)
    r = run([PY, "-W", "ignore", CALL, "stderr_empty", "3"])
    assert r.stderr == "" and r.stdout.strip() == "29"


def test_env_dump():                    # the child's os.environ is exactly what the test passed
    r = run([PY, str(ROOT / "scripts" / "envdump.py")],
            env={"SYSTEMROOT": os.environ["SYSTEMROOT"], "FOO": "1"})
    d = json.loads(r.stdout)
    assert d["keys"] == ["FOO", "SYSTEMROOT"] and d["r"] == 30


def test_shell_cmd():                   # through cmd.exe, inherited env
    assert run(f'"{PY}" "{CALL}" shell_cmd 3', shell=True).stdout.strip() == "31"


def test_shell_env():                   # through cmd.exe, explicit env
    r = run(f'"{PY}" "{CALL}" shell_env 3', shell=True,
            env={"SYSTEMROOT": os.environ["SYSTEMROOT"], "COMSPEC": os.environ["COMSPEC"]})
    assert r.stdout.strip() == "32", r.stderr


def test_async_exec():
    async def go():
        p = await asyncio.create_subprocess_exec(PY, CALL, "async_exec", "3", stdout=subprocess.PIPE,
                                                 cwd=str(ROOT))
        out, _ = await p.communicate()
        return out.decode().strip()
    assert asyncio.run(go()) == "33"


_BORN = {}


def test_born_server():                 # a child started by a test and kept for later tests (outlives a mutant)
    p = _BORN.get("p")
    if p is None or p.poll() is not None:
        p = _BORN["p"] = subprocess.Popen([PY, str(ROOT / "scripts" / "server.py"), "born_server"],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=str(ROOT))
    p.stdin.write("3\n")
    p.stdin.flush()
    assert p.stdout.readline().strip() == "34"
