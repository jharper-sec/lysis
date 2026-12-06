# PROTOTYPE: lysis subprocess spike (6 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/subprocess-2026-12-06`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/<project>/`,
> plus a small conformance suite in `conformance/`. It starts from the code-swap prototype
> (`spike/code-swap-2026-12-05`).

## The question

EXE-6 (M) says: **propagate the active mutant into child interpreters spawned by tests (subprocess,
multiprocessing), or report clearly that a mutant was exercised only out of process.** No spike had tested it.
Every earlier werkzeug run deselected its `dev_server` tests, the ones that start a server in a child process.
v0.8 makes the gap wider:
- the warm worker activates a mutant by swapping a code object in its own memory (INS-6);
- a child interpreter imports the original code from disk;
- and the coverage run (PERF-2) sees only the worker, so code that runs only in children has no covering test.

**Can lysis carry the active mutant into child interpreters, and do verdicts then match a fresh oracle?**
Specifically:
- Which launch styles can a mechanism reach (subprocess, `multiprocessing` spawn, `os.system`, shells,
  grandchildren, `-I`/`-E`, `env={}`, `os.environ.clear()`)? Which can it not, and can it report those?
- How many verdicts does v0.8 as written get wrong on real suites that spawn Python children?
- What do coverage (PERF-2), activation evidence (VER-5), the private channel (VER-6), tree writes (EXE-4) and
  worker clean-up (EXE-7) need?
- What does it cost?

## Verdict

**Yes, with a mechanism lysis owns end to end. Verdicts then match the oracle. Without it, v0.8 gets most
child-reached mutants wrong, and silently: they are reported as "no coverage" or "survived".**

- **Agreement.** 351 sampled mutants on werkzeug (all 24 `dev_server` tests that run on Windows), cloudpickle,
  pebble (process pools) and a 46-mutant conformance suite. The oracle had the mutant as plain source in a
  disposable copy, so children imported it from disk; every disagreement was re-run and the oracle settled by
  majority.
  - With propagation (*prop*), verdicts agreed with the oracle on **338**. prop never reported as *survived*
    a mutant the oracle killed.
  - v0.8 as written (*swap*) agreed on **171**. It called 168 mutants "no coverage", because code reached only in
    children has no covering test, and it missed 72 kills (97 detections counting timeouts): 18 kills on
    werkzeug, 3 on cloudpickle, 7 on pebble and 44 in the conformance suite.
- **prop's 13 disagreements:**
  - **4 the mechanism reports** (conformance): code run only in children the bootstrap cannot reach, an
    interpreter started with `-S` and a different interpreter (3.14) with no bootstrap installed. They come out
    as "no coverage", and the spawn record flags the test as having an **unbootstrapped Python child**, which is
    EXE-6's "report clearly".
  - **4 detected either way** (killed against timeout): a werkzeug reloader mutant that makes the dev server
    restart endlessly, and three pebble mutants.
  - **5 from two flaky pebble tests**, not from propagation: 3 false kills and 2 *suspect*. The same two tests
    (`test_process_pool_orphan_tasks`, `test_process_pool_different_process`) fail intermittently under load
    with no mutant at all. They gave swap 4 false kills and gave the first oracle run 8 false kills, which its
    re-runs overturned. The baseline's two clean passes did not flag them (VER-7). See result 1.
- **Where children matter.** Share of werkzeug's mutation points:
  - 6 % run only in children (the dev server, the reloader);
  - 15 % in both;
  - 9 % at import time in children.

  **52 prop kills rested on activation evidence from a child alone** (18 werkzeug, 34 conformance). VER-5 has to
  accept a probe hit in a child.
- **The mechanism** (Windows; about 340 lines):
  - a `.pth` file in the test environment runs a bootstrap in every Python child before user code;
  - one environment variable, hidden from `os.environ` (`os.putenv`) and re-added by a wrapper around process
    creation whenever a test passes an explicit `env`, tells the child the mutant;
  - a meta-path loader in the child serves the one mutated module with its activation probe.

  It reached every launch style in the conformance suite except the two above: `subprocess` with and without an
  explicit `env`, `env={}`, `os.environ.clear()`, `-I`, `-E`, `-m`, `-c`, `os.system`, `shell=True`, `asyncio`
  subprocesses, `multiprocessing` spawn (`Process` and `Pool`), a grandchild and a child killed mid-run. Tests saw
  exactly the environment they passed. The child-side records cover:
  - started;
  - first probe hit, written immediately because a killed child skips `atexit`;
  - per-test reach in coverage mode, by an epoch counter in shared memory, so a long-lived server attributes
    reach to the test that drove it.
- **Four requirements need more than v0.8 says:**
  1. **EXE-4:** children started with an explicit `env`, `-E` or `-I` write `__pycache__` **into the project**,
     because `PYTHONDONTWRITEBYTECODE` does not reach them. The bootstrap must set `sys.dont_write_bytecode`.
     The timing phase showed it again: its runs without the bootstrap wrote `.pyc` files into the conformance
     tree.
  2. **EXE-7:** a worker that dies leaves its children running:
     - werkzeug dev servers in **every** one of 10 runs without a Job Object (2–8 processes each), still alive
       hours later;
     - cloudpickle `multiprocessing` children in 4 of 5 runs.

     "Workers terminate when the supervisor dies" is not enough. The worker's whole **process tree** must die
     with it, and resource limits must cover the tree. A Windows Job Object did both: 0 survivors in 30 runs, and
     a 6 GB memory cap that applies to grandchildren. One pebble mutant reached that cap; before the cap existed,
     the machine's 128 GB commit limit ran out during the runs (result 5).
  3. **PERF-1:** a child **born under a mutant and still alive** at the boundary keeps running the mutant into
     later mutants (a leaked reloader, a server a test never stops). The worker must kill it or recycle: 41 times
     on werkzeug, 10 on pebble.
     - A child **started before** the mutant (a session-scoped server) never sees it. It shows 0 activations,
       so VER-5 escalates the mutant fresh, which caught it in the conformance suite.
  4. **PERF-2:** coverage must be recorded in children too, or child-only code has no covering test.
     - Attributing a long-lived child's reach to the current test (epoch) works, but it over-attributes: a
       werkzeug reloader leaked by one test keeps reporting reach during later tests (159 tests credited with
       child reach, against 24 that spawn).
     - That costs test time, not correctness.
- **Cost.** The mechanism is cheap; the tests it lets lysis run are not.
  - Each Python child pays 10–17 ms for the bootstrap; suites dominated by child start-up ran 2–8 % slower.
    With no token set, the `.pth` costs nothing measurable.
  - Child-reaching tests are slow, and swap skipped them all as "no coverage": werkzeug took 3.3 h for prop
    against 25 s for swap, most of it 19 real timeouts (the oracle agrees), which PERF-5 budgets and VER-8
    re-confirms. On pebble and cloudpickle, where swap ran most of the same tests, prop took 1.8× and 1.1× as
    long.

The requirements hold, with EXE-6 sharpened from "or report" to a mechanism plus a report, and changes to
EXE-4, EXE-7, PERF-1, PERF-2, VER-5, VER-6, VER-7 and VER-9 (below).

## What the prototype implements

`lysis_spike/child.py` (about 340 lines), `site/install_boot.py` and two worker flags (`--children`,
`--mutant-module`). Everything else is the v0.8 pipeline from the code-swap prototype, identical for every
variant:
- the warm worker with code swapping (INS-6);
- worker-lifetime session fixtures, the warm-up and `gc.freeze()` (PERF-1);
- VER-3, VER-5, VER-7, VER-8 and VER-10 escalation to the fresh-import path;
- the PERF-5 port monitor.

**Parent side (the worker).**
1. **Token.** One environment variable, `LYSIS_CHILD`, holds JSON: the control directory, the mode
   (`off`, `cov`, `mut`), the mutant and its module, and the target packages. It reaches a child two ways:
   - `os.putenv()` only. It is in the C environment that children inherit (`env=None`, `os.system`,
     `os.spawn*`), but not in `os.environ`, so tests don't see it and `os.environ.clear()` doesn't remove it
     (VER-6).
   - `_winapi.CreateProcess` is wrapped, and an explicit environment (`subprocess(env=...)`,
     `multiprocessing`) gets the token added. On Windows every `subprocess` and `multiprocessing` child goes
     through it.
2. **Spawn records.** The wrapper records each spawn: pid, executable, whether it looks like Python, whether
   the environment was explicit. A Python child that never bootstraps is counted.
   - A venv's `python.exe` is a launcher whose child is the real interpreter, so a spawn counts as bootstrapped
     if its pid or its child's started.
3. **Epoch.** In coverage mode the worker writes the current test index into an 8-byte memory-mapped file.
4. **Harvest.** After each test (coverage) or mutant (run), the worker reads the JSONL records children appended
   to the control directory.

**Child side** (`bootstrap()`, run from `zz_lysis.pth` in the test environment's `site-packages`, before any
user code; the same mechanism pytest-cov uses):
- remove the token from `os.environ` (the child sees the environment the test passed), re-put it hidden, wrap
  `CreateProcess` (grandchildren), set `sys.dont_write_bytecode` (EXE-4), record "started";
- **mut:** a meta-path finder serves the one mutated module, compiled from source with the mutant and its
  activation probe (`swap.ProbeApplier` on the whole module, so import-time mutants work too). The probe writes
  a record on its first hit, immediately: children are often killed, and `TerminateProcess` skips `atexit`.
  Counts are written again at exit;
- **cov:** a guard-instrumented overlay for the target packages, recording (epoch, mutation point) the first time
  it sees the pair. The epoch is read from shared memory on each new reach, so a long-lived child attributes
  reach to the test that drove it, not the test that started it;
- **off:** nothing but "started" and propagation.

It never writes to stdout or stderr, because tests compare a child's stderr with `b""`.

**Variants.**

| variant | coverage | mutant in children | child activations count for VER-5 | child born under mutant, alive at boundary |
|---|---|---|---|---|
| `swap` | worker only (v0.8 as written) | no | — | — |
| `prop` | worker + children | yes, warm and fresh paths | yes | worker recycled |
| `prop-norecycle` | worker + children | yes | yes | ignored (ablation; conformance only) |

**Oracle (c′).** As in the stateful-suites spike: the mutant is written as plain source into a disposable copy
of the project, with no lysis code anywhere. A fresh interpreter runs every covering test (child-aware coverage)
in suite order and stops at the first failure.
- Children import the copy: the `.pth` puts the copy's source directory first on their `sys.path`
  (`LYSIS_ORACLE_SRC`).
- `__pycache__` is removed after each mutant, because a stale `.pyc` of the mutated source has the same size
  and the same mtime second as the restored file.
- Test ids that embed the project path (werkzeug parametrizes on a file path) are mapped back to the original
  tree.
- Timeouts are re-run one at a time (VER-8).

**EXE-7.** Each worker is in its own Windows Job Object:
- *kill on close*: closing the last handle, including by the supervisor's death, kills every process in it;
- a 6 GB commit cap on the whole tree.

At the end of each worker the harness counts the descendants still running, then kills them.

## Setup

**Machine.** Windows 11 Pro (22 logical CPUs, 64 GB RAM, 128 GB commit limit), CPython 3.13.1.
- Each project has its own venv (pytest 9.2.0) with the bootstrap `.pth` installed (`site/install_boot.py`).
- Workers run with `-B`, `PYTHONDONTWRITEBYTECODE` and `-p no:cacheprovider`, with each worker's temp directory
  in scratch.
- Every phase checks the clone's tree hash before and after (`results/<project>/treehash.log`). All were
  unchanged except one conformance timing run, which is the EXE-4 finding (result 4).

| key | project (tag) | why | tests | Python children in one pass | tests that spawn | mutants (population) |
|---|---|---|---|---|---|---|
| werkzeug | werkzeug 3.1.9 | `dev_server`: a server per test in a child, the reloader in a grandchild; first spike to include them | 981 | 29 | 24 (of the 25 `dev_server` tests; the unix-socket one skips on Windows) | 1866 |
| cloudpickle | cloudpickle 3.1.3+1 (b92b61d) | pickles in the worker, unpickles in a subprocess | 274 | 116 | 62 | 66 |
| pebble | pebble 5.2.3+5 (f274c00) | process pools: `multiprocessing` spawn, cancel, timeout | 423 | 204 | 117 | 154 |
| conf | conformance suite (`conformance/`) | one launch style per test | 22 | 19 | 21 | 46 |

werkzeug runs the full suite, `dev_server` included (earlier spikes used `-m "not dev_server"`); pebble
deselects one test that hangs on Windows; cloudpickle's `_cloudpickle_testpkg` is installed from a copy, so
installing it writes nothing to the tree.

## Method

1. **Map.** Every mutant, as in the code-swap spike.
2. **Baseline.** A coverage run with propagation in coverage mode: per test, what the worker and its children
   reached, plus the spawn records. Two full passes per lifetime (VER-7a) and the order-safety check (VER-7b).
3. **Sample**, seeded, by where coverage saw the mutation point run:

   | stratum | sample cap |
   |---|---|
   | *child-only* | 70 |
   | *both* | 50 |
   | *parent-only* (control) | 20 |
   | *import-child* (module-level code that children execute when they import the module) | 20 |

   cloudpickle and the conformance suite are sampled in full; pebble's strata are smaller than the caps.
4. **Audited runs**, pool 2: `swap` (v0.8 as written: worker-only coverage, no propagation), then `prop`.
5. **Oracle (c′)** on every sampled mutant, pool 4.
6. **Analysis.**
   - Every prop/oracle disagreement is re-run: the oracle twice more, prop fresh, and prop in a clean warm worker.
   - The oracle verdict is settled by majority (`report.py`).
   - swap is compared with the same settled oracle.
7. **EXE-7** (`orphans`), on werkzeug, cloudpickle and the conformance suite. Five times each, with and without
   the Job Object:
   - kill a worker while the child-reaching tests have children running;
   - kill a supervisor process.

   Then count every descendant still alive 3–8 s later. Descendants are followed continuously from the worker's
   start, so a child spawned just before the kill is not missed.
8. **Timing.** Best of 3, on the tests with child reach, after the other runs; one analysis process was still
   running, so the numbers are a little noisy:
   - the suite with no `.pth` against the bootstrap in *off* mode;
   - building the mutated module in a child against a plain compile;
   - coverage in the worker only against worker plus children;
   - a child's start-up with no token against a token in *off* mode.

**Load.** Up to three projects' pipelines ran at once (pool 2 each, plus the oracle at pool 4). At about 06:15 the
machine ran out of commit (virtual memory); result 5 has the probable cause. Runs that crashed or timed out then
were re-run, or resumed (`--resume`):
- 6 werkzeug oracle start-ups crashed (`STATUS_COMMITMENT_LIMIT`);
- 30 pebble mutants were lost when two warm workers failed to restart (`STATUS_DLL_INIT_FAILED`), and were
  re-run.

The Job Object's 6 GB cap was added after this.

## Results

Tables are printed by `python report.py` from `results/`.

### 1. Verdicts against the oracle

Settled oracle verdicts. *missed kills* means the oracle killed the mutant and the variant did not (timeouts not
counted). The last column counts prop kills whose only activation evidence came from a child.

| project | stratum | n | oracle (settled) | v0.8 swap: agree | swap: missed kills | swap: "no coverage" | prop: agree | prop: disagreements (prop/oracle) | prop kills on child-only evidence |
|---|---|---|---|---|---|---|---|---|---|
| werkzeug | child-only | 70 | survived 36, timeout 19, killed 15 | 0 | 15 | 70 | 69 | bef39737cc killed/timeout | 16 |
| werkzeug | both | 50 | survived 27, killed 23 | 49 | 1 | 0 | 50 | 0 | 2 |
| werkzeug | import-child | 20 | survived 15, unviable 3, killed 2 | 0 | 2 | 20 | 20 | 0 | 0 |
| werkzeug | parent-only | 20 | killed 11, survived 9 | 20 | 0 | 0 | 20 | 0 | 0 |
| werkzeug | **all** | 160 | survived 87, killed 51, timeout 19, unviable 3 | 69 | 18 | 90 | 159 | 1 | 18 |
| cloudpickle | both | 49 | survived 26, killed 22, timeout 1 | 47 | 2 | 0 | 49 | 0 | 0 |
| cloudpickle | import-child | 9 | survived 7, unviable 1, killed 1 | 0 | 1 | 9 | 9 | 0 | 0 |
| cloudpickle | parent-only | 6 | killed 4, survived 2 | 6 | 0 | 0 | 6 | 0 | 0 |
| cloudpickle | **all** | 64 | survived 35, killed 27, unviable 1, timeout 1 | 53 | 3 | 9 | 64 | 0 | 0 |
| pebble | child-only | 9 | survived 5, timeout 4 | 0 | 0 | 9 | 9 | 0 | 0 |
| pebble | both | 36 | killed 19, survived 12, timeout 5 | 28 | 2 | 0 | 33 | d4e908c623 timeout/killed; dfb0a4f40e killed/survived; 050b373aa2 killed/timeout | 0 |
| pebble | import-child | 16 | survived 8, killed 5, timeout 3 | 0 | 5 | 16 | 12 | 3d1df25f75 suspect/survived; c6ff7d9b3f killed/survived; d7a6b0f2db killed/survived; bdad517940 suspect/killed | 0 |
| pebble | parent-only | 20 | killed 9, survived 6, timeout 5 | 19 | 0 | 0 | 19 | 9cae8571f7 killed/timeout | 0 |
| pebble | **all** | 81 | killed 33, survived 31, timeout 17 | 47 | 7 | 25 | 73 | 8 | 0 |
| conf | child-only | 38 | killed 38 | 0 | 38 | 38 | 38 | 0 | 34 |
| conf | import-child | 2 | killed 2 | 0 | 2 | 2 | 2 | 0 | 0 |
| conf | parent-only | 2 | killed 2 | 2 | 0 | 0 | 2 | 0 | 0 |
| conf | uncovered | 4 | killed 4 | 0 | 4 | 4 | 0 | 4, all "no coverage"/killed (`-S`, other interpreter) | 0 |
| conf | **all** | 46 | killed 46 | 2 | 44 | 44 | 42 | 4 | 34 |
| **total** | | 351 | | **171** | **72** | **168** | **338** | 13 | 52 |

- **v0.8 is blind to child-only code.** Every *child-only* and *import-child* mutant was "no coverage" under
  swap: 90 on werkzeug, 9 on cloudpickle, 25 on pebble, 40 in the conformance suite.
  - On werkzeug the oracle killed or timed out 34 of the 70 child-only ones; on pebble 4 of 9 child-only (all
    timeouts) and 8 of 16 import-child.
  - A fresh-import run would not help: in v0.8 the fresh path also applies the mutant only in the worker.
- **Code reached in both is mostly fine under v0.8, but not always.** Out of 135 such mutants, swap reported 4
  that the oracle killed as *survived*:
  - werkzeug `debug:367`;
  - cloudpickle `cloudpickle:225` and `:226`;
  - pebble `pool.channel:120`.

  The first three were killed only by a test whose child executes the mutant; the worker's own execution of the
  same line passed. The pebble one prop killed with activations in both the worker and children. (A fifth,
  pebble `pool.base_pool:81`, timed out under swap and prop and was killed by the oracle: detected either way.)
- **The worker-only control (*parent-only*) never flipped:** 28 of 28 agree under both variants on werkzeug,
  cloudpickle and the conformance suite; on pebble 19 of 20, the twentieth a kill against an oracle timeout.
- **Flaky pebble tests**, independent of propagation. `test_process_pool_orphan_tasks` and
  `test_process_pool_different_process` time pool workers and fail intermittently when the machine is loaded.
  They caused:
  - prop: 3 false kills (`c6ff7d9b3f`, `d7a6b0f2db` on the fresh-routed import-time path, `dfb0a4f40e` fresh
    after a warm timeout). Each survived in the fresh and clean-warm re-runs;
  - prop: 2 *suspect* verdicts (`3d1df25f75`, `bdad517940`). VER-3's no-mutant run in the same order also failed
    the killing test, so the kill was not confirmed. For `bdad517940` that withholds a real kill: the oracle
    killed it three times;
  - swap: 4 false kills (`dfb0a4f40e` among them) and 1 *suspect*;
  - the first oracle run: 8 false kills (7 by `test_process_pool_orphan_tasks`). 13 of pebble's 20 re-runs
    overturned the first oracle verdict: those 8, 3 oracle crashes and 2 timeout/kill swaps.

  VER-3 caught the flake when the no-mutant run also failed, and VER-7's two baseline passes (all green) did not
  see it at all. Flaky detection has to happen under the load the mutation run will have (proposed change 9).
- **Re-runs.** 8 werkzeug disagreements were re-run:
  - 6 were oracle start-up crashes during the commit exhaustion;
  - 1 was a one-off oracle timeout;
  - all 7 re-ran to prop's verdict.

  The eighth is `_reloader:309` (`mtime > old_time` → `<=`): the stat reloader reloads on every scan, so the
  dev server restarts endlessly.
  - The oracle timed out three times;
  - prop killed it warm and fresh (`ConnectionResetError`) and let it survive in a clean warm worker.

  A detected mutant whose kill depends on timing.

### 2. Conformance: which launch styles the mechanism reaches

Two mutants per launch style; activations are worker/child, per mutant.

| case | v0.8 swap | prop | oracle | prop path | activations worker/child |
|---|---|---|---|---|---|
| inproc | killed | killed | killed | warm | 1/0; 1/0 |
| run_script | no coverage | killed | killed | warm | 0/1; 0/1 |
| run_c | no coverage | killed | killed | warm | 0/1; 0/1 |
| run_m | no coverage | killed | killed | warm | 0/1; 0/1 |
| env_explicit | no coverage | killed | killed | warm | 0/1; 0/1 |
| environ_clear | no coverage | killed | killed | warm | 0/1; 0/1 |
| isolated (`-I`) | no coverage | killed | killed | warm | 0/1; 0/1 |
| ignore_env (`-E`) | no coverage | killed | killed | warm | 0/1; 0/1 |
| no_site (`-S`) | no coverage | no coverage | killed | none | — |
| os_system | no coverage | killed | killed | warm | 0/1; 0/1 |
| mp_process | no coverage | killed | killed | warm | 0/1; 0/1 |
| mp_pool | no coverage | killed | killed | warm | 0/1; 0/1 |
| grandchild | no coverage | killed | killed | warm | 0/1; 0/1 |
| killed | no coverage | killed | killed | warm | 0/1; 0/1 |
| long_lived | no coverage | killed | killed | warm→fresh (not activated) | 0/0; 0/0 |
| other_python | no coverage | no coverage | killed | none | — |
| stderr_empty | no coverage | killed | killed | warm | 0/1; 0/1 |
| env_dump | no coverage | killed | killed | warm | 0/1; 0/1 |
| shell_cmd | no coverage | killed | killed | warm | 0/1; 0/1 |
| shell_env | no coverage | killed | killed | warm | 0/1; 0/1 |
| async_exec | no coverage | killed | killed | warm | 0/1; 0/1 |
| born_server | no coverage | killed | killed | warm→fresh (confirm failed) | 0/1; 0/1 |
| (module level) | no coverage | killed | killed | fresh (import-time) | — |

- **Reached:** 20 of 22 launch styles, warm, with the probe firing in the child (activations 0 in the worker,
  1 in the child).
  - `os.environ.clear()` before spawning, `env={}`, `-E` and `-I` all receive the token: the first two through
    the `CreateProcess` wrapper, the last two because the `.pth` runs under them.
  - The test's own view of the child's environment (`env_dump`) matches what it passed: the token is removed
    before user code.
- **Not reached, and reported:**
  - `-S` (no `site`, so no `.pth`);
  - a different interpreter (CPython 3.14 with no bootstrap installed).

  The spawn record flags both tests as having an unbootstrapped Python child, and their mutants come out as "no
  coverage". The oracle kills them, because a source file on disk reaches every interpreter. These are the cases
  EXE-6's "report clearly" must cover.
- **A server started before the mutant** (session fixture, `long_lived`): 0 activations, so VER-5 marks the
  warm run *not activated* and escalates. The fresh run starts the server under the mutant, which kills it.
- **A server started under the mutant and left running** (`born_server`): the warm kill failed VER-3's
  confirmation, because the confirming run talked to the still-running mutant server. The mutant was escalated
  and killed fresh, and the worker recycled. `prop-norecycle` gave the same verdicts, because the
  confirm-failed recycle covered it.
- **Killed children** (`killed`, plus pebble's cancel tests): the probe hit is written on first execution, so a
  child killed by `TerminateProcess` still leaves its evidence.

### 3. Real suites: where the children are

From the coverage run with propagation. "Points" are mutation points in the population.

| project | tests | tests that spawn | tests with child reach | Python children | grandchildren | not bootstrapped | points only in children | in both | at import, in children | worker only |
|---|---|---|---|---|---|---|---|---|---|---|
| werkzeug | 981 | 24 | 159 | 29 | 5 | 0 | 116 | 272 | 161 | 1005 |
| cloudpickle | 274 | 62 | 62 | 116 | 22 | 0 | 0 | 49 | 9 | 6 |
| pebble | 423 | 117 | 104 | 204 | 0 | 24 | 9 | 36 | 16 | 62 |
| conf | 22 | 21 | 19 | 19 | 1 | 2 | 38 | 0 | 2 | 2 |

werkzeug's remaining points: 55 run during collection, 232 are not covered and 25 run at import only in the
worker.

- **werkzeug:** each `dev_server` test runs the server in a child, and the reloader tests in a grandchild.
  - Child-only code is `serving` (57 of 70 sampled), `_reloader` (10), `debug` (2) and `_internal` (1).
  - 41 runs left a child born under the mutant alive at the boundary: reloader grandchildren that the test's
    `terminate()` does not reach on Windows. Each recycled the worker.
  - 159 tests are credited with child reach, against 24 that spawn: a leaked reloader keeps reporting reach
    under later tests' epochs (over-attribution; see PERF-2 below).
- **cloudpickle:** pickles in the worker and unpickles in a subprocess. Nothing is child-only, but 49 of 66
  mutation points run in both.
- **pebble:** pool workers are `multiprocessing` spawn children; most pool code runs in both.
  - 24 Python children in the coverage run never bootstrapped. All had *no start record*: pool workers that the
    cancel and timeout tests terminate while the interpreter is still starting, before `site` runs. They
    executed no project code, but nothing proves that; the spawn record counts them. 20 of prop's audited runs
    had such a child.
  - 10 runs left a child born under the mutant alive at the boundary, and recycled.

### 4. EXE-4: children write bytecode into the project

The conformance suite first ran with `__pycache__` already present from a plain pytest run, which hid this.
- With it removed, children started with an explicit `env`, `-E` or `-I` wrote `childpkg/__pycache__/*.pyc`
  into the tree: `PYTHONDONTWRITEBYTECODE` doesn't reach them and `-B` is not inherited.
- With `sys.dont_write_bytecode = True` in the bootstrap, the tree stayed byte-identical.
- The timing phase reproduced it by accident: its comparison runs *without* the `.pth` wrote
  `childpkg/__pycache__` and changed the conformance tree hash.
- The oracle copies had the same problem, and a stale mutated `.pyc` can be taken as valid for the restored
  source.

### 5. EXE-7: descendants outlive their worker

Descendants alive 3–8 s after the kill, 5 runs each:

| project | kill worker, no job | kill worker, job | kill supervisor, no job | kill supervisor, job |
|---|---|---|---|---|
| werkzeug | 2 2 4 4 4 | 0 0 0 0 0 | 6 8 8 8 8 | 0 0 0 0 0 |
| cloudpickle | 1 1 0 1 1 | 0 0 0 0 0 | 0 0 0 0 0 | 0 0 0 0 0 |
| conf | 0 0 0 0 0 | 0 0 0 0 0 | 0 0 0 0 0 | 0 0 0 0 0 |

- Without the Job Object, killing a werkzeug worker left 2–4 processes in every run, and killing the supervisor
  left 6–8: dev servers, reloaders and their grandchildren. Four `multiprocessing` children from a cloudpickle
  run were still alive 2 h 20 min later.
- The conformance children are short-lived and had exited by the time of the count.
- With the Job Object: **0 survivors in all 30 runs**. In the audited runs it also killed descendants still
  running at normal worker end: under prop, 364 in 78 werkzeug workers and 806 in 35 pebble workers; under swap,
  933 in 12 pebble workers.
- **Memory.** At about 06:15 the machine's 128 GB commit limit was exhausted.
  - Worker start-ups failed (`STATUS_COMMITMENT_LIMIT`, `STATUS_DLL_INIT_FAILED`), the resource monitor's own
    `netstat` failed, and the session running the harness crashed.
  - The probable cause is pebble `605b434107` (`pool/process.py:473`, arithmetic): its oracle run, with no cap,
    ran to its 1,210 s budget, and in the resumed prop run it was the one mutant that reached the 6 GB tree cap
    (peak 6,145 MB). The cap turned it into an ordinary kill. Its verdict is killed under all three.
  - EXE-7's memory limit must apply to the worker's **tree**: a per-process limit does not cover a test's
    children. A Job Object memory cap does: a grandchild got `MemoryError` at 5.9 GB under a 6 GB cap.

### 6. Costs

**Audited runs** (pool 2, concurrent with other projects' runs, so wall times are indicative):

| project | variant | mutants | wall s | cost per covered mutant, median / mean s | workers started | recycles: child born alive | runs with a child activation | runs with an unbootstrapped Python child |
|---|---|---|---|---|---|---|---|---|
| werkzeug | swap | 160 | 25 | 0.1 / 0.5 | 2 | 0 | 0 | 0 |
| werkzeug | prop | 160 | 12,061 | 7.4 / 97.5 | 117 | 41 | 90 | 1 |
| cloudpickle | swap | 64 | 3,061 | 5.2 / 52.9 | 5 | 0 | 0 | 0 |
| cloudpickle | prop | 64 | 3,401 | 28.6 / 86.4 | 17 | 2 | 29 | 10 |
| pebble | swap | 81 | 11,148 | 20.6 / 265.9 | 46 | 0 | 0 | 0 |
| pebble | prop | 81 | 19,627 | 38.0 / 289.4 | 79 | 10 | 19 | 20 |
| conf | swap | 46 | 2 | 0.1 / 0.1 | 1 | 0 | 0 | 0 |
| conf | prop | 46 | 82 | 0.8 / 1.8 | 12 | 0 | 36 | 0 |
| conf | prop-norecycle | 46 | 46 | 0.5 / 1.0 | 12 | 0 | 36 | 0 |

- **werkzeug** is the extreme: swap ran almost nothing, because every child-reached mutant was "no coverage".
  prop's 3.3 h is mostly 19 timeouts (the dev server never answers) plus 117 worker starts, from recycles after
  timeouts and born-alive children. Fewer timeouts are a PERF-5 budget question, not a propagation one.
- **pebble and cloudpickle**, where swap runs mostly the same tests, cost 1.8× and 1.1×. On pebble the extra is
  entirely the 25 mutants swap skipped as "no coverage" (10,807 s of prop's per-mutant cost); on the 56 both
  variants ran, prop's cost was lower (12,634 s against 14,893 s).
- **Over-attribution** (PERF-2's epoch) added about 3 tests per werkzeug child-only mutant and no measurable time.

**The mechanism itself** (best of 3):

| project | tests timed (those with child reach) | suite: no bootstrap / bootstrap s | per child ms | mut-mode module build / plain compile ms | coverage in worker / + children s | child start-up: no token / token (off) ms |
|---|---|---|---|---|---|---|
| werkzeug | 159 | 15.58 / 15.94 | 12.5 | 15.2 / 3.9 | 15.61 / 15.96 | 36.2 / 50.9 |
| cloudpickle | 62 | 25.21 / 27.15 | 16.8 | 15.7 / 4.0 | 25.44 / 27.16 | 35.6 / 49.5 |
| pebble | 98 | 45.59 / 47.43 | 10.2 | 8.2 / 2.2 | 44.81 / 47.55 | 34.1 / 48.8 |
| conf | 19 | 1.08 / 1.39 | 15.2 | 1.4 / 0.2 | 1.04 / 1.34 | 35.3 / 51.2 |

- **Each child pays 10–17 ms**: a bare child start-up goes from about 35 ms to about 50 ms. Suites made of child start-ups ran 2–8 % slower.
- **No token, no cost:** with the `.pth` installed and no token, a child started in 36.3 ms against 36.5 ms with
  no `.pth`. Installing the hook in the user's test environment costs nothing outside lysis runs.
- **Building the mutated module** in the child costs 8–16 ms against 2–4 ms for a plain compile, once per child.
- **Child coverage** costs the same as the bootstrap: the guard overlay adds little on top.

## Proposed requirement changes

Proposals only; the requirements doc is unchanged.

1. **EXE-6: make propagation the mechanism, and the report the fallback.** Proposed text:

   > **Child interpreters.** The active mutant reaches every Python child interpreter a test starts, at any
   > depth, on the warm and fresh paths. lysis installs a start-up hook into the test environment (a `.pth`
   > file, as coverage tools do) that runs before user code in every child. The hook reads the mutant from a
   > channel tests cannot see or clear (VER-6) and imports the mutated module in its place. lysis records every
   > child a test starts. A Python child that did not run the hook (`-S`, another interpreter, killed during
   > start-up) is reported per test and per mutant (VER-9), and a mutant whose code runs only in such children
   > is reported as *not reached out of process*, not as *no coverage* or *survived*.

   - Evidence: prop agreed with the oracle on 338 of 351; v0.8 as written agreed on 171 and missed 72 kills.
   - Every launch style in the conformance suite was reached except the two the hook cannot run in, and both
     were flagged.
2. **PERF-2:** add "Coverage is recorded in child interpreters too, attributed to the test running in the worker
   at the time the child reached the code (not the test that started the child)." 6 % of werkzeug's points run
   only in children. Record the over-attribution that long-lived children cause as a recall-neutral cost.
3. **VER-5:** add "A probe hit in a child interpreter is activation evidence. The child records it at once, since
   children are often killed without running exit handlers." 52 kills rested on it.
4. **VER-6:** add "The channel reaches child interpreters even when a test clears `os.environ` or passes its own
   environment, and is removed from the child's view before user code runs."
5. **EXE-4:** add "Child interpreters started by tests do not write bytecode into the project. Tests can drop
   `PYTHONDONTWRITEBYTECODE` (explicit `env`, `-E`, `-I`), so lysis's start-up hook sets
   `sys.dont_write_bytecode`."
6. **EXE-7:**
   - replace "Workers terminate on their own when the lysis supervisor dies …" with "A worker's whole process
     tree, including processes its tests start, terminates when the worker ends or the supervisor dies
     (SIGKILL included), on every supported platform (e.g. a Job Object on Windows, a process group or cgroup on
     Linux)";
   - add "Resource limits, memory included, apply to the tree, not to each process."
   - Without it, 2–8 werkzeug processes survived each kill, for hours; with no tree memory cap, one mutant's
     children exhausted the machine.
7. **PERF-1:** add "A child interpreter started under a mutant and still running at the mutant boundary is
   killed, or the worker is recycled. A child started before the mutant does not see it, so its tests show no
   activation and escalate (VER-5)."
8. **VER-9:** the trust report records, per mutant:
   - children started;
   - children that ran the mutant;
   - unbootstrapped Python children;
   - kills whose only activation evidence came from a child;
   - descendants killed at the boundary or at worker end.
9. **VER-7:** add "Flakiness detection also runs under the parallelism and load of the mutation run, not only on
   a quiet baseline." Two pebble tests that pass in both baseline passes fail intermittently under load, and
   gave 3 false kills under prop and 4 under swap. Each false kill came from a single failure that VER-3's one
   no-mutant run did not reproduce.
10. **§7:** add a follow-up item for this spike (branch `spike/subprocess-2026-12-06`), and remove
   "Subprocesses (EXE-6)" from the code-swap item's open list.

## Still unanswered

- **POSIX.** Windows only. On Linux and macOS:
  - the wrapper must sit on `_posixsubprocess.fork_exec` and `os.posix_spawn`;
  - `multiprocessing`'s *fork* start method copies the worker with the mutant already swapped in;
  - `forkserver` forks from a server started before the mutant: the token would have to reach it, or the server
    restarted per mutant.

  None of this was tested.
- **`-S` and other interpreters.** Reported, not reached. A `sitecustomize`/`PYTHONPATH` alternative fails for
  more cases: werkzeug and cloudpickle tests set their own `PYTHONPATH`, and `-E`/`-I` ignore it.
- **Children killed during start-up** (pebble's 24). Counted as unbootstrapped, but whether they ran any project
  code before dying is not proved.
- **Long-lived children started before the mutant** (session-scoped servers). They escalate fresh, at fresh cost,
  on every mutant they would carry. Restarting such fixtures per mutant was not tried.
- **Epoch over-attribution.** A leaked long-lived child credits later tests with its reach, which only costs time
  here. A child-to-test link (the spawning test, plus the epoch only while that test runs) was not tried.
- **Prop-norecycle on a real suite.** Whether the born-alive recycle ever changes a verdict was measured only in
  the conformance suite.
- **Flaky kills under load.** The fix proposed for VER-7 (detect flakiness under load) was not prototyped;
  neither was re-confirming kills by a known-flaky test.
- **Timing on an idle machine.** The timing phase ran beside one analysis process.

## How to run

The harness uses clones and venvs in `SCRATCH` (`run_children.py`) and writes logs and temp files there. Every
phase writes `results/<project>/<phase>.json` and checks the clone's tree hash.

```
cd spikes/PROTOTYPE-2026-12-06-subprocess
python site/install_boot.py <venv python>                # once per test venv; --remove to take it out
P=werkzeug                                              # werkzeug | cloudpickle | pebble | conf
python -B run_children.py --project $P --phase map,baseline,sample
python -B run_children.py --project $P --phase audited --variant swap --pool 2
python -B run_children.py --project $P --phase audited --variant prop --pool 2   # --resume keeps saved results
python -B run_children.py --project $P --phase oracle
python -B run_children.py --project $P --phase analyze   # re-runs every prop/oracle disagreement
python -B run_children.py --project $P --phase oraclecheck   # children really import the oracle's copy
python -B run_children.py --project conf --phase audited --variant prop-norecycle
python -B run_children.py --project $P --phase orphans   # EXE-7, with and without the Job Object
python -B run_children.py --project $P --phase timing    # run alone, on an idle machine
python report.py                                         # README tables
```

The supervisor needs `psutil` (orphans phase); the workers run in each project's venv (3.13.1).
