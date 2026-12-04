# PROTOTYPE — lysis schemata spike (4 Dec 2026)

> **Throwaway code.** It exists to answer one question; do not build on it. Validated decisions belong in the
> requirements and the real code, and this directory belongs on a throwaway branch once the repo has git.
>
> The prototype skill offers two branches, "does this state model feel right?" (HTML walkthrough) and
> "what should this look like?" (UI variants). Neither fits an execution-engine feasibility question, so
> this is a runnable script that prints the full state of every step instead.

## The question

The research names the main architectural opportunity: *schemata speed + source-rewriting coverage + a
verdict-audit layer* (Recommendations; Open Problems 1–3). The requirements (EXE-1) pin it to
"schemata with a clean **fork server**". The riskiest parts of that are:

1. **Can lysis get schemata speed *without* fork**, by switching mutants in-process inside long-lived warm
   workers? This would give one design for Linux, macOS and Windows, and avoid fork-safety failures entirely.
2. **Does the audit layer (VER-2/3/4/5) actually catch the state leaks** that in-process switching brings with it?
3. Can the instrumentation be **invisible** (INS-1/3), with a **private channel** (VER-6) and **no change to
   the tree** (EXE-4/5)?
4. Do **import-time mutants** (COV-1, Open Problem 3) work through a fresh-import path, and at what cost?

## How to run

```
cd spikes/PROTOTYPE-2026-12-04-schemata
uv run --with pytest python run_spike.py              # full run: map, baseline, warm, fresh, audits, reports
uv run --with pytest python run_spike.py --compare    # + the same run with every audit OFF, diffed
uv run --with pytest python run_spike.py --conflict   # simulate pytest's assertion-rewrite hook stealing a module
uv run --with pytest python run_spike.py --sigkill 6  # SIGKILL the run after 6 s; check tree + orphan workers
```

Add `--python 3.11` … `3.14` to choose the interpreter. Exit code 3 is expected: the sample project deliberately
includes crashing mutants, and VER-2 says crashes fail the run.

## What's here

| File | Role |
|---|---|
| `lysis_spike/mutate.py` | One AST pass: generate mutants, assign content-hash IDs, classify each mutant as **runtime** or **import-time**, and inline `(mut if S.id == "<id>" and S.hit("<id>") else orig)` *inside the original function body*. `S` is not a name. A placeholder constant is swapped for the switch object in `co_consts` after `compile()`. |
| `lysis_spike/switch.py` | The switch (the private channel), activation counters, and a `Recorder` that puts the same code into coverage mode: `S.id == k` calls `Recorder.__eq__`, which records `k`. |
| `lysis_spike/overlay.py` | A `sys.meta_path` finder and `SourceFileLoader` subclass that serves instrumented code from memory. Also a detector for target modules loaded by some *other* loader. |
| `lysis_spike/worker.py` | A pytest process that imports and collects **once**, then takes commands over dup'd fds: `coverage`, `run(mutant, tests, confirm)`, `exit`. It watches its parent-pipe for EOF (orphan watchdog). |
| `run_spike.py` | The supervisor: mutation map → coverage/baseline → warm runtime mutants (with audits) → fresh-import mutants → survivor re-confirmation → verdicts, trust report, cost, tree hash. |
| `sample_project/` | A small `shop` package and 16 tests, seeded with each failure mode from the research: module/class constants, a decorator argument, `is not None`, a `dict` memo and an `lru_cache` (leaked state), `yield from`, an infinite loop, a stand-in C-extension segfault, and tests that walk `vars()`/`getsource`, clear `os.environ`, and read `data/` outside the package. |

## Results (Windows 11, CPython 3.14.4; also ran on 3.11.14)

```
39 mutants: 33 runtime, 6 import-time (module constants, class body, decorator argument)
verdicts:   29 killed (assertion) · 5 survived (all re-confirmed in a pristine interpreter, full suite)
            3 crashed · 1 timeout (re-confirmed) · 1 no coverage           → score 29/34 = 85%
trust report:
  3x  warm worker died (CRT raise(), exit 3)                 → re-run fresh → crashed   (never a kill)
  2x  warm 'not activated' (lru_cache hit, tests passed)     → re-run fresh → killed
  1x  warm 'suspect' (killer failed with mutant OFF:
        assert 500.0 == 20.0 — poisoned memo)                → recycle worker, re-run fresh → killed
  1x  timeout in warm worker                                 → re-run fresh at 2x budget → timeout
counterfactual (--compare), same warm worker, audits off:
  3 of 32 runtime verdicts wrong, in both directions:
    2 false SURVIVED (lru_cache hid the mutated code), 1 false KILLED (inherited the previous mutant's poisoned memo)
cost per mutant:   warm 21 ms (3.14) / 40 ms (3.11)   ·   fresh-import 1.1–1.75 s, of which ~1.0–1.6 s is interpreter+pytest startup
tree:              hash identical before/after, also after SIGKILL mid-run; 0 orphan workers
```

## Findings

**1. In-process switching in warm workers works on every platform, and it is ~30–80× cheaper per mutant than a
fresh process.** No fork, no forkserver, no spawn-per-mutant. Imports and collection happen once per worker.
Re-running pytest items through `runtestprotocol(item, nextitem=None)` works (fixtures are set up and torn down
on every run). This answers question 1 with a *yes, conditional on finding 2*.

**2. The leaks are real and go both ways. The audit layer catches all of them on this sample, but only together
with escalation.** Without audits, 3 of 32 verdicts (9%) were wrong. Each audit caught a different failure:
- *Activation evidence (VER-5)* caught the **false survivors**. An `lru_cache` warmed by an earlier mutant's run meant
  the mutated code never executed. No other cheap check sees this.
- *Kill confirmation (VER-3)* caught the **false kill**. A mutant poisoned a memo dict, so the killing test still
  failed with the mutant off.
- Neither audit can *resolve* a bad verdict. Each one only marks it suspect. The resolution was always **escalate to a
  fresh-import worker and recycle the warm one**. → Requirement change below.

**3. Instrumentation transparency is achievable without trampolines, but the inline guard has a cost.** There are no
generated names, the function objects are the originals, `__file__` is real, `getsource` returns the original
(the loader's `get_source` reads disk), and line numbers are preserved. The test that walks `vars()`/`inspect`
(the mutmut docs' failure example) and the `yield from` return-value test pass under instrumentation. The
`co_consts` switch trick works on 3.11–3.14. **But** with no mutant active, hot loops run **2.7× slower**, and
coverage-recording mode runs about **11× slower**. An `is` guard doesn't help (2.76×). **Swapping one function's
`__code__`** does help: only the function holding the active mutant runs instrumented code (1.16–1.26× on the
benchmark, 1.0× for every other function), and the function object stays the same for `mock.patch`/registries/`is`.
→ Recommended design: per-function `__code__` swap, with inline guards only inside that function.

**4. The private channel works (VER-6).** The switch lives in `co_consts`. `mock.patch.dict(os.environ, clear=True)`
has no effect on it (the env-clearing test kills its mutants normally). The fresh-path mutant ID is passed in argv
and read once before import.

**5. Import-time mutants work through the fresh-import path (COV-1), but they cost more and can't be confirmed in-process.**
All 6 were generated and run (5 killed, 1 true survivor: the decorator argument `retry(times=3)`→`4`). Two issues:
- **No per-test attribution.** The Recorder sees import-time code run during collection, not in a test. So each
  import-time mutant runs the whole suite in a new interpreter. That's about 1.1–1.75 s each here; for real projects
  with heavy imports, much more. This makes AI-22 prioritisation, or test selection by import graph, an M-level
  concern, not C.
- **The kill can't be confirmed in-process**, because the mutation was applied at import. The equivalent
  pristine state is the *baseline run*, so VER-3's wording needs to allow that.

**6. The tree stays clean (EXE-4/5), but only because lysis turns off pytest's own writes.** The overlay writes
nothing and copies nothing, and `data/catalog.json` is read in place. But a default pytest run writes
`.pytest_cache/` and `__pycache__/` into the user's tree. The workers needed `-p no:cacheprovider` and
`PYTHONDONTWRITEBYTECODE=1` for the before/after hash to match.

**7. Windows crash codes are ambiguous (VER-1/VER-2).** On Windows, `raise(SIGSEGV)` exits with code **3**, the same
as `abort()`. A real access violation exits with `0xC0000005`. The taxonomy needs per-platform exit-code mapping,
plus a *crashed (unclassified)* bucket. My own watchdog also used code 3 at first and was misreported until changed.
Use reserved codes.

**8. Orphan workers are a real risk, and a pipe watchdog fixes it portably.** Windows has no `PDEATHSIG`. A worker
spinning in an infinite-loop mutant can't read a shutdown command. A daemon thread that blocks on the command pipe
and calls `os._exit` 5 s after EOF freed a spinning worker in 5.0 s and left 0 orphans after a SIGKILL of the supervisor.

**9. pytest's assertion-rewrite hook inserts itself *in front of* lysis's finder.** It's harmless unless it claims a
target module, but then every mutant in that module silently can't be activated (pytest-gremlins #607/#616). Fixes:
move the finder to the front in `pytest_configure`, **and** run a loader-type detector after collection. In
`--conflict` mode the detector reports `shop.net loaded by AssertionRewritingHook`, and its mutants are reported
*not instrumented*, not *survived*. The worker also depends on private `_pytest.runner.runtestprotocol`; INS-5's
"pin and test per release" clause is needed.

**10. Content-hash IDs held (CI-1).** Adding 16 lines above `tax()` and switching between Python 3.11 and 3.14 left
every existing ID unchanged (e.g. `f88b548d96`).

## Proposed requirement changes

| Req | Change |
|---|---|
| EXE-1 | Change "schemata + clean fork server" to **schemata with in-process switching in warm workers (all platforms) + fresh-import worker** for import-time code and as the escalation path. Make a POSIX fork server an *optional accelerator* to evaluate, not the default design. |
| VER-3/5 | Add: a *suspect* or *not activated* result from a warm worker **must escalate** to the fresh path and **recycle** the worker. It is a step in the audit, not a final verdict. Allow kill confirmation for import-time mutants to use the pristine baseline run. |
| INS (new) | Instrumentation overhead budget: code with no active mutant runs at ≤1.1× of the original. Implies per-function `__code__` swapping. |
| EXE-4 | Say explicitly that lysis disables runner-side writes into the tree (`.pytest_cache`, bytecode), and test it in GOV-1. |
| EXE-7 (new clause) | Workers die by themselves when the supervisor dies, including mid-infinite-loop, on all platforms. |
| VER-1 | Per-platform exit-code mapping; add *crashed (unclassified)* for ambiguous codes such as Windows exit 3. |
| AI-22 / PERF-2 | Raise import-time test selection to **S** at least: without it, each import-time mutant costs a full suite in a new interpreter. |

## Not answered by this spike (next spikes)

- **Real project scale**: run on 2–3 real libraries (e.g. one with heavy imports) to measure the leak rate and the warm/fresh mix.
- **Fork server on Linux/macOS** vs warm in-process switching: correctness (leaks) and speed, on the same suites.
- **`__code__`-swap implementation**: finding every function object for a code object (gc walk, `__wrapped__`, closures created before activation).
- **Cheaper coverage**: `sys.monitoring` (3.12+) vs the Recorder trick (11× in hot loops).
- Subprocess propagation (EXE-6), pytest-xdist (ECO-2), flaky-baseline detection (VER-7), async/`match`/f-string operators.
- The fresh-path kill uses tests in duration order, not suite order, so it isn't exactly the baseline's state. Measure whether that matters.
