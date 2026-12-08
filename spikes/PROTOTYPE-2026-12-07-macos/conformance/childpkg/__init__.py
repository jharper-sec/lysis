"""PROTOTYPE conformance target (Linux spike; macOS spike adds the last three): one function per way a test can start a child interpreter.

Each function is reached ONLY in the child its test starts (except `inproc`, the in-process control), so each
mutant's verdict says whether that launch style carries the mutant. Every function returns x + <k>; the test
asserts the exact value, so both mutants of each function (+ -> -, k -> k+1) are killed if the child runs them.
`IMPORT_K` is read at import by the `import_child` test's child only (an import-time mutant reached in a child).
"""

IMPORT_K = 7


def import_child(x):
    return x * IMPORT_K


def inproc(x):
    return x + 10


def run_script(x):
    return x + 11


def run_spawn(x):
    return x + 12


def run_c(x):
    return x + 13


def run_m(x):
    return x + 14


def env_explicit(x):
    return x + 15


def env_explicit_spawn(x):
    return x + 16


def environ_clear(x):
    return x + 17


def isolated(x):
    return x + 18


def ignore_env(x):
    return x + 19


def no_site(x):
    return x + 20


def os_system(x):
    return x + 21


def os_execve(x):
    return x + 22


def posix_spawn_environ(x):
    return x + 23


def mp_fork_process(x, q):
    q.put(x + 24)


def mp_fork_pool(x):
    return x + 25


def mp_forkserver_process(x, q):
    q.put(x + 26)


def mp_forkserver_pool(x):
    return x + 27


def mp_spawn_process(x, q):
    q.put(x + 28)


def mp_spawn_pool(x):
    return x + 29


def os_fork(x):
    return x + 30


def grandchild(x):
    return x + 31


def killed(x):
    return x + 32


def long_lived(x):
    return x + 33


def fs_long_lived(x):
    return x + 34


def other_python(x):
    return x + 35


def stderr_empty(x):
    return x + 36


def env_dump(x):
    return x + 37


def shell_cmd(x):
    return x + 38


def shell_env(x):
    return x + 39


def async_exec(x):
    return x + 40


def born_server(x):
    return x + 41


def setsid_child(x):
    return x + 42


def daemon(x):
    return x + 43


def run_spawn_nocf(x):          # macOS: subprocess reaches posix_spawn only with close_fds=False
    return x + 44


def env_explicit_nocf(x):
    return x + 45


def arch_exec(x):               # macOS: /usr/bin/arch (SIP-protected, platform binary) execs the interpreter
    return x + 46
