# PROTOTYPE: lysis stateful-suites spike (4–5 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/stateful-suites-2026-12-04`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous two spikes, this is a runnable harness that writes every intermediate result to `results/<project>/`,
> not an HTML walkthrough or UI variants.

## The question

The real-projects spike (branch `spike/real-projects-2026-12-04`) found no missed state leaks and no killed↔survived
flips on three libraries. **On test suites with long-lived stateful fixtures, does the audited warm path still agree
with a fresh-interpreter oracle? Which fixture lifetime is both correct and affordable? And do the v0.5 rules catch what
they should, at acceptable cost?** This decides EXE-1's default beyond libraries, and what PERF-1 should say about
session-scoped fixtures.

## Verdict

**The audited warm path still agrees with the fresh oracle, and EXE-1's default extends beyond libraries. But
PERF-1's fixture rule must change: session-scoped fixtures should live as long as the warm worker, i.e. lifetime
(a3).**

Three projects were sampled: Django REST framework (pytest-django), flask-sqlalchemy, and Starlette (asyncio + trio,
portal client). That's 726 mutants, 661 body + 65 import-time. After every timed-out run was re-run one at a time, the
audited pipeline agreed with the oracle on **every** mutant under (a2) and (a3), and under (a1) on its full Starlette
and flask-sqlalchemy samples and DRF's 20-mutant subsample. **0 missed state leaks, 0 killed↔survived flips.** The
uninstrumented oracle (c') agreed with (c) on 150/150.

Naive warm switching leaked 23 times. 14 of those were on DRF: module globals, an unreverted monkeypatch, a
generator consumed at import, and `LocMemCache` throttle history. 9 were on Starlette: a module fixture that rebinds
the convertor registry, and a stray `SpooledTemporaryFile` finalizer. None of them recurred in the audited pipelines.
VER-7a's routing, VER-7b's fall-back to suite order and VER-3's in-process confirmation (VER-10 self-poisoning) account
for 22. The 23rd, a finalizer firing during garbage collection, just didn't recur, and VER-3 would not have caught it
(see the VER-3 row below).

Fixture lifetime is where the evidence is sharp:
- **(a1)**, every test as if it were the last, is wrong as well as slow on DRF. Re-creating pytest-django's session
  fixtures around every test stacks a `migrate.Command` subclass each time, until `RecursionError`: 144 failures in a
  single no-mutant pass. It is also 81× slower than (a2).
- **(a2)**, v0.5's PERF-1, tears the session down at every mutant boundary. It hits the same `RecursionError` after
  about 920 boundaries, which is less than DRF's 1,183 covered body mutants. It costs 5.8× (a3) per warm mutant, and
  45× per in-process confirmation.
- **(a3)** ran 1,500 boundaries with no failures and matched (c) everywhere. Its one gap: a session fixture first set
  up under a mutant outlives it. Hence a warm-up and recycle rule.
- (a1) also explains the previous spike's 3× dateutil harness overhead: (a1) 32.7 s against (a2) 8.3 s.

The v0.5 rules caught what they were meant to:
- VER-7b found order-unsafe suites in 2 of 3 projects.
- VER-7a found 4 non-re-runnable DRF tests, but missed state that only a subset or order exposes. VER-3 is the
  backstop for that.
- EXE-1 routed the 7.7–9.5% of body points that run during collection.

Their cost is real. Fresh routing was about 90% of DRF's audited body cost, and VER-4 cost 26–77% of a pipeline with
0 real conversions in 61 checks.

The biggest correctness threat found was **environmental, not state**. On Windows, each asyncio event loop's
self-pipe is a loopback TCP socket pair. Four parallel Starlette suites exhaust the ephemeral port range through
`TIME_WAIT` sockets, and tests hang. Those hangs produced every one of Starlette's disagreements, 9 false VER-4
"kills", and (via v0.5's null-run cache) 2–3 false *suspects*. Since a timeout counts as detected, timeouts need
VER-8 re-confirmation at reduced contention, and PERF-5 needs an OS-resource monitor.

## Setup

| Project | Pin | Covers | Long-lived state | Deselected |
|---|---|---|---|---|
| Django REST framework (`drf`) | `3.18.3` (1af5b55) | Django app/extension, **pytest-django** | session fixtures `django_db_setup` (in-memory SQLite, `--no-migrations`), `django_test_environment`, `django_db_blocker`; Django's URL resolver and converter registries, `LocMemCache`, `api_settings`, class-scoped `_django_setup_unittest` | none |
| flask-sqlalchemy (`fsa`) | `3.1.1` (b982178) | Flask/SQLAlchemy extension | per-test `app`/`db` fixtures (`sqlite://`), SQLAlchemy metadata/registry, Flask app context stack | none |
| Starlette (`star`) | `1.10.0` (8aa828c) | asyncio **and trio** suite, `TestClient` with an anyio blocking **portal** (thread) | module fixture `refresh_convertor_types`, module-level convertor registry, anyio backends, threads | 3 Windows-only failures: `test_config.py::test_missing_env_file_raises`, `test_staticfiles_with_invalid_dir_permissions_returns_401[asyncio\|trio]` (POSIX permission bits) |

**Swaps, and why.**
- **django-filter** and **django-taggit** were the first Django candidates. Both run their suites with Django's own
  runner, not pytest-django, so they don't exercise pytest's fixture lifetimes.
- **django-model-utils** uses pytest-django but was dropped for two reasons: 4 `JoinManager` tests fail on SQLite, and
  its population was only 105 mutants. DRF replaced it. DRF is a Django app/extension whose suite runs under
  pytest-django with session-scoped database fixtures, which is the case the question is about.
- **flask-sqlalchemy** is the Flask/SQLAlchemy extension. Its suite needed old pins: Flask 3.0.0, Werkzeug 3.0.1 and
  SQLAlchemy 2.0.31, matching the release's era. It also needed two `-W ignore` filters. Its `filterwarnings = error`
  turns Python 3.13's `utcnow` DeprecationWarning and SQLite `ResourceWarning`s into failures, which have nothing to
  do with the code under test. Its population is small, 183 mutants, so the sample is exhaustive: 161 covered body +
  5 import-time.
- **Starlette** is the asyncio/threaded suite with a portal client. Every async test runs under both asyncio and
  trio, and `TestClient` drives the app through an anyio blocking portal in a worker thread.

**Isolation (ground rules).**
- Each project was cloned at its tag with `core.autocrlf=false` into scratch, outside the repo. A first attempt with
  autocrlf on gave Starlette CRLF test failures.
- Each project has its own CPython 3.13.1 venv containing only its test dependencies, and only its test suite was
  run. The project itself is imported from its source tree.
- Databases are in-memory SQLite in every project. There are no services, Docker or network.
- Each worker gets its own `TEMP`/`TMP` directory under scratch, so `tmp_path` and any file a test writes land there.
- Workers run with `-B -P -s`, `PYTHONDONTWRITEBYTECODE=1`, `sys.dont_write_bytecode = True` and
  `-p no:cacheprovider`. They get a scrubbed environment (no `PYTHON*`, `PYTEST*`, `DJANGO*`) and `PYTHONHASHSEED=0`.
- (c') copies live in `scratch/cprime/`. They are hashed and restored after each mutant, and are never the clone.
- **Tree hashes (all files except `.git/`) were identical before and after every phase** for all three clones
  (`results/*/treehash.log`). The dateutil timing reused the previous spike's scratch clone read-only, and its hash
  was checked the same way.

There were **0 EXE-6 deselections**. No covering test in any of the three projects spawns a child interpreter that
imports the code under test.

## Method

This builds on the real-projects prototype: schemata with inline guards, the import overlay and per-test coverage.
`lysis_spike/worker.py` gained fixture lifetimes. `run_stateful.py` is the supervisor, and it implements the v0.5 rules
**before** any verdict was taken.

**Fixture lifetimes** (`--lifetime`, through pytest's own `pytest_runtest_protocol(item, nextitem)` and, at a mutant
boundary, `session._setupstate.teardown_exact(...)`):

| | name | `nextitem` within a run | at the mutant boundary |
|---|---|---|---|
| (a1) | per test | `None` for every test: every scope, session included, is torn down after every test | (already torn down) |
| (a2) | per mutant run (PERF-1 v0.5) | the real next item | `teardown_exact(None)`: everything, session included |
| (a3) | across mutants | the real next item | `teardown_exact(<session-only chain>)`: everything below the session; session fixtures live as long as the worker |

A `pytest_fixture_setup` hook logs every module-, class-, package- or session-scoped fixture that gets set up while a
mutant is active. Teardown errors at a boundary are reported, not swallowed.

**v0.5 rules as implemented**

| Rule | Implementation |
|---|---|
| VER-7a re-runnability | Per lifetime, the whole suite runs twice in one warm worker with no mutant. A test that passes in pass 1 and fails in pass 2 is non-re-runnable. It is dropped from warm covering sets, and the mutants it covers are routed fresh. |
| VER-7b order safety | Per lifetime, a fresh worker runs the whole suite fastest-first with no mutant. If any test fails, that lifetime uses suite order everywhere: warm runs, fresh routes, escalations and VER-4. (a3) uses (a2)'s result, because a single no-mutant run is the same under both. |
| VER-3, warm | After the boundary, the killing test is re-run in the same worker with the mutant off, `nextitem` per lifetime. If it fails again, the result is *suspect* (`confirm-failed`): the worker is recycled and the mutant escalated. |
| VER-3, fresh | Every fresh kill is checked against a no-mutant run of the same tests in the same order in a fresh interpreter, cached per (lifetime, test list). A killer that also fails there makes the result *suspect*. After the first Starlette run, a null run that times out is no longer cached: it is retried with 3× the budget. |
| EXE-1 collection-time | Body mutation points that the coverage run sees executed during collection are routed fresh. |
| VER-1 killed (collection) | A fresh run whose collected test set differs from the baseline's is *killed (collection)*; more collection errors than the baseline is *unviable*. |
| VER-4 sampled | Survivors are the union over the three lifetimes; 25% of them are sampled, min 10, seeded. Each is run against the full suite in a pristine interpreter, in suite order or a safe order, with a budget of 3× the harness's own no-mutant suite time + 30 s. A conversion counts only if the null run confirms it. |
| PERF-5 budgets | The warm budget is `10 × Σ(pass-1 durations under this lifetime) + 3 × max(a1 duration) + 10 s`, capped at 600 s. Fresh and escalation budgets are `2 × warm + 10 s`. The `+3 × max` term is the slack for failing tests: each run stops at its first failure, so it contains at most one. |
| VER-10 | A result that is *suspect*, *not activated*, *crashed* or *timeout* escalates to a fresh run. The worker is recycled for confirm-failed, crash, timeout or killed-without-activation. |

**Projects, sample, verdicts.**
- **Mutation map and sample.** Each project's mutation map covers every operator from the earlier spikes. The sample
  uses a fixed seed per project: 250 covered body mutants + 30 import-time mutants. flask-sqlalchemy is exhaustive.
- **Coverage.** Per-test reach is the union of the (a1) and (a2) coverage runs, over tests that pass in both coverage
  and that lifetime's pass 1. The union is needed because DRF's (a1) coverage run is itself broken (see Results).
- **Verdicts per mutant:**
  - (a1), (a2), (a3): audited warm, one warm worker per pipeline.
  - (b): naive warm, (a2) lifetime, one warm worker. Audits are off: no confirmation, activation check, routing or
    order check, so tests always run fastest-first, and the worker is recycled only after a timeout or crash.
  - (c): oracle. A fresh interpreter with the mutant on before import runs the covering tests in suite order, stops
    at the first failure, and has a budget of `2 × warm + 10 s`. Import-time mutants run the whole suite on the
    VER-4 budget. The pool is 4.
  - (c'): uninstrumented oracle on a seeded subsample of 50. The mutant is written as plain source into a disposable
    copy, with no overlay. The splice must reproduce the instrumenter's mutated AST exactly
    (`ast.dump` after flattening nested BoolOps) and keep the line count, or it counts as an error.
- **Explanation runs.** Every mutant on which any of (a1), (a2), (a3) or (b) disagrees with (c), or (c) with (c'), gets
  these runs:
  - a repeat of (c);
  - a no-mutant (c);
  - a fresh run in the pipeline's own test order;
  - a clean warm worker (a new worker running just that mutant), per disagreeing lifetime;
  - for (c)≠(c'), a repeat of (c').

  Labels come from which of these runs agrees with which side (`label()` in `run_stateful.py`). Every label was then
  read by hand.
- **DRF (a1)** was bounded to a seeded 20-mutant subsample (seed + 3): each of its no-mutant suite passes takes about
  290 s, and the full 280 would have run for hours (see Results).

## Results

Starlette's figures are from its 2nd run (two pipelines × pool 4), plus the one-at-a-time re-run of every timeout
(`results/star/quiet.json`). The first, heavily loaded run is summarized under "Every disagreement, explained". DRF and
flask-sqlalchemy ran once, alongside the other pipelines. DRF and flask-sqlalchemy had no timeouts. Cost and wall-time
rows were measured under that load. The timing table was measured on an idle machine.

### Per project, per lifetime

| Metric | drf | fsa | star |
|---|---|---|---|
| Tests collected | 1664 | 452 | 1413 |
| Mutant population (body / import-time) | 1343 (1254 / 89) | 183 (178 / 5) | 971 (799 / 172) |
| Covered body / reached import-time | 1183 / 86 | 161 / 5 | 792 / 171 |
| Body points reached during collection | 112 | 0 | 61 |
| Sample (seed) | 250 body + 30 import-time (20261204) | 161 body + 5 import-time (20261205) | 250 body + 30 import-time (20261206) |
| Non-re-runnable tests, a1 per test | 921 | 0 | 0 |
| Non-re-runnable tests, a2 per mutant run | 4 | 0 | 0 |
| Non-re-runnable tests, a3 across mutants | 4 | 0 | 0 |
| Order-safety, fastest-first, a1 per test | UNSAFE (99 tests) | safe | UNSAFE (2 tests) |
| Order-safety, fastest-first, a2 per mutant run | UNSAFE (1 test) | safe | UNSAFE (2 tests) |
| No-mutant suite failures, a1 per test (pass1 / pass2) | 144 / 1065 | 0 / 0 | 0 / 0 |
| No-mutant suite failures, a2 per mutant run (pass1 / pass2) | 0 / 4 | 0 / 0 | 0 / 0 |
| No-mutant suite failures, a3 across mutants (pass1 / pass2) | 0 / 4 | 0 / 0 | 0 / 0 |

**(a1) per test** (DRF: seeded 20-mutant subsample, see Method)

| Metric | drf | fsa | star |
|---|---|---|---|
| Routed fresh (v0.5: import-time, collection-time, non-re-runnable) | collection-time 1, import-time 1, non-rerunnable 13 | import-time 5 | collection-time 19, import-time 30 |
| Escalations, body (by reason) | 0 | 0 | 3 (timeout 3) |
| Warm-worker recycles | 0 | 0 | 3 |
| **(a) vs (c), body** | 0/19 (0.0%) | 0/161 (0.0%) | 2/250 (0.8%) |
| (a) vs (c), import-time | 0/1 | 0/5 | 11/30 |
| **Score flips, body / import-time** | 0 / 0 | 0 / 0 | 1 / 10 |
| **State leaks the audit missed** | 0 | 0 | 0 |
| **(a) vs (c), body / import-time, every timeout re-run one at a time** | (no timeouts to re-run) | (no timeouts to re-run) | 0/250 / 0/30, flips 0 |
| Cost/mutant, warm (mean) | 201 ms | 716 ms | 328 ms |
| Cost/mutant, warm (median) | 63 ms | 56 ms | 59 ms |
| Cost/mutant, escalated (mean) | - | - | 93.7 s |
| Cost/mutant, fresh-routed (mean, n) | 50.5 s (15) | 15.9 s (5) | 22.9 s (49) |
| Same-order null runs (VER-3) | 9 runs, 187 s, 0 hits; rejected 0 | 1 runs, 25 s, 3 hits; rejected 0 | 4 runs, 35 s, 2 hits; rejected 0 |
| Warm runs that set up a module/class/session fixture under a mutant | 5 | 92 | 198 |
| Boundary teardown errors | 0 | 0 | 0 |
| Audited pipeline wall time | 12.8 min | 3.4 min | 24.7 min |

**(a2) per mutant run** (PERF-1 as written in v0.5)

| Metric | drf | fsa | star |
|---|---|---|---|
| Routed fresh (v0.5: import-time, collection-time, non-re-runnable) | collection-time 24, import-time 30, non-rerunnable 27 | import-time 5 | collection-time 19, import-time 30 |
| Escalations, body (by reason) | 3 (confirm-failed 3) | 0 | 3 (timeout 3) |
| Warm-worker recycles | 3 | 0 | 3 |
| **(a) vs (c), body** | 0/250 (0.0%) | 0/161 (0.0%) | 1/250 (0.4%) |
| (a) vs (c), import-time | 0/30 | 0/5 | 11/30 |
| **Score flips, body / import-time** | 0 / 0 | 0 / 0 | 1 / 10 |
| **State leaks the audit missed** | 0 | 0 | 0 |
| **(a) vs (c), body / import-time, every timeout re-run one at a time** | (no timeouts to re-run) | (no timeouts to re-run) | 0/250 / 0/30, flips 0 |
| Cost/mutant, warm (mean) | 585 ms | 1019 ms | 318 ms |
| Cost/mutant, warm (median) | 550 ms | 86 ms | 57 ms |
| Cost/mutant, escalated (mean) | 11.3 s | - | 92.4 s |
| Cost/mutant, fresh-routed (mean, n) | 10.4 s (81) | 15.3 s (5) | 15.2 s (49) |
| Same-order null runs (VER-3) | 23 runs, 167 s, 8 hits; rejected 0 | 1 runs, 18 s, 3 hits; rejected 0 | 5 runs, 46 s, 2 hits; rejected 0 |
| Warm runs that set up a module/class/session fixture under a mutant | 199 | 92 | 198 |
| Boundary teardown errors | 0 | 0 | 0 |
| Audited pipeline wall time | 16.8 min | 4.2 min | 18.3 min |

**(a3) across mutants** (session fixtures live as long as the worker)

| Metric | drf | fsa | star |
|---|---|---|---|
| Routed fresh (v0.5: import-time, collection-time, non-re-runnable) | collection-time 24, import-time 30, non-rerunnable 27 | import-time 5 | collection-time 19, import-time 30 |
| Escalations, body (by reason) | 3 (confirm-failed 3) | 0 | 4 (timeout 4) |
| Warm-worker recycles | 3 | 0 | 4 |
| **(a) vs (c), body** | 0/250 (0.0%) | 0/161 (0.0%) | 1/250 (0.4%) |
| (a) vs (c), import-time | 0/30 | 0/5 | 13/30 |
| **Score flips, body / import-time** | 0 / 0 | 0 / 0 | 1 / 12 |
| **State leaks the audit missed** | 0 | 0 | 0 |
| **(a) vs (c), body / import-time, every timeout re-run one at a time** | (no timeouts to re-run) | (no timeouts to re-run) | 0/250 / 0/30, flips 0 |
| Cost/mutant, warm (mean) | 101 ms | 1022 ms | 279 ms |
| Cost/mutant, warm (median) | 53 ms | 104 ms | 52 ms |
| Cost/mutant, escalated (mean) | 12.5 s | - | 100.4 s |
| Cost/mutant, fresh-routed (mean, n) | 11.0 s (81) | 15.2 s (5) | 13.0 s (49) |
| Same-order null runs (VER-3) | 23 runs, 180 s, 8 hits; rejected 0 | 1 runs, 19 s, 3 hits; rejected 0 | 5 runs, 42 s, 2 hits; rejected 0 |
| Warm runs that set up a module/class/session fixture under a mutant | 199 | 1 | 193 |
| Boundary teardown errors | 0 | 0 | 0 |
| Audited pipeline wall time | 15.9 min | 4.2 min | 18.4 min |

**Other verdicts**

| Metric | drf | fsa | star |
|---|---|---|---|
| (b) naive vs (c), body | 22/250 | 0/161 | 18/250 |
| (b) naive score flips, body | 14 | 0 | 10 |
| (b) naive state leaks | 14 | 0 | 8 |
| (b) naive vs (c), import-time | 30/30 | 5/5 | 30/30 |
| (c) vs (c') uninstrumented | 0/50 | 0/50 | 5/50 |
| VER-4 sampled (suite order or safe order, confirmed) | 27/108 checked, 0 changed (-), 4.3 worker-min | 11/43 checked, 0 changed (-), 2.2 worker-min | 23/92 checked, 9 changed (timeout 9), 14.2 worker-min |
| Cost/mutant, fresh-only (body, sequential, n=20) | 3.41 s | 2.47 s | 2.61 s |
| Oracle wall time (pool 4) | 11.2 min | 5.7 min | 9.7 min |

In this table, Starlette's (b) and (c') rows are from *before* the one-at-a-time re-run of timeouts. After it, (b) is
17/250 with 9 flips and 9 leaks: `684b5ad342` was relabelled by hand, see below. (c) vs (c') is 0/50.

**Verdict distributions (body + import-time)**

| | a1 | a2 | a3 | b | c |
|---|---|---|---|---|---|
| drf | killed 13, survived 7 | crashed 2, killed 163, survived 108, unviable 7 | crashed 2, killed 163, survived 108, unviable 7 | killed 181, no coverage 30, survived 69 | crashed 2, killed 163, survived 108, unviable 7 |
| fsa | killed 123, survived 43 | killed 123, survived 43 | killed 123, survived 43 | killed 119, no coverage 5, survived 42 | killed 123, survived 43 |
| star | killed 178, survived 87, timeout 9, unviable 6 | killed 179, survived 89, timeout 6, unviable 6 | killed 179, survived 91, timeout 4, unviable 6 | killed 193, no coverage 30, survived 56, timeout 1 | killed 178, survived 80, timeout 16, unviable 6 |

**Timing (best of 3, idle machine)**

| | drf | fsa | star | dateutil |
|---|---|---|---|---|
| plain `pytest` (process total) | 6.0 s | 4.7 s | 13.3 s | 9.6 s |
| harness, no instrumentation, a1 | 242.0 s | 2.3 s | 11.1 s | 32.7 s |
| harness, no instrumentation, a2/a3 | 3.0 s | 2.3 s | 10.8 s | 8.3 s |
| instrumented, no mutant, a1 | 238.5 s | 2.3 s | 11.5 s | - |
| instrumented, no mutant, a2/a3 | 3.1 s | 2.3 s | 11.2 s | - |
| coverage mode (a1) | 238.6 s | 2.4 s | 11.2 s | - |
| a1 / a2 harness suite time | 81.2x | 1.0x | 1.0x | 4.0x |
| instrumented / plain harness (a2) | 1.03x | 1.01x | 1.04x | - |
| worker startup plain / instrumented | 2.6 / 2.9 s | 1.6 / 1.7 s | 1.8 / 2.0 s | 0.9 / 0.9 s |

drf: baseline no-mutant suite in one worker, pass1/pass2 seconds: test 289.6/299.1, run 3.1/2.9, worker 3.1/2.6
fsa: baseline no-mutant suite in one worker, pass1/pass2 seconds: test 2.6/2.6, run 2.5/2.5, worker 2.5/2.5
star: baseline no-mutant suite in one worker, pass1/pass2 seconds: test 13.5/12.6, run 12.8/22.6, worker 23.4/23.5

### Findings beyond the disagreement count

**1. (a1) is not only slow; it is incorrect on DRF.**
- With `nextitem=None` for every test, pytest tears down and re-creates every session fixture around every test.
  pytest-django's `django_db_setup` calls `_disable_migrations()` each time, because DRF's addopts include
  `--no-migrations`. That function defines `class MigrateSilentCommand(migrate.Command)` and assigns it back to
  `migrate.Command` (`pytest_django/fixtures.py`).
- Every re-setup subclasses the previous subclass. After about 930 set-ups, `super().handle()` chains overflow the
  stack, and every test that touches the database fails with `RecursionError`.
- One no-mutant pass under (a1) fails 144 tests, and a second pass fails 1,065. So VER-7a flags 921 tests as
  non-re-runnable, and 13 of the 20 sampled mutants are routed fresh. Coverage mode under (a1) fails 143 tests.
- It is also **81× slower** than (a2): 242 s against 3.0 s for the harness's no-mutant suite, against 6.0 s for plain
  `pytest`.

**2. (a2), PERF-1 as written, hits the same wall, just later.** One warm worker ran repeated no-mutant "mutant runs"
of a single database test, `tests/test_generics.py::TestRootView::test_get_root_view`
(`scratch/probe/boundary_probe.py`):

| | runs | first failure | time |
|---|---|---|---|
| (a2): session torn down at each boundary | 925 | `RecursionError` at boundary 920 | 294.5 s |
| (a3): session kept | 1,500 | none | 9.4 s |

DRF has 1,183 covered body mutants. A full run in one (a2) worker would cross that boundary. From then on every
database-test kill fails confirmation, so VER-10 would recycle and escalate its way through. That's correct, but at
fresh-path cost. Within the 250-mutant sample, no (a2) worker reached that boundary.

**3. (a3) is correct here and the cheapest lifetime.** Its verdicts are identical to (a2)'s and to (c)'s on all three
projects. On DRF:

| DRF | (a2) | (a3) | ratio |
|---|---|---|---|
| warm cost per mutant, mean | 585 ms | 101 ms | 5.8× |
| warm cost per mutant, median | 550 ms | 53 ms | |
| VER-3 in-process confirmation, per kill | 270 ms | 6 ms | 45× |

(a2) re-creates the test database at every boundary, including after the confirmation.

flask-sqlalchemy and Starlette show no (a2)/(a3) difference. They have no costly session fixtures: their only one is
`tmp_path_factory`.

**4. In (a3), session fixtures get set up under a mutant only on each fresh worker's first mutant.** That happened 4
times per pipeline: the first worker plus each recycle, for DRF's `django_db_*` and `django_test_environment`, and for
`tmp_path_factory` elsewhere. In (a2) it happened on every mutant run that needed the database (199 runs on DRF). No
verdict was affected. But under (a3) such a fixture outlives the mutant that built it. Hence the PERF-1 warm-up proposal.

**5. The previous spike's 3× dateutil harness overhead was the per-test fixture teardown.** This was re-run read-only
on that spike's clone and venv, harness suite time with no instrumentation, best of 3 on an idle machine:
- (a1): 32.7 s.
- (a2): 8.3 s, **4.0× faster**.
- plain `pytest`: 9.6 s, including about 1 s of process start.

The previous spike's harness used (a1). Under (a2)/(a3) the harness runs at plain pytest's speed.

**6. Instrumentation with no mutant active costs 1.01–1.04×**, under (a2), on all three projects, within INS-6's 1.1×.
Worker start-up rises from 1.6–2.6 s to 1.7–2.9 s.

**7. Fresh-only is cheap on these suites, so v0.5's routing rules decide the cost.**
- Running a body mutant fresh (sequential, idle machine, the first 20 sampled body mutants) costs **3.41 s** (DRF),
  **2.47 s** (fsa) and **2.61 s** (Starlette).
- A warm mutant costs a median of **52–104 ms** under (a3), 24–64× less.
- But v0.5 routes many mutants fresh. On DRF, 51 of 250 sampled body mutants go fresh (24 collection-time,
  27 non-re-runnable), plus all 30 import-time mutants. Together with null runs, fresh routes made up about 90% of the
  audited (a3) body cost. Starlette's 3 real hangs cost 67–147 s each, because each uses its whole budget twice (VER-10).
- Measured under load, the audited body cost per mutant (1.9–2.8 s) is no better than fresh-only on an idle machine.
- Re-costing DRF's (a3) fresh routes at the idle fresh-only rate gives an *estimate* of about 3.7× cheaper than
  fresh-only: 20 s warm + about 51 × 3.4 s routed + 37 s of escalations, about 230 s, against 250 × 3.41 s = 852 s. This wasn't measured
  like for like.
- The warm path's advantage grows with start-up and import cost. These suites start in 1.6–2.9 s.

**8. A per-test budget term made hangs expensive.** The first budget formula had `0.5 s × number of tests` of slack
for failing tests. That made a hanging mutant cost 130 s or more on Starlette's large covering sets, so it was replaced
by a single `3 × max(test duration) + 10 s`, because a run stops at its first failure (PERF-5 already says "slack for
failing tests"). All pipelines were re-run after that change.

### Every disagreement, explained

**flask-sqlalchemy: no disagreements anywhere.**
- (a1), (a2) and (a3) each agree with (c) on 161/161 body and 5/5 import-time mutants.
- (c) agrees with (c') on 50/50.
- Naive (b) differs only on the 5 import-time mutants, which it can't run ("no coverage" after import).

Every fixture in this suite that holds state (`app`, `db`, `app_ctx`) is function-scoped, so fixture lifetime has
nothing to act on.

**DRF: (a2) and (a3) have 0 disagreements with (c) on 250 body and 30 import-time mutants; so does (a1) on its
20-mutant subsample. (c) agrees with (c') on 50/50. Naive (b) has 14 cross-mutant state leaks; the audited lifetimes
have none.**

The 52 disagreements are all (b)'s:
- **30 import-time "no coverage".** Naive mode can't run import-time mutants.
- **8 "killed" vs (c) "unviable" or "crashed".** The mutation point runs during collection, so a fresh interpreter
  fails to collect while a warm worker sees a test fail. That's a taxonomy difference: both mean detected, so it isn't
  a score flip. v0.5's EXE-1 collection-time routing sent all of these fresh in the audited lifetimes, which then
  matched (c).
- **14 cross-mutant state leaks**, where a clean warm worker agrees with the oracle (survived). Each one is the same
  test state carried from an earlier mutant run into a later one in the same worker. Naive mode re-runs:
  - `test_lazy_hyperlinks.py::test_lazy_hyperlink_names`, 8 leaks. A module global, `str_called`, is set by a lazy
    string's `__str__` and never reset; the test asserts `not str_called` first.
  - `test_relations.py::TestRelatedFieldHTMLCutoff::test_no_settings`, 4 leaks. Sibling tests
    (`test_settings_cutoff*`) call `MonkeyPatch().setattr(relations, "api_settings", …)` from `setUp` and never
    `undo()`, so `relations.api_settings` stays patched for the rest of the process. This is also the test that makes
    DRF's fastest-first order unsafe.
  - `test_throttling.py::ThrottlingTests::test_non_time_throttle`, 1 leak. It asserts that a throttle class has no
    `called` attribute, then sets one on the class.
  - `test_decorators.py::DecoratorTestCase::test_throttle_scope`, 1 leak. A `1/day` scoped throttle writes its history
    into Django's process-wide `LocMemCache`. The only test file that calls `cache.clear()` is `test_throttling.py`.
    So the test passes on a full re-run of the suite, where `test_throttling` clears the cache in between, but fails
    when only a subset of tests is re-run, as a mutant run does.

The audited path handled all four:
- VER-7a found the first three as non-re-runnable under (a2) and (a3), plus one more: in
  `test_renderers.py::BasicRendererTests::test_expected_results`, a generator built at module import is consumed by
  the first run. That's VER-7a's own example. It routed the 27 mutants these four cover fresh.
- VER-7a could not see the fourth, because a full-suite re-run clears the cache. VER-3's in-process confirmation
  caught its effect instead: 3 escalations, all **self-poisoning** (VER-10).
  - `2cecad0337` (`throttling.py:154`) and `a9cd72b054` (`throttling.py:128`): their killers (`test_throttle_classes`,
    `test_request_throttling_multiple_throttles`) failed again with the mutant off on `assert 429 == 200`, because the
    run had left throttle history in `LocMemCache`.
  - `3ec207a72c` (`urlpatterns.py:10`): `format_suffix_patterns` registers a `drf_format_suffix_*` path converter with
    Django's process-wide converter registry. The mutant (`len(allowed) == 1` → `== 2`) registered
    `drf_format_suffix_good_ugly` with a regex that accepts only `.good`. DRF registers a name only if it isn't
    already in `get_converters()`, so the wrong converter outlived the mutant and the killer failed again with
    `Resolver404` for `test.ugly`.

  All 3 were confirmed killed fresh, which matches (c).

**Starlette: every audited disagreement was a timeout caused by OS port exhaustion, not by state. Once each timed-out
run was re-run one at a time, (a1), (a2) and (a3) agree with (c) on 250/250 body and 30/30 import-time mutants, and
(c) agrees with (c') on 50/50. Naive (b) has 9 cross-mutant state leaks; the audited lifetimes have none.**

Starlette was measured three times:

| (x) vs (c), body / import-time (flips) | (a1) | (a2) | (a3) | (b) | (c) vs (c') |
|---|---|---|---|---|---|
| 1st run, ~15 pipelines sharing the machine | 6/250 / 12/30 (5 / 11) | 5/250 / 16/30 (4 / 13) | 5/250 / 17/30 (4 / 14) | 21/250 (11) | 3/50 |
| 2nd run, 2 pipelines × pool 4 | 2/250 / 11/30 (1 / 10) | 1/250 / 11/30 (1 / 10) | 1/250 / 13/30 (1 / 12) | 18/250 (10) | 5/50 |
| every timed-out run re-run one at a time, ports drained | **0/250 / 0/30 (0 / 0)** | **0/250 / 0/30 (0 / 0)** | **0/250 / 0/30 (0 / 0)** | 17/250 (9) | **0/50** |

**The artefact.** Starlette's fresh full-suite runs are bimodal. They either finish in about 15 s or hang until the
budget runs out, at 68–71 s. In the 2nd run that was 12 of 30 import-time oracle runs and 9 of 23 VER-4 checks,
including no-mutant null runs. In the first two rows, every disagreement between an audited lifetime and (c), and
between (c) and (c'), is one side timing out where the other didn't. The one exception is the first run's suspects,
covered below.

`faulthandler_timeout` found the hang in `socket.accept()`:
- The stack goes `socket._fallback_socketpair` ← `asyncio.ProactorEventLoop._make_self_pipe` ← `anyio`'s
  `run_blocking_portal` ← `starlette.testclient._portal_factory`.
- Every `TestClient` request starts a blocking portal, which runs a **new asyncio event loop** in a thread.
- On Windows, every new loop's self-pipe is a **loopback TCP socket pair**: listen, non-blocking `connect`, blocking
  `accept`.
- One Starlette suite run leaves about 1,600 sockets in `TIME_WAIT`. Windows keeps a `TIME_WAIT` socket for 120 s and
  has 16,384 dynamic ports.
- Four suites running back-to-back exhaust the range. A loopback connect then fails asynchronously, and `accept()`
  waits forever.

The checks that isolate it:
- **Plain pytest, no harness:** 4 parallel runs, 0 hangs; 8 parallel runs, 7 hangs.
- **Hash seed:** with or without `PYTHONHASHSEED=0`, it's the same.
- **(c'), no instrumentation:** it hangs the same way.

So this is not instrumentation, state or a mutant. It's an OS-wide resource that parallel test workers share.

`phase_quiet` re-ran every timed-out run (oracle, fresh-path runs per lifetime, (c'), VER-4). Before each worker
started, it waited for the `TIME_WAIT` count to fall below 8,000. That covered 23 mutants and 9 VER-4 checks; the port
waits took 298 s.
- 20 of the 23 came back with the other side's verdict. All 9 VER-4 conversions, survived → timeout, came back
  survived.
- `c6d75ebdb6` (`status.py`, import-time) is killed in every lifetime. Its loaded oracle timed out; the quiet oracle
  kills it.
- **3 body mutants hang for real:**
  - `6c307904fa`: `middleware/base.py:162`, `== "http.response.early_hint"` → `!=`.
  - `055488edc0`: `requests.py:244`, `== "http.request"` → `!=`.
  - `92dd8e16c9`: `testclient.py:607`, `== "lifespan.startup.failed"` → `!=`.

  Each times out in every lifetime, in (c) and in (c'), every time it is run.

The suspects in the first run's (a2) and (a3) had a related cause. A full-suite null run timed out under load, and
v0.5's VER-3 cache stored that timeout as a failure, so 2 and 3 real import-time kills became *suspect*. They include
`2a7c4659ef` and `6850ca638a`: `SessionMiddleware`'s `max_age`, `assert 1229760 == 14*24*3600`. The prototype no
longer caches a timed-out null run.

**Naive (b): 17/250 body.** 9 are leaks, 6 are taxonomy and 2 are order effects. In detail:
- **8 leaks, one bug: `test_convertors.py::test_datetime_convertor[trio]`**, failing on
  `Unknown path convertor 'datetime'`.
  - The module fixture `refresh_convertor_types` copies `convertors.CONVERTOR_TYPES` and, at module teardown,
    **rebinds** the name to the copy. `starlette/routing.py` imported the original dict by name
    (`from starlette.convertors import CONVERTOR_TYPES`).
  - Once any test of that module has run and the module has been torn down without the datetime test first
    registering into the original dict, `register_url_convertor` writes into the copy, which routing never reads. The
    test then fails for the rest of the process.
  - In suite order the datetime test is the module's first test, so it registers before any teardown. That is why
    VER-7a's two full passes in suite order can't see it, and it's the same bug that makes fastest-first unsafe
    (VER-7b).
  - Naive mode skips the order check and runs fastest-first across consecutive mutants, so it hits the bug on 8
    unrelated mutants (`responses.py`, `routing.py`, `testclient.py`).
  - One of them, `684b5ad342`, was labelled "unexplained" only because its clean-warm-worker run hit the port hang.
- **1 leak, `9135b11f79`** (`cors.py:124`). An unclosed `SpooledTemporaryFile` from an earlier mutant's multipart test
  was garbage-collected during `test_cors_allow_all[trio]`. pytest's unraisable-exception check then failed that test
  with `PytestUnraisableExceptionWarning`. That's garbage left by an earlier run, attributed to whichever test is
  running when the GC fires.
- **6 "killed" vs (c) "unviable".** These are collection-time points; EXE-1 routed them fresh in every audited
  lifetime. This is the same taxonomy difference as DRF's.
- **2 "killed" vs (c) "timeout"**, `6c307904fa` and `055488edc0`. Naive's fastest-first order reaches a failing test
  before the test that hangs. Both verdicts mean detected, so they don't count as flips.

The 9 flips are the 9 leaks.

### What each v0.5 rule caught, and what it cost

Costs are worker-seconds from `results/*/audited-*.json`. Starlette figures are from its 2nd run.

| Rule | What it caught | What it missed or got wrong | Cost |
|---|---|---|---|
| **VER-7a** re-runnability (suite twice, one worker) | **DRF: 4 tests**, under both (a2) and (a3). Their state: a module global (`str_called`); `relations.api_settings` monkeypatched and never undone; a `called` attribute set on a throttle class; a module-level generator consumed by the first run. It routed the 27 mutants they cover fresh, which prevented 13 of naive's 14 DRF leaks. fsa and Starlette: 0 tests. | **Subset- and order-dependent re-runnability.** DRF's throttle test passes on a full re-run, because `test_throttling` clears the cache in between, but fails on a subset re-run. Starlette's datetime-convertor test passes in suite order but fails after any sibling test's module teardown. Under (a1) it flags 921 DRF tests: that is the lifetime breaking the suite, not the tests. | One extra no-mutant pass per lifetime, at suite time: DRF 2.9 s, fsa 2.5 s, Starlette 22.6 s. Then fresh runs for the routed mutants: DRF 27 × 10.4 s = 282 s, **28% of the (a2) pipeline**. |
| **VER-7b** order safety (fastest-first, no mutant) | **Unsafe in 2 of 3 projects.** DRF: `test_no_settings` fails after `test_settings_cutoff*` leaves `api_settings` patched. Starlette: `test_datetime_convertor` fails after its module is torn down. Every audited lifetime fell back to suite order, and none showed an order effect. Naive mode skipped the check, and 8 of Starlette's 9 naive leaks are this bug. | n/a | One fresh no-mutant suite run per lifetime, plus the cost of falling back to suite order: stop-at-first-kill finds kills later. That cost wasn't measured separately. |
| **VER-3, warm** (killer re-run with mutant off, after the boundary) | **DRF: 3 self-poisoning kills** in (a2) and in (a3). The mutant left throttle history in `LocMemCache` (×2), or a wrong `drf_format_suffix_*` converter in Django's converter registry (×1). All 3 were escalated and confirmed killed fresh. fsa and Starlette: 0. | Nothing observed. But a **finalizer that fires during garbage collection**, like naive mode's Starlette `SpooledTemporaryFile` leak, would pass this check: the garbage is already collected when the killer is re-run, so a false kill would be confirmed. | Per confirmed kill: **(a3) about 6 ms** (DRF 0.8 s over 135 kills); **(a2) 270 ms** (DRF 36.4 s over 135 kills), because each confirmation re-creates the session DB after the boundary. fsa and Starlette: 10–17 ms. Each escalation: 11–13 s. |
| **VER-3, fresh** (same-order null run, cached) | No real rejections: 0 of 31 (DRF), 4 (fsa) and 7 (Starlette) fresh kills. | **Caching a timed-out null run** turned 2–3 real import-time kills into *suspect* in Starlette's 1st run. Fixed in the prototype: a timeout is retried with 3× the budget and never cached. | DRF 23 null runs, 167–180 s per lifetime, 17% of the (a2) pipeline. fsa 1 run, 18–25 s. Starlette 4–5 runs, 35–46 s. |
| **EXE-1** collection-time routing | Body points reached during collection: **DRF 112 of 1,183 covered (9.5%)**, Starlette 61 of 792 (7.7%), fsa 0. Sampled and routed fresh: DRF 24, Starlette 19. They gave 8 DRF and 6 Starlette verdicts that are *unviable* or *crashed* where a warm run says *killed*, matching (c) every time. | n/a | DRF 24 × 10.4 s = 249 s per lifetime. Starlette 19 runs, 127–337 s. |
| **VER-1** *killed (collection)* | 0 occurrences. No sampled mutant changed the collected test set without breaking collection. | n/a | A set comparison. |
| **VER-4** sampled survivors | Nothing real. DRF 0 of 27 checked; fsa 0 of 11; Starlette 9 of 23 "survived → timeout", **all port-exhaustion artefacts** that came back survived when re-run one at a time. | Its conversions are only as good as its budget and environment. A timeout counts as a detection, so contention turned 9 survivors into false kills. | DRF 256 worker-s (26% of the (a2) pipeline); fsa 129 s (54%); Starlette 849 s (77%). |
| **PERF-5** budgets from the harness's own runs | Warm timeouts: 3 real hangs in Starlette, the same 3 in every lifetime. With the `+3 × max` slack and no per-test multiplier, hangs cost 67–147 s, warm plus fresh, instead of 130 s or more per run. | The budget can't account for an OS-level stall (port exhaustion). One (a3) warm run of `966ff361b4` hung while the other pipeline was running full suites; VER-10's escalation corrected it. | n/a |
| **VER-10** escalate and recycle | DRF: 3 confirm-failed → fresh, all killed. Starlette: 3 timeouts per lifetime, plus 1 extra in (a3) that came back survived. Recycles: DRF 3, Starlette 3–4. | n/a | DRF about 12 s per escalation. Starlette 35–147 s, because a hang uses its whole budget twice: warm, then fresh. |

### Instrumentation failures (COV-1)

| | drf | fsa | star |
|---|---|---|---|
| Modules mapped / instrumented at startup / imported later | 73 / 65 / 3 | 10 / 10 / 0 | 36 / 36 / 0 |
| Mapping or compile errors, duplicate ids | 0 | 0 | 0 |
| Modules that bypassed the overlay | 0 | 0 | 0 |
| Collection errors in the instrumented baseline | 0 | 0 | 0 |
| Points skipped (COV-3) | 0 | 0 | 0 |
| (c') splice errors (final) | 0 | 0 | 0 |
| (c) vs (c') disagreements that are instrumenter bugs | 0/50 | 0/50 | 0/50 (see Starlette) |
| Coverage-mode misclassifications | **143 tests fail in (a1) coverage mode** | 0 | 0 |

- The 5 DRF modules that were mapped but never imported are `rest_framework.authtoken.migrations.*`. DRF's addopts
  include `--no-migrations`, so they are never imported. Their mutants are *no coverage*, not failures. The 3 modules
  imported later, `rest_framework.management.commands.*`, are imported by a test and were instrumented then.
- **DRF's (a1) coverage run is a misclassification source.** Run per test (`nextitem=None`), the coverage run itself
  hits pytest-django's `RecursionError` (see Results). 143 tests fail in it, and their reach would be recorded as
  "failing test, no coverage". The spike's coverage is the union of the (a1) and (a2) coverage runs. Under (a2) DRF
  coverage takes 6.4 s, with 0 failures, against 360 s under (a1). **Coverage must run under the same fixture lifetime
  as the warm workers.**
- No instrumenter fix was needed. The fixes went into the (c') splicer, which isn't the instrumenter, and all landed
  before (c') ran. There were three bugs:
  - an extra `)` when rewriting `x is None` → `not x`;
  - `and`/`or` swaps that changed precedence, fixed by parenthesizing;
  - nested same-operator BoolOps (`a and b and c`) that compared unequal to the instrumenter's AST, fixed by flattening
    before comparison.

## Proposed requirement changes

These are proposals; the requirements doc was not edited.

| Req | Change |
|---|---|
| **PERF-1** | Replace the second sentence with: "Within one mutant's run, module-, class- and package-scoped fixtures stay alive between consecutive tests and are torn down at the mutant boundary. **Session-scoped fixtures live as long as the warm worker:** they are not torn down at a mutant boundary, only when the worker is recycled or exits. Running each test as if it were the last (`nextitem=None`), or tearing session fixtures down at every mutant boundary, is not allowed by default: real session fixtures are not idempotent. pytest-django re-subclasses `migrate.Command` at each `django_db_setup` until the suite fails with `RecursionError`, after about 920 set-ups." Evidence: DRF (a1) breaks 144 tests in a single suite pass, and 921 tests become non-re-runnable. (a2) breaks after about 920 mutant boundaries; (a3) ran 1,500 with 0 failures. Per warm mutant, (a2) costs 5.8× (a3) on DRF. |
| **PERF-1** (new sentence) | "A warm worker sets up session-scoped fixtures with **no mutant active** before its first mutant, for example by running one no-mutant test per session fixture. A session-scoped fixture first set up while a mutant is active marks the worker for recycling after that mutant, and the event is reported (VER-9)." Evidence: in (a3), the first mutant of each fresh worker set up DRF's database fixtures under that mutant (4 times per pipeline). No verdict was affected here, but under (a3) that state outlives the mutant. |
| **PERF-2** (or COV) | "Coverage is recorded under the same fixture lifetime as the warm workers." Evidence: DRF's (a1) coverage run took 360 s with 143 tests failing. Their reach would have been lost. Under (a2) it took 6.4 s with 0 failures. |
| **VER-7** | Add: "Re-runnability and order safety are checked on full-suite passes, so they cannot see state that a *later* test cleans up (e.g. a cache cleared by another module's `setUp`) or that only a *subset* run exposes. VER-3's in-process confirmation is the backstop and is never sampled or switched off. A killing test that self-poisons (VER-10) twice in one run is treated as non-re-runnable from then on: its covered mutants go to the fresh path." Evidence: DRF's `LocMemCache` throttle state and Starlette's convertor-registry teardown both got past VER-7a. VER-3 caught the first; suite order avoided the second. |
| **VER-3** | Add: "A no-mutant confirmation run that times out is not a failure. It is retried with a larger budget and at reduced parallelism, and it is never cached. If it still cannot finish, the kill is *suspect* and is re-run later." Evidence: Starlette's 1st run, where a cached null-run timeout made 2–3 real kills *suspect*. |
| **PERF-1** / **VER-3** (boundary GC) | Add: "At every mutant boundary the warm worker runs `gc.collect()`, so finalizers of objects created under one mutant fire inside that mutant's boundary, not in a later mutant's test. Unraisable exceptions raised there are reported against the mutant that created them, never counted as a kill." Evidence: naive mode's Starlette leak `9135b11f79`, where an unclosed `SpooledTemporaryFile` failed a later CORS test through pytest's unraisable-exception check. VER-3's re-run can't catch that: by then the garbage is gone. The cost of a boundary `gc.collect()` wasn't measured. |
| **VER-8** | Raise to **M** and make it concrete: "A *timeout* (from any path, VER-4 included) is re-confirmed in a fresh worker started only once the platform's resource monitors are below their thresholds (PERF-5), before it counts as detected. The confirming run records a stack dump (`faulthandler`) when it hits the budget." Evidence: 20 of Starlette's 23 timeout disagreements and all 9 VER-4 conversions were port-exhaustion hangs, and a timeout counts toward the score. |
| **PERF-5** | Add: "Contention includes **OS-wide resources**, not only CPU. Worker parallelism is capped by a resource monitor, not only by core count: on Windows, the ephemeral port range and loopback sockets in `TIME_WAIT` (each asyncio event loop's self-pipe is a loopback TCP socket pair). A worker whose stack dump shows a known environment stall (e.g. `socket.accept` in `_fallback_socketpair`) is reported as *tool error (environment)*, not *timeout*." Evidence: one Starlette suite leaves about 1,600 `TIME_WAIT` sockets. Four suites back-to-back exhaust 16,384 ports; 8 parallel plain-pytest runs hang 7 times in 8. |
| **VER-4** | Default **sample** stays, but its conversions to *timeout* go through VER-8 before they are reported. Consider a fixed-size sample (e.g. 20 survivors, with the estimate and its interval reported, AI-21) instead of a proportion. Evidence: 61 checks across three projects produced 0 real conversions, at 26–77% of the audited pipeline's cost. The previous spike found 1 real conversion (a random test) in 247 survivors. |
| **EXE-1** | No change to the rule. Its default, audited warm switching, extends to suites with long-lived fixtures, given PERF-1 as proposed. Add the evidence: 7.7% (Starlette) and 9.5% (DRF) of covered body points run during collection. Their fresh verdicts (*unviable*, *crashed*) differ from what a warm run reports (*killed*) in 14 sampled cases. |
| **VER-9** | Add to the trust report: session fixtures set up under a mutant and the recycles they caused; self-poisoning counts per killing test; timeouts re-confirmed under VER-8, and how many reverted; environment stalls (PERF-5). |
| **EXE-7** | Add: "A worker's environment includes its share of OS-wide resources (ephemeral ports, file handles)". This points to PERF-5's monitor. |

## Still unanswered

- **Heavier custom session fixtures.** DRF's session state is pytest-django's: an in-memory SQLite test database,
  with per-test transactions. A suite whose own session fixture builds stateful objects *from the code under test*
  hasn't been measured. Examples: a session-scoped SQLAlchemy engine with a schema created from mutated models, or an
  app factory. That is where (a3)'s "session fixture set up under a mutant" risk would bite. flask-sqlalchemy's
  fixtures are all function-scoped, so it didn't exercise this.
- **Whether the proposed warm-up removes that risk in practice**, and what recycling on a session set-up under a
  mutant costs on a suite where many session fixtures are lazy. The prototype logs the event but doesn't act on it.
- **Linux and macOS.** Everything here ran on Windows 11 with CPython 3.13.1. WSL has only the docker-desktop distro,
  and the ground rules exclude Docker and Linux setup. The port exhaustion is Windows-specific: POSIX
  `socketpair()` is an `AF_UNIX` pair that uses no ports. Whether Linux has its own OS-resource stall under parallel
  workers is untested. The (a1)/(a2) breakage is platform-independent: it's pytest-django's behaviour.
- **Starlette under (a1)/(a2)/(a3) at a higher pool size, with a port monitor.** The spike re-ran timeouts one at a
  time instead of building PERF-5's resource monitor, so the throughput a monitor would allow is unmeasured.
- **What VER-7b's fallback to suite order costs.** Both Django and Starlette fell back, and the cost of finding kills
  later in suite order wasn't separated out.
- **VER-4's yield on suites with real survivor misclassification.** None appeared here, so its cost/benefit stays
  unestablished.
- **Out of scope, observations only.**
  - The fork accelerator, `__code__` swapping (INS-6), `sys.monitoring` coverage, xdist: no observations beyond the
    previous spike's.
  - Subprocess propagation (EXE-6): no test in the three projects spawns an interpreter, so nothing was deselected.

## How to run

```sh
# scratch: clones/{drf,flask-sqlalchemy,starlette} at the pinned tags (core.autocrlf=false), venv-{drf,fsa,star}
# with each project's test dependencies (see Setup). The supervisor runs on any Python >= 3.13.
S=<scratch dir>
R="python -u run_stateful.py --scratch $S --project star"   # or drf / fsa
$R --phase map,baseline,coverage2,sample        # mutation map, VER-7 passes, coverage, seeded sample
$R --phase audited --lifetime test              # (a1)   (drf: add --limit 20)
$R --phase audited --lifetime run               # (a2)
$R --phase audited --lifetime worker            # (a3)
$R --phase naive,oracle,cprime,ver4,analyze     # (b), (c), (c'), VER-4, explanation runs
$R --phase quiet                                # re-run every timeout one at a time, ports drained
$R --phase timing,freshseq                      # idle machine: suite times (best of 3), fresh-only cost
python report.py > tables.md; python details.py star   # tables; every disagreement with its explanation runs
```

Every phase records the clone's tree hash before and after (`results/<p>/treehash.log`). Results are in
`results/<p>/*.json`. `results/dateutil/timing-lite.json` is the previous spike's dateutil clone, timed read-only.
