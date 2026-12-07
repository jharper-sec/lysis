# PROTOTYPE: lysis Windows-floor spike (7 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/windows-floor-2026-12-07`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/` (files over
> 1 MB gzipped). It reuses the import-time spike's mutant generator, activation probe, sample, PERF-7 selections
> and ground truth (G), unchanged, on the same Windows clones and venvs.
>
> **Assumption.** The user asked for "a throwaway prototype to validate the requirements" without naming a
> question. This spike takes the one the fork-snapshot spike left first in line: *"The Windows floor needs a
> different lever."*

## The question

With PERF-7 selection, an import-time mutant's cost on Windows is mostly the fresh-import worker's start-up and
collection: 2.3–6.5 s before its first selected test on a quiet machine (import-time spike), against 0.8–1.8 s on
Linux (fork-snapshot spike). Windows has no fork. The fork-snapshot spike proposed hiding start-up with pre-started
workers, which saves latency but not CPU.

**What is the Windows floor made of, and which lever cuts it without changing a verdict?** Specifically:

- **EXE-1 / Open problem 3.** Where do the seconds before the first test go?
- **EXE-4.** Does a bytecode cache that lysis owns, outside the project, keep the tree byte-identical, and how much
  does it save?
- **EXE-1 / VER-1 / VER-5.** Can one long-lived interpreter serve many import-time mutants by purging and
  re-importing the project between them (a **re-import worker**), with verdicts, per-test outcomes, collected sets
  and activation evidence identical to a fresh interpreter? What state survives the purge?

## Verdict

**The Windows floor was mostly bytecode compilation, and the harness caused it: `-B` (EXE-4) forbids writing bytecode
anywhere, and neither the uv-built venvs nor the base interpreter shipped any for most modules. Every fresh worker
compiled pytest, the stdlib, the dependencies, the project and the rewritten tests from source. A lysis-owned
`sys.pycache_prefix` outside the project halves the floor and changes nothing else. A re-import worker on top of it
halves it again. Both gave identical results to a fresh interpreter on all 209 runnable mutants.** On werkzeug the
two together make an import-time mutant 3.0× cheaper, which brings Windows to Linux's fresh-path projection. Where
the selected tests dominate (pint, more-itertools), neither lever matters.

1. **Where the floor goes.** On a quiet machine, the median from start to first test on today's path (F) was
   2.4–6.5 s:
   - starting the interpreter: 0.19–0.28 s;
   - importing pytest, plugins and conftests: 1.5–2.6 s;
   - collection, which imports and rewrites the project and test modules: 0.7–3.7 s.

   CPU time was 94–97 % of wall time (werkzeug: 4.80 s CPU in 5.11 s). So the floor is computation in the worker,
   not antivirus or I/O wait elsewhere. Its cause:
   - the venvs were built by uv, which does not compile bytecode by default (`site-packages/_pytest` had no
     `__pycache__`);
   - the python.org base install had bytecode for only 165 of its 615 stdlib modules;
   - with `-B`, nothing compiled is ever kept, so all of it is compiled again in every worker. pytest's assertion
     rewriting of test modules is redone every time too.
2. **Fc: a lysis-owned bytecode cache is free safety-wise.** `-X pycache_prefix=<lysis dir>` with writes on sends
   every `.pyc` there: importlib's and pytest's assertion rewriter's (both honour `sys.pycache_prefix`). Results:
   - **Correctness:** Fc matched F on 209/209 mutants in verdict, per-test outcome vector, collected set and probe
     hits, and in all four whole-suite null runs.
   - **EXE-4:** every project tree hash was identical before and after every phase, and no `.pyc` appeared in any
     project.
   - **Cache:** 300–430 files, 7–10 MB per project. Filling it costs once: a cold collection took 7.9–15.2 s
     against F's 2.6–7.2 s. Warm, it took 1.2–2.4 s.
   - **Quiet machine, median request to first test:** 4.17 → 1.67 s (werkzeug), 3.70 → 2.14 (dateutil),
     6.54 → 2.85 (pint), 2.40 → 1.24 (more-itertools).
   - **Per mutant (mean wall):** 1.88×, 1.27×, 1.06× and 1.07×. CPU fell by as much as wall time, so the saving
     holds on a saturated pool.
3. **R: the re-import worker shares the rest.** R is one interpreter, with Fc's cache, that runs a whole pytest
   session per mutant. Between sessions it:
   - deletes from `sys.modules` every module from the project tree, and every module the session imported that did
     not come from the environment (stdlib, `site-packages`, built-in);
   - restores `sys.path`, `sys.meta_path`, `os.environ`, cwd and warnings filters;
   - **rebinds every top-level attribute of a kept module that the session rebound**, from a shallow snapshot taken
     before the session (5–12 ms);
   - runs `gc.collect()`.

   pytest, its plugins and third-party modules stay loaded. Results:
   - **Correctness:** R matched F on 209/209 mutants in verdict, outcomes, collected set and probe hits. A
     no-mutant whole-suite canary run in each worker after its 7–18 mutants matched the reference in all 16
     workers.
   - **Quiet machine, median request to first test:** 0.52 s (werkzeug), 0.77 (dateutil), 1.27 (pint),
     0.19 (more-itertools).
   - **Per mutant (mean wall) against F:** 3.01×, 1.63×, 1.05× and 1.13×. The median is 3.5× on werkzeug and 4.2× on
     dateutil.
   - **Cost:** the purge and `gc.collect()` took 50–320 ms per session. A worker held 75–155 MB private memory after
     its share of mutants.
4. **R leaked twice before it was right, and VER-3 would not have caught it.** Both leaks were found by the null and
   canary checks on werkzeug:
   - **`sys.displayhook`:** importing `werkzeug.debug.console` installs a display hook and keeps the previous one as
     `_displayhook`. In R's second session, the re-imported module saved the first session's hook as "original", and
     `test_console_closure_variables` failed with no mutant. Restoring rebound attributes of kept modules fixed it.
     The restore list per session is short but real:
     - every suite: `tempfile.tempdir` and `tempfile._name_sequence`;
     - werkzeug: `sys.displayhook`, `uuid._node`, the `mimetypes` tables, asyncio's event-loop policy and two
       `sysconfig` caches;
     - dateutil: hypothesis's `running_under_pytest` and `in_initialization` flags.
   - **Modules from a test's tmpdir:** `test_import_string_provides_traceback` writes packages `a` and `b` to its
     tmpdir and imports them. Purge v1 removed only modules from the project tree, so `a` survived. Three of four
     canaries then failed that test with no mutant, and one mutant's run gained a false failure (the mutant was
     killed anyway). Purging every module the session imported that did not come from the environment (v2) fixed
     it. v1's werkzeug runs are kept in `results/werkzeug/agree-R-purge-v1.json`.

   Either leak could have produced a false kill, and VER-3 as written confirms a fresh-path kill with a no-mutant
   run **in a fresh interpreter**, where the leak is absent, so the false kill would be confirmed. Some cross-session
   state is still not undone: in-place growth of kept containers. `logging._handlerList` grew by 4–5 weakrefs per
   session in every suite, and freezegun's module cache and `re`'s caches grew too. None changed an outcome here.
5. **Pre-started workers (not built) would not help a saturated pool.** F's floor is CPU in the worker itself, so
   starting workers early hides it from the request's latency, but the pool still spends it. Fc and R remove it.
6. **What it buys.** Projected over every import-time mutant, one at a time:

   | | Windows F | Windows Fc | Windows R | Linux fresh (fork-snapshot spike) |
   |---|---|---|---|---|
   | werkzeug | 15.9 min | 8.4 min | 5.3 min | 5.0 min |
   | dateutil | 40.9 min | 32.2 min | 25.1 min | 5.5 min |
   | pint | 36.3 min | 34.3 min | 34.5 min | 12.5 min |
   | more-itertools | 27.3 min | 25.6 min | 24.1 min | 7.1 min |

   These use the mean wall per mutant from the timing subsets. What is left on dateutil, pint and more-itertools is
   the tests themselves, which ran 2.4–3.5× slower on Windows (fork-snapshot spike). The Linux figures came from
   uv-built venvs in Docker too, probably also under `-B`; whether Fc helps there was not measured.
7. **VER-8 again.** Under load, dateutil had 7 timeouts across F, Fc and R (one in R, whose worker was replaced).
   All finished when re-run alone with twice the budget.

## What the prototype implements

| File | What it does |
|---|---|
| `lysis_spike/mutate.py`, `switch.py`, `probe.py` | Unchanged from the import-time spike. |
| `lysis_spike/worker.py` | The import-time spike's fresh-import worker (reach recording removed), with timing marks: worker start, `pytest_sessionstart`, `pytest_collection`, first test, end; process CPU time; and memory. `once` runs one session and exits (F, Fc). `serve` is R: one session per spec path read from stdin, then snapshot/purge/restore as above, replying on a private copy of stdout (fds 1 and 2 go to a log). The purge rule and the restore report what they did per session (`purged`, `kept_new`, `rebound`, `grown`, `added_attrs`). |
| `run_floor.py` | Phases `warm null agree retime timing importtime analyze`; `RWorker` client (pipe protocol, reader thread, `taskkill /T` and restart on timeout). |
| `report.py` | `results/report.md`. |

### Variants

| | Process | Bytecode | Shared between mutants |
|---|---|---|---|
| **F** | new interpreter (today's fresh-import path) | `-B`: nothing cached | nothing |
| **Fc** | new interpreter | `-X pycache_prefix=<scratch>/pyc/<project>`, writes on | compiled bytecode, rewritten test modules |
| **R** | one long-lived interpreter per pool slot; a whole pytest session per mutant | as Fc | as Fc, plus the interpreter, pytest, plugins and every module from the environment |

All variants run the mutant's S2 selection from the import-time spike, in suite order. `agree` runs every sampled
mutant without stopping at the first failure. For R, each of the pool's workers starts with a collection-only
warm-up and serves a seeded-shuffled share, so a mutant's predecessors in its interpreter are arbitrary; it ends
with a whole-suite no-mutant canary. `timing` runs a seeded 12-mutant subset per project, F / Fc / R interleaved,
stopping at the first failure, at pool 2 with nothing else running. The mutated module is never cached: its loader
compiles the mutant from the AST in every variant.

## Setup

Same machine, clones, pins and venvs as the import-time spike: Windows 11, 16-core laptop (Core Ultra 9 185H),
CPython 3.13.1 (python.org install, bytecode for 165 of 615 stdlib modules), venvs made by uv 0.10.7 (no bytecode
compiled), pytest 9.2.0. werkzeug 3.1.9 (956 tests, `-m "not dev_server"`), python-dateutil 4.0.0 (5,318),
pint 0.26.2 (2,690, no numpy), more-itertools 11.2.1 (765). Workers run with `-P`, `PYTHONHASHSEED=0`, a per-run
`TEMP` (R: per worker), `-p no:cacheprovider`, and no inherited `PYTHON*` variables (the shell sets
`PYTHONDONTWRITEBYTECODE=1`, which would silently disable Fc's writes). `agree` ran pool 4 per project with up to
three projects at once (**under load**). Sample, selections and G are the import-time spike's (copied in as
`results/*/from-import-time-*`, not committed again).

## Results

`results/report.md` (from `report.py`), main rows:

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| Sampled import-time mutants (runnable: S2 not empty) | 63 (63) | 63 (63) | 25 (21) | 62 (62) |
| F verdicts | survived 41, killed 9, killed (collection) 7, unviable 6 | killed 28, unviable 18, survived 17 | survived 13, killed 8, no coverage 4 | survived 47, killed 15 |
| Fc vs F: verdict / outcomes / collected / probe hits equal | 63 / 63 / 63 / 63 | 63 / 63 / 63 / 63 | 21 / 21 / 21 / 21 | 62 / 62 / 62 / 62 |
| R vs F (purge v2): same four | 63 / 63 / 63 / 63 | 63 / 63 / 63 / 63 | 21 / 21 / 21 / 21 | 62 / 62 / 62 / 62 |
| F vs G: detection differs | 0 | 0 | 1 (pint's known order-unsafe test) | 0 |
| R canaries with an outcome difference (purge v2) | 0 of 4 | 0 of 4 | 0 of 4 | 0 of 4 |
| Whole-suite collection: F / Fc cold / Fc warm | 4.66 / 7.88 / 1.50 s | 4.01 / 12.85 / 1.86 s | 7.19 / 15.16 / 2.40 s | 2.64 / 8.43 / 5.18 s (under load) |
| `.pyc` in the project tree after every phase | 0 | 0 | 0 | 0 |

Quiet machine (12 mutants each, stop at the first failure, pool 2; verdicts equal across F / Fc / R: 12/12 on every
project):

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| Request to first test, median: F / Fc / R | 4.17 / 1.67 / 0.52 s | 3.70 / 2.14 / 0.77 s | 6.54 / 2.85 / 1.27 s | 2.40 / 1.24 / 0.19 s |
| Wall per mutant, mean: F / Fc / R | 5.11 / 2.72 / 1.70 s | 12.38 / 9.75 / 7.62 s | 83.75 / 79.10 / 79.56 s | 20.50 / 19.19 / 18.07 s |
| Wall per mutant, median: F / Fc / R | 5.03 / 2.52 / 1.42 s | 6.21 / 3.62 / 1.46 s | 107.2 / 101.9 / 102.5 s | 21.50 / 20.76 / 19.98 s |
| Worker CPU per mutant, mean: F / Fc / R | 4.80 / 2.35 / 1.60 s | 11.67 / 8.79 / 7.29 s | 81.5 / 76.5 / 77.4 s | 19.72 / 18.18 / 17.51 s |
| Test loop, median | 0.5 s | 0.4–0.6 s | 100 s | 19–20 s |
| F: interpreter / pytest + plugins + conftests / collection | 0.19 / 1.68 / 2.28 s | 0.27 / 1.77 / 1.65 s | 0.28 / 2.55 / 3.69 s | 0.19 / 1.51 / 0.69 s |
| Fc: same | 0.20 / 0.73 / 0.72 s | 0.28 / 0.84 / 1.00 s | 0.27 / 1.48 / 1.09 s | 0.19 / 0.61 / 0.42 s |
| R: session start / collection (from request) | 0.03 / 0.49 s | 0.04 / 0.73 s | 0.31 / 0.93 s | 0.02 / 0.16 s |

`-X importtime` of a whole-suite collection (`-s`, so collection imports are visible) puts F's self time at
0.8–0.9 s in pytest, 0.8–1.0 s in the stdlib, up to 1.5 s in third-party packages (dateutil: hypothesis, freezegun)
and 0.07–0.6 s in the project. Fc cuts each group by 1.6–8×. pytest's assertion rewriting of test modules is not
attributed by `importtime` and shows up only in the collection mark.

## Proposed requirement changes

Proposals only; the requirements doc is not changed by this spike.

- **EXE-4.** Replace *"Bytecode writing is disabled with `-B` or `sys.dont_write_bytecode`"* with: bytecode is
  **redirected** to a lysis-owned cache outside the project (`sys.pycache_prefix`, set in the worker and by the
  start-up hook in children, since `-I` and `-E` ignore `PYTHONPYCACHEPREFIX`). `-B` / `sys.dont_write_bytecode` is
  only a fallback when the cache cannot be used. The mutated module is never read from or written to the cache. The
  byte-identical-tree check is unchanged. Disabling bytecode made every fresh worker on Windows compile pytest, the
  stdlib and every dependency from source: the cache cut time to the first test 1.7–2.5× on these suites.
- **EXE-1.** Record that the fresh path's Windows floor (3–9 s, against 0.8–1.8 s on Linux) was measured with no
  bytecode cache. With a cache it is 1.2–2.9 s to the first selected test. Add a **re-import worker** as an optional
  accelerator for the fresh-import path, on every platform (S, not M). It is one interpreter that serves mutants
  one pytest session at a time. Between them it purges every module from the project tree and every module the
  session imported from outside the environment, restores interpreter state, and rebinds attributes of kept modules
  that the session rebound. It is never required for correctness, and its results are subject to the VER-3 and
  VER-10 changes below. It gave identical results on 209 mutants and, where start-up dominates, a further 1.3–1.6× per mutant
  over the cache (mean wall; 1.8–2.5× median).
- **VER-3.** For a kill on the re-import path, the equivalent state is a no-mutant session **in the same worker**
  (or the kill escalates to a fresh interpreter). A fresh-interpreter no-mutant run cannot reproduce a cross-session
  leak, so it would confirm a leak-made false kill.
- **VER-10 / PERF-1.** A re-import worker runs a no-mutant **canary** periodically. A canary that differs from the
  baseline recycles the worker, and every kill since its last clean canary is re-run in a fresh interpreter. Rebound
  attributes and in-place growth of kept modules are recorded per mutant.
- **VER-9.** Add to the trust report: whether the bytecode cache was cold or warm, the re-import path's rebinds per
  mutant (module.attribute), in-place growth of kept containers, canaries and their results, and re-import worker
  recycles by reason.
- **PERF-6 / GOV-2.** Benchmarks record whether the environment and the base interpreter ship bytecode (uv does
  not by default; this python.org install had it for 27 % of the stdlib), and whether lysis's cache was warm. A
  cold-cache run costs more than F once.
- **Open problem 3.** Updated projections for the fresh path on Windows: werkzeug 15.9 → 5.3 min, dateutil
  40.9 → 25.1 min (F → R). Where selected tests dominate, start-up is no longer the lever.

## Still unanswered

- **Environments that ship bytecode.** pip compiles at install, so F is cheaper there and Fc's gain smaller. The
  import-time breakdown bounds it: third-party plus pytest was 0.87–2.4 s of F's self time.
- **The cache's own risks.** Two cold workers writing the same file (importlib writes atomically and ignores
  failures; not stressed here). Timestamp-validated `.pyc` files and a source edited twice within one second at the
  same size (lysis never edits sources, but PERF-4's incremental runs see user edits). The cache's size across
  Python versions and projects, and when to clear it.
- **R on harder suites.** None of these suites has its own C extension (a single-phase-init module cannot be
  re-imported), Django-style global set-up in a kept package (`django.setup()`, app registries), session-scoped
  servers or threads alive across sessions, or child interpreters (EXE-6). R was not run with VER-3 confirmations.
  Memory growth over hundreds of sessions was not measured (75–155 MB after up to 18).
- **Warm path and baseline.** The cache would also cut warm-worker start-up, the baseline and coverage runs, and
  child interpreters started by tests. Not measured.
- **Linux and macOS.** The cache probably helps there too (the Linux spikes also used uv venvs and `-B`); not
  measured. Pre-started workers were not built.

## How to run

```sh
# clones and venvs of the import-time spike (see its README); copy its results/<project>/{mutants,sample,select,
# null,truth}.json[.gz] to results/<project>/from-import-time-<name> here
<venv>/python -B run_floor.py --project werkzeug --phase warm,null,agree,retime,analyze --pool 4
<venv>/python -B run_floor.py --project werkzeug --phase importtime,timing,analyze --pool 2   # quiet machine
python report.py          # writes results/report.md
```
