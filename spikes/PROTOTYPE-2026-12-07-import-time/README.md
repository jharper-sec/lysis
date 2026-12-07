# PROTOTYPE: lysis import-time spike (7 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/import-time-2026-12-07`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/` (files over
> 1 MB gzipped). It reuses the mutant generator and the activation probe of the code-swap spike and adds a one-shot
> fresh-import worker, a reach recorder and a static binding analysis.

## The question

Every earlier spike sent import-time mutants (module-, class-, decorator- and default-argument code; EXE-1) to a
fresh-import worker running **the whole suite**. In the real-projects spike that cost 28.7 s (more-itertools), 39.4 s
(dateutil) and 6.5 s (werkzeug) per mutant, against 0.07–0.26 s median for a warm body mutant. Import-time mutants
are 2–10 % of mutants but, at those prices, most of a run's wall time. v0.10 has only an S-priority answer, PERF-7:
"run only the tests whose import graph includes the mutated module".

**Can a fresh-import run be given only a selected subset of tests without missing anything the whole suite
detects, and how much does that save?** Specifically:

- **PERF-7.** How much does import-graph selection actually select?
- Is there a finer selection that stays sound, built from data lysis already records (PERF-2's coverage run)?
- **VER-1.** How often do import-time mutants change collection (*killed (collection)*) or break the import
  (*unviable*), and does selection still see it?
- **VER-3.** What does kill confirmation cost when each mutant runs its own test subset?
- **PERF-3 / PERF-5.** What do test order and budgets do on the fresh path?

## Verdict

**Selection works and should be an M requirement, but not by import graph. Binding reach (S2) missed no detection
in 213 sampled import-time mutants on four projects. It cut fresh-path cost 1.3–3.8×, mostly by also keeping suite
order. After selection, interpreter start-up and collection are the floor (4–9 s per mutant), so import-time
mutants still cost more than the warm body path on every project where that was measured.**

1. **PERF-7 as written barely selects.** A package's `__init__` imports most of it, so almost every test file
   "imports" every module: the import graph kept 80 % of werkzeug's tests, 47 % of dateutil's (24 % for
   `rrule`), and 100 % of pint's and more-itertools'. Intersecting it with binding reach (S3) changed the
   selection by at most 1 %.
2. **Binding reach (S2) is sound on this sample and much tighter.** S2 selects the tests whose run executes
   project code that reads a name the mutated statement can change (with a static closure over import-time data
   flow), plus collection readers, plus fixture set-ups attributed to every test that uses the fixture. Mean
   selection: 20 % (werkzeug), 28 % (dateutil), 65 % (pint), 6 % (more-itertools). Against a whole-suite,
   no-stop ground truth (G), S2 lost **no detection** on 213 mutants: 59 kills, 7 *killed (collection)*,
   24 *unviable*. Every G kill had a killing test inside the selection. Two pint mutants came out *suspect*, not
   *killed*: a subset broke one of pint's known order-unsafe tests, and VER-3 caught it (finding 6).
3. **The data comes almost free.** Reach is recorded with `sys.monitoring` `PY_START` (first call per code object
   per context, then `DISABLE`), so a reach run cost 0.88–1.05× a plain run on three projects and 1.93× on
   dateutil (5,437 contexts). It is the same pass as PERF-2's coverage run.
4. **Order is as big a lever as selection.** Fastest-first across the whole suite (PERF-3) re-creates module- and
   class-scoped fixtures, so a no-mutant run took 106 s instead of 38 s (dateutil) and 549 s instead of 144 s
   (pint, which is also not order-safe). Survivors run everything, so on dateutil a survivor cost 100.6 s
   fastest-first on the full suite, 51.3 s fastest-first on S3, and **22.5 s in suite order on S3** (quiet
   machine). The budget mistake in finding 7 came from the same effect.
5. **Start-up is the floor.** With selection in place, start-up plus collection was 4.3 of 5.9 s (werkzeug),
   7 of 27 s (dateutil) and 3.3 of 20.5 s (more-itertools) per mutant. Projected over every import-time mutant
   (quiet-machine means), the fresh path drops from 45 to 20 min (werkzeug), 180 to 48 min (dateutil), 48 to 36 min
   (pint) and 47 to 24 min (more-itertools). The warm body path for werkzeug, dateutil and more-itertools was 4, 36 and 21 min in the
   real-projects spike, so import-time mutants remain the larger share of the run on all three.
6. **VER-1 / VER-3 on the fresh path.**
   - 11 % of sampled import-time mutants (24 of 213) make the mutated module fail to import. All but one break
     their own module, so a plain `import` would show them before any test runs.
   - The one exception (dateutil `tz/tz.py:30`, `timedelta(0)` → `timedelta(1)`) imports cleanly, and a *test
     module's* import-time code raises. That is *killed (collection)*, not *unviable*.
   - 7 werkzeug mutants (exception codes) changed the collected test set: parametrize ids collide and 2 tests
     disappear. Selection must collect those test files, and S2 does via collection readers.
   - Confirming a kill by re-running only the prefix up to the killer was cheaper than a whole-selection run cached
     per order on 3 of 4 projects (37 vs 45 s, 247 vs 730 s, 35 vs 90 s), and needs no cache.
   - Subsets are not order-safe: pint's `test_issues86b` fails in any S2 subset that drops the earlier test it
     depends on. VER-3 marked both affected mutants *suspect*. VER-10's escalation to a suite-order full run
     recovers the real kill (`9582b113fb`), at S0's cost.
7. **PERF-5: a budget must come from the same order.** The harness first calibrated every budget on the
   suite-order null run. That made 18 of dateutil's 63 S0 runs "time out", because fastest-first needs 106 s,
   not 38 s. Ground-truth runs, which do not stop at the first failure, also timed out where many failing tests
   ran slowly. After VER-8-style re-runs (twice the budget, low parallelism), **all 67 timeouts (21 G, 46
   strategy runs) were artefacts.** The final verdicts contain no timeout.

The tree hashes of all four projects were identical before and after every phase (`results/*/treehash.log`).

## What the prototype implements

| File | What it does |
|---|---|
| `lysis_spike/mutate.py`, `switch.py` | Unchanged from the code-swap/subprocess spikes: operator set, content-based ids, `Applier`. |
| `lysis_spike/probe.py` | The code-swap spike's `ProbeApplier`: applies one mutant as plain code with an activation probe next to it (VER-5); `code_info` for the reach map. |
| `lysis_spike/fresh.py` | One-shot fresh-import worker. A `sys.meta_path` finder serves the mutated module (probe compiled in) **before** import; collects the given paths; runs the given node ids in the given order through `pytest_runtest_protocol` with the real `nextitem`; optional stop at first failure. Reach mode: `sys.monitoring` `PY_START` → per context the set of code objects run (`pre`, `collect:<file>`, `fix:<scope:baseid::name>`, `test:<nodeid>`), switching context on `pytest_make_collect_report` (Module) and `pytest_fixture_setup` (wrapper), plus each test's fixture closure. |
| `lysis_spike/importsel.py` | Static side. *Units*: each import-time piece of code (simple statement, def header, class header, class-body statement, compound header) with `binds` and `reads`. `mutant_unit` finds the mutated one; `closure` grows B over every unit of the package **and** of the test modules and conftests until no unit reading B binds a new name. Rules learned during the spike: a method-call receiver bound by an import (`datetime.timedelta(0)`) is not mutated; dunder names are never matched by name. |
| `run_import.py` | Phases `map null reach graph sample truth select strat retime confirmp ablate timing analyze`. |
| `report.py` | `results/report.md`. |

### Strategies

| | Tests run in the fresh-import worker | Order | Stop |
|---|---|---|---|
| **G** (ground truth) | whole suite | suite | no: every test runs |
| **S0** (today) | whole suite | fastest-first where order-safe (VER-7b), else suite | first failure |
| **S1** (PERF-7) | test files whose import graph contains the module: target modules in `sys.modules` after the file runs alone in a fresh interpreter | as S0 | first failure |
| **S2** (binding reach) | see below | as S0 | first failure |
| **S3** | S1 ∩ S2 | as S0 | first failure |
| **S3s** (timing phase only) | S3 | suite | first failure |

S2 for a mutant in unit *u* of module *M*:
1. B0 = `binds(u)`; B\* = closure of B0 over all import-time units; names for matching = B\* minus dunders.
2. Matching code = every *function* code object in the project whose `co_names` contain a matching name, plus
   every function code object defined inside *u* (the function whose default or decorator changed, the methods of
   a class-body statement).
3. Selected = tests whose `test:` context, or the `fix:` context of any fixture in their closure, ran matching code;
   every test of a file whose `collect:` context ran matching code or whose import-time units read B\* (statically),
   and of every file under a conftest that does; and **every test** if matching code ran in `pre` (conftest imports,
   session start), where a value built at import can flow anywhere.

Verdicts (VER-1) compare a run with the suite-order null run restricted to the collected files: a collection error
is *unviable*, a different collected set *killed (collection)*, a failing test *killed* (*suspect* if the killer
also fails in the no-mutant run of the same order, VER-3), no probe hit *not activated*, an empty selection
*no coverage*.

## Setup

| Project | Pin | Python | Suite | Why |
|---|---|---|---|---|
| werkzeug | 3.1.9 (6604c3b) | 3.13.1 | 956 tests (`-m "not dev_server"`), 16 s | class-level constants (exception codes) feeding parametrize lists; fastest-first not order-safe |
| python-dateutil | 4.0.0 (a78cbd8) | 3.13.1 | 5,318 tests (`--ignore=tests/property`, 2 deselected), 38 s | large module-level tables (`rrule` masks), tz singletons, test data built at collection |
| pint | 0.26.2 (af817a6) | 3.13.1 | 2,690 tests (benchmarks ignored, no numpy), 144 s | the package builds registries and classes at import; session-scoped registry; 6 order-unsafe tests |
| more-itertools | 11.2.1 (4aeb433) | 3.13.1 | 765 tests, 41 s | functional library: default arguments and module constants |

Clones and venvs in the session scratchpad; workers run with `-B -P`, `PYTHONHASHSEED=0`, a per-run `TEMP`,
`-p no:cacheprovider`. The two suite-order null runs of each project agreed exactly (no flaky test, same collected
set). Sample: up to 60 import-time mutants per project, stratified by unit kind (seeded; pint has only 25 reached).
Runs used a pool of 5–6 per project with up to three projects at once on a 16-core laptop (Windows 11, Core Ultra 9
185H), so the main-run walls are **under load**. The `timing` phase re-measured S0, S3 and S3s on a seeded subset
(12/12/8/12 mutants) at pool 2 with nothing else running.

## Results

Main runs (under load; all timeouts re-run per VER-8 and resolved):

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| Mutants (body / import-time) | 1680 / 186 | 2866 / 198 | 1596 / 26 | 1200 / 80 |
| Sampled import-time | 63 | 63 | 25 | 62 |
| G verdicts | survived 41, killed 9, killed (collection) 7, unviable 6 | killed 28, unviable 18, survived 17 | survived 18, killed 7 | survived 47, killed 15 |
| Mean selected: S1 / S2 / S3 | 80 % / 20 % / 20 % | 47 % / 28 % / 27 % | 100 % / 65 % / 65 % | 100 % / 6 % / 6 % |
| Detections lost vs G: S0 / S1 / S2 / S3 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 | 0 / 0 / 0 (1 *suspect*) / 0 (1 *suspect*) | 0 / 0 / 0 / 0 |
| Other label differences (S2) | 0 | 0 | 4 *no coverage* where G says survived (numpy wrappers; numpy absent), 1 more *suspect* | 0 |
| S2 fell back to every test (`pre`) | 0 | 1 | 4 | 0 |
| Wall per mutant: S0 / S1 / S2 / S3 | 18.4 / 14.4 / 5.9 / 5.9 s | 52.0 / 32.7 / 28.1 / 27.1 s | 164 / 155 / 107 / 93 s | 40.0 / 40.5 / 20.5 / 20.9 s |
| S2 start-up + collection | 4.3 s | 7.4 s | 8.7 s | 3.3 s |
| Reach run (once) vs null | 1.05× | 1.93× | 1.05× | 0.88× |
| VER-3 (S2): selection cached per order / prefix to killer | 7 runs 45 s / 9 runs 37 s | 9 runs 730 s / 21 runs 247 s | 3 runs 271 s / 7 runs 419 s | 13 runs 90 s / 13 runs 35 s |

Quiet machine (`timing`, pool 2; mean wall per mutant, survivors / detected in brackets):

| | werkzeug (12) | dateutil (12) | pint (8) | more-itertools (12) |
|---|---|---|---|---|
| S0 | 14.4 s (17.5 / 8.1) | 54.4 s (100.6 / 8.2) | 111.6 s (113.0 / 101.9) | 35.0 s (41.2 / 4.0) |
| S3 | 6.3 s (6.5 / 5.8) | 28.5 s (51.3 / 5.8) | 82.4 s (79.9 / 100.2) | 18.0 s (20.8 / 4.0) |
| S3s (suite order) | 6.4 s (6.5 / 6.1) | **14.5 s (22.5 / 6.4)** | 83.5 s (81.4 / 98.8) | 18.5 s (20.3 / 9.2) |
| Best vs S0 | 2.3× | 3.8× | 1.3× | 1.9× |
| All import-time mutants, S0 → best | 45 → 20 min | 180 → 48 min | 48 → 36 min | 47 → 24 min |
| Body mutants, warm (real-projects spike) | 4 min | 36 min | — | 21 min |

S3 and S3s are the same order on werkzeug and pint (fastest-first is not order-safe there). On pint 8/8 detection
agreed with G only after VER-3 (the subset kill of `6ec84ede97` is the order-unsafe test again).

Ablation (`ablate`: drop one S2 component; does the selection still hold a test that detects each G-detected
mutant?):

| Dropped | werkzeug (22) | dateutil (46) | pint (7) | more-itertools (15) |
|---|---|---|---|---|
| name matching | 6 lost | 36 lost | 5 lost | 1 lost |
| static closure | 0 | 1 lost | 0 | 0 |
| fixture attribution | 0 (−0 %) | 0 | 0 (selection −40 %) | 0 |
| collection readers | 0 (−11 %) | 0 (−15 %) | 0 | 0 (−63 %) |
| code inside the unit | 0 | 0 | 0 | 0 |
| `pre` fallback | 0 | 0 | 0 | 0 |

Name matching carries the recall, and the static closure was needed once (dateutil `814041cac9`). The other
components cost up to 40 % more tests per selection. They lost nothing here, but they are the parts that keep S2
sound on paths this sample did not exercise: werkzeug's 7 *killed (collection)* mutants were selected through both
test reach and collection readers.

## Proposed requirement changes

Proposals only; the requirements doc is not changed by this spike.

- **PERF-7 → M, and change the mechanism.** Import-time mutants run only the tests that can observe the mutated
  unit:
  - tests whose run, or the set-up of a fixture they use, executes project code that reads a name the unit can
    change (closed over import-time data flow in the package and the test modules), or code defined inside the unit;
  - every test of a test module whose collection does;
  - and the whole suite when such code runs at session start or conftest import.
  The data comes from the PERF-2 coverage run, which records, per test, per fixture set-up, per test-module
  collection and per session start, the code objects executed. An import graph alone is not enough: package
  `__init__` modules make it select 47–100 %. Report the selection size and every whole-suite fallback (VER-9).
- **PERF-2.** Add: record executed code objects per context (test call, fixture set-up, test-module collection,
  session start) in the same pass; on CPython 3.12+ use `sys.monitoring`, which cost 0.88–1.93× a plain run here.
- **PERF-3.** Fastest-first reorders only *within* a test module and class, or not at all on the fresh path:
  reordering across modules re-creates higher-scoped fixtures (dateutil 2.8×, pint 3.8× a suite-order run), and a
  survivor pays it in full. In a selected subset keep suite order unless the ordering is measured to be cheaper.
- **PERF-5.** Calibrate each budget on a no-mutant run of the **same order** (suite order vs fastest-first differ
  2.8–3.8×), and give runs that do not stop at the first failure (VER-4 re-runs) the failing-test slack PERF-5
  already describes.
- **VER-1.** Before choosing tests, import the mutated module once in the fresh worker. If the import raises, the
  mutant is *unviable* even when no test would be selected. If the module imports and a test module's collection
  raises, that is *killed (collection)*, not *unviable*.
- **VER-3.** For a fresh-path kill, confirm with a no-mutant run of the prefix up to and including the killer, in the
  same order and with the same collected files. That was cheaper than caching whole-selection runs per order on 3
  of 4 projects. A suite-order whole-suite run is confirmed by the baseline run itself.
- **VER-7.** State that a selected subset, even in suite order, is a new order. A subset kill is confirmed (VER-3)
  and a *suspect* escalates to the full suite in suite order (VER-10).
- **EXE-1 / Open problem 3.** Record that start-up plus collection (3–9 s) is now the floor of an import-time
  mutant, so the next lever is a cheaper fresh interpreter, not fewer tests.

## Still unanswered

- **Start-up.** The remaining cost is the interpreter, imports and collection: a snapshot or fork taken before the
  mutated module is imported (POSIX), or collecting only the selected files' conftests, was not tried.
- **Soundness beyond names.** S2 matches by name, so `getattr` with a computed string, C code reading a module
  attribute, `from M import *` re-exports under another name and values smuggled through containers built at
  import are covered only by the `pre` fallback and by luck. The sample had no counter-example. The 4 projects had
  no plugin- or entry-point-driven test generation.
- **Children.** Reach in child interpreters (EXE-6) was not recorded; werkzeug's `dev_server` tests were
  deselected.
- **Staleness.** The reach map is only as current as the last coverage run; how PERF-4's invalidation should treat
  it (a test or fixture edit, an import-time edit that adds readers) was not tested.
- **Linux/macOS, and suites with real survivor misclassification.** Windows only, CPython 3.13.1.

## How to run

```sh
# per project: clone at the pin into <scratch>/clones/<dir>, venv at <scratch>/venv-<name> with its test deps
#   dateutil: pytest pytest-cov freezegun hypothesis attrs six; werkzeug: pytest pytest-timeout cffi cryptography
#   ephemeral-port-reserve watchdog markupsafe; pint: pytest pytest-subtests platformdirs typing_extensions
#   flexcache flexparser; mit: pytest
<venv>/python -B run_import.py --project werkzeug --phase map,null,reach,graph,sample,select
<venv>/python -B run_import.py --project werkzeug --phase truth,strat,retime,confirmp,ablate,analyze --pool 6
<venv>/python -B run_import.py --project werkzeug --phase timing --pool 2      # quiet machine
python report.py > results/report.md
```
