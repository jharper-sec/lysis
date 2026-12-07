# PROTOTYPE: lysis fork-snapshot spike (7 Dec 2026)

> **Throwaway code.** It answers one question; do not build on it. It lives on the throwaway branch
> `spike/fork-snapshot-2026-12-07`; main keeps only the validated decisions (via the requirements doc, after review).
> Like the previous spikes it is a runnable harness that writes every intermediate result to `results/` (files over
> 1 MB gzipped). It reuses the import-time spike's mutant generator, activation probe and binding-reach selection
> (S2), and adds a worker that can run as a **zygote**: a fork server paused at a fork point.

## The question

The import-time spike made PERF-7 selection an M requirement and ended with: *"start-up plus collection (3–9 s) is
now the floor of an import-time mutant, so the next lever is a cheaper fresh interpreter, not fewer tests."* EXE-1
allows an optional POSIX fork server, and EXE-2/EXE-3 say where and when it may fork; nothing had measured one.

**Can a fork server remove the start-up floor of the fresh-import path on Linux without changing a verdict, and
where must it fork?** Specifically:

- **EXE-1 / Open problem 3.** How much of a fresh-import run does a fork save?
- **EXE-2.** EXE-2 puts the snapshot "post-import, pre-fixture". For an import-time mutant the mutated module must
  not be imported yet, so where is the latest point that is the same for every mutant of a module?
- **EXE-2 / EXE-3.** What state does a child inherit at that point, and what must it change?
- **VER-1 / VER-3 / VER-5.** Are verdicts, per-test outcomes, collected sets, activation evidence and kill
  confirmations identical to a fresh interpreter?

## Verdict

**A fork server is safe here but barely worth having. Forked runs matched fresh interpreters exactly on all 213
mutants, but on Linux a fork removes only about 0.4 s per mutant: 1.3× on werkzeug and dateutil, nothing measurable
on pint and more-itertools. The 3–9 s floor was mostly a Windows cost: on Linux a fresh interpreter reaches its
first selected test in 0.8–1.8 s, and the fork can save only the part before the mutated module is imported.**
EXE-1 should keep the fork accelerator optional and off the critical path. The Windows floor needs a
different lever.

1. **No verdict changed.** On the import-time spike's 213-mutant sample (werkzeug, dateutil, pint,
   more-itertools), each fork variant was compared with a fresh interpreter (F) on the same selection and order,
   with no stop at the first failure:
   - all three variants gave the same verdict on 213/213 mutants;
   - all three gave the same per-test outcome vector on 209/209 mutants with a non-empty selection;
   - all three collected the same tests, within the selected files, on 209/209.
   The variants were the shallow zygote (Z), the deep zygote (Zd), and a naive fork with nothing made private (Zn).
   VER-3 prefix confirmations agreed on all 60 kills, including pint's 2 *suspect* (its known order-unsafe test,
   now seen on both platforms). Probe hits differed only for Zd on 20 *unviable* mutants: a module whose import
   raises is imported again by every test module that asks for it, and Zd collected a different set of modules
   before its fork point. Forked full-suite null runs matched fresh ones test for test on all four projects.
2. **The latest common fork point is early.** The fork must come before the mutated module is imported. The latest
   such point comes from one of two designs:
   - **shallow:** the start of collection, or the module's own import if a conftest or plugin imports it first;
   - **deep:** the module's first import during a whole-suite collection.

   Package `__init__` modules and conftests import most modules almost at once, so both designs fork after
   0.4–1.0 s in-process: interpreter, pytest, plugins, conftests and some of the package. Conftests import 4 of
   dateutil's 8 modules with import-time mutants, and 8 of pint's 9, before collection. Each of those needs a
   zygote of its own, paused inside that import (35–43 MB RSS each, copy-on-write).
3. **What a fork saves.** On a quiet machine (12 mutants per project, pool 2, the real path: stop at first
   failure), median time from request to first test:

   | | F | Z | Zd |
   |---|---|---|---|
   | werkzeug | 1.11 s | 0.69 s | 0.67 s |
   | dateutil | 1.29 s | 0.91 s | 0.95 s |
   | pint | 1.83 s | 1.42 s | 1.39 s |
   | more-itertools | 0.77 s | 0.24 s | 0.20 s |

   The rest of start-up is importing the mutated module and everything after it, plus collecting the selected
   test modules. A fork cannot share either. Per mutant that is 1.33× (werkzeug) and 1.30× (dateutil), but 1.01×
   on pint, whose selected tests run for 33 s. On more-itertools it is 1.1× once the two mutants that select a
   thread-timing test (58–141 s per run, in either direction) are left out. The deep design gains nothing over
   the shallow one. `os.fork()` itself took 0.7–1.0 ms.
4. **The floor is a platform cost.** With the same pins and package versions, werkzeug, dateutil and pint ran
   2.4–3.5× faster on Linux (more-itertools ran slower, because of one thread-timing test). Start-up was 4–6×
   cheaper: 0.8–1.8 s here against 3.3–8.7 s to collection done on Windows (measured under load there). Projected over every import-time mutant (one
   at a time; Windows figures from the import-time spike):

   | | Windows, fresh (best) | Linux, fresh | Linux, forked (Z) |
   |---|---|---|---|
   | werkzeug | 20 min | 5.0 min | 3.8 min |
   | dateutil | 48 min | 5.5 min | 4.3 min |
   | pint | 36 min | 12.5 min | 12.4 min |
   | more-itertools | 24 min | 7.1 min | 6.3 min |

   (more-itertools without its thread-timing outliers.) On Linux, import-time mutants stop being the expensive part
   of a run even without a fork server. On Windows there is no fork. The remaining lever there is to hide start-up
   rather than share it: pre-started workers waiting at the shallow fork point (not tried).
5. **The snapshot is part of every mutant's state (EXE-2).** The first version of the zygote read `/proc/self/status`
   without closing the file. Every child inherited it, its `ResourceWarning` surfaced in the first test's set-up,
   and dateutil (`filterwarnings = error`) failed `test_easter_western[easter_date0]` in every forked run. Anything
   lysis does in the fork server before forking must leave nothing behind.
6. **What a child inherits.** At every one of the 51 fork points there was only the main thread and no socket
   (EXE-3's checks are cheap: `/proc/self/task` and the fd table). Every child inherited 6–7 file descriptors that
   point at the zygote's output:
   - its log: stdout, stderr, pytest's `faulthandler` copy, pytest capture's saved originals;
   - 2–4 of pytest's global capture files, unlinked temporary files that pytest truncates after reading.
   Capture was active ("started") at every fork point inside an import. Z gave each child its own log and fresh
   capture files at the same fd numbers. Zn shared them, and still produced identical verdicts and outcomes here:
   captured output only feeds reports. The interleaved output was not examined. Privatising is cheap and
   should be required.
7. **A deep snapshot fights pytest's collection model.** pytest lists a directory, asking `pytest_ignore_collect`
   about every file in it, before importing any of them. So a child forked while a test module is importing
   cannot drop the rest of that directory: Zd first collected 893 of werkzeug's 956 tests against F's 342. An
   empty `pytest_make_collect_report` for unselected modules fixed it, with verdicts unchanged. The deep design
   is more machinery for no gain (finding 3).
8. **Kill confirmation (VER-3) is cheaper forked.** Prefix confirmations of kills, under load: werkzeug 17 s →
   10 s (Z) / 8 s (Zd), dateutil 65 → 50 / 40 s, pint about equal (its prefixes are long).
9. **VER-8 again.** One fresh more-itertools run timed out under load (298 s) and finished in 104 s when re-run alone
   with twice the budget. A forked run of the same mutant had passed: confirming timeouts before they count
   matters for forked and fresh paths alike.

The tree hashes of all four projects were identical before and after every phase (`results/*/treehash.log`). Fresh
runs on Linux matched the Windows ground truth (G) on detection for 212 of 213 mutants. The exception is pint's
order-unsafe *suspect*, which Windows G scored as a survivor.

## What the prototype implements

| File | What it does |
|---|---|
| `lysis_spike/mutate.py`, `switch.py`, `probe.py`, `importsel.py` | Unchanged from the import-time spike. |
| `lysis_spike/worker.py` | The import-time spike's fresh-import worker plus **zygote mode**. A zygote runs the same start-up and stops at its fork point: the `sys.meta_path` finder sees the first import of its module, or `pytest_collection` (tryfirst) starts, or, for a deep zygote, `pytest_runtestloop` starts. It reports the state there: threads, tasks, fd table, capture state, RSS, loaded modules. Then it serves requests on a pipe, one `fork()` per request, and reaps children. A child calls `setpgid`, sets its own `TMPDIR` and resets `tempfile.tempdir`. With priv it `dup2`s its own log over every fd pointing at the zygote's log, and a fresh `O_TMPFILE` over every unlinked temporary file. It then continues the paused run as its request: the mutated or original module at its import, `config.args` narrowed to the selected files (shallow), or unselected modules pruned (deep). Records timing marks. |
| `run_fork.py` | Phases `map null reach sample select zygotes agree retime timing analyze`; `Zygote` client (pipes, reader thread, kill by process group on timeout). |
| `report.py` | `results/report.md`. |
| `docker/` | Container set-up (image from the Linux spike) and a runner that copies the harness per invocation. |

### Variants

| | Process | Fork point | Collection in the child |
|---|---|---|---|
| **F** | new interpreter (today's fresh-import path) | — | selected files |
| **Z** | fork of a shallow zygote, inherited output made private | start of collection; or the module's first import, if earlier (conftest, plugin) | selected files (`config.args`) |
| **Zd** | fork of a deep zygote (whole-suite collection), made private | the module's first import wherever it happens, else the start of the test loop | files collected before the fork point, plus selected files (unselected modules pruned) |
| **Zn** | as Z, nothing made private (a naive fork server) | as Z | as Z |

All variants run the mutant's S2 selection in suite order. `agree` runs them without stopping at the first failure
and compares them. `timing` runs F, Z and Zd stopping at the first failure, interleaved, on a quiet machine. Kills
are confirmed (VER-3) by a no-mutant run of the prefix up to the first killer: Fc fresh, Zc and Zdc forked from the
same zygote. A verdict counts a failing test as a kill only if it passes in the fresh null run (dateutil has 3
tests that fail on Linux with no mutant, from system tz data).

## Setup

Docker on the WSL2 kernel 5.15 (image `lysis-linux-spike` from the Linux spike), 16 CPUs, CPython 3.13.18
(python-build-standalone via uv), pytest 9.2.0. The pins and every package version match the import-time spike's
Windows venvs. Workers run with `-B -P`, `PYTHONHASHSEED=0`, a per-run `TMPDIR`, `-p no:cacheprovider`. The
sample is the import-time spike's Windows sample (content-based ids, all 213 found); selection, reach and null runs
were recomputed on Linux. The `agree` phases ran with up to three projects at once (pool 3–6 each); `timing` ran
one project at a time at pool 2 with nothing else running.

| Project | Pin | Suite | Null run (fresh / forked) | S2 mean selection |
|---|---|---|---|---|
| werkzeug | 3.1.9 | 956 tests (`-m "not dev_server"`) | 5.0 / 4.2 s | 20 % |
| python-dateutil | 4.0.0 | 5,318 tests | 16.3 / 15.3 s | 28 % |
| pint | 0.26.2 | 2,690 tests | 40.7 / 36.2 s | 65 % |
| more-itertools | 11.2.1 | 765 tests | 99.3 / 99.0 s (one thread-timing test: 88 s) | 6 % |

## Results

`results/report.md` (from `report.py`):

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| Null run: fresh vs fresh / fresh vs forked outcome differences | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Mutants (body / import-time) | 1680 / 186 | 2866 / 201 | 1596 / 26 | 1200 / 80 |
| Modules with import-time mutants / imported before collection (own zygote) | 26 / 0 | 8 / 4 | 9 / 8 | 2 / 0 |
| Shared zygote: fork point after (wall), RSS | 0.53 s, 38 MB | 0.51 s, 37 MB | 0.64 s, 43 MB | 0.55 s, 35 MB |
| Deep zygotes (sampled modules): fork point after (in-process) | 0.50–0.98 s | 0.39–0.49 s | 0.42–0.55 s | 0.78–0.82 s |
| At every fork point: threads / sockets | 1 / 0 | 1 / 0 | 1 / 0 | 1 / 0 |
| F verdicts | killed 9, killed (collection) 7, survived 41, unviable 6 | killed 28, not activated 3, survived 14, unviable 18 | killed 8, no coverage 4, survived 13 | killed 15, survived 47 |
| Z vs F: verdict / outcome vector / collected / probe hits equal | 63/63 / 63/63 / 63/63 / 63/63 | 63/63 / 63/63 / 63/63 / 63/63 | 25/25 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| Zd vs F | 63/63 / 63/63 / 63/63 / 59/63 | 63/63 / 63/63 / 63/63 / 47/63 | 25/25 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| Zn vs F | 63/63 / 63/63 / 63/63 / 63/63 | 63/63 / 63/63 / 63/63 / 63/63 | 25/25 / 21/21 / 21/21 / 21/21 | 62/62 / 62/62 / 62/62 / 62/62 |
| F (Linux) vs Windows G: detection equal | 63/63 | 63/63 | 24/25 | 62/62 |
| VER-3 prefix confirmations of kills: Fc / Zc / Zdc (under load) | 9 confirmed: 17 / 10 / 8 s | 28 confirmed: 65 / 50 / 40 s | 6 confirmed, 2 *suspect*: 138 / 133 / 144 s | 15 confirmed: 121 / 157 / 69 s |

The 3 dateutil *not activated* mutants are on `tz/_tzfile.py:646`, a line that does not run on Linux (Windows G:
survived). The 4 pint *no coverage* mutants are numpy wrappers (numpy not installed), as on Windows.

Quiet machine (`timing`; stop at the first failure; 12 mutants per project, pool 2):

| | werkzeug | dateutil | pint | more-itertools |
|---|---|---|---|---|
| F wall per mutant: mean / median | 1.62 / 1.42 s | 1.65 / 1.57 s | 28.84 / 34.61 s | 18.86 / 7.18 s (5.32 s mean without the 2 thread-timing mutants) |
| Z wall per mutant: mean / median | 1.22 / 0.96 s | 1.27 / 1.22 s | 28.50 / 34.25 s | 19.11 / 6.61 s (4.75 s) |
| Zd wall per mutant: mean / median | 1.20 / 1.00 s | 1.28 / 1.22 s | 28.44 / 34.16 s | 25.97 / 6.63 s (4.74 s) |
| Request to first test, median: F / Z / Zd | 1.11 / 0.69 / 0.67 s | 1.29 / 0.91 / 0.95 s | 1.83 / 1.42 / 1.39 s | 0.77 / 0.24 / 0.20 s |
| Test loop (F), median | 0.16 s | 0.11 s | 32.76 s | 6.44 s |
| Speed-up per mutant (mean): Z / Zd | 1.33× / 1.36× | 1.30× / 1.29× | 1.01× / 1.01× | 1.12× / 1.12× (outliers excluded) |
| `os.fork()` in the zygote, median | 0.9 ms | 0.7 ms | 0.7 ms | 1.0 ms |

Start-up of a fresh worker, from the `agree` runs (median, in-process unless noted): interpreter start and exit
0.10–0.13 s (wall minus in-process); `import pytest` done at 0.25–0.56 s; initial conftests loaded at 0.48–0.65 s;
collection starts at 0.51–0.67 s; collection done at 1.0–1.9 s. Shallow zygotes fork at 0.4–0.7 s, so everything
after collection starts, which is most of the import work, stays in each child.

## Proposed requirement changes

Proposals only; the requirements doc is not changed by this spike.

- **EXE-1.** Keep the POSIX fork server optional, and record that it was measured. It gave identical verdicts on
  213 import-time mutants. It saved about 0.4 s per mutant on Linux (1.0–1.35×), because start-up there is
  already 0.8–1.8 s. It is not a priority for v1.0, and nothing in the M requirements should lean on it.
- **EXE-2.** Replace "post-import, pre-fixture" for the fresh-import path:
  - the snapshot for an import-time mutant is taken before the mutated module is imported: at its first import,
    or at the start of collection if that comes first;
  - a module that a conftest or plugin imports needs a snapshot paused inside that import;
  - a snapshot holds nothing lysis created (an unclosed file in the fork server failed a test in every child);
  - a child gets its own output: every inherited fd that points at the server's log or at pytest's capture files
    is replaced before user code continues;
  - the child narrows collection through `config.args`, not by forking after collection has begun.
- **EXE-3.** Record that the fork-safety checks (live threads from `/proc/self/task`, sockets from the fd table)
  found nothing at 51 fork points in these four suites. The checks are cheap enough to run at every fork.
- **Open problem 3 / PERF-6 / GOV-2.** The start-up floor of the fresh-import path depends on the platform: three
  of the four suites ran 2.4–3.5× faster on Linux, with 4–6× cheaper start-up than on Windows. Benchmarks and cost
  projections must be per platform. The next lever is for Windows, which has no fork: hide start-up (workers
  pre-started up to the start of collection), not share it.
- **VER-8.** One more case of a timeout under load that was not a timeout (298 s → 104 s alone).

## Still unanswered

- **Pre-started workers** (a spawn-based pool paused at the start of collection, waiting for a mutant id): they would
  give F the latency of Z on every platform, Windows included, but not its CPU saving. Not tried.
- **Windows and macOS.** Linux in Docker only; macOS's fork restrictions (Objective-C runtime) were not touched.
- **Suites with state at the fork point.** None of the four suites had a thread, socket or database connection
  alive before collection. Django-style suites, whose conftests set things up early, were not tried.
- **Output corruption without privatising.** Zn's verdicts were unchanged; whether concurrent children garbled
  each other's captured output and failure reports was not checked.
- **Warm path.** The fork server was tried only for import-time mutants; body mutants already run in warm workers
  (EXE-1) and were not compared.

## How to run

```sh
docker run -d --name lysis-fork -v <this dir>:/src -v lysis-work:/work --cpus 16 lysis-linux-spike sleep infinity
docker exec -u runner lysis-fork sh /src/docker/setup_projects.sh
R="docker exec -u runner lysis-fork sh /src/docker/run.sh"
$R /work/fs/venv-werkzeug/bin/python -B run_fork.py --project werkzeug --phase map,sample,null,reach,select
$R /work/fs/venv-werkzeug/bin/python -B run_fork.py --project werkzeug --phase zygotes,agree,retime,analyze --zn --pool 4
$R /work/fs/venv-werkzeug/bin/python -B run_fork.py --project werkzeug --phase timing --pool 2   # quiet machine
python report.py > results/report.md
```
