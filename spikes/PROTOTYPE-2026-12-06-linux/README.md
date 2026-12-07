# PROTOTYPE: lysis Linux spike (6 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/linux-2026-12-06`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/`, plus a
> conformance suite in `conformance/`. It starts from the subprocess prototype (`spike/subprocess-2026-12-06`),
> ported to Linux and run in Docker.

## The question

Every spike so far ran on Windows. v0.9 claims the same design on Linux (EXE-1: "the same design on Linux, macOS
and Windows") and names Linux mechanisms it never tried: "a process group or cgroup" for EXE-7, a per-platform
exit-code map for VER-1. The subprocess spike left Linux open in so many words: `_posixsubprocess.fork_exec`,
`os.posix_spawn`, and the `fork` and `forkserver` start methods.

**Does v0.9 hold on Linux?** Specifically:
- **EXE-6 / VER-6.** Does the child-propagation mechanism reach every way a POSIX test starts a Python child:
  `subprocess` via `fork_exec` and via `posix_spawn`, `os.execve`, `os.posix_spawn`, `os.system`, shells, and
  `multiprocessing` with `fork`, `forkserver` (3.14's default on Linux) and `spawn`? How much of the Windows
  mechanism carries over unchanged?
- **INS-6.** Does per-function code swapping behave identically on Linux, and across CPython 3.10–3.15 (3.10 has
  no `co_qualname`; 3.15 is new)?
- **EXE-7.** Which Linux mechanism makes a worker's whole process tree die with the worker and with the
  supervisor, and caps the tree's memory: a process group, a child subreaper, a cgroup, a PID namespace?
- **VER-1.** What does the supervisor see for each way a mutant can kill a worker on Linux, directly and through
  each containment wrapper? Which outcomes are ambiguous?
- **EXE-4.** Does the tree stay byte-identical?

## Verdict

**v0.9 mostly holds on Linux, but three requirements need Linux-specific mechanisms the doc does not yet name,
and one of the mechanisms it does name (a process group) is not enough.**

1. **EXE-6 / VER-6: the Windows mechanism does not carry over unchanged.** On Windows one wrapper
   (`_winapi.CreateProcess`) puts the token into every explicit environment. A POSIX test has four ways to pass
   one (`fork_exec`, `posix_spawn`, `posix_spawnp`, `execve`), each needs a wrapper, and so does a fork without
   exec, which runs no `.pth`. Without them (`prop-win`), werkzeug's 40 child-only mutants all came out *not
   activated*: 11 missed kills and 7 missed timeouts, because `tests/conftest.py` starts every dev server with
   `env={**os.environ, ...}`. The conformance suite missed 18 more. With them (`prop`), the result matched the
   oracle on every mutant of werkzeug (95) and cloudpickle (45). On the conformance suite it matched on 68 of
   72; the other 4 are the two gaps EXE-6 already says to report (a child run with `-S`, and another
   interpreter).
2. **Forkserver needs the mutant looked up at import time, not a forkserver restart.** 3.14 starts
   `multiprocessing` pools from a forkserver by default on Linux, and a session-scoped pool keeps it alive across
   mutants. It cannot be restarted under a live pool: `_stop()` never returns, and killing it breaks the pool.
   A finder that reads the worker's current mutant whenever a module is imported serves every forkserver and pool
   case correctly. It also cuts the born-alive recycles (PERF-1) from 15 to 1 on cloudpickle and from 17 to 1 on
   werkzeug, since a child is a carrier only if it actually built the mutated module.
3. **EXE-7: a process group is not enough.** A test daemon that double-forks and calls `setsid` escaped `pgroup`
   in every rep (5/5, whether the worker or the supervisor was killed). A child subreaper, a cgroup and a PID
   namespace each left 0 survivors in every rep, on every project. Only the cgroup caps the *tree's* memory
   (`RLIMIT_AS` is per process: 4 children × 1.5 GB ran to 6 GB under a 4 GB limit). Following parent links is
   not enough to find escapees either: the double-forked daemon only shows up in a scan of the process table.
4. **VER-1: the Linux map is mostly clean, with three ambiguities.** A negative return code is the signal. But
   (a) a reaper running as pid 1 of a PID namespace cannot re-raise a signal, so 128 + n collides with
   `os._exit(128 + n)`; (b) an OOM kill reads as SIGKILL (−9) unless the cgroup's `oom_kill` count is read; and
   (c) deep recursion gives SIGSEGV on 3.10, `RecursionError` (rc 1) on 3.11+, and −9 (an OOM kill) under a
   0.5 GB cap.
5. **INS-6 holds on CPython 3.10–3.15.** There were 0 violations on all six versions, and the numbers match
   Windows on 3.11–3.14. 3.10 has no `co_qualname`, so the swap falls back to the function name.
6. **EXE-4 holds only as far as EXE-6 does.** With `prop`, the tree was byte-identical after every run. With
   `prop-win`, the conformance tree gained `childpkg/__pycache__/__init__.cpython-314.pyc`. Children that never
   ran the bootstrap also never set `sys.dont_write_bytecode`: a propagation gap is also a dirty-tree gap.

Pebble (65 mutants, process pools on `fork`, `forkserver` and `spawn`) changes none of this. Both variants
detected exactly what the oracle detected. prop-win needed nearly twice as many recycles to stay correct.

## What the prototype implements

Everything is the subprocess prototype's pipeline (code swap, worker-lifetime session fixtures, warm-up,
`gc.freeze()`, VER-3/5/7/8/10 escalation, the oracle, the PERF-5 resource monitor), ported from `_winapi` and
Job Objects to POSIX. What changed:

**Child propagation (`lysis_spike/child.py`, about 560 lines).** The same token, `.pth` bootstrap, meta-path
loader and JSONL records as on Windows, plus:
1. **Process-creation wrappers** (POSIX level). On Windows one call, `_winapi.CreateProcess`, carries every
   explicit environment. On Linux there are four, and the worker and every bootstrapped child wrap them all:
   - `_posixsubprocess.fork_exec`: `env_list` is positional argument 5 in CPython 3.10–3.15. 3.11+ binds it in
     `subprocess` at import (`subprocess._fork_exec`), so both names are patched.
   - `os.posix_spawn` / `os.posix_spawnp`: `subprocess` takes this path itself when the executable has a
     directory, `cwd` is `None` and the build has `POSIX_SPAWN_CLOSEFROM` (the official `python:3.14` image
     does; python-build-standalone 3.13 does not), so whether a test's child goes through `fork_exec` or
     `posix_spawn` depends on the interpreter build.
   - `os.execve`: a test that replaces its own process with an explicit environment.

   Each adds the token to an explicit environment and records the spawn with how it was made.
2. **Fork without exec.** A child made by `os.fork()` or `multiprocessing`'s `fork` start method runs no `.pth`:
   it is a copy of the worker. `os.register_at_fork(after_in_child=...)` (one trampoline, since it cannot be
   unregistered) reopens the record files, writes "started" with `fork: true`, and in coverage mode installs a
   recorder (`wf`) so the fork's reach is attributed like a child's. In mutant mode the fork already runs the
   swapped code (it copied the worker's memory), so its probe hit is the activation evidence.
3. **Forkserver: a dynamic finder.** 3.14 starts `multiprocessing` pools from a forkserver by default on Linux.
   The forkserver is a child that imports modules once and forks every pool process from that image, so it
   lives across mutants (a session-scoped pool keeps it alive for the worker's whole life). The first design
   restarted it per mutant; it hangs (result 6). Instead, at POSIX level the token only says where to look, and
   the worker writes the current mode and mutant to `state.json` in the control directory at every activation.
   Every bootstrapped child installs a finder that reads `state.json` **when the module is imported**, so a
   forkserver started under no mutant serves each later pool process the mutant active when that process
   imports the module. A process that had already imported the mutated module (`loaded` records), or a worker
   fork made under a mutant, is a carrier and counts as "born alive" at the boundary (PERF-1).
4. **Infrastructure children.** `resource_tracker` and `forkserver` processes are recorded as infrastructure, not
   test children.

`prop-win` runs the Windows mechanism as it was (token in the C environment plus the bootstrap, no POSIX
wrappers, no fork hook, static finder) to show what carries over unchanged. `prop` is the full POSIX level.

**EXE-7 (`lysis_spike/reaper.py`, about 220 lines).** A small process between the supervisor and each worker,
with five mechanisms compared (`--mech`):

| mechanism | how | supervisor SIGKILLed | worker SIGKILLed | tree memory cap |
|---|---|---|---|---|
| `none` | worker is the supervisor's child | — | — | — |
| `pgroup` | `start_new_session`; the supervisor `killpg`s the group when the worker dies; the worker's watchdog `killpg`s its own group when its pipe to the supervisor closes | watchdog | supervisor | no |
| `subreaper` | reaper with `PR_SET_CHILD_SUBREAPER` and `PR_SET_PDEATHSIG(SIGTERM)`; when the worker ends or the supervisor dies it kills its children repeatedly; orphans that double-fork are re-parented to it | PDEATHSIG | reaper | no |
| `cgroup` | `subreaper` plus a cgroup per worker (v1 here: memory, freezer, pids, under a delegated `lysis/` subtree); the tree is frozen, killed, thawed | PDEATHSIG | reaper | yes |
| `pidns` | `unshare --user --map-current-user --pid --fork --kill-child --mount-proc`, the reaper as pid 1; `PDEATHSIG(SIGKILL)` on `unshare` | kernel | kernel | no (needs a cgroup too) |

The reaper closes its copy of the worker's pipes, so the supervisor sees EOF when the worker dies, and exits
the way the worker did (re-raising its signal; as pid 1 of a namespace, where that is impossible, 128 + n).

**Variants.**

| variant | coverage | mutant in children | process-creation wrappers | fork hook | finder |
|---|---|---|---|---|---|
| `prop-win` | worker + bootstrapped children | yes, if the token arrives | no (Windows mechanism) | no | static, from the token |
| `prop` | worker + children + worker forks | yes | `fork_exec`, `posix_spawn(p)`, `execve` | yes | dynamic (`state.json`) |

**Oracle (c′)** as in the subprocess spike: the mutant as plain source in a disposable copy, a fresh interpreter,
children importing the copy.

## Setup

**Machine.** Docker Desktop on WSL2 (kernel 5.15, cgroup v1, 22 CPUs, 31 GB), Windows 11 host.
- Image `lysis-linux-spike` (`docker/Dockerfile`): `python:3.14-slim`, plus CPython 3.10, 3.11, 3.12, 3.13 and
  3.15 from `uv python install` (python-build-standalone) for the INS-6 matrix. The container runs privileged;
  a root helper (`/usr/local/bin/lysis-cg-delegate`, written by the Dockerfile) creates and chowns `/sys/fs/cgroup/{memory,freezer,pids}/lysis`,
  as systemd's `Delegate=yes` would on cgroup v2. Workers run as an unprivileged user.
- Each project has its own venv (CPython 3.14.10, pytest 9.2.0) with the bootstrap `.pth` installed.
- Workers run with `-B`, `PYTHONDONTWRITEBYTECODE` and `-p no:cacheprovider`. Every phase checks the tree hash
  before and after (`results/<project>/treehash.log`).

| key | project | why | tests | mutants (population) |
|---|---|---|---|---|
| werkzeug | werkzeug 3.1.9 | `dev_server` tests: a server per test in a child, the reloader in a grandchild (all 25 run on Linux) | 981 | 95 (1866) |
| cloudpickle | cloudpickle 3.1.3+1 (b92b61d) | pickles in the worker, unpickles in a subprocess; `multiprocessing` with `fork` | 274 | 45 (66) |
| pebble | pebble 5.2.3+5 (f274c00) | process pools with `fork`, `forkserver` and `spawn`; nothing deselected (one test hangs on Windows) | 424 | 65 (154) |
| conf | conformance suite (`conformance/`) | one POSIX launch style per test | 35 | 72 |

## Method

1. **Map, baseline, sample** as in the subprocess spike. Strata caps: *child-only* 40, *both* 30,
   *import-child* 15, *parent-only* 10 (control). The conformance suite is sampled in full.
2. **Audited runs**, pool 3 (conformance pool 2), cgroup containment: `prop-win`, then `prop`.
3. **Oracle (c′)** on every sampled mutant; every prop/oracle disagreement is re-run (oracle twice more, prop
   fresh, prop in a clean warm worker) and the oracle settled by majority (`report.py`).
4. **EXE-7** (`orphans`), per mechanism, 5 times each: SIGKILL the worker while the child-reaching tests have
   children running; SIGKILL the supervisor. Count every descendant still alive 3–8 s later (descendants are
   followed continuously from the worker's start).
5. **VER-1** (`probes/crashes.py`): a worker-like interpreter dies in 15 ways, run directly, under the reaper with
   a 0.5 GB cgroup, and as pid 1's child in a PID namespace; the recursion cases again on 3.10 and 3.12. Then a
   test tree of 4 children × 1.5 GB against a 4 GB cap: per-process `RLIMIT_AS` against the cgroup.
6. **Forkserver** (`probes/forkserver_stop.py`): can a worker restart the forkserver while a session-scoped pool
   lives? 3.12, 3.13, 3.14.
7. **INS-6** (`conformance/swap/run_conformance.py`, from the code-swap spike): every function-body mutant of the
   swap conformance modules, guard vs swap, on CPython 3.10–3.15.

## Results

Tables are printed by `python report.py` from `results/` (copy in `results/tables.md`). The settled oracle is
the majority over the oracle and its two re-runs (step 3).

### 1. Verdicts against the oracle

| project | n | oracle (settled) | prop-win agrees | prop-win misses | prop agrees |
|---|---|---|---|---|---|
| werkzeug | 95 | survived 59, killed 28, timeout 7, unviable 1 | 54 | 11 kills, 7 timeouts (all child-only) | **95** |
| cloudpickle | 45 | survived 22, killed 21, timeout 1, unviable 1 | 45 | 0 | **45** |
| conf | 72 | killed 72 | 50 | 22 kills | **68** |
| pebble | 65 | killed 27, survived 24, timeout 13, crashed 1 | 59 | 0 (6 killed ↔ timeout swaps) | **60** (5 killed ↔ timeout swaps) |

- **werkzeug, prop-win:** all 40 child-only mutants come out *not activated*, and so does one *both* mutant
  whose test needs the server. The cause is `tests/conftest.py:109`, which starts every dev server with
  `env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONPATH": tmp_dir}`. On POSIX that goes straight to
  `fork_exec`'s `env_list`, the C-level token is not in it, and the server never bootstraps. On Windows the
  `CreateProcess` wrapper caught the same call; this is the case the subprocess spike called "Linux open".
- **cloudpickle:** both variants agree everywhere. Its children inherit the environment, and its `fork` cases
  run code already loaded in the worker.
- **conf, prop:** the 4 disagreements are the `no_site` and `other_python` cases: a child run with `-S` (no
  `.pth`), and an interpreter without the bootstrap. The oracle kills them because its children import the mutated
  copy from disk. lysis cannot reach them, so EXE-6 says to report them (*not reached out of process*); they were
  re-run three ways and stayed the same.
- **pebble:** both variants detect exactly the mutants the oracle detects, and leave undetected exactly the ones
  it leaves (65 of 65 on detected vs. survived). Every disagreement is *killed* against *timeout* on the pool
  tests, where a mutant can make a pool either fail fast or hang. All were re-run:
  - 4 time out in the oracle every time and are killed by prop every time (warm, fresh and clean warm).
  - 1 (`base_pool:81`) is the reverse.
  - So these are differences of path (the oracle runs a fresh interpreter on a disposable copy), not of warm
    state.
  - `process:473` crashed the worker under prop and in 2 of 3 oracle runs; prop-win reported it killed.

  Pebble's children mostly inherit the environment, so prop-win's gaps don't show here. prop-win stays correct
  only by recycling: it treats every child started under a mutant as a carrier, which means 31 recycles against
  prop's 17.

### 2. Conformance, per POSIX launch style

| launch style | prop-win | prop | how prop's child was started |
|---|---|---|---|
| `subprocess` (script, `-c`, `-m`, `-I`, `-E`, `env` cleared in `os.environ`, shells, asyncio, `setsid`) | killed | killed | `fork_exec` (`run_spawn`: `posix_spawn`) |
| `subprocess` with an explicit `env=` (`env_explicit`, `env_explicit_spawn`, `env_dump`, `shell_env`) | **not activated** | killed | `fork_exec` / `posix_spawn` |
| `os.execve` with an environment, `os.posix_spawn` with an environment | **not activated** | killed | `execve` / `posix_spawn` |
| `os.system` | killed | killed | libc `system()`: no wrapper sees it; the child inherits the C environment |
| `multiprocessing` `fork` (Process, Pool), `os.fork()` | **no coverage** | killed | fork without exec: the at-fork hook |
| `multiprocessing` `forkserver` (Process, Pool) | killed | killed | forked from the forkserver; the finder looks up the mutant at import |
| `multiprocessing` `spawn` (Process, Pool) | killed | killed | `fork_exec` |
| grandchild, daemon (double fork + `setsid`), killed child | killed | killed | |
| session-scoped child (`long_lived`, `fs_long_lived`) | killed | killed | warm → *not activated* → fresh: killed (VER-10) |
| child started by a session fixture before the mutant (`born_server`) | killed | killed | born alive → confirm failed → fresh: killed |
| `-S`, another interpreter | no coverage | no coverage | reported gaps (EXE-6) |

**`subprocess` picks its path by interpreter build.** It uses `posix_spawn` when the executable path has a
directory, `cwd` is `None` and the build has `POSIX_SPAWN_CLOSEFROM`. The official `python:3.14` image does;
python-build-standalone 3.13 does not. So the same test reaches different C calls on different builds, and a
`fork_exec`-only wrapper passes on one build and fails on the other.

### 3. Children in real suites

| project | tests | tests reaching children | processes started | of them forks without exec | not bootstrapped | points reached only in children |
|---|---|---|---|---|---|---|
| werkzeug | 981 | 25 | 33 | 0 | 1 | 126 |
| cloudpickle | 274 | 62 | 146 | 36 | 0 | 0 |
| pebble | 424 | 277 | 650 | 437 | 2 | 10 |
| conf | 35 | 32 | 37 | 8 | 2 | 63 |

Forks without exec are most of pebble's children (437 of 650) and a quarter of cloudpickle's. On Windows these
are `spawn`s and the `.pth` covers them; on Linux only the at-fork hook does.

### 4. Audited runs

| project | variant | wall s | warm median s/mutant | workers | runs with child activation | born-alive recycles | escalated |
|---|---|---|---|---|---|---|---|
| werkzeug | prop-win | 218 | 0.30 | 75 | 0 | 17 | 40 (not activated) |
| werkzeug | prop | 1063 | 0.46 | 40 | 53 | 1 | 7 (timeout) |
| cloudpickle | prop-win | 904 | 0.28 | 32 | 17 | 15 | 1 |
| cloudpickle | prop | 904 | 0.23 | 18 | 18 | 1 | 1 |
| conf | prop-win | 63 | 0.08 | 36 | 37 | 2 | 22 |
| conf | prop | 64 | 0.09 | 18 | 59 | 2 | 6 |
| pebble | prop-win | 9482 | 3.76 | 85 | 19 | 31 | 13 |
| pebble | prop | 9472 | 2.62 | 69 | 19 | 17 | 12 |

- werkzeug prop is slower than prop-win because it actually runs the mutants in the dev servers: 7 of them hang
  a server until the timeout. On Windows the same 95 mutants took 3.3 h.
- **Born-alive recycles.** prop-win uses the Windows rule: every child started under a mutant carries it, so a
  session pool's `resource_tracker` or forkserver started during a mutant forces a recycle. prop counts only
  processes that built the mutated module, plus worker forks made under it. That gives 1 recycle instead of 15
  (cloudpickle) and 17 (werkzeug), with no change in verdicts.

### 5. EXE-4: the project tree

Every phase of every project left the tree byte-identical, except the two conformance `prop-win` audited runs:
`e56348590c17fd54` → `76b6cd9139943210`, with `childpkg/__pycache__/__init__.cpython-314.pyc` written. Those
children were started with an explicit environment, never bootstrapped, and so never set
`sys.dont_write_bytecode`. Pebble's tree stayed unchanged through all four of its phases.

### 6. EXE-7: what outlives a SIGKILLed worker or supervisor

5 reps each. Survivors are counted two ways. The first follows parent links from the worker (descendants are
recorded continuously from its start). The second scans the whole process table for the project's interpreter.

| project | tests | none | pgroup | subreaper | cgroup | pidns |
|---|---|---|---|---|---|---|
| conf | all 32 child tests, kill worker | 3 / 4 every rep | 0 / 1 (4 of 5 reps) | 0 / 0 | 0 / 0 | 0 / 0 |
| conf | all 32 child tests, kill supervisor | 3 / 4 every rep | 0 / 1 every rep | 0 / 0 | 0 / 0 | 0 / 0 |
| conf | `daemon`, `born_server`, either kill | 0 / 1 every rep | 0 / 1 every rep | 0 / 0 | 0 / 0 | 0 / 0 |
| werkzeug | 25 dev-server tests, kill worker | 0–2 / 1–2 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| werkzeug | 25 dev-server tests, kill supervisor | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |

- Under `none`, the survivors are worker forks, `multiprocessing`'s `resource_tracker`, test servers and the
  daemon.
- Under `pgroup` the survivor is always the conformance daemon. It double-forks and calls `setsid`, which
  leaves the group; parent links lose it at the first fork, and only the table scan finds it.
- The worker itself never outlived the supervisor (0/5 under every mechanism): its watchdog thread exits when
  the supervisor's pipe closes. Its children are another matter, which is the whole point of EXE-7.
- `pidns` needs unprivileged user namespaces, which some distributions restrict (for example Ubuntu 24.04's
  AppArmor policy) and Docker's default seccomp profile blocks. The container here ran privileged.

### 7. VER-1: what the supervisor sees (CPython 3.14, kernel 5.15)

| way to die | direct | reaper + cgroup | pid namespace (reaper as pid 1) |
|---|---|---|---|
| exit 0 / `sys.exit(3)` / uncaught exception | 0 / 3 / 1 | same | same |
| `os._exit(139)` | 139 | 139 | 139 (**= SIGSEGV here**) |
| null deref, `raise SIGSEGV` | −11 | −11 | 139 |
| `os.abort()` | −6 | −6 | 134 |
| SIGFPE / SIGBUS | −8 / −7 | same | 136 / 135 |
| SIGKILL / SIGTERM self | −9 / −15 | same | 137 / 143 |
| Python recursion, limit 10⁶ | 1 (3.10: **−11**) | **−9** (OOM under 0.5 GB) | 1 |
| C stack overflow | 1 (3.10: **−11**) | 1 | 1 |
| `MemoryError` (`RLIMIT_AS` 1 GB) | 1 | 1 | 1 |
| OOM kill (cgroup 512 MB) | — | **−9** (same as SIGKILL) | — |

**Tree memory**, 4 children × 1.5 GB against a 4 GB limit:
- Per-process `RLIMIT_AS` 4 GB: all 4 children succeeded, 6 GB in total, so the tree was uncapped.
- cgroup `memory.limit` 4 GB: 2 children were OOM-killed (−9) at a peak of 4096 MB, and `memory.oom_control`
  reported 2 kills. The worker itself exited 0. A test that tolerates a dead child would pass, so the supervisor
  only learns about it from the cgroup.

### 8. Forkserver restart (3.12, 3.13, 3.14: identical)

A session-scoped `ProcessPoolExecutor` on the forkserver, then three ways to get a fresh forkserver:

| how | stop returns | session pool afterwards | a new pool |
|---|---|---|---|
| leave it | — | works | works (same forkserver) |
| `ForkServer._stop()` | **no** (blocked 5 s, joined and abandoned) | works | not tried |
| SIGKILL the forkserver | 0.5 s | **`BrokenProcessPool`** | works (new forkserver) |

So restarting the forkserver per mutant either hangs the worker or breaks the session fixture. The dynamic finder
avoids the problem: the forkserver imports nothing mutated, and each pool process imports whatever mutant is
current.

### 9. INS-6 on CPython 3.10–3.15 (Linux)

| CPython | mutants | reach | INS violations | stale live |
|---|---|---|---|---|
| 3.10.22 | 101 | direct 94, via enclosing 5, unreachable 2 | 0 | 0 |
| 3.11.18 | 101 | direct 94, via enclosing 5, unreachable 2 | 0 | 2 |
| 3.12.16 – 3.15.2 | 101 | direct 97, via enclosing 2, unreachable 2 | 0 | 2 |

In every version the active result differs from the guard on 5 mutants and the swap hits zero functions on 9.
Those are the same mutants as on Windows, and the 3.11–3.14 rows equal the Windows rows. 3.12+ inlines
comprehensions (PEP 709), so 3 mutants move from "via enclosing" to "direct", as the code-swap spike found. On 3.10, where there is no `co_qualname`,
the swap matches by `co_name` plus the first line. That gives the same reach with no false matches in this suite.

## Proposed requirement changes

Proposals only; the requirements doc is not changed by this spike.

- **EXE-6.** Say how the channel survives an explicit environment on each platform. The hook alone does not do
  it, because the hook runs only once a child has the token. On POSIX, every process-creation primitive a test
  can reach with its own environment is wrapped in the worker and in every bootstrapped child:
  `_posixsubprocess.fork_exec` (plus the name `subprocess` binds at import on 3.11+), `os.posix_spawn`,
  `os.posix_spawnp` and `os.execve`. On Windows the one wrapper is `CreateProcess`. Children made by fork
  without exec (`os.fork`, `multiprocessing`'s `fork` start method) run no start-up hook; an at-fork hook
  records them and attributes their coverage, and they already run the swapped code. Add to the list of launch
  styles in the requirement: an explicit `env=`, `os.execve`, `os.posix_spawn`, and the `fork` and
  `forkserver` start methods.
- **EXE-6 / VER-6, forkserver.** A child imports the mutant that is current *when it imports the module*, read
  from the worker's private channel at import time, not the one it was started under. Long-lived servers that
  fork children (`multiprocessing`'s forkserver, a session-scoped pool) then serve each mutant correctly without
  a restart. A restart cannot be required: under a live session pool it either hangs or breaks the pool.
- **EXE-1.** "No fork" describes the warm worker's own design. It should not read as "tests may not fork": a
  worker fork made under a mutant carries the swapped code and is handled by EXE-6 and PERF-1.
- **PERF-1.** Define a *born-alive carrier* as a child that can still run the finished mutant: one that imported
  the mutated module, or a fork of the worker made while the mutant was active. A child that was merely started
  during the mutant is not a carrier. On Linux that cut recycles from 15 to 1 on cloudpickle and from 17 to 1 on
  werkzeug, and from 31 to 17 on pebble, with the same verdicts.
- **EXE-7.** Replace "a process group or cgroup on Linux" with a mechanism that survives `setsid` and double
  forks: a cgroup per worker (it also gives the tree memory limit the requirement asks for), with a child
  subreaper. On Linux, the memory limit is a cgroup limit; `RLIMIT_AS` is per process and does not satisfy
  "applies to the worker's whole process tree".
  - Degraded mode (EXE-8) when no cgroup is delegated to the user: a subreaper (tree termination without a
    memory cap) or a PID namespace where user namespaces are allowed. Report it at run time.
  - Orphan checks (GOV-1) scan the process table, not just the worker's descendants.
  - `PR_SET_PDEATHSIG` fires on the death of the creating *thread*, not the process, so the supervisor must
    start reapers from a thread that lives as long as it does.
- **VER-1.** Add the Linux ambiguities to the per-platform map:
  - Under a PID-namespace reaper, a signal death arrives as 128 + n and collides with `os._exit(128 + n)`.
    Report it as *crashed (unclassified)* unless the reaper reports the signal out of band (this prototype's
    reaper writes it to a report file).
  - An OOM kill arrives as SIGKILL. Classify it from the cgroup's `oom_kill` counter, as a resource-limit
    outcome, not *crashed (signal)*.
  - Runaway recursion can be a SIGSEGV (3.10), a `RecursionError` (3.11+), or an OOM kill under a memory limit.
    Classify it by outcome, not by assuming one.
- **EXE-7 / PERF-5.** Read OOM kills of *children* from the cgroup even when the worker exits 0, and report them
  per mutant: a test that tolerates a dead child would otherwise hide the limit.
- **EXE-4.** State that a child the hook does not reach can write bytecode into the project. GOV-1's tree check
  is what catches a propagation gap there (it caught this one).
- **EXE-8.** Note that `subprocess` reaches `fork_exec` or `posix_spawn` depending on the interpreter build
  (`POSIX_SPAWN_CLOSEFROM`), so the conformance suite runs on more than one build per platform.
- **INS-6.** Holds as written on 3.10–3.15. If 3.10 stays supported, note the `co_qualname` fallback
  (`co_name` plus first line, checked by value).

## Still unanswered

- **Killed vs. timeout on hanging pools** (pebble). The label for the same mutant depends on the path, even
  though detection doesn't. VER-8 settles timeouts by re-running fresh; whether lysis should also reconcile a
  warm *killed* against a fresh *timeout* was not tested.
- **Pebble cost.** Its warm median is 2.6 s per mutant, against 0.1–0.5 s elsewhere. Each worker start rebuilds
  its process pools, and the session pools make many recycles. Linux cost was not studied further.
- **macOS.** Its default start method is `spawn`, there is no cgroup and no subreaper, and it has its own
  `posix_spawn`. EXE-7 and VER-1 have no tested macOS mechanism yet.
- **cgroup v2 and real delegation.** This machine has cgroup v1 (WSL2). Delegation was imitated with a root
  helper. Untested: systemd `Delegate=yes`, a user's own slice, `memory.events` `oom_kill`, and `cgroup.kill`.
- **Unprivileged containers and CI runners.** The container ran privileged. Unknown: what a stock Docker, Podman
  or GitHub Actions Linux runner allows (cgroup writes, `unshare --user`, `PR_SET_CHILD_SUBREAPER` all work
  unprivileged on a normal kernel, but cgroup delegation may not be available).
- **Reaping.** The container's pid 1 (`sleep`) reaps nothing, so killed reapers stay zombies. A real supervisor
  must `wait` for its reapers; one running as pid 1 of a container must reap like an init.
- **`os.system` and other C-level launches.** `os.system` worked because the child inherits the C environment.
  A C extension that calls `execve` with its own environment would bypass every Python-level wrapper.
- **INS-6 overhead (GOV-2) on Linux** was not measured; only wall times of the audited runs were.
- **Native Linux.** All of this ran in Docker on WSL2's kernel 5.15. A recent native kernel (6.x, cgroup v2) is
  the next machine to try.

## How to run

```sh
docker build -t lysis-linux-spike docker/
docker run -d --name lysis-linux --privileged --user root -v lysis-work:/work \
    -v "$PWD:/src" lysis-linux-spike sleep infinity
docker exec lysis-linux sh -c 'chown runner /work && /usr/local/bin/lysis-cg-delegate'
docker exec -u runner lysis-linux sh /src/docker/setup_projects.sh       # clones + venvs
docker exec -u runner lysis-linux sh /src/docker/setup_conf.sh           # conformance venv + .pth everywhere

# every command runs through docker/run.sh (syncs /src to /work/spike, results to /src/results)
R="docker exec -u runner lysis-linux sh /src/docker/run.sh"
$R python3.14 -B run_linux.py --project werkzeug --phase map,baseline,sample
$R python3.14 -B run_linux.py --project werkzeug --phase audited --variant prop-win --pool 3
$R python3.14 -B run_linux.py --project werkzeug --phase audited --variant prop --pool 3
$R python3.14 -B run_linux.py --project werkzeug --phase oracle,analyze
$R python3.14 -B run_linux.py --project conf --phase orphans             # EXE-7, all five mechanisms
$R python3.14 -B probes/crashes.py                                       # VER-1
$R python3.14 -B probes/forkserver_stop.py
$R python3.14 -B conformance/swap/run_conformance.py                     # INS-6, 3.10-3.15
python report.py
```
