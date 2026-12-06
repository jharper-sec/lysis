"""PROTOTYPE conformance target: one function per way a test can start a child interpreter.

Each function is reached ONLY in the child its test starts (except `inproc`, the in-process control), so each
mutant's verdict says whether that launch style carries the mutant. Every function returns x + <k>; the test
asserts the exact value, so both mutants of each function (+ -> -, k -> k+1) are killed if the child runs them.
"""


def inproc(x):
    return x + 10


def run_script(x):
    return x + 11


def run_c(x):
    return x + 12


def run_m(x):
    return x + 13


def env_explicit(x):
    return x + 14


def environ_clear(x):
    return x + 15


def isolated(x):
    return x + 16


def ignore_env(x):
    return x + 17


def no_site(x):
    return x + 18


def os_system(x):
    return x + 19


def mp_process(x, q):
    q.put(x + 20)


def mp_pool(x):
    return x + 21


def grandchild(x):
    return x + 22


def killed(x):
    return x + 23


def long_lived(x):
    return x + 24


def other_python(x):
    return x + 25


def stderr_empty(x):
    return x + 26


def env_dump(x):
    return x + 27


def shell_cmd(x):
    return x + 28


def shell_env(x):
    return x + 29


def async_exec(x):
    return x + 30


def born_server(x):
    return x + 31
