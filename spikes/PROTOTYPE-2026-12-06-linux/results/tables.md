
## INS-6 conformance (code swap vs inline guards), per CPython version, Linux

| CPython | mutants | reach | INS violations | active differs from guard | swap hits 0 | stale live |
|---|---|---|---|---|---|---|
| 3.10.22 | 101 | direct 94, unreachable 2, via-enclosing 5 | 0 | 5 | 9 | 0 |
| 3.11.18 | 101 | direct 94, unreachable 2, via-enclosing 5 | 0 | 5 | 9 | 2 |
| 3.12.16 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.13.18 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.14.10 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |
| 3.15.2 | 101 | direct 97, unreachable 2, via-enclosing 2 | 0 | 5 | 9 | 2 |

## Verdicts against the settled oracle, per stratum

| project | stratum | n | oracle (settled) | prop-win: agree | prop-win: missed kills | prop: agree | prop: disagreements |
|---|---|---|---|---|---|---|---|
| werkzeug | child-only | 40 | survived 23, killed 10, timeout 7 | 0 | 10 | 40 | 0 |
| werkzeug | both | 30 | survived 19, killed 11 | 29 | 1 | 30 | 0 |
| werkzeug | import-child | 15 | survived 11, killed 3, unviable 1 | 15 | 0 | 15 | 0 |
| werkzeug | parent-only | 10 | survived 6, killed 4 | 10 | 0 | 10 | 0 |
| werkzeug | **all** | 95 | survived 59, killed 28, timeout 7, unviable 1 | 54 | 11 | 95 | 0 |
| cloudpickle | both | 30 | survived 15, killed 14, timeout 1 | 30 | 0 | 30 | 0 |
| cloudpickle | import-child | 9 | survived 5, killed 3, unviable 1 | 9 | 0 | 9 | 0 |
| cloudpickle | parent-only | 6 | killed 4, survived 2 | 6 | 0 | 6 | 0 |
| cloudpickle | **all** | 45 | survived 22, killed 21, unviable 1, timeout 1 | 45 | 0 | 45 | 0 |
| pebble | child-only | 10 | survived 5, timeout 4, killed 1 | 9 | 0 | 9 | 09105c43a5 killed/timeout |
| pebble | both | 30 | killed 14, survived 11, timeout 4, crashed 1 | 26 | 1 | 27 | df2de3ff83 killed/timeout; d4e908c623 timeout/killed; 050b373aa2 killed/timeout |
| pebble | import-child | 15 | survived 7, killed 5, timeout 3 | 14 | 0 | 14 | 2dcbc9b4c6 killed/timeout |
| pebble | parent-only | 10 | killed 7, timeout 2, survived 1 | 10 | 0 | 10 | 0 |
| pebble | **all** | 65 | killed 27, survived 24, timeout 13, crashed 1 | 59 | 1 | 60 | df2de3ff83 killed/timeout; d4e908c623 timeout/killed; 2dcbc9b4c6 killed/timeout; 050b373aa2 killed/timeout; 09105c43a5 killed/timeout |
| conf | child-only | 63 | killed 63 | 45 | 18 | 63 | 0 |
| conf | import-child | 3 | killed 3 | 3 | 0 | 3 | 0 |
| conf | parent-only | 2 | killed 2 | 2 | 0 | 2 | 0 |
| conf | uncovered | 4 | killed 4 | 0 | 4 | 0 | d658df98a6 no coverage/killed; 76075a8585 no coverage/killed; a7c6824bda no coverage/killed; 2128ffc3fa no coverage/killed |
| conf | **all** | 72 | killed 72 | 50 | 22 | 68 | d658df98a6 no coverage/killed; 76075a8585 no coverage/killed; a7c6824bda no coverage/killed; 2128ffc3fa no coverage/killed |

Total: 277 mutants; prop-win agrees on 208 (34 missed kills); prop agrees on 268.

## Disagreement re-runs

- pebble 050b373aa2 (both, pebble.pool.process:365 compare-boundary): oracle timeout, re-runs timeout/timeout; prop killed, prop fresh killed, prop clean warm killed
- pebble 09105c43a5 (child-only, pebble.pool.process:541 compare-negate): oracle timeout, re-runs timeout/timeout; prop killed, prop fresh killed, prop clean warm killed
- pebble 2dcbc9b4c6 (import-child, pebble.pool.base_pool:305 number): oracle timeout, re-runs timeout/timeout; prop killed, prop fresh killed, prop clean warm timeout
- pebble 605b434107 (both, pebble.pool.process:473 arithmetic): oracle killed, re-runs crashed/crashed; prop crashed, prop fresh killed, prop clean warm suspect
- pebble d4e908c623 (both, pebble.pool.base_pool:81 compare-boundary): oracle killed, re-runs killed/killed; prop timeout, prop fresh timeout, prop clean warm timeout
- pebble df2de3ff83 (both, pebble.common.types:86 compare-boundary): oracle timeout, re-runs timeout/timeout; prop killed, prop fresh killed, prop clean warm killed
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
| run_spawn | killed | killed | killed | warm | 1/1/0 posix_spawn |
| run_c | killed | killed | killed | warm | 1/1/0 fork_exec |
| run_m | killed | killed | killed | warm | 1/1/0 fork_exec |
| env_explicit | not activated | killed | killed | warm | 1/1/0 fork_exec |
| env_explicit_spawn | not activated | killed | killed | warm | 1/1/0 posix_spawn |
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
| grandchild | killed | killed | killed | warm | 2/1/0 fork_exec,posix_spawn |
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

## Children in the coverage run

| project | tests | tests with child reach | processes started | of them forks (no exec) | Python execs | grandchildren | not bootstrapped | points reached only in children | in both | at import, in children | parent only |
|---|---|---|---|---|---|---|---|---|---|---|---|
| werkzeug | 981 | 25 | 33 | 0 | 33 | 0 | 1 | 126 | 271 | 161 | 1004 |
| cloudpickle | 274 | 62 | 146 | 36 | 110 | 14 | 0 | 0 | 48 | 9 | 6 |
| pebble | 424 | 277 | 650 | 437 | 214 | 3 | 2 | 10 | 37 | 16 | 64 |
| conf | 35 | 32 | 37 | 8 | 28 | 0 | 2 | 63 | 0 | 3 | 2 |

## Audited runs

| project | variant | mutants | wall s | cost/mutant median (warm) s | workers started | runs with a child activation | born-alive recycles | escalated | descendants killed at worker end |
|---|---|---|---|---|---|---|---|---|---|
| werkzeug | prop-win | 95 | 218 | 0.30 | 75 | 0 | 17 | 40 | 23 in 17 workers |
| werkzeug | prop | 95 | 1063 | 0.46 | 40 | 53 | 1 | 7 | 26 in 24 workers |
| cloudpickle | prop-win | 45 | 904 | 0.28 | 32 | 17 | 15 | 1 | 44 in 22 workers |
| cloudpickle | prop | 45 | 904 | 0.23 | 18 | 18 | 1 | 1 | 20 in 10 workers |
| pebble | prop-win | 65 | 9482 | 3.76 | 85 | 19 | 31 | 13 | 260 in 68 workers |
| pebble | prop | 65 | 9472 | 2.62 | 69 | 19 | 17 | 12 | 220 in 49 workers |
| conf | prop-win | 72 | 63 | 0.08 | 36 | 37 | 2 | 22 | 41 in 18 workers |
| conf | prop | 72 | 64 | 0.09 | 18 | 59 | 2 | 6 | 29 in 12 workers |

## Project tree (EXE-4)

- werkzeug: 5 runs logged; changed the tree: none
- cloudpickle: 4 runs logged; changed the tree: none
- pebble: 4 runs logged; changed the tree: none
- conf: 11 runs logged; changed the tree: audited prop-win at 20:56:57; audited prop-win at 21:03:08

## EXE-7: processes alive after the worker or the supervisor is SIGKILLed (5 reps each)

Survivors: descendants found by following parent links / processes of the project's interpreter found by scanning the whole process table (a double-forked daemon is only found by the scan).

| project | tests | mechanism | kill worker: survivors (links / scan) | kill supervisor: survivors (links / scan) | worker outlived supervisor | example survivor |
|---|---|---|---|---|---|---|
| werkzeug | all child tests | none | 0 1 2 2 0 / 1 1 2 2 1 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `st-of-runner/pytest-0/test_server_unix_socket_0/test.sock"} ` |
| werkzeug | all child tests | pgroup | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| werkzeug | all child tests | subreaper | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| werkzeug | all child tests | cgroup | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| werkzeug | all child tests | pidns | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | all child tests | none | 3 3 3 3 3 / 4 4 4 4 4 | 3 3 3 3 3 / 4 4 4 4 4 | 0/5 | `-lifetime worker --mode swap --children --child-level posix ` |
| conf | all child tests | pgroup | 0 0 0 0 0 / 0 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `tmpm0sq7h8k/pytest-of-runner/pytest-0/test_daemon0/r.txt 20 ` |
| conf | all child tests | subreaper | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | all child tests | cgroup | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | all child tests | pidns | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | daemon,born_server | none | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `tmpehloql5b/pytest-of-runner/pytest-0/test_daemon0/r.txt 20 ` |
| conf | daemon,born_server | pgroup | 0 0 0 0 0 / 1 1 1 1 1 | 0 0 0 0 0 / 1 1 1 1 1 | 0/5 | `tmp0_4kkj00/pytest-of-runner/pytest-0/test_daemon0/r.txt 20 ` |
| conf | daemon,born_server | subreaper | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | daemon,born_server | cgroup | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |
| conf | daemon,born_server | pidns | 0 0 0 0 0 / 0 0 0 0 0 | 0 0 0 0 0 / 0 0 0 0 0 | 0/5 | `` |

## VER-1: what the supervisor sees, per way to die

Python 3.14.10, kernel 5.15.167.4-microsoft-standard-WSL2. returncode as `subprocess` reports it.

| way to die | direct | reaper + cgroup | pid namespace (reaper as pid 1) | other versions (direct) |
|---|---|---|---|---|
| exit 0 | 0 | 0 | 0 |  |
| sys.exit(3) | 3 | 3 | 3 |  |
| os._exit(139) | 139 | 139 | 139 |  |
| uncaught exception | 1 | 1 | 1 |  |
| null deref (ctypes) | -11 | -11 | 139 |  |
| os.abort() | -6 | -6 | 134 |  |
| raise SIGSEGV | -11 | -11 | 139 |  |
| faulthandler._sigfpe | -8 | -8 | 136 |  |
| raise SIGBUS | -7 | -7 | 135 |  |
| Python recursion (limit 10**6) | 1 | -9 | 1 | 3.10.22: -11 |
| C stack overflow | 1 | 1 | 1 | 3.10.22: -11 |
| SIGKILL self | -9 | -9 | 137 |  |
| SIGTERM self | -15 | -15 | 143 |  |
| MemoryError (RLIMIT_AS 1 GB) | 1 | 1 | 1 |  |
| OOM kill (cgroup 512 MB) | — | -9 | — |  |

4 children x 1.5 GB under a 4 GB cap:

- RLIMIT_AS 4 GB per process: worker rc 0, children [('ok', 0), ('ok', 0), ('ok', 0), ('ok', 0)], peak tree None MB, OOM kills None
- cgroup memory 4 GB (tree): worker rc 0, children [('-', -9), ('ok', 0), ('ok', 0), ('-', -9)], peak tree 4096 MB, OOM kills 2
