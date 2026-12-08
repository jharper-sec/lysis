# Run notes (macOS spike, chronological)

1. conf map,baseline,sample with bytecode = `-X pycache_prefix` only (worker in-process, child hook in-process):
   tree CHANGED a716bca626b3cfd7 -> 551d7e3ffa47318a: `childpkg/__pycache__/__init__.cpython-314.pyc` (the `-S`
   child: no .pth, so no hook) and `__init__.cpython-313.pyc` (the other interpreter: no hook installed). The Linux
   spike never saw this because its workers ran with -B *and* PYTHONDONTWRITEBYTECODE=1, which those children
   inherit. v0.13's redirect needs the environment variable too (PYTHONPYCACHEPREFIX, honoured by -S children and
   other interpreters unless -E/-I), in addition to the in-process prefix and the hook.
2. conf baseline re-run with PYTHONPYCACHEPREFIX added: tree UNCHANGED; the -S child's and the 3.13 interpreter's
   bytecode went to the cache instead.
3. conf audited prop (resp): tree UNCHANGED. conf audited prop-win: tree CHANGED (a716bca626b3cfd7 ->
   0f21db2c0f73791f), `childpkg/__pycache__/__init__.cpython-314.pyc`, as on Linux: children started with an explicit
   environment never bootstrap under the Windows mechanism, so neither the hook nor the variable redirects their
   bytecode. Removed before the oracle.
4. Memory limits on macOS 27.2.1 (unprivileged): setrlimit RLIMIT_AS, RLIMIT_DATA and RLIMIT_RSS all fail with EINVAL
   ("current limit exceeds maximum limit" in Python) at any value; memorystatus_control SET_JETSAM_TASK_LIMIT and
   SET_JETSAM_HIGH_WATER_MARK on the caller's own pid fail with EPERM. There is no per-process or per-tree memory limit
   an unprivileged user can set; the reaper's footprint poll is the only cap.
5. Crash reports: every signal death (SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT) writes an .ips file to
   ~/Library/Logs/DiagnosticReports; under a reaper that re-raises the worker's signal, two. Nulling the task's
   EXC_CRASH | EXC_CORPSE_NOTIFY exception ports (task_set_exception_ports(..., MACH_PORT_NULL)) suppresses them,
   is inherited by exec'd, posix_spawn'd and forked children, and leaves the return code unchanged (-11). The reaper
   now does it before forking the worker (default; --crash-reports keeps them). reaper.py was changed while the first
   orphans run was in progress: only that suppression was added, kill logic unchanged.
6. werkzeug baseline: every dev-server test takes ~35 s, under plain pytest too (5 tests: 176 s). Stack dump 8 s into a
   server's start-up: http.server.HTTPServer.server_bind -> socket.getfqdn -> gethostbyaddr -> mdns_hostbyaddr
   (libsystem_info), waiting for an mDNS reverse lookup of the machine's own name to time out. An environment
   stall of this machine (firewall off, no stealth mode, tcp.blackhole 0; a closed loopback port refuses at once),
   the macOS analogue of the Windows asyncio socketpair stall: added to classify_dump (PERF-5). Not worked around:
   budgets are calibrated on the same slow tests.
7. werkzeug `test_server[unix socket]` fails under plain pytest with macOS's default TMPDIR
   (/var/folders/zg/.../T/, 49 chars): "AF_UNIX path too long" (sun_path is 104 bytes on macOS, 108 on Linux); it passes
   with TMPDIR=/tmp. lysis's per-worker TMPDIR (EXE-7) is deeper still, so on macOS it must be short, or it adds
   baseline failures that a plain run does not have.

## 8. Crash dialogs on the user's desktop (18:45)

The user saw a stream of "Python quit unexpectedly" dialogs. Every one came from a deliberate crash: 56 .ips reports,
all between 16:21 and 17:07 (crashes.py "direct" mode and the 3.10 run, forksafety.py, and one SIGABRT I sent to
grab the mDNS-stall stack). None came from the werkzeug/cloudpickle chains, whose workers run under the reaper,
which nulls the exception ports. The dialogs arrive later than the crashes, as a backlog. Fix: run_macos.py main(),
probes/crashes.py and probes/forksafety.py now call macproc.suppress_crash_reports() at start (opt out with
--crash-reports). Checked afterwards: a ctypes null deref still gives rc -11 and writes 0 new reports. Running
phases pick this up at their next run_macos.py invocation; it changes no measured result.
Requirement implication (VER-1/EXE-7): lysis must suppress crash reports on macOS for everything it starts,
oracle and baseline included, not only workers. Otherwise a run with N crashing mutants pops N desktop dialogs.

## 9. werkzeug oracle: every mutant "killed (collection)", a harness bug (22:47)

The first werkzeug oracle pass took 21 s and reported 94/95 "killed (collection)". tests/test_send_file.py::test_path
is parametrized with str(<tree>/tests/res/index.html). In the clone that id is the 91-character path. In the oracle copy
(scratch/cprime/werkzeug-0, 106 characters) pytest itself falls back to test_path[path1], so the collected set differs
from the baseline's. The harness already mapped copy paths back to the clone's, but that mapping cannot undo
pytest's fallback. Confirmed with plain pytest at both paths. Fix: copies live at short paths (scratch/c/w0),
shorter than the original tree. Analyze had already spent 2.5 h re-running "disagreements" against the bad oracle
before I stopped it. The bad oracle.json is set aside; oracle and analyze are re-run after the cloudpickle chain.
Requirement implication (VER-6 oracle / any copy-based run): a test id can depend on the tree's absolute path, not
only by containing it (mappable) but through pytest's long-id fallback (not mappable). lysis must not judge
"collected set changed" by raw ids across trees at different paths. Either keep the copy's path no longer than the
original's, or treat a collected-set difference confined to parametrized ids as noise.

## 10. werkzeug tree hash CHANGED in the baseline phase: my own contamination, not lysis

39 cpython-314 .pyc files under src/werkzeug/**/__pycache__ and tests/live_apps/__pycache__, all written 17:02-17:03,
when I ran tests/live_apps/run.py directly against the clone (no -B) to reproduce the mDNS stall, while the
map,baseline,sample phase was running (treehash.log: 18:04:33, 17ae9a72 -> eb722db4). Workers read bytecode only through the pycache prefix,
so the stray files changed no verdict. Removed them; the tree hash is back to 17ae9a72c9adbcd2, the chain's original
"before". audited prop and prop-win were UNCHANGED relative to the contaminated tree; the oracle/analyze re-run (after the
clean-up) was UNCHANGED at 17ae9a72.
