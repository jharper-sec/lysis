
## INS-6 conformance (code swap vs inline guards), per CPython version, macOS arm64

| CPython | mutants | reach | INS violations | active differs from guard | swap hits 0 | stale live |
|---|---|---|---|---|---|---|
| 3.10.22 | 101 | direct 94, unreachable 2, via-enclosing 5 | 0 | 5 | 9 | 0 |
| 3.11.18 | 101 | direct 94, unreachable 2, via-enclosing 5 | 0 | 5 | 9 | 2 |
| 3.12.16 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.13.18 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.14.5 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.15.2 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |

## Verdicts against the settled oracle, per stratum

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

## Disagreement re-runs

- werkzeug 3870787dc5 (child-only, werkzeug.serving:746 none-check->truthiness): oracle survived, re-runs survived/survived; prop not activated, prop fresh not activated, prop clean warm not activated
- werkzeug 80c223561a (child-only, werkzeug.serving:806 compare-boundary): oracle timeout, re-runs timeout/timeout; prop killed, prop fresh timeout, prop clean warm timeout
- werkzeug c4b6eaa836 (child-only, werkzeug.serving:930 boolean): oracle killed, re-runs timeout/timeout; prop timeout, prop fresh timeout, prop clean warm timeout
- conf 2128ffc3fa (uncovered, childpkg:117 arithmetic): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage
- conf 76075a8585 (uncovered, childpkg:57 arithmetic): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage
- conf a7c6824bda (uncovered, childpkg:117 number): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage
- conf d658df98a6 (uncovered, childpkg:57 number): oracle killed, re-runs killed/killed; prop no coverage, prop fresh not activated, prop clean warm no coverage

## Conformance, per launch style (2 mutants each)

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

## Children in the coverage run

| project | tests | tests with child reach | processes started | of them forks (no exec) | Python execs | grandchildren | not bootstrapped | points reached only in children | in both | at import, in children | parent only |
|---|---|---|---|---|---|---|---|---|---|---|---|
| werkzeug | 981 | 24 | 33 | 0 | 33 | 0 | 1 | 127 | 272 | 161 | 1004 |
| cloudpickle | 274 | 62 | 131 | 0 | 131 | 0 | 0 | 0 | 48 | 9 | 6 |
| conf | 38 | 35 | 40 | 8 | 30 | 0 | 2 | 69 | 0 | 3 | 2 |

## Audited runs

| project | variant | mutants | wall s | cost/mutant median (warm) s | workers started | runs with a child activation | born-alive recycles | escalated | descendants killed at worker end |
|---|---|---|---|---|---|---|---|---|---|
| werkzeug | prop-win | 95 | 64 | 0.14 | 66 | 0 | 7 | 40 | 8 in 8 workers |
| werkzeug | prop | 95 | 8201 | 0.49 | 45 | 54 | 2 | 8 | 13 in 9 workers |
| cloudpickle | prop-win | 45 | 525 | 0.13 | 32 | 17 | 15 | 1 | 22 in 22 workers |
| cloudpickle | prop | 45 | 525 | 0.13 | 18 | 18 | 1 | 1 | 10 in 10 workers |
| conf | prop-win | 78 | 62 | 0.06 | 40 | 39 | 2 | 26 | 41 in 18 workers |
| conf | prop | 78 | 62 | 0.07 | 18 | 65 | 2 | 6 | 29 in 12 workers |

## Project tree (EXE-4)

- werkzeug: 6 runs logged; changed the tree: map,baseline,sample prop at 18:04:33
- cloudpickle: 6 runs logged; changed the tree: none
- conf: 7 runs logged; changed the tree: map,baseline,sample prop at 16:18:28; audited prop-win at 16:23:08

## EXE-7: processes alive after the worker or the supervisor is SIGKILLed (5 reps each)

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

## VER-1: what the supervisor sees, per way to die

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

## EXE-3: what a forked child sees on macOS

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

## PERF-6 / EXE-4: fresh-worker start-up to a collected suite (median of 5, quiet machine)

| project | stdlib / site-packages with bytecode | -B (s, CPU s) | cold lysis cache | warm lysis cache | cache files |
|---|---|---|---|---|---|
| werkzeug | 260/1849, 997/997 | 0.64 (0.62) | 1.15 (1.13) | 0.20 (0.18) | 423 |
| cloudpickle | 260/1849, 1279/1279 | 0.23 (0.21) | 0.76 (0.74) | 0.16 (0.14) | 393 |
