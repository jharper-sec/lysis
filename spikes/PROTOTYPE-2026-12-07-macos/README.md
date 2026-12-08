# PROTOTYPE: lysis macOS spike (7 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/macos-2026-12-07`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/`, plus a
> conformance suite in `conformance/` and probes in `probes/`. It starts from the Linux prototype
> (`spike/linux-2026-12-06`), ported to macOS.
>
> **Assumption.** The user asked for "a throwaway prototype to validate the requirements" on a Mac without naming a
> question. Every spike so far lists macOS as still open, and EXE-8 promises first-class macOS support, so this
> spike asks whether v0.13 holds there.

## The question

v0.13 names a Linux mechanism and a Windows mechanism for most process-level requirements and claims "the same
design on Linux, macOS and Windows" (EXE-1). macOS has none of the Linux pieces: no cgroup, no
`PR_SET_CHILD_SUBREAPER`, no `PR_SET_PDEATHSIG`, no PID namespace. Its default `multiprocessing` start method is
`spawn`, and `subprocess` reaches `posix_spawn` only with `close_fds=False`. Every spike's "still open" list names it.

**Does v0.13 hold on macOS?** Specifically:
- **EXE-7.** What makes a worker's whole process tree end with the worker and with the supervisor, double-forked
  `setsid` daemons included? What caps the tree's memory?
- **EXE-6 / VER-6.** Does the POSIX child-propagation mechanism reach every launch style on macOS, including the
  framework launcher, `posix_spawn` through `subprocess`, and SIP-protected binaries between the test and the
  interpreter?
- **VER-1.** What does the supervisor see for each way to die, and what else happens on the machine?
- **EXE-4.** Does v0.13's bytecode redirect (`sys.pycache_prefix`) keep the tree byte-identical? What does it save
  (PERF-6)?
- **EXE-3.** What does the "macOS SystemConfiguration proxy lookups" detector have to look for?
- **VER-6 (oracle).** Copies used for the oracle must not change test ids. A test id can depend on the tree's path
  in a way that cannot be mapped back: pytest's fallback for long string ids. So either keep a copy's path no longer
  than the original's, or treat a collected-set difference confined to parametrized ids as noise, not as
  *killed (collection)*.
- **PERF-5.** Add macOS's environment stalls: the mDNS reverse lookup behind `socket.getfqdn()` (about 30 s per
  call on a machine whose hostname does not resolve). Also keep the per-worker `TMPDIR` short on macOS, since Unix
  socket paths are capped at 104 bytes.
- **INS-6.** Does code swapping behave identically on macOS arm64, CPython 3.10–3.15?

## Verdict

**v0.13 mostly holds on macOS. But EXE-7 needs a macOS mechanism the doc does not name, and macOS has no memory limit
at all. EXE-4's redirect needs the environment variable as well as the in-process prefix. And macOS adds two
side effects: crash reports, and fork poisoning by proxy lookups.**

1. **EXE-7: the macOS stand-in for a cgroup is the kernel's *responsible process*.** A reaper spawned with
   `responsibility_spawnattrs_setdisclaim` becomes the responsible process of everything below it. Responsibility
   is inherited through fork, exec and `posix_spawn`, and survives `setsid()` and re-parenting to launchd. So
   `responsibility_get_pid_responsible_for_pid(p) == reaper` over the process table is the whole tree.
   - It is the only mechanism that left nothing alive: 0 survivors in all 20 reps, whether the worker or the
     supervisor was SIGKILLed.
   - A process group (`pgroup`) and parent-link tracking polled every 20 ms (`track`) both lost the double-forked
     daemon in every rep. Its middle process exits within milliseconds; only the table scan found the daemon.
   - Caveat: the attribute names only a **live** process. Once the responsible process dies, its survivors become
     their own responsible process. So the reaper, not the worker, must hold it.
   - The supervisor-death signal is kqueue `EVFILT_PROC`/`NOTE_EXIT` on the supervisor. It is a process-level
     event, so it avoids the thread caveat of `PR_SET_PDEATHSIG`.
   - Both calls are undocumented libSystem symbols (they are what Terminal and `launchd` use for TCC attribution),
     so they need a conformance check per macOS release.
2. **EXE-7: macOS has no unprivileged memory limit.**
   - `setrlimit(RLIMIT_AS | RLIMIT_DATA | RLIMIT_RSS)` fails with EINVAL at any value.
   - The jetsam limits (`memorystatus_control`) fail with EPERM.
   - The only cap is polling: the reaper sums `ri_phys_footprint` over the tree every 100 ms, stops the tree, then
     kills it. It overshoots: 4 children × 1 GB against a 3 GB cap reached 4.1 GB before the kill.
   - Like Linux's OOM kill, the worker's return code is −9. The cap is reported out of band.
3. **EXE-4: the in-process prefix alone left bytecode in the tree.** The first conformance baseline under v0.13's
   redirect (`-X pycache_prefix` in the worker, `sys.pycache_prefix` in the hook) wrote
   `childpkg/__pycache__/__init__.cpython-314.pyc` (the `-S` child, which runs no `.pth`) and `…cpython-313.pyc`
   (the other interpreter, which has no hook).
   - The Linux spike never saw this, because its workers ran with `-B` **and** `PYTHONDONTWRITEBYTECODE=1`, and
     those children inherit the variable.
   - Also setting `PYTHONPYCACHEPREFIX` in the worker's environment fixed it: both children's bytecode went to the
     cache, and every later `prop` run left the tree byte-identical.
   - As on Linux, `prop-win` (no POSIX wrappers) dirtied the tree through explicit-environment children.
4. **VER-1: every signal death writes a crash report, and a re-raising reaper writes two.** Each report also pops a desktop dialog.
   - The return codes are clean. A signal arrives as a negative code with Darwin's numbers (SIGBUS is −10, not −7).
     There is no 128 + n ambiguity, because no PID-namespace init sits in between.
   - But ReportCrash writes an `.ips` file to `~/Library/Logs/DiagnosticReports` for each SIGSEGV, SIGBUS, SIGILL,
     SIGFPE or SIGABRT death. A reaper that re-raises the worker's signal adds a second. A mutation run would
     litter the user's crash log with hundreds of reports.
   - Nulling the task's `EXC_CRASH | EXC_CORPSE_NOTIFY` exception ports (`task_set_exception_ports`) before forking
     the worker stops that for the whole tree, exec'd and `posix_spawn`'d children included, and leaves every
     return code unchanged.
   - Runaway recursion: `RecursionError` (rc 1) after **19.6 s** on 3.14 with limit 10⁶; SIGSEGV on 3.10; under the
     0.5 GB footprint cap, a cap kill after 6.1 s.
5. **EXE-6 / VER-6 hold on macOS with the Linux POSIX mechanism unchanged.** On the conformance suite, `prop`
   matched the oracle on 74 of 78 mutants. The other 4 are the two gaps EXE-6 already says to report: a child run
   with `-S`, and another interpreter. Without the POSIX wrappers (`prop-win`) it matched on 52 and missed 26 kills.
   - On macOS builds `subprocess` reaches `os.posix_spawn` only with `close_fds=False`, since they have no
     `POSIX_SPAWN_CLOSEFROM`. The wrapper caught that path, with and without an explicit environment.
   - The framework build's launcher re-execs every venv child (`bin/python3.14` → `Python.app/Contents/MacOS/Python`)
     and keeps the channel.
   - `/usr/bin/arch` (a SIP platform binary) between the test and the interpreter keeps it too.
   - CoreFoundation adds `__CF_USER_TEXT_ENCODING` to every framework-Python child's environment, so "the child
     sees exactly the environment the test passed" holds only up to that key. That is the platform's doing, not
     lysis's.
   - **Real projects.** `prop` agreed with the settled oracle on 93 of 95 werkzeug mutants and all 45 cloudpickle
     mutants, with 0 missed and 0 false kills. Neither werkzeug difference is a kill either way:
     - `3870787dc5`: not activated against the oracle's survived.
     - `80c223561a`: a dev-server mutant near its time budget, killed against timeout. The oracle's own re-runs
       also time out.

     `prop-win` left 40 werkzeug mutants not activated: 12 missed kills, 17 counting timeouts. Werkzeug's dev server
     starts its `python` children with an explicit environment. Cloudpickle's children inherit the environment, so
     `prop-win` reached them as well.
6. **EXE-3: the proxy-lookup hazard is a thread, not a loaded framework.**
   - After `urllib.request.getproxies()` or `proxy_bypass()` (SystemConfiguration through `_scproxy`), a forked child
     that does any proxy lookup or urllib request dies with SIGSEGV, even with
     `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES`.
   - A live Python thread at fork gives SIGABRT (objc `+initialize`) unless that variable is set.
   - Checking loaded images detects nothing: Foundation and SystemConfiguration are loaded in every framework-Python
     process from start-up. What betrays the lookup is the OS thread it leaves behind, which EXE-3's task-list check
     already catches.
   - The hazard matters beyond the optional fork accelerator. A warm worker that ran one HTTP test can crash the
     `fork`-start-method children of a later test, so the outcome depends on test order (VER-7).
7. **INS-6 holds on macOS arm64, CPython 3.10–3.15:** 0 violations, and reach, unreachable and stale counts
   identical to Linux row for row.
8. **PERF-6: a warm lysis bytecode cache cuts fresh-worker start-up to a collected suite from 0.64 s to 0.20 s on
   werkzeug, and from 0.23 s to 0.16 s on cloudpickle.**
   - The first, cold run costs more (1.15 s and 0.76 s), because it writes the cache.
   - Homebrew's 3.14 ships bytecode for only 260 of its 1,849 stdlib modules, so under `-B` every fresh worker
     recompiles most of the stdlib it imports. The cache covers that too.
9. **The macOS machine itself got in the way, four times.** None of these is a v0.13 gap, but lysis meets each one on
   a stock Mac:
   - **Hostname-lookup stall.** Every werkzeug dev-server start took about 35 s, under plain pytest too.
     `http.server`'s `server_bind` calls `socket.getfqdn()`, which waits on an mDNS reverse lookup
     (`mdns_hostbyaddr`). That made werkzeug's `prop` run take 2.3 h, against 64 s for `prop-win`. The harness now classifies this stack as an environment stall (PERF-5).
   - **Socket-path limit.** macOS caps a Unix socket path (`sun_path`) at 104 bytes. With the default 49-character
     `TMPDIR`, werkzeug's unix-socket server test fails under plain pytest too. A per-worker temp directory that
     lengthens `TMPDIR` turns more of these into failures.
   - **Crash dialogs.** Each crash that writes a report also pops up a "Python quit unexpectedly" dialog on the
     user's desktop, some time after the crash. This session left 56 of them: 55 from the probes' deliberate
     crashes outside the reaper, and 1 from a manual run. So suppressing crash
     reports must cover everything lysis starts (baseline, oracle, `none` workers), not only reaper-held workers.
     The harness and probes now suppress them at start-up.
   - **Test ids that depend on the tree's path.** `test_send_file.py::test_path` is parametrized with an absolute
     path. In the oracle's copy, whose path was 106 characters against the clone's 91, pytest replaced the over-long
     string id with `test_path[path1]`. The collected set then differed from the baseline's, and the first oracle
     pass called 94 of 95 mutants "killed (collection)". Mapping copy paths back to the original cannot undo that
     fallback. The copies now live at short paths.

## What the prototype implements

Everything is the Linux prototype's pipeline: code swap, worker-lifetime session fixtures, warm-up, `gc.freeze()`,
VER-3/5/7/8/10 escalation, the plain-source oracle, the PERF-5 resource monitor, and the `.pth` start-up hook with
the `fork_exec`, `posix_spawn(p)` and `execve` wrappers, the at-fork hook and the import-time mutant lookup. What
changed:

- **`lysis_spike/macproc.py`** (new, about 250 lines). The process table without `/proc` or psutil, through libSystem:
  `proc_listallpids`, `proc_pidinfo(PROC_PIDTBSDINFO)` (ppid, pgid, zombie, start time), `sysctl(KERN_PROCARGS2)`
  (argv), `proc_pid_rusage` (`ri_phys_footprint`), `responsibility_get_pid_responsible_for_pid`. It also has a
  `posix_spawn` with `responsibility_spawnattrs_setdisclaim`, `POSIX_SPAWN_CLOEXEC_DEFAULT` and dup2/chdir file
  actions behind a small Popen-like class, and `suppress_crash_reports()`.
- **`lysis_spike/reaper.py`** (rewritten for macOS). The mechanisms compared (`--mech`):

  | mechanism | how | supervisor SIGKILLed | worker SIGKILLed | double-forked `setsid` daemon | tree memory cap |
  |---|---|---|---|---|---|
  | `none` | worker is the supervisor's child | worker watchdog (pipe EOF) | — | — | — |
  | `pgroup` | `start_new_session`; supervisor `killpg`s; the watchdog `killpg`s its own group | watchdog | supervisor | escapes | — |
  | `track` | reaper; descendants polled by parent links every 20 ms; kqueue `NOTE_EXIT` on the supervisor | kqueue | reaper | escapes (re-parented to launchd between polls) | footprint poll |
  | `resp` | reaper spawned *disclaimed*; tree = every process whose responsible pid is the reaper; kqueue on the supervisor | kqueue | reaper | caught | footprint poll |

  Kills are stop-then-kill (SIGSTOP the whole set, then SIGKILL), standing in for the cgroup freezer. By default the
  reaper nulls its crash exception ports before forking the worker (`--crash-reports` keeps ReportCrash on).
- **EXE-4 (v0.13).** Workers run with `-X pycache_prefix=<lysis cache>` and `PYTHONPYCACHEPREFIX=<same>` instead of
  `-B`. The hook sets `sys.pycache_prefix` from the channel. The oracle still runs with `-B`, because it rewrites its
  disposable copy per mutant.
- **Harness (`run_macos.py`).** `run_linux.py` with `/proc` replaced by macproc, `netstat` for loopback `TIME_WAIT`,
  `sysctl net.inet.ip.portrange` for the port range (16,384 ports on macOS against Linux's 28,232), psutil only for
  machine-wide CPU load, and a new `floor` phase (PERF-6).
- **Conformance.** Three macOS launch styles added: `run_spawn_nocf` and `env_explicit_nocf` (`close_fds=False`:
  `subprocess` takes `os.posix_spawn`) and `arch_exec` (`/usr/bin/arch -arm64 python …` with an explicit
  environment). `env_dump` tolerates `__CF_USER_TEXT_ENCODING` as it tolerated `LC_CTYPE`.
- **Probes.**
  - `probes/crashes.py` (VER-1, tree memory): direct, through the reaper with crash reports on, and through the
    reaper by default.
  - `probes/forksafety.py` (EXE-3).
  - `conformance/swap/run_conformance.py` (INS-6), pointed at Homebrew 3.14 and uv's 3.10–3.13 and 3.15.

## Setup

- **Machine.** MacBook with Apple M4 (10 cores, 16 GB), macOS 27.2.1, SIP enabled.
- **Interpreters.** CPython 3.14.5 from Homebrew (a framework build: venv children re-exec through `Python.app`),
  plus uv's python-build-standalone 3.10.22, 3.11.18, 3.12.16, 3.13.18 and 3.15.2 for INS-6, with 3.13 as the
  conformance suite's "other interpreter".
- **Projects and venvs.** Same pins as Linux, pytest 9.2.0 (`setup/setup_projects.sh`); the bootstrap `.pth` is
  installed in each venv.
- **Workers.** No `-B`: bytecode goes to `$LYSIS_WORK/pycache`, with `-p no:cacheprovider`. Every phase checks the
  tree hash before and after (`results/<project>/treehash.log`). Run notes, in order, are in `results/notes.md`.

| key | project | tests | mutants (population) |
|---|---|---|---|
| werkzeug | werkzeug 3.1.9 | 981 | 95 (1,866) |
| cloudpickle | cloudpickle b92b61d | 274 | 45 (66) |
| conf | conformance suite (`conformance/`), one launch style per test | 38 | 78 (78) |

## Method

As in the Linux spike: map, baseline, sample (strata *child-only* 40, *both* 30, *import-child* 15, *parent-only* 10;
the conformance suite in full); audited runs at pool 3 (conformance: pool 2) under `resp`, `prop` then `prop-win`; the
plain-source oracle on every sampled mutant, with every prop/oracle disagreement re-run (oracle twice more, prop fresh,
prop in a clean warm worker). Then:
- **EXE-7** (`orphans`), per mechanism, 5 reps each: SIGKILL the worker while the child-reaching tests have children
  running, then SIGKILL the supervisor. Count survivors by parent links and by a scan of the whole table. A second
  set runs only the `daemon`, `born_server` and `setsid` tests.
- **VER-1** (`probes/crashes.py`) on 3.14 and 3.10.
- **EXE-3** (`probes/forksafety.py`).
- **INS-6** on 3.10–3.15.
- **PERF-6** (`floor`): fresh-worker start-up to a collected suite under `-B`, a cold cache and a warm one.

## Results

Tables are printed by `python report.py` from `results/` (copy in `results/tables.md`).

### INS-6 conformance (code swap vs inline guards), per CPython version, macOS arm64

| CPython | mutants | reach | INS violations | active differs from guard | swap hits 0 | stale live |
|---|---|---|---|---|---|---|
| 3.10.22 | 101 | direct 94, unreachable 2, via-enclosing 5 | 0 | 5 | 9 | 0 |
| 3.11.18 | 101 | direct 94, unreachable 2, via-enclosing 5 | 0 | 5 | 9 | 2 |
| 3.12.16 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.13.18 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.14.5 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.15.2 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |

### Verdicts against the settled oracle, per stratum

| project | stratum | n | oracle (settled) | prop-win: agree | prop-win: missed kills | prop: agree | prop: disagreements |
|---|---|---|---|---|---|---|---|
| werkzeug | child-only | 40 | survived 23, killed 12, timeout 5 | 0 | 12 | 38 | 3870787dc5 not activated/survived; 80c223561a killed/timeout |
| werkzeug | both | 30 | survived 18, killed 12 | 30 | 0 | 30 | 0 |
| werkzeug | import-child | 15 | survived 10, killed 4, unviable 1 | 15 | 0 | 15 | 0 |
| werkzeug | parent-only | 10 | survived 6, killed 4 | 10 | 0 | 10 | 0 |
| werkzeug | **all** | 95 | survived 57, killed 32, timeout 5, unviable 1 | 55 | 12 | 93 | 3870787dc5 not activated/survived; 80c223561a killed/timeout |
| cloudpickle | both | 30 | survived 15, killed 14, timeout 1 | 30 | 0 | 30 | 0 |
| cloudpickle | import-child | 9 | survived 5, killed 3, unviable 1 | 9 | 0 | 9 | 0 |
| cloudpickle | parent-only | 6 | killed 4, survived 2 | 6 | 0 | 6 | 0 |
| cloudpickle | **all** | 45 | survived 22, killed 21, unviable 1, timeout 1 | 45 | 0 | 45 | 0 |
| conf | child-only | 69 | killed 69 | 47 | 22 | 69 | 0 |
| conf | import-child | 3 | killed 3 | 3 | 0 | 3 | 0 |
| conf | parent-only | 2 | killed 2 | 2 | 0 | 2 | 0 |
| conf | uncovered | 4 | killed 4 | 0 | 4 | 0 | d658df98a6 no coverage/killed; 76075a8585 no coverage/killed; a7c6824bda no coverage/killed; 2128ffc3fa no coverage/killed |
| conf | **all** | 78 | killed 78 | 52 | 26 | 74 | d658df98a6 no coverage/killed; 76075a8585 no coverage/killed; a7c6824bda no coverage/killed; 2128ffc3fa no coverage/killed |

Total: 218 mutants; prop-win agrees on 152 (38 missed kills); prop agrees on 212.

### Disagreement re-runs

- werkzeug 3870787dc5 (child-only, werkzeug.serving:746 none-check->truthiness): oracle survived, re-runs survived/survived; prop not activated, prop fresh not activated, prop clean warm not activated
- werkzeug 80c223561a (child-only, werkzeug.serving:806 compare-boundary): oracle timeout, re-runs timeout/timeout; prop killed, prop fresh timeout, prop clean warm timeout
- werkzeug c4b6eaa836 (child-only, werkzeug.serving:930 boolean): oracle killed, re-runs timeout/timeout; prop timeout, prop fresh timeout, prop clean warm timeout
- conf 2128ffc3fa (uncovered, childpkg:117 arithmetic): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage
- conf 76075a8585 (uncovered, childpkg:57 arithmetic): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage
- conf a7c6824bda (uncovered, childpkg:117 number): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage
- conf d658df98a6 (uncovered, childpkg:57 number): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage

### Conformance, per launch style (2 mutants each)

| case | prop-win | prop | oracle | prop path | prop: children / hit / born alive, how started |
|---|---|---|---|---|---|
| (module level) | killed | killed | killed | fresh-routed:import-time |  |
| import_child | killed | killed | killed | warm | 1/1/0 fork_exec |
| inproc | killed | killed | killed | warm | 0/0/0 |
| run_script | killed | killed | killed | warm | 1/1/0 fork_exec |
| run_spawn | killed | killed | killed | warm | 1/1/0 fork_exec |
| run_c | killed | killed | killed | warm | 1/1/0 fork_exec |
| run_m | killed | killed | killed | warm | 1/1/0 fork_exec |
| env_explicit | not activated | killed | killed | warm | 1/1/0 fork_exec |
| env_explicit_spawn | not activated | killed | killed | warm | 1/1/0 fork_exec |
| environ_clear | killed | killed | killed | warm | 1/1/0 fork_exec |
| isolated | killed | killed | killed | warm | 1/1/0 fork_exec |
| ignore_env | killed | killed | killed | warm | 1/1/0 fork_exec |
| no_site | no coverage | no coverage | killed | none:None |  |
| os_system | killed | killed | killed | warm | 1/1/0 |
| os_execve | not activated | killed | killed | warm | 1/1/0 execve,fork_exec |
| posix_spawn_environ | not activated | killed | killed | warm | 1/1/0 posix_spawn |
| mp_fork_process | no coverage | killed | killed | warm | 1/2/0 |
| mp_fork_pool | no coverage | killed | killed | warm | 1/2/0 |
| mp_forkserver_process | killed | killed | killed | warm | 1/2/0 |
| mp_forkserver_pool | killed | killed | killed | warm | 1/2/0 |
| mp_spawn_process | killed | killed | killed | warm | 1/1/0 fork_exec |
| mp_spawn_pool | killed | killed | killed | warm | 1/1/0 fork_exec |
| os_fork | no coverage | killed | killed | warm | 1/2/0 |
| grandchild | killed | killed | killed | warm | 2/1/0 fork_exec |
| killed | killed | killed | killed | warm | 1/1/0 fork_exec |
| long_lived | killed | killed | killed | warm->fresh:not-activated | 0/0/0 |
| fs_long_lived | killed | killed | killed | warm->fresh:not-activated | 0/0/0 |
| other_python | no coverage | no coverage | killed | none:None |  |
| stderr_empty | killed | killed | killed | warm | 1/1/0 fork_exec |
| env_dump | not activated | killed | killed | warm | 1/1/0 fork_exec |
| shell_cmd | killed | killed | killed | warm | 1/1/0 fork_exec |
| shell_env | not activated | killed | killed | warm | 1/1/0 fork_exec |
| async_exec | killed | killed | killed | warm | 1/1/0 fork_exec |
| born_server | killed | killed | killed | warm->fresh:confirm-failed | 1/1/1 fork_exec |
| setsid_child | killed | killed | killed | warm | 1/1/0 fork_exec |
| daemon | killed | killed | killed | warm | 3/2/0 fork_exec |
| run_spawn_nocf | killed | killed | killed | warm | 1/1/0 posix_spawn |
| env_explicit_nocf | not activated | killed | killed | warm | 1/1/0 posix_spawn |
| arch_exec | not activated | killed | killed | warm | 1/1/0 fork_exec |

### Children in the coverage run

| project | tests | tests with child reach | processes started | of them forks (no exec) | Python execs | grandchildren | not bootstrapped | points reached only in children | in both | at import, in children | parent only |
|---|---|---|---|---|---|---|---|---|---|---|---|
| werkzeug | 981 | 24 | 33 | 0 | 33 | 0 | 1 | 127 | 272 | 161 | 1004 |
| cloudpickle | 274 | 62 | 131 | 0 | 131 | 0 | 0 | 0 | 48 | 9 | 6 |
| conf | 38 | 35 | 40 | 8 | 30 | 0 | 2 | 69 | 0 | 3 | 2 |

### Audited runs

| project | variant | mutants | wall s | cost/mutant median (warm) s | workers started | runs with a child activation | born-alive recycles | escalated | descendants killed at worker end |
|---|---|---|---|---|---|---|---|---|---|
| werkzeug | prop-win | 95 | 64 | 0.14 | 66 | 0 | 7 | 40 | 8 in 8 workers |
| werkzeug | prop | 95 | 8201 | 0.49 | 45 | 54 | 2 | 8 | 13 in 9 workers |
| cloudpickle | prop-win | 45 | 525 | 0.13 | 32 | 17 | 15 | 1 | 22 in 22 workers |
| cloudpickle | prop | 45 | 525 | 0.13 | 18 | 18 | 1 | 1 | 10 in 10 workers |
| conf | prop-win | 78 | 62 | 0.06 | 40 | 39 | 2 | 26 | 41 in 18 workers |
| conf | prop | 78 | 62 | 0.07 | 18 | 65 | 2 | 6 | 29 in 12 workers |

### Project tree (EXE-4)

- werkzeug: 6 runs logged; changed the tree: map,baseline,sample prop at 18:04:33 (my own manual run of `tests/live_apps/run.py` against the clone during that phase, not lysis: `results/notes.md` §10)
- cloudpickle: 6 runs logged; changed the tree: none
- conf: 7 runs logged; changed the tree: map,baseline,sample prop at 16:18:28; audited prop-win at 16:23:08 (the first is the EXE-4 finding above, before `PYTHONPYCACHEPREFIX` was added; the second is expected without the POSIX wrappers)

### EXE-7: processes alive after the worker or the supervisor is SIGKILLed (5 reps each)

Survivors: descendants found by following parent links / processes of the project's interpreter found by scanning the whole process table (a double-forked daemon is only found by the scan).

| project | tests | mechanism | kill worker: survivors (links / scan) | kill supervisor: survivors (links / scan) | worker outlived supervisor | example survivor |
|---|---|---|---|---|---|---|
| conf | all child tests | none | 3 3 3 3 3 / 3 3 3 3 3 | 3 3 3 3 3 / 3 3 3 3 3 | 0/5 | `c from multiprocessing.resource_tracker import main;main(19)` |
| conf | all child tests | pgroup | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `/tmp439c5g77/pytest-of-harper/pytest-0/test_daemon0/r.txt 20` |
| conf | all child tests | track | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `/tmpvd23fv8v/pytest-of-harper/pytest-0/test_daemon0/r.txt 20` |
| conf | all child tests | resp | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | daemon,born_server,setsid | none | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `/tmp_gbyl5cd/pytest-of-harper/pytest-0/test_daemon0/r.txt 20` |
| conf | daemon,born_server,setsid | pgroup | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `/tmpbupt2wh_/pytest-of-harper/pytest-0/test_daemon0/r.txt 20` |
| conf | daemon,born_server,setsid | track | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `/tmp8_9fluan/pytest-of-harper/pytest-0/test_daemon0/r.txt 20` |
| conf | daemon,born_server,setsid | resp | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |

### VER-1: what the supervisor sees, per way to die

Python 3.14.5, macOS 27.2.1. returncode as `subprocess` reports it; (+n) = crash reports (.ips) ReportCrash wrote; time to death in seconds.

| way to die | direct | reaper (crash reports on) | reaper (default: exception ports nulled) | other versions (direct) |
|---|---|---|---|---|
| exit 0 | 0 (+0) 0.01 s | 0 (+0) 0.08 s | 0 (+0) 0.09 s |  |
| sys.exit(3) | 3 (+0) 0.03 s | 3 (+0) 0.09 s | 3 (+0) 0.08 s |  |
| os._exit(139) | 139 (+0) 0.03 s | 139 (+0) 0.08 s | 139 (+0) 0.06 s |  |
| uncaught exception | 1 (+0) 0.05 s | 1 (+0) 0.08 s | 1 (+0) 0.08 s |  |
| null deref (ctypes) | -11 (+1) 0.04 s | -11 (+2) 0.09 s | -11 (+0) 0.08 s |  |
| os.abort() | -6 (+1) 0.03 s | -6 (+2) 0.08 s | -6 (+0) 0.08 s |  |
| raise SIGSEGV | -11 (+1) 0.03 s | -11 (+2) 0.08 s | -11 (+0) 0.08 s |  |
| faulthandler._sigfpe | -8 (+1) 0.03 s | -8 (+2) 0.06 s | -8 (+0) 0.09 s |  |
| raise SIGBUS | -10 (+1) 0.03 s | -10 (+0) 0.08 s | -10 (+0) 0.08 s |  |
| SIGILL (raise) | -4 (+0) 0.03 s | -4 (+0) 0.06 s | -4 (+0) 0.08 s |  |
| Python recursion (limit 10**6) | 1 (+0) 19.61 s | -9 (+0) 6.14 s cap | -9 (+0) 6.14 s cap | 3.10.22: -11 (0.03 s) |
| C stack overflow | 1 (+0) 0.2 s | 1 (+0) 0.35 s | 1 (+0) 0.34 s | 3.10.22: -11 (0.07 s) |
| SIGKILL self | -9 (+0) 0.03 s | -9 (+0) 0.09 s | -9 (+0) 0.08 s |  |
| SIGTERM self | -15 (+0) 0.03 s | -15 (+0) 0.08 s | -15 (+0) 0.09 s |  |
| setrlimit(RLIMIT_AS 1 GB) | 1 (+0) 0.05 s | 1 (+0) 0.11 s | 1 (+0) 0.1 s |  |
| memory cap (reaper 0.5 GB) | — | -9 (+0) 0.17 s cap | -9 (+0) 0.16 s cap |  |

4 children x 1 GB, cap 3 GB:

- no cap (rlimits refused): worker rc 0, children [('ok', 0), ('ok', 0), ('ok', 0), ('ok', 0)], peak tree footprint None MB, cap fired None, killed None
- reaper footprint poll, 3 GB: worker rc -9, children (killed), peak tree footprint 4111 MB, cap fired {'footprint_mb': 4111, 'procs': 5}, killed 4

### EXE-3: what a forked child sees on macOS

| in the parent before fork | child does | child ends (default) | child ends (OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES) |
|---|---|---|---|
| nothing | exit | exit code 0 | exit code 0 |
| nothing | urllib getproxies | exit code 0 | exit code 0 |
| nothing | http request to a closed local port | exit code 0 | exit code 0 |
| urllib getproxies (SystemConfiguration via _scproxy) | exit | exit code 0 | exit code 0 |
| urllib getproxies (SystemConfiguration via _scproxy) | urllib getproxies | signal SIGSEGV | signal SIGSEGV |
| urllib getproxies (SystemConfiguration via _scproxy) | http request to a closed local port | signal SIGSEGV | signal SIGSEGV |
| requests-style proxy_bypass | exit | exit code 0 | exit code 0 |
| requests-style proxy_bypass | urllib getproxies | signal SIGSEGV | signal SIGSEGV |
| requests-style proxy_bypass | http request to a closed local port | signal SIGSEGV | signal SIGSEGV |
| ctypes Foundation + NSString | exit | exit code 0 | exit code 0 |
| ctypes Foundation + NSString | urllib getproxies | exit code 0 | exit code 0 |
| ctypes Foundation + NSString | http request to a closed local port | exit code 0 | exit code 0 |
| a live thread | exit | exit code 0 | exit code 0 |
| a live thread | urllib getproxies | signal SIGABRT | exit code 0 |
| a live thread | http request to a closed local port | signal SIGABRT | exit code 0 |

### PERF-6 / EXE-4: fresh-worker start-up to a collected suite (median of 5, quiet machine)

| project | stdlib / site-packages with bytecode | -B (s, CPU s) | cold lysis cache | warm lysis cache | cache files |
|---|---|---|---|---|---|
| werkzeug | 260/1849, 997/997 | 0.64 (0.62) | 1.15 (1.13) | 0.20 (0.18) | 423 |
| cloudpickle | 260/1849, 1279/1279 | 0.23 (0.21) | 0.76 (0.74) | 0.16 (0.14) | 393 |

## Proposed requirement changes

Proposals only; the requirements doc is not changed by this spike.

- **EXE-7.** Name the macOS mechanism. A reaper started with `responsibility_spawnattrs_setdisclaim`, so that it is
  the *responsible process* of the worker's whole tree, kills every live process whose responsible pid is its own
  when the worker ends or the supervisor dies. It learns of the supervisor's death through kqueue
  `EVFILT_PROC`/`NOTE_EXIT`.
  - A process group, or descendants tracked by parent links, is not enough: a double-forked `setsid` daemon escaped
    both in every rep.
  - The attribute names only a live process, so the reaper, not the worker, holds it.
  - Both calls are private libSystem API: GOV-1 checks them on every supported macOS release, and the fallback when
    they are missing is the `track` mode, reported as degraded (EXE-8).
- **EXE-7 / EXE-8, memory.** Say that macOS has no unprivileged memory limit (`setrlimit` refuses `RLIMIT_AS`,
  `RLIMIT_DATA` and `RLIMIT_RSS`; jetsam limits need privileges). The tree cap there is a footprint poll (sum of
  `ri_phys_footprint` over the tree) that stops, then kills, the tree. It is a documented degraded mode: it can
  overshoot by what the tree allocates between polls (1.1 GB over a 3 GB cap here). Its kill is reported as
  *crashed (memory limit)* out of band, since the return code is −9.
- **EXE-4.** Set the redirect three ways: in process (`sys.pycache_prefix`), in the worker's environment
  (`PYTHONPYCACHEPREFIX`, which reaches children the hook cannot: `-S`, other interpreters) and in the hook (children
  that pass `-E`, `-I` or their own environment). The in-process prefix and the hook alone left bytecode in the tree.
  A child that combines `-S` with `-E`/`-I`, or another interpreter run with its own environment, still can: GOV-1's
  tree check covers it.
- **VER-1 / VER-9.** Add the macOS map: a negative return code is the signal, with Darwin's numbers (SIGBUS 10,
  SIGSYS 12). And add a requirement: **a run does not write to the user's system crash log.** lysis nulls the
  `EXC_CRASH`/`EXC_CORPSE_NOTIFY` exception ports of every process tree it starts, baseline and oracle included,
  so expected crashes produce no ReportCrash reports and no "quit unexpectedly" dialogs.
  A wrapper that must re-raise a signal does so with those ports nulled too.
- **EXE-3 / VER-7.** Replace "macOS SystemConfiguration proxy lookups" with what was observed:
  - After any proxy lookup (`urllib.request.getproxies`, `proxy_bypass`; requests and httpx call them), a forked
    child that does another lookup or any urllib request dies with SIGSEGV, even with
    `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES`.
  - Loaded frameworks are no evidence: every framework-Python process loads them. The thread the lookup leaves
    behind is, so EXE-3's thread check is the detector.
  - The hazard also hits the warm path: a `fork` start-method test that runs after an HTTP test in the same worker
    crashes its child, so its outcome depends on order. VER-7's order-safety check and VER-1's crash
    classification must expect it.
- **EXE-6.** Add the macOS notes:
  - `subprocess` reaches `os.posix_spawn` only with `close_fds=False` (no `POSIX_SPAWN_CLOSEFROM`).
  - Framework builds re-exec every venv child through `Python.app`, with the channel intact.
  - SIP-protected binaries (`/usr/bin/arch`, `/bin/sh`) pass it through, since SIP strips only `DYLD_*`.
  - CoreFoundation adds `__CF_USER_TEXT_ENCODING` to a child's environment. VER-6's "the child sees exactly the
    environment the test passed" should read "nothing lysis adds is visible".
- **INS-6.** Holds as written on macOS arm64; no change.
- **PERF-5.** macOS's dynamic port range is 16,384 ports (49152–65535), 58 % of Linux's, so the 85 % threshold is
  reached sooner. No port exhaustion was seen on these suites.

## Still unanswered

- **Intel Macs and older macOS.** This ran on Apple Silicon and macOS 27.2.1 only. The responsibility API and
  `task_set_exception_ports` behaviour, and `THREAD_STATE_NONE`'s value (5 on arm64, 13 on x86_64), need checking on
  x86_64 and on the oldest supported release.
- **python.org and conda interpreters.** Only Homebrew's framework build and python-build-standalone were run;
  python.org's installer is also a framework build, and conda's is not.
- **The reaper SIGKILLed on its own.** If the reaper (not the supervisor) is killed, the tree loses its responsible
  process, and attribution ends with it. The worker's watchdog ends the worker, but its descendants survive. A
  supervisor that survives can sweep them, provided it records the tree as it goes.
- **Footprint-poll overshoot under fast allocation,** and whether a tighter poll interval is worth its CPU.
- **macOS CI runners** (GitHub Actions `macos-*`): whether disclaim and the exception-port call work under their
  sandboxing and SIP settings.
- **The optional fork accelerator on macOS** (EXE-2): not built. The proxy-lookup result says its zygote must never
  have done network set-up.
- **pebble** (process pools on all three start methods) was not run on macOS.

## How to run

```sh
export LYSIS_WORK=/path/to/scratch/work
sh setup/setup_projects.sh                                     # clones, venvs, uv interpreters
for v in conf werkzeug cloudpickle; do $LYSIS_WORK/venv-$v/bin/python site/install_boot.py $LYSIS_WORK/venv-$v/bin/python; done
PY="$LYSIS_WORK/venv-tools/bin/python -B"
$PY run_macos.py --project conf --phase map,baseline,sample
$PY run_macos.py --project conf --phase audited --variant prop --pool 2
$PY run_macos.py --project conf --phase audited --variant prop-win --pool 2
$PY run_macos.py --project conf --phase oracle,analyze
$PY run_macos.py --project conf --phase orphans                # EXE-7, all four mechanisms
LYSIS_ORPHAN_TESTS=daemon,born_server,setsid $PY run_macos.py --project conf --phase orphans
sh setup/run_project.sh werkzeug 3; sh setup/run_project.sh cloudpickle 3
$PY probes/crashes.py; $PY probes/crashes.py --python $LYSIS_WORK/uvpy/cpython-3.10-macos-aarch64-none/bin/python3.10 --no-tree
$PY probes/forksafety.py
python3 conformance/swap/run_conformance.py                    # INS-6, 3.10-3.15
python3 report.py > results/tables.md
```
