# PROTOTYPE: lysis re-import spike (7–8 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/reimport-2026-12-07`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/` (files over
> 1 MB gzipped). It reuses the import-time spike's mutant generator, activation probe and PERF-7 selection, and the
> windows-floor spike's worker, unchanged except where listed below.
>
> **Assumption.** The user asked for "a throwaway prototype to validate the requirements" without naming a
> question, and said a separate session was running a macOS spike in parallel. This spike avoids macOS and takes the
> question the windows-floor spike left open about v0.13's new optional **re-import worker** (EXE-1): *"R on harder
> suites."*

## The question

v0.13 lets one long-lived interpreter serve import-time mutants, one pytest session each. Between sessions it purges
the project tree and every module the session imported from outside the environment, restores interpreter state, and
rebinds attributes of kept modules. Kills are confirmed by a no-mutant session in the same worker (VER-3), and a
periodic no-mutant whole-suite canary recycles the worker on any difference (VER-10). The windows-floor spike
validated it on four simple suites, 7–18 sessions per worker.

**Does the re-import worker hold on harder suites, and do VER-3 and VER-10 catch what it gets wrong?** The windows-floor
spike listed what it had not covered:

- **Django-style global set-up** in a kept package (`django.setup()`, settings, the app registry): DRF and
  django-oauth-toolkit (pytest-django).
- **Servers and threads alive across sessions**: werkzeug with its `dev_server` tests (it starts real servers in
  subprocesses), cloudpickle (tornado, subprocess workers), starlette (anyio, a portal thread).
- **Process pools and child interpreters** (EXE-6): pebble (`multiprocessing` pools with fork-server and spawn
  start methods), cloudpickle.
- **Own C extensions**: none of these projects has one; a dependency with one (`cryptography`) is kept by every
  variant but one.
- **Hundreds of sessions**: memory, purge time and correctness over 60–300 sessions in one worker.

## Verdict

**v0.13's purge rule is not safe on its own, but v0.13's checks caught every wrong answer it gave: no final verdict
differed from a fresh interpreter on any of the 148 runnable sampled mutants (239 sampled), in any variant.** The re-import worker is worth
keeping as an *optional* accelerator, but only behind an eligibility check. Three changes are needed:

- clear kept modules' caches between sessions;
- on framework suites, also purge the framework, or decline the worker;
- recycle the worker on memory and thread growth.

VER-3 and VER-10 must cover every *detected* verdict on the re-import path, not only kills.

1. **The v0.13 rule (R13) gave wrong raw verdicts on three of six projects.** It was clean on werkzeug and cloudpickle:
   - **DRF:** from the second session on, every session ended in an INTERNALERROR ("Settings already configured").
     The suite's conftest calls `settings.configure()`, and the kept `django` package remembers it. The failure is
     loud: every result is a *tool error*, and every one escalates.
   - **django-oauth-toolkit:** 160 tests failed in each later no-mutant session ("Code challenge required",
     `302 != 200`), and nothing reported an error. Kept `django` holds the first session's settings, app registry
     and signal receivers, which point at purged project modules. The single object responsible was not traced.
     Of 22 runnable mutants, 12 raw verdicts were wrong.
   - **starlette:** pytest's `_pytest.config.parse_warning_filter` is an `lru_cache` in a kept module. It cached a
     filter that resolved session 1's `StarletteDeprecationWarning` class. From session 2 on, the re-imported
     class did not match, so the suite's ignore filter missed. Under `filterwarnings = error` the warning became an
     error, `tests/test_wsgi.py` failed collection, and 13 tests vanished. Of 25 runnable mutants, 5 raw verdicts
     were wrong: 4 survivors and 1 killed mutant became *unviable*, and 1 survivor became *killed*.
2. **VER-3 in the worker, VER-10 canaries and escalation fixed every one, and both were needed.**
   - **django-oauth-toolkit:** every false kill failed its own no-mutant prefix session in the same worker, so VER-3
     flagged it (16 suspects). A no-mutant re-run **in a fresh interpreter**, the v0.12 rule, would have confirmed
     all 12 false kills.
   - **starlette:** 4 of the 5 wrong verdicts were *unviable*, not kills. v0.13 confirms and escalates only kills,
     so read literally those 4 survivors would have stood as *unviable* and left the score. Only the failed canary
     (8 of 8 failed) sent them to the fresh path, and that holds only because this harness escalates every detected
     verdict since the last clean canary.
   - **DRF:** a tool error escalates already.
3. **Clearing kept modules' caches (R13c) fixes starlette and nothing else.** Between sessions, R13c calls
   `cache_clear()` on every `functools.lru_cache` wrapper in kept modules' and classes' namespaces, runs
   `typing._cleanups` and calls `re.purge()`.
   - On starlette, werkzeug and cloudpickle, R13c matched the fresh verdicts exactly, with every canary clean.
   - On django-oauth-toolkit it still left 93 differing tests per session and the same 12 wrong raw verdicts, all
     caught.
4. **Framework suites need the framework purged too (Rsite), and that costs memory.** Rsite is R13c plus purging
   every third-party top-level package a session imported, unless the package has a loaded compiled extension.
   Kept are the stdlib, `_pytest`, `pytest`, `pluggy` and the harness. Results:
   - **Correctness:** Rsite matched the fresh verdicts on all six projects, with every canary clean, except pebble
     (not run under Rsite; see 6).
   - **DRF:** private memory grew about 37 MB per session, to 1.8 GB by session 47. Purge time rose from 0.7 s
     to 17.5 s, and session 48 timed out. The timeout recycled the worker, and the next session started at 90 MB.
     Its verdict escalated, so nothing was wrong, but without a memory trigger the worker grinds to a halt.
   - **django-oauth-toolkit:** memory grew about 44 MB per session; starlette 12–24 MB.
   - **What holds the memory:** three leak paths were traced from purged modules that stayed alive back to roots
     the purge cannot reach:
     - kept pytest plugin modules loaded through `AssertionRewritingHook` keep it as their `__loader__`, and it
       holds the first session's `Config`;
     - `typing`'s generic-alias `lru_cache` holds old classes (R13c clears it);
     - `_sqlite3`'s adapter registry, which is C state, holds Django's `adapt_date`, which pins the old app registry
       and with it the whole session.

     Growth is therefore inherent, not a bug to fix one leak at a time.
   - **Speed on Django:** Rsite re-imports Django and re-runs `django.setup()` and the test database set-up every
     session. On a quiet machine:
     - DRF: time to the first test fell from 4.7 to 2.9 s, but wall time per mutant (12.4 s against 12.5 s) and CPU
       time did not change.
     - django-oauth-toolkit: Rsite was 1.30× cheaper per mutant (mean wall 39.1 → 30.1 s, CPU 35.9 → 27.7 s).
     - Under load in `agree`, both looked no better than fresh.
5. **Purging everything not loaded at boot (Rall) is unsound.** Re-importing `cryptography`'s Python layer over its
   kept Rust extension broke its type checks on django-oauth-toolkit and werkzeug ("Expected instance of
   hashes.HashAlgorithm"). Rall also purged lazily loaded `_pytest.*` submodules, mixing two copies of pytest. A
   package with a compiled extension must be kept or the worker declined.
6. **Process pools defeat the worker (pebble).** pebble's suite starts `multiprocessing` pools under fork-server and
   spawn. Its baseline is load-flaky: 7 tests varied across 5 fresh whole-suite runs, all of them pool callbacks and
   orphan checks.
   - **Selection:** 15 of 16 sampled mutants fell back to the whole suite (PERF-7), so every session took about
     10 minutes.
   - **R13c verdicts:** before escalation, 8 of 10 in-worker kills were VER-3 suspects and 5 sessions timed out,
     against 4 fresh timeouts. Two of the timeouts printed `exception calling callback for <ProcessFuture …> raised
     ModuleNotFoundError`: a pool result came back to a callback whose module the purge had removed.
   - **Canaries:** 3 of 4 failed (`test_process_pool_stop_stopped_callback`, which never varied fresh). The workers
     had 13–30 threads and 3–30 live child processes at the canary.
   - **Outcome:** after escalation every final verdict matched, but almost every mutant ran fresh anyway, so the
     worker saved nothing and cost 4 % more wall time.
7. **Where R13c holds, it holds for hundreds of sessions.**
   - **werkzeug**, with its `dev_server` tests: 300 whole-suite no-mutant sessions in one R13c worker, 0 outcome
     differences, 12 of 12 canaries clean. Memory went 57 → 121 MB, reaching 110 MB by session 150; purge time
     0.2 → 0.45 s (at most 1.4 s).
   - **starlette:** 200 sessions in one R13c worker, 0 outcome differences, 8 of 8 canaries clean. Memory went
     73 → 119 MB, reaching 111 MB by session 76; purge time 0.26 → 0.44 s.
   - Wall time per session rose over both runs, but the machine's load changed over the same hours, so that is not
     attributed to the worker.
8. **Threads and children accumulate where tests leave them.**
   - **cloudpickle:** each session left 2 tornado selector threads, and workers ended with 4–8 extra threads, but
     no outcome changed.
   - **pebble:** threads and children are what broke it.
   - The canary saw both; the worker never recycled on them.
   - **Orphans escape every check.** After the runs, 276 python processes from werkzeug's `tests/live_apps/run.py
     reloader` were still alive: 138 reloader pairs holding 4.6 GB. They were created from 20:21 to 00:01, across
     fresh and re-import runs alike, so they are not a re-import effect. The reloader's outer process outlives the
     test, and once its own parent exits the pair no longer descends from any worker, so the worker's
     descendant check (Toolhelp32) never saw them. Only containment that does not rely on the process tree, such
     as a Windows Job Object per worker, would catch them.
9. **Speed: where the worker is admitted, it saves 1.03–1.3× per mutant.** On a quiet machine, 10 mutants per
   project, stop at first failure, pool 2:
   - Time to the first test fell to 0.15–1.0 s under R13c, from 1.2–3.0 s fresh.
   - Per mutant (mean wall): werkzeug 1.22× (median 1.8×), starlette 1.17×, cloudpickle 1.03×,
     django-oauth-toolkit (Rsite) 1.30×, DRF (Rsite) 0.99×.
   - Every timed mutant got the same verdict in every variant.

   The suites' own tests dominate the rest. This is less than the windows-floor spike's 1.3–1.6× over the bytecode
   cache, because these are slower suites: werkzeug's `dev_server` tests start real servers. Pre-starting fresh
   workers would hide most of the 1–3 s start-up from latency, though not from CPU.

## What the prototype implements

| File | What it does |
|---|---|
| `lysis_spike/mutate.py`, `switch.py`, `probe.py`, `importsel.py` | Unchanged from the import-time and windows-floor spikes. |
| `lysis_spike/fresh.py` | The import-time spike's fresh worker with reach recording (`sys.monitoring`), used for the PERF-7 reach phase; honours `-X pycache_prefix`. |
| `lysis_spike/worker.py` | The windows-floor worker. `once` is a fresh interpreter (Fc). `serve <log> <mode>` is the re-import worker with four purge rules (`v13`, `v13c`, `all`, `site`). Each session's result reports the purge, rebinds, in-place growth, caches cleared, purged modules still alive (weakrefs), thread names and live descendant processes (Toolhelp32). With `LYSIS_LEAK=1` it traces each purged-but-alive module back to a kept-module root (`gc.get_referrers`, breadth-first). |
| `run_reimport.py` | Phases `warm null nullx rnull map reach sample select agree retime long timing analyze`. Has the `RWorker` client (pipe protocol, `taskkill /T` and restart on timeout, recycle). |
| `report.py` | `results/report.md`. |
| `leakdiag.py` | Runs a few whole-suite sessions in one worker with `LYSIS_LEAK=1`, to trace what keeps purged modules alive. |
| `probe_all.sh`, `agree_all.sh` | How the phases were launched across projects. |

### Variants

| | Process | Purged between sessions (beyond the project tree) | Also |
|---|---|---|---|
| **Fc** | new interpreter per mutant, lysis-owned `sys.pycache_prefix` (v0.13's fresh path; the reference) | — | — |
| **R13** | one re-import worker per pool slot (v0.13) | every module the session imported from outside the environment | restore `sys.path`, `sys.meta_path`, `os.environ`, cwd, warnings filters; rebind kept modules' rebound attributes |
| **R13c** | as R13 | as R13 | clear `lru_cache` wrappers in kept modules and classes, `typing._cleanups`, `re.purge()` |
| **Rsite** | as R13 | also every third-party top-level package the session imported, unless it has a loaded `.pyd`/`.so`; keeps stdlib, `_pytest`, `pytest`, `pluggy` | as R13c |
| **Rall** | as R13 | every module not loaded at worker boot | — (eligibility only; unsound, see verdict 5) |

### Checks

- **`rnull`, eligibility:** k consecutive whole-suite no-mutant sessions in one worker per variant, compared test by
  test with the fresh baseline (excluding tests that varied across fresh runs).
- **`agree`:** every sampled import-time mutant on its PERF-7 S2 selection, suite order, every test run (no stop at
  first failure), fresh and in each R variant at pool 4. R workers start with a collection-only warm-up and serve a
  seeded-shuffled share. Every in-worker kill is followed by a no-mutant session of the prefix up to the killing test
  in the same worker (VER-3), and for comparison in a fresh interpreter. A whole-suite no-mutant canary runs every
  5 mutants and at the end, and a failed canary recycles the worker (VER-10).
- **`analyze`, final verdict:** a raw *tool error*, *crashed* or *timeout* escalates to the fresh verdict, as does a
  *killed* whose killing test also fails in the in-worker prefix session, and **any detected verdict** since a
  failed canary. The final verdict is compared with the fresh one.
- **`long`:** hundreds of whole-suite no-mutant sessions in one worker, compared with the baseline each time, with
  a canary every 20–25 sessions.
- **`timing`:** a seeded 10-mutant subset, stopping at the first failure, at pool 2 with nothing else running.

## Setup

Windows 11, 16-core laptop (Core Ultra 9 185H), CPython 3.13.1, venvs made by uv, pytest 9.2.0, and the clones of
earlier spikes:

- **DRF:** djangorestframework 3.18.3 on Django 5.2.20, pytest-django 4.14.0; 1,664 tests.
- **django-oauth-toolkit:** 3.4.2 on Django 5.2.20, with `cryptography` 51.0.1; 1,186 tests (`tests/e2e`
  ignored, one test deselected).
- **starlette:** 1.10.0 with anyio 4.16.0; 1,358 tests, 3 deselected for Windows permissions and environment.
- **werkzeug:** 3.1.9 with `dev_server` tests included; 981 tests.
- **cloudpickle:** 3.2.0.dev0 with tornado 6.6.2; 274 tests.
- **pebble:** 5.2.3+; 423 tests, one deselected.

connexion was dropped: its venv lacks `jsonschema` and the suite cannot import. Workers run with `-P`,
`PYTHONHASHSEED=0`, a per-run `TEMP` (R: per worker), `-p no:cacheprovider`, and Fc's bytecode cache. The
`agree` runs went three projects at a time, alongside the long runs (**under load**). The tree hash of every project
was the same before and after every phase (`results/*/treehash.log`).

## Results

`results/report.md` (from `report.py`) has every table. The main rows:

**Eligibility (`rnull`, tests differing from the fresh baseline in each later no-mutant session):**

| | DRF | django-oauth-toolkit | starlette | werkzeug | cloudpickle | pebble |
|---|---|---|---|---|---|---|
| R13 | all (INTERNALERROR) | 160, 164 | 19, 19 (13 not collected) | 0, 0 | 0, 0 | 4, 3 |
| R13c | all (INTERNALERROR) | 93, 93 | 0, 0 | 0, 0 | 0, 0 | 3, 1 |
| Rsite | 0, 0 | 0, 0 | 0, 0 | 0, 0 | 0, 0 | 3, 3 |
| Rall | 0, 0 | 68, 68 (`cryptography`) | 19, 19 | 1, 1 (`cryptography`) | 0, 0 | 4, 3 |
| Rsite private MB after sessions 0, 1, 2 | 106 → 148 → 192 | 101 → 145 → 191 | 81 → 113 → 137 | 85 → 88 → 90 | 54 → 57 → 59 | 38 → 44 → 49 |

**Agreement (`agree` + `analyze`), sampled import-time mutants with a non-empty selection:**

| | DRF | django-oauth-toolkit | starlette | werkzeug | cloudpickle | pebble |
|---|---|---|---|---|---|---|
| Runnable / sampled | 36 / 87 | 22 / 42 | 25 / 42 | 41 / 43 | 9 / 9 | 15 / 16 |
| Fresh verdicts | survived 22, killed 12, not activated 1, unviable 1 | survived 12, crashed 5, killed 5 | survived 15, killed 10 | survived 25, killed 6, killed (collection) 6, unviable 4 | survived 7, killed 1, unviable 1 | killed 11, timeout 4 |
| R13: raw wrong / final wrong | 36 tool errors / 0 | 12 / 0 | 5 / 0 | 0 / 0 | 0 / 0 | not run |
| R13c: raw wrong / final wrong | not run | 12 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 (5 timeouts, 8 suspects) / 0 |
| Rsite: raw wrong / final wrong | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | not run |
| Rall: raw wrong / final wrong | 0 / 0 | not run | not run | not run | not run | not run |
| Canaries failed (R13 / R13c / Rsite) | 8 of 8 / — / 0 of 8 | 8 of 8 / 8 of 8 / 0 of 8 | 8 of 8 / 0 of 8 / 0 of 8 | 0 of 12 each | 0 of 4 each | — / 3 of 4 / — |
| False kills a fresh-interpreter VER-3 would confirm (R13) | 0 | 12 | 1 | 0 | 0 | 0 (R13c) |

**Quiet machine (`timing`; 10 mutants each, 9 on cloudpickle; stop at first failure; pool 2; verdicts equal across
variants on every mutant):**

| | DRF | django-oauth-toolkit | starlette | werkzeug | cloudpickle |
|---|---|---|---|---|---|
| First test, median: Fc / R13c / Rsite | 4.69 / — / 2.88 s | 4.98 / — / 3.81 s | 2.98 / 0.97 / 1.65 s | 1.48 / 0.35 / 0.35 s | 1.20 / 0.15 / — s |
| Wall per mutant, mean: Fc / R13c / Rsite | 12.37 / — / 12.46 s | 39.13 / — / 30.14 s | 13.30 / 11.34 / 12.10 s | 4.98 / 4.07 / 3.95 s | 37.87 / 36.72 / — s |
| Wall per mutant, median: same | 9.93 / — / 10.07 s | 43.46 / — / 34.29 s | 12.92 / 10.41 / 11.58 s | 2.61 / 1.46 / 1.20 s | 44.63 / 44.49 / — s |
| Worker CPU per mutant, mean: same | 10.79 / — / 11.52 s | 35.91 / — / 27.70 s | 10.82 / 9.53 / 10.12 s | 1.98 / 1.39 / 1.32 s | 7.59 / 6.83 / — s |

**Long runs (`long`):**

| | sessions | outcome differences | canaries clean | private MB first → last (peak) | purge s first → last (max) | restarts |
|---|---|---|---|---|---|---|
| werkzeug R13c | 300 | 0 | 12 / 12 | 57 → 121 (121) | 0.21 → 0.45 (1.40) | 0 |
| starlette R13c | 200 | 0 | 8 / 8 | 73 → 119 (120) | 0.26 → 0.44 (2.26) | 0 |
| DRF Rsite | 60 | 1664 in session 48 (timeout) | 3 / 3 | 140 → 453 (1,843 at session 47) | 0.75 → 3.91 (17.52) | 1 (the timeout) |

## Proposed requirement changes

Proposals only; the requirements doc is not changed by this spike.

- **EXE-1, purge rule.** Between sessions the re-import worker also clears the caches of kept modules:
  - every `functools.lru_cache` / `cache` wrapper in kept modules' and classes' namespaces;
  - `typing`'s internal caches;
  - `re.purge()`.

  pytest's own cached warning-filter parser kept a class from the first session and changed collection on
  starlette (13 tests lost, 5 wrong raw verdicts).
- **EXE-1, frameworks.** Where a kept package holds global set-up that points into the project, R13c is not
  enough: Django's settings and app registry broke DRF loudly and django-oauth-toolkit silently. The worker either
  also purges the third-party packages a session imported (except those with a loaded compiled extension, and
  pytest itself) or is not used for that project. Purging a package with a compiled extension is forbidden: it broke
  `cryptography`. Purging Django cost 37–44 MB per session, which needs memory recycles (below). It bought
  1.30× on django-oauth-toolkit and nothing on DRF. **Declining the worker on such suites** is the simpler rule,
  and loses little.
- **EXE-1, eligibility.** Before a re-import worker serves a project, two consecutive whole-suite no-mutant sessions
  in one worker must match the baseline test by test (outcomes and collected set, flaky tests excluded); otherwise
  the project uses the fresh path and the trust report says why. This check alone would have:
  - excluded R13 on DRF, django-oauth-toolkit and starlette;
  - excluded R13c on DRF and django-oauth-toolkit;
  - excluded every variant on pebble (whose differences may partly be load-flakiness);
  - admitted only cases whose raw verdicts were all right.
- **VER-3 / VER-10, scope.** On the re-import path, **every detected verdict** (killed, killed (collection),
  unviable, crashed, timeout) is confirmed in the same worker or escalated, not only kills. A canary failure escalates
  every detected verdict since the last clean canary. On starlette, 4 of 5 wrong raw verdicts were *unviable*;
  v0.13 escalates only kills, so read literally they would have stood.
- **VER-3, keep the in-worker rule.** Confirmed again: a fresh-interpreter no-mutant run would have confirmed 12 of
  12 false kills on django-oauth-toolkit and 1 on starlette.
- **PERF-1 / VER-10, recycle triggers.** A re-import worker also recycles when its private memory grows past a
  budget, or past a multiple of its size after the first session. DRF under Rsite reached 1.8 GB and 17.5 s purges
  by session 47, then timed out. It also recycles when threads or live child processes the sessions left behind
  pass a limit. Memory growth is inherent: kept C state (`_sqlite3`'s adapter registry) and kept loaders pin purged
  sessions.
- **EXE-7 / EXE-6, orphans.** Track a worker's children by containment, not by the process tree. On Windows that
  means a Job Object per worker, fresh or re-import, that is closed and has its processes killed when the worker
  ends or recycles. werkzeug's reloader tests left 138 orphan server pairs (4.6 GB) that the process tree no longer
  linked to any worker.
- **VER-9.** For each re-import worker, add to the trust report:
  - the eligibility result;
  - the purge rule in force;
  - caches cleared per session;
  - modules purged but still alive;
  - threads and child processes left after each session;
  - private memory per session;
  - recycles by reason (canary, memory, threads, timeout).
- **VER-7.** pebble confirms that load-flakiness concentrates in process-pool tests: 7 such tests varied across five
  fresh whole-suite runs.

## Still unanswered

- **The single object behind django-oauth-toolkit's R13c failures.** The symptoms (PKCE "Code challenge required",
  redirects) point at settings or signal receivers held by kept Django; not traced to one object.
- **An own C extension in the project.** None of these projects has one. Single-phase-init extension modules cannot
  be re-imported, so such a project would have to be kept or declined. Not exercised.
- **Speed on a saturated pool.** Timing was measured at pool 2 on a quiet machine. The `agree` walls, under load,
  ranged from R faster (werkzeug, DRF under Rall) to R slower (cloudpickle, starlette under Rsite).
- **pebble without fallbacks.** Its selection fell back to the whole suite for 15 of 16 mutants. Whether the worker
  helps a process-pool suite with narrow selections was not measured.
- **The VER-8 re-run of timeouts.** Fresh and R timeouts on pebble were not re-run with twice the budget: every R
  timeout escalated to the fresh result, so it does not change the agreement, only pebble's own verdicts.
- **Linux and macOS.** Windows only. The macOS spike was a separate session.

## How to run

```sh
# clones and venvs of the stateful-suites, session-fixtures and subprocess spikes; paths at the top of run_reimport.py
<venv>/python -B run_reimport.py --project werkzeug --phase warm,null,nullx,rnull --k 3 --variants R13,R13c,Rsite,Rall
<venv>/python -B run_reimport.py --project werkzeug --phase map,reach,sample,select
<venv>/python -B run_reimport.py --project werkzeug --phase agree,analyze --variants Fc,R13,R13c,Rsite --pool 4
<venv>/python -B run_reimport.py --project werkzeug --phase long --variants R13c --sessions 300 --canary-every 25
<venv>/python -B run_reimport.py --project werkzeug --phase timing,analyze --variants R13c,Rsite --k 10 --pool 2  # quiet machine
python report.py          # writes results/report.md
```
