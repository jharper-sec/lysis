# lysis — Python Mutation Testing Tool: High-Level Requirements

**Source:** *Python Mutation Testing Tools in Late 2026: Weaknesses, Limitations and Open Problems* (this project)
**Status:** Draft v0.9 · 6 December 2026 (v0.2 adds §3.11 AI-assisted components; v0.3 adopts the name *lysis*; v0.4 applies the findings of the schemata spike, branch `spike/schemata-2026-12-04`: warm-worker execution replaces the fork server as the default; v0.5 applies the findings of the real-projects spike, branch `spike/real-projects-2026-12-04`: the warm-worker default is confirmed, and test-order safety, collection-time routing, budget calibration and survivor sampling are added; v0.6 applies the findings of the stateful-suites spike, branch `spike/stateful-suites-2026-12-04`: session-scoped fixtures live as long as the warm worker, timeouts are re-confirmed before they count, and parallelism is capped by OS-wide resources as well as CPU; v0.7 applies the findings of the session-fixtures spike, branch `spike/session-fixtures-2026-12-05`: code run during session-fixture set-up stays on the warm path, the worker-recycle trigger is narrowed, the boundary garbage collection skips the frozen warm heap, and timeout confirmation also waits for CPU load; v0.8 applies the findings of the code-swap spike, branch `spike/code-swap-2026-12-05`: function-body mutants are activated by swapping code objects instead of inline guards, `match` patterns stay in process, and activation evidence comes from a probe compiled into the mutant; v0.9 applies the findings of the subprocess spike, branch `spike/subprocess-2026-12-06`: the active mutant reaches child interpreters through a start-up hook, coverage and activation evidence come from children too, a worker's whole process tree is cleaned up and limited, and flakiness is also detected under load)
**Name:** lysis — a cell being broken apart, mapping onto a mutant being *killed*. CLI: `lysis run`, `lysis explain <mutant-id>`. The PyPI name appeared unregistered on 4 December 2026 (to be confirmed at registration); GitHub organisation availability not yet checked.

## 1. Purpose and guiding principle

The research concludes that the binding constraint on Python mutation testing is no longer speed but **trustworthiness of verdicts**: every maintained tool (mutmut 3.x, cosmic-ray, pytest-gremlins, fermut) produces mis-scored mutants under realistic conditions, and no tool combines the coverage of source rewriting with the speed and isolation of mutant schemata.

lysis therefore follows five principles, in priority order:

1. **A verdict must be defensible.** Every killed/survived result is evidence-backed and auditable; anything doubtful is labelled as doubtful, never silently scored.
2. **The user's project is never altered.** Not by a crash, a signal, or a bug in lysis.
3. **Full language coverage over partial speed.** Module-level, class-level and import-time code are mutated, not declared out of scope.
4. **Fast enough for every pull request.** Speed comes from architecture (schemata, selection, incrementality, sharding), never by trading away principles 1–3 silently.
5. **Models assist; execution decides.** Learned models (LLMs, classifiers, extractors) may change what runs, in what order, on which path and how results are labelled — never a verdict without execution evidence (§3.11).

Priority key: **M** = must (v1.0), **S** = should (v1.x), **C** = could (later).

## 2. Target architecture (reference)

```mermaid
flowchart LR
    A[Parse & analyse<br/>source tree] --> B[Generate mutants<br/>tiered operators]
    B --> C[Filter<br/>syntax · types · equivalence · duplicates]
    C --> D[Plan<br/>coverage map · diff scope · shard · cache]
    D --> E{Route by<br/>mutant location}
    E -->|function body| F[Code swap: per-function<br/>switching in warm workers]
    E -->|module / class /<br/>decorator / import-time /<br/>reached during collection| G[Fresh-import<br/>worker]
    F -->|"escalate: suspect · not activated ·<br/>crashed · timeout (VER-10)"| G
    E -.->|optional, POSIX| H[Fork-server<br/>accelerator]
    F --> I[Verdict audit layer]
    G --> I
    H --> I
    I --> J[Reports<br/>mutation-testing-elements · SARIF · JUnit · HTML]
```

## 3. Requirements

### 3.1 Verdict correctness and auditing (VER) — addresses Key Findings 1 and 5

| ID | Requirement | Pri |
|---|---|---|
| VER-1 | Use an explicit verdict taxonomy: *killed (assertion)*, *killed (exception)*, *crashed (signal)*, *crashed (unclassified)*, *timeout*, *survived*, *not activated*, *no coverage*, *unviable* (syntax/import/type), *suspect*, *tool error*, *killed (collection)* (the mutant changes which tests are collected, e.g. a parametrize list built from the mutated module loses or gains a case; distinct from *unviable*, where collection fails). No category may be merged into another without the user opting in. Crashes are classified through a per-platform exit-code map (on Windows, for example, `raise(SIGSEGV)` and `abort()` both exit with code 3, while an access violation exits with `0xC0000005`); a code that is ambiguous on its platform is reported as *crashed (unclassified)*. | M |
| VER-2 | Never count crashes (SIGSEGV, SIGKILL, OOM), tool exceptions or worker failures as kills. Any non-zero crash or tool-error count fails the run by default. | M |
| VER-3 | Confirm every kill: the killing test must pass against the unmutated code in an equivalent worker state; otherwise the mutant is *suspect*, not *killed*. For a mutant applied at import time, or one escalated to a fresh-import worker, which cannot be switched off in-process, the equivalent state is a no-mutant run of the same tests **in the same order** in a fresh interpreter, not the baseline run, whose order may differ (a test can pass in suite order and fail in a reordered one). No-mutant runs are cached per distinct test order. A no-mutant run that times out is not a failure: it is retried with a larger budget at reduced parallelism and is never cached; if it still cannot finish, the mutant is *suspect* and is re-run later. | M |
| VER-4 | Confirm survivors (configurable: all, sample, or off; default **sample**) by re-running the full relevant suite in a pristine interpreter. The re-run uses suite order, or an order that has passed the order-safety check (VER-7), and a time budget derived from lysis's own no-mutant run of that suite (PERF-5). A survivor that the re-run kills is reclassified only if the killing test passes in a no-mutant run in the same order; otherwise it is *suspect*. A reclassification to *timeout* is re-confirmed under VER-8 before it is reported. | M |
| VER-5 | Prove activation: record evidence that the mutated code was actually executed by the test run. A mutant whose activation is not observed cannot be *killed*. Activation evidence comes from a probe compiled only into the mutant's code, with no name a test can reach (VER-6); a swap that reaches no live function, or a probe that never fires, means *not activated*. For a mutant in a `match` pattern the probe runs before the `match` statement, and the weaker evidence is recorded. A probe hit in a child interpreter (EXE-6) is activation evidence; the child records it on the first hit, since children are often killed without running exit handlers. | M |
| VER-6 | Mutant selection must use a private channel that tests cannot accidentally clear or alter (not plain environment variables or other test-visible process state). The channel reaches child interpreters even when a test clears `os.environ` or passes its own environment (EXE-6), and is removed from the child's view before user code runs. | M |
| VER-7 | Detect flaky tests in the baseline (repeat runs) and quarantine or flag them; verdicts that depend on a flaky test are marked *suspect*. Flakiness is also detected under the parallelism and load of the mutation run, not only on a quiet baseline: a test that times concurrent processes can pass every baseline run and fail under load, and a single such failure is a false kill that VER-3's no-mutant run may not reproduce. The baseline also checks: (a) **re-runnability**: each test is run twice in one worker, and a test that passes once and then fails (e.g. it consumes an object created once at collection) is excluded from warm-worker covering sets; a mutant takes the fresh-import path only if no re-runnable test covers it, and a warm survivor whose excluded tests reach its mutation point is escalated (VER-10); (b) **order safety**: any test order lysis uses other than suite order (PERF-3, VER-4, escalations) must pass with no mutant, or lysis falls back to suite order (which can cost several times as many tests per kill). Both results are reported (VER-9). Both checks run on full-suite passes, so they cannot see state that a later test cleans up (e.g. a cache cleared by another module's `setUp`) or that only a subset run exposes; VER-3's in-process confirmation is the backstop and is never sampled or switched off. A killing test that self-poisons (VER-10) twice in one run is treated as non-re-runnable from then on, and the mutants it covers take the fresh-import path. | M |
| VER-8 | Re-confirm every *timeout* (from any path, VER-4 included) before it counts as detected: re-run the mutant in a fresh worker started only once the platform's resource monitors, machine-wide CPU load included, are below their thresholds (PERF-5). The confirming run records a stack dump (e.g. `faulthandler`) if it reaches its budget, so environment stalls can be told apart from mutant-caused hangs. A confirming worker that dies while writing its dump is a timeout still to be confirmed, not *crashed*: it is re-run once the monitors allow. | M |
| VER-9 | Emit a per-run **trust report**: verdicts reclassified by auditing, crash counts, flaky tests, non-re-runnable tests and the order-safety result (VER-7), mutation points routed fresh because they run during collection (EXE-1), survivor re-confirmations accepted and rejected (VER-4), warm-up cost, session-scoped fixtures the warm-up could not set up, worker recycles by reason, and boundary garbage-collection time and unraisable exceptions per mutant (PERF-1), self-poisoning counts per killing test and by mechanism (VER-7, VER-10), timeouts re-confirmed, how many reverted and how many confirming workers died while dumping (VER-8), environment stalls (PERF-5), each mutant's swap reach (direct, through an enclosing function, or unreachable), live functions swapped and skipped as stale, closures created under the mutant and reverted, and generators created under it still alive at the boundary (INS-6), per mutant the child interpreters started, those that ran the mutant, Python children that did not run the start-up hook and kills whose only activation evidence came from a child (EXE-6), descendants killed at the mutant boundary or at worker end (EXE-7), fallbacks taken, and the reason for each. | M |
| VER-10 | **Escalate, don't settle.** A warm-worker result that is *suspect* (VER-3), *not activated* (VER-5), *crashed* or *timeout* is never final: the warm worker is recycled when its state may be contaminated, the mutant is re-run in a fresh-import worker (EXE-1), and that run decides the verdict. Each escalation and its outcome is recorded in the trust report (VER-9), distinguishing **self-poisoning** (the kill was not confirmed in the warm worker but is confirmed fresh, typically because the mutant poisoned a cache its own killing test reads, or because pytest cached an exception that a session-scoped fixture's set-up raised under the mutant and re-raises it for every later test) from escalations that change the verdict. The trust report records each self-poisoning's mechanism where it is known: a cached fixture set-up error, a cache in a session-scoped object, or state built lazily in a session-scoped object. | M |
| VER-11 | Deterministic randomness: seed Python's `random` (and `numpy.random` when loaded) per test, identically on every execution path; a mutant whose verdict changes between repeat runs is *suspect*. | S |

### 3.2 Execution model and isolation (EXE) — addresses Key Findings 1 and 6

| ID | Requirement | Pri |
|---|---|---|
| EXE-1 | Hybrid execution: for function bodies, in-process mutant switching by per-function code swapping (INS-6) inside warm workers (imports and test collection done once per worker, no fork, the same design on Linux, macOS and Windows); for module-, class- and decorator-level mutants, and for function-body mutation points that the coverage run observes being executed during test collection (e.g. by module-level parametrize lists or test data built at import), a fresh-import worker, which is also the escalation path for doubtful warm-worker results (VER-10). Function-body mutation points executed during the set-up of session-scoped fixtures stay on the warm path: PERF-1's warm-up and recycle, with VER-3 as the backstop, cover them. A POSIX fork server may be offered as an optional accelerator (EXE-2, EXE-3), but is never required for correctness or for any M-priority requirement. | M |
| EXE-2 | When the optional fork accelerator is used, fork snapshots are taken at a defined, controlled point (post-import, pre-fixture), from a process with no live non-main threads, event loops, sockets or GPU contexts. | M |
| EXE-3 | When the optional fork accelerator is used, detect fork-unsafe conditions (live threads at fork time, known modules such as torch, grpc, gevent, macOS SystemConfiguration proxy lookups) and automatically switch to the warm-worker path, recording the reason in the trust report. | M |
| EXE-4 | Never write mutated code to the user's working tree. Mutation lives in memory, in an import overlay, or in a disposable copy, so that SIGTERM/SIGKILL of lysis cannot leave the project dirty. This covers writes by the test runner lysis drives: lysis turns off runner-side caches and bytecode writes into the project (e.g. `.pytest_cache/`, `__pycache__/`). Bytecode writing is disabled with `-B` or `sys.dont_write_bytecode`, not only `PYTHONDONTWRITEBYTECODE`, which isolated mode (`-I`) ignores. Child interpreters started by tests do not write bytecode into the project either: tests can drop `PYTHONDONTWRITEBYTECODE` (an explicit `env`, `-E`, `-I`), so lysis's start-up hook (EXE-6) sets `sys.dont_write_bytecode`. The GOV-1 conformance suite checks that the tree is byte-identical after a run. | M |
| EXE-5 | Do not require copying the project tree; tests reading files anywhere in the repository (fixtures, front-end assets, data directories) must behave exactly as in a normal test run. | M |
| EXE-6 | **Child interpreters.** The active mutant reaches every Python child interpreter a test starts, at any depth (`subprocess`, `multiprocessing`, `os.system`, shells, grandchildren), on the warm and fresh paths. lysis installs a start-up hook into the test environment (a `.pth` file, as coverage tools do) that does nothing outside a lysis run and otherwise runs before user code in every child, `-I` and `-E` included. The hook reads the mutant from a channel tests cannot see or clear (VER-6), imports the mutated module in place of the original, and turns off bytecode writing (EXE-4). lysis records every child a test starts. A Python child that did not run the hook (`-S`, another interpreter, killed during start-up) is reported per test and per mutant (VER-9), and a mutant whose code runs only in such children is reported as *not reached out of process*, not as *no coverage* or *survived*. | M |
| EXE-7 | Give each worker its own temporary directory, environment and resource limits (CPU time, wall time, memory). Resource limits, memory included, apply to the worker's whole process tree, not to each process. A worker's environment includes its share of OS-wide resources such as ephemeral ports and file handles, which PERF-5's resource monitor accounts for. A worker's whole process tree, including processes its tests start, terminates when the worker ends or the lysis supervisor dies, including by SIGKILL and while a worker is stuck executing a mutant (e.g. an infinite loop), on every supported platform (e.g. a Job Object on Windows, a process group or cgroup on Linux), so no worker or test process outlives its run. | M |
| EXE-8 | First-class support for Linux, macOS (including Apple Silicon) and Windows, with each platform's degraded modes documented and reported at run time. | M |
| EXE-9 | Evaluate sub-interpreters (PEP 734) as an isolation path once ecosystem support allows. | C |

### 3.3 Instrumentation transparency (INS) — addresses "trampolines breaking introspection"

| ID | Requirement | Pri |
|---|---|---|
| INS-1 | Instrumentation is invisible to introspection: no tool-generated names in `vars()`, `dir()` or `inspect.getmembers()`; `__name__`, `__qualname__`, `__doc__`, `__module__`, `__file__`, signatures and `inspect.getsource()` return original values. | M |
| INS-2 | Users must never need to edit their test suite to accommodate lysis. | M |
| INS-3 | Preserve function identity semantics needed by `mock.patch`, monkeypatching, registries and `is` comparisons. | M |
| INS-4 | Preserve semantics of generators (`yield from` return values), async functions, async generators (`aclose`/`athrow`), context managers, descriptors, metaclasses, dataclasses, enums and PEP 649 annotations — enforced by a conformance suite, run on every supported CPython, that also covers generators started before a mutant, decorators that recompile code, closures created per call under a mutant, several lambdas on one line, and `match` patterns. | M |
| INS-5 | Coexist with pytest assertion rewriting and with plugins loaded by any mechanism (`-p`, entry points, `PYTEST_PLUGINS`), without relying on private pytest APIs; where unavoidable, pin and test them per pytest release. Tests are run through the public `pytest_runtest_protocol` hook and outcomes collected from `pytest_runtest_logreport`, so hook wrappers (e.g. `filterwarnings` marks, timeouts) apply and subtest failures are seen; the private `_pytest.runner.runtestprotocol` skips the former and drops the latter, scoring subtest-only kills as survivors. | M |
| INS-6 | **Per-function activation and overhead budget.** Function-body mutants are activated by swapping code objects, not by guards placed in the program: the code under test is imported unchanged, and to activate a mutant its code is compiled and assigned to every live function compiled from the changed code (the function holding the mutation point and every function that encloses it, found by a value comparison with the original code). At the mutant boundary every swapped function is restored, and so is every closure created while the mutant was active. Function objects are never replaced (INS-3). A point no swap can reach (a frame that was already running, or code a decorator recompiled) shows no activation and escalates (VER-5, VER-10). Code with no active mutant runs within 1.1× of the original's execution time, as measured on the GOV-2 benchmark. | M |

### 3.4 Mutation coverage (COV) — addresses Key Finding 2

| ID | Requirement | Pri |
|---|---|---|
| COV-1 | Mutate all Python code, including module constants, class-body attributes, decorator arguments, default arguments, comprehensions, ternaries, lambdas, `match`/`case`, f-strings, `try`/`except`, `with`/`async with` and `await`. Instrumentation never places a mutant switch where Python accepts only literals (a `match` pattern mutant is compiled into the swapped function, with its activation probe before the `match` statement, VER-5), and a point that cannot be instrumented is skipped and reported (COV-3) without leaving the rest of its module uninstrumented. Lazily evaluated code (e.g. PEP 695 `type` alias values) is classified by when it runs, not where it is written. | M |
| COV-2 | Support all CPython versions in their supported window (3.10–3.15 today), with new syntax supported within one minor release of lysis after a CPython release. | M |
| COV-3 | Report a **mutation map**: which regions were mutated, which were excluded (and why), and which are unmutatable (C extensions, generated code, Cython). | M |
| COV-4 | Support PyPy where the execution model allows. | C |

### 3.5 Mutant quality (QUA) — addresses Key Finding 4

| ID | Requirement | Pri |
|---|---|---|
| QUA-1 | Tiered operator catalogue (`default` / `stronger` / `all`), with the default tier calibrated for low equivalent-mutant rates and published equivalence measurements per operator. | M |
| QUA-2 | Python-specific fault operators: `is not None` ↔ truthiness, exception-handler narrowing/widening, mutable default arguments, `await` removal, argument removal, attribute swap/removal, method-call removal, `async with` → `with`, `dict.get` default changes, `is` ↔ `==`. | M |
| QUA-3 | Reject unviable mutants before execution: syntax validation, plus optional type-checker filtering that works with mypy, pyright, pyrefly and ty (filtering runs on original-shaped source, so instrumentation cannot break type inference). | M |
| QUA-4 | Equivalent-mutant pipeline: deterministic static rules first, then optional LLM judge; every stage's precision/recall is measured on a published benchmark. Probable equivalents are labelled, never silently discarded. (Model layers specified in AI-11 and AI-18.) | S |
| QUA-5 | Eliminate duplicate mutants and display subsumed/shadowed mutants grouped under their dominating survivor. | M |
| QUA-6 | Pluggable operators via a stable entry-point API, including LLM-generated mutants, which are always labelled by origin and pass the same validity filters. (See AI-9.) | S |

### 3.6 Performance (PERF) — addresses Key Finding 3

| ID | Requirement | Pri |
|---|---|---|
| PERF-1 | Import and collect the test suite once per worker pool, not once per mutant, on every execution path that safely allows it. Within one mutant's test run, module-, class- and package-scoped fixtures stay alive between consecutive tests and are torn down at the mutant boundary. **Session-scoped fixtures live as long as the warm worker:** they are torn down only when the worker is recycled or exits, not at a mutant boundary. Neither running each test as if it were the last (`nextitem=None`) nor tearing session fixtures down at every mutant boundary is allowed by default: real session fixtures are not idempotent (pytest-django, for example, subclasses a management command again at every test-database set-up, until the suite fails with `RecursionError` after about 920 set-ups), and per-test teardown can make a full-suite run tens of times slower than plain pytest. Before its first mutant, and again after every recycle, a warm worker runs a **warm-up** with no mutant active: baseline tests chosen so that every session-scoped fixture is set up, from tests that actually set the fixture up, not tests that merely have it in their fixture closure (a skipped test has it in its closure but never sets it up). A session-scoped fixture the warm-up cannot set up is reported (VER-9). The warm-up is never skipped while recycling is on: without it, each recycled worker sets up its fixtures under the next mutant and is recycled again. A worker is marked for **recycling** after a mutant when that mutant was activated inside a session-scoped fixture's set-up (attributed per fixture, PERF-2), or when a session-scoped fixture's set-up raised while it was active; a session-scoped fixture merely rebuilt under a mutant (e.g. because a parametrized dependency changed value), with no activation inside its set-up, is not a trigger. Each recycle and its reason is reported (VER-9). State that a test builds lazily and stores in a session-scoped object (e.g. an application's middleware stack built on its first request) is attributed to the test and triggers no recycle; VER-3 is the backstop for it. After the warm-up the worker freezes its heap (`gc.freeze()`), and at every mutant boundary it runs `gc.collect()`, so finalizers of objects created under one mutant run before the next mutant starts without the warm heap being scanned each time (a full collection can cost several times a fast mutant's own run). An unraisable exception raised there is reported against the mutant that created the object and never counted as a kill. The worker indexes the live functions of the code under test right before `gc.freeze()`, because a frozen heap is invisible to `gc.get_objects()`; per mutant it scans only objects created since the freeze (INS-6). Mutant code is compiled from a shell (the module's imports plus the top-level definition holding the mutant), which can be done ahead of time. A child interpreter started under a mutant and still running at the mutant boundary (EXE-6) is killed, or the worker is recycled. A child started before the mutant (e.g. a server started by a session-scoped fixture) does not see it, so its tests show no activation and the mutant escalates (VER-5, VER-10). | M |
| PERF-2 | Per-test, line-level coverage mapping for test selection; any recall-reducing optimisation (e.g. stack-depth limits) must report how many mutants it may have under-tested. Coverage is recorded under the same fixture lifetimes as the warm workers (PERF-1), so tests that would fail under a different lifetime do not lose their reach. Each hit is attributed to the innermost fixture set-up or teardown open at the time, or else to the test call, including fixtures requested dynamically (e.g. `request.getfixturevalue`), so that PERF-1's recycle trigger and EXE-1's routing are decided from the coverage run. Coverage is recorded in child interpreters too (EXE-6), attributed to the test running in the worker when the child reached the code, not the test that started the child; otherwise code that runs only in children has no covering test. A long-lived child that outlives its test credits later tests with its reach, which costs test time, not recall. | M |
| PERF-3 | Prioritise tests: previously killing test first, then fastest covering tests; stop at the first confirmed kill. Reordering is used only where the order-safety check (VER-7) passed; otherwise tests run in suite order. | M |
| PERF-4 | Incremental runs via content hashes plus a dependency graph; on dependency or environment change the default is to **invalidate**, not warn. | M |
| PERF-5 | Contention-aware timeouts: calibrated per test and per worker count, using CPU time where available; never a single global multiplier. Budgets are calibrated on lysis's own no-mutant run of the same tests on the same execution path (not plain pytest, not coverage mode), and allow extra slack for failing tests, which can run far longer than when they pass (e.g. formatting thousands of subtest tracebacks). Contention includes OS-wide resources, not only lysis's own CPU use: worker parallelism is capped by a resource monitor as well as by core count, covering machine-wide CPU load from other processes and, on Windows for example, the ephemeral port range and loopback sockets in `TIME_WAIT` (each asyncio event loop's self-pipe is a loopback TCP socket pair). The monitor admits jobs until a resource is close to exhaustion (e.g. 85 % of the port range), not at half of it: VER-8 corrects the false timeouts a looser limit lets through, and a conservative one costs wall time. Interpreter start-up is budgeted the same way, from measured start-up time and current load, since CPU saturation can stretch it more than tenfold. A worker whose stack dump shows a known environment stall (e.g. blocked in `socket.accept` inside asyncio's socket-pair fallback) is reported as *tool error (environment)*, not *timeout*. | M |
| PERF-6 | Publish performance results only alongside mutant counts, operator tier and verdict-correctness metrics, on an independent benchmark (see GOV-2). | M |
| PERF-7 | Test selection for import-time mutants: run only the tests whose import graph includes the mutated module, falling back to the full suite where the graph is unknown, and report each fallback. Without it, every import-time mutant costs a full suite in a new interpreter. | S |

### 3.7 CI/CD integration (CI) — addresses Key Finding 7

| ID | Requirement | Pri |
|---|---|---|
| CI-1 | Deterministic, content-based mutant IDs that are stable across runs, machines and patch versions of lysis. | M |
| CI-2 | Stateless sharding (`--shard k/n`) with a merge command; combinable with diff scoping. | M |
| CI-3 | VCS-diff scoping (`--since <ref>` / `--in-diff <patch>`), with a defined policy for changes to non-Python files and tests. | M |
| CI-4 | Output the mutation-testing-elements schema natively, plus JUnit XML, SARIF and machine-readable JSON. | M |
| CI-5 | Native PR annotations for GitHub and GitLab (survivors on changed lines). | S |
| CI-6 | Quality gates: score threshold, crash/tool-error gate, suspect-verdict gate and suppression ceilings, each mapped to distinct exit codes. | M |
| CI-7 | Durable, resumable sessions that survive interruption without re-running finished mutants. | M |
| CI-8 | Every report carries a reproducibility fingerprint (lysis version, operator tier, Python version, platform, seed); scores are only compared across runs with matching fingerprints. | M |
| CI-9 | History files that feed incremental analysis and test prioritisation across CI runs. | S |

### 3.8 Runner and ecosystem integration (ECO) — addresses Key Finding 6

| ID | Requirement | Pri |
|---|---|---|
| ECO-1 | Runner-agnostic core with adapters: pytest (first-class), unittest, and an arbitrary-command fallback. | M |
| ECO-2 | Full compatibility with pytest-xdist (including during the mutation phase), pytest-cov and common plugins. | M |
| ECO-3 | Support monorepos, `src/` layouts, namespace packages and multiple packages per repository without manual copy lists. | M |
| ECO-4 | Work with uv, poetry, pdm, pip and hatch environments without extra configuration. | M |
| ECO-5 | Configuration in `pyproject.toml` (`[tool.lysis]`), with a dedicated config file as an alternative. | M |
| ECO-6 | IDE integration (language server or VS Code/PyCharm extension) showing survivors inline. | C |

### 3.9 Usability and triage (UX) — addresses Key Finding 5 and the usability findings

| ID | Requirement | Pri |
|---|---|---|
| UX-1 | Zero-config first run that auto-detects runner, source and test paths, and the safe execution mode. | M |
| UX-2 | Minimal configuration surface: workarounds for the execution model must be automatic, not user knobs. | M |
| UX-3 | `lysis explain <mutant-id>`: shows the diff, tests run, activation evidence, audit steps and why the verdict was assigned. | M |
| UX-4 | Survivor triage ranked by value ("next survivor worth a test"), with re-test, apply-to-scratch-copy and open-in-editor actions. | M |
| UX-5 | Justified suppressions: inline pragmas that require a reason, work reliably on multi-line statements and `match` headers, and are capped by configurable ceilings. | M |
| UX-6 | Agent-friendly CLI: JSON output on every command, stable IDs, and non-interactive modes. | S |
| UX-7 | Interactive HTML report and a terminal UI. | S |

### 3.10 Quality, governance and sustainability (GOV) — addresses Key Finding 8 and Open Problem 6

| ID | Requirement | Pri |
|---|---|---|
| GOV-1 | Public conformance suite (signals, fork safety, introspection, generators/async, subprocesses, environment-clearing tests) run in CI across the full OS × Python matrix on every release. | M |
| GOV-2 | Public, reproducible benchmark harness with fixed projects, operator-normalised mutant sets, real-fault coupling, wall-clock time **and** verdict-correctness rates. | S |
| GOV-3 | Semantic versioning with a documented stability policy for configuration, mutant IDs and report formats; no "unstable" settings in the default path. | M |
| GOV-4 | Multi-maintainer governance and a deprecation policy to avoid the abandonment pattern seen with MutPy and mutatest. | S |

### 3.11 AI-assisted components (AI) — addresses Key Findings 1–8 and Open Problems 1–6

Three classes of learned model are in scope:

- **System 2 — Generation:** LLMs used deliberatively; slow and costly per call; open-ended output (code, tests, judgements with arguments, explanations).
- **System 1 — Decision:** small, fast discriminative models (e.g. gradient-boosted trees, fine-tuned code encoders) emitting a score, class or rank in milliseconds; cheap enough to run per mutant or per test.
- **System 1 — Extraction:** fast models that turn unstructured text (test output, tracebacks, crash reports, issues, commits, configuration) into structured fields.

**Governing rule.** A model may change *what* runs, *in what order*, *on which execution path* and *how a result is labelled*. It may never assign or change a verdict without execution evidence. Every model error must therefore degrade into **extra cost**, an **advisory label**, or **escalation to a safer path** — never into a wrong *killed*/*survived*.

```mermaid
flowchart LR
    subgraph OFF["Design time (offline)"]
        O1["S2 + S1-X: mine bug-fix corpora<br/>→ draft operators (AI-12)"]
        O2["S1-X: crash signatures<br/>→ detector rules (AI-24)"]
        O3["S2: conformance cases (AI-13)"]
    end
    B[Rule-based mutants] --> C[Deterministic filters]
    L2["S2: LLM mutants, locked (AI-9)"] --> C
    C --> P1["S1-D: P(equiv/unviable), utility (AI-18)"]
    P1 --> D[Plan]
    P2["S1-D: test order · runtime · flaky ·<br/>fork risk · shards (AI-16, 17, 19, 20)"] --> D
    D --> E[Execute]
    E --> X["S1-X: normalise output, crash<br/>signatures (AI-23, AI-24)"]
    X --> V[Deterministic verdict audit]
    V --> S{Survivors}
    S --> J["S2: killing-test synthesis +<br/>equivalence judge (AI-10, AI-11)"]
    J -->|"test passes on original,<br/>fails on mutant"| V
    V --> R["Reports · explain · PR text (AI-15)"]
    V -. "audited labels (AI-27)" .-> P1
    O1 -.-> B
    O2 -.-> P2
    O3 -.-> V
```

#### 3.11.1 Guardrails (apply to every model-assisted component)

| ID | Requirement | Pri |
|---|---|---|
| AI-1 | **Optional.** lysis is fully functional with every model disabled; enabling models never becomes a prerequisite for any M-priority requirement. | M |
| AI-2 | **Fail-safe direction.** Model outputs may only reorder work, add reruns or audits, escalate isolation (warm worker → fresh-import worker; fork → forkserver → spawn where the fork accelerator is used), or add advisory labels. They may never downgrade an execution path, discard a mutant, or assign/change a verdict. | M |
| AI-3 | **Asymmetric trust.** Claims that execution can check (a distinguishing input, a killing test) are executed, and only the execution result affects the verdict. Claims it cannot check (e.g. an equivalence argument) produce labels only — *probable equivalent* — which are reported and counted separately from the score. | M |
| AI-4 | **Reproducibility.** Model identifier, version, prompt/template hash and decoding parameters are part of the reproducibility fingerprint (CI-8). Generated outputs are cached by content hash; LLM-generated mutants are persisted in a **mutant lockfile** so that their IDs remain stable (CI-1) and reruns do not regenerate different mutants. | M |
| AI-5 | **Transparency.** The trust report (VER-9) lists every model-influenced decision (escalations, reorderings, labels, accepted synthesised tests) with the model and the evidence; `explain` (UX-3) shows model contributions for each mutant. | M |
| AI-6 | **Privacy and locality.** System 1 models run on CPU, locally, inside CI. System 2 providers are pluggable, including local/self-hosted models; no source code leaves the machine without explicit opt-in configuration naming the provider. | M |
| AI-7 | **Cost bounds.** System 2 is used only at the narrow end of the pipeline (survivors) or offline. Per-run budgets (calls, tokens, wall time) are configurable; any work skipped because a budget was exhausted is reported, never silent. | M |
| AI-8 | **Measured.** Each model stage publishes precision, recall and calibration on the GOV-2 benchmark, extending QUA-4 beyond equivalence detection; a model without published measurements is not enabled by default. | S |

#### 3.11.2 System 2 — Generation

| ID | Requirement | Pri |
|---|---|---|
| AI-9 | **LLM mutant tier.** Optional context-aware mutants (QUA-6), labelled by origin, passing the same syntax, type and duplicate filters as rule-based mutants, and locked per AI-4. | S |
| AI-10 | **Killing-test synthesis for survivors.** Generate a candidate test per survivor; accept it only if it passes on the original code N times (flake check), fails on the mutant, and fails by assertion rather than by an error in the test itself. An accepted test proves non-equivalence and is offered to the user as a suggestion (UX-4); it is never committed automatically. Tests that pin implementation details rather than observable behaviour are flagged for review. | S |
| AI-11 | **Equivalence judge (final layer of QUA-4).** Run only on survivors that deterministic layers and AI-18 did not resolve. The judge must return either a distinguishing input — converted to a test and executed per AI-3 — or an argument, which yields the *probable equivalent* label only. | S |
| AI-12 | **Operator distillation (design time).** Mine bug-fix corpora (with AI-25) for recurring Python fault patterns and draft candidate operators; maintainers review them and ship them as **deterministic** operators with measured equivalence rates (QUA-1, QUA-2). Runtime mutation remains rule-based unless AI-9 is enabled. | S |
| AI-13 | **Conformance-case generation (design time).** Draft conformance tests for new CPython syntax (COV-2), newly reported fork-unsafe libraries and introspection patterns; maintainers review before cases enter the GOV-1 suite. | C |
| AI-14 | **Crash-cluster diagnosis.** For each crash-signature cluster (AI-24), produce a diagnosis and minimal reproducer for the trust report; propose, for maintainer review, a deterministic detector to add to EXE-3. | C |
| AI-15 | **Grounded narratives.** `explain` text, PR summaries (CI-5) and run summaries are generated only from recorded evidence, cite mutant IDs and evidence records, and introduce no claims absent from that evidence. | C |

#### 3.11.3 System 1 — Decision

| ID | Requirement | Pri |
|---|---|---|
| AI-16 | **Kill-likelihood test ordering.** Order covering tests per mutant so the predicted killer runs first (PERF-3); prediction never replaces execution (no predictive verdicts). | S |
| AI-17 | **Runtime prediction.** Predict per-test runtime under the current worker count and platform to set contention-aware timeout budgets (PERF-5) and to balance shards and choose shard counts (CI-2). Timeout verdicts are still re-confirmed (VER-8). | S |
| AI-18 | **Mutant triage scores (model layer of QUA-4).** Estimate P(equivalent), P(unviable) and mutant utility to order execution, gate System 2 calls (AI-7), and rank survivors (UX-4). Scores never discard a mutant. | S |
| AI-19 | **Flaky-risk scoring.** Use predicted flakiness to set the number of baseline reruns per test (VER-7); a test is classified flaky only from observed rerun outcomes. | S |
| AI-20 | **Fork-risk classification.** Supplement the deterministic EXE-3 detectors with a learned risk score over imports, conftest fixtures, live threads and platform; it can only escalate isolation (AI-2). | S |
| AI-21 | **Risk-weighted audit sampling.** In VER-4 *sample* mode, draw survivors and kills for re-confirmation by predicted risk, keeping a uniform random floor and importance weights so that the reported verdict misclassification rate remains an unbiased estimate, published with a confidence interval. | S |
| AI-22 | **Import-time mutant prioritisation.** Rank module-, class- and decorator-level mutants by predicted value to schedule the more expensive fresh-import path (EXE-1) under time budgets; unscheduled mutants are reported as *not run*, never dropped. | S |

#### 3.11.4 System 1 — Extraction

| ID | Requirement | Pri |
|---|---|---|
| AI-23 | **Output normalisation.** For the arbitrary-command runner (ECO-1) and other runners without structured hooks, map stdout/stderr and tracebacks onto the VER-1 taxonomy (assertion vs exception vs import error vs crash). Output that cannot be classified with high confidence becomes *suspect* or *tool error*, never *killed*. | S |
| AI-24 | **Crash-signature extraction and clustering.** Extract signal, platform, top native frames, Python frame and module from crash output and OS crash reports; cluster them, and re-route mutants in clusters classified as environment-caused (e.g. fork-unsafe proxy lookups on macOS) to the safe execution path, recording the fallback (VER-9). | S |
| AI-25 | **Project and corpus extraction.** (a) Extract runner, plugins, source/test paths and data directories read by tests from `pyproject.toml`, tox, CI YAML and test code to support zero-config runs (UX-1), validated by the baseline run. (b) At design time, mine bug-fix commits and issues into structured fault records for AI-12 and the GOV-2 real-fault benchmark. | S |
| AI-26 | **Ecosystem watch (design time).** Monitor CPython and pytest changelogs and other mutation tools' issue trackers; extract changes relevant to syntax, import machinery, fork safety or plugins as candidate conformance cases (GOV-1, COV-2). | C |

#### 3.11.5 Data

| ID | Requirement | Pri |
|---|---|---|
| AI-27 | **Audit-label flywheel.** Store outcomes established by the deterministic audit layer (confirmed kills, re-confirmed timeouts, crash classes, non-equivalence proven by AI-10/AI-11) as per-project labelled data to calibrate System 1 models locally. Sharing labels or code outside the project is opt-in only. | C |

## 4. Non-goals (v1.0)

- Mutating compiled extension code (C, C++, Rust, Cython); the boundary is reported instead (COV-3).
- Replacing the test runner; lysis drives existing runners.
- Cross-tool score comparability; scores are comparable only within one fingerprint (CI-8).
- Predictive verdicts: no model-predicted *killed*/*survived* substitutes for execution (AI-2, AI-16).
- Using models to compensate for execution-model defects; fork safety, introspection transparency and signal safety are solved architecturally (EXE, INS), with models limited to detection, diagnosis and routing.

## 5. Traceability to research findings

| Research finding | Requirement groups |
|---|---|
| 1. False verdicts from the execution model | VER, EXE, INS; AI-14, AI-20, AI-24 |
| 2. Structural coverage gaps | COV-1, EXE-1; AI-22 |
| 3. Cost and weak benchmarks | PERF, GOV-2; AI-16, AI-17, AI-25 |
| 4. Mutant quality vs Python faults | QUA; AI-9–AI-12, AI-18 |
| 5. Verdict instability and silent data loss | VER-7–9, VER-11, PERF-3–5, UX-5; AI-17, AI-19, AI-21, AI-23 |
| 6. pytest lock-in and plugin conflicts | ECO, EXE-5, INS-5; AI-23, AI-25 |
| 7. CI/CD gap vs PIT, Stryker, cargo-mutants | CI; AI-15, AI-17 |
| 8. Maintenance risk | GOV; AI-13, AI-26 |
| Open problem 1 — verdict auditing | VER-3–5, VER-8–10; AI-21 |
| Open problem 2 — isolation without start-up cost | EXE-2, EXE-3, EXE-9; AI-20, AI-24 |
| Open problem 3 — import-time mutation | EXE-1, COV-1, PERF-7; AI-22 |
| Open problem 4 — Python-specific operators | QUA-2; AI-9, AI-12 |
| Open problem 5 — equivalent-mutant reduction | QUA-3, QUA-4; AI-10, AI-11, AI-18 |
| Open problem 6 — independent benchmarks | GOV-2, PERF-6; AI-8, AI-25 |
| Open problem 7 — CI-native features | CI-1–CI-5 |

## 6. Success criteria for v1.0

- **Zero** mutants scored as killed by a crash, tool error, or unactivated mutant across the conformance suite.
- **Zero** cases of a dirty working tree after SIGTERM/SIGKILL at any point in a run.
- Module- and class-level mutants generated and executed on all supported platforms.
- Default-tier equivalent-mutant rate published and at or below the best rule-based tool on the shared benchmark.
- PR-scoped (`lysis run --since main`) run on a mid-sized project completes within a typical CI job budget when sharded.
- All criteria above are met with every model disabled (AI-1), and enabling model-assisted components changes no verdict on the conformance suite (AI-2).

## 7. Open items

- Confirm `lysis` on PyPI at registration time, and check GitHub organisation and domain availability.
- Review *titer* (PyPI, v0.2.0, 25 November 2026), a diff-scoped mutation and change-test-adequacy tool released after the research cut-off, against CI-3 and the PR-scoped workflow.
- Follow up the schemata spike (4 December 2026; prototype and findings on branch `spike/schemata-2026-12-04`, `spikes/PROTOTYPE-2026-12-04-schemata/README.md`). It validated warm-worker switching plus escalation (EXE-1, VER-10) on a small sample under Windows.
- Follow up the real-projects spike (4 December 2026; branch `spike/real-projects-2026-12-04`, `spikes/PROTOTYPE-2026-12-04-real-projects/README.md`). On more-itertools, python-dateutil and werkzeug under Windows, audited warm verdicts missed no state leaks and never flipped killed/survived against a fresh-interpreter oracle in 750 body mutants; inline guards with no active mutant cost 1.03–1.10×. Heavier global state, an oracle without lysis's instrumentation and PERF-1's overhead recovery were answered by the stateful-suites spike (next item). Still open: Linux and macOS; a correctness and speed comparison with the optional fork accelerator; and cheaper coverage recording (e.g. `sys.monitoring`).
- Follow up the stateful-suites spike (4–5 December 2026; branch `spike/stateful-suites-2026-12-04`, `spikes/PROTOTYPE-2026-12-04-stateful-suites/README.md`). On Django REST framework (pytest-django), flask-sqlalchemy and Starlette under Windows, audited warm verdicts agreed with a fresh-interpreter oracle on all 726 sampled mutants once every timeout was re-run one at a time, with no missed state leaks and no killed/survived flips; an oracle running the mutant as plain source in a disposable copy agreed with the instrumented one on 150 of 150; inline guards with no active mutant cost 1.01–1.04×. This confirms EXE-1's default beyond libraries, given PERF-1's session-fixture lifetime: per-test teardown broke 144 DRF tests in one pass and ran 81× slower than per-run teardown, which itself broke after about 920 mutant boundaries; keeping session fixtures for the worker's lifetime ran 1,500 boundaries cleanly at 5.8× less cost per warm mutant. 7.7–9.5% of covered body points ran during collection (EXE-1 routing). On Windows, parallel asyncio suites exhausted ephemeral ports and hung, causing every Starlette disagreement and all 9 VER-4 conversions (VER-8, PERF-5). VER-4 found no real conversion in 61 checks, at 26–77% of the audited pipeline's cost. Session fixtures built from the code under test, the throughput PERF-5's resource monitor allows and the cost of falling back to suite order (VER-7b) were answered by the session-fixtures spike (next item). Still open: VER-4's yield on suites with real survivor misclassification, and whether a fixed-size sample with a reported interval (AI-21) should replace a proportion; Linux and macOS.
- Follow up the session-fixtures spike (5 December 2026; branch `spike/session-fixtures-2026-12-05`, `spikes/PROTOTYPE-2026-12-05-session-fixtures/README.md`). On django-oauth-toolkit (migrations run in `django_db_setup`), pint (a session-scoped unit registry) and connexion (session-scoped application factories) under Windows, warm verdicts under PERF-1 agreed with a fresh-interpreter oracle on 684 of 685 sampled mutants, 118 of them executed during session-fixture set-up, once every timeout was re-run one at a time; the exception was an oracle artefact (an order-unsafe test). There were no missed state leaks and no killed/survived flips, and routing session-set-up points fresh changed no verdict at 1.1–1.7× their cost (EXE-1). State built under a mutant was frequent and caused 23 self-poisonings, all caught by VER-3: cached fixture set-up errors, caches in a session-scoped object, and application state built lazily during a test. v0.6's recycle trigger fired after 109 of connexion's 200 body mutants, 96 of them needlessly; the narrowed trigger keeps 13 (PERF-1). Without the warm-up, recycles cascaded. The boundary `gc.collect()` cost 42–74 ms on an idle machine, and 0.1–0.3 ms with the warm heap frozen, catching the same finalizer warnings. Under CPU saturation, VER-8's port-only gate confirmed 19 false timeouts. On an idle machine, Starlette at pool sizes 1–8 gave final verdicts matching the oracle: the resource monitor prevented false timeouts at 15–24 % extra wall time, and VER-8 corrected them without it. Falling back to suite order (VER-7b) needed 1.9–5.6× as many tests per kill; inline guards cost 1.00–1.05×. Still open: detecting state that a test builds lazily and stores in a session-scoped object (only VER-3 catches it, and only when the mutant kills); survivors that leave session state behind; a session-scoped engine whose schema comes from mutated models; non-idempotent custom session fixtures built from the code under test; a finer VER-7b fallback that runs only the order-unsafe tests in their suite position; per-mutant costs on an idle machine; Linux and macOS.
- Follow up the code-swap spike (5–6 December 2026; branch `spike/code-swap-2026-12-05`, `spikes/PROTOTYPE-2026-12-05-code-swap/README.md`). On more-itertools, python-dateutil, werkzeug, connexion and pint under Windows, per-function code swapping (INS-6) and inline guards gave identical final verdicts on all 1,000 sampled function-body mutants, 300 of them in nested functions, lambdas and generator expressions, with no killed/survived flips; on a 200-mutant fresh-interpreter oracle subset both disagreed only on the same test-order effect. Every sampled mutant was reached: 911 swapped directly into a live function and 77 through the enclosing function that creates the closure, lambda or generator expression; activation counts matched on 971 of 980 comparable mutants, the rest being state effects in both directions. A 101-mutant conformance suite found no INS-1/INS-3 violation on CPython 3.11–3.14; swap cannot reach a generator started before the mutant or code a decorator recompiled, and both show zero activations, so VER-5 escalates them. Guard instrumentation could not express `match` pattern mutants; swap ran them in process (COV-1). With no mutant active, on an idle machine, inline guards cost 1.16× (more-itertools) and 1.46× (dateutil; 1.49× in steady state), over INS-6's budget, and 1.00–1.07× elsewhere; swap cost 0.99–1.01×, plus 8–49 ms per mutant (median), most of it compiling the mutant. The live-function index must be built before `gc.freeze()` (whole-heap scans cost 141–306 ms per mutant), and closures created under a mutant (88 in 44 runs) must be reverted: leaving them caused stale code in later mutants, though no wrong verdict (PERF-1, INS-6). Still open: Linux and macOS; CPython 3.10 (no `co_qualname`) and 3.15; mutants that change a closure's layout (none in 7,775 body mutants; QUA-2's argument and attribute removal untested); how often real suites run frames started before the mutant; copies of code objects made while a mutant is active; per-mutant cost against the cheapest mutants and building mutant code ahead of time; why dateutil's guard overhead is larger than the real-projects spike measured.
- Follow up the subprocess spike (6 December 2026; branch `spike/subprocess-2026-12-06`, `spikes/PROTOTYPE-2026-12-06-subprocess/README.md`). On werkzeug (its `dev_server` tests included for the first time), cloudpickle, pebble and a 46-mutant launch-style conformance suite under Windows, propagating the active mutant into child interpreters through a `.pth` start-up hook (EXE-6) agreed with a fresh-interpreter oracle running the mutant as plain source on 338 of 351 sampled mutants; v0.8 without propagation agreed on 171, calling 168 *no coverage* and missing 72 kills. Of the 13 disagreements, 4 ran only in children the hook cannot reach (`-S`, another interpreter), all flagged as unbootstrapped; 4 were kills against timeouts; 5 came from two pebble tests that fail under load with no mutant (3 false kills, 2 *suspect*), which the baseline's two clean passes did not flag (VER-7). 52 kills rested on activation evidence from a child alone (VER-5). The hook reached children started with an explicit `env`, `env={}`, `-I`, `-E`, `os.system`, shells, `multiprocessing` spawn and grandchildren, and tests saw exactly the environment they passed (VER-6). Children started with an explicit environment, `-E` or `-I` wrote bytecode into the project until the hook set `sys.dont_write_bytecode` (EXE-4). Without a Job Object a killed worker left 2–8 werkzeug processes running for hours; with one, none survived in 30 runs, and its tree-wide memory cap stopped a pebble mutant whose children had exhausted the machine's commit limit (EXE-7). Children born under a mutant and alive at the boundary recycled the worker 41 times on werkzeug (PERF-1). The hook costs nothing without a lysis run and 10–17 ms per child during one. Still open: Linux and macOS (`_posixsubprocess.fork_exec`, `os.posix_spawn`, and the `fork` and `forkserver` start methods); children killed during start-up before the hook runs (24 on pebble); restarting session-scoped servers per mutant instead of escalating fresh; tying a long-lived child's reach to the test that started it (PERF-2); detecting flakiness under load (VER-7).
