# PROTOTYPE: lysis real-projects spike (4 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/real-projects-2026-12-04`; main keeps only the validated decisions (via the requirements doc, after review).
> The prototype skill's two branches (HTML state walkthrough, UI variants) don't fit an execution-engine measurement,
> so, like the previous spike, this is a runnable harness that writes every intermediate result to `results/<project>/`.

## The question

The schemata spike (branch `spike/schemata-2026-12-04`) showed on a 39-mutant toy project that warm in-process
switching plus audits and escalation (EXE-1, VER-3/4/5, VER-10) gets every verdict right. **On real projects, how often
does the audited warm-worker verdict disagree with a fresh-interpreter oracle, i.e. how many state-leak errors does
the audit layer miss? And what do escalations and instrumentation overhead cost at real scale?** This decides whether
EXE-1's default stands.

## Verdict

**EXE-1's default stands: warm in-process switching plus audits and escalation.** We sampled 750 function-body mutants
across three real projects. The audit layer **missed no state leaks**: no case where a clean warm worker or the oracle
disagreed with (a) because earlier mutants left state behind. Audited and oracle verdicts **never flipped between
killed and survived** (0/750). Naive warm switching did leak: 4 wrong verdicts (2 in dateutil's tz instance caches,
2 from a werkzeug test that can't be re-run in-process), and confirmation plus recycling caught every one. The raw
(a)≠(c) rate is not small: 10.0% / 9.2% / 0.8% of body mutants (50/750). None of the 50 is a leak:
- **42 are timeout vs a verdict.** Either the oracle reaches a hanging test that the warm path's stop-at-first-kill
  never runs, or one side's budget was too tight. In each case a fresh run in the warm order, a repeat of the oracle, or
  more slack turns the timeout into the other side's verdict.
- **8 are killed (warm) vs unviable (oracle).** These are "function-body" mutation points that the test modules
  execute *during collection*. A fresh interpreter fails to collect; a warm worker, which switches the mutant on after
  collection, sees a test fail. It is a real warm/fresh difference, but a classification one: both mean "detected".

VER-4 added one more: a mutant whose only killing test is random.

So the evidence doesn't point to a fresh-first default. It points to fixing what sits around the warm path:
- **Fastest-first reordering is not order-safe.** On werkzeug, one test-pollution bug in the suite turned 114/114
  VER-4 survivor checks and 24/30 import-time verdicts into false kills.
- **Timeout budgets** need calibrating against the harness's own no-mutant run. Timeout escalations were 81% of
  more-itertools' body-mutant time.
- **VER-4 as specified costs about as much as the whole audited pipeline or more**: 0.6–3× at idle-machine suite
  times, 2–6× as measured under load. It yielded one conversion in 247 survivors, and that one was a random test.
- **Mutation points reached during collection** need fresh routing (or an "unviable vs killed" rule).

Counting escalations, the audited pipeline was 2.5–13× cheaper than fresh-only on body mutants. The warm path alone
was 12–28× cheaper per mutant. Inline guards with no mutant active cost 3–10% of suite time (best of 3, idle), inside INS-6's 1.1×
but not by much on dateutil.

## Setup

| Project | Pin | Why | Suite (plain `pytest`) | Deselected |
|---|---|---|---|---|
| more-itertools | `v11.2.1` (4aeb433) | low-state functional library; 21,194 `unittest` subtests | 765 tests, 17 s | none |
| python-dateutil | `4.0.0` (a78cbd8) | module-level caches: `tz.tzstr`/`tzoffset` instance caches (weak + 8-entry strong LRU), `gettz` cache; tests re-import the package | 4,920 passed / 381 skipped, 17 s | `tests/property` (hypothesis: random, writes `.hypothesis/` into the tree); 2 tests that need an installed distribution or a child interpreter |
| werkzeug | `3.1.9` (6604c3b) | heavier imports (51 modules), pytest plugins (timeout, filterwarnings marks), module-level registries | 955 tests, 7.4 s | 25 `dev_server` tests (they run the app in a subprocess: EXE-6, out of scope) |

No candidate was swapped. Each project was cloned at the tag into a scratch directory outside the repo, given its own
CPython 3.13.1 venv containing **only its test dependencies** (the project itself is imported from its source tree, so
no build step writes into the tree; `python-dateutil`, pulled in by freezegun, was uninstalled again), and only its
test suite was run. Workers run with `-B -P -s`, a scrubbed environment, `PYTHONHASHSEED=0`, `-p no:cacheprovider`,
and with `DATEUTIL_MAY_CHANGE_TZ` removed (dateutil's test helpers change the *system* time zone with `tzutil /s` when
that variable is set). **Tree hashes (all files except `.git/`) were identical before and after every phase** for all
three projects (`results/*/treehash.log`).

## Method

1. **Map** every module of the package (`results/<p>/mutants.json`), then a **coverage run**: one warm worker,
   per-test reachability of every mutation point (the prototype's Recorder), import-time points recorded during
   collection. Tests that fail in coverage mode are excluded from covering sets (none, once the public-hook fix in finding 9 was in).
2. **Sample** (seed `20261204`): 250 function-body mutants from the *covered* body mutants, plus 30 import-time mutants
   from those reached, run in mutation-map order (module, line).
3. Three verdicts per mutant:
   - **(a) audited warm**: the prototype pipeline. One long-lived warm worker, covering tests fastest-first, stop at the first
     failure, activation evidence (VER-5) and kill confirmation (VER-3). *suspect*, *not activated*, *timeout* and
     *crashed* escalate to a fresh-import worker; suspect/timeout/crash also recycle the warm worker (VER-10).
     Import-time mutants go straight to a fresh worker running the full suite fastest-first.
   - **(b) naive warm**: a second long-lived warm worker, same order, no confirmation, no activation check, no recycling.
   - **(c) oracle**: a fresh interpreter with the mutant switched on before import, running **every** covering test in
     **suite order** (the full suite in suite order, stopping at the first failure, for import-time mutants).
   - **(a')**: (a) after VER-4, which re-runs every survivor against the full suite in a pristine fresh interpreter.
4. **Explain** every (a)≠(c), (a')≠(c) and (b)≠(c) with four more runs: `c2` (oracle again: flaky?), `null`
   (same tests, same order, *no* mutant: oracle artefact?), `d` (fresh, mutant before import, the warm path's order and
   stop rule: order effect?) and `e` (a brand-new warm worker, this mutant only: in-process switching without
   earlier mutants. If `e` agrees with the oracle and (a) doesn't, earlier mutants leaked state). Timeouts get a fifth:
   `cs` (suite order, stop at the first failure). Plus one **null fastest-first run** per project: the full suite,
   no mutant, in the order VER-4 and escalations use.
5. **Timing**: suite time as plain `pytest`, through the harness without instrumentation, instrumented with no mutant
   active, and in coverage mode (best of 3, machine otherwise idle).
6. **Fresh-only cost** is measured sequentially on the first 20 body mutants of the sample. Each gets a fresh
   interpreter with the mutant on before import, covering tests fastest-first, stopping at the first failure. Those
   20 come in map order, so they cluster in a few modules: treat the estimate as rough.

Oracle, VER-4 and explanation runs used a pool of 8 (4 for explanations) fresh interpreters on a 22-core machine.
The audited and naive pipelines are sequential; the three projects' audited runs overlapped in time (one process each).

## Results

| Metric | more-itertools 11.2.1 | python-dateutil 4.0.0 | werkzeug 3.1.9 |
|---|---|---|---|
| Tests collected (after deselection) | 765 | 5318 | 956 |
| Mutant population | 1280 (1200 body / 80 import-time) | 3064 (2866 body / 198 import-time) | 1866 (1680 body / 186 import-time) |
| Covered / reached | 1171 body / 80 import-time | 2734 body / 198 import-time | 1310 body / 184 import-time |
| Sample (seed 20261204) | 250 body + 30 import-time | 250 body + 30 import-time | 250 body + 30 import-time |
| Escalations (body mutants) | 27/250 (10.8%) | 13/250 (5.2%) | 3/250 (1.2%) |
|   by reason | timeout 27 | confirm-failed 8, not-activated 1, timeout 4 | confirm-failed 1, timeout 2 |
| Warm-worker recycles | 27 | 12 | 3 |
| **(a) audited vs (c) oracle**, body | 25/250 (10.0%) | 23/250 (9.2%) | 2/250 (0.8%) |
| (a') audited + VER-4 vs (c), body | 26/250 (10.4%) | 23/250 (9.2%) | 116/250 (46.4%) |
| (b) naive vs (c), body | 28/250 (11.2%) | 26/250 (10.4%) | 4/250 (1.6%) |
| (a) vs (c), import-time | 0/30 (0.0%) | 2/30 (6.7%) | 24/30 (80.0%) |
| (b) vs (c), import-time | 30/30 (100.0%) | 30/30 (100.0%) | 30/30 (100.0%) |
| VER-4: survivors turned into kills (raw) | 1/63 | 0/70 | 114/114 |
| VER-4: ... excluding order artefacts | 1 | 0 | 0 |
| **Score flips (killed<->survived), (a) vs (c), body** | 0 | 0 | 0 |
| Score flips, (a') vs (c), body | 1 | 0 | 102 |
| Score flips, (b) vs (c), body | 0 | 2 | 2 |
| **State leaks the audit missed** | 0 | 0 | 0 |
| State leaks in naive mode | 0 | 2 | 2 |
| Cost/mutant, warm (mean) | 1043 ms | 748 ms | 142 ms |
| Cost/mutant, warm (median) | 256 ms | 74 ms | 43 ms |
| Cost/mutant, escalated | 37.12 s | 36.67 s | 15.20 s |
| Cost/mutant, fresh-only (body) | 12.58 s | 15.35 s | 4.03 s |
| Cost/mutant, fresh (import-time) | 28.66 s | 39.42 s | 6.54 s |
| Audited pipeline wall time (sample) | 35.0 min | 30.7 min | 4.7 min |
| Naive warm wall time | 9.8 min | 8.5 min | 0.8 min |
| Suite, plain `pytest` | 17.3 s | 17.0 s | 7.3 s |
| Suite, harness, no instrumentation | 16.7 s | 52.5 s | 5.1 s |
| Suite, instrumented, no mutant | 17.7 s (1.06x) | 57.6 s (1.10x) | 5.3 s (1.03x) |
| Suite, coverage mode | 28.1 s (1.68x) | 70.1 s (1.34x) | 5.1 s (1.01x) |
| Worker startup plain / instrumented | 1.0 / 1.2 s | 1.5 / 4.9 s | 2.1 / 2.6 s |

Verdict distributions (280 mutants each, body + import-time):

| | (a) audited | (c) oracle |
|---|---|---|
| more-itertools | killed 194, survived 63, timeout 23 | killed 185, survived 63, timeout 32 |
| python-dateutil | killed 191, survived 70, timeout 9, unviable 10 | killed 168, survived 68, timeout 28, unviable 16 |
| werkzeug | killed 163, survived 114, timeout 2, tool error 1 | killed 139, survived 137, timeout 2, unviable 2 |

Where the audited pipeline's time went:

| | warm (body) | escalated (body) | fresh (import-time) | fresh-only estimate for the 250 body mutants |
|---|---|---|---|---|
| more-itertools | 223 mutants, 3.9 min | 27 timeouts, 16.7 min | 30 mutants, 14.3 min | 52 min |
| python-dateutil | 237 mutants, 3.0 min | 8 confirm-failed 1.9 min, 1 not-activated 0.1 min, 4 timeouts 6.0 min | 30 mutants, 19.7 min | 64 min |
| werkzeug | 247 mutants, 0.6 min | 1 confirm-failed 0.2 min, 2 timeouts 0.5 min | 30 mutants, 3.3 min | 17 min |

The timing rows (last five) were measured on an idle machine, best of 3. Every other time was measured while other
runs shared the machine (see finding 3).

"Score flips" counts the disagreements that change the mutation score: one side killed, the other survived. Killed,
timeout and unviable-vs-killed all count as detected. `python details.py <p>` prints every row below with its
explanation runs.

### Every disagreement, explained

**more-itertools: (a)≠(c) on 25/250 body mutants and 0/30 import-time. No score flips and no leaks.**

| n | What | Evidence |
|---|---|---|
| 9 | (a) killed, (c) timeout: **oracle artefact**. The oracle runs every covering test; after the killing test, another one loops forever or runs past the budget under the mutant (`numeric_range`, `islice_extended`, `minmax`, `gray_product`, `convolve`, `iter_index`, `factor`) | `cs` (suite order, stop at first failure) = killed |
| 8 | (a) timeout, (c) killed: **budget artefact**. Under the mutant, failing subtest-heavy tests (`TestRandomOrderedRange`, `IsliceExtendedTests::test_all`, 1,000s of subtests) spend seconds formatting tracebacks. A 60 s cap on 10× the passing duration is too tight for that | `d` or `e` with more slack = killed |
| 4 | (a) killed, (c) timeout: **oracle timed out under load** (pool of 8) | `c2` = killed |
| 4 | (a) killed, (c) timeout: **order**. In suite order a hanging test runs before the killer (`ExtractTests::test_none_value_bug`, `TestRunningStats`, `TestRunningMax::test_stability`) | `d` (fresh, warm order) = killed; `c2` = timeout again |

(a') adds one: **1c6bd017ab** (`_full_period_lcg`, `4`→`5`). VER-4 killed it in the full suite. The oracle and `c2`
said survived; `d` and `e` (fastest-first) said killed. The only killing test, `TestRandomOrderedRange::test_vs_ordered_baseline`,
draws from `random`, and whether this mutant's change is visible depends on the drawn values. This is an
**unseeded-randomness flake**, not a leak. It is also (b)'s one "unexplained" row: naive mode timed out on it.

**python-dateutil: (a)≠(c) on 23/250 body mutants and 2/30 import-time. No score flips and no leaks.**

| n | What | Evidence |
|---|---|---|
| 8 body + 2 import-time | (a) killed, (c) timeout: **oracle artefact** (hang after the kill: `rrule` iteration loops, tzfile parsing) | `cs` = killed |
| 9 | **oracle timed out under load**: 8 rrule/tzfile kills, plus 6d30a2feb2 where (a) survived | `c2` agrees with (a) |
| 6 | (a) killed, (c) **unviable**: **collection-time code**. `tests/test_tzfile.py` builds TZif byte strings and `tzstr` objects in module-level parametrize lists by calling `dateutil.tz._tzfile` (lines 526, 690, 717, 926, 966, 1006). The oracle's mutant breaks collection. The warm worker collected before switching the mutant on, so a test fails instead | `d` = unviable, `e` (clean warm) = killed |

The audit earned its keep here. 8 of the 13 escalations were **confirm-failed**: the killing test passed when re-run
with the mutant off, because `tzstr`/`tzoffset` keep an instance cache (weak dict plus an 8-entry strong LRU). An
object built under the mutant stayed in the cache, and the next test got the mutated instance. All 8 were still killed
in a fresh interpreter. 1 escalation was **not-activated**: a cache hit meant the mutated line never ran. It survived
fresh too. Naive mode, which has no confirmation and no recycling, carried that cache poisoning forward. Two later
mutants, **6f10a2594f** and **df080e30a1**, both "killed" `test_valid_GNU_tzstr[WGT3WGST…]` with a cached
`tzstr` built by an earlier mutant. The oracle, `c2`, `d` and a clean warm worker `e` all said survived. These are the
**2 cross-mutant state leaks in naive mode**.

Naive mode's 29 "unexplained" rows are all import-time mutants run warm, which is expected to be wrong. They are
"unexplained" rather than "no runtime coverage" because `tests/test_imports.py` deletes and re-imports dateutil
modules during tests, so module-level code does show runtime coverage.

**werkzeug: (a)≠(c) on 2/250 body mutants and 24/30 import-time. No score flips on (a). (a') has 102 flips, all artefacts.**

| n | What | Evidence |
|---|---|---|
| 2 body | (a) killed, (c) unviable: **collection-time code**. **7a42acfb87**: `datastructures/structures.py:1230`, the module `__getattr__` deprecation shim, which test modules trigger during import. **89e26c7877**: `routing/rules.py:301` `_prefix_names`, which runs when test modules build `Map`/`Rule` objects at import | `d` = unviable, `e` = killed |
| 24 import-time | (a) killed, (c) survived: **test-order pollution in the suite**. Import-time mutants run the full suite fastest-first, and in that order `tests/test_security.py::test_safe_join[b\\c-None]` fails **with no mutant at all** | the null fastest-first run fails the same test; `d` (fresh, fastest-first) = killed |

The pollution is a bug in werkzeug's tests. `test_safe_join_os_sep` sets `werkzeug.security._os_alt_seps = "*"`
and then "restores" it with a typo, `sec._os_alt_steps = prev_value`. Any later `safe_join` test in
the same process sees `*` as a separator. Suite order runs `test_safe_join` first, so the suite passes. Fastest-first
order runs it after, and on Windows the `b\\c` case fails. VER-4 also runs the full suite fastest-first, so **all 114
VER-4 checks "converted" survivors into kills via that test.** The `ver4null` phase confirms it fails twice in that
order with no mutant. After subtracting those, VER-4 found nothing.

Naive mode also had **2 cross-mutant leaks** (f0648c2b2c, 056a087a14), both failing `test_bytes_proper_sentinel[data0]`
with `assert -1 == 1`. Its parametrize argument is `io.StringIO("one\ntwo")`, created **once at collection**. The
first run consumes it, so the test can't be re-run in the same process. In the audited pipeline, confirmation caught
it (confirm-failed), the mutant was re-run fresh and the worker recycled. One import-time mutant (**26bbe04326**) changed
the *collected test set* (`test_exceptions.py::test_response_body[PreconditionFailed]` disappeared, because the
parametrize list is built from the mutated module). The harness reported it as a tool error. It was also killed.

### Findings beyond the disagreement count

1. **Test order is the biggest hazard, and in-process state is not.** The single worst distortion in the spike came from
   one test-pollution bug in werkzeug's suite (above), which no oracle-vs-warm comparison of *in-process switching*
   would catch: it bites *fresh* interpreters too, whenever lysis reorders the suite. PERF-3's fastest-first order is
   used by the warm path, escalations, import-time mutants and VER-4. It turned a passing suite into a failing one on
   1 of 3 projects. The warm path got away with it only because body mutants run small covering sets that rarely
   contain both tests.
2. **Timeouts dominate both the disagreements and the cost.** The 42 timeout-related disagreements come from two
   opposite mistakes. The oracle runs every covering test and so finds hangs the warm path never reaches. The warm
   budget (10× passing duration, capped at 60 s) is too tight for *failing* tests, which can be much slower than
   passing ones: subtest-heavy unittest tests format thousands of tracebacks. On more-itertools the 27 timeout
   escalations cost 16.7 of the 20.6 min spent on body mutants. Each waits for the budget, recycles the worker, then
   waits up to 2× the budget again fresh.
   - Earlier in the spike, full-suite budgets were derived from coverage-mode durations (dateutil: 130 s in coverage
     mode vs 17 s plain). rrule import-time mutants that hang then cost 451 s each until the budget was re-based on
     4× the plain suite.
   - Budgets must come from the harness's own no-mutant run, not from `pytest` or coverage mode.
3. **Overhead, measured on an idle machine (best of 3), and the harness's own cost.**
   - **Instrumented, no mutant active vs the uninstrumented harness:**

     | Project | Ratio |
     |---|---|
     | more-itertools | 1.06× |
     | dateutil | 1.10× |
     | werkzeug | 1.03× |

     This is the price of inline guards in every mutated expression, at INS-6's 1.1× limit on dateutil. Worker
     startup grows by 0.2 s, 3.4 s and 0.6 s respectively, because the instrumenter parses and rewrites every module.
   - **Coverage mode** (a Recorder compare at every point) costs 1.68×, 1.34× and 1.01×.
   - **The harness's per-test protocol** costs nothing on more-itertools (16.7 s vs 17.3 s for `pytest`, collection
     included) or werkzeug (5.1 s vs 7.3 s). On dateutil it is **3× slower** (52.5 s vs 17.1 s). The likely cause,
     not verified: each test runs through `pytest_runtest_protocol(item, nextitem=None)`, which tears down every
     fixture scope after every test, and dateutil has 5,318 mostly tiny tests.
   - That overhead lands on every full-suite operation: VER-4, import-time mutants and the null runs. Passing the
     real `nextitem` within a run would keep fixtures alive between consecutive tests (PERF-1).
   - **Load multiplies everything by 2–3×.** The same harness full suite took 45–60 s (more-itertools) and 110–118 s
     (dateutil) while the oracle pool and the other projects' runs were active. Every wall-time and timeout number in
     the results table except the timing rows was measured under that kind of load.
4. **VER-4 as specified is the most expensive thing in the pipeline and found almost nothing.** It re-ran 247
   survivors against the full suite in fresh interpreters.
   - Cost per survivor, measured under a pool of 8: 64 s (more-itertools), 163 s (dateutil), 9 s (werkzeug). In
     total 67, 190 and 17 worker-minutes, against audited pipelines of 35, 31 and 5 minutes.
   - At idle-machine suite times (startup plus instrumented suite) it would be about 20, 73 and 15 minutes: still
     0.6×, 2.4× and 3.2× the audited pipeline.
   - Yield: 1 conversion (the random test) and 114 false kills (werkzeug ordering).
   - dateutil and more-itertools also needed the `ver4retry` phase: 87 VER-4 runs timed out at 102–106 s because
     the harness full suite under load is 45–118 s. With 3× the null run plus 30 s, all 87 survived.
   - The schemata spike's toy needed VER-4 (a stale-cache false survivor). Here no such survivor appeared in 247.
     Keep it, but sampled, in suite order, and with a same-order null run.
5. **Confirmation (VER-3) caught every leak that occurred.** The dateutil tz caches showed up as 8 confirm-failed
   escalations plus 1 not-activated; werkzeug's non-rerunnable test as 1. Recycling then stopped the leak spreading.
   Naive mode, without those, produced 4 wrong verdicts. **A confirm-failed is mostly *self*-poisoning:** the mutant
   poisoned a cache that its own killing test reads on re-run. All 8 were still kills fresh, so escalation (not
   "suspect, discard") is the right handling.
6. **"Function-body" is not "runs after collection".** 8 of 750 body mutants (1.1%) sit in code that test modules
   execute at import, in parametrize lists and module-level fixtures. Warm switching cannot reproduce a collection
   failure. The coverage run already knows which points are reached during collection: it records import-time reach
   for exactly this. Routing those to fresh, or classifying their warm kill as "killed (collection-time)", makes warm
   and fresh agree.
7. **Some tests can't be run twice in one process.** werkzeug's `test_bytes_proper_sentinel[data0]` consumes a
   collection-time `StringIO`. The audit handled it, but at a cost: every mutant whose covering set includes such a
   test pays a confirm-failed escalation. Running each test twice in the baseline (VER-7) would find these up front so
   they can be routed fresh or flagged.
8. **Mutants can change the collected test set.** One werkzeug import-time mutant removed a parametrized test ID.
   The harness reported it as a tool error, because a requested node ID was missing. lysis needs a verdict for it:
   killed, since the suite observably changed, or unviable.
9. **Subtests and plugins need pytest's public protocol.** The previous prototype called
   `_pytest.runner.runtestprotocol(log=False)`.
   - That call returns no subtest reports, so a mutant killed only in subtests scored as survived. A probe confirmed
     this; it is relevant to more-itertools' 21,194 subtests.
   - It also skips `pytest_runtest_protocol` hookwrappers: 14 werkzeug tests failed in coverage mode because their
     `filterwarnings` marks weren't applied.
   - Fixed by calling `item.ihook.pytest_runtest_protocol` and collecting failures from `pytest_runtest_logreport`.
10. **Randomness.** One more-itertools test draws from unseeded `random`. Whether a mutant is killed then depends on
    the run. lysis should seed `random` per test (as pytest-randomly does) or flag tests whose verdict varies.
11. **`-I` disables `PYTHONDONTWRITEBYTECODE`.** Isolated mode implies `-E`, so the first plain runs wrote
    `__pycache__` into the project trees. These were caught by the tree hash and deleted, and the hashes then matched
    again. Use `-B` / `sys.dont_write_bytecode`.
12. **Oracle wall time.** Per project with a pool of 8: 637 s, 1,209 s and 531 s for 280 mutants. That is under the
    30-minute bound, so no sample was shrunk. dateutil came closest, because rrule mutants that hang are each held to
    their budget.

### Instrumentation failures (COV-1)

| Count | Item |
|---|---|
| **0** | modules whose instrumented compile failed. 74 modules across the three packages; the overlay's fallback to original code was never taken (`instrument_errors` in `results/*/baseline.json`) |
| 0 | duplicate mutant IDs |
| 0 | tests failing in coverage mode (after the public-hook fix; 14 werkzeug tests before it, see finding 9) |
| 0 | modules imported only after collection ("late imports": coverage mode's instrumented set equals collection's) |
| 29 / 132 / 370 | body mutants no test reaches. They are excluded from the sample and listed as uncovered, not misclassified |
| 0 / 0 / 2 | import-time mutants never reached during collection (werkzeug: the `if __name__ == "__main__"` block of `werkzeug.testapp`, a module no test imports at collection) |
| 8 | **misclassified region**: "runtime" points that run during collection (finding 6) |
| 1 | **collected-set change** reported as a tool error (finding 8) |
| 2 | **latent** instrumenter bugs, found by reading `mutate.py` and probing it, not triggered by these projects: (1) mutating a numeric literal inside a `match` *pattern* produces `ValueError: patterns may only match literals and attribute lookups`. Compiling would fail and the overlay would fall back, leaving the **whole module** uninstrumented. more-itertools' one `match` uses string patterns, which aren't mutated. (2) a 3.12 `type X = ...` value is lazily evaluated: it is classified import-time but only activates on first `__value__` access, so the collection-time recorder would miss it |

Skips: none, beyond the deselections in Setup, which apply to all three verdicts equally.

## Proposed requirement changes

These are proposals only; the requirements doc was not edited.

| Req | Change |
|---|---|
| EXE-1 | **Keep the default.** Add: function-body mutation points that the coverage run sees reached *during collection* (module-level parametrize lists, fixtures built at import) are routed to the fresh-import worker like import-time mutants. This was 1.1% of body mutants here. |
| VER-1 | Add a verdict, or a rule, for a mutant that **changes the collected test set**: tests appear or disappear, or parametrize IDs change. Proposed: *killed (collection)*, distinct from *unviable* (collection error). Also define how a warm-path kill of a collection-time point is reported when the fresh path would say *unviable*. |
| VER-3 | Make "equivalent worker state" for import-time and escalated kills **the same tests in the same order without the mutant**, not "the pristine baseline run": the baseline ran in a different order. werkzeug: 24/30 import-time kills came from an order-dependent test that fails with no mutant in fastest-first order. A null run per distinct order can be cached. |
| VER-4 | Default to **sample**, not all: 247 survivors cost 0.6–3× the whole audited pipeline (idle-machine estimate; 2–6× measured under load) and yielded one random-test conversion. The VER-4 run must use **suite order** (or confirm each conversion against a no-mutant run in the same order) and a budget derived from the harness's own full-suite time. Unconfirmed conversions are *suspect*. |
| VER-7 | Baseline: also run **each test twice in one worker**. A test that passes once and fails on re-run (werkzeug's collection-time `StringIO`) is not re-runnable in-process; route mutants it covers to fresh, or drop it from warm covering sets and report it. Add **order sensitivity**: when lysis reorders the suite (PERF-3), the baseline must pass in that order too, or lysis falls back to suite order and reports it. |
| VER-7 / new | Seed `random` (and `numpy.random`, if loaded) per test deterministically, or flag tests whose outcome changes between repeat runs under the same mutant. |
| VER-8 / PERF-5 | Calibrate budgets on **the harness's own no-mutant run** (not plain `pytest`, not coverage mode), and allow extra slack for *failing* tests: a failing subtest-heavy test can be 10–100× slower than when it passes. A warm timeout should first be re-run warm with more slack before escalating. On more-itertools, timeout escalations were 81% of body-mutant time, and 8 of them were wrong. |
| VER-10 | Keep, and record which escalations were **self-poisoning** (confirm-failed but still killed fresh: 8/8 on dateutil) vs genuine suspects. That tells users whether a cache is the cause. |
| PERF-3 | Fastest-first reordering is allowed only after the order-safety check in VER-7; otherwise use suite order. Keep "stop at first confirmed kill". The oracle's run-everything mode is what turned kills into timeouts. |
| PERF-1 / INS-6 | Per-test protocol calls with `nextitem=None` probably tear down module and session fixtures after every test. On dateutil the harness ran the full suite 3× slower than `pytest`. Run consecutive tests with their real `nextitem`, and tear down only at a mutant boundary. Inline guards with no mutant active cost 1.03–1.10×, right at INS-6's 1.1× on dateutil. That supports INS-6's per-function activation (`__code__` swap) on speed grounds as well as identity. |
| INS-5 | Make explicit: run items through the **public `pytest_runtest_protocol` hook** and collect outcomes from `pytest_runtest_logreport`. The private `runtestprotocol` drops subtest reports (false survivors) and skips hookwrappers (`filterwarnings` marks). |
| EXE-4 | Add: bytecode writing is disabled with `-B` / `sys.dont_write_bytecode`. `-I` silently ignores `PYTHONDONTWRITEBYTECODE`. Verify with a tree hash in CI. |
| COV-1 | Instrumenter must not mutate inside `match` **patterns**: a failure there falls back and leaves the whole module uninstrumented. Treat PEP 695 `type` alias values as lazily evaluated, not import-time. Both are latent, not triggered by these projects. |
| VER-9 | Trust report additions: order-safety check result, non-re-runnable tests, collection-time points routed fresh, self-poisoning escalations, VER-4 conversions confirmed vs rejected. |

## Still unanswered

- **Projects with heavier global state.** All three are libraries. None had a plugin registry mutated at runtime, a
  database, threads, or a framework app object. Something like a Django or Flask app with a session-scoped DB fixture
  is the next test of the audit layer. 0 missed leaks in 750 bounds the miss rate at roughly ≤0.4% (95%, rule of
  three) *for projects like these*.
- **Linux and macOS.** Everything ran on Windows. werkzeug's pollution only fails on Windows (`\` is a separator);
  other order bugs will differ by platform.
- **The oracle is instrumented.** (c) uses the same overlay, so an instrumentation bug that changes behaviour would
  appear on both sides. A source-rewrite oracle (mutant written to a temporary copy) on a subsample would close this.
- **Sample size.** 250 body mutants per project gives wide intervals on rare events. The import-time sample is small
  (30) and concentrated: 19/30 of dateutil's sit in rrule's month tables.
- **Out of scope, noted only:** the fork accelerator (EXE-2/3); `__code__` swapping instead of inline guards
  (INS-6): the guards cost 3–10% here, so swapping would buy speed as well as identity (INS-3);
  `sys.monitoring`-based coverage (the Recorder coverage run cost 1.0–1.7× a plain harness run); xdist; and
  subprocess propagation (EXE-6): werkzeug's 25 `dev_server` tests were deselected and would need it.
- **The real `nextitem` fix (PERF-1)** was not tried. How much of dateutil's 3× harness overhead it recovers is
  unmeasured.

## How to run

```
# scratch: clones + venvs (see Setup); the supervisor runs with the PROJECT's venv python so ast ids match the workers
<scratch>/venv-<p>/Scripts/python.exe -I -B run_real.py --project <mit|dateutil|werkzeug> --scratch <scratch> --phase all
python report.py            # the results table, from results/*/summary.json etc.
python details.py <p>       # every disagreement with its explanation runs
```

| File | Role |
|---|---|
| `lysis_spike/` | the previous prototype, changed only where it blocked the run: `worker.py` (public `pytest_runtest_protocol` hook instead of `_pytest.runner.runtestprotocol`, failures harvested from `pytest_runtest_logreport`, `--src`, `--pytest-args`, `--no-instrument`, run-all mode), `overlay.py` (record instrumentation errors, fall back to original code) |
| `run_real.py` | supervisor: phases `map baseline sample audited ver4 ver4null ver4retry naive oracle analyze resummarize timing` |
| `report.py`, `details.py` | aggregation for this README |
| `results/<p>/` | every phase's raw output (JSON) |
