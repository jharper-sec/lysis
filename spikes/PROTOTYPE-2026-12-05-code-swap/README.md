# PROTOTYPE: lysis code-swap spike (5 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/code-swap-2026-12-05`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/<project>/`,
> plus a small conformance suite in `conformance/`. It starts from the session-fixtures prototype
> (`spike/session-fixtures-2026-12-05`).

## The question

INS-6 (v0.7) says mutants are activated **per function, for example by swapping the function's code object, not
guarded inline throughout the program**. Every earlier spike used inline guards. The real-projects spike listed
"an implementation of per-function code swapping (INS-6)" as still open.

**Can code-object swapping replace inline guards in the warm worker?** Specifically:
- Do verdicts stay the same under the v0.7 audits?
- Do INS-1/3/4 hold?
- Is there activation evidence for VER-5?
- Which function-body mutation points can it not reach, and what does it cost?

## Verdict

**Yes. Code-object swapping can replace inline guards in the warm worker. It should, because it is the only one of
the two that meets INS-6's overhead budget.**

- **Verdicts are identical.** 1,000 sampled function-body mutants in five real projects had 0 guard/swap
  disagreements and 0 killed/survived flips, including 300 mutants in nested functions, lambdas and generator
  expressions. On the oracle subset (200 mutants, fresh interpreter) both variants disagreed on the same single
  mutant, a test-order effect.
- **Every sampled mutant was reached.** 911 were swapped directly into a live function and 77 through the enclosing
  function that creates the closure, lambda or generator expression. 0 were unreachable and 0 were stale. Activation
  counts matched guard's on 971 of 980 comparable mutants; the 9 differences go both ways (state effects, not missed
  copies).
- **INS-1, INS-3 and INS-4 hold** on CPython 3.11–3.14: 0 violations in a 101-mutant conformance suite. Function
  objects keep their identity because only `__code__` changes. With no mutant active the code under test is the
  original.
- **Swap meets INS-6's budget; guards break it.** With no mutant active, on an idle machine:
  - inline guards cost **1.46× on dateutil and 1.16× on more-itertools** (confirmed in steady state: 1.49× and
    1.17×), over the 1.1× limit, and 1.00–1.07× elsewhere;
  - swap cost 0.99–1.01× everywhere.
  - Swap pays instead per mutant: 8–49 ms in lean mode (median), most of it compiling the mutant.
- **`match` patterns become mutable in process.** The guard instrumenter cannot put a switch in a pattern; swap
  compiles the mutant pattern into the function. Its activation evidence is weaker (the `match` ran).
- **Two blind spots, both caught.** Frames that were already running (a generator started before the mutant) and
  code a decorator recompiled can't be swapped. Both show zero activations, so VER-5 escalates them to the fresh
  path; neither occurred in the real-project sample.
- **Three things are required for it to work:**
  1. the live-function index has to be built **before `gc.freeze()`**, or each mutant pays a whole-heap scan
     (141–306 ms instead of 8–49 ms);
  2. closures created while the mutant is active must be reverted at the boundary (88 in 44 runs here; leaving them
     caused stale code in 5 later mutants, but no wrong verdict);
  3. the mutant must be compiled from a shell that keeps the module's imports, or CPython 3.12+ compiles attribute
     calls differently and the code trees don't pair up.

The requirements hold, with INS-6 sharpened from "for example by swapping" to the mechanism, and smaller changes to EXE-1,
COV-1, VER-5, PERF-1, VER-9 and INS-4 (below).

## What the prototype implements

`lysis_spike/swap.py` (about 450 lines) and a `--mode swap` warm worker. The target modules are imported as
plain, uninstrumented code. For each mutant:

1. **Build.** Apply the one mutant to the AST. The traversal is the same as the instrumenter's, so mutant ids are
   the same. Add an activation probe next to the mutated node: `(<switch>.hit(id) and <mutated expr>)`.
   - The probe is not a name. A placeholder constant is replaced in `co_consts` after `compile()`, so there is no
     channel tests can reach (VER-6). The probe exists only in the mutant's code object (VER-5).
   - A mutant in a `match` pattern gets its probe as a statement just before the `match`.
   - Fast path: only the top-level `def`/`class` holding the mutant is compiled, with the module's `import`
     statements (see finding 6).
2. **Diff.** Walk the original and mutant code trees in parallel. The changed code objects are the target
   function and its enclosing code objects. Only function code objects are swapped: class bodies and the module
   have already run.
3. **Find.** Find every live function whose `__code__` matches by (filename, `co_qualname`, `co_firstlineno`) and
   equals the compiled original by value. The live functions come from two places:
   - an **index built right before `gc.freeze()`** after the warm-up (`gc.get_objects()` skips the frozen
     generation afterwards; checked on 3.13 and 3.14);
   - a scan of the objects created since.
4. **Swap.** Assign `f.__code__ = new`, also on every changed *enclosing* function. Closures, lambdas and generator
   expressions it creates from then on carry the mutant ("via enclosing").
5. **Revert.** At the mutant boundary, after teardown and gc:
   - restore every swapped function;
   - revert the **closures created while the mutant was active**, which would otherwise keep the mutant's code (by
     a scan of the unfrozen heap);
   - count generators created under the mutant that are still alive (their frames can't be changed).

Everything else is the v0.7 pipeline from the previous prototype, identical for both variants:
- worker-lifetime session fixtures, the warm-up, then `gc.freeze()` and a boundary `gc.collect()`;
- the narrowed recycle trigger: activation inside a session fixture's set-up, or that set-up raised (activations
  are attributed by a `watch` hook on the switch);
- VER-3, VER-5, VER-7a/b, VER-8 and VER-10 escalation to the same fresh-import path (instrumented, mutant on
  before import);
- the PERF-5 port monitor.

## Setup

**Machine.** Windows 11 Pro (22 logical CPUs, 64 GB). Real projects ran on CPython 3.13.1, the conformance
suite on CPython 3.11.14, 3.12.5, 3.13.1 and 3.14.4.
- The clones and venvs are the earlier spikes' own, used read-only at the same pins.
- Workers run with `-B` / `PYTHONDONTWRITEBYTECODE` and `-p no:cacheprovider`, with each worker's temp
  directory in scratch.
- Every phase checks the clone's tree hash before and after (`results/<project>/treehash.log`): **all
  unchanged**.

| key | project (tag) | why | tests | non-re-runnable (VER-7a) | order safe (VER-7b) |
|---|---|---|---|---|---|
| mit | more-itertools 11.2.1 | 500 of 1200 body mutants in top-level generator functions | 765 | 0 | yes |
| dateutil | python-dateutil 4.0.0 | big classes (`rrule`, the parser): the fast path compiles a whole class | 5318 | 1 | yes |
| werkzeug | werkzeug 3.1.9 | 138 nested defs: decorators, closures built at import time | 956 | 4 | no |
| conn | connexion 3.3.0 | session-scoped app factories build closures from the code under test | 798 | 0 | yes |
| pint | pint 0.26.2 | 515 of 1596 body mutants in nested defs; session `UnitRegistry` | 2690 | 4 | no |

Same pytest arguments as the earlier spikes:
- dateutil ignores `tests/property` and two tests that need an installed distribution;
- werkzeug runs `-m "not dev_server"`;
- conn deselects the network test and three Windows file-URI failures;
- pint runs `-p no:benchmark`, without its benchmarks.

## Method

1. **Map.** For every function-body mutant, build the mutant offline with `swap.py` and record the static
   *shape* of the code object a swap must reach: top-level `def`, method, generator function, nested `def`,
   lambda, genexpr; plus whether the code trees pair up and whether the closure layout changes.
2. **Baseline.** Coverage with fixture attribution (inline-guard coverage worker, as before), two full passes
   per lifetime (VER-7a), and the order-safety check (VER-7b).
3. **Sample**, seeded. 200 covered function-body mutants per project that are not reached during collection
   (import-time and collection-time points take the fresh path in both variants, so they cannot differ). Up to 60
   whose code is *not* a plain top-level def or method (stratum *nested-etc*), the rest plain.
4. **Audited runs.** Each mutant ran under `guard` and `swap`, pool 2 each, the two variants concurrently.
5. **Oracle (c).** Each mutant in a fresh interpreter, its covering tests in suite order, on a seeded subset of
   40 per project. The oracle also ran on every guard/swap disagreement; there were none.
   - The earlier spikes established that audited inline-guard verdicts agree with this oracle (2,100+ mutants).
     So here **swap is compared mutant-by-mutant with guard**, and the oracle anchors both.
6. **Analysis.** Activation counts are compared where both variants ran the same tests to the same outcome
   (survivors, and kills by the same test). Fewer activations under swap would mean it missed a copy of the
   function (*partial reach*). Every disagreement with the oracle is re-run: the oracle again, a no-mutant run, a
   fresh run in warm order, and a clean warm worker of each kind. It is then labelled.
7. **Ablation** (conn): `swap-noborn` leaves the closures created under a mutant unreverted.
8. **Timing.**
   - Full suite with no mutant in one warm worker (plain harness / guard / swap), best of 3.
   - The pure per-mutant switch cost: activate and revert with no tests, after a full pass, on 60 sampled mutants.
     Measured with the frozen-heap index, with it in *lean* mode (no diagnostic generator scan, and the revert scan
     only when nested code was swapped), and without `gc.freeze()`.
   - *Overhead* (mit, dateutil, werkzeug): three consecutive full passes in one worker per mode, to separate the
     first pass (modules imported lazily, which guard mode instruments mid-suite) from the steady state.

**Load.** Pipelines ran up to three projects at a time (at most about 12 pytest processes on 22 logical CPUs),
so the audited costs are under moderate load. The timing phases ran one project at a time. The timing and overhead phases ran one project at a time with nothing else running.

## Results

### 1. Verdicts are identical

| project | mutants | guard≠swap final (flips) | … nested-etc stratum | guard≠oracle (flips) | swap≠oracle (flips) | warm verdict differs | activation counts equal | swap disagreement labels |
|---|---|---|---|---|---|---|---|---|
| mit | 200 | 0 (0) | 0/60 | 1/40 (0) | 1/40 (0) | 2 | 192/192 | test-order effect (fresh in warm order agrees with warm) 1 |
| dateutil | 200 | 0 (0) | 0/60 | 0/40 (0) | 0/40 (0) | 1 | 190/192 | – |
| werkzeug | 200 | 0 (0) | 0/60 | 0/40 (0) | 0/40 (0) | 0 | 198/198 | – |
| conn | 200 | 0 (0) | 0/60 | 0/40 (0) | 0/40 (0) | 0 | 199/199 | – |
| pint | 200 | 0 (0) | 0/60 | 0/40 (0) | 0/40 (0) | 0 | 192/199 | – |

- **0 final disagreements and 0 flips in 1,000 mutants**, 300 of them in nested code, lambdas or generator
  expressions.
- Against the oracle, guard and swap disagreed on the same single mit mutant: both said killed, the oracle said
  timeout. A fresh run in warm order agrees with warm, so this is a test-order effect, the same for both variants.
- The *warm* verdict (before VER-10 escalation) differed on 3 mutants, all warm timeouts under guard that swap ran
  in time. mit's include `subfactorial`'s hot loop, which inline guards slow down (finding 8). After escalation the
  verdicts agree.
- Escalations were the same except for those timeouts. Guard / swap:
  - mit: 7 / 5 timeouts;
  - dateutil: 5 / 4 timeouts and 3 / 3 confirm-failed;
  - werkzeug: 1 / 1 timeout;
  - conn: 1 / 1 timeout and 5 / 5 confirm-failed;
  - pint: 7 / 7 confirm-failed and 14 / 14 non-re-runnable coverage.
  - Session-setup recycles were identical too.
- **Activation counts were equal in 971 of 980 comparable mutants.** All 9 differences (dateutil 1 fewer and 1
  more, pint 6 fewer and 1 more) are mutants with *direct* reach into a single live function and counts in the
  thousands. They go both ways, so they are cache and state effects, not missed copies: swap missed no copy of a
  function.

### 2. Every sampled mutant was reached; nested code through its enclosing function

| project | direct | via enclosing fn | unreachable | not loaded / build error | no swap report (warm timeout/crash) | nested-etc: direct / via | runs with stale live fn | runs creating closures under the mutant | closures reverted | runs leaving live generators | runs with pre-existing generators |
|---|---|---|---|---|---|---|---|---|---|---|---|
| mit | 187 | 8 | 0 | 0 | 5 | 52 / 8 | 0 | 0 | 0 | 0 | 0 |
| dateutil | 194 | 2 | 0 | 0 | 4 | 54 / 2 | 0 | 0 | 0 | 1 | 0 |
| werkzeug | 172 | 26 | 0 | 0 | 2 | 34 / 26 | 0 | 16 | 24 | 0 | 0 |
| conn | 171 | 28 | 0 | 0 | 1 | 32 / 28 | 0 | 19 | 49 | 0 | 0 |
| pint | 187 | 13 | 0 | 0 | 0 | 47 / 13 | 0 | 9 | 15 | 0 | 0 |

- **0 unreachable mutants.** 911 were swapped directly into a live function and 77 reached through their
  enclosing function. The other 12 hit a warm timeout before the swap was reported (escalated as usual).
- Nested `def`s that already exist at index time (closures built at import, e.g. werkzeug's and connexion's
  decorators) are found and swapped directly: 16, 15 and 35 nested defs in werkzeug, conn and pint. Nested code that
  only exists while its parent runs (closures built per call, lambdas, generator expressions) is reached through
  the parent.
- The static map of all 7,775 body mutants found **0 code trees that do not pair up and 0 mutants that change a
  closure's layout** (`co_freevars`), so every mutant could be swapped in principle:

  | project | body mutants | top-level def / method | … of which generator fns (top/method) | nested def | lambda | genexpr | unpairable code trees | closure layout changed | modules guards can't instrument |
  |---|---|---|---|---|---|---|---|---|---|
  | mit | 1200 | 93% | 501 | 58 | 6 | 16 | 0 | 0 | 0 |
  | dateutil | 2866 | 98% | 220 | 15 | 7 | 20 | 0 | 0 | 0 |
  | werkzeug | 1680 | 90% | 44 | 138 | 8 | 10 | 0 | 0 | 0 |
  | conn | 433 | 85% | 29 | 52 | 1 | 8 | 0 | 0 | 0 |
  | pint | 1596 | 65% | 69 | 515 | 9 | 27 | 0 | 0 | 0 |

### 3. Closures created under a mutant must be reverted

Swapping a parent function means every closure it creates while the mutant is active carries the mutant's code.
- 44 runs created such closures: werkzeug 16 runs and 24 closures, conn 19 and 49, pint 9 and 15. Some outlive the
  mutant, for example in an application object a session fixture holds.
- Reverting the parent alone leaves them behind. The **ablation** (`swap-noborn`, conn) left 49 closures from 19
  runs unreverted:
  - Verdicts were unchanged (0 disagreements with swap and with guard).
  - 5 later mutants found a live function that was already a stale mutant (the value check refused to swap it, so
    reach was weaker: 33 via enclosing instead of 28).
  - There was one more confirm-failed escalation (6 instead of 5).
- So the revert is cheap insurance, not a verdict fix in this sample. The leftover code is wrong code running in
  later mutants; on another suite it would be a state leak that only VER-3 catches.
- Generators created under a mutant can't be reverted (their frames hold the code). This happened once (dateutil);
  the generator was not used again.

### 4. What swap can't reach

The conformance suite (`conformance/`: 21 cases plus a `match` module, 101 mutants, CPython 3.11–3.14, each
mutant run plain / guard / swap) found two blind spots, and both are caught:

| case | guard | swap |
|---|---|---|
| a generator started **before** the mutant (`COUNTER`, consumed by later calls) | mutant runs in the existing frame | frame keeps the original code: 0 activations, so VER-5 escalates to fresh |
| code a decorator **re-compiles** (`rewrite`: builds a new code object from the original's) | mutant runs | the new code object matches nothing: *unreachable*, 0 activations, VER-5 escalates |
| one mutant reads the generator's state after the earlier ones | value shifted by the earlier guard mutants | no shift |
| lazy state built under a mutant (`get_scaler`) | leaks into the next case, the same under both | same |
| closures built per call, at import, in a registry; same-line lambdas; `lru_cache`, `singledispatch`, `partial`, `contextmanager`, `dataclass`, `enum`, recursion | same results | same results |
| async functions and async generators | same | same |
| `match` patterns (`confmatch`, 8 mutants) | **the module can't be instrumented** ("patterns may only match literals") | all 8 swapped, activated and killed |

- Zero activations under swap is the signal in both blind spots, so neither can produce a wrong *killed*, and both
  take the fresh path (VER-5, VER-10). Neither occurred in the 1,000 sampled real-project mutants.
- The table shows 3.13; 3.12 and 3.14 are identical. 3.11 has 5 *via enclosing* instead of 2, because it compiles
  comprehensions as separate functions (no PEP 709 inlining).

### 5. INS-1, INS-3 and INS-4 hold

- **0 INS-1/INS-3 violations** on 3.11–3.14: under each active mutant the harness compared `dir()`, `vars()`,
  identity (`is`), `__name__`, `__qualname__`, `__doc__`, signatures and `inspect.getsource()` with the plain run.
  Function objects are never replaced, only their `__code__`, so `mock.patch`, registries and `is` work unchanged.
- Swap mode imports the code under test uninstrumented: with no mutant active the program *is* the original, with
  nothing added to `co_consts`, names or line numbers.
- INS-4's cases (generators with `yield from` return values, async generators, context managers, descriptors,
  dataclasses, enums, annotations) behaved the same under swap as plain and guard.
- **`match` patterns become mutable in process.** The probe goes in a statement just before the `match`, so a
  pattern mutant needs no switch inside the pattern. Its activation evidence is weaker, though: it shows that the
  `match` ran, not that the mutated pattern was tried.

### 6. Build cost: compile a shell, not the module

- Compiling the whole module per mutant cost about 350 ms on more-itertools.
- The fast path compiles a *shell*: every module-level `import` (also inside `if`/`try`/`with`) plus the
  top-level `def` or `class` holding the mutant. Inside a class it keeps only the members on the path to the
  mutant.
- The imports are needed. CPython 3.12+ compiles `x.f()` differently when `x` is bound by an import, so a shell
  without them mismatched the original on about half of werkzeug's and connexion's mutants.
- With them: **0 mismatches on 2,000 mutants**, and a median build of 4–11 ms (dateutil 40 ms) on an idle machine.
  The audited runs used an earlier version that compiled a whole class (dateutil's median build was 93 ms); the
  timing phase uses the narrowed one.
- A build that fails or doesn't pair up falls back to compiling the whole module.

### 7. The live-function index must be built before `gc.freeze()`

- `gc.get_objects()` skips the frozen generation (checked on 3.13 and 3.14). So after PERF-1's `gc.freeze()`, a
  heap scan no longer sees the functions imported and built during the warm-up.
- The worker therefore builds an index of every function from the target files right before freezing: 261–1,311
  functions in 33–132 ms (under load). Per mutant it then scans only the objects created since.
- Without the freeze, every scan walks the whole warm heap (the "no freeze" column below).

### 8. Costs

**Timing.** Idle machine, one project at a time. Full suite with no mutant in a fresh warm worker (best of 3), and the per-mutant switch on 60 sampled mutants with no tests (median ms; *lean* skips the diagnostic generator scan and the revert scan when no nested code was swapped).

| project | suite, plain harness (best of 3) | guard, no mutant | swap, no mutant | startup plain / guard / swap | guard switch round trip ms | swap round trip ms, frozen index | … lean | … no freeze |
|---|---|---|---|---|---|---|---|---|
| mit | 31.61 s | 1.16× | 1.01× | 1.8 / 2.3 / 1.9 s | 0.2 | 29.5 (build 4, scan 2.9, revert 11.0) | 8.4 (build 4, scan 2.8, revert 0.0) | 206.2 (build 5, scan 31.2, revert 88.8) |
| dateutil | 31.05 s | 1.46× | 0.99× | 2.8 / 9.1 / 2.8 s | 0.2 | 78.6 (build 40, scan 5.1, revert 17.0) | 49.0 (build 40, scan 5.0, revert 0.0) | 281.3 (build 39, scan 42.3, revert 110.4) |
| werkzeug | 10.38 s | 1.00× | 1.01× | 3.8 / 4.9 / 3.8 s | 0.1 | 56.5 (build 10, scan 6.1, revert 21.6) | 18.7 (build 9, scan 6.7, revert 0.0) | 141.5 (build 10, scan 24.5, revert 56.3) |
| conn | 44.76 s | 1.00× | 1.01× | 6.5 / 6.1 / 6.5 s | 0.1 | 27.5 (build 5, scan 2.8, revert 10.6) | 9.8 (build 5, scan 2.7, revert 0.0) | 181.5 (build 6, scan 34.3, revert 73.8) |
| pint | 94.22 s | 1.07× | 1.00× | 5.9 / 6.9 / 5.9 s | 0.1 | 59.9 (build 11, scan 6.9, revert 22.4) | 33.9 (build 11, scan 6.7, revert 5.5) | 306.2 (build 11, scan 52.0, revert 125.5) |

- **With no mutant active, guards break INS-6's 1.1× budget on two of five projects** (mit 1.16×, dateutil 1.46×);
  swap runs at 0.99–1.01×.
  - The *overhead* phase ran three consecutive passes in one worker per mode. Passes 2–3 give 1.17× and 1.49× for
    guards (werkzeug 1.03×), so this is the cost of executing the guards, not of instrumenting modules imported
    lazily during the suite.
  - The real-projects spike measured 1.06× and 1.10× for the same projects, against a harness that ran dateutil
    3× slower than `pytest` (per-test teardown, since fixed by PERF-1), which diluted the ratio. 1.10× of 52.5 s is
    about 5 s on top of a 17 s `pytest` run. The remaining gap to 14 s here was not investigated.
- **Guards also cost start-up**: the instrumenter parses and rewrites every module (dateutil +6.3 s per worker).
  Swap start-up equals plain.
- **Per-mutant switch.** Guard: 0.1–0.2 ms (assigning the switch). Swap, lean, with the frozen index: 8–49 ms median.
  Most of that is the build: 4–11 ms, but 40 ms on dateutil, not broken down. Building ahead of time, in another
  process or while the previous mutant runs, would hide it. In full diagnostic mode: 28–79 ms. Without
  `gc.freeze()` (whole-heap scans): 141–306 ms.

**Audited runs (under load, diagnostic mode).**

| project | guard: warm cost/mutant (median) | guard: run wall | swap: warm cost/mutant (median) | swap: run wall | build ms | heap scan ms | activate ms (incl. scan) | revert ms | index at freeze: functions / time |
|---|---|---|---|---|---|---|---|---|---|
| mit | 377 ms | 2558 s | 423 ms | 2502 s | 7 | 7 | 26 | 24 | 261 / 33 ms |
| dateutil | 221 ms | 774 s | 313 ms | 742 s | 93 | 4 | 12 | 10 | 335 / 73 ms |
| werkzeug | 57 ms | 133 s | 174 ms | 121 s | 22 | 12 | 36 | 29 | 1311 / 37 ms |
| conn | 504 ms | 2251 s | 678 ms | 2288 s | 11 | 5 | 15 | 13 | 546 / 57 ms |
| pint | 859 ms | 2058 s | 1218 ms | 1996 s | 37 | 13 | 41 | 31 | 1093 / 132 ms |

- The audited swap worker ran in diagnostic mode: a scan for live generators before and after every mutant, a
  revert scan every time, and (dateutil) whole-class builds. Its median warm cost per mutant was 46–359 ms above
  guard under load. The swap steps (build, activate, revert) account for 50–110 ms of that; the rest was not broken
  down.
- **Run walls were within 10 %** of each other, swap's lower in four of five. The variants ran concurrently, so
  walls are rough.
- Lean mode (below) drops the diagnostics.

## Proposed requirement changes

Proposals only; the requirements doc is unchanged.

1. **INS-6: make swapping the mechanism, and raise it to M.** Proposed text:

   > **Per-function activation and overhead budget.** Function-body mutants are activated by swapping code
   > objects, not by guards placed in the program. The code under test is imported unchanged. To activate a mutant:
   > - compile it;
   > - assign the mutant's code to every live function compiled from the changed code: the function holding the
   >   mutation point and every function that encloses it, found by a value comparison with the original code.
   >
   > At the mutant boundary, every swapped function is restored, and so is every closure created while the mutant
   > was active. Function objects are never replaced (INS-3). A point no swap can reach (a frame that was already
   > running, or code a decorator recompiled) shows no activation and escalates (VER-5, VER-10). Code with no active
   > mutant runs within 1.1× of the original's execution time, as measured on the GOV-2 benchmark.

   - Evidence: identical verdicts on 1,000 mutants, and 0 unreachable mutants in five real projects.
   - Inline guards broke the 1.1× budget on more-itertools (1.16× on an idle machine) and on dateutil (1.46×); swap ran at 0.99–1.01×.
2. **EXE-1:** replace "schemata with in-process mutant switching" with "per-function code swapping (INS-6)". The
   fresh-import path and its routing are unchanged.
3. **COV-1:** `match` patterns no longer need the fresh path. Replace the bracket with: "a pattern mutant's
   activation probe is placed before the `match` statement, and its evidence is recorded as weaker (VER-5)".
   Keep the rule that no switch ever goes where Python accepts only literals.
4. **VER-5:** add "Activation evidence comes from a probe compiled only into the mutant's code, with no name a test
   can reach (VER-6). A swap that reaches no live function, or a probe that never fires, means *not activated*."
5. **PERF-1:**
   - add "The worker indexes the live functions of the code under test right before `gc.freeze()`, because a
     frozen heap is invisible to `gc.get_objects()`; per mutant it scans only objects created since the freeze";
   - add "Mutant code is compiled from a shell (the module's imports plus the top-level definition holding the
     mutant), which can be done ahead of time".
   - Without the index, every swap scans the whole warm heap: 141–306 ms instead of 8–49 ms per mutant.
6. **VER-9:** the trust report records, per mutant:
   - its reach: direct, through an enclosing function, or unreachable;
   - the live functions swapped and any skipped as stale;
   - closures created under the mutant and reverted;
   - generators created under it that are still alive at the boundary.
7. **INS-4 (conformance suite):** add generators started before the mutant, decorators that recompile code,
   closures created per call under a mutant, same-line lambdas, and `match` patterns. Run it on every supported
   CPython: 3.11 already reaches comprehensions differently from 3.12+.
8. **§7:** add a follow-up item for this spike (branch `spike/code-swap-2026-12-05`), and remove "an implementation
   of per-function code swapping (INS-6)" from the real-projects item's open list.

## Still unanswered

- **Linux and macOS.** Everything here ran on Windows.
- **CPython 3.10 and 3.15.** The live-function key uses `co_qualname`, which 3.10 does not have, so 3.10 needs
  another key, for example a path computed from the code tree. 3.15 is untested.
- **Mutants that change a closure's layout.** None of the 7,775 body mutants changed `co_freevars`. QUA-2
  operators that remove an argument or an attribute might, and assigning such code to an existing closure raises
  `ValueError`. The prototype counts that case and would route it fresh, but it never ran.
- **Subprocesses (EXE-6).** A child process imports the original code, so the swap does not reach it. It needs a
  mechanism, such as an import hook in the child that applies the mutant when the module is imported.
- **Frames that are already running.** Generators, coroutines and threads started before the mutant keep the
  original code. VER-5 catches them (0 activations means escalation), but how often real suites hit this is
  unknown: 0 times in this sample.
- **Copies of code objects.** A function built with `types.FunctionType(f.__code__, …)` while the mutant is active
  carries the mutant. Lean mode skips the revert scan when no nested code was swapped, so such a copy would survive
  the boundary. Code cached elsewhere (numba, cloudpickle, a decorator's own copy) is not handled.
- **Per-mutant cost against the cheapest mutants.** The lean round trip (8–49 ms on an idle machine) is small next
  to a typical warm mutant. Mutants whose tests run in a few milliseconds would feel it, unless builds are done
  ahead of time in another process.
- **Costs under load.** The audited per-mutant costs above are under moderate load and in diagnostic mode; lean
  mode in a full audited pipeline was not measured.

## How to run

The harness uses the earlier spikes' clones and venvs in place (`OLD_REAL`, `OLD_SESS` in `run_swap.py`) and
writes logs and temp files to `SCRATCH`. Every phase writes `results/<project>/<phase>.json` and checks the
clone's tree hash.

```
cd spikes/PROTOTYPE-2026-12-05-code-swap
python conformance/run_conformance.py            # INS conformance, CPython 3.11-3.14 via uv
P=conn
python -B run_swap.py --project $P --phase map
python -B run_swap.py --project $P --phase baseline,sample
python -B run_swap.py --project $P --phase audited --variant guard --pool 2
python -B run_swap.py --project $P --phase audited --variant swap --pool 2
python -B run_swap.py --project $P --phase analyze      # oracle on the subset + every disagreement, labels
python -B run_swap.py --project conn --phase audited --variant swap-noborn --pool 2
python -B run_swap.py --project conn --phase ablation
python -B run_swap.py --project $P --phase timing        # run alone, on an idle machine
python -B run_swap.py --project $P --phase overhead      # 3 passes in one worker per mode, idle machine
python report.py                                       # README tables
```

The supervisor runs on any CPython 3.11+; the workers run in each project's venv (3.13.1).
