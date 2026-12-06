# PROTOTYPE: lysis session-fixtures spike (5 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/session-fixtures-2026-12-05`; main keeps only the validated decisions (via the requirements doc, after
> review). Like the previous spikes, this is a runnable harness that writes every intermediate result to
> `results/<project>/`, not an HTML walkthrough or UI variants. It starts from the stateful-suites prototype
> (`spike/stateful-suites-2026-12-04`).

## The question

The stateful-suites spike made session-scoped fixtures live as long as the warm worker (PERF-1 v0.6, lifetime
(a3)). It added a warm-up with no mutant active, and a recycle when a session fixture is first set up under a
mutant. It left one gap open: **suites whose session-scoped fixtures are built *by the code under test*.**

**Does PERF-1 v0.6 still give verdicts that agree with a fresh-interpreter oracle there, and at what cost?** In
particular:
- Do mutation points that run during session-fixture set-up need routing to the fresh-import path, as EXE-1 already
  does for collection-time code?
- Or are warm-up plus recycle enough?

Secondary questions:
- Do VER-8 and PERF-5 remove false timeouts at useful parallelism?
- What do the boundary `gc.collect()` and VER-7b's fallback to suite order cost?

## Verdict

**Warm-up plus recycle is enough. Session-set-up mutation points do not need routing to the fresh-import path. But
v0.6's recycle trigger is far too broad, and VER-8 needs a CPU gate.**

The evidence comes from three suites whose session fixtures are built by the code under test, all on Windows:
django-oauth-toolkit (its migrations run in `django_db_setup`), pint (a session `UnitRegistry`) and connexion (16
session-scoped app factories).

- **Agreement with the oracle.** Across 685 mutants, 118 of them in session set-up, v0.6 (a3) agreed with the
  fresh-interpreter oracle on every mutant but one, once every timeout was re-run one at a time. The exception is an
  oracle artefact: an order-unsafe test that fails with no mutant in the oracle's own subset.
- **No leaks or flips.** There were 0 session-set-up leaks and 0 killed↔survived flips, in every variant, a3raw
  included. The bar for changing the default was more than a small fraction, so the default stays.
- **Routing.** Routing session-set-up points fresh (a3route) changed no verdict and cost 1.1–1.7× on those mutants.
- **State built under a mutant was common.** conn ran 124 session set-ups under a mutant; pint, with a warm-up that
  missed its registry, ran 48. It caused 23 self-poisonings in a3: cached fixture set-up errors, poisoned registry
  caches, and lazily built middleware. VER-3 caught all 23, and the fresh run confirmed 22 of them (the other is the
  oracle artefact). VER-3 is the backstop.

**Three v0.6 rules need changing** (proposals below):
- **Recycle trigger.** v0.6 recycles whenever a session fixture is *set up* under a mutant. That fired on 109 of
  conn's 200 body mutants, 96 of which never ran during any session set-up. The trigger should be "the mutant was
  activated in a session fixture's set-up, or that set-up raised" (13 in conn).
- **Warm-up selection.** The warm-up must choose tests that actually set each fixture up; skipped tests don't. It
  must also always come with the recycle: without it, recycles cascade (dot: 43 recycles and 22 false timeouts per
  50 mutants).
- **VER-8.** Its port gate does not see CPU saturation; it confirmed 19 false timeouts. And a worker that crashes
  while writing its `faulthandler` dump must count as a timeout, not a crash.

**Two gaps remain**, with no verdict change observed in either:
- state built *lazily during a test* and kept in a session-scoped object, which neither attribution nor the recycle
  sees;
- survivors that leave session state behind.

**Secondary questions.**
- **VER-8 and PERF-5.** Yes, on an otherwise idle machine. On Starlette at pool sizes 1–8, the final verdicts agreed
  with the oracle in every configuration. VER-8 reverted all 3 false timeouts, all at pool 4 with the monitor off. The
  monitor prevented them in the first place, at a cost of 15–24 % wall time. Throughput stopped improving after pool 4.
  Under CPU saturation from other processes, though, VER-8's port-only gate failed (above).
- **Boundary gc.** It costs 42–74 ms per boundary on an idle machine, 7–11× a fast mutant's boundary without it. It
  changed no verdict, and caught 4 finalizer warnings in Starlette. Freezing the warm heap once after the warm-up
  (`gc.freeze()`) cuts it to 0.1–0.3 ms, and it still caught the same 4 warnings.
- **Inline guards** with no mutant active cost 1.00–1.05× on an idle machine.
- **VER-7b.** The fallback to suite order needs 1.9–5.6× as many tests per kill, with 0 verdicts differing.

## Setup

**Machine.** Windows 11 Pro (22 logical CPUs, 64 GB), CPython 3.13.1, one uv venv per project in scratch with that
project's test dependencies only (pytest 9.2.0; connexion pinned to pytest 8.4.2 + pytest-asyncio 0.18.3, which its
suite needs). Everything ran from clones outside the repository, each pinned to a tag. Every phase checks a tree hash of
the clone before and after (`results/<project>/treehash.log`); **all were unchanged**. The supervisor and workers run
with `-B` / `PYTHONDONTWRITEBYTECODE`, `-p no:cacheprovider`, `TEMP`/`TMP` and every test database in scratch,
SQLite in-memory backends only, no network, no Docker.

| key | project (tag) | what builds session state from the code under test | suite (harness, idle) | order safe (VER-7b) | non-re-runnable (VER-7a) |
|---|---|---|---|---|---|
| **dot** | django-oauth-toolkit 3.4.2 (Django 5.2, pytest-django 4.14) | `django_db_setup` runs the project's migrations (13 body + 48 import-time points) | 12.3 s | yes | 0 |
| **pint** | pint 0.26.2 | session `sess_registry` = `pint.UnitRegistry()`: definition parsing, registry build (291 body points) | 33.3 s | **no** (6 tests) | 4 |
| **conn** | connexion 3.3.0 (Flask 3.1, Starlette 1.10) | 16 session-scoped app factories (`simple_app`, `schema_app`, …) build connexion apps from specs, parametrized over `spec` × `app_class` (32 body points) | 15.6 s | yes | 0 |
| star | Starlette 1.10.0 (previous pin, seed, sample) | none (0 body points) — used for VER-8/PERF-5 pool sizes and the gc rerun | 24.5 s (previous spike) | no | 0 |
| fsa | flask-sqlalchemy 3.1.1 (previous pin, seed, sample) | none — used for the VER-7b cost | — | yes | 0 |

**Swapped out, and why.**
- **django-guardian 3.5.2** (the first Django candidate): its session set-up runs package code, but none with a
  mutable operator. `create_anonymous_user` and `clear_ct_cache` have no mutation points, so 0 body points (2
  import-time migration constants) run during session set-up. Its map, baseline and strata stay in
  `results/guardian/` as evidence. Replaced by **django-oauth-toolkit**, whose `django_db_setup` runs 13 body points
  (settings, models, generators, migrations).
- **tortoise-orm** (the session-engine candidate): its database fixture is module-scoped, and its session fixtures run
  no package code. Replaced by **connexion** (app factories), and **pint** covers the registry case.

Test selection changes (all outside the clones, via pytest arguments):
- dot: `--ignore=tests/e2e`, one Windows-failing device-flow test deselected.
- pint: `-p no:benchmark`, benchmarks ignored.
- conn: `test_remote_api` (network) and three Windows file-URI failures deselected.
- guardian ran with a settings shim (MD5 hasher) on the scratch path.
- Three projects read their own version through `importlib.metadata`, so each venv has a metadata-only dist-info
  shim; nothing is installed from the clone.

**What the prototype implements (v0.6 rules).** On top of the previous prototype (schemata with inline guards, import
overlay, warm workers, VER-3/5/10 escalation, VER-7a/b, EXE-1 routing):
- **PERF-1 warm-up**: before its first mutant, each warm worker runs, with no mutant active, a greedy cover of the
  fastest baseline tests that set up every session-scoped fixture.
- **PERF-1 recycle**: a session-scoped fixture set up while a mutant is active (`pytest_fixture_setup`) recycles the
  worker after that mutant; the event is logged.
- **Boundary `gc.collect()`** with `sys.unraisablehook` swapped: unraisables are attributed to the mutant and never
  count as kills.
- **VER-8**: every timeout is re-run in a fresh worker started once the PERF-5 monitor is below threshold, with a
  `faulthandler` dump at the budget.
- **PERF-5 monitor**: loopback `TIME_WAIT` (netstat, 1 s) against the dynamic port range (16,384). A job reserves its
  estimated sockets (per-test rate × tests); jobs wait above 50 % of the range, VER-8 waits for 25 %. A dump showing a
  known stall (`_fallback_socketpair`, `_make_self_pipe`) is *tool error (environment)*.
- **Coverage attribution per fixture**: a `pytest_fixture_setup` wrapper and a finalizer registered after set-up (so
  it runs first at teardown) bracket each fixture's set-up and teardown; `pytest_fixture_post_finalizer` closes the
  teardown window. A hit is charged to the innermost open fixture window, else to the test call. Dynamic dependencies
  (`getfixturevalue`, e.g. pytest-django's `_django_setup_unittest` → `django_db_setup`) are captured as nested set-up
  edges.

**Added during the spike** (each because the evidence forced it; each is a proposal below):
- **Narrowed VER-7a for pint.** VER-7a as written routes every mutant covered by a non-re-runnable test to the fresh
  path. pint's 4 non-re-runnable tests each cover 81–92 of the 200 sampled body mutants, so VER-7a routed all 80
  session-set-up mutants and 20 others fresh, which would have answered nothing. The narrowed rule removes
  non-re-runnable tests from warm covering sets; a mutant goes fresh only if no other test covers it, and a warm
  *survivor* whose dropped tests reach its point is escalated ("nonrerun-coverage").
- **A quiet re-run phase.** See finding 6: VER-8's port gate does not see CPU saturation.
- **Crash during the `faulthandler` dump counts as a timeout.** See finding 6.
- **Warm-up selection fix.** The first warm-up chose, for pint's `sess_registry`, skipped numpy tests (0.7 ms, nothing
  reached): a skipped test has the fixture in its closure but never sets it up. Only tests that ran count now. The
  flawed run is kept as `results/pint/audited-a3-misswarm.json`; it is effectively "v0.6 with a warm-up that misses
  the fixture that matters".
- **`gc.freeze()` after the warm-up** (`--phase gcfreeze`, `naive --freeze`), after the idle gc timing showed the
  boundary collect costing 7–11× a fast mutant's boundary (finding 7).
- Worker start-up budget raised from 60 s to 180 s, and three start attempts for a warm worker, after CPU saturation
  stretched interpreter start-up to 60 s+ (finding 6).

## Method

1. **Map and baseline** per project: mutation map, coverage with fixture attribution (under a2, as PERF-2 v0.6 asks),
   two full passes per lifetime (VER-7a, timings, loopback-socket rate), a fastest-first pass (VER-7b).
2. **Strata** per covered body point: *reached during collection* (excluded, EXE-1 routes them), *session set-up*
   (charged to a session fixture's set-up window), split into *only there* and *also in tests*; *session teardown*;
   *other*. Import-time points are their own stratum.
3. **Sample**, stratified, fixed seed: all session-set-up points up to 80, other body points to ~200 body mutants,
   ≤30 import-time.
4. **Variants** per mutant (`run_session.py` `VARIANTS`):

   | variant | session lifetime | warm-up | recycle on session set-up | boundary gc | session-set-up points |
   |---|---|---|---|---|---|
   | a3raw | worker | – | – | – | warm |
   | a3nowarm | worker | – | ✓ | ✓ | warm |
   | **a3 (v0.6)** | worker | ✓ | ✓ | ✓ | warm |
   | a3route | worker | ✓ | ✓ | ✓ | **fresh** |
   | a2 | torn down at each boundary | – | – | ✓ | warm |

   All variants keep VER-3 (killer re-run with the mutant off, in-process), VER-5/10 escalation, VER-7a/b, VER-8 and
   the PERF-5 monitor. Fresh-routed results (import-time, collection-time, non-re-runnable) involve no warm state; they
   are computed once in a3raw and shared. a3nowarm ran on a seeded 50-mutant subset, and pint's a2 on a seeded
   100-mutant subset, to bound the runs.
5. **Oracle (c)**: each mutant in a fresh interpreter, its covering tests in suite order (import-time: the full suite),
   instrumented, pool 4, VER-8. **(c')**: 30 mutants per project weighted to session set-up, plain source spliced into a
   disposable copy of the project in scratch (no overlay, no guards), copies hash-checked before and after.
6. **Quiet re-runs**: every timeout or environment error left in (c) or in any variant (and every crash inside a VER-8
   confirmation) re-run fresh, one at a time, once total CPU is below 60 %. Both results are kept.
7. **Analysis**: every remaining disagreement with (c) is re-run: (c) again, a no-mutant run in the same order, (d) a
   fresh run in warm order, and a clean warm worker with and without warm-up. It is then labelled.

**Load caveat.** To keep the spike bounded, the three projects' pipelines ran concurrently, with up to ~20 pytest
workers on 22 logical CPUs. CPU was saturated for hours. Verdicts are unaffected after the quiet re-runs, but
**every cost below is under load**, except the timing phase, the `gc.freeze()` measurement and the Starlette pool
table, which ran on an idle machine. Compare costs within a row, not with the previous spike.

## Results

### Strata

Body points "run during session-fixture set-up" include points also reached during collection: dot 7 of 13, pint 90
of 291, conn 0 of 32. Those 97 are excluded from the sample, because EXE-1 already routes them, which leaves dot 6
and conn 32 sampleable session-set-up points (all sampled) and pint 201 (80 sampled). **No body point runs *only* in a
session set-up, in any project**: every one is also activated by tests, which is the dangerous case, because a warm
worker that builds the fixture under the mutant then tests the mutant against state it built itself. No body point runs
during a session teardown.

|  | dot | pint | conn | guardian (dropped) |
|---|---|---|---|---|
| Mutant population | 650 | 1622 | 507 | 349 |
| Covered body points | 525 | 1047 | 413 | 325 |
| Body points reached during collection (EXE-1) | 13 | 114 | 4 | 2 |
| Body points run during session-fixture set-up | 13 | 291 | 32 | 0 |
| ... only there | 0 | 0 | 0 | 0 |
| ... and also in tests | 13 | 291 | 32 | 0 |
| Body points run during session-fixture teardown | 0 | 0 | 0 | 0 |
| Import-time points run during session set-up | 48 | 0 | 0 | 2 |
| Sample (seed) | 6 sess + 194 other + 30 import-time (20261210) | 80 sess + 120 other + 25 import-time (20261208) | 32 sess + 168 other + 30 import-time (20261209) | (swapped out) |

### Per project, per variant

(a) vs (c) counts disagreements with the oracle after the quiet re-runs. *Leaks* are disagreements labelled as
session-set-up effects or cross-mutant state. a3nowarm ran on a seeded 50-mutant subset, pint's a2 on a seeded
100-mutant subset. Costs are under load (see Method).

| dot | a3raw | a3nowarm | a3 | a3route | a2 |
|---|---|---|---|---|---|
| (a) vs (c), session-set-up body | 0/6 (flips 0, leaks 0) | 0/1 (flips 0, leaks 0) | 0/6 (flips 0, leaks 0) | 0/6 (flips 0, leaks 0) | 0/6 (flips 0, leaks 0) |
| (a) vs (c), other body | 0/194 (flips 0, leaks 0) | 0/42 (flips 0, leaks 0) | 0/194 (flips 0, leaks 0) | 0/194 (flips 0, leaks 0) | 0/194 (flips 0, leaks 0) |
| (a) vs (c), import-time | 0/30 (flips 0, leaks 0) | 0/7 (flips 0, leaks 0) | 0/30 (flips 0, leaks 0) | 0/30 (flips 0, leaks 0) | 0/30 (flips 0, leaks 0) |
| warm / escalated / fresh-routed mutants | 198 / 2 / 30 | 21 / 22 / 7 | 198 / 2 / 30 | 194 / 0 / 36 | 198 / 2 / 30 |
| Escalations by reason | not-activated 2 | timeout 22 | not-activated 2 | 0 | not-activated 2 |
| Routed fresh | import-time 30 | import-time 7 | import-time 30 | import-time 30, session-setup 6 | import-time 30 |
| Warm *not activated* (of which session-set-up) | 2 (2) | 0 (0) | 2 (2) | 0 (0) | 2 (2) |
| Runs that set up a session fixture under a mutant | 4 | 21 | 0 | 0 | 200 |
| Recycles by reason | 0 | session-setup 21, timeout 22 | 0 | 0 | 0 |
| Warm workers started / warm-ups (mean cost) | 1 / 0 (-) | 45 / 0 (-) | 1 / 1 (29.8 s) | 1 / 1 (13.9 s) | 1 / 0 (-) |
| Cost/mutant warm, mean (median) | 1106 ms (156 ms) | 15894 ms (12857 ms) | 2903 ms (902 ms) | 922 ms (317 ms) | 3320 ms (1269 ms) |
| Cost/mutant escalated, mean | 47.8 s | 83.6 s | 197 s | - | 242 s |
| Cost/mutant fresh-routed, mean | 34.4 s | 28.4 s | 34.4 s | 46.1 s | 34.4 s |
| Boundary gc.collect(), mean / unraisables | off | 110 ms / 0 | 518 ms / 0 | 192 ms / 0 | 414 ms / 0 |
| VER-8 confirmations (reverted / confirmed / env) | 2 (2 / 0 / 0) | 0 (0 / 0 / 0) | 0 (0 / 0 / 0) | 0 (0 / 0 / 0) | 0 (0 / 0 / 0) |
| Total worker cost / wall time | 1345 s / 1550 s | 2372 s / 1181 s | 1999 s / 1028 s | 1840 s / 836 s | 2172 s / 1171 s |

| pint | a3raw | a3nowarm | a3 | a3route | a2 |
|---|---|---|---|---|---|
| (a) vs (c), session-set-up body | 0/80 (flips 0, leaks 0) | 0/16 (flips 0, leaks 0) | 0/80 (flips 0, leaks 0) | 0/80 (flips 0, leaks 0) | 0/37 (flips 0, leaks 0) |
| (a) vs (c), other body | 1/119 (flips 0, leaks 0) | 0/32 (flips 0, leaks 0) | 1/120 (flips 0, leaks 0) | 1/120 (flips 0, leaks 0) | 0/54 (flips 0, leaks 0) |
| (a) vs (c), import-time | 0/25 (flips 0, leaks 0) | 0/2 (flips 0, leaks 0) | 0/25 (flips 0, leaks 0) | 0/25 (flips 0, leaks 0) | 0/9 (flips 0, leaks 0) |
| warm / escalated / fresh-routed mutants | 163 / 35 / 26 | 44 / 3 / 3 | 163 / 36 / 26 | 112 / 7 / 106 | 79 / 11 / 10 |
| Escalations by reason | nonrerun-coverage 27, confirm-failed 7, timeout 1 | nonrerun-coverage 2, confirm-failed 1 | nonrerun-coverage 27, confirm-failed 8, timeout 1 | nonrerun-coverage 4, confirm-failed 3 | nonrerun-coverage 6, confirm-failed 5 |
| Routed fresh | import-time 25, non-rerunnable 1 | import-time 2, non-rerunnable 1 | import-time 25, non-rerunnable 1 | import-time 25, non-rerunnable 1, session-setup 80 | import-time 9, non-rerunnable 1 |
| Warm *not activated* (of which session-set-up) | 0 (0) | 0 (0) | 0 (0) | 0 (0) | 0 (0) |
| Runs that set up a session fixture under a mutant | 15 | 12 | 0 | 0 | 19 |
| Recycles by reason | confirm-failed 7, timeout 1 | confirm-failed 1, session-setup 12 | confirm-failed 8, timeout 1 | confirm-failed 3 | confirm-failed 5 |
| Warm workers started / warm-ups (mean cost) | 12 / 0 (-) | 16 / 0 (-) | 13 / 13 (0.6 s) | 7 / 7 (0.6 s) | 8 / 0 (-) |
| Cost/mutant warm, mean (median) | 10080 ms (1031 ms) | 8980 ms (2487 ms) | 7839 ms (1110 ms) | 3863 ms (1099 ms) | 7823 ms (1143 ms) |
| Cost/mutant escalated, mean | 294 s | 244 s | 267 s | 63.4 s | 212 s |
| Cost/mutant fresh-routed, mean | 137 s | 103 s | 137 s | 147 s | 133 s |
| Boundary gc.collect(), mean / unraisables | off | 100 ms / 0 | 137 ms / 0 | 84 ms / 0 | 93 ms / 0 |
| VER-8 confirmations (reverted / confirmed / env) | 8 (3 / 5 / 0) | 0 (0 / 0 / 0) | 1 (0 / 1 / 0) | 1 (0 / 1 / 0) | 0 (0 / 0 / 0) |
| Total worker cost / wall time | 15499 s / 5986 s | 1438 s / 472 s | 14428 s / 3579 s | 16503 s / 3593 s | 4273 s / 1078 s |

| conn | a3raw | a3nowarm | a3 | a3route | a2 |
|---|---|---|---|---|---|
| (a) vs (c), session-set-up body | 0/32 (flips 0, leaks 0) | 0/8 (flips 0, leaks 0) | 0/32 (flips 0, leaks 0) | 0/32 (flips 0, leaks 0) | 0/32 (flips 0, leaks 0) |
| (a) vs (c), other body | 0/168 (flips 0, leaks 0) | 0/40 (flips 0, leaks 0) | 0/168 (flips 0, leaks 0) | 0/168 (flips 0, leaks 0) | 0/168 (flips 0, leaks 0) |
| (a) vs (c), import-time | 0/30 (flips 0, leaks 0) | 0/2 (flips 0, leaks 0) | 0/30 (flips 0, leaks 0) | 0/30 (flips 0, leaks 0) | 0/30 (flips 0, leaks 0) |
| warm / escalated / fresh-routed mutants | 177 / 23 / 30 | 44 / 4 / 2 | 179 / 21 / 30 | 157 / 11 / 62 | 189 / 11 / 30 |
| Escalations by reason | confirm-failed 15, timeout 8 | confirm-failed 2, timeout 2 | confirm-failed 15, timeout 6 | confirm-failed 5, timeout 6 | timeout 11 |
| Routed fresh | import-time 30 | import-time 2 | import-time 30 | import-time 30, session-setup 32 | import-time 30 |
| Warm *not activated* (of which session-set-up) | 0 (0) | 0 (0) | 0 (0) | 0 (0) | 0 (0) |
| Runs that set up a session fixture under a mutant | 123 | 46 | 124 | 101 | 189 |
| Recycles by reason | confirm-failed 15, timeout 8 | confirm-failed 2, session-setup 44, timeout 2 | confirm-failed 15, session-setup 109, timeout 6 | confirm-failed 5, session-setup 96, timeout 6 | timeout 11 |
| Warm workers started / warm-ups (mean cost) | 27 / 0 (-) | 50 / 0 (-) | 132 / 132 (4.8 s) | 109 / 109 (4.5 s) | 13 / 0 (-) |
| Cost/mutant warm, mean (median) | 16196 ms (745 ms) | 28412 ms (9813 ms) | 22632 ms (13766 ms) | 14608 ms (13503 ms) | 13724 ms (910 ms) |
| Cost/mutant escalated, mean | 172 s | 196 s | 152 s | 152 s | 233 s |
| Cost/mutant fresh-routed, mean | 116 s | 126 s | 116 s | 139 s | 116 s |
| Boundary gc.collect(), mean / unraisables | off | 78 ms / 0 | 72 ms / 0 | 71 ms / 0 | 98 ms / 0 |
| VER-8 confirmations (reverted / confirmed / env) | 34 (15 / 19 / 0) | 0 (0 / 0 / 0) | 2 (2 / 0 / 0) | 1 (0 / 1 / 0) | 1 (1 / 0 / 0) |
| Total worker cost / wall time | 10300 s / 3881 s | 2286 s / 1106 s | 10713 s / 3877 s | 12613 s / 4840 s | 8629 s / 2811 s |

**Before the quiet re-runs**, every variant disagreed with (c) somewhere:

| project | first-pass disagreements per variant | after quiet re-runs | cause |
|---|---|---|---|
| dot | 8 in each full-sample variant | 0 | 8 oracle timeouts under CPU load, all confirmed by VER-8; quietly: 7 *survived*, 1 *killed*, matching every variant |
| pint | 7–8 | 1 | 7 oracle results (4 timeouts, 3 crashes in the VER-8 dump) became 6 *survived* + 1 real timeout; 4–5 audited timeouts became *survived* (1 real) |
| conn | 26–28 | 0 | 11 oracle results (timeouts, a VER-8 dump crash) became 8 *survived*, 1 *killed*, 2 real timeouts; 30–32 per audited variant likewise |

(c) vs (c'): **0/90** (30 per project, 66 of them session-set-up or import-time).

### Every disagreement, explained

After the quiet re-runs, one mutant disagrees with (c), in three variants:

- **`ab10404f2a`** (pint `testing.py:137`, *other*): (c) *killed*; a3raw, a3, a3route *suspect*. **Oracle artefact.**
  The killer, `test_issues86b`, is one of pint's 6 order-unsafe tests. Run with no mutant, in the same subset and
  order as (c), it fails the same way (`OffsetUnitCalculusError`). The audited path's no-mutant check for fresh kills
  rejected the kill, so *suspect* is the honest verdict; (c) has no such check. a2's subset doesn't contain it.

Everything else was a **timeout, budget or environment artefact**, resolved by the quiet re-runs (table above). By
category:

| category | count |
|---|---|
| session-set-up effects | **0** |
| other leaks | **0** |
| test-order effects | 0 (the one order-unsafe test shows up as an oracle artefact) |
| collection-time effects | 0 (EXE-1 routed the 97 collection-reached session points before sampling) |
| timeout, budget, environment | all first-pass disagreements: dot 8, pint 6–7, conn 26–28 per variant |
| oracle artefacts | 1 (`ab10404f2a`) |

### Findings

**1. Session state built under a mutant was real and frequent, and VER-3 caught every case where it changed a
verdict.**

The fixed-warm-up a3 never built pint's or dot's session fixtures under a mutant. The other variants did, often:
- pint a3raw: 9 registry builds under a mutant;
- pint with the warm-up that missed `sess_registry`: 48;
- conn a3: 124 runs;
- conn a2: 189 runs.

In 23 a3 runs (pint 8, conn 15), the killing test failed again with the mutant off. VER-3 marked them *suspect*,
VER-10 recycled the worker and sent the mutant fresh, and the fresh kill was confirmed (one, `ab10404f2a`, was
rejected: the oracle artefact above). Three mechanisms:

- **pytest caches a session fixture's set-up error** (conn, 10 kills). When `spec` or an app factory raises under the
  mutant (`InvalidSpecification`, `TypeError` in `Flask(**None)`, `RecursionError` in `json_schema`), pytest stores
  the exception in `FixtureDef.cached_result` and re-raises it for every later test requesting that fixture until it is
  torn down. Without the recycle, every later mutant using that app would report a (false) kill.
- **A session object's caches are filled under the mutant** (pint, 8 kills in a3, 7 in a3raw). `UnitRegistry` caches
  parsed units and dimensionalities. A mutant active during a test caches wrong entries in the session registry, so the
  killer still fails with the mutant off. This is the same pattern as DRF's `LocMemCache` in the previous spike. a2 had 5
  of these too, so part of this state is module-level, not in the session fixture.
- **Lazy initialisation inside a session-scoped object** (conn, 5 kills, all *other*). `ConnexionMiddleware.__call__`
  builds the middleware stack on the first request (`middleware/main.py:497-499`), i.e. inside a **test call**, and
  stores it in the session-scoped app. Fixture attribution charges these points to the test, not to the fixture, so
  they are *other* points. Neither routing nor the recycle rule sees them. VER-3 caught all 5 in a3route, where every
  session-set-up mutant ran fresh.

**What VER-3 cannot catch: a survivor that leaves session state behind.** In pint a3raw (no warm-up, no recycle),
three session-set-up mutants built the registry under themselves and survived (`dc05dce39a`, `51e5cf6aa1`,
`e0f49ac401`). The escalation to fresh took no recycle, so their registry stayed in the worker for later mutants. No
later verdict changed. A survivor's state passed all its covering tests, but nothing guarantees that it is harmless for
the next mutant's tests. The v0.6 recycle closes this for set-up-time builds. Nothing closes it for lazy
initialisation (above), where the rule doesn't fire.

**2. Routing session-set-up points fresh (a3route) changed no verdict in 118 session-set-up mutants, and costs
1.1–1.7× on them.** Of the 118, 53 are activated warm in a3; the others escalate anyway. Routing them all:
- pint: 12,071 s against 9,997 s for the same 80 mutants in a3 (median 144 s against 32 s per mutant);
- conn: 5,174 s against 3,133 s (32 mutants);
- dot: 631 s against 579 s (6 mutants).

Its VER-3 fresh-kill checks alone cost pint 6,200 s of no-mutant runs. In exchange, routing removed the 10 conn and 5
pint set-up-time self-poisonings, which VER-3 already handled. It did not remove the 5 lazy-initialisation ones.

**3. The warm-up is cheap and effective where it can work; without it, recycling cascades.**

| | dot | pint | conn |
|---|---|---|---|
| warm-up cost (under load) | 13.9–29.8 s (migrations) | 0.6 s | 4.5–4.8 s |
| session fixtures set up under a mutant, a3raw → a3 | 4 → 0 | 15 → 0 | 123 → 124 |
| recycles in a3nowarm (50-mutant subset) | 43 (21 session, 22 timeout) | 13 | 48 |
| warm workers started in a3nowarm | 45 | 16 | 50 |

Without the warm-up, each recycled worker meets the next mutant cold and sets up the session fixtures under it, which
recycles it again. On dot, every cold worker also ran `django_db_setup` (migrations) inside the mutant's budget: **22
timeouts in 50 mutants**, escalated and confirmed *survived*/*killed* fresh. Recycle without warm-up is ruinous;
warm-up without recycle (a3raw-like) leaves the survivor gap of finding 1.

**4. The v0.6 recycle trigger fires on mutants that cannot have touched the fixture.** conn's app factories depend on
two parametrized session fixtures (`spec` = openapi/swagger, `app_class` = Flask/Async). When a mutant's test subset
switches parameter, pytest tears down and rebuilds every dependent app. Over the a3 run, session fixtures were set up
about **3,900 times**. Warm-up can't pre-build them: only one instance per parameter is alive at a time. v0.6 recycled
after **109 of 200** body mutants, and **96 of those were *other* mutants**, whose point never runs during any session
set-up. Each recycle plus re-warm cost about 16 s under load: 1,752 s, 132 warm workers against 27 in a3raw. conn's
median warm cost per mutant is 13.8 s with recycles, against 0.86 s without. Narrowing the trigger to "the mutant was
activated inside a session-scoped fixture's set-up, or that set-up raised" keeps the 13 that matter.

**5. Fixture attribution works, with one gap.** The `pytest_fixture_setup` window plus a finalizer added after set-up
attributes points correctly. It catches dynamic dependencies (pytest-django's `getfixturevalue`), and tells
set-up-only points apart from points also reached in tests (none were set-up-only). The gap is lazy initialisation:
state built on first use, during a test, and stored in a session-scoped object (connexion's middleware stack). Coverage
cannot tell "the test ran this" from "the test ran this and stored the result in a session object".

**6. CPU saturation defeats VER-8's port gate, and the confirming dump can crash the worker.** With three pipelines
sharing 22 logical CPUs, interpreter start-up stretched from about 4 s to 25–60 s:
- The three oracles produced 47 timeouts. VER-8 reverted 25. It confirmed 22, but quiet re-runs showed 19 of those
  were false; 3 were real (pint `af274ee943`, a loop in `registry.py:942`, and two conn import-time full-suite runs).
- VER-8's confirming run waits only for the port monitor, so it ran into the same CPU contention.
- `faulthandler.dump_traceback_later` sometimes took the worker down with `ACCESS_VIOLATION` mid-dump: the dump file
  ends mid-frame. That turned confirmed timeouts into *crashed*, 13 times in conn a3raw alone.
- A warm worker could not even start inside the 60 s start-up budget, which killed a3nowarm's threads once.

**7. Boundary `gc.collect()`.**
- Cost: 70–140 ms per boundary under load in pint and conn, 190–520 ms in dot (Django's heap, CPU-saturated).
- Cost on an idle machine (timing phase): a median of **74 ms (dot), 42 ms (pint) and 61 ms (conn)** per boundary.
  With a fast mutant (5 tests), the boundary went from 11 to 80 ms (dot), 4 to 46 ms (pint) and 7 to 67 ms (conn), i.e.
  **7–11×**. After the first collect, each boundary freed only 14 (dot), 774 (pint) and 339 (conn) objects, so the time
  goes on walking the warm heap, not on garbage.
- `gc.freeze()` once after the warm-up (added during the spike, `--phase gcfreeze`) moves the warm heap out of the
  collector's reach. In the same worker, after the same full pass (`results/<p>/gcfreeze.json`), on an
  idle machine:

  | | dot | pint | conn | fsa |
  |---|---|---|---|---|
  | warm objects frozen | 192,600 | 152,007 | 139,080 | 93,066 |
  | boundary gc, median, not frozen | 85 ms | 57 ms | 50 ms | 45 ms |
  | boundary gc, median, frozen | **0.1 ms** | **0.1 ms** | **0.1 ms** | **0.3 ms** |
  | fast-mutant boundary (5 tests), not frozen → frozen | 96 → 5 ms | 62 → 2 ms | 57 → 3 ms | 58 → 12 ms |

  Starlette naive mode with gc and freeze (`naive-gc-freeze.json`) caught **the same 4 finalizer warnings, attributed to
  the same 4 mutants**, with identical verdicts on all 250 mutants. Its median boundary gc was 5 ms against 84 ms. Wall
  time was 127 s against 287 s, but the earlier run was under load. Objects created under a mutant are never frozen, so
  the collector still finds them. What freezing gives up: a cycle that runs through the frozen heap is not collected
  until the worker exits.
- Verdicts: it changed no verdict anywhere. a3raw (no gc) and a3 agree on all three projects, and **0 unraisables**
  were attributed in any audited run.
- Starlette naive mode, re-run with and without gc (250 mutants each): **identical verdicts**. `9135b11f79` survived in
  both, so the previous spike's leak did not recur either way; finalizer timing may be non-deterministic.
- With gc on, the boundary caught 4 finalizer warnings and attributed them to the mutant whose tests created the
  objects (3 unclosed `SpooledTemporaryFile`s, the class behind `9135b11f79`, and an unclosed anyio stream pair); all 4
  were killed anyway.
- Naive wall time was 287 s with gc against 302 s without (noise).

### What each v0.6 rule caught, and what it cost

| rule | caught here | cost here |
|---|---|---|
| **PERF-1 session lifetime (a3)** | No fixture breakage in any project. a2, which rebuilds session state at every boundary (dot 200, conn 189 runs), gave the same verdicts here: none of these suites has DRF's non-idempotent set-up. | a2 / a3 total worker cost: dot 1.09×, conn 0.81× (a3 paid 109 recycles). Per VER-3 confirmation, a2 costs dot 336 ms against 36 ms (median) and conn 61 ms against 12 ms, because it rebuilds after the boundary. Under load. |
| **PERF-1 warm-up** | dot 4 → 0 and pint 15 → 0 session set-ups under a mutant. Without it, recycles cascade (dot 43 per 50 mutants, 22 false timeouts). | 0.6–30 s per warm worker (dot's migrations); conn 132 warm-ups (one per recycle). |
| **PERF-1 recycle on session set-up** | 0 verdict changes. It closes the survivor gap of finding 1 for set-up-time builds. | conn: 109 recycles, 96 needless, about 16 s each; pint (flawed warm-up): 52; dot, pint with warm-up: 0. |
| **PERF-1 boundary gc** | 4 finalizer warnings attributed (Starlette naive); 0 verdict changes. | 70–520 ms per boundary under load; 42–74 ms idle, 7–11× a fast mutant's boundary without it. With `gc.freeze()` after the warm-up: 0.1–0.3 ms, same 4 warnings caught. |
| **VER-3** (in-process confirmation) | 23 self-poisonings in a3 (pint 8, conn 15): cached fixture errors, registry caches, lazily built middleware. All confirmed fresh except 1 rejected. | Per confirmed kill (median): dot 36 ms, conn 12 ms, pint 447 ms. Each escalation 150–270 s under load (fresh run + no-mutant check). |
| **VER-7a narrowed** (pint) | 27 warm survivors whose excluded non-re-runnable tests reach the point, escalated; 0 verdict changes. | pint: 27 escalations, about 270 s each under load. VER-7a as written would have routed 100 of 200 body mutants fresh. |
| **VER-7b** | pint (6 tests) and Starlette (`test_datetime_convertor`, 2 parameters) order-unsafe. The one remaining disagreement is an order-unsafe test in the oracle's own subset. | Suite order instead of fastest-first: 1.9–5.6× more tests per kill (below). |
| **VER-8** | In audited runs: 15 of 34 (conn a3raw) and 3 of 8 (pint a3raw) timeouts reverted; on an idle machine, Starlette at pool 4 without the monitor: 3 of 5, every false one. | It confirmed 19 false timeouts under CPU load; quiet re-runs fixed them. One fresh run per timeout (about 15–100 s). |
| **PERF-5 monitor** | Peak loopback `TIME_WAIT` 4,000–8,900 across concurrent pipelines (threshold 8,192). 1 wait (28 s) in conn a3raw. On Starlette it prevented the 3 false timeouts seen at pool 4 without it. | One `netstat` per second per supervisor. On Starlette, 15–24 % more wall time (pool 2–8). |
| **EXE-1** (collection-time) | 97 session-set-up points also run during collection, routed before sampling. | — |

### VER-8 and PERF-5: Starlette at pool 1, 2, 4 and 8

a3 on a seeded 120-mutant subset of the previous Starlette sample. Each configuration ran alone, after loopback
`TIME_WAIT` had drained below 300, with the monitor on (jobs wait above 50 % of the 16,384-port range) and off.
*vs previous (c)* compares with the previous spike's oracle, after its quiet re-runs.

| pool | monitor | timeouts before VER-8 | timeouts after | env stalls | reverted by VER-8 | vs previous (c) | peak loopback TIME_WAIT | monitor waits / time | wall time |
|---|---|---|---|---|---|---|---|---|---|
| 1 | off | 2 warm + 2 fresh | 2 | 0 | 0 | 0 (0 flips) | 12374 | 0 / 0.0 s | 627 s |
| 2 | off | 2 warm + 2 fresh | 2 | 0 | 0 | 0 (0 flips) | 13259 | 0 / 0.0 s | 400 s |
| 2 | on | 2 warm + 2 fresh | 2 | 0 | 0 | 0 (0 flips) | 12319 | 5 / 77.2 s | 458 s |
| 4 | off | 2 warm + 5 fresh | 2 | 0 | 3 | 0 (0 flips) | 14903 | 0 / 0.0 s | 358 s |
| 4 | on | 2 warm + 2 fresh | 2 | 0 | 0 | 0 (0 flips) | 12619 | 26 / 569 s | 442 s |
| 8 | off | 2 warm + 2 fresh | 2 | 0 | 0 | 0 (0 flips) | 14479 | 0 / 0.0 s | 425 s |
| 8 | on | 2 warm + 2 fresh | 2 | 0 | 0 | 0 (0 flips) | 9375 | 25 / 1613 s | 525 s |

- **Every configuration agrees with the oracle**: 0 disagreements and 0 flips. Each kept the same 2 real timeouts,
  `055488edc0` and `92dd8e16c9`, which were confirmed by VER-8 and are also timeouts in (c). No run was classified as an
  environment stall.
- **Monitor off at pool 4:** 3 import-time full-suite runs (`4af5196b04`, `c5cb3f6f5a`, `d27cda7c47`) produced no
  result within 97 s. That run's loopback `TIME_WAIT` peak, 14,903, was the highest of any configuration. VER-8 re-ran
  each after the ports drained, and each passed in about 15 s. **VER-8 removed every false timeout**, so the final
  verdicts were right even without the monitor. Only VER-8's confirming run takes a stack dump, so whether those 3 were
  port stalls is unknown.
- **Monitor on**, no configuration produced a false timeout, at a cost of 15–24 % wall time (pool 2: 458 s against
  400 s; pool 4: 442 s against 358 s; pool 8: 525 s against 425 s). The 50 % admission threshold is conservative. At
  pool 8 it held the peak at 9,375 and made jobs wait 1,613 s in total.
- **Throughput** stops improving after pool 4. Pool 4 runs 1.4–1.8× faster than pool 1 (627 s); pool 8 is no faster.
  Starlette's 24 s suite, run in full for each import-time mutant, and the fresh escalations bound the gain.
- On a quiet machine, the previous spike's hangs (asyncio's socket-pair fallback, pool 4) did not recur at all, even
  near port exhaustion. Why they appeared there and not here is unanswered.

### VER-7b: what the fallback to suite order costs

a3 on the same mutants in suite order and in fastest-first order, in every order-safe project (dot and conn on a
seeded 80-mutant subset, run side by side so both see the same load; fsa on its full previous sample). *Warm cost per
kill* includes conn's recycles, which dominate there; *tests run to kill* is the cleaner measure.

| project | killed in both | warm cost per kill, suite / fastest-first | ratio (warm) | tests run to kill, suite / ff | ratio (fresh paths) | pipeline wall time | verdicts differing |
|---|---|---|---|---|---|---|---|
| dot | 48 | 1976 ms / 497 ms | 3.98x | 36.4 / 17.9 | - | 121 s / 94.5 s | 0 |
| conn | 43 | 14837 ms / 10264 ms | 1.45x | 33.2 / 5.9 | 1.30x | 1205 s / 1830 s | 0 |
| fsa | 123 | 584 ms / 236 ms | 2.47x | 6.9 / 3.7 | 1.68x | 430 s / 247 s | 0 |

Suite order needs **2.0× (dot), 5.6× (conn) and 1.9× (fsa)** as many tests per kill, with **0 verdicts differing**.

### Suite timings (idle machine, best of 3)

The first timing run had the machine to itself but the CPU clock-throttled: `% Processor Performance` read about 67 %,
start-up took 7–11 s and every suite 2–2.5× its baseline. It is kept as `timing-throttled.json`. The run below was
repeated once the throttle had ended: the counter read 84–137 % before and after each project, and start-up took
1.9–2.8 s.

| project | plain pytest (process) | harness a3, no instrumentation | instrumented, no mutant | coverage + fixture attribution | instrumented / plain harness | coverage / instrumented |
|---|---|---|---|---|---|---|
| dot | 15.2 s | 12.3 s | 12.3 s | 12.5 s | 1.00x | 1.02x |
| pint | 33.6 s | 33.3 s | 35.0 s | 50.1 s | 1.05x | 1.43x |
| conn | 19.3 s | 15.6 s | 15.6 s | 16.8 s | 1.00x | 1.08x |

Inline guards with no mutant active cost **1.00–1.05×** against the same harness with no instrumentation. Coverage with
per-fixture attribution costs 1.02–1.43× an instrumented run: dot's and conn's suites are dominated by database and
HTTP work, while pint's are pure Python.

### Instrumentation failures (COV-1)

- **0 instrumentation errors** in all six projects, 0 duplicate mutant ids, 0 collection errors.
- **pint**: the top-level package `pint/__init__.py` is loaded by `SourceFileLoader` under `--import-mode=importlib`
  and bypasses the overlay (detected and reported, COV-1). It has **0 mutation points**, so nothing was lost. Not
  fixed: it did not block the instrumenter.
- **guardian**: 1 c' splice error (`9d6e540057`, boolean operator: the plain-source splice did not match the AST-level
  mutant). That is the oracle's splicer, not the instrumenter; guardian was dropped before c'.
- No test spawns an interpreter in any project, so there were 0 EXE-6 deselections.

## Proposed requirement changes

Proposals only; the requirements doc is unchanged.

| Req | Change |
|---|---|
| PERF-1 | **Narrow the recycle trigger.** Replace "a session-scoped fixture first set up while a mutant is active marks the worker for recycling" with: "a worker is marked for recycling after a mutant when that mutant was *activated inside a session-scoped fixture's set-up* (coverage attributed per fixture, PERF-2), or when a session-scoped fixture's set-up *raised* while it was active". A fixture rebuilt by a parameter switch, with no activation inside it, is not a trigger. Evidence: conn recycled after 109 of 200 body mutants; 96 of them never ran during any session set-up, and the narrowed rule keeps the 13 that matter, at about 16 s per recycle saved. |
| PERF-1 | **The warm-up must actually set up each session fixture.** Choose warm-up tests from those that *ran* and set the fixture up in the baseline, not from those with the fixture in their closure: a skipped test has it in its closure but never sets it up (pint's numpy tests). Report a session fixture the warm-up could not set up (VER-9). Make warm-up and recycle inseparable: without the warm-up every recycled worker sets up its fixtures under the next mutant and recycles again (dot: 43 recycles and 22 false timeouts per 50 mutants). |
| PERF-1 | **Keep the boundary `gc.collect()`, and call `gc.freeze()` once after each warm-up**, so the boundary collects only objects created since. Report gc time per boundary (VER-9). Measured on an idle machine: 45–85 ms per boundary unfrozen against 0.1–0.3 ms frozen (7–11× a fast mutant's boundary unfrozen). Starlette gave identical verdicts and caught the same 4 finalizer warnings frozen or not. Note the trade-off: a cycle through the frozen warm heap is collected only when the worker exits. |
| EXE-1 | **State that mutation points run during session-fixture set-up stay on the warm path** (unlike collection-time points). Routing them fresh changed no verdict in 118 mutants and cost 1.1–1.7× on them; warm-up, recycle and VER-3 cover them. |
| VER-10 | Add the session-fixture case to the self-poisoning examples: **pytest caches a session fixture's set-up exception** (`FixtureDef.cached_result`) and re-raises it for every later test, so a failed confirmation after a session set-up that raised must recycle the worker before any other mutant runs. Record each self-poisoning's mechanism in VER-9: cached fixture error, cache in a session object, lazily built session state. |
| VER-7 (a) | **Narrow the routing of non-re-runnable tests.** Exclude a non-re-runnable test from warm covering sets, but route a mutant fresh only if no re-runnable test covers it. Escalate a warm *survivor* whose excluded tests reach its point. As written, pint's 4 non-re-runnable tests sent 100 of 200 body mutants fresh. Narrowed, they sent 1 (covered by no other test), escalated 27 survivors and changed 0 verdicts. |
| VER-7 (b) | Record the cost: falling back to suite order took **1.9–5.6× as many tests per kill** (dot 2.0×, conn 5.6×, fsa 1.9×). A finer fallback should be measured before v1.0: keep fastest-first, and run only the order-unsafe tests in their suite position (pint 6 tests, Starlette 1). |
| VER-8 | **Gate the confirming run on CPU load as well as PERF-5's monitors.** Without that gate, 19 of the 22 timeouts it confirmed in the oracles were false. **A worker that dies while `faulthandler` writes its dump is a timeout pending a quiet re-run, not a crash.** The dump crashed the worker with `ACCESS_VIOLATION`, which turned 13 timeouts in one conn run into *crashed*. On Starlette at a useful pool size (4, monitor off), VER-8 reverted all 3 false timeouts. |
| PERF-5 | Contention includes **CPU saturation from other processes on the machine**, not only lysis's own workers. Measure it (e.g. total CPU and processor-performance counters), and calibrate the **interpreter start-up budget** to it as well as the per-test budgets: start-up stretched from 4 s to 60 s+ and killed a warm worker's start. On Starlette, the monitor's 50 % admission threshold prevented every false timeout, but cost 15–24 % wall time. Without it, VER-8 still corrected all 3 false timeouts. Propose admitting jobs up to about 85 % of the range: pool 8 without the monitor peaked at 14,479 with no stall. Keep VER-8's 25 % gate for the confirming run. |
| PERF-2 | Make **coverage attribution per fixture window** (set-up, teardown, test call) a requirement, so the narrowed PERF-1 trigger and EXE-1's collection-time routing can be decided before the run. Points also reached during collection: dot 7 of 13, pint 90 of 291 session-set-up points. Note its blind spot: state built lazily during a test call and stored in a session-scoped object is charged to the test (connexion's middleware stack). |
| VER-9 | Add: recycles **by reason** (activation in set-up, set-up raised, VER-10); warm-up cost and fixtures not warmed; boundary gc time and unraisables per mutant; timeouts that crashed during the dump; quiet re-runs and how many changed. |
| §7 | Replace the stateful-suites item's first two open questions (session fixtures built from the code under test; whether the warm-up removes that risk) with a pointer to this spike and the open items below. |

## Still unanswered

- **Lazy initialisation inside session-scoped objects.** No rule detects state built during a *test call* and stored in a
  session-scoped object (connexion's middleware stack). VER-3 caught the 5 cases here only because the mutants killed.
  A mutant that survives while building such state would leave it for later mutants. A detector (e.g. snapshot
  session-scoped objects' `__dict__` at the boundary, or recycle when a covered point writes to a session object) is
  unmeasured.
- **Survivors that leave session state behind.** pint a3raw had 3. The v0.6 recycle closes this for set-up-time builds
  only. No later verdict changed here, but the sample cannot show that this is always harmless.
- **A session-scoped engine with a schema built from mutated models** (e.g. SQLAlchemy `create_all` in a session
  fixture). The tortoise candidate didn't fit. dot's migrations come closest, but only 6 of its points were sampleable.
- **Non-idempotent custom session fixtures built from the code under test**, which would make the warm-up's own
  set-up fragile across recycles. None of these suites had one.
- **Costs.** Most costs were measured under CPU saturation (Method). Only the timing phase, the `gc.freeze()`
  measurement and the Starlette pool table ran on an idle machine. Per-mutant costs for the variants should be measured
  again on an idle machine before they are quoted as absolute numbers.
- **Subsets.** a3nowarm (50 mutants per project) and pint's a2 (100) ran on seeded subsets.
- **Starlette `9135b11f79`** survived with gc, without it and with `gc.freeze()`. The previous spike's leak may be
  non-deterministic, or it may depend on worker history this run did not reproduce.
- **Why Starlette did not stall here.** Loopback `TIME_WAIT` came within 10 % of exhaustion with no asyncio hang,
  unlike in the previous spike, so an 85 % threshold is tested only this far.
- **VER-7b's finer fallback** (above), and **Linux and macOS** (out of scope).

## How to run

The harness assumes the clones and venvs in the scratch directory (`SCRATCH` in `run_session.py`): `clones/<project>`
checked out at the tags above, and `venv-<project>` with that project's test dependencies only. Every phase writes
`results/<project>/<phase>.json` and checks the clone's tree hash.

```
P=dot; PY=$SCRATCH/venv-$P/Scripts/python.exe
$PY -I -B -u run_session.py --project $P --phase map
$PY -I -B -u run_session.py --project $P --phase baseline
$PY -I -B -u run_session.py --project $P --phase strata
$PY -I -B -u run_session.py --project $P --phase sample
for v in a3raw a3nowarm a3 a3route a2; do $PY -I -B -u run_session.py --project $P --phase audited --variant $v --monitor on --pool 4; done
$PY -I -B -u run_session.py --project $P --phase oracle --pool 4 --monitor on
$PY -I -B -u run_session.py --project $P --phase quiet
$PY -I -B -u run_session.py --project $P --phase cprime
$PY -I -B -u run_session.py --project $P --phase analyze
$PY -I -B -u run_session.py --project $P --phase timing
$PY -I -B -u run_session.py --project $P --phase gcfreeze
# Starlette naive: --project star --phase naive [--gc] [--freeze]
# VER-7b: --variant a3 --order suite --tag=-suite and --order ff --tag=-ff (--limit 80)
# Starlette pool: --project star --phase audited --variant a3 --pool N --monitor on|off --limit 120 --tag=-pN-on|off
python report.py            # tables: setup, variants, other, pool, order, timing
```

`--limit N` takes a seeded subset. a3nowarm used `--limit 50`, and pint's a2 `--limit 100`.

