# PROTOTYPE: lysis end-to-end spike (8 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/end-to-end-2026-12-08`. Main keeps only the validated decisions, which go into the requirements doc after review.
> It is a clean-room build from requirements v0.15: no code was carried over from the earlier spikes. It writes every
> intermediate result to `results/`.

## The question

Eleven spikes have each validated **one mechanism** against an oracle: schemata, code swap, session fixtures,
subprocess propagation, the fork snapshot, the re-import worker, and the per-platform work. None of them has run the pieces
together. v0.15 describes a pipeline (§2: parse → generate → filter → plan → route → warm / fresh → verdict audit →
reports) whose parts constrain each other: routing depends on coverage contexts, confirmation depends on test order,
escalation depends on the warm path's evidence, and budgets depend on the baseline.

**Does the v0.15 architecture work end to end?** Concretely, on a real project:
- Does every mutant reach a final, evidence-backed verdict through the paths v0.15 describes, with no hand-routing?
- Do the final verdicts agree with an oracle that runs each mutant as plain source in a disposable copy?
- Are the requirements complete enough to build from? Where did building it force a decision the doc does not make, or
  show a requirement to be wrong?

## What was built (≈2,400 lines with the oracle and tooling, `lysis_proto/`)

| Stage (§2) | Module | Requirements exercised |
|---|---|---|
| Parse, generate, filter | `mutate.py` | COV-1 (body, module, class, decorator, default), QUA-1 (default tier), QUA-3 (syntax), QUA-5 (duplicates), CI-1 (content ids), COV-3 (skips) |
| Baseline | `supervisor.baseline` | VER-7 (repeat runs under load, re-runnability, order safety), PERF-5 (budgets from lysis's own paths) |
| Coverage | `cov.py` | PERF-2 (`sys.monitoring`, per-context first hit, fixture attribution, collection and session contexts) |
| Plan and route | `plan.py` | EXE-1 routing, PERF-3 order, VER-7b fallback, PERF-7 selection by import-time data flow |
| Warm path | `warm.py`, `swap.py` | EXE-1, INS-6 code swap and closure reversion, VER-5 probe, PERF-1 (warm-up, session fixtures for the worker's lifetime, freeze, boundary GC, recycle triggers), VER-3 in-place confirmation |
| Fresh path | `fresh.py` | EXE-1, EXE-4 overlay with no write and no cache for the mutant, VER-1 *unviable* before test choice, *killed (collection)*, PERF-7 |
| Audit | `supervisor` | VER-2, VER-3 (prefix confirmation, cached per order), VER-4 (sample), VER-8 (low-load re-run with stack dump), VER-10 (escalation) |
| Processes | `procs.py`, `macos.py` | VER-6 (private pipes), EXE-4 (bytecode cache outside the tree), EXE-7 (degraded: process group), VER-1 (macOS exit-code map, crash ports nulled), PERF-5 (load-gated admission) |
| Reports | `report.py` | VER-9 trust report, CI-4 mutation-testing-elements, CI-6 gates, UX-3 `explain` |
| Oracle | `oracle.py` | Not lysis: plain pytest, mutated source in a same-length-path copy, bytecode off, whole suite |

**Deliberately not built** (validated by earlier spikes, or out of scope for "does the pipeline hold together"):
EXE-6 child propagation (so werkzeug's 25 dev-server tests and `test_http_proxy.py` are excluded), the macOS
responsibility reaper and memory poll (EXE-7), the fork and re-import accelerators, sharding, incremental runs
(PERF-4, CI-2, CI-7), diff scoping, suppressions, and every AI-* component.

## Verdict

**Yes: the v15 architecture works end to end. Built as written, it agreed with the oracle on 2,502 of 2,565 werkzeug
mutants (97.5 %). Every disagreement traced to a requirement that is ambiguous or wrong, not to the architecture.
Seven requirement changes (F1–F7, proposed v16, below) bring it to 2,565 of 2,565; F8 and F9 change no verdict.** No hand-routing, no crash, no tool error,
no suspect verdict left, and the project tree was byte-identical after every run.

Setup: werkzeug 3.1.9, pytest 9.2.0, Homebrew CPython 3.14 (framework build), macOS 27.2 on Apple M4, uv venv. All
2,567 default-tier mutants were generated, and 2 were removed as duplicates. The oracle ran each mutant as plain
source in a same-length-path disposable copy, with the whole suite, plain pytest and bytecode off.

| Run | Agreement with oracle | Disagreements |
|---|---|---|
| v15 as written (F2's coverage lookup already applied, from the smoke run) | 2,502 / 2,565 (97.5 %) | 58 from VER-5 probe timing, plus the 5 below |
| v15 + probe fix (F1) | 2,560 / 2,565 (99.8 %) | F3–F7: one each |
| proposed v16 (F1–F7) | **2,565 / 2,565** | none |

Lysis missed no kill the oracle found and claimed no kill the oracle did not, once every timeout was re-confirmed.
The only verdict-class differences left are by design: 9 *killed* where the oracle timed out (a fast killer runs before
the hanging test), 480 *no coverage* and 34 *not activated* against oracle *survived*, and 23 *unviable* against oracle
*killed (collection)*.

### What held, with numbers (final v16 run, `results/werkzeug/tables-v16.md`, `trust-report-v16.md`)

- **Routing (EXE-1) is automatic and cheap.** 1,677 points went warm, 420 fresh (345 import-time and 75 body points
  run during collection) and 468 had no covering test. A warm mutant cost a median of **22 ms** (p95 79 ms), running a
  median of 1 test. A fresh import-time mutant cost a median of **0.28 s**, with the first test reached in 0.13–0.2 s on a
  warm bytecode cache (PERF-6). The oracle cost **5.5 s** per mutant. The full run took 6.3 min, including baseline,
  coverage, VER-8 and VER-4. The 75.8 s execute phase compares with 31 min for the oracle on 8 workers.
- **Code swap (INS-6)** reached every activated body point: 1,596 directly and 71 through an enclosing function. It
  reverted 360 closures created under a mutant and saw 9 generators alive at the boundary. A swap cost a median of
  4.2 ms, and the boundary `gc.collect()` on the frozen heap 0.75 ms (PERF-1).
- **Audit layer (VER-3, VER-8, VER-10, VER-4) did its job.**
  - One warm kill was false: it came from `test_proxy_wrapped`, one of the 3 tests that fail when run fastest-first.
    VER-3's in-place confirmation rejected it, the worker was recycled, and the fresh run decided *survived*.
  - 29 *not activated* results escalated: 3 became kills (lazy caches, see F6) and 26 stayed *not activated*. All 10
    timeouts re-ran and were confirmed by VER-8 on a quiet machine with a stack dump.
  - VER-4 re-ran 127 of 507 survivors on the whole relevant suite and found no misclassification.
  - 138 fresh no-mutant prefix confirmations ran, and 19 more were served from the per-order cache.
- **VER-7 found real order dependence.** On werkzeug, 3 tests fail fastest-first, so lysis fell back to suite order
  (VER-7b). It found 0 flaky and 0 non-re-runnable tests.
- **PERF-7 selection** used no whole-suite fallback and selected a median of 99 of 955 tests (11.9 %). 21 selections
  were empty, and every one of those mutants also survived in the oracle.
- **EXE-4**: the tree hash was identical before and after every run. The mutant was never cached or written, and
  bytecode went only to `~/lysis-work/pyc`.
- **VER-1 on macOS**: crash ports were nulled at start. No mutant died by a signal on werkzeug, so the exit-code map and the crash-report suppression were not exercised here (the macOS spike covered them).

### Findings: requirements that building the pipeline showed to be wrong or missing

**F1. VER-5: the probe must fire before the mutated code is evaluated (58 missed kills, 2.3 % of mutants).**
v15 says the probe is "compiled only into the mutant's code" but not *when* it fires. Wrapping the mutated expression
as `probe(expr)` records activation only if `expr` evaluates without raising. Yet the mutants easiest to kill are those
that raise: `' ' / prefix` (TypeError), `x is not None or x.attr` with `x` None (AttributeError), `HTML % {...}` →
`HTML // {...}`. All 58 were scored *not activated* both warm and after escalation, while the oracle killed every one.
Firing first (`(probe() or expr)`) changed exactly those 58 verdicts, each to *killed (exception)*, and nothing else.
*Proposed:* "the probe runs before the mutated expression or statement is evaluated, so a mutant that raises is
activated."

**F2. PERF-2: line coverage cannot see a constant the compiler folds.** In `while response.status_code in {301, 302,
303, ...}` spread over lines, the set is one constant, so lines 1129–1135 carry no bytecode and raise no LINE event.
`301 → 302` on line 1129 was scored *no coverage*, but the oracle kills it. Looking coverage up from the enclosing
statement's first line covered 15 such points, 4 of them real kills. *Proposed:* "a mutation point's coverage is the
coverage of its enclosing statement's lines up to the point, not of its own line alone."

**F3. PERF-7: the runner reads dunders.** `TestResponse.__test__ = False` changed to `True`. v15 says "dunder names are
never matched by name", so the changed set was empty, the selection was empty, and the verdict was *no coverage*.
pytest reads `__test__` on every class in a test module's namespace, and the oracle got a collection error.
*Proposed:* a class-body statement that changes a dunder changes the class for selection purposes. A test module also
*reads* every name it imports, because the runner inspects the module's namespace at collection.

**F4. PERF-7: "a method call on an imported name does not change that name" is right only for imported names.** The
module-level statement `_cookie_slash_map.update((v.to_bytes(1, "big"), b"\\%03o" % v) for v in [*range(0x20), ...])`
mutates a dict defined in the same module. My v15 reading took the comprehension variable `v` as the only binding, so
it selected 1 test and missed `test_cookie_unicode_*`. *Proposed:* a method call, subscript store or attribute store on
a name bound **in the same module** changes that name. Comprehension variables are not bindings. Imported names keep
v15's rule.

**F5. EXE-1 / PERF-7: a function-body point run at collection or import has no selection rule.** v15 routes such
points fresh but says nothing about which tests they need. `_find_exceptions()` runs at import and fills the module
dict `default_exceptions`. The covering tests plus the collecting module's tests gave 1 test, missing the 22 that read
the dict. *Proposed:* select these points like import-time statements. Their changed names are what the enclosing
function writes at module level: names it declares `global`, and module-level objects it stores into by subscript or
attribute. Method calls are not counted inside functions, because there they are mostly reads (`_etag_re.match`).
This gave 93 tests, and the mutant was killed.

**F6. PERF-2 (and VER-4): per-test coverage misses the readers of memoized module state.** `get_machine_id()` stores its
result in `global _machine_id`. Coverage credits the mutated line only to the first test that calls it. The test that
kills the mutant, `test_get_machine_id`, reads the cached value and never runs the line. So warm said *not activated*
(cached before the mutant), escalation re-ran the same single covering test, and the mutant *survived*. VER-4's "full
relevant suite" re-run is the same covering set, so it is blind here too. *Proposed:* the covering set of a body point
includes the readers of module-level state that its function writes, using F5's write rule. On werkzeug that widened 3
mutants by 1 test each (3 extra tests out of 70,229 planned), and the escalation then killed them.

**F7. VER-1 / PERF-7: importing the mutated module before choosing tests can itself cause the detection.**
`werkzeug/testapp.py`'s `if __name__ == "__main__": run_simple(...)`, mutated to `!=`, starts a server that never
returns. No test imports the module, but lysis's up-front import hung, and VER-8 confirmed a *timeout*: a detection
caused by lysis, not by the tests. *Proposed:* import first only a module the coverage run saw loaded. Otherwise the
mutant can only be *no coverage* or *not activated*. 7 modules qualified on werkzeug.

**F8. VER-2: lysis's own code runs under the suite's warning filters, and a recovered tool error is still a tool
error.** Two lysis bugs killed warm workers during the runs: an unclosed file whose `ResourceWarning` became an error
under werkzeug's `filterwarnings = error`, and a code-tree pairing that relied on line numbers (fixed, see F9). Each
time, VER-10 escalated the mutant, and the fresh run gave the correct verdict, so the score was right while the VER-2
gate stayed at 0. *Proposed:* "a worker tool error counts toward VER-2's tool-error gate even when escalation recovers
the verdict, and is reported per mutant". Also: "code lysis runs inside a worker emits no warnings: it runs under the
suite's warning filters."

**F9. INS-6: pairing original and mutant code must not depend on line numbers.** A mutant that rewrites a multi-line
expression (`a and any(<genexpr on line 209>)` → `a or any(...)`, unparsed onto one line) moves nested code objects
to other lines. Pairing by (qualname, first line) then fails. Pairing by tree position and qualname works. v15's "value
comparison" is right for finding live functions, but the doc should say that the original and mutant trees are paired
structurally.

### Decisions v15 left to the builder (made here; review before v1.0)

- **Ending a mutant while keeping session fixtures** uses pytest's private `session._setupstate.teardown_exact()`
  with a stand-in `nextitem` whose chain ends at the session. Re-running one test uses the same call with the test's
  parent chain. No public hook does either, so INS-5's "pin and test per pytest release" applies.
- **Escalation's test set** is every covering test, re-runnable or not, in suite order. VER-10 does not say.
- **A *killed (collection)* result** is confirmed against a no-mutant collection of the same files, not against the
  whole-suite baseline, because a file subset can collect differently.
- **A fresh kill in a whole-suite suite-order run** is confirmed by the baseline itself (VER-3 allows this).
- **Body points run at session start** (conftest or package import) get the whole suite. None occurred on werkzeug,
  but F5's rule probably applies to them too.
- **Activation evidence for an import-time mutant** is the probe firing at import. That is weaker than for a body
  point, and v15 does not say what counts.
- **Budgets**: warm is 3 × the baseline durations of the selected tests + 3 s; fresh is 3 × start-up + 3 × durations
  + 5 s. VER-8 used 4 × that, one mutant at a time, once the load average was below 0.3 × cores.

### Limits of this evidence

- **One project.** werkzeug has no session-scoped fixtures of its own (only `tmp_path_factory`), no process pools and,
  as excluded here, no child interpreters. PERF-1's recycle triggers fired once. The stateful-suites,
  session-fixtures and subprocess spikes covered those areas separately, so a second, stateful project (pint,
  django-oauth-toolkit) would test whether F5/F6's rules over-select there.
- **macOS only**, one interpreter build. Containment was a process group (EXE-7's degraded mode), which was enough
  here because no test started a daemon.
- **The oracle shares lysis's mutant splicing.** Both run the same byte-range splice, so a bug in `mutated_source`
  would affect both equally. Every splice compiles, and the probe and no-probe forms differ only by the probe call.

### Not fixed: an oracle note

Copies at the same path *length* still change test ids that embed the absolute path (`test_path[/…/o00xxxxx/…]`).
Each copy therefore has to be compared with its own baseline. That is what EXE-4 already says ("a disposable copy is
compared only with no-mutant runs in that copy"), and my first oracle run broke the rule: 26 of 30 smoke mutants read
as *killed (collection)*.

### Results files

`results/werkzeug/`: `*-v15-probe-after.*` is v15 as written, `*-v15.*` is v15 with the F1 probe fix, `*-v16.*` is
the proposed v16. Committed: `mutants.json`, `baseline.json`, `oracle.json`, `comparison-*.json`, `tables-*.md`,
`trust-report-*.{json,md}`, `run-*.log`. Not committed (5–13 MB each, see `.gitignore`): `verdicts*.json`,
`plan*.json`, `coverage.json` and `mte.json` (mutation-testing-elements); a run writes them again. With them present,
`python run.py explain werkzeug <id>` prints any mutant's evidence trail.

## How to run

```sh
brew install uv
mkdir -p ~/lysis-work/clones && cd ~/lysis-work/clones
git clone https://github.com/pallets/werkzeug && git -C werkzeug checkout 3.1.9
cd ~/lysis-work && uv venv --python /opt/homebrew/bin/python3.14 venv-werkzeug
VIRTUAL_ENV=~/lysis-work/venv-werkzeug uv pip install pytest==9.2.0 -e clones/werkzeug cffi cryptography \
    ephemeral-port-reserve pytest-timeout watchdog
cd <this directory>
PY=~/lysis-work/venv-werkzeug/bin/python
$PY run.py run werkzeug --rules v16   # all mutants; --rules v15 for v15's PERF-7/VER-1 rules; --sample 150 60
$PY run.py oracle werkzeug --workers 8
$PY run.py compare werkzeug
$PY run.py explain werkzeug <mutant-id>
```
